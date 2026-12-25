"""Photos: the grid and the face tiles load fast, and the order chosen is
kept.

* a list's ``v=`` lets the browser keep a thumbnail for good, and only the
  thumbnail of exactly that file;
* a JPEG is decoded small;
* the newest photos' thumbnails are made before anyone asks, last of all
  and only when nothing else is going on;
* a face tile is a small picture of the face, not the whole photo;
* the search and the Timeline can run oldest first.
"""

from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from domovoi.media_understanding import faces as F
from domovoi.media_understanding import search
from domovoi.tests.conftest import requires_db
from web.backend.api import faces as faces_api
from web.backend.api import images as images_api
from web.backend.api import media_thumbs, thumb_prefetch
from web.backend.api.files_security import MediaLibrary

UTC = timezone.utc


def _lib(root: Path, lib_id: str = "core:pictures") -> MediaLibrary:
    return MediaLibrary(
        id=lib_id, label=lib_id, kind="core", icon="image", kind_icon="folder", owner=None,
        root_path=root, editable=True, importable=True, doc_editing=False, reindex_kind=None, present=True,
    )


@pytest.fixture
def worker(monkeypatch, tmp_path):
    w = media_thumbs.WORKER
    w.reset()
    media_thumbs.KNOWN.clear()
    monkeypatch.setattr(w, "autostart", False)
    monkeypatch.setattr(w, "gap_sec", 0.0)
    monkeypatch.setattr(w, "on_ready", None)

    async def no_sleep(_s):
        return None

    async def quiet():
        return False

    async def plain(_lib_id, _root, _target, make):
        return await make()

    monkeypatch.setattr(w, "sleep", no_sleep)
    monkeypatch.setattr(w, "voice_busy", quiet)
    monkeypatch.setattr(images_api.received_files, "unless_received", plain)
    monkeypatch.setattr(images_api.core_settings, "image_thumbs_dir", str(tmp_path / "thumbs"))
    yield w
    w.reset()
    media_thumbs.KNOWN.clear()


async def _no() -> bool:
    return False


def _jpeg(path: Path, size: tuple[int, int], orientation: int | None = None) -> Path:
    from PIL import Image

    im = Image.new("RGB", size, (20, 90, 160))
    exif = Image.Exif()
    if orientation:
        exif[274] = orientation
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path, "JPEG", exif=exif)
    return path


# ─── thumbnails ──────────────────────────────────────────────────────────


def test_a_listed_thumbnail_is_kept_for_good_only_for_that_file(tmp_path, monkeypatch, worker) -> None:
    pic = _jpeg(tmp_path / "Pictures" / "a.jpg", (800, 600))

    async def resolve(_library_id):
        return _lib(tmp_path / "Pictures")

    monkeypatch.setattr(images_api, "_resolve_library", resolve)
    st = pic.stat()
    v = search.thumb_version(st.st_size, st.st_mtime)

    def ask(**kw):
        req = SimpleNamespace(headers={})
        return asyncio.run(images_api.thumb(library_id="core:pictures", path="a.jpg",
                                            size=kw.get("size", "m"), v=kw.get("v"), request=req))

    for size in ("m", "xl"):
        assert ask(size=size, v=v).status_code == 204
        asyncio.run(worker.drain())
        assert ask(size=size, v=v).headers["cache-control"] == media_thumbs.IMMUTABLE
        assert ask(size=size, v="1-2").headers["cache-control"] == media_thumbs.REVALIDATE
        assert ask(size=size).headers["cache-control"] == media_thumbs.REVALIDATE
    # The file changes: the old words no longer mark it kept for good.
    _jpeg(pic, (400, 300))
    media_thumbs.KNOWN.clear()
    ask(v=v)
    asyncio.run(worker.drain())
    assert ask(v=v).headers["cache-control"] == media_thumbs.REVALIDATE


@pytest.mark.parametrize(("orientation", "want"), [(None, (320, 240)), (6, (240, 320))])
def test_a_jpeg_thumbnail_is_the_right_size_and_upright(tmp_path, orientation, want) -> None:
    from PIL import Image

    src = _jpeg(tmp_path / "big.jpg", (4000, 3000), orientation)
    assert images_api._make_thumb_outcome(src, tmp_path / "t.webp", 320) == "ok"
    with Image.open(tmp_path / "t.webp") as im:
        assert im.size == want


# ─── ahead of time ───────────────────────────────────────────────────────


def _job(key: str, log: list[str]) -> media_thumbs.Job:
    async def run():
        log.append(key)
        return "ok"

    return media_thumbs.Job(key=key, run=run, est_bytes=0)


def test_background_jobs_run_after_every_request(worker) -> None:
    ran: list[str] = []
    worker.enqueue(_job("ahead-1", ran), background=True)
    worker.enqueue(_job("ahead-2", ran), background=True)
    worker.enqueue(_job("ahead-3", ran), background=True)
    worker.enqueue(_job("asked", ran))
    worker.enqueue(_job("ahead-3", ran))              # asked for: now a request
    worker.enqueue(_job("ahead-3", ran), background=True)   # and stays one
    assert not worker.quiet_for(0)
    asyncio.run(worker.drain())
    assert ran == ["ahead-3", "asked", "ahead-1", "ahead-2"]


def test_quiet_means_no_request_for_a_while(worker, monkeypatch) -> None:
    now = [1000.0]
    monkeypatch.setattr(worker, "clock", lambda: now[0])
    assert worker.quiet_for(20)
    worker.enqueue(_job("x", []), background=True)
    asyncio.run(worker.drain())
    assert worker.quiet_for(20), "background work is not a request"
    worker.enqueue(_job("y", []))
    asyncio.run(worker.drain())
    now[0] += 5
    assert not worker.quiet_for(20)
    now[0] += 20
    assert worker.quiet_for(20)


