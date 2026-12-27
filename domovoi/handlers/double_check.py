"""DoubleCheckHandler — claim verification via SearxNG + Ollama.

The flow when a user says "are you sure?" / "double check that" /
"verify that" right after the bot's previous response:

    1. Pull `last_assistant_response` from sessions.context (populated
       by SessionRepository.record_exchange on every routed turn).
    2. Ask Ollama to extract one verifiable factual claim from that
       response. Many responses have nothing to check ("OK, playing
       music." / "It's 3 PM." / "I don't know.") — we reply gracefully
       in those cases.
    3. Query SearxNG for the claim (locally hosted metasearch — see
       `docker-compose.yml` `searxng` service).
    4. Re-prompt Ollama with the claim + top search results to render
       a verdict: CONFIRMED / REFUTED / AMBIGUOUS, with a short reason
       and a source URL.
    5. Speak the verdict in voice-friendly form. URLs are saved into
       Response.data for the audit trail rather than read aloud.

Risk callouts the prompts try to mitigate:
* The LLM rubber-stamping its own previous claim when results are
  ambiguous — the verifier prompt explicitly demands "AMBIGUOUS" for
  weak evidence.
* Multi-claim responses — v1 picks the first claim only. The
  extraction prompt asks for ONE claim, the most concrete one. Adding
  multi-claim summarization is a clean follow-up.

Network: `requires_network="yes"` because SearxNG aggregates public
search engines. `fallback_offline` returns a graceful "I can't check"
rather than hallucinating a verdict — explicitly NEVER claim
something is verified when offline.
"""

from __future__ import annotations

import asyncio

import logging
import re

from sqlalchemy.ext.asyncio import AsyncSession

from domovoi import model_place
from domovoi import egress
from domovoi import ai_features, asking, weather
from domovoi.uncertainty import CATEGORY_WEATHER, categorize_question
from domovoi.clients.ollama import get_ollama_client
from domovoi.clients.searxng import SearchOutcome, SearchResult, get_searxng_client
from domovoi.config import settings
from domovoi.db.repositories import SessionRepository, WebSearchPrefsRepository
from domovoi.confirmations import request_confirmation
from domovoi.handlers.base import FastPath, Handler, HandlerDisplay
from domovoi.models import Context, Intent, Response

# Threshold of yeses in a category before Domovoi offers "want me to
# always check these?". Conservative default — see the user-facing
# rationale at the top of V010__web_search_prefs.sql.
AUTO_SEARCH_OFFER_THRESHOLD = 3

log = logging.getLogger(__name__)


# ─── Replies when the search never ran ────────────────────────────────────
# "I checked online but couldn't find ..." is only true when a search
# actually ran and came back empty (status "no_results"). Before 2026-10 a
# stopped SearXNG container produced that same sentence, which sent
# households looking for an answer that was never searched for.
_UNREACHABLE_REPLY = (
    "I can't search the web right now — my search helper isn't running."
)
_ERROR_REPLY = (
    "I couldn't reach my search helper just now. Try again in a moment."
)
# SearXNG answered, but the public engines behind it didn't (a CAPTCHA, a
# timeout, the line just dropped): nothing was really searched.
_ENGINES_FAILED_REPLY = (
    "My search engines didn't answer just now. Try again in a moment."
)
_OFFLINE_REPLY = "I can't check that right now — I don't have internet."

# The "start it" hint is logged once per process, not on every question.
_UNREACHABLE_LOGGED = False


def _offline_reply(*, admin: bool = False) -> str:
    """The can't-check reply while there's no internet: today's wording,
    or the turned-off one when the box is set to stay off the internet
    (``admin``: the turn's ``Context.proven_admin``, words only)."""
    if egress.internet_turned_off():
        return egress.spoken_offline_reply("check that", admin=admin)
    return _OFFLINE_REPLY


def _unsearched_reply(status: str, *, admin: bool = False) -> str | None:
    """The reply for a search that never ran, or None when it did run
    (``ok`` / ``no_results``: the caller's own wording applies)."""
    if status == "internet_off":
        return egress.spoken_offline_reply("check that", admin=admin)
    if status == "unreachable":
        return _UNREACHABLE_REPLY
    if status == "error":
        return _ERROR_REPLY
    if status == "engines_failed":
        return _ENGINES_FAILED_REPLY
    return None


def _searched(response: Response) -> bool:
    """Whether a web answer came from a search that really ran (results,
    or a genuine nothing). A reply saying no search happened must not
    carry the "do this automatically?" offer."""
    status = (response.data or {}).get("search_status")
    return status is None or status in ("ok", "no_results")


# ─── Fast-path regexes ────────────────────────────────────────────────────
# Anchored to clear verification triggers — must NOT poach phrasings
# like "are you sure you want to do that?" (different intent) or
# "verify the timer" (different handler). The leading "(?:can|could)
# you" optional, "is/are that/this" optional in the middle, etc.

