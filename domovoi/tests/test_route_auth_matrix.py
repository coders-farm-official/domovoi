"""Route-walk over BOTH FastAPI apps: every mutating route (POST / PUT /
PATCH / DELETE) must wear an auth dependency, or be named in
:data:`ALLOWLIST` with a reason.

Reads are not walked for openness here; ``GET /api/house`` (which house is
this, asked before a browser sends anything) is open on purpose.

DB-free by construction — this only inspects the route tables, so it can
never hide behind ``requires_db``. The walk is parametrized, one test per
route, so a failure names the exact route that lost (or never had) its
gate.

The allowlist is the honest picture of what is intentionally open TODAY.
It is meant to SHRINK: when a later change gates one of these routes, the
companion test ``test_allowlist_entries_are_still_open`` fails until the
entry is removed, so the list can never quietly go stale. Adding a new
mutating route without a gate fails the walk until the route is either
gated or allowlisted with a written reason.

Gates that count (a route may wear any of them, at the route or the
router level, directly or through another dependency):

* :func:`domovoi.admin_auth.require_admin_mutation` — admin Bearer,
  pre-setup grace;
* :func:`domovoi.admin_auth.require_admin_security` — admin Bearer,
  fails closed before setup;
* :func:`domovoi.auth.require_admin` — plugin management, fails closed;
* :func:`domovoi.admin_auth.require_device` — the household device
  token OR an admin Bearer;
* :func:`domovoi.admin_auth.require_chat_callback` — the per-boot secret
  the chat agent's generated proxy tools carry (the one machine-to-machine
  caller that can hold neither tier's credential);
* :func:`domovoi.model_slots_routes.require_slot_secret` — the per-boot
  secret the core writes for the web process alone (the model queue's
  hold; the device token is deliberately refused there).

The guest gates (``domovoi.guest_queue.require_device_or_active_room_guest``
on the core, ``web.backend.api.music_queue.require_device_or_guest`` on the
web, owner decisions 2026-10-10) do NOT count: they let a caller with no
credential through, so each route that wears one is named in the
ALLOWLIST with its reason, like the kiosk row (review finding 6), and
pinned to that gate by ``test_core_route_tiers.py`` /
``test_web_daily_tier.py``; the guest rule itself by ``test_guest_queue.py``.

``require_admin_read`` deliberately does NOT count for a mutating route:
the dashboard cookie renders GET state and never authorizes a change.

Plugin routes are not in either static table — they mount at runtime
behind ``webkit.enforce_route_tier`` — so the last section walks the
bundled radio plugin's real routers and holds each mutation to its tier
(``@device_endpoint`` / ``@open_endpoint`` / the admin default).

One class of READ is walked too: household speech and personal content
(conversation turns, voice notes, memories, favorites, preferences, chat,
wake-word recordings) is for paired devices only (owner decision
2026-09-26), so every such GET must wear ``require_device_read`` — and the
reads beside them that were deliberately left open are pinned open, so
moving one is a decision rather than a drive-by. The speech latency
summary, open by design until 2026-10-08, is a household read now (a
turn count for one room says somebody just spoke there). The opt-in
command recordings (2026-09-28) sit higher than
the rest of the household's speech: ``require_admin_security_read``, never
the device tier. Two open timer reads are tiered INSIDE the handler rather
than at the gate (``TIERED_INSIDE``, rule F1): the timer fire ledger is
read whole only by the tier the ``/ws/state`` handshake admits, and cut
down for anyone else.
"""

from __future__ import annotations

from typing import Any, Iterator, get_args

import pytest
from fastapi import FastAPI

from domovoi import admin_auth
from domovoi.auth import require_admin
from domovoi.main import app as core_app
from domovoi.model_slots_routes import require_slot_secret
from domovoi.tests.route_walk import iter_route_contexts
from web.backend.main import app as web_app
from web.backend.schemas import ConversationTurn, Favorite, Memory, VoiceNote

MUTATING_METHODS = ("POST", "PUT", "PATCH", "DELETE")

AUTH_GATES: tuple[Any, ...] = (
    admin_auth.require_admin_mutation,
    admin_auth.require_admin_security,
    admin_auth.require_device,
    admin_auth.require_chat_callback,
    require_slot_secret,
    require_admin,
)

_KIOSK = "kiosk transport row — FE-3 keeps it open by design (display.jsx)"
_GUEST = (
    "device tier OR a guest on a PLAYING room (owner decisions 2026-10-10): "
    "domovoi/guest_queue.py decides at the core — custom header, throttle, "
    "ban, never an idle room; pinned in test_guest_queue.py"
)

