"""The Apple apps' plain constants, read from their Swift source.

For the checks that only compare text across files (the iPhone's words
against the Android app's Kotlin, the Mac server's names against the
server's), so they run on Ubuntu in the ordinary test job and not only on a
macOS runner.

Only what needs no Swift to know: a ``let`` whose value is written out —
string literals (with ``+`` and interpolations of other such constants),
numbers, and arrays, dictionaries and tuples of those. Anything computed
raises :class:`NotAConstant`, never a guess: a check that needs a value the
code works out belongs in the Swift tests.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

IOS_KIT = "ios/Packages/DomovoiKit/Sources"
MAC_SOURCES = "mac/Sources"


class NotAConstant(LookupError):
    pass


_PUNCT = re.compile(r"->|\?\?|==|!=|<=|>=|&&|\|\||[^\s\w\"]")
_WORD = re.compile(r"\w+")
_NUMBER = re.compile(r"\d[\d_]*(?:\.\d+)?|0x[0-9a-fA-F]+")
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "0": "\0", '"': '"', "'": "'", "\\": "\\"}


def _string(src: str, i: int) -> tuple[list, int]:
    """The literal opening at ``i``: its parts (text, or an interpolation's
    source) and where it ends."""
    hashes = len(re.compile(r"#*").match(src, i).group())
    i += hashes
    triple = src.startswith('"""', i)
    quote = '"""' if triple else '"'
    closing = quote + "#" * hashes
    escape = "\\" + "#" * hashes
    i += len(quote)
    parts: list = []
    text: list[str] = []
    while not src.startswith(closing, i):
        if src.startswith(escape, i):
            i += len(escape)
            char = src[i]
            if char == "(":
                depth, j = 1, i + 1
                while depth:
                    if re.compile(r'#*"').match(src, j):
                        j = _string(src, j)[1]
                        continue
                    depth += {"(": 1, ")": -1}.get(src[j], 0)
                    j += 1
                parts += ["".join(text), ("interpolation", src[i + 1 : j - 1])]
                text, i = [], j
            elif char == "u":
                end = src.index("}", i)
                text.append(chr(int(src[i + 2 : end], 16)))
                i = end + 1
            elif char == "\n" or (char in " \t" and src[i : src.index("\n", i)].strip() == ""):
                i = src.index("\n", i) + 1  # a continued line of a """ literal
                text.append("\x00")
            else:
                text.append(_ESCAPES[char])
                i += 1
        else:
            if not triple and src[i] == "\n":
                raise NotAConstant("an unterminated string")
            text.append(src[i])
            i += 1
    parts.append("".join(text))
    if triple:
        parts = _dedent(parts)
    return parts, i + len(closing)


def _dedent(parts: list) -> list:
    """A ``\"\"\"`` literal: the first and last newlines go, and the closing
    quotes' indentation from every line."""
    marker = "\x01"
    joined = "".join(p if isinstance(p, str) else marker for p in parts)
    lines = joined.split("\n")
    indent = len(lines[-1])
    body = "\n".join(line[indent:] for line in lines[1:-1])
    body = re.sub("\x00", "", re.sub("\x00\n?", "\x00", body))
    held = iter(p for p in parts if not isinstance(p, str))
    out: list = []
    for n, chunk in enumerate(body.split(marker)):
        if n:
            out.append(next(held))
        out.append(chunk)
    return out


def tokens(src: str) -> list[tuple[str, object, int]]:
    """``(kind, value, start)``: ``str``, ``word``, ``num`` or ``punct``;
    comments dropped."""
    out: list[tuple[str, object, int]] = []
    i, n = 0, len(src)
    while i < n:
        char = src[i]
        if char.isspace():
            i += 1
        elif src.startswith("//", i):
            end = src.find("\n", i)
            i = n if end < 0 else end
        elif src.startswith("/*", i):
            depth, i = 1, i + 2
            while depth and i < n:
                if src.startswith("/*", i):
                    depth, i = depth + 1, i + 2
                elif src.startswith("*/", i):
                    depth, i = depth - 1, i + 2
                else:
                    i += 1
        elif char == '"' or re.compile(r'#+"').match(src, i):
            start = i
            parts, i = _string(src, i)
            out.append(("str", tuple(parts), start))
        elif char.isdigit():
            m = _NUMBER.match(src, i)
            out.append(("num", m.group(), i))
            i = m.end()
        elif m := _WORD.match(src, i):
            out.append(("word", m.group(), i))
            i = m.end()
        else:
            m = _PUNCT.match(src, i)
            out.append(("punct", m.group(), i))
            i = m.end()
    return out


_TYPES = {"enum", "struct", "class", "actor", "extension", "protocol"}
# What may follow a finished value: the next member, or the end of the type.
_AFTER = {
    "public", "private", "internal", "fileprivate", "open", "package", "static", "final", "let", "var",
    "func", "case", "init", "enum", "struct", "class", "actor", "extension", "typealias", "nonisolated",
    "indirect", "override", "lazy", "deinit", "subscript",
}


