"""Podcasts web API.

Browser surface for podcast subscriptions + episodes. Playback itself is the
shared browser mini-player (player.jsx); this router provides the data
(subscriptions, episodes, chapters), Range audio serving for downloaded
episodes, discovery/subscribe (network), a manual poll trigger, and the
per-(device × person × episode) resume-position store.

Every served episode path is containment-checked inside ``podcasts_dir``
with the same realpath / ``relative_to`` guard music.py uses, so a stale or
hand-edited ``file_path`` row can't become an arbitrary-file read.

Subscribing and polling make the server fetch a URL the caller chose, so
both sit on the device tier (``X-Device-Token`` or an admin Bearer) and
every feed URL — typed in, or returned by discovery — goes through
``domovoi.net_safety``: http(s) only, and never an address inside the
house or on the box.

Artwork (fix B11): the ``artwork`` of a subscription row or a discovery
result is a SERVER path (or null), never the publisher's URL — the server
fetches and stores the image (``domovoi.podcast_artwork``) and serves it
from ``/api/podcasts/subscriptions/{id}/artwork`` and
``/api/podcasts/discover/artwork/{key}``. Those two are open GETs, like
episode audio, because an ``<img>`` can't send headers.

Internet access turned off (``INTERNET_ACCESS=never``): discovery,
subscribe-by-name, "poll now" and a thumbnail that would need fetching
answer the 409 internet-off refusal. Subscribing by feed URL still works:
storing a URL resolves nothing.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from pathlib import Path
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import text

# Imported here, at the top, on purpose: the web process refuses new
# domovoi.* imports once it has started (plugin_host's import guard).
from domovoi import egress, net_safety, podcast_artwork
from domovoi.admin_auth import (
    check_device_request,
    check_outbound_fetch,
    require_device,
    require_device_read,
)
from domovoi.config import settings as core_settings
from domovoi import spoken_audio as sa
from web.backend.api.audio_serve import safe_download_name, serve_audio_range
from web.backend.api import paging
from web.backend.api.paging import SortKey
from web.backend.db import session_scope

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/podcasts", tags=["podcasts"])


# ─── Containment (music.py:349-367 pattern) ─────────────────────────────
def _podcasts_dir() -> Path:
    return Path(core_settings.podcasts_dir).expanduser().resolve(strict=False)


async def _checked_feed_url(url: str) -> str:
    """``url`` if the server may fetch it, else 400 saying why. Storing a
    subscription does not itself resolve the name (a feed whose DNS is
    down, or a household offline, must still be able to subscribe) — the
    poller re-checks with resolution before it fetches."""
    url = (url or "").strip()
    reason = await net_safety.acheck_outbound_url(url, require_resolution=False)
    if reason is not None:
        raise HTTPException(
            status_code=400, detail=f"refusing this feed URL — {reason}"
        )
    return url


#: Said when the address answers with something that isn't a podcast feed
#: (POD-07): nothing is subscribed.
NOT_A_FEED = ("That address isn't a podcast feed. Use the show's RSS feed address "
              "(the podcast's page usually links it as RSS), or search by the show's name.")


#: Whether a subscribe reads the feed first (the test suite turns it off:
#: domovoi/tests/conftest.py), and the longest it waits for that read
#: before subscribing anyway (a slow feed never holds the person up).
FEED_PRECHECK = True
FEED_PRECHECK_SEC = 6.0
#: How many of those reads may run at once, house-wide (R8-MAIN151-5). Each
#: holds a thread of the web process's shared pool, which thumbnails, file
#: reads and documents also use; one more is refused "busy" at once.
FEED_PRECHECK_SLOTS = 3
_PRECHECK_SLOTS = threading.BoundedSemaphore(FEED_PRECHECK_SLOTS)
FEED_CHECK_BUSY = "Too many podcast feeds are being checked right now. Try again in a moment."


def _precheck_read_timeout() -> float:
    """The per-read timeout that makes the WHOLE fetch fit the wait: the
    fetch's own deadline is this many reads long (net_safety), so the
    thread ends with the wait instead of running on for two minutes after
    the answer went back (R8-MAIN151-5)."""
    return FEED_PRECHECK_SEC / net_safety.FETCH_DEADLINE_TIMEOUTS


def _checked_in_a_slot(feed_url: str) -> Any:
    """The feed read, in the worker thread; gives its slot back when the
    thread is done, not when the request stops waiting."""
    from domovoi.workers import podcast_feed_poller as poller

    try:
        return poller._parse_feed_blocking(feed_url, timeout=_precheck_read_timeout())
    finally:
        _PRECHECK_SLOTS.release()


async def _refuse_what_is_not_a_feed(feed_url: str, request: Request | None = None) -> None:
    """Read the feed once before it is stored, when the internet may be
    used: an address that answers with a web page (or anything else that
    isn't RSS or Atom) is refused with 422 and no row (POD-07: it used to be
    stored untitled, and every poll then passed over it in silence). A feed
    that can't be reached right now is still subscribed (offline, its
    server down): the poll reports it later.

    The read is a fetch of a caller-chosen address, so it is paced like the
    other ones (``check_outbound_fetch``: an admin passes, anyone else gets
    the per-address budget; 429 past it), it runs in one of
    :data:`FEED_PRECHECK_SLOTS` slots (503 "busy" when none is free), and
    the fetch itself has the 6-second budget (R8-MAIN151-5)."""
    if not FEED_PRECHECK or egress.internet_turned_off():
        return
    if request is not None:
        # Any public feed may be checked: the address was already checked
        # as one the server may fetch (_checked_feed_url); this is the pace.
        decision = await check_outbound_fetch(request, feed_url, url_allowed_by_fulfillers=lambda _u: True)
        if not decision.allowed:
            raise HTTPException(status_code=decision.status, detail=decision.detail)
    if not _PRECHECK_SLOTS.acquire(blocking=False):
        raise HTTPException(status_code=503, detail=FEED_CHECK_BUSY)
    try:
        # Handed to the pool now (not on the loop's next turn), so the slot
        # is given back by the thread even if nobody ever awaits it.
        check = asyncio.get_running_loop().run_in_executor(None, _checked_in_a_slot, feed_url)
    except BaseException:
        _PRECHECK_SLOTS.release()
        raise
    # A read still running when the wait ends finishes in its thread (within
    # its own deadline); nobody reads its answer, so say so to asyncio.
    check.add_done_callback(lambda t: t.cancelled() or t.exception())
    try:
        await asyncio.wait_for(asyncio.shield(check), timeout=FEED_PRECHECK_SEC)
    except Exception as e:  # noqa: BLE001 — only "not a feed" refuses
        if getattr(e, "reason", None) == "not_a_feed":
            raise HTTPException(status_code=422, detail=NOT_A_FEED) from None
        log.info("podcast subscribe: couldn't check the feed now (%s); subscribing anyway",
                 type(e).__name__)


def _safe_episode_path(file_path: str) -> Path:
    base = _podcasts_dir()
    target = Path(file_path).expanduser().resolve(strict=False)
    try:
        target.relative_to(base)
    except ValueError:
        # The stored path is the server's own folder layout: the log has it,
        # the answer does not (R8-MAIN151-1).
        log.warning("refusing podcast episode file %r: not inside PODCASTS_DIR", file_path)
        raise HTTPException(
            status_code=400,
            detail="That episode's file is not inside the Podcasts folder.",
        )
    if not target.is_file():
        raise HTTPException(status_code=404, detail="episode file missing on disk")
    return target


# ─── Schemas ────────────────────────────────────────────────────────────
# How many of a show's newest episodes the poller keeps downloaded (WEB-13).
# Bounded because every one of them is a download of up to
# MAX_ENCLOSURE_BYTES (512 MB) that enforce_keep_n never evicts: an
# unbounded keep_n from one device-tier subscribe was "download the whole
# back catalogue". 50 is far past what anybody listens through between
# polls; the voice subscribe path stores the default (5).
KEEP_N_MAX = 50


class SubscribeRequest(BaseModel):
    feed_url: Optional[str] = None
    query: Optional[str] = None      # discover-by-name (network) if no feed_url
    keep_n: int = Field(5, ge=1, le=KEEP_N_MAX)


class PositionSave(BaseModel):
    device_id: str
    person_id: Optional[int] = None
    position_sec: int
    speed: Optional[float] = None


ARTWORK_CACHE_CONTROL = "max-age=86400"


async def _device_tier(request: Request) -> bool:
    """Whether this open read's caller holds a household credential."""
    try:
        return await check_device_request(request) in ("ok", "admin", "pre-setup", "cookie-only")
    except Exception:  # noqa: BLE001 — can't tell: an open caller
        return False


