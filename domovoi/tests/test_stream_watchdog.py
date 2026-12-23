"""A streamed song that never plays (deferred #35): the start watch, the
question it asks, the answer, and the sweeper's backstop."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from domovoi import stream_watchdog as wd
from domovoi.capabilities import CAPABILITIES, STREAMING_SEARCH_PROVIDER, MediaCandidate
from domovoi.clients import mpd as mpd_module
from domovoi.clients.mpd import MPDStubClient
from domovoi.models import Context, Response
from domovoi.music_pause import note_paused_by_person
from domovoi.now_playing import NOW_PLAYING
from domovoi.sdk.playback import PlaybackAPI

ROOM = "den"
URL = "https://media.example.com/song-one.m4a?token=sekrit"


class _Session:
    """The room's satellite, as far as the watch is concerned."""

    def __init__(self, room_id: str = ROOM) -> None:
        self.room_id = room_id
        self.session_id = None
        self.dropin_peer = None
        self.sent: list[dict[str, Any]] = []
        self.said: list[tuple[str, bool]] = []

    async def _safe_send_text(self, payload: dict[str, Any]) -> None:
        self.sent.append(payload)

    async def announce(self, text: str, **kw: Any) -> None:
        self.said.append((text, bool(kw.get("question"))))

    def music_block(self) -> None:
        return None


def _app(*rooms: str) -> Any:
    return SimpleNamespace(state=SimpleNamespace(
        resumable_music={},
        pending_music_start={},
        active_sessions={r: _Session(r) for r in (rooms or (ROOM,))},
    ))


def _ctx(app: Any, room_id: str = ROOM) -> Context:
    return Context(room_id=room_id, app=app, online=True, bot_name="Domovoi")


@pytest.fixture
def player():
    stub = MPDStubClient()
    stub.room_id = ROOM
    before = mpd_module._clients.get(ROOM)
    mpd_module._clients[ROOM] = stub
    yield stub
    if before is None:
        mpd_module._clients.pop(ROOM, None)
    else:
        mpd_module._clients[ROOM] = before


@pytest.fixture(autouse=True)
def _quick(monkeypatch: pytest.MonkeyPatch):
    for name, value in (
        ("POLL_SEC", 0.01), ("START_WINDOW_SEC", 0.15), ("MAX_PAUSED_SEC", 0.4),
        ("MIN_AGE_SEC", 0.02), ("ROOM_FREE_WAIT_SEC", 0.2),
    ):
        monkeypatch.setattr(wd, name, value)
    NOW_PLAYING.register_source("providerx", owner="test_stream_watchdog")
    NOW_PLAYING.register_source("radiox", owner="test_stream_watchdog")
    yield
    NOW_PLAYING.unregister_owner("test_stream_watchdog")


@pytest.fixture
def parked(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """The questions parked, without a database."""
    out: list[dict[str, Any]] = []

    async def _park(watch: Any, sess: Any) -> None:
        out.append({"room": sess.room_id, "player": watch.player,
                    "attempt": watch.retry.attempt, "tried": list(watch.retry.tried)})

    monkeypatch.setattr(wd, "_park_question", _park)
    return out


class _Provider:
    slug = "providerx"

    def __init__(self, *ids: str) -> None:
        self.ids = ids
        self.streamed: list[str] = []
        self.api = PlaybackAPI(self.slug)

    async def search(self, query: str, *, limit: int = 5) -> list[MediaCandidate]:
        return [
            MediaCandidate(id=i, title="Hero (live)" if i != "other" else "Something Else",
                           source_url=f"https://media.example.com/{i}")
            for i in self.ids
        ]

    def likely_same(self, a: str, b: str) -> bool:
        return a.split(" (")[0] == b.split(" (")[0]

    async def stream(self, room_id: str, candidate: Any = None, *, query: str | None = None) -> Response:
        self.streamed.append(candidate.id)
        return await self.api.play_url(
            room_id, candidate.source_url, title=candidate.title, source=self.slug,
            play_ref=candidate.source_url, record_play=False,
        )


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch):
    async def _no_up_next(*a: Any, **k: Any) -> None:
        return None

    monkeypatch.setattr(PlaybackAPI, "_follow_with_up_next", _no_up_next)
    prov = _Provider("first", "other", "second", "third", "fourth")
    CAPABILITIES.register(STREAMING_SEARCH_PROVIDER, prov, slug=prov.slug)
    CAPABILITIES.prefer(STREAMING_SEARCH_PROVIDER, prov.slug)
    yield prov
    CAPABILITIES.unregister(STREAMING_SEARCH_PROVIDER, slug=prov.slug)
    CAPABILITIES._preferences.pop(STREAMING_SEARCH_PROVIDER, None)


