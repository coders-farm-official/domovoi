"""What else a call in a room must not carry, or be talked over by: a second
satellite's wake greeting or chime, an announcement for the satellite that is
on the call, and an ask another caller replaced."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from domovoi import dropin_common, streaming
from domovoi.friend_houses import messages
from domovoi.handlers import intercom
from domovoi.printing import jobs as print_jobs
from domovoi.routines import runner
from domovoi.sdk import speech
from domovoi.tests.test_dropin import ctx_for, make_app
from domovoi.tests.test_dropin_cancelled_turns import (
    _prompted,
    _restored,
    _said,
    _until,
)
from domovoi.tests.test_dropin_races import _fake_log, _Gate
from domovoi.tests.test_timer_during_calls import _room, _talk, quiet  # noqa: F401


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    _fake_log(monkeypatch)
    monkeypatch.setattr(streaming, "HELD_ANNOUNCE_POLL_SEC", 0.02)
    monkeypatch.setattr(streaming, "HELD_ANNOUNCE_RETRY_SEC", 0.02)
    monkeypatch.setattr(streaming, "ANNOUNCE_CONNECTING_SEC", 0.0)
    monkeypatch.setattr(streaming, "ANNOUNCE_SETTLE_SEC", 0.0)


# ─── A second satellite's wake greeting or chime ─────────────────────────


async def _call_beside_a_second_satellite(monkeypatch, role: str = "owner"):
    app = make_app()
    holder, far = _room(app, "kitchen"), _room(app, "office")
    other = _room(app, "kitchen", "kitchen2", speaker=False)
    app.state.active_satellites = {"kitchen": holder, "kitchen2": other, "office": far}

    class _Arbiter:
        # What a call asks of the arbiter as it pairs (nothing to drop here).
        def owned_claim(self, session):
            return None

        def capture_over(self, session, **kw):
            return False

        def discard_live_stream(self, session):
            return False

        async def on_claim(self, session, ctrl):
            return {"type": "wake_grant", "role": role}

        async def on_capture_start(self, session, ctrl):
            return False    # stop there: the capture itself isn't under test

    monkeypatch.setattr(streaming.wake_claims, "arbiter", lambda _app: _Arbiter())
    monkeypatch.setattr(streaming.smart_memory, "preload", lambda *_a: None)
    monkeypatch.setattr(streaming.room_sound, "turn_started", lambda *_a: None)
    other.abilities = SimpleNamespace(allows=lambda _a: True)
    other.mic_enabled = True
    await holder._begin_dropin(far)
    return app, holder, other, far


async def test_a_neighbours_wake_sound_is_not_carried_to_the_call(quiet, monkeypatch):
    _app, holder, other, far = await _call_beside_a_second_satellite(monkeypatch)
    assert await _talk(holder, far)
    await other._on_control({"type": "wake_claim", "claim": 1})
    assert not await _talk(holder, far)
    # Its capture opens once the sound is over: what is said then is in the
    # room, and the call hears it.
    await other._on_control({"type": "utterance_start", "trigger": "wake_word", "claim": 1})
    assert await _talk(holder, far)
    await holder._end_dropin(ended_by="kitchen")


async def test_a_wake_that_never_opens_a_capture_lets_go_of_the_mic(quiet, monkeypatch):
    monkeypatch.setattr(streaming, "WAKE_ACK_HOLD_SEC", 0.1)
    _app, holder, other, far = await _call_beside_a_second_satellite(monkeypatch)
    await other._on_control({"type": "wake_claim", "claim": 1})
    assert not await _talk(holder, far)
    await asyncio.sleep(0.15)
    assert await _talk(holder, far)
    await holder._end_dropin(ended_by="kitchen")


async def test_a_quiet_claim_plays_nothing_and_holds_nothing(quiet, monkeypatch):
    _app, holder, other, far = await _call_beside_a_second_satellite(monkeypatch, role="quiet")
    await other._on_control({"type": "wake_claim", "claim": 1})
    assert await _talk(holder, far)
    await holder._end_dropin(ended_by="kitchen")


# ─── Announcements for the satellite on the call ─────────────────────────


def _lines(sess) -> list[str]:
    return [t for t in sess.ws.sent_text if '"matched_handler": "intercom"' in t]


async def _in_a_call():
    app = make_app()
    kitchen, office = _room(app, "kitchen"), _room(app, "office")
    await kitchen._begin_dropin(office)
    kitchen._dropin_awaiting_ready = office._dropin_awaiting_ready = False
    return app, kitchen, office


async def test_an_announcement_waits_for_the_call_to_end(quiet):
    app, kitchen, _office = await _in_a_call()
    before = len(kitchen.ws.sent_bytes)
    assert await kitchen.announce("Dinner is ready.", kind="user") is True
    assert await kitchen.announce("And wash up.", kind="user") is True
    await asyncio.sleep(0.1)
    assert not _lines(kitchen) and len(kitchen.ws.sent_bytes) == before
    await kitchen._end_dropin(ended_by="kitchen")
    kitchen._playout_until = 0.0

    def said() -> bool:
        kitchen._playout_until = 0.0
        return len(_lines(kitchen)) == 2

    await _until(said)
    assert "Dinner is ready." in _lines(kitchen)[0] and "And wash up." in _lines(kitchen)[1]
    await _until(lambda: not app.state.held_announcements)


async def test_a_later_line_queues_behind_the_held_ones(quiet):
    app, kitchen, _office = await _in_a_call()
    await kitchen.announce("First.", kind="user")
    await kitchen._end_dropin(ended_by="kitchen")
    assert await kitchen.announce("Second.", kind="user") is True

    def said() -> bool:
        kitchen._playout_until = 0.0
        return len(_lines(kitchen)) == 2

    await _until(said)
    assert "First." in _lines(kitchen)[0] and "Second." in _lines(kitchen)[1]


def _plugin_sees(monkeypatch, sess) -> None:
    monkeypatch.setattr(speech, "_active_sessions_provider", lambda: {"kitchen": sess})


async def _plugin_says() -> list[str]:
    return await speech.SpeechAPI("core").announce(None, "A message.")


def _held(app) -> list[str]:
    return [i["text"] for i in getattr(app.state, "held_announcements", {}).get("kitchen", [])]


async def test_a_plugin_is_told_a_room_on_a_call_was_not_reached(quiet, monkeypatch):
    app, kitchen, _office = await _in_a_call()
    _plugin_sees(monkeypatch, kitchen)
    assert messages._a_room_on_a_call()
    assert await _plugin_says() == []
    assert not _lines(kitchen) and not _held(app)
    await kitchen._end_dropin(ended_by="kitchen")


async def test_a_plugin_line_is_not_held_behind_what_a_call_held_back(quiet, monkeypatch):
    """The call is over, the room is still saying what it held."""
    app, kitchen, _office = await _in_a_call()
    _plugin_sees(monkeypatch, kitchen)
    await kitchen.announce("Dinner's at six.", kind="user")
    await kitchen._end_dropin(ended_by="kitchen")
    assert speech.room_on_call("kitchen")
    assert await _plugin_says() == []
    assert _held(app) == ["Dinner's at six."]


async def test_a_plugin_line_is_not_held_for_a_call_that_opens_while_it_is_made(quiet, monkeypatch):
    app = make_app()
    kitchen, office = _room(app, "kitchen"), _room(app, "office")
    _plugin_sees(monkeypatch, kitchen)
    tts = streaming.get_tts_client()

    class _CallOpens:
        async def synthesize(self, text, **kw):
            kitchen.dropin_peer = office
            return await tts.synthesize(text, **kw)

    monkeypatch.setattr(streaming, "get_tts_client", lambda: _CallOpens())
    assert await _plugin_says() == []
    assert kitchen.dropin_peer is office and not _lines(kitchen) and not _held(app)


async def test_server_notices_never_push_out_what_a_person_said(quiet, caplog):
    app, kitchen, _office = await _in_a_call()
    await kitchen.announce("Take your pills.", kind="user")
    for n in range(streaming.HELD_NOTICE_MAX + 2):
        await kitchen.announce(f"Notice {n}.")
    assert _held(app) == ["Take your pills.", "Notice 2.", "Notice 3.", "Notice 4."]
    assert "held announcement NOT said" in caplog.text and "Notice 0" not in caplog.text
    await kitchen._end_dropin(ended_by="kitchen")


async def test_a_routine_line_held_for_a_call_is_not_a_success(quiet):
    app, kitchen, _office = await _in_a_call()
    why = await runner._deliver(app, "kitchen", "Take your pills.")
    assert why.startswith("The kitchen is on a call. It will be said there")
    assert _held(app) == ["Take your pills."]
    await kitchen._end_dropin(ended_by="kitchen")


def _print_job(monkeypatch) -> tuple[dict, list[dict]]:
    """A failed voice job, id 7, and what was written back to it."""
    job = {"id": 7, "source": "voice", "room_id": "kitchen", "error": "Out of paper.",
           "announced": False}
    marked: list[dict] = []

    async def get_job(_id):
        return job

    async def update_job(_id, **kw):
        marked.append(kw)

    monkeypatch.setattr(print_jobs.store, "get_job", get_job)
    monkeypatch.setattr(print_jobs.store, "update_job", update_job)
    monkeypatch.setattr(print_jobs, "ANNOUNCE_CALL_RETRY_SEC", 0.02)
    return job, marked


async def test_a_print_failure_waits_for_the_call_and_is_marked_only_when_said(quiet, monkeypatch):
    app, kitchen, _office = await _in_a_call()
    _plugin_sees(monkeypatch, kitchen)
    _job, marked = _print_job(monkeypatch)
    await print_jobs.announce_failure(7)
    await print_jobs.announce_failure(7)   # the next tick: one wait, not two
    await asyncio.sleep(0.1)
    assert not marked and not _lines(kitchen) and len(print_jobs._retries) == 1
    await kitchen._end_dropin(ended_by="kitchen")

    def said() -> bool:
        kitchen._playout_until = 0.0
        return bool(marked)

    await _until(said)
    assert marked == [{"announced": True}] and len(_lines(kitchen)) == 1
    await _until(lambda: not print_jobs._saying)


async def test_a_print_failure_waits_for_a_room_that_is_speaking(quiet, monkeypatch):
    """Just after a hang-up: no call, but the room isn't free yet."""
    app = make_app()
    kitchen = _room(app, "kitchen")
    _plugin_sees(monkeypatch, kitchen)
    job, marked = _print_job(monkeypatch)
    kitchen._response_task = asyncio.create_task(asyncio.sleep(60))
    await print_jobs.announce_failure(7)
    await asyncio.sleep(0.1)
    assert not marked
    kitchen._response_task.cancel()
    await _until(lambda: bool(marked))
    assert len(_lines(kitchen)) == 1
    await _until(lambda: not print_jobs._saying)


