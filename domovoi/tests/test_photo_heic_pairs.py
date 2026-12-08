"""HEIC photos paired with their JPEG copy (1.6.0, V112; FRIEND-SHARES
1.3, owner question 18).

The phones upload a HEIC photo with a JPEG copy of the same name. The
walker pairs ``IMG_1.HEIC`` with ``IMG_1.jpg`` in the same folder; Photos
lists one picture (the JPEG); an unpaired HEIC stays as it was; deleting or
renaming the JPEG away unpairs it.

Edits (V116, HEIC-ON-PHONE section 6): ``<stem>.<ext>``, ``<stem>.jpg`` and
``<stem>-edited.jpg`` are one photo, and so are ``<name>``, ``<name>.jpg``
and ``<name>-edited.jpg`` (the collision fallback), in any case. Photos
shows the edit, else the JPEG copy, else the original; only the shown one
is understood (faces never counted twice); friend shares send it.
"""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timezone
from typing import Any

import numpy as np
import pytest

from sqlalchemy import text

from domovoi import household_time
from domovoi.db.session import session_scope
from domovoi.media_understanding import catalog, faces, search
from domovoi.media_understanding import organize as org
from domovoi.tests.conftest import requires_db
from domovoi.tests.test_media_understanding import (  # noqa: F401
    _add_results,
    _file,
    _items,
    _past_grace,
    _runner,
    _sync,
    house,
)


async def _timeline_paths() -> list[str]:
    async with session_scope() as s:
        page = await org.timeline(s, org.Viewer(admin=True))
    return sorted(i["path"] for i in page["items"])


async def _pair(rel: str) -> Any:
    return (await _items())[rel]["paired_jpeg_id"]


@requires_db
async def test_a_heic_and_its_jpeg_list_as_one_photo(house) -> None:
    lib = house
    _file(lib, "phone/IMG_1.HEIC", os.urandom(300))
    _file(lib, "phone/img_1.jpg", os.urandom(200))
    _file(lib, "phone/IMG_2.HEIC", os.urandom(300))   # no JPEG copy
    _file(lib, "other/IMG_1.jpg", os.urandom(200))    # same name, another folder: not its pair
    await _sync(lib)
    items = await _items()
    assert items["phone/IMG_1.HEIC"]["paired_jpeg_id"] == items["phone/img_1.jpg"]["id"]
    assert items["phone/IMG_2.HEIC"]["paired_jpeg_id"] is None
    assert items["other/IMG_1.jpg"]["paired_jpeg_id"] is None
    paths = await _timeline_paths()
    assert "phone/IMG_1.HEIC" not in paths
    assert {"phone/img_1.jpg", "phone/IMG_2.HEIC", "other/IMG_1.jpg"} <= set(paths)
    # The month counts and the album counts agree with the list.
    async with session_scope() as s:
        months = await org.months(s)
        assert sum(m["count"] for m in months) == 3
        aid = await org.create_album(s, org.Viewer(admin=True), "Phone", False)
        await s.execute(text("INSERT INTO photo_album_items (album_id, item_id) VALUES (:a, :i), (:a, :j)"),
                        {"a": aid, "i": items["phone/IMG_1.HEIC"]["id"], "j": items["phone/img_1.jpg"]["id"]})
        a = await org.album(s, org.Viewer(admin=True), aid)
    assert a is not None and a["count"] == 1 and a["follows"] is None and a["shared_with"] == []


@requires_db
async def test_deleting_or_renaming_the_jpeg_unpairs_the_heic(house) -> None:
    lib = house
    _file(lib, "IMG_5.heic", os.urandom(300))
    jpg = _file(lib, "IMG_5.JPEG", os.urandom(200))
    await _sync(lib)
    assert await _pair("IMG_5.heic") is not None
    # Renamed away (a new row for the new name; the old one goes missing).
    jpg.rename(lib.root / "holiday.jpeg")
    await _sync(lib)
    assert await _pair("IMG_5.heic") is None
    # Deleted for good: the foreign key unpairs it too.
    (lib.root / "holiday.jpeg").rename(lib.root / "IMG_5.jpeg")
    await _sync(lib)
    assert await _pair("IMG_5.heic") is not None
    (lib.root / "IMG_5.jpeg").unlink()
    for _ in range(4):
        await _past_grace()
        await _sync(lib)
    assert "IMG_5.jpeg" not in await _items()
    assert await _pair("IMG_5.heic") is None
    assert "IMG_5.heic" in await _timeline_paths()


