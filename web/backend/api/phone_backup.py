"""Phone backup (1.6.0, plan item 10): a paired phone copies the folders
it chose to the house, one way only. ``/api/phone-backup``.

**Where files land** (owner, 2026-12-07). Videos in the Videos folder,
everything else (photos, and any other file a phone backs up) in the
Pictures folder, both under ``Phone backups/<person>/<phone>/<folder>/…``
(:data:`BACKUP_DIR`). A file is a video when the media catalogue would
file it as one (:func:`library_for`: ``catalog.VIDEO_EXTENSIONS``, by the
name's extension). Both are Files libraries, so the whole household sees
the backups there; Photos lists the photos (its catalogue walks Pictures)
and the Videos page lists the videos once, from the Videos folder (V109
``library`` says which folder each manifest row is relative to). On a
Windows or Mac house they are the host's own Pictures and Videos folders,
so the backups sit on the host disk, not inside the house's private
Linux disk. The folder names are chosen once (V101
``phone_backup_devices`` / ``phone_backup_folders``) and are the same in
both, so renaming a person or a phone later doesn't split a backup in two.

**Who may back up** (:func:`backup_caller`): a paired phone, and only at
home. The household token (``require_device_after_setup``: no pre-setup
grace) AND the phone's own device key in the ``X-Domovoi-Device-Key``
header, for a device that is not a shared screen and that belongs to a
person ("This phone belongs to"). A browser's key cookie is not enough
(phones only); a guest has no household token; a request the away bridge
built (Tor) is refused plainly. Reads of the household view
(``GET /people``) are the device tier's read; changing a limit is an
admin's.

**The protocol** (docs/API_REFERENCE.md has it exactly):

1. ``GET /status`` — who the phone is backing up as, the limit and use,
   the house's free space, the folders it already has.
2. ``POST /folders`` — add (or find) a folder by the phone's key for it.
3. ``POST /check`` — up to :data:`MAX_CHECK_FILES` files with their size,
   time and sha256: each is ``have`` (already backed up), ``linked`` (this
   person already backed up the same bytes elsewhere: the house made the
   copy itself, no upload), ``upload`` or ``refused``.
4. ``POST /uploads`` → an upload id (the same id again for the same file:
   resume), ``PUT /uploads/{id}?offset=N`` chunks of at most
   :data:`CHUNK_MAX` bytes, ``GET /uploads/{id}`` for how much arrived,
   ``POST /uploads/{id}/finish`` checks the sha256 and puts the file in
   place, ``DELETE /uploads/{id}`` gives up.

**Nothing is ever deleted on the house by a phone**, but for its own
edits. A file changed on the phone keeps its earlier version beside it
("IMG_1 (earlier).jpg"); a renamed one appears under its new name too (a
hard link: no extra space). Identical bytes are stored once across the
household (hard links made after an upload is checked, never told to the
phone, so a phone learns nothing about another person's files it couldn't
see in Files).

**Edits** (V116, HEIC-ON-PHONE §2b and §6). A phone backs up the latest
edit of a photo as "<stem>-edited.jpg" beside the original. A new edit
names the bytes it takes the place of (``replaces_sha256``) and Revert
asks ``POST /remove``; both only when :func:`replaceable` holds: the name
is an edit's, this phone's backup wrote that file for this person in
this folder with exactly those bytes, and nobody changed it on the house
since. An original, a JPEG copy or any other file is never replaced or
removed.

**Limits.** Each person has one (:func:`ensure_limit`): by default the
smaller of 50 GB and a tenth of the free space when it is first needed,
stored so it never changes silently; an admin changes it. It counts the
person's photos and videos together, wherever each landed. The house
always keeps :func:`reserve_bytes` free on the disk a file goes to. One file is at most
:data:`MAX_FILE_BYTES`; a phone has at most :data:`MAX_OPEN_UPLOADS`
uploads open and makes at most :data:`RATE_PER_MINUTE` requests a minute.

Files are stored exactly as the phone sent them and never opened, run or
converted here (Photos makes its thumbnails as it does for any picture).
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import logging
import os
import re
import secrets
import shutil
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Optional

import anyio
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import text

from domovoi import chat_access
from domovoi.media_understanding.catalog import VIDEO_EXTENSIONS as CATALOG_VIDEO_EXTENSIONS
from domovoi.admin_auth import (
    check_admin_request,
    require_admin_mutation,
    require_device_after_setup,
    require_device_read,
)
from domovoi.signin_first import SignInBeforeBodyRoute
from web.backend.api import listing_cache
from web.backend.api.csrf_guard import require_requested_with
from web.backend.api.files_security import core_library, safe_join
from web.backend.db import session_scope

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/phone-backup", tags=["phone-backup"], route_class=SignInBeforeBodyRoute)

GiB = 1024 ** 3
MiB = 1024 ** 2

#: The folder inside Pictures (and inside Videos) that holds every phone's backup.
BACKUP_DIR = "Phone backups"
#: Where uploads wait until they are finished (hidden: a leading dot, and
#: the Files listing's part-file prefix). One in each folder, so a
#: finished file is moved, never copied, to its place.
STAGING_DIR = ".domovoi-upload-staging"
PICTURES_LIBRARY = "core:pictures"
VIDEOS_LIBRARY = "core:videos"
#: The two places a backed-up file can go (V109 ``library``), their Files
#: library and the name people read.
PICTURES = "pictures"
VIDEOS = "videos"
LIBRARIES: dict[str, str] = {PICTURES: PICTURES_LIBRARY, VIDEOS: VIDEOS_LIBRARY}
LIBRARY_LABELS: dict[str, str] = {PICTURES: "Pictures", VIDEOS: "Videos"}

#: The largest chunk one PUT may carry (web/backend/middleware.py and
#: domovoi/transport_guard.py allow this plus a little on the route).
CHUNK_MAX = 16 * MiB
#: The largest file a phone may back up.
MAX_FILE_BYTES = 20 * GiB
#: Files in one /check.
MAX_CHECK_FILES = 500
#: Folders one phone may back up.
MAX_FOLDERS = 50
#: Backed-up file rows one person may have (their open uploads count too).
#: 200,000 is about 15 years of 40 photos a day; no real library is near it,
#: and it stops a phone making unbounded rows and links without any bytes.
MAX_FILES_PER_PERSON = 200_000
#: Unfinished uploads one phone may have open at once.
MAX_OPEN_UPLOADS = 4
#: An upload nobody touched for this long is dropped (its bytes deleted).
STALE_UPLOAD_SEC = 7 * 24 * 3600
#: Requests one phone may make a minute (all routes but the chunk PUT,
#: whose size already paces it).
RATE_PER_MINUTE = 240
#: Folder depth and path length inside one backed-up folder.
MAX_DEPTH = 24
MAX_PATH_CHARS = 1024

#: The default limit: the smaller of this and a tenth of the free space.
DEFAULT_LIMIT_CAP = 50 * GiB
DEFAULT_LIMIT_SHARE = 0.10
#: The house always keeps the larger of these free.
RESERVE_MIN = 5 * GiB
RESERVE_SHARE = 0.05

#: How often a person's manifest is checked against the disk (a file
#: deleted or moved in Files stops counting, and is backed up again).
RECONCILE_EVERY_SEC = 600.0

LIMIT_PLACE = "Settings → Household → People"

#: Patched by tests.
_disk_usage = shutil.disk_usage

#: A chunk bigger than this is hashed in a worker thread (a smaller one
#: costs less than the hand-over).
HASH_ON_LOOP_MAX = 1 * MiB


async def _off(fn: Any, *args: Any) -> Any:
    """``fn(*args)`` in a worker thread. Every disk call these routes make
    goes through one: on a busy or slow disk a single ``stat`` or
    ``disk_usage`` can take seconds, and on the loop that stops the whole
    server (the watchdog then restarts it)."""
    return await anyio.to_thread.run_sync(functools.partial(fn, *args))


# ─── Refusals ────────────────────────────────────────────────────────────


class BackupRefused(HTTPException):
    """``{"detail", "code", ...extra}``: the phone branches on ``code`` and
    shows ``detail`` as written."""

    def __init__(self, status: int, code: str, detail: str, **extra: Any) -> None:
        super().__init__(status_code=status, detail=detail)
        self.code = code
        self.extra = extra


def refusal_response(exc: BackupRefused) -> JSONResponse:
    headers = None
    if exc.code == "slow_down":
        headers = {"Retry-After": str(exc.extra.get("retry_after", 30))}
    return JSONResponse(status_code=exc.status_code,
                        content={"detail": exc.detail, "code": exc.code, **exc.extra}, headers=headers)


def fmt_size(n: int) -> str:
    """"50 GB", "1.5 GB", "300 MB": the size words people read."""
    if n >= GiB:
        v = n / GiB
        return f"{v:.0f} GB" if v >= 10 or abs(v - round(v)) < 0.05 else f"{v:.1f} GB"
    return f"{max(1, round(n / MiB))} MB"


def limit_message(limit_bytes: int) -> str:
    return (f"You've reached your {fmt_size(limit_bytes)} phone backup limit. "
            f"An admin can change it in {LIMIT_PLACE}.")


def files_limit_message() -> str:
    # No setting changes this cap, so the sentence names none.
    return (f"You've reached the most files the house backs up for one person "
            f"({MAX_FILES_PER_PERSON:,}), so new files aren't backed up.")


# ─── Who is asking ───────────────────────────────────────────────────────


@dataclass(frozen=True)
class Caller:
    device_id: str
    device_name: str
    person_id: int
    person_name: str


def came_from_away(request: Request) -> bool:
    """A request the away bridge built (the phone is away, over Tor), or one
    carrying the away hop's headers."""
    if chat_access.proven_device(request) is not None:
        return True
    return bool(request.headers.get(chat_access.AWAY_DEVICE_HEADER)
                or request.headers.get(chat_access.AWAY_BRIDGE_HEADER))


