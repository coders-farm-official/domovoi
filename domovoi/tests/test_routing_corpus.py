"""The routing eval corpus, checked without a model.

``scripts/routing_corpus.json`` pins what the router must do with a fixed
set of utterances; ``scripts/eval_routing.py`` runs it against a real
tool model or a live core. The model-driven step itself can't be
asserted here, but everything around it can — and these assertions are
DB-free on purpose so they never skip:

* the corpus is well-formed and names real handlers;
* fast-path expectations hold, and no fast path poaches a QA case (the
  library "is ..." catch-all did, until 2026-09-15);
* the per-handler tool-offer gate (``Handler.offers_tool``) withholds
  the bait tools from the knowledge questions that misrouted on the CPU
  host, and keeps them for their real uses;
* gated tools sit at the end of the offered list (prompt-prefix cache);
* the routing prompt still names the failure mode.

The live half — POST the corpus at a running core — runs only when
``DOMOVOI_EVAL_CORE_URL`` is set (e.g. ``http://192.168.1.20:6370``). It
writes intents_log rows on that core, so it is opt-in, never default.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from domovoi.clients.ollama import ROUTER_SYSTEM_PROMPT, RealOllamaClient
from domovoi.handlers import HANDLER_BY_NAME, HANDLERS
from domovoi.handlers.base import Handler, as_fast_path
from domovoi.handlers.shared.tool_gate import answers_without_tools
from domovoi.models import Context, Intent
from domovoi.router import (
    _GATES_KEEP_BAND_PLACE,
    _LEADING_FILLER_RE,
    offered_tool_schemas,
    route,
    strip_request_preamble,
)
from domovoi.tests.conftest import requires_db


# The D7 review's fixture Documents: the read fast path claims an exact
# name, so the corpus's document rows are routed against these names, never
# the machine's own ~/Documents.
_DOCS = ["Lease.pdf", "Cover letter.docx", "Harry Potter book report.docx", "Dune essay.txt",
         "Pancake recipe.md", "House rules.txt", "Weather station manual.pdf", "Letter to the landlord v1.docx",
         "Shopping list.txt", "The Hobbit reading notes.md", "Timer instructions.txt", "Latest invoice.pdf",
         "Bedtime routine.md", "Calendar 2026.pdf", "Reminders.txt"]


@pytest.fixture(autouse=True)
def _documents_folder_of_our_own(tmp_path, monkeypatch):
    from domovoi.config import settings
    from domovoi.voice_docs import reading

    d = tmp_path / "Documents"
    d.mkdir()
    for n in _DOCS:
        (d / n).write_text("x", encoding="utf-8")
    monkeypatch.setattr(settings, "documents_dir", str(d))
    reading.invalidate()
    yield d
    reading.invalidate()

REPO_ROOT = Path(__file__).resolve().parents[2]
CORPUS_PATH = REPO_ROOT / "scripts" / "routing_corpus.json"
CORPUS = json.loads(CORPUS_PATH.read_text(encoding="utf-8"))["cases"]
GATED = {
    "calculator", "double_check", "news", "library", "reminder", "timer", "music_alias",
    "voice_profile",
    # offered only when the calendar is named; help never (its fast path is
    # the whole question, and its tool would be bait for real questions)
    "calendar", "help",
    # offered only when the turn talks about printing, scanning or the
    # printer's supplies (handlers/printing.py)
    "printing",
    # offered only when the turn says letter or dictate, or reads a named
    # kind of document (handlers/documents.py)
    "documents",
    # offered only when the turn says list, to-do, shopping or groceries
    # (handlers/lists.py)
    "lists",
    # help_desk never: its fast path takes how-to questions about Domovoi
    # (or hands a how-to-worded command to its handler); its tool would be
    # bait for every other "how do I" question.
    "help_desk",
    # friend_houses never: friend names and friend text stay out of the
    # model (handlers/friend_houses.py); its fast paths are the whole surface.
    "friend_houses",
    # offered only when the turn says photo, picture, video or clip
    # (handlers/media_search.py)
    "media_search",
    # house_facts never: its fast paths are whole questions answered from
    # the house's state; its tool would be bait for every other question.
    "house_facts",
    # routines never: a routine starts on its exact words only
    # (handlers/routines.py), so a model's guess never runs one.
    "routines",
    # cooking never: a session starts on "let's cook <a saved recipe>" and
    # its follow-ups ("next") never reach the model (handlers/cooking.py).
    "cooking",
}
# Never offered to the routing model.
# dropin and chat_mode: no model opens a microphone (domovoi/model_tools.py).
NEVER_OFFERED = {"help", "help_desk", "friend_houses", "house_facts", "routines", "cooking", "dropin", "chat_mode"}


def _normalize(utterance: str) -> str:
    """Exactly what router.route() hands the fast paths and the gate."""
    t = utterance.lower().strip().rstrip(".,!?")
    # "is there a way to <command>" is the command (router.strip_request_preamble).
    return strip_request_preamble(_LEADING_FILLER_RE.sub("", t))


def _fast_path_winner(normalized: str) -> str | None:
    for h in HANDLERS:
        for entry in h.fast_paths:
            if as_fast_path(entry).pattern.match(normalized):
                return h.name
    return None


def _offered(utterance: str) -> list[str]:
    return [s["name"] for s in offered_tool_schemas(_normalize(utterance))]


def _ids(cases):
    return [c["utterance"] for c in cases]


# ─── Corpus shape ─────────────────────────────────────────────────────


def test_corpus_is_well_formed() -> None:
    assert CORPUS, "empty corpus"
    seen: set[str] = set()
    for c in CORPUS:
        assert isinstance(c["utterance"], str) and c["utterance"].strip()
        assert c["utterance"] not in seen, f"duplicate case {c['utterance']!r}"
        seen.add(c["utterance"])
        assert c["handler"] is None or c["handler"] in HANDLER_BY_NAME, (
            f"{c['utterance']!r} expects unknown handler {c['handler']!r}"
        )
        assert c.get("path") in (None, "fast", "llm")
        assert c.get("declined_by") is None or c["declined_by"] in HANDLER_BY_NAME
        assert c["tags"], f"{c['utterance']!r} has no tags"
    tags = {t for c in CORPUS for t in c["tags"]}
    assert {"qa", "calculator", "double_check", "action"} <= tags


# ─── Fast paths ───────────────────────────────────────────────────────


@pytest.mark.parametrize("case", CORPUS, ids=_ids(CORPUS))
def test_fast_path_expectations(case) -> None:
    """A QA case must not be poached by any fast path; a handler case
    must not be poached by ANOTHER handler's fast path; an explicit
    path='fast' case must actually hit its handler's fast path."""
    winner = _fast_path_winner(_normalize(case["utterance"]))
    if case.get("declined_by"):
        # Its pattern matches and the handler declines the turn when it
        # runs (pinned in that handler's own tests): no fast path answers.
        assert winner == case["declined_by"]
        winner = None
    if case["handler"] is None:
        assert winner is None, f"fast path of {winner!r} poached a QA utterance"
    elif case.get("path") == "fast":
        assert winner == case["handler"]
    else:
        assert winner in (None, case["handler"]), (
            f"fast path of {winner!r} poached a {case['handler']!r} utterance"
        )


