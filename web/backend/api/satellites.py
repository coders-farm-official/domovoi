"""Satellite API — per-room state and scoped sub-resources.

Source-of-truth pieces:

- ``mpd_rooms`` row → exists ⇒ room is provisioned. ``last_connected_at``
  is bumped by mpd_provisioner on a fresh-process first-connect, so it's
  a coarse "last time the Domovoi server restarted and saw this Pi"
  marker, not a real-time presence ping.
- ``domovoi /v1/admin/snapshot`` → live online state + WiFi
  telemetry. Best-effort: when the core is unreachable, ``status``
  is reported as ``"offline"`` to keep the schema literal.
- Per-room MPD daemon → current song / state / elapsed for the
  ``now_playing`` field.

Sessions / conversations / notes / timers are pure DB reads scoped by
``room_id``. The announce endpoints stub out at 501 since they need
the Domovoi server's ``app.state.active_sessions`` to do TTS fanout.

Timers: every open timer read holds back a REMINDER's words (``message``
and ``label``) from a caller with no household credential — rule M1, see
``_READS_REMINDER_TEXT`` — and says so with ``masked``. Timer fire
history (V018, :mod:`web.backend.timer_fires`) is served beside them:
whole to that same tier, and to anyone else only the last 10 minutes, each
fire cut down to what Home draws — rule F1, see ``_READS_FIRE_LEDGER``.
Each room's "Only reminders for this device" flag is read (open) and
written (device tier) here.

A room's conversations and voice notes are what the household SAID, so
reading them takes a paired device (``require_device_read``, owner
decision 2026-09-26) — like the log pull, which carries the same speech
and sits one tier higher. So, since 2026-10-08, is everything that says
who is in which room or when a room is in use: the room list and a room's
row, its sessions, its play history (``/recently-played``) and its
satellite's reported config. The timer reads stay open, with rule M1.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy import text

from domovoi.room_ids import require_room_id_path
from domovoi.admin_auth import (
    AuthCheckUnavailable,
    check_admin_request,
    check_device_request,
    require_admin_mutation,
    require_admin_read,
    require_admin_security,
    require_device,
    require_device_read,
)
from domovoi import (
    command_captures,
    egress,
    quiet_hours,
    room_battery,
    satellite_health,
    wake_default,
)
from domovoi.db.repositories import notify_timers_changed
from domovoi.satellite_abilities import BOARDS_WITHOUT_VOICE

from satellite import provisioning_protocol as proto

from web.backend import satellite_adoption, timer_fires, voice_match
from web.backend.api import captures as captures_api
from web.backend.api.acquisitions import _availability as _acquisition_availability
from web.backend.api.music import _now_playing_for
from web.backend.db import session_scope
from web.backend.domovoi_client import (
    auth_forward_headers,
    bridge_response,
    delete_admin,
    get_admin,
    get_cached_snapshot,
    post_admin,
    set_cached_snapshot,
)
from web.backend.schemas import (
    AdoptRequest,
    AnnounceRequest,
    ConfigUpdateRequest,
    MicDspMarkRequest,
    MicDspRequest,
    ConversationTurn,
    DisplayRequest,
    DropInStartRequest,
    MpdPorts,
    PendingSatellite,
    RecentlyPlayed,
    RoomBattery,
    RoomBatteryAlerts,
    RoomBatteryAlertsUpdate,
    RoomBatteryWarning,
    RoomBatteryWarnings,
    RoomWakeWord,
    RoomQuietHours,
    RoomQuietHoursUpdate,
    RoomLabelRequest,
    RoomVoiceRequest,
    Satellite,
    SatelliteApproveRequest,
    SatelliteDevice,
    SatelliteDisplay,
    SpareDeviceEnrolRequest,
    SatellitePairing,
    SatelliteUpgrade,
    Session,
    Timer,
    TimerAnnouncements,
    TimerAnnouncementsUpdate,
    TimerFire,
    TimerFireList,
    TimerList,
    VoiceNote,
    VolumeRequest,
    WifiStatus,
)

log = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/satellites", tags=["satellites"],
    dependencies=[Depends(require_room_id_path)],
)

# Every timer in the house, whatever room it was set in — including the
# ones set with no room at all, which no per-room route can name. Beside
# the per-room routes below so both share one row shape (_timer_from_row).
timers_router = APIRouter(prefix="/api/timers", tags=["timers"])


# ─── List + detail ─────────────────────────────────────────────────────────
#
# Household state, read by a paired device (owner decision 2026-10-08,
# WEB-15): each row carries the room's presence, its Wi-Fi SSID, hardware,
# the code SHA it synced, who it is in a call with; a pending adoption
# carries the device's MAC, board and model; a room's session list says
# when (and, by ``person_id``, who) spoke there. The ``/ws/state`` push of
# the same state already needed a household credential. The READ half of
# the device tier — the household token or an admin Bearer, the dashboard
# cookie, or ``?device_token=`` — with the pre-setup grace. The video
# satellite's kiosk (``display.html``) reads ``/{room_id}`` for its label
# and idle mode, so it is paired by its URL (``&device_token=``) and falls
# back to its defaults until it is.
READ = [Depends(require_device_read)]


@router.get("", response_model=list[Satellite], dependencies=READ)
async def list_satellites() -> list[Satellite]:
    rooms = await _list_rooms()
    snapshot = get_cached_snapshot() or {}
    pairings = await _list_pairings()
    meta = await _list_satellite_meta()
    captures = await command_captures.opted_in_rooms_or_empty()
    own_only = await _own_only_rooms_or_empty()
    heard = await _last_heard_or_empty()
    wake_phrases = await _wake_phrases_or_empty()
    batteries = await _batteries_or_empty()
    wake_facts = await _room_wake_facts_or_empty()
    return [
        await _satellite_for(r, snapshot, pairings, meta, captures, own_only=own_only, heard=heard,
                             wake_phrases=wake_phrases, batteries=batteries,
                             wake_facts=wake_facts)
        for r in rooms
    ]


# ─── Phone rooms' batteries (V040, domovoi/room_battery.py) ───────────────
#
# Declared BEFORE /{room_id} so "battery-warnings" is never read as a room.


@router.get("/battery-warnings", response_model=RoomBatteryWarnings, dependencies=READ)
async def list_battery_warnings() -> RoomBatteryWarnings:
    """The open low-battery warnings of the phone rooms whose "Notify when
    the battery is low" is on, oldest first: what the phones' notification
    and the dashboard's notice say ("Den is at 15%. Plug it in."). A
    warning closes when its room goes on its charger. Household tier, like
    the room list it summarises. Empty when V040 is missing."""
    try:
        async with session_scope() as s:
            rows = await room_battery.open_warnings(s, notify_only=True)
    except Exception as e:  # noqa: BLE001 — V040 missing
        log.debug("battery warnings unavailable: %s", e)
        return RoomBatteryWarnings()
    return RoomBatteryWarnings(warnings=[RoomBatteryWarning(**room_battery.warning_json(r)) for r in rows])


@router.get("/announcements/held", dependencies=[Depends(require_device)])
async def held_announcements(
    request: Request, ref: list[str] = Query(default=[], max_length=50),
):
    """What became of announcements that waited for a room's call: the refs
    the announce routes gave in ``held``. ``state`` is waiting, said,
    not_said (``notice`` is the sentence to show) or unknown."""
    query = urlencode([("ref", r) for r in ref])
    status, payload = await get_admin(
        f"/v1/admin/announce/held?{query}", headers=auth_forward_headers(request))
    return bridge_response(status, payload)


# ─── USB adoption (declared BEFORE /{room_id} so "pending" is never
#     captured as a room id) ────────────────────────────────────────────────


@router.get("/pending", response_model=list[PendingSatellite], dependencies=READ)
async def list_pending() -> list[PendingSatellite]:
    """Unprovisioned satellites currently presenting a USB adoption volume
    on the Domovoi server. Empty when the feature is off. MACs are matched
    against the inventory so a re-plugged device shows what it already is."""
    pending = await satellite_adoption.snapshot_pending()
    meta = await _list_satellite_meta()
    by_mac = {
        row["mac"]: rid
        for rid, row in meta.items()
        if row.get("mac")
    }
    out: list[PendingSatellite] = []
    for p in pending:
        model = PendingSatellite(**p)
        if model.mac and model.mac in by_mac:
            model.already_adopted_as = by_mac[model.mac]
        out.append(model)
    return out


@router.post(
    "/pending/{pending_id}/adopt",
    # Writes Wi-Fi credentials to a device and mints its pairing token —
    # security-tier: Bearer-only, 501 before setup (the core preseed
    # applies the same gate; credentials are forwarded).
    dependencies=[Depends(require_admin_security)],
)
async def adopt_pending(pending_id: str, body: AdoptRequest, request: Request):
    """Adopt a pending satellite: validate the room name, preseed pairing on
    the core (raw token returned once), and write the provision file onto
    the device's volume. 410 when the device vanished mid-flow; 409 on a
    room-name collision (or a `force` for a different physical device)."""
    mount = satellite_adoption.mount_for(pending_id)
    if mount is None:
        # The scan cache may simply be older than the plug-in — rescan once.
        satellite_adoption.invalidate_cache()
        await satellite_adoption.snapshot_pending()
        mount = satellite_adoption.mount_for(pending_id)
    if mount is None:
        raise HTTPException(
            status_code=410, detail="device no longer present (unplugged?)"
        )

    # Re-read + validate the device info NOW — the nonce must still match
    # (a reboot mid-adopt re-nonces and this pending_id goes stale).
    try:
        import json as _json

        info = proto.validate_device_info(
            _json.loads((mount / proto.DEVICE_INFO_NAME).read_text(encoding="utf-8"))
        )
    except (OSError, ValueError, proto.ProvisionInvalid):
        raise HTTPException(
            status_code=410, detail="device no longer present (unplugged?)"
        )
    if info["nonce"] != pending_id:
        raise HTTPException(
            status_code=409, detail="device re-announced itself — refresh and retry"
        )

    # Room-name collisions: any existing mpd_rooms / pairing / inventory row
    # blocks a fresh adopt. `force` is allowed ONLY when the existing
    # inventory row belongs to THIS physical device (MAC match) — the
    # wifi_failed retry / re-provision path.
    meta = await _list_satellite_meta()
    rooms = {r["room_id"] for r in await _list_rooms()}
    pairings = await _list_pairings()
    exists = body.room_id in rooms or body.room_id in pairings or body.room_id in meta
    room_label = body.room_label
    if exists:
        row_mac = (meta.get(body.room_id) or {}).get("mac")
        same_device = bool(info["mac"] and row_mac and info["mac"] == row_mac)
        if not (body.force and same_device):
            raise HTTPException(
                status_code=409,
                detail=f"room {body.room_id!r} already exists",
            )
        if not (room_label or "").strip():
            # The wifi_failed retry ("Re-enter Wi-Fi") sends no label: keep
            # the room's own name, which the preseed would otherwise reset
            # to the room's id (F-027).
            room_label = (meta.get(body.room_id) or {}).get("room_label")

    status, payload = await post_admin(
        f"/v1/admin/satellites/{body.room_id}/pairing/preseed",
        {
            "sat_type": info["sat_type"],
            "room_label": room_label,
            "hardware": info.get("model"),
            "board": info.get("board"),
            "mac": info.get("mac"),
            "force": body.force,
        },
        headers=auth_forward_headers(request),
    )
    if status != 200 or not isinstance(payload, dict) or "token" not in payload:
        return bridge_response(status, payload)

    doc = proto.build_provision(
        nonce=pending_id,
        room_id=body.room_id,
        domovoi_url=satellite_adoption.advertised_domovoi_url(),
        sat_type=info["sat_type"],
        device_profile=body.device_profile,
        pairing_token=payload["token"],
        wifi_ssid=body.wifi_ssid,
        wifi_psk=body.wifi_psk,
        wifi_country=body.wifi_country,
        wifi_hidden=body.wifi_hidden,
        tz=_server_tz(),
        initial_volume=body.initial_volume,
    )
    try:
        await asyncio.to_thread(satellite_adoption.write_provision, mount, doc)
    except OSError:
        # The drive vanished between validation and write — roll back the
        # preseed so no orphaned waiting room lingers.
        await delete_admin(
            f"/v1/admin/satellites/{body.room_id}",
            headers=auth_forward_headers(request),
        )
        raise HTTPException(
            status_code=410, detail="device no longer present (unplugged?)"
        )
    # Nothing sensitive is logged: room + pending id only.
    log.info("adoption: provisioned room=%s pending=%s", body.room_id, pending_id)
    satellite_adoption.invalidate_cache()
    return {"room_id": body.room_id, "status": "provisioned"}


def _server_tz() -> str | None:
    """The server's IANA zone name for the device's timedatectl.

    Used to depend on the optional tzlocal package, which nobody installs —
    so every provision went out with ``tz: null`` and every satellite kept
    Pi OS's Europe/London. The core's resolver reads the host directly and
    never needs an extra. Best-effort — null skips the step on the device,
    which then takes the zone from ``/v1/time`` once it is on the network.
    """
    try:
        from domovoi.host_time import local_timezone_name

        return local_timezone_name()
    except Exception:
        return None


# Upgrade all satellites (domovoi/satellite_update_all.py): the status for
# Settings → About & updates, the "upgrade them all" press, and the choice
# made with a house update. Same tiers at both hops; the run lives in the
# core, so a web restart doesn't end it.
@router.get("/update-all", dependencies=READ)
async def update_all_status(request: Request):
    status, payload = await get_admin(
        "/v1/admin/satellites/update-all", headers=auth_forward_headers(request),
    )
    return bridge_response(status, payload)


@router.post("/update-all", dependencies=[Depends(require_admin_security)])
async def update_all_start(request: Request):
    status, payload = await post_admin(
        "/v1/admin/satellites/update-all", {}, headers=auth_forward_headers(request),
    )
    return bridge_response(status, payload)


@router.post("/update-all/stop", dependencies=[Depends(require_admin_security)])
async def update_all_stop(request: Request):
    status, payload = await post_admin(
        "/v1/admin/satellites/update-all/stop", {}, headers=auth_forward_headers(request),
    )
    return bridge_response(status, payload)


class _AfterUpdateRequest(BaseModel):
    enabled: bool


@router.post("/update-all/after-update", dependencies=[Depends(require_admin_security)])
async def update_all_after_update(body: _AfterUpdateRequest, request: Request):
    status, payload = await post_admin(
        "/v1/admin/satellites/update-all/after-update", {"enabled": body.enabled},
        headers=auth_forward_headers(request),
    )
    return bridge_response(status, payload)


@router.get(
    "/approvals",
    # CORE-3 — an admin READ at this hop too: the list names the rooms a
    # household is about to bind devices to. The core gate would catch an
    # anonymous caller anyway (the credential is forwarded); this one says
    # so without a round trip.
    dependencies=[Depends(require_admin_read)],
)
async def list_approvals(request: Request):
    """Satellites waiting on a human. Declared BEFORE /{room_id} so the
    path parameter can't shadow it. Codes are not part of the response:
    the operator reads the code off the device."""
    return bridge_response(
        *await get_admin(
            "/v1/admin/satellites/approvals",
            headers=auth_forward_headers(request),
        )
    )


@router.get(
    "/join-problems",
    # Admin READ at both hops: the lines name rooms and the addresses
    # devices dialled. Declared BEFORE /{room_id}, like /approvals.
    dependencies=[Depends(require_admin_read)],
)
async def list_join_problems(request: Request):
    """Why room devices could not join lately, in plain words, newest first
    (``{"problems": [{kind, subject, text, count, at}]}``): the reasons only
    the server knows, so Settings → Rooms can say them instead of the
    room's ring just staying red."""
    return bridge_response(
        *await get_admin(
            "/v1/admin/satellites/join-problems",
            headers=auth_forward_headers(request),
        )
    )


