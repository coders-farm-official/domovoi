"""Sheet saves are bounded and off the event loop (2026-10-16 delta
security review, S6; web/backend/api/documents.py).

The review's proof: an in-place save of the editor's one-cell change read
the whole existing file on the web's event loop: a 2.4 MB workbook held
643 MB for 7.4 s, a 101 MB CSV 1.6 GB. Now an existing sheet over
_SHEET_SAVE_MAX_INFLATED_BYTES (.xlsx, unpacked) or _SHEET_SAVE_MAX_CSV_BYTES
(.csv) is refused with 413 before anything is read, and the save runs in
the one-thread ``sheets`` pool. DB-free (the fake auth of the other
documents tests).
"""

from __future__ import annotations

import asyncio
import threading
import tracemalloc
import zipfile

import pytest
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from openpyxl import Workbook

from domovoi import executors
from domovoi.config import settings
from domovoi.tests.auth_testkit import install_fake_db
from web.backend.api import documents as docs
from web.backend.main import app
from domovoi.tests.waiting import until


@pytest.fixture(autouse=True)
def _pre_setup_install(monkeypatch):
    install_fake_db(monkeypatch, admin=False)


@pytest.fixture
def docs_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "documents_dir", str(tmp_path))
    return tmp_path


def _put(name: str, rows):
    with TestClient(app, headers={"X-Requested-With": "domovoi-tests"}) as c:
        return c.put(f"/api/documents/sheet/{name}", json={"rows": rows})


def _big_csv(path, nbytes: int) -> None:
    line = ",".join(f"cell{i}" for i in range(30)) + "\n"
    with path.open("w", encoding="utf-8", newline="") as fh:
        fh.write(line * (nbytes // len(line) + 1))


def _big_xlsx(path, inflated: int) -> None:
    """A workbook whose first sheet's XML unpacks to about ``inflated``
    bytes (numbers, which compress well), written without openpyxl."""
    Workbook().save(path)
    tmp = path.with_name(path.name + ".tmp")
    row = "".join(f'<c r="{chr(65 + i)}{{r}}"><v>1</v></c>' for i in range(20))
    per_row = len(row) + 20
    with zipfile.ZipFile(path) as zin, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            if info.filename != "xl/worksheets/sheet1.xml":
                zout.writestr(info, zin.read(info.filename))
                continue
            with zout.open("xl/worksheets/sheet1.xml", "w") as fh:
                fh.write(b'<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns='
                         b'"http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>')
                for r in range(1, inflated // per_row + 2):
                    fh.write(f'<row r="{r}">{row.format(r=r)}</row>'.encode())
                fh.write(b"</sheetData></worksheet>")
    tmp.replace(path)


def test_a_csv_too_large_to_save_into_is_refused_before_it_is_read(docs_dir) -> None:
    target = docs_dir / "bank.csv"
    _big_csv(target, docs._SHEET_SAVE_MAX_CSV_BYTES + 1024)
    before = target.read_bytes()
    tracemalloc.start()
    try:
        r = _put("bank.csv", [[{"v": "2", "f": None}]])
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert r.status_code == 413, r.text
    assert "too large to save from the sheet editor" in r.json()["detail"]
    assert "Nothing was changed" in r.json()["detail"]
    assert target.read_bytes() == before
    assert peak < len(before), "the file was read to refuse it"


def test_a_workbook_too_large_to_save_into_is_refused(docs_dir) -> None:
    target = docs_dir / "budget.xlsx"
    _big_xlsx(target, docs._SHEET_SAVE_MAX_INFLATED_BYTES + 64 * 1024)
    assert target.stat().st_size < 4 * 1024 * 1024        # small on disk: the zip says the rest
    before = target.read_bytes()
    r = _put("budget.xlsx", [[{"v": "2", "f": None}]])
    assert r.status_code == 413, r.text
    assert "unpacks to" in r.json()["detail"]
    assert target.read_bytes() == before


def test_sheets_under_the_limits_still_save(docs_dir) -> None:
    _big_csv(docs_dir / "ok.csv", 1024 * 1024)
    assert _put("ok.csv", [[{"v": "changed", "f": None}]]).status_code == 200
    assert (docs_dir / "ok.csv").read_text(encoding="utf-8").startswith("changed")
    _big_xlsx(docs_dir / "ok.xlsx", 1024 * 1024)
    assert _put("ok.xlsx", [[{"v": "changed", "f": None}]]).status_code == 200
    assert _put("new.xlsx", [[{"v": "fresh", "f": None}]]).status_code == 200


def test_a_save_runs_in_the_sheets_pool_and_the_loop_keeps_running(docs_dir, monkeypatch) -> None:
    seen: list[str] = []
    real = docs._write_sheet_grid
    writing, loop_turned = threading.Event(), threading.Event()

    def slow(target, rows):
        seen.append(threading.current_thread().name)
        writing.set()
        # Only the event loop can let this write finish: one that ran on the
        # loop would sit here until it gave up.
        assert loop_turned.wait(20), "the event loop had no turn during the save"
        return real(target, rows)

    monkeypatch.setattr(docs, "_write_sheet_grid", slow)

    async def go():
        async def answer_the_write():
            await until(writing.is_set, "the write to start")
            loop_turned.set()

        task = asyncio.create_task(answer_the_write())
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test",
                               headers={"X-Requested-With": "domovoi-tests"}) as c:
            r = await c.put("/api/documents/sheet/slow.csv", json={"rows": [[{"v": "1", "f": None}]]})
        await task
        return r

    r = asyncio.run(go())
    assert r.status_code == 200, r.text
    assert seen and seen[0].startswith("domovoi-sheets")
    assert executors.POOL_SIZES["sheets"] == 1


# ─── The refusal's sizes read as different numbers (F-053) ─────────────────
#
# rc2 smoke: an 8,820,000-byte CSV (8.4 MiB) was refused with "it is 8 MB,
# and the editor saves sheets up to 8 MB": both sizes rounded to the same
# whole number, so the sentence contradicted itself for any file just over
# the cap.


@pytest.mark.parametrize(
    ("size", "limit", "words"),
    [
        (8_820_000, 8 * 1024 * 1024, "8.4 MB"),               # the smoke's file
        (8 * 1024 * 1024 + 1024, 8 * 1024 * 1024, "just over 8 MB"),
        (int(9.6 * 1024 * 1024), 8 * 1024 * 1024, "10 MB"),
        (101 * 1024 * 1024, 8 * 1024 * 1024, "101 MB"),
        (16 * 1024 * 1024 + 64 * 1024, 16 * 1024 * 1024, "16.1 MB"),
        (16 * 1024 * 1024 + 1024, 16 * 1024 * 1024, "just over 16 MB"),
        (int(16.5 * 1024 * 1024), 16 * 1024 * 1024, "16.5 MB"),
    ],
)
def test_the_size_named_is_never_the_limit(size, limit, words) -> None:
    assert docs._size_past_limit(size, limit) == words


def test_the_csv_refusal_names_a_size_past_the_limit(docs_dir) -> None:
    target = docs_dir / "big-smoke.csv"
    _big_csv(target, 8_820_000)
    with target.open("r+b") as fh:          # exactly the smoke's size
        fh.truncate(8_820_000)
    r = _put("big-smoke.csv", [[{"v": "2", "f": None}]])
    assert r.status_code == 413, r.text
    detail = r.json()["detail"]
    assert "it is 8.4 MB, and the editor saves sheets up to 8 MB" in detail
    assert "it is 8 MB" not in detail
