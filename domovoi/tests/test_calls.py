"""Calls at home (1.6.0, phase C1; design note CALLS.md §12 C1's tests).

"Call <room>" is a drop-in; "call <person>" rings every phone that person
claimed that holds a line to the house now; the first answer wins and the
room says who answered. domovoi/calls.py, domovoi/calls_store.py, the
handler in domovoi/handlers/dropin.py, the core's /v1/calls sockets and
web/backend/api/calls.py.

Covered: the anchored pattern and its negatives; who X is (room, person,
friend house, anyone else, a room and a person with one name); who can be
rung (claimed, keyed, ring key, not a shared screen; from a kids' room only
confirmed phones); "Rooms can ring me", "Don't ring me" and the admin's
switch; the first answer winning with two phones for one person; decline
everywhere, nobody reachable, busy, a timeout, the room hanging up; the
ring-key proof (a good one, a bad signature, an old challenge, another
device's key, a wrong fingerprint, a late answer, the household token
alone, the lockout); call ids (32 random bytes, single use, the answering
device only, 10 seconds, out of the access log); "Ask first" in quiet
hours; who reads the log; the web routes' tiers; and that nothing records
when a phone could be rung.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pathlib import Path
from sqlalchemy import text

from domovoi import admin_auth, calls, calls_store, kids_room, server_identity
from domovoi.config import settings
from domovoi.db.session import session_scope
from domovoi.handlers.dropin import CALLS_FROM_A_ROOM, DropInHandler, _CALL_RE
from domovoi.handlers.shared import house_names
from domovoi.models import Context
from domovoi.tests.auth_testkit import make_request
from domovoi.tests.conftest import requires_db

KEY_HEADER = "X-Domovoi-Device-Key"
FP = "SHA256:test-house-fingerprint"
OTHER_FP = "SHA256:look-alike-house"


def _h(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def _seed(device: str) -> bytes:
    return hashlib.sha256(f"ring-{device}".encode()).digest()


def _pub(device: str) -> str:
    return calls_store.b64url(server_identity.public_key_for(_seed(device)))


def _sign(device: str, context: str, subject: str, challenge: str, fp: str = FP) -> str:
    msg = calls.proof_message(context, subject, challenge, fp)
    return calls_store.b64url(server_identity.sign(_seed(device), msg))


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(calls, "house_fingerprint", lambda: FP)
    monkeypatch.setattr(settings, "dropin_enabled", True, raising=False)
    monkeypatch.setattr(settings, "dropin_accept_mode", "auto", raising=False)
    monkeypatch.setattr(settings, "dropin_silence_timeout_sec", 0.0, raising=False)
    monkeypatch.setattr(settings, "dropin_relay_gate_dbfs", -120.0, raising=False)
    monkeypatch.setattr(settings, "dropin_ring_timeout_sec", 5.0, raising=False)
    calls_store.reset_cache()
    kids_room.reset_refusal_log_limit()
    yield


# ─── The pattern (DB-free) ───────────────────────────────────────────────


def _names(rooms=(("kitchen", "Kitchen"),), people=((1, "Mom"), (2, "Dad"))):
    house_names.remember(list(rooms), list(people))
    house_names._NAMES["at"] = float("inf")   # no background refresh in a unit test


def test_the_call_pattern_is_anchored_and_leaves_other_sentences_alone(monkeypatch):
    from domovoi.clients import mpd as mpd_module

    monkeypatch.setattr(mpd_module, "_room_ports", {"kitchen": (6600, 8001)})
    _names()
    for said in ("call mom", "call the kitchen", "ring dad's phone", "ring dad", "call my mom",
                 "call mom please", "call up dad", "call 911", "call 555-1234",
                 "call grandma", "call victor"):     # one plain word: answered, even unknown
        assert _CALL_RE.match(said), said
    # Anything that isn't a room or person of this house (or a phone number)
    # is left to the rest of the router (review of 670d2e8ab, fix 9).
    for said in ("remember to call mom", "what's the song called", "call me bob", "call it a night",
                 "call mom in 10 minutes", "ring a bell", "call off the alarm", "call back later",
                 "call of duty", "what do you call a baby goat", "call everyone for dinner",
                 "call the big upstairs guest room now please later", "call the police", "ring the alarm",
                 "call the dog", "call mom names", "call aunt sue", "call home", "call it"):
        assert not _CALL_RE.match(said), said


def test_call_ids_and_challenges_are_32_random_bytes():
    ids = {calls.new_call_id() for _ in range(200)}
    assert len(ids) == 200
    for cid in ids:
        assert calls.valid_call_id(cid) and len(cid) == 43
        assert len(calls_store.unb64url(cid, 32)) == 32
    assert not calls.valid_call_id("short") and not calls.valid_call_id("a" * 44)
    assert not calls.valid_call_id("../" + "a" * 40)
    ch = calls.new_challenge()
    assert len(calls_store.unb64url(ch, 32)) == 32


def test_the_proof_message_is_exact():
    assert calls.proof_message("domovoi-calls-listen-v1", "dev-1", "abc", "SHA256:xyz") == (
        b"domovoi-calls-listen-v1\ndev-1\nabc\nSHA256:xyz")
    sig = _sign("p", calls.LISTEN_CONTEXT, "dev-1", "abc")
    raw = calls_store.unb64url(_pub("p"), 32)
    assert calls.check_signature(raw, calls.proof_message(calls.LISTEN_CONTEXT, "dev-1", "abc", FP), sig)
    # Another context, subject, challenge, fingerprint or key: no.
    for msg in (calls.proof_message(calls.AUDIO_CONTEXT, "dev-1", "abc", FP),
                calls.proof_message(calls.LISTEN_CONTEXT, "dev-2", "abc", FP),
                calls.proof_message(calls.LISTEN_CONTEXT, "dev-1", "abd", FP),
                calls.proof_message(calls.LISTEN_CONTEXT, "dev-1", "abc", OTHER_FP)):
        assert not calls.check_signature(raw, msg, sig)
    other = calls_store.unb64url(_pub("q"), 32)
    assert not calls.check_signature(other, calls.proof_message(calls.LISTEN_CONTEXT, "dev-1", "abc", FP), sig)
    for junk in (None, "", "x" * 86, 5, sig + "A"):
        assert not calls.check_signature(raw, b"m", junk)


def test_the_access_log_never_carries_a_call_id_or_a_waiting_line():
    cid = calls.new_call_id()
    rec = logging.LogRecord("uvicorn.error", logging.INFO, __file__, 1,
                            '%s - "WebSocket %s" [accepted]', ("192.168.1.5:5555", f"/v1/calls/{cid}/audio"), None)
    assert calls.CALL_ID_FILTER.filter(rec) is True
    assert cid not in rec.getMessage() and "/v1/calls/{call_id}/audio" in rec.getMessage()
    line = logging.LogRecord("uvicorn.error", logging.INFO, __file__, 1,
                             '%s - "WebSocket %s" [accepted]', ("192.168.1.5:5555", "/v1/calls/listen"), None)
    assert calls.CALL_ID_FILTER.filter(line) is False
    assert calls.CALL_ID_FILTER in logging.getLogger("uvicorn.error").filters


def test_the_proof_lockout():
    lim = calls.ProofLimiter()
    for i in range(calls.PROOF_FAILS_MAX - 1):
        lim.fail("d", now=100.0 + i)
    assert lim.locked_for("d", now=110.0) == 0.0
    lim.fail("d", now=111.0)
    assert lim.locked_for("d", now=112.0) > 0
    assert lim.locked_for("d", now=111.0 + calls.PROOF_LOCKOUT_SEC + 1) == 0.0
    # Failures older than the window don't add up.
    lim2 = calls.ProofLimiter()
    for i in range(calls.PROOF_FAILS_MAX - 1):
        lim2.fail("d", now=float(i))
    lim2.fail("d", now=calls.PROOF_FAILS_WINDOW_SEC + 100.0)
    assert lim2.locked_for("d", now=calls.PROOF_FAILS_WINDOW_SEC + 101.0) == 0.0


def test_dnd_choices():
    from datetime import datetime, timezone

    now = datetime(2026, 12, 7, 20, 0, tzinfo=timezone.utc)
    assert calls_store.dnd_until_for("off", now) is None
    assert (calls_store.dnd_until_for("hour", now) - now).total_seconds() == 3600
    assert calls_store.dnd_until_for("until_off", now).year == 9999
    morning = calls_store.dnd_until_for("morning", now, SimpleNamespace(quiet_hours_end="07:00"))
    assert morning > now and (morning - now).total_seconds() <= 24 * 3600
    prefs = calls_store.Prefs(dnd_until=calls_store.dnd_until_for("hour", now))
    assert calls_store.ring_refusal(prefs, now) == "do_not_ring"
    assert calls_store.ring_refusal(calls_store.Prefs(), now) is None
    assert calls_store.ring_refusal(calls_store.Prefs(rooms_can_ring=False), now) == "rooms_cant_ring"
    assert calls_store.ring_refusal(calls_store.Prefs(admin_off=True, rooms_can_ring=False), now) == "ringing_off"
    with pytest.raises(ValueError):
        calls_store.dnd_until_for("forever", now)


# ─── The house ───────────────────────────────────────────────────────────


async def _house(s) -> dict[str, int]:
    """Mom (two phones with ring keys, one tablet that is a shared screen, a
    browser without a ring key), Dad (one phone), Kit a child (one phone),
    a guest phone (unclaimed); rooms: the kitchen, the nursery (a kids'
    room whose parent is Mom, picked an hour ago) and the office; and Mom's
    "late" phone claimed after the pick."""
    await s.execute(text("INSERT INTO rooms (room_id, name) VALUES ('kitchen', 'Kitchen'), "
                         "('nursery', 'Nursery'), ('office', 'Office')"))
    ids = {}
    for name, child in (("Mom", False), ("Dad", False), ("Kit", True)):
        ids[name] = (await s.execute(text("INSERT INTO people (name, is_child) VALUES (:n, :c) RETURNING id"),
                                     {"n": name, "c": child})).scalar_one()
    rows = [
        ("mom-phone", "Mom's phone", ids["Mom"], False, True, "now() - interval '1 day'"),
        ("mom-tablet", "Mom's tablet", ids["Mom"], False, True, "now() - interval '1 day'"),
        ("mom-browser", "Mom's browser", ids["Mom"], False, False, "now() - interval '1 day'"),
        ("kitchen-screen", "Kitchen screen", ids["Mom"], True, True, "now() - interval '1 day'"),
        ("dad-phone", "Dad's phone", ids["Dad"], False, True, "now() - interval '1 day'"),
        ("kit-phone", "Kit's phone", ids["Kit"], False, True, "now() - interval '1 day'"),
        ("guest-phone", "Guest phone", None, False, True, "NULL"),
    ]
    for dev, name, owner, shared, ring, claimed in rows:
        await s.execute(
            text("INSERT INTO devices (device_id, name, platform, owner_person_id, shared_screen, device_key_hash, "
                 f"device_key_at, owner_claimed_at) VALUES (:d, :n, 'android', :o, :sh, :k, now() - interval '2 days', "
                 f"{claimed})"),
            {"d": dev, "n": name, "o": owner, "sh": shared, "k": _h(f"key-{dev}")},
        )
        if ring:
            await calls_store.register_ring_key(s, dev, _pub(dev))
    await kids_room.save_room(s, "nursery", enabled=True, chime=True, parents=[ids["Mom"]])
    await s.execute(text("UPDATE kids_room_parents SET devices_confirmed_at = now() - interval '1 hour'"))
    await s.execute(
        text("INSERT INTO devices (device_id, name, platform, owner_person_id, device_key_hash, device_key_at, "
             "owner_claimed_at) VALUES ('mom-late', 'Late phone', 'android', :o, :k, now() - interval '2 days', now())"),
        {"o": ids["Mom"], "k": _h("key-mom-late")},
    )
    await calls_store.register_ring_key(s, "mom-late", _pub("mom-late"))
    await s.commit()
    house_names.remember([("kitchen", "Kitchen"), ("nursery", "Nursery"), ("office", "Office")],
                         [(ids["Mom"], "Mom"), (ids["Dad"], "Dad"), (ids["Kit"], "Kit")])
    house_names._NAMES["at"] = float("inf")
    return ids


class FakeWS:
    def __init__(self, app=None):
        self.app = app
        self.sent_text: list[str] = []
        self.sent_bytes: list[bytes] = []
        self.inbox: asyncio.Queue = asyncio.Queue()
        self.closed = False

    async def accept(self):
        pass

    async def receive(self):
        return await self.inbox.get()

    async def send_text(self, t):
        self.sent_text.append(t)

    async def send_bytes(self, b):
        self.sent_bytes.append(b)

    async def close(self, *a, **k):
        self.closed = True
        self.inbox.put_nowait({"type": "websocket.disconnect"})

    def frames(self, kind=None):
        out = [json.loads(t) for t in self.sent_text]
        return [f for f in out if kind is None or f.get("type") == kind]

    def feed(self, payload):
        self.inbox.put_nowait({"type": "websocket.receive", "text": json.dumps(payload)})


def _app():
    app = SimpleNamespace(state=SimpleNamespace(
        active_sessions={}, satellite_full_duplex={}, active_dropins={}, pending_dropins={},
        dropin_lock=asyncio.Lock(), resumable_music={}, pending_music_start={}, satellite_voice={},
        satellite_volume={},
    ))
    calls.registry(app)
    return app


def _room(app, room_id="kitchen", *, said=None):
    from domovoi import satellite_abilities
    from domovoi.streaming import StreamSession

    room = StreamSession(FakeWS(app), room_id)
    room.abilities = satellite_abilities.from_hello({"supports_full_duplex": True}, room_id=room_id)
    room.token_authenticated = True
    app.state.active_sessions[room_id] = room
    app.state.satellite_full_duplex[room_id] = True
    lines = said if said is not None else []

    async def say(text_, *, pcm=None):
        lines.append("<ringback>" if pcm is not None else text_)
        return True
    room.say_call_line = say
    room.said = lines
    return room


async def _line(app, device: str, person_id: int, name: str = "Mom"):
    reg = calls.registry(app)
    line = calls.ListenLine(device_id=device, person_id=person_id, person_name=name, ws=FakeWS(app))
    reg.add_line(line)
    task = asyncio.ensure_future(calls.run_line(reg, line))
    return line, task


def _ctx(app, room="kitchen", **kw):
    return Context(session_id=uuid4(), room_id=room, online=True, app=app, **kw)


async def _wait(cond, timeout=5.0):
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        if cond():
            return True
        await asyncio.sleep(0.02)
    return False


async def _log_rows():
    async with session_scope() as s:
        return (await s.execute(text(
            "SELECT kind, status, end_reason, initiator_room, callee_person_id, answered_device_id, via "
            "FROM dropin_calls ORDER BY id"))).mappings().all()


# ─── Who X is ────────────────────────────────────────────────────────────


@requires_db
async def test_who_x_is_decides_it_never_a_model(db_session, monkeypatch):
    from domovoi.clients import mpd as mpd_module

    await _house(db_session)
    monkeypatch.setattr(mpd_module, "_room_ports", {"kitchen": (6600, 8001), "office": (6601, 8002),
                                                    "nursery": (6602, 8003)})
    app = _app()
    _room(app, "kitchen")
    _room(app, "office")
    _room(app, "nursery")
    h = DropInHandler()
    # A room: the drop-in, said as a call.
    r = await h._call("the office", _ctx(app), None)
    assert r.dropin_action == "request" and r.dropin_room == "office" and r.text == "Calling the office."
    # A kids' room can't be called into.
    r = await h._call("the nursery", _ctx(app), None)
    assert not r.dropin_action and "kids' room" in r.text
    # A person nobody can reach now: said plainly, nothing else offered.
    r = await h._call("mom", _ctx(app), None)
    assert not r.dropin_action
    assert r.text == "Mom's phone isn't connected to the house right now, so I can't ring it."
    # A phone number, and anyone else.
    for who in ("911", "the plumber"):
        r = await h._call(who, _ctx(app), None)
        assert r.text == "I can only call rooms and people in this house. I can't call phone numbers."
    # A friend house.
    monkeypatch.setattr(house_names, "_friend_forms", lambda: frozenset({"bassetts"}))
    r = await h._call("bassetts", _ctx(app), None)
    assert r.text == "I can't call other houses yet. You can send them a message instead."
    # A room and a person with one name: never a guess.
    house_names.remember([("kitchen", "Kitchen"), ("office", "Office"), ("dad", "Dad")],
                         [(1, "Mom"), (2, "Dad")])
    house_names._NAMES["at"] = float("inf")
    r = await h._call("dad", _ctx(app), None)
    assert not r.dropin_action and "ring Dad's phone" in r.text and "drop in on the dad" in r.text


@requires_db
async def test_calls_start_only_from_a_room(db_session):
    await _house(db_session)
    app = _app()
    _room(app, "kitchen")
    h = DropInHandler()
    for ctx in (_ctx(None), _ctx(app, device_kind="phone"), _ctx(app, trigger="typed"),
                _ctx(app, fast_paths_only=True), _ctx(app, room="phone-abc")):
        r = await h._call("mom", ctx, None)
        assert r.text == CALLS_FROM_A_ROOM and not r.dropin_action


# ─── Who can be rung ─────────────────────────────────────────────────────


@requires_db
async def test_which_phones_ring(db_session):
    s = db_session
    ids = await _house(s)
    # Every claimed, keyed phone with a ring key, never a shared screen or
    # one without a ring key; the late phone counts outside a kids' room.
    assert await calls_store.ringable_phones(s, ids["Mom"]) == ["mom-late", "mom-phone", "mom-tablet"]
    # From a kids' room: only the phones confirmed there.
    assert await calls_store.ringable_phones(s, ids["Mom"], kids_room_id="nursery") == ["mom-phone", "mom-tablet"]
    # Dad isn't a parent of the nursery: none.
    assert await calls_store.ringable_phones(s, ids["Dad"], kids_room_id="nursery") == []
    # A device key reset drops the ring key (no write needed).
    await s.execute(text("UPDATE devices SET device_key_at = now() + interval '1 second' WHERE device_id = 'mom-tablet'"))
    assert await calls_store.ringable_phones(s, ids["Mom"]) == ["mom-late", "mom-phone"]
    # So does a new household token.
    await admin_auth.ensure_device_token_row(s)
    await s.execute(text("UPDATE household_device_tokens SET rotated_at = now() + interval '1 second'"))
    assert await calls_store.ringable_phones(s, ids["Mom"]) == []
    # The phone's own view says why one can't ring.
    phones = {p["device_id"]: p for p in await calls_store.person_phones(s, ids["Mom"])}
    assert phones["mom-browser"]["why_not"] == "calls_not_set_up"
    assert phones["kitchen-screen"]["why_not"] == "shared_screen"


@requires_db
async def test_choices_and_the_admins_switch(db_session):
    ids = await _house(db_session)
    app = _app()
    _room(app, "kitchen")
    await _line(app, "mom-phone", ids["Mom"])
    h = DropInHandler()
    async with session_scope() as s:
        await calls_store.set_own_prefs(s, ids["Mom"], dnd="hour")
    r = await h._call("mom", _ctx(app), None)
    assert r.text == "Mom has asked not to be rung right now." and not r.dropin_action
    async with session_scope() as s:
        await calls_store.set_own_prefs(s, ids["Mom"], dnd="off", rooms_can_ring=False)
    r = await h._call("mom", _ctx(app), None)
    assert r.text == "Mom has asked not to be rung right now."
    async with session_scope() as s:
        await calls_store.set_own_prefs(s, ids["Mom"], rooms_can_ring=True)
        await calls_store.set_admin_off(s, ids["Mom"], True)
    r = await h._call("mom", _ctx(app), None)
    assert r.text == "An admin has turned ringing off for Mom."
    async with session_scope() as s:
        await calls_store.set_admin_off(s, ids["Mom"], False)
    r = await h._call("mom", _ctx(app), None)
    assert r.dropin_action == "call_person" and r.text == "Calling Mom."
    assert r.call_person["devices"] == ["mom-late", "mom-phone", "mom-tablet"]
    rows = await _log_rows()
    assert [(x["status"], x["end_reason"]) for x in rows] == [("refused", "not_rung")] * 3


@requires_db
async def test_a_token_less_room_and_an_echoing_room_cant_call(db_session):
    ids = await _house(db_session)
    app = _app()
    room = _room(app, "kitchen")
    await _line(app, "mom-phone", ids["Mom"])
    room.token_authenticated = False
    r = await DropInHandler()._call("mom", _ctx(app), None)
    assert r.text == "This speaker isn't paired with the house, so it can't call people."
    room.token_authenticated = True
    app.state.satellite_full_duplex["kitchen"] = False
    r = await DropInHandler()._call("mom", _ctx(app), None)
    assert r.text == "This room can't take calls. It needs a microphone that cancels echo."


@requires_db
async def test_a_child_in_a_kids_room_can_call_out_and_only_confirmed_phones_ring(db_session):
    ids = await _house(db_session)
    app = _app()
    _room(app, "nursery")
    await _line(app, "mom-late", ids["Mom"])
    h = DropInHandler()
    # Only Mom's late phone is connected: it isn't confirmed for the nursery.
    r = await h._call("mom", _ctx(app, room="nursery"), None)
    assert r.text == "Mom's phone isn't connected to the house right now, so I can't ring it."
    await _line(app, "mom-phone", ids["Mom"])
    r = await h._call("mom", _ctx(app, room="nursery"), None)
    assert r.dropin_action == "call_person" and r.call_person["devices"] == ["mom-phone", "mom-tablet"]
    assert r.call_person["kids_room"] is True
    # Dad has no phone confirmed for the nursery: said, nothing offered.
    await _line(app, "dad-phone", ids["Dad"], "Dad")
    r = await h._call("dad", _ctx(app, room="nursery"), None)
    assert r.text == ("I can't ring Dad from this room. An admin can confirm Dad's phones in this room's "
                      "kids' room settings.")
    # From the kitchen, Dad rings as usual.
    _room(app, "kitchen")
    r = await h._call("dad", _ctx(app), None)
    assert r.dropin_action == "call_person"


# ─── Ringing: the first answer wins ──────────────────────────────────────


async def _ring(app, room, ids, monkeypatch=None):
    r = await DropInHandler()._call("mom", _ctx(app, room=room.room_id), None)
    assert r.dropin_action == "call_person", r.text
    call = calls.start_person_call(app, room, r.call_person)
    assert call is not None
    return call


async def _open_audio(app, device, call_id, *, monkeypatch, sign_as=None, fp=FP, answer=True):
    """Open the answering phone's audio socket through the real route."""
    from domovoi.main import calls_audio
    from domovoi.tests.test_ws_gates import Upgrade

    async def admitted(ws):
        return "ok"
    monkeypatch.setattr(admin_auth, "live_mic_websocket_admission", admitted)
    up = Upgrade(headers={KEY_HEADER: f"key-{device}"}, app=app)
    task = asyncio.ensure_future(calls_audio(up.ws, call_id))
    await _wait(lambda: any(f.get("type") in ("challenge", "error") for f in up.frames()))
    ch = [f for f in up.frames() if f.get("type") == "challenge"]
    if ch and answer:
        up._inbox.put_nowait({"type": "websocket.receive", "text": json.dumps(
            {"sig": _sign(sign_as or device, calls.AUDIO_CONTEXT, call_id, ch[0]["challenge"], fp)})})
    return up, task


