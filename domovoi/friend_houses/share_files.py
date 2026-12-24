"""Files between friend houses (1.6.0, P3; design note 1.6.0/FRIEND-SHARES.md
section 2, the shared rules in section 3, security design read F1, F2, F7).

Built on the photos' plumbing (P2): the share records and the ``KIND_SHARE``
offer (:mod:`shares`, :mod:`share_wire`), the fast transfer
(:mod:`share_transfer`), the consent gates, the limits, pause and resume,
the events and the unread count. What files add:

**Sending** (Files ⋮ "Send to a friend", on every file and folder of every
Files tab, removable drives and plugin folders included: owner question
15). :func:`preview` is the sheet; :func:`send` records the share. Then,
in the background (:func:`prepare`), each item goes into the read-only
outbox (the helper's mount is ``ro``, security F3):

* a file: a hard link on the same disk, else a copy (free space checked
  first, keeping the floor); a JPEG, PNG or WebP is written without its
  location when the house setting says so (owner question 13,
  :mod:`location_strip`), never re-encoded;
* a folder: one zip, made with the house's own zip writer (no password),
  links, devices and secret-shaped names (the SafeZip list) left out and
  counted; its size is checked against the share limit before and after.

A file marked as received (:mod:`received_files`) never goes: a folder
or selection that holds one sends the rest and says how many were left
out; a request of only marked items is refused (409 ``received_item``).

**Receiving.** An offer is refused before anyone sees it when it is too
big for this house's limits (``too_big``) or the disk (``disk_full``, the
5% / 10 GB floor). Accepting is :func:`shares.accept` (owner question 16).
Auto-accept (owner question 4): off by default, an admin sets it per
friend up to N GB a share; never for a flagged item (a program, a locked
zip, a zip inside a zip, an old Office file) or a sender this house hasn't
allowed. Each finished file (:func:`land`) is re-hashed, checked for
programs again here (the check that counts, :mod:`file_flags`), named
cleanly and moved into ``Documents/From <friend>/``, mode 0644, never
opened, and marked as received.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import mimetypes
import os
import re
import secrets
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import text

from domovoi.friend_houses import direct_wire as dw
from domovoi.friend_houses import file_flags
from domovoi.friend_houses import location_strip as ls
from domovoi.friend_houses import photo_prep as pp
from domovoi.friend_houses import received_files as rf
from domovoi.friend_houses import share_wire as sw

log = logging.getLogger("domovoi.friend_houses.shares")

def received_left_out(n: int) -> str:
    from domovoi.friend_houses import photo_prep as pp

    return pp.received_left_out(n, "file", "files")


def secrets_left_out(n: int) -> str:
    return f"Left out: {n} {'file that looks' if n == 1 else 'files that look'} like passwords or keys."
TOO_MANY = "Too many files at once. Send fewer, or put them in a folder (it goes as one zip)."
NOTHING = "There's nothing in that to send."
CHECKS = "Domovoi checks the size and the type, not what's inside. {person} is responsible for what they send."
SAVED_TO = "Saved to: Documents → From {friend}"
FOLDER_NOTE = "{name} (made when you send)"
INSIDE_KEEPS = "Pictures inside a folder keep their location."
MAX_FOLDER_MEMBERS = 5000
#: One share's items: the 500-item cap of the offer.
MAX_ITEMS = sw.MAX_ITEMS
_TYPE_OK = re.compile(r"^[a-z0-9.+-]{1,40}/[a-z0-9.+-]{1,60}\Z")


def _shares():
    from domovoi.friend_houses import shares

    return shares


def _db():
    from domovoi.friend_houses import store

    return store.gated_session()  # level 0 of the lock order (store.py)


def _err(message: str, code: int = 409, reason: str | None = None) -> Exception:
    return _shares().ShareError(message, code, reason)


def type_of(name: str, *, folder: bool = False) -> str:
    if folder:
        return "application/zip"
    mime = (mimetypes.guess_type(name)[0] or "application/octet-stream").lower()
    return mime if _TYPE_OK.match(mime) else "application/octet-stream"


# ─── which libraries (every Files tab: owner question 15) ─────────────────


async def libraries() -> dict[str, Any]:
    """Every Files library by the id Files sends (``core:other`` for
    Other), freshly built: core, plugin folders, removable drives."""
    from web.backend.api.files_security import DOCUMENTS_LIBRARY_ID, build_libraries, other_view

    libs = await build_libraries()
    out = {lib.public_id: lib for lib in libs}
    docs = next((lib for lib in libs if lib.id == DOCUMENTS_LIBRARY_ID), None)
    if docs is not None:
        other = other_view(docs)
        out[other.public_id] = other
    return out


def documents_root() -> Path:
    """Where received files land: the Documents library (created when the
    house has none yet, as the Documents editor does on its first save)."""
    from domovoi.config import settings
    from web.backend.api.files_security import DOCUMENTS_LIBRARY_ID, core_library

    lib = core_library(DOCUMENTS_LIBRARY_ID)
    if lib is not None:
        return lib.root_path
    root = Path(str(settings.documents_dir)).expanduser().resolve(strict=False)
    root.mkdir(parents=True, exist_ok=True)
    return root


# ─── picking what goes ────────────────────────────────────────────────────


@dataclass
class Pick:
    library: Any
    rel: str
    path: Path
    folder: bool
    name: str
    size: int = 0
    flag: str = "none"
    location: str | None = None
    members: list[tuple[Path, str]] = field(default_factory=list)


@dataclass
class Picked:
    items: list[Pick]
    received: int = 0
    secrets: int = 0
    gone: list[str] = field(default_factory=list)

    @property
    def total(self) -> int:
        return sum(p.size for p in self.items)

    def left_out(self) -> list[str]:
        out = []
        if self.received:
            out.append(received_left_out(self.received))
        if self.secrets:
            out.append(secrets_left_out(self.secrets))
        return out


def _walk_folder(target: Path, root: Path, marked: set[str], base_rel: str) -> tuple[list[tuple[Path, str]], int, int]:
    """A folder's zip members: files only, never a link or a device, never
    a secret-shaped name or anything under one (the SafeZip list, counted),
    never a file marked as received (counted), never a private location.
    Sync (a worker thread)."""
    from web.backend.api.files_security import has_sensitive_segment, is_sensitive_name, private_path_check

    private = private_path_check()
    members: list[tuple[Path, str]] = []
    secrets_n = received_n = 0
    stack = [target]
    while stack:
        folder = stack.pop()
        try:
            entries = sorted(os.scandir(folder), key=lambda e: e.name)
        except OSError:
            continue
        for e in entries:
            p = Path(e.path)
            try:
                if e.is_symlink():
                    continue                      # links are left out
                if is_sensitive_name(e.name):
                    if e.is_file(follow_symlinks=False):
                        secrets_n += 1
                    else:
                        secrets_n += sum(1 for _ in _files_under(p))
                    continue
                real = p.resolve(strict=False)
                if private(real) or not real.is_relative_to(root):
                    continue
                arc = p.relative_to(target).as_posix()
                if has_sensitive_segment(arc, real, root, verify_names=False):
                    secrets_n += 1
                    continue
                if e.is_dir(follow_symlinks=False):
                    stack.append(p)
                    continue
                if not e.is_file(follow_symlinks=False):
                    continue                      # a device or a pipe
            except OSError:
                continue
            full = f"{base_rel}/{arc}" if base_rel else arc
            if rf.key(full) in marked:
                received_n += 1
                continue
            members.append((p, f"{target.name}/{arc}"))
            if len(members) > MAX_FOLDER_MEMBERS:
                raise ValueError("too many")
    return members, secrets_n, received_n


def _files_under(p: Path):
    for _dir, _dirs, files in os.walk(p):
        yield from files


async def pick(s: Any, items: list[dict[str, Any]], *, strip_on: bool) -> Picked:
    """Resolve what the person picked, through the Files rules (the same
    containment and the same withheld names as browsing), leaving out
    what came from a friend's house (F1)."""
    from fastapi import HTTPException
    from web.backend.api.files_security import has_sensitive_segment, is_sensitive_name, safe_join

    libs = await libraries()
    out = Picked([])
    seen: set[tuple[str, str]] = set()
    for it in items:
        lib = libs.get(str(it.get("library_id") or ""))
        if lib is None:
            raise _err("That folder isn't there any more.", 404)
        rel = str(it.get("path") or "").replace("\\", "/").strip("/")
        if not rel:
            raise _err("A whole library can't be sent. Pick files or folders in it.", 422)
        try:
            target = safe_join(lib.root_path, rel)
        except HTTPException:
            raise _err(f"{rel}: not found", 404) from None
        if target == lib.root_path or not target.exists() or target.is_symlink() \
                or is_sensitive_name(target.name) or has_sensitive_segment(rel, target, lib.root_path):
            raise _err(f"{rel}: not found", 404)
        rel = target.relative_to(lib.root_path).as_posix()
        if (lib.id, rel) in seen:
            continue
        seen.add((lib.id, rel))
        if target.is_dir():
            marked = {rf.key(m["rel_path"]) for m in await rf.under(s, lib.id, rel)}
            try:
                members, secrets_n, received_n = await asyncio.to_thread(
                    _walk_folder, target, lib.root_path.resolve(strict=False), marked, rel)
            except ValueError:
                raise _err(f"{target.name} holds more than {MAX_FOLDER_MEMBERS:,} files. Send a smaller "
                           "folder.", 413) from None
            out.secrets += secrets_n
            out.received += received_n
            if not members:
                out.gone.append(target.name)
                continue
            size = 0
            for p, _a in members:
                try:
                    size += p.stat().st_size
                except OSError:
                    pass
            flags = [file_flags.by_name(a) for _p, a in members]
            flags += ["nested" for _p, a in members if a.lower().endswith(".zip")]
            location = ls.KEEPS if await asyncio.to_thread(_any_picture, members) else None
            out.items.append(Pick(lib, rel, target, True, sw.shorten_name(f"{target.name}.zip"), size,
                                  file_flags.worst(*flags), location, members))
            continue
        if await rf.lookup(s, lib.id, rel) is not None:
            out.received += 1
            continue
        try:
            size = target.stat().st_size
        except OSError:
            raise _err(f"{rel}: not found", 404) from None
        flag = await asyncio.to_thread(file_flags.of_file, target, target.name)
        location = ls.line_for(target.name, strip_on=strip_on, head=await asyncio.to_thread(_head, target))
        if location == ls.REMOVED and not await asyncio.to_thread(_cleans, target, size):
            # The cleaner's own answer, so the sheet tells the truth: a .jpg
            # that is really something else, or too big, keeps its location.
            location = ls.KEEPS
        out.items.append(Pick(lib, rel, target, False, sw.shorten_name(target.name), size, flag, location))
    return out


