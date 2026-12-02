"""Proactive web-search trigger — categorize a question for the
"want me to check that online?" offer.

The router calls ``categorize_question`` on every transcript that
reaches the QA fallthrough. A returned category fires the offer (or
auto-searches, if the speaker has opted in via web_search_prefs); a
None falls through to plain QA.

The categorizer is intentionally **conservative**: it only flags
queries whose answer is time-sensitive enough that a stale LLM
response would be actively wrong, not merely unsatisfying. The
second leg of the trigger reads the spoken answer itself:
``answer_admits_staleness`` catches a model that says its own
knowledge may be out of date ("I don't have real-time info, but…"),
and it only counts when the user actually asked a question
(``looks_like_question``). It replaced a self-reported JSON
``needs_verification`` flag that fired on background speech and
refusals and almost never on a stale fact.

Categories are PK'd with web_search_prefs.category (a CHECK
constraint) — adding one here requires a migration to widen the
constraint or auto-search prefs won't accept it.
"""

from __future__ import annotations

import re
from typing import Final

# Category names. Mirror the CHECK constraint exactly — adding
# one requires both a constant here AND a migration.
CATEGORY_CURRENT_EVENTS: Final = "current_events"
CATEGORY_PRICES_FINANCE: Final = "prices_finance"
CATEGORY_SPORTS_SCORES: Final = "sports_scores"
CATEGORY_WEATHER: Final = "weather"
CATEGORY_GENERAL_RECENT: Final = "general_recent"

ALL_CATEGORIES: Final = (
    CATEGORY_CURRENT_EVENTS,
    CATEGORY_PRICES_FINANCE,
    CATEGORY_SPORTS_SCORES,
    CATEGORY_WEATHER,
    CATEGORY_GENERAL_RECENT,
)

# The "volatile" subset — categories freshness-critical enough that the
# router skips the confident local guess entirely and goes straight to a
# subject-naming "want me to check X online?" confirmation. Per the
# maintainer's choice this is ALL categories, including the broad
# general_recent catch-all: no local guess for any time-flavored question.
VOLATILE_CATEGORIES: Final = frozenset(ALL_CATEGORIES)


# Ordered by specificity — first match wins, so put the narrow categories
# before the catch-all "general_recent". Each pattern is anchored on
# whole-word boundaries to avoid "current" inside "currently delicious"
# tripping current_events, etc.

_PRICES_RE = re.compile(
    r"\b("
    r"price of|cost of|how much (?:is|does|are)|"
    r"stock(?: price)?|share price|market cap|"
    r"exchange rate|conversion rate|"
    r"crypto|bitcoin|ethereum|dogecoin|"
    r"interest rate|mortgage rate|gas price|oil price"
    r")\b"
)

_SPORTS_RE = re.compile(
    r"\b("
    r"who won|final score|score of|"
    r"standings|playoff|championship|"
    r"game tonight|match (?:today|tonight|yesterday)|"
    r"world series|super bowl|world cup|stanley cup|nba finals"
    r")\b"
)

_CURRENT_EVENTS_RE = re.compile(
    r"\b("
    r"latest news|what(?:'s| is) (?:happening|going on)|"
    r"breaking news|in the news|"
    r"(?:current )?president|prime minister|election results?|"
    r"(?:current|today's) headlines"
    r")\b"
)

_WEATHER_RE = re.compile(
    r"\b("
    r"weather|forecast|temperature|"
    r"how (?:hot|cold|warm)|"
    r"will it (?:rain|snow)|is it (?:raining|snowing)|"
    r"degrees? (?:out|outside)|humidity|wind speed|uv index"
    r")\b"
)

# Catch-all for time-sensitive phrasings that aren't covered above.
# Triggers on words that pin a question to "right now / very recently" —
# anything an LLM with a stale training cutoff is at risk of fumbling.
_GENERAL_RECENT_RE = re.compile(
    r"\b("
    r"today|tonight|yesterday|this week|this month|this year|"
    r"right now|currently|at the moment|"
    r"latest|most recent|newest|"
    r"this morning|this afternoon|this evening"
    r")\b"
)

# Preference / advice framings. A question about what the speaker
# *should* do is answered from taste, not from a fresh web page — so a
# time word inside one ("what kind of music should I put on tonight")
# is saying *when*, not "this may have changed since your training
# cutoff". Only gates the broad general_recent catch-all: the narrow
# categories stay volatile even when phrased as advice ("should I bring
# a jacket, what's the weather tonight" still wants the real forecast).
_SUBJECTIVE_RE = re.compile(
    r"\b("
    r"should (?:i|we|he|she|they)|"
    r"what (?:kind|sort|type) of|"
    r"recommend|recommendation|suggest|suggestion|"
    r"any ideas|what(?:'s| is) a good|"
    r"do you think"
    r")\b"
)


