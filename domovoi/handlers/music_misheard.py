"""A play request the house half heard (deferred #37 part b).

"Play Through Heaven's Eyes" was heard as "Clay through heaven's eyes",
which shuffled a random song, and as "Stay through heaven's eyes", which the
Q&A model answered. Three things here, all of them questions, never a play
nobody asked for:

* a leading word "play" is misheard as, with a title after it, asks
  "Did you mean …?" (:meth:`MusicMisheardMixin.ask_misheard_play`, called by
  the router when no fast path took the turn);
* a tool-model ``play`` with no song or artist, from a request that did name
  something, asks what was meant instead of shuffling
  (:meth:`MusicMisheardMixin.ask_what_to_play`);
* a tool-model title or artist that shares no word or sound with what was
  said is asked about, not played (:func:`grounded`).
"""

from __future__ import annotations

import difflib
import logging
import re
import time
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from domovoi import asking
from domovoi.config import settings
from domovoi.confirmations import request_confirmation
from domovoi.handlers.music_choice import _NOT_A_NAME_RE, _QUESTION_RE, _play_room, sound_key
from domovoi.handlers.shared import library_match
from domovoi.handlers.shared.library_match import Resolution
from domovoi.handlers.shared.tool_gate import answers_without_tools
from domovoi.log_privacy import said
from domovoi.models import Context, Response

log = logging.getLogger(__name__)

#: "Did you mean play X?" — yes plays it as if said.
MISHEARD_KIND = "core.music_misheard"
#: "Did you mean X by Y?" for a title or artist the tool model made up.
UNHEARD_KIND = "core.music_unheard"
#: "What should I play?" — the reply is the name.
WHAT_TO_PLAY_KIND = "core.music_what_to_play"
QUESTION_TTL_SEC = 60.0

#: A longer turn is talk, not a mangled "play <title>".
MAX_WORDS = 12
MAX_CHARS = 120
#: The most heard words a tool call's name is looked for in.
MAX_HEARD_WORDS = 60

#: Words "play" is heard as at the start of a turn. "clay" and "stay" were
#: heard in a real house; the rest sound like "play" with its first sound
#: changed or dropped, or are "play" with an ending added. For each, what may
#: follow it in an ordinary sentence ("stay quiet", "pay the bill"): a turn
#: that goes on like that is left alone.
_PLAIN_SPEECH: dict[str, str] = {
    "clay": r"pots?|is|was|are|and|or|court|model|models|soil|mask|said|says|will|can|has|to",
    "stay": (
        r"quiet|still|here|there|home|awake|warm|safe|tuned|put|calm|cool|with|up|out|away|in|on"
        r"|off|back|down|connected|strong|focused|healthy|hydrated|for|over|tonight|inside|outside"
        r"|close|where|right|positive|a|an|awhile|as|humble|happy|and|the (?:night|weekend|course)"
    ),
    "slay": r"the|a|an|all|it|that|this|them|queen|girl|and",
    "pay": (
        r"attention|the|my|your|his|her|their|our|him|them|me|us|back|off|for|up|it|that|this|a|an"
        r"|some|with|in|on|to|by|down|rent|and"
    ),
    "lay": r"down|off|out|it|the|a|an|me|your|my|our|on|in|up|back|low|eggs|that|this|and",
    "plate": r"of|the|a|an|is|it|that|up|number|for|and",
    "played": r"it|that|this|out|with|by|a|an|and",
    "plays": r"it|that|this|out|with|by|a|an|and|well|nicely",
}
#: The words that are asked about even when the library has no such name (it
#: may be on a streaming provider), with the fewest words that must follow:
#: the two heard in a real house. Every other word needs a library match.
_ASK_WITHOUT_A_MATCH = {"clay": 2, "stay": 3}

_MISHEARD_RE = re.compile(
    r"^(?P<word>" + "|".join(_PLAIN_SPEECH) + r"),? (?P<rest>[^.!?]+)$"
)
_DISMISS_ONLY_RE = re.compile(
    r"^(?:never ?mind|nothing|forget (?:it|about it|that)|cancel(?: that| it)?|no thanks)"
    r"(?:,? (?:thanks|thank you))?$"
)
_NO_COMMA_RE = re.compile(r"^(?:no|nope|nah)[,.!]\s+")
_POLITE_TAIL_RE = re.compile(r"(?:,? (?:please|thanks|thank you))+$")
#: What opens a command, a question to the house or a sentence about someone:
#: never a song's title in a "play <title>" the house misheard.
_NOT_A_TITLE_LEAD_RE = re.compile(
    r"^(?:set|turn|switch|stop|pause|skip|add|remove|delete|cancel|remind|call|text|send|lock"
    r"|unlock|open|close|dim|make|create|tell|show|find|search|check|put|record|announce|drop"
    r"|can|could|would|will|what|who|why|how|when|where|is|are|do|does|did|i|we|you|he|she|they"
    r"|to|said|says)\b"
)


