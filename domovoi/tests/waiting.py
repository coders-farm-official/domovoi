"""Waiting for the other side in a test: on what it did, never for a while.

A fixed short sleep before an assertion passes on a quick machine and fails
on a loaded CI runner. :func:`until` polls a condition; :class:`Served`
wraps a loopback server's connection handler so a test can wait until the
server has finished with its connections (also before asserting that
something did NOT happen there).
"""

from __future__ import annotations

import asyncio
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