# An answer in which the model says, in its own words, that what it knows
# may be stale — the one self-doubt signal worth an online check. Narrow on
# purpose: "I'm not sure who Chevy is" is not a stale fact, and an offer
# glued onto chit-chat is noise. The later alternatives are llama3.2:3b's
# own hedges on time-sensitive questions the categorizer lets through
# (probe, 2026-09-28: "I'm a bit out of date, to be honest", "I might not
# have the very latest information", "I'm not up to date on all the
# latest sports news", "I was last updated in December 2023").
_STALE_ANSWER_RE = re.compile(
    r"\b("
    r"real[- ]time (?:info\w*|data|access|updates?|news)|"
    r"(?:knowledge|training) cut-?off|my training data|"
    r"as of my (?:last |latest )?(?:update|knowledge|training)|"
    r"(?:may|might|could) (?:be|have) (?:out of date|outdated|changed since)|"
    r"(?:don't|do not|doesn't|does not) have (?:access to )?"
    r"(?:current|up-to-date|up to date|live|the latest|recent) "
    r"(?:info\w*|data|news|details|figures)|"
    r"(?:i'm|i am) (?:a (?:bit|little) |slightly |probably )?"
    r"(?:out of date|outdated|not (?:fully |always )?(?:up[- ]to[- ]date|current))|"
    r"(?:may|might|could) not (?:have|know|be) (?:the )?(?:very |most )?"
    r"(?:latest|newest|most recent|up[- ]to[- ]date|current)|"
    r"(?:i was|i've been|my (?:knowledge|information|info|data) was) last updated|"
    r"my (?:knowledge|information|info|data) (?:stopped|stops|ends|only goes|goes up to)"
    r")\b"
)

# How a question opens once Whisper's punctuation is gone.
_QUESTION_OPENERS = frozenset((
    "what", "whats", "who", "whos", "whom", "whose", "when", "where", "why",
    "how", "which", "is", "are", "was", "were", "do", "does", "did", "can",
    "could", "will", "would", "should", "has", "have", "had",
))


def answer_admits_staleness(answer: str) -> bool:
    """True when the spoken answer says the model's knowledge may be out of
    date ("I don't have real-time info, but the latest I know of is…")."""
    return bool(answer) and bool(_STALE_ANSWER_RE.search(answer.lower().replace("’", "'")))


# The model closing its answer by offering, itself, to look it up ("…I'm not
# up to date on all the latest sports news, can I look that up for you?").
# Only the confirmation flow can keep that promise — without it a "yes"
# goes to the model, which can't search — so the router treats it as the
# online-check offer and parks it, without appending a second one.
_OFFERS_LOOKUP_RE = re.compile(
    r"\b(?:look (?:that|this|it) up|check (?:that |this |it )?online|"
    r"search (?:for (?:that|this|it)|online|the web))\b[^.!?]*\?[\"')”’]*$"
)


def answer_offers_lookup(answer: str) -> bool:
    """True when the answer ends by offering to look it up online."""
    text = (answer or "").strip().lower().replace("’", "'")
    return bool(text) and bool(_OFFERS_LOOKUP_RE.search(text))


# Closers that only offer more help or check in ("Anything else?", "Is there
# anything else I can help with?", "Does that help?", "Would you like to know
# more?"): a reply ending in one of these does NOT open the follow-up mic
# (owner, 2026-12-02); the prompts tell the model not to write them at all.
_FILLER_QUESTION_RE = re.compile(
    r"(?:"
    r"\banything else\b|\bsomething else\b|\bany other (?:questions?|way)\b|"
    r"\b(?:how|what) else\b|\bhow can i (?:help|assist)\b|"
    r"\bcan i (?:help|assist|do) (?:you )?(?:with )?(?:anything|something)\b|"
    r"\b(?:help|assist) (?:you )?with (?:anything|something)\b|"
    r"\bdoes (?:that|this) (?:help|make sense|answer)\b|"
    r"\b(?:would|do) you (?:like|want) (?:me )?(?:to )?(?:know|hear|learn) more\b|"
    r"\b(?:would|do) you (?:like|want) (?:me )?to (?:explain|tell you|go into|elaborate)\b|"
    r"\b(?:want|like) (?:more|to know more)\b|"
    r"\blet me know\b"
    r")"
)
_LAST_SENTENCE_RE = re.compile(r"[^.!?]*[.!?]+[\"')\u201d\u2019]*\s*\Z")


