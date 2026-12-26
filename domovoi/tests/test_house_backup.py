"""Whole-house backup and move (1.6.0, plan item 5): domovoi/house_backup/.

The rules under test: a backup is never left half-written looking valid
(cancel, a full disk, a failure all remove it); an edited, cut or
reordered archive and a wrong password are refused; a restore never
writes outside the place each part belongs, never overwrites a media file,
refuses a backup from a newer Domovoi, and brings back the same data
(round trip on the lane's Postgres through the real pg_dump/pg_restore);
the password is never logged; the routes are admin-only; "Is my house
OK?" says when the last backup was made.
"""

from __future__ import annotations

import asyncio
import errno
import io
import json
import logging
import os
import tarfile
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from domovoi import admin_auth, house_check, secret_box
from domovoi.config import settings
from domovoi.house_backup import archive, crypto, jobs
from domovoi.house_backup import contents as c
from domovoi.house_backup import pg as pgmod
from domovoi.house_backup.places import Refused, check_folder
from domovoi.tests.auth_testkit import bearer, install_fake_db
from domovoi.tests.conftest import requires_db

PW = "correct horse battery staple"
_REAL_RECORD = jobs._record


# ─── fixtures ─────────────────────────────────────────────────────────────


class FakePg:
    """The database tool, without a database: the dump is a few bytes."""

    def __init__(self, data: bytes = b"PGDMP fake dump") -> None:
        self.t = pgmod.Target("domovoi", "", "127.0.0.1", 9, "fakedb")
        self.data = data
        self.restored: bytes | None = None
        self.swapped: str | None = None
        self.dropped: list[str] = []
        self.migrations = sorted(c.local_migrations())

    def dump(self, out, cancelled=None):
        out.write_bytes(self.data)
        return len(self.data)

    def database_bytes(self):
        return len(self.data)

    def applied_migrations(self, db=None):
        return self.migrations

    def restore_into_new(self, dump, cancelled=None):
        self.restored = Path(dump).read_bytes()
        return "fakedb_restore_1"

    def swap_in(self, name):
        self.swapped = name
        return "fakedb_before_restore_1"

    def drop(self, name):
        self.dropped.append(name)


@pytest.fixture
def house(tmp_path, monkeypatch):
    """A house in tmp_path: ~/.domovoi with a secret key, a skipped model
    folder and plugin data; music and podcasts folders; a backups folder."""
    home = tmp_path / "home" / ".domovoi"
    (home / "plugins" / "data" / "radio").mkdir(parents=True)
    (home / "plugins" / "data" / "radio" / "stations.json").write_text('{"a": 1}')
    (home / "models" / "fastlane").mkdir(parents=True)
    (home / "models" / "fastlane" / "big.onnx").write_bytes(b"m" * 1000)
    (home / "logs").mkdir()
    (home / "logs" / "core.log").write_text("log")
    (home / "server-identity.json").write_text('{"k": "private"}')
    music = tmp_path / "media" / "music"
    (music / "Artist").mkdir(parents=True)
    (music / "Artist" / "song.flac").write_bytes(b"F" * 3000)
    podcasts = home / "podcasts"
    podcasts.mkdir()
    (podcasts / "ep1.mp3").write_bytes(b"P" * 500)
    dest = tmp_path / "backups"
    dest.mkdir()
    monkeypatch.setattr(admin_auth, "CONFIG_DIR", home)
    for _, field in c.MEDIA_KINDS:
        monkeypatch.setattr(settings, field, "")
    monkeypatch.setattr(settings, "music_dir", str(music))
    monkeypatch.setattr(settings, "podcasts_dir", str(podcasts))
    monkeypatch.setattr(c, "env_settings", lambda: {"wake_word_threshold": "0.6"})
    applied: list = []
    monkeypatch.setattr(c, "apply_env_settings", lambda v: applied.append(v) or sorted(v or {}))
    rows: list = []
    monkeypatch.setattr(jobs, "_record", lambda **r: rows.append(r))
    fake = FakePg()
    monkeypatch.setattr(jobs, "PG_FACTORY", lambda: fake)
    monkeypatch.setattr(jobs, "MIGRATE", lambda: None)
    monkeypatch.setattr(jobs, "RESTART", lambda: False)
    monkeypatch.setattr(jobs, "_job", None)
    # The stored-path rewrite needs a real database (test_house_backup_paths.py):
    # here it records what it was asked and answers as set in "matched".
    matched: dict = {"moved": {}, "outside": [], "outside_count": 0, "roots": "backup"}
    match_calls: list = []

    def fake_match(pg, db, header, rels):
        match_calls.append({"db": db, "header": header, "rels": {k: set(v) for k, v in rels.items()},
                            # The real-database round trip passes a real Pg, which has no such mark.
                            "swapped": getattr(pg, "swapped", None)})
        return dict(matched)

    monkeypatch.setattr(jobs, "MATCH_PATHS", fake_match)
    monkeypatch.setattr(jobs, "CARRY_HOUSE_ID", lambda pg, db: None)
    secret_box.seal("guest password", "guest_wifi.password")  # makes secret-box.key
    return {"home": home, "music": music, "podcasts": podcasts, "dest": dest, "pg": fake,
            "rows": rows, "applied": applied, "tmp": tmp_path, "matched": matched, "match_calls": match_calls}


def _wait(job: jobs.Job, timeout: float = 60.0) -> jobs.Job:
    job.thread.join(timeout)
    assert not job.thread.is_alive()
    return job


def _backup(h, *, media=True, password=None) -> Path:
    job = _wait(jobs.start_backup(str(h["dest"]), media, password))
    assert job.state == "done", job.message
    return Path(job.result["path"])


