"""Calls from away, the audio (1.6.0, phase C3; design note CALLS.md 4,
8.2): ``call.media`` with the helper's call mode.

Pinned: the house's half of the exchange (its key, token half, pq_half,
internet-facing candidates only, the STUN list, go_delay_ms and step); the
phone's addresses filtered again with the house's public and mapped ones,
then the helper told it's a call (its own second filter); the psk from the
call id and both pq_halfs; Future-proof only when the helper mixed the psk
in AND the away connection is DAC2; the call's leg bridged with the room
as a phone's drop-in (the room's PCM to the helper in 640-byte frames, the
phone's frames to the room, anything else dropped); a call that can't
connect never disturbing the room; the call ending when the helper says so,
the phone hangs up, or "Calls from away" is switched off; the call log's
``via = direct`` and ``future_proof``; ``"calls": 1`` in the signed status
document only while calls work. The helper itself is a stand-in here; its
own tests are fh_direct/test/call.test.js.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac

import pytest
from sqlalchemy import text

from domovoi import calls, calls_away, calls_away_media, server_identity
from domovoi.config import settings
from domovoi.db.session import session_scope
from domovoi.friend_houses import direct as dr
from domovoi.friend_houses import direct_service as ds
from domovoi.handlers.dropin import DropInHandler
from domovoi.tests.conftest import requires_db
from domovoi.tests.test_calls import _ctx, _room, _wait  # noqa: F401
from domovoi.tests.test_calls_away import _away_house, _c, _media, _req, sent  # noqa: F401

PHONE_PUB = base64.urlsafe_b64encode(b"\x33" * 32).decode().rstrip("=")
PHONE_TOKEN = base64.urlsafe_b64encode(b"\x44" * 32).decode().rstrip("=")
PHONE_PQ = base64.urlsafe_b64encode(b"\x55" * 32).decode().rstrip("=")


class FakeHelper:
    """The helper's side of the call orders, recorded."""

    running = True
    bound = True
    port = 6372

    def __init__(self, *, step_ok=True, pq=True, calls_ok=True):
        self.calls = calls_ok
        self.gate: asyncio.Event | None = None  # set: the step waits for it
        self.step_ok = step_ok
        self.pq = pq
        self.report: dict | None = None
        self.orders: list[tuple[str, dict]] = []
        self.posted: list[tuple[str, dict]] = []

    async def call(self, op, timeout=30.0, **f):
        self.orders.append((op, f))
        if op == "prepare":
            return {"ev": "prepared", "public_key": "11" * 32, "token": "22" * 32}
        if op == "probe-nat":
            if self.report is not None:
                return dict(self.report)
            return {"ev": "nat-report", "lan": ["192.168.1.5"], "ipv6": ["2a00:1450:4001::7"],
                    "external": "203.0.113.7", "external_port": 41000, "mapping_ok": True,
                    "mapped": {"address": "203.0.113.7", "port": 41000}, "nat": "keeps_port"}
        if op == "attempt":
            if self.gate is not None:
                await self.gate.wait()
            return {"ev": "step", "ok": self.step_ok, "step": f["step"], "pq": self.pq,
                    **({} if self.step_ok else {"reason": "no_packets"})}
        if op == "upnp-unmap":
            return {"ev": "unmapped", "ok": True}
        if op == "call-open":
            return {"ev": "call-opened", "call": f["call"], "pq": self.pq}
        return {"ev": "ok"}

    async def post(self, op, **f):
        self.posted.append((op, f))

    def ops(self):
        return [o for o, _ in self.orders]


@pytest.fixture
def helper(monkeypatch):
    h = FakeHelper()
    monkeypatch.setitem(ds._STATE, "helper", h)
    monkeypatch.setitem(ds._STATE, "map_users", 0)

    async def house():
        return dr.Settings(enabled=True)
    monkeypatch.setattr(ds, "load_settings", house)
    monkeypatch.setattr(calls_away_media, "WATCH_SEC", 0.05)
    monkeypatch.setattr(calls_away_media, "GO_DELAY_MS", 0)
    yield h
    calls_away_media._LIVE.clear()


def _media_doc(call_id, cands):
    return {**_media(cands, call_id), "pub": PHONE_PUB, "token_half": PHONE_TOKEN, "pq_half": PHONE_PQ}


def _events(sent, conn, req):
    return [s[3] for s in sent if s[0] == conn and s[1] == req and s[2] == "event"]


def _pcm(n: int) -> str:
    return base64.b64encode(bytes([n]) * 640).decode()


# ─── Pieces ──────────────────────────────────────────────────────────────


def test_the_psk_and_the_attempt_id_come_from_the_call():
    raw = bytes(range(32))
    pq_phone, pq_house = b"\x01" * 32, b"\x02" * 32
    prk = hmac.new(raw, pq_phone + pq_house, hashlib.sha256).digest()
    want = hmac.new(prk, b"domovoi-call-direct-pq-v1\x01", hashlib.sha256).digest()
    assert calls_away_media.call_psk(raw, pq_phone, pq_house) == want
    # The phone's half first: swapped halves are another key.
    assert calls_away_media.call_psk(raw, pq_house, pq_phone) != want
    assert calls_away_media.attempt_id(raw) == raw[:16]
    with pytest.raises(ValueError):
        calls_away_media.call_psk(raw, b"\x01" * 31, pq_house)


async def test_the_helper_link_cuts_whole_frames_and_checks_what_comes_back():
    posted = []

    class H:
        async def post(self, op, **f):
            posted.append(base64.b64decode(f["pcm"]))

        async def call(self, op, **f):
            posted.append(op)
            return {}

    link = calls_away_media.HelperLink(None, H(), "ab" * 16, None)
    # The room's PCM in any sizes: 640-byte frames out, the rest kept.
    await link.send_bytes(b"\x01" * 1000)
    await link.send_bytes(b"\x02" * 300)
    assert await _wait(lambda: len(posted) == 2)
    assert [len(p) for p in posted] == [640, 640] and len(link._out) == 20
    # The phone's frames: exactly 640 bytes, the rest dropped and counted.
    link.pcm(b"\x00" * 639)
    link.pcm(b"\x00" * 641)
    assert link.counts["bad"] == 2 and link._in.qsize() == 0
    for i in range(calls_away_media.QUEUE_FRAMES + 5):
        link.pcm(bytes([i]) * 640)
    assert link._in.qsize() == calls_away_media.QUEUE_FRAMES and link.counts["dropped"] == 5
    # The oldest went: the next one out is frame 5.
    assert (await link.receive())["bytes"][0] == 5
    # Closing tells the helper once; the leg's pump then sees a disconnect.
    await link.close()
    await link.close()
    assert posted.count("call-close") == 1
    with pytest.raises(ConnectionError):
        await link.send_bytes(b"\x00" * 640)


