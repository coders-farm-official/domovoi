from __future__ import annotations

import logging
import re
from datetime import timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from domovoi.clients.mpd import MPDNotProvisioned, get_mpd_client_for
from domovoi.db.repositories import utcnow
from domovoi.handlers.base import FastPath, Handler, HandlerDisplay
from domovoi.handlers.shared.tool_gate import is_plain_knowledge_question
from domovoi.models import Context, Response

log = logging.getLogger(__name__)


def _try_announce(app: Any, room_id: str | None, text: str) -> None:
    """Best-effort fan an announcement into the originating room's
    WebSocket. Mirrors timer_watcher's reminder dispatch — same
    look-up, same failure semantics (drop silently if the Pi went
    away). Logs at WARNING when the room can't be reached so a missed
    completion announcement is at least visible in journalctl.
    """
    if app is None or room_id is None:
        log.warning(
            "library enrichment done; can't announce (no app/room): %r",
            text,
        )
        return
    sessions = getattr(app.state, "active_sessions", None) or {}
    target = sessions.get(room_id)
    if target is None:
        log.warning(
            "library enrichment done for room=%s but Pi is offline; "
            "dropping announcement: %r",
            room_id, text,
        )
        return
    import asyncio
    asyncio.create_task(
        target.announce(text), name=f"library-enrich-done-{room_id}",
    )


# What to say when the sweep didn't run (enrich_library's ``skipped``).
_ENRICH_SKIPPED_REPLY = {
    "disabled": "Song recognition is turned off on the server, so I didn't identify any songs.",
    "offline": "I lost the internet, so I'll identify your songs when it's back.",
    "no_provider": (
        "I can't identify songs yet: that needs a free AcoustID key or the "
        "Shazam add-on."
    ),
    "running": "I'm already identifying your songs; that pass carries on.",
}


def _format_enrich_summary(counts: dict[str, Any]) -> str:
    """Voice-friendly one-liner reporting how the sweep went. Picks
    just the headline numbers — full counts go to the log."""
    skipped_reason = counts.get("skipped") or ""
    if skipped_reason == "internet_off":
        from domovoi import egress

        return egress.spoken_offline_reply("identify songs")
    if skipped_reason:
        return _ENRICH_SKIPPED_REPLY.get(
            skipped_reason, "I couldn't identify your songs this time."
        )
    matched = counts.get("matched", 0)
    no_match = counts.get("no_match", 0)
    errors = counts.get("errors", 0)
    skipped = counts.get("skipped_missing_file", 0)
    total = matched + no_match + errors + skipped
    if counts.get("aborted"):
        done = f"I identified {matched} so far" if matched else "I didn't identify any"
        return (
            "I stopped identifying songs because the lookups kept failing — "
            f"{done}; the rest wait for the next try. Check the logs."
        )
    if total == 0:
        return "Library enrichment done — nothing needed updating."
    pieces = [f"identified {matched} of {total} tracks"]
    if no_match:
        pieces.append(f"{no_match} couldn't be matched")
    if errors:
        pieces.append(f"{errors} will be tried again later")
    if skipped:
        pieces.append(f"{skipped} files were missing")
    detail = ", ".join(pieces)
    return f"Library enrichment done — {detail}."


