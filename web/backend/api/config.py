"""Config / metadata endpoint.

Surfaces a subset of the Domovoi server's settings the UI needs to render
(bot name, configured TTS voice, currently provisioned rooms). Pulled
from ``domovoi.config.settings`` for the static bits and from the
``mpd_rooms`` table for the room list — that's the most authoritative
source the web backend can read without a live domovoi hop.
"""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import text

# Imported at module top on purpose: the web import guard refuses a NEW
# domovoi.* import once startup is done (web/backend/plugin_host.py).
from domovoi import admin_auth, egress, local_peer, off_switches
from domovoi.admin_auth import (
    require_admin_mutation,
    require_admin_read,
    require_admin_security,
    require_device,
    require_device_read,
)
from domovoi.config import HOME_PROBLEMS_VISIBILITY_CHOICES
from domovoi.config import settings as core_settings
from web.backend import core_restart
from web.backend.db import session_scope
from web.backend.domovoi_client import (
    auth_forward_headers,
    bridge_response,
    get_admin,
    get_cached_snapshot,
    post_admin,
    post_admin_bytes,
    put_admin,
)
from web.backend.plugin_host import HOST
from web.backend.schemas import ConfigResponse, ConfigUpdateRequest

router = APIRouter(prefix="/api", tags=["config"])

WEB_VERSION = "1.6.1"

# The core's git calls that reach the update server (the check, the pull,
# a channel switch) each stop at their own timeout, and one route can run
# a few of them in a row (fetch, tags, local reads, a merge): the web waits
# longer than all of them, so a slow or refused fetch comes back as the
# core's own words ("can't reach the update server ...") and never as
# "domovoi unreachable" while the core is fine (F-051).
_VERSION_GIT_TIMEOUT_SEC = 90.0


def home_problems_visibility() -> str:
    """The live HOME_PROBLEMS_VISIBILITY.

    The setting is edited through the core (Settings → Advanced, tier
    ``hot``), which mutates the CORE process's settings; this process's copy
    is whatever ``.env`` said when it booted. So the value comes from the
    core's admin snapshot the poll loop refreshes every 1.5 s, and falls back
    to this process's own copy only while the core has not answered (down,
    or a core from before the field)."""
    live = (get_cached_snapshot() or {}).get("home_problems_visibility")
    if live in HOME_PROBLEMS_VISIBILITY_CHOICES:
        return live
    return off_switches.held("home_problems_visibility", core_settings.home_problems_visibility)


@router.get("/config", response_model=ConfigResponse)
async def get_config() -> ConfigResponse:
    async with session_scope() as s:
        rows = await s.execute(text("SELECT room_id FROM mpd_rooms ORDER BY room_id"))
        rooms = [r[0] for r in rows.all()]
        # The voice that actually speaks is the registry default
        # (`resolve_voice` in the core). Fall back to the configured Piper
        # voice only when the registry is empty (pre-seed).
        default_row = (
            await s.execute(
                text("SELECT model_ref FROM voices WHERE is_default LIMIT 1")
            )
        ).first()
    tts_voice = str(default_row[0]) if default_row is not None else core_settings.tts_piper_voice

    return ConfigResponse(
        bot_name=core_settings.bot_name,
        tts_voice=tts_voice,
        rooms=rooms,
        web_version=WEB_VERSION,
        wake_word_min_clips=core_settings.wake_word_min_clips,
        # Open on purpose, like the rest of this response: the Home page
        # every browser lands on decides from it what to show. One of the
        # two household settings exposed here (internet_access, below, is
        # the other); nothing else from the config is.
        home_problems_visibility=home_problems_visibility(),
        # The internet answer, read the way both processes read it
        # (environment, then domovoi/.env — egress.policy), so a save in
        # Settings → Privacy → Internet shows here on the next read.
        internet_access=egress.stated_policy(),
    )