def test_the_newest_photos_are_made_ahead_once(tmp_path, monkeypatch, worker) -> None:
    root = tmp_path / "Pictures"
    for n in ("a.jpg", "b.jpg"):
        _jpeg(root / n, (640, 480))
    (root / "notes.txt").write_text("x")

    async def libs(_build):
        return {"core:pictures": _lib(root)}

    monkeypatch.setattr(media_thumbs, "libraries", libs)
    rows = [("core:pictures", "a.jpg", 1, 1.0), ("core:pictures", "b.jpg", 1, 2.0),
            ("core:pictures", "gone.jpg", 1, 3.0), ("core:pictures", "notes.txt", 1, 4.0),
            ("core:pictures", "../outside.jpg", 1, 5.0), ("core:nowhere", "a.jpg", 1, 6.0)]
    waits: list[float] = []

    async def candidates():
        return rows

    async def sleep(s):
        waits.append(s)
        await worker.drain()

    calm = {"busy": _no, "paused": _no}
    p = thumb_prefetch.Prefetcher(sleep=sleep, candidates=candidates, **calm)
    assert asyncio.run(p.pass_once()) == 2
    assert (p.done, p.total) == (len(rows), len(rows))
    made = sorted((tmp_path / "thumbs" / "m").glob("*.webp"))
    assert len(made) == 2
    # Paced by what each one read.
    assert any(w == pytest.approx((root / "a.jpg").stat().st_size * 60 / thumb_prefetch.BYTES_PER_MIN)
               for w in waits)
    # Nothing again, until a file changes.
    assert asyncio.run(p.pass_once()) == 0
    assert asyncio.run(thumb_prefetch.Prefetcher(sleep=sleep, candidates=candidates, **calm).pass_once()) == 0
    # What was made is settled; a missing file or drive is looked at again.
    assert rows[0] in p.seen and rows[1] in p.seen
    assert rows[2] not in p.seen and rows[5] not in p.seen
    assert (p.done, p.total) == (len(rows), len(rows))
    # The thumbnail made ahead is the one a tile is given.

    async def resolve(_library_id):
        return _lib(root)

    monkeypatch.setattr(images_api, "_resolve_library", resolve)
    resp = asyncio.run(images_api.thumb(library_id="core:pictures", path="a.jpg", size="m", v=None,
                                        request=SimpleNamespace(headers={})))
    assert resp.status_code == 200


def test_nothing_is_made_ahead_while_a_page_is_asking(worker, monkeypatch) -> None:
    now = [50.0]
    monkeypatch.setattr(worker, "clock", lambda: now[0])
    worker.enqueue(_job("tile", []))
    asyncio.run(worker.drain())
    order: list[str] = []

    async def candidates():
        return [("l", "a.jpg", 1, 1.0)]

    async def sleep(s):
        order.append("wait")
        now[0] += s

    p = thumb_prefetch.Prefetcher(sleep=sleep, candidates=candidates, busy=_no, paused=_no)

    async def offer(_l, _r):
        order.append("offer")
        return 0

    p.offer = offer  # type: ignore[method-assign]
    asyncio.run(p.pass_once())
    assert order.index("offer") >= 4 and now[0] >= 50.0 + thumb_prefetch.QUIET_SEC


def test_it_waits_while_paused_or_the_house_is_busy(worker, monkeypatch) -> None:
    state = {"paused": 2, "busy": 2}
    order: list[str] = []

    async def paused():
        state["paused"] -= 1
        return state["paused"] >= 0

    async def busy():
        state["busy"] -= 1
        return state["busy"] >= 0

    async def candidates():
        return [("l", "a.jpg", 1, 1.0)]

    now = [0.0]
    monkeypatch.setattr(worker, "clock", lambda: now[0])
    seen_waiting: list[str | None] = []

    async def sleep(s):
        order.append("wait")
        now[0] += max(s, thumb_prefetch.BUSY_FOR_SEC)
        seen_waiting.append(p.waiting)

    p = thumb_prefetch.Prefetcher(sleep=sleep, candidates=candidates, busy=busy, paused=paused)

    async def offer(_l, _r):
        order.append("offer")
        return 0

    p.offer = offer  # type: ignore[method-assign]
    asyncio.run(p.pass_once())
    assert order.index("offer") == 4
    assert "busy" in seen_waiting and p.waiting is None


def test_the_busy_answer_is_kept_for_a_while(worker, monkeypatch) -> None:
    now = [100.0]
    monkeypatch.setattr(worker, "clock", lambda: now[0])
    asked: list[float] = []

    async def busy():
        asked.append(now[0])
        return "music"

    p = thumb_prefetch.Prefetcher(busy=busy, paused=_no)

    async def go():
        for _ in range(5):
            assert await p._why_busy() == "music"
            now[0] += 1
        now[0] += thumb_prefetch.BUSY_FOR_SEC
        await p._why_busy()

    asyncio.run(go())
    assert len(asked) == 2


