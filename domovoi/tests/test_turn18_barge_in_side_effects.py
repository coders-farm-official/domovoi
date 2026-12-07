"""TURN-18 (F-V019): a barge-in over a short reply stops what the reply
was about to do.

A single-sentence reply used to be on the socket whole — its audio, its
response_end and the response_end's `pi_action` — before the satellite had
played its first word, so a barge-in on that word cancelled nothing:
"fix the wifi" still reassociated, "play ember waltz" still started the
music, and the turn said interrupted:false. A reply whose turn changes
something now ends its turn only once its audio has played (plus
REPLY_EFFECT_GRACE_SEC); a barge-in in that wait interrupts the turn, and
a music start it announced is undone.
"""

from __future__ import annotations

import io
import json
import time
import types
import wave
from contextlib import asynccontextmanager

import pytest
from fastapi.testclient import TestClient

from domovoi import streaming
from domovoi.config import settings
from domovoi.main import app
from domovoi.models import Response
from domovoi.streaming import StreamSession, _reply_effects

RATE = 16_000


@asynccontextmanager
async def _fake_session_scope():
    yield None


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
    # A short grace keeps the un-barged tests quick.
    monkeypatch.setattr(streaming, "REPLY_EFFECT_GRACE_SEC", 0.2)


def _wav(seconds: float) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(b"\x01\x00" * int(RATE * seconds))
    return buf.getvalue()


class _Whisper:
    def __init__(self, text: str) -> None:
        self._text = text

    async def transcribe(self, pcm: bytes) -> str:
        return self._text

    async def transcribe_wav_bytes(self, wav: bytes) -> str:
        return self._text


class _TTS:
    def __init__(self, seconds: float) -> None:
        self._wav = _wav(seconds)

    async def synthesize(self, text, *, engine=None, voice=None) -> bytes:
        return self._wav


def _patch(monkeypatch, response: Response, *, heard: str, seconds: float) -> None:
    monkeypatch.setattr("domovoi.streaming.get_whisper_client", lambda: _Whisper(heard))
    monkeypatch.setattr("domovoi.streaming.session_scope", _fake_session_scope)
    monkeypatch.setattr(settings, "mpd_http_base", "http://test.local")
    monkeypatch.setattr("domovoi.streaming.get_tts_client", lambda: _TTS(seconds))

    async def fake_route(intent, ctx, session):
        return response

    monkeypatch.setattr("domovoi.streaming.route", fake_route)


def _hello(ws, room_id: str) -> None:
    ws.send_text(json.dumps({"type": "hello", "room_id": room_id}))
    assert ws.receive_json()["type"] == "ready"


def _say(ws) -> None:
    ws.send_text(json.dumps({"type": "utterance_start", "trigger": "wake_word"}))
    ws.send_bytes(b"\x00" * 1024)
    ws.send_text(json.dumps({"type": "utterance_end"}))


# Frames a room may get beside the turn's (the household's default wake
# word pushed after a hello, the slow-turn beat): not what these tests
# are about.
_ASIDE = {"set_wake_word", "working"}


def _until_audio(ws) -> None:
    """Through the transcript and response_start to the reply's first
    audio chunk — the moment a barge-in lands in the report."""
    assert _next_json(ws)["type"] == "transcript"
    assert _next_json(ws)["type"] == "response_start"
    while True:
        msg = ws.receive()
        if msg.get("bytes") is not None:
            return
        assert json.loads(msg["text"])["type"] in _ASIDE, msg


def _next_json(ws) -> dict:
    """The next text frame of the turn, skipping any audio still queued."""
    while True:
        msg = ws.receive()
        if msg.get("text") is not None:
            frame = json.loads(msg["text"])
            if frame.get("type") not in _ASIDE:
                return frame


def _wifi() -> Response:
    return Response(
        text="OK, reconnecting to the wifi now.", matched_handler="wifi",
        matched_path="fast", online=True, pi_action="reassociate_wifi",
    )


def _play(url: str) -> Response:
    """A start that replaced the queue, as MusicHandler._play marks it."""
    return Response(
        text="Playing ember waltz.", matched_handler="music", matched_path="fast",
        online=True, music_action="start", music_stream_url=url, replaced_queue=True,
    )


