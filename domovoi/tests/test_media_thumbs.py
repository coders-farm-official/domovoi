"""The one paced poster/thumbnail worker and the disk-pace rules around it.

``web/backend/api/media_thumbs.py`` (2026-11-29): a house whose server runs
in WSL reads its media from a Windows drive through drvfs, where ``ionice``
can't reach and parallel random reads freeze the PC. So: one job at a time,
the newest request first, a gap and a read budget between files, quiet
during a voice turn, ``.none`` only for a definite failure, the old marks
cleared once, orphaned posters swept; the Videos walk one library at a
time and kept on disk across restarts.

DB-free: the route functions are called directly with a stand-in request.
"""

from __future__ import annotations

import asyncio
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from web.backend.api import images as images_api
from web.backend.api import listing_cache, media_thumbs, media_walk
from web.backend.api import videos as videos_api
from web.backend.api.files_security import MediaLibrary


def _lib(root: Path, lib_id: str = "core:videos") -> MediaLibrary:
    return MediaLibrary(
        id=lib_id, label=lib_id, kind="core", icon="clapperboard", kind_icon="folder",
        owner=None, root_path=root, editable=True, importable=True, doc_editing=False,
        reindex_kind=None, present=True,
    )


@pytest.fixture
def worker():
    w = media_thumbs.ThumbWorker()
    w.autostart = False
    w.gap_sec = 0.5
    slept: list[float] = []

    async def _sleep(s):
        slept.append(s)

    async def _quiet():
        return False

    w.sleep = _sleep
    w.voice_busy = _quiet
    w.slept = slept  # type: ignore[attr-defined]
    return w


@pytest.fixture
def shared_worker(monkeypatch):
    """The process's WORKER, run by hand, for the route tests."""
    w = media_thumbs.WORKER
    w.reset()
    monkeypatch.setattr(w, "autostart", False)
    monkeypatch.setattr(w, "gap_sec", 0.0)

    async def _no_sleep(_s):
        return None

    async def _quiet():
        return False

    monkeypatch.setattr(w, "sleep", _no_sleep)
    monkeypatch.setattr(w, "voice_busy", _quiet)
    monkeypatch.setattr(w, "on_ready", None)
    media_thumbs.KNOWN.clear()
    listing_cache.clear()
    yield w
    w.reset()
    media_thumbs.KNOWN.clear()
    listing_cache.clear()


def _job(key: str, log: list, outcome: str = "ok", **kw) -> media_thumbs.Job:
    async def run():
        log.append(key)
        return outcome

    return media_thumbs.Job(key=key, run=run, est_bytes=0, **kw)


# ─── The queue ───────────────────────────────────────────────────────────────
def test_newest_request_first_and_asking_again_moves_it_to_the_front(worker) -> None:
    ran: list[str] = []
    for k in ("a", "b", "c"):
        assert worker.enqueue(_job(k, ran))
    worker.enqueue(_job("a", ran))          # the page scrolled back to "a"
    assert worker.pending_keys() == ["a", "c", "b"]
    assert asyncio.run(worker.drain()) == 3
    assert ran == ["a", "c", "b"]
    assert worker.stats["queued"] == 3, "asking again doesn't make a second job"


def test_one_job_at_a_time_with_a_gap_between_files(worker) -> None:
    worker.autostart = True
    running = [0]
    most = [0]

    def job(k):
        async def run():
            running[0] += 1
            most[0] = max(most[0], running[0])
            await asyncio.sleep(0.01)
            running[0] -= 1
            return "ok"
        return media_thumbs.Job(key=k, run=run, est_bytes=0)

    async def go():
        for k in "abcde":
            worker.enqueue(job(k))
        for _ in range(500):
            if worker.stats["done"] == 5:
                break
            await asyncio.sleep(0.01)

    asyncio.run(go())
    assert worker.stats["done"] == 5
    assert most[0] == 1 and worker.stats["max_running"] == 1
    assert worker.slept.count(0.5) == 5, "a gap after every file"


def test_a_job_waits_while_a_voice_turn_runs(worker) -> None:
    turns = [True, True, False]

    async def busy():
        return turns.pop(0) if turns else False

    worker.voice_busy = busy
    ran: list[str] = []
    worker.enqueue(_job("a", ran))
    asyncio.run(worker.drain())
    assert ran == ["a"]
    assert worker.slept[:2] == [media_thumbs.VOICE_POLL_SEC] * 2
    assert worker.stats["voice_waits"] == 1


