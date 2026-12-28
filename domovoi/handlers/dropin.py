"""DropInHandler — initiate / end a two-way live "drop-in" call (Feature 4).

A drop-in is a live, bidirectional 16 kHz PCM audio channel between two
satellite rooms, relayed by the core with no STT/TTS in the audio
path (see ``StreamSession._begin_dropin`` / ``_on_audio`` relay branch).

This handler owns only the SPOKEN surface — turning "drop in on the kitchen"
into a feasibility-checked request, "hang up" into an end, and the target's
"yeah"/"no" (confirm mode) into accept/decline. It sets ``Response.dropin_action``
and the streaming layer — which owns the live ``StreamSession`` pairing — acts
on it after the turn, exactly like ``IntercomHandler`` sets ``announce_to_rooms``.

Feasibility gating lives here because the handler has ``ctx.app`` (stamped by
``_process_utterance``), so it can read ``app.state.active_sessions`` /
``satellite_full_duplex`` / ``active_dropins`` and speak the right answer
up-front ("the kitchen isn't connected", "...is already in a call", "...can't
do drop-in"). The shared, import-cycle-free check is ``dropin_feasibility``.

Fully local (``requires_network="no"``) — the relay never touches the network,
so no ``fallback_offline`` (the registry test in ``tests/test_registry.py``
exempts ``"no"`` handlers).
"""

from __future__ import annotations

import logging
import math
import re
import time

from sqlalchemy.ext.asyncio import AsyncSession

from domovoi import mic_state, off_answers
from domovoi.clients import mpd as _mpd
from domovoi.config import settings
from domovoi.dropin_common import (
    OK,
    dropin_feasibility,
    pretty_room,
    room_may_reach_other_rooms,
    satellite_cancels_echo,
)
from domovoi.handlers.base import FastPath, Handler, HandlerDisplay
from domovoi.handlers.intercom import _resolve_target_rooms
from domovoi.models import Context, Intent, Response, is_phone_room

log = logging.getLogger(__name__)


def _ask_window() -> float:
    """How long after it was made a drop-in ask can still open a call."""
    from domovoi import dropin_common

    return (float(getattr(settings, "dropin_ring_timeout_sec", 30.0) or 30.0)
            + dropin_common.DROPIN_ASK_PROMPT_ALLOWANCE_SEC)


def _asker_cancels_echo(state, ctx: Context) -> bool:
    """Whether the satellite this turn came from cancels echo (the room's
    speaker when the turn doesn't say which)."""
    if ctx.satellite_id:
        return bool(state.satellite_full_duplex.get(ctx.satellite_id, False))
    room_id = ctx.room_id or ""
    return satellite_cancels_echo(state, state.active_sessions.get(room_id), room_id)


# ─── Fast-path regexes ────────────────────────────────────────────────────
#
# Tightly anchored on drop-in vocabulary. DropInHandler is registered BEFORE
# IntercomHandler (and well before MusicHandler/RadioHandler), so the end
# regex must NEVER match a bare "stop" / "end" — those belong to music/radio
# stop. Only call-specific phrasings ("hang up", "end the call", "stop the
# drop-in") match, and the start regex requires the explicit "drop in on" /
# "connect me to" lead-in so it can't poach "play X" / "call mom".
# "Drop into the dining room" is how Whisper often writes "drop in to": it
# used to miss this path and wait on the tool model (a cold one said an
# interim line first), for an answer this handler gives deterministically.
_START_RE = re.compile(
    r"^(?:drop[- ]?in (?:on|to)|drop[- ]?into|connect me (?:to|with)) (?P<room>.+)$"
)
# A polite tail is not part of the room's name ("... the kitchen, please").
_ROOM_TAIL_RE = re.compile(r"[\s,]+(?:please|now|for me)$")


class _DirectStart:
    """Other everyday ways to ask for a drop-in ("listen in on the
    nursery", "talk to the living room"), taken only when what follows is
    one room of this house, so "talk to me" and "connect to the Wi-Fi" are
    left alone. No model starts a drop-in (domovoi/model_tools.py), so
    these words are the way in. Quacks like the ``re.Pattern`` a FastPath
    holds."""

    _re = re.compile(
        r"^(?:(?:i (?:want|need|would like)(?: to)?|i'd like to|i wanna|let me) )?"
        r"(?:(?:do|start|open|make) (?:a |an |the )?(?:drop[- ]?in|intercom|call)(?: (?:on|to|with|in))?"
        r"|drop[- ]?in(?: in| on)?"
        r"|drop[- ]?in (?:on|to)"
        r"|connect (?:me |us )?(?:to|with)"
        r"|(?:patch|put) me (?:through|in) to"
        r"|listen[- ]?in (?:on|to|in)"
        r"|(?:talk|speak) (?:to|with)"
        r"|intercom"
        r"|open (?:the |a )?(?:mic|microphone) in) "
        r"(?P<room>.+)$"
    )
    pattern = _re.pattern
    flags = _re.flags
    groupindex = _re.groupindex

    def _ok(self, m: re.Match[str] | None) -> re.Match[str] | None:
        if m is None:
            return None
        phrase = m.group("room").strip()
        phrase = _ROOM_TAIL_RE.sub("", phrase).strip() or phrase
        rooms = _resolve_target_rooms(phrase)
        return m if rooms is not None and len(rooms) == 1 else None

    def match(self, string: str, *args) -> re.Match[str] | None:
        return self._ok(self._re.match(string, *args))

    def fullmatch(self, string: str, *args) -> re.Match[str] | None:
        return self._ok(self._re.fullmatch(string, *args))

    def search(self, string: str, *args) -> re.Match[str] | None:
        return self._ok(self._re.search(string, *args))