# ═══ Edits (V116) ═════════════════════════════════════════════════════════


def _plan(*paths: str, missing: tuple[str, ...] = ()) -> dict[str, str]:
    rows = [(i, p, p not in missing) for i, p in enumerate(paths, 1)]
    names = {i: p for i, p, _ in rows}
    return {names[h]: names[t] for h, t in catalog.plan_photos(rows).items()}


def test_which_member_of_a_photo_is_shown() -> None:
    # The edit, else the JPEG copy, else the original; any case.
    assert _plan("a/IMG_1.HEIC", "a/img_1.JPG", "a/IMG_1-Edited.jpg") == {
        "a/IMG_1.HEIC": "a/IMG_1-Edited.jpg", "a/img_1.JPG": "a/IMG_1-Edited.jpg"}
    assert _plan("a/IMG_1.HEIC", "a/IMG_1.jpg") == {"a/IMG_1.HEIC": "a/IMG_1.jpg"}
    assert _plan("a/IMG_1.HEIC", "a/IMG_1-edited.jpg") == {"a/IMG_1.HEIC": "a/IMG_1-edited.jpg"}
    # An original JPEG (Android, an edit saved in place) and its edit.
    assert _plan("DSC_2.jpg", "DSC_2-EDITED.JPEG") == {"DSC_2.jpg": "DSC_2-EDITED.JPEG"}
    # A missing edit: the copy shows; a missing copy too: the original.
    assert _plan("IMG_1.HEIC", "IMG_1.jpg", "IMG_1-edited.jpg", missing=("IMG_1-edited.jpg",)) == {
        "IMG_1.HEIC": "IMG_1.jpg", "IMG_1-edited.jpg": "IMG_1.jpg"}
    assert _plan("IMG_1.HEIC", "IMG_1.jpg", "IMG_1-edited.jpg", missing=("IMG_1-edited.jpg", "IMG_1.jpg")) == {
        "IMG_1.jpg": "IMG_1.HEIC", "IMG_1-edited.jpg": "IMG_1.HEIC"}       # gone ones list nowhere
    # A file there is taken before one gone missing under the same name.
    assert _plan("IMG_5.heic", "IMG_5.JPEG", "IMG_5.jpeg", missing=("IMG_5.JPEG",)) == {
        "IMG_5.heic": "IMG_5.jpeg"}
    # The collision fallback: IMG_3.jpg is another photo, with its own edit.
    assert _plan("IMG_3.HEIC", "IMG_3.jpg", "IMG_3.HEIC.jpg", "IMG_3.heic-edited.jpg", "IMG_3-edited.jpg") == {
        "IMG_3.HEIC": "IMG_3.heic-edited.jpg", "IMG_3.HEIC.jpg": "IMG_3.heic-edited.jpg",
        "IMG_3.jpg": "IMG_3-edited.jpg"}
    # Another folder is another photo; an edit with no original stands alone.
    assert _plan("a/IMG_1.HEIC", "b/IMG_1-edited.jpg", "c/lonely-edited.jpg") == {}


