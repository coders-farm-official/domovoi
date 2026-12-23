"""A drop-in and the two things that must stop it: a "hang up" that lands
while it is still opening, and a call log that can't take its row. Also the
kids'-room ask: stored with the ask it belongs to, checked back with the
child before anything opens, and a listen-in refused at pairing logged as
refused."""

from __future__ import annotations

import asyncio
import json
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest

from domovoi import calls_store, dropin_common, kids_room
from domovoi.config import settings
from domovoi.handlers.dropin import DropInHandler
from domovoi.models import Context, Response
from domovoi.tests.test_dropin import FakeWS, make_app
from domovoi.tests.test_dropin_races import (
    _Gate,
    _fake_log,
    _kids,
    _nothing_opened,
    _room,
    _types,
)

WORDS = dropin_common.LOG_UNAVAILABLE_WORDS


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    monkeypatch.setattr(settings, "dropin_silence_timeout_sec", 0.0, raising=False)
    monkeypatch.setattr(settings, "dropin_accept_mode", "auto", raising=False)

    async def no_ask_first(*_a, **_kw):
        return False

    monkeypatch.setattr(calls_store, "asks_first_now", no_ask_first)


def _broken_log(monkeypatch, how: str = "raises") -> None:
    """A call log that can't take a row."""
    from domovoi.db import repositories

    _fake_log(monkeypatch)

    async def start(self, *_a, **_kw):
        if how == "hangs":
            await asyncio.sleep(30)
        raise OSError("database gone")

    monkeypatch.setattr(repositories.DropInCallsRepository, "start", start)
    monkeypatch.setattr(kids_room, "PAIRING_CHECK_TIMEOUT_SEC", 0.2)


def _hang_up(app, room_id: str) -> str:
    """The room's "hang up", as its own turn says it."""
    ctx = Context(session_id=uuid4(), room_id=room_id, online=True, app=app)
    return DropInHandler()._end(ctx).text


def _request(app, *, kids: bool = False, mark: bool = True) -> Response:
    return Response(
        text="Dropping in on the kitchen.", matched_handler="dropin", dropin_action="request",
        dropin_room="kitchen", dropin_from_kids_room=kids,
        dropin_hang_ups=dropin_common.hang_up_counts(app, "office", "kitchen") if mark else None,
    )


def _said(monkeypatch, sess) -> list[str]:
    lines: list[str] = []

    async def say(line):
        lines.append(line)

    sess.say_call_line = say
    return lines


async def _turn(coro) -> None:
    """``coro`` as its own turn's task, then whatever it left to say."""
    await asyncio.create_task(coro)
    for _ in range(20):
        await asyncio.sleep(0)


def _gated_pairing_read(monkeypatch) -> _Gate:
    gate = _Gate()
    real = kids_room.pairing_refusal

    async def slow(x, y, **kw):
        got = await real(x, y, **kw)
        await gate()
        return got

    monkeypatch.setattr(kids_room, "pairing_refusal", slow)
    return gate


# ─── A hang-up while the call is still opening ───────────────────────────


@pytest.mark.parametrize("hung_up_in", ["office", "kitchen"])
@pytest.mark.parametrize("during", ["kids_read", "log_row"])
async def test_a_hang_up_while_a_voice_drop_in_opens_opens_nothing(monkeypatch, hung_up_in, during):
    app = make_app()
    a, b = _room(app, "office"), _room(app, "kitchen")
    _kids(monkeypatch)
    if during == "kids_read":
        _fake_log(monkeypatch)
        gate = _gated_pairing_read(monkeypatch)
        rows = None
    else:
        gate = _Gate()
        rows = _fake_log(monkeypatch, gate)
    task = asyncio.create_task(a._handle_dropin_action(_request(app)))
    await asyncio.wait_for(gate.reached.wait(), 5)
    _hang_up(app, hung_up_in)
    gate.go.set()
    await asyncio.wait_for(task, 5)
    _nothing_opened(app, a, b)
    if rows is not None:
        assert list(rows.values()) == ["failed"]


async def test_a_hang_up_while_the_reply_is_spoken_opens_nothing(monkeypatch):
    app = make_app()
    a, b = _room(app, "office"), _room(app, "kitchen")
    _fake_log(monkeypatch)
    _kids(monkeypatch)
    response = _request(app)
    _hang_up(app, "office")
    await a._handle_dropin_action(response)
    _nothing_opened(app, a, b)


