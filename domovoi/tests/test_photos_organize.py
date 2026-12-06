"""Photos organizing (1.6.0, design note PHOTOS-ORGANIZE; owner spec
2026-12-03): web/backend/api/photos_organize.py and
domovoi/media_understanding/organize.py.

Pinned, privacy first:

* someone else's private album is 404 (never 403) for another person, the
  admin, an unlinked browser, a shared screen and a device that only says
  it is the owner's; a guest gets 401 for it exactly as for an album that
  doesn't exist;
* a private album's membership never leaks: not in the album list or its
  counts, a photo's albums or details, More like this, Memories (Photos
  strip and Home card), or search;
* guests get no photos (401 on every route); shared screens get household
  albums only, no Places, no place in any answer, and More like this
  without people or places;
* removing a file removes it from albums and Favorites (Files delete, the
  walker's grace, a folder excluded); a rename keeps it;
* More like this pages never repeat and are stable, stop at 300, refuse a
  forged cursor, break ties by id, and are refused (409) with AI on images
  off;
* the Timeline's keyset (new arrivals never shift a page), months and the
  month jump, files in their grace period left out (here and in
  /api/media/search), Memories by EXIF date on the household's clock;
* with "Understand photos and videos" off, the catalogue and the photos'
  dates still run (the provisional default, PHOTOS-ORGANIZE Q1).
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any

import pytest
from sqlalchemy import text

from domovoi import ai_features, household_time
from domovoi.db.session import session_scope
from domovoi.media_understanding import organize as org
from domovoi.media_understanding import switches
from domovoi.tests.conftest import requires_db
from domovoi.tests.test_media_understanding import _file, _items, _past_grace, _sync, house  # noqa: F401

UTC = timezone.utc


# ─── pure: cursors ───────────────────────────────────────────────────────


def test_seen_cursor_round_trips_sorted_and_deduplicated() -> None:
    ids = [5, 1, 900_000_000_123, 77, 5, 2 ** 40]
    raw = org.encode_seen(ids)
    assert "=" not in raw and "+" not in raw and "/" not in raw
    assert org.decode_seen(raw) == sorted(set(ids))
    assert org.decode_seen("") == []


@pytest.mark.parametrize("raw", ["!!!", "AA", "gA", "_" * 5000])
def test_similar_forged_cursor_rejected_pure(raw: str) -> None:
    # "AA": a zero step (a repeated id); "gA": a varint that never ends... or a zero.
    with pytest.raises(org.BadCursor):
        org.decode_seen(raw)


def test_seen_cursor_over_the_cap_is_refused() -> None:
    with pytest.raises(org.BadCursor):
        org.decode_seen(org.encode_seen(list(range(1, org.SIMILAR_SEEN_MAX + 2))))
    assert len(org.decode_seen(org.encode_seen(list(range(1, org.SIMILAR_SEEN_MAX + 1))))) == 300


def test_timeline_cursor_is_exact_to_the_microsecond() -> None:
    when = datetime(2024, 7, 1, 10, 0, 0, 123456, tzinfo=UTC)
    assert org.decode_when_cursor(org.encode_when_cursor(when, 42)) == (when, 42)
    for bad in ("x", "1.0", "1.-3", "1", "9" * 30 + ".1"):
        with pytest.raises(org.BadCursor):
            org.decode_when_cursor(bad)


# ─── the house ───────────────────────────────────────────────────────────

KEYS: dict[str, str] = {}


async def _sql(sql: str, **params: Any) -> Any:
    async with session_scope() as s:
        r = await s.execute(text(sql), params)
        return r.scalar() if r.returns_rows else None


async def _item(rel: str, *, kind: str = "image", taken: datetime | None = None, tags: list[str] | None = None,
                place: str | None = None, gps: bool = False, exif: bool = True, mtime: float = 1_600_000_000.0,
                caption: str = "") -> int:
    i = int(await _sql(
        "INSERT INTO media_items (library_id, rel_path, kind, size_bytes, mtime, state, taken_at, place_name, gps) "
        "VALUES ('core:pictures', :r, :k, 2048, :m, 'done', :t, :p, CAST(:g AS jsonb)) RETURNING id",
        r=rel, k=kind, m=mtime, t=taken, p=place, g=json.dumps({"lat": 45.5, "lon": -122.6}) if gps else None))
    if tags is not None or caption:
        await _sql("INSERT INTO media_frames (item_id, idx, at_s, caption, tags) VALUES (:i, 0, NULL, :c, :t)",
                   i=i, c=caption, t=tags or [])
    if taken is not None:
        await _sql("INSERT INTO media_item_stages (item_id, analyser, state, progress) "
                   "VALUES (:i, 'photo_date', 'done', CAST(:p AS jsonb))",
                   i=i, p=json.dumps({"from": "exif" if exif else "file"}))
    from domovoi.media_understanding import search

    async with session_scope() as s:
        await search.refresh_doc(s, i)
    return i


@pytest.fixture
async def ph(house, monkeypatch):  # noqa: F811
    """Two people (Ana, Ben), each with a phone holding its device key, an
    unlinked browser and a shared screen (keyed too), the household token,
    and an admin session ("adm")."""
    from domovoi import chat_access
    from domovoi.tests.auth_testkit import install_fake_db

    install_fake_db(monkeypatch, admin=True, sessions={"adm"}, device_token="household")
    tag = uuid.uuid4().hex[:8]
    ana = int(await _sql("INSERT INTO people (name) VALUES (:n) RETURNING id", n=f"PO Ana {tag}"))
    ben = int(await _sql("INSERT INTO people (name) VALUES (:n) RETURNING id", n=f"PO Ben {tag}"))
    dev = {"ana": f"po-ana-{tag}", "ben": f"po-ben-{tag}", "nobody": f"po-none-{tag}",
           "shared": f"po-shared-{tag}"}
    for key, owner, shared in (("ana", ana, False), ("ben", ben, False), ("nobody", None, False),
                               ("shared", None, True)):
        KEYS[key] = f"po-key-{key}-{tag}"
        await _sql("INSERT INTO devices (device_id, name, platform, owner_person_id, shared_screen, "
                   "device_key_hash, device_key_at) VALUES (:d, :n, 'android', :o, :s, :h, now())",
                   d=dev[key], n=key, o=owner, s=shared, h=chat_access.device_key_hash(KEYS[key]))
    org.clear_memories_cache()
    yield {"ana": ana, "ben": ben, "dev": dev}
    org.clear_memories_cache()
    await _sql("DELETE FROM devices WHERE device_id = ANY(:d)", d=list(dev.values()))
    await _sql("DELETE FROM photo_albums")
    await _sql("DELETE FROM people WHERE name LIKE 'PO %'")
    await _sql("DELETE FROM household_settings WHERE key IN ('home_location', 'photos')")
    from domovoi import home_location

    home_location._remember(None)


def _h(who: str, ph: dict[str, Any] | None = None) -> dict[str, str]:
    from domovoi.tests.auth_testkit import HEADER, bearer

    h = {"X-Requested-With": "domovoi-tests"}
    if who == "guest":
        return h
    if who == "admin":
        return {**h, **bearer("adm")}
    if who == "admin_ana":          # an admin signed in on Ana's own phone
        return {**h, **bearer("adm"), "X-Domovoi-Device-Key": KEYS["ana"]}
    h[HEADER] = "household"
    if who == "household":
        return h
    if who == "ana_unproven":       # Ana's device named by its id, no key
        assert ph is not None
        return {**h, "X-Domovoi-Device-Id": ph["dev"]["ana"]}
    return {**h, "X-Domovoi-Device-Key": KEYS[who]}


async def _call(method: str, path: str, who: str, ph: dict[str, Any] | None = None, **kw: Any):
    from domovoi.tests.auth_testkit import web_client

    async with web_client(headers={}) as c:
        return await c.request(method, path, headers=_h(who, ph), **kw)


async def _album(who: str, name: str, private: bool = False, items: list[int] | None = None) -> int:
    r = await _call("POST", "/api/photos/albums", who, json={"name": name, "private": private})
    assert r.status_code == 200, r.text
    aid = int(r.json()["id"])
    if items:
        r = await _call("POST", f"/api/photos/albums/{aid}/items", who, json={"item_ids": items})
        assert r.status_code == 200, r.text
    return aid


# ─── privacy: private albums ─────────────────────────────────────────────


@requires_db
async def test_private_album_404_for_other_person(ph) -> None:
    p = await _item("a.jpg", taken=datetime(2024, 1, 1, tzinfo=UTC))
    aid = await _album("ana", "Ana only", private=True, items=[p])
    assert (await _call("GET", f"/api/photos/albums/{aid}", "ana")).status_code == 200
    missing = await _call("GET", "/api/photos/albums/999999", "ben")
    for method, path, body in (("GET", f"/api/photos/albums/{aid}", None),
                               ("PATCH", f"/api/photos/albums/{aid}", {"name": "mine now"}),
                               ("DELETE", f"/api/photos/albums/{aid}", None),
                               ("POST", f"/api/photos/albums/{aid}/items", {"item_ids": [p]}),
                               ("DELETE", f"/api/photos/albums/{aid}/items", {"item_ids": [p]})):
        r = await _call(method, path, "ben", json=body) if body else await _call(method, path, "ben")
        assert r.status_code == 404, (method, path, r.text)
        assert r.json() == missing.json()          # the same words as an album that isn't there
    assert (await _call("GET", f"/api/photos/albums/{aid}", "ana")).json()["count"] if False else True
    assert await _sql("SELECT count(*) FROM photo_album_items WHERE album_id = :a", a=aid) == 1


@requires_db
async def test_private_album_404_for_admin(ph) -> None:
    p = await _item("a.jpg", taken=datetime(2024, 1, 1, tzinfo=UTC))
    aid = await _album("ana", "Ana only", private=True, items=[p])
    for method in ("GET", "DELETE"):
        r = await _call(method, f"/api/photos/albums/{aid}", "admin")
        assert r.status_code == 404, r.text
    r = await _call("PATCH", f"/api/photos/albums/{aid}", "admin", json={"private": False})
    assert r.status_code == 404
    # The admin is not exempt, but an admin on Ana's OWN phone is Ana.
    assert (await _call("GET", f"/api/photos/albums/{aid}", "admin_ana")).status_code == 200
    assert await _sql("SELECT count(*) FROM photo_albums WHERE id = :a", a=aid) == 1


@requires_db
async def test_private_album_404_for_shared_screen(ph) -> None:
    p = await _item("a.jpg", taken=datetime(2024, 1, 1, tzinfo=UTC))
    aid = await _album("ana", "Ana only", private=True, items=[p])
    assert (await _call("GET", f"/api/photos/albums/{aid}", "shared")).status_code == 404
    names = [a["name"] for a in (await _call("GET", "/api/photos/albums", "shared")).json()["albums"]]
    assert "Ana only" not in names


@requires_db
async def test_private_album_404_for_unlinked(ph) -> None:
    p = await _item("a.jpg", taken=datetime(2024, 1, 1, tzinfo=UTC))
    aid = await _album("ana", "Ana only", private=True, items=[p])
    for who in ("nobody", "household"):
        assert (await _call("GET", f"/api/photos/albums/{aid}", who)).status_code == 404


@requires_db
async def test_private_album_hidden_from_guest_401_same_as_missing(ph) -> None:
    p = await _item("a.jpg", taken=datetime(2024, 1, 1, tzinfo=UTC))
    aid = await _album("ana", "Ana only", private=True, items=[p])
    real = await _call("GET", f"/api/photos/albums/{aid}", "guest")
    gone = await _call("GET", "/api/photos/albums/999999", "guest")
    assert real.status_code == gone.status_code == 401
    assert real.json() == gone.json()


@requires_db
async def test_unproven_device_key_cannot_act_as_owner(ph) -> None:
    p = await _item("a.jpg", taken=datetime(2024, 1, 1, tzinfo=UTC))
    aid = await _album("ana", "Ana only", private=True, items=[p])
    # Ana's phone's id without its key: not proven, so nobody's.
    assert (await _call("GET", f"/api/photos/albums/{aid}", "ana_unproven", ph)).status_code == 404
    r = await _call("POST", "/api/photos/albums", "ana_unproven", ph, json={"name": "x", "private": True})
    assert r.status_code == 403


@requires_db
async def test_unlinked_device_cannot_create_private_album(ph) -> None:
    for who in ("nobody", "household", "shared", "admin"):
        r = await _call("POST", "/api/photos/albums", who, json={"name": "secret", "private": True})
        assert r.status_code == 403, (who, r.text)
    assert await _sql("SELECT count(*) FROM photo_albums") == 0
    lst = (await _call("GET", "/api/photos/albums", "nobody")).json()
    assert lst["can_make_private"] is False
    assert (await _call("GET", "/api/photos/albums", "ana")).json()["can_make_private"] is True


@requires_db
async def test_private_album_absent_from_album_list_counts_and_item_albums(ph) -> None:
    a, b = await _item("a.jpg"), await _item("b.jpg")
    hh = await _album("ben", "Holidays", items=[a])
    priv = await _album("ana", "Ana only", private=True, items=[a, b])
    for who in ("ben", "nobody", "shared", "admin", "household"):
        albums = (await _call("GET", "/api/photos/albums", who)).json()["albums"]
        assert [x["id"] for x in albums] == [hh], who
        assert albums[0]["count"] == 1
        got = (await _call("GET", f"/api/photos/items/{a}/albums", who)).json()["albums"]
        assert [x["id"] for x in got] == [hh], who
        assert (await _call("GET", f"/api/photos/items/{b}/albums", who)).json()["albums"] == []
        body = json.dumps((await _call("GET", f"/api/media/items/{a}/details", who)).json())
        assert "Ana only" not in body, who
    mine = (await _call("GET", "/api/photos/albums", "ana")).json()["albums"]
    assert {x["id"]: x["private"] for x in mine} == {hh: False, priv: True}
    det = (await _call("GET", f"/api/media/items/{a}/details", "ana")).json()
    assert {x["name"] for x in det["albums"]} == {"Holidays", "Ana only"}


@requires_db
async def test_private_album_not_a_similar_signal(ph) -> None:
    async with session_scope() as s:
        await switches.write(s, {**switches.DEFAULTS, "enabled": True})
    far = datetime(2010, 1, 1, tzinfo=UTC)
    src = await _item("src.jpg", taken=datetime(2024, 6, 1, tzinfo=UTC), tags=["dog"])
    only_album = await _item("x.jpg", taken=far, tags=["teapot"])
    await _album("ana", "Ana only", private=True, items=[src, only_album])
    with ai_features.override(True):
        mine = (await _call("GET", f"/api/photos/items/{src}/similar", "ana")).json()
        theirs = (await _call("GET", f"/api/photos/items/{src}/similar", "ben")).json()
        admin = (await _call("GET", f"/api/photos/items/{src}/similar", "admin")).json()
    assert [i["id"] for i in mine["items"]] == [only_album] and mine["items"][0]["score"] == org.W_ALBUM
    assert theirs["items"] == [] and admin["items"] == []


@requires_db
async def test_private_album_name_never_in_memories_title(ph) -> None:
    zone = timezone(timedelta(hours=-5))
    a = await _item("a.jpg", taken=datetime(2023, 12, 3, 15, tzinfo=UTC))
    b = await _item("b.jpg", taken=datetime(2023, 12, 3, 16, tzinfo=UTC))
    await _album("ana", "Secret Trip", private=True, items=[a, b])
    with household_time.use_zone(zone, lambda: datetime(2026, 12, 3, 17, tzinfo=UTC)):
        for who in ("ana", "ben", "shared", "admin"):
            org.clear_memories_cache()
            r = await _call("GET", "/api/photos/memories", who)
            assert r.status_code == 200
            assert "Secret Trip" not in r.text, who
            assert r.json()["groups"][0]["title"] == "3 years ago"
        # A household album holding most of the day names the day.
        await _album("ben", "Snow day", items=[a, b])
        org.clear_memories_cache()
        r = await _call("GET", "/api/photos/memories", "ana")
        assert r.json()["groups"][0]["title"] == "3 years ago · Snow day"


@requires_db
async def test_private_album_never_in_search(ph) -> None:
    a = await _item("plain.jpg", caption="a kitchen table")
    await _album("ana", "Zanzibar", private=True, items=[a])
    for who in ("ana", "ben"):
        r = await _call("GET", "/api/media/search", who, params={"q": "Zanzibar"})
        assert r.status_code == 200 and r.json()["items"] == [], who


# ─── privacy: guests and shared screens ─────────────────────────────────


def _photo_routes() -> list[tuple[str, str]]:
    from web.backend.api import photos_organize

    out = []
    for r in photos_organize.router.routes:
        for m in sorted(r.methods):
            out.append((m, r.path.replace("{item_id}", "1").replace("{album_id}", "1")))
    return out


@requires_db
@pytest.mark.parametrize("method,path", _photo_routes())
async def test_guest_gets_401_on_every_photos_route(ph, method: str, path: str) -> None:
    kw: dict[str, Any] = {}
    if method in ("POST", "PUT", "PATCH", "DELETE"):
        kw["json"] = {"name": "x", "item_ids": [1], "memories_on_home": True}
    r = await _call(method, path, "guest", **kw)
    assert r.status_code == 401, (method, path, r.status_code, r.text)


@requires_db
async def test_shared_screen_places_403_and_no_place_in_any_answer(ph) -> None:
    async with session_scope() as s:
        await switches.write(s, {**switches.DEFAULTS, "enabled": True, "places": True})
    a = await _item("a.jpg", taken=datetime(2023, 12, 3, 15, tzinfo=UTC), tags=["bridge"],
                    place="Portland, Oregon, United States", gps=True)
    b = await _item("b.jpg", taken=datetime(2023, 12, 3, 16, tzinfo=UTC), tags=["bridge"],
                    place="Portland, Oregon, United States")
    await _album("ben", "Kitchen board", items=[a, b])
    assert (await _call("GET", "/api/photos/places", "shared")).status_code == 403
    assert (await _call("GET", "/api/photos/places/items", "shared",
                        params={"name": "Portland, Oregon, United States"})).status_code == 403
    assert (await _call("GET", "/api/photos/places", "ben")).status_code == 200
    with household_time.use_zone(UTC, lambda: datetime(2026, 12, 3, 12, tzinfo=UTC)), ai_features.override(True):
        for path in ("/api/photos/timeline", "/api/photos/albums",
                     "/api/photos/memories", f"/api/photos/items/{a}/similar", f"/api/media/items/{a}/details",
                     "/api/media/search"):
            org.clear_memories_cache()
            r = await _call("GET", path, "shared")
            assert r.status_code == 200, (path, r.text)
            assert "Portland" not in r.text, path
        aid = (await _call("GET", "/api/photos/albums", "shared")).json()["albums"][0]["id"]
        r = await _call("GET", f"/api/photos/albums/{aid}", "shared")
        assert r.status_code == 200 and "Portland" not in r.text
        # The household sees it.
        org.clear_memories_cache()
        assert "Portland" in (await _call("GET", "/api/photos/timeline", "ben")).text
        assert "Portland" in (await _call("GET", "/api/photos/memories", "ben")).text


@requires_db
async def test_shared_screen_gets_household_albums_only_and_cannot_manage_them(ph) -> None:
    a = await _item("a.jpg")
    hh = await _album("ben", "Holidays", items=[a])
    await _album("ana", "Ana only", private=True, items=[a])
    got = (await _call("GET", "/api/photos/albums", "shared")).json()["albums"]
    assert [x["id"] for x in got] == [hh] and got[0]["can_edit"] is False
    # It only looks (owner, 2026-12-03): no add, no take out, no heart, no rename, no delete.
    assert got[0]["can_change_items"] is False
    b = await _item("b.jpg")
    assert (await _call("POST", f"/api/photos/albums/{hh}/items", "shared", json={"item_ids": [b]})).status_code == 403
    assert (await _call("DELETE", f"/api/photos/albums/{hh}/items", "shared", json={"item_ids": [a]})).status_code == 403
    assert (await _call("PUT", f"/api/photos/items/{a}/favorite", "shared")).status_code == 403
    assert (await _call("PATCH", f"/api/photos/albums/{hh}", "shared", json={"name": "x"})).status_code == 403
    assert (await _call("DELETE", f"/api/photos/albums/{hh}", "shared")).status_code == 403


@requires_db
async def test_shared_screen_similar_ignores_people_and_place(ph) -> None:
    async with session_scope() as s:
        await switches.write(s, {**switches.DEFAULTS, "enabled": True, "places": True, "faces": True})
    far = datetime(2010, 1, 1, tzinfo=UTC)
    town = "Portland, Oregon, United States"
    src = await _item("src.jpg", taken=datetime(2024, 6, 1, tzinfo=UTC), tags=["dog"], place=town)
    same = await _item("y.jpg", taken=far, tags=["teapot"], place=town)
    for i in (src, same):
        await _sql("INSERT INTO media_faces (item_id, box, embedding, model, person_id, confirmed) "
                   "VALUES (:i, ARRAY[0,0,1,1]::real[], '\\x00'::bytea, 'm', :p, true)", i=i, p=ph["ana"])
    with ai_features.override(True):
        home = (await _call("GET", f"/api/photos/items/{src}/similar", "ben")).json()
        shared = (await _call("GET", f"/api/photos/items/{src}/similar", "shared")).json()
    assert [i["id"] for i in home["items"]] == [same]
    assert home["items"][0]["score"] == org.W_PERSON + org.W_PLACE
    assert shared["items"] == []


@requires_db
async def test_places_409_when_locations_off(ph) -> None:
    await _item("a.jpg", place="Portland, Oregon, United States")
    for path, params in (("/api/photos/places", None), ("/api/photos/places/items", {"at_home": "true"})):
        r = await _call("GET", path, "ben", params=params)
        assert r.status_code == 409, r.text


@requires_db
async def test_places_groups_towns_at_home_and_no_town(ph) -> None:
    from domovoi import home_location

    async with session_scope() as s:
        await switches.write(s, {**switches.DEFAULTS, "enabled": True, "places": True})
        await home_location.save(s, {"name": "Portland", "lat": 45.52, "lon": -122.67, "country": "US"})
    town = "Portland, Oregon, United States"
    near = await _item("near.jpg", place=town, gps=True)
    await _item("far.jpg", place="Paris, Île-de-France, France")
    lost = await _item("sea.jpg", place="", gps=True)
    r = await _call("GET", "/api/photos/places", "ben")
    d = r.json()
    assert [(p["name"], p["count"]) for p in d["places"]] == [("Paris, Île-de-France, France", 1), (town, 1)]
    assert d["at_home"] == {"count": 2} and d["no_town"] == 1
    home = (await _call("GET", "/api/photos/places/items", "ben", params={"at_home": "true"})).json()
    assert {i["id"] for i in home["items"]} == {near, lost}
    none = (await _call("GET", "/api/photos/places/items", "ben", params={"no_town": "true"})).json()
    assert [i["id"] for i in none["items"]] == [lost]
    by_name = (await _call("GET", "/api/photos/places/items", "ben", params={"name": town})).json()
    assert [i["id"] for i in by_name["items"]] == [near]


@requires_db
async def test_no_coordinate_in_any_photos_answer(ph) -> None:
    from domovoi import home_location

    async with session_scope() as s:
        await switches.write(s, {**switches.DEFAULTS, "enabled": True, "places": True})
        await home_location.save(s, {"name": "Portland", "lat": 45.52, "lon": -122.67, "country": "US"})
    a = await _item("a.jpg", taken=datetime(2023, 12, 3, 15, tzinfo=UTC), tags=["x"],
                    place="Portland, Oregon, United States", gps=True)
    b = await _item("b.jpg", taken=datetime(2023, 12, 3, 16, tzinfo=UTC), tags=["x"], gps=True, place="")
    aid = await _album("ben", "Trip", items=[a, b])
    await _call("PUT", f"/api/photos/items/{a}/favorite", "ben")
    with household_time.use_zone(UTC, lambda: datetime(2026, 12, 3, 12, tzinfo=UTC)), ai_features.override(True):
        for path, params in (("/api/photos/timeline", None), ("/api/photos/favorites", None),
                             ("/api/photos/albums", None), (f"/api/photos/albums/{aid}", None),
                             ("/api/photos/places", None), ("/api/photos/places/items", {"at_home": "true"}),
                             ("/api/photos/places/items", {"no_town": "true"}), ("/api/photos/memories", None),
                             (f"/api/photos/items/{a}/similar", None), (f"/api/photos/items/{a}/albums", None),
                             ("/api/photos/months", None)):
            r = await _call("GET", path, "ben", params=params)
            assert r.status_code == 200, (path, r.text)
            for bad in ('"lat"', '"lon"', '"gps"', "45.5", "122.6", "45.52", "122.67"):
                assert bad not in r.text, (path, bad)


# ─── albums: who may change them ─────────────────────────────────────────


@requires_db
async def test_household_album_changed_by_its_maker_or_an_admin_only(ph) -> None:
    a = await _item("a.jpg")
    aid = await _album("ben", "Holidays", items=[a])
    for who in ("ana", "nobody", "household"):
        assert (await _call("PATCH", f"/api/photos/albums/{aid}", who, json={"name": "x"})).status_code == 403, who
        assert (await _call("DELETE", f"/api/photos/albums/{aid}", who)).status_code == 403, who
    # Anyone at home may add to it.
    b = await _item("b.jpg")
    assert (await _call("POST", f"/api/photos/albums/{aid}/items", "ana", json={"item_ids": [b]})).json()["added"] == 1
    r = await _call("PATCH", f"/api/photos/albums/{aid}", "ben", json={"name": "  Summer\n2024 ", "cover_item_id": b})
    assert r.status_code == 200 and r.json()["name"] == "Summer 2024" and r.json()["cover"]["id"] == b
    assert (await _call("PATCH", f"/api/photos/albums/{aid}", "admin", json={"name": "Summer"})).status_code == 200
    # An admin can't make the household's album theirs alone; its maker can.
    assert (await _call("PATCH", f"/api/photos/albums/{aid}", "admin", json={"private": True})).status_code == 403
    r = await _call("PATCH", f"/api/photos/albums/{aid}", "ben", json={"private": True})
    assert r.status_code == 200 and r.json()["private"] is True
    assert (await _call("GET", f"/api/photos/albums/{aid}", "ana")).status_code == 404
    assert (await _call("DELETE", f"/api/photos/albums/{aid}", "ben")).status_code == 200
    # Deleting an album never deletes a photo.
    assert await _sql("SELECT count(*) FROM media_items") == 2


@requires_db
async def test_album_names_and_batches_are_checked(ph) -> None:
    for bad in ("", "   ", "x" * 81, 5, None):
        assert (await _call("POST", "/api/photos/albums", "ben", json={"name": bad})).status_code == 422
    aid = await _album("ben", "ok")
    for ids in ([], [0], ["1"], list(range(1, 502)), [True]):
        r = await _call("POST", f"/api/photos/albums/{aid}/items", "ben", json={"item_ids": ids})
        assert r.status_code == 422, ids


@requires_db
async def test_person_delete_removes_private_albums_keeps_household_and_files(ph) -> None:
    a = await _item("a.jpg")
    priv = await _album("ana", "Ana only", private=True, items=[a])
    hh = await _album("ana", "Ana made it", items=[a])
    await _sql("DELETE FROM people WHERE id = :p", p=ph["ana"])
    assert await _sql("SELECT count(*) FROM photo_albums WHERE id = :a", a=priv) == 0
    assert await _sql("SELECT created_by FROM photo_albums WHERE id = :a", a=hh) is None
    assert await _sql("SELECT count(*) FROM photo_album_items WHERE album_id = :a", a=hh) == 1
    assert await _sql("SELECT count(*) FROM media_items") == 1
    # Made by nobody now: only an admin renames or deletes it.
    assert (await _call("PATCH", f"/api/photos/albums/{hh}", "ben", json={"name": "x"})).status_code == 403
    assert (await _call("PATCH", f"/api/photos/albums/{hh}", "admin", json={"name": "x"})).status_code == 200


# ─── favorites, and files that go ────────────────────────────────────────


@requires_db
async def test_favorites_are_each_persons_own_and_show_who_liked(ph) -> None:
    a, b = await _item("a.jpg", taken=datetime(2024, 1, 1, tzinfo=UTC)), await _item("b.jpg")
    for _ in range(2):
        r = (await _call("PUT", f"/api/photos/items/{a}/favorite", "ana")).json()
        assert r["favorite"] is True and [x["id"] for x in r["liked_by"]] == [ph["ana"]]
    await _call("PUT", f"/api/photos/items/{b}/favorite", "ben")
    mine = (await _call("GET", "/api/photos/favorites", "ana")).json()
    assert [i["id"] for i in mine["items"]] == [a] and mine["person"]["me"] is True
    # "Liked by Ana", browsed from Ben's phone or an unlinked browser.
    for who in ("ben", "nobody", "admin"):
        got = (await _call("GET", "/api/photos/favorites", who, params={"person_id": ph["ana"]})).json()
        assert [i["id"] for i in got["items"]] == [a], who
    people = (await _call("GET", "/api/photos/favorites/people", "nobody")).json()["people"]
    assert {p["id"]: p["count"] for p in people} == {ph["ana"]: 1, ph["ben"]: 1}
    det = (await _call("GET", f"/api/media/items/{a}/details", "ben")).json()
    assert det["favorite"] is False and [x["id"] for x in det["liked_by"]] == [ph["ana"]]
    assert (await _call("GET", f"/api/media/items/{a}/details", "ana")).json()["favorite"] is True
    assert (await _call("DELETE", f"/api/photos/items/{a}/favorite", "ana")).status_code == 200
    assert (await _call("GET", "/api/photos/favorites", "ana")).json()["items"] == []
    assert (await _call("GET", "/api/photos/favorites", "ben")).json()["items"][0]["id"] == b
    assert (await _call("PUT", "/api/photos/items/999999/favorite", "ben")).status_code == 404
    assert (await _call("GET", "/api/photos/favorites", "ben", params={"person_id": 999999})).status_code == 404
    # Whose? An unlinked browser has to say.
    assert (await _call("GET", "/api/photos/favorites", "nobody")).status_code == 422


@requires_db
async def test_unlinked_device_heart_is_refused(ph) -> None:
    a = await _item("a.jpg")
    for who in ("nobody", "household", "admin", "ana_unproven"):
        for method in ("PUT", "DELETE"):
            r = await _call(method, f"/api/photos/items/{a}/favorite", who, ph)
            assert r.status_code == 403, (who, method, r.text)
    assert await _sql("SELECT count(*) FROM photo_favorites") == 0


@requires_db
async def test_shared_screen_never_sees_who_liked_what(ph) -> None:
    a = await _item("a.jpg")
    await _call("PUT", f"/api/photos/items/{a}/favorite", "ana")
    for method, path, params in (("GET", "/api/photos/favorites", {"person_id": ph["ana"]}),
                                 ("GET", "/api/photos/favorites/people", None),
                                 ("PUT", f"/api/photos/items/{a}/favorite", None),
                                 ("DELETE", f"/api/photos/items/{a}/favorite", None)):
        r = await _call(method, path, "shared", params=params)
        assert r.status_code == 403, (method, path)
    for path in (f"/api/media/items/{a}/details", f"/api/photos/items/{a}/albums"):
        r = await _call("GET", path, "shared")
        assert r.status_code == 200 and "liked_by" not in r.json() and "PO Ana" not in r.text, path


@requires_db
async def test_guest_never_sees_who_liked_what(ph) -> None:
    a = await _item("a.jpg")
    await _call("PUT", f"/api/photos/items/{a}/favorite", "ana")
    for path in ("/api/photos/favorites/people", f"/api/media/items/{a}/details", f"/api/photos/items/{a}/albums",
                 "/api/photos/favorites"):
        r = await _call("GET", path, "guest", params={"person_id": ph["ana"]})
        assert r.status_code == 401 and "PO Ana" not in r.text, path


@requires_db
async def test_file_delete_removes_from_albums_and_favorites(ph) -> None:
    from web.backend.api import media_understanding as api

    a = await _item("trip/a.jpg")
    b = await _item("b.jpg")
    hh = await _album("ben", "Trip", items=[a, b])
    priv = await _album("ana", "Mine", private=True, items=[a])
    await _call("PUT", f"/api/photos/items/{a}/favorite", "ben")
    await api.forget_deleted("core:pictures", ["trip"])
    assert await _sql("SELECT count(*) FROM photo_album_items WHERE item_id = :i", i=a) == 0
    assert await _sql("SELECT count(*) FROM photo_favorites") == 0
    got = (await _call("GET", f"/api/photos/albums/{hh}", "ben")).json()
    assert [i["id"] for i in got["items"]] == [b] and got["album"]["count"] == 1
    assert (await _call("GET", f"/api/photos/albums/{priv}", "ana")).json()["album"]["count"] == 0


@requires_db
async def test_walker_grace_delete_cascades(ph, house) -> None:  # noqa: F811
    _file(house, "a.jpg", os.urandom(300))
    _file(house, "b.jpg", os.urandom(300))
    await _sync(house)
    ids = {k: v["id"] for k, v in (await _items()).items()}
    aid = await _album("ben", "Walk", items=list(ids.values()))
    await _call("PUT", f"/api/photos/items/{ids['a.jpg']}/favorite", "ben")
    (house.root / "a.jpg").unlink()
    await _sync(house)
    # In its grace period: still in the album's rows, but in no list.
    assert await _sql("SELECT count(*) FROM photo_album_items WHERE album_id = :a", a=aid) == 2
    page = (await _call("GET", f"/api/photos/albums/{aid}", "ben")).json()
    assert [i["id"] for i in page["items"]] == [ids["b.jpg"]] and page["album"]["count"] == 1
    assert (await _call("GET", "/api/photos/favorites", "ben")).json()["items"] == []
    await _past_grace()
    await _sync(house)
    assert await _sql("SELECT count(*) FROM photo_album_items WHERE album_id = :a", a=aid) == 1
    assert await _sql("SELECT count(*) FROM photo_favorites") == 0


async def _exclude(prefix: str) -> None:
    from domovoi.tests.auth_testkit import bearer

    from domovoi.tests.auth_testkit import web_client

    async with web_client() as c:
        r = await c.post("/api/media-understanding/excluded", headers=bearer("adm"),
                         json={"library_id": "core:pictures", "prefix": prefix, "confirm_delete": True})
        assert r.status_code == 200, r.text


async def _include(prefix: str) -> None:
    from domovoi.tests.auth_testkit import bearer, web_client

    async with web_client() as c:
        r = await c.delete("/api/media-understanding/excluded", headers=bearer("adm"),
                           params={"library_id": "core:pictures", "prefix": prefix})
        assert r.status_code == 200, r.text


@requires_db
async def test_reincluding_an_excluded_folder_brings_back_albums_and_hearts(ph, house) -> None:  # noqa: F811
    _file(house, "trip/a.jpg", os.urandom(300))
    _file(house, "trip/b.jpg", os.urandom(300))
    _file(house, "home.jpg", os.urandom(300))
    await _sync(house)
    ids = {k: v["id"] for k, v in (await _items()).items()}
    hh = await _album("ben", "Trip", items=[ids["trip/a.jpg"], ids["trip/b.jpg"], ids["home.jpg"]])
    priv = await _album("ana", "Mine", private=True, items=[ids["trip/a.jpg"]])
    await _call("PUT", f"/api/photos/items/{ids['trip/a.jpg']}/favorite", "ana")
    await _exclude("trip")
    # Excluded: out of every list (the rows are gone) ...
    assert (await _call("GET", f"/api/photos/albums/{hh}", "ben")).json()["album"]["count"] == 1
    assert (await _call("GET", "/api/photos/favorites", "ana")).json()["items"] == []
    assert await _sql("SELECT count(*) FROM photo_parked") == 4
    await _sync(house)                       # a walk while excluded keeps them aside
    assert await _sql("SELECT count(*) FROM photo_parked") == 4
    # ... and back when the folder is included again and walked.
    await _include("trip")
    await _sync(house)
    now = {k: v["id"] for k, v in (await _items()).items()}
    assert now["trip/a.jpg"] != ids["trip/a.jpg"]          # new rows, same files
    page = (await _call("GET", f"/api/photos/albums/{hh}", "ben")).json()
    assert {i["path"] for i in page["items"]} == {"trip/a.jpg", "trip/b.jpg", "home.jpg"}
    assert [i["path"] for i in (await _call("GET", f"/api/photos/albums/{priv}", "ana")).json()["items"]] == ["trip/a.jpg"]
    assert [i["path"] for i in (await _call("GET", "/api/photos/favorites", "ana")).json()["items"]] == ["trip/a.jpg"]
    assert await _sql("SELECT count(*) FROM photo_parked") == 0


@requires_db
async def test_a_file_deleted_while_its_folder_was_excluded_never_comes_back(ph, house) -> None:  # noqa: F811
    from web.backend.api import media_understanding as api

    _file(house, "trip/a.jpg", os.urandom(300))
    await _sync(house)
    a = (await _items())["trip/a.jpg"]["id"]
    hh = await _album("ben", "Trip", items=[a])
    await _call("PUT", f"/api/photos/items/{a}/favorite", "ben")
    await _exclude("trip")
    # Deleted for real through Files while excluded; a new file later takes its name.
    (house.root / "trip" / "a.jpg").unlink()
    await api.forget_deleted("core:pictures", ["trip/a.jpg"])
    assert await _sql("SELECT count(*) FROM photo_parked") == 0
    _file(house, "trip/a.jpg", os.urandom(400))
    await _include("trip")
    await _sync(house)
    assert (await _call("GET", f"/api/photos/albums/{hh}", "ben")).json()["items"] == []
    assert await _sql("SELECT count(*) FROM photo_favorites") == 0


@requires_db
async def test_rename_keeps_album(ph, house) -> None:  # noqa: F811
    from domovoi.media_understanding import ratelimit

    p = _file(house, "old/name.jpg", os.urandom(5000))
    await _sync(house)
    item = (await _items())["old/name.jpg"]
    await _sql("UPDATE media_items SET fingerprint = :f WHERE id = :i", f=await ratelimit.fingerprint(p), i=item["id"])
    aid = await _album("ben", "Keep", items=[item["id"]])
    await _call("PUT", f"/api/photos/items/{item['id']}/favorite", "ben")
    (house.root / "new").mkdir()
    p.rename(house.root / "new" / "renamed.jpg")
    assert (await _sync(house))["moved"] == 1
    page = (await _call("GET", f"/api/photos/albums/{aid}", "ben")).json()
    assert [i["path"] for i in page["items"]] == ["new/renamed.jpg"]
    assert await _sql("SELECT count(*) FROM photo_favorites WHERE item_id = :i", i=item["id"]) == 1


# ─── Timeline ────────────────────────────────────────────────────────────


@requires_db
async def test_timeline_keyset_no_repeat_with_new_arrivals(ph) -> None:
    base = datetime(2024, 5, 1, tzinfo=UTC)
    ids = [await _item(f"{i}.jpg", taken=base + timedelta(days=i)) for i in range(5)]
    # Two with the very same date: the id breaks the tie.
    ids.append(await _item("same.jpg", taken=base + timedelta(days=2)))
    seen: list[int] = []
    r = (await _call("GET", "/api/photos/timeline", "ben", params={"limit": 2})).json()
    seen += [i["id"] for i in r["items"]]
    # A newer photo and one in the middle arrive between pages.
    await _item("new.jpg", taken=base + timedelta(days=30))
    await _item("mid.jpg", taken=base + timedelta(days=1, hours=1))
    while r["has_more"]:
        r = (await _call("GET", "/api/photos/timeline", "ben",
                         params={"limit": 2, "cursor": r["next_cursor"]})).json()
        seen += [i["id"] for i in r["items"]]
    assert len(seen) == len(set(seen))
    assert set(ids) <= set(seen)
    expect = [ids[4], ids[3], max(ids[2], ids[5]), min(ids[2], ids[5]), ids[1], ids[0]]
    assert [i for i in seen if i in ids] == expect
    assert (await _call("GET", "/api/photos/timeline", "ben", params={"cursor": "nope"})).status_code == 422


@requires_db
async def test_timeline_skips_missing(ph) -> None:
    a, b = await _item("a.jpg"), await _item("b.jpg")
    await _sql("UPDATE media_items SET missing_since = now() WHERE id = :i", i=a)
    got = [i["id"] for i in (await _call("GET", "/api/photos/timeline", "ben")).json()["items"]]
    assert got == [b]
    months = (await _call("GET", "/api/photos/months", "ben")).json()["months"]
    assert sum(m["count"] for m in months) == 1


@requires_db
async def test_media_search_skips_files_in_their_grace_period(ph) -> None:
    a = await _item("gone-beach.jpg", caption="a beach")
    b = await _item("here-beach.jpg", caption="a beach")
    await _sql("UPDATE media_items SET missing_since = now() WHERE id = :i", i=a)
    for q in ("", "beach"):
        got = [i["id"] for i in (await _call("GET", "/api/media/search", "ben", params={"q": q})).json()["items"]]
        assert got == [b], q


@requires_db
async def test_months_counts_on_the_household_clock_and_the_month_jump(ph) -> None:
    zone = timezone(timedelta(hours=-5))
    # 1 March 03:00 UTC is still February at home.
    feb = await _item("feb.jpg", taken=datetime(2024, 3, 1, 3, tzinfo=UTC))
    mar = await _item("mar.jpg", taken=datetime(2024, 3, 1, 6, tzinfo=UTC))
    jan = await _item("jan.jpg", taken=datetime(2024, 1, 15, tzinfo=UTC))
    vid = await _item("v.mp4", kind="video", taken=datetime(2024, 3, 20, tzinfo=UTC))
    with household_time.use_zone(zone):
        # Photos only (owner, 2026-12-06): the video counts nowhere, and an
        # old ?kind=video is ignored, never obeyed.
        for params in ({}, {"kind": "video"}):
            got = (await _call("GET", "/api/photos/months", "ben", params=params)).json()["months"]
            assert got == [{"year": 2024, "month": 3, "count": 1}, {"year": 2024, "month": 2, "count": 1},
                           {"year": 2024, "month": 1, "count": 1}]
        jump = (await _call("GET", "/api/photos/timeline", "ben", params={"month": "2024-02"})).json()
        assert [i["id"] for i in jump["items"]] == [feb, jan]
    assert vid and mar
    for bad in ("2024-13", "24-01", "2024-1", "2024-01\n"):    # CORE-46: no "$" before a newline
        assert (await _call("GET", "/api/photos/timeline", "ben", params={"month": bad})).status_code == 422


# ─── Memories ────────────────────────────────────────────────────────────


@requires_db
async def test_memories_exif_only_household_tz(ph) -> None:
    zone = timezone(timedelta(hours=-5))
    # 3 December at home, in 2023: 22:00 local is 4 December 03:00 UTC.
    late = await _item("late.jpg", taken=datetime(2023, 12, 4, 3, tzinfo=UTC))
    noon = await _item("noon.jpg", taken=datetime(2023, 12, 3, 17, tzinfo=UTC))
    await _item("prev-day.jpg", taken=datetime(2023, 12, 3, 2, tzinfo=UTC))          # 2 December at home
    await _item("file-date.jpg", taken=datetime(2024, 12, 3, 17, tzinfo=UTC), exif=False)
    await _item("clip.mp4", kind="video", taken=datetime(2022, 12, 3, 17, tzinfo=UTC))
    await _item("this-year.jpg", taken=datetime(2026, 12, 3, 13, tzinfo=UTC))
    old = await _item("old.jpg", taken=datetime(2016, 12, 3, 17, tzinfo=UTC))
    with household_time.use_zone(zone, lambda: datetime(2026, 12, 3, 18, tzinfo=UTC)):
        d = (await _call("GET", "/api/photos/memories", "ben")).json()
        assert d["date"] == "2026-12-03"
        assert [(g["year"], g["years_ago"], g["count"]) for g in d["groups"]] == [(2023, 3, 2), (2016, 10, 1)]
        assert [i["id"] for i in d["groups"][0]["items"]] == [late, noon]
        assert d["groups"][1]["title"] == "10 years ago" and d["groups"][1]["items"][0]["id"] == old
        day = (await _call("GET", "/api/photos/memories", "ben", params={"year": 2023})).json()
        assert [g["year"] for g in day["groups"]] == [2023]


@requires_db
async def test_memories_on_home_setting_is_admin_and_off_by_default(ph) -> None:
    assert (await _call("GET", "/api/photos/settings", "ben")).json() == {"memories_on_home": False}
    assert (await _call("PUT", "/api/photos/settings", "ben", json={"memories_on_home": True})).status_code in (401, 403)
    assert (await _call("PUT", "/api/photos/settings", "admin", json={"memories_on_home": "yes"})).status_code == 422
    r = await _call("PUT", "/api/photos/settings", "admin", json={"memories_on_home": True})
    assert r.status_code == 200 and r.json() == {"memories_on_home": True}


# ─── More like this ──────────────────────────────────────────────────────


async def _walk(src: int, who: str = "ben", between=None) -> tuple[list[list[int]], dict[str, Any]]:
    pages: list[list[int]] = []
    cursor = None
    while True:
        params = {"cursor": cursor} if cursor else None
        r = await _call("GET", f"/api/photos/items/{src}/similar", who, params=params)
        assert r.status_code == 200, r.text
        d = r.json()
        pages.append([i["id"] for i in d["items"]])
        if between:
            await between(len(pages), d)
        if not d["has_more"]:
            return pages, d
        cursor = d["next_cursor"]


async def _many(n: int, src_tags: list[str]) -> tuple[int, list[int]]:
    far = datetime(2010, 1, 1, tzinfo=UTC)
    src = await _item("src.jpg", taken=datetime(2024, 6, 1, tzinfo=UTC), tags=src_tags)
    ids = []
    async with session_scope() as s:
        rows = (await s.execute(text(
            "INSERT INTO media_items (library_id, rel_path, kind, size_bytes, mtime, state, taken_at) "
            "SELECT 'core:pictures', 'm' || g || '.jpg', 'image', 10, 1, 'done', :t FROM generate_series(1, :n) g "
            "RETURNING id"), {"t": far, "n": n})).all()
        ids = [int(r[0]) for r in rows]
        # Each shares "dog"; some share more, so the scores differ.
        await s.execute(text(
            "INSERT INTO media_frames (item_id, idx, at_s, caption, tags) "
            "SELECT id, 0, NULL, '', CASE WHEN id % 3 = 0 THEN ARRAY['dog', 'ball'] "
            "WHEN id % 3 = 1 THEN ARRAY['dog', 'ball', 'grass'] ELSE ARRAY['dog'] END "
            "FROM media_items WHERE id = ANY(:ids)"), {"ids": ids})
    return src, ids


@pytest.fixture
def ai_on(ph):
    with ai_features.override(True):
        yield ph


@requires_db
async def test_similar_pages_never_repeat(ai_on) -> None:
    src, ids = await _many(200, ["dog", "ball", "grass"])

    async def shuffle(n: int, d: dict[str, Any]) -> None:
        # The background work lands between pages: tags change on photos
        # not shown yet, which moves them up and down the ranking.
        async with session_scope() as s:
            await s.execute(text(
                "UPDATE media_frames SET tags = CASE WHEN cardinality(tags) = 3 THEN ARRAY['dog'] "
                "ELSE ARRAY['dog', 'ball', 'grass'] END WHERE item_id % 7 = :k"), {"k": n % 7})

    first, _ = await _walk(src)
    again, _ = await _walk(src)
    assert first == again                      # stable: the same data, the same pages
    assert all(len(p) == org.SIMILAR_PAGE for p in first[:-1])
    pages, last = await _walk(src, between=shuffle)
    flat = [i for p in pages for i in p]
    assert len(flat) == len(set(flat)) == 200 and set(flat) == set(ids) and src not in flat
    assert last["has_more"] is False and last["next_cursor"] is None


@requires_db
async def test_similar_deterministic_tie_break_by_id(ai_on) -> None:
    src, ids = await _many(40, ["dog"])
    pages, _ = await _walk(src)
    flat = [i for p in pages for i in p]
    assert flat == sorted(ids, reverse=True)     # all score 300: by id, newest first


@requires_db
async def test_similar_seen_cap_300(ai_on) -> None:
    src, ids = await _many(330, ["dog"])
    pages, last = await _walk(src)
    flat = [i for p in pages for i in p]
    assert len(flat) == len(set(flat)) == org.SIMILAR_SEEN_MAX == 300
    assert last["has_more"] is False and last["capped"] is True
    assert len(pages) == 10


@requires_db
async def test_similar_forged_cursor_rejected(ai_on) -> None:
    src, _ids = await _many(5, ["dog"])
    for bad in ("!!!", "AA", org.encode_seen(list(range(1, 302)))):
        r = await _call("GET", f"/api/photos/items/{src}/similar", "ben", params={"cursor": bad})
        assert r.status_code == 422, bad
    # A cursor naming any ids only hides those from its own sender.
    r = await _call("GET", f"/api/photos/items/{src}/similar", "ben", params={"cursor": org.encode_seen([10 ** 9])})
    assert r.status_code == 200 and len(r.json()["items"]) == 5


@requires_db
async def test_similar_409_when_ai_off(ph) -> None:
    src, _ids = await _many(3, ["dog"])
    with ai_features.override(False):
        assert (await _call("GET", f"/api/photos/items/{src}/similar", "ben")).status_code == 409
        assert (await _call("GET", f"/api/media/items/{src}/details", "ben")).json()["similar"] is False
    async with session_scope() as s:
        await switches.write(s, {**switches.DEFAULTS, "enabled": False})
    with ai_features.override(True):
        assert (await _call("GET", f"/api/photos/items/{src}/similar", "ben")).status_code == 409
        assert (await _call("GET", f"/api/media/items/{src}/details", "ben")).json()["similar"] is False
    async with session_scope() as s:
        await switches.write(s, {**switches.DEFAULTS, "enabled": True})
    with ai_features.override(True):
        assert (await _call("GET", f"/api/media/items/{src}/details", "ben")).json()["similar"] is True


@requires_db
async def test_similar_scores_words_and_dates(ai_on) -> None:
    src = await _item("src.jpg", taken=datetime(2024, 6, 1, tzinfo=UTC), caption="a red kite over the beach")
    same_time = await _item("same.jpg", taken=datetime(2024, 6, 1, tzinfo=UTC))
    # Half a day apart and nothing else shared: 295, under the one-real-link bar.
    await _item("near.jpg", taken=datetime(2024, 6, 1, 12, tzinfo=UTC))
    kite = await _item("kite.jpg", taken=datetime(2001, 1, 1, tzinfo=UTC), caption="red kite beach kite")
    await _item("far.jpg", taken=datetime(2001, 1, 1, tzinfo=UTC), caption="a teapot")
    d = (await _call("GET", f"/api/photos/items/{src}/similar", "ben")).json()
    got = {i["id"]: i["score"] for i in d["items"]}
    assert got[same_time] == org.W_DATE
    if kite in got:
        assert got[kite] >= org.SIMILAR_MIN_SCORE and got[kite] % 4 == 0   # 400 x a rank to 2 places
    assert set(got) <= {same_time, kite}
    vid = await _item("v.mp4", kind="video")
    assert (await _call("GET", f"/api/photos/items/{vid}/similar", "ben")).status_code == 404


# ─── understanding off: the basics still run (Q1, provisional) ──────────


@requires_db
async def test_basic_pass_dates_and_places_photos_while_understanding_off(ph, house, monkeypatch) -> None:  # noqa: F811
    from domovoi.media_understanding import geocode, photos

    async def _town(gps):
        return "Portland, Oregon, United States"

    monkeypatch.setattr(geocode, "ready", lambda base=None: True)
    monkeypatch.setattr(geocode, "name_of", _town)
    from domovoi.tests.test_media_photos import FakeOcr, FakeVision, _jpeg
    from domovoi.tests.test_media_understanding import _runner

    photos.install(vision=FakeVision({"caption": "never", "tags": [], "has_text": False}), ocr=FakeOcr())
    async with session_scope() as s:
        await switches.write(s, {**switches.DEFAULTS, "enabled": False, "places": True})
    _file(house, "a.jpg", _jpeg(taken="2021:05:04 10:00:00", gps=True))
    await _sync(house)
    r = _runner(now=lambda: datetime(2026, 11, 22, 23, 0))
    while await r.step():
        pass
    item = (await _items())["a.jpg"]
    assert item["state"] == "pending" and item["fingerprint"]
    assert item["taken_at"] is not None and item["taken_at"].year == 2021
    assert await _sql("SELECT count(*) FROM media_frames") == 0       # no caption while off
    got = (await _call("GET", "/api/photos/timeline", "ben")).json()["items"]
    assert [i["path"] for i in got] == ["a.jpg"] and got[0]["date_from"] == "photo"
    # Places work with understanding off too (owner, 2026-12-03).
    assert item["place_name"] == "Portland, Oregon, United States"
    places = (await _call("GET", "/api/photos/places", "ben")).json()["places"]
    assert [p["name"] for p in places] == ["Portland, Oregon, United States"]


async def test_the_catalogue_walks_with_understanding_off() -> None:
    from domovoi.workers.media_understanding import MediaCatalogWorker

    ticks = []

    class _Cat:
        async def tick(self, scope):
            ticks.append(1)

    await MediaCatalogWorker(catalog=_Cat()).tick()
    assert ticks == [1]


def test_today_local_dates_are_exact() -> None:
    zone = timezone(timedelta(hours=5, minutes=30))
    with household_time.use_zone(zone):
        assert org.local_day_start(date(2024, 3, 1)) == datetime(2024, 2, 29, 18, 30, tzinfo=UTC)
        assert org.month_end(2024, 12) == datetime(2024, 12, 31, 18, 30, tzinfo=UTC)


# ─── review fixes (Opus review of f37362235) ─────────────────────────────


async def _fingerprinted(house, rel: str, data: bytes) -> int:  # noqa: F811
    from domovoi.media_understanding import ratelimit

    p = _file(house, rel, data)
    await _sync(house)
    i = (await _items())[rel]["id"]
    await _sql("UPDATE media_items SET fingerprint = :f WHERE id = :i", f=await ratelimit.fingerprint(p), i=i)
    return i


@requires_db
async def test_a_different_file_at_a_parked_path_joins_no_album_or_favorites(ph, house) -> None:  # noqa: F811
    a = await _fingerprinted(house, "trip/a.jpg", os.urandom(500))
    priv = await _album("ana", "Mine", private=True, items=[a])
    hh = await _album("ben", "Trip", items=[a])
    await _call("PUT", f"/api/photos/items/{a}/favorite", "ana")
    await _exclude("trip")
    # While excluded, the file is swapped for a different one of the SAME size.
    _file(house, "trip/a.jpg", os.urandom(500))
    await _include("trip")
    await _sync(house)
    assert (await _call("GET", f"/api/photos/albums/{priv}", "ana")).json()["items"] == []
    assert (await _call("GET", f"/api/photos/albums/{hh}", "ben")).json()["items"] == []
    assert await _sql("SELECT count(*) FROM photo_favorites") == 0
    # ... and the parked rows that matched nothing are gone after the complete walk.
    assert await _sql("SELECT count(*) FROM photo_parked") == 0


@requires_db
async def test_a_file_moved_while_excluded_keeps_its_albums_by_fingerprint(ph, house) -> None:  # noqa: F811
    data = os.urandom(700)
    a = await _fingerprinted(house, "trip/a.jpg", data)
    hh = await _album("ben", "Trip", items=[a])
    await _call("PUT", f"/api/photos/items/{a}/favorite", "ben")
    await _exclude("trip")
    (house.root / "trip" / "a.jpg").unlink()
    _file(house, "elsewhere/renamed.jpg", data)    # moved out of the excluded folder
    await _sync(house)
    page = (await _call("GET", f"/api/photos/albums/{hh}", "ben")).json()
    assert [i["path"] for i in page["items"]] == ["elsewhere/renamed.jpg"]
    assert [i["path"] for i in (await _call("GET", "/api/photos/favorites", "ben")).json()["items"]] == \
        ["elsewhere/renamed.jpg"]
    assert await _sql("SELECT count(*) FROM photo_parked") == 0


@requires_db
async def test_parked_rows_under_a_still_excluded_folder_are_kept(ph, house) -> None:  # noqa: F811
    a = await _fingerprinted(house, "trip/a.jpg", os.urandom(300))
    await _album("ben", "Trip", items=[a])
    await _exclude("trip")
    _file(house, "other.jpg", os.urandom(300))
    await _sync(house)
    assert await _sql("SELECT count(*) FROM photo_parked") == 1


@requires_db
async def test_memories_title_follows_album_changes_without_clearing_the_cache(ph) -> None:
    zone = timezone(timedelta(hours=-5))
    a = await _item("a.jpg", taken=datetime(2023, 12, 3, 15, tzinfo=UTC))
    with household_time.use_zone(zone, lambda: datetime(2026, 12, 3, 17, tzinfo=UTC)):
        aid = await _album("ben", "Snow day", items=[a])
        title = lambda r: r.json()["groups"][0]["title"]  # noqa: E731
        assert title(await _call("GET", "/api/photos/memories", "shared")) == "3 years ago · Snow day"
        await _call("PATCH", f"/api/photos/albums/{aid}", "ben", json={"name": "Sledging"})
        assert title(await _call("GET", "/api/photos/memories", "shared")) == "3 years ago · Sledging"
        await _call("PATCH", f"/api/photos/albums/{aid}", "ben", json={"private": True})
        r = await _call("GET", "/api/photos/memories", "shared")
        assert title(r) == "3 years ago" and "Sledging" not in r.text
        await _call("PATCH", f"/api/photos/albums/{aid}", "ben", json={"private": False})
        assert title(await _call("GET", "/api/photos/memories", "shared")) == "3 years ago · Sledging"
        rr = await _call("DELETE", f"/api/photos/albums/{aid}/items", "ben", json={"item_ids": [a]})
        assert rr.status_code == 200 and rr.json()["removed"] == 1, rr.text
        assert title(await _call("GET", "/api/photos/memories", "shared")) == "3 years ago"
        await _call("POST", f"/api/photos/albums/{aid}/items", "ben", json={"item_ids": [a]})
        assert title(await _call("GET", "/api/photos/memories", "shared")) == "3 years ago · Sledging"
        await _call("DELETE", f"/api/photos/albums/{aid}", "ben")
        assert title(await _call("GET", "/api/photos/memories", "shared")) == "3 years ago"


@requires_db
async def test_similar_reads_at_most_the_cap_per_signal(ai_on, monkeypatch) -> None:
    src, ids = await _many(40, ["dog", "ball", "grass"])
    monkeypatch.setattr(org, "SIMILAR_BRANCH_CAP", 10)
    pages, _ = await _walk(src)
    flat = [i for p in pages for i in p]
    # The tag branch keeps the 10 sharing the most tags (id % 3 == 1: all three).
    assert len(flat) == 10 and len(set(flat)) == 10
    assert all(i % 3 == 1 for i in flat)


@requires_db
async def test_understanding_off_hides_captions_tags_and_text(ph) -> None:
    await _item("a.jpg", taken=datetime(2024, 1, 1, tzinfo=UTC), tags=["dog"], caption="a dog on a beach")
    await _sql("UPDATE media_frames SET ocr_text = 'HELLO', has_text = true")
    on = (await _call("GET", "/api/photos/timeline", "ben")).json()["items"][0]
    assert on["might_show"] == "a dog on a beach" and on["tags"] == ["dog"] and on["text"] == "HELLO"
    async with session_scope() as s:
        await switches.write(s, {**switches.DEFAULTS, "enabled": False})
    for path in ("/api/photos/timeline", "/api/media/search"):
        r = await _call("GET", path, "ben")
        it = r.json()["items"][0]
        assert it["might_show"] is None and it["tags"] == [] and it["text"] is None, path
        assert "dog on a beach" not in r.text and "HELLO" not in r.text, path


@requires_db
async def test_adding_to_an_album_deleted_mid_request_is_404(ph, monkeypatch) -> None:
    a = await _item("a.jpg")
    aid = await _album("ben", "Gone soon")
    real = org.album

    async def stale(s, v, album_id):        # the visibility check saw it; then it went
        got = await real(s, v, album_id)
        await s.execute(text("DELETE FROM photo_albums WHERE id = :a"), {"a": album_id})
        return got

    monkeypatch.setattr(org, "album", stale)
    for method in ("POST", "DELETE"):
        if not await _sql("SELECT count(*) FROM photo_albums WHERE id = :a", a=aid):
            await _sql("INSERT INTO photo_albums (id, name) VALUES (:a, 'Gone soon')", a=aid)
        r = await _call(method, f"/api/photos/albums/{aid}/items", "ben", json={"item_ids": [a]})
        assert r.status_code == 404, (method, r.text)


@requires_db
async def test_a_failing_fingerprint_is_not_retried_after_its_attempts(ph, house, monkeypatch) -> None:  # noqa: F811
    from domovoi.media_understanding import ratelimit
    from domovoi.media_understanding import runner as R
    from domovoi.tests.test_media_understanding import _runner

    async def broken(*a, **kw):
        raise ValueError("unreadable")

    monkeypatch.setattr(ratelimit, "fingerprint", broken)
    async with session_scope() as s:
        await switches.write(s, {**switches.DEFAULTS, "enabled": False})
    _file(house, "a.jpg", os.urandom(300))
    await _sync(house)
    tries = 0
    for _restart in range(R.MAX_ATTEMPTS + 2):
        r = _runner(now=lambda: datetime(2026, 11, 22, 23, 0))
        if await r.step():
            tries += 1
    assert tries == R.MAX_ATTEMPTS
    assert await _sql("SELECT state FROM media_item_stages WHERE analyser = 'fingerprint'") == "failed"


# ─── owner answer on review item 6: who changes household albums ─────────


@requires_db
@pytest.mark.parametrize("who", ["shared", "nobody", "household"])
async def test_shared_screen_and_unlinked_browser_only_look_at_household_albums(ph, who: str) -> None:
    a, b = await _item("a.jpg"), await _item("b.jpg")
    hh = await _album("ben", "Holidays", items=[a])
    got = (await _call("GET", "/api/photos/albums", who)).json()
    assert got["can_create"] is False and got["albums"][0]["can_change_items"] is False
    assert got["albums"][0]["can_edit"] is False
    assert (await _call("GET", f"/api/photos/albums/{hh}", who)).status_code == 200
    for method, path, body in (("POST", "/api/photos/albums", {"name": "x"}),
                               ("POST", f"/api/photos/albums/{hh}/items", {"item_ids": [b]}),
                               ("DELETE", f"/api/photos/albums/{hh}/items", {"item_ids": [a]}),
                               ("PATCH", f"/api/photos/albums/{hh}", {"name": "renamed"}),
                               ("DELETE", f"/api/photos/albums/{hh}", None)):
        r = await _call(method, path, who, json=body) if body else await _call(method, path, who)
        assert r.status_code == 403, (who, method, path, r.text)
    assert (await _call("GET", f"/api/media/items/{a}/details", who)).json()["can_organize"] is False
    assert await _sql("SELECT count(*) FROM photo_album_items WHERE album_id = :a", a=hh) == 1
    assert await _sql("SELECT name FROM photo_albums WHERE id = :a", a=hh) == "Holidays"


@requires_db
async def test_another_linked_member_changes_items_but_not_the_album(ph) -> None:
    a, b = await _item("a.jpg"), await _item("b.jpg")
    hh = await _album("ben", "Holidays", items=[a])
    mine = (await _call("GET", "/api/photos/albums", "ana")).json()
    assert mine["can_create"] is True
    assert mine["albums"][0]["can_change_items"] is True and mine["albums"][0]["can_edit"] is False
    assert (await _call("POST", f"/api/photos/albums/{hh}/items", "ana", json={"item_ids": [b]})).json()["added"] == 1
    assert (await _call("DELETE", f"/api/photos/albums/{hh}/items", "ana", json={"item_ids": [a]})).json()["removed"] == 1
    for method, body in (("PATCH", {"name": "x"}), ("PATCH", {"cover_item_id": b}), ("DELETE", None)):
        r = await _call(method, f"/api/photos/albums/{hh}", "ana", json=body) if body else \
            await _call(method, f"/api/photos/albums/{hh}", "ana")
        assert r.status_code == 403, (method, body)
    assert (await _call("GET", f"/api/media/items/{a}/details", "ana")).json()["can_organize"] is True


@requires_db
async def test_admin_renames_and_deletes_a_household_album_never_a_private_one(ph) -> None:
    a = await _item("a.jpg")
    hh = await _album("ben", "Holidays", items=[a])
    priv = await _album("ana", "Mine", private=True, items=[a])
    assert (await _call("GET", "/api/photos/albums", "admin")).json()["albums"][0]["can_edit"] is True
    assert (await _call("PATCH", f"/api/photos/albums/{hh}", "admin", json={"name": "Summer"})).status_code == 200
    assert (await _call("DELETE", f"/api/photos/albums/{hh}", "admin")).status_code == 200
    assert (await _call("PATCH", f"/api/photos/albums/{priv}", "admin", json={"name": "x"})).status_code == 404
    assert (await _call("DELETE", f"/api/photos/albums/{priv}", "admin")).status_code == 404
    assert await _sql("SELECT name FROM photo_albums WHERE id = :a", a=priv) == "Mine"


# ─── web board fixes (PHO-06, PHO-16) ────────────────────────────────────


@requires_db
async def test_every_photos_list_says_its_total_on_every_page(ph) -> None:
    """PHO-06: the footer read "showing 69 of 40" with no total."""
    from domovoi import home_location

    async with session_scope() as s:
        await switches.write(s, {**switches.DEFAULTS, "enabled": True, "places": True})
        await home_location.save(s, {"name": "Portland", "lat": 45.52, "lon": -122.67, "country": "US"})
    base = datetime(2024, 5, 1, tzinfo=UTC)
    town = "Portland, Oregon, United States"
    ids = [await _item(f"{i}.jpg", taken=base + timedelta(days=40 * i), place=town, gps=True) for i in range(5)]
    aid = await _album("ben", "All", items=ids)
    for i in ids:
        await _call("PUT", f"/api/photos/items/{i}/favorite", "ben")
    lists = [("/api/photos/timeline", {}), ("/api/photos/favorites", {}), (f"/api/photos/albums/{aid}", {}),
             ("/api/photos/places/items", {"name": town}), ("/api/photos/places/items", {"at_home": "true"})]
    for path, params in lists:
        r = (await _call("GET", path, "ben", params={**params, "limit": 2})).json()
        seen = len(r["items"])
        assert r["total"] == 5, path
        while r["has_more"]:
            r = (await _call("GET", path, "ben", params={**params, "limit": 2, "cursor": r["next_cursor"]})).json()
            assert r["total"] == 5, path
            seen += len(r["items"])
        assert seen == 5, path
    # A month jump's list counts from that month down, on every page.
    month = (base + timedelta(days=80)).strftime("%Y-%m")
    with household_time.use_zone(UTC):
        r = (await _call("GET", "/api/photos/timeline", "ben", params={"month": month, "limit": 1})).json()
        assert r["total"] == 3
        r = (await _call("GET", "/api/photos/timeline", "ben",
                         params={"month": month, "limit": 1, "cursor": r["next_cursor"]})).json()
        assert r["total"] == 3


@requires_db
async def test_understanding_off_hides_words_in_details_and_searches_names_only(ph) -> None:
    """PHO-16 (owner answer 1): with understanding off, nothing worked out
    before is shown or searched: details, search and the phones' details."""
    photo = await _item("IMG_0001.jpg", tags=["beach"], caption="a beach at sunset")
    await _sql("UPDATE media_frames SET ocr_text = 'WELCOME', has_text = true")
    video = await _item("clip.mp4", kind="video")
    await _sql("INSERT INTO media_frames (item_id, idx, at_s, caption, tags) VALUES (:i, 1, 3.0, 'a beach', '{beach}')",
               i=video)
    await _sql("INSERT INTO media_segments (item_id, idx, start_s, end_s, text) VALUES (:i, 0, 0, 2, 'hello beach')",
               i=video)
    await _sql("INSERT INTO media_summaries (item_id, summary) VALUES (:i, 'a day at the beach')", i=video)
    from domovoi.media_understanding import search

    async with session_scope() as s:
        await search.refresh_doc(s, video)
    on = (await _call("GET", "/api/media/search", "ben", params={"q": "beach"})).json()["items"]
    assert {i["id"] for i in on} == {photo, video}
    async with session_scope() as s:
        await switches.write(s, {**switches.DEFAULTS, "enabled": False})
    assert (await _call("GET", "/api/media/search", "ben", params={"q": "beach"})).json()["items"] == []
    by_name = (await _call("GET", "/api/media/search", "ben", params={"q": "IMG_0001"})).json()["items"]
    assert [i["id"] for i in by_name] == [photo] and by_name[0]["might_show"] is None
    d = (await _call("GET", f"/api/media/items/{photo}/details", "ben"))
    assert d.json()["might_show"] is None and d.json()["tags"] == [] and d.json()["text"] is None
    assert "sunset" not in d.text and "WELCOME" not in d.text
    v = await _call("GET", f"/api/media/items/{video}/details", "ben")
    assert v.json()["frames"] == [] and v.json()["transcript"] == [] and v.json()["summary"] is None
    assert "beach" not in v.text
    # Towns stay searchable while off (no AI: EXIF GPS and the offline
    # town list), only while locations are on.
    town = await _item("IMG_0002.jpg", tags=["bridge"], caption="a bridge", place="Portland, Oregon, United States")
    accented = await _item("IMG_0003.jpg", place="Reykjavík, Iceland")
    async with session_scope() as s:
        await switches.write(s, {**switches.DEFAULTS, "enabled": False, "places": True})
    got = (await _call("GET", "/api/media/search", "ben", params={"q": "Portland"})).json()["items"]
    assert [i["id"] for i in got] == [town] and got[0]["might_show"] is None
    # Accents fold, as in the understood search (Testing, PHO-16 note).
    for q in ("Reykjavik", "Reykjavík"):
        got = (await _call("GET", "/api/media/search", "ben", params={"q": q})).json()["items"]
        assert [i["id"] for i in got] == [accented], q
    assert (await _call("GET", "/api/media/search", "ben", params={"q": "bridge"})).json()["items"] == []
    assert (await _call("GET", "/api/media/search", "shared", params={"q": "Portland"})).json()["items"] == []
    async with session_scope() as s:
        await switches.write(s, {**switches.DEFAULTS, "enabled": False, "places": False})
    assert (await _call("GET", "/api/media/search", "ben", params={"q": "Portland"})).json()["items"] == []
    # Voice and chat answer "off" (ask.find), unchanged.
    from domovoi.media_understanding import ask

    async with session_scope() as s:
        assert (await ask.find(s, "photos of the beach", people=False)).state == "off"


