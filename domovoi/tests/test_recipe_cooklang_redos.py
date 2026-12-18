"""Cooklang parsing stays linear on hostile input (CodeQL 191, 194, 195).

The block-comment and section-line regexes were quadratic: an unterminated
"[-[-[-..." or "=x" + a long run of spaces + "y" took seconds at 40 KB and
far longer at the 200 KB cap, and the dashboard route parsed on the event
loop. The replacements must give the same result as the old regexes on
ordinary input and finish quickly on the hostile ones.
"""

from __future__ import annotations

import asyncio
import inspect
import re
import time

import pytest

from domovoi.recipes import parse as P

# The regexes the fix replaced, kept here only to compare results.
_OLD_BLOCK_COMMENT_RE = re.compile(r"\[-.*?-\]", re.S)
_OLD_SECTION_RE = re.compile(r"^=+\s*(.*?)\s*=*$")

BLOCK_CASES = [
    "",
    "no comments here",
    "Boil [- a note -] water.",
    "a [-one-] b [-two-] c",
    "[--]",
    "[-]-]",
    "a [- spans\nlines -] b",
    "unterminated [- stays as it is",
    "a [-x-] b [- open",
    "[-[-[- -]",
    "-] before [- x -] after",
    "[- a -] [- b",
]

SECTION_CASES = [
    "=",
    "==",
    "= Dough =",
    "== Dough ==",
    "=Dough",
    "= Dough",
    "== Filling and topping ==",
    "= a = b =",
    "=a= =",
    "== = ==",
    "= =a",
    "=   spaced   title   =",
    "===",
    "= Sauce ===",
]


@pytest.mark.parametrize("text", BLOCK_CASES)
def test_block_comments_match_the_old_regex(text: str) -> None:
    assert P._cl_strip_block_comments(text) == _OLD_BLOCK_COMMENT_RE.sub(" ", text)


@pytest.mark.parametrize("line", SECTION_CASES)
def test_section_titles_match_the_old_regex(line: str) -> None:
    m = _OLD_SECTION_RE.match(line)
    assert m is not None
    assert P._cl_section_title(line) == m.group(1)


def test_a_whole_recipe_parses_as_before() -> None:
    text = (
        ">> title: Bread\n\n"
        "== Dough ==\n"
        "Mix @flour{500%g} and @water{300%ml} [- warm, not hot -] in a #bowl{}.\n\n"
        "= Bake =\n"
        "Bake for ~{30%minutes}. -- keep an eye on it\n"
    )
    r = P.parse_cooklang(text)
    assert r is not None
    assert [s["section"] for s in r.steps] == ["Dough", "Bake"]
    assert "warm" not in r.steps[0]["text"]
    assert r.ingredients == ["500 g flour", "300 ml water"]


def _fast(fn, *args) -> float:
    t = time.perf_counter()
    fn(*args)
    return time.perf_counter() - t


def test_unterminated_block_comments_at_the_cap_are_fast() -> None:
    hostile = "[-" * 100_000                      # 200 KB, never closed
    assert _fast(P.parse_cooklang, hostile) < 2.0
    assert P._cl_strip_block_comments(hostile) == hostile


def test_a_long_section_line_at_the_cap_is_fast() -> None:
    hostile = "=x" + " " * 199_990 + "y"
    assert _fast(P.parse_cooklang, hostile + "\nStir.") < 2.0
    assert P._cl_section_title(hostile) == hostile[1:]


def test_the_dashboard_route_parses_off_the_event_loop() -> None:
    from web.backend.api import recipes as route

    src = inspect.getsource(route.parse_cooklang)
    assert "asyncio.to_thread(P.parse_cooklang" in src
    assert asyncio.iscoroutinefunction(route.parse_cooklang)