def _members(path: Path, password=None) -> dict[str, bytes]:
    out = {}

    def take(name, size, reader):
        out[name] = b"".join(iter(lambda: reader.read(), b""))
        return None

    archive.read_archive(path, password, on_member=take)
    return out


# ─── crypto ───────────────────────────────────────────────────────────────


def _seal(data: bytes, pw: str = PW) -> bytes:
    buf = io.BytesIO()
    w = crypto.EncryptingWriter(buf, pw)
    w.write(data)
    w.close()
    return buf.getvalue()


@pytest.mark.parametrize("size", [0, 1, crypto.CHUNK - 1, crypto.CHUNK, crypto.CHUNK + 1, 2 * crypto.CHUNK])
def test_sealed_stream_round_trips_at_every_chunk_edge(size):
    data = os.urandom(size)
    sealed = _seal(data)
    # The plaintext never shows through (a run of 16+ bytes: a byte or two
    # turns up in random ciphertext by chance).
    assert size < 16 or data[:64] not in sealed
    r = crypto.DecryptingReader(io.BytesIO(sealed), PW)
    got = b"".join(iter(lambda: r.read(7777), b""))
    assert got == data


def test_wrong_password_and_every_kind_of_tampering_is_refused():
    data = os.urandom(crypto.CHUNK + 5000)
    sealed = _seal(data)
    with pytest.raises(crypto.WrongPassword):
        crypto.DecryptingReader(io.BytesIO(sealed), "not it").read()
    flipped = bytearray(sealed)
    flipped[-100] ^= 1
    with pytest.raises(crypto.Damaged):
        crypto.DecryptingReader(io.BytesIO(bytes(flipped)), PW).read()
    # Cut at a chunk boundary: the first chunk opens, but nothing says "last".
    cut = sealed[:crypto.HEADER_LEN + crypto.TAG + crypto.CHUNK + crypto.TAG]
    with pytest.raises(crypto.Damaged):
        crypto.DecryptingReader(io.BytesIO(cut), PW).read()
    with pytest.raises(crypto.Damaged):
        crypto.DecryptingReader(io.BytesIO(sealed + b"extra"), PW).read()
    # The header is bound to every chunk: a changed KDF parameter fails.
    hdr = bytearray(sealed)
    hdr[len(crypto.MAGIC) + 2] = crypto.R + 1
    with pytest.raises(crypto.WrongPassword):
        crypto.DecryptingReader(io.BytesIO(bytes(hdr)), PW).read()
    # A damaged first chunk is damage, not a wrong password.
    first = bytearray(sealed)
    first[crypto.HEADER_LEN + crypto.TAG + 3] ^= 1
    with pytest.raises(crypto.Damaged):
        crypto.DecryptingReader(io.BytesIO(bytes(first)), PW).read()


# ─── backing up ───────────────────────────────────────────────────────────


def test_backup_holds_the_house_and_leaves_out_what_a_new_install_makes(house):
    path = _backup(house)
    assert path.name.startswith("domovoi-backup-") and path.suffix == ".tar"
    # A plain tar any archive tool opens.
    assert tarfile.is_tarfile(path)
    m = _members(path)
    assert m["db/domovoi.dump"] == house["pg"].data
    assert "home/secret-box.key" in m and len(m["home/secret-box.key"]) == 32
    assert m["home/server-identity.json"] == b'{"k": "private"}'
    assert m["home/plugins/data/radio/stations.json"] == b'{"a": 1}'
    assert m["media/music/Artist/song.flac"] == b"F" * 3000
    # Podcasts live inside ~/.domovoi by default: stored once, as media.
    assert m["media/podcasts/ep1.mp3"] == b"P" * 500
    assert not any(n.startswith(("home/models/", "home/logs/", "home/podcasts/")) for n in m)
    assert json.loads(m["env/settings.json"]) == {"wake_word_threshold": "0.6"}
    header, manifest = archive.read_archive(path, None)
    assert header["include_media"] is True and header["migrations"] == house["pg"].migrations
    assert manifest["count"] == len(m) + 1  # the header too
    # Nothing hidden left beside it, and the record says it worked.
    assert sorted(p.name for p in house["dest"].iterdir()) == [path.name]
    assert house["rows"][-1]["ok"] is True and house["rows"][-1]["size"] == path.stat().st_size


def test_media_can_be_left_out_and_the_destination_is_never_backed_up(house, monkeypatch):
    # The destination inside the music folder: its files must not go in.
    dest = house["music"] / "Backups"
    dest.mkdir()
    (dest / "old.bin").write_bytes(b"x" * 10)
    job = _wait(jobs.start_backup(str(dest), True, None))
    m = _members(Path(job.result["path"]))
    assert "media/music/Artist/song.flac" in m
    assert not any("Backups" in n for n in m)
    job = _wait(jobs.start_backup(str(house["dest"]), False, None))
    m = _members(Path(job.result["path"]))
    assert not any(n.startswith("media/") for n in m)
    assert not any(n.startswith("home/podcasts/") for n in m)


def test_encrypted_backup_needs_its_password_and_the_password_is_never_logged(house, caplog):
    caplog.set_level(logging.DEBUG)
    path = _backup(house, password=PW)
    assert path.name.endswith(".tar.enc") and archive.is_encrypted(path)
    raw = path.read_bytes()
    assert b"private" not in raw and b"FFFFFFFF" not in raw
    assert _members(path, PW)["home/server-identity.json"] == b'{"k": "private"}'
    with pytest.raises(crypto.WrongPassword):
        archive.read_archive(path, None)
    with pytest.raises(crypto.WrongPassword):
        archive.read_archive(path, "wrong")
    job = _wait(jobs.start_verify(str(path), "wrong"))
    assert job.state == "failed" and job.message == "That password doesn't open this backup."
    assert PW not in caplog.text
    assert PW not in json.dumps(job.public())