_FIND_RE = re.compile(r"^(?:find|search(?: for)?) (.+?) in my library$")
# A bare "is ..." is the opener of any yes/no question ("is it true
# that...", "is the oven on") and must not be poached from band 310 —
# it only means the library when "in my library" closes the sentence.
# "do i have" / "have i got" keep the suffix optional.
_HAVE_RE = re.compile(
    r"^(?:do i have|have i got|is(?= .+ in my library$)) (.+?)(?: in my library)?$"
)
_ADDED_WHEN_RE = re.compile(r"^what did i add (today|yesterday|this week|recently)$")
# "what's new in my music library" / "anything new in the library" /
# "what's been added to my library lately": the recently added tracks.
# News (band 260) leaves these to this handler: its "what's new in X"
# keeps every other X ("what's new in science").
_LIBRARY = r"(?:(?:my|our|the) (?:music )?(?:library|collection)|(?:my|our) music)"
_WHATS_NEW_RE = re.compile(
    rf"^(?:what'?s|whats|what is|is there anything|anything) new in {_LIBRARY}$"
    rf"|^what(?:'s| has| have) (?:been )?(?:added|new) (?:to|in) {_LIBRARY}"
    r"(?: (?:lately|recently|this week))?$"
)
_COUNT_RE = re.compile(r"^(?:how many (?:songs|tracks|albums)(?: do i have)?|library count)$")
# Voice trigger for the AcoustID/Shazam fingerprint enrichment pass.
# Phrasings tuned for the most natural spoken intent: clean up tags,
# fingerprint, identify what's in the library. Anchors block the
# pattern from poaching unrelated phrases like "enrich me spiritually."
_ENRICH_RE = re.compile(
    r"^(?:"
    r"enrich (?:my |the )?library"
    r"|fingerprint (?:my |the )?(?:music|library|tracks)"
    r"|(?:identify|tag|clean up|fix) (?:my |the )?(?:music|library|tracks)(?: tags)?"
    r"|tag my (?:music|library|tracks)"
    r")$"
)