async def test_stopping_the_server_logs_what_was_never_said(quiet, monkeypatch, caplog):
    app, kitchen, _office = await _in_a_call()
    _plugin_sees(monkeypatch, kitchen)
    _print_job(monkeypatch)
    await kitchen.announce("Dinner.", kind="user")
    await print_jobs.announce_failure(7)
    await streaming.drop_held_announcements(app)
    await print_jobs.cancel_retries()
    assert "NOT said (a person's" in caplog.text and "server stopping" in caplog.text
    assert "print-say-7 NOT said" in caplog.text
    assert not app.state.held_announcements and not print_jobs._saying
    await kitchen._end_dropin(ended_by="kitchen")


async def test_a_satellite_that_keeps_waking_cannot_keep_a_call_quiet(quiet, monkeypatch):
    monkeypatch.setattr(streaming, "WAKE_ACK_HOLD_SEC", 0.1)
    monkeypatch.setattr(streaming, "WAKE_ACK_BUDGET_SEC", 0.25)
    _app, holder, other, far = await _call_beside_a_second_satellite(monkeypatch)
    for _ in range(4):
        await other._on_control({"type": "wake_claim", "claim": 1})
        await asyncio.sleep(0.11)
    await other._on_control({"type": "wake_claim", "claim": 1})
    assert await _talk(holder, far)
    # The budget comes back once the window has passed.
    monkeypatch.setattr(streaming, "WAKE_ACK_WINDOW_SEC", 0.0)
    await asyncio.sleep(0.11)
    await other._on_control({"type": "wake_claim", "claim": 1})
    assert not await _talk(holder, far)
    await holder._end_dropin(ended_by="kitchen")


