"""Calls from away (1.6.0, phases C2 and C2b): the call requests on the
away chat link. Design: design-notes 1.6.0/CALLS.md 4, 5.5, 8.2; wire:
docs/API_REFERENCE.md, "Calls from away".

The away link (``domovoi/away/``: Tor, the Noise handshake, DAC2) carries
only the **signalling**. The listener checks each ``call.*`` request
against a closed schema (``domovoi.away.wire``) and hands it to the core;
the core answers it here, never the chat code. **Audio never goes over
Tor**: it needs the direct link through the fast-transfer helper (phase C3,
domovoi/calls_away_media.py). When a house can't carry the audio
(:func:`audio_ready`: the helper isn't running or can't load its codec),
a call from away says plainly that it can't connect and why, and the room
is never disturbed (CALLS.md 7).

* ``call.listen``: the phone can ring while it holds this request open. A
  ring reaches it as an ``EVENT`` (the same ``ring`` / ``ring_cancel`` as
  the home line, domovoi/calls.py), and it answers with ``call.answer`` /
  ``call.decline``. Reachable is worked out live: the open request, in
  memory, nothing else (Security's C4.3).
* A **ring-only** connection (``{"ring_only": true}`` as the connection's
  first request: Android's "Ring this phone when I'm away", CALLS.md 5.5)
  may only listen, answer, decline, send media and results, and hang up:
  ``call.start`` and every chat request are ``ERR not_allowed`` (the
  listener refuses them first; the core again). It lives at most
  ``calls_ring_link_max_age_h`` hours (24), then the house closes it
  (``BYE max_age``) and the phone makes a fresh handshake; a live call is
  never cut for it.
* ``call.start`` (a phone calls a room, from the open app only): checked
  like a home call (calls on, the room online with echo cancelling, not
  busy, never a kids' room, 20 an hour per phone, one live away call per
  phone and two for the house), then the phone sends ``call.media``.
* ``call.media``: the phone's direct-link keys and candidates. Every
  candidate must be a globally routable address that isn't one of the
  house's own (Security's C3, :func:`usable_phone_candidates`), or it is
  dropped. With none the house can send to, it only answers: the phone
  dials a port the house has open (a confirmed router mapping or a forward
  the owner set up); without one, ``ERR no_direct_path``. Then the direct
  link and the call's leg in the room: domovoi/calls_away_media.py.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import time
from dataclasses import dataclass, field
from typing import Any

from domovoi import calls
from domovoi.config import settings
from domovoi.dropin_common import satellite_cancels_echo

log = logging.getLogger(__name__)

#: How long an answering away phone has to get its media through (the
#: NAT probe, the step and the call's open).
AWAY_MEDIA_SEC = 45.0
#: How long a started call waits for its call.media.
START_MEDIA_SEC = 20.0
#: call.media per call: the first try and one reconnect.
MEDIA_TRIES = 2
#: Live away calls.
AWAY_CALLS_PER_PHONE = 1
AWAY_CALLS_PER_HOUSE = 2
#: How often the ring-only links' ages are looked at.
SWEEP_EVERY_SEC = 60.0
#: The most rooms ``call.listen``'s answer names, and the longest id or name
#: (in UTF-16 units, as the phone counts them).
MAX_LISTEN_ROOMS = 32
ROOM_TEXT_MAX = 64

#: Why a call found no way through, one sentence per cause (the ``ERR`` code
#: stays ``no_direct_path``; the app shows ``detail`` as it is). The phone
#: offered nothing usable, and no open port of the house's could make up for it:
NO_PHONE_ADDRESS = ("This network doesn't give the phone an address the house can reach, "
                    "and the house has no open port for the phone to call into.")
#: The phone has an internet address this house can't send to (IPv6 only, say),
#: and the house has no open port:
NO_HOUSE_PORT = ("Your house has no open port, so this network can't reach it: turn on UPnP in your "
                 "router, or set up a port forward in the fast transfer settings.")

#: The ``ERR`` codes (CALLS.md 8.2), with the plain words the app may show.
REASONS = {
    "calls_off": "Calls are turned off in this house.",
    "calls_away_off": "Calls from away are turned off in this house.",
    "room_offline": "That room isn't connected right now.",
    "room_no_aec": "That room can't take calls. It needs a microphone that cancels echo.",
    "room_busy": "That room is already in a call.",
    "kids_room": "That's a kids' room. Only its parents or an admin can listen in, at home.",
    "not_allowed": "This connection can't do that.",
    "no_direct_path": "This network doesn't give the phone an address the house can reach.",
    "timeout": "The call didn't connect in time. Try again, or try from another network.",
    "helper_down": "This house can't carry calls from away right now.",
    "internet_off": "This house's internet setting doesn't allow calls from away.",
    "already_answered": "Another phone answered.",
    "not_ringing": "That call isn't ringing any more.",
    "link_lost": "The connection to your house was lost.",
    "rate": "That's a lot of calls. Try again in a few minutes.",
    "busy": "A call from away is already going on.",
    "not_a_member": "Calls from away are for household members' own phones.",
    "unavailable": "Your house is busy. Try again shortly.",
    "cancelled": "The call was ended before it connected.",
}

APP: Any = None  # tests: the app whose call registry is used


def _app() -> Any:
    if APP is not None:
        return APP
    from domovoi.main import app

    return app


def audio_ready() -> bool:
    """Whether this house can carry a call's audio from away: the
    fast-transfer helper runs (Friend Houses and fast transfer on, the
    internet answer not "never", not a Mac house) and loaded its Opus
    codec. Otherwise every call from away ends with ``helper_down`` before
    the room is disturbed."""
    try:
        from domovoi.friend_houses import direct_service as ds

        h = ds.helper()
    except Exception:  # noqa: BLE001
        return False
    # A helper that couldn't get its port refuses every attempt.
    return h is not None and getattr(h, "calls", False) is True and getattr(h, "bound", True) is not False


# ─── Why calls from away are on or off (for an admin) ───────────────────


async def admin_status() -> dict[str, Any]:
    """``{"on", "reason", "detail", "helper": {"running", "call_audio"}}``:
    whether this house takes calls from away, and when it doesn't, the first
    thing to fix, as a code and one sentence. Needs no enrolled phone. Never
    an address, a port number or anything about a phone."""
    reason, helper = await _why_off()
    return {"on": reason is None, "reason": reason,
            "detail": "Calls from away are on." if reason is None else OFF_BECAUSE[reason],
            "helper": helper}


_OFF = "Calls from away are off because "

#: One sentence per reason, in the order they are looked at.
OFF_BECAUSE = {
    "calls_off": _OFF + "calls are turned off (Settings → System → Advanced → Drop-in).",
    "calls_away_off": _OFF + "“Calls from away” is turned off (Settings → System → Advanced → Drop-in).",
    "chat_away_off": _OFF + "Chat from away is turned off, and calls use it.",
    "internet_off": _OFF + "the internet setting (Settings → Privacy → Internet) is “never”.",
    "mac": _OFF + "a Mac house can't carry their sound yet.",
    "not_linux": _OFF + "their sound needs the server to run on Linux.",
    "friend_houses_off": _OFF + "Friend Houses is turned off, and their sound needs its fast transfer "
                                "(Settings → Household → Friend Houses).",
    "fast_transfer_off": _OFF + "fast transfer is turned off (Settings → Household → Friend Houses).",
    "not_installed": _OFF + "fast transfer isn't downloaded yet (Domovoi keeps trying).",
    "helper_down": _OFF + "the fast-transfer part of Domovoi isn't running (Domovoi keeps trying).",
    "port_busy": _OFF + "something else is using fast transfer's port (Settings → Household → Friend Houses).",
    "no_call_audio": _OFF + "the fast-transfer part of Domovoi can't carry call sound.",
    "unknown": _OFF + "Domovoi couldn't read its own settings (try again shortly).",
}


async def _why_off() -> tuple[str | None, dict[str, bool]]:
    helper = {"running": False, "call_audio": False}
    try:
        from domovoi.away import store as away_store
        from domovoi.db.session import session_scope
        from domovoi.friend_houses import direct_service as ds

        h = ds.helper()
        helper = {"running": h is not None, "call_audio": getattr(h, "calls", False) is True}
        if not getattr(settings, "dropin_enabled", True):
            return "calls_off", helper
        if not getattr(settings, "calls_away_enabled", True):
            return "calls_away_off", helper
        async with session_scope() as s:
            house = await away_store.house_state(s)
        if house != "on":
            return "internet_off" if house == "internet_off" else "chat_away_off", helper
        if audio_ready():
            return None, helper
        if h is not None:
            return "port_busy" if getattr(h, "bound", True) is False else "no_call_audio", helper
        if ds.is_mac():
            return "mac", helper
        if ds._native_windows():
            return "not_linux", helper
        if not ds._fh_enabled():
            return "friend_houses_off", helper
        if not (await ds.load_settings()).enabled:
            return "fast_transfer_off", helper
        return "not_installed" if ds._STATE.get("problem") == "not_installed" else "helper_down", helper
    except Exception as e:  # noqa: BLE001 - an admin still gets a sentence
        log.warning("calls from away: the reason couldn't be worked out (%s)", type(e).__name__)
        return "unknown", helper


# ─── The phone's addresses (Security's C3) ──────────────────────────────


def _house_addresses() -> set[str]:
    """Every address that is the house's own (its interfaces). The helper's
    call mode (phase C3) adds what it learns (the router's public address,
    the STUN-mapped one) before it probes. Never probed, whatever a phone
    offers."""
    out: set[str] = set()
    try:
        import socket

        for info in socket.getaddrinfo(socket.gethostname(), None):
            out.add(str(info[4][0]).split("%")[0])
    except Exception:  # noqa: BLE001
        pass
    return out


#: IPv6 ranges that can carry an IPv4 address inside (a private one too),
#: which Python's ``is_global`` lets through on some versions: Teredo,
#: 6to4, and NAT64's well-known and local-use prefixes. Never a phone's.
TUNNEL_NETS = tuple(ipaddress.ip_network(n) for n in (
    "2001::/32", "2002::/16", "64:ff9b::/96", "64:ff9b:1::/48"))


def usable_phone_candidates(candidates: list[dict[str, Any]],
                            house_addresses: set[str] | None = None) -> tuple[list[dict[str, Any]], int]:
    """The phone's candidates the house may ever probe, and how many were
    dropped (Security's C3, CALLS.md 8.2): the friend-house rule
    (``direct_wire.usable``: never loopback, multicast, unspecified,
    link-local, reserved, broadcast or IPv4-mapped IPv6), plus two that
    only make sense for a phone that is away: a globally routable address
    only (no RFC 1918, no 100.64.0.0/10 carrier range, no fc00::/7, no
    Teredo, 6to4 or NAT64 address that could hide a private one), and
    none of the house's own addresses. The family must match the address;
    a repeat counts once."""
    from domovoi.friend_houses.direct_wire import usable

    own = _house_addresses() if house_addresses is None else house_addresses
    own_ips = set()
    for a in own:
        try:
            own_ips.add(ipaddress.ip_address(a))
        except ValueError:
            continue
    kept: list[dict[str, Any]] = []
    seen: set[tuple] = set()
    dropped = 0
    for c in candidates:
        try:
            ip = ipaddress.ip_address(str(c.get("address")))
            port = int(c.get("port"))
        except (ValueError, TypeError):
            dropped += 1
            continue
        if (ip.version != c.get("family") or not usable(ip) or not ip.is_global or ip in own_ips
                or any(ip in net for net in TUNNEL_NETS if net.version == ip.version)
                or not 1 <= port <= 0xFFFF):
            dropped += 1
            continue
        key = (ip.version, str(ip), port)
        if key in seen:
            dropped += 1
            continue
        seen.add(key)
        kept.append({"family": ip.version, "kind": c.get("kind"), "address": str(ip), "port": port})
    return kept, dropped


# ─── The lines ───────────────────────────────────────────────────────────


@dataclass
class AwayLine:
    """A phone's open ``call.listen`` on its away link. Duck-types the home
    line (``calls.ListenLine``) for the registry: ``send`` an event,
    ``closed``. Kept in memory only."""

    device_id: str
    person_id: int
    person_name: str | None
    conn: int
    req: int
    ring_only: bool = False
    created: float = field(default_factory=time.monotonic)
    closed: bool = False
    away: bool = True

    async def send(self, payload: dict[str, Any]) -> bool:
        if self.closed:
            return False
        from domovoi.away import bridge

        try:
            return await bridge._send(self.conn, self.req, "event", payload, end=False)
        except Exception:  # noqa: BLE001 — the listener is gone
            return False

    async def end(self, payload: dict[str, Any] | None = None) -> None:
        """End the request (replaced, or the connection's age is up)."""
        self.closed = True
        from domovoi.away import bridge

        try:
            await bridge._send(self.conn, self.req, "event", payload or {"type": "listen_ended"}, end=True)
        except Exception:  # noqa: BLE001
            pass


@dataclass
class AwayPhoneCall:
    """A call an away phone started into a room (``call.start``)."""

    call_id: str
    device_id: str
    person_id: int
    room_id: str
    conn: int
    created: float = field(default_factory=time.monotonic)
    media_tries: int = 0
    state: str = "connecting"


@dataclass
class _Away:
    """The away part of the core's call state (memory only)."""

    calls: dict[str, AwayPhoneCall] = field(default_factory=dict)
    ring_only_conns: dict[int, float] = field(default_factory=dict)
    #: The phone on each ring-only connection, kept even when its line is
    #: gone, so its age sweep never cuts a call (review 9).
    ring_only_devices: dict[int, str] = field(default_factory=dict)
    media_tries: dict[str, int] = field(default_factory=dict)
    sweeper: asyncio.Task | None = None


def _state(app: Any) -> _Away:
    st = app.state
    away = getattr(st, "calls_away", None)
    if not isinstance(away, _Away):
        away = _Away()
        st.calls_away = away
    return away


# ─── Who the phone is ────────────────────────────────────────────────────


async def _member(device_id: str) -> tuple[int, str | None] | None:
    """``(person_id, name)`` when the away phone is a household member's
    own (claimed, not a shared screen), else None."""
    from sqlalchemy import text

    from domovoi.db.session import session_scope

    async with session_scope() as s:
        row = (await s.execute(
            text("SELECT d.owner_person_id, p.name, COALESCE(d.shared_screen, false) FROM devices d "
                 "LEFT JOIN people p ON p.id = d.owner_person_id WHERE d.device_id = :d"),
            {"d": device_id})).first()
    if row is None or row[0] is None or row[2]:
        return None
    return int(row[0]), row[1]


# ─── Requests ────────────────────────────────────────────────────────────


async def _reply(conn: int, req: int, kind: str, body: dict[str, Any], *, end: bool) -> None:
    from domovoi.away import bridge

    await bridge._send(conn, req, kind, body, end=end)


async def _err(conn: int, req: int, code: str, detail: str | None = None, **extra: Any) -> None:
    await _reply(conn, req, "err", {"code": code, "detail": detail or REASONS.get(code, code), **extra}, end=True)


async def handle(conn: int, req: int, device_id: str, request: Any, *, ring_only: bool,
                 hybrid: bool = False) -> None:
    """One ``call.*`` request from an away phone (the listener checked its
    shape and the phone's key). Always ends with RESP or ERR, except
    ``call.listen``, which stays open with EVENTs."""
    op = request.op
    body = request.to_json()
    try:
        if ring_only and op == "call.start":
            # The always-on link never starts a call (C4.1): the listener
            # refuses it first; this is the second check.
            await _err(conn, req, "not_allowed", "A call starts from the app's open screen, never this link.")
            return
        if not getattr(settings, "dropin_enabled", True):
            await _err(conn, req, "calls_off")
            return
        if not getattr(settings, "calls_away_enabled", True):
            await _err(conn, req, "calls_away_off")
            return
        member = await _member(device_id)
        if member is None:
            await _err(conn, req, "not_a_member")
            return
        app = _app()
        if op == "call.listen":
            await _listen(app, conn, req, device_id, member, bool(body.get("ring_only")))
        elif op == "call.answer":
            await _answer(app, conn, req, device_id, body["call_id"])
        elif op == "call.decline":
            calls.registry(app).decline(device_id, body["call_id"], body.get("reason"))
            await _reply(conn, req, "resp", {}, end=True)
        elif op == "call.start":
            await _start(app, conn, req, device_id, member, body["room_id"])
        elif op == "call.media":
            await _media(app, conn, req, device_id, body, member=member, hybrid=hybrid)
        elif op == "call.result":
            await _result(app, conn, req, device_id, body)
        elif op == "call.hangup":
            await _hangup(app, conn, req, device_id, body["call_id"])
        else:
            await _err(conn, req, "bad_request", "unknown op")
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001 — answered as unavailable
        log.warning("calls from away: a request failed (%s)", type(e).__name__)
        try:
            await _err(conn, req, "unavailable")
        except Exception:  # noqa: BLE001
            pass


async def _listen(app: Any, conn: int, req: int, device_id: str, member: tuple[int, str | None],
                  ring_only: bool) -> None:
    reg = calls.registry(app)
    line = AwayLine(device_id=device_id, person_id=member[0], person_name=member[1], conn=conn, req=req,
                    ring_only=ring_only)
    old = reg.add_line(line)
    if old is not None:
        await close_line(old, "replaced")
    if ring_only:
        _state(app).ring_only_conns.setdefault(conn, time.monotonic())
        _state(app).ring_only_devices[conn] = device_id
        _ensure_sweeper(app)
    # RESP, and the request stays open: rings come as EVENTs on it. The
    # STUN list comes here too, so a phone can find its own internet
    # address BEFORE it sends call.media's candidates.
    stun, outside = await listen_stun()
    body: dict[str, Any] = {"calls": 1, "audio": audio_ready(),
                            "ring_timeout_sec": int(getattr(settings, "dropin_ring_timeout_sec", 30) or 30),
                            "stun": stun, "outside_lookups": outside}
    # The rooms this phone can call, so one that never saw home can pick one.
    # Left out (the phone keeps what it knew) when no call could carry sound
    # or the rooms can't be checked; an empty list means there is none.
    rooms = await call_rooms(app) if body["audio"] else None
    if rooms is not None:
        body["rooms"] = rooms
    await _reply(conn, req, "resp", body, end=False)


def _room_cannot(state: Any, room_id: str) -> str | None:
    """Why no call can go into ``room_id`` right now (an ``ERR`` code), for
    a room that isn't a kids' room. ``call.start`` and the room list share
    it, so the list never offers a room a call would be refused from. A busy
    room stays listed: that passes."""
    speaker = state.active_sessions.get(room_id)
    if speaker is None:
        return "room_offline"
    # The call opens the SPEAKER's microphone, which in a room of several
    # needn't be the satellite with the room's id.
    if not satellite_cancels_echo(state, speaker, room_id):
        return "room_no_aec"
    return None


def _clip_utf16(value: str, units: int) -> str:
    return value.encode("utf-16-le", "replace")[: units * 2].decode("utf-16-le", "ignore").strip()


async def call_rooms(app: Any) -> list[dict[str, str]] | None:
    """``[{"id", "name"}]``: the rooms a household member may call from away
    now (online, echo cancelling, never a kids' room), by name, at most
    :data:`MAX_LISTEN_ROOMS`. A room that asks first is listed: the call
    itself asks it (``AwayDropin.away``). None when the kids' rooms or the
    names can't be read: nothing is offered unchecked."""
    from domovoi import calls_store, kids_room
    from domovoi.away import wire
    from domovoi.db.session import session_scope

    try:
        state = app.state
        ids = [r for r in list(state.active_sessions)
               if wire._ROOM_ID.match(r) and len(r) <= ROOM_TEXT_MAX and _room_cannot(state, r) is None]
        out: list[dict[str, str]] = []
        if ids:
            async with session_scope() as s:
                for room_id in ids:
                    if await kids_room.get_kids_room(s, room_id) is not None:
                        continue
                    name = _clip_utf16(await calls_store.room_label(s, room_id), ROOM_TEXT_MAX)
                    out.append({"id": room_id, "name": name or room_id})
    except Exception as e:  # noqa: BLE001 - a listen never fails on this
        log.warning("calls from away: the rooms couldn't be listed (%s)", type(e).__name__)
        return None
    out.sort(key=lambda r: (r["name"].casefold(), r["id"]))
    return out[:MAX_LISTEN_ROOMS]


async def listen_stun() -> tuple[list[dict[str, Any]], bool]:
    """The house's STUN list and whether it may ask outside servers, as
    call.media's RESP gives them. Empty and False when the admin chose
    "Don't ask outside servers", or when the settings can't be read."""
    from domovoi.friend_houses import direct_service as ds

    try:
        house = await ds.load_settings()
    except Exception as e:  # noqa: BLE001 - a listen never fails on this
        log.info("calls from away: the STUN list couldn't be read (%s)", type(e).__name__)
        return [], False
    if house.no_outside_lookups:
        return [], False
    return [{"host": n, "port": p} for n, p in house.stun_list], True


async def close_line(line: Any, reason: str) -> None:
    """End an older line of the same phone: a home line's socket closes,
    an away line's request ends."""
    line.closed = True
    if isinstance(line, AwayLine):
        await line.end({"type": "listen_ended", "reason": reason})
        return
    try:
        await line.ws.close(code=1000, reason=reason)
    except Exception:  # noqa: BLE001 — already gone
        pass


async def _answer(app: Any, conn: int, req: int, device_id: str, call_id: str) -> None:
    reg = calls.registry(app)
    code = await reg.answer(device_id, call_id)
    if code is not None:
        await _err(conn, req, code)
        return
    call = reg.calls.get(call_id)
    if call is not None:
        # The direct link takes longer to set up than a home socket.
        call.audio_deadline = asyncio.get_running_loop().time() + AWAY_MEDIA_SEC
        call.away_answer = True
    await _reply(conn, req, "resp", {}, end=True)


async def _start(app: Any, conn: int, req: int, device_id: str, member: tuple[int, str | None],
                 room_id: str) -> None:
    from domovoi import kids_room

    state = app.state
    reg = calls.registry(app)
    away = _state(app)
    if await kids_room.is_kids_room(room_id):
        await _err(conn, req, "kids_room")
        return
    cannot = _room_cannot(state, room_id)
    if cannot is not None:
        await _err(conn, req, cannot)
        return
    if room_id in state.active_dropins or reg.room_ringing(room_id) is not None:
        await _err(conn, req, "room_busy")
        return
    # Refused here, where the app shows the sentence.
    from domovoi import mic_state

    muted = mic_state.refusal(app, room_id)
    if muted is not None:
        await _err(conn, req, mic_state.CODE, muted)
        return
    _expire(away)
    from domovoi import calls_away_media

    # Every away call the house has going: started ones (connecting or
    # live) and the media of rooms' calls an away phone answered.
    live = {c.call_id: c.device_id for c in away.calls.values()}
    live.update({m.call_id: m.device_id for m in calls_away_media._LIVE.values()})
    if sum(1 for d in live.values() if d == device_id) >= AWAY_CALLS_PER_PHONE \
            or len(live) >= AWAY_CALLS_PER_HOUSE:
        await _err(conn, req, "busy")
        return
    if not reg.phone_may_call(device_id):
        await _err(conn, req, "rate", retry_after=600)
        return
    call = AwayPhoneCall(call_id=calls.new_call_id(), device_id=device_id, person_id=member[0],
                         room_id=room_id, conn=conn)
    away.calls[call.call_id] = call
    # Nothing touches the room yet: the media first, so a call that can't
    # connect never disturbs it (CALLS.md 7).
    await _reply(conn, req, "resp", {"call_id": call.call_id, "state": "connecting"}, end=True)


def _expire(away: _Away, now: float | None = None, reg: Any = None) -> None:
    now = time.monotonic() if now is None else now
    for cid, c in list(away.calls.items()):
        if c.state == "connecting" and now - c.created > START_MEDIA_SEC:
            away.calls.pop(cid, None)
    # A call's media tries go with the call.
    for cid in list(away.media_tries):
        if cid not in away.calls and (reg is None or cid not in reg.calls):
            away.media_tries.pop(cid, None)


def kinds_text(candidates: list[Any]) -> str:
    """Candidates counted by kind, for the log. Never an address."""
    from collections import Counter

    n = Counter(str(c.get("kind")) if isinstance(c, dict) else "?" for c in candidates)
    return ", ".join(f"{k} {v}" for k, v in sorted(n.items())) or "none"


async def _media(app: Any, conn: int, req: int, device_id: str, body: dict[str, Any], *,
                 member: tuple[int, str | None] = (0, None), hybrid: bool = False) -> None:
    reg = calls.registry(app)
    away = _state(app)
    _expire(away, reg=reg)
    call_id = body["call_id"]
    started = away.calls.get(call_id)
    rung = reg.calls.get(call_id)
    mine = (started is not None and started.device_id == device_id) or (
        rung is not None and rung.answered_by == device_id and rung.state == "answered")
    if not mine:
        await _err(conn, req, "not_ringing")
        return
    tries = away.media_tries.get(call_id, 0) + 1
    away.media_tries[call_id] = tries
    if tries > MEDIA_TRIES:
        await _err(conn, req, "rate", retry_after=60)
        return
    offered = list(body.get("candidates") or [])
    kept, dropped = usable_phone_candidates(offered)
    if dropped:
        log.info("calls from away: %d of the phone's candidate addresses dropped by the filter (offered: %s)",
                 dropped, kinds_text(offered))
    if not audio_ready():
        _fail(app, call_id, "helper_down")
        await _err(conn, req, "helper_down")
        return
    from domovoi import calls_away_media

    if calls_away_media.live_for(call_id) is not None:
        await _err(conn, req, "busy", "This call is already connecting.")
        return
    if started is not None:
        started.state = "media"
    try:
        await calls_away_media.run(
            app, conn=conn, req=req, device_id=device_id, body=body, hybrid=hybrid,
            started=started, rung=rung if started is None else None, kept=kept, member=member,
            fail=lambda reason: _fail(app, call_id, reason),
            err=lambda code, detail=None: _err(conn, req, code, detail))
    finally:
        cur = away.calls.get(call_id)
        if cur is not None and cur.state != "connecting":
            away.calls.pop(call_id, None)


def _fail(app: Any, call_id: str, reason: str) -> None:
    """A call from away that can't connect: a started one is forgotten (the
    room was never disturbed); a room's call this phone answered ends with
    the reason, said in the room."""
    away = _state(app)
    away.calls.pop(call_id, None)
    reg = calls.registry(app)
    rung = reg.calls.get(call_id)
    if rung is not None and rung.state == "answered":
        rung.fail_reason = reason
        rung.state = "ended"
        if rung.audio is not None and not rung.audio.done():
            rung.audio.set_result(None)


async def _result(app: Any, conn: int, req: int, device_id: str, body: dict[str, Any]) -> None:
    call_id = body["call_id"]
    started = _state(app).calls.get(call_id)
    rung = calls.registry(app).calls.get(call_id)
    mine = (started is not None and started.device_id == device_id) or (
        rung is not None and rung.answered_by == device_id)
    if not mine:
        await _err(conn, req, "not_ringing")
        return
    if not body.get("connected"):
        from domovoi import calls_away_media

        reason = str(body.get("reason") or "failed")
        calls_away_media.cancel(call_id, reason)
        _fail(app, call_id, reason)
    await _reply(conn, req, "resp", {}, end=True)


async def _hangup(app: Any, conn: int, req: int, device_id: str, call_id: str) -> None:
    from domovoi import calls_away_media

    media = calls_away_media.live_for(call_id)
    if media is not None and media.device_id == device_id:
        # Connecting: it stops before the room is reached. Live: the leg
        # tears down and the room hears the end chime.
        calls_away_media.cancel(call_id, "ended")
    away = _state(app)
    started = away.calls.get(call_id)
    if started is not None and started.device_id == device_id:
        away.calls.pop(call_id, None)
    reg = calls.registry(app)
    rung = reg.calls.get(call_id)
    if rung is not None and rung.answered_by == device_id:
        _fail(app, call_id, "cancelled")
    await _reply(conn, req, "resp", {}, end=True)


# ─── The connection's end, and the ring-only link's age ──────────────────


def connection_closed(conn: int) -> None:
    """The listener says an away connection ended: its line goes (a ring
    to it counts as not answered), its calls that hadn't connected go.
    Nothing is written anywhere (C4.3)."""
    app = _app()
    reg = calls.registry(app)
    for line in list(reg.lines.values()):
        if isinstance(line, AwayLine) and line.conn == conn:
            reg.remove_line(line)
    away = _state(app)
    away.ring_only_conns.pop(conn, None)
    away.ring_only_devices.pop(conn, None)
    from domovoi import calls_away_media

    calls_away_media.cancel_connecting(conn, "link_lost")
    # A live call goes on over its direct link, but the phone's standing is
    # read again now: a connection cut because the phone was revoked ends
    # its call too (R8M-ROOMS-1).
    calls_away_media.recheck_now(conn)
    for cid, c in list(away.calls.items()):
        # A call whose audio is up goes on over the direct link (it ends
        # with link_lost if that goes too); one still connecting goes.
        if c.conn == conn and c.state == "connecting":
            away.calls.pop(cid, None)


def max_age_sec() -> float:
    return max(0.1, float(getattr(settings, "calls_ring_link_max_age_h", 24.0) or 24.0)) * 3600.0


def _device_in_a_live_call(app: Any, device_id: str) -> bool:
    reg = calls.registry(app)
    if any(c.answered_by == device_id and c.state in ("answered", "opening", "open")
           for c in reg.calls.values()):
        return True
    if any(c.device_id == device_id for c in _state(app).calls.values()):
        return True
    from domovoi import calls_away_media

    if any(m.device_id == device_id for m in calls_away_media._LIVE.values()):
        return True
    leg = calls.phone_leg_id(device_id)
    return leg in getattr(app.state, "active_dropins", {})


async def sweep(app: Any, now: float | None = None) -> list[int]:
    """Close every ring-only connection past its maximum age (``BYE
    max_age``: the phone makes a fresh handshake), unless its phone is in
    a call: the refresh then waits until the call ends. Returns the
    connections closed."""
    from domovoi.away import bridge

    now = time.monotonic() if now is None else now
    away = _state(app)
    reg = calls.registry(app)
    closed = []
    for conn, since in list(away.ring_only_conns.items()):
        if now - since < max_age_sec():
            continue
        line = next((x for x in reg.lines.values() if isinstance(x, AwayLine) and x.conn == conn), None)
        device = line.device_id if line is not None else away.ring_only_devices.get(conn)
        if device is not None and _device_in_a_live_call(app, device):
            continue
        if any(m.conn == conn for m in _media_live()):
            continue  # a call's media request is open on this connection
        away.ring_only_conns.pop(conn, None)
        away.ring_only_devices.pop(conn, None)
        if line is not None:
            reg.remove_line(line)
        try:
            await bridge._send(conn, 0, "bye", {"code": "max_age"}, end=True)
        except Exception:  # noqa: BLE001
            pass
        closed.append(conn)
    return closed


def _media_live() -> list[Any]:
    from domovoi import calls_away_media

    return list(calls_away_media._LIVE.values())


def _ensure_sweeper(app: Any) -> None:
    away = _state(app)
    if away.sweeper is not None and not away.sweeper.done():
        return

    async def loop() -> None:
        while True:
            await asyncio.sleep(SWEEP_EVERY_SEC)
            try:
                await sweep(app)
            except Exception as e:  # noqa: BLE001 — the sweep never stops
                log.warning("calls from away: the ring-only sweep failed (%s)", type(e).__name__)
            if not _state(app).ring_only_conns:
                return

    away.sweeper = asyncio.get_running_loop().create_task(loop(), name="calls-away-sweep")

