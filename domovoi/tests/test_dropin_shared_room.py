"""Echo cancelling is kept per SATELLITE. A room may hold several, and a
satellite's id need not be its room's, so drop-in asks about the satellite
whose microphone the call would open: never the room id's own entry."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from domovoi.config import settings
from domovoi.dropin_common import OK, dropin_feasibility, room_cancels_echo
from domovoi.handlers.dropin import DropInHandler
from domovoi.phone_dropin import PhoneDropinSession, phone_dropin_feasibility
from domovoi.streaming import StreamSession
from domovoi.tests.test_dropin import FakeWS, ctx_for, make_app


def _room(app, room_id: str, satellite_id: str, cancels: bool) -> StreamSession:
    """``room_id`` with ``satellite_id`` as its speaker."""
    sess = StreamSession(FakeWS(app), room_id)
    sess.satellite_id = satellite_id
    sess.token_authenticated = True
    app.state.active_sessions[room_id] = sess
    app.state.satellite_full_duplex[satellite_id] = cancels
    return sess


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    monkeypatch.setattr(settings, "dropin_silence_timeout_sec", 0.0, raising=False)


def test_a_capable_speaker_with_another_id_is_not_refused():
    app = make_app()
    _room(app, "kitchen", "spare_pi", True)
    _room(app, "office", "desk_pi", True)
    assert room_cancels_echo(app.state, "kitchen")
    assert dropin_feasibility(app, "office", "kitchen") == OK
    assert phone_dropin_feasibility(app, "phone-x", "kitchen") == OK


@pytest.mark.parametrize("namesake", [True, False])
def test_the_namesakes_flag_never_stands_in_for_the_speaker(namesake):
    app = make_app()
    _room(app, "kitchen", "spare_pi", False)
    _room(app, "office", "office", True)
    app.state.satellite_full_duplex["kitchen"] = namesake
    assert dropin_feasibility(app, "office", "kitchen") == "target_no_aec"
    assert dropin_feasibility(app, "kitchen", "office") == "initiator_no_aec"
    assert phone_dropin_feasibility(app, "phone-x", "kitchen") == "target_no_aec"


@pytest.mark.parametrize("cancels", [True, False])
def test_the_asking_satellite_is_the_one_checked(cancels):
    """Not the room's speaker: the asker's microphone is what opens."""
    app = make_app()
    _room(app, "office", "desk_pi", not cancels)
    _room(app, "kitchen", "kitchen", True)
    app.state.satellite_full_duplex["second_pi"] = cancels
    got = dropin_feasibility(app, "office", "kitchen", initiator_satellite="second_pi")
    assert got == (OK if cancels else "initiator_no_aec")

    from domovoi.clients import mpd as mpd_module

    before = mpd_module._room_ports
    mpd_module._room_ports = {"office": (6600, 8001), "kitchen": (6601, 8002)}
    try:
        ctx = ctx_for("office", app).model_copy(update={"satellite_id": "second_pi"})
        r = DropInHandler()._start("the kitchen", ctx)
    finally:
        mpd_module._room_ports = before
    assert (r.dropin_action == "request") is cancels


@pytest.mark.parametrize("bad_end", ["caller", "called"])
async def test_no_call_opens_beside_a_speaker_that_cant_cancel_echo(bad_end):
    """The bridge's own check, whatever asked for the call."""
    app = make_app()
    a = _room(app, "office", "desk_pi", True)
    b = _room(app, "kitchen", "spare_pi", True)
    app.state.satellite_full_duplex[(a if bad_end == "caller" else b).satellite_id] = False
    app.state.satellite_full_duplex.update(office=True, kitchen=True)
    await a._begin_dropin(b)
    assert a.dropin_peer is None and b.dropin_peer is None
    assert app.state.active_dropins == {}
    assert a.ws.sent_text == [] and b.ws.sent_text == []


async def test_both_ends_are_told_full_duplex_when_the_ids_differ():
    app = make_app()
    a = _room(app, "office", "desk_pi", True)
    b = _room(app, "kitchen", "spare_pi", True)
    await a._begin_dropin(b)
    try:
        assert a.dropin_peer is b
        for side in (a, b):
            start = next(t for t in side.ws.sent_text if '"dropin_start"' in t)
            assert '"full_duplex": true' in start
    finally:
        await a._end_dropin(ended_by="office")


