"""Did the house run out of memory, and is its memory limited?

The installer and the update unit put the house's services into
``domovoi.slice`` with a memory limit sized from the computer
(scripts/linux/memory-limits.sh; docs/LINUX_HOST.md, "Memory limits"), so
running out of memory ends part of Domovoi (Ollama first) instead of
taking the computer down. This module reads what the kernel counted, for
the house check, so an admin is told why something stopped.

Two counters, both world-readable:

* Ollama's ``memory.events`` ``oom_kill``: the AI was ended, whether the
  house hit its own limit or the whole computer ran out;
* the slice's ``memory.events.local`` ``oom``: the house hit its limit
  (a document worker's own limit doesn't count here).

The kernel's counters start again at every boot and whenever a unit is made
again, so what was seen is kept in ``~/.domovoi/run/memory-limit.json``.
A computer that lost power or reset leaves nothing to read.

Sync and small (a few files under /sys and /proc): call it in a worker
thread. Never raises. Elsewhere than Linux there is nothing to read.
"""

from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

#: How long the house check says that something was stopped.
SHOW_FOR_SEC = 7 * 24 * 3600

CGROUP_ROOT = Path("/sys/fs/cgroup")
PROC = Path("/proc")
UNIT_DIR = Path("/etc/systemd/system")
SLICE = "domovoi.slice"

AI_STOPPED = "AI was stopped because this computer ran out of memory"
PART_STOPPED = "Part of Domovoi was stopped because this computer ran out of memory"
WHAT_TO_DO = "Turn AI off in Settings → Chat & AI → Models, or use a computer with more memory."

_lock = threading.Lock()


def state_path() -> Path:
    return Path.home() / ".domovoi" / "run" / "memory-limit.json"


def _read(path: Path) -> str | None:
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            return f.read(65536)
    except OSError:
        return None


def _counter(path: Path, key: str) -> int | None:
    for line in (_read(path) or "").splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0] == key and parts[1].isdigit():
            return int(parts[1])
    return None


def _ollama_is_here() -> bool:
    """Is the core's ``OLLAMA_URL`` this computer? As memory-limits.sh
    decides it: a loopback, or a name or address that is one of its own (only
    those can be bound to). Never raises."""
    from domovoi.config import settings

    url = str(settings.ollama_url or "")
    try:
        host = (urlsplit(url if "://" in url else f"//{url}").hostname or "").lower()
        if not host or host == "localhost" or host.endswith(".localhost"):
            return True
        for family, _, _, _, address in socket.getaddrinfo(host, 0, type=socket.SOCK_DGRAM):
            try:
                with socket.socket(family, socket.SOCK_DGRAM) as s:
                    s.bind((address[0], 0))
                return True
            except OSError:
                continue
    except (OSError, ValueError):
        pass
    return False


def _ollama_events() -> Path:
    inside = CGROUP_ROOT / SLICE / "ollama.service" / "memory.events"
    # An Ollama on another computer: a local one is somebody else's.
    if inside.is_file() or not _ollama_is_here():
        return inside
    return CGROUP_ROOT / "system.slice" / "ollama.service" / "memory.events"


def _load() -> dict[str, Any]:
    try:
        data = json.loads(_read(state_path()) or "")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _save(data: dict[str, Any]) -> None:
    path = state_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".new")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def _count(value: Any) -> int:
    return value if isinstance(value, int) and value >= 0 else 0


def observe(*, now: float | None = None) -> dict[str, Any] | None:
    """Read the counters, remember a new stop, and return the latest one
    known: ``{"at": epoch seconds, "ai": bool}``, or None."""
    with _lock:
        data = _load()
        event = data.get("event") if isinstance(data.get("event"), dict) else None
        ai = _counter(_ollama_events(), "oom_kill")
        house = _counter(CGROUP_ROOT / SLICE / "memory.events.local", "oom")
        if ai is None and house is None:
            return event
        boot = (_read(PROC / "sys" / "kernel" / "random" / "boot_id") or "").strip()
        same_boot = data.get("boot") == boot
        seen = {"boot": boot}
        fresh: dict[str, bool] = {}
        for key, value in (("ai", ai), ("house", house)):
            before = _count(data.get(key)) if same_boot else 0
            if value is None:
                # Its unit isn't there right now: keep what was seen.
                seen[key] = before
                continue
            # Lower than before: the unit was made again, count from zero.
            fresh[key] = value > (before if value >= before else 0)
            seen[key] = value
        if fresh.get("ai") or fresh.get("house"):
            event = {"at": time.time() if now is None else now, "ai": bool(fresh.get("ai"))}
        new = {**seen, **({"event": event} if event else {})}
        if new != data:
            _save(new)
        return event


def recent(*, within: float = SHOW_FOR_SEC, now: float | None = None) -> dict[str, Any] | None:
    """:func:`observe`'s event when it is at most ``within`` seconds old."""
    event = observe(now=now)
    at = event.get("at") if event else None
    if not isinstance(at, (int, float)):
        return None
    t = time.time() if now is None else now
    return event if t - at <= within else None


def _vm_capped_by_its_host() -> bool:
    """WSL or the Mac's VM: the host caps it, so the slice has no limit of
    its own (memory-limits.sh, capped_vm)."""
    release = (_read(PROC / "sys" / "kernel" / "osrelease") or "").lower()
    return "microsoft" in release or (UNIT_DIR / "domovoi-vm-guard.service").is_file()


def not_limited_reason() -> str | None:
    """Why this house's memory use isn't limited, in one plain sentence, or
    None when it is, needn't be, or this isn't the installed core's own unit
    on Linux (a development run)."""
    if not sys.platform.startswith("linux"):
        return None
    mine = _read(PROC / "self" / "cgroup") or ""
    if "/domovoi-core.service" not in mine:
        return None
    if _vm_capped_by_its_host():
        return None
    if f"/{SLICE}/" not in mine:
        return "Domovoi's memory use isn't limited on this computer"
    if "\nMemoryMax=" not in (_read(UNIT_DIR / SLICE) or ""):
        return None
    # systemd applies MemoryMax= on the old cgroup layout (v1) too.
    if (CGROUP_ROOT / "cgroup.controllers").is_file():
        limit = (_read(CGROUP_ROOT / SLICE / "memory.max") or "max").strip()
        limited = limit != "max"
    else:
        old = (_read(CGROUP_ROOT / "memory" / SLICE / "memory.limit_in_bytes") or "").strip()
        limited = old.isdigit() and int(old) < 2**60
    return None if limited else "This computer can't limit Domovoi's memory use; Domovoi works as before"
