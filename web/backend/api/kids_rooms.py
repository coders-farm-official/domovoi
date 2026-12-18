"""Kids' rooms on the dashboard (1.6.0): the settings and the listen log.

The rules live in domovoi/kids_room.py (both processes use it); the
listening itself is the core's ``/v1/kids-listen/{room_id}`` socket, from
the phone apps only. Tiers, checked here:

* ``GET /api/kids-rooms`` — the settings (rooms, parents, each parent's
  devices and whether each may listen, who is marked a child): an admin
  (Bearer or the dashboard cookie, a read);
* ``PUT /api/kids-rooms/{room_id}``, ``POST …/parents/{person_id}/allow-devices``,
  ``PUT /api/kids-rooms/people/{person_id}/child`` — an admin (Bearer);
* ``GET /api/kids-rooms/mine`` — the kids' rooms THIS phone may listen to,
  from its device key and its person: any household device (a keyless
  one gets an empty list and the reason);
* ``GET /api/kids-rooms/log`` — an admin, or a household member who isn't
  marked a child (a keyed, non-shared device claimed by a person);
* ``DELETE /api/kids-rooms/log`` — an admin (Bearer); the clearing is
  itself logged and can't be cleared.

Shapes: docs/API_REFERENCE.md, "Kids' room listen-in".
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from domovoi import kids_room
from domovoi.admin_auth import check_admin_request, require_admin_security, require_device_read
from domovoi.room_devices import require_id_paths
from web.backend.db import session_scope
from web.backend.domovoi_client import get_cached_snapshot

router = APIRouter(prefix="/api/kids-rooms", tags=["kids-rooms"], dependencies=[Depends(require_id_paths)])

# Who may open a child's room microphone is a security decision: these fail
# closed (501) while the house has no admin password, like the listen socket
# (R8-KIDS-1). The settings read keeps the dashboard cookie after setup (it
# only renders; it changes nothing).
async def require_kids_admin_read(request: Request) -> None:
    result = await check_admin_request(request)
    if result in ("ok", "cookie-only"):
        return
    if result == "pre-setup":
        raise HTTPException(
            status_code=501,
            detail="auth not configured — complete the first-run admin setup before using this endpoint",
        )
    raise HTTPException(status_code=401, detail="admin session required")


ADMIN_READ = [Depends(require_kids_admin_read)]
ADMIN = [Depends(require_admin_security)]
READ = [Depends(require_device_read)]


class KidsRoomBody(BaseModel):
    enabled: bool = True
    chime: bool = True
    parents: list[int] = Field(default_factory=list, max_length=50)


class ChildBody(BaseModel):
    is_child: bool


def _refused(status: int, code: str, detail: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": detail, "code": code})


async def _need_tables(s: Any) -> None:
    if not await kids_room.has_tables(s):
        raise HTTPException(status_code=503, detail="this database needs the migrations (V102)")


@router.get("", dependencies=ADMIN_READ)
async def read_settings() -> dict[str, Any]:
    """Every kids' room with its parents (and each parent's devices: which
    may listen and why not), every person with their child marker."""
    async with session_scope() as s:
        out = await kids_room.read_settings(s)
    # How each room's device shows a listen-in (the core's word, live):
    # "light", "screen", "tray", "none"; null while it is offline. The card
    # says plainly what the room will see (no light is not a refusal).
    signs = (get_cached_snapshot() or {}).get("satellite_listen_sign") or {}
    for room in out.get("rooms") or []:
        sign = signs.get(room.get("room_id")) if isinstance(signs, dict) else None
        room["listen_sign"] = sign if sign in kids_room.LISTEN_SIGNS else None
    return out


@router.put("/{room_id}", dependencies=ADMIN)
async def save_room(room_id: str, body: KidsRoomBody) -> Any:
    """Mark or unmark a kids' room, its chime and its parents. A child
    can't be a parent (409 ``child_as_parent``)."""
    async with session_scope() as s:
        await _need_tables(s)
        try:
            await kids_room.save_room(s, room_id, enabled=body.enabled, chime=body.chime,
                                      parents=body.parents)
        except kids_room.SettingsError as e:
            await s.rollback()
            return _refused(e.status, e.code, e.detail)
        return await kids_room.read_settings(s)


@router.post("/{room_id}/parents/{person_id}/allow-devices", dependencies=ADMIN)
async def allow_devices(room_id: str, person_id: int) -> Any:
    """"Allow <name>'s devices": every device claimed by this parent up to
    now may listen (one claimed later, without an approval, may not)."""
    async with session_scope() as s:
        await _need_tables(s)
        if not await kids_room.confirm_devices(s, room_id, person_id):
            return _refused(404, "not_a_parent", "that person isn't a parent of this kids' room")
        return await kids_room.read_settings(s)


@router.put("/people/{person_id}/child", dependencies=ADMIN)
async def set_child(person_id: int, body: ChildBody) -> Any:
    """Mark or unmark a person as a child. A child is taken off every kids'
    room's parents, and can't read the listen log."""
    async with session_scope() as s:
        await _need_tables(s)
        if not await kids_room.set_child(s, person_id, body.is_child):
            return _refused(404, "person_not_found", f"person {person_id} not found")
        return await kids_room.read_settings(s)


@router.get("/mine", dependencies=READ)
async def mine(request: Request) -> dict[str, Any]:
    """The kids' rooms this phone may listen to (``allowed``), and ones it
    would once an admin allows its devices (``code:
    parent_device_unconfirmed``). ``reason`` says why the list is empty for
    a device the server can't name."""
    async with session_scope() as s:
        if not await kids_room.has_tables(s):
            return {"rooms": [], "reason": None, "limit_sec": kids_room.LISTEN_LIMIT_SEC}
        who = await kids_room.listener_from(request, s)
        reason = None
        if who.device_id is None:
            reason = kids_room.DEVICE_KEY_MISSING
        elif who.shared_screen:
            reason = kids_room.SHARED_SCREEN
        rooms = [] if reason else await kids_room.listenable_rooms(s, who)
        return {"rooms": rooms, "reason": reason, "limit_sec": kids_room.LISTEN_LIMIT_SEC}


@router.get("/log", dependencies=READ)
async def read_log(
    request: Request,
    limit: int = Query(100, ge=1, le=500),
    before_id: int | None = Query(None, ge=1),
) -> Any:
    """Newest first: listen-ins (live ones too), refused attempts, and
    clearings. Admins and household members not marked as children."""
    async with session_scope() as s:
        await _need_tables(s)
        tier = await kids_room.log_reader(s, request)
        if tier is None:
            return _refused(
                403, "not_a_household_adult",
                "the listen log is for admins and household members who aren't marked as children; "
                "say \"this is me\" on this phone first",
            )
        return {"entries": await kids_room.read_log(s, limit=limit, before_id=before_id),
                "can_clear": tier == "admin"}


@router.delete("/log", dependencies=ADMIN)
async def clear_log(request: Request) -> dict[str, Any]:
    """Clear every finished entry. A session still running stays, and a
    line saying an admin cleared N entries is added (it can't be cleared)."""
    async with session_scope() as s:
        await _need_tables(s)
        who = await kids_room.listener_from(request, s)
        gone = await kids_room.clear_log(s, who)
    return {"cleared": gone}
