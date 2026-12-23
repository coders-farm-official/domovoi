"""Calls from away, the audio (1.6.0, phase C3; design note CALLS.md 4 and
8.2; wire: docs/API_REFERENCE.md, "Calls from away").

``call.media`` sets up the direct link for one call and carries it:

1. The house's half of TRANSPORT.md's OFFER / ANSWER / GO in one round
   trip (the phone always starts): the helper prepares an attempt (a fresh
   key pair and token half), probes the house's NAT (opening the router
   mapping for the call only), and the phone's candidates are filtered
   again with everything the house now knows is its own. The ``RESP``
   carries the house's key, token half, ``pq_half``, its internet-facing
   candidates (never its LAN addresses: the phone is away), the STUN list
   and the "Don't ask outside servers" switch, ``go_delay_ms`` and the
   ``step`` both ends run.
   When the phone offered no address the house can send to, the step is
   ``dial`` and the house only answers: the phone dials the house's
   confirmed router mapping or the owner's port forward (without one the
   call is refused before the helper attempts anything).
2. The request stays open. The helper runs the step as the responder,
   with the psk ``HKDF-SHA256(salt = call_id, ikm = pq_half_phone ||
   pq_half_house, info = "domovoi-call-direct-pq-v1")`` mixed into the
   link's keys, then opens the call (``call-open``).
3. The call's leg joins the room through the drop-in bridge exactly as a
   phone at home does: :class:`AwayDropin` for a phone's call into a room
   (ask-first counts it as a call from away), :class:`AwayCallAudio` for a
   room's call the phone answered. Its ``ws`` is :class:`HelperLink`: the
   room's PCM goes to the helper in 640-byte frames (``call-audio``), and
   the phone's comes back decoded (``call-pcm``). **The core never parses
   a byte that came over UDP**: it checks each frame's length and nothing
   else. The helper decodes Opus in its sandbox.
4. ``EVENT``s on the request: ``connected`` (with ``future_proof``),
   ``room_ringing`` (an ask-first room is being asked), ``open`` (the room
   is in the call) and finally ``ended`` (``reason``), which ends it.

**Future-proof** is true only when the helper says the psk was mixed into
the link's keys (secret-stream derives its datagram keys from the mixed
handshake hash: fh_direct/test/pq.test.js) AND both ``pq_half``s went over
a DAC2 connection (the listener says which). Otherwise the call has no
label at all (owner rule: no negative label).

Nothing here is written anywhere but the call log's ``via`` and
``future_proof``. Keys, tokens, ``pq_half``s, the psk and addresses live in
memory for the call.
"""

from __future__ import annotations

import asyncio
import base64
import ipaddress
import json
import logging
import secrets
from dataclasses import dataclass, field
from typing import Any

from domovoi import calls
from domovoi.config import settings

log = logging.getLogger(__name__)

#: One frame each way: 20 ms of 16 kHz mono int16.
PCM_BYTES = 640
#: Frames from the phone waiting for the room (500 ms); older ones go.
QUEUE_FRAMES = 25
#: The room's PCM waiting to make a whole frame, at most (1 s).
OUT_BUFFER_MAX = PCM_BYTES * 50
#: Whole frames waiting for the helper (500 ms); the oldest go when full,
#: so a slow helper never holds up the room's audio.
OUT_QUEUE_FRAMES = 25
#: When both ends start the step, after the RESP. The punch keeps probing
#: for 10 s, so the ends needn't start together: the house's early probes
#: just wait for the phone's to open its NAT. (Was 1.5 s; Testing's "18 s"
#: was the NAT probe, see QUICK_STUN_MS in fh_direct/src/main.js.)
GO_DELAY_MS = 250
#: One step: up to a 10 s window plus the stream (as fast transfer).
STEP_SEC = 30.0
#: How often a live call looks at the switches.
WATCH_SEC = 1.0
CALL_PSK_INFO = b"domovoi-call-direct-pq-v1"
#: The helper's events that belong to a call.
CALL_EVENTS = frozenset({"call-pcm", "call-report", "call-closed"})