@requires_db
async def test_photos_shows_the_edit_and_files_keeps_all_three(house) -> None:
    lib = house
    _file(lib, "phone/IMG_1.HEIC", os.urandom(300))
    _file(lib, "phone/IMG_1.jpg", os.urandom(200))
    _file(lib, "phone/img_1-EDITED.JPG", os.urandom(210))
    _file(lib, "phone/IMG_3.HEIC", os.urandom(300))
    _file(lib, "phone/IMG_3.jpg", os.urandom(200))              # another photo, taken first
    _file(lib, "phone/IMG_3.HEIC.jpg", os.urandom(200))         # IMG_3.HEIC's copy (fallback)
    _file(lib, "phone/IMG_3.HEIC-edited.jpg", os.urandom(200))
    _file(lib, "phone/DSC_2.jpg", os.urandom(200))
    _file(lib, "phone/DSC_2-edited.jpg", os.urandom(200))
    await _sync(lib)
    items = await _items()
    edit = items["phone/img_1-EDITED.JPG"]["id"]
    assert await _pair("phone/IMG_1.HEIC") == edit and await _pair("phone/IMG_1.jpg") == edit
    assert await _pair("phone/img_1-EDITED.JPG") is None
    assert await _pair("phone/IMG_3.HEIC.jpg") == items["phone/IMG_3.HEIC-edited.jpg"]["id"]
    assert await _pair("phone/IMG_3.jpg") is None
    assert await _pair("phone/DSC_2.jpg") == items["phone/DSC_2-edited.jpg"]["id"]
    assert await _timeline_paths() == sorted(["phone/img_1-EDITED.JPG", "phone/IMG_3.HEIC-edited.jpg",
                                              "phone/IMG_3.jpg", "phone/DSC_2-edited.jpg"])
    # Files keeps every file (the catalogue has them all).
    assert len(items) == 9
    # The edit removed (Revert): the copy shows again.
    (lib.root / "phone/img_1-EDITED.JPG").unlink()
    await _sync(lib)
    copy = (await _items())["phone/IMG_1.jpg"]["id"]
    assert await _pair("phone/IMG_1.HEIC") == copy and await _pair("phone/IMG_1.jpg") is None
    assert "phone/IMG_1.jpg" in await _timeline_paths()


async def _faces(item_id: int) -> int:
    async with session_scope() as s:
        return int((await s.execute(text("SELECT count(*) FROM media_faces WHERE item_id = :i"),
                                    {"i": item_id})).scalar_one())


@requires_db
async def test_only_the_shown_member_is_understood(house) -> None:
    lib = house
    _file(lib, "IMG_1.HEIC", os.urandom(300))
    _file(lib, "IMG_1.jpg", os.urandom(200))
    await _sync(lib)
    items = await _items()
    copy, heic = items["IMG_1.jpg"]["id"], items["IMG_1.HEIC"]["id"]
    # The copy was understood (a caption, a face) while it was the one shown.
    await _add_results(copy)
    async with session_scope() as s:
        await s.execute(text(
            "INSERT INTO media_faces (item_id, box, embedding, model) VALUES (:i, '{0,0,1,1}', '\\x00', 'm')"),
            {"i": copy})
        await s.execute(text("UPDATE media_items SET state = 'done', search_doc = to_tsvector('dog') "
                             "WHERE id = :i"), {"i": copy})
    assert await _faces(copy) == 1
    # Then the phone backed up an edit: only the edit is understood now.
    _file(lib, "IMG_1-edited.jpg", os.urandom(210))
    await _sync(lib)
    items = await _items()
    edit = items["IMG_1-edited.jpg"]["id"]
    assert await _faces(copy) == 0
    assert items["IMG_1.jpg"]["search_doc"] is None and items["IMG_1.jpg"]["state"] == "done"
    async with session_scope() as s:
        left = (await s.execute(text(
            "SELECT count(*) FROM media_item_stages WHERE item_id = ANY(:ids)"), {"ids": [copy, heic]})).scalar()
    assert left == 0
    # The runner takes the edit, and never the hidden members.
    async with session_scope() as s:
        await s.execute(text("UPDATE media_items SET state = 'pending' WHERE id = ANY(:ids)"),
                        {"ids": [copy, heic]})          # even queued by hand
    r = _runner()
    first = await r.claim_basic()
    assert first is not None and first.id == edit
    claimed = await r.claim("night")
    assert claimed is not None and claimed.id == edit
    async with session_scope() as s:
        await s.execute(text("UPDATE media_items SET state = 'done' WHERE id = :i"), {"i": edit})
    assert await r.claim("night") is None
    # The edit gone: the copy is understood again.
    (lib.root / "IMG_1-edited.jpg").unlink()
    await _sync(lib)
    assert (await _items())["IMG_1.jpg"]["state"] == "pending"
    again = await r.claim("night")
    assert again is not None and again.id == copy


# ═══ What people did follows the shown member (V116) ══════════════════════


def _emb(seed: int, nudge: int | None = None) -> bytes:
    rng = np.random.default_rng(seed)
    v = rng.standard_normal(faces.EMBED_DIM).astype(np.float32)
    if nudge is not None:
        v = v + 0.2 * np.random.default_rng(nudge).standard_normal(faces.EMBED_DIM).astype(np.float32)
    return faces.to_bytes(v / np.linalg.norm(v))


