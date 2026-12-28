"""IntercomHandler — fan-out announcements to one or many satellite rooms.

Three usage shapes:

1. Broadcast: "announce to the house: dinner's ready"  (or "to everyone",
   "everywhere", "in every room", or no recipient at all).
2. Targeted: "announce in the kitchen: someone's at the door"
   ("in <room>" or "to <room>" both supported).
3. Bare "tell" alias: "tell the house dinner's ready" / "tell the kitchen
   the package arrived". Same routing rules as `announce`.
4. A message for someone: "let Sam know dinner's ready", "tell grandma
   that we're here", "tell the Bassetts we're late": a friend house,
   a room, a person of the household (the room they were last heard
   in), or a plain "I can't send messages to …" (``_from_target``).

The handler resolves the target list to room_ids that match currently-
provisioned MPD rooms (via `clients.mpd._room_ports`) and writes them
to ``Response.announce_to_rooms``. The streaming layer fans out the
audio after the response is sent to the requesting Pi — see
``StreamSession.announce`` for the per-target delivery.

Fully local (``requires_network="no"``); no external state.
"""

from __future__ import annotations

import asyncio

import logging
import re
import time

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

# Imported as a module rather than `from ... import _room_ports` so tests
# (and any later swap) can rebind the attribute on the mpd module without
# leaving a stale reference here. See test_intercom_handler for the
# pattern.
from domovoi import model_place
from domovoi import asking
from domovoi.clients import mpd as _mpd
from domovoi.dropin_common import room_may_reach_other_rooms
from domovoi.handlers.base import FastPath, Handler, HandlerDisplay
# At load, not inside the pattern: the web process plans typed turns with
# these fast paths (router.plan_route), and its import guard refuses a
# domovoi.* module imported later (web/backend/plugin_host.py).
from domovoi.handlers.shared import dictation, house_names
from domovoi.house_facts import GENERIC_OBJECT
from domovoi.models import Context, Intent, Response, is_phone_room

log = logging.getLogger(__name__)


# ─── Spoken-room normalization ────────────────────────────────────────────

# Phrases that mean "every active room." Anything that round-trips to one
# of these (after stripping articles/pluralization) gets the full broadcast.
_BROADCAST_TARGETS = frozenset(
    {
        "house",
        "the house",
        "whole house",
        "everyone",
        "everywhere",
        "every room",
        "all rooms",
        "all the rooms",
        "rooms",
        "everybody",
    }
)


def _normalize_room_phrase(phrase: str) -> str:
    """Lowercase, drop the leading "the ", strip trailing whitespace.

    Doesn't try to be clever about pluralization — "kitchens" won't match
    a "kitchen" room_id. That's fine: room IDs are user-controlled and
    rarely plural.
    """
    cleaned = phrase.strip().lower()
    if cleaned.startswith("the "):
        cleaned = cleaned[4:]
    if cleaned.endswith(" at home"):
        # "everyone at home" is everyone.
        cleaned = cleaned[: -len(" at home")]
    return cleaned


def _resolve_target_rooms(room_phrase: str | None) -> list[str] | None:
    """Resolve a spoken room phrase to a list of room_ids.

    Returns:
      * The full list of provisioned rooms when ``room_phrase`` is None or
        a broadcast phrase ("the house", "everyone", ...).
      * A single-room list when the phrase matches a known room_id (after
        normalizing case + spaces vs underscores).
      * None when no rooms are provisioned, OR when the phrase doesn't
        match anything — caller should respond with "I don't know that
        room" or similar.
    """
    rooms = list(_mpd._room_ports.keys())
    if not rooms:
        return None

    if room_phrase is None:
        return rooms

    normalized = _normalize_room_phrase(room_phrase)
    if normalized in _BROADCAST_TARGETS:
        return rooms

    # Loose match against known rooms. "living room" should match
    # room_id "living_room" or "livingroom" — we collapse spaces /
    # underscores on both sides before comparing.
    target_compact = normalized.replace(" ", "").replace("_", "").replace("-", "")
    for room in rooms:
        room_compact = room.lower().replace(" ", "").replace("_", "").replace("-", "")
        if room_compact == target_compact:
            return [room]
    # The house's own names for its rooms ("office" for the room named "The
    # Office", room_id "the_office"): house_names folds both sides.
    want = house_names.fold(normalized)
    for room in rooms:
        if house_names.fold(room) == want:
            return [room]
    found = house_names.split_known(normalized)
    if found is not None and found.kind == "room" and not found.rest:
        for room in rooms:
            if house_names.fold(room) == house_names.fold(str(found.key)):
                return [room]

    return None


# ─── Fast-path regexes ────────────────────────────────────────────────────

# Two shapes for "announce", split apart so the regex engine can tell
# where the recipient ends:
#
# 1. With explicit recipient — requires a colon (or comma) between
#    recipient and message. Lazy `.+?` plus a non-space-only separator
#    couldn't reliably distinguish "announce to the kitchen dinner's
#    ready" (room="the kitchen") from "announce to the kitchen the door
#    is open" (room="the" + msg="kitchen ..." under lazy matching). The
#    explicit colon dodges the ambiguity entirely.
# 2. Bare broadcast — no recipient, no colon required. Just "announce
#    pizza is here" or "broadcast: dinner's ready".
# "(can you) announce stuff", "tell everyone things": a question about the
# ability, never a broadcast of the word "things" (G1; house_facts answers it).
_NOT_GENERIC = rf"(?!(?:{GENERIC_OBJECT})(?:,? (?:please|for me|for us))?$)"
_ANNOUNCE_TO_RE = re.compile(
    r"^(?:announce|broadcast) (?:to|in) (?P<room>.+?)\s*[:,]\s*(?P<message>.+)$"
)
_ANNOUNCE_BARE_RE = re.compile(
    rf"^(?:announce|broadcast)(?:\s*[:,]\s*|\s+){_NOT_GENERIC}(?P<message>.+)$"
)

# "tell the house dinner's ready" / "tell everyone the package is here"
# Tightly restricted to broadcast phrases — "tell me a story" / "tell me
# about Jupiter" must fall through to QA, not get hijacked by intercom.
# Per-room "tell the kitchen X" isn't here: _TELL_KNOWN (below) takes it
# only for a room (or person, or friend house) the house knows, which
# keeps out "tell the time" / "tell the truth".
#
# "Tell everyone a joke" / "a story" is a request for one, never an
# announcement of the words "a joke".
_NOT_A_TALE = (
    r"(?!(?:a |an |another |one more |some |us a |them a )?(?:(?:funny|short|good|quick|bedtime) )?"
    r"(?:joke|story|riddle|fun fact|tale)s?\b)"
)
# "(?!at home\b)": "tell everyone at home a joke" is never "everyone" and
# the message "at home a joke".
_TELL_RE = re.compile(
    r"^tell (?P<room>everyone|everybody|everywhere|the house|the whole house|all rooms|all the rooms)"
    rf"(?: at home)?(?:\s*[:,]\s*|\s+)(?!at home\b){_NOT_GENERIC}{_NOT_A_TALE}(?P<message>.+)$"
)

# Who a "let … know" or "make an announcement to …" is for: the whole
# house only. "Let me know when …" is never one (a reminder's), and "let
# the Smiths know …" is Friend Houses' (205, a friend's name), before this.
_HOUSE_TARGET = (
    r"(?:everyone|everybody|the house|the whole house|every room|all rooms|all the rooms)(?: at home)?"
)
# "let everyone know dinner's ready", "let the house know that we're
# leaving", "let everyone at home know: I'm on my way".
_LET_KNOW_RE = re.compile(
    rf"^let (?P<room>{_HOUSE_TARGET}) know(?:\s*[:,]\s*|\s+){_NOT_GENERIC}(?P<message>\S.*)\Z"
)
# "let everyone know" with nothing to say: "What should I announce?".
_LET_KNOW_BARE_RE = re.compile(rf"^let (?P<room>{_HOUSE_TARGET}) know(?:,? please)?\Z")
# "let them know dinner's ready", "tell them that we're leaving" (Core,
# 2026-11-28): every room, as "let everyone know" (the router keeps no
# earlier person or room a "them" could point back at). "let them know"
# alone asks "What should I announce?". Never "tell them a joke", "tell
# them about …", or a question ("tell them what …"); "tell them to …" is
# an instruction (_TELL_TO_RE, below).
_THEM_MESSAGE = (
    r"(?:that\s+)?(?!(?:about|to|what|how|why|when|where|who|which|if|whether)\b|please\Z)"
    rf"{_NOT_GENERIC}{_NOT_A_TALE}(?P<message>\S.*)"
)
_LET_THEM_KNOW_RE = re.compile(
    rf"^let them know(?:(?:\s*[:,]\s*|\s+){_THEM_MESSAGE}|,? please)?\Z"
)
_TELL_THEM_RE = re.compile(rf"^tell them(?:\s*[:,]\s*|\s+){_THEM_MESSAGE}\Z")
# "tell them to come down", "tell everyone to wash their hands", "tell the
# house to keep it down, please" (Core, 2026-11-28): an instruction for
# every room, said as given and nothing more ("Come down, please.", or
# "Alex says: come down." when the turn's person is known; never a place,
# a time or a word that wasn't said). Before, the tool model broadcast an
# invented one ("Please come down to the living room."). By voice it is
# announced at once; typed, read back first. "tell them a joke", "tell
# them about …" and "tell them what …" are not instructions (no "to").
_TELL_TO_RE = re.compile(rf"^tell (?:them|{_HOUSE_TARGET}) to\s+(?P<message>\S.*)\Z")
_PLEASE_END_RE = re.compile(r"(?:,?\s+please)+[\s.!]*\Z", re.I)
_PLEASE_START_RE = re.compile(r"^please,?\s+", re.I)
# A request to make one ("can you make an announcement please", "I need to
# make an announcement", "can I make an announcement"), with what to say
# after it or not: "can you make an announcement please? need to tell
# everyone at home that I am on my way". The polite "can you" is already
# off (router.strip_leading_filler); "can I" and "I need to" are kept.
_MAKE_LEAD = (
    r"(?:(?:i|we)(?: really)? (?:need|want|have|got|would like) to |(?:i|we)'d like to "
    r"|(?:can|could|may) (?:i|we) |let me |i wanna |i gotta )?"
)
# What a request's own words put before the message: "need to tell
# everyone at home that …", "I want to let everyone know …".
_TAIL_LEAD = (
    r"(?:(?:i|we)(?: really)? )?(?:(?:need|want|have|got|would like|'d like) to |wanna |gotta )?"
    rf"(?:tell {_HOUSE_TARGET}|let {_HOUSE_TARGET} know)"
)
_TAIL_LEAD_RE = re.compile(rf"^{_TAIL_LEAD}(?:\s*[:,]\s*|\s+)")
# The message after the request: after a stop or a comma ("…, please? need
# to tell …", "…: dinner's ready"), after "please", or, run on as speech
# often is, only when it starts as a message does ("that …", "need to tell
# everyone …"): "make an announcement sound better" is no request.
_MAKE_ANNOUNCEMENT_RE = re.compile(
    rf"^{_MAKE_LEAD}make (?:an )?announcement(?: (?:to|for) (?P<room>{_HOUSE_TARGET}))?(?: for (?:me|us))?"
    r"(?:(?:,? please)?(?:\s*[?.!,;:]+\s*(?P<message>\S.*))?"
    r"|,? please\s+(?P<after_please>\S.*)"
    rf"|\s+(?P<run_on>(?:that |about |{_TAIL_LEAD}\s)\S.*))\Z"
)
#: The words of a request about the announcement, not the announcement.
_ABOUT_RE = re.compile(r"^(?:about|regarding|for)\b")
# A request to announce with nothing said yet (owner, 2026-11-29: "Hey! Can
# you announce something for me?" went to the chat model): "announce
# something (for me)", "I want to announce something", "can I announce
# something", "tell everyone something", "I have an announcement (to
# make)". Each asks "What should I announce?", by voice, typed and away.
# "something" is a request, never the ability ("can you announce things?"
# stays house_facts'), and never the words announced.
_FOR_ME = r"(?: for (?:me|us))?(?:,? (?:please|real quick|quickly))?"
_ANNOUNCE_SOMETHING_RE = re.compile(
    rf"^{_MAKE_LEAD}(?:announce|broadcast) something(?: (?:to|for) (?P<room>{_HOUSE_TARGET}))?{_FOR_ME}\Z"
)
_TELL_SOMETHING_RE = re.compile(rf"^{_MAKE_LEAD}tell (?P<room>{_HOUSE_TARGET}) something{_FOR_ME}\Z")
_HAVE_ANNOUNCEMENT_RE = re.compile(
    r"^(?:(?:i|we)(?: really)? (?:have|got|have got)|(?:i|we)'ve got|(?:i|we)ve got|there's) "
    rf"(?:an )?announcement(?: to make)?(?: (?:to|for) (?P<room>{_HOUSE_TARGET}))?{_FOR_ME}\Z"
)
#: Every request to make one with nothing to say yet (typed_chat reads a
#: question-shaped one, "can I announce something?", as the request).
_ASK_TO_ANNOUNCE = (_ANNOUNCE_SOMETHING_RE, _TELL_SOMETHING_RE, _HAVE_ANNOUNCEMENT_RE)


