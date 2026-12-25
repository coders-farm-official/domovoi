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
from domovoi.tests.waiting import until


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
async def test_a_yes_to_a_room_now_a_kids_room_opens_nothing(monkeypatch, from_dashboard):
    app = make_app()
    a, b = _room(app, "office"), _room(app, "kitchen")
    _fake_log(monkeypatch)
    _kids(monkeypatch, "office")
    ask = dropin_common.note_ask(app, "kitchen", "office", caller=a)
    dropin_common.settle_ask(app, "kitchen", ask, dropin_common.ASK_ACCEPTED)
    dropin_common.ask_for(app, "kitchen")["from_dashboard"] = from_dashboard
    await b._handle_dropin_action(Response(
        text="Okay.", matched_handler="dropin", dropin_action="accept", dropin_room="office",
        dropin_ask_id=ask,
    ))
    assert b.dropin_peer is None and a.dropin_peer is None


def _kids(monkeypatch, *rooms: str) -> set[str]:
    """The kids' rooms, as a set a test can change while a call opens."""
    marked = set(rooms)

    async def is_kids(room_id):
        return room_id in marked

    monkeypatch.setattr(kids_room, "is_kids_room", is_kids)
    return marked


def _nothing_opened(app, *sessions) -> None:
    for sess in sessions:
        assert sess.dropin_peer is None
        assert "dropin_start" not in _types(sess)
    assert app.state.active_dropins == {}


@pytest.mark.parametrize("marked", ["office", "kitchen"])
async def test_pairing_refuses_a_kids_room_on_either_side(monkeypatch, marked):
    app = make_app()
    a, b = _room(app, "office"), _room(app, "kitchen")
    _fake_log(monkeypatch)
    _kids(monkeypatch, marked)
    assert await a._begin_dropin(b) == "kids_room"
    _nothing_opened(app, a, b)


@pytest.mark.parametrize("how", ["raises", "hangs"])
async def test_pairing_refuses_when_the_kids_rooms_cannot_be_read(monkeypatch, how):
    app = make_app()
    a, b = _room(app, "office"), _room(app, "kitchen")
    _fake_log(monkeypatch)

    async def broken(_room_id):
        if how == "raises":
            raise OSError("database gone")
        await asyncio.sleep(30)

    monkeypatch.setattr(kids_room, "is_kids_room", broken)
    monkeypatch.setattr(kids_room, "PAIRING_CHECK_TIMEOUT_SEC", 0.05)
    assert await a._begin_dropin(b) == "kids_room"
    _nothing_opened(app, a, b)


async def test_a_hang_up_while_the_kids_rooms_are_read_opens_nothing(monkeypatch):
    app = make_app()
    a, b = _room(app, "office"), _room(app, "kitchen")
    _fake_log(monkeypatch)
    _kids(monkeypatch)
    wanted = [True]
    real = kids_room.pairing_refusal

    async def slow(x, y, **kw):
        got = await real(x, y, **kw)
        wanted[0] = False
        return got

    monkeypatch.setattr(kids_room, "pairing_refusal", slow)
    await a._begin_dropin(b, still_wanted=lambda: wanted[0])
    _nothing_opened(app, a, b)


async def test_dropping_in_on_a_room_just_made_a_kids_room_says_so_and_restores_music(monkeypatch):
    app = make_app()
    a, b = _room(app, "office"), _room(app, "kitchen")
    _fake_log(monkeypatch)
    _kids(monkeypatch, "kitchen")
    monkeypatch.setattr(settings, "dropin_accept_mode", "auto", raising=False)
    from domovoi import calls_store

    async def no_ask_first(*_a, **_kw):
        return False

    monkeypatch.setattr(calls_store, "asks_first_now", no_ask_first)
    said, restored = [], []

    async def say(line, **_kw):
        said.append(line)

    async def restore(target):
        restored.append(target.room_id)

    a.say_call_line, a._restore_music_for = say, restore
    # The turn that says "Dropping in on …" is a task of its own.
    await asyncio.create_task(a._handle_dropin_action(Response(
        text="Dropping in on the kitchen.", matched_handler="dropin", dropin_action="request",
        dropin_room="kitchen",
    )))
    await asyncio.sleep(0.05)
    _nothing_opened(app, a, b)
    assert restored == ["office"]
    assert len(said) == 1 and "kids' room" in said[0]


