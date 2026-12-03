"""The guest Wi-Fi card: the dashboard's and the apps' door.

The core owns the card (domovoi/guest_wifi.py, ``/v1/guest-wifi``): voice
offers it and printing draws it there, and only the core opens the sealed
password. This router proxies with the caller's credentials forwarded and
wears the same tier as the core route, so a refused caller is refused
before anything is forwarded:

* ``GET /api/guest-wifi``: the card (household: the token in its header or
  an admin Bearer);
* ``PUT`` / ``DELETE /api/guest-wifi``: set or remove it (admin);
* ``POST /api/guest-wifi/print``: print it (household);
* ``GET`` / ``POST /api/guest-wifi/screens``, ``DELETE
  /api/guest-wifi/screens/{id}``: the screens an admin chose (admin);
* ``GET /api/guest-wifi/screen``: the card on a chosen screen, with that
  screen's key in ``X-Guest-Wifi-Screen`` (no household credential);
* ``GET /api/satellites/{room}/guest-wifi``: the card while voice put it on
  that room's screen (a video satellite's kiosk, which holds the household
  token).

Nothing here logs a body.
"""

from __future__ import annotations

from typing import Any, Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from domovoi.admin_auth import require_admin_mutation, require_admin_read, require_device
from web.backend.api.csrf_guard import require_requested_with
from web.backend.domovoi_client import (
    auth_forward_headers,
    bridge_response,
    delete_admin,
    get_admin,
    post_admin,
    put_admin,
)

router = APIRouter(tags=["guest-wifi"])
DEVICE_READ = [Depends(require_device)]
DEVICE = [Depends(require_requested_with), Depends(require_device)]
ADMIN = [Depends(require_requested_with), Depends(require_admin_mutation)]
ADMIN_READ = [Depends(require_admin_read)]

SCREEN_HEADER = "X-Guest-Wifi-Screen"


@router.get("/api/guest-wifi", dependencies=DEVICE_READ)
async def read_card(request: Request):
    status, body = await get_admin("/v1/guest-wifi", headers=auth_forward_headers(request))
    return bridge_response(status, body)


class GuestWifiSaveBody(BaseModel):
    ssid: str = Field(..., max_length=200)
    security: str = Field(..., max_length=10)
    password: Optional[str] = Field(None, max_length=200)
    hidden: bool = False


@router.put("/api/guest-wifi", dependencies=ADMIN)
async def save(request: Request, body: GuestWifiSaveBody):
    status, payload = await put_admin("/v1/guest-wifi", body.model_dump(), headers=auth_forward_headers(request))
    return bridge_response(status, payload)


@router.delete("/api/guest-wifi", dependencies=ADMIN)
async def remove(request: Request):
    status, payload = await delete_admin("/v1/guest-wifi", headers=auth_forward_headers(request))
    return bridge_response(status, payload)


class GuestWifiPrintBody(BaseModel):
    printer_id: Optional[int] = None


@router.post("/api/guest-wifi/print", dependencies=DEVICE)
async def print_card(request: Request, body: Optional[GuestWifiPrintBody] = None):
    from web.backend.api.printers import _caller, _headers

    ident, name, source = await _caller(request)
    payload: dict[str, Any] = {"printer_id": body.printer_id if body else None, "who": name or None,
                               "source": source}
    status, out = await post_admin("/v1/guest-wifi/print", payload, timeout=120.0,
                                   headers=_headers(request, ident))
    return bridge_response(status, out)


@router.get("/api/guest-wifi/screens", dependencies=ADMIN_READ)
async def screens(request: Request):
    status, body = await get_admin("/v1/guest-wifi/screens", headers=auth_forward_headers(request))
    return bridge_response(status, body)


class GuestWifiScreenBody(BaseModel):
    label: str = Field("", max_length=200)


@router.post("/api/guest-wifi/screens", dependencies=ADMIN)
async def add_screen(request: Request, body: GuestWifiScreenBody):
    status, payload = await post_admin("/v1/guest-wifi/screens", body.model_dump(),
                                       headers=auth_forward_headers(request))
    return bridge_response(status, payload)


@router.delete("/api/guest-wifi/screens/{screen_id}", dependencies=ADMIN)
async def remove_screen(request: Request, screen_id: int):
    status, payload = await delete_admin(f"/v1/guest-wifi/screens/{screen_id}",
                                         headers=auth_forward_headers(request))
    return bridge_response(status, payload)


@router.get("/api/guest-wifi/screen")
async def screen_card(request: Request):
    headers = auth_forward_headers(request)
    key = (request.headers.get(SCREEN_HEADER.lower()) or "").strip()
    if key:
        headers[SCREEN_HEADER] = key[:100]
    status, body = await get_admin("/v1/guest-wifi/screen", headers=headers)
    return bridge_response(status, body)


@router.get("/api/satellites/{room_id}/guest-wifi", dependencies=DEVICE_READ)
async def room_card(request: Request, room_id: str):
    status, body = await get_admin(f"/v1/guest-wifi/room/{quote(room_id[:100], safe='')}",
                                   headers=auth_forward_headers(request))
    return bridge_response(status, body)
