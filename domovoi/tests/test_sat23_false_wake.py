"""SAT-23, the core's side: a capture the satellite ended because nobody
spoke after the wake word (`exit_reason: "no_speech_after_wake"`) is a
false wake. No turn and no speech recognition of the silence (it can make
words up): a quiet response_end, and the music the wake word stopped
comes back.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from domovoi.config import settings
from domovoi.main import app
from domovoi.streaming import StreamSession

_ASIDE = {"set_wake_word", "working"}


@pytest.fixture(autouse=True)
def _accept_every_hello(monkeypatch: pytest.MonkeyPatch):
    async def _accept(self, ctrl):
        self.token_authenticated = True
        return True

    monkeypatch.setattr(StreamSession, "_validate_pairing", _accept)
    # The household word's push after a hello (wake_default.on_hello) reads
    # the test lane's real database, whatever these tests patch: a room it
    # has never seen gets `set_wake_word` whenever the lane's household
    # word is one that is always available (the boot word, after a wake-
    # word test removed the setting), at any moment around the turn's own
    # frames. Not what these tests are about: test_wake_default covers it.
    monkeypatch.setattr(StreamSession, "_apply_wake_default", lambda self, reported: None)


class _NoWhisper:
    async def transcribe(self, pcm: bytes) -> str:
        raise AssertionError("a false wake is never transcribed")

    async def transcribe_wav_bytes(self, wav: bytes) -> str:
        raise AssertionError("a false wake is never transcribed")


def _next(ws) -> dict:
    while True:
        frame = ws.receive_json()
        if frame.get("type") not in _ASIDE:
            return frame


def test_false_wake_ends_quietly_and_brings_the_music_back(monkeypatch) -> None:
    async def no_route(*a, **kw):
        raise AssertionError("a false wake is never routed")

    monkeypatch.setattr("domovoi.streaming.get_whisper_client", lambda: _NoWhisper())
    monkeypatch.setattr("domovoi.streaming.route", no_route)
    monkeypatch.setattr(settings, "mpd_http_base", "http://test.local")
    url = "http://test.local:8020"
    with TestClient(app) as client:
        app.state.resumable_music["sunroom"] = url
        with client.websocket_connect("/v1/stream/sunroom") as ws:
            ws.send_text(json.dumps({"type": "hello", "room_id": "sunroom"}))
            assert ws.receive_json()["type"] == "ready"
            ws.send_text(json.dumps({"type": "utterance_start", "trigger": "wake_word"}))
            ws.send_bytes(b"\x00" * 3200)
            ws.send_text(json.dumps({
                "type": "utterance_end", "exit_reason": "no_speech_after_wake",
                "voiced_frames": 0, "frames": 62,
            }))
            end = _next(ws)
            assert end == {"type": "response_end", "interrupted": True, "expect_followup": False}
            assert _next(ws) == {"type": "music_start", "stream_url": url}
        app.state.resumable_music.pop("sunroom", None)
        app.state.pending_music_start.pop("sunroom", None)


def test_false_wake_with_no_music_just_ends(monkeypatch) -> None:
    monkeypatch.setattr("domovoi.streaming.get_whisper_client", lambda: _NoWhisper())
    with TestClient(app) as client:
        app.state.resumable_music.pop("sunroom2", None)
        with client.websocket_connect("/v1/stream/sunroom2") as ws:
            ws.send_text(json.dumps({"type": "hello", "room_id": "sunroom2"}))
            assert ws.receive_json()["type"] == "ready"
            ws.send_text(json.dumps({"type": "utterance_start", "trigger": "wake_word"}))
            ws.send_bytes(b"\x00" * 3200)
            ws.send_text(json.dumps({"type": "utterance_end",
                                     "exit_reason": "no_speech_after_wake"}))
            assert _next(ws)["type"] == "response_end"
            ws.send_text(json.dumps({"type": "ping"}))
            assert _next(ws) == {"type": "pong"}
