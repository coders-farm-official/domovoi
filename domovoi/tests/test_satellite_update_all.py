"""Upgrade all satellites (domovoi/satellite_update_all.py).

The owner, 2026-12-25: "If they choose yes, we need to be sure to update
core/house then the sats." Pinned here: no satellite is asked to upgrade
before the house is healthy on the new version, and none at all after an
update that failed or rolled back. Also: one satellite at a time, the busy
ones wait, one run at a time, and a failure doesn't end it (two in a row
do).

Fakes throughout; the two ``requires_db`` tests run the real SQL.
"""

from __future__ import annotations

import asyncio
import copy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from domovoi import git_version, self_restart
from domovoi import satellite_update_all as ua
from domovoi import satellite_upgrades as su
from domovoi.tests.conftest import requires_db

NEW = "new1234"
OLD = "old1234"
TARGET = "a" * 40


class _Sat:
    """A live satellite session, as much of one as the run looks at."""

    def __init__(self, sid: str, *, room: str | None = None, code_sync: bool = True) -> None:
        self.satellite_id = sid
        self.room_id = room or sid
        self.abilities = SimpleNamespace(allows=lambda a: code_sync if a == "code_sync" else True)
        self.block: str | None = None
        self.conversational_mode = False
        self.music_started: list[str] = []

    def announce_block(self):
        return (self.block, True) if self.block else None

    async def start_music(self, url: str) -> None:
        self.music_started.append(url)


class _House:
    """The core around the run: satellites, their versions, and an upgrade
    that answers the way each satellite is told to (``comes_back``)."""

    def __init__(self, *sats: str) -> None:
        self.state = SimpleNamespace(
            satellite_synced_sha={}, satellite_upgrades={}, active_sessions={},
            resumable_music={}, music_paused_by_person=set())
        self.app = SimpleNamespace(state=self.state)
        self.rows: list[dict] = []
        self.live: dict[str, _Sat] = {}
        self.asked: list[str] = []
        self.most_at_once = 0
        self.comes_back: dict[str, str] = {}    # done (default) | rolled_back | silent | refused | frozen
        self.sha: str | None = NEW
        self.stored: dict = {}
        for sid in sats:
            self.add(sid)

    def add(self, sid: str, *, version: str | None = OLD, connected: bool = True,
            code_sync: bool = True, seen: bool = True) -> "_Sat | None":
        self.rows.append({"satellite_id": sid, "room_id": sid, "name": None,
                          "room_name": sid.title(), "board": None, "seen": seen})
        if not connected:
            return None
        sat = self.live[sid] = _Sat(sid, code_sync=code_sync)
        self.state.active_sessions[sid] = sat
        if version is not None:
            self.state.satellite_synced_sha[sid] = version
        return sat

    async def upgrade(self, sid: str, expect: str | None = None) -> dict:
        if expect is not None and expect != self.sha:
            raise HTTPException(status_code=409, detail="the house is being updated")
        how = self.comes_back.get(sid, "done")
        if how == "frozen":
            raise HTTPException(status_code=423, detail="frozen")
        if how == "refused":
            raise HTTPException(status_code=502, detail="couldn't reach the room device")
        self.asked.append(sid)
        table = self.state.satellite_upgrades
        running = [k for k in table if su.running(table, k, _now())]
        self.most_at_once = max(self.most_at_once, len(running) + 1)
        su.start(table, sid, expected_sha=self.sha, from_sha=OLD, now=_now(),
                 window=0.05 if how == "silent" else 60.0)
        if how != "silent":
            loop = asyncio.get_running_loop()

            def back() -> None:
                version = self.sha if how == "done" else OLD
                self.state.satellite_synced_sha[sid] = version
                su.on_hello(table, sid, version, _now())

            loop.call_later(0.01, back)
        return {"requested": True}

    def manager(self) -> ua.UpdateAll:
        m = ua.UpdateAll(self.app, upgrade=self.upgrade, live=self.live.get)

        async def house_sha(cached=False):
            return self.sha

        async def rows():
            return list(self.rows)

        async def load():
            return self.stored

        async def save(value):
            self.stored = value

        async def pulled():
            return TARGET

        m.house_sha, m.load_rows, m.load, m.save, m.pulled_target = house_sha, rows, load, save, pulled
        async def yes():
            return True

        async def nothing():
            return None

        async def no_host_part(since):
            return None

        m.git_answers, m.holdoff, m.host_half = yes, nothing, no_host_part
        m.hiccup_sec = 0.001
        m.is_newer = lambda have, server: have == "newer99"
        m.update_failed_since = lambda at: False
        m.stable_sec = 0.02
        m.poll_sec = 0.005
        m.settle_wait_sec = 0.02
        m.retry_wait_sec = 0.1
        m.offline_wait_sec = 0.05
        m.reconnect_wait_sec = 0.05
        m.house_wait_sec = 5
        return m


def _now() -> float:
    import time

    return time.time()


async def _finish(m: ua.UpdateAll) -> dict:
    await asyncio.wait_for(m._task, 5)
    return (await m._read())["run"]


def _results(run: dict) -> dict[str, tuple[str, str | None]]:
    return {i["satellite_id"]: (i["state"], i["reason"]) for i in run["items"]}


# ─── a run ────────────────────────────────────────────────────────────────


async def test_every_satellite_that_is_behind_one_at_a_time() -> None:
    house = _House("kitchen", "office", "den")
    house.add("hall", version=NEW)                       # current
    house.add("attic", connected=False)                  # offline
    house.add("lab", version="newer99")                  # newer than the house
    house.add("phone", code_sync=False)                  # updates from its store
    house.add("spare", connected=False, seen=False)      # never set up
    m = house.manager()
    await m.start()
    run = await _finish(m)
    assert house.asked == ["kitchen", "office", "den"]
    assert house.most_at_once == 1
    assert run["state"] == "done" and run["stop_reason"] is None
    assert _results(run) == {
        "kitchen": ("done", None), "office": ("done", None), "den": ("done", None),
        "attic": ("skipped", "offline"), "lab": ("skipped", "newer"),
    }
    assert house.stored["run"] is run


async def test_nothing_behind_is_refused_and_so_is_an_empty_house() -> None:
    house = _House()
    house.add("hall", version=NEW)
    house.add("attic", connected=False)
    with pytest.raises(ua.Refused, match="no connected satellite"):
        await house.manager().start()
    with pytest.raises(ua.Refused):
        await _House().manager().start()
    assert house.asked == []


async def test_two_admins_pressing_make_one_run() -> None:
    house = _House("kitchen", "office")
    m = house.manager()
    first, second = await asyncio.gather(m.start(), m.start(), return_exceptions=True)
    assert isinstance(second, ua.Refused) and "already" in str(second)
    assert first["state"] == "running"
    await _finish(m)
    assert house.asked == ["kitchen", "office"]


async def test_a_house_that_is_not_settled_upgrades_nothing() -> None:
    house = _House("kitchen")
    house.sha = None
    with pytest.raises(ua.Refused, match="house first"):
        await house.manager().start()
    assert house.asked == []


async def test_the_house_changing_mid_run_stops_it() -> None:
    house = _House("kitchen", "office")
    m = house.manager()
    real = house.upgrade

    async def upgrade(sid, expect=None):
        out = await real(sid)
        asyncio.get_running_loop().call_later(0.02, lambda: setattr(house, "sha", None))
        return out

    m._upgrade = upgrade
    m.poll_sec = 0.05
    await m.start()
    run = await _finish(m)
    assert house.asked == ["kitchen"]
    assert run["state"] == "stopped" and run["stop_reason"] == "house_changed"
    assert _results(run)["office"] == ("skipped", "house_changed")


