"""The AI engine's update on a host side (a Mac install): the request an
admin's press leaves for the Mac's background helper, and what it reports back.
The exchange: docs/LINUX_HOST.md, "The AI engine on a Mac host".

Ollama runs on the Mac, outside this VM, so no unit here can upgrade it.
A Mac side that says it can (``side.json`` ``ai_engine.updates``) polls,
claims and reports over the loopback routes ``/v1/mac/ai-engine``, the way
it does for updates. The request carries no version or address: the Mac
installs what its own package pins.

State files are beside the update's (``windows_side.state_dir``).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import time
from typing import Any

from . import windows_side

_NAME = "ai-engine.json"
#: Nobody picked the request up.
UNCLAIMED_SEC = 600
#: Picked up, then no word.
SILENT_SEC = 1800
PHASES = ("downloading", "unpacking", "waiting", "waiting-update", "switching")
WAITING_HOST = "waiting-host"


def host_engine() -> dict | None:
    """``{"version"}`` when this install's host side says it can update the
    AI engine, else None."""
    side = windows_side.read_host_side()
    return side.get("ai_engine") if side else None


def _read() -> dict | None:
    path = windows_side.state_dir() / _NAME
    try:
        if path.stat().st_size > 4096:
            return None
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    ok = isinstance(doc, dict) and isinstance(doc.get("id"), str) and isinstance(doc.get("updated"), (int, float))
    return doc if ok else None


def _write(doc: dict) -> None:
    folder = windows_side.state_dir()
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / f".{_NAME}.{os.getpid()}.tmp"
    tmp.write_bytes(json.dumps(doc, sort_keys=True).encode("utf-8"))
    os.replace(tmp, folder / _NAME)


def current() -> tuple[str, str | None] | None:
    """``("installing", phase)``, ``("failed", reason)``, or None when there
    is nothing to say (no request, or the last one worked)."""
    doc = _read()
    if doc is None or doc.get("outcome") == "ok":
        return None
    if doc.get("outcome") == "failed":
        return "failed", doc.get("reason")
    quiet = time.time() - doc["updated"]
    if doc.get("claim") is None:
        return ("installing", WAITING_HOST) if quiet < UNCLAIMED_SEC else (
            "failed", "The Mac's background helper did not answer: restart the Mac, or choose Repair in the Domovoi app there, then try again.")
    return ("installing", doc.get("phase") or "downloading") if quiet < SILENT_SEC else (
        "failed", "The Mac stopped answering before it finished.")


def new_request() -> None:
    for old in windows_side.state_dir().glob("ai-engine-claim-*") if windows_side.state_dir().is_dir() else ():
        try:
            old.unlink()
        except OSError:
            pass
    _write({"id": secrets.token_hex(8), "claim": None, "updated": time.time(),
            "at": windows_side._iso(time.time())})


def pending_request() -> dict | None:
    """``{"id", "at"}`` waiting for the host side, or None."""
    doc = _read()
    now = current()
    if doc is None or now is None or now[1] != WAITING_HOST:
        return None
    return {"id": doc["id"], "at": doc.get("at")}


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def claim(request_id: str) -> str | None:
    """A token for the first helper that takes the waiting request, else None."""
    doc = _read()
    pending = pending_request()
    if doc is None or pending is None or request_id != pending["id"]:
        return None
    token = secrets.token_hex(16)
    # One app only, however close two asked (O_EXCL, as the update's claim).
    try:
        os.close(os.open(windows_side.state_dir() / f"ai-engine-claim-{doc['id']}", os.O_CREAT | os.O_EXCL, 0o600))
    except FileExistsError:
        return None
    _write({**doc, "claim": _hash(token), "updated": time.time()})
    return token


def report(request_id: str, token: str, *, phase: str | None = None, outcome: str | None = None,
           reason: str | None = None) -> bool:
    """A step or the result from the helper that claimed it; False when it isn't
    that helper, or the words aren't known ones."""
    doc = _read()
    if (doc is None or doc.get("outcome") or request_id != doc["id"] or not isinstance(doc.get("claim"), str)
            or not hmac.compare_digest(_hash(token), doc["claim"])):
        return False
    if outcome is None and phase not in PHASES:
        return False
    if outcome not in (None, "ok", "failed"):
        return False
    extra: dict[str, Any] = {"phase": phase} if outcome is None else {
        "outcome": outcome, "reason": " ".join((reason or "").split())[:200] or None}
    _write({**doc, **extra, "updated": time.time()})
    return True
