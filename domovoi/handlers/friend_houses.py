"""FriendHousesHandler: messages to and from friend houses, by voice.

Friend Houses ("serverless messaging and friend system between households",
domovoi/friend_houses/). Owner decision 18: voice commands for what the
house already does with its friends.

* **Send:** "message the Smiths dinner's at six", "send a message to the
  Smiths saying see you soon", "send the Smiths a message saying …",
  "text the Smiths …", "let the Smiths know that …", "ask the Smiths …".
  The last four take a turn only when the name IS a friend house (a
  pattern that knows the friends' names, :class:`_FriendLed`), so "ask
  Google …" and "let me know …" never stop here. Domovoi reads it back and sends only on
  "yes" (a message can't be unsent). "Tell the Smiths …" works too, through
  the router: it is intercom's shape (its "tell <a name the house knows>"
  and "let X know" fast paths, and its tool), and intercom hands a target
  that is a friend house to :func:`offer_to_friend` first. There is no "tell"
  fast path here on purpose: a pattern that matched every "tell X …" would
  change how every such turn is planned (router.plan_route), not just ours.
* **Check:** "any messages?", "do we have any new messages from friends?"
  says how many are unread, and from whom. Never the text.
* **Did it send:** "did my message send?", "was my message to the Smiths
  delivered?" says whether the newest message this house sent went:
  delivered (the friend acknowledged it), still waiting, or not delivered.
* **Read:** "read my messages", "read the messages from the Smiths" reads
  the unread ones aloud, oldest first, and marks them read. Only on
  request, whatever a friend's alert level: anyone in the room hears them.
  Each is read as the inbox's alerts are (messages.safe_to_say): every wake
  phrase the house answers to taken out, capped, control characters gone.

One inbox for the whole house (owner decision 16). The text of a friend's
message is spoken only; it never reaches a language model (finding 6), and
this handler offers the router no tool for it.

Names: the household's own name for each friend (what the dashboard shows),
said with or without "the" or "'s house". A "message X …" whose X isn't a
friend is declined, so the turn routes on as if this handler weren't here.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from domovoi import asking, off_answers
from domovoi.confirmations import request_confirmation
from domovoi.handlers.base import FastPath, Handler, HandlerDisplay
from domovoi.handlers.shared import dictation
from domovoi.models import Context, Intent, Response

log = logging.getLogger(__name__)

SEND_KIND = "core.friend_houses_send"
#: "What should I tell the Smiths?" waiting for the message: the next turn
#: is its words (owner's house, 2026-12-03: the mic didn't reopen and the
#: answer was lost).
BODY_KIND = "core.friend_houses_body"
CONFIRM_TTL_SEC = 120.0
READ_MAX = 5

_MESSAGE_RE = re.compile(
    r"^(?:send (?:a )?(?:message|note) to|message|send a message for) (?P<rest>.+)$"
)
_CHECK_RE = re.compile(
    r"^(?:(?:do|did) (?:i|we) (?:have|get) |are there |have (?:i|we) got |is there )?"
    r"any (?:new )?(?:friend (?:house )?)?messages?(?: from (?:my |our )?friends?)?$"
    r"|^check (?:my |our |the )?(?:friend (?:house )?)?messages$"
)
_READ_RE = re.compile(
    r"^read (?:me )?(?:my |our |the |any |new )*(?:friend (?:house )?)?messages?"
    r"(?: from (?P<name>.+))?$"
)
_STATUS_RE = re.compile(
    r"^(?:did|has|have|was|is) (?:my|our|the) (?:last |latest )?(?:friend (?:house )?)?"
    r"(?:message|note)(?: to (?P<name>.+?))?"
    r" (?:send|sent|go|go through|gone|gone through|get sent|get delivered|been sent|been delivered"
    r"|delivered|arrive|arrived|get there)$"
)
# "Send my friend a message", "message a friend", "send a message to my
# friend's house": a friend, but no friend house named (M8, cases 7.20 and
# 7.21). Answered here, never by the model: Friend Houses off, no friend
# house added yet (who adds one, and where), or which one. Before
# _MESSAGE_RE, which would take "send a message to my friend" and decline.
_FRIEND = r"(?:my|a|our|one of (?:my|our)) friends?(?:'s|s')?(?: house)?"
_TO_A_FRIEND_RE = re.compile(
    r"^(?:"
    rf"send {_FRIEND} (?:a |an )?(?:message|note)"
    rf"|send (?:a |an )?(?:message|note) to {_FRIEND}"
    rf"|(?:message|text) {_FRIEND}"
    r")(?:,?\s+(?P<body>(?:saying|that|to say)\b.*))?\Z"
)
_LEAD_IN_RE = re.compile(r"^[\s,:;-]*(?:(?:(?:saying|to say|and say)(?:,?\s+that)?|that)\b[\s,:;]*)?")
# What may stand between the name and the message: a comma, a colon, or the
# full stop a speech engine puts after the name ("Send a message to Bassett
# House. Update your …").
_SEPARATOR_RE = re.compile(r"^[\s,:;.!?…\-–—]*")
# The answer to "What should I tell the Smiths?" (BODY_KIND): a bare no or
# "never mind" sends nothing; "tell them that …", "say …" open the message.
_NEVER_MIND_RE = re.compile(rf"(?:{asking.COMPLETE_NO_RE.pattern})|^(?:never ?mind|nvm|nothing|cancel|forget it)\Z")
_BODY_LEAD_RE = re.compile(r"^(?:tell them|say|just say|saying)\b,?\s*(?:that\b,?\s*)?")
# How long the friend names the patterns below know are trusted before a
# turn asks for them again (in the background; the turn uses what it has).
NAMES_TTL_SEC = 60.0
_NAMES: dict[str, Any] = {"forms": frozenset(), "at": float("-inf"), "task": None}


def _fold(name: str) -> str:
    n = re.sub(r"[^a-z0-9' ]+", " ", (name or "").lower())
    n = re.sub(r"'s\b", "s", n).replace("'", "")
    n = re.sub(r"\b(?:house|home|family)$", "", " ".join(n.split())).strip()
    return re.sub(r"^the ", "", n).strip()


def spoken_forms(name: str) -> set[str]:
    """How a friend's name may be said: "The Smiths" answers to "the
    smiths", "smiths", "the smiths house", "the smiths' house"."""
    cores = {_fold(name)}
    if re.search(r"'s\b", name or ""):
        cores.add(_fold(re.sub(r"'s\b.*$", "", name)))  # "Nana's House" is also "Nana"
    # The family: "Bassett House" is also "the Bassetts".
    cores |= {f"{c}s" for c in cores if c and not c.endswith("s")}
    out: set[str] = set()
    for core in filter(None, cores):
        out |= {core, f"the {core}"}
        for base in (core, f"the {core}"):
            out |= {f"{base} house", f"{base}s house", f"{base} family", f"{base} home"}
    return out


