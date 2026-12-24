"""Photos organizing — ``/api/photos`` (1.6.0, design note PHOTOS-ORGANIZE;
owner spec 2026-12-03). The queries are in
:mod:`domovoi.media_understanding.organize`; this module holds the tiers.

**Who sees what.**

* **Guests** get nothing: reads are ``require_device_read``, writes
  ``require_device`` (401 without a household credential).
* **Shared screens** (a device an admin marked shared) see the Timeline,
  Memories and HOUSEHOLD albums, but change nothing (owner, 2026-12-03: no
  album made, no photo added or taken out, no heart); they never see who
  liked what (403 on Favorites); they never see Places (403), never a place
  in any answer, and More like this ignores people and places there. They
  can't rename, re-cover or delete an album, or make one private.
* **The household** (a phone or browser with the household credential):
  everything above, plus Places while "Use photo locations" is on, and
  who liked each photo ("Liked by <person>").
* **Favorites are each person's own** (owner, 2026-12-03): only a phone
  or browser linked to a person (it proved itself with its device key and
  is not a shared screen) can heart a photo; an unlinked one gets 403.
* **Private albums** ("Only me"): only a phone or browser linked to a
  person (it proved itself with its device key and is not a shared
  screen) can make one, and only that person sees it. Anyone else, the
  admin included, gets **404** for it, never 403, so an id doesn't say it
  exists; and its membership shows up nowhere else: not in a photo's
  albums, not in More like this, not in Memories, not in any count.
* **Make an album, add or take out photos** (owner, 2026-12-03): a person
  on their own linked phone or browser, or an admin; a private album only
  its owner. Shared screens and unlinked browsers only look (403).
  Answers carry ``can_create``, ``can_change_items`` and ``can_edit`` so
  apps hide what would be refused.
* **Rename, cover, delete**: a private album's owner; a household album's
  maker (a linked person) or an admin. Deleting an album never deletes a
  file.
* **More like this** answers 409 unless "Understand photos and videos" and
  the house's AI features are both on (the button is hidden then).

* **Photos only** (owner, 2026-12-06): no view lists a video, phone
  camera clips included (they live on the Videos page). Hearting a video
  or adding one to an album answers 422. A heart or album row left on a
  video from before is simply not shown.

Routes (reads household, writes household unless said):

* ``GET  /api/photos/timeline?month=YYYY-MM&cursor=&limit=``
* ``GET  /api/photos/months``: ``{"months": [{"year", "month", "count"}]}``
* ``GET  /api/photos/favorites?person_id=&cursor=&limit=`` (one person's hearts; the caller's when left out)
* ``GET  /api/photos/favorites/people``: who has liked something, with counts
* ``PUT|DELETE /api/photos/items/{id}/favorite`` (a linked phone or browser)
* ``GET  /api/photos/items/{id}/albums``
* ``GET  /api/photos/albums`` · ``POST /api/photos/albums {name, private}``
* ``GET  /api/photos/albums/{id}?cursor=&limit=``
* ``PATCH /api/photos/albums/{id} {name?, private?, cover_item_id?}`` · ``DELETE /api/photos/albums/{id}``
* ``POST|DELETE /api/photos/albums/{id}/items {item_ids: [≤500]}``
* ``GET  /api/photos/places`` · ``GET /api/photos/places/items?name=|at_home=true|no_town=true&cursor=``
* ``GET  /api/photos/memories?year=``
* ``GET  /api/photos/items/{id}/similar?cursor=``
* ``GET  /api/photos/settings`` · ``PUT /api/photos/settings {memories_on_home}`` (admin)

Every photo in an answer has the shape of ``/api/media/search``'s items
(without ``score`` and ``near_home``). Never a coordinate.
"""

from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request

from domovoi.admin_auth import require_admin_mutation, require_device, require_device_read
from domovoi.media_understanding import geocode, switches
from domovoi.media_understanding import organize as org
from web.backend.api import devices as devices_api
from web.backend.db import session_scope

