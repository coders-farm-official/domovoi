"""Run the sheet editor's openpyxl work in its own short-lived process
(:mod:`.sheet_worker`), with a memory cap and a time limit.

A workbook is somebody else's file, and openpyxl builds objects far larger
than its XML: 4 MB of empty style records, 10 KB on disk, took 1.8 GB. The
zip checks (``safe.check_for_library``) bound the bytes, not that, so the
editor never opens or saves one inside the web process.

Called from the one-thread "sheets" pool, so one workbook at a time, and it
blocks that thread until the worker is done.
"""

from __future__ import annotations

import json
import logging
import shutil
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

TOO_BIG = ("{name} takes more memory or time to open than Domovoi allows. "
           "Download it and open it in a spreadsheet app.")


class SheetFailed(Exception):
    """openpyxl couldn't do it (a damaged workbook): the kind of error."""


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


def _wait(proc: subprocess.Popen, cap: int) -> bool:
    """Whether the worker finished by itself, inside the time and the
    memory. Watching its size is the cap where the process can't cap itself
    (macOS), and a second one elsewhere."""
    deadline = time.monotonic() + TIMEOUT_SEC
    while True:
        try:
            proc.wait(timeout=0.05)
            return True
        except subprocess.TimeoutExpired:
            if time.monotonic() > deadline or _tree_rss(proc) > cap:
                return False


def run(op: str, target: Path, **args: Any) -> Any:
    """``op`` (see :mod:`.sheet_worker`) on ``target``. Raises
    ``HTTPException`` as the operation itself would, or 413 when it is over
    the memory or time limit, and :class:`SheetFailed` otherwise."""
    from web.backend.api import sheet_workbook

    work = Path(tempfile.mkdtemp(prefix="domovoi-sheet-"))
    cap = memory_bytes()
    try:
        request = {"op": op, "path": str(Path(target).resolve()), "args": args,
                   "max_open_cells": sheet_workbook.MAX_OPEN_CELLS, "max_result_bytes": MAX_RESULT_BYTES,
                   "memory_bytes": cap, "cpu_seconds": int(TIMEOUT_SEC)}
        (work / "request.json").write_text(json.dumps(request), encoding="utf-8")
        env = worker_env()  # no settings, tokens or database address
        proc = subprocess.Popen(
            worker_argv(work), cwd=_ROOT, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            finished = _wait(proc, cap)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        result: Any = None
        try:
            out = work / "result.json"
            if finished and out.stat().st_size <= MAX_RESULT_BYTES:
                result = json.loads(out.read_text(encoding="utf-8"))
            elif finished:
                result = {"too_big": True}
        except (OSError, ValueError):
            pass
        if isinstance(result, dict) and result.get("ok"):
            return result.get("value")
        # A save that was stopped half way leaves its temporary file.
        for left in Path(target).parent.glob(f".{_glob_escape(Path(target).name)}.saving-*"):
            left.unlink(missing_ok=True)
        if isinstance(result, dict) and "os_error" in result:
            # As the save would have raised it here (a locked or read-only
            # file, a full disk): the routes turn that into their own answer.
            number, text = result["os_error"]
            raise OSError(number, text, str(target))
        if isinstance(result, dict) and "status" in result:
            raise HTTPException(status_code=int(result["status"]), detail=result.get("detail"))
        if isinstance(result, dict) and result.get("error"):
            raise SheetFailed(str(result["error"])[:60])
        # Over the time or memory limit, or killed with no result. The
        # file's name only: nothing from inside it.
        log.warning("sheet worker %s of %s stopped (exit %s)", op, Path(target).name, proc.returncode)
        raise HTTPException(status_code=413, detail=TOO_BIG.format(name=Path(target).name))
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _glob_escape(name: str) -> str:
    import glob

    return glob.escape(name)
