"""The ring goes back to music, not idle, at the end of a turn over music.

SAT-21, a live voice run on 1.5.0: "hey jarvis", "play ember waltz", then
"what time is it" said over the music. After the play reply the ring went
speaking -> idle, and after the time answer thinking -> idle, though the
room player was still playing: on an XVF3800 idle is OFF, so the ring went
dark over the music. The end-of-turn transitions went straight to "idle"
without asking `_music_holds_ring`. Expected: music -> listening -> music.

Pinned here, with the music held by the room player (or this satellite's
own stream between retries) and, as the control, with nothing playing:

* a spoken reply ending (the release `response_end` defers until the
  speaker drains, fired by the playback thread);
* a reply with no speech left to drain ending while the ring shows
  thinking (released by `response_end` itself);
* a turn that went wrong or came back empty: an `error` frame, a capture
  the core ignored, the reply deadline giving up, the error clip's end;
* a capture that is already "listening" is never downgraded;
* an answer on the room's synced playout: music under an answer still
  playing shows once the answer ends, an answer alone is not music, a new
  turn keeps its ring, and a Pi reply that closed the room output for a
  moment still ends on the music.
"""

from __future__ import annotations

import queue
import threading
import time
import types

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

    def resync(self) -> None:
        pass


class FakeOut:
    """sounddevice.RawOutputStream: write() takes a twentieth of the audio's
    duration."""

    def __init__(self, samplerate, channels, dtype, device) -> None:
        self.rate = samplerate
        self.latency = 0.01

    def start(self) -> None:
        pass

    def write(self, chunk: bytes) -> None:
        time.sleep(len(chunk) / (self.rate * 2) / 20)

    def stop(self) -> None:
        pass

    def close(self) -> None:
        pass


class FakeRoomPlayer:
    """The room player as far as the ring asks it. ``music``: what
    `music_playing` says (None: can't tell yet); ``open``: its output is
    open; ``speaking``: the room's playout is saying something."""

    def __init__(self, *, music: bool | None, open_: bool | None = None,
                 speaking: bool = False) -> None:
        self.music = music
        self.open = bool(music) if open_ is None else open_
        self.speaking = speaking

    @property
    def playing(self) -> bool:
        return self.open

    def music_playing(self) -> bool | None:
        return self.music

    def speech_playing(self) -> bool:
        return self.speaking

    def release_output(self, hold_s: float = 0.5) -> None:
        self.open = False


def make_sat(monkeypatch, *, music: str | None, ring: str = "speaking"):
    """A satellite with no sound card. ``music``: "room" (the room player
    is playing), "retry" (this satellite's own stream, between two spawns
    of a retried mpg123), or None (nothing plays)."""
    monkeypatch.setattr(
        client, "sd", types.SimpleNamespace(RawOutputStream=FakeOut), raising=False,
    )
    sat = object.__new__(client.Satellite)
    sat.cfg = types.SimpleNamespace(
        device=types.SimpleNamespace(playback_sample_rate=None),
        tts_playback_gain=1.0, output_device=None, music_alsa_device="default",
        response_deadline_sec=10.0,
    )
    for name in (
        "shutdown_event", "playback_active", "stop_playback", "dropin_active",
        "response_done", "expect_followup", "_response_audio_received",
    ):
        setattr(sat, name, threading.Event())
    sat._playback_idle = threading.Event()
    sat._playback_idle.set()
    sat.playback_q = queue.Queue()
    sat._leds = Ring(ring)
    sat._post_playback_state = None
    sat._prebuffer_active = False
    sat._abandoned_mark = None
    sat._turn_capturing = False
    sat._response_starts = 1
    sat._music_lock = threading.Lock()
    sat._music_proc = None
    sat._music_run = object() if music == "retry" else None
    sat._room_player = FakeRoomPlayer(music=music == "room")
    return sat


REST = [("room", "music"), ("retry", "music"), (None, "idle")]


