"""Kids' room listen-in (1.6.0): who may listen, and the log. The ONE place
the rules live; both processes import it (the core's listen socket,
``domovoi/kids_listen.py``; the web's settings and log routes,
``web/backend/api/kids_rooms.py``). Design: design-notes KIDS-ROOM.md;
plain words: docs/SECURITY_PRIVACY.md, "Kids' room listen-in".

**Who may listen** to a kids' room (:func:`authorize`), decided by the
server from the request alone, never from anything the client says about
itself:

* the caller's device is proven by its **device key** (V086, the
  ``X-Domovoi-Device-Key`` header; :func:`domovoi.chat_access.device_for_key`).
  No key, a wrong key: refused (``device_key_missing``). ``phone_id``,
  ``X-Device-Id`` and the like are self-asserted and ignored;
* a **shared screen** is refused, even with an admin signed in on it;
* an **admin** is a live admin Bearer (a phone's day grant counts; the
  dashboard cookie does not) on a keyed device: allowed;
* otherwise the device's claim (``devices.owner_person_id``) must name one
  of the room's **parents** (``kids_room_parents``), who must not be
  marked a child, and the claim must be trusted (:data:`TRUSTED_CLAIM_SQL`):
  set by an admin or from before claim keys (``owner_claimed_at`` null),
  approved through a claim request, or made at or before the parent's
  ``devices_confirmed_at``. Anything else is ``not_allowed`` or
  ``parent_device_unconfirmed``.

**Who may read the log** (:func:`log_reader`): an admin (Bearer, or the
admin cookie on a read), or a household member: a keyed, non-shared device
claimed by a person who isn't marked a child. Only an admin clears it, and
clearing leaves a line of its own that clearing never removes (V102's
rules enforce that at the database too).

Nothing here touches audio. The log holds who, which room and when; never
what was heard.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import text

log = logging.getLogger(__name__)

#: A listen-in lasts this long, then ends unless renewed (owner decision).
LISTEN_LIMIT_SEC = 30 * 60
#: The phone hears ``listen_expiring`` this long before the end.
EXPIRY_WARNING_SEC = 60
#: How a room's device shows a listen-in (domovoi/kids_listen.py
#: listen_sign): its light, its screen, a laptop's tray icon, or nothing
#: but the chime. Never a refusal (owner, 2026-12-07).
LISTEN_SIGNS = ("light", "screen", "tray", "none")
#: At most one ``refused`` log line per (device, room) this often.
REFUSAL_LOG_EVERY_SEC = 60.0

#: Refusal codes the phone app branches on (docs/API_REFERENCE.md).
NOT_KIDS_ROOM = "not_kids_room"
DEVICE_KEY_MISSING = "device_key_missing"
SHARED_SCREEN = "shared_screen"
NOT_ALLOWED = "not_allowed"
PARENT_DEVICE_UNCONFIRMED = "parent_device_unconfirmed"

#: Why a listen-in ended, as the log stores it.
END_REASONS = ("ended", "time_limit", "not_allowed", "not_kids_room", "room_ended", "did_not_start",
               "failed")


#: A listen-in ended from outside (the dashboard or a phone's hang-up route)
#: is logged as ``ended_by:<who>`` (the column holds 40 characters).
ENDED_BY = "ended_by:"


def ended_by_reason(who: "Listener") -> str:
    """The log's end reason when someone other than the listening phone
    ends a listen-in: the person, else the device, else "an admin"."""
    name = (who.person_name or who.device_name or ("an admin" if who.admin else "a device")).strip()
    return (ENDED_BY + " ".join(name.split()))[:40]


@dataclass(frozen=True)
class KidsRoom:
    room_id: str
    name: str
    chime: bool


@dataclass(frozen=True)
class Listener:
    """Who is asking, as the server proved it. ``device_id`` None: no
    valid device key. ``admin``: a live admin Bearer."""

    device_id: str | None = None
    device_name: str | None = None
    shared_screen: bool = False
    person_id: int | None = None
    person_name: str | None = None
    person_is_child: bool = False
    admin: bool = False


_HAS_TABLES = False


async def has_tables(s: Any) -> bool:
    """Whether V102 is in (cached once true)."""
    global _HAS_TABLES
    if not _HAS_TABLES:
        row = (await s.execute(text("SELECT to_regclass('kids_listen_log') IS NOT NULL"))).scalar_one()
        _HAS_TABLES = bool(row)
    return _HAS_TABLES


# ─── Config reads ───────────────────────────────────────────────────────


async def get_kids_room(s: Any, room_id: str) -> KidsRoom | None:
    """The kids' room ``room_id``, or None when it isn't one."""
    if not room_id or not await has_tables(s):
        return None
    row = (
        await s.execute(
            text(
                "SELECT k.room_id, COALESCE(r.name, k.room_id), k.chime FROM kids_rooms k "
                "LEFT JOIN rooms r ON r.room_id = k.room_id WHERE k.room_id = :r"
            ),
            {"r": room_id},
        )
    ).first()
    return KidsRoom(str(row[0]), str(row[1]), bool(row[2])) if row is not None else None


async def is_kids_room(room_id: str | None) -> bool:
    """Whether ``room_id`` is a kids' room, in a session of its own. A
    database that can't answer counts as YES: an ordinary drop-in is
    refused rather than risk opening a child's room unchecked."""
    if not room_id:
        return False
    from domovoi.db.session import session_scope

    try:
        async with session_scope() as s:
            return await get_kids_room(s, room_id) is not None
    except Exception as e:  # noqa: BLE001 — fail closed
        log.warning("kids' room check for %r failed (%s); treating it as a kids' room", room_id,
                    type(e).__name__)
        return True