def _starts_with(said: str, form: str) -> bool:
    """``said`` starts with ``form`` as whole words: what follows is the
    end, a space, or the comma, colon or full stop a speech engine puts
    after a name ("Bassett House, saying …")."""
    return said.startswith(form) and (len(said) == len(form) or said[len(form)] in " ,:;.!?")


def split_friend(rest: str, friends: list[Any], *, by_sound: bool = True) -> tuple[Any, str] | None:
    """The friend ``rest`` starts with (longest name wins) and what follows.
    A name spelled as the household spells it wins first; then (``by_sound``)
    one that sounds like it (:func:`_split_by_sound`)."""
    said = " ".join((rest or "").lower().replace("'", "").split())
    best: tuple[int, Any, str] | None = None
    for f in friends:
        for form in spoken_forms(f.local_name):
            form = form.replace("'", "")
            if _starts_with(said, form):
                if best is None or len(form) > best[0]:
                    best = (len(form), f, _after_name(rest, form) if said != form else "")
    if best is None:
        return _split_by_sound(rest, friends) if by_sound else None
    return best[1], _body(best[2])


# ─── A name as a speech engine spells it ──────────────────────────────────
#
# The speech engine writes what it hears: "Basset House" for the friend
# house "Bassett House", "Smyth" for "Smith" (owner's house, 2026-12-03:
# "Send a message to Basset House saying …" went to the intercom, which
# knew no such room). So a name the household's spelling doesn't match is
# compared by how it sounds: doubled letters as one, y as i, ph as f, ck as
# k, z as s, and a trailing s off each word (:func:`sound_key`). Failing
# that, one letter off (a name of five letters or more) still counts, but
# only when exactly one friend house is that close. Neither ever takes a
# room's or a person's name: a name the house knows as one stays theirs
# (:func:`_names_someone_here`).

#: The fewest letters a name's sound key has before one letter off counts.
NEAR_MIN_LEN = 5
#: The most words read as a name.
_NAME_MAX_WORDS = 6
_TRAILING_PUNCT = ",:;.!?…"


