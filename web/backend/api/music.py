"""Music API — library, playlists bridge, now-playing, controls, upload.

Read endpoints hit Postgres directly (library_tracks) and per-room MPD
daemons (current song / state / elapsed). Action endpoints — play,
pause, skip, reindex, enrich, add-by-query/url — proxy to the core's
``/v1/admin/*`` surface.

Provider-specific search/browse/download UIs are NOT here (design
§10.1): media-provider plugins ship their own pages under
``/api/plugins/<slug>/...``. The core music surface stays generic —
"add by query" / "add by url" enqueue rows in the provider-agnostic
media-acquisition queue (§4.8) and answer with graceful-absence copy
when no fulfiller plugin is installed. The generic queue readout lives
at ``/api/acquisitions``.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import hashlib
import io
import logging
import os
import stat
import threading
import zipfile
from collections import OrderedDict
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import text

from domovoi.room_ids import require_room_id_path
from domovoi.admin_auth import (
    check_device_request,
    require_admin_mutation,
    require_admin_security,
    require_admin_security_read,
    require_device,
)
from domovoi.cover_art_writer import cover_cache_file
from domovoi.doc_extract import safe
from domovoi.library_cover_version import cover_url
from domovoi.player_relay import redact as redact_relay
from domovoi.signin_first import SignInBeforeBodyRoute
from web.backend.api import music_search, paging
from web.backend.api.files_security import is_sensitive_name, os_error_detail, unstorable_reason
from web.backend.api.paging import SortKey
# The guest gate (owner decision 2026-10-10): the previous button takes a
# guest on a playing room too, like the room queue.
from web.backend.api.music_queue import GUEST_OR_DEVICE
from web.backend.db import session_scope
from web.backend.domovoi_client import (
    auth_forward_headers,
    bridge_response,
    get_admin,
    get_cached_snapshot,
    post_admin,
)
from web.backend.schemas import (
    AddByQueryRequest,
    AddByUrlRequest,
    CastTracksRequest,
    FavoriteNowPlayingResult,
    LibraryPage,
    LibraryStats,
    NowPlaying,
    NowPlayingSong,
    Playlist,
    PlayPlaylistRequest,
    PlayRequest,
    PlayTrackRequest,
    Track,
    TrackPatch,
)

log = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/music", tags=["music"],
    dependencies=[Depends(require_room_id_path)],
    route_class=SignInBeforeBodyRoute,
)

# ─── Auth tiers (REV-1) ────────────────────────────────────────────────────
# Playing, queueing, tagging and uploading music are ORDINARY household
# actions: a paired phone does them without the admin password, so they
# take the household device token (``X-Device-Token``) or an admin Bearer,
# and keep the pre-setup LAN grace so a fresh install still works.
#
# The two library-wide jobs take the ADMIN tier instead, because the core
# routes they proxy to do (``/v1/admin/library/reindex`` and ``/enrich``).
# Both hops have to name the same tier, or the refusal only moves one
# process further in. The corollary (F-A017): a device-tier route must
# not DEPEND on an admin-tier hop either — the upload below indexes the
# files it wrote itself rather than calling the admin sweep.
#
# ``pause`` / ``resume`` / ``stop`` / ``skip`` wear no gate at THIS hop:
# they are the video satellite's kiosk transport row (FE-3). The core
# route they proxy to takes the device tier, so a call still needs the
# household token (the kiosk is paired by its URL — display.jsx), and a
# queue block does not cover them (``_assert_may_replace_queue``). See
# ``domovoi/tests/test_kiosk_surface_is_documented.py``.
DEVICE = [Depends(require_device)]
ADMIN = [Depends(require_admin_mutation)]
# The re-match and the undo of song recognition's name changes (2026-11-28):
# the security tier at both hops, no pre-setup grace.
SECURITY = [Depends(require_admin_security)]
SECURITY_READ = [Depends(require_admin_security_read)]


# ─── Library ───────────────────────────────────────────────────────────────


# Every sort ends with ``id`` as a stable tiebreaker so rows with equal
# sort keys keep a consistent order. Without this, a bulk-indexer batch
# that stamps the same ``added_at`` on every row leaves ties to MVCC heap
# order — and a single UPDATE on a tied row (favoriting it, say) rewrites
# its tuple at the end of the heap, which the next SELECT then renders as
# "the row jumped to the bottom of the page." The id tiebreaker pins the
# order — and makes the key unique, which is what lets a cursor name one
# row (paging.keyset_where).
_ADDED_DESC = [SortKey("added_at", desc=True, kind="ts"), SortKey("id", desc=True, kind="int")]
_SORT_KEYS: dict[str, list[SortKey]] = {
    "added_desc": _ADDED_DESC,
    "added_asc": [SortKey("added_at", kind="ts"), SortKey("id", kind="int")],
    # NULL titles / artists / durations go last, as they always did
    # (``ASC NULLS LAST`` / ``DESC NULLS LAST``).
    "title": [SortKey("LOWER(title)", nulls_last=True), *_ADDED_DESC],
    "artist": [SortKey("LOWER(artist)", nulls_last=True), *_ADDED_DESC],
    "duration": [SortKey("duration_sec", desc=True, nulls_last=True, kind="int"), *_ADDED_DESC],
    # An album in its own order (the files' order in the folder), albums
    # A-Z, no album last: how the Artists view lists one performer's songs.
    "album": [SortKey("LOWER(album)", nulls_last=True), SortKey("file_path"),
              SortKey("id", kind="int")],
}

# What every Track answer reads, in _row_to_track's order. ``track_columns``
# prefixes them for a join (web/backend/api/playlists.py).
_TRACK_COLUMN_NAMES = (
    "id", "file_path", "title", "artist", "album", "duration_sec",
    "source", "source_id", "musicbrainz_recording_id",
    "added_at", "added_via", "enriched_at", "favorited",
    "artist_credits", "cover_rev", "genre", "year",
)


def track_columns(alias: str = "") -> str:
    prefix = f"{alias}." if alias else ""
    return ", ".join(prefix + c for c in _TRACK_COLUMN_NAMES)


_TRACK_COLUMNS = track_columns()
_TRACK_COLUMN_COUNT = len(_TRACK_COLUMN_NAMES)


@router.get("/library", response_model=LibraryPage)
async def list_library(
    q: str | None = Query(
        default=None,
        description="Search (trimmed; past 200 characters cut, not refused): every word (case, accents, apostrophes, dots and hyphens "
                    "ignored) somewhere in title/artist/album, best match first; or a "
                    "substring of the library-relative file_path (the path a client is "
                    "shown, never the server's absolute one). When nothing holds every "
                    "word, the tracks most like the query (typos).",
    ),
    artist: str | None = Query(
        default=None, max_length=500,
        description="Only this performer's tracks, as GET /api/music/artists names "
                    "them: every credit naming them ('Jeezy, T.I.' counts for T.I.).",
    ),
    album: str | None = Query(
        default=None, max_length=500,
        description="With artist: only this album of theirs ('' = tracks with no album).",
    ),
    genre: str | None = Query(
        default=None, max_length=100,
        description="Only tracks of this genre, a key as GET /api/music/genres names "
                    "it (a track with several genres is under each); '' = tracks whose "
                    "tags have been read and have no genre.",
    ),
    source: str | None = Query(
        default=None,
        description="Filter by source column. Use 'manual' for rows with NULL source; "
                    "any other value matches exactly (source is an open enum — "
                    "provider plugins register their own values).",
    ),
    favorited: bool | None = Query(
        default=None,
        description="True → only favorited rows, False → only un-favorited, "
                    "omitted → no filter. The dashboard's 'favorites only' "
                    "checkbox sends True or omits.",
    ),
    sort: Literal["added_desc", "added_asc", "title", "artist", "duration", "album"] = Query(default="added_desc"),
    limit: int = Query(default=paging.DEFAULT_LIMIT, ge=1, le=paging.MAX_LIMIT,
                       description=paging.LIMIT_DOC),
    offset: int = Query(default=0, ge=0, description=paging.OFFSET_DOC),
    cursor: str | None = paging.cursor_query(),
) -> LibraryPage:
    """One page of ``library_tracks`` plus the unbounded count that
    matches the active ``q`` / ``source`` / ``favorited`` filters.

    Always paged (default 50, max 200), as it always was. ``cursor`` (from
    the previous page's ``next_cursor``) pages by keyset — rows added,
    removed or re-sorted while somebody scrolls are neither repeated nor
    skipped — and is what both clients now send; ``offset`` still works
    for the installed Android app (web/backend/api/paging.py).

    Sort options are whitelisted (the ORDER BY can't be user-supplied)
    so a malformed ``sort`` returns 422 rather than a SQL error.

    ``q`` (web/backend/api/music_search.py, owner 2026-11-11): every word,
    punctuation-, accent- and case-blind, somewhere in the title, artist
    or album — best match first, ``sort`` ordering the rows that match
    equally well; when no row holds every word, the rows most like the
    query (typos). ``artist`` (the Artists view): only that performer's
    tracks, every credit that names them ("Jeezy, T.I." is T.I.'s too);
    ``album`` narrows that to one of their albums. ``genre`` (the Genres
    view, V050): only that genre's tracks.
    """
    where_parts: list[str] = []
    params: dict[str, Any] = {"limit": limit + 1, "offset": offset}
    search_where: str | None = None
    q = music_search.clip_query(q)
    tokens = music_search.search_tokens(q) if q else []
    if q:
        # The path half of the search sees what a client is SHOWN (WEB-16):
        # matching the stored absolute path let an open caller recover the
        # operator's username a character at a time (``q=/home/k`` ...).
        path_clause = f"{_shown_path_sql(params)} ILIKE :q"
        params["q"] = f"%{q}%"
        search_where = (
            f"({music_search.token_filter(tokens, params)} OR {path_clause})"
            if tokens else f"({path_clause})"
        )
    if artist is not None:
        from web.backend.api import music_artists

        credits = await music_artists.credits_for(artist)
        params["artist_credits"] = list(credits)
        where_parts.append("artist = ANY(:artist_credits)")
        if album is not None:
            where_parts.append("album IS NOT DISTINCT FROM :artist_album")
            params["artist_album"] = album or None
    if genre is not None:
        from web.backend.api import music_genres

        where_parts.append(music_genres.genre_where(genre, params))
    if source:
        if source == "manual":
            where_parts.append("source IS NULL")
        else:
            where_parts.append("source = :source")
            params["source"] = source
    if favorited is not None:
        where_parts.append("favorited = :favorited")
        params["favorited"] = favorited

    def where_of(parts: list[str]) -> str:
        return f"WHERE {' AND '.join(parts)}" if parts else ""

    async with session_scope() as s:
        keys = _SORT_KEYS[sort]
        cursor_sort: str = sort
        if search_where is None:
            where = where_of(where_parts)
            total = int((await s.execute(
                text(f"SELECT COUNT(*) FROM library_tracks {where}"), params,
            )).scalar_one())
        else:
            # Best match first; the requested sort orders equal matches. A
            # cursor names the search mode too, so one cut for the plain
            # list (or the other mode) is refused rather than misread.
            where = where_of([*where_parts, search_where])
            total = int((await s.execute(
                text(f"SELECT COUNT(*) FROM library_tracks {where}"), params,
            )).scalar_one())
            # A query with no words (only punctuation: "!!!", "/") ranks
            # every path match the same. "0::int", not a bare 0: ORDER BY 0
            # is a column position to Postgres, an error.
            rank = music_search.rank_sql(tokens, params) if tokens else "0::int"
            cursor_sort = f"{sort}~q"
            if total == 0 and len(" ".join(tokens)) >= music_search.FUZZY_MIN_CHARS:
                params["sq"] = " ".join(tokens)
                await s.execute(text(music_search.fuzzy_threshold_sql()))
                where = where_of([*where_parts, music_search.fuzzy_filter(params)])
                total = int((await s.execute(
                    text(f"SELECT COUNT(*) FROM library_tracks {where}"), params,
                )).scalar_one())
                rank = music_search.fuzzy_rank_sql()
                cursor_sort = f"{sort}~near"
            keys = [SortKey(rank, desc=True, kind="int"), *keys]

        page_where = where
        if cursor is not None:
            after = paging.keyset_where(keys, cursor, cursor_sort, params)
            page_where = f"{where} AND {after}" if where else f"WHERE {after}"
            params["offset"] = 0

        rows = await s.execute(
            text(
                f"""
                SELECT {_TRACK_COLUMNS}, {paging.key_columns(keys)}
                FROM library_tracks
                {page_where}
                ORDER BY {paging.order_sql(keys)}
                LIMIT :limit OFFSET :offset
                """
            ),
            params,
        )
        page, has_more, next_cursor = paging.db_page(
            rows.all(), keys, limit=limit, sort=cursor_sort, key_offset=_TRACK_COLUMN_COUNT,
        )
        return LibraryPage(
            total=total, items=[_row_to_track(r) for r in page],
            limit=limit, offset=None if cursor is not None else offset,
            has_more=has_more, next_cursor=next_cursor,
        )


@router.get("/library/stats", response_model=LibraryStats)
async def library_stats() -> LibraryStats:
    """Whole-library aggregates for the Stats tab. One round-trip; no
    dependence on what the Library tab has loaded into memory.
    """
    async with session_scope() as s:
        totals = await s.execute(
            text(
                """
                SELECT
                  COUNT(*)::bigint                              AS total_tracks,
                  COALESCE(SUM(duration_sec), 0)::bigint        AS total_duration_sec,
                  COUNT(*) FILTER (WHERE enriched_at IS NOT NULL)::bigint AS enriched_count
                FROM library_tracks
                """
            )
        )
        row = totals.one()

        by_via_rows = await s.execute(
            text(
                """
                SELECT COALESCE(added_via, 'unknown') AS via, COUNT(*)::bigint
                FROM library_tracks
                GROUP BY 1
                """
            )
        )
        by_added_via = {str(r[0]): int(r[1]) for r in by_via_rows.all()}

        # Open-enum source buckets (design §6.4): whatever provider
        # plugins stamp into library_tracks.source shows up here
        # automatically — this also feeds the Library tab's source
        # filter options, so the dropdown is data-driven.
        by_source_rows = await s.execute(
            text(
                """
                SELECT COALESCE(source, 'manual') AS src, COUNT(*)::bigint
                FROM library_tracks
                GROUP BY 1
                """
            )
        )
        by_source = {str(r[0]): int(r[1]) for r in by_source_rows.all()}

    return LibraryStats(
        total_tracks=int(row[0]),
        total_duration_sec=int(row[1]),
        by_added_via=by_added_via,
        by_source=by_source,
        enriched_count=int(row[2]),
    )


#: The outcomes song recognition itself sets (a sweep's answer), as opposed
#: to a person's (``manual``, ``reviewed``): the last of these is its last run.
_SWEEP_OUTCOMES = ("matched", "no_match", "disagreed", "missing_file")


@router.get("/library/matching")
async def library_matching() -> dict[str, Any]:
    """What smart matching (song recognition, the library enricher) is
    doing, for the Music page's "Smart matching" tab: whether it is
    switched on (``library_enricher_enabled``) and allowed online, and
    counts only: songs matched, disagreed, not recognized, named by hand,
    still waiting, waiting in Needs review, and when it last answered for
    a song. Open like ``/library/stats`` (no names, no person): the tab
    shows this summary to everyone and its actions to an admin only."""
    from domovoi import egress
    from domovoi.config import settings as core_settings

    async with session_scope() as s:
        row = (await s.execute(text(
            """
            SELECT
              COUNT(*)::bigint,
              COUNT(*) FILTER (WHERE enrich_outcome = 'matched')::bigint,
              COUNT(*) FILTER (WHERE enrich_outcome = 'disagreed')::bigint,
              COUNT(*) FILTER (WHERE enrich_outcome = 'no_match')::bigint,
              COUNT(*) FILTER (WHERE enrich_outcome IN ('manual', 'reviewed'))::bigint,
              COUNT(*) FILTER (WHERE enriched_at IS NULL)::bigint,
              MAX(enriched_at) FILTER (WHERE enrich_outcome = ANY(:sweep))
            FROM library_tracks
            """
        ), {"sweep": list(_SWEEP_OUTCOMES)})).one()
        review = (await s.execute(text(
            "SELECT COUNT(*)::bigint FROM library_match_candidates c "
            "JOIN library_tracks t ON t.id = c.track_id WHERE c.decided IS NULL"
        ))).scalar_one()
    try:
        online_ok = egress.stated_policy() != "never"
    except Exception:  # noqa: BLE001 — can't tell: say nothing is paused
        online_ok = True
    return {
        "enabled": bool(core_settings.library_enricher_enabled),
        "internet_allowed": online_ok,
        "total": int(row[0]),
        "matched": int(row[1]),
        "disagreed": int(row[2]),
        "no_match": int(row[3]),
        "by_hand": int(row[4]),
        "waiting": int(row[5]),
        "needs_review": int(review),
        "last_run_at": row[6].isoformat() if row[6] is not None else None,
    }


# Declared before /library/{track_id}, which would otherwise catch it:
# GET /library/tag-changes answered 422 ("tag-changes" is not an int, MUS-21).
# Every GET /library/<word> route belongs above that one.
@router.get("/library/tag-changes", dependencies=SECURITY_READ)
async def tag_changes(request: Request, limit: int = Query(50, ge=1, le=500)):
    """The most recent batches of song-recognition name changes, for the
    undo. Security read at both hops."""
    status, payload = await get_admin(
        f"/v1/admin/library/tag-changes?limit={int(limit)}", headers=auth_forward_headers(request)
    )
    return bridge_response(status, payload)


@router.get("/library/{track_id}", response_model=Track)
async def get_track(track_id: int) -> Track:
    async with session_scope() as s:
        row = await s.execute(
            text(f"SELECT {_TRACK_COLUMNS} FROM library_tracks WHERE id = :id"),
            {"id": track_id},
        )
        result = row.first()
    if result is None:
        raise HTTPException(status_code=404, detail=f"track {track_id} not found")
    return _row_to_track(result)


_TRACK_METADATA_FIELDS = ("title", "artist", "album")


@router.patch("/library/{track_id}", response_model=Track, dependencies=DEVICE)
async def patch_track(track_id: int, payload: TrackPatch) -> Track:
    """Partial update of a library_tracks row: ``favorited`` and, from
    the track drawer's edit mode (F-024), title / artist / album. Column
    names come from the schema's fields only, values are bound. A
    metadata edit stamps ``enriched_at`` so the enricher (unenriched
    rows only) leaves the hand correction alone, and records the
    outcome ``manual`` (V020) so the enricher's one-off recovery of
    rows stamped without an answer never requeues it either."""
    updates = payload.model_dump(exclude_unset=True)
    if not updates:
        raise HTTPException(status_code=400, detail="no fields provided")
    set_fragments = [f"{k} = :{k}" for k in updates]
    if any(k in updates for k in _TRACK_METADATA_FIELDS):
        set_fragments.append("enriched_at = NOW()")
        set_fragments.append("enrich_outcome = 'manual'")
    params: dict[str, Any] = {"id": track_id, **updates}
    favorited_changed = "favorited" in updates
    async with session_scope() as s:
        row = await s.execute(
            text(
                f"""
                UPDATE library_tracks
                SET {', '.join(set_fragments)}
                WHERE id = :id
                RETURNING {_TRACK_COLUMNS}
                """
            ),
            params,
        )
        result = row.first()
        if result is not None and favorited_changed:
            # The Favorites virtual playlist's track_count is derived
            # from this flag, so any flip needs to wake the
            # dashboard's LISTEN task — same pattern the other
            # NOTIFY-coupled CRUD endpoints use.
            await s.execute(
                text("SELECT pg_notify('playlists_changed', 'favorited')")
            )
    if result is None:
        raise HTTPException(status_code=404, detail=f"track {track_id} not found")
    return _row_to_track(result)


@router.get("/library/{track_id}/playlists", response_model=list[Playlist])
async def list_track_playlists(track_id: int) -> list[Playlist]:
    """Which playlists is this track in? Powers the library row's
    ``+`` drawer — it needs to render a ``✓ in`` badge per
    membership and let the user toggle. Includes the virtual
    Favorites playlist when ``library_tracks.favorited`` is true."""
    async with session_scope() as s:
        track_row = await s.execute(
            text(
                "SELECT favorited FROM library_tracks WHERE id = :id"
            ),
            {"id": track_id},
        )
        track = track_row.first()
        if track is None:
            raise HTTPException(
                status_code=404, detail=f"track {track_id} not found"
            )
        is_favorited = bool(track[0])
        rows = await s.execute(
            text(
                """
                SELECT p.id, p.name, p.created_at,
                       (SELECT COUNT(*) FROM playlist_tracks
                        WHERE playlist_id = p.id)::bigint
                FROM playlist_tracks pt
                JOIN playlists p ON p.id = pt.playlist_id
                WHERE pt.track_id = :id
                ORDER BY LOWER(p.name) ASC
                """
            ),
            {"id": track_id},
        )
    out: list[Playlist] = []
    if is_favorited:
        fav_count = 0
        async with session_scope() as s:
            fav_count = (
                await s.execute(
                    text("SELECT COUNT(*) FROM library_tracks WHERE favorited")
                )
            ).scalar_one()
        out.append(
            Playlist(
                id=0,
                name="Favorites",
                track_count=int(fav_count),
                created_at=None,
                is_virtual=True,
            )
        )
    for r in rows.all():
        out.append(
            Playlist(
                id=int(r[0]),
                name=r[1],
                created_at=r[2],
                track_count=int(r[3]),
                is_virtual=False,
            )
        )
    return out


@router.delete(
    "/library/{track_id}", status_code=204,
    # Admin tier: this is the one verb that can take a file off the
    # disk (?also_file=true), and the row with it.
    dependencies=[Depends(require_admin_mutation)],
)
async def delete_track(
    track_id: int,
    request: Request,
    also_file: bool = Query(
        default=False,
        description=(
            "If true, delete the audio file from disk before removing "
            "the library_tracks row. The file_path is validated to be "
            "inside MUSIC_DIR so a malformed row can't cause the "
            "endpoint to unlink an arbitrary file outside the music "
            "directory. Defaults to false (metadata-only delete) — but "
            "note that the next library indexer sweep will then "
            "resurrect the row from the orphan file."
        ),
    ),
) -> None:
    """Remove a library track. By default the disk file is left in
    place; pass ``?also_file=true`` to also unlink it.

    Order matters when ``also_file=true``: file first, then row. If
    the unlink fails (permission denied, file locked by an active
    MPD playback, etc.) we propagate the error and leave the row
    intact so the user can retry. If the unlink succeeds but the
    row delete somehow fails, the next indexer sweep won't resurrect
    the row (the file is gone), so we're still consistent.

    Returns 404 if no row matches. With ``also_file=true``, the
    file-not-found case is treated as success (the user wanted it
    gone; it already is) — just a debug log.

    Then the song leaves every room's player (S2-18, the owner's rule):
    a room playing it goes on to the next song in its queue, or stops when
    nothing comes after it (the core's ``/v1/admin/music/tracks-removed``,
    best-effort: the delete stands either way). The dashboard's own player
    drops it on the library change this makes.
    """
    import os
    from pathlib import Path

    from domovoi.config import settings as core_settings

    removed_path: str | None = None
    async with session_scope() as s:
        if not also_file:
            row = (await s.execute(
                text("SELECT file_path FROM library_tracks WHERE id = :id"), {"id": track_id},
            )).first()
            removed_path = row[0] if row is not None else None
        if also_file:
            row = await s.execute(
                text(
                    "SELECT file_path FROM library_tracks WHERE id = :id"
                ),
                {"id": track_id},
            )
            existing = row.first()
            if existing is None:
                raise HTTPException(
                    status_code=404, detail=f"track {track_id} not found"
                )
            file_path_str = existing[0]
            removed_path = file_path_str
            music_dir = Path(core_settings.music_dir).expanduser().resolve(strict=False)
            target = Path(file_path_str).resolve(strict=False)
            try:
                target.relative_to(music_dir)
            except ValueError:
                # Path doesn't sit inside MUSIC_DIR — refuse. Protects
                # against a corrupted row pointing somewhere wild
                # (e.g. an old import from a previous music_dir) from
                # turning this endpoint into an "unlink anything"
                # primitive.
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"refusing to delete {file_path_str!r}: not "
                        f"inside MUSIC_DIR ({core_settings.music_dir!r}). "
                        "Delete the file by hand and re-run rescan."
                    ),
                )
            try:
                os.remove(target)
                log.info("deleted file on disk: %s", target)
            except FileNotFoundError:
                log.warning(
                    "track %s file already missing on disk: %s",
                    track_id, target,
                )
            except OSError as e:
                raise HTTPException(
                    status_code=500,
                    detail=os_error_detail("couldn't delete the song's file", e),
                ) from e

        result = await s.execute(
            text("DELETE FROM library_tracks WHERE id = :id"), {"id": track_id}
        )
        if (result.rowcount or 0) > 0:
            # The Library tab and every open player hear of it at once.
            await s.execute(text("SELECT pg_notify('library_changed', 'deleted')"))
    if (result.rowcount or 0) == 0:
        raise HTTPException(status_code=404, detail=f"track {track_id} not found")
    if removed_path:
        await tell_rooms_tracks_removed(request, [removed_path])


async def tell_rooms_tracks_removed(request: Request, file_paths: list[str]) -> None:
    """Ask the core to take these library files out of every room's player
    (``/v1/admin/music/tracks-removed``). Never raises: the delete already
    happened, and a room's player that can't be reached plays on until its
    song ends."""
    try:
        status, payload = await post_admin(
            "/v1/admin/music/tracks-removed",
            {"file_paths": [p for p in file_paths if p][:200]},
            headers=auth_forward_headers(request),
        )
        if status >= 400:
            log.warning("tracks removed: the core answered %s: %s", status, payload)
    except Exception as e:  # noqa: BLE001
        log.warning("tracks removed: the core wasn't told: %s", e)


# ─── Upload ────────────────────────────────────────────────────────────────
# Drop audio files into the library straight from the browser. Files land
# in MUSIC_DIR/uploads/; the post-write index (in-process, scoped to the
# files just written) puts them in library_tracks, and a device-tier hop
# tells each room's MPD to rescan so they're immediately playable. Mirrors
# the established file-upload pattern in web/backend/api/voices.py
# (UploadFile → write to a dir the Domovoi server owns → ping it).


# Audio extensions accepted for upload. Mirrors
# domovoi/workers/library_indexer.py:_AUDIO_EXTENSIONS — the formats
# domovoi.media_tags reads and the indexer will pick up. Kept as a local copy
# so the web process doesn't import the indexer's worker chain (MPD /
# MusicBrainz clients) just for a constant; if you add a format in the
# indexer, add it here too.
_UPLOAD_AUDIO_EXTENSIONS = frozenset({
    ".mp3", ".m4a", ".mp4", ".flac", ".ogg", ".oga",
    ".opus", ".wav", ".wma", ".aac", ".alac",
})

# Subdirectory under MUSIC_DIR where uploads land — keeps browser-pushed
# files visually separate from provider plugins' per-source folders. The indexer
# rglob's the whole tree, so a subdir is indexed all the same.
_UPLOAD_SUBDIR = "uploads"

# Sanity cap on a single zip's member count, so a zip-bomb-ish archive
# can't fan out into an unbounded extract loop.
_MAX_ZIP_MEMBERS = 5000

# Decompressed-size caps, checked against each member's DECLARED size
# (``ZipInfo.file_size``, from the central directory) BEFORE anything is
# inflated. The declared size bounds what zipfile RETURNS, not what it holds
# meanwhile, so members are read through ``safe.read_member`` (Stored and
# Deflate only, a piece at a time).
# 1 GiB per member covers any real audio file (an hour of 96 kHz/24-bit
# WAV is ~1 GB); 4 GiB per archive covers a boxed set. An archive over
# either cap is refused whole with 413 before a single byte is inflated.
_MAX_ZIP_MEMBER_BYTES = 1 * 1024 ** 3
_MAX_ZIP_TOTAL_BYTES = 4 * 1024 ** 3


class LibraryUploadResult(BaseModel):
    saved: int
    files: list[str]            # basenames actually written, in upload order
    skipped: list[str]          # "<name>: <reason>" for anything not saved
    reindex_triggered: bool     # False when the post-write index could not run


def _check_zip_budget(fname: str, members: list[zipfile.ZipInfo]) -> None:
    """Refuse an archive whose declared decompressed sizes exceed the caps.

    Raises ``HTTPException(413)`` naming the archive and the offending
    member (or the total). Called before any member is read, so an
    oversized archive costs the upload bytes and nothing more.
    """
    if len(members) > _MAX_ZIP_MEMBERS:
        raise HTTPException(
            status_code=413,
            detail=(
                f"{fname}: {len(members)} files exceeds the "
                f"{_MAX_ZIP_MEMBERS}-file cap"
            ),
        )
    total = 0
    for m in members:
        if m.file_size > _MAX_ZIP_MEMBER_BYTES:
            raise HTTPException(
                status_code=413,
                detail=(
                    f"{fname}: member {_safe_basename(m.filename) or m.filename} "
                    f"declares {m.file_size} bytes, over the "
                    f"{_MAX_ZIP_MEMBER_BYTES}-byte per-file cap"
                ),
            )
        total += m.file_size
        if total > _MAX_ZIP_TOTAL_BYTES:
            raise HTTPException(
                status_code=413,
                detail=(
                    f"{fname}: archive declares more than "
                    f"{_MAX_ZIP_TOTAL_BYTES} bytes decompressed, over the cap"
                ),
            )


def _safe_basename(name: str) -> str:
    """Collapse an upload/zip-member name to a bare filename. Strips any
    directory components (defangs zip-slip / ``../`` traversal) across
    both path separators so a crafted archive can't write outside the
    upload dir."""
    return os.path.basename(name.replace("\\", "/")).strip()


def _unique_path(dirpath: Path, name: str) -> Path:
    """A non-colliding path inside ``dirpath`` for ``name`` — appends
    `` (1)``, `` (2)`` … to the stem if the target already exists, so a
    second upload of "song.mp3" doesn't clobber the first."""
    target = dirpath / name
    if not target.exists():
        return target
    stem, suffix = target.stem, target.suffix
    i = 1
    while True:
        cand = dirpath / f"{stem} ({i}){suffix}"
        if not cand.exists():
            return cand
        i += 1


@router.post(
    "/library/upload", response_model=LibraryUploadResult, dependencies=DEVICE
)
async def upload_to_library(
    request: Request,
    files: list[UploadFile] = File(...),
    device_id: Annotated[str | None, Form(max_length=64)] = None,
) -> LibraryUploadResult:
    """Upload audio into the library from the browser.

    Accepts one or more audio files directly, and/or ``.zip`` archives
    (each unpacked, with audio members extracted and non-audio members
    — cover art, ``.txt`` — ignored). Everything lands in
    ``MUSIC_DIR/uploads/``; the files just written are then indexed into
    ``library_tracks`` in-process and each room's MPD is asked to rescan,
    so the tracks are listed and playable right away. Neither step is the
    admin-gated library-wide sweep — see the comment at the call site.

    Supported extensions: mp3, m4a, mp4, flac, ogg, oga, opus, wav,
    wma, aac, alac. Standalone files of any other type are reported in
    ``skipped``; if nothing supported is found, returns 400.

    If the index cannot run the files are still saved
    (``reindex_triggered=false``) and get picked up by the indexer on
    its next startup sweep.

    A third door into a library (WEB-12): the Files write block ("block a
    device from uploading, moving or importing anywhere") applies here
    too, before anything is written. The caller is identified as the
    Files and Documents doors identify it — an optional ``device_id``
    form field, ``X-Device-Id``, ``?device_id=`` or the registration
    cookie every browser carries — and a blocked device gets ``403``.
    """
    from domovoi.config import settings as core_settings
    # Inside the call: ``files`` imports this module at import time.
    from web.backend.api import files as files_api

    await files_api.assert_caller_may_write(request, device_id)

    music_dir = Path(core_settings.music_dir).expanduser()
    dest = music_dir / _UPLOAD_SUBDIR
    try:
        dest.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise HTTPException(
            status_code=500, detail=os_error_detail("couldn't make the upload folder", e)
        ) from e

    saved: list[str] = []
    saved_paths: list[Path] = []
    skipped: list[str] = []

    def _write_audio(raw_name: str, data: bytes) -> None:
        base = _safe_basename(raw_name)
        if not base:
            skipped.append(f"{raw_name!r}: bad filename")
            return
        # Judged as it will be STORED, like every Files and Documents write
        # (WEB-17): on NTFS "song:x.mp3" is an alternate data stream hanging
        # off a file "song" — invisible to every listing, zip and the
        # indexer's walk, yet indexed and served by its stored path — and a
        # trailing dot or space is trimmed into a different name. A control
        # character is refused on every platform.
        reason = unstorable_reason(base)
        if reason is not None:
            skipped.append(f"{base!r}: {reason}")
            return
        if is_sensitive_name(base):
            skipped.append(f"{base}: that name is reserved")
            return
        if Path(base).suffix.lower() not in _UPLOAD_AUDIO_EXTENSIONS:
            skipped.append(f"{base}: unsupported type")
            return
        if not data:
            skipped.append(f"{base}: empty file")
            return
        path = _unique_path(dest, base)
        try:
            path.write_bytes(data)
        except OSError as e:
            skipped.append(f"{base}: write failed ({e})")
            return
        saved.append(path.name)
        saved_paths.append(path)

    for up in files:
        raw = await up.read()
        fname = up.filename or "upload"
        if fname.lower().endswith(".zip"):
            try:
                archive = zipfile.ZipFile(io.BytesIO(raw))
            except zipfile.BadZipFile:
                skipped.append(f"{fname}: not a valid zip")
                continue
            members = [m for m in archive.infolist() if not m.is_dir()]
            # Member count + declared decompressed sizes, before any read.
            _check_zip_budget(fname, members)
            for m in members:
                # Silently skip non-audio zip members (album art, .nfo,
                # .txt) — they're expected clutter in music archives, not
                # something worth a per-file "skipped" line.
                if Path(_safe_basename(m.filename)).suffix.lower() not in _UPLOAD_AUDIO_EXTENSIONS:
                    continue
                try:
                    # In pieces, never ``archive.read``: that inflates the
                    # whole part before trimming it to its declared size.
                    _write_audio(m.filename, safe.read_member(archive, m, _MAX_ZIP_MEMBER_BYTES))
                except Exception as e:  # noqa: BLE001 — one bad member ≠ fail the batch
                    skipped.append(f"{_safe_basename(m.filename)}: {e}")
        else:
            _write_audio(fname, raw)

    if not saved:
        detail = "no supported audio files in upload"
        if skipped:
            detail += "; " + "; ".join(skipped[:10])
        raise HTTPException(status_code=400, detail=detail)

    # Index the new files into library_tracks, then tell each room's MPD
    # to rescan so they're playable.
    #
    # NOT the core's /v1/admin/library/reindex (F-A017). Upload is on the
    # device tier — a phone does it without the admin password — but that
    # sweep moved to the ADMIN tier in CORE-4, so the hop answered 401 and
    # every device-tier upload indexed nothing while still reporting
    # success. The gate is right and stays: a library-wide sweep is an
    # admin job, and the "Rescan library" button below still proxies it.
    # This post-write index is a different operation — implicit, and
    # bounded by the handful of files THIS request just wrote — so it runs
    # in-process against the same indexer, which is also what
    # ``files.py``'s audiobook branch already does.
    reindex_triggered = False
    try:
        from domovoi.workers.library_indexer import index_paths

        counts = await index_paths(saved_paths)
        reindex_triggered = True
        log.info(
            "library upload: indexed %d of %d saved file(s) (%d already known)",
            counts["inserted"], len(saved), counts["skipped"],
        )
    except Exception as e:  # noqa: BLE001 — the files are saved either way
        log.warning(
            "library upload: saved %d file(s) but indexing them failed (%s); "
            "they will be picked up by the server's next startup sweep",
            len(saved), e,
        )

    # The MPD half. Each room's daemon has its own tag DB and lives behind
    # the core process, so this one stays a hop — on the device tier, and
    # carrying no library sweep. Best-effort: a failure costs playability
    # until the next rescan, not the index the caller just earned.
    mpd_status, _ = await post_admin(
        "/v1/admin/music/mpd-rescan", headers=auth_forward_headers(request)
    )
    if mpd_status != 200:
        log.warning(
            "library upload: MPD rescan trigger failed (domovoi status=%s); "
            "the tracks are indexed but may not be playable until a rescan",
            mpd_status,
        )

    return LibraryUploadResult(
        saved=len(saved),
        files=saved,
        skipped=skipped,
        reindex_triggered=reindex_triggered,
    )


# ─── Acquisition cancel ────────────────────────────────────────────────────
# The generic queue readout is GET /api/acquisitions (its own module);
# cancel lives here with the other music mutations because the Jobs
# readout on the Music page owns the affordance.


@router.delete(
    "/acquisitions/{acq_id}", status_code=204, dependencies=DEVICE
)
async def cancel_acquisition(acq_id: int) -> None:
    """Cancel a queued or claimed media acquisition (design §4.8).

    Pending/claimed → status='cancelled'. A fulfiller mid-claim checks
    the row's status between steps and bails; a flip during an in-flight
    fetch can't abort the subprocess, but the row won't transition to
    'done' afterwards. Finished rows → 409.
    """
    async with session_scope() as s:
        existing = await s.execute(
            text("SELECT status FROM media_acquisitions WHERE id = :id"),
            {"id": acq_id},
        )
        row = existing.first()
        if row is None:
            raise HTTPException(
                status_code=404, detail=f"acquisition {acq_id} not found"
            )
        if row[0] not in ("pending", "claimed"):
            raise HTTPException(
                status_code=409,
                detail=f"acquisition {acq_id} already {row[0]}; nothing to cancel",
            )
        await s.execute(
            text(
                """
                UPDATE media_acquisitions
                SET status = 'cancelled',
                    completed_at = NOW(),
                    error = COALESCE(error || ' / ', '') || 'cancelled via web'
                WHERE id = :id
                """
            ),
            {"id": acq_id},
        )
        # Wake the LISTEN task on the dashboard's realtime loop —
        # cancel-via-UI is the one mutation site where the user is
        # *watching* the row update, so sub-second feedback matters.
        await s.execute(
            text("SELECT pg_notify('acquisitions_changed', 'cancelled')")
        )


# ─── Now playing ───────────────────────────────────────────────────────────


# Who may read WHOSE device queued what each room plays (``added_by``, a
# registered device's name — "Alex's Pixel"): the tiers ``/ws/state``
# admits — the household token, an admin Bearer or cookie session, the
# pre-setup grace. The rest of the now-playing card stays open (the kiosk
# display reads it unpaired); for anyone else ``added_by`` is null, the
# same answer a song queued from outside Domovoi gets (REV-11, rule M1's
# pattern for a reminder's words).
_READS_QUEUE_PROVENANCE = ("ok", "admin", "pre-setup", "cookie-only")


@router.get("/now-playing", response_model=list[NowPlaying])
async def now_playing(request: Request) -> list[NowPlaying]:
    """Per-room playback state.

    Reads the mpd_rooms table for control-port assignments, then opens
    a one-shot connection to each MPD daemon for ``status`` +
    ``currentsong``. Rooms that aren't reachable (container down, port
    blocked) surface as state ``"stop"`` with no song — same as a real
    idle MPD.

    Open, but ``added_by`` (the device that queued the song) is named only
    to a caller holding a household credential
    (``_READS_QUEUE_PROVENANCE``). The caller is classified only when an
    answer names a device, so the 1.5 s poll of a room nobody queued into
    charges no token backoff and costs no extra query.
    """
    rooms = await _list_provisioned_rooms()
    cards = [await _now_playing_for(r) for r in rooms]
    await _attach_queue_provenance(cards)
    # The phones listening along are named the same way (1.5.0): to the
    # household, never to the open kiosk read.
    names_devices = any(
        c.added_by is not None or c.listeners or (c.group is not None and c.group.listeners)
        for c in cards
    )
    if names_devices:
        if await check_device_request(request) not in _READS_QUEUE_PROVENANCE:
            for card in cards:
                card.added_by = None
                card.listeners = []
                if card.group is not None:
                    card.group.listeners = []
    return cards


async def _attach_queue_provenance(cards: list[NowPlaying]) -> None:
    """Fill ``added_by`` for whatever each room is playing — the "added by
    <device>" tag on the now-playing card.

    ONE query for every room rather than one per room: this endpoint is on
    the dashboard's 1.5 s poll loop, and a per-room round trip here is how
    a cheap readout turns into a query flood. Silently leaves ``added_by``
    null on any failure; it's a nicety, never a reason to fail the readout.
    """
    # A room in a group plays its host's queue: who added a song is kept
    # under the host (V060).
    def _queue_room(c: NowPlaying) -> str:
        return c.group.host_room if c.group is not None else c.room_id

    wanted = {(_queue_room(c), c.song_id) for c in cards if c.song_id is not None}
    if not wanted:
        return
    rooms = sorted({room for room, _ in wanted})
    try:
        async with session_scope() as s:
            # Filter by ROOM in SQL (the proven ``= ANY(:list)`` binding) and
            # match the songid in Python. A composite-tuple IN would save a few
            # rows, but each room's provenance is bounded by its own queue and
            # there are a handful of rooms — not worth a clever array join on
            # the dashboard's 1.5 s poll path.
            result = await s.execute(
                text(
                    """
                    SELECT q.room_id, q.song_id,
                           COALESCE(d.name, q.device_name)
                    FROM room_queue_items q
                    LEFT JOIN devices d ON d.device_id = q.device_id
                    WHERE q.room_id = ANY(:rooms)
                    """
                ),
                {"rooms": rooms},
            )
            by_key = {
                (r[0], int(r[1])): r[2]
                for r in result.all()
                if (r[0], int(r[1])) in wanted
            }
    except Exception as e:  # noqa: BLE001 — decoration only
        log.debug("now-playing provenance lookup failed: %s", e)
        return
    for card in cards:
        if card.song_id is not None:
            card.added_by = by_key.get((_queue_room(card), card.song_id))


@router.post(
    "/now-playing/{room_id}/favorite",
    response_model=FavoriteNowPlayingResult,
    dependencies=DEVICE,
)
async def favorite_now_playing(
    room_id: str, request: Request
) -> FavoriteNowPlayingResult:
    """Favorite whatever is currently playing in ``room_id``.

    Behavior depends on what the room's MPD currentsong looks like:

    * Local file (``file`` doesn't start with ``http``) → match against
      ``library_tracks.file_path`` by trailing-suffix (MPD stores
      relative paths, ``library_tracks`` stores host absolute paths)
      and flip ``favorited = TRUE`` on the matched row.
    * External stream (HTTP file) → enqueue a *generic* media
      acquisition by ``title artist`` query (design §4.8) so the track
      lands in the library. The core's dedup layers short-circuit if
      the user already has it (returns ``already_favorited=true``);
      with no fulfiller plugin installed the row waits ``pending`` and
      the graceful-absence copy comes back as the toast message.
      (Provider-owned streams — e.g. radio stations — offer their own
      richer favorite affordances on their plugin pages; this endpoint
      stays provider-agnostic.)

    Returns the resulting ``FavoriteNowPlayingResult`` describing what
    happened so the dashboard can render an appropriate toast.
    """
    rooms = await _list_provisioned_rooms()
    room = next((r for r in rooms if r[0] == room_id), None)
    if room is None:
        raise HTTPException(status_code=404, detail=f"room {room_id!r} not provisioned")

    np = await _now_playing_for(room)
    if np.song is None or np.state == "stop":
        raise HTTPException(
            status_code=400,
            detail=f"nothing is playing in {room_id!r}",
        )

    song_file = np.song.file or ""
    title = (np.song.title or "").strip()
    artist = (np.song.artist or "").strip()

    if not song_file.startswith("http"):
        return await _favorite_library_track(song_file, title, artist)

    return await _favorite_external_stream(title, artist, room_id, request)


# ─── Action endpoints (proxied to domovoi admin) ──────────────────────
# Music actions need the Domovoi server's per-room MPD client cache and
# session context (smart-skip queue, provider session keys, etc.) — the
# web backend can't reproduce those from a sibling process. Each route
# here POSTs to the matching ``/v1/admin/*`` on the Domovoi server and
# pipes status + body back. 502 when the Domovoi server can't be reached.


async def _assert_may_replace_queue(
    request: Request, body_device_id: str | None, room_id: str
) -> None:
    """``403`` when the calling device is blocked from this room's queue
    (WEB-11).

    ``/play``, ``/play-track``, ``/play-tracks`` and ``/play-playlist`` do
    not edit a room's queue, they REPLACE it — so a device an admin took
    queue editing away from used to "cast" past the block the
    ``/queue/{room}/add`` route enforced. The same check now runs here,
    with the caller identified as the Files and Documents doors identify
    it (the body's ``device_id``, ``X-Device-Id``, ``?device_id=``, the
    registration cookie). A caller that names itself nowhere is not
    identified and so not blocked; the queue routes, which REQUIRE the
    id, are the stricter door, and the block was always household policy
    rather than a boundary (``music_queue``'s docstring).

    The transport verbs — pause, resume, stop, skip, previous — are not
    checked: they move the playhead through what is queued, they are the
    kiosk's buttons, and a block on them would hold only for a caller that
    volunteered its own id.
    """
    # Inside the call: ``files`` imports this module at import time.
    from web.backend.api import files as files_api
    from web.backend.api import music_queue

    caller = files_api.caller_device_id(request, body_device_id)
    if caller:
        await music_queue._assert_can_edit(caller, room_id)


async def _note_room_start(
    status: int, request: Request, body_device_id: str | None, room_id: str
) -> None:
    """After a play that REPLACED the room's queue went through: the
    room's music is the calling device's person's now, for the listening
    history (web/backend/api/music_listens.py). Nothing on a refusal."""
    if 200 <= status < 300:
        from web.backend.api.music_listens import note_room_start

        await note_room_start(request, body_device_id, room_id)


async def _room_up_next_fields(request: Request, body: Any) -> dict[str, Any]:
    """What a play that replaces a room's queue tells the core about the
    room's Up next (phase P4): whose taste the mix follows (worked out here,
    where the calling device is known; a person nobody has is a 422), the
    list, autoplay. Only what differs from the core's defaults is sent."""
    from web.backend.api.up_next import room_listener_for

    if not body.up_next:
        return {"up_next": False}
    out: dict[str, Any] = {}
    person = await room_listener_for(request, device_id=body.device_id,
                                     listener_person_id=body.listener_person_id,
                                     as_household=body.as_household)
    if person is not None:
        out["person_id"] = person
    context = getattr(body, "context", None)  # play-playlist: the core names the list
    if context is not None:
        out["context"] = context.model_dump(exclude_none=True)
    if body.autoplay is not None:
        out["autoplay"] = body.autoplay
    return out


async def _callers_session(request: Request, session_id: str) -> bool:
    """Is ``session_id`` an active Up next session of the device asking?
    A cast hands the caster's own session to the room, never another
    device's (403). An unknown or ended one is just not carried (False)."""
    from domovoi.up_next import store as up_next_store
    from web.backend.api import up_next as up_next_api

    async with session_scope() as s:
        st = await up_next_store.get(s, session_id)
    if st is None or st.ended_at is not None or st.sess.target_kind != "device":
        return False
    up_next_api._check_caller(request, st.sess.target_id)
    return True


@router.post("/play", dependencies=DEVICE)
async def play(body: PlayRequest, request: Request):
    await _assert_may_replace_queue(request, body.device_id, body.room_id)
    status, payload = await post_admin(
        "/v1/admin/music/play",
        {"room_id": body.room_id, "query": body.query},
        headers=auth_forward_headers(request),
    )
    await _note_room_start(status, request, body.device_id, body.room_id)
    return bridge_response(status, payload)


@router.post("/play-playlist", dependencies=DEVICE)
async def play_playlist(body: PlayPlaylistRequest, request: Request):
    """Play a playlist (real or the Favorites virtual one) in a room.
    Proxies to the Domovoi server's ``/v1/admin/music/play-playlist``,
    which loads the WHOLE playlist into the room's queue (in order or
    shuffled) and arms the room's Up next with the playlist as its
    source. The answer adds ``total`` / ``queued`` / ``skipped`` /
    ``loading`` / ``up_next`` to the fields it always had."""
    await _assert_may_replace_queue(request, body.device_id, body.room_id)
    payload_out: dict[str, Any] = {
        "room_id": body.room_id,
        "playlist_id": body.playlist_id,
        "shuffle": body.shuffle,
    }
    payload_out.update(await _room_up_next_fields(request, body))
    status, payload = await post_admin(
        "/v1/admin/music/play-playlist",
        payload_out,
        headers=auth_forward_headers(request),
    )
    await _note_room_start(status, request, body.device_id, body.room_id)
    return bridge_response(status, payload)


@router.post("/add-by-query", dependencies=DEVICE)
async def add_by_query(body: AddByQueryRequest, request: Request):
    """Queue a generic media acquisition by free-text query (design
    §4.8). Proxies the core's ``/v1/admin/music/add-by-query`` — an
    open daily action (§7.3). Exists even with no provider installed:
    the row waits ``pending`` and the response carries the graceful-
    absence copy; installing a fulfiller later drains the backlog."""
    status, payload = await post_admin(
        "/v1/admin/music/add-by-query",
        {
            "room_id": body.room_id,
            "query": body.query,
            "artist": body.artist,
            "attach_to_playlist_id": body.attach_to_playlist_id,
        },
        headers=auth_forward_headers(request),
    )
    return bridge_response(status, payload)


@router.post("/add-by-url")
async def add_by_url(body: AddByUrlRequest, request: Request):
    """Queue a media acquisition for an EXACT external URL. Proxies the
    core's ``/v1/admin/music/add-by-url``. Backs the Recently-played
    drawer's "+ add" button when a play carries a stored URL — precise
    where the now-playing heart re-searches by title.

    §7.3 outbound-fetch tier: the CORE endpoint decides (admin session
    OR fulfiller url_matcher allowlist + per-source rate limit), so the
    caller's credentials and real source address are forwarded and its
    verdict passes back through verbatim."""
    status, payload = await post_admin(
        "/v1/admin/music/add-by-url",
        {
            "room_id": body.room_id,
            "url": body.url,
            "title": body.title,
            "dedup_key": body.dedup_key,
            "attach_to_playlist_id": body.attach_to_playlist_id,
        },
        headers=auth_forward_headers(request),
    )
    return bridge_response(status, payload)


@router.post("/play-track", dependencies=DEVICE)
async def play_track(body: PlayTrackRequest, request: Request):
    """Direct play of a library track by id. Proxies to the
    Domovoi server's ``/v1/admin/music/play-track``, which hands the
    file straight to MPD without going through the router — so a UI
    click doesn't write to ``conversation_log`` and never falls
    through to an external streaming provider the way the fuzzy
    ``/play`` text-query path can.

    The song starts the room's Up next (phase P4): ``list`` mode when
    ``context`` names the list it was clicked in, else ``library``; the
    mix follows the listener this phone or browser sends, else its claimed
    person (not on a shared screen), else the household. ``up_next:
    false`` plays the song alone."""
    await _assert_may_replace_queue(request, body.device_id, body.room_id)
    out: dict[str, Any] = {"room_id": body.room_id, "track_id": body.track_id}
    out.update(await _room_up_next_fields(request, body))
    status, payload = await post_admin(
        "/v1/admin/music/play-track",
        out,
        headers=auth_forward_headers(request),
    )
    await _note_room_start(status, request, body.device_id, body.room_id)
    return bridge_response(status, payload)


@router.post("/pause/{room_id}")
async def pause(room_id: str, request: Request):
    status, payload = await post_admin(
        f"/v1/admin/music/pause/{room_id}", headers=auth_forward_headers(request)
    )
    return bridge_response(status, payload)


@router.post("/resume/{room_id}")
async def resume(room_id: str, request: Request):
    status, payload = await post_admin(
        f"/v1/admin/music/resume/{room_id}", headers=auth_forward_headers(request)
    )
    return bridge_response(status, payload)


@router.post("/stop/{room_id}")
async def stop(
    room_id: str,
    request: Request,
    scope: Literal["group", "room"] | None = Query(
        None,
        description=(
            "`group` (the default): a room in a group stops the whole group; "
            "`room`: this room alone stops (it leaves the group)."
        ),
    ),
):
    """Stop a room's music. A room in a group stops its whole group unless
    ``scope=room`` (2026-11-15)."""
    path = f"/v1/admin/music/stop/{room_id}"
    if scope is not None:
        path += f"?scope={scope}"
    status, payload = await post_admin(path, headers=auth_forward_headers(request))
    return bridge_response(status, payload)


@router.post("/skip/{room_id}")
async def skip(room_id: str, request: Request):
    status, payload = await post_admin(
        f"/v1/admin/music/skip/{room_id}", headers=auth_forward_headers(request)
    )
    return bridge_response(status, payload)


@router.post("/previous/{room_id}", dependencies=GUEST_OR_DEVICE)
async def previous(room_id: str, request: Request):
    """Back one song in the room's queue (MPD's previous; on the queue's
    first song it starts that song again). The app's and the dashboard's
    previous while casting; before 2026-10-01 there was no such proxy, and
    the dashboard's previous posted skip — moving the room FORWARD.

    Device tier, not open like the four above: the kiosk has no previous
    button, so nothing unattended needs it (docs/SECURITY_PRIVACY.md). A
    guest (no credential) may go back on a PLAYING room unless an admin
    banned it (owner decision 2026-10-10): this hop passes the guest
    through, and the core decides — it alone can see whether the room is
    playing (domovoi/guest_queue.py)."""
    status, payload = await post_admin(
        f"/v1/admin/music/previous/{room_id}", headers=auth_forward_headers(request)
    )
    return bridge_response(status, payload)


@router.post("/library/reindex", dependencies=ADMIN)
async def reindex(request: Request):
    """Re-walk the music library. Admin tier at both hops — the core
    route this proxies to is admin-gated, so the web hop names the same
    tier rather than forwarding a refusal from one process later."""
    status, payload = await post_admin(
        "/v1/admin/library/reindex", headers=auth_forward_headers(request)
    )
    return bridge_response(status, payload)


@router.post("/library/enrich", dependencies=ADMIN)
async def enrich(request: Request):
    """Backfill library metadata from the tagging providers. Admin tier
    at both hops, like the reindex it follows."""
    status, payload = await post_admin(
        "/v1/admin/library/enrich", headers=auth_forward_headers(request)
    )
    return bridge_response(status, payload)


class EnrichRequeueWindow(BaseModel):
    """``since <= enriched_at < until``, ISO 8601 with a timezone (the
    core checks the order)."""

    model_config = ConfigDict(extra="forbid")
    since: AwareDatetime
    until: AwareDatetime


class EnrichRepairBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requeue_disagreed: EnrichRequeueWindow | None = None


@router.post("/library/enrich/repair", dependencies=ADMIN)
async def enrich_repair(request: Request, body: EnrichRepairBody | None = None):
    """Without a body: RETIRED (2026-11-28), the core answers ``410``
    pointing at ``/library/enrich/rematch`` (a dry run the owner approves).
    With ``requeue_disagreed: {since, until}``: put the tracks marked
    ``disagreed`` in that window back in the enrichment queue (the undo
    for a repair that marked tracks wrongly). Admin tier at both hops."""
    forward = body.model_dump(mode="json", exclude_none=True) if body is not None else None
    status, payload = await post_admin(
        "/v1/admin/library/enrich/repair", forward, headers=auth_forward_headers(request)
    )
    return bridge_response(status, payload)


class EnrichRematchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    apply: bool = False
    batch_id: UUID | None = None
    track_ids: list[int] | None = Field(default=None, min_length=1, max_length=20000)


#: The core answers a re-match or an undo within about 20 s (a job still
#: running then is "202, ask the status route"), so this hop waits a little
#: longer than that, never minutes.
REMATCH_TIMEOUT_SEC = 60.0


@router.post("/library/enrich/rematch", dependencies=SECURITY)
async def enrich_rematch(request: Request, body: EnrichRematchBody | None = None):
    """Hold every track song recognition matched to the strict name check.
    No body: the dry run (changes nothing; lists each failing track with
    its proposed action and a ``batch_id``). ``{"apply": true,
    "batch_id": ..., "track_ids": [...]?}``: apply exactly that list, or
    those tracks of it. ``202`` while the job still runs (see
    ``/library/enrich/rematch/status``). Security tier at both hops."""
    forward = body.model_dump(mode="json", exclude_none=True) if body is not None else None
    status, payload = await post_admin(
        "/v1/admin/library/enrich/rematch", forward, timeout=REMATCH_TIMEOUT_SEC,
        headers=auth_forward_headers(request),
    )
    return bridge_response(status, payload)


@router.get("/library/enrich/rematch/status", dependencies=SECURITY_READ)
async def enrich_rematch_status(request: Request):
    """The running or last re-match job (dry run, apply or undo) and, once
    done, its answer. Security read at both hops."""
    status, payload = await get_admin(
        "/v1/admin/library/enrich/rematch/status", headers=auth_forward_headers(request)
    )
    return bridge_response(status, payload)


class TagChangesUndoBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    batch_id: UUID


@router.post("/library/tag-changes/undo", dependencies=SECURITY)
async def tag_changes_undo(request: Request, body: TagChangesUndoBody):
    """Undo one batch of song-recognition name changes (a sweep, a repair,
    a re-match or an undo); tracks edited by hand are never touched.
    ``202`` while the job still runs. Security tier at both hops."""
    status, payload = await post_admin(
        "/v1/admin/library/tag-changes/undo", body.model_dump(mode="json"),
        timeout=REMATCH_TIMEOUT_SEC, headers=auth_forward_headers(request),
    )
    return bridge_response(status, payload)


# ─── Browser music player (client-side playback) ────────────────────────────
# These back the dashboard's in-browser Web-Audio player. Unlike the action
# endpoints above (which drive server-side MPD in a room), these stream the
# raw library file / its cover art to the
# browser so it can play locally. All served paths are containment-checked
# inside MUSIC_DIR. No play-count or intents_log writes —
# browser playback history is deliberately ephemeral (client-side only).

# Content types for the audio Range endpoint, keyed by lowercase suffix.
# Mirrors the indexer's accepted formats; anything unknown falls back to
# a generic octet-stream (the browser sniffs / the <audio> element copes).
_AUDIO_CONTENT_TYPES: dict[str, str] = {
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".mp4": "audio/mp4",
    ".aac": "audio/aac",
    ".flac": "audio/flac",
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".opus": "audio/ogg",
    ".wav": "audio/wav",
    ".wma": "audio/x-ms-wma",
    ".alac": "audio/mp4",
}

# How big a chunk to pull off disk per iteration while streaming a range.
_STREAM_CHUNK = 256 * 1024


async def _library_file_path(track_id: int) -> Path:
    """Resolve a library track id to its on-disk file, containment-checked
    inside MUSIC_DIR. Raises 404 (no row / missing file) or 400 (path
    escapes MUSIC_DIR) — the same realpath/``relative_to`` guard the
    delete-with-file path uses, so a corrupted row can't turn these
    endpoints into an arbitrary-file read."""
    from domovoi.config import settings as core_settings

    async with session_scope() as s:
        row = await s.execute(
            text("SELECT file_path FROM library_tracks WHERE id = :id"),
            {"id": track_id},
        )
        existing = row.first()
    if existing is None:
        raise HTTPException(status_code=404, detail=f"track {track_id} not found")

    file_path_str = existing[0]
    music_dir = Path(core_settings.music_dir).expanduser().resolve(strict=False)
    target = Path(file_path_str).resolve(strict=False)
    try:
        target.relative_to(music_dir)
    except ValueError:
        # Open routes answer with this (``/audio``, ``/cover``): name the
        # track, never the server path or MUSIC_DIR (WEB-16). The log has both.
        log.warning(
            "refusing to serve track %s: %r is not inside MUSIC_DIR (%r)",
            track_id, file_path_str, core_settings.music_dir,
        )
        raise HTTPException(
            status_code=400,
            detail=f"refusing to serve track {track_id}: its file is not inside MUSIC_DIR",
        )
    if not target.is_file():
        raise HTTPException(
            status_code=404,
            detail=f"track {track_id} file missing on disk",
        )
    return target


def _parse_range(range_header: str | None, file_size: int) -> tuple[int, int] | None:
    """Parse a single-range ``Range: bytes=start-end`` header into an
    inclusive ``(start, end)`` byte pair clamped to the file. Returns None
    for a missing/unsatisfiable/multi-range header (caller then serves the
    whole file with 200). Only the common single-range form is supported —
    that's all ``<audio>`` seeking ever sends."""
    if not range_header:
        return None
    range_header = range_header.strip()
    if not range_header.startswith("bytes=") or "," in range_header:
        return None
    spec = range_header[len("bytes="):].strip()
    if "-" not in spec:
        return None
    start_s, _, end_s = spec.partition("-")
    try:
        if start_s == "":
            # Suffix range: last N bytes.
            n = int(end_s)
            if n <= 0:
                return None
            start = max(0, file_size - n)
            end = file_size - 1
        else:
            start = int(start_s)
            end = int(end_s) if end_s else file_size - 1
    except ValueError:
        return None
    if start > end or start >= file_size:
        return None
    end = min(end, file_size - 1)
    return start, end


@router.get("/library/{track_id}/audio")
async def stream_audio(
    track_id: int,
    request: Request,
    download: bool = Query(False, description="serve as attachment (save to device)"),
):
    """Stream a library track's file to the browser player with HTTP
    ``Range`` / ``206 Partial Content`` support so ``<audio>`` can seek and
    progressively load. A rangeless request gets the whole file (200); a
    ``Range: bytes=…`` request gets just that slice (206). Always advertises
    ``Accept-Ranges: bytes``. With ``?download=1`` the same bytes are marked
    ``attachment`` so browsers/Android save the file instead of playing it."""
    from web.backend.api.audio_serve import attachment_headers, safe_download_name

    target = await _library_file_path(track_id)
    file_size = target.stat().st_size
    content_type = _AUDIO_CONTENT_TYPES.get(target.suffix.lower(), "application/octet-stream")

    rng = _parse_range(request.headers.get("range"), file_size)

    base_headers = {
        "Accept-Ranges": "bytes",
        # Library files are immutable-ish; let the browser + service worker
        # cache aggressively. The URL is keyed by track id, and re-index
        # replaces the row rather than mutating the file in place.
        "Cache-Control": "private, max-age=86400",
    }
    if download:
        # Library files are stored on disk as <artist>/<title>.<ext>, so the
        # on-disk basename is already the human-meaningful name.
        base_headers.update(attachment_headers(safe_download_name(target.name)))

    if rng is None:
        # Whole-file response. Still streamed so a big FLAC doesn't buffer
        # fully in memory.
        headers = {**base_headers, "Content-Length": str(file_size)}
        return StreamingResponse(
            _iter_file(target, 0, file_size - 1),
            status_code=200,
            media_type=content_type,
            headers=headers,
        )

    start, end = rng
    length = end - start + 1
    headers = {
        **base_headers,
        "Content-Length": str(length),
        "Content-Range": f"bytes {start}-{end}/{file_size}",
    }
    return StreamingResponse(
        _iter_file(target, start, end),
        status_code=206,
        media_type=content_type,
        headers=headers,
    )


async def _iter_file(path: Path, start: int, end: int):
    """Yield ``[start, end]`` (inclusive) of ``path`` in chunks. Runs the
    blocking file reads in a thread so the event loop keeps serving."""
    import anyio

    remaining = end - start + 1
    with path.open("rb") as f:
        f.seek(start)
        while remaining > 0:
            chunk = await anyio.to_thread.run_sync(f.read, min(_STREAM_CHUNK, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk


# ─── Cover art, read from the file on request ───────────────────────────────
# Owner decision 2026-10-02: a library track's cover comes from the file
# itself — the picture built into it, else an image in its album folder —
# read whenever a request isn't answered by the client's own cache. No online
# lookup, no extraction job, no table, no stored copies. (Until then this
# route kept id-keyed copies and "no art" sentinel files under a cover-art
# directory: a stale sentinel hid art forever, and a track id reused after a
# library rebuild would have been served the old track's picture.)
#
# What keeps that cheap is HTTP caching first. The response carries a strong
# ETag built from the audio file's path, mtime and size plus the album-folder
# image's, so re-tagging the file or swapping its cover.jpg changes it, and
# Cache-Control lets the client keep the picture for a day. A request whose
# If-None-Match still matches is a 304 answered from a stat and one
# directory listing, before any tag is parsed. Behind that, a small memory
# of what each file version's embedded picture is (_embedded_cover, delta
# review S2), so a client without a cache doesn't make the tags be read
# again; nothing is written to disk.

# A picture bigger than this is ignored (an embedded print scan, a poster
# someone dropped in the folder): the dashboard draws covers at 40-220 px,
# and embedded bytes sit in memory while they are sent.
COVER_MAX_BYTES = 8 * 1024 * 1024
# Album-folder image names, in order of preference, matched in any case.
_COVER_FOLDER_STEMS = ("cover", "folder", "front", "album")
_COVER_FOLDER_EXTS = (".jpg", ".jpeg", ".png", ".webp")
# ID3 / FLAC / ASF picture types: 3 is "Cover (front)", 0 is "Other" — what
# a tagger that doesn't ask writes for the cover. Anything else (back cover,
# leaflet, artist photo, a 32x32 file icon) is only a last resort.
_FRONT_COVER = 3
_OTHER_PICTURE = 0
_COVER_CACHE_CONTROL = "private, max-age=86400"
# "No cover" is cacheable briefly, so a re-render or a page flip back doesn't
# ask the disk again, while a cover.jpg dropped into the folder still shows
# up within minutes.
_COVER_MISS_CACHE_CONTROL = "private, max-age=300"
# Part of every ETag: bump it when what this route would serve for the same
# files changes, so clients holding an old ETag fetch again.
_COVER_ETAG_VERSION = b"cover-v1"


def _sniff_image_type(head: bytes) -> str | None:
    """The content type of an image from its first bytes, or None when it
    isn't a raster image a browser and the phone can both draw. The bytes
    decide, never a name: tag MIME strings are free text ("image/jpg",
    "JPG", "", or "-->" for a link) and a folder's cover.jpg can hold
    anything — and this route must never answer with SVG or HTML."""
    if head[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    return None


def _tag_values(tags: Any, key: str) -> list:
    """``tags[key]`` as a list for the dict-like tag types (MP4, Vorbis,
    ASF), or [] — a key a format rejects outright is just absent."""
    try:
        values = tags.get(key)
    except Exception:
        return []
    if values is None:
        return []
    return list(values) if isinstance(values, (list, tuple)) else [values]


def _asf_picture(raw: bytes) -> tuple[int | None, bytes] | None:
    """Unpack a WMA ``WM/Picture`` value: picture type (1 byte), data length
    (uint32 LE), MIME type and description (each UTF-16LE, NUL-terminated),
    then the image bytes."""
    if len(raw) < 5:
        return None
    ptype = raw[0]
    size = int.from_bytes(raw[1:5], "little")
    pos = 5
    for _ in range(2):  # skip the MIME type, then the description
        while pos + 1 < len(raw) and raw[pos:pos + 2] != b"\x00\x00":
            pos += 2
        pos += 2
    data = raw[pos:pos + size]
    return (ptype, data) if size and len(data) == size else None


def _embedded_pictures(path: Path) -> list[tuple[int | None, bytes]]:
    """Every picture the tag reader (``domovoi.media_tags``) finds in
    ``path``, as ``(picture type, bytes)`` in file order. The type is None
    where the container has no such notion (MP4 ``covr``, a legacy Vorbis
    ``COVERART``). Empty when the file has none or won't parse; the
    album-folder image still works then."""
    from domovoi import media_tags

    try:
        audio = media_tags.read(path)
    except Exception:
        audio = None
    tags = audio.tags if audio is not None else None
    if tags is None:
        # A file the reader couldn't identify, or one it found broken past
        # its first bytes, can still start with a readable ID3 tag.
        try:
            tags = media_tags.read_id3(path)
        except Exception:
            tags = None

    pics: list[tuple[int | None, bytes]] = []
    # FLAC metadata-block pictures.
    for pic in getattr(audio, "pictures", None) or ():
        pics.append((pic.type, bytes(pic.data)))
    if tags is None:
        return pics
    if isinstance(tags, media_tags.ID3Tags):
        # ID3 (mp3, wav, aiff). A v2.2 PIC frame is read as APIC.
        for frame in tags.getall("APIC"):
            pics.append((frame.type, bytes(frame.data)))
        return pics
    # MP4 / M4A cover atoms.
    for cover in _tag_values(tags, "covr"):
        pics.append((None, bytes(cover)))
    # WMA.
    for attr in _tag_values(tags, "WM/Picture"):
        unpacked = _asf_picture(bytes(getattr(attr, "value", b"") or b""))
        if unpacked:
            pics.append(unpacked)
    # Vorbis comments (ogg, opus): base64 FLAC picture blocks, then the
    # older bare-base64 COVERART field.
    import base64
    import binascii

    for raw in _tag_values(tags, "metadata_block_picture"):
        try:
            pic = media_tags.parse_picture(base64.b64decode(raw))
        except (binascii.Error, ValueError, TypeError):
            continue
        pics.append((pic.type, bytes(pic.data)))
    for raw in _tag_values(tags, "coverart"):
        try:
            pics.append((None, base64.b64decode(raw)))
        except (binascii.Error, ValueError, TypeError):
            continue
    return pics


def _read_embedded_cover(path: Path) -> tuple[bytes, str] | None:
    """The picture built into the file as ``(bytes, content type)``: its
    front cover when it marks one, else an untyped or "Other" picture, else
    whatever it has, in tag order within each; pictures over
    COVER_MAX_BYTES or that aren't a drawable image don't count. Blocking —
    run it in a worker thread. Only the chosen picture's bytes outlive the
    call; the parsed tags are dropped with it."""
    usable: list[tuple[int | None, bytes, str]] = []
    try:
        pictures = _embedded_pictures(path)
    except Exception as e:  # a tag the reader chokes on halfway through
        log.debug("cover: could not read embedded pictures from %s: %s", path, e)
        return None
    for ptype, data in pictures:
        if not data or len(data) > COVER_MAX_BYTES:
            continue
        mime = _sniff_image_type(data[:16])
        if mime is not None:
            usable.append((ptype, data, mime))
    if not usable:
        return None

    def rank(u: tuple[int | None, bytes, str]) -> int:
        return 0 if u[0] == _FRONT_COVER else 1 if u[0] in (None, _OTHER_PICTURE) else 2

    _, data, mime = min(usable, key=rank)  # min keeps the first of equals
    return data, mime


# The route is open and reads tags on request, so anyone on the network can
# ask for any track's cover as often as they like (2026-10-16 delta review
# S2: 40 parses of one big file at once). So the answer for a file — its
# picture, or that it has none — is kept per (path, ETag, size cap): the
# ETag changes whenever the file's mtime or size does. At most
# _COVER_MEMO_MAX_BYTES of pictures are kept, least recently used dropped
# first. A file several requests want at once is read once, and reads run in
# domovoi.executors' two-thread "tags" pool, not in the web's forty threads,
# each keeping to the tag reader's own budget.
_COVER_MEMO_MAX_BYTES = 32 * 1024 * 1024
_COVER_MEMO_MAX_ENTRIES = 4096
_cover_memo: OrderedDict[tuple, tuple[bytes, str] | None] = OrderedDict()
_cover_memo_bytes = 0
_cover_inflight: dict[tuple, concurrent.futures.Future] = {}
_cover_lock = threading.Lock()


def _cover_memo_get(key: tuple) -> tuple[bool, tuple[bytes, str] | None]:
    with _cover_lock:
        if key not in _cover_memo:
            return False, None
        _cover_memo.move_to_end(key)
        return True, _cover_memo[key]


def _cover_memo_put(key: tuple, value: tuple[bytes, str] | None) -> None:
    global _cover_memo_bytes
    size = len(value[0]) if value else 0
    if size > _COVER_MEMO_MAX_BYTES:
        return
    with _cover_lock:
        old = _cover_memo.pop(key, None)
        _cover_memo_bytes -= len(old[0]) if old else 0
        _cover_memo[key] = value
        _cover_memo_bytes += size
        while _cover_memo and (_cover_memo_bytes > _COVER_MEMO_MAX_BYTES
                               or len(_cover_memo) > _COVER_MEMO_MAX_ENTRIES):
            _, dropped = _cover_memo.popitem(last=False)
            _cover_memo_bytes -= len(dropped[0]) if dropped else 0


def _read_and_memo_cover(path: Path, key: tuple) -> tuple[bytes, str] | None:
    value = _read_embedded_cover(path)
    _cover_memo_put(key, value)
    return value


async def _embedded_cover(path: Path, etag: str) -> tuple[bytes, str] | None:
    """:func:`_read_embedded_cover`, kept per file version, read once for
    every request that wants it at the same time, in the ``tags`` pool.

    The completion callback is registered after ``_cover_lock`` is
    released: a read that is already done runs it at once, in this thread,
    and it takes the lock (the delta re-check's deadlock of the event loop
    on a read that raised at once). Each waiter awaits through
    ``asyncio.shield``, so one request that goes away can't cancel the read
    the others share."""
    from domovoi import executors

    key = (str(path), etag, COVER_MAX_BYTES)
    hit, value = _cover_memo_get(key)
    if hit:
        return value
    started = False
    with _cover_lock:
        fut = _cover_inflight.get(key)
        if fut is None:
            fut = executors.pool("tags").submit(_read_and_memo_cover, path, key)
            _cover_inflight[key] = fut
            started = True
    if started:
        def _done(f: concurrent.futures.Future, k: tuple = key) -> None:
            with _cover_lock:
                if _cover_inflight.get(k) is f:
                    del _cover_inflight[k]

        fut.add_done_callback(_done)
    shared = asyncio.wrap_future(fut)
    # A waiter that left doesn't read the outcome: it is retrieved here.
    shared.add_done_callback(lambda f: f.cancelled() or f.exception())
    return await asyncio.shield(shared)


def _folder_image(audio: Path, music_root: Path) -> tuple[Path, os.stat_result, str] | None:
    """The album-folder image for ``audio`` as ``(path, stat, content
    type)``: a file in the track's own folder named cover / folder / front /
    album with a .jpg / .jpeg / .png / .webp extension (any case), taken in
    that order of preference. It must resolve inside MUSIC_DIR — a cover.jpg
    symlinked out of the library is not followed — and be a regular,
    non-empty file no bigger than COVER_MAX_BYTES whose first bytes are an
    image. Blocking — run it in a worker thread."""
    found: list[tuple[tuple[int, int, str], str]] = []
    try:
        with os.scandir(audio.parent) as entries:
            for entry in entries:
                stem, ext = os.path.splitext(entry.name)
                stem, ext = stem.lower(), ext.lower()
                if stem in _COVER_FOLDER_STEMS and ext in _COVER_FOLDER_EXTS:
                    rank = (_COVER_FOLDER_STEMS.index(stem), _COVER_FOLDER_EXTS.index(ext), entry.name)
                    found.append((rank, entry.path))
    except OSError:
        return None
    for _, candidate in sorted(found):
        resolved = Path(candidate).resolve(strict=False)
        try:
            resolved.relative_to(music_root)
            st = resolved.stat()
        except (ValueError, OSError):
            continue
        if not stat.S_ISREG(st.st_mode) or not 0 < st.st_size <= COVER_MAX_BYTES:
            continue
        try:
            with resolved.open("rb") as f:
                mime = _sniff_image_type(f.read(16))
        except OSError:
            continue
        if mime is not None:
            return resolved, st, mime
    return None


def _probe_cover(
    audio: Path, music_root: Path
) -> tuple[str, tuple[Path, os.stat_result, str] | None] | None:
    """``(ETag, folder image or None)`` for a track — everything a
    conditional request needs, from stats and one directory listing, no tag
    parsing. None when the audio file vanished. Blocking — run it in a
    worker thread."""
    try:
        st = audio.stat()
    except OSError:
        return None
    folder = _folder_image(audio, music_root)
    h = hashlib.sha256(_COVER_ETAG_VERSION)
    h.update(b"\0" + os.fsencode(str(audio)) + b"\0%d\0%d" % (st.st_mtime_ns, st.st_size))
    if folder is not None:
        fpath, fst, _ = folder
        h.update(b"\0" + os.fsencode(str(fpath)) + b"\0%d\0%d" % (fst.st_mtime_ns, fst.st_size))
    return f'"{h.hexdigest()[:32]}"', folder


def _etag_matches(if_none_match: str | None, etag: str) -> bool:
    """RFC 9110 If-None-Match: weak comparison against any listed tag."""
    if not if_none_match:
        return False
    for tag in if_none_match.split(","):
        tag = tag.strip()
        if tag == "*" or (tag[2:] if tag.startswith("W/") else tag) == etag:
            return True
    return False


def _no_cover() -> JSONResponse:
    return JSONResponse(
        {"detail": "no cover art"},
        status_code=404,
        headers={"Cache-Control": _COVER_MISS_CACHE_CONTROL},
    )


def _cover_thumb_source(
    embedded: tuple[bytes, str] | None,
    folder: tuple[Path, os.stat_result, str] | None,
    cached: tuple[Path, os.stat_result, str] | None,
) -> bytes | Path | None:
    """The picture a sized cover is made from: the one the full route would
    serve, in the same order (embedded, then the folder image, then
    Domovoi's own copy)."""
    if embedded is not None:
        return embedded[0]
    if folder is not None:
        return folder[0]
    if cached is not None:
        return cached[0]
    return None


def _make_cover_thumb(src: bytes | Path, dest: Path, max_edge: int) -> bool:
    """A cover shrunk to ``max_edge`` as WebP, written whole or not at all.

    The same Pillow path as the picture library's thumbnails
    (:func:`web.backend.api.images._make_thumb`: only the library picture
    formats, nothing over ``image_safety.MAX_IMAGE_PIXELS``), into a
    temporary name that is renamed into place, so a second request for the
    same cover never reads a half-written file. Blocking: the ``pictures``
    pool."""
    from web.backend.api.images import _make_thumb

    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f"{dest.stem}.{os.getpid()}.{threading.get_ident()}.tmp")
    source = io.BytesIO(src) if isinstance(src, bytes) else src
    try:
        if not _make_thumb(source, tmp, max_edge):  # type: ignore[arg-type]
            return False
        os.replace(tmp, dest)
        return True
    finally:
        tmp.unlink(missing_ok=True)


@router.get("/library/{track_id}/cover")
async def track_cover(
    track_id: int,
    request: Request,
    size: str | None = Query(
        default=None,
        description="A small copy for a list or a player: s (160 px), m (320), "
                    "l (512) or xl (768) on the long edge, as WebP. Omitted: the "
                    "picture as it is, which can be several megabytes.",
    ),
):
    """A library track's cover art, read from the file on request: the
    picture built into it (ID3 APIC — the front cover when it marks one —
    MP4 ``covr``, FLAC pictures, Vorbis/Opus ``METADATA_BLOCK_PICTURE`` or
    ``COVERART``, WMA ``WM/Picture``), else the first image in the track's
    own folder named cover / folder / front / album (.jpg / .jpeg / .png /
    .webp, any case). Served as-is with its real content type, a strong
    ``ETag`` (the audio file's path, mtime and size, plus the folder
    image's) and ``Cache-Control`` so clients keep it; ``304`` when
    ``If-None-Match`` still matches; ``404`` when there is none (or only
    pictures over 8 MiB).

    Open, like the library listing it decorates: an ``<img>`` tag and the
    phone's lock screen can't send a credential. The id resolves the path
    from the database, containment-checked inside MUSIC_DIR (400 outside
    it, as for ``/audio``); nothing is stored on disk. Tags are read in the
    two-thread ``tags`` pool, once per file version (:func:`_embedded_cover`).

    ``size`` (2026-11-22): a list draws a cover at about 50 points, and the
    picture inside a file is often a 1-2 MB scan, so a page of 50 rows
    fetched tens of megabytes to show thumbnails. With a size the answer is
    a WebP no bigger than that edge, made once per cover version and kept
    under ``image_thumbs_dir/covers/<size>`` (named by the full cover's
    ETag, so a new picture makes a new file), with its own ETag. A picture
    that can't be shrunk is served as it is."""
    import anyio

    from domovoi import executors
    from domovoi.config import settings as core_settings
    from web.backend.api.images import THUMB_SIZES

    if size is not None and size not in THUMB_SIZES:
        raise HTTPException(status_code=400, detail=f"size must be one of {sorted(THUMB_SIZES)}")

    target = await _library_file_path(track_id)
    music_root = Path(core_settings.music_dir).expanduser().resolve(strict=False)
    probe = await anyio.to_thread.run_sync(_probe_cover, target, music_root)
    if probe is None:
        return _no_cover()
    etag, folder = probe
    # Domovoi's own copy of the Cover Art Archive's cover, for a file it
    # doesn't write into (V058): shown only when the file has no art of its
    # own; part of the ETag so its arrival or its Undo shows at once.
    cached = await anyio.to_thread.run_sync(cover_cache_file, track_id)
    if cached is not None:
        etag = etag[:-1] + "-c%d" % cached[1].st_mtime_ns + '"'
    full_etag = etag
    thumb: Path | None = None
    if size is not None:
        etag = etag[:-1] + f"-{size}" + '"'
        thumb = (
            Path(core_settings.image_thumbs_dir).expanduser() / "covers" / size
            / f"{hashlib.sha1(full_etag.encode()).hexdigest()}.webp"
        )
    headers = {"ETag": etag, "Cache-Control": _COVER_CACHE_CONTROL}
    if _etag_matches(request.headers.get("if-none-match"), etag):
        return Response(status_code=304, headers=headers)

    if thumb is not None and thumb.is_file():
        return FileResponse(thumb, media_type="image/webp", headers=headers)

    embedded = await _embedded_cover(target, full_etag)
    if thumb is not None and size is not None:
        source = _cover_thumb_source(embedded, folder, cached)
        if source is not None and await executors.run(
            "pictures", _make_cover_thumb, source, thumb, THUMB_SIZES[size],
        ):
            return FileResponse(thumb, media_type="image/webp", headers=headers)
        # Not decodable as a library picture: the cover as it is, under the
        # full picture's own ETag (what is sent is that picture).
        headers["ETag"] = full_etag
    if embedded is not None:
        data, mime = embedded
        return Response(content=data, media_type=mime, headers=headers)
    if folder is not None:
        path, fst, mime = folder
        return StreamingResponse(
            _iter_file(path, 0, fst.st_size - 1),
            media_type=mime,
            headers={**headers, "Content-Length": str(fst.st_size)},
        )
    if cached is not None:
        cpath, cst, cmime = cached
        return StreamingResponse(
            _iter_file(cpath, 0, cst.st_size - 1),
            media_type=cmime,
            headers={**headers, "Content-Length": str(cst.st_size)},
        )
    return _no_cover()


@router.post("/play-tracks", dependencies=DEVICE)
async def play_tracks(body: CastTracksRequest, request: Request):
    """Cast an arbitrary ordered queue of library tracks into a room's MPD
    (the browser player's Spotify-Connect-style hand-off). Proxies to the
    Domovoi server's ``/v1/admin/music/play-tracks``; from there, the existing
    pause/resume/skip/now-playing routes drive the room. ``start_sec`` and
    ``start_paused`` go along only when set, so a plain cast reads exactly
    as it always has. A cast the core couldn't make passes through as it
    answered: ``failed`` names the part (``music_player`` on the server, or
    ``satellite``) beside the ``detail`` in words."""
    await _assert_may_replace_queue(request, body.device_id, body.room_id)
    payload_out: dict = {"room_id": body.room_id, "track_ids": body.track_ids}
    if body.start_sec > 0:
        payload_out["start_sec"] = body.start_sec
    if body.start_paused:
        payload_out["start_paused"] = True
    payload_out.update(await _room_up_next_fields(request, body))
    if body.up_next and body.up_next_session_id:
        if await _callers_session(request, body.up_next_session_id):
            payload_out["up_next_session_id"] = body.up_next_session_id
    status, payload = await post_admin(
        "/v1/admin/music/play-tracks",
        payload_out,
        headers=auth_forward_headers(request),
    )
    await _note_room_start(status, request, body.device_id, body.room_id)
    return bridge_response(status, payload)


# ─── Helpers ───────────────────────────────────────────────────────────────


def public_track_path(file_path: str | None) -> str:
    """The path a client is shown for a library track: relative to the
    music library, never the absolute server path (WEB-16).

    ``library_tracks.file_path`` is the absolute path on the host —
    ``/home/<user>/Music/...`` or ``C:\\Users\\<user>\\Music\\...`` — and the
    library reads are open, so serialising it told any LAN caller the
    operator's username and directory layout. The podcasts and audiobooks
    routers already return only an extension; the Files registry never
    serialises a root. What the clients actually use the field for is a
    display line and a filename (the last segment, for a title fallback
    and the Android save-to-device name), so a library-relative path keeps
    every one of them working — ``Artist/Album/01 Song.mp3``,
    ``uploads/song.mp3``. A row outside the library (a stale import from an
    older ``MUSIC_DIR``) is shown by its file name alone.

    Pure path arithmetic, no filesystem calls: a page lists up to 200 rows.
    """
    if not file_path:
        return ""
    from domovoi.config import settings as core_settings

    flavour = PureWindowsPath if ("\\" in file_path or ":" in file_path[:3]) else PurePosixPath
    track = flavour(file_path)
    for root in _music_roots(core_settings.music_dir):
        try:
            return flavour(*track.relative_to(flavour(root)).parts).as_posix()
        except ValueError:
            continue
    return track.name


def _shown_path_sql(params: dict[str, Any]) -> str:
    """SQL for :func:`public_track_path` — the library-relative path, with
    ``/`` separators, or the file name for a row outside the library — so
    the library search matches what a client is shown and nothing above
    ``MUSIC_DIR`` (WEB-16). Adds its bind parameters to ``params``.

    Each spelling of the root is compared as an exact prefix (``left()``,
    not ``LIKE``, so a ``_`` or ``%`` in a path is not a wildcard), case-
    and separator-blind for a Windows-shaped root as
    :class:`~pathlib.PureWindowsPath` is; the longest spelling wins.
    """
    from domovoi.config import settings as core_settings

    prefixes: list[tuple[str, bool]] = []
    for root in _music_roots(core_settings.music_dir):
        windows = "\\" in root or ":" in root[:3]
        if windows:
            prefix = PureWindowsPath(root).as_posix().rstrip("/").lower() + "/"
        else:
            prefix = PurePosixPath(root).as_posix().rstrip("/") + "/"
        if (prefix, windows) not in prefixes:
            prefixes.append((prefix, windows))
    prefixes.sort(key=lambda pw: len(pw[0]), reverse=True)

    whens: list[str] = []
    for i, (prefix, windows) in enumerate(prefixes):
        params[f"music_root_{i}"] = prefix
        params[f"music_root_len_{i}"] = len(prefix)
        params[f"music_rel_from_{i}"] = len(prefix) + 1
        head = f"left(file_path, :music_root_len_{i})"
        rest = f"substr(file_path, :music_rel_from_{i})"
        if windows:
            head = f"lower(replace({head}, chr(92), '/'))"
            rest = f"replace({rest}, chr(92), '/')"
        whens.append(f"WHEN {head} = :music_root_{i} THEN {rest}")
    name_only = "regexp_replace(replace(file_path, chr(92), '/'), '^.*/', '')"
    if not whens:
        return name_only
    return f"(CASE {' '.join(whens)} ELSE {name_only} END)"


def _music_roots(music_dir: str) -> list[str]:
    """``MUSIC_DIR`` as configured, expanded, and resolved — the spellings a
    stored ``file_path`` may start with."""
    roots: list[str] = []
    for cand in (music_dir, os.path.expanduser(music_dir)):
        if cand and cand not in roots:
            roots.append(cand)
    try:
        resolved = str(Path(music_dir).expanduser().resolve(strict=False))
        if resolved not in roots:
            roots.append(resolved)
    except (OSError, RuntimeError):  # pragma: no cover — an unresolvable setting
        pass
    return roots


def credited_artists(credits: Any, artist: str | None) -> list[str]:
    """``library_tracks.artist_credits`` as a Track's ``artists``: the
    file's order, blanks and repeats dropped; [] when the file credits
    nobody beyond the primary ``artist``."""
    out: list[str] = []
    seen: set[str] = set()
    for name in credits or ():
        if not isinstance(name, str) or not name.strip():
            continue
        key = name.strip().casefold()
        if key not in seen:
            seen.add(key)
            out.append(name.strip())
    primary = (artist or "").strip().casefold()
    if all(n.casefold() == primary for n in out):
        return []
    return out


def _row_to_track(r: Any) -> Track:
    cover_v = int(r[14] or 0)
    # genre and year (columns 15 and 16) came last; a row read without them
    # (an older caller's own SELECT) leaves them null.
    genre = r[15] if len(r) > 16 else None
    year = r[16] if len(r) > 16 else None
    return Track(
        id=int(r[0]),
        file_path=public_track_path(r[1]),
        title=r[2],
        artist=r[3],
        album=r[4],
        duration_sec=r[5],
        source=r[6],
        source_id=r[7],
        musicbrainz_recording_id=r[8],
        added_at=r[9],
        added_via=r[10],
        enriched_at=r[11],
        favorited=bool(r[12]),
        artists=credited_artists(r[13], r[3]),
        cover_v=cover_v,
        cover_url=cover_url(int(r[0]), cover_v),
        genre=genre or None,
        year=int(year) if year is not None else None,
    )


async def _list_provisioned_rooms() -> list[tuple[str, int, int]]:
    """``(room_id, control_port, http_port)`` for every row in mpd_rooms."""
    async with session_scope() as s:
        rows = await s.execute(
            text(
                "SELECT room_id, control_port, http_port "
                "FROM mpd_rooms ORDER BY room_id"
            )
        )
        return [(r[0], int(r[1]), int(r[2])) for r in rows.all()]


async def _host_ports(room_id: str) -> tuple[int, int] | None:
    """The ``mpd_rooms`` ports of ``room_id``, or None."""
    try:
        async with session_scope() as s:
            row = (await s.execute(
                text("SELECT control_port, http_port FROM mpd_rooms WHERE room_id = :r"),
                {"r": room_id},
            )).first()
    except Exception as e:  # noqa: BLE001
        log.debug("now-playing: no ports for host %s: %s", room_id, e)
        return None
    if row is None or row[0] is None or row[1] is None:
        return None
    return int(row[0]), int(row[1])


async def _now_playing_for(room: tuple[str, int, int]) -> NowPlaying:
    room_id, control_port, http_port = room
    from domovoi import lan_address
    from domovoi.config import settings as core_settings
    from web.backend.api.music_groups import live_groups, live_listeners

    # A room in a shared queue (a group) hears its host's player: the card
    # is the host's song, with the group named (V060).
    group = (await live_groups()).get(room_id)
    # The phones listening along (V089) hear the host's player too.
    host_room = group["host_room"] if group is not None else room_id
    listeners = list((await live_listeners()).get(host_room, []))
    stamp_room = room_id
    if group is not None and group["host_room"] != room_id:
        ports = await _host_ports(group["host_room"])
        if ports is not None:
            control_port, http_port = ports
            stamp_room = group["host_room"]

    # Built the way the core builds the URL it hands the satellite
    # (clients/mpd.py:mpd_stream_url_for), so MPD_HTTP_BASE=auto shows the
    # same LAN address here.
    stream_url = f"{lan_address.mpd_http_base().rstrip('/')}:{http_port}"

    state, song_dict, elapsed = await _read_mpd(core_settings.mpd_host, control_port)

    song_model: NowPlayingSong | None = None
    favorited = False
    track_id: int | None = None
    source: str | None = None
    source_url: str | None = None
    source_ref: str | None = None
    song_id: int | None = None
    if song_dict:
        # MPD's tag capitalization varies by build; the songid is how the
        # room-queue provenance table is keyed, so take either spelling.
        raw_song_id = song_dict.get("id") or song_dict.get("Id")
        try:
            song_id = int(raw_song_id) if raw_song_id is not None else None
        except (TypeError, ValueError):
            song_id = None
        duration_raw = song_dict.get("duration") or song_dict.get("Time")
        try:
            duration_sec: int | None = int(float(duration_raw)) if duration_raw else None
        except (TypeError, ValueError):
            duration_sec = None
        song_model = NowPlayingSong(
            # A relay entry's token is never in this open read (L23).
            file=redact_relay(str(song_dict.get("file", ""))),
            title=song_dict.get("Title") or song_dict.get("title"),
            artist=song_dict.get("Artist") or song_dict.get("artist"),
            album=song_dict.get("Album") or song_dict.get("album"),
            duration_sec=duration_sec,
        )
        favorited, track_id = await _lookup_library_row(song_model)
        source, source_url, source_ref = _lookup_source_stamp(stamp_room, song_model)

    return NowPlaying(
        room_id=room_id,
        state=state,
        song=song_model,
        elapsed_sec=elapsed,
        stream_url=stream_url,
        favorited=favorited,
        track_id=track_id,
        source=source,
        source_url=source_url,
        source_ref=source_ref,
        song_id=song_id,
        group=group,
        listeners=listeners,
    )


async def now_playing_for_room(room_id: str) -> NowPlaying | None:
    """One room's now-playing card — ``_now_playing_for`` on the room's
    ``mpd_rooms`` row — or None when the room is not provisioned. The
    lyrics route (web/backend/api/lyrics.py) reads the room's song and
    elapsed time through here, so it agrees with ``/now-playing``."""
    async with session_scope() as s:
        row = (
            await s.execute(
                text(
                    "SELECT room_id, control_port, http_port "
                    "FROM mpd_rooms WHERE room_id = :room"
                ),
                {"room": room_id},
            )
        ).first()
    if row is None:
        return None
    return await _now_playing_for((row[0], int(row[1]), int(row[2])))


def _lookup_source_stamp(
    room_id: str, song: NowPlayingSong
) -> tuple[str | None, str | None, str | None]:
    """Resolve the room's generic now-playing SOURCE STAMP (design §4.7)
    from the cached core snapshot: ``(source, source_url, source_ref)``.

    A provider plugin stamps ``{source, data}`` on the room when it
    starts playback; the dashboard renders a provider-agnostic
    "open source ↗" pill from ``data.url`` when the stamp supplies one.
    Freshness check: for HTTP playback the stamp's ``data.stream_url``
    must match the MPD currentsong file — that's what stops a stale
    stamp from a prior provider play leaking through after a
    library/playlist playback takes over the room."""
    snapshot = get_cached_snapshot() or {}
    by_room = snapshot.get("now_playing") or {}
    entry = by_room.get(room_id)
    if not isinstance(entry, dict):
        return None, None, None
    source = entry.get("source")
    data = entry.get("data") or {}
    if not isinstance(data, dict):
        data = {}
    file_ = song.file or ""
    if file_.startswith("http"):
        stamp_stream = data.get("stream_url")
        if stamp_stream and stamp_stream != file_:
            return None, None, None
    url = data.get("url")
    ref = data.get("ref") or data.get("id")
    return (
        str(source) if source else None,
        str(url) if url else None,
        str(ref) if ref else None,
    )


async def _lookup_library_row(song: NowPlayingSong) -> tuple[bool, int | None]:
    """Resolve the (favorited, track_id) of a now-playing song's matching
    ``library_tracks`` row. Local files mirror the matching logic in
    ``favorite_now_playing`` so the heart icon reflects the same row the
    favorite button would write; ``track_id`` additionally lets clients
    (the kiosk display page especially) build the ``/cover`` art URL.
    External streams are provider territory — (False, None)."""
    file_ = song.file or ""
    if not file_.startswith("http"):
        expected_path = _library_match_path(file_)
        async with session_scope() as s:
            row = await s.execute(
                text(
                    """
                    SELECT favorited, id
                    FROM library_tracks
                    WHERE file_path = :exact
                    LIMIT 1
                    """
                ),
                {"exact": expected_path},
            )
            match = row.first()
        if match is not None:
            return bool(match[0]), int(match[1])
        return False, None
    return False, None


from domovoi.handlers.shared.library_match import (
    library_path_for_mpd_file as _library_match_path,
)
# Re-export under the old private name so the rest of this module's
# call sites read the same way. The implementation moved to
# ``domovoi/handlers/shared/`` so the PlaylistHandler can also
# resolve "add this now-playing track to my X playlist" without a
# circular web → domovoi → web import.


async def _favorite_library_track(
    mpd_file: str, title: str, artist: str
) -> FavoriteNowPlayingResult:
    """Match the MPD-relative path against ``library_tracks.file_path``
    (stored as absolute host paths) by reconstructing the indexer's
    path join, and flip ``favorited = TRUE``."""
    expected_path = _library_match_path(mpd_file)
    async with session_scope() as s:
        row = await s.execute(
            text(
                """
                SELECT id, title, artist, favorited
                FROM library_tracks
                WHERE file_path = :exact
                LIMIT 1
                """
            ),
            {"exact": expected_path},
        )
        result = row.first()
        if result is None:
            raise HTTPException(
                status_code=404,
                detail=(
                    f"playing local file {mpd_file!r} (expected "
                    f"library_tracks.file_path = {expected_path!r}) but "
                    "no matching row — run a rescan to index it"
                ),
            )
        track_id = int(result[0])
        already = bool(result[3])
        if not already:
            await s.execute(
                text("UPDATE library_tracks SET favorited = TRUE WHERE id = :id"),
                {"id": track_id},
            )
    return FavoriteNowPlayingResult(
        kind="library",
        title=result[1] or title or None,
        artist=result[2] or artist or None,
        track_id=track_id,
        already_favorited=already,
    )


async def _favorite_external_stream(
    title: str, artist: str, room_id: str, request: Request
) -> FavoriteNowPlayingResult:
    """Enqueue a generic media acquisition for ``title artist`` via the
    core's add-by-query admin endpoint (design §4.8).

    Goes through the core (rather than INSERTing the queue row here)
    because enqueue owns the dedup layers — library fuzzy match plus
    the live-queue unique index — so repeated clicks don't queue
    duplicates. With no fulfiller plugin installed the row simply waits
    ``pending`` and the graceful-absence message rides back in
    ``message`` for the toast.
    """
    query = " ".join(p for p in (title, artist) if p).strip()
    if not query:
        raise HTTPException(
            status_code=400,
            detail="playing track has no title or artist; nothing to search for",
        )
    status_code, payload = await post_admin(
        "/v1/admin/music/add-by-query",
        {"room_id": room_id, "query": query, "artist": artist or None},
        headers=auth_forward_headers(request),
    )
    if status_code == 0:
        raise HTTPException(
            status_code=502,
            detail="domovoi core unreachable; can't queue the acquisition",
        )
    if status_code >= 400 or not isinstance(payload, dict):
        detail = payload.get("detail") if isinstance(payload, dict) else str(payload)
        raise HTTPException(status_code=status_code, detail=detail or "add-by-query failed")
    return FavoriteNowPlayingResult(
        kind="acquisition",
        title=payload.get("title") or title or None,
        artist=artist or None,
        acquisition_id=payload.get("acquisition_id"),
        already_favorited=bool(payload.get("already_in_library")),
        message=payload.get("message"),
    )


# Daemons we are currently failing to read, so the log gets ONE warning
# per outage instead of one per poll: the dashboard polls now-playing
# every few seconds, and a room whose MPD is genuinely down must not
# drown the log. Cleared on the next successful read, so a later outage
# warns again. Keyed by (host, port).
_MPD_READ_FAILING: set[tuple[str, int]] = set()


def _note_mpd_read_failure(host: str, port: int, what: str, err: object) -> None:
    """Warn on the first failure of an outage, debug for the rest.

    An unreadable daemon is reported to the browser as a plain
    ``state: "stop"`` — indistinguishable from a room sitting idle. That
    is the right answer for the UI and the wrong one for whoever is
    debugging, so the reason lands in the log at least once. F-046 was
    invisible for exactly this long: every read failed, every failure was
    logged at debug, and the strip just looked idle.
    """
    key = (host, port)
    if key in _MPD_READ_FAILING:
        log.debug("mpd %s %s:%d failed: %s", what, host, port, err)
        return
    _MPD_READ_FAILING.add(key)
    log.warning(
        "mpd %s %s:%d failed (%s) — reporting this room as stopped until it "
        "answers again", what, host, port, err,
    )


async def _read_mpd(
    host: str, port: int, timeout: float = 1.5
) -> tuple[str, dict[str, Any] | None, float | None]:
    """Best-effort MPD ``status`` + ``currentsong`` read.

    Falls back to ``("stop", None, None)`` on any failure — connection
    refused, timeout, malformed response. We don't want one offline
    daemon to crash the whole now-playing list. The fallback is logged
    (see ``_note_mpd_read_failure``) so "every room says stop" is never
    again a silent symptom.
    """
    import asyncio

    from domovoi.clients.mpd_protocol import MPDConnection

    client = MPDConnection()
    try:
        await asyncio.wait_for(client.connect(host, port), timeout=timeout)
    except Exception as e:
        _note_mpd_read_failure(host, port, "connect", e)
        return "stop", None, None

    try:
        status = await asyncio.wait_for(client.status(), timeout=timeout)
        song = await asyncio.wait_for(client.currentsong(), timeout=timeout)
    except Exception as e:
        _note_mpd_read_failure(host, port, "query", e)
        try:
            client.disconnect()
        except Exception:
            pass
        return "stop", None, None

    _MPD_READ_FAILING.discard((host, port))

    try:
        client.disconnect()
    except Exception:
        pass

    raw_state = status.get("state", "stop")
    state = raw_state if raw_state in ("play", "pause", "stop") else "stop"
    elapsed_raw = status.get("elapsed")
    try:
        elapsed = float(elapsed_raw) if elapsed_raw is not None else None
    except (TypeError, ValueError):
        elapsed = None

    return state, dict(song) if song else None, elapsed
