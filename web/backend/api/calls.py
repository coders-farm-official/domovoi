"""Calls on the dashboard's API: ``/api/calls`` (1.6.0, phase C1).

A room can ring a person's phones ("Domovoi, call Mom"); the ringing and
the call sockets are the core's (``/v1/calls/listen``,
``/v1/calls/{call_id}/audio``, domovoi/calls.py). The stored rules are
domovoi/calls_store.py. Here, with their tiers:

* ``POST /api/calls/ring-key`` — the phone registers its ring key (the
  public half of an Ed25519 key it made): the device tier without the
  pre-setup grace, its device key, and the home network only (``403
  lan_only``). A guest or a shared screen gets ``409 guest``. One per
  device; a new one replaces it. ``DELETE`` drops it (device tier + key).
* ``GET /api/calls/me`` / ``PUT /api/calls/me`` — the caller's own ringing
  choices ("Rooms can ring me", "Don't ring me"), from a phone or browser
  claimed by them (device tier + device key).
* ``GET /api/calls/people`` (admin read) / ``PUT /api/calls/people/{id}``
  (admin) — every person's choices, and the admin's switch that turns
  ringing off for one person.
* ``GET /api/calls/rooms/{room_id}`` (household read) / ``PUT`` (admin) —
  the room's "Ask first for calls from away and in quiet hours", off by
  default.
* ``GET /api/calls/history`` — the call log: an admin reads every call, a
  household member the calls they made or received.

Shapes: docs/API_REFERENCE.md, "Calls".
"""

from __future__ import annotations

import logging
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import text

from domovoi import admin_auth, calls_store, chat_access, net_safety, room_ids, server_identity, web_hop
from domovoi.db.repositories import RoomsRepository
from domovoi.admin_auth import (
    require_admin_security,
    require_device,
    require_device_after_setup,
    require_device_read,
)
from domovoi.room_devices import require_id_paths
from web.backend.api.kids_rooms import require_kids_admin_read
from web.backend.db import session_scope

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/calls", tags=["calls"], dependencies=[Depends(require_id_paths)])

READ = [Depends(require_device_read)]
DEVICE = [Depends(require_device)]
# The settings that decide whether a room is asked before its microphone
# opens ("Ask first", an admin's "ringing off"), and the people list (names,
# the child marker), have no pre-setup grace, like the kids' room routes
# (R8M-ROOMS-4, as R8-KIDS-1).
ADMIN_READ = [Depends(require_kids_admin_read)]
ADMIN = [Depends(require_admin_security)]


