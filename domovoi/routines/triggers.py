"""The words that start a routine by voice or typed chat, kept in the core
so the routines handler's fast paths can match them exactly.

For each enabled routine the table holds its name and its phrases, as
keys (``model.phrase_key``). A person starts one by saying:

* the name or a phrase alone ("Goodnight", "bedtime"), or
* "run" / "start" before the name, with or without "the"/"my" before it
  and "routine" after ("run goodnight", "start the goodnight routine").

The handler's fast paths are compiled from this table and are WHOLE-
utterance matches, never a catch-all: nothing else anyone says is taken
(``domovoi/handlers/routines.py``). It sits in the last band, so a command
the house already has always wins over a routine with the same words, and
the Routines page refuses a phrase that is already a command
(:func:`taken_by`) and says when the bare name is (the name still works
after "run").

The table is refreshed after every change through the core's routes and
on each scheduler tick, so a change made by any other way is picked up
within seconds.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from domovoi.routines import model

log = logging.getLogger(__name__)

#: "run X", "start the X routine": X captured.
_RUN_LEAD = r"(?:run|start)\s+(?:the\s+|my\s+|our\s+)?"
_ROUTINE_TAIL = r"(?:\s+routine)?"
#: Never matches anything (an empty table).
NEVER = re.compile(r"(?!)")


@dataclass(frozen=True)
class Entry:
    routine_id: int
    name: str


_by_key: dict[str, Entry] = {}
_name_keys: set[str] = set()


def _words_pattern(key: str) -> str:
    """A key as a pattern that lets the punctuation a transcript keeps
    ("good night, house") stand where the key has a space."""
    return r"[^\w']+".join(re.escape(w) for w in key.split(" "))


def _alternation(keys: list[str]) -> str:
    # Longest first, so "good night house" is tried before "good night".
    return "|".join(_words_pattern(k) for k in sorted(keys, key=lambda k: (-len(k), k)))


def bare_pattern() -> re.Pattern[str]:
    keys = list(_by_key)
    if not keys:
        return NEVER
    return re.compile(rf"^(?P<routine>{_alternation(keys)})$")


def run_pattern() -> re.Pattern[str]:
    keys = list(_name_keys)
    if not keys:
        return NEVER
    return re.compile(rf"^{_RUN_LEAD}(?P<routine>{_alternation(keys)}){_ROUTINE_TAIL}$")


def lookup(said: str) -> Entry | None:
    return _by_key.get(model.phrase_key(said))


def load(rows: list[tuple[int, str, list[str]]]) -> None:
    """Replace the table with ``(id, name, phrases)`` rows and recompile
    the handler's fast paths."""
    by_key: dict[str, Entry] = {}
    names: set[str] = set()
    for rid, name, phrases in rows:
        entry = Entry(int(rid), name)
        nk = model.phrase_key(name)
        if nk:
            by_key.setdefault(nk, entry)
            names.add(nk)
        for p in phrases:
            pk = model.phrase_key(p)
            if pk:
                by_key.setdefault(pk, entry)
    _by_key.clear()
    _by_key.update(by_key)
    _name_keys.clear()
    _name_keys.update(names)
    _recompile()


def clear() -> None:
    load([])


def _recompile() -> None:
    from domovoi.handlers import HANDLER_BY_NAME

    handler = HANDLER_BY_NAME.get("routines")
    rebuild = getattr(handler, "rebuild_fast_paths", None)
    if rebuild is not None:
        rebuild()


async def refresh() -> None:
    """Read the table from the database (enabled routines only)."""
    from domovoi.routines import store

    try:
        rows = await store.triggers()
    except Exception as e:  # noqa: BLE001 — keep the last table
        log.warning("routines: trigger table not refreshed: %s", type(e).__name__)
        return
    load(rows)


def taken_by(words: str) -> str | None:
    """The handler a command the house already has would send ``words``
    to (its label), or None when no fast path but a routine's takes it."""
    from domovoi.router import first_fast_path, normalize_transcript, strip_leading_filler
    from domovoi.handlers import HANDLERS

    said = strip_leading_filler(normalize_transcript(words))
    others = [h for h in HANDLERS if h.name != "routines"]
    hit = first_fast_path(said, others)
    if hit is None:
        return None
    handler = hit[0]
    display = getattr(handler, "display", None)
    return getattr(display, "label", None) or handler.name