async def _face(item_id: int, emb: bytes, *, person: int | None = None, confirmed: bool = False,
                rejected: list[int] | None = None) -> int:
    async with session_scope() as s:
        return int((await s.execute(text(
            "INSERT INTO media_faces (item_id, box, embedding, model, person_id, confirmed, rejected_person_ids) "
            "VALUES (:i, '{0,0,1,1}', :e, 'm', :p, :c, :r) RETURNING id"),
            {"i": item_id, "e": emb, "p": person, "c": confirmed, "r": rejected or []})).scalar_one())


async def _marks(item_id: int, person: int, album: int) -> dict[str, Any]:
    async with session_scope() as s:
        q = lambda sql: s.execute(text(sql), {"i": item_id, "p": person, "a": album})  # noqa: E731
        return {
            "favorite": (await q("SELECT 1 FROM photo_favorites WHERE person_id = :p AND item_id = :i")).first()
            is not None,
            "album": (await q("SELECT 1 FROM photo_album_items WHERE album_id = :a AND item_id = :i")).first()
            is not None,
            "cover": (await q("SELECT cover_item_id FROM photo_albums WHERE id = :a")).scalar() == item_id,
            "confirmed": [tuple(r) for r in (await q(
                "SELECT person_id, carried_from IS NOT NULL FROM media_faces WHERE item_id = :i AND confirmed "
                "ORDER BY id")).all()],
            "rejections": [list(r[0]) for r in (await q(
                "SELECT rejected_person_ids FROM media_faces WHERE item_id = :i "
                "AND cardinality(rejected_person_ids) > 0")).all()],
            "machine": int((await q(
                "SELECT count(*) FROM media_faces WHERE item_id = :i AND NOT confirmed "
                "AND cardinality(rejected_person_ids) = 0")).scalar_one()),
        }


@requires_db
async def test_an_edit_arriving_and_reverted_loses_nothing_people_did(house) -> None:
    lib = house
    _file(lib, "phone/DSC_1.jpg", os.urandom(300))            # an Android original, no copy
    await _sync(lib)
    original = (await _items())["phone/DSC_1.jpg"]["id"]
    async with session_scope() as s:
        sam = int((await s.execute(text("INSERT INTO people (name) VALUES (:n) RETURNING id"),
                                   {"n": f"Sam {uuid.uuid4().hex[:6]}"})).scalar_one())
        alex = int((await s.execute(text("INSERT INTO people (name) VALUES (:n) RETURNING id"),
                                    {"n": f"Alex {uuid.uuid4().hex[:6]}"})).scalar_one())
        await org.set_favorite(s, sam, original, True)
        album = await org.create_album(s, org.Viewer(admin=True), "Beach", False)
        await org.add_items(s, album, [original])
        await s.execute(text("UPDATE photo_albums SET cover_item_id = :i WHERE id = :a"),
                        {"i": original, "a": album})
    await _face(original, _emb(1), person=sam, confirmed=True)       # "This is Sam"
    await _face(original, _emb(2), rejected=[alex])                   # "Not Alex"
    await _face(original, _emb(3))                                    # machine-made only
    before = await _marks(original, sam, album)
    assert before["favorite"] and before["album"] and before["cover"]

    # An edit arrives (Google Photos export, an Android editor, a phone backup).
    _file(lib, "phone/DSC_1-edited.jpg", os.urandom(310))
    await _sync(lib)
    edit = (await _items())["phone/DSC_1-edited.jpg"]["id"]
    assert await _pair("phone/DSC_1.jpg") == edit
    on_edit = await _marks(edit, sam, album)
    assert on_edit["favorite"] and on_edit["album"] and on_edit["cover"]
    assert on_edit["confirmed"] == [(sam, True)] and on_edit["rejections"] == [[alex]]
    gone = await _marks(original, sam, album)
    assert not gone["favorite"] and not gone["album"] and gone["confirmed"] == [] and gone["machine"] == 0
    async with session_scope() as s:
        a = await org.album(s, org.Viewer(admin=True), album)
        assert a is not None and a["count"] == 1
        assert [i["item_id"] for i in await faces.items_for_person(s, sam)] == [edit]
    # The edit's faces are found: the confirmations go on the matching faces.
    await _face(edit, _emb(1, nudge=11))
    await _face(edit, _emb(2, nudge=12))
    await _face(edit, _emb(9))                                        # someone new in the edit
    async with session_scope() as s:
        got = await faces.match_carried(s, edit, settle=True)
    assert got == {"matched": 2, "kept": 0}
    on_edit = await _marks(edit, sam, album)
    assert on_edit["confirmed"] == [(sam, False)] and on_edit["rejections"] == [[alex]]
    assert on_edit["machine"] == 1

    # Revert: the edit goes, and everything comes back to the original.
    (lib.root / "phone/DSC_1-edited.jpg").unlink()
    await _sync(lib)
    assert await _pair("phone/DSC_1.jpg") is None
    back = await _marks(original, sam, album)
    assert back["favorite"] and back["album"] and back["cover"]
    assert back["confirmed"] == [(sam, True)] and back["rejections"] == [[alex]]
    left = await _marks(edit, sam, album)
    assert not left["favorite"] and not left["album"] and left["confirmed"] == [] and left["rejections"] == []
    assert (await _items())["phone/DSC_1.jpg"]["state"] == "pending"     # understood again
    # The original's faces are found again; a confirmation that matches no
    # face there is kept (on the member it came from), never deleted.
    await _face(original, _emb(1, nudge=21))
    async with session_scope() as s:
        got = await faces.match_carried(s, original, settle=True)
    assert got["matched"] == 1
    back = await _marks(original, sam, album)
    assert back["confirmed"] == [(sam, False)]
    async with session_scope() as s:
        n = (await s.execute(text(
            "SELECT count(*) FROM media_faces WHERE person_id = :p AND confirmed"), {"p": sam})).scalar_one()
        kept = (await s.execute(text(
            "SELECT count(*) FROM media_faces WHERE cardinality(rejected_person_ids) > 0"))).scalar_one()
    assert n == 1 and kept == 1                                       # one Sam, one "not Alex": nothing lost


