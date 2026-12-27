from __future__ import annotations

import asyncio

import functools
import logging
import re
import time
from dataclasses import dataclass
from typing import Any, Iterable
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from domovoi import model_place
from domovoi import model_tools
from domovoi.mic_words import mic_hint
from domovoi import ai_features, asking, interim, loud_room, registered_values, typed_chat
from domovoi.clients.mpd import MPDNotProvisioned
from domovoi.clients.ollama import QAWithUncertainty, SearchSubject, get_ollama_client
from domovoi.clients.ollama import _sayable
from domovoi.clients.ollama import known_unreachable as _ollama_known_down
from domovoi.config import settings
from domovoi.confirmations import (
    CORE_KIND_PREFIX,
    PENDING_CONFIRMATION_KEY,
    request_confirmation,
    take_parked_choice,
)
from domovoi.db.repositories import (
    ConversationLogRepository,
    IntentLogRepository,
    MemoriesRepository,
    PeopleRepository,
    SessionRepository,
    WebSearchPrefsRepository,
)
from domovoi.dropin_common import END_STOP, END_WEAK, end_call_kind, room_in_call
from domovoi.friend_houses.messages import say_saved
from domovoi.handlers import HANDLER_BY_NAME, HANDLERS
from domovoi.handlers.base import FastPath, Handler, as_fast_path, satellite_setting_refusal
from domovoi.handlers.music_misheard import misheard_play_rest
from domovoi.handlers.shared.tool_gate import about_the_house, answers_without_tools
from domovoi.models import DEFERRED_PATH, Context, Intent, Response
from domovoi.profile_context import build_profile_prefix, wants_profile
from domovoi.spoken_answer import SpokenAnswer, StreamedQA
from domovoi.turn_timings import timings_for_row
from domovoi import egress, stream_watchdog, weather
from domovoi.uncertainty import (
    CATEGORY_WEATHER,
    VOLATILE_CATEGORIES,
    answer_admits_staleness,
    answer_asks_user,
    answer_offers_lookup,
    answer_says_unfulfilled,
    categorize_question,
    is_local_lookup,
    is_remark,
    looks_like_question,
)
from domovoi.log_privacy import said

log = logging.getLogger(__name__)


# Noun-phrase fallback for the volatile-question offer when the model
# returns an empty subject. Distinct from double_check._category_phrase
# (which yields adjectival fragments like "price"/"sports" for the
# "a few ___ questions" slot — those read wrong in "want me to check
# ___?"). Keyed by uncertainty category; defaults to a safe generic.
_VOLATILE_SUBJECT_FALLBACK = {
    "weather": "the weather",
    "prices_finance": "that price",
    "sports_scores": "that score",
    "current_events": "the latest on that",
    "general_recent": "the latest on that",
}


# Spoken when the QA model can't be reached — `qa_with_uncertainty`
# reports ``unreachable`` only when its Ollama calls themselves failed.
# Mirrors the plain wording of the volatile gate's offline line: state
# what's broken, then what still works, so the user can tell a dead
# language model from a dead satellite.
_LLM_UNREACHABLE_TEXT = (
    "The AI isn't answering right now — timers, music and "
    "the clock still work."
)

# Spoken when the model answered but said nothing usable (an empty reply
# twice running). The model is up, so the outage line above would be a
# lie; this one is true and short. Office row #187 on 2026-09-28 was this
# case announced as an outage: Domovoi's own greeting "Back so soon?"
# came back through the mic, llama3.2:3b returned an empty answer to it
# in under a second, and the user heard that the model was down.
_NO_ANSWER_TEXT = "Sorry, I don't have an answer for that."

_ONLINE_CHECK_OFFER = "Should I check that online?"
#: The same after a remote model's answer, when the room doesn't listen.
_ONLINE_CHECK_OFFER_NO_MIC = "To have me check that online, wake me and say yes."

#: Said when the turn itself raised: a handler's or a plugin's bug, a
#: database that went away mid-turn (capability N5: a failure is said out
#: loud, never silence and never a fake success). Short and honest: no
#: handler or plugin name and no exception text, which go to the log.
TURN_FAILED_TEXT = "Sorry, that didn't work."
#: Said in place of a reply that couldn't be checked before being spoken.
UNSAYABLE_TEXT = "Sorry, I can't say that one."

# Said when a voice turn has waited interim.INTERIM_AFTER_SEC for a model's
# answer: "getting ready" only when the model wasn't loaded (a load is ~54 s
# on an all-CPU host), "one moment" when it was or that couldn't be told.
_COLD_START_TEXT = interim.COLD_TEXT
_SLOW_ANSWER_TEXT = interim.SLOW_TEXT

# Said when the question-answering model isn't installed at all (never
# downloaded — an install that said no to AI and was switched on later
# without the download — or deleted in Settings). Not "getting ready", which
# would be untrue, and not the outage line: Ollama is fine, the model isn't
# there, and the words say where to get it.
_QA_MODEL_MISSING_TEXT = (
    "The AI for answering questions isn't installed yet — an admin can add it "
    "in Settings, Models. Timers, music and the clock still work."
)


async def _ready_for(client, ctx: Context, role: str) -> tuple[Any, str]:
    """The Ollama client to use for the ``role`` ("tool" or "qa") model on
    this turn — None when that model isn't installed at all — and whether
    it was loaded when asked: ``interim.COLD``, ``interim.WARM`` or
    ``interim.UNKNOWN`` (Ollama couldn't be asked, or the client can't
    tell). Nothing is said here: the line, if any, comes only once the
    call has kept the room waiting (:func:`_waiting_for_model`), and its
    words follow this answer.

    A model that isn't loaded is a cold start, not an outage: the client's
    cold-start twin comes back, whose read timeout covers a model load —
    the ordinary timeout could otherwise end a slow load in the outage
    line. Before that it asks whether the model is there at all
    (``missing_models``, Ollama's ``/api/tags``): a model that was never
    downloaded can't be loaded, so None comes back — the caller skips the
    call, or says that the model isn't installed. Clients without the
    cold-start API (the stub, test fakes) are returned as they are."""
    check = getattr(client, "cold_models", None)
    if check is None:
        return client, interim.UNKNOWN
    try:
        cold = await check(role)
    except Exception as e:  # noqa: BLE001 — never let the probe fail a turn
        log.debug("cold-model check failed: %s", e)
        return client, interim.UNKNOWN
    if cold is None:
        return client, interim.UNKNOWN
    if not cold:
        return client, interim.WARM
    missing_check = getattr(client, "missing_models", None)
    if missing_check is not None:
        try:
            missing = await missing_check(role)
        except Exception as e:  # noqa: BLE001
            log.debug("missing-model check failed: %s", e)
            missing = None
        if missing:
            log.warning(
                "room=%s: the %s model %s isn't installed in Ollama — not "
                "loading it (Settings → Chat & AI → Models installs it)",
                ctx.room_id, role, ", ".join(missing),
            )
            return None, interim.UNKNOWN
    log.info(
        "cold start in room=%s: %s not loaded in Ollama — loading it for this turn",
        ctx.room_id, ", ".join(cold),
    )
    twin = getattr(client, "for_cold_start", None)
    return (twin() if callable(twin) else client), interim.COLD


def _model_wait_line(warmth: str) -> str:
    """What a voice turn says once it has waited interim.INTERIM_AFTER_SEC
    for a model's answer ("" when ``ollama_cold_start_notice`` is off)."""
    if not settings.ollama_cold_start_notice:
        return ""
    if _ollama_known_down():
        # The model server just refused a connection (TURN-25): the turn is
        # about to say the outage line; "One moment." first would promise
        # an answer that isn't coming.
        return ""
    return interim.line_for(warmth)


async def _waiting_for_model(ctx: Context, warmth: str, call: Any) -> Any:
    """Await a model ``call`` on this turn; when the room has waited
    interim.INTERIM_AFTER_SEC with no answer, say the line for ``warmth``
    first (once per turn, voice turns only: domovoi/interim.py)."""
    # Read when the line is due, so a failure known by then says nothing.
    return await interim.while_waiting(ctx, call, lambda: _model_wait_line(warmth))


def heard_text(ctx: Any, text: str) -> str:
    """What the room said this turn: the interim line it spoke first
    (domovoi/interim.py), then the reply — what the room's history lists
    (S2-16). Just the reply when nothing came before it."""
    said = [s for s in (getattr(ctx, "interim_said", None) or []) if isinstance(s, str) and s]
    if not said:
        return text
    return " ".join([*said, text or ""]).strip()


def _end_sentence(text: str) -> str:
    """``text`` closed with a full stop if it doesn't already end a
    sentence, so an offer appended after it is heard as its own sentence
    ("…to answer that. Want me to check…", not "…to answer that Want me
    to check…")."""
    text = text.rstrip()
    if not text:
        return text
    tail = text.rstrip("\"'”’)»")
    if tail and tail[-1] in ".!?…":
        return text
    return text + "."


def with_lead(lead: str | None, text: str | None) -> str:
    """``lead`` as its own sentence, then ``text`` ("Thanks, Alex." +
    "Playing X." → "Thanks, Alex. Playing X."). Either may be empty."""
    lead = (lead or "").strip()
    text = (text or "").strip()
    if not lead:
        return text
    if not text:
        return lead
    return f"{_end_sentence(lead)} {text}"


def said_slice(said: str, rest: str) -> str:
    """``rest`` — words of ``said`` as a handler read them (normalized:
    lowercased, a comma between two words dropped) — in ``said``'s own
    casing ("yes, announce Dinner is ready" → "announce Dinner is ready"),
    so the routed rest reads as it was said. ``rest`` itself when its words
    can't be found in ``said`` in that order."""
    words = (rest or "").split()
    if not words:
        return rest
    found = re.search(r"[\s,]+".join(f"({re.escape(w)})" for w in words), said or "", re.IGNORECASE)
    return " ".join(found.groups()) if found else rest


# Yes/no detection for the multi-turn confirmation flow: the house's one
# word list (domovoi/asking.py, owner 2026-11-29: "yeah please", "go for
# it", "nah", "not now"). Still tight — anything not clearly affirmative or
# negative falls through to normal routing rather than getting wired into
# a pending confirmation, and "ok" / "stop" / "cancel" count only as a
# whole answer. Terminal punctuation is already stripped by the time we
# get here.
_YES_RE = asking.YES_RE
_NO_RE = asking.NO_RE

# Polite/filler prefixes that Whisper transcribes verbatim and would
# confound the start-anchored fast-path regexes ("please add that to
# my library" → no fast-path match → QA fallthrough → Ollama
# hallucinates that it added the song; see 2026-05-08 12:35 incident).
# Stripped AFTER the yes/no pre-empt so a bare "yes" / "yeah" can
# still claim a pending confirmation; a "yes, add that..." with no
# pending confirmation falls through here, gets stripped to "add
# that...", and the add-to-library fast path matches as expected. Repeat the
# alternation under a `+` so stacked filler ("could you please add
# ...") collapses in one substitution.
# A greeting first ("Hey!", "Hi,", "Hello, Domovoi.", "Hey Domovoi,"; owner
# 2026-11-29: "Hey! Can you announce something for me?") is filler too; the
# wake name after it as well. A greeting alone is never stripped (it needs
# words after it), and the model's paths still read the words as said.
# A word of approval said with its own punctuation ("Nice!", "Great,",
# "Perfect."; owner 2026-11-29 from away: "Nice! can you broadcast in the
# office that its working" missed the intercom and went to the model) is
# filler too; without the punctuation it is a word of the request ("cool
# down the room", "great british bake off").
_LEADING_FILLER_RE = re.compile(
    r"^(?:"
    r"(?:hey|hi|hello|um|uh|so|well|alright)(?:[,\s]+domovoi)?[,.!\s]+"
    r"|(?:nice|cool|great|awesome|perfect|sweet|excellent|wow|yay)"
    r"\s*[,.!]+\s*"
    r"|(?:yeah|yes|yep|ok|okay)[,.!\s]+"
    r"|(?:please|pls|plz)[,.!\s]+"
    r"|(?:can|could|would|will) (?:you|u)(?:[,\s]+(?:please|pls|plz))?[,\s]+"
    r")+"
)
# Words said before a "play" that are no part of it (2026-11-28: "Then
# wait. Play should be here." missed the music's fast path and went to the
# model, which played an unrelated song). Stripped only when "play" or
# "put on" follows, so "wait for me" or "now what" keep their words.
_PLAY_LEAD_RE = re.compile(
    r"^(?:(?:then|wait|now|and|so|ok|okay|um+|uh+|er+|hmm+|oh|alright|right|actually)"
    r"[,.!\s]+)+(?=(?:play|put on)\b)"
)
# An earlier sentence before a "play" one: "Yes, wrong song though. Play,
# you should be here." — the request is the "play" sentence. Bounded, and
# only when the transcript does not already start with the request and the
# earlier sentence is no command ("set a timer for ten minutes. play
# music", "stop. play it later" keep it: review 2026-11-28).
_LATER_PLAY_RE = re.compile(r"^([^.!?]{1,80})[.!?]+\s+(?=(?:play|put on)\b)")
# What an earlier sentence that is a command begins with, when no fast path
# takes it (the tool model's commands): it is never dropped.
_COMMAND_LEAD_RE = re.compile(
    r"^(?:set|turn|switch|stop|pause|skip|start|add|remove|delete|cancel|remind|call|text"
    r"|send|lock|unlock|open|close|dim|make|create|tell|read|show|find|search|look|check"
    r"|put|move|change|record|take|save|print|announce|drop in)\b"
)
# "Play, you should be here": the comma Whisper writes after "play" is no
# part of the title.
_PLAY_COMMA_RE = re.compile(r"^(play|put on)\s*[,.:;]+\s*")


