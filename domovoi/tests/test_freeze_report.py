"""The freeze details (domovoi/freeze_report.py, ``/v1/admin/health/freezes``
and ``/api/health/freezes``): what is read out of the watchdog's own files,
what never leaves them, who may ask, and the house check's window."""

from __future__ import annotations

import faulthandler
import json
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from domovoi import freeze_report, house_check, loop_watchdog
from domovoi.house_check import OK, WARN
from domovoi.tests.auth_testkit import COOKIE, HEADER, bearer, install_fake_db, web_client

ADMIN_TOKEN = "admin-token"
DEVICE_TOKEN = "device-token"


def _iso(seconds_ago: float, now: float | None = None) -> str:
    t = (time.time() if now is None else now) - seconds_ago
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds")


def _entry(at: str, reason: str, loop_stack: str = "", extra: str = "") -> str:
    return (f"===== {at} =====\n01:53:00 ERROR domovoi.loop_watchdog: {reason}; exiting with status 70 so the "
            "service manager starts the core again. Every thread's stack follows.\n"
            f"  pid 1, up 5 s\n{extra}--- thread MainThread [1] (the event loop)\n{loop_stack}"
            "--- thread other [2]\n  File \"/opt/x/domovoi/other.py\", line 9, in elsewhere\n    pass\n"
            f"--- end of the loop watchdog report ({reason})\n")


def test_a_real_report_is_read_back(tmp_path: Path) -> None:
    """The watchdog's own format, written by the watchdog itself."""
    log, last = tmp_path / "core-watchdog.log", tmp_path / "core-watchdog-last.json"
    wd = loop_watchdog.LoopWatchdog(loop_watchdog.Limits(), report_file=log, last_file=last)
    wd._loop_thread = threading.get_ident()
    reason = "the event loop has not run for 35 s"
    wd._retain(wd.report(reason))
    wd._note_last(reason)
    doc = freeze_report.payload(report=log, last=last)
    assert doc["total"] == 1 and doc["week_count"] == 1
    one = doc["freezes"][0]
    assert (one["kind"], one["seconds"]) == ("frozen", 35)
    assert one["title"] == "Domovoi stopped responding for 35 seconds and restarted itself."
    assert one["stack_of"] == "the part of Domovoi that froze"
    # The innermost frame first: report() itself, called by this test.
    assert " in report" in one["stack"][0]["where"]
    assert any("test_a_real_report_is_read_back" in f["where"] for f in one["stack"])
    assert any(m.startswith("thread pools:") for m in one["machine"])


def test_a_restart_held_for_a_stalled_disk_says_so(tmp_path: Path) -> None:
    log = tmp_path / "core-watchdog.log"
    held = ("the event loop has not run for 180 s "
            "(waited 150 s for a stalled disk before restarting)")
    log.write_text(_entry(_iso(600), "the event loop has not run for 31 s") + _entry(_iso(60), held),
                   encoding="utf-8")
    new, old = freeze_report.payload(report=log, last=tmp_path / "none.json")["freezes"]
    assert (new["kind"], new["seconds"], new["waited_sec"]) == ("frozen", 180, 150)
    assert new["title"] == ("Domovoi stopped responding for 180 seconds and restarted itself. "
                            "It waited 150 seconds for a stalled disk before restarting.")
    assert old["waited_sec"] is None and "stalled disk" not in old["title"]


def test_older_freezes_come_from_the_log_and_both_copies(tmp_path: Path) -> None:
    now = time.time()
    log, last = tmp_path / "core-watchdog.log", tmp_path / "core-watchdog-last.json"
    (tmp_path / "core-watchdog.log.1").write_text(
        _entry(_iso(10 * 86400, now), "the event loop has not run for 31 s"), encoding="utf-8")
    log.write_text(_entry(_iso(2 * 86400, now), "the event loop has not run for 40 s")
                   + _entry(_iso(3600, now), "3 database probes in a row got no answer within 10 s"),
                   encoding="utf-8")
    last.write_text(json.dumps({"at": _iso(3599, now), "reason": "3 database probes in a row got no answer "
                                "within 10 s", "pid": 4, "log": str(log)}), encoding="utf-8")
    doc = freeze_report.payload(report=log, last=last, now=now)
    assert [f["kind"] for f in doc["freezes"]] == ["database", "frozen", "frozen"]   # newest first
    assert doc["week_count"] == 2 and doc["total"] == 3