async def known_kids_room(room_id: str | None) -> bool:
    """Whether ``room_id`` is READ as a kids' room now. The other way round
    from :func:`is_kids_room`: a database that can't answer counts as NO,
    for the one caller to whom "yes" would grant something."""
    if not room_id:
        return False
    from domovoi.db.session import session_scope

    try:
        async with session_scope() as s:
            return await get_kids_room(s, room_id) is not None
    except Exception as e:  # noqa: BLE001
        log.warning("kids' room check for %r failed (%s)", room_id, type(e).__name__)
        return False


async def kids_room_name(room_id: str | None) -> str | None:
    """The kids' room's display name (Settings' name for it), or None when
    ``room_id`` isn't a kids' room. Fails closed like :func:`is_kids_room`:
    a database that can't answer gives the room id with spaces."""
    if not room_id:
        return None
    from domovoi.db.session import session_scope

    try:
        async with session_scope() as s:
            room = await get_kids_room(s, room_id)
    except Exception as e:  # noqa: BLE001 — fail closed
        log.warning("kids' room check for %r failed (%s); treating it as a kids' room", room_id,
                    type(e).__name__)
        return room_id.replace("_", " ").replace("-", " ")
    return room.name if room is not None else None


# ─── The check at the pairing point ─────────────────────────────────────

#: How long the check may take before it counts as refused.
PAIRING_CHECK_TIMEOUT_SEC = 5.0


async def pairing_refusal(side: Any, other: Any, *, voice_from: str | None = None) -> str | None:
    """Whether the kids'-room rules let these two be connected NOW: None,
    or a refusal code. Asked by ``StreamSession._begin_dropin`` right before
    it opens any microphone, whatever path asked for the call (voice,
    dashboard, phone, "yes", listen-in, call-a-person): a room can be marked
    a kids' room while the call is on its way.

    * a listen-in is the one call into a kids' room: its listener must
      still be allowed to listen to that room;
    * a room calling a person may call out of a kids' room, only to a phone
      confirmed there (``calls_store.ringable_phones``);
    * any other call reaches no kids' room, from either end. ``voice_from``
      is the one exception: a room that was already a kids' room when
      someone in it asked for the call by voice (a child may call out). A
      room marked only after the ask gets none.

    Fails closed: a check that can't run refuses."""
    try:
        return await asyncio.wait_for(
            _pairing_refusal(side, other, voice_from), PAIRING_CHECK_TIMEOUT_SEC)
    except Exception as e:  # noqa: BLE001 — can't check: no call
        log.warning("kids' room check before a call failed (%s); refused", type(e).__name__)
        return "kids_room"


