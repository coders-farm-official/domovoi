"""Who may see, read, write, share and delete a home-server chat: the ONE
place the rule lives (design-notes/PRIVATE-CHATS.md §2.3), used by both
processes (the web's ``/api/chat*`` and ``/api/help/deliveries``, the
core's ``/v1/phone/voice``).

Every read and write of a chat goes through here:

* a route about one thread calls :func:`thread_for` (404 when the caller
  can't see it, 403 when it can but may not do this) instead of a bare
  ``SELECT 1 FROM chat_threads``;
* a list (threads, search, every draft) puts :func:`visible_sql` in its
  ``WHERE``;
* a route about a child (a draft, a document job, a video job, an upload
  token) resolves the child's thread and calls :func:`thread_for`.

``domovoi/tests/test_chat_access_enumeration.py`` fails when a SQL
statement on a chat table, or a chat route, gets past this module without
a reason on its allow-list.

**Viewers.** :class:`Viewer` is resolved from the request alone, never
from an id the caller names:

* the device, from its **device key** (V086: ``devices.device_key_hash``):
  the ``X-Domovoi-Device-Key`` header (the apps) or the HttpOnly
  ``domovoi-device-key`` cookie (browsers). ``X-Device-Id``, the
  ``domovoi-device-id`` cookie, a body ``device_id`` and ``phone_id`` are
  all self-asserted and are ignored here. A wrong or missing key is a
  **keyless** household caller. Away chat (1.5.0) is the one other way
  in: a request the web's away bridge builds itself carries, in its
  server-side state, the device the phone's away Noise key proved
  (:data:`PROVEN_DEVICE_STATE`, :func:`request_device`); a client can't
  set request state;
* **admin**: a live admin Bearer (``check_admin_request == "ok"``, a
  phone's day grant included), or the admin cookie on a GET. Never the
  pre-setup grace: after ``--reset-admin`` anyone on the LAN would
  otherwise read every private chat.

**Threads.** A chat is **private** (an owning device, not shared),
**shared** (with the household, with or without an owner) or
**admin-only** (no owner, not shared: chats nobody could be matched to at
the migration). Before V086 there are no such columns and every thread is
**household**: everyone with the household token may do everything, as
in 1.4.x.

The table (§2.3), for a database with V086:

=====================  ===============  =================  ==============  ===========
viewer / chat          private, mine    private, another   shared          admin-only
=====================  ===============  =================  ==============  ===========
owning device          all              404                all             404
other device, keyless  404              404                read, write     404
shared screen          (never owns)     404                read, write     404
admin                  as owner         read share delete  all             read share delete
=====================  ===============  =================  ==============  ===========

A device marked a shared screen owns nothing while it is one: its earlier
private chats read as admin-only until it is unmarked (no row is
rewritten).

**Chats follow a signed-in person (V133, owner decision 2026-12-28).** A
text chat made on a device whose sign-in is CONFIRMED records that person
(``chat_threads.follow_person_id``). Every confirmed, keyed, personal device
of that person then counts as its owner too (:func:`is_mine`). A sign-in is
confirmed when ``devices.chats_person_id`` equals ``owner_person_id``; only
the claim writer (``web/backend/api/devices.py`` ``apply_claim``) sets it,
and every new device key clears it. An unconfirmed device reads and writes
exactly what it did before. Chats made before V133, chats nobody signed in
made, and chats made by voice never follow. Where one of those chats would
read as admin-only (its device is a shared screen now), its person's other
confirmed devices still see it: it is theirs, not that screen's.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from dataclasses import dataclass
from enum import Enum
from typing import Any

from fastapi import HTTPException, Request, params
from sqlalchemy import text

from domovoi import house_id

log = logging.getLogger(__name__)

#: The tables whose rows are a chat's content (or point at one). The
#: enumeration test scans for SQL naming any of these.
CHAT_TABLES = (
    "chat_threads",
    "chat_messages",
    "chat_drafts",
    "chat_draft_versions",
    "chat_doc_jobs",
    "chat_video_jobs",
    "chat_video_segments",
    "chat_video_frames",
    "help_deliveries",
)

#: The header an app sends its device key in (never logged, and forwarded
#: to the core only on the phone voice and listen-along hops).
DEVICE_KEY_HEADER = "X-Domovoi-Device-Key"
#: The browser's copy: HttpOnly, SameSite=Strict, set by POST
#: /api/devices/register. Named per house (``domovoi-device-key-<house>``,
#: domovoi/house_id.py); the bare name is what a browser held before 1.6.2.
DEVICE_KEY_COOKIE = "domovoi-device-key"

#: The one 404 body for a thread the caller can't see, byte-identical to
#: one that doesn't exist.
THREAD_NOT_FOUND = "thread not found"


class Action(str, Enum):
    """What a caller wants with a thread. ``READ`` covers seeing it in a
    list too; ``WRITE`` covers sending, retry, heads-up, lookups, voice,
    documents, videos, drafts, rename and archive."""

    READ = "read"
    WRITE = "write"
    SHARE = "share"
    DELETE = "delete"


@dataclass(frozen=True)
class Viewer:
    """Who is asking. ``device_id`` is the id its device KEY resolved to
    (None: keyless). ``system`` is a server path acting for nobody in
    particular (a worker writing into a thread it was given)."""

    device_id: str | None = None
    admin: bool = False
    shared_screen: bool = False
    system: bool = False
    #: The person the device is now (``devices.owner_person_id``; None: an
    #: ownerless device). Its private chats are the ones created under it.
    person_id: int | None = None
    #: The person whose following chats this device shows: ``person_id``
    #: when its sign-in is confirmed (:func:`device_follow`), else None.
    follow_person_id: int | None = None

    @property
    def keyed(self) -> bool:
        return self.device_id is not None


#: A server path with no caller: a worker, a voice handler writing into a
#: thread a checked request handed it.
SYSTEM = Viewer(system=True)


@dataclass(frozen=True)
class Thread:
    """A thread as the rule sees it. ``private_columns`` false: a database
    without V086, where every thread is the household's."""

    id: int
    person_id: int | None = None
    title: str | None = None
    owner_device_id: str | None = None
    shared: bool = True
    private_columns: bool = False
    #: The person the owning device was when the chat was created (V090;
    #: None: an ownerless device's chat). ``person_columns`` false: a
    #: database without V090, where the device alone decides.
    owner_person_id: int | None = None
    person_columns: bool = False
    #: The person the chat follows (V133; None: it stays on its device).
    follow_person_id: int | None = None

    @property
    def state(self) -> str:
        if not self.private_columns:
            return "household"
        if self.shared:
            return "shared"
        if self.owner_device_id:
            return "private"
        return "admin-only"


