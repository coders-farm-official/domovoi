"""Library cover art — ``GET /api/music/library/{track_id}/cover``.

Owner decision 2026-10-02: the cover comes from the file itself — the
picture built into it, else an image in its album folder (cover / folder /
front / album, any case, jpg / jpeg / png / webp) — read on request. No
online lookup, no extraction job, no table, no stored copies.

DB-FREE by construction: the one query the route makes (track id → file
path) is answered by a fake ``session_scope``, and the REAL web app is
driven over ASGI, middleware and all, so nothing here can hide behind
``requires_db``. The media are generated: silent MPEG frames under an ID3
tag, a bare FLAC STREAMINFO, a minimal MP4 box tree — the tests' own
writer (``domovoi/tests/media_writer.py``) puts the pictures in, exactly
as a tagger would.
"""

from __future__ import annotations

import asyncio
import base64
import os
import struct
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from domovoi.config import settings
from domovoi.tests import media_writer as mw
from domovoi.tests.auth_testkit import install_fake_db, web_app
from domovoi.tests.media_writer import bare_flac, bare_m4a, bare_ogg, silent_mp3  # noqa: F401 — shared with the lyrics tests
from web.backend.api import music as music_api

JPEG = b"\xff\xd8\xff\xe0" + b"\x00\x10JFIF\x00" + b"j" * 200
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + b"p" * 200
WEBP = b"RIFF" + struct.pack("<I", 200) + b"WEBPVP8 " + b"w" * 192
BACK_JPEG = b"\xff\xd8\xff\xe1" + b"back cover" + b"b" * 100

# The Beelink's library really does name files like this (a full-width
# colon and a double space) — the route must not care.
ODD_NAME = "B-Boy Bouillabaisse：  A Year And A Day [3tGbSk9Oi3I].mp3"


# ── generated media ──────────────────────────────────────────────────

