"""Claim approval: "This is me" on a second device (1.5.0).

design-notes CLAIM-APPROVAL.md is the contract the phone apps build on;
this module is the server side of it.

When a person is already linked to one phone or browser, a second device's
"This is me" (``PUT /api/devices/{id}/person``) is refused with ``403
{"code": "claimed_elsewhere", "approval": {"available"}}``. Instead of an
admin, it may then ASK the devices already linked to that person:

* the **asker** (``POST/GET/DELETE /api/devices/{device_id}/claim-requests``)
  is the new device itself, proven by its own DEVICE KEY (the
  ``X-Domovoi-Device-Key`` header, or the browser's HttpOnly cookie): a
  keyless or unproven caller, or a shared screen, gets the admin route
  instead;
* an **approver** (``GET /api/people/{id}/claim-requests``, ``POST
  /api/claim-requests/{id}/answer``) is a device linked to that person,
  proven by its device key, or an admin. The first answer wins (one
  conditional UPDATE); a "No" blocks that (person, device) pair for an
  hour;
* once approved, the asker's next read COLLECTS: the device is linked and
  its claim key minted through :func:`devices.apply_claim`, exactly as a
  normal claim does, and the key is in that one answer only.

**First device keys** (review round 7, R7-CHAT-1). The same requests, with
``kind: "device_key"``, confirm a keyless row's first device key when that
row already has a person or owns chats (devices._device_key refuses to mint
it from the household token alone). The asker can't prove itself by a key
it doesn't have, so it is handed the key at the ask: inactive (only its
hash is kept, on the request) until the person's keyed device or an admin
says yes, when it becomes the row's device key. Until then it proves the
asker on its own reads, and nothing else: chats, "my" surfaces and the rest
see a keyless caller. A row with no person (it owns chats only) is an
admin's to answer.

Realtime events (§4) carry ids only, never a name: the hub goes to every
household socket. Devices read the details with their proven GETs.

A request waits :data:`REQUEST_TTL_SEC` (5 minutes) for an answer, a
"Someone new" one until an admin answers or the asker cancels (at most
:data:`NEW_PERSON_TTL_SEC`, 7 days). Anyone who isn't
signed in as admin can read how many wait for an admin (``GET
/api/claim-requests/waiting``: a count, no names).

Expiry is lazy (every route first marks what ran out, in its own short
transaction, and tells the sockets) plus an hourly sweep in the web
process, which also drops finished blocks and month-old unanswered asks.
Approvals stay as history: People → the person → Devices shows "linked by
approval from <device> on <date>" (``GET /api/people/{id}/devices``).
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import re
import secrets
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import text

from domovoi import chat_access, house_id
from domovoi.admin_auth import (
    SlidingWindowLimiter,
    bearer_token,
    check_admin_request,
    request_source,
    require_admin_mutation,
    require_admin_read,
    require_device,
    require_device_read,
)
from web.backend.api import devices as devices_api
from web.backend.db import session_scope

log = logging.getLogger(__name__)

#: A request lives this long without an answer (§3).
REQUEST_TTL_SEC = 5 * 60
#: ... except "Someone new", which only an admin answers: it waits until an
#: admin answers or the asker cancels, with this cap so nothing waits
#: forever (owner, 2026-12-02: with 5 minutes the asker usually waited for
#: nothing). An approved one can be collected for as long, so a phone that
#: was off when the admin said yes still becomes the new person's. A claim
#: stays at 5 minutes (the person's own devices, usually in the same hand),
#: and so does a device key: while one ask waits under an id, nobody else
#: can ask under it, so a longer window would let whoever asked first under
#: a phone's id keep that phone from asking for longer.
NEW_PERSON_TTL_SEC = 7 * 24 * 3600
#: An approved claim can be collected for this long after the answer.
COLLECT_WINDOW_SEC = 10 * 60
#: At most RATE_MAX new requests per asking device in RATE_WINDOW_SEC.
RATE_WINDOW_SEC = 10 * 60
RATE_MAX = 3
#: "Someone new" asks waiting for an admin, house-wide, at most
#: (R8-MAIN151-3). They wait up to 7 days, and the per-device limit above
#: doesn't bound them: a script holding the household token can register
#: any number of fresh device ids, each with its own key and its own ask.
#: One over this is refused with "too many are waiting" until an admin
#: answers some or they run out.
NEW_PERSON_PENDING_MAX = 20
#: ... and per asking address: at most this many "Someone new" asks (the
#: self-add kind included) from one address in this window, whatever device
#: ids it uses. In memory: a restart forgets it, which only ever lets more
#: through, and the house-wide cap still holds.
NEW_PERSON_PER_SOURCE_MAX = 5
NEW_PERSON_SOURCE_WINDOW_SEC = 60 * 60
NEW_PERSON_SOURCE_LIMITER = SlidingWindowLimiter(NEW_PERSON_PER_SOURCE_MAX, NEW_PERSON_SOURCE_WINDOW_SEC)
#: The admin's list shows at most this many waiting asks (oldest first),
#: with ``total`` saying how many there are.
ADMIN_LIST_MAX = 100
#: A "No" blocks that (person, device) pair this long.
BLOCK_SEC = 60 * 60
#: Unanswered, refused and cancelled asks are deleted after this many days.
PRUNE_DAYS = 30
SWEEP_EVERY_SEC = 60 * 60

_ID_RE = re.compile(r"^cr_[0-9a-f]{24}\Z")

DEVICE = [Depends(require_device)]

asker_router = APIRouter(prefix="/api/devices", tags=["devices"])
people_router = APIRouter(prefix="/api/people", tags=["people"])
answer_router = APIRouter(prefix="/api/claim-requests", tags=["devices"])
admin_router = APIRouter(prefix="/api/admin", tags=["devices"])


# ─── Refusals: {"detail", "code"} ────────────────────────────────────────


class ClaimRefused(HTTPException):
    """A refusal the apps branch on: the JSON body ``{"detail", "code", ...}``
    (registered as an exception handler in web/backend/main.py)."""

    def __init__(self, status: int, body: dict[str, Any]) -> None:
        super().__init__(status_code=status, detail=body.get("detail"))
        self.body = body


def refusal_response(exc: ClaimRefused) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content=exc.body)


#: What a caller who can't prove itself, and isn't signed in as admin, can
#: do. People has no way to add another browser or a new person, so it isn't
#: named: signing in as admin on the browser itself and trying again works
#: (:func:`_admin_link`). An app doesn't send its admin sign-in with an ask,
#: so it is pointed at an admin confirming the phone instead.
_ADMIN_ROUTE_BROWSER = "An admin can do it: sign in as admin on this browser, then try again."
_ADMIN_ROUTE_APP = "Close and reopen the app and try again; if it still can't, an admin has to confirm this phone."
_ADMIN_ROUTE_ADMIN = (
    "You're signed in as admin, but this request didn't say it came from this phone or browser: "
    "reload the page and try again."
)


async def _admin_route(s: Any, ident: str) -> str:
    platform = (await s.execute(
        text("SELECT platform FROM devices WHERE device_id = :d"), {"d": ident},
    )).scalar_one_or_none()
    return _ADMIN_ROUTE_APP if str(platform or "").strip().lower() in ("android", "ios") else _ADMIN_ROUTE_BROWSER


def _needs_admin(detail: str) -> ClaimRefused:
    return ClaimRefused(403, {"detail": detail, "code": "claim_needs_admin"})


def _closed() -> ClaimRefused:
    return ClaimRefused(409, {
        "detail": "this request was already answered, cancelled, or ran out of time",
        "code": "claim_request_closed",
    })


def _not_needed(detail: str) -> ClaimRefused:
    return ClaimRefused(409, {"detail": detail, "code": "claim_not_needed"})


def _shared_screen() -> ClaimRefused:
    return ClaimRefused(409, {"detail": devices_api.SHARED_SCREEN_CLAIM_DETAIL, "code": "shared_screen"})


def _not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="claim request not found")


# ─── Small helpers ───────────────────────────────────────────────────────

_HAS_TABLES = False


async def has_tables(s: Any) -> bool:
    """Whether V090's tables are there (cached once they are)."""
    global _HAS_TABLES
    if not _HAS_TABLES:
        row = (await s.execute(text("SELECT to_regclass('claim_requests') IS NOT NULL"))).scalar()
        _HAS_TABLES = bool(row)
    return _HAS_TABLES


async def _require_tables(s: Any) -> None:
    if not await has_tables(s):
        raise HTTPException(
            status_code=503,
            detail="this database has no claim_requests table yet — run the migrations (V090)",
        )


def kind_label(platform: str | None) -> str:
    """The asking device's kind as the approval card says it."""
    return {
        "android": "Android phone",
        "ios": "iPhone",
        "browser": "browser",
    }.get((platform or "").strip().lower(), "phone or browser")


def request_ttl(kind: str) -> int:
    """How long a request of this kind waits for an answer (seconds)."""
    return NEW_PERSON_TTL_SEC if kind == "new_person" else REQUEST_TTL_SEC


#: The collect window as SQL over a claim_requests row (``:w`` and ``:nw``).
_COLLECT_SECS = (
    "make_interval(secs => CASE WHEN kind = 'new_person' THEN CAST(:nw AS DOUBLE PRECISION) "
    "ELSE CAST(:w AS DOUBLE PRECISION) END)"
)


def _new_id() -> str:
    return "cr_" + secrets.token_hex(12)


def _match_code() -> str:
    return f"{secrets.randbelow(10000):04d}"


def _iso(v: Any) -> Any:
    return v.isoformat() if hasattr(v, "isoformat") else v


