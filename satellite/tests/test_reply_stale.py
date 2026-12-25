"""A reply the server starts and never finishes (no ``response_end``) is
closed by the satellite itself (``_close_stale_reply``): the speaker is free
and the wake word listened for again. Measured from the last thing the
server sent of it, so a long reply is never cut, and closing drops no audio.
"""

from __future__ import annotations

import json
import time

import pytest

from satellite.tests.test_announce_delivery import (
    CHUNK,
    RATE,
    _end,
    queued_audio,
    receive,
    receiver_sat,
)
from satellite.tests.test_send_queue_lifecycle import client

START = json.dumps({"type": "response_start", "text": "Well,", "audio_sample_rate": RATE})
BEAT = json.dumps({"type": "reply_beat"})


def _sat(*, beats: bool = True, frames: tuple = (START, CHUNK), prebuffer_sec: float = 0.0):
    sat = receiver_sat(prebuffer_sec=prebuffer_sec)
    sat._core_reply_beat = beats
    sat.response_done.clear()
    receive(sat, list(frames))
    return sat


@pytest.fixture(autouse=True)
def problems(monkeypatch, tmp_path):
    path = tmp_path / "problems.json"
    monkeypatch.setattr(client, "PROBLEMS_PATH", path)
    return path


def _later(seconds: float) -> float:
    return time.monotonic() + seconds


def _listening(sat) -> bool:
    """Nothing holds the wake word back: no reply open, the speaker's
    release done or due at the end of what is queued."""
    return not sat.playback_active.is_set() and (
        sat.response_done.is_set() or sat._post_playback_state == "idle")


def test_a_reply_that_never_ends_is_closed_after_the_deadline(problems):
    sat = _sat()
    played = queued_audio(sat)
    assert not sat._close_stale_reply(_later(client.REPLY_STALE_SEC - 2))
    assert sat.playback_active.is_set()
    assert sat._close_stale_reply(_later(client.REPLY_STALE_SEC + 1))
    assert _listening(sat)
    assert played, "the audio that came was queued"
    assert not sat._close_stale_reply(_later(1000)), "closed once"
    assert [e["code"] for e in json.loads(problems.read_text())] == ["reply_stalled"]


def test_a_reply_with_no_audio_at_all_releases_at_once():
    sat = _sat(frames=(START,))
    assert sat._close_stale_reply(_later(client.REPLY_STALE_SEC + 1))
    assert sat.response_done.is_set() and not sat.playback_active.is_set()


def test_audio_still_queued_is_not_silence():
    sat = _sat()
    assert not sat._close_stale_reply(_later(10_000))
    queued_audio(sat)  # played out: the time starts now
    assert not sat._close_stale_reply(_later(10_000 + client.REPLY_STALE_SEC - 2))


def test_closing_drops_no_audio_and_prebuffered_audio_still_plays():
    sat = _sat(prebuffer_sec=5.0)
    assert queued_audio(sat) == []
    assert sat._close_stale_reply(_later(client.REPLY_STALE_SEC + 1))
    assert len(queued_audio(sat)) == 1
    assert not sat.stop_playback.is_set()


def test_a_long_reply_with_steady_audio_is_not_cut():
    sat = _sat()
    for i in range(1, 8):
        queued_audio(sat)
        receive(sat, [CHUNK])
        sat._reply_frame_at = sat._reply_audio_at = time.monotonic()
        assert not sat._close_stale_reply(_later(client.REPLY_STALE_SEC - 2))
    assert sat.playback_active.is_set()


def test_a_slow_model_that_beats_is_not_cut():
    """"One moment." then a cold model load: no audio, only beats."""
    sat = _sat()
    queued_audio(sat)
    for _ in range(10):
        sat._reply_frame_at -= 20.0  # twenty quiet seconds
        sat._reply_audio_at -= 20.0
        receive(sat, [BEAT])
        assert not sat._close_stale_reply(time.monotonic())
    assert sat.playback_active.is_set()


def test_a_few_seconds_pause_without_beats_is_not_cut():
    sat = _sat(beats=False)
    queued_audio(sat)
    assert not sat._close_stale_reply(_later(8))
    assert not sat._close_stale_reply(_later(client.REPLY_STALE_SEC + 5)), \
        "an older server may be silent for a whole cold model load"
    assert sat._close_stale_reply(_later(client.REPLY_STALE_NO_BEAT_SEC + 1))


def test_beats_for_ever_with_no_audio_do_not_hold_the_room():
    sat = _sat()
    queued_audio(sat)
    sat._reply_audio_at -= client.REPLY_NO_AUDIO_MAX_SEC + 1
    receive(sat, [BEAT])
    assert sat._close_stale_reply(time.monotonic())


def test_audio_that_comes_after_all_is_played():
    sat = _sat()
    queued_audio(sat)
    assert sat._close_stale_reply(_later(client.REPLY_STALE_SEC + 1))
    receive(sat, [CHUNK])
    assert len(queued_audio(sat)) == 1 and sat.playback_active.is_set()
    receive(sat, [_end()])
    assert not sat.playback_active.is_set() and not sat._reply_open


