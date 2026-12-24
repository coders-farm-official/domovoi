"""What happens to an announcement held for a call after it is held: its
sender is told when it is never said, a routine's record follows it, a
timer that cuts it off as it starts doesn't lose it, and a room's
satellites share one mute budget."""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone

import pytest
from sqlalchemy import text

from domovoi import held_announcements, household_time, streaming
from domovoi.db.session import session_scope
from domovoi.printing import jobs as print_jobs
from domovoi.routines import actions, model, runner, store
from domovoi.tests.conftest import requires_db
from domovoi.tests.test_call_neighbour_audio import (  # noqa: F401
    _call_beside_a_second_satellite,
    _fast,
    _in_a_call,
    _lines,
)
from domovoi.tests.test_dropin_cancelled_turns import _until
from domovoi.tests.test_timer_during_calls import _room, _talk, quiet  # noqa: F401
from domovoi.tests.test_dropin import make_app

_SECRET = "Grandma's pills are in the blue drawer."


@pytest.fixture(autouse=True)
def _quick(monkeypatch):
    monkeypatch.setattr(held_announcements, "TELL_RETRY_SEC", 0.02)


async def _until_row(ref: str, **want) -> dict:
    row: dict = {}
    for _ in range(300):
        async with session_scope() as s:
            found = (await s.execute(
                text("SELECT * FROM held_announcements WHERE ref = :r"), {"r": ref})).mappings().first()
        row = dict(found) if found is not None else {}
        if row and all(row.get(k) == v for k, v in want.items()):
            return row
        await asyncio.sleep(0.02)
    raise AssertionError(f"row {ref}: {row}, wanted {want}")


async def _until_told(sess, sentence: str) -> None:
    def said() -> bool:
        sess._playout_until = 0.0
        return any(sentence in line for line in _lines(sess))

    await _until(said)


def _dash() -> held_announcements.Origin:
    return held_announcements.Origin("dashboard")


# ─── The sender is told ──────────────────────────────────────────────────


@requires_db
async def test_the_dashboard_learns_a_held_line_was_never_said_and_no_words_are_kept(
    quiet, db_session, monkeypatch,
):
    app, kitchen, _office = await _in_a_call()
    origin = _dash()
    assert await kitchen.announce(_SECRET, kind="user", origin=origin) is True
    ref = origin.records[0].ref
    await _until_row(ref, outcome=None)
    assert (await held_announcements.status([ref]))[0]["state"] == "waiting"
    monkeypatch.setattr(streaming, "HELD_ANNOUNCE_MAX_SEC", 0.0)
    row = await _until_row(ref, outcome="dropped", reason="call_too_long")
    assert not any(_SECRET in str(v) or "pills" in str(v) for v in row.values())
    got = (await held_announcements.status([ref, "nope"]))
    assert got[0]["state"] == "not_said"
    assert got[0]["notice"] == "Your announcement for the kitchen wasn't said: the call ran too long."
    assert got[1] == {"ref": "nope", "room_id": None, "state": "unknown", "notice": None}
    await kitchen._end_dropin(ended_by="kitchen")


@requires_db
async def test_a_held_line_that_is_said_is_recorded_as_said(quiet, db_session):
    app, kitchen, _office = await _in_a_call()
    origin = _dash()
    await kitchen.announce("Dinner.", kind="user", origin=origin)
    await kitchen._end_dropin(ended_by="kitchen")

    def said() -> bool:
        kitchen._playout_until = 0.0
        return bool(_lines(kitchen))

    await _until(said)
    await _until_row(origin.records[0].ref, outcome="said")
    assert (await held_announcements.status([origin.records[0].ref]))[0]["notice"] is None


@requires_db
async def test_a_line_pushed_out_of_a_full_queue_is_told_to_the_room_that_asked(quiet, db_session):
    app, kitchen, _office = await _in_a_call()
    den = _room(app, "den")
    origin = held_announcements.Origin("voice", ask_room="den")
    await kitchen.announce("First.", kind="user", origin=origin)
    for n in range(streaming.HELD_ANNOUNCE_MAX):
        await kitchen.announce(f"Line {n}.", kind="user")
    await _until_told(den, "Your message for the kitchen wasn't said: too many messages were waiting.")
    await _until_row(origin.records[0].ref, outcome="dropped", reason="too_many")
    for _ in range(100):
        if (await _until_row(origin.records[0].ref))["told_at"] is not None:
            break
        await asyncio.sleep(0.02)
    assert (await _until_row(origin.records[0].ref))["told_at"] is not None
    await kitchen._end_dropin(ended_by="kitchen")