def _seconds_left(v: Any) -> int | None:
    """Whole seconds until ``v``, never negative: the asker counts down from
    this, so a phone or browser with a wrong clock still shows the right
    time left."""
    if not hasattr(v, "tzinfo") or v.tzinfo is None:
        return None
    return max(0, int((v - datetime.now(timezone.utc)).total_seconds()))


async def _person_name(s: Any, person_id: int | None) -> str | None:
    if person_id is None:
        return None
    return (await s.execute(text("SELECT name FROM people WHERE id = :p"), {"p": person_id})).scalar_one_or_none()


async def _blocked(s: Any, person_id: int | None, device_id: str) -> bool:
    if person_id is None:
        return False
    row = (await s.execute(
        text("SELECT 1 FROM claim_blocks WHERE person_id = :p AND device_id = :d AND until > now()"),
        {"p": person_id, "d": device_id},
    )).first()
    return row is not None


async def _has_approver(s: Any, person_id: int | None, exclude: str) -> bool:
    """Whether some OTHER device linked to the person can say yes: it holds
    a device key and is not a shared screen."""
    if person_id is None or not await chat_access.has_device_keys(s):
        return False
    row = (await s.execute(
        text(
            "SELECT 1 FROM devices WHERE owner_person_id = :p AND device_id <> :d "
            "AND device_key_hash IS NOT NULL AND NOT COALESCE(shared_screen, false) LIMIT 1"
        ),
        {"p": person_id, "d": exclude},
    )).first()
    return row is not None


async def approval_available(s: Any, person_id: int, device_id: str, *, asker_proven: bool) -> bool:
    """``approval.available`` in the claim route's 403 (§2.1): this device
    proves itself by its device key, isn't blocked for the person, and one
    of the person's other devices can approve."""
    if not asker_proven or not await has_tables(s):
        return False
    if await _blocked(s, person_id, device_id):
        return False
    return await _has_approver(s, person_id, device_id)


async def first_key_needs_approval(s: Any, device_id: str, *, owner_person_id: int | None) -> str | None:
    """Why a keyless row's FIRST device key needs a yes (R7-CHAT-1):
    ``"person"`` (it has one), ``"chats"`` (it owns chats, migrated ones
    included), or None (a fresh id: minted at once)."""
    if owner_person_id is not None:
        return "person"
    if await _owns_chats(s, device_id):
        return "chats"
    return None


async def _owns_chats(s: Any, device_id: str) -> bool:
    if not await chat_access.has_private_columns(s):
        return False
    row = (await s.execute(
        text("SELECT 1 FROM chat_threads WHERE owner_device_id = :d LIMIT 1"), {"d": device_id},
    )).first()
    return row is not None


async def key_pending(
    s: Any, device_id: str, request: Request, reason: str, person_id: int | None,
) -> dict[str, Any]:
    """The registration answer's ``device_key_pending``: why (``"person"``
    or ``"chats"``: a first key that needs a yes; ``"lost"``: the row has a
    key this caller didn't present), whose, what it would keep, the ways to
    a key under the same id (``via``), whether the person's devices can say
    yes (admins always can), and the caller's own latest ask (only when it
    presents that ask's key)."""
    req: dict[str, Any] | None = None
    presented = chat_access.presented_device_key(request)
    if presented and await has_tables(s):
        row = (await s.execute(
            text(
                "SELECT id, CASE WHEN status = 'pending' AND expires_at <= now() THEN 'expired' "
                "ELSE status END, expires_at, match_code FROM claim_requests "
                "WHERE asker_device_id = :d AND kind = 'device_key' AND key_hash = :h "
                "AND status <> 'collected' ORDER BY created_at DESC LIMIT 1"
            ),
            {"d": device_id, "h": chat_access.device_key_hash(presented)},
        )).first()
        if row is not None:
            req = {"id": row[0], "status": row[1], "expires_at": _iso(row[2]),
                   "expires_in": _seconds_left(row[2]), "match_code": row[3]}
    # A lost key's replacement is an admin's alone (KEY_REPLACE_BY_OWN_DEVICES):
    # the person's devices aren't offered as a way to it.
    available = (reason != "lost" or KEY_REPLACE_BY_OWN_DEVICES) and await _has_approver(s, person_id, device_id)
    has_chats = await _owns_chats(s, device_id)
    via = (["approval"] if available else []) + ["admin"]
    if reason == "lost" and person_id is None and not has_chats:
        # Nothing hangs on this id: a new one loses nothing.
        via.append("new_id")
    return {
        "reason": reason,
        "person_id": person_id,
        "person_name": await _person_name(s, person_id),
        "has_chats": has_chats,
        "via": via,
        "approval": {"available": available},
        "request": req,
    }


# ─── Realtime (ids only) and lazy expiry ─────────────────────────────────


def _asked(person_id: int | None, request_id: str) -> tuple[str, dict[str, Any]]:
    return ("claim_request", {"person_id": person_id, "request_id": request_id})


def _answered(request_id: str, device_id: str) -> tuple[str, dict[str, Any]]:
    return ("claim_request_answered", {"request_id": request_id, "device_id": device_id})


async def _broadcast(broadcaster: Any, events: list[tuple[str, dict[str, Any]]]) -> None:
    if broadcaster is None:
        return
    for kind, payload in events:
        try:
            await broadcaster.broadcast(kind, payload)
        except Exception as e:  # noqa: BLE001 — a socket problem never fails the request
            log.debug("claim event %s not sent: %s", kind, e)


async def _send(request: Request, events: list[tuple[str, dict[str, Any]]]) -> None:
    await _broadcast(getattr(request.app.state, "broadcaster", None), events)


async def _expire(s: Any) -> list[tuple[str, dict[str, Any]]]:
    """Mark what ran out: a pending request past ``expires_at``, an approved
    claim nobody collected within :data:`COLLECT_WINDOW_SEC`."""
    rows = (await s.execute(
        text(
            "UPDATE claim_requests SET status = 'expired' "
            "WHERE (status = 'pending' AND expires_at <= now()) "
            f"   OR (status = 'approved' AND answered_at <= now() - {_COLLECT_SECS}) "
            "RETURNING id, person_id, asker_device_id"
        ),
        {"w": COLLECT_WINDOW_SEC, "nw": NEW_PERSON_TTL_SEC},
    )).all()
    events: list[tuple[str, dict[str, Any]]] = []
    for r in rows:
        events.append(_asked(r[1], r[0]))
        events.append(_answered(r[0], r[2]))
    return events


async def _expire_now(request: Request) -> None:
    """Lazy expiry in its own short transaction (so it never holds a
    request's row while the route takes a device's), then the events."""
    async with session_scope() as s:
        if not await has_tables(s):
            return
        events = await _expire(s)
    await _send(request, events)


# ─── The views ───────────────────────────────────────────────────────────

_COLUMNS = (
    "id, kind, person_id, asker_device_id, status, expires_at, created_at, answered_at, "
    "match_code, key_hash, asker_name, asker_kind, prior_key_hash, proposed_name, "
    # 14: the key it would replace was used in the last 24 hours (admins
    # only). Never used (NULL) counts as in use (round 7 final R7F-CLAIMS-2).
    "COALESCE((SELECT d.device_key_used_at > now() - interval '24 hours' FROM devices d "
    " WHERE d.device_id = claim_requests.asker_device_id), true) AS key_in_use, "
    # 15: why it closed ("too_many_wrong_codes")
    "closed_reason"
)


def _asker_view(r: Any) -> dict[str, Any]:
    """What the asker reads of its own request. A collected one reads as
    approved with ``collected: true``; one closed after five wrong typed
    codes reads ``status: "closed", closed_reason:
    "too_many_wrong_codes"``."""
    status = r[4]
    return {
        "id": r[0],
        "kind": r[1],
        "person_id": r[2],
        "status": "approved" if status == "collected" else status,
        "collected": status == "collected",
        "created_at": _iso(r[6]),
        "expires_at": _iso(r[5]),
        "expires_in": _seconds_left(r[5]),
        "answered_at": _iso(r[7]),
        "match_code": r[8],
        "proposed_name": r[13],
        "closed_reason": r[15],
    }


def _approver_view(r: Any) -> dict[str, Any]:
    """What an approver (or admin) reads. Every ``device_key`` request
    (a first key or a replacement): the approver types ``match_code`` from
    the asking device rather than reading it, so it is ``null`` here.
    ``replaces_key``: a yes signs out the device that uses this key now
    (the card says so); ``admin_only``: only an admin may say yes (every
    replacement while :data:`KEY_REPLACE_BY_OWN_DEVICES` is off; otherwise
    one whose key was used in the last 24 hours, or never)."""
    typed = r[1] == "device_key"
    replaces = typed and r[12] is not None
    return {
        "id": r[0],
        "kind": r[1],
        "person_id": r[2],
        "proposed_name": r[13],
        "asker_device_id": r[3],
        "asker_name": r[10],
        "asker_kind": r[11],
        "created_at": _iso(r[6]),
        "expires_at": _iso(r[5]),
        # Typed from the asking device for every device key, never shown.
        "match_code": None if typed else r[8],
        "replaces_key": replaces,
        "admin_only": bool(replaces and (not KEY_REPLACE_BY_OWN_DEVICES or r[14])),
    }


async def _load(s: Any, request_id: str, *, asker: str | None = None, lock: bool = False) -> Any:
    if not _ID_RE.match(request_id or ""):
        return None
    where = "id = :id" + (" AND asker_device_id = :d" if asker is not None else "")
    return (await s.execute(
        text(f"SELECT {_COLUMNS} FROM claim_requests WHERE {where}" + (" FOR UPDATE" if lock else "")),
        {"id": request_id, "d": asker},
    )).first()


