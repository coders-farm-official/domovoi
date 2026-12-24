"""The XML inside a tiny workbook can't run the server out of memory.

Two ways it did, both past the zip's size and ratio limits: entities (a
0.07 MiB file added 1.9 GiB) and millions of empty elements (4 MiB of
empty style records, 10 KiB packed, added 1.8 GiB). Entities are refused
before a library sees the file; openpyxl only runs in the sheet worker,
under a memory cap. ``tracemalloc`` doesn't see lxml's memory, so these
watch the process's resident size.
"""

from __future__ import annotations

import io
import random
import sys
import threading
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path

import psutil
import pytest
from fastapi import HTTPException
from openpyxl import Workbook, load_workbook

from domovoi.doc_extract import safe
from domovoi.friend_houses import file_flags
from web.backend import sheet_runner
from web.backend.api import documents

MIB = 1 << 20


@contextmanager
def grown():
    """Yields a list whose last item is what this process grew by, at its
    peak, in bytes."""
    me = psutil.Process()
    base = me.memory_info().rss
    out = [0]
    stop = threading.Event()

    def watch() -> None:
        while not stop.wait(0.01):
            out[0] = max(out[0], me.memory_info().rss - base)

    t = threading.Thread(target=watch)
    t.start()
    try:
        yield out
    finally:
        stop.set()
        t.join()


def _workbook(path: Path, **parts: bytes | None) -> Path:
    """A small real workbook, with parts replaced or added."""
    wb = Workbook()
    wb.active.append(["name", 1])
    buf = io.BytesIO()
    wb.save(buf)
    out = io.BytesIO()
    with zipfile.ZipFile(buf) as src, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        names = {n: src.read(n) for n in src.namelist()}
        names.update(parts)
        for name, data in names.items():
            dst.writestr(name, data)
    path.write_bytes(out.getvalue())
    return path


def _padding(rng: random.Random) -> bytes:
    """A comment that doesn't compress, so the ratio rule is not what answers."""
    return b"<!--" + rng.randbytes(40).hex().encode() + b"-->"