def test_a_restart_only_the_note_knows_is_listed(tmp_path: Path) -> None:
    """The dashboard ending a dead core writes the note, not the log."""
    last = tmp_path / "core-watchdog-last.json"
    last.write_text(json.dumps({"at": _iso(60), "reason": "the dashboard restarted the core: it gave no "
                                "answer at all for 90 s"}), encoding="utf-8")
    doc = freeze_report.payload(report=tmp_path / "none.log", last=last)
    assert doc["total"] == 1 and doc["freezes"][0]["kind"] == "dashboard"
    assert doc["freezes"][0]["stack"] == []
    assert doc["freezes"][0]["title"] == "Domovoi didn't answer for 90 seconds, so the dashboard restarted it."


def test_a_faulthandler_dump_counts_and_a_requested_one_does_not(tmp_path: Path) -> None:
    log = tmp_path / "core-watchdog.log"
    dump = tmp_path / "fault.log"
    with open(dump, "w", encoding="utf-8") as f:
        faulthandler.dump_traceback(file=f, all_threads=False)
    stacks = dump.read_text(encoding="utf-8")
    log.write_text(f"===== {_iso(500)} (faulthandler: a stack dump on request (SIGUSR1)) =====\n{stacks}"
                   f"===== {_iso(100)} (faulthandler: the event loop stayed frozen past the backstop, so "
                   f"faulthandler ended the core (its watchdog thread could not run)) =====\n"
                   f"Timeout (0:01:00)!\n{stacks}", encoding="utf-8")
    doc = freeze_report.payload(report=log, last=tmp_path / "none.json")
    assert doc["total"] == 1
    one = doc["freezes"][0]
    assert one["kind"] == "frozen" and one["stack_of"] == "Domovoi's main thread"
    assert "test_a_faulthandler_dump_counts" in one["stack"][0]["where"]


@pytest.mark.parametrize("log_text,note_text", [
    (None, None),
    ("", ""),
    ("\x00\x01garbage\n===== not a time =====\n", "{not json"),
    ("===== 9999-99-99T99:99:99 =====\nx\n", "[1, 2]"),
    ("===== 2026-01-01T00:00:00+00:00 =====\n", '{"at": 5}'),
    (None, "[" * 50000),
], ids=["none", "empty", "garbage", "bad-note", "wrong-types", "deep-json"])
def test_missing_and_garbled_files_never_raise(tmp_path: Path, log_text, note_text) -> None:
    log, last = tmp_path / "core-watchdog.log", tmp_path / "core-watchdog-last.json"
    if log_text is not None:
        log.write_text(log_text, encoding="utf-8")
    if note_text is not None:
        last.write_text(note_text, encoding="utf-8")
    doc = freeze_report.payload(report=log, last=last)
    assert doc["total"] == len(doc["freezes"]) <= 1


def test_a_huge_log_is_read_from_its_end_and_capped(tmp_path: Path) -> None:
    log = tmp_path / "core-watchdog.log"
    frames = "".join(f'  File "/a/domovoi/m.py", line {i}, in f{i}\n    x = {i}\n' for i in range(200))
    log.write_text("x" * (freeze_report.MAX_READ_BYTES + 100) + "\n"
                   + "".join(_entry(_iso(86400 * 30 - i * 600), "the event loop has not run for 30 s", frames)
                             for i in range(30)), encoding="utf-8")
    doc = freeze_report.payload(report=log, last=tmp_path / "none.json")
    assert doc["total"] == 30 and len(doc["freezes"]) == freeze_report.MAX_EVENTS
    assert len(doc["freezes"][0]["stack"]) == freeze_report.MAX_FRAMES


@pytest.mark.parametrize("path", [
    "/home/alice/domovoi/domovoi/main.py",
    "/home/alice/.domovoi/plugins/radio/radio/core.py",
    "/home/alice/.venv/lib/python3.12/site-packages/httpx/_client.py",
    "/usr/lib/python3.12/asyncio/base_events.py",
    "C:\\Users\\alice\\code\\thing.py",
    "/Users/alice/Library/x/y.py",
])
def test_a_stack_path_never_carries_the_account(path: str) -> None:
    shown = freeze_report.short_path(path)
    assert "alice" not in shown and shown.endswith(".py") and not shown.startswith("/")


def test_nothing_private_in_the_answer(tmp_path: Path) -> None:
    log, last = tmp_path / "core-watchdog.log", tmp_path / "core-watchdog-last.json"
    stack = ('  File "/home/alice/domovoi/web/x.py", line 3, in go\n'
             '    open("/home/alice/secret.txt?token=SEKRET123", "C:\\\\Users\\\\alice\\\\a")\n'
             "  a stray line naming /home/alice/private\n")
    log.write_text(_entry(_iso(10), "the event loop has not run for 35 s at /root/.ssh and /home/alice/x",
                          stack, extra="  io pressure: some avg10=1.00\n"), encoding="utf-8")
    last.write_text(json.dumps({"at": _iso(9), "reason": "r /home/alice", "log": "/home/alice/.domovoi/logs/x"}),
                    encoding="utf-8")
    body = json.dumps(freeze_report.payload(report=log, last=last))
    for bad in ("alice", "SEKRET123", "/root", "stray line", ".domovoi/logs", "other.py"):
        assert bad not in body, bad
    assert "web/x.py:3" in body or "x.py:3" in body


