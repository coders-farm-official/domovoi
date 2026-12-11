"""The media catalogue: which image and video files the house has, kept in
``media_items`` (V078) by a cheap walk.

* **stat() only.** The walk lists folders and reads each file's size and
  modified time; it never opens a file. (A renamed file's fingerprint is
  the one read, and it goes through the 20 MB/s bucket.)
* **New, changed, gone.** A file is new or changed when its size or
  modified time differ; a change re-queues it and drops the old results
  (unless only the modified time moved and the fingerprint is the same:
  then the results, confirmed faces included, stay).
* **Missing is not deleted** (security review 2026-11-23, M10). A file
  not seen is first marked missing (``missing_since``, ``missed_walks``,
  V080) and its row, results, face confirmations and names stay. It is
  deleted only after :data:`MISSING_GRACE_WALKS` complete walks and
  :data:`MISSING_GRACE_S` (:data:`MASS_LOSS_GRACE_S` when one walk lost more
  than :data:`MASS_LOSS_SHARE` of the library). Nothing is even counted
  as missing when the walk was not complete: a folder that could not be
  listed, or the :data:`MAX_FILES` cap reached. A library whose root is
  not there, or cannot be listed, or walks EMPTY while it has rows (an
  empty mount point: a USB drive or a NAS not up yet) is marked not
  present and keeps every row: it may come back.
* **Moved or renamed.** A new path whose size matches a vanished or
  missing row with a fingerprint (in this library or, for a missing row,
  any other) is fingerprinted; a match moves the row, results and all.
* **Excluded folders** (``media_excluded``): never catalogued, and their
  rows (with every result) are deleted.
* **New arrivals.** Files found after a library's first complete walk are
  ``new_arrival`` (the daytime trickle takes only those); the first walk's
  files are the backlog, done at night.

**Which libraries** (:func:`libraries`, design §2: photos are "any image
in any library the household leaves in", videos "each file the Videos tab
lists"): the core Pictures library (images and videos) and Videos library
(videos) first, then every other Files library
(``web/backend/api/files_security.py``): the other core folders (Music,
Audiobooks, Podcasts, Documents: their videos only, since album covers and
scanned pages aren't photos), enabled plugins' media libraries and present
removable drives (images and videos). A root inside one already listed,
or holding one, is left out, so no file is catalogued twice. Any of them,
or any folder in one, can be excluded (``media_excluded``).

Core-internal; the web's settings routes read :func:`libraries` too.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from sqlalchemy import text

from domovoi.media_understanding import ratelimit

log = logging.getLogger(__name__)

IMAGE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".gif", ".bmp",
                              ".tif", ".tiff", ".avif"})
VIDEO_EXTENSIONS = frozenset({".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi", ".mpg", ".mpeg",
                              ".3gp", ".wmv", ".ts", ".mts", ".m2ts"})
#: One walk lists at most this many files per library (a runaway tree
#: can't hold the catalogue up forever; the rest waits for the next walk).
MAX_FILES = 500_000
#: How often a full walk is due without a "Rescan".
WALK_EVERY_S = 3600.0
#: A file not seen is deleted only after this many complete walks...
MISSING_GRACE_WALKS = 3
#: ...and this long since it was first missed.
MISSING_GRACE_S = 24 * 3600.0
#: When one walk loses more than this share of a library's rows (and at
#: least :data:`MASS_LOSS_MIN` of them), the grace is :data:`MASS_LOSS_GRACE_S`.
MASS_LOSS_SHARE = 0.25
MASS_LOSS_MIN = 20
MASS_LOSS_GRACE_S = 14 * 24 * 3600.0


@dataclass(frozen=True)
class Library:
    id: str
    root: Path
    kinds: frozenset[str]
    label: str = ""

    def kind_of(self, name: str) -> str | None:
        ext = os.path.splitext(name)[1].lower()
        if "image" in self.kinds and ext in IMAGE_EXTENSIONS:
            return "image"
        if "video" in self.kinds and ext in VIDEO_EXTENSIONS:
            return "video"
        return None


def core_libraries(settings: Any = None) -> list[Library]:
    """Pictures (images and videos) and Videos (videos). A root inside the
    other one is left out, so no file is catalogued twice."""
    if settings is None:
        from domovoi.config import settings as live

        settings = live
    out: list[Library] = []
    for lib_id, attr, kinds, label in (("core:pictures", "pictures_dir", {"image", "video"}, "Pictures"),
                                       ("core:videos", "videos_dir", {"video"}, "Videos")):
        raw = getattr(settings, attr, None)
        if not raw:
            continue
        root = Path(str(raw)).expanduser().resolve(strict=False)
        if any(_within(root, o.root) for o in out):
            continue
        out.append(Library(lib_id, root, frozenset(kinds), label))
    return out


#: Core Files libraries whose images are not photos (album covers, scanned
#: pages): only their videos are catalogued.
VIDEO_ONLY_CORE = frozenset({"core:music", "core:audiobooks", "core:podcasts", "core:documents"})
#: Files views that are not folders of their own.
_NOT_FOLDERS = frozenset({"core:other"})
#: How long the list of the other Files libraries is kept (it reads the
#: plugins table and looks for removable drives).
OTHER_LIBRARIES_TTL_S = 60.0
_other_cache: tuple[float, list[Library]] | None = None


async def _plugin_rows(s: Any) -> list[dict[str, Any]]:
    import json

    if s is None:
        from domovoi.db.session import session_scope

        async with session_scope() as own:
            return await _plugin_rows(own)
    try:
        rows = (await s.execute(text(
            "SELECT slug, name, enabled, status, install_dir, manifest FROM plugins ORDER BY slug"))).mappings().all()
    except Exception as e:  # noqa: BLE001 — no plugins table: no plugin libraries
        log.info("media catalogue: plugins unreadable: %s", type(e).__name__)
        await s.rollback()
        return []
    out = []
    for r in rows:
        d = dict(r)
        if isinstance(d.get("manifest"), str):
            try:
                d["manifest"] = json.loads(d["manifest"])
            except ValueError:
                d["manifest"] = {}
        out.append(d)
    return out


async def other_libraries(s: Any = None) -> list[Library]:
    """The Files libraries besides core Pictures and Videos (see the module
    docstring), as the Files tab lists them. Empty when they can't be
    listed (the core's own two still are)."""
    try:
        from web.backend.api import files_security as fs

        allowed = fs._allowed_under_config()
        found = fs.build_core_libraries(allowed)
        found += fs.build_plugin_libraries(await _plugin_rows(s), allowed)
        found += await asyncio.to_thread(fs.build_removable_libraries)
    except Exception as e:  # noqa: BLE001 — Pictures and Videos still walk
        log.warning("media catalogue: the other libraries could not be listed: %s", type(e).__name__)
        return []
    out = []
    for m in found:
        if m.id in ("core:pictures", "core:videos") or m.id in _NOT_FOLDERS:
            continue
        kinds = {"video"} if m.id in VIDEO_ONLY_CORE else {"image", "video"}
        out.append(Library(m.id, Path(m.root_path), frozenset(kinds), m.label))
    return out


async def libraries(s: Any = None, *, fresh: bool = False) -> list[Library]:
    """Every library the catalogue walks: :func:`core_libraries`, then
    :func:`other_libraries` (kept for :data:`OTHER_LIBRARIES_TTL_S`). A root
    inside one already listed, or holding one, is left out."""
    global _other_cache
    out = list(core_libraries())
    now = time.monotonic()
    if fresh or _other_cache is None or now - _other_cache[0] >= OTHER_LIBRARIES_TTL_S:
        _other_cache = (now, await other_libraries(s))
    for lib in _other_cache[1]:
        root = lib.root.expanduser().resolve(strict=False)
        if any(o.id == lib.id or _within(root, o.root) or _within(o.root, root) for o in out):
            continue
        out.append(Library(lib.id, root, lib.kinds, lib.label))
    return out


def _within(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
    except ValueError:
        return False
    return True


def is_present(lib: Library) -> bool:
    try:
        return lib.root.is_dir()
    except OSError:
        return False


def under(rel_path: str, prefix: str) -> bool:
    """Whether ``rel_path`` is in the excluded folder ``prefix`` ('' is the
    whole library)."""
    prefix = prefix.strip("/")
    return not prefix or rel_path == prefix or rel_path.startswith(prefix + "/")


@dataclass
class Walk:
    """One walk's result. ``complete`` is False when a folder could not be
    listed or the cap stopped it: then what wasn't found may still be
    there, and nothing is counted as missing. ``root_ok`` is False when
    the library's own root could not be listed."""

    found: dict[str, tuple[int, float, str]]
    complete: bool = True
    root_ok: bool = True
    unreadable: int = 0


def walk(lib: Library, excluded: Iterable[str] = (), *, limit: int = MAX_FILES) -> dict[str, tuple[int, float, str]]:
    """``{rel_path: (size, mtime, kind)}`` for the library's image/video
    files (:func:`walk_full`'s ``found``)."""
    return walk_full(lib, excluded, limit=limit).found


def walk_full(lib: Library, excluded: Iterable[str] = (), *, limit: int = MAX_FILES) -> Walk:
    """The library's image/video files, by ``os.scandir`` + ``stat`` (no
    file is opened), and whether the walk saw everything. Hidden entries,
    symlinks and anything that is not a regular file are skipped; excluded
    folders are not entered."""
    import stat as stat_mod

    prefixes = [p.strip("/") for p in excluded]
    if "" in prefixes:
        return Walk({})
    found: dict[str, tuple[int, float, str]] = {}
    out = Walk(found)
    stack = [(lib.root, "")]
    while stack:
        if len(found) >= limit:
            out.complete = False
            break
        folder, rel_dir = stack.pop()
        try:
            entries = list(os.scandir(folder))
        except OSError:
            out.complete = False
            out.unreadable += 1
            if not rel_dir:
                out.root_ok = False
            continue
        for e in entries:
            if e.name.startswith("."):
                continue
            try:
                e.name.encode("utf-8")
            except UnicodeEncodeError:
                continue                          # a name that isn't UTF-8 can't be stored: skipped
            rel = f"{rel_dir}/{e.name}" if rel_dir else e.name
            try:
                if e.is_symlink():
                    continue
                if e.is_dir(follow_symlinks=False):
                    if not any(under(rel, p) for p in prefixes):
                        stack.append((Path(e.path), rel))
                    continue
                kind = lib.kind_of(e.name)
                if kind is None or any(under(rel, p) for p in prefixes):
                    continue
                st = e.stat(follow_symlinks=False)
                if not stat_mod.S_ISREG(st.st_mode):
                    continue                      # a pipe or a device named .jpg: never read
            except OSError:
                out.complete = False
                continue
            found[rel] = (int(st.st_size), float(st.st_mtime), kind)
            if len(found) >= limit:
                break
    # At the cap the walk is never complete, stack or not: the cap can land
    # partway through the last folder, whose remaining files were never
    # read, and an unread file must not count as missing (CI on 4d057392a:
    # it depended on the folder order).
    if len(found) >= limit:
        out.complete = False
    return out


async def excluded_prefixes(s: Any, library_id: str) -> list[str]:
    rows = (await s.execute(text("SELECT prefix FROM media_excluded WHERE library_id = :l"),
                            {"l": library_id})).scalars().all()
    return list(rows)


def _where_under(library_id: str, prefix: str) -> tuple[str, dict[str, Any]]:
    """The ``media_items`` rows in folder ``prefix`` ('' is the whole library)."""
    prefix = prefix.strip("/")
    if not prefix:
        return "library_id = :l", {"l": library_id}
    like = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "/%"
    return ("library_id = :l AND (rel_path = :p OR rel_path LIKE :like)",
            {"l": library_id, "p": prefix, "like": like})


async def count_under(s: Any, library_id: str, prefix: str) -> int:
    """How many catalogued files are in ``prefix`` (what excluding it deletes)."""
    where, params = _where_under(library_id, prefix)
    return int((await s.execute(text(f"SELECT count(*) FROM media_items WHERE {where}"), params)).scalar() or 0)


async def delete_under(s: Any, library_id: str, prefix: str, *, park: bool = False) -> int:
    """Delete every catalogued file in ``prefix`` with all its results: the
    captions, tags and text, transcripts and summaries, the place and the
    search words (on the row), and its faces, whose groups are worked out
    again from the faces left (a group left with none goes).

    ``park`` (the folder is EXCLUDED, the files are still there): the
    files' album memberships and hearts are kept aside by path first, and
    come back when the folder is included again (Photos organizing, 1.6.0,
    :func:`.organize.park_under`). Without it (a file deleted for real)
    they go with the rows."""
    where, params = _where_under(library_id, prefix)
    if park:
        from domovoi.media_understanding import organize

        await organize.park_under(s, where, params)
    gids = (await s.execute(text(
        "SELECT DISTINCT group_id FROM media_faces WHERE group_id IS NOT NULL "
        f"AND item_id IN (SELECT id FROM media_items WHERE {where})"), params)).scalars().all()
    r = await s.execute(text(f"DELETE FROM media_items WHERE {where}"), params)
    if gids:
        from domovoi.media_understanding import faces

        await faces.refresh(s, gids)
    return int(r.rowcount or 0)


_RESULT_TABLES = ("media_item_stages", "media_frames", "media_segments", "media_summaries", "media_faces")


async def _forget_results(s: Any, ids: list[int]) -> None:
    for t in _RESULT_TABLES:
        await s.execute(text(f"DELETE FROM {t} WHERE item_id = ANY(:ids)"), {"ids": ids})


async def _mark_absent(s: Any, lib: Library) -> None:
    await s.execute(text(
        "INSERT INTO media_libraries (library_id, present, updated_at) VALUES (:l, false, now()) "
        "ON CONFLICT (library_id) DO UPDATE SET present = false, updated_at = now()"), {"l": lib.id})


async def sync_library(s: Any, lib: Library, *, bucket: ratelimit.TokenBucket | None = None,
                       found: dict[str, tuple[int, float, str]] | Walk | None = None) -> dict[str, int]:
    """Bring ``media_items`` in line with one library; the counts of what
    changed. ``found`` is the walk (made here when not given; a plain dict
    counts as a complete walk). A file not seen is only marked missing; it
    is deleted after the grace (module docstring, "Missing is not
    deleted")."""
    stats = {"added": 0, "changed": 0, "deleted": 0, "moved": 0, "excluded": 0, "files": 0,
             "missing": 0, "held": 0}
    excluded = await excluded_prefixes(s, lib.id)
    for p in excluded:
        stats["excluded"] += await delete_under(s, lib.id, p, park=True)
    present = is_present(lib)
    if not present:
        await _mark_absent(s, lib)
        return stats
    if found is None:
        w = await asyncio.to_thread(walk_full, lib, excluded)
    elif isinstance(found, Walk):
        w = found
    else:
        w = Walk(found)
    found = w.found
    if not w.root_ok:
        await _mark_absent(s, lib)
        return stats
    # A file received from a friend house whose bytes are the friend's is
    # never catalogued, wherever it was moved (FRIEND-SHARES 2.4 step 3,
    # security F2): no photo understanding, no poster, no faces open it in
    # the house. A row it had before it was marked goes at once.
    from domovoi.friend_houses import received_files

    raw = await received_files.raw_rels(s, lib.id)
    if raw:
        found = {rel: v for rel, v in found.items() if received_files.key(rel) not in raw}
        had = [rel for rel in (await s.execute(text(
            "SELECT rel_path FROM media_items WHERE library_id = :l"), {"l": lib.id})).scalars().all()
            if received_files.key(rel) in raw]
        for rel in had:
            stats["excluded"] += await delete_under(s, lib.id, rel, park=True)
    stats["files"] = len(found)
    walked_before = (await s.execute(text(
        "SELECT walked_at IS NOT NULL FROM media_libraries WHERE library_id = :l"), {"l": lib.id})).scalar()
    rows = (await s.execute(text(
        "SELECT id, rel_path, size_bytes, mtime, fingerprint, missing_since FROM media_items "
        "WHERE library_id = :l"), {"l": lib.id})).mappings().all()
    existing = {r["rel_path"]: r for r in rows}
    if existing and not found:
        # An empty mount point looks exactly like this: keep every row.
        log.warning("media catalogue: %s walked empty but has %d files catalogued; "
                    "treated as not mounted, nothing deleted", lib.id, len(existing))
        await _mark_absent(s, lib)
        stats["held"] = len(existing)
        return stats

    gone = {rel: r for rel, r in existing.items() if rel not in found}
    new = {rel: v for rel, v in found.items() if rel not in existing}

    # Moved or renamed: same size, same fingerprint; a row of this library
    # not seen now, or a row of any library already marked missing.
    by_size: dict[int, list[Any]] = {}
    for r in gone.values():
        if r["fingerprint"]:
            by_size.setdefault(int(r["size_bytes"]), []).append(dict(r, library_id=lib.id))
    if new:
        sizes = sorted({v[0] for v in new.values()})
        elsewhere = (await s.execute(text(
            "SELECT id, library_id, rel_path, size_bytes, fingerprint FROM media_items "
            "WHERE library_id <> :l AND missing_since IS NOT NULL AND fingerprint IS NOT NULL "
            "AND size_bytes = ANY(:sz)"), {"l": lib.id, "sz": sizes})).mappings().all()
        for r in elsewhere:
            by_size.setdefault(int(r["size_bytes"]), []).append(dict(r))
    for rel, (size, mtime, _kind) in list(new.items()):
        cands = by_size.get(size)
        if not cands:
            continue
        try:
            fp = await ratelimit.fingerprint(lib.root / rel, bucket=bucket)
        except OSError:
            continue
        match = next((c for c in cands if c["fingerprint"] == fp), None)
        if match is None:
            continue
        cands.remove(match)
        if match["library_id"] == lib.id:
            gone.pop(match["rel_path"], None)
        new.pop(rel)
        await s.execute(text(
            "UPDATE media_items SET library_id = :l, rel_path = :r, mtime = :m, missing_since = NULL, "
            "missed_walks = 0, updated_at = now() WHERE id = :id"),
            {"l": lib.id, "r": rel, "m": mtime, "id": match["id"]})
        stats["moved"] += 1

    # Seen again: no longer missing.
    back = [int(r["id"]) for rel, r in existing.items() if rel in found and r["missing_since"] is not None]
    if back:
        await s.execute(text(
            "UPDATE media_items SET missing_since = NULL, missed_walks = 0 WHERE id = ANY(:ids)"), {"ids": back})

    if gone and not w.complete:
        log.warning("media catalogue: %s walk incomplete (%d unreadable folder(s)%s); "
                    "%d unseen file(s) kept, not counted as missing", lib.id, w.unreadable,
                    ", file cap reached" if len(found) >= MAX_FILES else "", len(gone))
        stats["held"] = len(gone)
    elif gone:
        mass = len(gone) >= MASS_LOSS_MIN and len(gone) > MASS_LOSS_SHARE * len(existing)
        grace = MASS_LOSS_GRACE_S if mass else MISSING_GRACE_S
        if mass:
            log.warning("media catalogue: %s lost %d of %d files in one walk; held for %d days "
                        "before anything is deleted", lib.id, len(gone), len(existing), int(grace // 86400))
        ids = [int(r["id"]) for r in gone.values()]
        await s.execute(text(
            "UPDATE media_items SET missing_since = COALESCE(missing_since, now()), "
            "missed_walks = missed_walks + 1 WHERE id = ANY(:ids)"), {"ids": ids})
        stats["missing"] = len(ids)
        r = await s.execute(text(
            "DELETE FROM media_items WHERE id = ANY(:ids) AND missed_walks >= :w "
            "AND missing_since <= now() - make_interval(secs => :g)"),
            {"ids": ids, "w": MISSING_GRACE_WALKS, "g": float(grace)})
        stats["deleted"] = int(r.rowcount or 0)

    changed = [(existing[rel]["id"], size, mtime) for rel, (size, mtime, _k) in found.items()
               if rel in existing and (int(existing[rel]["size_bytes"]) != size
                                       or abs(float(existing[rel]["mtime"]) - mtime) > 1e-6)]
    # Only the modified time moved and the content's fingerprint is the
    # same (a copy-back, a tag tool touching the date): keep the results.
    same = []
    by_id = {r["id"]: r for r in existing.values()}
    for c in list(changed):
        row = by_id[c[0]]
        if not row["fingerprint"] or int(row["size_bytes"]) != c[1]:
            continue
        try:
            fp = await ratelimit.fingerprint(lib.root / row["rel_path"], bucket=bucket)
        except OSError:
            continue
        if fp == row["fingerprint"]:
            changed.remove(c)
            same.append(c)
    for item_id, _size, mtime in same:
        await s.execute(text("UPDATE media_items SET mtime = :m, updated_at = now() WHERE id = :id"),
                        {"m": mtime, "id": item_id})
    if changed:
        ids = [int(c[0]) for c in changed]
        await _forget_results(s, ids)
        for item_id, size, mtime in changed:
            await s.execute(text(
                "UPDATE media_items SET size_bytes = :sz, mtime = :m, fingerprint = NULL, state = 'pending', "
                "stage = NULL, attempts = 0, error_code = NULL, frame_pass = NULL, analysed_at = NULL, "
                "vision_model = NULL, search_doc = NULL, taken_at = NULL, updated_at = now() WHERE id = :id"),
                {"sz": size, "m": mtime, "id": item_id})
        stats["changed"] = len(changed)

    if new:
        await s.execute(text(
            "INSERT INTO media_items (library_id, rel_path, kind, size_bytes, mtime, new_arrival) "
            "VALUES (:l, :r, :k, :sz, :m, :n) ON CONFLICT (library_id, rel_path) DO NOTHING"),
            [{"l": lib.id, "r": rel, "k": kind, "sz": size, "m": mtime, "n": bool(walked_before)}
             for rel, (size, mtime, kind) in new.items()])
        stats["added"] = len(new)
    # A folder included again: its files' albums and hearts come back (the
    # same files: size and fingerprint); after a complete walk, what matched
    # nothing outside an excluded folder is dropped.
    from domovoi.media_understanding import organize

    await organize.relink_parked(s, lib, new, complete=w.complete, bucket=bucket)

    # Files the runner found missing (a drive away) and that are back.
    await s.execute(text(
        "UPDATE media_items SET state = 'pending', error_code = NULL, updated_at = now() "
        "WHERE library_id = :l AND state = 'skipped' AND error_code = 'media-missing'"), {"l": lib.id})
    # After that: a member Photos doesn't show stays out of the queue.
    await pair_photos(s, lib.id)
    await s.execute(text(
        "INSERT INTO media_libraries (library_id, walked_at, present, files, updated_at) "
        "VALUES (:l, now(), true, :f, now()) "
        "ON CONFLICT (library_id) DO UPDATE SET walked_at = now(), present = true, files = :f, updated_at = now()"),
        {"l": lib.id, "f": len(found)})
    return stats


#: The members of one photo, in one folder (V112, owner question 18; V116,
#: HEIC-ON-PHONE section 6): the original as shot, its JPEG copy and the
#: latest edit. Case never matters, on any house: IMG_1.HEIC, img_1.jpg,
#: IMG_1-EDITED.JPG.
#:
#: * ``<stem>.<ext>`` + ``<stem>.jpg`` + ``<stem>-edited.jpg``;
#: * the collision fallback, when ``<stem>.jpg`` was already another photo:
#:   ``<name>`` + ``<name>.jpg`` + ``<name>-edited.jpg`` (IMG_1.HEIC,
#:   IMG_1.HEIC.jpg, IMG_1.HEIC-edited.jpg).
#:
#: A JPEG copy pairs with a HEIC or HEIF original (what the phones make
#: copies of); an edit pairs with any picture's original.
COPY_OF = (".heic", ".heif")
COPY_EXTS = (".jpg", ".jpeg")
EDIT_ENDS = ("-edited.jpg", "-edited.jpeg")


def _split(rel: str) -> tuple[str, str]:
    """``(folder with its slash, file name)``, lowered."""
    low = rel.lower()
    cut = low.rfind("/") + 1
    return low[:cut], low[cut:]


def _stem(name: str) -> str:
    dot = name.rfind(".")
    return name[:dot] if dot > 0 else name


def _edit_base(rel: str) -> str | None:
    """``folder/<base>`` for an edit's path (``-edited.jpg`` cut off), else None."""
    low = rel.lower()
    for end in EDIT_ENDS:
        if low.endswith(end) and len(low.rsplit("/", 1)[-1]) > len(end):
            return low[: -len(end)]
    return None


def plan_photos(rows: Iterable[tuple[int, str, bool]]) -> dict[int, int]:
    """Which member of each photo Photos shows, from ``(id, rel_path,
    present)`` image rows of one library: ``{hidden id: shown id}``. The
    shown one is the edit when there is one, else the JPEG copy, else the
    original; only a present file is shown. A row not in the answer is
    shown as itself."""
    rows = sorted(rows)
    by_path: dict[str, list[tuple[int, str, bool]]] = {}
    by_stem: dict[str, list[tuple[int, str, bool]]] = {}
    for r in rows:
        if _edit_base(r[1]) is not None:
            continue
        d, name = _split(r[1])
        by_path.setdefault(d + name, []).append(r)
        by_stem.setdefault(d + _stem(name), []).append(r)
    used: set[int] = set()
    groups: list[dict[str, Any]] = []
    keyed: dict[str, dict[str, Any]] = {}

    def first(keys: Iterable[str], table: dict[str, list[tuple[int, str, bool]]], skip: int) -> Any:
        # A file that is there before one gone missing under the same name
        # (IMG_1.JPEG renamed away and an IMG_1.jpg back: two rows).
        found = [r for k in keys for r in table.get(k, ()) if r[0] not in used and r[0] != skip]
        return next((r for r in found if r[2]), found[0] if found else None)

    # The originals that have JPEG copies, and their copies: the name kept
    # whole first (the fallback names exactly one original), then the stem.
    for r in rows:
        d, name = _split(r[1])
        if not name.endswith(COPY_OF) or r[0] in used:
            continue
        whole, stem = d + name, d + _stem(name)
        copy = first([whole + e for e in COPY_EXTS], by_path, r[0])
        keys = [whole]
        if copy is None:
            copy = first([stem + e for e in COPY_EXTS], by_path, r[0])
            keys = [stem] if copy is not None else [stem, whole]
        g = {"original": r, "copy": copy, "edit": None}
        used.add(r[0])
        if copy is not None:
            used.add(copy[0])
        groups.append(g)
        for k in keys:
            keyed.setdefault(k, g)
    # The edits: to the photo they name, else to a plain original beside
    # them (its whole name, else its stem).
    for r in rows:
        base = _edit_base(r[1])
        if base is None:
            continue
        g = keyed.get(base)
        if g is not None and g["edit"] is None:
            g["edit"] = r
            continue
        original = first([base], by_path, r[0]) or first([base], by_stem, r[0])
        if original is not None:
            used.add(original[0])
            groups.append({"original": original, "copy": None, "edit": r})
    out: dict[int, int] = {}
    for g in groups:
        members = [m for m in (g["edit"], g["copy"], g["original"]) if m is not None]
        shown = next((m for m in members if m[2]), None)
        if shown is None:
            continue
        for m in members:
            if m[0] != shown[0]:
                out[m[0]] = shown[0]
    return out


async def pair_photos(s: Any, library_id: str) -> int:
    """Pair the members of each photo of a library (:func:`plan_photos`):
    every member but the shown one names it in ``paired_jpeg_id``, so
    Photos shows one picture, and thumbnails, understanding, faces and
    friend shares use that one. A member that stops being shown loses its
    understanding and faces (none counted twice); one shown again (the
    edit removed, say) is understood again. A file that goes missing stops
    being the shown one; one deleted for good unpairs by its foreign key.
    Returns how many rows changed."""
    rows = (await s.execute(text(
        "SELECT id, rel_path, missing_since IS NULL AS present, paired_jpeg_id FROM media_items "
        "WHERE library_id = :l AND kind = 'image'"), {"l": library_id})).all()
    want = plan_photos((int(r[0]), str(r[1]), bool(r[2])) for r in rows)
    changes = [{"i": int(r[0]), "t": want.get(int(r[0]))} for r in rows
               if (int(r[3]) if r[3] is not None else None) != want.get(int(r[0]))]
    if changes:
        await s.execute(text("UPDATE media_items SET paired_jpeg_id = :t WHERE id = :i"), changes)
    shown_again = [c["i"] for c in changes if c["t"] is None]
    if shown_again:
        await s.execute(text(
            "UPDATE media_items SET state = 'pending', attempts = 0, error_code = NULL, stage = NULL, "
            "new_arrival = false, updated_at = now() WHERE id = ANY(:ids) AND missing_since IS NULL"),
            {"ids": shown_again})
    if want:
        await carry_marks(s, library_id)
        # Hidden members keep no machine-made understanding (and the runner
        # leaves them alone): also what an older house understood of a
        # paired HEIC, or what a run finished after its member was hidden.
        # A face a person confirmed or corrected is never dropped here.
        stale = [int(r[0]) for r in (await s.execute(text(
            "SELECT m.id FROM media_items m WHERE m.id = ANY(:ids) AND (m.state <> 'done' "
            "OR m.search_doc IS NOT NULL OR m.analysed_at IS NOT NULL "
            "OR EXISTS (SELECT 1 FROM media_item_stages st WHERE st.item_id = m.id) "
            f"OR EXISTS (SELECT 1 FROM media_faces f WHERE f.item_id = m.id AND NOT {_PERSON_MADE_FACE}))"),
            {"ids": sorted(want)})).all()]
        if stale:
            for t in _RESULT_TABLES:
                extra = f" AND NOT {_PERSON_MADE_FACE}" if t == "media_faces" else ""
                await s.execute(text(f"DELETE FROM {t} f WHERE f.item_id = ANY(:ids){extra}"), {"ids": stale})
            await s.execute(text(
                "UPDATE media_items SET state = 'done', stage = NULL, attempts = 0, error_code = NULL, "
                "frame_pass = NULL, analysed_at = NULL, vision_model = NULL, search_doc = NULL, "
                "updated_at = now() WHERE id = ANY(:ids)"), {"ids": stale})
    return len(changes)


#: A face a person confirmed (named, or "not this group") or corrected.
_PERSON_MADE_FACE = "(f.confirmed OR cardinality(f.rejected_person_ids) > 0)"


async def carry_marks(s: Any, library_id: str) -> None:
    """What people did to a photo follows the member Photos shows, the same
    photo, when an edit arrives or goes (V116; coordinator 2026-12-08):
    hearts and album memberships move to it (merged where it already has
    them), an album cover follows, and confirmed or corrected faces go
    with :func:`faces.carry_to_shown` (matched later with the faces found
    on the shown file). Friend-share marks stay with the file whose bytes
    they are about: a received mark stays on the received file, and what
    was sent to a friend stays on the file that was sent. An album shared
    with a friend does NOT send an edit that appears: the original stays
    sent until someone who may share adds the edit (shared_albums.sync_space,
    R8-PHOTOS-3). Album memberships still move, not copy: a copy would keep
    the hidden original in the album and break taking the edit out of it."""
    from domovoi.media_understanding import faces

    hidden = "m.library_id = :l AND m.kind = 'image' AND m.paired_jpeg_id IS NOT NULL"
    lib = {"l": library_id}
    # An album shared with a friend house: a membership that is MOVED onto a
    # pairing's shown file (someone's upload of an edit) was not put there by
    # anyone with the right to share, so that album's sync passes it over
    # until such a person adds it (R8F-PHOTOS-3a). A shown file already in
    # the album was put there by a person and isn't marked.
    await s.execute(text(
        "INSERT INTO friend_shared_album_skips (space_id, item_id, why) SELECT sp.id, m.paired_jpeg_id, 'refused' "
        "FROM photo_album_items a JOIN media_items m ON m.id = a.item_id "
        "JOIN friend_houses_spaces sp ON sp.local_album_id = a.album_id AND sp.kind = 'album' "
        "AND sp.origin = 'us' AND sp.state = 'active' "
        f"WHERE {hidden} AND NOT EXISTS (SELECT 1 FROM photo_album_items b WHERE b.album_id = a.album_id "
        "AND b.item_id = m.paired_jpeg_id) ON CONFLICT DO NOTHING"), lib)
    await s.execute(text(
        "INSERT INTO photo_album_items (album_id, item_id, added_at) SELECT a.album_id, m.paired_jpeg_id, "
        "a.added_at FROM photo_album_items a JOIN media_items m ON m.id = a.item_id "
        f"WHERE {hidden} ON CONFLICT (album_id, item_id) DO NOTHING"), lib)
    await s.execute(text(f"DELETE FROM photo_album_items a USING media_items m WHERE m.id = a.item_id AND {hidden}"),
                    lib)
    await s.execute(text(
        "INSERT INTO photo_favorites (person_id, item_id, added_at) SELECT v.person_id, m.paired_jpeg_id, "
        "v.added_at FROM photo_favorites v JOIN media_items m ON m.id = v.item_id "
        f"WHERE {hidden} ON CONFLICT (person_id, item_id) DO NOTHING"), lib)
    await s.execute(text(f"DELETE FROM photo_favorites v USING media_items m WHERE m.id = v.item_id AND {hidden}"),
                    lib)
    await s.execute(text(
        "UPDATE photo_albums p SET cover_item_id = m.paired_jpeg_id, updated_at = now() FROM media_items m "
        f"WHERE m.id = p.cover_item_id AND {hidden}"), lib)
    for shown in await faces.carry_to_shown(s, library_id):
        # A shown file whose faces are already found matches them now;
        # otherwise its face stage does, when it runs.
        if await faces.faces_found_on(s, shown):
            await faces.match_carried(s, shown, settle=True)
        from domovoi.media_understanding import search

        await search.refresh_doc(s, shown)


#: The name the walker called it by before edits joined (V112).
pair_heic = pair_photos


async def forget_paths(s: Any, library_id: str, rel_paths: Iterable[str]) -> int:
    """Files deleted through Files: their results go at once (a folder's
    whole tree too)."""
    from domovoi.media_understanding import organize

    n = 0
    for rel in rel_paths:
        n += await delete_under(s, library_id, rel)
        # Deleted for real: nothing comes back if a folder is included again.
        await organize.drop_parked_under(s, library_id, rel)
    return n


class Catalog:
    """The walker: a full walk once an hour, sooner after "Rescan"
    (``media_runner_state.rescan_requested``)."""

    def __init__(self, libraries: list[Library] | None = None, *,
                 every_s: float = WALK_EVERY_S, clock: Any = time.monotonic) -> None:
        self._libraries = libraries
        self.every_s = every_s
        self._clock = clock
        self._last: float | None = None

    async def libraries(self, s: Any = None) -> list[Library]:
        return self._libraries if self._libraries is not None else await libraries(s, fresh=True)

    async def due(self, s: Any) -> bool:
        if self._last is None or self._clock() - self._last >= self.every_s:
            return True
        row = (await s.execute(text("SELECT rescan_requested FROM media_runner_state WHERE id = 1"))).first()
        return bool(row and row[0])

    async def tick(self, session_scope: Any, *, force: bool = False) -> dict[str, dict[str, int]] | None:
        async with session_scope() as s:
            if not force and not await self.due(s):
                return None
            libs = await self.libraries(s)
        out: dict[str, dict[str, int]] = {}
        for lib in libs:
            try:
                async with session_scope() as s:
                    out[lib.id] = await sync_library(s, lib)
            except Exception as e:  # noqa: BLE001 — one library never stops the others
                log.warning("media catalogue: %s failed: %s", lib.id, type(e).__name__)
        async with session_scope() as s:
            await s.execute(text("UPDATE media_runner_state SET rescan_requested = false WHERE id = 1"))
            await s.execute(text("SELECT pg_notify('media_understanding_changed', 'catalog')"))
        self._last = self._clock()
        return out
