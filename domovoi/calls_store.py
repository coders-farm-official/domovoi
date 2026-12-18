"""Calls (1.6.0, phase C1): the stored rules, read by both processes. The
core's ringing (``domovoi/calls.py``) and the web's settings and history
routes (``web/backend/api/calls.py``) both import this. Design:
design-notes 1.6.0/CALLS.md; plain words: docs/SECURITY_PRIVACY.md, "Calls".

What lives here:

* **the ring key** (V114 ``devices.ring_key_pub``): the Ed25519 public half
  a phone registers once, on the home network, with its device key
  (:func:`register_ring_key`). It counts only while it is no older than the
  device's key and newer than the household token's last change
  (:data:`RING_KEY_VALID_SQL`), so a device key reset or a new household
  token drops it without another write;
* **who can be rung** (:func:`ringable_phones`): every phone the person
  claimed that has a device key and a ring key and isn't a shared screen;
  for a call started in a kids' room, only the phones that pass the kids'
  room's confirmed-device rule (``kids_room.TRUSTED_CLAIM_SQL``, CALLS.md
  2.3 and Security's C2);
* **each person's choices** (``call_prefs``): "Rooms can ring me", "Don't
  ring me" and an admin's switch (:func:`ring_refusal`);
* **a room's "Ask first for calls from away and in quiet hours"**, off by
  default (:func:`asks_first_now`);
* **the call log** (``dropin_calls``): who, which room, when, how it ended.
  Never audio, never an address, a key or a token, and nothing about when
  a phone could be rung (that is the core's, in memory only).
"""

from __future__ import annotations

import base64
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import text

log = logging.getLogger(__name__)

#: A ring key: an Ed25519 public key, 32 bytes, unpadded base64url.
RING_KEY_BYTES = 32
RING_KEY_CHARS = 43

#: How a call ended, as ``dropin_calls.end_reason`` stores it.
OUTCOMES = (
    "ended",            # it was a call, and someone hung up
    "timed_out",        # two-way silence ended it
    "failed",           # a leg failed
    "no_answer",        # rang; nobody answered, or everyone declined (said the same)
    "busy",             # every phone that answered said it was on another call
    "unreachable",      # none of the person's phones was connected to the house
    "not_rung",         # "Rooms can ring me" off, "Don't ring me", or an admin's switch
    "no_confirmed_phone",  # from a kids' room: none of the person's phones is confirmed there
    "cancelled",        # the room hung up while it rang
    "not_connected",    # answered, but the phone never opened the call's audio
    "declined",         # a phone's call into a room: the room said no
    "caller_cancelled",  # a phone's call into a room: the phone hung up while the room was asked
    "calls_off",        # a phone's call into a room: calls (from away) were switched off while it was asked
)
#: What the log's ``status`` says for each outcome of a call that never opened.
_STATUS_FOR = {
    "no_answer": "missed", "busy": "missed", "unreachable": "missed", "not_connected": "missed",
    "not_rung": "refused", "no_confirmed_phone": "refused", "cancelled": "cancelled",
    "caller_cancelled": "cancelled", "calls_off": "cancelled",
}
KINDS = ("room_room", "phone_room", "room_person")

#: "Don't ring me" choices (the app's and the dashboard's).
DND_CHOICES = ("hour", "morning", "until_off", "off")
#: "Until morning" ends at the house's quiet hours' end, else this.
MORNING = "07:00"

#: A refusal before anything rings, as the room says it (CALLS.md 6.3).
NOT_RUNG_REASONS = ("ringing_off", "rooms_cant_ring", "do_not_ring")


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def unb64url(value: Any, size: int | None = None, *, max_len: int = 256) -> bytes | None:
    """Bytes from unpadded base64url (``size`` exact when given), or None
    for any other shape. Never raises."""
    if not isinstance(value, str) or not value or len(value) > max_len:
        return None
    try:
        raw = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
    except (ValueError, TypeError):
        return None
    if b64url(raw) != value:
        return None
    if size is not None and len(raw) != size:
        return None
    return raw


