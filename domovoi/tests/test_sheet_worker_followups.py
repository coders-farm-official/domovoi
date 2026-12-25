"""The sheet worker: a save's outcome is exact, an outside change is never
overwritten, failures say which kind they are, and one device can't hold
the queue."""

from __future__ import annotations

import asyncio
import errno
import json
import logging
import os
import random
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from openpyxl import Workbook, load_workbook

from web.backend import sheet_queue, sheet_runner
from web.backend.api import documents
from domovoi.tests.waiting import until


def _workbook(path: Path, value: str = "mine") -> Path:
    wb = Workbook()
    wb.active["A1"] = value
    wb.save(path)
    return path


def _snapshot(value: str) -> dict:
    return {"sheetOrder": ["s0"], "styles": {}, "sheets": {"s0": {
        "name": "Sheet", "origin": "s0", "cellData": {"0": {"0": {"v": value, "t": 1}}}}}}


def _cells(path: Path) -> dict:
    ws = load_workbook(path).active
    return {c.coordinate: c.value for row in ws.iter_rows() for c in row if c.value is not None}


def _elsewhere(path: Path) -> None:
    """Somebody else (a synced folder, a spreadsheet app) writes the file."""
    wb = load_workbook(path)
    wb.active["B2"] = "theirs, written meanwhile"
    wb.save(path)


# ── an outside change during a save ──────────────────────────────────────


def _meanwhile(monkeypatch, path: Path) -> None:
    """The other writer lands after the save's checks and before its worker."""
    real = sheet_runner.run

    def late(op, target, **args):
        _elsewhere(path)
        return real(op, target, **args)

    monkeypatch.setattr(sheet_runner, "run", late)


@pytest.mark.parametrize("force", [False, True])
def test_a_workbook_save_does_not_overwrite_a_change_made_meanwhile(tmp_path, monkeypatch, force):
    path = _workbook(tmp_path / "x.xlsx")
    version = documents._sheet_version(path)
    _meanwhile(monkeypatch, path)
    with pytest.raises(HTTPException) as e:
        documents._write_workbook_file(path, _snapshot("edited"), version, force)
    assert e.value.status_code == 409 and e.value.detail["reason"] == "changed"
    assert _cells(path) == {"A1": "mine", "B2": "theirs, written meanwhile"}
    assert [p.name for p in tmp_path.iterdir()] == ["x.xlsx"]


def test_a_grid_save_does_not_overwrite_a_change_made_meanwhile(tmp_path, monkeypatch):
    path = _workbook(tmp_path / "x.xlsx")
    _meanwhile(monkeypatch, path)
    with pytest.raises(HTTPException) as e:
        documents._write_xlsx_grid(path, [[documents.SheetCell(v="edited")]])
    assert e.value.status_code == 409 and "with your edits" in e.value.detail
    assert _cells(path)["B2"] == "theirs, written meanwhile" and _cells(path)["A1"] == "mine"


def test_a_csv_workbook_save_does_not_overwrite_a_change_made_while_it_was_prepared(tmp_path, monkeypatch):
    path = tmp_path / "x.csv"
    path.write_text("mine\n")
    version = documents._sheet_version(path)
    real = documents.sheet_workbook.csv_rows

    def late(snapshot):
        path.write_text("theirs, meanwhile\n")
        return real(snapshot)

    monkeypatch.setattr(documents.sheet_workbook, "csv_rows", late)
    with pytest.raises(HTTPException) as e:
        documents._write_workbook_file(path, _snapshot("edited"), version, False)
    assert e.value.status_code == 409 and path.read_text() == "theirs, meanwhile\n"


@pytest.mark.parametrize("name", ["x.csv", "new.xlsx"])
def test_a_save_in_this_process_returns_what_it_wrote_not_what_came_after(tmp_path, monkeypatch, name):
    path = tmp_path / name
    real = os.replace
    written = []

    def then_someone_else(a, b):
        real(a, b)
        written.append(documents._sheet_version(path))
        path.write_bytes(b"theirs, straight after")

    monkeypatch.setattr(os, "replace", then_someone_else)
    version = documents._write_workbook_file(path, _snapshot("edited"), None, True)
    assert version == written[0] != documents._sheet_version(path)


