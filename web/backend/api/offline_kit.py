"""The offline kit card's routes (Settings → System → Offline kit; release
1.5.0): the dashboard's side of ``domovoi/kit_builder/`` on the core.

The core makes the kit image and serves it, with its Raspberry Pi Imager
list, at ``/v1/offline-kit/<id>/…`` on the core's own address; this
router only forwards the card's reads and an admin's presses, and tells
the core the address phones and Imager reach it at (the one the join
page's QR code uses), so the Imager list it writes points at the image.
All admin: a kit takes many gigabytes of the server's disk and downloads.
A kit carrying household items downloads only with the admin's Bearer, so
the card asks for a single-use download ticket (:func:`offline_kit_ticket`,
admin write tier) and the browser then downloads the image here
(:func:`offline_kit_download`), streamed from the core to disk; the core
checks the ticket.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from domovoi.admin_auth import require_admin_mutation, require_admin_read, require_admin_security

from web.backend.domovoi_client import (
    auth_forward_headers,
    bridge_response,
    delete_admin,
    domovoi_url,
    get_admin,
    post_admin,
)

_ID_RE = re.compile(r"[A-Za-z0-9_-]{32}")
_IMAGE_RE = re.compile(r"domovoi-offline-kit-[0-9A-Za-z.+-]{1,64}\.img")

router = APIRouter(prefix="/api/offline-kit", tags=["offline-kit"])


def _core_address() -> str | None:
    from satellite import enrolment

    from web.backend.api.satellites import _advertised_core_http

    try:
        core, _ = enrolment.normalize_core(_advertised_core_http())
        return core
    except enrolment.EnrolmentError:
        return None


def _absolute(doc: Any) -> Any:
    """The finished kits' links as the browser reaches them."""
    core = _core_address()
    if not core or not isinstance(doc, dict):
        return doc
    for b in doc.get("builds") or []:
        for key in ("image_url", "os_list_url", "manifest_url"):
            url = b.get(key)
            if isinstance(url, str) and url.startswith("/"):
                b[key] = core.rstrip("/") + url
    return doc


@router.get("", dependencies=[Depends(require_admin_read)])
async def offline_kit_status(request: Request, targets: str | None = None, includes: str | None = None,
                             household: str | None = None, stick_gb: int | None = None):
    """The card for the boxes ticked: sizes, the fit check, the refusal or
    warning, the job and the finished kit."""
    q = {k: v for k, v in (("targets", targets), ("includes", includes), ("household", household),
                           ("stick_gb", stick_gb)) if v is not None}
    path = "/v1/admin/offline-kit" + (f"?{urlencode(q)}" if q else "")
    status, doc = await get_admin(path, timeout=120.0, headers=auth_forward_headers(request))
    return bridge_response(status, doc) if status != 200 else _absolute(doc)


class OfflineKitBuild(BaseModel):
    targets: list[str] = Field(default_factory=lambda: ["pc-x86_64"], max_length=4)
    includes: list[str] = Field(default_factory=lambda: ["ai", "vision", "rooms"], max_length=8)
    household: list[str] = Field(default_factory=list, max_length=64)
    stick_gb: int | None = None
    force: bool = False


@router.post("", dependencies=[Depends(require_admin_mutation)])
async def offline_kit_make(body: OfflineKitBuild, request: Request):
    """Start making the kit. 409 ``{reason, message}`` when it can't
    (``behind``: send again with ``force`` for "Make it anyway")."""
    payload = {**body.model_dump(), "core": _core_address()}
    status, doc = await post_admin("/v1/admin/offline-kit/build", payload, timeout=120.0,
                                   headers=auth_forward_headers(request))
    return bridge_response(status, doc) if status != 200 else _absolute(doc)


@router.post("/cancel", dependencies=[Depends(require_admin_mutation)])
async def offline_kit_cancel(request: Request):
    """Stop the kit being made; nothing it made is kept."""
    status, doc = await post_admin("/v1/admin/offline-kit/cancel", headers=auth_forward_headers(request))
    return bridge_response(status, doc) if status != 200 else doc


# ─── Updating from a newer kit (P5; domovoi/kit_update.py on the core) ────
# Declared before the "/{build_id}" routes, so "update" is never read as a
# kit's id. The browser sends kit.json, then each file the core lacks in
# chunks (raw bodies, at most 16 MiB), then asks to apply; this router
# forwards them as they are, with the caller's credentials.

_SID_RE = re.compile(r"[0-9a-f]{32}")
_KIT_JSON_MAX = 64 * 1024 * 1024
_CHUNK_MAX = 16 * 1024 * 1024


async def _forward_raw(method: str, path: str, request: Request, limit: int, timeout: float = 300.0):
    body = await request.body()
    if len(body) > limit:
        raise HTTPException(status_code=413, detail="too big")
    url = f"{domovoi_url().rstrip('/')}{path}"
    headers = {**auth_forward_headers(request), "Content-Type": "application/octet-stream"}
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, read=timeout)) as client:
            r = await client.request(method, url, content=body, headers=headers)
    except httpx.HTTPError:
        raise HTTPException(status_code=502, detail="the core didn't answer") from None
    try:
        doc = r.json()
    except ValueError:
        doc = r.text
    return bridge_response(r.status_code, doc) if r.status_code != 200 else doc