def test_a_helper_event_for_no_call_or_a_bad_frame_is_dropped():
    link = calls_away_media.HelperLink(None, None, "cd" * 16, None)
    calls_away_media._LIVE["cd" * 16] = calls_away_media.Media("x", "dad-phone", 1, 1, False, link=link)
    try:
        calls_away_media.on_helper_event({"ev": "call-pcm", "call": "ef" * 16, "pcm": _pcm(1)})
        calls_away_media.on_helper_event({"ev": "call-pcm", "call": "cd" * 16, "pcm": "!!not base64!!"})
        calls_away_media.on_helper_event({"ev": "call-pcm", "call": "cd" * 16, "pcm": "A" * 2000})
        calls_away_media.on_helper_event({"ev": "call-pcm", "call": "cd" * 16, "pcm": 5})
        assert link.counts["bad"] == 3 and link._in.qsize() == 0
        calls_away_media.on_helper_event({"ev": "call-pcm", "call": "cd" * 16, "pcm": _pcm(7)})
        assert link._in.qsize() == 1
        calls_away_media.on_helper_event({"ev": "call-closed", "call": "cd" * 16, "reason": "<script>"})
        assert link.closed and link.reason == "ended"
    finally:
        calls_away_media._LIVE.clear()


def test_calls_in_the_signed_status_document_only_when_said():
    base = dict(device_id="d", noise_pub="n", tor_auth_pub="t", onion="o", port=1, house_noise_pub="h",
                proto=1, issued_at=1)
    assert "calls" not in server_identity.away_doc(server_identity.AWAY_STATUS_KIND, **base)
    assert server_identity.away_doc(server_identity.AWAY_STATUS_KIND, calls=True, **base)["calls"] == 1


def test_no_helper_means_no_audio():
    assert calls_away.audio_ready() is False


def test_the_dashboard_has_the_switch():
    from domovoi.config_schema import EDITABLE_FIELDS

    spec = next(f for f in EDITABLE_FIELDS if f.name == "calls_away_enabled")
    assert spec.label == "Calls from away" and spec.group == "Drop-in" and spec.type == "bool"


# ─── A phone's call into a room ──────────────────────────────────────────


async def _start(app, sent, conn=7):
    start = {"op": "call.start", "room_id": "office", "client_id": "6f1c2b9e-0d4a-4f7e-9c3b-2a1d5e8f7a01"}
    await calls_away.handle(conn, 2, "dad-phone", _req(start), ring_only=False)
    assert sent[-1][2] == "resp", sent[-1]
    return sent[-1][3]["call_id"]


@requires_db
async def test_an_away_phone_calls_a_room_over_the_direct_link(db_session, monkeypatch, sent, helper, caplog):
    ids, app = await _away_house(db_session, monkeypatch)
    room = _room(app, "office")
    assert calls_away.audio_ready() is True
    call_id = await _start(app, sent)
    cands = [_c("8.8.8.8"), _c("203.0.113.7"), _c("192.168.1.9"), _c("2001:4860:4860::8888")]
    task = asyncio.ensure_future(calls_away.handle(7, 3, "dad-phone", _req(_media_doc(call_id, cands)),
                                                   ring_only=False, hybrid=True))
    assert await _wait(lambda: any(s[1] == 3 and s[2] == "resp" for s in sent))
    resp = next(s for s in sent if s[1] == 3 and s[2] == "resp")
    body = resp[3]
    assert resp[4] is False  # the request stays open for the call's events
    assert base64.urlsafe_b64decode(body["pub"] + "=") == b"\x11" * 32
    assert base64.urlsafe_b64decode(body["token_half"] + "=") == b"\x22" * 32
    assert len(base64.urlsafe_b64decode(body["pq_half"] + "=")) == 32
    # Never the house's LAN address to a phone that is away.
    assert {c["kind"] for c in body["candidates"]} <= {"ipv6", "upnp", "forward", "stun", "guess"}
    assert all(c["address"] != "192.168.1.5" for c in body["candidates"])
    assert body["outside_lookups"] is True and body["stun"] and body["step"] == "punch"
    assert body["go_delay_ms"] == 0
    # The helper: the phone's filtered addresses (its public one, the house's
    # own mapped address and a private one gone), marked a call, the psk.
    assert await _wait(lambda: "call-open" in helper.ops())
    attempt = dict(helper.orders)["attempt"]
    assert [c["address"] for c in attempt["remote"]] == ["8.8.8.8", "2001:4860:4860::8888"]
    assert attempt["purpose"] == "call" and attempt["initiator"] is False
    raw = calls_away_media.call_raw(call_id)
    pq_house = base64.urlsafe_b64decode(body["pq_half"] + "=")
    assert attempt["psk"] == calls_away_media.call_psk(raw, b"\x55" * 32, pq_house).hex()
    assert attempt["attempt"] == raw[:16].hex() and attempt["remote_key"] == "33" * 32
    # Connected, Future-proof (psk mixed in, DAC2), and in the room.
    assert await _wait(lambda: any(e.get("type") == "open" for e in _events(sent, 7, 3)))
    assert _events(sent, 7, 3)[0] == {"type": "connected", "future_proof": True}
    assert room.dropin_peer is not None and room.dropin_peer.room_id == calls.phone_leg_id("dad-phone")
    # The phone's frames reach the room; the room's go to the helper whole.
    hex_id = raw[:16].hex()
    calls_away_media.on_helper_event({"ev": "call-pcm", "call": hex_id, "pcm": _pcm(9)})
    assert await _wait(lambda: any(b == bytes([9]) * 640 for b in room.ws.sent_bytes))
    await room.dropin_peer.ws.send_bytes(b"\x07" * 1280)
    audio = [f for op, f in helper.posted if op == "call-audio"]
    assert audio and all(len(base64.b64decode(f["pcm"])) == 640 for f in audio)
    # The helper says the link went: the room's call ends, the phone hears why.
    import logging

    caplog.set_level(logging.INFO, logger="domovoi.calls_away_media")
    calls_away_media.on_helper_event({"ev": "call-closed", "call": hex_id, "reason": "link_lost", "fec": 7,
                                      "concealed": 2, "silent": 0, "bad": 1, "decode_errors": 0})
    await asyncio.wait_for(task, 5)
    # The house helper's own counts, at info level, with no address.
    line = next(r.getMessage() for r in caplog.records if "a call ended" in r.getMessage())
    assert "fec 7, concealed 2, silent 0, bad 1, decode errors 0" in line
    assert "8.8.8.8" not in caplog.text and "203.0.113" not in caplog.text
    assert _events(sent, 7, 3)[-1] == {"type": "ended", "reason": "link_lost"}
    assert sent[-1][4] is True
    assert room.dropin_peer is None
    assert "cancel" in helper.ops() and "upnp-unmap" in helper.ops()
    assert "call-close" not in helper.ops()  # the helper ended it: not told again
    async with session_scope() as s:
        row = (await s.execute(text("SELECT kind, via, future_proof, caller_device_id FROM dropin_calls"))).one()
    assert tuple(row) == ("phone_room", "direct", True, "dad-phone")
    assert calls_away._state(app).calls == {} and calls_away_media._LIVE == {}