def _parse_yes_no(transcript: str) -> bool | None:
    """True for affirmative, False for negative, None for neither; a yes
    that takes itself back ("yeah, no") is a no (asking.parse_yes_no)."""
    return asking.parse_yes_no(transcript)


def _reply_parts(transcript: str, affirmative: bool, handler: Handler) -> Any:
    """A yes or a no to a parked confirmation, and the request it also
    carries (``ReplyParts``: affirmative, rest). The rest is kept only when
    another handler's fast path takes it: "yes, print it" to "Should I
    print it?" is the answer alone."""
    from domovoi.handlers.voice_profile import ReplyParts, read_reply

    parts = read_reply(transcript, affirmative, questions=False)
    if parts.rest:
        hit = first_fast_path(parts.rest)
        if hit is None or hit[0] is handler:
            return ReplyParts(parts.affirmative, None, parts.took_back)
    return parts


#: How long a question asked again stays answerable, in seconds.
REASK_TTL_SEC = 60.0
# Said instead of an answer, never one the house failed to read: a thank-
# you, a goodbye, "shut up" (routed as usual; the question is not asked
# again).
_NOT_AN_ANSWER_RE = re.compile(
    r"^(?:thanks|thank you|thanks for watching|thank you for watching|bye|bye bye|goodbye"
    r"|good ?night|shut up|be quiet|quiet|hush)(?: (?:please|thanks|thank you))?\Z"
)
# An answer that is plainly a question of its own ("what time is it"), not
# a reply the house failed to read: routed, never asked about again.
_QUESTION_REPLY_RE = re.compile(
    r"^(?:what|what's|whats|who|who's|where|where's|when|why|how|how's|which|whose"
    r"|is|are|was|were|can|could|do|does|did|will|would|should|shall)\b"
)


# ─── The fast tiers, as pure functions ─────────────────────────────────────
# route() below is built on these, and so is plan_route(), which says what
# route() would do with a transcript without doing any of it — the
# satellite early-commit check (domovoi/early_commit.py) asks it while the
# person may still be talking. One implementation, so the two can't drift.


def normalize_transcript(raw: str) -> str:
    """Whisper transcribes with terminal punctuation ("Play X by Y." or
    "Add it to my library.") that fast-path regexes rarely tolerate. Strip
    trailing punctuation alongside the lowercase/strip pass so handlers
    don't each have to defend against it."""
    return raw.lower().strip().rstrip(".,!?")


def strip_leading_filler(transcript: str, *, play_requests: bool = True) -> str:
    """Drop leading politeness ("please", "can you", "yeah,") so the
    anchored fast-path regexes still match (see _LEADING_FILLER_RE).
    A "can you <X>?" question whose X is in the capability table, and no
    command's, keeps its "can you" (house_facts.kept_question): it is
    answered, not carried out. ``play_requests`` (on unless the words are
    dictation, documents.py): a "play" said after other words is the
    request alone (:func:`_play_request`)."""
    stripped = _LEADING_FILLER_RE.sub("", transcript)
    if stripped != transcript:
        from domovoi import house_facts

        kept = house_facts.kept_question(transcript, stripped)
        if kept is not None:
            return kept
    return _play_request(stripped) if play_requests else stripped


def _play_request(transcript: str) -> str:
    """A "play X" request said after words that are no part of it ("then
    wait. play X", "wrong song though. play, X"): the request alone, so the
    music's fast path — never the tool model — takes it. ``transcript``
    unchanged otherwise, and always when the earlier sentence is a command
    of its own."""
    if not transcript.startswith(("play", "put on")):
        transcript = _PLAY_LEAD_RE.sub("", transcript, count=1)
    if not transcript.startswith(("play", "put on")):
        m = _LATER_PLAY_RE.match(transcript)
        if m is not None:
            lead = _LEADING_FILLER_RE.sub("", m.group(1).strip())
            if not _COMMAND_LEAD_RE.match(lead) and first_fast_path(lead) is None:
                transcript = transcript[m.end():]
    return _PLAY_COMMA_RE.sub(r"\1 ", transcript, count=1)


def _cooking_session_hit(
    transcript: str, ctx: Context
) -> tuple[Handler, FastPath, re.Match[str]] | None:
    """The cooking session's path for this turn, or None (no session here,
    or not one of its words). Never raises: routing goes on without it."""
    try:
        from domovoi.handlers.cooking import session_fast_path

        return session_fast_path(transcript, ctx)
    except Exception:  # noqa: BLE001 — never break routing over cooking mode
        log.exception("cooking: the session check failed")
        return None


def first_fast_path(
    transcript: str, handlers: Iterable[Handler] | None = None
) -> tuple[Handler, FastPath, re.Match[str]] | None:
    """The first fast path, in band order, that matches ``transcript``
    (normalized and filler-stripped), with its match — or None."""
    for handler in HANDLERS if handlers is None else handlers:
        for entry in handler.fast_paths:
            fp = as_fast_path(entry)
            m = fp.pattern.match(transcript)
            if m:
                return handler, fp, m
    return None


# "Is there a way to set a timer for ten minutes" is a request worded as a
# question: the command after the preamble is the turn when a fast path
# takes it (and that fast path is not the help's). "How do I …" is NOT
# stripped: that one is a question, and help_desk answers it from the
# manual. Applied wherever the fast paths are chosen (route, plan_route,
# goes_to_the_tool_model), so planning and routing always agree, and the
# command then meets every gate the router applies to it.
_REQUEST_PREAMBLE_RE = re.compile(
    r"^is there (?:a|any) way (?:to|that i can|i can|you can)\s+(?:please\s+)?(?P<cmd>.+)$"
)


def strip_request_preamble(transcript: str, handlers: Iterable[Handler] | None = None) -> str:
    """``transcript`` (normalized, filler-stripped) without a leading "is
    there a way to" when what follows is a fast-path command (of
    ``handlers``, the live registry by default); else as is.

    Likewise a role claim in front of a command ("I'm the owner, set a
    timer for 5 minutes"): saying it grants nothing, so the command is
    the turn, with its own rules (domovoi/role_claims.py). A claim whose
    rest no fast path takes stays whole: the voice profile handler
    answers it."""
    from domovoi import role_claims

    claim = role_claims.split_claim(transcript)
    if claim is not None and claim[1]:
        cmd = strip_leading_filler(claim[1])
        hit = first_fast_path(cmd, handlers)
        if hit is not None and hit[0].name != "voice_profile":
            return cmd
        return transcript
    m = _REQUEST_PREAMBLE_RE.match(transcript)
    if not m:
        return transcript
    cmd = strip_leading_filler(m.group("cmd"))
    hit = first_fast_path(cmd, handlers)
    if hit is None or hit[0].name in ("help", "help_desk"):
        return transcript
    return cmd


def dispatchable_confirmation(
    pending: Any, *, warn: bool = False
) -> tuple[Handler, str] | None:
    """The handler and (namespaced) kind a parked ``pending_confirmation``
    payload resumes, or None when it resumes nothing."""
    if not isinstance(pending, dict):
        return None
    handler = HANDLER_BY_NAME.get(pending.get("handler", ""))
    if handler is None:
        return None
    kind = str(pending.get("kind", ""))
    if (
        kind not in handler.confirmation_kinds
        and CORE_KIND_PREFIX + kind in handler.confirmation_kinds
    ):
        # A payload parked before the namespacing cutover (live
        # sessions survive deploys) — normalize instead of wedging.
        kind = CORE_KIND_PREFIX + kind
    if kind in handler.confirmation_kinds:
        return handler, kind
    if warn:
        # Undispatchable payload (undeclared kind) — the mediated
        # pending API makes this unreachable for well-behaved
        # parkers; log loudly and fall through to normal routing
        # (the payload stays put).
        log.warning(
            "pending_confirmation kind %r is not declared by "
            "handler %r (confirmation_kinds=%r) — ignoring",
            kind, handler.name, handler.confirmation_kinds,
        )
    return None


def loud_confirmation_target(pending: Any) -> Handler | None:
    """The handler of a loud command parked for a yes (domovoi/loud_room.py)
    that a yes may still run, or None."""
    if not loud_room.is_loud_pending(pending) or not loud_room.still_fresh(pending):
        return None
    return HANDLER_BY_NAME.get(str(pending.get("handler", "")))


def dispatchable_choice(pending: Any) -> tuple[Handler, str] | None:
    """Like :func:`dispatchable_confirmation`, but only for a parked CHOICE
    — a kind its handler also lists in ``choice_kinds``, whose reply may be
    free text (``Handler.handle_choice_reply``)."""
    target = dispatchable_confirmation(pending)
    if target is None or target[1] not in target[0].choice_kinds:
        return None
    return target


#: Handlers whose parked questions are about who is speaking or a room's
#: microphone ("forget me"'s yes, "Is that you?", an introduction, a
#: drop-in invitation): answered only from a proven room session, never by
#: a turn whose room and session the caller named (Context.caller_named_session,
#: POST /v1/intent; round 7 R7-VOICE-2).
VOICE_BOUND_HANDLERS = frozenset({"voice_profile", "dropin"})


def voice_bound_refused(handler: Handler, ctx: Context) -> bool:
    """A parked question of ``handler`` that this turn must not answer: the
    turn's session is only the caller's word (:data:`VOICE_BOUND_HANDLERS`).
    The question stays parked for the room itself."""
    return bool(getattr(ctx, "caller_named_session", False)) and handler.name in VOICE_BOUND_HANDLERS


def phone_refusal(handler: Handler, ctx: Context) -> Response | None:
    """The polite refusal a phone turn gets instead of a satellite-only
    handler (``Handler.satellite_only``: the satellite's Wi-Fi), or None
    when the handler may run. Checked before any of the handler's own code
    runs, on every way in: a fast path, a tool call, a parked choice."""
    if ctx.from_phone and getattr(handler, "satellite_only", False):
        return satellite_setting_refusal(handler.name, ctx)
    return None


#: How recently a timer or alarm must have been announced in a room for a
#: bare "stop" said there during a drop-in to silence it instead of ending
#: the call (router._route_turn).
IN_CALL_HEARD_SEC = 10.0

#: Said instead of a handler that must not run during a live drop-in
#: (``Handler.works_in_call`` False: learning a voice, an introduction).
CALL_REFUSAL_TEXT = "That has to wait until the drop-in is over. Say hang up to end it."


def call_refusal(handler: Handler, ctx: Context) -> Response | None:
    """The reply a turn said during a live drop-in gets instead of a
    handler that must not run in one (``Handler.works_in_call`` False:
    the voice-profile flows, whose clips would hold the other room's voice
    from this room's speaker), or None when it may run. Checked on every
    way in: a fast path, a tool call, a parked choice or confirmation."""
    if getattr(ctx, "in_call", False) and not getattr(handler, "works_in_call", True):
        return Response(
            text=CALL_REFUSAL_TEXT,
            session_id=ctx.session_id,
            matched_handler=handler.name,
            expect_followup=False,
        )
    return None


def ai_off_refusal(handler: Handler, fp: FastPath, ctx: Context) -> Response | None:
    """The reply a fast path gets instead of running when it needs AI
    (``Handler.needs_ai``, or the path's own ``needs_ai``) and the
    household's AI switch is off; None when it may run. A plugin that
    makes pictures on its own engine never asks this box's Ollama, so the
    SDK's Ollama refusal alone would let it run (owner, Q6)."""
    needs = fp.needs_ai if fp.needs_ai is not None else getattr(handler, "needs_ai", False)
    if not needs or ai_features.enabled():
        return None
    decl = ai_features.plugin_ai(getattr(handler, "plugin_slug", None))
    return Response(
        text=ai_features.off_feature_line(decl.does if decl is not None else None, admin=ctx.proven_admin),
        session_id=ctx.session_id,
        matched_handler=handler.name,
        expect_followup=False,
    )


def offline_blocked(handler: Handler, fp: FastPath, ctx: Context) -> bool:
    """Whether the offline gate sends this fast path to the handler's
    ``fallback_offline`` instead (see route(), step 1)."""
    return not ctx.online and (
        handler.requires_network == "yes"
        or (handler.requires_network == "degraded" and fp.offline_ok is False)
    )


async def run_fast_path(
    handler: Handler,
    fp: FastPath,
    m: re.Match[str],
    ctx: Context,
    session: AsyncSession,
) -> Response | None:
    """Dispatch one fast path the way route() does — the offline gate, and
    a room with no music player answered instead of raised — for a handler
    that hands a reply on to another command (a parked choice answered
    "no, play X"). The caller stamps and records the turn. None: the path
    declined the turn (see ``FastPath``)."""
    refusal = (
        phone_refusal(handler, ctx) or call_refusal(handler, ctx)
        or ai_off_refusal(handler, fp, ctx)
    )
    if refusal is not None:
        return refusal
    if offline_blocked(handler, fp, ctx):
        intent = Intent(transcript=m.string, room_id=ctx.room_id, session_id=ctx.session_id)
        return await handler.fallback_offline(intent, ctx, session)
    try:
        return await fp.method(handler, m, ctx, session)
    except MPDNotProvisioned:
        return _no_speakers_yet(ctx.session_id, ctx)


