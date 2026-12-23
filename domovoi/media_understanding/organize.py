"""Photos organizing (1.6.0, design note PHOTOS-ORGANIZE; owner spec
2026-12-03): the Timeline, Favorites, Albums, Places, Memories ("On this
day") and More like this. The routes and their tiers are in
web/backend/api/photos_organize.py; this module holds the queries.

**Who is asking** (:class:`Viewer`): ``person_id`` is the person a proven,
non-shared device belongs to (``chat_memory.device_person`` "linked"),
else None; ``shared`` a shared screen; ``admin`` an admin Bearer. Every
album query goes through :func:`visible_sql`: a household album
(``private_to IS NULL``) or the caller's OWN private one. Nobody else sees
a private album, the admin included (the owner's rule: faces and places
give the admin management powers, not reading powers over one person's
things). Album privacy hides the ALBUM (its name, cover and which photos
are in it); the photos themselves stay in Pictures for everyone at home.

**Never a coordinate**, as in search: a place is its town's name, "at
home" is worked out inside the query with the Home point as a parameter.

**The date.** ``WHEN_SQL`` (search.py): the date taken, else the file's
time. Months and "On this day" are the household's days
(:mod:`domovoi.household_time`), turned into UTC boundaries here, so the
database never needs the zone's name.

**Photos only** (owner, 2026-12-06): every view here (Timeline, months,
Favorites, albums and their covers, Places, Memories, More like this) is
``kind = 'image'``. Videos, phone camera clips included, live on the
Videos page. A heart or album row left on a video from before this rule
is simply never shown (no migration).

**Files in their grace period** (``missing_since``: not seen at the last
walk) are left out of every view. A file that is deleted leaves every
album and Favorites by the ``ON DELETE CASCADE`` of V105.
"""

from __future__ import annotations

import base64
import json
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy import text

from domovoi.media_understanding import search

WHEN_SQL = search.WHEN_SQL

#: Timeline, Favorites, album and place pages.
PAGE_DEFAULT = 40
PAGE_MAX = 100
#: More like this: a page, and the most it ever shows (owner: up to 30, Load more, no repeats).
SIMILAR_PAGE = 30
SIMILAR_SEEN_MAX = 300
#: More like this reads at most this many candidates per signal.
SIMILAR_BRANCH_CAP = 2000
#: A candidate needs at least one real link.
SIMILAR_MIN_SCORE = 300
#: Memories: photos shown per year, and a "See all" day's cap.
MEMORIES_PER_YEAR = 12
MEMORIES_DAY_MAX = 200
#: Albums: name length, and photos added or removed in one call.
ALBUM_NAME_MAX = 80
ALBUM_BATCH_MAX = 500
SETTINGS_KEY = "photos"

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
ONE_US = timedelta(microseconds=1)


class BadCursor(ValueError):
    """A cursor this server didn't make (or one past its cap)."""


@dataclass(frozen=True)
class Viewer:
    person_id: int | None = None
    shared: bool = False
    admin: bool = False
    #: "Recognize faces" and "Use photo locations" as they are now.
    faces_on: bool = False
    places_on: bool = False
    #: "Understand photos and videos": off, no caption, tag or text is
    #: shown, even one worked out before (owner, 2026-12-03: hidden).
    understanding: bool = True
    #: The person is marked as a child (V102): never shares, sends or
    #: accepts with friend houses, and never adds to a shared album.
    child: bool = False

    @property
    def places(self) -> bool:
        """Places may be shown and used: locations on, not a shared screen."""
        return self.places_on and not self.shared

    @property
    def can_change(self) -> bool:
        """May make albums and add or take photos out of household ones
        (owner, 2026-12-03): a person on their own linked phone or browser,
        or an admin; never a shared screen or an unlinked browser."""
        return not self.shared and (self.person_id is not None or self.admin)

    @property
    def people(self) -> bool:
        return self.faces_on and not self.shared


def visible_sql(alias: str = "a") -> str:
    """An album the caller may see: the household's, or their own private
    one (``:me``: their person id, or -1 for nobody)."""
    return f"({alias}.private_to IS NULL OR {alias}.private_to = :me)"


def me_param(v: Viewer) -> int:
    return int(v.person_id) if v.person_id is not None else -1


# ─── cursors ──────────────────────────────────────────────────────────────


def encode_when_cursor(when: datetime, item_id: int) -> str:
    """``"<epoch microseconds>.<id>"``: a keyset on (date, id), exact to the
    microsecond (no float)."""
    us = (when.astimezone(timezone.utc) - EPOCH) // ONE_US
    return f"{us}.{int(item_id)}"


def decode_when_cursor(raw: str) -> tuple[datetime, int]:
    try:
        us_s, id_s = raw.split(".", 1)
        us, item_id = int(us_s), int(id_s)
    except (ValueError, AttributeError):
        raise BadCursor("not a Timeline cursor") from None
    if item_id < 1 or not -(2 ** 62) < us < 2 ** 62:
        raise BadCursor("not a Timeline cursor")
    try:
        return EPOCH + timedelta(microseconds=us), item_id
    except OverflowError:
        raise BadCursor("not a Timeline cursor") from None


def encode_seen(ids: list[int]) -> str:
    """The ids More like this has already shown: sorted, delta-encoded as
    unsigned varints, base64url without padding."""
    out = bytearray()
    prev = 0
    for i in sorted(set(int(x) for x in ids)):
        d = i - prev
        prev = i
        while True:
            b = d & 0x7F
            d >>= 7
            if d:
                out.append(b | 0x80)
            else:
                out.append(b)
                break
    return base64.urlsafe_b64encode(bytes(out)).decode("ascii").rstrip("=")


def decode_seen(raw: str) -> list[int]:
    """:func:`encode_seen` read back. Refuses anything malformed, a zero
    step (a repeated id), an id past 2^53, or more than the cap."""
    if not raw:
        return []
    if len(raw) > 4096:
        raise BadCursor("the cursor is too long")
    if raw.strip("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"):
        raise BadCursor("not a More like this cursor")
    try:
        data = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
    except (ValueError, TypeError):
        raise BadCursor("not a More like this cursor") from None
    ids: list[int] = []
    cur = 0
    shift = 0
    acc = 0
    for b in data:
        acc |= (b & 0x7F) << shift
        if b & 0x80:
            shift += 7
            if shift > 56:
                raise BadCursor("not a More like this cursor")
            continue
        if acc == 0:
            raise BadCursor("not a More like this cursor")
        cur += acc
        if cur > 2 ** 53:
            raise BadCursor("not a More like this cursor")
        ids.append(cur)
        if len(ids) > SIMILAR_SEEN_MAX:
            raise BadCursor("the cursor holds more than the most More like this shows")
        acc = 0
        shift = 0
    if shift:
        raise BadCursor("not a More like this cursor")
    return ids


