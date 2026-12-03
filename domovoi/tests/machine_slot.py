"""One pytest run at a time on this machine, at low priority (dev disk
load, 2026-12-03: design-notes DEV-DISK-LOAD.md items 3 and 4).

Several test runs at once on one disk (parallel sessions, agents, a
second terminal) starved the disk and froze the machine, including a house
running on it. So by default:

* **The slot, opt-in.** With ``DOMOVOI_TEST_SLOT=on`` (for a small
  laptop), every pytest run takes the machine-wide test slot before it
  starts and waits, saying who holds it, while another run has it. The
  slot is an OS file lock on a per-user file, so it goes when its run
  ends, crashed or not: no stale lock to clear. Off by default (owner,
  2026-12-03: the goal is leaving nothing behind, not limiting tests;
  scripts/dev/leftovers.py). CI (``CI=true``) never waits, and a pytest
  that a test starts runs inside its parent's slot.
* **Low priority.** Every pytest process (the run and its ``-n`` workers)
  lowers its own CPU and IO priority, so the machine stays usable while
  it runs. ``DOMOVOI_TEST_FULL_PRIORITY=1`` keeps normal priority. CI
  keeps normal priority.
* **Quiet git.** Tests that make throwaway git repositories run git with
  ``core.fsync=none``, ``gc.auto=0``, ``maintenance.auto=false`` and
  ``core.untrackedCache=false`` (``GIT_CONFIG_*`` variables, so every git
  a test starts gets them; :func:`quiet_git_env`).

This module imports nothing from ``domovoi``; the conftest calls it first.
"""

from __future__ import annotations

import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import IO

SLOT_ENV = "DOMOVOI_TEST_SLOT"
FULL_PRIORITY_ENV = "DOMOVOI_TEST_FULL_PRIORITY"
#: Set by the run holding the slot, so a pytest started inside it (a test
#: that runs pytest) doesn't wait for its own parent.
HELD_ENV = "DOMOVOI_TEST_SLOT_HELD"
WAIT_POLL_SEC = 5.0

_held: IO[str] | None = None


def in_ci() -> bool:
    return os.environ.get("CI", "").strip().lower() in ("1", "true", "yes")


def slot_wanted() -> bool:
    """Only when asked for: ``DOMOVOI_TEST_SLOT=on`` (or 1, yes, true)."""
    if in_ci() or os.environ.get(HELD_ENV):
        return False
    return os.environ.get(SLOT_ENV, "").strip().lower() in ("on", "1", "yes", "true")


def slot_dir() -> Path:
    """Per user, outside every checkout and worktree (so all of them share it)."""
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        base = Path(os.environ.get("XDG_RUNTIME_DIR") or Path.home() / ".cache")
    return base / "domovoi-dev"


def _try_lock(fh: IO[str]) -> bool:
    try:
        if sys.platform == "win32":
            import msvcrt

            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _holder(info: Path) -> str:
    try:
        return info.read_text(encoding="utf-8").strip() or "another pytest run"
    except OSError:
        return "another pytest run"


def take_slot(say=None) -> bool:
    """Take the machine's test slot, waiting while another run holds it.
    ``say(line)`` is told once when it has to wait. Returns whether the
    slot is held now (False when it isn't wanted, or can't be made)."""
    global _held
    if _held is not None:
        return True
    if not slot_wanted():
        return False
    d = slot_dir()
    try:
        d.mkdir(parents=True, exist_ok=True)
        fh = open(d / "test-slot.lock", "a+", encoding="utf-8")  # noqa: SIM115 — held for the run
    except OSError:
        return False
    info = d / "test-slot.info"
    told = False
    while not _try_lock(fh):
        if not told and say is not None:
            say(f"pytest: waiting for this machine's test slot, held by {_holder(info)}. "
                f"{SLOT_ENV}=on asks for one run at a time; unset it to run alongside.")
            told = True
        time.sleep(WAIT_POLL_SEC)
    _held = fh
    os.environ[HELD_ENV] = str(os.getpid())
    try:
        started = datetime.now(timezone.utc).strftime("%H:%M:%SZ")
        args = " ".join(sys.argv[1:])[:200]
        info.write_text(f"pid {os.getpid()} in {os.getcwd()} since {started} (pytest {args})", encoding="utf-8")
    except OSError:
        pass
    return True


def lower_priority() -> bool:
    """Lower this process's CPU and IO priority (unless asked not to, or in
    CI). Children it starts inherit it. Returns whether it did."""
    if in_ci() or os.environ.get(FULL_PRIORITY_ENV, "").strip() == "1":
        return False
    try:
        import psutil

        p = psutil.Process()
        if sys.platform == "win32":
            p.nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
            p.ionice(psutil.IOPRIO_LOW)
        else:
            if p.nice() < 10:
                p.nice(10)
            if hasattr(psutil, "IOPRIO_CLASS_IDLE"):
                p.ionice(psutil.IOPRIO_CLASS_IDLE)
        return True
    except Exception:  # noqa: BLE001 — never a reason to fail a run
        return False


#: Git settings for every git a test runs (throwaway repositories).
QUIET_GIT = {
    "core.fsync": "none",
    "core.fsyncObjectFiles": "false",
    "gc.auto": "0",
    "maintenance.auto": "false",
    "core.untrackedCache": "false",
}


def quiet_git_env(env: dict[str, str] | None = None) -> None:
    """Add :data:`QUIET_GIT` to ``env`` (default os.environ) as
    GIT_CONFIG_COUNT/KEY_n/VALUE_n, after any already there; once."""
    env = os.environ if env is None else env
    try:
        n = int(env.get("GIT_CONFIG_COUNT", "0") or "0")
    except ValueError:
        n = 0
    have = {env.get(f"GIT_CONFIG_KEY_{i}") for i in range(n)}
    for key, value in QUIET_GIT.items():
        if key in have:
            continue
        env[f"GIT_CONFIG_KEY_{n}"] = key
        env[f"GIT_CONFIG_VALUE_{n}"] = value
        n += 1
    env["GIT_CONFIG_COUNT"] = str(n)


def disk_line(workers: int | None) -> str | None:
    """The start banner's disk line for ``-n workers`` (None: nothing to say)."""
    if not workers or workers <= 2:
        return None
    return (f"pytest -n {workers}: on one disk, more than 2 workers can starve the machine (and a "
            f"house running on it). -n 2 is the laptop default; -n 4 is the most for one disk. "
            f"scripts/dev/test-db keeps the test database in RAM.")
