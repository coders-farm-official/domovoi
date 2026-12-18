"""Security's read of the early lockout report (2026-12-16): its eight
conditions, tested (design-notes 1.6.0/RESTART-STALL.md, "Delta 2026-12-16")."""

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
from domovoi.tests.test_friend_houses_back_lookup_early import _no_answer, _warm


@pytest.fixture
def reports(monkeypatch):
    bl._reset_for_tests()
    seen: list[tuple] = []
    monkeypatch.setattr(bl, "dial_failed", lambda k, began, why: seen.append((k, why)))
    monkeypatch.setattr(fc.sys, "platform", "linux")
    yield seen
    bl._reset_for_tests()


async def test_an_answer_at_44_s_or_a_dial_ending_at_30_s_reports_nothing(reports, monkeypatch):
    """Condition 2, scaled (with room for a coarse timer): the wait is
    0.6 s; one dial ends at about 0.2 s, Tor answers the other at about
    0.4 s."""
    monkeypatch.setattr(bl, "BACK_SOCKS_WAIT_SEC", 0.6)
    bl.note_back(KEY)
    late_answer = bl.DialWatch(KEY, time.monotonic())
    ended = bl.DialWatch(KEY, time.monotonic())
    late_answer.arm()
    ended.arm()
    await asyncio.sleep(0.2)
    ended.close()
    await asyncio.sleep(0.2)
    late_answer.answered()
    await asyncio.sleep(0.6)
    assert reports == []


async def test_a_cancelled_dial_leaves_no_timer(reports, monkeypatch):
    monkeypatch.setattr(bl, "BACK_SOCKS_WAIT_SEC", 0.1)
    bl.note_back(KEY)

    async def hang(connect, **kw):
        await asyncio.sleep(10)

    monkeypatch.setattr(fc, "dial", hang)
    task = asyncio.ensure_future(fc.open_session("/nowhere", onion="x" * 56, keys=None, me=None,
                                                 friend=SimpleNamespace(house_key=KEY)))
    await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.2)
    assert reports == []


async def test_a_socks_answer_then_a_failed_or_hung_handshake_reports_nothing_early(reports, monkeypatch):
    """Condition 3: once Tor answered, the handshake's own deadlines apply;
    the DFH1 fallback's second stream isn't watched either."""
    monkeypatch.setattr(bl, "BACK_SOCKS_WAIT_SEC", 0.05)
    bl.note_back(KEY)

    class Writer:
        def close(self):
            pass

    async def connected(path):
        return object(), Writer()

    async def socks_ok(reader, writer, onion, port=80, *, isolation=None):
        return None                                          # Tor answered: the stream is open

    async def two_streams_then_hang(connect, **kw):
        await connect()                                      # DFH2, closed before message 2
        await connect()                                      # the DFH1 fallback
        await asyncio.sleep(0.2)                             # its handshake hangs
        raise fc.Unreachable("timed out reaching the friend house")

    monkeypatch.setattr(fc.asyncio, "open_unix_connection", connected, raising=False)
    monkeypatch.setattr(fc, "socks_connect", socks_ok)
    monkeypatch.setattr(fc, "dial", two_streams_then_hang)
    with pytest.raises(fc.Unreachable):
        await fc.open_session("/nowhere", onion="x" * 56, keys=None, me=None,
                              friend=SimpleNamespace(house_key=KEY))
    assert [why for _k, why in reports if why == bl.NO_ANSWER] == []


async def test_an_early_report_then_tors_own_timeout_for_the_same_dial_is_one_restart(house, monkeypatch):  # noqa: F811
    """Condition 4: the restart changes the client Tor, so the same dial's
    later end (begun before that change) never counts."""
    _warm(monkeypatch)
    real = rt.restart

    async def restart_marks_the_change(roles=rt.ROLES):
        with rt._ClientChange(tuple(roles)):
            await real(roles)

    monkeypatch.setattr(rt, "restart", restart_marks_the_change)
    bl.dial_ok(OTHER)
    bl.note_back(KEY)
    began = time.monotonic()                                 # after the "I'm back"
    bl.dial_failed(KEY, began, bl.NO_ANSWER)
    await _settle()
    svc._TOR_RESTARTED["at"] = -1e9
    bl._SPENT.pop(KEY, None)                                 # even without condition 1
    for why in ("timed out", "the Tor daemon closed the connection"):
        bl.dial_failed(KEY, began, why)
        await _settle()
    assert house.calls == [("restart", (rt.CLIENT,))]