async def backup_caller(request: Request) -> Caller:
    """The paired phone this request is, or a plain refusal. The household
    tier has already let it in (the route's dependencies)."""
    if came_from_away(request):
        raise BackupRefused(403, "away", "Phone backup works only at home. It starts again when this "
                                         "phone is back on your home Wi-Fi.")
    key = (request.headers.get(chat_access.DEVICE_KEY_HEADER) or "").strip()
    if not key:
        if any(n == chat_access.DEVICE_KEY_COOKIE or n.startswith(chat_access.DEVICE_KEY_COOKIE + "-")
               for n in request.cookies):
            raise BackupRefused(403, "phones_only", "Phone backup is for the Domovoi phone app, not a browser.")
        raise BackupRefused(403, "not_paired", "Only a paired phone can back up. Pair this phone with the "
                                               "house in the Domovoi app first.")
    async with session_scope() as s:
        found = await chat_access.device_for_key(s, key[:200])
        if found is None:
            raise BackupRefused(403, "not_paired", "Only a paired phone can back up. Pair this phone with "
                                                   "the house in the Domovoi app first.")
        device_id, shared_screen = found
        if shared_screen:
            raise BackupRefused(403, "shared_screen", "This device is a shared screen, so it can't back up. "
                                                      "Only a person's own phone can.")
        row = (await s.execute(text(
            "SELECT d.name, p.id, p.name FROM devices d LEFT JOIN people p ON p.id = d.owner_person_id "
            "WHERE d.device_id = :d"), {"d": device_id})).first()
    if row is None or row[1] is None:
        raise BackupRefused(409, "no_owner", "Choose who this phone belongs to first, then back up. "
                                             "It's in Settings → Household → Phones & browsers.")
    return Caller(device_id=device_id, device_name=str(row[0] or "Phone"),
                  person_id=int(row[1]), person_name=str(row[2] or "Someone"))


_RATE: dict[str, list[float]] = {}


def _rate(device_id: str) -> None:
    now = time.monotonic()
    hits = [t for t in _RATE.get(device_id, []) if now - t < 60.0]
    if len(hits) >= RATE_PER_MINUTE:
        raise BackupRefused(429, "slow_down", "Too many requests from this phone. It tries again shortly.",
                            retry_after=int(60 - (now - hits[0])) + 1)
    hits.append(now)
    _RATE[device_id] = hits
    if len(_RATE) > 10_000:
        _RATE.clear()


async def paced_caller(request: Request) -> Caller:
    caller = await backup_caller(request)
    _rate(caller.device_id)
    return caller


# The tiers. Writes also need X-Requested-With (WEB-6), as every app call has.
PHONE = [Depends(require_device_after_setup)]
PHONE_WRITE = [Depends(require_device_after_setup), Depends(require_requested_with)]


# ─── Where it goes, and how much room there is ───────────────────────────


def library_for(rel: str) -> str:
    """Where a backed-up file goes: :data:`VIDEOS` for a video, decided as
    the media catalogue decides it (``catalog.VIDEO_EXTENSIONS``, the
    name's extension), :data:`PICTURES` for everything else."""
    ext = os.path.splitext(PurePosixPath(rel).name)[1].lower()
    return VIDEOS if ext in CATALOG_VIDEO_EXTENSIONS else PICTURES


def _no_folder(lib: str) -> BackupRefused:
    if lib == VIDEOS:
        return BackupRefused(503, "no_videos_folder",
                             "The house has no Videos folder right now, so it can't take backups of "
                             "videos. An admin can set one in Settings → Household → Media folders.")
    return BackupRefused(503, "no_pictures_folder",
                         "The house has no Pictures folder right now, so it can't take backups. "
                         "An admin can set one in Settings → Household → Media folders.")


def library_root(lib: str) -> Path:
    """The folder ``lib`` is relative to, or a plain refusal."""
    found = core_library(LIBRARIES[lib])
    if found is None:
        raise _no_folder(lib)
    return found.root_path


def pictures_root() -> Path:
    return library_root(PICTURES)


def present_roots() -> dict[str, Path]:
    """Each backup folder that is there now (a missing one is left out)."""
    out: dict[str, Path] = {}
    for lib in LIBRARIES:
        try:
            out[lib] = library_root(lib)
        except BackupRefused:
            continue
    return out


async def _invalidate(*libs: str) -> None:
    """Drop the listings of ``libs`` (it deletes their kept files on disk)."""
    for lib in set(libs):
        await _off(listing_cache.invalidate, LIBRARIES[lib])


def reserve_bytes(total: int) -> int:
    """What the house always keeps free: 5 GB, or 5% of the disk if more."""
    return max(RESERVE_MIN, int(total * RESERVE_SHARE))


def disk(root: Path) -> dict[str, int]:
    try:
        u = _disk_usage(str(root))
    except OSError:
        return {"total_bytes": 0, "free_bytes": 0, "reserve_bytes": RESERVE_MIN, "available_bytes": 0}
    reserve = reserve_bytes(int(u.total))
    return {"total_bytes": int(u.total), "free_bytes": int(u.free), "reserve_bytes": reserve,
            "available_bytes": max(0, int(u.free) - reserve)}


def _assert_room(root: Path, need: int) -> None:
    d = disk(root)
    if d["free_bytes"] - need < d["reserve_bytes"]:
        raise BackupRefused(507, "house_full",
                            "The house is nearly out of space, so this wasn't backed up. An admin can make "
                            "room on the house.", available_bytes=d["available_bytes"])


# ─── Names ───────────────────────────────────────────────────────────────

_BAD_NAME_CHARS = re.compile(r'[\x00-\x1f\x7f<>:"/\\|?*]+')


def clean_dir_name(raw: str, fallback: str) -> str:
    """A person's, phone's or folder's name as one folder name on any host:
    no separators or characters Windows can't store, no leading or trailing
    space or dot, at most 60 characters, and never a reserved name."""
    from web.backend.api.files import upload_segment_problem

    name = _BAD_NAME_CHARS.sub(" ", raw or "")
    name = re.sub(r"\s+", " ", name).strip(" .")[:60].strip(" .")
    if not name or upload_segment_problem(name) is not None:
        name = fallback
    return name


def _unique(name: str, taken: set[str]) -> str:
    lowered = {t.casefold() for t in taken}
    if name.casefold() not in lowered:
        return name
    i = 2
    while f"{name} ({i})".casefold() in lowered:
        i += 1
    return f"{name} ({i})"


def check_rel_path(rel: str) -> list[str]:
    """A file's path inside its backed-up folder, as segments, or a 400.
    Every segment passes the Files upload rules (no '..', no separators in
    a name, no device or secret-shaped names, nothing Windows can't store)."""
    from web.backend.api.files import upload_segment_problem

    if not rel or len(rel) > MAX_PATH_CHARS or rel.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", rel):
        raise BackupRefused(400, "bad_name", f"{rel[:200]!r} can't be used as a file name on the house.")
    segs = rel.split("/")
    if len(segs) > MAX_DEPTH:
        raise BackupRefused(400, "bad_name", f"{rel[:200]!r} is too many folders deep.")
    for seg in segs:
        problem = upload_segment_problem(seg)
        if problem is not None:
            raise BackupRefused(400, "bad_name", f"{rel[:200]!r} can't be stored on the house: {problem}.")
    return segs


def rel_problem(rel: str) -> str | None:
    try:
        check_rel_path(rel)
    except BackupRefused as e:
        return str(e.detail)
    return None


def stamp_of(p: Path) -> str | None:
    """``inode:size:mtime_ns`` of a regular file (not a link), else None."""
    try:
        st = p.lstat()
    except OSError:
        return None
    import stat as stat_mod

    if not stat_mod.S_ISREG(st.st_mode):
        return None
    return f"{st.st_ino}:{st.st_size}:{st.st_mtime_ns}"


def _stored_path(root: Path, stored_rel: str) -> Path | None:
    try:
        p = (root / stored_rel).resolve(strict=False)
        p.relative_to(root)
    except (ValueError, OSError):
        return None
    return p


def _intact(root: Path | None, stored_rel: str, stamp: str) -> Path | None:
    """The stored file (``stored_rel`` inside ``root``, its backup folder),
    when it is still exactly the one written. None when the folder isn't
    there."""
    if root is None:
        return None
    p = _stored_path(root, stored_rel)
    if p is None or stamp_of(p) != stamp:
        return None
    return p


# ─── Limits and use ──────────────────────────────────────────────────────


async def ensure_limit(s: Any, person_id: int, root: Path) -> tuple[int, str]:
    """``(limit_bytes, set_by)``. The first time, the default is computed
    from the free space NOW and stored, so it never moves by itself."""
    row = (await s.execute(text("SELECT limit_bytes, set_by FROM phone_backup_limits WHERE person_id = :p"),
                           {"p": person_id})).first()
    if row is not None:
        return int(row[0]), str(row[1])
    default = await _off(default_limit, root)
    await s.execute(text("INSERT INTO phone_backup_limits (person_id, limit_bytes, set_by) "
                         "VALUES (:p, :b, 'default') ON CONFLICT (person_id) DO NOTHING"),
                    {"p": person_id, "b": default})
    row = (await s.execute(text("SELECT limit_bytes, set_by FROM phone_backup_limits WHERE person_id = :p"),
                           {"p": person_id})).first()
    return int(row[0]), str(row[1])


def default_limit(root: Path) -> int:
    free = disk(root)["free_bytes"]
    return int(min(DEFAULT_LIMIT_CAP, free * DEFAULT_LIMIT_SHARE))


_USED_SQL = (
    "SELECT COALESCE(SUM(size_bytes), 0) FROM ("
    " SELECT DISTINCT ON (f.sha256) f.size_bytes FROM phone_backup_files f"
    " JOIN phone_backup_folders fo ON fo.id = f.folder_id"
    " JOIN phone_backup_devices d ON d.id = fo.backup_device_id"
    " WHERE d.person_id = :p ORDER BY f.sha256) x"
)