# ─── the household's days as UTC instants ────────────────────────────────


def local_day_start(d: date) -> datetime:
    from domovoi import household_time

    return household_time.to_utc(datetime(d.year, d.month, d.day))


def month_end(year: int, month: int) -> datetime:
    """The first instant AFTER that month, on the household's clock."""
    nxt = date(year + (month == 12), 1 if month == 12 else month + 1, 1)
    return local_day_start(nxt)


# ─── one row as an answer ────────────────────────────────────────────────


def _select(v: Viewer) -> str:
    place = "m.place_name" if v.places else "NULL AS place_name"
    words = ("f.caption, f.tags, f.has_text, f.ocr_text " if v.understanding else
             "NULL::text AS caption, NULL::text[] AS tags, NULL::boolean AS has_text, NULL::text AS ocr_text ")
    return (f"SELECT m.id, m.library_id, m.rel_path, m.kind, m.state, m.taken_at, m.mtime, m.size_bytes, {place}, "
            f"{WHEN_SQL} AS taken, 0 AS score, NULL::boolean AS near_home, "
            + words +
            "FROM media_items m "
            "LEFT JOIN media_frames f ON f.item_id = m.id AND f.idx = 0 AND f.at_s IS NULL ")


def _hit(r: Any) -> dict[str, Any]:
    out = search.hit(r)
    out.pop("score", None)
    out.pop("near_home", None)
    return out


async def _page(s: Any, v: Viewer, *, joins: str = "", where: list[str] | None = None,
                params: dict[str, Any] | None = None, cursor: str | None = None,
                before: datetime | None = None, total_before: datetime | None = None,
                after: datetime | None = None, oldest: bool = False,
                limit: int = PAGE_DEFAULT) -> dict[str, Any]:
    """One page in Timeline order (date taken newest first, then id; or
    ``oldest`` first),
    keyed on the last row shown, so new arrivals never shift a page.
    Photos only, always: no caller can ask for a video.
    ``total``: how many the whole list holds (from ``total_before`` on: a
    month jump's list; ``after`` likewise for an oldest-first one), so
    "showing 69 of 1,204" is true on every page."""
    limit = max(1, min(int(limit), PAGE_MAX))
    p: dict[str, Any] = dict(params or {})
    # A HEIC with its JPEG copy shows once: as the JPEG (V112).
    w = ["m.missing_since IS NULL", "m.kind = 'image'", "m.paired_jpeg_id IS NULL", *(where or [])]
    tw = list(w)
    tp = dict(p)
    edge = total_before if total_before is not None else before
    if edge is not None:
        tw.append(f"{WHEN_SQL} < :t_before")
        tp["t_before"] = edge
    if after is not None:
        tw.append(f"{WHEN_SQL} >= :t_after")
        tp["t_after"] = after
    total = int((await s.execute(text(
        "SELECT count(*) FROM media_items m " + joins + "WHERE " + " AND ".join(f"({x})" for x in tw)),
        tp)).scalar() or 0)
    if cursor:
        c_when, c_id = decode_when_cursor(cursor)
        w.append(f"({WHEN_SQL}, m.id) {'>' if oldest else '<'} (:c_when, :c_id)")
        p.update(c_when=c_when, c_id=c_id)
    if before is not None:
        w.append(f"{WHEN_SQL} < :before")
        p["before"] = before
    if after is not None and not cursor:
        w.append(f"{WHEN_SQL} >= :after")
        p["after"] = after
    p["limit"] = limit + 1
    way = "ASC" if oldest else "DESC"
    sql = (_select(v) + joins + "WHERE " + " AND ".join(f"({x})" for x in w)
           + f" ORDER BY {WHEN_SQL} {way}, m.id {way} LIMIT :limit")
    rows = (await s.execute(text(sql), p)).mappings().all()
    more = len(rows) > limit
    rows = rows[:limit]
    nxt = encode_when_cursor(rows[-1]["taken"], rows[-1]["id"]) if more and rows else None
    return {"items": [_hit(r) for r in rows], "has_more": more, "next_cursor": nxt, "total": total}


async def timeline(s: Any, v: Viewer, *, cursor: str | None = None,
                   month: tuple[int, int] | None = None, limit: int = PAGE_DEFAULT,
                   oldest: bool = False) -> dict[str, Any]:
    """``month`` jumps there: newest first from that month's end back, or
    ``oldest`` first from its start on."""
    if oldest:
        # Before 1900 there are no photos, and the first year's January has
        # no UTC instant east of Greenwich.
        start = local_day_start(date(month[0], month[1], 1)) if month and month[0] >= 1900 else None
        return await _page(s, v, cursor=cursor, after=start, oldest=True, limit=limit)
    edge = month_end(*month) if month else None
    return await _page(s, v, cursor=cursor, before=None if cursor else edge, total_before=edge,
                       limit=limit)


async def months(s: Any) -> list[dict[str, int]]:
    """``[{year, month, count}]`` of photos, newest first, on the
    household's clock: the month boundaries are worked out here and
    bucketed in SQL."""
    from domovoi import household_time

    kw = "AND kind = 'image' AND paired_jpeg_id IS NULL "
    p: dict[str, Any] = {}
    lo, hi = (await s.execute(text(
        f"SELECT min(coalesce(taken_at, to_timestamp(mtime))), max(coalesce(taken_at, to_timestamp(mtime))) "
        f"FROM media_items WHERE missing_since IS NULL {kw}"), p)).first()
    if lo is None:
        return []
    first = household_time.to_local(lo)
    last = household_time.to_local(hi)
    y0 = max(first.year, last.year - 300)
    bounds: list[datetime] = []
    labels: list[tuple[int, int]] = []
    y, mo = y0, (first.month if y0 == first.year else 1)
    while (y, mo) <= (last.year, last.month):
        bounds.append(local_day_start(date(y, mo, 1)))
        labels.append((y, mo))
        y, mo = (y + 1, 1) if mo == 12 else (y, mo + 1)
    bounds.append(local_day_start(date(y, mo, 1)))
    rows = (await s.execute(text(
        f"SELECT width_bucket(coalesce(taken_at, to_timestamp(mtime)), CAST(:b AS timestamptz[])) AS k, "
        f"count(*) AS n FROM media_items WHERE missing_since IS NULL {kw} GROUP BY 1"),
        {**p, "b": bounds})).all()
    counts = {int(k): int(n) for k, n in rows}
    out = []
    for i, (yy, mm) in enumerate(labels, start=1):
        n = counts.get(i, 0)
        if i == 1:
            n += counts.get(0, 0)     # older than the 300 years shown: the first month
        if n:
            out.append({"year": yy, "month": mm, "count": n})
    out.reverse()
    return out


