"""The whole-house backup's jobs: back up, check a backup, restore one.

One job at a time, on a thread, its state in memory (a page reload finds
it; a core restart forgets it and :func:`tidy_at_start` removes what a cut
job left). Progress is bytes; stopping is allowed until a restore starts
replacing the house. No password is ever kept on a job, logged, or put in
its state.

Back up (:func:`start_backup`): estimate and free-space check, the
database dump, then the archive (:mod:`.archive`), renamed into place only
when complete; a row in ``house_backups`` either way (not for a stop).

Check (:func:`start_verify`): read the whole archive back, every hash.

Restore (:func:`start_restore`), in this order so a failure before step 5
leaves the house as it was:

1. check the whole archive, and refuse a backup from a newer Domovoi (a
   migration this one doesn't have, or a higher version);
2. read it again: the database dump and ``~/.domovoi`` files go to a
   staging folder, media files straight into this install's media
   folders (only files that aren't there yet; a file there already is
   never overwritten);
3. restore the dump into a new database, and point its stored file paths
   from the backed-up house's folders at this house's (:mod:`.paths`: a
   backup restored on a new PC otherwise listed every song twice);
4. (point of no return) swap it in for the live one (the old one is kept
   as ``<db>_before_restore_<time>``);
5. put the ``~/.domovoi`` files in place (each replaced file copied to
   ``~/.domovoi/house_backup/before-restore-<time>/`` first) and the dashboard settings
   into .env;
6. an older backup: run the database migrations (Flyway, as
   domovoi-db.service does);
7. restart Domovoi when this host can (self_restart), else say to.

The admin's sign-in ends at step 4 (sessions are in the database), so the
result is also written to ``~/.domovoi/house_backup/last-restore.json``
for the page to show after the next sign-in.
"""

from __future__ import annotations

import asyncio
import errno
import json
import logging
import os
import secrets
import shutil
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from . import archive, crypto
from . import contents as c
from . import paths as pathsmod
from . import pg as pgmod
from .places import Refused, check_folder, free_bytes, label_for, needed_bytes

log = logging.getLogger(__name__)

STATE_DIR = "house_backup"
LAST_RESTORE = "last-restore.json"
KEEP_ROWS = 50
_NAME_PREFIX = "domovoi-backup-"
#: Folders of a restore, in the state folder: the plain files while it runs,
#: and what it replaced (kept; the admin may delete them).
RESTORE_PREFIX = "restore-"
BEFORE_PREFIX = "before-restore-"

_lock = threading.Lock()
_job: "Job | None" = None
#: Injectable for tests: the database tool, the migration runner, the restart.
PG_FACTORY: Callable[[], pgmod.Pg] = pgmod.Pg.for_settings


class Job:
    def __init__(self, kind: str) -> None:
        self.id = secrets.token_hex(8)
        self.kind = kind
        self.state = "running"
        self.stage = "starting"
        self.done = 0
        self.total = 0
        self.message: str | None = None
        self.result: dict[str, Any] = {}
        self.started = time.time()
        self.finished: float | None = None
        self.cancel_requested = False
        self.cancellable = True
        self.thread: threading.Thread | None = None

    def cancelled(self) -> bool:
        return self.cancel_requested and self.cancellable

    def tick(self, n: int) -> None:
        self.done += n

    def public(self) -> dict[str, Any]:
        return {"id": self.id, "kind": self.kind, "state": self.state, "stage": self.stage,
                "done": self.done, "total": self.total, "message": self.message,
                "result": self.result, "started": _iso(self.started),
                "finished": _iso(self.finished) if self.finished else None,
                "can_stop": self.state == "running" and self.cancellable,
                "stopping": self.cancel_requested and self.state == "running"}


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, tz=timezone.utc).isoformat()


def state_dir() -> Path:
    return c.home_dir() / STATE_DIR


#: The plain database dump of a running backup lives here, under the house's
#: own state folder (``house_backup`` is never put in a backup).
_DUMP_GLOB = "dump-*.db.partial"


def _private_state_dir() -> Path:
    """The state folder, made owner-only."""
    d = state_dir()
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name != "nt":
        try:
            os.chmod(d, 0o700)
        except OSError:
            pass
    return d


def _dump_path(stamp: str) -> Path:
    d = _private_state_dir()
    return d / f"dump-{stamp}-{secrets.token_hex(4)}.db.partial"