_VERIFY_RE = re.compile(
    r"^(?:"
    r"(?:can |could |would )?you (?:double[- ]?check|verify|fact[- ]?check) (?:that|this|it)?"
    r"|double[- ]?check (?:that|this|it)?"
    r"|verify (?:that|this|it)"
    r"|fact[- ]?check (?:that|this|it)?"
    r"|are you sure(?: about that)?"
    r"|is that (?:right|correct|true|accurate)"
    r"|really\??"
    r")$"
)

# "is it true that <claim>" states the claim itself — verify THAT, not
# the previous response. Anchored on the full opener so "is it true"
# alone (a follow-up about what was just said) still takes _VERIFY_RE's
# route via the LLM, and so no other yes/no question can match. Added
# 2026-09-15: without it, qwen2.5:14b reads the utterance as a plain
# question once the routing prompt says "a question is not a claim".
_VERIFY_CLAIM_RE = re.compile(r"^is it (?:true|right|correct) that (.+)$")

# Words a verification request carries. Used by ``offers_tool`` to keep
# the double_check schema OUT of the LLM router's tool list for
# utterances that can't be asking for a check (see the method). An
# over-match is not free: adding the tool changes the router's prompt, so
# the tool model re-reads the schema on that turn. The everyday words —
# sure, true, right, correct, real, fact, source, check — count only in
# the phrases that ask for a check ("are you sure", "is that right",
# "fact check", "what's your source", "check that"); bare, they matched
# "tell me a fun fact", "make sure", "the right song", "remind me to
# check the oven". "really", "actually" and "bet" are gone: they are
# filler far more often than doubt. Doubt said outright ("that can't be
# right") and a request to look it up ("check online", "google it") stay:
# withheld, qwen3:8b answered those from its own knowledge instead of
# checking (measured 2026-09-30 against the live tool list).
_VERIFY_CUE_RE = re.compile(
    r"\b(?:"
    r"verif\w*|truth\w*|incorrect|wrong|accura\w*|confirm\w*|certain"
    r"|legit\w*|trust\w*|believ\w*|lie|lying|liar|prove|proof"
    r"|mistake\w*|doubt\w*|kidding|serious\w*|positive|hallucinat\w*"
    r"|look (?:that|this|it) up|made (?:that|this|it) up"
    r"|(?:can'?t|cannot|can not|couldn'?t|could not) (?:possibly )?be"
    r" (?:true|right|correct|real|accurate)"
    r"|(?:check|look|search)\w*(?: \w+){0,3}? (?:online|on the (?:web|internet))"
    r"|google (?:it|that|this)"
    r"|(?:double|fact|re)[- ]?check\w*"
    r"|check(?:ed|ing)? (?:that|this|it|again|your|what|whether|if|on that)"
    r"|(?:are|were) you (?:\w+ )?(?:sure|right|correct)|you sure|not so sure"
    r"|not sure (?:about |of )?(?:that|this|it)"
    r"|(?:is|was|isn't|wasn't|that's|thats|it's|its) (?:\w+ ){0,2}?"
    r"(?:true|right|correct|real|accurate|a fact)"
    r"|not (?:true|right|correct|real)|sound\w* (?:\w+ )?(?:right|true|correct|off)"
    r"|for real|(?:your|what's the|whats the|what is the|cite|any) sources?"
    r")\b"
    r"|^(?:really|seriously|no way)$"
)


# A `claim` argument that states no claim: the tool model copied the
# request itself into it — "That can't be right." → claim "That can't be
# right.", "Check online." → "Check online", "fact check what you just said"
# → "what you just said" (qwen3:8b, 2026-09-30, the live tool list). Searched
# as written, that verifies nothing; it means "check what you just said", so
# the handler verifies its previous response instead. Short on purpose (at
# most 6 words for the first two): "it is not true that the great wall is
# visible from space" is a claim, and is searched.
_REFERS_BACK_RE = re.compile(
    r"^(?:(?:can|could|would) you |please |go )*"
    r"(?:double[- ]?check|fact[- ]?check|re[- ]?check|check|verify|look|search|google)\w*"
    r"(?: (?:that|this|it|up|again|online|the (?:web|internet)|on the (?:web|internet)|for me))*$"
    r"|^(?:that|this|it|that's|thats|it's|its)(?: (?:is|was))? ?"
    r"(?:can'?t|cannot|can not|couldn'?t|could not|isn'?t|is not|wasn'?t|was not|not|doesn'?t|does not)\b"
    r"|\bwhat you (?:just )?(?:said|told me)\b"
    r"|\byour (?:last |previous )?(?:answer|response|reply)\b"
    r"|\b(?:the )?(?:last|previous) (?:answer|response|reply|thing you said)\b"
)