def test_the_messages_a_save_can_show_fit_the_toast():
    for _status, _read, save in sheet_runner._WHY.values():
        assert len(save) <= 120 and "Download" not in save, save
    assert len(sheet_queue.BUSY) <= 120


async def test_callers_with_no_device_id_share_their_address_limit():
    gate, ran = asyncio.Event(), []
    jobs = [asyncio.create_task(_hold(_request(""), gate, ran, str(i)))
            for i in range(sheet_queue.PER_ADDRESS)]
    await asyncio.sleep(0.01)
    with pytest.raises(HTTPException):
        async with sheet_queue.turn(_request("")):
            pass
    gate.set()
    await asyncio.gather(*jobs)
    assert len(ran) == sheet_queue.PER_ADDRESS


def test_the_swap_itself_looks_again(tmp_path):
    """The change lands while the new file is being written."""
    path = tmp_path / "x.csv"
    path.write_text("mine\n")
    seen = documents._sheet_version(path)

    def write(tmp: Path) -> None:
        tmp.write_text("edited\n")
        path.write_text("theirs, meanwhile\n")

    with pytest.raises(HTTPException) as e:
        documents._replace_atomically(path, write, expect=seen)
    assert e.value.status_code == 409
    assert path.read_text() == "theirs, meanwhile\n" and [p.name for p in tmp_path.iterdir()] == ["x.csv"]


def test_the_new_file_is_on_the_disk_before_it_takes_the_name(tmp_path, monkeypatch):
    order = []
    real_sync, real_replace = os.fsync, os.replace
    monkeypatch.setattr(os, "fsync", lambda fd: order.append("fsync") or real_sync(fd))
    monkeypatch.setattr(os, "replace", lambda a, b: order.append("replace") or real_replace(a, b))
    documents._replace_atomically(tmp_path / "x.csv", lambda p: p.write_text("a\n"))
    assert order == ["fsync", "replace"]


def test_a_save_returns_the_version_it_wrote(tmp_path):
    path = _workbook(tmp_path / "x.xlsx")
    version = documents._write_workbook_file(path, _snapshot("edited"), documents._sheet_version(path), False)
    assert version == documents._sheet_version(path) and _cells(path) == {"A1": "edited"}


# ── a worker stopped after, or before, the swap ──────────────────────────


def _stand_in(monkeypatch, body: str) -> None:
    code = ("import json, os, sys, time, pathlib\n"
            "work = pathlib.Path(sys.argv[1])\n"
            "req = json.loads((work / 'request.json').read_text())\n"
            "target = pathlib.Path(req['path'])\n"
            "tmp = target.with_name('.' + target.name + '.saving-1')\n"
            "tmp.write_bytes(b'the new file')\n"
            "st = tmp.stat()\n"
            "(work / 'renaming.json').write_text(json.dumps({'tmp': str(tmp), 'target': str(target),\n"
            "    'version': f'{st.st_mtime_ns}-{st.st_size}'}))\n" + body)
    monkeypatch.setattr(sheet_runner, "worker_argv", lambda work: [sys.executable, "-c", code, str(work)])


@pytest.mark.parametrize("end", ["os._exit(9)", "time.sleep(60)",
                                 "(work / 'result.json').write_text('{\"os_error\": [28, \"full\"]}')"])
def test_a_save_that_happened_is_a_save_however_the_worker_ended(tmp_path, monkeypatch, end):
    path = _workbook(tmp_path / "x.xlsx")
    monkeypatch.setattr(sheet_runner, "TIMEOUT_SEC", 3.0)
    _stand_in(monkeypatch, "os.replace(tmp, target)\n" + end)
    assert sheet_runner.run("save_workbook", path, expect=None, snapshot={}) == documents._sheet_version(path)
    assert path.read_bytes() == b"the new file"


