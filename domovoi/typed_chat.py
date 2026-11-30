"""Which typed chat messages are the house's to do (1.5.0): the rules the
web's typed send (web/backend/api/chat.py, its router hop) and the core's
text turn (domovoi/phone_voice.py ``run_phone_text_turn``) share, so the
two can't disagree.

Typed chat reaches the router through its FAST tiers only: a question the
house parked for this phone and thread (a confirmation or a choice), or a
fast path, core or plugin. The tool model is never asked from typed chat,
and nothing that matches neither costs a model call: the chat's own model
answers it, as before. No I/O here (``ANSWERED_SQL`` is a statement both
writers run).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

#: A house command is short and one line: a longer or pasted message is
#: never handed to the router (words in a pasted email are not commands).
COMMAND_MAX_CHARS = 400

#: Fast paths typed chat never runs through the router: the chat answers
#: these itself (its help, lookups, memory and house facts), or they only
#: make sense spoken (voice enrolment and "forget me", "say that again",
#: "never mind", open-mic chat mode). Excluded in both processes, and the
#: core router refuses them on any ``trigger == "typed"`` turn
#: (:func:`chat_own`).
CHAT_OWN_HANDLERS = frozenset({
    "help", "help_desk", "house_facts", "memory", "double_check",
    "voice_profile", "repeat", "dismiss", "chat_mode",
})

#: The chat's own handlers' fast paths typed chat DOES take, as
#: ``(handler, fast path method)``: "remember to call mom" (no time) is
#: stored by the memory handler, as by voice, never left to a model.
TYPED_OWN_FAST_PATHS = frozenset({("memory", "_remember_to_from_match")})

#: Handlers whose fast paths also take ordinary prose, so a message to them
#: that ends in "?" (a question about saying it, not a command) stays the
#: chat's: "tell everyone I'm proud of them is what I'd say, right?". A
#: polite request asked as a question ("Can you announce that dinner is
#: ready?") is a request, as by voice: see :func:`prose_question`.
_PROSE_PRONE = {
    "intercom": None,
    "music": re.compile(r"^(?:play|shuffle)\b"),
    "lists": re.compile(r"^add\b"),
}
#: "please" anywhere makes it a request, not a question.
_PLEASE_RE = re.compile(r"\b(?:please|pls|plz)\b", re.I)

#: SQL: whether user row ``:u`` of thread ``:t`` already has its reply, an
#: assistant row after it and before the thread's next user row. The one
#: test both writers of a typed turn's reply use (the core's text turn and
#: the web's own fixed line), so a row never gets two.
ANSWERED_SQL = (
    "EXISTS (SELECT 1 FROM chat_messages a WHERE a.thread_id = :t AND a.role = 'assistant' "
    "AND a.id > :u AND NOT EXISTS (SELECT 1 FROM chat_messages n WHERE n.thread_id = :t "
    "AND n.role = 'user' AND n.id > :u AND n.id < a.id))"
)

#: Media handlers: with no player of the client's own (the dashboard), a
#: play there can't happen, and their other answers are about that player.
MEDIA_HANDLERS = frozenset({"music", "playlist", "music_alias", "spoken_audio"})


#: A web address in typed text. Nobody says one to the mic, and the voice
#: fast paths were never written for them: the calculator reads the
#: slashes of "what is on zoo.example? see https://zoo.example/" as sums.
#: A message with one is the chat's (its page lookups).
_LINK_RE = re.compile(r"(?:\bhttps?://|\bwww\.)\S", re.I)


def eligible(text: str) -> bool:
    """Whether ``text`` may be a house command at all: some words, one line,
    at most :data:`COMMAND_MAX_CHARS`, no web address."""
    q = (text or "").strip()
    return (bool(q) and len(q) <= COMMAND_MAX_CHARS and "\n" not in q
            and any(ch.isalnum() for ch in q) and not _LINK_RE.search(q))


def prose_question(handler_name: str, text: str) -> bool:
    """A message a prose-prone handler's fast path took that ends in "?"
    and is no polite request. Read as voice reads it
    (``router.normalize_transcript`` and ``strip_leading_filler``, the
    polite opener voice drops: "can you", "could you", "would you", "will
    you", "can u", "please"): a message that loses an opener there, or says
    "please" anywhere, is a request ("Can you announce that dinner is
    ready?") and goes where voice sends it."""
    raw = (text or "").strip()
    if handler_name not in _PROSE_PRONE or not raw.endswith("?"):
        return False
    from domovoi.router import normalize_transcript, strip_leading_filler

    said = normalize_transcript(raw)
    request = strip_leading_filler(said)
    if request != said or _PLEASE_RE.search(raw):
        return False
    if handler_name == "intercom":
        from domovoi.handlers.intercom import asks_to_announce

        if asks_to_announce(request):
            # "Can I announce something?", "can I make an announcement?":
            # asking to make one, never a question about saying something.
            return False
    rx = _PROSE_PRONE[handler_name]
    return rx is None or bool(rx.match(request))


def _typed_own(plan: Any) -> bool:
    """``plan`` is one of the chat's own handlers' fast paths typed chat
    takes (:data:`TYPED_OWN_FAST_PATHS`)."""
    name = getattr(getattr(plan, "handler", None), "name", None)
    method = getattr(getattr(getattr(plan, "fast_path", None), "method", None), "__name__", None)
    return (name, method) in TYPED_OWN_FAST_PATHS


def chat_own(handler_name: str | None, fast_path: Any) -> bool:
    """``fast_path`` of handler ``handler_name`` is one of the chat's own
    (:data:`CHAT_OWN_HANDLERS`, less :data:`TYPED_OWN_FAST_PATHS`): a typed
    turn never runs it. The core router checks this on every ``typed``
    turn (round 7 R7-CHAT-2), whatever skip list the caller built."""
    if handler_name not in CHAT_OWN_HANDLERS:
        return False
    method = getattr(getattr(fast_path, "method", None), "__name__", None)
    return (handler_name, method) not in TYPED_OWN_FAST_PATHS


def skip_handlers(plan: Any, text: str) -> tuple[str, ...]:
    """The handlers a typed turn must not run for ``text``: the chat's own,
    and the one ``plan`` (``router.plan_route``) names when the message is
    a question to a prose-prone handler."""
    skip = set(CHAT_OWN_HANDLERS)
    name = getattr(getattr(plan, "handler", None), "name", None)
    if getattr(plan, "path", None) == "fast" and name:
        if _typed_own(plan):
            skip.discard(name)
        elif prose_question(name, text):
            skip.add(name)
    return tuple(sorted(skip))


def hands_to_router(plan: Any, text: str) -> bool:
    """Whether ``plan`` (``router.plan_route`` on ``text``) is a fast path
    typed chat hands to the house (not the chat's own, not a question)."""
    if plan is None or getattr(plan, "path", None) != "fast":
        return False
    return plan.handler.name not in skip_handlers(plan, text)


# ─── The backstop: a model reply that claims a house action ────────────────
#
# Core, 2026-11-28: typed chat never claims what it didn't do. When the
# router left a typed message to the chat's model, no house action ran
# that turn; a reply saying one did ("I've announced it to everyone",
# "I'll remind you at six", "I'll let you know when the pizza is ready")
# is replaced with NO_CLAIM_TEXT (web/backend/api/chat.py ``_answer``; the
# original stays in the row's stats for Testing). Kept NARROW: a first-
# person past or future action, in one sentence with a house word (an
# announcement, message, reminder, timer, lights, music, everyone, the
# house, a room). Plain answers, jokes, recipes, "I'll explain", "I can set
# a timer if you ask", a question or an offer ("Would you like me to …?"),
# and anything negated stay as written.

NO_CLAIM_TEXT = (
    "I didn't do that. I can only do it if you ask me directly, like "
    "“announce dinner is ready” or “set a timer for 10 minutes”."
)

_HAVE = r"(?:'ve|\s+have|ve)"
_ADVERB = r"(?:\s+(?:just|already|now|also|gone ahead and|went ahead and))?"
#: What the house does, as a claim the model can't have made true.
_DONE_VERBS = (
    r"announced|broadcast(?:ed)?|sent|set|added|turned|switched|dimmed|played|started|queued|paused|stopped"
    r"|reminded|notified|messaged|texted|told|passed (?:it|that|the message|your message) (?:on|along)"
    r"|let (?:them|him|her|everyone|everybody|the house|\w+) know"
)
_WILL_VERBS = (
    r"announce|broadcast|send|set|add|turn|switch|dim|play|start|queue|pause|stop|remind|notify|message|text"
    r"|tell (?:them|him|her|everyone|everybody|the house|the \w+)|pass (?:it|that|the message|your message) "
    r"(?:on|along)|let (?:them|him|her|everyone|everybody|the house|\w+) know|let you know"
)
_CLAIM_RE = re.compile(
    rf"\bi(?:{_HAVE}{_ADVERB}\s+(?:{_DONE_VERBS})"
    rf"|{_ADVERB}\s+(?:{_DONE_VERBS})"
    rf"|(?:'ll|\s+will|ll|'m going to|\s+am going to|'m gonna){_ADVERB}(?:\s+go ahead and)?\s+(?:{_WILL_VERBS}))\b"
    r"(?!\s+(?:my|myself)\b)",
    re.I,
)
#: A claim that is a house action by its own words: a promise to come back
#: later ("I'll let you know when …", "I'll remind you"), a message passed on.
_SELF_EVIDENT_RE = re.compile(
    r"\b(?:let you know (?:when|once|as soon as)|remind(?:ed)? you|let (?:them|him|her|everyone|everybody|the house"
    r"|(?!you\b|me\b|us\b)\w+) know|pass(?:ed)? (?:it|that|the message|your message) (?:on|along)|told (?:them|everyone|everybody)"
    r"|messaged|texted|notified)\b",
    re.I,
)
_HOUSE_WORD_RE = re.compile(
    r"\b(?:announc\w*|broadcast\w*|messages?|texts?|reminders?|remind\w*|timers?|alarms?|lights?|lamps?|music"
    r"|songs?|playlists?|tracks?|album|radio|podcasts?|audiobooks?|thermostat|heat(?:ing)?|everyone|everybody"
    r"|(?:the|whole|every|each|all(?: the)?) (?:house|home|rooms?)"
    r"|(?:shopping|grocery|to-?do|your|the) list"
    r"|(?:the|every) (?:kitchen|living room|bedroom|garage|office|basement|den|hallway|nursery|dining room"
    r"|bathroom|attic|porch|study|family room|playroom|lounge|upstairs|downstairs))\b",
    re.I,
)
#: Not a claim: negated, conditional, an offer or a question.
_NOT_A_CLAIM_RE = re.compile(
    r"\b(?:can't|cannot|can not|couldn't|won't|will not|wouldn't|didn't|did not|haven't|have not|not able"
    r"|unable|if you(?:'d)?|would you|do you want|want me to|shall i|should i|could i|can i|i'd|i would"
    r"|i can|i could|i'm not|i am not)\b",
    re.I,
)
_SENTENCE_RE = re.compile(r"(?<=[.!?\n])\s+")
#: The words after a claim's verb that say what it was done to: the next
#: few, up to a topic word ("I'll add more about timers" is about timers).
_OBJECT_WORDS = 8
_TOPIC_RE = re.compile(r"\b(?:about|regarding|on how|how|explaining|of how|like)\b", re.I)


def claims_house_action(reply: str, names: Iterable[str] = ()) -> bool:
    """Whether the chat model's ``reply`` says, in the first person, that a
    house action was done or will be (see above). ``names``: the house's
    rooms and friend houses, which count as house words too."""
    text_ = (reply or "").replace("’", "'").replace("‘", "'")
    extra = [n.lower() for n in names if n and len(n) > 2]
    for sentence in _SENTENCE_RE.split(text_):
        s = sentence.strip()
        if not s or s.endswith("?") or _NOT_A_CLAIM_RE.search(s):
            continue
        for m in _CLAIM_RE.finditer(s):
            after = " ".join(s[m.end():].split()[:_OBJECT_WORDS])
            topic = _TOPIC_RE.search(after)
            obj = after[:topic.start()] if topic else after
            said = s[m.start():m.end()] + " " + obj
            low = said.lower()
            if _SELF_EVIDENT_RE.search(said) or _HOUSE_WORD_RE.search(said) or any(
                    re.search(rf"\b{re.escape(n)}\b", low) for n in extra):
                return True
    return False
