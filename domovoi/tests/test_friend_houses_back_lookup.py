"""A friend is back but this house's Tor won't look it up: one client-Tor
restart, under Security's four conditions (back_lookup.py; design-notes
1.6.0/RESTART-STALL.md; cycle 160 retest 5, 9c)."""

from __future__ import annotations

import asyncio
import contextlib
import time
from types import SimpleNamespace

import pytest

from domovoi import egress
from domovoi.friend_houses import back_lookup as bl
from domovoi.friend_houses import connect as fc
from domovoi.friend_houses import messages
from domovoi.friend_houses import service as svc
from domovoi.friend_houses import store
from domovoi.friend_houses import tor_runtime as rt

KEY = bytes(range(32))
OTHER = bytes([7]) * 32
NOT_FOUND = "onion descriptor not found"


@pytest.fixture
def house(monkeypatch):
    """Friend Houses on, internet allowed, one active friend, and every
    Docker call recorded (only restart is allowed)."""
    bl._reset_for_tests()
    monkeypatch.setattr(rt, "_CLIENT_CHANGE", {"at": float("-inf"), "busy": 0})
    monkeypatch.setattr(svc, "_TOR_RESTARTED", {"at": -1e9})
    monkeypatch.setattr(svc, "_LOCK", asyncio.Lock())
    monkeypatch.setattr(svc, "_STATE", {**svc._STATE, "status": "on",
                                        "applied": SimpleNamespace(run=True)})
    calls: list[tuple] = []

    async def restart(roles=rt.ROLES):
        calls.append(("restart", tuple(roles)))

    async def forbidden(*a, **k):
        calls.append(("FORBIDDEN", a, k))
        raise AssertionError("only restart may be used")

    monkeypatch.setattr(rt, "restart", restart)

    async def client_age():
        return 3600.0          # Docker says the client Tor started an hour ago

    monkeypatch.setattr(rt, "client_age", client_age)
    for name in ("stop", "start", "remove", "reload"):
        monkeypatch.setattr(rt, name, forbidden)
    states = {KEY: "active", OTHER: "active"}

    @contextlib.asynccontextmanager
    async def db():
        yield None

    async def friend_by_house(_s, key):
        state = states.get(bytes(key), "active")   # any other 32-byte key: a current friend
        return None if state == "gone" else SimpleNamespace(state=state)

    monkeypatch.setattr(messages, "_db", db)
    monkeypatch.setattr(store, "friend_by_house", friend_by_house)
    flushed: list[bytes] = []

    def event(coro, name):
        coro.close()
        flushed.append(name)

    monkeypatch.setattr(svc, "_event", event)
    with egress.override_policy("always"):
        yield SimpleNamespace(calls=calls, states=states, flushed=flushed)
    bl._reset_for_tests()


async def _settle() -> None:
    task = bl._TASK["task"]
    if task is not None:
        await task


async def _lockout(key: bytes = KEY, why: str = NOT_FOUND) -> None:
    bl.note_back(key)
    began = time.monotonic()
    bl.dial_failed(key, began, why)
    await _settle()


async def test_a_lookup_refused_after_im_back_restarts_the_client_tor_once(house):
    await _lockout()
    assert house.calls == [("restart", (rt.CLIENT,))]
    assert house.flushed == ["friend-houses-flush"]   # the friend is dialled again after


async def test_a_closed_request_counts_like_a_missing_descriptor(house):
    await _lockout(why="the Tor daemon closed the connection")
    assert house.calls == [("restart", (rt.CLIENT,))]


@pytest.mark.parametrize("why", ["timed out", "onion introduction timed out"])
async def test_tor_giving_up_on_the_stream_counts_retest_6_restore(house, why):
    """Retest 6, restore case: B got the "I'm back" and then only "timed out"
    (SOCKS 6) until its client Tor was restarted."""
    await _lockout(why=why)
    assert house.calls == [("restart", (rt.CLIENT,))]


@pytest.mark.parametrize("why", ["timed out reaching the friend house", "onion introduction failed",
                                 "the Tor daemon isn't running", "the friend house refused it"])
async def test_other_failures_do_not_count(house, why):
    await _lockout(why=why)
    assert house.calls == []


