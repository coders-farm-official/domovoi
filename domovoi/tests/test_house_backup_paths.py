"""A restored house's stored file paths (domovoi/house_backup/paths.py).

The failure this guards: house A backed up, restored onto a new house B
whose media folders are elsewhere; the restored rows kept A's full paths,
B's first scan found the same files under B's Music folder and the
library listed every song twice. Now the restore points every stored path
under one of A's folders at B's folder of the same kind, before the
database is swapped in, and B's first scan finds nothing new.

The rules under test: A → B with other folders (every kind, the nested
podcasts-in-home case, no duplicates after B's music and audiobook
scans); the same house (nothing changes); an older backup with no folders
in its header (worked out from the media it carries, or left alone and
said); a path under no folder (left alone and listed); a taken path (left
alone); and that every path-like column in the schema is either rewritten
or known not to hold a full path.
"""

from __future__ import annotations

import asyncio
import json
import os

import pytest
from sqlalchemy import text

from domovoi import admin_auth
from domovoi.config import settings
from domovoi.house_backup import contents as c
from domovoi.house_backup import jobs
from domovoi.house_backup import paths as P
from domovoi.house_backup import pg as pgmod
from domovoi.tests.conftest import requires_db

# ─── the rules, no database ───────────────────────────────────────────────


def test_pairs_go_longest_first_and_skip_what_is_the_same():
    old = {"music": ["/a/Music"], "podcasts": ["/a/.domovoi/podcasts"], "home": ["/a/.domovoi"],
           "videos": ["/same/Videos"], "pictures": ["/a/Pictures"]}
    new = {"music": ["/b/Music"], "podcasts": ["/srv/media/podcasts"], "home": ["/b/.domovoi"],
           "videos": ["/same/Videos"]}
    plan = P.pairs(old, new)
    assert plan == [("/a/.domovoi/podcasts", "/srv/media/podcasts"), ("/a/.domovoi", "/b/.domovoi"),
                    ("/a/Music", "/b/Music")]
    assert P.moved("/a/.domovoi/podcasts/ep1.mp3", plan) == "/srv/media/podcasts/ep1.mp3"
    assert P.moved("/a/.domovoi/plugins/radio", plan) == "/b/.domovoi/plugins/radio"
    assert P.moved("/a/Music/Artist/x.mp3", plan) == "/b/Music/Artist/x.mp3"
    assert P.moved("/a/Music", plan) == "/b/Music"
    # A folder whose name only starts the same is another folder.
    assert P.moved("/a/Music2/x.mp3", plan) is None
    assert P.moved("/a/Pictures/x.jpg", plan) is None  # this house has no Pictures folder set


def test_roots_from_a_header_are_checked():
    doc = {"music": ["/a/Music", "/real/Music", "/third"], "home": ["/a/.domovoi"], "bogus": ["/x"],
           "videos": "not a list", "pictures": ["relative/path", "/"], "documents": [5]}
    assert P.clean_roots(doc) == {"music": ["/a/Music", "/real/Music"], "home": ["/a/.domovoi"]}
    assert P.clean_roots(None) == {} and P.clean_roots(["/a"]) == {}


def test_roots_are_worked_out_from_the_media_a_backup_carries():
    rels: dict[str, set[str]] = {}
    for rel in ("Artist/Album/01.mp3", "Artist/Album/02.mp3", "Other/x.flac"):
        P.add_rel(rels, "music", rel)
    P.add_rel(rels, "audiobooks", "Book/ch1.mp3")
    P.add_rel(rels, "home", "plugins/radio/manifest.json")
    values = ["/old/Music/Artist/Album/01.mp3", "/old/Music/Artist/Album/02.mp3", "/old/Music/Other/x.flac",
              "/old/Books/Book", "/root/.domovoi/plugins/radio", "https://example.org/art.jpg"]
    assert P.infer_roots(values, rels) == {"music": ["/old/Music"], "audiobooks": ["/old/Books"],
                                           "home": ["/root/.domovoi"]}
    assert P.infer_roots(values, {}) == {}


def test_a_backup_header_records_the_house_folders(tmp_path, monkeypatch):
    music = tmp_path / "Music"
    music.mkdir()
    monkeypatch.setattr(admin_auth, "CONFIG_DIR", tmp_path / ".domovoi")
    for _, field in c.MEDIA_KINDS:
        monkeypatch.setattr(settings, field, "")
    monkeypatch.setattr(settings, "music_dir", str(music) + os.sep)
    roots = P.house_roots()
    # As the scanners spell it: Path(setting), no trailing separator.
    assert roots["music"][0] == str(music) and roots["home"][0] == str(tmp_path / ".domovoi")
    assert set(roots) == {"music", "home"}


