from __future__ import annotations

import re
from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from domovoi import asking
from domovoi.db.repositories import TimerRepository, utcnow
from domovoi.friend_houses.messages import say_saved
from domovoi.handlers.base import FastPath, Handler, HandlerDisplay
from domovoi.handlers.shared import ask_detail
from domovoi.handlers.shared.number_words import DURATION_PATTERN, parse_duration_seconds
from domovoi.handlers.shared.tool_gate import is_timer_statement
from domovoi.models import Context, Intent, Response

# The duration grammar lives in handlers/shared/number_words: digits,
# spelled numbers ("ten minutes", "forty-five minutes"), articles ("an
# hour"), halves ("half an hour", "an hour and a half", "one and a half
# hours") and two joined clauses ("1 hour and 30 minutes"). Whisper spells
# small numbers out more often than not, and the digit-only pattern this
# replaced sent "set a timer for one minute" through the ~4 s LLM tool
# router. The fragment is a closed vocabulary with no capturing groups, so
# the create path stays anchored on "timer for" and cannot poach a later
# band.
_CREATE_RE = re.compile(
    # The small words are optional (1.6.0): STT drops "a" and "for", and
    # "start/make a timer" are as common as "set" ("set timer 5 minutes").
    rf"^(?:(?:set|start|make) (?:a |an |the )?)?timer (?:for )?(?P<duration>{DURATION_PATTERN})"
    r"(?: (?:for|called|named) (?P<label>.+))?$"
)
# A labelled cancel is scoped to the room it was said in; the suffix makes
# it house-wide ("cancel the timer for pasta everywhere"). Group 1 is still
# the label, so older callers reading m.group(1) keep working.
_CANCEL_RE = re.compile(
    r"^(?:cancel|stop) (?:the |)timer(?: (?:for|called|named) (?P<label>.+?))?"
    r"(?P<everywhere> everywhere| in every room| in all rooms| in the whole house)?$"
)
_STATUS_RE = re.compile(r"^(?:how much time|how long) (?:left |)on (?:the |)timer$")
# "what timers do I have" / "do I have any timers" / "is there a timer
# running": the room's plain timers, read from the table (N11). Closed
# phrasings only: "do I have any X" is the library's shape (band 310) for
# anything that isn't "timers".
_RUNNING = r"(?: (?:running|set|going|on))?(?: (?:right )?now)?"
_LIST_RE = re.compile(
    r"^(?:"
    rf"(?:what|which|how many) timers (?:do (?:i|we) have|are (?:there|running|set|going|on)){_RUNNING}"
    r"|what are (?:my|our|the) timers"
    rf"|(?:do (?:i|we) have|have (?:i|we) got|are there|is there|any) (?:any |an? )?timers?{_RUNNING}"
    r"|(?:list|show me) (?:my |our |the |all (?:my |the )?)?timers"
    r")$"
)

# "Set a timer" / "can you set a timer?" (filler-stripped to "set a timer"):
# no duration, so the answer asks for one (M2, case 10.6) and the reply
# ("five minutes") finishes it as "timer for five minutes". Whole turn only.
_ASK_RE = re.compile(
    r"^(?:(?:just |now )?(?:set|start|make|create|put on|get|give|do) (?:(?:me|us) )?)?"
    r"(?:a |an |another |one more )?(?:new |quick )?timer(?: for (?:me|us))?(?:,? please)?\Z"
)
ASK_DURATION_KIND = "core.timer_how_long"
ASK_DURATION_TEXT = "Sure. How long should the timer be?"