router = APIRouter(prefix="/api/photos", tags=["photos"])

READ = [Depends(require_device_read)]
WRITE = [Depends(require_device)]

NOT_FOUND = "no such album"
SHARED_PLACES = "places aren't shown on a shared screen"
PLACES_OFF = "photo locations are turned off (an admin turns them on in Settings → Photos and videos)"
SIMILAR_OFF = ("More like this needs Understand photos and videos and the house's AI features on "
               "(an admin turns them on in Settings)")
PRIVATE_NEEDS_PERSON = ("only a phone or browser that is someone's (\"this is me\") can make an album "
                        "that only they see")
NOT_YOURS = "only the person who made this album, or an admin, can change it"
SHARED_LIKES = "who liked what isn't shown on a shared screen"
HEART_NEEDS_PERSON = ("only a phone or browser that is someone's (\"this is me\") can like a photo: "
                      "each person has their own")
WHOSE = "say whose favorites (person_id): this phone or browser isn't anyone's"
CHANGE_NEEDS_PERSON = ("albums are changed from people's own phones and browsers (\"this is me\"); "
                       "a shared screen or a browser that isn't anyone's can look at them")
SHARED_EDIT = "albums can't be renamed, changed or deleted on a shared screen"

MONTH = re.compile(r"(\d{4})-(\d{2})")
ONLY_PHOTOS_HEART = "Only photos can be hearted"
ONLY_PHOTOS_ALBUM = "Only photos go in albums"


async def viewer(request: Request, s: Any) -> org.Viewer:
    """Who is asking, once per request: the person a proven, non-shared
    device belongs to (or nobody), whether it is a shared screen, whether
    an admin Bearer came with it, and the faces and places switches."""
    from web.backend.api.chat_memory import device_person

    device = await devices_api.caller_device_row(s, request)
    shared = bool(device is not None and device.trusted and device.shared_screen)
    who = device_person(device, request) if device is not None else None
    person = who.person_id if who is not None and who.state == "linked" else None
    sw = await switches.read(s)
    child = False
    if person is not None:
        from sqlalchemy import text

        child = bool((await s.execute(text("SELECT is_child FROM people WHERE id = :p"),
                                      {"p": person})).scalar())
    return org.Viewer(person_id=person, shared=shared, admin=await devices_api.caller_is_admin(request),
                      faces_on=bool(sw["faces"]), places_on=bool(sw["places"]),
                      understanding=bool(sw["enabled"]), child=child)


def _bad_cursor(e: org.BadCursor) -> HTTPException:
    return HTTPException(status_code=422, detail=str(e))


def _month(raw: str | None) -> tuple[int, int] | None:
    if not raw:
        return None
    m = MONTH.fullmatch(raw)
    if not m or not 1 <= int(m.group(2)) <= 12 or not 1 <= int(m.group(1)) <= 9998:
        raise HTTPException(status_code=422, detail="month is YYYY-MM")
    return int(m.group(1)), int(m.group(2))


def _ids(raw: Any) -> list[int]:
    if not isinstance(raw, list) or not raw or len(raw) > org.ALBUM_BATCH_MAX:
        raise HTTPException(status_code=422, detail=f"item_ids must be a list of 1 to {org.ALBUM_BATCH_MAX} ids")
    out = []
    for x in raw:
        if not isinstance(x, int) or isinstance(x, bool) or x < 1:
            raise HTTPException(status_code=422, detail="item_ids must be positive whole numbers")
        out.append(x)
    return sorted(set(out))


# ─── Timeline ────────────────────────────────────────────────────────────


