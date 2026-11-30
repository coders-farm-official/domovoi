"""Library tools (V058): Duplicates, Needs review, Cover art, the trash.

Everything here is the admin's: it moves files, renames songs and changes
pictures in files, so reads take ``require_admin_read`` and changes
``require_admin_mutation``. The web process does the work itself (a file
move, a row update); the core's workers fill what these lists show (song
recognition keeps review candidates, the cover-art worker records what it
wrote).

* ``GET  /api/music/library-tools/duplicates`` — groups of copies of one
  song (``domovoi/library_duplicates.py``), the best copy pre-selected;
  groups a person chose "Keep both" for are left out until their
  membership changes.
* ``POST /api/music/library-tools/duplicates/resolve`` — keep one copy,
  move the others into the trash folder inside the music folder
  (``domovoi/library_trash.py``): their playlist entries, favourite flag
  and listening history move to the kept copy, their library rows go.
* ``POST /api/music/library-tools/duplicates/keep-both`` — remember a
  group as it is.
* ``GET  /api/music/library-tools/trash``, ``POST .../trash/{id}/restore``
  — what was moved, and putting a copy back (its file, then its library
  row with the names it had; it is not put back into playlists).
* ``GET  /api/music/library-tools/review``, ``POST .../review/{track_id}/apply``,
  ``POST .../review/{track_id}/skip`` — tracks song recognition didn't
  rename (the answer disagreed with the file's names, or wasn't sure) with
  the candidates it found. Apply sets the names and the MusicBrainz id like
  a hand edit (outcome ``reviewed``: never recognised again) and lets the
  year / genre fetch ask about the new id; Skip is remembered.
* ``GET  /api/music/library-tools/cover-art``,
  ``POST .../cover-art/{track_id}/undo`` — the Cover Art Archive's
  pictures Domovoi wrote into files (or keeps for formats it doesn't
  write), and Undo, which puts the file's own pictures back (its whole
  original tag, for a write since 1.5.0 whose tag nobody changed since).
* ``POST /api/music/library-tools/cover-art/check``, ``GET .../cover-art/check``
  — the read-only check of the files Domovoi wrote a cover into, as one
  background job (``domovoi/cover_art_check.py``); it changes nothing.
* ``POST /api/music/library-tools/cover-art/names/preview``, ``POST
  .../cover-art/names``, ``GET .../cover-art/names``, ``POST
  .../cover-art/names/{track_id}/undo``, ``POST .../cover-art/names/undo-run``
  — a one-off repair from the check's list: the library's title, artist and
  album appended into the ticked MP3 files that lack them
  (``domovoi/cover_art_names.py``), as one paced job, with Undo per file
  and per run. No setting writes names into files in general.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

import anyio
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import text

from domovoi import cover_art_check, cover_art_names, cover_art_writer, library_cover_version, library_trash
from domovoi import library_duplicates as dups
from domovoi import library_file_ids as _library_file_ids  # noqa: F401 — the indexer's lazy import (restore)
from domovoi import library_playlists_import as _playlists_import  # noqa: F401 — preloaded for the guard
from domovoi import media_tags
from domovoi.admin_auth import require_admin_mutation, require_admin_read
from domovoi.clients.musicbrainz import is_mbid
from domovoi.config import settings as core_settings
from web.backend.db import session_scope

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/music/library-tools", tags=["music"])
READ = [Depends(require_admin_read)]
ADMIN = [Depends(require_admin_mutation)]

#: Most groups returned (the biggest first).
MAX_GROUPS = 1000


def _music_root() -> Path:
    return Path(core_settings.music_dir).expanduser().resolve(strict=False)


def _rel(path: str) -> str:
    try:
        return Path(path).resolve(strict=False).relative_to(_music_root()).as_posix()
    except (ValueError, OSError):
        return Path(path).name


def _folder_image(path: Path) -> bool:
    try:
        return any(p.stem.lower() in ("cover", "folder", "front", "album")
                   and p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp")
                   for p in path.parent.iterdir())
    except OSError:
        return False


def _file_facts(path_str: str) -> tuple[int | None, bool]:
    """(size in bytes, has cover art) of one file; blocking."""
    path = Path(path_str)
    try:
        size = path.stat().st_size
    except OSError:
        return None, False
    if _folder_image(path):
        return size, True
    try:
        f = media_tags.read(path)
    except Exception:  # noqa: BLE001
        return size, False
    if f is None:
        return size, False
    if f.pictures:
        return size, True
    tags = f.tags
    if tags is None:
        return size, False
    getall = getattr(tags, "getall", None)
    if callable(getall):
        return size, bool(getall("APIC"))
    for key in ("covr", "WM/Picture", "metadata_block_picture", "coverart"):
        try:
            if tags.get(key):
                return size, True
        except Exception:  # noqa: BLE001
            continue
    return size, False


# ─── Duplicates ──────────────────────────────────────────────────────────


def _identity_word(c: dups.Copy) -> str:
    return ("identified", "tagged", "untagged")[2 - c.identity]


async def _load_copies() -> tuple[list[dups.Copy], dict[int, dict[str, Any]]]:
    async with session_scope() as s:
        rows = (await s.execute(text(
            "SELECT id, title, artist, album, duration_sec, musicbrainz_recording_id, file_path, "
            "favorited FROM library_tracks ORDER BY added_at, id"
        ))).all()
    copies, extra = [], {}
    for n, r in enumerate(rows):
        copies.append(dups.Copy(int(r[0]), r[1], r[2], r[3], r[4], r[5], added_order=n))
        extra[int(r[0])] = {"file_path": r[6], "favorited": bool(r[7])}
    return copies, extra


@router.get("/duplicates", dependencies=READ)
async def list_duplicates() -> dict[str, Any]:
    """Groups of copies of one song (module docstring)."""
    copies, extra = await _load_copies()
    groups = dups.find_groups(copies)
    async with session_scope() as s:
        kept = {r[0] for r in (await s.execute(text(
            "SELECT group_key FROM library_duplicate_keeps"))).all()}
        counts = {int(r[0]): int(r[1]) for r in (await s.execute(text(
            "SELECT track_id, count(*) FROM playlist_tracks GROUP BY track_id"))).all()}
    shown = [g for g in groups if g.key not in kept][:MAX_GROUPS]
    # Sizes and art: only for the copies shown (a stat and a tag read each).
    wanted = [c for g in shown for c in g.copies]

    def facts() -> dict[int, tuple[int | None, bool]]:
        return {c.id: _file_facts(extra[c.id]["file_path"]) for c in wanted}

    got = await anyio.to_thread.run_sync(facts)
    out = []
    for g in shown:
        for c in g.copies:
            c.size_bytes, c.has_art = got.get(c.id, (None, False))
        best = dups.best_copy(g.copies)
        out.append({
            "key": g.key, "kind": g.kind, "label": dups.KIND_LABELS[g.kind], "best_id": best.id,
            "members": [{
                "id": c.id, "title": c.title, "artist": c.artist, "album": c.album,
                "duration_sec": c.duration_sec,
                "bitrate_kbps": round(c.bitrate_kbps) if c.bitrate_kbps else None,
                "identity": _identity_word(c), "has_art": c.has_art,
                "path": _rel(extra[c.id]["file_path"]),
                "playlists": counts.get(c.id, 0),
                "missing": c.size_bytes is None,
            } for c in g.copies],
        })
    return {"groups": out, "total": len(groups), "kept": sum(1 for g in groups if g.key in kept)}


class ResolveBody(BaseModel):
    keep_id: int
    member_ids: list[int] = Field(..., min_length=2, max_length=50)


class KeepBothBody(BaseModel):
    member_ids: list[int] = Field(..., min_length=2, max_length=50)


async def _repoint(s: Any, gone: int, keep: int) -> None:
    """Everything that named ``gone`` names ``keep`` instead: playlist
    entries (where ``keep`` isn't already in that playlist), the favourite
    flag, listening history."""
    await s.execute(text(
        "DELETE FROM playlist_tracks pt WHERE pt.track_id = :gone AND EXISTS ("
        "SELECT 1 FROM playlist_tracks k WHERE k.playlist_id = pt.playlist_id AND k.track_id = :keep)"
    ), {"gone": gone, "keep": keep})
    await s.execute(text("UPDATE playlist_tracks SET track_id = :keep WHERE track_id = :gone"),
                    {"gone": gone, "keep": keep})
    await s.execute(text(
        "UPDATE library_tracks SET favorited = TRUE WHERE id = :keep "
        "AND EXISTS (SELECT 1 FROM library_tracks WHERE id = :gone AND favorited)"
    ), {"gone": gone, "keep": keep})
    try:
        async with s.begin_nested():
            await s.execute(text("UPDATE music_listens SET track_id = :keep WHERE track_id = :gone"),
                            {"gone": gone, "keep": keep})
    except Exception as e:  # noqa: BLE001 — history is a nicety
        log.debug("duplicates: listening history not moved: %s", e)


@router.post("/duplicates/resolve", dependencies=ADMIN)
async def resolve_duplicates(body: ResolveBody, request: Request) -> dict[str, Any]:
    """Keep ``keep_id``; move every other copy in ``member_ids`` into the
    trash folder (not deleted: Restore puts it back)."""
    ids = list(dict.fromkeys(int(i) for i in body.member_ids))
    if body.keep_id not in ids or len(ids) < 2:
        raise HTTPException(status_code=400, detail="keep one of the group's copies")
    async with session_scope() as s:
        rows = {int(r.id): r for r in (await s.execute(text(
            "SELECT id, file_path, title, artist, album, duration_sec, musicbrainz_recording_id, "
            "enrich_outcome, favorited FROM library_tracks WHERE id = ANY(:ids)"
        ), {"ids": ids})).all()}
    if body.keep_id not in rows:
        raise HTTPException(status_code=404, detail="the copy to keep isn't in the library any more")
    moved, failed = [], []
    for tid in ids:
        if tid == body.keep_id or tid not in rows:
            continue
        r = rows[tid]
        try:
            dest = await anyio.to_thread.run_sync(
                library_trash.move_to_trash, r.file_path, core_settings.music_dir)
        except library_trash.TrashError as e:
            failed.append({"id": tid, "reason": str(e)})
            continue
        snapshot = {k: getattr(r, k) for k in (
            "title", "artist", "album", "duration_sec", "musicbrainz_recording_id",
            "enrich_outcome", "favorited")}
        try:
            async with session_scope() as s:
                await _repoint(s, tid, body.keep_id)
                await s.execute(text(
                    "INSERT INTO library_trash (original_path, trash_path, track, kept_track_id) "
                    "VALUES (:o, :t, CAST(:j AS jsonb), :k)"
                ), {"o": r.file_path, "t": str(dest), "j": json.dumps(snapshot), "k": body.keep_id})
                await s.execute(text("DELETE FROM library_tracks WHERE id = :id"), {"id": tid})
                await s.execute(text("SELECT pg_notify('library_changed', 'duplicates')"))
                await s.execute(text("SELECT pg_notify('playlists_changed', 'duplicates')"))
                await s.commit()
        except Exception as e:  # noqa: BLE001 — put the file back; the row stayed
            log.warning("duplicates: couldn't update the library for %s: %s", tid, e)
            try:
                await anyio.to_thread.run_sync(
                    library_trash.restore_file, dest, r.file_path, core_settings.music_dir)
            except library_trash.TrashError:
                pass
            failed.append({"id": tid, "reason": "the library couldn't be updated"})
            continue
        moved.append(tid)
    # The copies moved out leave every room's player too (S2-18).
    if moved:
        from web.backend.api.music import tell_rooms_tracks_removed

        await tell_rooms_tracks_removed(request, [rows[t].file_path for t in moved])
    return {"moved": moved, "failed": failed, "kept": body.keep_id}


@router.post("/duplicates/keep-both", dependencies=ADMIN)
async def keep_both(body: KeepBothBody) -> dict[str, Any]:
    key = dups.group_key(body.member_ids)
    async with session_scope() as s:
        await s.execute(text(
            "INSERT INTO library_duplicate_keeps (group_key, member_ids) VALUES (:k, :m) "
            "ON CONFLICT (group_key) DO UPDATE SET decided_at = now()"
        ), {"k": key, "m": sorted(int(i) for i in body.member_ids)})
        await s.commit()
    return {"key": key}


@router.get("/trash", dependencies=READ)
async def list_trash() -> dict[str, Any]:
    async with session_scope() as s:
        rows = (await s.execute(text(
            "SELECT id, original_path, trash_path, track, kept_track_id, moved_at "
            "FROM library_trash WHERE restored_at IS NULL ORDER BY moved_at DESC, id DESC LIMIT 500"
        ))).all()
    out = []
    for r in rows:
        track = r.track if isinstance(r.track, dict) else json.loads(r.track or "{}")
        out.append({
            "id": int(r.id), "path": _rel(r.original_path), "title": track.get("title"),
            "artist": track.get("artist"), "kept_track_id": r.kept_track_id,
            "moved_at": r.moved_at.isoformat() if r.moved_at else None,
            "in_trash": Path(r.trash_path).is_file(),
        })
    return {"items": out, "folder": library_trash.TRASH_DIR_NAME}


@router.post("/trash/{item_id}/restore", dependencies=ADMIN)
async def restore_from_trash(item_id: int) -> dict[str, Any]:
    from domovoi.workers.library_indexer import index_paths

    async with session_scope() as s:
        r = (await s.execute(text(
            "SELECT original_path, trash_path, track FROM library_trash "
            "WHERE id = :id AND restored_at IS NULL"), {"id": item_id})).first()
    if r is None:
        raise HTTPException(status_code=404, detail="nothing to restore")
    try:
        await anyio.to_thread.run_sync(
            library_trash.restore_file, r.trash_path, r.original_path, core_settings.music_dir)
    except library_trash.TrashError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    await index_paths([r.original_path])
    track = r.track if isinstance(r.track, dict) else json.loads(r.track or "{}")
    resolved = str(Path(r.original_path).expanduser().resolve(strict=False))
    async with session_scope() as s:
        await s.execute(text(
            "UPDATE library_tracks SET title = COALESCE(:t, title), artist = COALESCE(:a, artist), "
            "album = COALESCE(:al, album), musicbrainz_recording_id = COALESCE(:mb, musicbrainz_recording_id), "
            "enrich_outcome = COALESCE(:o, enrich_outcome), "
            "enriched_at = CASE WHEN :o IS NULL THEN enriched_at ELSE now() END "
            "WHERE file_path IN (:p, :rp)"
        ), {"t": track.get("title"), "a": track.get("artist"), "al": track.get("album"),
            "mb": track.get("musicbrainz_recording_id"), "o": track.get("enrich_outcome"),
            "p": r.original_path, "rp": resolved})
        await s.execute(text("UPDATE library_trash SET restored_at = now() WHERE id = :id"),
                        {"id": item_id})
        await s.commit()
    return {"restored": True, "path": _rel(r.original_path)}


# ─── Needs review ────────────────────────────────────────────────────────


@router.get("/review", dependencies=READ)
async def list_review() -> dict[str, Any]:
    async with session_scope() as s:
        rows = (await s.execute(text(
            "SELECT c.track_id, c.reason, c.candidates, c.stored_at, t.title, t.artist, t.album, "
            "t.duration_sec, t.file_path FROM library_match_candidates c "
            "JOIN library_tracks t ON t.id = c.track_id WHERE c.decided IS NULL "
            "ORDER BY c.stored_at DESC, c.track_id LIMIT 1000"
        ))).all()
    items = []
    for r in rows:
        cands = r.candidates if isinstance(r.candidates, list) else json.loads(r.candidates or "[]")
        items.append({
            "track_id": int(r.track_id), "reason": r.reason,
            "title": r.title, "artist": r.artist, "album": r.album, "duration_sec": r.duration_sec,
            "file": Path(r.file_path).name, "candidates": cands[:5],
        })
    return {"items": items}


class ApplyBody(BaseModel):
    index: int = Field(..., ge=0, le=4)


@router.post("/review/{track_id}/apply", dependencies=ADMIN)
async def apply_review(track_id: int, body: ApplyBody) -> dict[str, Any]:
    async with session_scope() as s:
        r = (await s.execute(text(
            "SELECT candidates FROM library_match_candidates WHERE track_id = :id AND decided IS NULL"
        ), {"id": track_id})).first()
        if r is None:
            raise HTTPException(status_code=404, detail="nothing waits for review on that song")
        cands = r[0] if isinstance(r[0], list) else json.loads(r[0] or "[]")
        if body.index >= len(cands):
            raise HTTPException(status_code=400, detail="no such candidate")
        c = cands[body.index]
        mb = c.get("recording_id") if is_mbid(c.get("recording_id")) else None
        rg = c.get("release_group_id") if is_mbid(c.get("release_group_id")) else None
        # Like a hand edit: the names, the id; outcome 'reviewed' so song
        # recognition never renames it; the year and genre a previous id
        # brought go, and the year / genre fetch asks about this one.
        await s.execute(text("""
            UPDATE library_tracks SET
                title = COALESCE(CAST(:t AS text), title),
                artist = COALESCE(CAST(:a AS text), artist),
                album = COALESCE(CAST(:al AS text), album),
                musicbrainz_recording_id = CAST(:mb AS text),
                musicbrainz_release_id = NULL,
                musicbrainz_release_group_id = CAST(:rg AS text),
                year = CASE WHEN year_source = 'musicbrainz' THEN NULL ELSE year END,
                year_source = CASE WHEN year_source = 'musicbrainz' THEN NULL ELSE year_source END,
                genre = CASE WHEN genre_source = 'musicbrainz' THEN NULL ELSE genre END,
                genre_keys = CASE WHEN genre_source = 'musicbrainz' THEN NULL ELSE genre_keys END,
                genre_source = CASE WHEN genre_source = 'musicbrainz' THEN NULL ELSE genre_source END,
                year_checked_at = NULL,
                genre_checked_at = NULL,
                enriched_at = now(),
                enrich_outcome = 'reviewed'
            WHERE id = :id
        """), {"id": track_id, "t": c.get("title"), "a": c.get("artist"), "al": c.get("album"),
               "mb": mb, "rg": rg})
        await s.execute(text(
            "UPDATE library_match_candidates SET decided = 'applied', decided_at = now() "
            "WHERE track_id = :id"), {"id": track_id})
        await s.execute(text("SELECT pg_notify('library_changed', 'reviewed')"))
        await s.commit()
    return {"applied": True, "track_id": track_id}


@router.post("/review/{track_id}/skip", dependencies=ADMIN)
async def skip_review(track_id: int) -> dict[str, Any]:
    async with session_scope() as s:
        res = await s.execute(text(
            "UPDATE library_match_candidates SET decided = 'skipped', decided_at = now() "
            "WHERE track_id = :id AND decided IS NULL"), {"id": track_id})
        await s.commit()
    if not res.rowcount:
        raise HTTPException(status_code=404, detail="nothing waits for review on that song")
    return {"skipped": True, "track_id": track_id}


# ─── Cover art ───────────────────────────────────────────────────────────


@router.get("/cover-art", dependencies=READ)
async def cover_art_status() -> dict[str, Any]:
    async with session_scope() as s:
        counts = {r[0]: int(r[1]) for r in (await s.execute(text(
            "SELECT state, count(*) FROM library_cover_art GROUP BY state"))).all()}
        rows = (await s.execute(text(
            "SELECT c.track_id, c.state, c.note, c.had_art, c.written_at, c.checked_at, "
            "t.title, t.artist, t.album, t.cover_rev FROM library_cover_art c "
            "JOIN library_tracks t ON t.id = c.track_id "
            "WHERE c.state IN ('written', 'cached', 'skipped') "
            "ORDER BY c.checked_at DESC LIMIT 300"
        ))).all()
    return {
        "enabled": bool(core_settings.library_cover_art_enabled),
        "mode": core_settings.library_cover_art_mode,
        "counts": counts,
        "items": [{
            "track_id": int(r.track_id), "state": r.state, "note": r.note, "had_art": r.had_art,
            "written_at": r.written_at.isoformat() if r.written_at else None,
            "title": r.title, "artist": r.artist, "album": r.album,
            # The track's cover version (V059), for a ?v= cover URL.
            "cover_v": int(r.cover_rev or 0),
        } for r in rows],
    }


async def _undo_one(track_id: int) -> dict[str, Any]:
    async with session_scope() as s:
        r = (await s.execute(text(
            "SELECT c.state, c.snapshot_path, t.file_path FROM library_cover_art c "
            "JOIN library_tracks t ON t.id = c.track_id WHERE c.track_id = :id"), {"id": track_id})).first()
    if r is None or r.state not in ("written", "cached"):
        raise HTTPException(status_code=404, detail="Domovoi hasn't added art to that song")
    if r.state == "cached":
        await anyio.to_thread.run_sync(cover_art_writer.remove_cached_cover, track_id)
    else:
        try:
            await anyio.to_thread.run_sync(cover_art_writer.undo, Path(r.file_path), r.snapshot_path)
        except cover_art_writer.CoverWriteSkipped as e:
            raise HTTPException(status_code=409, detail=str(e)) from e
        except OSError as e:
            raise HTTPException(status_code=409, detail=f"couldn't change the file: {e.strerror or e}") from e
    # The file as Undo left it, so the next rescan doesn't count it again.
    sig = (None if r.state == "cached" else
           await anyio.to_thread.run_sync(library_cover_version.cover_signature, r.file_path))
    async with session_scope() as s:
        await s.execute(text(
            "UPDATE library_cover_art SET state = 'undone', note = 'undone', checked_at = now() "
            "WHERE track_id = :id"), {"id": track_id})
        await s.execute(text("SELECT pg_notify('library_changed', :p)"), {"p": f"cover={track_id}"})
        # A new cover version (V059): the cover URL changes and
        # `library.cover.changed` names the track.
        await library_cover_version.bump(s, [track_id], {track_id: sig})
        await s.commit()
    return {"undone": True, "track_id": track_id}


class _CheckJob:
    """The one cover-art check job of this process (``POST`` starts it, a
    second ``POST`` while it runs answers with the running one, ``GET``
    says how far it is and, when done, what it found)."""

    def __init__(self) -> None:
        self.state = "idle"            # idle | running | done | failed
        self.done = 0
        self.total = 0
        self.started_at: float | None = None
        self.finished_at: float | None = None
        self.result: dict[str, Any] | None = None
        self.error: str | None = None
        self.task: Any = None

    def view(self) -> dict[str, Any]:
        return {"state": self.state, "done": self.done, "total": self.total,
                "started_at": self.started_at, "finished_at": self.finished_at,
                "result": self.result, "error": self.error}


_check_job = _CheckJob()


async def _run_check(job: _CheckJob) -> None:
    import time

    def progress(done: int, total: int) -> None:
        job.done, job.total = done, total

    try:
        async with session_scope() as s:
            rows = await cover_art_check.load_rows(s)
        job.total = len(rows)
        root = _music_root()
        job.result = await anyio.to_thread.run_sync(
            lambda: cover_art_check.check(rows, music_root=root, progress=progress))
        job.state = "done"
    except Exception as e:  # noqa: BLE001 — reported on the job, never raised into the loop
        log.warning("cover-art check failed: %s", type(e).__name__)
        job.error = "the check couldn't finish; see the web log"
        job.state = "failed"
    finally:
        job.finished_at = time.time()


@router.post("/cover-art/check", dependencies=ADMIN)
async def start_cover_art_check() -> dict[str, Any]:
    """Start the read-only check of the files Domovoi wrote a cover into
    (``domovoi/cover_art_check.py``: a title, artist, album, year or genre
    the library still has that the tag lacks; any frame of a kept original
    tag the file no longer has). One at a time: while one runs, this
    answers with it. It reads the files' tags; it changes nothing."""
    import asyncio
    import time

    job = _check_job
    if job.state != "running":
        job.state, job.done, job.total = "running", 0, 0
        job.started_at, job.finished_at = time.time(), None
        job.result, job.error = None, None
        job.task = asyncio.create_task(_run_check(job), name="cover-art-check")
    return job.view()


@router.get("/cover-art/check", dependencies=READ)
async def cover_art_check_status() -> dict[str, Any]:
    """The cover-art check job: ``{state, done, total, started_at,
    finished_at, result, error}`` (``result`` once ``done``)."""
    return _check_job.view()


# ─── Names back into files: the one-off repair (cover_art_names) ─────────


class NamesBody(BaseModel):
    track_ids: list[int] = Field(..., min_length=1, max_length=cover_art_names.MAX_FILES)


_RUN_ID = re.compile(r"[0-9a-f]{32}\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")


class NamesStartBody(NamesBody):
    #: The preview's ``digest``: the run writes exactly what was confirmed.
    digest: str = Field(..., min_length=64, max_length=64)

    @field_validator("digest")
    @classmethod
    def _digest(cls, v: str) -> str:
        if not _DIGEST.match(v):
            raise ValueError("not a plan digest")
        return v


class NamesUndoRunBody(BaseModel):
    run_id: str = Field(..., min_length=32, max_length=32)

    @field_validator("run_id")
    @classmethod
    def _run_id(cls, v: str) -> str:
        if not _RUN_ID.match(v):
            raise ValueError("not a run id")
        return v


class _NamesJob:
    """The one names job of this process: a repair run (``write``) or the
    undo of a whole run (``undo``). A second ``POST`` while one runs
    answers with the running one."""

    def __init__(self) -> None:
        self.state = "idle"            # idle | running | done | failed
        self.kind: str | None = None   # write | undo
        self.run_id: str | None = None
        self.done = 0
        self.total = 0
        self.started_at: float | None = None
        self.finished_at: float | None = None
        self.results: list[dict[str, Any]] = []
        self.error: str | None = None
        self.task: Any = None

    def view(self) -> dict[str, Any]:
        counts: dict[str, int] = {}
        for r in self.results:
            counts[r["outcome"]] = counts.get(r["outcome"], 0) + 1
        return {"state": self.state, "kind": self.kind, "run_id": self.run_id,
                "done": self.done, "total": self.total,
                "started_at": self.started_at, "finished_at": self.finished_at,
                "counts": counts, "results": self.results, "error": self.error}


_names_job = _NamesJob()


async def _names_pause() -> None:
    """The pause between two files of a run."""
    await anyio.sleep(cover_art_names.PACE_SEC)


async def _names_one(f: dict[str, Any], run_id: str) -> dict[str, Any]:
    out = {"track_id": f["track_id"], "path": f["path"], "fields": []}
    if not f.get("file_key"):
        # Nothing binds it to the file the check listed (R7F-MEDIA-1).
        return {**out, "outcome": "skipped", "reason": PLAN_CHANGED}
    # The row as it is now (a run is paced: minutes can pass between files).
    async with session_scope() as s:
        row = (await s.execute(text(
            "SELECT id, file_path, title, artist, album FROM library_tracks WHERE id = :id"
        ), {"id": f["track_id"]})).first()
    if row is None:
        return {**out, "outcome": "skipped", "reason": "the song isn't in the library any more"}
    if _rel(row.file_path) != f["path"]:
        return {**out, "outcome": "skipped", "reason": "the song's file moved since the check"}
    library = {"title": row.title, "artist": row.artist, "album": row.album}
    if any(cover_art_names.clean_value(library[n]) != v for n, v in f["names"].items()):
        return {**out, "outcome": "skipped", "reason": "the library's names changed since the check"}
    snap = cover_art_names.names_snapshot_path(f["track_id"], row.file_path)
    try:
        res = await anyio.to_thread.run_sync(lambda: cover_art_names.put_names(
            Path(row.file_path), f["names"], snapshot_path=snap, run_id=run_id,
            track_id=f["track_id"], expect_file_key=f.get("file_key")))
    except cover_art_writer.CoverWriteSkipped as e:
        return {**out, "outcome": "skipped", "reason": str(e)}
    except OSError as e:
        return {**out, "outcome": "failed", "reason": f"couldn't change the file: {e.strerror or e}"}
    return {**out, "outcome": "written", "fields": res.fields}


async def _run_names(job: _NamesJob, files: list[dict[str, Any]]) -> None:
    import time

    try:
        for i, f in enumerate(files):
            if i:
                await _names_pause()
            job.results.append(await _names_one(f, job.run_id or ""))
            job.done = i + 1
        job.state = "done"
    except Exception as e:  # noqa: BLE001 — reported on the job, never raised into the loop
        log.warning("cover-art names run failed: %s", type(e).__name__)
        job.error = "the run couldn't finish; see the web log"
        job.state = "failed"
    finally:
        job.finished_at = time.time()


async def _run_names_undo(job: _NamesJob, snaps: list[tuple[Path, dict[str, Any]]]) -> None:
    import time

    try:
        for i, (p, snap) in enumerate(snaps):
            if i:
                await _names_pause()
            tid = int(snap.get("track_id") or 0)
            out = {"track_id": tid, "path": _rel(str(snap.get("file_path"))), "fields": []}
            try:
                fields = await anyio.to_thread.run_sync(
                    cover_art_names.undo_names, Path(str(snap.get("file_path"))), p)
                out.update(outcome="undone", fields=fields)
            except cover_art_writer.CoverWriteSkipped as e:
                out.update(outcome="skipped", reason=str(e))
            except OSError as e:
                out.update(outcome="failed", reason=f"couldn't change the file: {e.strerror or e}")
            job.results.append(out)
            job.done = i + 1
        job.state = "done"
    except Exception as e:  # noqa: BLE001
        log.warning("cover-art names undo failed: %s", type(e).__name__)
        job.error = "the undo couldn't finish; see the web log"
        job.state = "failed"
    finally:
        job.finished_at = time.time()


def _start_names_job(kind: str, run_id: str, total: int, coro_fn: Any) -> dict[str, Any]:
    import asyncio
    import time

    job = _names_job
    job.state, job.kind, job.run_id = "running", kind, run_id
    job.done, job.total, job.results, job.error = 0, total, [], None
    job.started_at, job.finished_at = time.time(), None
    job.task = asyncio.create_task(coro_fn(job), name=f"cover-art-names-{kind}")
    return job.view()


#: The refusal when the confirmed plan isn't what a run would write now.
PLAN_CHANGED = "the list changed; review it again"


def _checked_result() -> dict[str, Any]:
    if _check_job.state != "done" or not _check_job.result:
        raise HTTPException(status_code=409, detail="run Check files first; names are put back "
                                                    "only from its list")
    return _check_job.result


@router.post("/cover-art/names/preview", dependencies=ADMIN)
async def preview_cover_art_names(body: NamesBody) -> dict[str, Any]:
    """What putting names back into the ticked files would write, from the
    check's list (``domovoi/cover_art_names.py``, ``plan``): every file and
    its names, counts per folder, per group and in total, and the files
    left out with a reason. Changes nothing."""
    return cover_art_names.plan(_checked_result(), body.track_ids)


@router.post("/cover-art/names", dependencies=ADMIN)
async def start_cover_art_names(body: NamesStartBody) -> dict[str, Any]:
    """Put the library's title, artist and album back into the ticked MP3
    files the check listed (a one-off repair; ``domovoi/cover_art_names.py``):
    appended, never replacing a frame, verified, with Undo. ``digest`` is
    the preview's: when the plan rebuilt now differs from the one confirmed
    (a new check, other names), ``409``. One paced job at a time: while one
    runs, this answers with it."""
    import uuid

    if _names_job.state == "running":
        return _names_job.view()
    p = cover_art_names.plan(_checked_result(), body.track_ids)
    if not p["files"]:
        raise HTTPException(status_code=400, detail="none of those files has a name to put back")
    if p["digest"] != body.digest:
        raise HTTPException(status_code=409, detail=PLAN_CHANGED)
    if any(not f.get("file_key") for f in p["files"]):
        # A check from before files were fingerprinted, or a file it couldn't
        # fingerprint: nothing binds the names to the file that was listed
        # (R7F-MEDIA-1). Check the files again.
        raise HTTPException(status_code=409, detail=PLAN_CHANGED)
    files = p["files"]
    return _start_names_job("write", uuid.uuid4().hex, len(files),
                            lambda job: _run_names(job, files))


@router.get("/cover-art/names", dependencies=READ)
async def cover_art_names_status() -> dict[str, Any]:
    """The names job (``{state, kind, run_id, done, total, counts,
    results, ...}``) and every run so far (``runs``: ``{run_id, at, files,
    undone}``, newest first)."""
    runs = await anyio.to_thread.run_sync(cover_art_names.list_runs)
    return {"job": _names_job.view(), "runs": runs}


@router.post("/cover-art/names/undo-run", dependencies=ADMIN)
async def undo_cover_art_names_run(body: NamesUndoRunBody) -> dict[str, Any]:
    """Take the names one run added out of its files again, as one paced
    job (each file as :func:`undo_cover_art_names` does it)."""
    if _names_job.state == "running":
        return _names_job.view()
    snaps = [x for x in await anyio.to_thread.run_sync(cover_art_names.run_snapshots, body.run_id)
             if not x[1].get("undone")]
    if _names_job.state == "running":
        return _names_job.view()          # another press started one meanwhile
    if not snaps:
        raise HTTPException(status_code=404, detail="nothing from that run is left to undo")
    return _start_names_job("undo", body.run_id, len(snaps),
                            lambda job: _run_names_undo(job, snaps))


@router.post("/cover-art/names/{track_id}/undo", dependencies=ADMIN)
async def undo_cover_art_names(track_id: int) -> dict[str, Any]:
    """Take the names the repair added out of one file: its tag as it was
    before, when nobody changed it since; else only the added frames.
    ``409`` while a run or an undo job is going."""
    if _names_job.state == "running":
        raise HTTPException(status_code=409, detail="wait for the running names job to finish")
    async with session_scope() as s:
        r = (await s.execute(text("SELECT file_path FROM library_tracks WHERE id = :id"),
                             {"id": track_id})).first()
    if r is None:
        raise HTTPException(status_code=404, detail="that song isn't in the library")
    snap = cover_art_names.names_snapshot_path(track_id, r.file_path)
    if not snap.is_file():
        raise HTTPException(status_code=404, detail="Domovoi put no names into that file")
    try:
        fields = await anyio.to_thread.run_sync(cover_art_names.undo_names, Path(r.file_path), snap)
    except cover_art_writer.CoverWriteSkipped as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except OSError as e:
        raise HTTPException(status_code=409, detail=f"couldn't change the file: {e.strerror or e}") from e
    return {"undone": True, "track_id": track_id, "fields": fields}


@router.post("/cover-art/{track_id}/undo", dependencies=ADMIN)
async def undo_cover_art(track_id: int) -> dict[str, Any]:
    """Put the file back as it was before Domovoi's first cover write (its
    own pictures back, or none), or drop Domovoi's own copy. The song is
    then left alone (``undone``) unless its album changes."""
    return await _undo_one(track_id)


__all__ = ["router"]