@requires_db
async def test_switching_calls_from_away_off_ends_a_live_call(db_session, monkeypatch, sent, helper):
    ids, app = await _away_house(db_session, monkeypatch)
    room = _room(app, "office")
    call_id = await _start(app, sent)
    task = asyncio.ensure_future(calls_away.handle(7, 3, "dad-phone", _req(_media_doc(call_id, [_c("8.8.8.8")])),
                                                   ring_only=False, hybrid=False))
    assert await _wait(lambda: room.dropin_peer is not None)
    # Not DAC2: no label at all.
    assert _events(sent, 7, 3)[0] == {"type": "connected", "future_proof": False}
    monkeypatch.setattr(settings, "calls_away_enabled", False, raising=False)
    await asyncio.wait_for(task, 5)
    assert _events(sent, 7, 3)[-1] == {"type": "ended", "reason": "calls_away_off"}
    assert room.dropin_peer is None
    assert "call-close" in helper.ops()


@requires_db
async def test_rotating_the_household_token_ends_a_live_call_when_its_link_is_cut(
        db_session, monkeypatch, sent, helper):
    """R8M-ROOMS-1: the lost-phone step (a new household token) cuts the
    away link; the live call's direct link and the room's microphone went
    on. Now the closed connection makes the call re-read the phone's
    standing at once, and it ends."""
    ids, app = await _away_house(db_session, monkeypatch)
    room = _room(app, "office")
    call_id = await _start(app, sent)
    task = asyncio.ensure_future(calls_away.handle(7, 3, "dad-phone", _req(_media_doc(call_id, [_c("8.8.8.8")])),
                                                   ring_only=False, hybrid=False))
    assert await _wait(lambda: room.dropin_peer is not None)
    async with session_scope() as s:
        before = (await s.execute(text(
            "SELECT token, token_hash, rotated_at FROM household_device_tokens WHERE id = 1"))).first()
        await s.execute(text(
            "INSERT INTO household_device_tokens (id, token, token_hash, rotated_at) "
            "VALUES (1, 'new', 'new-hash', now() + interval '1 second') "
            "ON CONFLICT (id) DO UPDATE SET rotated_at = now() + interval '1 second'"))
    try:
        calls_away.connection_closed(7)           # the listener cut the revoked phone's link
        await asyncio.wait_for(task, 5)
        assert _events(sent, 7, 3)[-1] == {"type": "ended", "reason": "revoked"}
        assert room.dropin_peer is None
        assert calls_away_media._LIVE == {}
    finally:
        async with session_scope() as s:         # the token row is shared with later tests
            if before is None:
                await s.execute(text("DELETE FROM household_device_tokens WHERE id = 1"))
            else:
                await s.execute(text(
                    "UPDATE household_device_tokens SET token = :t, token_hash = :h, rotated_at = :r "
                    "WHERE id = 1"), {"t": before[0], "h": before[1], "r": before[2]})


@requires_db
async def test_a_live_call_rereads_the_phones_standing_on_its_own(db_session, monkeypatch, sent, helper):
    """Without the link's close (the listener's word lost), the interval
    look ends the call too: here the phone's away keys were dropped."""
    monkeypatch.setattr(calls_away_media, "STANDING_EVERY_SEC", 0.1)
    ids, app = await _away_house(db_session, monkeypatch)
    room = _room(app, "office")
    call_id = await _start(app, sent)
    task = asyncio.ensure_future(calls_away.handle(7, 3, "dad-phone", _req(_media_doc(call_id, [_c("8.8.8.8")])),
                                                   ring_only=False, hybrid=False))
    assert await _wait(lambda: room.dropin_peer is not None)
    await asyncio.sleep(0.3)
    assert not task.done()                       # still standing: the call goes on
    async with session_scope() as s:
        await s.execute(text("DELETE FROM away_phones WHERE device_id = 'dad-phone'"))
    await asyncio.wait_for(task, 5)
    assert _events(sent, 7, 3)[-1] == {"type": "ended", "reason": "revoked"}
    assert room.dropin_peer is None


@requires_db
async def test_a_standing_that_cant_be_read_three_times_ends_the_call(db_session, monkeypatch, sent, helper):
    monkeypatch.setattr(calls_away_media, "STANDING_EVERY_SEC", 0.05)
    ids, app = await _away_house(db_session, monkeypatch)
    room = _room(app, "office")
    call_id = await _start(app, sent)
    task = asyncio.ensure_future(calls_away.handle(7, 3, "dad-phone", _req(_media_doc(call_id, [_c("8.8.8.8")])),
                                                   ring_only=False, hybrid=False))
    assert await _wait(lambda: room.dropin_peer is not None)

    async def broken(device_id):
        raise OSError("database away")

    monkeypatch.setattr(calls_away_media, "_standing", broken)
    await asyncio.wait_for(task, 5)
    assert _events(sent, 7, 3)[-1] == {"type": "ended", "reason": "unchecked"}


