"""Reading a switch from ``domovoi/.env`` so that a failed read never turns
something on.

A switch that protects the household (AI features, the internet answer,
"always allow" lookups) is read live by both processes. When the file can't
be read (no permission, not text, a broken line for that key, emptied or
gone while being rewritten) the last value this process read stands; a
process that never read one is told so, and takes the careful answer. A
file that was never there is not a failure: a new house has none, and takes
the defaults.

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

_last: dict[tuple[str, str], str | None] = {}
_there: set[str] = set()
_failing: dict[tuple[str, str], str] = {}
#: Another reader's last good values, per file (llm_endpoint's server choice).
kept: dict[str, dict[str, str]] = {}

NEVER_LINE = "Domovoi couldn't read its settings, so AI is off until it can."
OTHERS_LINE = "Domovoi couldn't read its settings, so internet access and \"always allow\" stay off until it can."
LAST_LINE = "Domovoi couldn't read its settings, so it is keeping the last ones it read."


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
    return OTHERS_LINE if never else LAST_LINE


def _parse(path: Path, name: str) -> tuple[bool, str | None]:
    """(could be read, the value of ``name`` or None when it has no line)."""
    try:
        content = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        # Never there: nothing set. There before: it is being replaced.
        return str(path) not in _there, None
    except (OSError, ValueError):  # no permission, a folder, not text
        _there.add(str(path))  # it exists: gone or empty next time isn't new
        return False, None
    if not content.strip() and str(path) in _there:
        return False, None  # emptied: caught half-way through a save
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


def value(path: Path, name: str) -> tuple[str, str | None]:
    """``name``'s value in the settings file at ``path``, and how sure:
    (:data:`READ`, value or None), (:data:`LAST`, the value last read) or
    (:data:`NEVER`, None)."""
    key = (str(path), name.upper())
    ok, found = _parse(Path(path), key[1])
    if ok:
        _last[key] = found
        _failing.pop(key, None)
        return READ, found
    state = LAST if key in _last else NEVER
    if _failing.get(key) != state:
        log.warning("couldn't read %s from the settings file: %s", key[1],
                    "keeping the last value" if state == LAST else "taking the careful answer")
    _failing[key] = state
    return state, _last.get(key)


__all__ = ["LAST", "LAST_LINE", "NEVER", "NEVER_LINE", "OTHERS_LINE", "READ", "forget", "kept", "problem",
           "value"]