async def test_a_yes_from_a_speaker_that_cant_cancel_echo_opens_nothing():
    from domovoi import dropin_common

    app = make_app()
    _room(app, "kitchen", "kitchen", True)
    app.state.satellite_full_duplex["second_pi"] = False
    ask = dropin_common.note_ask(app, "kitchen", "office")
    ctx = ctx_for("kitchen", app).model_copy(update={"satellite_id": "second_pi"})
    r = await DropInHandler().handle_confirmation(
        "core.dropin_invite", {"initiator_room": "office", "ask_id": ask}, True, ctx, None,
    )
    assert r.dropin_action is None
    assert "cancels echo" in r.text
    assert dropin_common.ask_for(app, "kitchen")["outcome"] == dropin_common.ASK_DECLINED


def _second(app, room_id: str, satellite_id: str) -> StreamSession:
    """A second live satellite of ``room_id``, not its speaker."""
    sess = StreamSession(FakeWS(app), room_id)
    sess.satellite_id = satellite_id
    sess.token_authenticated = True
    app.state.active_satellites[satellite_id] = sess
    app.state.satellite_full_duplex[satellite_id] = True
    return sess


@pytest.mark.parametrize("how", ["speaker says hang up", "dashboard"])
async def test_a_call_a_second_satellite_holds_can_be_hung_up(how, monkeypatch):
    from domovoi import main as core_main
    from domovoi.models import Response

    app = make_app()
    app.state.active_satellites = {}
    speaker = _room(app, "office", "desk_pi", False)
    second = _second(app, "office", "second_pi")
    kitchen = _room(app, "kitchen", "kitchen", True)
    await second._begin_dropin(kitchen)
    assert second.dropin_peer is kitchen
    if how == "dashboard":
        monkeypatch.setattr(core_main.app.state, "active_sessions", app.state.active_sessions, raising=False)
        monkeypatch.setattr(core_main.app.state, "active_satellites", app.state.active_satellites,
                            raising=False)
        got = await core_main.admin_dropin_end(core_main._AdminDropInEndBody(room_id="office"), None)
        assert got == {"ended": True, "peer": "kitchen"}
    else:
        await speaker._handle_dropin_action(Response(text="Hanging up.", dropin_action="end"))
    assert second.dropin_peer is None and kitchen.dropin_peer is None
    assert app.state.active_dropins == {}


def _no_kids_rooms(monkeypatch) -> None:
    """A "yes" reads the kids' rooms, and an unreadable answer refuses."""
    from domovoi import kids_room

    async def no(_room_id):
        return False

    monkeypatch.setattr(kids_room, "is_kids_room", no)


@pytest.mark.parametrize("cancels", [True, False])
async def test_a_yes_connects_the_satellite_that_asked(cancels, monkeypatch):
    """Not its room's speaker; and nobody at all when the asker no longer
    can."""
    from domovoi import dropin_common
    from domovoi.models import Response

    _no_kids_rooms(monkeypatch)
    app = make_app()
    app.state.active_satellites = {}
    speaker = _room(app, "office", "desk_pi", True)
    asker = _second(app, "office", "second_pi")
    kitchen = _room(app, "kitchen", "kitchen", True)
    app.state.satellite_full_duplex["second_pi"] = cancels
    said: list[str] = []

    async def say(text, **_kw):
        said.append(text)
        return True

    asker.say_call_line = say
    ask = dropin_common.note_ask(app, "kitchen", "office", caller=asker)
    dropin_common.settle_ask(app, "kitchen", ask, dropin_common.ASK_ACCEPTED)
    await kitchen._handle_dropin_action(Response(
        text="Okay.", dropin_action="accept", dropin_room="office", dropin_ask_id=ask))
    try:
        assert speaker.dropin_peer is None
        assert kitchen.dropin_peer is (asker if cancels else None)
        assert said == ([] if cancels else ["The call didn't connect."])
    finally:
        if kitchen.dropin_peer is not None:
            await kitchen._end_dropin(ended_by="kitchen")


