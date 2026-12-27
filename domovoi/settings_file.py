"""Reading a switch from ``domovoi/.env`` so that a failed read never turns
something on.

A switch that protects the household (AI features, the internet answer,
"always allow" lookups) is read live by both processes. When the file can't
be read (no permission, not text, a broken line for that key, emptied or
gone while being rewritten) the last value this process read stands; a
process that never read one takes what the house remembers
(domovoi/remembered_settings.py), and with nothing remembered is told so and
takes the careful answer. A file of zero bytes (what a power cut leaves) is
unreadable. A file that is missing or empty is a failure on a house that had
one or is set up, and not on a new house, which takes the defaults. A line
that is gone while the house remembers a stricter answer keeps that answer,
as for the settings read at start.

Standard library, and ``dotenv``'s parser only when a file is read.
"""

from __future__ import annotations

import io
import logging
from pathlib import Path

log = logging.getLogger(__name__)

#: What :func:`value` says about a read.
READ = "read"
LAST = "last"    # couldn't be read now: the value last read
NEVER = "never"  # couldn't be read, and never was
KEPT = "kept"    # the line is gone: the stricter answer remembered stands

_last: dict[tuple[str, str], str | None] = {}
_there: set[str] = set()
_failing: dict[tuple[str, str], str] = {}
#: Another reader's last good values, per file (llm_endpoint's server choice).
kept: dict[str, dict[str, str]] = {}

NEVER_LINE = "Domovoi couldn't read its settings, so AI is off until it can."
OTHERS_LINE = "Domovoi couldn't read its settings, so internet access and \"always allow\" stay off until it can."
KEPT_LINE = ("A line is gone from domovoi/.env, so Domovoi is keeping your earlier choice for it. "
             "To change it, set it in Settings or write the line.")
LAST_LINE = "Domovoi couldn't read its settings, so it is keeping the last ones it read."


def mark_lost(path: Path) -> None:
    """The house is set up, so a missing or empty file at ``path`` is a lost
    one: what was read from it as a new house's doesn't stand."""
    _there.add(str(path))
    for key in [k for k in _last if k[0] == str(path) and _last[k] is None]:
        del _last[key]


def forget() -> None:
    """Start over (tests)."""
    _last.clear()
    _there.clear()
    _failing.clear()
    kept.clear()


def problem() -> str | None:
    """The plain sentence for a switch that can't be read now, else None."""
    if not _failing:
        return None
    never = {name for (_path, name), state in _failing.items() if state == NEVER}
    if "AI_FEATURES" in never:
        return NEVER_LINE
    if never:
        return OTHERS_LINE
    return KEPT_LINE if all(state == KEPT for state in _failing.values()) else LAST_LINE


def _parse(path: Path, name: str) -> tuple[bool, str | None]:
    """(could be read, the value of ``name`` or None when it has no line)."""
    try:
        content = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        # Never there: nothing set. There before: it is being replaced, or lost.
        return not _was_there(path), None
    except (OSError, ValueError):  # no permission, a folder, not text
        _there.add(str(path))  # it exists: gone or empty next time isn't new
        return False, None
    if "\0" in content:  # what a power cut leaves behind
        _there.add(str(path))
        return False, None
    if not content.strip() and _was_there(path):
        return False, None  # emptied: half-way through a save, or lost
    from dotenv import dotenv_values
    from dotenv.parser import parse_stream

    found = None
    for key, val in dotenv_values(stream=io.StringIO(content)).items():
        if key.upper() == name and val is not None:
            found = val
    # A broken line naming the setting matters only when no good line says it:
    # the writer replaces the good ones and leaves such a line where it is.
    if found is None and any(line.error and name in line.original.string.upper()
                             for line in parse_stream(io.StringIO(content))):
        _there.add(str(path))
        return False, None
    if content.strip():
        _there.add(str(path))
    return True, found


def _was_there(path: Path) -> bool:
    """Whether this house has had the file: this process saw it, or the
    remembered copy says so."""
    from domovoi import remembered_settings

    return str(path) in _there or remembered_settings.had_file(path)


def failing(path: Path, name: str) -> bool:
    """Whether the last read of ``name`` failed, so it is worth trying again."""
    return _failing.get((str(path), name.upper())) in (LAST, NEVER)


def value(path: Path, name: str) -> tuple[str, str | None]:
    """``name``'s value in the settings file at ``path``, and how sure:
    (:data:`READ`, value or None), (:data:`LAST`, the value last read or
    remembered), (:data:`KEPT`, the remembered value) or (:data:`NEVER`,
    None)."""
    from domovoi import remembered_settings

    key = (str(path), name.upper())
    ok, found = _parse(Path(path), key[1])
    known, kept_value = remembered_settings.switch(path, key[1])
    # The line is gone and what it said was the stricter answer.
    gone = ok and found is None and known and remembered_settings.stricter(key[1], kept_value)
    if ok and not gone:
        _last[key] = found
        _failing.pop(key, None)
        remembered_settings.tighten(path, key[1], found)
        return READ, found
    if gone:  # stable until the file or the copy changes: may be cached
        _last[key] = kept_value
        if _failing.get(key) != KEPT:
            log.warning("the settings file has no %s line any more: keeping the remembered answer", key[1])
        _failing[key] = KEPT
        return KEPT, kept_value
    # Of what was read here and what is remembered, the stricter: neither a
    # save by the other process nor one this one hasn't read is undone.
    if known and (key not in _last
                  or remembered_settings.rank(key[1], kept_value) > remembered_settings.rank(key[1], _last[key])):
        _last[key] = kept_value
    state = LAST if key in _last else NEVER
    if _failing.get(key) != state:
        log.warning("couldn't read %s from the settings file: %s", key[1],
                    "keeping the last value" if state == LAST else "taking the careful answer")
    _failing[key] = state
    return state, _last.get(key)


__all__ = ["KEPT", "KEPT_LINE", "LAST", "LAST_LINE", "NEVER", "NEVER_LINE", "OTHERS_LINE", "READ", "failing", "forget",
           "kept", "mark_lost", "problem", "value"]
