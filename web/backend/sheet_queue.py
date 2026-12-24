"""Fair turns for the one-thread "sheets" pool.

One hostile workbook can hold that thread until its worker's time limit, and
anyone who may read can ask again and again. So each device has one sheet
job in the pool at a time and at most one more waiting behind it, the whole
queue is short, and a request past either is told the house is busy.

A device is who it says it is (:func:`web.backend.api.files.caller_device_id`),
so the address is limited too. Where every device arrives from one address
(a NAT in front of the server) that second limit is the house's. A caller
with no device id shares its address's limit and line. This is fairness, not
a lock-out guard: two addresses making up ids can still fill the queue.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import HTTPException, Request

PER_DEVICE = 2
PER_ADDRESS = 4
TOTAL = 8

BUSY = "Domovoi is busy with other spreadsheets. Nothing was changed; try again in a moment."

_jobs: dict[tuple[str, str], int] = {}
_turns: dict[str, asyncio.Lock] = {}
_total = 0


@asynccontextmanager
async def turn(request: Request, device_id: str | None = None) -> AsyncIterator[None]:
    """Wait for this device's turn; 429 (:data:`BUSY`) when too many wait."""
    global _total
    from web.backend.api.files import caller_device_id

    address = request.client.host if request.client else ""
    ident = caller_device_id(request, device_id)
    device = ident or f"address {address}"
    limit = PER_DEVICE if ident else PER_ADDRESS
    keys = (("device", device), ("address", address))
    if (_total >= TOTAL or _jobs.get(keys[0], 0) >= limit
            or _jobs.get(keys[1], 0) >= PER_ADDRESS):
        raise HTTPException(status_code=429, detail=BUSY)
    _total += 1
    for key in keys:
        _jobs[key] = _jobs.get(key, 0) + 1
    try:
        async with _turns.setdefault(device, asyncio.Lock()):
            yield
    finally:
        _total -= 1
        for key in keys:
            _jobs[key] -= 1
            if not _jobs[key]:
                del _jobs[key]
        if keys[0] not in _jobs:
            _turns.pop(device, None)