@dataclass(frozen=True)
class Refusal:
    """Why not: ``status`` 404 (the caller can't see it) or 403/409 with a
    ``code`` the clients branch on."""

    status: int
    code: str
    detail: str

    def http(self, not_found: str = THREAD_NOT_FOUND) -> HTTPException:
        if self.status == 404:
            return HTTPException(status_code=404, detail=not_found)
        return ChatAccessRefused(self.status, self.code, self.detail)


class ChatAccessRefused(HTTPException):
    """403/409 with ``{"detail", "code"}`` (both apps' exception handlers
    write it that way: :func:`refusal_response`)."""

    def __init__(self, status: int, code: str, detail: str) -> None:
        super().__init__(status_code=status, detail=detail)
        self.code = code


def refusal_response(exc: ChatAccessRefused) -> Any:
    from fastapi.responses import JSONResponse

    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail, "code": exc.code})


_HIDDEN = Refusal(404, "thread_not_found", THREAD_NOT_FOUND)
NOT_YOURS = Refusal(403, "not_yours", "only whoever started this chat, or an admin, can do that")
ADMIN_READ_ONLY = Refusal(
    403, "admin_read_only",
    "this is another phone or browser's private chat: an admin can read, share or delete it, not write in it",
)
ADMIN_REQUIRED = Refusal(403, "admin_required", "only an admin can list every chat in the house")


def is_mine(viewer: Viewer, thread: Thread) -> bool:
    """The caller is the thread's owner: its owning device (not, right now,
    a shared screen) while it is still the person it was created under
    (owner decision, 1.5.0: unclaimed, or claimed by someone else, the
    device sees shared chats only; claimed again by the same person, they
    come back; an ownerless device's chats are its own while it stays
    ownerless); or a confirmed device of the person the chat follows
    (V133)."""
    if not thread.private_columns or viewer.device_id is None or viewer.shared_screen:
        return False
    if (thread.owner_device_id == viewer.device_id
            and (not thread.person_columns or thread.owner_person_id == viewer.person_id)):
        return True
    return viewer.follow_person_id is not None and thread.follow_person_id == viewer.follow_person_id


def decide(viewer: Viewer, thread: Thread, action: Action) -> Refusal | None:
    """None when ``viewer`` may do ``action`` to ``thread``; else why not."""
    if viewer.system or not thread.private_columns:
        # A worker writing where it was sent, or a database before V086
        # (1.4.x's rule: every chat is the household's).
        return None
    if is_mine(viewer, thread):
        return None
    state = thread.state
    if state == "shared":
        if viewer.admin or action in (Action.READ, Action.WRITE):
            return None
        return NOT_YOURS
    # Private to another device, or admin-only: an admin's to read, share
    # or delete (oversight, never speaking as the owner); nobody else's.
    if viewer.admin:
        return ADMIN_READ_ONLY if action is Action.WRITE else None
    return _HIDDEN