def _make_private_file(path: Path) -> None:
    """Create ``path`` empty and owner-only (0600) before a tool writes the
    database into it."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o600)
    os.close(fd)


def _sweep_dumps() -> None:
    """Remove the plain dumps a killed backup left behind."""
    try:
        for old in state_dir().glob(_DUMP_GLOB):
            try:
                if old.is_file() or old.is_symlink():
                    old.unlink()
            except OSError:
                pass
    except OSError:
        pass


def current() -> dict[str, Any] | None:
    return _job.public() if _job is not None else None


def busy() -> bool:
    return _job is not None and _job.state == "running"


def cancel() -> bool:
    j = _job
    if j is None or j.state != "running" or not j.cancellable:
        return False
    j.cancel_requested = True
    return True


def _start(kind: str, work: Callable[[Job], None]) -> Job:
    global _job
    with _lock:
        if busy():
            raise Refused("another backup or restore is running: wait for it, or stop it")
        try:
            from domovoi import self_restart

            if self_restart.underway():
                raise Refused("Domovoi is restarting or updating: try again when it is done")
        except Refused:
            raise
        except Exception:  # noqa: BLE001 - no restart machinery here
            pass
        job = Job(kind)
        _job = job

    def run() -> None:
        try:
            work(job)
            if job.state == "running":
                job.state = "done"
        except archive.Cancelled:
            job.state, job.message = "stopped", _stopped(job)
        except pgmod.PgError as e:
            if job.cancel_requested and str(e) == "stopped":
                job.state, job.message = "stopped", _stopped(job)
            else:
                job.state, job.message = "failed", _sentence(str(e))
        except crypto.WrongPassword:
            job.state, job.message = "failed", "That password doesn't open this backup."
        except crypto.Damaged as e:
            job.state, job.message = "failed", _sentence(f"the backup can't be read: {e}")
        except (archive.ArchiveError, Refused) as e:
            job.state, job.message = "failed", _sentence(str(e))
        except OSError as e:
            job.state = "failed"
            job.message = ("The destination ran out of space. Nothing was kept."
                           if e.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", -1))
                           else f"A file couldn't be read or written ({e.strerror or type(e).__name__}).")
            log.warning("house backup %s failed: %s", job.kind, type(e).__name__)
        except Exception as e:  # noqa: BLE001 - the job says it failed, never hangs
            job.state, job.message = "failed", "Something went wrong. Nothing was changed."
            log.exception("house backup %s failed: %s", job.kind, type(e).__name__)
        finally:
            job.finished = time.time()
            # A backup, verify or restore read (or wrote) the whole house:
            # hand the file cache back now (Memory use, domovoi/smart_memory.py).
            from domovoi import smart_memory

            smart_memory.ring_cache_trim(f"house {job.kind}")
            if job.kind == "backup" and job.state == "failed":
                _record(ok=False, size=None, label=job.result.get("location") or "", name=None,
                        encrypted=bool(job.result.get("encrypted")),
                        include_media=bool(job.result.get("include_media")), error=job.message)

    t = threading.Thread(target=run, name=f"house-backup-{kind}", daemon=True)
    job.thread = t
    t.start()
    return job


def _stopped(job: Job) -> str:
    if job.kind == "restore":
        return ("Stopped. The house wasn't changed (media files already copied in stay; "
                "nothing was overwritten).")
    if job.kind == "verify":
        return "Stopped."
    return "Stopped. Nothing was kept."


def _sentence(s: str) -> str:
    s = s.strip() or "something went wrong"
    s = s[0].upper() + s[1:]
    return s if s.endswith((".", "!", "?")) else s + "."


# ─── Estimate ─────────────────────────────────────────────────────────────

def estimate(folder: Path | None, include_media: bool, pg: pgmod.Pg | None = None,
             free_at: Path | None = None) -> dict[str, Any]:
    """Bytes per part (the database's size on disk is an upper bound for
    its dump), and the destination's free space."""
    dest_real = os.path.normcase(str(folder)) if folder else None
    home = sum(s for _, _, s in c.walk_files(c.home_dir(), skip_dirs=c.home_skip_dirs(dest_real, include_media),
                                              skip_rel=c.home_skipped))
    media: dict[str, int] = {}
    for kind, root, skips in c.plan_media(dest_real):
        media[kind] = sum(s for _, _, s in c.walk_files(root, skip_dirs=skips))
    db = (pg or PG_FACTORY()).database_bytes()
    total = home + (db or 0) + (sum(media.values()) if include_media else 0)
    free = free_bytes(folder or free_at) if (folder or free_at) else None
    return {"database": db, "settings": home, "media": media, "media_total": sum(media.values()),
            "include_media": include_media, "total": total, "free": free,
            "needed": needed_bytes(total), "fits": None if free is None else free >= needed_bytes(total)}