def test_library_is_catch_all_no_longer_poaches_yes_no_questions() -> None:
    """Regression: `^is (.+)` with an OPTIONAL 'in my library' owned every
    yes/no question from band 310."""
    assert _fast_path_winner("is it true that the great wall is visible from space") == "double_check"
    # Not the library's: a plain yes/no question about something else. (Since
    # N17 this one is house_facts' fixed "can't check" answer.)
    assert _fast_path_winner("is the oven on") != "library"
    assert _fast_path_winner("is the sky blue") != "library"
    assert _fast_path_winner("is creep in my library") == "library"
    assert _fast_path_winner("do i have ok computer") == "library"


# ─── Tool-offer gate ──────────────────────────────────────────────────


_QA_CASES = [c for c in CORPUS if "qa" in c["tags"]]


@pytest.mark.parametrize("case", _QA_CASES, ids=_ids(_QA_CASES))
def test_qa_cases_are_not_offered_the_verification_or_news_tools(case) -> None:
    """None of the QA utterances asks for a check or for news, so the
    gate must keep double_check and news out of the model's sight."""
    offered = _offered(case["utterance"])
    assert "double_check" not in offered
    assert "news" not in offered


@pytest.mark.parametrize(
    "utterance",
    [
        "who wrote the odyssey",
        "who painted the mona lisa",
        "who invented the telephone",
        "where is the eiffel tower",
        "why is the sky blue",
        "tell me who wrote the odyssey",
        "can you tell me who wrote the odyssey",
        "do you know why the sky is blue",
    ],
)
def test_calculator_withheld_from_who_why_where_questions(utterance: str) -> None:
    assert "calculator" not in _offered(utterance)