def test_the_read_budget_paces_bytes_per_minute() -> None:
    now = [0.0]
    b = media_thumbs.ReadBudget(per_minute=60 * 1000, burst=5000, clock=lambda: now[0])
    assert b.charge(5000) == 0.0                     # the burst
    assert b.charge(2000) == pytest.approx(2.0)      # 1000 B/s
    now[0] += 2.0
    assert b.charge(1000) == pytest.approx(1.0)


def test_the_worker_pays_the_budget_before_each_job(worker) -> None:
    worker.budget = media_thumbs.ReadBudget(per_minute=60 * 1000, burst=0, clock=lambda: 0.0)
    ran: list[str] = []
    worker.enqueue(media_thumbs.Job(key="big", run=_job("big", ran).run, est_bytes=3000))
    asyncio.run(worker.drain())
    assert ran == ["big"] and pytest.approx(3.0) in worker.slept


def test_definite_failure_marks_but_a_retry_backs_off(worker, tmp_path) -> None:
    now = [100.0]
    worker.clock = lambda: now[0]
    ran: list[str] = []
    mark = tmp_path / "k.none"
    worker.enqueue(_job("bad", ran, "failed", sentinel=mark))
    worker.enqueue(_job("slow", ran, "retry", sentinel=tmp_path / "s.none"))
    asyncio.run(worker.drain())
    assert mark.is_file() and not (tmp_path / "s.none").exists()
    assert worker.stats["failed"] == 1 and worker.stats["retried"] == 1
    assert not worker.enqueue(_job("slow", ran, "retry")), "backing off"
    now[0] += media_thumbs.RETRY_BASE_SEC + 1
    assert worker.enqueue(_job("slow", ran, "retry"))
    asyncio.run(worker.drain())
    now[0] += media_thumbs.RETRY_BASE_SEC + 1
    assert not worker.enqueue(_job("slow", ran, "retry")), "the back-off doubled"
    now[0] += media_thumbs.RETRY_BASE_SEC
    assert worker.enqueue(_job("slow", ran, "ok"))


def test_a_saved_picture_is_announced_once_with_the_names_it_was_asked_by(worker) -> None:
    seen = []

    async def ready(event, payload):
        seen.append((event, payload))

    worker.on_ready = ready
    a = {"kind": "poster", "library_id": "core:videos", "path": "a.mp4"}
    b = {"kind": "poster", "library_id": "core:videos", "path": "./a.mp4"}
    worker.enqueue(_job("poster:k", [], idents=[a]))
    worker.enqueue(_job("poster:k", [], idents=[b]))
    worker.enqueue(_job("poster:x", [], "failed", idents=[{"kind": "poster"}]))
    asyncio.run(worker.drain())
    assert seen == [("media_thumbs.ready", {"data": {"items": [a, b]}})]


# ─── Upkeep ──────────────────────────────────────────────────────────────────
def test_the_old_failure_marks_are_cleared_once(tmp_path) -> None:
    posters = tmp_path / "video_posters"
    thumbs = tmp_path / "image_thumbs"
    (thumbs / "m").mkdir(parents=True)
    posters.mkdir()
    (posters / "aaa.none").touch()
    (posters / "bbb.jpg").write_bytes(b"x")
    (thumbs / "m" / "ccc.none").touch()
    assert media_thumbs.clear_failed_marks_once([posters, thumbs]) == 2
    assert (posters / "bbb.jpg").is_file()
    assert (posters / media_thumbs.CLEARED_MARK).exists()
    (posters / "ddd.none").touch()                   # a real failure, after the upgrade
    assert media_thumbs.clear_failed_marks_once([posters, thumbs]) == 0
    assert (posters / "ddd.none").exists()
    # A folder that doesn't exist yet is marked too (nothing to clear later).
    fresh = tmp_path / "new"
    assert media_thumbs.clear_failed_marks_once([fresh]) == 0
    assert (fresh / media_thumbs.CLEARED_MARK).exists()