# ─── Who may ask ──────────────────────────────────────────────────────────


def _core() -> AsyncClient:
    from domovoi.main import app as core_app

    return AsyncClient(transport=ASGITransport(app=core_app, raise_app_exceptions=False), base_url="http://test")


@pytest.mark.asyncio
async def test_the_core_route_is_an_admin_s_sign_in_only(monkeypatch) -> None:
    state = install_fake_db(monkeypatch, admin=True, sessions={ADMIN_TOKEN}, device_token=DEVICE_TOKEN)
    monkeypatch.setattr(freeze_report, "payload", lambda: {"week_count": 0, "total": 0, "freezes": []})
    async with _core() as c:
        path = "/v1/admin/health/freezes"
        assert (await c.get(path)).status_code == 401
        assert (await c.get(path, headers={HEADER: DEVICE_TOKEN})).status_code == 401
        c.cookies.set(COOKIE, ADMIN_TOKEN)
        assert (await c.get(path)).status_code == 403
        c.cookies.clear()
        r = await c.get(path, headers=bearer(ADMIN_TOKEN))
        assert r.status_code == 200 and r.json()["total"] == 0
        state.admin = False
        assert (await c.get(path)).status_code == 501


@pytest.mark.asyncio
async def test_the_web_route_is_gated_too_and_forwards_the_credential(monkeypatch) -> None:
    from web.backend.api import freezes as api

    calls: list[tuple[str, dict[str, Any]]] = []

    async def fake_core(path, timeout=10.0, headers=None):
        calls.append((path, dict(headers or {})))
        return 200, {"week_count": 0, "total": 0, "freezes": []}

    monkeypatch.setattr(api, "get_admin", fake_core)
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN_TOKEN}, device_token=DEVICE_TOKEN)
    async with web_client() as client:
        for headers in ({}, {HEADER: DEVICE_TOKEN}):
            assert (await client.get("/api/health/freezes", headers=headers)).status_code == 401
        assert calls == []
        r = await client.get("/api/health/freezes", headers=bearer(ADMIN_TOKEN))
    assert r.status_code == 200 and r.json()["freezes"] == []
    assert calls[0][0] == "/v1/admin/health/freezes"
    assert calls[0][1]["Authorization"] == f"Bearer {ADMIN_TOKEN}"


# ─── The warning: a day, or a repeat ──────────────────────────────────────


def _house(monkeypatch, tmp_path: Path, ages: list[float], now: float) -> None:
    async def db_ok() -> bool:
        return True

    log, last = tmp_path / "core-watchdog.log", tmp_path / "core-watchdog-last.json"
    log.write_text("".join(_entry(_iso(a, now), "the event loop has not run for 35 s")
                           for a in sorted(ages, reverse=True)), encoding="utf-8")
    last.write_text(json.dumps({"at": _iso(min(ages), now), "reason": "the event loop has not run for 35 s"}),
                    encoding="utf-8")
    monkeypatch.setattr(house_check, "_db_answers", db_ok)
    monkeypatch.setattr(loop_watchdog, "report_path", lambda: log)
    monkeypatch.setattr(loop_watchdog, "last_stall_path", lambda: last)


@pytest.mark.asyncio
async def test_after_a_day_the_warning_clears_and_the_time_stays(monkeypatch, tmp_path) -> None:
    now = time.time()
    _house(monkeypatch, tmp_path, [timedelta(days=3).total_seconds()], now)
    c = await house_check.check_server(admin=True, now=now)
    assert c.tone == OK and c.text == "running normally \u00b7 last freeze: three days ago"
    assert c.problem is None


@pytest.mark.asyncio
async def test_three_in_a_week_still_warn_and_only_an_admin_gets_the_link(monkeypatch, tmp_path) -> None:
    now = time.time()
    _house(monkeypatch, tmp_path, [2 * 86400, 3 * 86400, 4 * 86400], now)
    admin = await house_check.check_server(admin=True, now=now)
    assert admin.tone == WARN
    assert admin.problem == "Domovoi froze and restarted itself three times this week"
    assert admin.public()["fix"] == "#settings/health/freezes" and admin.public()["fix_label"] == "details"
    member = await house_check.check_server(admin=False, now=now)
    assert "fix" not in member.public() and "has not run" not in member.text