#: The helper's own counts for a call, logged at its end (never an address).
CODEC_COUNTS = ("fec", "concealed", "silent", "bad", "decode_errors")
#: The helper's reasons, as the phone hears them.
HELPER_REASONS = {"ended": "ended", "link_lost": "link_lost", "damaged": "damaged"}


def call_raw(call_id: str) -> bytes | None:
    from domovoi.calls_store import unb64url

    return unb64url(call_id, calls.CALL_ID_BYTES)


def attempt_id(raw: bytes) -> bytes:
    """The direct link's attempt id: the call id's first 16 bytes (the
    phone derives the same, CALLS.md 4.3)."""
    return raw[:16]


def call_psk(raw_call_id: bytes, pq_half_phone: bytes, pq_half_house: bytes) -> bytes:
    """CALLS.md 4.2 step 4. The phone's half first (it always starts)."""
    from domovoi.friend_houses import direct_wire as dw

    if len(pq_half_phone) != 32 or len(pq_half_house) != 32:
        raise ValueError("each pq_half is 32 bytes")
    return dw._hkdf_sha256(raw_call_id, pq_half_phone + pq_half_house, CALL_PSK_INFO)


def has_dial_port(candidates: list[dict[str, Any]]) -> bool:
    """Whether the house has a port a phone outside can dial: a confirmed
    router mapping or the owner's forward, at a public address. An address
    only STUN or a guess knows of doesn't count."""
    for c in candidates:
        if c.get("kind") not in ("upnp", "forward"):
            continue
        try:
            if ipaddress.ip_address(str(c.get("address"))).is_global:
                return True
        except ValueError:
            continue
    return False


def could_have_port(house: Any) -> bool:
    """Whether the settings allow a dialable port at all: UPnP / NAT-PMP,
    or a forward (which needs an outside lookup to know the address)."""
    return bool(house.upnp or (house.forward and not house.no_outside_lookups))


def report_addresses(report: dict[str, Any]) -> set[str]:
    """Every address a NAT report says is the house's own."""
    out: set[str] = set()
    for key in ("lan", "ipv6"):
        for a in report.get(key) or []:
            out.add(str(a))
    if report.get("external"):
        out.add(str(report["external"]))
    mapped = report.get("mapped")
    if isinstance(mapped, dict) and mapped.get("address"):
        out.add(str(mapped["address"]))
    return out


# ─── The leg's socket ────────────────────────────────────────────────────