# (app, method, path) -> why it is open. Every entry is a route that has
# NO gate today; the reason says which tier owns it and, where known,
# which security batch is expected to close it.
ALLOWLIST: dict[tuple[str, str, str], str] = {
    # ── core: open by design ──────────────────────────────────────────
    # Everything else the core mutates through now wears a tier (B2):
    # the ordinary household actions take require_device, the
    # code-adjacent and physical-effect ones take require_admin_mutation,
    # and the chat agent's callback takes its per-boot secret.
    # ── core + web: the guest rule (a credential-less caller, playing room) ─
    ("core", "POST", "/v1/admin/music/{action}/{room_id}"): _GUEST + " (never stop)",
    ("core", "POST", "/v1/admin/music/queue/{room_id}/add"): _GUEST,
    ("core", "POST", "/v1/admin/music/queue/{room_id}/remove"): _GUEST,
    ("core", "POST", "/v1/admin/music/queue/{room_id}/move"): _GUEST,
    # The queue's "play this one" jump (Up next P4, 2026-11-12): the skip's tier.
    ("core", "POST", "/v1/admin/music/queue/{room_id}/play"): _GUEST,
    ("web", "POST", "/api/music/queue/{room_id}/add"): _GUEST + "; blocks/bans/switch at this hop",
    ("web", "POST", "/api/music/queue/{room_id}/remove"): _GUEST + "; blocks/bans/switch at this hop",
    ("web", "POST", "/api/music/queue/{room_id}/move"): _GUEST + "; blocks/bans/switch at this hop",
    ("web", "POST", "/api/music/queue/{room_id}/play"): _GUEST + "; blocks/bans/switch at this hop",
    ("web", "POST", "/api/music/previous/{room_id}"): _GUEST + "; bans/switch at this hop",
    ("core", "POST", "/v1/admin/music/add-by-url"): (
        "outbound-fetch tier — check_outbound_fetch inside the handler (admin "
        "OR provider allowlist + per-source rate limit)"
    ),
    # ── web: the auth surface itself ──────────────────────────────────
    ("web", "POST", "/api/auth/setup"): "IS the auth surface — requires the setup code, backoff-throttled",
    ("web", "POST", "/api/auth/login"): "IS the auth surface — password + backoff",
    ("web", "POST", "/api/auth/resume"): (
        "IS the auth surface — the session cookie, same origin and X-Requested-With, "
        "inside the reload window after a password sign-in (test_admin_reload_resume.py)"
    ),
    ("web", "POST", "/api/auth/logout"): "checks the Bearer inside the handler (401 without)",
    ("web", "POST", "/api/auth/reset"): (
        "IS the auth surface: a one-time code armed on the server (five tries), behind a gate by "
        "who armed it (this PC only, or the home network) and same origin; it can't arm one "
        "(test_admin_reset.py)"
    ),
    ("web", "POST", "/api/satellites/media/claim"): (
        "the card helper's one-time pass IS the credential — 256 bits, once, a day, "
        "loopback peer only with no forwarding headers (test_satellite_media_claim.py)"
    ),
    ("core", "POST", "/v1/windows/update/result"): (
        "the Windows tray's outcome of a Windows step: loopback peer only with no forwarding "
        "headers; only the tray that claimed a request may answer it (test_windows_side.py)"
    ),
    ("core", "POST", "/v1/host/media-changed"): (
        "the host's media watcher: loopback peer only with no forwarding headers; only "
        "library paths are taken, and the work is the bounded post-upload index plus a "
        "room-player folder read, less than the 'rescan my library' intent (test_host_media.py)"
    ),
    ("core", "POST", "/v1/windows/update/claim"): (
        "one tray takes the admin's request: loopback peer only with no forwarding headers, "
        "first caller only (O_EXCL), the token it gets is what its result must carry (test_windows_side.py)"
    ),
    ("core", "POST", "/v1/windows/media/open/claim"): (
        "the tray on the Domovoi PC takes an admin's open request (it names a media kind, never a "
        "path): loopback peer only with no forwarding headers, first caller only (O_EXCL) "
        "(test_media_folders.py)"
    ),
    ("core", "POST", "/v1/windows/media/open/result"): (
        "how the tray's open went, for the page: loopback peer only with no forwarding headers, only "
        "for the request this tray claimed, known outcomes only (test_media_folders.py)"
    ),
    ("core", "POST", "/v1/mac/update/claim"): (
        "the Mac app's twin of /v1/windows/update/claim: loopback peer only with no forwarding "
        "headers, 409 off a Mac install, then the same first-caller claim (test_mac_update.py)"
    ),
    ("core", "POST", "/v1/mac/update/result"): (
        "the Mac app's twin of /v1/windows/update/result: loopback peer only with no forwarding "
        "headers, 409 off a Mac install; only the claimer may answer (test_mac_update.py)"
    ),
    ("core", "POST", "/v1/mac/ai-engine/claim"): (
        "the Mac app takes an admin's waiting AI engine update (no version or path in it): loopback "
        "peer only with no forwarding headers, 409 off a Mac install, first caller only "
        "(test_ai_engine_host.py)"
    ),
    ("core", "POST", "/v1/mac/ai-engine/report"): (
        "the Mac app's progress and result for that update: loopback peer only with no forwarding "
        "headers, only with the claim's token, known words only (test_ai_engine_host.py)"
    ),
    ("web", "DELETE", "/api/auth/sessions/{token_hash}"): "checks the Bearer inside the handler",
    ("web", "POST", "/api/auth/password"): "checks the Bearer inside the handler",
    ("web", "POST", "/api/auth/phone-grant"): (
        "checks the household token, an admin Bearer and a password sign-in in the "
        "last 5 minutes inside the handler (test_phone_grants.py)"
    ),
    ("web", "POST", "/api/auth/phone-grant/exchange"): (
        "IS the auth surface — household token + the grant, behind the login backoff "
        "(test_phone_grants.py)"
    ),
    ("web", "POST", "/api/auth/phone-grant/revoke"): (
        "holding the grant IS the credential; it can only delete that grant, and the "
        "answer is the same whether or not it existed (test_phone_grants.py)"
    ),
    ("web", "DELETE", "/api/auth/phone-grants/{grant_id}"): "checks the Bearer inside the handler",
    # ── web: proxies whose gate is applied by the core (auth forwarded) ─
    ("web", "POST", "/api/plugins/install"): "proxy — core require_admin (fail-closed) gates it",
    ("web", "POST", "/api/plugins/install/{staged_id}/confirm"): "proxy — core require_admin gates it",
    ("web", "POST", "/api/plugins/{slug}/enable"): "proxy — core require_admin gates it",
    ("web", "POST", "/api/plugins/{slug}/disable"): "proxy — core require_admin gates it",
    ("web", "POST", "/api/plugins/{slug}/uninstall"): "proxy — core require_admin gates it",
    ("web", "POST", "/api/plugins/{slug}/upgrade"): "proxy — core require_admin gates it",
    ("web", "POST", "/api/plugins/updates/check"): "proxy — core require_admin gates it",
    ("web", "POST", "/api/plugins/sources/check-all"): "proxy — core require_admin gates it",
    ("web", "POST", "/api/plugins/{slug}/check-source"): "proxy — core require_admin gates it",
    ("web", "POST", "/api/music/add-by-url"): "proxy — core check_outbound_fetch gates it",
    # The document editor's "Download → Word" (editors v1, 2026-10-27):
    # a POST only because the editor's content is the body; nothing is
    # written on the server. It wears require_device_read like the other
    # downloads, so a view-only (cookie) session can download what it sees.
    ("web", "POST", "/api/documents/convert/docx"): (
        "a read: converts the posted content to Word and returns it, writes nothing; "
        "require_device_read, the conversion runs in its own capped process"
    ),
    # The Files page's Download (2026-11): a POST only so the link it mints
    # cannot be made by another origin; it changes nothing on disk.
    ("web", "POST", "/api/files/download-ticket"): (
        "a read: mints a one-use, 60-second link for GET /api/files/download "
        "after that download's own checks; require_device_read + "
        "require_requested_with, a folder still needs the admin session"
    ),
    # ── web: the video satellite's kiosk transport row (FE-3) ─────────
    # The owner's decision: the kiosk renders unattended, with nobody in the
    # room to hold a credential, so its four transport verbs stay open.
    # Pinned from the other side by
    # ``domovoi/tests/test_kiosk_surface_is_documented.py``.
    ("web", "POST", "/api/music/pause/{room_id}"): _KIOSK,
    ("web", "POST", "/api/music/resume/{room_id}"): _KIOSK,
    ("web", "POST", "/api/music/stop/{room_id}"): _KIOSK,
    ("web", "POST", "/api/music/skip/{room_id}"): _KIOSK,
    # ── web: more proxies the core decides (auth forwarded) ───────────
    # CORE-2: the core routes behind these are gated now (start takes an
    # admin Bearer, end the household token) and this hop forwards the
    # caller's credentials, so an ungated proxy cannot open a call.
    ("web", "POST", "/api/satellites/{room_id}/dropin/start"): "proxy — core require_admin_security gates it (auth forwarded; 501 before setup, CORE-14)",
    ("web", "POST", "/api/satellites/{room_id}/dropin/end"): "proxy — core require_device gates it (auth forwarded)",
}


# ─── Route walking ─────────────────────────────────────────────────────────


def _dependency_calls(dependant: Any) -> Iterator[Any]:
    """Every callable in a route's dependency tree (route-level
    ``dependencies=[...]``, router-level ones folded in by include_router,
    and parameters declared with ``Depends``), recursively."""
    if dependant is None:
        return
    for dep in getattr(dependant, "dependencies", ()):
        if dep.call is not None:
            yield dep.call
        yield from _dependency_calls(dep)


def _route_records(app: FastAPI, label: str) -> list[tuple[str, str, str, Any]]:
    """``(app, METHOD, path, dependant)`` for every mutating route, with
    included routers flattened (FastAPI >= 0.139 keeps them nested as
    ``_IncludedRouter`` entries; ``iter_route_contexts`` resolves the
    effective path + dependencies; older releases flatten on include)."""
    contexts = list(iter_route_contexts(app.routes))
    out: list[tuple[str, str, str, Any]] = []
    for rc in contexts:
        methods = getattr(rc, "methods", None) or set()
        path = getattr(rc, "path", None)
        dependant = getattr(rc, "dependant", None)
        if not path or dependant is None:
            continue
        for method in MUTATING_METHODS:
            if method in methods:
                out.append((label, method, path, dependant))
    return out


ROUTES = _route_records(core_app, "core") + _route_records(web_app, "web")
ROUTE_IDS = [f"{a} {m} {p}" for a, m, p, _ in ROUTES]


def _is_gated(dependant: Any) -> bool:
    return any(call in AUTH_GATES for call in _dependency_calls(dependant))