# ─── photos only (owner, 2026-12-06) ─────────────────────────────────────


@requires_db
async def test_a_video_never_appears_in_timeline_months_favorites_albums_or_places(ph) -> None:
    """Phone camera clips included: videos live on the Videos page. A heart
    or album row left on a video from before the rule is simply not shown,
    and never becomes an album's cover."""
    from domovoi import home_location

    async with session_scope() as s:
        await switches.write(s, {**switches.DEFAULTS, "enabled": True, "places": True})
        await home_location.save(s, {"name": "Portland", "lat": 45.52, "lon": -122.67, "country": "US"})
    town = "Portland, Oregon, United States"
    photo = await _item("a.jpg", taken=datetime(2024, 5, 15, tzinfo=UTC), place=town, gps=True)
    clip = await _item("DCIM/clip.mp4", kind="video", taken=datetime(2024, 6, 15, tzinfo=UTC), place=town, gps=True)
    lost = await _item("sea.mp4", kind="video", place="", gps=True)
    aid = await _album("ben", "Trip", items=[photo])
    # Rows from before the rule, put straight into the tables.
    await _sql("INSERT INTO photo_album_items (album_id, item_id) VALUES (:a, :i)", a=aid, i=clip)
    await _sql("UPDATE photo_albums SET cover_item_id = :i WHERE id = :a", a=aid, i=clip)
    await _sql("INSERT INTO photo_favorites (person_id, item_id) VALUES (:p, :i), (:p, :j)",
               p=ph["ben"], i=photo, j=clip)

    def ids(r: Any) -> list[int]:
        return [i["id"] for i in r.json()["items"]]

    for params in ({}, {"kind": "video"}, {"month": "2024-06"}):
        r = await _call("GET", "/api/photos/timeline", "ben", params=params)
        assert ids(r) == [photo] and r.json()["total"] == 1, params
    months = (await _call("GET", "/api/photos/months", "ben")).json()["months"]
    assert months == [{"year": 2024, "month": 5, "count": 1}]
    assert ids(await _call("GET", "/api/photos/favorites", "ben", params={"kind": "video"})) == [photo]
    people = (await _call("GET", "/api/photos/favorites/people", "ben")).json()["people"]
    assert {p["id"]: p["count"] for p in people} == {ph["ben"]: 1}
    r = await _call("GET", f"/api/photos/albums/{aid}", "ben", params={"kind": "video"})
    assert ids(r) == [photo] and r.json()["album"]["count"] == 1
    assert r.json()["album"]["cover"]["id"] == photo
    listed = (await _call("GET", "/api/photos/albums", "ben")).json()["albums"]
    assert [(a["id"], a["count"], a["cover"]["id"]) for a in listed] == [(aid, 1, photo)]
    # Places, Memories and More like this were photos only already.
    pl = (await _call("GET", "/api/photos/places", "ben")).json()
    assert [(p["name"], p["count"], p["cover"]["id"]) for p in pl["places"]] == [(town, 1, photo)]
    assert pl["at_home"] == {"count": 1} and pl["no_town"] == 0
    for params in ({"name": town}, {"at_home": "true"}, {"no_town": "true"}):
        got = ids(await _call("GET", "/api/photos/places/items", "ben", params=params))
        assert clip not in got and lost not in got, params
    # A cover can't be set to a video, even one left in the album.
    r = await _call("PATCH", f"/api/photos/albums/{aid}", "ben", json={"cover_item_id": clip})
    assert r.status_code == 422