def test_a_worker_stopped_before_the_swap_saved_nothing(tmp_path, monkeypatch):
    path = _workbook(tmp_path / "x.xlsx")
    before = path.read_bytes()
    _stand_in(monkeypatch, "os._exit(9)")
    with pytest.raises(HTTPException) as e:
        sheet_runner.run("save_workbook", path, expect=None, snapshot={})
    assert "Nothing was changed" in e.value.detail
    assert path.read_bytes() == before and [p.name for p in tmp_path.iterdir()] == ["x.xlsx"]


# ── which kind of failure ────────────────────────────────────────────────


def _answer(monkeypatch, code: str) -> None:
    monkeypatch.setattr(sheet_runner, "worker_argv", lambda work: [sys.executable, "-c", code, str(work)])


def _result(value: dict) -> str:
    return ("import sys, pathlib; (pathlib.Path(sys.argv[1]) / 'result.json')"
            f".write_text({json.dumps(json.dumps(value))})")


@pytest.mark.parametrize("code, status, words, logged", [
    (_result({"too_big": True}), 413, ("more memory", "Too big"), "big"),
    ("import time; time.sleep(60)", 503, ("too long", "too long"), "slow"),
    (_result({"error": "KeyError"}), 422, ("couldn't be", "couldn't be"), "KeyError"),
    ("raise ImportError('secret cell text')", 422, ("couldn't be", "couldn't be"), "ImportError"),
    (_result({"error": "LimitError"}), 500, ("couldn't start", "didn't start"), "server"),
])
@pytest.mark.parametrize("op", ["save_workbook", "grid"])
def test_each_failure_says_which_it_is(tmp_path, monkeypatch, caplog, code, status, words, logged, op):
    path = _workbook(tmp_path / "x.xlsx")
    monkeypatch.setattr(sheet_runner, "TIMEOUT_SEC", 3.0)
    _answer(monkeypatch, code)
    unreadable = op == "grid" and status == 422
    with caplog.at_level(logging.WARNING), pytest.raises(
            sheet_runner.SheetFailed if unreadable else HTTPException) as e:
        sheet_runner.run(op, path)
    assert logged in caplog.text and "secret" not in caplog.text
    if unreadable:
        return                     # the caller says "could not be read as a workbook"
    assert e.value.status_code == status and words[op == "save_workbook"] in e.value.detail
    if op == "save_workbook":
        assert "Nothing was changed" in e.value.detail and "Download" not in e.value.detail


# ── a small computer's cap ───────────────────────────────────────────────


def test_the_worker_works_under_the_smallest_cap(tmp_path, monkeypatch):
    """512 MB, the floor (limits.worker_memory_bytes). On a many-core box the
    imports alone took more, and every sheet failed as "too big"."""
    monkeypatch.setattr(sheet_runner, "memory_bytes", lambda: 512 * 1024 * 1024)
    path = _workbook(tmp_path / "x.xlsx")
    assert documents._read_sheet_grid(path)[0][0]["v"] == "mine"
    assert documents._read_workbook_model(path)["editable"] is True
    documents._write_xlsx_grid(path, [[documents.SheetCell(v="z")]])
    assert _cells(path) == {"A1": "z"}


def test_a_parse_error_from_running_out_of_room_is_too_big(monkeypatch):
    from web.backend import sheet_worker

    class XMLSyntaxError(Exception):
        pass

    cap = 1 << 30
    monkeypatch.setattr(sheet_worker, "_peak_bytes", lambda: 1 << 20)
    assert not sheet_worker._out_of_memory(XMLSyntaxError("mismatched tag"), cap)
    assert sheet_worker._out_of_memory(XMLSyntaxError("Memory allocation failed, line 1"), cap)
    wrapped = HTTPException(status_code=409, detail="could not be read")
    wrapped.__cause__ = MemoryError()
    assert sheet_worker._out_of_memory(wrapped, cap)
    monkeypatch.setattr(sheet_worker, "_peak_bytes", lambda: cap - 1)
    assert sheet_worker._out_of_memory(XMLSyntaxError("mismatched tag"), cap)


# ── non-Latin text ───────────────────────────────────────────────────────


