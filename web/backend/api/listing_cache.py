"""Cached filesystem listings behind the paged Videos and Files lists.

Videos and Files have no database index: the answer is whatever is on disk.
Before paging that was one walk per request, and a request was the whole
list. With paging a list is read a page at a time, so walking the tree for
every page would multiply the cost by the number of pages. A cold walk of
10,000 videos took ~2 s on the Windows dev box and a cold listing of one
10,000-entry folder ~6 s (measured 2026-10-11); this module makes every
page after the first a lookup.

**What is cached.** A :class:`Snapshot` — the walked rows, a lowercase
search string per row, and the mtime of every directory the walk read —
per key: ``(library id, root, …)`` for a library walk (Videos), and
``(library id, root, folder)`` for one folder (Files). Sorted views are
built lazily, once per sort, and kept on the snapshot.

**When it is thrown away** (checked on every request; the check is one
``stat`` per directory, ~0.5 ms for a 100-folder library — a listing that
read more than :data:`VALIDATE_ALWAYS_DIRS` folders is re-checked at most
every :data:`VALIDATE_EVERY_SEC`, so scrolling a 5,000-folder library
doesn't stat 5,000 folders per page):

* any directory the walk read has a different mtime — a file or folder
  added, removed or renamed in it, by anyone, through any process (the
  core, a plugin, a person at the server's desktop);
* a directory it read is gone;
* it is older than :data:`MAX_AGE_SEC` — the backstop for a change no
  directory mtime records (a file rewritten in place changes its own size
  and mtime but not its folder's; some removable-drive filesystems don't
  keep folder mtimes);
* :func:`invalidate` — the Files writes (upload / delete / move / import)
  and every Documents save drop that library's snapshots at once, so the
  writer's next page shows its own change even when no folder mtime moved
  (a document saved in place). The Music upload and delete only add or
  remove files, which their folder's mtime already says;
* ``refresh=true`` on the request (the pages' Rescan / pull-to-refresh).

**Telling the pages.** Every invalidation counts as a change of that
library (:func:`changes`), and the state poll's tick looks for changes on
disk under the listings people are viewing (:func:`sweep_in_use`). The
``files`` realtime channel pushes the counts as ``files.changed``, and the
Videos and Files pages (web and app) re-read when it moves: an upload from
a phone, a delete, a picture a plugin saved, shows up without leaving the
page.

**Memory** (owner decision 2026-10-12: the walk has no count caps any
more, so one library can be very large). The budget is in bytes,
:data:`MAX_CACHE_BYTES`, estimated per row: measured 2026-10-12 at 50,000
rows, a walked video row with its search text is ~520 B and a folder entry
~560 B (:data:`ROW_BYTES` = 600), and each sorted view adds ~190 B a row
(:data:`VIEW_ROW_BYTES` = 200). Past the budget — or past
:data:`MAX_SNAPSHOTS` listings — the least recently used listings go,
except that a listing read in the last :data:`IN_USE_SEC` is never evicted
to make room: a library bigger than the whole budget stays cached alone
while someone scrolls it (the budget is exceeded, and a warning logged)
rather than being re-walked on every page. It goes once it idles.

**Kept across restarts** (2026-11-29, the disk-pace work). A library walk
asked for with ``persist=True`` (the Videos walk) is also written to a
small file under ``~/.domovoi/cache/listings``. After a restart the first
read loads it instead of walking: it is checked exactly like a listing in
memory (every folder's mtime, then :data:`MAX_AGE_SEC` counted in wall
time from when it was walked), so a folder that changed while the server
was down still re-walks. :func:`invalidate` deletes the library's files
with its in-memory listings; ``refresh=true`` walks and rewrites. On a
house whose media folders sit on a Windows drive reached from WSL, a cold
walk is a stat per file over drvfs — the restart was paying it in full.

**How long a listing lives.** Folder mtimes catch every add, remove and
rename, and every write through this process invalidates at once, so
:data:`MAX_AGE_SEC` only backstops a file rewritten in place (its folder's
mtime doesn't move). It is six hours; a host media watcher (the Mac's,
``domovoi/host_media.py`` → ``media_files_changed``) invalidates sooner.
:func:`sweep_in_use` runs at most every :data:`SWEEP_EVERY_SEC`, not on
every 1.5 s state tick: each sweep stats every folder a viewed listing
read, which over drvfs is real disk work.

**Row lookups without the disk** (:func:`find_row`): the poster route asks
for a walked row by its library and path — the file's size and mtime are
already in it — so a saved poster is served with no registry rebuild and
no stat of the video.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Hashable, Optional

log = logging.getLogger(__name__)

MAX_AGE_SEC = 6 * 3600.0
# The in-use sweep (the state poll's tick asks every 1.5 s) runs at most
# this often.
SWEEP_EVERY_SEC = 20.0
# The on-disk format of a kept listing; a file of another version is ignored.
PERSIST_VERSION = 1
MAX_SNAPSHOTS = 64
# The memory budget and its per-row estimate (see the module docstring).
MAX_CACHE_BYTES = 256 * 1024 * 1024
ROW_BYTES = 600
VIEW_ROW_BYTES = 200
# A listing read this recently is in use: never evicted to make room.
IN_USE_SEC = 120.0
# A listing that read more folders than this re-checks their mtimes at most
# this often (a smaller one checks on every request).
VALIDATE_ALWAYS_DIRS = 2000
VALIDATE_EVERY_SEC = 2.0
# Filter results kept per listing (a search scrolled page by page).
_MEMO_MAX = 8


@dataclass
class Snapshot:
    rows: list[dict[str, Any]]
    hay: list[str]                       # lowercase search text, parallel to rows
    dirs: dict[str, int]                 # directory → st_mtime_ns when read
    truncated: bool = False
    built_at: float = field(default_factory=time.monotonic)
    expired: bool = False                # set by invalidate() on a snapshot in use
    stopped: Optional[str] = None        # why a truncated walk stopped ("time")
    used_at: float = field(default_factory=time.monotonic)
    validated_at: float = field(default_factory=time.monotonic)
    _views: dict[str, tuple[list[dict[str, Any]], list[tuple], list[int]]] = field(
        default_factory=dict
    )
    _memo: "OrderedDict[Hashable, Any]" = field(default_factory=OrderedDict)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _by_rel: Optional[dict[str, dict[str, Any]]] = None

    def row_by_rel(self, rel: str) -> Optional[dict[str, Any]]:
        """The walked row whose ``rel`` is ``rel`` (an index built once per
        snapshot; a snapshot is never mutated, it is replaced)."""
        with self._lock:
            if self._by_rel is None:
                self._by_rel = {r["rel"]: r for r in self.rows if "rel" in r}
            return self._by_rel.get(rel)

    def est_bytes(self) -> int:
        return len(self.rows) * (ROW_BYTES + VIEW_ROW_BYTES * len(self._views))

    def memo(self, key: Hashable, compute: Callable[[], Any]) -> Any:
        """``compute()`` once per ``key`` for this snapshot (a search's
        matching rows, say), the last few kept: scrolling a filtered list
        doesn't re-scan every row per page."""
        with self._lock:
            if key in self._memo:
                self._memo.move_to_end(key)
                return self._memo[key]
        value = compute()
        with self._lock:
            self._memo[key] = value
            while len(self._memo) > _MEMO_MAX:
                self._memo.popitem(last=False)
        return value

    def view(
        self, sort: str, key: Callable[[dict[str, Any]], tuple],
    ) -> tuple[list[dict[str, Any]], list[tuple], list[int]]:
        """(rows sorted by ``key``, their keys, each one's index into
        ``rows``/``hay``). Built once per sort per snapshot."""
        with self._lock:
            got = self._views.get(sort)
            if got is None:
                order = sorted(range(len(self.rows)), key=lambda i: key(self.rows[i]))
                got = (
                    [self.rows[i] for i in order],
                    [key(self.rows[i]) for i in order],
                    order,
                )
                self._views[sort] = got
            return got

    def fresh(self) -> bool:
        now = time.monotonic()
        if self.expired or now - self.built_at > MAX_AGE_SEC:
            return False
        if len(self.dirs) > VALIDATE_ALWAYS_DIRS and now - self.validated_at < VALIDATE_EVERY_SEC:
            return True
        for path, mtime_ns in self.dirs.items():
            try:
                if os.stat(path).st_mtime_ns != mtime_ns:
                    return False
            except OSError:
                return False
        self.validated_at = now
        return True


