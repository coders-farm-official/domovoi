"""Did a song streamed from the internet actually start?

``sdk.playback.play_url`` succeeds once the stream is queued in the room's
MPD. Whether it then plays is up to the relay, the far site and MPD's
decoder, and none of them answers back: MPD just stops, its always-on HTTP
output goes on feeding the satellite silence, and the satellite's ring stays
in the music colour while nobody is told (deferred #35, 2026-12).

So a stream started by a voice or chat turn is watched. Within
:data:`START_WINDOW_SEC` MPD must be playing that entry with its position
moving. If it isn't, the room's music is stopped (the ring goes off), its
music state is cleared and the room is asked whether it should try another version.
"Yes" plays a different upload (:meth:`MusicHandler._answer_stream_retry`),
at most :data:`MAX_RETRIES` times.

One watch per player room. Anything a person does meanwhile (a stop, a
pause, a skip, another play) ends it quietly.

The playback-state sweeper is the backstop for every other start
(:meth:`PlaybackStateSweeper._sweep_pi_music`): it uses :func:`give_up` too,
and asks nothing.

Logs carry a hash of the stream URL at most: never a URL, a relay token or
a title.
"""

from __future__ import annotations

import asyncio
import logging
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Iterator

from domovoi import asking
from domovoi.models import Response

log = logging.getLogger(__name__)

#: How long the song has to be moving, counted from when MPD stops holding it
#: paused (the music_ready handshake), ...
START_WINDOW_SEC = 45.0
#: ... and, counted from the play, how long it may stay paused at all.
MAX_PAUSED_SEC = 120.0
#: Nothing is judged failed younger than this: the turn that asked is still
#: sending the room its music_start.
MIN_AGE_SEC = 6.0
POLL_SEC = 1.0
#: Polls in a row MPD must show the entry not playing before it counts.
BROKEN_POLLS = 2
#: How long a failure waits for the room to stop talking or listening.
ROOM_FREE_WAIT_SEC = 30.0
MAX_RETRIES = 2
#: How long "Should I try another version?" stays answerable.
ASK_TTL_SEC = 45.0

RETRY_KIND = "core.stream_retry"

#: Asked in a room, so always with the spoken cue (domovoi/asking.py).
ASK_TEXT = asking.ask(None, "I couldn't play that one. Should I try another version?")
PLAIN_TEXT = "I couldn't play that one."
LAST_TEXT = "I couldn't play that one either, so I'll leave it there."


@dataclass
class Retry:
    """What the next attempt needs to know about the ones before it."""

    attempt: int = 0
    tried: list[str] = field(default_factory=list)  # the uploads' own refs
    query: str | None = None
    title: str | None = None


@dataclass
class _Turn:
    app: Any
    room_id: str | None


@dataclass
class _Watch:
    app: Any
    player: str
    asked_from: str | None
    url: str
    offer_retry: bool
    retry: Retry
    generation: int = 0
    moves: int = 0
    task: asyncio.Task | None = None


_TURN: ContextVar[_Turn | None] = ContextVar("stream_watch_turn", default=None)
_RETRY: ContextVar[Retry | None] = ContextVar("stream_watch_retry", default=None)


@contextmanager
def turn(ctx: Any) -> Iterator[None]:
    """A voice or chat turn is being routed (``router.route``): a stream
    started inside it is watched."""
    token = _TURN.set(_Turn(getattr(ctx, "app", None), getattr(ctx, "room_id", None)))
    try:
        yield
    finally:
        _TURN.reset(token)


@contextmanager
def retrying(retry: Retry) -> Iterator[None]:
    """A stream started inside this is another go at ``retry``'s song."""
    token = _RETRY.set(retry)
    try:
        yield
    finally:
        _RETRY.reset(token)


def _watches(app: Any) -> dict[str, _Watch]:
    watches = getattr(app.state, "stream_watches", None)
    if watches is None:
        watches = {}
        app.state.stream_watches = watches
    return watches


def watching(app: Any, room_id: str) -> bool:
    """Whether a watch is deciding about ``room_id``'s player."""
    if app is None:
        return False
    from domovoi import music_groups

    watches = getattr(getattr(app, "state", None), "stream_watches", None) or {}
    return (music_groups.host_of(room_id) or room_id) in watches


