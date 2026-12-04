"""SAT-23: a wake word that nobody follows with speech used to hold the
capture open for `[listen] max_record_seconds` (30 s), the room's music off
all the while. `[listen] wake_pre_speech_timeout` (5 s, 0 = off) ends it as
a false wake: an utterance_end with `exit_reason: "no_speech_after_wake"`,
which the core ends quietly (and brings the music back).
"""

from __future__ import annotations

import asyncio
import json
import logging
import tomllib
from pathlib import Path

import pytest

from satellite import remote_config
from satellite.tests.test_reply_deadline import (  # noqa: F401 — fixtures
    loop,
    quick,
    start_turn,
    turn_sat,
    wait_in_thread,
)
from satellite.tests.test_send_queue_lifecycle import SILENCE, client, fill_mic


def _frames(sat) -> list[dict]:
    """The text frames the satellite queued, in order."""
    out = []
    q = sat.send_q
    sat.loop.run_until_complete(asyncio.sleep(0))
    while not q.empty():
        kind, data = q.get_nowait()
        if kind == "text":
            out.append(json.loads(data))
    return out


# ─── SAT-23: a false wake ends early ──────────────────────────────────────


def test_no_speech_after_the_wake_ends_the_capture_early(loop, caplog):
    sat = turn_sat(loop)
    sat.cfg.max_record_seconds = 30
    sat._begin_utterance("wake_word")
    limit_frames = int(0.4 * 1000 / client.FRAME_MS)
    for _ in range(limit_frames + 50):
        sat.raw_q.put(SILENCE)
    caplog.set_level(logging.INFO)
    assert sat._stream_capture([], wake_no_speech_sec=0.4) is True
    end = [f for f in _frames(sat) if f["type"] == "utterance_end"][-1]
    assert end["exit_reason"] == "no_speech_after_wake"
    assert end["frames"] == limit_frames, "ended at the limit, not at max_record_seconds"
    assert end["voiced_frames"] == 0
    assert any("false wake" in r.getMessage() for r in caplog.records)
    assert sat._reply_wait_since is not None, "the core's response_end ends the turn"


def test_speech_inside_the_window_is_an_ordinary_capture(loop):
    sat = turn_sat(loop)
    sat._begin_utterance("wake_word")
    fill_mic(sat)
    assert sat._stream_capture([], wake_no_speech_sec=0.4) is True
    end = [f for f in _frames(sat) if f["type"] == "utterance_end"][-1]
    assert end["exit_reason"] == "vad_silence_after_speech"


def test_a_barge_prefix_is_speech_already(loop):
    """A VAD barge-in's capture starts with the speech that triggered it."""
    sat = turn_sat(loop)
    sat._begin_utterance("barge_in")
    fill_mic(sat, loud=0)
    assert sat._stream_capture([b"\x01\x00" * 320], wake_no_speech_sec=0.01) is True
    end = [f for f in _frames(sat) if f["type"] == "utterance_end"][-1]
    assert end["exit_reason"] != "no_speech_after_wake"


def _cfg(**listen):
    doc = {"satellite": {"room_id": "den", "domovoi_url": "ws://x:6370"}}
    if listen:
        doc["listen"] = listen
    return client.Config.from_toml(doc)


def test_the_setting_defaults_to_five_takes_zero_for_off_and_is_settable():
    assert _cfg().wake_pre_speech_timeout == client.WAKE_PRE_SPEECH_SEC_DEFAULT == 5.0
    assert _cfg(wake_pre_speech_timeout=0).wake_pre_speech_timeout == 0.0
    for bad in (-1, 21, "soon", True):
        with pytest.raises(ValueError):
            _cfg(wake_pre_speech_timeout=bad)
    assert "listen.wake_pre_speech_timeout" in remote_config.SETTABLE
    text = (Path(client.__file__).resolve().parent / "config.toml.example").read_text(
        encoding="utf-8")
    assert "# wake_pre_speech_timeout = 5" in text
    tomllib.loads(text)
    sat = object.__new__(client.Satellite)
    sat.cfg = _cfg(wake_pre_speech_timeout=3)
    assert sat._config_report()["listen.wake_pre_speech_timeout"] == 3.0