def test_posters_whose_video_is_gone_are_swept_after_the_grace(tmp_path) -> None:
    d = tmp_path / "posters"
    d.mkdir()
    old = time.time() - media_thumbs.GC_GRACE_SEC - 60
    for name in ("live.jpg", "gone.jpg", "gone2.none", "young.jpg"):
        (d / name).write_bytes(b"x")
    for name in ("live.jpg", "gone.jpg", "gone2.none"):
        os.utime(d / name, (old, old))
    assert media_thumbs.collect_orphans(d, {"live"}) == 2
    assert sorted(p.name for p in d.iterdir() if not p.name.startswith(".")) == ["live.jpg", "young.jpg"]
    os.utime(d / "young.jpg", (old, old))
    assert media_thumbs.collect_orphans(d, {"live"}) == 0, "at most once a day"
    assert media_thumbs.collect_orphans(d, {"live"}, now=time.time() + media_thumbs.GC_EVERY_SEC + 1) == 1


# ─── The walk ────────────────────────────────────────────────────────────────
def test_walks_run_one_at_a_time(tmp_path, monkeypatch) -> None:
    roots = []
    for i in range(4):
        r = tmp_path / f"lib{i}"
        r.mkdir()
        (r / "a.mp4").write_bytes(b"x")
        roots.append(r)
    real = media_walk._walk

    def slow(*a, **k):
        time.sleep(0.05)
        return real(*a, **k)

    monkeypatch.setattr(media_walk, "_walk", slow)
    media_walk.walk_stats.update(walks=0, running=0, max_running=0)
    threads = [threading.Thread(target=media_walk.walk_library_files,
                                args=(_lib(r, f"lib{i}"), frozenset({".mp4"})))
               for i, r in enumerate(roots)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert media_walk.walk_stats["walks"] == 4
    assert media_walk.walk_stats["max_running"] == 1


def test_the_videos_list_reads_libraries_in_turn() -> None:
    """No asyncio.gather of one thread per library any more."""
    import inspect

    src = inspect.getsource(videos_api.list_videos)
    assert "gather" not in src


def test_the_walk_is_kept_across_a_restart_and_checked(tmp_path) -> None:
    listing_cache.clear()
    try:
        root = tmp_path / "Videos"
        (root / "a").mkdir(parents=True)
        (root / "a" / "one.mp4").write_bytes(b"1")
        lib = _lib(root)
        snap = videos_api._library_snapshot(lib, False)
        assert [r["rel"] for r in snap.rows] == ["a/one.mp4"] and snap.rows[0]["v"]
        kept = list(listing_cache.persist_dir().glob("*.json"))
        assert len(kept) == 1

        # A restart: memory gone, the file stays. No walk.
        listing_cache._snapshots.clear()
        builds = listing_cache.stats["builds"]
        again = videos_api._library_snapshot(lib, False)
        assert listing_cache.stats["builds"] == builds and listing_cache.stats["restored"] == 1
        assert again.rows == snap.rows
        # The poster lookup works from the restored rows.
        assert videos_api._walked_poster(lib, "a/one.mp4")[1] == snap.rows[0]["v"]

        # Changed while down: a folder's mtime moved, so it walks again.
        listing_cache._snapshots.clear()
        (root / "a" / "two.mp4").write_bytes(b"2")
        st = os.stat(root / "a")
        os.utime(root / "a", ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))
        fresh = videos_api._library_snapshot(lib, False)
        assert sorted(r["rel"] for r in fresh.rows) == ["a/one.mp4", "a/two.mp4"]
        assert listing_cache.stats["builds"] == builds + 1

        # Too old (wall time carried over): walks again.
        listing_cache._snapshots.clear()
        old_age = listing_cache.MAX_AGE_SEC
        try:
            listing_cache.MAX_AGE_SEC = -1.0
            videos_api._library_snapshot(lib, False)
        finally:
            listing_cache.MAX_AGE_SEC = old_age
        assert listing_cache.stats["builds"] == builds + 2

        # A write here forgets the kept copy too.
        listing_cache.invalidate("core:videos")
        assert list(listing_cache.persist_dir().glob("*.json")) == []
    finally:
        listing_cache.clear()


def test_a_listing_lives_for_hours_not_minutes() -> None:
    assert listing_cache.MAX_AGE_SEC >= 3600


# ─── The routes use the one worker ───────────────────────────────────────────
def _request(headers=None):
    return SimpleNamespace(headers=headers or {})


