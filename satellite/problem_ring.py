"""The red lights the house can't see: a tiny record of them on the card.

Some of the ring's red states are the satellite's own (the room too loud,
no reply in time, no server at the wake word, a start that failed). Each is
kept here as a time and a code from a closed list, nothing else, and sent to
the next house that lists ``problem_report`` in ``ready.features``. The
house shows them with the rest of the satellite's history.

At most :data:`KEEP` entries in ``~/.domovoi/problems.json``. Nothing here
raises: a diagnostic must not stop what it describes.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path

log = logging.getLogger("satellite.problem_ring")

#: The closed list (the house's words for each: domovoi/link_history.py).
CODES = (
    "too_loud",
    "no_reply",
    "reply_stalled",
    "unreachable_at_wake",
    "no_microphone",
    "startup_failed",
    "wifi_join_failed",
)
KEEP = 20
#: The same code again within this long is one entry, at the newer time: a
#: unit that restarts in a loop must not push everything else out.
SAME_AGAIN_SEC = 60.0

_lock = threading.Lock()


def _read(path: Path) -> list[dict]:
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(entries, list):
        return []
    return [{"at": e["at"], "code": e["code"]} for e in entries
            if isinstance(e, dict) and e.get("code") in CODES
            and isinstance(e.get("at"), (int, float))][-KEEP:]


def _write(path: Path, entries: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(entries[-KEEP:]), encoding="utf-8")
    os.replace(tmp, path)


def add(path: Path, code: str, *, now: float | None = None) -> None:
    if code not in CODES:
        return
    at = int(time.time() if now is None else now)
    try:
        with _lock:
            entries = _read(path)
            if entries and entries[-1]["code"] == code and at - entries[-1]["at"] < SAME_AGAIN_SEC:
                entries[-1]["at"] = at
            else:
                entries.append({"at": at, "code": code})
            _write(path, entries)
    except Exception as e:  # noqa: BLE001
        log.debug("problem not kept: %s", e)


def take(path: Path) -> list[dict]:
    """Everything kept, removed from the card."""
    try:
        with _lock:
            entries = _read(path)
            if entries:
                path.unlink()
            return entries
    except Exception as e:  # noqa: BLE001
        log.debug("problems not read: %s", e)
        return []


def put_back(path: Path, entries: list[dict]) -> None:
    """What could not be sent, ahead of anything recorded meanwhile."""
    try:
        with _lock:
            _write(path, entries + _read(path))
    except Exception as e:  # noqa: BLE001
        log.debug("problems not put back: %s", e)
