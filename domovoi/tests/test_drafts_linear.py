"""Reading a draft stays linear on hostile input, and off the event loop.

A household device can save a 200,000-character draft, and every list, save
and export reads it again. Five readers were worse than linear (DOC-1): the
italic pattern (40,000 characters: 3.6 s), the heading pattern (5,000 spaces:
98 s; the same pattern read .md documents), the cut of an over-long word in
the layout, the section split of a long version and the trim of a model's
reply. Each replacement is held equal to the code it replaced (kept here as
the oracle) and timed on input the old code could not finish.
"""

from __future__ import annotations

import asyncio
import random
import re
import time

import pytest

from domovoi.doc_extract import plain
from domovoi.drafts import blocks, layout, metrics, phrases, prompts
from domovoi.tests.linear_time import assert_linear
from web.backend.api import chat_drafts

OLD_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
OLD_MD_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
OLD_ITALIC = re.compile(r"(?<![A-Za-z0-9_*])([*_])(?![ \t])(.+?)(?<![ \t])\1(?![A-Za-z0-9_*])")

# The whole cap, or past it; the old code was off this by orders of magnitude.
CAP = 200_000

WORDS = ["rent", "May", "I", "can", "a_b", "2*3", "café", "naïve", "Acme,", "(see)", "Re:", "-", "•", "#"]
MARKS = ["*", "_", "**", "__", "`", "***"]


def _old_heading(line: str, *, allow_empty: bool = True):
    m = (OLD_HEADING if allow_empty else OLD_MD_HEADING).match(line)
    return (len(m.group(1)), m.group(2)) if m else None


def _noise(rng: random.Random, alphabet: str, most: int = 24) -> str:
    return "".join(rng.choice(alphabet) for _ in range(rng.randrange(most)))


def _marked(rng: random.Random) -> str:
    out = []
    for _ in range(rng.randrange(1, 12)):
        word = rng.choice(WORDS)
        if rng.random() < 0.4:
            mark = rng.choice(MARKS)
            word = mark + word + (" " + rng.choice(WORDS) if rng.random() < 0.3 else "") + mark
        out.append(word)
    return " ".join(out)


def _document(rng: random.Random) -> str:
    lines = []
    for _ in range(rng.randrange(1, 15)):
        kind = rng.choice(["#", "##", "###", "-", "1.", "**", "", "", "```", "---"])
        if kind == "**":
            lines.append(f"**{_marked(rng)}**")
        elif kind in ("```", "---"):
            lines.append(kind)
        elif kind.startswith("#"):
            lines.append(f"{kind} {_marked(rng)}{rng.choice(['', ' ##', '#', '   '])}")
        else:
            lines.append(f"{kind} {_marked(rng)}".strip())
    return "\n".join(lines)


# ─── The same result as before ──────────────────────────────────────────────

ITALIC_CASES = [
    "", "*", "**", "***", "* *", "*a*", "_a_", "*a_", "a*b*", "*a*b", "(*a*)", "*a * b*", "* a*",
    "*a *", "*a* *b*", "**a**", "*a**b*", "_a_b_", "__a__", "*\ta*", "*a\nb*", "*a*\n*b*", "é*a*é",
    "*a *b* c*", "_ _a_ _", "x_*y*_x",
]


def test_italics_are_read_as_the_old_pattern_read_them() -> None:
    rng = random.Random(1)
    cases = ITALIC_CASES + [_noise(rng, "ab *_ \t\n.(") for _ in range(30_000)]
    cases += [_marked(rng) for _ in range(5_000)]
    for s in cases:
        assert blocks.strip_italics(s) == OLD_ITALIC.sub(r"\2", s), repr(s)


@pytest.mark.parametrize("allow_empty", [True, False])
def test_headings_are_read_as_the_old_patterns_read_them(allow_empty: bool) -> None:
    rng = random.Random(2)
    cases = ["", "#", "# ", "#  ", "# #", "# ##", "#a", "# a", "# a ##", "# a#", "# a # b #  ",
             "####### a", "###### a", " # a", "#\ta", "#\u00a0a"]
    cases += [_noise(rng, "# ab\t\u00a0.", 14) for _ in range(30_000)]
    cases += ["#" * rng.randrange(1, 8) + _noise(rng, "# a \t", 10) for _ in range(10_000)]
    for s in cases:
        assert blocks.split_heading(s, allow_empty=allow_empty) == _old_heading(s, allow_empty=allow_empty), repr(s)