@requires_db
async def test_a_restart_tells_the_room_and_the_chat_that_asked(quiet, db_session):
    app = make_app()
    den = _room(app, "den")
    async with session_scope() as s:
        thread = (await s.execute(text("INSERT INTO chat_threads (title) VALUES ('t') RETURNING id"))).scalar_one()
    voice = held_announcements.Origin("voice", ask_room="den")
    chat = held_announcements.Origin("chat", ask_room="phone-1", thread_id=thread)
    dash = _dash()
    records = [held_announcements.open_record(o, "kitchen", 1800) for o in (voice, chat, dash)]
    for r in records:
        await r.saved
    # The server comes back.
    await held_announcements.close_open(app)
    sentence = "Your message for the kitchen wasn't said: Domovoi restarted."
    await _until_told(den, sentence)
    for _ in range(100):
        async with session_scope() as s:
            said = (await s.execute(text(
                "SELECT role, content FROM chat_messages WHERE thread_id = :t"), {"t": thread})).all()
        if said:
            break
        await asyncio.sleep(0.02)
    assert [tuple(r) for r in said] == [("assistant", sentence)]
    assert (await held_announcements.status([dash.records[0].ref]))[0]["notice"] == (
        "Your announcement for the kitchen wasn't said: Domovoi restarted.")


# ─── A routine's record follows its line ─────────────────────────────────


async def _routine_in_a_call():
    app, kitchen, office = await _in_a_call()
    raw = {"phrases": [], "room": "kitchen", "schedules": [], "conditions": [], "actions": [
        {"type": "announce", "room": "kitchen", "args": {"text": "Take your pills."},
         "when": [], "stop_on_fail": False}]}
    definition = model.check_definition(raw, action_specs=actions.action_specs())
    row = await store.create("Pills", True, definition, now=household_time.utc_now())
    out = await runner.run(row, app=app, trigger="button")
    assert out.result == "failed" and "on a call" in out.detail
    return app, kitchen, row


@requires_db
async def test_a_routine_record_is_updated_when_its_held_line_is_said(quiet, db_session):
    app, kitchen, row = await _routine_in_a_call()
    await kitchen._end_dropin(ended_by="kitchen")

    def said() -> bool:
        kitchen._playout_until = 0.0
        return bool(_lines(kitchen))

    await _until(said)
    for _ in range(200):
        run = (await store.runs(row["id"]))[0]
        if run["result"] == "ok":
            break
        await asyncio.sleep(0.02)
    assert run["result"] == "ok" and run["steps"][0]["status"] == "ok"
    assert run["steps"][0]["detail"].endswith("Said in the kitchen after the call.")
    assert (await store.get(row["id"]))["last_result"] == "ok"


@requires_db
async def test_a_routine_record_says_why_its_held_line_was_dropped(quiet, db_session, monkeypatch):
    app, kitchen, row = await _routine_in_a_call()
    monkeypatch.setattr(streaming, "HELD_ANNOUNCE_MAX_SEC", 0.0)
    for _ in range(200):
        run = (await store.runs(row["id"]))[0]
        if "Not said" in (run["detail"] or ""):
            break
        await asyncio.sleep(0.02)
    assert run["result"] == "failed"
    assert run["steps"][0]["detail"].endswith("Not said in the kitchen: the call ran too long.")
    await kitchen._end_dropin(ended_by="kitchen")


# ─── A timer cuts a held line off as it starts ───────────────────────────


async def _held_line_cut(monkeypatch, cut) -> tuple:
    """A two-sentence line held for a call, then ``cut`` while its second
    sentence is still being made."""
    app, kitchen, _office = await _in_a_call()
    second, go = asyncio.Event(), asyncio.Event()
    real = kitchen._synth_for_announce
    blocked: list[bool] = []

    async def synth(tts, sentence, engine, voice):
        if sentence.startswith("Second") and not blocked:
            blocked.append(True)
            second.set()
            await go.wait()
        return await real(tts, sentence, engine, voice)

    monkeypatch.setattr(kitchen, "_synth_for_announce", synth)
    await kitchen.announce("First part. Second part.", kind="user")
    await kitchen._end_dropin(ended_by="kitchen")
    for _ in range(300):
        kitchen._playout_until = 0.0
        if second.is_set():
            break
        await asyncio.sleep(0.02)
    assert second.is_set()
    await cut(kitchen)
    go.set()

    def done() -> bool:
        kitchen._playout_until = 0.0
        return not app.state.held_announcements

    await _until(done)
    return app, kitchen


async def test_a_line_a_timer_cuts_as_it_starts_is_said_again(quiet, monkeypatch):
    async def timer(sess):
        assert await sess.make_way_for_alarm()

    _app, kitchen = await _held_line_cut(monkeypatch, timer)
    assert len(_lines(kitchen)) == 2


