"""Background transcripts and the speech pool (domovoi/background_speech.py).

A library video's transcript once shared the eight speech threads with voice
requests. Here the "decode" is a function that waits on an event, run the
way the speech clients run theirs (``executors.run("speech", ...)``).
"""

from __future__ import annotations

import asyncio
import threading
import time

import pytest

from domovoi import background_speech, executors, turn_watchdog
from domovoi.config import settings


@pytest.fixture
def gate():
    release = threading.Event()
    yield release
    release.set()
    deadline = time.monotonic() + 30
    while executors.running_ages("speech-background") and time.monotonic() < deadline:
        time.sleep(0.01)


def _decode(release: threading.Event, seen: list[str]):
    def sync() -> str:
        seen.append(threading.current_thread().name)
        release.wait(30)
        return "words"

    return lambda: executors.run("speech", sync)


async def test_a_background_transcript_takes_no_live_speech_thread(gate) -> None:
    seen: list[str] = []
    task = asyncio.ensure_future(background_speech.transcribe(b"a", _decode(gate, seen)))
    while not seen:
        await asyncio.sleep(0.01)
    assert seen[0].startswith("domovoi-speech-background")
    assert executors.running_ages("speech") == []
    # A live request is served beside it.
    name = await executors.run("speech", lambda: threading.current_thread().name)
    assert not name.startswith("domovoi-speech-background")
    gate.set()
    assert await task == "words"


async def test_cancelled_and_restarted_transcripts_never_pile_up(gate) -> None:
    seen: list[str] = []
    for _ in range(5):                        # a voice turn cancels each one
        task = asyncio.ensure_future(background_speech.transcribe(b"a", _decode(gate, seen)))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert len(seen) == 1 and len(executors.running_ages("speech-background")) == 1


async def test_a_decode_that_never_returns_is_given_up_and_not_sent_again(gate, monkeypatch) -> None:
    monkeypatch.setattr(background_speech, "CAP_SEC", 0.3)
    monkeypatch.setattr(background_speech, "_POLL_SEC", 0.05)
    seen: list[str] = []
    with pytest.raises(background_speech.SpeechTooSlow):
        await background_speech.transcribe(b"a", _decode(gate, seen))
    # The same piece again (its waiter may have been cancelled by a voice
    # turn before the cap): it is known to hang, and nothing is sent.
    with pytest.raises(background_speech.SpeechTooSlow):
        await background_speech.transcribe(b"a", _decode(gate, seen))
    assert background_speech.stuck()
    # Another piece: the engine is busy, which isn't that piece's fault.
    with pytest.raises(background_speech.SpeechBusyStuck):
        await background_speech.transcribe(b"b", _decode(gate, seen))
    assert len(seen) == 1


async def test_a_short_restart_setting_still_lets_the_wait_give_up_first(gate, monkeypatch) -> None:
    monkeypatch.setattr(settings, "voice_speech_restart_after_sec", 30.0)
    monkeypatch.setattr(executors, "_last_decode", None)
    turn_watchdog.reset()
    seen: list[str] = []
    task = asyncio.ensure_future(background_speech.transcribe(b"a", _decode(gate, seen)))
    while not seen:
        await asyncio.sleep(0.01)
    assert turn_watchdog.restart_reason(now=time.monotonic() + 100) is None
    assert turn_watchdog.restart_reason(now=time.monotonic() + background_speech.CAP_SEC + 90)
    gate.set()
    await task


async def test_a_chat_video_never_sends_a_hung_piece_again(monkeypatch) -> None:
    from domovoi.chat_video import runner as chat

    answers: list[object] = [background_speech.SpeechTooSlow()]

    class Brains:
        async def transcribe(self, pcm: bytes) -> str:
            raise answers.pop(0)

    async def nothing(*a, **k) -> None:
        return None

    monkeypatch.setattr(chat, "_save_progress", nothing)
    r = chat.Runner(brains=Brains())
    monkeypatch.setattr(r, "wait_for_quiet", nothing)
    job = type("Job", (), {"progress": {}})()
    assert await r._hear(job, 3, b"sound") is None
    assert job.progress["left_out"] == [3] and not answers
    # After a restart the job resumes with the same progress: not sent.
    assert await r._hear(job, 3, b"sound") is None


async def test_a_stuck_transcript_is_seen_by_health_and_the_restart_rule(gate, monkeypatch) -> None:
    monkeypatch.setattr(settings, "voice_speech_stuck_after_sec", 120.0)
    monkeypatch.setattr(settings, "voice_speech_restart_after_sec", 600.0)
    turn_watchdog.reset()
    monkeypatch.setattr(executors, "_last_decode", None)
    seen: list[str] = []
    task = asyncio.ensure_future(background_speech.transcribe(b"a", _decode(gate, seen)))
    while not seen:
        await asyncio.sleep(0.01)
    later = time.monotonic() + 700
    health = turn_watchdog.speech_health(now=later)
    assert (health["state"], health["stuck_workers"]) == ("stalled", 1)
    assert "background transcript" in (turn_watchdog.restart_reason(now=later) or "")
    assert turn_watchdog.restart_reason() is None      # not old yet
    # Voice identification finishing says nothing about the speech model.
    await executors.run("speech", lambda: None)
    assert turn_watchdog.restart_reason(now=later)
    # A decode just before the look: the model still answers, no restart.
    executors.note_decode(now=later - 10)
    assert turn_watchdog.restart_reason(now=later) is None
    # One that finished just after the stuck call began doesn't count for good.
    executors.note_decode(now=later - 650)
    assert turn_watchdog.restart_reason(now=later)
    gate.set()
    await task