def asks_to_announce(transcript: str) -> bool:
    """Whether ``transcript`` (normalized, filler-stripped) only asks to
    make an announcement, with nothing to say yet: "can I announce
    something", "I have an announcement", "can I make an announcement".
    Typed with a "?" it is still the request, never a question about
    saying it (typed_chat.prose_question)."""
    t = (transcript or "").strip()
    if any(rx.match(t) for rx in _ASK_TO_ANNOUNCE):
        return True
    m = _MAKE_ANNOUNCEMENT_RE.match(t)
    return m is not None and _match_message(m) is None


# ─── "Tell X …" and "let X know …" for one room, a person or a friend ────
#
# 1.5.0, the owner's rules for typed chat (it never claims what it didn't
# do) and for chat and the mic (the same on the deterministic paths): who
# X is decides it, never a model (:meth:`IntercomHandler._from_target`):
#
# 1. a friend house: Friend Houses' message, read back before it is sent
#    (friend_houses.offer_to_friend);
# 2. a room: announced there (typed: read back first);
# 3. a person of the household: announced in the room they were last
#    heard in (house_names.last_heard_room); not known, an offer to
#    announce it to every room;
# 4. anyone else: "I can't send messages to X", and what Domovoi can do.
#
# "let X know …" and "tell X that …" are a message for X whoever X is;
# "tell X …" is one only when X is a name the house knows (_KnownTarget),
# so "tell the time" and "tell the truth" stay what they were. Never "me",
# "us", a pronoun or the house (the broadcast paths above), and never a
# joke or a story ("tell Sam a joke").

#: Not who a message is for: the speaker, a pronoun, nobody in particular,
#: or the house (whose own paths come first).
_NOT_A_NAME = (
    r"(?!(?:me|us|you|ya|y'all|yall|him|her|them|it|this|that|yourself|myself|ourselves|"
    r"someone|somebody|anyone|anybody|people|folks|everyone|everybody|the house|"
    r"the whole house|every room|all rooms|all the rooms)\b)"
)
#: One word of a name: never a tale, a question word or an everyday "tell"
#: object ("tell the time", "tell the truth", "tell a lie").
_NAME_WORD = (
    r"(?!(?:a|an|another|some|joke|jokes|story|stories|riddle|riddles|tale|tales|fact|facts|"
    r"truth|time|difference|lie|lies|secret|secrets|news|world|what|how|why|when|where|who|"
    r"which|if|whether|about|to|know)\b)[^\s,:;]+"
)
_TARGET = rf"{_NOT_A_NAME}(?P<target>{_NAME_WORD}(?: {_NAME_WORD}){{0,4}}?)"
#: "let Sam know dinner's ready", "let the Bassetts know that we're on our
#: way", "let the kitchen know: pizza's here", "let Sam know".
_LET_NAME_KNOW_RE = re.compile(
    rf"^let {_TARGET},? know(?:(?:\s*[:,]\s*|\s+)(?P<message>\S.*))?\Z"
)
#: "tell Sam that I'm on my way", "tell grandma: we're here".
_TELL_THAT_RE = re.compile(rf"^tell {_TARGET}(?:,? that|\s*:)\s+(?P<message>\S.*)\Z")
#: What a message may start with that is not said: "tell Sam that …",
#: "tell the kitchen to keep it down" ("to": an instruction, said with the
#: person's name in front).
_MESSAGE_LEAD_RE = re.compile(r"^(?:[,:;]\s*)?(?:(?P<to>to)\s+|that\s+)?")
_TALE_RE = re.compile(_NOT_A_TALE.replace("(?!", "(?=", 1))
_PLEASE_ONLY_RE = re.compile(r"^(?:,?\s*please)\Z")


class _KnownTarget:
    """``^tell (?P<rest>…)``, taken only when ``rest`` starts with a friend
    house, a room or a person the house knows (house_names.split_known,
    as far as this process last read them) and goes on to a message that
    is no joke or story. Quacks like the ``re.Pattern`` a FastPath holds,
    as friend_houses._FriendLed does."""

    def __init__(self, regex: str) -> None:
        self._re = re.compile(regex)
        self.pattern = regex
        self.flags = self._re.flags
        self.groupindex = self._re.groupindex

    def _known(self, m: re.Match[str] | None) -> re.Match[str] | None:
        if m is None:
            return None
        house_names.refresh_soon()
        target = house_names.split_known(m.group("rest"))
        if target is None:
            return None
        rest = _MESSAGE_LEAD_RE.sub("", target.rest, count=1).strip()
        if not rest or _TALE_RE.match(rest) or re.match(rf"(?:{GENERIC_OBJECT})\Z", rest):
            return None
        return m

    def match(self, string: str, *args) -> re.Match[str] | None:
        return self._known(self._re.match(string, *args))

    def fullmatch(self, string: str, *args) -> re.Match[str] | None:
        return self._known(self._re.fullmatch(string, *args))

    def search(self, string: str, *args) -> re.Match[str] | None:
        return self._known(self._re.search(string, *args))

    def __repr__(self) -> str:
        return f"_KnownTarget({self.pattern!r})"


#: "tell the kitchen dinner's ready", "tell Sam I'm home", "tell the
#: Bassetts we're running late": a name the house knows, then a message.
_TELL_KNOWN = _KnownTarget(rf"^tell {_NOT_A_NAME}(?P<rest>\S.*)\Z")

# ─── A room named in the sentence (owner, 2026-11-29) ─────────────────────
#
# "In the office, tell Alex dinner is ready", "tell Alex in the office
# dinner is ready", "in the kitchen, let everyone know the pizza's here":
# the room the speaker named wins over the room Alex was last heard in, or
# over every room. Announced there as "Alex, dinner is ready" (by voice at
# once; typed, read back first: "Here's the announcement: Alex, dinner is
# ready. Should I send it to the office?"). The room is said back: the
# speaker named it. Only a room the house knows (house_names), so "in the
# morning, tell everyone …" is no room.

#: "tell Bob dinner is ready" with a room named first and Bob a name the
#: house doesn't know: one word of a name, then the message, in that room.
_TELL_ANYONE_RE = re.compile(
    rf"^tell {_NOT_A_NAME}(?!the\b)(?P<target>{_NAME_WORD})\s+{_NOT_A_TALE}(?!(?:{GENERIC_OBJECT})\Z)"
    r"(?P<message>\S.*)\Z"
)
_ROOM_LEAD_RE = re.compile(r"^,?\s*in\s+(?P<rest>\S.*)\Z", re.S)


def _room_said(words: str | None) -> tuple[str, str] | None:
    """``(room_id, what follows)`` when ``words`` start with "in <a room
    the house knows>" ("in the office, dinner is ready"); else None."""
    m = _ROOM_LEAD_RE.match(words or "")
    if m is None:
        return None
    found = house_names.split_known(m.group("rest"))
    if found is None or found.kind != "room":
        return None
    return found.key, found.rest.lstrip(",:;").strip()


class _RoomNamed:
    """``regex``, taken only when ``check(match)`` holds: a room the house
    knows is named in it (:func:`_room_said`). Quacks like ``re.Pattern``,
    as :class:`_KnownTarget` does."""

    def __init__(self, regex: str, check) -> None:
        self._re = re.compile(regex)
        self._check = check
        self.pattern = regex
        self.flags = self._re.flags
        self.groupindex = self._re.groupindex

    def _checked(self, m: re.Match[str] | None) -> re.Match[str] | None:
        if m is None:
            return None
        house_names.refresh_soon()
        return m if self._check(m) else None

    def match(self, string: str, *args) -> re.Match[str] | None:
        return self._checked(self._re.match(string, *args))

    def fullmatch(self, string: str, *args) -> re.Match[str] | None:
        return self._checked(self._re.fullmatch(string, *args))

    def search(self, string: str, *args) -> re.Match[str] | None:
        return self._checked(self._re.search(string, *args))

    def __repr__(self) -> str:
        return f"_RoomNamed({self.pattern!r})"