async def test_the_cycle_through_the_early_path_stops_at_the_friend_and_house_caps(house, monkeypatch):  # noqa: F811
    _warm(monkeypatch)
    for _ in range(bl.FRIEND_DAILY_MAX + 3):                 # one friend, reachable then not
        bl.dial_ok(KEY)
        bl.dial_ok(OTHER)
        await _no_answer()
        svc._TOR_RESTARTED["at"] = -1e9
        _warm(monkeypatch)
    assert len(house.calls) == bl.FRIEND_DAILY_MAX
    monkeypatch.setattr(bl, "HOUSE_DAILY_MAX", bl.FRIEND_DAILY_MAX + 3)
    for i in range(10, 15):                                  # five more friends
        bl.dial_ok(OTHER)
        await _no_answer(bytes([i]) * 32)
        svc._TOR_RESTARTED["at"] = -1e9
        _warm(monkeypatch)
    assert len(house.calls) == bl.HOUSE_DAILY_MAX


async def test_the_success_table_cannot_grow_past_its_bound(house, monkeypatch):  # noqa: F811
    monkeypatch.setattr(bl, "MAX_MARKS", 8)
    for i in range(1, 40):
        bl.dial_ok(bytes([i]) * 32)
    bl.dial_ok(b"short")                                     # not a house key: ignored
    assert len(bl._OK_AT) == 8 and b"short" not in bl._OK_AT
    bl._OK_AT[bytes([39]) * 32] -= bl.OTHER_OK_WITHIN_SEC + 1
    bl.dial_ok(OTHER)
    assert bytes([39]) * 32 not in bl._OK_AT                 # past its age: pruned


async def test_the_early_report_is_not_a_stuck_tor_count(house, monkeypatch):  # noqa: F811
    """Condition 7: the early report never calls tor_failed."""
    monkeypatch.setattr(fc, "_TOR", {"since": None, "failures": 0})
    _warm(monkeypatch)
    await _no_answer()
    assert fc._TOR == {"since": None, "failures": 0}


async def test_a_house_removed_and_re_added_again_and_again_takes_only_its_share(house, monkeypatch):  # noqa: F811
    """Security on #515: arming on "friend added" must not let one house,
    removed and re-added over and over, take more than its per-friend cap
    (the count is by house key, and a removal keeps it)."""
    _warm(monkeypatch)
    for _ in range(bl.FRIEND_DAILY_MAX + 3):
        bl.note_friend_added(KEY)                  # re-added
        bl.dial_failed(KEY, time.monotonic(), "timed out")
        await _settle()
        bl.forget(KEY)                             # removed again
        svc._TOR_RESTARTED["at"] = -1e9
        _warm(monkeypatch)
    assert len(house.calls) == bl.FRIEND_DAILY_MAX


async def test_the_clock_starts_at_the_socks_request_not_the_dial(reports, monkeypatch):
    """Security's read of 87aafd5a8: dial() reads the database before any
    SOCKS request. A slow read is not Tor failing to answer; only time
    after the request is sent counts."""
    monkeypatch.setattr(bl, "BACK_SOCKS_WAIT_SEC", 0.3)
    bl.note_back(KEY)

    class Writer:
        def close(self):
            pass

    async def connected(path):
        return object(), Writer()

    async def socks_ok(reader, writer, onion, port=80, *, isolation=None):
        return None

    async def slow_db_then_connect(connect, **kw):
        await asyncio.sleep(0.5)        # longer than the wait, before any request
        await connect()                 # Tor answers at once
        raise fc.Unreachable("the friend house refused it")

    monkeypatch.setattr(fc.asyncio, "open_unix_connection", connected, raising=False)
    monkeypatch.setattr(fc, "socks_connect", socks_ok)
    monkeypatch.setattr(fc, "dial", slow_db_then_connect)
    with pytest.raises(fc.Unreachable):
        await fc.open_session("/nowhere", onion="x" * 56, keys=None, me=None,
                              friend=SimpleNamespace(house_key=KEY))
    await asyncio.sleep(0.4)
    assert [why for _k, why in reports if why == bl.NO_ANSWER] == []


