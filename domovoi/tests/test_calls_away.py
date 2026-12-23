"""Calls from away (1.6.0, phases C2/C2b; design note CALLS.md 12, C2's
tests): the ``call.*`` requests on the away link.

Pinned: the closed schema of every call request; the phone's address
filter (Security's C3); the ring-only link refusing ``call.start`` and
every chat request, in the listener and again in the core (C4.1); the
ring-only link's maximum age, with a live call never cut (C4.2); nothing
recording when a phone could be rung (C4.3); ringing an away phone, its
answer, and the plain "can't connect" with each reason; a call started from
away never disturbing the room when it can't connect (CALLS.md 7).

The audio is test_calls_away_media.py. Here no helper runs, so every call
from away ends ``helper_down`` ("This house can't carry calls from away
right now."), and ``call.listen``'s answer says ``"audio": false``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json

import pytest
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from sqlalchemy import text

from domovoi import calls, calls_away
from domovoi.away import bridge, wire
from domovoi.away import listener as al
from domovoi.away.loopback import AwayLoopback
from domovoi.config import settings
from domovoi.db.session import session_scope
from domovoi.handlers.dropin import DropInHandler
from domovoi.tests.conftest import requires_db
from domovoi.tests.test_calls import _app, _ctx, _fresh, _house, _log_rows, _room, _wait  # noqa: F401

CALL_ID = "A" * 43
K32 = "B" * 43


def _media(cands, call_id=CALL_ID):
    return {"op": "call.media", "call_id": call_id, "pub": K32, "token_half": K32, "pq_half": K32,
            "candidates": cands}


def _c(address, family=None, port=40000, kind="stun"):
    return {"family": family or (6 if ":" in address else 4), "kind": kind, "address": address, "port": port}


# ─── The closed schema ───────────────────────────────────────────────────


def test_every_call_request_has_a_closed_schema():
    ok = [
        {"op": "call.listen"}, {"op": "call.listen", "ring_only": True},
        {"op": "call.start", "room_id": "kitchen", "client_id": "6f1c2b9e-0d4a-4f7e-9c3b-2a1d5e8f7a01"},
        {"op": "call.answer", "call_id": CALL_ID},
        {"op": "call.decline", "call_id": CALL_ID, "reason": "busy"}, {"op": "call.decline", "call_id": CALL_ID},
        _media([_c("8.8.8.8")] * 16),
        {"op": "call.result", "call_id": CALL_ID, "connected": True, "step": "punch"},
        {"op": "call.result", "call_id": CALL_ID, "connected": False, "reason": "no_direct_path"},
        {"op": "call.hangup", "call_id": CALL_ID},
    ]
    for doc in ok:
        r = wire.parse_request(doc)
        assert wire.parse_request(wire.load_object(wire.dump(r.to_json()))).to_json() == r.to_json(), doc
    bad = [
        {"op": "call.listen", "ring_only": "yes"},
        {"op": "call.listen", "extra": 1},
        {"op": "call.start", "room_id": "Kitchen!", "client_id": "6f1c2b9e-0d4a-4f7e-9c3b-2a1d5e8f7a01"},
        {"op": "call.start", "room_id": "kitchen"},
        {"op": "call.answer", "call_id": "short"},
        {"op": "call.decline", "call_id": CALL_ID, "reason": "nope"},
        _media([_c("8.8.8.8")] * 17),
        _media([{"family": 4, "kind": "stun", "address": "8.8.8.8"}]),
        _media([_c("8.8.8.8", kind="relay")]),
        _media([_c("8.8.8.8", port=0)]),
        _media([_c("not an ip")]),
        {**_media([]), "pub": "x"},
        {"op": "call.result", "call_id": CALL_ID, "connected": True},
        {"op": "call.result", "call_id": CALL_ID, "connected": False, "step": "dial"},
        {"op": "call.hangup", "call_id": CALL_ID, "why": "x"},
    ]
    for doc in bad:
        with pytest.raises(wire.BadRequest):
            wire.parse_request(doc)
    assert set(wire.RING_ONLY_OPS) == set(wire.CALL_OPS) - {"call.start"}


# ─── The phone's addresses (Security's C3) ───────────────────────────────


def test_the_phones_addresses_are_filtered_before_any_probe():
    own = {"203.0.113.77", "2001:db8:1::5", "198.51.100.9"}
    offered = [
        _c("8.8.8.8"), _c("2001:4860:4860::8888"),                         # kept
        _c("127.0.0.1"), _c("::1"),                                         # loopback
        _c("169.254.1.1"), _c("fe80::1"),                                   # link-local
        _c("224.0.0.1"), _c("ff02::1"),                                     # multicast
        _c("0.0.0.0"), _c("255.255.255.255"), _c("240.0.0.1"),              # unspecified, broadcast, reserved
        _c("10.0.0.5"), _c("172.16.3.4"), _c("192.168.1.20"),               # private
        _c("100.64.12.1"),                                                  # carrier-grade NAT (shared)
        _c("fd00::5"), _c("fc00::1"),                                       # unique-local
        _c("::ffff:8.8.4.4"),                                               # IPv4-mapped
        _c("203.0.113.77"), _c("198.51.100.9"), _c("2001:db8:1::5"),        # the house's own (and doc ranges)
        _c("8.8.8.8", family=6),                                            # family says 6, address is v4
        _c("8.8.8.8"),                                                      # a repeat
    ]
    kept, dropped = calls_away.usable_phone_candidates(offered, own)
    assert [c["address"] for c in kept] == ["8.8.8.8", "2001:4860:4860::8888"]
    assert dropped == len(offered) - 2
    assert calls_away.usable_phone_candidates([], own) == ([], 0)


def test_cant_connect_says_why_in_plain_words():
    for code in ("calls_off", "calls_away_off", "room_offline", "room_no_aec", "room_busy", "kids_room",
                 "not_allowed", "no_direct_path", "helper_down", "internet_off", "already_answered",
                 "link_lost", "rate", "busy", "timeout"):
        words = calls_away.REASONS[code]
        assert words.endswith(".") and "_" not in words, code
    assert calls_away.REASONS["no_direct_path"] == ("This network doesn't give the phone an address the "
                                                    "house can reach.")
    assert calls_away.REASONS["helper_down"] == "This house can't carry calls from away right now."
    assert calls_away.audio_ready() is False


# ─── The listener: the ring-only link (Security's C4) ────────────────────


@pytest.fixture
async def listener(tmp_path):
    async with AwayLoopback(tmp_path / "listener", core=False) as loop:
        loop.key = X25519PrivateKey.generate()
        from domovoi.friend_houses.noise import public_bytes

        loop.set_phones({public_bytes(loop.key): "android-mom"})
        yield loop


async def _events(house, n=1, kind="away"):
    async def wait():
        while len([e for e in house.events if e["event"] == kind]) < n:
            await asyncio.sleep(0.01)
    await asyncio.wait_for(wait(), 5)
    return [e for e in house.events if e["event"] == kind]


async def test_a_ring_only_link_only_rings(listener):
    phone = listener.phone(listener.key)
    await phone.connect(listener.port)
    await phone.request(1, {"op": "call.listen", "ring_only": True})
    (ev,) = await _events(listener)
    assert ev["ring_only"] == "1" and json.loads(ev["request"]) == {"op": "call.listen", "ring_only": True}
    # call.start and every chat request: not_allowed, the connection stays.
    for req, doc in ((2, {"op": "call.start", "room_id": "kitchen",
                          "client_id": "6f1c2b9e-0d4a-4f7e-9c3b-2a1d5e8f7a01"}),
                     (3, {"op": "chat.list"}),
                     (4, {"op": "chat.send", "client_id": "6f1c2b9e-0d4a-4f7e-9c3b-2a1d5e8f7a02", "text": "hi"}),
                     (5, {"op": "away.leave"})):
        await phone.request(req, doc)
        (kind, body), = await phone.answer(req)
        assert kind == wire.ERR and body["code"] == "not_allowed", doc
    # What a ringing phone needs still passes, marked ring-only for the core.
    await phone.request(6, {"op": "call.decline", "call_id": CALL_ID})
    evs = await _events(listener, 2)
    assert json.loads(evs[1]["request"])["op"] == "call.decline" and evs[1]["ring_only"] == "1"
    phone.close()


async def test_a_ring_only_listen_must_come_first(listener):
    phone = listener.phone(listener.key)
    await phone.connect(listener.port)
    await phone.request(1, {"op": "chat.list"})
    await _events(listener)
    await phone.request(2, {"op": "call.listen", "ring_only": True})
    (kind, body), = await phone.answer(2)
    assert kind == wire.ERR and body["code"] == "not_allowed"
    # A plain listen on an ordinary (open-app) connection is fine, and chat stays.
    await phone.request(3, {"op": "call.listen"})
    evs = await _events(listener, 2)
    assert evs[1]["ring_only"] == "0"
    phone.close()


async def test_the_listener_closes_a_ring_only_link_at_its_hard_age(listener, monkeypatch):
    phone = listener.phone(listener.key)
    await phone.connect(listener.port)
    await phone.request(1, {"op": "call.listen", "ring_only": True})
    await _events(listener)
    monkeypatch.setattr(al, "RING_ONLY_HARD_MAX_SEC", 0.0)
    listener.state.watch_once()
    msg = await phone.recv()
    assert msg.kind == wire.HOUSE_BYE and json.loads(msg.body) == {"code": "max_age"}
    phone.close()


async def test_the_hard_age_waits_for_a_call_on_the_ring_only_link(listener, monkeypatch):
    phone = listener.phone(listener.key)
    await phone.connect(listener.port)
    await phone.request(1, {"op": "call.listen", "ring_only": True})
    await phone.request(2, _media([_c("8.8.8.8")]))
    await _events(listener, 2)
    monkeypatch.setattr(al, "RING_ONLY_HARD_MAX_SEC", 0.0)
    listener.state.watch_once()
    (conn,) = listener.state.conns.values()
    assert not conn.closed  # a call's media request is open: it waits
    monkeypatch.setattr(al, "RING_ONLY_CALL_GRACE_SEC", 0.0)
    listener.state.watch_once()
    msg = await phone.recv()
    assert msg.kind == wire.HOUSE_BYE and json.loads(msg.body) == {"code": "max_age"}
    phone.close()


async def test_a_link_carrying_a_call_is_never_closed_as_idle(listener, monkeypatch):
    """Testing N-1: an away link closed at 120 s mid-call: the phone had
    nothing to send while the audio went direct. Idle never cuts a link
    whose call.media is open; once it ends, idle applies again."""
    monkeypatch.setattr(al, "IDLE_SEC", 0.3)
    phone = listener.phone(listener.key)
    await phone.connect(listener.port)
    await phone.request(1, _media([_c("8.8.8.8")]))
    await _events(listener)
    await asyncio.sleep(1.0)  # three idle periods
    (conn,) = listener.state.conns.values()
    assert not conn.closed
    # The call ends (core's last EVENT ends the request): idle again.
    listener.state.from_core(json.dumps({"c": conn.id, "r": 1, "k": "event", "b": {"type": "ended"},
                                         "end": True}).encode())
    msg = await phone.recv()  # the ended event
    msg = await phone.recv(5)
    assert msg.kind == wire.HOUSE_BYE and json.loads(msg.body) == {"code": "idle"}
    phone.close()


# ─── The core ────────────────────────────────────────────────────────────


@pytest.fixture
def sent(monkeypatch):
    """What the core sends the listener (bridge._send), recorded."""
    lines: list[tuple] = []

    async def capture(conn, req, kind, body, *, end):
        lines.append((conn, req, kind, body, end))
        return True
    monkeypatch.setattr(bridge, "_send", capture)
    return lines


async def _enrol_away(device: str) -> None:
    async with session_scope() as s:
        h = (await s.execute(text("SELECT device_key_hash FROM devices WHERE device_id = :d"),
                             {"d": device})).scalar_one()
        await s.execute(
            text("INSERT INTO away_phones (device_id, device_key_hash, tor_auth_pub, noise_pub) "
                 "VALUES (:d, :h, :t, :n)"),
            {"d": device, "h": h, "t": "A" * 52, "n": hashlib.sha256(device.encode()).digest()})


def _req(doc):
    return wire.parse_request(doc)


async def _away_house(db_session, monkeypatch):
    ids = await _house(db_session)
    await _enrol_away("dad-phone")
    app = _app()
    monkeypatch.setattr(calls_away, "APP", app)
    monkeypatch.setattr(settings, "calls_away_enabled", True, raising=False)
    return ids, app


@requires_db
async def test_an_away_phone_is_rung_answers_and_hears_why_it_cant_connect(db_session, monkeypatch, sent):
    ids, app = await _away_house(db_session, monkeypatch)
    room = _room(app)
    reg = calls.registry(app)
    # Dad's phone is away with the app open: its call.listen is the line.
    await calls_away.handle(7, 1, "dad-phone", _req({"op": "call.listen"}), ring_only=False)
    conn, req_id, kind, body, end = sent[-1]
    assert (conn, req_id, kind, end) == (7, 1, "resp", False)
    assert {k: body[k] for k in ("calls", "audio", "ring_timeout_sec")} == {
        "calls": 1, "audio": False, "ring_timeout_sec": 5}
    # The STUN list comes with the listen, so the phone can look up its
    # own address before call.media (the built-in list by default).
    assert body["outside_lookups"] is True and body["stun"]
    assert all(set(s) == {"host", "port"} for s in body["stun"])
    assert isinstance(reg.lines["dad-phone"], calls_away.AwayLine)
    # A house that can't carry the audio never rings an away phone; this
    # one says it can (the helper's own tests are test_calls_away_media).
    assert reg.reachable(["dad-phone"]) == []
    monkeypatch.setattr(calls_away, "audio_ready", lambda: True)
    # "Call Dad" from the kitchen rings it over the away link.
    r = await DropInHandler()._call("dad", _ctx(app), None)
    assert r.dropin_action == "call_person" and r.call_person["devices"] == ["dad-phone"]
    call = calls.start_person_call(app, room, r.call_person)
    assert await _wait(lambda: any(s[2] == "event" and s[3].get("type") == "ring" for s in sent))
    ring = next(s[3] for s in sent if s[2] == "event" and s[3].get("type") == "ring")
    assert ring["call_id"] == call.call_id and ring["from"]["label"] == "Kitchen"
    await calls_away.handle(7, 2, "dad-phone", _req({"op": "call.answer", "call_id": call.call_id}),
                            ring_only=False)
    assert sent[-1][1:] == (2, "resp", {}, True)
    # Its media. No fast-transfer helper runs here: that is what it says, not
    # a word about the phone's network.
    await calls_away.handle(7, 3, "dad-phone", _req(_media([_c("192.168.1.9"), _c("100.64.0.9")],
                                                            call.call_id)), ring_only=False)
    assert sent[-1][2] == "err" and sent[-1][3] == {"code": "helper_down",
                                                    "detail": calls_away.REASONS["helper_down"]}
    assert await _wait(lambda: "Dad answered, but the call couldn't connect from where they are." in room.said)
    assert room.dropin_peer is None
    rows = await _log_rows()
    assert [(x["status"], x["end_reason"]) for x in rows] == [("missed", "not_connected")]


@requires_db
async def test_a_call_started_from_away_never_disturbs_the_room_when_it_cant_connect(db_session, monkeypatch, sent):
    ids, app = await _away_house(db_session, monkeypatch)
    room = _room(app, "office")
    _room(app, "nursery")
    start = {"op": "call.start", "room_id": "office", "client_id": "6f1c2b9e-0d4a-4f7e-9c3b-2a1d5e8f7a01"}
    # The refusals, each with its code and words.
    for room_id, code in (("nursery", "kids_room"), ("den", "room_offline")):
        await calls_away.handle(7, 1, "dad-phone", _req({**start, "room_id": room_id}), ring_only=False)
        assert sent[-1][2] == "err" and sent[-1][3]["code"] == code
        assert sent[-1][3]["detail"] == calls_away.REASONS[code]
    await calls_away.handle(7, 1, "guest-phone", _req(start), ring_only=False)
    assert sent[-1][3]["code"] == "not_a_member"
    monkeypatch.setattr(settings, "calls_away_enabled", False, raising=False)
    await calls_away.handle(7, 1, "dad-phone", _req(start), ring_only=False)
    assert sent[-1][3]["code"] == "calls_away_off"
    monkeypatch.setattr(settings, "calls_away_enabled", True, raising=False)
    # A good start: connecting, and nothing reaches the room.
    await calls_away.handle(7, 2, "dad-phone", _req(start), ring_only=False)
    resp = sent[-1]
    assert resp[2] == "resp" and resp[3]["state"] == "connecting" and calls.valid_call_id(resp[3]["call_id"])
    # One live away call per phone.
    await calls_away.handle(7, 3, "dad-phone", _req(start), ring_only=False)
    assert sent[-1][3]["code"] == "busy"
    # Good addresses, but the helper isn't running here: helper_down, said plainly.
    await calls_away.handle(7, 4, "dad-phone", _req(_media([_c("8.8.8.8")], resp[3]["call_id"])),
                            ring_only=False)
    assert sent[-1][3] == {"code": "helper_down", "detail": "This house can't carry calls from away right now."}
    assert room.ws.sent_text == [] and room.ws.sent_bytes == [] and room.said == []
    # The ring-only link can't start a call, in the core too.
    await calls_away.handle(8, 1, "dad-phone", _req(start), ring_only=True)
    assert sent[-1][3]["code"] == "not_allowed"


@requires_db
async def test_the_core_refuses_chat_on_a_ring_only_link(db_session, monkeypatch, sent):
    spawned = []
    from domovoi.friend_houses import service as svc

    monkeypatch.setattr(svc, "spawn", lambda coro, name: spawned.append(name) or coro.close())
    monkeypatch.setattr(svc, "away_reached", lambda *a: None)
    lines = []
    monkeypatch.setattr(bridge, "_spawn_line", lambda conn, req, kind, body, end: lines.append((kind, body)))
    ev = {"event": "away", "conn": "5", "req": "3", "device": "dad-phone", "noise": "ab" * 32,
          "request": json.dumps({"op": "chat.list", "archived": False, "limit": 50, "cursor": None}),
          "picture": "", "ring_only": "1"}
    bridge.on_event(ev)
    assert lines == [("err", {"code": "not_allowed", "detail": "this connection only rings; open the app to do that"})]
    bridge.on_event({**ev, "request": json.dumps({"op": "call.listen", "ring_only": True})})
    assert spawned == ["away-call"]


@requires_db
async def test_the_ring_only_link_is_refreshed_at_its_age_but_never_in_a_call(db_session, monkeypatch, sent):
    ids, app = await _away_house(db_session, monkeypatch)
    monkeypatch.setattr(settings, "calls_ring_link_max_age_h", 24.0, raising=False)
    await calls_away.handle(9, 1, "dad-phone", _req({"op": "call.listen", "ring_only": True}), ring_only=True)
    away = calls_away._state(app)
    assert 9 in away.ring_only_conns
    now = away.ring_only_conns[9]
    assert await calls_away.sweep(app, now + 23 * 3600) == []
    # Past the age, but in a call: the refresh waits.
    away.calls["x" * 43] = calls_away.AwayPhoneCall("x" * 43, "dad-phone", ids["Dad"], "office", 9)
    assert await calls_away.sweep(app, now + 25 * 3600) == []
    away.calls.clear()
    assert await calls_away.sweep(app, now + 25 * 3600) == [9]
    assert sent[-1] == (9, 0, "bye", {"code": "max_age"}, True)
    assert "dad-phone" not in calls.registry(app).lines


@requires_db
async def test_nothing_records_when_an_away_phone_could_be_rung(db_session, monkeypatch, sent):
    ids, app = await _away_house(db_session, monkeypatch)

    async def snapshot():
        async with session_scope() as s:
            used = (await s.execute(text(
                "SELECT device_key_used_at, last_seen_at FROM devices WHERE device_id = 'dad-phone'"))).one()
            n = (await s.execute(text("SELECT count(*) FROM dropin_calls"))).scalar_one()
            ap = (await s.execute(text("SELECT updated_at FROM away_phones WHERE device_id = 'dad-phone'"))).one()
        return tuple(used), n, tuple(ap)

    before = await snapshot()
    await calls_away.handle(9, 1, "dad-phone", _req({"op": "call.listen", "ring_only": True}), ring_only=True)
    calls_away.connection_closed(9)
    assert await snapshot() == before
    assert "dad-phone" not in calls.registry(app).lines
    assert calls_away._state(app).ring_only_conns == {}


async def test_the_listen_carries_no_stun_list_when_the_house_asks_no_outside_servers(monkeypatch):
    from domovoi.friend_houses import direct_runtime as dr
    from domovoi.friend_houses import direct_service as ds

    async def quiet():
        return dr.Settings(enabled=True, no_outside_lookups=True)

    monkeypatch.setattr(ds, "load_settings", quiet)
    assert await calls_away.listen_stun() == ([], False)

    async def broken():
        raise RuntimeError("no database")

    monkeypatch.setattr(ds, "load_settings", broken)
    assert await calls_away.listen_stun() == ([], False)