# ─── The asker ───────────────────────────────────────────────────────────


class ClaimAsk(BaseModel):
    # The person to be linked to ("claim"); a "device_key" ask names none
    # (it is the row's own person, if any).
    person_id: int | None = Field(default=None, ge=1)
    kind: Literal["claim", "device_key", "new_person"] = "claim"
    # "new_person" ("Someone new"): the name typed.
    name: str | None = Field(default=None, max_length=200)


#: A person's name: what enrolment and the People page's rename take.
MAX_PERSON_NAME = 60
SELF_ADD_KEY = "people_self_add"


def clean_person_name(raw: str | None) -> str:
    """Whitespace collapsed; printable, 1-60 characters (422 otherwise)."""
    name = " ".join((raw or "").split())
    if not name or not name.isprintable() or len(name) > MAX_PERSON_NAME:
        raise HTTPException(status_code=422, detail=f"Give the person a name (up to {MAX_PERSON_NAME} characters).")
    return name


async def self_add_on(s: Any) -> bool:
    """People → "New people can add themselves" (off by default)."""
    try:
        async with s.begin_nested():
            v = (await s.execute(
                text("SELECT value ->> 'on' FROM household_settings WHERE key = :k"), {"k": SELF_ADD_KEY},
            )).scalar_one_or_none()
    except Exception:  # noqa: BLE001 — a database before V045: off
        return False
    return str(v).lower() == "true"


def _person_exists(found: list[tuple[int, str]]) -> ClaimRefused:
    first = found[0][1]
    return ClaimRefused(409, {
        "detail": f"There's already a {first}. Is that you?",
        "code": "person_exists",
        "people": [{"id": pid, "name": n} for pid, n in found],
    })


async def _rate_limited(s: Any, device_id: str) -> bool:
    n = (await s.execute(
        text(
            "SELECT COUNT(*) FROM claim_requests WHERE asker_device_id = :d "
            "AND created_at > now() - make_interval(secs => :w)"
        ),
        {"d": device_id, "w": RATE_WINDOW_SEC},
    )).scalar_one()
    return int(n) >= RATE_MAX


def _too_many() -> ClaimRefused:
    return ClaimRefused(429, {
        "detail": "too many asks from this phone or browser: wait 10 minutes and try again, or ask an admin",
        "code": "too_many_requests",
    })


def _too_many_from_here() -> ClaimRefused:
    return ClaimRefused(429, {
        "detail": ("too many asks to add someone new from this network address: "
                   "wait an hour and try again, or ask an admin"),
        "code": "too_many_from_here",
    })


def _too_many_waiting() -> ClaimRefused:
    return ClaimRefused(429, {
        "detail": "too many people are already waiting for an admin to add them: ask an admin to answer those first",
        "code": "too_many_waiting",
    })


async def _new_person_waiting(s: Any) -> int:
    """How many "Someone new" asks wait for an admin now, house-wide."""
    return int((await s.execute(
        text(
            "SELECT COUNT(*) FROM claim_requests WHERE kind = 'new_person' "
            "AND status = 'pending' AND expires_at > now()"
        ),
    )).scalar_one())


def _blocked_refusal(name: str) -> ClaimRefused:
    return ClaimRefused(403, {
        "detail": (
            f"{name}'s device said no, so this phone or browser can't ask again for an hour. "
            "An admin can clear the wait under Settings → Phones & browsers."
        ),
        "code": "claim_blocked",
    })


async def _insert(
    s: Any, *, kind: str, person_id: int | None, device_id: str, name: str, platform: str | None,
    key_hash: str | None, prior_key_hash: str | None = None, proposed_name: str | None = None,
) -> Any:
    return (await s.execute(
        text(
            "INSERT INTO claim_requests (id, kind, person_id, asker_device_id, asker_name, asker_kind, "
            "match_code, key_hash, prior_key_hash, proposed_name, expires_at) VALUES (:id, :k, :p, :d, :n, "
            ":ak, :mc, :h, :ph, :pn, now() + make_interval(secs => :ttl)) "
            "ON CONFLICT DO NOTHING "
            f"RETURNING {_COLUMNS}"
        ),
        {"id": _new_id(), "k": kind, "p": person_id, "d": device_id, "n": name, "ak": kind_label(platform),
         "mc": _match_code(), "h": key_hash, "ph": prior_key_hash, "pn": proposed_name,
         "ttl": request_ttl(kind)},
    )).first()


async def _pending(s: Any, device_id: str, kind: str, person_id: int | None) -> Any:
    return (await s.execute(
        text(
            f"SELECT {_COLUMNS} FROM claim_requests WHERE asker_device_id = :d AND kind = :k "
            "AND COALESCE(person_id, 0) = COALESCE(CAST(:p AS INT), 0) AND status = 'pending'"
        ),
        {"d": device_id, "k": kind, "p": person_id},
    )).first()


async def _ask_claim(
    s: Any, ident: str, person_id: int | None, request: Request,
) -> tuple[dict[str, Any], int, list[tuple[str, dict[str, Any]]]]:
    if person_id is None:
        raise HTTPException(status_code=422, detail="person_id is required")
    # No lock on the person here: the claim route locks the device, then
    # the person, and an ask takes the device's lock below.
    name = await _person_name(s, person_id)
    if name is None:
        raise HTTPException(status_code=404, detail=f"person {person_id} not found")
    me = await devices_api.caller_device_row(s, request)
    if me is None or me.device_id != ident or me.proof != "device_key":
        # A keyless device (from before 1.5.0) or one that doesn't present
        # its key can't prove it is the device asking: the admin route.
        raise _needs_admin(
            f"this phone or browser can't prove which it is yet, so it can't ask {name}'s devices. "
            + await _admin_route(s, ident)
        )
    dev = (await s.execute(
        text(
            "SELECT owner_person_id, name, platform, COALESCE(shared_screen, false) "
            "FROM devices WHERE device_id = :d FOR UPDATE"
        ),
        {"d": ident},
    )).first()
    if dev is None:
        raise HTTPException(status_code=404, detail=f"device {ident!r} hasn't registered yet")
    if dev[3]:
        raise _shared_screen()
    if dev[0] == person_id:
        raise _not_needed(f"this phone or browser is {name}'s already")
    if dev[0] is not None and not devices_api.proves_claim(me, request):
        # Switching away from its own person acts as that person: the same
        # proof a switch on the claim route needs.
        cur = await _person_name(s, int(dev[0])) or "that person"
        raise ClaimRefused(403, {
            "detail": devices_api.WRONG_KEY_DETAIL.format(name=cur), "code": "claim_key_required",
        })
    others = (await s.execute(
        text("SELECT COUNT(*) FROM devices WHERE owner_person_id = :p AND device_id <> :d"),
        {"p": person_id, "d": ident},
    )).scalar_one()
    if not others:
        raise _not_needed(f"no other phone or browser is {name}'s yet: say \"this is me\" instead")
    if await _blocked(s, person_id, ident):
        raise _blocked_refusal(name)
    existing = await _pending(s, ident, "claim", person_id)
    if existing is not None:
        return _asker_view(existing), 200, []
    if not await _has_approver(s, person_id, ident):
        raise _needs_admin(
            f"none of {name}'s phones or browsers can say yes to this one. " + await _admin_route(s, ident)
        )
    if await _rate_limited(s, ident):
        raise _too_many()
    row = await _insert(s, kind="claim", person_id=person_id, device_id=ident, name=dev[1],
                        platform=dev[2], key_hash=None)
    if row is None:  # a second ask raced this one in: answer the one that won
        existing = await _pending(s, ident, "claim", person_id)
        if existing is None:  # pragma: no cover — the conflict was that row
            raise _closed()
        return _asker_view(existing), 200, []
    log.info("claim request %s: device %s asks to be person %s's", row[0], ident, person_id)
    return _asker_view(row), 201, [_asked(person_id, row[0])]


async def _ask_device_key(
    s: Any, ident: str, request: Request,
) -> tuple[dict[str, Any], int, list[tuple[str, dict[str, Any]]], str | None]:
    if not await chat_access.has_device_keys(s):
        raise HTTPException(status_code=503, detail="this database has no device keys yet — run the migrations (V086)")
    dev = (await s.execute(
        text(
            "SELECT device_key_hash, owner_person_id, name, platform FROM devices "
            "WHERE device_id = :d FOR UPDATE"
        ),
        {"d": ident},
    )).first()
    if dev is None:
        raise HTTPException(status_code=404, detail=f"device {ident!r} hasn't registered yet")
    # It holds no key yet, so it can only name itself (the registration
    # cookie, X-Device-Id, X-Domovoi-Device-Id): the key handed out below
    # is what proves it from here on.
    if devices_api.caller_device(request) != ident:
        raise HTTPException(status_code=403, detail="only that phone or browser itself can ask to confirm it")
    presented = chat_access.presented_device_key(request)
    person_id = int(dev[1]) if dev[1] is not None else None
    prior: str | None = None
    if dev[0]:
        if chat_access.key_matches(dev[0], presented):
            raise _not_needed("this phone or browser has its device key already")
        # It lost the key the row holds: a yes replaces exactly that one.
        prior = dev[0]
    else:
        reason = await first_key_needs_approval(s, ident, owner_person_id=person_id)
        if reason is None:
            raise _not_needed("this phone or browser needs no yes: register again and it gets its key")
    existing = await _pending(s, ident, "device_key", person_id)
    if existing is not None:
        if chat_access.key_matches(existing[9], presented):
            return _asker_view(existing), 200, [], None
        # Another caller under this id asked first. The asker that holds
        # that request's key keeps it; a second one waits it out.
        raise ClaimRefused(409, {
            "detail": (
                "another ask to confirm this phone or browser is already waiting. Try again in 5 "
                "minutes, or ask an admin."
            ),
            "code": "claim_request_pending",
        })
    if await _blocked(s, person_id, ident):
        raise _blocked_refusal(await _person_name(s, person_id) or "that person")
    if await _rate_limited(s, ident):
        raise _too_many()
    key = secrets.token_urlsafe(32)
    row = await _insert(s, kind="device_key", person_id=person_id, device_id=ident, name=dev[2],
                        platform=dev[3], key_hash=chat_access.device_key_hash(key), prior_key_hash=prior)
    if row is None:  # pragma: no cover — a racing ask won; this caller holds no key for it
        raise _closed()
    log.info("claim request %s: device %s asks for its %s device key", row[0], ident,
             "replacement" if prior else "first")
    view = _asker_view(row)
    view["device_key"] = key
    events = [_asked(person_id, row[0])]
    if prior is not None:
        # The device that holds the key now hears of it (ids only): its app
        # says "someone asked to replace this device's key", and may say no.
        events.append(("device_key_replace_requested", {"device_id": ident, "request_id": row[0]}))
    return view, 201, events, key


