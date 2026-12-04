"""A turn's writes when its session, or the whole loop, closes (CI flake
2026-12-04).

A turn cancelled by its socket's close starts its INTERRUPTED history
write as it unwinds, after the close began, in a task of its own held in
streaming._TIMING_WRITES. When the loop ended right after (a test's loop,
a stopping core), that write was still between its UPDATE and its COMMIT:
the loop's cancel-everything had already passed, so nothing cancelled it,
and the async-generator cleanup couldn't roll back a connection still
waiting on a statement. The held task kept the connection alive, "idle in
transaction" with its row lock, and every later TRUNCATE on that test
worker timed out (db_session).

Covered here: session_scope drops a connection it can't roll back
(db/session.py), a session's close waits for the writes it started
(StreamSession._wait_for_own_writes), and the core's stop cancels, and so
rolls back, what is still running (streaming.drain_writes).
"""

from __future__ import annotations

import asyncio
import time

from sqlalchemy import text

from domovoi import streaming
from domovoi.db.session import engine, session_scope
from domovoi.streaming import StreamSession
from domovoi.tests.conftest import requires_db


async def _idle_in_transaction() -> list[tuple]:
    async with engine.connect() as conn:
        return list((await conn.execute(text(
            "SELECT pid, left(query, 120) FROM pg_stat_activity "
            "WHERE datname = current_database() AND pid <> pg_backend_pid() "
            "AND state LIKE 'idle in transaction%'"
        ))).all())


async def _end_leftovers(pids: list[int]) -> None:
    """A failing run must not poison the worker's later tests."""
    if not pids:
        return
    async with engine.connect() as conn:
        for pid in pids:
            await conn.execute(text("SELECT pg_terminate_backend(:p)"), {"p": pid})


# The statement the write is in when its loop closes: long enough to be
# seen running from outside, short enough for the test to wait it out.
_IN_FLIGHT_SQL = "SELECT pg_sleep(0.8)"


async def _statement_running() -> bool:
    async with engine.connect() as conn:
        return bool((await conn.execute(text(
            "SELECT count(*) FROM pg_stat_activity "
            "WHERE datname = current_database() AND pid <> pg_backend_pid() "
            "AND state = 'active' AND query = :q"
        ), {"q": _IN_FLIGHT_SQL})).scalar())


def _loop_closes_under_a_write(held: set[asyncio.Task], seen: list[str]) -> None:
    """In a loop of its own: a turn is cancelled by the loop's end and, as
    it unwinds, starts a held write that is mid-statement when the loop
    closes (asyncio.run's cancel-everything has already gone by). The turn
    lets the loop close only once the server shows that statement running,
    however slow the connect: ``seen`` says it did."""

    async def write() -> None:
        async with session_scope() as s:
            await s.execute(text("SELECT 1"))
            await s.execute(text(_IN_FLIGHT_SQL))

    async def turn() -> None:
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            task = asyncio.create_task(write())
            held.add(task)
            task.add_done_callback(held.discard)
            # The rest of the turn's unwinding lasts until the write's
            # statement is on the server.
            deadline = time.monotonic() + 20.0
            while time.monotonic() < deadline and not task.done():
                if await _statement_running():
                    seen.append("statement in flight at the loop's close")
                    break
                await asyncio.sleep(0.02)
            raise

    async def main() -> None:
        asyncio.create_task(turn())
        await asyncio.sleep(0.05)

    asyncio.run(main())


@requires_db
async def test_a_loop_closing_under_a_held_write_leaves_no_transaction_open(db_session):
    held: set[asyncio.Task] = set()  # like streaming._TIMING_WRITES: never let go
    seen: list[str] = []
    await asyncio.to_thread(_loop_closes_under_a_write, held, seen)
    # The case under test really happened: the loop closed mid-statement.
    assert seen == ["statement in flight at the loop's close"]
    # Past the statement's end on the server: a leaked transaction now
    # reads "idle in transaction".
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline and await _statement_running():
        await asyncio.sleep(0.05)
    await asyncio.sleep(0.2)
    left = await _idle_in_transaction()
    try:
        assert left == [], f"a connection was left idle in a transaction: {left}"
    finally:
        await _end_leftovers([row[0] for row in left])
        held.clear()


@requires_db
async def test_the_core_stop_cancels_a_write_still_running_and_it_rolls_back(db_session):
    started = asyncio.Event()

    async def slow_write() -> None:
        async with session_scope() as s:
            await s.execute(text("SELECT 1"))
            started.set()
            await asyncio.sleep(30)

    task = asyncio.create_task(slow_write())
    streaming._TIMING_WRITES.add(task)
    task.add_done_callback(streaming._TIMING_WRITES.discard)
    await asyncio.wait_for(started.wait(), 10)
    assert len(await _idle_in_transaction()) == 1

    late = await streaming.drain_writes(timeout=0.1)

    assert late == 1
    assert task.cancelled()
    assert task not in streaming._TIMING_WRITES
    left = await _idle_in_transaction()
    try:
        assert left == []
    finally:
        await _end_leftovers([row[0] for row in left])


async def test_drain_writes_waits_for_writes_that_finish_in_time():
    done: list[str] = []

    async def write() -> None:
        await asyncio.sleep(0.1)
        done.append("written")

    task = asyncio.create_task(write())
    streaming._TIMING_WRITES.add(task)
    task.add_done_callback(streaming._TIMING_WRITES.discard)

    assert await streaming.drain_writes(timeout=5.0) == 0
    assert done == ["written"]


async def test_a_session_close_waits_for_the_write_its_cancelled_turn_starts():
    """The close cancels the turn; the turn's INTERRUPTED write only starts
    as it unwinds. The close waits for both, bounded, and cancels nothing."""
    session = StreamSession.__new__(StreamSession)
    session.room_id = "kitchen"
    written: list[str] = []

    async def history_write() -> None:
        await asyncio.sleep(0.2)
        written.append("interrupted")

    async def turn() -> None:
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            session._track_history_write(history_write())
            raise

    session._response_task = asyncio.create_task(turn())
    await asyncio.sleep(0)
    session._response_task.cancel()  # what run()'s finally does

    await session._wait_for_own_writes()

    assert written == ["interrupted"]
    assert not session._held_writes


async def test_a_session_close_lets_go_of_a_slow_write_without_cancelling_it(monkeypatch):
    monkeypatch.setattr(streaming, "SESSION_CLOSE_WRITES_SEC", 0.1)
    session = StreamSession.__new__(StreamSession)
    session.room_id = "kitchen"
    session._response_task = None
    gate = asyncio.Event()

    async def slow() -> None:
        await gate.wait()

    task = asyncio.create_task(slow())
    session._hold_write(task)

    await session._wait_for_own_writes()

    assert not task.done()  # still running: the loop goes on, so it finishes
    gate.set()
    await task
    assert task not in streaming._TIMING_WRITES