async def _pairing_refusal(side: Any, other: Any, voice_from: str | None) -> str | None:
    from domovoi.models import is_phone_room

    for leg, room in ((side, other), (other, side)):
        if getattr(leg, "kids_listen", False) is True:
            from domovoi.db.session import session_scope

            if room.room_id != leg.room.room_id:
                return NOT_KIDS_ROOM
            async with session_scope() as s:
                _, code = await authorize(s, room.room_id, await leg.resolve_listener(s))
            return code
    for leg, room in ((side, other), (other, side)):
        call = getattr(leg, "call", None)
        if getattr(call, "person_id", None) is not None:
            if not await is_kids_room(room.room_id):
                return None
            from domovoi import calls_store
            from domovoi.db.session import session_scope

            async with session_scope() as s:
                phones = await calls_store.ringable_phones(s, call.person_id, kids_room_id=room.room_id)
            return None if call.answered_by in phones else "kids_room"
    for leg in (side, other):
        if getattr(leg, "satellite_id", None) is None and is_phone_room(leg.room_id):
            continue
        if leg.room_id == voice_from:
            continue
        if await is_kids_room(leg.room_id):
            return "kids_room"
    return None


# ─── Who is asking ──────────────────────────────────────────────────────


async def listener_from(conn: Any, s: Any) -> Listener:
    """The caller of ``conn`` (a Request or a WebSocket): its device from
    the device key it presents, that device's person, and whether it holds
    a live admin Bearer. The dashboard cookie is never an admin here: a
    listen-in is an action, not a page."""
    from domovoi import admin_auth, chat_access

    try:
        admin = await admin_auth.check_admin_request(conn, s) == "ok"
    except Exception:  # noqa: BLE001 — can't tell: not an admin
        admin = False
    found = await chat_access.device_for_key(s, chat_access.presented_device_key(conn))
    if found is None:
        return Listener(admin=admin)
    return await _listener_for_device(s, found[0], admin=admin)


async def _listener_for_device(s: Any, device_id: str, *, admin: bool) -> Listener:
    row = (
        await s.execute(
            text(
                "SELECT d.device_id, d.name, COALESCE(d.shared_screen, false), d.owner_person_id, "
                "p.name, COALESCE(p.is_child, false) FROM devices d "
                "LEFT JOIN people p ON p.id = d.owner_person_id WHERE d.device_id = :d"
            ),
            {"d": device_id},
        )
    ).first()
    if row is None:
        return Listener(admin=admin)
    return Listener(
        device_id=str(row[0]), device_name=row[1], shared_screen=bool(row[2]),
        person_id=int(row[3]) if row[3] is not None else None, person_name=row[4],
        person_is_child=bool(row[5]), admin=admin,
    )


#: A parent's device whose claim counts (see the module docstring): the
#: device row ``d`` joined to the parent row ``p``.
TRUSTED_CLAIM_SQL = (
    "(d.owner_claimed_at IS NULL OR d.owner_claimed_at <= p.devices_confirmed_at "
    " OR EXISTS (SELECT 1 FROM claim_requests c WHERE c.asker_device_id = d.device_id "
    "   AND c.person_id = d.owner_person_id AND c.kind IN ('claim', 'new_person') "
    "   AND c.status = 'collected' AND c.collected_at = d.owner_claimed_at))"
)


async def authorize(s: Any, room_id: str, who: Listener) -> tuple[KidsRoom | None, str | None]:
    """``(room, None)`` when ``who`` may listen to ``room_id`` now, else
    ``(room or None, refusal code)``. Read fresh every time (a start, a
    renew, every recheck), so a change in the settings takes effect on
    the next one."""
    room = await get_kids_room(s, room_id)
    if room is None:
        return None, NOT_KIDS_ROOM
    if who.device_id is None:
        return room, DEVICE_KEY_MISSING
    if who.shared_screen:
        return room, SHARED_SCREEN
    if who.admin:
        return room, None
    if who.person_id is None or who.person_is_child:
        return room, NOT_ALLOWED
    row = (
        await s.execute(
            text(
                f"SELECT {TRUSTED_CLAIM_SQL} FROM kids_room_parents p "
                "JOIN devices d ON d.owner_person_id = p.person_id "
                "JOIN people pp ON pp.id = p.person_id AND NOT COALESCE(pp.is_child, false) "
                "WHERE p.room_id = :r AND d.device_id = :d AND p.person_id = :p"
            ),
            {"r": room_id, "d": who.device_id, "p": who.person_id},
        )
    ).first()
    if row is None:
        return room, NOT_ALLOWED
    if not row[0]:
        return room, PARENT_DEVICE_UNCONFIRMED
    return room, None


