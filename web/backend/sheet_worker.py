"""The sheet editor's worker: ``python -m web.backend.sheet_worker DIR``.

Started by :mod:`web.backend.sheet_runner`. It caps itself first
(:mod:`domovoi.doc_extract.limits`), reads ``DIR/request.json``, does one
openpyxl operation on the named workbook and writes ``DIR/result.json``:
``{"ok": true, "value": …}``, an HTTP refusal ``{"status", "detail"}``,
``{"too_big": true}``, or ``{"error": kind}``; a save also writes
``DIR/renaming.json`` just before its file takes the target's name. The web
process has already
checked who may, and the zip itself (``safe.check_for_library``).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Callable


def _do(op: str, path: Path, args: dict[str, Any], max_open_cells: int,
        report: Callable[[Path, str], None]) -> Any:
    from fastapi import HTTPException

    from domovoi.doc_extract import safe
    from web.backend.api import documents, sheet_workbook

    try:
        safe.check_for_library(path, "workbook")     # the XML too, under the cap
    except safe.Refused as e:
        # A file openpyxl can't open either is answered in the operation's
        # own words.
        if documents._zipfile_opens(path):
            raise HTTPException(status_code=422, detail=f"{path.name} can't be opened here. {e}") from e
    sheet_workbook.MAX_OPEN_CELLS = max_open_cells
    if op == "workbook":
        return sheet_workbook.read_xlsx(path)
    if op == "values":
        return sheet_workbook.read_xlsx_values_only(path)
    if op == "grid":
        return documents._xlsx_grid(path)
    if op == "save_grid":
        rows = [[documents.SheetCell(**c) if c else None for c in r] for r in args["rows"]]
        return documents._apply_grid(path, rows, expect=args["expect"], report=report)
    if op == "save_workbook":
        return documents._apply_snapshot(path, args["snapshot"], expect=args["expect"], report=report)
    raise ValueError("unknown operation")


def _peak_bytes() -> int:
    """The most this process has set aside: address space on Linux (what the
    cap counts), committed memory on Windows; 0 where neither can be told."""
    try:
        if sys.platform.startswith("linux"):
            for line in Path("/proc/self/status").read_text().splitlines():
                if line.startswith("VmPeak:"):
                    return int(line.split()[1]) * 1024
            return 0
        import psutil

        return int(getattr(psutil.Process().memory_info(), "peak_pagefile", 0))
    except Exception:  # noqa: BLE001 — only used to word a failure
        return 0


def _out_of_memory(error: BaseException, cap: int) -> bool:
    """Whether a failure is the memory cap's doing. A refused allocation is
    not always a MemoryError: lxml and expat report it as a parse error."""
    seen: BaseException | None = error
    for _ in range(8):
        if seen is None:
            break
        if isinstance(seen, MemoryError) or "memory" in str(seen).lower():
            return True
        seen = seen.__cause__ or seen.__context__
    return _peak_bytes() > cap * 0.8


def main(argv: list[str]) -> int:
    d = Path(argv[1])
    req = json.loads((d / "request.json").read_text(encoding="utf-8"))
    from domovoi.doc_extract import limits

    def done(result: dict[str, Any]) -> int:
        # UTF-8, measured as written: escaping would make each Japanese or
        # Cyrillic character six bytes of the answer's cap.
        data = json.dumps(result, ensure_ascii=False).encode("utf-8", "surrogatepass")
        if len(data) > int(req["max_result_bytes"]):
            data = json.dumps({"too_big": True}).encode("ascii")
        (d / "result.json").write_bytes(data)
        return 0

    def report(tmp: Path | None, version: str | None) -> None:
        # Written before the swap; the parent reads it if this process is
        # stopped after (sheet_runner._saved_version). None: the swap was
        # refused after all.
        if tmp is None:
            (d / "renaming.json").unlink(missing_ok=True)
            return
        note = {"tmp": str(tmp), "target": req["path"], "version": version}
        (d / "renaming.json").write_text(json.dumps(note), encoding="utf-8")

    try:
        limits.apply(int(req["memory_bytes"]), int(req["cpu_seconds"]))
    except limits.LimitError:
        # macOS takes no such cap: the parent watches the size instead.
        if sys.platform != "darwin":
            return done({"error": "LimitError"})
        import resource

        seconds = int(req["cpu_seconds"])
        resource.setrlimit(resource.RLIMIT_CPU, (seconds, seconds + 5))
    from fastapi import HTTPException

    cap = int(req["memory_bytes"])
    reserve = bytearray(16 * 1024 * 1024)    # given back to say "too big"

    def too_big() -> int:
        (d / "result.json").write_bytes(b'{"too_big": true}')
        return 0

    try:
        value = _do(req["op"], Path(req["path"]), req["args"], int(req["max_open_cells"]), report)
        return done({"ok": True, "value": value})
    except MemoryError:
        del reserve
        return too_big()
    except HTTPException as e:
        # "Could not be read" for a file that only ran out of room.
        if e.__cause__ is not None and _out_of_memory(e, cap):
            del reserve
            return too_big()
        return done({"status": e.status_code, "detail": e.detail})
    except OSError as e:
        return done({"os_error": [e.errno, e.strerror]})
    except Exception as e:  # noqa: BLE001 — a damaged workbook
        if _out_of_memory(e, cap):
            del reserve
            return too_big()
        # Only the kind: the text can quote the file.
        return done({"error": type(e).__name__})


if __name__ == "__main__":
    sys.exit(main(sys.argv))
