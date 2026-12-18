"""The core's routes for photos and files between friend houses (1.6.0, P2
and P3).

Design note 1.6.0/FRIEND-SHARES.md section 5.2. The dashboard's routes
(web/backend/api/friend_shares.py) forward to these with the caller's
credentials and wear the same tier at both hops:

* **household read** (``require_device_read``): the Shares list and one
  share, what may be shared, the share sheet's preview;
* **device** (``require_device_after_setup``): accept, decline, later,
  cancel, retry; share an album, stop sharing it, stop following one; send
  photos; make my own copy. Who, beyond the tier, is checked from the
  caller's own proven device (``shares.actor_from_request``): a linked
  adult or an admin; never a child, a shared screen or an unlinked browser
  where the note says so;
* **admin** (``require_admin_security``): who may share, the per-friend
  rules, the allowed senders, the check of photos of children.

Every answer is ``no-store``. Share ids are in paths; no name, note or
token ever is. Bodies are read by hand and refused in plain words.
"""

from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from domovoi.admin_auth import (
    require_admin_security,
    require_admin_security_read,
    require_device_after_setup,
    require_device_read,
)


class _NoStore(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def no_store(request: Request) -> Response:
            response = await handler(request)
            response.headers["Cache-Control"] = "no-store"
            return response

        return no_store


router = APIRouter(prefix="/v1/admin/friend-houses", tags=["friend-houses"], route_class=_NoStore)
READ = [Depends(require_device_read)]
WRITE = [Depends(require_device_after_setup)]
ADMIN_READ = [Depends(require_admin_security_read)]
ADMIN = [Depends(require_admin_security)]
_FRIEND = re.compile(r"^[a-z0-9]{1,32}\Z")
_HEX16 = re.compile(r"^[0-9a-f]{32}\Z")


async def _json(request: Request, allowed: set[str]) -> dict[str, Any]:
    try:
        raw = await request.json()
    except Exception:  # noqa: BLE001
        raw = None
    if raw is None:
        raw = {}
    if not isinstance(raw, dict) or not set(raw) <= allowed:
        raise HTTPException(status_code=400, detail="That request wasn't understood.")
    return raw


def _share_id(value: str) -> str:
    if not _HEX16.match(value or ""):
        raise HTTPException(status_code=404, detail="No such share.")
    return value


def _friend(value: Any) -> str:
    if not isinstance(value, str) or not _FRIEND.match(value):
        raise HTTPException(status_code=404, detail="No such friend house.")
    return value


def _bool(raw: dict[str, Any], key: str, default: bool | None = None) -> bool | None:
    v = raw.get(key, default)
    if v is not None and not isinstance(v, bool):
        raise HTTPException(status_code=400, detail=f"{key} is true or false.")
    return v


def _ids(raw: Any) -> list[int]:
    if not isinstance(raw, list) or not 1 <= len(raw) <= 500 or \
            any(not isinstance(x, int) or isinstance(x, bool) or x < 1 for x in raw):
        raise HTTPException(status_code=400, detail="item_ids is a list of 1 to 500 photo ids.")
    return sorted(set(raw))


def _err(e: Exception) -> JSONResponse:
    code = getattr(e, "code", 409)
    body: dict[str, Any] = {"detail": str(e)}
    if getattr(e, "reason", None):
        body["code"] = e.reason
    return JSONResponse(body, status_code=code, headers={"Cache-Control": "no-store"})


async def _actor(request: Request):
    from domovoi.friend_houses import shares

    return await shares.actor_from_request(request)


# ─── reading ──────────────────────────────────────────────────────────────


@router.get("/shares", dependencies=READ)
async def list_shares(request: Request, dir: str | None = None, friend_id: str | None = None,
                      cursor: str | None = None):
    """Shares in and out, newest first, each with its plain sentence."""
    from domovoi.friend_houses import shares

    if dir not in (None, "", "in", "out"):
        raise HTTPException(status_code=400, detail="dir is in or out.")
    if friend_id:
        _friend(friend_id)
    if cursor is not None and len(cursor) > 120:
        raise HTTPException(status_code=400, detail="That cursor isn't one of ours.")
    try:
        return await shares.listing(await _actor(request), direction=dir or None, friend_id=friend_id or None,
                                    cursor=cursor or None)
    except shares.ShareError as e:
        return _err(e)


@router.get("/shares/available", dependencies=READ)
async def shares_available(request: Request) -> dict[str, Any]:
    """Whether this phone or browser may share at all (the controls are
    hidden otherwise), and the friends it could pick."""
    from domovoi.friend_houses import shares

    actor = await _actor(request)
    ok = await shares.can_share(actor)
    return {"can_share": ok, "friends": await shares.ready_friends() if ok else [],
            "can_accept": actor.may_accept(), "admin": actor.admin}


@router.get("/shares/events", dependencies=READ)
async def share_events() -> dict[str, Any]:
    """``share_offer`` and ``share_arrived`` events (for the phones'
    Friend Houses alerts and the pages) and the counts the unread badge adds."""
    from domovoi.friend_houses import shares

    return {"events": await shares.events(), "unread": await shares.unread()}


@router.post("/shares/seen", dependencies=WRITE)
async def shares_seen(request: Request):
    """``{ids?}``: these arrivals were seen (all when left out)."""
    from domovoi.friend_houses import shares

    body = await _json(request, {"ids"})
    ids = body.get("ids")
    if ids is not None and (not isinstance(ids, list) or len(ids) > 200
                            or any(not isinstance(x, str) or not _HEX16.match(x) for x in ids)):
        raise HTTPException(status_code=400, detail="ids is a list of share ids.")
    try:
        return {"seen": await shares.mark_seen(await _actor(request), ids)}
    except shares.ShareError as e:
        return _err(e)


@router.get("/shares/settings", dependencies=ADMIN_READ)
async def get_share_settings() -> dict[str, Any]:
    from domovoi.db.session import session_scope
    from domovoi.friend_houses import shares

    async with session_scope() as s:
        return await shares.read_settings(s)


@router.put("/shares/settings", dependencies=ADMIN)
async def put_share_settings(request: Request):
    from domovoi.friend_houses import shares

    body = await _json(request, set(shares.SETTINGS_DEFAULTS))
    try:
        return await shares.write_settings(body)
    except shares.ShareError as e:
        return _err(e)


@router.get("/shares/senders", dependencies=ADMIN_READ)
async def list_senders() -> dict[str, Any]:
    from domovoi.friend_houses import shares

    return {"senders": await shares.senders()}


@router.delete("/shares/senders/{friend_id}/{handle}", dependencies=ADMIN)
async def delete_sender(friend_id: str, handle: str) -> dict[str, Any]:
    from domovoi.friend_houses import shares

    if not _HEX16.match(handle or "") or not await shares.remove_sender(_friend(friend_id), handle):
        raise HTTPException(status_code=404, detail="No such sender.")
    return {"removed": True}


@router.get("/shares/{share_id}", dependencies=READ)
async def get_share(share_id: str, request: Request):
    from domovoi.friend_houses import shares

    try:
        return await shares.one(await _actor(request), _share_id(share_id))
    except shares.ShareError as e:
        return _err(e)


# ─── answering and stopping ───────────────────────────────────────────────


@router.post("/shares/{share_id}/accept", dependencies=WRITE)
async def accept_share(share_id: str, request: Request):
    """Accept: ``album_name`` (a followed album's name here), ``private``
    ("Only me", a linked person), ``allow_sender`` (an admin allows a new
    person at that friend's house, owner question 16)."""
    from domovoi.friend_houses import shares

    body = await _json(request, {"album_name", "private", "allow_sender"})
    name = body.get("album_name")
    if name is not None and (not isinstance(name, str) or len(name) > 200):
        raise HTTPException(status_code=400, detail="album_name is a name.")
    try:
        return await shares.accept(await _actor(request), _share_id(share_id), album_name=name,
                                   private=bool(_bool(body, "private", False)),
                                   allow_sender=bool(_bool(body, "allow_sender", False)))
    except shares.ShareError as e:
        return _err(e)


async def _simple(share_id: str, request: Request, fn: str):
    from domovoi.friend_houses import shares

    try:
        return await getattr(shares, fn)(await _actor(request), _share_id(share_id))
    except shares.ShareError as e:
        return _err(e)


@router.post("/shares/{share_id}/decline", dependencies=WRITE)
async def decline_share(share_id: str, request: Request):
    return await _simple(share_id, request, "decline")


@router.post("/shares/{share_id}/later", dependencies=WRITE)
async def later_share(share_id: str, request: Request):
    return await _simple(share_id, request, "later")


@router.post("/shares/{share_id}/cancel", dependencies=WRITE)
async def cancel_share(share_id: str, request: Request):
    return await _simple(share_id, request, "cancel")


@router.post("/shares/{share_id}/retry", dependencies=WRITE)
async def retry_share(share_id: str, request: Request):
    return await _simple(share_id, request, "retry")


@router.post("/shares/{share_id}/approve", dependencies=ADMIN)
async def approve_share(share_id: str, request: Request):
    """An admin checked the photos of children in an outgoing share (owner
    question 2): they may go."""
    return await _simple(share_id, request, "approve")


@router.get("/direct/friends/{friend_id}/sharing", dependencies=ADMIN_READ)
async def friend_sharing_read(friend_id: str):
    """Per friend: auto-accept files up to N GB (null: off) and "Ask
    before each new batch of photos in a followed album"."""
    from domovoi.friend_houses import shares

    try:
        return await shares.get_rules(_friend(friend_id))
    except shares.ShareError as e:
        return _err(e)


@router.put("/direct/friends/{friend_id}/sharing", dependencies=ADMIN)
async def friend_sharing(friend_id: str, request: Request):
    """Per friend: auto-accept files up to N GB (null: off; never for a
    flagged item or a sender not allowed yet) and "Ask before each new
    batch of photos in a followed album"."""
    from domovoi.friend_houses import shares

    body = await _json(request, {"auto_accept_gb", "ask_each_batch"})
    try:
        return await shares.set_rules(_friend(friend_id), auto_accept_gb=body.get("auto_accept_gb"),
                                      ask_each_batch=bool(_bool(body, "ask_each_batch", False)))
    except shares.ShareError as e:
        return _err(e)


# ─── photos ───────────────────────────────────────────────────────────────


@router.post("/photos/preview", dependencies=WRITE)
async def photos_preview(request: Request):
    """The share sheet: ``album_id`` or ``item_ids``; what goes, what is
    left out and why, the photos of children, the size, the lines to show."""
    from domovoi.friend_houses import shares

    body = await _json(request, {"album_id", "item_ids", "friend_id", "resize"})
    album = body.get("album_id")
    if album is not None and (not isinstance(album, int) or isinstance(album, bool) or album < 1):
        raise HTTPException(status_code=400, detail="album_id is an album's id.")
    if album is None and "item_ids" not in body:
        raise HTTPException(status_code=400, detail="Send album_id or item_ids.")
    items = _ids(body.get("item_ids")) if album is None else None
    try:
        return await shares.preview(await _actor(request), album_id=album, item_ids=items,
                                    friend_id=_friend(body["friend_id"]) if body.get("friend_id") else None,
                                    resize=_bool(body, "resize", True) is not False)
    except shares.ShareError as e:
        return _err(e)


@router.post("/photos/albums/{album_id}/share", dependencies=WRITE)
async def share_album(album_id: int, request: Request):
    from domovoi.friend_houses import shares

    body = await _json(request, {"friend_id", "resize", "accept_notice"})
    try:
        return await shares.share_album(await _actor(request), album_id, _friend(body.get("friend_id")),
                                        resize=_bool(body, "resize"),
                                        accept_notice_now=bool(_bool(body, "accept_notice", False)))
    except shares.ShareError as e:
        return _err(e)


@router.delete("/photos/albums/{album_id}/share/{friend_id}", dependencies=WRITE)
async def unshare_album(album_id: int, friend_id: str, request: Request):
    from domovoi.friend_houses import shares

    try:
        return await shares.stop_album_share(await _actor(request), album_id, _friend(friend_id))
    except shares.ShareError as e:
        return _err(e)


@router.post("/photos/albums/{album_id}/stop-following", dependencies=WRITE)
async def stop_following(album_id: int, request: Request):
    from domovoi.friend_houses import shares

    try:
        return await shares.stop_following(await _actor(request), album_id)
    except shares.ShareError as e:
        return _err(e)


@router.post("/photos/send-to-friend", dependencies=WRITE)
async def send_to_friend(request: Request):
    from domovoi.friend_houses import shares

    body = await _json(request, {"friend_id", "item_ids", "resize", "accept_notice"})
    try:
        return await shares.send_photos(await _actor(request), _friend(body.get("friend_id")),
                                        _ids(body.get("item_ids")), resize=_bool(body, "resize"),
                                        accept_notice_now=bool(_bool(body, "accept_notice", False)))
    except shares.ShareError as e:
        return _err(e)


@router.post("/photos/items/{item_id}/make-own-copy", dependencies=WRITE)
async def make_own_copy(item_id: int, request: Request):
    from domovoi.friend_houses import shares

    try:
        return await shares.make_own_copy(await _actor(request), item_id)
    except shares.ShareError as e:
        return _err(e)


# ─── files (P3) ───────────────────────────────────────────────────────────


def _file_items(raw: Any) -> list[dict[str, str]]:
    """``items``: 1 to 500 ``{library_id, path}`` as Files names them."""
    if not isinstance(raw, list) or not 1 <= len(raw) <= 500:
        raise HTTPException(status_code=400, detail="items is a list of 1 to 500 files or folders.")
    out = []
    for it in raw:
        if not isinstance(it, dict) or set(it) - {"library_id", "path"} \
                or not isinstance(it.get("library_id"), str) or not isinstance(it.get("path"), str) \
                or not 1 <= len(it["library_id"]) <= 200 or not 1 <= len(it["path"]) <= 4096:
            raise HTTPException(status_code=400, detail="Each item is a library_id and a path.")
        out.append({"library_id": it["library_id"], "path": it["path"]})
    return out


@router.post("/files/preview", dependencies=WRITE)
async def files_preview(request: Request):
    """The Files send sheet: ``{items, friend_id?}``. Each item's size and
    flags, the total, what is left out and why, the location lines."""
    from domovoi.friend_houses import share_files, shares

    body = await _json(request, {"items", "friend_id"})
    items = _file_items(body.get("items"))
    try:
        return await share_files.preview(await _actor(request), items,
                                         friend_id=_friend(body["friend_id"]) if body.get("friend_id") else None)
    except shares.ShareError as e:
        return _err(e)


@router.post("/files/make-own-copy", dependencies=WRITE)
async def files_make_own_copy(request: Request):
    """"Make my own copy" of a received file: ``{library_id, path, to_path,
    to_library_id}``. A linked person; the target must be an editable
    Files library (a removable drive: an admin). The dashboard's
    ``POST /api/files/make-own-copy`` applies the Files write rules first."""
    from domovoi.friend_houses import share_files, shares

    body = await _json(request, {"library_id", "path", "to_path", "to_library_id"})
    vals = [body.get(k) for k in ("library_id", "path")]
    if any(not isinstance(v, str) or not 1 <= len(v) <= 4096 for v in vals) \
            or not isinstance(body.get("to_path", ""), str) \
            or not isinstance(body.get("to_library_id", body.get("library_id")), str):
        raise HTTPException(status_code=400, detail="That request wasn't understood.")
    try:
        return await share_files.make_own_copy_to(
            await _actor(request), body["library_id"], body["path"], body.get("to_path", ""),
            body.get("to_library_id") or body["library_id"])
    except shares.ShareError as e:
        return _err(e)


@router.post("/files/send", dependencies=WRITE)
async def files_send(request: Request):
    """Files ⋮ "Send to a friend": ``{friend_id, items, note?,
    accept_notice?}``. A linked adult or an admin (owner question 3);
    files marked as received are left out (409 ``received_item`` when
    nothing else is left)."""
    from domovoi.friend_houses import share_files, shares

    body = await _json(request, {"friend_id", "items", "note", "accept_notice"})
    items = _file_items(body.get("items"))
    try:
        return await share_files.send(await _actor(request), _friend(body.get("friend_id")), items,
                                      note=body.get("note"),
                                      accept_notice_now=bool(_bool(body, "accept_notice", False)))
    except shares.ShareError as e:
        return _err(e)