def _for_open_caller(row: dict[str, Any]) -> dict[str, Any]:
    """A private feed's URL carries a per-subscriber token (in its query or
    user info): an open caller sees the URL without them."""
    out = dict(row)
    out["feed_url"] = net_safety.url_without_secrets(out.get("feed_url")) or None
    return out


def _with_server_artwork(row: dict[str, Any]) -> dict[str, Any]:
    """A subscription row with ``artwork`` swapped from the stored source
    URL to the server path of the stored image (or None). A row whose
    image isn't stored yet gets one background fetch per process, so a
    subscription that never polled still shows its artwork."""
    out = dict(row)
    source = out.get("artwork")
    out["artwork"] = podcast_artwork.api_path(out["id"], source) if source else None
    if source and out["artwork"] is None:
        podcast_artwork.schedule_fill_once(out["id"], source)
    return out


# ─── Subscriptions ──────────────────────────────────────────────────────
SubscriptionSort = Literal["title", "newest"]
# Each ends in the row id: unique, so a cursor names one row (paging.py).
_SUB_SORT_KEYS: dict[str, list[SortKey]] = {
    "title": [SortKey("LOWER(COALESCE(sub.title, sub.feed_url))"), SortKey("sub.id", kind="int")],
    "newest": [SortKey("sub.added_at", desc=True, kind="ts"),
               SortKey("sub.id", desc=True, kind="int")],
}
_SUB_SELECT = """
    SELECT sub.id, sub.feed_url, sub.title, sub.author, sub.artwork,
           sub.description, sub.keep_n, sub.last_polled_at, sub.added_at,
           COALESCE(ep.n, 0) AS episode_count,
           COALESCE(ep.dl, 0) AS downloaded_count{extra}
      FROM podcast_subscriptions sub
      LEFT JOIN (
          SELECT subscription_id,
                 COUNT(*) AS n,
                 COUNT(*) FILTER (WHERE download_status = 'downloaded') AS dl
            FROM podcast_episodes GROUP BY subscription_id
      ) ep ON ep.subscription_id = sub.id
"""