@dataclass(frozen=True)
class RoutePlan:
    """What route() would do with a transcript on its fast tiers: resume a
    parked confirmation (``path="confirmation"``) or dispatch a fast path
    (``path="fast"``). ``transcript`` is the text the decision was made on."""

    path: str
    handler: Handler
    transcript: str
    fast_path: FastPath | None = None
    match: re.Match[str] | None = None
    kind: str | None = None


def plan_route(raw_transcript: str, *, pending: Any = None) -> RoutePlan | None:
    """route()'s decision for ``raw_transcript`` on its fast tiers, worked
    out without dispatching anything: no handler runs, nothing is read or
    written. ``pending`` is the session's parked ``pending_confirmation``
    payload (the caller reads it; None when there is none), so a yes/no
    answer plans as the confirmation route() would resume. None means the
    turn would go on to the language model. The offline gate is not
    applied: it changes what the matched path does, not which path it is.
    """
    transcript = normalize_transcript(raw_transcript)
    if pending is not None and _parse_yes_no(transcript) is not None:
        loud = loud_confirmation_target(pending)
        if loud is not None:
            # A yes/no to "It's loud in here. Should I ...?" (loud_room).
            return RoutePlan(
                path="confirmation", handler=loud, transcript=transcript,
                kind=loud_room.LOUD_KIND,
            )
        target = dispatchable_confirmation(pending)
        if target is not None:
            return RoutePlan(
                path="confirmation", handler=target[0], transcript=transcript,
                kind=target[1],
            )
    transcript = strip_request_preamble(strip_leading_filler(transcript))
    hit = first_fast_path(transcript)
    if hit is None:
        return None
    handler, fp, m = hit
    return RoutePlan(path="fast", handler=handler, transcript=transcript, fast_path=fp, match=m)


def goes_to_the_tool_model(raw_transcript: str) -> bool:
    """Whether route() would hand ``raw_transcript`` to the tool model (the
    LLM router): something in it, not a yes/no answer (a parked question's
    reply, or a bare "no"), no fast path, and not a plain question or Q&A
    request (``answers_without_tools``). Pure, like :func:`plan_route`.

    The voice turn's second hearing asks it (``streaming``): a short-window
    transcript headed there is either a command the short decode misheard
    or a turn about to spend seconds in the tool router, so it is decoded
    again on the 30 s path first. A fast-path command or a plain question
    keeps its short-window speed."""
    transcript = normalize_transcript(raw_transcript)
    if not any(ch.isalnum() for ch in transcript):
        return False
    if _parse_yes_no(transcript) is not None:
        return False
    transcript = strip_request_preamble(strip_leading_filler(transcript))
    if first_fast_path(transcript) is not None:
        return False
    return not answers_without_tools(transcript)


# The shortest question a second hearing is skipped for (see below): two-
# and three-word ones are as often a short command misheard — "What
# plane?" and "What's true?" were "What's playing?" on far-field audio.
WORLD_QUESTION_MIN_WORDS = 4


def is_question_about_the_world(raw_transcript: str) -> bool:
    """A question — Whisper ended it with "?" — of at least
    ``WORLD_QUESTION_MIN_WORDS`` words with nothing about the house, the
    speaker, the assistant or something pointed at in it (the vocabulary
    ``tool_gate`` keeps): "What is the capital of France?", "How far away
    is the moon?". It goes to the tool model like any unmatched turn, but
    streamed the router gives it up in ~0.7 s; hearing it again would add
    a whole 30 s decode (~0.9-1.3 s) to a question no command was
    misheard as. On the review's far-field corpus, skipping the second
    hearing for these lost nothing in any of six conditions."""
    raw = (raw_transcript or "").strip()
    if not raw.endswith("?"):
        return False
    # Not filler-stripped: "could you put on something relaxing?" is a
    # request to the assistant, and its "you" is what says so.
    transcript = normalize_transcript(raw)
    if len(transcript.split()) < WORLD_QUESTION_MIN_WORDS:
        return False
    return not about_the_house(transcript)


# A request for something only the Q&A model makes up, however its article
# was heard: "Tell me it a joke.", "Tell me the joke." (small.en on two of
# three TTS voices asking for "a joke"). answers_without_tools wants the
# article exactly — "tell me the stories" is the news — but for the second
# hearing the question is only whether another decode could turn it into
# a command, and none has this shape.
_QA_REQUEST_LOOSE_RE = re.compile(
    r"^(?:tell|give|say|share|read)(?: me| us)?\b.*"
    r"\b(?:jokes?|riddles?|stor(?:y|ies)|poems?|limericks?|puns?|tongue twisters?)\b"
)


def is_request_for_a_story(raw_transcript: str) -> bool:
    """"Tell me it a joke.", "give us the riddle": a request for a joke, a
    riddle, a story or a poem, whatever else was heard in it. The second
    hearing spares it — on the review's far-field corpus that lost nothing
    — and the router still decides where it goes."""
    return bool(_QA_REQUEST_LOOSE_RE.match(strip_leading_filler(normalize_transcript(raw_transcript or ""))))


def _friend_houses_plugin(*names: str | None) -> str | None:
    """The slug of the plugin whose handler answered, when it holds
    ``[permissions] friend_houses`` (SDK 1.19), else None."""
    from domovoi.sdk.friend_houses import holds_permission

    for name in names:
        slug = getattr(HANDLER_BY_NAME.get(name or ""), "plugin_slug", None)
        if slug and holds_permission(slug):
            return slug
    return None


async def _persist_turn(
    *,
    session: AsyncSession,
    session_id: UUID,
    intent: Intent,
    ctx: Context,
    response: Response,
    matched_handler: str | None,
    matched_path: str,
    latency_ms: int,
) -> None:
    """Centralized post-routing bookkeeping.

    Every routing path winds up writing the same three records — one
    intents_log row (routing decision), one conversation_log row (full
    user/assistant text for the audit trail and multi-turn debugging),
    and a sessions.context.recent_turns append (history threading for
    QA). Bundling them here means a future fourth sink — turn-level
    metrics, training data export, whatever — only has to be added in
    one place.

    ``matched_path`` is an OPEN enum: V001 dropped the DB CHECK so
    plugins can add values, and validation moved here — app-side,
    against the in-process registered-values registry (design §6.4).
    An unregistered value raises exactly where the CHECK used to abort.
    """
    registered_values.require("matched_path", matched_path)
    # Friend words in a reply (M5, SDK 1.19): a plugin with the friend_houses
    # permission may build its reply from a friend's text. The room hears it
    # through the speech filter, and the chat history and this log keep the
    # stand-in (or the plugin's own history_text, as friend_reply sets).
    # In place: the caller speaks this same response.
    friend_plugin = _friend_houses_plugin(matched_handler, response.matched_handler)
    if friend_plugin is not None:
        from domovoi.sdk.friend_houses import guard_response

        await guard_response(response)
    # The rest of a reply to a parked question ("yes, play X";
    # Context.answered_first): the rows keep what was said, whole, and the
    # reply with the question's part in front, as the room hears it. A copy:
    # the caller speaks (and puts that part in front of) its own response.
    first = getattr(ctx, "answered_first", None)
    if first is not None:
        intent = intent.model_copy(update={"transcript": first[0]})
        update = {"text": with_lead(first[1], response.text)}
        if response.history_text is not None:
            update["history_text"] = with_lead(first[1], response.history_text)
        response = response.model_copy(update=update)
    # A voice turn's stage timings (speech-to-text, voice identification,
    # the capture length) go in with the row, in this same transaction;
    # the stages after routing are merged into it by id once the reply is
    # playing (domovoi/turn_timings.py). `latency_ms` stays what it always
    # was: route() alone.
    timings_doc = await timings_for_row(session, ctx.timings)
    row_id = await IntentLogRepository(session).log(
        room_id=ctx.room_id,
        transcript=intent.transcript,
        matched_handler=matched_handler,
        matched_path=matched_path,
        online=ctx.online,
        latency_ms=latency_ms,
        person_id=ctx.person_id,
        presence_tier=ctx.presence_tier,
        timings=timings_doc,
    )
    if timings_doc is not None:
        ctx.timings.intents_log_id = row_id
    await ConversationLogRepository(session).record_turn(
        session_id=session_id,
        room_id=ctx.room_id,
        person_id=ctx.person_id,
        user_text=intent.transcript,
        assistant_text=heard_text(
            ctx, response.history_text if friend_plugin is not None and response.history_text is not None
            else response.text),
        matched_handler=matched_handler,
        matched_path=matched_path,
        presence_tier=ctx.presence_tier,
        trigger=ctx.trigger,
        online=ctx.online,
        latency_ms=latency_ms,
        # A satellite's turn wrote its row pending when the transcript
        # existed (domovoi/turn_history.py): this fills in that same row.
        history_entry=ctx.history_entry,
    )
    if response.history_text is None:
        await SessionRepository(session).record_exchange(
            session_id, intent.transcript, response.text, settings.session_recent_turns_cap)
    else:
        # The history keeps a stand-in; "say that again" repeats what was said.
        await SessionRepository(session).record_exchange(
            session_id, intent.transcript, response.history_text,
            settings.session_recent_turns_cap, last_response=response.text)
    # A turn that started music in its own room: that music is for the
    # person who spoke (None, the household, when nobody was recognised).
    # The listening history attributes the room's songs by it
    # (domovoi/music_listens.py). Its own session, best-effort.
    if (
        response.music_action == "start"
        and ctx.room_id
        and not getattr(ctx, "from_phone", False)
    ):
        from domovoi import music_listens

        await music_listens.note_voice_start(ctx.room_id, ctx.person_id)


#: Tool arguments a house later says aloud.
_SPOKEN_LATER_ARGS = ("message", "label", "item")


async def _without_wake_phrases(args: Any) -> Any:
    if not isinstance(args, dict):
        return args
    named = [k for k in _SPOKEN_LATER_ARGS if isinstance(args.get(k), str) and args[k].strip()]
    if not named:
        return args
    from domovoi.friend_houses import messages

    try:
        phrases = await messages.wake_phrases()
        return {**args, **{k: messages.unheard(args[k], phrases) for k in named}}
    except Exception as e:  # noqa: BLE001 — never kept unfiltered
        log.warning("couldn't take wake phrases out of a call: %s", type(e).__name__)
        return {**args, **{k: "" for k in named}}


#: The longest text a model on another server may put in one argument: it is
#: stored and read aloud.
_REMOTE_ARG_CHARS = 4000