async def test_without_im_back_an_offline_friend_restarts_nothing(house):
    bl.dial_failed(KEY, time.monotonic(), NOT_FOUND)
    await _settle()
    assert house.calls == []


async def test_a_dial_begun_before_the_im_back_does_not_count(house):
    bl.note_back(KEY)
    bl.dial_failed(KEY, bl._BACK[KEY] - 0.5, NOT_FOUND)
    await _settle()
    assert house.calls == []


async def test_an_im_back_older_than_the_window_does_not_count(house, monkeypatch):
    bl.note_back(KEY)
    bl._BACK[KEY] -= bl.BACK_WINDOW_SEC + 1
    bl.dial_failed(KEY, bl._BACK[KEY] + 1, NOT_FOUND)
    await _settle()
    assert house.calls == []


async def test_a_dial_begun_while_the_client_tor_was_changing_does_not_count(house):
    bl.note_back(KEY)
    began = time.monotonic()
    with rt._ClientChange((rt.CLIENT,)):       # a reconcile restarts it meanwhile
        bl.dial_failed(KEY, began, NOT_FOUND)  # ... during the change
    bl.dial_failed(KEY, began, NOT_FOUND)      # ... and begun before it finished
    await _settle()
    assert house.calls == []
    bl.dial_failed(KEY, rt.client_changed_at() + 0.001, NOT_FOUND)   # a dial begun after it does
    await _settle()
    assert house.calls == [("restart", (rt.CLIENT,))]


async def test_a_serving_only_change_is_not_a_client_change():
    before = rt.client_changed_at()
    with rt._ClientChange((rt.SERVE,)):
        assert not rt.client_busy()
    assert rt.client_changed_at() == before


async def test_condition_1_a_restart_that_did_not_help_is_not_repeated_for_that_friend(house):
    await _lockout()
    svc._TOR_RESTARTED["at"] = -1e9          # the house-wide gap has passed
    await _lockout()                          # the same friend, still unreachable
    assert house.calls == [("restart", (rt.CLIENT,))]
    await _lockout(OTHER)                     # another friend may still cause one
    assert house.calls == [("restart", (rt.CLIENT,))] * 2


async def test_condition_1_once_a_dial_gets_through_the_friend_can_cause_one_again(house):
    await _lockout()
    bl.dial_ok(KEY)
    svc._TOR_RESTARTED["at"] = -1e9
    await _lockout()
    assert house.calls == [("restart", (rt.CLIENT,))] * 2


async def test_the_house_wide_gap_holds_across_friends(house):
    await _lockout()
    await _lockout(OTHER)
    assert house.calls == [("restart", (rt.CLIENT,))]


@pytest.mark.parametrize("status", ["off", "stopped", "starting", "error", "unavailable"])
async def test_condition_2_never_restarts_a_tor_that_is_not_on(house, status):
    svc._STATE["status"] = status
    await _lockout()
    assert house.calls == []


async def test_condition_2_the_applied_state_not_running_restarts_nothing(house):
    svc._STATE["applied"] = SimpleNamespace(run=False)
    await _lockout()
    assert house.calls == []


async def test_condition_2_internet_never_while_the_trigger_is_pending_restarts_nothing(house):
    bl.note_back(KEY)
    await svc._LOCK.acquire()                 # a reconcile is running
    try:
        bl.dial_failed(KEY, time.monotonic(), NOT_FOUND)
        await asyncio.sleep(0)                # the restart now waits on the lock
        assert house.calls == []
        with egress.override_policy("never"):
            svc._LOCK.release()
            await _settle()
    finally:
        if svc._LOCK.locked():
            svc._LOCK.release()
    assert house.calls == []


@pytest.mark.parametrize("state", ["removed", "blocked", "pending", None])
async def test_condition_3_only_a_current_friend_counts_and_its_marks_go(house, state):
    house.states[KEY] = "gone" if state is None else state
    await _lockout()
    assert house.calls == []
    assert KEY not in bl._BACK and KEY not in bl._SPENT


async def test_forget_drops_the_marks(house):
    bl.note_back(KEY)
    bl.forget(KEY)
    bl.dial_failed(KEY, time.monotonic(), NOT_FOUND)
    await _settle()
    assert house.calls == []


