"""Fair turns for the one-thread "sheets" pool.

One hostile workbook can hold that thread until its worker's time limit, and
anyone who may read can ask again and again. So each device has one sheet
job in the pool at a time and at most one more waiting behind it, the whole
queue is short, and a request past either is told the house is busy.

A save's body is read before its turn (:func:`upload`), with its own places
and a time limit: a phone that changes networks halfway leaves an upload
that never ends, and it must not hold a turn.

A device is who it says it is (:func:`web.backend.api.files.caller_device_id`),
so the address is limited too. Where every device arrives from one address
(a NAT in front of the server) that second limit is the house's. A caller
with no device id shares its address's limit and line. This is fairness, not
a lock-out guard: two addresses making up ids can still fill the queue.
"""

from __future__ import annotations

import asyncio
import re
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import HTTPException, Request

PER_DEVICE = 2
PER_ADDRESS = 4
TOTAL = 8
#: How long a save's body may take to arrive (32 MiB at most: the transport
#: limit). A home network delivers that in seconds.
UPLOAD_TIMEOUT_SEC = 60.0
#: How long a request with no retry of its own waits for a place.
WAIT_SEC = 10.0

BUSY = "Domovoi is busy with other spreadsheets. Nothing was changed; try again in a moment."
STALLED = "The upload stopped. Nothing was changed, and your edits are still open."

#: A save's device id, which the dashboard sends last in the body.
_BODY_DEVICE = re.compile(rb'"device_id"\s*:\s*"([^"\\]{3,64})"')


class _Places:
    """How many jobs each device, each address and everyone have."""

    def __init__(self) -> None:
        self.jobs: dict[tuple[str, str], int] = {}
        self.total = 0

    def full(self, device: str, limit: int, address: str) -> bool:
        return (self.total >= TOTAL or self.jobs.get(("device", device), 0) >= limit
                or self.jobs.get(("address", address), 0) >= PER_ADDRESS)

    def take(self, device: str, address: str) -> None:
        self.total += 1
        for key in (("device", device), ("address", address)):
            self.jobs[key] = self.jobs.get(key, 0) + 1

    def give_back(self, device: str, address: str) -> None:
        self.total -= 1
        for key in (("device", device), ("address", address)):
            self.jobs[key] -= 1
            if not self.jobs[key]:
                del self.jobs[key]


_running = _Places()
_uploading = _Places()
_turns: dict[str, asyncio.Lock] = {}


def _who(request: Request, device_id: str | None) -> tuple[str, int, str]:
    """``(device, its limit, address)``. ``device_id`` (from a body) only
    counts when the request itself names none."""
    from web.backend.api.files import caller_device_id

    address = request.client.host if request.client else ""
    ident = caller_device_id(request) or caller_device_id(request, device_id)
    if ident:
        return ident, PER_DEVICE, address
    return f"address {address}", PER_ADDRESS, address


@asynccontextmanager
async def upload(request: Request) -> AsyncIterator[bytes]:
    """The request's body, read before any turn: 408 (:data:`STALLED`) when
    it doesn't all arrive in :data:`UPLOAD_TIMEOUT_SEC`, 429 when too many
    are being held already. The place is kept while the body is in use."""
    device, limit, address = _who(request, None)
    if _uploading.full(device, limit, address):
        raise HTTPException(status_code=429, detail=BUSY)
    _uploading.take(device, address)
    try:
        try:
            raw = await asyncio.wait_for(request.body(), UPLOAD_TIMEOUT_SEC)
        except (asyncio.TimeoutError, TimeoutError):
            raise HTTPException(status_code=408, detail=STALLED) from None
        yield raw
    finally:
        _uploading.give_back(device, address)


def body_device_id(raw: bytes) -> str | None:
    """The device id a save's body names, without parsing the body."""
    found = _BODY_DEVICE.findall(raw[-4096:])
    return found[-1].decode("utf-8", "replace") if found else None


@asynccontextmanager
async def turn(
    request: Request, device_id: str | None = None, *, wait: float = 0.0,
) -> AsyncIterator[None]:
    """Wait for this device's turn; 429 (:data:`BUSY`) when too many wait,
    after trying for ``wait`` seconds (for callers that don't retry)."""
    device, limit, address = _who(request, device_id)
    loop = asyncio.get_running_loop()
    until = loop.time() + wait
    while _running.full(device, limit, address):
        if loop.time() >= until:
            raise HTTPException(status_code=429, detail=BUSY)
        await asyncio.sleep(0.25)
    _running.take(device, address)
    try:
        async with _turns.setdefault(device, asyncio.Lock()):
            yield
    finally:
        _running.give_back(device, address)
        if ("device", device) not in _running.jobs:
            _turns.pop(device, None)