def _head(path: Path) -> bytes:
    try:
        with path.open("rb") as f:
            return f.read(16)
    except OSError:
        return b""


def _any_picture(members: list) -> bool:
    """Whether any file in a folder is a picture or video (by name, else
    by its first bytes: a JPEG named ``holiday`` still carries its location)."""
    return any(ls.line_for(a, strip_on=False, head=_head(p)) for p, a in members)


def _cleans(path: Path, size: int) -> bool:
    """Whether the location can be taken out of this picture (sync)."""
    if size > ls.MAX_CLEAN_BYTES:
        return False
    try:
        ls.strip(path.read_bytes(), path.name)
        return True
    except (ls.CantClean, OSError, ValueError, IndexError):
        return False


async def held_for_faces(s: Any, p: Picked) -> list[int]:
    """Which picked items (by position) wait for an admin's OK, as photos
    do (R8-SHARE-4): with face recognition on, a picture sent as a file, or
    inside a folder, is checked like a photo. It goes at once only when the
    face check has scanned it and found no one marked as a child. A picture
    the house doesn't catalogue as a photo (Documents, a drive) can't be
    checked, so it waits too. Faces off: nothing is held."""
    from domovoi.media_understanding import faces, switches

    if not (await switches.read(s))["faces"]:
        return []

    def collect() -> list[tuple[int, Any, str]]:
        wanted: list[tuple[int, Any, str]] = []  # (position, library, rel path of one picture)
        for pos, x in enumerate(p.items):
            if x.folder:
                for path, _arc in x.members:
                    if ls.is_picture(path.name, _head(path)):
                        try:
                            wanted.append((pos, x.library, path.relative_to(x.library.root_path).as_posix()))
                        except ValueError:
                            wanted.append((pos, x.library, ""))
            elif ls.is_picture(x.path.name, _head(x.path)):
                wanted.append((pos, x.library, x.rel))
        return wanted

    wanted = await asyncio.to_thread(collect)
    held: set[int] = set()
    by_lib: dict[str, list[tuple[int, str]]] = {}
    for pos, lib, rel in wanted:
        if not rel:
            held.add(pos)
        else:
            by_lib.setdefault(lib.id, []).append((pos, rel))
    for lib_id, entries in by_lib.items():
        rows = (await s.execute(text(
            "SELECT id, rel_path FROM media_items WHERE library_id = :l AND kind = 'image' "
            "AND missing_since IS NULL AND rel_path = ANY(CAST(:r AS text[]))"),
            {"l": lib_id, "r": sorted({r for _p, r in entries})})).all()
        ids = {str(r[1]): int(r[0]) for r in rows}
        state = await faces.hold_states(s, list(ids.values()))
        for pos, rel in entries:
            if rel not in ids or state.get(ids[rel]) != "clear":
                held.add(pos)
    return sorted(held)