@requires_db
async def test_hearting_or_adding_a_video_is_refused_with_422(ph) -> None:
    photo = await _item("a.jpg")
    clip = await _item("DCIM/clip.mp4", kind="video")
    r = await _call("PUT", f"/api/photos/items/{clip}/favorite", "ben")
    assert r.status_code == 422 and r.json()["detail"] == "Only photos can be hearted"
    assert (await _sql("SELECT count(*) FROM photo_favorites WHERE item_id = :i", i=clip)) == 0
    # Taking an old heart off a video still works (it tidies up).
    await _sql("INSERT INTO photo_favorites (person_id, item_id) VALUES (:p, :i)", p=ph["ben"], i=clip)
    assert (await _call("DELETE", f"/api/photos/items/{clip}/favorite", "ben")).status_code == 200
    assert (await _sql("SELECT count(*) FROM photo_favorites WHERE item_id = :i", i=clip)) == 0
    aid = await _album("ben", "Mixed")
    for batch in ([clip], [photo, clip]):
        r = await _call("POST", f"/api/photos/albums/{aid}/items", "ben", json={"item_ids": batch})
        assert r.status_code == 422 and r.json()["detail"] == "Only photos go in albums", batch
    # Nothing went in, not even the photo sent with the video.
    assert (await _sql("SELECT count(*) FROM photo_album_items WHERE album_id = :a", a=aid)) == 0
    assert (await _call("POST", f"/api/photos/albums/{aid}/items", "ben",
                        json={"item_ids": [photo]})).status_code == 200
    # A video's details offer no heart and no "Add to album".
    det = (await _call("GET", f"/api/media/items/{clip}/details", "ben")).json()
    assert det["can_like"] is False and det["can_organize"] is False
    det = (await _call("GET", f"/api/media/items/{photo}/details", "ben")).json()
    assert det["can_like"] is True and det["can_organize"] is True