class HelperLink:
    """The ``ws`` an away call's leg uses (the bridge only ever calls
    ``send_bytes``, ``send_text``, ``receive``, ``accept`` and ``close`` on
    a phone's): the helper's call orders and events in its place."""

    def __init__(self, app: Any, helper: Any, call_hex: str, on_text: Any) -> None:
        self.app = app
        self.helper = helper
        self.call_hex = call_hex
        self.on_text = on_text
        self._in: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._out = bytearray()
        self._frames: asyncio.Queue[bytes] = asyncio.Queue(maxsize=OUT_QUEUE_FRAMES)
        self._writer: asyncio.Task | None = None
        self.closed = False
        self.reason: str | None = None
        # Whether the helper still has to be told (the call ended here,
        # not there), and whether it was.
        self._tell = True
        self._told = False
        self.counts = {"in": 0, "out": 0, "dropped": 0, "dropped_out": 0, "bad": 0}

    async def accept(self) -> None:
        return None

    async def send_bytes(self, data: bytes) -> None:
        """The room's PCM (chimes, its microphone), in whatever sizes the
        bridge has, re-cut into 640-byte frames for the helper. Never waits
        on the helper: the frames queue for a writer of their own, and the
        oldest go when the queue is full (the room's relay must not stall)."""
        if self.closed:
            raise ConnectionError("the call ended")
        self._out += data
        if len(self._out) > OUT_BUFFER_MAX:
            del self._out[:len(self._out) - OUT_BUFFER_MAX]
        while len(self._out) >= PCM_BYTES:
            frame = bytes(self._out[:PCM_BYTES])
            del self._out[:PCM_BYTES]
            if self._frames.full():
                self._frames.get_nowait()
                self.counts["dropped_out"] += 1
            self._frames.put_nowait(frame)
        if self._writer is None:
            self._writer = asyncio.ensure_future(self._write())

    async def _write(self) -> None:
        while not self.closed:
            frame = await self._frames.get()
            try:
                await self.helper.post("call-audio", call=self.call_hex,
                                       pcm=base64.b64encode(frame).decode("ascii"))
            except Exception:  # noqa: BLE001 — the helper is gone: so is the call
                self.gone("helper_down", helper_knows=True)
                return
            self.counts["out"] += 1

    async def send_text(self, text: str) -> None:
        try:
            msg = json.loads(text)
        except ValueError:
            return
        if isinstance(msg, dict):
            await self.on_text(msg)

    async def receive(self) -> dict[str, Any]:
        return await self._in.get()

    def pcm(self, frame: bytes) -> None:
        """A decoded frame from the phone: exactly 640 bytes, or dropped."""
        if self.closed:
            return
        if len(frame) != PCM_BYTES:
            self.counts["bad"] += 1
            return
        while self._in.qsize() >= QUEUE_FRAMES:
            self._in.get_nowait()
            self.counts["dropped"] += 1
        self._in.put_nowait({"type": "websocket.receive", "bytes": frame})
        self.counts["in"] += 1

    def gone(self, reason: str, *, helper_knows: bool = False) -> None:
        """The call ended outside the bridge (the helper, the phone, a
        switch): the leg's pump sees a disconnect and tears down.
        ``helper_knows``: the helper ended it, so it isn't told again."""
        if self.reason is None:
            self.reason = reason
        if not self.closed:
            self._tell = not helper_knows
            self.closed = True
            self._in.put_nowait({"type": "websocket.disconnect"})

    async def close(self) -> None:
        self.gone(self.reason or "ended")
        if self._writer is not None and not self._writer.done():
            self._writer.cancel()
        if self._tell and not self._told:
            self._told = True
            try:
                await self.helper.call("call-close", timeout=5.0, call=self.call_hex)
            except Exception:  # noqa: BLE001 — the helper is gone: so is the call
                pass


def _leg_classes():
    from domovoi.phone_dropin import PhoneDropinSession

    class AwayDropin(PhoneDropinSession):
        """An away phone's call into a room: the LAN phone's drop-in, with
        the room's "Ask first for calls from away" counting it as away."""

        away = True

    class AwayCallAudio(calls.CallAudioSession):
        """The leg of a room's call that an away phone answered."""

    return AwayDropin, AwayCallAudio


# ─── One call's media ────────────────────────────────────────────────────


@dataclass
class Media:
    call_id: str
    device_id: str
    conn: int
    req: int
    hybrid: bool
    link: HelperLink | None = None
    leg: Any = None
    future_proof: bool = False
    task: asyncio.Task | None = None
    reports: dict[str, Any] = field(default_factory=dict)
    #: The house helper's own codec counts, from its call-closed event.
    codec: dict[str, int] = field(default_factory=dict)
    #: Set while the call is still connecting when it must not go on: the
    #: phone hung up, its away connection closed, a switch went off.
    cancelled: str | None = None
    #: Re-read the phone's standing at the next look (recheck_now).
    recheck: bool = False


class _Stopped(Exception):
    pass


async def _guard(m: Media, coro: Any) -> Any:
    """Await one setup step, but stop it (and the call) as soon as the
    call is cancelled or a switch goes off: looked at every WATCH_SEC."""
    task = asyncio.ensure_future(coro)
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=WATCH_SEC)
            if done:
                return task.result()
            _check(m)
    finally:
        if not task.done():
            task.cancel()


def _check(m: Media) -> None:
    why = m.cancelled or _switches_off()
    if why is not None:
        m.cancelled = why
        raise _Stopped(why)