async def _play(app: Any, player: MPDStubClient, *, source: str = "providerx",
                url: str = URL, room: str = ROOM) -> Response:
    """A voice turn's play: the queued stream, then what the turn's delivery
    does (the resume entry, the handshake's resume)."""
    with wd.turn(_ctx(app, room)):
        response = await PlaybackAPI(source).play_url(
            ROOM, url, title="Hero", source=source, play_ref=url, record_play=False,
        )
    assert response.music_action == "start"
    app.state.resumable_music[ROOM] = response.music_stream_url
    await player.resume()
    return response


async def _settle(app: Any) -> None:
    for watch in list(wd._watches(app).values()):
        await asyncio.wait_for(watch.task, 3)


def _stopped(app: Any, room: str = ROOM) -> bool:
    return {"type": "music_stop"} in app.state.active_sessions[room].sent


@pytest.mark.parametrize("kind,after", [("relay", 0), ("decoder", 3), ("stall", 0)])
async def test_a_stream_that_never_plays_is_stopped_and_asked_about(
    player, provider, parked, caplog, kind: str, after: int,
) -> None:
    app = _app()
    player.fail_stream(kind, after=after)
    caplog.set_level(logging.DEBUG, logger="domovoi.stream_watchdog")
    await _play(app, player)
    await _settle(app)

    assert _stopped(app)
    assert ROOM not in app.state.resumable_music
    assert NOW_PLAYING.get(ROOM) is None
    assert await player.state() == "stop"
    assert await player.queue_list() == []
    assert player.error is None
    assert app.state.active_sessions[ROOM].said == [(wd.ASK_TEXT, True)]
    assert parked == [{"room": ROOM, "player": ROOM, "attempt": 0, "tried": [URL]}]
    watch_log = " ".join(r.getMessage() for r in caplog.records
                         if r.name == "domovoi.stream_watchdog")
    for secret in ("sekrit", "media.example.com", "Hero", "/v1/player-relay/"):
        assert secret not in watch_log


@pytest.mark.parametrize("kind,after", [("", 0), ("slow", 5)])
async def test_a_stream_that_plays_is_left_alone(player, provider, parked, kind, after) -> None:
    app = _app()
    if kind:
        player.fail_stream(kind, after=after)
    await _play(app, player)
    await _settle(app)

    assert not _stopped(app)
    assert await player.state() == "play"
    assert ROOM in app.state.resumable_music
    assert app.state.active_sessions[ROOM].said == []


@pytest.mark.parametrize("act", ["pause", "stop", "new request", "skip", "call"])
async def test_what_a_person_does_meanwhile_is_not_a_failure(player, provider, parked, act) -> None:
    app = _app()
    player.fail_stream("stall")
    await _play(app, player)
    watch = wd._watches(app)[ROOM]
    if act == "pause":
        note_paused_by_person(app, ROOM, True)
        await player.pause()
    elif act == "stop":
        app.state.resumable_music.pop(ROOM)
        await player.stop()
    elif act == "new request":
        await player.play_search({"title": "something else"})
    elif act == "skip":
        player._queue.append({"file": "stub/next.mp3", "id": 999})
        await player.next()
    else:
        app.state.active_sessions[ROOM].dropin_peer = object()
    await asyncio.wait_for(watch.task, 3)

    assert not _stopped(app)
    assert app.state.active_sessions[ROOM].said == []


async def test_up_next_skipping_past_the_failed_song_still_counts(player, provider, parked) -> None:
    """MPD may go on to a queued library song instead of stopping."""
    app = _app()
    player.fail_stream("stall")
    await _play(app, player)
    player._queue.append({"file": "stub/next.mp3", "id": 999})
    player._song = player._queue[-1]  # MPD moved on by itself
    await _settle(app)
    assert _stopped(app)
    assert app.state.active_sessions[ROOM].said == [(wd.ASK_TEXT, True)]


async def test_a_radio_station_is_not_offered_another_version(player, provider, parked) -> None:
    app = _app()
    player.fail_stream("relay")
    await _play(app, player, source="radiox")
    await _settle(app)
    said = app.state.active_sessions[ROOM].said
    assert said == [(wd.PLAIN_TEXT, False)]
    assert "version" not in said[0][0]
    assert parked == []