async def test_a_wake_that_opens_its_capture_spends_only_what_it_used(quiet, monkeypatch):
    _app, holder, other, _far = await _call_beside_a_second_satellite(monkeypatch)
    for _ in range(20):
        await other._on_control({"type": "wake_claim", "claim": 1})
        await other._on_control({"type": "utterance_start", "trigger": "wake_word", "claim": 1})
    assert sum(b - a for a, b, _who in other._wake_ack_holds()) < 1.0
    await holder._end_dropin(ended_by="kitchen")


async def test_a_hang_up_while_the_line_waits_stops_it(quiet):
    app = make_app()
    kitchen = _room(app, "kitchen")
    tries: list[str] = []
    hung = []

    async def busy(line, **_kw):
        tries.append(line)
        hung.append(True)
        return False

    kitchen.say_call_line = busy
    await kitchen._say_after_turn("The office didn't answer.", None, still=lambda: not hung)
    assert len(tries) == 1


async def test_a_room_that_must_hear_it_first_hears_it_over_the_call(quiet):
    _app, kitchen, _office = await _in_a_call()
    assert await kitchen.announce("Support is connecting.", kind="user", during_call=True) is None
    assert _lines(kitchen)
    await kitchen._end_dropin(ended_by="kitchen")


async def test_held_announcements_are_capped_and_go_stale(quiet, monkeypatch):
    app, kitchen, _office = await _in_a_call()
    for n in range(streaming.HELD_ANNOUNCE_MAX + 2):
        await kitchen.announce(f"Line {n}.", kind="user")
    queue = app.state.held_announcements["kitchen"]
    assert [i["text"] for i in queue][0] == "Line 2."
    assert len(queue) == streaming.HELD_ANNOUNCE_MAX
    monkeypatch.setattr(streaming, "HELD_ANNOUNCE_MAX_SEC", 0.0)
    await _until(lambda: not app.state.held_announcements)
    assert not _lines(kitchen)
    await kitchen._end_dropin(ended_by="kitchen")