_DIRECT_RE = _DirectStart()
_END_RE = re.compile(
    r"^(?:(?:okay|ok|please),? )?"
    r"(?:hang up(?: the (?:call|phone))?"
    r"|end(?: the)? (?:call|drop[- ]?in)"
    r"|stop(?: the)? (?:call|drop[- ]?in)"
    r"|cancel(?: the)? call"
    r"|disconnect(?: the)? (?:call|drop[- ]?in))"
    # "Cancel the call, please." (testing note): a polite tail is no new words.
    r"(?:,? (?:please|now|thanks|thank you))?$"
)

# ─── "Call <room>" and "call <person>" (1.6.0, design note CALLS.md 2.4) ──
#
# Anchored: "remember to call Mom" (the memory path) and "what's the song
# called" never reach it. Who X is decides what happens, never a model: a
# room ("call the kitchen" is "drop in on the kitchen"), then a person of
# the household (ring their phones), then a friend house (not yet), then
# anyone else ("I can't call phone numbers"). The pattern takes the turn
# only for a room, person or friend house the house knows by that whole
# name, or a phone number. Everything else ("call the police", "ring the
# alarm", "call the dog", "call mom names", "call me Bob", "call mom in 10
# minutes") is left to the rest of the router.
def is_hang_up(said: str) -> bool:
    """Whether ``said`` is a command to end a call, and nothing else."""
    from domovoi.router import strip_leading_filler  # the router imports this module

    text = " ".join(re.sub(r"[.!?]+", " ", (said or "").lower()).split())
    # As the router hears it: "hey, hang up", "could you end the call?".
    return any(_END_RE.match(t) is not None for t in (text, strip_leading_filler(text)))


_CALL_HEAD_RE = re.compile(r"^(?:call|ring)(?: up)? (?P<target>\S.*)$")
_CALL_TAIL_RE = re.compile(r"[\s,]+(?:please|now|for me)$")
_PHONE_OF_RE = re.compile(r"(?:'s|’s|s)? (?:phone|cell|mobile)$")
_PHONE_NUMBER_RE = re.compile(r"^\+?[\d][\d\s().-]{2,}$")
#: One word after "call" that is a name nobody here has ("call Victor") is
#: answered plainly; these one-word objects are not names and go on through
#: the router ("call me", "call home", "call it").
_NOT_A_NAME = frozenset({
    "me", "it", "us", "them", "him", "her", "back", "off", "everyone", "everybody", "someone", "somebody",
    "anyone", "anybody", "nobody", "now", "later", "home", "out", "up", "this", "that", "there", "here",
    "ahead", "time", "today", "tonight", "tomorrow", "again", "help", "yourself", "myself", "you", "in",
    "over", "around", "something", "anything", "everything", "nothing", "all",
})


def _one_unknown_name(phrase: str) -> str | None:
    """``phrase`` as a name nobody here has, when it is one plain word
    that can be a name ("victor"), else None."""
    words = phrase.lower().split()
    if len(words) != 1 or words[0] in _NOT_A_NAME:
        return None
    return words[0] if re.fullmatch(r"[a-z][a-z'’-]{1,30}", words[0]) else None


def _call_phrase(raw: str) -> tuple[str, bool]:
    """The name in "call <name>", without a polite tail, a leading "my"
    or "the", or a trailing "'s phone"; and whether a phone was named
    ("ring Dad's phone": the person, whatever else shares the name)."""
    phrase = _CALL_TAIL_RE.sub("", raw.strip()).strip()
    phone = bool(_PHONE_OF_RE.search(phrase))
    if phone:
        phrase = _PHONE_OF_RE.sub("", phrase).strip()
    if phrase.startswith("my "):
        phrase = phrase[3:].strip()
    return phrase, phone


def _takes_call(raw: str) -> bool:
    """Whether "call <raw>" is a call this handler answers (DB-free)."""
    phrase, _ = _call_phrase(raw)
    if not phrase:
        return False
    if _PHONE_NUMBER_RE.match(phrase):
        return True
    from domovoi.handlers.shared import house_names

    house_names.refresh_soon()
    return bool(_call_kinds(phrase)) or _one_unknown_name(phrase) is not None


def _capwords(phrase: str) -> str:
    return " ".join(w[:1].upper() + w[1:] for w in phrase.split())


