"""Files → Compress to .zip and Extract here (1.6.0, plan item 12).

* ``POST /api/files/compress`` — files and folders of one folder into a
  new .zip beside them; with a password it is a WinZip AES-256 zip
  (:mod:`domovoi.zip_aes`), which Windows, 7-Zip and macOS open.
* ``GET /api/files/archive-info`` — what a .zip holds before it is
  unpacked: how many files, how big, whether it is locked with a password,
  or why it won't be unpacked.
* ``POST /api/files/extract`` — unpack a .zip into a new folder beside it
  (its own top folder when it has exactly one, else a folder named after
  it).

**Who may.** The Files write rules, exactly as an upload: the household
device tier, the per-device block, the admin tier for a removable drive,
and a library that is editable (``files._writable_library``). Reading a
zip's directory (``archive-info``) is a device read, like browsing.

**Extracting goes through SafeZip** (domovoi/doc_extract/safe.py, the
checks every document the chat reads goes through) with the Files limits
(``EXTRACT_LIMITS``): at most 5,000 parts and 20 GB, no part that inflates
1,000 times its packed size past 1 MB, every part read through a bounded
stream that stops a size that lies; no part whose name climbs out of the
folder (the whole zip is refused), links and devices skipped, names this
server can't store or that are secret-shaped (``.ssh``, ``.env``…) skipped
and listed. It needs the space: the unpacked size plus 512 MB must be free
on that disk first. Everything is unpacked into a hidden folder first and
moved into place only when every part checked out, so a wrong password,
a damaged part or a lie halfway through leaves nothing behind.

**A locked zip** (a password) can't be checked until it is unpacked: its
names and sizes can be read, its contents can't. The browse listing marks
one (``locked``), and Extract asks for the password.

**Passwords** go into the one request and are dropped: never logged, never
stored, never in an answer or an error.
"""

from __future__ import annotations

import logging
import os
import secrets
import shutil
import struct
import threading
import zipfile
from collections import OrderedDict
from pathlib import Path, PurePosixPath
from typing import Any, Optional

import anyio
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from domovoi.admin_auth import require_device, require_device_read
from domovoi.doc_extract import safe
from web.backend.api import listing_cache
from web.backend.api.csrf_guard import require_requested_with
from web.backend.api.files_security import (
    INDEXED_KINDS,
    has_sensitive_segment,
    is_sensitive_name,
    safe_join,
)

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/files", tags=["files"])

#: Free space left over after an extract or a compress, at least.
HEADROOM_BYTES = 512 * 1024 * 1024
MAX_MEMBERS = safe.EXTRACT_LIMITS.max_members
MAX_BYTES = safe.EXTRACT_LIMITS.max_unzipped
PASSWORD_MAX = 200
ZIP_NAME_DEFAULT = "Archive.zip"


def _gb(n: int) -> str:
    return f"{n / 1024 ** 3:.1f} GB"


def _password(pw: Optional[str]) -> Optional[str]:
    if pw is None or pw == "":
        return None
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in pw):
        raise HTTPException(status_code=400, detail="A password can't hold control characters.")
    return pw


# ─── locked? (the browse listing's flag) ─────────────────────────────────

_LOCKED: "OrderedDict[tuple[str, int, int], Optional[bool]]" = OrderedDict()
_LOCKED_MAX = 2048
_LOCKED_LOCK = threading.Lock()
#: The most of a zip's directory read to answer "locked?".
_CD_READ_MAX = 1024 * 1024


