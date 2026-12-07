"""HEIC photos paired with their JPEG copy (1.6.0, V112; FRIEND-SHARES
1.3, owner question 18).

The phones upload a HEIC photo with a JPEG copy of the same name. The
walker pairs ``IMG_1.HEIC`` with ``IMG_1.jpg`` in the same folder; Photos
lists one picture (the JPEG); an unpaired HEIC stays as it was; deleting or
renaming the JPEG away unpairs it.
"""

from __future__ import annotations

import os
from typing import Any

from sqlalchemy import text

from domovoi.db.session import session_scope
from domovoi.media_understanding import organize as org
from domovoi.tests.conftest import requires_db
from domovoi.tests.test_media_understanding import _file, _items, _past_grace, _sync, house  # noqa: F401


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