@requires_db
async def test_two_phones_ring_one_answers_the_other_stops_and_the_room_hears_who(db_session, monkeypatch):
    ids = await _house(db_session)
    app = _app()
    room = _room(app)
    phone, _ = await _line(app, "mom-phone", ids["Mom"])
    tablet, _ = await _line(app, "mom-tablet", ids["Mom"])
    call = await _ring(app, room, ids)
    assert await _wait(lambda: phone.ws.frames("ring") and tablet.ws.frames("ring"))
    ring = phone.ws.frames("ring")[0]
    # The room's own name, not its id (testing note).
    assert ring["call_id"] == call.call_id and ring["from"] == {"kind": "room", "room_id": "kitchen",
                                                                "label": "Kitchen"}
    assert ring["ring_until"]
    # Ringing doesn't open anything: no call, the room's busy for others.
    assert app.state.active_dropins == {} and app.state.calls_ringing == {"kitchen": call.call_id}
    phone.ws.feed({"type": "answer", "call_id": call.call_id})
    assert await _wait(lambda: phone.ws.frames("answered"))
    answered = phone.ws.frames("answered")[0]
    assert answered["audio_path"] == f"/v1/calls/{call.call_id}/audio" and answered["open_within_sec"] == 10
    assert await _wait(lambda: tablet.ws.frames("ring_cancel"))
    assert tablet.ws.frames("ring_cancel")[0]["reason"] == "answered_elsewhere"
    # The tablet's late answer loses.
    tablet.ws.feed({"type": "answer", "call_id": call.call_id})
    assert await _wait(lambda: tablet.ws.frames("error"))
    assert tablet.ws.frames("error")[0]["code"] == "already_answered"
    # The tablet can't take the audio socket: only the phone that answered.
    up_t, task_t = await _open_audio(app, "mom-tablet", call.call_id, monkeypatch=monkeypatch)
    await asyncio.wait_for(task_t, 5)
    assert up_t.error_code() == "no_such_call"
    # The phone that answered, with its proof: the call opens.
    up, task = await _open_audio(app, "mom-phone", call.call_id, monkeypatch=monkeypatch)
    assert await _wait(lambda: room.dropin_peer is not None)
    assert "Mom answered." in room.said
    assert await _wait(lambda: any('"dropin_start"' in t for t in room.ws.sent_text))
    start = [json.loads(t) for t in room.ws.sent_text if '"dropin_start"' in t]
    assert start and start[0]["peer_label"] == "Mom"
    # The phone's own frame names the room by its Settings name, as the ring does.
    assert await _wait(lambda: any(f.get("type") == "dropin_start" for f in up.frames()))
    phone_start = [f for f in up.frames() if f.get("type") == "dropin_start"]
    assert phone_start and phone_start[0]["peer_label"] == "Kitchen" and phone_start[0]["peer_room"] == "kitchen"
    from domovoi.dropin_chimes import START_CHIME_PCM
    assert START_CHIME_PCM in room.ws.sent_bytes          # the chime; the light is the call's
    # The id was single use: a second socket for it is refused.
    up2, task2 = await _open_audio(app, "mom-phone", call.call_id, monkeypatch=monkeypatch)
    await asyncio.wait_for(task2, 5)
    assert up2.error_code() == "no_such_call"
    # The phone hangs up.
    up._inbox.put_nowait({"type": "websocket.receive", "text": json.dumps({"type": "dropin_end"})})
    await asyncio.wait_for(task, 5)
    assert room.dropin_peer is None and app.state.active_dropins == {}
    rows = await _log_rows()
    assert [(x["kind"], x["status"], x["end_reason"], x["answered_device_id"], x["via"]) for x in rows] == [
        ("room_person", "ended", "ended", "mom-phone", "lan")]
    assert rows[0]["callee_person_id"] == ids["Mom"] and rows[0]["initiator_room"] == "kitchen"