@router.get(
    "/config/editable",
    # §7.3: config READS are gated on both processes (plugin config
    # carries secrets). GETs may render via the dashboard cookie.
    dependencies=[Depends(require_admin_read)],
)
async def get_editable_config(request: Request, section: str | None = None):
    """Editable domovoi settings — the FieldSpec registry joined with
    current values — for the settings gear. Passes through to the
    Domovoi server so values are LIVE; the web process holds its own separate
    ``settings`` copy that goes stale the moment a save mutates the
    Domovoi server's singleton, so we must not read it here. Credentials are
    forwarded — the core applies its own §7.3 gate, and decides from them
    what the answer contains: secret values (the database URL, API keys)
    read back masked, and the ``advanced`` section comes back only for a
    caller holding an admin Bearer (``advanced_available`` says which).
    ``section=advanced`` asks for that block alone and is a 401 for a
    cookie-only caller."""
    path = "/v1/admin/config"
    if section:
        path += f"?section={quote(section, safe='')}"
    status, payload = await get_admin(path, headers=auth_forward_headers(request))
    return bridge_response(status, payload)


@router.patch(
    "/config/editable",
    # §7.3: config writes are security-tier mutations — Bearer-only and
    # 501 before setup, at both hops.
    dependencies=[Depends(require_admin_security)],
)
async def patch_editable_config(body: ConfigUpdateRequest, request: Request):
    """Apply config changes through the Domovoi server (validate → persist to
    .env → live-apply where the tier allows). Returns
    ``{applied, restart_required, rejected, normalized, followed}``. The web
    process never mutates its own settings copy — every write fans out to
    :6370. ``follow_internet`` (Settings → Privacy → Internet's "follow the answer
    again") rides along only when it names something."""
    payload: dict = {"changes": body.changes}
    if body.confirm_internet_model:
        payload["confirm_internet_model"] = True
    if body.follow_internet:
        payload["follow_internet"] = body.follow_internet
    if body.plugin:
        payload["plugin"] = body.plugin
    status, answer = await post_admin(
        "/v1/admin/config",
        payload,
        headers=auth_forward_headers(request),
    )
    if status == 200 and not body.plugin:
        # This process reads some of these from .env too (off_switches).
        off_switches.note_answer(body.changes or {}, answer)
    return bridge_response(status, answer)


class LanNameRequest(BaseModel):
    # Either or both; absent = unchanged. The name is checked by the core
    # (domovoi/lan_name/names.py), never here, so the two can't disagree.
    name: str | None = Field(default=None, max_length=80)
    enabled: bool | None = None


@router.get("/lan-name", dependencies=[Depends(require_device_read)])
async def get_lan_name(request: Request):
    """The server's name on the home network (Settings → System → About &
    updates), from the core's ``GET /v1/lan-name``: what was asked for,
    what is held, and its state (``announced``, ``checking``, ``taken``,
    ``off``, ``no_lan``, ``failed``, ``no_host``)."""
    return bridge_response(*await get_admin("/v1/lan-name", headers=auth_forward_headers(request)))


@router.put("/lan-name", dependencies=[Depends(require_admin_mutation)])
async def put_lan_name(body: LanNameRequest, request: Request):
    """Change the network name or turn it on or off (admin, both hops).
    202 with ``checking`` while the name is checked on the network."""
    return bridge_response(
        *await put_admin("/v1/lan-name", body.model_dump(exclude_none=True), headers=auth_forward_headers(request))
    )


# The longest typed key the test forwards. Checked in the handler, not as a
# pydantic max_length: that 422 quotes the value back (its "input").
ACOUSTID_TEST_KEY_MAX = 256


class AcoustidTestRequest(BaseModel):
    # A key typed but not saved yet; absent or empty tests the saved one.
    key: str | None = None