_lock = threading.Lock()
_snapshots: "OrderedDict[Hashable, Snapshot]" = OrderedDict()
_build_locks: dict[Hashable, threading.Lock] = {}
# Bumped per library by invalidate(); a build that started before the bump
# is handed back to its caller but not kept.
_generations: dict[str, int] = {}
_global_generation = 0
stats = {"hits": 0, "builds": 0, "restored": 0}
_last_sweep = [float("-inf")]


def _library_of(key: Hashable) -> Optional[str]:
    return key[0] if isinstance(key, tuple) and key and isinstance(key[0], str) else None


def get(
    key: Hashable,
    build: Callable[[], Snapshot],
    *,
    force: bool = False,
    persist: bool = False,
) -> Snapshot:
    """The snapshot for ``key``, built (or rebuilt) when missing, stale or
    ``force``. Sync — callers run it in a worker thread. One build per key
    at a time: concurrent page requests for a cold list wait for the one
    walk instead of each starting their own. ``key[0]`` must be the
    library id (that is what :func:`invalidate` matches). With ``persist``
    the listing is also kept on disk (``key`` must be a tuple of strings)
    and a cold read loads it from there, checked like any other."""
    lib = _library_of(key)
    with _lock:
        build_lock = _build_locks.setdefault(key, threading.Lock())
    with build_lock:
        with _lock:
            gen = (_global_generation, _generations.get(lib, 0) if lib else 0)
            snap = _snapshots.get(key)
            if snap is not None:
                _snapshots.move_to_end(key)
        if snap is None and persist and not force:
            snap = _restore(key)
            if snap is not None and snap.fresh():
                stats["restored"] += 1
                snap.used_at = time.monotonic()
                with _lock:
                    if (_global_generation, _generations.get(lib, 0) if lib else 0) == gen:
                        _snapshots[key] = snap
                        _snapshots.move_to_end(key)
                        _evict(keep=key)
                return snap
            snap = None
        if snap is not None and not force and snap.fresh():
            stats["hits"] += 1
            snap.used_at = time.monotonic()
            return snap
        with _lock:
            gen = (_global_generation, _generations.get(lib, 0) if lib else 0)
        snap = build()
        stats["builds"] += 1
        kept = False
        with _lock:
            now = (_global_generation, _generations.get(lib, 0) if lib else 0)
            if now == gen:
                _snapshots[key] = snap
                _snapshots.move_to_end(key)
                _evict(keep=key)
                kept = True
        if kept and persist:
            _save(key, snap, gen)
        return snap