def _led_by_a_room(m: re.Match[str]) -> bool:
    """"in <a room>, <one of the intercom's message paths>"."""
    split = _room_said(m.group(0))
    return split is not None and _inner_request(split[1]) is not None


def _room_then_message(m: re.Match[str]) -> bool:
    """"tell Bob in <a room> <a message>"."""
    split = _room_said(m.group("message"))
    return split is not None and bool(split[1]) and not _TALE_RE.match(split[1])


#: "In the office, tell Alex dinner is ready", "in the kitchen, let
#: everyone know the pizza's here" (_from_room_lead).
_ROOM_LED = _RoomNamed(r"^in (?P<rest>\S.*)\Z", _led_by_a_room)
#: "tell Bob in the office dinner is ready", for a name the house doesn't
#: know (one it knows is _TELL_KNOWN's, which reads the room the same way).
_TELL_IN_ROOM = _RoomNamed(
    rf"^tell {_NOT_A_NAME}(?!the\b)(?P<target>{_NAME_WORD}) (?P<message>in \S.*)\Z", _room_then_message,
)

#: What may follow "in <room>,": the intercom's message paths, in their
#: fast-path order, with the handler method that takes each.
_ROOM_LED_INNER = (
    (_TELL_TO_RE, "_from_instruction"),
    (_TELL_RE, "_from_request"),
    (_LET_KNOW_RE, "_from_request"),
    (_LET_KNOW_BARE_RE, "_from_request"),
    (_LET_THEM_KNOW_RE, "_from_request"),
    (_TELL_THEM_RE, "_from_request"),
    (_ANNOUNCE_BARE_RE, "_from_match"),
    (_TELL_KNOWN, "_from_target"),
    (_LET_NAME_KNOW_RE, "_from_target"),
    (_TELL_THAT_RE, "_from_target"),
    (_TELL_ANYONE_RE, "_from_target"),
)


def _inner_request(words: str) -> tuple[re.Match[str], str] | None:
    """The intercom message path ``words`` (after "in <room>,") take, and
    the method that takes it; None for anything else."""
    if _TELL_HOUSE_TALE_RE.match(words):
        return None   # "in the kitchen, tell everyone a joke": not a message
    for rx, method in _ROOM_LED_INNER:
        m = rx.match(words)
        if m is not None:
            return m, method
    return None

# ─── "Tell everyone a joke" (owner, 2026-11-28) ───────────────────────────
#
# "tell everyone / the house / everyone at home a joke | a story | a fun
# fact (about X)": asked first, the same by voice, typed and away ("Tell
# everyone a joke? I'll say it in every room."), and only a yes makes one
# (the Q&A model, as "tell me a joke" is) and says it in every room. AI off:
# the house's answer for a joke with AI off, nothing announced. No, or no
# answer: "Okay.". Off the announce paths (_NOT_A_TALE keeps it out of
# _TELL_RE; _NOT_A_NAME keeps "everyone" out of the paths for a name).
_TELL_HOUSE_TALE_RE = re.compile(
    r"^tell (?:everyone|everybody|the house|the whole house|all rooms|all the rooms)(?: at home)? "
    r"(?P<kind>(?:a|an|another|one more) (?:(?:funny|short|good|quick|bedtime) )?"
    r"(?:joke|story|fun fact|tale))"
    r"(?: (?P<about>(?:about|on) \S.*?))?(?:,? please)?\Z"
)
TALE_KIND = "core.intercom_tale"
#: How long "Tell everyone a joke?" waits for its yes.
TALE_TTL_SEC = 60.0
#: The longest story said in every room, cut at a sentence.
TALE_MAX_CHARS = 600
CANT_MAKE_ONE_TEXT = "I can't make one up right now."
OKAY_TEXT = "Okay."
_SENTENCE_END_RE = re.compile(r"[.!?](?=\s|\Z)")


def _tale_words(kind: str, about: str | None) -> str:
    """"a joke", "a story about dragons": what was asked for, as said."""
    return f"{kind} {about}".strip() if about else kind


def _announcement_line(message: str) -> str:
    """"Here's the announcement: I'm on my way.": the words of a read-back,
    their own sentence before the question (domovoi/asking.py)."""
    said = " ".join((message or "").split())
    if not said.endswith((".", "!", "?", "…")):
        said += "."
    return f"Here's the announcement: {said}"


def cap_tale(text_: str, limit: int = TALE_MAX_CHARS) -> str:
    """``text_`` within ``limit`` characters, cut after its last whole
    sentence that fits (at a word when no sentence ends in time)."""
    said = " ".join((text_ or "").split())
    if len(said) <= limit:
        return said
    head = said[:limit]
    ends = [m.end() for m in _SENTENCE_END_RE.finditer(head)]
    if ends and ends[-1] >= limit // 3:
        return head[:ends[-1]].strip()
    return head.rsplit(" ", 1)[0].rstrip(" ,;:-") + "…"


#: Said back when X is no friend house, room or person of the house.
def cant_message(name: str, *, friend_houses: bool) -> str:
    tail = ", or message a friend house." if friend_houses else "."
    return f"I can't send messages to {name}. I can announce it at home{tail}"


def _room_connected(ctx: Context, room_id: str) -> bool:
    """Whether ``room_id``'s satellite is connected now: the room speaks
    for itself in ``app.state.active_sessions``, the map every
    announcement is delivered through (an offline room there gets
    nothing). No live house to ask (a test, a tool): as before, True."""
    sessions = getattr(getattr(getattr(ctx, "app", None), "state", None), "active_sessions", None)
    if sessions is None:
        return True
    want = house_names.fold(room_id)
    return any(house_names.fold(str(r)) == want for r in list(sessions))


def _room_on_call(ctx: Context, room_id: str) -> bool:
    """Whether ``room_id``'s speaker is on a call now, so it says an
    announcement only afterwards (``StreamSession.announce``)."""
    state = getattr(getattr(ctx, "app", None), "state", None)
    want = house_names.fold(room_id)
    # The calls first: a house with none asks nothing of its speakers.
    calls = getattr(state, "active_dropins", None) or {}
    if not any(house_names.fold(str(r)) == want for r in list(calls)):
        return False
    return any(
        house_names.fold(str(r)) == want and getattr(s, "dropin_peer", None) is not None
        for r, s in list((getattr(state, "active_sessions", None) or {}).items())
    )


def _friend_houses_on() -> bool:
    from domovoi.config import settings

    return bool(getattr(settings, "friend_houses_enabled", False))
#: "I am" said to the house is the speaker's "I'm".
_I_AM_RE = re.compile(r"\b([Ii]) am\b")


# ─── What to announce ─────────────────────────────────────────────────────
#
# The fast paths read the normalized transcript (lowercase, no closing
# punctuation, polite opener taken off). What is announced is cleaned and
# put back in the words as said (N20, 1.5.0):
#
# * "announce that dinner's ready": the "that" before a clause is not said;
# * "announce dinner's ready to everyone please": the routing words at the
#   end are not said either (the target is the house anyway);
# * "Please announce that Alex, Sam and Jo need another shot": the names
#   keep the casing they were said (or typed) with (``Context.said``);
# * "announce that", "announce it to the rooms please": a POINTER at
#   something said before, never announced as the words "that" or "it to
#   the rooms please". It repeats the last announcement this session made,
#   or, in a chat, the person's own earlier announce request in the thread
#   (the typed message, never an assistant reply: an old reply that only
#   pretended to announce must not be read out), within the last few
#   minutes; the session's own announcement first. With neither, Domovoi
#   asks "What should I announce?" and the next turn's words are the
#   announcement.

# "that" introducing a clause (two words or more after it), so "announce
# that" alone is a pointer, never the word "that".
_THAT_CLAUSE_RE = re.compile(r"^that\s+(?P<clause>\S+\s+\S.*)$")
# Who an announcement is for, said as a routing phrase.
_EVERYONE = (
    r"(?:the\s+)?(?:rooms|house|whole\s+house|everyone|everybody|every\s+room|all(?:\s+the)?\s+rooms)"
)
# A routing phrase straight after the verb ("announce to everyone dinner's
# ready"), and at the very end only with "to" ("..., to the rooms please"):
# "announce the cat is in the house" keeps its words.
_LEADING_ROUTE_RE = re.compile(r"^(?:to|in)\s+" + _EVERYONE + r"\s*[,:]?\s+(?=\S)")
_TRAILING_ROUTE_RE = re.compile(r"(?:,?\s+(?:please|to\s+" + _EVERYONE + r"))+\s*$")
_POINTER_RE = re.compile(r"^(?:that|it|this)(?: (?:to|in) (?P<room>.+))?\Z")
#: Words that may trail a pointer ("that again please"), taken off one at a
#: time before :data:`_POINTER_RE` matches (no nested repeats in the regex).
_POINTER_TAIL = ("please", "again", "now", "for me", "for us", "too", "as well")
#: A reply to "What should I announce?" that takes it back.
_NEVER_MIND_RE = re.compile(
    r"^(?:(?:no|nope),? )?(?:never ?mind|nothing|cancel|forget it|no|nope|don't|stop)"
    r"(?:,? (?:thanks|thank you|then))?$"
)
#: Where the session keeps its last announcement ({"text", "room", "at"}).
LAST_ANNOUNCEMENT_KEY = "intercom_last_announcement"
#: How long "announce that" may reach back for what to announce again.
ANNOUNCE_AGAIN_WINDOW_SEC = 300.0
#: The parked question (a choice: its reply is the announcement).
WHAT_KIND = "core.intercom_what"
#: Typed chat reads the reply back first ("Here's the announcement: X.
#: Should I send it to every room?").
CONFIRM_KIND = "core.intercom_confirm"
#: How long "What should I announce?" (and its read-back) stays answerable.
WHAT_TTL_SEC = 60.0
#: A reply this long, or shaped as a question, is not an announcement.
WHAT_MAX_CHARS = 200
_QUESTION_START_RE = re.compile(r"^(?:who|whom|whose|what|why|where|how|when|which)\b", re.I)
#: A greeting at the start of the reply to "What should I announce?".
_GREETING_RE = re.compile(r"^(?:hey|hi|hello)\b(?!.*\bdomovoi\b)", re.I)
#: Asked for a pointer with nothing to point at.
WHAT_TO_ANNOUNCE_TEXT = "What should I announce?"
NOTHING_ANNOUNCED_TEXT = "Okay, I won't announce anything."


