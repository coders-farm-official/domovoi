"""Photos and files between friend houses on the dashboard (1.6.0, P2 and
P3; design note 1.6.0/FRIEND-SHARES.md section 5.2).

The core owns shares (domovoi/friend_houses/shares.py); these routes
forward to its ``/v1/admin/friend-houses`` share routes with the caller's
credentials, and wear the same tier here, so a refused caller is refused
before anything is forwarded:

* household read (``require_device_read``): ``GET /api/friend-houses/shares``,
  ``…/shares/available``, ``…/shares/{id}``, ``POST /api/photos/share-preview``;
* device (``require_device_after_setup``): accept, decline, later, cancel,
  retry; ``/api/photos/albums/{id}/share``, ``…/stop-following``,
  ``/api/photos/send-to-friend``, ``/api/photos/items/{id}/make-own-copy``;
* device and the CSRF header: ``POST /api/files/send-preview`` and
  ``/api/files/send-to-friend`` (Files ⋮ "Send to a friend"; 404 while the
  feature is off for this caller);
* admin (``require_admin_security`` and the CSRF header): the share
  settings, per-friend rules, allowed senders, the check of photos of
  children.

Who the caller is (a linked adult, a child, a shared screen, an admin) is
decided by the core from the device key the request presents: the
``X-Domovoi-Device-Key`` header rides along with the forwarded credentials
(the cookie already does). Every answer is ``no-store``. None of these is
loaded by URL (no ``<img>`` source): received photos use the existing
thumbnail and raw routes, which stay on the media-cookie gate.
"""

from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.routing import APIRoute

from domovoi.admin_auth import (
    require_admin_security,
    require_admin_security_read,
    require_device_after_setup,
    require_device_read,
)
from web.backend.api.csrf_guard import require_requested_with
from web.backend.domovoi_client import (
    auth_forward_headers,
    bridge_response,
    delete_admin,
    get_admin,
    post_admin,
    put_admin,
)


class _NoStoreRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def no_store(request: Request) -> Response:
            response = await handler(request)
            response.headers["Cache-Control"] = "no-store"
            return response

        return no_store


router = APIRouter(tags=["friend-houses"], route_class=_NoStoreRoute)
READ = [Depends(require_device_read)]
WRITE = [Depends(require_device_after_setup)]
ADMIN_READ = [Depends(require_admin_security_read)]
ADMIN = [Depends(require_requested_with), Depends(require_admin_security)]
CORE = "/v1/admin/friend-houses"
_HEX16 = re.compile(r"^[0-9a-f]{32}\Z")
_FRIEND = re.compile(r"^[a-z0-9]{1,32}\Z")
MAX_BODY = 64 * 1024


def _headers(request: Request) -> dict[str, str]:
    h = auth_forward_headers(request)
    key = (request.headers.get("x-domovoi-device-key") or "").strip()
    if key:
        h["X-Domovoi-Device-Key"] = key[:200]
    return h


def _sid(value: str) -> str:
    if not _HEX16.match(value or ""):
        raise HTTPException(status_code=404, detail="No such share.")
    return value


def _fid(value: str) -> str:
    if not _FRIEND.match(value or ""):
        raise HTTPException(status_code=404, detail="No such friend house.")
    return value


async def _body(request: Request) -> dict[str, Any]:
    raw = await request.body()
    if len(raw) > MAX_BODY:
        raise HTTPException(status_code=400, detail="That request wasn't understood.")
    if not raw:
        return {}
    try:
        import json

        data = json.loads(raw)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="That request wasn't understood.")
    return data


# ─── Friend Houses → Shares ───────────────────────────────────────────────


@router.get("/api/friend-houses/shares", dependencies=READ)
async def shares_list(request: Request, dir: str | None = None, friend_id: str | None = None,
                      cursor: str | None = None):
    """Shares in and out, newest first, each with its plain sentence. Guests 401."""
    from urllib.parse import urlencode

    q = {k: v for k, v in (("dir", dir), ("friend_id", friend_id), ("cursor", cursor)) if v}
    if friend_id:
        _fid(friend_id)
    path = f"{CORE}/shares" + (f"?{urlencode(q)}" if q else "")
    return bridge_response(*await get_admin(path, headers=_headers(request)))


