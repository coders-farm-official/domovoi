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
    for name in ("stop", "start", "remove", "reload"):
        monkeypatch.setattr(rt, name, forbidden)
    states = {KEY: "active", OTHER: "active"}

    @contextlib.asynccontextmanager
    async def db():
        yield None

    async def friend_by_house(_s, key):
        state = states.get(bytes(key))
        return None if state is None else SimpleNamespace(state=state)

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
    if state is None:
        del house.states[KEY]
    else:
        house.states[KEY] = state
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