@router.post(
    "/config/acoustid-test",
    # Security tier at both hops, like the config write beside it: it
    # sends the household's AcoustID key out of the house.
    dependencies=[Depends(require_admin_security)],
)
async def acoustid_key_test(body: AcoustidTestRequest, request: Request):
    """Settings → Advanced's "test the key": one AcoustID lookup with
    the typed key, else the saved one. Proxy of the core's
    ``POST /v1/admin/config/acoustid-test`` →
    ``{result: works|refused|unreachable|unavailable, detail,
    fingerprints}``; 409 when the internet answer is No (nothing sent),
    422 with no key to test. The key is never echoed or logged."""
    if body.key and len(body.key) > ACOUSTID_TEST_KEY_MAX:
        raise HTTPException(
            status_code=422,
            detail=f"that is longer than an AcoustID key ({ACOUSTID_TEST_KEY_MAX} characters at most)",
        )
    payload: dict = {}
    if body.key:
        payload["key"] = body.key
    return bridge_response(
        *await post_admin(
            "/v1/admin/config/acoustid-test",
            payload,
            headers=auth_forward_headers(request),
        )
    )


class SearchTestRequest(BaseModel):
    kind: str = Field(..., pattern="^(brave|searxng)$")
    # A key or address typed but not saved yet; absent tests the saved one.
    key: str | None = None
    url: str | None = None


@router.post(
    "/config/search-test",
    # Security tier at both hops, like the AcoustID test: it sends the
    # household's search key (or one typed) out of the house.
    dependencies=[Depends(require_admin_security)],
)
async def search_key_test(body: SearchTestRequest, request: Request):
    """Settings → Chat & AI → Search → "Use your own search" → Test: proxy
    of the core's ``POST /v1/admin/config/search-test`` →
    ``{result: works|refused|unreachable|error, detail}``; 409 when the
    internet answer is No (nothing sent), 422 with nothing to test. The
    key is never echoed or logged."""
    if body.key and len(body.key) > 256:
        raise HTTPException(status_code=422, detail="that is longer than a Brave Search key")
    payload: dict = {"kind": body.kind}
    if body.key:
        payload["key"] = body.key
    if body.url:
        payload["url"] = body.url[:400]
    return bridge_response(
        *await post_admin("/v1/admin/config/search-test", payload, headers=auth_forward_headers(request))
    )


@router.get(
    "/config/internet",
    # A read like /config/editable beside it: the dashboard cookie renders
    # it, a Bearer is accepted, and the core applies its own gate.
    dependencies=[Depends(require_admin_read)],
)
async def get_internet(request: Request):
    """Settings → Privacy → Internet: the household's internet answer, the three
    choices, connectivity, and every setting whose default follows the
    answer. Read-only proxy of the core's ``GET /v1/admin/internet`` (the
    core owns the live settings). Changing the answer is a PATCH of
    ``/api/config/editable`` with ``{changes: {internet_access}}``."""
    status, payload = await get_admin(
        "/v1/admin/internet", headers=auth_forward_headers(request)
    )
    return bridge_response(status, payload)


@router.post(
    "/config/internet/search-helper",
    # An admin mutation at both hops (it starts or stops a container).
    dependencies=[Depends(require_admin_mutation)],
)
async def start_search_helper(request: Request):
    """Settings → Privacy → Internet's "start it again": the core runs the search
    helper's start/stop for the current answer in the background and
    returns its state (proxy of ``POST /v1/admin/internet/search-helper``)."""
    status, payload = await post_admin(
        "/v1/admin/internet/search-helper",
        {},
        headers=auth_forward_headers(request),
    )
    return bridge_response(status, payload)


@router.get("/config/version")
async def get_version(request: Request):
    """What the Domovoi server is RUNNING, and what's checked out on disk.

    Returns ``sha``/``running_sha`` (captured at the core's boot, so it names
    the code actually loaded), ``checkout_sha`` (read live from the working
    tree), ``restart_required``, ``started_at`` and ``uptime_sec``. The two
    SHAs diverge after a ``git pull`` without a restart — the case this panel
    most needs to get right. On a Linux host with the update unit it also
    carries ``restart_mode``, ``last_update`` (that unit's last run) and
    ``bad_sha`` (a commit it rolled back). ``restart_in_progress`` is true
    while a restart or update is under way, however it was started; the
    dashboard offers no other meanwhile. Read-only proxy to the Domovoi
    server, which owns the git working tree; the web process can't see it.

    ``plugins_pending_restart`` is the one addition this process makes: the
    core lists its upgrades staged for restart, and this process adds every
    plugin whose web module it imported at an older version than the
    registry now holds (``where`` names which process runs the old code).
    Either one makes ``restart_required`` true."""
    status, payload = await get_admin(
        "/v1/admin/version", headers=auth_forward_headers(request)
    )
    if status == 200 and isinstance(payload, dict):
        payload = merge_web_pending_restarts(payload, HOST.stale_mounts())
    return bridge_response(status, payload)


