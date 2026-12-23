"""Calls that change under an opener's feet: a hang-up and a new call while
the first is still opening, a satellite moved between the check and the
pairing, a room made a kids' room while it was asked, a call held by a
room's second satellite, and a dashboard hang-up while a person is rung."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from domovoi import dropin_common, kids_room
from domovoi.config import settings
from domovoi.models import Response
from domovoi.streaming import StreamSession
from domovoi.tests.test_dropin import FakeWS, make_app


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    monkeypatch.setattr(settings, "dropin_silence_timeout_sec", 0.0, raising=False)


def _room(app, room_id: str, satellite_id: str | None = None, *, speaker: bool = True) -> StreamSession:
    sess = StreamSession(FakeWS(app), room_id)
    sess.satellite_id = satellite_id or room_id
    sess.token_authenticated = True
    if speaker:
        app.state.active_sessions[room_id] = sess
    app.state.satellite_full_duplex[sess.satellite_id] = True
    return sess


def _types(sess) -> list[str]:
    return [t.split('"type": "')[1].split('"')[0] for t in sess.ws.sent_text]


class _Gate:
    """Blocks the first caller until :attr:`go`; later callers pass."""

    def __init__(self):
        self.reached, self.go, self.used = asyncio.Event(), asyncio.Event(), False

    async def __call__(self):
        if not self.used:
            self.used = True
            self.reached.set()
            await self.go.wait()


def _fake_log(monkeypatch, gate: _Gate | None = None):
    """The call log, in memory: ids from 1; the first insert waits at ``gate``."""
    from domovoi import streaming
    from domovoi.db import repositories

    rows: dict[int, str | None] = {}

    @asynccontextmanager
    async def scope():
        yield None

    class Repo:
        def __init__(self, _s):
            pass

        async def start(self, *_a, **_kw):
            call_id = len(rows) + 1
            rows[call_id] = None
            if gate is not None:
                await gate()
            return call_id

        async def finish(self, call_id, *, status, ended_by):
            rows[call_id] = rows[call_id] or status

    monkeypatch.setattr(streaming, "session_scope", scope)
    monkeypatch.setattr(repositories, "DropInCallsRepository", Repo)
    return rows


@pytest.mark.parametrize("blocked_at", ["row", "start_frame"])
@pytest.mark.parametrize("again", ["another_room", "the_same_room"])
async def test_an_opener_whose_call_is_gone_leaves_the_newer_call_alone(monkeypatch, blocked_at, again):
    app = make_app()
    a, b, c = (_room(app, r) for r in ("office", "kitchen", "garage"))
    other = c if again == "another_room" else b
    gate = _Gate()
    rows = _fake_log(monkeypatch, gate if blocked_at == "row" else None)
    if blocked_at == "start_frame":
        send = a.ws.send_text

        async def slow(payload):
            await send(payload)
            await gate()

        a.ws.send_text = slow

    first = asyncio.create_task(a._begin_dropin(b))
    await asyncio.wait_for(gate.reached.wait(), 5)
    await a._end_dropin(ended_by="office")
    await a._begin_dropin(other)
    new_id = a.dropin_call_id
    before = len(a.ws.sent_text)
    gate.go.set()
    await asyncio.wait_for(first, 5)

    assert a.dropin_peer is other and other.dropin_peer is a
    assert a.dropin_call_id == new_id and other.dropin_call_id == new_id
    assert "dropin_end" not in _types(a)[before:]
    assert _types(a)[-1] == "dropin_start"
    assert set(app.state.active_dropins) == {a.room_id, other.room_id}
    await a._end_dropin(ended_by="office")
    assert all(status is not None for status in rows.values()), rows


async def test_a_teardown_still_saying_goodbye_leaves_a_newer_call_alone(monkeypatch):
    app = make_app()
    a, b, c = (_room(app, r) for r in ("office", "kitchen", "garage"))
    _fake_log(monkeypatch)
    await a._begin_dropin(b)
    gate = _Gate()
    send = a.ws.send_bytes

    async def slow(data):
        await send(data)
        await gate()

    a.ws.send_bytes = slow  # the end chime
    ending = asyncio.create_task(b._end_dropin(ended_by="kitchen"))
    await asyncio.wait_for(gate.reached.wait(), 5)
    await a._begin_dropin(c)
    before = len(a.ws.sent_text)
    gate.go.set()
    await asyncio.wait_for(ending, 5)
    assert a.dropin_peer is c
    assert "dropin_end" not in _types(a)[before:]
    assert _types(b)[-1] == "dropin_end"
    await a._end_dropin(ended_by="office")


async def test_an_early_stop_leaves_no_leg_waiting_for_ready(monkeypatch):
    from domovoi import streaming

    monkeypatch.setattr(streaming, "_awaits_dropin_ready", lambda _s: True)
    app = make_app()
    a, b = _room(app, "office"), _room(app, "kitchen")
    gate = _Gate()
    _fake_log(monkeypatch)
    send = a.ws.send_text

    async def slow(payload):
        await send(payload)
        await gate()

    a.ws.send_text = slow
    first = asyncio.create_task(a._begin_dropin(b))
    await asyncio.wait_for(gate.reached.wait(), 5)
    await a._end_dropin(ended_by="office")
    gate.go.set()
    await asyncio.wait_for(first, 5)
    assert a._dropin_awaiting_ready is False and b._dropin_awaiting_ready is False
    assert a._dropin_ready_task is None and b._dropin_ready_task is None
    assert "dropin_start" not in _types(b)


async def test_a_satellite_moved_since_the_check_is_not_opened(monkeypatch):
    app = make_app()
    a, b = _room(app, "office"), _room(app, "kitchen")
    _fake_log(monkeypatch)
    b.room_id = "nursery"
    await a._begin_dropin(b, rooms=((b, "kitchen"),))
    assert a.dropin_peer is None and b.dropin_peer is None
    assert app.state.active_dropins == {} and a.ws.sent_text == [] and b.ws.sent_text == []


@pytest.mark.parametrize("ring", [False, True])
async def test_the_dashboard_start_refuses_a_target_moved_while_it_checked(monkeypatch, ring):
    from fastapi import HTTPException

    from domovoi import calls_store
    from domovoi.main import _AdminDropInStartBody, admin_dropin_start, app

    a, b = _room_double("office"), _room_double("kitchen")
    for name, value in (("active_sessions", {"office": a, "kitchen": b}), ("active_dropins", {}),
                        ("satellite_full_duplex", {"office": True, "kitchen": True})):
        monkeypatch.setattr(app.state, name, value, raising=False)
    monkeypatch.setattr(settings, "dropin_accept_mode", "auto", raising=False)

    async def not_kids(_r):
        return False

    async def moved_meanwhile(*_a, **_kw):
        b.room_id = "nursery"
        return ring

    monkeypatch.setattr(kids_room, "is_kids_room", not_kids)
    monkeypatch.setattr(calls_store, "asks_first_now", moved_meanwhile)
    with pytest.raises(HTTPException) as e:
        await admin_dropin_start(_AdminDropInStartBody(initiator_room="office", target_room="kitchen"))
    assert e.value.status_code == 404
    assert a.opened == []


def _room_double(room_id: str):
    opened: list = []

    async def reach(target, **_kw):
        opened.append(target)

    return SimpleNamespace(room_id=room_id, satellite_id=room_id, dropin_peer=None, opened=opened,
                           _begin_dropin=reach, _prompt_target_for_dropin=reach)


@pytest.mark.parametrize("kids", [True, False])
async def test_a_yes_in_a_room_that_became_a_kids_room_opens_nothing(monkeypatch, kids):
    app = make_app()
    a, b = _room(app, "office"), _room(app, "kitchen")
    _fake_log(monkeypatch)

    async def is_kids(_room_id):
        return kids

    monkeypatch.setattr(kids_room, "is_kids_room", is_kids)
    ask = dropin_common.note_ask(app, "kitchen", "office", caller=a)
    dropin_common.settle_ask(app, "kitchen", ask, dropin_common.ASK_ACCEPTED)
    await b._handle_dropin_action(Response(
        text="Okay.", matched_handler="dropin", dropin_action="accept", dropin_room="office",
        dropin_ask_id=ask,
    ))
    if kids:
        assert a.dropin_peer is None and b.dropin_peer is None
        assert dropin_common.ask_for(app, "kitchen")["outcome"] == dropin_common.ASK_DECLINED
    else:
        assert b.dropin_peer is a
        await a._end_dropin(ended_by="office")


@pytest.mark.parametrize("from_dashboard", [True, False])
async def test_a_dashboard_ask_from_a_room_now_a_kids_room_opens_nothing(monkeypatch, from_dashboard):
    app = make_app()
    a, b = _room(app, "office"), _room(app, "kitchen")
    _fake_log(monkeypatch)

    async def is_kids(room_id):
        return room_id == "office"

    monkeypatch.setattr(kids_room, "is_kids_room", is_kids)
    ask = dropin_common.note_ask(app, "kitchen", "office", caller=a)
    dropin_common.settle_ask(app, "kitchen", ask, dropin_common.ASK_ACCEPTED)
    dropin_common.ask_for(app, "kitchen")["from_dashboard"] = from_dashboard
    await b._handle_dropin_action(Response(
        text="Okay.", matched_handler="dropin", dropin_action="accept", dropin_room="office",
        dropin_ask_id=ask,
    ))
    assert (b.dropin_peer is None) is from_dashboard
    if b.dropin_peer is not None:
        await a._end_dropin(ended_by="office")


async def test_announcements_wait_while_the_rooms_other_satellite_is_on_a_call(monkeypatch):
    app = make_app()
    speaker = _room(app, "office", "desk_pi")
    second = _room(app, "office", "second_pi", speaker=False)
    other = _room(app, "kitchen")
    _fake_log(monkeypatch)
    speaker._connected_at = 0.0
    assert speaker.announce_block() is None
    await second._begin_dropin(other)
    assert second.dropin_peer is other and speaker.dropin_peer is None
    assert speaker.announce_block() == ("in_call", True)
    assert speaker._capture_block() == "in_call"
    await second._end_dropin(ended_by="office")
    assert speaker._capture_block() is None


async def test_the_dashboard_hang_up_stops_a_room_ringing_a_person(monkeypatch):
    from domovoi import calls
    from domovoi.main import _AdminDropInEndBody, admin_dropin_end, app

    restored: list = []

    async def restore(target):
        restored.append(target.room_id)

    speaker = SimpleNamespace(room_id="kitchen", dropin_peer=None, _restore_music_for=restore)
    for name, value in (("active_sessions", {"kitchen": speaker}), ("active_dropins", {}),
                        ("active_satellites", {}), ("dropin_asks", {}), ("dropin_sessions", {}),
                        ("calls", calls.CallRegistry())):
        monkeypatch.setattr(app.state, name, value, raising=False)
    call = app.state.calls.open_call(
        room_id="kitchen", room_label="Kitchen", person_id=7, person_name="Sam",
        devices=["sam-phone"], kids_room=False, caller_person_id=None,
    )
    got = await admin_dropin_end(_AdminDropInEndBody(room_id="kitchen"), None)
    assert got == {"ended": True, "peer": "person-7"}
    assert call.outcome == "cancelled" and call.done.is_set()
    assert restored == ["kitchen"]