def test_the_walk_saw_both_apps() -> None:
    """Guard against an import-time regression silently emptying the
    walk (which would make every other test here pass vacuously)."""
    apps = {a for a, _, _, _ in ROUTES}
    assert apps == {"core", "web"}
    assert len(ROUTES) > 100


@pytest.mark.parametrize(("label", "method", "path", "dependant"), ROUTES, ids=ROUTE_IDS)
def test_mutating_route_is_gated_or_allowlisted(label, method, path, dependant) -> None:
    if _is_gated(dependant):
        return
    key = (label, method, path)
    assert key in ALLOWLIST, (
        f"{label} {method} {path} has no auth dependency "
        f"(require_admin_mutation / require_admin_security / require_admin / "
        f"require_device) and is not in ALLOWLIST — gate it, or allowlist it "
        f"with a reason"
    )
    assert ALLOWLIST[key].strip(), f"{key} is allowlisted without a reason"


def test_allowlist_entries_are_still_open() -> None:
    """Every allowlist entry must name a route that EXISTS and is still
    ungated — once a route grows a gate, its entry has to go, so the
    list only ever shrinks toward the truth."""
    by_key = {(a, m, p): d for a, m, p, d in ROUTES}
    stale = [k for k in ALLOWLIST if k not in by_key]
    assert not stale, f"ALLOWLIST names routes that no longer exist: {stale}"
    gated = [k for k in ALLOWLIST if _is_gated(by_key[k])]
    assert not gated, f"ALLOWLIST entries are now gated — remove them: {gated}"


# ─── The security tier (CORE-5): fail-closed gate on the specific routes ──

SECURITY_TIER_ROUTES = [
    ("core", "POST", "/v1/admin/config"),
    # Which model server answers: where the household's words and that
    # server's key go.
    ("core", "POST", "/v1/admin/llm-endpoint"),
    ("core", "POST", "/v1/admin/llm-endpoint/test"),
    ("web", "POST", "/api/models/endpoint"),
    ("web", "POST", "/api/models/endpoint/test"),
    # "Test the key" (2026-10-17): sends the household's AcoustID key, or
    # one an admin pasted, out of the house — the config write's tier.
    ("core", "POST", "/v1/admin/config/acoustid-test"),
    ("web", "POST", "/api/config/acoustid-test"),
    ("core", "POST", "/v1/admin/version/restart"),
    # The AI engine's Update button starts a root job: no pre-setup grace.
    ("core", "POST", "/v1/admin/ai-engine/update"),
    ("web", "POST", "/api/models/ai-engine/update"),
    # The update channel (stable / main): what every later pull, and so
    # the update unit's root run, follows.
    ("core", "POST", "/v1/admin/version/channel"),
    # The put-back after a refused update (R7F-UPDATE-1): it moves the
    # code on disk back to the installed commit.
    ("core", "POST", "/v1/admin/version/put-back"),
    ("web", "POST", "/api/config/version/put-back"),
    # The update from an offline kit (1.5.0, P5) ends in the root update
    # unit, like pull and restart: no pre-setup grace (round 7, R7-ROUTE-6).
    ("core", "POST", "/v1/admin/offline-kit/update"),
    ("core", "PUT", "/v1/admin/offline-kit/update/{sid}/file"),
    ("core", "POST", "/v1/admin/offline-kit/update/{sid}/apply"),
    ("core", "DELETE", "/v1/admin/offline-kit/update"),
    ("web", "POST", "/api/offline-kit/update"),
    ("web", "PUT", "/api/offline-kit/update/{sid}/file"),
    ("web", "POST", "/api/offline-kit/update/{sid}/apply"),
    ("web", "DELETE", "/api/offline-kit/update"),
    ("core", "POST", "/v1/admin/satellite/upgrade"),
    ("core", "POST", "/v1/admin/satellites/update-all"),
    ("core", "POST", "/v1/admin/satellites/update-all/stop"),
    ("core", "POST", "/v1/admin/satellites/update-all/after-update"),
    ("core", "POST", "/v1/admin/satellites/{room_id}/pairing/preseed"),
    ("core", "DELETE", "/v1/admin/satellites/{room_id}/pairing"),
    ("core", "DELETE", "/v1/admin/satellites/{room_id}"),
    # CORE-14: an HTTP-opened drop-in is a live microphone; no pre-setup
    # grace for it (the phone socket's twin is in test_ws_gates).
    ("core", "POST", "/v1/admin/dropin/start"),
    # A wake-word take opens the room's mic for a long capture run.
    ("core", "POST", "/v1/admin/wake/record/start"),
    ("web", "POST", "/api/wake-words/{wake_word_id}/record/start"),
    # A wake word from a file is a stranger's model every room loads.
    ("core", "POST", "/v1/admin/wake/import/check"),
    ("core", "POST", "/v1/admin/wake/import"),
    ("web", "POST", "/api/wake-words/import/check"),
    ("web", "POST", "/api/wake-words/import"),
    ("core", "POST", "/v1/admin/device-token"),
    ("core", "POST", "/v1/admin/device-token/rotate"),
    # REV-32 (2026-10-08): approving a parked satellite binds a room to a
    # device for good — with strict pairing the default, no pre-setup grace,
    # or any LAN host could park its own device on an unclaimed core and
    # approve it. Reject takes the same tier.
    ("core", "POST", "/v1/admin/satellites/approvals/{room_id}/approve"),
    ("core", "POST", "/v1/admin/satellites/approvals/{room_id}/reject"),
    ("web", "POST", "/api/satellites/approvals/{room_id}/approve"),
    ("web", "POST", "/api/satellites/approvals/{room_id}/reject"),
    ("web", "PATCH", "/api/config/editable"),
    ("web", "POST", "/api/config/version/restart"),
    ("web", "POST", "/api/config/version/channel"),
    ("web", "POST", "/api/satellites/{room_id}/upgrade"),
    ("web", "POST", "/api/satellites/update-all"),
    ("web", "POST", "/api/satellites/update-all/stop"),
    ("web", "POST", "/api/satellites/update-all/after-update"),
    ("web", "POST", "/api/satellites/{room_id}/pairing/reset"),
    ("web", "POST", "/api/satellites/pending/{pending_id}/adopt"),
    ("web", "DELETE", "/api/satellites/{room_id}"),
    ("web", "POST", "/api/auth/device-token"),
    ("web", "POST", "/api/auth/device-token/rotate"),
    # Opt-in command recordings (owner decision 2026-09-28): turning a room
    # on or off, labelling and deleting what it kept. Only an admin, and
    # nobody before setup.
    ("web", "PUT", "/api/captures/rooms/{room_id}"),
    ("web", "DELETE", "/api/captures/rooms/{room_id}"),
    ("web", "PATCH", "/api/captures/clips/{room_id}/{capture_id}"),
    ("web", "DELETE", "/api/captures/clips/{room_id}/{capture_id}"),
    # "Turn on wake-word training" (2026-10-13): builds and runs a Docker
    # image as the service user and writes WAKE_WORD_TRAIN_COMMAND, so it
    # is a config write.
    ("core", "POST", "/v1/admin/wake/trainer/enable"),
    ("web", "POST", "/api/wake-words/trainer/enable"),
    # ...and "Turn off and free the space": two settings off, Docker's
    # image and volume removed.
    ("core", "POST", "/v1/admin/wake/trainer/disable"),
    ("core", "POST", "/v1/admin/held-off/dismiss"),
    ("web", "POST", "/api/wake-words/trainer/disable"),
    ("web", "POST", "/api/config/held-off/dismiss"),
    # "Delete all listening history" (V051, Up next P1, 2026-11-12):
    # everyone's songs, the household's too, like "Delete all voice history".
    ("web", "POST", "/api/music/listens/delete-all"),
    # Satellite support sessions (1.5.0): opening a shell and turning the
    # per-satellite switch ON (each also needs a password sign-in within
    # 5 minutes, checked inside), and deleting transcripts.
    ("core", "POST", "/v1/admin/satellites/{satellite_id}/support/allow"),
    ("core", "POST", "/v1/admin/satellites/{satellite_id}/support/open"),
    ("core", "DELETE", "/v1/admin/support-sessions/{session_id}"),
    ("core", "DELETE", "/v1/admin/support-sessions"),
    ("web", "POST", "/api/satellites/{satellite_id}/support/allow"),
    ("web", "POST", "/api/satellites/{satellite_id}/support/open"),
    ("web", "DELETE", "/api/support-sessions/{session_id}"),
    ("web", "DELETE", "/api/support-sessions"),
    # The house identity backup (1.5.0, S3-4): this server's private key.
    # Each hop also needs a password sign-in within 5 minutes, and the core
    # the password typed again (checked inside).
    ("core", "POST", "/v1/admin/server-identity/backup"),
    ("web", "POST", "/api/config/server-identity/backup"),
]