async def test_condition_4_one_clock_and_the_timeout_count_starts_afresh(house):
    fc._TOR.update(since=time.monotonic() - 1000, failures=9)
    await _lockout()
    assert house.calls == [("restart", (rt.CLIENT,))]
    assert fc._TOR == {"since": None, "failures": 0}
    # _tor_watch's own limit now sees this restart.
    assert time.monotonic() - svc._TOR_RESTARTED["at"] < 5


async def test_a_restart_by_tor_watch_holds_this_one_back(house):
    svc._TOR_RESTARTED["at"] = time.monotonic()
    await _lockout()
    assert house.calls == []


async def test_the_log_names_the_friend_by_its_short_key(house, caplog):
    caplog.set_level("WARNING", logger=bl.__name__)
    await _lockout()
    assert KEY.hex()[:12] in caplog.text
    assert KEY.hex()[:13] not in caplog.text


async def test_open_session_reports_a_lookup_failure_and_a_success(monkeypatch):
    seen: list[tuple] = []
    monkeypatch.setattr(bl, "dial_failed", lambda k, began, why: seen.append(("failed", k, why)))
    monkeypatch.setattr(bl, "dial_ok", lambda k: seen.append(("ok", k)))
    monkeypatch.setattr(fc.sys, "platform", "linux")

    async def dial_fails(connect, **kw):
        raise fc.Unreachable(NOT_FOUND)

    async def dial_works(connect, **kw):
        return SimpleNamespace()

    friend = SimpleNamespace(house_key=KEY)
    monkeypatch.setattr(fc, "dial", dial_fails)
    with pytest.raises(fc.Unreachable):
        await fc.open_session("/nowhere", onion="x" * 56, keys=None, me=None, friend=friend)
    monkeypatch.setattr(fc, "dial", dial_works)
    monkeypatch.setattr(fc.fid, "parse_onion", lambda o: b"o")
    await fc.open_session("/nowhere", onion="x" * 56, keys=None, me=None, friend=friend)
    assert seen == [("failed", KEY, NOT_FOUND), ("ok", KEY)]


async def test_the_im_back_event_marks_the_friend(monkeypatch):
    bl._reset_for_tests()
    monkeypatch.setattr(messages, "friend_back", lambda k: None)

    def event(coro, name):
        coro.close()

    monkeypatch.setattr(svc, "_event", event)
    svc.handle_event({"event": "im_back", "house": KEY.hex()})
    assert KEY in bl._BACK
    bl._reset_for_tests()


# ─── Security's delta read of 7e8b0f18d (R8-DELTA-1 and two Info notes) ──


def _friend(i: int) -> bytes:
    return bytes([i]) * 32


async def test_r8_delta_1_a_reachable_unreachable_cycle_stops_at_the_friends_daily_cap(house):
    """A friend that says "I'm back", fails the next dial, lets one through,
    and repeats: at most FRIEND_DAILY_MAX restarts in 24 hours."""
    for _ in range(bl.FRIEND_DAILY_MAX + 3):
        await _lockout()
        bl.dial_ok(KEY)                       # it lets one dial through
        svc._TOR_RESTARTED["at"] = -1e9       # the house-wide gap has passed
    assert house.calls == [("restart", (rt.CLIENT,))] * bl.FRIEND_DAILY_MAX


async def test_r8_delta_1_friends_together_stop_at_the_houses_daily_cap(house, monkeypatch):
    monkeypatch.setattr(bl, "HOUSE_DAILY_MAX", 3)
    for i in range(1, 6):
        await _lockout(_friend(i))
        svc._TOR_RESTARTED["at"] = -1e9
    assert house.calls == [("restart", (rt.CLIENT,))] * 3


async def test_r8_delta_1_the_daily_counts_free_after_24_hours(house):
    for _ in range(bl.FRIEND_DAILY_MAX):
        await _lockout()
        bl.dial_ok(KEY)
        svc._TOR_RESTARTED["at"] = -1e9
    bl._FRIEND_RESTARTS[KEY] = [t - bl.DAY_SEC - 1 for t in bl._FRIEND_RESTARTS[KEY]]
    bl._HOUSE_RESTARTS[:] = [t - bl.DAY_SEC - 1 for t in bl._HOUSE_RESTARTS]
    await _lockout()
    assert len(house.calls) == bl.FRIEND_DAILY_MAX + 1


