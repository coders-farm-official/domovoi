"""The reply guarantee: every ``response_start`` is followed by exactly one
``response_end``, however the reply ends (domovoi/streaming.py
``_reply_scope``, ``_reply_beat``).

A room device whose speaker is told a reply started and never that it ended
stays "speaking", and on a phone or a satellite without barge-in ignores its
wake word. Each test breaks one stage and reads the frames on the socket.
"""

from __future__ import annotations

import asyncio
import io
import json
import types
import wave
from uuid import uuid4

import pytest

from domovoi import quiet_hours, streaming
from domovoi.models import Response
from domovoi.streaming import StreamSession
from domovoi.tests.conftest import requires_db


class _WS:
    def __init__(self) -> None:
        self.app = types.SimpleNamespace(state=types.SimpleNamespace(
            satellite_voice={}, wifi_status={}, satellite_volume={},
            greeting_phrases=[], probe=types.SimpleNamespace(online=True),
            resumable_music={},
        ))
        self.frames: list[dict] = []
        self.audio = 0
        self.fail_audio_after: int | None = None

    async def send_text(self, data: str) -> None:
        self.frames.append(json.loads(data))

    async def send_bytes(self, data: bytes) -> None:
        if self.fail_audio_after is not None and self.audio >= self.fail_audio_after:
            raise RuntimeError("send failed")
        self.audio += 1

    def of(self, kind: str) -> list[dict]:
        return [f for f in self.frames if f.get("type") == kind]

    def replies(self) -> list[str]:
        return [f["type"] for f in self.frames
                if f.get("type") in ("response_start", "response_end")]


def _wav(seconds: float = 0.2, rate: int = 16_000) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(seconds * rate))
    return out.getvalue()


class _TTS:
    """Speaks ``ok`` sentences, then fails (or never returns)."""

    def __init__(self, ok: int = 99, then: str = "raise") -> None:
        self.ok, self.then, self.calls = ok, then, 0
        self.stuck = asyncio.Event()

    async def synthesize(self, text: str, **kw) -> bytes:
        self.calls += 1
        if self.calls > self.ok:
            if self.then == "hang":
                self.stuck.set()
                await asyncio.Event().wait()
            raise RuntimeError("the voice failed")
        return _wav()


THREE = "First sentence here. Second sentence here. Third sentence here."


def _session(ws: _WS, room: str = "re-room") -> StreamSession:
    return StreamSession(ws, room)  # type: ignore[arg-type]


def _use(monkeypatch, tts: _TTS) -> None:
    monkeypatch.setattr(streaming, "get_tts_client", lambda: tts)

    async def _voice(*a, **kw):
        return None, None

    monkeypatch.setattr(streaming, "resolve_voice", _voice)

    async def _not_quiet(*a, **kw):
        return False

    monkeypatch.setattr(quiet_hours, "holds_back", _not_quiet)


def _ended_once(ws: _WS, *, interrupted: bool | None = None) -> None:
    assert ws.replies() == ["response_start", "response_end"], ws.frames
    if interrupted is not None:
        assert ws.of("response_end")[0]["interrupted"] is interrupted


# ── the whole turn, broken at each stage ──────────────────────────────


class _Whisper:
    async def transcribe(self, pcm: bytes) -> str:
        return "tell me three things"


def _turn(monkeypatch, tts: _TTS):
    """A turn whose router answers three sentences."""
    _use(monkeypatch, tts)
    monkeypatch.setattr(streaming, "get_whisper_client", _Whisper)

    async def _route(intent, ctx, session):
        return Response(text=THREE, session_id=uuid4(), matched_handler="x", matched_path="fast")

    async def _identify(*a, **kw):
        return None

    from domovoi import voice_identifier

    monkeypatch.setattr(streaming, "route", _route)
    monkeypatch.setattr(voice_identifier, "identify", _identify)


PCM = b"\x00" * 32_000


@requires_db
async def test_a_voice_that_fails_on_a_later_sentence_still_ends_the_reply(
    monkeypatch, db_session,
) -> None:
    _turn(monkeypatch, _TTS(ok=1))
    ws = _WS()
    await asyncio.wait_for(_session(ws)._process_utterance(PCM, trigger="wake_word"), 20)
    _ended_once(ws, interrupted=True)


@requires_db
async def test_audio_that_cannot_be_sent_still_ends_the_reply(monkeypatch, db_session) -> None:
    _turn(monkeypatch, _TTS())
    ws = _WS()
    ws.fail_audio_after = 1
    await asyncio.wait_for(_session(ws)._process_utterance(PCM, trigger="wake_word"), 20)
    assert ws.replies() == ["response_start", "response_end"], ws.frames


@requires_db
@pytest.mark.parametrize("cancels", [1, 2])
async def test_a_turn_cancelled_mid_reply_ends_it_once(monkeypatch, db_session, cancels) -> None:
    """A barge-in, then the next capture's utterance_start: two cancels."""
    tts = _TTS(ok=1, then="hang")
    _turn(monkeypatch, tts)
    ws = _WS()
    task = asyncio.create_task(_session(ws)._process_utterance(PCM, trigger="wake_word"))
    await asyncio.wait_for(tts.stuck.wait(), 20)
    assert ws.replies() == ["response_start"]
    for _ in range(cancels):
        task.cancel()
        await asyncio.sleep(0)
    await asyncio.gather(task, return_exceptions=True)
    await asyncio.sleep(0.05)
    _ended_once(ws, interrupted=True)


