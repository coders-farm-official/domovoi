"""Endpoint tests for the library-image serving API — web/backend/api/images.py.

The generation surface moved to the Image Generation plugin; core keeps
the two generic endpoints (thumb + raw) the Files tab and the plugin's
history cards use. Registry stubbed to tmp-dir libraries; thumbnails
exercise real Pillow.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import web.backend.api.images as images_api
from domovoi.tests.conftest import requires_db
from web.backend.api import media_thumbs
from web.backend.api.files_security import MediaLibrary
from web.backend.main import app


@pytest.fixture
def roots(tmp_path):
    pics = tmp_path / "pictures"
    pics.mkdir()
    return {"pictures": pics}


@pytest.fixture
def registry(roots, monkeypatch):
    libs = {
        "core:pictures": MediaLibrary(
            id="core:pictures", label="Pictures", kind="core", icon="image",
            kind_icon="folder", owner=None, root_path=roots["pictures"],
            editable=True, importable=True, doc_editing=False,
            reindex_kind=None, present=True,
        ),
    }

    async def _build():
        return list(libs.values())

    monkeypatch.setattr(images_api, "build_libraries", _build)
    return libs


@pytest.fixture
def thumbs_dir(tmp_path, monkeypatch):
    d = tmp_path / "thumbs"
    monkeypatch.setattr(images_api.core_settings, "image_thumbs_dir", str(d))
    return d


def _client():
    return TestClient(app, headers={"X-Requested-With": "domovoi-tests"})


def _png(root: Path, rel: str) -> Path:
    from PIL import Image

    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (4, 4), (200, 120, 40)).save(p)
    return p


@requires_db
def test_raw_serves_inline_and_rejects(registry, roots, thumbs_dir):
    _png(roots["pictures"], "cat.png")
    (roots["pictures"] / "notes.txt").write_text("hi", encoding="utf-8")
    with _client() as c:
        ok = c.get("/api/images/raw",
                   params={"library_id": "core:pictures", "path": "cat.png"})
        not_image = c.get("/api/images/raw",
                          params={"library_id": "core:pictures", "path": "notes.txt"})
        escape = c.get("/api/images/raw",
                       params={"library_id": "core:pictures", "path": "../x.png"})
        unknown = c.get("/api/images/raw",
                        params={"library_id": "nope", "path": "a.png"})
    assert ok.status_code == 200
    assert ok.headers["content-type"] == "image/png"
    assert "attachment" not in (ok.headers.get("content-disposition") or "")
    assert not_image.status_code == 400
    assert escape.status_code == 400
    assert unknown.status_code == 404


@pytest.fixture(autouse=True)
def worker():
    """The thumbnail worker (media_thumbs), run by hand: a miss answers 204
    at once and queues; ``asyncio.run(w.drain())`` makes what is queued."""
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
    yield w
    w.sleep, w.voice_busy, w.on_ready = saved
    w.reset()
    w.autostart = True
    w.gap_sec = media_thumbs.GAP_SEC
    media_thumbs.KNOWN.clear()


@requires_db
def test_thumb_caches_and_sentinels(registry, roots, thumbs_dir, worker):
    _png(roots["pictures"], "cat.png")
    (roots["pictures"] / "broken.png").write_bytes(b"not a png")
    ready = []

    async def _ready(event, payload):
        ready.append((event, payload))

    with _client() as c:
        # After the app's start, which wires "ready" to the state socket.
        worker.on_ready = _ready
        t0 = c.get("/api/images/thumb",
                   params={"library_id": "core:pictures", "path": "cat.png", "size": "s"})
        assert t0.status_code == 204 and t0.headers["cache-control"] == "no-store"
        b0 = c.get("/api/images/thumb",
                   params={"library_id": "core:pictures", "path": "broken.png", "size": "m"})
        assert b0.status_code == 204
        assert asyncio.run(worker.drain()) == 2
        t1 = c.get("/api/images/thumb",
                   params={"library_id": "core:pictures", "path": "cat.png", "size": "s"})
        t2 = c.get("/api/images/thumb",
                   params={"library_id": "core:pictures", "path": "cat.png", "size": "s"},
                   headers={"If-None-Match": t1.headers.get("etag", "")})
        bad = c.get("/api/images/thumb",
                    params={"library_id": "core:pictures", "path": "broken.png", "size": "m"})
        bad2 = c.get("/api/images/thumb",
                     params={"library_id": "core:pictures", "path": "broken.png", "size": "m"})
        badsize = c.get("/api/images/thumb",
                        params={"library_id": "core:pictures", "path": "cat.png", "size": "xxl"})
        assert worker.pending_keys() == [], "a definite failure is not queued again"
    assert t1.status_code == 200 and t1.headers["content-type"] == "image/webp"
    assert t1.headers["etag"].startswith('"')
    assert t2.status_code == 304
    assert bad.status_code == 204 and bad2.status_code == 204
    assert bad.headers["cache-control"] == media_thumbs.FAILED
    assert badsize.status_code == 400
    assert list((thumbs_dir / "s").glob("*.webp"))
    assert len(list((thumbs_dir / "m").glob("*.none"))) == 1
    # Only the saved one was announced, named as the tile asked for it.
    assert ready == [("media_thumbs.ready", {"data": {"items": [
        {"kind": "thumb", "library_id": "core:pictures", "path": "cat.png", "size": "s"}]}})]


def test_an_unreadable_file_retries_but_a_broken_picture_is_definite(tmp_path):
    """An OSError with an errno (a drive busy or asleep) is a retry, never a
    ``.none``; a file Pillow refuses is a definite failure."""
    from PIL import Image

    good = tmp_path / "a.png"
    Image.new("RGB", (4, 4)).save(good)
    junk = tmp_path / "b.png"
    junk.write_bytes(b"not a png")
    assert images_api._write_thumb(good, tmp_path / "out" / "a.webp", 160) == "ok"
    assert (tmp_path / "out" / "a.webp").is_file()
    assert images_api._write_thumb(junk, tmp_path / "out" / "b.webp", 160) == "failed"
    assert images_api._write_thumb(tmp_path / "gone.png", tmp_path / "out" / "c.webp", 160) == "retry"
    assert not list((tmp_path / "out").glob("*.tmp"))
