"""Faces and people — ``/api/faces`` (1.5.0, design MEDIA-UNDERSTANDING §6
and §8; owner answers 2026-11-22). The data and the grouping live in
:mod:`domovoi.media_understanding.faces`; this module holds the tiers.

**Who sees and trains what** (owner, Q8):

* **Guests** (no household credential) get nothing: every route is the
  household device tier (``require_device_read`` / ``require_device``), so
  401.
* **Shared screens** (a device an admin marked shared, ``devices.shared_screen``)
  get nothing either: 403 on every route, an admin's Bearer included. The
  mark hangs off the self-asserted device id (web/backend/api/devices.py
  says how thin that is); it keeps faces off the kitchen tablet's screen.
* **The household** views people and groups, names a group (an existing
  person or a new, face-only one), confirms a face, says "not this
  person", hides a stranger's group, and merges or splits UNNAMED groups.
* **Admins** also merge or split anything a named person is in (it changes
  whose faces are whose), rename a group that already has a person,
  unhide and list hidden groups.
* **Forget my face**: an admin, or a phone or browser claimed as that
  person (its claim key, not a shared screen, claimed over 10 minutes ago,
  as clearing listening history takes, and before the person's oldest
  confirmed face). Admins can list and undo forgotten faces.

Every route but ``/status`` answers 409 while faces are off (no
misleading controls). No answer ever carries an embedding or a centroid,
and there is no export route: face data leaves the server only inside a
database backup.

Routes:

* ``GET  /api/faces/status``: the switch, whether the models are here,
  the fetch's last error, counts.
* ``GET  /api/faces/people``: named people with faces, and unnamed groups
  (``?more=true`` adds the small ones).
* ``GET  /api/faces/hidden`` (admin): hidden groups.
* ``GET  /api/faces/suggestions``: pairs of groups to ask "same person?"
  about (with a named person in one: admins only, who can merge those).
* ``POST /api/faces/not-same``: ``{"faces": [a, b]}``, "no, two people"
  (a named person's face: admin).
* ``GET  /api/faces/groups/{group_id}``: a group's faces (a hidden one: admin).
* ``GET  /api/faces/face/{face_id}/thumb``: the small square picture of one
  face, for an ``<img>`` (``require_device_media``), made by the paced
  thumbnail worker (204 until it is, like ``/api/images/thumb``). A hidden
  group's: an admin, or with the ``k`` an admin-only listing gave.
* ``GET  /api/faces/people/{person_id}/items``: photos and videos a person
  is in, with video moments (the search hook); paged by ``offset`` or
  ``cursor``, ``has_more`` / ``next_cursor`` say where it sits.
* ``POST /api/faces/groups/{group_id}/name``: ``{"person_id"}`` or ``{"name"}``.
* ``POST /api/faces/groups/{group_id}/hide``: ``{"hidden": bool}`` (false: admin).
* ``POST /api/faces/face/{face_id}/confirm``: optional ``{"person_id"}``.
* ``POST /api/faces/face/{face_id}/not-this-person``: on a face confirmed
  for a named person, an admin or that person's own long-claimed device
  (R7-ROUTE-9).
* ``POST /api/faces/merge``: ``{"into": group_id, "groups": [ids]}``; the
  faces become confirmed, and the answer's ``undo`` puts it back.
* ``POST /api/faces/merge/undo``: ``{"undo": id}`` (admin where the merge
  touched a named or hidden group).
* ``POST /api/faces/split``: ``{"face_ids": [ids]}``.
* ``POST /api/faces/people/{person_id}/forget``: an admin, or the
  person's own device whose claim is older than their oldest confirmed
  face (security review 2026-11-23, M9).
* ``GET /api/faces/denylist`` and ``DELETE /api/faces/denylist/{id}``
  (admin): the forgotten faces, and their undo.

Hidden groups stay admin's: naming, merging, splitting or confirming a
face in one is admin, as is moving a face that is already someone's to
someone else.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import os
import secrets
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Path as PathParam, Query, Request
from sqlalchemy import text

from domovoi import executors, image_safety
from domovoi.admin_auth import require_device, require_device_media, require_device_read
from domovoi.friend_houses import received_files
from domovoi.media_understanding import face_models, faces, switches
from web.backend.api import devices as devices_api
from web.backend.api import images as images_api
from web.backend.api import media_thumbs
from web.backend.db import session_scope

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/faces", tags=["faces"])

SHARED_SCREEN_DETAIL = "faces and people aren't shown on a shared screen"
FACES_OFF_DETAIL = "recognizing faces is turned off (an admin turns it on in Settings → Photos and videos)"
FRESH_DETAIL = ("this phone or browser said it was {name}'s less than 10 minutes ago, so until "
                "then only an admin can forget {name}'s face")
ADMIN_DETAIL = "only an admin can {what}"
NOT_LONG_CLAIMED_DETAIL = ("this phone or browser said it was {name}'s after {name}'s faces were "
                           "named, so only an admin can forget {name}'s face")
NOT_YOURS_DETAIL = ("only an admin, or {name}'s own phone or browser, can forget {name}'s face. "
                    "Sign in as an admin, or say \"this is me\" on this phone first.")


async def refuse_shared_screen(request: Request) -> None:
    """403 for a device marked as a shared screen."""
    async with session_scope() as s:
        # The caller's own device: devices.caller_device_row.
        device = await devices_api.caller_device_row(s, request)
    if device is not None and device.trusted and device.shared_screen:
        raise HTTPException(status_code=403, detail=SHARED_SCREEN_DETAIL)


READ = [Depends(require_device_read), Depends(refuse_shared_screen)]
WRITE = [Depends(require_device), Depends(refuse_shared_screen)]
MEDIA = [Depends(require_device_media), Depends(refuse_shared_screen)]

#: The face picture: square, this many pixels at most, the face box widened
#: by this share of its longer side on each side.
CROP_EDGE = 192
CROP_PAD = 0.35

#: A hidden group's face pictures are an admin's, and an ``<img>`` can't
#: show an admin sign-in: the admin-only listings hand out ``k`` with each.
_CROP_SECRET = secrets.token_bytes(32)


def _hidden_key(face_id: int) -> str:
    return hmac.new(_CROP_SECRET, str(int(face_id)).encode(), hashlib.sha256).hexdigest()[:32]


async def _require_on(s: Any) -> None:
    if not (await switches.read(s))["faces"]:
        raise HTTPException(status_code=409, detail=FACES_OFF_DETAIL)


async def _require_admin(request: Request, what: str) -> None:
    if not await devices_api.caller_is_admin(request):
        raise HTTPException(status_code=403, detail=ADMIN_DETAIL.format(what=what))


def _http(e: faces.Refused) -> HTTPException:
    return HTTPException(status_code=e.status, detail=str(e))


def _int(raw: Any, what: str) -> int:
    if not isinstance(raw, int) or isinstance(raw, bool) or raw < 1:
        raise HTTPException(status_code=422, detail=f"{what} must be a positive whole number")
    return raw


async def _any_hidden(s: Any, group_ids: list[int | None]) -> bool:
    ids = [int(g) for g in group_ids if g is not None]
    if not ids:
        return False
    return (await s.execute(text("SELECT 1 FROM face_groups WHERE id = ANY(:ids) AND hidden LIMIT 1"),
                            {"ids": ids})).first() is not None


def _ids(raw: Any, what: str, most: int = 500) -> list[int]:
    if not isinstance(raw, list) or not raw or len(raw) > most:
        raise HTTPException(status_code=422, detail=f"{what} must be a list of 1 to {most} ids")
    return [_int(x, what) for x in raw]


# ─── reads ───────────────────────────────────────────────────────────────


@router.get("/status", dependencies=READ)
async def status() -> dict[str, Any]:
    async with session_scope() as s:
        on = (await switches.read(s))["faces"]
        st = await faces.read_state(s)
        n = int((await s.execute(text("SELECT count(*) FROM media_faces"))).scalar() or 0)
        people = int((await s.execute(text(
            "SELECT count(DISTINCT person_id) FROM face_groups WHERE person_id IS NOT NULL"))).scalar() or 0)
    ready = face_models.ready()
    return {"enabled": on, "models_ready": ready,
            "fetch_error": st.get("fetch_error") if on and not ready else None,
            "faces": n, "people": people}


@router.get("/people", dependencies=READ)
async def people(more: bool = Query(False)) -> dict[str, Any]:
    async with session_scope() as s:
        await _require_on(s)
        named = await faces.people_with_faces(s)
        warnings = await faces.holder_warnings(s)
        for p in named:
            if p["id"] in warnings:
                p["merged_warning"] = warnings[p["id"]]
        groups = await faces.unnamed_groups(s, more=more)
    return {"people": named, "groups": groups, "shown_min_faces": faces.SHOWN_MIN_FACES}


@router.get("/hidden", dependencies=READ)
async def hidden_groups(request: Request) -> dict[str, Any]:
    await _require_admin(request, "see hidden groups")
    async with session_scope() as s:
        await _require_on(s)
        groups = await faces.unnamed_groups(s, hidden=True)
    for g in groups:
        if g.get("cover"):
            g["cover"]["k"] = _hidden_key(g["cover"]["face_id"])
    return {"groups": groups}


@router.get("/suggestions", dependencies=READ)
async def suggestions(request: Request) -> dict[str, Any]:
    admin = await devices_api.caller_is_admin(request)
    async with session_scope() as s:
        await _require_on(s)
        return {"suggestions": await faces.suggestions(s, named=admin)}


@router.get("/groups/{group_id}", dependencies=READ)
async def group(group_id: int, request: Request, limit: int = Query(200, ge=1, le=500),
                offset: int = Query(0, ge=0)) -> dict[str, Any]:
    async with session_scope() as s:
        await _require_on(s)
        try:
            out = await faces.group_faces(s, group_id, limit=limit, offset=offset)
        except faces.Refused as e:
            raise _http(e) from None
    if out["hidden"]:
        await _require_admin(request, "see a hidden group")
        for f in out["faces"]:
            f["k"] = _hidden_key(f["face_id"])
    return out


@router.get("/people/{person_id}/items", dependencies=READ)
async def person_items(person_id: int, confirmed: bool = Query(False),
                       kind: str | None = Query(None, pattern="^(image|video)$"),
                       limit: int = Query(200, ge=1, le=500), offset: int = Query(0, ge=0),
                       cursor: str | None = Query(None, max_length=8)) -> dict[str, Any]:
    """``cursor`` (the ``next_cursor`` of the page before) stands in for
    ``offset``: the dashboard's grid loads as it scrolls (usePagedList)."""
    if cursor:
        if not cursor.isdigit():
            raise HTTPException(status_code=422, detail="cursor is the next_cursor of the page before")
        offset = int(cursor)
    async with session_scope() as s:
        await _require_on(s)
        items = await faces.items_for_person(s, person_id, confirmed_only=confirmed, kind=kind,
                                             limit=limit + 1, offset=offset)
    more = len(items) > limit
    items = items[:limit]
    return {"person_id": person_id, "items": items, "has_more": more,
            "next_cursor": str(offset + len(items)) if more else None}