def _held_line(n: int) -> str:
    return (f"{pp.count(n, 'file holds', 'files hold')} pictures that haven't been checked for faces, or that "
            f"show someone marked as a child. An admin here checks {'it' if n == 1 else 'them'} before "
            f"{'it goes' if n == 1 else 'they go'}.")


def _fits(p: Picked, note: str) -> None:
    """The item list must fit one signed offer (63 KiB): else the send is
    refused with the sentence (FRIEND-SHARES 2.1)."""
    if len(p.items) > MAX_ITEMS:
        raise _err(TOO_MANY, 413, "too_many")
    items = tuple(sw.Item(x.name, type_of(x.name, folder=x.folder), x.size, x.flag) for x in p.items)
    try:
        sw.encode_offer(sw.Offer(bytes(16), "files", bytes(16), "x" * sw.PERSON_MAX_CHARS, items,
                                 sum(i.size for i in items), bytes(32), note))
    except sw.TooMany:
        raise _err(TOO_MANY, 413, "too_many") from None


def _clean_note(note: Any) -> str:
    if note is None:
        return ""
    if not isinstance(note, str):
        raise _err("The note is text.", 422)
    note = sw.clean(note)
    if len(note) > sw.NOTE_MAX_CHARS:
        raise _err(f"A note is at most {sw.NOTE_MAX_CHARS} characters.", 422)
    return note


