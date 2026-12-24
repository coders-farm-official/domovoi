"""Reading Swift source for the checks in ``test_ios_source_rules.py``."""

from __future__ import annotations

from domovoi.tests.swift_constants import REPO


def read(rel: str) -> str:
    return (REPO / rel).read_text(encoding="utf-8")


def swift_files(rel: str) -> list[str]:
    """The ``.swift`` files under a folder, as paths from the repository root."""
    return sorted(p.relative_to(REPO).as_posix() for p in (REPO / rel).rglob("*.swift"))


def code(source: str) -> str:
    """``source`` without comments or string literals, newlines kept, so that
    prose quoting a rule cannot satisfy a reading of it."""
    out: list[str] = []
    i, n, state = 0, len(source), "plain"
    while i < n:
        char, pair = source[i], source[i : i + 2]
        if state == "plain":
            if pair == "//":
                state = "line"
            elif pair == "/*":
                state = "block"
                i += 2
                continue
            elif char == '"':
                state = "string"
            else:
                out.append(char)
        elif state == "line":
            if char == "\n":
                state = "plain"
                out.append(char)
        elif state == "block":
            if pair == "*/":
                state = "plain"
                i += 2
                continue
            if char == "\n":
                out.append(char)
        else:
            if char == "\\":
                i += 2
                continue
            if char == '"':
                state = "plain"
        i += 1
    return "".join(out)


def without_comment_lines(source: str) -> str:
    """Comment lines dropped, string literals kept."""
    return "\n".join(line for line in source.split("\n") if not line.strip().startswith(("//", "*", "/*")))


def before_comment(line: str) -> str:
    """A line without its comment: nothing for a comment line, the code before
    ``//`` otherwise."""
    return "" if line.strip().startswith("//") else line.split("//", 1)[0]


def between(source: str, start: str, end: str) -> str:
    """What follows the first ``start``, up to the next ``end``."""
    assert start in source, f"no {start!r}"
    return source.split(start)[1].split(end, 1)[0]


def innermost_gate(needle: str, source: str) -> str | None:
    """The last ``if`` condition above the first ``needle``."""
    site = source.find(needle)
    if site < 0:
        return None
    gate = source.rfind("if ", 0, site)
    return None if gate < 0 else source[gate:site].strip(" \t\n{")


def occurrences(symbol: str, source: str) -> list[str]:
    """Each use of ``symbol``, with the name and ``(`` that follow it."""
    found, start = [], source.find(symbol)
    while start >= 0:
        end = start + len(symbol)
        while end < len(source) and source[end].isalnum():
            end += 1
        if end < len(source) and source[end] == "(":
            end += 1
        found.append(source[start:end])
        start = source.find(symbol, start + len(symbol))
    return found


def arguments(call: str, source: str) -> list[str]:
    """The argument list of every call to ``call``, whitespace collapsed."""
    found, start = [], source.find(call)
    while start >= 0:
        depth, i, inner = 1, start + len(call), []
        while i < len(source) and depth:
            depth += {"(": 1, ")": -1}.get(source[i], 0)
            if depth:
                inner.append(source[i])
            i += 1
        found.append(" ".join("".join(inner).split()))
        start = source.find(call, start + len(call))
    return found


def squeezed(text: str) -> str:
    """No whitespace: a reformat passes, a change of any token does not."""
    return "".join(text.split())