def _log_unreachable_once(client: object) -> None:
    global _UNREACHABLE_LOGGED
    if _UNREACHABLE_LOGGED:
        return
    _UNREACHABLE_LOGGED = True
    url = getattr(client, "base_url", None) or settings.searxng_url
    log.warning(
        "SearXNG isn't answering at %s; start it with "
        "`docker compose up -d searxng` (from domovoi/), or answer Yes or "
        "Sometimes in Settings → Privacy → Internet and Domovoi starts it",
        url,
    )


def _claim_refers_back(claim: str) -> bool:
    """Whether a tool call's ``claim`` is really "what you just said" (see
    ``_REFERS_BACK_RE``) rather than a statement to look up."""
    norm = " ".join(claim.lower().strip().strip(".,!?\"'").split())
    if not norm:
        return True
    if _VERIFY_RE.match(norm):
        return True
    m = _REFERS_BACK_RE.search(norm)
    if m is None:
        return False
    if m.start() == 0 and len(norm.split()) > 6:
        # A long statement that merely begins like doubt ("it is not true
        # that ...") is a claim of its own.
        return False
    return True


# ─── Prompts ──────────────────────────────────────────────────────────────

_EXTRACT_SYSTEM_PROMPT = (
    "You are a fact-checking assistant. Given an assistant's previous "
    "spoken response, extract ONE specific factual claim from it that "
    "could be verified by web search. Output ONLY the claim, as a "
    "single declarative sentence — no prefix, no quotes, no "
    "explanation. If the response contains nothing factually verifiable "
    "(greetings, opinions, system status, refusals, time-of-day, "
    "subjective comments), output exactly the single word: NONE"
)

_ANSWER_FROM_SOURCES_SYSTEM_PROMPT = (
    "You are a voice assistant answering a question using ONLY the "
    "search results provided. Output in this exact format with each "
    "field on its own line:\n"
    "ANSWER: <one or two short conversational sentences answering the "
    "question, suitable to be spoken aloud. No markdown. No URLs in "
    "this field.>\n"
    "SOURCE: <one URL from the results that best supports the answer, "
    "or NONE>\n"
    "\n"
    "Units: the user is in the United States and expects US units — "
    "temperatures in Fahrenheit, not Celsius. If a source gives a "
    "temperature in Celsius, CONVERT it to Fahrenheit (F = C * 9/5 + 32) "
    "before answering. Always state the unit, and NEVER copy a number from "
    "a source under a different unit label than the source used — reporting "
    "a Celsius value as Fahrenheit (or vice versa) is an error.\n"
    "\n"
    "If the results don't actually answer the question, say so plainly "
    "in ANSWER (\"The search didn't turn up a clear answer.\") and put "
    "NONE as the SOURCE. Don't speculate beyond what the results say."
)


_VERIFY_SYSTEM_PROMPT = (
    "You are a fact-checking judge. Given a claim and the top web "
    "search results about it, output a verdict in this exact format "
    "with each field on its own line:\n"
    "VERDICT: CONFIRMED | REFUTED | AMBIGUOUS\n"
    "SOURCE: <one URL from the results that supports the verdict, or NONE>\n"
    "REASON: <one short sentence in your own words>\n"
    "\n"
    "Use AMBIGUOUS when the search results don't clearly support or "
    "refute the claim, or when sources conflict, or when the claim is "
    "too vague to verify. Don't rubber-stamp the claim if the results "
    "are weak — AMBIGUOUS is the honest answer."
)


def _category_phrase(category: str) -> str:
    """Voice-friendly phrasing for a web_search_prefs category.

    Used in the auto-search meta-offer ("you've had me check a few
    <phrase> questions"). Falls back to a generic phrasing for any
    unknown category so a forgotten-to-add-case here never produces
    awkward "you've had me check a few current_events questions"
    voice output.
    """
    return {
        "current_events": "current-events",
        "prices_finance": "price",
        "sports_scores": "sports",
        "general_recent": "recent-info",
    }.get(category, "time-sensitive")


def _format_results_for_prompt(results: list[SearchResult]) -> str:
    """Compact bullet list of top search results for the verifier
    prompt. Cap content snippets so the prompt stays bounded — Ollama
    handles a few KB fine but very long inputs slow first-token."""
    lines: list[str] = []
    for i, r in enumerate(results[:5], start=1):
        snippet = (r.content or "").replace("\n", " ").strip()[:300]
        lines.append(f"{i}. {r.title} — {snippet}\n   ({r.url})")
    return "\n".join(lines) if lines else "(no results)"


