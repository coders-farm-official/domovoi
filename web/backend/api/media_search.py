"""Search the house's photos and videos by what is in them and when
(1.5.0, design MEDIA-UNDERSTANDING §9; slice 2: words and dates).

* ``GET /api/media/search`` (household, ``require_device_read``):
  ``q`` (what someone typed: words, a kind like "photos", a time like
  "last summer" or "2023"), optional ``kind`` (``image`` | ``video``),
  ``from`` / ``to`` (``YYYY-MM-DD``, the household's days, ``to``
  included), ``limit`` (1-100, default 40) and ``offset`` (or ``cursor``,
  the ``next_cursor`` of the page before: the dashboard's lists that load
  as you scroll, data.js ``usePagedList``), ``sort`` (``best``, the
  default: the ranking below; ``newest`` / ``oldest``: by the date taken).

  Answers ``{"query": {"words", "kind", "when"}, "items": [...], "more",
  "has_more", "next_cursor"}`` (``has_more`` is ``more``; ``next_cursor``
  is null on the last page).
  Each item: ``id``, ``library_id``, ``path``, ``name``, ``kind``,
  ``analysed``, ``taken_at``, ``date_from`` (``photo``: its EXIF date;
  ``file``: the file's time), ``might_show`` (the caption: what the
  picture MIGHT show, a model's words), ``tags``, ``has_text``, ``text``
  (the text found in it, up to 500 characters), ``place`` (the town it
  was taken in, e.g. "Portland, Oregon, United States": only while an
  admin has "Use photo locations" on), ``near_home`` (taken within 10 km
  of the Home location; null when locations are off or no Home location
  is set) and ``score``. "photos from Portland" finds a place by its name;
  "at home" keeps the photos near the Home location.

  **Never a coordinate.** No answer carries a latitude or longitude, and
  the Home location's point is only a parameter of the query. A device an
  admin marked as a shared screen gets ``place`` and ``near_home`` as
  null and no "at home" filter, as Home hides locations there.

  ``might_show``, ``tags`` and ``text`` are untrusted text a model or OCR
  made from a picture: show them as text, never as HTML, and a caption as
  "Might show: ...". The household tier because what is in the family's
  photos (the words on a letter, a caption naming a scene) is household
  content, like its history; the thumbnails stay where they are
  (``/api/images/thumb``).

The parsing and the query are in :mod:`domovoi.media_understanding.search`.

**The words are never logged** (design §8). No line here names them; a
search that fails answers 500 with a log line naming only the error's
kind (a database error's text would hold the words as its parameters);
and the access log's request line has ``q`` blanked for this route at
every log level (``domovoi/log_privacy.py``, ``ALWAYS_BLANK_PATHS``).
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from domovoi.admin_auth import require_device_read
from domovoi.media_understanding import geocode, moments, search, switches
from web.backend.api import devices as devices_api
from web.backend.db import session_scope

log = logging.getLogger(__name__)

router = APIRouter(tags=["media-understanding"])

#: A search is at most this long (what someone types or says).
Q_MAX = 300


def _day(raw: str | None, name: str) -> date | None:
    if raw is None or raw == "":
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        raise HTTPException(status_code=422, detail=f"{name} is a date, YYYY-MM-DD") from None


async def _shared_screen(request: Request, s: Any) -> bool:
    # The caller's own device: devices.caller_device_row.
    device = await devices_api.caller_device_row(s, request)
    return bool(device is not None and device.trusted and device.shared_screen)


@router.get("/api/media/search", dependencies=[Depends(require_device_read)])
async def media_search(
    request: Request,
    q: str = Query("", max_length=Q_MAX),
    kind: str | None = Query(None),
    date_from: str | None = Query(None, alias="from"),
    date_to: str | None = Query(None, alias="to"),
    limit: int = Query(40, ge=1, le=search.LIMIT_MAX),
    offset: int = Query(0, ge=0, le=100_000),
    cursor: str | None = Query(None, max_length=8),
    sort: str = Query("best", pattern="^(best|newest|oldest)$"),
) -> dict[str, Any]:
    from domovoi import household_time

    if kind not in (None, "", "image", "video"):
        raise HTTPException(status_code=422, detail="kind is image or video")
    start_d, end_d = _day(date_from, "from"), _day(date_to, "to")
    if start_d and end_d and end_d < start_d:
        raise HTTPException(status_code=422, detail="to is before from")
    start = household_time.to_utc(datetime(start_d.year, start_d.month, start_d.day)) if start_d else None
    end = None
    if end_d:
        nxt = end_d + timedelta(days=1)
        end = household_time.to_utc(datetime(nxt.year, nxt.month, nxt.day))
    if cursor:
        if not cursor.isdigit() or int(cursor) > 100_000:
            raise HTTPException(status_code=422, detail="cursor is the next_cursor of the page before")
        offset = int(cursor)
    parsed = search.parse_query(q)
    try:
        page = await _search(request, parsed, kind, start, end, limit, offset, sort)
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001 — logged without its text: it holds the words
        log.warning("media search failed: %s", type(e).__name__)
        raise HTTPException(status_code=500, detail="the search failed") from None
    home_known = page.pop("_at_home")
    nxt = str(offset + len(page["items"])) if page["more"] else None
    return {"query": {"words": parsed.words, "kind": kind or parsed.kind, "when": parsed.when,
                      "at_home": bool(parsed.at_home and home_known)}, **page,
            "has_more": page["more"], "next_cursor": nxt}


async def _search(request: Request, parsed: Any, kind: str | None, start: Any, end: Any,
                  limit: int, offset: int, sort: str = "best") -> dict[str, Any]:
    from domovoi import home_location

    async with session_scope() as s:
        shared = await _shared_screen(request, s)
        sw = await switches.read(s)
        home = None
        if not shared and sw["places"]:
            home = geocode.home_point(await home_location.load(s))
        # A shared screen searches without the places too, not only sees
        # none: a town's name must not find the pictures taken there.
        page = await search.search(s, parsed, kind=kind or None, start=start, end=end, limit=limit,
                                   offset=offset, home=home, places=not shared, understood=bool(sw["enabled"]),
                                   towns=bool(sw["places"]), sort=sort)
        if shared:
            for h in page["items"]:
                h["place"] = h["near_home"] = None
        # Understanding off (owner, 2026-12-03): what a model or OCR worked
        # out before is hidden, not shown stale.
        if not sw["enabled"]:
            for h in page["items"]:
                h.update(might_show=None, tags=[], has_text=None, text=None)
        # A video hit opens at the moment that matched (transcript line or
        # keyframe); with understanding off nothing matched there.
        if sw["enabled"]:
            await moments.add_moments(s, page["items"], parsed.words)
    page["_at_home"] = home is not None
    return page
