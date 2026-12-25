"""A busy room never loses a timer, an alarm or a reminder
(StreamSession.make_way_for_alarm), on real sessions."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from domovoi import streaming
from domovoi import timer_delivery as td
from domovoi.config import settings
from domovoi.tests.test_announce_block import _TTS, _wav
from domovoi.tests.test_dropin import make_app
from domovoi.tests.test_timer_delivery import Ledger, due
from domovoi.tests.test_timer_during_calls import (  # noqa: F401 — `quiet`
    _room, _talk, _types, quiet,
)
from domovoi.timer_delivery import AnnounceNotStarted
from domovoi.tests.waiting import until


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


# ─── AM-1: nothing is interrupted on a device that would not say it ──────


@pytest.mark.parametrize("why", ["in_call", "unsupported"])
async def test_a_device_that_cannot_say_it_is_left_alone(quiet, monkeypatch, why) -> None:
    app = make_app()
    app.state.satellite_config = {}
    mine = _room(app, "office")
    await _capture(mine)
    mine._response_task = reply = asyncio.create_task(asyncio.Event().wait())
    if why == "in_call":
        mine.dropin_peer = object()
    else:
        monkeypatch.setattr(mine, "abilities", SimpleNamespace(allows=lambda _name: False))
    with pytest.raises(AnnounceNotStarted) as exc:
        await mine.make_way_for_alarm()
    assert exc.value.reason == why
    assert mine.utterance_active and not reply.done()
    reply.cancel()


# ─── AM-2: the dropped capture is ended, and the person is told ──────────


def _frames(sess) -> list[dict]:
    return [json.loads(t) for t in sess.ws.sent_text]


async def _dropped(app, room_id="office", **kw):
    sess = _room(app, room_id, **kw)
    sess._capture_control = True
    await _capture(sess)
    return sess


async def _alarm(sess, **kw) -> None:
    await sess.announce("Your timer is done.", defer_to_capture=True, kind="alarm", **kw)


async def test_the_satellite_is_told_to_stop_and_the_person_hears_why(
    quiet, monkeypatch,
) -> None:
    said: list[str] = []

    class _Says(_TTS):
        async def synthesize(self, text, *, engine=None, voice=None):
            said.append(text)
            return _wav(b"\x07\x00" * 160)

    monkeypatch.setattr(streaming, "get_tts_client", lambda: _Says())
    app = make_app()
    app.state.satellite_config = {}
    mine = await _dropped(app)
    assert await mine.make_way_for_alarm() is True
    assert {"type": "end_capture", "utt": 7} in _frames(mine)
    # Its stray apology and its utterance_end are not answered with speech.
    await _alarm(mine)
    assert said == ["Your timer is done.", streaming.ALARM_LOST_COMMAND_LINE]
    before = len(mine.ws.sent_text)
    await mine._on_control({"type": "utterance_end", "utt": 7})
    assert len(mine.ws.sent_text) == before  # nothing cuts into the alarm
    await mine._on_control({"type": "noisy_capture"})
    assert mine._response_task is None and len(mine.ws.sent_text) == before
    # Said once: the next alarm is just the alarm.
    said.clear()
    mine._playout_until = 0.0
    await _alarm(mine)
    assert said == ["Your timer is done."]


async def test_an_alarm_that_fails_still_ends_the_turn(quiet, monkeypatch) -> None:
    class _Down(_TTS):
        async def synthesize(self, text, *, engine=None, voice=None):
            raise RuntimeError("tts down")

    monkeypatch.setattr(streaming, "get_tts_client", lambda: _Down())
    app = make_app()
    app.state.satellite_config = {}
    mine = await _dropped(app)
    await mine.make_way_for_alarm()
    with pytest.raises(AnnounceNotStarted):
        await _alarm(mine)
    assert _types(mine)[-1] == "response_end"
    # The line about the command is still owed.
    assert mine._timer_owes_line


async def test_an_old_lost_command_is_not_brought_up_again(quiet) -> None:
    app = make_app()
    app.state.satellite_config = {}
    mine = await _dropped(app)
    await mine.make_way_for_alarm()
    mine._timer_took_at -= streaming.ALARM_LOST_LINE_KEEP_SEC + 1
    said: list[str] = []
    mine._send_announcement = _record(said)
    await _alarm(mine)
    assert said == ["Your timer is done."]


def _record(said: list[str]):
    async def send(text, sentences, *args, **kwargs) -> None:
        said.extend(sentences)

    return send


async def test_a_capture_that_had_gone_quiet_is_not_reported(quiet) -> None:
    app = make_app()
    app.state.satellite_config = {}
    mine = await _dropped(app)
    mine._last_audio_at -= 60.0
    await mine.make_way_for_alarm()
    assert not mine._timer_owes_line
    assert not any(f["type"] == "end_capture" for f in _frames(mine))


# ─── AM-3: in a call, the far end hears no more of the sentence ──────────


async def test_the_mic_is_muted_as_the_capture_is_dropped(quiet) -> None:
    app = make_app()
    app.state.satellite_config = {}
    mine, far = _room(app, "office"), _room(app, "kitchen")
    # Paired by hand: opening a real call writes its log row.
    mine.dropin_peer, far.dropin_peer = far, mine
    await _capture(mine)
    assert await mine.make_way_for_alarm(over_call=True) is True
    assert not await _talk(mine, far)
    await _alarm(mine, over_call=True)
    await asyncio.sleep(streaming.CALL_ALARM_TAIL_SEC + 0.05)
    # Still capturing (no end_capture here): still not for the far end.
    assert not await _talk(mine, far)
    await mine._on_control({"type": "utterance_end", "utt": 7})
    assert await _talk(mine, far)


# ─── AM-4: a hung TTS engine is not a stuck satellite ────────────────────


async def test_hung_speech_synthesis_fails_as_tts_and_closes_nothing(
    quiet, monkeypatch,
) -> None:
    class _Hung(_TTS):
        async def synthesize(self, text, *, engine=None, voice=None):
            await asyncio.Event().wait()

    monkeypatch.setattr(streaming, "get_tts_client", lambda: _Hung())
    monkeypatch.setattr(streaming, "ANNOUNCE_SYNTH_TIMEOUT_SEC", 0.3)
    monkeypatch.setattr(td, "ANNOUNCE_STUCK_SEC", 0.1)
    monkeypatch.setattr(td, "TTS_RETRY_SEC", 0.01)
    app = make_app()
    mine = _room(app, "office")
    ledger = Ledger(wall=td.utcnow)
    delivery = td.TimerDelivery(app, lambda: ledger, poll_sec=0.02)
    delivery.set_accepting()
    ledger.due.append(due(1, "office"))
    await delivery.tick()
    async with asyncio.timeout(10):
        while delivery._tasks:
            await asyncio.sleep(0.02)
    row = ledger.row(-1, "office")
    assert (row["outcome"], row["detail"]) == ("failed", "tts_failed")
    assert app.state.active_sessions["office"] is mine


# ─── AM-5: a spoiled clip is asked for again ─────────────────────────────


async def test_the_recording_ends_with_as_many_clips_as_were_asked(
    quiet, monkeypatch,
) -> None:
    monkeypatch.setattr(streaming, "WAKE_REASK_DELAY_SEC", 0.01)
    app = make_app()
    app.state.satellite_config = {}
    mine = _room(app, "office")
    saved: list[bytes] = []

    async def save(pcm: bytes) -> None:
        saved.append(pcm)

    monkeypatch.setattr(mine, "_save_wake_clip", save)
    mine.wake_recording = streaming.WakeRecordingState(
        wake_word_id=1, slug="hey", clip_seconds=2.0, target_count=3,
    )

    async def clip() -> None:
        await _capture(mine, "wake_clip")
        await mine._on_control({"type": "utterance_end"})

    def asked() -> list[int]:
        return [f["target_count"] for f in _frames(mine)
                if f["type"] == "start_wake_recording"]

    await clip()
    mine._alarm_over_recording_at = streaming.time.monotonic()
    await clip()                    # spoiled
    await clip()                    # spoiled: the satellite has sent all 3

    def no_ask_pending() -> bool:
        return not any(t.get_name().startswith("wake-reask") for t in streaming._ASK_WATCHERS)

    await until(no_ask_pending, "the ask for more clips")
    assert len(saved) == 1 and asked() == [2]
    mine._alarm_over_recording_at = 0.0
    await clip()
    await clip()
    await until(no_ask_pending, "any further ask")
    assert len(saved) == 3 and asked() == [2]