@requires_db
async def test_a_room_made_a_kids_room_while_the_call_connects_is_never_reached(
        db_session, monkeypatch, sent, helper):
    """R8M-ROOMS-2: the room is read again at the last look before it can
    be reached, not only at call.start."""
    ids, app = await _away_house(db_session, monkeypatch)
    room = _room(app, "office")
    call_id = await _start(app, sent)

    async def now_kids(room_id):
        return room_id == "office"
    monkeypatch.setattr(calls_away_media, "_kids_room", now_kids)
    await asyncio.wait_for(calls_away.handle(7, 3, "dad-phone", _req(_media_doc(call_id, [_c("8.8.8.8")])),
                                             ring_only=False, hybrid=False), 5)
    assert _events(sent, 7, 3)[-1] == {"type": "ended", "reason": "kids_room"}
    assert room.dropin_peer is None


@requires_db
async def test_a_call_that_cant_connect_never_disturbs_the_room(db_session, monkeypatch, sent, helper):
    ids, app = await _away_house(db_session, monkeypatch)
    room = _room(app, "office")
    helper.step_ok = False
    call_id = await _start(app, sent)
    await asyncio.wait_for(calls_away.handle(7, 3, "dad-phone", _req(_media_doc(call_id, [_c("8.8.8.8")])),
                                             ring_only=False, hybrid=True), 5)
    assert _events(sent, 7, 3) == [{"type": "ended", "reason": "timeout",
                                    "detail": calls_away.REASONS["timeout"]}]
    assert "call-open" not in helper.ops() and "cancel" in helper.ops()
    assert room.ws.sent_text == [] and room.ws.sent_bytes == [] and room.said == []
    # The house's own addresses only: no_direct_path before any probe goes out.
    call_id = await _start(app, sent, conn=8)
    await calls_away.handle(8, 3, "dad-phone", _req(_media_doc(call_id, [_c("203.0.113.7")])),
                            ring_only=False)
    assert sent[-1][2] == "err" and sent[-1][3]["code"] == "no_direct_path"
    # A helper without its codec: helper_down, said plainly.
    helper.calls = False
    call_id = await _start(app, sent, conn=9)
    await calls_away.handle(9, 3, "dad-phone", _req(_media_doc(call_id, [_c("8.8.8.8")])), ring_only=False)
    assert sent[-1][3] == {"code": "helper_down", "detail": calls_away.REASONS["helper_down"]}


# ─── A room's call an away phone answered ────────────────────────────────


@requires_db
async def test_a_rooms_call_answered_away_is_bridged_and_hung_up_by_the_phone(db_session, monkeypatch, sent,
                                                                                helper):
    ids, app = await _away_house(db_session, monkeypatch)
    room = _room(app)
    await calls_away.handle(7, 1, "dad-phone", _req({"op": "call.listen"}), ring_only=False)
    assert sent[-1][3]["audio"] is True
    r = await DropInHandler()._call("dad", _ctx(app), None)
    call = calls.start_person_call(app, room, r.call_person)
    assert await _wait(lambda: any(s[2] == "event" and s[3].get("type") == "ring" for s in sent))
    await calls_away.handle(7, 2, "dad-phone", _req({"op": "call.answer", "call_id": call.call_id}),
                            ring_only=False)
    task = asyncio.ensure_future(calls_away.handle(7, 3, "dad-phone",
                                                   _req(_media_doc(call.call_id, [_c("8.8.8.8")])),
                                                   ring_only=False, hybrid=True))
    assert await _wait(lambda: room.dropin_peer is not None)
    assert await _wait(lambda: any(e.get("type") == "open" for e in _events(sent, 7, 3)))
    # The phone hangs up: the leg ends, the room's call with it.
    await calls_away.handle(7, 4, "dad-phone", _req({"op": "call.hangup", "call_id": call.call_id}),
                            ring_only=False)
    await asyncio.wait_for(task, 5)
    assert _events(sent, 7, 3)[-1] == {"type": "ended", "reason": "ended"}
    assert await _wait(lambda: room.dropin_peer is None)
    async with session_scope() as s:
        row = (await s.execute(text("SELECT kind, via, future_proof, answered_device_id FROM dropin_calls"))).one()
    assert tuple(row) == ("room_person", "direct", True, "dad-phone")


@requires_db
async def test_an_away_line_isnt_rung_while_calls_from_away_are_off(db_session, monkeypatch, sent, helper):
    ids, app = await _away_house(db_session, monkeypatch)
    await calls_away.handle(7, 1, "dad-phone", _req({"op": "call.listen"}), ring_only=False)
    reg = calls.registry(app)
    assert reg.reachable(["dad-phone"]) == ["dad-phone"]
    monkeypatch.setattr(settings, "calls_away_enabled", False, raising=False)
    assert reg.reachable(["dad-phone"]) == []


# ─── Review fixes ────────────────────────────────────────────────────────


async def test_a_slow_helper_never_holds_up_the_rooms_audio():
    class Stuck:
        async def post(self, op, **f):
            await asyncio.sleep(3600)

        async def call(self, op, **f):
            return {}

    link = calls_away_media.HelperLink(None, Stuck(), "ab" * 16, None)
    for _ in range(100):
        await asyncio.wait_for(link.send_bytes(b"\x01" * 640), 0.5)  # never waits on the helper
    assert link._frames.qsize() == calls_away_media.OUT_QUEUE_FRAMES
    # The rest went (one may be with the stuck writer).
    assert link.counts["dropped_out"] >= 100 - calls_away_media.OUT_QUEUE_FRAMES - 1
    await link.close()
    assert await _wait(lambda: link._writer.done())