@pytest.mark.parametrize(
    "utterance",
    [
        # F-V004: the measured misroute — a book question answered as a
        # miss against the music library.
        "who wrote pride and prejudice",
        "who wrote the odyssey",
        "who painted the mona lisa",
        "who invented the telephone",
        "where is the eiffel tower",
        "why is the sky blue",
        "tell me who wrote pride and prejudice",
    ],
)
def test_library_withheld_from_bare_knowledge_questions(utterance: str) -> None:
    assert "library" not in _offered(utterance)


def test_library_withheld_from_bare_knowledge_questions_twin() -> None:
    """The gate and the router's straight-to-QA check agree: every utterance
    the library or calculator gate withholds from is one that never reaches
    the router."""
    for utterance in ("who wrote pride and prejudice", "why is the sky blue",
                      "where is the eiffel tower", "tell me who painted the mona lisa"):
        normalized = _normalize(utterance)
        assert answers_without_tools(normalized), utterance
        assert "library" not in _offered(utterance)
        assert "calculator" not in _offered(utterance)


@pytest.mark.parametrize(
    "utterance",
    [
        "where are my notes", "who is at the front door", "why did the music stop",
        "who sings this song", "where did i leave off in my audiobook",
        "why is the wifi so slow", "who is home", "where's the timer",
    ],
)
def test_a_routed_who_why_where_question_sees_the_ordinary_tool_list(utterance: str) -> None:
    """A who/why/where question about the house reaches the router (it is
    not answered straight from QA) and is offered exactly what an ordinary
    routed turn is offered — calculator and library included. Withholding
    them there changed the tool list the router's cached prompt is built
    from: the next ordinary turn re-read ~800 tokens, 11-15 s on a CPU host
    (qwen3:8b, measured 2026-09-30)."""
    normalized = _normalize(utterance)
    assert not answers_without_tools(normalized)
    assert _offered(utterance) == _offered("")


@pytest.mark.parametrize(
    "utterance",
    [
        "who sings creep",
        "whose album is ok computer",
        "who is the artist on this track",
        "where did i put that playlist",
        "why is that song in my library twice",
        "do i have ok computer",
        "what did i add today",
        "how many songs do i have",
        "find creep in my library",
    ],
)
def test_library_kept_for_its_real_uses(utterance: str) -> None:
    """A musical cue anywhere in the utterance keeps the schema on
    offer, and every opener other than who/whose/whom/why/where does
    too — a wrongly withheld tool silently degrades a real command."""
    assert "library" in _offered(utterance)


@pytest.mark.parametrize(
    ("utterance", "handler"),
    [
        ("how many days until christmas", "calculator"),
        ("can you work out what 15 percent of 60 dollars is", "calculator"),
        ("what is a third of ninety", "calculator"),
        ("when is thanksgiving", "calculator"),
        ("who has 3 more than 5", "calculator"),          # a digit keeps it on offer
        ("is it true that the great wall is visible from space", "double_check"),
        ("fact check what you just said", "double_check"),
        ("verify that for me", "double_check"),
        ("that doesn't sound right", "double_check"),
        ("are you certain", "double_check"),
        ("i don't believe you", "double_check"),
        ("any news about the election", "news"),
        ("what's happening in the world today", "news"),
        ("read me the headlines", "news"),
        ("catch me up on the latest", "news"),
        ("give me the briefing", "news"),
    ],
)
def test_gate_keeps_tools_for_their_real_uses(utterance: str, handler: str) -> None:
    assert handler in _offered(utterance), f"{handler!r} withheld from {utterance!r}"


def test_ungated_handlers_always_offer() -> None:
    for h in HANDLERS:
        if h.name not in GATED:
            assert type(h).offers_tool is Handler.offers_tool, (
                f"{h.name} gates its tool — add it to GATED and cover it here"
            )
            assert h.offers_tool("who wrote the odyssey") is True