def test_whole_documents_parse_as_before(monkeypatch) -> None:
    rng = random.Random(3)
    documents = [_document(rng) for _ in range(2_000)]
    documents += [_noise(rng, "ab #*_-`\n\n[]() \\", 80) for _ in range(3_000)]
    new = [blocks.parse(d) for d in documents]
    new_md = [plain.blocks_of(d, True) for d in documents]
    monkeypatch.setattr(blocks, "strip_italics", lambda s: OLD_ITALIC.sub(r"\2", s))
    monkeypatch.setattr(blocks, "split_heading", _old_heading)
    monkeypatch.setattr(plain, "split_heading", _old_heading)
    for d, got, got_md in zip(documents, new, new_md):
        assert got == blocks.parse(d), repr(d)
        assert got_md == plain.blocks_of(d, True), repr(d)


def _old_cut(cur: str, font, size: int, room: int) -> list[str]:
    pieces = []
    while not layout.fits(cur, font, size, room) and len(cur) > 1:
        n = len(cur) - 1
        while n > 1 and not layout.fits(cur[:n], font, size, room):
            n -= 1
        pieces.append(cur[:n])
        cur = cur[n:]
    return pieces + [cur]


def test_a_long_word_is_cut_where_it_was() -> None:
    rng = random.Random(4)
    font = metrics.font("LiberationSans-Regular")
    for _ in range(600):
        word = "".join(rng.choice("iW.m1\u200b\u00e9-") for _ in range(rng.randrange(1, 120)))
        size = rng.choice([900, 1100, 2000])
        # From narrower than one letter to wider than the word.
        room = rng.choice([1, 300, 1000, 5000, 20_000, 200_000])
        assert layout._cut_word(word, font, size, room) == _old_cut(word, font, size, room), (word, size, room)