@requires_db
async def test_decline_everywhere_and_nobody_answering_sound_the_same(db_session, monkeypatch):
    ids = await _house(db_session)
    app = _app()
    room = _room(app)
    phone, _ = await _line(app, "mom-phone", ids["Mom"])
    tablet, _ = await _line(app, "mom-tablet", ids["Mom"])
    call = await _ring(app, room, ids)
    assert await _wait(lambda: phone.ws.frames("ring") and tablet.ws.frames("ring"))
    phone.ws.feed({"type": "decline", "call_id": call.call_id, "reason": "declined"})
    tablet.ws.feed({"type": "decline", "call_id": call.call_id})
    assert await _wait(lambda: "Mom didn't answer." in room.said)
    assert await _wait(lambda: app.state.calls_ringing == {})
    # Nobody answers: the same words, and every phone hears the timeout.
    monkeypatch.setattr(settings, "dropin_ring_timeout_sec", 0.5, raising=False)
    room.said.clear()
    call2 = await _ring(app, room, ids)
    assert await _wait(lambda: "Mom didn't answer." in room.said)
    assert [f["reason"] for f in phone.ws.frames("ring_cancel") if f["call_id"] == call2.call_id] == ["timeout"]
    # Every phone busy: on another call.
    monkeypatch.setattr(settings, "dropin_ring_timeout_sec", 5.0, raising=False)
    room.said.clear()
    call3 = await _ring(app, room, ids)
    assert await _wait(lambda: len([f for f in phone.ws.frames("ring") if f["call_id"] == call3.call_id]) == 1)
    phone.ws.feed({"type": "decline", "call_id": call3.call_id, "reason": "busy"})
    tablet.ws.feed({"type": "decline", "call_id": call3.call_id, "reason": "busy"})
    assert await _wait(lambda: "Mom is on another call." in room.said)
    rows = await _log_rows()
    assert [(x["status"], x["end_reason"]) for x in rows] == [
        ("missed", "no_answer"), ("missed", "no_answer"), ("missed", "busy")]
    # Nothing offered after: no question, no message.
    assert all("?" not in line for line in room.said if line != "<ringback>")


@requires_db
async def test_the_room_hangs_up_while_it_rings(db_session):
    ids = await _house(db_session)
    app = _app()
    room = _room(app)
    phone, _ = await _line(app, "mom-phone", ids["Mom"])
    call = await _ring(app, room, ids)
    assert await _wait(lambda: phone.ws.frames("ring"))
    r = DropInHandler()._end(_ctx(app))
    assert r.text == "Okay, I stopped calling Mom."
    assert await _wait(lambda: phone.ws.frames("ring_cancel"))
    assert phone.ws.frames("ring_cancel")[0] == {"type": "ring_cancel", "call_id": call.call_id,
                                                 "reason": "caller_ended"}
    assert await _wait(lambda: app.state.calls_ringing == {})
    rows = await _log_rows()
    assert [(x["status"], x["end_reason"]) for x in rows] == [("cancelled", "cancelled")]


@requires_db
async def test_an_answer_whose_audio_never_opens(db_session, monkeypatch):
    ids = await _house(db_session)
    monkeypatch.setattr(calls, "AUDIO_OPEN_SEC", 0.3)
    monkeypatch.setattr(calls, "PROOF_WINDOW_SEC", 0.2)
    app = _app()
    room = _room(app)
    phone, _ = await _line(app, "mom-phone", ids["Mom"])
    call = await _ring(app, room, ids)
    assert await _wait(lambda: phone.ws.frames("ring"))
    phone.ws.feed({"type": "answer", "call_id": call.call_id})
    assert await _wait(lambda: "Mom's phone couldn't open the call." in room.said)
    # Too late now: the id is dead.
    up, task = await _open_audio(app, "mom-phone", call.call_id, monkeypatch=monkeypatch)
    await asyncio.wait_for(task, 5)
    assert up.error_code() == "no_such_call"
    assert [(x["status"], x["end_reason"]) for x in await _log_rows()] == [("missed", "not_connected")]


@requires_db
async def test_the_audio_socket_needs_the_proof(db_session, monkeypatch):
    ids = await _house(db_session)
    app = _app()
    room = _room(app)
    phone, _ = await _line(app, "mom-phone", ids["Mom"])
    call = await _ring(app, room, ids)
    assert await _wait(lambda: phone.ws.frames("ring"))
    phone.ws.feed({"type": "answer", "call_id": call.call_id})
    assert await _wait(lambda: phone.ws.frames("answered"))
    # The right call id from the right device, signed by another key: closed
    # 4401, and the call doesn't open (the id is spent).
    up, task = await _open_audio(app, "mom-phone", call.call_id, monkeypatch=monkeypatch, sign_as="mom-tablet")
    await asyncio.wait_for(task, 5)
    assert up.close_code == calls.CLOSE_PROOF and room.dropin_peer is None
    assert await _wait(lambda: "Mom's phone couldn't open the call." in room.said)
    assert not any('"dropin_start"' in t for t in room.ws.sent_text)


# ─── The waiting line ────────────────────────────────────────────────────


async def _listen(app, *, monkeypatch, device=None, admitted="ok", sign_as=None, fp=FP, old_challenge=None,
                  answer=True):
    from domovoi.main import calls_listen
    from domovoi.tests.test_ws_gates import Upgrade

    async def admit(ws):
        return admitted
    monkeypatch.setattr(admin_auth, "live_mic_websocket_admission", admit)
    headers = {KEY_HEADER: f"key-{device}"} if device else {}
    up = Upgrade(headers=headers, app=app)
    task = asyncio.ensure_future(calls_listen(up.ws))
    await _wait(lambda: up.frames() or task.done())
    ch = [f for f in up.frames() if f.get("type") == "challenge"]
    if ch and answer:
        challenge = old_challenge or ch[0]["challenge"]
        up._inbox.put_nowait({"type": "websocket.receive", "text": json.dumps(
            {"sig": _sign(sign_as or device, calls.LISTEN_CONTEXT, device, challenge, fp)})})
    return up, task, (ch[0]["challenge"] if ch else None)


