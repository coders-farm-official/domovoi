"""A draft's markdown as the blocks a template draws.

Only what the skeletons use: ``# Name`` is the title (the resume's name,
in the body, never a page header), ``## Section`` a heading, ``- item`` a
bullet, a line that is bold as a whole (``**Re: rent for May**``) a bold
line, anything else a body line. Lines next to each other stay separate
lines (a letter's address block); a blank line ends a paragraph. Inline
marks (bold, italic, code, links) are dropped: the template decides how
text looks, never the model. The Kotlin twin is ``DraftBlocks.kt``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_BULLET = re.compile(r"^\s*(?:[-*+]|\u2022)\s+(.*)$")
_WHOLE_BOLD = re.compile(r"^(?:\*\*|__)(.+?)(?:\*\*|__)$")
_RULE = re.compile(r"^\s*(?:-{3,}|\*{3,}|_{3,})\s*$")
_FENCE = re.compile(r"^\s*```")
_BOLD = re.compile(r"(\*\*|__)(.+?)\1")
_CODE = re.compile(r"`([^`]*)`")
_ESCAPE = re.compile(r"\\([\\`*_{}\[\]()#+\-.!])")
_SPACES = re.compile(r"[ \t\u00a0]+")
#: What can't touch the outside of an italic mark ("a_b" and "2*3" aren't italic).
_WORDISH = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_*")


@dataclass
class Block:
    style: str                       # title | heading | strong | body | bullet
    lines: list[str] = field(default_factory=list)


def xml_safe(text: str) -> str:
    """``text`` without the characters XML 1.0 can't hold (controls other
    than tab, line feed and carriage return; lone surrogates; U+FFFE and
    U+FFFF), which a .docx can't carry: taken out of a hand edit, a model's
    reply and every render alike. The phone's ``DraftBlocks.xmlSafe`` is the
    same rule (shared_cases.json)."""
    return "".join(ch for ch in (text or "") if _xml_ok(ord(ch)))


def _xml_ok(c: int) -> bool:
    return (c in (0x9, 0xA, 0xD) or 0x20 <= c <= 0xD7FF or 0xE000 <= c <= 0xFFFD or 0x10000 <= c <= 0x10FFFF)


def strip_links(text: str, *, need_label: bool = False, need_target: bool = False) -> str:
    """``text`` with each ``[label](target)`` replaced by its label: exactly
    ``re.sub(r"\\[([^\\]]*)\\]\\([^)]*\\)", r"\\1", text)``, in one pass.

    The pattern itself is quadratic: from every "[" it reads on to the next
    "]" (and that "]"'s "(" to the next ")"), so a line of "[" with no "]"
    is read once per "[" — a 200,000-character draft took half a minute
    (CodeQL py/polynomial-redos, 2026-11). Every "[" before the same "]"
    shares that "]", so it is looked up once.

    ``need_label`` / ``need_target``: an empty label / target is no link
    (``[^\\]]+`` / ``[^)]+`` in place of ``*``), as read-aloud and printing
    have it."""
    out: list[str] = []
    done = pos = 0  # copied up to ``done``; next "[" searched from ``pos``
    close = paren = -1  # the "]" / ")" last found (each the first after where it was looked for)
    while (start := text.find("[", pos)) >= 0:
        if close < start:
            close = text.find("]", start + 1)
            if close < 0:
                break  # no "]" after this "[", so none after any later one
        if text.startswith("(", close + 1) and not (need_label and close == start + 1):
            if paren < close + 2:
                paren = text.find(")", close + 2)
                if paren < 0:
                    break  # no ")" after this "](", so none after any later one
            if need_target and paren == close + 2:
                pos = close + 1
                continue
            out.append(text[done:start])
            out.append(text[start + 1:close])
            done = pos = paren + 1
        else:
            pos = close + 1  # every later "[" before this "]" fails on it too
    out.append(text[done:])
    return "".join(out)


def split_heading(line: str, *, allow_empty: bool = True) -> tuple[int, str] | None:
    """``line`` as a markdown heading, ``(level, text)``, or None: exactly
    ``^(#{1,6})\\s+(.*?)\\s*#*\\s*$`` (``allow_empty=False``: ``(.+?)``), in
    one pass. The pattern's three "any number of spaces" parts made it
    cubic on a long run of spaces: 5,000 of them took 98 seconds."""
    level = 0
    while level < 7 and line.startswith("#", level):
        level += 1
    if not 1 <= level <= 6 or level >= len(line) or not line[level].isspace():
        return None
    rest = line[level:].lstrip()
    if not rest:
        # Spaces only after the hashes: ".+?" takes the last of them.
        if allow_empty:
            return level, ""
        return (level, line[-1]) if len(line) - level >= 2 else None
    text = rest.rstrip().rstrip("#").rstrip()  # the closing "##" goes
    return level, text if text or allow_empty else rest[0]


def strip_italics(text: str) -> str:
    """``text`` with each ``*word*`` or ``_word_`` replaced by what is inside:
    exactly ``re.sub`` of
    ``(?<![A-Za-z0-9_*])([*_])(?![ \\t])(.+?)(?<![ \\t])\\1(?![A-Za-z0-9_*])``
    with ``\\2``, in one pass.

    The pattern read on to the end of the line from every opening mark with no
    closing one: a 40,000-character line took 3.6 seconds, and the 200,000
    cap about 90. Here the places a mark can close are listed once, and each
    opening mark takes the next one."""
    n = len(text)
    closers: dict[str, list[int]] = {"*": [], "_": []}
    for mark, found in closers.items():
        j = text.find(mark, 1)
        while j >= 0:
            if text[j - 1] not in " \t" and (j + 1 == n or text[j + 1] not in _WORDISH):
                found.append(j)
            j = text.find(mark, j + 1)
    if not closers["*"] and not closers["_"]:
        return text
    at = {"*": 0, "_": 0}
    out: list[str] = []
    done = i = 0  # copied up to ``done``; next opening mark looked for from ``i``
    newline = -1  # the first line break at or after the opening mark
    while i < n - 2:
        mark = text[i]
        if (mark != "*" and mark != "_") or (i and text[i - 1] in _WORDISH) or text[i + 1] in " \t":
            i += 1
            continue
        found, k = closers[mark], at[mark]
        while k < len(found) and found[k] < i + 2:  # something must be inside
            k += 1
        at[mark] = k
        if newline <= i:
            newline = text.find("\n", i + 1)
            if newline < 0:
                newline = n
        if k == len(found) or found[k] > newline:
            i += 1
            continue
        out.append(text[done:i])
        out.append(text[i + 1:found[k]])
        done = i = found[k] + 1
    out.append(text[done:])
    return "".join(out)


def inline(text: str) -> str:
    """``text`` without markdown's inline marks, its spaces collapsed."""
    s = strip_links(text)
    s = _CODE.sub(r"\1", s)
    for _ in range(2):
        s = _BOLD.sub(r"\2", s)
    s = strip_italics(s)
    s = _ESCAPE.sub(r"\1", s)
    return _SPACES.sub(" ", s).strip()


def parse(markdown: str) -> list[Block]:
    out: list[Block] = []
    para: Block | None = None
    for raw in xml_safe(markdown).replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw.rstrip()
        if _FENCE.match(line) or _RULE.match(line):
            para = None
            continue
        if not line.strip():
            para = None
            continue
        h = split_heading(line.strip())
        if h:
            text = inline(h[1])
            if text:
                out.append(Block("title" if h[0] == 1 else "heading", [text]))
            para = None
            continue
        m = _BULLET.match(line)
        if m:
            text = inline(m.group(1))
            if text:
                out.append(Block("bullet", [text]))
            para = None
            continue
        m = _WHOLE_BOLD.match(line.strip())
        if m and "**" not in m.group(1) and "__" not in m.group(1):
            text = inline(m.group(1))
            if text:
                out.append(Block("strong", [text]))
            para = None
            continue
        text = inline(line)
        if not text:
            continue
        if para is None:
            para = Block("body", [])
            out.append(para)
        para.lines.append(text)
    return out


def plain_text(blocks: list[Block]) -> str:
    """The words a reader of the file sees, a line per line (no bullets)."""
    return "\n".join(line for b in blocks for line in b.lines)


def word_count(markdown: str) -> int:
    return sum(len(line.split()) for b in parse(markdown) for line in b.lines)