async def preview(actor: Any, items: list[dict[str, Any]], *, friend_id: str | None = None) -> dict[str, Any]:
    """The send sheet: each item with its size and flags, the total, what
    is left out and why, the location lines, the lines to show."""
    shares = _shares()
    async with _db() as s:
        settings = await shares.read_settings(s)
        if not actor.may_share(settings["who_may_share"]):
            raise _err("This phone or browser can't send files to friend houses.", 403)
        p = await pick(s, items, strip_on=settings["strip_location_in_files"])
        held = await held_for_faces(s, p)
        notice = await shares.notice_needed(s, actor)
    name = "your friend"
    if friend_id:
        f, _why = await shares.friend_ready(friend_id)
        name = f.name if f is not None else name
    lines = p.left_out()
    if p.gone:
        lines.append(f"Nothing to send in: {', '.join(p.gone[:5])}.")
    left = await shares.month_left()
    return {
        "items": [{"library_id": x.library.public_id, "path": x.rel, "name": x.name, "folder": x.folder,
                   "label": FOLDER_NOTE.format(name=x.name) if x.folder else x.name, "size": x.size,
                   "flag": x.flag if x.flag != "none" else None, "flag_text": file_flags.FLAG_TEXT.get(x.flag),
                   "location": (INSIDE_KEEPS if x.folder and x.location else x.location)}
                  for x in p.items],
        "count": len(p.items), "total_bytes": p.total, "total_text": shares._size(p.total),
        "left_out": lines, "received": p.received, "secrets": p.secrets,
        "checking": len(held), "checking_line": _held_line(len(held)) if held else None,
        "flags": file_flags.lines([x.flag for x in p.items]),
        "data_cap_line": shares.cap_line(p.total, left),
        "responsible": shares.RESPONSIBLE, "repass": shares.SHEET_REPASS.format(friend=name),
        "notice": shares.NOTICE if notice else None, "note_max": sw.NOTE_MAX_CHARS,
        "friends": await shares.ready_friends(),
    }


async def send(actor: Any, friend_id: str, items: list[dict[str, Any]], *, note: Any = None,
               accept_notice_now: bool = False) -> dict[str, Any]:
    """Record a files share (the offer goes once its items are in the
    outbox). Marked items are left out and counted; only marked items:
    409 ``received_item`` (F1)."""
    import secrets as _secrets

    from domovoi.friend_houses import direct as dr
    from domovoi.friend_houses import direct_service as ds

    shares = _shares()
    if not items or len(items) > MAX_ITEMS:
        raise _err("Send 1 to 500 files or folders at once.", 422)
    note = _clean_note(note)
    async with shares._LOCK, _db() as s:
        f = await shares._gate_send(s, actor, friend_id, accept_notice_now=accept_notice_now, what="files")
        settings = await shares.read_settings(s)
        p = await pick(s, items, strip_on=settings["strip_location_in_files"])
        if not p.items:
            if p.received:
                raise _err(received_left_out(p.received), 409, shares.RECEIVED_ITEM)
            raise _err(NOTHING, 409)
        _fits(p, note)
        held = set(await held_for_faces(s, p))
        house = await ds.load_settings()
        if dr.share_reason(size=p.total, items=len(p.items), largest=max(x.size for x in p.items),
                           house=house) is not None:
            raise _err(dw.sentence(dw.Reason.TOO_BIG, friend=f.name, house="this house"), 413, "too_big")
        sid = _secrets.token_bytes(16)
        await s.execute(text(
            "INSERT INTO friend_shares (id, direction, purpose, friend_id, house_key, friend_name, person_id, "
            "person_name, state, item_count, total_bytes, note, resize, left_out) VALUES "
            "(:i, 'out', 'files', :f, :h, :n, :p, :pn, :st, :c, :t, :note, false, :lo)"),
            {"i": sid, "f": f.id, "h": f.house_key, "n": f.name[:60], "p": actor.person_id,
             "pn": actor.name if actor.linked else "admin", "c": len(p.items), "t": p.total,
             "st": "checking" if held else "offered", "note": note or None, "lo": p.received + p.secrets})
        for idx, x in enumerate(p.items):
            await s.execute(text(
                "INSERT INTO friend_share_items (share_id, idx, name, type, size_bytes, flag, state, library_id, "
                "rel_path, strip_location) VALUES (:s, :x, :n, :t, :z, :fl, :st, :l, :r, :sl)"),
                {"s": sid, "x": idx, "st": "held" if idx in held else "pending", "n": x.name, "t": type_of(x.name, folder=x.folder), "z": x.size,
                 "fl": x.flag, "l": x.library.id, "r": x.rel, "sl": x.location == ls.REMOVED and not x.folder})
    log.info("Friend Houses: %s offered %d files to %s", actor.label, len(p.items), f.name)
    shares.kick()
    return {"id": sid.hex(), "count": len(p.items), "left_out": p.left_out(), "total_bytes": p.total,
            "checking": len(held)}


# ─── into the outbox (out) ────────────────────────────────────────────────


def _floor(path: Path) -> int:
    total = shutil.disk_usage(path).total
    return max(int(0.05 * total), 10 * 1024 ** 3)


