"""Test-side reset of Friend Houses' process-wide state.

Three tests failed on CI on 2026-12-17 because one test left module-level
state that a later test on the same worker read: a goodbyes row, clashing
addresses, then hybrid._HOUSE. conftest's autouse fixture now puts every
module-level container, lock and stateful object of ``domovoi.friend_houses``
back to how it stood when the modules were imported, after every test.

Security's conditions:
1. It stays in the tests. Nothing here is reachable from product code: it is
   plain assignment from the test side, and nothing changes how any state
   starts in a real run.
2. The guard test (test_friend_houses_state_reset.py) fails closed: a
   module-level object it can't classify must be added to
   :data:`STATEFUL_OBJECTS` (reset) or :data:`ALLOWED` (left as is, with the
   reason in a comment).
"""

from __future__ import annotations

import asyncio
import collections
import copy
import enum
import importlib
import logging
import pathlib
import pkgutil
import re
import struct
import types
from typing import Any

PACKAGE = "domovoi.friend_houses"

#: Module-level objects whose state is reset by putting their attributes back.
STATEFUL_OBJECTS = frozenset({
    "direct_service.RATES",   # direct.Rates: offers per friend and live attempts
    "plugin_wire.KNOWN",      # plugin_wire.Known: each friend's protocol and apps as last heard
})

#: Module-level objects left as they are, each with its reason.
ALLOWED = {
    "service._KEEP": "a sentinel object(): it holds no state",
}

_IMMUTABLE = (int, float, str, bytes, bool, type(None), tuple, frozenset, complex, range,
              re.Pattern, logging.Logger, enum.Enum, pathlib.PurePath, struct.Struct)
_CONTAINERS = (dict, list, set, bytearray, collections.deque)


def modules() -> list[types.ModuleType]:
    """Every module of the package (imported here if it wasn't yet)."""
    pkg = importlib.import_module(PACKAGE)
    out = []
    for info in pkgutil.iter_modules(pkg.__path__, PACKAGE + "."):
        try:
            out.append(importlib.import_module(info.name))
        except Exception:  # noqa: BLE001 — a module that can't import here holds no state here
            continue
    return out


def classify(mod: types.ModuleType) -> dict[str, str]:
    """{"module.name": kind} for every module-level object that could hold
    state: "container", "lock", "object" (STATEFUL_OBJECTS), "allowed", or
    "unknown" (the guard test fails on these)."""
    out: dict[str, str] = {}
    short = mod.__name__.rsplit(".", 1)[-1]
    for name, value in vars(mod).items():
        if name.startswith("__") or name == "annotations":
            continue
        if isinstance(value, (types.ModuleType, types.FunctionType, types.BuiltinFunctionType, type)):
            continue
        if isinstance(value, _IMMUTABLE):
            continue
        key = f"{short}.{name}"
        if isinstance(value, _CONTAINERS):
            out[key] = "container"
        elif isinstance(value, asyncio.Lock):
            out[key] = "lock"
        elif key in STATEFUL_OBJECTS:
            out[key] = "object"
        elif key in ALLOWED:
            out[key] = "allowed"
        elif callable(value):
            continue  # a bound method or a partial: no state of its own
        else:
            out[key] = "unknown"
    return out


def _copy(value: Any) -> tuple[Any, bool]:
    try:
        return copy.deepcopy(value), True
    except Exception:  # noqa: BLE001 — tasks, futures: kept shallow
        return copy.copy(value), False


class Baseline:
    """How every module-level object stood at import; put back after a test."""

    def __init__(self) -> None:
        self._items: list[tuple[types.ModuleType, str, str, Any, Any, bool]] = []
        for mod in modules():
            for key, kind in classify(mod).items():
                name = key.split(".", 1)[1]
                value = getattr(mod, name)
                if kind == "container":
                    snap, deep = _copy(value)
                elif kind == "object":
                    snap, deep = _copy(vars(value))
                else:
                    snap, deep = None, True
                self._items.append((mod, name, kind, value, snap, deep))

    def restore(self) -> None:
        for i, (mod, name, kind, orig, snap, deep) in enumerate(self._items):
            if getattr(mod, name, None) is not orig:
                setattr(mod, name, orig)   # rebound by a test (not through monkeypatch)
            if kind == "lock":
                if orig.locked():          # left held: a new one, so the next test isn't stuck
                    fresh = asyncio.Lock()
                    setattr(mod, name, fresh)
                    self._items[i] = (mod, name, kind, fresh, snap, deep)
                continue
            if kind == "allowed":
                continue
            current = orig if kind == "container" else vars(orig)
            try:
                same = current == snap
            except Exception:  # noqa: BLE001
                same = False
            if same:
                continue
            fresh = copy.deepcopy(snap) if deep else copy.copy(snap)
            if isinstance(current, (list, bytearray)):
                current[:] = fresh
            elif isinstance(current, collections.deque):
                current.clear()
                current.extend(fresh)
            else:
                current.clear()
                current.update(fresh)