# ─── one face's small picture ────────────────────────────────────────────


def _crop(src: Path, dest: Path, box: list[float]) -> media_thumbs.Outcome:
    """The square around one face (``box``: fractions of the upright
    picture) as a WebP at ``dest``. A JPEG is decoded only as large as the
    face needs."""
    try:
        from PIL import ImageOps
    except ImportError:
        return "retry"
    tmp = dest.with_name(f"{dest.stem}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        x, y, w, h = box
        with image_safety.open_image(src, image_safety.LIBRARY_FORMATS) as im:
            if im.format == "JPEG":
                # The long edge the whole picture needs for the face's
                # square to come out CROP_EDGE across; square, so it holds
                # however the picture is turned.
                need = int(CROP_EDGE / max(min(1.0, max(w, h) * (1 + 2 * CROP_PAD)), 0.01))
                im.draft(None, (need, need))
            up = ImageOps.exif_transpose(im)
            W, H = up.size
            side = min(max(w * W, h * H) * (1 + 2 * CROP_PAD), W, H)
            left = min(max((x + w / 2) * W - side / 2, 0), W - side)
            top = min(max((y + h / 2) * H - side / 2, 0), H - side)
            face = up.resize((CROP_EDGE, CROP_EDGE) if side > CROP_EDGE else (max(int(side), 1),) * 2,
                             box=(left, top, left + side, top + side))
            if face.mode not in ("RGB", "RGBA"):
                face = face.convert("RGB")
            dest.parent.mkdir(parents=True, exist_ok=True)
            face.save(tmp, "WEBP", quality=82)
        os.replace(tmp, dest)
        return "ok"
    except image_safety.PictureRefused:
        return "failed"
    except OSError as e:
        return "retry" if e.errno is not None else "failed"
    except Exception as e:  # noqa: BLE001 — any other decode failure ⇒ sentinel
        log.debug("faces: crop failed: %s", type(e).__name__)
        return "failed"
    finally:
        tmp.unlink(missing_ok=True)


@router.get("/face/{face_id}/thumb", dependencies=MEDIA)
async def face_thumb(request: Request, face_id: int = PathParam(..., ge=1, le=2**62),
                     k: str | None = Query(None, max_length=64)):
    """``204`` with ``no-store`` until the picture is made
    (``media_thumbs.ready`` then names ``{"kind": "face", "path": "<id>"}``).
    Never kept for good: the browser asks each time (``304`` while it is
    the same), so a forgotten face or faces off stops being shown.

    Only the database and the server's own cache folder are touched here:
    the photo's drive is read by the job, off the event loop."""
    async with session_scope() as s:
        await _require_on(s)
        row = (await s.execute(text(
            "SELECT i.library_id, i.rel_path, i.size_bytes, i.mtime, f.box, COALESCE(g.hidden, false) "
            "FROM media_faces f JOIN media_items i ON i.id = f.item_id "
            "LEFT JOIN face_groups g ON g.id = f.group_id "
            "WHERE f.id = :f AND i.kind = 'image' AND i.missing_since IS NULL"), {"f": face_id})).first()
    if row is None:
        raise HTTPException(status_code=404, detail="no such face")
    library_id, rel, size_bytes, mtime, box, hidden = row
    if hidden and not (k is not None and hmac.compare_digest(k.encode(), _hidden_key(face_id).encode())):
        await _require_admin(request, "see a hidden group")
    box = [float(x) for x in box]
    key = faces.crop_key(library_id, rel, size_bytes, mtime, box)
    out = faces.crops_dir() / f"{key}.webp"

    async def make() -> media_thumbs.Outcome:
        # The queue may run this after the face was forgotten.
        async with session_scope() as s:
            still = (await switches.read(s))["faces"] and (await s.execute(
                text("SELECT 1 FROM media_faces WHERE id = :f"), {"f": face_id})).first() is not None
        if not still:
            return "retry"
        try:
            lib = await images_api._resolve_library(library_id)
            target = await asyncio.to_thread(images_api._resolve_image, lib, rel)
        except (HTTPException, OSError):
            return "retry"
        # A picture received from a friend house is never opened here (F2).
        return await received_files.unless_received(
            lib.id, lib.root_path, target, lambda: executors.run("pictures", _crop, target, out, box))

    return media_thumbs.answer(
        key=key, kind="face", out=out, sentinel=out.with_suffix(".none"), media_type="image/webp",
        request_v=None, if_none_match=request.headers.get("if-none-match"), make=make,
        ident={"kind": "face", "library_id": "", "path": str(face_id)},
        est_bytes=min(int(size_bytes), media_thumbs.THUMB_READ_CAP),
    )


# ─── training ────────────────────────────────────────────────────────────


@router.post("/groups/{group_id}/name", dependencies=WRITE)
async def name_group(group_id: int, request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    async with session_scope() as s:
        await _require_on(s)
        try:
            current = await faces.group_person(s, group_id)
            if await _any_hidden(s, [group_id]):
                await _require_admin(request, "name a hidden group")
            if "person_id" in body:
                pid = _int(body["person_id"], "person_id")
            elif isinstance(body.get("name"), str):
                pid = await faces.person_for_name(s, body["name"])
            else:
                raise HTTPException(status_code=422, detail="send person_id or name")
            if current is not None and current != pid:
                await _require_admin(request, "move a named person's faces to someone else")
            return await faces.name_group(s, group_id, pid)
        except faces.Refused as e:
            raise _http(e) from None


@router.post("/groups/{group_id}/hide", dependencies=WRITE)
async def hide_group(group_id: int, request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    hidden = body.get("hidden")
    if not isinstance(hidden, bool):
        raise HTTPException(status_code=422, detail="hidden must be true or false")
    if not hidden:
        await _require_admin(request, "show a hidden group again")
    async with session_scope() as s:
        await _require_on(s)
        try:
            return await faces.hide_group(s, group_id, hidden)
        except faces.Refused as e:
            raise _http(e) from None


@router.post("/face/{face_id}/confirm", dependencies=WRITE)
async def confirm(face_id: int, request: Request, body: dict[str, Any] | None = Body(None)) -> dict[str, Any]:
    """Confirm a face (its suggestion, or ``person_id``). Moving a face that
    is already someone's (suggested or confirmed, or in a named group) to a
    different person, or confirming a face in a hidden group, is admin."""
    pid = _int(body["person_id"], "person_id") if body and "person_id" in body else None
    async with session_scope() as s:
        await _require_on(s)
        f = (await s.execute(text(
            "SELECT f.person_id, f.group_id, g.person_id FROM media_faces f "
            "LEFT JOIN face_groups g ON g.id = f.group_id WHERE f.id = :f"), {"f": face_id})).first()
        if f is not None:
            owners = {p for p in (f[0], f[2]) if p is not None}
            if pid is not None and owners - {pid}:
                await _require_admin(request, "move a face that is someone else's")
            if await _any_hidden(s, [f[1]]):
                await _require_admin(request, "confirm a face in a hidden group")
        try:
            return await faces.confirm_face(s, face_id, pid)
        except faces.Refused as e:
            raise _http(e) from None


NOT_THIS_PERSON_DETAIL = ("only an admin, or {name}'s own phone or browser, can take a confirmed "
                          "face from {name}")


async def _own_long_claimed_device(s: Any, request: Request, person_id: int, since: Any) -> bool:
    """Whether the caller is ``person_id``'s own phone or browser under the
    "forget my face" rules (M9): its claim key proves it, it is not a
    shared screen, and it said it was theirs over 10 minutes ago and
    before ``since`` (when the face was found), so a household token can't
    claim someone and strip their faces at once."""
    from web.backend.api.music_listens import FRESH_CLAIM

    device = await devices_api.caller_device_row(s, request)
    if device is None or device.owner_person_id != person_id or device.shared_screen:
        return False
    if not devices_api.proves_claim(device, request):
        return False
    claimed = device.owner_claimed_at
    if claimed is None or claimed > datetime.now(timezone.utc) - FRESH_CLAIM:
        return False
    return since is None or claimed < since


@router.post("/face/{face_id}/not-this-person", dependencies=WRITE)
async def not_this_person(face_id: int, request: Request) -> dict[str, Any]:
    """"Not this person". On a suggestion, any household device. On a face
    CONFIRMED for a named person it takes their face training away for
    good, so only an admin or that person's own long-claimed phone or
    browser may (security review round 7, R7-ROUTE-9), as for "forget my
    face"; every other way to take a face from a named person is admin."""
    async with session_scope() as s:
        await _require_on(s)
        f = (await s.execute(text(
            "SELECT f.person_id, f.confirmed, g.person_id, f.created_at FROM media_faces f "
            "LEFT JOIN face_groups g ON g.id = f.group_id WHERE f.id = :f"), {"f": face_id})).first()
        owner = None if f is None else (f[0] if f[0] is not None else f[2])
        if f is not None and f[1] and owner is not None:
            if not (await devices_api.caller_is_admin(request)
                    or await _own_long_claimed_device(s, request, int(owner), f[3])):
                row = (await s.execute(text("SELECT name FROM people WHERE id = :p"),
                                       {"p": owner})).first()
                name = row[0] if row else "this person"
                raise HTTPException(status_code=403, detail=NOT_THIS_PERSON_DETAIL.format(name=name))
        try:
            return await faces.reject_face(s, face_id)
        except faces.Refused as e:
            raise _http(e) from None


@router.post("/merge", dependencies=WRITE)
async def merge(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    into = _int(body.get("into"), "into")
    others = _ids(body.get("groups"), "groups", most=50)
    async with session_scope() as s:
        await _require_on(s)
        try:
            named = [g for g in [into, *others] if await faces.group_person(s, g) is not None]
            if named:
                await _require_admin(request, "merge a named person's faces")
            if await _any_hidden(s, [into, *others]):
                await _require_admin(request, "merge a hidden group")
            return await faces.merge_groups(s, into, others)
        except faces.Refused as e:
            raise _http(e) from None


@router.post("/merge/undo", dependencies=WRITE)
async def undo_merge(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    undo = body.get("undo")
    if not isinstance(undo, str) or not 1 <= len(undo) <= 64:
        raise HTTPException(status_code=422, detail="send the undo from the merge")
    async with session_scope() as s:
        await _require_on(s)
        try:
            if await faces.merge_needs_admin(s, undo):
                await _require_admin(request, "undo this merge")
            return await faces.undo_merge(s, undo)
        except faces.Refused as e:
            raise _http(e) from None


@router.post("/split", dependencies=WRITE)
async def split(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    ids = _ids(body.get("face_ids"), "face_ids")
    async with session_scope() as s:
        await _require_on(s)
        named = (await s.execute(text(
            "SELECT 1 FROM media_faces f JOIN face_groups g ON g.id = f.group_id "
            "WHERE f.id = ANY(:ids) AND g.person_id IS NOT NULL LIMIT 1"), {"ids": ids})).first()
        if named:
            await _require_admin(request, "split a named person's faces")
        hidden = (await s.execute(text(
            "SELECT 1 FROM media_faces f JOIN face_groups g ON g.id = f.group_id "
            "WHERE f.id = ANY(:ids) AND g.hidden LIMIT 1"), {"ids": ids})).first()
        if hidden:
            await _require_admin(request, "split a hidden group")
        try:
            return await faces.split_faces(s, ids)
        except faces.Refused as e:
            raise _http(e) from None


@router.post("/not-same", dependencies=WRITE)
async def not_same(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    ids = _ids(body.get("faces"), "faces", most=2)
    if len(set(ids)) != 2:
        raise HTTPException(status_code=422, detail="faces must be two different faces")
    async with session_scope() as s:
        await _require_on(s)
        rows = (await s.execute(text(
            "SELECT COALESCE(f.person_id, g.person_id) FROM media_faces f "
            "LEFT JOIN face_groups g ON g.id = f.group_id WHERE f.id = ANY(:ids)"), {"ids": ids})).all()
        if len(rows) != 2:
            raise HTTPException(status_code=404, detail="no such face")
        if any(r[0] is not None for r in rows):
            await _require_admin(request, "answer about a named person's faces")
        # Only what could be asked: no hidden group, no friend's faces.
        named = await devices_api.caller_is_admin(request)
        if not await faces.is_askable(s, ids[0], ids[1], named=named):
            raise HTTPException(status_code=409, detail="that isn't being asked any more")
        try:
            return await faces.not_same(s, ids[0], ids[1])
        except faces.Refused as e:
            raise _http(e) from None


# ─── forget my face ──────────────────────────────────────────────────────


@router.post("/people/{person_id}/forget", dependencies=WRITE)
async def forget(person_id: int, request: Request,
                 body: dict[str, Any] | None = Body(None)) -> dict[str, Any]:
    """Forget one person's face: an admin, or that person's own claimed
    phone or browser (claim key, not a shared screen, claimed over 10
    minutes ago). Works with faces on or off (off, there is nothing left
    but the denylist entry it adds when it can). Where their faces include
    another named person's, merged in within the day, it answers 409 with
    that warning until sent ``{"confirm_merged": true}``."""
    from web.backend.api.music_listens import FRESH_CLAIM

    admin = await devices_api.caller_is_admin(request)
    async with session_scope() as s:
        row = (await s.execute(text("SELECT name FROM people WHERE id = :p"), {"p": person_id})).first()
        if row is None:
            raise HTTPException(status_code=404, detail=f"person {person_id} not found")
        name = row[0]
        if not admin:
            # The caller's own device: devices.caller_device_row.
            device = await devices_api.caller_device_row(s, request)
            if device is None or device.owner_person_id != person_id or device.shared_screen:
                raise HTTPException(status_code=403, detail=NOT_YOURS_DETAIL.format(name=name))
            if not devices_api.proves_claim(device, request):
                raise HTTPException(status_code=403, detail=(
                    devices_api.WRONG_KEY_DETAIL if device.claim_key_hash else devices_api.RECLAIM_DETAIL
                ).format(name=name))
            claimed = device.owner_claimed_at
            if claimed is None or claimed > datetime.now(timezone.utc) - FRESH_CLAIM:
                raise HTTPException(status_code=403, detail=FRESH_DETAIL.format(name=name))
            # The claim must be older than the faces it would forget: a
            # phone that claimed a person after their faces were confirmed
            # (or a person with none confirmed) needs an admin, so a
            # household token can't claim someone and erase them for good.
            # Faces a merge moved are still theirs for this check.
            oldest = (await s.execute(text(
                "SELECT min(created_at) FROM media_faces WHERE (person_id = :p AND confirmed) OR id = ANY(:f)"),
                {"p": person_id, "f": await faces.former_faces(s, person_id)})).scalar()
            if oldest is None or claimed >= oldest:
                raise HTTPException(status_code=403, detail=NOT_LONG_CLAIMED_DETAIL.format(name=name))
        warning = (await faces.holder_warnings(s)).get(person_id)
        if warning and not (body and body.get("confirm_merged") is True):
            raise HTTPException(status_code=409, detail=warning)
        out = await faces.forget_person(s, person_id)
    # Again, now it is committed: a picture asked for meanwhile saw the face.
    faces.drop_crops()
    log.info("faces: person %s forgotten (%s)", person_id, "admin" if admin else "their device")
    return {"person_id": person_id, **out}


# ─── the denylist (admin) ────────────────────────────────────────────────


@router.get("/denylist", dependencies=READ)
async def denylist(request: Request) -> dict[str, Any]:
    """The "forget my face" entries (admin): ids and dates only, never the
    signature. Each entry is one forgotten face, tied to nobody."""
    await _require_admin(request, "see forgotten faces")
    async with session_scope() as s:
        rows = (await s.execute(text(
            "SELECT id, model, created_at FROM face_denylist ORDER BY id"))).all()
    return {"entries": [{"id": int(r[0]), "model": r[1],
                         "created_at": r[2].isoformat() if r[2] else None} for r in rows]}


@router.delete("/denylist/{entry_id}", dependencies=WRITE)
async def delete_denylist_entry(entry_id: int, request: Request) -> dict[str, Any]:
    """Undo a "forget my face" (admin): the face may be learned again from
    photos analysed from now on (the photos it was forgotten from are
    looked at again for faces)."""
    await _require_admin(request, "undo a forgotten face")
    async with session_scope() as s:
        gone = (await s.execute(text("DELETE FROM face_denylist WHERE id = :i"), {"i": entry_id})).rowcount
        if not gone:
            raise HTTPException(status_code=404, detail="no such entry")
        requeued = await faces.requeue_faceless(s)
    log.info("faces: denylist entry %s removed by an admin", entry_id)
    return {"deleted": entry_id, "requeued": requeued}
