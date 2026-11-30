"""The core's model queue over HTTP (domovoi/model_slots.py).

``POST /v1/model-slots/hold?priority=typed|background&label=...``: the web
process's chat replies, titles and document parts hold one of the core's
slots for as long as this response stays open. The first line is
``granted`` once the slot is theirs; then a blank line every
:data:`KEEPALIVE_SEC`. Closing the response gives the slot back, and so
does the caller going away (looked at every :data:`DISCONNECT_POLL_SEC`)
or :data:`model_slots.MAX_HOLD_SEC` passing. Device tier, like
``/v1/voice/activity`` which the web already asks: it gives nothing away,
and ``voice`` can't be asked for over it (a voice turn's calls are the
core's own), so a caller can at most queue at typed priority behind
every voice turn.

``GET /v1/admin/model-slots``: the status line for Settings → Models
("Running 2 requests at once", "1 at a time: not enough memory"), what
was measured and the queue right now. A household read, like the
hardware read beside it on that page.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, AsyncIterator

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from domovoi import model_slots
from domovoi.admin_auth import require_device, require_device_read

router = APIRouter()

KEEPALIVE_SEC = 10.0
DISCONNECT_POLL_SEC = 1.0
#: Priorities another process may hold a slot at.
REMOTE_PRIORITIES = (model_slots.TYPED, model_slots.BACKGROUND)


async def hold_lines(request: Request, priority: str, label: str) -> AsyncIterator[bytes]:
    """The hold's body: waits for the slot, says ``granted``, and keeps it
    until the caller goes, the hold runs out, or this is cancelled."""
    sched = model_slots.SCHEDULER
    acquire = asyncio.ensure_future(sched.acquire(priority, f"web: {label}" if label else "web", remote=True))
    key: int | None = None
    try:
        while not acquire.done():
            await asyncio.wait({acquire}, timeout=DISCONNECT_POLL_SEC)
            if not acquire.done() and await request.is_disconnected():
                return
        key = acquire.result()
        yield b"granted\n"
        t0 = last = time.monotonic()
        while time.monotonic() - t0 < model_slots.MAX_HOLD_SEC:
            await asyncio.sleep(DISCONNECT_POLL_SEC)
            if await request.is_disconnected():
                return
            if time.monotonic() - last >= KEEPALIVE_SEC:
                last = time.monotonic()
                yield b"\n"
    finally:
        if not acquire.done():
            acquire.cancel()
            try:
                await acquire
            except (asyncio.CancelledError, Exception):  # noqa: BLE001 — given up on purpose
                pass
        if key is not None:
            sched.release(key)


@router.post("/v1/model-slots/hold", dependencies=[Depends(require_device)])
async def hold_slot(
    request: Request,
    priority: str = Query(model_slots.TYPED, max_length=16),
    label: str = Query("", max_length=60),
) -> StreamingResponse:
    p = model_slots.normalize_priority(priority)
    if p not in REMOTE_PRIORITIES:
        raise HTTPException(status_code=422, detail="priority must be typed or background")
    if not model_slots.enabled():
        # The queue is off (a test core, stubs): granted at once, nothing held.
        async def at_once() -> AsyncIterator[bytes]:
            yield b"granted\n"

        return StreamingResponse(at_once(), media_type="text/plain", headers={"Cache-Control": "no-store"})
    clean = "".join(ch for ch in label if ch.isprintable())
    return StreamingResponse(hold_lines(request, p, clean), media_type="text/plain",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@router.get("/v1/admin/model-slots", dependencies=[Depends(require_device_read)])
async def model_slots_status() -> dict[str, Any]:
    return model_slots.HEADROOM.status()