def _scan_locked(path: Path) -> Optional[bool]:
    """Whether any part of the zip at ``path`` has a password, from its
    central directory only (the end of the file); None when that can't be
    told cheaply (not a zip, damaged, a huge directory)."""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            tail_n = min(size, 65536 + 22)
            f.seek(size - tail_n)
            tail = f.read(tail_n)
            at = tail.rfind(b"PK\x05\x06")
            if at < 0 or at + 22 > len(tail):
                return None
            _sig, _d, _dcd, _n_here, n, cd_size, cd_off, _c = struct.unpack_from("<4sHHHHIIH", tail, at)
            if cd_off == 0xFFFFFFFF or cd_size == 0xFFFFFFFF or n == 0xFFFF:
                # Zip64: the stdlib reads it, once the end record says it is small.
                safe.precheck_zip(path, "zip", max_members=safe.EXTRACT_LIMITS.max_members * 4)
                with zipfile.ZipFile(path) as z:
                    infos = z.infolist()
                    if len(infos) > safe.EXTRACT_LIMITS.max_members * 4:
                        return None
                    return any(zi.flag_bits & 0x1 for zi in infos)
            if cd_size > _CD_READ_MAX or cd_off + cd_size > size:
                return None
            f.seek(cd_off)
            cd = f.read(cd_size)
    except (OSError, ValueError, zipfile.BadZipFile, struct.error, NotImplementedError, safe.Refused):
        return None
    i = 0
    while i + 46 <= len(cd):
        if cd[i:i + 4] != b"PK\x01\x02":
            return None
        flags = struct.unpack_from("<H", cd, i + 8)[0]
        if flags & 0x1:
            return True
        n_name, n_extra, n_comment = struct.unpack_from("<HHH", cd, i + 28)
        i += 46 + n_name + n_extra + n_comment
    return False


def zip_locked(path: Path) -> Optional[bool]:
    """:func:`_scan_locked`, remembered per (path, size, modified time)."""
    try:
        st = path.stat()
    except OSError:
        return None
    key = (str(path), st.st_size, st.st_mtime_ns)
    with _LOCKED_LOCK:
        if key in _LOCKED:
            _LOCKED.move_to_end(key)
            return _LOCKED[key]
    found = _scan_locked(path)
    with _LOCKED_LOCK:
        _LOCKED[key] = found
        while len(_LOCKED) > _LOCKED_MAX:
            _LOCKED.popitem(last=False)
    return found