def answer_asks_user(answer: str) -> bool:
    """True when the answer ENDS in a real question to the person ("Could
    you remind me what's on your mind?"), so the room listens for the reply
    without the wake word (owner, 2026-12-02). False for a filler closer
    (:data:`_FILLER_QUESTION_RE`) and for the model's own offer to look it
    up (that one is the parked online-check offer, or nothing)."""
    text = (answer or "").strip().replace("\u2019", "'")
    if not text:
        return False
    m = _LAST_SENTENCE_RE.search(text)
    last = (m.group(0) if m else text).strip()
    if not last.rstrip("\"')\u201d ").endswith("?"):
        return False
    low = last.lower()
    if _FILLER_QUESTION_RE.search(low):
        return False
    return not answer_offers_lookup(text)


def looks_like_question(transcript: str) -> bool:
    """True for something the user asked — Whisper's closing "?" or an
    interrogative first word — as opposed to a remark or background speech
    ("German. Wow.", "sir."), where an offer to check online makes no sense."""
    text = (transcript or "").strip()
    if not text:
        return False
    if text.endswith("?"):
        return True
    first = re.sub(r"[^a-z]", "", text.split()[0].lower())
    return first in _QUESTION_OPENERS


def categorize_question(transcript: str) -> str | None:
    """Return the category for proactive web search, or None.

    ``transcript`` should already be lowercased + filler-stripped by
    the router. We re-lowercase defensively because external callers
    (tests, future handlers) may pass raw text.
    """
    if not transcript:
        return None
    t = transcript.lower()
    if _PRICES_RE.search(t):
        return CATEGORY_PRICES_FINANCE
    if _SPORTS_RE.search(t):
        return CATEGORY_SPORTS_SCORES
    if _CURRENT_EVENTS_RE.search(t):
        return CATEGORY_CURRENT_EVENTS
    if _WEATHER_RE.search(t):
        return CATEGORY_WEATHER
    if _GENERAL_RECENT_RE.search(t) and not _SUBJECTIVE_RE.search(t):
        return CATEGORY_GENERAL_RECENT
    return None


# ─── Questions an offline library can't answer ──────────────────────────
# Not categories (those are PK'd with web_search_prefs): what the chat's
# lookups read to send a question to the web first, or to say plainly
# that it needs the internet, instead of searching the offline library.

# "Near me" and the like: the household's Home location is the place.
_NEAR_ME = (
    r"near me|nearby|near here|around here|close to me|close by|"
    r"in my area|in (?:my|this|our) (?:town|city|neighbou?rhood|area)"
)
_NEAR_ME_RE = re.compile(rf"\b({_NEAR_ME})\b")
# "local" names the place too ("local restaurants"), but alone it doesn't
# make a question local ("a local variable").
_NEAR_HERE_RE = re.compile(rf"\b({_NEAR_ME}|local)\b")

# A business, its hours, or something on in a place.
_LOCAL_BUSINESS_RE = re.compile(
    r"\b("
    r"restaurants?|cafes?|caf\u00e9s?|coffee shops?|diners?|bars|pubs|bakery|bakeries|"
    r"takeout|take-out|food delivery|grocery stores?|supermarkets?|pharmac(?:y|ies)|"
    r"gas stations?|stores|shops|businesses|hotels?|"
    r"open (?:now|today|tonight|late|on \w+)|opening hours|business hours|hours of operation|"
    r"what time does .{1,40} (?:open|close)|things to do|events (?:near|in|this)"
    r")\b"
)


def is_near_here(text: str) -> bool:
    """True for "near me", "local", "in my area" and the like."""
    return bool(text) and bool(_NEAR_HERE_RE.search(text.lower()))


def strip_near_here(text: str) -> str:
    """``text`` without its "near me" words ("local restaurants" -> "restaurants")."""
    return " ".join(_NEAR_HERE_RE.sub(" ", (text or "").lower()).split())


def is_local_lookup(text: str) -> bool:
    """True for a question about somewhere near home: "near me" and the
    like, or a local business or its hours asked as a question
    ("restaurants near me", "is the pharmacy open now"). Only the live web
    answers these; no model knows them."""
    if not text:
        return False
    t = text.lower()
    return bool(_NEAR_ME_RE.search(t)) or (bool(_LOCAL_BUSINESS_RE.search(t)) and looks_like_question(t))


def needs_internet(text: str) -> bool:
    """True when only the live web can answer: the time-sensitive
    categories above, or something local (a business, its hours, "near
    me"). An offline library has nothing current or local to say."""
    if not text:
        return False
    t = text.lower()
    return categorize_question(t) is not None or bool(_NEAR_ME_RE.search(t) or _LOCAL_BUSINESS_RE.search(t))