def can(viewer: Viewer, thread: Thread, action: Action) -> bool:
    return decide(viewer, thread, action) is None


def flags(viewer: Viewer, thread: Thread) -> dict[str, Any]:
    """The thread JSON's access fields (§2.6)."""
    mine = is_mine(viewer, thread)
    household_view = thread.state in ("household", "shared")
    return {
        "shared": thread.state in ("household", "shared"),
        "mine": mine,
        "can_write": can(viewer, thread, Action.WRITE),
        "can_share": thread.private_columns and can(viewer, thread, Action.SHARE),
        "can_delete": can(viewer, thread, Action.DELETE),
        # Visible only because the caller is an admin.
        "admin_view": bool(viewer.admin and not mine and not household_view),
        # The chat is listed wherever its person is signed in (V133).
        "follows": bool(thread.private_columns and thread.follow_person_id is not None),
    }


# ─── The columns (V086) ─────────────────────────────────────────────────

_HAS_PRIVATE = False
_HAS_DEVICE_KEYS = False


async def _column_exists(s: Any, table: str, column: str) -> bool:
    row = (
        await s.execute(
            text(
                "SELECT 1 FROM information_schema.columns WHERE table_schema = current_schema() "
                "AND table_name = :t AND column_name = :c"
            ),
            {"t": table, "c": column},
        )
    ).first()
    return row is not None


async def has_private_columns(s: Any) -> bool:
    """Whether V086's ``chat_threads.owner_device_id`` / ``shared`` are
    there. Only a yes is cached: a process started before the migration
    sees it on the next request."""
    global _HAS_PRIVATE
    if not _HAS_PRIVATE:
        _HAS_PRIVATE = await _column_exists(s, "chat_threads", "shared")
    return _HAS_PRIVATE


async def has_device_keys(s: Any) -> bool:
    global _HAS_DEVICE_KEYS
    if not _HAS_DEVICE_KEYS:
        _HAS_DEVICE_KEYS = await _column_exists(s, "devices", "device_key_hash")
    return _HAS_DEVICE_KEYS


_HAS_THREAD_PERSON = False
_HAS_DEVICE_OWNER = False


async def has_thread_person(s: Any) -> bool:
    """Whether V090's ``chat_threads.owner_person_id`` is there: a private
    chat is then its device's only while the device is still the person it
    was created under (owner decision, 1.5.0)."""
    global _HAS_THREAD_PERSON
    if not _HAS_THREAD_PERSON:
        _HAS_THREAD_PERSON = await _column_exists(s, "chat_threads", "owner_person_id")
    return _HAS_THREAD_PERSON


async def _column_exists_cached_owner(s: Any) -> bool:
    global _HAS_DEVICE_OWNER
    if not _HAS_DEVICE_OWNER:
        _HAS_DEVICE_OWNER = await _column_exists(s, "devices", "owner_person_id")
    return _HAS_DEVICE_OWNER


_HAS_FOLLOW = False


async def has_follow_columns(s: Any) -> bool:
    """Whether V133's ``devices.chats_person_id`` and
    ``chat_threads.follow_person_id`` are there (cached once both are).
    Without them a chat stays on its device, as before."""
    global _HAS_FOLLOW
    if not _HAS_FOLLOW:
        _HAS_FOLLOW = (await _column_exists(s, "devices", "chats_person_id")
                       and await _column_exists(s, "chat_threads", "follow_person_id"))
    return _HAS_FOLLOW


#: A device row whose sign-in is confirmed: following chats are shown on it
#: and the chats it makes follow (V133). ``d`` is the devices alias.
CONFIRMED_SQL = (
    "d.chats_person_id = d.owner_person_id AND d.device_key_hash IS NOT NULL "
    "AND NOT COALESCE(d.shared_screen, false)"
)


async def device_follow(s: Any, device_id: str | None) -> int | None:
    """The person whose following chats ``device_id`` shows, or None."""
    if not device_id or not await has_follow_columns(s):
        return None
    v = (await s.execute(
        text(f"SELECT d.chats_person_id FROM devices d WHERE d.device_id = :d AND {CONFIRMED_SQL}"),
        {"d": device_id},
    )).scalar_one_or_none()
    return int(v) if v is not None else None


