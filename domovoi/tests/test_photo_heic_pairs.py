"""HEIC photos paired with their JPEG copy (1.6.0, V112; FRIEND-SHARES
1.3, owner question 18).

The phones upload a HEIC photo with a JPEG copy of the same name. The
walker pairs ``IMG_1.HEIC`` with ``IMG_1.jpg`` in the same folder; Photos
lists one picture (the JPEG); an unpaired HEIC stays as it was; deleting or
renaming the JPEG away unpairs it.

Edits (V115, HEIC-ON-PHONE section 6): ``<stem>.<ext>``, ``<stem>.jpg`` and
``<stem>-edited.jpg`` are one photo, and so are ``<name>``, ``<name>.jpg``
and ``<name>-edited.jpg`` (the collision fallback), in any case. Photos
shows the edit, else the JPEG copy, else the original; only the shown one
is understood (faces never counted twice); friend shares send it.
"""

from __future__ import annotations

import os
from typing import Any

from sqlalchemy import text

from domovoi.db.session import session_scope
from domovoi.media_understanding import catalog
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


# ═══ Edits (V115) ═════════════════════════════════════════════════════════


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