def test_gated_tools_are_offered_last() -> None:
    """Withholding a tool must only shorten the tail of the tool list —
    the prefix Ollama's KV cache reuses between turns stays put. Reminder
    and timer keep their band place (their gate never fires on a routed
    turn: the next test)."""
    names = _offered("play some jazz in the kitchen")
    last = GATED - _GATES_KEEP_BAND_PLACE
    ungated = [n for n in names if n not in last]
    gated = [n for n in names if n in last]
    assert names == ungated + gated
    assert gated, "expected at least one gated tool on offer for a plain command"
    # Band order is preserved inside each group.
    band = {h.name: h.priority_band for h in HANDLERS}
    assert ungated == sorted(ungated, key=band.__getitem__)
    assert gated == sorted(gated, key=band.__getitem__)


@pytest.mark.parametrize(
    "utterance",
    [
        "my reminder for ten minutes didn't go off",
        "you have a reminder in ten minutes",
        "the reminder in ten minutes is for the oven",
        "why didn't the timer go off",
        "where did my reminders go",
    ],
)
def test_reminder_and_timer_withhold_only_where_the_router_never_looks(utterance: str) -> None:
    """Talk about a timer or reminder goes straight to the Q&A model
    (answers_without_tools), so the reminder and timer gates never shorten
    a routed turn's list — which is why those two keep their band place
    among the ungated tools, where qwen3:8b routed the measured corpus
    (moved to the end, it answered "Can you check online?" from Q&A)."""
    # voice_profile keeps its place too (2026-10-17): it is withheld only on
    # talk about forgetting something other than the speaker
    # (test_voice_history.py pins that gate).
    assert _GATES_KEEP_BAND_PLACE == {"reminder", "timer", "voice_profile"}
    assert answers_without_tools(_normalize(utterance))
    ordinary = _offered("play some jazz in the kitchen")
    band = {h.name: h.priority_band for h in HANDLERS}
    ungated = [n for n in ordinary if n not in GATED or n in _GATES_KEEP_BAND_PLACE]
    assert ungated == sorted(ungated, key=band.__getitem__)
    assert {"reminder", "timer"} <= set(ungated)


@pytest.mark.parametrize(
    "utterance",
    [
        # said right after a timer or reminder went off (every room hears it)
        "The timer is going off, stop it.",
        "The kitchen timer is done, stop it.",
        "My timer is going off.",
        "The timer is done.",
        "the timer's done",
        "That reminder was for the oven, stop it.",
        "the reminder went off, turn it off",
        # a command inside talk about a timer
        "why don't you set a timer for ten minutes",
        "I have a timer going, how long is left",
        "you have a timer for the pasta, cancel it",
        "i've got a timer going, set another one for five minutes",
        # and the plain commands, as before
        "Stop the alarm.",
        "Turn off the timer.",
    ],
)
def test_a_timer_command_inside_talk_about_a_timer_reaches_the_router(utterance: str) -> None:
    """The statement gate is for statements only (review 2026-09-30): an
    imperative to stop or cancel, a how-long question, a timer going off
    right now, a command after the statement, or "why don't you ..." makes
    the turn a routed one, offered the timer and reminder tools — whose
    cancels acknowledge a fire that just went off in the room. Sent to Q&A
    with no tools, nothing was acknowledged and nothing stopped."""
    normalized = _normalize(utterance)
    assert not answers_without_tools(normalized)
    offered = _offered(utterance)
    assert "timer" in offered and "reminder" in offered
    assert offered == _offered("")


@pytest.mark.parametrize(
    "utterance",
    [
        "my reminder for ten minutes didn't go off",
        "you have a reminder in ten minutes",
        "the reminder in ten minutes is for the oven",
        "i set a reminder for 10 minutes and it never went off",
        "that reminder was useless",
        "why is the timer beeping",
        "why don't my reminders work",
        "who didn't hear the reminder",
    ],
)
def test_statements_about_a_timer_still_go_straight_to_qa(utterance: str) -> None:
    assert answers_without_tools(_normalize(utterance))


