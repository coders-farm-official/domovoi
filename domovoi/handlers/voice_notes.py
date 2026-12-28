"""VoiceNotesHandler — quick text capture against the `voice_notes` table.

Three usage shapes:

1. "jot down: replace the air filter" — any verb in the capture set
   (jot, write, note, save) followed by an optional " down" + the note
   body (separated by ":" or just whitespace).
2. "what did I jot down today" — read back recent notes within a window
   (today, yesterday, this week, recently).
3. "what was my last note" / "read my last note" — most-recent single note.

Fully local (`requires_network="no"`). Writes go to the `voice_notes`
table (V001 schema, untouched). The note's `room_id` is the room it was
captured from — useful for later "what did I jot down in the office"
queries (future).
"""

from __future__ import annotations

import logging
import re
from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from domovoi.friend_houses.messages import say_saved
from domovoi.db.repositories import VoiceNotesRepository, utcnow
from domovoi.handlers.base import FastPath, Handler, HandlerDisplay
from domovoi.handlers.shared import ask_detail, dictation
from domovoi.house_facts import GENERIC_OBJECT
from domovoi.models import Context, Intent, Response

log = logging.getLogger(__name__)

#: A note taken back as it was said ("…, never mind").
NOT_SAVED_TEXT = "Okay, I won't save it."


# ─── Fast-path regexes ────────────────────────────────────────────────────

#: "What should I note down?": a note command with nothing to note
#: (UTIL-09), parked so the next turn is the note (ask_detail).
ASK_NOTE_KIND = "core.note_what"
ASK_NOTE_TEXT = "What should I note down?"

# "jot down", "jot this down", "write that down", "note this", "save a
# note", "take a note", "make a note", "write it down": the command alone.
# UTIL-09: _ADD_RE's optional groups backtracked and saved "down" (or
# "this", "that", "a note") as the note.
_ASK_NOTE_RE = re.compile(
    r"^(?:(?:jot|write|note|save)(?: (?:this|that|it))?(?: down)?(?: (?:a )?note)?"
    r"|(?:take|make|leave|save|write) (?:a |me a )?note)"
    r"(?:,? (?:please|for me|for us))?\Z"
)
#: What a body made only of the command's own words is ("down", "that
#: down", "it down", "a note"): nothing to note.
_PARTICLES_RE = re.compile(r"^(?:(?:this|that|it|down|a|note)\b\s*)+\Z")

# "jot down: replace the air filter" / "jot down replace the air filter"
# / "save a note: ..." / "write down ..." / "note that ..." / "take a note: ..."
_CAPTURE_VERBS = r"(?:jot|write|note|save|(?:take|make) a note(?: of)?)"
_ADD_RE = re.compile(
    rf"^{_CAPTURE_VERBS}"
    # "write me a poem" asks for writing, not a note to keep: the note
    # would be "me a poem".
    r"(?! (?:me|us) (?:a |an |another |one )?(?:\w+ )?"
    r"(?:poem|story|song|joke|haiku|limerick|riddle|rhyme)s?\b)"
    r"(?: this)?(?: down)?"
    r"(?: a note)?(?: that)?"
    # "(can you) jot down things", "note stuff down": a question about the
    # ability, never a note called "things" (G1; house_facts answers it).
    rf"\s*[:,]?\s+(?!(?:down )?(?:{GENERIC_OBJECT})(?: down)?(?:,? (?:please|for me|for us))?$)(?P<body>.+)$"
)

# "what did I jot down today" / "what notes did I take this week" /
# "read my notes from today"
_READ_WINDOW_RE = re.compile(
    r"^(?:"
    r"what (?:did i (?:jot down|note|save|write down)|notes did i (?:take|jot|save))"
    r"|read (?:me |us )?(?:my |the )?notes?(?: from)?"
    r")\s*(?P<window>today|yesterday|this week|recently)?$"
)

# "what was my last note" / "read my last note" / "read me my last note"
_READ_LATEST_RE = re.compile(
    r"^(?:"
    r"what was my (?:last|most recent) note"
    r"|read (?:me )?my (?:last|most recent) note"
    r")$"
)

