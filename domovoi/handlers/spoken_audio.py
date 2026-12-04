"""SpokenAudioHandler — voice surface for podcasts + audiobooks.

One handler for both spoken-audio kinds (they share every control verb:
resume, chapter nav, skip, speed, "what am I listening to"). Playback reuses
the per-room MPD path exactly like MusicHandler — the podcast/audiobook dirs
are mounted as nested subdirs of MPD's /music, so a downloaded episode or an
.m4b is just another indexed file the daemon can stream to the satellite.

``requires_network = "degraded"``: local playback of DOWNLOADED content works
fully offline (``fallback_offline`` serves it), while SUBSCRIBE / discovery /
import are the network-only parts.

Ordering (handlers/__init__.py): SpokenAudioHandler sits BEFORE RadioHandler /
PlaylistHandler / MusicHandler so its anchored phrases ("play the latest X",
"resume my book", "next chapter", "skip 30 seconds", "set speed to 1.5x") win
before MusicHandler's greedy ``^play (.+)$`` catch-all can poach them. Its
regexes never match a bare "play X" / "stream X" / "next" / "pause", so it
can't poach the media handlers below it — bare transport (pause/stop/next
track) intentionally falls through to MusicHandler, which drives the same MPD.

Person identity for per-person resume comes from ``ctx.person_id`` (attached
pre-router by the VoiceProfileHandler pass in streaming.py); ``device_id`` is
the room. Positions are per-(device × person × item) and never roam.

⚠ Satellite variable-speed: MPD has no native playback-rate control. "Set
speed" PERSISTS the per-item speed (playback_positions.speed) and reports it,
and the BROWSER applies it natively; the satellite audible-rate change is a
documented TODO (see INTEGRATION_podcasts.md — ffmpeg atempo transcode vs.
mpv on the Pi). We store real state and never fake the rate.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from domovoi import egress
from domovoi.clients.mpd import get_mpd_client_for, mpd_stream_url_for
from domovoi.config import settings
from domovoi.db.repositories import SessionRepository
from domovoi.handlers.base import FastPath, Handler, HandlerDisplay
from domovoi.handlers.spoken_audio_rooms import SpokenAudioRoomsMixin, spoken_room_pattern
from domovoi.models import Context, Intent, Response
from domovoi import spoken_audio as sa

log = logging.getLogger(__name__)


# ─── Fast-path regexes (all tightly anchored — see ordering note above) ────
# Requires a spoken-audio NOUN so bare "resume" / "continue" fall straight
# through to MusicHandler's "resume the music". "keep reading" is unambiguous
# enough to stand alone (→ audiobook).
_RESUME_RE = re.compile(
    r"^(?:"
    r"(?:resume|continue|pick up|go back to)(?: (?:my|the))? (?P<kind>book|audio ?book|podcast|episode|show)"
    r"|keep reading(?: my (?P<kind2>book|audio ?book))?"
    r")\b.*$"
)
# Only claim EXPLICIT podcast phrasing here — an "episode" keyword, or a show
# name trailed by "podcast"/"show". This handler runs before MusicHandler, so
# a bare `play the latest X` used to poach music ("play the latest from TI" →
# "no subscribed podcast matching from ti"). Ambiguous "play (the) latest X"
# now falls through to MusicHandler, which cascades local → subscribed podcast
# → streaming provider (see MusicHandler._play), so a subscribed show is still reachable
# — just music-first, per the desired fallback order.
_PLAY_LATEST_RE = re.compile(
    r"^play (?:me )?(?:the )?(?:latest|newest|last) "
    r"(?:"
    r"episode(?: of)? (?P<show>.+)"       # "play the latest episode of The Daily"
    r"|(?P<show2>.+) (?:podcast|show)"    # "play the newest Daily podcast"
    r")$"
)
_PLAY_BOOK_RE = re.compile(
    r"^(?:play|read|start)(?: me)? (?:the )?(?:audio ?book|book) (?P<book>.+)$"
)
# "play my audiobook" / "play the podcast": what is in progress — a resume.
# "audio book" in two words throughout: how Whisper writes it (ft run
# 2026-10-15 heard "play the audiobook Dune" as "play the audio book dune").
# (It used to reach music's catch-all, which searched for "my audiobook".)
_PLAY_MINE_RE = re.compile(r"^play (?:me )?(?:my|the) (?P<kind>audio ?book|book|podcast)$")
_NEXT_CHAPTER_RE = re.compile(r"^(?:next|skip to (?:the )?next) chapter$")
_PREV_CHAPTER_RE = re.compile(r"^(?:previous|prior|last|go back a) chapter$")
_SKIP_RE = re.compile(
    r"^(?:skip|jump|go|fast[- ]?forward|rewind)"
    r"(?: (?P<dir>forward|ahead|back|backward|backwards))?"
    r"(?: by)? (?P<n>\d{1,4}) seconds?$"
)
_SET_SPEED_RE = re.compile(
    r"^(?:set (?:the )?(?:playback )?speed to|(?:playback )?speed) "
    r"(?P<speed>\d(?:\.\d+)?)x?$"
)
_TIME_LEFT_RE = re.compile(
    r"^how (?:long|much(?: time)?) (?:is )?(?:left|remaining) (?:in|on) (?:this |the )?chapter$"
)
# Deliberately does NOT claim the bare "what's playing" / "what is playing":
# this handler sits at band 270, AHEAD of music (300), so claiming it meant
# music never saw the house's headline now-playing phrase and a song playing
# answered "Nothing spoken is playing right now." Every phrasing here needs a
# spoken-audio noun (book/podcast/episode/chapter) or the "listening to" verb;
# the generic one belongs to music's _NOW_PLAYING_RE.
_NOW_LISTENING_RE = re.compile(
    r"^(?:what am i listening to|what(?:'s| is) (?:this )?(?:book|podcast|episode|chapter))$"
)
# Keep any leading "the" — podcast names often include it ("The Daily").
_SUBSCRIBE_RE = re.compile(r"^subscribe(?: me)? to (?P<show>.+?)(?: podcast)?$")
# Subject-less "subscribe" / "subscribe to" / "subscribe to a podcast": claim
# it here and ASK, rather than letting an incomplete command fall through to
# QA (which happily invents a newsletter pitch). No network needed to ask, so
# this one stays offline_ok.
_SUBSCRIBE_BARE_RE = re.compile(
    r"^subscribe(?: me)?(?: to)?(?: (?:a|an|the|another|new))*(?: (?:podcast|show))?$"
)
# Any of the playback commands above with a place after it: "play the
# latest episode of The Daily in the garage" (spoken_audio_rooms.py).
_ROOM_SPOKEN_RE = spoken_room_pattern(_PLAY_LATEST_RE, _PLAY_BOOK_RE, _RESUME_RE, _PLAY_MINE_RE)

# Session-context key holding the currently-playing spoken item so chapter /
# time-left / "what am I listening to" can resolve without re-querying MPD's
# tag DB. Shape: {item_type, item_id, title, chapters, duration_sec, uri};
# a per-chapter FOLDER book playing in a room adds ``uris`` (its files' MPD
# URIs, the room's queue) and ``starts`` (each file's start in the book), so
# a place in the book is the file's start plus MPD's elapsed in the file.
_CTX_KEY = "spoken_now"


def folder_book_parts(file_path: str, chapters: Any) -> list[tuple[str, int]]:
    """A folder book's files as ``[(MPD URI, start_sec in the book)]``, in
    play order, from its chapters (the indexer names each chapter's file).
    A file outside AUDIOBOOKS_DIR is left out (``sa.mpd_uri_for``)."""
    from pathlib import Path

    out: list[tuple[str, int]] = []
    for c in chapters if isinstance(chapters, list) else []:
        if not isinstance(c, dict) or not c.get("file"):
            continue
        name = Path(str(c["file"]).replace("\\", "/")).name
        uri = sa.mpd_uri_for(sa.ITEM_AUDIOBOOK, str(Path(file_path) / name))
        if uri:
            out.append((uri, int(c.get("start_sec") or 0)))
    return out


def locate_in_parts(starts: list[int], pos: int) -> tuple[int, int]:
    """``(file index, seconds into that file)`` for a place ``pos`` seconds
    into a folder book whose files start at ``starts``."""
    idx = 0
    for i, s in enumerate(starts):
        if pos >= s:
            idx = i
    return idx, max(0, int(pos) - starts[idx]) if starts else 0


class PodcastDirectoryUnreachable(Exception):
    """The podcast directory lookup itself failed (network error, timeout,
    HTTP error) — as opposed to answering with no match."""


def _subscribe_offline_text(*, admin: bool = False) -> str:
    """The reply to "subscribe to X" with no internet: today's sentence,
    or the internet-off phrase when internet access is turned off
    (``admin``: the turn's ``Context.proven_admin``, words only)."""
    if egress.internet_turned_off():
        return egress.spoken_offline_reply("subscribe to a new podcast", admin=admin)
    return "I need an internet connection to subscribe to a new podcast."


class SpokenAudioHandler(SpokenAudioRoomsMixin, Handler):
    name = "spoken_audio"
    # band rationale: anchored media BEFORE radio (plugin band 280) / playlist (290) /
    #   music (300) so podcast/audiobook phrasings win over music's greedy
    #   "^play (.+)$": "play the latest <show>", "resume my book", "next
    #   chapter". Every regex requires a spoken-audio noun or a distinctive
    #   verb tail, and the resume path requires the noun so a bare "resume"
    #   still falls through to music. Bare transport (pause/stop/next) is
    #   intentionally NOT claimed here.
    priority_band = 270
    display = HandlerDisplay(label="Podcasts & Books", tone="media")
    example_phrases = (
        "resume my audiobook",
        "play the latest episode of The Daily",
        "next chapter",
    )
    requires_network = "degraded"

    tool_schema = {
        "name": "spoken_audio",
        "description": (
            "Play and control podcasts and audiobooks: resume a book or "
            "podcast where you left off, play the latest episode of a show, "
            "navigate chapters, skip forward/back by seconds, set playback "
            "speed, ask which podcast or book is playing, or subscribe to a "
            "podcast. Different from music (on-demand songs) and radio "
            "(live streams) — this is "
            "long-form spoken audio with resume + chapters."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "resume", "play_latest", "play_book", "next_chapter",
                        "previous_chapter", "skip", "set_speed", "time_left",
                        "now_listening", "subscribe",
                    ],
                },
                "query": {"type": "string", "description": "Show or book name"},
                "seconds": {"type": "integer", "description": "Skip amount (negative = back)"},
                "speed": {"type": "number", "description": "Playback rate, e.g. 1.5"},
                "kind": {"type": "string", "enum": ["podcast", "audiobook", "book"]},
                "room": {
                    "type": "string",
                    "description": "Only when the person names a room, e.g. 'garage'",
                },
            },
            "required": ["action"],
        },
    }

    def __init__(self) -> None:
        self.fast_paths = [
            # A playback command with a place after it, before the paths
            # below take the place as part of a show's or a book's name.
            # Open slots: never an early commit.
            FastPath(_ROOM_SPOKEN_RE, SpokenAudioHandler._room_spoken_from_match),
            FastPath(_PLAY_LATEST_RE, SpokenAudioHandler._play_latest_from_match),
            FastPath(_PLAY_BOOK_RE, SpokenAudioHandler._play_book_from_match),
            FastPath(_PLAY_MINE_RE, SpokenAudioHandler._play_mine_from_match),
            FastPath(_NEXT_CHAPTER_RE, SpokenAudioHandler._next_chapter_from_match, early_commit="A"),
            FastPath(_PREV_CHAPTER_RE, SpokenAudioHandler._prev_chapter_from_match, early_commit="A"),
            FastPath(_SKIP_RE, SpokenAudioHandler._skip_from_match, early_commit="B"),
            FastPath(_SET_SPEED_RE, SpokenAudioHandler._set_speed_from_match),
            FastPath(_TIME_LEFT_RE, SpokenAudioHandler._time_left_from_match, early_commit="A"),
            FastPath(_NOW_LISTENING_RE, SpokenAudioHandler._now_listening_from_match, early_commit="A"),
            # Before the real subscribe path so "subscribe to podcast" asks
            # which show instead of subscribing to a show named "podcast".
            FastPath(_SUBSCRIBE_BARE_RE, SpokenAudioHandler._subscribe_bare_from_match),
            # Subscribe is the one network-only path on this degraded handler
            # (discovery + iTunes lookup). Mark it offline_ok=False so the
            # router auto-falls-back to fallback_offline while offline instead
            # of dispatching it into a doomed network call — this is what makes
            # the subscribe branch in fallback_offline reachable rather than
            # dead code.
            FastPath(_SUBSCRIBE_RE, SpokenAudioHandler._subscribe_from_match, offline_ok=False),
            # Resume last so its broad lead-in ("resume ...") doesn't shadow
            # the more specific play/skip/chapter phrasings above.
            FastPath(_RESUME_RE, SpokenAudioHandler._resume_from_match),
        ]

    # ─── Fast-path adapters ─────────────────────────────────────────────
    async def _play_latest_from_match(self, m, ctx, session):
        show = (m.group("show") or m.group("show2") or "").strip().rstrip(".,!?")
        return await self._play_latest(ctx, session, show)

    async def try_play_latest(
        self, ctx: Context, session: AsyncSession, show: str
    ) -> Response | None:
        """Public entry for MusicHandler's local-miss → podcast cascade.

        Plays the latest episode of a subscribed show matching ``show``, or
        returns ``None`` when there's no matching subscription — deliberately
        NOT the "no subscribed podcast" error ``_play_latest`` gives, because
        the caller (an ambiguous "play …") didn't explicitly ask for a
        podcast and needs to fall through to its next source (a streaming
        provider). Mirrors the streaming seam's None-on-miss contract."""
        show = (show or "").strip()
        if not show:
            return None
        if await sa.latest_episode_for_show(session, show) is None:
            return None
        return await self._play_latest(ctx, session, show)

    async def _play_book_from_match(self, m, ctx, session):
        return await self._play_book(ctx, session, m.group("book").strip().rstrip(".,!?"))

    async def _play_mine_from_match(self, m, ctx, session):
        kind = m.group("kind")
        return await self._resume(
            ctx, session, sa.ITEM_PODCAST if kind == "podcast" else sa.ITEM_AUDIOBOOK,
        )

    async def _next_chapter_from_match(self, m, ctx, session):
        return await self._chapter_nav(ctx, session, +1)

    async def _prev_chapter_from_match(self, m, ctx, session):
        return await self._chapter_nav(ctx, session, -1)

    async def _skip_from_match(self, m, ctx, session):
        n = int(m.group("n"))
        direction = (m.group("dir") or "forward").lower()
        if direction in ("back", "backward", "backwards", "rewind"):
            n = -n
        return await self._skip(ctx, session, n)

    async def _set_speed_from_match(self, m, ctx, session):
        return await self._set_speed(ctx, session, float(m.group("speed")))

    async def _time_left_from_match(self, m, ctx, session):
        return await self._time_left(ctx, session)

    async def _now_listening_from_match(self, m, ctx, session):
        return await self._now_listening(ctx, session)

    async def _subscribe_from_match(self, m, ctx, session):
        return await self._subscribe(ctx, session, m.group("show").strip().rstrip(".,!?"))

    async def _subscribe_bare_from_match(self, m, ctx, session):
        return self._reply(ctx, "Which podcast should I subscribe to?")

    async def _resume_from_match(self, m, ctx, session):
        # Whisper often writes "audio book" as two words.
        kind = (m.group("kind") or m.group("kind2") or "").lower().replace(" ", "")
        # "keep reading" with no explicit noun → audiobook.
        if not kind and m.group(0).startswith("keep reading"):
            kind = "book"
        item_type = (
            sa.ITEM_AUDIOBOOK if kind in ("book", "audiobook")
            else sa.ITEM_PODCAST if kind in ("podcast", "episode", "show")
            else None
        )
        return await self._resume(ctx, session, item_type)

    # ─── Handler entry points ───────────────────────────────────────────
    async def execute(self, intent: Intent, ctx: Context, session: AsyncSession) -> Response:
        return self._reply(ctx, "I didn't catch a podcast or audiobook command.")

    async def execute_from_tool(self, args: dict[str, Any], ctx: Context, session: AsyncSession) -> Response | None:
        if isinstance(args.get("room"), str) and args["room"].strip():
            # "Play the Daily in the garage" as the model read it.
            return await self.spoken_room_tool_call(args, ctx, session)
        action = args.get("action")
        query = (args.get("query") or "").strip()
        if action == "resume":
            k = (args.get("kind") or "").lower()
            it = sa.ITEM_AUDIOBOOK if k in ("book", "audiobook") else sa.ITEM_PODCAST if k == "podcast" else None
            return await self._resume(ctx, session, it)
        if action == "play_latest":
            return await self._play_latest(ctx, session, query)
        if action == "play_book":
            return await self._play_book(ctx, session, query)
        if action == "next_chapter":
            return await self._chapter_nav(ctx, session, +1)
        if action == "previous_chapter":
            return await self._chapter_nav(ctx, session, -1)
        if action == "skip":
            return await self._skip(ctx, session, int(args.get("seconds") or 30))
        if action == "set_speed":
            return await self._set_speed(ctx, session, float(args.get("speed") or 1.0))
        if action == "time_left":
            return await self._time_left(ctx, session)
        if action == "now_listening":
            return await self._now_listening(ctx, session)
        if action == "subscribe":
            return await self._subscribe(ctx, session, query)
        # Not an action this tool has (or none at all): declined, so the
        # Q&A model answers the turn. Never "I don't know how to <action>
        # ..." — with an empty action that was a garbled sentence (LLM-01).
        return None

    async def fallback_offline(self, intent: Intent, ctx: Context, session: AsyncSession) -> Response:
        """Offline path. Local playback of downloaded content works — resume,
        play-latest (downloaded only), chapter/skip/speed, what's-playing all
        run against local files + the DB. Only SUBSCRIBE / discovery need the
        network, so re-route everything else through the same fast paths and
        give subscribe a clear offline message."""
        transcript = intent.transcript.strip().lower()
        if _SUBSCRIBE_RE.match(transcript):
            return self._reply(ctx, _subscribe_offline_text(admin=ctx.proven_admin))
        for pattern, method in self.fast_paths:
            m = pattern.match(transcript)
            if m:
                return await method(self, m, ctx, session)
        return self._reply(ctx, "I couldn't do that offline.")

    # ─── Core actions ───────────────────────────────────────────────────
    async def _resume(self, ctx: Context, session: AsyncSession, item_type: str | None) -> Response:
        entry = await sa.most_recent_in_progress(
            session, device_id=self._device(ctx), person_id=ctx.person_id, item_type=item_type
        )
        if entry is None:
            what = "book" if item_type == sa.ITEM_AUDIOBOOK else "podcast" if item_type == sa.ITEM_PODCAST else "spoken audio"
            return self._reply(ctx, f"I don't have a {what} in progress for you here.")
        return await self._play_resolved(
            ctx, session, entry["item_type"], entry["item_id"],
            resume_sec=entry["position_sec"], speed=entry["speed"],
        )

    async def _play_latest(self, ctx: Context, session: AsyncSession, show: str) -> Response:
        if not show:
            return self._reply(ctx, "Which show?")
        ep = await sa.latest_episode_for_show(session, show)
        if ep is None:
            # No EPISODE row — but the subscription may exist and simply not
            # have been polled yet (poller cadence is 30 min, and it's off by
            # default). Telling the user to subscribe to a show they just
            # subscribed to is a lie; say what's actually true instead.
            sub = await sa.subscription_for_show(session, show)
            if sub is not None:
                name = sub["title"] or show
                if not settings.podcast_feed_poller_enabled:
                    return self._reply(
                        ctx,
                        f"You're subscribed to {name}, but no episode has "
                        "downloaded yet — podcast downloading is turned off "
                        "in settings.",
                    )
                return self._reply(
                    ctx,
                    f"You're subscribed to {name}, but it hasn't downloaded "
                    "an episode yet. I'll have one shortly.",
                )
            return self._reply(
                ctx,
                f"I couldn't find a subscribed podcast matching {show}. "
                "Try 'subscribe to' it first.",
            )
        if ep["download_status"] != "downloaded" or not ep["file_path"]:
            return self._reply(
                ctx,
                f"The latest {ep['show_title'] or show} episode isn't downloaded "
                "yet — it'll be ready shortly.",
            )
        return await self._play_item(
            ctx, session,
            item_type=sa.ITEM_PODCAST, item_id=ep["id"],
            title=ep["title"] or ep["show_title"] or "episode",
            file_path=ep["file_path"], chapters=ep.get("chapters"),
            duration=ep.get("duration_sec"), resume=True,
        )

    async def _play_book(self, ctx: Context, session: AsyncSession, query: str) -> Response:
        if not query:
            return self._reply(ctx, "Which book?")
        book = await sa.find_audiobook(session, query)
        if book is None:
            return self._reply(ctx, f"I couldn't find {query} in your audiobooks.")
        return await self._play_item(
            ctx, session,
            item_type=sa.ITEM_AUDIOBOOK, item_id=book["id"],
            title=book["title"], file_path=book["file_path"],
            chapters=book.get("chapters"), duration=book.get("duration_sec"),
            resume=True, is_folder=bool(book.get("is_folder")),
        )

    async def _play_resolved(
        self, ctx: Context, session: AsyncSession, item_type: str, item_id: int,
        *, resume_sec: int, speed: float,
    ) -> Response:
        """Resume path: look the item's title/file up by id, then play."""
        if item_type == sa.ITEM_AUDIOBOOK:
            row = (await session.execute(
                text("SELECT title, file_path, chapters, duration_sec, is_folder "
                     "FROM audiobooks WHERE id=:id"),
                {"id": item_id},
            )).mappings().first()
        else:
            row = (await session.execute(
                text(
                    "SELECT title, file_path, chapters, duration_sec, download_status "
                    "FROM podcast_episodes WHERE id=:id"
                ),
                {"id": item_id},
            )).mappings().first()
        if row is None or not row.get("file_path"):
            return self._reply(ctx, "I couldn't find that to resume it.")
        return await self._play_item(
            ctx, session, item_type=item_type, item_id=item_id,
            title=row["title"] or "your audio", file_path=row["file_path"],
            chapters=row.get("chapters"), duration=row.get("duration_sec"),
            resume=True, resume_sec=resume_sec, is_folder=bool(row.get("is_folder")),
        )

    async def _play_item(
        self, ctx: Context, session: AsyncSession, *,
        item_type: str, item_id: int, title: str, file_path: str,
        chapters: Any, duration: int | None, resume: bool, resume_sec: int | None = None,
        is_folder: bool = False,
    ) -> Response:
        if ctx.from_phone:
            # A phone plays the book or episode itself, from the dashboard's
            # own audio route, and resumes it where this phone's listener
            # left off (the app reads that position, as its Audiobooks and
            # Podcasts screens do). No room's player, no MPD path needed.
            await self._remember(ctx, session, {
                "item_type": item_type, "item_id": item_id, "title": title,
                "chapters": chapters, "duration_sec": duration, "uri": None,
            })
            kind = "book" if item_type == sa.ITEM_AUDIOBOOK else "episode"
            item: dict[str, Any] = {"kind": kind, "id": int(item_id), "title": title}
            if duration:
                item["duration_sec"] = int(duration)
            return Response(
                text=f"Playing {title}.",
                session_id=ctx.session_id,
                matched_handler=self.name,
                data={"item_type": item_type, "item_id": item_id, "played_on": "phone"},
                device_actions=[{"type": "play", "items": [item], "resume": True}],
                history_text=f"I started playing the {kind}.",
                outside_text=True,
            )
        uri = sa.mpd_uri_for(item_type, file_path)
        # A per-chapter folder book plays as its files, in order, in the
        # room's queue: the folder itself is no song MPD can play (handed to
        # prepare_filename it matched the first chapter's path and the book
        # stopped after one file, resumed at a place in the BOOK seeked
        # into that file).
        parts = folder_book_parts(file_path, chapters) if is_folder else []
        if uri is None or (is_folder and not parts):
            return self._reply(
                ctx,
                "That file isn't in the spoken-audio library the player can "
                "reach. Try re-indexing.",
            )

        # Resume position: read saved unless an explicit resume_sec was given.
        pos = resume_sec
        speed = 1.0
        if resume:
            saved = await sa.get_position(
                session, item_type=item_type, item_id=item_id,
                device_id=self._device(ctx), person_id=ctx.person_id,
            )
            if saved:
                if pos is None:
                    pos = saved["position_sec"]
                speed = saved["speed"]

        mpd = get_mpd_client_for(ctx.room_id)
        # An audiobook is queued by its exact MPD path(s) (a folder book as
        # its files), so the queue entries' song ids are known: the room's
        # 30 s place saves follow exactly those entries and nothing else
        # that plays the same file later (domovoi/workers/room_book_positions.py).
        queued: list[dict[str, Any]] = []
        try:
            if parts:
                idx, offset = locate_in_parts([s for _, s in parts], int(pos or 0))
                queued = await mpd.prepare_files(
                    [u for u, _ in parts], start_sec=float(offset), start_index=idx,
                )
                song = queued[0] if queued else None
            elif item_type == sa.ITEM_AUDIOBOOK:
                queued = await mpd.prepare_files([uri], start_sec=float(pos or 0))
                song = queued[0] if queued else None
            else:
                song = await mpd.prepare_filename(uri)
        except Exception as e:
            log.warning("spoken_audio MPD prepare failed: %s", e)
            return self._reply(ctx, "I couldn't reach the audio player.")
        if not song:
            return self._reply(
                ctx,
                f"I found {title} but the player couldn't load it — "
                "try re-indexing the library.",
            )
        if pos and pos > 0 and not queued:
            try:
                await mpd.seek_to(float(pos))
            except Exception as e:
                log.debug("spoken_audio seek-to-resume failed: %s", e)

        # Remember what's playing for chapter / time-left / now-listening.
        now_item: dict[str, Any] = {
            "item_type": item_type, "item_id": item_id, "title": title,
            "chapters": chapters, "duration_sec": duration, "uri": uri,
        }
        if parts:
            now_item["uris"] = [u for u, _ in parts]
            now_item["starts"] = [s for _, s in parts]
        await self._remember(ctx, session, now_item)
        if item_type == sa.ITEM_AUDIOBOOK and ctx.room_id:
            # Whose place this is, for the room's 30 s position saves
            # (domovoi/workers/room_book_positions.py): only this slot.
            from domovoi.workers.room_book_positions import RoomBook, record_room_book

            record_room_book(ctx.room_id, RoomBook(
                item_id=int(item_id), device_id=self._device(ctx), person_id=ctx.person_id,
                starts=dict(parts) if parts else {uri: 0},
                song_ids=frozenset(
                    int(e["id"]) for e in queued
                    if e.get("id") is not None and str(e.get("file")) in (dict(parts) if parts else {uri: 0})
                ),
            ))
        # Persist a fresh position row so "resume" finds it next time.
        await sa.upsert_position(
            session, item_type=item_type, item_id=item_id,
            device_id=self._device(ctx), person_id=ctx.person_id,
            position_sec=int(pos or 0),
        )

        resumed_note = ""
        if pos and pos > 0:
            resumed_note = f" Resuming at {self._fmt_dur(pos)}."
        # A book's or episode's title is its publisher's words (R7-FH-1).
        return Response(
            text=f"Playing {title}.{resumed_note}",
            session_id=ctx.session_id,
            matched_handler=self.name,
            data={"item_type": item_type, "item_id": item_id, "speed": speed},
            music_action="start",
            replaced_queue=True,
            music_stream_url=mpd_stream_url_for(ctx.room_id),
            history_text=f"I started playing the {'book' if item_type == sa.ITEM_AUDIOBOOK else 'episode'}."
            + resumed_note,
            outside_text=True,
        )

    async def _chapter_nav(self, ctx: Context, session: AsyncSession, direction: int) -> Response:
        now = await self._current(ctx, session)
        if now is None:
            return self._reply(ctx, "Nothing spoken is playing right now.")
        chapters = now.get("chapters") or []
        if not chapters:
            # Degrade gracefully — no chapter markers, so ±60s is the closest
            # we can offer (the plan's "degrade to time-skip only").
            return await self._skip(ctx, session, 60 * direction, save_only=False)
        mpd = get_mpd_client_for(ctx.room_id)
        elapsed = await self._elapsed_in_item(now, mpd)
        starts = [int(c.get("start_sec", 0)) for c in chapters]
        # Index of the chapter we're in.
        cur_idx = 0
        for i, s in enumerate(starts):
            if elapsed >= s:
                cur_idx = i
        target_idx = max(0, min(len(starts) - 1, cur_idx + direction))
        if direction < 0 and elapsed - starts[cur_idx] > 3 and target_idx == cur_idx:
            target_idx = cur_idx  # restart current chapter if >3s in
        target_sec = starts[target_idx]
        try:
            if now.get("uris") and target_idx != cur_idx and len(now["uris"]) == len(starts):
                # A folder book: each chapter is a file in the room's queue.
                await (mpd.next() if target_idx > cur_idx else mpd.previous())
            elif now.get("uris"):
                await mpd.seek_to(0.0)  # the chapter's file, from its top
            else:
                await mpd.seek_to(float(target_sec))
        except Exception as e:
            log.warning("chapter seek failed: %s", e)
            return self._reply(ctx, "I couldn't move chapters.")
        await self._save_position(ctx, session, now, target_sec)
        ch_title = chapters[target_idx].get("title") or f"chapter {target_idx + 1}"
        return self._outside(ctx, f"{ch_title}.", "I said the chapter's title.")

    async def _skip(self, ctx: Context, session: AsyncSession, delta: int, *, save_only: bool = False) -> Response:
        now = await self._current(ctx, session)
        mpd = get_mpd_client_for(ctx.room_id)
        try:
            await mpd.seek_cur(float(delta))
            elapsed = await mpd.elapsed_sec()
        except Exception as e:
            log.warning("skip failed: %s", e)
            return self._reply(ctx, "I couldn't skip.")
        if now is not None and elapsed is not None:
            await self._save_position(
                ctx, session, now, int(elapsed + await self._file_start(now, mpd)))
        verb = "forward" if delta >= 0 else "back"
        return self._reply(ctx, f"Skipped {verb} {abs(delta)} seconds.")

    async def _set_speed(self, ctx: Context, session: AsyncSession, speed: float) -> Response:
        speed = max(0.5, min(3.0, speed))
        now = await self._current(ctx, session)
        if now is None:
            return self._reply(ctx, "Nothing spoken is playing to change the speed of.")
        await sa.set_speed(
            session, item_type=now["item_type"], item_id=now["item_id"],
            device_id=self._device(ctx), person_id=ctx.person_id, speed=speed,
        )
        # ⚠ Satellite audible-rate change is a documented TODO (MPD has no
        # native rate control). We persist the per-item speed so the browser
        # applies it natively and the value survives; the spoken confirmation
        # is honest about it taking effect on the browser player.
        return self._reply(
            ctx,
            f"Playback speed set to {self._fmt_speed(speed)}. "
            "It applies on the browser player; speed in the rooms is coming soon.",
        )

    async def _time_left(self, ctx: Context, session: AsyncSession) -> Response:
        now = await self._current(ctx, session)
        if now is None:
            return self._reply(ctx, "Nothing spoken is playing right now.")
        mpd = get_mpd_client_for(ctx.room_id)
        elapsed = await self._elapsed_in_item(now, mpd)
        chapters = now.get("chapters") or []
        duration = now.get("duration_sec")
        # End of current chapter, or end of item if no chapters.
        end = None
        if chapters:
            starts = [int(c.get("start_sec", 0)) for c in chapters]
            for i, s in enumerate(starts):
                if s > elapsed:
                    end = s
                    break
            if end is None:
                end = duration
        else:
            end = duration
        if end is None:
            return self._reply(ctx, "I don't know how long is left.")
        remaining = max(0, int(end - elapsed))
        return self._reply(ctx, f"About {self._fmt_dur(remaining)} left in this chapter.")

    async def _now_listening(self, ctx: Context, session: AsyncSession) -> Response:
        now = await self._current(ctx, session)
        if now is None:
            return self._reply(ctx, "Nothing spoken is playing right now.")
        kind = "audiobook" if now["item_type"] == sa.ITEM_AUDIOBOOK else "podcast"
        return self._outside(ctx, f"This is the {kind}, {now.get('title') or 'unknown'}.",
                             f"I said which {kind} this is.")

    async def _subscribe(self, ctx: Context, session: AsyncSession, show: str) -> Response:
        """Resolve a show NAME to an RSS feed via iTunes Search (keyless) and
        add it. Network path — ``fallback_offline`` short-circuits this.

        The reply promises downloads only when the feed poller is on (fix
        B4); the directory's artwork is stored on the server in the
        background (fix B11)."""
        if not show:
            return self._reply(ctx, "Which podcast should I subscribe to?")
        if egress.internet_turned_off():
            return self._reply(ctx, _subscribe_offline_text(admin=ctx.proven_admin))
        try:
            feed_url, title, artwork = await self._itunes_lookup(show)
        except PodcastDirectoryUnreachable:
            # The lookup itself failed (a network error, a timeout, an
            # HTTP error): nothing was searched, so don't say "couldn't find".
            return self._reply(
                ctx,
                "I couldn't reach the podcast directory just now. Try again in a moment.",
            )
        if not feed_url:
            return self._reply(
                ctx, f"I couldn't find a podcast called {show} to subscribe to."
            )
        row = (
            await session.execute(
                text(
                    """
                    INSERT INTO podcast_subscriptions (feed_url, title, keep_n, artwork)
                    VALUES (:url, :title, :keep, :artwork)
                    ON CONFLICT (feed_url) DO UPDATE
                       SET artwork = COALESCE(podcast_subscriptions.artwork, EXCLUDED.artwork)
                    RETURNING id, artwork
                    """
                ),
                {"url": feed_url, "title": title or show, "keep": 5, "artwork": artwork},
            )
        ).first()
        await session.execute(text("SELECT pg_notify('podcasts_changed', 'subscribe')"))
        if row is not None and row[1]:
            from domovoi import podcast_artwork

            podcast_artwork.schedule_ensure(int(row[0]), row[1])
        name = title or show
        if settings.podcast_feed_poller_enabled:
            return self._reply(
                ctx, f"Subscribed to {name}. I'll download new episodes as they come out."
            )
        return self._reply(
            ctx,
            f"Subscribed to {name}. Automatic downloads are off, so new episodes "
            "won't download on their own; you can turn them on in Settings.",
        )

    async def _itunes_lookup(self, show: str) -> tuple[str | None, str | None, str | None]:
        """iTunes Search API → (feedUrl, collectionName, artworkUrl600).
        Keyless, rate-limited; best-effort. Goes out through the egress
        choke point, so it is refused when internet access is turned off.
        ``(None, None, None)`` when the directory answered with no match;
        :class:`PodcastDirectoryUnreachable` when the lookup itself failed."""
        try:
            async with egress.async_client(timeout=8.0) as client:
                r = await client.get(
                    "https://itunes.apple.com/search",
                    params={"term": show, "media": "podcast", "limit": 1},
                )
                r.raise_for_status()
                data = r.json()
        except egress.InternetTurnedOff:
            # Refused before anything was sent (the box is set to stay off
            # the internet): no lookup, no match.
            return None, None, None
        except Exception as e:
            log.warning("itunes podcast lookup failed for %r: %s", show, e)
            raise PodcastDirectoryUnreachable(str(e)) from e
        results = (data.get("results") if isinstance(data, dict) else None) or []
        if not results:
            return None, None, None
        top = results[0]
        return (
            top.get("feedUrl"),
            top.get("collectionName"),
            top.get("artworkUrl600") or top.get("artworkUrl100"),
        )

    # ─── Session-context bookkeeping ────────────────────────────────────
    async def _current(self, ctx: Context, session: AsyncSession) -> dict[str, Any] | None:
        if not ctx.session_id:
            return None
        try:
            data = await SessionRepository(session).get_context(ctx.session_id) or {}
        except Exception:
            return None
        val = data.get(_CTX_KEY)
        return val if isinstance(val, dict) else None

    async def _remember(self, ctx: Context, session: AsyncSession, item: dict[str, Any]) -> None:
        if not ctx.session_id or ctx.no_player:
            # No player of the client's own (the dashboard's typed chat):
            # nothing will play, so nothing is remembered as playing.
            return
        try:
            await SessionRepository(session).set_context_key(ctx.session_id, _CTX_KEY, item)
        except Exception as e:
            log.debug("couldn't remember spoken item: %s", e)

    async def _save_position(self, ctx: Context, session: AsyncSession, now: dict[str, Any], pos: int) -> None:
        try:
            await sa.upsert_position(
                session, item_type=now["item_type"], item_id=now["item_id"],
                device_id=self._device(ctx), person_id=ctx.person_id,
                position_sec=int(pos),
            )
        except Exception as e:
            log.debug("couldn't save position: %s", e)

    @staticmethod
    async def _file_start(now: dict[str, Any], mpd: Any) -> int:
        """Where the room's current song starts in the item: 0, except for a
        folder book, where it is that chapter file's start in the book."""
        uris, starts = now.get("uris"), now.get("starts")
        if not uris or not starts or len(uris) != len(starts):
            return 0
        try:
            song = await mpd.current_song() or {}
        except Exception:
            return 0
        f = song.get("file")
        return int(starts[uris.index(f)]) if f in uris else 0

    async def _elapsed_in_item(self, now: dict[str, Any], mpd: Any) -> float:
        """The room's place in the item: MPD's elapsed in the song, plus the
        song's start in the book for a folder book."""
        try:
            elapsed = await mpd.elapsed_sec() or 0.0
        except Exception:
            elapsed = 0.0
        return elapsed + await self._file_start(now, mpd)

    # ─── Small helpers ──────────────────────────────────────────────────
    def _device(self, ctx: Context) -> str:
        return ctx.room_id or "default"

    def _reply(self, ctx: Context, text_: str) -> Response:
        return Response(text=text_, session_id=ctx.session_id, matched_handler=self.name)

    def _outside(self, ctx: Context, text_: str, stand_in: str) -> Response:
        """A reply that reads out a title from the file or the feed: the
        chat model's history keeps ``stand_in`` (R7-FH-1)."""
        return Response(text=text_, session_id=ctx.session_id, matched_handler=self.name,
                        history_text=stand_in, outside_text=True)

    @staticmethod
    def _fmt_dur(sec: int) -> str:
        sec = int(sec)
        h, rem = divmod(sec, 3600)
        m, s = divmod(rem, 60)
        if h:
            return f"{h} hour{'s' if h != 1 else ''} {m} minute{'s' if m != 1 else ''}"
        if m:
            return f"{m} minute{'s' if m != 1 else ''}"
        return f"{s} second{'s' if s != 1 else ''}"

    @staticmethod
    def _fmt_speed(speed: float) -> str:
        return f"{speed:g}x"