# ─── on the lane's database ───────────────────────────────────────────────


def _lane() -> pgmod.Pg:
    url = os.environ.get("TEST_DATABASE_URL") or os.environ.get("DATABASE_URL") or ""
    if ":6433/" not in url or "_test" not in url:
        pytest.skip("runs only against a lane on 127.0.0.1:6433")
    return pgmod.Pg(pgmod.Target.from_url(url), container="")


SONGS = [f"Artist {i % 3}/Song {i:02d}.mp3" for i in range(12)]


def _houses(tmp_path, monkeypatch):
    """House A's folders (only named: A is another PC) and house B's, which
    this process is: B's media folders hold the files the restore copied."""
    a = tmp_path / "A"
    b = tmp_path / "B"
    A = {"music": str(a / "Music"), "audiobooks": str(a / "Audiobooks"),
         "podcasts": str(a / "home" / ".domovoi" / "podcasts"), "home": str(a / "home" / ".domovoi")}
    B = {"music": b / "media" / "Music", "audiobooks": b / "media" / "Audiobooks",
         "podcasts": b / "media" / "Podcasts", "home": b / "home" / ".domovoi"}
    for d in B.values():
        d.mkdir(parents=True)
    for rel in SONGS:
        f = B["music"] / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"")
    (B["audiobooks"] / "Book.mp3").write_bytes(b"")
    (B["podcasts"] / "ep1.mp3").write_bytes(b"")
    monkeypatch.setattr(admin_auth, "CONFIG_DIR", B["home"])
    for _, field in c.MEDIA_KINDS:
        monkeypatch.setattr(settings, field, "")
    monkeypatch.setattr(settings, "music_dir", str(B["music"]))
    monkeypatch.setattr(settings, "audiobooks_dir", str(B["audiobooks"]))
    monkeypatch.setattr(settings, "podcasts_dir", str(B["podcasts"]))
    return A, B


def _j(*parts: str) -> str:
    return os.path.join(*parts)


async def _seed(s, A: dict[str, str], *, extra_track: str | None = None) -> dict[str, int]:
    """House A's rows, as A's database held them. The rewrite walks whole
    tables, so rows other tests left in the shared lane database (a
    plugin's install_dir, a track) would change the counts: start every
    rewritten table empty."""
    tables = sorted({t for t, _ in P.REWRITE_COLUMNS})
    await s.execute(text("TRUNCATE " + ", ".join(tables) + " CASCADE"))
    await s.commit()
    ids = {}
    for rel in SONGS:
        await s.execute(text("INSERT INTO library_tracks (file_path, title) VALUES (:p, :t)"),
                        {"p": _j(A["music"], *rel.split("/")), "t": rel})
    if extra_track:
        await s.execute(text("INSERT INTO library_tracks (file_path, title) VALUES (:p, 'elsewhere')"),
                        {"p": extra_track})
    first = (await s.execute(text("SELECT min(id) FROM library_tracks"))).scalar()
    await s.execute(text("INSERT INTO library_cover_art (track_id, state, cache_path) VALUES (:i, 'cached', :p)"),
                    {"i": first, "p": _j(A["home"], "cover_art", f"{first}.jpg")})
    await s.execute(text("INSERT INTO library_trash (original_path, trash_path, track) VALUES (:o, :t, '{}'::jsonb)"),
                    {"o": _j(A["music"], "Old.mp3"), "t": _j(A["music"], ".domovoi-trash", "Old.mp3")})
    ids["book"] = (await s.execute(text(
        "INSERT INTO audiobooks (title, file_path) VALUES ('Book', :p) RETURNING id"),
        {"p": _j(A["audiobooks"], "Book.mp3")})).scalar()
    sub = (await s.execute(text(
        "INSERT INTO podcast_subscriptions (feed_url, title, artwork) "
        "VALUES ('https://feeds.example.org/restore-paths', 'Show', 'https://example.org/a.jpg') RETURNING id"))).scalar()
    await s.execute(text("INSERT INTO podcast_episodes (subscription_id, guid, file_path) VALUES (:s, 'g1', :p)"),
                    {"s": sub, "p": _j(A["podcasts"], "ep1.mp3")})
    await s.execute(text(
        "INSERT INTO plugins (slug, name, version, domovoi_api, install_source, install_dir, manifest) "
        "VALUES ('restore-paths-radio', 'Radio', '1.0.0', '>=1', 'zip', :d, '{}'::jsonb)"),
        {"d": _j(A["home"], "plugins", "restore-paths-radio")})
    await s.commit()
    return ids