def test_posters_and_thumbnails_from_every_page_share_the_one_worker(tmp_path, monkeypatch, shared_worker) -> None:
    """Videos posters, Photos thumbnails and a picture in any Files library
    (Documents here) all queue on media_thumbs.WORKER and answer at once."""
    from PIL import Image

    vids = tmp_path / "Videos"
    docs = tmp_path / "Documents"
    vids.mkdir()
    docs.mkdir()
    (vids / "a.mp4").write_bytes(b"x")
    Image.new("RGB", (4, 4)).save(docs / "scan.png")
    libs = [_lib(vids), _lib(docs, "core:documents")]

    async def build():
        return libs

    monkeypatch.setattr(videos_api, "build_libraries", build)
    monkeypatch.setattr(images_api, "build_libraries", build)
    monkeypatch.setattr(videos_api.core_settings, "video_posters_dir", str(tmp_path / "posters"))
    monkeypatch.setattr(images_api.core_settings, "image_thumbs_dir", str(tmp_path / "thumbs"))

    async def go():
        p = await videos_api.poster(library_id="core:videos", path="a.mp4", v=None, request=_request())
        t = await images_api.thumb(library_id="core:documents", path="scan.png", size="s",
                                   v=None, request=_request())
        return p, t

    p, t = asyncio.run(go())
    assert p.status_code == 204 and t.status_code == 204
    assert p.headers["cache-control"] == t.headers["cache-control"] == "no-store"
    assert [k.split(":", 1)[0] for k in shared_worker.pending_keys()] == ["thumb", "poster"]


SPELLINGS = ("Trips/a.{ext}", "./Trips/a.{ext}", "Trips//a.{ext}", "/Trips/a.{ext}",
             "Trips/./a.{ext}", "Trips\\a.{ext}", "./Trips/.//a.{ext}")


def _spelling_house(tmp_path, monkeypatch):
    from PIL import Image

    pics = tmp_path / "Pictures"
    (pics / "Trips").mkdir(parents=True)
    Image.new("RGB", (4, 4)).save(pics / "Trips" / "a.jpg")
    (pics / "Trips" / "a.mp4").write_bytes(b"x")
    libs = [_lib(pics, "core:pictures")]

    async def build():
        return libs

    monkeypatch.setattr(videos_api, "build_libraries", build)
    monkeypatch.setattr(images_api, "build_libraries", build)
    monkeypatch.setattr(videos_api.core_settings, "video_posters_dir", str(tmp_path / "posters"))
    monkeypatch.setattr(images_api.core_settings, "image_thumbs_dir", str(tmp_path / "thumbs"))
    return pics


async def _ask(route, path):
    from fastapi import HTTPException

    try:
        if route == "thumb":
            return (await images_api.thumb(library_id="core:pictures", path=path, size="m",
                                           v=None, request=_request())).status_code
        return (await videos_api.poster(library_id="core:pictures", path=path, v=None,
                                        request=_request())).status_code
    except HTTPException as e:
        return e.status_code


@pytest.mark.parametrize("route,ext", [("thumb", "jpg"), ("poster", "mp4")])
def test_every_spelling_of_one_file_is_one_cache_entry(tmp_path, monkeypatch, shared_worker, route, ext) -> None:
    """Security review round 7 (MEDIA.md Low): the cache was keyed by the
    caller's spelling, so each spelling was a new thumbnail on disk and a
    new row in memory. Now it is the canonical library-relative path."""
    pics = _spelling_house(tmp_path, monkeypatch)

    async def extract(src, dest):
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"jpg")
        return "ok"

    monkeypatch.setattr(videos_api, "_extract_poster", extract)

    async def go():
        codes = [await _ask(route, s.format(ext=ext)) for s in SPELLINGS]
        # A different case is the same file only where the disk ignores case
        # (Windows, drvfs, a Mac volume); elsewhere it is no file at all.
        upper = await _ask(route, f"trips/A.{ext.upper()}")
        climbs = [await _ask(route, f"Trips/../Trips/a.{ext}"), await _ask(route, f"../Pictures/Trips/a.{ext}")]
        return codes, upper, climbs

    codes, upper, climbs = asyncio.run(go())
    assert set(codes) == {204}, codes
    assert upper in (204, 404)
    assert all(c in (400, 404) for c in climbs), climbs
    assert len(shared_worker.pending_keys()) == 1, "one job for every spelling"
    asyncio.run(shared_worker.drain())
    cache = tmp_path / ("thumbs" if route == "thumb" else "posters")
    made = [p for p in cache.rglob("*") if p.is_file() and not p.name.startswith(".")]
    assert len(made) == 1, made
    # Asked again in every spelling: the one saved picture, nothing new queued.
    async def again_all():
        return [await _ask(route, s.format(ext=ext)) for s in SPELLINGS]

    again = asyncio.run(again_all())
    assert set(again) == {200} and shared_worker.pending_keys() == []
    assert len(media_thumbs.KNOWN) <= 2, "trivial spellings share one in-memory row"
    assert (pics / "Trips" / f"a.{ext}").is_file()