# ─── favorites ────────────────────────────────────────────────────────────


async def item_exists(s: Any, item_id: int) -> bool:
    return (await s.execute(text("SELECT 1 FROM media_items WHERE id = :i AND missing_since IS NULL"),
                            {"i": item_id})).first() is not None


async def item_kind(s: Any, item_id: int) -> str | None:
    """``'image'``, ``'video'``, or None when there is no such file here."""
    return (await s.execute(text("SELECT kind FROM media_items WHERE id = :i AND missing_since IS NULL"),
                            {"i": item_id})).scalar()


async def video_ids(s: Any, ids: list[int]) -> list[int]:
    """The ids among ``ids`` that are videos: photos only go in albums."""
    return [int(x) for x in (await s.execute(text(
        "SELECT id FROM media_items WHERE id = ANY(CAST(:ids AS bigint[])) AND kind <> 'image' ORDER BY id"),
        {"ids": ids})).scalars().all()]


# Favorites are each person's own (owner, 2026-12-03): a heart is
# (person, photo). Only a linked phone or browser hearts; the household
# (never a guest or a shared screen) sees who liked a photo and can list
# "Liked by <person>".


async def person_name(s: Any, person_id: int) -> str | None:
    return (await s.execute(text("SELECT name FROM people WHERE id = :p"), {"p": person_id})).scalar()


async def favorites(s: Any, v: Viewer, person_id: int, *, cursor: str | None = None,
                    limit: int = PAGE_DEFAULT) -> dict[str, Any]:
    return await _page(s, v, joins="JOIN photo_favorites pf ON pf.item_id = m.id AND pf.person_id = :liker ",
                       params={"liker": person_id}, cursor=cursor, limit=limit)


async def set_favorite(s: Any, person_id: int, item_id: int, on: bool) -> None:
    if on:
        await s.execute(text("INSERT INTO photo_favorites (person_id, item_id) VALUES (:p, :i) "
                             "ON CONFLICT DO NOTHING"), {"p": person_id, "i": item_id})
    else:
        await s.execute(text("DELETE FROM photo_favorites WHERE person_id = :p AND item_id = :i"),
                        {"p": person_id, "i": item_id})


async def is_favorite(s: Any, person_id: int | None, item_id: int) -> bool:
    if person_id is None:
        return False
    return (await s.execute(text("SELECT 1 FROM photo_favorites WHERE person_id = :p AND item_id = :i"),
                            {"p": person_id, "i": item_id})).first() is not None


async def liked_by(s: Any, item_id: int) -> list[dict[str, Any]]:
    """Who at home liked a photo (household eyes only: the routes leave it
    out for a shared screen)."""
    rows = (await s.execute(text(
        "SELECT p.id, p.name FROM photo_favorites f JOIN people p ON p.id = f.person_id "
        "WHERE f.item_id = :i ORDER BY lower(p.name), p.id"), {"i": item_id})).all()
    return [{"id": int(r[0]), "name": r[1]} for r in rows]


async def likers(s: Any) -> list[dict[str, Any]]:
    """Everyone who has liked something, with how many (files in their
    grace period not counted): the "Liked by" list."""
    rows = (await s.execute(text(
        "SELECT p.id, p.name, count(*) FROM photo_favorites f JOIN people p ON p.id = f.person_id "
        "JOIN media_items m ON m.id = f.item_id AND m.missing_since IS NULL AND m.kind = 'image' "
        "AND m.paired_jpeg_id IS NULL GROUP BY p.id, p.name ORDER BY lower(p.name), p.id"))).all()
    return [{"id": int(r[0]), "name": r[1], "count": int(r[2])} for r in rows]


# ─── excluded folders: memberships kept aside by path ────────────────────


async def park_under(s: Any, where: str, params: dict[str, Any]) -> None:
    """Before a folder's rows go because it was EXCLUDED: keep its files'
    album memberships and hearts by (library, path) (``where`` /
    ``params``: catalog._where_under over ``media_items``)."""
    sub = f"SELECT id, library_id, rel_path, size_bytes, fingerprint FROM media_items WHERE {where}"
    await s.execute(text(
        "INSERT INTO photo_parked (library_id, rel_path, size_bytes, fingerprint, album_id, added_at) "
        f"SELECT m.library_id, m.rel_path, m.size_bytes, m.fingerprint, ai.album_id, ai.added_at FROM ({sub}) m "
        "JOIN photo_album_items ai ON ai.item_id = m.id ON CONFLICT DO NOTHING"), params)
    await s.execute(text(
        "INSERT INTO photo_parked (library_id, rel_path, size_bytes, fingerprint, person_id, added_at) "
        f"SELECT m.library_id, m.rel_path, m.size_bytes, m.fingerprint, f.person_id, f.added_at FROM ({sub}) m "
        "JOIN photo_favorites f ON f.item_id = m.id ON CONFLICT DO NOTHING"), params)


