"""Clock handler — current time, date, day-of-week, year, month, plus the
date of yesterday/tomorrow.

Reads the Domovoi server host's local wall clock — no timezone arguments.
For a homelab where every Pi is on the same LAN as the Domovoi server, the
host's local time is the right answer to "what time is it?". Cross-zone
queries ("what time is it in Tokyo?") would need an Ollama-side handoff,
which is out of scope here.

Fully local; declares ``requires_network="no"``.
"""

from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from domovoi.handlers.base import FastPath, Handler, HandlerDisplay
from domovoi.models import Context, Intent, Response

log = logging.getLogger(__name__)


# ─── Fast-path regexes ────────────────────────────────────────────────────
# Router lower-cases + strips trailing punctuation before dispatching, so
# patterns are anchored on a normalized lower-case transcript.

_TIME_RE = re.compile(
    r"^(?:"
    r"what(?:'s| is) the time"
    r"|what time is it"
    r"|tell me the time"
    r"|current time"
    r"|time check"
    r"|do you (?:have|know) the time"
    r"|do you know what time it is"
    r")$"
)

# Full date — "Monday, May 4th, 2026". Covers the spoken variants for
# "what's the date" plus the bare "what's today" which conversationally
# wants the date, not just the day-of-week.
_FULL_DATE_RE = re.compile(
    r"^(?:"
    r"what(?:'s| is) (?:today's|the) date(?: today)?"
    r"|what(?:'s| is) today(?:'s date)?"
    r"|today's date"
    r"|what date is it(?: today)?"
    r")$"
)

# Day of week — "Monday". Distinct from FULL_DATE so users who want
# just the day name get a tight answer.
_DAY_OF_WEEK_RE = re.compile(
    r"^(?:"
    r"what day is (?:it|today)"
    r"|what day of the week is it"
    r")$"
)

_YEAR_RE = re.compile(
    r"^(?:"
    r"what year is it"
    r"|what(?:'s| is) (?:the |this )?year"
    r"|current year"
    r")$"
)

_MONTH_RE = re.compile(
    r"^(?:"
    r"what month is it"
    r"|what(?:'s| is) (?:the |this )?month"
    r"|current month"
    r")$"
)

_TOMORROW_RE = re.compile(
    r"^(?:"
    r"what(?:'s| is) tomorrow(?:'s date)?"
    r"|tomorrow's date"
    r"|what day is tomorrow"
    r")$"
)

_YESTERDAY_RE = re.compile(
    r"^(?:"
    r"what (?:was|is) yesterday(?:'s date)?"
    r"|yesterday's date"
    r"|what day was yesterday"
    r")$"
)

# "What time is it in the kitchen?" (1.6.0): a room of the house in a time
# question is the house's own time, never a place to look up. Online, it
# reached the volatile-question gate ("I'd need the internet to get you
# that. Should I check kitchen?"). Taken only when the words after "in"
# are a room this house has (house_names, as far as this process last read
# them), an everyday room word, or "here": "what time is it in Tokyo"
# stays a question for the model.
_TIME_IN_RE = re.compile(
    r"^(?:what time is it|what(?:'s| is) the time|tell me the time|time check|"
    r"do you (?:have|know) the time|do you know what time it is)"
    r",? (?:in|up in|down in|out in|over in) (?P<place>.+?)(?: right now| now)?$"
)
_TIME_HERE_RE = re.compile(
    r"^(?:what time is it|what(?:'s| is) the time)(?: in)? (?:here|in here|at home|in the house)(?: right now| now)?$"
)
#: Rooms most houses have, whether or not this one named them.
_ROOM_WORDS = frozenset((
    "kitchen", "living room", "lounge", "family room", "dining room", "bedroom", "master bedroom",
    "main bedroom", "guest room", "guest bedroom", "spare room", "kids room", "kids' room", "nursery",
    "playroom", "bathroom", "office", "home office", "study", "den", "garage", "basement", "attic",
    "loft", "hallway", "hall", "laundry room", "utility room", "sunroom", "porch", "patio", "garden",
    "backyard", "yard", "workshop", "gym", "library", "pantry", "cellar", "upstairs", "downstairs",
    "house", "this room", "my room", "our room",
))
_ROOM_LEAD_RE = re.compile(r"^(?:the|this|that|our|my|your) ")


