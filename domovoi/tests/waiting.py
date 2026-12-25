"""Waiting for the other side in a test: on what it did, never for a while.

A fixed short sleep before an assertion passes on a quick machine and fails
on a loaded CI runner. :func:`until` polls a condition; :class:`Served`
wraps a loopback server's connection handler so a test can wait until the
server has finished with its connections (also before asserting that
something did NOT happen there). :class:`Heartbeat` says whether the event
loop kept its turns while something long ran.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Awaitable, Callable

#: Only ever reached by a test that is going to fail.
GIVE_UP_SEC = 20.0


async def until(cond: Callable[[], Any], what: str = "the condition") -> None:
    loop = asyncio.get_running_loop()
    give_up = loop.time() + GIVE_UP_SEC
    while not cond():
        if loop.time() > give_up:
            raise AssertionError(f"gave up waiting for {what}")
        await asyncio.sleep(0.005)


class Heartbeat:
    """``async with Heartbeat() as beat:`` around long work: a task that
    wants a turn every 10 ms. ``beat.took`` is the whole block, ``beat.longest``
    the longest it went without a turn.

    A busy runner stretches both, so judge the gap against the whole
    (:meth:`kept_turning`): work that holds the loop leaves one gap about as
    long as itself."""

    def __init__(self) -> None:
        self.took = self.longest = 0.0

    async def _beat(self) -> None:
        last = time.perf_counter()
        while True:
            await asyncio.sleep(0.01)
            now = time.perf_counter()
            self.longest = max(self.longest, now - last)
            last = now

    async def __aenter__(self) -> "Heartbeat":
        self._task = asyncio.create_task(self._beat())
        await asyncio.sleep(0)          # its first gap starts before the work
        self._began = time.perf_counter()
        return self

    async def __aexit__(self, *_exc: object) -> None:
        self.took = time.perf_counter() - self._began
        await asyncio.sleep(0.02)       # a gap still open is counted
        self._task.cancel()

    def kept_turning(self, allow: float, share: float = 0.5) -> bool:
        """No gap longer than ``share`` of the whole block, or than ``allow``
        seconds where the block was too short for a share to mean much."""
        return self.longest < max(allow, share * self.took)


class Served:
    """``handler`` for ``asyncio.start_server``, counting its connections."""

    def __init__(self, handler: Callable[..., Awaitable[None]]) -> None:
        self.handler = handler
        self.started = self.finished = 0

    async def __call__(self, reader: Any, writer: Any) -> None:
        self.started += 1
        try:
            await self.handler(reader, writer)
        finally:
            self.finished += 1

    async def done(self, n: int = 1) -> None:
        """Until ``n`` connections (and any other that arrived) are finished."""
        await until(lambda: self.finished >= n and self.finished == self.started,
                    f"the server to finish {n} connection(s)")