@requires_db
async def test_a_confirmation_that_matches_nothing_goes_back_and_stays(house) -> None:
    lib = house
    _file(lib, "IMG_4.jpg", os.urandom(300))
    await _sync(lib)
    original = (await _items())["IMG_4.jpg"]["id"]
    async with session_scope() as s:
        sam = int((await s.execute(text("INSERT INTO people (name) VALUES (:n) RETURNING id"),
                                   {"n": f"Sam {uuid.uuid4().hex[:6]}"})).scalar_one())
    fid = await _face(original, _emb(5), person=sam, confirmed=True)
    _file(lib, "IMG_4-edited.jpg", os.urandom(300))                  # cropped: Sam is out of it
    await _sync(lib)
    edit = (await _items())["IMG_4-edited.jpg"]["id"]
    await _face(edit, _emb(6))
    async with session_scope() as s:
        assert await faces.match_carried(s, edit, settle=True) == {"matched": 0, "kept": 1}
    async with session_scope() as s:
        row = (await s.execute(text("SELECT item_id, person_id, confirmed, carried_from FROM media_faces "
                                    "WHERE id = :f"), {"f": fid})).first()
    assert tuple(row) == (original, sam, True, original)
    # Later walks leave it there (not carried again, not dropped).
    for _ in range(2):
        await _sync(lib)
    async with session_scope() as s:
        row = (await s.execute(text("SELECT item_id FROM media_faces WHERE id = :f"), {"f": fid})).first()
    assert row is not None and row[0] == original


# ═══ Every Photos list shows one photo, once (Testing 2026-12-08) ═════════


