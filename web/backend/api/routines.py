"""Routines on the dashboard (1.6.0): ``/api/routines…`` proxies the core's
``/v1/admin/routines`` routes (domovoi/routines/routes.py), which own the
routines because the core runs them, keeps their voice words and their
schedule.

Same tiers as the core, checked here first and again there: reading the
routines and their run log is a household read; making, changing and
deleting one is an admin's (Bearer); "Run now" is a household action.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from domovoi.admin_auth import require_admin_mutation, require_device, require_device_read
from web.backend.domovoi_client import (
    auth_forward_headers,
    bridge_response,
    delete_admin,
    get_admin,
    post_admin,
    put_admin,
)

router = APIRouter(prefix="/api/routines", tags=["routines"])

READ = [Depends(require_device_read)]
ADMIN = [Depends(require_admin_mutation)]
DEVICE = [Depends(require_device)]

#: A run waits on its steps (today's calendar and weather, a busy room
#: tried again), so it gets longer than a plain admin call.
RUN_TIMEOUT_SEC = 90.0


class RoutineBody(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    enabled: bool = True
    definition: dict[str, Any] = Field(default_factory=dict)


class RunBody(BaseModel):
    room_id: str | None = Field(default=None, max_length=64)


@router.get("", dependencies=READ)
async def list_routines(request: Request):
    """``{routines, actions, conditions, example, timezone_note}``: the
    household's routines, the steps and conditions the house can offer
    now, and the page's example (never saved by itself)."""
    status, payload = await get_admin("/v1/admin/routines", headers=auth_forward_headers(request))
    return bridge_response(status, payload)


@router.post("", dependencies=ADMIN, status_code=201)
async def create_routine(body: RoutineBody, request: Request):
    """Make a routine. 400 says why it can't be saved, in words."""
    status, payload = await post_admin(
        "/v1/admin/routines", body.model_dump(), headers=auth_forward_headers(request))
    return bridge_response(status, payload)


@router.get("/{routine_id}", dependencies=READ)
async def get_routine(routine_id: int, request: Request):
    """One routine with its run log (``runs``, newest first)."""
    status, payload = await get_admin(
        f"/v1/admin/routines/{routine_id}", headers=auth_forward_headers(request))
    return bridge_response(status, payload)


@router.put("/{routine_id}", dependencies=ADMIN)
async def update_routine(routine_id: int, body: RoutineBody, request: Request):
    status, payload = await put_admin(
        f"/v1/admin/routines/{routine_id}", body.model_dump(), headers=auth_forward_headers(request))
    return bridge_response(status, payload)


@router.delete("/{routine_id}", dependencies=ADMIN)
async def delete_routine(routine_id: int, request: Request):
    status, payload = await delete_admin(
        f"/v1/admin/routines/{routine_id}", headers=auth_forward_headers(request))
    return bridge_response(status, payload)


@router.post("/{routine_id}/run", dependencies=DEVICE)
async def run_routine(routine_id: int, request: Request, body: RunBody | None = None):
    """Run it now. ``{result, detail, steps, said}``."""
    status, payload = await post_admin(
        f"/v1/admin/routines/{routine_id}/run", (body or RunBody()).model_dump(),
        timeout=RUN_TIMEOUT_SEC, headers=auth_forward_headers(request))
    return bridge_response(status, payload)