# "Let me know when the pizza is ready", "tell me when the laundry is
# done" (1.5.0): the house can't sense the pizza, so it never says "I'll let
# you know". It offers what it can do, a timer, and the reply ("20
# minutes") sets one, as after "set a timer" (ask_detail). The same by
# voice and typed. Not taken: a time already said ("let me know when it's
# 5", "tell me in 20 minutes": the reminder's grammar, or the model as
# before), "you" ("let me know when you're ready": talk to the assistant),
# a timer, alarm or reminder (the house does know those), "let me know if
# …". "tell me when …" is a question as often as not ("tell me when the
# store opens"), so it is taken only for something getting ready or done.
_EVENT_STATE = (
    r"(?:is|are|'s|'re|gets?|has|have) (?:ready|done|finished|cooked|baked|over|boiling|dry|charged"
    r"|cooled down|cool|warmed up|full|empty|been \S+)"
)
_LET_ME_KNOW_WHEN_RE = re.compile(
    r"^(?:let (?:me|us) know|give (?:me|us) a (?:shout|heads up|heads-up)|ping me"
    rf"|tell (?:me|us)(?= when (?:\S+ ){{1,5}}{_EVENT_STATE}(?:,? please)?\Z| when it(?:'s| is) time\b))"
    r" (?:when|once|as soon as) "
    r"(?!(?:you|you're|youre|you are|ya|u)\b)"
    r"(?!.*\d)(?!.*\b(?:o'?clock|noon|midnight|[ap]\.?m\.?|today|tonight|tomorrow|morning|afternoon"
    r"|evening|minutes?|hours?|seconds?|timers?|alarms?|reminders?)(?!\w))"
    r"(?P<event>\S.*?)(?:,? please)?\Z"
)
#: The offer: "ready" only when the event says so.
CANT_SENSE_READY_TEXT = "I can't tell when it's ready, but I can set a timer. How long should it be?"
CANT_SENSE_TEXT = "I can't tell when that happens, but I can set a timer. How long should it be?"
_READY_RE = re.compile(r"\bready\b")

# "timer for 10 minutes for the pasta" stores the label "the pasta". Every
# line that puts its own word in front of the label ("the pasta timer",
# "Your pasta timer is done") speaks it without the user's article, or it
# comes out as "the the pasta timer".
_LEADING_ARTICLE_RE = re.compile(r"^(?:the|my|a|an)\s+", re.IGNORECASE)


def spoken_label(label: str) -> str:
    """A timer label ready to follow "the" or "your": "the pasta" → "pasta".
    Shared by these replies and the TimerWatcher's fired line."""
    return _LEADING_ARTICLE_RE.sub("", label.strip())


def _elsewhere_hint(label: str, rooms: list[str]) -> str:
    """A room-scoped labelled cancel found nothing here, but that label is
    running in other rooms: say where, and how to cancel it from here."""
    where = " and the ".join(
        r.replace("-", " ").replace("_", " ").strip() for r in rooms
    )
    return (
        f"The {spoken_label(label)} timer is in the {where}. "
        f'Say "cancel the timer for {label} everywhere" to cancel it from here.'
    )


def _tool_true(raw: object) -> bool:
    """A tool call's boolean, strictly: ``True`` or the string "true". The
    Ollama route hands arguments over unconverted and small models quote
    booleans, so ``bool("false")`` — True — made a room's "cancel the timer"
    delete every plain timer in the house."""
    if raw is True:
        return True
    return isinstance(raw, str) and raw.strip().lower() == "true"


def _format_duration(seconds: int) -> str:
    if seconds < 60:
        return f"{seconds} second{'s' if seconds != 1 else ''}"
    if seconds < 3600:
        minutes = seconds // 60
        return f"{minutes} minute{'s' if minutes != 1 else ''}"
    hours = seconds // 3600
    minutes = (seconds % 3600) // 60
    if minutes:
        return f"{hours} hour{'s' if hours != 1 else ''} and {minutes} minute{'s' if minutes != 1 else ''}"
    return f"{hours} hour{'s' if hours != 1 else ''}"


# "10 minutes" → "10 minute": the duration as an adjective.
_PLURAL_UNIT_RE = re.compile(r"\b(second|minute|hour)s\b")


def duration_adjective(seconds: int) -> str:
    """``_format_duration`` in front of a noun: 600 → "10 minute" (as in
    "Your 10 minute timer is done.", "10 minute reminder"), 5400 → "1 hour
    and 30 minute"."""
    return _PLURAL_UNIT_RE.sub(r"\1", _format_duration(seconds))