def _recase(message: str, said: str | None) -> str:
    """``message`` (lowercase, from the normalized transcript) in the
    casing it had in ``said``, the turn's own words; as it is when it can't
    be found there."""
    if not said or not message:
        return message
    low = said.lower()
    if len(low) != len(said):
        return message
    at = low.rfind(message.lower())
    return said[at:at + len(message)] if at >= 0 else message


def _clean_message(message: str, said: str | None = None, *, addressed: bool = False) -> str:
    """The words to announce: no "that" before a clause, no routing words or
    "please" at the end, in the casing they were said. Reported speech is
    the message it reports ("announce asking everyone if they've seen my
    keys": "Have you seen my keys?"); ``addressed`` (the words are for the
    listeners: "tell everyone …", "let them know …", "tell Sam …"), words
    that start with "they" or "their" are about them ("tell everyone that
    they should come down": "You should come down"). See
    domovoi/handlers/shared/dictation.py."""
    msg = message.strip()
    m = _THAT_CLAUSE_RE.match(msg)
    if m:
        msg = m.group("clause").strip()
    msg = _LEADING_ROUTE_RE.sub("", msg)
    msg = _TRAILING_ROUTE_RE.sub("", msg).strip()
    msg = _I_AM_RE.sub(r"\1'm", _recase(msg, said))
    return dictation.reported_speech(msg, addressed=addressed)


def _taken_back(message: str | None) -> bool:
    """Whether the words to announce take themselves back ("announce that
    dinner is ready, never mind"): nothing is announced (dictation.cancels)."""
    return dictation.cancels(message)


#: The listeners' own words for "them" in an instruction to them (shared
#: with Friend Houses' messages: domovoi/handlers/shared/dictation.py).
_SECOND_PERSON = dictation.SECOND_PERSON
_THIRD_TO_SECOND_RE = dictation.THIRD_TO_SECOND_RE


def _instruction(message: str, said: str | None = None, speaker: str | None = None) -> str | None:
    """The line an instruction is announced as ("tell them to come down,
    please"): "Come down, please.", or with the turn's person known,
    "Alex says: come down, please.". The words as given, in the casing
    they were said; None when there are none."""
    msg = _recase(message.strip(), said).strip()
    please = False
    end = _PLEASE_END_RE.search(msg)
    if end is not None:
        msg, please = msg[:end.start()], True
    if _PLEASE_START_RE.match(msg):
        msg, please = _PLEASE_START_RE.sub("", msg, count=1), True
    msg = msg.strip().rstrip(".!,;:").strip()
    if not msg:
        return None
    # Said about the listeners, heard by them: "tell everyone to wash their
    # hands" is announced "wash your hands".
    msg = dictation.to_second_person(msg)
    tail = ", please" if please else ""
    if speaker:
        first = msg.split(" ", 1)[0]
        if first != "I" and not first.isupper():
            msg = msg[:1].lower() + msg[1:]
        return f"{speaker} says: {msg}{tail}."
    return f"{msg[:1].upper()}{msg[1:]}{tail}."


async def _speaker_name(ctx: Context, session: AsyncSession | None) -> str | None:
    """The first name of the turn's person (voice ID, or the typing
    device's person), or None."""
    pid = getattr(ctx, "person_id", None)
    if pid is None or session is None:
        return None
    try:
        name = (await session.execute(
            text("SELECT name FROM people WHERE id = :p"), {"p": int(pid)})).scalar_one_or_none()
    except Exception as e:  # noqa: BLE001 — then the plain line
        log.warning("intercom: couldn't read the speaker's name: %s", type(e).__name__)
        return None
    first = (name or "").strip().split(" ", 1)[0]
    return first or None


def _person_as_said(name: str | None, stored: str) -> str:
    """A person's name said back, and put in front of the message: the
    first name as the speaker used it ("Sam", for Sam Smith), else the
    STORED name. Speech forms of the full name ("Joe Junior", "Amber Bee",
    a glued "Amberby") are read back as the household writes it ("Joe Jr",
    "Amber B"), never as heard (testing, 2026-12-07)."""
    stored = house_names.spoken_name(stored)        # "Joe Jr", never "Joe Jr." (TTS)
    said_key, stored_key = house_names.person_form(name or ""), house_names.person_form(stored)
    if not said_key or said_key == stored_key:
        return stored
    said_words, stored_words = said_key.split(), stored_key.split()
    if len(said_words) < len(stored_words) and stored_words[:len(said_words)] == said_words:
        # The leading words of the name: as the speaker said them.
        return name if name and name != name.lower() else (name or stored).title()
    return stored


def _addressed(person: str, message: str | None, is_to: bool) -> str | None:
    """``message`` for ``person``: "Alex, dinner is ready" (an instruction,
    "to come down", as "Alex, come down"); None when there is none yet."""
    if message is None:
        return None
    if is_to or _YOU_FIRST_RE.match(message):
        # "to come down", or "You left your keys" (dictation's "they" →
        # "you"): "Alex, you left your keys".
        message = message[:1].lower() + message[1:]
    return f"{person}, {message}"


_YOU_FIRST_RE = re.compile(r"^You(?:r|rs|'re|'ve|'ll|'d)?\b")


def _tail_message(tail: str | None) -> str | None:
    """What to announce in the words after "make an announcement": "need
    to tell everyone at home that I am on my way" says "that I am on my
    way". None when there is nothing to say yet ("… about the party")."""
    msg = (tail or "").strip()
    if not msg or _TAIL_LEAD_RE.fullmatch(msg + " "):
        return None   # "… need to tell everyone": who, but not what
    msg = _TAIL_LEAD_RE.sub("", msg, count=1).strip()
    if not msg or _ABOUT_RE.match(msg) or _pointer(msg) is not None:
        return None
    return msg


def _match_message(m: re.Match[str]) -> str | None:
    """The message a fast-path match carries, before cleaning: a "make an
    announcement" request's from its tail (:func:`_tail_message`), None
    for one with nothing to say."""
    if m.re is _MAKE_ANNOUNCEMENT_RE:
        return _tail_message(m.group("message") or m.group("after_please") or m.group("run_on"))
    message = m.groupdict().get("message")
    return message.strip() if message else None


def _pointer(message: str) -> re.Match[str] | None:
    """The match when ``message`` only points at something said before."""
    words = " ".join(message.lower().split())
    trimmed = True
    while trimmed:
        trimmed = False
        for tail in _POINTER_TAIL:
            if words.endswith(" " + tail):
                words = words[: -len(tail) - 1].rstrip(",").rstrip()
                trimmed = True
    return _POINTER_RE.match(words)


# ─── "announce in the office …" (owner, 2026-11-29) ───────────────────────
#
# From his away chat: "announce in office its working and online" was
# broadcast to EVERY room, as the words "in office its working and online";
# "can you broadcast in the office that its working" the same. The bare
# announce path took everything after the verb as the message. Now the room
# said after "announce" / "broadcast" ("in the office", "to the kitchen",
# "in office", with "that", "saying", a colon or nothing before the
# message) is where it goes, matched as the house names its rooms
# (house_names: "office" is the room "The Office"), and is never said. A
# person or a friend house there ("announce to Sam that …") is "tell Sam
# that …". A place the house doesn't know is said so, never every room.

#: Between the verb and the room: "broadcast a message to the office …".
_ROOM_PREP_RE = re.compile(
    r"^(?:(?:a message|an announcement|a note|this|the following)\s+)?(?P<prep>in|to|into|throughout)\s+"
    r"(?P<rest>\S.*)\Z"
)
#: Between the room and the message: "that", "saying", a colon or a comma.
_ROOM_MESSAGE_LEAD_RE = re.compile(r"^(?:[,:;-]\s*)?(?:(?:saying that|saying|that)\s+)?")
#: Every room, said after "in" or "to": the broadcast's own words.
_EVERYONE_FIRST_RE = re.compile(rf"^(?:{_EVERYONE}|all|everywhere)(?: at home)?(?=[\s,:;]|\Z)")
#: The rooms a house has most often, said with no separator after them:
#: "announce in garage dinner's ready", the garage no room here, is said
#: so, never every room.
_ROOM_WORD_RE = re.compile(
    r"^(?P<room>(?:the\s+)?(?:kitchen|living room|lounge|bedroom|master bedroom|guest room|garage|office|"
    r"basement|den|hallway|hall|nursery|dining room|bathroom|attic|porch|study|family room|playroom|"
    r"kids room|kids' room|laundry room|workshop|upstairs|downstairs|backyard|patio))\b\s*(?P<message>.*)\Z"
)
#: What starts a message after "in", never a room: "announce in five minutes
#: we leave", "announce in other news …", "in the morning …".
_NOT_A_ROOM_RE = re.compile(
    r"^(?:a|an|\d+|one|two|three|four|five|six|seven|eight|nine|ten|fifteen|twenty|thirty|forty|half|"
    r"case|other|fact|general|short|total|time|order|honou?r|my|our|your|his|her|their|this|that|it|"
    r"the (?:morning|afternoon|evening|night|meantime|end|next|last|first|middle|future|past|news|car))\b"
)
#: A place the house doesn't know, then a separator: "in the garage that …",
#: "to the shed: …".
_UNKNOWN_ROOM_RE = re.compile(
    r"^(?P<room>(?:the\s+)?[a-z][a-z'-]*(?:\s+[a-z][a-z'-]*){0,2}?)"
    r"(?:\s*[:,]\s*|\s+(?:that|saying)\s+)(?P<message>\S.*)\Z"
)