# ─── spare devices: the enrolment payload and the install command ─────────
#
# Settings → Rooms → "Add a spare device" (S1, 2026-10-13). One payload,
# `domovoi-room:1?core=…&fp=…&room=…` (satellite/enrolment.py), shown two
# ways: inside a one-line Linux install command, and as a QR code for a
# phone's room mode. It carries no secret — the device still has to be
# approved with its code below — so what this route hands out is an
# address, a public fingerprint and the digest of public code.


def _advertised_core_http() -> str:
    """The core's base URL as other devices on the LAN dial it: the same
    address USB adoption writes into a Pi (SATELLITE_ADOPTION_ADVERTISE_URL,
    `auto` by default), as http(s)."""
    ws = satellite_adoption.advertised_domovoi_url()
    scheme, sep, rest = ws.partition("://")
    return ("https" if scheme == "wss" else "http") + sep + rest


def install_command(core: str, bundle_sha256: str, payload: str) -> str:
    """The one line the dashboard shows for a Linux laptop. It downloads the
    satellite bundle from the core, runs it only if its SHA-256 is the one
    quoted here, and hands the payload to satellite/scripts/install-pc.sh,
    which makes the core prove its fingerprint before writing anything.
    wget first (on every Debian and Ubuntu desktop), curl if it is not."""
    import shlex

    url = f"{core.rstrip('/')}/v1/satellite-code/bundle.tar.gz"
    q = shlex.quote
    return (
        'd=$(mktemp -d) && { wget -qO "$d/s.tgz" ' + q(url)
        + ' || curl -fsSLo "$d/s.tgz" ' + q(url) + '; }'
        + ' && echo ' + q(f"{bundle_sha256}  ") + '"$d/s.tgz" | sha256sum -c --quiet -'
        + ' && tar -xzf "$d/s.tgz" -C "$d"'
        + ' && bash "$d/satellite/scripts/install-pc.sh" ' + q(payload)
    )


#: Every character Windows PowerShell takes for a single quote: the ASCII
#: one and the typographic ones (U+2018 to U+201B, which a phone's keyboard
#: types in a room name). Security review of wf/sat-windows: doubling only
#: the ASCII one let a typographic apostrophe end the string.
_PS_SINGLE_QUOTES = "'\u2018\u2019\u201a\u201b"


def _ps_quote(value: str) -> str:
    """A PowerShell single-quoted string literal: every character PowerShell
    reads as a single quote is doubled (one of a pair is a literal), so no
    value can end the string early."""
    return "'" + "".join(c + c if c in _PS_SINGLE_QUOTES else c for c in value) + "'"


def install_command_windows(core: str, bundle_sha256: str, payload: str) -> str:
    """The one line the dashboard shows for a Windows laptop, to paste into
    Windows PowerShell or Terminal. The same trust model as the Linux one:
    it downloads the satellite bundle from the core into a new temp folder,
    stops before running anything unless the bundle's SHA-256 is the one
    quoted here, unpacks it with Windows' own tar.exe, and runs
    satellite/scripts/install-windows.ps1 with the payload — which refuses
    a PC that runs the Domovoi server, makes the core prove its
    fingerprint before writing anything, and installs per-user with no
    administrator rights. ``-ExecutionPolicy Bypass`` applies to that one
    PowerShell process only (a command typed at the prompt is not subject
    to the policy at all); it never changes the machine's setting, and a
    policy set by Group Policy still wins."""
    url = f"{core.rstrip('/')}/v1/satellite-code/bundle.tar.gz"
    q = _ps_quote
    return (
        r"& { $ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'; "
        r"$d=Join-Path $env:TEMP ('domovoi-'+[guid]::NewGuid().ToString('N')); "
        r"$null=New-Item -ItemType Directory -Path $d; "
        + f"Invoke-WebRequest -UseBasicParsing -Uri {q(url)} " + r'-OutFile "$d\s.tgz"; '
        + r'if ((Get-FileHash -Algorithm SHA256 -LiteralPath "$d\s.tgz").Hash -ne ' + q(bundle_sha256) + ") "
        + r"{ throw 'This is not the download the dashboard expected (Domovoi was updated, or it was "
        r"changed on the way). Nothing was run: make a new command in the dashboard.' }; "
        r'& "$env:SystemRoot\System32\tar.exe" -xzf "$d\s.tgz" -C $d; '
        r'& "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile '
        r'-ExecutionPolicy Bypass -File "$d\satellite\scripts\install-windows.ps1" '
        + q(payload) + " }"
    )


async def _windows_runtime(request: Request) -> dict[str, Any] | None:
    """Whether the core holds the Windows satellite's Python and wheels
    (domovoi/satellite_windows.py), or None from a core that doesn't say."""
    status, doc = await get_admin("/v1/admin/satellite-windows", headers=auth_forward_headers(request))
    return doc if status == 200 and isinstance(doc, dict) else None


async def _windows_setup(request: Request, payload: str, core: str) -> dict[str, Any] | None:
    """The double-click Setup's half of the Windows column (2026-10-21,
    domovoi/satellite_setup.py): a setup code for this room's payload
    (live 24 hours; the same one again while it lives), the links that
    download the Setup from the core named so it carries the code, and
    whether the core holds the Setup at all. None from a core that has no
    setup codes (the card then shows the PowerShell command only)."""
    headers = auth_forward_headers(request)
    status, made = await post_admin("/v1/admin/satellite-setup/codes", {"payload": payload}, headers=headers)
    if status != 200 or not isinstance(made, dict) or not made.get("code"):
        return None
    status, held = await get_admin("/v1/admin/satellite-setup", headers=headers)
    base = core.rstrip("/")
    return {
        "code": made["code"],
        "code_display": made.get("code_display"),
        "expires_at": made.get("expires_at"),
        "server": made.get("server"),
        "file_name": made.get("file_name"),
        "download_url": base + str(made.get("download_path") or ""),
        "short_url": base + str(made.get("short_path") or ""),
        "setup": held if status == 200 and isinstance(held, dict) else None,
    }


async def _linux_runtime(request: Request) -> dict[str, Any] | None:
    """Whether the core holds the Linux satellite's own Python
    (domovoi/satellite_linux.py: for computers whose python3 won't do), or
    None from a core that doesn't say."""
    status, doc = await get_admin("/v1/admin/satellite-linux", headers=auth_forward_headers(request))
    return doc if status == 200 and isinstance(doc, dict) else None


async def _room_in_use(room_id: str) -> str | None:
    """Why a new device can't simply take this room, or None."""
    rooms = {r["room_id"] for r in await _list_rooms()}
    pairings = await _list_pairings()
    if room_id in pairings:
        return (f"{room_id} is already paired with a device: the new one will be refused "
                "until that room is removed (or its pairing reset) — or pick another name")
    if room_id in rooms:
        return (f"{room_id} already exists: remove it first if this device replaces "
                "the one that was there, or pick another name")
    return None


async def _enrolment_for(body: SpareDeviceEnrolRequest, request: Request):
    """``(payload, parsed, digest)`` for the room in ``body``: this core's
    fingerprint (from its health answer), the address a device on the LAN
    dials (``body.core`` or the advertised one), the satellite bundle's
    digest. Or the response to send instead: 503 when the core is not
    answering with its identity, 422 ``{reason, message}`` for a room name
    or an address the payload can't carry."""
    from satellite import enrolment

    status, health = await get_admin("/v1/health", headers=auth_forward_headers(request))
    identity = health.get("identity") if status == 200 and isinstance(health, dict) else None
    fingerprint = identity.get("fingerprint") if isinstance(identity, dict) else None
    if not fingerprint:
        raise HTTPException(status_code=503, detail="the Domovoi server is not answering with its identity")
    status, digest = await get_admin("/v1/satellite-code/bundle.sha256",
                                     headers=auth_forward_headers(request))
    if status != 200 or not isinstance(digest, dict) or not digest.get("sha256"):
        return bridge_response(status if status != 200 else 503, digest)
    core = (body.core or "").strip() or _advertised_core_http()
    name = (body.room or "").strip()
    in_room: str | None = None
    if body.in_room:
        # One more satellite for an existing room: the core picks a device
        # name no other device has ("Kitchen 2") and remembers the
        # invitation, so even an app that ignores `in=` lands in the room
        # on approval (domovoi/room_invites.py).
        status, made = await post_admin(
            f"/v1/admin/rooms/{body.in_room}/invite", {"name": name or None},
            headers=auth_forward_headers(request))
        if status != 200 or not isinstance(made, dict) or not made.get("name"):
            return bridge_response(status if status != 200 else 503, made)
        name, in_room = made["name"], body.in_room
    if not name:
        raise HTTPException(status_code=422, detail={"reason": "missing_room",
                                                     "message": "name the room"})
    try:
        payload = enrolment.build(core, fingerprint, name, in_room=in_room)
        parsed = enrolment.parse(payload)
    except enrolment.EnrolmentError as e:
        raise HTTPException(status_code=422, detail={"reason": e.reason, "message": str(e)}) from None
    return payload, parsed, digest


@router.post(
    "/enrolment",
    # An admin's: this is how a device is invited into the house (it is
    # still approved separately, with its code). Nothing is written, but it
    # is an admin action and a POST, so it takes the admin write gate.
    dependencies=[Depends(require_admin_mutation)],
)
async def spare_device_enrolment(body: SpareDeviceEnrolRequest, request: Request):
    """The enrolment payload for a spare device, the install command for a
    Linux laptop, and the parts the page shows beside them (the room id the
    device will connect as, the fingerprint to compare with Settings →
    About, a warning when the room is taken). 422 for a room name or an
    address the payload can't carry — one off the home network included,
    so a loopback address found on a box with no LAN is said, not handed
    out (``{reason, message}``); 503
    when the Domovoi server is not answering or has no identity; 423 while
    the container guard holds the satellite channel."""
    from satellite import enrolment

    made = await _enrolment_for(body, request)
    if not isinstance(made, tuple):
        return made
    payload, parsed, digest = made
    return {
        "payload": payload,
        # What the QR code carries: the server's join page with the payload
        # as its fragment, so a phone's own camera opens a page that hands
        # out the app (domovoi/main.py GET /join); the app's scanner reads
        # the payload out of it.
        "join_url": enrolment.join_link(payload),
        "room": parsed.room,
        "room_id": parsed.room_id,
        # The existing room it joins (`in=`), None for a room of its own.
        "in_room": parsed.in_room,
        "core": parsed.core,
        "fingerprint": parsed.fp,
        "bundle_sha256": digest["sha256"],
        "bundle_size": digest.get("size"),
        "command": install_command(parsed.core, digest["sha256"], payload),
        "command_windows": install_command_windows(parsed.core, digest["sha256"], payload),
        "windows_setup": await _windows_setup(request, payload, parsed.core),
        "windows_runtime": await _windows_runtime(request),
        "android_app": await _android_app_for_a_phone(request),
        "linux_runtime": await _linux_runtime(request),
        "usb_stick": await _usb_stick_for_the_card(request),
        # A fresh device name for an existing room is never in use.
        "conflict": None if parsed.in_room else await _room_in_use(parsed.room_id),
    }


# ─── the Android app this server hands out (2026-10-15) ───────────────────
# domovoi/android_app.py on the core: the release android/release.json pins,
# fetched from GitHub or uploaded by an admin, served to phones from the
# join page. These routes are the dashboard's side of it.


async def _android_app_for_a_phone(request: Request) -> dict[str, Any] | None:
    """The admin view of the app on the core, for the card's phone column,
    or None from a core that doesn't say. Read only: the app comes at
    install (owner decision 2026-11-15, scripts/linux/provision.sh), else
    when an admin presses the card's button, never because a code was made;
    the card offers the phone's QR code only once ``ready`` says a phone can install
    it from here."""
    status, doc = await get_admin("/v1/admin/android-app", headers=auth_forward_headers(request))
    return doc if status == 200 and isinstance(doc, dict) else None


@router.get(
    "/android-app",
    # What this server holds of the app, the fetch's state: the admin card's.
    dependencies=[Depends(require_admin_read)],
)
async def android_app_status(request: Request):
    """The release the server hands out (``release`` null before the first),
    per ABI whether it holds a checked copy, ``missing``, the sizes,
    ``fetch`` and ``internet_off``."""
    status, doc = await get_admin("/v1/admin/android-app", headers=auth_forward_headers(request))
    return bridge_response(status, doc) if status != 200 else doc