def test_cancel_leaves_nothing_behind(house, monkeypatch):
    real = archive.Writer.add_file

    def slow(self, name, path, cancelled):
        if name.startswith("media/"):
            jobs.cancel()
        return real(self, name, path, cancelled)

    monkeypatch.setattr(archive.Writer, "add_file", slow)
    job = _wait(jobs.start_backup(str(house["dest"]), True, None))
    assert job.state == "stopped" and "Nothing was kept" in job.message
    assert list(house["dest"].iterdir()) == []
    assert house["rows"] == []  # a stop isn't a failed backup


def test_a_full_disk_fails_cleanly(house, monkeypatch):
    real = archive.Writer.add_file

    def full(self, name, path, cancelled):
        if name.startswith("media/"):
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(self, name, path, cancelled)

    monkeypatch.setattr(archive.Writer, "add_file", full)
    job = _wait(jobs.start_backup(str(house["dest"]), True, None))
    assert job.state == "failed" and job.message == "The destination ran out of space. Nothing was kept."
    assert list(house["dest"].iterdir()) == []
    assert house["rows"][-1]["ok"] is False


def test_not_enough_free_space_is_refused_before_writing(house, monkeypatch):
    monkeypatch.setattr(jobs, "free_bytes", lambda folder: 1000)
    job = _wait(jobs.start_backup(str(house["dest"]), True, None))
    assert job.state == "failed" and "isn't enough free space" in job.message
    assert "Leave media out" in job.message
    assert list(house["dest"].iterdir()) == []


def test_a_leftover_partial_file_is_removed_and_never_listed(house):
    (house["dest"] / ".domovoi-backup-20260101-000000.tar.partial").write_bytes(b"half")
    path = _backup(house)
    assert [a["name"] for a in jobs.archives_in(str(house["dest"]))] == [path.name]
    assert not (house["dest"] / ".domovoi-backup-20260101-000000.tar.partial").exists()


@pytest.mark.parametrize("password", [PW, None])
def test_the_plain_dump_never_touches_the_destination(house, monkeypatch, password):
    """R8-BACKUP-2: the database dump is written under the house's own data
    folder, owner-only, never beside the archive in the destination (a drive
    Files serves, or one pulled mid-backup); it is gone afterwards."""
    seen: dict = {}
    real = house["pg"].dump

    def spy(out, cancelled=None):
        out = Path(out)
        seen["out"] = out
        seen["dest_entries"] = sorted(p.name for p in house["dest"].iterdir())
        seen["mode"] = out.stat().st_mode & 0o777
        return real(out, cancelled)

    monkeypatch.setattr(house["pg"], "dump", spy)
    path = _backup(house, password=password)
    home = house["home"]
    assert home in seen["out"].parents and seen["out"].parent == jobs.state_dir()
    assert house["dest"] not in seen["out"].parents
    assert not any("partial" in n and n.endswith(".db.partial") for n in seen["dest_entries"])
    assert not [p for p in house["dest"].iterdir() if p.name.endswith(".db.partial")]
    if os.name != "nt":
        assert seen["mode"] == 0o600
        assert jobs.state_dir().stat().st_mode & 0o777 == 0o700
    assert not list(jobs.state_dir().glob("dump-*"))
    # And it is not in the backup itself.
    assert not any("dump-" in n and n.endswith(".db.partial") for n in _members(path, password))


def test_the_plain_dump_is_removed_when_the_backup_fails(house, monkeypatch):
    def boom(dest, password, tick):
        raise OSError("drive pulled")

    monkeypatch.setattr(archive, "Writer", boom)
    job = _wait(jobs.start_backup(str(house["dest"]), False, PW))
    assert job.state == "failed"
    assert not list(jobs.state_dir().glob("dump-*"))
    assert list(house["dest"].iterdir()) == []


def test_a_plain_dump_left_by_a_killed_backup_is_swept(house):
    d = jobs.state_dir()
    d.mkdir(parents=True, exist_ok=True)
    stale = d / "dump-20260101-000000-abcd.db.partial"
    stale.write_bytes(b"PGDMP old")
    (d / "last-restore.json").write_text("{}")
    jobs.tidy_at_start()
    assert not stale.exists() and (d / "last-restore.json").exists()
    stale.write_bytes(b"PGDMP old")
    _backup(house)
    assert not stale.exists()


def test_one_job_at_a_time(house, monkeypatch):
    gate = __import__("threading").Event()
    real = archive.Writer.add_file

    def held(self, name, path, cancelled):
        gate.wait(10)
        return real(self, name, path, cancelled)

    monkeypatch.setattr(archive.Writer, "add_file", held)
    job = jobs.start_backup(str(house["dest"]), False, None)
    try:
        with pytest.raises(Refused):
            jobs.start_backup(str(house["dest"]), False, None)
    finally:
        gate.set()
        _wait(job)


# ─── folders ──────────────────────────────────────────────────────────────


def test_folder_rules(house):
    assert check_folder(str(house["dest"])) == Path(os.path.realpath(house["dest"]))
    for bad in ("", "relative/path", str(house["tmp"] / "missing"), str(house["home"]),
                str(house["home"] / "plugins")):
        with pytest.raises(Refused):
            check_folder(bad)


@pytest.mark.parametrize("name", ["", "/abs", "a/../b", "a/./b", "a//b", "a\\b", "C:x", "a/\x00b", "a/"])
def test_unsafe_member_names_are_refused(name):
    assert c.safe_parts(name) is None


def test_safe_member_name():
    assert c.safe_parts("media/music/Ärtist/song 1.flac") == ("media", "music", "Ärtist", "song 1.flac")


# ─── tampering ────────────────────────────────────────────────────────────