async def listenable_rooms(s: Any, who: Listener) -> list[dict[str, Any]]:
    """The kids' rooms ``who`` may listen to now (the phone's list)."""
    if not await has_tables(s):
        return []
    ids = (await s.execute(text("SELECT room_id FROM kids_rooms ORDER BY room_id"))).scalars().all()
    out: list[dict[str, Any]] = []
    for rid in ids:
        room, code = await authorize(s, str(rid), who)
        if room is not None and code in (None, PARENT_DEVICE_UNCONFIRMED):
            out.append({"room_id": room.room_id, "name": room.name, "chime": room.chime,
                        "allowed": code is None, "code": code})
    return out


# ─── The log ────────────────────────────────────────────────────────────


def _clip(v: Any, n: int = 200) -> str | None:
    return None if v is None else str(v)[:n]


async def log_start(s: Any, room: KidsRoom, who: Listener, *, expires_at: datetime) -> int:
    """A session's log line, written BEFORE any audio flows: a listen-in
    the log can't record doesn't start."""
    return int((
        await s.execute(
            text(
                "INSERT INTO kids_listen_log (kind, room_id, room_name, person_id, person_name, "
                "device_id, device_name, as_admin, chime, expires_at) VALUES ('listen', :r, :rn, :p, :pn, "
                ":d, :dn, :a, :c, :x) RETURNING id"
            ),
            {"r": room.room_id, "rn": _clip(room.name), "p": who.person_id, "pn": _clip(who.person_name),
             "d": who.device_id, "dn": _clip(who.device_name), "a": who.admin, "c": room.chime,
             "x": expires_at},
        )
    ).scalar_one())


async def log_renew(s: Any, log_id: int, *, expires_at: datetime) -> None:
    await s.execute(
        text("UPDATE kids_listen_log SET renewals = renewals + 1, expires_at = :x "
             "WHERE id = :id AND ended_at IS NULL"),
        {"id": log_id, "x": expires_at},
    )


async def log_end(s: Any, log_id: int, reason: str) -> None:
    await s.execute(
        text("UPDATE kids_listen_log SET ended_at = now(), end_reason = :why "
             "WHERE id = :id AND ended_at IS NULL"),
        {"id": log_id, "why": reason if reason in END_REASONS or reason.startswith(ENDED_BY) else "failed"},
    )


async def log_turned_refused(s: Any, log_id: int, code: str) -> None:
    """A session's line whose listener was refused at the pairing, before
    any audio: the line becomes a ``refused`` one, with why."""
    await s.execute(
        text("UPDATE kids_listen_log SET kind = 'refused', ended_at = now(), end_reason = :why "
             "WHERE id = :id AND kind = 'listen' AND ended_at IS NULL"),
        {"id": log_id, "why": _clip(code, 40)},
    )


_REFUSALS_LOGGED: dict[tuple[str, str], float] = {}


async def log_refused(s: Any, room: KidsRoom, who: Listener, code: str) -> bool:
    """A refused attempt from a KEYED device (a keyless caller names
    nobody), at most once a minute per device and room. True when written."""
    import time

    if who.device_id is None:
        return False
    key = (who.device_id, room.room_id)
    now = time.monotonic()
    if now - _REFUSALS_LOGGED.get(key, -REFUSAL_LOG_EVERY_SEC) < REFUSAL_LOG_EVERY_SEC:
        return False
    _REFUSALS_LOGGED[key] = now
    if len(_REFUSALS_LOGGED) > 10_000:
        _REFUSALS_LOGGED.clear()
    await s.execute(
        text(
            "INSERT INTO kids_listen_log (kind, room_id, room_name, person_id, person_name, device_id, "
            "device_name, as_admin, chime, ended_at, end_reason) VALUES ('refused', :r, :rn, :p, :pn, :d, "
            ":dn, :a, :c, now(), :why)"
        ),
        {"r": room.room_id, "rn": _clip(room.name), "p": who.person_id, "pn": _clip(who.person_name),
         "d": who.device_id, "dn": _clip(who.device_name), "a": who.admin, "c": room.chime,
         "why": _clip(code, 40)},
    )
    return True


def reset_refusal_log_limit() -> None:
    """For tests."""
    _REFUSALS_LOGGED.clear()