async def test_an_earlier_hang_up_does_not_stop_the_next_drop_in(monkeypatch):
    app = make_app()
    a, b = _room(app, "office"), _room(app, "kitchen")
    _fake_log(monkeypatch)
    _kids(monkeypatch)
    _hang_up(app, "office")
    await a._handle_dropin_action(_request(app))
    assert a.dropin_peer is b
    await a._end_dropin(ended_by="office")


async def test_a_hang_up_before_a_ring_first_ask_rings_nobody(monkeypatch):
    app = make_app()
    a, b = _room(app, "office"), _room(app, "kitchen")
    gate = _Gate()

    async def asks_first(*_a, **_kw):
        await gate()
        return True

    monkeypatch.setattr(calls_store, "asks_first_now", asks_first)
    task = asyncio.create_task(a._handle_dropin_action(_request(app, mark=False)))
    await asyncio.wait_for(gate.reached.wait(), 5)
    _hang_up(app, "office")
    gate.go.set()
    await asyncio.wait_for(task, 5)
    assert dropin_common.ask_for(app, "kitchen") is None and b.ws.sent_text == []


@pytest.mark.parametrize("hung_up", ["office_dashboard", "kitchen_dashboard", "kitchen_voice"])
@pytest.mark.parametrize("ring", [False, True])
async def test_a_hang_up_during_a_dashboard_start_opens_nothing(monkeypatch, hung_up, ring):
    from fastapi import HTTPException

    from domovoi.main import (
        _AdminDropInEndBody,
        _AdminDropInStartBody,
        admin_dropin_end,
        admin_dropin_start,
        app,
    )

    for name, value in (("active_sessions", {}), ("active_dropins", {}), ("satellite_full_duplex", {}),
                        ("pending_dropins", {}), ("dropin_lock", asyncio.Lock()), ("dropin_asks", {}),
                        ("dropin_hang_ups", {}), ("resumable_music", {}), ("pending_music_start", {})):
        monkeypatch.setattr(app.state, name, value, raising=False)
    a, b = _room(app, "office"), _room(app, "kitchen")
    _fake_log(monkeypatch)
    _kids(monkeypatch)
    gate = _Gate()
    if ring:
        async def asks_first(*_a, **_kw):
            await gate()
            return True

        monkeypatch.setattr(calls_store, "asks_first_now", asks_first)
    else:
        gate = _gated_pairing_read(monkeypatch)
    body = _AdminDropInStartBody(initiator_room="office", target_room="kitchen")
    task = asyncio.create_task(admin_dropin_start(body))
    await asyncio.wait_for(gate.reached.wait(), 5)
    if hung_up == "kitchen_voice":
        _hang_up(app, "kitchen")
    else:
        with pytest.raises(HTTPException):  # nothing to end yet
            await admin_dropin_end(_AdminDropInEndBody(room_id=hung_up.split("_")[0]), None)
    gate.go.set()
    with pytest.raises(HTTPException) as e:
        await asyncio.wait_for(task, 5)
    assert e.value.status_code == 409
    _nothing_opened(app, a, b)
    assert dropin_common.ask_for(app, "kitchen") is None


# ─── No log row, no call ─────────────────────────────────────────────────


@pytest.mark.parametrize("how", ["raises", "hangs"])
async def test_a_call_that_cannot_be_logged_does_not_open(monkeypatch, how):
    app = make_app()
    a, b = _room(app, "office"), _room(app, "kitchen")
    _kids(monkeypatch)
    _broken_log(monkeypatch, how)
    assert await a._begin_dropin(b) == dropin_common.LOG_UNAVAILABLE
    _nothing_opened(app, a, b)
    assert a.ws.sent_text == [] and b.ws.sent_text == [] and b.ws.sent_bytes == []


async def test_a_busy_refusal_writes_no_row(monkeypatch):
    app = make_app()
    a, b, c = (_room(app, r) for r in ("office", "kitchen", "garage"))
    _kids(monkeypatch)
    rows = _fake_log(monkeypatch)
    await a._begin_dropin(b)
    await c._begin_dropin(b)
    assert len(rows) == 1
    await a._end_dropin(ended_by="office")


async def test_a_voice_drop_in_says_why_it_did_not_connect(monkeypatch):
    app = make_app()
    a, b = _room(app, "office"), _room(app, "kitchen")
    _kids(monkeypatch)
    _broken_log(monkeypatch)
    lines = _said(monkeypatch, a)
    await _turn(a._handle_dropin_action(_request(app)))
    _nothing_opened(app, a, b)
    assert lines == [WORDS]