@router.get("/subscriptions")
async def list_subscriptions(
    request: Request,
    q: Optional[str] = Query(None, max_length=200,
                             description="Case-insensitive substring of title, author or feed URL"),
    sort: SubscriptionSort = Query("title", description="title (default) · newest"),
    limit: Optional[int] = paging.limit_query(),
    cursor: Optional[str] = paging.cursor_query(),
    offset: Optional[int] = paging.offset_query(),
) -> Any:
    """Subscribed shows with episode counts, sorted and searched here.
    Paged when ``limit`` / ``cursor`` / ``offset`` is sent (``{items, total,
    limit, has_more, next_cursor}``, paging.py); the bare list, as before,
    for a client that sends none of them.

    Open, but a caller without a household credential gets each feed URL
    without its query or user info, and its search doesn't look in them."""
    keys = _SUB_SORT_KEYS[sort]
    household = await _device_tier(request)
    shown = _with_server_artwork if household else (
        lambda r: _with_server_artwork(_for_open_caller(r)))
    params: dict[str, Any] = {}
    where_parts: list[str] = []
    if q and q.strip():
        where_parts.append(
            "(sub.title ILIKE :q OR sub.author ILIKE :q OR sub.feed_url ILIKE :q)" if household
            else "(sub.title ILIKE :q OR sub.author ILIKE :q)")
        params["q"] = f"%{q.strip()}%"
    where = f"WHERE {' AND '.join(where_parts)}" if where_parts else ""

    if not paging.wants_page(limit, cursor, offset):
        async with session_scope() as s:
            rows = (
                await s.execute(
                    text(_SUB_SELECT.format(extra="")
                         + f" {where} ORDER BY {paging.order_sql(keys)}"),
                    params,
                )
            ).mappings().all()
        return [shown(dict(r)) for r in rows]

    lim = limit or paging.DEFAULT_LIMIT
    page_where = where
    if cursor is not None:
        after = paging.keyset_where(keys, cursor, sort, params)
        page_where = f"{where} AND {after}" if where else f"WHERE {after}"
    params.update({"limit": lim + 1, "offset": 0 if cursor is not None else (offset or 0)})
    async with session_scope() as s:
        total = int((await s.execute(
            text(f"SELECT COUNT(*) FROM podcast_subscriptions sub {where}"),
            params)).scalar_one())
        rows = (
            await s.execute(
                text(_SUB_SELECT.format(extra=", " + paging.key_columns(keys))
                     + f" {page_where} ORDER BY {paging.order_sql(keys)}"
                     " LIMIT :limit OFFSET :offset"),
                params,
            )
        ).mappings().all()
    page, has_more, nxt = paging.db_page_dicts(rows, keys, limit=lim, sort=sort)
    return {
        "items": [shown(r) for r in page],
        **paging.page_fields(total=total, limit=lim, has_more=has_more, next_cursor=nxt,
                             offset=None if cursor is not None else (offset or 0)),
    }