def arm(
    room_id: str, url: str, *, title: str | None, ref: str | None, offer_retry: bool,
) -> None:
    """Watch the stream ``play_url`` just queued in ``room_id``. Nothing
    outside a voice or chat turn. ``offer_retry``: a streaming-search
    provider's song, so there may be another upload of it to try (a radio
    station has none)."""
    turn_ = _TURN.get()
    if turn_ is None or turn_.app is None or getattr(turn_.app, "state", None) is None:
        return
    from domovoi import music_groups
    from domovoi.clients.mpd import get_mpd_client_for

    player = music_groups.host_of(room_id) or room_id
    before = _RETRY.get()
    retry = Retry(
        attempt=before.attempt if before else 0,
        tried=[*(before.tried if before else []), *([ref] if ref else [])],
        query=before.query if before else None,
        title=(before.title if before else None) or title,
    )
    cancel(turn_.app, player)
    try:
        client = get_mpd_client_for(player)
    except Exception as e:  # noqa: BLE001 — a watch never costs the play
        log.warning("stream watch: room=%s: no player (%s)", player, type(e).__name__)
        return
    watch = _Watch(
        app=turn_.app, player=player, asked_from=turn_.room_id, url=url,
        offer_retry=offer_retry, retry=retry,
        generation=getattr(client, "queue_generation", 0),
        moves=getattr(client, "person_moves", 0),
    )
    _watches(turn_.app)[player] = watch
    watch.task = asyncio.create_task(_run(watch), name=f"stream-watch-{player}")


def set_query(app: Any, room_id: str, query: str) -> None:
    """The words the song was asked for with, for a retry's search."""
    watch = (getattr(getattr(app, "state", None), "stream_watches", None) or {}).get(room_id)
    if watch is not None and query and not watch.retry.query:
        watch.retry.query = query


def cancel(app: Any, player: str) -> None:
    watch = _watches(app).pop(player, None)
    if watch is not None and watch.task is not None and not watch.task.done():
        watch.task.cancel()


def _moved_on(watch: _Watch) -> bool:
    """Whether something else has decided the room's music since."""
    from domovoi.clients.mpd import get_mpd_client_for
    from domovoi.music_pause import paused_by_person
    from domovoi.streaming import satellite_music_silent

    client = get_mpd_client_for(watch.player)
    if (
        getattr(client, "queue_generation", 0) != watch.generation
        or getattr(client, "person_moves", 0) != watch.moves
    ):
        return True
    if paused_by_person(watch.app, watch.player) or satellite_music_silent(watch.app, watch.player):
        return True
    sess = (getattr(watch.app.state, "active_sessions", None) or {}).get(watch.player)
    return getattr(sess, "dropin_peer", None) is not None


async def _run(watch: _Watch) -> None:
    try:
        if await _failed(watch) and await _wait_until_free(watch):
            log.info("stream watch: room=%s: the stream never played (%s)",
                     watch.player, _hash(watch.url))
            await give_up(watch.app, watch.player, clear_queue=True)
            await _tell(watch)
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001 — nobody awaits this task
        log.warning("stream watch: room=%s failed: %s", watch.player, type(e).__name__)
    finally:
        watches = _watches(watch.app)
        if watches.get(watch.player) is watch:
            watches.pop(watch.player, None)


async def _failed(watch: _Watch) -> bool:
    """Poll the player until the song is moving (False), something else
    took over (False), or it is plain it never will (True)."""
    from domovoi.clients.mpd import get_mpd_client_for

    started = time.monotonic()
    unpaused_at: float | None = None
    last_elapsed: float | None = None
    broken = 0
    armed = False  # the room was told to play (``resumable_music``)
    while True:
        await asyncio.sleep(POLL_SEC)
        now = time.monotonic()
        if _moved_on(watch):
            return False
        resumable = getattr(watch.app.state, "resumable_music", None) or {}
        if watch.player in resumable:
            armed = True
        elif armed:
            return False  # stopped
        try:
            status = await get_mpd_client_for(watch.player).playback_status(watch.url)
        except Exception as e:  # noqa: BLE001 — a player that can't say
            log.debug("stream watch: room=%s: no status (%s)", watch.player, type(e).__name__)
            status = None
        if status is not None:
            if not status["queued"]:
                return False  # someone removed it
            state, elapsed = status["state"], status["elapsed"]
            if state != "pause" and unpaused_at is None:
                unpaused_at = now
            ours = status["file"] == watch.url
            if state == "play" and ours and elapsed is not None:
                if last_elapsed is not None and elapsed > last_elapsed:
                    return False  # it plays
                last_elapsed = elapsed
            # Stopped on it, or gone on past it (Up next's next song) with
            # nobody having skipped.
            broken = broken + 1 if state == "stop" or (state == "play" and not ours) else 0
            # Only once the room was told to play: before that the turn is
            # still talking, and its start may yet be undone.
            if armed and broken >= BROKEN_POLLS and now - started >= MIN_AGE_SEC:
                return True
            if armed and state == "play" and ours and unpaused_at is not None \
                    and now - unpaused_at >= START_WINDOW_SEC:
                return True  # "playing", position stuck
        # Still held paused: judged at MAX_PAUSED_SEC. Unpaused late, it
        # still gets its whole start window (this is the last resort: a
        # player that answers without ever saying it is stuck).
        limit = MAX_PAUSED_SEC if unpaused_at is None else MAX_PAUSED_SEC + START_WINDOW_SEC
        if now - started >= limit:
            return armed and status is not None