async def test_a_yes_that_cannot_be_logged_tells_both_rooms(monkeypatch):
    app = make_app()
    a, b = _room(app, "office"), _room(app, "kitchen")
    _kids(monkeypatch)
    _broken_log(monkeypatch)
    at_office, at_kitchen = _said(monkeypatch, a), _said(monkeypatch, b)
    ask = dropin_common.note_ask(app, "kitchen", "office", caller=a)
    dropin_common.settle_ask(app, "kitchen", ask, dropin_common.ASK_ACCEPTED)
    await _turn(b._handle_dropin_action(Response(
        text="Okay.", matched_handler="dropin", dropin_action="accept", dropin_room="office",
        dropin_ask_id=ask,
    )))
    _nothing_opened(app, a, b)
    assert at_office == [WORDS] and at_kitchen == [WORDS]


async def test_the_dashboard_start_is_refused_when_the_call_cannot_be_logged(monkeypatch):
    from fastapi import HTTPException

    from domovoi.main import _AdminDropInStartBody, admin_dropin_start, app

    for name, value in (("active_sessions", {}), ("active_dropins", {}), ("satellite_full_duplex", {}),
                        ("dropin_lock", asyncio.Lock()), ("dropin_hang_ups", {}),
                        ("resumable_music", {}), ("pending_music_start", {})):
        monkeypatch.setattr(app.state, name, value, raising=False)
    a, b = _room(app, "office"), _room(app, "kitchen")
    _kids(monkeypatch)
    _broken_log(monkeypatch)
    with pytest.raises(HTTPException) as e:
        await admin_dropin_start(_AdminDropInStartBody(initiator_room="office", target_room="kitchen"))
    assert (e.value.status_code, e.value.detail) == (409, "log_unavailable")
    _nothing_opened(app, a, b)


async def test_a_phone_drop_in_that_cannot_be_logged_is_told_why(monkeypatch):
    from domovoi.phone_dropin import PhoneDropinSession

    app = make_app()
    pi = _room(app, "kitchen")
    _kids(monkeypatch)
    _broken_log(monkeypatch)

    class PhoneWS(FakeWS):
        async def accept(self):
            pass

        async def close(self, *_a, **_kw):
            pass

        async def receive(self):
            await asyncio.sleep(30)

    phone = PhoneDropinSession(PhoneWS(app), phone_id="phone-x", target_room="kitchen")
    await asyncio.wait_for(phone.run(), 5)
    frames = [json.loads(t) for t in phone.ws.sent_text]
    assert {"type": "error", "code": "log_unavailable", "detail": WORDS} in frames
    assert pi.dropin_peer is None and "dropin_start" not in _types(pi)


# ─── A child's ask ───────────────────────────────────────────────────────


async def test_the_ask_carries_its_own_kids_room(monkeypatch):
    """Stored as the ask is noted, before the prompt is spoken: a second
    ask of the same room can't be handed the first one's."""
    app = make_app()
    seen: list = []
    a, b = _room(app, "nursery"), _room(app, "kitchen")
    monkeypatch.setattr(settings, "dropin_accept_mode", "ring", raising=False)
    _fake_session_repo(monkeypatch)

    async def prompt(_text):
        seen.append(dict(dropin_common.ask_for(app, "kitchen")))
        dropin_common.note_ask(app, "kitchen", "nursery", caller=a)   # a newer ask

    b.prompt_dropin = prompt
    await a._handle_dropin_action(Response(
        text="Asking.", matched_handler="dropin", dropin_action="request",
        dropin_room="kitchen", dropin_from_kids_room=True,
    ))
    assert seen[0]["voice_from"] == "nursery"
    assert dropin_common.ask_for(app, "kitchen")["voice_from"] is None
    dropin_common.cancel_asks(app, "nursery", 60)


def _fake_session_repo(monkeypatch) -> None:
    """The pieces ``ring_target_for_dropin`` writes to."""
    from domovoi import confirmations, streaming
    from domovoi.db import repositories

    class Sessions:
        def __init__(self, _s):
            pass

        async def get_or_create(self, sid, _room):
            return sid or uuid4()

        async def set_context_key(self, *_a):
            pass

    async def request_confirmation(*_a, **_kw):
        pass

    @asynccontextmanager
    async def scope():
        yield None

    monkeypatch.setattr(streaming, "session_scope", scope)
    monkeypatch.setattr(repositories, "SessionRepository", Sessions)
    monkeypatch.setattr(confirmations, "request_confirmation", request_confirmation)