async def _ask_new_person(
    s: Any, ident: str, raw_name: str | None, request: Request,
) -> tuple[dict[str, Any], int, list[tuple[str, dict[str, Any]]]]:
    """"Who's using this?" → "Someone new": an admin's yes adds a person by
    this name and the device becomes theirs (collected like a claim). With
    People → "New people can add themselves" on, both happen at once."""
    from domovoi.db.repositories import PeopleRepository

    name = clean_person_name(raw_name)
    me = await devices_api.caller_device_row(s, request)
    if me is None or me.device_id != ident or me.proof != "device_key":
        raise _needs_admin(
            "this phone or browser can't prove which it is yet, so it can't ask. " + await _admin_route(s, ident)
        )
    dev = (await s.execute(
        text(
            "SELECT owner_person_id, name, platform, COALESCE(shared_screen, false) "
            "FROM devices WHERE device_id = :d FOR UPDATE"
        ),
        {"d": ident},
    )).first()
    if dev is None:
        raise HTTPException(status_code=404, detail=f"device {ident!r} hasn't registered yet")
    if dev[3]:
        raise _shared_screen()
    if dev[0] is not None:
        cur = await _person_name(s, int(dev[0])) or "someone"
        raise _not_needed(f"this phone or browser is {cur}'s already")
    people = PeopleRepository(s)
    await people.lock_names()
    found = await people.find_by_name(name)
    if found:
        raise _person_exists(found)
    existing = await _pending(s, ident, "new_person", None)
    if existing is not None:
        if (existing[13] or "").lower() == name.lower():
            return _asker_view(existing), 200, []
        raise ClaimRefused(409, {
            "detail": f"this phone or browser is already waiting for a yes for {existing[13]}: cancel that first",
            "code": "claim_request_pending",
        })
    if await _rate_limited(s, ident):
        raise _too_many()
    # The per-address limit was taken in :func:`ask`, before any of this.
    if await self_add_on(s):
        # Self-add: the person now, and the device theirs, as a claim of an
        # unclaimed person would be.
        pid = await people.create(name=name)
        view = await _link_now(s, ident, pid, "new_person", name, dev[1], dev[2], by_admin=False)
        log.info("new person %s added by device %s itself (self-add is on)", pid, ident)
        return view, 201, [("device_owner_changed", {"device_id": ident, "owner_person_id": pid})]
    # House-wide (R8-MAIN151-3). Counted under the name lock above, which
    # every "Someone new" ask holds, so two asks can't both take the last place.
    if await _new_person_waiting(s) >= NEW_PERSON_PENDING_MAX:
        raise _too_many_waiting()
    row = await _insert(s, kind="new_person", person_id=None, device_id=ident, name=dev[1],
                        platform=dev[2], key_hash=None, proposed_name=name)
    if row is None:  # pragma: no cover — a racing ask won
        raise _closed()
    log.info("claim request %s: device %s asks to add someone new", row[0], ident)
    return _asker_view(row), 201, [_asked(None, row[0])]


async def _link_now(
    s: Any, ident: str, person_id: int, kind: str, proposed: str | None,
    device_name: str, platform: str | None, *, by_admin: bool,
) -> dict[str, Any]:
    """Make the device ``person_id``'s at once (no waiting request): the
    claim, its chats from while it was nobody's, the history row, and the
    asker's view with the claim key and the device row."""
    key = await devices_api.apply_claim(
        s, ident, person_id, devices_api.ClaimDecision(None, mint=True), live_admin=by_admin)
    await devices_api.adopt_ownerless_chats(s, ident, person_id)
    row = await record_link(s, ident, person_id, kind, proposed, device_name, platform, by_admin=by_admin)
    view = _asker_view(row)
    view["claim_key"] = key
    device = await devices_api._read_device(s, ident)
    if device is not None:
        out = devices_api._row_to_device(device)
        out.claim_key = key
        view["device"] = out.model_dump(mode="json")
    return view


async def record_link(
    s: Any, ident: str, person_id: int, kind: str, proposed: str | None,
    device_name: str, platform: str | None, *, by_admin: bool,
) -> Any:
    """The history row of a link made at once, or None before V090.
    ``collected_at`` is the claim's own time for an admin's link, which is
    what marks it as an approved one (kids_room.TRUSTED_CLAIM_SQL)."""
    if not await has_tables(s):
        return None
    return (await s.execute(
        text(
            "INSERT INTO claim_requests (id, kind, person_id, asker_device_id, asker_name, asker_kind, "
            "match_code, proposed_name, expires_at, status, answered_at, answered_by_admin, collected_at) "
            "VALUES (:id, :k, :p, :d, :n, :ak, :mc, :pn, now(), 'collected', now(), :adm, "
            "CASE WHEN :adm THEN now() END) "
            f"RETURNING {_COLUMNS}"
        ),
        {"id": _new_id(), "k": kind, "p": person_id, "d": ident, "n": device_name, "ak": kind_label(platform),
         "mc": _match_code(), "pn": proposed, "adm": by_admin},
    )).first()


async def cancel_pending(s: Any, ident: str, *, keys: bool = True) -> list[tuple[str, dict[str, Any]]]:
    """Close the device's open asks (an admin just settled whose it is): the
    waiting ones, so no card stays up, and the ones approved but not yet
    collected, which a later read would otherwise apply over the admin's
    choice. ``keys``: the ``device_key`` ones too. The caller holds the
    device row's lock, which :func:`_collect` takes first."""
    if not await has_tables(s):
        return []
    rows = (await s.execute(
        text(
            "UPDATE claim_requests SET status = 'cancelled' "
            "WHERE asker_device_id = :d AND status IN ('pending', 'approved') "
            "AND (CAST(:keys AS BOOLEAN) OR kind <> 'device_key') RETURNING id, person_id"
        ),
        {"d": ident, "keys": keys},
    )).all()
    return [_asked(r[1], r[0]) for r in rows]


async def _signed_in_admin(request: Request) -> bool:
    """A live admin Bearer (the security tier: never the cookie alone, never
    the grace before setup). Asked only when one is presented."""
    return bearer_token(request) is not None and await check_admin_request(request, activity=True) == "ok"


def _for_admin(e: ClaimRefused) -> ClaimRefused:
    """The same refusal as a signed-in admin reads it: never "ask an admin"
    or "sign in as admin" to the person who is one."""
    detail = str(e.body.get("detail") or "")
    code = e.body.get("code")
    if code == "claim_needs_admin":
        detail = "the house couldn't tell which phone or browser this is. " + _ADMIN_ROUTE_ADMIN
    elif code == "too_many_requests":
        detail = "too many asks from this phone or browser: wait 10 minutes and try again"
    elif code == "claim_blocked":
        detail = detail.split(" An admin can")[0] + (
            " You're signed in as admin: clear the wait under Settings → Phones & browsers, then try again."
        )
    elif code == "claim_request_pending" and "ask an admin" in detail:
        # Not "answer it": a yes needs the code the OTHER caller was shown.
        detail = "another ask to confirm this phone or browser is already waiting: try again in 5 minutes"
    elif code == "shared_screen":
        detail = devices_api.SHARED_SCREEN_ADMIN_DETAIL
    return ClaimRefused(e.status_code, {**e.body, "detail": detail})