@pytest.mark.parametrize("busy", ["in_call", "capturing", "responding", "recording"])
async def test_a_busy_one_waits_and_is_tried_after_the_others(busy) -> None:
    house = _House("kitchen", "office")
    house.live["kitchen"].block = busy
    m = house.manager()
    m.retry_wait_sec = 3
    await m.start()
    while house.asked != ["office"]:
        await asyncio.sleep(0.005)
    await asyncio.sleep(0.03)
    assert house.asked == ["office"]
    house.live["kitchen"].block = None
    run = await _finish(m)
    assert house.asked == ["office", "kitchen"]
    assert _results(run)["kitchen"] == ("done", None)


async def test_one_that_stays_busy_is_skipped_with_the_reason() -> None:
    house = _House("kitchen", "office")
    house.live["kitchen"].block = "in_call"
    m = house.manager()
    await m.start()
    run = await _finish(m)
    assert house.asked == ["office"]
    assert _results(run)["kitchen"] == ("skipped", "busy_in_call")
    assert run["state"] == "done"


def test_what_counts_as_busy() -> None:
    sat = _Sat("kitchen")
    app = SimpleNamespace(state=SimpleNamespace())
    assert ua.busy_reason(app, sat) is None
    sat.conversational_mode = True
    assert ua.busy_reason(app, sat) == "chat"
    sat.conversational_mode = False
    app.state.calls_ringing = {"kitchen": "c1"}
    assert ua.busy_reason(app, sat) == "in_call"
    app.state.calls_ringing = {}
    app.state.support_sessions = SimpleNamespace(open_on=lambda *s: True)
    assert ua.busy_reason(app, sat) == "support"
    app.state.support_sessions = None
    app.state.room_playout = SimpleNamespace(calibration=SimpleNamespace(_running={"kitchen"}))
    assert ua.busy_reason(app, sat) == "tuning"


@pytest.mark.parametrize(("how", "reason"), [
    ("rolled_back", "rolled_back"), ("silent", "not_back"), ("refused", "refused"),
])
async def test_one_that_fails_is_named_and_the_others_go_on(how, reason) -> None:
    house = _House("kitchen", "office")
    house.comes_back["kitchen"] = how
    m = house.manager()
    await m.start()
    run = await _finish(m)
    assert _results(run) == {"kitchen": ("failed", reason), "office": ("done", None)}
    assert run["state"] == "done"


async def test_two_in_a_row_that_fail_leave_the_rest_alone() -> None:
    house = _House("kitchen", "office", "den")
    house.comes_back.update(kitchen="rolled_back", office="rolled_back")
    m = house.manager()
    await m.start()
    run = await _finish(m)
    assert house.asked == ["kitchen", "office"]
    assert run["stop_reason"] == "stopped_after_failures"
    assert _results(run)["den"] == ("skipped", "stopped_after_failures")


async def test_the_container_guard_stops_the_run() -> None:
    house = _House("kitchen", "office")
    house.comes_back["kitchen"] = "frozen"
    m = house.manager()
    await m.start()
    run = await _finish(m)
    assert house.asked == [] and run["stop_reason"] == "frozen"


async def test_music_playing_in_the_room_is_started_again() -> None:
    house = _House("kitchen", "office")
    house.state.resumable_music = {"kitchen": "http://house/kitchen", "office": "http://house/office"}
    house.state.music_paused_by_person = {"office"}
    m = house.manager()
    await m.start()
    await _finish(m)
    assert house.live["kitchen"].music_started == ["http://house/kitchen"]
    assert house.live["office"].music_started == []


# ─── after a house update: the house first ────────────────────────────────


async def test_the_choice_is_the_servers_own_target_and_can_be_withdrawn() -> None:
    house = _House("kitchen")
    m = house.manager()
    assert await m.remember(True) is True
    assert house.stored["pending"]["target"] == TARGET
    assert house.stored["pending"]["connected"] == ["kitchen"]
    assert (await m.status())["pending"] is True
    assert await m.remember(False) is False
    assert "pending" not in house.stored
    assert house.asked == []


async def test_nothing_to_wait_for_is_not_remembered(monkeypatch) -> None:
    monkeypatch.setattr(git_version, "boot_sha", lambda: NEW)

    async def current():
        return NEW

    monkeypatch.setattr(git_version, "current_sha", current)
    monkeypatch.setattr(git_version, "_full_sha", lambda rev: TARGET)
    with pytest.raises(ua.Refused):
        await ua.pulled_target()
    monkeypatch.setattr(git_version, "boot_sha", lambda: OLD)
    assert await ua.pulled_target() == TARGET


def _real_house(monkeypatch, *, boot=NEW, checkout=NEW, head=TARGET, mode="update",
                underway=False, last=None) -> dict:
    """The real ``house_sha`` / ``after_update_verdict`` over a scripted git
    and update unit; change the returned dict to move time on."""
    now = {"boot": boot, "checkout": checkout, "head": head, "underway": underway,
           "last": {"status": "ok", "to_sha": TARGET} if last is None else last}

    async def current():
        return now["checkout"]

    monkeypatch.setattr(git_version, "boot_sha", lambda: now["boot"])
    monkeypatch.setattr(git_version, "current_sha", current)
    monkeypatch.setattr(git_version, "_full_sha", lambda rev: now["head"])
    monkeypatch.setattr(git_version, "read_last_update", lambda: now["last"])
    monkeypatch.setattr(self_restart, "restart_mode", lambda: mode)
    monkeypatch.setattr(self_restart, "underway", lambda last=None, mode=None: now["underway"])
    return now


async def test_the_verdict_on_an_update(monkeypatch) -> None:
    now = _real_house(monkeypatch, underway=True)
    assert await ua.after_update_verdict(TARGET) == "wait"
    now["underway"] = False
    assert await ua.after_update_verdict(TARGET) == "go"
    now["last"] = {"status": "running", "to_sha": TARGET}
    assert await ua.after_update_verdict(TARGET) == "wait"
    for bad in ({"status": "rolled_back", "to_sha": TARGET}, {"status": "failed", "to_sha": TARGET},
                {"status": "ok", "to_sha": "b" * 40}, {}):
        now["last"] = bad
        assert await ua.after_update_verdict(TARGET) == "failed", bad
    now["last"] = {"status": "ok", "to_sha": TARGET}
    now["head"] = "b" * 40                      # rolled back to the old commit
    assert await ua.after_update_verdict(TARGET) == "failed"
    now["head"], now["boot"] = TARGET, OLD      # not restarted onto it
    assert await ua.after_update_verdict(TARGET) == "failed"


