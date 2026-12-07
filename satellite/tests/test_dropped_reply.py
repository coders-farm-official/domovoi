"""TURN-28: a core that stops running answers no keepalive ping, so the
session closes 20-40 s in; with `[listen] response_deadline_sec` above that
the deadline never fired and the person heard nothing. A session that ends
while a capture's reply has yet to start now gets the same apology.
"""

from __future__ import annotations

import asyncio
import logging
import time

from satellite.tests.test_reply_deadline import (  # noqa: F401 — fixtures
    loop,
    quick,
    start_turn,
    turn_sat,
    wait_in_thread,
)
from satellite.tests.test_announce_delivery import _end, receive
from satellite.tests.test_send_queue_lifecycle import client


# ─── TURN-28: a session lost while waiting gets the apology ───────────────


def test_a_session_that_ends_before_any_reply_says_sorry(loop, tmp_path, caplog):
    sounds = tmp_path / "sounds"
    sounds.mkdir()
    (sounds / client.NO_ANSWER_CLIP).write_bytes(b"ID3")
    sat = turn_sat(loop, deadline=60.0)
    start_turn(sat)
    caplog.set_level(logging.WARNING)
    th, out = wait_in_thread(sat)
    time.sleep(0.2)
    sat._on_session_ended()
    th.join(5.0)
    assert not th.is_alive()
    assert out["outcome"] == "done"
    assert out["took"] < 5.0, "long before the 60 s deadline"
    assert sat._played == [(client.NO_ANSWER_CLIP, "no-answer")]
    assert sat._reply_wait_since is None
    assert any("session with the server ended" in r.getMessage() for r in caplog.records)


def test_a_session_ending_after_the_turn_ended_says_nothing_next_turn(loop):
    """A blank capture's bare response_end released the wait; a drop after
    it must not make the NEXT turn's end into an apology."""
    sat = turn_sat(loop, deadline=60.0)
    start_turn(sat)
    sat.response_done.set()          # the core's bare response_end
    assert sat._await_response_with_barge(None) == "done"
    sat._on_session_ended()
    assert sat._reply_dropped is False
    sat.loop = loop
    sat.send_q = asyncio.Queue()
    start_turn(sat)
    sat.response_done.set()
    assert sat._await_response_with_barge(None) == "done"
    assert sat._played == []


def test_a_new_capture_clears_a_stale_drop(loop):
    sat = turn_sat(loop)
    sat._reply_dropped = True
    sat._begin_utterance("wake_word")
    assert sat._reply_dropped is False


def test_after_a_dropped_session_the_next_sessions_bare_end_is_honoured(loop):
    """The apology for a dropped session leaves no abandoned mark: the new
    session's reply counters restarted, so a mark taken from them would
    swallow its first bare response_end (a blank capture, a false wake) and
    keep the room on "thinking", mic closed, for the whole deadline."""
    sat = turn_sat(loop, deadline=60.0)
    start_turn(sat)
    th, out = wait_in_thread(sat)
    time.sleep(0.2)
    sat._on_session_ended()
    th.join(5.0)
    assert out["outcome"] == "done"
    assert sat._abandoned_mark is None
    sat.send_q = asyncio.Queue()                  # a new session is accepted
    start_turn(sat)
    receive(sat, [_end(interrupted=True)])        # its blank capture's end
    assert sat.response_done.is_set(), "the mic reopens"
    t0 = time.monotonic()
    assert sat._await_response_with_barge(None) == "done"
    assert time.monotonic() - t0 < 1.0
    assert sat._played == [], "no second apology"


def test_a_failed_reconnect_keeps_the_drop_for_the_mic_thread(loop):
    """`_on_session_ended` runs again on each failed reconnect, maybe before
    the mic thread has looked: the drop it found stands."""
    sat = turn_sat(loop, deadline=60.0)
    start_turn(sat)
    sat._on_session_ended()
    assert sat._reply_dropped is True
    sat._on_session_ended()                       # a failed reconnect
    assert sat._reply_dropped is True
    assert sat._await_response_with_barge(None) == "done"
    assert sat._reply_dropped is False