@pytest.mark.parametrize(
    ("label", "method", "path"), SECURITY_TIER_ROUTES,
    ids=[f"{a} {m} {p}" for a, m, p in SECURITY_TIER_ROUTES],
)
def test_security_tier_route_fails_closed_before_setup(label, method, path) -> None:
    """The security tier wears ``require_admin_security`` specifically —
    the gate that answers 501 before setup — not the grace-keeping
    ``require_admin_mutation``."""
    by_key = {(a, m, p): d for a, m, p, d in ROUTES}
    assert (label, method, path) in by_key, f"{label} {method} {path} is missing"
    calls = list(_dependency_calls(by_key[(label, method, path)]))
    assert admin_auth.require_admin_security in calls, (
        f"{label} {method} {path} must depend on require_admin_security"
    )
    assert admin_auth.require_admin_mutation not in calls


def test_device_token_reads_are_admin_reads_that_fail_closed() -> None:
    """``GET /v1/admin/device-token`` and ``GET /api/auth/device-token``
    render to a Bearer or the cookie and 501 before setup."""
    found = {}
    for app, label in ((core_app, "core"), (web_app, "web")):
        contexts = list(iter_route_contexts(app.routes))
        for rc in contexts:
            path = getattr(rc, "path", None)
            if path in ("/v1/admin/device-token", "/api/auth/device-token") and "GET" in (
                getattr(rc, "methods", None) or set()
            ):
                found[(label, path)] = list(_dependency_calls(getattr(rc, "dependant", None)))
    assert set(found) == {("core", "/v1/admin/device-token"), ("web", "/api/auth/device-token")}
    for key, calls in found.items():
        assert admin_auth.require_admin_security_read in calls, key


# ─── Household speech and personal content: paired devices only ──────────
#
# Owner decision 2026-09-26: what the household SAID, and what the house
# keeps about a PERSON, is read by a paired device — the household token or
# an admin session — and by nothing else on the LAN. Each GET below wears
# the READ half of the device tier, ``require_device_read``: the gate every
# other device-tier read takes (Documents, Files, Images, Videos), so the
# dashboard cookie and ``?device_token=`` pass exactly as they do there and
# a bare request is 401. None of them proxies a core read — each is the web
# process's own query (or a file under the config dir) — so there is no
# second hop to gate. The behaviour is driven end to end in
# test_web_speech_reads.py; this is the route-table half.

SPEECH_READS: list[tuple[str, str]] = [
    # conversation_log rows: user_text / assistant_text
    ("web", "/api/satellites/{room_id}/conversations"),
    ("web", "/api/people/{person_id}/conversations"),
    # V049 voice-match turns (admins get rows; any other device reader an empty list)
    ("web", "/api/people/{person_id}/voice-matches"),
    # voice notes: dictated speech
    ("web", "/api/satellites/{room_id}/notes"),
    ("web", "/api/people/{person_id}/notes"),
    # what the house keeps about a person (pending memories included)
    ("web", "/api/people/{person_id}/memories"),
    ("web", "/api/people/{person_id}/favorites"),
    ("web", "/api/people/{person_id}/preferences"),
    # the dashboard's text chat — titles and snippets are message text too
    ("web", "/api/chat/threads"),
    ("web", "/api/chat/threads/{thread_id}/messages"),
    ("web", "/api/chat/uploads/{token}"),
    # chat drafts (documents plan D4): the household's letters and resumes
    ("web", "/api/chat/drafts"),
    ("web", "/api/chat/drafts/{draft_id}"),
    ("web", "/api/chat/drafts/{draft_id}/export"),
    ("web", "/api/chat/threads/{thread_id}/drafts"),
    # a recording of somebody in the house saying the wake phrase
    ("web", "/api/wake-words/{wake_word_id}/clips/{name}/audio"),
    # the wake-word test's clips: synthetic voices, loaded by URL
    ("web", "/api/wake-words/{wake_word_id}/test/samples/{name}/audio"),
    # a person's followed topics (free text: the nearest cousin of
    # favorites), the stories fetched for them and their briefing
    # (security review round 7, R7-ROUTE-4)
    ("web", "/api/news/people/{person_id}/topics"),
    ("web", "/api/news/topics/{topic_id}/feeds"),
    ("web", "/api/news/people/{person_id}/items"),
    ("web", "/api/news/people/{person_id}/briefing"),
    # voice opt-outs: when and in which room each person opted out, and a
    # phone's note used to name its device id (R7-VOICE-4)
    ("web", "/api/denylist"),
    # the acquisitions queue: what the household asked to download, and
    # when (security review round 7), at both hops
    ("web", "/api/acquisitions"),
    ("core", "/v1/acquisitions"),
]

# Speech that was already gated one tier HIGHER before the decision: the
# satellite keeps a ``heard: <transcript>`` line for every utterance in the
# log ring these pull. They stay admin reads, at both hops.
SPEECH_READS_ADMIN: list[tuple[str, str]] = [
    ("core", "/v1/admin/satellite/{room_id}/logs"),
    ("web", "/api/satellites/{room_id}/logs"),
]

# Recent problems (Settings → System → Health, 2026-11-28): the last
# warnings and errors either process logged. A security-tier read at both
# hops, like the library's tag changes: an admin Bearer, 501 before setup
# (no pre-setup grace), never the cookie alone or the household token.
RECENT_PROBLEMS_READS: list[tuple[str, str]] = [
    ("core", "/v1/admin/health/recent-problems"),
    ("web", "/api/health/recent-problems"),
    # The freezes and restarts on the same page: an excerpt of a stack.
    ("core", "/v1/admin/health/freezes"),
    ("web", "/api/health/freezes"),
]

# Speech gated at the SECURITY tier: the opt-in command recordings (owner
# decision 2026-09-28) are raw audio of whoever spoke near a satellite an
# admin opted in, kept to tune end-of-turn detection. An admin reads them
# (Bearer, or the cookie for the listing and the audio), nobody before
# setup — and never the household token the reads above accept.
SPEECH_READS_SECURITY: list[tuple[str, str]] = [
    ("web", "/api/captures"),
    ("web", "/api/captures/clips/{room_id}/{capture_id}/audio"),
]

