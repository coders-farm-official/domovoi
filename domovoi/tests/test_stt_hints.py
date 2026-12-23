"""The household's names as a hint to speech-to-text (domovoi/stt_hints.py).

Real Whisper heard "Call Amber C." as "Call and proceed." and a slow "Call
Joe J R." as "Call dojr.". A voice command's decode now carries the
household's people's full names and room names (faster-whisper's
``hotwords``; the remote whisper.cpp service's ``prompt``); nothing else
does; a hint that comes back from near-silence is dropped as blank; a
setting turns it off; the names are never logged.

No model here (no downloads in tests): faster-whisper and the remote
service are stood in for, so these pin what is sent and the drop rule.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import random
from array import array
from types import SimpleNamespace

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient

from domovoi import executors, stt_hints
from domovoi.clients import whisper as whisper_mod
from domovoi.clients import whisper_remote as wr
from domovoi.config import settings
from domovoi.handlers.shared import house_names
from domovoi.main import app
from domovoi.models import Response
from domovoi.streaming import StreamSession
from domovoi.tests.test_streaming import _FakeTTS, _hello, _patch_pipeline
from domovoi.tests.test_whisper_remote import _fields, _verbose

COMMANDS = "Play, Pause, Skip, Stop"
HINT = COMMANDS + ", Amber B, Amber C, Joe, Joe Jr, Kitchen, Office"


@pytest.fixture(autouse=True)
def _household(monkeypatch):
    monkeypatch.setattr(settings, "stt_name_hints_enabled", True, raising=False)
    house_names.remember([("kitchen", "Kitchen"), ("office", "Office")],
                         [(1, "Amber B"), (2, "Amber C"), (3, "Joe"), (4, "Joe Jr.")])
    house_names._NAMES["at"] = float("inf")
    yield
    house_names.remember([], [])
    house_names._NAMES["at"] = float("-inf")


def _silence(seconds: float = 1.5) -> bytes:
    return bytes(int(16000 * seconds) * 2)


def _speech(seconds: float = 1.5) -> bytes:
    n = int(16000 * seconds)
    return array("h", (int(8000 * math.sin(2 * math.pi * 220 * i / 16000)) for i in range(n))).tobytes()


# ─── What the hint is ────────────────────────────────────────────────────


def test_the_hint_is_the_households_names_capped_and_off_by_setting(monkeypatch):
    assert stt_hints.hotwords() == HINT          # people (no trailing dot), then rooms
    many = [(i, f"Person Number {i}") for i in range(100)]
    house_names.remember([], many)
    hint = stt_hints.hotwords()
    assert hint.startswith(COMMANDS + ", Person Number 0")
    assert len(hint) <= stt_hints.MAX_CHARS
    assert hint.count(",") + 1 <= len(stt_hints.COMMAND_WORDS) + stt_hints.MAX_NAMES
    monkeypatch.setattr(settings, "stt_name_hints_enabled", False, raising=False)
    assert stt_hints.hotwords() is None
    house_names.remember([], [])
    monkeypatch.setattr(settings, "stt_name_hints_enabled", True, raising=False)
    assert stt_hints.hotwords() == COMMANDS       # no names yet: the command words


# ─── The drop rule ───────────────────────────────────────────────────────


def test_the_hint_coming_back_from_silence_is_dropped_and_speech_never_is():
    # The whole list: dropped whatever the audio.
    assert stt_hints.is_prompt_echo(HINT + ".", HINT, _speech())
    # A run across two names: nobody says that.
    assert stt_hints.is_prompt_echo("Joe, Joe Jr.", HINT, _speech())
    assert stt_hints.is_prompt_echo("Amber C, Joe", HINT, None)
    # One name from near-silence: dropped; said out loud (answering "which
    # one?"): kept.
    assert stt_hints.is_prompt_echo("Amber C.", HINT, _silence())
    assert not stt_hints.is_prompt_echo("Amber C.", HINT, _speech())
    # A command has words the hint doesn't: never dropped, even quiet.
    for said in ("Call Amber C.", "Drop in on the kitchen.", "and proceed", ""):
        assert not stt_hints.is_prompt_echo(said, HINT, _silence()), said
    assert not stt_hints.is_prompt_echo("Amber C", None, _silence())
    assert stt_hints.pcm_dbfs(_silence()) < stt_hints.QUIET_DBFS < stt_hints.pcm_dbfs(_speech())


def _noise(seconds: float, amp: int, seed: int = 1) -> array:
    """Steady noise (a fan, hiss) of about ``amp`` / sqrt(3) RMS."""
    rng = random.Random(seed)
    return array("h", (rng.randint(-amp, amp) for _ in range(int(16000 * seconds))))


def _said(amp: int, noise: int = 0, word_sec: float = 0.3) -> bytes:
    """A capture with one word in it: a lead-in, the word, the pause the
    satellite ends on."""
    word = _noise(word_sec, noise) if noise else array("h", [0] * int(16000 * word_sec))
    for i in range(len(word)):
        word[i] += int(amp * math.sin(2 * math.pi * 220 * i / 16000))
    return (_noise(0.2, noise, 2) + word + _noise(1.2, noise, 3)).tobytes()


WORDS = ("Play.", "Pause.", "Skip.", "Stop.")
#: Nothing said: digital silence, faint hiss, a loud fan, faint ticks.
NOTHING_SAID = {
    "silence": _silence(),
    "hiss": _noise(1.5, 60).tobytes(),
    "fan": _noise(1.5, 3000).tobytes(),
    "ticks": (array("h", [0] * 8000) + array("h", [12] * 4000) + array("h", [0] * 8000)).tobytes(),
    "nothing": b"",
}
#: Said: close, far-field and very quiet (about -59 dBFS), and over noise.
SAID = {
    "close": _said(8000),
    "far": _said(400, noise=60),
    "very quiet": _said(50, noise=8),
    "over a fan": _said(6000, noise=1500),
}


@pytest.mark.parametrize("capture", sorted(NOTHING_SAID))
def test_a_lone_command_word_with_nothing_said_is_the_hint_coming_back(capture):
    pcm = NOTHING_SAID[capture]
    for hint in (HINT, COMMANDS):
        for word in (*WORDS, "stop", "Stop. Stop."):
            assert stt_hints.is_prompt_echo(word, hint, pcm), (word, capture)


@pytest.mark.parametrize("capture", sorted(SAID))
def test_a_command_word_said_alone_is_heard(capture):
    pcm = SAID[capture]
    for hint in (HINT, COMMANDS):
        for word in WORDS:
            assert not stt_hints.is_prompt_echo(word, hint, pcm), (word, capture)


def test_the_very_quiet_word_is_below_the_near_silence_level():
    assert stt_hints.pcm_dbfs(SAID["very quiet"]) < stt_hints.QUIET_DBFS


def test_the_other_command_word_rules():
    for hint in (HINT, COMMANDS):
        for word in WORDS:
            assert not stt_hints.is_prompt_echo(word, hint, None)
    assert stt_hints.is_prompt_echo(COMMANDS + ".", COMMANDS, _speech())
    assert not stt_hints.is_prompt_echo("Play through heaven's eyes.", HINT, _silence())


@pytest.mark.parametrize("heard", ["Stop.", "Pause."])
@pytest.mark.parametrize("real", [False, True])
def test_an_echoed_stop_never_reaches_the_router(monkeypatch, heard, real):
    """What silences a ringing timer (and stops the music) is routing: a
    capture with nothing said never gets there, a spoken word does."""
    routed: list[str] = []

    async def route(intent, ctx, session):
        routed.append(intent.transcript)
        return Response(text="Okay.", matched_handler="music", matched_path="fast")

    class Whisper:
        async def transcribe(self, pcm):
            return heard

    async def paired(self, ctrl):
        self.token_authenticated = True
        return True

    monkeypatch.setattr(StreamSession, "_validate_pairing", paired)
    _patch_pipeline(monkeypatch, whisper=Whisper(), tts=_FakeTTS())
    monkeypatch.setattr("domovoi.streaming.route", route)
    pcm = SAID["far"] if real else NOTHING_SAID["fan"]
    with TestClient(app) as client, client.websocket_connect("/v1/stream/kitchen") as ws:
        _hello(ws)
        ws.send_text(json.dumps({"type": "utterance_start"}))
        ws.send_bytes(pcm)
        ws.send_text(json.dumps({"type": "utterance_end"}))
        while True:
            message = ws.receive()
            if message.get("text") and json.loads(message["text"]).get("type") == "response_end":
                break
    assert routed == ([heard] if real else [])


class _Echoing:
    """A Whisper that hears the hint it was given (what real Whisper does
    with a prompt on silence), else a fixed line."""

    def __init__(self, line: str = "Call Amber C.") -> None:
        self.line = line
        self.seen: list[str | None] = []

    async def transcribe_with_window(self, pcm: bytes):
        hint = await executors.run("speech", stt_hints.current)   # read in the decode thread
        self.seen.append(hint)
        return (hint if hint and stt_hints.pcm_dbfs(pcm) < -60 else self.line), 10

    async def transcribe_full_window(self, pcm: bytes):
        return await self.transcribe_with_window(pcm)

    async def transcribe(self, pcm: bytes) -> str:
        self.seen.append(stt_hints.current())
        return self.line


def test_a_command_decode_carries_the_hint_and_drops_its_echo():
    client = _Echoing()
    # Silence: the hint came back; heard as blank.
    assert asyncio.run(whisper_mod.transcribe_with_window(client, _silence())) == ("", 10)
    assert asyncio.run(whisper_mod.transcribe_full_window(client, _silence())) == ("", 10)
    # Speech: the command.
    assert asyncio.run(whisper_mod.transcribe_with_window(client, _speech())) == ("Call Amber C.", 10)
    assert client.seen == [HINT, HINT, HINT]
    # Outside a command decode (chat video, other audio): no hint at all.
    assert asyncio.run(client.transcribe(_speech())) == "Call Amber C."
    assert client.seen[-1] is None and stt_hints.current() is None


def test_turned_off_no_hint_goes_out(monkeypatch):
    monkeypatch.setattr(settings, "stt_name_hints_enabled", False, raising=False)
    client = _Echoing()
    asyncio.run(whisper_mod.transcribe_with_window(client, _speech()))
    assert client.seen == [None]


# ─── Where it goes: faster-whisper, the short window, the remote service ──


def test_faster_whisper_gets_hotwords_only_on_a_command_decode():
    calls: list[dict] = []

    class Model:
        hf_tokenizer = SimpleNamespace(token_to_id=lambda _t: 50362)

        def transcribe(self, audio, **kw):
            calls.append(kw)
            return iter([SimpleNamespace(text=" Call Amber C.")]), None

    client = whisper_mod.FasterWhisperClient.__new__(whisper_mod.FasterWhisperClient)
    client._model = Model()
    with stt_hints.for_command(HINT):
        assert client._run_model(np.zeros(16000, dtype=np.float32)) == "Call Amber C."
    assert calls[-1]["hotwords"] == HINT and calls[-1]["without_timestamps"] is True
    client._run_model(np.zeros(16000, dtype=np.float32))
    assert "hotwords" not in calls[-1]


def test_the_short_window_puts_the_hint_where_faster_whisper_does():
    tok = SimpleNamespace(sot_sequence=[50257, 50362], no_timestamps=50363, sot_prev=50361,
                          non_speech_tokens=[1], transcribe=50358, translate=50357, sot=50257, sot_lm=50360,
                          no_speech=50361, encode=lambda text: [11, 12, 13] * 100)
    dec = whisper_mod.ShortWindowDecoder(feature_extractor=lambda a: np.zeros((80, 10)), model=None,
                                         encode=lambda f: f, tokenizer=tok)
    assert dec.prompt_for(None) == [50257, 50362, 50363]
    with_hint = dec.prompt_for(HINT)
    assert with_hint[0] == 50361 and with_hint[-3:] == [50257, 50362, 50363]
    assert len(with_hint) == 1 + whisper_mod.HOTWORD_MAX_TOKENS + 3


def test_the_remote_service_gets_it_as_its_prompt_only_on_a_command_decode():
    sent: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json=_verbose("Call Amber C."))

    c = wr.RemoteWhisperClient("http://host.lima.internal:6371", transport=httpx.MockTransport(answer))
    asyncio.run(whisper_mod.transcribe_with_window(c, _speech(2.0)))
    assert _fields(sent[-1])["prompt"] == HINT
    asyncio.run(c.transcribe(_speech(2.0)))
    assert "prompt" not in _fields(sent[-1])


def test_the_names_are_never_logged(caplog):
    caplog.set_level(logging.DEBUG)
    asyncio.run(whisper_mod.transcribe_with_window(_Echoing(), _silence()))
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "heard as blank" in text
    for name in ("Amber", "Joe", "Kitchen"):
        assert name not in text



async def test_reading_the_names_starts_the_refresh_throttle(monkeypatch) -> None:
    """R8-SMARTMEM-6: a successful read stamps the time, so the next turn
    inside the TTL does not start another database read."""
    house_names._NAMES["at"] = float("-inf")
    house_names._NAMES["task"] = None
    house_names.remember([("kitchen", "Kitchen")], [(1, "Amber B")])
    assert house_names._NAMES["at"] > float("-inf")
    house_names.refresh_soon()
    assert house_names._NAMES.get("task") is None
    # Once the TTL has passed, a read is started again.
    house_names._NAMES["at"] = float("-inf")

    async def fake_refresh(_s):
        pass

    started = []
    monkeypatch.setattr(house_names, "refresh", lambda s: started.append(1) or fake_refresh(s))
    house_names.refresh_soon()
    task = house_names._NAMES.get("task")
    assert task is not None
    try:
        await task
    except Exception:  # noqa: BLE001 — no database here; the task ran
        pass
    house_names._NAMES["task"] = None