async def log_reader(s: Any, request: Any) -> str | None:
    """``"admin"``, ``"member"`` or None: may this caller read the log?"""
    from domovoi import admin_auth, chat_access

    try:
        state = await admin_auth.check_admin_request(request, s)
    except Exception:  # noqa: BLE001
        state = "invalid"
    if state == "ok" or (state == "cookie-only" and getattr(request, "method", "GET") in ("GET", "HEAD")):
        return "admin"
    found = await chat_access.request_device(s, request)
    if found is None:
        return None
    who = await _listener_for_device(s, found[0], admin=False)
    if who.shared_screen or who.person_id is None or who.person_is_child:
        return None
    return "member"


def _iso(v: Any) -> str | None:
    if isinstance(v, datetime):
        return v.astimezone(timezone.utc).isoformat()
    return None


async def read_log(s: Any, *, limit: int = 200, before_id: int | None = None) -> list[dict[str, Any]]:
    """Newest first. Every line, whatever its kind."""
    rows = (
        await s.execute(
            text(
                "SELECT id, kind, room_id, room_name, person_name, device_name, as_admin, chime, "
                "started_at, expires_at, ended_at, end_reason, renewals, cleared_count "
                "FROM kids_listen_log WHERE (CAST(:b AS BIGINT) IS NULL OR id < :b) "
                "ORDER BY id DESC LIMIT :n"
            ),
            {"b": before_id, "n": max(1, min(int(limit), 500))},
        )
    ).mappings().all()
    return [
        {
            "id": int(r["id"]), "kind": r["kind"], "room_id": r["room_id"], "room_name": r["room_name"],
            "person_name": r["person_name"], "device_name": r["device_name"], "as_admin": bool(r["as_admin"]),
            "chime": r["chime"], "started_at": _iso(r["started_at"]), "expires_at": _iso(r["expires_at"]),
            "ended_at": _iso(r["ended_at"]), "end_reason": r["end_reason"], "renewals": int(r["renewals"]),
            "cleared_count": r["cleared_count"], "live": r["kind"] == "listen" and r["ended_at"] is None,
        }
        for r in rows
    ]


async def clear_log(s: Any, who: Listener) -> int:
    """An admin clears the log: every FINISHED listen and refusal line goes
    (a session still running stays), and a ``cleared`` line records who
    and how many. Returns how many went."""
    gone = (
        await s.execute(
            text("DELETE FROM kids_listen_log WHERE kind IN ('listen', 'refused') AND ended_at IS NOT NULL")
        )
    ).rowcount or 0
    await s.execute(
        text(
            "INSERT INTO kids_listen_log (kind, person_id, person_name, device_id, device_name, as_admin, "
            "ended_at, cleared_count) VALUES ('cleared', :p, :pn, :d, :dn, TRUE, now(), :n)"
        ),
        {"p": who.person_id, "pn": _clip(who.person_name), "d": who.device_id,
         "dn": _clip(who.device_name), "n": int(gone)},
    )
    return int(gone)


# ─── Settings (the web's admin routes) ──────────────────────────────────


async def read_settings(s: Any) -> dict[str, Any]:
    """Every kids' room with its parents and each parent's devices (with
    whether each may listen), and every person with their child marker."""
    if not await has_tables(s):
        return {"rooms": [], "people": []}
    rooms = (
        await s.execute(
            text("SELECT k.room_id, COALESCE(r.name, k.room_id), k.chime FROM kids_rooms k "
                 "LEFT JOIN rooms r ON r.room_id = k.room_id ORDER BY 2")
        )
    ).all()
    out_rooms: list[dict[str, Any]] = []
    for rid, name, chime in rooms:
        parents = (
            await s.execute(
                text("SELECT p.person_id, pp.name, p.added_at, p.devices_confirmed_at FROM kids_room_parents p "
                     "JOIN people pp ON pp.id = p.person_id WHERE p.room_id = :r ORDER BY pp.name"),
                {"r": rid},
            )
        ).all()
        plist = []
        for pid, pname, added, confirmed in parents:
            devs = (
                await s.execute(
                    text(
                        f"SELECT d.device_id, d.name, d.platform, d.device_key_hash IS NOT NULL, "
                        f"COALESCE(d.shared_screen, false), {TRUSTED_CLAIM_SQL} "
                        "FROM kids_room_parents p JOIN devices d ON d.owner_person_id = p.person_id "
                        "WHERE p.room_id = :r AND p.person_id = :p ORDER BY d.name"
                    ),
                    {"r": rid, "p": pid},
                )
            ).all()
            plist.append({
                "person_id": int(pid), "name": pname, "added_at": _iso(added),
                "devices_confirmed_at": _iso(confirmed),
                "devices": [
                    {"device_id": d[0], "name": d[1], "platform": d[2],
                     "can_listen": bool(d[3]) and not d[4] and bool(d[5]),
                     "why_not": None if (bool(d[3]) and not d[4] and bool(d[5]))
                     else "no_device_key" if not d[3] else SHARED_SCREEN if d[4] else PARENT_DEVICE_UNCONFIRMED}
                    for d in devs
                ],
            })
        out_rooms.append({"room_id": rid, "name": name, "chime": bool(chime), "parents": plist})
    people = (
        await s.execute(text("SELECT id, name, COALESCE(is_child, false) FROM people ORDER BY name"))
    ).all()
    return {
        "rooms": out_rooms,
        "people": [{"id": int(p[0]), "name": p[1], "is_child": bool(p[2])} for p in people],
        "limit_minutes": LISTEN_LIMIT_SEC // 60,
    }