async def test_a_hanging_socks_request_is_reported_once_armed(reports, monkeypatch):
    monkeypatch.setattr(bl, "BACK_SOCKS_WAIT_SEC", 0.1)
    bl.note_back(KEY)

    class Writer:
        def close(self):
            pass

    async def connected(path):
        return object(), Writer()

    async def socks_hangs(reader, writer, onion, port=80, *, isolation=None):
        await asyncio.sleep(0.4)
        raise fc.Unreachable("timed out")

    async def dial_now(connect, **kw):
        await connect()

    monkeypatch.setattr(fc.asyncio, "open_unix_connection", connected, raising=False)
    monkeypatch.setattr(fc, "socks_connect", socks_hangs)
    monkeypatch.setattr(fc, "dial", dial_now)
    with pytest.raises(fc.Unreachable):
        await fc.open_session("/nowhere", onion="x" * 56, keys=None, me=None,
                              friend=SimpleNamespace(house_key=KEY))
    assert [why for _k, why in reports].count(bl.NO_ANSWER) == 1


# ─── a client Tor Docker restarted on its own (Security, via Core) ───────


def _docker_says(monkeypatch, age):
    async def client_age():
        return age

    monkeypatch.setattr(rt, "client_age", client_age)


async def test_a_client_tor_docker_just_restarted_is_cold_for_the_early_path(house, monkeypatch):  # noqa: F811
    """The core's own record says warm (it made no change), but Docker
    restarted the container 30 s ago after a crash: no early restart. Before,
    the early path took it for warm and restarted it needlessly."""
    _warm(monkeypatch)                                    # the core's record: warm
    _docker_says(monkeypatch, 30.0)
    bl.dial_ok(OTHER)
    await _no_answer()
    assert house.calls == []


async def test_a_success_before_dockers_restart_does_not_count(house, monkeypatch):  # noqa: F811
    """Another friend was reached, but before the container's own restart:
    no proof this Tor works, so no early restart."""
    _warm(monkeypatch)
    bl.dial_ok(OTHER)
    bl._OK_AT[OTHER] -= 600.0                             # reached 10 min ago (still in the window
    monkeypatch.setattr(bl, "OTHER_OK_WITHIN_SEC", 3600.0)  # for this test)...
    _docker_says(monkeypatch, 300.0)                      # ...but Docker restarted it 5 min ago
    await _no_answer()
    assert house.calls == []


async def test_docker_unable_to_say_means_no_early_restart(house, monkeypatch):  # noqa: F811
    _warm(monkeypatch)
    _docker_says(monkeypatch, None)
    bl.dial_ok(OTHER)
    await _no_answer()
    assert house.calls == []


async def test_tors_own_answer_needs_no_docker_age(house, monkeypatch):  # noqa: F811
    """Only the early report asks Docker: Tor's own "timed out" still counts."""
    _warm(monkeypatch)
    _docker_says(monkeypatch, 5.0)
    await _lockout(why="timed out")
    assert house.calls == [("restart", (rt.CLIENT,))]


async def test_client_age_reads_dockers_start_time(monkeypatch):
    from datetime import datetime, timedelta, timezone

    started = (datetime.now(timezone.utc) - timedelta(seconds=90)).strftime("%Y-%m-%dT%H:%M:%S.123456789Z")
    seen: list[tuple] = []

    async def docker(*args, **kw):
        seen.append(args)
        return 0, started + "\n", ""

    monkeypatch.setattr(rt, "_docker", docker)
    age = await rt.client_age()
    assert 85 <= age <= 120 and seen[0][:3] == ("inspect", "-f", "{{.State.StartedAt}}")

    async def missing(*args, **kw):
        return 1, "", "No such container"

    monkeypatch.setattr(rt, "_docker", missing)
    assert await rt.client_age() is None