def test_a_read_that_failed_is_tried_again(tmp_path, monkeypatch, worker) -> None:
    root = tmp_path / "Pictures"
    _jpeg(root / "a.jpg", (640, 480))

    async def libs(_build):
        return {"core:pictures": _lib(root)}

    monkeypatch.setattr(media_thumbs, "libraries", libs)
    outcomes = ["retry", "ok"]
    real = images_api._write_thumb

    def write(src, dest, edge):
        return "retry" if outcomes.pop(0) == "retry" else real(src, dest, edge)

    monkeypatch.setattr(images_api, "_write_thumb", write)
    now = [0.0]
    monkeypatch.setattr(worker, "clock", lambda: now[0])

    async def candidates():
        return [("core:pictures", "a.jpg", 1, 1.0)]

    async def sleep(_s):
        await worker.drain()

    p = thumb_prefetch.Prefetcher(sleep=sleep, candidates=candidates, busy=_no, paused=_no)
    assert asyncio.run(p.pass_once()) == 1 and not p.seen
    now[0] += 3600          # past the worker's back-off
    assert asyncio.run(p.pass_once()) == 1
    assert asyncio.run(p.pass_once()) == 0 and p.seen
    assert len(list((tmp_path / "thumbs" / "m").glob("*.webp"))) == 1


async def test_what_counts_as_busy(monkeypatch, worker) -> None:
    async def yes():
        return True

    async def broken():
        raise OSError("core away")

    for name in ("_voice", "_models", "_playing"):
        monkeypatch.setattr(thumb_prefetch, name, _no)
    assert not await thumb_prefetch.house_busy()
    for name in ("_voice", "_models", "_playing"):
        monkeypatch.setattr(thumb_prefetch, name, yes)
        assert await thumb_prefetch.house_busy(), name
        monkeypatch.setattr(thumb_prefetch, name, broken)
        assert not await thumb_prefetch.house_busy(), name
        monkeypatch.setattr(thumb_prefetch, name, _no)
    worker.note_streaming()
    assert await thumb_prefetch.house_busy() == "video"
    worker.reset()
    monkeypatch.setattr(thumb_prefetch, "_playing", yes)
    assert await thumb_prefetch.house_busy() == "music"


# ─── face tiles ──────────────────────────────────────────────────────────