def valid_ring_key(value: Any) -> bytes | None:
    """The 32 raw bytes of a ring key as the phone sends it, or None."""
    raw = unb64url(value, RING_KEY_BYTES, max_len=RING_KEY_CHARS)
    if raw is None or raw == bytes(RING_KEY_BYTES):
        return None
    return raw


_HAS_TABLES = False


async def has_tables(s: Any) -> bool:
    """Whether V114 is in (cached once true)."""
    global _HAS_TABLES
    if not _HAS_TABLES:
        row = (await s.execute(text("SELECT to_regclass('call_prefs') IS NOT NULL"))).scalar_one()
        _HAS_TABLES = bool(row)
    return _HAS_TABLES


def reset_cache() -> None:
    """For tests."""
    global _HAS_TABLES
    _HAS_TABLES = False


# ─── The ring key ───────────────────────────────────────────────────────

#: A device row ``d`` whose ring key counts now: registered, not older than
#: the device's key, and newer than the household token's last change.
RING_KEY_VALID_SQL = (
    "(d.ring_key_pub IS NOT NULL AND d.ring_key_at IS NOT NULL "
    " AND d.ring_key_at >= COALESCE(d.device_key_at, '-infinity'::timestamptz) "
    " AND d.ring_key_at > COALESCE((SELECT t.rotated_at FROM household_device_tokens t WHERE t.id = 1), "
    "                              '-infinity'::timestamptz))"
)


async def register_ring_key(s: Any, device_id: str, pub: str) -> None:
    """Store (or replace) ``device_id``'s ring key. The caller proved the
    device with its key, on the home network."""
    await s.execute(
        text("UPDATE devices SET ring_key_pub = :k, ring_key_at = clock_timestamp() WHERE device_id = :d"),
        {"d": device_id, "k": pub},
    )


async def drop_ring_key(s: Any, device_id: str) -> bool:
    result = await s.execute(
        text("UPDATE devices SET ring_key_pub = NULL, ring_key_at = NULL WHERE device_id = :d "
             "AND ring_key_pub IS NOT NULL"),
        {"d": device_id},
    )
    return bool(result.rowcount)


@dataclass(frozen=True)
class CallDevice:
    """A phone as its device key proves it, for ringing."""

    device_id: str
    name: str | None
    shared_screen: bool
    person_id: int | None
    person_name: str | None
    ring_key: bytes | None


async def device_for_key(s: Any, key: str | None) -> CallDevice | None:
    """The device whose key ``key`` is, for the ringing sockets. Unlike
    ``chat_access.device_for_key`` this never stamps
    ``devices.device_key_used_at``: a line that waits for calls connects
    with nobody touching the phone, and a stamp would be a record of when
    the phone was at home (CALLS.md 5.5, limit 3)."""
    from domovoi import chat_access

    if not key or not await chat_access.has_device_keys(s) or not await has_tables(s):
        return None
    row = (
        await s.execute(
            text(
                "SELECT d.device_id, d.name, COALESCE(d.shared_screen, false), d.owner_person_id, p.name, "
                f"CASE WHEN {RING_KEY_VALID_SQL} THEN d.ring_key_pub END "
                "FROM devices d LEFT JOIN people p ON p.id = d.owner_person_id WHERE d.device_key_hash = :h"
            ),
            {"h": chat_access.device_key_hash(key)},
        )
    ).first()
    if row is None:
        return None
    return CallDevice(
        device_id=str(row[0]), name=row[1], shared_screen=bool(row[2]),
        person_id=int(row[3]) if row[3] is not None else None, person_name=row[4],
        ring_key=valid_ring_key(row[5]),
    )


def listen_refusal(device: CallDevice | None) -> str | None:
    """Why this device may not wait for calls, or None: it must be keyed
    (``device_key_missing``), not a shared screen (``shared_screen``),
    claimed by a person (``not_claimed``) and hold a ring key
    (``no_ring_key``)."""
    if device is None:
        return "device_key_missing"
    if device.shared_screen:
        return "shared_screen"
    if device.person_id is None:
        return "not_claimed"
    if device.ring_key is None:
        return "no_ring_key"
    return None


# ─── Who can be rung ────────────────────────────────────────────────────