@router.get("/api/friend-houses/shares/available", dependencies=READ)
async def shares_available(request: Request):
    """Whether this phone or browser may share (else the controls are hidden)."""
    return bridge_response(*await get_admin(f"{CORE}/shares/available", headers=_headers(request)))


@router.get("/api/friend-houses/shares/events", dependencies=READ)
async def shares_events(request: Request):
    """``share_offer`` / ``share_arrived`` events and the share unread counts."""
    return bridge_response(*await get_admin(f"{CORE}/shares/events", headers=_headers(request)))


@router.post("/api/friend-houses/shares/seen", dependencies=WRITE)
async def shares_seen(request: Request):
    """``{ids?}``: arrivals someone here has seen."""
    return await _post(request, f"{CORE}/shares/seen", body=await _body(request))


@router.get("/api/friend-houses/shares/settings", dependencies=ADMIN_READ)
async def shares_settings(request: Request):
    return bridge_response(*await get_admin(f"{CORE}/shares/settings", headers=_headers(request)))


@router.put("/api/friend-houses/shares/settings", dependencies=ADMIN)
async def shares_settings_put(request: Request):
    """Who may share (people or admins), "make photos smaller" by default,
    remove locations from pictures sent as files (P3)."""
    return bridge_response(*await put_admin(f"{CORE}/shares/settings", await _body(request),
                                            headers=_headers(request)))


@router.get("/api/friend-houses/shares/senders", dependencies=ADMIN_READ)
async def shares_senders(request: Request):
    return bridge_response(*await get_admin(f"{CORE}/shares/senders", headers=_headers(request)))


@router.delete("/api/friend-houses/shares/senders/{friend_id}/{handle}", dependencies=ADMIN)
async def shares_sender_delete(friend_id: str, handle: str, request: Request):
    return bridge_response(*await delete_admin(f"{CORE}/shares/senders/{_fid(friend_id)}/{_sid(handle)}",
                                               headers=_headers(request)))


@router.get("/api/friend-houses/shares/{share_id}", dependencies=READ)
async def share_one(share_id: str, request: Request):
    return bridge_response(*await get_admin(f"{CORE}/shares/{_sid(share_id)}", headers=_headers(request)))


async def _post(request: Request, path: str, *, body: dict[str, Any] | None = None, timeout: float = 30.0):
    return bridge_response(*await post_admin(path, body if body is not None else {}, timeout=timeout,
                                             headers=_headers(request)))


@router.post("/api/friend-houses/shares/{share_id}/accept", dependencies=WRITE)
async def share_accept(share_id: str, request: Request):
    """``{album_name?, private?, allow_sender?}``: ``allow_sender`` needs an
    admin; ``private`` a linked person; children never."""
    return await _post(request, f"{CORE}/shares/{_sid(share_id)}/accept", body=await _body(request))


@router.post("/api/friend-houses/shares/{share_id}/decline", dependencies=WRITE)
async def share_decline(share_id: str, request: Request):
    return await _post(request, f"{CORE}/shares/{_sid(share_id)}/decline")


@router.post("/api/friend-houses/shares/{share_id}/later", dependencies=WRITE)
async def share_later(share_id: str, request: Request):
    return await _post(request, f"{CORE}/shares/{_sid(share_id)}/later")


@router.post("/api/friend-houses/shares/{share_id}/cancel", dependencies=WRITE)
async def share_cancel(share_id: str, request: Request):
    return await _post(request, f"{CORE}/shares/{_sid(share_id)}/cancel")


@router.post("/api/friend-houses/shares/{share_id}/retry", dependencies=WRITE)
async def share_retry(share_id: str, request: Request):
    return await _post(request, f"{CORE}/shares/{_sid(share_id)}/retry")


@router.post("/api/friend-houses/shares/{share_id}/approve", dependencies=ADMIN)
async def share_approve(share_id: str, request: Request):
    """An admin checked the photos of children (owner question 2)."""
    return await _post(request, f"{CORE}/shares/{_sid(share_id)}/approve")