def cancel(call_id: str, reason: str) -> bool:
    """Stop a call: while it connects, it never reaches the room; once its
    leg runs, the leg tears down. Returns whether there was one."""
    m = live_for(call_id)
    if m is None:
        return False
    if m.cancelled is None:
        m.cancelled = reason
    if m.link is not None:
        m.link.gone(reason)
    return True


def cancel_connecting(conn: int, reason: str) -> None:
    """The away connection ``conn`` closed: its calls still connecting stop
    (one whose audio is up goes on over the direct link)."""
    for m in list(_LIVE.values()):
        if m.conn == conn and m.link is None and m.cancelled is None:
            m.cancelled = reason


_LIVE: dict[str, Media] = {}   # helper call hex -> Media


def live_for(call_id: str) -> Media | None:
    return next((m for m in _LIVE.values() if m.call_id == call_id), None)


def live_count() -> int:
    return len(_LIVE)


def on_helper_event(msg: dict[str, Any]) -> None:
    """A call's event from the helper (no id: not an answer to an order)."""
    m = _LIVE.get(str(msg.get("call", "")))
    if m is None or m.link is None:
        return
    ev = msg.get("ev")
    if ev == "call-pcm":
        raw = msg.get("pcm")
        if not isinstance(raw, str) or len(raw) > 1024:
            m.link.counts["bad"] += 1
            return
        try:
            frame = base64.b64decode(raw, validate=True)
        except (ValueError, TypeError):
            m.link.counts["bad"] += 1
            return
        m.link.pcm(frame)
    elif ev == "call-report":
        m.reports = {k: msg.get(k) for k in ("loss", "late", "jitter_ms", "buffer_ms") if isinstance(msg.get(k), int)}
    elif ev == "call-closed":
        m.codec = {k: int(msg[k]) for k in CODEC_COUNTS
                   if isinstance(msg.get(k), int) and not isinstance(msg.get(k), bool) and 0 <= msg[k] < 10**9}
        m.link.gone(HELPER_REASONS.get(str(msg.get("reason")), "ended"), helper_knows=True)


def helper_gone() -> None:
    """The helper stopped: every call it carried ends (``helper_down``)."""
    for m in list(_LIVE.values()):
        if m.link is not None:
            m.link.gone("helper_down", helper_knows=True)


def end_all(reason: str) -> int:
    """End every live away call (a switch went off). Returns how many."""
    n = 0
    for m in list(_LIVE.values()):
        if m.link is not None and not m.link.closed:
            m.link.gone(reason)
            n += 1
    return n


async def _event(conn: int, req: int, payload: dict[str, Any], *, end: bool = False) -> None:
    from domovoi.away import bridge

    try:
        await bridge._send(conn, req, "event", payload, end=end)
    except Exception:  # noqa: BLE001 — the away link is gone; the call isn't
        pass


async def _reply(conn: int, req: int, kind: str, body: dict[str, Any], *, end: bool) -> None:
    from domovoi.away import bridge

    await bridge._send(conn, req, kind, body, end=end)


#: A live call re-reads the phone's standing this often, the same bound as
#: a call at home (admin_auth.LIVE_MIC_RECHECK_SEC), and at once when the
#: phone's away connection closes; after STANDING_MAX_FAILURES reads the
#: database couldn't answer, the call ends (R8M-ROOMS-1).
STANDING_EVERY_SEC = 30.0
STANDING_MAX_FAILURES = 3


async def _standing(device_id: str) -> str | None:
    """None while the phone may still call from away; else why not: it is
    no longer a household member's own (claimed, not a shared screen), its
    away enrolment no longer counts (a new household token, a changed
    device key, its keys dropped), or away chat is off for the house."""
    from domovoi.away import store as away_store
    from domovoi.calls_away import _member
    from domovoi.db.session import session_scope

    if await _member(device_id) is None:
        return "revoked"
    async with session_scope() as s:
        if not await away_store.is_enrolled(s, device_id):
            return "revoked"
        if await away_store.house_state(s) != "on":
            return "away_off"
    return None


async def _kids_room(room_id: str) -> bool:
    """Whether ``room_id`` is a kids' room now (raises when it can't tell:
    the caller judges)."""
    from domovoi import kids_room

    return bool(await kids_room.is_kids_room(room_id))