def reset_column_cache() -> None:
    """For tests that drop or add the columns."""
    global _HAS_PRIVATE, _HAS_DEVICE_KEYS, _HAS_THREAD_PERSON, _HAS_DEVICE_OWNER, _HAS_KEY_USED, _HAS_FOLLOW
    _HAS_FOLLOW = False
    _HAS_PRIVATE = False
    _HAS_DEVICE_KEYS = False
    _HAS_THREAD_PERSON = False
    _HAS_DEVICE_OWNER = False
    _HAS_KEY_USED = False
    _KEY_USE_STAMPED.clear()


# ─── Device keys ────────────────────────────────────────────────────────


def device_key_hash(key: str) -> str:
    """What is stored of a device key: its SHA-256, hex."""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def presented_device_key(request: Request | None) -> str | None:
    """The key the caller presents: the header, else the cookie."""
    if request is None:
        return None
    raw = (request.headers.get(DEVICE_KEY_HEADER) or "").strip()
    if not raw:
        raw = (house_id.read_cookie(request.cookies, DEVICE_KEY_COOKIE) or "").strip()
    return raw[:200] or None


#: Request state (server-side only: ``request.scope["state"]``) naming the
#: device a request acts for, set by the away bridge on the request it
#: builds for a phone's turn (web/backend/away_bridge.py). Nothing a client
#: sends can set it.
PROVEN_DEVICE_STATE = "domovoi_proven_device"


def proven_device(request: Any) -> str | None:
    """The device a server-built request names in its state, or None."""
    scope = getattr(request, "scope", None)
    state = scope.get("state") if isinstance(scope, dict) else None
    value = state.get(PROVEN_DEVICE_STATE) if isinstance(state, dict) else None
    return value if isinstance(value, str) and value else None


async def request_device(s: Any, request: Any) -> tuple[str, bool] | None:
    """``(device_id, shared_screen)`` of the caller's device: the one a
    server-built request names (:func:`proven_device`, only while it still
    holds a key), else the one whose key the request presents."""
    proven = proven_device(request)
    if proven is not None:
        if not await has_device_keys(s):
            return None
        row = (
            await s.execute(
                text("SELECT device_id, COALESCE(shared_screen, false) FROM devices "
                     "WHERE device_id = :d AND device_key_hash IS NOT NULL"),
                {"d": proven},
            )
        ).first()
        return (str(row[0]), bool(row[1])) if row is not None else None
    return await device_for_key(s, presented_device_key(request))


def key_matches(stored_hash: str | None, presented: str | None) -> bool:
    """Constant time: does ``presented`` hash to ``stored_hash``?"""
    if not stored_hash or not presented:
        return False
    return hmac.compare_digest(stored_hash, device_key_hash(presented))


async def device_for_key(s: Any, key: str | None) -> tuple[str, bool] | None:
    """``(device_id, shared_screen)`` of the device whose key ``key`` is;
    None for no key, a wrong one, or a database without V086. A key that
    matches is in use: :func:`note_key_used`."""
    if not key or not await has_device_keys(s):
        return None
    row = (
        await s.execute(
            text(
                "SELECT device_id, COALESCE(shared_screen, false) FROM devices WHERE device_key_hash = :h"
            ),
            {"h": device_key_hash(key)},
        )
    ).first()
    if row is None:
        return None
    await note_key_used(s, str(row[0]))
    return str(row[0]), bool(row[1])


#: A device key is "in use" when a request presented it this recently
#: (claim approval: replacing a key in use is an admin's). Stamped at most
#: once an hour per device, so a phone used daily but registered only at
#: its start still counts.
KEY_USE_STAMP_SEC = 3600
_KEY_USE_STAMPED: dict[str, float] = {}
_HAS_KEY_USED = False


async def has_key_used(s: Any) -> bool:
    """Whether V090's ``devices.device_key_used_at`` is there."""
    global _HAS_KEY_USED
    if not _HAS_KEY_USED:
        _HAS_KEY_USED = await _column_exists(s, "devices", "device_key_used_at")
    return _HAS_KEY_USED


async def note_key_used(s: Any, device_id: str, *, force: bool = False) -> None:
    """Stamp ``devices.device_key_used_at`` for a request its key proved:
    at most once an hour per device and process (``force``: now)."""
    import time

    now = time.monotonic()
    if not force and now - _KEY_USE_STAMPED.get(device_id, -KEY_USE_STAMP_SEC) < KEY_USE_STAMP_SEC:
        return
    if not await has_key_used(s):
        return
    _KEY_USE_STAMPED[device_id] = now
    if len(_KEY_USE_STAMPED) > 10_000:   # never grows without bound
        _KEY_USE_STAMPED.clear()
    try:
        async with s.begin_nested():
            await s.execute(
                text(
                    "UPDATE devices SET device_key_used_at = now() WHERE device_id = :d "
                    "AND (device_key_used_at IS NULL OR device_key_used_at < now() - make_interval(secs => :w))"
                    if not force else "UPDATE devices SET device_key_used_at = now() WHERE device_id = :d"
                ),
                {"d": device_id, "w": KEY_USE_STAMP_SEC},
            )
    except Exception as e:  # noqa: BLE001 — a read-only moment must not fail the request
        _KEY_USE_STAMPED.pop(device_id, None)
        import logging

        logging.getLogger(__name__).debug("device %s: key use not stamped (%s)", device_id, type(e).__name__)