# ─── Back up ──────────────────────────────────────────────────────────────

def _default_folder() -> Path:
    return Path.home() / "Domovoi backups"


def resolve_destination(folder: object) -> Path:
    if isinstance(folder, str) and folder.strip() == str(_default_folder()):
        _default_folder().mkdir(mode=0o700, exist_ok=True)
    return check_folder(folder, write=True)


def start_backup(folder: object, include_media: bool, password: str | None) -> Job:
    dest = resolve_destination(folder)
    if password is not None and (not isinstance(password, str) or len(password) > crypto.MAX_PASSWORD):
        raise Refused("that password is too long")
    pw = password or None

    def work(job: Job) -> None:
        _do_backup(job, dest, include_media, pw)

    return _start("backup", work)


def _plugins(pg: pgmod.Pg) -> list[dict[str, Any]]:
    async def go() -> list[dict[str, Any]]:
        import asyncpg

        conn = await asyncpg.connect(pg.t.dsn(), timeout=10)
        try:
            if not await conn.fetchval("SELECT to_regclass('public.plugins') IS NOT NULL"):
                return []
            rows = await conn.fetch("SELECT slug, version, enabled FROM plugins ORDER BY slug")
            return [{"slug": r["slug"], "version": r["version"], "enabled": r["enabled"]} for r in rows]
        finally:
            await conn.close()

    try:
        return pgmod._run_async(go())
    except Exception:  # noqa: BLE001 - the list is for showing only
        return []


def _do_backup(job: Job, dest: Path, include_media: bool, password: str | None) -> None:
    pg = PG_FACTORY()
    job.result.update(location=label_for(dest), encrypted=bool(password), include_media=include_media)
    job.stage = "estimate"
    est = estimate(dest, include_media, pg)
    job.total = est["total"]
    if est["free"] is not None and not est["fits"]:
        raise Refused(f"there isn't enough free space there: the backup needs about "
                      f"{_gb(est['needed'])} and the drive has {_gb(est['free'])} free"
                      + ("" if not include_media else ". Leave media out, or choose a bigger drive"))
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    name = f"{_NAME_PREFIX}{stamp}.tar" + (".enc" if password else "")
    final = dest / name
    # The plain database dump is written inside the house's own data folder
    # (never in the destination, which may be a drive Files serves or one
    # that is pulled mid-backup), then read into the archive and removed.
    dump = _dump_path(stamp)
    # What an earlier backup cut short by a restart left here (one job
    # runs at a time, so none of these is being written now).
    _sweep_dumps()
    for old in dest.glob(f".{_NAME_PREFIX}*.partial"):
        try:
            if old.is_file() and not old.is_symlink():
                old.unlink()
        except OSError:
            pass
    writer: archive.Writer | None = None
    try:
        job.stage = "database"
        _make_private_file(dump)
        dump_size = pg.dump(dump, cancelled=job.cancelled)
        job.total += max(0, dump_size - (est["database"] or 0))
        header = {
            "format": c.FORMAT, "made_at": _iso(time.time()), "domovoi_version": c.domovoi_version(),
            "migrations": pg.applied_migrations(), "host_kind": _host_kind(),
            "plugins": _plugins(pg), "include_media": include_media, "encrypted": bool(password),
            "media_bytes": est["media"] if include_media else {}, "database_bytes": dump_size,
            # The folders the database's stored file paths are under, for a
            # restore on another PC to point them at its own (paths.py).
            "roots": pathsmod.house_roots(),
        }
        job.stage = "write"
        writer = archive.Writer(final, password, job.tick)
        writer.add_bytes(c.HEADER, json.dumps(header, indent=1).encode("utf-8"))
        writer.add_bytes(c.ENV, json.dumps(c.env_settings(), indent=1).encode("utf-8"))
        writer.add_file(c.DB, dump, job.cancelled)
        dump.unlink(missing_ok=True)
        dest_real = os.path.normcase(str(dest))
        job.stage = "settings"
        for path, rel, _ in c.walk_files(c.home_dir(), skip_dirs=c.home_skip_dirs(dest_real, include_media),
                                         skip_rel=c.home_skipped):
            _add_or_skip(writer, c.HOME + rel, path, job)
        if include_media:
            job.stage = "media"
            for kind, root, skips in c.plan_media(dest_real):
                for path, rel, _ in c.walk_files(root, skip_dirs=skips):
                    _add_or_skip(writer, f"{c.MEDIA}{kind}/{rel}", path, job)
        job.stage = "finish"
        job.cancellable = False
        size = writer.finish()
        job.result.update(file=name, path=str(final), size=size, files=len(writer.entries),
                          changed=len(writer.changed), skipped=job.result.get("skipped", 0))
        job.message = "Backed up." + (f" {len(writer.changed)} files changed while they were being "
                                      "backed up; they may not open." if writer.changed else "")
        _record(ok=True, size=size, label=label_for(dest), name=name, encrypted=bool(password),
                include_media=include_media, error=None)
        log.info("house backup written (%d bytes, encrypted=%s, media=%s)", size, bool(password), include_media)
    except BaseException:
        if writer is not None:
            writer.abort()
        dump.unlink(missing_ok=True)
        raise