async def relink_parked(s: Any, lib: Any, new: dict[str, tuple[int, float, str]], *, complete: bool,
                        bucket: Any = None) -> int:
    """Files the walker just listed (``new``: rel path -> (size, mtime,
    kind)) that are the same files as parked ones: their albums and hearts
    come back. The same file means the same size, then the same
    fingerprint (``ratelimit.fingerprint``, as the walker's move detection),
    at the parked path or anywhere in the library (moved while excluded);
    a parked row never fingerprinted needs the same path and size. A
    different file saved under a parked name never inherits anything.

    After a ``complete`` walk, parked rows whose path is no longer in an
    excluded folder and that matched nothing are dropped (the file is
    gone). Returns how many memberships and hearts came back."""
    from domovoi.media_understanding import ratelimit

    parked = (await s.execute(text(
        "SELECT id, rel_path, size_bytes, fingerprint, album_id, person_id, added_at FROM photo_parked "
        "WHERE library_id = :l"), {"l": lib.id})).mappings().all()
    n = 0
    if parked and new:
        by_size: dict[int, list[dict[str, Any]]] = {}
        for r in parked:
            by_size.setdefault(int(r["size_bytes"]), []).append(dict(r))
        wanted = [rel for rel, v in new.items() if int(v[0]) in by_size]
        ids = dict((await s.execute(text(
            "SELECT rel_path, id FROM media_items WHERE library_id = :l AND rel_path = ANY(:r)"),
            {"l": lib.id, "r": wanted})).all()) if wanted else {}
        for rel in wanted:
            item_id = ids.get(rel)
            cands = by_size.get(int(new[rel][0])) or []
            if item_id is None or not cands:
                continue
            fp = None
            if any(c["fingerprint"] for c in cands):
                try:
                    fp = await ratelimit.fingerprint(lib.root / rel, bucket=bucket)
                except OSError:
                    fp = None
            hits = [c for c in cands
                    if (c["fingerprint"] and fp is not None and c["fingerprint"] == fp)
                    or (not c["fingerprint"] and c["rel_path"] == rel)]
            if not hits:
                continue
            for c in hits:
                cands.remove(c)
                if c["album_id"] is not None:
                    r = await s.execute(text(
                        "INSERT INTO photo_album_items (album_id, item_id, added_at) VALUES (:a, :i, :t) "
                        "ON CONFLICT DO NOTHING"), {"a": c["album_id"], "i": item_id, "t": c["added_at"]})
                    if r.rowcount:
                        # Back in an album shared with a friend house: the
                        # album's sync passes it over. It goes only when
                        # someone who may share adds it through the album
                        # (R8F: a restore is not a share).
                        await s.execute(text(
                            "INSERT INTO friend_shared_album_skips (space_id, item_id, why) "
                            "SELECT sp.id, :i, 'refused' FROM friend_houses_spaces sp WHERE sp.local_album_id = :a "
                            "AND sp.kind = 'album' AND sp.origin = 'us' AND sp.state = 'active' "
                            "ON CONFLICT DO NOTHING"), {"a": c["album_id"], "i": item_id})
                else:
                    r = await s.execute(text(
                        "INSERT INTO photo_favorites (person_id, item_id, added_at) VALUES (:p, :i, :t) "
                        "ON CONFLICT DO NOTHING"), {"p": c["person_id"], "i": item_id, "t": c["added_at"]})
                n += int(r.rowcount or 0)
            await s.execute(text("DELETE FROM photo_parked WHERE id = ANY(:ids)"),
                            {"ids": [int(c["id"]) for c in hits]})
            if fp is not None:
                await s.execute(text(
                    "UPDATE media_items SET fingerprint = :f WHERE id = :i AND fingerprint IS NULL"),
                    {"f": fp, "i": item_id})
    if parked and complete:
        await s.execute(text(
            "DELETE FROM photo_parked pk WHERE pk.library_id = :l AND NOT EXISTS ("
            "SELECT 1 FROM media_excluded e WHERE e.library_id = pk.library_id AND (e.prefix = '' "
            "OR pk.rel_path = e.prefix OR left(pk.rel_path, length(e.prefix) + 1) = e.prefix || '/'))"),
            {"l": lib.id})
    return n


async def drop_parked_under(s: Any, library_id: str, rel: str) -> None:
    """A file or folder deleted for real through Files: anything parked
    under it is gone for good."""
    rel = rel.strip("/")
    if not rel:
        await s.execute(text("DELETE FROM photo_parked WHERE library_id = :l"), {"l": library_id})
        return
    await s.execute(text(
        "DELETE FROM photo_parked WHERE library_id = :l AND (rel_path = :r "
        "OR left(rel_path, length(:r) + 1) = :r || '/')"), {"l": library_id, "r": rel})


# ─── albums ───────────────────────────────────────────────────────────────


def clean_name(raw: Any) -> str:
    if not isinstance(raw, str):
        raise ValueError("an album's name is text")
    name = " ".join("".join(ch if ch.isprintable() else " " for ch in raw).split())
    if not 1 <= len(name) <= ALBUM_NAME_MAX:
        raise ValueError(f"an album's name is 1 to {ALBUM_NAME_MAX} characters")
    return name


def can_change_items(v: Viewer, album: dict[str, Any]) -> bool:
    """Add or take out photos: a private album's owner; a household album:
    :attr:`Viewer.can_change`. Never an album that follows a friend's
    (its photos come from them), and an album shared with a friend house
    only by someone allowed to share (owner question 1: not a child)."""
    if album.get("follows_friend"):
        return False
    if album.get("shared_with") and v.child and not v.admin:
        return False
    if album["private_to"] is not None:
        return not v.shared and v.person_id is not None and album["private_to"] == v.person_id
    return v.can_change


def can_edit(v: Viewer, album: dict[str, Any]) -> bool:
    """Rename, cover, delete: a private album's owner alone; a household
    album's maker (a linked person) or an admin. Never a shared screen."""
    if v.shared:
        return False
    if album["private_to"] is not None:
        return v.person_id is not None and album["private_to"] == v.person_id
    if v.admin:
        return True
    return v.person_id is not None and album["created_by"] == v.person_id


def _album(r: Any, v: Viewer) -> dict[str, Any]:
    a = dict(r)
    out = {"id": int(a["id"]), "name": a["name"], "private": a["private_to"] is not None,
           "count": int(a.get("n") or 0), "can_edit": can_edit(v, a),
           "can_change_items": can_change_items(v, a),
           "mine": v.person_id is not None and a["created_by"] == v.person_id,
           "cover": None,
           # Friend houses (1.6.0, FRIEND-SHARES 1.1): the friend this album
           # follows, and the friends it is shared with (names as this house
           # calls them; only ever shown to people who can see the album).
           "follows": ({"friend_name": a["follows_friend"], "their_title": a["follows_title"]}
                       if a.get("follows_friend") else None),
           "shared_with": list(a.get("shared_with") or []),
           "shared_with_friends": list(a.get("shared_with_friends") or [])}
    if a.get("cover_library_id") is not None:
        out["cover"] = {"id": int(a["cover_id"]), "library_id": a["cover_library_id"],
                        "path": a["cover_rel_path"], "kind": a["cover_kind"]}
    return out


