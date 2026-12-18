"""Core routes for the guest Wi-Fi card (domovoi/guest_wifi.py):
``/v1/guest-wifi``. The web dashboard and the apps reach them through
``web/backend/api/guest_wifi.py``, which forwards the caller's credentials.

Tiers:

* **device** (``require_device``: the household token in its header or an
  admin Bearer; never the dashboard cookie alone nor ``?device_token=``):
  read the card, print it, read a room's shown card (a video satellite's
  kiosk holds the household token);
* **admin** (``require_admin_mutation`` / ``require_admin_read``): set or
  remove the guest network, and choose the screens that show it;
* **a chosen screen** (no household credential: a guest's browser, a
  hallway tablet): ``GET /v1/guest-wifi/screen`` with the key that browser
  was given in ``X-Guest-Wifi-Screen``, budgeted per source address.

Nothing here logs the password, and no error names it.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from domovoi import admin_auth, guest_wifi
from domovoi.admin_auth import require_admin_mutation, require_admin_read, require_device

log = logging.getLogger(__name__)

router = APIRouter(tags=["guest-wifi"])
DEVICE = [Depends(require_device)]
ADMIN = [Depends(require_admin_mutation)]
ADMIN_READ = [Depends(require_admin_read)]

SCREEN_HEADER = "X-Guest-Wifi-Screen"
SCREEN_LIMITER = admin_auth.SlidingWindowLimiter(max_per_window=30, window_sec=60.0)


def _answer(card: dict[str, Any] | None) -> dict[str, Any]:
    return {"configured": card is not None, "card": card}


@router.get("/v1/guest-wifi", dependencies=DEVICE)
async def read_card() -> dict[str, Any]:
    return _answer(await guest_wifi.card())


class GuestWifiSaveBody(BaseModel):
    ssid: str = Field(..., max_length=200)
    security: str = Field(..., max_length=10)
    #: None keeps the saved password.
    password: str | None = Field(None, max_length=200)
    hidden: bool = False


@router.put("/v1/guest-wifi", dependencies=ADMIN)
async def save(body: GuestWifiSaveBody) -> dict[str, Any]:
    try:
        await guest_wifi.save(body.ssid, body.security, body.password, body.hidden)
    except guest_wifi.Invalid as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return _answer(await guest_wifi.card())


@router.delete("/v1/guest-wifi", dependencies=ADMIN)
async def remove() -> dict[str, Any]:
    await guest_wifi.clear()
    return {"configured": False, "card": None}


class GuestWifiPrintBody(BaseModel):
    printer_id: int | None = None
    who: str | None = Field(None, max_length=120)
    source: str | None = Field(None, max_length=20)


@router.post("/v1/guest-wifi/print", dependencies=DEVICE)
async def print_card(request: Request, body: GuestWifiPrintBody | None = None) -> dict[str, Any]:
    from domovoi.printing import devices, jobs
    from domovoi.printing.routes import _refuse, _who

    who = _who(request, body.who if body else None, body.source if body else None)
    try:
        return await jobs.wifi_card(body.printer_id if body else None, who)
    except (jobs.PrintRefused, devices.DeviceError) as e:
        raise _refuse(e) from e


@router.get("/v1/guest-wifi/screens", dependencies=ADMIN_READ)
async def screens() -> dict[str, Any]:
    return {"screens": await guest_wifi.list_screens()}


class GuestWifiScreenBody(BaseModel):
    label: str = Field("", max_length=200)


@router.post("/v1/guest-wifi/screens", dependencies=ADMIN, status_code=201)
async def add_screen(body: GuestWifiScreenBody) -> dict[str, Any]:
    """"Show on this screen": a key for this browser, shown once."""
    if not await guest_wifi.configured():
        raise HTTPException(status_code=409, detail="Set up the guest Wi-Fi first.")
    try:
        return await guest_wifi.add_screen(body.label)
    except guest_wifi.Invalid as e:
        raise HTTPException(status_code=409, detail=str(e)) from e


@router.delete("/v1/guest-wifi/screens/{screen_id}", dependencies=ADMIN)
async def remove_screen(screen_id: int) -> dict[str, Any]:
    if not await guest_wifi.remove_screen(screen_id):
        raise HTTPException(status_code=404, detail="That screen isn't showing the card.")
    return {"ok": True}


@router.get("/v1/guest-wifi/screen")
async def screen_card(request: Request) -> dict[str, Any]:
    """The card for a screen an admin chose. No household credential: the
    screen's own key, in a header (never a URL, which logs keep)."""
    if not SCREEN_LIMITER.allow(admin_auth.request_source(request)):
        raise HTTPException(status_code=429, detail="Too many tries from here just now.",
                            headers={"Retry-After": "60"})
    if not await guest_wifi.screen_allowed(request.headers.get(SCREEN_HEADER.lower())):
        raise HTTPException(status_code=403, detail="This screen isn't chosen to show the guest Wi-Fi.")
    return _answer(await guest_wifi.card())


@router.get("/v1/guest-wifi/room/{room_id}", dependencies=DEVICE)
async def room_card(room_id: str) -> dict[str, Any]:
    """The card while it is on ``room_id``'s screen (a video satellite's
    kiosk asks; a room phone gets it in its ``room_display`` frame)."""
    left = guest_wifi.shown_in_room(room_id[:100])
    if left is None:
        return {"shown": False, "card": None}
    card = await guest_wifi.card()
    if card is None or card.get("broken"):
        return {"shown": False, "card": None}
    return {"shown": True, "card": card, "expires_in_ms": int(left * 1000)}