def _add_or_skip(writer: archive.Writer, name: str, path: Path, job: Job) -> None:
    try:
        writer.add_file(name, path, job.cancelled)
    except PermissionError:
        # Can't be read by Domovoi's account: nothing was written for it
        # (the open failed), so the backup goes on without it.
        job.result["skipped"] = job.result.get("skipped", 0) + 1
    except FileNotFoundError:
        job.result["skipped"] = job.result.get("skipped", 0) + 1


def _gb(n: int | None) -> str:
    gb = (n or 0) / 1e9
    return f"{gb:.1f} GB" if gb < 100 else f"{gb:.0f} GB"


def _host_kind() -> str:
    try:
        from domovoi.host_kind import host_kind

        return host_kind()
    except Exception:  # noqa: BLE001
        return "unknown"


# ─── Records ──────────────────────────────────────────────────────────────

def _record(**row: Any) -> None:
    async def go() -> None:
        import asyncpg

        pg = PG_FACTORY()
        conn = await asyncpg.connect(pg.t.dsn(), timeout=10)
        try:
            await conn.execute(
                "INSERT INTO house_backups (ok, size_bytes, location_label, file_name, encrypted, include_media, error) "
                "VALUES ($1, $2, $3, $4, $5, $6, $7)",
                row["ok"], row["size"], (row["label"] or "")[:300], row["name"], row["encrypted"],
                row["include_media"], (row["error"] or None) and row["error"][:500])
            await conn.execute(
                "DELETE FROM house_backups WHERE id NOT IN "
                f"(SELECT id FROM house_backups ORDER BY made_at DESC, id DESC LIMIT {KEEP_ROWS})")
        finally:
            await conn.close()

    try:
        pgmod._run_async(go())
    except Exception as e:  # noqa: BLE001 - the backup itself stands
        log.warning("house backup: couldn't record it (%s)", type(e).__name__)


async def last_backup() -> dict[str, Any] | None:
    """The most recent backup: {at, ok, size, location_label} or None when
    none was ever made (for "Is my house OK?" and the page)."""
    from sqlalchemy import text

    from domovoi.db.session import session_scope

    async with session_scope() as s:
        row = (await s.execute(text(
            "SELECT made_at, ok, size_bytes, location_label, error FROM house_backups "
            "ORDER BY made_at DESC, id DESC LIMIT 1"))).first()
    if row is None:
        return None
    return {"at": row.made_at.isoformat(), "ok": bool(row.ok), "size": row.size_bytes,
            "location_label": row.location_label}


async def history(limit: int = 10) -> list[dict[str, Any]]:
    from sqlalchemy import text

    from domovoi.db.session import session_scope

    async with session_scope() as s:
        rows = (await s.execute(text(
            "SELECT made_at, ok, size_bytes, location_label, file_name, encrypted, include_media, error "
            "FROM house_backups ORDER BY made_at DESC, id DESC LIMIT :n"), {"n": limit})).all()
    return [{"at": r.made_at.isoformat(), "ok": r.ok, "size": r.size_bytes, "location_label": r.location_label,
             "file": r.file_name, "encrypted": r.encrypted, "include_media": r.include_media, "error": r.error}
            for r in rows]