# Reads beside the list above that were deliberately LEFT OPEN — household
# state, or metadata without a word anybody said — pending an owner
# decision. Pinned open so that gating one is a recorded decision (here,
# in docs/SECURITY_PRIVACY.md and docs/API_REFERENCE.md), not a drive-by.
SPEECH_ADJACENT_LEFT_OPEN: dict[tuple[str, str], str] = {
    ("web", "/api/satellites/{room_id}/timers"): (
        "household state: a room's countdowns; rule M1 — every reminder answers without its "
        "words (masked) unless the caller passes the device check"
    ),
    ("web", "/api/timers"): (
        "every room's rows at once — Home's countdowns (owner decision 2026-09-26) and the last "
        "10 minutes of fires; rule M1 — every reminder, row or fire, answers without its words "
        "unless the caller passes the device check; rule F1 — without it each fire is cut to "
        "what Home draws (no per-room outcomes, no who-stopped-it)"
    ),
    ("web", "/api/timers/fires"): (
        "tiered INSIDE the handler (rule F1, pinned by TIERED_INSIDE below): a household "
        "credential reads the whole 7-day ledger; anyone else the last 10 minutes only, each "
        "fire cut to what Home draws, reminder words masked (M1); the words spoken are never "
        "served"
    ),
    ("web", "/api/satellites/{room_id}/timer-announcements"): (
        "a room's \"Only reminders for this device\" flag — anyone in the house may see how a "
        "room behaves (the write is device tier)"
    ),
    ("web", "/api/wake-words/{wake_word_id}/clips"): "clip names, quality metrics, an amplitude envelope — no audio",
}

# Household PRESENCE and the calendar: paired devices only too (owner
# decision 2026-10-08, WEB-15). The ``/ws/state`` handshake already needed
# a household credential because it pushes ``people.last_seen``, calendar
# titles and satellite details; these are the HTTP reads of the same state,
# which a LAN host could otherwise poll for the feed the socket withholds.
# The read half of the device tier, ``require_device_read``, exactly as the
# speech reads above take it.
HOUSEHOLD_STATE_READS: dict[tuple[str, str], str] = {
    ("web", "/api/people"): "the roster: names, last_seen_at (presence), the people.notes column",
    ("web", "/api/people/{person_id}"): "one roster row, with last_seen_at",
    ("web", "/api/people/{person_id}/sessions"): "when and in which room a person spoke",
    ("web", "/api/people/{person_id}/profiles"): "voice-sample metadata, never an embedding",
    ("web", "/api/satellites"): "every room: presence, Wi-Fi SSID, hardware, code SHA, in_call_with",
    ("web", "/api/satellites/{room_id}"): "one room's row (the kiosk's label and idle mode)",
    ("web", "/api/satellites/pending"): "a satellite being adopted: MAC, board, model",
    ("web", "/api/satellites/{room_id}/sessions"): "a room's sessions, with the person who spoke",
    ("web", "/api/calendar/events"): "the household's appointments: titles, places, descriptions",
    ("web", "/api/calendar/events/{event_id}"): "one appointment",
    # Calendars by link and phones' shared calendars (V055, 1.3.0).
    ("web", "/api/calendar/sources"): "the calendars the house reads: names, owners, phones, link hosts",
    # Household lists (V048, 2026-11-11): what the house needs to buy and do.
    ("web", "/api/lists"): "the household's lists: names and how many things are on each",
    ("web", "/api/lists/{list_id}"): "one list's items, with who added each and in which room",
    # REV-11 (2026-10-08): the siblings the first pass left open, each of
    # which still told a LAN poller when a room was in use.
    ("web", "/api/satellites/{room_id}/recently-played"): (
        "a room's play history, every play's started_at — when the room was in use"
    ),
    ("web", "/api/satellites/{room_id}/config"): (
        "whether the room's satellite is connected (200/404) and the mic, Wi-Fi and "
        "audio settings it reported; proxies the core read below"
    ),
    ("core", "/v1/admin/satellite/{room_id}/config"): "the core half of the read above",
    ("core", "/v1/stats/latency"): (
        "per-stage voice-turn timings — numbers only, but a turn count for one room "
        "over a short window says somebody just spoke there"
    ),
    ("web", "/api/stats/latency"): "proxy of the core read above (credential forwarded)",
    # SAT-HEALTH (2026-10-09): a room's health sample says whether a turn,
    # chat or call is open right now (`idle`), its SSID and gateway, and the
    # outage report what its previous life saw.
    ("core", "/v1/admin/satellite/{room_id}/health"): (
        "a room's latest health sample, 24 h summary and outage reports"
    ),
    ("web", "/api/satellites/{room_id}/health"): "proxy of the core read above (credential forwarded)",
    # Phone rooms' batteries (V040, 2026-10-25): a level and whether it is
    # on its charger say whether someone is home to plug it in.
    ("web", "/api/satellites/battery-warnings"): (
        "the phone rooms' open low-battery warnings (room, level, when)"
    ),
    ("web", "/api/satellites/{room_id}/battery-alerts"): (
        "a phone room's two low-battery switches, beside its household-tier row"
    ),
    ("web", "/api/satellites/{room_id}/quiet-hours"): (
        "a room's quiet-hours choice, beside its household-tier row"
    ),
    # Voice history (2026-10-17): no words, but how many turns are kept and
    # since when is a measure of how much the house talks.
    ("web", "/api/voice-history"): (
        "how long voice history is kept, how many turns and since when, the "
        "cleanup and delete-all jobs' counts — never what was said"
    ),
    # Listening history (V051, 2026-11-12): no songs, but how much each
    # person has listened is personal.
    ("web", "/api/music/listens/summary"): (
        "how long listening history is kept and how many songs each person "
        "has in it — never a song"
    ),
    # Up next (V053, phase P3, 2026-11-12): a browser's or phone's mix —
    # what it is playing next and whose taste it follows (a person's name).
    ("web", "/api/music/up-next/sessions/{session_id}"): (
        "a device's Up next: the songs it will play next and the person whose "
        "taste the mix follows"
    ),
    # Faces and people (1.5.0, owner 2026-11-22): who is in which photo is
    # the most sensitive thing the house keeps; guests get nothing (and
    # shared screens are refused inside, test_media_faces.py).
    ("web", "/api/faces/status"): "whether faces are on, and how many faces and people",
    ("web", "/api/faces/people"): "the people with faces, and the unnamed groups",
    ("web", "/api/faces/hidden"): "the hidden (strangers') groups; admin inside",
    ("web", "/api/faces/suggestions"): "which face groups look alike, with their faces",
    ("web", "/api/faces/groups/{group_id}"): "one group's faces: which photos, where in them",
    ("web", "/api/faces/people/{person_id}/items"): "every photo and video a person is in",
    ("web", "/api/faces/denylist"): "the forgotten faces' ids and dates; admin inside",
    # Claim approval (1.5.0): names of asking devices and of a person's
    # devices; the person's own proven devices and admins only, inside.
    ("web", "/api/people/{person_id}/claim-requests"): "a person's waiting asks: device names; approvers inside",
    ("web", "/api/people/{person_id}/devices"): "a person's phones and browsers and who approved them; inside",
    ("web", "/api/people/self-add"): "whether new people can add themselves",
}

# Faces training (1.5.0): every write is the device tier at the gate, with
# the admin-only cases (named people's merge and split, unhide, forget for
# anyone but yourself) checked inside; guests never get past the gate.
FACES_DEVICE_WRITES = [
    ("POST", "/api/faces/groups/{group_id}/name"),
    ("POST", "/api/faces/groups/{group_id}/hide"),
    ("POST", "/api/faces/face/{face_id}/confirm"),
    ("POST", "/api/faces/face/{face_id}/not-this-person"),
    ("POST", "/api/faces/merge"),
    ("POST", "/api/faces/split"),
    ("POST", "/api/faces/not-same"),
    ("POST", "/api/faces/merge/undo"),                      # admin inside
    ("POST", "/api/faces/people/{person_id}/forget"),
    ("DELETE", "/api/faces/denylist/{entry_id}"),           # admin inside
]


@pytest.mark.parametrize(("method", "path"), FACES_DEVICE_WRITES,
                         ids=[f"web {m} {p}" for m, p in FACES_DEVICE_WRITES])
