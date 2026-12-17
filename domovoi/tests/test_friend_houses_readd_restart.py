"""A friend added again soon after this house dialled it: the reconcile
restarts the client Tor instead of a SIGHUP, under every automatic
restart's checks and caps (design-notes 1.6.0/READD-RESTART.md, Security's
conditions 1-9; retest 10 item 4)."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from domovoi import egress
from domovoi.friend_houses import back_lookup as bl
from domovoi.friend_houses import connect as fc
from domovoi.friend_houses import service as svc
from domovoi.friend_houses import session as fs
from domovoi.friend_houses import tor_runtime as rt
from domovoi.tests.test_friend_houses_back_lookup import house  # noqa: F401 - the shared fixture

KEY = bytes(range(32))
OTHER = bytes([7]) * 32


def _readd(key: bytes = KEY, *, dialled_ago: float | None = 60.0) -> tuple[bytes, float, float | None]:
    """A dial ``dialled_ago`` seconds back (None: none), then the add; the
    hand-off the reconcile would take."""
    if dialled_ago is not None:
        bl.note_dial(key, time.monotonic() - dialled_ago)
    bl.note_readd(key)
    (took,) = [r for r in bl.take_readds() if r[0] == key]
    return took


# ─── The record (conditions 3, 5, 9) ──────────────────────────────────────


async def test_open_session_records_the_dial_whatever_it_ends_in(monkeypatch) -> None:
    """A connect to the friend's house onion is recorded whatever it ends in
    (through, failed, cancelled); a dial refused before connecting is not
    (Security's nit on 780fb7163: it could cost one unneeded restart)."""
    bl._reset_for_tests()
    monkeypatch.setattr(fc.sys, "platform", "linux")
    monkeypatch.setattr(bl, "dial_failed", lambda *a: None)
    monkeypatch.setattr(bl, "dial_ok", lambda *a: None)
    monkeypatch.setattr(fc, "tor_failed", lambda *a, **k: None)
    monkeypatch.setattr(fc, "tor_ok", lambda: None)
    monkeypatch.setattr(fc, "fresh_route", lambda onion: None)
    friend = SimpleNamespace(house_key=KEY)
    writer = SimpleNamespace(close=lambda: None)

    async def tor(path):
        return SimpleNamespace(), writer

    async def socks(reader, w, onion, isolation=None):
        return None

    monkeypatch.setattr(fc.asyncio, "open_unix_connection", tor, raising=False)
    monkeypatch.setattr(fc, "socks_connect", socks)

    async def connects_then_fails(connect, **kw):
        await connect()
        raise fc.Unreachable("onion descriptor not found")

    monkeypatch.setattr(fc, "dial", connects_then_fails)
    with pytest.raises(fc.Unreachable):
        await fc.open_session("/nowhere", onion="x" * 56, keys=None, me=None, friend=friend)
    first = bl._DIALLED_AT[KEY]
    bl._DIALLED_AT.clear()

    async def connects_and_works(connect, **kw):
        await connect()
        return SimpleNamespace()

    monkeypatch.setattr(fc, "dial", connects_and_works)
    monkeypatch.setattr(fc.fid, "parse_onion", lambda o: b"o")
    await fc.open_session("/nowhere", onion="x" * 56, keys=None, me=None, friend=friend)
    assert bl._DIALLED_AT[KEY] >= first
    bl._DIALLED_AT.clear()

    async def connects_then_hangs(connect, **kw):
        await connect()
        await asyncio.Event().wait()

    monkeypatch.setattr(fc, "dial", connects_then_hangs)
    task = asyncio.create_task(fc.open_session("/nowhere", onion="x" * 56, keys=None, me=None, friend=friend))
    for _ in range(5):
        await asyncio.sleep(0)
    task.cancel()                                        # goodbye's 10 s wait cancels its dial
    with pytest.raises(asyncio.CancelledError):
        await task
    assert KEY in bl._DIALLED_AT                         # a cancelled dial counts too
    bl._DIALLED_AT.clear()

    async def refused_before_connecting(connect, **kw):
        raise fs.SessionRefused("this house isn't ready for DFH2 yet")

    monkeypatch.setattr(fc, "dial", refused_before_connecting)
    with pytest.raises(fs.SessionRefused):
        await fc.open_session("/nowhere", onion="x" * 56, keys=None, me=None, friend=friend)
    assert KEY not in bl._DIALLED_AT                     # never connected: nothing to restart for
    bl._reset_for_tests()


async def test_a_dial_to_a_pairing_address_is_not_recorded(monkeypatch) -> None:
    """Condition 9: a request's dial goes to the other house's pairing
    onion, which says nothing about its house onion's lookups."""
    bl._reset_for_tests()
    monkeypatch.setattr(fc.sys, "platform", "linux")

    async def no_tor(path):
        raise OSError("no socket")

    monkeypatch.setattr(fc.asyncio, "open_unix_connection", no_tor, raising=False)
    monkeypatch.setattr(fc, "fresh_route", lambda onion: None)
    with pytest.raises(fc.Unreachable):
        await fc.open_stream("/nowhere", onion="x" * 56)
    assert bl._DIALLED_AT == {}


def test_the_record_is_pruned_and_bounded(monkeypatch) -> None:
    bl._reset_for_tests()
    now = time.monotonic()
    bl.note_dial(KEY, now - bl.BACK_WINDOW_SEC - 5)
    bl.note_dial(OTHER, now)
    assert KEY not in bl._DIALLED_AT and OTHER in bl._DIALLED_AT       # past 15 min: gone
    monkeypatch.setattr(bl, "MAX_MARKS", 3)
    for i in range(1, 6):
        bl.note_dial(bytes([i]) * 32, now + i)
    assert len(bl._DIALLED_AT) == 3 and bytes([5]) * 32 in bl._DIALLED_AT
    for i in range(1, 6):
        bl.note_readd(bytes([i]) * 32)
    assert len(bl._READD) == 3
    bl._reset_for_tests()


def test_forget_keeps_the_dial_record() -> None:
    """The removal is what makes the record useful: forget() drops the
    detector's marks, not the dial (and the notice's dial never counts on
    the detector path, condition 3)."""
    bl._reset_for_tests()
    bl.note_back(KEY)
    bl.note_dial(KEY, time.monotonic())
    bl.forget(KEY)
    assert KEY not in bl._BACK and KEY in bl._DIALLED_AT
    bl._reset_for_tests()


# ─── The rule (conditions 4, 8) ───────────────────────────────────────────


def test_the_dial_must_be_before_the_add_recent_and_since_the_client_started() -> None:
    now = time.monotonic()
    assert bl.dialled_before(now - 60, now - 1, 3600.0, now)
    assert not bl.dialled_before(None, now - 1, 3600.0, now)                   # never dialled
    assert not bl.dialled_before(now, now - 1, 3600.0, now)                    # the add's own dial
    assert not bl.dialled_before(now - bl.BACK_WINDOW_SEC - 1, now, 1e9, now)  # older than 15 min
    assert not bl.dialled_before(now - 60, now - 1, 30.0, now)                 # before the client's start
    assert not bl.dialled_before(now - 60, now - 1, None, now)                 # Docker can't say


def test_the_adds_own_dial_never_qualifies_condition_8() -> None:
    """The accept's own dial can begin before the reconcile runs: the
    hand-off read the record at the add, so a first friending stays a
    SIGHUP even with that dial in flight."""
    bl._reset_for_tests()
    bl.note_readd(KEY)                                   # first-time accept: no earlier dial
    bl.note_dial(KEY, time.monotonic())                  # deliver_accept's dial begins
    ((key, set_at, began),) = bl.take_readds()
    assert key == KEY and began is None
    # And an earlier dial is not replaced by the add's own:
    bl.note_dial(OTHER, time.monotonic() - 60)
    earlier = bl._DIALLED_AT[OTHER]
    bl.note_readd(OTHER)
    bl.note_dial(OTHER, time.monotonic())
    ((_, _, began),) = bl.take_readds()
    assert began == earlier
    bl._reset_for_tests()


# ─── The hand-off (condition 2) ───────────────────────────────────────────


def test_the_hand_off_is_taken_once_and_expires(monkeypatch) -> None:
    bl._reset_for_tests()
    bl.note_readd(KEY)
    assert [k for k, _, _ in bl.take_readds()] == [KEY]
    assert bl.take_readds() == []                        # an unrelated later reconcile finds none
    bl.note_readd(KEY)
    later = time.monotonic() + bl.READD_HANDOFF_SEC + 1
    monkeypatch.setattr(bl.time, "monotonic", lambda: later)
    assert bl.take_readds() == []                        # nobody took it in time: today's SIGHUP
    bl._reset_for_tests()


# ─── The restart (conditions 1, 3, 6, 7) ──────────────────────────────────


async def test_a_readd_after_a_dial_restarts_the_client_once(house, caplog) -> None:  # noqa: F811
    key, set_at, began = _readd()
    assert await bl.restart_for_readd(key, set_at, began)
    assert house.calls == [("restart", (rt.CLIENT,))]
    assert "added again soon after this house reached it" in caplog.text
    assert svc._TOR_RESTARTED["at"] > 0 and bl._FRIEND_RESTARTS[KEY]   # the detector's own counters


@pytest.mark.parametrize("dialled_ago", [None, bl.BACK_WINDOW_SEC + 5])
async def test_no_recent_dial_means_the_sighup(house, dialled_ago) -> None:  # noqa: F811
    key, set_at, began = _readd(dialled_ago=dialled_ago)
    assert not await bl.restart_for_readd(key, set_at, began)
    assert house.calls == []


async def test_a_dial_before_the_client_last_started_means_the_sighup(house, monkeypatch) -> None:  # noqa: F811
    async def young():
        return 10.0                                       # the client started 10 s ago (Docker's clock)

    monkeypatch.setattr(rt, "client_age", young)
    key, set_at, began = _readd(dialled_ago=60.0)
    assert not await bl.restart_for_readd(key, set_at, began)
    assert house.calls == []


async def test_an_unknown_client_age_means_the_sighup(house, monkeypatch) -> None:  # noqa: F811
    async def unknown():
        return None

    monkeypatch.setattr(rt, "client_age", unknown)
    key, set_at, began = _readd()
    assert not await bl.restart_for_readd(key, set_at, began)
    assert house.calls == []


async def test_internet_never_means_the_sighup(house) -> None:  # noqa: F811
    key, set_at, began = _readd()
    with egress.override_policy("never"):
        assert not await bl.restart_for_readd(key, set_at, began)
    assert house.calls == []


@pytest.mark.parametrize("state", ["gone", "blocked"])
async def test_a_removed_or_blocked_house_never_restarts(house, state) -> None:  # noqa: F811
    house.states[KEY] = state
    key, set_at, began = _readd()
    assert not await bl.restart_for_readd(key, set_at, began)
    assert house.calls == []


async def test_remove_and_readd_stops_at_two_a_day_per_house_key(house) -> None:  # noqa: F811
    """The per-friend count is the detector's, by house key, and survives
    removal: cycles 600 s apart restart twice, then the cap holds."""
    for _ in range(bl.FRIEND_DAILY_MAX + 2):
        key, set_at, began = _readd()
        await bl.restart_for_readd(key, set_at, began)
        bl.dial_ok(KEY)                                  # the accept got through
        svc._TOR_RESTARTED["at"] = -1e9                  # the next cycle is 600 s later
    assert house.calls == [("restart", (rt.CLIENT,))] * bl.FRIEND_DAILY_MAX


async def test_a_detector_restart_then_a_quick_readd_does_not_restart(house) -> None:  # noqa: F811
    """The gap: a re-add inside 600 s of any automatic restart is the
    SIGHUP (today's behaviour under the #515 caps)."""
    bl.note_back(OTHER)
    bl.dial_failed(OTHER, time.monotonic(), "onion descriptor not found")
    task = bl._TASK["task"]
    if task is not None:
        await task
    assert house.calls == [("restart", (rt.CLIENT,))]
    key, set_at, began = _readd()
    assert not await bl.restart_for_readd(key, set_at, began)
    assert house.calls == [("restart", (rt.CLIENT,))]


async def test_the_house_cap_holds_readds_too(house) -> None:  # noqa: F811
    now = time.monotonic()
    bl._HOUSE_RESTARTS.extend([now - 100] * bl.HOUSE_DAILY_MAX)
    key, set_at, began = _readd()
    assert not await bl.restart_for_readd(key, set_at, began)
    assert house.calls == []


async def test_restart_client_and_readd_share_one_set_of_checks(house) -> None:  # noqa: F811
    """Condition 1: the watch's and the detector's restart_client and the
    re-add go through the same _admit."""
    import inspect

    assert "await _admit(gap=gap, friend=friend)" in inspect.getsource(bl.restart_client)
    assert "await _admit(gap=RESTART_GAP_SEC, friend=key)" in inspect.getsource(bl.restart_for_readd)
    for f in (bl.restart_client, bl.restart_for_readd):
        assert "_FRIEND_RESTARTS" not in inspect.getsource(f)   # no copy of the caps


async def test_a_failed_restart_falls_back_to_the_sighup(house, monkeypatch) -> None:  # noqa: F811
    async def broken(roles=rt.ROLES):
        raise RuntimeError("docker busy")

    monkeypatch.setattr(rt, "restart", broken)
    key, set_at, began = _readd()
    assert not await bl.restart_for_readd(key, set_at, began)   # the caller then SIGHUPs


@pytest.mark.parametrize("err", [RuntimeError("db down"), OSError("no socket")])
async def test_an_error_deciding_is_a_no_and_counts_nothing(house, monkeypatch, err) -> None:  # noqa: F811
    """Security, push B: a failure while deciding (here the friend read)
    falls back to the caller's SIGHUP; the reconcile goes on, nothing is
    counted against any cap."""
    from domovoi.friend_houses import store

    async def broken(_s, key):
        raise err

    monkeypatch.setattr(store, "friend_by_house", broken)
    readd = _readd()
    assert await svc._restart_for_readds([readd]) is False
    assert house.calls == []
    assert bl._HOUSE_RESTARTS == [] and KEY not in bl._FRIEND_RESTARTS and svc._TOR_RESTARTED["at"] < 0