def _refused(status: int, code: str, detail: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": detail, "code": code})


async def _need_tables(s: Any) -> None:
    if not await calls_store.has_tables(s):
        raise HTTPException(status_code=503, detail="this database needs the migrations (V114)")


async def _device(request: Request, s: Any) -> tuple[str, int | None] | JSONResponse:
    """``(device_id, person_id)`` of the calling phone or browser, proven by
    its device key, or the refusal to answer with."""
    if await admin_auth.request_is_guest(request):
        return _refused(409, "guest", "calls are for household members' phones")
    found = await chat_access.device_for_key(s, chat_access.presented_device_key(request))
    if found is None:
        return _refused(401, "device_key_required",
                        "this phone can't prove which device it is (its device key is missing or out of "
                        "date): register it again at home")
    device_id, shared = found
    if shared:
        return _refused(409, "guest", "a shared screen is the household's, not a member's phone")
    return device_id, await chat_access.device_owner(s, device_id)


# ─── The ring key ────────────────────────────────────────────────────────


class RingKeyBody(BaseModel):
    # A plain string, checked by hand: a validation echo never carries it back.
    pub: Any = None


@router.post(
    "/ring-key",
    dependencies=[Depends(require_device_after_setup)],
    responses={
        400: {"description": '{"code": "bad_key"}: not 32 bytes of unpadded base64url'},
        401: {"description": '{"code": "device_key_required"}, or the device tier\'s own answer'},
        403: {"description": '{"code": "lan_only"}: not called from the home network'},
        409: {"description": '{"code": "guest"}: a guest or a shared screen'},
    },
)
async def register_ring_key(body: RingKeyBody, request: Request) -> Any:
    """Register (or replace) this phone's ring key: the public half of the
    Ed25519 key it signs ring-key challenges with (``/v1/calls/listen``,
    the call audio socket). 43 characters of unpadded base64url. The
    answer names the device and the house fingerprint the phone signs
    with (it must match the one the phone pinned)."""
    # The core's rule for "home network" (net_safety.is_home_peer): fails
    # closed on an address it can't read; 100.64/10 (a tailnet) is home.
    if not net_safety.is_home_peer(
            web_hop.claimed_address(request) or admin_auth.request_source(request)):
        return _refused(403, "lan_only", "calls are set up on the home network only")
    if calls_store.valid_ring_key(body.pub) is None:
        return _refused(400, "bad_key", "a ring key is 32 bytes of unpadded base64url (43 characters)")
    async with session_scope() as s:
        await _need_tables(s)
        who = await _device(request, s)
        if isinstance(who, JSONResponse):
            return who
        device_id, person_id = who
        await calls_store.register_ring_key(s, device_id, body.pub)
    log.info("calls: a phone registered its ring key")
    identity = server_identity.load_existing()
    return {"ok": True, "device_id": device_id, "claimed": person_id is not None,
            "fingerprint": identity.fingerprint if identity is not None else None}


@router.delete("/ring-key", dependencies=DEVICE)
async def drop_ring_key(request: Request) -> Any:
    """Turn calls off for this phone: its ring key goes, and with it any
    line it holds (the core's 30-second recheck)."""
    async with session_scope() as s:
        await _need_tables(s)
        found = await chat_access.device_for_key(s, chat_access.presented_device_key(request))
        dropped = found is not None and await calls_store.drop_ring_key(s, found[0])
    return {"ok": True, "dropped": bool(dropped)}


# ─── The caller's own choices ────────────────────────────────────────────


class MyCallsBody(BaseModel):
    rooms_can_ring: bool | None = None
    do_not_ring: Literal["hour", "morning", "until_off", "off"] | None = None


async def _me(s: Any, device_id: str, person_id: int) -> dict[str, Any]:
    prefs = await calls_store.get_prefs(s, person_id)
    phones = await calls_store.person_phones(s, person_id)
    name = (await s.execute(text("SELECT name FROM people WHERE id = :p"), {"p": person_id})).scalar_one_or_none()
    return {"person_id": person_id, "name": name, **calls_store.prefs_doc(prefs),
            "phones": phones, "this_device": device_id}


@router.get("/me", dependencies=READ)
async def read_mine(request: Request) -> Any:
    """This phone's person's ringing choices, and "Phones that ring for
    you": each phone they claimed and whether it can ring (whether it is
    connected right now is the core's, and not kept)."""
    async with session_scope() as s:
        await _need_tables(s)
        who = await _device(request, s)
        if isinstance(who, JSONResponse):
            return who
        device_id, person_id = who
        if person_id is None:
            return _refused(409, "not_claimed", "say \"this is me\" on this phone first")
        return await _me(s, device_id, person_id)


@router.put("/me", dependencies=DEVICE)
async def save_mine(body: MyCallsBody, request: Request) -> Any:
    """Change this phone's person's own choices: ``rooms_can_ring`` and
    ``do_not_ring`` (``hour``, ``morning``: until the house's quiet hours
    end, ``until_off``, or ``off``)."""
    async with session_scope() as s:
        await _need_tables(s)
        who = await _device(request, s)
        if isinstance(who, JSONResponse):
            return who
        device_id, person_id = who
        if person_id is None:
            return _refused(409, "not_claimed", "say \"this is me\" on this phone first")
        await calls_store.set_own_prefs(s, person_id, rooms_can_ring=body.rooms_can_ring, dnd=body.do_not_ring)
        return await _me(s, device_id, person_id)


# ─── Admins ──────────────────────────────────────────────────────────────


class PersonRingingBody(BaseModel):
    ringing_off: bool


@router.get("/people", dependencies=ADMIN_READ)
async def people(request: Request) -> Any:
    """Every person: their own choices, the admin's switch and how many of
    their phones can ring."""
    async with session_scope() as s:
        await _need_tables(s)
        return {"people": await calls_store.people_settings(s)}


@router.put("/people/{person_id}", dependencies=ADMIN)
async def set_person(person_id: int, body: PersonRingingBody) -> Any:
    """Turn ringing off (or back on) for one person, a young child say.
    Rooms then say "An admin has turned ringing off for <name>."."""
    async with session_scope() as s:
        await _need_tables(s)
        if not await calls_store.set_admin_off(s, person_id, body.ringing_off):
            return _refused(404, "person_not_found", f"person {person_id} not found")
        return {"people": await calls_store.people_settings(s)}


class RoomAskFirstBody(BaseModel):
    ask_first: bool


def _check_room(room_id: str) -> None:
    if not room_ids.is_room_id(room_id):
        raise HTTPException(status_code=422, detail="not a room id")


@router.get("/rooms/{room_id}", dependencies=READ)
async def read_room(room_id: str) -> Any:
    """The room's "Ask first for calls from away and in quiet hours"."""
    _check_room(room_id)
    async with session_scope() as s:
        await _need_tables(s)
        return {"room_id": room_id, "ask_first": await calls_store.asks_first(s, room_id)}


@router.put("/rooms/{room_id}", dependencies=ADMIN)
async def save_room(room_id: str, body: RoomAskFirstBody) -> Any:
    """Turn the room's "Ask first for calls from away and in quiet hours"
    on or off (off by default). On, a call into the room during its quiet
    hours rings first: "<caller> wants to drop in. Should I let them in?"."""
    _check_room(room_id)
    async with session_scope() as s:
        await _need_tables(s)
        # A setting never makes a room up (CORE-25).
        if not await RoomsRepository(s).ensure_known(room_id):
            raise HTTPException(status_code=404, detail=f"there is no room named {room_id!r}")
        await calls_store.set_asks_first(s, room_id, body.ask_first)
        return {"room_id": room_id, "ask_first": await calls_store.asks_first(s, room_id)}


# ─── The call log ────────────────────────────────────────────────────────


@router.get("/history", dependencies=READ)
async def history(
    request: Request,
    room: str | None = Query(None, max_length=64),
    limit: int = Query(50, ge=1, le=500),
    before_id: int | None = Query(None, ge=1),
) -> Any:
    """Newest first: who called whom, from which room, when and how it
    ended. Never audio. An admin reads every call; a household member (a
    keyed phone or browser claimed by a person) the calls they made or
    received. ``room`` narrows it to calls with that room on either end."""
    if room is not None:
        _check_room(room)
    async with session_scope() as s:
        await _need_tables(s)
        reader = await calls_store.history_reader(s, request)
        if reader is None:
            return _refused(403, "not_a_household_member",
                            "call history is for admins and household members; say \"this is me\" on this "
                            "phone first")
        tier, person_id = reader
        calls = await calls_store.read_history(s, person_id=person_id, room_id=room, limit=limit,
                                               before_id=before_id)
        return {"calls": calls, "scope": "all" if tier == "admin" else "mine"}