def test_faces_writes_are_the_device_tier_and_refuse_shared_screens(method, path) -> None:
    from web.backend.api import faces as faces_api

    by_key = {(a, m, p): d for a, m, p, d in ROUTES}
    assert ("web", method, path) in by_key, f"web {method} {path} is missing"
    calls = list(_dependency_calls(by_key[("web", method, path)]))
    assert admin_auth.require_device in calls, f"web {method} {path} must wear require_device"
    assert faces_api.refuse_shared_screen in calls


#: The face pictures an <img> loads: the media gate (test_media_cookie.py),
#: which is the household read plus the dashboard's cookie.
FACES_MEDIA_READS = {"/api/faces/face/{face_id}/thumb"}


def test_every_faces_route_is_on_a_faces_list() -> None:
    from web.backend.api import faces as faces_api

    reads = {p for (a, p) in HOUSEHOLD_STATE_READS if p.startswith("/api/faces")}
    reads |= FACES_MEDIA_READS
    writes = {p for _m, p in FACES_DEVICE_WRITES}
    for app_label, method, path, dep in ROUTES:
        if app_label != "web" or not path.startswith("/api/faces"):
            continue
        assert path in (reads if method == "GET" else writes), f"{method} {path} is on no faces list"
        assert faces_api.refuse_shared_screen in list(_dependency_calls(dep)), path

# Up next's writes (V053, phase P3): the household device tier, never the
# guest gate (a guest has no Up next) nor an admin-only one.
UP_NEXT_DEVICE_WRITES = [
    ("POST", "/api/music/up-next/sessions"),
    ("POST", "/api/music/up-next/sessions/{session_id}/next"),
    ("POST", "/api/music/up-next/sessions/{session_id}/feedback"),
    ("PATCH", "/api/music/up-next/sessions/{session_id}"),
    # P4 (rooms): casting carries a session to a room and back; a room's
    # queue saved as a playlist is a playlist write like any other.
    ("POST", "/api/music/up-next/sessions/{session_id}/move"),
    ("POST", "/api/music/queue/{room_id}/save-playlist"),
]


@pytest.mark.parametrize(("method", "path"), UP_NEXT_DEVICE_WRITES,
                         ids=[f"web {m} {p}" for m, p in UP_NEXT_DEVICE_WRITES])
def test_up_next_writes_are_the_device_tier(method, path) -> None:
    by_key = {(a, m, p): d for a, m, p, d in ROUTES}
    assert ("web", method, path) in by_key, f"web {method} {path} is missing"
    calls = list(_dependency_calls(by_key[("web", method, path)]))
    assert admin_auth.require_device in calls, f"web {method} {path} must wear require_device"


@pytest.mark.parametrize(
    ("label", "path"), sorted(HOUSEHOLD_STATE_READS),
    ids=[f"{a} GET {p}" for a, p in sorted(HOUSEHOLD_STATE_READS)],
)
def test_presence_and_calendar_reads_need_a_paired_device(label, path) -> None:
    assert HOUSEHOLD_STATE_READS[(label, path)].strip()
    assert (label, path) not in SPEECH_ADJACENT_LEFT_OPEN
    calls = _get_gates((label, path))
    assert admin_auth.require_device_read in calls, (
        f"{label} GET {path} publishes household presence or the calendar — it "
        f"must depend on require_device_read (paired devices only)"
    )


# The response models that ARE household speech or personal content. Any
# GET on either app answering with one of them must be on SPEECH_READS (or
# SPEECH_READS_ADMIN): a new route serving ConversationTurn rows from
# somewhere else fails here instead of quietly reopening the history.
SPEECH_MODELS = (ConversationTurn, VoiceNote, Memory, Favorite)


def _get_records(app: FastAPI, label: str) -> dict[tuple[str, str], Any]:
    """``(app, path) -> route context`` for every GET route, walked the same
    way as the mutations above."""
    out: dict[tuple[str, str], Any] = {}
    for rc in iter_route_contexts(app.routes):
        path = getattr(rc, "path", None)
        if path and "GET" in (getattr(rc, "methods", None) or set()):
            out[(label, path)] = rc
    return out


GET_ROUTES = {**_get_records(core_app, "core"), **_get_records(web_app, "web")}


def _get_gates(key: tuple[str, str]) -> list[Any]:
    assert key in GET_ROUTES, f"GET {key[1]} is missing from the {key[0]} app"
    return list(_dependency_calls(getattr(GET_ROUTES[key], "dependant", None)))


@pytest.mark.parametrize(
    ("label", "path"), SPEECH_READS, ids=[f"{a} GET {p}" for a, p in SPEECH_READS]
)
def test_speech_read_needs_a_paired_device(label, path) -> None:
    calls = _get_gates((label, path))
    # require_device_media is the same gate for what a page loads BY URL
    # (it also takes the read-only media cookie, R7F-WEB-2).
    assert admin_auth.require_device_read in calls or admin_auth.require_device_media in calls, (
        f"{label} GET {path} returns household speech or personal content — it "
        f"must depend on require_device_read or require_device_media (paired devices only)"
    )


@pytest.mark.parametrize(
    ("label", "path"), SPEECH_READS_ADMIN,
    ids=[f"{a} GET {p}" for a, p in SPEECH_READS_ADMIN],
)
def test_the_log_pull_stays_an_admin_read(label, path) -> None:
    calls = _get_gates((label, path))
    assert admin_auth.require_admin_read in calls
    assert admin_auth.require_device_read not in calls, (
        f"{label} GET {path} must not drop to the household tier"
    )


@pytest.mark.parametrize(
    ("label", "path"), SPEECH_READS_SECURITY,
    ids=[f"{a} GET {p}" for a, p in SPEECH_READS_SECURITY],
)
def test_command_recordings_are_security_tier_reads(label, path) -> None:
    calls = _get_gates((label, path))
    assert admin_auth.require_admin_security_read in calls, (
        f"{label} GET {path} serves command recordings — it must depend on "
        f"require_admin_security_read (admin only, 501 before setup)"
    )
    for weaker in (admin_auth.require_device_read, admin_auth.require_device,
                   admin_auth.require_admin_read):
        assert weaker not in calls, f"{label} GET {path} must not drop to {weaker.__name__}"


@pytest.mark.parametrize(
    ("label", "path"), RECENT_PROBLEMS_READS,
    ids=[f"{a} GET {p}" for a, p in RECENT_PROBLEMS_READS],
)
def test_recent_problems_are_security_tier_reads(label, path) -> None:
    calls = _get_gates((label, path))
    assert admin_auth.require_admin_security_read in calls, (
        f"{label} GET {path} serves the house's warning lines — it must depend on "
        f"require_admin_security_read (admin only, 501 before setup)"
    )
    for weaker in (admin_auth.require_device_read, admin_auth.require_device,
                   admin_auth.require_admin_read):
        assert weaker not in calls, f"{label} GET {path} must not drop to {weaker.__name__}"


# Lyrics (V021, owner decision 2026-10-03): the household's own copy of
# copyrighted text for its songs, readable by the household tier only and
# never by an open page — unlike the library, now-playing and cover reads
# beside them, which stay open and carry no lyrics (lyrics contract [A1]).
LYRICS_READS: list[tuple[str, str]] = [
    ("web", "/api/music/library/{track_id}/lyrics"),
    ("web", "/api/music/now-playing/{room_id}/lyrics"),
    ("web", "/api/music/lyrics/status"),
]


@pytest.mark.parametrize(
    ("label", "path"), LYRICS_READS, ids=[f"{a} GET {p}" for a, p in LYRICS_READS]
)
def test_lyrics_reads_take_the_household_tier(label, path) -> None:
    calls = _get_gates((label, path))
    assert admin_auth.require_device_read in calls, (
        f"{label} GET {path} serves lyrics — it must depend on require_device_read "
        f"(the household tier), never answer an open page"
    )


