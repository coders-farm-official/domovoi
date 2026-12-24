"""Memory use: Smart (1.6.0), the minute tick.

Once a minute (``smart_memory_interval_sec``): counts the household's
talking hours again when the last count is an hour old, and in Smart loads
the voice models when a block of talking hours begins (its 30-minute lead),
so the house is warm before people talk. Everything else Smart does rides
on the model calls themselves (domovoi/smart_memory.py). Stub-suppressed:
the suite drives :func:`domovoi.smart_memory.tick` directly.
"""

from __future__ import annotations

import asyncio
from typing import Any

from domovoi import memory_limits, smart_memory
from domovoi.workers.base import Worker


class SmartMemoryWorker(Worker):
    name = "smart_memory"
    enabled_setting = None
    interval_setting = "smart_memory_interval_sec"
    stub_suppressed = True

    async def tick(self) -> dict[str, Any]:
        # Kept while the kernel's counter still says it (a reboot clears it).
        await asyncio.to_thread(memory_limits.observe)
        return await smart_memory.tick()