@router.post(
    "/android-app/fetch",
    # An admin's button press downloads the release's APKs from GitHub,
    # each held to android/release.json and its signature. The only other
    # first download is the install's (owner decision 2026-11-15:
    # scripts/linux/provision.sh, the phone-app step); the core's own
    # refresh after an update only keeps the release on the server current
    # (domovoi/android_app.py).
    dependencies=[Depends(require_admin_mutation)],
)
async def android_app_fetch(request: Request):
    """Start fetching the app onto the core."""
    status, doc = await post_admin("/v1/admin/android-app/fetch", headers=auth_forward_headers(request))
    return bridge_response(status, doc) if status != 200 else doc


@router.post(
    "/android-app/upload",
    # An admin hands the server one of the release's APKs (no internet, a
    # slow line). Streamed through to the core, which keeps it only if it
    # is one of the release's files, signed by the release key.
    dependencies=[Depends(require_admin_mutation)],
)
async def android_app_upload(request: Request):
    """Pass one APK (multipart ``file``) through to the core without
    holding it here; the core's answer comes back verbatim (422 with the
    reason when the file is not one the release names)."""
    import httpx
    from fastapi.responses import JSONResponse

    from web.backend.domovoi_client import domovoi_url

    content_type = request.headers.get("content-type") or ""
    if not content_type.lower().startswith("multipart/form-data"):
        raise HTTPException(status_code=415, detail="send the APK as a file upload")
    headers = auth_forward_headers(request)
    headers["Content-Type"] = content_type
    declared = request.headers.get("content-length")
    if declared and declared.isdigit():
        headers["Content-Length"] = declared
    url = f"{domovoi_url().rstrip('/')}/v1/admin/android-app/upload"
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, read=600.0, write=600.0)) as client:
            r = await client.post(url, content=request.stream(), headers=headers)
    except httpx.HTTPError as e:
        log.warning("android app upload to the core failed: %s", e)
        raise HTTPException(status_code=502, detail="the Domovoi server did not take the upload") from None
    try:
        payload: Any = r.json()
    except ValueError:
        payload = {"detail": r.text[:500]}
    return JSONResponse(status_code=r.status_code, content=payload)


@router.get(
    "/windows-runtime",
    # What this server holds for Windows laptops; an admin's business, like
    # the card that shows it.
    dependencies=[Depends(require_admin_read)],
)
async def windows_runtime_status(request: Request):
    """Whether the core holds every file of the Windows satellite's runtime
    (``ready``, ``missing``, ``bytes_total``, ``bytes_cached``, ``fetch``)."""
    status, doc = await get_admin("/v1/admin/satellite-windows", headers=auth_forward_headers(request))
    return bridge_response(status, doc) if status != 200 else doc


@router.post(
    "/windows-runtime/fetch",
    # The server downloads ~95 MB from python.org and PyPI on an admin's
    # word, every file held to its pin; refused when internet access is off.
    dependencies=[Depends(require_admin_mutation)],
)
async def windows_runtime_fetch(request: Request):
    """Start fetching the Windows satellite's runtime onto the core."""
    status, doc = await post_admin("/v1/admin/satellite-windows/fetch", headers=auth_forward_headers(request))
    return bridge_response(status, doc) if status != 200 else doc


@router.get(
    "/windows-setup",
    # Whether this server holds the Windows satellite Setup; the card's.
    dependencies=[Depends(require_admin_read)],
)
async def windows_setup_status(request: Request):
    """Whether the core holds ``DomovoiSatelliteSetup.exe`` (``ready``,
    ``size``, ``release``, ``internet_off``, ``fetch``)."""
    status, doc = await get_admin("/v1/admin/satellite-setup", headers=auth_forward_headers(request))
    return bridge_response(status, doc) if status != 200 else doc


@router.post(
    "/windows-setup/fetch",
    # The server downloads the Setup (a few MB) from Domovoi's GitHub
    # release on an admin's word, held to that release's SHA256SUMS;
    # refused when internet access is off.
    dependencies=[Depends(require_admin_mutation)],
)
async def windows_setup_fetch(request: Request):
    """Start fetching the Windows satellite Setup onto the core."""
    status, doc = await post_admin("/v1/admin/satellite-setup/fetch", headers=auth_forward_headers(request))
    return bridge_response(status, doc) if status != 200 else doc


@router.get(
    "/linux-runtime",
    # What this server holds for Linux laptops whose own Python won't do;
    # an admin's business, like the card that shows it.
    dependencies=[Depends(require_admin_read)],
)
async def linux_runtime_status(request: Request):
    """Whether the core holds the Linux satellite's own Python (``ready``,
    ``pythons``, ``missing``, ``bytes_total``, ``bytes_cached``, ``fetch``)."""
    status, doc = await get_admin("/v1/admin/satellite-linux", headers=auth_forward_headers(request))
    return bridge_response(status, doc) if status != 200 else doc


@router.post(
    "/linux-runtime/fetch",
    # The server downloads ~65 MB from GitHub on an admin's word, every
    # file held to its pin; refused when internet access is off.
    dependencies=[Depends(require_admin_mutation)],
)
async def linux_runtime_fetch(request: Request):
    """Start fetching the Linux satellite's own Python onto the core."""
    status, doc = await post_admin("/v1/admin/satellite-linux/fetch", headers=auth_forward_headers(request))
    return bridge_response(status, doc) if status != 200 else doc


# ─── old computers: the room stick (2026-10-16) ───────────────────────────
# domovoi/usb_stick/ on the core: "Prepare the stick" downloads Debian's
# netinst there the first time and re-packs it with the room's code; the
# image, its Raspberry Pi Imager list and manifest are then served by the
# core (/v1/usb-stick/<id>/...). These routes are the dashboard's side.


async def _usb_stick_for_the_card(request: Request) -> dict[str, Any] | None:
    """The core's room-stick status for the card's old-computer column, or
    None from a core that doesn't say. Read only: a stick is prepared only
    when an admin presses "Prepare the stick"."""
    status, doc = await get_admin("/v1/admin/usb-stick", headers=auth_forward_headers(request))
    return doc if status == 200 and isinstance(doc, dict) else None


@router.get(
    "/usb-stick",
    # The card's: Debian's image, what this server can do now, the job and
    # the finished sticks with their links. An admin's business.
    dependencies=[Depends(require_admin_read)],
)
async def usb_stick_status(request: Request):
    """``debian`` (cached or not), ``refusal`` (why a stick can't be
    prepared now, or null), ``job`` (stage, progress, the last result,
    which stays until the next try) and ``builds``."""
    status, doc = await get_admin("/v1/admin/usb-stick", headers=auth_forward_headers(request))
    return bridge_response(status, doc) if status != 200 else doc


@router.post(
    "/usb-stick",
    # It downloads ~790 MB from Debian the first time and writes a ~790 MB
    # image on the server, and the stick it makes erases a computer: an
    # admin's write, like the enrolment code it carries.
    dependencies=[Depends(require_admin_mutation)],
)
async def usb_stick_prepare(body: SpareDeviceEnrolRequest, request: Request):
    """Prepare a room stick for ``room``: the same enrolment payload the
    spare-device card shows, handed to the core, which builds the image in
    the background. Answers at once (``started`` and the status) or 409
    ``{reason, message}`` when it can't start (internet "never" without
    Debian's image, short of disk, no xorriso, one already being made);
    ``conflict`` says when the room is taken, as for the other devices."""
    made = await _enrolment_for(body, request)
    if not isinstance(made, tuple):
        return made
    payload, parsed, _digest = made
    status, doc = await post_admin("/v1/admin/usb-stick/build", {"payload": payload},
                                   timeout=120.0, headers=auth_forward_headers(request))
    if status != 200 or not isinstance(doc, dict):
        return bridge_response(status, doc)
    return {**doc, "room": parsed.room, "room_id": parsed.room_id, "core": parsed.core,
            "conflict": await _room_in_use(parsed.room_id)}


@router.delete(
    "/usb-stick/{build_id}",
    dependencies=[Depends(require_admin_mutation)],
)
async def usb_stick_delete(build_id: str, request: Request):
    """Remove a finished stick's image from the server (about 800 MB)."""
    import re

    if not re.fullmatch(r"[A-Za-z0-9_-]{32}", build_id):
        raise HTTPException(status_code=404, detail="no such stick")
    status, doc = await delete_admin(f"/v1/admin/usb-stick/builds/{build_id}",
                                     headers=auth_forward_headers(request))
    return bridge_response(status, doc) if status != 200 else doc


@router.post(
    "/approvals/{room_id}/approve",
    # Security tier at both hops (REV-32): Bearer-only, 501 before setup —
    # approving binds a room to a device for good.
    dependencies=[Depends(require_admin_security)],
)
async def approve_satellite(
    room_id: str, request: Request, body: SatelliteApproveRequest
):
    """Approve a pending satellite — writes the pairing that binds this room
    to this device. Admin-gated at both hops, and the core compares the
    code the operator typed before it binds anything (400 without one, 403
    on a mismatch, 429 once a room has been tried too often)."""
    return bridge_response(
        *await post_admin(
            f"/v1/admin/satellites/approvals/{room_id}/approve",
            {"code": body.code, "room_id": body.room_id,
             "new_room_name": body.new_room_name},
            headers=auth_forward_headers(request),
        )
    )


@router.post(
    "/approvals/{room_id}/reject",
    dependencies=[Depends(require_admin_security)],
)
async def reject_satellite(room_id: str, request: Request):
    """Drop a pending request. The device keeps retrying until it is
    approved or powered off."""
    return bridge_response(
        *await post_admin(
            f"/v1/admin/satellites/approvals/{room_id}/reject",
            {},
            headers=auth_forward_headers(request),
        )
    )


@router.delete(
    "/{room_id}",
    # Security tier at both hops: Bearer-only, 501 before setup.
    dependencies=[Depends(require_admin_security)],
)
async def delete_satellite(room_id: str, request: Request, purge: bool = False):
    """Remove a satellite and release its room name.

    Default: a never-connected (`waiting`) room - inventory row + preseeded
    pairing; the core 409s once the room has actually connected.
    ``purge=true``: retire a room that DID connect, dropping its pairing,
    any pending approval, and its MPD instance, which is what frees the name
    for reuse. The core refuses to purge a room whose satellite is connected
    right now."""
    from urllib.parse import quote

    status, payload = await delete_admin(
        f"/v1/admin/satellites/{quote(room_id, safe='')}" + ("?purge=true" if purge else ""),
        headers=auth_forward_headers(request),
    )
    return bridge_response(status, payload)


@router.patch(
    "/{room_id}", response_model=dict,
    # Device tier: renaming a room is an ordinary household action, and
    # the core route this proxies to (/v1/admin/satellites/{room}/label)
    # is on the same tier.
    dependencies=[Depends(require_device)],
)
async def update_satellite(room_id: str, body: RoomLabelRequest, request: Request):
    """Update a satellite's display room label (grouping tag). Daily-tier
    cosmetic metadata, like volume. The core route is on the device tier,
    so the caller's credentials ride along."""
    status, payload = await post_admin(
        f"/v1/admin/satellites/{room_id}/label",
        {"room_label": body.room_label},
        headers=auth_forward_headers(request),
    )
    return bridge_response(status, payload)


@router.get("/{room_id}", response_model=Satellite, dependencies=READ)
async def get_satellite(room_id: str) -> Satellite:
    rooms = await _list_rooms()
    match = next((r for r in rooms if r["room_id"] == room_id), None)
    if match is None:
        raise HTTPException(status_code=404, detail=f"room {room_id!r} not provisioned")
    snapshot = get_cached_snapshot() or {}
    pairings = await _list_pairings()
    meta = await _list_satellite_meta()
    captures = await command_captures.opted_in_rooms_or_empty()
    own_only = await _own_only_rooms_or_empty()
    heard = await _last_heard_or_empty(room_id)
    return await _satellite_for(match, snapshot, pairings, meta, captures, own_only=own_only,
                                heard=heard, wake_phrases=await _wake_phrases_or_empty(),
                                batteries=await _batteries_or_empty(room_id),
                                wake_facts=await _room_wake_facts_or_empty(room_id))


@router.get("/{room_id}/media", dependencies=READ)
async def get_room_media(room_id: str, request: Request) -> dict[str, Any]:
    """Photo and video results asked for by voice in this room, while its
    screen shows them (1.5.0, domovoi/room_media.py): ``{"media": null |
    {id, said, count, more, expires_in_ms, items: [{kind, thumb, caption,
    date, at_s}]}}``. For the video satellite's kiosk page
    (web/static/display.html); ``thumb`` is this dashboard's thumbnail or
    poster route. Read from the Domovoi server's device-read
    ``GET /v1/admin/room-media/{room_id}`` with the caller's credentials
    (the open snapshot carries only which results are up); null when the
    room shows none or the server isn't answering. A caption is a picture
    model's words: draw it as text."""
    from urllib.parse import quote

    status, doc = await get_admin(f"/v1/admin/room-media/{quote(room_id, safe='')}",
                                  headers=auth_forward_headers(request))
    m = doc.get("media") if status == 200 and isinstance(doc, dict) else None
    return {"media": m if isinstance(m, dict) else None}


# ─── Sessions / conversations / notes / timers (per room) ─────────────────


@router.get("/{room_id}/sessions", response_model=list[Session], dependencies=READ)
async def list_sessions(
    room_id: str, limit: int = Query(default=20, ge=1, le=200)
) -> list[Session]:
    """Recent sessions held in this room.

    ``intent_count`` is the number of conversation_log turns whose
    ``session_id`` matches — a richer count than just looking at
    intents_log because it survives intents_log truncation.
    """
    async with session_scope() as s:
        rows = await s.execute(
            text(
                """
                SELECT s.id::text, s.room_id, s.started_at, s.last_activity,
                       MAX(cl.person_id) AS person_id,
                       COUNT(cl.id) AS turn_count
                FROM sessions s
                LEFT JOIN conversation_log cl ON cl.session_id = s.id
                WHERE s.room_id = :room_id
                GROUP BY s.id, s.room_id, s.started_at, s.last_activity
                ORDER BY s.last_activity DESC
                LIMIT :limit
                """
            ),
            {"room_id": room_id, "limit": limit},
        )
        return [
            Session(
                id=r[0],
                room_id=r[1],
                started_at=r[2],
                last_activity=r[3],
                person_id=int(r[4]) if r[4] is not None else None,
                intent_count=int(r[5]),
            )
            for r in rows.all()
        ]