async def test_the_snapshot_answers_a_room_with_its_speakers_flag(monkeypatch):
    """The dashboard and the phone apps ask the snapshot by room id."""
    from domovoi import main as core_main

    for name in ("resumable_music", "wifi_status", "current_playlist", "active_dropins",
                 "satellite_display", "satellite_voice", "satellite_volume", "satellite_synced_sha",
                 "satellite_sat_type", "satellite_mic_enabled", "satellite_upgrades",
                 "satellite_health", "satellite_last_outage", "satellite_wake_word",
                 "satellite_mic_dsp"):
        monkeypatch.setattr(core_main.app.state, name, {}, raising=False)
    monkeypatch.setattr(core_main.app.state, "active_satellites", {}, raising=False)
    flags = {"spare_pi": True, "kitchen": False, "office": True, "desk_pi": False}
    monkeypatch.setattr(core_main.app.state, "satellite_full_duplex", flags, raising=False)
    monkeypatch.setattr(core_main.app.state, "active_sessions", {
        "kitchen": SimpleNamespace(satellite_id="spare_pi"),
        "office": SimpleNamespace(satellite_id="desk_pi"),
    }, raising=False)
    snap = await core_main.admin_snapshot()
    got = snap["satellite_full_duplex"]
    assert got["kitchen"] is True and got["office"] is False
    assert got["spare_pi"] is True


def _asking(app, caller, target: str = "kitchen", initiator: str = "office"):
    """``caller`` asked ``target`` and was told yes: the accept turn's Response."""
    from domovoi import dropin_common
    from domovoi.models import Response

    ask = dropin_common.note_ask(app, target, initiator, caller=caller)
    dropin_common.settle_ask(app, target, ask, dropin_common.ASK_ACCEPTED)
    return Response(text="Okay.", dropin_action="accept", dropin_room=initiator, dropin_ask_id=ask)


def _shared_office():
    app = make_app()
    app.state.active_satellites = {}
    speaker = _room(app, "office", "desk_pi", True)
    second = _second(app, "office", "second_pi")
    kitchen = _room(app, "kitchen", "kitchen", True)
    return app, speaker, second, kitchen


async def test_a_room_has_one_call_at_most_and_hang_up_finds_it():
    """The speaker got into a call while the second satellite's ask rang."""
    app, speaker, second, kitchen = _shared_office()
    garage = _room(app, "garage", "garage", True)
    said: list[str] = []

    async def say(text, **_kw):
        said.append(text)

    second.say_call_line = say
    yes = _asking(app, second)
    await garage._begin_dropin(speaker)
    assert speaker.dropin_peer is garage
    await kitchen._handle_dropin_action(yes)
    assert second.dropin_peer is None and kitchen.dropin_peer is None
    assert said == ["The call didn't connect."]
    assert app.state.active_dropins["office"]["peer"] == "garage"
    # The other way round: a second call INTO the room is refused too.
    await kitchen._begin_dropin(second)
    assert kitchen.dropin_peer is None
    # A holder that left the registries while paired is still found.
    app.state.active_sessions.pop("office")
    from domovoi.dropin_common import call_holder

    assert call_holder(app, "office") is speaker
    await call_holder(app, "office")._end_dropin(ended_by="office")
    assert app.state.active_dropins == {} and app.state.dropin_sessions == {}


@pytest.mark.parametrize("newer_by", ["speaker", "second"])
async def test_a_yes_to_a_replaced_ask_connects_nobody(newer_by):
    from domovoi import dropin_common

    app, speaker, second, kitchen = _shared_office()
    yes = _asking(app, second)
    dropin_common.note_ask(app, "kitchen", "office" if newer_by == "speaker" else "garage",
                           caller=speaker if newer_by == "speaker" else second)
    await kitchen._handle_dropin_action(yes)
    assert kitchen.dropin_peer is None and speaker.dropin_peer is None and second.dropin_peer is None


@pytest.mark.parametrize("answered", [False, True])
async def test_hang_up_while_the_other_room_is_asked_stops_the_ask(answered):
    from domovoi import dropin_common

    app, speaker, second, kitchen = _shared_office()
    yes = _asking(app, second)
    ask = dropin_common.ask_for(app, "kitchen")
    if not answered:
        ask["outcome"] = None
    r = DropInHandler()._end(ctx_for("office", app))
    assert r.text == "Okay, I stopped calling the kitchen."
    assert ask["outcome"] == dropin_common.ASK_CANCELLED
    late = await DropInHandler().handle_confirmation(
        "core.dropin_invite", {"initiator_room": "office", "ask_id": ask["id"]}, True,
        ctx_for("kitchen", app), None)
    assert late.dropin_action is None
    await kitchen._handle_dropin_action(yes)
    assert kitchen.dropin_peer is None and second.dropin_peer is None


