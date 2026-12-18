"""Writing and reading the backup archive: a tar stream, optionally sealed
(:mod:`.crypto`), with a manifest of every member's SHA-256.

Writing (:class:`Writer`) goes to a hidden ``.<name>.partial`` beside the
final name; :meth:`Writer.finish` adds the manifest, closes, fsyncs and
renames. Anything else (:meth:`Writer.abort`, an exception) deletes the
partial file, so a backup that didn't finish never looks like one.

Reading (:func:`read_archive`) streams every member once, hashing it, and
hands each to a callback; it fails unless the first member is the header,
the last is the manifest, and every member matches the manifest exactly.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import tarfile
import time
from pathlib import Path
from typing import Any, BinaryIO, Callable

from . import contents as c
from . import crypto

READ_CHUNK = 1 << 20


class Cancelled(Exception):
    pass


class ArchiveError(Exception):
    """The archive isn't a backup this Domovoi can read; plain words."""


class NotLocked(ArchiveError):
    """A password was given, or the name says the backup is locked, and the
    file has no lock: it may be someone else's file under that name."""


NOT_LOCKED = ("This backup is supposed to be locked with a password, but the file has no lock. It may have "
              "been replaced by someone else, so it was not opened. Don't restore it.")

#: A file name that says "locked with a password" (:mod:`.jobs` writes
#: ``.tar.enc`` for a sealed backup).
SEALED_SUFFIX = ".enc"


class _HashingReader:
    """Reads exactly ``size`` bytes of ``f`` for tarfile, hashing them; a
    file that shrank meanwhile is padded with zeros (and marked changed)."""

    def __init__(self, f: BinaryIO, size: int, tick: Callable[[int], None]) -> None:
        self.f, self.left, self.tick = f, size, tick
        self.h = hashlib.sha256()
        self.changed = False

    def read(self, n: int = -1) -> bytes:
        if self.left <= 0:
            return b""
        want = self.left if n is None or n < 0 else min(n, self.left)
        data = self.f.read(want)
        if len(data) < want:
            self.changed = True
            data += b"\0" * (want - len(data))
        self.left -= len(data)
        self.h.update(data)
        self.tick(len(data))
        return data


class _MemberReader:
    """Reads one tar member for :func:`read_archive`, hashing what passes
    through; a member that ends before its stated size is a cut-short
    backup."""

    def __init__(self, f: BinaryIO | None, size: int, tick: Callable[[int], None],
                 cancelled: Callable[[], bool]) -> None:
        self.f, self.left, self.tick, self.cancelled = f, size, tick, cancelled
        self.h = hashlib.sha256()

    def read(self, n: int = READ_CHUNK) -> bytes:
        if self.left <= 0:
            return b""
        if self.cancelled():
            raise Cancelled()
        data = self.f.read(min(n if n and n > 0 else READ_CHUNK, self.left))  # type: ignore[union-attr]
        if not data:
            raise ArchiveError("the backup is cut short")
        self.left -= len(data)
        self.h.update(data)
        self.tick(len(data))
        return data