_WINDOW_DELTAS = {
    "today": timedelta(days=1),
    "yesterday": timedelta(days=2),
    "this week": timedelta(days=7),
    "recently": timedelta(days=30),
}


def _strip_leading_filler(s: str) -> str:
    """Drop a leading "that " or "down " that the regex's optional groups
    can't fully absorb when phrasing varies (e.g. "jot down that pizza is
    here" → after the regex captures "down" + ":" + body, body might
    start with "that ").
    """
    cleaned = s.strip()
    for prefix in ("that ", "down ", "this "):
        if cleaned.lower().startswith(prefix):
            cleaned = cleaned[len(prefix):]
    return cleaned.rstrip(".,!?")


class VoiceNotesHandler(Handler):
    name = "voice_notes"
    # band rationale: after intercom (210) — see the "tell the kitchen X" note there —
    # and after documents (225), which owns "write / take / draft a letter …"
    # (this capture's "write" took "write a letter to the landlord" as a note
    # reading "a letter to the landlord" before it). "write a note to the
    # letter carrier" and "write down …" are still notes: documents' letter
    # pattern refuses a word like "note" or "down" before "letter".
    priority_band = 230
    display = HandlerDisplay(label="Voice Notes", tone="comms")
    confirmation_kinds = (ASK_NOTE_KIND,)
    choice_kinds = (ASK_NOTE_KIND,)
    example_phrases = (
        "jot down buy milk and eggs",
        "read my notes",
    )
    requires_network = "no"

    tool_schema = {
        "name": "voice_notes",
        "description": (
            "Capture short notes against the local notes log, or read them "
            "back. Notes are stamped with the room they were captured "
            "from and the wall-clock time."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["add", "read_window", "read_latest"],
                },
                "body": {
                    "type": "string",
                    "description": "Note body (for add action).",
                },
                "window": {
                    "type": "string",
                    "enum": ["today", "yesterday", "this week", "recently"],
                    "description": "Time window for read_window (default: recently).",
                },
            },
            "required": ["action"],
        },
    }

    def __init__(self) -> None:
        self.fast_paths = [
            FastPath(_READ_LATEST_RE, VoiceNotesHandler._latest_from_match),
            FastPath(_READ_WINDOW_RE, VoiceNotesHandler._window_from_match),
            # The command alone ("jot down"): ask for the note.
            FastPath(_ASK_NOTE_RE, VoiceNotesHandler._ask_for_note),
            # _ADD_RE is greediest — keep last so the read patterns get a
            # chance to match first.
            FastPath(_ADD_RE, VoiceNotesHandler._add_from_match),
        ]

    async def execute(
        self, intent: Intent, ctx: Context, session: AsyncSession
    ) -> Response:
        return Response(
            text="I didn't catch a note command.",
            session_id=ctx.session_id,
            matched_handler=self.name,
        )

    async def execute_from_tool(
        self, args: dict, ctx: Context, session: AsyncSession
    ) -> Response | None:
        action = args.get("action")
        if action == "add":
            body = (args.get("body") or "").strip()
            if not body or _PARTICLES_RE.match(body.lower().rstrip(".,!?")):
                return await self._ask_for_note(None, ctx, session)
            return await self._add(body, ctx, session)
        if action == "read_window":
            window = args.get("window") or "recently"
            return await self._read_window(window, ctx, session)
        if action == "read_latest":
            return await self._read_latest(ctx, session)
        # Not an action this tool has (or none at all): declined, so the
        # Q&A model answers the turn. Never "I don't know how to <action>
        # ..." — with an empty action that was a garbled sentence (LLM-01).
        return None

    # ─── Fast-path adapters ───────────────────────────────────────────
    async def _add_from_match(
        self, m: re.Match[str], ctx: Context, session: AsyncSession
    ) -> Response:
        if dictation.cancels(m.group("body")):
            # "jot down call the plumber, never mind": taken back as it was
            # said (domovoi/handlers/shared/dictation.py), nothing kept.
            return Response(text=NOT_SAVED_TEXT, session_id=ctx.session_id, matched_handler=self.name)
        body = _strip_leading_filler(m.group("body"))
        if not body or _PARTICLES_RE.match(body.lower()):
            return await self._ask_for_note(m, ctx, session)
        return await self._add(body, ctx, session)

    async def _ask_for_note(
        self, m: re.Match[str] | None, ctx: Context, session: AsyncSession
    ) -> Response:
        """"What should I note down?", parked (ask_detail): the next turn
        is the note ("jot down: " + the answer, through _ADD_RE), "never
        mind" drops it, a bare yes asks again."""
        return await ask_detail.ask(
            self, ctx, session, kind=ASK_NOTE_KIND, question=ASK_NOTE_TEXT,
            prefixes=("jot down: ",),
        )

    async def handle_choice_reply(
        self, kind: str, data: dict, transcript: str, ctx: Context, session: AsyncSession,
    ) -> Response | None:
        """The answer to "What should I note down?"."""
        if kind not in self.choice_kinds:
            return None
        return await ask_detail.answer(self, kind, data, transcript, ctx, session)

    async def handle_confirmation(
        self, kind: str, data: dict, affirmative: bool, ctx: Context, session: AsyncSession,
    ) -> Response:
        # A bare yes or no to the question (a choice the router didn't
        # know was parked, after a restart).
        return await ask_detail.answer(
            self, kind, data, "yes" if affirmative else "no", ctx, session,
        ) or Response(text="Okay.", session_id=ctx.session_id, matched_handler=self.name)

    async def _window_from_match(
        self, m: re.Match[str], ctx: Context, session: AsyncSession
    ) -> Response:
        window = m.groupdict().get("window") or "recently"
        return await self._read_window(window, ctx, session)

    async def _latest_from_match(
        self, m: re.Match[str], ctx: Context, session: AsyncSession
    ) -> Response:
        return await self._read_latest(ctx, session)

    # ─── Core actions ─────────────────────────────────────────────────
    async def _add(
        self, body: str, ctx: Context, session: AsyncSession
    ) -> Response:
        await VoiceNotesRepository(session).add(room_id=ctx.room_id, body=body)
        return Response(
            text="Got it.",
            session_id=ctx.session_id,
            matched_handler=self.name,
        )

    async def _read_window(
        self, window: str, ctx: Context, session: AsyncSession
    ) -> Response:
        delta = _WINDOW_DELTAS.get(window, _WINDOW_DELTAS["recently"])
        since = utcnow() - delta
        rows = await VoiceNotesRepository(session).added_within(since=since)
        if not rows:
            label = window if window in _WINDOW_DELTAS else "that window"
            return Response(
                text=f"No notes from {label}.",
                session_id=ctx.session_id,
                matched_handler=self.name,
            )
        # Spoken summary: count + the most recent body verbatim. Reading
        # all of them aloud gets long; the user can ask "what was my last
        # note" to hear just one.
        bodies = [r[2] for r in rows]
        if len(bodies) == 1:
            return Response(
                text=await say_saved(f"One note: {bodies[0]}.") or "I couldn't read that out just now.",
                session_id=ctx.session_id,
                matched_handler=self.name,
            )
        return Response(
            text=await say_saved(
                f"{len(bodies)} notes. The most recent: {bodies[0]}. "
                f"Before that: {bodies[1]}."
            ) or "I couldn't read that out just now.",
            session_id=ctx.session_id,
            matched_handler=self.name,
        )

    async def _read_latest(
        self, ctx: Context, session: AsyncSession
    ) -> Response:
        latest = await VoiceNotesRepository(session).latest()
        if latest is None:
            return Response(
                text="You haven't taken any notes yet.",
                session_id=ctx.session_id,
                matched_handler=self.name,
            )
        _id, _room, body, _at = latest
        return Response(
            text=await say_saved(f"Your last note: {body}.") or "I couldn't read that out just now.",
            session_id=ctx.session_id,
            matched_handler=self.name,
        )