async def used_bytes(s: Any, person_id: int) -> int:
    """What a person's backups take: each distinct content once (the same
    photo in two folders counts once)."""
    return int((await s.execute(text(_USED_SQL), {"p": person_id})).scalar_one())


async def pending_bytes(s: Any, person_id: int) -> int:
    """Open uploads of content the person hasn't backed up yet."""
    return int((await s.execute(text(
        "SELECT COALESCE(SUM(size_bytes), 0) FROM ("
        " SELECT DISTINCT ON (u.sha256, u.size_bytes) u.size_bytes FROM phone_backup_uploads u"
        " JOIN phone_backup_folders fo ON fo.id = u.folder_id"
        " JOIN phone_backup_devices d ON d.id = fo.backup_device_id"
        " WHERE d.person_id = :p AND NOT EXISTS ("
        "  SELECT 1 FROM phone_backup_files f JOIN phone_backup_folders fo2 ON fo2.id = f.folder_id"
        "  JOIN phone_backup_devices d2 ON d2.id = fo2.backup_device_id"
        "  WHERE d2.person_id = :p AND f.sha256 = u.sha256 AND f.size_bytes = u.size_bytes)"
        " ORDER BY u.sha256, u.size_bytes) x"), {"p": person_id})).scalar_one())


async def person_has_sha(s: Any, person_id: int, sha: str, size: int) -> bool:
    """The person already has these exact bytes: the hash AND the size match
    one of their files (the same rule as :func:`_person_copy`). Only then do
    an upload's bytes not count against the limit."""
    return (await s.execute(text(
        "SELECT 1 FROM phone_backup_files f JOIN phone_backup_folders fo ON fo.id = f.folder_id "
        "JOIN phone_backup_devices d ON d.id = fo.backup_device_id "
        "WHERE d.person_id = :p AND f.sha256 = :h AND f.size_bytes = :n LIMIT 1"),
        {"p": person_id, "h": sha, "n": size})).first() is not None


async def file_count(s: Any, person_id: int) -> int:
    """Manifest rows plus open uploads for a person (each becomes a row)."""
    rows = int((await s.execute(text(
        "SELECT COUNT(*) FROM phone_backup_files f JOIN phone_backup_folders fo ON fo.id = f.folder_id "
        "JOIN phone_backup_devices d ON d.id = fo.backup_device_id WHERE d.person_id = :p"),
        {"p": person_id})).scalar_one())
    open_up = int((await s.execute(text(
        "SELECT COUNT(*) FROM phone_backup_uploads u JOIN phone_backup_folders fo ON fo.id = u.folder_id "
        "JOIN phone_backup_devices d ON d.id = fo.backup_device_id WHERE d.person_id = :p"),
        {"p": person_id})).scalar_one())
    return rows + open_up


_RECONCILED: dict[int, float] = {}


async def reconcile(person_id: int, *, force: bool = False) -> int:
    """Drop manifest rows whose file is gone or changed (deleted or moved in
    Files): they stop counting toward the limit, and the phone backs them
    up again. At most every :data:`RECONCILE_EVERY_SEC` per person."""
    now = time.monotonic()
    if not force and now - _RECONCILED.get(person_id, -RECONCILE_EVERY_SEC) < RECONCILE_EVERY_SEC:
        return 0
    _RECONCILED[person_id] = now
    roots = await _off(present_roots)
    if not roots:
        return 0
    async with session_scope() as s:
        rows = (await s.execute(text(
            "SELECT f.id, f.stored_rel, f.stored_stamp, f.library FROM phone_backup_files f "
            "JOIN phone_backup_folders fo ON fo.id = f.folder_id "
            "JOIN phone_backup_devices d ON d.id = fo.backup_device_id WHERE d.person_id = :p"),
            {"p": person_id})).all()

    def _gone() -> list[int]:
        # A row whose folder isn't there now (a drive not mounted yet) is
        # kept: the folder may come back.
        return [int(r[0]) for r in rows if r[3] in roots and _intact(roots[r[3]], r[1], r[2]) is None]

    gone = await anyio.to_thread.run_sync(_gone)
    if gone:
        async with session_scope() as s:
            await s.execute(text("DELETE FROM phone_backup_files WHERE id = ANY(:ids)"), {"ids": gone})
        log.info("phone backup: %d backed-up file(s) of person %d are gone from the house", len(gone), person_id)
    return len(gone)


# ─── The phone's place on the house ──────────────────────────────────────


async def backup_device(s: Any, caller: Caller) -> tuple[int, str, str]:
    """``(id, person_dir, device_dir)`` for this phone and person, made the
    first time (names chosen once, unique on disk)."""
    q = "SELECT id, person_dir, device_dir FROM phone_backup_devices WHERE device_id = :d AND person_id = :p"
    row = (await s.execute(text(q), {"d": caller.device_id, "p": caller.person_id})).first()
    if row is not None:
        return int(row[0]), str(row[1]), str(row[2])
    await s.execute(text("SELECT pg_advisory_xact_lock(hashtext('phone_backup_devices'))"))
    row = (await s.execute(text(q), {"d": caller.device_id, "p": caller.person_id})).first()
    if row is not None:
        return int(row[0]), str(row[1]), str(row[2])
    mine = (await s.execute(text("SELECT person_dir FROM phone_backup_devices WHERE person_id = :p LIMIT 1"),
                            {"p": caller.person_id})).scalar_one_or_none()
    if mine is not None:
        person_dir = str(mine)
    else:
        others = {str(r[0]) for r in (await s.execute(text(
            "SELECT DISTINCT person_dir FROM phone_backup_devices WHERE person_id <> :p"),
            {"p": caller.person_id})).all()}
        person_dir = _unique(clean_dir_name(caller.person_name, f"Person {caller.person_id}"), others)
    siblings = {str(r[0]) for r in (await s.execute(text(
        "SELECT device_dir FROM phone_backup_devices WHERE person_id = :p"), {"p": caller.person_id})).all()}
    device_dir = _unique(clean_dir_name(caller.device_name, "Phone"), siblings)
    new_id = (await s.execute(text(
        "INSERT INTO phone_backup_devices (device_id, person_id, person_dir, device_dir) "
        "VALUES (:d, :p, :pd, :dd) RETURNING id"),
        {"d": caller.device_id, "p": caller.person_id, "pd": person_dir, "dd": device_dir})).scalar_one()
    return int(new_id), person_dir, device_dir


@dataclass(frozen=True)
class Folder:
    id: int
    phone_key: str
    label: str
    parts: tuple[str, ...]      # BACKUP_DIR, person, device, folder

    @property
    def rel(self) -> str:
        return "/".join(self.parts)


async def folder_for(s: Any, caller: Caller, folder_id: int) -> Folder:
    """The caller's own folder, or 404 (another phone's or person's folder
    is not addressable)."""
    row = (await s.execute(text(
        "SELECT fo.id, fo.phone_key, fo.label, fo.dir_name, d.person_dir, d.device_dir "
        "FROM phone_backup_folders fo JOIN phone_backup_devices d ON d.id = fo.backup_device_id "
        "WHERE fo.id = :f AND d.device_id = :d AND d.person_id = :p"),
        {"f": int(folder_id), "d": caller.device_id, "p": caller.person_id})).first()
    if row is None:
        raise BackupRefused(404, "no_folder", "That backup folder isn't this phone's. Choose the folders again.")
    return Folder(int(row[0]), str(row[1]), str(row[2]), (BACKUP_DIR, str(row[4]), str(row[5]), str(row[3])))


def house_path(parts: tuple[str, ...] | list[str], lib: str = PICTURES) -> str:
    return " › ".join([LIBRARY_LABELS[lib], *parts])


# ─── Placing a file (sync: a worker thread) ──────────────────────────────


def _make_dirs(root: Path, parts: list[str]) -> Path:
    from web.backend.api.files import make_upload_parents

    safe_join(root, "/".join(parts))        # containment, private folders
    return make_upload_parents(root, root, parts)


def staging_dir(root: Path) -> Path:
    """The staging folder in ``root`` (Pictures or Videos), made if needed."""
    d = _make_dirs(root, [BACKUP_DIR]) / STAGING_DIR
    d.mkdir(exist_ok=True)
    return d


def _reserve(dirpath: Path, name: str) -> Path:
    from web.backend.api.files import _reserve_unique

    return _reserve_unique(dirpath, name)


class _PartChanged(OSError):
    """The staged part is no longer the file finish checked."""


def _move_checked(part: Path, dest: Path, part_stamp: str | None) -> None:
    """``os.replace(part, dest)``, holding the file to ``part_stamp`` (the
    stamp finish checked, R8M-ARCHIVES-2): before the move the part must
    still be that file, and after it ``dest`` must be the same inode. Raises
    :class:`_PartChanged` otherwise; the caller undoes the move."""
    if part_stamp is not None and stamp_of(part) != part_stamp:
        raise _PartChanged("the staged file changed after it was checked")
    os.replace(part, dest)
    if part_stamp is not None:
        now = stamp_of(dest)
        if now is None or now.split(":", 1)[0] != part_stamp.split(":", 1)[0]:
            raise _PartChanged("the file placed is not the one checked")


def _part_changed() -> BackupRefused:
    return BackupRefused(422, "hash_mismatch", "The file changed or was damaged on the way. Start it again.")


@dataclass
class Placed:
    stored_rel: str
    stamp: str
    earlier_rel: str | None = None
    earlier_stamp: str | None = None