class Writer:
    def __init__(self, final: Path, password: str | None, tick: Callable[[int], None]) -> None:
        self.final = final
        self.partial = final.with_name(f".{final.name}.partial")
        self.tick = tick
        self.entries: list[dict[str, Any]] = []
        self.changed: list[str] = []
        if final.exists():
            raise ArchiveError("a backup with that name is there already")
        # Owner-only from the first byte (R8M-ARCHIVES-6): an unsealed backup
        # holds the database dump and the house's private keys, so it is
        # never more open than they are. O_EXCL as "xb" was.
        fd = os.open(self.partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        self._raw = os.fdopen(fd, "wb")
        try:
            self._enc = crypto.EncryptingWriter(self._raw, password) if password else None
            self._tar = tarfile.open(fileobj=self._enc or self._raw, mode="w|", format=tarfile.PAX_FORMAT)
        except BaseException:
            self._raw.close()
            self.partial.unlink(missing_ok=True)
            raise
        self._done = False

    def _info(self, name: str, size: int, mtime: float, mode: int = 0o600) -> tarfile.TarInfo:
        ti = tarfile.TarInfo(name)
        ti.size = size
        ti.mtime = int(mtime)
        ti.mode = mode
        ti.type = tarfile.REGTYPE
        ti.uid = ti.gid = 0
        ti.uname = ti.gname = ""
        return ti

    def add_bytes(self, name: str, data: bytes) -> None:
        self._tar.addfile(self._info(name, len(data), time.time()), io.BytesIO(data))
        self.entries.append({"name": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})

    def add_file(self, name: str, path: Path, cancelled: Callable[[], bool]) -> None:
        with open(path, "rb") as f:
            st = os.fstat(f.fileno())
            mode = 0o600 if name.startswith(c.HOME) or name == c.DB else 0o644

            def tick(n: int) -> None:
                if cancelled():
                    raise Cancelled()
                self.tick(n)

            r = _HashingReader(f, st.st_size, tick)
            self._tar.addfile(self._info(name, st.st_size, st.st_mtime, mode), r)
        if r.changed:
            self.changed.append(name)
        self.entries.append({"name": name, "size": st.st_size, "sha256": r.h.hexdigest()})

    def finish(self) -> int:
        manifest = {"format": c.FORMAT, "files": self.entries, "count": len(self.entries),
                    "total": sum(e["size"] for e in self.entries)}
        data = json.dumps(manifest, separators=(",", ":")).encode("utf-8")
        self._tar.addfile(self._info(c.MANIFEST, len(data), time.time()), io.BytesIO(data))
        self._tar.close()
        if self._enc is not None:
            self._enc.close()
        self._raw.flush()
        os.fsync(self._raw.fileno())
        self._raw.close()
        if self.final.exists():
            raise ArchiveError("a backup with that name appeared meanwhile")
        os.replace(self.partial, self.final)
        _fsync_dir(self.final.parent)
        self._done = True
        return self.final.stat().st_size

    def abort(self) -> None:
        if self._done:
            return
        for closer in (lambda: self._tar.close(), lambda: self._raw.close()):
            try:
                closer()
            except Exception:  # noqa: BLE001 - the file goes anyway
                pass
        self.partial.unlink(missing_ok=True)


def _fsync_dir(d: Path) -> None:
    if os.name != "posix":
        return
    try:
        fd = os.open(d, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def is_encrypted(path: Path) -> bool:
    with open(path, "rb") as f:
        return crypto.is_encrypted(f.read(len(crypto.MAGIC)))


def read_archive(path: Path, password: str | None, *,
                 on_member: Callable[[str, int, Any], Any] | None = None,
                 tick: Callable[[int], None] = lambda n: None,
                 cancelled: Callable[[], bool] = lambda: False,
                 expect: dict[str, tuple[int, str]] | None = None,
                 info: dict[str, Any] | None = None) -> tuple[dict, dict]:
    """Stream the whole archive once. ``on_member(name, size, reader)`` may
    consume the member's bytes through ``reader.read(n)`` (the hash is
    taken from what passes through either way); it returns a callable to
    run once the member's hash is known to match, or None. ``expect`` (from
    an earlier pass) is checked member by member as well. Returns (header,
    manifest).

    Whether the file is locked is the FILE's word, and the file may be
    someone else's (R8M-ARCHIVES-3): when a password was given, or the name
    ends ``.enc``, a file without the lock is refused (:class:`NotLocked`)
    instead of read as it is. ``info["sealed"]`` is set to whether the lock
    was opened here (what the header says about itself proves nothing)."""
    raw = open(path, "rb")
    try:
        head = raw.read(len(crypto.MAGIC))
        raw.seek(0)
        if crypto.is_encrypted(head):
            if not password:
                raise crypto.WrongPassword("this backup has a password")
            src: Any = crypto.DecryptingReader(raw, password)
            sealed = True
        else:
            if password or path.name.endswith(SEALED_SUFFIX):
                raise NotLocked(NOT_LOCKED)
            src = raw
            sealed = False
        if info is not None:
            info["sealed"] = sealed
        try:
            tar = tarfile.open(fileobj=src, mode="r|")
        except tarfile.TarError:
            raise ArchiveError("this file isn't a Domovoi backup") from None
        seen: dict[str, tuple[int, str]] = {}
        header: dict | None = None
        manifest: dict | None = None
        first = True
        try:
            for ti in tar:
                if cancelled():
                    raise Cancelled()
                name = ti.name
                if manifest is not None:
                    raise ArchiveError("the backup has something after its manifest")
                # A plain file only: a sparse member passes ``isreg()`` and its
                # size is the expanded one, so a few kilobytes of archive would
                # make the check hash zeros for as long as the header says
                # (R8M-ARCHIVES-10).
                plain = ti.type in (tarfile.REGTYPE, tarfile.AREGTYPE) and ti.sparse is None
                if not plain or c.safe_parts(name) is None or name in seen:
                    raise ArchiveError("the backup holds something a backup never does")
                if first and name != c.HEADER:
                    raise ArchiveError("this file isn't a Domovoi backup")
                first = False
                reader = _MemberReader(tar.extractfile(ti), ti.size, tick, cancelled)
                small = name in (c.HEADER, c.MANIFEST, c.ENV)
                if small:
                    if ti.size > 64 * 1024 * 1024:
                        raise ArchiveError("the backup's description is too large")
                    blob = b"".join(iter(reader.read, b""))
                    after = None
                else:
                    after = on_member(name, ti.size, reader) if on_member else None
                    while reader.read():
                        pass
                digest = reader.h.hexdigest()
                if name == c.MANIFEST:
                    manifest = _json(blob)
                    continue
                if name == c.HEADER:
                    header = _json(blob)
                    if header.get("format") != c.FORMAT:
                        raise ArchiveError("this backup was made in a format this Domovoi doesn't know: "
                                           "update Domovoi first")
                elif name == c.ENV and on_member:
                    after = on_member(name, ti.size, io.BytesIO(blob))
                if expect is not None and expect.get(name) != (ti.size, digest):
                    raise ArchiveError("the backup changed while it was being read")
                seen[name] = (ti.size, digest)
                if callable(after):
                    after(digest)
        except tarfile.TarError:
            raise ArchiveError("the backup is damaged or cut short") from None
        if header is None or manifest is None:
            raise ArchiveError("the backup is cut short")
        listed = {e.get("name"): (e.get("size"), e.get("sha256")) for e in manifest.get("files") or []
                  if isinstance(e, dict)}
        if listed != seen:
            raise ArchiveError("the backup doesn't match its own list of contents: it was changed or damaged")
        return header, manifest
    finally:
        raw.close()


def _json(blob: bytes) -> dict:
    try:
        doc = json.loads(blob.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ArchiveError("the backup's description is damaged") from None
    if not isinstance(doc, dict):
        raise ArchiveError("the backup's description is damaged")
    return doc
