"""The resting ring follows the room's player, outside turns too (1.5.1).

Garage, 2026-12-03 (#1374, "Tell me a short story"): Sleep's Storytime
started the story from its worker (sdk.playback.play_url, then dispatch).
On a synced room that music reaches the satellite as audio on the playout,
with no music_start frame (streaming.send_music_start ->
room_sound.start_music), and the ring was only ever matched to the room's
player at the end of a turn. The story began after "Okay, a bedtime
story…" had ended, so the ring stayed idle (OFF on an XVF3800) through it.

`Satellite._ring_watch_step` (run by the ring-watch thread every
RING_WATCH_SEC) matches the RESTING ring to the player. Pinned here:

* music that starts after the reply has ended shows at once;
* music that starts while the reply is still speaking shows once the
  reply's ring has come to rest, whichever order the two land in;
* the gap between two passages keeps the music look; the end of the story
  (RING_WATCH_OFF_SEC with nothing playing) goes back to idle;
* a turn's ring (listening, thinking, speaking, a call) is never touched;
* with no session open the ring is left alone (the no-server colour stays
  through an outage), and speech over the music never starts the count;
* this satellite's own stream counts too; nothing playing stays idle;
* the watch runs from the room player's start and ends with the satellite.
"""

from __future__ import annotations

import threading
import time

import pytest

from satellite.tests._client_import import import_client

client = import_client()


class Ring:
    def __init__(self, state: str = "idle") -> None:
        self.state = state
        self.history: list[str] = []

    def _go(self, s: str) -> None:
        self.state = s
        self.history.append(s)

    def set_state(self, s: str) -> None:
        self._go(s)

    def set_state_unless(self, unless: str, s: str) -> None:
        if self.state != unless:
            self._go(s)

    def set_state_if(self, expected: str, s: str) -> None:
        if self.state == expected:
            self._go(s)


class RoomPlayer:
    """The room player as the ring asks it: ``music`` is `music_playing`
    (None: can't tell yet), ``open`` its output."""

    def __init__(self, music: bool | None = False, open_: bool = False) -> None:
        self.music = music
        self.open = open_
        self.speaking = False

    @property
    def playing(self) -> bool:
        return self.open

    def music_playing(self) -> bool | None:
        return self.music

    def speech_playing(self) -> bool:
        return self.speaking


def make_sat(ring: str = "idle", *, music: bool | None = False, own_stream: bool = False):
    sat = object.__new__(client.Satellite)
    sat._leds = Ring(ring)
    sat._music_lock = threading.Lock()
    sat._music_proc = None
    sat._music_run = object() if own_stream else None
    sat._room_player = RoomPlayer(music)
    sat.shutdown_event = threading.Event()
    sat.send_q = object()          # a session the core accepted is open
    return sat


def test_a_story_started_after_the_reply_shows_the_music_look() -> None:
    sat = make_sat("idle", music=False)
    sat._ring_watch_step(0.0)
    assert sat._leds.state == "idle"
    sat._room_player.music = True          # the worker's first passage plays
    sat._ring_watch_step(1.0)
    assert sat._leds.state == "music"


@pytest.mark.parametrize("music_first", [True, False])
def test_a_story_started_during_the_reply_shows_once_the_reply_is_over(music_first) -> None:
    """The passage may land while "Okay, a bedtime story…" still plays
    (the ring shows speaking) or just after it ended (the end of the turn
    put the ring at idle, since `music_playing` can't tell music from an
    answer still playing)."""
    sat = make_sat("speaking", music=False)
    if music_first:
        sat._room_player.music = True
        sat._ring_watch_step(0.0)
        assert sat._leds.state == "speaking"      # the turn's ring is its own
        sat._leds.set_state("idle")               # the reply ends
    else:
        sat._leds.set_state("idle")               # the reply ends
        sat._ring_watch_step(0.0)
        assert sat._leds.state == "idle"
        sat._room_player.music = True
    sat._ring_watch_step(1.0)
    assert sat._leds.state == "music"