def _stuck(monkeypatch) -> None:
    t0 = time.monotonic() - fc.TOR_STUCK_AFTER_SEC - 1
    monkeypatch.setattr(fc, "_TOR", {"since": None, "failures": 0})
    for _ in range(fc.TOR_STUCK_FAILURES):
        fc.tor_failed("timed out", now=t0)
    assert fc.tor_looks_stuck()


async def test_r8_delta_1_a_tor_watch_restart_counts_against_the_house_cap(house, monkeypatch):
    _stuck(monkeypatch)
    await svc._tor_watch()
    assert house.calls == [("restart", (rt.CLIENT,))]
    assert len(bl._HOUSE_RESTARTS) == 1


async def test_r8_delta_1_tor_watch_is_held_by_the_house_cap(house, monkeypatch):
    now = time.monotonic()
    bl._HOUSE_RESTARTS[:] = [now - 1] * bl.HOUSE_DAILY_MAX
    _stuck(monkeypatch)
    await svc._tor_watch()
    assert house.calls == []


@pytest.mark.parametrize("how", ["never", "off", "not running"])
async def test_info_tor_watch_meets_condition_2(house, monkeypatch, how):
    """_tor_watch restarts only under the lock and while Tor is meant to run
    (before, a stop could land between its check and its restart)."""
    _stuck(monkeypatch)
    if how == "off":
        svc._STATE["status"] = "stopped"
    elif how == "not running":
        svc._STATE["applied"] = SimpleNamespace(run=False)
    with egress.override_policy("never" if how == "never" else "always"):
        await svc._tor_watch()
    assert house.calls == []


async def test_info_tor_watch_waits_for_a_reconcile_in_flight(house, monkeypatch):
    _stuck(monkeypatch)
    await svc._LOCK.acquire()
    try:
        task = asyncio.ensure_future(svc._tor_watch())
        await asyncio.sleep(0)
        assert house.calls == []              # waiting on the lock
        svc._STATE["status"] = "stopped"      # the reconcile stopped Tor
    finally:
        svc._LOCK.release()
    await task
    assert house.calls == []


@pytest.mark.parametrize("key", [b"", b"\x01" * 31, b"\x01" * 33, "not bytes", None])
async def test_info_only_32_byte_keys_are_marked(house, key):
    bl.note_back(key)
    assert bl._BACK == {}
    bl.dial_failed(key, time.monotonic(), NOT_FOUND)
    await _settle()
    assert house.calls == []


async def test_info_the_marks_cannot_grow_past_their_bound(house, monkeypatch):
    monkeypatch.setattr(bl, "MAX_MARKS", 8)
    for i in range(1, 40):
        bl.note_back(_friend(i))
    assert len(bl._BACK) == 8
    assert _friend(39) in bl._BACK and _friend(1) not in bl._BACK   # the oldest went


async def test_info_marks_past_their_window_are_dropped_when_noting(house):
    bl.note_back(KEY)
    bl._BACK[KEY] -= bl.BACK_WINDOW_SEC + 1
    bl.note_back(OTHER)
    assert KEY not in bl._BACK and OTHER in bl._BACK


async def test_the_watch_takes_at_most_its_share_and_leaves_the_rest_for_friends(house, monkeypatch):
    """Security, read of 72d0e07f6: a long outage restarts every 30 minutes
    and would use up the house's 8; the watch takes at most WATCH_DAILY_MAX."""
    for _ in range(bl.WATCH_DAILY_MAX + 3):
        _stuck(monkeypatch)
        await svc._tor_watch()
        svc._TOR_RESTARTED["at"] = -1e9
    assert len(house.calls) == bl.WATCH_DAILY_MAX
    await _lockout()                          # a friend's real restart the next morning
    assert len(house.calls) == bl.WATCH_DAILY_MAX + 1


async def test_the_cap_line_is_written_once_an_hour_not_every_look(house, monkeypatch, caplog):
    caplog.set_level("INFO", logger=bl.__name__)
    bl._HOUSE_RESTARTS[:] = [time.monotonic() - 1] * bl.HOUSE_DAILY_MAX
    for _ in range(5):
        _stuck(monkeypatch)
        await svc._tor_watch()
        svc._TOR_RESTARTED["at"] = -1e9
    assert caplog.text.count("automatic restarts in the last 24 hours") == 1
    assert house.calls == []
