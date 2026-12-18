"""The early lockout report: a dial after a friend's "I'm back" with no SOCKS
answer from Tor within 45 s (design-notes 1.6.0/RESTART-STALL.md, "Delta
2026-12-16"; owner: "Cut to ~1 min in 1.6.0"), and its guards against a slow
but working Tor."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from domovoi.friend_houses import back_lookup as bl
from domovoi.friend_houses import connect as fc
from domovoi.friend_houses import service as svc
from domovoi.friend_houses import tor_runtime as rt
from domovoi.tests.test_friend_houses_back_lookup import KEY, OTHER, _lockout, _settle, house  # noqa: F401


def _warm(monkeypatch, *, ago: float = 1000.0) -> None:
    """The client Tor last changed ``ago`` seconds ago."""
    monkeypatch.setattr(rt, "_CLIENT_CHANGE", {"at": time.monotonic() - ago, "busy": 0})


async def _no_answer(key: bytes = KEY) -> None:
    bl.note_back(key)
    bl.dial_failed(key, time.monotonic(), bl.NO_ANSWER)
    await _settle()


async def test_no_answer_counts_when_tor_works_for_another_friend(house, monkeypatch):  # noqa: F811
    _warm(monkeypatch)
    bl.dial_ok(OTHER)                         # another friend reached just now
    await _no_answer()
    assert house.calls == [("restart", (rt.CLIENT,))]


async def test_no_answer_from_a_cold_tor_counts_nothing(house, monkeypatch):  # noqa: F811
    """A Tor still building its first circuits after a start: slow, not locked out."""
    _warm(monkeypatch, ago=bl.CLIENT_WARM_SEC - 30)
    bl.dial_ok(OTHER)
    await _no_answer()
    assert house.calls == []


async def test_no_answer_with_no_other_friend_reached_counts_nothing(house, monkeypatch):  # noqa: F811
    """A slow network slows every dial: with nothing else getting through, it
    isn't this onion's lockout (and a one-friend house keeps Tor's 120 s)."""
    _warm(monkeypatch)
    await _no_answer()
    assert house.calls == []


async def test_a_success_from_before_the_last_tor_change_doesnt_count(house, monkeypatch):  # noqa: F811
    _warm(monkeypatch)
    bl._OK_AT[OTHER] = rt.client_changed_at() - 1   # reached, but by the Tor before this one
    await _no_answer()
    assert house.calls == []


async def test_only_another_friends_success_counts_not_this_ones(house, monkeypatch):  # noqa: F811
    _warm(monkeypatch)
    bl._OK_AT[KEY] = time.monotonic()
    await _no_answer()
    assert house.calls == []


async def test_tors_own_answers_still_count_without_the_extra_guards(house, monkeypatch):  # noqa: F811
    """The guards are for NO_ANSWER only: Tor's own "timed out" counts as before."""
    _warm(monkeypatch, ago=bl.CLIENT_WARM_SEC + 10)
    await _lockout(why="timed out")
    assert house.calls == [("restart", (rt.CLIENT,))]


async def test_a_slow_but_working_onion_costs_one_restart_then_the_friend_cap(house, monkeypatch):  # noqa: F811
    """Every guard holds and the onion is merely slow, over and over: one
    restart until a dial gets through, and after that the daily cap."""
    _warm(monkeypatch)
    for _ in range(6):
        bl.dial_ok(OTHER)
        await _no_answer()
        svc._TOR_RESTARTED["at"] = -1e9
        _warm(monkeypatch)
    assert house.calls == [("restart", (rt.CLIENT,))]      # condition 1: not again for it
    for _ in range(4):
        bl.dial_ok(KEY)                                     # it got through, then slow again
        bl.dial_ok(OTHER)
        await _no_answer()
        svc._TOR_RESTARTED["at"] = -1e9
        _warm(monkeypatch)
    assert len(house.calls) == bl.FRIEND_DAILY_MAX


# ─── the watch itself (connect.open_session's SOCKS step) ────────────────


async def test_the_watch_reports_when_tor_gives_no_answer(monkeypatch):
    bl._reset_for_tests()
    monkeypatch.setattr(bl, "BACK_SOCKS_WAIT_SEC", 0.05)
    seen: list[tuple] = []
    monkeypatch.setattr(bl, "dial_failed", lambda k, began, why: seen.append((k, why)))
    bl.note_back(KEY)
    watch = bl.DialWatch(KEY, time.monotonic())
    watch.arm()
    await asyncio.sleep(0.15)
    watch.close()
    assert seen == [(KEY, bl.NO_ANSWER)]
    bl._reset_for_tests()


async def test_an_answer_in_time_or_no_im_back_reports_nothing(monkeypatch):
    bl._reset_for_tests()
    monkeypatch.setattr(bl, "BACK_SOCKS_WAIT_SEC", 0.05)
    seen: list[tuple] = []
    monkeypatch.setattr(bl, "dial_failed", lambda k, began, why: seen.append((k, why)))
    bl.note_back(KEY)
    answered = bl.DialWatch(KEY, time.monotonic())
    answered.arm()
    answered.answered()                                     # Tor answered in time
    nobody = bl.DialWatch(OTHER, time.monotonic())          # OTHER never said "I'm back"
    before = bl.DialWatch(KEY, bl._BACK[KEY] - 1)           # a dial begun before it
    nobody.arm()
    before.arm()
    await asyncio.sleep(0.15)
    for w in (answered, nobody, before):
        w.close()
    assert seen == []
    bl._reset_for_tests()


async def test_open_session_watches_the_socks_step_and_always_closes_the_watch(monkeypatch):
    events: list[str] = []

    class Watch:
        def __init__(self, key, began):
            events.append("watch")

        def arm(self):
            events.append("arm")

        def answered(self):
            events.append("answered")

        def close(self):
            events.append("close")

    monkeypatch.setattr(bl, "DialWatch", Watch)
    monkeypatch.setattr(bl, "dial_failed", lambda *a: None)
    monkeypatch.setattr(fc.sys, "platform", "linux")

    async def dial_with_socks(connect, **kw):
        await connect()

    async def no_tor(path):
        raise OSError("no socket")

    monkeypatch.setattr(fc, "dial", dial_with_socks)
    monkeypatch.setattr(fc.asyncio, "open_unix_connection", no_tor, raising=False)  # absent on Windows
    with pytest.raises(fc.Unreachable):
        await fc.open_session("/nowhere", onion="x" * 56, keys=None, me=None,
                              friend=SimpleNamespace(house_key=KEY))
    assert events[0] == "watch" and events[-1] == "close"
