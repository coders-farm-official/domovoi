"""Videos web API — the dashboard's ``/api/videos`` surface.

Videos are discovered live from the same media-library registry the Files
tab uses (:mod:`files_security`): every core / plugin / removable root is
walked (bounded) for video containers, so any video dropped into any Files
folder shows up — no DB index. Identity is ``(library_id, rel_path)``,
which is also the key for the ``video_positions`` resume store (V005).

Endpoints:

* ``GET /list`` — a recursive walk of every library for video files (no
  count cap; a time budget), cached between requests (``listing_cache``)
  and served a page at a time with the sort / filter / search applied here
  (``paging``).
* ``GET /stream`` — Range/206 playback via the shared ``audio_serve``
  machinery with video MIME types (``.mkv`` rides as x-matroska; Chromium
  demuxes Matroska, other browsers fall back to save-to-device).
* ``GET /poster`` — one ffmpeg-extracted frame per video, cached under
  ``video_posters_dir`` with a ``.none`` sentinel (cover-art pattern). Made
  by the one paced background worker (``media_thumbs``): a miss answers
  ``204`` + ``no-store`` at once and ``media_thumbs.ready`` says when the
  frame is saved. A list row carries ``v``, the poster's cache key, for
  the URL (``&v=``): a saved poster then comes back ``immutable``, and is
  found from the cached walk's own row (no registry rebuild, no stat).
* ``GET /position`` / ``POST /position`` / ``DELETE /position`` — per-
  (device × person) resume rows, mirroring the podcasts store; saves fire
  ``video_positions_changed`` NOTIFY → ``video_positions.changed`` WS event.
* ``GET /recent`` — newest position rows for a device, existence-checked
  against the current registry (a row for an ejected USB drive is skipped,
  not deleted — the drive may come back).

Browse/serve security mirrors ``files.py``: the client only ever names a
``library_id`` + relative path, every path passes ``safe_join``, walked
entries are realpath-checked inside their root, and secret-shaped names are
filtered. Everything here is DEVICE tier (REV-1): the file-content
endpoints serve the same libraries the Files surface lets a paired
household client browse, and the position store holds only rel paths and
timestamps, like the podcasts one. The reads take ``require_device_read``
— a ``<video src>`` can't set a header, so that gate also accepts the
dashboard cookie and a ``?device_token=`` query — while the position
writes take ``require_device`` proper.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import threading
import time
from pathlib import Path
from typing import Any, Literal, Optional

import anyio
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import text

from domovoi.admin_auth import require_device, require_device_media, require_device_read
from domovoi.config import settings as core_settings
from web.backend.api.audio_serve import (
    VIDEO_CONTENT_TYPES,
    VIDEO_EXTENSIONS,
    safe_download_name,
    serve_audio_range,
)
from web.backend.api.files_security import (
    MediaLibrary,
    build_libraries,
    is_sensitive_name,
    safe_join,
)
from web.backend.api import listing_cache, media_thumbs, paging
from web.backend.api.media_walk import walk_library_files
from web.backend.db import session_scope

log = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/videos",
    tags=["videos"],
    # Reads at the device tier; the two position writes add the header-only
    # gate on top (a cookie must never authorize a write).
)

# The JSON reads the page fetches with its headers take the household read
# gate; the stream and the poster, which a <video> / <img> loads BY URL,
# take the media gate, the only one that also takes the read-only media
# cookie (R7F-WEB-2). The two position writes wear require_device.
READ = [Depends(require_device_read)]
MEDIA = [Depends(require_device_media)]

# The walk has no count cap (owner decision 2026-10-12: every list pages, and
# the walk is cached between pages); media_walk keeps a time budget. An
# UNPAGED answer — a client from before paging, the Android app installed
# before 2026-10-11 — still gets at most this many videos per library, the
# bound it was built against: a 50,000-video library is not one JSON answer.
LEGACY_UNPAGED_PER_LIBRARY = 2000

# ffmpeg poster extraction: frame size + subprocess wall-clock cap. The
# program runs through the chat-video helper runner (lowest priority, a
# memory cap, killed at the deadline, output capped), one at a time in the
# paced background worker (media_thumbs). One open per poster: a fixed
# seek (no ffprobe for the duration first), falling back to the first frame
# for a video shorter than that.
_POSTER_WIDTH = 480
_FFMPEG_TIMEOUT_SEC = 20.0
POSTER_SEEK_SEC = 10.0
# An in-process caller (the core's room screens, domovoi/room_media.py)
# has no socket to hear "ready" on: it waits this long for the worker.
_IN_PROCESS_WAIT_SEC = 20.0


# ─── Registry resolution (files.py pattern) ──────────────────────────────────
async def _resolve_library(library_id: str) -> MediaLibrary:
    reg = await media_thumbs.libraries(build_libraries)
    lib = reg.get(library_id)
    if lib is not None:
        return lib
    if library_id.startswith("removable:"):
        raise HTTPException(status_code=410, detail="drive no longer present")
    raise HTTPException(status_code=404, detail=f"unknown library {library_id!r}")


def _resolve_video(lib: MediaLibrary, path: str) -> Path:
    """Containment-checked absolute path of one video file, or 404/400."""
    target = safe_join(lib.root_path, path)
    if target.suffix.lower() not in VIDEO_EXTENSIONS:
        raise HTTPException(status_code=400, detail="not a video file")
    if is_sensitive_name(target.name):
        raise HTTPException(status_code=404, detail="video not found")
    if not target.is_file():
        raise HTTPException(status_code=404, detail="video not found")
    return target


# ─── GET /list ───────────────────────────────────────────────────────────────
# Sorts, as ascending key tuples (a descending field is negated). Every key
# ends in (library_id, rel) — unique — so a cursor names exactly one place.
VideoSort = Literal["library", "name", "newest", "oldest", "largest"]
_VIDEO_SORT_KEYS: dict[str, Any] = {
    "library": lambda v: (v["library_id"], v["rel"].lower(), v["rel"]),
    "name": lambda v: (v["name"].lower(), v["name"], v["library_id"], v["rel"]),
    "newest": lambda v: (-float(v["mtime"]), v["library_id"], v["rel"]),
    "oldest": lambda v: (float(v["mtime"]), v["library_id"], v["rel"]),
    "largest": lambda v: (-int(v["size"]), v["library_id"], v["rel"]),
}


#: The two core folders whose videos the page lists, and which can hold
#: each other (an admin may set Videos inside Pictures, or both to one
#: folder): the media catalogue's rule, catalog.core_libraries.
_NESTABLE_CORE = ("core:pictures", "core:videos")


def _core_nesting(libs: list[MediaLibrary]) -> tuple[dict[str, tuple[str, ...]], set[str]]:
    """``(inner, same)``: for Pictures and Videos, the other one's root
    when it lies strictly inside this one, as a path relative to this root
    (its videos are listed under the inner library, not twice); and the
    ids of a library whose root IS the other's (listed once, under the
    first). A phone's backed-up videos are in Videos (phone_backup.py), so
    with Videos inside Pictures they would otherwise show twice."""
    core = [lib for lib in libs if lib.id in _NESTABLE_CORE]
    inner: dict[str, tuple[str, ...]] = {}
    same: set[str] = set()
    for i, outer in enumerate(core):
        for other in core:
            if other is outer:
                continue
            if other.root_path == outer.root_path:
                if core.index(other) < i:
                    same.add(outer.id)
                continue
            try:
                rel = other.root_path.relative_to(outer.root_path).as_posix()
            except ValueError:
                continue
            inner[outer.id] = (*inner.get(outer.id, ()), rel)
    return inner, same


def _under(rel: str, skip: tuple[str, ...]) -> bool:
    low = rel.casefold()
    return any(low == s.casefold() or low.startswith(s.casefold() + "/") for s in skip)


def _library_snapshot(lib: MediaLibrary, force: bool, skip: tuple[str, ...] = ()) -> listing_cache.Snapshot:
    """This library's cached walk (listing_cache: re-walked only when a
    folder it read changed, it aged out, or a write invalidated it; kept on
    disk across restarts). Each row carries ``v``, its poster's cache key.
    ``skip``: folders inside it that are another library's root (their
    videos are listed there)."""

    def build() -> listing_cache.Snapshot:
        meta: dict[str, Any] = {}
        rows = walk_library_files(lib, VIDEO_EXTENSIONS, None, meta)
        if skip:
            rows = [r for r in rows if not _under(r["rel"], skip)]
        # The key path the poster route computes for the same file
        # (media_thumbs.canonical_rel: NFC, casefolded where the disk
        # ignores case — probed once per library, not per file).
        fold = bool(rows) and media_thumbs.folds_case(lib.root_path, lib.root_path / rows[0]["rel"])
        for r in rows:
            r["v"] = _poster_cache_key(lib.id, media_thumbs.key_rel(r["rel"], fold),
                                       r["size"], r.pop("mtime_ns"))
        hay = [f"{r['name']}\n{r['rel']}".lower() for r in rows]
        return listing_cache.Snapshot(
            rows=rows, hay=hay, dirs=meta.get("dirs", {}),
            truncated=bool(meta.get("truncated")), stopped=meta.get("stopped"),
        )

    key = (lib.id, str(lib.root_path), "videos", "\n".join(skip))
    return listing_cache.get(key, build, force=force, persist=True)


# The every-library list, joined from the per-library snapshots. Rebuilt
# only when one of them was (identity, not equality: a snapshot is never
# mutated, it is replaced). Worker threads share it, hence the lock.
_combined: dict[str, Any] = {"parts": (), "snap": None}
_combined_lock = threading.Lock()


def _combined_snapshot(parts: list[listing_cache.Snapshot]) -> listing_cache.Snapshot:
    with _combined_lock:
        prev_parts = _combined["parts"]
        if (
            _combined["snap"] is not None
            and len(prev_parts) == len(parts)
            and all(a is b for a, b in zip(prev_parts, parts))
        ):
            return _combined["snap"]
        rows: list[dict[str, Any]] = []
        hay: list[str] = []
        for p in parts:
            rows.extend(p.rows)
            hay.extend(p.hay)
        snap = listing_cache.Snapshot(
            rows=rows, hay=hay, dirs={}, truncated=any(p.truncated for p in parts),
            stopped=next((p.stopped for p in parts if p.stopped), None),
        )
        _combined["parts"] = tuple(parts)
        _combined["snap"] = snap
        return snap


def _videos_answer(
    libs: list[MediaLibrary],
    parts: list[tuple[MediaLibrary, listing_cache.Snapshot]],
    *,
    sort: str,
    needle: str,
    library_id: Optional[str],
    limit: Optional[int],
    cursor: Optional[str],
    offset: Optional[int],
) -> dict[str, Any]:
    """The whole /list answer, computed in a worker thread: with 50,000
    videos the sort, a search's scan and the per-library counts are tens of
    milliseconds the event loop must not wait for. A search's matches are
    memoised on the snapshot, so its later pages are lookups too."""
    snap = _combined_snapshot([p for _, p in parts])
    rows, keys, order = snap.view(sort, _VIDEO_SORT_KEYS[sort])

    def scan() -> tuple[Optional[list[int]], dict[str, int]]:
        if not needle and not library_id:
            return None, {lib.id: len(p.rows) for lib, p in parts}
        hay = snap.hay
        counts: dict[str, int] = {}
        hits: list[int] = []
        for i in range(len(rows)):
            if needle and needle not in hay[order[i]]:
                continue
            lid = rows[i]["library_id"]
            counts[lid] = counts.get(lid, 0) + 1
            if not library_id or lid == library_id:
                hits.append(i)
        return hits, counts

    matches, counts = snap.memo(("videos", sort, needle, library_id), scan)
    libraries = [
        {"library_id": lib.id, "library_label": lib.label, "total": counts.get(lib.id, 0)}
        for lib in libs
    ]
    extra = {"libraries": libraries, "truncated": snap.truncated,
             "truncated_reason": snap.stopped if snap.truncated else None}

    if not paging.wants_page(limit, cursor, offset):
        # An old client: every match, as /list always answered, within the
        # per-library bound it was built against.
        taken: dict[str, int] = {}
        every: list[dict[str, Any]] = []
        clipped = False
        for i in (matches if matches is not None else range(len(rows))):
            lid = rows[i]["library_id"]
            if taken.get(lid, 0) >= LEGACY_UNPAGED_PER_LIBRARY:
                clipped = True
                continue
            taken[lid] = taken.get(lid, 0) + 1
            every.append(rows[i])
        if clipped:
            extra.update(truncated=True, truncated_reason="unpaged")
        return {"videos": every, "total": len(every), "limit": None, "has_more": False,
                "next_cursor": None, **extra}
    page, fields = paging.page_view(
        rows, keys, sort=sort, limit=limit or paging.DEFAULT_LIMIT,
        cursor=cursor, offset=offset, matches=matches,
    )
    return {"videos": page, **fields, **extra}


@router.get("/list", dependencies=READ)
async def list_videos(
    q: Optional[str] = Query(None, max_length=200,
                             description="Case-insensitive substring of the file name or its path"),
    library_id: Optional[str] = Query(None, description="Only this library"),
    sort: VideoSort = Query("library", description="library (default) · name · newest · oldest · largest"),
    limit: Optional[int] = paging.limit_query(),
    cursor: Optional[str] = paging.cursor_query(),
    offset: Optional[int] = paging.offset_query(),
    refresh: bool = Query(False, description="Re-walk the libraries instead of using the cached walk"),
) -> dict[str, Any]:
    """Videos across every present library, sorted and filtered here, one
    page at a time.

    Paged (``limit`` / ``cursor`` / ``offset`` sent): ``videos`` is one page
    and ``total`` / ``has_more`` / ``next_cursor`` say where it sits
    (``web/backend/api/paging.py``). ``libraries`` counts the matches per
    library (the search applied, the library filter not), for the section
    headers. Unpaged (an old client): every match, as before, with the same
    extra fields, at most :data:`LEGACY_UNPAGED_PER_LIBRARY` per library.

    Every library is walked whole — no count cap — and the walk is cached
    between requests (``listing_cache``). ``truncated`` says the listing is
    short of the disk: ``truncated_reason`` "time" (a walk ran past
    media_walk's time budget) or "unpaged" (the old-client bound).

    The libraries are read one after another, never in parallel (a house on
    a drvfs drive pays a Windows round trip per stat; media_walk's gate
    keeps it to one walk per process as well)."""
    libs = await build_libraries()
    # Pictures and Videos set inside each other: each video once.
    inner, same = _core_nesting(libs)
    libs = [lib for lib in libs if lib.id not in same]
    parts: list[tuple[MediaLibrary, listing_cache.Snapshot]] = []
    failed = False
    for lib in libs:
        try:
            parts.append((lib, await anyio.to_thread.run_sync(
                _library_snapshot, lib, refresh, inner.get(lib.id, ()))))
        except Exception as e:  # noqa: BLE001 — one unreadable drive never hides the rest
            log.warning("videos: walk failed for %s: %s", lib.id, e)
            failed = True
    if not failed and parts and not any(p.truncated for _, p in parts):
        _sweep_orphan_posters(parts)
    return await anyio.to_thread.run_sync(
        lambda: _videos_answer(
            libs, parts, sort=sort, needle=(q or "").strip().lower(), library_id=library_id,
            limit=limit, cursor=cursor, offset=offset,
        )
    )


_orphan_sweep: dict[str, Any] = {"at": float("-inf"), "task": None}


def _sweep_orphan_posters(parts: list[tuple[MediaLibrary, listing_cache.Snapshot]]) -> None:
    """After a complete walk of every library: the posters no current video
    has are deleted (media_thumbs.collect_orphans: once a day, past a
    two-week grace), in a worker thread, without holding up the answer."""
    now = time.monotonic()
    if now - _orphan_sweep["at"] < media_thumbs.GC_EVERY_SEC:
        return
    _orphan_sweep["at"] = now
    live = {r["v"] for _, p in parts for r in p.rows if r.get("v")}
    cache_dir = Path(core_settings.video_posters_dir).expanduser()
    _orphan_sweep["task"] = asyncio.get_running_loop().create_task(
        asyncio.to_thread(media_thumbs.collect_orphans, cache_dir, live),
        name="video-poster-orphans",
    )


# ─── GET /stream ─────────────────────────────────────────────────────────────
@router.get("/stream", dependencies=MEDIA)
async def stream(
    request: Request,
    library_id: str = Query(...),
    path: str = Query(...),
    download: bool = Query(False),
):
    """Range/206 playback (or attachment with ``?download=1``) of one video."""
    # Someone is watching: work ahead of time waits (thumb_prefetch).
    media_thumbs.WORKER.note_streaming()
    lib = await _resolve_library(library_id)
    target = _resolve_video(lib, path)
    name = safe_download_name(target.name, fallback="video") if download else None
    return serve_audio_range(
        target,
        request,
        download_name=name,
        content_type=VIDEO_CONTENT_TYPES[target.suffix.lower()],
    )


# ─── GET /poster ─────────────────────────────────────────────────────────────
def _poster_cache_key(library_id: str, rel: str, st_size: int, st_mtime_ns: int) -> str:
    h = hashlib.sha1(f"{library_id}|{rel}|{st_size}|{st_mtime_ns}".encode()).hexdigest()
    return h


async def _received_guard(lib: Any, target: Path, make: Any) -> media_thumbs.Outcome:
    from domovoi.friend_houses import received_files

    return await received_files.unless_received(lib.id, lib.root_path, target, make)


async def _extract_poster(src: Path, dest: Path) -> media_thumbs.Outcome:
    """One scaled poster frame via ffmpeg, one open: a fixed seek of
    :data:`POSTER_SEEK_SEC` (past a black lead-in), then the first frame
    for a video shorter than that. Written beside ``dest`` and moved into
    place only when whole.

    ``"failed"`` only when ffmpeg ran and gave no frame at either seek (it
    exited non-zero, or found no video stream): that is what writes the
    ``.none`` mark. A timeout, a missing ffmpeg or an I/O error is
    ``"retry"`` — never marked, tried again later."""
    from domovoi.chat_video import media

    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.stem + ".part.jpg")
    try:
        for ss in (POSTER_SEEK_SEC, 0.0):
            argv = [
                "ffmpeg", "-nostdin", "-v", "quiet", "-threads", "1", "-ss", f"{ss:.2f}", "-i", str(src),
                "-frames:v", "1", "-vf", f"scale={_POSTER_WIDTH}:-2",
                "-q:v", "4", "-y", str(part),
            ]
            try:
                rc, _out, _err = await media.run_low(argv, timeout=_FFMPEG_TIMEOUT_SEC,
                                                     max_output=64 * 1024)
            except (FileNotFoundError, asyncio.TimeoutError, OSError, media.OutputTooLarge):
                return "retry"
            if rc == 0 and part.is_file() and part.stat().st_size > 0:
                part.replace(dest)
                return "ok"
            part.unlink(missing_ok=True)
        return "failed"
    finally:
        part.unlink(missing_ok=True)


def _walked_poster(lib: MediaLibrary, path: str) -> tuple[Path, str, int] | None:
    """``(video file, poster key, size)`` from the cached Videos walk's own
    row for this path — memory only: no stat, nothing built from the
    caller's string but a dictionary lookup (the walk already pruned
    hidden, secret-shaped and escaping entries). None when the walk hasn't
    seen it (the caller resolves it the slow way)."""
    rel = media_thumbs.normal_spelling(path)
    if rel is None:
        return None
    hit = listing_cache.find_row(lib.id, rel, "videos", root=str(lib.root_path))
    if hit is None or not hit[1].get("v"):
        return None
    root, row = hit
    return root / rel, str(row["v"]), int(row.get("size") or 0)


async def _make_walked_poster(lib: MediaLibrary, path: str, jpg: Path) -> str:
    """Make a poster for a path the cached walk knows: the row only names
    the key; the file ffmpeg opens is resolved and confined to the library
    now (R7F-MEDIA-2), since a walked file or a folder above it may have
    become a link out of the library since the walk."""
    try:
        target = await asyncio.to_thread(_resolve_video, lib, path)
    except HTTPException:
        return "failed"
    return await _extract_poster(target, jpg)


@router.get("/poster", dependencies=MEDIA)
async def poster(
    library_id: str = Query(...),
    path: str = Query(...),
    v: Optional[str] = Query(None, max_length=64,
                             description="The poster's cache key from the list row: makes the answer immutable"),
    request: Request = None,  # type: ignore[assignment]
):
    """Poster frame for one video, made by the paced background worker
    (``media_thumbs``). Never waits for ffmpeg: a poster not made yet is
    queued and the answer is ``204`` with ``Cache-Control: no-store``; the
    state socket's ``media_thumbs.ready`` names it once saved. ``204`` with
    a day's cache when ffmpeg definitely can't read the file.

    A saved poster carries its cache key as a strong ``ETag`` (``304`` for
    a matching ``If-None-Match``), and ``private, max-age=31536000,
    immutable`` when the URL's ``v`` is that key. The key covers the
    library, the path and the file's size and mtime, so an edited file is
    a new URL; it names the file by its resolved place in the library, so
    every spelling of one path shares one entry. A path the cached walk
    knows is answered from its row without touching the library's disk
    (the registry itself is reused for a few seconds, media_thumbs)."""
    inm = request.headers.get("if-none-match") if request is not None else None
    lib = await _resolve_library(library_id)
    walked = _walked_poster(lib, path)
    if walked is not None:
        target, key, size = walked
    else:
        # The in-memory row is keyed by the tidied spelling (bounded LRU);
        # the poster's cache key by the canonical path, so every spelling
        # of one file is one poster (security review round 7).
        spelled = media_thumbs.normal_spelling(path)
        known_key = ("poster", library_id, str(lib.root_path), spelled)
        known = media_thumbs.KNOWN.get(known_key) if spelled is not None else None
        if known is not None:
            target, key, size = known
        else:
            target = _resolve_video(lib, path)
            st = target.stat()
            rel = media_thumbs.canonical_rel(lib.root_path, target)
            key = _poster_cache_key(library_id, rel, st.st_size, st.st_mtime_ns)
            size = st.st_size
            if spelled is not None:
                media_thumbs.KNOWN.put(known_key, target, key, size)
    cache_dir = Path(core_settings.video_posters_dir).expanduser()
    jpg = cache_dir / f"{key}.jpg"
    sentinel = cache_dir / f"{key}.none"
    resp = media_thumbs.answer(
        key=key, kind="poster", out=jpg, sentinel=sentinel, media_type="image/jpeg",
        request_v=v if isinstance(v, str) else None, if_none_match=inm,
        # A video received from a friend house gets no poster made here (F2).
        make=(lambda: _received_guard(lib, target, lambda: _make_walked_poster(lib, path, jpg)))
        if walked is not None
        else (lambda: _received_guard(lib, target, lambda: _extract_poster(target, jpg))),
        ident={"kind": "poster", "library_id": library_id, "path": path},
        est_bytes=min(size, media_thumbs.POSTER_READ_EST) if size else media_thumbs.POSTER_READ_EST,
    )
    if request is None and resp.status_code == 204 and not sentinel.is_file():
        # In process (a room's screen): no socket to say "ready" on.
        deadline = time.monotonic() + _IN_PROCESS_WAIT_SEC
        while time.monotonic() < deadline and not (jpg.is_file() or sentinel.is_file()):
            await asyncio.sleep(0.25)
        if jpg.is_file():
            return FileResponse(jpg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})
    return resp


# ─── Resume positions (podcasts-store pattern, keyed by library+rel) ─────────
class PositionSave(BaseModel):
    library_id: str
    path: str
    device_id: str
    person_id: Optional[int] = None
    position_sec: int = Field(..., ge=0)
    duration_sec: Optional[int] = None
    title: Optional[str] = None


class PositionClear(BaseModel):
    library_id: str
    path: str
    device_id: str
    person_id: Optional[int] = None


def _person_clause(person_id: Optional[int]) -> str:
    return "person_id = :person" if person_id is not None else "person_id IS NULL"


@router.get("/position", dependencies=READ)
async def get_position(
    library_id: str = Query(...),
    path: str = Query(...),
    device_id: str = Query(...),
    person_id: Optional[int] = Query(None),
) -> dict[str, Any]:
    async with session_scope() as s:
        row = (
            await s.execute(
                text(
                    f"""
                    SELECT position_sec, duration_sec FROM video_positions
                     WHERE library_id = :lib AND rel_path = :rel
                       AND device_id = :dev AND {_person_clause(person_id)}
                    """
                ),
                {"lib": library_id, "rel": path, "dev": device_id, "person": person_id},
            )
        ).first()
    if row is None:
        return {"position_sec": 0, "duration_sec": None}
    return {"position_sec": row[0], "duration_sec": row[1]}


@router.post("/position", dependencies=[Depends(require_device)])
async def save_position(body: PositionSave) -> dict[str, bool]:
    """Upsert one resume row. The two ON CONFLICT targets mirror the partial
    unique indexes (person vs anon). Fires the NOTIFY that becomes the
    ``video_positions.changed`` WS event."""
    conflict = (
        "(library_id, rel_path, device_id, person_id) WHERE person_id IS NOT NULL"
        if body.person_id is not None
        else "(library_id, rel_path, device_id) WHERE person_id IS NULL"
    )
    async with session_scope() as s:
        await s.execute(
            text(
                f"""
                INSERT INTO video_positions
                    (library_id, rel_path, device_id, person_id,
                     position_sec, duration_sec, title, updated_at)
                VALUES (:lib, :rel, :dev, :person, :pos, :dur, :title, now())
                ON CONFLICT {conflict}
                DO UPDATE SET position_sec = EXCLUDED.position_sec,
                              duration_sec = COALESCE(EXCLUDED.duration_sec,
                                                      video_positions.duration_sec),
                              title = COALESCE(EXCLUDED.title, video_positions.title),
                              updated_at = now()
                """
            ),
            {
                "lib": body.library_id, "rel": body.path, "dev": body.device_id,
                "person": body.person_id, "pos": body.position_sec,
                "dur": body.duration_sec, "title": body.title,
            },
        )
        await s.execute(
            text("SELECT pg_notify('video_positions_changed', :p)"),
            {"p": f"{body.library_id}:{body.path}"},
        )
    return {"saved": True}


@router.delete("/position", dependencies=[Depends(require_device)])
async def clear_position(body: PositionClear) -> dict[str, bool]:
    """Drop one resume row ("remove from recently played")."""
    async with session_scope() as s:
        await s.execute(
            text(
                f"""
                DELETE FROM video_positions
                 WHERE library_id = :lib AND rel_path = :rel
                   AND device_id = :dev AND {_person_clause(body.person_id)}
                """
            ),
            {"lib": body.library_id, "rel": body.path, "dev": body.device_id,
             "person": body.person_id},
        )
        await s.execute(
            text("SELECT pg_notify('video_positions_changed', :p)"),
            {"p": f"{body.library_id}:{body.path}"},
        )
    return {"cleared": True}


@router.get("/recent", dependencies=READ)
async def recent(
    device_id: str = Query(...),
    person_id: Optional[int] = Query(None),
    limit: int = Query(12, ge=1, le=50),
) -> dict[str, Any]:
    """Newest position rows for this device (+person), existence-checked
    against the current registry. A row whose library is absent (ejected
    drive) or whose file is gone is skipped, never deleted — the drive may
    come back. Rows fetched with headroom so filtering still fills `limit`."""
    async with session_scope() as s:
        rows = (
            await s.execute(
                text(
                    f"""
                    SELECT library_id, rel_path, position_sec, duration_sec,
                           title, updated_at
                      FROM video_positions
                     WHERE device_id = :dev AND {_person_clause(person_id)}
                     ORDER BY updated_at DESC
                     LIMIT :lim
                    """
                ),
                {"dev": device_id, "person": person_id, "lim": limit * 3},
            )
        ).all()

    reg = {lib.id: lib for lib in await build_libraries()}
    out: list[dict[str, Any]] = []
    for lib_id, rel, pos, dur, title, updated in rows:
        lib = reg.get(lib_id)
        if lib is None:
            continue
        try:
            target = safe_join(lib.root_path, rel)
        except HTTPException:
            continue
        if not target.is_file():
            continue
        out.append(
            {
                "library_id": lib_id,
                "library_label": lib.label,
                "rel": rel,
                "name": target.name,
                "position_sec": pos,
                "duration_sec": dur,
                "title": title,
                "updated_at": updated.isoformat() if updated else None,
            }
        )
        if len(out) >= limit:
            break
    return {"recent": out}