async def viewer_from_request(request: Request, s: Any) -> Viewer:
    """Resolve the caller: its device from the key it presents, and
    whether it is an admin (a live Bearer; the admin cookie on GET/HEAD
    only; never the pre-setup grace). The route's own tier dependency
    has already let it in."""
    from domovoi import admin_auth

    state = await admin_auth.check_admin_request(request, s)
    admin = state == "ok" or (state == "cookie-only" and request.method in ("GET", "HEAD"))
    found = await request_device(s, request)
    if found is None:
        return Viewer(admin=admin)
    return Viewer(device_id=found[0], admin=admin, shared_screen=found[1],
                  person_id=await device_owner(s, found[0]),
                  follow_person_id=await device_follow(s, found[0]))


async def device_owner(s: Any, device_id: str | None) -> int | None:
    """The person ``device_id`` is now (``devices.owner_person_id``), or
    None: whose private chats it sees (:func:`is_mine`)."""
    if not device_id or not await _column_exists_cached_owner(s):
        return None
    v = (await s.execute(
        text("SELECT owner_person_id FROM devices WHERE device_id = :d"), {"d": device_id},
    )).scalar_one_or_none()
    return int(v) if v is not None else None


async def viewer_for_device(s: Any, device_id: str, *, admin: bool = False) -> Viewer:
    """The viewer for a device a server path already proved (the away
    bridge's phone): its shared-screen flag and its person, read now."""
    flag = (await s.execute(
        text("SELECT COALESCE(shared_screen, false) FROM devices WHERE device_id = :d"), {"d": device_id},
    )).scalar_one_or_none()
    return Viewer(device_id=device_id, admin=admin, shared_screen=bool(flag),
                  person_id=await device_owner(s, device_id),
                  follow_person_id=await device_follow(s, device_id))


async def chat_viewer(request: Request) -> Viewer:
    """The FastAPI dependency every chat route carries (the enumeration
    test looks for it). Resolved once per request."""
    cached = getattr(request.state, "chat_viewer", None)
    if isinstance(cached, Viewer):
        return cached
    from domovoi.db.session import session_scope

    async with session_scope() as s:
        viewer = await viewer_from_request(request, s)
    request.state.chat_viewer = viewer
    return viewer


#: The web's hop to the core for a phone's AWAY turn (the typed chat's
#: router hop, ``POST /v1/phone/text``) names the device its away key
#: proved in this header, beside the core's bridge secret of this start in
#: :data:`AWAY_BRIDGE_HEADER` (domovoi/away/keys.py). The proof is request
#: STATE in the web (:data:`PROVEN_DEVICE_STATE`), which can't cross a hop.
AWAY_DEVICE_HEADER = "X-Domovoi-Away-Device"
AWAY_BRIDGE_HEADER = "X-Domovoi-Away-Bridge"


async def bridge_viewer(request: Request, viewer: Viewer) -> Viewer:
    """``viewer``, or, for the web's hop of a phone's away turn, that phone:
    a loopback caller presenting the core's bridge secret of this start
    (only the web process can read it) and the device, which must still
    hold a device key. Either header without the other, a wrong secret or
    another peer is a 401: nothing a client sends can name a device. The
    admin flag stays what the request proved (a turn's admin grant rides
    as its Bearer)."""
    import ipaddress

    presented = (request.headers.get(AWAY_BRIDGE_HEADER) or "").strip()
    claimed = (request.headers.get(AWAY_DEVICE_HEADER) or "").strip()
    if not presented and not claimed:
        return viewer
    from domovoi.away import keys as away_keys
    from domovoi.db.session import session_scope

    peer = request.client.host if request.client else ""
    try:
        loopback = ipaddress.ip_address(peer).is_loopback
    except ValueError:
        loopback = False
    if not loopback or not claimed or not away_keys.bridge_matches(presented):
        raise HTTPException(status_code=401, detail="not the web's away bridge")
    async with session_scope() as s:
        if not await has_device_keys(s):
            raise HTTPException(status_code=401, detail="not the web's away bridge")
        row = (
            await s.execute(
                text("SELECT device_id, COALESCE(shared_screen, false) FROM devices "
                     "WHERE device_id = :d AND device_key_hash IS NOT NULL"),
                {"d": claimed[:64]},
            )
        ).first()
        owner = await device_owner(s, str(row[0])) if row is not None else None
        follow = await device_follow(s, str(row[0])) if row is not None else None
    if row is None:
        raise HTTPException(status_code=401, detail="not the web's away bridge")
    return Viewer(device_id=str(row[0]), admin=viewer.admin, shared_screen=bool(row[1]), person_id=owner,
                  follow_person_id=follow)