def _a_room_of_the_house(place: str) -> bool:
    """``place`` (after "in") names a room: one this house has, or an
    everyday room word ("the kitchen", "Sam's room", "my bedroom")."""
    from domovoi.handlers.shared import house_names

    words = place.strip()
    if not words:
        return False
    house_names.refresh_soon()
    found = house_names.split_known(words)
    if found is not None and found.kind == "room" and not found.rest:
        return True
    bare = _ROOM_LEAD_RE.sub("", words)
    if bare in _ROOM_WORDS or words in _ROOM_WORDS:
        return True
    # "Sam's room", "the kids' bedroom", "the upstairs bathroom".
    return bool(re.fullmatch(r"(?:[a-z]+(?:'s|s')? )?(?:[a-z]+ )?(?:room|bedroom|bathroom)", bare))


class _TimeInARoom:
    """:data:`_TIME_IN_RE`, taken only for a room (:func:`_a_room_of_the_house`).
    Quacks like the ``re.Pattern`` a FastPath holds (intercom._KnownTarget)."""

    pattern = _TIME_IN_RE.pattern
    flags = _TIME_IN_RE.flags
    groupindex = _TIME_IN_RE.groupindex

    def _room(self, m: re.Match[str] | None) -> re.Match[str] | None:
        return m if m is not None and _a_room_of_the_house(m.group("place")) else None

    def match(self, string: str, *args) -> re.Match[str] | None:
        return self._room(_TIME_IN_RE.match(string, *args))

    def fullmatch(self, string: str, *args) -> re.Match[str] | None:
        return self._room(_TIME_IN_RE.fullmatch(string, *args))

    def search(self, string: str, *args) -> re.Match[str] | None:
        return self._room(_TIME_IN_RE.search(string, *args))

    def __repr__(self) -> str:
        return f"_TimeInARoom({self.pattern!r})"


_TIME_IN_A_ROOM = _TimeInARoom()


# ─── Formatting helpers ───────────────────────────────────────────────────

def _ordinal(n: int) -> str:
    """1st, 2nd, 3rd, 4th, ..., 21st, 22nd, ...

    The 11/12/13 carve-out is the irregular case: "11th" not "11st".
    Generalizes correctly past 100 (111th, 112th, 113th).
    """
    if 11 <= n % 100 <= 13:
        return f"{n}th"
    suffix = ["th", "st", "nd", "rd", "th", "th", "th", "th", "th", "th"][n % 10]
    return f"{n}{suffix}"


def _format_time(now: datetime) -> str:
    """12-hour clock without leading zero, e.g. '3:47 PM' or '12:00 AM'.

    Built manually rather than via strftime because the cross-platform
    leading-zero strip flag varies (``%-I`` on POSIX, ``%#I`` on Windows)
    and ``%I`` alone gives "03:47 PM", which sounds clipped through TTS.
    """
    h = now.hour
    suffix = "AM" if h < 12 else "PM"
    h12 = h % 12 or 12
    return f"{h12}:{now.minute:02d} {suffix}"


def _format_full_date(d: date) -> str:
    """'Monday, May 4th, 2026'."""
    return f"{d.strftime('%A, %B')} {_ordinal(d.day)}, {d.year}"


def _format_short_date(d: date) -> str:
    """'Monday, May 4th' — for tomorrow / yesterday where the year is
    rarely useful (and would distract on Dec 31 → "Tuesday, January 1st,
    2027" feels overspecified). Year-changing edge cases are 2 days a year;
    not worth special-casing.
    """
    return f"{d.strftime('%A, %B')} {_ordinal(d.day)}"


def _now() -> datetime:
    """Local wall-clock. Tiny indirection so tests can monkeypatch."""
    return datetime.now()


# ─── Handler ──────────────────────────────────────────────────────────────