def place(root: Path, folder: Folder, segs: list[str], *, part: Path | None = None,
          link_from: Path | None = None, mtime: float | None = None,
          part_stamp: str | None = None) -> Placed:
    """Put ``part`` (moved) or a hard link to ``link_from`` at the file's
    place in ``root`` (the file's backup folder). A file already there is never overwritten: it is kept beside as
    "<name> (earlier).<ext>"; a folder or a link in the way makes the file
    land beside it as "<name> (1).<ext>". Raises OSError when a link can't
    be made (the caller falls back)."""
    dest_dir = _make_dirs(root, [*folder.parts, *segs[:-1]])
    dest = dest_dir / segs[-1]
    earlier: Path | None = None
    if dest.is_symlink() or (dest.exists() and not dest.is_file()):
        dest = _reserve(dest_dir, segs[-1])
    elif dest.exists():
        stem, suffix = PurePosixPath(segs[-1]).stem, PurePosixPath(segs[-1]).suffix
        earlier = _reserve(dest_dir, f"{stem} (earlier){suffix}")
        os.replace(dest, earlier)
    try:
        if link_from is not None:
            tmp = staging_dir(root) / f".link-{secrets.token_hex(8)}"
            os.link(link_from, tmp)
            os.replace(tmp, dest)
        else:
            assert part is not None
            _move_checked(part, dest, part_stamp)
            if mtime is not None:
                try:
                    os.utime(dest, (mtime, mtime))
                except OSError:
                    pass
    except OSError as e:
        changed = isinstance(e, _PartChanged)
        if earlier is not None:          # put things back as they were
            try:
                os.replace(earlier, dest)
            except OSError:
                pass
        elif changed and dest.exists() and stamp_of(dest) != part_stamp:
            dest.unlink(missing_ok=True)  # not the file checked: never kept or vouched for
        if changed:
            raise _part_changed() from None
        raise
    stamp = stamp_of(dest)
    if stamp is None:
        raise OSError("the file was not stored as a regular file")
    out = Placed(dest.relative_to(root).as_posix(), stamp)
    if earlier is not None:
        out.earlier_rel = earlier.relative_to(root).as_posix()
        out.earlier_stamp = stamp_of(earlier)
    return out


async def record(s: Any, folder: Folder, rel: str, sha: str, size: int, mtime_ms: int | None,
                 placed: Placed, previous: Any = None, *, lib: str = PICTURES) -> None:
    """The manifest row for ``rel``, stored in ``lib``'s folder. The row of
    its earlier version (other bytes) is kept under a '/'-prefixed key,
    pointing where that file now is: it still counts toward the limit, and
    the reconcile drops it once the file is gone. Its stamp is the one it
    was written with, so a file that is not that version is never taken
    for it."""
    if previous is not None and previous.sha256 != sha:
        if placed.earlier_rel and placed.earlier_stamp == previous.stored_stamp:
            where, where_lib = placed.earlier_rel, lib      # it was in the way, and moved aside
        else:
            where, where_lib = previous.stored_rel, previous.library
        if (where, where_lib) != (placed.stored_rel, lib):
            await s.execute(text(
                "INSERT INTO phone_backup_files (folder_id, rel_path, sha256, size_bytes, phone_mtime, "
                "stored_rel, stored_stamp, backed_up_at, library) "
                "VALUES (:f, :r, :h, :n, :m, :sr, :st, :at, :lib)"),
                {"f": folder.id, "r": "/earlier/" + secrets.token_hex(8), "h": previous.sha256,
                 "n": previous.size_bytes, "m": previous.phone_mtime, "sr": where,
                 "st": previous.stored_stamp, "at": previous.backed_up_at, "lib": where_lib})
    if placed.earlier_rel and placed.earlier_stamp:
        # A file moved aside must stay counted (R8M-ARCHIVES-9). On a folder
        # that ignores case, "a.jpg" and "A.jpg" are one place: the first
        # one's row (another path of this folder, same stamp) now points at
        # its "(earlier)" name instead of at bytes it no longer holds.
        await s.execute(text(
            "UPDATE phone_backup_files SET stored_rel = :e WHERE folder_id = :f AND rel_path <> :r "
            "AND library = :lib AND stored_stamp = :st AND lower(stored_rel) = lower(:orig)"),
            {"e": placed.earlier_rel, "f": folder.id, "r": rel, "lib": lib, "st": placed.earlier_stamp,
             "orig": placed.stored_rel})
    await s.execute(text(
        "INSERT INTO phone_backup_files (folder_id, rel_path, sha256, size_bytes, phone_mtime, stored_rel, "
        "stored_stamp, library) VALUES (:f, :r, :h, :n, CASE WHEN CAST(:m AS BIGINT) IS NULL THEN NULL "
        "ELSE to_timestamp(CAST(:m AS BIGINT) / 1000.0) END, :sr, :st, :lib) "
        "ON CONFLICT (folder_id, rel_path) DO UPDATE SET sha256 = EXCLUDED.sha256, "
        "size_bytes = EXCLUDED.size_bytes, phone_mtime = EXCLUDED.phone_mtime, "
        "stored_rel = EXCLUDED.stored_rel, stored_stamp = EXCLUDED.stored_stamp, "
        "library = EXCLUDED.library, backed_up_at = now()"),
        {"f": folder.id, "r": rel, "h": sha, "n": size, "m": mtime_ms, "sr": placed.stored_rel,
         "st": placed.stamp, "lib": lib})
    await s.execute(text(
        "UPDATE phone_backup_devices SET last_backup_at = now() WHERE id = "
        "(SELECT backup_device_id FROM phone_backup_folders WHERE id = :f)"), {"f": folder.id})


async def _manifest_row(s: Any, folder_id: int, rel: str) -> Any:
    return (await s.execute(text(
        "SELECT sha256, size_bytes, phone_mtime, stored_rel, stored_stamp, backed_up_at, library "
        "FROM phone_backup_files WHERE folder_id = :f AND rel_path = :r"), {"f": folder_id, "r": rel})).first()


# ─── Edits: the phone's own, replaced or removed (V116) ──────────────────

#: The end of an edit's stem: "IMG_1-edited.jpg" (any case).
EDIT_MARK = "-edited"


def is_edit_name(rel: str) -> bool:
    """Whether the last segment's stem ends in ``-edited`` (any case)."""
    stem = os.path.splitext(PurePosixPath(rel).name)[0]
    return stem.casefold().endswith(EDIT_MARK)


def not_replaceable(detail: str) -> BackupRefused:
    return BackupRefused(409, "not_replaceable", detail)


NOT_AN_EDIT = ("Only an edit (a name ending in -edited) can take the place of a backed-up file or be "
               "removed by a phone.")
NOT_THIS_EDIT = ("The house has no edit from this phone with those bytes under that name, so it was "
                 "left as it is.")
NOT_WRITTEN_HERE = "That file wasn't put there by this phone's backup, so the house keeps it as it is."
CHANGED_ON_HOUSE = ("That file was changed on the house since this phone backed it up, so the house "
                    "keeps it as it is.")


async def replaceable(s: Any, folder: Folder, rel: str, replaces: str) -> tuple[Any, Path]:
    """The manifest row and the stored file a phone may replace or remove,
    or ``409 not_replaceable``. All three must hold: (a) ``rel`` is an
    edit's name; (b) this phone's backup wrote it for this person in this
    folder (``folder`` is already the caller's own) with exactly the bytes
    ``replaces``; (c) the stored file is still the one it wrote (its stamp,
    as :func:`_intact` checks)."""
    if not is_edit_name(rel):
        raise not_replaceable(NOT_AN_EDIT)
    row = await _manifest_row(s, folder.id, rel)
    if row is None or row.sha256 != replaces:
        raise not_replaceable(NOT_THIS_EDIT)
    p = await _off(_intact, (await _off(present_roots)).get(row.library), row.stored_rel,
                   row.stored_stamp)
    if p is None:
        raise not_replaceable(CHANGED_ON_HOUSE)
    return row, p


async def freed_by(s: Any, person_id: int, folder_id: int, rel: str, row: Any) -> int:
    """What replacing ``row`` frees from the person's use: its size, unless
    the same bytes are also backed up elsewhere for them (use counts each
    distinct content once)."""
    other = (await s.execute(text(
        "SELECT 1 FROM phone_backup_files f JOIN phone_backup_folders fo ON fo.id = f.folder_id "
        "JOIN phone_backup_devices d ON d.id = fo.backup_device_id "
        "WHERE d.person_id = :p AND f.sha256 = :h AND NOT (f.folder_id = :f AND f.rel_path = :r) LIMIT 1"),
        {"p": person_id, "h": row.sha256, "f": folder_id, "r": rel})).first()
    return 0 if other is not None else int(row.size_bytes)


def place_over(root: Path, target: Path, stamp: str, *, part: Path | None = None,
               link_from: Path | None = None, mtime: float | None = None,
               part_stamp: str | None = None) -> Placed:
    """Put ``part`` (moved) or a hard link to ``link_from`` in the place of
    ``target``, the phone's own edit, with no "(earlier)" file. Only this
    name changes: a hard link of the old bytes elsewhere (dedupe) stays as
    it is. Raises :class:`BackupRefused` (not_replaceable) when ``target``
    is no longer exactly the file written (``stamp``)."""
    if stamp_of(target) != stamp:
        raise not_replaceable(CHANGED_ON_HOUSE)
    if link_from is not None:
        tmp = staging_dir(root) / f".link-{secrets.token_hex(8)}"
        os.link(link_from, tmp)
        try:
            os.replace(tmp, target)
        except OSError:
            tmp.unlink(missing_ok=True)
            raise
    else:
        assert part is not None
        try:
            _move_checked(part, target, part_stamp)
        except _PartChanged:
            if stamp_of(target) != stamp:
                target.unlink(missing_ok=True)  # not the file checked: never kept or vouched for
            raise _part_changed() from None
        if mtime is not None:
            try:
                os.utime(target, (mtime, mtime))
            except OSError:
                pass
    new_stamp = stamp_of(target)
    if new_stamp is None:
        raise OSError("the file was not stored as a regular file")
    return Placed(target.relative_to(root).as_posix(), new_stamp)


# ─── Routes: status and folders ──────────────────────────────────────────