#: The enumeration test's marker: a route whose dependencies include a
#: callable carrying it goes through this module.
chat_viewer.__chat_access__ = True  # type: ignore[attr-defined]


class _ViewerParam(params.Depends):
    """``viewer: Viewer = VIEWER`` in a route: FastAPI resolves it with
    :func:`chat_viewer`. When the route function is called directly (a
    test, or server code calling a route's function), this default is
    what arrives: it reads as :data:`SYSTEM` (trusted server code, no
    caller to check)."""

    device_id = None
    admin = False
    shared_screen = False
    system = True
    keyed = False


#: The default every chat route's ``viewer`` parameter takes.
VIEWER = _ViewerParam(chat_viewer)


# ─── One thread ─────────────────────────────────────────────────────────


def _thread_columns(private: bool, person: bool = False, follow: bool = False) -> str:
    if private:
        return "id, person_id, title, owner_device_id, shared, " + (
            "owner_person_id" if person else "NULL AS owner_person_id") + ", " + (
            "follow_person_id" if follow else "NULL AS follow_person_id")
    return ("id, person_id, title, NULL AS owner_device_id, TRUE AS shared, NULL AS owner_person_id, "
            "NULL AS follow_person_id")


async def load_thread(s: Any, thread_id: int, *, lock: str | None = None) -> Thread | None:
    """The thread row as the rule sees it (no check). ``lock``: a row
    lock clause (``"FOR NO KEY UPDATE"``)."""
    private = await has_private_columns(s)
    person = private and await has_thread_person(s)
    follow = private and await has_follow_columns(s)
    row = (
        await s.execute(
            text(f"SELECT {_thread_columns(private, person, follow)} FROM chat_threads WHERE id = :id {lock or ''}"),
            {"id": int(thread_id)},
        )
    ).first()
    if row is None:
        return None
    return Thread(
        id=int(row[0]), person_id=row[1], title=row[2], owner_device_id=row[3],
        shared=bool(row[4]), private_columns=private,
        owner_person_id=int(row[5]) if row[5] is not None else None, person_columns=person,
        follow_person_id=int(row[6]) if row[6] is not None else None,
    )


async def check_thread(
    s: Any, thread_id: int, viewer: Viewer, action: Action, *, lock: bool | None = None,
) -> tuple[Thread | None, Refusal | None]:
    """:func:`thread_for` without raising: ``(thread, None)`` or ``(None,
    refusal)``. Writes lock the row (``FOR NO KEY UPDATE``) for the
    caller's transaction, so a share switch waits for a send that started
    before it, and the send never deadlocks with another send (§2.7)."""
    if lock is None:
        lock = action is Action.WRITE
    if not 1 <= int(thread_id) <= 2**63 - 1:
        return None, _HIDDEN
    thread = await load_thread(s, thread_id, lock="FOR NO KEY UPDATE" if lock else None)
    if thread is None:
        return None, _HIDDEN
    refusal = decide(viewer, thread, action)
    if refusal is not None:
        return None, refusal
    return thread, None


async def thread_for(
    s: Any, thread_id: int, viewer: Viewer, action: Action, *,
    not_found: str = THREAD_NOT_FOUND, lock: bool | None = None,
) -> Thread:
    """The thread, when ``viewer`` may do ``action`` to it. Raises 404
    (``not_found``, the body a missing one gets) when it can't see it,
    403 ``{detail, code}`` when it can but may not do this."""
    thread, refusal = await check_thread(s, thread_id, viewer, action, lock=lock)
    if refusal is not None:
        raise refusal.http(not_found)
    assert thread is not None
    return thread


async def thread_for_child(
    s: Any, thread_id: int | None, viewer: Viewer, action: Action, *, not_found: str,
) -> Thread | None:
    """For a child row (a draft, a job): its thread, checked; 404 with the
    CHILD's own not-found body when the caller can't see the thread. A
    child with no thread (a phone's private document job) returns None."""
    if thread_id is None:
        return None
    return await thread_for(s, int(thread_id), viewer, action, not_found=not_found)


# ─── Lists ──────────────────────────────────────────────────────────────