@router.get("/timeline", dependencies=READ)
async def timeline(request: Request,
                   month: str | None = Query(None, max_length=7), cursor: str | None = Query(None, max_length=48),
                   limit: int = Query(org.PAGE_DEFAULT, ge=1, le=org.PAGE_MAX),
                   sort: str = Query("newest", pattern="^(newest|oldest)$")) -> dict[str, Any]:
    mo = _month(month)
    async with session_scope() as s:
        v = await viewer(request, s)
        try:
            return await org.timeline(s, v, cursor=cursor, month=mo, limit=limit,
                                      oldest=sort == "oldest")
        except org.BadCursor as e:
            raise _bad_cursor(e) from None


@router.get("/months", dependencies=READ)
async def months() -> dict[str, Any]:
    async with session_scope() as s:
        return {"months": await org.months(s)}


# ─── Favorites ───────────────────────────────────────────────────────────


def _no_shared(v: org.Viewer) -> None:
    if v.shared:
        raise HTTPException(status_code=403, detail=SHARED_LIKES)


@router.get("/favorites", dependencies=READ)
async def favorites(request: Request, person_id: int | None = Query(None, ge=1),
                    cursor: str | None = Query(None, max_length=48),
                    limit: int = Query(org.PAGE_DEFAULT, ge=1, le=org.PAGE_MAX)) -> dict[str, Any]:
    """One person's hearts ("Liked by <person>"): ``person_id``, or the
    caller's own person when left out."""
    async with session_scope() as s:
        v = await viewer(request, s)
        _no_shared(v)
        who = person_id if person_id is not None else v.person_id
        if who is None:
            raise HTTPException(status_code=422, detail=WHOSE)
        name = await org.person_name(s, who)
        if name is None:
            raise HTTPException(status_code=404, detail="no such person")
        try:
            page = await org.favorites(s, v, who, cursor=cursor, limit=limit)
        except org.BadCursor as e:
            raise _bad_cursor(e) from None
    return {"person": {"id": who, "name": name, "me": who == v.person_id}, **page}


@router.get("/favorites/people", dependencies=READ)
async def favorite_people(request: Request) -> dict[str, Any]:
    """Everyone at home who has liked something, with how many."""
    async with session_scope() as s:
        v = await viewer(request, s)
        _no_shared(v)
        return {"people": await org.likers(s), "me": v.person_id}


async def _favorite(request: Request, item_id: int, on: bool) -> dict[str, Any]:
    async with session_scope() as s:
        v = await viewer(request, s)
        _no_shared(v)
        if v.person_id is None:
            raise HTTPException(status_code=403, detail=HEART_NEEDS_PERSON)
        kind = await org.item_kind(s, item_id)
        if kind is None:
            raise HTTPException(status_code=404, detail="no such photo or video")
        if on and kind != "image":
            # Taking an old heart off a video still works: it tidies up.
            raise HTTPException(status_code=422, detail=ONLY_PHOTOS_HEART)
        await org.set_favorite(s, v.person_id, item_id, on)
        return {"id": item_id, "favorite": on, "liked_by": await org.liked_by(s, item_id)}


@router.put("/items/{item_id}/favorite", dependencies=WRITE)
async def favorite_on(item_id: int, request: Request) -> dict[str, Any]:
    return await _favorite(request, item_id, True)


@router.delete("/items/{item_id}/favorite", dependencies=WRITE)
async def favorite_off(item_id: int, request: Request) -> dict[str, Any]:
    return await _favorite(request, item_id, False)


# ─── Albums ──────────────────────────────────────────────────────────────


def _public(a: dict[str, Any]) -> dict[str, Any]:
    return {k: val for k, val in a.items() if not k.startswith("_")}


async def _received(s: Any, v: org.Viewer, item_id: int) -> dict[str, Any] | None:
    """A photo received from a friend house (1.6.0, FRIEND-SHARES 1.7): who
    it came from, and whether this phone or browser may "Make my own copy"
    (a linked person). None for this house's own photos."""
    from sqlalchemy import text

    row = (await s.execute(text(
        "SELECT friend_name FROM friend_shared_photos WHERE item_id = :i AND direction = 'in' LIMIT 1"),
        {"i": item_id})).first()
    if row is None:
        return None
    return {"friend_name": row[0], "can_copy": v.person_id is not None and not v.shared}


