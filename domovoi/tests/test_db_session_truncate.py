"""db_session empties only what a test wrote (dev disk load, 2026-12-03,
design-notes DEV-DISK-LOAD.md item 1), and leaves the database as the old
full TRUNCATE ... RESTART IDENTITY CASCADE did: no rows in any table that
TRUNCATE reached, every identity back at its start."""

from __future__ import annotations

import pytest
from sqlalchemy import text

from domovoi.db.session import engine
from domovoi.tests import conftest as c
from domovoi.tests.conftest import requires_db


@requires_db
@pytest.mark.asyncio
async def test_the_plan_covers_everything_the_cascade_reaches() -> None:
    async with engine.begin() as conn:
        tables, seqs = await c._truncate_plan(conn)
    assert set(c.TABLES_TO_TRUNCATE) <= set(tables)
    assert "people" in seqs and any(q.startswith("people_") for q in seqs["people"])


@requires_db
@pytest.mark.asyncio
async def test_rows_go_and_identities_restart(db_session) -> None:
    async with engine.begin() as conn:
        await conn.execute(text("INSERT INTO people (name) VALUES ('Sam'), ('Alex')"))
        await conn.execute(text("INSERT INTO timers (label, expires_at) VALUES ('t', now())"))
        await conn.execute(text("DELETE FROM timers"))   # used, then emptied by the test
    async with engine.begin() as conn:
        await c._empty_what_was_written(conn)
    async with engine.begin() as conn:
        assert (await conn.execute(text("SELECT count(*) FROM people"))).scalar() == 0
        # Both identities start again: the truncated table's and the one
        # whose table was already empty.
        first = (await conn.execute(text("INSERT INTO people (name) VALUES ('Robin') RETURNING id"))).scalar()
        timer = (await conn.execute(text(
            "INSERT INTO timers (label, expires_at) VALUES ('t', now()) RETURNING id"))).scalar()
    assert first == 1 and timer == 1


@requires_db
@pytest.mark.asyncio
async def test_a_clean_database_truncates_nothing(db_session) -> None:
    """Nothing written: no TRUNCATE at all (the point of the change)."""
    seen: list[str] = []

    class Spy:
        def __init__(self, conn):
            self.conn = conn

        async def execute(self, stmt, *a, **k):
            seen.append(str(stmt))
            return await self.conn.execute(stmt, *a, **k)

    async with engine.begin() as conn:
        await c._empty_what_was_written(Spy(conn))
    assert not [q for q in seen if q.lstrip().upper().startswith(("TRUNCATE", "ALTER SEQUENCE"))], seen
