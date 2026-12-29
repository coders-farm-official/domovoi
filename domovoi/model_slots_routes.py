"""The core's model queue over HTTP (domovoi/model_slots.py).

``POST /v1/model-slots/hold?priority=typed|background&label=...``: the web
process's chat replies, titles and document parts hold one of the core's
slots for as long as this response stays open. The first line is
``granted`` once the slot is theirs; then a blank line every
:data:`KEEPALIVE_SEC`. Closing the response gives the slot back, and so
does the caller going away (looked at every :data:`DISCONNECT_POLL_SEC`)
or :data:`model_slots.MAX_HOLD_SEC` passing. Only the web process may
ask (:func:`require_slot_secret`): it presents the secret the core writes
for it under ``~/.domovoi`` (0600), compared in constant time. The
household's device token (every paired phone, satellite and browser has
it) and an admin sign-in are refused here, so no device can hold slots.
``voice`` can't be asked for (a voice turn's calls are the core's own),
voice never waits behind a hold anyway (the queue counts only the core's
own holders for it), and at most :data:`model_slots.MAX_REMOTE_OPEN`
holds and waits may be open at once (429 past that).

``GET /v1/admin/model-slots``: the status line for Settings → Models
("Running 2 requests at once", "1 at a time: not enough memory"), what
was measured and the queue right now. A household read, like the
hardware read beside it on that page.
"""

from __future__ import annotations

import asyncio
import secrets
import time
from typing import Any, AsyncIterator

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from domovoi import model_fit, model_slots
from domovoi.admin_auth import require_device_read

router = APIRouter()


async def require_slot_secret(request: Request) -> None:
    """The web process only: ``X-Model-Slots`` must be this boot's
    :func:`model_slots.slot_secret`. Nothing else is accepted (no device
    token, no admin Bearer, no pre-setup grace). 401 otherwise."""
    presented = (request.headers.get(model_slots.SECRET_HEADER.lower()) or "").strip()
    if presented and secrets.compare_digest(presented, model_slots.slot_secret()):
        return
    raise HTTPException(status_code=401, detail=f"{model_slots.SECRET_HEADER} required")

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
        elif acquire.done() and not acquire.cancelled() and acquire.exception() is None:
            # Granted as the caller went, before anyone read it: give it
            # back, or it holds a slot until the 15-minute expiry
            # (R7F-SLOTS-2).
            sched.release(acquire.result())


@router.post("/v1/model-slots/hold", dependencies=[Depends(require_slot_secret)])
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
    if model_slots.SCHEDULER.remote_open() >= model_slots.MAX_REMOTE_OPEN:
        raise HTTPException(status_code=429, detail="too many model holds open")
    clean = "".join(ch for ch in label if ch.isprintable())
    return StreamingResponse(hold_lines(request, p, clean), media_type="text/plain",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@router.get("/v1/admin/model-slots", dependencies=[Depends(require_device_read)])
async def model_slots_status() -> dict[str, Any]:
    out = model_slots.HEADROOM.status()
    # Set while the two voice models don't fit together and there is
    # something to do about it (domovoi/model_fit.py).
    out["fit"] = await model_fit.advice()
    return out