@router.get("/items/{item_id}/albums", dependencies=READ)
async def item_albums(item_id: int, request: Request) -> dict[str, Any]:
    async with session_scope() as s:
        v = await viewer(request, s)
        kind = await org.item_kind(s, item_id)
        if kind is None:
            raise HTTPException(status_code=404, detail="no such photo or video")
        # Photos only (owner, 2026-12-06): a video shows no hearts or albums,
        # even rows left on it from before (PHO-21).
        photo = kind == "image"
        out = {"id": item_id, "albums": await org.item_albums(s, v, item_id) if photo else [],
               "favorite": photo and await org.is_favorite(s, v.person_id, item_id),
               "can_like": photo and v.person_id is not None and not v.shared,
               "received": await _received(s, v, item_id) if photo else None}
        if not v.shared:
            out["liked_by"] = await org.liked_by(s, item_id) if photo else []
        return out


@router.get("/albums", dependencies=READ)
async def albums(request: Request) -> dict[str, Any]:
    async with session_scope() as s:
        v = await viewer(request, s)
        return {"albums": await org.albums(s, v), "can_create": v.can_change,
                "can_make_private": v.person_id is not None and not v.shared}


@router.post("/albums", dependencies=WRITE)
async def create_album(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    try:
        name = org.clean_name(body.get("name"))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
    private = body.get("private", False)
    if not isinstance(private, bool):
        raise HTTPException(status_code=422, detail="private must be true or false")
    async with session_scope() as s:
        v = await viewer(request, s)
        if not v.can_change:
            raise HTTPException(status_code=403, detail=CHANGE_NEEDS_PERSON)
        if private and (v.person_id is None or v.shared):
            raise HTTPException(status_code=403, detail=PRIVATE_NEEDS_PERSON)
        album_id = await org.create_album(s, v, name, private)
        return _public(await org.album(s, v, album_id) or {})


def _not_following(a: dict[str, Any]) -> None:
    """An album that follows a friend's: its photos come from them (409)."""
    if a.get("follows"):
        raise HTTPException(status_code=409, detail=(
            f"This album follows {a['follows']['friend_name']}'s album. Photos come from them."))


async def _visible(s: Any, v: org.Viewer, album_id: int) -> dict[str, Any]:
    a = await org.album(s, v, album_id)
    if a is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    return a


@router.get("/albums/{album_id}", dependencies=READ)
async def album(album_id: int, request: Request,
                cursor: str | None = Query(None, max_length=48),
                limit: int = Query(org.PAGE_DEFAULT, ge=1, le=org.PAGE_MAX)) -> dict[str, Any]:
    async with session_scope() as s:
        v = await viewer(request, s)
        a = await _visible(s, v, album_id)
        try:
            page = await org.album_items(s, v, album_id, cursor=cursor, limit=limit)
        except org.BadCursor as e:
            raise _bad_cursor(e) from None
    return {"album": _public(a), **page}


@router.patch("/albums/{album_id}", dependencies=WRITE)
async def change_album(album_id: int, request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    from sqlalchemy import text

    unknown = set(body) - {"name", "private", "cover_item_id"}
    if unknown or not body:
        raise HTTPException(status_code=422, detail="send name, private or cover_item_id")
    async with session_scope() as s:
        v = await viewer(request, s)
        a = await _visible(s, v, album_id)
        if v.shared:
            raise HTTPException(status_code=403, detail=SHARED_EDIT)
        if not a["can_edit"]:
            raise HTTPException(status_code=403, detail=NOT_YOURS)
        sets: list[str] = []
        p: dict[str, Any] = {"a": album_id}
        if "name" in body:
            try:
                p["name"] = org.clean_name(body["name"])
            except ValueError as e:
                raise HTTPException(status_code=422, detail=str(e)) from None
            sets.append("name = :name")
        if "private" in body:
            private = body["private"]
            if not isinstance(private, bool):
                raise HTTPException(status_code=422, detail="private must be true or false")
            if private and a["_private_to"] is None:
                # Only its maker hides a household album: an admin can't take
                # the household's album away from everyone.
                if v.person_id is None or a["_created_by"] != v.person_id:
                    raise HTTPException(status_code=403, detail=(
                        PRIVATE_NEEDS_PERSON if v.person_id is None
                        else "only the person who made this album can make it theirs alone"))
                sets.append("private_to = :me")
                p["me"] = v.person_id
            elif not private and a["_private_to"] is not None:
                sets.append("private_to = NULL")
        if "cover_item_id" in body:
            cover = body["cover_item_id"]
            if cover is not None:
                if not isinstance(cover, int) or isinstance(cover, bool) or cover < 1:
                    raise HTTPException(status_code=422, detail="cover_item_id is a photo's id or null")
                inside = (await s.execute(text(
                    "SELECT 1 FROM photo_album_items ai JOIN media_items m ON m.id = ai.item_id "
                    "WHERE ai.album_id = :a AND ai.item_id = :i AND m.kind = 'image'"),
                    {"a": album_id, "i": cover})).first()
                if inside is None:
                    raise HTTPException(status_code=422, detail="the cover must be a photo in the album")
            sets.append("cover_item_id = :cover")
            p["cover"] = cover
        if sets:
            await s.execute(text(f"UPDATE photo_albums SET {', '.join(sets)}, updated_at = now() WHERE id = :a"), p)
        return _public(await org.album(s, v, album_id) or {})


@router.delete("/albums/{album_id}", dependencies=WRITE)
async def delete_album(album_id: int, request: Request) -> dict[str, Any]:
    from sqlalchemy import text

    async with session_scope() as s:
        v = await viewer(request, s)
        a = await _visible(s, v, album_id)
        if v.shared:
            raise HTTPException(status_code=403, detail=SHARED_EDIT)
        if not a["can_edit"]:
            raise HTTPException(status_code=403, detail=NOT_YOURS)
        await s.execute(text("DELETE FROM photo_albums WHERE id = :a"), {"a": album_id})
    return {"ok": True, "id": album_id}


@router.post("/albums/{album_id}/items", dependencies=WRITE)
async def add_to_album(album_id: int, request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    ids = _ids(body.get("item_ids"))
    async with session_scope() as s:
        v = await viewer(request, s)
        a = await _visible(s, v, album_id)
        _not_following(a)
        if not a["can_change_items"]:
            raise HTTPException(status_code=403, detail=CHANGE_NEEDS_PERSON)
        if await org.video_ids(s, ids):
            raise HTTPException(status_code=422, detail=ONLY_PHOTOS_ALBUM)
        if a.get("shared_with"):
            shared = True
        else:
            shared = False
            try:
                added = await org.add_items(s, album_id, ids)
            except org.AlbumGone:
                raise HTTPException(status_code=404, detail=NOT_FOUND) from None
            a = await org.album(s, v, album_id) or {}
    if shared:
        # Photos added to an album shared with a friend house go to that
        # house: the person needs the right to share (R8-SHARE-2).
        from domovoi.friend_houses import shares

        try:
            added = await shares.add_to_album(await shares.actor_from_request(request), album_id, ids,
                                              accept_notice_now=body.get("accept_notice") is True)
        except shares.ShareError as e:
            raise HTTPException(status_code=e.code, detail=str(e)) from None
        except org.AlbumGone:
            raise HTTPException(status_code=404, detail=NOT_FOUND) from None
        async with session_scope() as s:
            a = await org.album(s, v, album_id) or {}
    return {"added": added, "album": _public(a)}


@router.delete("/albums/{album_id}/items", dependencies=WRITE)
async def remove_from_album(album_id: int, request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    ids = _ids(body.get("item_ids"))
    async with session_scope() as s:
        v = await viewer(request, s)
        a = await _visible(s, v, album_id)
        _not_following(a)
        if not a["can_change_items"]:
            raise HTTPException(status_code=403, detail=CHANGE_NEEDS_PERSON)
        try:
            removed = await org.remove_items(s, album_id, ids)
        except org.AlbumGone:
            raise HTTPException(status_code=404, detail=NOT_FOUND) from None
        a = await org.album(s, v, album_id) or {}
    return {"removed": removed, "album": _public(a)}


# ─── Places ──────────────────────────────────────────────────────────────


async def _places_gate(request: Request, s: Any) -> tuple[org.Viewer, tuple[float, float] | None]:
    from domovoi import home_location

    v = await viewer(request, s)
    if v.shared:
        raise HTTPException(status_code=403, detail=SHARED_PLACES)
    if not v.places_on:
        raise HTTPException(status_code=409, detail=PLACES_OFF)
    return v, geocode.home_point(await home_location.load(s))


@router.get("/places", dependencies=READ)
async def places(request: Request) -> dict[str, Any]:
    async with session_scope() as s:
        _v, home = await _places_gate(request, s)
        return await org.places(s, home)


@router.get("/places/items", dependencies=READ)
async def place_items(request: Request, name: str | None = Query(None, max_length=300),
                      at_home: bool = Query(False), no_town: bool = Query(False),
                      cursor: str | None = Query(None, max_length=48),
                      limit: int = Query(org.PAGE_DEFAULT, ge=1, le=org.PAGE_MAX)) -> dict[str, Any]:
    if sum(bool(x) for x in (name, at_home, no_town)) != 1:
        raise HTTPException(status_code=422, detail="send one of name, at_home or no_town")
    async with session_scope() as s:
        v, home = await _places_gate(request, s)
        try:
            return await org.place_items(s, v, name=name, at_home=at_home, no_town=no_town, home=home,
                                         cursor=cursor, limit=limit)
        except org.BadCursor as e:
            raise _bad_cursor(e) from None


# ─── Memories ────────────────────────────────────────────────────────────


@router.get("/memories", dependencies=READ)
async def memories(request: Request, year: int | None = Query(None, ge=1900, le=9999)) -> dict[str, Any]:
    async with session_scope() as s:
        v = await viewer(request, s)
        return await org.memories(s, v, year=year)


# ─── More like this ──────────────────────────────────────────────────────


async def similar_available(s: Any) -> bool:
    """AI on images: "Understand photos and videos" and the house's AI
    features both on."""
    from domovoi import ai_features

    return bool((await switches.read(s))["enabled"]) and ai_features.enabled()


@router.get("/items/{item_id}/similar", dependencies=READ)
async def similar(item_id: int, request: Request, cursor: str | None = Query(None, max_length=4096)) -> dict[str, Any]:
    try:
        seen = org.decode_seen(cursor or "")
    except org.BadCursor as e:
        raise _bad_cursor(e) from None
    async with session_scope() as s:
        if not await similar_available(s):
            raise HTTPException(status_code=409, detail=SIMILAR_OFF)
        v = await viewer(request, s)
        page = await org.similar(s, v, item_id, seen=seen)
    if page is None:
        raise HTTPException(status_code=404, detail="no such photo")
    return {"id": item_id, **page}


# ─── Settings ────────────────────────────────────────────────────────────


@router.get("/settings", dependencies=READ)
async def get_settings() -> dict[str, Any]:
    async with session_scope() as s:
        return await org.read_settings(s)


@router.put("/settings", dependencies=[Depends(require_admin_mutation)])
async def put_settings(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    on = body.get("memories_on_home")
    if set(body) != {"memories_on_home"} or not isinstance(on, bool):
        raise HTTPException(status_code=422, detail="send memories_on_home: true or false")
    async with session_scope() as s:
        return await org.write_settings(s, on)