def _old_sections(markdown: str, limit: int) -> list[str]:
    lines = markdown.replace("\r\n", "\n").split("\n")
    pieces: list[list[str]] = [[]]
    has_heads = any(ln.startswith("## ") for ln in lines)
    for ln in lines:
        start = ln.startswith("## ") if has_heads else (
            not ln.strip() and pieces[-1] and sum(len(x) for x in pieces[-1]) > limit // 2)
        if start and pieces[-1]:
            pieces.append([])
        pieces[-1].append(ln)
    out: list[str] = []
    for p in pieces:
        chunk = "\n".join(p).strip()
        if not chunk:
            continue
        if out and len(out[-1]) + len(chunk) + 2 <= limit:
            out[-1] = out[-1] + "\n\n" + chunk
        else:
            out.append(chunk)
    return out or [markdown]


def test_a_long_version_is_split_where_it_was() -> None:
    rng = random.Random(5)
    for _ in range(2_000):
        body = "\n".join(rng.choice(["", "", "word " * rng.randrange(1, 9), "## Part", "  "])
                         for _ in range(rng.randrange(1, 40)))
        limit = rng.choice([10, 40, 100, 1000])
        assert chat_drafts.split_sections(body, limit) == _old_sections(body, limit), (body, limit)


def test_a_reply_is_trimmed_as_before() -> None:
    reply = "\n\nSure, here it is:\n\n```\nHi Sam,\n\nThe rent.  \n```\n\nLet me know.\n\n"
    assert prompts.clean(reply) == "Hi Sam,\n\nThe rent."
    assert prompts.clean("Here is one:\n\nHere's the letter:\n\nOk.\n") == ""
    assert prompts.clean("\n \n") == ""


# ─── Quickly on the worst input ─────────────────────────────────────────────

HOSTILE = {
    "unclosed openers": lambda n: " *a" * (n // 3),
    "unclosed openers of both kinds": lambda n: " *a _b" * (n // 6),
    "nested openers": lambda n: "(*_" * (n // 3),
    "openers and line marks": lambda n: " **a __b `c [d *e" * (n // 16),
    "heading with a run of spaces": lambda n: "# a" + " " * n + "b",
    "heading with a run of hashes": lambda n: "# a" + " #" * (n // 2) + "b",
    "bullet with spaces": lambda n: "-" + " " * n + "x",
}


@pytest.mark.parametrize("name", sorted(HOSTILE))
def test_a_hostile_draft_at_the_cap_parses_quickly(name: str) -> None:
    assert_linear(blocks.parse, lambda n: (HOSTILE[name](n),), CAP)


def test_a_hostile_markdown_document_reads_quickly() -> None:
    assert_linear(plain.blocks_of, lambda n: ("# a" + " " * n + "b", True), CAP)


def test_one_word_at_the_cap_lays_out_quickly() -> None:
    from domovoi.drafts import templates

    template = templates.get("letter-block")
    assert_linear(layout.layout, lambda n: ("a" * n, template), CAP)


def test_blank_lines_at_the_cap_split_and_trim_quickly() -> None:
    assert_linear(chat_drafts.split_sections, lambda n: ("x" + "\n" * n + "y",), CAP)
    assert_linear(prompts.clean, lambda n: ("\n" * n + "x",), CAP)


# ─── Off the event loop ─────────────────────────────────────────────────────

SLOW_SEC = 0.4


async def _ticks_during(coro) -> int:
    """How often the loop got a turn while ``coro`` ran."""
    ticks = 0

    async def tick() -> None:
        nonlocal ticks
        while True:
            await asyncio.sleep(0.01)
            ticks += 1

    other = asyncio.create_task(tick())
    try:
        await coro
    finally:
        other.cancel()
    return ticks


def _slow(real):
    def parse(markdown):
        time.sleep(SLOW_SEC)
        return real(markdown)

    return parse


class _Rows:
    """A session whose every query answers with one version row."""

    async def execute(self, *_a, **_k):
        row = {"version": 1, "body": "Dear Sam", "author": "person", "device_id": None,
               "created_at": None, "saved": None}

        class Result:
            def mappings(self):
                return self

            def all(self):
                return [row]

            def first(self):
                return row

        return Result()


@pytest.mark.parametrize("read", ["_version", "_versions"])
def test_reading_versions_parses_off_the_event_loop(monkeypatch, read: str) -> None:
    monkeypatch.setattr(blocks, "parse", _slow(blocks.parse))
    args = (_Rows(), 1, None) if read == "_version" else (_Rows(), 1)
    assert asyncio.run(_ticks_during(getattr(chat_drafts, read)(*args))) >= 5


def test_a_hand_edit_is_parsed_off_the_event_loop(monkeypatch) -> None:
    from fastapi import HTTPException

    monkeypatch.setattr(blocks, "parse", _slow(blocks.parse))

    async def edit() -> None:
        # No words: refused after the parse, before the database.
        with pytest.raises(HTTPException) as refused:
            await chat_drafts.edit_draft(1, chat_drafts.EditBody(text="---", base_version=1))
        assert refused.value.status_code == 422

    assert asyncio.run(_ticks_during(edit())) >= 5


# ─── Polite endings (phrases.py) ────────────────────────────────────────

OLD_POLITE_END = re.compile(r"(?:,? (?:please|thanks|thank you))+$")


def test_polite_endings_come_off_as_before() -> None:
    cases = [
        "", "please", " please", ", please", "a please", "a, please", "a,, please", "a , please",
        "a please,", "a thanks, please thank you", "a thankyou", "a thank  you", "a pleased",
        "aplease", "a please x", "thank you", "a, thanks, thanks, thank you",
    ]
    rng = random.Random(3)
    pieces = [" please", " thanks", " thank you", ",", " ", "please", "thank", " you", "shorter", "s"]
    cases += ["".join(rng.choice(pieces) for _ in range(rng.randrange(10))) for _ in range(20_000)]
    for text in cases:
        assert phrases._without_polite_end(text) == OLD_POLITE_END.sub("", text), repr(text)


POLITE_HOSTILE = {
    "all please": lambda n: "please " * (n // 7),
    "please in the middle": lambda n: "x " + "please " * (n // 7) + "x",
    "thanks in the middle": lambda n: "shorter" + ", thanks" * (n // 8) + " x",
    "a long ending": lambda n: "shorter" + ", thank you" * (n // 11),
    "openings": lambda n: "can you " * (n // 8),
}


@pytest.mark.parametrize("name", list(POLITE_HOSTILE))
def test_polite_messages_are_read_quickly(name: str) -> None:
    make = POLITE_HOSTILE[name]
    assert_linear(phrases.revision_request, lambda n: (make(n),), CAP)
    assert_linear(phrases.print_request, lambda n: (make(n),), CAP)