@router.get("/status", dependencies=PHONE)
async def status(request: Request) -> dict[str, Any]:
    """Everything the phone's backup screen shows before it starts."""
    caller = await paced_caller(request)
    pictures = await _off(pictures_root)
    await reconcile(caller.person_id)
    async with session_scope() as s:
        bid, person_dir, device_dir = await backup_device(s, caller)
        limit, set_by = await ensure_limit(s, caller.person_id, pictures)
        used = await used_bytes(s, caller.person_id)
        folders = (await s.execute(text(
            "SELECT fo.id, fo.phone_key, fo.label, fo.dir_name, COUNT(f.id), COALESCE(SUM(f.size_bytes), 0), "
            "MAX(f.backed_up_at) FROM phone_backup_folders fo LEFT JOIN phone_backup_files f "
            "ON f.folder_id = fo.id AND f.rel_path NOT LIKE '/%' WHERE fo.backup_device_id = :b "
            "GROUP BY fo.id ORDER BY fo.id"), {"b": bid})).all()
        last = (await s.execute(text("SELECT last_backup_at FROM phone_backup_devices WHERE id = :b"),
                                {"b": bid})).scalar_one_or_none()
    d = await _off(disk, pictures)
    videos = (await _off(present_roots)).get(VIDEOS)
    videos_disk = await _off(disk, videos) if videos is not None else None

    def vpath(parts: list[str]) -> str | None:
        return house_path(parts, VIDEOS) if videos is not None else None

    return {
        "allowed": True,
        "person": {"id": caller.person_id, "name": caller.person_name},
        "device_name": caller.device_name,
        # Photos and every other file; videos (null: no Videos folder now,
        # so videos are refused with no_videos_folder).
        "house_path": house_path([BACKUP_DIR, person_dir, device_dir]),
        "videos_house_path": vpath([BACKUP_DIR, person_dir, device_dir]),
        "limit_bytes": limit,
        "limit_set_by": set_by,
        "used_bytes": used,
        "left_bytes": max(0, limit - used),
        "limit_reached": used >= limit,
        "limit_message": limit_message(limit) if used >= limit else None,
        "house_disk": d,
        "videos_disk": videos_disk,
        "last_backup_at": last.isoformat() if last else None,
        "folders": [{"id": int(r[0]), "key": r[1], "label": r[2],
                     "house_path": house_path([BACKUP_DIR, person_dir, device_dir, r[3]]),
                     "videos_house_path": vpath([BACKUP_DIR, person_dir, device_dir, r[3]]),
                     "files": int(r[4]), "bytes": int(r[5]),
                     "last_backup_at": r[6].isoformat() if r[6] else None} for r in folders],
        "rules": {"chunk_max_bytes": CHUNK_MAX, "max_file_bytes": MAX_FILE_BYTES,
                  "max_check_files": MAX_CHECK_FILES, "max_folders": MAX_FOLDERS,
                  "max_open_uploads": MAX_OPEN_UPLOADS},
    }


class FolderIn(BaseModel):
    #: The phone's own stable key for the folder (an Android folder pick's
    #: id, "ios-photos" for the iPhone's Photos library). Never a path on
    #: the house.
    key: str = Field(..., min_length=1, max_length=200)
    #: What the folder is called on the house ("Camera").
    label: str = Field(..., min_length=1, max_length=120)


@router.post("/folders", dependencies=PHONE_WRITE)
async def add_folder(request: Request, body: FolderIn) -> dict[str, Any]:
    """Add a folder to back up (the same key again: the same folder)."""
    caller = await paced_caller(request)
    pictures = await _off(pictures_root)
    async with session_scope() as s:
        bid, person_dir, device_dir = await backup_device(s, caller)
        row = (await s.execute(text(
            "SELECT id, label, dir_name FROM phone_backup_folders WHERE backup_device_id = :b AND phone_key = :k"),
            {"b": bid, "k": body.key})).first()
        if row is None:
            await s.execute(text("SELECT pg_advisory_xact_lock(hashtext('phone_backup_folders'), :b)"), {"b": bid})
            taken = {str(r[0]) for r in (await s.execute(text(
                "SELECT dir_name FROM phone_backup_folders WHERE backup_device_id = :b"), {"b": bid})).all()}
            if len(taken) >= MAX_FOLDERS:
                raise BackupRefused(409, "too_many_folders",
                                    f"A phone can back up at most {MAX_FOLDERS} folders.")
            dir_name = _unique(clean_dir_name(body.label, "Folder"), taken)
            label = re.sub(r"\s+", " ", _BAD_NAME_CHARS.sub(" ", body.label)).strip()[:120] or dir_name
            new = (await s.execute(text(
                "INSERT INTO phone_backup_folders (backup_device_id, phone_key, label, dir_name) "
                "VALUES (:b, :k, :l, :d) ON CONFLICT (backup_device_id, phone_key) DO NOTHING RETURNING id"),
                {"b": bid, "k": body.key, "l": label, "d": dir_name})).scalar_one_or_none()
            row = (await s.execute(text(
                "SELECT id, label, dir_name FROM phone_backup_folders WHERE backup_device_id = :b "
                "AND phone_key = :k"), {"b": bid, "k": body.key})).first()
            created = new is not None
        else:
            created = False
    parts = [BACKUP_DIR, person_dir, device_dir, str(row[2])]
    await anyio.to_thread.run_sync(_make_dirs, pictures, parts)
    await _invalidate(PICTURES)
    # The folder's Videos side is made when its first video lands.
    return {"id": int(row[0]), "key": body.key, "label": row[1], "house_path": house_path(parts),
            "videos_house_path": house_path(parts, VIDEOS) if VIDEOS in await _off(present_roots) else None,
            "created": created}


# ─── Routes: check ───────────────────────────────────────────────────────

_SHA = re.compile(r"^[0-9a-f]{64}\Z")


class FileIn(BaseModel):
    #: The file's path inside the folder, "/"-separated ("2024/IMG_1.jpg").
    path: str = Field(..., min_length=1, max_length=MAX_PATH_CHARS)
    size: int = Field(..., ge=0)
    #: Its modification time on the phone, in milliseconds since 1970.
    mtime_ms: Optional[int] = Field(None, ge=0, le=32503680000000)
    sha256: str = Field(..., min_length=64, max_length=64)
    #: An edit only (V116): the sha256 of this phone's earlier edit at this
    #: path, which these bytes take the place of (no "(earlier)" file).
    replaces_sha256: Optional[str] = Field(None, min_length=64, max_length=64)


class CheckIn(BaseModel):
    folder_id: int
    files: list[FileIn] = Field(..., min_length=1, max_length=MAX_CHECK_FILES)


def _sha_or_400(sha: str) -> str:
    sha = sha.lower()
    if not _SHA.match(sha):
        raise BackupRefused(400, "bad_hash", "sha256 must be 64 hex characters.")
    return sha


@router.post("/check", dependencies=PHONE_WRITE)
async def check(request: Request, body: CheckIn) -> dict[str, Any]:
    """Which of these files the house still needs. ``linked`` files were
    copied on the house from this person's own backup of the same bytes.
    A file with ``replaces_sha256`` (an edit) is ``have``, ``upload`` with
    ``"replaces": true``, or ``refused`` with ``not_replaceable``."""
    caller = await paced_caller(request)
    pictures = await _off(pictures_root)
    roots = await _off(present_roots)
    await reconcile(caller.person_id)
    results: list[dict[str, Any]] = []
    linked: set[str] = set()
    async with session_scope() as s:
        folder = await folder_for(s, caller, body.folder_id)
        file_total = await file_count(s, caller.person_id)
        for f in body.files:
            sha = f.sha256.lower()
            replaces = f.replaces_sha256.lower() if f.replaces_sha256 is not None else None
            out: dict[str, Any] = {"path": f.path}
            problem = rel_problem(f.path)
            lib = library_for(f.path)
            if not _SHA.match(sha) or (replaces is not None and not _SHA.match(replaces)):
                out.update(status="refused", code="bad_hash", detail="sha256 must be 64 hex characters.")
            elif problem:
                out.update(status="refused", code="bad_name", detail=problem)
            elif f.size > MAX_FILE_BYTES:
                out.update(status="refused", code="too_big",
                           detail=f"Files over {fmt_size(MAX_FILE_BYTES)} aren't backed up.")
            elif lib not in roots:
                missing = _no_folder(lib)
                out.update(status="refused", code=missing.code, detail=str(missing.detail))
            else:
                mine = await _manifest_row(s, folder.id, f.path)
                if (mine is not None and mine.sha256 == sha and await anyio.to_thread.run_sync(
                        _intact, roots.get(mine.library), mine.stored_rel, mine.stored_stamp)):
                    out["status"] = "have"
                elif replaces is not None:
                    # An edit taking the place of this phone's earlier one:
                    # uploaded, never linked here (the finish replaces).
                    try:
                        await replaceable(s, folder, f.path, replaces)
                        out.update(status="upload", replaces=True)
                    except BackupRefused as e:
                        out.update(status="refused", code=e.code, detail=str(e.detail))
                elif file_total >= MAX_FILES_PER_PERSON:
                    # Every link makes a row (a changed path two: its old
                    # bytes are kept as an "earlier" row), so the cap is
                    # checked whatever is there now (R8F-PHONEBAK-2a).
                    out.update(status="refused", code="limit_reached", detail=files_limit_message(),
                               max_files=MAX_FILES_PER_PERSON)
                else:
                    source = await _person_copy(s, caller.person_id, sha, f.size, roots)
                    placed = None
                    if source is not None:
                        try:
                            placed = await anyio.to_thread.run_sync(functools.partial(
                                place, roots[lib], folder, check_rel_path(f.path), link_from=source))
                        except OSError:
                            placed = None       # another disk, say: the phone uploads it
                    if placed is not None:
                        await record(s, folder, f.path, sha, f.size, f.mtime_ms, placed, previous=mine, lib=lib)
                        out["status"] = "linked"
                        linked.add(lib)
                        file_total += 1 if mine is None else 2
                    else:
                        out["status"] = "upload"
            results.append(out)
        limit, _ = await ensure_limit(s, caller.person_id, pictures)
        used = await used_bytes(s, caller.person_id)
    if linked:
        await _invalidate(*linked)
    return {"files": results, "used_bytes": used, "limit_bytes": limit, "house_disk": await _off(disk, pictures)}


