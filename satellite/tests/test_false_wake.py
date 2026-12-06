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


_LOUD = (5000).to_bytes(2, "little") * client.FRAME_SAMPLES   # over the gate, voiced


def _talk_through(loop, prefix, *, floor_dbfs: float | None = -60.0, limit_sec=0.6):
    """A wake capture whose talk-through window (`_acknowledge_wake`) was
    `prefix`, then silence; the room's pre-wake floor at `floor_dbfs`
    (None: no pre-wake window, so no floor)."""
    sat = turn_sat(loop)
    sat.cfg.max_record_seconds = 30
    sat.cfg.noise_gate_dbfs = -50.0
    sat._begin_utterance("wake_word")
    sat._wake_prefix = list(prefix)
    sat._ack_report = {"ack_skipped_talking": True}
    sat._pre_wake_dbfs = None if floor_dbfs is None else [floor_dbfs] * 100
    for _ in range(int(limit_sec * 1000 / client.FRAME_MS) + 50):
        sat.raw_q.put(SILENCE)
    assert sat._stream_capture([], wake_no_speech_sec=limit_sec) is True
    return [f for f in _frames(sat) if f["type"] == "utterance_end"][-1]


def test_a_clearly_spoken_talk_through_start_is_transcribed(loop):
    """"Domovoi, stop" in one breath: the whole command fits in the window
    and silence follows. Loud, voiced and well over the room's floor, the
    start is proof of speech: the capture ends at the silence timeout and
    is transcribed, not dropped as a false wake."""
    end = _talk_through(loop, [_LOUD] * 12)
    assert end["exit_reason"] == "vad_silence_after_speech"
    silence = int(0.3 * 1000 / client.FRAME_MS)
    assert end["frames"] == 12 + end["silence_limit_frames"]
    assert end["trailing_silent_frames"] == end["silence_limit_frames"] == silence
    assert end["ack_skipped_talking"] is True
    # Honest stats: the prefix's voiced frames are counted where they are.
    assert end["voiced_frames"] == 12
    assert (end["first_voiced_frame"], end["last_voiced_frame"]) == (0, 11)


def test_a_cough_in_the_window_is_not_proof_of_speech(loop):
    """3 voiced frames in the deciding 6 (enough to skip the greeting, not
    enough to be a word): still a false wake at SAT-23's limit."""
    prefix = [SILENCE] * client._TALK_GUARD_FRAMES + [_LOUD] * 3 + [SILENCE] * 3
    end = _talk_through(loop, prefix)
    assert end["exit_reason"] == "no_speech_after_wake"
    assert end["frames"] == int(0.6 * 1000 / client.FRAME_MS)
    assert end["voiced_frames"] == 3


def test_a_far_off_voice_a_few_db_over_the_room_is_not_proof(loop):
    """All 6 voiced, but only ~7 dB over a noisy room's floor (a TV across
    the room): a false wake at the limit."""
    soft = (410).to_bytes(2, "little") * client.FRAME_SAMPLES   # about -38 dBFS
    end = _talk_through(loop, [soft] * 12, floor_dbfs=-45.0)
    assert end["exit_reason"] == "no_speech_after_wake"
    assert end["voiced_frames"] == 12


def test_no_known_floor_is_not_proof(loop):
    end = _talk_through(loop, [_LOUD] * 12, floor_dbfs=None)
    assert end["exit_reason"] == "no_speech_after_wake"


def test_a_talk_through_prefix_then_speech_is_an_ordinary_capture(loop):
    sat = turn_sat(loop)
    sat._begin_utterance("wake_word")
    sat._wake_prefix = [SILENCE] * 6 + [_LOUD] * 6
    for _ in range(5):
        sat.raw_q.put(_LOUD)
    for _ in range(int(sat.cfg.silence_timeout * 1000 / client.FRAME_MS) + 5):
        sat.raw_q.put(SILENCE)
    assert sat._stream_capture([], wake_no_speech_sec=0.4) is True
    end = [f for f in _frames(sat) if f["type"] == "utterance_end"][-1]
    assert end["exit_reason"] == "vad_silence_after_speech"
    assert end["voiced_frames"] == 11
    assert (end["first_voiced_frame"], end["last_voiced_frame"]) == (6, 16)


def _cfg(**listen):
    doc = {"satellite": {"room_id": "den", "domovoi_url": "ws://x:6370"}}
    if listen:
        doc["listen"] = listen
    return client.Config.from_toml(doc)


def test_the_setting_defaults_to_five_takes_zero_for_off_and_is_settable():
    assert _cfg().wake_pre_speech_timeout == client.WAKE_PRE_SPEECH_SEC_DEFAULT == 5.0
    assert _cfg(wake_pre_speech_timeout=0).wake_pre_speech_timeout == 0.0
    assert _cfg(wake_pre_speech_timeout=2).wake_pre_speech_timeout == 2.0
    for bad in (-1, 0.5, 1.9, 21, "soon", True):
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


def test_the_dashboard_offers_the_follow_up_waits_own_slider():
    """0 (off) or 2-20 s on the device, as the follow-up wait; the
    dashboard's slider is the follow-up wait's, 2-20, and the satellite
    takes exactly what it can send."""
    from domovoi.satellite_config_schema import FIELD_BY_NAME

    wake = FIELD_BY_NAME["listen.wake_pre_speech_timeout"]
    follow = FIELD_BY_NAME["listen.followup_pre_speech_timeout"]
    assert (wake.min, wake.max, wake.widget, wake.slider_labels) == (
        follow.min, follow.max, follow.widget, follow.slider_labels)
    assert remote_config.VALUE_RULES["listen.wake_pre_speech_timeout"] == ("number", 2.0, 20.0)
    assert remote_config.value_ok("listen.wake_pre_speech_timeout", 2.0)
    assert not remote_config.value_ok("listen.wake_pre_speech_timeout", 1.0)