def _parse_verdict(text: str) -> tuple[str, str | None, str | None]:
    """Pull (verdict, source_url, reason) out of the verifier's
    structured output. Falls back to AMBIGUOUS on parse failure rather
    than claiming a definitive verdict.

    The model occasionally drops the format under pressure (long
    inputs, ambiguous sources). When that happens we'd rather respond
    "I can't quite tell" than pick a verdict by accident.
    """
    verdict = "AMBIGUOUS"
    source: str | None = None
    reason: str | None = None

    for line in (text or "").splitlines():
        line = line.strip()
        if line.upper().startswith("VERDICT:"):
            v = line.split(":", 1)[1].strip().upper()
            if v.startswith("CONFIRMED"):
                verdict = "CONFIRMED"
            elif v.startswith("REFUTED"):
                verdict = "REFUTED"
            elif v.startswith("AMBIGUOUS"):
                verdict = "AMBIGUOUS"
        elif line.upper().startswith("SOURCE:"):
            s = line.split(":", 1)[1].strip()
            if s and s.upper() != "NONE":
                source = s
        elif line.upper().startswith("REASON:"):
            r = line.split(":", 1)[1].strip()
            if r:
                reason = r

    return verdict, source, reason


# Spoken when the answer-from-sources reply has no answer in it at all
# (an ANSWER field that was only the NONE sentinel) — the prompt's own
# wording for "the results don't say".
_NO_CLEAR_ANSWER_TEXT = "The search didn't turn up a clear answer."

# The SOURCE field written on the ANSWER line instead of its own:
# "ANSWER: … cocaine. SOURCE: NONE".
_INLINE_SOURCE_RE = re.compile(r"\s*\bSOURCE:\s*", re.IGNORECASE)
# The bare NONE sentinel left at the end of an answer when the model drops
# the "SOURCE:" label ("ANSWER: … cocaine. NONE" — office row #157 spoke
# it). Upper case and a word of its own only, so an answer that ends
# "…there are none." is left alone.
_TRAILING_NONE_RE = re.compile(r"(?:^|(?<=[\s.!?…,;:]))NONE[.!]?$")


def _strip_none_sentinel(text: str) -> str:
    """``text`` without a trailing bare NONE sentinel."""
    text = text.strip()
    while True:
        stripped = _TRAILING_NONE_RE.sub("", text).rstrip()
        if stripped == text:
            return text
        text = stripped


def _split_source(value: str) -> tuple[str, str | None]:
    """Split "answer SOURCE: url" into ``(answer, url)``; the url is None
    for NONE or nothing."""
    m = _INLINE_SOURCE_RE.search(value)
    if m is None:
        return value, None
    head, tail = value[: m.start()], value[m.end():].strip()
    url = tail.split()[0] if tail else ""
    return head, (url if url and url.upper() != "NONE" else None)


def _parse_answer_from_sources(text: str) -> tuple[str, str | None]:
    """Pull (answer, source_url) out of the answer-from-sources prompt.

    Tolerates the ways a small model bends the two-line format: the
    answer running on to a second line, the SOURCE field (or a bare NONE
    for it) written on the ANSWER line — neither the SOURCE label nor the
    NONE sentinel is ever spoken. Falls back to the raw text as the
    answer when the model drops the format entirely — better to speak
    something than to silently blank out.
    """
    parts: list[str] = []
    source: str | None = None
    labelled = False
    in_answer = False
    unlabelled: list[str] = []
    for line in (text or "").splitlines():
        line = line.strip()
        upper = line.upper()
        if upper.startswith("ANSWER:"):
            labelled = in_answer = True
            v, inline_source = _split_source(line.split(":", 1)[1])
            if inline_source:
                source = inline_source
            if _INLINE_SOURCE_RE.search(line):
                in_answer = False
            v = v.strip()
            if v:
                # A second ANSWER line replaces the first, as it always has.
                parts = [v]
        elif upper.startswith("SOURCE:"):
            in_answer = False
            s = line.split(":", 1)[1].strip()
            if s and s.upper() != "NONE":
                source = s
        elif line and in_answer:
            parts.append(line)
        elif line:
            unlabelled.append(line)
    if labelled:
        answer = _strip_none_sentinel(" ".join(parts))
        return (answer or _NO_CLEAR_ANSWER_TEXT), source
    # Model dropped the format — speak whatever it produced rather than
    # nothing, minus a trailing sentinel.
    answer = _strip_none_sentinel(" ".join(unlabelled))
    return (answer or _NO_CLEAR_ANSWER_TEXT), source


def _format_voice_response(
    verdict: str, claim: str, reason: str | None, source: str | None
) -> str:
    """Voice-friendly verdict. URLs aren't spoken — they belong in the
    Response.data audit trail. Reason is the one sentence the user
    actually wants to hear."""
    if verdict == "CONFIRMED":
        head = "Yes, that checks out."
    elif verdict == "REFUTED":
        head = "Actually no, that doesn't check out."
    else:
        head = "I'm not sure either way."
    if reason:
        return f"{head} {reason}"
    if verdict == "AMBIGUOUS":
        return f"{head} The search results were inconclusive."
    return head


# ─── Handler ──────────────────────────────────────────────────────────────