def _next(url: str) -> Response:
    """Next / previous / resume (MusicHandler._simple_ack): a start on the
    queue the room already had."""
    return Response(
        text="Next track.", matched_handler="music", matched_path="fast",
        online=True, music_action="start", music_stream_url=url,
    )


def _slow_stream(monkeypatch):
    """send_music_start's stream wait, held until cancelled."""
    import asyncio
    import threading

    from domovoi.clients import mpd as mpd_module

    entered, cancelled = threading.Event(), threading.Event()

    async def slow(room_id, stream_url=None, *, timeout=None):
        entered.set()
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return True

    monkeypatch.setattr(mpd_module, "ensure_stream_serving", slow)
    return entered, cancelled


def test_barge_on_first_chunk_drops_pi_action(monkeypatch: pytest.MonkeyPatch) -> None:
    """The report's case: the barge-in arrives on the reply's first chunk,
    every byte of the reply already sent. No pi_action, interrupted."""
    _patch(monkeypatch, _wifi(), heard="fix the wifi", seconds=1.0)
    with TestClient(app) as client:
        with client.websocket_connect("/v1/stream/kitchen") as ws:
            _hello(ws, "kitchen")
            _say(ws)
            _until_audio(ws)
            ws.send_text(json.dumps({"type": "barge_in"}))
            end = _next_json(ws)
            assert end["type"] == "response_end"
            assert end["interrupted"] is True
            assert "pi_action" not in end


