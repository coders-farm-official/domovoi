"""Talking straight through the wake word: "Domovoi, play X" in one breath.

The wake acknowledgement plays BEFORE the capture and drops everything the
mic hears under it (test_wake_ack.py; the 2026-09-28 office satellite that
answered its own "Back so soon?"). Someone who doesn't pause after the wake
word lost the whole command under the greeting. Now, before anything plays,
the satellite looks at what the mic heard since the wake word
(`_post_wake_window`, at least `_TALK_WINDOW_FRAMES` = 180 ms):

* still talking (`_TALK_MIN_VOICED` voiced frames among the last 180 ms):
  nothing plays - no greeting, no chime - and the capture opens at once
  with those frames as its start; `utterance_end` says
  `ack_skipped_talking`, and no `ack_before_capture`;
* a pause (a breath, silence, a ~300 ms gap): the acknowledgement plays as
  before and everything under it is dropped;
* music was playing: what the mic heard then is never kept, and a person
  talking gets no chime either;
* the counts: voiced frames dropped under an acknowledgement, in its log
  line and as `ack_voiced_frames` on `utterance_end`.

Nothing is ever recorded while something plays. Through the real
`_wait_for_wake` -> `_stream_capture` path, with test_wake_ack's mic in time.
"""

from __future__ import annotations

import logging

import numpy as np

from satellite.tests import test_wake_ack as wa
from satellite.tests.test_wake_ack import (
    SILENCE, SILENCE_LIMIT, TAIL, USER, WAKE, _sat, _wake_then_capture,
    client,
)

W = client._TALK_WINDOW_FRAMES
QUEUED = wa._frame(4000)   # speech that piled up in the queue (a claim wait)


def _ends(controls):
    return [c for c in controls if c["type"] == "utterance_end"]


# ─── 1. talking straight through ──────────────────────────────────────────


def test_talking_straight_through_plays_nothing_and_keeps_the_frames(monkeypatch, caplog):
    sat, loop = _sat(monkeypatch, "greeting", [WAKE] * 3 + [USER] * 12 + [SILENCE] * 12)
    with caplog.at_level(logging.INFO, logger="satellite"):
        audio, controls = _wake_then_capture(sat, loop)

    assert sat.players == []                       # no greeting, no chime
    # Every word after the wake word reaches the core, once, in order: the
    # window's frames open the capture and the loop reads on after them.
    assert audio == ["user"] * 12 + ["silence"] * SILENCE_LIMIT
    (end,) = _ends(controls)
    assert end["greeting_played"] is False
    assert "ack_before_capture" not in end and "greeting_clip" not in end
    assert end["ack_skipped_talking"] is True
    assert "ack_voiced_frames" not in end
    # The prefix is speech: the capture counts from its first frame.
    assert end["first_voiced_frame"] == 0
    assert end["frames"] == 12 + SILENCE_LIMIT
    assert "wake ack: skipped, still talking after the wake word (6 of the last 6" in caplog.text
    assert f"with the {W} frames heard since the wake word" in caplog.text
    assert f"talked through the wake ack ({W}-frame start)" in caplog.text


def test_the_prefix_is_exactly_the_queued_post_wake_frames(monkeypatch):
    """Frames that piled up after the wake word (a claim wait, the music
    stop) are the window and the capture's start - every one, ahead of
    what the mic hears next, none twice."""
    monkeypatch.setitem(wa._NAMES, QUEUED, "queued")
    sat, loop = _sat(monkeypatch, "chime", [WAKE] * 3 + [USER] * 4 + [SILENCE] * 12)
    stop = sat._stop_music

    def stop_with_backlog():
        stop()
        sat.raw_q.hear([QUEUED] * 9)

    sat._stop_music = stop_with_backlog
    audio, controls = _wake_then_capture(sat, loop)

    assert sat.players == []
    assert audio == ["queued"] * 9 + ["user"] * 4 + ["silence"] * SILENCE_LIMIT
    # Nine queued frames already make the window: no top-up read before it.
    reads = [e for e in sat.events if e[0] == "read"]
    assert reads[:3] == [("read", "wake")] * 3
    assert _ends(controls)[0]["ack_skipped_talking"] is True


