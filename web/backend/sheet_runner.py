"""Run the sheet editor's openpyxl work in its own short-lived process
(:mod:`.sheet_worker`), with a memory cap and a time limit.

A workbook is somebody else's file, and openpyxl builds objects far larger
than its XML: 4 MB of empty style records, 10 KB on disk, took 1.8 GB. The
zip checks (``safe.check_for_library``) bound the bytes, not that, so the
editor never opens or saves one inside the web process.

Called from the one-thread "sheets" pool, so one workbook at a time, and it
blocks that thread until the worker is done (:mod:`.sheet_queue` shares the
turns out).

A save is done exactly when the worker's finished file took the target's
name. Before that swap the worker records the file it is about to swap in,
so a worker stopped afterwards is not reported as a failed save.

The worker is capped in memory and time. It is NOT the document sandbox:
it runs as the web server's own user, because it writes the person's file.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from domovoi.doc_extract import limits
from domovoi.doc_sandbox import worker_env

log = logging.getLogger(__name__)

TIMEOUT_SEC = 90.0
#: The largest answer read back. Cells that share one long string would
#: otherwise make gigabytes of JSON.
MAX_RESULT_BYTES = 64 * 1024 * 1024
#: The folder ``web`` is imported from.
_ROOT = Path(__file__).resolve().parents[2]

#: numpy comes in with the imports, and its OpenBLAS sets aside memory for a
#: thread per processor: about 740 MB of the worker's cap on 32 of them, so
#: under a small cap the worker couldn't even start. It does no sums here.
_ONE_THREAD = {"OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1",
               "NUMEXPR_NUM_THREADS": "1"}

SAVES = ("save_grid", "save_workbook")

# What went wrong, for a read and for a save. A save's never says to
# download the file (the download would not have the person's edits), and
# leaves its name out: the dashboard's toast cuts at 120 characters.
_KEPT = " Nothing was changed, and your edits are still open."
_AWAY = " Download it and open it in a spreadsheet app."
_WHY: dict[str, tuple[int, str, str]] = {
    "big": (413, "{name} takes more memory to open than Domovoi allows." + _AWAY,
            "Too big to save here." + _KEPT),
    "slow": (503, "{name} took too long to open. Try again in a moment.",
             "Saving took too long." + _KEPT + " Try again."),
    "broken": (422, "{name} couldn't be read here." + _AWAY,
               "It couldn't be saved here." + _KEPT + " Try again."),
    "server": (500, "Domovoi couldn't start its spreadsheet reader." + _AWAY,
               "The spreadsheet reader didn't start." + _KEPT),
}
_ERROR_KIND = re.compile(r"^([A-Za-z_][\w.]*(?:Error|Exception|Exit|Interrupt))\b", re.M)


class SheetFailed(Exception):
    """openpyxl couldn't read it (a damaged workbook): the kind of error."""


def worker_argv(work: Path) -> list[str]:
    """The worker's command line (a seam: the tests start a stand-in)."""
    return [sys.executable, "-m", "web.backend.sheet_worker", str(work)]


def memory_bytes() -> int:
    return limits.worker_memory_bytes()


def _tree_rss(proc: subprocess.Popen) -> int:
    """The worker's resident memory, children included (a venv's python on
    Windows is a launcher with the interpreter as its child)."""
    try:
        import psutil

        top = psutil.Process(proc.pid)
        return sum(p.memory_info().rss for p in [top, *top.children(recursive=True)])
    except Exception:  # noqa: BLE001 — gone, or not readable: the worker's own cap holds
        return 0


def _stop(proc: subprocess.Popen) -> None:
    """Kill the worker and its children, and wait until they are gone: a
    venv's python on Windows is a launcher, and the interpreter under it
    would otherwise still hold the files while they are cleared away."""
    children: list[Any] = []
    try:
        import psutil

        children = psutil.Process(proc.pid).children(recursive=True)
        for child in children:
            child.kill()
    except Exception:  # noqa: BLE001 — already gone
        pass
    proc.kill()
    proc.wait()
    if children:
        psutil.wait_procs(children, timeout=10)


def _wait(proc: subprocess.Popen, cap: int) -> tuple[str | None, int]:
    """Why the worker had to be stopped ("slow", "big"), or None when it
    finished by itself; and the most memory it was seen to hold. Watching
    its size is the cap where the process can't cap itself (macOS), and a
    second one elsewhere."""
    deadline = time.monotonic() + TIMEOUT_SEC
    peak = 0
    while True:
        try:
            proc.wait(timeout=0.05)
            return None, peak
        except subprocess.TimeoutExpired:
            if time.monotonic() > deadline:
                return "slow", peak
            peak = max(peak, _tree_rss(proc))
            if peak > cap:
                return "big", peak