def recheck_now(conn: int) -> None:
    """The away connection ``conn`` closed: its live calls re-read the
    phone's standing at their next look, not at the next interval (a phone
    revoked has its connection cut within seconds)."""
    for m in list(_LIVE.values()):
        if m.conn == conn:
            m.recheck = True


def _switches_off() -> str | None:
    if not getattr(settings, "dropin_enabled", True):
        return "calls_off"
    if not getattr(settings, "calls_away_enabled", True):
        return "calls_away_off"
    return None


async def run(app: Any, *, conn: int, req: int, device_id: str, body: dict[str, Any], hybrid: bool,
              started: Any, rung: Any, kept: list[dict[str, Any]], member: tuple[int, str | None],
              fail: Any, err: Any) -> None:
    """The whole of one ``call.media``: the exchange, the link, the leg.
    ``started`` is the phone's own call into a room (``call.start``),
    ``rung`` a room's call it answered; ``fail(reason)`` ends either
    before the room is in it; ``err(code)`` answers the request."""
    from domovoi.calls_away import (NO_HOUSE_PORT, NO_PHONE_ADDRESS, REASONS, _house_addresses, kinds_text,
                                    usable_phone_candidates)
    from domovoi.friend_houses import direct_service as ds

    call_id = body["call_id"]
    raw = call_raw(call_id)
    h = ds.helper()
    if raw is None or h is None or not getattr(h, "calls", False):
        fail("helper_down")
        await err("helper_down")
        return
    from domovoi.calls_store import b64url, unb64url

    pub = unb64url(body.get("pub"), 32)
    token = unb64url(body.get("token_half"), 32)
    pq_phone = unb64url(body.get("pq_half"), 32)
    if pub is None or token is None or pq_phone is None:
        fail("failed")
        await err("bad_request", "pub, token_half and pq_half are 32 bytes each")
        return
    aid = attempt_id(raw).hex()
    if aid in _LIVE:
        await err("busy", "This call is already connecting.")
        return
    # Registered before anything is awaited: a second call.media for the
    # same call can't slip in between.
    m = Media(call_id=call_id, device_id=device_id, conn=conn, req=req, hybrid=hybrid)
    _LIVE[aid] = m
    report: dict[str, Any] = {}
    answered = False
    asked = False  # whether the helper has had an order for this call
    reason = "failed"
    offered = list(body.get("candidates") or [])

    async def no_way(nothing_offered: bool) -> None:
        """No address to send to and no port to be dialled at."""
        cause = "phone_no_address" if nothing_offered else "house_no_port"
        log.info("calls from away: no way through (%s; the phone offered: %s; usable: %s)",
                 cause, kinds_text(offered), kinds_text(kept))
        fail("no_direct_path")
        await err("no_direct_path", NO_PHONE_ADDRESS if nothing_offered else NO_HOUSE_PORT)

    try:
        house = await ds.load_settings()
        if not kept and not could_have_port(house):
            await no_way(True)
            return
        try:
            asked = True
            prep = await _guard(m, h.call("prepare", attempt=aid))
            report = await _guard(m, ds.probe(house, map_router=True, quick=True))
        except ds.HelperDown:
            fail("helper_down")
            await err("helper_down")
            return
        # Again, now that the house knows its public and mapped addresses.
        kept, dropped = usable_phone_candidates(kept, _house_addresses() | report_addresses(report))
        if dropped:
            log.info("calls from away: %d more of the phone's candidate addresses dropped", dropped)
        _check(m)
        mine = [c for c in ds._cand_dicts(ds.candidates(report, house)) if c["kind"] != "lan"]
        # What the house can send to: IPv4, and IPv6 only with IPv6 of its
        # own. Nothing: it can only answer, so it needs a port to be dialled.
        passive = not any(c["family"] == 4 or report.get("ipv6") for c in kept)
        if passive and not has_dial_port(mine):
            await no_way(not kept)
            return
        pq_house = secrets.token_bytes(32)
        psk = call_psk(raw, pq_phone, pq_house)
        # Passive: the phone dials, the house answers, whatever the punch
        # setting says.
        step = "punch" if house.punch and not passive else "dial"
        await _reply(conn, req, "resp", {
            "pub": b64url(bytes.fromhex(prep["public_key"])),
            "token_half": b64url(bytes.fromhex(prep["token"])),
            "pq_half": b64url(pq_house),
            "candidates": mine,
            "stun": [] if house.no_outside_lookups else [{"host": n, "port": p} for n, p in house.stun_list],
            "outside_lookups": not house.no_outside_lookups,
            "go_delay_ms": GO_DELAY_MS,
            "step": step,
        }, end=False)
        answered = True
        try:
            out = await _guard(m, h.call("attempt", timeout=STEP_SEC, attempt=aid, initiator=False,
                                         remote_key=pub.hex(), remote_token=token.hex(), remote=kept, step=step,
                                         delay_ms=GO_DELAY_MS, purpose="call", psk=psk.hex()))
            if not out.get("ok"):
                # The step ran and heard nothing: it timed out. Else it broke.
                reason = "timeout" if out.get("ev") == "step" and out.get("reason") == "no_packets" else "failed"
                log.info("calls from away: the link didn't connect (%s; step %s; usable: %s)",
                         reason, step, kinds_text(kept))
                fail(reason)
                return
            opened = await _guard(m, h.call("call-open", timeout=10.0, attempt=aid, call=aid))
        except ds.HelperDown:
            reason = "helper_down"
            fail(reason)
            return
        if opened.get("ev") != "call-opened":
            reason = "helper_down" if opened.get("reason") == "codec_missing" else "failed"
            fail(reason)
            return
        m.future_proof = opened.get("pq") is True and hybrid
        _check(m)
        await _event(conn, req, {"type": "connected", "future_proof": m.future_proof})
        reason = await _run_leg(app, m, h, aid, started=started, rung=rung, member=member)
    except _Stopped as stop:
        # Hung up, gone, or switched off while connecting: the room was
        # never reached.
        reason = str(stop)
        fail(reason)
        if not answered:  # no RESP yet: the ERR ends the request
            await err("cancelled" if reason in ("ended", "link_lost") else reason)
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001 — a call that broke ends plainly
        log.warning("calls from away: the call's media failed (%s)", type(e).__name__)
        fail("failed")
        if not answered:
            await err("unavailable")
            answered = True
    finally:
        _LIVE.pop(aid, None)
        if m.link is not None:
            await m.link.close()
        if asked:
            try:
                await h.call("cancel", timeout=10.0, attempt=aid)
            except Exception:  # noqa: BLE001
                pass
        if report.get("_mapped"):
            try:
                await ds.release_mapping()
            except Exception:  # noqa: BLE001
                pass
        if answered:
            ended = {"type": "ended", "reason": reason}
            if reason == "timeout":
                ended["detail"] = REASONS["timeout"]
            await _event(conn, req, ended, end=True)
        if m.link is not None:
            c = m.link.counts
            h_ = m.codec
            log.info("calls from away: a call ended (%s; frames in %d, out %d, dropped %d, bad %d; the house "
                     "helper: fec %s, concealed %s, silent %s, bad %s, decode errors %s)",
                     reason, c["in"], c["out"], c["dropped"], c["bad"],
                     *(h_.get(k, "-") for k in CODEC_COUNTS))