@requires_db
async def test_a_reply_that_stalls_for_good_is_ended(monkeypatch, db_session) -> None:
    """A voice that never comes back after the first sentence: nothing
    raises, so the reply's own beat gives it up."""
    monkeypatch.setattr(streaming, "REPLY_BEAT_SEC", 0.05)
    monkeypatch.setattr(streaming, "reply_stall_sec", lambda: 0.5)
    tts = _TTS(ok=1, then="hang")
    _turn(monkeypatch, tts)
    ws = _WS()
    sess = _session(ws)
    # As the receive loop holds it: the turn the beat may cancel.
    sess._response_task = asyncio.create_task(sess._process_utterance(PCM, trigger="wake_word"))
    await asyncio.wait_for(asyncio.wait({sess._response_task}), 20)
    _ended_once(ws, interrupted=True)
    assert ws.of("reply_beat")


# ── the beat ──────────────────────────────────────────────────────────


async def test_the_beat_runs_only_while_a_reply_is_open(monkeypatch) -> None:
    monkeypatch.setattr(streaming, "REPLY_BEAT_SEC", 0.05)
    ws = _WS()
    sess = _session(ws)
    await sess._safe_send_text({"type": "response_start", "audio_sample_rate": 16_000})
    await asyncio.sleep(0.2)
    assert len(ws.of("reply_beat")) >= 2
    await sess._safe_send_text({"type": "response_end"})
    sent = len(ws.of("reply_beat"))
    await asyncio.sleep(0.2)
    assert len(ws.of("reply_beat")) == sent


async def test_a_reply_left_open_by_a_finished_task_is_ended(monkeypatch) -> None:
    """The backstop for a path without a scope of its own."""
    monkeypatch.setattr(streaming, "REPLY_BEAT_SEC", 0.05)
    ws = _WS()
    sess = _session(ws)
    await asyncio.create_task(sess._safe_send_text({"type": "response_start"}))
    await asyncio.sleep(0.2)
    _ended_once(ws, interrupted=True)


async def test_a_line_from_a_childs_task_stays_open_while_the_turn_runs(monkeypatch) -> None:
    monkeypatch.setattr(streaming, "REPLY_BEAT_SEC", 0.05)
    ws = _WS()
    sess = _session(ws)
    done = asyncio.Event()
    sess._response_task = asyncio.create_task(done.wait())
    await asyncio.create_task(sess._safe_send_text({"type": "response_start"}))
    await asyncio.sleep(0.2)
    assert ws.replies() == ["response_start"]
    done.set()
    await asyncio.sleep(0.2)
    _ended_once(ws, interrupted=True)


async def test_the_scope_leaves_another_tasks_reply_alone() -> None:
    ws = _WS()
    sess = _session(ws)
    await sess._safe_send_text({"type": "response_start"})

    async def _other() -> None:
        async with sess._reply_scope():
            pass

    await asyncio.create_task(_other())
    assert ws.replies() == ["response_start"]
    await sess._safe_send_text({"type": "response_end"})


# ── the replies that are not a turn ───────────────────────────────────


@pytest.mark.parametrize("path", ["announce", "prompt", "system"])
async def test_an_out_of_turn_reply_that_fails_part_way_ends_once(monkeypatch, path) -> None:
    ws = _WS()
    sess = _session(ws)
    if path == "prompt":
        _use(monkeypatch, _TTS(ok=1))
        with pytest.raises(RuntimeError):
            await sess.prompt_dropin("Can the office drop in? Say yes or no.")
    elif path == "announce":
        # The audio send dies after the first chunk.
        _use(monkeypatch, _TTS())
        ws.fail_audio_after = 1
        with pytest.raises(Exception):
            await sess.announce(THREE)
    else:
        _use(monkeypatch, _TTS())
        ws.fail_audio_after = 1
        async with sess._reply_scope():
            await sess._speak_system_line(THREE, matched_handler="noisy_capture")
    assert ws.replies() == ["response_start", "response_end"], ws.frames


@pytest.mark.parametrize("path", ["announce", "prompt", "noisy"])
async def test_an_out_of_turn_reply_cancelled_part_way_ends_once(monkeypatch, path) -> None:
    ws = _WS()
    sess = _session(ws)
    gate = asyncio.Event()
    first = ws.send_bytes

    async def _stick(data: bytes) -> None:
        await first(data)
        gate.set()
        await asyncio.Event().wait()

    ws.send_bytes = _stick  # type: ignore[method-assign]
    _use(monkeypatch, _TTS())
    if path == "announce":
        task = asyncio.create_task(sess.announce(THREE))
    elif path == "prompt":
        task = asyncio.create_task(sess.prompt_dropin(THREE))
    else:
        task = asyncio.create_task(sess._respond_noisy_capture())
    await asyncio.wait_for(gate.wait(), 10)
    if path == "announce":
        sess._cut_announcement()
    else:
        task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    await asyncio.sleep(0.05)
    _ended_once(ws, interrupted=True)


async def test_a_call_line_cancelled_part_way_ends_once(monkeypatch) -> None:
    ws = _WS()
    sess = _session(ws)
    gate = asyncio.Event()

    async def _stick(data: bytes) -> None:
        gate.set()
        await asyncio.Event().wait()

    ws.send_bytes = _stick  # type: ignore[method-assign]
    _use(monkeypatch, _TTS())
    task = asyncio.create_task(sess.say_call_line("Mom didn't answer."))
    await asyncio.wait_for(gate.wait(), 10)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    await asyncio.sleep(0.05)
    _ended_once(ws, interrupted=True)


async def test_a_whole_announcement_ends_once_and_uninterrupted(monkeypatch) -> None:
    ws = _WS()
    _use(monkeypatch, _TTS())
    await _session(ws).announce(THREE)
    _ended_once(ws, interrupted=False)