async def _child_asks_and_kitchen_says_yes(monkeypatch):
    """Ring mode: the nursery asks, the kitchen says yes. Returns the app,
    both rooms, what each room was asked and the call rows."""
    app = make_app()
    a, b = _room(app, "nursery"), _room(app, "kitchen")
    monkeypatch.setattr(settings, "dropin_accept_mode", "ring", raising=False)
    rows = _fake_log(monkeypatch)
    _fake_session_repo(monkeypatch)
    _kids(monkeypatch, "nursery")
    prompts: dict[str, list[str]] = {"nursery": [], "kitchen": []}
    for sess in (a, b):
        async def prompt(line, room=sess.room_id):
            prompts[room].append(line)

        sess.prompt_dropin = prompt
    await a._handle_dropin_action(Response(
        text="Asking.", matched_handler="dropin", dropin_action="request",
        dropin_room="kitchen", dropin_from_kids_room=True,
    ))
    reply = await _yes(app, b)
    assert "still wants to talk" in reply.text
    await b._handle_dropin_action(reply)
    return app, a, b, prompts, rows


async def _yes(app, sess) -> Response:
    ask = dropin_common.ask_for(app, sess.room_id)
    other = ask["initiator"]
    ctx = Context(session_id=uuid4(), room_id=sess.room_id, online=True, app=app)
    return await DropInHandler().handle_confirmation(
        "core.dropin_invite", {"ask_id": ask["id"], "initiator_room": other, "expires_at": time.time() + 60}, True, ctx, None)


async def test_a_yes_to_a_child_asks_the_child_again_and_opens_nothing_yet(monkeypatch):
    app, a, b, prompts, rows = await _child_asks_and_kitchen_says_yes(monkeypatch)
    _nothing_opened(app, a, b)
    assert rows == {}
    assert prompts["nursery"] == ["The kitchen said yes. Do you still want to talk? Say yes or no."]
    ask = dropin_common.ask_for(app, "nursery")
    assert ask["initiator"] == "kitchen" and ask["voice_from"] == "nursery"
    dropin_common.cancel_asks(app, "kitchen", 60)


async def test_the_childs_own_yes_opens_the_call(monkeypatch):
    app, a, b, _prompts, rows = await _child_asks_and_kitchen_says_yes(monkeypatch)
    reply = await _yes(app, a)
    assert reply.text == "Okay, connecting you with the kitchen."
    await a._handle_dropin_action(reply)
    assert a.dropin_peer is b
    assert app.state.active_dropins["nursery"]["initiator"] is True
    assert len(rows) == 1
    await a._end_dropin(ended_by="nursery")


async def test_a_child_who_left_opens_nothing(monkeypatch):
    """Nobody answers in the child's room: no microphone opens, and the
    room that said yes hears that."""
    monkeypatch.setattr(settings, "dropin_ring_timeout_sec", 0.3, raising=False)
    monkeypatch.setattr(dropin_common, "DROPIN_ASK_PROMPT_ALLOWANCE_SEC", 0.0)
    app, a, b, _prompts, rows = await _child_asks_and_kitchen_says_yes(monkeypatch)
    lines = _said(monkeypatch, b)
    await asyncio.sleep(0.8)
    _nothing_opened(app, a, b)
    assert rows == {} and lines == ["The nursery didn't answer."]
    assert (await _yes(app, a)).dropin_action is None   # too late
    _nothing_opened(app, a, b)


async def test_a_hang_up_by_the_room_that_said_yes_stops_the_second_question(monkeypatch):
    app, a, b, _prompts, _rows = await _child_asks_and_kitchen_says_yes(monkeypatch)
    _hang_up(app, "kitchen")
    assert (await _yes(app, a)).dropin_action is None
    _nothing_opened(app, a, b)


# ─── A listen-in refused at the pairing ──────────────────────────────────