async def _admin_link(
    s: Any, ident: str, body: ClaimAsk, request: Request,
) -> tuple[dict[str, Any], int, list[tuple[str, dict[str, Any]]], str | None] | None:
    """A signed-in admin asking, from the phone or browser itself, for it to
    be someone's ("add me", or a person): there is nobody else to ask, so it
    happens at once, as their yes on the card would. The fourth value is a
    device key to set as the browser's cookie, or None.

    None when the request doesn't come from ``ident`` itself (the caller's
    own id as everywhere, never one only the path names): the normal ask
    then answers it. A caller presenting ANOTHER device's key is that other
    device, so it is refused here."""
    me = await devices_api.caller_device_row(s, request)
    proven = me is not None and me.proof == "device_key"
    if proven and me.device_id != ident:
        return None
    if not proven and devices_api.caller_device(request) != ident:
        return None
    from domovoi.db.repositories import PeopleRepository

    name = clean_person_name(body.name) if body.kind == "new_person" else None
    dev = (await s.execute(
        text(
            "SELECT owner_person_id, name, platform, COALESCE(shared_screen, false) "
            "FROM devices WHERE device_id = :d FOR UPDATE"
        ),
        {"d": ident},
    )).first()
    if dev is None:
        raise HTTPException(status_code=404, detail=f"device {ident!r} hasn't registered yet")
    if dev[3]:
        raise _shared_screen()
    if dev[0] is not None:
        cur = await _person_name(s, int(dev[0])) or "someone"
        if body.kind == "claim" and int(dev[0]) != body.person_id:
            raise _not_needed(
                f"this phone or browser is {cur}'s: to change that, open the other person "
                "under People and press \"this is me\""
            )
        raise _not_needed(f"this phone or browser is {cur}'s already")
    people = PeopleRepository(s)
    if body.kind == "new_person":
        await people.lock_names()
        found = await people.find_by_name(name)
        if found:
            raise _person_exists(found)
        person_id = await people.create(name=name)
    else:
        if body.person_id is None:
            raise HTTPException(status_code=422, detail="person_id is required")
        person_id = body.person_id
        if (await s.execute(text("SELECT 1 FROM people WHERE id = :p FOR UPDATE"),
                            {"p": person_id})).first() is None:
            raise HTTPException(status_code=404, detail=f"person {person_id} not found")
    device_key = await devices_api.admin_browser_key(s, ident, request)
    cancelled = await cancel_pending(s, ident)
    view = await _link_now(s, ident, person_id, body.kind, name, dev[1], dev[2], by_admin=True)
    log.info("claim: an admin on device %s made it person %s's", ident, person_id)
    events = [("device_owner_changed", {"device_id": ident, "owner_person_id": person_id}), *cancelled]
    return view, 201, events, device_key


@asker_router.post(
    "/{device_id}/claim-requests", dependencies=DEVICE, status_code=201,
    responses={200: {"description": "a request for the same person is already waiting: that one"},
               403: {"description": '{"detail", "code"}: claim_needs_admin, claim_blocked, claim_key_required'},
               409: {"description": '{"detail", "code"}: claim_not_needed, shared_screen, claim_request_pending'},
               429: {"description": '{"detail", "code"}: too_many_requests (this device), too_many_from_here '
                                    '("Someone new" asks from this address), too_many_waiting ("Someone new" '
                                    'asks, house-wide)'}},
)
async def ask(device_id: str, body: ClaimAsk, request: Request, response: Response) -> dict[str, Any]:
    """Ask the person's devices (CLAIM-APPROVAL.md §2.2): ``{person_id}``
    for "be this person too"; ``{kind: "device_key"}`` to confirm this
    row's first device key (R7-CHAT-1), whose ``201`` carries
    ``device_key`` once (inactive until approved; a browser gets it as the
    HttpOnly cookie too)."""
    ident = devices_api._validate_id(device_id)
    # A signed-in admin adds themself at once (_admin_link), so none of the
    # limits on asks waiting for an admin apply to it.
    signed_in = await _signed_in_admin(request)
    admin = signed_in and body.kind != "device_key"
    # "Someone new", per asking address whatever device id it asks under
    # (R8-MAIN151-3): the place is taken BEFORE any database work, so a
    # burst from one address can't all pass the check before the first is
    # counted, and given back below unless an ask was made.
    source = request_source(request)
    stamp: float | None = None
    if body.kind == "new_person" and not admin:
        stamp = NEW_PERSON_SOURCE_LIMITER.reserve(source)
        if stamp is None:
            raise _too_many_from_here()
    made = False
    key: str | None = None
    try:
        await _expire_now(request)
        async with session_scope() as s:
            await _require_tables(s)
            try:
                linked = await _admin_link(s, ident, body, request) if admin else None
                if linked is not None:
                    view, status, events, key = linked
                elif body.kind == "device_key":
                    view, status, events, key = await _ask_device_key(s, ident, request)
                elif body.kind == "new_person":
                    view, status, events = await _ask_new_person(s, ident, body.name, request)
                else:
                    view, status, events = await _ask_claim(s, ident, body.person_id, request)
            except ClaimRefused as e:
                if not signed_in:
                    raise
                raise _for_admin(e) from None
        # Committed: a new ask (or a self-add) is made.
        made = status == 201
    finally:
        if stamp is not None and not made:
            NEW_PERSON_SOURCE_LIMITER.release(source, stamp)
    await _send(request, events)
    if key is not None:
        # The key cookie is named for this house.
        async with session_scope() as s:
            await house_id.get_or_create(s)
        devices_api._remember_device_key(response, key)
    response.status_code = status
    return view


def _asker_proven(r: Any, ident: str, me: Any, request: Request) -> bool:
    if r is None or r[3] != ident:
        return False
    if r[1] == "device_key":
        return chat_access.key_matches(r[9], chat_access.presented_device_key(request))
    return me is not None and me.device_id == ident and me.proof == "device_key"


async def _collect(s: Any, ident: str, request_id: str, me: Any, request: Request) -> dict[str, Any]:
    """The first read of an approved claim: link the device and mint its
    claim key through the claim route's own write (:func:`apply_claim`).
    Locks the device, then the person, then the request (the claim
    route's order), and checks again that the device is still there, not
    a shared screen, and the request still in its collect window."""
    dev = (await s.execute(
        text(
            "SELECT owner_person_id, COALESCE(shared_screen, false) FROM devices "
            "WHERE device_id = :d FOR UPDATE"
        ),
        {"d": ident},
    )).first()
    if dev is None:
        raise _not_found()
    r = await _load(s, request_id, asker=ident)
    if r is None:
        raise _not_found()
    person_id = int(r[2])
    if dev[1]:
        raise _shared_screen()
    if dev[0] is not None and int(dev[0]) != person_id and not devices_api.proves_claim(me, request):
        cur = await _person_name(s, int(dev[0])) or "that person"
        raise ClaimRefused(403, {
            "detail": devices_api.WRONG_KEY_DETAIL.format(name=cur), "code": "claim_key_required",
        })
    if (await s.execute(text("SELECT 1 FROM people WHERE id = :p FOR UPDATE"), {"p": person_id})).first() is None:
        raise _not_found()
    r = (await s.execute(
        text(
            f"SELECT {_COLUMNS} FROM claim_requests WHERE id = :id AND status = 'approved' "
            f"AND answered_at > now() - {_COLLECT_SECS} FOR UPDATE"
        ),
        {"id": request_id, "w": COLLECT_WINDOW_SEC, "nw": NEW_PERSON_TTL_SEC},
    )).first()
    if r is None:
        # Collected by a read just before this one, or out of its window.
        again = await _load(s, request_id, asker=ident)
        if again is None:
            raise _not_found()
        return _asker_view(again)
    # Who said yes decides whether the sign-in is confirmed for following
    # chats (V133), read now: an approver must still be confirmed.
    by = (await s.execute(
        text("SELECT answered_by_device_id, answered_by_admin FROM claim_requests WHERE id = :id"),
        {"id": request_id},
    )).first()
    key = await devices_api.apply_claim(
        s, ident, person_id, devices_api.ClaimDecision(None, mint=True),
        approver=by[0], live_admin=bool(by[1]))
    await s.execute(
        text("UPDATE claim_requests SET status = 'collected', collected_at = now() WHERE id = :id"),
        {"id": request_id},
    )
    before = int(dev[0]) if dev[0] is not None else None
    ended = await devices_api.end_admin_on_owner_change(s, ident, before, person_id, request, caller_is_device=True)
    device = await devices_api._read_device(s, ident)
    log.info("claim request %s: collected; device %s is person %s's", request_id, ident, person_id)
    view = _asker_view(r)
    view["status"], view["collected"] = "approved", True
    view["claim_key"] = key
    if device is not None:
        out = devices_api._row_to_device(device)
        out.claim_key = key
        if before is not None and before != person_id:
            out.refresh = "full"
        if ended:
            out.admin_ended = True
        view["device"] = out.model_dump(mode="json")
    return view


@asker_router.get("/{device_id}/claim-requests", dependencies=DEVICE)
async def list_own(device_id: str, request: Request) -> list[dict[str, Any]]:
    """The asker's own open ``claim`` and ``new_person`` asks, newest first:
    waiting, or approved and not yet collected. A "Someone new" ask can wait
    days, so a browser that reloaded (or a phone that restarted) picks its
    ask up again here, and reads (collects) or cancels it as before. Only
    the device itself, proven by its device key; anyone else gets ``[]``.
    A ``device_key`` ask is proven by the key it was handed and comes back
    on the registration's ``device_key_pending`` instead."""
    ident = devices_api._validate_id(device_id)
    await _expire_now(request)
    async with session_scope() as s:
        await _require_tables(s)
        me = await devices_api.caller_device_row(s, request)
        if me is None or me.device_id != ident or me.proof != "device_key":
            return []
        rows = (await s.execute(
            text(
                f"SELECT {_COLUMNS} FROM claim_requests WHERE asker_device_id = :d "
                "AND kind IN ('claim', 'new_person') AND status IN ('pending', 'approved') "
                "ORDER BY created_at DESC"
            ),
            {"d": ident},
        )).all()
    return [_asker_view(r) for r in rows]


@asker_router.get(
    "/{device_id}/claim-requests/{request_id}", dependencies=DEVICE,
    responses={404: {"description": "no such request, or the caller isn't its asker"}},
)
async def read_own(device_id: str, request_id: str, request: Request) -> dict[str, Any]:
    """The asker's own request (poll every 3 s while waiting, slower after
    the first minutes, §2.5). The
    first read after a yes collects: ``claim_key`` (and ``device``, the
    row as the claim route answers it) in that answer only; later reads
    say ``collected: true``. Only the asker reads it: its device key for a
    claim, the key it was handed for a ``device_key`` ask; anyone else
    gets 404."""
    ident = devices_api._validate_id(device_id)
    await _expire_now(request)
    async with session_scope() as s:
        await _require_tables(s)
        r = await _load(s, request_id, asker=ident)
        me = await devices_api.caller_device_row(s, request) if r is not None and r[1] != "device_key" else None
        if not _asker_proven(r, ident, me, request):
            raise _not_found()
        if r[1] in ("claim", "new_person") and r[4] == "approved":
            view = await _collect(s, ident, request_id, me, request)
            collected = "claim_key" in view
        else:
            return _asker_view(r)
    if collected:
        await devices_api.owner_changed_event(request, ident, view.get("person_id"))
    return view