def test_tunnel_addresses_that_can_hide_a_private_one_are_never_a_phones():
    for a in ("64:ff9b::7f00:1", "64:ff9b::c0a8:101", "64:ff9b:1::a00:1", "2002:c0a8:101::1",
              "2001:0:4136:e378:8000:63bf:3fff:fdd2"):
        kept, dropped = calls_away.usable_phone_candidates([_c(a)], set())
        assert kept == [] and dropped == 1, a
    assert calls_away.usable_phone_candidates([_c("2001:4860:4860::8888")], set())[1] == 0


@requires_db
async def test_hanging_up_while_connecting_never_reaches_the_room(db_session, monkeypatch, sent, helper):
    ids, app = await _away_house(db_session, monkeypatch)
    room = _room(app, "office")
    helper.gate = asyncio.Event()  # the step hangs
    call_id = await _start(app, sent)
    task = asyncio.ensure_future(calls_away.handle(7, 3, "dad-phone", _req(_media_doc(call_id, [_c("8.8.8.8")])),
                                                   ring_only=False, hybrid=True))
    assert await _wait(lambda: "attempt" in helper.ops())
    await calls_away.handle(7, 4, "dad-phone", _req({"op": "call.hangup", "call_id": call_id}), ring_only=False)
    await asyncio.wait_for(task, 3)
    assert _events(sent, 7, 3)[-1] == {"type": "ended", "reason": "ended"}
    assert "call-open" not in helper.ops() and "cancel" in helper.ops()
    assert room.ws.sent_text == [] and room.ws.sent_bytes == [] and room.dropin_peer is None
    # Before the RESP too: the request ends with ERR cancelled.
    helper.gate = None
    calls_away_media._LIVE.clear()
    slow = asyncio.Event()
    real = helper.call

    async def slow_prepare(op, timeout=30.0, **f):
        if op == "prepare":
            await slow.wait()
        return await real(op, timeout, **f)
    monkeypatch.setattr(helper, "call", slow_prepare)
    call_id = await _start(app, sent, conn=8)
    task = asyncio.ensure_future(calls_away.handle(8, 3, "dad-phone", _req(_media_doc(call_id, [_c("8.8.8.8")])),
                                                   ring_only=False))
    assert await _wait(lambda: calls_away_media.live_for(call_id) is not None)
    calls_away.connection_closed(8)
    await asyncio.wait_for(task, 3)
    assert sent[-1][:3] == (8, 3, "err") and sent[-1][3]["code"] == "cancelled"
    assert room.ws.sent_text == []


@requires_db
async def test_switching_off_while_connecting_never_reaches_the_room(db_session, monkeypatch, sent, helper):
    ids, app = await _away_house(db_session, monkeypatch)
    room = _room(app, "office")
    helper.gate = asyncio.Event()
    call_id = await _start(app, sent)
    task = asyncio.ensure_future(calls_away.handle(7, 3, "dad-phone", _req(_media_doc(call_id, [_c("8.8.8.8")])),
                                                   ring_only=False))
    assert await _wait(lambda: "attempt" in helper.ops())
    monkeypatch.setattr(settings, "calls_away_enabled", False, raising=False)
    await asyncio.wait_for(task, 3)
    assert _events(sent, 7, 3)[-1] == {"type": "ended", "reason": "calls_away_off"}
    assert "call-open" not in helper.ops() and room.ws.sent_text == []


@requires_db
async def test_hanging_up_while_an_ask_first_room_rings_stops_the_ringing(db_session, monkeypatch, sent, helper):
    ids, app = await _away_house(db_session, monkeypatch)
    await db_session.execute(text("UPDATE rooms SET calls_ask_first = true WHERE room_id = 'office'"))
    await db_session.commit()
    monkeypatch.setattr(settings, "dropin_ring_timeout_sec", 30.0, raising=False)
    room = _room(app, "office")
    call_id = await _start(app, sent)
    task = asyncio.ensure_future(calls_away.handle(7, 3, "dad-phone", _req(_media_doc(call_id, [_c("8.8.8.8")])),
                                                   ring_only=False, hybrid=True))
    assert await _wait(lambda: any(e.get("type") == "room_ringing" for e in _events(sent, 7, 3)))
    assert room.dropin_peer is None  # asked, not opened
    await calls_away.handle(7, 4, "dad-phone", _req({"op": "call.hangup", "call_id": call_id}), ring_only=False)
    await asyncio.wait_for(task, 3)  # not the 30 s ring
    assert room.dropin_peer is None
    assert calls.phone_leg_id("dad-phone") not in app.state.pending_dropins
    # Testing F-8: an unopened call from away is logged as the away path too.
    async with session_scope() as s:
        rows = (await s.execute(text("SELECT kind, status, end_reason, via FROM dropin_calls"))).all()
    # Its own reason, not "no answer" (Testing).
    assert [tuple(r) for r in rows] == [("phone_room", "cancelled", "caller_cancelled", "direct")]


@requires_db
async def test_switching_off_while_an_ask_first_room_rings_logs_calls_off(db_session, monkeypatch, sent, helper):
    ids, app = await _away_house(db_session, monkeypatch)
    await db_session.execute(text("UPDATE rooms SET calls_ask_first = true WHERE room_id = 'office'"))
    await db_session.commit()
    monkeypatch.setattr(settings, "dropin_ring_timeout_sec", 30.0, raising=False)
    room = _room(app, "office")
    call_id = await _start(app, sent)
    task = asyncio.ensure_future(calls_away.handle(7, 3, "dad-phone", _req(_media_doc(call_id, [_c("8.8.8.8")])),
                                                   ring_only=False))
    assert await _wait(lambda: any(e.get("type") == "room_ringing" for e in _events(sent, 7, 3)))
    monkeypatch.setattr(settings, "calls_away_enabled", False, raising=False)
    await asyncio.wait_for(task, 5)
    assert _events(sent, 7, 3)[-1] == {"type": "ended", "reason": "calls_away_off"}
    assert room.dropin_peer is None
    async with session_scope() as s:
        rows = (await s.execute(text("SELECT status, end_reason, via FROM dropin_calls"))).all()
    assert [tuple(r) for r in rows] == [("cancelled", "calls_off", "direct")]