def _room_in_message(words: str) -> tuple[str, object, str] | None:
    """Where the words after "announce" go, when they start with one:

    * ``("room", room_id, message)``: a room the house knows;
    * ``("target", rest, "")``: a person or a friend house ("to Sam that
      …"), the words "tell" takes;
    * ``("unknown", place or None, message)``: a place the house doesn't
      know (None: where its name ends can't be told);
    * None: no room said ("announce in five minutes we leave", "announce
      to everyone …", "announce dinner is ready").
    """
    m = _ROOM_PREP_RE.match((words or "").strip())
    if m is None:
        return None
    rest = m.group("rest").strip()
    if _EVERYONE_FIRST_RE.match(rest):
        return None   # "announce to everyone: …": the broadcast's words
    found = house_names.split_known(rest)
    if found is not None and found.kind == "room":
        return "room", found.key, _ROOM_MESSAGE_LEAD_RE.sub("", found.rest, count=1).strip()
    if found is not None:
        return "target", rest, ""
    if _NOT_A_ROOM_RE.match(rest):
        return None
    word = _ROOM_WORD_RE.match(rest)
    if word is not None:
        return "unknown", word.group("room"), _ROOM_MESSAGE_LEAD_RE.sub("", word.group("message"), count=1)
    unknown = _UNKNOWN_ROOM_RE.match(rest)
    if unknown is not None:
        return "unknown", unknown.group("room"), unknown.group("message")
    if m.group("prep") == "to" or rest.startswith("the "):
        return "unknown", None, rest
    return None


#: The announce paths whose words are for the listeners ("tell everyone …",
#: "let them know …"), not about something ("announce …"): their "they"
#: is "you" (_clean_message's ``addressed``).
_ADDRESSED = (_TELL_RE, _LET_KNOW_RE, _LET_THEM_KNOW_RE, _TELL_THEM_RE)


def _announce_request(raw: str) -> tuple[str | None, str] | None:
    """``(room phrase, message)`` of an announce request said as ``raw``,
    or None (not one, or only a pointer)."""
    from domovoi.router import normalize_transcript, strip_leading_filler

    said = strip_leading_filler(normalize_transcript(raw or ""))
    told = _TELL_TO_RE.match(said)
    if told is not None:
        line = _instruction(told.group("message"), raw)
        return (None, line) if line else None
    for rx in (_ANNOUNCE_TO_RE, _ANNOUNCE_BARE_RE, _TELL_RE, _LET_KNOW_RE, _MAKE_ANNOUNCEMENT_RE,
               _LET_THEM_KNOW_RE, _TELL_THEM_RE):
        m = rx.match(said)
        if m is None:
            continue
        message = _match_message(m)
        if message is None or _pointer(message) is not None:
            return None
        if _taken_back(message):
            return None
        room = (m.groupdict().get("room") or "").strip() or None
        cleaned = _clean_message(message, raw, addressed=rx in _ADDRESSED)
        return (room, cleaned) if cleaned else None
    return None


async def _session_announcement(ctx: Context, session: AsyncSession | None) -> dict | None:
    """The last announcement this session made, within the window."""
    if session is None or ctx.session_id is None:
        return None
    from domovoi.db.repositories import SessionRepository

    data = (await SessionRepository(session).get_context(ctx.session_id)).get(LAST_ANNOUNCEMENT_KEY)
    if not (isinstance(data, dict) and isinstance(data.get("text"), str) and data["text"].strip()):
        return None
    at = float(data.get("at") or 0)
    if time.time() - at > ANNOUNCE_AGAIN_WINDOW_SEC:
        return None
    return {"text": data["text"], "room": data.get("room"), "at": at}


async def _thread_request(ctx: Context, session: AsyncSession | None) -> dict | None:
    """In a chat (the chat mic or typed chat: ``ctx.chat_thread_id``), the
    person's own latest announce request in the thread, within the window:
    the phone's own user rows (domovoi/phone_voice.py ``recent_requests``),
    never an assistant reply."""
    if session is None or ctx.chat_thread_id is None or not is_phone_room(ctx.room_id):
        return None
    from domovoi.phone_voice import recent_requests

    for content, at in await recent_requests(session, ctx, ANNOUNCE_AGAIN_WINDOW_SEC):
        found = _announce_request(content or "")
        if found is not None:
            return {"room": found[0], "text": found[1], "at": float(at or 0)}
    return None


async def _what_to_repeat(ctx: Context, session: AsyncSession | None) -> dict | None:
    """This session's last announcement, else the thread's last request
    (above), else None. A source that can't be read is only nothing found:
    Domovoi then asks."""
    for source in (_session_announcement, _thread_request):
        try:
            hit = await source(ctx, session)
        except Exception as e:  # noqa: BLE001
            log.warning("intercom: couldn't read what to announce again: %s", type(e).__name__)
            hit = None
        if hit:
            return hit
    return None


async def _remember_announcement(
    response: Response, room_phrase: str | None, ctx: Context, session: AsyncSession | None,
) -> None:
    if session is None or ctx.session_id is None or not response.announce_text:
        return
    from domovoi.db.repositories import SessionRepository

    try:
        await SessionRepository(session).set_context_key(
            ctx.session_id, LAST_ANNOUNCEMENT_KEY,
            {"text": response.announce_text, "room": room_phrase, "at": time.time()},
        )
    except Exception as e:  # noqa: BLE001 — the announcement still goes out
        log.warning("intercom: couldn't remember the announcement: %s", e)


# ─── Handler ──────────────────────────────────────────────────────────────