class DoubleCheckHandler(Handler):
    name = "double_check"
    # band rationale: before anything matching "verify" / "are you sure" — currently
    #   nothing else does, but this band is the right place if media
    #   handlers ever grow such phrasings.
    priority_band = 190
    # Reads only (a loud room answers it without asking first: loud_room).
    read_only = True
    display = HandlerDisplay(label="Double-Check", tone="info")
    @property
    def example_phrases(self) -> tuple[str, ...]:  # type: ignore[override]
        # Not suggested while AI features are off: a fact-check is the
        # model reading the search results (domovoi/ai_features.py).
        return ("are you sure?",) if ai_features.enabled() else ()

    confirmation_kinds = ("core.self_doubt_offer", "core.prefs_offer")
    requires_network = "yes"

    tool_schema = {
        "name": "double_check",
        "description": (
            "Web-verify something the assistant ITSELF said earlier, only "
            "when the user explicitly asks for a check: 'are you sure', "
            "'is that right', 'double check that', 'fact check that', "
            "'is it true that <claim>'. A new question ('who painted the "
            "mona lisa', 'what is the capital of mongolia') is NOT a "
            "verification request even though it is about facts — never "
            "use this tool to answer a question."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "claim": {
                    "type": "string",
                    "description": (
                        "The claim the user is questioning, when they state "
                        "one ('is it true that the great wall is visible "
                        "from space' → 'the great wall is visible from "
                        "space'). Omit for 'are you sure' / 'double check "
                        "that': the handler then verifies the assistant's "
                        "previous response."
                    ),
                },
            },
        },
    }

    def __init__(self) -> None:
        self.fast_paths = [
            FastPath(_VERIFY_RE, DoubleCheckHandler._from_match, early_commit="B"),
            FastPath(_VERIFY_CLAIM_RE, DoubleCheckHandler._from_claim_match),
        ]

    def offers_tool(self, transcript: str) -> bool:
        # Verification is an explicit request, so an utterance with no
        # verification word in it cannot be one. Withholding the schema
        # matters because the tool model otherwise reads a bare factual
        # question as a claim to check: "who painted the mona lisa" →
        # double_check(claim=...) → "Yes, that checks out" (qwen3:8b,
        # 2026-09-15 live). The cue list is deliberately generous — a
        # false positive only means the tool is offered, as it always was.
        return bool(_VERIFY_CUE_RE.search(transcript))

    async def execute(
        self, intent: Intent, ctx: Context, session: AsyncSession
    ) -> Response:
        return Response(
            text="What should I double-check?",
            session_id=ctx.session_id,
            matched_handler=self.name,
        )

    async def execute_from_tool(
        self, args: dict, ctx: Context, session: AsyncSession
    ) -> Response:
        claim = (args.get("claim") or "").strip()
        if claim and not _claim_refers_back(claim):
            return await self._verify_claim_directly(claim, ctx, session)
        return await self._verify(ctx, session)

    async def fallback_offline(
        self, intent: Intent, ctx: Context, session: AsyncSession
    ) -> Response:
        return Response(
            text=_offline_reply(admin=ctx.proven_admin),
            session_id=ctx.session_id,
            matched_handler=self.name,
            matched_path="fast_offline",
        )

    # ─── Fast-path adapters ───────────────────────────────────────────
    async def _from_match(
        self, m: re.Match[str], ctx: Context, session: AsyncSession
    ) -> Response:
        return await self._verify(ctx, session)

    async def _from_claim_match(
        self, m: re.Match[str], ctx: Context, session: AsyncSession
    ) -> Response:
        return await self._verify_claim_directly(m.group(1).strip(), ctx, session)

    # ─── Proactive offer (router QA fallthrough) ──────────────────────
    async def handle_confirmation(
        self,
        kind: str,
        data: dict,
        affirmative: bool,
        ctx: Context,
        session: AsyncSession,
    ) -> Response:
        """Resume the proactive web-search flow parked by the router.

        Two ``kind`` values land here:

        * ``self_doubt_offer`` — the QA fallthrough emitted an answer
          plus "want me to check that online?". Yes runs the search +
          synthesizes a fresh answer with a citation; no acknowledges
          and moves on. Yeses also bump the per-speaker counter and
          may surface ``prefs_offer``.

        * ``prefs_offer`` — after the speaker has said yes
          ``AUTO_SEARCH_OFFER_THRESHOLD`` times in a category, the
          previous turn asked whether to start auto-searching that
          category. Yes flips ``web_search_prefs.auto_search``; no
          is recorded so we never ask again for that category.
        """
        if kind == "core.self_doubt_offer":
            return await self._handle_self_doubt_offer(data, affirmative, ctx, session)
        if kind == "core.prefs_offer":
            return await self._handle_prefs_offer(data, affirmative, ctx, session)
        return Response(
            text="Got it.",
            session_id=ctx.session_id,
            matched_handler=self.name,
        )

    async def _handle_self_doubt_offer(
        self,
        data: dict,
        affirmative: bool,
        ctx: Context,
        session: AsyncSession,
    ) -> Response:
        category = str(data.get("category") or "")
        # Prefer the refined query parked by the volatile gate; fall back
        # to the raw transcript for older self_doubt_offer parks that
        # never carried a search_query key.
        search = str(data.get("search_query") or data.get("question") or "").strip()

        # Update the per-speaker pref counter for known speakers. Anon
        # speakers don't accumulate (no FK target) and just see the
        # offer every time.
        new_yes_count = 0
        if ctx.person_id is not None and category:
            prefs_repo = WebSearchPrefsRepository(session)
            try:
                yes_c, _no_c = await prefs_repo.record_offer_response(
                    ctx.person_id, category, affirmative
                )
                new_yes_count = yes_c
            except Exception as e:
                log.warning("web_search_prefs counter update failed: %s", e)

        if not affirmative:
            # The volatile gate parks no candidate_claim (no answer was
            # ever spoken), so "sticking with my answer" would be a lie.
            # Only claim an answer when one actually existed.
            had_answer = bool(str(data.get("candidate_claim") or "").strip())
            return Response(
                text=(
                    "OK, sticking with my answer."
                    if had_answer
                    else "OK, I won't look it up."
                ),
                session_id=ctx.session_id,
                matched_handler=self.name,
            )

        if not ctx.online:
            # User said yes but we lost connectivity between turns —
            # fall back to the standard offline message rather than
            # claiming to have searched.
            return Response(
                text=_offline_reply(admin=ctx.proven_admin),
                session_id=ctx.session_id,
                matched_handler=self.name,
            )

        if not search:
            return Response(
                text=(
                    "I lost track of what you wanted me to check. Ask "
                    "again and I'll look it up."
                ),
                session_id=ctx.session_id,
                matched_handler=self.name,
            )

        response = await self._answer_question_from_web(search, ctx, session)

        # If this yes crossed the threshold and we haven't asked yet,
        # tack on the prefs offer and park a follow-up confirmation.
        if (
            ctx.person_id is not None
            and category
            and new_yes_count >= AUTO_SEARCH_OFFER_THRESHOLD
            and _searched(response)
        ):
            await self._maybe_offer_prefs_followup(category, ctx, session, response)

        return response

    async def _maybe_offer_prefs_followup(
        self,
        category: str,
        ctx: Context,
        session: AsyncSession,
        response: Response,
    ) -> None:
        """Append the "want me to always check these?" question to
        ``response.text`` and park a prefs_offer pending_confirmation,
        but only if we haven't already asked for this (person, category)."""
        prefs_repo = WebSearchPrefsRepository(session)
        existing = await prefs_repo.get(ctx.person_id or 0, category)
        if existing is None:
            return
        _auto, _yes, _no, prefs_offered_at = existing
        if prefs_offered_at is not None:
            return  # already asked — don't pester
        if _auto:
            return  # already auto-searching; nothing to offer

        category_phrase = _category_phrase(category)
        response.text = response.text + " " + asking.ask(
            ctx,
            "By the way, you've had me check a few "
            + category_phrase
            + " questions. Should I do that automatically from now on?",
        )
        try:
            await prefs_repo.mark_prefs_offered(ctx.person_id or 0, category)
        except Exception as e:
            log.warning("mark_prefs_offered failed: %s", e)
        try:
            await request_confirmation(
                session,
                ctx.session_id,
                kind="core.prefs_offer",
                handler=self.name,
                data={"category": category},
            )
        except Exception as e:
            log.warning("couldn't park prefs_offer pending_confirmation: %s", e)
        # Signal the streaming layer to capture the yes/no without
        # requiring the wake word.
        response.expect_followup = True

    async def _handle_prefs_offer(
        self,
        data: dict,
        affirmative: bool,
        ctx: Context,
        session: AsyncSession,
    ) -> Response:
        category = str(data.get("category") or "")
        if ctx.person_id is None or not category:
            return Response(
                text="Got it.",
                session_id=ctx.session_id,
                matched_handler=self.name,
            )
        prefs_repo = WebSearchPrefsRepository(session)
        try:
            await prefs_repo.set_auto(ctx.person_id, category, affirmative)
        except Exception as e:
            log.warning("set_auto failed for (%s, %s): %s", ctx.person_id, category, e)
        if affirmative:
            return Response(
                text=(
                    "OK, I'll check "
                    + _category_phrase(category)
                    + " questions online automatically from now on."
                ),
                session_id=ctx.session_id,
                matched_handler=self.name,
            )
        return Response(
            text="OK, I'll keep asking first.",
            session_id=ctx.session_id,
            matched_handler=self.name,
        )

    # ─── Question-mode answer-from-web (proactive offer + auto-search) ─
    async def answer_question_from_web(
        self, question: str, ctx: Context, session: AsyncSession,
        *, weather_plugin_failed: bool = False,
    ) -> Response:
        """Public entry for the router's auto-search short-circuit.

        Same shape as ``_answer_question_from_web`` but with a clean
        public name. The router calls this when ``web_search_prefs.
        auto_search = TRUE`` for the matched category; the
        ``self_doubt_offer`` confirmation path calls the underscore
        version internally. ``weather_plugin_failed``: the weather plugin
        already failed this turn, so a weather question goes straight to
        core's lookup (domovoi/weather.py, ``answer_for``).
        """
        return await self._answer_question_from_web(
            question, ctx, session, weather_plugin_failed=weather_plugin_failed
        )

    async def _ai_off(self, ctx: Context) -> Response | None:
        """The fixed reply while AI features are off: a fact-check or a
        web answer is the model reading the search results, so there is
        nothing to do without it (domovoi/ai_features.py). None when on."""
        if ai_features.enabled():
            waiting = await asyncio.to_thread(model_place.waiting_line, "qa")
            if waiting is None:
                return None
            return Response(text=waiting, session_id=ctx.session_id, matched_handler=self.name,
                            own_words=True)      # a fixed line naming the assistant
        return Response(
            text=ai_features.off_lookup_line(admin=ctx.proven_admin),
            session_id=ctx.session_id,
            matched_handler=self.name,
        )

    async def _answer_question_from_web(
        self, question: str, ctx: Context, session: AsyncSession,
        *, weather_plugin_failed: bool = False,
    ) -> Response:
        off = await self._ai_off(ctx)
        if off is not None:
            return off
        if categorize_question(question) == CATEGORY_WEATHER:
            # The same source the voice turn uses: a weather plugin first,
            # core's lookup only when it fails (domovoi/weather.py).
            spoken = await weather.answer_for(
                question, ctx, session, plugin_failed=weather_plugin_failed
            )
            if spoken:
                return Response(
                    text=spoken,
                    session_id=ctx.session_id,
                    matched_handler=self.name,
                    data={"question": question, "source": "weather"},
                )
        outcome = await self._search(question)
        results = outcome.results
        if not results:
            return Response(
                text=_unsearched_reply(outcome.status, admin=ctx.proven_admin) or (
                    "I checked online but couldn't find a clear answer to that."
                ),
                session_id=ctx.session_id,
                matched_handler=self.name,
                data={"question": question, "results": [],
                      "search_status": outcome.status},
            )
        answer, source = await self._answer_from_sources(question, results)
        return Response(
            text=answer,
            session_id=ctx.session_id,
            matched_handler=self.name,
            data={
                "question": question,
                "source": source,
                "results": [r.to_dict() for r in results],
            },
        )

    async def _answer_from_sources(
        self, question: str, results: list[SearchResult]
    ) -> tuple[str, str | None]:
        """Re-prompt Ollama with question + results → spoken answer + source.

        Defaults to a graceful fallback on any failure so the user always
        gets *something* spoken back rather than dead air.
        """
        client = get_ollama_client()
        prompt = (
            f"Question: {question}\n\n"
            f"Search results:\n{_format_results_for_prompt(results)}\n"
        )
        try:
            raw = await client.qa(
                transcript=prompt,
                system_prompt=_ANSWER_FROM_SOURCES_SYSTEM_PROMPT,
            )
        except Exception as e:
            log.warning("answer_from_sources: ollama call failed: %s", e)
            return ("I checked online but had trouble pulling the answer together.", None)
        return _parse_answer_from_sources(raw or "")

    # ─── Core flow ────────────────────────────────────────────────────
    async def _verify(self, ctx: Context, session: AsyncSession) -> Response:
        """The main fact-check path: pull last_assistant_response,
        extract a claim, search, judge."""
        off = await self._ai_off(ctx)
        if off is not None:
            return off
        if await self._last_response_kept_out(ctx, session):
            return Response(
                text=("I can't double-check that one: it was read out from a friend "
                      "house or a shared list, not something I said."),
                session_id=ctx.session_id,
                matched_handler=self.name,
            )
        last = await self._read_last_assistant_response(ctx, session)
        if not last:
            return Response(
                text=(
                    "I don't have anything recent to double-check — ask me "
                    "something first, then I'll fact-check the answer."
                ),
                session_id=ctx.session_id,
                matched_handler=self.name,
            )

        # A remote model doesn't word the web search: the person's own
        # question is what is checked.
        claim = (await self._own_question(ctx, session) if model_place.is_remote("qa")
                 else await self._extract_claim(last))
        if not claim:
            return Response(
                text=(
                    "There's nothing in that response to fact-check — it "
                    "wasn't a factual claim I can look up."
                ),
                session_id=ctx.session_id,
                matched_handler=self.name,
                data={"last_assistant_response": last},
            )

        return await self._verify_claim_directly(claim, ctx, session)

    async def _verify_claim_directly(
        self, claim: str, ctx: Context, session: AsyncSession
    ) -> Response:
        """Tool-call entry point + the back half of the fast-path flow:
        we already have a claim, search and judge it."""
        off = await self._ai_off(ctx)
        if off is not None:
            return off
        outcome = await self._search(claim)
        results = outcome.results
        if not results:
            return Response(
                text=_unsearched_reply(outcome.status, admin=ctx.proven_admin) or (
                    "I couldn't find anything about that to confirm or "
                    "deny it."
                ),
                session_id=ctx.session_id,
                matched_handler=self.name,
                data={"claim": claim, "results": [],
                      "search_status": outcome.status},
            )

        verdict, source, reason = await self._judge_claim(claim, results)
        text = _format_voice_response(verdict, claim, reason, source)
        return Response(
            text=text,
            session_id=ctx.session_id,
            matched_handler=self.name,
            data={
                "claim": claim,
                "verdict": verdict,
                "source": source,
                "reason": reason,
                "results": [r.to_dict() for r in results],
            },
        )

    # ─── Helpers ──────────────────────────────────────────────────────
    async def _last_response_kept_out(self, ctx: Context, session: AsyncSession) -> bool:
        """Whether the last reply's text is kept out of the model (a friend
        house's message or a shared list's items: Response.history_text)."""
        if ctx.session_id is None:
            return False
        try:
            ctx_data = await SessionRepository(session).get_context(ctx.session_id)
        except Exception as e:
            log.warning("DoubleCheck: get_context failed: %s", e)
            return True  # can't tell: don't send it
        return isinstance(ctx_data, dict) and bool(ctx_data.get("last_response_kept_out"))

    async def _read_last_assistant_response(
        self, ctx: Context, session: AsyncSession
    ) -> str | None:
        if ctx.session_id is None:
            return None
        try:
            ctx_data = await SessionRepository(session).get_context(ctx.session_id)
        except Exception as e:
            log.warning("DoubleCheck: get_context failed: %s", e)
            return None
        if not isinstance(ctx_data, dict):
            return None
        last = ctx_data.get("last_assistant_response")
        if not isinstance(last, str) or not last.strip():
            return None
        return last.strip()

    async def _own_question(self, ctx: Context, session: AsyncSession) -> str | None:
        """The person's question before this one, in their words."""
        if ctx.session_id is None:
            return None
        from domovoi.db.repositories import SessionRepository

        turns = (await SessionRepository(session).get_context(ctx.session_id) or {}).get("recent_turns")
        for turn in reversed(list(turns or [])):
            if turn.get("role") == "user" and str(turn.get("text") or "").strip():
                return str(turn["text"]).strip()
        return None

    async def _extract_claim(self, last_response: str) -> str | None:
        """Use Ollama (qa model) to pull one verifiable claim out of
        the previous response. Returns None when nothing's verifiable
        (model output is "NONE" or empty/garbled).
        """
        client = get_ollama_client()
        try:
            raw = await client.qa(
                transcript=last_response,
                system_prompt=_EXTRACT_SYSTEM_PROMPT,
            )
        except Exception as e:
            log.warning("DoubleCheck: claim extraction failed: %s", e)
            return None
        if not raw:
            return None
        cleaned = raw.strip().strip('"').strip("'").strip()
        if not cleaned or cleaned.upper().startswith("NONE"):
            return None
        # Bounded length — extracted claim shouldn't be a paragraph.
        # Trim defensively in case the model ignored the system prompt.
        return cleaned[:300]

    async def _search(self, claim: str) -> SearchOutcome:
        """Search, and say why when nothing came back (SearchOutcome). A
        client without ``search_detailed`` (an older test double or a
        plugin's) is read as "the search ran": results → ok, none →
        no_results."""
        client = get_searxng_client()
        try:
            detailed = getattr(client, "search_detailed", None)
            if detailed is not None:
                outcome = await detailed(claim, max_results=5)
            else:
                results = await client.search(claim, max_results=5)
                outcome = SearchOutcome(results, "ok" if results else "no_results")
        except Exception as e:
            log.warning("DoubleCheck: SearxNG search failed: %s", e)
            return SearchOutcome([], "error")
        if outcome.status == "unreachable":
            _log_unreachable_once(client)
        return outcome

    async def _judge_claim(
        self, claim: str, results: list[SearchResult]
    ) -> tuple[str, str | None, str | None]:
        """Re-prompt Ollama with claim + results → structured verdict.
        Defaults to AMBIGUOUS on any failure so we never falsely
        confirm something on a parse / network hiccup."""
        client = get_ollama_client()
        prompt = (
            f"Claim: {claim}\n\n"
            f"Search results:\n{_format_results_for_prompt(results)}\n"
        )
        try:
            raw = await client.qa(
                transcript=prompt,
                system_prompt=_VERIFY_SYSTEM_PROMPT,
            )
        except Exception as e:
            log.warning("DoubleCheck: verdict generation failed: %s", e)
            return "AMBIGUOUS", None, None
        return _parse_verdict(raw or "")