def _call_kinds(phrase: str) -> dict[str, object]:
    """Every kind of thing the house knows by this whole name: ``room``
    (its room_id), ``person`` ((id, name)), ``friend``."""
    from domovoi.handlers.shared import house_names

    form = house_names.fold(phrase)
    if not form:
        return {}
    found: dict[str, object] = {}
    rooms = house_names._room_forms()
    if form in rooms:
        found["room"] = rooms[form]
    # People compare as speech says names ("Amber Bee" is Amber B, "Joe
    # Junior" is Joe Jr): person_names.person_key. An exact full name wins.
    pform = house_names.person_form(phrase)
    multi = house_names._NAMES.get("people_multi") or {}
    people = house_names._NAMES["people"]
    if pform in multi:
        found["people"] = multi[pform]          # more than one person: never a guess
    elif pform in people:
        found["person"] = people[pform]
    elif "room" not in found:
        # Speech glued the last part on ("Amberby", "JoJR"): only a
        # household person's first name with their own extra part.
        stuck = house_names.glued(phrase)
        if len(stuck) == 1:
            found["person"] = stuck[0]
        elif len(stuck) > 1:
            found["people"] = stuck
    try:
        if form in house_names._friend_forms():
            found["friend"] = phrase
    except Exception:  # noqa: BLE001 — no friend houses
        pass
    return found


class _CallPattern:
    """``^(?:call|ring) <name>``, taken only when :func:`_takes_call`
    says so. Quacks like the ``re.Pattern`` a FastPath holds (as the
    intercom's ``_KnownTarget`` does)."""

    pattern = _CALL_HEAD_RE.pattern
    flags = _CALL_HEAD_RE.flags
    groupindex = _CALL_HEAD_RE.groupindex

    def _ok(self, m: re.Match[str] | None) -> re.Match[str] | None:
        return m if m is not None and _takes_call(m.group("target")) else None

    def match(self, string: str, *args) -> re.Match[str] | None:
        return self._ok(_CALL_HEAD_RE.match(string, *args))

    def fullmatch(self, string: str, *args) -> re.Match[str] | None:
        return self._ok(_CALL_HEAD_RE.fullmatch(string, *args))

    def search(self, string: str, *args) -> re.Match[str] | None:
        return self._ok(_CALL_HEAD_RE.search(string, *args))

    def __repr__(self) -> str:
        return f"_CallPattern({self.pattern!r})"


_CALL_RE = _CallPattern()

#: The parked "Amber B or Amber C?" (a choice: the reply is a name).
CALL_WHICH = "core.call_which"
#: How long that question waits for its answer.
CALL_WHICH_TTL_SEC = 60.0
_ORDINALS = {"first": 0, "the first": 0, "first one": 0, "the first one": 0,
             "second": 1, "the second": 1, "second one": 1, "the second one": 1,
             "third": 2, "the third": 2, "third one": 2, "the third one": 2}
_WHICH_LEAD_RE = re.compile(r"^(?:(?:call|ring|it's|its|it is|i mean|i meant|the one called|um|uh|oh)\s+)+")
_WHICH_TAIL_RE = re.compile(r"(?:,?\s+(?:please|thanks|thank you))+$")


def _or_list(names: list[str]) -> str:
    """"Amber B or Amber C", "Amber B, Amber C or Amber D"."""
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " or " + names[-1]


def _pick_person(said: str, options: list[tuple[int, str]]) -> list[tuple[int, str]]:
    """The option a reply to "Amber B or Amber C?" names: the full name as
    speech says it ("Amber Bee", "amber b."), the part after the shared
    first name ("B", "bee"), or its place among the distinct names ("the
    second one"). Every person with that full name (more than one only for
    a pair from before the one-name rule); empty when it names none of them
    (the reply is then an ordinary turn)."""
    from domovoi.handlers.shared.house_names import person_form

    t = " ".join(re.sub(r"[.!?]+", " ", (said or "").lower()).split())
    t = _WHICH_TAIL_RE.sub("", _WHICH_LEAD_RE.sub("", t)).strip(" ,")
    if not t or not options:
        return []
    first = person_form(options[0][1]).split()[0]
    for spoken in (t, f"{first} {t}"):
        key = person_form(spoken)
        hits = [o for o in options if person_form(o[1]) == key]
        if hits:
            return hits
    distinct: list[str] = []
    for _, name in options:
        if person_form(name) not in distinct:
            distinct.append(person_form(name))
    idx = _ORDINALS.get(t)
    if idx is not None and idx < len(distinct):
        return [o for o in options if person_form(o[1]) == distinct[idx]]
    return []


#: Said when a call is asked for somewhere that has no microphone to bridge.
CALLS_FROM_A_ROOM = "Calls start from a room or from the app's Rooms screen."