@router.post("/subscriptions", dependencies=[Depends(require_device)])
async def subscribe(req: SubscribeRequest, request: Request) -> dict[str, Any]:
    """Subscribe by RSS URL, or by name via iTunes discovery (network).

    Device tier: ``X-Device-Token`` or an admin Bearer. The feed URL —
    typed in or returned by discovery — must be an http(s) URL outside
    the house's own address space.

    The show's artwork — the directory's, for a name lookup or a feed a
    discovery search returned in this process — is stored as the source
    and fetched in the background; the response's ``artwork`` is the
    server path once it is in (usually null here)."""
    feed_url = (req.feed_url or "").strip()
    title = None
    artwork = None
    if not feed_url and req.query:
        if egress.internet_turned_off():
            raise egress.http_exception("podcast search")
        feed_url, title, artwork = await _itunes_lookup(req.query.strip())
        if not feed_url:
            raise HTTPException(status_code=404, detail=f"no podcast found for {req.query!r}")
    if not feed_url:
        raise HTTPException(status_code=400, detail="feed_url or query required")
    feed_url = await _checked_feed_url(feed_url)
    await _refuse_what_is_not_a_feed(feed_url, request)
    if artwork is None:
        artwork = podcast_artwork.discovered_artwork_for(feed_url)

    async with session_scope() as s:
        row = (
            await s.execute(
                text(
                    """
                    INSERT INTO podcast_subscriptions (feed_url, title, keep_n, artwork)
                    VALUES (:url, :title, :keep, :artwork)
                    ON CONFLICT (feed_url) DO UPDATE
                       SET keep_n = EXCLUDED.keep_n,
                           artwork = COALESCE(podcast_subscriptions.artwork, EXCLUDED.artwork)
                    RETURNING id, feed_url, title, keep_n, artwork
                    """
                ),
                {"url": feed_url, "title": title, "keep": req.keep_n, "artwork": artwork},
            )
        ).mappings().first()
        await s.execute(text("SELECT pg_notify('podcasts_changed', 'subscribe')"))
    out = dict(row)
    if out.get("artwork"):
        podcast_artwork.schedule_ensure(out["id"], out["artwork"])
    out["artwork"] = podcast_artwork.api_path(out["id"], out["artwork"]) if out.get("artwork") else None
    return out


@router.delete(
    "/subscriptions/{sub_id}",
    # Device tier, like the subscribe it undoes.
    dependencies=[Depends(require_device)],
)
async def unsubscribe(sub_id: int) -> dict[str, bool]:
    async with session_scope() as s:
        result = await s.execute(
            text("DELETE FROM podcast_subscriptions WHERE id = :id"), {"id": sub_id}
        )
        await s.execute(text("SELECT pg_notify('podcasts_changed', 'unsubscribe')"))
    if (result.rowcount or 0) == 0:
        raise HTTPException(status_code=404, detail=f"subscription {sub_id} not found")
    podcast_artwork.forget(sub_id)
    return {"deleted": True}