# ─── Archives in a folder ─────────────────────────────────────────────────

def archives_in(folder: object) -> list[dict[str, Any]]:
    d = check_folder(folder, write=False)
    out = []
    for f in d.iterdir():
        n = f.name
        if not n.startswith(_NAME_PREFIX) or not (n.endswith(".tar") or n.endswith(".tar.enc")):
            continue
        try:
            if f.is_symlink() or not f.is_file():
                continue
            st = f.stat()
        except OSError:
            continue
        sealed = archive.is_encrypted(f)
        item = {"path": str(f), "name": n, "size": st.st_size, "encrypted": sealed,
                "modified": _iso(st.st_mtime)}
        if n.endswith(archive.SEALED_SUFFIX) and not sealed:
            # R8M-ARCHIVES-3: named as locked, and it isn't: not to be opened.
            item["problem"] = archive.NOT_LOCKED
        out.append(item)
    out.sort(key=lambda a: a["name"], reverse=True)
    return out


def _archive_path(path: object) -> Path:
    if not isinstance(path, str) or not path.strip():
        raise Refused("choose a backup file")
    p = Path(path.strip())
    folder = check_folder(str(p.parent), write=False)
    f = folder / p.name
    if not p.name.startswith(_NAME_PREFIX) or f.is_symlink() or not f.is_file():
        raise Refused("that isn't a Domovoi backup file")
    return f


# ─── Check ────────────────────────────────────────────────────────────────

def start_verify(path: object, password: str | None) -> Job:
    f = _archive_path(path)

    def work(job: Job) -> None:
        job.total = f.stat().st_size
        job.stage = "check"
        info: dict[str, Any] = {}
        header, manifest = _read_counting_file(job, f, password, info=info)
        job.result.update(_describe(header, manifest, sealed=info["sealed"]))
        job.message = "This backup is complete and reads back correctly."
        if not info["sealed"]:
            # R8-BACKUP-3: the check can't tell who made an unlocked file.
            # Keyed on whether the lock was opened (R8M-ARCHIVES-4), never
            # on the archive's own word about itself.
            job.message += (" It has no password lock, so anyone who could reach the file could have "
                            "changed it, and this doesn't show who made it: restore only a backup you made.")

    return _start("verify", work)


def _read_counting_file(job: Job, f: Path, password: str | None, **kw: Any) -> tuple[dict, dict]:
    """read_archive with progress counted in archive bytes (the plain
    tar's size is close to the file's either way)."""
    return archive.read_archive(f, password, tick=job.tick, cancelled=job.cancelled, **kw)


def _describe(header: dict, manifest: dict, *, sealed: bool) -> dict[str, Any]:
    return {"made_at": header.get("made_at"), "domovoi_version": header.get("domovoi_version"),
            "include_media": bool(header.get("include_media")), "encrypted": sealed,
            "plugins": [p for p in header.get("plugins") or [] if isinstance(p, dict)][:200],
            "files": manifest.get("count"), "bytes": manifest.get("total")}


# ─── Restore ──────────────────────────────────────────────────────────────