async def test_no_satellite_is_asked_before_the_house_is_healthy_on_the_new_version(monkeypatch) -> None:
    """The order, pinned: the update unit still running, then still checking
    its health, then "ok". Only after that does the first upgrade go."""
    house = _House("kitchen", "office")
    house.stored = {"pending": {"target": TARGET, "at": ua._now_iso(), "connected": ["kitchen"]}}
    now = _real_house(monkeypatch, underway=True, last={"status": "running", "to_sha": TARGET})
    m = house.manager()
    m.house_sha, m.verdict = ua.house_sha, ua.after_update_verdict
    task = asyncio.create_task(m.boot())
    await asyncio.sleep(0.05)
    assert house.asked == []
    now["underway"] = False                     # the unit's record still says running
    await asyncio.sleep(0.05)
    assert house.asked == []
    now["last"] = {"status": "ok", "to_sha": TARGET}
    await asyncio.wait_for(task, 5)
    assert house.asked == ["kitchen", "office"]
    assert "pending" not in house.stored        # used once
    assert house.stored["run"]["source"] == "after_update"
    await house.manager().boot()
    assert house.asked == ["kitchen", "office"]


@pytest.mark.parametrize("status", ["rolled_back", "failed"])
async def test_a_failed_or_rolled_back_update_upgrades_nothing(monkeypatch, status) -> None:
    house = _House("kitchen")
    house.stored = {"pending": {"target": TARGET, "at": ua._now_iso(), "connected": []}}
    _real_house(monkeypatch, boot=OLD, checkout=OLD, head="c" * 40,
                last={"status": status, "to_sha": TARGET})
    m = house.manager()
    m.house_sha, m.verdict = ua.house_sha, ua.after_update_verdict
    await asyncio.wait_for(m.boot(), 5)
    assert house.asked == []
    assert "pending" not in house.stored
    assert house.stored["run"]["stop_reason"] == "house_update_failed"


async def test_an_old_choice_is_dropped_unused() -> None:
    house = _House("kitchen")
    old = (datetime.now(timezone.utc) - timedelta(seconds=ua.PENDING_MAX_SEC + 60)).isoformat()
    house.stored = {"pending": {"target": TARGET, "at": old, "connected": []}}
    m = house.manager()
    await asyncio.wait_for(m.boot(), 5)
    assert house.asked == [] and house.stored["run"]["stop_reason"] == "expired"


async def test_pressing_the_button_uses_up_a_waiting_choice() -> None:
    house = _House("kitchen")
    m = house.manager()
    await m.remember(True)
    await m.start()
    await _finish(m)
    assert "pending" not in house.stored and house.asked == ["kitchen"]


async def test_an_unexpected_error_for_one_satellite_does_not_end_the_run() -> None:
    house = _House("kitchen", "office")
    m = house.manager()

    async def upgrade(sid, expect=None):
        if sid == "kitchen":
            raise RuntimeError("boom")
        return await house.upgrade(sid)

    m._upgrade = upgrade
    await m.start()
    run = await _finish(m)
    assert _results(run) == {"kitchen": ("failed", "refused"), "office": ("done", None)}


def test_only_a_commit_id_is_handed_to_git(monkeypatch) -> None:
    asked: list = []
    monkeypatch.setattr(git_version, "_ancestor", lambda a, b: bool(asked.append((a, b))) or True)
    assert ua._is_newer("--output=x", "abc1234") is False and asked == []
    assert ua._is_newer("def5678-dirty", "abc1234") is True
    assert asked == [("abc1234", "def5678")]


async def test_an_offline_one_is_listed_after_the_update_not_forgotten() -> None:
    house = _House()
    house.add("attic", connected=False)
    house.stored = {"pending": {"target": TARGET, "at": ua._now_iso(), "connected": ["attic"]}}
    m = house.manager()

    async def go(target):
        return "go"

    m.verdict = go
    await asyncio.wait_for(m.boot(), 5)
    assert _results(house.stored["run"]) == {"attic": ("skipped", "offline")}


# ─── a core restart in the middle ─────────────────────────────────────────


def _interrupted(sha: str) -> dict:
    item = lambda sid, state: {"satellite_id": sid, "name": None, "room_name": sid,  # noqa: E731
                               "state": state, "reason": None}
    return {"run": {"id": "r1", "state": "running", "stop_reason": None, "sha": sha,
                    "source": "button", "started_at": ua._now_iso(), "finished_at": None,
                    "items": [item("kitchen", "upgrading"), item("office", "waiting")]}}


async def test_a_restart_resumes_the_rest_on_the_same_version() -> None:
    house = _House("kitchen", "office")
    house.stored = _interrupted(NEW)
    await asyncio.wait_for(house.manager().boot(), 5)
    assert house.asked == ["office"]
    assert _results(house.stored["run"]) == {
        "kitchen": ("failed", "interrupted"), "office": ("done", None)}


async def test_a_restart_onto_another_version_stops_it() -> None:
    house = _House("kitchen", "office")
    house.stored = _interrupted(OLD)
    await asyncio.wait_for(house.manager().boot(), 5)
    assert house.asked == []
    assert house.stored["run"]["stop_reason"] == "house_changed"


# ─── the SQL ──────────────────────────────────────────────────────────────


@requires_db
async def test_the_state_round_trips_through_household_settings() -> None:
    before = await ua._db_load()
    try:
        await ua._db_save({"pending": {"target": TARGET}})
        assert await ua._db_load() == {"pending": {"target": TARGET}}
    finally:
        await ua._db_save(before or {})


@requires_db
async def test_the_satellite_list_leaves_phones_out() -> None:
    from sqlalchemy import text

    from domovoi.db.session import session_scope

    ids = ("ua-pi", "ua-phone")
    async with session_scope() as s:
        await s.execute(text(
            "INSERT INTO rooms (room_id, name) VALUES ('ua-room', 'Attic') ON CONFLICT DO NOTHING"))
        for sid, board in (("ua-pi", None), ("ua-phone", "android_room")):
            await s.execute(text(
                "INSERT INTO satellites (satellite_id, room_id, board) VALUES (:s, 'ua-room', :b) "
                "ON CONFLICT (satellite_id) DO UPDATE SET board = EXCLUDED.board"
            ), {"s": sid, "b": board})
    try:
        rows = [r for r in await ua._db_satellites() if r["satellite_id"] in ids]
        assert [r["satellite_id"] for r in rows] == ["ua-pi"]
        assert rows[0]["room_name"] == "Attic" and not rows[0]["seen"]
    finally:
        async with session_scope() as s:
            await s.execute(text("DELETE FROM satellites WHERE satellite_id IN ('ua-pi', 'ua-phone')"))
            await s.execute(text("DELETE FROM rooms WHERE room_id = 'ua-room'"))


def test_the_run_upgrades_through_the_single_room_buttons_own_function() -> None:
    from domovoi import main

    before = getattr(main.app.state, "satellite_update_all", None)
    main.app.state.satellite_update_all = None
    try:
        manager = main._update_all()
        assert manager._upgrade is main._request_satellite_upgrade
        assert manager._live is main._live_device
    finally:
        main.app.state.satellite_update_all = before


# ─── never a version the house isn't running ──────────────────────────────


async def test_a_pull_is_refused_while_a_satellite_is_mid_upgrade() -> None:
    house = _House("kitchen")
    house.comes_back["kitchen"] = "silent"
    m = house.manager()
    await m.start()
    while not house.asked:
        await asyncio.sleep(0.002)
    with pytest.raises(ua.Refused, match="being upgraded"):
        async with m.house_moving():
            raise AssertionError("moved")
    await _finish(m)
    async with m.house_moving():
        pass


async def test_nothing_is_asked_while_the_house_files_are_changing() -> None:
    house = _House("kitchen")
    m = house.manager()
    await m.start()                 # the change begins before it asks anyone
    async with m.house_moving():
        await asyncio.sleep(0.05)
        assert house.asked == []
    await _finish(m)
    assert house.asked == ["kitchen"]