@router.get(
    "/{room_id}/conversations", response_model=list[ConversationTurn],
    # Device READ tier: every turn's user_text / assistant_text is what
    # somebody said in this room. A paired device (the household token or
    # an admin Bearer, the dashboard cookie, ?device_token=) reads it;
    # anything else on the LAN gets 401. Pre-setup grace kept.
    dependencies=[Depends(require_device_read)],
)
async def list_conversations(
    room_id: str, limit: int = Query(default=50, ge=1, le=500),
    request: Request = None,  # type: ignore[assignment]  # FastAPI injects it; None when called directly
) -> list[ConversationTurn]:
    """The room's voice turns, newest first. Since V043 every turn of a
    satellite is here from the moment its transcript exists: ``status``
    says whether the reply is pending, answered, never came
    (``no_answer`` + ``no_answer_reason``) or speech recognition never
    made the request out (``unheard``, with ``audio_ms``). For an admin,
    ``voice_match`` says how voice identification scored the turn (V049,
    web/backend/voice_match.py)."""
    async with session_scope() as s:
        with_status = await _has_turn_status(s)
        with_score = with_status and await _has_wake_score(s)
        with_word = with_status and await _has_wake_word(s)
        with_voice = (
            await voice_match.caller_sees_scores(request) and await voice_match.has_columns(s)
        )
        extra = (
            ", turn_status, no_answer_reason, audio_ms, "
            "(at < NOW() - make_interval(secs => :stale))"
            if with_status else ""
        ) + (", wake_score" if with_score else "") + (", wake_word" if with_word else "") + (
            voice_match.SELECT_TAIL if with_voice else ""
        )
        rows = await s.execute(
            text(
                f"""
                SELECT id, session_id::text, at, room_id, user_text,
                       assistant_text, matched_handler, matched_path,
                       utterance_trigger{extra}
                FROM conversation_log
                WHERE room_id = :room_id
                ORDER BY at DESC
                LIMIT :limit
                """
            ),
            {"room_id": room_id, "limit": limit,
             **({"stale": PENDING_STALE_SEC} if with_status else {})},
        )
        out: list[ConversationTurn] = []
        rows = rows.all()
        heard = await _turn_devices(s, room_id, [int(r[0]) for r in rows])
        names = (await wake_default.word_names(s)
                 if with_word and any(r[13 + int(with_score)] for r in rows) else {})
        for r in rows:
            status, reason, audio_ms = "answered", None, None
            score = r[13] if with_score else None
            fired = r[13 + int(with_score)] if with_word else None
            heard_as = (
                voice_match.from_row(r[-voice_match.SELECT_TAIL_WIDTH:]) if with_voice else None
            )
            if with_status:
                status = r[9] or "answered"
                reason, audio_ms = r[10], r[11]
                if status == "pending" and r[12]:
                    # Its turn never finished (the core stopped mid-turn
                    # and hasn't started again yet): not "waiting" for ever.
                    status, reason = "no_answer", None
            out.append(ConversationTurn(
                id=int(r[0]),
                session_id=r[1],
                at=r[2],
                room_id=r[3],
                user_text=r[4],
                assistant_text=r[5],
                matched_handler=r[6],
                matched_path=r[7],
                utterance_trigger=r[8],
                status=status,
                no_answer_reason=reason,
                audio_ms=int(audio_ms) if audio_ms is not None else None,
                wake_score=round(float(score), 3) if score is not None else None,
                wake_word=fired[:64] if isinstance(fired, str) and fired else None,
                wake_word_name=(wake_default.word_name(fired, names)
                                if isinstance(fired, str) and fired else None),
                voice_match=heard_as,
                **heard.get(int(r[0]), {}),
            ))
        return out


# Whether conversation_log has V073's satellite_id / mic_satellite_id.
_HAS_TURN_DEVICES: bool | None = None


async def _turn_devices(s: Any, room_id: str, ids: list[int]) -> dict[int, dict[str, Any]]:
    """Per turn: which satellite owned it and whose mic was transcribed,
    and, in a room with several satellites (or when the mic was another
    device), the room's name and that mic's name for the drawer's
    "Heard best by …" line."""
    global _HAS_TURN_DEVICES
    if not ids:
        return {}
    if _HAS_TURN_DEVICES is None:
        row = (await s.execute(text(
            "SELECT 1 FROM information_schema.columns "
            "WHERE table_name = 'conversation_log' AND column_name = 'mic_satellite_id'"
        ))).first()
        _HAS_TURN_DEVICES = row is not None
    if not _HAS_TURN_DEVICES:
        return {}
    turns = (await s.execute(text(
        "SELECT id, satellite_id, mic_satellite_id FROM conversation_log WHERE id = ANY(:ids)"
    ), {"ids": ids})).all()
    if not any(t[2] for t in turns):
        return {t[0]: {"satellite_id": t[1]} for t in turns if t[1]}
    room = (await s.execute(text("SELECT name FROM rooms WHERE room_id = :r"),
                            {"r": room_id})).first()
    room_name = room[0] if room is not None else room_id
    sats = {r[0]: r[1] for r in (await s.execute(text(
        "SELECT satellite_id, name FROM satellites WHERE room_id = :r "
        "OR satellite_id = ANY(:m)"
    ), {"r": room_id, "m": list({t[2] for t in turns if t[2]})})).all()}
    in_room = (await s.execute(text(
        "SELECT count(*) FROM satellites WHERE room_id = :r"), {"r": room_id})).scalar() or 0
    out: dict[int, dict[str, Any]] = {}
    for tid, owner, mic in turns:
        d: dict[str, Any] = {"satellite_id": owner, "mic_satellite_id": mic}
        if mic and (in_room > 1 or (owner and mic != owner)):
            d["room_name"] = room_name
            d["heard_by"] = sats.get(mic) or f"Satellite for the {room_name}"
        out[tid] = d
    return out


# A pending turn older than this has outlived every limit the core puts on
# a turn (domovoi/turn_watchdog.py: 150 s up to routing, routing_cap() —
# 570 s by default — after it) — it never finished.
PENDING_STALE_SEC = 600

# Whether conversation_log has V043's columns; probed once per process (a
# dashboard started before Flyway ran keeps showing the history).
_HAS_TURN_STATUS: bool | None = None


# Whether conversation_log has V044's wake_score; probed once, likewise.
_HAS_WAKE_SCORE: bool | None = None


# Whether conversation_log has V063's wake_word; probed once, likewise.
_HAS_WAKE_WORD: bool | None = None


async def _has_wake_word(s: Any) -> bool:
    global _HAS_WAKE_WORD
    if _HAS_WAKE_WORD is None:
        row = (await s.execute(text(
            "SELECT 1 FROM information_schema.columns "
            "WHERE table_name = 'conversation_log' AND column_name = 'wake_word'"
        ))).first()
        _HAS_WAKE_WORD = row is not None
    return _HAS_WAKE_WORD


async def _has_wake_score(s: Any) -> bool:
    global _HAS_WAKE_SCORE
    if _HAS_WAKE_SCORE is None:
        row = (await s.execute(text(
            "SELECT 1 FROM information_schema.columns "
            "WHERE table_name = 'conversation_log' AND column_name = 'wake_score'"
        ))).first()
        _HAS_WAKE_SCORE = row is not None
    return _HAS_WAKE_SCORE


async def _has_turn_status(s: Any) -> bool:
    global _HAS_TURN_STATUS
    if _HAS_TURN_STATUS is None:
        row = (await s.execute(text(
            "SELECT 1 FROM information_schema.columns "
            "WHERE table_name = 'conversation_log' AND column_name = 'turn_status'"
        ))).first()
        _HAS_TURN_STATUS = row is not None
    return _HAS_TURN_STATUS


@router.get(
    "/{room_id}/notes", response_model=list[VoiceNote],
    # Device READ tier, like the conversations above: a voice note is
    # dictated speech.
    dependencies=[Depends(require_device_read)],
)
async def list_notes(room_id: str) -> list[VoiceNote]:
    async with session_scope() as s:
        rows = await s.execute(
            text(
                """
                SELECT id, room_id, text, created_at
                FROM voice_notes
                WHERE room_id = :room_id
                ORDER BY created_at DESC
                LIMIT 200
                """
            ),
            {"room_id": room_id},
        )
        return [
            VoiceNote(id=int(r[0]), room_id=r[1], body=r[2], captured_at=r[3])
            for r in rows.all()
        ]


async def _urls_allowed_by_fulfillers(urls: list[str]) -> dict[str, bool]:
    """Which of these URLs an installed fulfiller’s own ``url_matcher``
    recognizes — the core’s ``POST /v1/acquisitions/url-allowed``
    (domovoi/main.py, added for D55).

    The matchers are callables in the core process’s capability
    registry, so this is the only way to ask. Best-effort, like
    ``_acquisition_availability``: a core that does not answer leaves the
    dict EMPTY, and an absent url is not a positive answer, so the button
    is not drawn rather than drawn on a guess.

    That route is on the DEVICE tier — it runs plugin code, so it is not
    open to the LAN — and this hop presents the household token the web
    process holds on its own behalf (``service_auth_headers``), not the
    caller's credentials: the answer is core registry state, identical
    for every caller, and WHICH caller is asking was already settled by
    ``check_admin_request`` at this hop. A web process with no household
    credential (a fresh install, a DB hiccup) therefore gets a 401 and,
    like an unreachable core, an empty dict: no button, and no error for
    anyone to read.
    """
    import httpx

    from web.backend.domovoi_client import domovoi_url, service_auth_headers

    url = f"{domovoi_url().rstrip('/')}/v1/acquisitions/url-allowed"
    try:
        headers = await service_auth_headers()
        async with httpx.AsyncClient(timeout=2.0) as client:
            r = await client.post(url, json={"urls": urls}, headers=headers)
        r.raise_for_status()
        answer = (r.json() or {}).get("allowed") or {}
        return {u: v is True for u, v in answer.items()}
    except Exception as e:  # noqa: BLE001 — best-effort read
        log.debug("core url allowlist unreachable: %s", e)
        return {}


@router.get(
    "/{room_id}/recently-played", response_model=list[RecentlyPlayed],
    # Device READ tier (2026-10-08, REV-11): a room's play history with
    # each play's started_at is a log of when that room was in use —
    # voice plays included — the presence the room list above withholds.
    dependencies=READ,
)
async def list_recently_played(
    room_id: str, request: Request, limit: int = Query(default=100, ge=1, le=500)
) -> list[RecentlyPlayed]:
    """Everything this room has played — library, playlist, and
    provider-plugin picks (``source`` is an open enum) — newest first.
    An external play that isn't yet in the library carries
    ``can_add=True`` so the drawer can offer "+ add to library", which
    enqueues a generic media acquisition (design §4.8/§10.1).

    ``can_add`` asks whether anything can fulfil it (D55, owner decision
    2026-11-03: "no fulfiller means no button and no error"). It used to
    be a property of the ROW alone, so with nothing installed to act on
    the queue every phone drew a button whose only outcome was the
    queue's graceful-absence sentence — a control that cannot do what it
    says. The answer comes from the same place add-by-query and
    add-by-url get theirs (``_availability``, which reads the core's
    ``GET /v1/acquisitions`` → ``ACQUISITIONS.availability()``,
    domovoi/main.py:5874), so one answer cannot disagree with another.
    A core that does not answer leaves availability ``None`` — not a
    positive answer, so no button, and no error for anyone to read
    either.

    Which flag decides is **per row**, because the add a client makes is:
    a row with a stored ``url`` is added by add-by-url
    (``can_fulfill_url``), and a row with only a title is added by
    add-by-query (``can_fulfill_query``) — the dashboard's own fork
    (``web/static/satellites.jsx:1752-1764``). One flag for both rows
    would have withdrawn the dashboard's title-only add on a house whose
    installed fulfiller takes queries and not URLs.

    A URL row also needs the internet to be ON: add-by-url refuses with
    409 under the "never" answer (``domovoi/main.py:5790-5791``), where
    add-by-query still queues the row for later, so the switch only takes
    the URL button away. ``egress.policy()`` is read from the
    environment and the env file, so this process sees the same answer
    the core does (``web/backend/api/chat.py:1822`` reads it the same
    way).

    **The answer is per CALLER as well as per row.** For a caller that is
    not an admin session the core's gate is narrower: the URL must match a
    registered fulfiller's ``url_matcher`` allowlist
    (``ACQUISITIONS.url_allowed_by_fulfillers``, domovoi/main.py:5785-5789,
    and a fulfiller registered without a matcher never allowlists). That
    is live core-registry state, so this route asks the core for it —
    ``POST /v1/acquisitions/url-allowed``, batched over the page's URLs,
    added for this decision — and a URL the installed provider does not
    recognise gets no button rather than a button whose press returns the
    core's 403 ("This link can't be added here. No installed plugin
    handles it, ..."). An admin session skips that
    question, because its add passes whatever the matchers say: gating it
    on the allowlist would have withdrawn the dashboard's add on a house
    whose fulfiller registered no matcher at all.

    Two things it still does not promise, both of them about the moment
    of the press rather than the state of the house: a non-admin caller
    also meets a per-source rate limit (429 after
    ``URL_FETCH_MAX_PER_WINDOW`` in the window), and the URL must still
    pass ``net_safety.check_outbound_url`` — a loopback or private-address
    host is a 400. Neither can be answered honestly for a row the person
    has not pressed yet.
    """
    _LOCAL_SOURCES = ("library", "playlist", "spoken_audio")
    async with session_scope() as s:
        rows = await s.execute(
            text(
                """
                SELECT mp.id, mp.room_id, mp.source, mp.title, mp.artist,
                       mp.channel, mp.video_id, mp.url, mp.started_at,
                       (SELECT lt.id FROM library_tracks lt
                        WHERE lt.id = mp.library_track_id) AS track_id,
                       EXISTS (
                           SELECT 1 FROM library_tracks lt
                           WHERE lt.source = mp.source
                             AND lt.source_id = mp.video_id
                             AND mp.video_id IS NOT NULL
                       ) AS in_library
                FROM media_plays mp
                WHERE mp.room_id = :room_id
                ORDER BY mp.started_at DESC
                LIMIT :limit
                """
            ),
            {"room_id": room_id, "limit": limit},
        )
        raw = rows.all()

    def _reacquirable(r: Any) -> bool:
        """A row "+ add to library" could act on at all: an external play,
        not already in the library, with something to fetch it by."""
        return (
            r.source not in _LOCAL_SOURCES
            and not bool(r.in_library)
            and bool(r.title or r.url)
        )

    # Only ask the core when some row could carry the button, so a history
    # of nothing but library plays costs no round trip. Outside the session
    # block: this is a 2-second HTTP read, not something to hold a
    # database connection open for.
    by_url = False
    by_query = False
    allowed: dict[str, bool] = {}
    caller_is_admin = False
    if any(_reacquirable(r) for r in raw):
        availability = await _acquisition_availability()
        # `is True`: `None` means the core did not answer, which is not a
        # positive answer.
        by_url = (
            availability.get("can_fulfill_url") is True
            and not egress.internet_turned_off()
        )
        by_query = availability.get("can_fulfill_query") is True
        if by_url:
            # An admin session passes add-by-url outright; every other
            # caller — a phone holding a device token, the dashboard on a
            # cookie alone — needs THIS url to match an installed
            # fulfiller's own matcher, so ask per url. `== "ok"` is the
            # same line check_outbound_fetch draws (admin_auth.py:1976):
            # `cookie-only` and `pre-setup` do not pass it.
            #
            # A DB that answered the row read above and not this check is a
            # hiccup between the two: the honest answer is then "not an
            # admin session", which asks the allowlist like any other
            # caller, rather than a 500 for a page whose rows are in hand.
            try:
                caller_is_admin = await check_admin_request(request) == "ok"
            except AuthCheckUnavailable:
                caller_is_admin = False
            if not caller_is_admin:
                urls = sorted({r.url for r in raw if r.url and _reacquirable(r)})
                if urls:
                    allowed = await _urls_allowed_by_fulfillers(urls)

    def _can_add(r: Any) -> bool:
        """Whether THIS caller has a working add for THIS row (see the
        docstring): the stored URL goes to add-by-url, a title-only row to
        add-by-query, the two can be fulfilled by different plugins, and
        a non-admin caller's add-by-url also needs the url allowlisted."""
        if not _reacquirable(r):
            return False
        if not r.url:
            return by_query
        return by_url and (caller_is_admin or allowed.get(r.url) is True)

    return [
        RecentlyPlayed(
            id=int(r.id),
            room_id=r.room_id,
            source=r.source,
            title=r.title,
            artist=r.artist,
            channel=r.channel,
            external_id=r.video_id,
            url=r.url,
            started_at=r.started_at,
            in_library=bool(r.in_library),
            can_add=_can_add(r),
            track_id=getattr(r, "track_id", None),
        )
        for r in raw
    ]