#: A device row ``d`` that can ring at all: a ring key for the home line,
#: or a current away chat enrolment (its key still the device's) for the
#: away link (calls from away, domovoi/calls_away.py). Whether it is
#: reachable NOW is the core's, in memory.
CAN_RING_SQL = (
    f"({RING_KEY_VALID_SQL} OR EXISTS (SELECT 1 FROM away_phones ap WHERE ap.device_id = d.device_id "
    " AND ap.device_key_hash = d.device_key_hash))"
)


async def ringable_phones(s: Any, person_id: int, *, kids_room_id: str | None = None) -> list[str]:
    """The device ids that may ring for ``person_id`` (whether each is
    connected right now is the core's to say). From a kids' room, only the
    phones that pass that room's confirmed-device rule: the person must be
    one of its parents and the phone's claim trusted there."""
    if not await has_tables(s):
        return []
    if kids_room_id is None:
        rows = (
            await s.execute(
                text(
                    "SELECT d.device_id FROM devices d WHERE d.owner_person_id = :p "
                    "AND d.device_key_hash IS NOT NULL AND NOT COALESCE(d.shared_screen, false) "
                    f"AND {CAN_RING_SQL} ORDER BY d.device_id"
                ),
                {"p": person_id},
            )
        ).all()
        return [str(r[0]) for r in rows]
    from domovoi.kids_room import TRUSTED_CLAIM_SQL

    rows = (
        await s.execute(
            text(
                "SELECT d.device_id FROM kids_room_parents p "
                "JOIN devices d ON d.owner_person_id = p.person_id "
                # As kids_room.authorize: a parent later marked a child counts for nothing.
                "JOIN people pp ON pp.id = p.person_id AND NOT COALESCE(pp.is_child, false) "
                "WHERE p.room_id = :r AND p.person_id = :p "
                "AND d.device_key_hash IS NOT NULL AND NOT COALESCE(d.shared_screen, false) "
                f"AND {CAN_RING_SQL} AND {TRUSTED_CLAIM_SQL} ORDER BY d.device_id"
            ),
            {"r": kids_room_id, "p": person_id},
        )
    ).all()
    return [str(r[0]) for r in rows]


async def person_phones(s: Any, person_id: int) -> list[dict[str, Any]]:
    """"Phones that ring for you": every phone or browser the person
    claimed, and whether it can ring (a ring key) or why not."""
    if not await has_tables(s):
        return []
    rows = (
        await s.execute(
            text(
                "SELECT d.device_id, d.name, d.platform, d.device_key_hash IS NOT NULL, "
                f"COALESCE(d.shared_screen, false), {CAN_RING_SQL} "
                "FROM devices d WHERE d.owner_person_id = :p ORDER BY d.name, d.device_id"
            ),
            {"p": person_id},
        )
    ).all()
    out = []
    for dev, name, platform, keyed, shared, ring in rows:
        why = None if (keyed and not shared and ring) else (
            "no_device_key" if not keyed else "shared_screen" if shared else "calls_not_set_up")
        out.append({"device_id": dev, "name": name, "platform": platform, "can_ring": why is None,
                    "why_not": why})
    return out


# ─── Each person's choices ──────────────────────────────────────────────


@dataclass(frozen=True)
class Prefs:
    rooms_can_ring: bool = True
    dnd_until: datetime | None = None
    admin_off: bool = False


async def get_prefs(s: Any, person_id: int) -> Prefs:
    if not await has_tables(s):
        return Prefs()
    row = (
        await s.execute(
            text("SELECT rooms_can_ring, dnd_until, admin_off FROM call_prefs WHERE person_id = :p"),
            {"p": person_id},
        )
    ).first()
    if row is None:
        return Prefs()
    until = row[1]
    if isinstance(until, datetime) and until.tzinfo is None:
        until = until.replace(tzinfo=timezone.utc)
    return Prefs(bool(row[0]), until, bool(row[2]))


def dnd_active(prefs: Prefs, now: datetime | None = None) -> bool:
    until = prefs.dnd_until
    if until is None:
        return False
    return until > (now or datetime.now(timezone.utc))