def merge_web_pending_restarts(
    version: dict, web_stale: list[dict]
) -> dict:
    """Fold this process's stale plugin mounts into the core's version
    answer. A slug both processes hold old code for is one entry."""
    pending = [dict(p) for p in (version.get("plugins_pending_restart") or [])]
    by_slug = {p.get("slug"): p for p in pending}
    for entry in web_stale:
        existing = by_slug.get(entry["slug"])
        if existing is None:
            pending.append(dict(entry))
            by_slug[entry["slug"]] = pending[-1]
        elif "web" not in (existing.get("where") or []):
            existing["where"] = [*(existing.get("where") or []), "web"]
    merged = {**version, "plugins_pending_restart": pending}
    if pending:
        merged["restart_required"] = True
    return merged


@router.get("/config/server-identity")
async def get_server_identity(request: Request):
    """This server's fingerprint — the string a satellite is prepared with.

    Shown under Settings → About so a person can read it off the screen
    and compare it with the one printed on a prepared card, which is the
    whole point of a fingerprint: it turns "is this the right server?"
    into something a human can answer. Read-only proxy of the core's
    ``/v1/health`` identity block; the public key never implies anything
    the core did not already publish there."""
    status, payload = await get_admin(
        "/v1/health", headers=auth_forward_headers(request)
    )
    if status != 200 or not isinstance(payload, dict):
        return bridge_response(status, payload)
    return bridge_response(200, payload.get("identity") or {})


class IdentityBackupRequest(BaseModel):
    password: str = ""


