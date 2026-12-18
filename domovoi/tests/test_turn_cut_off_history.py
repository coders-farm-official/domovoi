"""TURN-28 (1.6.0): a voice turn cut off before its answer still leaves a
history row, with a plain reason.

The voice test board's case: the core paused mid-turn (a suspended
process), the satellite gave up waiting, reconnected or spoke again, and the
lost turn left no row at all, because it was cancelled before its
transcript's row existed. Now a turn cancelled before it was heard leaves an
"unheard" row, one cancelled after leaves "no answer", and the reason says
whether the room's connection had closed (``disconnected``) or the turn was
talked over (``interrupted``). Drives ``StreamSession._process_utterance``
with a fake socket and the real database, as test_turn_watchdog does.
"""

from __future__ import annotations

import asyncio

import pytest

from domovoi import streaming, turn_history
from domovoi.config import settings
from domovoi.streaming import StreamSession
from domovoi.tests.conftest import requires_db
from domovoi.tests.test_turn_watchdog import (
    PCM_1S,
    _drain_history_writes,
    _FakeWS,
    _HungWhisper,
    _rows,
    _Whisper,
    no_identify,  # noqa: F401 — fixture
)


@pytest.fixture
def long_limits(monkeypatch):
    """Limits far beyond the test: only the cancel ends the turn."""
    monkeypatch.setattr(settings, "voice_stt_timeout_min_sec", 30.0)
    monkeypatch.setattr(settings, "voice_stt_timeout_max_sec", 30.0)
    monkeypatch.setattr(settings, "voice_reply_timeout_sec", 30.0)


async def _cut_off_while_hearing(room: str, *, trigger: str, closed: bool, monkeypatch) -> list[dict]:
    whisper = _HungWhisper()
    monkeypatch.setattr(streaming, "get_whisper_client", lambda: whisper)
    sess = StreamSession(_FakeWS(), room)  # type: ignore[arg-type]
    task = asyncio.create_task(sess._process_utterance(PCM_1S * 3, trigger=trigger))
    await asyncio.wait_for(whisper.started.wait(), 5)
    if closed:
        # What the receive loop's end does: the socket is gone, then the
        # turn in flight is cancelled.
        sess._socket_closed = True
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    await _drain_history_writes()
    return await _rows(room)


@requires_db
@pytest.mark.asyncio
async def test_a_turn_lost_with_its_connection_before_it_was_heard_leaves_a_row(
    monkeypatch, long_limits, db_session,
) -> None:
    rows = await _cut_off_while_hearing("cut-office", trigger="wake_word", closed=True, monkeypatch=monkeypatch)
    assert [(r["turn_status"], r["no_answer_reason"], r["user_text"], r["audio_ms"]) for r in rows] == [
        ("unheard", "disconnected", "", 3000),
    ]


@requires_db
@pytest.mark.asyncio
async def test_a_turn_talked_over_before_it_was_heard_says_interrupted(
    monkeypatch, long_limits, db_session,
) -> None:
    rows = await _cut_off_while_hearing("cut-den", trigger="wake_word", closed=False, monkeypatch=monkeypatch)
    assert [(r["turn_status"], r["no_answer_reason"]) for r in rows] == [("unheard", "interrupted")]


@requires_db
@pytest.mark.asyncio
async def test_a_barge_in_capture_cut_off_before_it_was_heard_leaves_none(
    monkeypatch, long_limits, db_session,
) -> None:
    """As a stalled one doesn't: the turn it talked over has its row."""
    assert await _cut_off_while_hearing("cut-hall", trigger="barge_in", closed=True, monkeypatch=monkeypatch) == []


@requires_db
@pytest.mark.asyncio
async def test_a_turn_lost_with_its_connection_after_it_was_heard_says_disconnected(
    monkeypatch, long_limits, no_identify, db_session,  # noqa: F811 — fixtures
) -> None:
    monkeypatch.setattr(streaming, "get_whisper_client", lambda: _Whisper("what time is it"))
    in_route = asyncio.Event()

    async def _route(intent, ctx, session):
        in_route.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(streaming, "route", _route)
    sess = StreamSession(_FakeWS(), "cut-porch")  # type: ignore[arg-type]
    task = asyncio.create_task(sess._process_utterance(PCM_1S, trigger="wake_word"))
    await asyncio.wait_for(in_route.wait(), 5)
    sess._socket_closed = True
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    await _drain_history_writes()
    rows = await _rows("cut-porch")
    assert [(r["turn_status"], r["no_answer_reason"], r["user_text"]) for r in rows] == [
        ("no_answer", "disconnected", "what time is it"),
    ]


@requires_db
@pytest.mark.asyncio
async def test_a_turn_cut_off_between_its_transcript_and_its_row_keeps_what_was_said(
    monkeypatch, long_limits, db_session,
) -> None:
    """Cancelled after the transcript was cleaned, before the pending row
    was started (the long-capture screen): the words are kept."""
    monkeypatch.setattr(streaming, "get_whisper_client", lambda: _Whisper("play some jazz"))
    screening = asyncio.Event()

    async def _screen(self, transcript, **kw):
        screening.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(StreamSession, "_screen_overheard", _screen)
    sess = StreamSession(_FakeWS(), "cut-attic")  # type: ignore[arg-type]
    task = asyncio.create_task(sess._process_utterance(PCM_1S, trigger="wake_word"))
    await asyncio.wait_for(screening.wait(), 5)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    await _drain_history_writes()
    for _ in range(50):  # the row's own write task (start_entry), then its close
        rows = await _rows("cut-attic")
        if rows and rows[0]["turn_status"] != "pending":
            break
        await asyncio.sleep(0.02)
    assert [(r["turn_status"], r["no_answer_reason"], r["user_text"]) for r in rows] == [
        ("no_answer", "interrupted", "play some jazz"),
    ]


def test_the_receive_loop_marks_the_socket_closed_before_it_cancels_the_turn() -> None:
    """The order the reason depends on (streaming.py, the receive loop's
    finally): the mark, then the cancel."""
    import inspect

    src = inspect.getsource(StreamSession)
    mark = src.index("self._socket_closed = True")
    cancel = src.index("self._response_task.cancel()", mark)
    assert cancel - mark < 600
    assert turn_history.DISCONNECTED in turn_history.REASONS