@pytest.mark.parametrize(
    ("label", "path"), sorted(SPEECH_ADJACENT_LEFT_OPEN),
    ids=[f"{a} GET {p}" for a, p in sorted(SPEECH_ADJACENT_LEFT_OPEN)],
)
def test_the_reads_left_open_are_still_open(label, path) -> None:
    """Left open on purpose, pending an owner decision. If one of these
    grows a gate, move it to SPEECH_READS and say so in the docs."""
    assert SPEECH_ADJACENT_LEFT_OPEN[(label, path)].strip()
    calls = _get_gates((label, path))
    gates = {
        admin_auth.require_device_read, admin_auth.require_device,
        admin_auth.require_admin_read, admin_auth.require_admin_mutation,
    }
    assert not gates.intersection(calls), f"{label} GET {path} is gated now"


# The music library's names are open reads, like GET /api/music/library
# (lyrics contract [A1]: no lyrics, no listening history, no person). The
# Genres view (V050, owner 2026-11-12) takes the same tier as the Artists
# view beside it; pinned so a gate on one of them, or a personal field
# added to one, is a decision rather than a drift.
MUSIC_LIBRARY_READS_OPEN: dict[tuple[str, str], str] = {
    ("web", "/api/music/library"): "one page of tracks: titles, artists, albums, paths as shown",
    ("web", "/api/music/artists"): "the library's performers and their counts",
    ("web", "/api/music/artist"): "one performer's albums and track ids",
    ("web", "/api/music/genres"): "the library's genres, their counts and the genre read's progress",
    ("web", "/api/music/genre"): "one genre's name, count and track ids",
    ("web", "/api/music/library/matching"): (
        "smart matching's switch and counts only (the Music page's status line), like /library/stats"
    ),
}


@pytest.mark.parametrize(
    ("label", "path"), sorted(MUSIC_LIBRARY_READS_OPEN),
    ids=[f"{a} GET {p}" for a, p in sorted(MUSIC_LIBRARY_READS_OPEN)],
)
def test_the_music_library_reads_are_open(label, path) -> None:
    assert MUSIC_LIBRARY_READS_OPEN[(label, path)].strip()
    calls = _get_gates((label, path))
    gates = {
        admin_auth.require_device_read, admin_auth.require_device,
        admin_auth.require_admin_read, admin_auth.require_admin_mutation,
    }
    assert not gates.intersection(calls), f"{label} GET {path} is gated now"


# Open at the gate, tiered inside the handler: the route answers anyone,
# but HOW MUCH depends on the caller's device check. Rule F1 (2026-09-30):
# the timer fire ledger (V018) is 7 days of when every timer and reminder
# went off, each room's outcome and reason code (``in_call``,
# ``recording``, ``capturing``) and which room said "stop the timer" and
# when. Read whole only by the tier ``/ws/state`` admits (whose
# ``timer_fires`` push carries it whole); anyone else reads the last 10
# minutes, each fire cut to what Home's done line and the alert card
# draw. Pinned from both sides: the handler's tier here, the behaviour in
# domovoi/tests/test_web_timer_fires.py (every tier, every field).
TIERED_INSIDE: dict[tuple[str, str], str] = {
    ("web", "/api/timers/fires"): "the whole ledger to a household credential, 10 minutes cut down to anyone else",
    ("web", "/api/timers"): "its `fires` cut down for a caller without a household credential",
}

# Every result the device check can give, and whether it reads the whole
# fire ledger. The household token, an admin Bearer, the dashboard cookie
# and the pre-setup grace do (so the Android app, a paired shared screen and
# a signed-in dashboard); nothing, a stale token and a throttled source do
# not.
_FIRE_LEDGER_BY_RESULT = {
    "ok": True, "admin": True, "pre-setup": True, "cookie-only": True,
    "no-auth": False, "invalid": False, "throttled": False,
}


def test_every_device_check_result_is_placed_for_the_fire_ledger() -> None:
    assert set(_FIRE_LEDGER_BY_RESULT) == set(get_args(admin_auth.DeviceCheckResult))


@pytest.mark.parametrize(("label", "path"), sorted(TIERED_INSIDE),
                         ids=[f"{a} GET {p}" for a, p in sorted(TIERED_INSIDE)])
def test_the_fire_ledger_reads_are_open_at_the_gate(label, path) -> None:
    assert TIERED_INSIDE[(label, path)].strip()
    assert (label, path) in SPEECH_ADJACENT_LEFT_OPEN
    calls = _get_gates((label, path))
    gates = {
        admin_auth.require_device_read, admin_auth.require_device,
        admin_auth.require_admin_read, admin_auth.require_admin_mutation,
        admin_auth.require_admin_security_read,
    }
    assert not gates.intersection(calls), f"{label} GET {path} is gated now"


def test_the_fire_ledger_tier_is_the_state_socket_s(monkeypatch) -> None:
    """The handler reads whole for exactly the device-check results the
    ``/ws/state`` handshake admits — so the ``timer_fires`` push never
    reaches a caller the HTTP read would cut down, and the other way round."""
    import asyncio

    from web.backend import main as web_main
    from web.backend.api import satellites as sat_api

    handler = {r: r in sat_api._READS_FIRE_LEDGER for r in _FIRE_LEDGER_BY_RESULT}
    assert handler == _FIRE_LEDGER_BY_RESULT

    class _Ws:
        headers: dict[str, str] = {}

    async def admitted(result: str) -> bool:
        async def check(_conn, *a, **kw):
            return result
        monkeypatch.setattr(web_main.admin_auth, "check_device_request", check)
        return await web_main._authorize_state_socket(_Ws()) is not web_main._REFUSE

    socket = {r: asyncio.run(admitted(r)) for r in _FIRE_LEDGER_BY_RESULT}
    assert socket == _FIRE_LEDGER_BY_RESULT


def _answers_with(rc: Any, models: tuple[type, ...]) -> bool:
    """True when the route's response model is, or contains (``list[...]``,
    ``Optional[...]``), one of ``models``."""
    stack = [getattr(rc, "response_model", None)]
    while stack:
        t = stack.pop()
        if t is None:
            continue
        if isinstance(t, type) and issubclass(t, models):
            return True
        stack.extend(get_args(t))
    return False


def test_every_route_serving_speech_models_is_on_the_list() -> None:
    serving = {
        key for key, rc in GET_ROUTES.items() if _answers_with(rc, SPEECH_MODELS)
    }
    # Guard against the walk going blind (the parametrized tests above would
    # still pass on an empty table): the known routes must be found.
    assert ("web", "/api/people/{person_id}/conversations") in serving
    assert ("web", "/api/satellites/{room_id}/notes") in serving
    listed = set(SPEECH_READS) | set(SPEECH_READS_ADMIN)
    missing = sorted(serving - listed)
    assert not missing, (
        f"these GETs answer with household speech / personal-content models but "
        f"are not on SPEECH_READS — gate them with require_device_read: {missing}"
    )


# ─── Plugin routes: which tier each bundled-radio mutation answers to ─────
#
# Plugin routers are mounted at RUNTIME, so they are not in either app's
# static route table above. Both processes put them behind one gate body,
# ``webkit.enforce_route_tier``, which reads the tier off the route
# function: ``@device_endpoint`` (household token or admin Bearer —
# ``require_device``), ``@open_endpoint`` (nothing) or the admin default
# (``admin_required``). ``webkit.endpoint_tier`` is that same predicate,
# so walking the bundled radio plugin's REAL routers with it is walking
# what the gate will do. Moving a route between tiers is a deliberate
# edit here AND in docs/SECURITY_PRIVACY.md / docs/API_REFERENCE.md.