class TimerHandler(Handler):
    name = "timer"
    # band rationale: after reminder (140) — see the "remind" collision note there.
    priority_band = 160
    display = HandlerDisplay(label="Timers", tone="info")
    example_phrases = (
        "set a timer for 10 minutes",
        "how much time left on the timer",
        "cancel the timer",
        "what timers do I have",
    )
    requires_network = "no"
    # "Sure. How long should it be?": the reply is the duration (ask_detail).
    confirmation_kinds = (ASK_DURATION_KIND,)
    choice_kinds = (ASK_DURATION_KIND,)

    tool_schema = {
        "name": "timer",
        "description": "Create, cancel, or check a countdown timer.",
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["create", "cancel", "status"]},
                "duration_sec": {"type": "integer"},
                "label": {"type": "string"},
                "everywhere": {
                    "type": "boolean",
                    "description": "true only when the user explicitly asked to cancel it in every room or the whole house",
                },
            },
            "required": ["action"],
        },
    }

    def __init__(self) -> None:
        self.fast_paths = [
            # early_commit "B" (FastPath): a duration can go on ("10 minutes
            # … and 30 seconds") and a label can follow either ("… for the
            # pasta"); status is closed ("A").
            FastPath(_CREATE_RE, TimerHandler._create_from_match, early_commit="B"),
            FastPath(_CANCEL_RE, TimerHandler._cancel_from_match, early_commit="B"),
            FastPath(_STATUS_RE, TimerHandler._status_from_match, early_commit="A"),
            FastPath(_LIST_RE, TimerHandler._list_from_match, early_commit="A"),
            FastPath(_ASK_RE, TimerHandler._ask_duration),
            FastPath(_LET_ME_KNOW_WHEN_RE, TimerHandler._offer_timer),
        ]

    def offers_tool(self, transcript: str) -> bool:
        # Talk about a timer or reminder ("my timer didn't go off", "the
        # reminder in 10 minutes is for the oven") is no timer command. The
        # reminder handler withholds its tool on the same shapes, and with
        # only that one withheld qwen3:8b (2026-09-30) set a timer instead.
        return not is_timer_statement(transcript)

    async def execute(self, intent: Intent, ctx: Context, session: AsyncSession) -> Response:
        # execute() is normally reached via fast paths or tool-call —
        # this is just a safety net.
        return Response(
            text="I didn't catch a timer command.",
            session_id=ctx.session_id,
            matched_handler=self.name,
        )

    async def execute_from_tool(
        self, args: dict, ctx: Context, session: AsyncSession
    ) -> Response | None:
        action = args.get("action")
        if action == "create":
            duration = int(args.get("duration_sec") or 0)
            if duration <= 0:
                return Response(
                    text="I need a duration to set a timer.",
                    session_id=ctx.session_id,
                    matched_handler=self.name,
                )
            return await self._create(
                duration_sec=duration,
                label=args.get("label"),
                ctx=ctx,
                session=session,
            )
        if action == "cancel":
            label = args.get("label")
            label = label.strip() if isinstance(label, str) else None
            return await self._cancel(
                label=label or None,
                everywhere=_tool_true(args.get("everywhere")),
                ctx=ctx,
                session=session,
            )
        if action == "status":
            return await self._status(ctx=ctx, session=session)
        # Not an action this tool has (or none at all): declined, so the
        # Q&A model answers the turn. Never "I don't know how to <action>
        # ..." — with an empty action that was a garbled sentence (LLM-01).
        return None

    async def _ask_duration(
        self, m: re.Match[str], ctx: Context, session: AsyncSession
    ) -> Response:
        return await ask_detail.ask(
            self, ctx, session, kind=ASK_DURATION_KIND, question=ASK_DURATION_TEXT,
            prefixes=("timer for ",), cue=asking.HOW_LONG,
        )

    async def _offer_timer(
        self, m: re.Match[str], ctx: Context, session: AsyncSession
    ) -> Response:
        """"Let me know when the pizza is ready": a timer instead, asked
        for as "set a timer" asks (the reply is the duration)."""
        question = CANT_SENSE_READY_TEXT if _READY_RE.search(m.group("event")) else CANT_SENSE_TEXT
        return await ask_detail.ask(
            self, ctx, session, kind=ASK_DURATION_KIND, question=question, prefixes=("timer for ",),
            cue=asking.HOW_LONG,
        )

    async def handle_choice_reply(
        self, kind: str, data: dict, transcript: str, ctx: Context, session: AsyncSession,
    ) -> Response | None:
        """The reply to "How long should it be?": "five minutes" sets the timer."""
        if kind != ASK_DURATION_KIND:
            return None
        return await ask_detail.answer(self, kind, data, transcript, ctx, session)

    async def handle_confirmation(
        self, kind: str, data: dict, affirmative: bool, ctx: Context, session: AsyncSession,
    ) -> Response:
        # A choice: the router hands its replies to handle_choice_reply. A
        # bare yes/no reaching here still gets an answer.
        return await ask_detail.answer(
            self, kind, data, "yes" if affirmative else "no", ctx, session,
        ) or Response(text="Okay.", session_id=ctx.session_id, matched_handler=self.name)

    # Fast-path adapters.
    async def _create_from_match(
        self, m: re.Match[str], ctx: Context, session: AsyncSession
    ) -> Response:
        duration_sec = parse_duration_seconds(m.group("duration"))
        if not duration_sec:
            # "timer for 0 minutes" fits the grammar but means nothing —
            # mirror the tool-call path's refusal rather than set a timer
            # that fires immediately.
            return Response(
                text="I need a duration to set a timer.",
                session_id=ctx.session_id,
                matched_handler=self.name,
            )
        label = (m.group("label") or None)
        if label:
            label = label.strip()
        return await self._create(
            duration_sec=duration_sec, label=label, ctx=ctx, session=session
        )

    async def _cancel_from_match(
        self, m: re.Match[str], ctx: Context, session: AsyncSession
    ) -> Response:
        label = (m.group("label") or None)
        if label:
            label = label.strip() or None
        return await self._cancel(
            label=label,
            everywhere=m.group("everywhere") is not None,
            ctx=ctx,
            session=session,
        )

    async def _status_from_match(
        self, m: re.Match[str], ctx: Context, session: AsyncSession
    ) -> Response:
        return await self._status(ctx=ctx, session=session)

    async def _list_from_match(
        self, m: re.Match[str], ctx: Context, session: AsyncSession
    ) -> Response:
        return await self._list(ctx=ctx, session=session)

    # Core actions.
    async def _create(
        self, *, duration_sec: int, label: str | None, ctx: Context, session: AsyncSession
    ) -> Response:
        repo = TimerRepository(session)
        # One instant for both ends: the TimerWatcher recovers the duration
        # as expires_at - created_at to say "Your 10 minute timer is done."
        now = utcnow()
        await repo.create(
            expires_at=now + timedelta(seconds=duration_sec),
            created_at=now,
            label=label,
            message=None,
            room_id=ctx.satellite_room_id,
        )
        spoken = _format_duration(duration_sec)
        text = (
            f"Timer set for {spoken}, labeled {label}." if label else f"Timer set for {spoken}."
        )
        return Response(text=text, session_id=ctx.session_id, matched_handler=self.name)

    async def _cancel(
        self,
        *,
        label: str | None,
        ctx: Context,
        session: AsyncSession,
        everywhere: bool = False,
    ) -> Response:
        # "Stop the timer" right after one went off in this room means "I
        # heard it": acknowledge that fire (which also stops it being
        # announced in rooms still waiting their turn) and cancel nothing —
        # also when another room, or this one, acknowledged it a moment
        # ago. Otherwise a kitchen "stop the timer" after the garage's timer
        # was announced there deleted the kitchen's own running timer. Only
        # a timer or an alarm that went off counts (an alarm since 1.4.0, so
        # "stop the timer" over a ringing alarm and the room display's stop
        # button agree): after any other reminder, "cancel the timer" still
        # cancels this room's timer.
        if label is None and not everywhere and ctx.satellite_room_id is not None:
            from domovoi.timer_delivery import ACK_WITHIN_SEC, ack_recent_fire

            if await ack_recent_fire(
                session, ctx.satellite_room_id, within_sec=ACK_WITHIN_SEC, timer_or_alarm=True,
            ) is not None:
                return Response(
                    text="Okay.", session_id=ctx.session_id, matched_handler=self.name,
                )
        repo = TimerRepository(session)
        deleted = await repo.cancel_by_label(
            label=label, room_id=ctx.satellite_room_id, house_wide=everywhere,
        )
        if deleted == 0:
            if label and not everywhere and ctx.satellite_room_id is not None:
                rooms = await repo.label_rooms(label)
                if rooms:
                    return Response(
                        text=_elsewhere_hint(label, rooms),
                        session_id=ctx.session_id,
                        matched_handler=self.name,
                    )
            return Response(
                text="I couldn't find a timer to cancel.",
                session_id=ctx.session_id,
                matched_handler=self.name,
            )
        if label:
            text = f"Cancelled the {spoken_label(label)} timer."
        elif deleted == 1:
            text = "Cancelled the timer."
        else:
            text = f"Cancelled {deleted} timers."
        return Response(text=text, session_id=ctx.session_id, matched_handler=self.name)

    async def _status(self, *, ctx: Context, session: AsyncSession) -> Response:
        repo = TimerRepository(session)
        # The room's timer first; its reminder only when no timer runs.
        nxt = await repo.next_for_status(room_id=ctx.satellite_room_id)
        if nxt is None:
            return Response(
                text="No timers running.",
                session_id=ctx.session_id,
                matched_handler=self.name,
            )
        _id, expires_at, label, message = nxt
        is_reminder = message is not None
        remaining = int((expires_at - utcnow()).total_seconds())
        if remaining <= 0:
            return Response(
                text=f"That {'reminder' if is_reminder else 'timer'} is about to go off.",
                session_id=ctx.session_id,
                matched_handler=self.name,
            )
        spoken = _format_duration(remaining)
        if is_reminder and message.strip():
            # "4 minutes left on your reminder: call mom."
            text = await say_saved(f"{spoken} left on your reminder: {message}.") or f"{spoken} left on your reminder."
        elif is_reminder:
            # A reminder set with no task is labelled "10 minute reminder":
            # "8 minutes left on your 10 minute reminder.", not "... on the
            # 10 minute reminder timer."
            text = f"{spoken} left on your {label or 'reminder'}."
        elif label:
            text = f"{spoken} left on the {spoken_label(label)} timer."
        else:
            text = f"{spoken} left on the timer."
        return Response(text=text, session_id=ctx.session_id, matched_handler=self.name)

    async def _list(self, *, ctx: Context, session: AsyncSession) -> Response:
        """Every plain timer in the room, from the table: the count, then
        each with its time left, soonest first (N11). Scoped as "how long
        left on the timer" is: the room said in, or the roomless ones."""
        rows = await TimerRepository(session).list_active(ctx.satellite_room_id)
        if not rows:
            return Response(
                text="You don't have any timers.",
                session_id=ctx.session_id,
                matched_handler=self.name,
            )
        now = utcnow()
        said: list[str] = []
        for expires_at, created_at, label in rows[:_LIST_MAX]:
            if label:
                name = f"the {spoken_label(label)} timer"
            else:
                total = int((expires_at - created_at).total_seconds())
                name = f"a {duration_adjective(total)} timer" if total > 0 else "a timer"
            remaining = int((expires_at - now).total_seconds())
            left = (
                "about to go off" if remaining <= 0
                else f"with {_format_duration(remaining)} left"
            )
            said.append(f"{name} {left}")
        if len(rows) == 1:
            text = f"You have one timer: {said[0]}."
        else:
            more = len(rows) - len(said)
            items = ", ".join(said[:-1]) + (", " if len(said) > 2 else " ") + "and " + said[-1]
            tail = f" There {'is' if more == 1 else 'are'} {more} more." if more > 0 else ""
            text = f"You have {len(rows)} timers: {items}.{tail}"
        return Response(text=text, session_id=ctx.session_id, matched_handler=self.name)


#: "What timers do I have" reads this many aloud, then says how many more.
_LIST_MAX = 4