async def _run_leg(app: Any, m: Media, h: Any, aid: str, *, started: Any, rung: Any,
                   member: tuple[int, str | None]) -> str:
    """Bridge the call's leg with the room until either side ends it.
    Returns why it ended."""
    AwayDropin, AwayCallAudio = _leg_classes()
    conn, req = m.conn, m.req
    opened = asyncio.Event()

    async def on_text(msg: dict[str, Any]) -> None:
        t = msg.get("type")
        if t == "dropin_ringing":
            await _event(conn, req, {"type": "room_ringing", "label": str(msg.get("peer_label") or "")[:64]})
        elif t == "dropin_start":
            opened.set()
            await _event(conn, req, {"type": "open", "label": str(msg.get("peer_label") or "")[:64]})
            leg = m.leg
            if leg is not None and isinstance(getattr(leg, "dropin_call_id", None), int):
                await _log_direct(leg.dropin_call_id, m.future_proof)
        elif t == "dropin_end":
            m.link.reason = m.link.reason or _end_reason(msg.get("reason"))
        elif t == "error":
            m.link.reason = m.link.reason or _end_reason(msg.get("code"))

    # The last look before the room can be reached: the switches, and the
    # phone's standing (it may have been revoked while the call connected).
    _check(m)
    why = await _standing(m.device_id)
    leg_id = calls.phone_leg_id(m.device_id)
    if why is None and started is not None and await _kids_room(started.room_id):
        # The room became a kids' room while the call connected (R8M-ROOMS-2):
        # only a listen-in reaches it.
        why = "kids_room"
    if why is None and started is not None:
        # The room's speaker may be another satellite by now.
        from domovoi.calls_away import _room_cannot

        why = _room_cannot(app.state, started.room_id)
    if why is None and leg_id in getattr(app.state, "active_dropins", {}):
        # This phone is already in a call under its id: a second leg would
        # take its place (R8M-ROOMS-3).
        why = "busy"
    if why is not None:
        m.cancelled = why
        raise _Stopped(why)
    m.link = HelperLink(app, h, aid, on_text)
    if rung is not None:
        leg = AwayCallAudio(m.link, phone_id=leg_id, call=rung)
    else:
        leg = AwayDropin(m.link, phone_id=leg_id, target_room=started.room_id, caller_label=member[1],
                         call_log_fields={"kind": "phone_room", "caller_device_id": m.device_id,
                                          "caller_person_id": member[0]})
        started.state = "live"
    m.leg = leg
    task = asyncio.ensure_future(leg.run())
    m.task = task
    loop = asyncio.get_running_loop()
    next_look, failures = loop.time() + STANDING_EVERY_SEC, 0
    try:
        while not task.done():
            off = _switches_off()
            if off is not None:
                m.link.gone(off)
            elif m.recheck or loop.time() >= next_look:
                # Nothing else reads a live away call's standing: a phone
                # revoked (a new household token, its keys dropped, no
                # longer a member) ends its call within the same bound as
                # a call at home (R8M-ROOMS-1).
                m.recheck, next_look = False, loop.time() + STANDING_EVERY_SEC
                try:
                    why = await _standing(m.device_id)
                    if why is None and started is not None and await _kids_room(started.room_id):
                        why = "kids_room"  # the room became a kids' room (R8M-ROOMS-2)
                    failures = 0
                except Exception as e:  # noqa: BLE001 — a database blip: judged below
                    failures += 1
                    log.warning("calls from away: the phone's standing couldn't be read (%d/%d): %s",
                                failures, STANDING_MAX_FAILURES, type(e).__name__)
                    why = "unchecked" if failures >= STANDING_MAX_FAILURES else None
                if why is not None:
                    log.info("calls from away: a live call ended (%s)", why)
                    m.link.gone(why)
            await asyncio.wait({task}, timeout=WATCH_SEC)
    finally:
        if not task.done():
            task.cancel()
    if not task.cancelled() and task.exception() is not None:
        log.warning("calls from away: the leg failed (%s)", type(task.exception()).__name__)
    return m.link.reason or "ended"


def _end_reason(value: Any) -> str:
    v = str(value or "ended")
    return v if v.replace("_", "").isalnum() and len(v) <= 32 else "ended"


async def _log_direct(call_log_id: int, future_proof: bool) -> None:
    try:
        from domovoi import calls_store
        from domovoi.db.session import session_scope

        async with session_scope() as s:
            await calls_store.log_direct(s, call_log_id, future_proof)
    except Exception as e:  # noqa: BLE001 — the log never breaks a call
        log.warning("calls from away: the call log couldn't be updated (%s)", type(e).__name__)