def _stage_file(src: Path, dest: Path, *, strip_on: bool) -> None:
    """One file into the outbox: without its location when the send sheet
    promised it (``strip_on``: it is cleaned, or CantClean and the item
    doesn't go), else a hard link, else a copy with the free space checked
    first. Sync (a worker thread)."""
    if strip_on:
        if src.stat().st_size > ls.MAX_CLEAN_BYTES:
            raise ls.CantClean("too big to clean")
        cleaned = ls.strip(src.read_bytes(), src.name)
        if shutil.disk_usage(dest.parent).free - len(cleaned) < _floor(dest.parent):
            raise OSError("disk_full")
        dest.write_bytes(cleaned)
        _shares().open_to_helper(dest)
        return
    if src.stat().st_mode & 0o004:
        # Readable to everyone already, so the helper's user can read the
        # link; a file only the core may read is copied instead (its mode
        # is never changed in the library).
        try:
            os.link(src, dest)        # same disk: no extra space (the outbox reaches the helper read-only)
            return
        except OSError:
            pass
    if shutil.disk_usage(dest.parent).free - src.stat().st_size < _floor(dest.parent):
        raise OSError("disk_full")
    shutil.copyfile(src, dest)
    _shares().open_to_helper(dest)


def _open_no_link(p: Path, inside: Path):
    """``p`` opened for reading only if it is, at this moment, a regular
    file and not a link, inside ``inside`` (resolved): checked with lstat,
    opened with O_NOFOLLOW where the system has it, and the opened file
    compared with what lstat saw, so a file swapped for a link after the
    folder was listed is never followed (review of a5dddfa1c, item 9).
    None for anything else. Sync."""
    import stat as stat_mod

    try:
        st = os.lstat(p)
        if not stat_mod.S_ISREG(st.st_mode):
            return None
        if not Path(os.path.realpath(p)).is_relative_to(inside):
            return None
        fd = os.open(p, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    except OSError:
        return None
    try:
        fst = os.fstat(fd)
        if (fst.st_dev, fst.st_ino) != (st.st_dev, st.st_ino) or not stat_mod.S_ISREG(fst.st_mode):
            os.close(fd)
            return None
    except OSError:
        os.close(fd)
        return None
    return os.fdopen(fd, "rb"), st


def _stage_folder(members: list[tuple[Path, str]], dest: Path, size: int, inside: Path | None = None) -> int:
    """A folder into the outbox as one zip (no password), every member
    opened without following a link (:func:`_open_no_link`). The members
    written. Sync."""
    import time as _time
    import zipfile

    if shutil.disk_usage(dest.parent).free - size < _floor(dest.parent):
        raise OSError("disk_full")
    written = 0
    with open(dest, "xb") as f, zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as z:
        for path, arcname in members:
            got = _open_no_link(path, inside or path.parent.resolve(strict=False))
            if got is None:
                continue                       # a link now, or gone: left out
            src, st = got
            info = zipfile.ZipInfo(arcname, _time.localtime(max(st.st_mtime, 315532800))[:6])
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            with src, z.open(info, "w", force_zip64=st.st_size >= 2 ** 31) as out:
                while chunk := src.read(1024 * 1024):
                    out.write(chunk)
            written += 1
    return written


async def prepare(sid: bytes) -> None:
    """Put a files share's items into the outbox, check them, then queue
    its offer (one share at a time, from :func:`shares.prepare_pending`)."""
    from domovoi.friend_houses import direct as dr
    from domovoi.friend_houses import direct_service as ds
    from domovoi.friend_houses import identity as fid

    shares = _shares()
    keys = fid.load()
    if keys is None:
        return
    async with _db() as s:
        share = (await s.execute(text(
            "SELECT house_key, person_id, person_name, note, friend_name FROM friend_shares WHERE id = :i"),
            {"i": sid})).first()
        rows = (await s.execute(text(
            "SELECT idx, name, library_id, rel_path, type, strip_location FROM friend_share_items "
            "WHERE share_id = :i ORDER BY idx"),
            {"i": sid})).all()
        settings = await shares.read_settings(s)
    if share is None:
        return
    house_key = bytes(share[0])
    # By the real id: Documents (view "documents") and Other (view "other")
    # are one folder with one id; Other's record is left out so the id
    # maps to the Documents record.
    libs = {lib.id: lib for lib in (await libraries()).values() if lib.view != "other"}
    out, _in = shares.ensure_staging()
    entries: list[tuple[int, bytes]] = []
    kept: list[tuple[int, sw.Item]] = []
    for idx, name, lib_id, rel, kind, strip in rows:
        staged = f"{sid.hex()}-{int(idx)}.bin"
        dest = out / staged
        try:
            dest.unlink(missing_ok=True)
            lib = libs.get(lib_id)
            if lib is None:
                raise FileNotFoundError(rel)
            async with _db() as s:
                p = await pick(s, [{"library_id": lib.public_id, "path": rel}],
                               strip_on=settings["strip_location_in_files"])
            if not p.items:
                raise FileNotFoundError(rel)      # gone, emptied, or marked as received since
            x = p.items[0]
            if x.folder:
                await asyncio.to_thread(_stage_folder, x.members, dest, x.size,
                                        x.path.resolve(strict=False))
                shares.open_to_helper(dest)
            else:
                # The sheet's promise, not today's setting: "Location
                # removed" goes cleaned or not at all.
                await asyncio.to_thread(_stage_file, x.path, dest, strip_on=bool(strip))
            size = dest.stat().st_size
            digest = await asyncio.to_thread(pp.hashlist_digest, None, dest)
            sha = await asyncio.to_thread(pp.file_sha256, dest)
            flag = file_flags.worst(x.flag, await asyncio.to_thread(file_flags.of_file, dest, name))
        except Exception as e:  # noqa: BLE001 — that item can't go; the rest do
            dest.unlink(missing_ok=True)
            log.info("Friend Houses: a file couldn't go (%s)", type(e).__name__)
            async with _db() as s:
                await s.execute(text("UPDATE friend_share_items SET state = 'refused' WHERE share_id = :i "
                                     "AND idx = :x"), {"i": sid, "x": idx})
            continue
        async with _db() as s:
            await s.execute(text(
                "UPDATE friend_share_items SET size_bytes = :z, sha256 = :h, staged = :st, flag = :fl "
                "WHERE share_id = :i AND idx = :x"),
                {"z": size, "h": sha, "st": staged, "fl": flag, "i": sid, "x": idx})
        entries.append((size, digest))
        kept.append((int(idx), sw.Item(name, kind, size, flag)))
    if not kept:
        await shares._set_state(sid, "failed", reason="damaged")
        return
    house = await ds.load_settings()
    total = sum(e[0] for e in entries)
    if dr.share_reason(size=total, items=len(kept), largest=max(e[0] for e in entries), house=house):
        await shares._set_state(sid, "failed", reason="too_big")      # a folder's zip came out too big
        return
    await shares._renumber(sid, [i for i, _ in kept])
    hashlist = hashlib.sha256(sw.index_bytes(entries)).digest()
    handle = keys.sender_handle(int(share[1])) if share[1] is not None else keys.sender_handle(0)
    offer = sw.Offer(sid, "files", handle, (share[2] or "admin")[:60], tuple(it for _, it in kept), total,
                     hashlist, share[3] or "", sw.NO_ID, False)
    try:
        body = sw.encode_offer(offer)
    except (sw.TooMany, ValueError):
        await shares._set_state(sid, "failed", reason="too_big")
        return
    async with _db() as s:
        await s.execute(text(
            "UPDATE friend_shares SET hashlist_sha256 = :h, total_bytes = :t, item_count = :c, updated_at = now(), "
            "expires_at = now() + make_interval(days => :d) WHERE id = :i"),
            {"h": hashlist, "t": total, "c": len(kept), "d": shares.EXPIRE_DAYS, "i": sid})
        await shares._queue(s, sid, house_key, body, keys)
    shares._flush_soon(house_key)


# ─── an offer arrives (in) ────────────────────────────────────────────────


def _free_after(total: int) -> tuple[int, int]:
    """Free space on the disk received files land on, and its floor."""
    try:
        root = documents_root()
    except OSError:
        root = _shares()._inbox_parent()
    p = root
    while not p.exists() and p.parent != p:
        p = p.parent
    return shutil.disk_usage(p).free - total, _floor(p)


async def on_offer(s: Any, friend: Any, env: Any, o: sw.Offer) -> bool:
    """Record a files offer (inside the offer lock). Refused at once when
    too big for this house's limits or its disk. True when it may be
    accepted without asking (owner question 4)."""
    from domovoi.friend_houses import direct as dr
    from domovoi.friend_houses import direct_service as ds

    shares = _shares()
    waiting = (await s.execute(text(
        "SELECT count(*) FROM friend_shares WHERE house_key = :h AND direction = 'in' AND state = 'offered'"),
        {"h": friend.house_key})).scalar_one()
    if waiting >= shares.MAX_OFFERS_WAITING_PER_FRIEND:
        log.info("Friend Houses: %s has too many shares waiting; one was dropped", friend.local_name)
        return False
    house = await ds.load_settings()
    largest = max(it.size for it in o.items)
    if dr.share_reason(size=o.total, items=len(o.items), largest=largest, house=house) is not None:
        await shares._record_refusal(s, friend, o, "too_big", dw.Reason.TOO_BIG)
        return False
    from domovoi.friend_houses import share_transfer

    left, floor = await asyncio.to_thread(_free_after, o.total)
    # Shares accepted earlier that haven't arrived yet need the room too (R8M-DIRECT-3).
    left -= await share_transfer.committed_bytes(s)
    if left < floor:
        await shares._record_refusal(s, friend, o, "disk_full", dw.Reason.DISK_FULL)
        return False
    await s.execute(text(
        "INSERT INTO friend_shares (id, direction, purpose, friend_id, house_key, friend_name, sender_handle, "
        "sender_name, state, item_count, total_bytes, hashlist_sha256, offer, note, resize) "
        "VALUES (:i, 'in', 'files', :f, :h, :n, :sh, :sn, 'offered', :c, :t, :hl, :o, :note, false)"),
        {"i": o.share_id, "f": friend.id, "h": friend.house_key, "n": friend.local_name[:60], "sh": o.handle,
         "sn": o.person[:60], "c": len(o.items), "t": o.total, "hl": o.hashlist, "o": env.to_bytes(),
         "note": o.note[:200] or None})
    flags = []
    for idx, it in enumerate(o.items):
        # The receiver's own name check on top of what the sender saw.
        flag = file_flags.worst(it.flag, file_flags.by_name(it.name))
        flags.append(flag)
        await s.execute(text(
            "INSERT INTO friend_share_items (share_id, idx, name, type, size_bytes, flag) "
            "VALUES (:s, :x, :n, :t, :z, :fl)"),
            {"s": o.share_id, "x": idx, "n": sw.shorten_name(it.name), "t": it.type, "z": it.size, "fl": flag})
    rules = await shares._rules(s, friend.id)
    gb = rules["auto_accept_gb"]
    if gb is None or o.total > gb * dr.GB or any(f != "none" for f in flags):
        return False
    return await shares._sender_allowed(s, friend.id, o.handle)


# ─── a file lands (in) ────────────────────────────────────────────────────


#: A file being moved into place is written under this hidden name (the
#: prefix Files hides and the catalogue's walk skips) and renamed whole.
HIDDEN_PREFIX = ".domovoi-upload-"


def clean_name(raw: str) -> str:
    """A received file's name, cleaned like a folder name from a friend
    (no paths, no device names, no control or bidi characters, no leading
    dots, at most 100 bytes), keeping its extension."""
    # Shortened first (keeping the extension), then cleaned: the cleaning
    # only ever drops characters, so it stays within 100 bytes.
    return pp.clean_folder_name(sw.shorten_name(str(raw or "")), "File")


def reserve(folder: Path, name: str) -> Path:
    """``name`` in ``folder``, or "name (2).ext" on a clash, claimed by
    creating it exclusively (two files landing at once never collide)."""
    stem, dot, ext = name.rpartition(".")
    if not dot or not stem:
        stem, ext = name, ""
    for n in range(1, 10_001):
        cand = folder / (name if n == 1 else (f"{stem} ({n}).{ext}" if ext else f"{stem} ({n})"))
        try:
            fd = os.open(cand, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            continue
        os.close(fd)
        return cand
    raise OSError("no free name")


def _move_in(part: Path, dest: Path) -> None:
    """The finished file into its place, never executable. Sync. The helper
    wrote the part as its own user, so it is copied (the copy is the
    core's) unless the core owns it; it is moved only then. It is written
    under a hidden name beside ``dest`` and renamed into place whole, so
    ``dest`` never holds half a file (R8M-FRIEND-1) and the walkers, which
    skip hidden names, never see the bytes before the rename."""
    tmp = dest.with_name(f"{HIDDEN_PREFIX}{secrets.token_hex(8)}.part")
    ours = not hasattr(os, "getuid") or part.stat().st_uid == os.getuid()
    try:
        try:
            if not ours:
                raise PermissionError("the helper's file")
            os.replace(part, tmp)
        except OSError:
            shutil.copyfile(part, tmp)
            part.unlink(missing_ok=True)
        os.chmod(tmp, 0o644)
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)


async def _undo_landing(dest: Path | None, rel: str, marked: bool) -> None:
    """A landing that failed: the file goes, then its mark (a mark with no
    file is harmless; a file with no mark is not, so the mark stays if the
    file can't be removed)."""
    if dest is not None:
        try:
            dest.unlink(missing_ok=True)
        except OSError:
            log.error("Friend Houses: a refused received file couldn't be removed")
            return
    if marked and rel:
        from web.backend.api.files_security import DOCUMENTS_LIBRARY_ID

        try:
            async with _db() as s:
                await rf.drop(s, DOCUMENTS_LIBRARY_ID, rel)
        except Exception:  # noqa: BLE001 — a stray mark with no file is harmless
            log.info("Friend Houses: a stray received mark couldn't be dropped")


async def land(sid: bytes, idx: int, ctx: dict[str, Any]) -> bool:
    """One finished file: re-hashed against the signed index, checked for
    programs here (the check that counts), moved into Documents/From
    <friend>/ under a clean name, and marked as received. Never opened."""
    from web.backend.api.files_security import DOCUMENTS_LIBRARY_ID

    from domovoi.friend_houses import share_transfer

    shares = _shares()
    part = shares._inbox() / f"{sid.hex()}-{idx}.part"
    dest: Path | None = None
    rel = ""
    marked = False
    keep = False
    try:
        size, digest = ctx["index"][idx]
        if part.stat().st_size != size:
            raise ValueError("damaged")
        if await asyncio.to_thread(pp.hashlist_digest, None, part) != digest:
            raise ValueError("damaged")
        async with _db() as s:
            it = (await s.execute(text(
                "SELECT i.name, i.state, sh.state, i.flag FROM friend_share_items i JOIN friend_shares sh "
                "ON sh.id = i.share_id WHERE i.share_id = :i AND i.idx = :x"), {"i": sid, "x": idx})).first()
        if it is None or it[1] != "pending" or it[2] not in shares.LIVE:
            return False
        name = clean_name(str(it[0]))
        flag = file_flags.worst(str(it[3] or "none"), await asyncio.to_thread(file_flags.of_file, part, name))
        sha = await asyncio.to_thread(pp.file_sha256, part)
        root = documents_root()
        folder = root / pp.clean_folder_name(f"From {ctx['friend_name']}", "From a friend")
        folder.mkdir(parents=True, exist_ok=True)
        dest = reserve(folder, name)
        rel = dest.relative_to(root).as_posix()
        # The mark first, committed on its own (R8M-FRIEND-1): the house's
        # other readers ask about it in their own sessions, so it has to be
        # visible before any of the friend's bytes are at a path in Files.
        # Then the move (hidden name, renamed into place), then the item.
        # If anything fails after the mark, the file and the mark both go
        # (the except below).
        async with _db() as s:
            await rf.record(s, DOCUMENTS_LIBRARY_ID, rel, friend_id=ctx["friend_id"], house_key=ctx["house_key"],
                            friend_name=ctx["friend_name"], share_id=sid, flag=flag, rebuilt=False)
        marked = True
        await asyncio.to_thread(_move_in, part, dest)
        async with _db() as s:
            await s.execute(text(
                "UPDATE friend_share_items SET state = 'done', library_id = :l, rel_path = :r, sha256 = :h, "
                "flag = :fl WHERE share_id = :s AND idx = :x"),
                {"l": DOCUMENTS_LIBRARY_ID, "r": rel, "h": sha, "fl": flag, "s": sid, "x": idx})
        dest = None  # committed: it stays
        try:
            from web.backend.api import listing_cache

            listing_cache.invalidate(DOCUMENTS_LIBRARY_ID)
        except Exception:  # noqa: BLE001 — the listing re-reads on its own
            pass
        return True
    except Exception as e:  # noqa: BLE001 — that file is refused; the share goes on
        if share_transfer.is_transient(e):
            await _undo_landing(dest, rel, marked)
            keep = True  # tried again later (the database's connection limit, ...)
            raise share_transfer.Transient(type(e).__name__) from e
        log.info("Friend Houses: a received file was refused (%s)", type(e).__name__)
        await _undo_landing(dest, rel, marked)   # reserved or moved in, not finished: it goes
        async with _db() as s:
            await s.execute(text("UPDATE friend_share_items SET state = 'refused' WHERE share_id = :i AND idx = :x "
                                 "AND state = 'pending'"), {"i": sid, "x": idx})
        return False
    finally:
        if not keep and part.exists():
            try:
                part.unlink(missing_ok=True)
            except OSError:
                pass


# ─── "Make my own copy" ───────────────────────────────────────────────────


async def make_own_copy_to(actor: Any, library_id: str, rel: str, to_path: str, to_library_id: str) -> dict[str, Any]:
    """:func:`make_own_copy` with the target named by id (the core's route):
    an editable Files library, a removable drive only for an admin."""
    target = (await libraries()).get(to_library_id)
    if target is None:
        raise _err("That folder isn't there any more.", 404)
    if not target.editable:
        raise _err("That library is read-only.", 403)
    if target.kind == "removable" and not actor.admin:
        raise _err("Writing onto a plugged-in drive needs an admin.", 403)
    return await make_own_copy(actor, library_id, rel, to_path, target)


async def make_own_copy(actor: Any, library_id: str, rel: str, to_path: str, lib_for_write: Any) -> dict[str, Any]:
    """A deliberate copy of a received file into ``to_path`` (a folder of
    ``lib_for_write``, already checked writable by Files). The copy has no
    received mark: it can be sent, and the house's readers treat it like
    any of its own files. The original keeps its mark."""
    from fastapi import HTTPException
    from web.backend.api.files_security import has_sensitive_segment, safe_join

    if not actor.linked:
        raise _err("Only a phone or browser that is someone's can make their own copy.", 403)
    libs = await libraries()
    lib = libs.get(library_id)
    if lib is None:
        raise _err("That folder isn't there any more.", 404)
    try:
        src = safe_join(lib.root_path, rel)
        dst_dir = safe_join(lib_for_write.root_path, to_path)
    except HTTPException:
        raise _err("not found", 404) from None
    if not src.is_file() or src.is_symlink() or has_sensitive_segment(rel, src, lib.root_path):
        raise _err("not found", 404)
    if not dst_dir.is_dir() or has_sensitive_segment(to_path or "", dst_dir, lib_for_write.root_path):
        # A withheld folder (phone backup's staging, ``.ssh``) is never a
        # place to copy into, as for every Files write (R8M-ARCHIVES-2).
        raise _err("That folder isn't there.", 404)
    rel = src.relative_to(lib.root_path).as_posix()
    async with _db() as s:
        if await rf.lookup(s, lib.id, rel) is None:
            raise _err("This file is already this house's own.", 409)
    dest = await asyncio.to_thread(reserve, dst_dir, src.name)
    try:
        if shutil.disk_usage(dst_dir).free - src.stat().st_size < 512 * 1024 * 1024:
            raise _err("There isn't room for a copy on that disk.", 507)
        await asyncio.to_thread(shutil.copyfile, src, dest)
        os.chmod(dest, 0o644)
    except BaseException:
        dest.unlink(missing_ok=True)
        raise
    new_rel = dest.relative_to(lib_for_write.root_path).as_posix()
    async with _db() as s:
        # A stale mark at the new path (a file deleted outside Files) goes:
        # this file is the person's own.
        await s.execute(text("DELETE FROM friend_received_files WHERE library_id = :l AND rel_path = :r"),
                        {"l": lib_for_write.id, "r": new_rel})
    log.info("Friend Houses: %s made their own copy of a received file", actor.label)
    return {"library_id": lib_for_write.public_id, "path": new_rel, "name": dest.name}