class _Restorer:
    def __init__(self, job: Job, pg: pgmod.Pg, ts: str) -> None:
        self.job = job
        self.pg = pg
        # Inside the house's own state folder (R8M-ARCHIVES-7): never beside
        # ~/.domovoi, where a Files library rooted at the home folder lists it.
        # Not in a backup (``house_backup`` is skipped), refused as a place
        # to keep one, and refused by Files with ~/.domovoi.
        self.staging = state_dir() / f"{RESTORE_PREFIX}{ts}"
        self.before = state_dir() / f"{BEFORE_PREFIX}{ts}"
        self.roots = {kind: path for kind, path in c.media_roots()}
        self.env: dict[str, Any] | None = None
        self.media_added = 0
        self.media_same = 0
        self.media_kept = 0
        self.media_skipped = 0
        #: {kind or "home": member paths below it, and their folders}:
        #: how a backup without ``roots`` in its header gets them worked out.
        self.rels: dict[str, set[str]] = {}

    def on_member(self, name: str, size: int, reader: Any):
        if name == c.ENV:
            try:
                doc = json.loads(reader.read().decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                doc = None
            env = doc if isinstance(doc, dict) else {}
            return lambda digest: setattr(self, "env", env)
        if name.startswith(c.HOME):
            pathsmod.add_rel(self.rels, "home", name[len(c.HOME):])
        if name == c.DB or name.startswith(c.HOME):
            target = self.staging / name
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            _copy_to(reader, target)
            return None  # staged: used only after the whole pass matched
        if name.startswith(c.MEDIA):
            return self._media(name, reader)
        raise archive.ArchiveError("the backup holds something a backup never does")

    def _media(self, name: str, reader: Any):
        parts = c.safe_parts(name)
        assert parts is not None
        if len(parts) < 3 or not c.is_media_kind(parts[1]) or parts[1] not in self.roots:
            self.media_skipped += 1
            return None
        pathsmod.add_rel(self.rels, parts[1], "/".join(parts[2:]))
        root = self.roots[parts[1]]
        root.mkdir(parents=True, exist_ok=True)
        target = root.joinpath(*parts[2:])
        root_real = os.path.normcase(os.path.realpath(root))
        target.parent.mkdir(parents=True, exist_ok=True)
        if not c.within(os.path.normcase(os.path.realpath(target.parent)), root_real) or target.is_symlink():
            self.media_skipped += 1
            return None
        if target.exists():
            return self._compare(target, reader)
        tmp = target.with_name(f".{target.name}.domovoi-restoring")
        _copy_to(reader, tmp)

        def commit(digest: str) -> None:
            if target.exists():
                tmp.unlink(missing_ok=True)
                self.media_kept += 1
                return
            os.replace(tmp, target)
            self.media_added += 1

        self._tmp_media = tmp
        return commit

    def _compare(self, target: Path, reader: Any):
        import hashlib

        h = hashlib.sha256()
        try:
            with open(target, "rb") as f:
                for block in iter(lambda: f.read(1 << 20), b""):
                    h.update(block)
        except OSError:
            self.media_kept += 1
            return None
        mine = h.hexdigest()

        def done(digest: str) -> None:
            if digest == mine:
                self.media_same += 1
            else:
                self.media_kept += 1

        return done

    def place_home(self) -> int:
        src = self.staging / "home"
        home = c.home_dir()
        home.mkdir(parents=True, exist_ok=True)
        home_real = os.path.normcase(os.path.realpath(home))
        n = 0
        if not src.is_dir():
            return 0
        for path, rel, _ in c.walk_files(src, skip_dirs=[]):
            if c.home_skipped(rel):
                continue
            dest = home.joinpath(*rel.split("/"))
            dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if not c.within(os.path.normcase(os.path.realpath(dest.parent)), home_real) or dest.is_symlink():
                continue
            if dest.exists():
                keep = self.before.joinpath(*rel.split("/"))
                keep.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                shutil.copy2(dest, keep)
            os.chmod(path, 0o600)
            try:
                os.replace(path, dest)
            except OSError:
                shutil.copyfile(path, dest)
                os.chmod(dest, 0o600)
            n += 1
        return n

    def cleanup(self) -> None:
        shutil.rmtree(self.staging, ignore_errors=True)
        tmp = getattr(self, "_tmp_media", None)
        if tmp is not None:
            Path(tmp).unlink(missing_ok=True)


def _copy_to(reader: Any, target: Path) -> None:
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "wb") as out:
        for block in iter(lambda: reader.read(archive.READ_CHUNK), b""):
            out.write(block)


def version_problem(header: dict) -> str | None:
    """Why this Domovoi can't take a backup, or None. Older is fine (the
    migrations bring it up to date); newer never is."""
    theirs = header.get("migrations")
    if isinstance(theirs, list):
        unknown = sorted({int(v) for v in theirs if isinstance(v, int)} - c.local_migrations())
        if unknown:
            return (f"this backup was made by a newer Domovoi ({header.get('domovoi_version') or 'unknown version'}): "
                    "update this Domovoi first, then restore")
    if c.version_tuple(header.get("domovoi_version")) > c.version_tuple(c.domovoi_version()):
        return (f"this backup was made by a newer Domovoi ({header.get('domovoi_version')}, this one is "
                f"{c.domovoi_version()}): update this Domovoi first, then restore")
    return None


def needs_migrations(header: dict) -> bool:
    theirs = header.get("migrations")
    if not isinstance(theirs, list):
        return False
    have = {int(v) for v in theirs if isinstance(v, int)}
    return bool(c.local_migrations() - have)