def _invite_expired(data: dict) -> bool:
    """Whether a drop-in ask is too old to accept: past its ``expires_at``
    (the caller's ring window, ``dropin_ring_timeout_sec``). An ask parked
    without one (before this rule) counts as expired: opening two rooms'
    microphones is never the safe guess."""
    try:
        deadline = float(data["expires_at"])
    except (KeyError, TypeError, ValueError):
        return True
    return not math.isfinite(deadline) or time.time() > deadline


#: A call asked for by a command this device was muted during.
_MUTED_TEXT = "This microphone is muted, so I haven't started a call. Unmute it and ask again."

class DropInHandler(Handler):
    name = "dropin"
    # band rationale: immediately before intercom (210) so "drop in on X" / "connect me
    #   to X" / "hang up" win before intercom's announce regexes. Regexes
    #   are tightly anchored (the start path needs the explicit "drop in
    #   on"/"connect me to" lead-in; the end path never matches a bare
    #   "stop") so it can't poach "play X" / "stop the music" even though
    #   it sits above the media bands.
    priority_band = 200
    display = HandlerDisplay(label="Drop-In", tone="comms")
    example_phrases = (
        "drop in on the kitchen",
        "hang up",
    )
    confirmation_kinds = ("core.dropin_invite", CALL_WHICH)
    # "Amber B or Amber C?": the reply is a name, not a yes or no.
    choice_kinds = (CALL_WHICH,)
    requires_network = "no"

    tool_schema = {
        "name": "dropin",
        "description": (
            "Start or end a live two-way intercom 'drop-in' (open mic) "
            "between this room and another room's satellite. Use action "
            "'start' with a target room to open a call (e.g. 'drop in on "
            "the kitchen'); action 'end' to hang up the active call."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "room": {
                    "type": "string",
                    "description": (
                        "Target room_id to drop in on (e.g. 'kitchen'). "
                        "Required for action 'start'."
                    ),
                },
                "action": {
                    "type": "string",
                    "enum": ["start", "end"],
                    "description": (
                        "'start' opens a drop-in to `room`; 'end' hangs up "
                        "the active call in this room."
                    ),
                },
            },
            "required": ["action"],
        },
    }

    def __init__(self) -> None:
        self.fast_paths = [
            FastPath(_START_RE, DropInHandler._start_from_match),
            FastPath(_CALL_RE, DropInHandler._call_from_match),
            FastPath(_DIRECT_RE, DropInHandler._start_from_match),
            FastPath(_END_RE, DropInHandler._end_from_match, early_commit="A"),
        ]

    # ─── Fast-path adapters ───────────────────────────────────────────
    async def _start_from_match(
        self, m: re.Match[str], ctx: Context, session: AsyncSession
    ) -> Response:
        return await self._start_checked((m.group("room") or "").strip() or None, ctx)

    async def _end_from_match(
        self, m: re.Match[str], ctx: Context, session: AsyncSession
    ) -> Response:
        return self._end(ctx)

    async def _call_from_match(
        self, m: re.Match[str], ctx: Context, session: AsyncSession
    ) -> Response:
        return await self._call(m.group("target") or "", ctx, session)

    # ─── Entry points ─────────────────────────────────────────────────
    async def execute(
        self, intent: Intent, ctx: Context, session: AsyncSession
    ) -> Response:
        return Response(
            text="Who do you want to drop in on?",
            session_id=ctx.session_id,
            matched_handler=self.name,
        )

    async def execute_from_tool(
        self, args: dict, ctx: Context, session: AsyncSession
    ) -> Response:
        action = (args.get("action") or "start").strip().lower()
        if action == "end":
            return self._end(ctx)
        room = (args.get("room") or "").strip() or None
        return await self._start_checked(room, ctx)

    async def handle_confirmation(
        self,
        kind: str,
        data: dict,
        affirmative: bool,
        ctx: Context,
        session: AsyncSession,
    ) -> Response:
        """The TARGET's yes/no to a confirm-mode drop-in invite.

        Parked by ``StreamSession._prompt_target_for_dropin`` as
        ``pending_confirmation = {handler:'dropin', kind:'core.dropin_invite',
        initiator_room:..., peer_label:...}``; the router routes the target's
        "yeah"/"no" here. Yes → ``dropin_action='accept'`` so streaming pairs
        the two rooms; no → a plain decline (no action).
        """
        if kind == "core.dropin_invite":
            from domovoi import dropin_common

            ask_id = data.get("ask_id")
            # The ring clock starts after the prompt is spoken, so the ask
            # gets the same allowance the invite's ``expires_at`` does.
            timeout = (float(getattr(settings, "dropin_ring_timeout_sec", 30.0) or 30.0)
                       + dropin_common.DROPIN_ASK_PROMPT_ALLOWANCE_SEC)
            if ctx.app is None or not dropin_common.ask_open(ctx.app, ctx.room_id or "", ask_id, timeout):
                # The caller gave up, the question timed out, or it was
                # answered already: nothing opens (testing F-2, F-4).
                if ctx.app is not None:
                    dropin_common.settle_ask(ctx.app, ctx.room_id or "", ask_id, dropin_common.ASK_EXPIRED)
                return self._say("That call has ended.", ctx)
            if not affirmative:
                dropin_common.settle_ask(ctx.app, ctx.room_id or "", ask_id, dropin_common.ASK_DECLINED)
                return Response(
                    text="Okay, never mind.",
                    session_id=ctx.session_id,
                    matched_handler=self.name,
                )
            if ctx.mic_muted:
                dropin_common.settle_ask(ctx.app, ctx.room_id or "", ask_id, dropin_common.ASK_DECLINED)
                return self._say(_MUTED_TEXT, ctx)
            if ctx.satellite_id and not _asker_cancels_echo(ctx.app.state, ctx):
                # Another satellite of the asked room said yes, and it is its
                # microphone the call would open.
                dropin_common.settle_ask(ctx.app, ctx.room_id or "", ask_id, dropin_common.ASK_DECLINED)
                return self._say("This speaker can't take calls. It needs a microphone that cancels echo.", ctx)
            initiator_room = data.get("initiator_room")
            who = data.get("caller_label")
            if data.get("phone") or is_phone_room(initiator_room or ""):
                # Never the phone's id (testing F-3): its person, or "a phone".
                label = who.strip()[:80] if isinstance(who, str) and who.strip() else "a phone"
                said = label
                # "call a phone back" says nothing useful: an unnamed phone
                # is called back as "them".
                back = label if label != "a phone" else "them"
            else:
                label = pretty_room(initiator_room or "")
                said = f"the {label}"
                back = said
            if _invite_expired(data):
                # Testing F-2: a "yes" long after the ask opened both rooms'
                # microphones. The ask lasts as long as the caller's ring
                # (plus the prompt's allowance); after that a yes connects
                # nothing.
                dropin_common.settle_ask(ctx.app, ctx.room_id or "", ask_id, dropin_common.ASK_EXPIRED)
                return Response(
                    text=(f"That call from {said} has ended. "
                          f"If you want to talk, call {back} back."),
                    session_id=ctx.session_id,
                    matched_handler=self.name,
                )
            dropin_common.settle_ask(ctx.app, ctx.room_id or "", ask_id, dropin_common.ASK_ACCEPTED)
            ask = dropin_common.ask_for(ctx.app, ctx.room_id or "")
            # A child's ask: the child may have left while this room was
            # asked, so they are asked once more before anything opens.
            checking = ask is not None and bool(initiator_room) and ask.get("voice_from") == initiator_room
            return Response(
                text=(f"Okay. I'll check {said} still wants to talk." if checking
                      else f"Okay, connecting you with {said}."),
                session_id=ctx.session_id,
                matched_handler=self.name,
                dropin_action="accept",
                dropin_hang_ups=dropin_common.hang_up_counts(ctx.app, ctx.room_id, initiator_room),
                dropin_room=initiator_room,
                dropin_ask_id=ask_id,
                dropin_peer_label=label,
            )
        return Response(
            text="Okay.",
            session_id=ctx.session_id,
            matched_handler=self.name,
        )

    # ─── "Call X" (1.6.0) ─────────────────────────────────────────────
    async def _call(self, raw: str, ctx: Context, session: AsyncSession | None) -> Response:
        """Who X is decides it: a room (a drop-in), a person (ring their
        phones), a friend house (not yet), anyone else (no)."""
        phrase, phone = _call_phrase(raw)
        if _PHONE_NUMBER_RE.match(phrase):
            return self._say("I can only call rooms and people in this house. I can't call phone numbers.", ctx)
        from domovoi.handlers.shared import house_names

        if session is not None:
            try:
                await house_names.refresh(session)
            except Exception as e:  # noqa: BLE001 — the names it has
                log.debug("calls: names unreadable (%s)", type(e).__name__)
        kinds = _call_kinds(phrase)
        if not self._room_can_call(ctx):
            return self._say(CALLS_FROM_A_ROOM, ctx)
        if "people" in kinds and not ("room" in kinds and not phone):
            return await self._ask_which(phrase, list(kinds["people"]), ctx, session)  # type: ignore[arg-type]
        if "room" in kinds and ("person" in kinds or "people" in kinds) and not phone:
            if "people" in kinds:
                return self._say(
                    f"There's a room called {_capwords(phrase)}, and more than one person. Say their full name "
                    f"for a person, or \"drop in on the {pretty_room(str(kinds['room']))}\" for the room.", ctx)
            pid, name = kinds["person"]  # type: ignore[misc]
            return self._say(
                f"There's a room and a person called {name}. Say \"ring {name}'s phone\" for the person, "
                f"or \"drop in on the {pretty_room(str(kinds['room']))}\" for the room.", ctx)
        if "person" in kinds:
            pid, name = kinds["person"]  # type: ignore[misc]
            return await self._call_person(int(pid), str(name), ctx)
        if "room" in kinds:
            return await self._start_checked(str(kinds["room"]), ctx, said_call=True)
        if "friend" in kinds:
            return self._say("I can't call other houses yet. You can send them a message instead.", ctx)
        if _one_unknown_name(phrase) is not None:
            return self._say(f"I don't know anyone called {_capwords(phrase)} here.", ctx)
        return self._say("I can only call rooms and people in this house. I can't call phone numbers.", ctx)

    async def _ask_which(self, phrase: str, people: list[tuple[int, str]], ctx: Context,
                         session: AsyncSession | None) -> Response:
        """Several people this name could mean. Two with one identical full
        name (from before 1.6.0's one-name rule) can't be told apart by
        voice at all; a first name several full names share ("Amber" for
        Amber B and Amber C) is asked: "Amber B or Amber C?", and the next
        turn's answer picks (:meth:`handle_choice_reply`)."""
        from domovoi import asking
        from domovoi.handlers.shared.house_names import person_form

        names: list[str] = []
        for _, n in people:
            if person_form(n) not in {person_form(x) for x in names}:
                names.append(n)
        if len(names) == 1:
            return self._say(self._same_full_name(names[0], len(people)), ctx)
        question = f"{_or_list(names)}?"
        if session is not None and ctx.session_id is not None:
            import time

            from domovoi.confirmations import request_confirmation

            try:
                await request_confirmation(
                    session, ctx.session_id, kind=CALL_WHICH, handler=self.name, prompt=question[:200],
                    data={"options": [[int(pid), n] for pid, n in people],
                          "expires_at": time.time() + CALL_WHICH_TTL_SEC},
                )
                return Response(text=asking.ask(ctx, question, f"Say which one, like {names[0]}."), session_id=ctx.session_id,
                                matched_handler=self.name, expect_followup=True)
            except Exception as e:  # noqa: BLE001 — the plain line below
                log.warning("calls: the 'which one' question couldn't be parked (%s)", type(e).__name__)
        listed = " and ".join([", ".join(names[:-1]), names[-1]]) if len(names) > 1 else names[0]
        return self._say(f"There's {listed}. Say which one.", ctx)

    @staticmethod
    def _same_full_name(name: str, n: int) -> str:
        """Two people with one identical full name (from before the rule)."""
        count = {2: "two", 3: "three", 4: "four"}.get(n, str(n))
        return (f"There are {count} people called {name}, so I can't tell which one you mean. "
                "An admin can rename one of them in Settings, under People.")

    async def handle_choice_reply(self, kind, data, transcript, ctx, session) -> Response | None:
        """The answer to "Amber B or Amber C?": the one it names is rung,
        exactly as "call Amber B" would. None when it names neither (the
        turn is then routed as usual)."""
        import time

        if kind != CALL_WHICH:
            return None
        if float(data.get("expires_at") or 0) < time.time():
            return None
        options = []
        for item in data.get("options") or []:
            try:
                options.append((int(item[0]), str(item[1])))
            except (TypeError, ValueError, IndexError):
                continue
        picked = _pick_person(transcript, options)
        if not picked:
            return None
        if len(picked) > 1:
            return self._say(self._same_full_name(picked[0][1], len(picked)), ctx)
        if not self._room_can_call(ctx):
            return self._say(CALLS_FROM_A_ROOM, ctx)
        return await self._call_person(picked[0][0], picked[0][1], ctx)

    @staticmethod
    def _room_can_call(ctx: Context) -> bool:
        """A call needs a room's microphone: a satellite that is
        connected, not a phone's chat, a typed turn or the dashboard."""
        if ctx.app is None or getattr(ctx, "device_kind", None) == "phone":
            return False
        if getattr(ctx, "trigger", None) == "typed" or getattr(ctx, "fast_paths_only", False):
            return False
        sessions = getattr(getattr(ctx.app, "state", None), "active_sessions", None) or {}
        return (ctx.room_id or "") in sessions

    async def _call_person(self, person_id: int, name: str, ctx: Context) -> Response:
        """Ring ``person_id``'s phones from this room, after every check
        that can be said plainly (CALLS.md 2.2, 2.3, 5.1, 6.3, 8.4)."""
        from domovoi import calls, calls_store, kids_room

        name = (name or "").strip() or "They"
        if ctx.mic_muted:
            return self._say(_MUTED_TEXT, ctx)
        if not getattr(settings, "dropin_enabled", True):
            return self._say(off_answers.with_turn_on(
                "Calls are turned off right now.", off_answers.DROP_IN, admin=ctx.proven_admin), ctx)
        room_id = ctx.room_id or ""
        if not room_may_reach_other_rooms(ctx.app, room_id):
            log.warning("calls: refused for room=%s, connected without a pairing token", room_id)
            return self._say("This speaker isn't paired with the house, so it can't call people.", ctx)
        state = ctx.app.state
        if not _asker_cancels_echo(state, ctx):
            return self._say("This room can't take calls. It needs a microphone that cancels echo.", ctx)
        reg = calls.registry(ctx.app)
        if room_id in state.active_dropins or reg.room_ringing(room_id) is not None:
            return self._say("You're already in a call.", ctx)
        if not reg.room_may_call(room_id) or not reg.person_may_be_rung(person_id, room_id):
            return self._say(calls.TOO_MANY, ctx)

        from domovoi.db.session import session_scope

        caller = getattr(ctx, "person_id", None)
        try:
            async with session_scope() as s:
                prefs = await calls_store.get_prefs(s, person_id)
                kids = await kids_room.get_kids_room(s, room_id)
                # The ring shows the room's own name ("Kitchen"), not its id.
                room_label = await calls_store.room_label(s, room_id)
                devices = await calls_store.ringable_phones(
                    s, person_id, kids_room_id=kids.room_id if kids is not None else None)
                refusal = calls_store.ring_refusal(prefs)
                outcome = ("not_rung" if refusal is not None
                           else "no_confirmed_phone" if kids is not None and not devices
                           else "unreachable" if not reg.reachable(devices) else None)
                if outcome is not None:
                    await calls_store.log_person_call(
                        s, room_id=room_id, person_id=person_id, caller_person_id=caller,
                        status=calls_store._STATUS_FOR.get(outcome, "missed"), end_reason=outcome)
        except Exception as e:  # noqa: BLE001 — can't check: no call
            log.warning("calls: the checks couldn't run (%s)", type(e).__name__)
            return self._say(f"I can't ring {name} right now.", ctx)
        if outcome is not None:
            # A refused or unreachable attempt is still a call the room
            # started: it counts toward the room's limit.
            reg.note_room_call(room_id)
        if refusal == "ringing_off":
            return self._say(f"An admin has turned ringing off for {name}.", ctx)
        if refusal is not None:
            return self._say(f"{name} has asked not to be rung right now.", ctx)
        if outcome == "no_confirmed_phone":
            return self._say(
                f"I can't ring {name} from this room. An admin can confirm {name}'s phones in this room's "
                "kids' room settings.", ctx)
        if outcome == "unreachable":
            return self._say(f"{name}'s phone isn't connected to the house right now, so I can't ring it.", ctx)
        return Response(
            text=f"Calling {name}.",
            session_id=ctx.session_id,
            matched_handler=self.name,
            dropin_action="call_person",
            call_person={
                "person_id": person_id, "name": name, "devices": devices, "kids_room": kids is not None,
                "room_label": room_label, "caller_person_id": caller,
            },
        )

    # ─── Response construction ────────────────────────────────────────
    def _start(self, room_phrase: str | None, ctx: Context, *, said_call: bool = False) -> Response:
        if ctx.mic_muted:
            return self._say(_MUTED_TEXT, ctx)
        if ctx.app is None:
            # No streaming context (e.g. a direct /v1/intent call) → there's
            # no live mic to open.
            return self._say(CALLS_FROM_A_ROOM if said_call else "Drop-in only works from a room.", ctx)
        if not getattr(settings, "dropin_enabled", True):
            return self._say(
                off_answers.with_turn_on(
                    "Drop-in is turned off right now.", off_answers.DROP_IN, admin=ctx.proven_admin,
                ), ctx
            )
        if not room_may_reach_other_rooms(ctx.app, ctx.room_id):
            # CORE-11: a satellite the core let in WITHOUT a pairing token
            # (strict pairing off) is whatever LAN device named itself
            # this room. It must never open another room's microphone.
            log.warning(
                "drop-in: refused for room=%s — connected without a pairing "
                "token", ctx.room_id,
            )
            return self._say(self._refusal_text("initiator_unpaired", ""), ctx)

        if room_phrase:
            room_phrase = _ROOM_TAIL_RE.sub("", room_phrase).strip() or room_phrase
        targets = _resolve_target_rooms(room_phrase)
        if targets is None:
            if not _mpd._room_ports:
                return self._say("No rooms are connected yet.", ctx)
            return self._say(
                f"I don't know which room you mean by {room_phrase!r}."
                + self._rooms_known_line(ctx), ctx
            )
        # _resolve_target_rooms returns ALL rooms for a broadcast phrase /
        # None — a drop-in needs exactly one target.
        if len(targets) != 1:
            return self._say(
                "You can only drop in on one room at a time. Which one?", ctx
            )

        target_room = targets[0]
        initiator_room = ctx.room_id or ""
        label = pretty_room(target_room)
        code = dropin_feasibility(
            ctx.app, initiator_room, target_room, initiator_satellite=ctx.satellite_id,
        )
        if code != OK:
            if code == mic_state.CODE:
                return self._say(mic_state.refusal(ctx.app, target_room) or mic_state.ONE, ctx)
            return self._say(self._refusal_text(code, label), ctx)

        mode = getattr(settings, "dropin_accept_mode", "auto")
        text = (
            f"Asking the {label} if you can drop in."
            if mode in ("confirm", "ring")
            else f"Calling the {label}." if said_call
            else f"Dropping in on the {label}."
        )
        from domovoi import dropin_common

        return Response(
            text=text,
            session_id=ctx.session_id,
            matched_handler=self.name,
            # Taken now, before anything is awaited or spoken.
            dropin_hang_ups=dropin_common.hang_up_counts(ctx.app, initiator_room, target_room),
            dropin_action="request",
            dropin_room=target_room,
            dropin_peer_label=label,
        )

    async def _start_checked(self, room_phrase: str | None, ctx: Context, *, said_call: bool = False) -> Response:
        """:meth:`_start`, then the checks that need the database: a
        kids' room (1.6.0) is reached only by a parent's or an admin's
        listen-in from the phone app, never by another room's drop-in; and
        a room whose "Ask first for calls from away and in quiet hours" is
        on asks first in its quiet hours (the streaming layer rings it).
        ``said_call``: "call the kitchen" (the same drop-in)."""
        response = self._start(room_phrase, ctx, said_call=said_call)
        target = getattr(response, "dropin_room", None)
        if getattr(response, "dropin_action", None) == "request" and target:
            from domovoi import calls, calls_store, kids_room

            # Said with the room's own name ("the Nursery"), not its id.
            name = await kids_room.kids_room_name(target)
            if name is not None:
                return self._say(self._refusal_text("kids_room", name), ctx)
            response.dropin_from_kids_room = await kids_room.known_kids_room(ctx.room_id)
            if ctx.app is not None:
                reg = calls.registry(ctx.app)
                if not reg.room_may_call(ctx.room_id or ""):
                    return self._say(calls.TOO_MANY, ctx)
                reg.note_room_call(ctx.room_id or "")
            if (getattr(settings, "dropin_accept_mode", "auto") not in ("confirm", "ring")
                    and await calls_store.asks_first_now(target)):
                response.text = f"Asking the {pretty_room(target)} if you can come in."
        return response

    def _end(self, ctx: Context) -> Response:
        initiator_room = ctx.room_id or ""
        active = ctx.app.state.active_dropins if ctx.app is not None else {}
        # A room still being asked is hung up on too: a later "yes" there
        # opens nothing.
        asked: list[str] = []
        if ctx.app is not None:
            from domovoi import dropin_common

            asked = dropin_common.cancel_asks(ctx.app, initiator_room, _ask_window())
            # And a call still being opened (nothing to cancel yet) is
            # stopped by the count.
            dropin_common.note_hang_up(ctx.app, initiator_room)
        if ctx.app is not None and initiator_room not in active:
            # A room still ringing a person (1.6.0): stop ringing everywhere.
            from domovoi import calls

            stopped = calls.registry(ctx.app).cancel_room(initiator_room)
            if stopped is not None:
                return self._say(f"Okay, I stopped calling {stopped.person_name or 'them'}.", ctx)
        if initiator_room in active:
            return Response(
                text="Hanging up.",
                session_id=ctx.session_id,
                matched_handler=self.name,
                dropin_action="end",
            )
        if initiator_room in asked:
            # A child's room, hanging up on the question put back to it.
            return self._say("Okay, I won't connect the call.", ctx)
        if asked:
            return self._say(f"Okay, I stopped calling the {pretty_room(asked[0])}.", ctx)
        return self._say("You're not in a call right now.", ctx)

    @staticmethod
    def _rooms_known_line(ctx: Context) -> str:
        """" I know the dining room and the garage.": the rooms a drop-in
        could name (every provisioned room but this one), so an unknown
        name is answered with what to say instead. Empty when there is no
        other room. Never a guess at which one was meant."""
        here = ctx.room_id or ""
        rooms = sorted(
            pretty_room(r) for r in _mpd._room_ports
            if r != here and not is_phone_room(r)
        )
        if not rooms:
            return ""
        if len(rooms) > 6:
            return f" I know {len(rooms)} rooms, like the {rooms[0]} and the {rooms[1]}."
        named = [f"the {r}" for r in rooms]
        listed = named[0] if len(named) == 1 else ", ".join(named[:-1]) + " and " + named[-1]
        return f" I know {listed}."

    @staticmethod
    def _refusal_text(code: str, label: str) -> str:
        return {
            "same_room": "You can't drop in on your own room.",
            "initiator_offline": "I can't tell which room you're in.",
            "target_offline": f"The {label} isn't connected right now.",
            "initiator_no_aec": (
                "Your speaker can't do drop-in — it needs echo cancellation."
            ),
            "target_no_aec": (
                f"The {label} can't do drop-in — its speaker isn't "
                "echo-cancelling."
            ),
            "initiator_busy": "You're already in a call.",
            "initiator_unpaired": (
                "This speaker isn't paired with the house, so it can't "
                "drop in on other rooms."
            ),
            "target_busy": f"The {label} is already in a call.",
            "initiator_muted": "This microphone is muted, so I haven't started a call.",
            "kids_room": (
                f"The {label} is a kids' room. Only its parents or an admin "
                "can listen in, from the phone app."
            ),
        }.get(code, "I can't start a drop-in right now.")

    def _say(self, text: str, ctx: Context) -> Response:
        return Response(
            text=text,
            session_id=ctx.session_id,
            matched_handler=self.name,
        )