async def _three_member_photo(lib: Any) -> tuple[list[int], int, int, int]:
    """A HEIC, its JPEG copy and its edit, and another photo. Every member
    is given the same date, town, position, words, tags, face and heart,
    as if each had been understood (an older house, or a run that finished
    after its member was hidden). ``(member ids, edit, other, person)``."""
    names = ("trip/IMG_0020.HEIC", "trip/IMG_0020.jpg", "trip/IMG_0020-edited.jpg")
    for n in names:
        _file(lib, n, os.urandom(300))
    _file(lib, "trip/IMG_0021.jpg", os.urandom(300))       # another photo, for More like this
    await _sync(lib)
    items = await _items()
    ids = [items[n]["id"] for n in names]
    other = items["trip/IMG_0021.jpg"]["id"]
    assert len(items) == 4                                  # Files (the catalogue) keeps every file
    taken = datetime(2023, 12, 3, 15, tzinfo=timezone.utc)
    async with session_scope() as s:
        sam = int((await s.execute(text("INSERT INTO people (name) VALUES (:n) RETURNING id"),
                                   {"n": f"Sam {uuid.uuid4().hex[:6]}"})).scalar_one())
        for i in [*ids, other]:
            await s.execute(text(
                "UPDATE media_items SET taken_at = :t, place_name = 'Brighton', "
                "gps = CAST('{\"lat\": 50.82, \"lon\": -0.14}' AS JSONB), "
                "search_doc = to_tsvector('english', 'beach sunset') WHERE id = :i"), {"t": taken, "i": i})
            await s.execute(text(
                "INSERT INTO media_item_stages (item_id, analyser, state, progress) "
                "VALUES (:i, 'photo_date', 'done', '{\"from\": \"exif\"}') ON CONFLICT DO NOTHING"), {"i": i})
            await s.execute(text(
                "INSERT INTO media_frames (item_id, idx, caption, tags) VALUES (:i, 0, 'a beach', '{beach}') "
                "ON CONFLICT DO NOTHING"), {"i": i})
            await s.execute(text("INSERT INTO photo_favorites (person_id, item_id) VALUES (:p, :i)"),
                            {"p": sam, "i": i})
        for i in ids:
            await s.execute(text(
                "INSERT INTO media_faces (item_id, box, embedding, model, person_id, confirmed) "
                "VALUES (:i, '{0,0,1,1}', :e, 'm', :p, false)"), {"i": i, "e": _emb(7), "p": sam})
    return ids, ids[2], other, sam


HOME = (50.82, -0.14)


@requires_db
@pytest.mark.parametrize("where", ["search_by_name", "search_by_words", "more_like_this", "on_this_day",
                                   "places", "place_list", "at_home", "person", "favorites", "liked_by",
                                   "timeline"])
async def test_every_photos_list_shows_a_three_member_photo_once(house, where) -> None:
    """Testing 2026-12-08: search listed IMG_0020 three times. A photo is
    one hit everywhere Photos lists it (the Home card's "On this day" is
    the same list); Files keeps all three files."""
    ids, edit, other, sam = await _three_member_photo(house)
    v = org.Viewer(admin=True, places_on=True, faces_on=True)

    def once(hits: list[dict[str, Any]]) -> None:
        got = [h["id"] for h in hits if h["id"] in ids]
        assert got == [edit], (where, got)

    async with session_scope() as s:
        if where == "search_by_name":
            once((await search.search(s, search.parse_query("IMG_0020"), kind="image"))["items"])
        elif where == "search_by_words":
            once((await search.search(s, search.parse_query("beach"), kind="image"))["items"])
        elif where == "more_like_this":
            once((await org.similar(s, v, other, seen=[]))["items"])
        elif where == "on_this_day":
            with household_time.use_zone(timezone.utc, lambda: datetime(2026, 12, 3, 17, tzinfo=timezone.utc)):
                org.clear_memories_cache()
                mem = await org.memories(s, v)
            org.clear_memories_cache()
            assert [g["count"] for g in mem["groups"]] == [2]
            once([h for g in mem["groups"] for h in g["items"]])
        elif where == "places":
            pl = await org.places(s, HOME)
            assert [t["count"] for t in pl["places"]] == [2] and pl["at_home"] == {"count": 2}
        elif where == "place_list":
            once((await org.place_items(s, v, name="Brighton"))["items"])
        elif where == "at_home":
            once((await org.place_items(s, v, at_home=True, home=HOME))["items"])
        elif where == "person":
            assert [r["item_id"] for r in await faces.items_for_person(s, sam)] == [edit]
        elif where == "favorites":
            once((await org.favorites(s, v, sam))["items"])
        elif where == "liked_by":
            assert next(x["count"] for x in await org.likers(s) if x["id"] == sam) == 2
        else:
            once((await org.timeline(s, v))["items"])
