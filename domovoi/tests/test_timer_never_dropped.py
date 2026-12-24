"""A busy room never loses a timer, an alarm or a reminder
(StreamSession.make_way_for_alarm), on real sessions."""

from __future__ import annotations

import asyncio

from domovoi import streaming
from domovoi import timer_delivery as td
from domovoi.config import settings
from domovoi.tests.test_dropin import make_app
from domovoi.tests.test_timer_delivery import Ledger, due
from domovoi.tests.test_timer_during_calls import (  # noqa: F401 — `quiet`
    _room, _types, quiet,
)


async def _capture(sess, trigger: str = "wake_word") -> None:
    await sess._on_control({"type": "utterance_start", "trigger": trigger, "utt": 7})
    await sess._on_audio(b"\x55\x10" * 320)


async def test_an_open_capture_is_thrown_away_and_never_transcribed(quiet) -> None:
    app = make_app()
    app.state.satellite_config = {}
    mine = _room(app, "office")
    await _capture(mine)
    assert mine._capturing(streaming.time.monotonic())

    assert await mine.make_way_for_alarm() is True
    assert not mine.utterance_active and not mine.audio_buf
    await mine._on_control({"type": "utterance_end", "utt": 7})
    assert mine._response_task is None

    await mine.announce("Your timer is done.", defer_to_capture=True, kind="alarm")
    assert "response_start" in _types(mine)


async def test_a_reply_in_progress_is_stopped(quiet) -> None:
    app = make_app()
    mine = _room(app, "office")
    mine._response_task = reply = asyncio.create_task(asyncio.Event().wait())
    assert await mine.make_way_for_alarm() is True
    assert reply.cancelled()
    await mine.announce("Your timer is done.", defer_to_capture=True, kind="alarm")


async def test_a_reply_that_will_not_stop_reads_as_stuck(quiet, monkeypatch) -> None:
    monkeypatch.setattr(streaming, "ALARM_CANCEL_WAIT_SEC", 0.05)
    app = make_app()
    mine = _room(app, "office")
    release = asyncio.Event()

    async def stubborn() -> None:
        while not release.is_set():
            try:
                await release.wait()
            except asyncio.CancelledError:
                pass

    mine._response_task = reply = asyncio.create_task(stubborn())
    await asyncio.sleep(0)
    assert await mine.make_way_for_alarm() is False
    release.set()
    await reply


async def test_a_recording_goes_on_without_the_clip_the_line_landed_in(
    quiet, monkeypatch,
) -> None:
    app = make_app()
    mine = _room(app, "office")
    saved: list[bytes] = []

    async def save(pcm: bytes) -> None:
        saved.append(pcm)

    monkeypatch.setattr(mine, "_save_wake_clip", save)
    mine.wake_recording = streaming.WakeRecordingState(
        wake_word_id=1, slug="hey", clip_seconds=2.0, target_count=30,
    )

    async def clip() -> None:
        await _capture(mine, "wake_clip")
        await mine._on_control({"type": "utterance_end"})

    await clip()
    assert len(saved) == 1
    assert await mine.make_way_for_alarm() is True
    await mine.announce("Your timer is done.", defer_to_capture=True, kind="alarm")
    assert "response_start" in _types(mine)
    await clip()
    assert len(saved) == 1
    assert mine.wake_recording is not None
    # Once the line and a clip's length are behind it, clips are kept again.
    mine._alarm_over_recording_at -= 60.0
    mine._playout_until = streaming.time.monotonic() - 60.0
    await clip()
    assert len(saved) == 2


async def test_a_delivery_reaches_a_room_that_stays_recording(quiet, monkeypatch) -> None:
    monkeypatch.setattr(td, "INTERRUPT_GRACE_SEC", 0.1)
    monkeypatch.setattr(settings, "timer_announce_max_wait_sec", 0.3)
    app = make_app()
    mine = _room(app, "office")
    mine.wake_recording = streaming.WakeRecordingState(
        wake_word_id=1, slug="hey", clip_seconds=2.0, target_count=30,
    )
    ledger = Ledger(wall=td.utcnow)
    delivery = td.TimerDelivery(app, lambda: ledger, poll_sec=0.02)
    delivery.set_accepting()
    ledger.due.append(due(1, "office"))
    await delivery.tick()
    async with asyncio.timeout(10):
        while delivery._tasks:
            await asyncio.sleep(0.02)
    row = ledger.row(-1, "office")
    assert (row["outcome"], row["detail"]) == ("spoken", "forced_over:recording")