class SettingsError(ValueError):
    def __init__(self, status: int, code: str, detail: str) -> None:
        super().__init__(detail)
        self.status, self.code, self.detail = status, code, detail


async def save_room(s: Any, room_id: str, *, enabled: bool, chime: bool, parents: list[int]) -> None:
    """Mark or unmark ``room_id``; set its chime and its parents. A parent
    already there keeps their ``devices_confirmed_at``; a new one gets now."""
    exists = (await s.execute(text("SELECT 1 FROM rooms WHERE room_id = :r FOR UPDATE"), {"r": room_id})).first()
    if exists is None:
        raise SettingsError(404, "room_not_found", f"room {room_id!r} not found")
    if not enabled:
        await s.execute(text("DELETE FROM kids_rooms WHERE room_id = :r"), {"r": room_id})
        return
    wanted = sorted({int(p) for p in parents})
    if wanted:
        found = (
            await s.execute(
                text("SELECT id, COALESCE(is_child, false), name FROM people WHERE id = ANY(:ids)"),
                {"ids": wanted},
            )
        ).all()
        if len(found) != len(wanted):
            raise SettingsError(404, "person_not_found", "a parent picked here no longer exists")
        children = [r[2] for r in found if r[1]]
        if children:
            raise SettingsError(409, "child_as_parent",
                                f"{children[0]} is marked as a child, so can't be a parent here")
    await s.execute(
        text("INSERT INTO kids_rooms (room_id, chime) VALUES (:r, :c) "
             "ON CONFLICT (room_id) DO UPDATE SET chime = EXCLUDED.chime, updated_at = now()"),
        {"r": room_id, "c": bool(chime)},
    )
    await s.execute(
        text("DELETE FROM kids_room_parents WHERE room_id = :r AND NOT (person_id = ANY(:ids))"),
        {"r": room_id, "ids": wanted},
    )
    for pid in wanted:
        await s.execute(
            text("INSERT INTO kids_room_parents (room_id, person_id) VALUES (:r, :p) "
                 "ON CONFLICT (room_id, person_id) DO NOTHING"),
            {"r": room_id, "p": pid},
        )


async def confirm_devices(s: Any, room_id: str, person_id: int) -> bool:
    """"Allow <name>'s devices": every device claimed by the parent up to
    now counts. False when they aren't a parent of that room."""
    result = await s.execute(
        text("UPDATE kids_room_parents SET devices_confirmed_at = now() WHERE room_id = :r AND person_id = :p"),
        {"r": room_id, "p": person_id},
    )
    return bool(result.rowcount)


async def set_child(s: Any, person_id: int, is_child: bool) -> bool:
    """Mark or unmark a person as a child. Marking removes them from every
    kids' room's parents. False when there is no such person."""
    result = await s.execute(
        text("UPDATE people SET is_child = :c WHERE id = :p"), {"p": person_id, "c": bool(is_child)},
    )
    if not result.rowcount:
        return False
    if is_child:
        await s.execute(text("DELETE FROM kids_room_parents WHERE person_id = :p"), {"p": person_id})
    return True


def expiry_from_now(now: datetime | None = None) -> datetime:
    return (now or datetime.now(timezone.utc)) + timedelta(seconds=LISTEN_LIMIT_SEC)