def tagged_ogg(path: Path, kind: str, comments: dict[str, list[str]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(mw.ogg_file(kind, comments))
    return path


def tagged_mp3(path: Path, pictures: list[tuple[int, str, bytes]]) -> Path:
    frames = [mw.APIC(encoding=3, mime=mime, type=ptype, desc=f"pic{i}", data=data)
              for i, (ptype, mime, data) in enumerate(pictures)]
    return mw.write_mp3(path, frames)


def tagged_m4a(path: Path, data: bytes, png: bool) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(mw.m4a_file([mw.mp4_cover(data, png=png)]))
    return path


def tagged_flac(path: Path, data: bytes, mime: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(mw.flac_file(pictures=[(3, mime, data)]))
    return path


# ── the harness: a real web app, a fake library table ──────────────

class _Row:
    def __init__(self, row):
        self._row = row

    def first(self):
        return self._row


class Library:
    """MUSIC_DIR in tmp plus the ``library_tracks`` rows the route reads."""

    def __init__(self, root: Path):
        self.root = root
        self.rows: dict[int, str] = {}

    def add(self, path: Path | str) -> int:
        track_id = len(self.rows) + 1
        self.rows[track_id] = str(path)
        return track_id


@pytest.fixture
def library(tmp_path, monkeypatch) -> Library:
    music = tmp_path / "Music"
    music.mkdir()
    monkeypatch.setattr(settings, "music_dir", str(music))
    lib = Library(music)

    class _Session:
        async def execute(self, clause, params=None):
            sql = " ".join(str(clause).split())
            assert sql == "SELECT file_path FROM library_tracks WHERE id = :id", sql
            path = lib.rows.get(params["id"])
            return _Row((path,) if path is not None else None)

    @asynccontextmanager
    async def scope():
        yield _Session()

    monkeypatch.setattr(music_api, "session_scope", scope)
    # A CLAIMED install with a household token: the cover must still answer
    # a caller holding neither (an <img> tag, the phone's lock screen).
    install_fake_db(monkeypatch, admin=True, sessions={"admin-token"}, device_token="device-token")
    return lib


def get(track_id: int, headers: dict | None = None):
    async def go():
        async with AsyncClient(transport=ASGITransport(app=web_app), base_url="http://test") as c:
            return await c.get(f"/api/music/library/{track_id}/cover", headers=headers or {})
    return asyncio.run(go())


def files_under(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


# ── embedded pictures ────────────────────────────────────────────────

def test_mp3_serves_its_front_cover_over_an_earlier_picture(library):
    mp3 = tagged_mp3(library.root / "Beastie Boys - Greatest Hits" / ODD_NAME,
                     [(0, "image/png", PNG), (4, "image/jpeg", BACK_JPEG), (3, "image/jpeg", JPEG)])
    r = get(library.add(mp3))
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/jpeg"
    assert r.content == JPEG


@pytest.mark.parametrize("order", ["other-first", "back-first"])
def test_without_a_front_cover_an_other_picture_beats_a_back_cover(library, order):
    pics = [(0, "image/png", PNG), (4, "image/jpeg", BACK_JPEG)]
    mp3 = tagged_mp3(library.root / "a" / "t.mp3", pics if order == "other-first" else pics[::-1])
    r = get(library.add(mp3))
    assert (r.status_code, r.headers["content-type"], r.content) == (200, "image/png", PNG)


def test_a_back_cover_alone_still_counts(library):
    mp3 = tagged_mp3(library.root / "a" / "t.mp3", [(4, "image/jpeg", BACK_JPEG)])
    assert get(library.add(mp3)).content == BACK_JPEG


def test_content_type_comes_from_the_bytes_not_the_tag(library):
    # Taggers write "image/jpg", "JPG" or nothing at all.
    mp3 = tagged_mp3(library.root / "a" / "t.mp3", [(3, "", PNG)])
    r = get(library.add(mp3))
    assert (r.status_code, r.headers["content-type"], r.content) == (200, "image/png", PNG)


@pytest.mark.parametrize("png", [True, False], ids=["png", "jpeg"])
def test_m4a_covr(library, png):
    data = PNG if png else JPEG
    m4a = tagged_m4a(library.root / "Album" / "01 Track.m4a", data, png=png)
    r = get(library.add(m4a))
    assert r.status_code == 200
    assert r.headers["content-type"] == ("image/png" if png else "image/jpeg")
    assert r.content == data


def test_flac_picture_block(library):
    flac = tagged_flac(library.root / "Album" / "01.flac", WEBP, "image/webp")
    r = get(library.add(flac))
    assert (r.status_code, r.headers["content-type"], r.content) == (200, "image/webp", WEBP)


@pytest.mark.parametrize("kind", ["opus", "vorbis"])
def test_ogg_metadata_block_picture(library, kind):
    """Ogg Opus / Vorbis carry the cover as a base64 FLAC picture block in
    METADATA_BLOCK_PICTURE (the live library has .ogg files)."""
    back = mw.flac_picture(4, "image/jpeg", BACK_JPEG)
    front = mw.flac_picture(3, "image/png", PNG)
    blocks = [base64.b64encode(p).decode("ascii") for p in (back, front)]
    path = tagged_ogg(library.root / "Ogg" / f"01.{'opus' if kind == 'opus' else 'ogg'}", kind,
                      {"metadata_block_picture": blocks})
    r = get(library.add(path))
    assert (r.status_code, r.headers["content-type"], r.content) == (200, "image/png", PNG)


def test_ogg_legacy_coverart_field(library):
    """The older bare-base64 COVERART comment, still written by some taggers;
    an unreadable METADATA_BLOCK_PICTURE beside it is skipped, not fatal."""
    path = tagged_ogg(library.root / "Ogg" / "02.ogg", "vorbis",
                      {"metadata_block_picture": ["!!not base64!!"], "coverart": [base64.b64encode(JPEG).decode()]})
    r = get(library.add(path))
    assert (r.status_code, r.headers["content-type"], r.content) == (200, "image/jpeg", JPEG)


def test_embedded_art_wins_over_the_folder_image(library):
    mp3 = tagged_mp3(library.root / "Album" / "t.mp3", [(3, "image/jpeg", JPEG)])
    (mp3.parent / "cover.png").write_bytes(PNG)
    assert get(library.add(mp3)).content == JPEG


def test_wma_picture_unpacks():
    """``WM/Picture``: type byte, uint32 LE length, UTF-16LE MIME and
    description (NUL-terminated), then the image."""
    raw = (bytes([3]) + len(JPEG).to_bytes(4, "little")
           + "image/jpeg".encode("utf-16-le") + b"\x00\x00"
           + "Front".encode("utf-16-le") + b"\x00\x00" + JPEG)
    assert music_api._asf_picture(raw) == (3, JPEG)
    assert music_api._asf_picture(raw[:-1]) is None      # truncated image
    assert music_api._asf_picture(b"\x03") is None


# ── the album-folder fallback ────────────────────────────────────────

def test_folder_image_when_the_file_has_none(library):
    album = library.root / "Beastie Boys - Greatest Hits"
    album.mkdir()
    (album / ODD_NAME).write_bytes(silent_mp3())
    (album / "Cover.JPG").write_bytes(JPEG)          # any case
    (album / "folder.png").write_bytes(PNG)          # lower preference
    (album / "back.jpg").write_bytes(BACK_JPEG)      # not a cover name
    r = get(library.add(album / ODD_NAME))
    assert (r.status_code, r.headers["content-type"], r.content) == (200, "image/jpeg", JPEG)
    assert r.headers["content-length"] == str(len(JPEG))


@pytest.mark.parametrize(
    ("names", "expected"),
    [
        (["album.webp", "front.png", "folder.jpeg"], "folder.jpeg"),
        (["FRONT.PNG", "Album.jpg"], "FRONT.PNG"),
        (["album.webp"], "album.webp"),
        (["cover.png", "cover.jpeg", "cover.jpg"], "cover.jpg"),
    ],
)
def test_folder_name_preference(library, names, expected):
    album = library.root / "Album"
    album.mkdir()
    (album / "t.mp3").write_bytes(silent_mp3())
    bodies = {}
    for i, name in enumerate(names):
        body = (WEBP if name.lower().endswith(".webp") else PNG if name.lower().endswith(".png") else JPEG) + bytes([i])
        (album / name).write_bytes(body)
        bodies[name] = body
    r = get(library.add(album / "t.mp3"))
    assert r.status_code == 200 and r.content == bodies[expected]


def test_only_the_tracks_own_folder_counts(library):
    (library.root / "cover.jpg").write_bytes(JPEG)           # the parent's
    album = library.root / "Album" / "Disc 1"
    album.mkdir(parents=True)
    (album / "t.mp3").write_bytes(silent_mp3())
    assert get(library.add(album / "t.mp3")).status_code == 404


def test_a_folder_image_that_is_not_an_image_is_skipped(library):
    album = library.root / "Album"
    album.mkdir()
    (album / "t.mp3").write_bytes(silent_mp3())
    (album / "cover.jpg").write_bytes(b"<html><script>alert(1)</script></html>")
    (album / "folder.jpg").write_bytes(JPEG)
    r = get(library.add(album / "t.mp3"))
    assert (r.status_code, r.content) == (200, JPEG)


def test_a_folder_image_that_is_not_a_regular_file_is_never_opened(library, monkeypatch):
    """A cover.jpg that is a FIFO (or a device) would block the worker
    thread on open() forever; only regular files are read. Faked so it runs
    where mkfifo doesn't exist."""
    album = library.root / "Album"
    album.mkdir()
    (album / "t.mp3").write_bytes(silent_mp3())
    (album / "cover.jpg").write_bytes(JPEG)              # stands in for the FIFO
    (album / "folder.png").write_bytes(PNG)
    real_stat, real_open = Path.stat, Path.open

    def stat(self, *a, **kw):
        st = real_stat(self, *a, **kw)
        if self.name == "cover.jpg":
            return os.stat_result((0o010644, *tuple(st)[1:6], 4096, *tuple(st)[7:10]))
        return st

    def open_(self, *a, **kw):
        assert self.name != "cover.jpg", "opened a FIFO"
        return real_open(self, *a, **kw)

    monkeypatch.setattr(Path, "stat", stat)
    monkeypatch.setattr(Path, "open", open_)
    found = music_api._folder_image(album / "t.mp3", library.root.resolve())
    assert found is not None and found[0].name == "folder.png"


# ── no art ───────────────────────────────────────────────────────────

def test_no_art_is_a_quiet_cacheable_404_and_nothing_is_stored(library, tmp_path):
    album = library.root / "No Art"
    album.mkdir()
    (album / "t.mp3").write_bytes(silent_mp3())
    (album / "notes.txt").write_text("liner notes")
    before = files_under(tmp_path)
    r = get(library.add(album / "t.mp3"))
    assert r.status_code == 404
    assert "etag" not in r.headers
    assert r.headers["cache-control"] == "private, max-age=300"
    assert files_under(tmp_path) == before      # no sentinel, no copy, anywhere


def test_svg_or_unknown_picture_bytes_are_never_served(library):
    svg = b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>"
    mp3 = tagged_mp3(library.root / "a" / "t.mp3", [(3, "image/svg+xml", svg), (0, "image/jpeg", b"not really")])
    assert get(library.add(mp3)).status_code == 404


def test_unknown_track_and_missing_file_are_404(library):
    assert get(4242).status_code == 404
    assert get(library.add(library.root / "gone.mp3")).status_code == 404


# ── the size cap ─────────────────────────────────────────────────────

def test_oversized_embedded_picture_falls_back_to_the_folder(library, monkeypatch):
    monkeypatch.setattr(music_api, "COVER_MAX_BYTES", 1024)
    big = JPEG + b"x" * 2048
    mp3 = tagged_mp3(library.root / "Album" / "t.mp3", [(3, "image/jpeg", big)])
    tid = library.add(mp3)
    assert get(tid).status_code == 404                     # nothing small enough
    (mp3.parent / "cover.png").write_bytes(PNG)
    r = get(tid)
    assert (r.status_code, r.content) == (200, PNG)


def test_oversized_front_cover_yields_to_a_smaller_picture(library, monkeypatch):
    monkeypatch.setattr(music_api, "COVER_MAX_BYTES", 1024)
    mp3 = tagged_mp3(library.root / "a" / "t.mp3",
                     [(3, "image/jpeg", JPEG + b"x" * 2048), (0, "image/png", PNG)])
    assert get(library.add(mp3)).content == PNG


def test_oversized_folder_image_is_ignored(library, monkeypatch):
    monkeypatch.setattr(music_api, "COVER_MAX_BYTES", 1024)
    album = library.root / "Album"
    album.mkdir()
    (album / "t.mp3").write_bytes(silent_mp3())
    (album / "cover.jpg").write_bytes(JPEG + b"x" * 2048)
    tid = library.add(album / "t.mp3")
    assert get(tid).status_code == 404
    (album / "front.png").write_bytes(PNG)                 # a smaller one further down the list
    assert get(tid).content == PNG


def test_the_default_cap_is_eight_mib():
    assert music_api.COVER_MAX_BYTES == 8 * 1024 * 1024


# ── containment ──────────────────────────────────────────────────────

def test_a_row_outside_music_dir_is_refused(library, tmp_path):
    secret = tagged_mp3(tmp_path / "elsewhere" / "secret.mp3", [(3, "image/jpeg", JPEG)])
    for path in (secret, library.root / ".." / "elsewhere" / "secret.mp3"):
        r = get(library.add(path))
        assert r.status_code == 400, path
        assert JPEG not in r.content


def test_a_folder_image_symlinked_out_of_the_library_is_not_followed(library, tmp_path):
    outside = tmp_path / "private.jpg"
    outside.write_bytes(JPEG)
    album = library.root / "Album"
    album.mkdir()
    (album / "t.mp3").write_bytes(silent_mp3())
    try:
        os.symlink(outside, album / "cover.jpg")
    except (OSError, NotImplementedError) as e:  # Windows without symlink rights
        pytest.skip(f"cannot create a symlink here: {e}")
    r = get(library.add(album / "t.mp3"))
    assert r.status_code == 404 and JPEG not in r.content


def test_folder_image_containment_on_any_platform(library, tmp_path, monkeypatch):
    """The same guard without needing symlink rights: a cover.jpg that
    RESOLVES outside MUSIC_DIR (what a symlink does) is passed over for the
    next candidate, never read."""
    outside = tmp_path / "private.jpg"
    outside.write_bytes(JPEG)
    album = library.root / "Album"
    album.mkdir()
    (album / "t.mp3").write_bytes(silent_mp3())
    (album / "cover.jpg").write_bytes(b"stand-in for a link")
    (album / "folder.png").write_bytes(PNG)
    real_resolve = Path.resolve

    def resolve(self, strict=False):
        if self.name == "cover.jpg":
            return real_resolve(outside, strict=strict)
        return real_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", resolve)
    root = real_resolve(library.root)
    found = music_api._folder_image(album / "t.mp3", root)
    assert found is not None and found[0].name == "folder.png"
    (album / "folder.png").unlink()
    assert music_api._folder_image(album / "t.mp3", root) is None


# ── caching: strong ETag, Cache-Control, 304 ─────────────────────────

def _album_with_folder_art(library) -> tuple[int, Path]:
    album = library.root / "Album"
    album.mkdir()
    (album / "t.mp3").write_bytes(silent_mp3())
    (album / "cover.jpg").write_bytes(JPEG)
    return library.add(album / "t.mp3"), album


def test_strong_etag_and_cache_control(library):
    tid, _ = _album_with_folder_art(library)
    r = get(tid)
    etag = r.headers["etag"]
    assert etag.startswith('"') and etag.endswith('"') and not etag.startswith("W/")
    assert r.headers["cache-control"] == "private, max-age=86400"
    assert get(tid).headers["etag"] == etag                # stable while nothing changes


@pytest.mark.parametrize("form", ["{e}", "W/{e}", '"other", {e}', "*"])
def test_if_none_match_is_a_304_with_no_body(library, form):
    tid, _ = _album_with_folder_art(library)
    etag = get(tid).headers["etag"]
    r = get(tid, {"If-None-Match": form.format(e=etag)})
    assert r.status_code == 304
    assert r.content == b""
    assert r.headers["etag"] == etag
    assert r.headers["cache-control"] == "private, max-age=86400"


def test_a_stale_etag_gets_the_picture(library):
    tid, _ = _album_with_folder_art(library)
    r = get(tid, {"If-None-Match": '"not-it"'})
    assert (r.status_code, r.content) == (200, JPEG)


def test_the_etag_follows_the_audio_file_and_the_folder_image(library):
    tid, album = _album_with_folder_art(library)
    first = get(tid).headers["etag"]

    audio = album / "t.mp3"
    st = audio.stat()
    os.utime(audio, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))   # re-tagged
    second = get(tid).headers["etag"]
    assert second != first
    assert get(tid, {"If-None-Match": first}).status_code == 200

    (album / "cover.jpg").write_bytes(JPEG + b"new art")                   # cover swapped
    r = get(tid, {"If-None-Match": second})
    assert r.status_code == 200 and r.content == JPEG + b"new art"
    assert r.headers["etag"] not in (first, second)


def test_a_matching_etag_is_answered_before_any_tag_is_read(library, monkeypatch):
    tid, _ = _album_with_folder_art(library)
    etag = get(tid).headers["etag"]

    def boom(path):
        raise AssertionError("parsed tags for a 304")

    monkeypatch.setattr(music_api, "_read_embedded_cover", boom)
    assert get(tid, {"If-None-Match": etag}).status_code == 304


# ── off the event loop ───────────────────────────────────────────────

def test_the_tag_read_and_the_folder_scan_run_off_the_event_loop(library, monkeypatch):
    tid, _ = _album_with_folder_art(library)
    seen: dict[str, int] = {}
    real_probe, real_read = music_api._probe_cover, music_api._read_embedded_cover

    def probe(*a):
        seen["probe"] = threading.get_ident()
        return real_probe(*a)

    def read(*a):
        seen["read"] = threading.get_ident()
        return real_read(*a)

    monkeypatch.setattr(music_api, "_probe_cover", probe)
    monkeypatch.setattr(music_api, "_read_embedded_cover", read)

    async def go():
        seen["loop"] = threading.get_ident()
        async with AsyncClient(transport=ASGITransport(app=web_app), base_url="http://test") as c:
            return await c.get(f"/api/music/library/{tid}/cover")

    assert asyncio.run(go()).status_code == 200
    assert seen["probe"] != seen["loop"] and seen["read"] != seen["loop"]


# ── read once per file version, two at a time (delta review S2) ──────

@pytest.fixture
def fresh_memo(monkeypatch):
    monkeypatch.setattr(music_api, "_cover_memo", music_api.OrderedDict())
    monkeypatch.setattr(music_api, "_cover_memo_bytes", 0)
    monkeypatch.setattr(music_api, "_cover_inflight", {})


def _url(tid: int) -> str:
    return f"/api/music/library/{tid}/cover"


def test_a_file_many_ask_for_at_once_is_read_once(library, monkeypatch, fresh_memo):
    """The route is open: forty requests for one big file had parsed it
    forty times, on forty threads. Now one read answers all of them, and
    the answer is kept for the file's version."""
    mp3 = tagged_mp3(library.root / "a" / "t.mp3", [(3, "image/jpeg", JPEG)])
    tid = library.add(mp3)
    calls: list[str] = []
    gate = threading.Event()
    real = music_api._read_embedded_cover

    def read(path):
        calls.append(threading.current_thread().name)
        gate.wait(10)
        return real(path)

    monkeypatch.setattr(music_api, "_read_embedded_cover", read)

    async def go():
        async with AsyncClient(transport=ASGITransport(app=web_app), base_url="http://test") as c:
            tasks = [asyncio.create_task(c.get(_url(tid))) for _ in range(20)]
            await asyncio.sleep(0.3)
            gate.set()
            return await asyncio.gather(*tasks)

    answers = asyncio.run(go())
    assert [(r.status_code, r.content) for r in answers] == [(200, JPEG)] * 20
    assert len(calls) == 1 and calls[0].startswith("domovoi-tags"), calls
    assert get(tid).content == JPEG and len(calls) == 1          # from memory now

    st = mp3.stat()
    os.utime(mp3, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))   # re-tagged
    assert get(tid).status_code == 200 and len(calls) == 2


def test_a_file_without_a_picture_is_remembered_too(library, monkeypatch, fresh_memo):
    mp3 = mw.write_mp3(library.root / "b" / "t.mp3", [mw.text_frame("TIT2", "No Art")])
    tid = library.add(mp3)
    calls: list[Path] = []
    real = music_api._read_embedded_cover
    monkeypatch.setattr(music_api, "_read_embedded_cover", lambda p: calls.append(p) or real(p))
    assert get(tid).status_code == 404
    assert get(tid).status_code == 404
    assert len(calls) == 1


def test_different_files_are_read_two_at_a_time(library, monkeypatch, fresh_memo):
    tids = [library.add(tagged_mp3(library.root / f"d{i}" / "t.mp3", [(3, "image/jpeg", JPEG)]))
            for i in range(8)]
    running = {"now": 0, "most": 0}
    lock = threading.Lock()
    real = music_api._read_embedded_cover

    def read(path):
        with lock:
            running["now"] += 1
            running["most"] = max(running["most"], running["now"])
        time.sleep(0.1)
        with lock:
            running["now"] -= 1
        return real(path)

    monkeypatch.setattr(music_api, "_read_embedded_cover", read)

    async def go():
        async with AsyncClient(transport=ASGITransport(app=web_app), base_url="http://test") as c:
            return await asyncio.gather(*(c.get(_url(t)) for t in tids))

    assert all(r.status_code == 200 for r in asyncio.run(go()))
    assert running["most"] <= 2


def test_a_read_that_fails_at_once_never_deadlocks(monkeypatch, fresh_memo, tmp_path):
    """The delta re-check's deadlock: a read the pool finished before the
    completion callback was registered ran that callback at once, under
    the lock it takes, on the event loop. Three hundred reads that raise at
    once, each with a fresh key, all come back."""
    def boom(path):
        raise ValueError("at once")

    monkeypatch.setattr(music_api, "_read_embedded_cover", boom)

    async def go():
        for i in range(300):
            with pytest.raises(ValueError):
                await music_api._embedded_cover(tmp_path / "t.mp3", f'"r{i}"')

    t = threading.Thread(target=lambda: asyncio.run(go()), daemon=True)
    t.start()
    t.join(30)
    assert not t.is_alive(), "the event loop deadlocked"
    assert music_api._cover_inflight == {}


def test_a_waiter_that_goes_away_does_not_cancel_the_shared_read(monkeypatch, fresh_memo, tmp_path):
    """Both tags threads busy, two requests share one queued read, one of
    them is cancelled: the other still gets the picture."""
    from domovoi import executors

    mp3 = tagged_mp3(tmp_path / "a" / "t.mp3", [(3, "image/jpeg", JPEG)])
    pool = executors.pool("tags")
    gate = threading.Event()
    blockers = [pool.submit(gate.wait, 10) for _ in range(executors.POOL_SIZES["tags"])]

    async def go():
        a = asyncio.create_task(music_api._embedded_cover(mp3, '"v5"'))
        b = asyncio.create_task(music_api._embedded_cover(mp3, '"v5"'))
        await asyncio.sleep(0.05)
        a.cancel()
        await asyncio.sleep(0.05)
        gate.set()
        return await asyncio.gather(a, b, return_exceptions=True)

    try:
        got_a, got_b = asyncio.run(go())
    finally:
        gate.set()
        for x in blockers:
            x.result()
    assert isinstance(got_a, asyncio.CancelledError)
    assert got_b == (JPEG, "image/jpeg")


def test_the_memory_of_covers_is_bounded(monkeypatch, fresh_memo):
    monkeypatch.setattr(music_api, "_COVER_MEMO_MAX_BYTES", 1000)
    for i in range(3):
        music_api._cover_memo_put(("p", i), (b"x" * 400, "image/jpeg"))
    assert list(music_api._cover_memo) == [("p", 1), ("p", 2)]
    assert music_api._cover_memo_bytes == 800
    music_api._cover_memo_put(("big",), (b"x" * 1001, "image/jpeg"))   # never kept
    assert ("big",) not in music_api._cover_memo
    assert music_api._cover_memo_get(("p", 1)) == (True, (b"x" * 400, "image/jpeg"))


# ── the tier ─────────────────────────────────────────────────────────

def _route(path: str):
    from domovoi.tests.route_walk import iter_route_contexts

    return next(r for r in iter_route_contexts(web_app.routes)
                if getattr(r, "path", None) == path and "GET" in (getattr(r, "methods", None) or ()))


def test_same_tier_as_the_library_listing():
    """Open, exactly like ``GET /api/music/library`` (and ``/audio``): the
    dashboard's <img> tags and the phone's media session fetch the picture
    by URL and can't attach a credential."""
    listing = _route("/api/music/library")
    cover = _route("/api/music/library/{track_id}/cover")
    # require_room_id_path only validates a {room_id} path value (the
    # music router carries it); it grants nothing, so it is not a tier.
    deps = lambda r: sorted(  # noqa: E731
        d.call.__name__ for d in r.dependant.dependencies
        if d.call.__name__ != "require_room_id_path"
    )
    assert deps(cover) == deps(listing) == []


def test_a_claimed_install_serves_it_without_credentials(library):
    mp3 = tagged_mp3(library.root / "a" / "t.mp3", [(3, "image/jpeg", JPEG)])
    assert get(library.add(mp3)).status_code == 200      # no token, no cookie, no bearer


# ── sized covers (?size=, 2026-11-22) ────────────────────────────────
#
# A list draws a cover at about 50 points, and a file's picture is often a
# 1-2 MB scan: a page of 50 rows fetched tens of megabytes. ``size`` answers
# a WebP no bigger than the bucket's edge, made once per cover version.

def _real_jpeg(edge: int = 1200) -> bytes:
    """A decodable JPEG, big enough that shrinking it means something."""
    import io as _io

    from PIL import Image

    out = _io.BytesIO()
    Image.new("RGB", (edge, edge // 2), (180, 90, 30)).save(out, "JPEG", quality=90)
    return out.getvalue()


@pytest.fixture
def thumbs(tmp_path, monkeypatch) -> Path:
    where = tmp_path / "image_thumbs"
    monkeypatch.setattr(settings, "image_thumbs_dir", str(where))
    return where


def _sized(tid: int, size: str, headers: dict | None = None):
    async def go():
        async with AsyncClient(transport=ASGITransport(app=web_app), base_url="http://test") as c:
            return await c.get(f"/api/music/library/{tid}/cover?size={size}", headers=headers or {})
    return asyncio.run(go())


def _webp_edge(data: bytes) -> tuple[str, int]:
    import io as _io

    from PIL import Image

    with Image.open(_io.BytesIO(data)) as im:
        return im.format, max(im.size)


@pytest.mark.parametrize("size,edge", [("s", 160), ("m", 320), ("l", 512), ("xl", 768)])
def test_a_sized_cover_is_a_small_webp(library, thumbs, size, edge):
    big = _real_jpeg()
    mp3 = tagged_mp3(library.root / "a" / "t.mp3", [(3, "image/jpeg", big)])
    tid = library.add(mp3)
    r = _sized(tid, size)
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/webp"
    assert _webp_edge(r.content) == ("WEBP", edge)
    assert len(r.content) < len(big) / 4
    assert get(tid).content == big                        # no size: the picture as it is


def test_a_folder_image_is_sized_too(library, thumbs):
    album = library.root / "Album"
    album.mkdir()
    (album / "t.mp3").write_bytes(silent_mp3())
    (album / "cover.jpg").write_bytes(_real_jpeg())
    r = _sized(library.add(album / "t.mp3"), "s")
    assert (r.status_code, r.headers["content-type"]) == (200, "image/webp")
    assert _webp_edge(r.content) == ("WEBP", 160)


def test_a_sized_cover_is_made_once_and_has_its_own_etag(library, thumbs, monkeypatch):
    mp3 = tagged_mp3(library.root / "a" / "t.mp3", [(3, "image/jpeg", _real_jpeg())])
    tid = library.add(mp3)
    full_etag = get(tid).headers["etag"]
    first = _sized(tid, "s")
    small_etag = first.headers["etag"]
    assert small_etag != full_etag and small_etag.startswith('"') and not small_etag.startswith("W/")
    assert first.headers["cache-control"] == "private, max-age=86400"
    assert len(list((thumbs / "covers" / "s").glob("*.webp"))) == 1

    made = []
    monkeypatch.setattr(music_api, "_make_cover_thumb", lambda *a: made.append(a) or False)
    again = _sized(tid, "s")
    assert (again.content, again.headers["etag"]) == (first.content, small_etag)
    assert made == [], "a kept copy was made again"

    r = _sized(tid, "s", {"If-None-Match": small_etag})
    assert (r.status_code, r.content) == (304, b"")
    assert _sized(tid, "s", {"If-None-Match": full_etag}).status_code == 200


def test_a_new_picture_makes_a_new_sized_copy(library, thumbs):
    album = library.root / "Album"
    album.mkdir()
    (album / "t.mp3").write_bytes(silent_mp3())
    (album / "cover.jpg").write_bytes(_real_jpeg(1200))
    tid = library.add(album / "t.mp3")
    before = _sized(tid, "m")
    (album / "cover.jpg").write_bytes(_real_jpeg(600))
    os.utime(album / "cover.jpg", ns=(time.time_ns() + 10**9,) * 2)
    after = _sized(tid, "m")
    assert after.headers["etag"] != before.headers["etag"]
    assert _webp_edge(after.content) == ("WEBP", 320)
    assert len(list((thumbs / "covers" / "m").glob("*.webp"))) == 2


def test_a_picture_that_cannot_be_shrunk_is_served_as_it_is(library, thumbs):
    # JPEG here is magic bytes and filler: a content-type sniff passes it, a
    # decoder doesn't. The person still gets the picture the full route
    # serves, under that picture's own ETag, and nothing is kept.
    mp3 = tagged_mp3(library.root / "a" / "t.mp3", [(3, "image/jpeg", JPEG)])
    tid = library.add(mp3)
    r = _sized(tid, "s")
    assert (r.status_code, r.content) == (200, JPEG)
    assert r.headers["etag"] == get(tid).headers["etag"]
    assert not list(thumbs.rglob("*.webp")) and not list(thumbs.rglob("*.tmp"))


def test_an_unknown_size_is_refused_and_no_art_is_still_a_404(library, thumbs):
    mp3 = tagged_mp3(library.root / "a" / "t.mp3", [(3, "image/jpeg", _real_jpeg())])
    assert _sized(library.add(mp3), "huge").status_code == 400
    bare = library.root / "b" / "t.mp3"
    bare.parent.mkdir()
    bare.write_bytes(silent_mp3())
    assert _sized(library.add(bare), "s").status_code == 404
    assert not thumbs.exists() or not list(thumbs.rglob("*.webp"))