@router.get("/subscriptions/{sub_id}/artwork")
async def subscription_artwork(sub_id: int) -> FileResponse:
    """The show's artwork as the server stored it (JPEG, PNG, WebP or
    GIF), or 404. Open, like episode audio: an ``<img>`` can't send
    headers, and it is only the show's cover."""
    path = podcast_artwork.cached_file(sub_id)
    content_type = podcast_artwork.cached_content_type(sub_id)
    if path is None or content_type is None:
        raise HTTPException(status_code=404, detail="no artwork stored for this subscription")
    return FileResponse(
        path,
        media_type=content_type,
        headers={"Cache-Control": ARTWORK_CACHE_CONTROL},
    )


EpisodeSort = Literal["newest", "oldest"]
# Undated episodes last either way, as they always were; ``id`` makes the
# key unique (paging.py).
_EP_SORT_KEYS: dict[str, list[SortKey]] = {
    "newest": [SortKey("published_at", desc=True, nulls_last=True, kind="ts"),
               SortKey("id", desc=True, kind="int")],
    "oldest": [SortKey("published_at", nulls_last=True, kind="ts"), SortKey("id", kind="int")],
}
_EP_COLUMNS = """id, subscription_id, guid, title, description,
                 published_at, duration_sec, chapters, download_status,
                 downloaded_at, file_path, (file_path IS NOT NULL) AS has_file"""
# The asking listener's place in each episode (the same (device, person) slot
# the resume position uses). A correlated subquery, not a join: the paging
# keys name bare columns that a joined table would make ambiguous.
_EP_POSITION_COLUMNS = """,
    (SELECT pp.position_sec FROM playback_positions pp
      WHERE pp.item_type = :pp_type AND pp.item_id = podcast_episodes.id
        AND pp.device_id = :pp_dev
        AND pp.person_id IS NOT DISTINCT FROM CAST(:pp_pid AS BIGINT)) AS position_sec"""
_EP_NO_POSITION_COLUMNS = ", CAST(NULL AS INTEGER) AS position_sec"


def _episode_row(r: Any) -> dict[str, Any]:
    d = dict(r)
    # Clients need the extension to name a save-to-device file, but the
    # server path itself stays private.
    fp = d.pop("file_path")
    d["file_ext"] = Path(fp).suffix.lower() if fp else None
    return d


@router.get("/subscriptions/{sub_id}/episodes")
async def list_episodes(
    request: Request,
    sub_id: int,
    q: Optional[str] = Query(None, max_length=200,
                             description="Case-insensitive substring of the episode title"),
    downloaded: Optional[bool] = Query(
        None, description="true → only episodes with a file here; false → only those without"),
    sort: EpisodeSort = Query("newest", description="newest (default) · oldest"),
    device_id: Optional[str] = Query(
        None, max_length=200,
        description="With this, each row carries the listener's place (position_sec) "
                    "for that device (and person_id); without it position_sec is null"),
    person_id: Optional[int] = Query(None, description="The person listening, with device_id"),
    limit: Optional[int] = paging.limit_query(),
    cursor: Optional[str] = paging.cursor_query(),
    offset: Optional[int] = paging.offset_query(),
) -> Any:
    """One show's episodes, newest first by default. Paged when ``limit`` /
    ``cursor`` / ``offset`` is sent (``{items, total, …}``, paging.py — a
    long back catalogue no longer arrives in one answer); the bare list, as
    before, for a client that sends none of them. The list is open; a
    listener's place (``device_id``/``person_id``) is the household's read,
    so without a device-tier credential ``position_sec`` stays null."""
    keys = _EP_SORT_KEYS[sort]
    params: dict[str, Any] = {"sid": sub_id}
    if device_id:
        try:
            await require_device_read(request)
        except HTTPException:
            device_id = None
    if device_id:
        cols = _EP_COLUMNS + _EP_POSITION_COLUMNS
        params.update({"pp_type": sa.ITEM_PODCAST, "pp_dev": device_id, "pp_pid": person_id})
    else:
        cols = _EP_COLUMNS + _EP_NO_POSITION_COLUMNS
    where_parts = ["subscription_id = :sid"]
    if q and q.strip():
        where_parts.append("title ILIKE :q")
        params["q"] = f"%{q.strip()}%"
    if downloaded is not None:
        where_parts.append("file_path IS NOT NULL" if downloaded else "file_path IS NULL")
    where = "WHERE " + " AND ".join(where_parts)

    if not paging.wants_page(limit, cursor, offset):
        async with session_scope() as s:
            rows = (
                await s.execute(
                    text(f"SELECT {cols} FROM podcast_episodes {where}"
                         f" ORDER BY {paging.order_sql(keys)}"),
                    params,
                )
            ).mappings().all()
        return [_episode_row(r) for r in rows]

    lim = limit or paging.DEFAULT_LIMIT
    page_where = where
    if cursor is not None:
        page_where = f"{where} AND {paging.keyset_where(keys, cursor, sort, params)}"
    params.update({"limit": lim + 1, "offset": 0 if cursor is not None else (offset or 0)})
    async with session_scope() as s:
        total = int((await s.execute(
            text(f"SELECT COUNT(*) FROM podcast_episodes {where}"), params)).scalar_one())
        rows = (
            await s.execute(
                text(
                    f"SELECT {cols}, {paging.key_columns(keys)} FROM podcast_episodes"
                    f" {page_where} ORDER BY {paging.order_sql(keys)}"
                    " LIMIT :limit OFFSET :offset"
                ),
                params,
            )
        ).mappings().all()
    page, has_more, nxt = paging.db_page_dicts(rows, keys, limit=lim, sort=sort)
    return {
        "items": [_episode_row(r) for r in page],
        **paging.page_fields(total=total, limit=lim, has_more=has_more, next_cursor=nxt,
                             offset=None if cursor is not None else (offset or 0)),
    }