def ring_refusal(prefs: Prefs, now: datetime | None = None) -> str | None:
    """Why the person can't be rung now, or None. The admin's switch first,
    then the person's own "Rooms can ring me", then "Don't ring me"."""
    if prefs.admin_off:
        return "ringing_off"
    if not prefs.rooms_can_ring:
        return "rooms_cant_ring"
    if dnd_active(prefs, now):
        return "do_not_ring"
    return None


def dnd_until_for(choice: str, now: datetime | None = None, settings: Any = None) -> datetime | None:
    """When "Don't ring me" for ``choice`` ends: an hour from now, the next
    morning (the house's quiet hours' end, else 07:00, in the house's
    time), until turned back on (``infinity``), or off (None)."""
    from domovoi import household_time, quiet_hours

    if choice == "off":
        return None
    utc_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    if choice == "hour":
        return utc_now + timedelta(hours=1)
    if choice == "until_off":
        return datetime.max.replace(tzinfo=timezone.utc)
    if choice == "morning":
        if settings is None:
            from domovoi.config import settings as live

            settings = live
        clock = quiet_hours.normalize_clock(getattr(settings, "quiet_hours_end", MORNING)) or MORNING
        hh, mm = (int(x) for x in clock.split(":"))
        local = household_time.to_local(utc_now)
        target = local.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if target <= local:
            target += timedelta(days=1)
        return target.astimezone(timezone.utc)
    raise ValueError(f"don't-ring choice must be one of {', '.join(DND_CHOICES)}")


def _db_until(value: datetime | None) -> Any:
    """``datetime.max`` stands for Postgres' ``infinity``."""
    if value is not None and value.year >= 9999:
        return "infinity"
    return value


async def set_own_prefs(s: Any, person_id: int, *, rooms_can_ring: bool | None = None,
                        dnd: str | None = None, now: datetime | None = None) -> Prefs:
    """The person's own choices (from their phone or their browser)."""
    current = await get_prefs(s, person_id)
    can = current.rooms_can_ring if rooms_can_ring is None else bool(rooms_can_ring)
    until = current.dnd_until if dnd is None else dnd_until_for(dnd, now)
    await s.execute(
        text(
            "INSERT INTO call_prefs (person_id, rooms_can_ring, dnd_until) VALUES (:p, :c, CAST(:u AS timestamptz)) "
            "ON CONFLICT (person_id) DO UPDATE SET rooms_can_ring = EXCLUDED.rooms_can_ring, "
            "dnd_until = EXCLUDED.dnd_until, updated_at = now()"
        ),
        {"p": person_id, "c": can, "u": _db_until(until)},
    )
    return await get_prefs(s, person_id)


async def set_admin_off(s: Any, person_id: int, off: bool) -> bool:
    """An admin turns ringing off (or back on) for a person. False when
    there is no such person."""
    exists = (await s.execute(text("SELECT 1 FROM people WHERE id = :p"), {"p": person_id})).first()
    if exists is None:
        return False
    await s.execute(
        text(
            "INSERT INTO call_prefs (person_id, admin_off) VALUES (:p, :o) "
            "ON CONFLICT (person_id) DO UPDATE SET admin_off = EXCLUDED.admin_off, updated_at = now()"
        ),
        {"p": person_id, "o": bool(off)},
    )
    return True


def _iso(v: Any) -> str | None:
    if isinstance(v, datetime):
        if v.year >= 9999:
            return None
        return v.astimezone(timezone.utc).isoformat()
    return None


def prefs_doc(prefs: Prefs, now: datetime | None = None) -> dict[str, Any]:
    """The choices as the app and the dashboard read them."""
    active = dnd_active(prefs, now)
    forever = active and prefs.dnd_until is not None and prefs.dnd_until.year >= 9999
    return {
        "rooms_can_ring": prefs.rooms_can_ring,
        "do_not_ring": active,
        "do_not_ring_until": _iso(prefs.dnd_until) if active else None,
        "do_not_ring_until_turned_off": forever,
        "ringing_off_by_admin": prefs.admin_off,
        "can_be_rung": ring_refusal(prefs, now) is None,
    }