@pytest.mark.parametrize(("music", "rest"), REST)
def test_a_spoken_reply_ends_on_the_music(monkeypatch, music, rest):
    """The play reply: response_end defers the release until the speaker has
    played the last chunk, and the playback thread then settles the ring."""
    sat = make_sat(monkeypatch, music=music)
    sat.playback_active.set()                       # response_start
    sat._response_audio_received.set()
    chunk = b"\x01\x00" * 1600                      # 0.1 s at 16 kHz
    for _ in range(3):
        sat.playback_q.put((16000, chunk))
    t = threading.Thread(target=sat._playback_thread_run, daemon=True)
    t.start()
    try:
        sat._handle_text_frame({"type": "response_end"})
        assert sat._post_playback_state == "idle"   # deferred to the drain
        assert sat.response_done.wait(3)
    finally:
        sat.shutdown_event.set()
        t.join(3)
    assert sat._leds.state == rest
    assert sat._leds.history[-1] == rest


@pytest.mark.parametrize(("music", "rest"), REST)
def test_a_thinking_answer_ends_on_the_music(monkeypatch, music, rest):
    """The time answer: the ring showed thinking and no speech is left to
    drain, so response_end releases the turn itself."""
    sat = make_sat(monkeypatch, music=music, ring="thinking")
    sat.playback_active.set()
    sat._handle_text_frame({"type": "response_end"})
    assert sat.response_done.is_set()
    assert sat._leds.state == rest


@pytest.mark.parametrize(("music", "rest"), REST)
def test_an_empty_turn_ends_on_the_music(monkeypatch, music, rest):
    """A capture the core took for background talk: no reply at all."""
    sat = make_sat(monkeypatch, music=music, ring="thinking")
    sat._handle_text_frame({"type": "response_end", "ignored": True})
    assert sat.response_done.is_set()
    assert sat._leds.state == rest


@pytest.mark.parametrize(("music", "rest"), REST)
def test_a_failed_turn_ends_on_the_music(monkeypatch, music, rest):
    """An error frame mid-turn: the error ring, then back to rest."""
    sat = make_sat(monkeypatch, music=music, ring="thinking")
    sat._handle_text_frame({"type": "error", "message": "database unreachable"})
    assert sat.response_done.is_set()
    assert sat._leds.history[-2:] == ["error", rest]


@pytest.mark.parametrize(("music", "rest"), REST)
def test_a_turn_the_reply_deadline_gave_up_on_ends_on_the_music(monkeypatch, music, rest):
    sat = make_sat(monkeypatch, music=music, ring="thinking")
    sat._reply_wait_since = time.monotonic() - 11.0
    sat._reply_activity_at = None
    sat._drain_mic = lambda: None
    played: list[str] = []
    monkeypatch.setattr(
        client.Satellite, "_play_canned_mp3",
        lambda self, clip, label: played.append(label), raising=True,
    )
    monkeypatch.setattr(client, "_resolve_sound", lambda name: types.SimpleNamespace(
        is_file=lambda: True,
    ))
    sat._reply_deadline_expired(None)
    assert played == ["no-answer"]
    assert sat.response_done.is_set()
    assert sat._leds.state == rest


@pytest.mark.parametrize(("music", "rest"), REST)
def test_the_error_clip_ends_on_the_music(monkeypatch, music, rest, tmp_path):
    clip = tmp_path / "no-answer.mp3"
    clip.write_bytes(b"ID3")
    sat = make_sat(monkeypatch, music=music, ring="thinking")
    sat.__dict__["_platform_seams"] = types.SimpleNamespace(audio_out=types.SimpleNamespace(
        mp3_argv=lambda device, path, gain: ["mpg123", path],
    ))
    monkeypatch.setattr(
        client.subprocess, "run",
        lambda *a, **k: types.SimpleNamespace(returncode=0, stderr=b""),
    )
    sat._play_canned_mp3(clip, "no-answer")
    assert sat._leds.history[-2:] == ["error", rest]


def test_a_capture_already_listening_is_not_downgraded(monkeypatch):
    """Barge-in: the mic thread moved the ring to listening before the
    receiver handled response_end; music or not, it stays listening."""
    sat = make_sat(monkeypatch, music="room", ring="listening")
    sat._handle_text_frame({"type": "response_end", "interrupted": True})
    assert sat._leds.state == "listening"