async def _copy_of(s: Any, sql: str, params: dict[str, Any], roots: dict[str, Path]) -> Path | None:
    """The first of the rows ``sql`` names (stored_rel, stored_stamp,
    library) still intact on the house, in Pictures or Videos."""
    rows = (await s.execute(text(sql), params)).all()
    for r in rows:
        p = await anyio.to_thread.run_sync(_intact, roots.get(r[2]), r[0], r[1])
        if p is not None:
            return p
    return None


async def _person_copy(s: Any, person_id: int, sha: str, size: int, roots: dict[str, Path]) -> Path | None:
    return await _copy_of(s, (
        "SELECT f.stored_rel, f.stored_stamp, f.library FROM phone_backup_files f "
        "JOIN phone_backup_folders fo ON fo.id = f.folder_id "
        "JOIN phone_backup_devices d ON d.id = fo.backup_device_id "
        "WHERE d.person_id = :p AND f.sha256 = :h AND f.size_bytes = :n LIMIT 5"),
        {"p": person_id, "h": sha, "n": size}, roots)


async def _household_copy(s: Any, sha: str, size: int, roots: dict[str, Path]) -> Path | None:
    return await _copy_of(s, (
        "SELECT stored_rel, stored_stamp, library FROM phone_backup_files "
        "WHERE sha256 = :h AND size_bytes = :n LIMIT 5"),
        {"h": sha, "n": size}, roots)


# ─── Routes: uploads ─────────────────────────────────────────────────────


class UploadIn(FileIn):
    folder_id: int


_LOCKS: dict[str, asyncio.Lock] = {}
#: upload id → (sha256 so far, bytes it has seen, the part file's stamp noted
#: after the last chunk was written): the running hash, so a finish doesn't
#: read the file again, but only while the file is still the one that was
#: written (R8M-ARCHIVES-2). Lost on a restart (finish then reads the file
#: once). An entry never outlives its upload row (R8M-ARCHIVES-8).
_HASHERS: dict[str, tuple[Any, int, str | None]] = {}


def _lock(upload_id: str) -> asyncio.Lock:
    lock = _LOCKS.get(upload_id)
    if lock is None:
        if len(_LOCKS) > 10_000:
            _LOCKS.clear()
        lock = _LOCKS[upload_id] = asyncio.Lock()
    return lock


def _upload_json(row: Any) -> dict[str, Any]:
    return {"upload_id": row.id, "received": int(row.received), "size": int(row.size_bytes),
            "chunk_max_bytes": CHUNK_MAX}


def _staging_if_there(root: Path | None) -> Path | None:
    """A backup folder's staging folder when it exists (never made here)."""
    if root is None:
        return None
    d = root / BACKUP_DIR / STAGING_DIR
    return d if d.is_dir() else None


def _unstage(root: Path | None, part_name: str) -> None:
    """Delete one part from ``root``'s staging folder, when it is there."""
    staging = _staging_if_there(root)
    if staging is not None:
        (staging / part_name).unlink(missing_ok=True)


async def _drop_stale(s: Any, device_id: str, roots: dict[str, Path]) -> None:
    stale = (await s.execute(text(
        "DELETE FROM phone_backup_uploads WHERE device_id = :d AND updated_at < now() - make_interval(secs => :w) "
        "RETURNING id, part_name, library"), {"d": device_id, "w": STALE_UPLOAD_SEC})).all()
    for r in stale:
        _HASHERS.pop(str(r[0]), None)
        await _off(_unstage, roots.get(str(r[2])), str(r[1]))
    # Bytes whose upload row went another way (its person was forgotten,
    # a crash between the two): at most once an hour, anything older than
    # the stale age that no upload names.
    global _SWEPT
    now = time.monotonic()
    if _SWEPT is not None and now - _SWEPT < 3600:
        return
    _SWEPT = now
    named = {str(r[0]) for r in (await s.execute(text("SELECT part_name FROM phone_backup_uploads"))).all()}
    # And a running hash whose row is gone (a cascade) has no one to ask for
    # it (R8M-ARCHIVES-8); a missing entry only means finish reads the file.
    for uid in [k for k in _HASHERS if f"{k}.part" not in named]:
        _HASHERS.pop(uid, None)

    def _sweep() -> None:
        cutoff = time.time() - STALE_UPLOAD_SEC
        for staging in {d for d in map(_staging_if_there, roots.values()) if d is not None}:
            for p in staging.iterdir():
                try:
                    if p.name not in named and p.is_file() and p.stat().st_mtime < cutoff:
                        p.unlink()
                except OSError:
                    continue

    await anyio.to_thread.run_sync(_sweep)


_SWEPT: float | None = None


@router.post("/uploads", dependencies=PHONE_WRITE)
async def begin_upload(request: Request, body: UploadIn) -> dict[str, Any]:
    """Start (or resume) one file. The same folder, path and sha256 again
    answers the same upload with how much of it already arrived (with
    ``replaces_sha256`` as sent this time: without it, a resumed edit
    finishes as a plain upload). An edit's ``replaces_sha256`` is checked
    here (``409 not_replaceable``) and again by the finish."""
    caller = await paced_caller(request)
    sha = _sha_or_400(body.sha256)
    replaces = _sha_or_400(body.replaces_sha256) if body.replaces_sha256 is not None else None
    check_rel_path(body.path)
    if body.size > MAX_FILE_BYTES:
        raise BackupRefused(413, "too_big", f"Files over {fmt_size(MAX_FILE_BYTES)} aren't backed up.",
                            max_file_bytes=MAX_FILE_BYTES)
    pictures = await _off(pictures_root)
    # Videos to the Videos folder, everything else to Pictures; the bytes
    # wait in that folder's own staging, so finishing is a move.
    lib = library_for(body.path)
    root = await _off(library_root, lib)
    staging = await _off(staging_dir, root)
    async with session_scope() as s:
        folder = await folder_for(s, caller, body.folder_id)
        replaced = (await replaceable(s, folder, body.path, replaces))[0] if replaces is not None else None
        await _drop_stale(s, caller.device_id, await _off(present_roots))
        row = (await s.execute(text(
            "SELECT id, received, size_bytes, part_name, library FROM phone_backup_uploads "
            "WHERE folder_id = :f AND rel_path = :r AND sha256 = :h"),
            {"f": folder.id, "r": body.path, "h": sha})).first()
        stored_replaces = None
        if row is not None:
            stored_replaces = (await s.execute(text(
                "SELECT replaces_sha256 FROM phone_backup_uploads WHERE id = :i"), {"i": row.id})).scalar_one_or_none()
        if row is not None and row.library != lib:
            # Staged for the other folder (an older house's choice): start again here.
            other = (await _off(present_roots)).get(row.library)
            await s.execute(text("DELETE FROM phone_backup_uploads WHERE id = :i"), {"i": row.id})
            _HASHERS.pop(row.id, None)
            await _off(_unstage, other, row.part_name)
            row = None
        if row is not None and int(row.size_bytes) == body.size and row.part_name:
            part = staging / row.part_name
            if not await _off(part.is_file):
                await anyio.to_thread.run_sync(lambda: open(part, "wb").close())
                await s.execute(text("UPDATE phone_backup_uploads SET received = 0, updated_at = now() "
                                     "WHERE id = :i"), {"i": row.id})
                _HASHERS.pop(row.id, None)
                row = (await s.execute(text("SELECT id, received, size_bytes FROM phone_backup_uploads "
                                            "WHERE id = :i"), {"i": row.id})).first()
            if stored_replaces is not None and replaces is None:
                # Admitted as "its size less the edit it replaces", and now
                # finishing as a plain upload that keeps the old edit: the
                # person's limit is checked again without the credit
                # (R8M-ARCHIVES-5). The upload is already in pending_bytes.
                if not await person_has_sha(s, caller.person_id, sha, body.size):
                    limit, _ = await ensure_limit(s, caller.person_id, pictures)
                    if await used_bytes(s, caller.person_id) + await pending_bytes(s, caller.person_id) > limit:
                        raise BackupRefused(403, "limit_reached", limit_message(limit), limit_bytes=limit,
                                            used_bytes=await used_bytes(s, caller.person_id), changed_by="admin")
            await s.execute(text("UPDATE phone_backup_uploads SET replaces_sha256 = :rh, updated_at = now() "
                                 "WHERE id = :i"), {"rh": replaces, "i": row.id})
            return {**_upload_json(row), "resumed": int(row.received) > 0}
        if row is not None:      # same content, a different size: a broken client; start again
            await s.execute(text("DELETE FROM phone_backup_uploads WHERE id = :i"), {"i": row.id})
            _HASHERS.pop(row.id, None)
            await _off(functools.partial((staging / row.part_name).unlink, missing_ok=True))
        open_count = int((await s.execute(text(
            "SELECT COUNT(*) FROM phone_backup_uploads WHERE device_id = :d"), {"d": caller.device_id})).scalar_one())
        if open_count >= MAX_OPEN_UPLOADS:
            raise BackupRefused(429, "too_many_uploads",
                                f"This phone already has {MAX_OPEN_UPLOADS} files on their way. Finish or "
                                "cancel one first.", retry_after=5)
        # Every new upload can end in a row (a changed path in two), so the
        # cap is checked for all of them; a resume answered above (R8F-PHONEBAK-2a).
        if await file_count(s, caller.person_id) >= MAX_FILES_PER_PERSON:
            raise BackupRefused(403, "limit_reached", files_limit_message(), max_files=MAX_FILES_PER_PERSON)
        limit, _ = await ensure_limit(s, caller.person_id, pictures)
        if not await person_has_sha(s, caller.person_id, sha, body.size):
            used = await used_bytes(s, caller.person_id)
            pending = await pending_bytes(s, caller.person_id)
            # An edit counts as its size less the edit it replaces.
            freed = await freed_by(s, caller.person_id, folder.id, body.path, replaced) if replaced else 0
            if used + pending + body.size - freed > limit:
                raise BackupRefused(403, "limit_reached", limit_message(limit), limit_bytes=limit,
                                    used_bytes=used, changed_by="admin")
        await _off(_assert_room, root, body.size)
        upload_id = secrets.token_urlsafe(18)
        part_name = f"{upload_id}.part"
        await anyio.to_thread.run_sync(lambda: open(staging / part_name, "xb").close())
        await s.execute(text(
            "INSERT INTO phone_backup_uploads (id, folder_id, device_id, rel_path, sha256, size_bytes, "
            "phone_mtime, part_name, library, replaces_sha256) VALUES (:i, :f, :d, :r, :h, :n, "
            "CASE WHEN CAST(:m AS BIGINT) IS NULL THEN NULL ELSE to_timestamp(CAST(:m AS BIGINT) / 1000.0) END, "
            ":p, :lib, :rh)"),
            {"i": upload_id, "f": folder.id, "d": caller.device_id, "r": body.path, "h": sha,
             "n": body.size, "m": body.mtime_ms, "p": part_name, "lib": lib, "rh": replaces})
    _HASHERS[upload_id] = (hashlib.sha256(), 0, await _off(stamp_of, staging / part_name))
    return {"upload_id": upload_id, "received": 0, "size": body.size, "chunk_max_bytes": CHUNK_MAX,
            "resumed": False}