@pytest.mark.parametrize("refusal, told, logged", [
    ("not_allowed", "not_allowed", "not_allowed"),
    ("kids_room", "unavailable", "kids_room"),
    ("log_unavailable", "log_unavailable", None),
    (None, "target_busy", None),
])
async def test_a_listen_in_refused_at_pairing_is_logged_as_refused(monkeypatch, refusal, told, logged):
    from domovoi import kids_listen
    from domovoi.db import session as db_session_mod

    ended: list = []

    @asynccontextmanager
    async def scope():
        yield None

    async def log_start(*_a, **_kw):
        return 5

    async def turned_refused(_s, log_id, code):
        ended.append(("refused", log_id, code))

    async def log_end(_s, log_id, reason):
        ended.append(("ended", log_id, reason))

    monkeypatch.setattr(db_session_mod, "session_scope", scope)
    monkeypatch.setattr(kids_room, "log_start", log_start)
    monkeypatch.setattr(kids_room, "log_turned_refused", turned_refused)
    monkeypatch.setattr(kids_room, "log_end", log_end)
    monkeypatch.setattr(kids_listen, "listen_feasibility", lambda *_a: kids_listen.OK)
    app = make_app()
    _room(app, "nursery")

    class PhoneWS(FakeWS):
        async def accept(self):
            pass

        async def close(self, *_a, **_kw):
            pass

        async def receive(self):
            await asyncio.sleep(30)

    listen = kids_listen.KidsListenSession(
        PhoneWS(app), phone_id="phone-sam", listener=SimpleNamespace(person_name="Sam"),
        room=SimpleNamespace(room_id="nursery", name="Nursery", chime=True),
    )

    async def begin(*_a, **_kw):
        return refusal

    listen._begin_dropin = begin
    await asyncio.wait_for(listen.run(), 5)
    assert [json.loads(t) for t in listen.ws.sent_text] == [{"type": "error", "code": told}]
    assert ended == ([("refused", 5, logged)] if logged else [("ended", 5, "did_not_start")])


# ─── Found by the security review ────────────────────────────────────────


async def test_a_room_marked_while_the_row_is_written_is_not_called(monkeypatch):
    app = make_app()
    a, b = _room(app, "office"), _room(app, "kitchen")
    marked = _kids(monkeypatch)
    gate = _Gate()
    rows = _fake_log(monkeypatch, gate)
    task = asyncio.create_task(a._begin_dropin(b))
    await asyncio.wait_for(gate.reached.wait(), 5)
    marked.add("kitchen")
    gate.go.set()
    assert await asyncio.wait_for(task, 5) == "kids_room"
    _nothing_opened(app, a, b)
    assert list(rows.values()) == ["failed"]


async def test_the_childs_hang_up_stops_the_second_question(monkeypatch):
    app, a, b, _prompts, _rows = await _child_asks_and_kitchen_says_yes(monkeypatch)
    assert _hang_up(app, "nursery") == "Okay, I won't connect the call."
    assert dropin_common.ask_for(app, "nursery")["outcome"] == dropin_common.ASK_DECLINED
    assert (await _yes(app, a)).dropin_action is None
    _nothing_opened(app, a, b)


async def test_a_hang_up_while_the_yes_is_answered_asks_the_child_nothing(monkeypatch):
    app = make_app()
    a, b = _room(app, "nursery"), _room(app, "kitchen")
    ask = dropin_common.note_ask(app, "kitchen", "nursery", caller=a, voice_from="nursery")
    reply = await _yes(app, b)
    _hang_up(app, "kitchen")
    await b._handle_dropin_action(reply)
    assert dropin_common.ask_for(app, "nursery") is None and a.ws.sent_text == []
    assert dropin_common.ask_for(app, "kitchen")["id"] == ask
    _nothing_opened(app, a, b)


@pytest.mark.parametrize("who", ["phone_end", "phone_gone", "room"])
async def test_a_hang_up_while_a_phones_call_opens_opens_nothing(monkeypatch, who):
    from domovoi.phone_dropin import PhoneDropinSession

    app = make_app()
    pi = _room(app, "kitchen")
    _fake_log(monkeypatch)
    _kids(monkeypatch)
    gate = _gated_pairing_read(monkeypatch)
    inbox: asyncio.Queue = asyncio.Queue()

    class PhoneWS(FakeWS):
        async def accept(self):
            pass

        async def close(self, *_a, **_kw):
            pass

        async def receive(self):
            return await inbox.get()

    phone = PhoneDropinSession(PhoneWS(app), phone_id="phone-x", target_room="kitchen")
    task = asyncio.create_task(phone.run())
    await asyncio.wait_for(gate.reached.wait(), 5)
    if who == "phone_end":
        inbox.put_nowait({"type": "websocket.receive", "text": '{"type":"dropin_end"}'})
    elif who == "phone_gone":
        inbox.put_nowait({"type": "websocket.disconnect"})
    else:
        _hang_up(app, "kitchen")
    await asyncio.sleep(0.05)
    gate.go.set()
    await asyncio.wait_for(task, 5)
    assert pi.dropin_peer is None and "dropin_start" not in _types(pi)
    assert app.state.active_dropins == {}