# ─── Discovery (network) ────────────────────────────────────────────────
@router.get(
    "/discover",
    # Device tier (WEB-18): every call makes the server fetch Apple's
    # search with the caller's term and mints artwork keys into the bounded
    # discovered-feed map — the same "the server goes and fetches" class as
    # subscribe and poll. The artwork route below stays open for the <img>.
    dependencies=[Depends(require_device)],
)
async def discover(q: str = Query(..., min_length=1)) -> list[dict[str, Any]]:
    """iTunes Search podcast discovery (keyless, rate-limited). Each
    result's ``artwork`` is a server path for a thumbnail the server
    fetches on first request (a key minted here), never iTunes' URL."""
    if egress.internet_turned_off():
        raise egress.http_exception("podcast search")
    try:
        async with egress.async_client(timeout=8.0) as client:
            r = await client.get(
                "https://itunes.apple.com/search",
                params={"term": q, "media": "podcast", "limit": 15},
            )
            r.raise_for_status()
            data = r.json()
    except Exception as e:
        log.warning("podcast discovery failed for %r: %s", q, e)
        raise HTTPException(status_code=502, detail="discovery unavailable (offline?)")
    out = []
    for it in data.get("results", []):
        feed_url = it.get("feedUrl")
        # A directory hit is only useful if we could fetch it: hide the
        # ones subscribe would refuse rather than offering a dead button.
        if feed_url and net_safety.is_safe_outbound_url(
            feed_url, require_resolution=False
        ):
            # The big image is what a subscribe stores; the small one is
            # the list's thumbnail.
            podcast_artwork.remember_discovered(
                feed_url, it.get("artworkUrl600") or it.get("artworkUrl100"),
            )
            out.append({
                "title": it.get("collectionName"),
                "author": it.get("artistName"),
                "artwork": podcast_artwork.discover_api_path(
                    it.get("artworkUrl100") or it.get("artworkUrl600")
                ),
                "feed_url": feed_url,
            })
    return out


@router.get("/discover/artwork/{key}")
async def discover_artwork(key: str) -> Response:
    """A discovery result's thumbnail, for a key a ``/discover`` answer in
    this process minted; 404 for any other key (the server never fetches a
    URL a client chose). With internet access turned off only an image
    already stored is served."""
    cached = podcast_artwork.discover_cached(key)
    if cached is None:
        if egress.internet_turned_off():
            raise egress.http_exception("podcast artwork")
        cached = await podcast_artwork.discover_artwork(key)
    if cached is None:
        raise HTTPException(status_code=404, detail="no such artwork")
    data, content_type = cached
    return Response(
        content=data,
        media_type=content_type,
        headers={"Cache-Control": ARTWORK_CACHE_CONTROL},
    )