def _sound_word(word: str) -> str:
    w = re.sub(r"[^a-z0-9]", "", (word or "").lower())
    w = w.replace("ph", "f").replace("ck", "k").replace("y", "i").replace("z", "s")
    w = re.sub(r"(.)\1+", r"\1", w)
    if len(w) > 3 and w.endswith("s"):
        w = w[:-1]
    return w


def sound_key(phrase: str) -> str:
    """How a name sounds, near enough: "Basset House", "the Bassetts'
    house" and "Bassett House" all read "baset house"."""
    words = [w for w in (_sound_word(x) for x in (phrase or "").replace("’", "'").split()) if w]
    if words and words[0] == "the":
        words = words[1:]
    return " ".join(words)


def _one_letter_off(a: str, b: str) -> bool:
    """``a`` and ``b`` differ by one letter changed, added or dropped."""
    if a == b or abs(len(a) - len(b)) > 1:
        return a == b
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) == 1
    short, long_ = (a, b) if len(a) < len(b) else (b, a)
    return any(long_[:i] + long_[i + 1:] == short for i in range(len(long_)))


def _names_someone_here(rest: str) -> bool:
    """Whether ``rest`` starts with a room's or a person's name the house
    knows (handlers/shared/house_names.py): such a name is never read as a
    friend house that only sounds like it."""
    from domovoi.handlers.shared import house_names

    try:
        target = house_names.split_known(rest)
    except Exception:  # noqa: BLE001 — no names known: nothing to protect
        return False
    return target is not None and target.kind in ("room", "person")


def _heads(rest: str) -> list[tuple[int, str, str]]:
    """(words, the name as said, what follows) for each way ``rest`` could
    open with a name, the longest first. A name doesn't run past a comma
    or a full stop."""
    text_ = (rest or "").strip()
    tokens = list(re.finditer(r"\S+", text_))
    out: list[tuple[int, str, str]] = []
    for n in range(min(_NAME_MAX_WORDS, len(tokens)), 0, -1):
        if any(t.group(0)[-1] in _TRAILING_PUNCT for t in tokens[: n - 1]):
            continue
        last = tokens[n - 1]
        end = last.start() + len(last.group(0).rstrip(_TRAILING_PUNCT))
        out.append((n, text_[: end], text_[end:]))
    return out


def _split_by_sound(rest: str, friends: list[Any]) -> tuple[Any, str] | None:
    """The friend ``rest`` opens with by sound, then one letter off; None
    when none does, when two do, or when it names a room or a person."""
    if not friends:
        return None
    keys = {id(f): {sound_key(form) for form in spoken_forms(f.local_name)} for f in friends}
    heads = [(n, sound_key(head), after) for n, head, after in _heads(rest)]
    found: tuple[Any, str] | None = None
    for close in (lambda k, ks: k in ks,
                  lambda k, ks: len(k) >= NEAR_MIN_LEN and any(
                      len(x) >= NEAR_MIN_LEN and x[0] == k[0] and _one_letter_off(k, x) for x in ks)):
        for _n, key, after in heads:
            if not key:
                continue
            hits = [f for f in friends if close(key, keys[id(f)])]
            if len(hits) > 1:
                return None  # two friend houses sound alike: neither is guessed
            if hits:
                found = (hits[0], after)
                break
        if found is not None:
            break
    if found is None or _names_someone_here(rest):
        return None
    return found[0], _body(found[1])


async def match_friend(rest: str, session: AsyncSession,
                       friends: list[Any] | None = None) -> tuple[Any, str] | None:
    """:func:`split_friend` with the house's room and people names read
    fresh first, when only a sound-alike could match (so a room's name is
    never taken for a friend house's)."""
    friends = await _friends(session) if friends is None else friends
    found = split_friend(rest, friends, by_sound=False)
    if found is not None or not friends:
        return found
    from domovoi.handlers.shared import house_names

    try:
        async with session.begin_nested():
            await house_names.refresh(session)
    except Exception as e:  # noqa: BLE001 — the names it had still apply
        log.debug("Friend Houses: house names unreadable: %s", type(e).__name__)
    return _split_by_sound(rest, friends)


def _after_name(rest: str, form: str) -> str:
    """What follows ``form`` (said without apostrophes, spaces single) at the
    start of ``rest`` as it was said: "the smiths' house hello" goes on
    after "house", not one letter short of it."""
    text_ = rest.strip()
    pattern = "['’]?".join(r"\s+" if c == " " else re.escape(c) for c in form)
    m = re.match(pattern, text_, re.I)
    return text_[m.end():] if m else text_[len(form):]