async def test_an_update_pressed_while_a_room_settles_stops_before_it_is_asked() -> None:
    house = _House("kitchen")
    sat = house.live["kitchen"]
    sat.block = "followup"
    m = house.manager()
    m.settle_wait_sec = 1
    await m.start()
    await asyncio.sleep(0.03)
    house.sha, sat.block = "pulled9", None
    run = await _finish(m)
    assert house.asked == []
    assert run["stop_reason"] == "house_changed"
    assert _results(run)["kitchen"] == ("skipped", "house_changed")


async def test_the_upgrade_itself_refuses_another_version(monkeypatch) -> None:
    """The real function, for a pull the run didn't see (another process)."""
    from domovoi import main

    async def unfrozen(*a, **k):
        return None

    async def current():
        return "pulled9"

    monkeypatch.setattr(main.container_freeze, "require_unfrozen", unfrozen)
    monkeypatch.setattr(main.git_version, "current_sha", current)
    monkeypatch.setattr(main, "_live_device", lambda sid: _Sat(sid))
    monkeypatch.setattr(main, "_require_declared", lambda *a: None)
    monkeypatch.setattr(main.app.state, "active_sessions", {"kitchen": 1}, raising=False)
    with pytest.raises(HTTPException) as e:
        await main._request_satellite_upgrade("kitchen", expect=NEW)
    assert e.value.status_code == 409 and "being updated" in e.value.detail


@pytest.mark.parametrize("how", ["gone", "rolled_back"])
async def test_back_and_then_gone_is_not_upgraded_and_counts(how) -> None:
    house = _House("kitchen", "office", "den")
    m = house.manager()
    m.stable_sec = 0.1
    real = house.upgrade

    async def upgrade(sid, expect=None):
        out = await real(sid, expect)

        def die() -> None:
            if how == "gone":
                house.live.pop(sid)
            else:
                su.on_hello(house.state.satellite_upgrades, sid, OLD, _now())

        asyncio.get_running_loop().call_later(0.04, die)
        return out

    m._upgrade = upgrade
    await m.start()
    run = await _finish(m)
    assert house.asked == ["kitchen", "office"]
    assert run["stop_reason"] == "stopped_after_failures"
    assert _results(run)["kitchen"] == ("failed", "not_back" if how == "gone" else "rolled_back")


async def test_a_choice_goes_with_an_update_that_did_not_apply() -> None:
    house = _House("kitchen")
    m = house.manager()
    await m.remember(True)
    m.update_failed_since = lambda at: True
    status = await m.status()
    assert status["pending"] is False and status["run"]["stop_reason"] == "house_update_failed"
    assert "pending" not in house.stored and house.asked == []