#: The cover: the chosen one when it is a photo still here, else the
#: newest photo in the album (never a video, even one left from before
#: photos only).
_ALBUM_SQL = """
SELECT a.id, a.name, a.private_to, a.created_by, a.updated_at,
       (SELECT count(*) FROM photo_album_items ai JOIN media_items mi ON mi.id = ai.item_id
         WHERE ai.album_id = a.id AND mi.missing_since IS NULL AND mi.kind = 'image'
           AND mi.paired_jpeg_id IS NULL) AS n,
       c.id AS cover_id, c.library_id AS cover_library_id, c.rel_path AS cover_rel_path, c.kind AS cover_kind,
       fol.friend_name AS follows_friend, fol.their_title AS follows_title,
       (SELECT coalesce(array_agg(f.local_name ORDER BY lower(f.local_name)), '{}')
          FROM friend_houses_spaces sp JOIN friend_houses_friends f ON f.id = sp.friend_id
         WHERE sp.local_album_id = a.id AND sp.kind = 'album' AND sp.origin = 'us'
           AND sp.state = 'active') AS shared_with,
       (SELECT coalesce(json_agg(json_build_object('id', f.id, 'name', f.local_name) ORDER BY lower(f.local_name)),
                        '[]'::json)
          FROM friend_houses_spaces sp JOIN friend_houses_friends f ON f.id = sp.friend_id
         WHERE sp.local_album_id = a.id AND sp.kind = 'album' AND sp.origin = 'us'
           AND sp.state = 'active') AS shared_with_friends
  FROM photo_albums a
  LEFT JOIN LATERAL (
       SELECT coalesce(f.local_name, 'A friend house') AS friend_name, coalesce(sp.their_title, sp.title) AS their_title
         FROM friend_houses_spaces sp LEFT JOIN friend_houses_friends f ON f.id = sp.friend_id
        WHERE sp.local_album_id = a.id AND sp.kind = 'album' AND sp.origin = 'them' AND sp.state = 'active'
        LIMIT 1) fol ON true
  LEFT JOIN LATERAL (
       SELECT mi.id, mi.library_id, mi.rel_path, mi.kind FROM media_items mi
        WHERE mi.missing_since IS NULL AND mi.kind = 'image' AND mi.paired_jpeg_id IS NULL
          AND (mi.id = a.cover_item_id OR mi.id IN
              (SELECT item_id FROM photo_album_items WHERE album_id = a.id))
        ORDER BY (mi.id = a.cover_item_id) DESC, coalesce(mi.taken_at, to_timestamp(mi.mtime)) DESC, mi.id DESC
        LIMIT 1) c ON true
"""


async def albums(s: Any, v: Viewer) -> list[dict[str, Any]]:
    rows = (await s.execute(text(_ALBUM_SQL + f"WHERE {visible_sql('a')} ORDER BY lower(a.name), a.id"),
                            {"me": me_param(v)})).mappings().all()
    return [_album(r, v) for r in rows]


async def album(s: Any, v: Viewer, album_id: int) -> dict[str, Any] | None:
    """The album, or None when it doesn't exist OR the caller may not see
    it: the routes answer 404 for both, so an id never says a private
    album is there."""
    r = (await s.execute(text(_ALBUM_SQL + f"WHERE a.id = :a AND {visible_sql('a')}"),
                         {"a": album_id, "me": me_param(v)})).mappings().first()
    if r is None:
        return None
    out = _album(r, v)
    out["_private_to"] = r["private_to"]
    out["_created_by"] = r["created_by"]
    return out


async def create_album(s: Any, v: Viewer, name: str, private: bool) -> int:
    return int((await s.execute(text(
        "INSERT INTO photo_albums (name, private_to, created_by) VALUES (:n, :p, :c) RETURNING id"),
        {"n": name, "p": v.person_id if private else None, "c": v.person_id})).scalar())


async def album_items(s: Any, v: Viewer, album_id: int, *, cursor: str | None = None,
                      limit: int = PAGE_DEFAULT) -> dict[str, Any]:
    return await _page(s, v, joins="JOIN photo_album_items ai ON ai.item_id = m.id AND ai.album_id = :album ",
                       params={"album": album_id}, cursor=cursor, limit=limit)


class AlbumGone(LookupError):
    """The album was deleted while the request was on its way."""


async def lock_album(s: Any, album_id: int) -> None:
    """Hold the album's row for this transaction (a delete waits); AlbumGone
    when it is not there any more."""
    if (await s.execute(text("SELECT 1 FROM photo_albums WHERE id = :a FOR UPDATE"),
                        {"a": album_id})).first() is None:
        raise AlbumGone(album_id)


async def add_items(s: Any, album_id: int, ids: list[int]) -> int:
    await lock_album(s, album_id)
    r = await s.execute(text(
        "INSERT INTO photo_album_items (album_id, item_id) "
        "SELECT :a, id FROM media_items WHERE id = ANY(CAST(:ids AS bigint[])) AND missing_since IS NULL "
        "AND kind = 'image' AND paired_jpeg_id IS NULL ON CONFLICT DO NOTHING"), {"a": album_id, "ids": ids})
    await s.execute(text("UPDATE photo_albums SET updated_at = now() WHERE id = :a"), {"a": album_id})
    return int(r.rowcount or 0)


async def remove_items(s: Any, album_id: int, ids: list[int]) -> int:
    await lock_album(s, album_id)
    r = await s.execute(text(
        "DELETE FROM photo_album_items WHERE album_id = :a AND item_id = ANY(CAST(:ids AS bigint[]))"),
        {"a": album_id, "ids": ids})
    await s.execute(text(
        "UPDATE photo_albums SET cover_item_id = CASE WHEN cover_item_id = ANY(CAST(:ids AS bigint[])) "
        "THEN NULL ELSE cover_item_id END, updated_at = now() WHERE id = :a"), {"a": album_id, "ids": ids})
    return int(r.rowcount or 0)


async def item_albums(s: Any, v: Viewer, item_id: int) -> list[dict[str, Any]]:
    """The albums a photo is in that the caller may see (never another
    person's private one)."""
    rows = (await s.execute(text(
        "SELECT a.id, a.name, a.private_to FROM photo_albums a "
        "JOIN photo_album_items ai ON ai.album_id = a.id AND ai.item_id = :i "
        f"WHERE {visible_sql('a')} ORDER BY lower(a.name), a.id"),
        {"i": item_id, "me": me_param(v)})).mappings().all()
    return [{"id": int(r["id"]), "name": r["name"], "private": r["private_to"] is not None} for r in rows]