RADIO_ROUTE_TIERS: dict[tuple[str, str, str], str] = {
    # Listening is a household action (2026-09-25): the nearest core
    # precedents — podcast subscribe / unsubscribe, news feed attach /
    # detach, playlist delete — are all device tier.
    ("web", "POST", "/play"): "device",
    ("web", "POST", "/stations"): "device",
    ("web", "PATCH", "/stations/{station_id}"): "device",
    ("web", "DELETE", "/stations/{station_id}"): "device",
    ("web", "POST", "/stations/{station_id}/resolve-simulcast"): "device",
    ("core", "POST", "/stations/{station_id}/resolve-simulcast"): "device",
    # Playing a station in a room (1.4.0): the same household action as
    # the dashboard's other room plays.
    ("web", "POST", "/stations/{station_id}/play-in-room"): "device",
    ("core", "POST", "/stations/{station_id}/play-in-room"): "device",
    # A long server-side job, like the core's library sweeps.
    ("web", "POST", "/fcc-import"): "admin",
    ("core", "POST", "/fcc-import"): "admin",
}


def _radio_mutations() -> dict[tuple[str, str, str], Any]:
    """``(process, METHOD, path) -> endpoint`` for every mutating route on
    the radio plugin's web and core routers, walked the way the load-time
    checks walk them (``webkit.iter_plugin_routes`` — a router included
    INTO a plugin router stays nested on FastAPI >= 0.139)."""
    import sys
    from pathlib import Path

    radio_dir = Path(__file__).resolve().parents[2] / "plugins" / "radio"
    if str(radio_dir) not in sys.path:
        sys.path.insert(0, str(radio_dir))
    from domovoi_plugin_radio import core as radio_core
    from domovoi_plugin_radio import web as radio_web

    class _Ctx:  # build_router only captures these; nothing is called
        db_session_scope = None
        core = None

    routers = {
        "web": radio_web.build_router(_Ctx()),
        "core": radio_core._build_core_router(None),
    }
    from domovoi.webkit import iter_plugin_routes

    out: dict[tuple[str, str, str], Any] = {}
    for process, router in routers.items():
        for route in iter_plugin_routes([router]):
            for method in MUTATING_METHODS:
                if method in (getattr(route, "methods", None) or set()):
                    out[(process, method, route.path)] = route.endpoint
    return out


def test_every_radio_mutation_sits_on_its_declared_tier() -> None:
    from domovoi.webkit import endpoint_tier

    found = {key: endpoint_tier(fn) for key, fn in _radio_mutations().items()}
    assert set(found) == set(RADIO_ROUTE_TIERS), (
        "radio's mutating routes changed — give each new one a tier in "
        f"RADIO_ROUTE_TIERS: {sorted(set(found) ^ set(RADIO_ROUTE_TIERS))}"
    )
    wrong = {k: (found[k], want) for k, want in RADIO_ROUTE_TIERS.items() if found[k] != want}
    assert not wrong, f"(found, declared) tier mismatch: {wrong}"


def test_radio_reads_of_what_the_house_listens_to_are_device_tier() -> None:
    """The rest of radio's reads stay open: the stream a player loads by URL
    (like the other audio streams), the sidebar's count, tuner state and the
    import's progress (docs/SECURITY_PRIVACY.md)."""
    import sys
    from pathlib import Path

    radio_dir = Path(__file__).resolve().parents[2] / "plugins" / "radio"
    if str(radio_dir) not in sys.path:
        sys.path.insert(0, str(radio_dir))
    from domovoi.webkit import endpoint_tier, iter_plugin_routes
    from domovoi_plugin_radio import web as radio_web

    class _Ctx:
        db_session_scope = None
        core = None

    device = {r.path for r in iter_plugin_routes([radio_web.build_router(_Ctx())])
              if "GET" in (r.methods or set()) and endpoint_tier(r.endpoint) == "device"}
    assert device == {"/search", "/stations", "/stations/{station_id}", "/recent", "/detections"}


def test_radio_opens_nothing_to_the_whole_lan() -> None:
    """The device tier is the floor for radio: no route that changes anything
    answers a caller who holds no credential at all."""
    from domovoi.webkit import is_open_endpoint

    opened = [k for k, fn in _radio_mutations().items() if is_open_endpoint(fn)]
    assert opened == []


# ─── Satellite support sessions (1.5.0) ───────────────────────────────────
# Opening and turning the switch on are security tier (above). Turning it
# OFF only removes power: any admin. Ending one only removes power too:
# any paired household device (owner answer 6, 22 Nov). The banner's read
# is the household tier (owner answer 8); the audit list and transcripts
# are security-tier reads, Bearer only, like the command recordings.

SUPPORT_ADMIN_WRITES = [
    ("core", "POST", "/v1/admin/satellites/{satellite_id}/support/disallow"),
    ("web", "POST", "/api/satellites/{satellite_id}/support/disallow"),
]
SUPPORT_DEVICE_WRITES = [
    ("core", "POST", "/v1/admin/support-sessions/{session_id}/end"),
    ("web", "POST", "/api/support-sessions/{session_id}/end"),
]
SUPPORT_SECURITY_READS = [
    ("core", "/v1/admin/support-sessions"),
    ("core", "/v1/admin/support-sessions/{session_id}/transcript"),
    ("web", "/api/support-sessions"),
    ("web", "/api/support-sessions/{session_id}/transcript"),
    ("web", "/api/support-sessions/{session_id}/transcript.cast"),
]
SUPPORT_HOUSEHOLD_READS = [
    ("core", "/v1/admin/support-sessions/active"),
    ("web", "/api/support-sessions/active"),
]


@pytest.mark.parametrize(("label", "method", "path"), SUPPORT_ADMIN_WRITES)
def test_turning_support_sessions_off_takes_any_admin(label, method, path) -> None:
    by_key = {(a, m, p): d for a, m, p, d in ROUTES}
    calls = list(_dependency_calls(by_key[(label, method, path)]))
    assert admin_auth.require_admin_mutation in calls
    assert admin_auth.require_device not in calls


@pytest.mark.parametrize(("label", "method", "path"), SUPPORT_DEVICE_WRITES)
def test_any_household_device_may_end_a_support_session(label, method, path) -> None:
    by_key = {(a, m, p): d for a, m, p, d in ROUTES}
    calls = list(_dependency_calls(by_key[(label, method, path)]))
    assert admin_auth.require_device in calls


@pytest.mark.parametrize(("label", "path"), SUPPORT_SECURITY_READS)
def test_support_transcripts_are_security_tier_reads(label, path) -> None:
    calls = _get_gates((label, path))
    assert admin_auth.require_admin_security_read in calls
    for weaker in (admin_auth.require_device_read, admin_auth.require_device,
                   admin_auth.require_admin_read):
        assert weaker not in calls


@pytest.mark.parametrize(("label", "path"), SUPPORT_HOUSEHOLD_READS)
def test_the_support_banner_is_a_household_read(label, path) -> None:
    assert admin_auth.require_device_read in _get_gates((label, path))


# ─── Media understanding search (1.5.0, slice 2) ──────────────────────────
# What is in the family's photos and videos (captions, the words on a
# letter in a picture) is household content: paired devices only, like
# the history, never an open page.

MEDIA_HOUSEHOLD_READS = [
    ("web", "/api/media/search"),
    ("web", "/api/media/items/{item_id}/details"),
    ("web", "/api/media/items/details"),
    ("web", "/api/media-understanding"),
]


@pytest.mark.parametrize(("label", "path"), MEDIA_HOUSEHOLD_READS)
def test_media_understanding_reads_are_household_reads(label, path) -> None:
    assert admin_auth.require_device_read in _get_gates((label, path))