def test_only_a_run_of_the_unit_since_the_choice_counts(monkeypatch) -> None:
    asked = ua._now_iso()
    last: dict = {}
    monkeypatch.setattr(self_restart, "restart_mode", lambda: "update")
    monkeypatch.setattr(git_version, "read_last_update", lambda: last)
    later = (datetime.now(timezone.utc) + timedelta(seconds=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    for status, started, failed in (("refused", later, True), ("aborted", later, True),
                                    ("rolled_back", later, True), ("ok", later, False),
                                    ("running", later, False), ("failed", "2020-01-01T00:00:00Z", False)):
        last.update(status=status, started_at=started)
        assert ua._update_failed_since(asked) is failed, (status, started)


async def test_a_resume_waits_for_the_update_unit_to_finish() -> None:
    house = _House("kitchen", "office")
    house.stored = _interrupted(NEW)
    house.sha = None
    m = house.manager()
    task = asyncio.create_task(m.boot())
    await asyncio.sleep(0.05)
    with pytest.raises(ua.Refused):
        await m.start()
    assert house.asked == []
    house.sha = NEW
    await asyncio.wait_for(task, 5)
    assert house.asked == ["office"]


async def test_a_withdrawal_that_is_not_saved_is_an_error() -> None:
    house = _House("kitchen")
    m = house.manager()
    await m.remember(True)

    async def broken(value):
        raise OSError("database away")

    m.save = broken
    with pytest.raises(OSError):
        await m.remember(False)


def test_a_stored_value_of_the_wrong_shape_is_left_out() -> None:
    assert ua._sound({"pending": "x", "run": {"items": [1]}}) == {}
    assert ua._sound(["x"]) == {}


def test_a_dirty_house_is_not_an_older_one(monkeypatch) -> None:
    monkeypatch.setattr(git_version, "_ancestor", lambda a, b: True)
    assert ua._is_newer("abc1234", "abc1234-dirty") is False


async def test_a_withdrawal_that_is_not_saved_leaves_the_choice_showing() -> None:
    house = _House("kitchen")
    m = house.manager()
    await m.remember(True)

    async def broken(value):
        raise OSError("database away")

    m.save = broken
    with pytest.raises(OSError):
        await m.remember(False)
    assert (await m.status())["pending"] is True
    await m.stop()


async def test_an_update_that_does_not_apply_takes_the_choice_with_no_page_open() -> None:
    house = _House("kitchen")
    m = house.manager()
    failed = []
    m.update_failed_since = lambda at: bool(failed)
    await m.remember(True)
    await asyncio.sleep(0.06)
    assert "pending" in house.stored
    failed.append(1)
    await asyncio.wait_for(m._watcher, 5)
    assert "pending" not in house.stored
    assert house.stored["run"]["stop_reason"] == "house_update_failed"


async def test_a_late_rollback_counts_before_the_next_room() -> None:
    house = _House("kitchen", "office", "den", "hall")
    house.comes_back["office"] = "rolled_back"
    m = house.manager()
    real = house.upgrade

    async def upgrade(sid, expect=None):
        if sid == "office":     # the kitchen's watchdog fires about now
            su.on_hello(house.state.satellite_upgrades, "kitchen", OLD, _now())
        return await real(sid, expect)

    m._upgrade = upgrade
    await m.start()
    run = await _finish(m)
    assert house.asked == ["kitchen", "office"]
    assert run["stop_reason"] == "stopped_after_failures"
    assert _results(run)["kitchen"] == ("failed", "rolled_back")


async def test_a_blip_just_after_coming_back_is_waited_out() -> None:
    house = _House("kitchen")
    m = house.manager()
    m.stable_sec = 0.1
    real = house.upgrade

    async def upgrade(sid, expect=None):
        out = await real(sid, expect)
        sat = house.live[sid]
        loop = asyncio.get_running_loop()
        loop.call_later(0.05, lambda: house.live.pop(sid))
        loop.call_later(0.16, lambda: house.live.__setitem__(sid, sat))
        return out

    m._upgrade = upgrade
    await m.start()
    assert _results(await _finish(m))["kitchen"] == ("done", None)


async def test_late_rollbacks_stop_the_run_even_with_good_ones_between() -> None:
    """Each room passes its check and rolls back later: the second rollback
    stops it, whatever succeeded in between."""
    house = _House("kitchen", "office", "den", "hall")
    m = house.manager()
    real = house.upgrade
    before = {"office": "kitchen", "den": "office", "hall": "den"}

    async def upgrade(sid, expect=None):
        if sid in before:
            su.on_hello(house.state.satellite_upgrades, before[sid], OLD, _now())
        return await real(sid, expect)

    m._upgrade = upgrade
    await m.start()
    run = await _finish(m)
    assert house.asked == ["kitchen", "office", "den"]
    assert run["stop_reason"] == "stopped_after_failures"
    assert _results(run)["hall"] == ("skipped", "stopped_after_failures")


async def test_a_stored_run_nothing_carries_is_not_shown_as_running() -> None:
    house = _House("kitchen")
    house.stored = _interrupted(NEW)
    m = house.manager()
    assert (await m.status())["run"]["state"] == "running"     # boot not over yet
    real = m.load
    m._state = None

    async def broken():
        raise OSError("database away")

    m.load, m.poll_sec = broken, 0.0005
    with pytest.raises(OSError):
        await m.boot()
    m.load = real
    run = (await m.status())["run"]
    assert run["state"] == "stopped" and run["stop_reason"] == "interrupted"
    assert house.stored["run"]["state"] == "stopped"      # closed for good
    assert _results(run)["office"][0] == "skipped"


# ─── a run cut short does not come back days later ────────────────────────


@pytest.mark.parametrize(("idle", "age"), [
    (ua.RESUME_MAX_IDLE_SEC + 60, ua.RESUME_MAX_IDLE_SEC + 60),
    (10, ua.RUN_MAX_SEC + 60),
])
async def test_an_old_run_is_closed_not_resumed(idle, age) -> None:
    house = _House("kitchen", "office")
    house.stored = _interrupted(NEW)
    now = datetime.now(timezone.utc)
    house.stored["run"]["started_at"] = (now - timedelta(seconds=age)).isoformat()
    house.stored["run"]["updated_at"] = (now - timedelta(seconds=idle)).isoformat()
    m = house.manager()
    await asyncio.wait_for(m.boot(), 5)
    assert house.asked == []
    run = house.stored["run"]
    assert run["state"] == "stopped" and run["stop_reason"] == "interrupted"
    assert _results(run) == {"kitchen": ("failed", "interrupted"), "office": ("skipped", "interrupted")}
    await m.start()                                  # and it blocks nothing
    await _finish(m)


# ─── Stop ─────────────────────────────────────────────────────────────────


async def test_stop_lets_the_one_in_hand_finish_and_starts_no_more() -> None:
    house = _House("kitchen", "office", "den")
    m = house.manager()
    real = house.upgrade

    async def upgrade(sid, expect=None):
        out = await real(sid, expect)
        await m.request_stop()
        return out

    m._upgrade = upgrade
    await m.start()
    run = await _finish(m)
    assert house.asked == ["kitchen"]
    assert run["state"] == "stopped" and run["stop_reason"] == "stopped_by_admin"
    assert _results(run) == {"kitchen": ("done", None),
                             "office": ("skipped", "stopped_by_admin"),
                             "den": ("skipped", "stopped_by_admin")}
    assert "stopping" not in run


async def test_stop_ends_the_wait_for_a_busy_room() -> None:
    house = _House("kitchen")
    house.live["kitchen"].block = "in_call"
    m = house.manager()
    m.retry_wait_sec = 30
    await m.start()
    await asyncio.sleep(0.05)
    await m.request_stop()
    assert (await _finish(m))["stop_reason"] == "stopped_by_admin"
    assert house.asked == []


async def test_stop_with_no_run_is_refused_and_a_stopped_one_is_not_resumed() -> None:
    house = _House("kitchen", "office")
    with pytest.raises(ua.Refused, match="no satellite upgrade"):
        await house.manager().request_stop()
    house.stored = _interrupted(NEW)
    house.stored["run"]["stopping"] = True
    await asyncio.wait_for(house.manager().boot(), 5)
    assert house.asked == [] and house.stored["run"]["stop_reason"] == "stopped_by_admin"


# ─── two broken ones do not stop every run ────────────────────────────────


async def test_the_ones_that_failed_last_time_go_last_and_do_not_stop_the_run() -> None:
    house = _House("attic", "den", "hall", "kitchen")
    house.comes_back.update(attic="rolled_back", den="silent")
    m = house.manager()
    await m.start()
    assert (await _finish(m))["stop_reason"] == "stopped_after_failures"
    assert house.asked == ["attic", "den"]
    house.asked.clear()
    house.state.satellite_upgrades.clear()
    await m.start()
    run = await _finish(m)
    assert house.asked == ["hall", "kitchen", "attic", "den"]
    assert run["state"] == "done" and run["stop_reason"] is None
    assert _results(run)["hall"] == ("done", None)
    assert _results(run)["attic"] == ("failed", "rolled_back")
    assert house.stored["failed"] == ["attic", "den"]


async def test_ones_that_could_not_be_asked_never_stop_the_run() -> None:
    house = _House("attic", "den", "kitchen")
    house.comes_back.update(attic="refused", den="refused")
    m = house.manager()
    await m.start()
    run = await _finish(m)
    assert run["stop_reason"] is None and house.asked == ["kitchen"]


# ─── nothing starts while the house is being changed ──────────────────────


@pytest.mark.parametrize("what", ["tray", "host_step"])
async def test_no_run_starts_while_an_update_from_outside_is_going(what) -> None:
    house = _House("kitchen")
    m = house.manager()

    async def held():
        return what

    m.holdoff = held
    with pytest.raises(ua.Refused):
        await m.start()
    assert (await m.status())["hold"] == what and house.asked == []


async def test_no_run_starts_while_the_files_are_changing() -> None:
    house = _House("kitchen")
    m = house.manager()
    async with m.house_moving():
        with pytest.raises(ua.Refused, match="being updated"):
            await m.start()


async def test_a_run_holds_before_the_next_room_while_an_update_is_going() -> None:
    house = _House("kitchen", "office")
    m = house.manager()
    going: list[str] = []

    async def holdoff():
        return going[0] if going else None

    m.holdoff = holdoff
    real = house.upgrade

    async def upgrade(sid, expect=None):
        out = await real(sid, expect)
        going[:] = ["tray"]
        return out

    m._upgrade = upgrade
    await m.start()
    await asyncio.sleep(0.15)
    assert house.asked == ["kitchen"]
    going.clear()
    m._upgrade = real
    await _finish(m)
    assert house.asked == ["kitchen", "office"]


# ─── a Windows or Mac house: all of the house first ───────────────────────


def _waiting_choice() -> dict:
    return {"pending": {"target": TARGET, "at": ua._now_iso(), "connected": []}}


async def _go(target):
    return "go"


async def test_the_satellites_wait_for_the_windows_part() -> None:
    house = _House("kitchen")
    house.stored = _waiting_choice()
    m = house.manager()
    half = ["wait"]

    async def host_half(since):
        return half[0]

    m.verdict, m.host_half = _go, host_half
    task = asyncio.create_task(m.boot())
    await asyncio.sleep(0.08)
    assert house.asked == []
    assert (await m.status())["hold"] == "host_update"
    with pytest.raises(ua.Refused, match="Windows or Mac"):
        await m.start()
    half[0] = None
    await asyncio.wait_for(task, 5)
    assert house.asked == ["kitchen"]


async def test_a_windows_part_that_fails_upgrades_nothing() -> None:
    house = _House("kitchen")
    house.stored = _waiting_choice()
    m = house.manager()

    async def failed(since):
        return "failed"

    m.verdict, m.host_half = _go, failed
    await asyncio.wait_for(m.boot(), 5)
    assert house.asked == []
    assert house.stored["run"]["stop_reason"] == "host_part_failed"
    assert "pending" not in house.stored


@pytest.mark.parametrize(("card", "want"), [
    ({"present": False}, None),
    ({"present": True, "step_needed": False, "request": None}, None),
    ({"present": True, "step_needed": True, "request": None}, "wait"),
    ({"present": True, "step_needed": False, "request": {"id": "x"}}, "wait"),
    ({"present": True, "step_needed": True, "result": {
        "outcome": "declined", "kind": "windows", "at": "2999-01-01T00:00:00Z"}}, "failed"),
    ({"present": True, "step_needed": True, "result": {
        "outcome": "declined", "kind": "windows", "at": "2000-01-01T00:00:00Z"}}, "wait"),
    ({"present": True, "step_needed": False, "setup": {
        "result": "failed", "at": "2999-01-01T00:00:00Z"}}, "failed"),
])
async def test_what_the_windows_part_says(monkeypatch, card, want) -> None:
    from domovoi import windows_side

    async def state():
        return card

    monkeypatch.setattr(windows_side, "read_host_side", lambda: {"kind": "windows"})
    monkeypatch.setattr(windows_side, "card_state", state)
    monkeypatch.setattr(windows_side, "step_running", lambda: False)
    monkeypatch.setattr(windows_side, "setup_at_work", lambda: False)
    assert await ua.host_half(ua._now_iso()) == want
    if card.get("present") and want is None:        # Setup still at work
        monkeypatch.setattr(windows_side, "step_running", lambda: True)
        assert await ua.host_half(ua._now_iso()) == "wait"


# ─── a git that does not answer is not a failed update ────────────────────


async def test_a_git_hiccup_at_boot_is_waited_out(monkeypatch) -> None:
    now = _real_house(monkeypatch)
    now["head"] = None
    assert await ua.after_update_verdict(TARGET) == "unknown"
    now["head"], now["checkout"] = TARGET, "unknown"
    assert await ua.after_update_verdict(TARGET) == "unknown"


async def test_a_git_that_never_answers_is_said_as_that() -> None:
    house = _House("kitchen")
    house.stored = _waiting_choice()
    m = house.manager()
    m.house_wait_sec = 0.02

    async def unknown(target):
        return "unknown"

    m.verdict = unknown
    await asyncio.wait_for(m.boot(), 5)
    assert house.stored["run"]["stop_reason"] == "house_unknown" and house.asked == []


@pytest.mark.parametrize(("answers", "why"), [(False, "house_unknown"), (True, "house_changed")])
async def test_a_version_that_cannot_be_read_mid_run(answers, why) -> None:
    house = _House("kitchen")
    m = house.manager()
    run = {"sha": NEW}
    house.sha = None

    async def git():
        return answers

    m.git_answers = git
    assert await m._check_house(run) == why


async def test_an_uncommitted_file_appearing_is_not_another_version() -> None:
    house = _House("kitchen")
    m = house.manager()
    run = {"sha": NEW}
    house.sha = NEW + "-dirty"
    assert await m._check_house(run) is None and run["sha"] == NEW + "-dirty"


# ─── the tray's update, in its own process ────────────────────────────────


@pytest.mark.parametrize(("state", "age", "want"), [
    ("upgrading", 10, True), ("waiting", 10, False), ("upgrading", ua.MID_UPGRADE_MAX_SEC + 60, False),
])
async def test_the_tray_sees_an_upgrade_under_way(monkeypatch, state, age, want) -> None:
    stored = _interrupted(NEW)
    stored["run"]["items"] = [{"satellite_id": "kitchen", "state": state}]
    stored["run"]["updated_at"] = (datetime.now(timezone.utc) - timedelta(seconds=age)).isoformat()

    async def load():
        return stored

    monkeypatch.setattr(ua, "_db_load", load)
    assert await ua.mid_upgrade_elsewhere() is want


async def test_a_bad_version_stops_even_when_every_satellite_failed_before() -> None:
    house = _House("attic", "den", "hall")
    house.stored = {"failed": ["attic", "den", "hall"]}
    house.comes_back.update(attic="rolled_back", den="rolled_back", hall="rolled_back")
    m = house.manager()
    await m.start()
    assert (await _finish(m))["stop_reason"] == "stopped_after_failures"
    assert house.asked == ["attic", "den"]


async def test_a_pull_that_lands_during_the_last_look_is_not_raced() -> None:
    house = _House("kitchen")
    m = house.manager()
    looks = []

    async def holdoff():
        looks.append(1)
        if len(looks) == 4:                 # start, loop, loop, the last look
            m._moving += 1
            asyncio.get_running_loop().call_later(0.05, lambda: setattr(m, "_moving", 0))
        return None

    m.holdoff = holdoff
    asked_while_moving = []
    real = house.upgrade

    async def upgrade(sid, expect=None):
        asked_while_moving.append(m._moving)
        return await real(sid, expect)

    m._upgrade = upgrade
    await m.start()
    await _finish(m)
    assert asked_while_moving == [0]


async def test_a_git_that_raises_after_an_update_keeps_the_choice() -> None:
    house = _House("kitchen")
    house.stored = _waiting_choice()
    m = house.manager()
    calls = []

    async def verdict(target):
        calls.append(1)
        if len(calls) == 1:
            raise TimeoutError("git")
        return "go"

    real = m.load_rows

    async def rows():
        if len(calls) == 2:
            raise TimeoutError("git")
        return await real()

    m.verdict, m.load_rows = verdict, rows
    await asyncio.wait_for(m.boot(), 5)
    assert house.asked == ["kitchen"]


@pytest.mark.parametrize("raises", [False, True])
async def test_backing_off_an_ask_leaves_nothing_saved_as_upgrading(raises) -> None:
    house = _House("kitchen")
    m = house.manager()
    saved_after_back_off = []

    async def holdoff():
        item = ((house.stored.get("run") or {}).get("items") or [{}])[0]
        if item.get("state") == "upgrading" and not saved_after_back_off:
            saved_after_back_off.append(None)
            if raises:
                raise OSError("disk")
            return "tray"
        if saved_after_back_off == [None]:
            saved_after_back_off[0] = item.get("state")
        return None

    async def save(value):      # as the database keeps it: a copy
        house.stored = copy.deepcopy(value)

    m.holdoff, m.save = holdoff, save
    await m.start()
    await _finish(m)
    assert saved_after_back_off == ["waiting"]
    assert house.asked == ["kitchen"]



# ─── clocks, old choices, a dropped choice and a late Stop ────────────────


async def test_a_dropped_choice_leaves_a_run_that_is_going_alone() -> None:
    house = _House("kitchen", "office")
    m = house.manager()
    real = house.upgrade
    seen: list[tuple[str, bool]] = []

    async def upgrade(sid, expect=None):
        out = await real(sid, expect)
        if sid == "kitchen":
            await m.remember(True)
            await m._drop_pending("house_update_failed")
            seen.append((m._state["run"]["state"], "pending" in m._state))
        return out

    m._upgrade = upgrade
    await m.start()
    run = await _finish(m)
    assert seen == [("running", False)]
    assert run["state"] == "done" and house.asked == ["kitchen", "office"]


@pytest.mark.parametrize("seconds", [ua.PENDING_MAX_SEC + 60, -3600])
async def test_a_stale_choice_does_not_refuse_the_button(seconds) -> None:
    house = _House("kitchen")
    at = (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()
    house.stored = {"pending": {"target": TARGET, "at": at, "connected": []}}
    m = house.manager()

    async def still_needed(since):
        return "wait"

    m.host_half = still_needed
    await m.start()
    await _finish(m)
    assert house.asked == ["kitchen"] and "pending" not in house.stored


async def test_a_run_saved_in_the_clocks_future_is_not_resumed() -> None:
    house = _House("kitchen", "office")
    house.stored = _interrupted(NEW)
    later = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    house.stored["run"]["started_at"] = house.stored["run"]["updated_at"] = later
    m = house.manager()
    await asyncio.wait_for(m.boot(), 5)
    assert house.asked == [] and house.stored["run"]["stop_reason"] == "interrupted"


async def test_stop_pressed_at_the_last_look_sends_nothing() -> None:
    house = _House("kitchen")
    m = house.manager()

    async def holdoff():
        run = (m._state or {}).get("run") or {}
        if any(i["state"] == ua.UPGRADING for i in run.get("items", [])):
            run["stopping"] = True
        return None

    m.holdoff = holdoff
    await m.start()
    run = await _finish(m)
    assert house.asked == [] and run["stop_reason"] == "stopped_by_admin"


def test_a_clock_stepped_back_does_not_leave_an_upgrade_running_for_ever() -> None:
    table: dict = {}
    su.start(table, "kitchen", expected_sha=NEW, from_sha=OLD, now=100_000.0, window=300.0)
    assert su.running(table, "kitchen", 10_000.0) is not None
    assert su.running(table, "kitchen", 10_299.0) is not None
    assert su.running(table, "kitchen", 10_301.0) is None


async def test_restart_is_refused_while_a_satellite_is_mid_upgrade(monkeypatch) -> None:
    from domovoi import main
    from domovoi.container_guard import freeze

    async def thawed():
        return False

    calls: list[bool] = []

    async def restart(*, restart_anyway: bool = False) -> dict:
        calls.append(restart_anyway)
        return {"ok": True}

    house = _House("kitchen")
    m = house.manager()
    monkeypatch.setattr(freeze, "is_frozen", thawed)
    monkeypatch.setattr(self_restart, "restart", restart)
    monkeypatch.setattr(main, "_update_all", lambda: m)
    m._state = _interrupted(NEW)
    m._state["run"]["items"][0]["state"] = ua.UPGRADING
    m._task = asyncio.get_running_loop().create_future()     # a run going
    refused = await main.admin_version_restart()
    assert refused["ok"] is False and "satellite" in refused["error"] and calls == []
    m._task.set_result(None)
    table = house.state.satellite_upgrades
    su.start(table, "kitchen", expected_sha=NEW, from_sha=OLD, now=_now(), window=60.0)
    assert (await main.admin_version_restart())["ok"] is False      # one room's own
    table.clear()
    assert (await main.admin_version_restart())["ok"] is True


@pytest.mark.parametrize(("held", "changing", "want"), [
    (None, False, None), ("tray", False, "computer is updating"),
    (None, True, "finish updating the house first"),
])
async def test_one_rooms_upgrade_is_held_like_a_run(held, changing, want) -> None:
    m = _House("kitchen").manager()

    async def holdoff():
        return held

    async def house_changing():
        return changing

    m.holdoff, m.house_changing = holdoff, house_changing
    why = await m.single_refusal()
    assert why is None if want is None else want in why
    async with m.house_moving():
        assert "being updated" in await m.single_refusal()
        assert m.moving_now(0.0) is True


async def test_one_rooms_upgrade_waits_for_the_windows_part() -> None:
    house = _House("kitchen")
    house.stored = _waiting_choice()
    m = house.manager()

    async def waiting(since):
        return "wait"

    async def settled():
        return False

    m.host_half, m.house_changing = waiting, settled
    assert "Windows or Mac part" in await m.single_refusal()


async def test_a_clock_that_stepped_back_is_said_as_that() -> None:
    house = _House("kitchen")
    later = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    house.stored = {"pending": {"target": TARGET, "at": later, "connected": []}}
    m = house.manager()
    await asyncio.wait_for(m.boot(), 5)
    assert house.stored["run"]["stop_reason"] == "clock_changed" and house.asked == []


async def test_the_tray_still_waits_when_the_clock_stepped_back(monkeypatch) -> None:
    stored = _interrupted(NEW)
    stored["run"]["updated_at"] = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()

    async def load():
        return stored

    monkeypatch.setattr(ua, "_db_load", load)
    assert await ua.mid_upgrade_elsewhere() is True


async def test_one_rooms_upgrade_holds_the_houses_files() -> None:
    house = _House("kitchen")
    m = house.manager()
    su.start(house.state.satellite_upgrades, "kitchen", expected_sha=NEW, from_sha=OLD,
             now=_now(), window=60.0)
    with pytest.raises(ua.Refused):
        async with m.house_moving():
            pass


def test_only_a_restart_accepted_since_the_look_counts_as_moving(monkeypatch) -> None:
    m = _House("kitchen").manager()
    monkeypatch.setattr(self_restart, "_REQUEST", (100.0, 0.0, "update"))
    assert m.moving_now(101.0) is False
    assert m.moving_now(99.0) is True


# ─── one that isn't connected gets one more chance ────────────────────────
#
# The owner, 2026-12-29: three satellites "couldn't be reached" while every
# room showed online. The run had looked at one instant and left them out.


def _drop(house: _House, sid: str) -> _Sat:
    house.state.satellite_synced_sha.pop(sid, None)
    return house.live.pop(sid)


def _return(house: _House, sat: _Sat, version: str | None = OLD) -> None:
    house.live[sat.satellite_id] = sat
    house.state.satellite_synced_sha[sat.satellite_id] = version


def _during(house: _House, m: ua.UpdateAll, first: str, what) -> None:
    """Call ``what()`` as ``first`` is asked to upgrade."""
    async def upgrade(sid, expect=None):
        out = await house.upgrade(sid, expect)
        if sid == first:
            what()
        return out

    m._upgrade = upgrade


@pytest.mark.parametrize("gone", [("office",), ("office", "den")])
async def test_ones_that_drop_before_their_turn_are_tried_again(gone) -> None:
    house = _House("kitchen", "office", "den")
    m = house.manager()
    m.offline_wait_sec = 2

    def drop() -> None:
        for sid in gone:
            sat = _drop(house, sid)
            asyncio.get_running_loop().call_later(0.15, _return, house, sat)

    _during(house, m, "kitchen", drop)
    await m.start()
    run = await _finish(m)
    assert sorted(house.asked) == ["den", "kitchen", "office"]
    assert set(_results(run).values()) == {("done", None)}


async def test_one_away_when_the_run_is_made_is_upgraded_if_it_returns() -> None:
    house = _House("kitchen")
    house.add("attic", connected=False)
    m = house.manager()
    m.offline_wait_sec = 2

    def back() -> None:
        asyncio.get_running_loop().call_later(0.1, _return, house, _Sat("attic"))

    _during(house, m, "kitchen", back)
    run = await m.start()
    assert _results(run)["attic"] == ("waiting", "offline")
    run = await _finish(m)
    assert house.asked == ["kitchen", "attic"]
    assert _results(run)["attic"] == ("done", None)


@pytest.mark.parametrize(("sat", "version", "result"), [
    (_Sat("attic"), "newer99", ("skipped", "newer")),
    (_Sat("attic"), NEW, ("done", "already")),
    (_Sat("attic", code_sync=False), None, ("skipped", "no_code_sync")),
    (_Sat("attic"), None, ("skipped", "no_version")),
])
async def test_one_that_returns_is_looked_at_before_it_is_asked(sat, version, result) -> None:
    house = _House("kitchen")
    house.add("attic", connected=False)
    m = house.manager()
    m.offline_wait_sec = 2
    _during(house, m, "kitchen", lambda: _return(house, sat, version))
    await m.start()
    run = await _finish(m)
    assert house.asked == ["kitchen"]
    assert _results(run)["attic"] == result
    assert run["state"] == "done"


async def test_ones_that_stay_away_are_skipped_and_are_not_failures() -> None:
    house = _House("kitchen")
    house.add("attic", connected=False)
    house.add("den", connected=False)
    m = house.manager()
    await m.start()
    run = await _finish(m)
    assert run["state"] == "done" and run["stop_reason"] is None
    assert _results(run) == {"kitchen": ("done", None), "attic": ("skipped", "offline"),
                             "den": ("skipped", "offline")}
    assert house.stored["failed"] == []


async def test_one_that_leaves_between_the_look_and_the_ask_is_waited_for() -> None:
    house = _House("kitchen")
    m = house.manager()
    m.offline_wait_sec = 2
    left: list = []

    async def upgrade(sid, expect=None):
        if not left:
            left.append(_drop(house, sid))
            asyncio.get_running_loop().call_later(0.1, _return, house, left[0])
            raise HTTPException(status_code=404, detail="not connected")
        return await house.upgrade(sid, expect)

    m._upgrade = upgrade
    await m.start()
    run = await _finish(m)
    assert house.asked == ["kitchen"]
    assert _results(run) == {"kitchen": ("done", None)}


async def test_one_that_drops_late_in_the_retry_gets_its_own_wait() -> None:
    """The office is busy, then goes away once the attic's own wait is long
    over: it is still waited for."""
    house = _House("kitchen", "office")
    house.add("attic", connected=False)
    office = house.live["office"]
    office.block = "in_call"
    m = house.manager()
    m.retry_wait_sec, m.offline_wait_sec = 5, 0.3

    def drop() -> None:
        _drop(house, "office")
        office.block = None
        asyncio.get_running_loop().call_later(0.1, _return, house, office)

    await m.start()
    await asyncio.sleep(0.6)
    drop()
    run = await _finish(m)
    assert house.asked == ["kitchen", "office"]
    assert _results(run)["office"] == ("done", None)
    assert _results(run)["attic"] == ("skipped", "offline")


async def test_a_send_on_a_dead_socket_waits_for_the_reconnect() -> None:
    house = _House("kitchen")
    m = house.manager()
    m.settle_wait_sec, m.offline_wait_sec = 2, 2
    failed: list = []

    async def upgrade(sid, expect=None):
        if not failed:
            failed.append(1)
            sat = house.live[sid]

            def notice() -> None:
                _drop(house, sid)
                asyncio.get_running_loop().call_later(0.1, _return, house, _Sat(sat.satellite_id))

            asyncio.get_running_loop().call_later(0.05, notice)
            raise HTTPException(status_code=502, detail="couldn't reach the room device")
        return await house.upgrade(sid, expect)

    m._upgrade = upgrade
    await m.start()
    run = await _finish(m)
    assert house.asked == ["kitchen"]
    assert _results(run) == {"kitchen": ("done", None)}


async def test_stop_ends_the_wait_for_one_that_is_away() -> None:
    house = _House("kitchen")
    house.add("attic", connected=False)
    m = house.manager()
    m.offline_wait_sec = 30
    await m.start()
    await asyncio.sleep(0.1)
    await m.request_stop()
    run = await _finish(m)
    assert house.asked == ["kitchen"]
    assert _results(run)["attic"] == ("skipped", "stopped_by_admin")


async def test_after_the_update_one_that_is_late_is_still_upgraded() -> None:
    house = _House("kitchen")
    house.add("attic", connected=False)
    house.stored = {"pending": {"target": TARGET, "at": ua._now_iso(),
                                "connected": ["kitchen", "attic"]}}
    m = house.manager()
    m.offline_wait_sec = 2

    async def go(target):
        return "go"

    m.verdict = go
    _during(house, m, "kitchen",
            lambda: asyncio.get_running_loop().call_later(0.1, _return, house, _Sat("attic")))
    await asyncio.wait_for(m.boot(), 5)
    assert house.asked == ["kitchen", "attic"]
    assert _results(house.stored["run"])["attic"] == ("done", None)


async def test_the_log_says_what_the_run_saw(caplog) -> None:
    caplog.set_level("INFO", logger=ua.log.name)
    house = _House("kitchen")
    house.add("attic", connected=False)
    house.state.satellite_last_close = {
        "attic": {"at": "2026-12-29T21:59:00+00:00", "code": 1006, "label": "dropped"}}
    m = house.manager()
    _during(house, m, "kitchen", lambda: m.note_link("kitchen", "disconnected (code 1006)"))
    await m.start()
    run = await _finish(m)
    said = caplog.text
    assert f"run {run['id']} starts (button, house {NEW}): behind=kitchen not connected=attic" in said
    assert "attic skipped (offline): not connected, version=None, last close: " in said
    assert "code=1006 (dropped)" in said
    assert "kitchen disconnected (code 1006)" in said
    assert "ended (done): kitchen=done, attic=skipped/offline" in said
    caplog.clear()
    m.note_link("kitchen", "connected")          # no run going: nothing said
    assert "kitchen connected" not in caplog.text


# ─── a press around the run the update is bringing ────────────────────────


async def test_a_press_before_a_cut_short_run_is_picked_up_is_refused() -> None:
    house = _House("kitchen", "office")
    house.stored = _interrupted(NEW)
    m = house.manager()
    with pytest.raises(ua.Refused, match="already being upgraded"):
        await m.start()
    await asyncio.wait_for(m.boot(), 5)
    assert house.asked == ["office"] and house.stored["run"]["id"] == "r1"


async def test_a_press_while_the_update_is_still_checked_makes_one_run() -> None:
    house = _House("kitchen", "office")
    house.stored = _waiting_choice()
    m = house.manager()

    async def verdict(target):
        await m.start()     # pressed while this look was going
        await _finish(m)
        return "failed"     # a late answer about a choice already used

    m.verdict = verdict
    await asyncio.wait_for(m.boot(), 5)
    assert house.asked == ["kitchen", "office"]
    assert house.stored["run"]["source"] == "button"
    assert house.stored["run"]["state"] == "done"


async def test_a_choice_already_used_leaves_no_marker_when_dropped() -> None:
    house = _House("kitchen")
    m = house.manager()
    await m.start()
    run = await _finish(m)
    await m._drop_pending("house_changed")
    assert (await m._read())["run"] is run


async def test_a_choice_nothing_can_carry_out_is_not_left_waiting() -> None:
    house = _House("kitchen")
    house.stored = _waiting_choice()
    m = house.manager()

    async def broken():
        raise OSError("can't look")

    m.verdict, m.holdoff = _go, broken
    await asyncio.wait_for(m.boot(), 5)
    assert house.asked == [] and "pending" not in house.stored
    assert house.stored["run"]["stop_reason"] == "error"