async def test_a_play_outside_a_turn_is_not_watched(player, provider) -> None:
    app = _app()
    await PlaybackAPI("providerx").play_url(
        ROOM, URL, title="Hero", source="providerx", record_play=False,
    )
    assert not wd.watching(app, ROOM)


def _pending(attempt: int = 0, **extra: Any) -> dict[str, Any]:
    return {"player": ROOM, "attempt": attempt, "title": "Hero", "query": "hero",
            "tried": ["https://media.example.com/first"],
            "expires_at": time.time() + 30, **extra}


async def _answer(app: Any, data: dict[str, Any], yes: bool) -> Response:
    from domovoi.handlers import HANDLER_BY_NAME

    ctx = _ctx(app)
    with wd.turn(ctx):
        return await HANDLER_BY_NAME["music"].handle_confirmation(
            wd.RETRY_KIND, data, yes, ctx, None,
        )


async def test_yes_plays_another_upload_of_the_same_song(player, provider, parked) -> None:
    app = _app()
    response = await _answer(app, _pending(), True)
    assert response.music_action == "start"
    assert provider.streamed == ["second"]  # not "first" again, not another song
    watch = wd._watches(app)[ROOM]
    assert watch.retry.attempt == 1
    wd.cancel(app, ROOM)


async def test_no_ends_quietly(player, provider) -> None:
    app = _app()
    response = await _answer(app, _pending(), False)
    assert response.text == "Okay." and response.music_action is None
    assert not response.expect_followup and provider.streamed == []


async def test_a_late_yes_plays_nothing(player, provider) -> None:
    response = await _answer(_app(), _pending(expires_at=time.time() - 1), True)
    assert response.music_action is None and provider.streamed == []


async def test_at_most_two_retries(player, provider, parked) -> None:
    app = _app()
    session = app.state.active_sessions[ROOM]
    player.fail_stream("relay")
    await _play(app, player)
    await _settle(app)
    tried = list(parked[-1]["tried"])
    for _ in range(wd.MAX_RETRIES):
        response = await _answer(
            app, _pending(attempt=parked[-1]["attempt"], tried=parked[-1]["tried"]), True,
        )
        app.state.resumable_music[ROOM] = response.music_stream_url
        await player.resume()
        await _settle(app)

    assert [asked for _, asked in session.said] == [True, True, False]
    assert session.said[-1][0] == wd.LAST_TEXT
    assert len(parked) == 2
    assert len(provider.streamed) == len(set(provider.streamed)) == 2
    assert len(tried) == 1


def test_slow_upstreams_get_long_enough_and_the_backstop_waits_longer() -> None:
    from domovoi.workers import playback_state_sweeper as sweeper_mod

    # The module's own values: the autouse fixture shortens them.
    values = dict(re.findall(r"^(\w+_SEC) = ([\d.]+)$",
                             Path(wd.__file__).read_text(encoding="utf-8"), re.M))
    assert float(values["START_WINDOW_SEC"]) == 45.0
    assert float(values["MAX_PAUSED_SEC"]) == 120.0
    assert sweeper_mod.NEVER_PLAYED_SEC > float(values["START_WINDOW_SEC"])


async def test_unpaused_late_it_still_gets_its_whole_start_window(
    player, provider, parked, monkeypatch,
) -> None:
    monkeypatch.setattr(wd, "START_WINDOW_SEC", 0.5)
    monkeypatch.setattr(wd, "MAX_PAUSED_SEC", 0.3)
    app = _app()
    player.fail_stream("stall")
    await _play(app, player)
    await player.pause()  # the handshake still holding it
    await asyncio.sleep(0.15)
    await player.resume()
    await asyncio.sleep(0.3)  # past MAX_PAUSED_SEC, inside the start window
    assert wd.watching(app, ROOM) and not _stopped(app)
    await _settle(app)
    assert _stopped(app)


async def test_the_backstop_counts_no_time_while_a_watch_decides(player, monkeypatch) -> None:
    from domovoi.workers import playback_state_sweeper as sweeper_mod

    monkeypatch.setattr(sweeper_mod, "NEVER_PLAYED_SEC", 0.05)
    app = _app()
    app.state.resumable_music[ROOM] = "http://house:8000"
    sweeper = sweeper_mod.PlaybackStateSweeper(app)
    assert await sweeper._sweep_pi_music() == 0
    app.state.stream_watches = {ROOM: object()}
    await asyncio.sleep(0.08)
    assert await sweeper._sweep_pi_music() == 0
    app.state.stream_watches = {}
    assert await sweeper._sweep_pi_music() == 0  # its time starts over
    assert not _stopped(app)