async def test_a_line_that_had_played_is_not_said_twice(quiet, monkeypatch):
    monkeypatch.setattr(streaming, "HELD_BARELY_HEARD_SEC", 0.0)

    async def timer(sess):
        assert await sess.make_way_for_alarm()

    _app, kitchen = await _held_line_cut(monkeypatch, timer)
    assert len(_lines(kitchen)) == 1


async def test_a_person_talking_over_a_held_line_has_heard_it(quiet, monkeypatch):
    async def talk(sess):
        sess._cut_announcement()

    _app, kitchen = await _held_line_cut(monkeypatch, talk)
    assert len(_lines(kitchen)) == 1


# ─── One mute budget for a room, per call ────────────────────────────────


async def test_a_rooms_satellites_share_one_mute_budget_and_a_new_call_has_its_own(quiet, monkeypatch):
    monkeypatch.setattr(streaming, "WAKE_ACK_HOLD_SEC", 0.1)
    monkeypatch.setattr(streaming, "WAKE_ACK_BUDGET_SEC", 0.25)
    app, holder, other, far = await _call_beside_a_second_satellite(monkeypatch)
    third = _room(app, "kitchen", "kitchen3", speaker=False)
    third.abilities, third.mic_enabled = other.abilities, True
    app.state.active_satellites["kitchen3"] = third
    for sat in (other, third, other, third):
        await sat._on_control({"type": "wake_claim", "claim": 1})
        await asyncio.sleep(0.11)
    await third._on_control({"type": "wake_claim", "claim": 1})
    assert await _talk(holder, far)
    assert sum(b - a for a, b, _who in third._wake_ack_holds()) <= 0.2501
    # The next call.
    await holder._end_dropin(ended_by="kitchen")
    await holder._begin_dropin(far)
    holder._dropin_awaiting_ready = far._dropin_awaiting_ready = False
    await third._on_control({"type": "wake_claim", "claim": 1})
    assert not await _talk(holder, far)
    await holder._end_dropin(ended_by="kitchen")


async def test_a_capture_does_not_refund_another_satellites_sound(quiet, monkeypatch):
    app, holder, other, far = await _call_beside_a_second_satellite(monkeypatch)
    third = _room(app, "kitchen", "kitchen3", speaker=False)
    third.abilities, third.mic_enabled = other.abilities, True
    app.state.active_satellites["kitchen3"] = third
    await other._on_control({"type": "wake_claim", "claim": 1})
    await third._on_control({"type": "wake_claim", "claim": 1})
    await third._on_control({"type": "utterance_start", "trigger": "wake_word", "claim": 1})
    spans = third._wake_ack_holds()
    assert spans[-1][1] == pytest.approx(other._wake_ack_until)
    await holder._end_dropin(ended_by="kitchen")


# ─── Print failures waiting when the server stopped ──────────────────────


async def test_a_print_failure_still_unsaid_is_tried_again_after_a_restart(quiet, monkeypatch):
    now = datetime.now(timezone.utc)
    job = {"id": 9, "source": "voice", "room_id": "kitchen", "error": "Out of paper.",
           "announced": False, "created_at": now, "finished_at": now}
    tried: list[float] = []

    async def unsaid(window, within):
        return [job]

    async def wait(j, secs):
        tried.append(secs)
        print_jobs._saying.discard(j["id"])

    monkeypatch.setattr(print_jobs.store, "unsaid_voice_failures", unsaid)
    monkeypatch.setattr(print_jobs, "_say_failure_after_call", wait)
    await print_jobs.resume_failure_notices()
    await _until(lambda: bool(tried))
    assert 0 < tried[0] <= print_jobs.ANNOUNCE_CALL_WAIT_SEC


@requires_db
async def test_the_boot_read_finds_only_fresh_unsaid_voice_failures(db_session):
    async with session_scope() as s:
        for title, extra in (("fresh", "now()"), ("old", "now() - interval '2 hours'")):
            await s.execute(text(
                "INSERT INTO print_jobs (title, who, device_key, source, room_id, state, error, "
                f"created_at, finished_at) VALUES (:t, 'w', 'k', 'voice', 'kitchen', 'failed', 'x', {extra}, {extra})"),
                {"t": title})
    got = await print_jobs.store.unsaid_voice_failures(1800, 600)
    assert [j["title"] for j in got] == ["fresh"]


def test_a_run_whose_held_line_was_said_still_says_it_stopped():
    steps = [{"n": 1, "status": "ok"}, {"n": 2, "status": "not_run"}]
    assert runner.summarise(steps) == ("partial", "The routine stopped before its last steps ran.")