_TIMER_COLUMNS = "id, expires_at, label, message, room_id, created_at"


def _timer_from_row(r: Any) -> Timer:
    return Timer(
        id=int(r[0]),
        expires_at=r[1],
        label=r[2],
        message=r[3],
        room_id=r[4],
        created_at=r[5],
        is_reminder=r[3] is not None,
    )


@router.get("/{room_id}/timers", response_model=list[Timer])
async def list_timers(room_id: str, request: Request) -> list[Timer]:
    """Active timers and reminders for this room.

    A reminder is a timer with ``message IS NOT NULL`` — the
    distinction matters because reminders speak the message on fire,
    bare timers just chime. Surfaced via the ``is_reminder`` flag so
    the UI can render them differently.

    Open, with rule M1 (``_READS_REMINDER_TEXT``): a caller holding no
    household credential gets every reminder with ``message`` and
    ``label`` null and ``masked`` true.
    """
    async with session_scope() as s:
        rows = await s.execute(
            text(
                f"""
                SELECT {_TIMER_COLUMNS}
                FROM timers
                WHERE room_id = :room_id
                ORDER BY expires_at ASC
                """
            ),
            {"room_id": room_id},
        )
        timers = [_timer_from_row(r) for r in rows.all()]
    timers, _ = await _apply_m1(request, timers, None)
    return timers


@router.delete(
    "/{room_id}/timers/{timer_id}", status_code=204,
    # Device tier: cancelling a timer somebody in the house set is an
    # ordinary daily action.
    dependencies=[Depends(require_device)],
)
async def cancel_timer(room_id: str, timer_id: int) -> None:
    async with session_scope() as s:
        result = await s.execute(
            text(
                """
                DELETE FROM timers
                WHERE id = :id AND room_id IS NOT DISTINCT FROM :room_id
                """
            ),
            {"id": timer_id, "room_id": room_id},
        )
        if result.rowcount:
            await notify_timers_changed(s, "cancelled")
    if (result.rowcount or 0) == 0:
        raise HTTPException(
            status_code=404,
            detail=f"timer {timer_id} not found in room {room_id!r}",
        )


# Rule M1. What a caller must pass (check_device_request) to read the
# WORDS of a reminder — any reminder, whatever room it was set in — on an
# open timer read: the household token, an admin Bearer or cookie session,
# or the pre-setup grace (the tiers the /ws/state push itself goes to). A
# reminder's words are household speech. Anyone else still gets the row —
# countdown, room, kind, and for a fire where it was heard — with
# ``message`` and ``label`` null (a reminder's label is its message) and
# ``masked`` true, so Home keeps working on an unpaired kitchen tablet. A
# plain timer's label ("pasta") is not masked. (Until 2026-09-30 only the
# reminders set with NO room were masked.)
_READS_REMINDER_TEXT = ("ok", "admin", "pre-setup", "cookie-only")

# Rule F1. Who reads the whole fire ledger (V018): the same tier — and
# exactly the tier /ws/state admits, whose `timer_fires` push carries the
# ledger unmasked. The ledger is 7 days of when every timer and reminder
# went off, each room's outcome and reason code, and which room said "stop
# the timer" and when (a log of where somebody was). Anyone else — no
# credential, a stale token, a throttled source — gets the last
# ``timer_fires.OPEN_WINDOW_SEC`` (10 minutes) only, each fire cut down by
# ``timer_fires.open_fire`` to what Home's done line and the alert card
# draw on an unpaired kitchen tablet.
_READS_FIRE_LEDGER = _READS_REMINDER_TEXT

# How far back GET /api/timers reaches into the fire history, and how many
# — the same 10 minutes an open read of the history is held to.
_TIMERS_FIRES_WINDOW_SEC = timer_fires.OPEN_WINDOW_SEC
_TIMERS_FIRES_MAX = 20

_V018_MISSING_FIRES = "timer fire history needs database migration V018 — run Flyway"
_V018_MISSING_FLAG = "timer announcements need database migration V018 — run Flyway"


def _mask_timer(t: Timer) -> Timer:
    if not t.is_reminder:
        return t
    return t.model_copy(update={"message": None, "label": None, "masked": True})


async def _apply_m1(
    request: Request, timers: list[Timer], fires: list[dict[str, Any]] | None
) -> tuple[list[Timer], list[dict[str, Any]] | None]:
    """What this caller reads of an open timer answer: every reminder
    masked (rule M1, timer rows and fires alike) and every fire cut down
    (rule F1, ``timer_fires.open_fire``) unless it holds a household
    credential. The caller is classified only when the answer would
    differ — a reminder in it, or a fire — so an ordinary read (plain
    timers, nothing went off lately) charges no token backoff. When it
    does differ the answer itself tells a guessed token's worth, which is
    why it must go through the classifier and its backoff."""
    open_timers = [_mask_timer(t) for t in timers]
    open_fires = None if fires is None else [timer_fires.open_fire(f) for f in fires]
    if open_timers == timers and open_fires == fires:
        return timers, fires
    if await check_device_request(request) in _READS_FIRE_LEDGER:
        return timers, fires
    return open_timers, open_fires


@timers_router.get("", response_model=TimerList)
async def list_all_timers(request: Request) -> TimerList:
    """Every running timer and reminder in the house, soonest first —
    rows with no room included — plus the database clock, plus what went
    off in the last 10 minutes.

    Open, like the per-room read above: household state. The dashboard's
    Home page counts these down, so the answer carries ``server_now`` (the
    clock the core fires against) and each row its ``created_at``.
    Changes push on the ``timers`` realtime channel; a fire's progress
    from room to room on ``timer_fires``.

    ``fires`` (newest first, at most 20) is where Home's "done · kitchen"
    lines come from: a row that vanished was cancelled unless the ledger
    says it fired. ``null`` when the server keeps no fire history (V018
    not applied) — a client then falls back to its own behaviour.

    Rule M1 (``_READS_REMINDER_TEXT``): without a household credential,
    every reminder — timer rows and fires alike — answers with ``message``
    and ``label`` null and ``masked`` true. Rule F1
    (``_READS_FIRE_LEDGER``): without one, each fire is also cut down to
    what Home draws (``timer_fires.open_fire``: no per-room outcomes, no
    who-stopped-it)."""
    async with session_scope() as s:
        server_now = (await s.execute(text("SELECT now()"))).scalar_one()
        rows = await s.execute(
            text(
                f"""
                SELECT {_TIMER_COLUMNS}
                FROM timers
                ORDER BY expires_at ASC, id ASC
                """
            )
        )
        timers = [_timer_from_row(r) for r in rows.all()]
        fires = await timer_fires.recent_fires(
            s, window_sec=_TIMERS_FIRES_WINDOW_SEC, limit=_TIMERS_FIRES_MAX
        )
    timers, fires = await _apply_m1(request, timers, fires)
    return TimerList(
        server_now=server_now,
        timers=timers,
        fires=None if fires is None else [TimerFire(**f) for f in fires],
    )


@timers_router.get(
    "/fires",
    response_model=TimerFireList,
    responses={503: {"description": "V018 not applied: this server keeps no fire history"}},
)
async def list_timer_fires(
    request: Request,
    # The bounds are the columns' own (timer_fires.id BIGINT, timer_id
    # INTEGER): a larger number is a 422, never a 500 out of the driver.
    since_id: int | None = Query(default=None, ge=0, le=2**63 - 1),
    room_id: str | None = Query(default=None, max_length=120),
    timer_id: int | None = Query(default=None, ge=0, le=2**31 - 1),
    limit: int = Query(default=50, ge=1, le=200),
) -> TimerFireList:
    """Timers and reminders that went off (kept 7 days), and where each
    was announced.

    * ``since_id`` — only fires with a larger id, OLDEST first: how a
      client that was away catches up. Without it, newest first.
    * ``room_id`` — the room the timer or reminder was SET in.
    * ``timer_id`` — the fire of one timer (the phone's alarm confirm).

    Open, but tiered in here (rules M1 and F1). A household credential
    (``_READS_FIRE_LEDGER``: the device token, an admin Bearer, the
    dashboard cookie, the pre-setup grace — the Android app, a paired
    shared screen, a signed-in dashboard) reads the whole ledger,
    ``window_sec: null``. Anyone else reads the last 10 minutes only
    (``window_sec: 600``), each fire cut down by ``timer_fires.open_fire``
    — what an unpaired kitchen tablet's Home and alert cards draw. The
    caller is ALWAYS classified here, since how far back the answer
    reaches depends on it (and so says whether a presented token is
    good: the classifier's backoff applies).

    503 — not an empty list — when the server keeps no fire history
    (V018 missing), so a client can tell "unknown" from "none"."""
    ledger = await check_device_request(request) in _READS_FIRE_LEDGER
    window = None if ledger else timer_fires.OPEN_WINDOW_SEC
    async with session_scope() as s:
        server_now = (await s.execute(text("SELECT now()"))).scalar_one()
        fires = await timer_fires.recent_fires(
            s, since_id=since_id, origin_room_id=room_id, timer_id=timer_id, limit=limit,
            window_sec=window,
        )
    if fires is None:
        raise HTTPException(status_code=503, detail=_V018_MISSING_FIRES)
    if not ledger:
        fires = [timer_fires.open_fire(f) for f in fires]
    return TimerFireList(
        server_now=server_now, fires=[TimerFire(**f) for f in fires], window_sec=window
    )


@timers_router.delete(
    "/{timer_id}", status_code=204,
    # Device tier, like the per-room cancel: stopping a timer somebody in
    # the house set is an ordinary daily action. This is also the only way
    # to cancel one set with no room, which the per-room path can't name.
    dependencies=[Depends(require_device)],
)
async def cancel_any_timer(timer_id: int) -> None:
    async with session_scope() as s:
        result = await s.execute(
            text("DELETE FROM timers WHERE id = :id"), {"id": timer_id}
        )
        if result.rowcount:
            await notify_timers_changed(s, "cancelled")
    if (result.rowcount or 0) == 0:
        raise HTTPException(status_code=404, detail=f"timer {timer_id} not found")


# ─── "Only reminders for this device" (per room, V018) ─────────────────


_ROOM_MAX = 120


def _check_room_id(room_id: str) -> None:
    if not room_id or len(room_id) > _ROOM_MAX:
        raise HTTPException(status_code=422, detail="room_id must be 1-120 characters")


@router.get("/{room_id}/timer-announcements", response_model=TimerAnnouncements)
async def get_timer_announcements(room_id: str) -> TimerAnnouncements:
    """Whether this room announces only the timers and reminders set on it
    (``own_only`` true) or every room's (false, the default), and since
    when. Open, like ``capture_commands``: anyone in the house may see how
    a room behaves. 404 for a room this server has never known. Reads as
    off when V018 is missing."""
    _check_room_id(room_id)
    async with session_scope() as s:
        if not await captures_api._room_known(s, room_id):
            raise HTTPException(status_code=404, detail=f"unknown room {room_id!r}")
        rooms = await timer_fires.own_only_rooms(s)
    return TimerAnnouncements(room_id=room_id, own_only=room_id in rooms, since=rooms.get(room_id))