def _body(text_: str) -> str:
    """The message: a leading "saying", "that", colon, comma or full stop
    off. After a full stop ("Bassett House. That was fun.") the words are a
    sentence of their own: its "that" is the message's."""
    text_ = (text_ or "").strip()
    sep = _SEPARATOR_RE.match(text_).group(0)
    text_ = text_[len(sep):]
    if not any(c in sep for c in ".!?…"):
        text_ = _LEAD_IN_RE.sub("", text_)
    return text_.strip()


async def refresh_names(friends: list[Any] | None = None) -> None:
    """Remember how this house's friends may be said, for :class:`_FriendLed`."""
    if friends is None:
        from domovoi.db.session import session_scope

        async with session_scope() as s:
            friends = await _friends(s)
        return  # _friends remembered them
    _NAMES["forms"] = frozenset(form.replace("'", "") for f in friends for form in spoken_forms(f.local_name))
    _NAMES["at"] = time.monotonic()


def _refresh_names_soon() -> None:
    """A stale list of names is read again in the background."""
    if time.monotonic() - _NAMES["at"] < NAMES_TTL_SEC or not _on():
        return
    task = _NAMES.get("task")
    if task is not None and not task.done():
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    async def read() -> None:
        try:
            await refresh_names()
        except Exception as e:  # noqa: BLE001 — the names it had still apply
            log.debug("Friend Houses: friend names unreadable: %s", e)
            _NAMES["at"] = time.monotonic()

    _NAMES["task"] = loop.create_task(read(), name="friend-houses-names")


class _FriendLed:
    """An anchored pattern whose ``rest`` group must start with (``exact``:
    be) a friend house's name, as far as the names this process last read
    say. "ask …", "text …" and "let … know" are everyday words: without
    the name they would take, and then decline, every such turn, and a
    declined fast path skips every later band (router.route). Quacks like
    the ``re.Pattern`` a FastPath holds."""

    def __init__(self, regex: str, *, exact: bool = False) -> None:
        self._re = re.compile(regex)
        self.pattern = regex
        self.flags = self._re.flags
        self.groupindex = self._re.groupindex
        self.exact = exact

    def _known(self, m: re.Match[str] | None) -> re.Match[str] | None:
        if m is None:
            return None
        _refresh_names_soon()
        said = " ".join(m.group("rest").lower().replace("'", "").split())
        forms = _NAMES["forms"]
        if self.exact:
            if said in forms:
                return m
        elif any(_starts_with(said, f) for f in forms):
            return m
        # Spelled as the speech engine heard it ("text the Basset House …"):
        # a friend's name by sound, never a room's or a person's.
        sounds = {sound_key(f) for f in forms}
        heads = [sound_key(head) for _n, head, _after in _heads(m.group("rest"))]
        if self.exact:
            heads = heads[:1] if heads and heads[0] == sound_key(m.group("rest")) else []
        if any(h and h in sounds for h in heads) and not _names_someone_here(m.group("rest")):
            return m
        return None

    def match(self, string: str, *args: Any) -> re.Match[str] | None:
        return self._known(self._re.match(string, *args))

    def fullmatch(self, string: str, *args: Any) -> re.Match[str] | None:
        return self._known(self._re.fullmatch(string, *args))

    def search(self, string: str, *args: Any) -> re.Match[str] | None:
        return self._known(self._re.search(string, *args))

    def __repr__(self) -> str:
        return f"_FriendLed({self.pattern!r})"


# "send Bassett House a message saying, How now", "let the Smiths know
# that …": the name, then the message.
_SEND_NAMED_RE = _FriendLed(r"^send (?P<rest>.+?),? an? (?:message|note)\b(?P<body>.*)$", exact=True)
_LET_KNOW_RE = _FriendLed(r"^let (?P<rest>.+?),? know\b(?P<body>.*)$", exact=True)
# "text the Smiths running late", "ask the Smiths if they're coming".
_TEXT_ASK_RE = _FriendLed(r"^(?:text|ask) (?P<rest>.+)$")


async def _friends(session: AsyncSession) -> list[Any]:
    from domovoi.friend_houses import store

    friends = await store.active_friends(session)
    await refresh_names(friends)
    return friends


def _on() -> bool:
    from domovoi.config import settings

    return bool(getattr(settings, "friend_houses_enabled", False))


#: "Any messages?" while Friend Houses is off, and where it is turned on.
def _off_no_messages(*, admin: bool = False) -> str:
    """``admin``: the turn's ``Context.proven_admin`` (words only)."""
    return off_answers.with_turn_on(
        "Friend Houses isn't turned on, so there are no messages.", off_answers.FRIEND_HOUSES, admin=admin,
    )