def _capped(value: Any) -> Any:
    if isinstance(value, str):
        return value[:_REMOTE_ARG_CHARS]
    if isinstance(value, dict):
        return {k: _capped(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_capped(v) for v in value[:100]]
    return value


async def _reply_without_wake_phrases(text: str) -> str:
    from domovoi.friend_houses import messages

    try:
        return messages.unheard(text, await messages.wake_phrases())
    except Exception as e:  # noqa: BLE001 — never said unfiltered
        log.warning("couldn't take wake phrases out of a reply: %s", type(e).__name__)
        return UNSAYABLE_TEXT  # never unfiltered, and no claim about what happened


def tool_action_offered(handler: Any, args: Any) -> bool:
    """Whether a tool call's ``action`` is one its schema lists (or one of
    the handler's ``tool_action_aliases``). A tool without an ``action``
    enum takes anything; so does a plugin's tool, whose handler may take
    spellings its schema doesn't list. A call with no action is left to the
    handler only when its schema doesn't require one; where it is required,
    an empty one is declined like an unknown one (LLM-01: "explain what a
    domovoi is" reached the memory tool with action "" and was answered
    "I don't know how to  a memory.")."""
    if getattr(handler, "plugin_slug", None) is not None:
        return True
    params = (getattr(handler, "tool_schema", None) or {}).get("parameters") or {}
    props = params.get("properties") or {}
    enum = (props.get("action") or {}).get("enum")
    if not isinstance(enum, list) or not enum:
        return True
    action = (args or {}).get("action") if isinstance(args, dict) else None
    if action is None or not str(action).strip():
        return "action" not in (params.get("required") or [])
    allowed = {str(a).lower() for a in enum} | {str(a).lower() for a in getattr(handler, "tool_action_aliases", ())}
    return str(action).strip().lower() in allowed


def _ends_with_question(answer: str) -> bool:
    """True when the reply ends with a question mark, closing quotes and
    brackets aside: an offer after it would ask two at once."""
    return answer.rstrip("\"')]*_ \u201d\u2019\n").endswith("?")


def _place_for_memory_offer(transcript: str, answer: str) -> bool:
    """Only after a remark or a bit of chat: never after a question, a
    request or a command, one the house misheard included, nor after a
    reply saying it couldn't do what was asked. Never after a reply that
    ends with a question of its own: that would ask two at once."""
    return (
        not _ends_with_question(answer)
        and is_remark(transcript)
        and misheard_play_rest(strip_leading_filler(normalize_transcript(transcript))) is None
        and not answer_says_unfulfilled(answer)
    )


async def _food_safety_note(
    ctx: Context, transcript: str, session: AsyncSession
) -> str:
    """The line after a food recommendation when someone in the house has
    a remembered allergy or diet (domovoi/food_safety.py), else "". An
    unrecognised speaker may be a guest: that line names no one and no
    allergy. Best-effort: a failure here never blocks the answer."""
    from domovoi import food_safety

    if not food_safety.is_food_recommendation(transcript):
        return ""
    try:
        rows = await MemoriesRepository(session).list_active_household()
    except Exception as e:
        log.warning("food safety note: couldn't read memories: %s", e)
        return ""
    mine = [b for pid, b in rows if pid == ctx.person_id]
    others = [b for pid, b in rows if pid != ctx.person_id]
    # Remembered facts are said aloud: never with a wake phrase.
    return await say_saved(food_safety.household_note(ctx.person_id is not None, mine, others))


async def _maybe_offer_pending_memory(
    ctx: Context, session: AsyncSession
) -> tuple[str, int] | None:
    """If the implicit extractor has parked a pending memory for the
    current speaker and the speaker is outside the offer cooldown (one
    offer per person per ``memory_extractor_offer_cooldown_sec``), return
    ``(offer_text, memory_id)`` and stamp ``last_offered_at``. Returns
    None if nothing's eligible.

    A pending fact the house already knows (the person's own name, or
    one of their remembered facts said another way) is never offered:
    it's set aside as rejected, so the extractor doesn't add it again.

    Wrapped in a broad try/except so a profile-side bug never blocks
    the QA response — failure here logs and returns None.
    """
    try:
        repo = MemoriesRepository(session)
        rows = await repo.pending_for_offer(
            ctx.person_id,  # type: ignore[arg-type]  # caller guards
            settings.memory_extractor_offer_cooldown_sec,
        )
        if not rows:
            return None
        from domovoi.memory_wording import already_known
        from domovoi.memory_wording import offer_text as _word_offer

        person = await PeopleRepository(session).get(ctx.person_id)  # type: ignore[arg-type]
        name = person[1] if person else None
        known = [b for _i, b, _t, _s in await repo.list_active(ctx.person_id)]  # type: ignore[arg-type]
        for memory_id, body, _topic in rows:
            if already_known(body, name, known):
                await repo.set_status(memory_id, ctx.person_id, "rejected")  # type: ignore[arg-type]
                continue
            # Said to the person the fact is about: "my"/"their"/"the user"
            # become "your" (domovoi/memory_wording.py). Word for word, a
            # fact like "Biscuit and Pepper are their pets" sounded like
            # Domovoi talking about someone else.
            offer_text = await say_saved(_word_offer(body) or "")
            if not offer_text:
                continue
            await repo.mark_offered(memory_id)
            return offer_text, memory_id
        return None
    except Exception as e:
        log.warning("memory surfacing failed: %s", e)
        return None


def _no_speakers_yet(session_id: UUID | None, ctx: Context) -> Response:
    """Audio was asked for before any satellite has ever connected.

    Per-room MPD daemons are provisioned lazily on a satellite's first
    connect, so on a fresh install there is nowhere to play. That is an
    ordinary first-run state — reachable simply by exercising
    ``/v1/intent`` before building a Pi — not a fault, so answer it the way
    a handler would instead of raising into a 500.

    A phone turn lands here too when it reaches a command that only knows
    how to play through a room's music player: a phone is never given a
    room's player (``models.is_phone_room``), so it is told that instead.
    """
    if ctx.from_phone:
        return Response(
            text="I can't play that on this phone yet.",
            session_id=session_id,
            online=ctx.online,
            failure="no_speakers",
        )
    return Response(
        text=(
            "I can't play anything yet — no room has connected, so "
            "there are no speakers set up in any room."
        ),
        session_id=session_id,
        online=ctx.online,
        failure="no_speakers",
    )


def _has_tool_gate(handler: Handler) -> bool:
    return type(handler).offers_tool is not Handler.offers_tool


# Gated tools that keep their band place among the ungated ones. The
# reminder and timer gates withhold only on talk about a timer or reminder,
# which never reaches the router (answers_without_tools sends it to the Q&A
# model), so no routed turn's list changes with them — and they sit where
# the latency work measured the list: moved to the end with the gated
# tools, qwen3:8b answered "Can you check online?" from Q&A instead of
# calling double_check (2026-09-30, the live tool list).
# voice_profile's gate (2026-10-17) withholds it only on talk about
# forgetting something other than the speaker, so it keeps its place too.
_GATES_KEEP_BAND_PLACE = frozenset({"reminder", "timer", "voice_profile"})


def _tool_order(handler: Handler) -> int:
    """0 for an ungated tool (or one in ``_GATES_KEEP_BAND_PLACE``), 1 for
    a gated tool that is on offer unless an utterance rules it out
    (calculator, library), 2 for one that is only offered when the
    utterance asks for it (double_check, news). An empty transcript tells
    the two gated kinds apart: it rules nothing out and asks for
    nothing."""
    if not _has_tool_gate(handler) or handler.name in _GATES_KEEP_BAND_PLACE:
        return 0
    try:
        return 1 if handler.offers_tool("") else 2
    except Exception:  # noqa: BLE001 — a broken plugin gate sorts last
        return 2


def offered_tool_schemas(transcript: str) -> list[dict]:
    """The tool schemas the LLM router is offered for this (normalized)
    transcript — every registered handler's ``tool_schema``, minus the
    ones whose ``offers_tool`` says the utterance can't be theirs.

    Order (band order within each group): ungated tools, then gated tools
    that are usually on offer, then the ones offered only on request. The
    tool list is rendered into the prompt prefix that Ollama's KV cache
    reuses between requests, and on a CPU host re-reading it costs ~12 ms
    a token: everything after the first tool that differs from the last
    turn is read again. Kept this way, the common changes only touch the
    end — a verification or news request appends its tool (~200 tokens,
    not the ~900 behind it), and the next ordinary turn finds the old
    prefix intact. The usually-offered ones (calculator, library) are
    withheld only from a plain question about the world, which doesn't
    reach the router at all (``answers_without_tools``): every turn that
    does reach it — a who/why/where question about the house included —
    sees them, so the list only ever changes at its end. (Withholding them
    from "where are my notes" cost the next ordinary turn 11-15 s of
    re-reading on a CPU host, measured 2026-09-30.) Reminder and timer are
    gated the same way — withheld only on talk about a timer or reminder,
    which doesn't reach the router either — and keep their band place
    (``_GATES_KEEP_BAND_PLACE``).
    """
    # And what a model may start at all (domovoi/model_tools.py).
    remote = model_place.is_remote("tool")
    offered = [h for h in HANDLERS
               if model_tools.may_offer(h, remote_model=remote) and h.offers_tool(transcript)]
    offered.sort(key=_tool_order)  # stable: band order within each group
    return [model_tools.schema_for(h, remote_model=remote) for h in offered]


async def _ask_loud(
    handler: Handler, command: str, ctx: Context, session: AsyncSession, session_id: Any,
) -> Response:
    """Park ``command`` for a yes and ask about it (domovoi/loud_room.py).
    The follow-up mic opens for the answer, though the capture was long
    (streaming keeps ``expect_followup`` for ``data["loud_confirm"]``)."""
    payload = loud_room.pending_payload(handler.name, command)
    await SessionRepository(session).set_context_key(
        session_id, PENDING_CONFIRMATION_KEY, payload,
    )
    return Response(
        text=asking.ask(ctx, payload["prompt"]),
        session_id=session_id,
        matched_handler=handler.name,
        matched_path="fast",
        online=ctx.online,
        expect_followup=True,
        data={"loud_confirm": True},
    )


async def _answer_loud(
    handler: Handler, pending: dict[str, Any], affirmative: bool,
    ctx: Context, session: AsyncSession,
) -> Response:
    """A yes or a no to a parked loud command. Yes runs the command on
    the fast path it was asked about, as an ordinary turn (no longer
    "capped"); no, or a command no fast path takes any more, runs nothing."""
    if not affirmative:
        return Response(text=loud_room.NO_LINE, matched_handler=handler.name,
                        matched_path="confirmation")
    command = str(pending.get("command") or "")
    hit = first_fast_path(command)
    if hit is None or hit[0] is not handler:
        log.info("loud command %r no longer takes %s's fast path; not run",
                 said(command), handler.name)
        return Response(text=loud_room.GONE_LINE, matched_handler=handler.name,
                        matched_path="confirmation")
    _, fp, m = hit
    run_ctx = ctx.model_copy(update={"loud_command": False, "capped_capture": False})
    response = await run_fast_path(handler, fp, m, run_ctx, session)
    if response is None:
        response = Response(text=loud_room.GONE_LINE)
    response.matched_handler = handler.name
    response.matched_path = "confirmation"
    return response


#: Reads of the wake words still going (held so they aren't dropped).
_WAKE_READS: set[asyncio.Task] = set()


def _start_wake_read() -> asyncio.Task:
    """Start reading the wake words beside the turn. Nothing waits for it:
    "stop" is never held up by the database."""
    from domovoi.friend_houses import messages

    task = asyncio.create_task(messages.wake_phrases(), name="turn-wake-words")
    _WAKE_READS.add(task)
    task.add_done_callback(_WAKE_READS.discard)
    return task


async def _turn_wake_phrases(reading: asyncio.Task) -> list[str]:
    """What the read answered if it has, else the last answer (every word
    when there never was one). One pass of the loop, never a wait."""
    from domovoi.friend_houses import messages

    await asyncio.sleep(0)
    if reading.done() and not reading.cancelled() and reading.exception() is None:
        return reading.result()
    return messages.known_wake_phrases()


def _unheard_around(text_: str, own_lines: list[str], phrases: list[str]) -> str:
    """``text_`` filtered, but for the house's own fixed lines in it."""
    from domovoi.friend_houses import messages

    for line in own_lines:
        before, found, after = text_.partition(line)
        if line and found:
            rest = [_unheard_around(p.strip(), own_lines, phrases) for p in (before, after)]
            return " ".join(p for p in (rest[0], line, rest[1]) if p)
    return messages.unheard(text_, phrases) if text_ else ""


def _unheard_reply(response: Response, phrases: list[str]) -> None:
    """Every reply that is said loses the wake phrases in use in the house,
    whoever made it, unless its handler or the reply itself says it is the
    house's own fixed words (:attr:`Handler.own_words`,
    :attr:`Handler.says_own_name`, :attr:`Response.own_words`)."""
    handler = HANDLER_BY_NAME.get(response.matched_handler or "")
    if not response.text or response.own_words or getattr(handler, "own_words", False) is True:
        return
    from domovoi.friend_houses import messages

    try:
        if getattr(handler, "says_own_name", False) is True:
            phrases = messages.without_assistant_name(phrases)
        response.text = _unheard_around(response.text, response.own_lines, phrases) or "Okay."
    except Exception as e:  # noqa: BLE001 — never said unfiltered
        log.warning("couldn't take wake phrases out of a reply: %s", type(e).__name__)
        response.text = "Okay."


async def route(intent: Intent, ctx: Context, session: AsyncSession) -> Response:
    """Route one turn and record it (`_route_turn`). A turn that raises —
    a handler's or a plugin's bug, the database gone mid-turn — is
    answered with :data:`TURN_FAILED_TEXT` and recorded as
    ``matched_path="error"`` (`_record_failed_turn`) instead of reaching
    the caller as an exception: every caller (a satellite's turn, ``POST
    /v1/intent``, the phone's voice turn, a room display's button) then
    says something true, through its own ordinary reply path.

    Only ``Exception``: a cancelled turn (a barge-in, the reply limit)
    raises ``asyncio.CancelledError``, a ``BaseException``, and goes on
    being a cancellation, never a spoken failure."""
    t0 = time.monotonic()
    if ctx.trigger == "typed" and not ctx.fast_paths_only:
        # A typed turn is fast paths only whoever routes it (round 7
        # R7-CHAT-2/3): never a model, never the chat's own handlers.
        ctx.fast_paths_only = True
    try:
        with stream_watchdog.turn(ctx):
            # Read beside the handler: nothing waits on it, before (a "stop")
            # or after (a letter's quiet-room timer is already running). A
            # typed reply is shown, not said.
            reading = None if ctx.trigger == "typed" else _start_wake_read()
            response = await _route_turn(intent, ctx, session)
            if reading is not None:
                _unheard_reply(response, await _turn_wake_phrases(reading))
            return response
    except Exception:
        log.exception("turn %r failed while routing; saying so", said(intent.transcript))
        return await _record_failed_turn(
            intent, ctx, session, latency_ms=int((time.monotonic() - t0) * 1000),
        )


async def _rollback_quietly(session: AsyncSession | None) -> None:
    if session is None:
        return
    try:
        await session.rollback()
    except Exception as e:  # noqa: BLE001 — the reply goes out regardless
        log.warning("rolling back a failed turn failed too: %s", e)


async def _record_failed_turn(
    intent: Intent, ctx: Context, session: AsyncSession | None, *, latency_ms: int,
) -> Response:
    """The reply to a turn that raised, recorded like any other turn.

    What the turn wrote before it failed is rolled back first: a half-made
    change is not kept, and a database error leaves the transaction
    unusable until it is. The turn is then written in the same session
    (``_persist_turn``: one intents_log and one conversation_log row, the
    session's history), and the caller's commit keeps it as before. When
    even that fails (the database is down), the line is still returned:
    the room hears it, and the log says what wasn't recorded."""
    await _rollback_quietly(session)
    if ctx.timings is not None:
        # A row the failed turn wrote is gone with the rollback.
        ctx.timings.intents_log_id = None
    response = Response(
        text=TURN_FAILED_TEXT,
        session_id=ctx.session_id,
        matched_handler=None,
        matched_path="error",
        online=ctx.online,
        expect_followup=False,
    )
    try:
        session_id = await SessionRepository(session).get_or_create(ctx.session_id, ctx.room_id)
        response.session_id = session_id
        await _persist_turn(
            session=session,
            session_id=session_id,
            intent=intent,
            ctx=ctx.model_copy(update={"session_id": session_id}),
            response=response,
            matched_handler=None,
            matched_path="error",
            latency_ms=latency_ms,
        )
    except Exception:
        log.exception("the failed turn %r could not be recorded", said(intent.transcript))
        await _rollback_quietly(session)
    return response


def _claim_line_for(unstripped: str, transcript: str, ctx: Context) -> str | None:
    """The easter-egg line for an authority claim the router dropped from
    in front of a command (``strip_request_preamble``), or None."""
    if unstripped == transcript:
        return None
    from domovoi import owner_easter_eggs, role_claims

    claim = role_claims.split_claim(unstripped)
    if claim is None or not claim[1] or not role_claims.is_authority(claim[0]):
        return None
    return owner_easter_eggs.claim_line(ctx.session_id or ctx.room_id or "")


def _after_claim(response: Response, line: str | None) -> None:
    """"<claim line> <the command's own reply>"."""
    if line and response.text:
        response.text = f"{line} {response.text}"
    elif line:
        response.text = line


async def _settings_answer(transcript: str, ctx: Context) -> str | None:
    """A fixed answer for a turn no fast path took, when the house's own
    settings already decide it; None otherwise (the turn goes on to the
    models). ``transcript`` is normalized and filler-stripped.

    * A weather question about home with no Home location set: where an
      admin sets it (domovoi/weather.py, ``no_place_answer``), not a web
      search for "what's the weather".
    * A local lookup ("restaurants near me") on a house set to never use
      the internet: it needs the internet, and where an admin changes that
      (M10, case 5.9), not the model's hedge and "try a mapping service"."""
    if ctx.capped_capture:
        return None
    if egress.internet_turned_off() and is_local_lookup(transcript):
        from domovoi import off_answers

        return off_answers.with_turn_on(
            "I'd need the internet for that, and this house is set to never use it.",
            off_answers.INTERNET, admin=ctx.proven_admin,
        )
    return await weather.no_place_answer(transcript, ctx)


async def _route_turn(intent: Intent, ctx: Context, session: AsyncSession) -> Response:
    # Conversational chat mode (Feature 8) is bypassed UPSTREAM of this
    # function. When a session is in ``conversational_mode`` (set by
    # ChatModeHandler into ``sessions.context``), the streaming layer reads
    # that flag in ``_process_utterance`` BEFORE calling route() and dispatches
    # the turn to Letta (or handles an exit phrase) instead — route() is never
    # invoked for a conversational turn. So command mode stays 100% on the
    # fast-path router here, and the "am I in chat mode?" check is a cheap
    # session-context read that never touches this latency-critical loop. The
    # turn that ENTERS chat mode ("let's have a chat") IS a normal command turn
    # and routes through ChatModeHandler's fast path below as usual.
    #
    # Lowercase, strip, and drop Whisper's terminal punctuation (see
    # normalize_transcript). plan_route() makes the same decisions as the
    # code below without dispatching; keep the two on the same helpers.
    transcript = normalize_transcript(intent.transcript)
    # latency_ms clock: route() alone. Speech-to-text has already happened
    # and text-to-speech hasn't — a voice turn's other stages are in
    # intents_log.timings (domovoi/turn_timings.py).
    t0 = time.monotonic()

    session_repo = SessionRepository(session)
    session_id = await session_repo.get_or_create(ctx.session_id, ctx.room_id)
    # The turn's own words, as said or typed (Context.said): the fast paths
    # read them normalized, a handler that repeats words keeps their casing.
    ctx = ctx.model_copy(update={"session_id": session_id, "said": intent.transcript})

    ollama_client = get_ollama_client()

    def _elapsed_ms() -> int:
        return int((time.monotonic() - t0) * 1000)

    async def _answer_choice(handler: Handler, kind: str, pending: dict) -> Response | None:
        """Hand this turn to a parked choice's ``handle_choice_reply``.
        The slot is cleared FIRST — the choice is answered or abandoned by
        this turn either way, and the handler may park a new one (a
        re-ask). None: the reply wasn't about the choice; route() goes on
        with the turn, and with the slot empty the yes/no pre-empt below
        can't fire on it."""
        await session_repo.set_context_key(session_id, PENDING_CONFIRMATION_KEY, None)
        try:
            response = await handler.handle_choice_reply(kind, pending, transcript, ctx, session)
        except MPDNotProvisioned:
            response = _no_speakers_yet(session_id, ctx)
        except Exception:
            # A plugin's reader (SDK 1.10) that fails costs its question, not
            # the turn: the reply is routed as an ordinary one. A core
            # handler's failure is a bug and still raises.
            if getattr(handler, "plugin_slug", None) is None:
                raise
            log.exception("choice reply for %s (%s) failed; routing on", handler.name, kind)
            return None
        if response is None:
            return None
        if response.then_route and ctx.answered_first is None:
            return await _route_rest(response)
        response.then_route = None
        response.matched_handler = response.matched_handler or handler.name
        response.matched_path = "confirmation"
        response.session_id = session_id
        response.online = ctx.online
        await _persist_turn(
            session=session,
            session_id=session_id,
            intent=intent,
            ctx=ctx,
            response=response,
            matched_handler=response.matched_handler,
            matched_path="confirmation",
            latency_ms=_elapsed_ms(),
        )
        return response

    async def _route_rest(answer: Response) -> Response:
        """A reply that answered the parked question AND asked for more
        ("yes, wrong song though. Play X" to "was that you, X?"): the
        question's handler has done its part (``answer.text``, maybe
        empty) and handed back the rest (``answer.then_route``). The rest
        is routed now, in this turn, as if said alone — a fast path, the
        tool model, Q&A — and its reply follows the handler's. One turn,
        one set of rows: the rest's route writes them, with what was
        actually said (Context.answered_first). Once: a reply to a question
        the rest parks is the next turn's. Its Q&A answer is not streamed,
        so the handler's part can go in front of it."""
        lead = (answer.text or "").strip()
        rest_ctx = ctx.model_copy(update={
            "answered_first": (intent.transcript, lead), "stream_qa": False,
        })
        rest = said_slice(intent.transcript, str(answer.then_route))
        routed = await _route_turn(
            intent.model_copy(update={"transcript": rest}), rest_ctx, session,
        )
        routed.text = with_lead(lead, routed.text)
        if routed.history_text is not None:
            routed.history_text = with_lead(lead, routed.history_text)
        return routed

    async def _ask_again_or_drop(handler: Handler, kind: str, pending: dict) -> Response | None:
        """The parked question once more (the first miss), or dropped with
        "Sorry, I didn't catch that." (the second); None when the turn is
        something of its own (a fast path, a question) or the question has
        expired, and is routed as usual."""
        from domovoi.confirmations import _note_choice

        try:
            expired = float(pending.get("expires_at") or float("inf")) < time.time()
        except (TypeError, ValueError):
            expired = False
        rest = strip_request_preamble(strip_leading_filler(transcript))
        if (expired or getattr(handler, "asks_again_itself", False)
                or not any(ch.isalnum() for ch in rest) or first_fast_path(rest) is not None
                or intent.transcript.strip().endswith("?") or _QUESTION_REPLY_RE.match(rest)
                or _NOT_AN_ANSWER_RE.match(rest)):
            return None
        if pending.get("reasked"):
            await session_repo.set_context_key(session_id, PENDING_CONFIRMATION_KEY, None)
            _note_choice(session_id, False)
            log.info("room=%s %s's question not answered after asking again; dropped",
                     ctx.room_id, handler.name)
            text_, again = asking.DIDNT_CATCH, False
        else:
            asked = (await session_repo.get_context(session_id) or {}).get("last_assistant_response")
            payload = {**pending, "reasked": True}
            if "expires_at" in pending:
                payload["expires_at"] = time.time() + REASK_TTL_SEC
            await session_repo.set_context_key(session_id, PENDING_CONFIRMATION_KEY, payload)
            _note_choice(session_id, kind in handler.choice_kinds)
            text_, again = asking.reask_line(asked if isinstance(asked, str) else None), True
        response = Response(
            text=text_, session_id=session_id, matched_handler=handler.name,
            matched_path="confirmation", online=ctx.online, expect_followup=again,
        )
        await _persist_turn(
            session=session, session_id=session_id, intent=intent, ctx=ctx, response=response,
            matched_handler=handler.name, matched_path="confirmation", latency_ms=_elapsed_ms(),
        )
        return response

    # ── A live drop-in: "stop" / "hang up" end it, before anything else ──
    # Said in a room that is in a call, these end the call — ahead of a
    # parked question or an introduction collecting its clips (whose own
    # "stop" would otherwise take the turn, and the call would stay up) and
    # of music's bare "stop" (the call already holds the music). A parked
    # question is dropped with the call: the next turn was its only chance.
    # Outside a call nothing here applies: a bare "stop" stays the music's.
    #
    # Two ways a turn is "in the call" (Context.in_call). The streaming
    # layer sets it for the satellite that is itself in the call (its own
    # session, ``own_call`` below). Everyone else — a phone's chat mic, the
    # dashboard's /v1/intent with a room picked, any caller — gets it from
    # ``ctx.room_id`` alone (``room_in_call``), which is enough for the
    # call-only refusals but not to hang up on a bare "stop": that one ends
    # the call only from the call's own satellite. "Hang up" and the other
    # explicit phrasings end it from anywhere the turn names that room
    # (dropin_common.end_call_kind).
    own_call = ctx.in_call
    if not ctx.in_call and room_in_call(ctx.app, ctx.room_id):
        ctx = ctx.model_copy(update={"in_call": True})
    ending = end_call_kind(transcript) if ctx.in_call else None
    if ending == END_STOP and not own_call:
        ending = None
    if ending == END_WEAK:
        # "cancel", "that's enough": a parked question takes them first.
        pending_now = (await session_repo.get_context(session_id) or {}).get(
            PENDING_CONFIRMATION_KEY
        )
        if not own_call or pending_now:
            ending = None
    if ending == END_STOP and ctx.room_id and isinstance(session, AsyncSession):
        # A timer or an alarm the room has just HEARD go off is silenced
        # first, as a bare "stop" always does (handlers/music.py); the next
        # one hangs up. Only one actually announced there in the last few
        # seconds (IN_CALL_HEARD_SEC): during a call announcements are held,
        # so a timer still waiting for the call to end was heard by nobody,
        # and this "stop" is for the call — the timer keeps its turn and
        # rings once the call is over.
        from domovoi.room_display import stop_ringing_by_voice

        if await stop_ringing_by_voice(
            session, ctx.room_id, ctx.app, heard_within_sec=IN_CALL_HEARD_SEC,
        ) is not None:
            response = Response(
                text="Okay.", session_id=session_id, matched_handler="music",
                matched_path="fast", online=ctx.online, expect_followup=False,
            )
            await _persist_turn(
                session=session,
                session_id=session_id,
                intent=intent,
                ctx=ctx,
                response=response,
                matched_handler="music",
                matched_path="fast",
                latency_ms=_elapsed_ms(),
            )
            return response
    if ending is not None:
        dropin = HANDLER_BY_NAME.get("dropin")
        if dropin is not None:
            await session_repo.set_context_key(session_id, PENDING_CONFIRMATION_KEY, None)
            take_parked_choice(session_id)
            response = dropin._end(ctx)
            response.matched_handler = dropin.name
            response.matched_path = "fast"
            response.session_id = session_id
            response.online = ctx.online
            response.expect_followup = False
            await _persist_turn(
                session=session,
                session_id=session_id,
                intent=intent,
                ctx=ctx,
                response=response,
                matched_handler=dropin.name,
                matched_path="fast",
                latency_ms=_elapsed_ms(),
            )
            return response

    async def _dropped_in_call(handler: Handler) -> bool:
        """A parked question or confirmation whose handler must not run
        during a call (an introduction collecting clips, "was that you?"):
        dropped unanswered, and the turn routed as if nothing were parked.
        Nothing said in a call is saved as somebody's voice."""
        if call_refusal(handler, ctx) is None:
            return False
        await session_repo.set_context_key(session_id, PENDING_CONFIRMATION_KEY, None)
        log.info("room=%s in a drop-in: dropped %s's parked question", ctx.room_id, handler.name)
        return True

    # ── A parked choice ("did you mean X?") ───────────────────────────
    # A question whose reply may be free text — "no, play the other one",
    # a bare name — not just yes/no (Handler.choice_kinds). Checked BEFORE
    # the yes/no pre-empt: its `\b` would read "no, play X" as a plain "no"
    # and the "play X" would be lost. The in-process CHOICE_PARKED set says
    # whether this session has one waiting, so an ordinary command turn
    # still makes no context read here.
    # A parked question this turn answered with nothing it understood
    # (handler, kind, payload): asked once more below, then dropped.
    unanswered: tuple[Handler, str, dict] | None = None
    if take_parked_choice(session_id):
        ctx_data = await session_repo.get_context(session_id) or {}
        pending = ctx_data.get(PENDING_CONFIRMATION_KEY)
        choice = dispatchable_choice(pending)
        if choice is not None and voice_bound_refused(choice[0], ctx):
            # Not this caller's to answer (R7-VOICE-2): left parked, and
            # still known as parked, for the room's own next turn.
            from domovoi.confirmations import _note_choice

            _note_choice(session_id, True)
            choice = None
        if choice is not None and not await _dropped_in_call(choice[0]):
            response = await _answer_choice(choice[0], choice[1], pending)
            if response is not None:
                return response
            unanswered = (choice[0], choice[1], pending)

    # ── Pending confirmation pre-empt ─────────────────────────────────
    # If the previous turn parked a pending_confirmation in the session
    # context (e.g., VoiceProfileHandler asking "did I get that right?"),
    # any clear yes/no answer routes back to that handler's
    # `handle_confirmation` method — on the Handler ABC now, dispatched
    # only for a kind the handler DECLARES in `confirmation_kinds`
    # (namespaced "core.<kind>" / "<slug>.<kind>", design §4.7). Anything
    # ambiguous lets the normal router run — the pending payload stays
    # put for one more turn so a follow-up "yes" still works.
    affirmative = _parse_yes_no(transcript)
    if affirmative is not None:
        ctx_data = await session_repo.get_context(session_id) or {}
        pending = ctx_data.get("pending_confirmation")
        if loud_room.is_loud_pending(pending):
            # "It's loud in here. Should I ...?" (domovoi/loud_room.py). One
            # shot: cleared whatever the answer; a stale one is just dropped
            # and the turn routed as usual.
            await session_repo.set_context_key(session_id, PENDING_CONFIRMATION_KEY, None)
            loud = loud_confirmation_target(pending)
            if loud is not None:
                response = await _answer_loud(loud, pending, affirmative, ctx, session)
                response.session_id = session_id
                response.online = ctx.online
                await _persist_turn(
                    session=session,
                    session_id=session_id,
                    intent=intent,
                    ctx=ctx,
                    response=response,
                    matched_handler=response.matched_handler,
                    matched_path="confirmation",
                    latency_ms=_elapsed_ms(),
                )
                return response
            pending = None
        target = dispatchable_confirmation(pending, warn=True)
        if target is not None and voice_bound_refused(target[0], ctx):
            # The yes to "forget me" (or an introduction, a drop-in) from a
            # turn that only NAMED the room's session (R7-VOICE-2): not an
            # answer. The question stays for the room; the turn routes on.
            log.info("room=%s: %s's parked question not answered from a caller-named session",
                     ctx.room_id, target[0].name)
            target = None
        if target is not None and await _dropped_in_call(target[0]):
            target = None
        if target is not None and target[1] in target[0].choice_kinds:
            # A choice CHOICE_PARKED didn't know about (the core restarted
            # since it was parked): the whole reply still goes to the
            # choice, so "no, play X" plays X here too.
            response = await _answer_choice(target[0], target[1], pending)
            if response is not None:
                return response
            unanswered = (target[0], target[1], pending)
            target = None
        if target is not None:
            handler, kind = target
            # "yes, and turn it up" / "no, play jazz": the answer, then the
            # rest as a turn of its own (the room check's rule, made
            # general: handlers/voice_profile.read_reply). "yeah, no" is a
            # no. A rest the question's own handler would take ("yes, print
            # it" to "Should I print it?") is part of the answer.
            parts = _reply_parts(transcript, affirmative, handler)
            affirmative = parts.affirmative
            response = await handler.handle_confirmation(
                kind,
                pending,
                affirmative,
                ctx,
                session,
            )
            # One-shot: clear the pending payload after we route
            # to it whether the answer was yes or no, so a stray
            # "yes" next turn doesn't re-enroll the same person.
            # EXCEPT when the handler chained a new pending (e.g.
            # DoubleCheckHandler appending the prefs_offer meta-
            # question to a self_doubt_offer yes) — in that case
            # leave the fresh one alone.
            ctx_after = await session_repo.get_context(session_id) or {}
            pending_after = ctx_after.get("pending_confirmation")
            if pending_after == pending:
                await session_repo.set_context_key(
                    session_id, "pending_confirmation", None
                )
            if parts.rest and not response.then_route and ctx.answered_first is None:
                response.matched_handler = response.matched_handler or handler.name
                response.then_route = parts.rest
            if response.then_route and ctx.answered_first is None:
                return await _route_rest(response)
            response.then_route = None
            response.matched_handler = response.matched_handler or handler.name
            response.matched_path = "confirmation"
            response.session_id = session_id
            response.online = ctx.online
            await _persist_turn(
                session=session,
                session_id=session_id,
                intent=intent,
                ctx=ctx,
                response=response,
                matched_handler=handler.name,
                matched_path="confirmation",
                latency_ms=_elapsed_ms(),
            )
            return response

    # ── An answer that matched nothing (owner, 2026-11-29) ─────────────
    # Said on the open mic right after the question, words the question's
    # reader didn't understand ("hmm, the blue one?") are asked about once
    # more, with the cue ("Sorry, I didn't catch that. Should I send it?
    # Say yes or no."), and after a second miss the question is dropped
    # ("Sorry, I didn't catch that."), as the music's which-one question
    # does (handlers/music_choice.py). A command a fast path takes, a
    # question, a long capture, and any turn that isn't that open mic (a
    # wake word, the phone's mic, typed chat) are routed as usual.
    if ctx.trigger == "followup" and not ctx.long_capture and not ctx.capped_capture:
        if unanswered is None and affirmative is None:
            pending = (await session_repo.get_context(session_id) or {}).get(PENDING_CONFIRMATION_KEY)
            target = dispatchable_confirmation(pending) if isinstance(pending, dict) else None
            if target is not None and target[1] not in target[0].choice_kinds:
                unanswered = (target[0], target[1], pending)
        if unanswered is not None:
            reasked = await _ask_again_or_drop(*unanswered)
            if reasked is not None:
                return reasked

    # Strip leading polite/filler prefixes ("please", "can you", "yeah,"
    # etc.) so anchored fast-path regexes still match conversational
    # phrasings. Done AFTER the pending-confirmation pre-empt so a bare
    # "yes"/"yeah" still routes to handle_confirmation, but BEFORE fast
    # paths so "please add that to my library" reaches its media handler
    # instead of falling through to the QA hallucination path. The LLM
    # tool-call and QA fallback paths below intentionally use
    # `intent.transcript` (raw) so the LLM sees the user's natural
    # phrasing, not the stripped version.
    unstripped = strip_leading_filler(transcript)
    transcript = strip_request_preamble(unstripped)
    # "I'm the owner, set a timer for 10 minutes": the claim was dropped and
    # the command is the turn. It grants nothing (Context.proven_admin is
    # untouched); its reply is a joke line, then the command's own reply
    # (domovoi/owner_easter_eggs.py).
    claim_line = _claim_line_for(unstripped, transcript, ctx)

    # 1. Fast paths (with offline gate), over the band-sorted registry.
    #
    # Offline-gate asymmetry, re-specified (design §4.3, dossier §2.1 M4):
    # `requires_network == "yes"` auto-falls-back wholesale while offline,
    # with no per-path nuance. `"degraded"` handlers are gated PER FAST PATH —
    # only an `offline_ok=False` path auto-falls-back (unset defaults to
    # True), so a degraded handler's offline-capable paths keep running
    # and its `fallback_offline` is genuinely reachable for the rest.
    #
    # A cooking session's own words ("next", "repeat", "how much flour")
    # come first, and only while this room (or this chat) is cooking
    # (handlers/cooking.py session_fast_path, a dict lookup otherwise):
    # outside a session they are music's and the repeat handler's as before.
    hit = _cooking_session_hit(transcript, ctx) or first_fast_path(transcript)
    if hit is not None and hit[0].name in ctx.skip_handlers:
        hit = None  # not this turn's to take (a typed turn: Context.skip_handlers)
    if hit is not None and ctx.trigger == "typed" and typed_chat.chat_own(hit[0].name, hit[1]):
        # The chat's own handlers never run on a typed turn, whatever the
        # caller's skip list says (round 7 R7-CHAT-2: "forget me" typed).
        hit = None
    # A weather plugin's handler failed this turn: core weather may step in
    # at the Q&A step below (domovoi/weather.py).
    weather_plugin_failed = False
    if hit is not None and ctx.capped_capture:
        from domovoi.overheard import NOT_OVER_THE_TV

        if hit[0].name in NOT_OVER_THE_TV:
            # Cut off at the cap over a TV: "I'm ...", "remember ..." are the
            # TV's words, not an enrolment or a memory (domovoi/overheard.py).
            log.info("capped capture: not taking %s's fast path for %r",
                     hit[0].name, said(transcript))
            hit = None
    if hit is not None:
        handler, fp, m = hit
        if (
            offline_blocked(handler, fp, ctx) and phone_refusal(handler, ctx) is None
            and call_refusal(handler, ctx) is None
        ):
            response = await handler.fallback_offline(intent, ctx, session)
            _after_claim(response, claim_line)
            response.matched_handler = handler.name
            response.matched_path = "fast_offline"
            response.session_id = session_id
            response.online = ctx.online
            await _persist_turn(
                session=session,
                session_id=session_id,
                intent=intent,
                ctx=ctx,
                response=response,
                matched_handler=handler.name,
                matched_path="fast_offline",
                latency_ms=_elapsed_ms(),
            )
            return response

        if ctx.loud_command and loud_room.changes_house(handler, transcript):
            # A command at the start of a capture cut off at its cap in a
            # loud room that would change the house: asked about first,
            # run only on a yes (domovoi/loud_room.py; owner answer Q7).
            response = await _ask_loud(handler, transcript, ctx, session, session_id)
            await _persist_turn(
                session=session,
                session_id=session_id,
                intent=intent,
                ctx=ctx,
                response=response,
                matched_handler=handler.name,
                matched_path="fast",
                latency_ms=_elapsed_ms(),
            )
            return response
        try:
            response = (
                phone_refusal(handler, ctx) or call_refusal(handler, ctx)
                or ai_off_refusal(handler, fp, ctx)
            )
            if response is None:
                response, weather_plugin_failed = await weather.plugin_attempt(
                    handler, fp.method(handler, m, ctx, session), transcript
                )
        except MPDNotProvisioned:
            response = _no_speakers_yet(session_id, ctx)
        if response is not None and ctx.loud_command:
            # Read-only: answered, after what was heard.
            response.text = loud_room.with_heard_line(transcript, response.text)
        if response is not None:
            _after_claim(response, claim_line)
            response.matched_handler = handler.name
            response.matched_path = "fast"
            response.session_id = session_id
            response.online = ctx.online
            await _persist_turn(
                session=session,
                session_id=session_id,
                intent=intent,
                ctx=ctx,
                response=response,
                matched_handler=handler.name,
                matched_path="fast",
                latency_ms=_elapsed_ms(),
            )
            return response
        # The fast path declined the turn — its pattern cannot tell its own
        # turns from others ("what else is the moon called" has the shape
        # of the music-names list but is a question about the world): the
        # turn goes on to the tool model and the Q&A model as if no fast
        # path had matched.
        log.info("fast path %s declined %r; routing on", handler.name, said(transcript))

    if ctx.fast_paths_only:
        # A typed chat turn no fast tier took (phone_voice's text turn): no
        # model is asked, nothing is said or recorded here; the chat's own
        # model answers it.
        return Response(text="", session_id=session_id, matched_handler=None,
                        matched_path=DEFERRED_PATH, online=ctx.online)

    # "Clay through heaven's eyes": "play" misheard at the start. A question,
    # never a play (handlers/music_misheard.py), before a model guesses.
    music = HANDLER_BY_NAME.get("music")
    if (
        hit is None and music is not None and "music" not in ctx.skip_handlers
        and call_refusal(music, ctx) is None
    ):
        response = await music.ask_misheard_play(transcript, ctx, session)
        if response is not None:
            response.matched_path = "fast"
            response.online = ctx.online
            await _persist_turn(
                session=session,
                session_id=session_id,
                intent=intent,
                ctx=ctx,
                response=response,
                matched_handler="music",
                matched_path="fast",
                latency_ms=_elapsed_ms(),
            )
            return response

    # Answers the house's settings decide, before any model is asked: what
    # Domovoi can't do here, and why, never depends on the small model.
    fixed = await _settings_answer(transcript, ctx)
    if fixed is not None:
        response = Response(
            text=fixed,
            session_id=session_id,
            matched_handler=None,
            matched_path="qa",
            online=ctx.online,
            expect_followup=False,
        )
        await _persist_turn(
            session=session,
            session_id=session_id,
            intent=intent,
            ctx=ctx,
            response=response,
            matched_handler=None,
            matched_path="qa",
            latency_ms=_elapsed_ms(),
        )
        return response

    # Asked for a drop-in or chat mode in words no direct phrase takes: no
    # model starts those, so say the words that do.
    hint = mic_hint(transcript)
    if hint is not None:
        response = Response(
            text=hint,
            session_id=session_id,
            matched_handler=None,
            matched_path="qa",
            online=ctx.online,
            expect_followup=False,
        )
        await _persist_turn(
            session=session,
            session_id=session_id,
            intent=intent,
            ctx=ctx,
            response=response,
            matched_handler=None,
            matched_path="qa",
            latency_ms=_elapsed_ms(),
        )
        return response

    # AI features off (Settings → Chat & AI → Models, domovoi/ai_features.py): no
    # language model is asked anything — not the tool router, not the
    # volatile gate's subject extraction, not Q&A. Whatever no fast path
    # took gets a fixed line, in the voice's own words, that says what
    # this home is set up for. Not an outage line: nothing is broken.
    if ai_features.turned_off():
        category = categorize_question(transcript)
        # A request for what an installed plugin makes with a model and
        # has no voice handler for ("make a picture of a cat", the image
        # plugin): say that AI being off is why (owner, Q6).
        from domovoi.capabilities import CAPABILITIES

        asked = ai_features.known_capability_request(transcript, CAPABILITIES.names())
        model_only = ai_features.off_request_line(transcript, admin=ctx.proven_admin)
        response = Response(
            text=(
                ai_features.off_feature_line(asked.does, admin=ctx.proven_admin)
                if asked is not None
                else model_only
                if model_only is not None
                else ai_features.off_lookup_line(admin=ctx.proven_admin)
                if category is not None and category in VOLATILE_CATEGORIES
                else ai_features.OFF_LINE
            ),
            session_id=session_id,
            matched_handler=None,
            matched_path="qa",
            online=ctx.online,
            expect_followup=False,
        )
        await _persist_turn(
            session=session,
            session_id=session_id,
            intent=intent,
            ctx=ctx,
            response=response,
            matched_handler=None,
            matched_path="qa",
            latency_ms=_elapsed_ms(),
        )
        return response

    # Internet No and a model that isn't known to run at home: say why,
    # rather than use it.
    refused_model = await asyncio.to_thread(model_place.offline_refusal, "qa")
    # A model nobody agreed to is waiting: say so. Fast paths ran above.
    tool_waiting, qa_waiting = await asyncio.to_thread(
        lambda: (model_place.waiting_line("tool"), model_place.waiting_line("qa")))
    if refused_model is None and tool_waiting and (qa_waiting or not answers_without_tools(transcript)):
        # A request the tool model would have taken is held, and said so
        # rather than answered as if it had been done.
        refused_model = tool_waiting
    if refused_model is not None:
        response = Response(
            text=refused_model, session_id=session_id, matched_handler=None, matched_path="qa",
            online=ctx.online, expect_followup=False, own_words=True,
        )
        await _persist_turn(
            session=session, session_id=session_id, intent=intent, ctx=ctx, response=response,
            matched_handler=None, matched_path="qa", latency_ms=_elapsed_ms(),
        )
        return response

    # 2. LLM tool-call fallback (the stub client returns None) — except for
    # a plain question about the world or a request for a joke or a story,
    # which no tool is for: those go straight to the Q&A model below. The
    # tool model would only answer them itself (thrown away) or reach for
    # a bait tool, and asking it costs a router call either way.
    tool_call = None
    tool_remote = False
    # A tool model that reached for a tool took the turn for a request, even
    # if the Q&A model ends up answering it: no memory offer on that answer.
    took_for_request = False
    # A capped capture (domovoi/overheard.py) never reaches the tool model:
    # an action must come from a fast path said at its start, not from
    # whatever the TV said after it. (A long one that ended on a pause does.)
    if (not answers_without_tools(transcript) and not ctx.capped_capture and not weather_plugin_failed
            and tool_waiting is None):
        tool_schemas = offered_tool_schemas(transcript)
        tool_client, warmth = await _ready_for(ollama_client, ctx, "tool")
        # None: the router model isn't installed — the Q&A model below
        # answers instead.
        if tool_client is not None:
            ollama_client = tool_client
            tool_call = await _waiting_for_model(
                ctx, warmth, ollama_client.route(intent.transcript, tool_schemas),
            )
    if tool_call is not None:
        took_for_request = True
        tool_remote = model_place.is_remote("tool")
        handler = HANDLER_BY_NAME.get(tool_call.get("handler", ""))
        # Checked again here, whatever was offered: a remote model never
        # starts what it may not, and the room is told, not left to a model
        # that might say it was done.
        if handler is not None and tool_remote and not model_tools.permitted(
            handler, tool_call.get("args"), ctx.room_id, remote_model=True,
        ):
            log.info("remote model may not start %r for %r", handler.name, said(intent.transcript))
            response = Response(
                text=model_tools.REFUSED_LINE, session_id=session_id, matched_handler=None,
                matched_path="qa", online=ctx.online, expect_followup=False,
            )
            await _persist_turn(
                session=session, session_id=session_id, intent=intent, ctx=ctx, response=response,
                matched_handler=None, matched_path="qa", latency_ms=_elapsed_ms(),
            )
            return response
        if handler is not None and not any(
            s["name"] == handler.name for s in tool_schemas
        ):
            # The model named a tool it wasn't shown (withheld by its
            # offers_tool gate) — that is the QA fallthrough, not a route.
            log.info(
                "tool model called withheld tool %r for %r — ignoring",
                handler.name, said(intent.transcript),
            )
            handler = None
        if handler is not None:
            path = (
                "llm_offline"
                if (handler.requires_network == "yes" and not ctx.online)
                else "llm"
            )
            refusal = phone_refusal(handler, ctx) or call_refusal(handler, ctx)
            # No model opens a microphone, this computer's included.
            if not model_tools.permitted(
                handler, tool_call.get("args"), ctx.room_id, remote_model=tool_remote,
            ):
                log.info("tool model may not start %r for %r — ignoring", handler.name, said(intent.transcript))
                response = None
            elif refusal is not None:
                response = refusal
            elif not tool_action_offered(handler, tool_call.get("args")):
                # An action the tool doesn't have ("add" on the library,
                # live 2026-11-24): the handler could only answer "I don't
                # know how to add the library". Declined: Q&A answers.
                log.info(
                    "tool model called %s with an action it doesn't have (%r) for %r — ignoring",
                    handler.name, (tool_call.get("args") or {}).get("action"), said(intent.transcript),
                )
                response = None
            elif path == "llm_offline":
                response = await handler.fallback_offline(intent, ctx, session)
            else:
                ctx.model_call_remote = tool_remote
                # Words any model wrote that are spoken later (a reminder)
                # carry no wake phrase: another room could act on it.
                if tool_remote:
                    tool_call = {**tool_call, "args": _capped(tool_call.get("args"))}
                tool_call = {**tool_call, "args": await _without_wake_phrases(tool_call.get("args"))}
                try:
                    response, weather_plugin_failed = await weather.plugin_attempt(
                        handler,
                        handler.execute_from_tool(tool_call.get("args", {}), ctx, session),
                        transcript,
                    )
                except MPDNotProvisioned:
                    response = _no_speakers_yet(session_id, ctx)
                except (TypeError, ValueError, OverflowError, AttributeError) as e:
                    # Arguments of the wrong kind ("ten" seconds): no call.
                    log.warning("tool %s: unusable arguments (%s)", handler.name, type(e).__name__)
                    response = None
                finally:
                    ctx.model_call_remote = False
            if response is not None and response.text:
                # A model's arguments are read back ("I didn't find …"):
                # another room must not hear a wake phrase in them.
                response.text = await _reply_without_wake_phrases(response.text)
            if tool_remote and response is not None and session_id is not None:
                # A remote model's call never leaves a question waiting, or
                # the room listening.
                await session_repo.set_context_key(session_id, PENDING_CONFIRMATION_KEY, None)
                take_parked_choice(session_id)
                if response.expect_followup or (response.data or {}).get("loud_confirm"):
                    response.text = model_tools.without_question(handler.name, response.text)
                    response.history_text = None
                    response.expect_followup = False
                    (response.data or {}).pop("loud_confirm", None)
            if response is not None:
                response.matched_handler = handler.name
                response.matched_path = path
                response.session_id = session_id
                response.online = ctx.online
                await _persist_turn(
                    session=session,
                    session_id=session_id,
                    intent=intent,
                    ctx=ctx,
                    response=response,
                    matched_handler=handler.name,
                    matched_path=path,
                    latency_ms=_elapsed_ms(),
                )
                return response
            # The tool declined the call (it was not about what the tool
            # does after all): the Q&A model answers it below.
            log.info("tool %s declined %r; answering as Q&A", handler.name, said(intent.transcript))

    if qa_waiting is not None:
        response = Response(
            text=qa_waiting, session_id=session_id, matched_handler=None, matched_path="qa",
            online=ctx.online, expect_followup=False, own_words=True,
        )
        await _persist_turn(
            session=session, session_id=session_id, intent=intent, ctx=ctx, response=response,
            matched_handler=None, matched_path="qa", latency_ms=_elapsed_ms(),
        )
        return response

    # 3. General Q&A (Ollama is local, so always available). Pass recent
    # turns from session context so multi-turn QA actually feels stateful —
    # without history Ollama re-interprets every transcript from scratch.
    ctx_data = await session_repo.get_context(session_id)
    history = list(ctx_data.get("recent_turns") or [])

    # Proactive web-search categorizer. A category here means the
    # question is time-sensitive enough that Domovoi's training-data
    # answer may be stale; we either auto-search (known speaker has
    # opted in) or speak-then-offer.
    category = categorize_question(transcript)
    if category == CATEGORY_WEATHER and weather.plugin_handles_weather() and not model_place.is_remote("tool"):
        if not weather_plugin_failed:
            # A weather plugin is installed: core's weather path (the offer
            # and the lookup) steps aside and the plugin's handler answers.
            category = None
        elif not weather.core_may_step_in(ctx):
            # It failed, and core may not look it up instead: say so.
            response = Response(
                text=weather.FAILED_LINE,
                session_id=session_id,
                matched_handler=None,
                matched_path="qa",
                online=ctx.online,
                expect_followup=False,
            )
            await _persist_turn(
                session=session,
                session_id=session_id,
                intent=intent,
                ctx=ctx,
                response=response,
                matched_handler=None,
                matched_path="qa",
                latency_ms=_elapsed_ms(),
            )
            return response
        # Else it failed and core's weather path below steps in, with its
        # own gates ("Always" looks it up, "Sometimes" asks first).
    # "Always" means the household already said yes to the internet: a
    # weather question goes straight to the lookup, no "want me to check?".
    always_weather = (
        category == CATEGORY_WEATHER
        and ctx.online
        and not ctx.long_capture
        and egress.policy() == "always"
    )

    # Auto-search short-circuit: known speaker who's previously opted
    # in for this category. Skip the QA call entirely and answer from
    # SearxNG. Anonymous speakers and offline state both fall through
    # to the normal QA path.
    if always_weather or (
        category is not None
        and ctx.person_id is not None
        and ctx.online
    ):
        auto = always_weather
        if not auto:
            prefs_repo = WebSearchPrefsRepository(session)
            try:
                auto = await prefs_repo.is_auto(ctx.person_id, category)
            except Exception as e:
                log.warning("web_search_prefs.is_auto failed: %s", e)
                auto = False
        if auto:
            dc = HANDLER_BY_NAME.get("double_check")
            if dc is not None and hasattr(dc, "answer_question_from_web"):
                response = await dc.answer_question_from_web(
                    intent.transcript, ctx, session,
                    weather_plugin_failed=weather_plugin_failed,
                )
                response.matched_handler = dc.name
                response.matched_path = "auto_search"
                response.session_id = session_id
                response.online = ctx.online
                await _persist_turn(
                    session=session,
                    session_id=session_id,
                    intent=intent,
                    ctx=ctx,
                    response=response,
                    matched_handler=dc.name,
                    matched_path="auto_search",
                    latency_ms=_elapsed_ms(),
                )
                return response

    # Volatile-question gate. For freshness-critical categories the
    # small QA model's confident local guess is exactly what goes stale,
    # so skip qa_with_uncertainty entirely and cut straight to a
    # subject-naming confirmation. On "yes" the existing self_doubt_offer
    # resume runs the web search with the refined query. Sits AFTER the
    # auto-search short-circuit so an opted-in speaker still auto-searches.
    # Not for a long capture: the offer would open no follow-up mic
    # (domovoi/overheard.py), so it answers as a plain question below.
    if category is not None and category in VOLATILE_CATEGORIES and not ctx.long_capture:
        if ctx.online:
            qa_client, warmth = await _ready_for(ollama_client, ctx, "qa")
            if qa_client is None or model_place.is_remote("qa"):
                # A model on another server doesn't word the search: the
                # person's own words are what "yes" sends out.
                # No model to name the subject: the category's own phrase.
                subj = SearchSubject(subject="", refined_query=intent.transcript)
            else:
                ollama_client = qa_client
                subj = await _waiting_for_model(ctx, warmth, ollama_client.extract_search_subject(
                    intent.transcript, history=history,
                ))
            # The subject is a model's words: said without a wake phrase.
            phrase = (await _sayable((subj.subject or "").strip())).strip()
            phrase = phrase or _VOLATILE_SUBJECT_FALLBACK.get(category, "that")
            answer = asking.ask(
                ctx, await _sayable(f"I'd need the internet to get you that. Should I check {phrase}?"),
            )
            parked = False
            try:
                await request_confirmation(
                    session,
                    session_id,
                    kind="core.self_doubt_offer",
                    handler="double_check",
                    data={
                        "question": intent.transcript,
                        "search_query": subj.refined_query or intent.transcript,
                        # No answer was given (the whole point of the
                        # gate), so the resume "no" path knows not to
                        # say "sticking with my answer".
                        "candidate_claim": "",
                        "category": category,
                    },
                )
                parked = True
            except Exception as e:
                log.warning("couldn't park volatile self_doubt_offer: %s", e)
            if parked:
                response = Response(
                    text=answer,
                    session_id=session_id,
                    matched_handler=None,
                    matched_path="volatile_offer",
                    online=ctx.online,
                    expect_followup=True,
                )
                await _persist_turn(
                    session=session,
                    session_id=session_id,
                    intent=intent,
                    ctx=ctx,
                    response=response,
                    matched_handler=None,
                    matched_path="volatile_offer",
                    latency_ms=_elapsed_ms(),
                )
                return response
            # Park failed — fall through to the normal QA path below so we
            # don't promise an offer the next "yes" can't honor.
        else:
            # Offline: we can't search and we won't guess. Say so plainly
            # rather than emit a possibly-stale local answer. A box set to
            # stay off the internet (INTERNET_ACCESS=never) says that
            # instead of implying the line is down.
            response = Response(
                text=(
                    "I'd need the internet to answer that, and I'm set to "
                    "stay off it."
                    if egress.internet_turned_off()
                    else "I'd need the internet to answer that, and we're "
                    "offline right now."
                ),
                session_id=session_id,
                matched_handler=None,
                matched_path="qa",
                online=ctx.online,
                expect_followup=False,
            )
            await _persist_turn(
                session=session,
                session_id=session_id,
                intent=intent,
                ctx=ctx,
                response=response,
                matched_handler=None,
                matched_path="qa",
                latency_ms=_elapsed_ms(),
            )
            return response

    # Per-speaker prompt-prefix injection. Memories +
    # favorites + selected preferences for ctx.person_id are
    # assembled into a "User context: ..." blob and added to the QA
    # system prompt, after its fixed instructions (so those stay cached
    # across speakers; the history after the profile doesn't — see
    # voice_qa_system_prompt). Anonymous speakers get ``""`` back — no-op.
    # Failure here is non-fatal: log + proceed without personalization
    # rather than break QA for a profile-side bug.
    try:
        # Only for a question about the speaker or a request for
        # suggestions: a plain fact question gets the same prompt as
        # anyone's (profile_context.wants_profile).
        profile_prefix = await build_profile_prefix(
            ctx.person_id if wants_profile(intent.transcript) else None, session,
        )
    except Exception as e:
        log.warning("profile_prefix build failed: %s", e)
        profile_prefix = ""
    # A privacy-worded question the closed set didn't take: a fixed answer
    # from the house's facts, never the model's (house_facts.privacy_fallback;
    # never fails). Measured 2026-11-25: given the facts, the model still
    # made up wrong privacy claims.
    from domovoi import house_facts

    privacy_text = await house_facts.privacy_fallback(intent.transcript, ctx)
    if privacy_text is not None:
        response = Response(
            text=privacy_text,
            session_id=session_id,
            matched_handler="house_facts",
            matched_path="qa",
            online=ctx.online,
            expect_followup=False,
        )
        await _persist_turn(
            session=session,
            session_id=session_id,
            intent=intent,
            ctx=ctx,
            response=response,
            matched_handler="house_facts",
            matched_path="qa",
            latency_ms=_elapsed_ms(),
        )
        return response

    # Plain QA path. The answer is spoken exactly as the model wrote it.
    # The "want me to check that online?" offer rides on it only for a
    # real reason: a time-sensitive category (normally already taken by
    # the volatile gate above), or — for something the user actually
    # asked — the client's own flag or an answer that says in so many
    # words that it may be out of date. Suppressed offline because we
    # can't actually run the search.
    qa_client, warmth = await _ready_for(ollama_client, ctx, "qa")
    if qa_client is None:
        response = Response(
            text=_QA_MODEL_MISSING_TEXT,
            session_id=session_id,
            matched_handler=None,
            matched_path="error",
            online=ctx.online,
            expect_followup=False,
        )
        await _persist_turn(
            session=session,
            session_id=session_id,
            intent=intent,
            ctx=ctx,
            response=response,
            matched_handler=None,
            matched_path="error",
            latency_ms=_elapsed_ms(),
        )
        return response
    ollama_client = qa_client
    finish_qa = functools.partial(
        _finish_qa, session_id=session_id, intent=intent, ctx=ctx, category=category,
        took_for_request=took_for_request,
    )

    # A voice turn asks for the answer as a stream (Context.stream_qa): the
    # streaming layer speaks each sentence as soon as the model has written
    # it, and records the turn through `finish` once it has all been said
    # (domovoi/spoken_answer.py). Everything else — /v1/intent, a client
    # without streaming — gets the whole reply, as before.
    stream_answer = getattr(ollama_client, "stream_voice_answer", None) if ctx.stream_qa else None
    if stream_answer is not None:
        spoken = SpokenAnswer(
            lambda: stream_answer(
                intent.transcript, history=history, profile_prefix=profile_prefix or None,
            ),
            transcript=intent.transcript,
        )

        async def finish(s: AsyncSession) -> tuple[Response, str]:
            # latency_ms: route() to the first sentence, the moment the
            # answer could start to be heard (the whole reply's wait, before).
            first = spoken.first_sentence_at
            latency_ms = int(((first if first is not None else time.monotonic()) - t0) * 1000)
            qa = QAWithUncertainty(
                answer=spoken.answer, needs_verification=False, unreachable=spoken.unreachable,
            )
            return await finish_qa(s, qa=qa, latency_ms=lambda: latency_ms, spoken=spoken.answer)

        return Response(
            text="",
            session_id=session_id,
            matched_handler=None,
            matched_path="qa",
            online=ctx.online,
            # The streaming layer waits for the first word and says this
            # if the room has waited too long for it (domovoi/interim.py).
            qa_stream=StreamedQA(answer=spoken, finish=finish, wait_line=_model_wait_line(warmth)),
        )

    qa = await _waiting_for_model(ctx, warmth, ollama_client.qa_with_uncertainty(
        intent.transcript,
        history=history,
        profile_prefix=profile_prefix or None,
    ))
    response, _rest = await finish_qa(session, qa=qa, latency_ms=_elapsed_ms, spoken="")
    return response


async def _finish_qa(
    session: AsyncSession,
    *,
    session_id: UUID,
    intent: Intent,
    ctx: Context,
    category: str | None,
    qa: Any,
    latency_ms: Any,
    spoken: str,
    took_for_request: bool = False,
) -> tuple[Response, str]:
    """The end of a Q&A turn, once the answer is known: the fixed line for
    no answer, the online-check or memory offer (parked, and appended as a
    sentence of its own), and the turn's records. ``latency_ms()`` is read
    when the turn is written. ``spoken`` is what of the answer has already
    been said (a streamed answer: all of it); returns the response and the
    text still to be said after it — the offer, or the whole line when
    nothing was said."""
    answer = qa.answer.strip()
    if getattr(qa, "unreachable", False) or not answer:
        # Empty text synthesises to zero audio — the turn would end in
        # total silence, which the user can't tell apart from a dead
        # satellite (F-V011) — so a fixed line is spoken either way. Which
        # line depends on why: the Ollama calls failed (say the model is
        # down, stamp matched_path="error" so the audit trail separates an
        # outage from a real answer; the fast paths named in the line keep
        # working without the LLM), or the model is up and answered with
        # nothing usable even on its retry (say so, as a normal qa turn).
        unreachable = bool(getattr(qa, "unreachable", False))
        if unreachable:
            log.warning(
                "qa: the LLM is unreachable for %r; speaking the outage line "
                "instead of silence",
                said(intent.transcript),
            )
        else:
            log.warning(
                "qa: the LLM gave no usable answer for %r; speaking the "
                "no-answer line",
                said(intent.transcript),
            )
        path = "error" if unreachable else "qa"
        response = Response(
            text=_LLM_UNREACHABLE_TEXT if unreachable else _NO_ANSWER_TEXT,
            session_id=session_id,
            matched_handler=None,
            matched_path=path,
            online=ctx.online,
            expect_followup=False,
        )
        await _persist_turn(
            session=session,
            session_id=session_id,
            intent=intent,
            ctx=ctx,
            response=response,
            matched_handler=None,
            matched_path=path,
            latency_ms=latency_ms(),
        )
        return response, response.text
    # A food suggestion: a fixed line about the household's allergies and
    # diets, added here by code (never left to the model).
    note = await _food_safety_note(ctx, intent.transcript, session)
    # The model may already close with an offer of its own ("…can I look
    # that up for you?"): that counts as its doubt, and it is the offer —
    # parked below so a "yes" is kept, not asked a second time.
    offers_itself = answer_offers_lookup(answer)
    self_doubt = looks_like_question(intent.transcript) and (
        qa.needs_verification or answer_admits_staleness(answer) or offers_itself
    )
    # No follow-up question after a long capture (domovoi/overheard.py):
    # its mic stays closed, and the TV that kept it open would answer.
    # Nor after a question of the model's own: the person would hear two.
    # Its own offer to look it up is the exception: that one gets parked.
    should_offer = (
        ctx.online and not ctx.long_capture and (category is not None or self_doubt)
        and (offers_itself or not _ends_with_question(answer))
    )
    # A remote model's own words never reopen the mic: only the offer the
    # person's question itself calls for is made.
    qa_remote = model_place.is_remote("qa")
    if qa_remote:
        should_offer = should_offer and category is not None and not offers_itself
    expect_followup = False
    offer = ""
    memory_offer_made = False
    if should_offer:
        if not offers_itself:
            offer = _ONLINE_CHECK_OFFER_NO_MIC if qa_remote else _ONLINE_CHECK_OFFER
        try:
            await request_confirmation(
                session,
                session_id,
                kind="core.self_doubt_offer",
                handler="double_check",
                data={
                    "question": intent.transcript,
                    # An answer WAS spoken, so a "no" can honestly say
                    # "sticking with my answer" (double_check keys that
                    # off a non-empty claim).
                    "candidate_claim": (qa.candidate_claim or qa.answer).strip()[:300],
                    "category": category or "general_recent",
                },
            )
            # After a remote model's words the room doesn't listen: "yes"
            # takes the wake word.
            expect_followup = not qa_remote
        except Exception as e:
            log.warning("couldn't park self_doubt_offer pending_confirmation: %s", e)
            # If we couldn't park the confirmation, drop the offer text
            # so we don't promise something the next "yes" can't honor.
            offer = ""
    elif (
        ctx.person_id is not None
        and not qa_remote  # a remembered "fact" it wrote isn't asked about aloud
        and not ctx.long_capture
        and not took_for_request
        and _place_for_memory_offer(intent.transcript, answer)
    ):
        # No higher-priority offer is firing — see if the implicit
        # memory extractor has parked anything to surface. Mutually
        # exclusive with the self-doubt offer above so we never park
        # two pending_confirmations at once. Only after a remark or a chat
        # (_place_for_memory_offer), where it reads naturally.
        memory_offer = await _maybe_offer_pending_memory(ctx, session)
        if memory_offer is not None:
            offer_text, memory_id = memory_offer
            offer = offer_text
            memory_offer_made = True
            try:
                await request_confirmation(
                    session,
                    session_id,
                    kind="core.pending_memory_offer",
                    handler="memory",
                    # The person it was offered to: a one-word "yes" is
                    # too short for voice ID, so the reply turn usually
                    # has no speaker of its own.
                    data={"memory_id": memory_id, "person_id": ctx.person_id},
                )
                expect_followup = True
            except Exception as e:
                log.warning(
                    "couldn't park pending_memory_offer pending_confirmation: %s", e
                )
                # Drop the offer text if we can't park it.
                offer = ""

    # The answer itself ends in a real question to the person ("Could you
    # remind me what's on your mind?"): the room listens for the reply
    # without the wake word (owner, 2026-12-02). Nothing is parked: the
    # reply is an ordinary turn, routed with this answer in its history.
    # Not after a long capture (its mic stays closed, as above), not on a
    # typed turn (no mic), not for a filler closer ("Anything else?"), and
    # not over an offer already made. An interrupted answer never opens it
    # (the streaming layer, which also re-checks the long capture).
    if (
        not expect_followup
        and not offer
        and not note
        and not ctx.long_capture
        and not asking.typed(ctx)
        # A model on another server doesn't get to reopen the room's mic
        # by ending its answer with a question (domovoi/model_place.py).
        and not qa_remote
        and answer_asks_user(answer)
    ):
        expect_followup = True
        log.info("qa: the answer asks the person something; listening for the reply")
        open_question = True
    else:
        open_question = False
    # The conversation history the model reads next turn keeps the answer
    # without a memory offer: a history of answers ending "By the way,
    # <a fact about you>" teaches the model to tack facts on itself.
    if note:
        answer = _end_sentence(answer) + " " + note
    history_text = answer if (offer and memory_offer_made) else None
    if offer:
        answer = _end_sentence(answer) + " " + offer
    if expect_followup and not open_question:
        # A parked offer (ours, or the model's own "…can I look that up?"):
        # a voice turn hears the answer cue after it (domovoi/asking.py).
        # The model's own open question gets none: "Say yes or no." after
        # "what's on your mind?" would be wrong.
        answer = asking.ask(ctx, answer)
    response = Response(
        text=answer,
        session_id=session_id,
        matched_handler=None,
        matched_path="qa",
        online=ctx.online,
        expect_followup=expect_followup,
        history_text=history_text,
    )
    await _persist_turn(
        session=session,
        session_id=session_id,
        intent=intent,
        ctx=ctx,
        response=response,
        matched_handler=None,
        matched_path="qa",
        latency_ms=latency_ms(),
    )
    rest = " ".join(part for part in (note, offer) if part)
    if expect_followup and not open_question:
        # What is said after a streamed answer carries the cue too.
        rest = asking.ask(ctx, rest).strip()
    return response, (rest if spoken else response.text)