def run_migrations() -> None:
    """The database migrations, as domovoi-db.service runs them."""
    compose_dir = Path(__file__).resolve().parents[1]
    r = subprocess.run(["docker", "compose", "run", "--rm", "flyway"], cwd=compose_dir,
                       stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=900)
    if r.returncode != 0:
        raise pgmod.PgError("the database update after the restore failed")


#: What a restore says when the backed-up house's folders are unknown.
PATHS_UNKNOWN = ("Media paths from the old house couldn't be matched to this house's folders (an older backup "
                 "doesn't record them). The next scan lists the files in this house's folders, so a song can "
                 "be listed twice; the scan doesn't remove the entries that name the old folders.")


def match_paths(pg: pgmod.Pg, db: str, header: dict, rels: dict[str, set[str]]) -> dict[str, Any]:
    """Point the stored file paths in restored database ``db`` from the
    backed-up house's folders at this house's, in one transaction, before
    it is swapped in (so before Domovoi restarts and any scan runs)."""
    async def go() -> dict[str, Any]:
        import asyncpg

        conn = await asyncpg.connect(pg.t.dsn(db), timeout=15)
        try:
            mine = pathsmod.house_roots()
            theirs = pathsmod.clean_roots(header.get("roots"))
            how = "backup" if theirs else "none"
            if not theirs:
                theirs = pathsmod.infer_roots(await pathsmod.stored_paths(conn), rels)
                how = "worked out" if theirs else "none"
            async with conn.transaction():
                out = await pathsmod.rewrite(conn, pathsmod.pairs(theirs, mine), mine)
            out["roots"] = how
            return out
        finally:
            await conn.close()

    return pgmod._run_async(go())


def carry_house_id(pg: pgmod.Pg, db: str) -> None:
    """A backup from before 1.6.2 holds no house id (domovoi/house_id.py).
    Give restored database ``db`` this house's, so browsers that paired
    with it keep what they hold. A backup that has one keeps its own: it
    is that house. Never fails a restore."""
    async def go() -> None:
        import asyncpg

        live = await asyncpg.connect(pg.t.dsn(), timeout=10)
        try:
            value = await live.fetchval("SELECT value::text FROM household_settings WHERE key = 'house_id'")
        finally:
            await live.close()
        if not value:
            return
        conn = await asyncpg.connect(pg.t.dsn(db), timeout=10)
        try:
            await conn.execute(
                "INSERT INTO household_settings (key, value) VALUES ('house_id', $1::jsonb) "
                "ON CONFLICT (key) DO NOTHING", value)
        finally:
            await conn.close()

    try:
        pgmod._run_async(go())
    except Exception as e:  # noqa: BLE001 - browsers pair again, nothing more
        log.warning("house restore: the house id was not carried over (%s)", type(e).__name__)


#: Injectable for tests.
CARRY_HOUSE_ID: Callable[[pgmod.Pg, str], None] = carry_house_id
MATCH_PATHS: Callable[[pgmod.Pg, str, dict, dict[str, set[str]]], dict[str, Any]] = match_paths
MIGRATE: Callable[[], None] = run_migrations
RESTART: Callable[[], bool] | None = None


def _restart_now(loop: asyncio.AbstractEventLoop | None) -> bool:
    if RESTART is not None:
        return RESTART()
    try:
        from domovoi import self_restart

        ok, _ = self_restart.capable()
        if not ok or loop is None:
            return False
        asyncio.run_coroutine_threadsafe(self_restart.restart(restart_anyway=True), loop)
        return True
    except Exception:  # noqa: BLE001 - the page says to restart by hand
        return False


def start_restore(path: object, password: str | None,
                  loop: asyncio.AbstractEventLoop | None = None) -> Job:
    """``loop``: the core's event loop, which the restart at the end is run
    on. A caller that runs this in a thread must pass it."""
    f = _archive_path(path)
    if loop is None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None

    def work(job: Job) -> None:
        _do_restore(job, f, password, loop)

    return _start("restore", work)