async def people_settings(s: Any) -> list[dict[str, Any]]:
    """Every person, with their ringing choices and how many of their
    phones can ring (the admin's list)."""
    people = (await s.execute(text(
        "SELECT id, name, COALESCE(is_child, false) FROM people ORDER BY name"))).all()
    out = []
    for pid, name, child in people:
        prefs = await get_prefs(s, int(pid))
        phones = await person_phones(s, int(pid))
        out.append({"person_id": int(pid), "name": name, "is_child": bool(child), **prefs_doc(prefs),
                    "phones_that_can_ring": sum(1 for p in phones if p["can_ring"])})
    return out


# ─── A room as a phone shows it ─────────────────────────────────────────


async def room_label(s: Any, room_id: str) -> str:
    """The room's name from Settings → Rooms ("Kitchen"), for what a phone
    shows: the ring, a drop-in's ``dropin_ringing`` and ``dropin_start``.
    The id with spaces ("living room") when the room has no name of its own."""
    from domovoi.dropin_common import pretty_room

    name = (await s.execute(
        text("SELECT btrim(name) FROM rooms WHERE room_id = :r"), {"r": room_id})).scalar_one_or_none()
    if not name or name == room_id:
        return pretty_room(room_id)
    return str(name)[:80]


async def room_label_now(room_id: str) -> str:
    """:func:`room_label` in a session of its own; never fails."""
    from domovoi.db.session import session_scope
    from domovoi.dropin_common import pretty_room

    try:
        async with session_scope() as s:
            return await room_label(s, room_id)
    except Exception as e:  # noqa: BLE001 — the id with spaces
        log.debug("calls: room name for %r unreadable (%s)", room_id, type(e).__name__)
        return pretty_room(room_id)


# ─── A room's "Ask first" ───────────────────────────────────────────────


async def asks_first(s: Any, room_id: str) -> bool:
    if not room_id or not await has_tables(s):
        return False
    row = (await s.execute(text("SELECT calls_ask_first FROM rooms WHERE room_id = :r"), {"r": room_id})).first()
    return bool(row[0]) if row is not None else False


async def set_asks_first(s: Any, room_id: str, on: bool) -> None:
    await s.execute(
        text(
            "INSERT INTO rooms (room_id, name, calls_ask_first) VALUES (:r, :r, :o) "
            "ON CONFLICT (room_id) DO UPDATE SET calls_ask_first = EXCLUDED.calls_ask_first, updated_at = now()"
        ),
        {"r": room_id, "o": bool(on)},
    )


async def asks_first_now(room_id: str | None, *, away: bool = False, now: datetime | None = None,
                         scope: Any = None) -> bool:
    """Whether a call into ``room_id`` must ring the room first, whatever
    its accept mode: the room's "Ask first for calls from away and in quiet
    hours" is on, and the call is from away (a later phase) or the room is
    in its quiet hours. Off by default (owner, 2026-12-07).

    Fails CLOSED (owner, 2026-12-07): when the setting or the room's quiet
    hours can't be read, the call rings the room and asks first. A rare
    extra question is the cheap failure; a microphone opened unasked at
    night is not."""
    if not room_id:
        return False
    from domovoi import quiet_hours

    if scope is None:
        from domovoi.db.session import session_scope as scope
    try:
        async with scope() as s:
            on = await asks_first(s, room_id)
    except Exception as e:  # noqa: BLE001 — unreadable: ask first
        log.warning("calls: ask-first for %r unreadable (%s); asking first", room_id, type(e).__name__)
        return True
    if not on:
        return False
    if away:
        return True
    try:
        # strict: the room's own quiet hours unreadable is an error here,
        # never a quiet fallback to the house's hours (testing F-1).
        return bool(await quiet_hours.is_quiet(room_id, now=now, scope=scope, strict=True))
    except Exception as e:  # noqa: BLE001 — unreadable quiet hours: ask first
        log.warning("calls: quiet hours for %r unreadable (%s); asking first", room_id, type(e).__name__)
        return True


# ─── The call log ───────────────────────────────────────────────────────