# ─── places ───────────────────────────────────────────────────────────────

#: The group of photos with a position but no town within reach.
NO_TOWN = "No town found"


async def places(s: Any, home: tuple[float, float] | None) -> dict[str, Any]:
    """Towns with their photo counts and a cover; "At home" (only when a
    Home location is set); and the photos with a position but no town."""
    from domovoi.media_understanding import geocode

    rows = (await s.execute(text(
        "SELECT DISTINCT ON (m.place_name) m.place_name, count(*) OVER (PARTITION BY m.place_name) AS n, "
        "m.id, m.library_id, m.rel_path, m.kind FROM media_items m "
        "WHERE m.missing_since IS NULL AND m.kind = 'image' AND m.paired_jpeg_id IS NULL "
        "AND m.place_name IS NOT NULL AND m.place_name <> '' "
        f"ORDER BY m.place_name, {WHEN_SQL} DESC, m.id DESC"))).mappings().all()
    towns = [{"name": r["place_name"], "count": int(r["n"]),
              "cover": {"id": int(r["id"]), "library_id": r["library_id"], "path": r["rel_path"],
                        "kind": r["kind"]}} for r in rows]
    towns.sort(key=lambda t: (-t["count"], t["name"].casefold()))
    out: dict[str, Any] = {"places": towns, "at_home": None, "no_town": 0}
    if home is not None:
        n = int((await s.execute(text(
            "SELECT count(*) FROM media_items m WHERE m.missing_since IS NULL AND m.kind = 'image' "
            f"AND m.paired_jpeg_id IS NULL AND {geocode.near_sql('m')}"),
            {"home_lat": home[0], "home_lon": home[1], "home_km": geocode.HOME_KM})).scalar() or 0)
        out["at_home"] = {"count": n}
    out["no_town"] = int((await s.execute(text(
        "SELECT count(*) FROM media_items WHERE missing_since IS NULL AND kind = 'image' AND gps IS NOT NULL "
        "AND paired_jpeg_id IS NULL AND place_name = ''"
    ))).scalar() or 0)
    return out


async def place_items(s: Any, v: Viewer, *, name: str | None = None, at_home: bool = False,
                      no_town: bool = False, home: tuple[float, float] | None = None,
                      cursor: str | None = None, limit: int = PAGE_DEFAULT) -> dict[str, Any]:
    from domovoi.media_understanding import geocode

    if at_home:
        if home is None:
            return {"items": [], "has_more": False, "next_cursor": None, "total": 0}
        return await _page(s, v, where=[geocode.near_sql("m")],
                           params={"home_lat": home[0], "home_lon": home[1], "home_km": geocode.HOME_KM},
                           cursor=cursor, limit=limit)
    if no_town:
        return await _page(s, v, where=["m.gps IS NOT NULL AND m.place_name = ''"], cursor=cursor, limit=limit)
    return await _page(s, v, where=["m.place_name = :pn"], params={"pn": name or ""}, cursor=cursor,
                       limit=limit)


# ─── memories: "On this day" ─────────────────────────────────────────────

#: (local date, places shown) -> (made at, answer). One scan per day.
_MEMORIES_CACHE: dict[tuple[Any, ...], tuple[float, list[dict[str, Any]]]] = {}
MEMORIES_TTL_S = 600.0

#: A photo's date from its own EXIF (never the file's time): the date stage
#: says where its date came from.
EXIF_SQL = ("EXISTS (SELECT 1 FROM media_item_stages st WHERE st.item_id = m.id "
            "AND st.analyser = 'photo_date' AND st.progress->>'from' = 'exif')")


def clear_memories_cache() -> None:
    _MEMORIES_CACHE.clear()


def _day_ranges(today: date, earliest_year: int) -> tuple[list[int], list[datetime], list[datetime]]:
    years, starts, ends = [], [], []
    for y in range(today.year - 1, earliest_year - 1, -1):
        try:
            d = date(y, today.month, today.day)
        except ValueError:      # 29 February in a year without one
            continue
        years.append(y)
        starts.append(local_day_start(d))
        ends.append(local_day_start(d + timedelta(days=1)))
    return years, starts, ends


async def memories(s: Any, v: Viewer, *, year: int | None = None) -> dict[str, Any]:
    """Photos (not videos) taken on today's month and day in earlier
    years, by their EXIF date on the household's clock, grouped by year,
    newest year first. Titles name the year, a HOUSEHOLD album when most of
    that day's photos are in it, and the town only when places may be
    shown; never a person, never a private album. ``year``: that one day,
    all of it (up to :data:`MEMORIES_DAY_MAX`)."""
    from domovoi import household_time

    today = household_time.now().date()
    # Keyed on the household albums' state too: a title names one, so an
    # album renamed, made private, deleted or changed is never shown stale.
    stamp = tuple((await s.execute(text(
        "SELECT count(*), max(updated_at) FROM photo_albums WHERE private_to IS NULL"))).first())
    key = (today.isoformat(), v.places, v.understanding, stamp)
    if year is None:
        hit = _MEMORIES_CACHE.get(key)
        if hit is not None and time.monotonic() - hit[0] < MEMORIES_TTL_S:
            return {"date": today.isoformat(), "groups": json.loads(json.dumps(hit[1]))}
    years, starts, ends = _day_ranges(today, search.EARLIEST_YEAR)
    if year is not None:
        keep = [i for i, y in enumerate(years) if y == year]
        years, starts, ends = [years[i] for i in keep], [starts[i] for i in keep], [ends[i] for i in keep]
    groups: list[dict[str, Any]] = []
    if years:
        per = MEMORIES_DAY_MAX if year is not None else MEMORIES_PER_YEAR
        rows = (await s.execute(text(
            "WITH days AS (SELECT * FROM unnest(CAST(:y AS int[]), CAST(:a AS timestamptz[]), "
            "CAST(:b AS timestamptz[])) AS d(y, a, b)), "
            "hits AS (SELECT d.y, m.id, count(*) OVER (PARTITION BY d.y) AS n, "
            "row_number() OVER (PARTITION BY d.y ORDER BY m.taken_at DESC, m.id DESC) AS k "
            "FROM media_items m JOIN days d ON m.taken_at >= d.a AND m.taken_at < d.b "
            "WHERE m.kind = 'image' AND m.missing_since IS NULL AND m.paired_jpeg_id IS NULL "
            f"AND m.taken_at IS NOT NULL AND {EXIF_SQL}) "
            "SELECT y, id, n FROM hits WHERE k <= :per ORDER BY y DESC, k"),
            {"y": years, "a": starts, "b": ends, "per": per})).all()
        by_year: dict[int, dict[str, Any]] = {}
        for y, item_id, n in rows:
            g = by_year.setdefault(int(y), {"year": int(y), "years_ago": today.year - int(y), "count": int(n),
                                            "ids": []})
            g["ids"].append(int(item_id))
        for y in sorted(by_year, reverse=True):
            g = by_year[y]
            hits = (await s.execute(text(
                _select(v) + "WHERE m.id = ANY(CAST(:ids AS bigint[])) "
                "ORDER BY m.taken_at DESC, m.id DESC"), {"ids": g.pop("ids")})).mappings().all()
            g["items"] = [_hit(r) for r in hits]
            g["title"] = await _memory_title(s, v, g, starts[years.index(y)], ends[years.index(y)])
            groups.append(g)
    if year is None:
        _MEMORIES_CACHE[key] = (time.monotonic(), json.loads(json.dumps(groups)))
    return {"date": today.isoformat(), "groups": groups}