async def _own_upload(s: Any, caller: Caller, upload_id: str) -> Any:
    row = (await s.execute(text(
        "SELECT id, folder_id, rel_path, sha256, size_bytes, received, part_name, library, replaces_sha256, "
        "CAST(EXTRACT(EPOCH FROM phone_mtime) * 1000 AS BIGINT) AS mtime_ms "
        "FROM phone_backup_uploads WHERE id = :i AND device_id = :d"),
        {"i": upload_id[:64], "d": caller.device_id})).first()
    if row is None:
        raise BackupRefused(404, "no_upload", "That upload isn't on the house any more. Start the file again.")
    return row


@router.get("/uploads/{upload_id}", dependencies=PHONE)
async def upload_state(request: Request, upload_id: str) -> dict[str, Any]:
    """How much of an upload arrived: where to resume."""
    caller = await paced_caller(request)
    async with session_scope() as s:
        row = await _own_upload(s, caller, upload_id)
    return _upload_json(row)


@router.put("/uploads/{upload_id}", dependencies=PHONE_WRITE)
async def put_chunk(request: Request, upload_id: str, offset: int = Query(..., ge=0)) -> dict[str, Any]:
    """One chunk; the body is the bytes. ``offset`` must be what the house
    has (``received``), else 409 with ``received``."""
    caller = await backup_caller(request)
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > CHUNK_MAX:
        raise BackupRefused(413, "chunk_too_big", f"A chunk can be at most {CHUNK_MAX} bytes.",
                            chunk_max_bytes=CHUNK_MAX)
    async with _lock(upload_id):
        async with session_scope() as s:
            row = await _own_upload(s, caller, upload_id)
        received, size = int(row.received), int(row.size_bytes)
        if offset != received:
            raise BackupRefused(409, "wrong_offset", "The house has a different amount of this file. "
                                                     "Go on from `received`.", received=received)
        room = min(CHUNK_MAX, size - received)
        data = bytearray()
        async for piece in request.stream():
            data += piece
            if len(data) > room:
                raise BackupRefused(413, "chunk_too_big", "This chunk goes past the end of the file, or is "
                                                          "bigger than a chunk may be.", received=received)
        if not data:
            return {"received": received, "size": size}
        root = await _off(library_root, row.library)
        await _off(_assert_room, root, len(data))
        part = await _off(staging_dir, root) / row.part_name

        def _write() -> tuple[str | None, str | None]:
            before = stamp_of(part)     # must be what the last chunk left (R8M-ARCHIVES-2)
            with open(part, "r+b") as f:
                f.seek(offset)
                f.write(data)
                f.truncate(offset + len(data))
            return before, stamp_of(part)   # what the file looks like now: finish trusts the hash only for this

        try:
            before, stamp = await anyio.to_thread.run_sync(_write)
        except FileNotFoundError:
            raise BackupRefused(404, "no_upload", "That upload isn't on the house any more. Start the file again.")
        except OSError as e:
            if getattr(e, "errno", None) == 28:
                raise BackupRefused(507, "house_full", "The house ran out of space, so this wasn't backed up.")
            raise BackupRefused(500, "write_failed", "The house couldn't write this file.")
        new = received + len(data)
        async with session_scope() as s:
            done = await s.execute(text("UPDATE phone_backup_uploads SET received = :n, updated_at = now() "
                                        "WHERE id = :i AND received = :o"),
                                   {"n": new, "i": upload_id, "o": received})
        # An entry is kept only for an upload row that is still there
        # (R8M-ARCHIVES-8): a chunk landing after the upload was deleted
        # must not put one back.
        # Taken out while it is updated (in a worker thread for a big
        # chunk): a request cut off half way leaves no half-counted hash,
        # and finish reads the file instead.
        hasher = _HASHERS.pop(upload_id, None)
        # The running hash goes on only while every chunk went into the same
        # file: a part replaced between two chunks (another file now at its
        # name) drops it, and finish reads the file instead (R8M-ARCHIVES-2).
        if done.rowcount and hasher is not None and hasher[1] == offset \
                and hasher[2] is not None and hasher[2] == before:
            if len(data) > HASH_ON_LOOP_MAX:
                await _off(hasher[0].update, data)
            else:
                hasher[0].update(data)
            _HASHERS[upload_id] = (hasher[0], new, stamp)
    return {"received": new, "size": size}


def _part_is_plain(part: Path, size: int) -> bool:
    """The staged part is a regular file (not a link), has one name only (a
    second name would let the bytes change through it), and is the declared
    size."""
    try:
        st = part.lstat()
    except OSError:
        return False
    import stat as stat_mod

    return stat_mod.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_size == size


def _hash_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for block in iter(lambda: f.read(4 * MiB), b""):
            h.update(block)
    return h.hexdigest()


@router.post("/uploads/{upload_id}/finish", dependencies=PHONE_WRITE)
async def finish_upload(request: Request, upload_id: str) -> dict[str, Any]:
    """Check the whole file against its sha256 and put it in place."""
    caller = await paced_caller(request)
    pictures = await _off(pictures_root)
    async with _lock(upload_id):
        async with session_scope() as s:
            row = await _own_upload(s, caller, upload_id)
            folder = await folder_for(s, caller, int(row.folder_id))
        lib = str(row.library)
        root = await _off(library_root, lib)
        roots = {**await _off(present_roots), lib: root}
        staging = await _off(staging_dir, root)
        size, received = int(row.size_bytes), int(row.received)
        if received != size:
            raise BackupRefused(409, "not_complete", "Not all of this file has arrived yet.", received=received)
        part = staging / row.part_name
        hasher = _HASHERS.pop(upload_id, None)
        # The bytes placed must be the bytes hashed (R8M-ARCHIVES-2): the
        # running hash stands in for reading the file only while the file is
        # the one that was written, by its stamp (inode, size, time) after
        # the last chunk; otherwise the file is read. A part that is not a
        # plain file of the declared size with no other name is refused.
        got = ""
        checked: str | None = None
        if await anyio.to_thread.run_sync(_part_is_plain, part, size):
            checked = await anyio.to_thread.run_sync(stamp_of, part)
            if hasher is not None and hasher[1] == size and hasher[2] is not None \
                    and hasher[2] == checked:
                got = hasher[0].hexdigest()
            else:
                try:
                    got = await anyio.to_thread.run_sync(_hash_file, part)
                except OSError:
                    got = ""
                if checked is None or await anyio.to_thread.run_sync(stamp_of, part) != checked:
                    got = ""            # changed while it was read
        if got != row.sha256 or checked is None:
            async with session_scope() as s:
                await s.execute(text("DELETE FROM phone_backup_uploads WHERE id = :i"), {"i": upload_id})
            await _off(functools.partial(part.unlink, missing_ok=True))
            raise BackupRefused(422, "hash_mismatch", "The file changed or was damaged on the way. "
                                                      "Start it again.")
        segs = check_rel_path(row.rel_path)
        mtime = (int(row.mtime_ms) / 1000.0) if row.mtime_ms is not None else None
        replaced = False
        async with session_scope() as s:
            previous = await _manifest_row(s, folder.id, row.rel_path)
            if previous is not None and previous.sha256 == row.sha256 and await anyio.to_thread.run_sync(
                    _intact, roots.get(previous.library), previous.stored_rel, previous.stored_stamp):
                placed = None                      # already there (a retried finish)
            elif row.replaces_sha256 is not None:
                # An edit in the place of this phone's earlier one: the
                # three conditions again, now. Refused, the upload stays
                # (the phone sends it again without replaces_sha256).
                try:
                    old, target = await replaceable(s, folder, row.rel_path, str(row.replaces_sha256))
                    if old.library != lib:
                        raise not_replaceable(NOT_THIS_EDIT)
                except BackupRefused:
                    if hasher is not None:
                        _HASHERS[upload_id] = hasher
                    raise
                source = await _household_copy(s, row.sha256, size, roots)
                placed = None
                try:
                    if source is not None:
                        try:
                            placed = await anyio.to_thread.run_sync(functools.partial(
                                place_over, root, target, old.stored_stamp, link_from=source))
                        except OSError:
                            placed = None
                    if placed is None:
                        placed = await anyio.to_thread.run_sync(functools.partial(
                            place_over, root, target, old.stored_stamp, part=part, mtime=mtime, part_stamp=checked))
                except BackupRefused:
                    if hasher is not None:
                        _HASHERS[upload_id] = hasher
                    raise
                except OSError as e:
                    if getattr(e, "errno", None) == 28:
                        raise BackupRefused(507, "house_full", "The house ran out of space, so this "
                                                               "wasn't backed up.")
                    raise BackupRefused(500, "write_failed", "The house couldn't store this file.")
                # The row now names the new bytes only: no "(earlier)" row.
                await record(s, folder, row.rel_path, row.sha256, size,
                             int(row.mtime_ms) if row.mtime_ms is not None else None, placed, lib=lib)
                replaced = True
            else:
                # The same bytes anywhere in the household's backups: a hard
                # link instead of a second copy. Never told to the phone.
                source = await _household_copy(s, row.sha256, size, roots)
                placed = None
                if source is not None:
                    try:
                        placed = await anyio.to_thread.run_sync(
                            lambda: place(root, folder, segs, link_from=source))
                    except OSError:
                        placed = None
                if placed is None:
                    try:
                        placed = await anyio.to_thread.run_sync(
                            lambda: place(root, folder, segs, part=part, mtime=mtime, part_stamp=checked))
                    except HTTPException:
                        raise
                    except OSError as e:
                        if getattr(e, "errno", None) == 28:
                            raise BackupRefused(507, "house_full", "The house ran out of space, so this "
                                                                   "wasn't backed up.")
                        raise BackupRefused(500, "write_failed", "The house couldn't store this file.")
                await record(s, folder, row.rel_path, row.sha256, size,
                             int(row.mtime_ms) if row.mtime_ms is not None else None, placed, previous=previous,
                             lib=lib)
            await s.execute(text("DELETE FROM phone_backup_uploads WHERE id = :i"), {"i": upload_id})
            stored, stored_lib = (placed.stored_rel, lib) if placed else (previous.stored_rel, previous.library)
            limit, _ = await ensure_limit(s, caller.person_id, pictures)
            used = await used_bytes(s, caller.person_id)
        await _off(functools.partial(part.unlink, missing_ok=True))
    await _invalidate(stored_lib)
    # ``stored`` is relative to ``library``'s folder (Pictures or Videos).
    return {"status": "saved", "stored": stored, "library": stored_lib,
            "house_path": house_path(stored.split("/"), stored_lib),
            "kept_earlier": bool(placed and placed.earlier_rel), "replaced": replaced,
            "used_bytes": used, "limit_bytes": limit}