async def test_a_phone_hanging_up_ends_the_satellite_that_answered(monkeypatch):
    from domovoi import dropin_common
    from domovoi.tests.test_phone_dropin import FakeWS as PhoneWS

    monkeypatch.setattr(settings, "dropin_accept_mode", "ring", raising=False)
    _no_kids_rooms(monkeypatch)
    app = make_app()
    app.state.active_satellites = {}
    speaker = _room(app, "kitchen", "kitchen", True)
    second = _second(app, "kitchen", "second_pi")

    async def fake_ring(initiator_room, target, *, caller=None, **_kw):
        dropin_common.note_ask(app, target.room_id, initiator_room, caller=caller)
        return True

    monkeypatch.setattr("domovoi.streaming.ring_target_for_dropin", fake_ring)
    ws = PhoneWS(app)
    phone = PhoneDropinSession(ws, phone_id="phone-test", target_room="kitchen")
    task = asyncio.ensure_future(phone.run())
    for _ in range(600):
        if dropin_common.ask_for(app, "kitchen"):
            break
        await asyncio.sleep(0.05)
    ask = dropin_common.ask_for(app, "kitchen")
    dropin_common.settle_ask(app, "kitchen", ask["id"], dropin_common.ASK_ACCEPTED)
    from domovoi.models import Response

    await second._handle_dropin_action(Response(
        text="Okay.", dropin_action="accept", dropin_room="phone-test", dropin_ask_id=ask["id"]))
    assert phone.dropin_peer is second and speaker.dropin_peer is None
    ws.feed_disconnect()
    await asyncio.wait_for(task, timeout=30)
    assert second.dropin_peer is None and app.state.active_dropins == {}


async def test_a_call_ended_while_it_opens_leaves_no_leg_in_call_mode(monkeypatch):
    app = make_app()
    a = _room(app, "office", "office", True)
    b = _room(app, "kitchen", "kitchen", True)

    async def drop_during(_sess):
        if a.dropin_peer is b:
            await b._end_dropin(ended_by="kitchen")

    monkeypatch.setattr(a, "_suppress_music_for", drop_during)
    await a._begin_dropin(b)
    for side in (a, b):
        assert not any('"dropin_start"' in t for t in side.ws.sent_text)
    assert a.dropin_peer is None and app.state.active_dropins == {}


async def test_no_call_opens_on_a_satellite_being_moved_and_a_moved_one_frees_its_room():
    app = make_app()
    a = _room(app, "office", "desk_pi", True)
    b = _room(app, "kitchen", "kitchen", True)
    a._moving = True
    await a._begin_dropin(b)
    assert a.dropin_peer is None
    a._moving = False
    await a._begin_dropin(b)
    a.room_id = "den"                      # moved under the call
    await a._end_dropin(ended_by="system")
    assert app.state.active_dropins == {} and app.state.dropin_sessions == {}


@pytest.mark.parametrize("how", ["disconnect", "dropin_end"])
async def test_a_lan_phone_that_hangs_up_while_ringing_is_never_connected(how, monkeypatch):
    from domovoi import dropin_common
    from domovoi.tests.test_phone_dropin import FakeWS as PhoneWS

    monkeypatch.setattr(settings, "dropin_accept_mode", "ring", raising=False)
    app = make_app()
    _room(app, "kitchen", "kitchen", True)

    async def fake_ring(initiator_room, target, *, caller=None, **_kw):
        dropin_common.note_ask(app, target.room_id, initiator_room, caller=caller)
        return True

    async def no_log(*_a, **_kw):
        return None

    monkeypatch.setattr("domovoi.streaming.ring_target_for_dropin", fake_ring)
    ws = PhoneWS(app)
    phone = PhoneDropinSession(ws, phone_id="phone-test", target_room="kitchen")
    monkeypatch.setattr(phone, "_log_unopened", no_log)
    task = asyncio.ensure_future(phone.run())
    for _ in range(600):
        if dropin_common.ask_for(app, "kitchen"):
            break
        await asyncio.sleep(0.05)
    ws.feed_disconnect() if how == "disconnect" else ws.feed_text({"type": "dropin_end"})
    await asyncio.wait_for(task, timeout=30)
    assert dropin_common.ask_for(app, "kitchen")["outcome"] == dropin_common.ASK_EXPIRED
    assert app.state.pending_dropins == {} and app.state.active_dropins == {}