def test_the_window_takes_whole_frames_left_in_the_wake_loop(monkeypatch):
    """The wake loop's unscored remainder ends on a frame boundary: its
    last whole frames are mic frames as read, and come first."""
    sat, loop = _sat(monkeypatch, "greeting", [])
    loop.close()
    a, b = wa._frame(11), wa._frame(12)
    pending = np.concatenate([np.full(100, 9, dtype=np.int16),
                              np.frombuffer(a, dtype=np.int16),
                              np.frombuffer(b, dtype=np.int16)])
    sat.raw_q.hear([QUEUED] * 5)
    frames = sat._post_wake_window(pending)
    # The remainder's frames do not count toward the window (they may hold
    # the wake word's own tail): it is topped up to 6 frames after them.
    assert frames == [a, b] + [QUEUED] * 5 + [SILENCE]
    sat.raw_q.hear([QUEUED] * 6)
    assert sat._post_wake_window(pending) == [a, b] + [QUEUED] * 6   # no read
    assert len(sat._post_wake_window(np.empty(0, dtype=np.int16))) == W


def test_a_breath_is_not_talking(monkeypatch):
    """Two voiced frames (60 ms) in the last 180 ms: a breath or the wake
    word's own echo, not a word in progress. The greeting plays."""
    feed = [WAKE] * 3 + [USER] * 2 + [TAIL] * (W - 2 + client._ACK_TAIL_FRAMES) \
        + [USER] * 10 + [SILENCE] * 12
    sat, loop = _sat(monkeypatch, "greeting", feed)
    audio, controls = _wake_then_capture(sat, loop)
    assert [p.argv[0] for p in sat.players] == ["mpg123"]
    assert audio == ["user"] * 10 + ["silence"] * SILENCE_LIMIT
    end = _ends(controls)[0]
    assert end["greeting_played"] is True and "ack_skipped_talking" not in end


def test_three_voiced_frames_at_the_end_of_the_window_are_talking(monkeypatch):
    feed = [WAKE] * 3 + [TAIL] * (W - 3) + [USER] * 13 + [SILENCE] * 12
    sat, loop = _sat(monkeypatch, "greeting", feed)
    audio, controls = _wake_then_capture(sat, loop)
    assert sat.players == []
    # The whole window is kept, its quiet start included.
    assert audio == ["tail"] * (W - 3) + ["user"] * 13 + ["silence"] * SILENCE_LIMIT
    assert _ends(controls)[0]["ack_skipped_talking"] is True


# ─── 2. a pause, then the command ─────────────────────────────────────────


def test_a_pause_gets_the_greeting_as_before(monkeypatch, caplog):
    sat, loop = _sat(monkeypatch, "greeting", wa._feed())
    with caplog.at_level(logging.INFO, logger="satellite"):
        audio, controls = _wake_then_capture(sat, loop)
    ev = sat.events
    assert ev.index(("exited", "mpg123")) < ev.index(("sent", "user"))
    assert audio == ["user"] * 10 + ["silence"] * SILENCE_LIMIT
    end = _ends(controls)[0]
    assert end["greeting_played"] is True and end["ack_before_capture"] is True
    assert "ack_skipped_talking" not in end
    assert f"0 of the last {W} frames after the wake word voiced (a pause)" in caplog.text
    # B: the voiced count of what was dropped, in the ack line, on
    # utterance_end and in the capture's stats line.
    assert "dropped 40 mic frames under it (40 voiced) + 7 tail (0 voiced)" in caplog.text
    assert end["ack_voiced_frames"] == 40
    assert "ack_voiced=40 (dropped under the wake ack)" in caplog.text


# ─── 3. nothing heard under a sound is kept ───────────────────────────────


def test_no_frame_heard_while_the_greeting_plays_reaches_the_capture(monkeypatch):
    """The person paused, the greeting started, and they talked over it:
    those frames (here the player's 70, all voiced) are dropped, counted,
    never sent - and never become a talk-through prefix."""
    sat, loop = _sat(monkeypatch, "greeting", wa._feed(), frames=70, calls=3)
    audio, controls = _wake_then_capture(sat, loop)
    assert "greeting" not in audio
    assert audio == ["user"] * 10 + ["silence"] * SILENCE_LIMIT
    end = _ends(controls)[0]
    assert end["ack_voiced_frames"] == 210
    assert "ack_skipped_talking" not in end
    assert sat._wake_prefix == [] and sat._ack_report == {}