def misheard_play_rest(transcript: str) -> tuple[str, str] | None:
    """``(word, rest)`` when ``transcript`` (normalized, filler stripped)
    reads as "play <rest>" with "play" misheard, else None. Pure."""
    t = (transcript or "").strip()
    if len(t) > MAX_CHARS or len(t.split()) > MAX_WORDS:
        return None
    m = _MISHEARD_RE.match(t)
    if m is None:
        return None
    word = m.group("word")
    rest = _POLITE_TAIL_RE.sub("", m.group("rest")).strip(" ,;:")
    if not rest or not any(ch.isalnum() for ch in rest):
        return None
    if re.match(r"^(?:" + _PLAIN_SPEECH[word] + r")(?![\w'])", rest):
        return None
    if _NOT_A_TITLE_LEAD_RE.match(rest):
        return None
    return word, rest


# ─── What a tool call's "play" was about (pure) ───────────────────────────

# Words a request for "just play something" is made of. A request holding
# any other word named something.
_ANYTHING_WORDS = frozenset("""
a again an and anything back background be bored can chill continue could dinner domovoi
for fun give go going good happy hear hey i i'm im in is it just keep kind let let's lets
like listen little love me mix more music my nice now of on one our please play playing put
quiet queue random relaxing resume shuffle soft some something song songs start stuff
surprise tell that the them then there thing this throw to today tonight track tracks tune
tunes turn up upbeat us want we whatever would yeah you your am feel feeling need wanna
gonna get got library collection calm mellow okay ok so um uh here any different else
another new everywhere upstairs downstairs room speaker speakers outside inside
""".split())

_LEAD_WORDS_RE = re.compile(
    r"^(?:(?:domovoi|hey|okay|ok|please|can you|could you|would you|will you|i want to hear"
    r"|i wanna hear|i'd like to hear|let me hear|let's hear|play me|play|put on|throw on"
    r"|queue up|cue up|listen to)[,.!]?\s+)+"
)


def _said_words(text: str) -> list[str]:
    return re.findall(r"[\w']+", (text or "").lower().replace("’", "'"))


def asked_for_anything(said_text: str, room_names: Any = ()) -> bool:
    """Whether ``said_text`` asks for no particular thing ("put on some
    music", "surprise me"): every word is one such a request is made of, or
    part of a room's name."""
    rooms = {w for name in room_names for w in _said_words(str(name))}
    return all(w in _ANYTHING_WORDS or w in rooms for w in _said_words(said_text))


_CHAT_SHUFFLE_RE = re.compile(
    r"\b(?:surprise me|(?:play|put on|throw on)(?: me)?(?: some| any)?(?: music| something| anything| a song)"
    r"|put (?:some music|something) on)(?:,? (?:please|for me|then))*[.!?]*$"
)


def asks_to_shuffle_in_chat(said_text: str) -> bool:
    """Chat mode's talk is looser than a command: a turn ending in "…, just
    play some music", or a bare "yes please" to the chat's own offer."""
    t = " ".join((said_text or "").lower().split())
    return bool(_CHAT_SHUFFLE_RE.search(t) or asking.COMPLETE_ANSWER_RE.match(t.rstrip(".!?")))


def named_words(said_text: str) -> str:
    """``said_text`` without the words that ask for a play: what to look up
    in the library."""
    t = " ".join((said_text or "").lower().replace("’", "'").split()).strip(" .,!?")
    return _POLITE_TAIL_RE.sub("", _LEAD_WORDS_RE.sub("", t)).strip(" .,!?")


_NAME_FILLERS = frozenset("a an and feat featuring ft of the".split())