@router.get("/api/friend-houses/direct/friends/{friend_id}/sharing", dependencies=ADMIN_READ)
async def friend_sharing_read(friend_id: str, request: Request):
    """``{auto_accept_gb, ask_each_batch}`` for one friend."""
    return bridge_response(*await get_admin(f"{CORE}/direct/friends/{_fid(friend_id)}/sharing",
                                            headers=_headers(request)))


@router.put("/api/friend-houses/direct/friends/{friend_id}/sharing", dependencies=ADMIN)
async def friend_sharing(friend_id: str, request: Request):
    """``{auto_accept_gb, ask_each_batch}`` for one friend."""
    return bridge_response(*await put_admin(f"{CORE}/direct/friends/{_fid(friend_id)}/sharing",
                                            await _body(request), headers=_headers(request)))


# ─── Photos ───────────────────────────────────────────────────────────────


@router.post("/api/photos/share-preview", dependencies=WRITE)
async def photos_share_preview(request: Request):
    """The share sheet's facts: ``{album_id}`` or ``{item_ids}``, and the friend."""
    return await _post(request, f"{CORE}/photos/preview", body=await _body(request))


@router.post("/api/photos/albums/{album_id}/share", dependencies=WRITE)
async def photos_album_share(album_id: int, request: Request):
    """``{friend_id, resize, accept_notice?}``: the album's creator or an
    admin, and allowed to share; a private album only by its owner."""
    return await _post(request, f"{CORE}/photos/albums/{int(album_id)}/share", body=await _body(request),
                       timeout=60.0)


@router.delete("/api/photos/albums/{album_id}/share/{friend_id}", dependencies=WRITE)
async def photos_album_unshare(album_id: int, friend_id: str, request: Request):
    return bridge_response(*await delete_admin(f"{CORE}/photos/albums/{int(album_id)}/share/{_fid(friend_id)}",
                                               headers=_headers(request)))


@router.post("/api/photos/albums/{album_id}/stop-following", dependencies=WRITE)
async def photos_stop_following(album_id: int, request: Request):
    return await _post(request, f"{CORE}/photos/albums/{int(album_id)}/stop-following")


@router.post("/api/photos/send-to-friend", dependencies=WRITE)
async def photos_send_to_friend(request: Request):
    """``{friend_id, item_ids (≤500), resize, accept_notice?}``. Received
    photos are left out and counted (409 ``received_item`` when only
    received photos were picked)."""
    return await _post(request, f"{CORE}/photos/send-to-friend", body=await _body(request), timeout=60.0)


@router.post("/api/photos/items/{item_id}/make-own-copy", dependencies=WRITE)
async def photos_make_own_copy(item_id: int, request: Request):
    """"Make my own copy" of a received photo (a linked person)."""
    return await _post(request, f"{CORE}/photos/items/{int(item_id)}/make-own-copy", timeout=60.0)


# ─── Files (P3) ───────────────────────────────────────────────────────────
#
# Files ⋮ "Send to a friend": device tier and the CSRF header, like every
# Files write. 404 when the feature is off for this caller (so it is not
# discoverable); who may send is the core's call (owner question 3).
FILES_WRITE = [Depends(require_requested_with), Depends(require_device_after_setup)]


async def _files_feature_on(request: Request) -> None:
    status, body = await get_admin(f"{CORE}/shares/available", headers=_headers(request))
    if status != 200 or not isinstance(body, dict) or not body.get("can_share"):
        raise HTTPException(status_code=404, detail="Not Found")


@router.post("/api/files/send-preview", dependencies=FILES_WRITE)
async def files_send_preview(request: Request):
    """The send sheet: ``{items: [{library_id, path}], friend_id?}``."""
    await _files_feature_on(request)
    return await _post(request, f"{CORE}/files/preview", body=await _body(request), timeout=120.0)


@router.post("/api/files/send-to-friend", dependencies=FILES_WRITE)
async def files_send_to_friend(request: Request):
    """``{friend_id, items: [{library_id, path}] (≤500), note?, accept_notice?}``.
    Files marked as received are left out and counted (409
    ``received_item`` when only those were picked)."""
    await _files_feature_on(request)
    return await _post(request, f"{CORE}/files/send", body=await _body(request), timeout=120.0)