async def _memory_title(s: Any, v: Viewer, g: dict[str, Any], a: datetime, b: datetime) -> str:
    n = g["years_ago"]
    parts = [f"{n} year{'s' if n != 1 else ''} ago"]
    # A household album holding most of that day's photos (never a private one).
    row = (await s.execute(text(
        "SELECT al.name, count(*) AS k FROM media_items m "
        "JOIN photo_album_items ai ON ai.item_id = m.id JOIN photo_albums al ON al.id = ai.album_id "
        f"WHERE al.private_to IS NULL AND m.kind = 'image' AND m.missing_since IS NULL "
        f"AND m.paired_jpeg_id IS NULL AND m.taken_at >= :a AND m.taken_at < :b AND {EXIF_SQL} "
        "GROUP BY al.id, al.name ORDER BY k DESC, al.id LIMIT 1"), {"a": a, "b": b})).first()
    if row is not None and int(row[1]) * 2 > g["count"]:
        parts.append(str(row[0]))
    if v.places:
        town = (await s.execute(text(
            "SELECT m.place_name, count(*) AS k FROM media_items m WHERE m.kind = 'image' "
            "AND m.missing_since IS NULL AND m.paired_jpeg_id IS NULL "
            "AND m.place_name IS NOT NULL AND m.place_name <> '' "
            f"AND m.taken_at >= :a AND m.taken_at < :b AND {EXIF_SQL} "
            "GROUP BY m.place_name ORDER BY k DESC, m.place_name LIMIT 1"), {"a": a, "b": b})).first()
        if town is not None:
            parts.append(str(town[0]).split(",", 1)[0])
    return " · ".join(parts)


async def read_settings(s: Any) -> dict[str, Any]:
    v = (await s.execute(text("SELECT value FROM household_settings WHERE key = :k"),
                         {"k": SETTINGS_KEY})).scalar()
    if isinstance(v, str):
        v = json.loads(v)
    v = v if isinstance(v, dict) else {}
    return {"memories_on_home": v.get("memories_on_home") is True}


async def write_settings(s: Any, memories_on_home: bool) -> dict[str, Any]:
    value = {"memories_on_home": bool(memories_on_home)}
    await s.execute(text(
        "INSERT INTO household_settings (key, value) VALUES (:k, CAST(:v AS JSONB)) "
        "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()"),
        {"k": SETTINGS_KEY, "v": json.dumps(value)})
    return value


# ─── More like this ──────────────────────────────────────────────────────

#: The score's parts (integers, so the order is exact and repeatable).
W_TAG, MAX_TAGS = 300, 5
W_WORDS = 400
W_ALBUM, MAX_ALBUMS = 400, 2
W_PERSON, MAX_PEOPLE = 500, 3
W_PLACE = 300
W_DATE, DATE_DAYS = 300, 30
#: The source's smart words: its strongest lexemes, at most this many.
SOURCE_WORDS = 12


async def _source(s: Any, item_id: int) -> dict[str, Any] | None:
    r = (await s.execute(text(
        f"SELECT m.id, m.kind, m.place_name, {WHEN_SQL} AS taken, coalesce(f.tags, '{{}}') AS tags "
        "FROM media_items m LEFT JOIN media_frames f ON f.item_id = m.id AND f.idx = 0 AND f.at_s IS NULL "
        "WHERE m.id = :i AND m.missing_since IS NULL"), {"i": item_id})).mappings().first()
    return dict(r) if r is not None else None


async def _source_words(s: Any, item_id: int, place: str | None) -> list[str]:
    """The source's strongest words: lexemes from its tags, captions,
    summary and text (never only from its file name, never a number), the
    best-weighted and most frequent first, the place's own words left out."""
    drop = []
    if place:
        drop = list((await s.execute(text(
            "SELECT unnest(tsvector_to_array(to_tsvector('english', :p)))"),
            {"p": search.place_words(place)})).scalars().all())
    rows = (await s.execute(text(
        "SELECT t.lexeme FROM media_items m, unnest(m.search_doc) AS t(lexeme, positions, weights) "
        "WHERE m.id = :i AND m.search_doc IS NOT NULL AND t.lexeme !~ '^[0-9]+$' "
        "AND length(t.lexeme) >= 2 AND t.weights <> ARRAY['D']::text[] "
        "AND NOT (t.lexeme = ANY(CAST(:drop AS text[]))) "
        "ORDER BY (SELECT min(w) FROM unnest(t.weights) w), "
        "cardinality(t.positions) DESC, t.lexeme LIMIT :n"),
        {"i": item_id, "drop": drop, "n": SOURCE_WORDS})).scalars().all()
    return [str(x) for x in rows]