# ─── Kept on disk (persist=True) ─────────────────────────────────────────────
def persist_dir() -> Path:
    """Where kept listings live (read at call time: tests move HOME)."""
    return Path(os.path.expanduser("~/.domovoi/cache/listings"))


def _lib_tag(library_id: str) -> str:
    return hashlib.sha1(library_id.encode("utf-8", "surrogatepass")).hexdigest()[:16]


def _persist_path(key: Hashable) -> Optional[Path]:
    lib = _library_of(key)
    if lib is None or not isinstance(key, tuple) or not all(isinstance(k, str) for k in key):
        return None
    whole = hashlib.sha1(json.dumps(list(key)).encode("utf-8", "surrogatepass")).hexdigest()[:24]
    return persist_dir() / f"{_lib_tag(lib)}-{whole}.json"


def _save(key: Hashable, snap: Snapshot, gen: tuple[int, int]) -> None:
    """Write ``snap`` beside the others, whole or not at all. A write that
    an :func:`invalidate` overtook is deleted again."""
    path = _persist_path(key)
    if path is None:
        return
    body = {
        "version": PERSIST_VERSION,
        "key": list(key),   # type: ignore[arg-type]
        "walked_at": time.time() - (time.monotonic() - snap.built_at),
        "rows": snap.rows, "hay": snap.hay, "dirs": snap.dirs,
        "truncated": snap.truncated, "stopped": snap.stopped,
    }
    tmp = path.with_name(f"{path.stem}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(body, f, separators=(",", ":"))
        os.replace(tmp, path)
    except (OSError, TypeError, ValueError) as e:
        log.debug("listing cache: could not keep %s on disk: %s", path.name, e)
        try:
            tmp.unlink()
        except OSError:
            pass
        return
    lib = _library_of(key)
    with _lock:
        now = (_global_generation, _generations.get(lib, 0) if lib else 0)
    if now != gen:
        try:
            path.unlink()
        except OSError:
            pass


def _restore(key: Hashable) -> Optional[Snapshot]:
    """The kept listing for ``key``, its age carried over in wall time; None
    when there is none or it can't be read."""
    path = _persist_path(key)
    if path is None:
        return None
    try:
        with open(path, encoding="utf-8") as f:
            body = json.load(f)
    except (OSError, ValueError):
        return None
    try:
        if body.get("version") != PERSIST_VERSION or tuple(body.get("key") or ()) != key:
            return None
        rows, hay, dirs = body["rows"], body["hay"], body["dirs"]
        if not (isinstance(rows, list) and isinstance(hay, list) and isinstance(dirs, dict)
                and len(rows) == len(hay)):
            return None
        age = max(0.0, time.time() - float(body["walked_at"]))
    except (KeyError, TypeError, ValueError):
        return None
    now = time.monotonic()
    return Snapshot(
        rows=rows, hay=hay, dirs={str(k): int(v) for k, v in dirs.items()},
        truncated=bool(body.get("truncated")), stopped=body.get("stopped"),
        built_at=now - age, used_at=now,
        # Never trusted unchecked: the first fresh() stats every folder.
        validated_at=float("-inf"),
    )


def _forget_on_disk(library_id: Optional[str]) -> None:
    folder = persist_dir()
    pattern = "*.json" if library_id is None else f"{_lib_tag(library_id)}-*.json"
    try:
        doomed = list(folder.glob(pattern))
    except OSError:
        return
    for p in doomed:
        try:
            p.unlink()
        except OSError:
            pass


def find_row(
    library_id: str, rel: str, family: str, root: Optional[str] = None,
) -> Optional[tuple[Path, dict[str, Any]]]:
    """``(library root, walked row)`` for ``rel`` in a cached walk of
    ``library_id`` (rooted at ``root`` when given) whose key's third part
    is ``family`` ("videos"), or None. Reads memory only: no stat, no
    freshness check (a stale row is at worst an older poster, until the
    sweep or an invalidate replaces it)."""
    with _lock:
        snaps = [
            (k, s) for k, s in _snapshots.items()
            if not s.expired and _library_of(k) == library_id
            and len(k) >= 3 and k[2] == family   # type: ignore[arg-type]
            and (root is None or k[1] == root)   # type: ignore[index]
        ]
    for k, s in snaps:
        row = s.row_by_rel(rel)
        if row is not None:
            return Path(k[1]), row   # type: ignore[index]
    return None


def _evict(keep: Hashable) -> None:
    """Make room (under ``_lock``): least recently used first, never ``keep``
    (just built), and never a listing in use for want of BYTES — only the
    count bound may take one of those."""
    now = time.monotonic()
    total = sum(x.est_bytes() for x in _snapshots.values())
    for key in list(_snapshots):
        if total <= MAX_CACHE_BYTES and len(_snapshots) <= MAX_SNAPSHOTS:
            return
        if key == keep:
            continue
        snap = _snapshots[key]
        if now - snap.used_at < IN_USE_SEC and len(_snapshots) <= MAX_SNAPSHOTS:
            continue
        total -= snap.est_bytes()
        del _snapshots[key]
        _build_locks.pop(key, None)
    if total > MAX_CACHE_BYTES:
        log.warning(
            "listing cache over its budget (~%d MB of %d MB) — every listing in it is in use",
            total // (1024 * 1024), MAX_CACHE_BYTES // (1024 * 1024),
        )


def cached_bytes() -> int:
    """The cache's estimated size (tests, diagnostics)."""
    with _lock:
        return sum(x.est_bytes() for x in _snapshots.values())


def invalidate(library_id: Optional[str] = None) -> None:
    """Forget every snapshot of ``library_id`` (all of them when None). Call
    after any write this process makes into a library."""
    global _global_generation
    with _lock:
        for key in list(_snapshots):
            if library_id is None or _library_of(key) == library_id:
                _snapshots.pop(key).expired = True
        if library_id is None:
            _global_generation += 1
        else:
            _generations[library_id] = _generations.get(library_id, 0) + 1
    _forget_on_disk(library_id)


def changes() -> dict[str, int]:
    """How many times each library changed, as far as this process knows:
    ``{library id: count}``, plus ``"*"`` for an invalidate-everything. The
    state socket's ``files`` channel (``web/backend/realtime.py``) pushes it,
    so a Videos or Files page on screen re-reads when the number moves:
    after a write here (:func:`invalidate`) or a change on disk that
    :func:`sweep_in_use` saw."""
    with _lock:
        out = dict(_generations)
        if _global_generation:
            out["*"] = _global_generation
        return out


def sweep_in_use(*, force: bool = False) -> list[str]:
    """The libraries whose listing someone is looking at (read in the last
    :data:`IN_USE_SEC`) that changed on disk since it was walked: a folder
    it read has a new mtime, or is gone — a file landed or left through any
    process (the core, a plugin, a person at the server). Each one is
    invalidated, which moves :func:`changes`; nothing else is read.

    Called on the state poll's tick. A listing that read more than
    :data:`VALIDATE_ALWAYS_DIRS` folders is checked at most every
    :data:`VALIDATE_EVERY_SEC`, as a request would; its age alone
    (:data:`MAX_AGE_SEC`) is not a change, so an idle page is not re-read
    every few minutes for nothing.

    At most once per :data:`SWEEP_EVERY_SEC` (``force`` aside): a call
    sooner returns ``[]`` and reads nothing."""
    now = time.monotonic()
    with _lock:
        if not force and now - _last_sweep[0] < SWEEP_EVERY_SEC:
            return []
        _last_sweep[0] = now
        candidates = [
            (key, snap) for key, snap in _snapshots.items()
            if not snap.expired and now - snap.used_at < IN_USE_SEC and _library_of(key)
        ]
    changed: list[str] = []
    for key, snap in candidates:
        lib = _library_of(key)
        if lib in changed:
            continue
        if len(snap.dirs) > VALIDATE_ALWAYS_DIRS and now - snap.validated_at < VALIDATE_EVERY_SEC:
            continue
        moved = False
        for path, mtime_ns in list(snap.dirs.items()):
            try:
                if os.stat(path).st_mtime_ns != mtime_ns:
                    moved = True
                    break
            except OSError:
                moved = True
                break
        if moved:
            changed.append(lib)
        else:
            snap.validated_at = now
    for lib in changed:
        invalidate(lib)
    return changed


def clear() -> None:
    """Drop everything (tests)."""
    global _global_generation
    with _lock:
        _global_generation += 1
        _snapshots.clear()
        _build_locks.clear()
        _generations.clear()
        stats["hits"] = 0
        stats["builds"] = 0
        stats["restored"] = 0
        _last_sweep[0] = float("-inf")
    _forget_on_disk(None)