@requires_db
async def test_the_listen_line_needs_a_claimed_device_and_a_fresh_proof(db_session, monkeypatch):
    ids = await _house(db_session)
    app = _app()
    reg = calls.registry(app)

    # The household token alone (no device key): refused before a challenge.
    up, task, ch = await _listen(app, monkeypatch=monkeypatch)
    await asyncio.wait_for(task, 5)
    assert up.error_code() == "device_key_missing" and ch is None
    # Not even the device tier.
    up, task, ch = await _listen(app, monkeypatch=monkeypatch, device="mom-phone", admitted="unauthorized")
    await asyncio.wait_for(task, 5)
    assert up.error_code() == "unauthorized" and ch is None
    # A shared screen, an unclaimed phone, a device with no ring key.
    for dev, code in (("kitchen-screen", "shared_screen"), ("guest-phone", "not_claimed"),
                      ("mom-browser", "no_ring_key")):
        up, task, ch = await _listen(app, monkeypatch=monkeypatch, device=dev)
        await asyncio.wait_for(task, 5)
        assert up.error_code() == code and ch is None, dev

    # A good proof: listening, and the line is registered.
    up, task, ch = await _listen(app, monkeypatch=monkeypatch, device="mom-phone")
    assert await _wait(lambda: any(f.get("type") == "listening" for f in up.frames()))
    assert "mom-phone" in reg.lines and reg.lines["mom-phone"].person_id == ids["Mom"]
    up.disconnect()
    await asyncio.wait_for(task, 5)
    assert "mom-phone" not in reg.lines

    # Each of these closes 4401 and rings nothing.
    monkeypatch.setattr(calls, "PROOF_WINDOW_SEC", 0.3)
    cases = [dict(sign_as="mom-tablet"),            # another device's signature
             dict(fp=OTHER_FP),                     # signed for a look-alike house
             dict(old_challenge=ch),                # a signature over an old challenge (replay)
             dict(answer=False)]                    # no answer in time
    for case in cases:
        up, task, _ = await _listen(app, monkeypatch=monkeypatch, device="mom-phone", **case)
        await asyncio.wait_for(task, 5)
        assert up.close_code == calls.CLOSE_PROOF, case
        assert not any(f.get("type") == "listening" for f in up.frames()), case
        assert "mom-phone" not in reg.lines
    # The timeout didn't count toward the lockout (three bad signatures so
    # far); neither do a dropped socket, an audio frame or junk before a sig.
    for frame in ({"type": "websocket.disconnect"}, {"type": "websocket.receive", "bytes": b"\x00" * 640},
                  {"type": "websocket.receive", "text": "not json"},
                  {"type": "websocket.receive", "text": "x" * 2000},
                  {"type": "websocket.receive", "text": '{"no": "sig"}'}):
        up, task, _ = await _listen(app, monkeypatch=monkeypatch, device="mom-phone", answer=False)
        up._inbox.put_nowait(frame)
        await asyncio.wait_for(task, 5)
        assert up.close_code in (calls.CLOSE_PROOF, None), frame
    assert reg.limiter.locked_for("mom-phone") == 0.0
    assert len(reg.limiter._fails["mom-phone"]) == 3
    # Two more bad signatures make five: the phone is locked out, even with a good proof.
    for _ in range(2):
        up, task, _ = await _listen(app, monkeypatch=monkeypatch, device="mom-phone", sign_as="dad-phone")
        await asyncio.wait_for(task, 5)
    up, task, ch = await _listen(app, monkeypatch=monkeypatch, device="mom-phone")
    await asyncio.wait_for(task, 5)
    assert up.error_code() == "too_many_tries" and ch is None
    # Another phone isn't locked out.
    up, task, _ = await _listen(app, monkeypatch=monkeypatch, device="dad-phone")
    assert await _wait(lambda: any(f.get("type") == "listening" for f in up.frames()))
    up.disconnect()
    await asyncio.wait_for(task, 5)
    # A caller on the public internet never gets that far.
    from domovoi.main import calls_listen
    from domovoi.tests.test_ws_gates import Upgrade

    up = Upgrade(headers={KEY_HEADER: "key-dad-phone"}, app=app, client_host="203.0.113.9")
    await asyncio.wait_for(calls_listen(up.ws), 5)
    assert up.error_code() == "not_home_network"
    # Nor does one whose address can't be read (it used to count as home).
    up = Upgrade(headers={KEY_HEADER: "key-dad-phone"}, app=app, client_host="testclient")
    await asyncio.wait_for(calls_listen(up.ws), 5)
    assert up.error_code() == "not_home_network"


@requires_db
async def test_nothing_records_when_a_phone_could_be_rung(db_session, monkeypatch):
    await _house(db_session)
    app = _app()

    async def snapshot():
        async with session_scope() as s:
            used = (await s.execute(text(
                "SELECT device_key_used_at FROM devices WHERE device_id = 'mom-phone'"))).scalar_one()
            n = (await s.execute(text("SELECT count(*) FROM dropin_calls"))).scalar_one()
        return used, n

    before = await snapshot()
    up, task, _ = await _listen(app, monkeypatch=monkeypatch, device="mom-phone")
    assert await _wait(lambda: any(f.get("type") == "listening" for f in up.frames()))
    up.disconnect()
    await asyncio.wait_for(task, 5)
    assert await snapshot() == before
    # No table has a column for it.
    async with session_scope() as s:
        cols = (await s.execute(text(
            "SELECT table_name || '.' || column_name FROM information_schema.columns "
            "WHERE column_name ~ '(reachab|ring_line|listen_line|line_(up|down)|last_rung|last_reachable)' AND table_schema = 'public'"
        ))).scalars().all()
    assert cols == []


# ─── Ask first ───────────────────────────────────────────────────────────


async def test_ask_first_fails_closed_when_the_setting_cant_be_read(monkeypatch):
    # Owner, 2026-12-07: an unreadable setting rings the room and asks;
    # the microphone never opens unasked.
    import contextlib

    from domovoi.db import session as session_module

    @contextlib.asynccontextmanager
    async def broken():
        raise OSError("database down")
        yield  # pragma: no cover

    monkeypatch.setattr(session_module, "session_scope", broken)
    assert await calls_store.asks_first_now("office") is True
    assert await calls_store.asks_first_now("office", away=True) is True
    assert await calls_store.asks_first_now(None) is False             # no room, nothing to ask


@requires_db
async def test_ask_first_fails_closed_when_quiet_hours_cant_be_read(db_session, monkeypatch):
    from domovoi import quiet_hours

    await _house(db_session)
    async with session_scope() as s:
        await calls_store.set_asks_first(s, "office", True)

    async def broken(room_id, **kw):
        raise RuntimeError("quiet hours unreadable")
    monkeypatch.setattr(quiet_hours, "is_quiet", broken)
    assert await calls_store.asks_first_now("office") is True
    assert await calls_store.asks_first_now("kitchen") is False        # setting off: nothing to ask


