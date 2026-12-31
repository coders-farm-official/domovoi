"""Whole-house backup and move: the core's routes (all admin).

| Route | Tier |
|---|---|
| ``GET /v1/admin/backup`` | security read (Bearer) |
| ``GET /v1/admin/backup/estimate`` | security read |
| ``GET /v1/admin/backup/archives`` | security read |
| ``POST /v1/admin/backup`` | security + a password sign-in within 5 min |
| ``POST /v1/admin/backup/verify`` | security |
| ``POST /v1/admin/backup/restore`` | security + a password sign-in within 5 min |
| ``POST /v1/admin/backup/cancel`` | security |

A backup holds every secret of the house (the house identity, the
secret-box key, the device token, the whole database), so it asks what
the house identity backup asks: the security tier (fails closed before
setup) and a recent password sign-in. A restore replaces the house, so
the same. A backup password rides only in a POST body, is handed to the
job thread and dropped; it is never logged, stored or echoed (a plain
``str`` field checked in code, so a 422 never echoes it back).
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from domovoi import admin_auth
from domovoi.admin_auth import require_admin_security, require_admin_security_read
from domovoi.db.session import session_scope

from . import jobs
from .places import Refused, check_folder, places

log = logging.getLogger(__name__)

router = APIRouter()
READ = [Depends(require_admin_security_read)]
WRITE = [Depends(require_admin_security)]

STALE_DETAIL = (
    "sign in with the password again first: backing up or restoring the whole house needs a "
    f"password sign-in within the last {admin_auth.PHONE_GRANT_FRESH_SIGNIN_SEC // 60} minutes"
)


async def _fresh(request: Request) -> None:
    async with session_scope() as s:
        if not await admin_auth.signed_in_recently(s, admin_auth.bearer_token(request)):
            raise HTTPException(status_code=403, detail=STALE_DETAIL)


def _refused(e: Refused) -> HTTPException:
    return HTTPException(status_code=409, detail=jobs._sentence(str(e)))


@router.get("/v1/admin/backup", dependencies=READ)
async def backup_status() -> dict:
    """The page: the job (running or last), the last backups, suggested
    folders, and the last restore's result."""
    import asyncio

    try:
        hist = await jobs.history(10)
    except Exception:  # noqa: BLE001 - before V099 is applied
        hist = []
    return {"job": jobs.current(), "history": hist,
            "places": await asyncio.to_thread(places),
            "last_restore": await asyncio.to_thread(jobs.last_restore)}


@router.get("/v1/admin/backup/estimate", dependencies=READ)
async def backup_estimate(folder: str = "", media: bool = True) -> dict:
    import asyncio

    dest = None
    free_at = None
    if folder == str(jobs._default_folder()) and not jobs._default_folder().exists():
        # Made when the backup starts; a read makes nothing.
        free_at = jobs._default_folder().parent
    elif folder:
        try:
            dest = await asyncio.to_thread(check_folder, folder)
        except Refused as e:
            raise _refused(e) from None
    return await asyncio.to_thread(jobs.estimate, dest, media, None, free_at)


@router.get("/v1/admin/backup/archives", dependencies=READ)
async def backup_archives(folder: str) -> dict:
    import asyncio

    try:
        return {"archives": await asyncio.to_thread(jobs.archives_in, folder)}
    except Refused as e:
        raise _refused(e) from None


class BackupBody(BaseModel):
    folder: str = ""
    include_media: bool = True
    password: str = ""


class ArchiveBody(BaseModel):
    path: str = ""
    password: str = ""


@router.post("/v1/admin/backup", dependencies=WRITE)
async def backup_start(body: BackupBody, request: Request) -> dict:
    import asyncio

    await _fresh(request)
    try:
        job = await asyncio.to_thread(jobs.start_backup, body.folder, body.include_media, body.password or None)
    except Refused as e:
        raise _refused(e) from None
    log.info("house backup started by an admin (media=%s, password=%s)", body.include_media, bool(body.password))
    return {"job": job.public()}


@router.post("/v1/admin/backup/verify", dependencies=WRITE)
async def backup_verify(body: ArchiveBody) -> dict:
    import asyncio

    try:
        job = await asyncio.to_thread(jobs.start_verify, body.path, body.password or None)
    except Refused as e:
        raise _refused(e) from None
    return {"job": job.public()}


@router.post("/v1/admin/backup/restore", dependencies=WRITE)
async def backup_restore(body: ArchiveBody, request: Request) -> dict:
    await _fresh(request)
    import asyncio

    try:
        # Off the loop: starting a job asks systemd whether an update runs.
        job = await asyncio.to_thread(
            jobs.start_restore, body.path, body.password or None, asyncio.get_running_loop())
    except Refused as e:
        raise _refused(e) from None
    log.warning("house restore started by an admin")
    return {"job": job.public()}


@router.post("/v1/admin/backup/cancel", dependencies=WRITE)
async def backup_cancel() -> dict:
    return {"stopping": jobs.cancel(), "job": jobs.current()}