def test_music_listening_music(monkeypatch):
    """The whole sequence from the report: music, the wake (listening), the
    answer (thinking), back to music."""
    sat = make_sat(monkeypatch, music="room", ring="music")
    sat._leds.set_state("listening")
    sat._leds.set_state("thinking")
    sat.playback_active.set()
    sat._handle_text_frame({"type": "response_end"})
    assert sat._leds.history == ["listening", "thinking", "music"]


# ── an answer on the room's synced playout ──────────────────────────────


def _wait(cond, timeout: float = 3.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return cond()


def room_sat(monkeypatch, rp: FakeRoomPlayer, ring: str = "thinking"):
    monkeypatch.setattr(client.Satellite, "RING_RECHECK_POLL_SEC", 0.01)
    monkeypatch.setattr(client.Satellite, "RING_RECHECK_SETTLE_SEC", 0.01)
    sat = make_sat(monkeypatch, music=None, ring=ring)
    sat._room_player = rp
    return sat


def test_music_under_an_answer_still_playing_shows_once_the_answer_ends(monkeypatch):
    """The core streams the answer faster than it plays: at response_end the
    room is still speaking, and music under it can't be told from it yet.
    Once the answer is over the room player can tell, and the ring follows."""
    rp = FakeRoomPlayer(music=False, open_=True, speaking=True)
    sat = room_sat(monkeypatch, rp)
    sat._handle_text_frame({"type": "response_end"})
    try:
        assert sat._leds.state == "idle"
        rp.speaking, rp.music = False, True
        assert _wait(lambda: sat._leds.state == "music")
    finally:
        sat.shutdown_event.set()


def test_an_answer_alone_on_the_playout_is_not_music(monkeypatch):
    """The output stays open a moment after an answer with no music: the
    ring goes to idle and stays there."""
    rp = FakeRoomPlayer(music=False, open_=True, speaking=True)
    sat = room_sat(monkeypatch, rp)
    sat._handle_text_frame({"type": "response_end"})
    try:
        rp.speaking = False
        time.sleep(0.2)
        assert sat._leds.history[-1] == "idle"
        assert "music" not in sat._leds.history
    finally:
        sat.shutdown_event.set()


def test_the_recheck_leaves_a_new_turn_alone(monkeypatch):
    """A wake word over the answer: the next capture owns the ring when the
    answer ends."""
    rp = FakeRoomPlayer(music=False, open_=True, speaking=True)
    sat = room_sat(monkeypatch, rp)
    sat._handle_text_frame({"type": "response_end"})
    try:
        sat._leds.set_state("listening")
        rp.speaking, rp.music = False, True
        time.sleep(0.2)
        assert sat._leds.state == "listening"
    finally:
        sat.shutdown_event.set()


def test_music_stopped_while_the_answer_played_goes_back_to_idle(monkeypatch):
    rp = FakeRoomPlayer(music=True, speaking=True)
    sat = room_sat(monkeypatch, rp)
    sat._handle_text_frame({"type": "response_end"})
    try:
        assert sat._leds.state == "music"
        rp.speaking, rp.music, rp.open = False, False, False
        assert _wait(lambda: sat._leds.state == "idle")
    finally:
        sat.shutdown_event.set()


@pytest.mark.parametrize(("open_", "rest"), [(True, "music"), (False, "idle")])
def test_before_the_room_player_can_tell_its_open_output_counts(monkeypatch, open_, rest):
    """A fresh room-audio connection (no clock fit yet): the output being
    open is the best answer there is, as before."""
    sat = room_sat(monkeypatch, FakeRoomPlayer(music=None, open_=open_))
    sat._handle_text_frame({"type": "response_end"})
    assert sat._leds.state == rest


def test_a_pi_reply_that_closed_the_room_output_still_ends_on_the_music(monkeypatch):
    """On a Pi a local reply makes the room player give up the speaker
    (`release_output`); its music is still queued, and still music."""
    rp = FakeRoomPlayer(music=True)
    rp.release_output()
    sat = room_sat(monkeypatch, rp, ring="speaking")
    sat._handle_text_frame({"type": "response_end"})
    assert sat._leds.state == "music"