async def _wait_until_free(watch: _Watch) -> bool:
    """Wait out a reply or a capture in the rooms concerned, so the stop
    lands after the turn's own music_start and the question talks over
    nobody. False when something else took over while waiting."""
    deadline = time.monotonic() + ROOM_FREE_WAIT_SEC
    while True:
        if _moved_on(watch):
            return False
        sessions = getattr(watch.app.state, "active_sessions", None) or {}
        busy = False
        for room in {watch.player, watch.asked_from}:
            block = getattr(sessions.get(room), "music_block", None)
            if block is not None and block() in ("responding", "capturing", "announcing"):
                busy = True
        if not busy or time.monotonic() >= deadline:
            return True
        await asyncio.sleep(POLL_SEC)


async def give_up(app: Any, room_id: str, *, clear_queue: bool) -> None:
    """A stream that never played: every room hearing it gets its
    music_stop (the ring goes off) and forgets the music. ``clear_queue``
    also empties the player, so now-playing shows nothing."""
    from domovoi import music_groups, player_relay
    from domovoi.clients.mpd import own_mpd_client
    from domovoi.room_music import dispatch_music

    share = music_groups.share_of(room_id)
    rooms = list(share.rooms) if share is not None else [room_id]
    player = share.host if share is not None else room_id
    if share is not None:
        await music_groups.end(app, share.id, silence_members=False)
    for room in rooms:
        try:
            await dispatch_music(app, Response(text="", music_action="stop"), room)
        except Exception as e:  # noqa: BLE001 — the other rooms still go quiet
            log.warning("stream watch: music_stop to room=%s failed: %s", room, type(e).__name__)
    client = own_mpd_client(player)
    steps = [client.stop, client.clear_error]
    if clear_queue:
        steps.append(client.queue_clear)
        player_relay.revoke_room(player)
    for step in steps:
        try:
            await step()
        except Exception as e:  # noqa: BLE001 — best-effort tidy-up
            log.debug("stream watch: tidy-up in room=%s failed: %s", player, type(e).__name__)


async def _tell(watch: _Watch) -> None:
    """Say it failed: in the room that asked, else in the room it was for."""
    sessions = getattr(watch.app.state, "active_sessions", None) or {}
    sess = sessions.get(watch.asked_from) or sessions.get(watch.player)
    if sess is None:
        return
    ask = watch.offer_retry and watch.retry.attempt < MAX_RETRIES
    if ask:
        text = ASK_TEXT
    else:
        text = LAST_TEXT if watch.retry.attempt else PLAIN_TEXT
    try:
        if ask:
            await _park_question(watch, sess)
        await sess.announce(text, kind="user", defer_to_capture=True, question=ask)
    except Exception as e:  # noqa: BLE001 — the room is already quiet
        log.warning("stream watch: couldn't tell room=%s: %s", sess.room_id, type(e).__name__)


async def _park_question(watch: _Watch, sess: Any) -> None:
    from domovoi.confirmations import request_confirmation
    from domovoi.db.repositories import SessionRepository
    from domovoi.db.session import session_scope

    async with session_scope() as s:
        session_id = await SessionRepository(s).get_or_create(sess.session_id, sess.room_id)
        await request_confirmation(
            s, session_id, kind=RETRY_KIND, handler="music", prompt=ASK_TEXT,
            data={
                "player": watch.player,
                "attempt": watch.retry.attempt,
                "tried": watch.retry.tried,
                "query": watch.retry.query,
                "title": watch.retry.title,
                "expires_at": time.time() + ASK_TTL_SEC,
            },
        )
        # What "say that again", and asking once more, repeat.
        await SessionRepository(s).set_context_key(session_id, "last_assistant_response", ASK_TEXT)
    # The answer's turn must read the session the question is parked in.
    sess.session_id = session_id


def _hash(url: str) -> str:
    from domovoi import player_relay

    return player_relay.url_hash(url)
