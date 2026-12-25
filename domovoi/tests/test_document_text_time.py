"""A document's text, or a long dictation, must not buy minutes of server time.

Reading a document aloud, printing markdown and taking a letter down each
had patterns whose time grew with the square of a run of spaces, "[" or
"*" (20,000 spaces: 2-4 s). Reading caps a document at
``doc_extract.MAX_TEXT_CHARS`` and printing at
``render_worker.MAX_TEXT_BYTES``, and one line may be all of it, so each
is timed at its cap. A dictated utterance has no cap of its own for speech,
so it is timed at the same size. The new readers are held equal to the old
patterns (kept here, as the oracle).
"""

from __future__ import annotations

import inspect
import random
import re
import time

import pytest

from domovoi.doc_extract import MAX_TEXT_CHARS
from domovoi.drafts import blocks
from domovoi.printing import templates
from domovoi.printing.render_worker import MAX_TEXT_BYTES
from domovoi.tests.linear_time import assert_linear
from domovoi.voice_docs import letters, reading

def _fill(unit: str, size: int) -> str:
    return (unit * (size // len(unit) + 1))[:size]


def _random_texts(alphabet, seed: int, n: int = 20000, longest: int = 16):
    rng = random.Random(seed)
    for _ in range(n):
        yield "".join(rng.choice(alphabet) for _ in range(rng.randint(0, longest)))


@pytest.mark.parametrize("make", [
    lambda n: "---" + " " * n + "x",
    lambda n: "|---|" + " " * n + "x",
    lambda n: _fill("[", n),
    lambda n: _fill("[", n - 1) + "]",
    lambda n: _fill("[a](", n),
    lambda n: _fill("[]()", n),
], ids=["spaces-after-dashes", "spaces-after-pipe", "brackets", "brackets-closed", "no-paren", "empty"])
def test_reading_a_document_at_the_cap_is_fast(make) -> None:
    assert_linear(reading.sentences_of, lambda n: ([{"text": make(n)}],), MAX_TEXT_CHARS)


@pytest.mark.parametrize("unit", ["[", "[a](", " *a", " *a\n*"])
def test_printing_markdown_at_the_cap_is_fast(unit: str) -> None:
    assert_linear(templates._inline, lambda n: (_fill(unit, n),), MAX_TEXT_BYTES)
    assert_linear(templates._inline, lambda n: (_fill(unit, n - 1) + "]",), MAX_TEXT_BYTES)


@pytest.mark.parametrize("unit", [" ", " new", "new line "])
def test_a_long_dictation_is_fast(unit: str) -> None:
    assert_linear(letters.clean_dictation, lambda n: ("a" + _fill(unit, n) + "x",), MAX_TEXT_CHARS)


def test_the_timing_check_fails_a_quadratic_reader() -> None:
    def quadratic(n: int) -> None:
        # Work, not a sleep: only CPU time counts.
        end = time.thread_time() + 1.6 * (n / 100) ** 2
        while time.thread_time() < end:
            pass

    with pytest.raises(AssertionError):
        assert_linear(quadratic, lambda n: (n,), 100)


def test_a_document_is_made_speakable_off_the_event_loop() -> None:
    assert "asyncio.to_thread(sentences_of" in inspect.getsource(reading.load)


_OLD_TABLE_RULE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)*\|?\s*$")
_OLD_READING_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_OLD_PRINT_LINK = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
_OLD_ITALIC = re.compile(r"(?<![*\w])\*(?!\s)(.+?)(?<!\s)\*(?![*\w])")
_OLD_NEW_PARAGRAPH = re.compile(r"\s*\bnew (?:paragraph|line)\b[.,]?\s*")


def test_table_rules_are_the_same_lines_as_before() -> None:
    parts = ["---", "-", "|", ":", " ", "  ", "\t", "x"]
    matched = 0
    for s in _random_texts(parts, 1, n=40000, longest=9):
        old = bool(_OLD_TABLE_RULE.match(s))
        assert bool(reading._TABLE_RULE.match(s)) == old, repr(s)
        matched += old
    assert matched > 500  # the fuzz reaches real table rules, not only misses


@pytest.mark.parametrize("old,kwargs", [
    (_OLD_READING_LINK, {"need_label": True}),
    (_OLD_PRINT_LINK, {"need_label": True, "need_target": True}),
], ids=["reading", "printing"])
def test_links_are_unwrapped_as_the_patterns_did(old: re.Pattern[str], kwargs: dict) -> None:
    for s in _random_texts(["[", "]", "(", ")", "a", " ", "\n", "[a](b)", "]("], 2):
        assert blocks.strip_links(s, **kwargs) == old.sub(r"\1", s), repr(s)


def test_italics_are_marked_as_the_pattern_did() -> None:
    marked = 0
    for s in _random_texts(["*", "a", " ", "\n", ".", "_", "é", " *a", "a* "], 3, n=40000):
        want = _OLD_ITALIC.sub(r"<i>\1</i>", s)
        assert templates._italic(s) == want, repr(s)
        marked += want != s
    assert marked > 500


def test_dictation_is_tidied_as_before() -> None:
    words = ["new", "line", "paragraph", " ", "  ", "\n", "\n\n", ".", ",", "a", "newline", "renew"]
    words += ["new line", "new paragraph"]
    for s in _random_texts(words, 4, longest=10):
        sub = _OLD_NEW_PARAGRAPH.sub("\n\n", s)
        want = "\n\n".join(" ".join(p.split()) for p in sub.split("\n\n")).strip()
        assert letters.clean_dictation(s) == want, repr(s)