_OFF_NO_MESSAGES = _off_no_messages()


def off_cant_send(*, admin: bool = False) -> str:
    """"Send my friend a message" while Friend Houses is off."""
    return off_answers.with_turn_on(
        "Friend Houses isn't turned on, so I can't send a message to a friend's house.",
        off_answers.FRIEND_HOUSES, admin=admin,
    )


def no_friends_yet(*, admin: bool = False) -> str:
    """Friend Houses is on, but no friend's house is added: who adds one,
    and where (the cards on Settings → Household → Friend Houses)."""
    place = off_answers.FEATURES[off_answers.FRIEND_HOUSES].place
    if admin:
        return ("No friend's house is added yet. In " + place + ": press Make on the Make a "
                "friend file card and give the file to your friend's house, or open the file "
                "they gave you on the Add a friend from their file card.")
    return f"No friend's house is added yet. An admin adds one in {place}."

#: The longest read-back ("Your message to … says: …. Should I send it?").
PROMPT_MAX = 200
#: A message taken back as it was said ("… Never mind."): nothing is sent.
CANCELLED_TEXT = dictation.CANCELLED_SEND


def read_back(name: str, body: str) -> str:
    """The message read back as its own sentence, then the question; a long
    one cut short at a word, so the question is always heard last."""
    head, tail = f"Your message to {name} says: ", " Should I send it?"
    said = " ".join(body.split())
    room = PROMPT_MAX - len(head) - len(tail) - 1
    if len(said) > room:
        said = said[:room].rsplit(" ", 1)[0].rstrip(" ,;:") + "…"
    elif not said.endswith((".", "!", "?", "…")):
        said += "."
    return head + said + tail


