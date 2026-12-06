"""Talking straight through the wake word: "Domovoi, play X" in one breath.

The wake acknowledgement plays BEFORE the capture and drops everything the
mic hears under it (test_wake_ack.py; the 2026-09-28 office satellite that
answered its own "Back so soon?"). Someone who doesn't pause after the wake
word lost the whole command under the greeting. Now, before anything plays,
the satellite reads what the mic heard since the wake word
(`_post_wake_window`): a guard of `_TALK_GUARD_FRAMES` (180 ms, where the
wake word's own last syllable and echo are) and then `_TALK_WINDOW_FRAMES`
(180 ms) that decide:

* still talking (`_TALK_MIN_VOICED` voiced frames among the deciding 6):
  nothing plays - no greeting, no chime - and the capture opens at once
  with every window frame as its start; `utterance_end` says
  `ack_skipped_talking`, and no `ack_before_capture`;
* a pause (a breath, the wake word's tail then silence, a ~300 ms gap):
  the acknowledgement plays as before and everything under it is dropped;
* a sound playing (this device's reply draining, the room player): its
  echo is not evidence - no decision, the acknowledgement as before;
* music was playing (stopped locally): the decision is made on frames read
  after the stop, a talker gets no chime, and no frame is kept;
* the counts: voiced frames dropped under an acknowledgement, in its log
  line and as `ack_voiced_frames` on `utterance_end`.

Nothing is ever recorded while something plays. Through the real
`_wait_for_wake` -> `_stream_capture` path, with test_wake_ack's mic in time.
SAT-23 with a talk-through prefix: test_false_wake.py.
"""

from __future__ import annotations

import logging
import types

from satellite.tests import test_wake_ack as wa
from satellite.tests.test_wake_ack import (
    SILENCE, SILENCE_LIMIT, TAIL, USER, WAKE, _sat, _wake_then_capture,
    client,
)

G = client._TALK_GUARD_FRAMES
W = client._TALK_WINDOW_FRAMES
N = G + W                  # frames the window reads before deciding
TAILN = client._ACK_TAIL_FRAMES
QUEUED = wa._frame(4000)   # speech that piled up in the queue (a claim wait)


def _ends(controls):
    return [c for c in controls if c["type"] == "utterance_end"]


# ─── 1. talking straight through ──────────────────────────────────────────


def test_talking_straight_through_plays_nothing_and_keeps_the_frames(monkeypatch, caplog):
    sat, loop = _sat(monkeypatch, "greeting", [WAKE] * 3 + [USER] * 16 + [SILENCE] * 12)
    with caplog.at_level(logging.INFO, logger="satellite"):
        audio, controls = _wake_then_capture(sat, loop)

    assert sat.players == []                       # no greeting, no chime
    # Every word after the wake word reaches the core, once, in order: the
    # window's frames (guard included) open the capture and the loop reads
    # on after them.
    assert audio == ["user"] * 16 + ["silence"] * SILENCE_LIMIT
    (end,) = _ends(controls)
    assert end["greeting_played"] is False
    assert "ack_before_capture" not in end and "greeting_clip" not in end
    assert end["ack_skipped_talking"] is True
    assert "ack_voiced_frames" not in end
    # Honest counts: the prefix's frames are judged like the loop's.
    assert end["first_voiced_frame"] == 0
    assert end["voiced_frames"] == 16
    assert end["frames"] == 16 + SILENCE_LIMIT
    assert f"still talking after the wake word ({W} of the last {W}" in caplog.text
    assert f"with the {N} frames heard since the wake word" in caplog.text
    assert f"talked through the wake ack ({N}-frame start)" in caplog.text


def test_the_prefix_is_exactly_the_queued_post_wake_frames(monkeypatch):
    """Frames that piled up after the wake word (a claim wait) are the
    window and the capture's start - every one, ahead of what the mic
    hears next, none twice."""
    monkeypatch.setitem(wa._NAMES, QUEUED, "queued")
    sat, loop = _sat(monkeypatch, "chime", [WAKE] * 3 + [USER] * 4 + [SILENCE] * 12)
    stop = sat._stop_music

    def stop_with_backlog():
        stop()
        sat.raw_q.hear([QUEUED] * (N + 2))

    sat._stop_music = stop_with_backlog
    audio, controls = _wake_then_capture(sat, loop)

    assert sat.players == []
    assert audio == ["queued"] * (N + 2) + ["user"] * 4 + ["silence"] * SILENCE_LIMIT
    # The queue already held the window: no top-up read before deciding.
    reads = [e for e in sat.events if e[0] == "read"]
    assert reads[:4] == [("read", "wake")] * 3 + [("read", "user")]
    assert _ends(controls)[0]["ack_skipped_talking"] is True


