"""The iPhone app must pass a real store wherever ``AppContainer`` defaults to a stand-in.

``AppContainer.init`` gives most of its stores a default that is in memory or
inert (``AwayChatCopy.inMemory()``, ``AwayKeyStore()``, ``nil`` grants, ...),
so tests can build one without a Keychain. The app target is compiled by
nothing in the package, so an app call site that leaves one out compiles and
runs, and the data is gone when the app is killed. This reads the init, takes
every parameter with a default except the plain settings below, and requires
each at every ``AppContainer(`` call in the app target.

DB-free.
"""

from __future__ import annotations

import re

from domovoi.tests.apple_source import arguments, code, read, swift_files

CONTAINER = "ios/Packages/DomovoiKit/Sources/DomovoiKit/AppContainer.swift"
APP = "ios/Domovoi"

# Defaults that are the real thing or a plain setting, not a stand-in.
NOT_STORES = {"lock", "clock", "configuration", "log"}


def _split_top(text: str) -> list[str]:
    parts, depth, cur = [], 0, []
    for ch in text:
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    parts.append("".join(cur))
    return [p.strip() for p in parts if p.strip()]


def _init_defaults() -> dict[str, str]:
    src = code(read(CONTAINER))
    start = re.search(r"public init\(\s*store:", src)
    assert start, "AppContainer's main init (store: first) not found"
    i, depth = start.end(), 1
    while depth:
        depth += {"(": 1, ")": -1}.get(src[i], 0)
        i += 1
    body = src[start.start() + len("public init(") : i - 1]
    out: dict[str, str] = {}
    for param in _split_top(body):
        head, eq, default = param.partition("=")
        if eq:
            out[head.split(":")[0].strip()] = " ".join(default.split())
    return out


def _stand_ins() -> list[str]:
    return [n for n in _init_defaults() if n not in NOT_STORES]


def test_the_init_still_has_the_stores_this_check_knows() -> None:
    names = _stand_ins()
    for known in ("awayKept", "awayCopy", "awayKeys", "deviceKeys", "adminGrants", "adminLocker"):
        assert known in names, f"{known} no longer has a default; update this check"


def test_the_app_passes_every_store_that_has_a_stand_in_default() -> None:
    names = _stand_ins()
    calls = 0
    for rel in swift_files(APP):
        src = code(read(rel))
        for call in arguments("AppContainer(", src):
            calls += 1
            given = set(re.findall(r"(?:^|,)\s*(\w+):", _top_labels(call)))
            missing = [n for n in names if n not in given]
            assert not missing, f"{rel}: AppContainer( leaves out {missing}, so the app would run on its in-memory default"
    assert calls >= 1, "no AppContainer( call found in the app target"


def _top_labels(call: str) -> str:
    """The call's arguments with nested brackets blanked, so only its own labels remain."""
    out, depth = [], 0
    for ch in call:
        if ch in "([{":
            depth += 1
            out.append(" ")
        elif ch in ")]}":
            depth -= 1
            out.append(" ")
        else:
            out.append(ch if depth == 0 else " ")
    return "".join(out)