async def _cleanup(s) -> None:
    await s.execute(text("DELETE FROM audiobooks WHERE title = 'Book'"))
    await s.execute(text("DELETE FROM podcast_subscriptions WHERE feed_url = 'https://feeds.example.org/restore-paths'"))
    await s.execute(text("DELETE FROM plugins WHERE slug = 'restore-paths-radio'"))
    await s.execute(text("DELETE FROM library_trash"))
    await s.commit()


async def _paths(s, sql: str) -> list[str]:
    return sorted(r[0] for r in (await s.execute(text(sql))).all())


def _header(A: dict[str, str] | None) -> dict:
    return {"roots": {k: [v] for k, v in A.items()}} if A else {}


@requires_db
@pytest.mark.asyncio
async def test_a_backup_restored_on_another_house_points_every_path_at_its_folders(db_session, tmp_path, monkeypatch):
    pg = _lane()
    A, B = _houses(tmp_path, monkeypatch)
    ids = await _seed(db_session, A)
    try:
        out = await asyncio.to_thread(jobs.match_paths, pg, pg.t.db, _header(A), {})
        assert out["roots"] == "backup" and out["outside_count"] == 0
        assert out["moved"] == {"library_tracks.file_path": 12, "library_trash.original_path": 1,
                                "library_trash.trash_path": 1, "library_cover_art.cache_path": 1,
                                "audiobooks.file_path": 1, "podcast_episodes.file_path": 1,
                                "plugins.install_dir": 1}
        db_session.expire_all()
        music = str(B["music"])
        tracks = await _paths(db_session, "SELECT file_path FROM library_tracks")
        assert tracks == sorted(_j(music, *rel.split("/")) for rel in SONGS)
        assert await _paths(db_session, "SELECT trash_path FROM library_trash") == [
            _j(music, ".domovoi-trash", "Old.mp3")]
        # Podcasts lived inside A's ~/.domovoi: they go to B's Podcasts
        # folder, not B's ~/.domovoi.
        assert await _paths(db_session, "SELECT file_path FROM podcast_episodes") == [
            _j(str(B["podcasts"]), "ep1.mp3")]
        assert await _paths(db_session, "SELECT install_dir FROM plugins WHERE slug = 'restore-paths-radio'") == [
            _j(str(B["home"]), "plugins", "restore-paths-radio")]
        assert (await _paths(db_session, "SELECT cache_path FROM library_cover_art"))[0].startswith(str(B["home"]))
        # A URL in a rewritten column is no path: left alone.
        assert await _paths(db_session, "SELECT artwork FROM podcast_subscriptions "
                            "WHERE feed_url = 'https://feeds.example.org/restore-paths'") == [
            "https://example.org/a.jpg"]

        # B's first scans find every file already listed: no duplicates.
        from domovoi.workers.audiobook_indexer import index_audiobooks_dir
        from domovoi.workers.library_indexer import index_music_dir

        counts = await index_music_dir()
        assert counts["scanned"] == 12 and counts["inserted"] == 0
        await index_audiobooks_dir()
        db_session.expire_all()
        assert (await db_session.execute(text("SELECT count(*) FROM library_tracks"))).scalar() == 12
        books = (await db_session.execute(text("SELECT id, file_path FROM audiobooks WHERE title = 'Book'"))).all()
        # The same row (its listening positions hang off its id), at B's path.
        assert [(r.id, r.file_path) for r in books] == [(ids["book"], _j(str(B["audiobooks"]), "Book.mp3"))]
    finally:
        await _cleanup(db_session)


@requires_db
@pytest.mark.asyncio
async def test_restoring_onto_the_same_house_changes_no_path(db_session, tmp_path, monkeypatch):
    pg = _lane()
    _, B = _houses(tmp_path, monkeypatch)
    same = {k: str(v) for k, v in B.items()}
    await _seed(db_session, same)
    try:
        before = await _paths(db_session, "SELECT file_path FROM library_tracks")
        out = await asyncio.to_thread(jobs.match_paths, pg, pg.t.db, {"roots": P.house_roots()}, {})
        assert out["moved"] == {} and out["outside_count"] == 0
        db_session.expire_all()
        assert await _paths(db_session, "SELECT file_path FROM library_tracks") == before
        from domovoi.workers.library_indexer import index_music_dir

        assert (await index_music_dir())["inserted"] == 0
    finally:
        await _cleanup(db_session)