def _do_restore(job: Job, f: Path, password: str | None, loop) -> None:
    pg = PG_FACTORY()
    size = f.stat().st_size
    job.total = size * 2
    job.stage = "check"
    info: dict[str, Any] = {}
    header, manifest = _read_counting_file(job, f, password, info=info)
    problem = version_problem(header)
    if problem:
        raise Refused(problem)
    job.result.update(_describe(header, manifest, sealed=info["sealed"]))
    expect = {e["name"]: (e["size"], e["sha256"]) for e in manifest["files"]}
    if c.DB not in expect:
        raise archive.ArchiveError("this backup has no database in it")
    ts = time.strftime("%Y%m%d%H%M%S", time.gmtime())
    r = _Restorer(job, pg, ts)
    restored_db: str | None = None
    try:
        job.stage = "read"
        _private_state_dir()
        r.staging.mkdir(mode=0o700)
        _read_counting_file(job, f, password, on_member=r.on_member, expect=expect)
        job.stage = "database"
        restored_db = pg.restore_into_new(r.staging / c.DB, cancelled=job.cancelled)
        if job.cancel_requested:
            raise archive.Cancelled()
        job.stage = "paths"
        matched = MATCH_PATHS(pg, restored_db, header, r.rels)
        job.result.update(paths_moved=sum(matched["moved"].values()), paths_moved_by=matched["moved"],
                          paths_outside=matched["outside"], paths_outside_count=matched["outside_count"],
                          paths_roots=matched["roots"])
        notes = []
        if matched["outside_count"] and matched["roots"] == "none":
            notes.append(PATHS_UNKNOWN)
        elif matched["outside_count"]:
            notes.append(f"{matched['outside_count']} stored file "
                         f"{'path was' if matched['outside_count'] == 1 else 'paths were'} outside this house's "
                         "folders and stayed as they were; the next scan lists those files if they are here.")
        job.result["paths_note"] = notes[0] if notes else None
        if job.cancel_requested:
            raise archive.Cancelled()
        CARRY_HOUSE_ID(pg, restored_db)
        # Point of no return.
        job.cancellable = False
        job.stage = "switch"
        old = pg.swap_in(restored_db)
        restored_db = None
        job.result["previous_database"] = old
        job.stage = "settings"
        job.result["settings_files"] = r.place_home()
        job.result["dashboard_settings"] = len(c.apply_env_settings(r.env or {}))
        job.result.update(media_added=r.media_added, media_same=r.media_same, media_kept=r.media_kept,
                          media_skipped=r.media_skipped)
        if needs_migrations(header):
            job.stage = "migrate"
            try:
                MIGRATE()
                job.result["migrated"] = True
            except Exception as e:  # noqa: BLE001 - said plainly; the restart runs them too
                job.result["migrated"] = False
                log.warning("house restore: migrations failed (%s)", type(e).__name__)
        job.stage = "restart"
        job.result["restarting"] = _restart_now(loop)
        job.message = ("The house was restored. Domovoi is restarting; then sign in with the admin password "
                       "of the house you backed up." if job.result["restarting"] else
                       "The house was restored. Restart Domovoi to finish, then sign in with the admin "
                       "password of the house you backed up.")
        if job.result.get("paths_note"):
            job.message += " " + job.result["paths_note"]
        _write_last_restore(job)
        log.warning("house restored from a backup (made %s, Domovoi %s)", header.get("made_at"),
                    header.get("domovoi_version"))
    finally:
        if restored_db is not None:
            pg.drop(restored_db)
        r.cleanup()


def _write_last_restore(job: Job) -> None:
    try:
        d = state_dir()
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
        doc = {"at": _iso(time.time()), "message": job.message, "result": job.result}
        tmp = d / f".{LAST_RESTORE}.{secrets.token_hex(4)}.tmp"
        tmp.write_text(json.dumps(doc, indent=1), encoding="utf-8")
        os.replace(tmp, d / LAST_RESTORE)
    except OSError:
        pass


def last_restore() -> dict[str, Any] | None:
    try:
        doc = json.loads((state_dir() / LAST_RESTORE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def tidy_at_start() -> None:
    """Remove what a job cut short by a restart left behind: restore
    staging folders. (A partial archive is in the admin's folder, hidden,
    and named ``.<name>.partial``; it is removed the next time a backup
    goes to that folder.) A plain database dump left by a killed backup is
    removed too."""
    _sweep_dumps()
    try:
        for d in state_dir().glob(f"{RESTORE_PREFIX}*"):
            if d.is_dir() and not d.is_symlink():
                shutil.rmtree(d, ignore_errors=True)
    except OSError:
        pass