async def similar(s: Any, v: Viewer, item_id: int, *, seen: list[int],
                  limit: int = SIMILAR_PAGE) -> dict[str, Any] | None:
    """The next page of photos most like ``item_id`` that ``seen`` doesn't
    hold. None when the source isn't a photo here. Order: score, then id,
    both descending: a total order, so the same data gives the same pages,
    and the seen ids (not an offset) make sure nothing repeats when the
    background work changes the ranking between pages."""
    src = await _source(s, item_id)
    if src is None or src["kind"] != "image":
        return None
    seen = sorted(set(int(x) for x in seen) - {item_id})
    room = SIMILAR_SEEN_MAX - len(seen)
    if room <= 0:
        return {"items": [], "has_more": False, "next_cursor": None, "capped": True}
    limit = max(1, min(int(limit), SIMILAR_PAGE, room))
    tags = sorted({str(t).lower() for t in (src["tags"] or []) if str(t).strip()})
    words = await _source_words(s, item_id, src["place_name"])
    p: dict[str, Any] = {
        "src": item_id, "me": me_param(v), "cap": SIMILAR_BRANCH_CAP, "tags": tags, "seen": seen, "lim": limit + 1,
        "taken": src["taken"], "days": DATE_DAYS, "min": SIMILAR_MIN_SCORE,
        "tq": " | ".join("'" + w.replace("'", "''").replace("\\", "\\\\") + "'" for w in words),
    }
    people = v.people
    place = v.places and bool(src["place_name"])
    p["place"] = src["place_name"] or ""
    cand = [
        # Its tags (the GIN index; the most shared first), its smart words, the
        # visible albums it is in, the same people, the same town, and a month
        # around its date. Each branch at most SIMILAR_BRANCH_CAP rows.
        "SELECT f.item_id AS id FROM media_frames f WHERE f.idx = 0 AND f.at_s IS NULL "
        "AND f.tags && CAST(:tags AS text[]) ORDER BY cardinality(ARRAY(SELECT lower(t) FROM unnest(f.tags) t "
        "INTERSECT SELECT unnest(CAST(:tags AS text[])))) DESC, f.item_id DESC LIMIT :cap",
        "SELECT m.id FROM media_items m, q WHERE q.tsq IS NOT NULL AND m.search_doc @@ q.tsq",
        "SELECT ai2.item_id FROM photo_album_items ai1 JOIN photo_albums a ON a.id = ai1.album_id "
        f"AND {visible_sql('a')} JOIN photo_album_items ai2 ON ai2.album_id = ai1.album_id "
        "WHERE ai1.item_id = :src",
        f"SELECT m.id FROM media_items m WHERE m.missing_since IS NULL AND {WHEN_SQL} BETWEEN "
        "CAST(:taken AS timestamptz) - make_interval(days => :days) "
        "AND CAST(:taken AS timestamptz) + make_interval(days => :days)",
    ]
    if people:
        cand.append(_faces_sql("f2.item_id"))
    if place:
        cand.append("SELECT m.id FROM media_items m WHERE m.place_name = :place")
    people_term = (f"{W_PERSON} * least({MAX_PEOPLE}, (SELECT count(*) FROM ("
                   + _faces_sql("DISTINCT coalesce('p' || f1.person_id::text, 'g' || f1.group_id::text)")
                   + " AND f2.item_id = c.id) x))") if people else "0"
    place_term = f"CASE WHEN c.place_name = :place THEN {W_PLACE} ELSE 0 END" if place else "0"
    sql = f"""
WITH q AS (SELECT CASE WHEN :tq = '' THEN NULL ELSE CAST(:tq AS tsquery) END AS tsq),
cands AS ({" UNION ".join(f"({c})" if c.endswith("LIMIT :cap")
                           else f"(SELECT b.id FROM ({c}) AS b(id) ORDER BY b.id DESC LIMIT :cap)" for c in cand)}),
scored AS (
  SELECT c.id,
    {W_TAG} * least({MAX_TAGS}, (SELECT count(DISTINCT lower(t)) FROM unnest(coalesce(f.tags, '{{}}')) t
                          WHERE lower(t) = ANY(CAST(:tags AS text[]))))
  + CASE WHEN q.tsq IS NULL OR c.search_doc IS NULL THEN 0
         ELSE ({W_WORDS} * round(CAST(ts_rank_cd(c.search_doc, q.tsq) AS numeric), 2))::int END
  + {W_ALBUM} * least({MAX_ALBUMS}, (SELECT count(*) FROM photo_album_items x1
        JOIN photo_album_items x2 ON x2.album_id = x1.album_id AND x2.item_id = c.id
        JOIN photo_albums a ON a.id = x1.album_id AND {visible_sql('a')} WHERE x1.item_id = :src))
  + {people_term}
  + {place_term}
  + round({W_DATE} * greatest(0, 1 - abs(extract(epoch FROM ({WHEN_SQL.replace('m.', 'c.')}
        - CAST(:taken AS timestamptz)))) / 86400.0 / {DATE_DAYS}))::int AS score
  FROM media_items c CROSS JOIN q
  LEFT JOIN media_frames f ON f.item_id = c.id AND f.idx = 0 AND f.at_s IS NULL
  WHERE c.id IN (SELECT id FROM cands) AND c.id <> :src AND c.kind = 'image'
    AND c.missing_since IS NULL AND c.paired_jpeg_id IS NULL AND NOT (c.id = ANY(CAST(:seen AS bigint[])))
)
SELECT id, score FROM scored WHERE score >= :min ORDER BY score DESC, id DESC LIMIT :lim
"""
    rows = (await s.execute(text(sql), p)).all()
    more = len(rows) > limit
    rows = rows[:limit]
    ids = [int(r[0]) for r in rows]
    score = {int(r[0]): int(r[1]) for r in rows}
    items: list[dict[str, Any]] = []
    if ids:
        got = {int(r["id"]): r for r in (await s.execute(text(
            _select(v) + "WHERE m.id = ANY(CAST(:ids AS bigint[]))"), {"ids": ids})).mappings().all()}
        for i in ids:
            if i in got:
                h = _hit(got[i])
                h["score"] = score[i]
                items.append(h)
    now_seen = sorted(set(seen) | set(ids))
    capped = len(now_seen) >= SIMILAR_SEEN_MAX
    has_more = more and not capped
    return {"items": items, "has_more": has_more,
            "next_cursor": encode_seen(now_seen) if has_more else None,
            "capped": capped and more}


def _faces_sql(cols: str) -> str:
    # The face tables are the faces module's alone (test_media_faces.py,
    # "face tables are touched only by the faces code"): its query.
    from domovoi.media_understanding import faces

    return faces.shared_people_sql(cols)