def grounded(name: str, said_text: str) -> bool:
    """Whether a title or artist the tool model filled in shares a word or a
    sound with what was said. A name with no Latin letters or digits can't
    be told, so it counts."""
    # Bounded: every run of the heard words is compared with the name.
    name_words = _said_words(name[:MAX_CHARS])[:MAX_WORDS]
    heard = _said_words(said_text)[:MAX_HEARD_WORDS]
    whole = sound_key(" ".join(name_words))
    if not heard or not whole:
        return True
    content = [w for w in name_words if w not in _NAME_FILLERS] or name_words
    if set(content) & set(heard):
        return True
    keys = [k for k in (sound_key(w) for w in content) if len(k) >= 4]
    spans = [
        sound_key(" ".join(heard[i:i + n]))
        for n in range(1, len(name_words) + 2)
        for i in range(len(heard) - n + 1)
    ]

    def close(a: str, b: str, floor: float) -> bool:
        return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio() >= floor

    return any(close(whole, s, 0.75) for s in spans) or any(
        close(k, s, 0.8) for k in keys for s in spans
    )


def _expired(data: Any) -> bool:
    try:
        return time.time() > float(data.get("expires_at"))
    except (AttributeError, TypeError, ValueError):
        return True


class MusicMisheardMixin:
    """MusicHandler's questions about a play it half heard. Relies on
    MusicHandler for ``name``, ``_play`` and ``ask_did_you_mean``."""

    def _asks(self, ctx: Context, text: str) -> Response:
        return Response(
            text=text, session_id=ctx.session_id,
            matched_handler=self.name,  # type: ignore[attr-defined]
            expect_followup=True,
        )

    async def _park(
        self, kind: str, data: dict[str, Any], prompt: str, ctx: Context, session: AsyncSession,
    ) -> Response | None:
        try:
            await request_confirmation(
                session, ctx.session_id, kind=kind, handler=self.name,  # type: ignore[attr-defined]
                data={**data, "expires_at": time.time() + QUESTION_TTL_SEC, **_play_room(ctx)},
                prompt=prompt,
            )
        except Exception as e:  # noqa: BLE001 — a question nobody can answer is no question
            log.warning("music: couldn't park a question: %s", type(e).__name__)
            return None
        return self._asks(ctx, prompt)

    async def _ask_library_match(
        self, words: str, ctx: Context, session: AsyncSession, whole: str = "",
    ) -> Response | None:
        """"Did you mean <library match for words>?", or None. Never plays:
        a sure match is asked about too. ``whole``: the turn as heard; when
        that is itself a sure name ("stay with me"), nothing was misheard."""
        res = await library_match.resolve_request(session, {"any": words})
        if res.decision not in ("play", "ask") or res.best is None:
            return None
        if whole:
            as_said = await library_match.resolve_request(session, {"any": whole})
            if as_said.decision == "play":
                return None
        candidates = res.candidates[:1] if res.decision == "play" else res.candidates
        ask = Resolution(decision="ask", candidates=candidates, heard=res.heard, reason=res.reason)
        return await self.ask_did_you_mean(ask, {"any": words}, ctx, session)  # type: ignore[attr-defined]

    async def ask_misheard_play(
        self, transcript: str, ctx: Context, session: AsyncSession,
    ) -> Response | None:
        """"Clay through heaven's eyes" → a question, or None to route the
        turn as usual. Only a spoken turn someone can answer."""
        if (
            not settings.music_choice_enabled or ctx.session_id is None or not ctx.answerable
            or ctx.trigger == "typed" or ctx.capped_capture or ctx.long_capture or ctx.loud_command
        ):
            return None
        heard = misheard_play_rest(transcript)
        if heard is None:
            return None
        word, rest = heard
        from domovoi.handlers.shared import house_names

        # A person or a room called "Clay" is being talked to, not misheard.
        names = [*(house_names._NAMES.get("room_names") or []),
                 *(n for _, n in (house_names._NAMES.get("people_all") or []))]
        if any(word in house_names.fold(str(n)).split() for n in names):
            return None
        reply = await self._ask_library_match(rest, ctx, session, whole=transcript)
        if reply is not None:
            return reply
        fewest = _ASK_WITHOUT_A_MATCH.get(word)
        if fewest is None or len(rest.split()) < fewest:
            return None
        log.info("music: asked whether %r was a play request", said(transcript))
        return await self._park(
            MISHEARD_KIND, {"command": f"play {rest}"},
            asking.ask(ctx, f"Did you mean play {rest}?"), ctx, session,
        )

    async def ask_what_to_play(self, said_text: str, ctx: Context, session: AsyncSession) -> Response:
        """A ``play`` with no song or artist from a request that named
        something: "Did you mean …?" when there is a likely one, else
        "What should I play?". Never a shuffle."""
        t = " ".join((said_text or "").lower().split()).rstrip(".,!?")
        can_ask = ctx.session_id is not None and ctx.answerable
        reply = None
        if can_ask:
            reply = await self.ask_misheard_play(t, ctx, session)
            words = named_words(t) if len(t) <= MAX_CHARS else ""
            if reply is None and words and len(words.split()) <= MAX_WORDS:
                reply = await self._ask_library_match(words, ctx, session)
            if reply is None:
                reply = await self._park(WHAT_TO_PLAY_KIND, {}, "What should I play?", ctx, session)
        if reply is not None:
            return reply
        return Response(text="Tell me the song or the artist to play.", session_id=ctx.session_id,
                        matched_handler=self.name)  # type: ignore[attr-defined]

    async def ask_unheard(
        self, query: dict[str, str], ctx: Context, session: AsyncSession,
    ) -> Response:
        """A title or artist nobody said: asked about, never just played."""
        query = {k: v[:MAX_CHARS] for k, v in query.items()}
        named = " by ".join(v for v in (query.get("title") or query.get("any"), query.get("artist")) if v)
        reply = None
        if ctx.session_id is not None and ctx.answerable:
            reply = await self._park(
                UNHEARD_KIND, {"query": query}, asking.ask(ctx, f"Did you mean {named}?"), ctx, session,
            )
        if reply is not None:
            return reply
        return Response(text="Tell me the song or the artist to play.", session_id=ctx.session_id,
                        matched_handler=self.name)  # type: ignore[attr-defined]

    async def handle_confirmation(self, kind, data, affirmative, ctx, session):
        if kind not in (MISHEARD_KIND, UNHEARD_KIND):
            return await super().handle_confirmation(kind, data, affirmative, ctx, session)  # type: ignore[misc]
        if not affirmative:
            return self._choice_text(ctx, "OK.")  # type: ignore[attr-defined]
        if _expired(data):
            return self._choice_text(  # type: ignore[attr-defined]
                ctx, "I've lost track of that one. What would you like to hear?")
        if kind == MISHEARD_KIND:
            command = str(data.get("command") or "")
            if command.startswith("play "):
                # Routed as if said: a room, "by", a podcast all work.
                return Response(text="", session_id=ctx.session_id,
                                matched_handler=self.name, then_route=command)  # type: ignore[attr-defined]
            return self._choice_text(ctx, "OK.")  # type: ignore[attr-defined]
        query = {k: v for k, v in (data.get("query") or {}).items()
                 if k in ("any", "title", "artist") and isinstance(v, str) and v}
        if not query:
            return self._choice_text(ctx, "OK.")  # type: ignore[attr-defined]
        return await self._play(query, ctx, session)  # type: ignore[attr-defined]

    async def handle_choice_reply(self, kind, data, transcript, ctx, session):
        """The reply to "What should I play?": a name is played; anything
        with a meaning of its own (None) is routed as usual."""
        if kind != WHAT_TO_PLAY_KIND:
            return await super().handle_choice_reply(kind, data, transcript, ctx, session)  # type: ignore[misc]
        from domovoi.router import _COMMAND_LEAD_RE, first_fast_path, strip_leading_filler

        # A wake word opens a turn of its own, not an answer.
        if _expired(data) or ctx.trigger in ("wake_word", "barge_in", "typed"):
            return None
        t = strip_leading_filler(transcript).strip(" .,!?")
        if asking.COMPLETE_NO_RE.match(t) or _DISMISS_ONLY_RE.match(t):
            if first_fast_path(t) is None:
                return self._choice_text(ctx, "OK.")  # type: ignore[attr-defined]
        # "No, velvet kites": the name after the no. Only with a comma, so a
        # song that begins with "no" keeps it.
        after_no = _NO_COMMA_RE.sub("", t)
        if after_no != t and first_fast_path(after_no) is not None:
            return Response(text="", session_id=ctx.session_id,
                            matched_handler=self.name, then_route=after_no)  # type: ignore[attr-defined]
        t = after_no
        if not t or first_fast_path(t) is not None:
            return None
        if asked_for_anything(t):
            return await self._play_random(ctx, session)  # type: ignore[attr-defined]
        if (
            len(t.split()) > MAX_WORDS or _QUESTION_RE.match(t) or _NOT_A_NAME_RE.match(t)
            or _COMMAND_LEAD_RE.match(t) or answers_without_tools(t)
            or asking.COMPLETE_ANSWER_RE.match(t)
        ):
            return None
        name = _POLITE_TAIL_RE.sub("", t)
        if data.get("play_room") or data.get("share_place"):
            return await self._play({"any": name}, ctx, session)  # type: ignore[attr-defined]
        return Response(text="", session_id=ctx.session_id,
                        matched_handler=self.name, then_route=f"play {name}")  # type: ignore[attr-defined]