@router.get("/update", dependencies=[Depends(require_admin_read)])
async def offline_kit_update_status(request: Request):
    """The update from a kit: what was sent, its state, the last error."""
    status, doc = await get_admin("/v1/admin/offline-kit/update", timeout=60.0,
                                  headers=auth_forward_headers(request))
    return bridge_response(status, doc) if status != 200 else doc


# The update from a kit: security tier at both hops (it ends in the root
# update unit, like version/pull), 501 before setup (review round 7, R7-ROUTE-6).
@router.post("/update", dependencies=[Depends(require_admin_security)])
async def offline_kit_update_begin(request: Request):
    """The body is the kit's kit.json. 409/422 ``{reason, message}`` when
    the kit can't update this server; else the files to send."""
    return await _forward_raw("POST", "/v1/admin/offline-kit/update", request, _KIT_JSON_MAX)


@router.put("/update/{sid}/file", dependencies=[Depends(require_admin_security)])
async def offline_kit_update_file(sid: str, request: Request, path: str = Query(..., max_length=1024),
                                  offset: int = Query(..., ge=0)):
    """One chunk of one kit file at ``offset`` (the raw body)."""
    if not _SID_RE.fullmatch(sid):
        raise HTTPException(status_code=404, detail="no such update")
    q = urlencode({"path": path, "offset": offset})
    return await _forward_raw("PUT", f"/v1/admin/offline-kit/update/{sid}/file?{q}", request, _CHUNK_MAX)


@router.post("/update/{sid}/apply", dependencies=[Depends(require_admin_security)])
async def offline_kit_update_apply(sid: str, request: Request):
    """Check the release, move to it and start the update."""
    if not _SID_RE.fullmatch(sid):
        raise HTTPException(status_code=404, detail="no such update")
    status, doc = await post_admin(f"/v1/admin/offline-kit/update/{sid}/apply", timeout=300.0,
                                   headers=auth_forward_headers(request))
    return bridge_response(status, doc) if status != 200 else doc


@router.delete("/update", dependencies=[Depends(require_admin_security)])
async def offline_kit_update_cancel(request: Request):
    """Stop the update from a kit and remove what was uploaded."""
    status, doc = await delete_admin("/v1/admin/offline-kit/update", timeout=60.0,
                                     headers=auth_forward_headers(request))
    return bridge_response(status, doc) if status != 200 else doc


@router.post("/{build_id}/ticket", dependencies=[Depends(require_admin_mutation)])
async def offline_kit_ticket(build_id: str, request: Request):
    """A single-use download ticket for the kit's image (5 minutes), and
    the dashboard link that uses it."""
    if not _ID_RE.fullmatch(build_id):
        raise HTTPException(status_code=404, detail="no such kit")
    status, doc = await post_admin(f"/v1/admin/offline-kit/builds/{build_id}/ticket",
                                   headers=auth_forward_headers(request))
    if status != 200 or not isinstance(doc, dict):
        return bridge_response(status, doc)
    doc["url"] = f"/api/offline-kit/{build_id}/{doc['image_name']}?{urlencode({'ticket': doc['ticket']})}"
    return doc


@router.get("/{build_id}/{name}")
async def offline_kit_download(build_id: str, name: str, request: Request,
                               ticket: str | None = Query(default=None, max_length=128)):
    """A finished kit's image, streamed from the core to the browser's
    download: how the card downloads a kit that carries household items,
    with the ``ticket`` the admin minted (or the caller's own Bearer). The
    core checks either; this route adds no credential."""
    if not _ID_RE.fullmatch(build_id) or not _IMAGE_RE.fullmatch(name):
        raise HTTPException(status_code=404, detail="no such kit")
    url = f"{domovoi_url().rstrip('/')}/v1/offline-kit/{build_id}/{name}"
    if ticket:
        url += "?" + urlencode({"ticket": ticket})
    client = httpx.AsyncClient(timeout=httpx.Timeout(30.0, read=300.0))
    try:
        req = client.build_request("GET", url, headers=auth_forward_headers(request))
        r = await client.send(req, stream=True)
    except httpx.HTTPError:
        await client.aclose()
        raise HTTPException(status_code=502, detail="the core didn't answer") from None
    if r.status_code != 200:
        await r.aclose()
        await client.aclose()
        code = r.status_code if r.status_code in (401, 403, 404, 423) else 502
        raise HTTPException(status_code=code, detail="the kit can't be downloaded")

    async def body():
        try:
            async for chunk in r.aiter_raw():
                yield chunk
        finally:
            await r.aclose()
            await client.aclose()

    headers = {"Content-Disposition": f'attachment; filename="{name}"', "X-Content-Type-Options": "nosniff",
               "Cache-Control": "no-store"}
    if r.headers.get("content-length", "").isdigit():
        headers["Content-Length"] = r.headers["content-length"]
    return StreamingResponse(body(), media_type="application/octet-stream", headers=headers)


@router.delete("/{build_id}", dependencies=[Depends(require_admin_mutation)])
async def offline_kit_delete(build_id: str, request: Request):
    """Remove a finished kit image from the server."""
    if not _ID_RE.fullmatch(build_id):
        raise HTTPException(status_code=404, detail="no such kit")
    status, doc = await delete_admin(f"/v1/admin/offline-kit/builds/{build_id}", timeout=60.0,
                                     headers=auth_forward_headers(request))
    return bridge_response(status, doc) if status != 200 else _absolute(doc)