def test_the_answer_is_measured_as_utf8(tmp_path, monkeypatch):
    """Escaped, this answer would be twice the cap."""
    wb = Workbook()
    for r in range(200):
        wb.active.append([f"{'日本語の表' * 12}{r}-{c}" for c in range(5)])
    wb.save(tmp_path / "x.xlsx")
    monkeypatch.setattr(sheet_runner, "MAX_RESULT_BYTES", 260_000)
    grid = sheet_runner.run("grid", tmp_path / "x.xlsx")
    assert grid[199][4]["v"].startswith("日本語") and len(grid) == 200


def test_a_large_japanese_workbook_still_opens(tmp_path):
    """200,000 cells of 60 characters: 72 MB as escaped JSON, past the cap."""
    rng = random.Random(1)
    wb = Workbook(write_only=True)
    ws = wb.create_sheet("表")
    for _ in range(4000):
        ws.append(["".join(chr(0x3042 + rng.randrange(80)) for _ in range(60)) for _c in range(50)])
    wb.save(tmp_path / "x.xlsx")
    model = documents._read_workbook_model(tmp_path / "x.xlsx")
    assert len(model["workbook"]["sheets"]["s0"]["cellData"]) == 4000


# ── turns ────────────────────────────────────────────────────────────────


def _request(device: str, address: str = "10.0.0.5"):
    return SimpleNamespace(client=SimpleNamespace(host=address), headers={"X-Device-Id": device},
                           query_params={}, cookies={})


async def _hold(request, gate: asyncio.Event, ran: list, name: str) -> None:
    async with sheet_queue.turn(request):
        ran.append(name)
        await gate.wait()


async def test_a_device_has_one_job_running_and_one_waiting():
    gate, ran = asyncio.Event(), []
    a, b = _request("tablet-aaa"), _request("phone-bbbb")
    jobs = [asyncio.create_task(_hold(a, gate, ran, "a1")), asyncio.create_task(_hold(a, gate, ran, "a2"))]
    await until(lambda: ran and sheet_queue._running.total == 2, "a1 to run and a2 to queue")
    assert ran == ["a1"]                       # the second waits its turn
    with pytest.raises(HTTPException) as e:
        async with sheet_queue.turn(a):
            pass
    assert e.value.status_code == 429 and e.value.detail == sheet_queue.BUSY
    jobs.append(asyncio.create_task(_hold(b, gate, ran, "b1")))
    await until(lambda: "b1" in ran, "the other device's turn")
    assert ran == ["a1", "b1"]                 # another device isn't behind a2
    gate.set()
    await asyncio.gather(*jobs)
    assert ran == ["a1", "b1", "a2"] and not sheet_queue._running.jobs and not sheet_queue._turns


async def test_new_device_ids_do_not_get_past_the_address_and_the_total():
    gate, ran = asyncio.Event(), []
    jobs = [asyncio.create_task(_hold(_request(f"made-up-{i}"), gate, ran, str(i)))
            for i in range(sheet_queue.PER_ADDRESS)]
    await asyncio.sleep(0.01)
    with pytest.raises(HTTPException):
        async with sheet_queue.turn(_request("made-up-more")):
            pass
    jobs += [asyncio.create_task(_hold(_request(f"other-{i}", f"10.0.1.{i}"), gate, ran, "x"))
             for i in range(sheet_queue.TOTAL - sheet_queue.PER_ADDRESS)]
    await asyncio.sleep(0.01)
    with pytest.raises(HTTPException):
        async with sheet_queue.turn(_request("one-too-many", "10.0.2.1")):
            pass
    gate.set()
    await asyncio.gather(*jobs)
    assert not sheet_queue._running.jobs and sheet_queue._running.total == 0


@pytest.mark.parametrize("name", ["read_sheet", "write_sheet", "read_workbook", "write_workbook",
                                  "export_sheet"])
def test_every_sheet_route_takes_a_turn(name):
    import inspect

    assert "sheet_queue.turn(request" in inspect.getsource(getattr(documents, name))


# ── an upload that never ends ────────────────────────────────────────────