class ClockHandler(Handler):
    name = "clock"
    # band rationale: utility cluster; no known collisions.
    priority_band = 170
    # Reads only (a loud room answers it without asking first: loud_room).
    read_only = True
    display = HandlerDisplay(label="Clock", tone="info")
    example_phrases = (
        "what time is it",
        "what day is it",
    )
    requires_network = "no"

    tool_schema = {
        "name": "clock",
        "description": (
            "Report the CURRENT time, date, day of the week, year, month, "
            "or the date of yesterday/tomorrow against the local wall clock. "
            "Not for historical or future dates ('when was X signed', 'when "
            "is easter') — only what the clock says now. No timezone "
            "arguments — pick the closest 'kind' to what the user asked for."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "kind": {
                    "type": "string",
                    "enum": [
                        "time",
                        "date",
                        "day_of_week",
                        "year",
                        "month",
                        "tomorrow",
                        "yesterday",
                    ],
                },
            },
            "required": ["kind"],
        },
    }

    def __init__(self) -> None:
        self.fast_paths = [
            # early_commit "B" (FastPath), not "A": the clock phrases are
            # closed here, but "what time is it … in Tokyo" is a question for
            # the language model that begins with one of them.
            FastPath(_TIME_RE, ClockHandler._time_from_match, early_commit="B"),
            # "what time is it in the kitchen" / "… in here": the house's time.
            FastPath(_TIME_IN_A_ROOM, ClockHandler._time_from_match),
            FastPath(_TIME_HERE_RE, ClockHandler._time_from_match),
            FastPath(_FULL_DATE_RE, ClockHandler._date_from_match, early_commit="B"),
            FastPath(_DAY_OF_WEEK_RE, ClockHandler._day_of_week_from_match, early_commit="B"),
            FastPath(_YEAR_RE, ClockHandler._year_from_match, early_commit="B"),
            FastPath(_MONTH_RE, ClockHandler._month_from_match, early_commit="B"),
            FastPath(_TOMORROW_RE, ClockHandler._tomorrow_from_match, early_commit="B"),
            FastPath(_YESTERDAY_RE, ClockHandler._yesterday_from_match, early_commit="B"),
        ]

    async def execute(
        self, intent: Intent, ctx: Context, session: AsyncSession
    ) -> Response:
        return Response(
            text="I didn't catch a time or date question.",
            session_id=ctx.session_id,
            matched_handler=self.name,
        )

    async def execute_from_tool(
        self, args: dict, ctx: Context, session: AsyncSession
    ) -> Response | None:
        kind = args.get("kind")
        if kind == "time":
            return self._time_response(ctx)
        if kind == "date":
            return self._full_date_response(ctx)
        if kind == "day_of_week":
            return self._day_of_week_response(ctx)
        if kind == "year":
            return self._year_response(ctx)
        if kind == "month":
            return self._month_response(ctx)
        if kind == "tomorrow":
            return self._tomorrow_response(ctx)
        if kind == "yesterday":
            return self._yesterday_response(ctx)
        # Not an action this tool has (or none at all): declined, so the
        # Q&A model answers the turn. Never "I don't know how to <action>
        # ..." — with an empty action that was a garbled sentence (LLM-01).
        return None

    # ─── Fast-path adapters ───────────────────────────────────────────
    async def _time_from_match(
        self, m: re.Match[str], ctx: Context, session: AsyncSession
    ) -> Response:
        return self._time_response(ctx)

    async def _date_from_match(
        self, m: re.Match[str], ctx: Context, session: AsyncSession
    ) -> Response:
        return self._full_date_response(ctx)

    async def _day_of_week_from_match(
        self, m: re.Match[str], ctx: Context, session: AsyncSession
    ) -> Response:
        return self._day_of_week_response(ctx)

    async def _year_from_match(
        self, m: re.Match[str], ctx: Context, session: AsyncSession
    ) -> Response:
        return self._year_response(ctx)

    async def _month_from_match(
        self, m: re.Match[str], ctx: Context, session: AsyncSession
    ) -> Response:
        return self._month_response(ctx)

    async def _tomorrow_from_match(
        self, m: re.Match[str], ctx: Context, session: AsyncSession
    ) -> Response:
        return self._tomorrow_response(ctx)

    async def _yesterday_from_match(
        self, m: re.Match[str], ctx: Context, session: AsyncSession
    ) -> Response:
        return self._yesterday_response(ctx)

    # ─── Core responses ───────────────────────────────────────────────
    def _time_response(self, ctx: Context) -> Response:
        return Response(
            text=f"It's {_format_time(_now())}.",
            session_id=ctx.session_id,
            matched_handler=self.name,
        )

    def _full_date_response(self, ctx: Context) -> Response:
        return Response(
            text=f"It's {_format_full_date(_now().date())}.",
            session_id=ctx.session_id,
            matched_handler=self.name,
        )

    def _day_of_week_response(self, ctx: Context) -> Response:
        return Response(
            text=f"It's {_now().strftime('%A')}.",
            session_id=ctx.session_id,
            matched_handler=self.name,
        )

    def _year_response(self, ctx: Context) -> Response:
        return Response(
            text=f"It's {_now().year}.",
            session_id=ctx.session_id,
            matched_handler=self.name,
        )

    def _month_response(self, ctx: Context) -> Response:
        return Response(
            text=f"It's {_now().strftime('%B')}.",
            session_id=ctx.session_id,
            matched_handler=self.name,
        )

    def _tomorrow_response(self, ctx: Context) -> Response:
        tomorrow = _now().date() + timedelta(days=1)
        return Response(
            text=f"Tomorrow is {_format_short_date(tomorrow)}.",
            session_id=ctx.session_id,
            matched_handler=self.name,
        )

    def _yesterday_response(self, ctx: Context) -> Response:
        yesterday = _now().date() - timedelta(days=1)
        return Response(
            text=f"Yesterday was {_format_short_date(yesterday)}.",
            session_id=ctx.session_id,
            matched_handler=self.name,
        )