@asker_router.delete("/{device_id}/claim-requests/{request_id}", dependencies=DEVICE)
async def cancel_own(device_id: str, request_id: str, request: Request) -> dict[str, Any]:
    """Cancel a waiting request (the approvers' cards go away). Cancelling
    one already cancelled answers it again; one answered or run out is
    ``409 claim_request_closed``."""
    ident = devices_api._validate_id(device_id)
    await _expire_now(request)
    events: list[tuple[str, dict[str, Any]]] = []
    async with session_scope() as s:
        await _require_tables(s)
        r = await _load(s, request_id, asker=ident)
        me = await devices_api.caller_device_row(s, request) if r is not None and r[1] != "device_key" else None
        if not _asker_proven(r, ident, me, request):
            raise _not_found()
        if r[4] == "pending":
            r = (await s.execute(
                text(
                    "UPDATE claim_requests SET status = 'cancelled' WHERE id = :id AND status = 'pending' "
                    f"RETURNING {_COLUMNS}"
                ),
                {"id": request_id},
            )).first()
            if r is None:
                raise _closed()
            events.append(_asked(r[2], r[0]))
        elif r[4] != "cancelled":
            raise _closed()
        view = _asker_view(r)
    await _send(request, events)
    return view


# ─── Approvers ───────────────────────────────────────────────────────────


async def _admin(request: Request, *, read: bool) -> bool:
    """A live admin Bearer, and on a read the dashboard cookie too (it
    renders state, never authorizes a change). Never the pre-setup grace:
    after a ``--reset-admin`` it would make the whole LAN an approver
    (review of 3eaa34a6, finding 2)."""
    state = await check_admin_request(request)
    return state == "ok" or (read and state == "cookie-only")


def _not_approver(name: str | None) -> ClaimRefused:
    who = f"{name}'s" if name else "that person's"
    return ClaimRefused(403, {
        "detail": f"only one of {who} own phones or browsers, or an admin, can see or answer this",
        "code": "claim_not_approver",
    })


def _is_approver(me: Any, person_id: int | None) -> bool:
    return (
        me is not None and person_id is not None and me.proof == "device_key"
        and me.owner_person_id is not None and int(me.owner_person_id) == int(person_id)
        and not me.shared_screen
    )


async def _require_person_reader(s: Any, request: Request, person_id: int) -> tuple[bool, Any]:
    if await _admin(request, read=True):
        return True, None
    me = await devices_api.caller_device_row(s, request)
    if not _is_approver(me, person_id):
        raise _not_approver(await _person_name(s, person_id))
    return False, me


@people_router.get(
    "/{person_id}/claim-requests", dependencies=[Depends(require_device_read)],
    responses={403: {"description": '{"detail", "code": "claim_not_approver"}'}},
)
async def list_for_person(person_id: int, request: Request) -> list[dict[str, Any]]:
    """The person's WAITING requests, for the approval card: a device
    linked to that person (proven by its device key) or an admin. Each
    names the asking device and its kind (§2.3)."""
    await _expire_now(request)
    async with session_scope() as s:
        await _require_tables(s)
        await _require_person_reader(s, request, person_id)
        rows = (await s.execute(
            text(
                f"SELECT {_COLUMNS} FROM claim_requests WHERE person_id = :p AND status = 'pending' "
                "AND expires_at > now() ORDER BY created_at"
            ),
            {"p": person_id},
        )).all()
    return [_approver_view(r) for r in rows]


#: Requests only an admin can say yes to: "Someone new", a device key for
#: a row with no person, and a key replacement (an admin's alone while
#: :data:`KEY_REPLACE_BY_OWN_DEVICES` is off). A claim, and a first key for
#: someone's row, ask that person's own devices first.
_FOR_ADMIN = (
    "(kind = 'new_person' OR (kind = 'device_key' AND (person_id IS NULL OR prior_key_hash IS NOT NULL)))"
)


@answer_router.get("/waiting", dependencies=[Depends(require_device_read)])
async def waiting_for_admin(request: Request) -> dict[str, Any]:
    """``{admin_waiting, latest_at}``: how many requests wait for an admin's
    yes, and when the newest was made (owner, 2026-12-02: a lapsed admin
    sign-in hid them). A count and a time, nothing else: no name, code,
    person or device, so every paired device may read it, for the "Someone
    is waiting for an admin to say yes · sign in" line and an admin
    phone's notification. The caller's own asks don't count: a device
    never approves itself."""
    me = devices_api.caller_device(request) or ""
    async with session_scope() as s:
        if not await has_tables(s):
            return {"admin_waiting": 0, "latest_at": None}
        row = (await s.execute(
            text(
                "SELECT COUNT(*), MAX(created_at) FROM claim_requests WHERE status = 'pending' "
                f"AND expires_at > now() AND {_FOR_ADMIN} AND asker_device_id <> :me"
            ),
            {"me": me},
        )).first()
    return {"admin_waiting": int(row[0] or 0), "latest_at": _iso(row[1])}


class ClaimAnswer(BaseModel):
    answer: Literal["yes", "no"]
    # A yes to any ``device_key`` request (a first key or a replacement):
    # the four digits the asking device shows, typed by the approver.
    code: str | None = Field(default=None, max_length=8)


#: A device key used this recently belongs to a device that is alive:
#: replacing it is an admin's (a live Bearer) to approve. A key never used
#: (``device_key_used_at`` NULL) counts as in use.
KEY_IN_USE_SEC = 24 * 3600

#: Whether one of the person's own keyed devices may approve replacing the
#: key of a device idle for :data:`KEY_IN_USE_SEC` (round 7 final
#: R7F-CLAIMS-2). Owner decision 2026-11-30: no, a key replacement is an
#: admin's (a live Bearer) to approve, always.
KEY_REPLACE_BY_OWN_DEVICES = False


def _key_in_use() -> ClaimRefused:
    return ClaimRefused(403, {
        "detail": (
            "the phone or browser that uses this key now was used in the last day, so only an admin "
            "(signed in) can replace its key"
            if KEY_REPLACE_BY_OWN_DEVICES else
            "only an admin (signed in) can replace a phone or browser's key"
        ),
        "code": "claim_needs_admin",
    })


#: Wrong typed codes a key-replacement request takes before it closes.
MAX_WRONG_CODES = 5


class _WrongCode(Exception):
    def __init__(self, asker: str, person_id: int | None) -> None:
        super().__init__("wrong code")
        self.asker = asker
        self.person_id = person_id


async def _wrong_code(request: Request, request_id: str, w: _WrongCode) -> JSONResponse:
    """Count a wrong typed code (its own transaction); the fifth closes the
    request (``status: "closed"``, ``closed_reason:
    "too_many_wrong_codes"``) and the asker hears of it."""
    async with session_scope() as s:
        row = (await s.execute(
            text(
                "UPDATE claim_requests SET wrong_codes = wrong_codes + 1, "
                "status = CASE WHEN wrong_codes + 1 >= :max THEN 'closed' ELSE status END, "
                "closed_reason = CASE WHEN wrong_codes + 1 >= :max THEN 'too_many_wrong_codes' "
                "ELSE closed_reason END "
                "WHERE id = :id AND status = 'pending' RETURNING status, wrong_codes"
            ),
            {"id": request_id, "max": MAX_WRONG_CODES},
        )).first()
    if row is not None and row[0] == "closed":
        log.info("claim request %s: closed after %d wrong codes", request_id, row[1])
        await _send(request, [_answered(request_id, w.asker), _asked(w.person_id, request_id)])
        return JSONResponse(status_code=409, content={
            "detail": "that was the fifth wrong code, so this request is closed: the asking device has to ask again",
            "code": "claim_request_closed",
        })
    left = MAX_WRONG_CODES - int(row[1]) if row is not None else 0
    return JSONResponse(status_code=403, content={
        "detail": (f"that code isn't right ({left} tries left): type the 4-digit code the asking phone "
                   "or browser shows"),
        "code": "claim_code_mismatch",
    })


@answer_router.post(
    "/{request_id}/answer", dependencies=DEVICE,
    responses={403: {"description": '{"detail", "code": "claim_not_approver" | "claim_code_mismatch" | '
                                    '"claim_needs_admin"}'},
               409: {"description": '{"detail", "code": "claim_request_closed"}: answered, cancelled, run out, '
                                    'or closed after 5 wrong codes; "claim_code_needed": an admin '
                                    'yes with no code from a browser that asked but can\'t be proven to be it'}},
)
async def answer(request_id: str, body: ClaimAnswer, request: Request) -> Any:
    """The route: :func:`_answer`, and a wrong typed code counted."""
    try:
        return await _answer(request_id, body, request)
    except _WrongCode as w:
        return await _wrong_code(request, request_id, w)


def _from_asking_browser(r: Any, request: Request) -> bool:
    """Whether this request comes from the very browser that made the waiting
    ``device_key`` ask ``r``: it presents, as its cookie, the new key that ask
    was handed, and the dashboard names itself by the asker's id (the header
    it puts on its own calls). Both are read from the request; nothing the
    body says counts. What protects the route from other pages is the admin
    Bearer the caller must also hold, not this header."""
    return (
        r[1] == "device_key"
        and devices_api.valid_device_id(request.headers.get("X-Domovoi-Device-Id")) == r[3]
        and chat_access.key_matches(r[9], devices_api._cookie_device_key(request))
    )