async def visible_sql(s: Any, alias: str, viewer: Viewer, *, scope: str = "mine") -> tuple[str, dict[str, Any]]:
    """The ``WHERE`` fragment (and its parameters) that keeps a list to
    the threads ``viewer`` may see. ``scope="all"`` is every chat in the
    house, for an admin (raise :data:`ADMIN_REQUIRED` for anyone else
    first); the default is the caller's own and the shared ones."""
    if viewer.system or not await has_private_columns(s):
        return "TRUE", {}
    if scope == "all" and viewer.admin:
        return "TRUE", {}
    if viewer.device_id is None or viewer.shared_screen:
        return f"{alias}.shared", {}
    if await has_thread_person(s):
        # The device AND the person it was created under (V090); a confirmed
        # device also sees the chats that follow its person (V133). A NULL
        # follow value matches nothing.
        follow, params = "", {"ca_dev": viewer.device_id, "ca_person": viewer.person_id}
        if viewer.follow_person_id is not None and await has_follow_columns(s):
            follow = f" OR {alias}.follow_person_id = CAST(:ca_follow AS BIGINT)"
            params["ca_follow"] = viewer.follow_person_id
        return (
            f"({alias}.shared OR ({alias}.owner_device_id = :ca_dev AND "
            f"{alias}.owner_person_id IS NOT DISTINCT FROM CAST(:ca_person AS BIGINT)){follow})",
            params,
        )
    return f"({alias}.shared OR {alias}.owner_device_id = :ca_dev)", {"ca_dev": viewer.device_id}


async def thread_flags_sql(s: Any, alias: str) -> str:
    """The select-list columns :func:`thread_from_row` reads back."""
    if await has_private_columns(s):
        person = (
            f"{alias}.owner_person_id AS ca_owner_person, TRUE AS ca_person_cols"
            if await has_thread_person(s) else "NULL::bigint AS ca_owner_person, FALSE AS ca_person_cols"
        )
        follow = (
            f"{alias}.follow_person_id AS ca_follow, "
            if await has_follow_columns(s) else "NULL::bigint AS ca_follow, "
        )
        return (
            follow +
            f"{alias}.owner_device_id AS ca_owner, {alias}.shared AS ca_shared, TRUE AS ca_private, "
            f"(SELECT d.name FROM devices d WHERE d.device_id = {alias}.owner_device_id) AS ca_owner_name, "
            + person
        )
    return ("NULL::bigint AS ca_follow, "
            "NULL::text AS ca_owner, TRUE AS ca_shared, FALSE AS ca_private, NULL::text AS ca_owner_name, "
            "NULL::bigint AS ca_owner_person, FALSE AS ca_person_cols")


def thread_from_row(r: Any) -> Thread:
    """A :class:`Thread` from a list row carrying :func:`thread_flags_sql`."""
    person = r.get("ca_owner_person")
    follow = r.get("ca_follow")
    return Thread(
        id=int(r["id"]), owner_device_id=r.get("ca_owner"), shared=bool(r.get("ca_shared", True)),
        private_columns=bool(r.get("ca_private", False)),
        owner_person_id=int(person) if person is not None else None,
        person_columns=bool(r.get("ca_person_cols", False)),
        follow_person_id=int(follow) if follow is not None else None,
    )


# ─── Token-addressed files ──────────────────────────────────────────────


async def token_threads(s: Any, token: str, column: str) -> list[int]:
    """The threads a message there names upload / document ``token`` in
    (``column`` ``images`` or ``documents``)."""
    if column not in ("images", "documents"):
        raise ValueError(column)
    rows = (
        await s.execute(
            text(
                f"SELECT DISTINCT thread_id FROM chat_messages WHERE {column} @> CAST(:j AS JSONB)"
            ),
            {"j": json.dumps([{"token": token}])},
        )
    ).scalars().all()
    return [int(r) for r in rows]


async def token_readable(s: Any, token: str, column: str, viewer: Viewer) -> bool:
    """Whether a token-addressed file may be served (§2.4): the token is a
    capability (128 random bits, learned only from a thread the caller
    could read), so a KEYLESS caller (an ``<img>``, a 1.4.x app) is
    served. A caller that carries an identity (a key or an admin
    session) must be able to read one of the threads that names it. A
    staged file no message names yet is served."""
    if viewer.system or (viewer.device_id is None and not viewer.admin):
        return True
    if not await has_private_columns(s):
        return True
    ids = await token_threads(s, token, column)
    if not ids:
        return True
    for tid in ids:
        _, refusal = await check_thread(s, tid, viewer, Action.READ, lock=False)
        if refusal is None:
            return True
    return False


# ─── New threads ────────────────────────────────────────────────────────

SHARED_SCREEN_PRIVATE = Refusal(
    409, "shared_screen", "chats on a shared screen are shared with the household; this one can't be private",
)
KEY_MISSING = Refusal(
    409, "device_key_missing",
    "this phone or browser has no device key, so a private chat couldn't be kept private: register again first",
)