@router.put(
    "/{room_id}/timer-announcements",
    response_model=TimerAnnouncements,
    responses={503: {"description": "V018 not applied"}},
    # Device tier, like the room's other household preferences (volume,
    # room label, announce, timer cancel). It only changes what a room
    # SAYS: on, the room says less, and the default already speaks every
    # room's timers everywhere. So it is neither a privacy control (the
    # security-tier command recordings) nor device configuration (the
    # admin-tier satellite config). And the Android app, which holds only
    # the household token, carries the same switch.
    dependencies=[Depends(require_device)],
)
async def set_timer_announcements(
    room_id: str, body: TimerAnnouncementsUpdate
) -> TimerAnnouncements:
    """Turn "Only reminders for this device" on or off for this room.
    Idempotent: turning it on again keeps the original ``since``. Written
    straight to the shared database; the core reads it each time a timer
    or reminder goes off. Works for an offline room. 404 unknown room,
    422 bad room id or body, 503 when V018 is missing."""
    _check_room_id(room_id)
    try:
        async with session_scope() as s:
            if not await captures_api._room_known(s, room_id):
                raise HTTPException(status_code=404, detail=f"unknown room {room_id!r}")
            since = await timer_fires.set_own_only(s, room_id, body.own_only)
    except timer_fires.LedgerMissing:
        raise HTTPException(status_code=503, detail=_V018_MISSING_FLAG)
    log.info("timer announcements: room %s own_only=%s", room_id, body.own_only)
    return TimerAnnouncements(room_id=room_id, own_only=body.own_only, since=since)


_V040_MISSING = "these room settings need the V040 migration (run Flyway)"


@router.get("/{room_id}/battery-alerts", response_model=RoomBatteryAlerts, dependencies=READ)
async def get_battery_alerts(room_id: str) -> RoomBatteryAlerts:
    """A phone room's "Say when the battery is low" (``say``) and "Notify
    when the battery is low" (``notify``), both on by default. Household
    tier, like the room's row. 404 for a room this server has never known;
    both read as on when V040 is missing."""
    _check_room_id(room_id)
    async with session_scope() as s:
        if not await captures_api._room_known(s, room_id):
            raise HTTPException(status_code=404, detail=f"unknown room {room_id!r}")
    try:
        async with session_scope() as s:
            sw = await room_battery.switches(s, room_id)
    except Exception as e:  # noqa: BLE001 — V040 missing
        log.debug("battery switches unavailable: %s", e)
        sw = room_battery.Switches()
    return RoomBatteryAlerts(room_id=room_id, say=sw.say, notify=sw.notify)


@router.put(
    "/{room_id}/battery-alerts",
    response_model=RoomBatteryAlerts,
    responses={503: {"description": "V040 not applied"}},
    # Device tier, like "Only reminders for this device": it only changes
    # what a room says and whether the house is told its battery is low, so
    # it is a household preference, neither a privacy control nor the
    # device's own configuration (which a phone room keeps on the phone).
    dependencies=[Depends(require_device)],
)
async def set_battery_alerts(room_id: str, body: RoomBatteryAlertsUpdate) -> RoomBatteryAlerts:
    """Turn a room's "Say when the battery is low" and/or "Notify when the
    battery is low" on or off. Written straight to the shared database; the
    core reads both at each warning, so it counts at once (no restart), and
    the notice and the phones' notification follow ``notify`` at once too.
    Works for an offline room. 404 unknown room, 422 bad id or body, 503
    when V040 is missing."""
    _check_room_id(room_id)
    async with session_scope() as s:
        if not await captures_api._room_known(s, room_id):
            raise HTTPException(status_code=404, detail=f"unknown room {room_id!r}")
    try:
        async with session_scope() as s:
            sw = await room_battery.set_switches(s, room_id, say=body.say, notify=body.notify)
    except Exception as e:  # noqa: BLE001
        if "battery_" in str(e).lower():
            raise HTTPException(status_code=503, detail=_V040_MISSING) from e
        raise
    log.info("battery alerts: room %s say=%s notify=%s", room_id, sw.say, sw.notify)
    return RoomBatteryAlerts(room_id=room_id, say=sw.say, notify=sw.notify)


@router.get("/{room_id}/quiet-hours", response_model=RoomQuietHours, dependencies=READ)
async def get_quiet_hours(room_id: str) -> RoomQuietHours:
    """The room's quiet-hours choice (domovoi/quiet_hours.py): ``house``
    (the default), ``custom`` with its ``start``/``end``, or ``off``. Any
    room. Household tier, like the room's row. 404 unknown room; ``house``
    when V040 is missing."""
    _check_room_id(room_id)
    async with session_scope() as s:
        if not await captures_api._room_known(s, room_id):
            raise HTTPException(status_code=404, detail=f"unknown room {room_id!r}")
    try:
        async with session_scope() as s:
            c = await quiet_hours.room_choice(s, room_id)
    except Exception as e:  # noqa: BLE001 — V040 missing
        log.debug("quiet hours unavailable: %s", e)
        c = quiet_hours.RoomChoice()
    return RoomQuietHours(room_id=room_id, mode=c.mode, start=c.start, end=c.end)


@router.put(
    "/{room_id}/quiet-hours",
    response_model=RoomQuietHours,
    responses={503: {"description": "V040 not applied"}},
    # Device tier, like the battery switches and "Only reminders for this
    # device": it only changes when a room keeps quiet. Alarms, timers and
    # reminders ring whatever it says (domovoi/quiet_hours.py).
    dependencies=[Depends(require_device)],
)
async def set_quiet_hours(room_id: str, body: RoomQuietHoursUpdate) -> RoomQuietHours:
    """Set a room's quiet hours: ``{"mode": "house"}``, ``{"mode": "off"}``
    or ``{"mode": "custom", "start": "21:30", "end": "06:30"}``. Stored on
    the server; the core reads it at each announcement, so it counts at
    once. Works for an offline room. 404 unknown room, 422 bad id, mode or
    times, 503 when V040 is missing."""
    _check_room_id(room_id)
    async with session_scope() as s:
        if not await captures_api._room_known(s, room_id):
            raise HTTPException(status_code=404, detail=f"unknown room {room_id!r}")
    try:
        async with session_scope() as s:
            c = await quiet_hours.set_room_choice(
                s, room_id, quiet_hours.RoomChoice(body.mode, body.start, body.end))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    except Exception as e:  # noqa: BLE001
        if "quiet_" in str(e).lower():
            raise HTTPException(status_code=503, detail=_V040_MISSING) from e
        raise
    log.info("quiet hours: room %s %s %s-%s", room_id, c.mode, c.start, c.end)
    return RoomQuietHours(room_id=room_id, mode=c.mode, start=c.start, end=c.end)


# ─── Action endpoints (proxied to domovoi admin) ──────────────────────


@router.post(
    "/{room_id}/announce",
    # Device tier at both hops: the core's /v1/admin/announce is on the
    # household tier, so speaking into a room needs a household
    # credential here too.
    dependencies=[Depends(require_device)],
)
async def announce(room_id: str, body: AnnounceRequest, request: Request):
    status, payload = await post_admin(
        "/v1/admin/announce",
        {"room_id": room_id, "message": body.message},
        headers=auth_forward_headers(request),
    )
    return bridge_response(status, payload)


@router.post(
    "/announce-all",
    # Device tier, like the per-room announce it fans out.
    dependencies=[Depends(require_device)],
)
async def announce_all(body: AnnounceRequest, request: Request):
    """Broadcast: ``room_id=null`` to fan out to every connected
    satellite. The Domovoi server returns 503 when nothing's connected."""
    status, payload = await post_admin(
        "/v1/admin/announce",
        {"room_id": None, "message": body.message},
        headers=auth_forward_headers(request),
    )
    return bridge_response(status, payload)


@router.post("/{room_id}/dropin/start")
async def dropin_start(room_id: str, body: DropInStartRequest, request: Request):
    """Open a live two-way drop-in from ``room_id`` (initiator) to
    ``body.target_room`` (Feature 4). Proxies to the Domovoi server, which owns
    the live session pairing. Pass-through status: 400 same room, 404 a room
    not connected, 409 disabled / no-AEC / already-in-a-call."""
    status, payload = await post_admin(
        "/v1/admin/dropin/start",
        {"initiator_room": room_id, "target_room": body.target_room},
        headers=auth_forward_headers(request),
    )
    return bridge_response(status, payload)


@router.post("/{room_id}/dropin/end")
async def dropin_end(room_id: str, request: Request):
    """Hang up whatever drop-in ``room_id`` is in (Feature 4), or stop it
    ringing a person. 404 when the room is in no call and rings nothing."""
    status, payload = await post_admin(
        "/v1/admin/dropin/end",
        {"room_id": room_id},
        headers=auth_forward_headers(request),
    )
    return bridge_response(status, payload)


@router.get(
    "/{room_id}/dropin/phone-info",
    # Device tier: this is the map to a room's live microphone socket.
    # The socket itself is gated (domovoi/main.py), so this is defence in
    # depth — but an unauthenticated caller has no business being told
    # where the core listens either.
    dependencies=[Depends(require_device)],
)
async def dropin_phone_info(room_id: str):
    """Connection info for a phone client that wants to drop in on
    ``room_id`` itself (phone ↔ room audio, domovoi
    ``/v1/dropin/{room_id}`` WebSocket — see domovoi/phone_dropin.py).

    The phone only knows this web backend's address; the streaming socket
    lives on the Domovoi server process. Return the Domovoi server's port (and
    host when it isn't the loopback shorthand) so the client can derive
    ``ws://<host>:<port>/v1/dropin/{room_id}``. No domovoi round-trip
    — this is static config.

    Requires the household device token (or an admin Bearer); the phone
    presents the same token again on the WebSocket upgrade."""
    from urllib.parse import urlparse

    from web.backend.domovoi_client import domovoi_url

    parsed = urlparse(domovoi_url())
    host = parsed.hostname or "localhost"
    return {
        "room_id": room_id,
        # localhost means "same host as this web backend" — the phone
        # should substitute the host it reached us on.
        "domovoi_host": None if host in ("localhost", "127.0.0.1") else host,
        "domovoi_port": parsed.port or 6370,
        "ws_path": f"/v1/dropin/{room_id}",
        "audio_sample_rate": 16000,
    }


@router.post(
    "/{room_id}/volume",
    # Device tier at both hops: /v1/admin/satellite/set-volume is on the
    # household tier.
    dependencies=[Depends(require_device)],
)
async def set_volume(room_id: str, body: VolumeRequest, request: Request):
    """Set a satellite's master output volume (0-100) from the overview tab.
    Proxies to the Domovoi server, which sends the ``set_volume`` frame to the
    live session (scales TTS + music). 404 when the room isn't connected,
    503 when nothing is."""
    status, payload = await post_admin(
        "/v1/admin/satellite/set-volume",
        {"room_id": room_id, "level": body.level},
        headers=auth_forward_headers(request),
    )
    return bridge_response(status, payload)


@router.post(
    "/{room_id}/restart",
    # Admin tier at both hops: /v1/admin/satellite/restart is admin-gated,
    # so this hop names the same tier instead of forwarding a refusal from
    # one process later.
    dependencies=[Depends(require_admin_mutation)],
)
async def restart(room_id: str, request: Request):
    """Ask a satellite to restart its own service. The Pi drains playback
    then runs a sudo'ed systemctl restart (needs the self-restart sudoers
    entry from PROVISIONING.md). 404 if the room isn't connected. Admin tier
    here and at the core, and the caller's credentials are forwarded so the
    core can apply its own gate too."""
    status, payload = await post_admin(
        "/v1/admin/satellite/restart",
        {"room_id": room_id},
        headers=auth_forward_headers(request),
    )
    return bridge_response(status, payload)


@router.post(
    "/{room_id}/display",
    # Admin tier at both hops: /v1/admin/satellite/display is admin-gated.
    # Not to be confused with the kiosk PAGE's own transport verbs, which
    # FE-3 leaves open (see web/static/display.jsx).
    dependencies=[Depends(require_admin_mutation)],
)
async def set_display(room_id: str, body: DisplayRequest, request: Request):
    """Drive a video satellite's screen from the drawer's Display block:
    panel on/off or a kiosk-browser restart. Admin tier, like the satellite
    restart beside it. Proxies to the Domovoi server, which sends the
    ``set_display`` frame to the live session. 404 when the room isn't
    connected, 409 when it isn't a video satellite, 503 when nothing is."""
    status, payload = await post_admin(
        "/v1/admin/satellite/display",
        {"room_id": room_id, "action": body.action},
        headers=auth_forward_headers(request),
    )
    return bridge_response(status, payload)


@router.post(
    "/{room_id}/upgrade",
    # §7.3 gated list: satellite code push is security-tier — Bearer-only,
    # 501 before setup. The core applies the same gate; credentials are
    # forwarded.
    dependencies=[Depends(require_admin_security)],
)
async def upgrade(room_id: str, request: Request):
    """Ask a satellite to sync its code from the Domovoi server and self-restart.
    The Pi tarballs its satellite/ tree, mirrors the /v1/satellite-code manifest
    (verifying each file's sha256), records the new synced SHA, then restarts —
    rolling back from the tarball if it doesn't reconnect in time. 503 when
    nothing's connected, 404 if this room isn't."""
    status, payload = await post_admin(
        "/v1/admin/satellite/upgrade",
        {"room_id": room_id},
        headers=auth_forward_headers(request),
    )
    return bridge_response(status, payload)


@router.get(
    "/{room_id}/config",
    # Device READ tier at both hops (2026-10-08, REV-11): the answer says
    # whether the room's satellite is connected (200 or 404) and carries
    # the mic, Wi-Fi and audio settings it reported — the hardware detail
    # the room list above is gated for. The caller's credential is
    # forwarded; the core route takes the same tier.
    dependencies=READ,
)
async def get_satellite_config(room_id: str, request: Request):
    """Editable config for this satellite (schema + the values the Pi
    reported). Passes through to the Domovoi server, which holds the live
    per-room config cache. 404 if the room isn't connected."""
    status, payload = await get_admin(
        f"/v1/admin/satellite/{room_id}/config",
        headers=auth_forward_headers(request),
    )
    return bridge_response(status, payload)