def test_the_house_helpers_codec_counts_are_kept_never_anything_else():
    link = calls_away_media.HelperLink(None, None, "ef" * 16, None)
    m = calls_away_media.Media("c" * 43, "dad-phone", 1, 1, False, link=link)
    calls_away_media._LIVE["ef" * 16] = m
    try:
        calls_away_media.on_helper_event({"ev": "call-closed", "call": "ef" * 16, "reason": "ended", "fec": 129,
                                          "concealed": 16, "silent": True, "bad": -1, "decode_errors": 0,
                                          "address": "203.0.113.9"})
    finally:
        calls_away_media._LIVE.clear()
    assert m.codec == {"fec": 129, "concealed": 16, "decode_errors": 0}


@requires_db
async def test_rooms_dont_ring_away_phones_the_house_cant_carry(db_session, monkeypatch, sent, helper):
    ids, app = await _away_house(db_session, monkeypatch)
    await calls_away.handle(7, 1, "dad-phone", _req({"op": "call.listen"}), ring_only=False)
    reg = calls.registry(app)
    assert reg.reachable(["dad-phone"]) == ["dad-phone"]
    helper.calls = False  # the helper can't load its codec
    assert reg.reachable(["dad-phone"]) == []


@requires_db
async def test_call_result_only_from_the_calls_own_phone(db_session, monkeypatch, sent, helper):
    ids, app = await _away_house(db_session, monkeypatch)
    _room(app, "office")
    call_id = await _start(app, sent)
    from domovoi.tests.test_calls_away import _enrol_away

    await _enrol_away("mom-phone")
    await calls_away.handle(9, 1, "mom-phone", _req({"op": "call.result", "call_id": call_id, "connected": False,
                                                       "reason": "failed"}), ring_only=False)
    assert sent[-1][3]["code"] == "not_ringing"
    assert call_id in calls_away._state(app).calls  # untouched
    await calls_away.handle(7, 5, "dad-phone", _req({"op": "call.result", "call_id": call_id, "connected": False,
                                                     "reason": "failed"}), ring_only=False)
    assert sent[-1][2:] == ("resp", {}, True) and call_id not in calls_away._state(app).calls


@requires_db
async def test_the_house_cap_counts_rooms_calls_to_away_phones(db_session, monkeypatch, sent, helper):
    ids, app = await _away_house(db_session, monkeypatch)
    _room(app, "office")
    for i in range(calls_away.AWAY_CALLS_PER_HOUSE):
        calls_away_media._LIVE[f"{i:032x}"] = calls_away_media.Media(f"room-call-{i}", f"other-{i}", 1, 1, False)
    start = {"op": "call.start", "room_id": "office", "client_id": "6f1c2b9e-0d4a-4f7e-9c3b-2a1d5e8f7a01"}
    await calls_away.handle(7, 2, "dad-phone", _req(start), ring_only=False)
    assert sent[-1][3]["code"] == "busy"


@requires_db
async def test_two_media_for_one_call_dont_collide(db_session, monkeypatch, sent, helper):
    ids, app = await _away_house(db_session, monkeypatch)
    _room(app, "office")
    helper.gate = asyncio.Event()
    call_id = await _start(app, sent)
    doc = _req(_media_doc(call_id, [_c("8.8.8.8")]))
    first = asyncio.ensure_future(calls_away.handle(7, 3, "dad-phone", doc, ring_only=False))
    second = asyncio.ensure_future(calls_away.handle(7, 4, "dad-phone", doc, ring_only=False))
    # Whichever reaches the media first runs it; the other is refused busy.
    errs = lambda: [s for s in sent if s[1] in (3, 4) and s[2] == "err"]  # noqa: E731
    assert await _wait(lambda: len(errs()) == 1)
    assert errs()[0][3]["code"] == "busy"
    assert helper.ops().count("prepare") == 1
    # The one running has answered (its RESP is out) and waits at the gate:
    # cancelled before then, it would end with its own ERR, which is right
    # but not what this test is about (a race the busy ERR alone didn't close).
    assert await _wait(lambda: "attempt" in helper.ops())
    calls_away_media.cancel(call_id, "ended")
    await asyncio.wait_for(asyncio.gather(first, second), 3)
    assert len(errs()) == 1


@requires_db
async def test_an_away_answer_that_runs_out_of_time_says_from_where_they_are(db_session, monkeypatch, sent,
                                                                               helper):
    ids, app = await _away_house(db_session, monkeypatch)
    monkeypatch.setattr(calls_away, "AWAY_MEDIA_SEC", 0.2)
    monkeypatch.setattr(calls, "PROOF_WINDOW_SEC", 0.1)
    room = _room(app)
    helper.gate = asyncio.Event()  # the link never comes up in time
    await calls_away.handle(7, 1, "dad-phone", _req({"op": "call.listen"}), ring_only=False)
    r = await DropInHandler()._call("dad", _ctx(app), None)
    call = calls.start_person_call(app, room, r.call_person)
    assert await _wait(lambda: any(s[2] == "event" and s[3].get("type") == "ring" for s in sent))
    await calls_away.handle(7, 2, "dad-phone", _req({"op": "call.answer", "call_id": call.call_id}),
                            ring_only=False)
    task = asyncio.ensure_future(calls_away.handle(7, 3, "dad-phone",
                                                   _req(_media_doc(call.call_id, [_c("8.8.8.8")])),
                                                   ring_only=False))
    assert await _wait(lambda: "Dad answered, but the call couldn't connect from where they are." in room.said)
    assert "Dad answered." not in room.said  # never promised
    calls_away_media.cancel(call.call_id, "ended")
    await asyncio.wait_for(task, 3)
    assert calls_away._state(app).media_tries == {} or call.call_id not in calls.registry(app).calls
    async with session_scope() as s:
        rows = (await s.execute(text("SELECT kind, via FROM dropin_calls"))).all()
    assert [tuple(r) for r in rows] == [("room_person", "direct")]


@requires_db
async def test_the_ring_only_sweep_never_cuts_a_call_without_a_line(db_session, monkeypatch, sent, helper):
    ids, app = await _away_house(db_session, monkeypatch)
    await calls_away.handle(9, 1, "dad-phone", _req({"op": "call.listen", "ring_only": True}), ring_only=True)
    away = calls_away._state(app)
    now = away.ring_only_conns[9]
    calls.registry(app).remove_line(calls.registry(app).lines["dad-phone"])  # the line went; the call didn't
    calls_away_media._LIVE["ab" * 16] = calls_away_media.Media("c" * 43, "dad-phone", 9, 2, False)
    assert await calls_away.sweep(app, now + 25 * 3600) == []
    calls_away_media._LIVE.clear()
    assert await calls_away.sweep(app, now + 25 * 3600) == [9]