async def _take_back(request_id: str, request: Request) -> dict[str, Any] | None:
    """A "no" to a waiting ``device_key`` ask from the one who made it (the
    request presents the key that ask was handed): cancel it. None for any
    other caller or request, which :func:`_answer` then judges."""
    async with session_scope() as s:
        await _require_tables(s)
        r = await _load(s, request_id)
        if (r is None or r[1] != "device_key" or r[4] != "pending"
                or not chat_access.key_matches(r[9], chat_access.presented_device_key(request))):
            return None
        gone = (await s.execute(
            text("UPDATE claim_requests SET status = 'cancelled' WHERE id = :id "
                 "AND status = 'pending' AND expires_at > now() RETURNING person_id"),
            {"id": request_id},
        )).first()
        if gone is None:
            return None
        asker, person_id = r[3], gone[0]
    await _send(request, [_answered(request_id, asker), _asked(person_id, request_id)])
    return {"id": request_id, "status": "cancelled"}


async def _answer(request_id: str, body: ClaimAnswer, request: Request) -> Any:
    """Yes or no, from one of the person's devices (proven by its device
    key) or an admin. The first answer wins: one conditional UPDATE, so a
    second answer, or one after the request ran out, is ``409``. A "no"
    blocks that (person, device) pair for an hour. A yes to a
    ``device_key`` ask makes the key the asker holds the row's device key.

    A yes to any ``device_key`` request needs the asking device's code
    typed (``code``; round 7 final, owner decision 2026-11-30): a missing
    or wrong one is ``403 claim_code_mismatch``, and the fifth closes it.
    The one exception (owner decision 2026-12-31): a signed-in admin on the
    asking browser itself (:func:`_from_asking_browser`) needs no code.
    A request that REPLACES a device's key (``replaces_key``: the row has
    one; review of 3eaa34a6, finding 1) signs out whatever holds that key
    now, so only an admin may say yes to it (``403 claim_needs_admin``;
    :data:`KEY_REPLACE_BY_OWN_DEVICES`). The device holding the key now may
    say no to it.

    A "no" from whoever holds a ``device_key`` ask's OWN new key is the
    asker taking it back, not a refusal: it is cancelled (as
    :func:`cancel_own` does) and nothing is blocked, so a browser can't shut
    itself out for an hour by saying no to its own ask."""
    await _expire_now(request)
    if body.answer == "no":
        taken_back = await _take_back(request_id, request)
        if taken_back is not None:
            return taken_back
    events: list[tuple[str, dict[str, Any]]] = []
    async with session_scope() as s:
        await _require_tables(s)
        r = await _load(s, request_id)
        if r is None:
            raise _not_found()
        kind, person_id, asker = r[1], r[2], r[3]
        replaces = kind == "device_key" and r[12] is not None
        admin = await _admin(request, read=False)
        me = await devices_api.caller_device_row(s, request)
        # The device that holds the key the request would replace, proven by
        # it: it may refuse, never approve.
        holder = bool(not admin and replaces and me is not None and me.device_id == asker
                      and me.proof == "device_key")
        if holder:
            if body.answer != "no":
                raise _not_approver(await _person_name(s, person_id))
        elif not admin and (not _is_approver(me, person_id) or me.device_id == asker):
            raise _not_approver(await _person_name(s, person_id))
        # An admin's answer from one of the person's own devices is also that
        # device's yes (it decides whether chats follow onto the asker, V133).
        own_yes = _is_approver(me, person_id) and me.device_id != asker
        approver_id = me.device_id if (own_yes or not admin) else None
        # The device row first (the order every claim write takes), then
        # the request.
        dev = (await s.execute(
            text("SELECT COALESCE(device_key_used_at > now() - make_interval(secs => :w), true) "
                 "FROM devices WHERE device_id = :d FOR UPDATE"),
            {"d": asker, "w": KEY_IN_USE_SEC},
        )).first()
        yes = body.answer == "yes"
        # A replacement is an admin's to approve (checked before the code,
        # so a device that may not approve never spends the request's tries).
        if yes and replaces and not admin and (not KEY_REPLACE_BY_OWN_DEVICES or dev is None or dev[0]):
            raise _key_in_use()
        # A signed-in admin (a live Bearer) on the asking browser itself types
        # nothing: the code is on the screen they are pressing yes on (owner
        # decision 2026-12-31). Everyone else types it.
        own_browser = bool(yes and admin and _from_asking_browser(r, request))
        # An admin's press with no code from what is, or holds the key of, the
        # asking browser, without being proven to be it (its cookie was cleared
        # or replaced, or its device id changed): no code was typed, so none
        # was guessed. Said, and not counted against the request.
        if yes and admin and not own_browser and kind == "device_key" and body.code is None:
            holds_key = chat_access.key_matches(r[9], devices_api._cookie_device_key(request))
            if holds_key or devices_api.valid_device_id(request.headers.get("X-Domovoi-Device-Id")) == asker:
                if r[4] != "pending":
                    raise _closed()
                raise ClaimRefused(409, {
                    "detail": (
                        "the house can't tell this is the browser that asked: type the 4-digit code under "
                        "Settings → Household → Phones & browsers"
                        if holds_key else
                        "this browser no longer holds the key it asked with, so a yes can't bring it back: "
                        "wait 5 minutes, then press ask again"
                    ),
                    "code": "claim_code_needed",
                })
        if yes and kind == "device_key" and not own_browser and not hmac.compare_digest(
            (body.code or "").strip().encode(), str(r[8]).encode(),
        ):
            # Counted in a transaction of its own (this one rolls back).
            raise _WrongCode(asker, person_id)
        new_person: int | None = None
        if yes and kind == "new_person":
            # "Someone new": the person is added now (one name, one person:
            # under the names lock), and the asker collects the claim.
            from domovoi.db.repositories import PeopleRepository

            if r[4] != "pending":
                raise _closed()
            people = PeopleRepository(s)
            await people.lock_names()
            found = await people.find_by_name(r[13])
            if found:
                raise _person_exists(found)
            new_person = await people.create(name=r[13])
        won = (await s.execute(
            text(
                "UPDATE claim_requests SET status = :st, answered_by_device_id = :by, "
                "answered_by_name = (SELECT name FROM devices WHERE device_id = :by), "
                "answered_by_admin = :adm, answered_at = now(), "
                "person_id = COALESCE(CAST(:np AS INT), person_id) "
                "WHERE id = :id AND status = 'pending' AND expires_at > now() "
                "RETURNING key_hash, prior_key_hash"
            ),
            {"st": "approved" if yes else "denied", "by": approver_id, "adm": admin, "id": request_id,
             "np": new_person},
        )).first()
        if won is None:
            raise _closed()
        if new_person is not None:
            person_id = new_person
        closed = False
        if not yes and person_id is not None:
            await s.execute(
                text(
                    "INSERT INTO claim_blocks (person_id, device_id, until) "
                    "VALUES (:p, :d, now() + make_interval(secs => :b)) "
                    "ON CONFLICT (person_id, device_id) DO UPDATE SET until = EXCLUDED.until, created_at = now()"
                ),
                {"p": person_id, "d": asker, "b": BLOCK_SEC},
            )
        if yes and kind == "device_key":
            # The key the asker holds becomes the row's: a first key where
            # the row has none, or the replacement of exactly the key it
            # lost. A row whose key changed since the ask is left alone.
            # And only while the row is still the request's person's (or
            # still nobody's): an approval for Sam's phone never keys a row
            # that became someone else's meanwhile.
            placed = await devices_api.place_device_key(s, asker, won[0], won[1], r[2])
            new_status = "collected" if placed else "cancelled"
            closed = not placed
            await s.execute(
                text("UPDATE claim_requests SET status = :st, collected_at = CASE WHEN :ok THEN now() END "
                     "WHERE id = :id"),
                {"st": new_status, "ok": bool(placed), "id": request_id},
            )
        log.info("claim request %s (%s): %s by %s", request_id, kind, body.answer,
                 ("an admin on the asking browser, no code" if own_browser else "an admin") if admin
                 else f"device {approver_id}")
        events += [_answered(request_id, asker), _asked(person_id, request_id)]
    await _send(request, events)
    if closed:
        # The device's key, or whose it is, changed some other way
        # meanwhile: nothing to confirm.
        return JSONResponse(status_code=409, content={
            "detail": "this phone or browser's key or person changed since it asked: ask again",
            "code": "claim_request_closed",
        })
    return {"id": request_id, "status": "approved" if yes else "denied"}


# ─── Admins ──────────────────────────────────────────────────────────────