def test_an_edited_plain_backup_fails_its_check(house):
    path = _backup(house)
    data = bytearray(path.read_bytes())
    i = data.find(b"F" * 3000)
    data[i + 10] = ord("G")
    path.write_bytes(bytes(data))
    with pytest.raises(archive.ArchiveError, match="doesn't match"):
        archive.read_archive(path, None)
    job = _wait(jobs.start_verify(str(path), None))
    assert job.state == "failed"


def test_a_cut_backup_fails_its_check(house):
    path = _backup(house)
    path.write_bytes(path.read_bytes()[: path.stat().st_size // 2])
    with pytest.raises(archive.ArchiveError):
        archive.read_archive(path, None)


def _hand_made(path: Path, members: list[tuple[str, bytes]], *, manifest=True, link: str | None = None) -> None:
    """A tar built by hand, with a correct manifest unless told otherwise."""
    import hashlib

    entries = []
    with tarfile.open(path, "w", format=tarfile.PAX_FORMAT) as t:
        for name, data in members:
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            t.addfile(ti, io.BytesIO(data))
            entries.append({"name": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
        if link:
            ti = tarfile.TarInfo(link)
            ti.type = tarfile.SYMTYPE
            ti.linkname = "/etc/passwd"
            t.addfile(ti)
        if manifest:
            doc = json.dumps({"format": 1, "files": entries}).encode()
            ti = tarfile.TarInfo(c.MANIFEST)
            ti.size = len(doc)
            t.addfile(ti, io.BytesIO(doc))


def _header(**kw) -> bytes:
    doc = {"format": 1, "domovoi_version": c.domovoi_version(), "migrations": sorted(c.local_migrations())}
    doc.update(kw)
    return json.dumps(doc).encode()


@pytest.mark.parametrize("bad", ["home/../../evil", "media/music/../../evil", "/etc/evil"])
def test_a_crafted_backup_cant_write_outside_its_place(house, bad):
    path = house["dest"] / "domovoi-backup-crafted.tar"
    _hand_made(path, [(c.HEADER, _header()), (c.DB, b"x"), (bad, b"evil")])
    job = _wait(jobs.start_restore(str(path), None))
    assert job.state == "failed"
    assert not (house["tmp"] / "evil").exists() and not (house["home"].parent / "evil").exists()
    assert house["pg"].swapped is None


def test_a_link_in_a_backup_is_refused(house):
    path = house["dest"] / "domovoi-backup-link.tar"
    _hand_made(path, [(c.HEADER, _header()), (c.DB, b"x")], link="home/passwd")
    with pytest.raises(archive.ArchiveError, match="never does"):
        archive.read_archive(path, None)


def test_a_backup_from_a_newer_domovoi_is_refused_plainly(house):
    newer = house["dest"] / "domovoi-backup-newer.tar"
    _hand_made(newer, [(c.HEADER, _header(migrations=sorted(c.local_migrations()) + [9999],
                                          domovoi_version="9.0.0")), (c.DB, b"x")])
    job = _wait(jobs.start_restore(str(newer), None))
    assert job.state == "failed" and "newer Domovoi" in job.message and "update this Domovoi first" in job.message
    assert house["pg"].restored is None and house["pg"].swapped is None
    newer2 = house["dest"] / "domovoi-backup-newer2.tar"
    _hand_made(newer2, [(c.HEADER, _header(domovoi_version="99.0.0")), (c.DB, b"x")])
    assert "newer Domovoi" in _wait(jobs.start_restore(str(newer2), None)).message


def test_an_older_backup_runs_the_migrations(house, monkeypatch):
    ran = []
    monkeypatch.setattr(jobs, "MIGRATE", lambda: ran.append(1))
    house["pg"].migrations = sorted(c.local_migrations())[:-3]
    path = _backup(house)
    job = _wait(jobs.start_restore(str(path), None))
    assert job.state == "done", job.message
    assert ran == [1] and job.result["migrated"] is True
    assert jobs.version_problem({"migrations": [1, 2], "domovoi_version": "0.9.0"}) is None


# ─── restoring ────────────────────────────────────────────────────────────


def test_restore_round_trip_with_files_and_password(house):
    path = _backup(house, password=PW)
    sealed = (house["home"] / "secret-box.key").read_bytes()
    blob = secret_box.seal("guest password", "guest_wifi.password")
    # Wipe the house: settings, the key, media.
    import shutil

    shutil.rmtree(house["home"])
    shutil.rmtree(house["music"])
    house["home"].mkdir()
    house["music"].mkdir()
    (house["home"] / "server-identity.json").write_text('{"k": "new install"}')
    job = _wait(jobs.start_restore(str(path), PW))
    assert job.state == "done", job.message
    assert house["pg"].restored == house["pg"].data and house["pg"].swapped == "fakedb_restore_1"
    assert (house["home"] / "secret-box.key").read_bytes() == sealed
    # A value sealed before the backup opens again after the restore.
    assert secret_box.open_sealed(blob, "guest_wifi.password") == "guest password"
    assert (house["home"] / "server-identity.json").read_text() == '{"k": "private"}'
    assert (house["home"] / "plugins" / "data" / "radio" / "stations.json").exists()
    assert (house["music"] / "Artist" / "song.flac").read_bytes() == b"F" * 3000
    assert (house["podcasts"] / "ep1.mp3").read_bytes() == b"P" * 500
    # The file it replaced is kept, and nothing skipped came back.
    before = list((house["home"] / "house_backup").glob("before-restore-*"))
    assert before and (before[0] / "server-identity.json").read_text() == '{"k": "new install"}'
    assert not (house["home"] / "models").exists() and not (house["home"] / "logs").exists()
    assert house["applied"] == [{"wake_word_threshold": "0.6"}]
    assert not list((house["home"] / "house_backup").glob("restore-*"))  # staging gone
    assert "sign in with the admin password" in job.message
    assert jobs.last_restore()["result"]["media_added"] == 2


def test_restore_never_overwrites_a_media_file(house):
    path = _backup(house)
    (house["music"] / "Artist" / "song.flac").write_bytes(b"mine")
    job = _wait(jobs.start_restore(str(path), None))
    assert job.state == "done"
    assert (house["music"] / "Artist" / "song.flac").read_bytes() == b"mine"
    assert job.result["media_kept"] == 1 and job.result["media_same"] == 1  # the podcast was there


def test_a_backup_records_the_house_folders_and_a_restore_hands_them_on(house):
    path = _backup(house)
    header, _ = archive.read_archive(path, None)
    roots = header["roots"]
    assert roots["music"][0] == str(house["music"]) and roots["podcasts"][0] == str(house["podcasts"])
    assert roots["home"][0] == str(house["home"]) and "videos" not in roots  # not set here
    job = _wait(jobs.start_restore(str(path), None))
    assert job.state == "done", job.message
    call = house["match_calls"][0]
    # Before the swap, on the restored database, with the backup's own header.
    assert call["db"] == "fakedb_restore_1" and call["swapped"] is None
    assert call["header"]["roots"] == roots
    # What the backup carries, for a header without roots to be worked out from.
    assert {"Artist", "Artist/song.flac"} <= call["rels"]["music"] and "ep1.mp3" in call["rels"]["podcasts"]
    assert "server-identity.json" in call["rels"]["home"]
    assert job.result["paths_moved"] == 0 and job.result["paths_note"] is None
    assert "Media paths" not in job.message


def test_the_restore_result_says_what_moved_and_what_stayed(house):
    house["matched"].update(moved={"library_tracks.file_path": 12, "audiobooks.file_path": 1},
                            outside=["/mnt/old/x.mp3"], outside_count=1)
    job = _wait(jobs.start_restore(str(_backup(house)), None))
    r = job.result
    assert r["paths_moved"] == 13 and r["paths_moved_by"]["library_tracks.file_path"] == 12
    assert r["paths_outside"] == ["/mnt/old/x.mp3"] and r["paths_outside_count"] == 1
    assert "1 stored file path was outside this house's folders" in job.message
    assert jobs.last_restore()["result"]["paths_moved"] == 13


def test_an_old_backup_whose_folders_are_unknown_says_so(house):
    house["matched"].update(outside=["/home/old/Music/a.mp3"], outside_count=3, roots="none")
    job = _wait(jobs.start_restore(str(_backup(house)), None))
    assert job.state == "done"
    assert job.result["paths_note"] == jobs.PATHS_UNKNOWN
    assert "couldn't be matched to this house's folders" in job.message
    assert "sign in with the admin password" in job.message


def test_a_failing_path_rewrite_changes_nothing(house, monkeypatch):
    path = _backup(house)

    def boom(pg, db, header, rels):
        raise pgmod.PgError("the stored paths couldn't be changed")

    monkeypatch.setattr(jobs, "MATCH_PATHS", boom)
    job = _wait(jobs.start_restore(str(path), None))
    assert job.state == "failed" and house["pg"].swapped is None
    assert house["pg"].dropped == ["fakedb_restore_1"]


def test_a_failing_database_restore_changes_nothing(house, monkeypatch):
    path = _backup(house)
    (house["home"] / "server-identity.json").write_text('{"k": "this house"}')

    def boom(dump, cancelled=None):
        raise pgmod.PgError("restoring the database failed: boom")

    monkeypatch.setattr(house["pg"], "restore_into_new", boom)
    job = _wait(jobs.start_restore(str(path), None))
    assert job.state == "failed" and "boom" in job.message
    assert house["pg"].swapped is None
    assert (house["home"] / "server-identity.json").read_text() == '{"k": "this house"}'
    assert not list((house["home"] / "house_backup").glob("restore-*"))


def test_a_backup_changed_between_the_check_and_the_read_is_refused(house, monkeypatch):
    path = _backup(house)
    real = archive.read_archive
    calls = []

    def second_pass_sees_other_bytes(p, pw, **kw):
        calls.append(1)
        if len(calls) == 2:
            data = bytearray(Path(p).read_bytes())
            i = data.find(b"F" * 3000)
            data[i] = ord("G")
            Path(p).write_bytes(bytes(data))
        return real(p, pw, **kw)

    monkeypatch.setattr(archive, "read_archive", second_pass_sees_other_bytes)
    job = _wait(jobs.start_restore(str(path), None))
    assert job.state == "failed" and house["pg"].swapped is None
    assert not (house["music"] / "Artist" / ".song.flac.domovoi-restoring").exists()


# ─── last backup and "Is my house OK?" ────────────────────────────────────


@pytest.mark.asyncio
async def test_house_check_backup_line(monkeypatch):
    from domovoi import house_backup

    previous = house_check._BACKUP_SOURCE
    house_backup.register()
    try:
        async def none():
            return None

        monkeypatch.setattr(house_backup, "last_backup", none)
        chk = await house_check.check_backup()
        assert chk.tone == house_check.INFO and chk.say and "no backup" in chk.say.lower()

        def at(days):
            from datetime import datetime, timedelta, timezone

            return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()

        async def recent():
            return {"at": at(3), "ok": True, "size": 10, "location_label": "/media/alex/SAM"}

        monkeypatch.setattr(house_backup, "last_backup", recent)
        chk = await house_check.check_backup()
        assert (chk.tone, chk.text) == (house_check.OK, "last backup three days ago")
        assert chk.say == "The last backup was made three days ago."
        assert chk.public()["fix"] == "#settings/backup"
        # The spoken answer mentions it now that a source is set.
        lead, problems, notes = house_check.summary([chk])
        assert not problems

        async def old():
            return {"at": at(45), "ok": True, "size": 10, "location_label": "x"}

        monkeypatch.setattr(house_backup, "last_backup", old)
        chk = await house_check.check_backup()
        assert chk.tone == house_check.WARN and chk.problem == "the last backup is 45 days old"
        assert house_check.summary([chk])[0] == "One thing needs attention: the last backup is 45 days old."

        async def failed():
            return {"at": at(0), "ok": False, "size": None, "location_label": "x"}

        monkeypatch.setattr(house_backup, "last_backup", failed)
        chk = await house_check.check_backup()
        assert chk.tone == house_check.WARN and chk.problem == "the last backup didn't finish"
    finally:
        house_check.set_backup_source(previous)


@pytest.mark.asyncio
async def test_the_core_registers_the_backup_line_and_voice_mentions_it(monkeypatch):
    import domovoi.main  # noqa: F401 - registers the source on import
    from domovoi import house_backup

    assert house_check._BACKUP_SOURCE is house_backup.house_check_status

    async def recent():
        from datetime import datetime, timezone

        return {"at": datetime.now(timezone.utc).isoformat(), "ok": True, "size": 1, "location_label": "x"}

    monkeypatch.setattr(house_backup, "last_backup", recent)
    chk = await house_check.check_backup()
    assert chk.say == "The last backup was made in the last hour."


@requires_db
@pytest.mark.asyncio
async def test_last_backup_reads_the_newest_row(db_session):
    from sqlalchemy import text

    assert await jobs.last_backup() is None
    await db_session.execute(text(
        "INSERT INTO house_backups (made_at, ok, size_bytes, location_label, file_name) VALUES "
        "(now() - interval '2 days', true, 100, '/media/alex/SAM', 'a.tar'),"
        "(now() - interval '1 day', false, NULL, '/media/alex/SAM', NULL)"))
    await db_session.commit()
    lb = await jobs.last_backup()
    assert lb["ok"] is False and lb["size"] is None and lb["location_label"] == "/media/alex/SAM"
    assert set(lb) == {"at", "ok", "size", "location_label"}
    assert [h["ok"] for h in await jobs.history()] == [False, True]


# ─── routes ───────────────────────────────────────────────────────────────


def _core() -> AsyncClient:
    from domovoi.main import app as core_app

    return AsyncClient(transport=ASGITransport(app=core_app, raise_app_exceptions=False), base_url="http://test")


def _web() -> AsyncClient:
    from web.backend.main import app as web_app

    return AsyncClient(transport=ASGITransport(app=web_app, raise_app_exceptions=False),
                       base_url="http://test", headers={"X-Requested-With": "domovoi-tests"})


@pytest.mark.asyncio
async def test_routes_are_admin_only_and_need_a_fresh_sign_in(monkeypatch, house):
    install_fake_db(monkeypatch, admin=True, sessions={"adm"}, device_token="tok")
    async with _core() as cl:
        for method, url in (("get", "/v1/admin/backup"), ("get", "/v1/admin/backup/estimate"),
                            ("get", "/v1/admin/backup/archives?folder=/x"), ("post", "/v1/admin/backup"),
                            ("post", "/v1/admin/backup/verify"), ("post", "/v1/admin/backup/restore"),
                            ("post", "/v1/admin/backup/cancel")):
            kw = {"json": {}} if method == "post" else {}
            r = await getattr(cl, method)(url, headers={"X-Device-Token": "tok"}, **kw)
            assert r.status_code == 401, url

        async def stale(_s, _t):
            return False

        monkeypatch.setattr(admin_auth, "signed_in_recently", stale)
        for url in ("/v1/admin/backup", "/v1/admin/backup/restore"):
            r = await cl.post(url, json={"folder": str(house["dest"]), "path": "x", "password": PW},
                              headers=bearer("adm"))
            assert r.status_code == 403 and "sign in with the password again" in r.json()["detail"], url
            assert PW not in r.text

        async def fresh(_s, _t):
            return True

        monkeypatch.setattr(admin_auth, "signed_in_recently", fresh)
        r = await cl.post("/v1/admin/backup", json={"folder": "relative", "password": PW}, headers=bearer("adm"))
        assert r.status_code == 409 and r.json()["detail"] == "Give the folder's full path."
        r = await cl.post("/v1/admin/backup", json={"folder": str(house["dest"]), "include_media": False},
                          headers=bearer("adm"))
        assert r.status_code == 200
        _wait(jobs._job)
        r = await cl.get(f"/v1/admin/backup/archives?folder={house['dest']}", headers=bearer("adm"))
        assert r.status_code == 200 and len(r.json()["archives"]) == 1


@pytest.mark.asyncio
async def test_web_routes_wear_the_same_tiers(monkeypatch):
    install_fake_db(monkeypatch, admin=True, sessions={"adm"}, device_token="tok")
    async with _web() as cl:
        for method, url in (("get", "/api/backup"), ("get", "/api/backup/estimate"),
                            ("get", "/api/backup/archives"), ("post", "/api/backup"),
                            ("post", "/api/backup/verify"), ("post", "/api/backup/restore"),
                            ("post", "/api/backup/cancel")):
            kw = {"json": {}} if method == "post" else {}
            r = await getattr(cl, method)(url, headers={"X-Device-Token": "tok"}, **kw)
            assert r.status_code == 401, url


# ─── the real database: backup → wipe → restore → same data ──────────────


def _lane_url() -> str:
    return os.environ.get("TEST_DATABASE_URL") or os.environ.get("DATABASE_URL") or ""


async def _sql(dsn: str, *stmts: str):
    import asyncpg

    conn = await asyncpg.connect(dsn)
    try:
        out = None
        for s in stmts:
            out = await conn.fetch(s) if s.lstrip().upper().startswith("SELECT") else await conn.execute(s)
        return out
    finally:
        await conn.close()


@requires_db
def test_round_trip_through_the_real_database(house, monkeypatch):
    """A scratch database beside the lane's, on the lane's Postgres
    (127.0.0.1:6433 only), dumped and restored through the server's own
    pg_dump / pg_restore (``docker exec``)."""
    url = _lane_url()
    if ":6433/" not in url or "_test" not in url:
        pytest.skip("the round trip runs only against a lane on 127.0.0.1:6433")
    container = os.environ.get("DOMOVOI_TEST_PG_CONTAINER", "domovoi-test-pg")
    if not pgmod._container_running(container):
        pytest.skip(f"no running {container} container")
    lane = pgmod.Target.from_url(url)
    scratch = f"{lane.db[:-5]}_rt_test"[:63]
    admin = lane.dsn("postgres")
    target = pgmod.Target(lane.user, lane.password, lane.host, lane.port, scratch)
    pg = pgmod.Pg(target, container=container)
    monkeypatch.setattr(jobs, "PG_FACTORY", lambda: pg)
    blob = secret_box.seal("guest password", "guest_wifi.password")
    v099 = (Path(c.__file__).resolve().parents[1] / "db" / "migrations" / "V099__house_backups.sql").read_text()
    versions = sorted(c.local_migrations())[:5]

    async def setup():
        await _sql(admin, f'DROP DATABASE IF EXISTS "{scratch}" WITH (FORCE)', f'CREATE DATABASE "{scratch}"')
        await _sql(target.dsn(),
                   "CREATE EXTENSION IF NOT EXISTS pg_trgm",
                   "CREATE TABLE flyway_schema_history (installed_rank INT PRIMARY KEY, version TEXT, success BOOLEAN)",
                   *[f"INSERT INTO flyway_schema_history VALUES ({i}, '{v}', true)" for i, v in enumerate(versions)],
                   v099,
                   "CREATE TABLE people (id BIGSERIAL PRIMARY KEY, name TEXT, voice BYTEA, prefs JSONB)",
                   "CREATE SCHEMA plugin_radio",
                   "CREATE TABLE plugin_radio.stations (id INT PRIMARY KEY, name TEXT)",
                   "INSERT INTO plugin_radio.stations VALUES (1, 'Jazz')",
                   "CREATE TABLE sealed (v BYTEA)")
        import asyncpg

        conn = await asyncpg.connect(target.dsn())
        try:
            await conn.executemany("INSERT INTO people (name, voice, prefs) VALUES ($1, $2, $3)",
                                   [(f"Sam {i}", os.urandom(512), json.dumps({"n": i})) for i in range(200)])
            await conn.execute("INSERT INTO sealed VALUES ($1)", blob)
        finally:
            await conn.close()

    async def snapshot():
        return [tuple(r) for r in await _sql(target.dsn(),
                "SELECT id, name, encode(voice, 'hex'), prefs::text FROM people ORDER BY id")] + \
               [tuple(r) for r in await _sql(target.dsn(), "SELECT * FROM plugin_radio.stations")] + \
               [tuple(r) for r in await _sql(target.dsn(), "SELECT nextval('people_id_seq')")]

    asyncio.run(setup())
    try:
        before = asyncio.run(snapshot())
        # snapshot() took a sequence value; take the same one after.
        asyncio.run(_sql(target.dsn(), "SELECT setval('people_id_seq', 200)"))
        path = _backup(house, password=PW)
        # Wipe: the database and the key file.
        asyncio.run(_sql(target.dsn(), "DROP SCHEMA public CASCADE", "CREATE SCHEMA public",
                         "DROP SCHEMA plugin_radio CASCADE"))
        (house["home"] / "secret-box.key").unlink()
        job = _wait(jobs.start_restore(str(path), PW), timeout=300)
        assert job.state == "done", job.message
        after = asyncio.run(snapshot())
        assert after == before
        sealed = asyncio.run(_sql(target.dsn(), "SELECT v FROM sealed"))[0][0]
        assert secret_box.open_sealed(sealed, "guest_wifi.password") == "guest password"
        assert asyncio.run(_sql(target.dsn(), "SELECT 'Jazz' % 'Jaz'"))  # pg_trgm came back
        assert pg.applied_migrations() == [int(v) for v in versions]
    finally:
        async def drop():
            rows = await _sql(admin, f"SELECT datname FROM pg_database WHERE datname LIKE '{scratch[:-5]}%'")
            for (name,) in rows:
                if name.startswith(scratch[:-5]):
                    await _sql(admin, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')

        asyncio.run(drop())


@requires_db
def test_record_writes_a_row(monkeypatch):
    """jobs._record against the lane itself (not faked)."""
    url = _lane_url()
    if ":6433/" not in url:
        pytest.skip("lane only")
    t = pgmod.Target.from_url(url)
    monkeypatch.setattr(jobs, "PG_FACTORY", lambda: pgmod.Pg(t, container=""))
    asyncio.run(_sql(t.dsn(), "DELETE FROM house_backups"))
    try:
        _REAL_RECORD(ok=True, size=5, label="/media/alex/SAM", name="b.tar", encrypted=True,
                     include_media=False, error=None)
        rows = asyncio.run(_sql(t.dsn(), "SELECT ok, size_bytes, location_label, encrypted FROM house_backups"))
        assert [tuple(r) for r in rows] == [(True, 5, "/media/alex/SAM", True)]
    finally:
        asyncio.run(_sql(t.dsn(), "DELETE FROM house_backups"))


@requires_db
def test_the_fully_migrated_database_survives_a_dump_and_restore(monkeypatch):
    """Every core migration, dumped and restored by the server's own tools
    into a fresh database (V094: a function that named another without its
    schema made every house dump unrestorable)."""
    url = _lane_url()
    if ":6433/" not in url or "_test" not in url:
        pytest.skip("lane only")
    container = os.environ.get("DOMOVOI_TEST_PG_CONTAINER", "domovoi-test-pg")
    if not pgmod._container_running(container):
        pytest.skip(f"no running {container} container")
    pg = pgmod.Pg(pgmod.Target.from_url(url), container=container)
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        dump = Path(d) / "lane.dump"
        assert pg.dump(dump) > 0
        name = pg.restore_into_new(dump)
        try:
            assert name.startswith(pg.t.db[:40]) and name != pg.t.db
        finally:
            pg.drop(name)


def test_the_check_of_an_unlocked_backup_says_to_restore_only_your_own(house):
    """R8-BACKUP-3: 'reads back correctly' is no proof of who made the file."""
    plain = _wait(jobs.start_verify(str(_backup(house)), None))
    assert plain.state == "done" and "reads back correctly" in plain.message
    assert "restore only a backup you made" in plain.message
    locked = _wait(jobs.start_verify(str(_backup(house, password=PW)), PW))
    assert locked.state == "done" and "restore only a backup you made" not in locked.message


# ─── Round 8 final review: ARCHIVES-3, -4, -6, -7, -10 ────────────────────


def test_a_sealed_backup_swapped_for_a_plain_one_is_refused(house):
    """R8M-ARCHIVES-3: the seal is expected, and the file has none."""
    sealed = _backup(house, password=PW)
    plain = _backup(house)
    sealed.write_bytes(plain.read_bytes())                  # someone's plain tar under the sealed name
    with pytest.raises(archive.NotLocked):
        archive.read_archive(sealed, PW)                     # a password was given
    with pytest.raises(archive.NotLocked):
        archive.read_archive(sealed, None)                   # the name says it is locked
    listed = {a["name"]: a for a in jobs.archives_in(str(house["dest"]))}
    assert listed[sealed.name]["encrypted"] is False and "no lock" in listed[sealed.name]["problem"]
    assert "problem" not in listed[plain.name]
    for start in (jobs.start_verify, jobs.start_restore):
        for pw in (PW, None):
            job = _wait(start(str(sealed), pw))
            assert job.state == "failed" and "no lock" in job.message and "Don't restore it" in job.message
    assert house["pg"].restored is None and house["pg"].swapped is None


def test_a_password_for_a_plain_backup_is_not_silently_dropped(house):
    plain = _backup(house)
    with pytest.raises(archive.NotLocked):
        archive.read_archive(plain, PW)
    job = _wait(jobs.start_verify(str(plain), PW))
    assert job.state == "failed" and "no lock" in job.message
    # No password, plain name: still readable (a backup the admin made unlocked).
    assert _wait(jobs.start_verify(str(plain), None)).state == "done"


def test_the_check_says_whether_the_lock_was_opened_not_what_the_header_claims(house):
    """R8M-ARCHIVES-4: a crafted plain archive claiming ``encrypted: true``."""
    path = house["dest"] / "domovoi-backup-claims.tar"
    _hand_made(path, [(c.HEADER, _header(encrypted=True)), (c.DB, b"x")])
    job = _wait(jobs.start_verify(str(path), None))
    assert job.state == "done", job.message
    assert job.result["encrypted"] is False
    assert "anyone who could reach the file could have changed it" in job.message
    assert "restore only a backup you made" in job.message
    sealed = _backup(house, password=PW)
    job = _wait(jobs.start_verify(str(sealed), PW))
    assert job.state == "done" and job.result["encrypted"] is True
    assert "restore only a backup you made" not in job.message


def test_the_info_says_whether_the_lock_was_opened(house):
    info: dict = {}
    archive.read_archive(_backup(house), None, info=info)
    assert info == {"sealed": False}
    info = {}
    archive.read_archive(_backup(house, password=PW), PW, info=info)
    assert info == {"sealed": True}


@pytest.mark.skipif(os.name != "posix", reason="file modes")
def test_the_backup_file_is_owner_only(house):
    """R8M-ARCHIVES-6."""
    assert _backup(house).stat().st_mode & 0o777 == 0o600
    assert _backup(house, password=PW).stat().st_mode & 0o777 == 0o600


def test_a_restore_keeps_its_folders_inside_the_state_folder(house):
    """R8M-ARCHIVES-7: nothing beside ~/.domovoi."""
    path = _backup(house)
    (house["home"] / "server-identity.json").write_text('{"k": "new install"}')
    job = _wait(jobs.start_restore(str(path), None))
    assert job.state == "done", job.message
    assert not [p for p in house["home"].parent.iterdir() if p.name.startswith(".domovoi-")]
    before = list((house["home"] / jobs.STATE_DIR).glob("before-restore-*"))
    assert before and (before[0] / "server-identity.json").exists()
    from web.backend.api.files_security import is_sensitive_name

    assert is_sensitive_name(".domovoi-before-restore-20261201010101")
    assert is_sensitive_name(".domovoi-restore-20261201010101")


def test_a_sparse_member_is_refused(house):
    """R8M-ARCHIVES-10: a member that expands past what the archive holds."""
    path = house["dest"] / "domovoi-backup-sparse.tar"
    with tarfile.open(path, "w", format=tarfile.GNU_FORMAT) as t:
        doc = _header()
        ti = tarfile.TarInfo(c.HEADER)
        ti.size = len(doc)
        t.addfile(ti, io.BytesIO(doc))
        ti = tarfile.TarInfo(c.DB)
        ti.type = tarfile.GNUTYPE_SPARSE
        ti.size = 1
        t.addfile(ti, io.BytesIO(b"x"))
    with pytest.raises(archive.ArchiveError):
        archive.read_archive(path, None)
    job = _wait(jobs.start_verify(str(path), None))
    assert job.state == "failed"