# ─── 4. a ~300 ms gap after the wake word ─────────────────────────────────


def test_a_300_ms_gap_then_speech_is_a_pause(monkeypatch):
    """The choice (see _TALK_WINDOW_FRAMES): 300 ms of silence after the
    wake word is longer than the 180 ms window, so the satellite sees a
    pause and greets. What they say under the greeting is dropped, as it
    always was; the capture hears what follows."""
    gap = 300 // client.FRAME_MS
    feed = [WAKE] * 3 + [SILENCE] * gap + [USER] * 20 + [SILENCE] * 12
    sat, loop = _sat(monkeypatch, "greeting", feed, frames=40)
    audio, controls = _wake_then_capture(sat, loop)
    assert [p.argv[0] for p in sat.players] == ["mpg123"]
    end = _ends(controls)[0]
    assert end["greeting_played"] is True and "ack_skipped_talking" not in end
    # The window took 6 of the 10 silent frames; the tail took the other 4
    # and the first 3 words; the capture has the rest of the command.
    tail_after_gap = client._ACK_TAIL_FRAMES - (gap - W)
    assert audio == ["user"] * (20 - tail_after_gap) + ["silence"] * SILENCE_LIMIT


# ─── 5. music was playing ─────────────────────────────────────────────────


def test_music_and_talking_gets_no_chime_and_keeps_nothing_heard_under_it(monkeypatch, caplog):
    """`chime` mode plays the chime after stopping music - unless they are
    talking. The window was heard while the music played, so it is never
    kept: the capture opens at once with what comes next."""
    sat, loop = _sat(monkeypatch, "chime", [WAKE] * 3 + [USER] * 12 + [SILENCE] * 12, music=True)
    with caplog.at_level(logging.INFO, logger="satellite"):
        audio, controls = _wake_then_capture(sat, loop)
    assert ("music-stopped", "mpg123") in sat.events
    assert sat.players == []
    assert audio == ["user"] * (12 - W) + ["silence"] * SILENCE_LIMIT
    end = _ends(controls)[0]
    assert end["ack_skipped_talking"] is True and "ack_before_capture" not in end
    assert "without them (heard while music played)" in caplog.text


def test_music_and_a_pause_still_gets_the_chime(monkeypatch):
    sat, loop = _sat(monkeypatch, "chime", wa._feed(), music=True)
    audio, controls = _wake_then_capture(sat, loop)
    ev = sat.events
    assert ev.index(("music-stopped", "mpg123")) < ev.index(("spawn", "aplay"))
    assert audio == ["user"] * 10 + ["silence"] * SILENCE_LIMIT
    assert _ends(controls)[0]["ack_before_capture"] is True


def test_greeting_mode_after_music_reads_no_window(monkeypatch):
    """Nothing plays there anyway (the greeting is skipped after music):
    listening at once, as before, with no window read or dropped."""
    sat, loop = _sat(monkeypatch, "greeting", [WAKE] * 3 + [USER] * 12 + [SILENCE] * 12,
                     music=True)
    audio, controls = _wake_then_capture(sat, loop)
    assert sat.players == []
    assert audio == ["user"] * 12 + ["silence"] * SILENCE_LIMIT
    end = _ends(controls)[0]
    assert "ack_skipped_talking" not in end and "ack_before_capture" not in end


def test_none_mode_reads_no_window(monkeypatch):
    sat, loop = _sat(monkeypatch, "none", [WAKE] * 3 + [USER] * 12 + [SILENCE] * 12)
    audio, controls = _wake_then_capture(sat, loop)
    assert audio == ["user"] * 12 + ["silence"] * SILENCE_LIMIT
    assert "ack_skipped_talking" not in _ends(controls)[0]


# ─── 6. one shot; follow-ups never talk through ───────────────────────────


def test_the_talk_through_report_is_one_shot(monkeypatch):
    feed = [WAKE] * 3 + [USER] * 12 + [SILENCE] * 12 + [USER] * 5 + [SILENCE] * 12
    sat, loop = _sat(monkeypatch, "greeting", feed)
    audio, controls = _wake_then_capture(sat, loop, follow_up=True)
    ends = _ends(controls)
    assert [e.get("ack_skipped_talking") for e in ends] == [True, None]
    assert audio.count("user") == 17
    assert sat._wake_prefix == [] and sat._ack_report == {}