def test_tools_offered_only_on_request_are_appended_after_the_usual_ones() -> None:
    """double_check and news are offered only when asked for; they go after
    calculator and library (on offer unless ruled out), so asking for one
    APPENDS a tool: the router re-reads that schema, not the ~900 tokens
    of calculator and library behind it, and the next ordinary turn finds
    its cached prefix intact."""
    usual = _offered("play some jazz in the kitchen")
    assert usual[-2:] == ["calculator", "library"]
    for utterance, extra in (
        ("fact check what you just said", ["double_check"]),
        ("what's happening in the world today", ["news"]),
        ("double check the latest news about the 3 timers i set", ["double_check", "news"]),
    ):
        names = _offered(utterance)
        assert names == usual + extra, utterance


def test_an_ordinary_turn_offers_the_warm_up_list() -> None:
    """What the boot warm-up primes (offered_tool_schemas("")) is exactly
    what an ordinary routed turn offers, so the first turn finds it cached."""
    assert _offered("") == _offered("remind me to call mom at five")
    assert _offered("") == _offered("could you put on something relaxing")


# ─── Straight to QA ───────────────────────────────────────────────────


@pytest.mark.parametrize("case", CORPUS, ids=_ids(CORPUS))
def test_only_qa_utterances_skip_the_router(case) -> None:
    """Every utterance that goes straight to the Q&A model must be one the
    corpus expects QA to answer; a handler case must reach the router."""
    if answers_without_tools(_normalize(case["utterance"])):
        assert case["handler"] is None, (
            f"{case['utterance']!r} would skip the router but belongs to {case['handler']!r}"
        )


@pytest.mark.parametrize(
    "utterance",
    [
        # the bait class (F-V002/F-V004) and the measured slow answers
        "who wrote the odyssey", "who wrote pride and prejudice", "who painted the mona lisa",
        "who invented the telephone", "where is the eiffel tower", "why is the sky blue",
        "tell me who wrote the odyssey", "do you know why the sky is blue",
        "who won the 1998 world cup", "tell me a joke", "tell me another joke",
        "tell me a fun fact", "give me a fun fact", "tell me some facts about the moon",
        "tell me a story", "tell me a bedtime story about a dragon", "tell me a riddle",
        "tell me something interesting", "make me laugh", "explain how a rainbow forms",
    ],
)
def test_plain_questions_and_requests_skip_the_router(utterance: str) -> None:
    assert answers_without_tools(_normalize(utterance))


@pytest.mark.parametrize(
    "utterance",
    [
        # about the house, the speaker or something pointed at
        "who sings creep", "whose album is ok computer", "who is the artist on this track",
        "where did i put that playlist", "why is the wifi so slow",
        "where did i leave off in my audiobook", "who is in the kitchen", "why did you say that",
        "who is this", "where are my notes", "who is home", "where is everyone",
        "who is at the door", "why is the music off", "where's the timer",
        "tell me a joke about my dog", "tell me a news story", "tell me the stories",
        # openers that front real handler turns
        "what is the capital of mongolia", "how many days until christmas",
        "what time is it", "tell me about the history of rome",
    ],
)
def test_questions_about_the_house_still_reach_the_router(utterance: str) -> None:
    assert not answers_without_tools(_normalize(utterance))


# ─── Cue words (a false positive changes the router's prompt) ─────────