async def test_the_backstop_stops_a_room_that_never_played(player, monkeypatch) -> None:
    from domovoi.workers import playback_state_sweeper as sweeper_mod

    monkeypatch.setattr(sweeper_mod, "NEVER_PLAYED_SEC", 0.05)
    app = _app()
    app.state.resumable_music[ROOM] = "http://house:8000"
    sweeper = sweeper_mod.PlaybackStateSweeper(app)
    assert await sweeper._sweep_pi_music() == 0  # not at once
    await asyncio.sleep(0.08)
    assert await sweeper._sweep_pi_music() == 1
    assert _stopped(app) and ROOM not in app.state.resumable_music
    assert app.state.active_sessions[ROOM].said == []


@pytest.mark.parametrize("why", ["pending", "paused", "watched"])
async def test_the_backstop_leaves_these_alone(player, monkeypatch, why) -> None:
    from domovoi.workers import playback_state_sweeper as sweeper_mod

    monkeypatch.setattr(sweeper_mod, "NEVER_PLAYED_SEC", 0.0)
    app = _app()
    app.state.resumable_music[ROOM] = "http://house:8000"
    if why == "pending":
        app.state.pending_music_start[ROOM] = {"url": "x", "task": None}
    elif why == "paused":
        note_paused_by_person(app, ROOM, True)
    else:
        app.state.stream_watches = {ROOM: object()}
    assert await sweeper_mod.PlaybackStateSweeper(app)._sweep_pi_music() == 0
    assert not _stopped(app)


async def test_the_question_is_parked_and_a_spoken_yes_reaches_it(
    player, provider, db_session,
) -> None:
    from domovoi.db.repositories import SessionRepository
    from domovoi.models import Intent
    from domovoi.router import route

    app = _app()
    session = app.state.active_sessions[ROOM]
    player.fail_stream("relay")
    await _play(app, player, url="https://media.example.com/first")
    await _settle(app)
    assert session.said == [(wd.ASK_TEXT, True)]
    assert session.session_id is not None
    ctx = _ctx(app)
    ctx.session_id = session.session_id
    ctx.trigger = "followup"
    player.fail_stream("")
    response = await route(
        Intent(transcript="yes", room_id=ROOM, session_id=session.session_id), ctx, db_session,
    )
    assert response.matched_path == "confirmation"
    assert response.music_action == "start"
    assert provider.streamed == ["second"]
    stored = await SessionRepository(db_session).get_context(session.session_id)
    assert not stored.get("pending_confirmation")
    wd.cancel(app, ROOM)


def test_the_question_reaches_the_satellite_with_the_mic_open(monkeypatch) -> None:
    """The real out-of-turn send: ``expect_followup`` on the response_end,
    so "yes" needs no wake word."""
    from fastapi.testclient import TestClient

    from domovoi.main import app
    from domovoi.streaming import StreamSession
    from domovoi.tests.test_streaming import _FakeTTS, _FakeWhisper, _hello, _patch_pipeline

    async def _accept(self: Any, ctrl: Any) -> bool:
        self.token_authenticated = True  # as a paired satellite's hello
        return True

    monkeypatch.setattr(StreamSession, "_validate_pairing", _accept)
    monkeypatch.setattr(StreamSession, "_apply_wake_default", lambda self, reported: None)
    _patch_pipeline(monkeypatch, whisper=_FakeWhisper(), tts=_FakeTTS())
    with TestClient(app) as client, client.websocket_connect("/v1/stream/office") as ws:
        _hello(ws, "office")
        sess = app.state.active_sessions["office"]
        sess.session_id = uuid4()
        # Returns once the frames are out; a failure raises here instead of
        # leaving the receive below waiting.
        client.portal.call(partial(sess.announce, wd.ASK_TEXT, kind="user", question=True))
        frames: list[dict[str, Any]] = []
        while not frames or frames[-1].get("type") != "response_end":
            message = ws.receive()
            if message.get("text"):
                frames.append(json.loads(message["text"]))
        start = next(f for f in frames if f.get("type") == "response_start")
        assert start["text"] == wd.ASK_TEXT
        assert start["session_id"] == str(sess.session_id)
        assert frames[-1]["expect_followup"] is True
