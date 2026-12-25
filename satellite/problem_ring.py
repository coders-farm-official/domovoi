"""The red lights the house can't see: a tiny record of them on the card.

Some of the ring's red states are the satellite's own (the room too loud,
no reply in time, no server at the wake word, a start that failed). Each is
kept here as a time, a code from a closed list and a random id, nothing
else, and sent to the next house that lists ``problem_report`` in
``ready.features``. An entry stays until the house says it has it
(``problem_ack``). The house shows them with the rest of the satellite's
history.

At most :data:`KEEP` entries in ``~/.domovoi/problems.json``. Nothing here
raises: a diagnostic must not stop what it describes.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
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
    return [{"id": e["id"], "at": e["at"], "code": e["code"]} for e in entries
            if isinstance(e, dict) and e.get("code") in CODES
            and isinstance(e.get("at"), (int, float))
            and isinstance(e.get("id"), int)][-KEEP:]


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
                entries.append({"id": secrets.randbits(48), "at": at, "code": code})
            _write(path, entries)
    except Exception as e:  # noqa: BLE001
        log.debug("problem not kept: %s", e)


def pending(path: Path) -> list[dict]:
    """Everything kept. It stays until :func:`remove`."""
    with _lock:
        return _read(path)


def remove(path: Path, ids: object) -> None:
    """Forget the entries the house says it has."""
    if not isinstance(ids, list):
        return
    gone = {i for i in ids if isinstance(i, int)}
    try:
        with _lock:
            entries = _read(path)
            left = [e for e in entries if e["id"] not in gone]
            if len(left) != len(entries):
                _write(path, left)
    except Exception as e:  # noqa: BLE001
        log.debug("problems not removed: %s", e)