@router.get(
    "/{room_id}/health",
    # Device READ tier at both hops (like the config read): memory, CPU,
    # temperature, link and reachability numbers for one room, never
    # speech. The caller's credential is forwarded; the core applies the
    # same tier.
    dependencies=READ,
)
async def get_satellite_health(room_id: str, request: Request):
    """The room's latest health sample, its last outage report and a 24 h
    history summary (2026-10-09). Passes through to the core, which keeps
    the latest sample in memory across disconnects and the history in
    V022. 200 with nulls for a room nothing is known about."""
    status, payload = await get_admin(
        f"/v1/admin/satellite/{room_id}/health",
        headers=auth_forward_headers(request),
    )
    return bridge_response(status, payload)


@router.get(
    "/{room_id}/logs",
    # §7.3 gated read: the satellite logs every transcript it hears
    # ("heard: <text>" in client.py), so this returns room conversation
    # content, not just diagnostics. Same tier as a config read.
    dependencies=[Depends(require_admin_read)],
)
async def get_satellite_logs(
    room_id: str,
    request: Request,
    max_bytes: int = Query(default=1024 * 1024, ge=1024, le=10 * 1024 * 1024),
):
    """The satellite's logs: the tail of its in-RAM ring, pulled live over
    its WS, and (2026-10-09) the tail of the log the core retains for it
    on disk, with its last outage report.

    Defaults to the most recent 1 MB (what the drawer's Logs tab renders);
    pass ``max_bytes`` up to 10 MB for the whole ring. The core answers an
    OFFLINE room with ``live: null`` and whatever it retains (that is the
    point of retaining it), and 404 only when it holds nothing at all.

    The timeout outlasts the core's own 60 s WS wait on purpose, so a slow
    satellite surfaces the core's 504 ("stopped answering") instead of this
    hop timing out first and reporting a less specific 502.
    """
    status, payload = await get_admin(
        f"/v1/admin/satellite/{room_id}/logs?max_bytes={int(max_bytes)}",
        timeout=75.0,
        headers=auth_forward_headers(request),
    )
    return bridge_response(status, payload)


@router.post(
    "/{room_id}/diagnostics",
    # Admin tier at both hops: the read-only probes (domovoi/
    # satellite_diagnostics.py) include the satellite's recent log lines.
    dependencies=[Depends(require_admin_mutation)],
)
async def run_satellite_diagnostics(room_id: str, request: Request):
    """Run every read-only diagnostics probe on a connected satellite that
    declared ``diagnostics``. Passes the core's answer through (404 offline,
    409 not declared, 429 rate-limited)."""
    status, payload = await post_admin(
        f"/v1/admin/satellite/{room_id}/diagnostics",
        timeout=40.0,
        headers=auth_forward_headers(request),
    )
    return bridge_response(status, payload)


@router.post(
    "/{room_id}/diagnostics/{probe}",
    dependencies=[Depends(require_admin_mutation)],
)
async def run_satellite_diagnostic(room_id: str, probe: str, request: Request):
    """Run one probe by name (a name not in the core's allowlist is 404
    there, and nothing reaches the satellite)."""
    if not probe.replace("_", "").isalnum() or len(probe) > 32:
        raise HTTPException(status_code=404, detail="unknown probe")
    status, payload = await post_admin(
        f"/v1/admin/satellite/{room_id}/diagnostics/{probe}",
        timeout=40.0,
        headers=auth_forward_headers(request),
    )
    return bridge_response(status, payload)


@router.patch(
    "/{room_id}/config",
    # Security tier at both hops: /v1/admin/satellite/{room}/config
    # rewrites the Pi's config.toml (how its microphone listens) and
    # restarts it; 501 until an admin exists.
    dependencies=[Depends(require_admin_security)],
)
async def patch_satellite_config(
    room_id: str, body: ConfigUpdateRequest, request: Request
):
    """Push config edits to a satellite. The Domovoi server validates them and
    sends a set_config frame; the Pi rewrites its config.toml and restarts to
    apply. Returns {sent, rejected, restarting}."""
    status, payload = await post_admin(
        f"/v1/admin/satellite/{room_id}/config",
        {"changes": body.changes},
        headers=auth_forward_headers(request),
    )
    return bridge_response(status, payload)


@router.get(
    "/{room_id}/mic_dsp",
    # Admin tier at both hops, as the room's other settings.
    dependencies=[Depends(require_admin_read)],
)
async def get_mic_dsp(room_id: str, request: Request):
    """An XVF3800 satellite's DSP preset and what the chip read back
    (1.4.1). Proxies to the core: {room_id, presets, state}; 404 offline,
    409 a satellite that didn't declare mic_dsp."""
    status, payload = await get_admin(
        f"/v1/admin/satellite/{room_id}/mic_dsp",
        headers=auth_forward_headers(request),
    )
    return bridge_response(status, payload)


@router.post(
    "/{room_id}/mic_dsp",
    # Admin tier at both hops: it changes how the room's microphone hears.
    dependencies=[Depends(require_admin_mutation)],
)
async def set_mic_dsp(room_id: str, body: MicDspRequest, request: Request):
    """Pick an XVF3800 DSP preset by name (factory, B, C, D). The satellite
    applies it at runtime and reports the read-back; GET shows it."""
    status, payload = await post_admin(
        f"/v1/admin/satellite/{room_id}/mic_dsp",
        {"preset": body.preset},
        headers=auth_forward_headers(request),
    )
    return bridge_response(status, payload)


@router.post(
    "/{room_id}/mic_dsp/mark",
    # Admin tier at both hops: it writes into two logs.
    dependencies=[Depends(require_admin_mutation)],
)
async def mark_mic_dsp(room_id: str, body: MicDspMarkRequest, request: Request):
    """Stamp a test marker ("block 2, 1m") into the satellite's log and the
    Domovoi server's, with a timestamp. {room_id, text, at}."""
    status, payload = await post_admin(
        f"/v1/admin/satellite/{room_id}/mic_dsp/mark",
        {"text": body.text},
        headers=auth_forward_headers(request),
    )
    return bridge_response(status, payload)


@router.post(
    "/{room_id}/voice",
    # Admin tier at both hops, as the room's other settings (/config).
    dependencies=[Depends(require_admin_mutation)],
)
async def set_room_voice(room_id: str, body: RoomVoiceRequest, request: Request):
    """The room drawer's voice picker. Proxies to the core, which does what
    "switch to <name>'s voice" said in the room does: a Pi is sent the
    change (it confirms aloud in the new voice and reports it back); a
    phone in room mode has it kept on the server. Returns {room_id, voice,
    kept_on: "device"|"server", said}."""
    status, payload = await post_admin(
        f"/v1/admin/satellite/{room_id}/voice",
        {"voice": body.voice},
        headers=auth_forward_headers(request),
    )
    if status == 200 and isinstance(payload, dict) and payload.get("kept_on") == "server":
        _remember_room_voice(room_id, payload.get("voice"))
    return bridge_response(status, payload)


def _remember_room_voice(room_id: str, voice: str | None) -> None:
    """A voice the server now keeps for a room goes into the cached core
    snapshot at once. The drawer re-reads GET /api/satellites right after
    the pick, and an online room's voice comes from that snapshot, which the
    poll loop refreshes only every few seconds: without this the picker
    snapped back to the old voice until the page was reloaded. (A Pi's
    voice is the one it reports back, so it waits for the next poll.)"""
    snap = get_cached_snapshot()
    if not isinstance(snap, dict):
        return
    voices = snap.get("satellite_voice")
    voices = dict(voices) if isinstance(voices, dict) else {}
    voices[room_id] = voice
    set_cached_snapshot({**snap, "satellite_voice": voices})


@router.post(
    "/{room_id}/pairing/reset",
    # §7.3 gated list: resetting a satellite's pairing is a SECURITY op (it
    # lets the next connection re-pair as this room), so it's security-tier:
    # Bearer-only, 501 before setup. The core applies the same gate;
    # credentials are forwarded.
    dependencies=[Depends(require_admin_security)],
)
async def reset_pairing(room_id: str, request: Request):
    """Reset a satellite's WS pairing (V002): delete its pairing row so the
    next ``hello`` for this room re-pairs trust-on-first-use. Needed after
    re-flashing a Pi or moving a room to a new device. Proxies to the core,
    which deletes the row (works whether or not the room is connected).
    Returns {room_id, reset}."""
    status, payload = await delete_admin(
        f"/v1/admin/satellites/{room_id}/pairing",
        headers=auth_forward_headers(request),
    )
    return bridge_response(status, payload)


# ─── Helpers ───────────────────────────────────────────────────────────────


async def _list_rooms() -> list[dict[str, Any]]:
    """Every known satellite: provisioned rooms (mpd_rooms) plus adopted-
    but-never-connected ones (satellites rows only → null ports, rendered
    as `waiting`). Falls back to mpd_rooms alone when V003 isn't applied."""
    query_full = """
        SELECT COALESCE(m.room_id, s.satellite_id) AS room_id,
               m.control_port, m.http_port, m.last_connected_at
        FROM mpd_rooms m
        FULL OUTER JOIN satellites s ON s.satellite_id = m.room_id
        ORDER BY 1
        """
    query_legacy = """
        SELECT room_id, control_port, http_port, last_connected_at
        FROM mpd_rooms
        ORDER BY room_id
        """
    async with session_scope() as s:
        try:
            rows = await s.execute(text(query_full))
            data = rows.all()
        except Exception:
            await s.rollback()
            rows = await s.execute(text(query_legacy))
            data = rows.all()
    return [
        {
            "room_id": r[0],
            "control_port": int(r[1]) if r[1] is not None else None,
            "http_port": int(r[2]) if r[2] is not None else None,
            "last_connected_at": r[3],
        }
        for r in data
    ]


async def _list_pairings() -> dict[str, dict[str, Any]]:
    """All satellite pairing rows (V002), keyed by room_id. Read straight
    from the shared Postgres so status is fresh even for an offline room
    (pairing lives in the DB, not the live session)."""
    async with session_scope() as s:
        rows = await s.execute(
            text(
                "SELECT satellite_id, paired_at, last_seen_at FROM satellite_pairings"
            )
        )
    return {
        r[0]: {"paired_at": r[1], "last_seen_at": r[2]} for r in rows.all()
    }


async def _list_satellite_meta() -> dict[str, dict[str, Any]]:
    """All satellite inventory rows (V003), keyed by room_id — sat_type /
    room label / hardware metadata, fresh even for an offline room. Returns
    {} when the V003 migration hasn't been applied yet so the satellites
    list keeps working (types then just render as the 'voice' default)."""
    try:
        async with session_scope() as s:
            rows = await s.execute(
                text(
                    "SELECT s.satellite_id, s.sat_type, NULLIF(r.name, r.room_id), "
                    "s.hardware, s.board, s.mac, s.adopted_at, r.voice, s.support_allowed, "
                    "s.support_key IS NOT NULL, s.room_id, s.name "
                    "FROM satellites s JOIN rooms r ON r.room_id = s.room_id"
                )
            )
        return {
            r[0]: {
                "sat_type": r[1],
                "room_label": r[2],
                "hardware": r[3],
                "board": r[4],
                "mac": r[5],
                "adopted_at": r[6],
                "voice": r[7],
                "support_allowed": bool(r[8]),
                "support_key_pinned": bool(r[9]),
                "room_id": r[10],
                "name": r[11],
            }
            for r in rows.all()
        }
    except Exception as e:
        log.debug("satellites inventory read failed (V003 not applied?): %s", e)
        return {}


async def _last_heard_or_empty(room_id: str | None = None) -> dict[str, Any]:
    """Each room's newest health sample time (``satellite_health``, V022:
    about one a minute from every connected satellite on current code),
    for ``last_seen_at``. {} on any failure (a database from before V022):
    the roster must not fail over it."""
    try:
        async with session_scope() as s:
            if room_id is None:
                rows = await s.execute(text(
                    "SELECT satellite_id, max(received_at) FROM satellite_health "
                    "GROUP BY satellite_id"))
            else:
                rows = await s.execute(text(
                    "SELECT satellite_id, max(received_at) FROM satellite_health "
                    "WHERE satellite_id = :r GROUP BY satellite_id"), {"r": room_id})
            return {r[0]: r[1] for r in rows.all() if r[1] is not None}
    except Exception as e:  # noqa: BLE001
        log.debug("satellite health times unavailable: %s", e)
        return {}


async def _wake_phrases_or_empty() -> dict[str, str]:
    """slug → phrase of the trained wake words (the ``wake_words``
    registry) and Domovoi's published ones, for each room's ``wake_phrase``. {} on any failure: the
    roster must not fail over a phrase."""
    try:
        async with session_scope() as s:
            rows = await s.execute(text("SELECT slug, phrase FROM wake_words"))
            # Domovoi's published words aren't rows; their phrase is known.
            from domovoi.wake_default import PUBLISHED

            out = {w.slug: w.phrase for w in PUBLISHED.values()}
            out.update({r[0]: r[1] for r in rows.all() if r[0] and r[1]})
            return out
    except Exception as e:  # noqa: BLE001
        log.debug("wake word phrases unavailable: %s", e)
        return {}


async def _room_wake_facts_or_empty(room_id: str | None = None) -> dict[str, Any]:
    """What each room's ``wakes_on`` is made from: ``names`` (trained words'
    slug -> name), ``states`` (room -> its ``room_wake_words`` row) and
    ``samples`` (room -> (``wake_word``, received_at) of its LATEST health
    sample; the word is None when that sample didn't carry one). {} on any
    failure: the roster must not fail over a wake word."""
    try:
        async with session_scope() as s:
            names = await wake_default.word_names(s)
            states = await wake_default.room_states(s, room_id)
            where = "" if room_id is None else "WHERE satellite_id = :r "
            rows = (await s.execute(text(
                "SELECT DISTINCT ON (satellite_id) satellite_id, sample->>'wake_word', "
                f"received_at FROM satellite_health {where}"
                "ORDER BY satellite_id, received_at DESC"),
                {} if room_id is None else {"r": room_id})).all()
        return {"names": names, "states": states,
                "samples": {r[0]: (r[1], r[2]) for r in rows}}
    except Exception as e:  # noqa: BLE001
        log.debug("room wake words unavailable: %s", e)
        return {}