def test_the_window_is_the_queue_topped_up_to_guard_plus_window(monkeypatch):
    sat, loop = _sat(monkeypatch, "greeting", [])
    loop.close()
    sat.raw_q.hear([QUEUED] * 5)
    assert sat._post_wake_window() == [QUEUED] * 5 + [SILENCE] * (N - 5)
    sat.raw_q.hear([QUEUED] * (N + 1))
    assert sat._post_wake_window() == [QUEUED] * (N + 1)        # no read


def test_the_wake_words_own_tail_then_silence_is_a_pause(monkeypatch):
    """The model fires while "Domovoi" is still ending: its last frames
    (here 5 loud ones) land in the guard. Silence follows - they are
    waiting for the greeting, and get it."""
    feed = [WAKE] * 3 + [WAKE] * 5 + [TAIL] * (N - 5 + TAILN) + [USER] * 10 + [SILENCE] * 12
    sat, loop = _sat(monkeypatch, "greeting", feed)
    audio, controls = _wake_then_capture(sat, loop)
    assert [p.argv[0] for p in sat.players] == ["mpg123"]
    assert audio == ["user"] * 10 + ["silence"] * SILENCE_LIMIT
    end = _ends(controls)[0]
    assert end["greeting_played"] is True and "ack_skipped_talking" not in end


def test_a_breath_is_not_talking(monkeypatch):
    """Two voiced frames (60 ms) among the deciding 180 ms: a breath, not a
    word in progress. The greeting plays."""
    feed = [WAKE] * 3 + [TAIL] * G + [USER] * 2 + [TAIL] * (W - 2 + TAILN) \
        + [USER] * 10 + [SILENCE] * 12
    sat, loop = _sat(monkeypatch, "greeting", feed)
    audio, controls = _wake_then_capture(sat, loop)
    assert [p.argv[0] for p in sat.players] == ["mpg123"]
    assert audio == ["user"] * 10 + ["silence"] * SILENCE_LIMIT
    end = _ends(controls)[0]
    assert end["greeting_played"] is True and "ack_skipped_talking" not in end