def _stalled(device: str, address: str = "10.0.0.5"):
    request = _request(device, address)

    async def body() -> bytes:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    request.body = body
    return request


def _sent(device: str, raw: bytes, address: str = "10.0.0.5"):
    request = _request(device, address)

    async def body() -> bytes:
        return raw

    request.body = body
    return request


async def _stall(request) -> int:
    try:
        async with sheet_queue.upload(request):
            raise AssertionError("the body never arrives")
    except HTTPException as e:
        return e.status_code


async def test_a_stalled_upload_holds_no_turn_and_gives_up(monkeypatch):
    monkeypatch.setattr(sheet_queue, "UPLOAD_TIMEOUT_SEC", 0.3)
    stalls = [asyncio.create_task(_stall(_stalled(f"dev-{a}-{i}", f"10.0.0.{a}")))
              for a in (1, 2) for i in range(sheet_queue.PER_ADDRESS)]
    await asyncio.sleep(0.02)
    # Every upload place is taken, and not one turn: anyone can still open.
    assert sheet_queue._uploading.total == sheet_queue.TOTAL and sheet_queue._running.total == 0
    for device in ("dev-1-0", "tablet-aaa"):
        async with sheet_queue.turn(_request(device, "10.0.0.1")):
            pass
    assert await asyncio.gather(*stalls) == [408] * sheet_queue.TOTAL
    assert not sheet_queue._uploading.jobs and sheet_queue._uploading.total == 0
    async with sheet_queue.upload(_sent("dev-1-0", b"{}")) as raw:
        assert raw == b"{}"
    assert "Nothing was changed, and your edits are still open" in sheet_queue.STALLED


def test_the_route_reads_the_body_before_it_takes_a_turn():
    import inspect

    source = inspect.getsource(documents.write_workbook)
    assert "request.body()" not in source
    assert source.index("sheet_queue.upload(") < source.index("sheet_queue.turn(") < source.index(
        "_parse_workbook_put")


async def test_the_bodys_device_id_counts_when_the_request_names_none():
    raw = b'{"workbook": {"x": "\\"device_id\\": \\"not-this\\""}, "device_id":"phone-bbbb"}'
    assert sheet_queue.body_device_id(raw) == "phone-bbbb"
    assert sheet_queue.body_device_id(b'{"device_id": null}') is None
    async with sheet_queue.turn(_request(""), "phone-bbbb"):
        assert ("device", "phone-bbbb") in sheet_queue._running.jobs
    async with sheet_queue.turn(_request("header-id"), "phone-bbbb"):
        assert ("device", "header-id") in sheet_queue._running.jobs


async def test_a_caller_that_does_not_retry_waits_for_a_place():
    gate, ran = asyncio.Event(), []
    a = _request("tablet-aaa")
    jobs = [asyncio.create_task(_hold(a, gate, ran, str(i))) for i in range(sheet_queue.PER_DEVICE)]
    await asyncio.sleep(0.01)
    asyncio.get_running_loop().call_later(0.3, gate.set)
    async with sheet_queue.turn(a, wait=5.0):
        ran.append("third")
    await asyncio.gather(*jobs)
    assert ran[-1] == "third" and not sheet_queue._running.jobs


# ── what the disk refuses, and a file that is gone ───────────────────────


@pytest.mark.parametrize("number, status, words", [
    (errno.EACCES, 423, "read-only"), (errno.EROFS, 423, "read-only"), (errno.ENOSPC, 507, "disk is full"),
])
@pytest.mark.parametrize("save", ["workbook", "grid"])
def test_a_save_the_disk_refuses_says_so(tmp_path, monkeypatch, number, status, words, save):
    path = tmp_path / "x.csv"
    path.write_text("mine\n")

    def refuse(_a, _b):
        raise OSError(number, os.strerror(number))

    monkeypatch.setattr(os, "replace", refuse)
    with pytest.raises(HTTPException) as e:
        if save == "grid":
            documents._write_sheet_grid(path, [[documents.SheetCell(v="z")]])
        else:
            documents._write_workbook_file(path, _snapshot("z"), None, True)
    assert e.value.status_code == status and words in e.value.detail
    assert "Nothing was changed" in e.value.detail and len(e.value.detail) <= 120
    assert path.read_text() == "mine\n" and [p.name for p in tmp_path.iterdir()] == ["x.csv"]