@router.post(
    "/config/server-identity/backup",
    dependencies=[Depends(require_admin_security)],
)
async def download_identity_backup(body: IdentityBackupRequest, request: Request):
    """The house identity backup (1.5.0, S3-4): this server's private key,
    for a reinstall to be given so the rooms keep trusting it. The security
    tier and a password sign-in within five minutes here, and both again
    at the core (``/v1/admin/server-identity/backup``), which also checks
    the password typed again behind the login backoff. The file is relayed
    to the admin who asked, never kept, never logged."""
    from fastapi.responses import Response

    async with session_scope() as s:
        if not await admin_auth.signed_in_recently(s, admin_auth.bearer_token(request)):
            raise HTTPException(
                status_code=403,
                detail="sign in with the password again first: the house identity backup "
                       "needs a password sign-in within the last "
                       f"{admin_auth.PHONE_GRANT_FRESH_SIGNIN_SEC // 60} minutes",
            )
    status, content, _headers = await post_admin_bytes(
        "/v1/admin/server-identity/backup",
        body={"password": body.password},
        headers=auth_forward_headers(request),
    )
    if status != 200:
        detail = "the Domovoi server is unreachable" if status == 0 else None
        parsed = None
        if detail is None:
            try:
                import json as _json

                parsed = _json.loads(content.decode("utf-8")) if content else None
                detail = parsed.get("detail") if isinstance(parsed, dict) else None
            except (UnicodeDecodeError, ValueError):
                detail = None
        if status == 403 and isinstance(parsed, dict) and parsed.get("code") == admin_auth.WRONG_PASSWORD_CODE:
            # The code says "what was typed": without it the dashboard would
            # ask for a sign-in and send the same password again.
            from fastapi.responses import JSONResponse

            return JSONResponse(status_code=403, content={
                "detail": detail, "code": "admin_password_mismatch"})
        raise HTTPException(status_code=status if 400 <= status < 500 else 502,
                            detail=detail or f"the backup failed (HTTP {status})")
    return Response(
        content=content,
        media_type="application/json",
        headers={
            "Cache-Control": "no-store",
            "Pragma": "no-cache",
            "Content-Disposition": 'attachment; filename="domovoi-house-identity.json"',
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get(
    "/updates/notice",
    # The device tier's read half at both hops: a paired phone or browser,
    # or an admin (the cookie after a reload too); never an unpaired guest.
    dependencies=[Depends(require_device_read)],
)
async def updates_notice(request: Request):
    """Home's update row (1.5.0): ``{available, version, highlights,
    found_by, found_at, updating}``, or ``{available: false, updating:
    false}``. Proxy of the core's ``GET /v1/updates/notice``: only a signed
    release makes a notice, never a commit on main; nothing here installs."""
    return bridge_response(
        *await get_admin("/v1/updates/notice", headers=auth_forward_headers(request))
    )


@router.get(
    "/house-check",
    # The device tier's read half at both hops, like the update notice it
    # includes: a paired phone or browser, or an admin; never a guest.
    dependencies=[Depends(require_device_read)],
)
async def house_check(request: Request):
    """The house check, "is my house OK?" (1.6.0): Home's card and Health's summary. Proxy
    of the core's ``GET /v1/house-check`` (``{ok, summary, problems,
    notes, checks, admin, checked_at}``); the core decides, from the
    forwarded credential, whether the answer carries an admin's numbers."""
    return bridge_response(
        *await get_admin("/v1/house-check", headers=auth_forward_headers(request))
    )


@router.post(
    "/config/version/check",
    # Device tier at both hops: the core's /v1/admin/version/check is on
    # the household tier — it fetches and reports, it never moves HEAD.
    dependencies=[Depends(require_device)],
)
async def check_version(request: Request):
    """Fetch upstream and report how far the Domovoi server's HEAD is
    behind/ahead. Best-effort: offline / no tracking branch comes back with
    upstream=False rather than an error status. Read-only — never pulls."""
    return bridge_response(
        *await post_admin(
            "/v1/admin/version/check", {}, headers=auth_forward_headers(request),
            timeout=_VERSION_GIT_TIMEOUT_SEC,
        )
    )


@router.post("/config/held-off/dismiss", dependencies=[Depends(require_admin_security)])
async def dismiss_lost_settings(request: Request):
    """Health's line about settings that are on again after a restart: put it
    away (the core's ``/v1/admin/held-off/dismiss``)."""
    return bridge_response(
        *await post_admin("/v1/admin/held-off/dismiss", {}, headers=auth_forward_headers(request)))


class RestartRequest(BaseModel):
    restart_anyway: bool = False


@router.post(
    "/config/version/restart",
    # Security tier at both hops: Bearer-only, 501 before setup.
    dependencies=[Depends(require_admin_security)],
)
async def restart_version(request: Request, body: RestartRequest | None = None):
    """Bounce the Domovoi services so pulled code actually loads, or just
    restart them (Settings → About & updates's "Restart Domovoi"); where
    domovoi-update.service is installed, start it instead: sync, migrate,
    restart, roll back on failure, and with nothing new to apply only the
    restart and its health check.

    Admin-gated at both hops. The response comes back before the restart
    fires, so a client that then sees the connection drop should treat that
    as the restart succeeding, not as an error. Hosts without the sudoers
    grant return ``ok: false`` with the reason instead, and so does a press
    while a restart or update is already under way (``in_progress: true``):
    the client follows that one rather than reporting a failure."""
    return bridge_response(
        *await post_admin(
            "/v1/admin/version/restart",
            {"restart_anyway": True} if body and body.restart_anyway else {},
            headers=auth_forward_headers(request),
        )
    )


@router.get(
    "/config/core/restart",
    # The device tier's read half, like the Version card's own read.
    dependencies=[Depends(require_device_read)],
)
async def core_restart_status():
    """Whether the core answers, and when it doesn't, what "restart the
    core" would do from here: ``{answering, capable, how, why, starting,
    manual_command}`` (web/backend/core_restart.py). The Version card and
    Home's "the Domovoi server isn't answering" row read it to offer the
    button, or the reason and the command to run by hand."""
    return await core_restart.status()


@router.post(
    "/config/core/restart",
    # Security tier, checked HERE against the shared admin_sessions table:
    # the core that would normally check it is the one not answering.
    # Bearer-only, 501 before setup.
    dependencies=[Depends(require_admin_security)],
)
async def core_restart_now():
    """Restart a core that doesn't answer (incident 2026-10-14): the web
    process ends it and systemd starts it again, or, where this process
    can use the restart grant, runs the core's own restart. Refused while
    the core answers (use ``/config/version/restart``) or is starting.
    ``{ok, how, error, answering, starting, manual_command}``; the client
    then follows ``/api/health`` until ``domovoi_reachable`` is true."""
    return await core_restart.restart_unanswering_core()


@router.post(
    "/config/version/pull",
    # Security tier at both hops (delta review N5, 2026-10-16): this changes
    # the code on disk, so it waits for the admin password like the core's
    # /v1/admin/version/pull (501 before setup).
    dependencies=[Depends(require_admin_security)],
)
async def pull_version(request: Request):
    """`git pull --ff-only` on the Domovoi server — a deliberate, separate
    action never triggered by the check. Security tier, like the core route
    it proxies to. A dirty or diverged tree returns pulled=False; the Domovoi
    server process is not restarted."""
    return bridge_response(
        *await post_admin(
            "/v1/admin/version/pull", {}, headers=auth_forward_headers(request),
            timeout=_VERSION_GIT_TIMEOUT_SEC,
        )
    )


class VersionPutBackRequest(BaseModel):
    checkout_sha: str = Field(..., min_length=40, max_length=64)
    installed_sha: str = Field(..., min_length=40, max_length=64)


@router.post(
    "/config/version/put-back",
    # Security tier at both hops, like the pull: it moves the code on disk.
    dependencies=[Depends(require_admin_security)],
)
async def put_back_version(body: VersionPutBackRequest, request: Request):
    """Settings → About & updates's "Put the files back": after a refused
    update left the program files at a commit the update unit never
    installed, move them back to the one it last applied. Only on this
    request, after the card's confirmation; ``checkout_sha`` and
    ``installed_sha`` are the two commits the card showed. Proxy of the
    core's ``POST /v1/admin/version/put-back`` → ``{ok, changed, sha,
    version, message, error, restart_needed}``."""
    return bridge_response(
        *await post_admin(
            "/v1/admin/version/put-back", body.model_dump(), headers=auth_forward_headers(request),
            timeout=_VERSION_GIT_TIMEOUT_SEC,
        )
    )


class WindowsStepRequest(BaseModel):
    after_linux: bool = False


@router.post(
    "/config/version/windows-request",
    # Security tier at both hops, like the pull and the restart.
    dependencies=[Depends(require_admin_security)],
)
async def request_windows_step(request: Request, body: WindowsStepRequest | None = None):
    """A Windows install's "Update Domovoi", its second half: ask the tray
    on the PC for the Windows step (domovoi/windows_side.py). This process
    says whether the browser is on that PC, by the loopback rule the tray's
    own routes use (domovoi/local_peer.py): then the tray starts at once and
    Windows asks for permission there; from another device the tray shows a
    notification instead. Proxy of the core's ``POST
    /v1/admin/windows/request`` → ``{ok, request, joined, tray}`` (a press
    while a request waits joins it); ``after_linux``: this press updated the
    Linux side first. 409 with the reason when there is no step to take.
    On a Mac install it is the Mac step, for the Domovoi app on the Mac (a
    browser on the Mac arrives here over Lima's loopback forward, so "on
    this PC" reads as "on this Mac" by the same rule)."""
    return bridge_response(
        *await post_admin(
            "/v1/admin/windows/request",
            {"on_this_pc": local_peer.from_this_pc(request), "after_linux": bool(body and body.after_linux)},
            headers=auth_forward_headers(request),
        )
    )


@router.post(
    "/config/version/windows-request/cancel",
    dependencies=[Depends(require_admin_security)],
)
async def cancel_windows_step(request: Request):
    """Withdraw the request for the Windows step."""
    return bridge_response(
        *await post_admin(
            "/v1/admin/windows/request/cancel", {}, headers=auth_forward_headers(request),
        )
    )


# ─── Media folders (domovoi/media_folders.py) ─────────────────────────────


@router.get("/config/media-folders", dependencies=[Depends(require_admin_read)])
async def media_folders(request: Request):
    """Where each media folder really is (the core's
    ``/v1/admin/media-folders``), plus ``on_this_pc``: whether this browser
    runs on the Domovoi server itself (the loopback rule the tray's routes
    use, domovoi/local_peer.py). "Open on the Domovoi PC" is offered only
    there; another device gets the path to copy."""
    status, body = await get_admin("/v1/admin/media-folders", headers=auth_forward_headers(request))
    if status == 200 and isinstance(body, dict):
        body = {**body, "on_this_pc": local_peer.from_this_pc(request)}
    return bridge_response(status, body)


class MediaOpenRequest(BaseModel):
    kind: str = Field(..., max_length=32)


@router.post("/config/media-folders/open", dependencies=[Depends(require_admin_mutation)])
async def media_folders_open(request: Request, body: MediaOpenRequest):
    """Open a media kind's folder in File Explorer on the Domovoi PC (the
    tray does it). Refused (403) from any browser but one on that PC: the
    window would open where nobody is looking."""
    if not local_peer.from_this_pc(request):
        raise HTTPException(status_code=403, detail="Open Domovoi on the Domovoi PC itself (http://localhost:6369) to do this.")
    return bridge_response(
        *await post_admin("/v1/admin/media-folders/open", body.model_dump(), headers=auth_forward_headers(request))
    )


class MediaMoveRequest(BaseModel):
    root: str = Field(..., max_length=260)


@router.post("/config/media-folders/location", dependencies=[Depends(require_admin_security)])
async def media_folders_move(request: Request, body: MediaMoveRequest):
    """Move the media folders to another folder on the Domovoi PC (security
    tier at both hops: it changes what Domovoi's account reads and writes,
    and restarts Domovoi's Linux system)."""
    return bridge_response(
        *await post_admin("/v1/admin/media-folders/location", body.model_dump(),
                          headers=auth_forward_headers(request))
    )


@router.post("/config/media-folders/location/cancel", dependencies=[Depends(require_admin_security)])
async def media_folders_move_cancel(request: Request):
    """Withdraw a move the Domovoi PC hasn't started on."""
    return bridge_response(
        *await post_admin("/v1/admin/media-folders/location/cancel", {}, headers=auth_forward_headers(request))
    )


class VersionChannelRequest(BaseModel):
    channel: str = Field(..., max_length=40)


@router.post(
    "/config/version/channel",
    # Security tier at both hops: it decides what every later pull, and so
    # the update unit's root run, follows. Bearer-only, 501 before setup.
    dependencies=[Depends(require_admin_security)],
)
async def switch_version_channel(body: VersionChannelRequest, request: Request):
    """Settings → About & updates's channel: follow ``stable`` (releases only) or
    ``main`` (every change) from now on. HEAD never moves; the check and
    the pull then compare with, and move to, that branch. Proxy of the
    core's ``POST /v1/admin/version/channel`` →
    ``{ok, changed, channel, error}``."""
    return bridge_response(
        *await post_admin(
            "/v1/admin/version/channel",
            {"channel": body.channel},
            headers=auth_forward_headers(request),
            timeout=_VERSION_GIT_TIMEOUT_SEC,
        )
    )


@router.post(
    "/config/version/dev-notice/dismiss",
    # Security tier at both hops, like the channel switch it is about.
    dependencies=[Depends(require_admin_security)],
)
async def dismiss_dev_channel_notice(request: Request):
    """Settings → Updates's one-time "Your house follows development
    updates, which aren't signed" notice has been read: it doesn't come
    back. Proxy of the core's ``POST /v1/admin/version/dev-notice/dismiss``
    → ``{ok}``."""
    return bridge_response(
        *await post_admin(
            "/v1/admin/version/dev-notice/dismiss", {}, headers=auth_forward_headers(request),
        )
    )