def test_the_gap_between_passages_keeps_the_look_and_the_end_drops_it() -> None:
    sat = make_sat("idle", music=True)
    sat._ring_watch_step(0.0)
    assert sat._leds.state == "music"
    sat._room_player.music = False                # between two passages
    sat._ring_watch_step(1.0)
    sat._ring_watch_step(1.0 + sat.RING_WATCH_OFF_SEC - 0.5)
    assert sat._leds.state == "music"
    sat._room_player.music = True                 # the next passage
    sat._ring_watch_step(5.0)
    sat._room_player.music = False                # the story is over
    sat._ring_watch_step(6.0)
    assert sat._leds.state == "music"
    sat._ring_watch_step(6.0 + sat.RING_WATCH_OFF_SEC)
    assert sat._leds.state == "idle"


@pytest.mark.parametrize("busy", ["listening", "thinking", "speaking", "dropin", "error"])
def test_a_turns_ring_is_never_touched(busy) -> None:
    sat = make_sat(busy, music=True)
    sat._ring_watch_step(0.0)
    sat._room_player.music = False
    sat._ring_watch_step(100.0)
    assert sat._leds.state == busy and sat._leds.history == []


def test_this_satellites_own_stream_counts_and_nothing_playing_stays_idle() -> None:
    own = make_sat("idle", music=False, own_stream=True)
    own._ring_watch_step(0.0)
    assert own._leds.state == "music"
    quiet = make_sat("idle", music=None)          # a fresh connection: can't tell, output closed
    quiet._ring_watch_step(0.0)
    quiet._ring_watch_step(100.0)
    assert quiet._leds.state == "idle" and quiet._leds.history == []


def test_the_watch_runs_until_the_satellite_stops(monkeypatch) -> None:
    sat = make_sat("idle", music=True)
    monkeypatch.setattr(sat, "RING_WATCH_SEC", 0.01, raising=False)
    t = threading.Thread(target=sat._watch_resting_ring, daemon=True)
    t.start()
    deadline = time.monotonic() + 2.0
    while sat._leds.state != "music" and time.monotonic() < deadline:
        time.sleep(0.01)
    assert sat._leds.state == "music"
    sat.shutdown_event.set()
    t.join(timeout=2.0)
    assert not t.is_alive()


def test_the_watch_starts_with_the_room_player() -> None:
    import inspect

    src = inspect.getsource(client.Satellite)
    start = src.index("self._room_player.start()")
    assert "target=self._watch_resting_ring" in src[start:start + 300]


def test_an_outage_never_covers_the_no_server_colour() -> None:
    """The core goes down while the story plays: the room socket resets and
    the output closes, but the ring now shows the no-server colour, drawn
    once, and must keep it until the reconnect repaints."""
    sat = make_sat("idle", music=True)
    sat._ring_watch_step(0.0)
    assert sat._leds.state == "music"
    sat.send_q = None                             # the session is gone
    sat._room_player.music = None                 # the timeline was reset
    for t in (1.0, 5.0, 10.0, 60.0):
        sat._ring_watch_step(t)
    assert sat._leds.state == "music" and sat._leds.history == ["music"]
    sat._ring_music_gone_since = 123.0
    sat._ring_watch_step(200.0)
    assert sat._ring_music_gone_since is None


def test_speech_over_the_music_keeps_the_look() -> None:
    """An announcement or another device's reply on the playout over the
    music: `music_playing` says False while it covers the buffer's end, so
    the watch waits for it, however long, and starts no count."""
    sat = make_sat("idle", music=True)
    sat._ring_watch_step(0.0)
    sat._room_player.music = False
    sat._room_player.speaking = True
    for t in (1.0, 5.0, 30.0):
        sat._ring_watch_step(t)
    assert sat._leds.state == "music"
    sat._room_player.speaking = False
    sat._room_player.music = True                 # the music under it again
    sat._ring_watch_step(31.0)
    assert sat._leds.state == "music" and sat._leds.history == ["music"]