@pytest.mark.parametrize(
    ("utterance", "tool", "offered"),
    [
        # "history" held "story"; "reporter", "topical" held "report", "topic"
        ("tell me about the history of rome", "news", False),
        ("who was the first reporter on the moon", "news", False),
        ("is that topical", "news", False),
        ("tell me a story", "news", False),
        ("i want to hear a short story about pirates", "news", False),
        ("tell me a news story", "news", True),
        ("what's the top story", "news", True),
        ("read me the stories", "news", True),
        ("any reports on the election", "news", True),
        # everyday words that are not a request to verify
        ("tell me a fun fact", "double_check", False),
        ("remind me in twenty minutes to check the oven", "double_check", False),
        ("make sure the timer is set", "double_check", False),
        ("i really want some jazz", "double_check", False),
        ("actually play the other one", "double_check", False),
        ("i bet it rains", "double_check", False),
        ("what's the source of the nile", "double_check", True),
        # and the ones that are
        ("is that right", "double_check", True),
        ("is that really true", "double_check", True),
        ("are you sure", "double_check", True),
        ("you sure", "double_check", True),
        ("that's not right", "double_check", True),
        ("what's your source", "double_check", True),
        ("can you check that", "double_check", True),
        ("really", "double_check", True),
        ("is that a fact", "double_check", True),
        ("for real", "double_check", True),
        # doubt said outright, and a request to look it up (2026-09-30:
        # withheld, these went to the Q&A model instead of a check)
        ("that can't be right", "double_check", True),
        ("that can't be true", "double_check", True),
        ("that cannot be correct", "double_check", True),
        ("that couldn't possibly be true", "double_check", True),
        ("check online", "double_check", True),
        ("can you check online", "double_check", True),
        ("look that up on the internet", "double_check", True),
        ("google it", "double_check", True),
        # and the everyday uses of the same words
        ("i can't be late for the bus", "double_check", False),
        ("search for jazz", "double_check", False),
        ("google maps says it's twenty minutes", "double_check", False),
        # documents (D7): a letter to write, dictation, or a named kind of
        # document to read; never "read" or "letter" in passing
        ("i'd like you to take down a letter for me", "documents", True),
        ("could you start dictation", "documents", True),
        ("can you read the tenancy agreement out", "documents", True),
        ("what letter comes after b", "documents", False),
        ("i read that somewhere", "documents", False),
        ("read the room", "documents", False),
        ("tell me about the history of rome", "documents", False),
    ],
)
def test_cue_words(utterance: str, tool: str, offered: bool) -> None:
    assert (tool in _offered(utterance)) is offered, utterance


def test_every_registered_handler_is_offered_for_a_plain_command() -> None:
    """The gate withholds only on evidence — a command with a digit, a
    verification word, a news word and a music-names cue ("other names",
    music_alias's on-request tool) in it must see every tool."""
    names = _offered(
        "double check the latest news about the 3 timers i set and their other names"
        " on my calendar for the printer and write a letter on my list with the photos"
    )
    assert set(names) == {h.name for h in HANDLERS} - NEVER_OFFERED


# ─── Routing prompt ───────────────────────────────────────────────────


class _RecordingChat:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def __call__(self, **kwargs):
        self.calls.append(kwargs)
        return {"message": {"content": "Homer"}}


@pytest.mark.asyncio
async def test_route_sends_the_knowledge_question_prompt() -> None:
    """Pin the two sentences that name the failure mode, so a prompt
    tidy-up can't quietly drop them."""
    chat = _RecordingChat()
    c = RealOllamaClient.__new__(RealOllamaClient)
    c._client = type("C", (), {"chat": staticmethod(chat)})()
    c._tool_model = "qwen3:8b"
    c._qa_model = "llama3.2:3b"
    c._tool_think = False
    c._send_think = False
    c._keep_alive = None
    c._send_keep_alive = False

    out = await c.route("who wrote the odyssey", offered_tool_schemas("who wrote the odyssey"))
    assert out is None
    system = chat.calls[0]["messages"][0]["content"]
    assert system == ROUTER_SYSTEM_PROMPT
    assert "NO tool call" in system
    assert "a question is not a claim" in system
    offered = {t["function"]["name"] for t in chat.calls[0]["tools"]}
    assert "calculator" not in offered and "double_check" not in offered


# ─── Router integration (needs the test DB) ───────────────────────────


@requires_db
@pytest.mark.asyncio
async def test_router_offers_gated_schemas_and_ignores_withheld_calls(db_session) -> None:
    """The router hands the client the gated list, and a call naming a
    tool that wasn't offered is treated as the QA fallthrough."""
    seen: dict[str, list[str]] = {}

    class _BaitingOllama:
        async def route(self, transcript, tool_schemas):
            seen["names"] = [s["name"] for s in tool_schemas]
            return {"handler": "double_check", "args": {"claim": "radiohead sings creep"}}

        async def qa(self, transcript, system_prompt=None, history=None):
            return "(stub)"

        async def qa_with_uncertainty(self, transcript, history=None, profile_prefix=None):
            from domovoi.clients.ollama import QAWithUncertainty

            return QAWithUncertainty(answer="Homer.", needs_verification=False, candidate_claim="")

        async def extract_search_subject(self, transcript, history=None):
            from domovoi.clients.ollama import SearchSubject

            return SearchSubject(subject="", refined_query=transcript)

    with patch("domovoi.router.get_ollama_client", lambda: _BaitingOllama()):
        # A who-question about music reaches the router with the ordinary
        # list (calculator and library on offer, double_check withheld),
        # and the model names the withheld tool.
        response = await route(
            Intent(transcript="who sings creep", room_id="kitchen"),
            Context(room_id="kitchen", online=True),
            db_session,
        )
        await db_session.commit()

    assert "calculator" in seen["names"]
    assert "library" in seen["names"]
    assert "double_check" not in seen["names"]
    assert response.matched_handler is None
    assert response.matched_path == "qa"
    assert "Homer" in response.text