class RemoveIn(BaseModel):
    folder_id: int
    #: The edit's path inside the folder, as it was backed up.
    path: str = Field(..., min_length=1, max_length=MAX_PATH_CHARS)
    #: The bytes the phone backed up there.
    sha256: str = Field(..., min_length=64, max_length=64)


@router.post("/remove", dependencies=PHONE_WRITE)
async def remove_edit(request: Request, body: RemoveIn) -> dict[str, Any]:
    """Revert: remove this phone's own edit (V116), under the same three
    conditions as a replace (:func:`replaceable`). ``404 no_file`` when
    nothing is there (a repeat call too); ``409 not_replaceable`` when a
    condition fails. An original, a copy or any other file is never
    removed; a hard link of the same bytes elsewhere stays."""
    caller = await paced_caller(request)
    sha = _sha_or_400(body.sha256)
    check_rel_path(body.path)
    pictures = await _off(pictures_root)
    if not is_edit_name(body.path):
        raise not_replaceable(NOT_AN_EDIT)
    no_file = BackupRefused(404, "no_file", "There's no backed-up edit there any more.")
    async with session_scope() as s:
        folder = await folder_for(s, caller, body.folder_id)
        await s.execute(text("SELECT pg_advisory_xact_lock(hashtext('phone_backup_remove'), :f)"),
                        {"f": folder.id})
        row = await _manifest_row(s, folder.id, body.path)
        if row is None:
            # A file there that this phone's backup didn't write (copied in
            # by hand, say) is kept, and said so; nothing there is a 404.
            here = (await _off(present_roots)).get(library_for(body.path))

            def _there() -> bool:
                p = _stored_path(here, "/".join([*folder.parts, body.path])) if here is not None else None
                return p is not None and (p.exists() or p.is_symlink())

            if await _off(_there):
                raise not_replaceable(NOT_WRITTEN_HERE)
            raise no_file
        if row.sha256 != sha:
            raise not_replaceable(NOT_THIS_EDIT)
        root = (await _off(present_roots)).get(row.library)
        if root is None:
            raise _no_folder(row.library)

        def _remove() -> str:
            p = _stored_path(root, row.stored_rel)
            if p is None:
                return "changed"
            if not p.exists() and not p.is_symlink():
                return "gone"
            if stamp_of(p) != row.stored_stamp:
                return "changed"
            p.unlink()
            return "removed"

        outcome = await anyio.to_thread.run_sync(_remove)
        if outcome == "changed":
            raise not_replaceable(CHANGED_ON_HOUSE)
        await s.execute(text("DELETE FROM phone_backup_files WHERE folder_id = :f AND rel_path = :r"),
                        {"f": folder.id, "r": body.path})
        limit, _ = await ensure_limit(s, caller.person_id, pictures)
        used = await used_bytes(s, caller.person_id)
    if outcome == "gone":
        # Deleted on the house already: the row is dropped, nothing removed.
        raise no_file
    await _invalidate(str(row.library))
    return {"status": "removed", "used_bytes": used, "limit_bytes": limit}


@router.delete("/uploads/{upload_id}", dependencies=PHONE_WRITE)
async def cancel_upload(request: Request, upload_id: str) -> dict[str, Any]:
    caller = await paced_caller(request)
    async with _lock(upload_id):
        async with session_scope() as s:
            row = await _own_upload(s, caller, upload_id)
            await s.execute(text("DELETE FROM phone_backup_uploads WHERE id = :i"), {"i": upload_id})
        _HASHERS.pop(upload_id, None)
        await _off(_unstage, (await _off(present_roots)).get(str(row.library)), row.part_name)
    return {"cancelled": True}


# ─── The household view and the limits ───────────────────────────────────


@router.get("/people", dependencies=[Depends(require_device_read)])
async def people(request: Request) -> dict[str, Any]:
    """Every person's phone backups: use, limit, phones and folders. The
    household's to read (backups are visible to everyone in the house);
    ``can_change_limits`` says whether the caller is an admin."""
    try:
        pictures: Path | None = await _off(pictures_root)
    except BackupRefused:
        pictures = None
    async with session_scope() as s:
        admin = await check_admin_request(request, s) == "ok"
        persons = (await s.execute(text(
            "SELECT p.id, p.name, l.limit_bytes, l.set_by FROM people p "
            "LEFT JOIN phone_backup_limits l ON l.person_id = p.id ORDER BY lower(p.name), p.id"))).all()
    for p in persons:
        await reconcile(int(p[0]))
    out = []
    async with session_scope() as s:
        for p in persons:
            pid = int(p[0])
            devices = (await s.execute(text(
                "SELECT d.id, d.device_dir, d.person_dir, d.last_backup_at, COALESCE(dv.name, d.device_dir) "
                "FROM phone_backup_devices d LEFT JOIN devices dv ON dv.device_id = d.device_id "
                "WHERE d.person_id = :p ORDER BY d.id"), {"p": pid})).all()
            phones = []
            for d in devices:
                folders = (await s.execute(text(
                    "SELECT fo.label, fo.dir_name, COUNT(f.id), COALESCE(SUM(f.size_bytes), 0) "
                    "FROM phone_backup_folders fo LEFT JOIN phone_backup_files f ON f.folder_id = fo.id "
                    "AND f.rel_path NOT LIKE '/%' WHERE fo.backup_device_id = :b GROUP BY fo.id ORDER BY fo.id"),
                    {"b": d[0]})).all()
                phones.append({
                    "name": d[4], "last_backup_at": d[3].isoformat() if d[3] else None,
                    "house_path": house_path([BACKUP_DIR, d[2], d[1]]),
                    "videos_house_path": house_path([BACKUP_DIR, d[2], d[1]], VIDEOS),
                    "files_path": "/".join([BACKUP_DIR, d[2], d[1]]),
                    "folders": [{"label": f[0], "files": int(f[2]), "bytes": int(f[3]),
                                 "house_path": house_path([BACKUP_DIR, d[2], d[1], f[1]])} for f in folders],
                })
            limit = int(p[2]) if p[2] is not None else (await _off(default_limit, pictures) if pictures else 0)
            out.append({"person_id": pid, "name": p[1], "used_bytes": await used_bytes(s, pid),
                        "limit_bytes": limit, "limit_set_by": p[3] or "default",
                        "limit_stored": p[2] is not None, "phones": phones})
    return {"people": out, "can_change_limits": admin,
            "house_disk": await _off(disk, pictures) if pictures else None,
            "files_library": PICTURES_LIBRARY, "files_path": BACKUP_DIR,
            "videos_files_library": VIDEOS_LIBRARY,
            "default_rule": "the smaller of 50 GB and a tenth of the house's free space when it's first set"}


class LimitIn(BaseModel):
    #: The new limit in bytes; null puts the default back (computed now).
    limit_bytes: Optional[int] = Field(None, ge=0, le=1024 ** 5)


@router.put("/people/{person_id}/limit", dependencies=[Depends(require_admin_mutation)])
async def set_limit(person_id: int, body: LimitIn) -> dict[str, Any]:
    """An admin sets a person's limit. Lowering it below what they already
    use deletes nothing: new files just wait until there is room."""
    async with session_scope() as s:
        if (await s.execute(text("SELECT 1 FROM people WHERE id = :p"), {"p": person_id})).first() is None:
            raise HTTPException(status_code=404, detail="person not found")
        if body.limit_bytes is None:
            value, set_by = await _off(default_limit, await _off(pictures_root)), "default"
        else:
            value, set_by = int(body.limit_bytes), "admin"
        await s.execute(text(
            "INSERT INTO phone_backup_limits (person_id, limit_bytes, set_by, set_at) VALUES (:p, :b, :w, now()) "
            "ON CONFLICT (person_id) DO UPDATE SET limit_bytes = EXCLUDED.limit_bytes, set_by = EXCLUDED.set_by, "
            "set_at = now()"), {"p": person_id, "b": value, "w": set_by})
        used = await used_bytes(s, person_id)
    return {"person_id": person_id, "limit_bytes": value, "limit_set_by": set_by, "used_bytes": used}
