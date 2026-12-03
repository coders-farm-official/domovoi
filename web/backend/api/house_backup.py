"""Whole-house backup and move (1.6.0): the dashboard's door.

The core owns the jobs (domovoi/house_backup/, ``/v1/admin/backup...``);
this router forwards with the caller's credentials and wears the same
tier as the core route, so a refused caller is refused before anything is
forwarded:

* ``GET /api/backup``: the page's state (admin, Bearer);
* ``GET /api/backup/estimate?folder=&media=``: sizes and free space;
* ``GET /api/backup/archives?folder=``: the backups found in a folder;
* ``POST /api/backup``: back up now (admin, recent password sign-in);
* ``POST /api/backup/verify``: check a backup;
* ``POST /api/backup/restore``: restore one (admin, recent password sign-in);
* ``POST /api/backup/cancel``: stop the running job.

A backup password is forwarded in the POST body only. Nothing here logs a
body.
"""

from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from domovoi.admin_auth import require_admin_security, require_admin_security_read
from web.backend.api.csrf_guard import require_requested_with
from web.backend.domovoi_client import auth_forward_headers, bridge_response, get_admin, post_admin

router = APIRouter(tags=["backup"])
READ = [Depends(require_admin_security_read)]
WRITE = [Depends(require_requested_with), Depends(require_admin_security)]


@router.get("/api/backup", dependencies=READ)
async def status(request: Request):
    return bridge_response(*await get_admin("/v1/admin/backup", timeout=30.0,
                                            headers=auth_forward_headers(request)))


@router.get("/api/backup/estimate", dependencies=READ)
async def estimate(request: Request, folder: str = "", media: bool = True):
    q = urlencode({"folder": folder, "media": "true" if media else "false"})
    # Sizing the media folders walks them: a big library takes a while.
    return bridge_response(*await get_admin(f"/v1/admin/backup/estimate?{q}", timeout=600.0,
                                            headers=auth_forward_headers(request)))


@router.get("/api/backup/archives", dependencies=READ)
async def archives(request: Request, folder: str = ""):
    q = urlencode({"folder": folder})
    return bridge_response(*await get_admin(f"/v1/admin/backup/archives?{q}", timeout=30.0,
                                            headers=auth_forward_headers(request)))


class BackupBody(BaseModel):
    folder: str = Field("", max_length=1024)
    include_media: bool = True
    password: str = ""


class ArchiveBody(BaseModel):
    path: str = Field("", max_length=1024)
    password: str = ""


@router.post("/api/backup", dependencies=WRITE)
async def start(request: Request, body: BackupBody):
    return bridge_response(*await post_admin("/v1/admin/backup", body.model_dump(),
                                             headers=auth_forward_headers(request)))


@router.post("/api/backup/verify", dependencies=WRITE)
async def verify(request: Request, body: ArchiveBody):
    return bridge_response(*await post_admin("/v1/admin/backup/verify", body.model_dump(),
                                             headers=auth_forward_headers(request)))


@router.post("/api/backup/restore", dependencies=WRITE)
async def restore(request: Request, body: ArchiveBody):
    return bridge_response(*await post_admin("/v1/admin/backup/restore", body.model_dump(),
                                             headers=auth_forward_headers(request)))


@router.post("/api/backup/cancel", dependencies=WRITE)
async def cancel(request: Request):
    return bridge_response(*await post_admin("/v1/admin/backup/cancel", {},
                                             headers=auth_forward_headers(request)))