def _reported_wake_word(sample: tuple[Any, Any] | None, hello_word: str | None,
                        connected_at: Any) -> str | None:
    """The word the room device itself reported: its latest health
    sample's (the model it loaded) when that sample came since it last
    connected, else what its hello said, else an older sample's."""
    word, at = sample if sample else (None, None)
    word = satellite_health.wake_slug(word)
    if word and (connected_at is None or (at is not None and at >= connected_at)):
        return word
    return hello_word or word


def _wakes_on(room_id: str, hello_word: str | None, connected_at: Any,
              facts: dict[str, Any] | None, *, hello_words: Any = None,
              hello_max: Any = None) -> RoomWakeWord:
    facts = facts or {}
    reported = _reported_wake_word((facts.get("samples") or {}).get(room_id), hello_word,
                                   connected_at)
    return RoomWakeWord(**wake_default.room_word(
        reported, (facts.get("states") or {}).get(room_id), facts.get("names"),
        reported_list=wake_default.reported_words(hello_words),
        declared_max=wake_default.device_max(hello_max)))


def _latest(*times: Any) -> Any:
    """The latest of the datetimes given (None ignored), or None."""
    known = [t for t in times if t is not None]
    return max(known) if known else None


async def _own_only_rooms_or_empty() -> dict[str, Any]:
    """For display only (each roster row's ``timers_own_only``): the rooms
    whose "Only reminders for this device" is on. {} on any failure — the
    roster must not fail over a flag."""
    try:
        async with session_scope() as s:
            return await timer_fires.own_only_rooms(s)
    except Exception as e:  # noqa: BLE001
        log.debug("timer announcements: flag list unavailable: %s", e)
        return {}


async def _batteries_or_empty(room_id: str | None = None) -> dict[str, Any]:
    """``{"reports": room -> last report, "low": rooms with an open warning
    to show}`` (V040). {} on any failure: the roster must not fail over a
    battery."""
    try:
        async with session_scope() as s:
            reports = await room_battery.last_reports(s, room_id)
            low = {r["room_id"] for r in await room_battery.open_warnings(s, room_id, notify_only=True)}
        return {"reports": reports, "low": low}
    except Exception as e:  # noqa: BLE001
        log.debug("phone room batteries unavailable: %s", e)
        return {}


def _battery_for(room_id: str, board: str | None, online: bool,
                 batteries: dict[str, Any] | None) -> RoomBattery | None:
    """A phone room's ``battery``; None for any other room, or before its
    first report."""
    if board != room_battery.PHONE_BOARD:
        return None
    rep = ((batteries or {}).get("reports") or {}).get(room_id)
    if not rep:
        return None
    reading = room_battery.Reading(rep.get("percent"), rep.get("charging"), rep.get("on_power"))
    return RoomBattery(
        percent=reading.percent, charging=reading.charging, on_power=reading.on_power,
        reported_at=rep.get("reported_at"),
        low=online and room_id in ((batteries or {}).get("low") or set()) and not reading.on_charger,
        probably_out=room_battery.probably_out_of_battery(online, reading),
    )


def _room_devices(room_id: str, online: bool, snapshot: dict[str, Any],
                  meta: dict[str, dict[str, Any]] | None) -> list[SatelliteDevice]:
    """The room's satellites from the inventory (``meta`` carries each
    one's room), with what the snapshot says of each by its own id (1.5.0).
    A snapshot from an older server has no ``active_satellites``: then the
    device whose id is the room's counts as connected while the room is."""
    sats = sorted(sid for sid, row in (meta or {}).items()
                  if (row or {}).get("room_id") == room_id)
    if "active_satellites" in snapshot:
        live = set(snapshot.get("active_satellites") or ())
    else:
        live = {room_id} if online else set()
    diag = set(snapshot.get("satellite_diagnostics") or ())
    shell = set(snapshot.get("satellite_support_shell") or ())
    changed = set(snapshot.get("satellite_support_key_changed") or ())
    # Each device's own supports and board (an older server has no
    # by-satellite maps: then only the room speaker's, by the room id).
    sup_by = snapshot.get("satellite_supports_by_satellite")
    board_by = snapshot.get("satellite_board_by_satellite")
    if not isinstance(sup_by, dict):
        sup_by = {room_id: (snapshot.get("satellite_supports") or {}).get(room_id)}
    if not isinstance(board_by, dict):
        board_by = {room_id: (snapshot.get("satellite_board") or {}).get(room_id)}
    out = []
    for sid in sats:
        row = (meta or {}).get(sid) or {}
        on = sid in live
        sup = sup_by.get(sid) if on else None
        live_board = board_by.get(sid) if on else None
        out.append(SatelliteDevice(
            board=(live_board if isinstance(live_board, str) else None) or row.get("board"),
            supports=[str(x) for x in sup] if isinstance(sup, list) else None,
            satellite_id=sid,
            name=row.get("name"),
            connected=on,
            diagnostics=on and sid in diag,
            support_allowed=bool(row.get("support_allowed")),
            support_shell=on and sid in shell,
            support_key_pinned=bool(row.get("support_key_pinned")),
            support_key_changed=on and sid in changed,
        ))
    return out


async def _satellite_for(
    room: dict[str, Any],
    snapshot: dict[str, Any],
    pairings: dict[str, dict[str, Any]] | None = None,
    meta: dict[str, dict[str, Any]] | None = None,
    captures: dict[str, Any] | None = None,
    *,
    own_only: dict[str, Any] | None = None,
    heard: dict[str, Any] | None = None,
    wake_phrases: dict[str, str] | None = None,
    batteries: dict[str, Any] | None = None,
    wake_facts: dict[str, Any] | None = None,
) -> Satellite:
    room_id = room["room_id"]
    active_rooms = set(snapshot.get("active_rooms") or [])
    wifi_dict = (snapshot.get("wifi_status") or {}).get(room_id) if snapshot else None

    online = room_id in active_rooms
    # The room's connected XVF3800s (1.5.0): the snapshot names satellites,
    # and a room may hold several, each with its own mic presets. A device
    # from before 1.5.0 has its room's id.
    mic_dsp_satellites = sorted(
        sid for sid in (snapshot.get("satellite_mic_dsp") or ())
        if sid == room_id or ((meta or {}).get(sid) or {}).get("room_id") == room_id
    ) if online else []
    devices = _room_devices(room_id, online, snapshot, meta)
    # Null ports = adopted but never connected ("waiting"): no MPD instance
    # exists yet, so there's nothing to read now-playing from.
    waiting = room["control_port"] is None or room["http_port"] is None
    now_playing_model = (
        None
        if waiting
        else await _now_playing_for(
            (room_id, room["control_port"], room["http_port"])
        )
    )

    wifi: WifiStatus | None = None
    if isinstance(wifi_dict, dict):
        dbm = _as_float(wifi_dict.get("signal_dbm"))
        mode = wifi_dict.get("mode")
        wifi = WifiStatus(
            rx_mbits=_as_float(wifi_dict.get("rx_mbits")),
            tx_mbits=_as_float(wifi_dict.get("tx_mbits")),
            ssid=wifi_dict.get("ssid"),
            signal_dbm=dbm if dbm is not None and -120 <= dbm <= 0 else None,
            mode=mode[:16] if isinstance(mode, str) and mode else None,
        )

    # Drop-in (Feature 4): AEC capability + current call peer, both from the
    # Domovoi server snapshot. active_dropins is a list of {initiator, target},
    # so this room is in a call if it appears on either side.
    full_duplex = bool((snapshot.get("satellite_full_duplex") or {}).get(room_id, False))
    voice = (snapshot.get("satellite_voice") or {}).get(room_id)
    volume = _as_int((snapshot.get("satellite_volume") or {}).get(room_id))
    # The code SHA the Pi last synced to (Feature 10), reported in its hello
    # frame and cached per-room in the Domovoi server snapshot. None until the
    # Pi has run an upgrade (or while it's offline).
    version = (snapshot.get("satellite_synced_sha") or {}).get(room_id)
    # The wake word the room named in its last hello (its slug; the core
    # keeps it after a disconnect), and a trained word's phrase from the
    # registry: what the user manual tells people to say.
    raw_wake = (snapshot.get("satellite_wake_word") or {}).get(room_id)
    wake_word = raw_wake[:64] if isinstance(raw_wake, str) and raw_wake else None
    in_call_with: str | None = None
    for call in snapshot.get("active_dropins") or []:
        if call.get("initiator") == room_id:
            in_call_with = call.get("target")
            break
        if call.get("target") == room_id:
            in_call_with = call.get("initiator")
            break

    ringing_person = in_call_with is None and room_id in (snapshot.get("ringing_rooms") or [])

    pair_row = (pairings or {}).get(room_id)
    pairing = SatellitePairing(
        paired=pair_row is not None,
        paired_at=pair_row["paired_at"] if pair_row else None,
        last_seen_at=pair_row["last_seen_at"] if pair_row else None,
    )

    # Satellite type: the inventory row (V003) wins — it's written only by
    # EXPLICIT sources (adoption preseed / an explicit hello) — with the live
    # snapshot as fallback for rooms that predate the table, then the
    # historical default. mic state is live-only (unknown offline → True).
    meta_row = (meta or {}).get(room_id) or {}
    sat_type = (
        meta_row.get("sat_type")
        or (snapshot.get("satellite_sat_type") or {}).get(room_id)
        or "voice"
    )
    mic_enabled = bool(
        (snapshot.get("satellite_mic_enabled") or {}).get(room_id, True)
    )
    # Spare devices (S0): the board the live hello named wins over the
    # stored one (it is what is connected now); `supports` is live only.
    board = (snapshot.get("satellite_board") or {}).get(room_id) or meta_row.get("board")
    supports = (snapshot.get("satellite_supports") or {}).get(room_id) if online else None
    if supports is not None and not isinstance(supports, list):
        supports = None
    # Who keeps the room's voice (domovoi/room_voice.py): a device whose
    # live hello left "voice" out of `supports` (a phone in room mode), or,
    # offline, a board that never keeps one. Then the server's choice is
    # the room's voice, offline too.
    voice_on_server = (
        isinstance(supports, list) and "voice" not in supports
        if online
        else board in BOARDS_WITHOUT_VOICE
    )
    if voice_on_server and not online:
        voice = meta_row.get("voice")
    # An upgrade the Domovoi server asked this room for (running, or how it
    # just ended): what locks the Upgrade button, a page reload included.
    upgrade_dict = (snapshot.get("satellite_upgrades") or {}).get(room_id)
    upgrade: SatelliteUpgrade | None = None
    if isinstance(upgrade_dict, dict) and isinstance(upgrade_dict.get("state"), str):
        try:
            upgrade = SatelliteUpgrade(**upgrade_dict)
        except (TypeError, ValueError):
            upgrade = None
    ignored = (snapshot.get("satellite_settings_ignored") or {}).get(room_id) if online else None
    ignored = [str(x)[:160] for x in ignored][:8] if isinstance(ignored, list) and ignored else None
    display_dict = (snapshot.get("satellite_display") or {}).get(room_id)
    display = (
        SatelliteDisplay(
            on=display_dict.get("on"),
            kiosk_alive=display_dict.get("kiosk_alive"),
            brightness=_as_int(display_dict.get("brightness")),
            idle_mode=display_dict.get("idle_mode"),
        )
        if isinstance(display_dict, dict)
        else None
    )

    return Satellite(
        room_id=room_id,
        status="online" if online else ("waiting" if waiting else "offline"),
        last_connected_at=room["last_connected_at"],
        last_seen_at=_latest(
            (heard or {}).get(room_id),
            pair_row["last_seen_at"] if pair_row else None,
            room["last_connected_at"],
        ),
        wifi=wifi,
        now_playing=now_playing_model,
        active_session_id=None,  # TODO: lift from the snapshot proxy
        mpd_ports=(
            None
            if waiting
            else MpdPorts(control=room["control_port"], http=room["http_port"])
        ),
        version=version,
        full_duplex=full_duplex,
        in_call_with=in_call_with,
        ringing_person=ringing_person,
        voice=voice,
        voice_on_server=voice_on_server,
        volume=volume,
        pairing=pairing,
        sat_type=sat_type,
        mic_enabled=mic_enabled,
        room_label=meta_row.get("room_label"),
        hardware=meta_row.get("hardware"),
        adopted_at=meta_row.get("adopted_at"),
        display=display,
        # Opt-in command recording (V016): whether the room is recording and
        # since when — never what it recorded.
        capture_commands=room_id in (captures or {}),
        capture_since=(captures or {}).get(room_id),
        # "Only reminders for this device" (V018): what this room announces.
        timers_own_only=room_id in (own_only or {}),
        board=board,
        supports=[str(x) for x in supports] if supports is not None else None,
        diagnostics=online and (
            room_id in (snapshot.get("satellite_diagnostics") or ())
            or any(d.diagnostics for d in devices)),
        devices=devices,
        mic_dsp=bool(mic_dsp_satellites),
        mic_dsp_satellites=mic_dsp_satellites,
        support_allowed=bool(meta_row.get("support_allowed")),
        support_shell=online and room_id in (snapshot.get("satellite_support_shell") or ()),
        support_key_pinned=bool(meta_row.get("support_key_pinned")),
        support_key_changed=online and room_id in (
            snapshot.get("satellite_support_key_changed") or ()),
        upgrade=upgrade,
        settings_ignored=ignored,
        wake_word=wake_word,
        wake_phrase=(wake_phrases or {}).get(wake_word) if wake_word else None,
        wakes_on=_wakes_on(
            room_id, wake_word, room["last_connected_at"], wake_facts,
            hello_words=(snapshot.get("satellite_wake_words") or {}).get(room_id),
            hello_max=(snapshot.get("satellite_wake_max") or {}).get(room_id)),
        battery=_battery_for(room_id, board, online, batteries),
    )


def _as_float(v: Any) -> float | None:
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _as_int(v: Any) -> int | None:
    if v is None:
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None