@requires_db
async def test_ask_first_fails_closed_on_a_real_unreadable_room_quiet_setting(db_session, monkeypatch):
    """Testing F-1: the REAL is_quiet, against a rooms table whose quiet
    column is gone (renamed inside a transaction that is rolled back). The
    room's own hours can't be read and the house's don't cover now: the call
    must still ask. Other callers keep the house's-hours fallback."""
    from contextlib import asynccontextmanager
    from datetime import datetime, timezone

    from domovoi import quiet_hours

    await _house(db_session)
    async with session_scope() as s:
        await calls_store.set_asks_first(s, "office", True)
        await quiet_hours.set_room_choice(s, "office", quiet_hours.RoomChoice("custom", "00:00", "23:59"))
    house = SimpleNamespace(quiet_hours_start="03:00", quiet_hours_end="03:30")
    noon = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(settings, "quiet_hours_start", "03:00", raising=False)
    monkeypatch.setattr(settings, "quiet_hours_end", "03:30", raising=False)
    async with session_scope() as s:
        @asynccontextmanager
        async def same():
            yield s

        assert await calls_store.asks_first_now("office", now=noon, scope=same) is True    # readable: quiet now
        async with s.begin_nested():
            await s.execute(text("ALTER TABLE rooms RENAME COLUMN quiet_mode TO quiet_mode_gone"))
            sp = await s.begin_nested()
            # Strict raises; the plain read falls back to the house's hours (not quiet at noon).
            with pytest.raises(Exception):
                await quiet_hours.is_quiet("office", now=noon, settings=house, scope=same, strict=True)
            await sp.rollback()
            sp = await s.begin_nested()
            assert await quiet_hours.is_quiet("office", now=noon, settings=house, scope=same) is False
            await sp.rollback()
            # The call asks first anyway.
            sp = await s.begin_nested()
            assert await calls_store.asks_first_now("office", now=noon, scope=same) is True
            await sp.rollback()
        await s.rollback()
    async with session_scope() as s:
        cols = set((await s.execute(text(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'rooms'"))).scalars().all())
    assert "quiet_mode" in cols and "quiet_mode_gone" not in cols


@requires_db
async def test_ask_first_is_off_by_default_and_rings_first_in_quiet_hours(db_session, monkeypatch):
    from datetime import datetime, timezone

    from domovoi import quiet_hours

    await _house(db_session)
    assert await calls_store.asks_first_now("office") is False        # off by default
    async with session_scope() as s:
        await calls_store.set_asks_first(s, "office", True)

    async def quiet(room_id, **kw):
        return True

    async def loud(room_id, **kw):
        return False
    monkeypatch.setattr(quiet_hours, "is_quiet", loud)
    assert await calls_store.asks_first_now("office") is False         # on, but not quiet hours
    monkeypatch.setattr(quiet_hours, "is_quiet", quiet)
    assert await calls_store.asks_first_now("office") is True          # on, in quiet hours
    assert await calls_store.asks_first_now("office", away=True) is True
    assert await calls_store.asks_first_now("kitchen") is False
    # The voice turn says it asks; the streaming layer rings the room.
    from domovoi.clients import mpd as mpd_module

    monkeypatch.setattr(mpd_module, "_room_ports", {"kitchen": (6600, 8001), "office": (6601, 8002)})
    app = _app()
    kitchen = _room(app, "kitchen")
    office = _room(app, "office")
    r = await DropInHandler()._call("the office", _ctx(app), None)
    assert r.dropin_action == "request" and r.text == "Asking the office if you can come in."
    prompted = []

    async def prompt(target, **_kw):
        prompted.append(target.room_id)
    kitchen._prompt_target_for_dropin = prompt
    await kitchen._handle_dropin_action(r)
    assert prompted == ["office"] and kitchen.dropin_peer is None
    # Off again: it opens per the accept mode (auto).
    async with session_scope() as s:
        await calls_store.set_asks_first(s, "office", False)
    await kitchen._handle_dropin_action(r)
    assert kitchen.dropin_peer is office
    assert datetime.now(timezone.utc)  # (clock untouched)


# ─── Who reads the log ───────────────────────────────────────────────────


@requires_db
async def test_each_person_reads_their_own_calls_and_admins_read_all(db_session, monkeypatch):
    s = db_session
    ids = await _house(s)
    await calls_store.log_person_call(s, room_id="kitchen", person_id=ids["Mom"], caller_person_id=None,
                                      status="missed", end_reason="no_answer")
    await calls_store.log_person_call(s, room_id="office", person_id=ids["Dad"], caller_person_id=ids["Kit"],
                                      status="refused", end_reason="not_rung")
    await s.commit()

    async def reader(device, admin=False):
        async def fake_check(request, session=None, **kw):
            return "ok" if admin else "no-auth"
        monkeypatch.setattr(admin_auth, "check_admin_request", fake_check)
        headers = {KEY_HEADER: f"key-{device}"} if device else {}
        return await calls_store.history_reader(s, make_request(headers))

    assert await reader(None, admin=True) == ("admin", None)
    assert await reader("mom-phone") == ("member", ids["Mom"])
    assert await reader("kit-phone") == ("member", ids["Kit"])   # a child reads their own
    assert await reader("kitchen-screen") is None
    assert await reader("guest-phone") is None
    assert await reader(None) is None
    mom = await calls_store.read_history(s, person_id=ids["Mom"])
    assert [c["to"]["name"] for c in mom] == ["Mom"]
    kit = await calls_store.read_history(s, person_id=ids["Kit"])
    assert [(c["to"]["name"], c["outcome"]) for c in kit] == [("Dad", "not_rung")]
    assert len(await calls_store.read_history(s)) == 2
    assert [c["from"]["room_id"] for c in await calls_store.read_history(s, room_id="office")] == ["office"]
    # The log has no place for sound, an address, a key or a token.
    cols = set((await s.execute(text(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'dropin_calls'"))).scalars().all())
    assert not any(w in c for c in cols for w in ("audio", "addr", "ip", "key", "token", "sound"))


# ─── The web routes ──────────────────────────────────────────────────────


@requires_db
async def test_web_routes_and_their_tiers(db_session):
    from httpx import ASGITransport, AsyncClient

    from web.backend.main import app as web_app

    ids = await _house(db_session)
    async with session_scope() as s:
        await admin_auth.set_password(s, "correct-horse-battery")
        token = await admin_auth.ensure_device_token_row(s)
    household = {admin_auth.DEVICE_TOKEN_HEADER: token, "Origin": "http://test",
                 "X-Requested-With": "domovoi-tests"}
    mom = {**household, KEY_HEADER: "key-mom-browser"}
    lan = ("192.168.1.20", 5555)
    async with AsyncClient(transport=ASGITransport(app=web_app, client=lan), base_url="http://test") as c:
        # The ring key: the device key, the home network, a real key.
        r = await c.post("/api/calls/ring-key", json={"pub": _pub("mom-browser")}, headers=household)
        assert r.status_code == 401 and r.json()["code"] == "device_key_required", r.text
        r = await c.post("/api/calls/ring-key", json={"pub": "short"}, headers=mom)
        assert r.status_code == 400 and r.json()["code"] == "bad_key"
        r = await c.post("/api/calls/ring-key", json={"pub": _pub("mom-browser")},
                         headers={**household, KEY_HEADER: "key-kitchen-screen"})
        assert r.status_code == 409 and r.json()["code"] == "guest"
        r = await c.post("/api/calls/ring-key", json={"pub": _pub("mom-browser")}, headers=mom)
        assert r.status_code == 200 and r.json()["device_id"] == "mom-browser" and r.json()["claimed"] is True
        async with session_scope() as s:
            assert "mom-browser" in await calls_store.ringable_phones(s, ids["Mom"])
        # The caller's own choices.
        r = await c.put("/api/calls/me", json={"do_not_ring": "hour"}, headers=mom)
        assert r.status_code == 200 and r.json()["do_not_ring"] is True and r.json()["can_be_rung"] is False
        r = await c.get("/api/calls/me", headers={**household, KEY_HEADER: "key-guest-phone"})
        assert r.status_code == 409 and r.json()["code"] == "not_claimed"
        # Admin-only changes: the household token isn't enough.
        for method, path, body in (("PUT", f"/api/calls/people/{ids['Kit']}", {"ringing_off": True}),
                                   ("PUT", "/api/calls/rooms/kitchen", {"ask_first": True})):
            r = await c.request(method, path, json=body, headers=mom)
            assert r.status_code in (401, 403), (path, r.status_code)
        assert (await c.get("/api/calls/people", headers=mom)).status_code == 401
        # A household member reads the room's setting and their own calls.
        r = await c.get("/api/calls/rooms/kitchen", headers=mom)
        assert r.status_code == 200 and r.json() == {"room_id": "kitchen", "ask_first": False}
        r = await c.get("/api/calls/history", headers=mom)
        assert r.status_code == 200 and r.json()["scope"] == "mine"
        r = await c.get("/api/calls/history", headers={**household, KEY_HEADER: "key-guest-phone"})
        assert r.status_code == 403
        r = await c.delete("/api/calls/ring-key", headers=mom)
        assert r.status_code == 200 and r.json()["dropped"] is True
    # Away from the home network: no ring key.
    away = ("8.8.4.4", 5555)
    async with AsyncClient(transport=ASGITransport(app=web_app, client=away), base_url="http://test") as c:
        r = await c.post("/api/calls/ring-key", json={"pub": _pub("mom-browser")}, headers=mom)
        assert r.status_code == 403 and r.json()["code"] == "lan_only"


def test_the_routing_corpus_knows_calls():
    from pathlib import Path

    corpus = json.loads((Path(__file__).resolve().parents[2] / "scripts" / "routing_corpus.json")
                        .read_text(encoding="utf-8"))["cases"]
    said = {c["utterance"]: c for c in corpus}
    for u in ("call the kitchen", "remember to call mom", "what's the song called"):
        assert u in said, u
    assert said["call the kitchen"]["handler"] == "dropin"
    assert said["remember to call mom"]["handler"] != "dropin"
    assert said["what's the song called"]["handler"] != "dropin"


# ─── Review of 670d2e8ab ─────────────────────────────────────────────────


def test_home_network_is_one_rule_and_fails_closed():
    from domovoi import net_safety

    for home in ("192.168.1.5", "10.0.0.2", "172.16.4.4", "100.64.1.2", "127.0.0.1", "::1", "[::1]",
                 "fe80::1", "fd00::5", "::ffff:192.168.1.2"):
        assert net_safety.is_home_peer(home), home
    for away in ("8.8.4.4", "203.0.113.9", "2001:4860::8888", "::ffff:8.8.8.8", "testclient", "", None,
                 "unknown", "192.168.1.5:80"):
        assert not net_safety.is_home_peer(away), away
    # The web's ring-key route uses the same helper, not its own copy.
    src = (Path(__file__).resolve().parents[2] / "web" / "backend" / "api" / "calls.py").read_text(encoding="utf-8")
    assert "net_safety.is_home_peer(" in src and "lan_caller" not in src


@requires_db
async def test_open_call_rows_are_closed_at_start_and_pruned_as_a_backstop(db_session):
    from datetime import datetime, timedelta, timezone

    from domovoi import voice_history

    ids = await _house(db_session)
    s = db_session
    live = await calls_store.log_person_call(s, room_id="kitchen", person_id=ids["Mom"], caller_person_id=None)
    await s.execute(text("INSERT INTO dropin_calls (initiator_room, target_room, status) VALUES "
                         "('kitchen', 'office', 'active')"))
    await s.commit()
    async with session_scope() as s2:
        assert await calls_store.close_open_calls(s2) == 2
    rows = await _log_rows()
    assert [(x["status"], x["end_reason"]) for x in rows] == [("failed", "failed"), ("failed", "failed")]
    async with session_scope() as s2:
        assert await calls_store.close_open_calls(s2) == 0
    # The core does it at every start.
    src = (Path(__file__).resolve().parents[2] / "domovoi" / "main.py").read_text(encoding="utf-8")
    assert "close_open_calls(" in src
    # The backstop: an open row older than the retention cutoff goes too.
    async with session_scope() as s2:
        await s2.execute(text("UPDATE dropin_calls SET ended_at = NULL, started_at = now() - interval '400 days' "
                              "WHERE id = :i"), {"i": live})
    counts = await voice_history.prune_before(datetime.now(timezone.utc) - timedelta(days=90), pause_sec=0)
    assert counts["call_log"] == 1
    assert len(await _log_rows()) == 1


@requires_db
async def test_hang_up_after_the_answer_never_bridges_the_microphone(db_session, monkeypatch):
    ids = await _house(db_session)
    app = _app()
    room = _room(app)
    phone, _ = await _line(app, "mom-phone", ids["Mom"])
    release = asyncio.Event()

    async def say(text_, *, pcm=None):
        room.said.append("<ringback>" if pcm is not None else text_)
        if text_ == "Mom answered.":
            await release.wait()     # the room is still saying it
        return True
    room.say_call_line = say
    bridged = []
    real_begin = room._begin_dropin

    async def begin(peer, **kw):
        bridged.append(peer)
        await real_begin(peer, **kw)
    room._begin_dropin = begin
    call = await _ring(app, room, ids)
    assert await _wait(lambda: phone.ws.frames("ring"))
    phone.ws.feed({"type": "answer", "call_id": call.call_id})
    assert await _wait(lambda: "Mom answered." in room.said)
    up, task = await _open_audio(app, "mom-phone", call.call_id, monkeypatch=monkeypatch)
    assert await _wait(lambda: call.state == "open")       # the phone's leg is up and proven
    r = DropInHandler()._end(_ctx(app))                      # "hang up", said in the room
    assert r.text == "Okay, I stopped calling Mom."
    release.set()
    await asyncio.wait_for(task, 5)
    assert await _wait(lambda: app.state.calls_ringing == {})
    assert bridged == [] and room.dropin_peer is None and app.state.active_dropins == {}
    assert not any('"dropin_start"' in t_ for t_ in room.ws.sent_text)
    assert [(x["status"], x["end_reason"]) for x in await _log_rows()] == [("cancelled", "cancelled")]


@requires_db
async def test_a_parent_marked_a_child_rings_nothing_from_a_kids_room(db_session):
    s = db_session
    ids = await _house(s)
    assert await calls_store.ringable_phones(s, ids["Mom"], kids_room_id="nursery") == ["mom-phone", "mom-tablet"]
    # Marked a child without the parents list being tidied (kids_room.set_child
    # tidies it; the rule holds anyway, as kids_room.authorize's does).
    await s.execute(text("UPDATE people SET is_child = true WHERE id = :p"), {"p": ids["Mom"]})
    assert await calls_store.ringable_phones(s, ids["Mom"], kids_room_id="nursery") == []


@requires_db
async def test_limits_refused_attempts_count_and_the_hourly_budget_is_per_room(db_session):
    ids = await _house(db_session)
    app = _app()
    _room(app, "kitchen")
    _room(app, "office")
    reg = calls.registry(app)
    h = DropInHandler()
    # Nobody is reachable: every attempt is refused, and each one counts.
    for _ in range(calls.ROOM_CALLS_MAX):
        r = await h._call("mom", _ctx(app), None)
        assert "isn't connected" in r.text
    r = await h._call("mom", _ctx(app), None)
    assert r.text == calls.TOO_MANY
    # Six rings an hour from the kitchen to Mom don't stop the office.
    for _ in range(calls.PERSON_RINGS_PER_HOUR):
        reg._person_rings.setdefault(("kitchen", ids["Mom"]), __import__("collections").deque()).append(
            __import__("time").monotonic())
    assert not reg.person_may_be_rung(ids["Mom"], "kitchen")
    assert reg.person_may_be_rung(ids["Mom"], "office")


async def test_a_phone_starts_at_most_20_calls_an_hour(monkeypatch):
    from domovoi.main import phone_dropin
    from domovoi.tests.test_ws_gates import Upgrade

    async def admitted(ws):
        return "ok"
    monkeypatch.setattr(admin_auth, "live_mic_websocket_admission", admitted)

    async def not_kids(room_id):
        return False
    monkeypatch.setattr(kids_room, "is_kids_room", not_kids)

    async def nobody(ws):
        return None, {"kind": "phone_room"}
    import domovoi.main as core_main
    monkeypatch.setattr(core_main, "_phone_caller", nobody)
    app = _app()
    reg = calls.registry(app)
    for _ in range(calls.PHONE_CALLS_PER_HOUR):
        assert reg.phone_may_call("phone-anon-abc")   # a phone with no key: its own kind of id
    up = Upgrade(app=app, query="phone_id=abc")
    await asyncio.wait_for(phone_dropin(up.ws, "kitchen"), 5)
    assert up.error_code() == "rate"
    # Another phone isn't held back.
    assert reg.phone_may_call("phone-def")


@requires_db
async def test_cancel_the_call_with_no_call_says_so(db_session):
    await _house(db_session)
    app = _app()
    _room(app)
    from domovoi.handlers.dropin import _END_RE

    assert _END_RE.match("cancel the call")
    r = DropInHandler()._end(_ctx(app))
    assert r.text == "You're not in a call right now." and not r.dropin_action


# ─── Functional testing, cycle 160 (calls C1) ────────────────────────────


@requires_db
async def test_names_nobody_has_and_names_several_people_have_are_said_plainly(db_session):
    """Testing F-6 and the note on unknown names: never a silent guess,
    never a hand-off to the model."""
    await _house(db_session)
    app = _app()
    _room(app)
    h = DropInHandler()
    house_names.remember([("kitchen", "Kitchen")],
                         [(1, "Mom"), (2, "Joe"), (3, "joe"), (4, "Alex Test"), (5, "Alex Test"), (6, "Alex Other"),
                          (7, "Sam Fisher")])
    house_names._NAMES["at"] = float("inf")
    same = ("There are two people called {}, so I can't tell which one you mean. "
            "An admin can rename one of them in Settings, under People.")
    # A pair from before the one-name rule: never a guess.
    r = await h._call("joe", _ctx(app), None)
    assert r.text == same.format("Joe") and not r.dropin_action
    r = await h._call("alex test", _ctx(app), None)
    assert r.text == same.format("Alex Test")
    # A first name several full names share: which one (no session here, so
    # the plain line; the parked question is tested below).
    r = await h._call("alex", _ctx(app), None)
    assert r.text == "There's Alex Test and Alex Other. Say which one." and not r.dropin_action
    r = await h._call("victor", _ctx(app), None)
    assert r.text == "I don't know anyone called Victor here." and not r.dropin_action
    # A first name only one person has still finds them.
    assert _CALL_RE.match("call sam") and house_names._NAMES["people"]["sam"][0] == 7


def test_polite_hang_ups():
    from domovoi.handlers.dropin import _END_RE

    for said in ("cancel the call, please", "cancel the call please", "okay, hang up please", "hang up now",
                 "please hang up", "cancel call", "hang up, thanks"):
        assert _END_RE.match(said), said
    for said in ("cancel the call to mom later", "hang up the washing"):
        assert not _END_RE.match(said), said


async def _ask_rooms(app, monkeypatch):
    """The kitchen and the office; the office's question is stubbed (no
    TTS), so the test sees only what the ask does."""
    kitchen = _room(app, "kitchen")
    office = _room(app, "office")
    asked = []

    async def prompt(text_):
        asked.append(text_)
    office.prompt_dropin = prompt
    return kitchen, office, asked


async def _parked(room):
    from domovoi.db.repositories import SessionRepository

    async with session_scope() as s:
        ctx = await SessionRepository(s).get_context(room.session_id)
    return (ctx or {}).get("pending_confirmation") or {}


@requires_db
async def test_a_room_to_room_ask_ends_the_caller_hears_it_and_a_late_yes_opens_nothing(db_session, monkeypatch):
    """Testing F-2: the den asked the office; nobody answered in 30 s
    (here 0.4 s). The den hears "The office didn't answer." and a yes after
    that is "That call has ended.", with no microphone opened."""
    await _house(db_session)
    monkeypatch.setattr(settings, "dropin_ring_timeout_sec", 0.4, raising=False)
    app = _app()
    kitchen, office, asked = await _ask_rooms(app, monkeypatch)
    await kitchen._prompt_target_for_dropin(office)
    assert asked == ["The kitchen wants to drop in. Should I let them in? Say yes or no."]
    data = await _parked(office)
    assert data.get("ask_id")
    assert await _wait(lambda: "The office didn't answer." in kitchen.said, timeout=5)
    late = await DropInHandler().handle_confirmation("core.dropin_invite", data, True, _ctx(app, "office"), None)
    assert late.text == "That call has ended." and not late.dropin_action
    assert kitchen.dropin_peer is None and office.dropin_peer is None and app.state.active_dropins == {}


@requires_db
async def test_a_room_to_room_no_tells_the_caller_at_once(db_session, monkeypatch):
    await _house(db_session)
    monkeypatch.setattr(settings, "dropin_ring_timeout_sec", 30.0, raising=False)
    app = _app()
    kitchen, office, _ = await _ask_rooms(app, monkeypatch)
    await kitchen._prompt_target_for_dropin(office)
    data = await _parked(office)
    r = await DropInHandler().handle_confirmation("core.dropin_invite", data, False, _ctx(app, "office"), None)
    assert r.text == "Okay, never mind."
    assert await _wait(lambda: "The office didn't answer." in kitchen.said, timeout=3)
    # And a yes in time opens it: the same ask, answered once.
    kitchen.said.clear()
    await kitchen._prompt_target_for_dropin(office)
    data = await _parked(office)
    r = await DropInHandler().handle_confirmation("core.dropin_invite", data, True, _ctx(app, "office"), None)
    assert r.dropin_action == "accept" and r.text == "Okay, connecting you with the kitchen."
    await office._handle_dropin_action(r)
    assert office.dropin_peer is kitchen
    await asyncio.sleep(0.5)
    assert "The office didn't answer." not in kitchen.said


async def _phone_asks(app, *, fields):
    from domovoi.phone_dropin import PhoneDropinSession

    phone = PhoneDropinSession(FakeWS(app), phone_id="phone-android-moma0001", target_room="office",
                               caller_label="Mom", call_log_fields=fields)
    task = asyncio.ensure_future(phone.run())
    assert await _wait(lambda: phone.ws.frames("dropin_ringing") or phone.ws.closed)
    return phone, task


async def _all_log_rows():
    async with session_scope() as s:
        return (await s.execute(text(
            "SELECT kind, status, end_reason, initiator_room, target_room, caller_person_id, caller_device_id "
            "FROM dropin_calls ORDER BY id"))).mappings().all()


@requires_db
async def test_a_phone_call_into_a_room_is_logged_the_right_way_round_and_a_no_ends_it_at_once(
        db_session, monkeypatch):
    """Testing F-3, F-4, F-5 and the note on a phone's "no"."""
    ids = await _house(db_session)
    monkeypatch.setattr(settings, "dropin_accept_mode", "ring", raising=False)
    monkeypatch.setattr(settings, "dropin_ring_timeout_sec", 5.0, raising=False)
    app = _app()
    _, office, asked = await _ask_rooms(app, monkeypatch)
    fields = {"kind": "phone_room", "caller_device_id": "mom-phone", "caller_person_id": ids["Mom"]}
    h = DropInHandler()

    # 1. The room says no: the phone hears "declined" at once, a row says so.
    phone, task = await _phone_asks(app, fields=fields)
    assert asked[-1] == "Mom is calling from a phone. Should I let them in? Say yes or no."
    assert phone.ws.frames("dropin_ringing")[0]["peer_label"] == "Office"
    data = await _parked(office)
    r = await h.handle_confirmation("core.dropin_invite", data, False, _ctx(app, "office"), None)
    await asyncio.wait_for(task, 2)                    # well before the 5 s ring timeout
    assert phone.ws.frames("dropin_end")[-1]["reason"] == "declined"

    # 2. Nobody answers: no_answer, and a late yes is refused plainly.
    monkeypatch.setattr(settings, "dropin_ring_timeout_sec", 0.4, raising=False)
    phone, task = await _phone_asks(app, fields=fields)
    data = await _parked(office)
    await asyncio.wait_for(task, 5)
    assert phone.ws.frames("dropin_end")[-1]["reason"] == "no_answer"
    r = await h.handle_confirmation("core.dropin_invite", data, True, _ctx(app, "office"), None)
    assert r.text == "That call has ended." and not r.dropin_action

    # 3. A yes: "connecting you with Mom", the room's frame names Mom, and
    # the row has the phone as the caller and the room as the target.
    monkeypatch.setattr(settings, "dropin_ring_timeout_sec", 5.0, raising=False)
    phone, task = await _phone_asks(app, fields=fields)
    data = await _parked(office)
    r = await h.handle_confirmation("core.dropin_invite", data, True, _ctx(app, "office"), None)
    assert r.text == "Okay, connecting you with Mom." and "moma0001" not in r.text
    await office._handle_dropin_action(r)
    assert await _wait(lambda: office.dropin_peer is phone)
    start = [json.loads(x) for x in office.ws.sent_text if '"dropin_start"' in x][-1]
    assert start["peer_label"] == "Mom"
    assert phone.ws.frames("dropin_start")[-1]["peer_label"] == "Office"
    phone.ws.feed({"type": "dropin_end"})
    await asyncio.wait_for(task, 5)

    rows = await _all_log_rows()
    assert [(x["kind"], x["status"], x["end_reason"], x["initiator_room"], x["target_room"]) for x in rows] == [
        ("phone_room", "declined", "declined", "phone-android-moma0001", "office"),
        ("phone_room", "missed", "no_answer", "phone-android-moma0001", "office"),
        ("phone_room", "ended", "ended", "phone-android-moma0001", "office"),
    ]
    assert all(x["caller_person_id"] == ids["Mom"] and x["caller_device_id"] == "mom-phone" for x in rows)
    # The history reads them as Mom's phone calling the office.
    async with session_scope() as s:
        hist = await calls_store.read_history(s, person_id=ids["Mom"])
    assert [(c["from"]["kind"], c["from"]["name"], c["to"]["kind"], c["to"]["room_id"]) for c in hist][0] == (
        "phone", "Mom", "room", "office")
    # Without a person, the room hears "a phone", never an id.
    from domovoi import dropin_common

    ask = dropin_common.note_ask(app, "office", "phone-android-x9")
    r = await h.handle_confirmation("core.dropin_invite", {"initiator_room": "phone-android-x9", "ask_id": ask,
                                    "phone": True, "caller_label": None, "expires_at": time.time() + 30},
                                    True, _ctx(app, "office"), None)
    assert r.text == "Okay, connecting you with a phone."


# ─── One full name, one person; names as speech says them (owner, 2026-12-07)


def test_a_spoken_name_and_the_stored_one_share_a_key():
    from domovoi.person_names import person_key as k

    assert k("Amber B") == k("amber b.") == k("Amber Bee") == k("AMBER  B") == "amber b"
    assert k("Amber C") == k("amber see") == k("Amber Sea")
    assert k("Joe Jr.") == k("joe junior") == k("Joe Jr") == "joe jr"
    assert k("Joe Sr") == k("joe senior")
    assert k("Joe II") == k("Joe the Second") == k("joe 2nd") == "joe ii"
    assert k("Joe III") == k("joe the third")
    assert k("Kay Dee") == "kay d"           # the first word is a name, never a letter
    assert k("Amber W") == k("amber double you")
    assert k("Joe") != k("Joe Jr") and k("Amber B") != k("Amber C")


def test_an_exact_full_name_wins_and_speech_forms_find_people():
    house_names.remember([("kitchen", "Kitchen")],
                         [(1, "Joe"), (2, "Joe Jr"), (3, "Amber B"), (4, "Amber C"), (5, "Robin Smith")])
    house_names._NAMES["at"] = float("inf")
    people = house_names._NAMES["people"]
    assert people[house_names.person_form("joe")][0] == 1              # "call Joe" is Joe
    for said in ("joe jr", "joe junior", "joe jr."):
        assert people[house_names.person_form(said)][0] == 2, said
    assert people[house_names.person_form("amber bee")][0] == 3
    assert people[house_names.person_form("amber c")][0] == 4
    assert people[house_names.person_form("robin")][0] == 5            # a first name only one has
    assert [pid for pid, _ in house_names._NAMES["people_multi"]["amber"]] == [3, 4]
    assert "joe" not in house_names._NAMES["people_multi"]
    # "Tell Joe Junior dinner's ready", "tell Amber Bee …" (the intercom's names).
    found = house_names.split_known("joe junior dinner's ready")
    assert found.kind == "person" and found.key[0] == 2 and found.rest == "dinner's ready"
    found = house_names.split_known("amber bee i'm home")
    assert found.kind == "person" and found.key[0] == 3
    # STT's own dot after "Jr." (Testing, 8286a300c): the name still ends
    # there, and the intercom drops the punctuation before the message.
    found = house_names.split_known("joe jr. dinner's ready")
    assert found.kind == "person" and found.key[0] == 2
    assert found.rest.lstrip(" .,:;!?") == "dinner's ready"
    found = house_names.split_known("joe dinner's ready")
    assert found.key[0] == 1


@requires_db
async def test_call_amber_asks_which_and_the_answer_picks(db_session):
    from domovoi.handlers.dropin import CALL_WHICH
    from domovoi.db.repositories import PeopleRepository

    await _house(db_session)
    repo = PeopleRepository(db_session)
    b = await repo.create(name="Amber B")
    c = await repo.create(name="Amber C")
    joe = await repo.create(name="Joe")
    jr = await repo.create(name="Joe Jr")
    await db_session.commit()
    async with session_scope() as s:
        await house_names.refresh(s)
    house_names._NAMES["at"] = float("inf")
    app = _app()
    _room(app)
    h = DropInHandler()
    ctx = _ctx(app)
    from domovoi.db.repositories import SessionRepository

    async with session_scope() as s:
        ctx.session_id = await SessionRepository(s).get_or_create(None, "kitchen")
    async with session_scope() as s:
        asked = await h._call("amber", ctx, s)
    assert asked.text == "Amber B or Amber C? Say which one, like Amber B." and asked.expect_followup
    async with session_scope() as s:
        parked = (await SessionRepository(s).get_context(ctx.session_id)).get("pending_confirmation")
    assert parked["kind"] == CALL_WHICH and [o[1] for o in parked["options"]] == ["Amber B", "Amber C"]
    # The answer, as speech may write it, picks one: she is looked up and,
    # with no phone connected, the room says so about HER.
    for said, who in (("Amber Bee.", "Amber B"), ("see", "Amber C"), ("call amber c please", "Amber C"),
                      ("the first one", "Amber B")):
        r = await h.handle_choice_reply(CALL_WHICH, parked, said, ctx, None)
        assert r is not None and r.text == f"{who}'s phone isn't connected to the house right now, so I can't ring it.", said
    # Something else is an ordinary turn (None), and a stale question too.
    assert await h.handle_choice_reply(CALL_WHICH, parked, "what time is it", ctx, None) is None
    assert await h.handle_choice_reply(CALL_WHICH, {**parked, "expires_at": 1}, "amber b", ctx, None) is None
    # An exact full name never asks: "call Joe" is Joe, "Joe Junior" is Joe Jr.
    r = await h._call("joe", ctx, None)
    assert r.text == "Joe's phone isn't connected to the house right now, so I can't ring it."
    r = await h._call("joe junior", ctx, None)
    assert r.text == "Joe Jr's phone isn't connected to the house right now, so I can't ring it."
    assert len({b, c, joe, jr}) == 4


# ─── What real speech-to-text wrote (testing, 2026-12-07) ────────────────


def test_a_last_part_speech_glued_on_is_undone_and_nothing_more():
    from domovoi.person_names import glued_people as g

    people = [(1, "Amber B"), (2, "Amber C"), (3, "Joe"), (4, "Joe Jr"), (5, "Kim"), (6, "Robin Smith"),
              (7, "Dee B")]
    # The transcripts Whisper gave ("Call Amber B." → "Call Amberby.", "Call
    # Joe J R." → "Call JoJR.", "Joe J. R." → "JoJ or").
    for heard, who in (("Amberby", 1), ("amberbee", 1), ("Ambersee", 2), ("amberc", 2), ("JoJR", 4),
                       ("Jojr", 4), ("JoJ or", 4), ("Jo J. R.", 4), ("joejr", 4), ("jo jay are", 4),
                       ("deeby", 7)):
        assert [pid for pid, _ in g(heard, people)] == [who], heard
    # Never a part the person doesn't have, another person's whole name, a
    # bare first name, or a word that only starts like one.
    for heard in ("Amber", "Amberd", "Joe", "Joey", "Kimb", "Robins", "Robinsmith", "Amberbyy", "Jojrs", "by"):
        assert g(heard, people) == [], heard
    # Two people it could be: both (the caller asks which).
    assert [pid for pid, _ in g("amberby", [(1, "Amber B"), (8, "AMBER  B.")])] == [1, 8]


@requires_db
async def test_call_amberby_and_jojr_ring_the_right_person_by_their_stored_name(db_session):
    from domovoi.db.repositories import PeopleRepository

    await _house(db_session)
    repo = PeopleRepository(db_session)
    for n in ("Amber B", "Amber C", "Joe", "Joe Jr"):
        await repo.create(name=n)
    await db_session.commit()
    async with session_scope() as s:
        await house_names.refresh(s)
    house_names._NAMES["at"] = float("inf")
    app = _app()
    _room(app)
    h = DropInHandler()
    for said in ("call amberby", "call jojr", "call joj or"):
        assert _CALL_RE.match(said), said
    r = await h._call("amberby", _ctx(app), None)
    assert r.text == "Amber B's phone isn't connected to the house right now, so I can't ring it."
    r = await h._call("jojr", _ctx(app), None)
    assert r.text == "Joe Jr's phone isn't connected to the house right now, so I can't ring it."
    r = await h._call("joj or", _ctx(app), None)
    assert r.text.startswith("Joe Jr's phone")
    # "Tell Amberby …" finds Amber B too (the intercom's names).
    found = house_names.split_known("amberby dinner is ready")
    assert found.kind == "person" and found.key[1] == "Amber B"


def test_a_read_back_names_the_person_as_the_household_writes_them():
    from domovoi.handlers.intercom import _person_as_said

    house_names.remember([], [(1, "Joe Jr"), (2, "Amber B"), (3, "Sam Smith")])
    assert _person_as_said("Joe Junior", "Joe Jr") == "Joe Jr"
    assert _person_as_said("Amber Bee", "Amber B") == "Amber B"
    assert _person_as_said("Amberby", "Amber B") == "Amber B"
    assert _person_as_said("joe jr", "Joe Jr") == "Joe Jr"
    assert _person_as_said("Sam", "Sam Smith") == "Sam"           # a first name: as the speaker said it
    assert _person_as_said("sam", "Sam Smith") == "Sam"



def test_real_stt_shapes_that_must_stay_no_match_and_names_said_without_a_dot():
    from domovoi.handlers.intercom import _person_as_said
    from domovoi.person_names import glued_people, spoken_name

    people = [(1, "Amber B"), (2, "Amber C"), (3, "Joe"), (4, "Joe Jr.")]
    # "Ambly" and "dojr" (a first letter STT confused): nobody.
    assert glued_people("Ambly", people) == [] and glued_people("dojr", people) == []
    assert [p for p, _ in glued_people("JoJ or...", people)] == [4]
    assert _CALL_RE.match("call ambly") and not _CALL_RE.match("call and proceed")
    assert not _CALL_RE.match("call and receive")
    # A stored "Joe Jr." is said without its dot (TTS read it as a pause).
    assert spoken_name("Joe Jr.") == "Joe Jr" and spoken_name("Amber B.") == "Amber B"
    house_names.remember([], people)
    assert house_names._NAMES["people"][house_names.person_form("joe junior")][1] == "Joe Jr"
    assert _person_as_said("Joe Junior", "Joe Jr.") == "Joe Jr"
    from domovoi.calls import _said_name

    assert _said_name("Joe Jr.") == "Joe Jr"


# ─── A shared screen cannot call a room (R8-CALLS-4) ─────────────────────


def _fake_phone_lookup(monkeypatch, dev):
    """Make ``_phone_caller`` find ``dev`` as the calling device's key's device."""
    import contextlib

    import domovoi.main as core_main

    @contextlib.asynccontextmanager
    async def scope():
        yield object()

    async def has_tables(s):
        return True

    async def device_for_key(s, key):
        return dev

    monkeypatch.setattr(core_main, "session_scope", scope)
    monkeypatch.setattr(calls_store, "has_tables", has_tables)
    monkeypatch.setattr(calls_store, "device_for_key", device_for_key)


def _admit_everyone(monkeypatch):
    async def admitted(ws):
        return "ok"
    monkeypatch.setattr(admin_auth, "live_mic_websocket_admission", admitted)

    async def not_kids(room_id):
        return False
    monkeypatch.setattr(kids_room, "is_kids_room", not_kids)


async def test_a_shared_screen_cannot_call_a_room_at_home(monkeypatch):
    from domovoi.main import phone_dropin
    from domovoi.tests.test_ws_gates import Upgrade

    _admit_everyone(monkeypatch)
    _fake_phone_lookup(monkeypatch, calls_store.CallDevice(
        device_id="hall-tablet", name="Hall", shared_screen=True, person_id=None,
        person_name=None, ring_key=None))
    app = _app()
    up = Upgrade(app=app, query="phone_id=abc")
    await asyncio.wait_for(phone_dropin(up.ws, "kitchen"), 5)
    assert up.error_code() == "not_a_member"
    assert up.close_code == 1008
    assert "phone-abc" not in app.state.active_dropins
    assert "phone-abc" not in app.state.pending_dropins


async def test_a_persons_phone_is_not_refused_as_a_shared_screen(monkeypatch):
    import domovoi.main as core_main

    _fake_phone_lookup(monkeypatch, calls_store.CallDevice(
        device_id="sams-phone", name="Sam's phone", shared_screen=False, person_id=7,
        person_name="Sam", ring_key=None))
    label, fields = await core_main._phone_caller(SimpleNamespace(headers={}, query_params={}, cookies={}))
    assert label == "Sam"
    assert fields["caller_device_id"] == "sams-phone" and not fields.get("shared_screen")


async def test_a_keyed_phone_cannot_claim_another_devices_id_in_the_query(monkeypatch):
    """R8-CALLS-1: a keyed phone's id is its device, never the query's."""
    import domovoi.phone_dropin as pd
    from domovoi.main import phone_dropin
    from domovoi.tests.test_ws_gates import Upgrade

    _admit_everyone(monkeypatch)
    _fake_phone_lookup(monkeypatch, calls_store.CallDevice(
        device_id="sams-phone", name="Sam's phone", shared_screen=False, person_id=7,
        person_name="Sam", ring_key=None))
    made: list[str] = []

    class Spy:
        def __init__(self, ws, *, phone_id, **kw):
            made.append(phone_id)

        async def run(self):
            return

    monkeypatch.setattr(pd, "PhoneDropinSession", Spy)
    up = Upgrade(app=_app(), query="phone_id=moms-phone")
    await asyncio.wait_for(phone_dropin(up.ws, "kitchen"), 5)
    assert made == ["phone-sams-phone"]
    # A phone with no key still names itself, as before.
    _fake_phone_lookup(monkeypatch, None)
    up = Upgrade(app=_app(), query="phone_id=guest-1")
    await asyncio.wait_for(phone_dropin(up.ws, "kitchen"), 5)
    assert made[-1] == "phone-anon-guest-1"   # no key: never a keyed device's id (R8M-ROOMS-3)


def test_a_phone_legs_id_is_its_proven_device_or_an_id_of_another_kind():
    """R8M-ROOMS-3: a caller with no key never holds phone-<device>."""
    from domovoi.main import _phone_leg_id

    assert _phone_leg_id("moms-phone", "sams-phone") == "phone-sams-phone"
    assert _phone_leg_id("moms-phone", None) == "phone-anon-moms-phone"
    assert _phone_leg_id("phone-moms-phone", None) == "phone-anon-moms-phone"
    assert _phone_leg_id(None, None) == "phone-anon-phone"
    assert _phone_leg_id("", None) == "phone-anon-phone"


def test_a_6to4_or_nat64_caller_is_not_at_home():
    """R8M-ROOMS-5: an address that only carries a private IPv4 comes from
    outside; the IPv4-mapped form is the IPv4 itself."""
    from domovoi import net_safety

    for outside in ("2002:c0a8:0101::1", "64:ff9b::c0a8:101", "2002:0a00:0001::5"):
        assert not net_safety.is_home_peer(outside), outside
    assert net_safety.is_home_peer("::ffff:192.168.1.5")
    assert not net_safety.is_home_peer("::ffff:8.8.8.8")


async def test_an_open_drop_in_ends_when_its_room_or_its_phone_changes(monkeypatch):
    """R8M-ROOMS-2: what the upgrade checked is read again with the
    credential: the room became a kids' room, the keyed phone's key names
    another device (or none), the device became a shared screen."""
    import dataclasses

    import domovoi.phone_dropin as pd
    from domovoi.main import phone_dropin
    from domovoi.tests.test_ws_gates import Upgrade

    _admit_everyone(monkeypatch)
    sam = calls_store.CallDevice(device_id="sams-phone", name="Sam's phone", shared_screen=False, person_id=7,
                                 person_name="Sam", ring_key=None)
    _fake_phone_lookup(monkeypatch, sam)
    seen: dict = {}

    async def run_while(ws, verdict, work, *, what="", still=None):
        work.close()
        seen["still"] = still

    async def admitted_still(ws, verdict):
        return True

    class Spy:
        def __init__(self, ws, **kw):
            pass

        async def run(self):
            return

    monkeypatch.setattr(admin_auth, "run_while_admitted", run_while)
    monkeypatch.setattr(admin_auth, "device_websocket_still_admitted", admitted_still)
    monkeypatch.setattr(pd, "PhoneDropinSession", Spy)
    up = Upgrade(app=_app(), query="")
    await asyncio.wait_for(phone_dropin(up.ws, "kitchen"), 5)
    still = seen["still"]
    assert await still() is True
    kids = {"on": True}

    async def is_kids(room_id):
        return kids["on"]
    monkeypatch.setattr(kids_room, "is_kids_room", is_kids)
    assert await still() == "kids_room"
    kids["on"] = False
    _fake_phone_lookup(monkeypatch, dataclasses.replace(sam, shared_screen=True))
    assert await still() == "not_a_member"
    _fake_phone_lookup(monkeypatch, dataclasses.replace(sam, device_id="moms-phone"))
    assert await still() == "device_changed"
    _fake_phone_lookup(monkeypatch, None)
    assert await still() == "device_changed"


async def test_a_moved_devices_call_ends_under_its_old_room_before_the_move(monkeypatch):
    """R8M-ROOMS-2: a call doesn't follow a device into another room, and
    active_dropins keeps no row for the old room."""
    import domovoi.main as core_main
    from domovoi import room_devices

    order: list[str] = []

    class Sess:
        def __init__(self):
            self.room_id, self.dropin_peer = "nursery", object()

        async def _end_dropin(self, *, ended_by):
            order.append(f"end {self.room_id} {ended_by}")

        async def moved_to(self, room):
            order.append(f"told {room}")

    sess = Sess()

    class Reg:
        satellites = {"sat-1": sess}

        def moved(self, sid, room):
            order.append(f"moved {room}")
            sess.room_id = room
            return sess

    monkeypatch.setattr(room_devices, "registry", lambda app: Reg())
    assert await core_main._after_moves([("sat-1", "kitchen")]) == ["sat-1"]
    assert order == ["end nursery system", "moved kitchen", "told kitchen"]


def test_the_calls_consent_settings_and_people_list_have_no_pre_setup_grace():
    """R8M-ROOMS-4: as the kids' room routes (R8-KIDS-1)."""
    from domovoi.admin_auth import require_admin_security
    from web.backend.api import calls as web_calls
    from web.backend.api.kids_rooms import require_kids_admin_read

    def deps(method, path):
        for r in web_calls.router.routes:
            if r.path == path and method in r.methods:
                return {d.call for d in r.dependant.dependencies}
        raise AssertionError(path)

    assert require_admin_security in deps("PUT", "/api/calls/rooms/{room_id}")
    assert require_admin_security in deps("PUT", "/api/calls/people/{person_id}")
    assert require_kids_admin_read in deps("GET", "/api/calls/people")


@requires_db
async def test_delete_all_voice_history_keeps_a_call_still_going(db_session):
    from datetime import datetime, timedelta, timezone

    from domovoi import voice_history

    ids = await _house(db_session)
    s = db_session
    live = await calls_store.log_person_call(s, room_id="kitchen", person_id=ids["Mom"], caller_person_id=None)
    done = await calls_store.log_person_call(s, room_id="kitchen", person_id=ids["Dad"], caller_person_id=None,
                                             status="ended", end_reason="hangup")
    await s.execute(text("INSERT INTO dropin_calls (initiator_room, target_room, status) VALUES "
                         "('kitchen', 'office', 'active')"))
    await s.commit()
    # "Delete all voice history" cuts at the moment of the request: the open
    # rows started before it, but a call still going is not history yet.
    counts = await voice_history.prune_before(datetime.now(timezone.utc) + timedelta(minutes=1), pause_sec=0)
    assert counts["call_log"] == 1
    left = [r[0] for r in (await db_session.execute(text("SELECT id FROM dropin_calls"))).all()]
    assert done not in left and live in left and len(left) == 2


@requires_db
async def test_forget_me_removes_that_persons_finished_calls(db_session):
    from domovoi import voice_history

    ids = await _house(db_session)
    s = db_session
    mom_done = await calls_store.log_person_call(s, room_id="kitchen", person_id=ids["Mom"], caller_person_id=None,
                                                 status="ended", end_reason="hangup")
    mom_called = await calls_store.log_person_call(s, room_id="kitchen", person_id=ids["Dad"],
                                                   caller_person_id=ids["Mom"], status="ended", end_reason="hangup")
    mom_live = await calls_store.log_person_call(s, room_id="office", person_id=ids["Mom"], caller_person_id=None)
    dad_done = await calls_store.log_person_call(s, room_id="kitchen", person_id=ids["Dad"], caller_person_id=None,
                                                 status="ended", end_reason="hangup")
    counts = await voice_history.delete_person_history(s, ids["Mom"])
    await s.commit()
    assert counts["call_log"] == 2
    left = {r[0] for r in (await db_session.execute(text("SELECT id FROM dropin_calls"))).all()}
    assert left == {mom_live, dad_done} and not {mom_done, mom_called} & left


@requires_db
async def test_ask_first_never_creates_a_room(db_session):
    """CORE-25's rule on the other write that could make a room up."""
    from domovoi.db.repositories import RoomsRepository

    from httpx import ASGITransport, AsyncClient

    from web.backend.main import app as web_app

    async with session_scope() as s:
        await admin_auth.set_password(s, "correct-horse-battery")
        session = await admin_auth.create_session(s, "test")
    admin = {"Authorization": f"Bearer {session}", "X-Requested-With": "domovoi-tests"}
    async with AsyncClient(transport=ASGITransport(app=web_app), base_url="http://test") as c:
        r = await c.put("/api/calls/rooms/ballroom", json={"ask_first": True}, headers=admin)
        assert r.status_code == 404, r.text
    async with session_scope() as s:
        assert await RoomsRepository(s).get("ballroom") is None