class Sources:
    """Every ``let`` in one source folder, by ``Type.name`` (a top-level one
    by its bare name)."""

    def __init__(self, folder: Path) -> None:
        self.declared: dict[str, list[tuple[list, int]]] = {}
        for path in sorted(folder.rglob("*.swift")):
            self._read(tokens(path.read_text(encoding="utf-8")))

    def _read(self, toks: list) -> None:
        stack: list[str | None] = []  # per open brace: the type it opens, if one
        pending: str | None = None
        for i, (kind, value, _) in enumerate(toks):
            if kind == "word" and value in _TYPES and i + 1 < len(toks) and toks[i + 1][0] == "word":
                name = toks[i + 1][1]
                if name not in ("func", "var", "let"):
                    pending = name
            elif value == "{" and kind == "punct":
                stack.append(pending)
                pending = None
            elif value == "}" and kind == "punct":
                if stack:
                    stack.pop()
            elif kind == "word" and value == "let" and all(stack) and i + 2 < len(toks) and toks[i + 1][0] == "word":
                name, j = toks[i + 1][1], i + 2
                depth = 0
                while j < len(toks) and not (depth == 0 and toks[j][1] in ("=", "{", "}")):
                    depth += {"[": 1, "(": 1, "<": 1, "]": -1, ")": -1, ">": -1}.get(toks[j][1], 0)
                    j += 1
                if j < len(toks) and toks[j][1] == "=":
                    key = f"{stack[-1]}.{name}" if stack else name
                    self.declared.setdefault(key, []).append((toks, j + 1))

    def get(self, ref: str):
        found = self.declared.get(ref)
        if not found:
            raise NotAConstant(f"{ref}: no written-out `let` of that name")
        if len(found) > 1:
            raise NotAConstant(f"{ref}: declared {len(found)} times")
        toks, start = found[0]
        value, end = self._expression(toks, start, ref)
        after = toks[end] if end < len(toks) else ("punct", "}", 0)
        if not (after[1] in _AFTER or after[1] in ("}", "@", "#", ";")):
            raise NotAConstant(f"{ref}: its value goes on ({after[1]!r}), so it is worked out")
        return value

    def _expression(self, toks: list, i: int, ref: str):
        value, i = self._term(toks, i, ref)
        while i < len(toks) and toks[i][1] == "+" and toks[i][0] == "punct":
            more, i = self._term(toks, i + 1, ref)
            value = value + more
        return value, i

    def _term(self, toks: list, i: int, ref: str):
        kind, value, _ = toks[i]
        if kind == "str":
            text = []
            for part in value:
                if isinstance(part, str):
                    text.append(part)
                else:
                    text.append(str(self._lookup(part[1].strip(), ref)))
            return "".join(text), i + 1
        if kind == "num":
            digits = value.replace("_", "")
            return (float(digits) if "." in digits else int(digits, 0)), i + 1
        if value == "-" and toks[i + 1][0] == "num":
            number, end = self._term(toks, i + 1, ref)
            return -number, end
        if value in ("[", "("):
            close = "]" if value == "[" else ")"
            items: list = []
            pairs: dict = {}
            i += 1
            while toks[i][1] != close or toks[i][0] != "punct":
                if toks[i][0] == "word" and toks[i + 1][1] == ":":
                    i += 2  # a tuple's label
                item, i = self._expression(toks, i, ref)
                if toks[i][1] == ":":
                    pairs[item], i = self._expression(toks, i + 1, ref)
                else:
                    items.append(item)
                if toks[i][1] == ",":
                    i += 1
                elif toks[i][1] != close:
                    raise NotAConstant(f"{ref}: not a written-out list ({toks[i][1]!r})")
            if pairs:
                return pairs, i + 1
            return (items if close == "]" else tuple(items)), i + 1
        if kind == "word":
            name = value
            i += 1
            while i + 1 < len(toks) and toks[i][1] == "." and toks[i + 1][0] == "word":
                name += "." + toks[i + 1][1]
                i += 2
            if i < len(toks) and toks[i][1] == "(" and "." not in name:
                raise NotAConstant(f"{ref}: calls {name}")
            return self._lookup(name, ref), i
        raise NotAConstant(f"{ref}: not a written-out value ({value!r})")

    def _lookup(self, name: str, ref: str):
        if not re.fullmatch(r"[\w.]+", name):
            raise NotAConstant(f"{ref}: interpolates {name!r}")
        owner = ref.rsplit(".", 1)[0] if "." in ref else ""
        # A bare name is a sibling in the same type first, as Swift reads it.
        name = name.removeprefix("Self.")
        for key in (f"{owner}.{name}", name):
            if key in self.declared and key != ref:
                return self.get(key)
        raise NotAConstant(f"{ref}: {name} is not a written-out `let`")


@lru_cache(maxsize=None)
def sources(folder: str) -> Sources:
    return Sources(REPO / folder)


def ios(ref: str):
    """A DomovoiKit constant: ``ios("ShellStrings.awayTitle")``."""
    return sources(IOS_KIT).get(ref)


def mac(ref: str):
    """A Mac server constant: ``mac("HostFiles.lanFile")``."""
    return sources(MAC_SOURCES).get(ref)