def test_unbarged_reply_still_sends_pi_action_after_it_played(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch(monkeypatch, _wifi(), heard="fix the wifi", seconds=0.8)
    with TestClient(app) as client:
        with client.websocket_connect("/v1/stream/kitchen") as ws:
            _hello(ws, "kitchen")
            _say(ws)
            _until_audio(ws)
            t0 = time.monotonic()
            end = _next_json(ws)
            waited = time.monotonic() - t0
            assert end["type"] == "response_end"
            assert end["interrupted"] is False
            assert end["pi_action"] == "reassociate_wifi"
            # Held for the reply to be heard: its audio and the grace.
            assert waited >= 0.6, waited


def test_reply_shorter_than_the_prebuffer_is_not_held(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A reply that only starts playing on its response_end can't be
    barged before it: holding the end would hold the reply."""
    _patch(monkeypatch, _wifi(), heard="fix the wifi", seconds=0.2)
    monkeypatch.setattr(streaming, "REPLY_EFFECT_GRACE_SEC", 5.0)
    with TestClient(app) as client:
        with client.websocket_connect("/v1/stream/kitchen") as ws:
            _hello(ws, "kitchen")
            _say(ws)
            _until_audio(ws)
            t0 = time.monotonic()
            end = _next_json(ws)
            assert time.monotonic() - t0 < 2.0
            assert end["pi_action"] == "reassociate_wifi"


def test_plain_reply_is_not_held(monkeypatch: pytest.MonkeyPatch) -> None:
    response = Response(text="It's three o'clock.", matched_handler="clock",
                        matched_path="fast", online=True)
    _patch(monkeypatch, response, heard="what time is it", seconds=1.5)
    monkeypatch.setattr(streaming, "REPLY_EFFECT_GRACE_SEC", 5.0)
    with TestClient(app) as client:
        app.state.resumable_music.pop("den", None)
        with client.websocket_connect("/v1/stream/den") as ws:
            _hello(ws, "den")
            _say(ws)
            _until_audio(ws)
            t0 = time.monotonic()
            end = _next_json(ws)
            assert end["type"] == "response_end"
            assert time.monotonic() - t0 < 2.0


def test_barge_over_play_reply_starts_no_music(monkeypatch: pytest.MonkeyPatch) -> None:
    """"play ember waltz", talked over: no music_start, and the room's
    resume entry (music from before, whose queue this turn replaced) is
    gone, so the barge-in turn's end does not auto-resume the new song."""
    url = "http://test.local:8001"
    _patch(monkeypatch, _play(url), heard="play ember waltz", seconds=1.0)
    with TestClient(app) as client:
        app.state.resumable_music["office"] = url
        app.state.pending_music_start.pop("office", None)
        with client.websocket_connect("/v1/stream/office") as ws:
            _hello(ws, "office")
            _say(ws)
            _until_audio(ws)
            ws.send_text(json.dumps({"type": "barge_in"}))
            end = _next_json(ws)
            assert end["type"] == "response_end" and end["interrupted"] is True
            ws.send_text(json.dumps({"type": "ping"}))
            assert _next_json(ws) == {"type": "pong"}, "no music_start after the end"
        assert "office" not in app.state.resumable_music
        assert "office" not in app.state.pending_music_start


def test_barge_leaves_music_someone_else_started(monkeypatch: pytest.MonkeyPatch) -> None:
    """A cast from the dashboard during the reply armed its own handshake:
    that music is not this turn's to stop."""
    url = "http://test.local:8001"
    _patch(monkeypatch, _play(url), heard="play ember waltz", seconds=1.0)
    with TestClient(app) as client:
        app.state.resumable_music["attic"] = url
        app.state.pending_music_start.pop("attic", None)
        with client.websocket_connect("/v1/stream/attic") as ws:
            _hello(ws, "attic")
            _say(ws)
            _until_audio(ws)
            other = {"url": url, "task": None}
            app.state.pending_music_start["attic"] = other
            ws.send_text(json.dumps({"type": "barge_in"}))
            end = _next_json(ws)
            assert end["interrupted"] is True
        assert app.state.resumable_music.get("attic") == url
        assert app.state.pending_music_start.get("attic") is other
        app.state.pending_music_start.pop("attic", None)


def test_unbarged_play_still_starts(monkeypatch: pytest.MonkeyPatch) -> None:
    url = "http://test.local:8002"
    _patch(monkeypatch, _play(url), heard="play ember waltz", seconds=0.8)
    with TestClient(app) as client:
        app.state.resumable_music.pop("garage", None)
        with client.websocket_connect("/v1/stream/garage") as ws:
            _hello(ws, "garage")
            _say(ws)
            _until_audio(ws)
            end = _next_json(ws)
            assert end["interrupted"] is False
            assert _next_json(ws) == {"type": "music_start", "stream_url": url}
        assert app.state.resumable_music.get("garage") == url


def test_late_barge_undoes_the_start_still_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    """The reply outlived the estimate: the barge-in lands just after the
    turn ended, its music_start sent but the satellite still draining (no
    music_ready yet). The start is undone: music_stop, no resume entry."""
    url = "http://test.local:8003"
    _patch(monkeypatch, _play(url), heard="play ember waltz", seconds=0.8)
    with TestClient(app) as client:
        app.state.resumable_music.pop("hall", None)
        with client.websocket_connect("/v1/stream/hall") as ws:
            _hello(ws, "hall")
            _say(ws)
            _until_audio(ws)
            assert _next_json(ws)["type"] == "response_end"
            assert _next_json(ws)["type"] == "music_start"
            handshake = app.state.pending_music_start.get("hall")
            assert handshake is not None
            ws.send_text(json.dumps({"type": "utterance_start", "trigger": "barge_in"}))
            assert _next_json(ws) == {"type": "music_stop"}
        assert "hall" not in app.state.resumable_music
        assert app.state.pending_music_start.get("hall") is None


def test_barge_during_the_stream_wait_undoes_the_start(monkeypatch: pytest.MonkeyPatch) -> None:
    """The music_start still waiting on the room's stream when a barge-in
    lands: no resume entry is left for the next turn to start. (A plain
    wake word there keeps it: test_music_stream_ready.)"""
    import asyncio
    import threading

    from domovoi.clients import mpd as mpd_module

    url = "http://test.local:8005"
    entered, cancelled = threading.Event(), threading.Event()

    async def slow(room_id, stream_url=None, *, timeout=None):
        entered.set()
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return True

    monkeypatch.setattr(mpd_module, "ensure_stream_serving", slow)
    _patch(monkeypatch, _play(url), heard="play ember waltz", seconds=0.8)
    with TestClient(app) as client:
        app.state.resumable_music.pop("study", None)
        app.state.pending_music_start.pop("study", None)
        with client.websocket_connect("/v1/stream/study") as ws:
            _hello(ws, "study")
            _say(ws)
            _until_audio(ws)
            assert _next_json(ws)["type"] == "response_end"
            assert entered.wait(5)
            ws.send_text(json.dumps({"type": "utterance_start", "trigger": "barge_in"}))
            assert cancelled.wait(5)
            assert _next_json(ws) == {"type": "music_stop"}
        assert "study" not in app.state.resumable_music
        assert "study" not in app.state.pending_music_start


def test_late_wake_word_is_not_a_barge(monkeypatch: pytest.MonkeyPatch) -> None:
    """A fresh wake word after the turn (not a barge-in) leaves the music
    to come back at its own turn's end, as always."""
    url = "http://test.local:8004"
    _patch(monkeypatch, _play(url), heard="play ember waltz", seconds=0.8)
    with TestClient(app) as client:
        app.state.resumable_music.pop("loft", None)
        with client.websocket_connect("/v1/stream/loft") as ws:
            _hello(ws, "loft")
            _say(ws)
            _until_audio(ws)
            assert _next_json(ws)["type"] == "response_end"
            assert _next_json(ws)["type"] == "music_start"
            ws.send_text(json.dumps({"type": "utterance_start", "trigger": "wake_word"}))
            ws.send_text(json.dumps({"type": "ping"}))
            assert _next_json(ws) == {"type": "pong"}
        assert app.state.resumable_music.get("loft") == url
        app.state.pending_music_start.pop("loft", None)


def test_reply_effects_kinds() -> None:
    assert _reply_effects(None) == []
    plain = Response(text="Hi.", matched_handler="greeting", online=True)
    assert _reply_effects(plain) == []
    stop = Response(text="Stopped.", matched_handler="music", online=True, music_action="stop")
    assert _reply_effects(stop) == [], "a stop stands even when talked over"
    assert _reply_effects(_wifi()) == ["pi_action"]
    assert _reply_effects(_play("http://test.local:8001")) == ["music_start"]
    intercom = Response(text="Announcing.", matched_handler="intercom", online=True,
                        announce_to_rooms=["kitchen"], announce_text="dinner")
    assert _reply_effects(intercom) == ["intercom"]
    dropin = Response(text="Calling.", matched_handler="dropin", online=True,
                      dropin_action="request")
    assert _reply_effects(dropin) == ["dropin"]


# ─── Opus review, 2026-12-04 ──────────────────────────────────────────────


def test_barge_over_next_track_keeps_the_rooms_music(monkeypatch: pytest.MonkeyPatch) -> None:
    """"Next track." talked over: the queue is the one the person had, so
    the room's resume entry stays and its music comes back."""
    url = "http://test.local:8010"
    _patch(monkeypatch, _next(url), heard="next track", seconds=1.0)
    with TestClient(app) as client:
        app.state.resumable_music["nook"] = url
        app.state.pending_music_start.pop("nook", None)
        with client.websocket_connect("/v1/stream/nook") as ws:
            _hello(ws, "nook")
            _say(ws)
            _until_audio(ws)
            ws.send_text(json.dumps({"type": "barge_in"}))
            assert _next_json(ws)["interrupted"] is True
        assert app.state.resumable_music.get("nook") == url
        app.state.resumable_music.pop("nook", None)


def test_barge_over_a_first_start_with_nothing_to_resume_is_undone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unmarked start (a plugin's, say) in a room with nothing to resume
    before: undoing it loses nothing."""
    url = "http://test.local:8011"
    _patch(monkeypatch, _next(url), heard="resume", seconds=1.0)
    with TestClient(app) as client:
        app.state.resumable_music.pop("pantry", None)
        app.state.pending_music_start.pop("pantry", None)
        with client.websocket_connect("/v1/stream/pantry") as ws:
            _hello(ws, "pantry")
            _say(ws)
            _until_audio(ws)
            ws.send_text(json.dumps({"type": "barge_in"}))
            assert _next_json(ws)["interrupted"] is True
            ws.send_text(json.dumps({"type": "ping"}))
            assert _next_json(ws) == {"type": "pong"}
        assert "pantry" not in app.state.resumable_music


def test_plain_wake_word_in_the_hold_keeps_the_new_music(monkeypatch: pytest.MonkeyPatch) -> None:
    """A wake word (not a barge-in) once the reply is out is the next
    command: the room is left resumable on the new song."""
    url = "http://test.local:8012"
    _patch(monkeypatch, _play(url), heard="play ember waltz", seconds=1.0)
    monkeypatch.setattr(streaming, "REPLY_EFFECT_GRACE_SEC", 5.0)
    with TestClient(app) as client:
        app.state.resumable_music.pop("porch", None)
        app.state.pending_music_start.pop("porch", None)
        with client.websocket_connect("/v1/stream/porch") as ws:
            _hello(ws, "porch")
            _say(ws)
            _until_audio(ws)
            ws.send_text(json.dumps({"type": "utterance_start", "trigger": "wake_word"}))
            end = _next_json(ws)
            assert end["type"] == "response_end" and end["interrupted"] is True
        assert app.state.resumable_music.get("porch") == url
        app.state.resumable_music.pop("porch", None)


def test_barge_capture_in_the_hold_undoes_the_new_music(monkeypatch: pytest.MonkeyPatch) -> None:
    """The same moment, as a barge-in capture (utterance_start trigger
    barge_in, which a multi-device room's claim path sends): undone."""
    url = "http://test.local:8013"
    _patch(monkeypatch, _play(url), heard="play ember waltz", seconds=1.0)
    monkeypatch.setattr(streaming, "REPLY_EFFECT_GRACE_SEC", 5.0)
    with TestClient(app) as client:
        app.state.resumable_music["deck"] = url
        app.state.pending_music_start.pop("deck", None)
        with client.websocket_connect("/v1/stream/deck") as ws:
            _hello(ws, "deck")
            _say(ws)
            _until_audio(ws)
            ws.send_text(json.dumps({"type": "utterance_start", "trigger": "barge_in"}))
            assert _next_json(ws)["interrupted"] is True
        assert "deck" not in app.state.resumable_music


def test_start_held_for_a_followup_is_not_held_for_playout(monkeypatch: pytest.MonkeyPatch) -> None:
    """A start the turn won't send (the reply asks a question) is no
    reason to keep the follow-up mic waiting."""
    url = "http://test.local:8014"
    response = _play(url)
    response.expect_followup = True
    _patch(monkeypatch, response, heard="play ember waltz", seconds=1.0)
    monkeypatch.setattr(streaming, "REPLY_EFFECT_GRACE_SEC", 5.0)
    assert _reply_effects(response) == []
    with TestClient(app) as client:
        app.state.resumable_music.pop("yard", None)
        with client.websocket_connect("/v1/stream/yard") as ws:
            _hello(ws, "yard")
            _say(ws)
            _until_audio(ws)
            t0 = time.monotonic()
            end = _next_json(ws)
            assert end["type"] == "response_end" and end["expect_followup"] is True
            assert time.monotonic() - t0 < 2.0
        app.state.resumable_music.pop("yard", None)


def test_barge_in_the_stream_wait_leaves_a_start_armed_meanwhile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """While the turn's music_start waits on the stream, a dashboard play
    arms its own handshake: a barge-in now must not stop that."""
    url = "http://test.local:8015"
    entered, cancelled = _slow_stream(monkeypatch)
    _patch(monkeypatch, _play(url), heard="play ember waltz", seconds=0.8)
    with TestClient(app) as client:
        app.state.resumable_music.pop("shed", None)
        app.state.pending_music_start.pop("shed", None)
        with client.websocket_connect("/v1/stream/shed") as ws:
            _hello(ws, "shed")
            _say(ws)
            _until_audio(ws)
            assert _next_json(ws)["type"] == "response_end"
            assert entered.wait(5)
            dashboard = {"url": url, "task": None}
            app.state.pending_music_start["shed"] = dashboard
            ws.send_text(json.dumps({"type": "utterance_start", "trigger": "barge_in"}))
            assert cancelled.wait(5)
            ws.send_text(json.dumps({"type": "ping"}))
            assert _next_json(ws) == {"type": "pong"}, "no music_stop"
        assert app.state.pending_music_start.get("shed") is dashboard
        assert app.state.resumable_music.get("shed") == url
        app.state.pending_music_start.pop("shed", None)
        app.state.resumable_music.pop("shed", None)


def test_late_barge_over_a_newer_reply_leaves_the_start(monkeypatch: pytest.MonkeyPatch) -> None:
    """A timer announcement plays right after the turn; a barge-in over it
    is not over this turn's reply, so the music it started stays."""
    url = "http://test.local:8016"
    _patch(monkeypatch, _play(url), heard="play ember waltz", seconds=0.8)
    with TestClient(app) as client:
        app.state.resumable_music.pop("hall2", None)
        with client.websocket_connect("/v1/stream/hall2") as ws:
            _hello(ws, "hall2")
            _say(ws)
            _until_audio(ws)
            assert _next_json(ws)["type"] == "response_end"
            assert _next_json(ws)["type"] == "music_start"
            session = app.state.active_sessions["hall2"]
            session._note_audio_sent(16_000, 16_000)   # the announcement's audio
            ws.send_text(json.dumps({"type": "utterance_start", "trigger": "barge_in"}))
            ws.send_text(json.dumps({"type": "ping"}))
            assert _next_json(ws) == {"type": "pong"}, "no music_stop"
        assert app.state.resumable_music.get("hall2") == url
        app.state.resumable_music.pop("hall2", None)
        app.state.pending_music_start.pop("hall2", None)


async def test_claim_barge_undoes_on_every_device_of_the_group() -> None:
    """The multi-device path (wake_claim barge_in: true, or a barge_in
    frame through the arbiter): each session of the group gets its late
    undo; a plain wake claim gives none."""
    from domovoi import wake_claims

    calls: list[str] = []
    sess = types.SimpleNamespace(
        room_id="den", _undo_late_music_start=lambda: calls.append("undo"),
        _cut_announcement=lambda: None,
    )
    registry = types.SimpleNamespace(satellites={"a": sess})
    arb = wake_claims.Arbiter(registry)
    await arb._barge(None, frozenset({"den"}), barge=False)
    assert calls == []
    await arb._barge(None, frozenset({"den"}), barge=True)
    assert calls == ["undo"]


def test_plain_wake_mid_reply_leaves_a_replacing_start_resumable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A wake word (not a barge-in: say from a linked room's device) lands
    while the reply is still being said. The handler already put the new
    song on the player, paused: the room is left resumable on it, so the
    wake's own turn brings it back, rather than stranded with nothing to
    resume."""
    import asyncio

    url = "http://test.local:8017"
    response = Response(
        text="Playing ember waltz. It is a lovely one. Enjoy.", matched_handler="music",
        matched_path="fast", online=True, music_action="start", music_stream_url=url,
        replaced_queue=True,
    )
    _patch(monkeypatch, response, heard="play ember waltz", seconds=0.3)
    wav = _wav(0.3)

    class _SlowAfterFirst:
        calls = 0

        async def synthesize(self, text, *, engine=None, voice=None) -> bytes:
            _SlowAfterFirst.calls += 1
            if _SlowAfterFirst.calls > 1:
                await asyncio.sleep(5)
            return wav

    monkeypatch.setattr("domovoi.streaming.get_tts_client", lambda: _SlowAfterFirst())
    with TestClient(app) as client:
        app.state.resumable_music.pop("gallery", None)
        app.state.pending_music_start.pop("gallery", None)
        with client.websocket_connect("/v1/stream/gallery") as ws:
            _hello(ws, "gallery")
            _say(ws)
            _until_audio(ws)                           # the first sentence only
            ws.send_text(json.dumps({"type": "utterance_start", "trigger": "wake_word"}))
            end = _next_json(ws)
            assert end["type"] == "response_end" and end["interrupted"] is True
            ws.send_text(json.dumps({"type": "ping"}))
            assert _next_json(ws) == {"type": "pong"}, "no music_start mid-capture"
        assert app.state.resumable_music.get("gallery") == url
        app.state.resumable_music.pop("gallery", None)