@pytest.mark.parametrize("marked", ["office", "kitchen"])
async def test_the_dashboard_start_refuses_a_room_marked_while_it_checked(monkeypatch, marked):
    from fastapi import HTTPException

    from domovoi import calls_store
    from domovoi.main import _AdminDropInStartBody, admin_dropin_start, app

    fake = make_app()
    a, b = _room(fake, "office"), _room(fake, "kitchen")
    _fake_log(monkeypatch)
    for name, value in vars(fake.state).items():
        monkeypatch.setattr(app.state, name, value, raising=False)
    a.ws.app = b.ws.app = app
    monkeypatch.setattr(settings, "dropin_accept_mode", "auto", raising=False)
    rooms = _kids(monkeypatch)

    async def marked_meanwhile(*_a, **_kw):
        rooms.add(marked)
        return False

    monkeypatch.setattr(calls_store, "asks_first_now", marked_meanwhile)
    with pytest.raises(HTTPException) as e:
        await admin_dropin_start(_AdminDropInStartBody(initiator_room="office", target_room="kitchen"))
    assert (e.value.status_code, e.value.detail) == (409, "kids_room")
    _nothing_opened(app, a, b)


@pytest.mark.parametrize("kids, phones, opens", [
    (False, [], True),
    (True, ["sam-phone"], True),
    (True, ["other-phone"], False),
])
async def test_a_person_call_out_of_a_kids_room_reaches_only_its_confirmed_phones(
        monkeypatch, kids, phones, opens):
    from domovoi import calls_store
    from domovoi.db import session as db_session_mod

    async def ringable(_s, _person, *, kids_room_id=None):
        assert kids_room_id == "office"
        return phones

    @asynccontextmanager
    async def scope():
        yield None

    _kids(monkeypatch, *(["office"] if kids else []))
    monkeypatch.setattr(calls_store, "ringable_phones", ringable)
    monkeypatch.setattr(db_session_mod, "session_scope", scope)
    room = SimpleNamespace(room_id="office", satellite_id="office")
    leg = SimpleNamespace(room_id="phone-1", call=SimpleNamespace(person_id=7, answered_by="sam-phone"))
    assert (await kids_room.pairing_refusal(room, leg) is None) is opens


@pytest.mark.parametrize("code, moved, expected", [
    (None, False, None),
    ("not_allowed", False, "not_allowed"),
    ("not_kids_room", False, "not_kids_room"),
    (None, True, "not_kids_room"),
])
async def test_a_listen_in_is_checked_again_at_the_pairing_point(monkeypatch, code, moved, expected):
    from domovoi.db import session as db_session_mod

    async def authorize(_s, room_id, _who):
        assert room_id == "nursery"
        return None, code

    @asynccontextmanager
    async def scope():
        yield None

    async def who(_s):
        return None

    monkeypatch.setattr(kids_room, "authorize", authorize)
    monkeypatch.setattr(db_session_mod, "session_scope", scope)
    room = SimpleNamespace(room_id="office" if moved else "nursery", satellite_id="s")
    leg = SimpleNamespace(room_id="phone-1", kids_listen=True, resolve_listener=who,
                          room=SimpleNamespace(room_id="nursery"))
    assert await kids_room.pairing_refusal(room, leg) == expected


# ─── The room's music, whichever of its satellites holds the call ────────


def _music_house(monkeypatch, playing_on: str | None):
    """The office has two satellites; ``playing_on`` has the plain stream."""
    app = make_app()
    speaker = _room(app, "office", "desk_pi")
    second = _room(app, "office", "second_pi", speaker=False)
    other = _room(app, "kitchen")
    app.state.active_satellites = {"desk_pi": speaker, "second_pi": second, "kitchen": other}
    app.state.resumable_music["office"] = "http://house:6680/office"
    _fake_log(monkeypatch)
    _kids(monkeypatch)
    from domovoi.streaming import _plain_players

    for sess in (speaker, second):
        if sess.satellite_id == playing_on:
            _plain_players(app)["office"] = sess
    started: list[str] = []
    for sess in (speaker, second):
        async def start(_url, _sid=sess.satellite_id):
            started.append(_sid)
            return True

        sess.start_music = start
    return app, speaker, second, other, started


@pytest.mark.parametrize("holder", ["desk_pi", "second_pi"])
@pytest.mark.parametrize("playing_on", ["desk_pi", "second_pi", None])
async def test_a_call_stops_the_rooms_music_everywhere_and_gives_it_back(monkeypatch, holder, playing_on):
    app, speaker, second, other, started = _music_house(monkeypatch, playing_on)
    leg = speaker if holder == "desk_pi" else second
    # A ring first, then the call: the second stop must not forget who played.
    await leg._suppress_music_for(leg)
    await leg._begin_dropin(other)
    assert leg.dropin_peer is other
    assert "music_stop" in _types(speaker) and "music_stop" in _types(second)
    await leg._end_dropin(ended_by="office")
    assert started == [playing_on or "desk_pi"]


async def test_no_music_starts_on_one_satellite_while_the_other_is_on_a_call(monkeypatch):
    app, speaker, second, other, _started = _music_house(monkeypatch, None)
    assert speaker.music_block() is None
    await second._begin_dropin(other)
    assert speaker.music_block() == "in_call"
    await second._end_dropin(ended_by="office")
    assert speaker.music_block() is None