@admin_router.get("/claim-requests", dependencies=[Depends(require_admin_read)])
async def admin_list(request: Request) -> dict[str, Any]:
    """The waiting requests (``this_browser``: the one whose asker is proven
    to be this very caller), oldest first, at most :data:`ADMIN_LIST_MAX`
    of them (``total`` says how many wait; R8-MAIN151-3, and
    ``new_person_waiting`` how many of those are "Someone new" asks), and
    every block still running (§3)."""
    await _expire_now(request)
    async with session_scope() as s:
        await _require_tables(s)
        me = await devices_api.caller_device_row(s, request)
        rows = (await s.execute(
            text(
                f"SELECT {_COLUMNS}, (SELECT name FROM people p WHERE p.id = claim_requests.person_id) "
                "FROM claim_requests WHERE status = 'pending' AND expires_at > now() ORDER BY created_at "
                "LIMIT :lim"
            ),
            {"lim": ADMIN_LIST_MAX},
        )).all()
        total = len(rows)
        if total >= ADMIN_LIST_MAX:
            total = int((await s.execute(
                text("SELECT COUNT(*) FROM claim_requests WHERE status = 'pending' AND expires_at > now()"),
            )).scalar_one())
        # For "no to all" (its confirm names how many it would decline).
        new_waiting = await _new_person_waiting(s)
        blocks = (await s.execute(
            text(
                "SELECT b.person_id, p.name, b.device_id, d.name, b.until FROM claim_blocks b "
                "JOIN people p ON p.id = b.person_id LEFT JOIN devices d ON d.device_id = b.device_id "
                "WHERE b.until > now() ORDER BY b.until"
            ),
        )).all()
    return {
        "requests": [
            {**_approver_view(r), "person_name": r[16],
             # A key ask: only what would be let say yes without the code.
             "this_browser": (_from_asking_browser(r, request) if r[1] == "device_key"
                              else _asker_proven(r, r[3], me, request))}
            for r in rows
        ],
        "total": total,
        "new_person_waiting": new_waiting,
        "blocks": [
            {"person_id": b[0], "person_name": b[1], "device_id": b[2], "device_name": b[3], "until": _iso(b[4])}
            for b in blocks
        ],
    }


@admin_router.post(
    "/claim-requests/decline-new", dependencies=[Depends(require_admin_mutation)],
    responses={403: {"description": '{"detail", "code": "claim_needs_admin"}: not a live admin Bearer'}},
)
async def admin_decline_new(request: Request) -> dict[str, Any]:
    """An admin's "no to all": every waiting "Someone new" (``new_person``)
    ask is declined at once, ``{declined: N}``. The other kinds wait on.
    The single answer's tier: a live admin Bearer, never the pre-setup
    window. A "Someone new" no blocks nothing (it names no person), as a
    single one doesn't; each asker hears ``claim_request_answered``."""
    if not await _admin(request, read=False):
        raise _needs_admin("only an admin, signed in, can say no to every waiting ask")
    await _expire_now(request)
    async with session_scope() as s:
        await _require_tables(s)
        rows = (await s.execute(
            text(
                "UPDATE claim_requests SET status = 'denied', answered_by_device_id = NULL, "
                "answered_by_name = NULL, answered_by_admin = true, answered_at = now() "
                "WHERE kind = 'new_person' AND status = 'pending' AND expires_at > now() "
                "RETURNING id, asker_device_id"
            ),
        )).all()
    events: list[tuple[str, dict[str, Any]]] = []
    for rid, asker in rows:
        events += [_answered(rid, asker), _asked(None, rid)]
    await _send(request, events)
    log.info("an admin said no to all %d waiting \"Someone new\" asks", len(rows))
    return {"declined": len(rows)}


@admin_router.delete("/claim-blocks/{person_id}/{device_id}", dependencies=[Depends(require_admin_mutation)])
async def admin_clear_block(person_id: int, device_id: str) -> dict[str, Any]:
    """Lift a "No"'s one-hour wait for that device and person."""
    ident = devices_api._validate_id(device_id)
    async with session_scope() as s:
        await _require_tables(s)
        n = (await s.execute(
            text("DELETE FROM claim_blocks WHERE person_id = :p AND device_id = :d"), {"p": person_id, "d": ident},
        )).rowcount
    return {"cleared": bool(n)}


# ─── People → the person → Devices ───────────────────────────────────────


@people_router.get(
    "/{person_id}/devices", dependencies=[Depends(require_device_read)],
    responses={403: {"description": '{"detail", "code": "claim_not_approver"}'}},
)
async def person_devices(person_id: int, request: Request) -> list[dict[str, Any]]:
    """The phones and browsers linked to the person and how each was
    linked: ``linked_by`` ``"approval"`` (with who said yes and when),
    ``"this_is_me"`` (the device said it) or ``"admin"`` (an admin set it,
    or a claim from before keys). For the person's own proven devices and
    admins, the same readers as the approval list (§1, "the weakest
    case"): a surprise is visible there, and an admin can remove it."""
    async with session_scope() as s:
        if not await devices_api._has_claim_keys(s) or not await chat_access.has_device_keys(s):
            raise HTTPException(status_code=503, detail="this database needs the migrations (V051, V086)")
        _, me = await _require_person_reader(s, request, person_id)
        # The approval that linked it: a collected claim (or "someone new")
        # whose collection IS the device's current claim (the same now()).
        approval = (
            "LEFT JOIN LATERAL (SELECT c.id, c.answered_by_name, c.answered_by_admin, c.answered_at "
            " FROM claim_requests c WHERE c.asker_device_id = d.device_id "
            " AND c.person_id = d.owner_person_id AND c.kind IN ('claim', 'new_person') "
            " AND c.status = 'collected' AND c.collected_at = d.owner_claimed_at "
            " ORDER BY c.collected_at DESC LIMIT 1) a ON TRUE"
        ) if await has_tables(s) else (
            "LEFT JOIN LATERAL (SELECT NULL::text AS id, NULL::text AS answered_by_name, "
            "FALSE AS answered_by_admin, NULL::timestamptz AS answered_at) a ON TRUE"
        )
        follows = (f"COALESCE({chat_access.CONFIRMED_SQL}, false)"
                   if await chat_access.has_follow_columns(s) else "FALSE")
        rows = (await s.execute(
            text(
                "SELECT d.device_id, d.name, d.platform, d.last_seen_at, d.owner_claimed_at, "
                "d.device_key_hash IS NOT NULL, a.id, a.answered_by_name, a.answered_by_admin, a.answered_at, "
                f"{follows} "
                f"FROM devices d {approval} WHERE d.owner_person_id = :p ORDER BY d.last_seen_at DESC"
            ),
            {"p": person_id},
        )).all()
    out = []
    for r in rows:
        approved = r[6] is not None
        linked_by = "approval" if approved else ("this_is_me" if r[4] is not None else "admin")
        out.append({
            "device_id": r[0], "name": r[1], "platform": r[2], "kind": kind_label(r[2]),
            "last_seen_at": _iso(r[3]), "linked_at": _iso(r[4]), "linked_by": linked_by,
            "approved_by_name": r[7] if approved else None,
            "approved_by_admin": bool(r[8]) if approved else False,
            "approved_at": _iso(r[9]) if approved else None,
            "has_device_key": bool(r[5]),
            "chats_follow": bool(r[10]),
            "this_device": bool(me is not None and me.device_id == r[0]),
        })
    return out


# ─── People → "New people can add themselves" ────────────────────────────


class SelfAdd(BaseModel):
    on: bool


@people_router.get("/self-add", dependencies=[Depends(require_device_read)])
async def get_self_add() -> dict[str, Any]:
    """Whether "Someone new" adds the person at once (``on``) or waits for an
    admin's yes (the default)."""
    async with session_scope() as s:
        return {"on": await self_add_on(s)}


@people_router.put("/self-add", dependencies=[Depends(require_admin_mutation)])
async def put_self_add(body: SelfAdd) -> dict[str, Any]:
    """Turn "New people can add themselves" on or off (admin)."""
    async with session_scope() as s:
        await s.execute(
            text(
                "INSERT INTO household_settings (key, value, updated_at) "
                "VALUES (:k, CAST(:v AS JSONB), now()) "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()"
            ),
            {"k": SELF_ADD_KEY, "v": '{"on": true}' if body.on else '{"on": false}'},
        )
    return {"on": body.on}


# ─── The hourly sweep ────────────────────────────────────────────────────

_sweeper: asyncio.Task | None = None


async def sweep_once(broadcaster: Any = None) -> int:
    """Expire what ran out, drop finished blocks and month-old asks that
    were never approved. Returns how many requests expired."""
    async with session_scope() as s:
        if not await has_tables(s):
            return 0
        events = await _expire(s)
        await s.execute(text("DELETE FROM claim_blocks WHERE until <= now()"))
        await s.execute(
            text(
                "DELETE FROM claim_requests WHERE status IN ('expired', 'denied', 'cancelled', 'closed') "
                "AND created_at < now() - make_interval(days => :d)"
            ),
            {"d": PRUNE_DAYS},
        )
    await _broadcast(broadcaster, events)
    return len(events) // 2


#: The first sweep waits this long after start. Every route expires lazily,
#: so nothing needs a sweep at startup; and an app that stops in the
#: middle of one (a test's app, 2026-12-03) left its transaction open,
#: holding claim_requests' locks, so the next test's TRUNCATE waited on it.
SWEEP_FIRST_DELAY_SEC = 60


async def _sweep_forever(broadcaster: Any) -> None:
    await asyncio.sleep(SWEEP_FIRST_DELAY_SEC)
    while True:
        try:
            await sweep_once(broadcaster)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 — a sweep that failed tries again next hour
            log.warning("claim request sweep failed: %s", e)
        await asyncio.sleep(SWEEP_EVERY_SEC)


def start_sweeper(broadcaster: Any) -> None:
    """The hourly sweep while the web process runs."""
    global _sweeper
    if _sweeper is None or _sweeper.done():
        _sweeper = asyncio.get_running_loop().create_task(
            _sweep_forever(broadcaster), name="claim-requests-sweep")


async def stop_sweeper() -> None:
    """Stop the sweep and wait (up to 5 s) for it to end, so a sweep
    stopped mid-transaction rolls back before the loop goes away."""
    global _sweeper
    task, _sweeper = _sweeper, None
    if task is None or task.done():
        return
    task.cancel()
    try:
        if task.get_loop() is asyncio.get_running_loop():
            await asyncio.wait({task}, timeout=5)
    except Exception:  # noqa: BLE001 — stopping never fails the shutdown
        pass