def _flooded_styles(path: Path, mib: int) -> Path:
    """Valid, honest-looking XML: millions of empty cell formats."""
    _workbook(path)
    with zipfile.ZipFile(path) as z:
        styles = z.read("xl/styles.xml")
    at = styles.index(b"</cellXfs>")
    rng = random.Random(1)
    flood = b"".join(b"<xf/>" * 200 + _padding(rng) for _ in range(mib * MIB // 1087))
    return _workbook(path, **{"xl/styles.xml": styles[:at] + flood + styles[at:]})


_SST = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
_BOMB = (f'<!DOCTYPE sst [<!ENTITY a "{"x" * 2000}">]><sst {_SST}>' + "<si><t>&a;</t></si>" * 3000 + "</sst>")


@pytest.mark.parametrize("part", ["xl/sharedStrings.xml", "[Content_Types].xml", "xl/styles.xml",
                                  "xl/anything.bin"])
@pytest.mark.parametrize("encoding", ["utf-8", "utf-16", "utf-32-be"])
def test_a_dtd_in_any_part_is_refused(tmp_path, part, encoding):
    """expat finds it, whatever the part is called; UTF-32, which expat
    can't read and lxml can, is refused as unreadable."""
    path = _workbook(tmp_path / "x.xlsx", **{part: _BOMB.encode(encoding)})
    with pytest.raises(safe.Refused):
        safe.check_for_library(path, "workbook")


def test_the_web_process_never_parses_the_xml(tmp_path):
    """The parser itself keeps every unclosed tag: 16 MiB of them grew the
    web process by 600 MiB when the check ran there."""
    rng = random.Random(2)
    nested = b"".join(b"<a>" * 300 + _padding(rng) for _ in range(16 * MIB // 1000))
    path = _workbook(tmp_path / "x.xlsx", **{"xl/styles.xml": nested})
    with grown() as peak:
        documents._assert_xlsx_fits(path)
    assert peak[0] < 100 * MIB, peak[0] // MIB
    with grown() as peak, pytest.raises(HTTPException) as e:
        documents._read_workbook_model(path)
    assert e.value.status_code in (413, 415, 422)
    assert peak[0] < 100 * MIB, peak[0] // MIB


def test_a_pictures_plain_doctype_is_allowed_and_one_with_declarations_is_not(tmp_path):
    plain = (b'<?xml version="1.0"?><!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN" '
             b'"http://www.w3.org/Graphics/SVG/1.1/DTD/svg11.dtd"><svg/>')
    path = _workbook(tmp_path / "x.xlsx", **{"xl/media/image1.svg": plain})
    safe.check_for_library(path, "workbook")
    for name, data in (("xl/media/image1.svg", b'<!DOCTYPE svg [<!ENTITY a "x">]><svg/>'),
                       ("xl/styles.xml", plain)):
        with pytest.raises(safe.Refused, match="entity declarations"):
            safe.check_for_library(_workbook(tmp_path / "y.xlsx", **{name: data}), "workbook")


def test_a_save_the_disk_refuses_is_an_os_error_here(tmp_path, monkeypatch):
    _stand_in(monkeypatch, "import json, sys, pathlib; (pathlib.Path(sys.argv[1]) / 'result.json')"
                           ".write_text(json.dumps({'os_error': [13, 'Permission denied']}))")
    with pytest.raises(PermissionError):
        sheet_runner.run("save_grid", tmp_path / "x.xlsx", rows=[])


def test_the_sweep_takes_the_workers_temporary_folder():
    from web.backend.api import chat_doc_jobs

    assert "domovoi-sheet-" in chat_doc_jobs.TEMP_PREFIXES


@pytest.mark.parametrize("method", [zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED])
def test_entries_that_share_bytes_are_read_once_whatever_the_method(tmp_path, monkeypatch, method):
    path = tmp_path / "x.zip"
    with zipfile.ZipFile(path, "w", method) as z:
        for i in range(20):
            z.writestr(f"part{i:02}", b"hello " * 50)
    raw = bytearray(path.read_bytes())
    at = raw.find(b"PK\x01\x02")
    while at >= 0:
        raw[at + 42:at + 46] = bytes(4)
        at = raw.find(b"PK\x01\x02", at + 4)
    path.write_bytes(bytes(raw))
    opened = []
    real = zipfile.ZipFile.open
    monkeypatch.setattr(zipfile.ZipFile, "open",
                        lambda self, *a, **k: opened.append(1) or real(self, *a, **k))
    assert file_flags.of_file(path) == "nested"
    assert len(opened) == 1


def test_a_part_that_is_not_xml_is_let_through(tmp_path):
    path = _workbook(tmp_path / "x.xlsx", **{
        "xl/media/image1.png": b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 40,
        "xl/drawings/vmlDrawing1.vml": b'<xml><br></xml>',     # malformed past its root
        "xl/empty.xml": b"",
    })
    safe.check_for_library(path, "workbook")


@pytest.mark.parametrize("call", [documents._read_sheet_grid, documents._read_workbook_model,
                                  lambda p: documents._write_xlsx_grid(p, [[documents.SheetCell(v="z")]])])
def test_the_entity_bomb_is_refused_by_the_editor(tmp_path, call):
    path = _workbook(tmp_path / "x.xlsx", **{"xl/sharedStrings.xml": _BOMB.encode()})
    with grown() as peak, pytest.raises(HTTPException) as e:
        call(path)
    assert e.value.status_code == 422 and "entity declarations" in e.value.detail
    assert peak[0] < 100 * MIB, peak[0] // MIB


def test_the_measure_sees_the_element_flood(tmp_path):
    """The positive control: openpyxl in this process, as the editor's save
    used to run it."""
    path = _flooded_styles(tmp_path / "x.xlsx", 2)
    safe.check_for_library(path, "workbook")          # honest XML: it passes
    with grown() as peak:
        wb = load_workbook(path)
        wb.save(tmp_path / "y.xlsx")
    assert peak[0] > 300 * MIB, peak[0] // MIB


@pytest.mark.parametrize("call", [
    documents._read_sheet_grid,
    documents._read_workbook_model,
    lambda p: documents._write_xlsx_grid(p, [[documents.SheetCell(v="z")]]),
    lambda p: documents._write_workbook_file(
        p, {"sheetOrder": ["s0"], "styles": {}, "sheets": {"s0": {"name": "Sheet", "cellData": {}}}},
        None, True),
])
def test_the_element_flood_stays_in_the_worker_and_is_stopped(tmp_path, monkeypatch, call):
    path = _flooded_styles(tmp_path / "x.xlsx", 4)        # about 1.8 GiB to open
    before = path.read_bytes()
    monkeypatch.setattr(sheet_runner, "memory_bytes", lambda: 300 * MIB)
    biggest = [0]
    real = sheet_runner._tree_rss

    def seen(proc):
        biggest[0] = max(biggest[0], real(proc))
        return real(proc)

    monkeypatch.setattr(sheet_runner, "_tree_rss", seen)
    with grown() as peak, pytest.raises(HTTPException) as e:
        call(path)
    assert e.value.status_code == 413, e.value.detail
    assert "more memory" in e.value.detail or "Too big to save" in e.value.detail, e.value.detail
    assert peak[0] < 100 * MIB, peak[0] // MIB            # the web process
    assert biggest[0] < 500 * MIB, biggest[0] // MIB      # the worker
    assert path.read_bytes() == before and [p.name for p in tmp_path.iterdir()] == ["x.xlsx"]


def _stand_in(monkeypatch, code: str) -> None:
    monkeypatch.setattr(sheet_runner, "worker_argv", lambda work: [sys.executable, "-c", code, str(work)])


def test_the_parent_stops_a_worker_that_cannot_cap_itself(tmp_path, monkeypatch):
    """macOS: no rlimit, so the size is watched."""
    monkeypatch.setattr(sheet_runner, "memory_bytes", lambda: 200 * MIB)
    _stand_in(monkeypatch, "import time; b = bytearray(400 * 1024 * 1024); time.sleep(60)")
    began = time.monotonic()
    with pytest.raises(HTTPException) as e:
        sheet_runner.run("grid", tmp_path / "x.xlsx")
    assert e.value.status_code == 413 and time.monotonic() - began < 30


def test_a_worker_over_time_or_dead_leaves_no_temporary_file(tmp_path, monkeypatch):
    left = tmp_path / ".x[1].xlsx.saving-123"
    for code, timeout in (("import time; time.sleep(60)", 1.0), ("import os; os._exit(3)", 30.0)):
        left.write_bytes(b"half")
        monkeypatch.setattr(sheet_runner, "TIMEOUT_SEC", timeout)
        _stand_in(monkeypatch, code)
        with pytest.raises(HTTPException) as e:
            sheet_runner.run("save_grid", tmp_path / "x[1].xlsx", rows=[])
        assert e.value.status_code == (503 if timeout == 1.0 else 422) and not left.exists()


def test_an_answer_too_big_to_read_back_is_refused(tmp_path, monkeypatch):
    path = _workbook(tmp_path / "x.xlsx")
    monkeypatch.setattr(sheet_runner, "MAX_RESULT_BYTES", 10)
    with pytest.raises(HTTPException) as e:
        sheet_runner.run("grid", path)
    assert e.value.status_code == 413


def test_an_ordinary_workbook_opens_and_saves_through_the_worker(tmp_path):
    path = _workbook(tmp_path / "x.xlsx")
    assert documents._read_sheet_grid(path) == [[{"v": "name", "f": None}, {"v": "1", "f": None}]]
    assert documents._read_workbook_model(path)["editable"] is True
    documents._write_xlsx_grid(path, [[documents.SheetCell(v="z")]])
    assert documents._read_sheet_grid(path) == [[{"v": "z", "f": None}]]


def test_a_workbook_openpyxl_cannot_read_is_still_415(tmp_path):
    path = _workbook(tmp_path / "x.xlsx", **{"xl/workbook.xml": b"<workbook><cut"})
    for call in (documents._read_sheet_grid, documents._read_workbook_model):
        with pytest.raises(HTTPException) as e:
            call(path)
        assert e.value.status_code == 415


# ── the friend-file check: parts that share their bytes ──────────────────


def _bz2_parts(path: Path, count: int) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_BZIP2) as z:
        for i in range(count):
            z.writestr(f"part{i:04}", b"hello " * 50)
    return path


def test_entries_that_share_a_block_are_read_once(tmp_path, monkeypatch):
    path = _bz2_parts(tmp_path / "x.zip", 40)
    raw = bytearray(path.read_bytes())
    at = raw.find(b"PK\x01\x02")
    while at >= 0:
        raw[at + 42:at + 46] = bytes(4)          # every entry points at the first
        at = raw.find(b"PK\x01\x02", at + 4)
    path.write_bytes(bytes(raw))
    calls = []
    real = safe.read_head
    monkeypatch.setattr(safe, "read_head", lambda *a, **k: calls.append(1) or real(*a, **k))
    assert file_flags.of_file(path) == "nested"
    assert len(calls) == 1


def test_only_so_many_unreadable_parts_are_looked_into(tmp_path, monkeypatch):
    calls = []
    real = safe.read_head
    monkeypatch.setattr(safe, "read_head", lambda *a, **k: calls.append(1) or real(*a, **k))
    monkeypatch.setattr(file_flags, "_MAX_HEADS", 5)
    assert file_flags.of_file(_bz2_parts(tmp_path / "x.zip", 12)) == "nested"
    assert len(calls) == 5


def test_a_part_that_runs_into_the_next_is_not_read(tmp_path):
    path = _bz2_parts(tmp_path / "x.zip", 2)
    with zipfile.ZipFile(path) as z:
        first, second = z.infolist()
    with pytest.raises(ValueError, match="overlaps"):
        safe.read_head(path, first, end=second.header_offset - 1)
    assert safe.read_head(path, first, end=second.header_offset) == b"hello he"
