""""This phone has earlier chats under an old id. Move them to it" (1.5.0).

A phone or browser that started over under a new device id (a reinstall,
cleared storage, an app from before the recovery fix) leaves its private
chats with the old id: a chat is private to the device id its key resolved
to (domovoi/chat_access.py). The house never takes a new id as proof that
the old one's chats are abandoned, and nothing moves on its own. An ADMIN
can move them:

* ``GET /api/admin/devices/{device_id}/earlier``: the ids that look like an
  earlier life of this device (the same person, the same platform, not seen
  for two weeks, or an id that owns chats but has no device row at all),
  each with what would move;
* ``GET /api/admin/devices/move-preview``: the counts for one pair;
* ``POST /api/admin/devices/move``: re-point every device-owned row from
  the old id to the new one in one transaction, and write an audit line
  (``device_moves``, V090) the admins can read at ``GET
  /api/admin/device-moves``.

What moves: the chats it owns (``chat_threads.owner_device_id``), the
device stamp on its chat messages and draft versions, its photo deliveries
(``help_deliveries``), its listening history, and its podcast, audiobook
and video resume positions (a position the new id already has for the same
item and person stays as it is; the old one stays behind). What doesn't:
away chat keys and phone admin grants (bound to the old device key: the
phone enrols again), a phone's shared calendars (its own bridge key),
blocks an admin set on either id, and the old row itself, which stays.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import text

from domovoi import chat_access
from domovoi.admin_auth import require_admin_read, require_admin_security
from web.backend.api import devices as devices_api
from web.backend.db import session_scope

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/admin", tags=["devices"])

#: A device row not seen for this long looks like an earlier life.
STALE_DAYS = 14


@dataclass(frozen=True)
class _Move:
    """One kind of device-owned row: ``kind`` (the count's name), the table
    and its device column, and for a table with a unique key per device the
    other columns of that key (a row the new id already has stays put)."""

    kind: str
    table: str
    column: str
    key: tuple[str, ...] = ()
    person: bool = False


MOVES: tuple[_Move, ...] = (
    _Move("chats", "chat_threads", "owner_device_id"),
    _Move("chat_messages", "chat_messages", "device_id"),
    _Move("draft_versions", "chat_draft_versions", "device_id"),
    _Move("photo_deliveries", "help_deliveries", "device_id"),
    _Move("listens", "music_listens", "device_id"),
    _Move("playback_positions", "playback_positions", "device_id", ("item_type", "item_id"), person=True),
    _Move("video_positions", "video_positions", "device_id", ("library_id", "rel_path"), person=True),
)


async def _available(s: Any) -> list[_Move]:
    out = []
    for m in MOVES:
        if await chat_access._column_exists(s, m.table, m.column):
            out.append(m)
    return out


def _movable_where(m: _Move) -> str:
    """The rows of ``m`` that move: the old id's, less (for a keyed table)
    those the new id already has a row for."""
    base = f"t.{m.column} = :frm"
    if not m.key:
        return base
    same = " AND ".join(f"o.{c} = t.{c}" for c in m.key)
    if m.person:
        same += " AND o.person_id IS NOT DISTINCT FROM t.person_id"
    return f"{base} AND NOT EXISTS (SELECT 1 FROM {m.table} o WHERE o.{m.column} = :to AND {same})"


async def counts(s: Any, frm: str, to: str) -> dict[str, int]:
    """What a move from ``frm`` to ``to`` would carry, by kind."""
    out: dict[str, int] = {}
    for m in await _available(s):
        n = (await s.execute(
            text(f"SELECT COUNT(*) FROM {m.table} t WHERE {_movable_where(m)}"), {"frm": frm, "to": to},
        )).scalar_one()
        out[m.kind] = int(n)
    if "chats" in out and await chat_access.has_thread_person(s):
        # A private chat is its device's only while the device is the
        # person it was made under: the moved chats the new id won't show
        # until it is that person (say "this is me").
        # Not the ones that follow the person the new id is confirmed for
        # (V133): it lists those.
        followed = ""
        if await chat_access.has_follow_columns(s):
            followed = (
                " AND (t.follow_person_id IS NULL OR t.follow_person_id IS DISTINCT FROM "
                "(SELECT d.chats_person_id FROM devices d WHERE d.device_id = :to "
                f"AND {chat_access.CONFIRMED_SQL}))"
            )
        hidden = (await s.execute(
            text(
                "SELECT COUNT(*) FROM chat_threads t WHERE t.owner_device_id = :frm AND NOT t.shared "
                "AND t.owner_person_id IS DISTINCT FROM "
                f"(SELECT d.owner_person_id FROM devices d WHERE d.device_id = :to){followed}"
            ),
            {"frm": frm, "to": to},
        )).scalar_one()
        out["chats_hidden_on_target"] = int(hidden)
    return out


def _check_ids(frm: str, to: str) -> tuple[str, str]:
    a, b = devices_api._validate_id(frm), devices_api._validate_id(to)
    if a == b:
        raise HTTPException(status_code=400, detail="pick two different ids")
    return a, b


async def _target(s: Any, to: str, *, lock: bool = False) -> Any:
    flag = "COALESCE(shared_screen, false)" if await devices_api._has_shared_screen(s) else "FALSE"
    row = (await s.execute(
        text(f"SELECT device_id, name, {flag} FROM devices WHERE device_id = :d" + (" FOR UPDATE" if lock else "")),
        {"d": to},
    )).first()
    if row is None:
        raise HTTPException(status_code=404, detail=f"device {to!r} hasn't registered yet")
    if row[2]:
        # A shared screen is the household's: private chats moved there
        # would be shown to everyone at it.
        raise HTTPException(status_code=409, detail=(
            "this is a shared screen: chats moved here would be the household's. Move them to a "
            "personal phone or browser."
        ))
    return row


@router.get("/devices/{device_id}/earlier", dependencies=[Depends(require_admin_read)])
async def earlier_ids(device_id: str) -> list[dict[str, Any]]:
    """The ids that look like an earlier life of ``device_id`` and own
    chats: ``why`` lists ``same_person``, ``same_platform``,
    ``not_seen_recently`` (two weeks) and ``no_device_row`` (chats whose id
    never registered, from before 1.5.0). The admin decides; nothing is
    moved by this read."""
    ident = devices_api._validate_id(device_id)
    async with session_scope() as s:
        if not await chat_access.has_private_columns(s):
            return []
        cur = await _target(s, ident)
        # V086 (checked above) came long after V035's owner_person_id.
        me = (await s.execute(
            text("SELECT owner_person_id, platform FROM devices WHERE device_id = :d"), {"d": ident},
        )).first()
        rows = (await s.execute(
            text(
                "SELECT t.owner_device_id, COUNT(*), MAX(t.updated_at), d.device_id IS NOT NULL, d.name, "
                "d.platform, d.last_seen_at, d.owner_person_id "
                "FROM chat_threads t LEFT JOIN devices d ON d.device_id = t.owner_device_id "
                "WHERE t.owner_device_id IS NOT NULL AND t.owner_device_id <> :d "
                "GROUP BY t.owner_device_id, d.device_id, d.name, d.platform, d.last_seen_at, d.owner_person_id "
                "ORDER BY MAX(t.updated_at) DESC NULLS LAST LIMIT 200"
            ),
            {"d": ident},
        )).all()
        stale = (await s.execute(text(f"SELECT now() - interval '{STALE_DAYS} days'"))).scalar_one()
        out = []
        for r in rows:
            why = []
            if not r[3]:
                why.append("no_device_row")
            else:
                if me is not None and me[0] is not None and r[7] is not None and int(r[7]) == int(me[0]):
                    why.append("same_person")
                if me is not None and me[1] and r[5] and str(r[5]).lower() == str(me[1]).lower():
                    why.append("same_platform")
                if r[6] is None or r[6] < stale:
                    why.append("not_seen_recently")
            if not why:
                continue
            out.append({
                "device_id": r[0],
                "name": r[4],
                "platform": r[5],
                "last_seen_at": r[6].isoformat() if r[6] else None,
                "newest_chat_at": r[2].isoformat() if r[2] else None,
                "why": why,
                "counts": await counts(s, r[0], cur[0]),
            })
    return out


@router.get("/devices/move-preview", dependencies=[Depends(require_admin_read)])
async def move_preview(
    from_device_id: str = Query(..., min_length=3, max_length=64),
    to_device_id: str = Query(..., min_length=3, max_length=64),
) -> dict[str, Any]:
    """What a move would carry, by kind: shown to the admin before the
    confirm."""
    frm, to = _check_ids(from_device_id, to_device_id)
    async with session_scope() as s:
        await _target(s, to)
        return {"from_device_id": frm, "to_device_id": to, "counts": await counts(s, frm, to)}


class DeviceMove(BaseModel):
    from_device_id: str = Field(..., min_length=3, max_length=64)
    to_device_id: str = Field(..., min_length=3, max_length=64)


async def _has_audit(s: Any) -> bool:
    return bool((await s.execute(text("SELECT to_regclass('device_moves') IS NOT NULL"))).scalar())


@router.post(
    "/devices/move",
    # A live admin Bearer and no pre-setup grace (review of 3eaa34a6,
    # finding 3): it re-points private chats from one device to another.
    dependencies=[Depends(require_admin_security)],
)
async def move(body: DeviceMove, request: Request) -> dict[str, Any]:
    """Move everything device-owned from the old id to the new one, in one
    transaction, and write the audit line. The old row stays. ``{moved:
    {kind: count}, move: {id, from_device_id, to_device_id, from_name,
    to_name, moved_by, counts, moved_at}}``."""
    frm, to = _check_ids(body.from_device_id, body.to_device_id)
    async with session_scope() as s:
        if not await _has_audit(s):
            raise HTTPException(status_code=503, detail="this database has no device_moves table yet — run the migrations (V090)")
        target = await _target(s, to, lock=True)
        from_name = (await s.execute(
            text("SELECT name FROM devices WHERE device_id = :d FOR UPDATE"), {"d": frm},
        )).scalar_one_or_none()
        moved: dict[str, int] = {}
        for m in await _available(s):
            n = (await s.execute(
                text(f"UPDATE {m.table} t SET {m.column} = :to WHERE {_movable_where(m)}"),
                {"frm": frm, "to": to},
            )).rowcount
            moved[m.kind] = int(n or 0)
        # Who: the proven admin session (its label: the browser or phone it
        # was signed in on), never a self-named device id.
        from domovoi import admin_auth

        bearer = admin_auth.bearer_token(request)
        label = await admin_auth.session_label(s, admin_auth.token_sha256(bearer)) if bearer else None
        moved_by = f"an admin ({label})" if label else "an admin"
        row = (await s.execute(
            text(
                "INSERT INTO device_moves (from_device_id, to_device_id, from_name, to_name, moved_by, counts) "
                "VALUES (:f, :t, :fn, :tn, :by, CAST(:c AS JSONB)) "
                "RETURNING id, from_device_id, to_device_id, from_name, to_name, moved_by, counts, moved_at"
            ),
            {"f": frm, "t": to, "fn": from_name, "tn": target[1], "by": moved_by, "c": json.dumps(moved)},
        )).first()
    log.info("device move %s: %s -> %s by %s: %s", row[0], frm, to, moved_by, moved)
    return {"moved": moved, "move": _audit(row)}


def _audit(r: Any) -> dict[str, Any]:
    c = r[6]
    if isinstance(c, str):
        c = json.loads(c)
    return {
        "id": int(r[0]), "from_device_id": r[1], "to_device_id": r[2], "from_name": r[3], "to_name": r[4],
        "moved_by": r[5], "counts": c, "moved_at": r[7].isoformat() if r[7] else None,
    }


@router.get("/device-moves", dependencies=[Depends(require_admin_read)])
async def list_moves(limit: int = Query(50, ge=1, le=500)) -> list[dict[str, Any]]:
    """The moves admins made, newest first."""
    async with session_scope() as s:
        if not await _has_audit(s):
            return []
        rows = (await s.execute(
            text(
                "SELECT id, from_device_id, to_device_id, from_name, to_name, moved_by, counts, moved_at "
                "FROM device_moves ORDER BY moved_at DESC, id DESC LIMIT :n"
            ),
            {"n": limit},
        )).all()
    return [_audit(r) for r in rows]
