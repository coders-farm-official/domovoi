"""Starting a routine by voice or typed chat (1.6.0,
domovoi/routines/triggers.py, domovoi/handlers/routines.py): the words
reach the routine, and a routine never shadows a command the house has.

* the name alone, a phrase alone, "run <name>", "start the <name> routine",
  with the punctuation and politeness a transcript carries;
* every utterance of the two routing corpora (scripts/routing_corpus.json
  and test_early_commit's CORPUS) routes exactly as before when routines
  exist, and still does when EVERY one of those utterances is itself a
  routine's name (band order: the command wins);
* the routines handler's paths are whole-utterance and never greedy;
* "run the X routine" for no such routine answers instead of guessing;
* the save-time check names the command a phrase already is;
* typed chat hands a routine's words to the house like a voice command.
No database.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from domovoi import typed_chat
from domovoi.handlers import HANDLER_BY_NAME
from domovoi.models import Context
from domovoi.plugins_runtime.contracts import is_greedy_unanchored
from domovoi.router import plan_route
from domovoi.routines import triggers
from domovoi.tests.test_early_commit import CORPUS as EARLY_CORPUS

REPO_ROOT = Path(__file__).resolve().parents[2]
ROUTING_CORPUS = [
    c["utterance"]
    for c in json.loads((REPO_ROOT / "scripts" / "routing_corpus.json").read_text(encoding="utf-8"))["cases"]
]
CORPUS = sorted({u.strip() for u in ROUTING_CORPUS + list(EARLY_CORPUS) if u.strip()})

HOUSE = [
    (1, "Goodnight", ["bedtime", "lights out please"]),
    (2, "Good morning", []),
    (3, "Movie time", ["cinema mode"]),
]


def _plan_name(utterance: str) -> str | None:
    plan = plan_route(utterance)
    return None if plan is None else plan.handler.name


@pytest.fixture
def house_routines():
    triggers.load(HOUSE)
    yield
    triggers.clear()


@pytest.mark.parametrize("said, routine", [
    ("goodnight", "Goodnight"),
    ("Goodnight.", "Goodnight"),
    ("goodnight!", "Goodnight"),
    ("bedtime", "Goodnight"),
    ("lights out, please", "Goodnight"),
    ("run goodnight", "Goodnight"),
    ("Run the Goodnight routine.", "Goodnight"),
    ("start my goodnight routine", "Goodnight"),
    ("please run goodnight", "Goodnight"),
    ("can you start the movie time routine", "Movie time"),
    ("good morning", "Good morning"),
    ("cinema mode", "Movie time"),
])
def test_the_routines_words_reach_it(house_routines, said: str, routine: str) -> None:
    plan = plan_route(said)
    assert plan is not None and plan.handler.name == "routines", said
    entry = triggers.lookup(plan.match.group("routine") if "routine" in plan.match.groupdict()
                            and plan.match.group("routine") else plan.match.group("name"))
    assert entry is not None and entry.name == routine


@pytest.mark.parametrize("said", [
    "goodnight moon", "run", "start the music", "run the dishwasher", "bedtime story",
    "tell me a bedtime story", "good morning to you too", "goodnight everyone in the kitchen",
    "run bedtime",  # a phrase isn't a name: "run" goes with names only
])
def test_nothing_near_the_words_is_taken(house_routines, said: str) -> None:
    assert _plan_name(said) != "routines", said


def test_an_empty_house_takes_nothing() -> None:
    triggers.clear()
    for said in ("goodnight", "run goodnight", "bedtime"):
        assert _plan_name(said) is None


def test_no_corpus_command_changes_route_when_routines_exist() -> None:
    triggers.clear()
    before = {u: _plan_name(u) for u in CORPUS}
    triggers.load(HOUSE)
    try:
        after = {u: _plan_name(u) for u in CORPUS}
    finally:
        triggers.clear()
    changed = {u: (before[u], after[u]) for u in CORPUS if before[u] != after[u]}
    assert not changed


def test_a_routine_named_after_a_command_never_takes_it() -> None:
    """Worst case: every corpus utterance is also a routine's name (the
    page refuses such phrases; a plugin installed later may add a command
    with a routine's words). Every command the house had still wins."""
    triggers.clear()
    before = {u: _plan_name(u) for u in CORPUS}
    triggers.load([(i, u, [u]) for i, u in enumerate(CORPUS, 1)])
    try:
        for u, was in before.items():
            if was is not None:
                assert _plan_name(u) == was, u
    finally:
        triggers.clear()


def test_the_paths_are_whole_utterance_and_never_greedy(house_routines) -> None:
    handler = HANDLER_BY_NAME["routines"]
    assert handler.priority_band >= 900
    for fp in handler.fast_paths:
        assert not is_greedy_unanchored(fp.pattern), fp.pattern.pattern
        assert fp.pattern.pattern.startswith("^") and fp.pattern.pattern.endswith("$")
        assert fp.early_commit is None
    assert not handler.offers_tool("run goodnight")


def test_the_table_survives_a_reload_and_drops_disabled_routines() -> None:
    triggers.load(HOUSE)
    assert _plan_name("cinema mode") == "routines"
    triggers.load(HOUSE[:2])
    assert _plan_name("cinema mode") is None
    assert _plan_name("goodnight") == "routines"
    triggers.clear()


async def test_run_the_x_routine_with_no_such_routine_says_so() -> None:
    triggers.clear()
    plan = plan_route("run the pancake routine")
    assert plan is not None and plan.handler.name == "routines"
    response = await plan.fast_path.method(plan.handler, plan.match, Context(), None)
    assert response.text.startswith("I don't have a routine called pancake.")
    assert response.matched_handler == "routines"


def test_the_save_check_names_the_command_a_phrase_already_is() -> None:
    assert triggers.taken_by("stop the music") == "Music"
    assert triggers.taken_by("What time is it?") == "Clock"
    assert triggers.taken_by("set a timer for 10 minutes") == "Timers"
    assert triggers.taken_by("goodnight") is None
    assert triggers.taken_by("movie time") is None


def test_typed_chat_hands_a_routines_words_to_the_house(house_routines) -> None:
    for said in ("goodnight", "run goodnight", "start the movie time routine"):
        plan = plan_route(said)
        assert typed_chat.hands_to_router(plan, said), said
    assert "routines" not in typed_chat.CHAT_OWN_HANDLERS