async def _itunes_lookup(name: str) -> tuple[Optional[str], Optional[str], Optional[str]]:
    """(feedUrl, collectionName, artworkUrl600) of the top iTunes hit."""
    try:
        async with egress.async_client(timeout=8.0) as client:
            r = await client.get(
                "https://itunes.apple.com/search",
                params={"term": name, "media": "podcast", "limit": 1},
            )
            r.raise_for_status()
            data = r.json()
    except Exception as e:
        log.warning("itunes lookup failed for %r: %s", name, e)
        return None, None, None
    results = data.get("results") or []
    if not results:
        return None, None, None
    top = results[0]
    return (
        top.get("feedUrl"),
        top.get("collectionName"),
        top.get("artworkUrl600") or top.get("artworkUrl100"),
    )


# ─── Manual poll trigger ────────────────────────────────────────────────
class PollFailure(BaseModel):
    """One show whose feed couldn't be read on this pass."""

    subscription_id: int
    title: str
    # too_large | not_found | http_error | not_a_feed | unreachable |
    # refused | error
    reason: str
    # The reason in plain words, for a toast ("feed too large").
    message: str


class PollResult(BaseModel):
    polled: int = 0
    new: int = 0
    downloaded: int = 0
    evicted: int = 0
    # Added 2026-11-12: older clients read only the four counts above.
    failed: int = 0
    failures: list[PollFailure] = Field(default_factory=list)


@router.post("/poll", dependencies=[Depends(require_device)], response_model=PollResult)
async def poll_now() -> dict[str, Any]:
    """Run one feed-poll + download + keep-N pass immediately (network).
    The web process runs the poller functions directly against the shared DB
    — the same code the background worker ticks.

    The answer says which shows couldn't be read (``failures``), so a
    "poll now" that read nothing isn't silent.

    Device tier: it makes the server fetch every subscribed feed now."""
    from domovoi.workers.podcast_feed_poller import PodcastFeedPoller

    if egress.internet_turned_off():
        raise egress.http_exception("podcast poll")
    try:
        return await PodcastFeedPoller().tick()
    except Exception as e:
        log.warning("manual podcast poll failed: %s", e)
        # The log has the detail; the answer never carries it (R7-ROUTE-11).
        raise HTTPException(status_code=502, detail="poll failed — see the server's log") from e


# ─── Episode audio (Range) ──────────────────────────────────────────────
@router.get("/episodes/{episode_id}/audio")
async def episode_audio(
    episode_id: int,
    request: Request,
    download: bool = Query(False, description="serve as attachment (save to device)"),
) -> StreamingResponse:
    async with session_scope() as s:
        row = (
            await s.execute(
                text("SELECT file_path, title FROM podcast_episodes WHERE id = :id"),
                {"id": episode_id},
            )
        ).first()
    if row is None:
        raise HTTPException(status_code=404, detail=f"episode {episode_id} not found")
    if not row[0]:
        raise HTTPException(status_code=409, detail="episode not downloaded yet")
    target = _safe_episode_path(row[0])
    name = None
    if download:
        name = safe_download_name(row[1] or target.stem, fallback="episode") + target.suffix.lower()
    return serve_audio_range(target, request, download_name=name)


# ─── Resume positions (per device × person × episode) ───────────────────
@router.get("/positions/{episode_id}", dependencies=[Depends(require_device_read)])
async def get_position(
    episode_id: int,
    device_id: str = Query(...),
    person_id: Optional[int] = Query(None),
) -> dict[str, Any]:
    """A listener's place in an episode. Device tier: it names any person,
    like the audiobook twin (audiobooks.py)."""
    async with session_scope() as s:
        pos = await sa.get_position(
            s, item_type=sa.ITEM_PODCAST, item_id=episode_id,
            device_id=device_id, person_id=person_id,
        )
    return pos or {"position_sec": 0, "speed": 1.0}


@router.post(
    "/positions/{episode_id}",
    # Device tier: a resume position is written by whichever paired
    # client is listening.
    dependencies=[Depends(require_device)],
)
async def save_position(episode_id: int, body: PositionSave) -> dict[str, bool]:
    async with session_scope() as s:
        await sa.upsert_position(
            s, item_type=sa.ITEM_PODCAST, item_id=episode_id,
            device_id=body.device_id, person_id=body.person_id,
            position_sec=body.position_sec, speed=body.speed,
        )
        await s.execute(text("SELECT pg_notify('podcast_positions_changed', :p)"),
                        {"p": str(episode_id)})
    return {"saved": True}