class LibraryHandler(Handler):
    """Query the local music library — what's in it, what was added when, counts.

    `requires_network="no"`: MPD + library_tracks are both local. Playback itself
    is MusicHandler's job; LibraryHandler is strictly metadata.

    Note: the ``enrich`` action's *worker* hits AcoustID + Shazam (network),
    but the handler itself returns immediately — the enrichment runs in a
    detached background task. The handler being marked
    ``requires_network="no"`` reflects the routing decision; the worker
    short-circuits gracefully when offline.
    """

    name = "library"
    # band rationale: "find X in my library" before any greedier "find X" (a media-
    #   provider plugin's catch-all lives in band 900, dead last).
    priority_band = 310
    display = HandlerDisplay(label="Library", tone="media")
    example_phrases = (
        "how many songs do I have",
        "what did I add this week",
        "what's new in my music library",
    )
    chat_exposed = True  # organic media tool in chat mode (#8)
    requires_network = "no"

    tool_schema = {
        "name": "library",
        "description": (
            "Search the local music library for tracks by title, artist, or album; "
            "ask what was recently added; count tracks. Does NOT play music — use "
            "the `music` tool for playback."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["search", "have", "added_recently", "count", "enrich"],
                },
                "query": {"type": "string"},
                "window": {
                    "type": "string",
                    "enum": ["today", "yesterday", "this_week", "recently"],
                    "default": "recently",
                },
            },
            "required": ["action"],
        },
    }

    def __init__(self) -> None:
        self.fast_paths = [
            # Before "is X in my library": "is there anything new in my
            # library" is this question, not a search for "there anything new".
            FastPath(_WHATS_NEW_RE, LibraryHandler._whats_new_from_match),
            FastPath(_FIND_RE, LibraryHandler._find_from_match),
            FastPath(_HAVE_RE, LibraryHandler._have_from_match),
            FastPath(_ADDED_WHEN_RE, LibraryHandler._added_from_match),
            FastPath(_COUNT_RE, LibraryHandler._count_from_match, early_commit="A"),
            FastPath(_ENRICH_RE, LibraryHandler._enrich_from_match),
        ]

    def offers_tool(self, transcript: str) -> bool:
        # The library holds MUSIC, but shown the schema a small tool
        # model reads any "who wrote X" as a catalogue lookup: "who
        # wrote pride and prejudice" -> library(action=search) -> "I
        # didn't find Pride and Prejudice in your library."
        # (qwen2.5:14b, the repo default, F-V004). A who/whose/whom/why/
        # where question about the world — nothing musical and nothing
        # about the house in it (shared/tool_gate.py) — can't be a library
        # turn, so withhold there and let the QA fallthrough answer. Such
        # a question never reaches the router (answers_without_tools); the
        # gate keeps any other caller safe. Every other opener stays on
        # offer — "what did i add today" and "how many songs do i have"
        # are real library turns.
        #
        # A who/why/where question about the house ("where are my notes",
        # "who is at the door") does reach the router, and sees the tool:
        # withholding it there changed the router's tool list for one
        # turn, and the next ordinary turn re-read the ~800 tokens behind
        # the change — 11-15 s on a CPU host (qwen3:8b, measured
        # 2026-09-30) — for a tool the model hadn't picked.
        return not is_plain_knowledge_question(transcript)

    async def execute(self, intent, ctx, session):
        return Response(
            text="I didn't catch a library command.",
            session_id=ctx.session_id,
            matched_handler=self.name,
        )

    async def execute_from_tool(self, args, ctx, session):
        action = args.get("action")
        if action == "search":
            return await self._search(args.get("query") or "", ctx, session)
        if action == "have":
            return await self._have(args.get("query") or "", ctx, session)
        if action == "added_recently":
            window = args.get("window") or "recently"
            return await self._added_within(window, ctx, session)
        if action == "count":
            return await self._count(ctx, session)
        if action == "enrich":
            return await self._enrich(ctx, session)
        # Not an action this tool has (or none at all): declined, so the
        # Q&A model answers the turn. Never "I don't know how to <action>
        # ..." — with an empty action that was a garbled sentence (LLM-01).
        return None

    # ─── Fast-path adapters ─────────────────────────────────────────────
    async def _find_from_match(self, m, ctx, session):
        return await self._search(m.group(1).strip(), ctx, session)

    async def _have_from_match(self, m, ctx, session):
        return await self._have(m.group(1).strip(), ctx, session)

    async def _added_from_match(self, m, ctx, session):
        return await self._added_within(m.group(1).strip().replace(" ", "_"), ctx, session)

    async def _whats_new_from_match(self, m, ctx, session):
        return await self._added_within("recently", ctx, session)

    async def _count_from_match(self, m, ctx, session):
        return await self._count(ctx, session)

    async def _enrich_from_match(self, m, ctx, session):
        return await self._enrich(ctx, session)

    # ─── Core actions ───────────────────────────────────────────────────
    async def search_library(
        self, query: str, room_id: str | None = None
    ) -> list[dict[str, Any]]:
        """Public helper so a media-provider plugin's fallback_offline can
        query locally.

        Every per-room MPD indexes the same shared ``/music`` mount so the
        answer to "do I have X?" is the same regardless of which daemon
        we ask. Callers that have a ``room_id`` should pass it so the
        connection lands on the right daemon (avoids needlessly waking
        the default room's MPD on a query from another room).
        """
        mpd = get_mpd_client_for(room_id)
        try:
            # Read-only search — a metadata question ("do I have X?", "find X")
            # must NOT clear the queue and start playing. play_search would.
            song = await mpd.search_only({"any": query})
        except Exception as e:
            log.warning("library search via MPD failed: %s", e)
            return []
        return [song] if song else []

    async def _db_search(
        self, query: str, session: AsyncSession | None
    ) -> list[dict[str, Any]]:
        """Substring search over ``library_tracks`` — the MPD-free path.

        The indexer fills this table from the same shared ``/music``
        mount every per-room MPD indexes, so it answers the same
        question when no daemon exists. ``%`` / ``_`` / ``\\`` in the
        spoken query are escaped so a title containing an underscore
        can't turn into a wildcard (same class of bug the trigram dedup
        index was introduced to avoid).
        """
        if session is None:
            return []
        needle = (
            query.lower()
            .replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
        )
        try:
            result = await session.execute(
                text(
                    """
                    SELECT title, artist, album, file_path
                    FROM library_tracks
                    WHERE LOWER(title)  LIKE :q ESCAPE '\\'
                       OR LOWER(artist) LIKE :q ESCAPE '\\'
                       OR LOWER(album)  LIKE :q ESCAPE '\\'
                    ORDER BY added_at DESC
                    LIMIT 1
                    """
                ),
                {"q": f"%{needle}%"},
            )
        except Exception as e:
            log.warning("library search via library_tracks failed: %s", e)
            return []
        row = result.first()
        if row is None:
            return []
        return [{
            "title": row[0],
            "artist": row[1],
            "album": row[2],
            "file": row[3],
        }]

    async def _library_hits(
        self, query: str, ctx: Context, session: AsyncSession | None
    ) -> list[dict[str, Any]]:
        """Look up ``query``, preferring MPD but never requiring it.

        "Do I have X?" is a metadata question, not playback: a room whose
        satellite has never connected has no MPD daemon yet, and letting
        ``MPDNotProvisioned`` reach the router makes it answer with the
        no-speakers *playback* wording (F-V007). Fall back to
        ``library_tracks`` instead, which holds the same catalogue.
        """
        try:
            return await self.search_library(query, ctx.room_id)
        except MPDNotProvisioned:
            log.info(
                "no MPD provisioned for room=%r; answering library "
                "lookup from library_tracks", ctx.room_id,
            )
            return await self._db_search(query, session)

    async def _search(self, query: str, ctx: Context, session: AsyncSession) -> Response:
        if not query:
            return Response(
                text="What should I search for?",
                session_id=ctx.session_id,
                matched_handler=self.name,
            )
        hits = await self._library_hits(query, ctx, session)
        if not hits:
            return Response(
                text=f"I didn't find {query} in your library.",
                session_id=ctx.session_id,
                matched_handler=self.name,
            )
        song = hits[0]
        title = song.get("title") or song.get("file", "").split("/")[-1]
        artist = song.get("artist")
        if artist:
            text_out = f"Yes — I have {title} by {artist}."
        else:
            text_out = f"Yes — I have {title}."
        return Response(
            text=text_out,
            session_id=ctx.session_id,
            matched_handler=self.name,
            data={"hits": hits},
        )

    async def _have(self, query: str, ctx: Context, session: AsyncSession) -> Response:
        if not query:
            return Response(
                text="Have what?",
                session_id=ctx.session_id,
                matched_handler=self.name,
            )
        hits = await self._library_hits(query, ctx, session)
        if hits:
            song = hits[0]
            detail = song.get("title") or song.get("file", "").split("/")[-1]
            return Response(
                text=f"Yes — I have {detail}.",
                session_id=ctx.session_id,
                matched_handler=self.name,
            )
        return Response(
            text=f"No — I don't have {query} in your library.",
            session_id=ctx.session_id,
            matched_handler=self.name,
        )

    async def _added_within(
        self, window: str, ctx: Context, session: AsyncSession
    ) -> Response:
        delta = {
            "today": timedelta(days=1),
            "yesterday": timedelta(days=2),
            "this_week": timedelta(days=7),
            "recently": timedelta(days=30),
        }.get(window, timedelta(days=30))
        since = utcnow() - delta

        result = await session.execute(
            text(
                """
                SELECT title, artist, added_at
                FROM library_tracks
                WHERE added_at >= :since
                ORDER BY added_at DESC
                LIMIT 10
                """
            ),
            {"since": since},
        )
        rows = result.all()
        if not rows:
            return Response(
                text=(
                    "Nothing new in the library in the last 30 days."
                    if window == "recently"
                    else "Nothing added in that window."
                ),
                session_id=ctx.session_id,
                matched_handler=self.name,
            )
        names = [f"{r[0]} by {r[1]}" if r[1] else (r[0] or "untitled") for r in rows]
        if len(names) == 1:
            text_out = f"One addition: {names[0]}."
        else:
            text_out = f"{len(names)} additions — including {names[0]} and {names[1]}."
        return Response(
            text=text_out,
            session_id=ctx.session_id,
            matched_handler=self.name,
            data={"tracks": [{"title": r[0], "artist": r[1], "added_at": r[2].isoformat()} for r in rows]},
        )

    async def _count(self, ctx: Context, session: AsyncSession) -> Response:
        result = await session.execute(text("SELECT COUNT(*) FROM library_tracks"))
        n = int(result.scalar_one() or 0)
        return Response(
            text=f"Your library has {n} track{'s' if n != 1 else ''}.",
            session_id=ctx.session_id,
            matched_handler=self.name,
        )

    async def _enrich(self, ctx: Context, session: AsyncSession) -> Response:
        """Voice-triggered AcoustID/Shazam enrichment pass.

        Kicks the enricher worker in a detached background task and
        returns immediately — the actual sweep takes ~1 second per
        unenriched track, so a 100-track first pass is ~2 minutes
        and we'd otherwise hold the WebSocket open the whole time.
        Reports the queued-count up front so the user knows whether
        there's work to do or everything's already enriched.

        On completion, the worker announces the result summary into
        the originating room's WebSocket via ``StreamSession.announce``
        — same plumbing reminders use. Resilient to reconnects: the
        announcement looks up the active session at completion time,
        so a Pi that drops and rejoins still hears the result.

        Before anything is queued it checks, in order: the internet
        answer (never), the probe (offline), a provider (an AcoustID key
        or the Shazam add-on) — each has its own honest reply, and none
        of them starts a sweep (fix B3).
        """
        from domovoi import egress
        from domovoi.config import settings as _settings
        from domovoi.workers import library_enricher

        if egress.internet_turned_off():
            return self._enrich_reply(
                ctx, egress.spoken_offline_reply("identify songs", admin=ctx.proven_admin)
            )
        if not ctx.online:
            return self._enrich_reply(
                ctx,
                "I can't reach the internet right now, so I'll identify your "
                "songs when it's back.",
            )
        if not library_enricher.provider_available():
            return self._enrich_reply(
                ctx,
                "I can't identify songs yet: that needs a free AcoustID key or "
                "the Shazam add-on.",
            )
        if not _settings.library_enricher_enabled:
            return self._enrich_reply(ctx, _ENRICH_SKIPPED_REPLY["disabled"])
        if library_enricher.enrich_running():
            return self._enrich_reply(
                ctx, "I'm already identifying your songs; I'll keep going."
            )

        # The unenriched tracks plus the legacy rows the sweep's one-off
        # recovery will requeue.
        unenriched = await library_enricher.waiting_count(session)

        if unenriched == 0:
            return Response(
                text=(
                    "Your library is already fully enriched — every "
                    "track has been fingerprinted and tagged."
                ),
                session_id=ctx.session_id,
                matched_handler=self.name,
            )

        # Capture references the detached task needs. Don't capture
        # `session` — it'll be closed when this request returns. The
        # worker opens its own session via session_scope().
        room_id = ctx.room_id
        app = ctx.app

        async def _run_then_announce() -> None:
            try:
                counts = await library_enricher.enrich_library()
            except Exception as e:
                log.warning("voice-triggered enricher failed: %s", e)
                _try_announce(
                    app, room_id,
                    "I hit an error while enriching your library — "
                    "check the logs.",
                )
                return
            _try_announce(app, room_id, _format_enrich_summary(counts))

        import asyncio
        asyncio.create_task(_run_then_announce(), name="library-enricher-voice")

        # Best-guess time estimate: ~1 sec per track (rate-limit) plus
        # API roundtrip, ~1.3 sec/track in practice. Round to whole
        # minutes; "a few minutes" beats "73 minutes" for short answers.
        eta_min = max(1, round(unenriched * (_settings.library_enricher_delay_sec + 0.3) / 60))
        eta_phrase = f"about {eta_min} minute{'s' if eta_min != 1 else ''}"
        return Response(
            text=(
                f"Got it — fingerprinting {unenriched} tracks now. "
                f"This'll take {eta_phrase}; I'll let you know when "
                f"it's done."
            ),
            session_id=ctx.session_id,
            matched_handler=self.name,
        )

    def _enrich_reply(self, ctx: Context, text_out: str) -> Response:
        return Response(
            text=text_out,
            session_id=ctx.session_id,
            matched_handler=self.name,
        )