async def log_person_call(s: Any, *, room_id: str, person_id: int, caller_person_id: int | None,
                          status: str = "ringing", end_reason: str | None = None) -> int:
    """A room → person call's log row: ``ringing`` while it rings, or at
    once finished (``status`` and ``end_reason``) when nothing rang."""
    finished = status != "ringing"
    return int((
        await s.execute(
            text(
                "INSERT INTO dropin_calls (initiator_room, target_room, status, kind, caller_person_id, "
                "callee_person_id, via, end_reason, ended_at, duration_sec) VALUES (:r, :t, :st, 'room_person', "
                ":cp, :p, NULL, :why, CASE WHEN CAST(:done AS BOOLEAN) THEN now() END, CASE WHEN CAST(:done AS BOOLEAN) THEN 0 END) RETURNING id"
            ),
            {"r": room_id, "t": f"person-{person_id}", "st": status, "cp": caller_person_id, "p": person_id,
             "why": end_reason, "done": finished},
        )
    ).scalar_one())


async def log_phone_call_unopened(s: Any, *, phone_room: str, target_room: str, caller_person_id: Any,
                                  caller_device_id: Any, status: str, end_reason: str, via: str = "lan") -> int:
    """A phone's call into a room that the room declined or never answered:
    one finished row, the phone as the caller. ``via``: ``lan`` at home,
    ``direct`` for a call from away (its link was up; Testing F-8)."""
    return int((
        await s.execute(
            text(
                "INSERT INTO dropin_calls (initiator_room, target_room, status, kind, caller_person_id, "
                "caller_device_id, via, end_reason, ended_at, duration_sec) VALUES (:i, :t, :st, 'phone_room', "
                ":cp, :cd, :via, :why, now(), 0) RETURNING id"
            ),
            {"i": phone_room, "t": target_room, "st": status, "cp": caller_person_id, "cd": caller_device_id,
             "why": end_reason, "via": via if via in ("lan", "direct") else "lan"},
        )
    ).scalar_one())


async def log_answered(s: Any, call_log_id: int, device_id: str, via: str = "lan") -> None:
    """``via``: ``direct`` when an away phone answered (whether or not its
    link then came up; Testing F-8)."""
    await s.execute(
        text("UPDATE dropin_calls SET answered_device_id = :d, answered_at = now(), status = 'active', via = :via "
             "WHERE id = :id AND ended_at IS NULL"),
        {"id": call_log_id, "d": device_id, "via": via if via in ("lan", "direct") else "lan"},
    )


async def log_direct(s: Any, call_log_id: int, future_proof: bool) -> None:
    """A call from away: its audio went over the direct link (and whether
    that link was Future-proof)."""
    await s.execute(
        text("UPDATE dropin_calls SET via = 'direct', future_proof = :fp WHERE id = :id"),
        {"id": call_log_id, "fp": bool(future_proof)},
    )


async def log_not_opened(s: Any, call_log_id: int, outcome: str) -> None:
    """A rung call that never opened: missed, refused or cancelled."""
    status = _STATUS_FOR.get(outcome, "missed")
    await s.execute(
        text("UPDATE dropin_calls SET status = :st, end_reason = :why, ended_at = now(), duration_sec = 0 "
             "WHERE id = :id AND ended_at IS NULL"),
        {"id": call_log_id, "st": status, "why": outcome if outcome in OUTCOMES else "failed"},
    )


async def close_open_calls(s: Any) -> int:
    """At the core's start: every call row still open is closed as
    ``failed``. No call survives a restart (the bridge lived in memory), so
    a row left open by a crash or a kill would otherwise read "live"
    forever. Returns how many were closed."""
    if not await has_tables(s):
        return 0
    result = await s.execute(
        text(
            "UPDATE dropin_calls SET status = 'failed', end_reason = 'failed', ended_at = now(), "
            "ended_by = COALESCE(ended_by, 'restart'), "
            "duration_sec = GREATEST(0, EXTRACT(EPOCH FROM (now() - COALESCE(answered_at, started_at)))::int) "
            "WHERE ended_at IS NULL"
        )
    )
    return int(result.rowcount or 0)


# ─── Who reads the log ──────────────────────────────────────────────────