class IntercomHandler(Handler):
    name = "intercom"
    # band rationale: before voice_notes (230) so "tell the kitchen X" can't be
    #   mis-routed into the notes capture verbs.
    priority_band = 210
    display = HandlerDisplay(label="Intercom", tone="comms")
    example_phrases = (
        "tell everyone dinner's ready",
        "announce to the kitchen, dinner's ready",
    )
    requires_network = "no"
    # "announce that" with nothing to point at: "What should I announce?",
    # and the next turn's words are the announcement.
    confirmation_kinds = (WHAT_KIND, CONFIRM_KIND, TALE_KIND)
    choice_kinds = (WHAT_KIND,)

    tool_schema = {
        "name": "intercom",
        "description": (
            "Broadcast a spoken announcement to one or more rooms' Pi "
            "satellites. Use 'all' as the room to fan out to every "
            "active satellite (house-wide). Use a specific room_id "
            "(e.g. 'kitchen') to target one room."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "room": {
                    "type": "string",
                    "description": (
                        "Target room_id, or 'all' for house-wide. "
                        "Defaults to 'all' when unspecified."
                    ),
                },
                "message": {
                    "type": "string",
                    "description": "What to announce.",
                },
            },
            "required": ["message"],
        },
    }

    def __init__(self) -> None:
        self.fast_paths = [
            # "tell everyone a joke": asked first, made only on a yes. Ahead
            # of every announce path, so none can take the words "a joke".
            FastPath(_TELL_HOUSE_TALE_RE, IntercomHandler._offer_tale),
            # "In the office, tell Alex dinner is ready": the room named
            # wins (_from_room_lead).
            FastPath(_ROOM_LED, IntercomHandler._from_room_lead),
            # Try the explicit-recipient form first so its capture wins
            # when both could match (e.g. "announce in the kitchen: ...").
            FastPath(_ANNOUNCE_TO_RE, IntercomHandler._from_match),
            FastPath(_ANNOUNCE_BARE_RE, IntercomHandler._from_match),
            # "tell them / everyone / the house to …": the instruction as
            # given, ahead of _TELL_RE (which would say "to come down").
            FastPath(_TELL_TO_RE, IntercomHandler._from_instruction),
            # The house's own words for one ("tell everyone …", "let the
            # house know …", "can you make an announcement please? …"):
            # typed chat reads the message back first (_from_request).
            FastPath(_TELL_RE, IntercomHandler._from_request),
            FastPath(_LET_KNOW_RE, IntercomHandler._from_request),
            FastPath(_LET_KNOW_BARE_RE, IntercomHandler._from_request),
            FastPath(_MAKE_ANNOUNCEMENT_RE, IntercomHandler._from_request),
            # "announce something for me", "I have an announcement": asked
            # what to announce (no message group: _from_request asks).
            FastPath(_ANNOUNCE_SOMETHING_RE, IntercomHandler._from_request),
            FastPath(_TELL_SOMETHING_RE, IntercomHandler._from_request),
            FastPath(_HAVE_ANNOUNCEMENT_RE, IntercomHandler._from_request),
            FastPath(_LET_THEM_KNOW_RE, IntercomHandler._from_request),
            FastPath(_TELL_THEM_RE, IntercomHandler._from_request),
            # One room, a person or a friend house ("tell the kitchen …",
            # "let Sam know …", "tell grandma that …"): _from_target. After
            # the house's own words, so "let everyone know" stays theirs.
            FastPath(_TELL_KNOWN, IntercomHandler._from_target),
            FastPath(_LET_NAME_KNOW_RE, IntercomHandler._from_target),
            FastPath(_TELL_THAT_RE, IntercomHandler._from_target),
            FastPath(_TELL_IN_ROOM, IntercomHandler._from_target),
        ]

    async def execute(
        self, intent: Intent, ctx: Context, session: AsyncSession
    ) -> Response:
        return Response(
            text="What should I announce, and to where?",
            session_id=ctx.session_id,
            matched_handler=self.name,
        )

    async def execute_from_tool(
        self, args: dict, ctx: Context, session: AsyncSession
    ) -> Response:
        message = (args.get("message") or "").strip()
        if not message:
            return Response(
                text="What should I announce?",
                session_id=ctx.session_id,
                matched_handler=self.name,
            )
        room = args.get("room")
        # Tool-call shorthand: 'all' / 'house' / 'everyone' all mean
        # broadcast. Anything else is treated as a literal room_id.
        if room and room.lower() in {"all", "house", "everyone", "everywhere"}:
            room = None
        if _taken_back(message):
            return self._nothing_announced(ctx)
        if _pointer(message) is not None:
            return await self._announce(room, message, ctx, session)
        if room and _resolve_target_rooms(room) is None:
            # "tell the Smiths dinner's at six": no room by that name, but
            # perhaps a friend house (domovoi/handlers/friend_houses.py),
            # which reads it back and asks before sending.
            from domovoi.handlers.friend_houses import offer_to_friend

            handed = await offer_to_friend(room, message, ctx, session)
            if handed is not None:
                return handed
        return await self._announce(room, message, ctx, session)

    def _nothing_announced(self, ctx: Context) -> Response:
        """The words took themselves back ("…, never mind"): nothing is
        announced, and nothing is asked."""
        return Response(text=NOTHING_ANNOUNCED_TEXT, session_id=ctx.session_id, matched_handler=self.name)

    # ─── Fast-path adapter ────────────────────────────────────────────
    async def _from_room_lead(
        self, m: re.Match[str], ctx: Context, session: AsyncSession | None
    ) -> Response:
        """"In the office, tell Alex dinner is ready": the message path the
        rest takes (:func:`_inner_request`), in the room named first."""
        if session is not None:
            try:
                await house_names.refresh(session)
            except Exception as e:  # noqa: BLE001 — the names it had still apply
                log.warning("intercom: couldn't read the house's names: %s", type(e).__name__)
        split = _room_said(m.group(0))
        inner = _inner_request(split[1]) if split is not None else None
        if split is None or inner is None:
            # The names changed since the pattern read them: as said.
            return await self._ask_what(None, ctx, session)
        inner_m, method = inner
        return await getattr(self, method)(inner_m, ctx, session, room=split[0])

    async def _from_match(
        self, m: re.Match[str], ctx: Context, session: AsyncSession, *, room: str | None = None,
    ) -> Response:
        """"announce …", "broadcast …", "announce to the kitchen: …": by
        voice at once; typed, read back first (:meth:`_announce`). A room
        said after the verb ("announce in the office that it's working") is
        where it goes, never part of what is said (:func:`_room_in_message`)."""
        room_phrase = room or (m.groupdict().get("room") or "").strip() or None
        message = m.group("message").strip()
        if _taken_back(message):
            return self._nothing_announced(ctx)
        said = getattr(ctx, "said", None)
        if room is None and (room_phrase is None or _normalize_room_phrase(room_phrase) not in _BROADCAST_TARGETS):
            await self._refresh_names(session)
            split = _room_in_message(message if room_phrase is None else f"to {room_phrase}: {message}")
            if split is not None:
                kind, where, rest = split
                if kind == "target":
                    # "announce to Sam that dinner's ready": "tell Sam that …".
                    told = _TELL_KNOWN._re.match(f"tell {where}")
                    if told is not None:
                        return await self._from_target(told, ctx, session)
                elif kind == "room":
                    if not rest:
                        return await self._ask_what(str(where), ctx, session)
                    if _taken_back(rest):
                        return self._nothing_announced(ctx)
                    if _pointer(rest) is not None:
                        return await self._announce(str(where), rest, ctx, session)
                    return await self._to_room(str(where), _clean_message(rest, said), ctx, session)
                elif _mpd._room_ports:
                    return self._unknown_room(where if isinstance(where, str) else None, ctx)
        if room is not None:
            return await self._to_room(room, _clean_message(message, said), ctx, session)
        return await self._announce(room_phrase, message, ctx, session)

    async def _refresh_names(self, session: AsyncSession | None) -> None:
        """The house's room and people names as they are now."""
        if session is None:
            return
        try:
            await house_names.refresh(session)
        except Exception as e:  # noqa: BLE001 — the names it had still apply
            log.warning("intercom: couldn't read the house's names: %s", type(e).__name__)

    def _unknown_room(self, place: str | None, ctx: Context) -> Response:
        """A room said that the house doesn't have: said so, and nothing is
        announced (never every room instead)."""
        name = house_names.fold(place or "")
        kind = "a room or friend house" if _friend_houses_on() else "a room"
        where = f"{kind} called {name}" if name else "which room you mean"
        return Response(
            text=f"I don't know {where}, so I didn't announce anything.",
            session_id=ctx.session_id, matched_handler=self.name,
        )

    async def _from_request(
        self, m: re.Match[str], ctx: Context, session: AsyncSession, *, room: str | None = None,
    ) -> Response:
        """"Tell everyone …", "let the house know …", "make an announcement
        …": by voice, announced at once, as "announce …" is; typed, read
        back first ("Here's the announcement: X. Should I send it to every
        room?", then a yes), since these
        are also everyday prose. With nothing to say ("can you make an
        announcement please"): "What should I announce?". A pointer ("tell
        everyone that") repeats, as for "announce that"."""
        room_phrase = (m.groupdict().get("room") or "").strip() or None
        message = _match_message(m)
        if _taken_back(message):
            return self._nothing_announced(ctx)
        if room is None and m.re in (_LET_THEM_KNOW_RE, _TELL_THEM_RE):
            # "Is Sam home?" … "let them know dinner's ready": Sam (1.6.0).
            told = await self._to_referent(message, False, ctx, session)
            if told is not None:
                return told
        # Words for the listeners ("tell everyone that they should come
        # down"), unless only an announcement was asked for.
        addressed = m.re is not _MAKE_ANNOUNCEMENT_RE
        if room is None and message is not None:
            # "tell everyone in the kitchen dinner's ready": that room.
            split = _room_said(message)
            if split is not None:
                room, message = split[0], split[1] or None
        if room is not None:
            if message is None:
                return await self._ask_what(room, ctx, session)
            if _pointer(message) is not None:
                return await self._announce(room, message, ctx, session)
            return await self._to_room(
                room, _clean_message(message, getattr(ctx, "said", None), addressed=addressed), ctx, session)
        if message is None:
            return await self._ask_what(room_phrase, ctx, session)
        if _pointer(message) is not None:
            return await self._announce(room_phrase, message, ctx, session)
        if getattr(ctx, "trigger", None) == "typed" and session is not None and ctx.session_id is not None:
            cleaned = _clean_message(message, getattr(ctx, "said", None), addressed=addressed)
            if cleaned:
                return await self._read_back(room_phrase, cleaned, ctx, session)
        return await self._announce(room_phrase, message, ctx, session, addressed=addressed)

    async def _from_instruction(
        self, m: re.Match[str], ctx: Context, session: AsyncSession | None, *, room: str | None = None,
    ) -> Response:
        """"Tell them to come down": every room hears the instruction as
        given (:func:`_instruction`), by voice at once; typed, read back
        first ("Here's the announcement: Come down. Should I send it to every
        room?"). ``room``: the room named first ("in the den, tell them to
        …")."""
        if _taken_back(m.group("message")):
            return self._nothing_announced(ctx)
        if room is None and m.string.startswith("tell them "):
            # "Is Sam home?" … "tell them to come down": "Sam, come down".
            told = await self._to_referent(m.group("message"), True, ctx, session)
            if told is not None:
                return told
        line = _instruction(m.group("message"), getattr(ctx, "said", None), await _speaker_name(ctx, session))
        if line is None:
            return await self._ask_what(room, ctx, session)
        if room is not None:
            return await self._to_room(room, line, ctx, session)
        if getattr(ctx, "trigger", None) == "typed" and session is not None and ctx.session_id is not None:
            return await self._read_back(None, line, ctx, session)
        response = self._build_response(None, line, ctx)
        await _remember_announcement(response, None, ctx, session)
        return response

    async def _to_referent(
        self, message: str | None, is_to: bool, ctx: Context, session: AsyncSession | None,
    ) -> Response | None:
        """"Let them know …" / "tell them …" / "tell them to …" right after
        a question about someone ("is Sam home?"): the message for that
        person, as "let Sam know …" sends it (:meth:`_to_person`). None
        when no recent question named a person of the household
        (handlers/shared/person_referent.py), when there is nothing to
        say yet, or when the words name a room ("let them know in the
        kitchen …"): then "them" is everyone, as before."""
        if session is None or not message or _pointer(message) is not None:
            return None
        if _room_said(message) is not None:
            return None
        from domovoi.handlers.shared.person_referent import recent_person

        who = await recent_person(ctx, session)
        if who is None:
            return None
        said = getattr(ctx, "said", None)
        cleaned = _clean_message(message, said, addressed=True)
        if not cleaned:
            return None
        # Said back as the household stores the name ("Sam", for "is sam home").
        person = _person_as_said(who.said, who.stored)
        return await self._to_person(who.person_id, person, _addressed(person, cleaned, is_to), ctx, session)

    async def _from_target(
        self, m: re.Match[str], ctx: Context, session: AsyncSession | None, *, room: str | None = None,
    ) -> Response:
        """"Tell the kitchen …", "let Sam know …", "tell grandma that …":
        a friend house, a room, a person of the household, or no one Domovoi
        can reach (see the note above ``_KnownTarget``). Never declined: a
        message for someone is never the model's to answer. ``room``: a
        room named in the sentence ("in the office, tell Alex …", or "tell
        Alex in the office …"), which wins (:meth:`_for_someone_in`)."""
        groups = m.groupdict()
        if "rest" in groups:
            known = house_names.split_known(groups["rest"])
            target = known.said if known is not None else ""
            raw_message = known.rest if known is not None else ""
        else:
            target = (groups.get("target") or "").strip()
            raw_message = groups.get("message") or ""
        # Speech-to-text often ends a name's abbreviation with its own dot
        # ("Tell Joe Jr. Dinner's ready"): punctuation straight after the
        # name isn't part of the message.
        raw_message = raw_message.lstrip(" .,:;!?")
        if dictation.cancels(raw_message):
            # "tell Bassett House update your stuff, never mind": taken back.
            return Response(text=dictation.CANCELLED_SEND, session_id=ctx.session_id,
                            matched_handler=self.name)
        if room is None:
            split = _room_said(raw_message)
            if split is not None:
                room, raw_message = split
        lead = _MESSAGE_LEAD_RE.match(raw_message)
        is_to = bool(lead and lead.group("to"))
        message: str | None = raw_message[lead.end():].strip() if lead else raw_message.strip()
        if not message or _PLEASE_ONLY_RE.match(message) or _ABOUT_RE.match(message) \
                or _pointer(message) is not None:
            message = None
        said = getattr(ctx, "said", None)
        name = _recase(target, said)
        # A message for someone: "tell Sam that they left their keys" is
        # "Sam, you left your keys".
        cleaned = _clean_message(message, said, addressed=True) if message else None
        if room is not None:
            return await self._for_someone_in(room, target, name, cleaned, is_to, ctx, session)

        # 1. A friend house: its message, read back before it is sent.
        if _friend_houses_on() and session is not None:
            from domovoi.handlers.friend_houses import offer_to_friend

            try:
                handed = await offer_to_friend(target, cleaned or "", ctx, session)
            except Exception as e:  # noqa: BLE001 — then it is no friend we can reach
                log.warning("intercom: couldn't check the friend houses: %s", type(e).__name__)
                handed = None
            if handed is not None:
                return handed
        # 2-3. A room, or a person of the household, by the names read now.
        if session is not None:
            try:
                await house_names.refresh(session)
            except Exception as e:  # noqa: BLE001 — the names it had still apply
                log.warning("intercom: couldn't read the house's names: %s", type(e).__name__)
        found = house_names.split_known(target)
        if found is not None and not found.rest and found.kind == "room":
            return await self._to_room(found.key, cleaned, ctx, session)
        if found is not None and not found.rest and found.kind == "person":
            pid, stored = found.key
            person = _person_as_said(name, stored)
            return await self._to_person(pid, person, _addressed(person, cleaned, is_to), ctx, session)
        # 4. No one the house can reach.
        return Response(
            text=cant_message(name or target, friend_houses=_friend_houses_on()),
            session_id=ctx.session_id, matched_handler=self.name,
        )

    async def _for_someone_in(
        self, room: str, target: str, name: str, message: str | None, is_to: bool, ctx: Context,
        session: AsyncSession | None,
    ) -> Response:
        """A message for ``target`` in the room the speaker named: there,
        whoever they are and wherever they were last heard ("In the office,
        tell Alex dinner is ready": "Alex, dinner is ready" in the office).
        A room named as the target ("in the den, tell the kitchen …") is
        that room; a friend house is never one (no room reaches it); the
        everyone words ("in the kitchen, tell them …") are the room's."""
        if session is not None:
            try:
                await house_names.refresh(session)
            except Exception as e:  # noqa: BLE001 — the names it had still apply
                log.warning("intercom: couldn't read the house's names: %s", type(e).__name__)
        found = house_names.split_known(target)
        if found is not None and not found.rest and found.kind == "room":
            return await self._to_room(found.key, message, ctx, session)
        if found is not None and not found.rest and found.kind == "person":
            person = _person_as_said(name, found.key[1])
        else:
            person = _person_as_said(name, name or target)
        return await self._to_room(room, _addressed(person, message, is_to), ctx, session)

    # ─── "Tell everyone a joke" ───────────────────────────────────────
    def _cant_make_one(self, kind: str, ctx: Context) -> Response:
        """No joke can be made (AI off, or the model gave none): the house's
        AI-off answer for one when it has it, else the plain line."""
        from domovoi import ai_features

        line = None
        if ai_features.turned_off():
            line = ai_features.off_request_line(
                f"tell me {kind}", admin=bool(getattr(ctx, "proven_admin", False)))
        return Response(text=line or CANT_MAKE_ONE_TEXT, session_id=ctx.session_id,
                        matched_handler=self.name)

    async def _offer_tale(
        self, m: re.Match[str], ctx: Context, session: AsyncSession | None
    ) -> Response:
        """"Tell everyone a joke": "I'll say a joke in every room. Should I go
        ahead?", parked for a yes (voice, typed and away alike; a voice turn
        adds "Say yes or no.", domovoi/asking.py)."""
        from domovoi import ai_features

        kind = m.group("kind")
        about = _recase(m.group("about") or "", getattr(ctx, "said", None)) or None
        if ai_features.turned_off() or session is None or ctx.session_id is None or not ctx.answerable:
            return self._cant_make_one(kind, ctx)
        from domovoi.confirmations import request_confirmation

        asked = asking.ask(ctx, f"I'll say {_tale_words(kind, about)} in every room. Should I go ahead?")
        await request_confirmation(
            session, ctx.session_id, kind=TALE_KIND, handler=self.name, prompt=asked,
            # "tale", not "kind": the parked payload's own "kind" is the
            # question's (core.intercom_tale) and would overwrite it.
            data={"tale": kind, "about": about, "expires_at": time.time() + TALE_TTL_SEC},
        )
        return Response(text=asked, session_id=ctx.session_id, matched_handler=self.name,
                        expect_followup=True)

    async def _make_tale(self, data: dict, ctx: Context, session: AsyncSession | None) -> Response:
        """The yes: the joke made as "tell me a joke" is (the Q&A model),
        capped, with every wake phrase taken out, then said in every room."""
        from domovoi import ai_features
        from domovoi.clients.ollama import get_ollama_client
        from domovoi.friend_houses import messages

        kind = str(data.get("tale") or "a joke")
        about = data.get("about") if isinstance(data.get("about"), str) else None
        # A model on another computer speaks only to the room that asked:
        # it doesn't write what every room hears.
        if ai_features.turned_off():
            return self._cant_make_one(kind, ctx)
        waiting = await asyncio.to_thread(model_place.waiting_line, "qa")
        if waiting is not None:
            return Response(text=waiting, session_id=ctx.session_id, matched_handler=self.name,
                            own_words=True)      # a fixed line naming the assistant
        if model_place.is_remote("qa"):
            return self._cant_make_one(kind, ctx)
        try:
            qa = await get_ollama_client().qa_with_uncertainty(f"tell me {_tale_words(kind, about)}")
            made = "" if getattr(qa, "unreachable", False) else (qa.answer or "")
        except Exception as e:  # noqa: BLE001 — then there is none to say
            log.warning("intercom: couldn't make %s: %s", kind, type(e).__name__)
            made = ""
        text_ = cap_tale(made)
        if text_:
            try:
                text_ = messages.speakable(text_, await messages.wake_phrases())
            except Exception as e:  # noqa: BLE001 — never said unfiltered
                log.warning("intercom: couldn't filter the wake phrases: %s", type(e).__name__)
                text_ = ""
        if not text_.strip():
            return self._cant_make_one(kind, ctx)
        response = self._build_response(None, text_.strip(), ctx)
        await _remember_announcement(response, None, ctx, session)
        return response

    async def _to_room(
        self, room_id: str, message: str | None, ctx: Context, session: AsyncSession | None,
    ) -> Response:
        """One room: announced there (typed: read back first); with nothing
        to say, "What should I announce?" for that room."""
        if _resolve_target_rooms(room_id) is None and _mpd._room_ports:
            return Response(
                text=f"The {house_names.room_name(room_id)} has no speaker connected, so I can't announce there.",
                session_id=ctx.session_id, matched_handler=self.name,
            )
        if not _room_connected(ctx, room_id):
            return await self._room_offline(room_id, message, ctx, session)
        if message is None:
            return await self._ask_what(room_id, ctx, session)
        if getattr(ctx, "trigger", None) == "typed" and session is not None and ctx.session_id is not None:
            return await self._read_back(room_id, message, ctx, session)
        response = self._build_response(room_id, message, ctx)
        await _remember_announcement(response, room_id, ctx, session)
        return response

    async def _offer_every_room(
        self, lead: str, question: str, message: str | None, ctx: Context, session: AsyncSession | None,
    ) -> Response:
        """``lead`` (the room isn't connected), then ``question``, the offer
        to tell every room instead, parked as a yes/no (yes broadcasts it,
        no is "Okay, I won't announce anything."). With nothing to say yet:
        "What should I announce?" for every room. Never an announcement into
        a room no one can hear (N22)."""
        if message is None:
            return await self._ask_what(None, ctx, session, lead=f"{lead} I'd announce it to every room.")
        if session is None or ctx.session_id is None or not ctx.answerable:
            return Response(
                text=f"{lead} To tell every room, say “announce” and the message.",
                session_id=ctx.session_id, matched_handler=self.name,
            )
        return await self._read_back(None, message, ctx, session, text=f"{lead} {question}")

    async def _room_offline(
        self, room_id: str, message: str | None, ctx: Context, session: AsyncSession | None,
    ) -> Response:
        """A named room whose satellite isn't connected (N22)."""
        return await self._offer_every_room(
            f"The {house_names.room_name(room_id)} isn't connected right now.",
            "Should I announce it to every room instead?", message, ctx, session)

    async def _person_offline(
        self, person: str, message: str | None, ctx: Context, session: AsyncSession | None,
    ) -> Response:
        """A person last heard in a room whose satellite is offline now
        (N22): which room is never said."""
        return await self._offer_every_room(
            f"I can't reach {person} right now.", "Should I announce it to every room?",
            message, ctx, session)

    async def _to_person(
        self, person_id: int, person: str, message: str | None, ctx: Context,
        session: AsyncSession | None,
    ) -> Response:
        """A person of the household: announced in the room they were last
        heard in. Not known: an offer to announce it to every room (a yes
        broadcasts it).

        Privacy (Core, 2026-11-28): where someone is is never said to
        whoever asks, at home or from away. The room is chosen here and
        kept in the parked question's data; every reply and read-back names
        the person only ("Announcing to Sam.", "… Should I send it to Sam?"), and
        the announcement isn't remembered for "announce that" (its repeat
        would name the room)."""
        room: str | None = None
        if session is not None:
            try:
                room = await house_names.last_heard_room(session, person_id)
            except Exception as e:  # noqa: BLE001 — then where they are isn't known
                log.warning("intercom: couldn't read where someone was heard: %s", type(e).__name__)
        if room is not None:
            if not _room_connected(ctx, room):
                # Heard there lately, but its satellite is offline now (N22).
                return await self._person_offline(person, message, ctx, session)
            if message is None:
                return await self._ask_what(room, ctx, session, person=person)
            if getattr(ctx, "trigger", None) == "typed" and session is not None and ctx.session_id is not None:
                return await self._read_back(room, message, ctx, session, person=person)
            return self._to_person_now(room, message, person, ctx)
        unknown = f"I don't know which room {person} is in."
        if message is None:
            return await self._ask_what(
                None, ctx, session, lead=f"{unknown} I'd announce it to every room.")
        if session is None or ctx.session_id is None or not ctx.answerable:
            return Response(
                text=f"{unknown} To tell every room, say “announce” and the message.",
                session_id=ctx.session_id, matched_handler=self.name,
            )
        ask = (f"{_announcement_line(message)} Should I send it to every room?" if asking.typed(ctx)
               else "Should I announce it to every room?")
        return await self._read_back(None, message, ctx, session, text=f"{unknown} {ask}")

    def _to_person_now(self, room: str, message: str, person: str, ctx: Context) -> Response:
        """Announced in ``room`` for ``person``; the reply names the person,
        never the room (see :meth:`_to_person`). The caller has checked the
        room is connected (:meth:`_deliver_parked`)."""
        response = self._build_response(room, message, ctx)
        if response.announce_to_rooms:
            busy = any(_room_on_call(ctx, r) for r in response.announce_to_rooms)
            response.text = (f"{person} is busy right now. I'll say it afterwards." if busy
                             else f"Announcing to {person}.")
        elif not response.text.startswith("This speaker"):
            # The room went away since it was chosen ("I don't know which
            # room you mean by 'office'" would name it).
            response.text = f"I can't reach {person} right now."
        return response

    async def _announce(
        self, room_phrase: str | None, message: str, ctx: Context, session: AsyncSession | None,
        *, addressed: bool = False,
    ) -> Response:
        """Announce ``message`` (cleaned: see "What to announce"), or, when
        it only points at something said before ("announce that", "announce
        it to the rooms"), that again: never the pointer's words.
        ``addressed``: see :func:`_clean_message`."""
        pointer = _pointer(message)
        if pointer is not None:
            last = await _what_to_repeat(ctx, session)
            if last is None:
                return await self._ask_what(room_phrase or pointer.group("room"), ctx, session)
            message = last["text"]
            room_phrase = (pointer.group("room") or "").strip() or room_phrase or last.get("room")
        else:
            message = _clean_message(message, getattr(ctx, "said", None), addressed=addressed)
        if message and getattr(ctx, "trigger", None) == "typed" and session is not None and ctx.session_id is not None:
            # Typed (the dashboard, the phone's chat, away chat): every
            # announcement is read back first, "announce …" too (owner,
            # 2026-11-29: "can you announce that im omw home please?" from
            # away was broadcast at once). A yes announces it.
            if room_phrase and _mpd._room_ports and _resolve_target_rooms(room_phrase) is None:
                return self._build_response(room_phrase, message, ctx)   # "I don't know which room …"
            return await self._read_back(room_phrase, message, ctx, session)
        response = self._build_response(room_phrase, message, ctx)
        await _remember_announcement(response, room_phrase, ctx, session)
        return response

    async def _ask_what(
        self, room_phrase: str | None, ctx: Context, session: AsyncSession | None, *, lead: str = "",
        person: str | None = None,
    ) -> Response:
        """ "What should I announce?", its reply parked as a choice;
        ``lead`` said before it; ``person``: who it is for (the reply then
        names them, never the room)."""
        asked = False
        if session is not None and ctx.session_id is not None and ctx.answerable:
            from domovoi.confirmations import request_confirmation

            await request_confirmation(
                session, ctx.session_id, kind=WHAT_KIND, handler=self.name,
                data={"room": (room_phrase or "").strip() or None, "person": person,
                      "expires_at": time.time() + WHAT_TTL_SEC},
                prompt=WHAT_TO_ANNOUNCE_TEXT,
            )
            asked = True
        return Response(
            text=f"{lead} {WHAT_TO_ANNOUNCE_TEXT}".strip(), session_id=ctx.session_id,
            matched_handler=self.name, expect_followup=asked,
        )

    async def handle_confirmation(self, kind, data, affirmative, ctx, session) -> Response:
        """A yes or no: to the read-back ("… Should I send it to every room?"),
        yes announces it; to "What should I announce?" (the router hands a
        choice's reply to :meth:`handle_choice_reply` first), yes asks again,
        since a yes is not what to announce. No, or a question gone stale,
        is nothing."""
        room = data.get("room") if isinstance(data.get("room"), str) else None
        fresh = float(data.get("expires_at") or 0) >= time.time()
        if kind == TALE_KIND:
            if not affirmative or not fresh:
                return Response(text=OKAY_TEXT, session_id=ctx.session_id, matched_handler=self.name)
            return await self._make_tale(data, ctx, session)
        if not affirmative or not fresh:
            return Response(text=NOTHING_ANNOUNCED_TEXT, session_id=ctx.session_id, matched_handler=self.name)
        if kind == CONFIRM_KIND:
            message = str(data.get("text") or "").strip()
            if not message:
                return Response(text=NOTHING_ANNOUNCED_TEXT, session_id=ctx.session_id, matched_handler=self.name)
            person = data.get("person") if isinstance(data.get("person"), str) else None
            offline = await self._offline_offer(room, person, message, ctx, session)
            if offline is not None:
                return offline
            if person and room:
                return self._to_person_now(room, message, person, ctx)
            response = self._build_response(room, message, ctx)
            await _remember_announcement(response, room, ctx, session)
            return response
        return await self._ask_what(room, ctx, session)

    async def _offline_offer(
        self, room: str | None, person: str | None, message: str, ctx: Context, session: AsyncSession | None,
    ) -> Response | None:
        """At the yes (or the words after "What should I announce?"): a single
        room gone offline since it was chosen gets the offer to tell every
        room (N22), never an announcement no one hears. None: go ahead (a
        broadcast, or a room still connected)."""
        if room is None or _normalize_room_phrase(room) in _BROADCAST_TARGETS:
            return None
        targets = _resolve_target_rooms(room)
        if not targets or len(targets) != 1 or _room_connected(ctx, targets[0]):
            return None
        if person:
            return await self._person_offline(person, message, ctx, session)
        return await self._room_offline(targets[0], message, ctx, session)

    async def _read_back(
        self, room: str | None, message: str, ctx: Context, session: AsyncSession, *,
        text: str | None = None, person: str | None = None,
    ) -> Response:
        """Typed chat: "Here's the announcement: X. Should I send it to every
        room?" (or "to the kitchen", or "to Sam": a person's room is never
        said), parked for a yes, before what was typed is broadcast: the
        words first, the question last (domovoi/asking.py). ``text``: the
        question asked instead (an offer, :meth:`_to_person`)."""
        from domovoi.confirmations import request_confirmation

        if person and room:
            where = f"to {person}"
        elif room is None or _normalize_room_phrase(room) in _BROADCAST_TARGETS:
            where = "to every room"
        else:
            where = f"to the {house_names.room_name(_normalize_room_phrase(room))}"
        await request_confirmation(
            session, ctx.session_id, kind=CONFIRM_KIND, handler=self.name,
            data={"room": room, "text": message, "person": person if room else None,
                  "expires_at": time.time() + WHAT_TTL_SEC},
            prompt="announce read-back",
        )
        return Response(
            text=asking.ask(ctx, text or f"{_announcement_line(message)} Should I send it {where}?"),
            session_id=ctx.session_id, matched_handler=self.name, expect_followup=True,
        )

    async def handle_choice_reply(self, kind, data, transcript, ctx, session) -> Response | None:
        """The reply to "What should I announce?": its words are the
        announcement ("never mind" takes it back). Another pointer, a
        command, or a question gone stale is an ordinary turn."""
        if kind != WHAT_KIND or float(data.get("expires_at") or 0) < time.time():
            return None
        said = (transcript or "").strip()
        if not said or _NEVER_MIND_RE.match(said) or asking.COMPLETE_NO_RE.match(said) \
                or dictation.cancels(said):
            return Response(text=NOTHING_ANNOUNCED_TEXT, session_id=ctx.session_id, matched_handler=self.name)
        if _pointer(said) is not None:
            return None
        raw = (getattr(ctx, "said", None) or said).strip()
        if raw.endswith("?") or _QUESTION_START_RE.match(said) or len(raw) > WHAT_MAX_CHARS:
            # A question, or a long message, is not what to announce: it is
            # an ordinary turn (the question is dropped).
            return None
        from domovoi.router import first_fast_path, strip_leading_filler

        if session is not None:
            # The names as they are now, so "In the office, tell Alex dinner
            # is ready" is the command it is, never read out word for word.
            try:
                await house_names.refresh(session)
            except Exception as e:  # noqa: BLE001 — the names it had still apply
                log.warning("intercom: couldn't read the house's names: %s", type(e).__name__)
        request = strip_leading_filler(said)
        if first_fast_path(request) is not None:
            # A command after all ("stop the music", "announce dinner is
            # ready"): routed as one, never read out.
            return None
        # "Hi everyone, dinner's ready" is announced with its greeting: one
        # is filler before a command, never before what is to be said.
        message = _clean_message(said if _GREETING_RE.match(said) else request, getattr(ctx, "said", None))
        if not message:
            return None
        room = data.get("room") if isinstance(data.get("room"), str) else None
        person = data.get("person") if isinstance(data.get("person"), str) and room else None
        if person:
            message = f"{person}, {message}"
        offline = await self._offline_offer(room, person, message, ctx, session)
        if offline is not None:
            return offline
        if getattr(ctx, "trigger", None) == "typed" and session is not None and ctx.session_id is not None:
            return await self._read_back(room, message, ctx, session, person=person)
        if person:
            return self._to_person_now(room, message, person, ctx)
        response = self._build_response(room, message, ctx)
        await _remember_announcement(response, room, ctx, session)
        return response

    # ─── Response construction ────────────────────────────────────────
    def _build_response(
        self, room_phrase: str | None, message: str, ctx: Context
    ) -> Response:
        if not message:
            return Response(
                text="I didn't catch what to announce.",
                session_id=ctx.session_id,
                matched_handler=self.name,
            )
        if not room_may_reach_other_rooms(ctx.app, ctx.room_id):
            # CORE-11: a satellite accepted WITHOUT a pairing token (strict
            # pairing off) is whatever LAN device named itself this room;
            # it does not get to speak in the others.
            log.warning(
                "intercom: refused for room=%s — connected without a pairing "
                "token", ctx.room_id,
            )
            return Response(
                text=(
                    "This speaker isn't paired with the house, so it can't "
                    "make announcements in other rooms."
                ),
                session_id=ctx.session_id,
                matched_handler=self.name,
            )

        targets = _resolve_target_rooms(room_phrase)
        if targets is None:
            if not _mpd._room_ports:
                return Response(
                    text="No rooms are connected yet, so there's nobody to tell.",
                    session_id=ctx.session_id,
                    matched_handler=self.name,
                )
            # Friend Houses on: the name may have been meant as one (a
            # speech engine's spelling no friend house sounds like).
            unknown = (f"I don't know a room or friend house called {house_names.fold(room_phrase or '')}."
                       if _friend_houses_on() and house_names.fold(room_phrase or "")
                       else f"I don't know which room you mean by {room_phrase!r}.")
            return Response(
                text=unknown,
                session_id=ctx.session_id,
                matched_handler=self.name,
            )

        # Pretty confirmation text for the requesting Pi. We exclude the
        # requester from the fan-out list (streaming layer handles that)
        # so the requester only hears the confirmation, not the announcement
        # back to itself. Counting recipients in the confirmation text uses
        # the raw target list — "broadcasting to the house" still says
        # "house" even if the requester is one of the rooms.
        if room_phrase is None or len(targets) == len(_mpd._room_ports):
            confirmation = "Broadcasting to the house."
        elif len(targets) == 1:
            confirmation = f"Announcing in the {house_names.room_name(targets[0])}."
        else:
            confirmation = f"Announcing in {len(targets)} rooms."

        busy = [t for t in targets if t != ctx.room_id and _room_on_call(ctx, t)]
        if busy and len(targets) == 1:
            confirmation = (f"The {house_names.room_name(targets[0])} is busy right now. "
                            "I'll say it there afterwards.")
        elif busy:
            confirmation += " A busy room will hear it afterwards."

        return Response(
            text=confirmation,
            session_id=ctx.session_id,
            matched_handler=self.name,
            announce_to_rooms=targets,
            announce_text=message,
        )