def test_the_canonical_path_is_the_realpath_inside_the_library(tmp_path) -> None:
    media_thumbs.KNOWN.clear()
    root = tmp_path / "lib"
    (root / "Trips").mkdir(parents=True)
    f = root / "Trips" / "a.jpg"
    f.write_bytes(b"x")
    fold = media_thumbs._case_insensitive_at(f)
    assert media_thumbs.canonical_rel(root.resolve(), f.resolve()) == ("trips/a.jpg" if fold else "Trips/a.jpg")
    media_thumbs.KNOWN.clear()
    assert media_thumbs.normal_spelling("./Trips//a.jpg") == "Trips/a.jpg"
    assert media_thumbs.normal_spelling("Trips\\.\\a.jpg") == "Trips/a.jpg"
    # Any ".." goes the slow way, through safe_join, which refuses it.
    assert media_thumbs.normal_spelling("Trips/../Trips/a.jpg") is None
    assert media_thumbs.normal_spelling("../x.jpg") is None
    assert media_thumbs.normal_spelling("") is None


def test_case_and_unicode_spellings_are_one_key_and_one_job_without_listing_a_folder(
        tmp_path, monkeypatch, shared_worker) -> None:
    """R7-MEDIA-4 option 3: on a case-insensitive mount the key is the
    resolved path, NFC-normalised and casefolded — no folder listing on the
    request path. Linux's realpath on drvfs keeps the case it was GIVEN, so
    the stand-in resolve below hands back each spelling as asked, as drvfs
    would; and every os.scandir fails the test."""
    import unicodedata

    from PIL import Image

    pics = tmp_path / "Pictures"
    (pics / "Café").mkdir(parents=True)
    real = pics / "Café" / "Été.jpg"
    Image.new("RGB", (4, 4)).save(real)
    real_stat = real.stat()

    class AsGiven(type(tmp_path)):  # a path that answers like the one file
        def stat(self, *a, **k):
            return real_stat

        def is_file(self, *a, **k):
            return True

    def resolve_as_given(lib, path):
        return AsGiven(lib.root_path) / path.replace("\\", "/").strip("/")

    async def build():
        return [_lib(pics, "core:pictures")]

    def no_listing(*a, **k):
        raise AssertionError("a folder was listed on the request path")

    monkeypatch.setattr(images_api, "build_libraries", build)
    monkeypatch.setattr(images_api, "_resolve_image", resolve_as_given)
    monkeypatch.setattr(images_api.core_settings, "image_thumbs_dir", str(tmp_path / "thumbs"))
    monkeypatch.setattr(media_thumbs, "_case_insensitive_at", lambda target: True)

    nfc = unicodedata.normalize("NFC", "Café/Été.jpg")
    nfd = unicodedata.normalize("NFD", "Café/Été.jpg")
    assert nfc != nfd
    spellings = [nfc, nfd, "CAFÉ/ÉTÉ.JPG", unicodedata.normalize("NFD", "café/été.JPG"), "./Café//Été.jpg"]

    async def go():
        return [(await images_api.thumb(library_id="core:pictures", path=s, size="m", v=None,
                                        request=_request())).status_code for s in spellings]

    # Only the requests run with listing forbidden (the fixtures' own
    # clean-up lists folders afterwards).
    with monkeypatch.context() as m:
        m.setattr(os, "scandir", no_listing)
        codes = asyncio.run(go())
        keys = {media_thumbs.canonical_rel(pics, resolve_as_given(_lib(pics, "x"), s)) for s in spellings}
    assert codes == [204] * len(spellings)
    assert len(shared_worker.pending_keys()) == 1, shared_worker.pending_keys()
    assert keys == {"café/été.jpg"}


