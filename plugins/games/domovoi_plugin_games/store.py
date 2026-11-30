"""Saving by-mail tables (the plugin's own schema, migrations/V001).

The hub and the link are synchronous; they hand changes to :class:`TableStore`,
which writes them from ONE background task, in order. Only the newest copy
of each table waits in the queue, so a burst of moves costs one write.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Callable

from sqlalchemy import text

log = logging.getLogger(__name__)


class TableStore:
    def __init__(self, session_scope: Callable[[], Any]) -> None:
        self.scope = session_scope
        self._pending: dict[tuple, tuple] = {}      # key → (op, data), newest wins
        self._wake = asyncio.Event()
        self._lock = asyncio.Lock()             # one writer at a time, in order
        self._task: asyncio.Task | None = None

    # ── what the hub and link call (sync) ────────────────────────────
    def save_table(self, code: str, data: dict) -> None:
        self._put(("t", code), ("save", data))

    def drop_table(self, code: str) -> None:
        self._put(("t", code), ("drop", None))

    def save_guest(self, house: str, code: str, data: dict) -> None:
        self._put(("g", house, code), ("save", data))

    def drop_guest(self, house: str, code: str) -> None:
        self._put(("g", house, code), ("drop", None))

    def _put(self, key: tuple, op: tuple) -> None:
        self._pending.pop(key, None)            # keep order: re-queue at the end
        self._pending[key] = op
        self._wake.set()
        if self._task is None or self._task.done():
            try:
                self._task = asyncio.get_running_loop().create_task(self._run())
            except RuntimeError:
                pass                            # no loop yet: flush() will write

    # ── writing ──────────────────────────────────────────────────────
    async def _run(self) -> None:
        while True:
            await self._wake.wait()
            self._wake.clear()
            await self.flush()

    async def flush(self) -> None:
        async with self._lock:
            await self._flush()

    async def _flush(self) -> None:
        while self._pending:
            key = next(iter(self._pending))
            op, data = self._pending.pop(key)
            try:
                async with self.scope() as s:
                    await self._write(s, key, op, data)
            except Exception:  # noqa: BLE001 — keep going; the next change rewrites it
                log.exception("games: saving a by-mail table failed")

    @staticmethod
    async def _write(s: Any, key: tuple, op: str, data: dict | None) -> None:
        if key[0] == "t":
            if op == "drop":
                await s.execute(text("DELETE FROM mail_tables WHERE code = :c"), {"c": key[1]})
            else:
                await s.execute(text(
                    "INSERT INTO mail_tables (code, data, updated_at) VALUES (:c, CAST(:d AS JSONB), now()) "
                    "ON CONFLICT (code) DO UPDATE SET data = EXCLUDED.data, updated_at = now()"),
                    {"c": key[1], "d": json.dumps(data)})
        else:
            if op == "drop":
                await s.execute(text("DELETE FROM guest_tables WHERE house = :h AND code = :c"),
                                {"h": key[1], "c": key[2]})
            else:
                await s.execute(text(
                    "INSERT INTO guest_tables (house, code, data, updated_at) "
                    "VALUES (:h, :c, CAST(:d AS JSONB), now()) "
                    "ON CONFLICT (house, code) DO UPDATE SET data = EXCLUDED.data, updated_at = now()"),
                    {"h": key[1], "c": key[2], "d": json.dumps(data)})

    async def load(self) -> tuple[list[tuple[str, dict]], list[tuple[str, str, dict]]]:
        async with self.scope() as s:
            tables = [(r[0], dict(r[1])) for r in
                      (await s.execute(text("SELECT code, data FROM mail_tables ORDER BY updated_at"))).all()]
            guests = [(r[0], r[1], dict(r[2])) for r in
                      (await s.execute(text("SELECT house, code, data FROM guest_tables"))).all()]
        return tables, guests

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
        await self.flush()