def new_thread(viewer: Viewer, shared: bool | None = None) -> tuple[str | None, bool]:
    """``(owner_device_id, shared)`` for a chat ``viewer`` starts (§2.3):
    private to its device by default; shared when asked, on a shared
    screen (always), and for a keyless caller (a 1.4.x app, a script),
    whose UI already says "shared with the household". Asking for a
    private chat where one can't be kept raises 409 ``shared_screen`` /
    ``device_key_missing``, so a client that lost its key fails loudly
    instead of sharing by surprise."""
    if viewer.device_id is not None and viewer.shared_screen:
        if shared is False:
            raise SHARED_SCREEN_PRIVATE.http()
        return viewer.device_id, True
    if viewer.device_id is None:
        if shared is False:
            raise KEY_MISSING.http()
        return None, True
    return viewer.device_id, bool(shared)


async def create_columns(
    s: Any, owner_device_id: str | None, shared: bool, *, follow: bool = False,
) -> tuple[str, str, dict[str, Any]]:
    """The extra ``(columns, values, params)`` an ``INSERT INTO
    chat_threads`` adds for a new thread's owner and sharing; empty on a
    database without V086. ``follow`` (V133): the thread is a TEXT chat the
    device itself starts, so it follows the device's confirmed person. Only
    the two typed-chat routes pass it: anything made by voice (a "Photos: …"
    delivery, a letter) never follows."""
    if not await has_private_columns(s):
        return "", "", {}
    if await has_thread_person(s):
        # The person the owning device is NOW (owner decision, 1.5.0): the
        # chat is private to that device while it is still that person's
        # (null: an ownerless device's, visible while it stays ownerless).
        cols = ", owner_device_id, shared, owner_person_id"
        vals = ", :ca_owner, :ca_shared, (SELECT d.owner_person_id FROM devices d WHERE d.device_id = :ca_owner)"
        if follow and await has_follow_columns(s):
            # Read in the INSERT itself: the person the sign-in is confirmed
            # for now, or NULL.
            cols += ", follow_person_id"
            vals += (", (SELECT d.chats_person_id FROM devices d WHERE d.device_id = :ca_owner "
                     f"AND {CONFIRMED_SQL})")
        return cols, vals, {"ca_owner": owner_device_id, "ca_shared": bool(shared)}
    return (
        ", owner_device_id, shared",
        ", :ca_owner, :ca_shared",
        {"ca_owner": owner_device_id, "ca_shared": bool(shared)},
    )


async def device_has_key(s: Any, device_id: str | None) -> bool:
    """Whether ``device_id`` holds a device key (V086)."""
    if not device_id or not await has_device_keys(s):
        return False
    row = (
        await s.execute(
            text("SELECT 1 FROM devices WHERE device_id = :d AND device_key_hash IS NOT NULL"),
            {"d": device_id},
        )
    ).first()
    return row is not None


async def device_key_state(s: Any, device_id: str, request: Request) -> str:
    """``"unkeyed"`` (no such device, it holds no key yet, or no V086),
    ``"match"`` (the caller presents that device's key) or ``"mismatch"``.
    For anything bound to one device (a phone's admin grant)."""
    if not device_id or not await has_device_keys(s):
        return "unkeyed"
    stored = (
        await s.execute(
            text("SELECT device_key_hash FROM devices WHERE device_id = :d"), {"d": device_id},
        )
    ).scalar_one_or_none()
    if not stored:
        return "unkeyed"
    return "match" if key_matches(stored, presented_device_key(request)) else "mismatch"


# ─── The share switch ───────────────────────────────────────────────────


async def set_shared(s: Any, thread: Thread, shared: bool) -> bool:
    """Share ``thread`` with the household or stop sharing it (the caller
    holds :func:`thread_for` with ``Action.SHARE`` and the row lock).
    Returns whether it changed. A chat started on a shared screen, or
    owned by a device that is one now, stays shared (409
    ``shared_screen``); a chat with no owner that stops being shared is
    admin-only."""
    if not thread.private_columns or thread.shared == shared:
        return False
    if not shared and thread.owner_device_id:
        row = (
            await s.execute(
                text("SELECT COALESCE(shared_screen, false) FROM devices WHERE device_id = :d"),
                {"d": thread.owner_device_id},
            )
        ).first()
        if row is not None and row[0]:
            raise SHARED_SCREEN_PRIVATE.http()
    await s.execute(
        text("UPDATE chat_threads SET shared = :sh, shared_changed_at = now() WHERE id = :id"),
        {"sh": bool(shared), "id": thread.id},
    )
    return True