def test_the_helper_image_carries_libopus_notice():
    import json as _json

    from domovoi.friend_houses import direct_runtime as drt

    assert "THIRD_PARTY_NOTICES.txt" in drt.SOURCES
    notice = (drt.HELPER_ROOT / "THIRD_PARTY_NOTICES.txt").read_text(encoding="utf-8")
    assert "Copyright 2001-2011 Xiph.Org" in notice and "Redistributions in binary form" in notice
    lock = _json.loads((drt.HELPER_ROOT / "package-lock.json").read_text(encoding="utf-8"))
    # No codec package: libopus is our own build (fh_direct_opus.sh).
    for name in ("opusscript", "@evan/opus", "@discordjs/opus"):
        assert f"node_modules/{name}" not in lock["packages"]
    scripts = drt.HELPER_ROOT.parents[1] / "scripts" / "dev"
    build = (scripts / "fh_direct_opus.sh").read_text(encoding="utf-8")
    assert "OPUS_VERSION=1.5.2" in build and "libopus 1.5.2" in notice
    sha = "65c1d2f78b9f2fb20082c38cbe47c951ad5839345876e46941612ee87f9a7ce1"
    assert f"OPUS_SHA256={sha}" in build and sha in notice
    assert "sha256sum -c" in build and "-sSTANDALONE_WASM" in build and "EMSDK_COMMIT=" in build
    vendor = (scripts / "fh_direct_vendor.sh").read_text(encoding="utf-8")
    assert 'fh_direct_opus.sh" "$HELPER/node_modules/.libopus/opus.wasm"' in vendor
    assert "node_modules/.libopus/opus.wasm" in vendor and "a codec package is in the tar" in vendor


@requires_db
async def test_the_room_hears_answered_only_once_the_away_link_is_up(db_session, monkeypatch, sent, helper):
    """Testing UX: "Dad answered." came ~20 s before Dad's voice. The room
    keeps hearing the ringback while the away phone's link comes up, then
    "Dad answered.", then the call."""
    ids, app = await _away_house(db_session, monkeypatch)
    monkeypatch.setattr(calls, "RINGBACK_EVERY_SEC", 0.05)
    room = _room(app)
    helper.gate = asyncio.Event()
    await calls_away.handle(7, 1, "dad-phone", _req({"op": "call.listen"}), ring_only=False)
    r = await DropInHandler()._call("dad", _ctx(app), None)
    call = calls.start_person_call(app, room, r.call_person)
    assert await _wait(lambda: any(s[2] == "event" and s[3].get("type") == "ring" for s in sent))
    await calls_away.handle(7, 2, "dad-phone", _req({"op": "call.answer", "call_id": call.call_id}),
                            ring_only=False)
    task = asyncio.ensure_future(calls_away.handle(7, 3, "dad-phone",
                                                   _req(_media_doc(call.call_id, [_c("8.8.8.8")])),
                                                   ring_only=False))
    assert await _wait(lambda: "attempt" in helper.ops())
    rings = room.said.count("<ringback>")
    assert await _wait(lambda: room.said.count("<ringback>") > rings)  # still the ringback
    assert "Dad answered." not in room.said
    helper.gate.set()  # the link comes up
    assert await _wait(lambda: room.dropin_peer is not None)
    assert "Dad answered." in room.said
    i = room.said.index("Dad answered.")
    assert "<ringback>" not in room.said[i + 1:]
    await calls_away.handle(7, 4, "dad-phone", _req({"op": "call.hangup", "call_id": call.call_id}),
                            ring_only=False)
    await asyncio.wait_for(task, 5)


@requires_db
async def test_a_calls_nat_probe_is_the_quick_one(db_session, monkeypatch, sent, helper):
    ids, app = await _away_house(db_session, monkeypatch)
    _room(app, "office")
    before = ds._STATE.get("last_probe")
    call_id = await _start(app, sent)
    task = asyncio.ensure_future(calls_away.handle(7, 3, "dad-phone", _req(_media_doc(call_id, [_c("8.8.8.8")])),
                                                   ring_only=False))
    assert await _wait(lambda: any(e.get("type") == "open" for e in _events(sent, 7, 3)))
    await calls_away.handle(7, 4, "dad-phone", _req({"op": "call.hangup", "call_id": call_id}), ring_only=False)
    await asyncio.wait_for(task, 5)
    probe = dict(helper.orders)["probe-nat"]
    assert probe["quick"] is True and probe["map"] is True
    assert ds._STATE.get("last_probe") == before  # a quick probe's label isn't kept
    resp = next(s for s in sent if s[1] == 3 and s[2] == "resp")
    assert resp[3]["go_delay_ms"] == calls_away_media.GO_DELAY_MS <= 500


# ─── A phone with no address the house can send to: the house only answers ─

PORT_REPORT = {"ev": "nat-report", "lan": ["192.168.1.5"], "ipv6": [], "external": "9.9.9.9",
               "external_port": 41000, "mapping_ok": True, "mapped": {"address": "9.9.9.9", "port": 41000},
               "nat": "keeps_port"}
NO_MAPPING = {**PORT_REPORT, "mapping_ok": False, "external_port": None}
V6_ONLY = [_c("2001:4860:4860::8888")]


def _house_settings(monkeypatch, **kw):
    async def house():
        return dr.Settings(enabled=True, **kw)
    monkeypatch.setattr(ds, "load_settings", house)


async def _media_call(app, sent, cands, conn=7, hybrid=True):
    _room(app, "office")
    call_id = await _start(app, sent, conn=conn)
    await asyncio.wait_for(calls_away.handle(conn, 3, "dad-phone", _req(_media_doc(call_id, cands)),
                                             ring_only=False, hybrid=hybrid), 5)
    return call_id