def test_a_leading_double_slash_is_refused_like_the_route_refuses_it(tmp_path, monkeypatch, shared_worker) -> None:
    """Item 3: "//x" is a UNC path to safe_join (400); the path cache must
    not answer it even after the plain spelling filled it."""
    from fastapi import HTTPException

    for bad in ("//Trips/a.jpg", "\\\\host\\share\\a.jpg", "C:/Trips/a.jpg", "c:Trips/a.jpg"):
        assert media_thumbs.normal_spelling(bad) is None, bad
    _spelling_house(tmp_path, monkeypatch)

    async def go():
        ok = await images_api.thumb(library_id="core:pictures", path="Trips/a.jpg", size="m",
                                    v=None, request=_request())
        try:
            await images_api.thumb(library_id="core:pictures", path="//Trips/a.jpg", size="m",
                                   v=None, request=_request())
        except HTTPException as e:
            return ok.status_code, e.status_code
        return ok.status_code, None

    assert asyncio.run(go()) == (204, 400)


def test_the_in_memory_caches_are_bounded(monkeypatch) -> None:
    known = media_thumbs.KnownKeys(max_items=50)
    for i in range(500):
        known.put(("thumb", "lib", "/r", f"p{i}"), Path("x"), f"k{i}", 1)
    assert len(known) == 50
    assert known.get(("thumb", "lib", "/r", "p499")) is not None
    assert known.get(("thumb", "lib", "/r", "p0")) is None
    assert media_thumbs.KNOWN._lru.max_items == media_thumbs.KNOWN_MAX_ITEMS

    w = media_thumbs.ThumbWorker()
    w.autostart = False
    monkeypatch.setattr(media_thumbs, "MAX_PENDING", 10)

    async def _no_sleep(_s):
        return None

    async def _quiet():
        return False

    w.sleep, w.voice_busy = _no_sleep, _quiet
    for i in range(30):
        w.enqueue(_job(f"r{i}", [], "retry"))
    assert len(w.pending_keys()) == 10, "the queue keeps the newest requests"
    asyncio.run(w.drain())
    assert len(w._retry) <= 10, "the back-off table is bounded too"


def test_an_in_process_caller_waits_for_the_worker(tmp_path, monkeypatch, shared_worker) -> None:
    """The core's room screens call the route in process, with no socket to
    hear "ready" on: they wait for the worker instead of getting a 204."""
    vids = tmp_path / "Videos"
    vids.mkdir()
    (vids / "a.mp4").write_bytes(b"x")

    async def build():
        return [_lib(vids)]

    async def extract(src, dest):
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"jpg")
        return "ok"

    monkeypatch.setattr(videos_api, "build_libraries", build)
    monkeypatch.setattr(videos_api, "_extract_poster", extract)
    monkeypatch.setattr(videos_api.core_settings, "video_posters_dir", str(tmp_path / "posters"))
    monkeypatch.setattr(shared_worker, "autostart", True)
    resp = asyncio.run(videos_api.poster(library_id="core:videos", path="a.mp4"))
    assert resp.status_code == 200 and resp.headers["cache-control"] == "no-store"


async def test_a_walked_poster_resolves_the_file_again_before_ffmpeg(tmp_path, monkeypatch) -> None:
    """R7F-MEDIA-2: the cached walk's row names the poster key only; the
    file ffmpeg opens is confined to the library at make time, so a walked
    file that became a link out of the library is never read."""
    from web.backend.api import videos as videos_api

    root = tmp_path / "lib"
    root.mkdir()
    lib = SimpleNamespace(id="lib1", root_path=root)
    seen: list = []

    async def extract(target, jpg):
        seen.append(target)
        return "ok"

    monkeypatch.setattr(videos_api, "_extract_poster", extract)
    # Not in the library (gone, or a link out that safe_join refuses).
    assert await videos_api._make_walked_poster(lib, "clip.mp4", tmp_path / "p.jpg") == "failed"
    assert seen == []
    (root / "clip.mp4").write_bytes(b"v")
    assert await videos_api._make_walked_poster(lib, "clip.mp4", tmp_path / "p.jpg") == "ok"
    assert seen == [(root / "clip.mp4").resolve()] or seen == [root / "clip.mp4"]