@requires_db
@pytest.mark.asyncio
async def test_an_old_backup_without_folders_has_them_worked_out_from_its_media(db_session, tmp_path, monkeypatch):
    pg = _lane()
    A, B = _houses(tmp_path, monkeypatch)
    await _seed(db_session, A)
    rels: dict[str, set[str]] = {}
    for rel in SONGS:
        P.add_rel(rels, "music", rel)
    P.add_rel(rels, "audiobooks", "Book.mp3")
    try:
        out = await asyncio.to_thread(jobs.match_paths, pg, pg.t.db, {}, rels)
        assert out["roots"] == "worked out"
        assert out["moved"]["library_tracks.file_path"] == 12 and out["moved"]["audiobooks.file_path"] == 1
        db_session.expire_all()
        tracks = await _paths(db_session, "SELECT file_path FROM library_tracks")
        assert all(t.startswith(str(B["music"]) + os.sep) for t in tracks)
    finally:
        await _cleanup(db_session)


@requires_db
@pytest.mark.asyncio
async def test_an_old_backup_without_folders_or_media_is_left_alone_and_said(db_session, tmp_path, monkeypatch):
    pg = _lane()
    A, _ = _houses(tmp_path, monkeypatch)
    await _seed(db_session, A)
    try:
        before = await _paths(db_session, "SELECT file_path FROM library_tracks")
        out = await asyncio.to_thread(jobs.match_paths, pg, pg.t.db, {}, {})
        assert out["roots"] == "none" and out["moved"] == {}
        assert out["outside_count"] >= 12 and len(out["outside"]) <= P.LIST_OUTSIDE
        db_session.expire_all()
        assert await _paths(db_session, "SELECT file_path FROM library_tracks") == before
    finally:
        await _cleanup(db_session)


@requires_db
@pytest.mark.asyncio
async def test_a_path_under_no_folder_is_left_alone_and_listed(db_session, tmp_path, monkeypatch):
    pg = _lane()
    A, _ = _houses(tmp_path, monkeypatch)
    elsewhere = _j(str(tmp_path / "usb-stick"), "loose.mp3")
    await _seed(db_session, A, extra_track=elsewhere)
    try:
        out = await asyncio.to_thread(jobs.match_paths, pg, pg.t.db, _header(A), {})
        assert out["moved"]["library_tracks.file_path"] == 12
        assert out["outside"] == [elsewhere] and out["outside_count"] == 1
        db_session.expire_all()
        assert elsewhere in await _paths(db_session, "SELECT file_path FROM library_tracks")
    finally:
        await _cleanup(db_session)


@requires_db
@pytest.mark.asyncio
async def test_a_path_already_taken_is_not_doubled(db_session, tmp_path, monkeypatch):
    """A's database already lists a song at B's path too (a file_path is
    unique): that row stays at A's path rather than failing the restore."""
    pg = _lane()
    A, B = _houses(tmp_path, monkeypatch)
    taken = _j(str(B["music"]), *SONGS[0].split("/"))
    await _seed(db_session, A, extra_track=taken)
    try:
        out = await asyncio.to_thread(jobs.match_paths, pg, pg.t.db, _header(A), {})
        assert out["moved"]["library_tracks.file_path"] == 11 and out["clashes"] == 1
        db_session.expire_all()
        assert (await db_session.execute(text(
            "SELECT count(*) FROM library_tracks WHERE file_path = :p"), {"p": taken})).scalar() == 1
    finally:
        await _cleanup(db_session)


@requires_db
@pytest.mark.asyncio
async def test_every_path_like_column_is_rewritten_or_known_not_to_be_a_full_path(db_session):
    """A new column that stores a full file path must join REWRITE_COLUMNS
    (or, if it holds something else, NOT_FULL_PATHS)."""
    rows = (await db_session.execute(text(
        "SELECT table_name, column_name FROM information_schema.columns "
        "WHERE table_schema = 'public' AND data_type IN ('text', 'character varying', 'jsonb', 'ARRAY') "
        "AND (column_name ~* '(path|_dir$|folder|_file$|^file|files$|_rel$|artwork|images)')"))).all()
    known = set(P.REWRITE_COLUMNS) | set(P.NOT_FULL_PATHS)
    unknown = sorted((r.table_name, r.column_name) for r in rows if (r.table_name, r.column_name) not in known)
    assert unknown == [], json.dumps(unknown)
    # And every listed column is really there.
    have = {(r.table_name, r.column_name) for r in rows}
    assert set(P.REWRITE_COLUMNS) <= have


def test_inference_ignores_a_tie():
    rels: dict[str, set[str]] = {}
    P.add_rel(rels, "music", "a.mp3")
    assert P.infer_roots(["/x/a.mp3", "/y/a.mp3"], rels) == {}