async def test_the_one_who_announces_is_told_it_will_wait(quiet, monkeypatch):
    app, kitchen, _office = await _in_a_call()
    monkeypatch.setattr(intercom, "room_may_reach_other_rooms", lambda *_a: True)
    monkeypatch.setattr(intercom, "_resolve_target_rooms", lambda _p: ["kitchen"])
    monkeypatch.setattr(intercom._mpd, "_room_ports", {"kitchen": 1, "office": 2})
    handler = intercom.IntercomHandler()
    response = handler._build_response("kitchen", "dinner is ready", ctx_for("den", app))
    assert response.text == "The kitchen is busy right now. I'll say it there afterwards."
    assert response.announce_to_rooms == ["kitchen"]
    person = handler._to_person_now("kitchen", "Sam, dinner", "Sam", ctx_for("den", app))
    assert person.text == "Sam is busy right now. I'll say it afterwards."
    await kitchen._end_dropin(ended_by="kitchen")
    response = handler._build_response("kitchen", "dinner is ready", ctx_for("den", app))
    assert response.text == "Announcing in the kitchen."


# ─── An ask another caller replaced ──────────────────────────────────────


async def _replaced(monkeypatch, *, while_said: bool, hang_up: bool = False) -> list[str]:
    monkeypatch.setattr(streaming.settings, "dropin_ring_timeout_sec", 5.0, raising=False)
    app = make_app()
    kitchen, office = _room(app, "kitchen"), _room(app, "office")
    _restored(monkeypatch)
    gate = _Gate()
    _prompted(monkeypatch, gate if while_said else None)
    heard = _said(kitchen)
    ringing = asyncio.create_task(kitchen._prompt_target_for_dropin(office))
    if while_said:
        await asyncio.wait_for(gate.reached.wait(), 5)
    else:
        await ringing
        await asyncio.sleep(0.05)   # its watcher is running
    if hang_up:
        dropin_common.note_hang_up(app, "kitchen")
    dropin_common.note_ask(app, "office", "den")
    gate.go.set()
    await asyncio.wait_for(ringing, 5)
    started = time.monotonic()
    while not heard and time.monotonic() - started < 1.0:
        await asyncio.sleep(0.02)
    return heard


@pytest.mark.parametrize("while_said", [True, False])
async def test_a_replaced_ask_is_told_it_was_not_answered(quiet, monkeypatch, while_said):
    heard = await _replaced(monkeypatch, while_said=while_said)
    assert heard == ["The office didn't answer."]


@pytest.mark.parametrize("while_said", [True, False])
async def test_a_room_that_hung_up_hears_nothing(quiet, monkeypatch, while_said):
    assert await _replaced(monkeypatch, while_said=while_said, hang_up=True) == []