class FriendHousesHandler(Handler):
    name = "friend_houses"
    # band rationale: comms cluster, just before intercom (210): "message X",
    #   "send a message to X", "any messages" and "read my messages" are
    #   phrasings no other handler takes ("message X" is declined unless X is
    #   a friend house). Before documents (225, "read me the X") so "read me
    #   my messages" is ours.
    priority_band = 205
    display = HandlerDisplay(label="Friend Houses", tone="info")
    # Only phrases that land without any friend set up (test_example_phrases
    # runs on an empty house); "tell <friend> …" is in the module note.
    example_phrases = (
        "any messages",
        "read my messages",
    )
    # With a friend house called the Bassetts (test_friend_houses_voice):
    # what each send form looks like. Not in example_phrases, which run
    # on a house with no friends.
    friend_send_examples = (
        "message the Bassetts dinner's at six",
        "send a message to the Bassetts saying see you soon",
        "send Bassett House a message saying, how now, brown cow",
        "text the Bassetts running late",
        "let the Bassetts know that we're on our way",
        "ask the Bassetts if they're coming on Sunday",
    )
    requires_network = "no"  # sending queues; delivery is the outbox's job
    confirmation_kinds = (SEND_KIND, BODY_KIND)
    choice_kinds = (BODY_KIND,)
    tool_schema = {
        "name": "friend_houses",
        "description": "Messages to and from friend houses (other Domovoi homes).",
        "parameters": {"type": "object", "properties": {}},
    }

    def __init__(self) -> None:
        self.fast_paths = [
            FastPath(_CHECK_RE, FriendHousesHandler._check),
            FastPath(_READ_RE, FriendHousesHandler._read),
            FastPath(_STATUS_RE, FriendHousesHandler._status),
            FastPath(_TO_A_FRIEND_RE, FriendHousesHandler._send_to_a_friend),
            FastPath(_MESSAGE_RE, FriendHousesHandler._send),
            FastPath(_SEND_NAMED_RE, FriendHousesHandler._send_named),
            FastPath(_LET_KNOW_RE, FriendHousesHandler._send_named),
            FastPath(_TEXT_ASK_RE, FriendHousesHandler._send),
        ]

    def offers_tool(self, transcript: str) -> bool:
        return False  # friend text and friend names stay out of the model

    def _reply(self, ctx: Context, text_: str, *, ask: bool = False,
               history_text: str | None = None) -> Response:
        # A reply with a stand-in carries a friend's words or name: a chat
        # thread marks its row so the chat model gets the stand-in (R7-FH-1).
        return Response(text=text_, session_id=ctx.session_id, matched_handler=self.name,
                        expect_followup=ask, history_text=history_text,
                        outside_text=history_text is not None)

    async def execute(self, intent: Intent, ctx: Context, session: AsyncSession) -> Response:
        return self._reply(ctx, "Say \"any messages\", \"read my messages\", or \"tell\" and a "
                                "friend house's name with your message.")

    # ─── send ─────────────────────────────────────────────────────────
    async def _send(self, m: re.Match[str], ctx: Context, session: AsyncSession) -> Response | None:
        if not _on():
            return None
        found = await match_friend(m.group("rest"), session)
        if found is None:
            return None  # not a friend house: route on
        # "ask the Smiths if they're coming": a question for them, read as
        # "asking if they're coming" is (dictation.reported_speech).
        asked = m.group(0).startswith("ask ")
        return await self._ask_to_send(found[0], found[1], ctx, session, asked=asked)

    async def _send_to_a_friend(
        self, m: re.Match[str], ctx: Context, session: AsyncSession,
    ) -> Response:
        """"Send my friend a message": no friend house named."""
        if not _on():
            return self._reply(ctx, off_cant_send(admin=ctx.proven_admin))
        from sqlalchemy import text as sql_text

        count = (await session.execute(sql_text(
            "SELECT count(*) FROM friend_houses_friends WHERE state = 'active'"))).scalar()
        if not count:
            return self._reply(ctx, no_friends_yet(admin=ctx.proven_admin))
        friends = await _friends(session)
        body = _body(m.group("body") or "")
        if len(friends) == 1:
            return await self._ask_to_send(friends[0], body, ctx, session)
        from domovoi.friend_houses import messages

        phrases = await messages.wake_phrases()
        names = [messages.safe_name(f.local_name, phrases) for f in friends[:5]]
        names = [n for n in names if n]
        which = (", ".join(names[:-1]) + " or " + names[-1]) if len(names) > 1 else "".join(names)
        lead = f"Which friend house: {which}? " if which else "Which friend house? "
        return self._reply(ctx, lead + 'Say "message", the name, then your message.',
                           history_text="I asked which friend house to message.")

    async def _send_named(self, m: re.Match[str], ctx: Context, session: AsyncSession) -> Response | None:
        """The name, then the message ("send X a message saying …")."""
        if not _on():
            return None
        found = await match_friend(m.group("rest"), session)
        if found is None or found[1]:
            return None  # not (only) a friend house's name: route on
        return await self._ask_to_send(found[0], _body(m.group("body")), ctx, session)

    async def _ask_to_send(self, friend: Any, body: str, ctx: Context,
                           session: AsyncSession, *, asked: bool = False) -> Response:
        """Read the message back and park it for a yes. The words are the
        person's own (owner, 2026-11-29): a "never mind" in them takes the
        message back and nothing is sent; otherwise they keep the casing and
        closing "?" they were said or typed with, and reported speech
        ("asking them if they've updated yet") is the message it reports
        ("Have you updated yet?"), which the read-back says, so a wrong
        rewrite gets a no (domovoi/handlers/shared/dictation.py). ``asked``:
        the verb was "ask" ("ask the Smiths if …")."""
        from domovoi.friend_houses import messages

        if dictation.cancels(body):
            return self._reply(ctx, CANCELLED_TEXT,
                               history_text="The message was taken back, so I didn't send it.")
        body = dictation.as_said(body, getattr(ctx, "said", None))
        if asked and re.match(r"(?:if|whether|to)\b", body, re.I):
            body = f"asking {body}"
        body = dictation.reported_speech(body, addressed=True)
        # The friend house's name is its own words: filtered to be said,
        # and a stand-in in the chat model's history.
        name = messages.safe_name(friend.local_name, await messages.wake_phrases())
        if not body:
            return await self._ask_for_body(friend, name, ctx, session, asked=asked)
        if len(body) > 2000:
            return self._reply(ctx, "That's too long for one message. Try a shorter one.")
        if ctx.session_id is None:
            return self._reply(ctx, "I can't ask you to check it from here. Send it from the dashboard.")
        prompt = read_back(name, body)
        await request_confirmation(
            session, ctx.session_id, kind=SEND_KIND, handler=self.name, prompt=prompt,
            data={"friend_id": friend.id, "name": friend.local_name, "text": body,
                  "expires_at": time.time() + CONFIRM_TTL_SEC},
        )
        return self._reply(ctx, asking.ask(ctx, prompt), ask=True,
                           history_text=f"I asked whether to send \"{body}\" to a friend house.")

    async def _ask_for_body(self, friend: Any, name: str, ctx: Context, session: AsyncSession,
                            *, asked: bool = False) -> Response:
        """"What should I tell the Smiths?", parked so the next turn is the
        message (BODY_KIND, a choice: the whole reply comes here first). It
        is then read back and sent only on a yes, as a message said in one
        go is. No session to park it in: the person is told how to say it
        in one go."""
        question = f"What should I tell {name}?"
        if ctx.session_id is None:
            return self._reply(ctx, f"{question} Say \"message\", the name, then your message.",
                               history_text="I asked what to tell a friend house.")
        await request_confirmation(
            session, ctx.session_id, kind=BODY_KIND, handler=self.name, prompt=question,
            data={"friend_id": friend.id, "asked": bool(asked),
                  "expires_at": time.time() + CONFIRM_TTL_SEC},
        )
        # An open question: no "Say yes or no." after it.
        return self._reply(ctx, question, ask=True,
                           history_text="I asked what to tell a friend house.")

    async def handle_choice_reply(self, kind: str, data: dict, transcript: str, ctx: Context,
                                  session: AsyncSession) -> Response | None:
        """The answer to "What should I tell the Smiths?": the message. A
        "never mind" (or a bare no) asks nothing more and sends nothing; a
        bare yes asks again. Too late (the question is CONFIRM_TTL_SEC old):
        None, and the turn is routed as any other."""
        if kind != BODY_KIND:
            return None
        try:
            expired = time.time() > float(data.get("expires_at"))
        except (TypeError, ValueError):
            expired = True
        if expired or not _on():
            return None
        said = (transcript or "").strip().rstrip(".,!?").strip()
        if not said:
            return None
        if _NEVER_MIND_RE.match(said) or dictation.cancels(said):
            return self._reply(ctx, "OK, I won't send anything.")
        friend = next((f for f in await _friends(session) if str(f.id) == str(data.get("friend_id"))), None)
        if friend is None:
            return self._reply(ctx, "That friend house isn't on the list anymore, so I didn't send anything.")
        if asking.COMPLETE_YES_RE.match(said):
            from domovoi.friend_houses import messages

            name = messages.safe_name(friend.local_name, await messages.wake_phrases())
            return await self._ask_for_body(friend, name, ctx, session, asked=bool(data.get("asked")))
        return await self._ask_to_send(friend, _BODY_LEAD_RE.sub("", said), ctx, session,
                                       asked=bool(data.get("asked")))

    async def handle_confirmation(self, kind: str, data: dict, affirmative: bool, ctx: Context,
                                  session: AsyncSession) -> Response:
        if kind == BODY_KIND:
            # A bare yes or no to "What should I tell …?" (a choice the
            # router didn't know was parked, after a restart).
            return await self.handle_choice_reply(
                kind, data, "yes" if affirmative else "no", ctx, session,
            ) or self._reply(ctx, "OK, I won't send anything.")
        if not affirmative:
            return self._reply(ctx, "OK, I won't send it.")
        expires = data.get("expires_at")
        if not isinstance(expires, (int, float)) or time.time() > float(expires):
            return self._reply(ctx, "I didn't send that: it's been a while since I asked. Say it again.")
        from domovoi.friend_houses import messages

        try:
            row = await messages.send(str(data.get("friend_id")), str(data.get("text") or ""))
        except messages.MessageError as e:
            return self._reply(ctx, str(e))
        name = messages.safe_name(str(data.get("name") or ""), await messages.wake_phrases())
        # "Sent" only once the friend acknowledged it (N6): send() queues and
        # tries at once; a house that's offline keeps it in the outbox.
        if await messages.wait_delivered(int(row["id"])) == "sent":
            return self._reply(ctx, f"Sent to {name or 'them'}.",
                               history_text="I sent it to the friend house.")
        return self._reply(ctx, f"Queued for {name or 'them'}. It'll go when their house is reachable.",
                           history_text="I queued it for the friend house; it isn't delivered yet.")

    # ─── did it send ──────────────────────────────────────────────────
    async def _status(self, m: re.Match[str], ctx: Context, session: AsyncSession) -> Response | None:
        if not _on():
            return self._reply(ctx, "Friend Houses isn't turned on, so no messages were sent.")
        from domovoi.friend_houses import messages

        phrases = await messages.wake_phrases()
        named = (m.groupdict().get("name") or "").strip()
        house: bytes | None = None
        if named:
            for c in await messages.conversations():
                if any(_fold(named) == _fold(form) for form in spoken_forms(c["name"]) | {c["name"]}):
                    house = bytes.fromhex(c["house"])
                    break
            if house is None:
                found = await match_friend(named, session)
                if found is None or found[1]:
                    return None  # not a friend house: route on
                return self._reply(
                    ctx, f"You haven't sent {messages.safe_name(found[0].local_name, phrases)} any messages.",
                    history_text="I said nothing was sent to that friend house yet.")
        last = await messages.last_sent(house)
        if last is None:
            return self._reply(ctx, "You haven't sent any friend house messages.")
        name = messages.safe_name(last["name"], phrases) or "them"
        if last["state"] == "sent":
            text_ = f"Yes. Your last message to {name} was delivered."
        elif last["state"] == "failed":
            text_ = f"No. Your last message to {name} wasn't delivered: their house was offline too long."
        else:
            text_ = (f"Not yet. Your last message to {name} is waiting to send. "
                     "It'll go when their house is reachable.")
        return self._reply(ctx, text_,
                           history_text="I said whether the last friend house message was delivered.")

    # ─── check ────────────────────────────────────────────────────────
    async def _check(self, m: re.Match[str], ctx: Context, session: AsyncSession) -> Response:
        if not _on():
            return self._reply(ctx, _off_no_messages(admin=ctx.proven_admin))
        from domovoi.friend_houses import messages

        convos = [c for c in await messages.conversations() if c["unread"]]
        if not convos:
            return self._reply(ctx, "No new messages.")
        total = sum(c["unread"] for c in convos)
        phrases = await messages.wake_phrases()
        names = [messages.safe_name(c["name"], phrases) for c in convos]
        who = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
        word = "message" if total == 1 else "messages"
        # The chat model's history keeps a stand-in: friend house names are
        # the friends' own words, as their messages are (see _read).
        return self._reply(ctx, f"{total} new {word}, from {who}. Say \"read my messages\" to hear them.",
                           history_text=f"I said there {'is' if total == 1 else 'are'} {total} new "
                                        f"friend house {word}.")

    # ─── read ─────────────────────────────────────────────────────────
    async def _read(self, m: re.Match[str], ctx: Context, session: AsyncSession) -> Response:
        if not _on():
            return self._reply(ctx, _off_no_messages(admin=ctx.proven_admin))
        from domovoi.friend_houses import messages

        convos = [c for c in await messages.conversations() if c["unread"]]
        named = (m.groupdict().get("name") or "").strip()
        if named:
            wanted = {_fold(f) for f in [named]}
            convos = [c for c in convos if _fold(c["name"]) in wanted or
                      any(_fold(named) == _fold(form) for form in spoken_forms(c["name"]))]
            if not convos:
                return self._reply(ctx, f"No new messages from {named}.")
        if not convos:
            return self._reply(ctx, "No new messages.")
        phrases = await messages.wake_phrases()
        parts: list[str] = []
        read = 0
        for c in convos:
            house = bytes.fromhex(c["house"])
            unread = [x for x in await messages.conversation(house, limit=50) if x["state"] == "unread"]
            room = READ_MAX - read
            for msg in unread[:room]:
                said = messages.safe_to_say(msg["body"], phrases)
                if said:
                    parts.append(f"From {messages.safe_name(c['name'], phrases)}: {said}")
                read += 1
            if len(unread) <= room:
                await messages.mark_read(house)  # all of it was heard
            if read >= READ_MAX:
                break
        more = sum(c["unread"] for c in convos) - read
        tail = f" There {'is' if more == 1 else 'are'} {more} more in the inbox." if more > 0 else ""
        if not parts:
            return self._reply(ctx, "No new messages.")
        # The whole sentence is filtered once more: two messages side by
        # side can make a phrase that neither has alone. The chat model's
        # history keeps a stand-in, as the Lists handler does for a friend's
        # items: a friend's words never become an earlier answer to it.
        return self._reply(ctx, messages.speakable(" ".join(parts) + tail, phrases),
                           history_text=f"I read {len(parts)} friend house "
                                        f"{'message' if len(parts) == 1 else 'messages'} aloud.")


async def offer_to_friend(target: str, body: str, ctx: Context,
                          session: AsyncSession) -> Response | None:
    """Intercom's hand-off: "tell the Smiths …" routed to intercom with a
    target that is no room. When it names a friend house (and Friend Houses
    is on), read the message back and ask, as "message the Smiths …" does;
    otherwise None and intercom answers as before."""
    if not _on() or not (target or "").strip():
        return None
    found = await match_friend(target, session)
    if found is None or found[1]:
        return None  # not a friend's name (or more than one)
    return await FriendHousesHandler()._ask_to_send(found[0], (body or "").strip(), ctx, session)