@pytest.mark.parametrize("orientation", [None, 6])
def test_a_face_picture_is_the_face_and_small(tmp_path, orientation) -> None:
    from PIL import Image, ImageDraw, ImageOps

    # Upright, the picture is 1200 x 1600 with a red "face" near its top right.
    up = Image.new("RGB", (1200, 1600), (10, 10, 200))
    ImageDraw.Draw(up).rectangle((840, 160, 1079, 479), fill=(220, 20, 20))
    exif = Image.Exif()
    stored = up
    if orientation == 6:                  # stored lying on its side
        exif[274] = 6
        stored = up.transpose(Image.Transpose.ROTATE_90)
    src = tmp_path / "p.jpg"
    stored.save(src, "JPEG", exif=exif, quality=95)
    with Image.open(src) as check:
        assert ImageOps.exif_transpose(check).size == (1200, 1600)
    box = [840 / 1200, 160 / 1600, 240 / 1200, 320 / 1600]
    assert faces_api._crop(src, tmp_path / "faces" / "f.webp", box) == "ok"
    with Image.open(tmp_path / "faces" / "f.webp") as im:
        assert im.size[0] == im.size[1] <= faces_api.CROP_EDGE
        r, g, b = im.convert("RGB").getpixel((im.size[0] // 2, im.size[1] // 2))
        assert r > 150 and g < 90 and b < 90, "the face is in the middle"
    assert os.listdir(tmp_path / "faces") == ["f.webp"]


def test_a_face_at_the_edge_and_a_broken_photo(tmp_path) -> None:
    src = _jpeg(tmp_path / "p.jpg", (400, 300))
    assert faces_api._crop(src, tmp_path / "e.webp", [0.95, 0.95, 0.05, 0.05]) == "ok"
    (tmp_path / "bad.jpg").write_bytes(b"not a picture")
    assert faces_api._crop(tmp_path / "bad.jpg", tmp_path / "b.webp", [0, 0, 1, 1]) == "failed"
    assert not (tmp_path / "b.webp").exists()


def test_forgetting_drops_the_cached_face_pictures(tmp_path, monkeypatch) -> None:
    from domovoi.config import settings

    monkeypatch.setattr(settings, "image_thumbs_dir", str(tmp_path))
    (tmp_path / "faces").mkdir()
    (tmp_path / "faces" / "x.webp").write_bytes(b"x")
    (tmp_path / "m").mkdir()
    F.drop_crops()
    assert not (tmp_path / "faces").exists() and (tmp_path / "m").is_dir()


def test_a_face_picture_is_named_for_the_photo_and_the_box() -> None:
    args = ("core:pictures", "a.jpg", 10, 1.5, [0.1, 0.2, 0.3, 0.4])
    key = F.crop_key(*args)
    assert key == F.crop_key(*args)
    for n, other in ((0, "core:videos"), (1, "b.jpg"), (2, 11), (3, 2.5), (4, [0.2, 0.2, 0.3, 0.4])):
        assert F.crop_key(*args[:n], other, *args[n + 1:]) != key


# ─── with the database ───────────────────────────────────────────────────


from domovoi.tests.test_media_faces import (  # noqa: E402,F401
    _base as _face_base,
    _near,
    _photos,
    _same_faces_every_run,
    fh,
)
from domovoi.tests.test_media_understanding import house  # noqa: E402,F401
from domovoi.tests.test_photos_organize import _call, _item, ph  # noqa: E402,F401


@requires_db
async def test_the_timeline_and_the_search_run_oldest_first(ph) -> None:  # noqa: F811
    base = datetime(2024, 3, 20, 12, tzinfo=UTC)
    ids = [await _item(f"{i}.jpg", taken=base + timedelta(days=i * 20)) for i in range(5)]

    async def walk(path: str, **params):
        seen: list[int] = []
        r = (await _call("GET", path, "ben", params={"limit": 2, **params})).json()
        seen += [i["id"] for i in r["items"]]
        assert all(i["v"] for i in r["items"])
        while r["has_more"]:
            r = (await _call("GET", path, "ben",
                             params={"limit": 2, "cursor": r["next_cursor"], **params})).json()
            seen += [i["id"] for i in r["items"]]
        return seen

    assert await walk("/api/photos/timeline") == ids[::-1]
    assert await walk("/api/photos/timeline", sort="oldest") == ids
    assert await walk("/api/media/search", sort="oldest") == ids
    assert await walk("/api/media/search", sort="newest") == ids[::-1]
    # A month jump: oldest first from the start of that month on.
    r = (await _call("GET", "/api/photos/timeline", "ben", params={"sort": "oldest", "month": "2024-05"})).json()
    assert [i["id"] for i in r["items"]] == ids[3:] and r["total"] == 2
    for bad in ("/api/photos/timeline", "/api/media/search"):
        assert (await _call("GET", bad, "ben", params={"sort": "name; drop"})).status_code == 422


@requires_db
async def test_people_come_with_their_best_face_and_its_small_picture(fh, monkeypatch, tmp_path, worker) -> None:  # noqa: F811
    from sqlalchemy import text

    from domovoi.db.session import session_scope
    from domovoi.tests.auth_testkit import HEADER, install_fake_db, web_client

    install_fake_db(monkeypatch, admin=True, device_token="household")
    a = _face_base()
    await _photos(fh, {"1.png": [_near(a)], "2.png": [_near(a)], "3.png": [_near(a)]})

    async def resolve(_library_id):
        return _lib(Path(fh["lib"].root))

    monkeypatch.setattr(images_api, "_resolve_library", resolve)
    async with session_scope() as s:
        cover = (await F.unnamed_groups(s))[0]["cover"]
    url = f"/api/faces/face/{cover['face_id']}/thumb"
    async with web_client(headers={}) as c:
        assert (await c.get(url)).status_code == 401
        h = {HEADER: "household"}
        first = await c.get(url, headers=h)
        assert first.status_code == 204 and first.headers["cache-control"] == "no-store"
        assert await worker.drain() == 1
        done = await c.get(url, headers=h)
        assert done.status_code == 200 and done.headers["content-type"] == "image/webp"
        assert done.headers["cache-control"] == media_thumbs.REVALIDATE
        again = await c.get(url, headers={**h, "If-None-Match": done.headers["etag"]})
        assert again.status_code == 304
        assert (await c.get("/api/faces/face/999999/thumb", headers=h)).status_code == 404
        assert (await c.get(f"/api/faces/face/{2**70}/thumb", headers=h)).status_code == 422
    # The sweep keeps a living face's picture and drops the rest.
    folder = F.crops_dir()
    stray = folder / "0000.webp"
    stray.write_bytes(b"x")
    for p in folder.iterdir():
        os.utime(p, (1, 1))
    async with session_scope() as s:
        assert await F.sweep_crops(s) == 1
    assert not stray.exists() and len(list(folder.iterdir())) == 1
    async with session_scope() as s:
        await s.execute(text("DELETE FROM media_faces"))
        assert await F.sweep_crops(s) == 1


def _lean(a, cos: float):
    """A unit vector exactly ``cos`` alike to ``a``."""
    import numpy as np

    b = np.random.default_rng(int(cos * 1000)).standard_normal(a.shape).astype(np.float32)
    a = a / np.linalg.norm(a)
    b -= a * float(a @ b)
    b /= np.linalg.norm(b)
    return (a * cos + b * float(np.sqrt(1 - cos * cos))).astype(np.float32)


@requires_db
async def test_alike_groups_are_asked_about_and_no_is_remembered(fh, monkeypatch) -> None:  # noqa: F811
    from sqlalchemy import text

    from domovoi.db.session import session_scope
    from domovoi.tests.auth_testkit import HEADER, bearer, install_fake_db, web_client

    install_fake_db(monkeypatch, admin=True, sessions={"adm"}, device_token="household")
    a = _face_base()
    b = _lean(a, 0.35)               # alike enough to ask, not to group
    await _photos(fh, {f"a{i}.png": [a] for i in range(4)} | {f"b{i}.png": [b] for i in range(3)})
    h = {HEADER: "household", "X-Requested-With": "t"}
    admin = {**bearer("adm"), "X-Requested-With": "t"}
    async with web_client(headers={}) as c:
        async def asked(who):
            r = await c.get("/api/faces/suggestions", headers=who)
            assert r.status_code == 200, r.text
            return r.json()["suggestions"]

        assert (await c.get("/api/faces/suggestions")).status_code == 401
        [q] = await asked(h)
        assert (q["into"]["faces"], q["other"]["faces"]) == (4, 3)
        assert "centroid" not in str(q) and "embedding" not in str(q)
        pair = [q["into"]["cover"]["face_id"], q["other"]["cover"]["face_id"]]
        assert (await c.post("/api/faces/not-same", headers=h, json={"faces": pair[:1] * 2})).status_code == 422
        # A named person's pair is an admin's to see and answer.
        named = await c.post(f"/api/faces/groups/{q['into']['group_id']}/name", headers=h,
                             json={"name": "FT Sam"})
        assert named.status_code == 200, named.text
        assert await asked(h) == []
        assert (await asked(admin))[0]["into"]["name"] == "FT Sam"
        assert (await c.post("/api/faces/not-same", headers=h, json={"faces": pair})).status_code == 403
        assert (await c.post("/api/faces/not-same", headers=admin, json={"faces": pair})).status_code == 200
        assert await asked(admin) == []
    async with session_scope() as s:
        await F.delete_all(s)
        assert (await s.execute(text("SELECT 1 FROM household_settings WHERE key = :k"),
                                {"k": F.NOT_SAME_KEY})).first() is None


@requires_db
async def test_two_faces_in_one_picture_are_never_asked_about(fh) -> None:  # noqa: F811
    from domovoi.db.session import session_scope

    a = _face_base()
    b = _lean(a, 0.35)
    await _photos(fh, {f"{i}.png": [a, b] for i in range(3)})
    async with session_scope() as s:
        assert len(await F.unnamed_groups(s)) == 2
        assert await F.suggestions(s, named=True) == []


@requires_db
async def test_yes_sticks_through_the_nightly_regroup_and_can_be_undone(fh, monkeypatch) -> None:  # noqa: F811
    from sqlalchemy import text

    from domovoi.db.session import session_scope
    from domovoi.tests.auth_testkit import HEADER, bearer, install_fake_db, web_client

    install_fake_db(monkeypatch, admin=True, sessions={"adm"}, device_token="household")
    a = _face_base()
    b = _lean(a, 0.35)
    await _photos(fh, {f"a{i}.png": [a] for i in range(4)} | {f"b{i}.png": [b] for i in range(3)})
    h = {HEADER: "household", "X-Requested-With": "t"}
    admin = {**bearer("adm"), "X-Requested-With": "t"}

    async def shape():
        async with session_scope() as s:
            faces_ = sorted(tuple(r) for r in (await s.execute(text(
                "SELECT id, group_id, person_id, confirmed FROM media_faces"))).all())
            groups = sorted(tuple(r) for r in (await s.execute(text(
                "SELECT id, person_id, hidden FROM face_groups"))).all())
        return faces_, groups

    async def nightly():
        async with session_scope() as s:
            await F.regroup(s, pause=None)

    async with web_client(headers={}) as c:
        async def merge(into, other, who):
            r = await c.post("/api/faces/merge", headers=who, json={"into": into, "groups": [other]})
            assert r.status_code == 200, r.text
            return r.json()["undo"]

        # Two unnamed groups.
        [q] = (await c.get("/api/faces/suggestions", headers=h)).json()["suggestions"]
        into, other = q["into"]["group_id"], q["other"]["group_id"]
        before = await shape()
        undo = await merge(into, other, h)
        await nightly()
        faces_, groups = await shape()
        assert len(groups) == 1 and {f[1] for f in faces_} == {into}
        r = await c.post("/api/faces/merge/undo", headers=h, json={"undo": undo})
        assert r.status_code == 200, r.text
        assert await shape() == before
        assert (await c.post("/api/faces/merge/undo", headers=h, json={"undo": undo})).status_code == 409

        # Into a named person: theirs, through the night, and back again.
        assert (await c.post(f"/api/faces/groups/{into}/name", headers=h,
                             json={"name": "FT Sam"})).status_code == 200
        [q] = (await c.get("/api/faces/suggestions", headers=admin)).json()["suggestions"]
        into, other = q["into"]["group_id"], q["other"]["group_id"]
        person = q["into"]["person_id"]
        before = await shape()
        undo = await merge(into, other, admin)
        await nightly()
        faces_, groups = await shape()
        assert len(groups) == 1 and {(f[1], f[2], f[3]) for f in faces_} == {(into, person, True)}
        assert (await c.post("/api/faces/merge/undo", headers=h, json={"undo": undo})).status_code == 403
        assert (await c.post("/api/faces/merge/undo", headers=admin, json={"undo": undo})).status_code == 200
        assert await shape() == before

        # Changed since: refused, nothing moved.
        undo = await merge(into, other, admin)
        async with session_scope() as s:
            await s.execute(text("UPDATE media_faces SET confirmed = false WHERE group_id = :g"), {"g": into})
        changed = await shape()
        r = await c.post("/api/faces/merge/undo", headers=admin, json={"undo": undo})
        assert r.status_code == 409 and await shape() == changed


@requires_db
async def test_split_halves_are_not_asked_about_and_no_only_answers_a_question(fh, monkeypatch) -> None:  # noqa: F811
    from domovoi.db.session import session_scope
    from domovoi.tests.auth_testkit import HEADER, install_fake_db, web_client

    install_fake_db(monkeypatch, admin=True, device_token="household")
    a, far = _face_base(), _face_base()
    await _photos(fh, {f"a{i}.png": [a] for i in range(6)} | {f"f{i}.png": [far] for i in range(3)})
    async with session_scope() as s:
        big, small = await F.unnamed_groups(s)
        ids = [f["face_id"] for f in (await F.group_faces(s, big["group_id"]))["faces"]]
    async with session_scope() as s:
        await F.split_faces(s, ids[:3])
    async with session_scope() as s:
        assert await F.suggestions(s, named=True) == []
    async with web_client(headers={}) as c:
        # Two groups nobody would be asked about: no answer is taken.
        r = await c.post("/api/faces/not-same", headers={HEADER: "household", "X-Requested-With": "t"},
                         json={"faces": [ids[3], small["cover"]["face_id"]]})
        assert r.status_code == 409, r.text
    # A hidden group's picture is an admin's, or comes with the listing's pass.
    async with session_scope() as s:
        await F.hide_group(s, small["group_id"], True)
    async with web_client(headers={}) as c:
        url = f"/api/faces/face/{small['cover']['face_id']}/thumb"
        h = {HEADER: "household"}
        assert (await c.get(url, headers=h)).status_code == 403
        assert (await c.get(url + "?k=nope", headers=h)).status_code == 403
        assert (await c.get(url + "?k=" + faces_api._hidden_key(small["cover"]["face_id"]),
                            headers=h)).status_code == 204


async def _states() -> list[tuple]:
    from sqlalchemy import text

    from domovoi.db.session import session_scope

    async with session_scope() as s:
        return sorted(tuple(r) for r in (await s.execute(text(
            "SELECT id, group_id, person_id, confirmed FROM media_faces"))).all())


async def _two_named_and_loose(fh):
    """Alice with a confirmed face and two guesses, Bob with one of each,
    and an unnamed group: returns (alice group, bob group, loose group,
    alice, bob)."""
    from sqlalchemy import text

    from domovoi.db.session import session_scope
    from domovoi.tests.test_media_faces import _person

    a, b, c = _face_base(), _face_base(), _face_base()
    await _photos(fh, {**{f"a{i}.png": [a] for i in range(3)}, **{f"b{i}.png": [b] for i in range(2)},
                       **{f"c{i}.png": [c] for i in range(3)}})
    alice, bob = await _person("FT Alice"), await _person("FT Bob")
    async with session_scope() as s:
        rows = (await s.execute(text(
            "SELECT f.group_id, i.rel_path FROM media_faces f JOIN media_items i ON i.id = f.item_id"))).all()
        group = {p[0]: g for g, p in rows}
        ga = (await F.name_group(s, group["a"], alice))["group_id"]
        gb = (await F.name_group(s, group["b"], bob))["group_id"]
        for g in (ga, gb):      # all but one of each is only a guess
            await s.execute(text(
                "UPDATE media_faces SET confirmed = false WHERE group_id = :g AND id <> "
                "(SELECT min(id) FROM media_faces WHERE group_id = :g)"), {"g": g})
    return ga, gb, group["c"], alice, bob


@requires_db
@pytest.mark.parametrize("into_bob", [False, True], ids=["unnamed-target", "named-target"])
async def test_a_merge_never_confirms_a_persons_unchecked_guesses(fh, into_bob) -> None:  # noqa: F811
    from domovoi.db.session import session_scope

    ga, gb, loose, _alice, _bob = await _two_named_and_loose(fh)
    before = await _states()
    guesses = {r[0] for r in before if r[1] == ga and not r[3]}
    assert len(guesses) == 2
    async with session_scope() as s:
        await F.merge_groups(s, gb if into_bob else loose, [ga])
    after = {r[0]: r for r in await _states()}
    assert all(not after[f][3] for f in guesses)
    assert all(after[r[0]][3] for r in before if r[1] == ga and r[3])
    if not into_bob:
        assert all(after[r[0]][3] for r in before if r[1] == loose)


@requires_db
@pytest.mark.parametrize("how", ["forget", "unname", "denylist", "hidden"])
async def test_undo_never_brings_back_what_changed_meanwhile(fh, how) -> None:  # noqa: F811
    from sqlalchemy import text

    from domovoi.db.session import session_scope

    ga, gb, loose, _alice, bob = await _two_named_and_loose(fh)
    target, source = (ga, gb) if how == "denylist" else (loose, gb)
    if how == "hidden":            # only an unnamed group can be hidden
        async with session_scope() as s:
            one = (await F.group_faces(s, loose))["faces"][0]["face_id"]
            source = (await F.split_faces(s, [one]))["group_id"]
    moved = sorted(await _ids_of(source))
    async with session_scope() as s:
        undo = (await F.merge_groups(s, target, [source]))["undo"]
    async with session_scope() as s:
        if how == "forget":
            await F.forget_person(s, bob)
        elif how == "unname":
            await F.unname_faces(s, bob)
        elif how == "denylist":
            # One of the faces the merge moved.
            await s.execute(text("INSERT INTO face_denylist (embedding, model) "
                                 "SELECT embedding, model FROM media_faces WHERE id = ANY(:f) LIMIT 1"),
                            {"f": moved})
        else:
            await F.hide_group(s, target, True)
    left = await _states()
    async with session_scope() as s:
        with pytest.raises(F.Refused):
            await F.undo_merge(s, undo)
    assert await _states() == left


@requires_db
async def test_old_undo_records_are_deleted(fh, monkeypatch) -> None:  # noqa: F811
    from domovoi.db.session import session_scope

    ga, _gb, loose, _alice, _bob = await _two_named_and_loose(fh)
    async with session_scope() as s:
        undo = (await F.merge_groups(s, ga, [loose]))["undo"]
    async with session_scope() as s:
        await F.prune_merges(s)
        assert undo in [m["id"] for m in await F._setting_list(s, F.MERGES_KEY, "merges")]
    monkeypatch.setattr(F, "MERGE_UNDO_SEC", -1)
    async with session_scope() as s:
        assert await F.prune_merges(s) >= 1
        assert await F._setting_list(s, F.MERGES_KEY, "merges") == []


async def _denied_count() -> int:
    from sqlalchemy import text

    from domovoi.db.session import session_scope

    async with session_scope() as s:
        return int((await s.execute(text("SELECT count(*) FROM face_denylist"))).scalar())


async def _denied_like(emb) -> bool:
    from domovoi.db.session import session_scope

    async with session_scope() as s:
        return F.denied(await F._denylist(s), F.unit(emb))


async def _alice_and_bob(fh, cos: float | None = None):
    """Alice (3 faces) and Bob (2 faces, ``cos`` alike to her), both named:
    ``(alice group, bob group, alice, bob, a, b)``."""
    from domovoi.db.session import session_scope
    from domovoi.tests.test_media_faces import _person

    a = _face_base()
    b = _face_base() if cos is None else _lean(a, cos)
    await _photos(fh, {**{f"a{i}.png": [a] for i in range(3)}, **{f"b{i}.png": [b] for i in range(2)}})
    alice, bob = await _person("FT Alice"), await _person("FT Bob")
    async with session_scope() as s:
        big, small = [g["group_id"] for g in await F.unnamed_groups(s, more=True)]
        ga = (await F.name_group(s, big, alice))["group_id"]
        gb = (await F.name_group(s, small, bob))["group_id"]
    return ga, gb, alice, bob, a, b


async def _ids_of(group: int) -> set[int]:
    return {r[0] for r in await _states() if r[1] == group}


async def _merge(into: int, other: int) -> str:
    from domovoi.db.session import session_scope

    async with session_scope() as s:
        return (await F.merge_groups(s, into, [other]))["undo"]


async def _act(fn, *args, **kw):
    from domovoi.db.session import session_scope

    async with session_scope() as s:
        return await fn(s, *args, **kw)


@requires_db
async def test_forget_acts_on_what_is_filed_under_them_and_says_so(fh) -> None:  # noqa: F811
    ga, gb, alice, bob, _a, _b = await _alice_and_bob(fh)
    alices, bobs = await _ids_of(ga), await _ids_of(gb)
    undo = await _merge(ga, gb)
    # Bob: nothing is filed under Bob, and it says where his faces are.
    out = await _act(F.forget_person, bob)
    assert out["faces"] == 0 and out["denylisted"] == 0
    assert "were not removed" in out["notice"] and "open FT Alice" in out["notice"]
    assert await _ids_of(ga) == alices | bobs
    with pytest.raises(F.Refused):                 # forgotten: never undone
        await _act(F.undo_merge, undo)
    records = str(await _act(F._setting_list, F.MERGES_KEY, "merges"))
    assert f"'person_id': {bob}" not in records
    assert all(f[5] != bob for m in await _act(F._merges) for f in m["faces"])
    # His faces are still there, so asking again says so again.
    assert "were not removed" in (await _act(F.forget_person, bob))["notice"]


@requires_db
async def test_forgetting_the_holder_warns_first_and_needs_a_yes(fh, monkeypatch) -> None:  # noqa: F811
    from domovoi.tests.auth_testkit import bearer, install_fake_db, web_client

    install_fake_db(monkeypatch, admin=True, sessions={"adm"}, device_token="household")
    admin = {**bearer("adm"), "X-Requested-With": "t"}
    ga, gb, alice, _bob, _a, _b = await _alice_and_bob(fh)
    await _merge(ga, gb)
    async with web_client(headers={}) as c:
        listed = (await c.get("/api/faces/people", headers=admin)).json()["people"]
        warned = {p["id"]: p.get("merged_warning") for p in listed}
        assert "include FT Bob" in warned[alice]
        r = await c.post(f"/api/faces/people/{alice}/forget", headers=admin, json={})
        assert r.status_code == 409 and r.json()["detail"] == warned[alice]
        assert len(await _states()) == 5 and await _denied_count() == 0
        r = await c.post(f"/api/faces/people/{alice}/forget", headers=admin, json={"confirm_merged": True})
        assert r.status_code == 200, r.text
        assert "FT Bob" in r.json()["notice"] and "removed too" in r.json()["notice"]
    assert await _states() == []


@requires_db
async def test_split_off_faces_are_never_said_to_be_forgotten(fh) -> None:  # noqa: F811
    ga, gb, alice, bob, _a, _b = await _alice_and_bob(fh)
    bobs = sorted(await _ids_of(gb))
    await _merge(ga, gb)
    await _act(F.split_faces, bobs)
    out = await _act(F.forget_person, alice)
    assert "removed too" not in out.get("notice", "")
    assert {r[0] for r in await _states()} == set(bobs)
    out = await _act(F.forget_person, bob)
    assert "unnamed groups" in out["notice"] and out["faces"] == 0


@requires_db
async def test_delete_unnames_and_says_what_was_mixed(fh) -> None:  # noqa: F811
    ga, gb, _alice, bob, _a, _b = await _alice_and_bob(fh)
    await _merge(ga, gb)
    assert "filed under FT Alice" in await _act(F.delete_notice, bob)
    await _act(F.unname_faces, bob)
    assert len(await _ids_of(ga)) == 5


@requires_db
@pytest.mark.parametrize("what", ["nightly", "photo-deleted"])
async def test_undo_still_works_after_the_house_moved_on(fh, what) -> None:  # noqa: F811
    from sqlalchemy import text

    from domovoi.db.session import session_scope

    ga, gb, _alice, _bob, _a, _b = await _alice_and_bob(fh)
    bobs = sorted(await _ids_of(gb))
    async with session_scope() as s:           # one of Bob's is only a guess
        await s.execute(text("UPDATE media_faces SET confirmed = false WHERE id = :f"), {"f": bobs[1]})
    alices = await _ids_of(ga)
    undo = await _merge(ga, gb)
    if what == "nightly":
        async with session_scope() as s:
            await F.regroup(s, pause=None)
    else:
        async with session_scope() as s:
            await s.execute(text("DELETE FROM media_faces WHERE id = :f"), {"f": bobs[0]})
    await _act(F.undo_merge, undo)
    after = {r[0]: r for r in await _states()}
    assert await _ids_of(ga) >= alices
    assert not alices & await _ids_of(gb)
    if what == "nightly":
        assert after[bobs[0]][1] == gb and after[bobs[0]][3]


@requires_db
async def test_a_friendship_ending_drops_their_records(fh) -> None:  # noqa: F811
    house = b"h" * 32
    old = await _act(F._remember_merge, {"admin": False, "target": 1, "faces": [], "left": [None, False],
                                         "groups": [{"id": 1, "person_id": None, "hidden": False,
                                                     "house": house.hex()}]})
    await _act(F.forget_received, house)
    assert old not in [m["id"] for m in await _act(F._merges)]


@requires_db
async def test_someone_merged_away_is_still_listed(fh) -> None:  # noqa: F811
    ga, gb, _alice, bob, _a, _b = await _alice_and_bob(fh)
    bobs = await _ids_of(gb)
    await _merge(ga, gb)
    listed = {p["id"]: p for p in await _act(F.people_with_faces)}
    assert listed[bob]["group_id"] is None and listed[bob]["cover"] is None
    assert set(await _act(F.former_faces, bob)) == bobs


@requires_db
async def test_many_answers_never_push_an_admins_merge_out(fh, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr(F, "MERGES_MAX", 2)
    admin = await _act(F._remember_merge, {"admin": True, "groups": [], "faces": [], "target": 1})
    for _ in range(5):
        await _act(F._remember_merge, {"admin": False, "groups": [], "faces": [], "target": 2})
    kept = await _act(F._merges)
    assert admin in [m["id"] for m in kept] and len(kept) == 3
    # A record an older build wrote is just not undoable.
    old = await _act(F._remember_merge, {"admin": True, "groups": [], "faces": [], "target": 1})
    with pytest.raises(F.Refused):
        await _act(F.undo_merge, old)


@requires_db
async def test_unnamed_faces_put_with_someone_are_forgotten_with_them(fh) -> None:  # noqa: F811
    from domovoi.db.session import session_scope
    from domovoi.tests.test_media_faces import _person

    a = _face_base()
    b = _lean(a, 0.35)     # asked about, and too unlike for the look-alike sweep
    await _photos(fh, {**{f"a{i}.png": [a] for i in range(3)}, **{f"b{i}.png": [b] for i in range(2)}})
    alice = await _person("FT Alice")
    async with session_scope() as s:
        big, small = [g["group_id"] for g in await F.unnamed_groups(s, more=True)]
        ga = (await F.name_group(s, big, alice))["group_id"]
    await _merge(ga, small)
    out = await _act(F.forget_person, alice)
    assert "notice" not in out and out["faces"] == 5
    assert await _states() == []


@requires_db
async def test_a_face_since_said_to_be_a_third_persons_is_not_called_the_others(fh) -> None:  # noqa: F811
    from sqlalchemy import text

    from domovoi.db.session import session_scope
    from domovoi.tests.test_media_faces import _person

    ga, gb, alice, bob, _a, _b = await _alice_and_bob(fh)
    guess = sorted(await _ids_of(gb))[1]
    async with session_scope() as s:
        await s.execute(text("UPDATE media_faces SET confirmed = false WHERE id = :f"), {"f": guess})
    await _merge(ga, gb)
    carol = await _person("FT Carol")
    await _act(F.confirm_face, guess, carol)
    warned = await _act(F.holder_warnings)
    assert carol not in warned and "FT Bob" in warned[alice] and "dashboard: Photos, People" in warned[alice]
    out = await _act(F.forget_person, bob)
    assert "FT Carol" not in out["notice"] and "FT Alice" in out["notice"]


@requires_db
async def test_undo_is_refused_over_a_guess_since_confirmed_in_the_merged_group(fh) -> None:  # noqa: F811
    from sqlalchemy import text

    from domovoi.db.session import session_scope

    ga, gb, _alice, bob, _a, _b = await _alice_and_bob(fh)
    async with session_scope() as s:            # an unnamed group takes Bob in
        await s.execute(text("UPDATE face_groups SET person_id = NULL WHERE id = :g"), {"g": ga})
        await s.execute(text("UPDATE media_faces SET person_id = NULL, confirmed = false WHERE group_id = :g"),
                        {"g": ga})
    guess = sorted(await _ids_of(gb))[1]
    async with session_scope() as s:
        await s.execute(text("UPDATE media_faces SET confirmed = false WHERE id = :f"), {"f": guess})
    undo = await _merge(ga, gb)
    await _act(F.confirm_face, guess, bob)
    before = await _states()
    with pytest.raises(F.Refused):
        await _act(F.undo_merge, undo)
    assert await _states() == before


@requires_db
async def test_a_friendship_ending_keeps_what_is_about_the_household(fh) -> None:  # noqa: F811
    house = b"h" * 32
    kept = await _act(F._remember_merge, {
        "admin": True, "target": 1, "left": [1, False], "faces": [[9, 2, 8, True, 1, 7, True]],
        "groups": [{"id": 1, "person_id": 7, "hidden": False, "house": None},
                   {"id": 3, "person_id": None, "hidden": False, "house": house.hex()}]})
    await _act(F.forget_received, house)
    [record] = [m for m in await _act(F._merges) if m["id"] == kept]
    assert record["spent"] and [g["id"] for g in record["groups"]] == [1]