def test_three_voiced_frames_at_the_end_of_the_window_are_talking(monkeypatch):
    feed = [WAKE] * 3 + [TAIL] * (N - 3) + [USER] * 13 + [SILENCE] * 12
    sat, loop = _sat(monkeypatch, "greeting", feed)
    audio, controls = _wake_then_capture(sat, loop)
    assert sat.players == []
    # The whole window is kept, its quiet start included.
    assert audio == ["tail"] * (N - 3) + ["user"] * 13 + ["silence"] * SILENCE_LIMIT
    end = _ends(controls)[0]
    assert end["ack_skipped_talking"] is True
    assert (end["first_voiced_frame"], end["voiced_frames"]) == (N - 3, 13)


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
    those frames (here the player's 70 per wait, all voiced) are dropped,
    counted, never sent - and never become a talk-through prefix."""
    sat, loop = _sat(monkeypatch, "greeting", wa._feed(), frames=70, calls=3)
    audio, controls = _wake_then_capture(sat, loop)
    assert "greeting" not in audio
    assert audio == ["user"] * 10 + ["silence"] * SILENCE_LIMIT
    end = _ends(controls)[0]
    assert end["ack_voiced_frames"] == 210
    assert "ack_skipped_talking" not in end
    assert sat._wake_prefix == [] and sat._ack_report == {}


def test_a_wake_while_this_devices_reply_drains_keeps_and_trusts_nothing(monkeypatch, caplog):
    """The reply is still coming out of the speaker (draining) when the
    wake word fires: its echo would pass the window as talking. No window
    is read at all (no 360 ms wait for nothing), no frame is kept - the
    greeting plays as before and the capture hears what follows."""
    feed = [WAKE] * 3 + [TAIL] * TAILN + [USER] * 10 + [SILENCE] * 12
    sat, loop = _sat(monkeypatch, "greeting", feed)
    sat._playback_idle.clear()
    with caplog.at_level(logging.INFO, logger="satellite"):
        audio, controls = _wake_then_capture(sat, loop)
    assert [p.argv[0] for p in sat.players] == ["mpg123"]
    ev = sat.events
    tail_reads = [i for i, e in enumerate(ev) if e == ("read", "tail")]
    assert len(tail_reads) == TAILN and tail_reads[0] > ev.index(("spawn", "mpg123"))
    assert audio == ["user"] * 10 + ["silence"] * SILENCE_LIMIT
    end = _ends(controls)[0]
    assert "ack_skipped_talking" not in end and end["greeting_played"] is True


def test_a_reply_that_starts_mid_window_keeps_and_trusts_nothing(monkeypatch, caplog):
    """The window was being read (the person talking) when a reply began
    to play: what follows in the mic may be its echo. Nothing is kept or
    trusted - the greeting path is taken, and the capture holds only what
    came after it."""
    feed = [WAKE] * 3 + [USER] * (N + TAILN) + [USER] * 10 + [SILENCE] * 12
    sat, loop = _sat(monkeypatch, "greeting", feed)
    mic_get = sat.raw_q.get
    users = []

    def get(block=True, timeout=None):
        frame = mic_get(block, timeout)
        if frame == USER:
            users.append(frame)
            if len(users) == W:            # halfway through the window
                sat.playback_active.set()
        return frame

    sat.raw_q.get = get
    with caplog.at_level(logging.INFO, logger="satellite"):
        audio, controls = _wake_then_capture(sat, loop)
    assert [p.argv[0] for p in sat.players] == ["mpg123"]
    assert audio == ["user"] * 10 + ["silence"] * SILENCE_LIMIT
    end = _ends(controls)[0]
    assert "ack_skipped_talking" not in end and end["greeting_played"] is True
    assert "no talk-through check (a sound was playing)" in caplog.text


def test_room_audio_still_audible_gets_the_chime(monkeypatch):
    """The room player's music is not stopped by `_stop_music`: what the
    mic hears is still music, so it is no evidence of talking."""
    feed = [WAKE] * 3 + [USER] * TAILN + [USER] * 10 + [SILENCE] * 12
    sat, loop = _sat(monkeypatch, "chime", feed)
    sat._room_player = types.SimpleNamespace(
        playing=True, speech_playing=lambda: False, music_playing=lambda: True,
    )
    sat._room_yield = lambda: None
    audio, controls = _wake_then_capture(sat, loop)
    assert [p.argv[0] for p in sat.players] == ["aplay"]
    assert audio[:10] == ["user"] * 10
    assert "ack_skipped_talking" not in _ends(controls)[0]


# ─── 4. a ~300 ms gap after the wake word ─────────────────────────────────


def test_a_300_ms_gap_then_speech_is_a_pause(monkeypatch):
    """The choice (see _TALK_GUARD_FRAMES): someone silent for 300 ms after
    the wake word has spoken in only 2 of the 6 deciding frames (180-360 ms
    after the fire), so the satellite sees a pause and greets. What they
    say under the greeting is dropped, as it always was; the capture hears
    what follows."""
    gap = 300 // client.FRAME_MS
    feed = [WAKE] * 3 + [SILENCE] * gap + [USER] * 20 + [SILENCE] * 12
    sat, loop = _sat(monkeypatch, "greeting", feed, frames=40)
    audio, controls = _wake_then_capture(sat, loop)
    assert [p.argv[0] for p in sat.players] == ["mpg123"]
    end = _ends(controls)[0]
    assert end["greeting_played"] is True and "ack_skipped_talking" not in end
    # The window read the 10 silent frames and 2 words; the tail 7 more.
    assert audio == ["user"] * (20 - (N - gap) - TAILN) + ["silence"] * SILENCE_LIMIT


# ─── 5. music was playing ─────────────────────────────────────────────────


def test_music_and_talking_gets_no_chime_and_keeps_nothing(monkeypatch, caplog):
    """`chime` mode plays the chime after stopping music - unless they are
    talking after the stop. Nothing is kept: the capture opens at once with
    what comes next."""
    sat, loop = _sat(monkeypatch, "chime", [WAKE] * 3 + [USER] * (N + 4) + [SILENCE] * 12,
                     music=True)
    with caplog.at_level(logging.INFO, logger="satellite"):
        audio, controls = _wake_then_capture(sat, loop)
    assert ("music-stopped", "mpg123") in sat.events
    assert sat.players == []
    assert audio == ["user"] * 4 + ["silence"] * SILENCE_LIMIT
    end = _ends(controls)[0]
    assert end["ack_skipped_talking"] is True and "ack_before_capture" not in end
    assert "without them (music was playing)" in caplog.text


def test_music_heard_while_stopping_is_not_talking(monkeypatch):
    """What queued while the music played and was being stopped (here
    loud, voiced frames) is dropped unjudged; a quiet room after the stop
    gets the chime."""
    monkeypatch.setitem(wa._NAMES, QUEUED, "queued")
    sat, loop = _sat(monkeypatch, "chime", wa._feed(), music=True)
    stop = sat._stop_music

    def stop_slowly():
        sat.raw_q.hear([QUEUED] * 40)       # music, through the mic
        stop()

    sat._stop_music = stop_slowly
    audio, controls = _wake_then_capture(sat, loop)
    assert [p.argv[0] for p in sat.players] == ["aplay"]
    assert "queued" not in audio
    assert audio == ["user"] * 10 + ["silence"] * SILENCE_LIMIT
    assert _ends(controls)[0]["ack_before_capture"] is True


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
    feed = [WAKE] * 3 + [USER] * 16 + [SILENCE] * 12 + [USER] * 5 + [SILENCE] * 12
    sat, loop = _sat(monkeypatch, "greeting", feed)
    audio, controls = _wake_then_capture(sat, loop, follow_up=True)
    ends = _ends(controls)
    assert [e.get("ack_skipped_talking") for e in ends] == [True, None]
    assert audio.count("user") == 21
    assert sat._wake_prefix == [] and sat._ack_report == {}