@requires_db
@pytest.mark.asyncio
async def test_a_plain_question_never_asks_the_tool_model(db_session) -> None:
    """"who wrote the odyssey" goes straight to the Q&A model: no router
    call to answer it in throwaway text, and no bait tool to pick."""
    routed: list[str] = []

    class _Ollama:
        async def route(self, transcript, tool_schemas):
            routed.append(transcript)
            return {"handler": "calculator", "args": {"action": "arithmetic", "expression": "1+1"}}

        async def qa_with_uncertainty(self, transcript, history=None, profile_prefix=None):
            from domovoi.clients.ollama import QAWithUncertainty

            return QAWithUncertainty(answer="Homer.", needs_verification=False, candidate_claim="")

    with patch("domovoi.router.get_ollama_client", lambda: _Ollama()):
        for utterance in ("Who wrote the Odyssey?", "Tell me a joke.", "Tell me a fun fact."):
            response = await route(
                Intent(transcript=utterance, room_id="kitchen"),
                Context(room_id="kitchen", online=True),
                db_session,
            )
            assert (response.matched_path, response.text) == ("qa", "Homer."), utterance
        await db_session.commit()

    assert routed == []


# ─── Live core (opt-in) ───────────────────────────────────────────────


_LIVE_URL = os.environ.get("DOMOVOI_EVAL_CORE_URL", "").strip()


def _load_eval_script():
    spec = importlib.util.spec_from_file_location(
        "eval_routing", REPO_ROOT / "scripts" / "eval_routing.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    # Registered first: its @dataclass classes look their module up there.
    sys.modules.setdefault("eval_routing", module)
    spec.loader.exec_module(module)
    return sys.modules["eval_routing"]


def test_eval_core_mode_sends_the_household_token() -> None:
    """--core posts with the household token (X-Device-Token): a set-up
    core answers /v1/intent 401 without it (manual-content finding 4.12)."""
    ev = _load_eval_script()
    assert ev.core_headers("tok-123") == {
        "Content-Type": "application/json", "X-Device-Token": "tok-123",
    }
    assert ev.core_headers(None) == {"Content-Type": "application/json"}
    assert ev.core_headers("  ") == {"Content-Type": "application/json"}

    sent: list = []

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b'{"matched_handler": "timer", "matched_path": "fast", "text": "ok"}'

    def fake_urlopen(req, timeout):
        sent.append(dict(req.header_items()))
        return _Resp()

    cases = [ev.Case("set a timer for 10 minutes", "timer", "fast", ["action"], "")]
    with patch.object(ev.urllib.request, "urlopen", fake_urlopen):
        results = ev.run_core(cases, "http://core.invalid:6370", "eval", 5.0, token="tok-123")
    assert results[0].ok
    assert sent[0].get("X-device-token") == "tok-123"


@pytest.mark.skipif(not _LIVE_URL, reason="set DOMOVOI_EVAL_CORE_URL=http://host:6370 to run the corpus against a live core")
def test_live_core_routes_the_corpus() -> None:
    ev = _load_eval_script()
    cases = ev.load_corpus(CORPUS_PATH)
    results = ev.run_core(
        cases, _LIVE_URL, os.environ.get("DOMOVOI_EVAL_ROOM", "eval"), 120.0,
        token=os.environ.get("DOMOVOI_EVAL_TOKEN"),
    )
    bad = [
        f"{r.utterance!r}: want {r.expected_handler}/{r.expected_path or '*'} "
        f"got {r.got_handler}/{r.got_path} ({r.detail})"
        for r in results
        if not r.ok
    ]
    assert not bad, "misrouted on live core:\n" + "\n".join(bad)