def _died_of(returncode: int | None) -> str:
    """Why a worker that left no answer ended: the kernel's CPU limit, its
    out-of-memory kill, or something else."""
    if returncode == -getattr(signal, "SIGXCPU", 24):
        return "slow"
    if returncode == -getattr(signal, "SIGKILL", 9):
        return "big"
    return "broken"


def _error_kind(errors: Path) -> str:
    """The last exception's class name in the worker's stderr: the kind
    only, never its text, which can quote the file."""
    try:
        with open(errors, "rb") as fh:
            fh.seek(max(0, errors.stat().st_size - 8192))
            found = _ERROR_KIND.findall(fh.read().decode("utf-8", "replace"))
    except OSError:
        return "none"
    return found[-1][:60] if found else "none"


def _saved_version(work: Path, finished_ok: bool) -> str | None:
    """The version of the file a save put in place, or None when it did not.
    The worker records its temporary file before the swap. It said so
    itself (``finished_ok``), or it was stopped, and then the save happened
    when that file is gone and the target is it."""
    try:
        note = json.loads((work / "renaming.json").read_text(encoding="utf-8"))
        tmp, target, version = Path(note["tmp"]), Path(note["target"]), str(note["version"])
        if not finished_ok:
            st = target.stat()
            if tmp.exists() or f"{st.st_mtime_ns}-{st.st_size}" != version:
                return None
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return version


def _refusal(why: str, op: str, target: Path) -> HTTPException:
    status, read, save = _WHY[why]
    return HTTPException(status_code=status,
                         detail=(save if op in SAVES else read).format(name=target.name))


def run(op: str, target: Path, **args: Any) -> Any:
    """``op`` (see :mod:`.sheet_worker`) on ``target``. A save returns the
    new file's version. Raises ``HTTPException`` as the operation itself
    would, or with why the worker didn't finish, and :class:`SheetFailed`
    when a read found nothing it could read."""
    from web.backend.api import sheet_workbook

    target = Path(target)
    work = Path(tempfile.mkdtemp(prefix="domovoi-sheet-"))
    cap = memory_bytes()
    try:
        request = {"op": op, "path": str(target.resolve()), "args": args,
                   "max_open_cells": sheet_workbook.MAX_OPEN_CELLS, "max_result_bytes": MAX_RESULT_BYTES,
                   "memory_bytes": cap, "cpu_seconds": int(TIMEOUT_SEC)}
        (work / "request.json").write_text(json.dumps(request), encoding="utf-8")
        env = dict(worker_env(), **_ONE_THREAD)  # no server settings or secrets
        with open(work / "errors.txt", "wb") as errors:
            proc = subprocess.Popen(
                worker_argv(work), cwd=_ROOT, env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=errors,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            try:
                stopped, peak = _wait(proc, cap)
            finally:
                if proc.poll() is None:
                    _stop(proc)
        result: Any = None
        try:
            out = work / "result.json"
            if stopped is None and out.stat().st_size <= MAX_RESULT_BYTES:
                result = json.loads(out.read_bytes().decode("utf-8", "surrogatepass"))
            elif stopped is None:
                result = {"too_big": True}
        except (OSError, ValueError):
            pass
        ok = isinstance(result, dict) and bool(result.get("ok"))
        if op in SAVES:
            # Before anything else: a save that happened is a save, however
            # the worker ended.
            version = _saved_version(work, ok)
            if version is not None:
                return version
        elif ok:
            return result.get("value")
        # A save that was stopped half way leaves its temporary file.
        for left in target.parent.glob(f".{_glob_escape(target.name)}.saving-*"):
            try:
                left.unlink(missing_ok=True)
            except OSError:  # still held: the answer matters more than this
                log.warning("sheet worker left a temporary file beside %s", target.name)
        if isinstance(result, dict) and "os_error" in result:
            # As the save would have raised it here (a locked or read-only
            # file, a full disk): the routes turn that into their own answer.
            number, text = result["os_error"]
            raise OSError(number, text, str(target))
        if isinstance(result, dict) and "status" in result:
            raise HTTPException(status_code=int(result["status"]), detail=result.get("detail"))
        kind = str(result.get("error") or "")[:60] if isinstance(result, dict) else ""
        if stopped is not None:
            why = stopped
        elif isinstance(result, dict) and result.get("too_big"):
            why = "big"
        elif kind == "LimitError":
            why = "server"
        elif kind:
            why = "broken"
        else:
            why = _died_of(proc.returncode)
            # An allocation the cap refused can leave a process too short of
            # memory to say so: it died near the cap.
            if why == "broken" and peak > cap // 2:
                why = "big"
        # The reason and the kind of error only, nothing from inside the file.
        log.warning("sheet worker %s of %s stopped: %s (%s, exit %s)", op, target.name, why,
                    kind or _error_kind(work / "errors.txt"), proc.returncode)
        if why == "broken" and op not in SAVES:
            raise SheetFailed(kind or "crashed")
        raise _refusal(why, op, target)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _glob_escape(name: str) -> str:
    import glob

    return glob.escape(name)