@requires_db
@pytest.mark.parametrize("cands", [V6_ONLY, [], [_c("192.0.0.4"), _c("100.64.1.2")]])
async def test_no_usable_phone_address_and_a_mapped_port_connects(db_session, monkeypatch, sent, helper, cands):
    ids, app = await _away_house(db_session, monkeypatch)
    _room(app, "office")
    helper.report = PORT_REPORT
    call_id = await _start(app, sent)
    task = asyncio.ensure_future(calls_away.handle(7, 3, "dad-phone", _req(_media_doc(call_id, cands)),
                                                   ring_only=False, hybrid=True))
    assert await _wait(lambda: any(e.get("type") == "open" for e in _events(sent, 7, 3)))
    attempt = dict(helper.orders)["attempt"]
    # Passive: a dial the house answers, whatever its punch setting says (on).
    assert attempt["step"] == "dial" and attempt["initiator"] is False and attempt["purpose"] == "call"
    body = next(s for s in sent if s[1] == 3 and s[2] == "resp")[3]
    assert body["step"] == "dial" and any(c["kind"] == "upnp" for c in body["candidates"])
    calls_away_media.cancel(call_id, "ended")
    await asyncio.wait_for(task, 5)
    assert "upnp-unmap" in helper.ops()


@requires_db
async def test_no_usable_phone_address_and_a_forward_connects(db_session, monkeypatch, sent, helper):
    ids, app = await _away_house(db_session, monkeypatch)
    _room(app, "office")
    helper.report = NO_MAPPING
    _house_settings(monkeypatch, upnp=False, forward=True)
    call_id = await _start(app, sent)
    task = asyncio.ensure_future(calls_away.handle(7, 3, "dad-phone", _req(_media_doc(call_id, [])),
                                                   ring_only=False, hybrid=True))
    assert await _wait(lambda: any(e.get("type") == "open" for e in _events(sent, 7, 3)))
    assert dict(helper.orders)["attempt"]["step"] == "dial"
    calls_away_media.cancel(call_id, "ended")
    await asyncio.wait_for(task, 5)


@requires_db
@pytest.mark.parametrize("settings_kw", [dict(upnp=False, forward=False),
                                         dict(upnp=False, forward=True, no_outside_lookups=True)])
async def test_no_phone_address_and_no_possible_port_is_refused_before_the_helper_is_asked(
        db_session, monkeypatch, sent, helper, settings_kw, caplog):
    import logging

    ids, app = await _away_house(db_session, monkeypatch)
    _house_settings(monkeypatch, **settings_kw)
    caplog.set_level(logging.INFO)
    await _media_call(app, sent, [_c("192.0.0.4"), _c("100.64.1.2")])
    assert sent[-1][2] == "err" and sent[-1][3] == {"code": "no_direct_path",
                                                    "detail": calls_away.NO_PHONE_ADDRESS}
    assert helper.ops() == []
    assert "phone_no_address" in caplog.text and "stun 2" in caplog.text
    assert "192.0.0" not in caplog.text and "100.64" not in caplog.text


@requires_db
@pytest.mark.parametrize("report", [
    NO_MAPPING,                                          # STUN alone doesn't count
    {**PORT_REPORT, "external": "100.64.0.9", "mapped": None},   # a mapping behind carrier NAT
])
async def test_no_phone_address_and_no_confirmed_port_is_refused_without_an_attempt(
        db_session, monkeypatch, sent, helper, report):
    ids, app = await _away_house(db_session, monkeypatch)
    helper.report = report
    await _media_call(app, sent, [])
    assert sent[-1][3] == {"code": "no_direct_path", "detail": calls_away.NO_PHONE_ADDRESS}
    assert "attempt" not in helper.ops()
    assert "upnp-unmap" in helper.ops()                   # the probe's mapping is removed


@requires_db
async def test_an_ipv6_phone_and_a_house_with_no_port_says_it_is_the_houses(db_session, monkeypatch, sent,
                                                                            helper, caplog):
    import logging

    ids, app = await _away_house(db_session, monkeypatch)
    helper.report = NO_MAPPING
    caplog.set_level(logging.INFO)
    await _media_call(app, sent, V6_ONLY)
    assert sent[-1][3] == {"code": "no_direct_path", "detail": calls_away.NO_HOUSE_PORT}
    assert "attempt" not in helper.ops()
    assert "house_no_port" in caplog.text and "2001:4860" not in caplog.text


@requires_db
async def test_an_attempt_that_runs_and_times_out_says_so(db_session, monkeypatch, sent, helper):
    ids, app = await _away_house(db_session, monkeypatch)
    helper.report = PORT_REPORT
    helper.step_ok = False
    await _media_call(app, sent, [])
    assert _events(sent, 7, 3) == [{"type": "ended", "reason": "timeout",
                                    "detail": calls_away.REASONS["timeout"]}]
    assert len({calls_away.NO_PHONE_ADDRESS, calls_away.NO_HOUSE_PORT, calls_away.REASONS["timeout"]}) == 3


@requires_db
async def test_a_passive_call_keeps_the_media_try_limit(db_session, monkeypatch, sent, helper):
    ids, app = await _away_house(db_session, monkeypatch)
    helper.report = PORT_REPORT
    _room(app, "office")
    call_id = await _start(app, sent)
    calls_away._state(app).media_tries[call_id] = calls_away.MEDIA_TRIES
    await calls_away.handle(7, 3, "dad-phone", _req(_media_doc(call_id, [])), ring_only=False)
    assert sent[-1][3]["code"] == "rate" and helper.ops() == []


@pytest.mark.parametrize("cands,dialable", [
    ([{"kind": "upnp", "address": "9.9.9.9"}], True),
    ([{"kind": "forward", "address": "9.9.9.9"}], True),
    ([{"kind": "stun", "address": "9.9.9.9"}, {"kind": "guess", "address": "9.9.9.9"},
      {"kind": "ipv6", "address": "2a00:1450:4001::7"}], False),
    ([{"kind": "upnp", "address": "192.168.1.1"}, {"kind": "forward", "address": "100.64.0.1"}], False),
    ([], False),
])
def test_what_counts_as_a_port_the_phone_can_dial(cands, dialable):
    assert calls_away_media.has_dial_port(cands) is dialable