def test_a_reply_that_ended_is_not_watched():
    sat = _sat(frames=(START, CHUNK, _end()))
    assert not sat._close_stale_reply(_later(10_000))


@pytest.mark.parametrize("supersede", ["capture", "barge", "error"])
def test_a_reply_that_was_superseded_is_not_watched(supersede):
    sat = _sat()
    if supersede == "capture":
        sat._begin_utterance("wake_word")
    elif supersede == "barge":
        sat._note_barge()
    else:
        receive(sat, [json.dumps({"type": "error", "message": "x"})])
    assert not sat._close_stale_reply(_later(10_000))


def test_a_reply_started_during_a_capture_never_ends_the_new_turns_wait():
    sat = receiver_sat()
    sat._core_reply_beat = True
    sat._begin_utterance("wake_word")
    sat.response_done.clear()
    receive(sat, [START])
    assert sat._close_stale_reply(_later(client.REPLY_STALE_SEC + 1))
    assert not sat.response_done.is_set() and not sat.playback_active.is_set()


def test_a_stalled_reply_in_a_call_releases_the_wait_at_once():
    """In a call the output stream never closes, so a deferred release would
    never come and the mic would stop being relayed."""
    sat = _sat()
    queued_audio(sat)
    sat.dropin_active.set()
    assert sat._close_stale_reply(_later(client.REPLY_STALE_SEC + 1))
    assert sat.response_done.is_set()


def test_a_reply_with_no_audio_frees_the_speaker():
    sat = _sat(frames=(START,))
    assert not sat._playback_idle.is_set()
    assert sat._close_stale_reply(_later(client.REPLY_STALE_SEC + 1))
    assert sat._playback_idle.is_set()


def _open_call(sat, monkeypatch) -> list:
    """`dropin_start` on a full-duplex room; returns the ring states set
    from here on."""
    monkeypatch.setattr(client.pc_engine, "full_duplex", lambda cfg: True)
    ring: list = []
    real = sat._leds.set_state

    def _set(state):
        ring.append(state)
        real(state)

    sat._leds.set_state = _set
    sat._enter_dropin({"peer_room": "kitchen", "full_duplex": True,
                       "audio_sample_rate": RATE})
    assert sat.dropin_active.is_set() and ring[-1] == "dropin"
    return ring


def test_a_reply_given_up_before_a_call_never_takes_the_calls_light(monkeypatch):
    sat = _sat()
    queued_audio(sat)
    assert sat._close_stale_reply(_later(client.REPLY_STALE_SEC + 1))
    ring = _open_call(sat, monkeypatch)
    receive(sat, [CHUNK, CHUNK])  # the other room
    assert set(ring) == {"dropin"}, "the mic is live: solid red"
    assert not sat._reply_open and not sat.playback_active.is_set()


def test_a_reply_given_up_during_a_call_stays_given_up(monkeypatch):
    noted: list = []
    monkeypatch.setattr(client, "_note_problem", lambda sat, code: noted.append(code))
    sat = _sat()
    queued_audio(sat)
    ring = _open_call(sat, monkeypatch)
    assert sat._close_stale_reply(_later(client.REPLY_STALE_SEC + 1))
    for n in range(3):
        receive(sat, [CHUNK])
        assert not sat._close_stale_reply(_later((n + 2) * client.REPLY_STALE_SEC))
    assert set(ring) == {"dropin"}
    assert not sat.playback_active.is_set()
    assert noted == ["reply_stalled"]


def test_a_call_keeps_its_light_when_the_reply_began_over_a_capture(monkeypatch):
    sat = receiver_sat()
    sat._core_reply_beat = True
    ring = _open_call(sat, monkeypatch)
    sat._begin_utterance("wake_word")  # "hang up", said in the call
    sat.response_done.clear()
    receive(sat, [START])
    assert sat._close_stale_reply(_later(client.REPLY_STALE_SEC + 1))
    assert ring[-1] == "dropin"
    assert not sat.response_done.is_set()


def test_a_reply_reopened_and_given_up_again_is_recorded_once(monkeypatch):
    noted: list = []
    monkeypatch.setattr(client, "_note_problem", lambda sat, code: noted.append(code))
    sat = _sat()
    for n in range(1, 4):
        queued_audio(sat)
        assert sat._close_stale_reply(_later(n * (client.REPLY_STALE_SEC + 1)))
        receive(sat, [CHUNK])  # late audio: a reply again
        assert sat._reply_open
    assert noted == ["reply_stalled"]
    receive(sat, [START, CHUNK])  # the next reply is its own
    queued_audio(sat)
    assert sat._close_stale_reply(_later(10 * client.REPLY_STALE_SEC))
    assert noted == ["reply_stalled", "reply_stalled"]


def test_the_ready_frame_says_whether_the_server_beats():
    sat = receiver_sat()
    sat._note_session_accepted = lambda: None
    receive(sat, [json.dumps({"type": "ready", "features": [], "reply_beat_sec": 8.0})])
    assert sat._core_reply_beat
