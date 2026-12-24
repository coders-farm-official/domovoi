"""The sheet editor's worker: ``python -m web.backend.sheet_worker DIR``.

Started by :mod:`web.backend.sheet_runner`. It caps itself first
(:mod:`domovoi.doc_extract.limits`), reads ``DIR/request.json``, does one
openpyxl operation on the named workbook and writes ``DIR/result.json``:
``{"ok": true, "value": …}``, an HTTP refusal ``{"status", "detail"}``,
``{"too_big": true}``, or ``{"error": kind}``. The web process has already
checked who may, and the zip itself (``safe.check_for_library``).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any


def _do(op: str, path: Path, args: dict[str, Any], max_open_cells: int) -> Any:
    from web.backend.api import sheet_workbook

    sheet_workbook.MAX_OPEN_CELLS = max_open_cells
    if op == "workbook":
        return sheet_workbook.read_xlsx(path)
    if op == "values":
        return sheet_workbook.read_xlsx_values_only(path)
    from web.backend.api import documents

    if op == "grid":
        return documents._xlsx_grid(path)
    if op == "save_grid":
        rows = [[documents.SheetCell(**c) if c else None for c in r] for r in args["rows"]]
        return documents._apply_grid(path, rows)
    if op == "save_workbook":
        return documents._apply_snapshot(path, args["snapshot"])
    raise ValueError("unknown operation")


def main(argv: list[str]) -> int:
    d = Path(argv[1])
    req = json.loads((d / "request.json").read_text(encoding="utf-8"))
    from domovoi.doc_extract import limits

    def done(result: dict[str, Any]) -> int:
        (d / "result.json").write_text(json.dumps(result), encoding="utf-8")
        return 0

    try:
        limits.apply(int(req["memory_bytes"]), int(req["cpu_seconds"]))
    except limits.LimitError:
        # macOS takes no such cap: the parent watches the size instead.
        if sys.platform != "darwin":
            return done({"error": "LimitError"})
    from fastapi import HTTPException

    try:
        value = _do(req["op"], Path(req["path"]), req["args"], int(req["max_open_cells"]))
        return done({"ok": True, "value": value})
    except HTTPException as e:
        return done({"status": e.status_code, "detail": e.detail})
    except MemoryError:
        return done({"too_big": True})
    except Exception as e:  # noqa: BLE001 — a damaged workbook
        # Only the kind: the text can quote the file.
        return done({"error": type(e).__name__})


if __name__ == "__main__":
    sys.exit(main(sys.argv))
