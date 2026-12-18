"""The core's routes for faster direct connections between friend houses (1.6.0).

Under ``/v1/admin/friend-houses/direct``, every one on the admin security
tier, reads included: the settings say how this house reaches the
internet, and Test answers carry this house's addresses (shown live on the
screen, never stored). The dashboard's ``/api/friend-houses/direct`` routes
(web/backend/api/friend_houses.py) forward to these with the caller's
credentials. Bodies are read by hand and refused in plain words, never
echoed back.
"""

from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from domovoi.admin_auth import require_admin_security, require_admin_security_read

router = APIRouter(prefix="/v1/admin/friend-houses/direct", tags=["friend-houses"])
READ = [Depends(require_admin_security_read)]
WRITE = [Depends(require_admin_security)]
_ID = re.compile(r"^[a-z0-9]{1,32}\Z")
_SETTINGS = {"enabled", "accept_data_use", "monthly_cap_gb", "port", "upnp", "forward", "punch",
             "no_outside_lookups", "stun", "limits"}


async def _json(request: Request, allowed: set[str]) -> dict[str, Any]:
    try:
        raw = await request.json()
    except Exception:  # noqa: BLE001
        raw = None
    if not isinstance(raw, dict) or not set(raw) <= allowed:
        raise HTTPException(status_code=400, detail="That request wasn't understood.")
    return raw


def _friend_id(value: str) -> str:
    if not _ID.match(value or ""):
        raise HTTPException(status_code=404, detail="No such friend house.")
    return value


@router.get("", dependencies=READ)
async def direct_view() -> dict[str, Any]:
    """Fast transfer at a glance: whether it can run here (and why not),
    the settings, what the last check found about this house's router (no
    addresses), today's use, and each friend: the switches, what their
    house said (no addresses), the last result in plain words."""
    from domovoi.friend_houses import direct_service

    return await direct_service.view()


@router.put("/settings", dependencies=WRITE)
async def direct_settings(request: Request) -> dict[str, Any]:
    """Change the house settings. Turning fast transfer on needs
    ``accept_data_use: true`` (now or before). ``stun: null`` restores the
    built-in list."""
    from domovoi.friend_houses import direct as dr
    from domovoi.friend_houses import direct_service

    body = await _json(request, _SETTINGS)
    try:
        await direct_service.save_settings(body, by="admin")
    except dr.DirectError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return await direct_service.view()


@router.put("/friends/{friend_id}", dependencies=WRITE)
async def direct_friend(friend_id: str, request: Request) -> dict[str, Any]:
    """Per friend: ``enabled`` (fast transfer on for this friend) and
    ``consent`` (this friend's house may see this house's internet
    address). Turning either off ends a live attempt at once."""
    from domovoi.friend_houses import direct as dr
    from domovoi.friend_houses import direct_service

    fid = _friend_id(friend_id)
    body = await _json(request, {"enabled", "consent"})
    for k, v in body.items():
        if not isinstance(v, bool):
            raise HTTPException(status_code=400, detail="That setting is either on or off.")
    try:
        await direct_service.set_friend(fid, enabled=body.get("enabled"), consent=body.get("consent"), by="admin")
    except dr.DirectError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    return await direct_service.view()


@router.post("/test", dependencies=WRITE)
async def direct_test() -> dict[str, Any]:
    """Test this house alone: the helper, the port, the router (the port is
    opened only while the test runs), outside lookups, IPv6. ``addresses``
    is for the screen only."""
    from domovoi.friend_houses import direct_service

    return await direct_service.self_test()


@router.post("/friends/{friend_id}/test", dependencies=WRITE)
async def direct_friend_test(friend_id: str) -> dict[str, Any]:
    """Test with a friend: a full attempt, every step in order until one
    works, then 4 MB each way with the speed. Takes up to a few minutes."""
    from domovoi.friend_houses import direct as dr
    from domovoi.friend_houses import direct_service

    fid = _friend_id(friend_id)
    try:
        return await direct_service.friend_test(fid)
    except dr.DirectError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
