"""Endpoint tests for the Videos API — web/backend/api/videos.py.

Same harness as test_files_api: lives under ``domovoi/tests`` for the
test-DB conftest safety net, registry stubbed to tmp-dir libraries so the
walk/stream/position behavior is deterministic. Poster extraction is
stubbed (no ffmpeg dependency in CI); the cache/sentinel logic is what's
under test. Admin gating passes via the pre-setup grace.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import web.backend.api.videos as videos_api
from domovoi.tests.conftest import requires_db
from web.backend.api import media_thumbs
from web.backend.api.files_security import MediaLibrary
from web.backend.main import app


@pytest.fixture
def roots(tmp_path):
    movies = tmp_path / "movies"
    usb = tmp_path / "usb"
    for d in (movies, usb):
        d.mkdir()
    return {"movies": movies, "usb": usb}


def _library(**kw) -> MediaLibrary:
    base = dict(
        id="core:documents", label="Documents", kind="core", icon="file-text",
        kind_icon="folder", owner=None, editable=True, importable=True,
        doc_editing=False, reindex_kind=None, present=True,
    )
    base.update(kw)
    return MediaLibrary(**base)


@pytest.fixture
def registry(roots, monkeypatch):
    libs = {
        "core:documents": _library(
            id="core:documents", label="Documents", root_path=roots["movies"],
        ),
        "removable:E": _library(
            id="removable:E", label="USB (E:)", kind="removable",
            icon="hard-drive", kind_icon="hard-drive", owner="/dev/sdb1",
            root_path=roots["usb"], editable=False, importable=False,
        ),
    }

    async def _build():
        return list(libs.values())

    monkeypatch.setattr(videos_api, "build_libraries", _build)
    return libs


@pytest.fixture
def poster_dir(tmp_path, monkeypatch):
    d = tmp_path / "posters"
    monkeypatch.setattr(videos_api.core_settings, "video_posters_dir", str(d))
    return d


def _client():
    return TestClient(app, headers={"X-Requested-With": "domovoi-tests"})


def _mkvideo(root: Path, rel: str, data: bytes = b"\x00" * 64) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


# ─── GET /list ──────────────────────────────────────────────────────────────
@requires_db
def test_list_walks_all_libraries_and_filters(registry, roots):
    _mkvideo(roots["movies"], "Movies/night.mkv")
    _mkvideo(roots["movies"], "clip.mp4")
    _mkvideo(roots["usb"], "trip.webm")
    _mkvideo(roots["movies"], "song.mp3")            # not a video
    _mkvideo(roots["movies"], ".hidden/secret.mp4")  # hidden dir pruned
    with _client() as c:
        r = c.get("/api/videos/list")
    assert r.status_code == 200
    vids = r.json()["videos"]
    keys = {(v["library_id"], v["rel"]) for v in vids}
    assert keys == {
        ("core:documents", "Movies/night.mkv"),
        ("core:documents", "clip.mp4"),
        ("removable:E", "trip.webm"),
    }
    night = next(v for v in vids if v["rel"] == "Movies/night.mkv")
    assert night["name"] == "night.mkv"
    assert night["library_label"] == "Documents"
    assert night["size"] == 64


@requires_db
def test_list_walks_the_core_videos_library(tmp_path, monkeypatch):
    """A video dropped into VIDEOS_DIR shows on the Videos tab as core:videos.
    The registry here is the REAL core-library builder (only the plugin and
    removable halves are left out), so this pins the whole path from the
    setting to the list."""
    from web.backend.api import files_security as fs

    videos = tmp_path / "Videos"
    videos.mkdir()
    for attr in ("music_dir", "audiobooks_dir", "podcasts_dir", "documents_dir",
                 "pictures_dir"):
        monkeypatch.setattr(fs.core_settings, attr, str(tmp_path / "elsewhere" / attr))
    monkeypatch.setattr(fs.core_settings, "videos_dir", str(videos))

    async def _core_libraries():
        return fs.build_core_libraries(fs._allowed_under_config())

    monkeypatch.setattr(videos_api, "build_libraries", _core_libraries)
    _mkvideo(videos, "Holidays/beach.mp4")
    _mkvideo(videos, "notes.txt")  # not a video

    with _client() as c:
        r = c.get("/api/videos/list")
    assert r.status_code == 200
    vids = r.json()["videos"]
    assert {(v["library_id"], v["rel"]) for v in vids} == {
        ("core:videos", "Holidays/beach.mp4")
    }
    assert vids[0]["library_label"] == "Videos"


@requires_db
def test_list_has_the_phone_clips_in_the_pictures_library(tmp_path, monkeypatch):
    """Photos lists photos only (owner, 2026-12-06), so a phone's clip
    saved in Pictures must be on the Videos page, or it is nowhere. The
    REAL core-library builder: Pictures is walked for videos like any
    library, and its photos are left out."""
    from web.backend.api import files_security as fs

    pictures = tmp_path / "Pictures"
    videos = tmp_path / "Videos"
    pictures.mkdir()
    videos.mkdir()
    for attr in ("music_dir", "audiobooks_dir", "podcasts_dir", "documents_dir"):
        monkeypatch.setattr(fs.core_settings, attr, str(tmp_path / "elsewhere" / attr))
    monkeypatch.setattr(fs.core_settings, "pictures_dir", str(pictures))
    monkeypatch.setattr(fs.core_settings, "videos_dir", str(videos))

    async def _core_libraries():
        return fs.build_core_libraries(fs._allowed_under_config())

    monkeypatch.setattr(videos_api, "build_libraries", _core_libraries)
    _mkvideo(pictures, "Camera/clip.mp4")
    _mkvideo(pictures, "Camera/IMG_0001.jpg")   # a photo: Photos, not Videos
    _mkvideo(videos, "film.mkv")

    with _client() as c:
        r = c.get("/api/videos/list", params={"limit": 50})
    assert r.status_code == 200
    body = r.json()
    assert {(v["library_id"], v["rel"]) for v in body["videos"]} == {
        ("core:pictures", "Camera/clip.mp4"),
        ("core:videos", "film.mkv"),
    }
    clip = next(v for v in body["videos"] if v["rel"] == "Camera/clip.mp4")
    assert clip["library_label"] == "Pictures"
    totals = {lib["library_id"]: lib["total"] for lib in body["libraries"]}
    assert totals["core:pictures"] == 1 and totals["core:videos"] == 1


# ─── GET /stream ────────────────────────────────────────────────────────────
@requires_db
def test_stream_full_and_range_and_mime(registry, roots):
    _mkvideo(roots["movies"], "clip.mkv", b"0123456789")
    with _client() as c:
        full = c.get("/api/videos/stream",
                     params={"library_id": "core:documents", "path": "clip.mkv"})
        part = c.get("/api/videos/stream",
                     params={"library_id": "core:documents", "path": "clip.mkv"},
                     headers={"Range": "bytes=2-5"})
    assert full.status_code == 200
    assert full.headers["content-type"].startswith("video/x-matroska")
    assert full.content == b"0123456789"
    assert part.status_code == 206
    assert part.content == b"2345"
    assert part.headers["content-range"] == "bytes 2-5/10"


@requires_db
def test_stream_rejects_non_video_and_escape(registry, roots):
    _mkvideo(roots["movies"], "notes.txt")
    with _client() as c:
        bad_ext = c.get("/api/videos/stream",
                        params={"library_id": "core:documents", "path": "notes.txt"})
        escape = c.get("/api/videos/stream",
                       params={"library_id": "core:documents", "path": "../../x.mp4"})
        unknown = c.get("/api/videos/stream",
                        params={"library_id": "nope", "path": "a.mp4"})
        ejected = c.get("/api/videos/stream",
                        params={"library_id": "removable:F", "path": "a.mp4"})
    assert bad_ext.status_code == 400
    assert escape.status_code == 400
    assert unknown.status_code == 404
    assert ejected.status_code == 410


# ─── GET /poster ────────────────────────────────────────────────────────────
# Posters are made by the paced background worker (media_thumbs): a miss
# answers 204 no-store at once and queues the job; these tests run the
# queue by hand (worker fixture) rather than racing a background task.
@pytest.fixture(autouse=True)
def worker():
    from web.backend.api import listing_cache

    w = media_thumbs.WORKER
    w.reset()
    w.autostart = False
    w.gap_sec = 0.0

    async def _no_sleep(_s):
        return None

    async def _quiet():
        return False

    saved = (w.sleep, w.voice_busy, w.on_ready)
    w.sleep, w.voice_busy, w.on_ready = _no_sleep, _quiet, None
    media_thumbs.KNOWN.clear()
    listing_cache.clear()
    videos_api._combined.update(parts=(), snap=None)
    yield w
    w.sleep, w.voice_busy, w.on_ready = saved
    w.reset()
    w.autostart = True
    w.gap_sec = media_thumbs.GAP_SEC
    media_thumbs.KNOWN.clear()
    listing_cache.clear()
    videos_api._combined.update(parts=(), snap=None)


def _drain(w) -> int:
    return asyncio.run(w.drain())


@requires_db
def test_poster_caches_and_sentinels(registry, roots, poster_dir, monkeypatch, worker):
    _mkvideo(roots["movies"], "clip.mp4")
    calls = []

    async def _fake_extract(src, dest):
        calls.append(src)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"jpegdata")
        return "ok"

    monkeypatch.setattr(videos_api, "_extract_poster", _fake_extract)
    with _client() as c:
        first = c.get("/api/videos/poster",
                      params={"library_id": "core:documents", "path": "clip.mp4"})
        # Never waits for ffmpeg: queued, not cached by the browser.
        assert first.status_code == 204
        assert first.headers["cache-control"] == "no-store"
        assert calls == [] and len(worker.pending_keys()) == 1
        assert _drain(worker) == 1
        second = c.get("/api/videos/poster",
                       params={"library_id": "core:documents", "path": "clip.mp4"})
        third = c.get("/api/videos/poster",
                      params={"library_id": "core:documents", "path": "clip.mp4"})
    assert second.status_code == 200
    assert second.content == b"jpegdata"
    assert second.headers["etag"].startswith('"') and second.headers["cache-control"] == "private, no-cache"
    assert third.status_code == 200
    assert len(calls) == 1  # later hits served from cache

    # A definite failure → 204 + sentinel; the sentinel suppresses re-probing.
    _mkvideo(roots["movies"], "broken.webm")
    fails = []

    async def _fail_extract(src, dest):
        fails.append(src)
        return "failed"

    monkeypatch.setattr(videos_api, "_extract_poster", _fail_extract)
    with _client() as c:
        p1 = c.get("/api/videos/poster",
                    params={"library_id": "core:documents", "path": "broken.webm"})
        _drain(worker)
        p2 = c.get("/api/videos/poster",
                    params={"library_id": "core:documents", "path": "broken.webm"})
        assert worker.pending_keys() == []
    assert p1.status_code == 204 and p2.status_code == 204
    assert p2.headers["cache-control"] == media_thumbs.FAILED
    assert len(fails) == 1
    assert len(list(poster_dir.glob("*.none"))) == 1


@requires_db
def test_poster_timeout_is_not_marked_failed_and_retries_later(registry, roots, poster_dir, monkeypatch, worker):
    """The bug this replaces: a timeout wrote a permanent ``.none`` under a
    week-long cache header, so a poster that lost a race never came back."""
    _mkvideo(roots["movies"], "slow.mp4")
    outcomes = ["retry", "ok"]

    async def _extract(src, dest):
        got = outcomes.pop(0)
        if got == "ok":
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"late")
        return got

    monkeypatch.setattr(videos_api, "_extract_poster", _extract)
    now = [1000.0]
    worker.clock = lambda: now[0]
    try:
        with _client() as c:
            q = {"library_id": "core:documents", "path": "slow.mp4"}
            assert c.get("/api/videos/poster", params=q).status_code == 204
            _drain(worker)
            assert not list(poster_dir.glob("*.none")), "a timeout is never a failure mark"
            again = c.get("/api/videos/poster", params=q)
            assert again.status_code == 204 and again.headers["cache-control"] == "no-store"
            assert worker.pending_keys() == [], "backing off: not queued yet"
            now[0] += media_thumbs.RETRY_BASE_SEC + 1
            assert c.get("/api/videos/poster", params=q).status_code == 204
            assert _drain(worker) == 1
            assert c.get("/api/videos/poster", params=q).content == b"late"
    finally:
        worker.clock = media_thumbs.time.monotonic


@requires_db
def test_poster_url_key_makes_it_immutable_and_etag_answers_304(registry, roots, poster_dir, monkeypatch, worker):
    _mkvideo(roots["movies"], "clip.mp4")

    async def _fake_extract(src, dest):
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"jpegdata")
        return "ok"

    monkeypatch.setattr(videos_api, "_extract_poster", _fake_extract)
    with _client() as c:
        row = c.get("/api/videos/list").json()["videos"][0]
        assert row["v"] and "mtime_ns" not in row
        q = {"library_id": "core:documents", "path": "clip.mp4", "v": row["v"]}
        c.get("/api/videos/poster", params=q)
        _drain(worker)
        r = c.get("/api/videos/poster", params=q)
        assert r.status_code == 200
        assert r.headers["cache-control"] == "private, max-age=31536000, immutable"
        assert r.headers["etag"] == f'"{row["v"]}"'
        again = c.get("/api/videos/poster", params=q, headers={"If-None-Match": r.headers["etag"]})
        assert again.status_code == 304 and again.content == b""
        other = c.get("/api/videos/poster", params=q, headers={"If-None-Match": '"nope"'})
        assert other.status_code == 200


@requires_db
def test_a_saved_poster_the_walk_knows_needs_no_stat(registry, roots, poster_dir, monkeypatch, worker):
    """Once the walk has the row (path, size, mtime), a saved poster is
    served from it: no safe_join, no is_file, no stat of the video."""
    _mkvideo(roots["movies"], "clip.mp4")

    async def _fake_extract(src, dest):
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"jpegdata")
        return "ok"

    monkeypatch.setattr(videos_api, "_extract_poster", _fake_extract)
    with _client() as c:
        row = c.get("/api/videos/list").json()["videos"][0]
        c.get("/api/videos/poster", params={"library_id": "core:documents", "path": "clip.mp4"})
        _drain(worker)

        def _boom(*a, **k):
            raise AssertionError("touched the library for a saved poster")

        monkeypatch.setattr(videos_api, "_resolve_video", _boom)
        monkeypatch.setattr(videos_api, "safe_join", _boom)
        r = c.get("/api/videos/poster",
                  params={"library_id": "core:documents", "path": "./clip.mp4", "v": row["v"]})
    assert r.status_code == 200 and r.content == b"jpegdata"


@requires_db
def test_poster_cache_is_shared_by_every_spelling_of_a_path(registry, roots, poster_dir, monkeypatch, worker):
    _mkvideo(roots["movies"], "sub/clip.mp4")
    calls = []

    async def _fake_extract(src, dest):
        calls.append(src)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"jpegdata")
        return "ok"

    monkeypatch.setattr(videos_api, "_extract_poster", _fake_extract)
    spellings = ("sub/clip.mp4", "./sub/clip.mp4", "sub/./clip.mp4", "sub//clip.mp4", "/sub/clip.mp4")
    with _client() as c:
        for spelling in spellings:
            r = c.get("/api/videos/poster", params={"library_id": "core:documents", "path": spelling})
            assert r.status_code == 204, (spelling, r.status_code)
        assert len(worker.pending_keys()) == 1, "one job for every spelling"
        _drain(worker)
        for spelling in spellings:
            r = c.get("/api/videos/poster", params={"library_id": "core:documents", "path": spelling})
            assert r.status_code == 200, (spelling, r.status_code)
    assert len(calls) == 1
    # (The app's start leaves the one-time "old marks cleared" dot file.)
    assert len([p for p in poster_dir.iterdir() if not p.name.startswith(".")]) == 1


async def test_poster_extraction_runs_through_the_capped_runner(tmp_path, monkeypatch):
    """One ffmpeg open per poster (no ffprobe), through the capped runner;
    a timeout is a retry, not a failure."""
    from domovoi.chat_video import media

    seen = []

    async def _run(argv, **kw):
        seen.append((argv[0], argv[argv.index("-ss") + 1], kw))
        raise asyncio.TimeoutError()

    monkeypatch.setattr(media, "run_low", _run)
    dest = tmp_path / "p.jpg"
    assert await videos_api._extract_poster(tmp_path / "v.mp4", dest) == "retry"
    assert [(a, ss) for a, ss, _ in seen] == [("ffmpeg", "10.00")]
    assert all(kw["timeout"] == videos_api._FFMPEG_TIMEOUT_SEC and kw["max_output"] for *_, kw in seen)
    assert not dest.exists() and not list(tmp_path.glob("*.part.jpg"))


async def test_poster_extraction_falls_back_to_the_first_frame_then_fails_definitely(tmp_path, monkeypatch):
    from domovoi.chat_video import media

    seeks = []

    async def _run(argv, **kw):
        seeks.append(argv[argv.index("-ss") + 1])
        if argv[argv.index("-ss") + 1] == "0.00":
            Path(argv[-1]).write_bytes(b"frame")
        return 0, b"", b""

    monkeypatch.setattr(media, "run_low", _run)
    dest = tmp_path / "p.jpg"
    # A video shorter than the seek: ffmpeg exits 0 with no frame, then 0 s works.
    assert await videos_api._extract_poster(tmp_path / "short.mp4", dest) == "ok"
    assert seeks == ["10.00", "0.00"] and dest.read_bytes() == b"frame"

    async def _no_stream(argv, **kw):
        return 1, b"", b""

    monkeypatch.setattr(media, "run_low", _no_stream)
    assert await videos_api._extract_poster(tmp_path / "audio.mp4", tmp_path / "q.jpg") == "failed"


# ─── Positions ──────────────────────────────────────────────────────────────
@requires_db
def test_position_roundtrip_upsert_and_clear(registry, roots):
    _mkvideo(roots["movies"], "clip.mp4")
    key = {"library_id": "core:documents", "path": "clip.mp4", "device_id": "dev-1"}
    with _client() as c:
        empty = c.get("/api/videos/position", params=key)
        assert empty.json() == {"position_sec": 0, "duration_sec": None}

        r1 = c.post("/api/videos/position",
                    json={**key, "position_sec": 90, "duration_sec": 600, "title": "Clip"})
        assert r1.json() == {"saved": True}
        r2 = c.post("/api/videos/position", json={**key, "position_sec": 120})
        assert r2.json() == {"saved": True}

        got = c.get("/api/videos/position", params=key).json()
        # Upsert kept the earlier duration (COALESCE) and took the new position.
        assert got == {"position_sec": 120, "duration_sec": 600}

        # A different device is a separate row.
        other = c.get("/api/videos/position", params={**key, "device_id": "dev-2"}).json()
        assert other["position_sec"] == 0

        cleared = c.request("DELETE", "/api/videos/position", json=key)
        assert cleared.json() == {"cleared": True}
        assert c.get("/api/videos/position", params=key).json()["position_sec"] == 0


@requires_db
def test_recent_lists_existing_files_only(registry, roots):
    _mkvideo(roots["movies"], "keep.mp4")
    _mkvideo(roots["movies"], "gone.mp4")
    base = {"device_id": "dev-r"}
    with _client() as c:
        c.post("/api/videos/position",
               json={"library_id": "core:documents", "path": "keep.mp4",
                     **base, "position_sec": 10, "duration_sec": 100, "title": "Keep"})
        c.post("/api/videos/position",
               json={"library_id": "core:documents", "path": "gone.mp4",
                     **base, "position_sec": 20})
        c.post("/api/videos/position",
               json={"library_id": "removable:F", "path": "lost.mp4",
                     **base, "position_sec": 30})
        (roots["movies"] / "gone.mp4").unlink()

        r = c.get("/api/videos/recent", params=base)
    assert r.status_code == 200
    rows = r.json()["recent"]
    # gone.mp4 (file deleted) and removable:F (library absent) are skipped.
    assert [row["rel"] for row in rows] == ["keep.mp4"]
    row = rows[0]
    assert row["title"] == "Keep"
    assert row["position_sec"] == 10
    assert row["duration_sec"] == 100
    assert row["library_label"] == "Documents"