async def history_reader(s: Any, request: Any) -> tuple[str, int | None] | None:
    """``("admin", None)``, ``("member", person_id)`` or None: an admin
    (Bearer, or the dashboard cookie on a read) reads every call; a
    household member (a keyed, non-shared device claimed by a person)
    reads the calls they made or received."""
    from domovoi import admin_auth, chat_access

    try:
        state = await admin_auth.check_admin_request(request, s)
    except Exception:  # noqa: BLE001
        state = "invalid"
    if state == "ok" or (state == "cookie-only" and getattr(request, "method", "GET") in ("GET", "HEAD")):
        return "admin", None
    found = await chat_access.request_device(s, request)
    if found is None or found[1]:
        return None
    owner = await chat_access.device_owner(s, found[0])
    if owner is None:
        return None
    return "member", int(owner)


async def read_history(s: Any, *, person_id: int | None = None, room_id: str | None = None,
                       limit: int = 100, before_id: int | None = None) -> list[dict[str, Any]]:
    """Newest first. ``person_id``: only calls that person made or
    received. ``room_id``: only calls with that room on either end."""
    rows = (
        await s.execute(
            text(
                "SELECT c.id, c.kind, c.initiator_room, c.target_room, c.status, c.started_at, c.answered_at, "
                "c.ended_at, c.duration_sec, c.end_reason, c.via, c.future_proof, c.caller_person_id, "
                "cp.name AS caller_name, c.callee_person_id, ep.name AS callee_name, c.caller_device_id, "
                "cd.name AS caller_device_name, c.answered_device_id, ad.name AS answered_device_name, "
                "cr.name AS initiator_room_name, tr.name AS target_room_name "
                "FROM dropin_calls c "
                "LEFT JOIN people cp ON cp.id = c.caller_person_id "
                "LEFT JOIN people ep ON ep.id = c.callee_person_id "
                "LEFT JOIN devices cd ON cd.device_id = c.caller_device_id "
                "LEFT JOIN devices ad ON ad.device_id = c.answered_device_id "
                "LEFT JOIN rooms cr ON cr.room_id = c.initiator_room "
                "LEFT JOIN rooms tr ON tr.room_id = c.target_room "
                "WHERE (CAST(:b AS BIGINT) IS NULL OR c.id < :b) "
                "AND (CAST(:p AS BIGINT) IS NULL OR c.caller_person_id = :p OR c.callee_person_id = :p) "
                "AND (CAST(:r AS TEXT) IS NULL OR c.initiator_room = :r OR c.target_room = :r) "
                "ORDER BY c.id DESC LIMIT :n"
            ),
            {"b": before_id, "p": person_id, "r": room_id, "n": max(1, min(int(limit), 500))},
        )
    ).mappings().all()
    out = []
    for r in rows:
        kind = r["kind"] or "room_room"
        if kind == "room_person":
            to = {"kind": "person", "person_id": r["callee_person_id"], "name": r["callee_name"]}
        elif str(r["target_room"]).startswith("phone-"):
            to = {"kind": "phone", "name": None}
        else:
            to = {"kind": "room", "room_id": r["target_room"], "name": r["target_room_name"]}
        if kind == "phone_room" or str(r["initiator_room"]).startswith("phone-"):
            frm = {"kind": "phone", "person_id": r["caller_person_id"], "name": r["caller_name"],
                   "device_name": r["caller_device_name"]}
        else:
            frm = {"kind": "room", "room_id": r["initiator_room"], "name": r["initiator_room_name"],
                   "person_id": r["caller_person_id"], "person_name": r["caller_name"]}
        out.append({
            "id": int(r["id"]), "kind": kind, "from": frm, "to": to,
            "answered_by": ({"device_name": r["answered_device_name"]} if r["answered_device_id"] else None),
            "status": r["status"], "outcome": r["end_reason"] or (r["status"] if r["ended_at"] else None),
            "via": r["via"], "future_proof": bool(r["future_proof"]),
            "started_at": _iso(r["started_at"]), "answered_at": _iso(r["answered_at"]),
            "ended_at": _iso(r["ended_at"]), "duration_sec": r["duration_sec"],
            "live": r["ended_at"] is None,
        })
    return out