def test_the_workers_disk_refusal_says_so_too(tmp_path, monkeypatch):
    path = _workbook(tmp_path / "x.xlsx")
    _answer(monkeypatch, _result({"os_error": [errno.EACCES, "Permission denied"]}))
    with pytest.raises(HTTPException) as e:
        documents._write_sheet_grid(path, [])
    assert e.value.status_code == 423


@pytest.mark.parametrize("name", ["x.xlsx", "x.csv"])
def test_a_file_deleted_during_a_save_is_said_to_be_gone(tmp_path, monkeypatch, name):
    path = tmp_path / name
    _workbook(path) if name.endswith("xlsx") else path.write_text("mine\n")
    version = documents._sheet_version(path)
    if name.endswith("xlsx"):
        real = sheet_runner.run
        monkeypatch.setattr(sheet_runner, "run", lambda *a, **k: path.unlink() or real(*a, **k))
    else:
        real_rows = documents.sheet_workbook.csv_rows
        monkeypatch.setattr(documents.sheet_workbook, "csv_rows",
                            lambda s: path.unlink() or real_rows(s))
    with pytest.raises(HTTPException) as e:
        documents._write_workbook_file(path, _snapshot("edited"), version, False)
    assert e.value.status_code == 409 and e.value.detail["gone"] is True
    # Phones have no Keep mine button: the server names none.
    assert "moved or deleted" in e.value.detail["message"] and not list(tmp_path.iterdir())
    assert "Keep mine" not in e.value.detail["message"]
    monkeypatch.undo()
    documents._write_workbook_file(path, _snapshot("edited"), version, True)   # "Keep mine"
    assert path.exists()


def test_the_editor_cannot_throw_away_the_only_copy():
    source = (Path(__file__).resolve().parents[2] / "web" / "static" / "sheet_editor.jsx").read_text(
        encoding="utf-8")
    reload_theirs = source[source.index("const reloadTheirs"):source.index("const keepMine")]
    assert reload_theirs.index("if (!there)") < reload_theirs.index("setReloadKey")
    assert "!meta.gone && <Button onClick={reloadTheirs}>" in source
    assert "addEventListener('beforeunload'" in source and "saveState === 'dirty' || busyRef.current" in source
    assert "e.status === 429 || e.status === 408" in source


# ── leftovers, and the worker's note ─────────────────────────────────────


def test_a_stopped_saves_old_temporary_file_is_cleared_at_the_next_save(tmp_path):
    path = tmp_path / "x[1].csv"
    path.write_text("mine\n")
    old, fresh = tmp_path / ".x[1].csv.saving-11", tmp_path / ".x[1].csv.saving-12"
    for left in (old, fresh):
        left.write_text("half")
    then = os.stat(old).st_mtime - 200
    os.utime(old, (then, then))
    documents._write_csv_grid(path, [[documents.SheetCell(v="z")]])
    assert not old.exists() and fresh.exists()


def test_a_refused_swap_takes_its_note_back(tmp_path):
    path = tmp_path / "x.csv"
    path.write_text("mine\n")
    notes = []
    with pytest.raises(HTTPException):
        documents._replace_atomically(path, lambda p: p.write_text("new\n"), expect="not-this",
                                      report=lambda tmp, version: notes.append(tmp))
    assert len(notes) == 2 and notes[-1] is None


@pytest.mark.parametrize("module", ["domovoi/doc_extract/runner.py", "domovoi/printing/render.py",
                                    "web/backend/sheet_runner.py"])
def test_every_openpyxl_worker_starts_with_one_blas_thread(module):
    source = (Path(__file__).resolve().parents[2] / module).read_text(encoding="utf-8")
    assert "OPENBLAS_NUM_THREADS" in source and "NUMEXPR_NUM_THREADS" in source