async def test_a_held_start_on_a_busy_second_satellite_is_not_lost(monkeypatch):
    from domovoi import streaming

    app, speaker, second, _other, _started = _music_house(monkeypatch, "second_pi")
    del second.start_music
    sent: list[str] = []

    async def send(_app, session, _room_id, _url, **_kw):
        sent.append(session.satellite_id)
        return True

    monkeypatch.setattr(streaming, "send_music_start", send)
    monkeypatch.setattr(streaming, "MUSIC_HOLD_POLL_SEC", 0.01)
    second.utterance_active = True
    looked: list[bool] = []

    def capturing(_now) -> bool:
        looked.append(second.utterance_active)
        return second.utterance_active

    second._capturing = capturing
    await speaker._restore_music_for(speaker)
    await until(lambda: len(looked) >= 3, "the hold to look again and again")
    assert sent == []
    second.utterance_active = False
    await until(lambda: sent, "the held start")
    assert sent == ["second_pi"]


@pytest.mark.parametrize("gone", ["office", "kitchen"])
async def test_a_satellite_that_disconnects_during_the_check_is_not_paired(monkeypatch, gone):
    app = make_app()
    a, b = _room(app, "office"), _room(app, "kitchen")
    _fake_log(monkeypatch)

    async def disconnects(room_id):
        app.state.active_sessions.pop(gone, None)
        return False

    monkeypatch.setattr(kids_room, "is_kids_room", disconnects)
    await a._begin_dropin(b)
    _nothing_opened(app, a, b)


@pytest.mark.parametrize("marked_before", [True, False])
async def test_a_child_may_still_drop_in_from_their_own_room_by_voice(monkeypatch, marked_before):
    """Marked before they asked: the yes is checked back with the child's
    room (test_dropin_log_and_hangup has the rest). Marked after: refused."""
    app = make_app()
    a, b = _room(app, "nursery"), _room(app, "kitchen")
    _fake_log(monkeypatch)
    _kids(monkeypatch, "nursery")
    asked_again: list = []

    async def ask_again(target, **kw):
        asked_again.append((target, kw.get("voice_from")))
        return True

    b._prompt_target_for_dropin = ask_again
    ask = dropin_common.note_ask(
        app, "kitchen", "nursery", caller=a, voice_from="nursery" if marked_before else None)
    dropin_common.settle_ask(app, "kitchen", ask, dropin_common.ASK_ACCEPTED)
    await b._handle_dropin_action(Response(
        text="Okay.", matched_handler="dropin", dropin_action="accept", dropin_room="nursery",
        dropin_ask_id=ask,
    ))
    _nothing_opened(app, a, b)
    assert asked_again == ([(a, "nursery")] if marked_before else [])


@pytest.mark.parametrize("from_kids_room", [True, False])
async def test_a_voice_ask_that_rings_first_keeps_who_may_call_out(monkeypatch, from_kids_room):
    from domovoi import calls_store

    app = make_app()
    a, _b = _room(app, "nursery"), _room(app, "kitchen")
    monkeypatch.setattr(settings, "dropin_accept_mode", "ring", raising=False)

    async def no_ask_first(*_a, **_kw):
        return False

    async def prompt(target, *, voice_from=None, **_kw):
        dropin_common.note_ask(app, target.room_id, "nursery", caller=a, voice_from=voice_from)

    monkeypatch.setattr(calls_store, "asks_first_now", no_ask_first)
    a._prompt_target_for_dropin = prompt
    await a._handle_dropin_action(Response(
        text="Asking the kitchen.", matched_handler="dropin", dropin_action="request",
        dropin_room="kitchen", dropin_from_kids_room=from_kids_room,
    ))
    assert dropin_common.ask_for(app, "kitchen")["voice_from"] == ("nursery" if from_kids_room else None)


async def test_the_voice_exception_never_covers_the_room_called(monkeypatch):
    app = make_app()
    a, b = _room(app, "nursery"), _room(app, "kitchen")
    _fake_log(monkeypatch)
    _kids(monkeypatch, "nursery", "kitchen")
    assert await a._begin_dropin(b, voice_from="nursery") == "kids_room"
    _nothing_opened(app, a, b)


# ─── A room ringing a person, on the dashboard ───────────────────────────


async def test_the_registry_lists_rooms_ringing_until_they_hang_up():
    from domovoi import calls

    reg = calls.CallRegistry()
    call = reg.open_call(room_id="kitchen", room_label="Kitchen", person_id=7, person_name="Sam",
                         devices=["sam-phone"], kids_room=False, caller_person_id=None)
    assert reg.rooms_ringing() == ["kitchen"]
    reg.cancel_room("kitchen")
    assert reg.rooms_ringing() == []
    reg.close_call(call)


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