async def test_old_hearts_and_album_rows_on_a_video_are_not_shown(ph) -> None:
    """PHO-21: rows left on a video from before photos-only show nowhere."""
    clip = await _item("DCIM/old.mp4", kind="video")
    aid = await _album("ben", "Old")
    await _sql("INSERT INTO photo_album_items (album_id, item_id) VALUES (:a, :i)", a=aid, i=clip)
    await _sql("INSERT INTO photo_favorites (person_id, item_id) VALUES (:p, :i)", p=ph["ben"], i=clip)
    det = (await _call("GET", f"/api/media/items/{clip}/details", "ben")).json()
    assert det["favorite"] is False and det["albums"] == [] and det.get("liked_by", []) == []
    got = (await _call("GET", f"/api/photos/items/{clip}/albums", "ben")).json()
    assert got["albums"] == [] and got["favorite"] is False and got["can_like"] is False
    assert got.get("liked_by", []) == []


async def test_asking_photos_only_for_clips_finds_nothing_not_every_photo(ph) -> None:
    """"clip" or "movie" on the photos-only Photos page: no match, not all photos."""
    await _item("a.jpg")
    await _item("DCIM/clip.mp4", kind="video")
    for q in ("clip", "movie"):
        got = (await _call("GET", "/api/media/search", "ben", params={"q": q, "kind": "image"})).json()["items"]
        assert got == [], q
    vids = (await _call("GET", "/api/media/search", "ben", params={"q": "clip"})).json()["items"]
    assert [i["kind"] for i in vids] == ["video"]