def annotate_page(target: Path, page: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The browse page with ``locked`` on each .zip (copies: the listing's
    own rows are cached and shared)."""
    out = []
    for r in page:
        if not r.get("is_dir") and str(r.get("name", "")).lower().endswith(".zip"):
            r = dict(r, locked=zip_locked(target / r["name"]))
        out.append(r)
    return out


# ─── shared ──────────────────────────────────────────────────────────────


def _unique(parent: Path, name: str, *, is_dir: bool) -> Path:
    stem, suffix = (name, "") if is_dir else (Path(name).stem, Path(name).suffix)
    for i in range(10_001):
        cand = parent / (name if i == 0 else f"{stem} ({i}){suffix}")
        if not cand.exists() and not cand.is_symlink():
            return cand
    raise HTTPException(status_code=409, detail=f"{name}: no free name left")


async def _after_write(lib: Any, request: Request) -> bool:
    from web.backend.api.files import _trigger_reindex

    listing_cache.invalidate(lib.id)
    if lib.reindex_kind in INDEXED_KINDS:
        return await _trigger_reindex(lib.reindex_kind, request)
    return False


def _zip_file(root: Path, rel: str) -> Path:
    src = safe_join(root, rel)
    if (not src.is_file() or src.is_symlink() or not src.name.lower().endswith(".zip")
            or has_sensitive_segment(rel, src, root)):
        raise HTTPException(status_code=404, detail="That zip isn't there.")
    return src


# ─── the received mark (1.6.0, V113, security F1) ────────────────────────


async def _mark_compress(lib: Any, items: list[Path], final: Path) -> bool:
    """A zip made from a file received from a friend house, or from a
    folder or selection that holds one, is marked too: same friend, the
    worst item's flag."""
    from web.backend.api.files import _marks

    root = lib.root_path
    sources = [(lib.id, p.relative_to(root).as_posix()) for p in items]
    rel = final.relative_to(root).as_posix()
    return await _marks(lambda s, rf: rf.derive(s, sources, lib.id, rel))


async def _mark_extract(lib: Any, src: Path, final: Path) -> bool:
    """Every file unpacked from a marked zip is marked."""
    from web.backend.api.files import _marks

    root = lib.root_path
    zip_rel = src.relative_to(root).as_posix()

    def produced() -> dict[str, str]:
        # Each unpacked file checked for programs on its own (the Program
        # badge follows a program out of the zip: review of a5dddfa1c, 8).
        from domovoi.friend_houses import file_flags

        return {p.relative_to(root).as_posix(): file_flags.of_file(p)
                for p in final.rglob("*") if p.is_file() and not p.is_symlink()}

    async def go(s: Any, rf: Any) -> None:
        if await rf.lookup(s, lib.id, zip_rel) is None:
            return
        await rf.derive_into(s, lib.id, zip_rel, lib.id, await anyio.to_thread.run_sync(produced))

    return await _marks(go)


# ─── archive info ────────────────────────────────────────────────────────


class ArchiveInfo(BaseModel):
    files: int = 0
    bytes: int = 0
    #: Locked with a password: its contents can't be checked until unpacked.
    locked: bool = False
    #: Why it won't be unpacked, as a sentence; None when it can be.
    problem: Optional[str] = None


@router.get("/archive-info", response_model=ArchiveInfo, dependencies=[Depends(require_device_read)])
async def archive_info(library_id: str = Query(...), path: str = Query(...)) -> ArchiveInfo:
    from web.backend.api.files import _resolve_library

    lib = await _resolve_library(library_id)
    src = _zip_file(lib.root_path, path)

    def look() -> ArchiveInfo:
        try:
            with safe.SafeZip(src, "zip", limits=safe.EXTRACT_LIMITS, allow_encrypted=True) as z:
                for zi in z.zf.infolist():
                    z.member_path(zi)
                files = sum(1 for zi in z.zf.infolist() if not zi.is_dir())
                return ArchiveInfo(files=files, bytes=z.total, locked=z.encrypted)
        except safe.Refused as e:
            return ArchiveInfo(problem=str(e), locked=bool(zip_locked(src)))

    return await anyio.to_thread.run_sync(look)


# ─── extract ─────────────────────────────────────────────────────────────


class ExtractRequest(BaseModel):
    library_id: str
    path: str = Field(..., min_length=1, max_length=4096)
    password: Optional[str] = Field(None, max_length=PASSWORD_MAX)
    device_id: str = Field(..., min_length=3, max_length=64)


class ExtractResponse(BaseModel):
    #: The new folder, relative to the library.
    saved: str
    files: int
    bytes: int
    #: Parts left out, each with why (a link, a name this server can't store).
    skipped: list[str] = []
    reindex_triggered: bool = False


class _NeedPassword(Exception):
    pass


def _extract(src: Path, root: Path, password: Optional[str]) -> tuple[Path, int, int, list[str]]:
    from web.backend.api.files import upload_segment_problem

    parent = src.parent
    skipped: list[str] = []
    with safe.SafeZip(src, "zip", limits=safe.EXTRACT_LIMITS, allow_encrypted=True) as z:
        if z.encrypted and not password:
            raise _NeedPassword()
        free = shutil.disk_usage(parent).free
        if z.total + HEADROOM_BYTES > free:
            raise HTTPException(status_code=507, detail=(
                f"Not enough space: it unpacks to {_gb(z.total)} and {_gb(free)} is free on that disk."))
        plan: list[tuple[zipfile.ZipInfo, PurePosixPath]] = []
        seen: set[str] = set()
        for zi in z.zf.infolist():
            rel = z.member_path(zi)
            if rel is None:
                if not zi.is_dir() and not zi.filename.endswith("/"):
                    skipped.append(f"{zi.filename}: a link or a device, left out")
                continue
            problem = next((p for p in (upload_segment_problem(seg) for seg in rel.parts) if p), None)
            if problem is not None:
                skipped.append(f"{rel.as_posix()}: {problem}")
                continue
            key = rel.as_posix().lower()
            if key in seen:
                skipped.append(f"{rel.as_posix()}: in the zip twice, the first kept")
                continue
            seen.add(key)
            plan.append((zi, rel))
        if not plan:
            raise HTTPException(status_code=422, detail="That zip has nothing in it to unpack.")
        tops = {rel.parts[0] for _, rel in plan}
        one_top = len(tops) == 1 and all(len(rel.parts) > 1 for _, rel in plan)
        staging = parent / f".domovoi-extract-{secrets.token_hex(8)}"
        staging.mkdir()
        try:
            real_staging = staging.resolve()
            files = written = 0
            for zi, rel in plan:
                out = staging.joinpath(*rel.parts)
                out.parent.mkdir(parents=True, exist_ok=True)
                # Only folders this extract made are in the way: still, every
                # part is checked to land inside the hidden folder.
                if not out.parent.resolve().is_relative_to(real_staging):
                    raise safe.Refused("That zip tries to put files outside the folder it unpacks into, "
                                       "so Domovoi won't open it.")
                with open(out, "xb") as f:
                    for chunk in z.stream(zi, password):
                        f.write(chunk)
                        written += len(chunk)
                try:
                    import time as _t

                    ts = _t.mktime(zi.date_time + (0, 0, -1))
                    os.utime(out, (ts, ts))
                except (OverflowError, ValueError, OSError):
                    pass
                files += 1
            moved_from = staging / next(iter(tops)) if one_top else staging
            name = next(iter(tops)) if one_top else (src.stem or "Unpacked")
            final = _unique(parent, name, is_dir=True)
            os.rename(moved_from, final)
        finally:
            shutil.rmtree(staging, ignore_errors=True)
    if not final.resolve().is_relative_to(root):
        shutil.rmtree(final, ignore_errors=True)
        raise HTTPException(status_code=400, detail="That folder is outside the library.")
    return final, files, written, skipped


@router.post("/extract", response_model=ExtractResponse,
             dependencies=[Depends(require_requested_with), Depends(require_device)])
async def extract(request: Request, req: ExtractRequest) -> ExtractResponse:
    from web.backend.api.files import _writable_library

    lib = await _writable_library(request, req.library_id, req.device_id)
    src = _zip_file(lib.root_path, req.path)
    password = _password(req.password)
    try:
        final, files, written, skipped = await anyio.to_thread.run_sync(
            _extract, src, lib.root_path, password)
    except _NeedPassword:
        raise HTTPException(status_code=409, detail={
            "code": "password_needed", "message": "That zip is locked with a password. Type it to unpack."})
    except safe.WrongPassword:
        raise HTTPException(status_code=409, detail={
            "code": "wrong_password", "message": "That password doesn't open it."})
    except safe.Refused as e:
        raise HTTPException(status_code=422, detail=str(e))
    except OSError as e:
        from web.backend.api.files_security import os_error_detail

        raise HTTPException(status_code=500, detail=os_error_detail("couldn't unpack that zip", e))
    log.info("files: unpacked a zip into %s (%d files)", lib.id, files)
    if not await _mark_extract(lib, src, final):
        from web.backend.api.files import MARK_FAILED, _remove_made

        _remove_made(final)
        listing_cache.invalidate(lib.id)
        raise HTTPException(status_code=500, detail=MARK_FAILED)
    reindexed = await _after_write(lib, request)
    return ExtractResponse(saved=final.relative_to(lib.root_path).as_posix(), files=files, bytes=written,
                           skipped=skipped[:200], reindex_triggered=reindexed)


# ─── compress ────────────────────────────────────────────────────────────


class CompressRequest(BaseModel):
    library_id: str
    #: Files and folders of ONE folder; the zip is made in that folder.
    paths: list[str] = Field(..., min_length=1, max_length=1000)
    #: The zip's name; ".zip" is added when missing. Default: the one item's
    #: name, or "Archive.zip" for several.
    name: Optional[str] = Field(None, max_length=255)
    #: With a password: WinZip AES-256. Never logged or stored.
    password: Optional[str] = Field(None, max_length=PASSWORD_MAX)
    device_id: str = Field(..., min_length=3, max_length=64)


class CompressResponse(BaseModel):
    saved: str
    files: int
    bytes: int
    locked: bool
    reindex_triggered: bool = False


def _zip_name(req: CompressRequest, items: list[Path]) -> str:
    from web.backend.api.files import upload_segment_problem

    name = (req.name or "").strip()
    if not name:
        one = items[0]
        name = (one.name if one.is_dir() else (one.stem or one.name)) + ".zip" if len(items) == 1 \
            else ZIP_NAME_DEFAULT
    elif not name.lower().endswith(".zip"):
        name += ".zip"
    problem = upload_segment_problem(name)
    if problem is not None:
        raise HTTPException(status_code=400, detail=f"That name can't be used: {problem}.")
    return name


def _compress(items: list[Path], root: Path, parent: Path, name: str, password: Optional[str]) -> tuple[Path, int, int]:
    from domovoi import zip_aes
    from web.backend.api.files import _zip_members

    members: list[tuple[Path, str]] = []
    for item in items:
        if item.is_file():
            members.append((item, item.name))
        else:
            try:
                members += [(p, f"{item.name}/{a}") for p, a in _zip_members(item, root)]
            except HTTPException as e:
                if e.status_code != 404:       # an empty folder adds nothing
                    raise
        if len(members) > MAX_MEMBERS:
            raise HTTPException(status_code=413, detail=f"That's more than {MAX_MEMBERS:,} files for one zip.")
    if not members:
        raise HTTPException(status_code=422, detail="There's nothing in that to put in a zip.")
    total = 0
    for p, _a in members:
        try:
            total += p.stat().st_size
        except OSError:
            pass
    if total > MAX_BYTES:
        raise HTTPException(status_code=413, detail=f"That's more than {_gb(MAX_BYTES)} for one zip.")
    free = shutil.disk_usage(parent).free
    if total + HEADROOM_BYTES > free:
        raise HTTPException(status_code=507, detail=(
            f"Not enough space: the zip can be up to {_gb(total)} and {_gb(free)} is free on that disk."))
    tmp = parent / f".domovoi-zip-{secrets.token_hex(8)}.part"
    try:
        with open(tmp, "xb") as f:
            if password:
                w = zip_aes.AesZipWriter(f, password)
                for p, arc in members:
                    try:
                        w.add_file(p, arc)
                    except FileNotFoundError:
                        continue          # gone since the list was made
                w.close()
            else:
                zip_aes.write_plain_zip(f, members)
        final = _unique(parent, name, is_dir=False)
        os.rename(tmp, final)
    finally:
        tmp.unlink(missing_ok=True)
    return final, len(members), total


@router.post("/compress", response_model=CompressResponse,
             dependencies=[Depends(require_requested_with), Depends(require_device)])
async def compress(request: Request, req: CompressRequest) -> CompressResponse:
    from web.backend.api.files import _writable_library

    lib = await _writable_library(request, req.library_id, req.device_id)
    root = lib.root_path
    password = _password(req.password)
    items: list[Path] = []
    for rel in req.paths:
        p = safe_join(root, rel)
        if p == root:
            raise HTTPException(status_code=400, detail="A whole library can't go in a zip here.")
        if (not p.exists() or p.is_symlink() or is_sensitive_name(p.name)
                or has_sensitive_segment(rel, p, root)):
            raise HTTPException(status_code=404, detail=f"{rel}: not found")
        items.append(p)
    parents = {p.parent for p in items}
    if len(parents) != 1:
        raise HTTPException(status_code=400, detail="Pick files from one folder for a zip.")
    parent = parents.pop()
    name = _zip_name(req, items)
    final, files, total = await anyio.to_thread.run_sync(_compress, items, root, parent, name, password)
    log.info("files: made a zip in %s (%d files%s)", lib.id, files, ", with a password" if password else "")
    if not await _mark_compress(lib, items, final):
        from web.backend.api.files import MARK_FAILED, _remove_made

        _remove_made(final)
        listing_cache.invalidate(lib.id)
        raise HTTPException(status_code=500, detail=MARK_FAILED)
    reindexed = await _after_write(lib, request)
    return CompressResponse(saved=final.relative_to(root).as_posix(), files=files, bytes=total,
                            locked=bool(password), reindex_triggered=reindexed)
