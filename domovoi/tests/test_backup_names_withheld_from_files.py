"""A house backup is never reachable through Files (R8-BACKUP-1).

A backup holds the admin password hash, the house's private keys and every
chat. One saved on a drive Files serves would be readable by any paired
device, so ``domovoi-backup-*`` and the hidden ``.domovoi-backup-*`` partial
files are withheld by name (``files_security.DENY_PREFIXES``) at every Files
door: list, download, zip, upload, move and import. DB-free; the caller is a
non-admin device.
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import web.backend.api.files as files_api
from domovoi.tests.auth_testkit import install_fake_db
from web.backend.api import files_security as fs
from web.backend.api.files_security import MediaLibrary
from web.backend.main import app

XRW = {"X-Requested-With": "XMLHttpRequest"}

BACKUP_NAMES = [
    "domovoi-house-identity.json",
    "domovoi-house-identity (1).json",
    "domovoi-backup-20261201-101500.tar",
    "domovoi-backup-20261201-101500.tar.enc",
    "DOMOVOI-BACKUP-20261201-101500.TAR",
    ".domovoi-backup-20261201-101500.tar.partial",
    ".domovoi-backup-20261201-101500.tar.enc.db.partial",
]


def _lib(lib_id: str, root: Path, **kw) -> MediaLibrary:
    base = dict(
        id=lib_id, label=lib_id, kind="core", icon="folder", kind_icon="folder",
        owner=None, editable=True, importable=True, doc_editing=False,
        reindex_kind=None, present=True, root_path=root,
    )
    base.update(kw)
    return MediaLibrary(**base)


@pytest.fixture
def world(tmp_path, monkeypatch):
    drive = (tmp_path / "usb").resolve()
    home = (tmp_path / "files").resolve()
    drive.mkdir()
    home.mkdir()
    (drive / "holiday.txt").write_text("hello", encoding="utf-8")
    (drive / "sub").mkdir()
    (drive / "sub" / "ok.txt").write_text("fine", encoding="utf-8")
    for n in BACKUP_NAMES:
        (drive / n).write_bytes(b"SECRETBACKUP")
        (drive / "sub" / n).write_bytes(b"SECRETBACKUP")
        (home / n).write_bytes(b"SECRETBACKUP")
    libs = [
        _lib("removable:usb", drive, kind="removable", editable=False, importable=False),
        _lib("core:files", home),
    ]

    async def _build():
        return list(libs)

    monkeypatch.setattr(files_api, "build_libraries", _build)

    async def _status(device_id):
        return None

    monkeypatch.setattr(files_api, "_block_status", _status)

    async def _trigger(kind, request, *, removed=()):
        return False

    monkeypatch.setattr(files_api, "_trigger_reindex", _trigger)
    install_fake_db(monkeypatch, admin=False)
    return {"drive": drive, "home": home}


def _client() -> TestClient:
    return TestClient(app, headers={"X-Requested-With": "domovoi-tests"})


def test_the_names_are_withheld_by_the_shared_filter() -> None:
    for n in BACKUP_NAMES:
        assert fs.is_sensitive_name(n), n
        assert fs.has_sensitive_segment(f"a/{n}"), n
    # An ordinary file that only mentions backups stays visible.
    assert not fs.is_sensitive_name("my-domovoi-backup-notes.txt")
    assert not fs.is_sensitive_name("holiday.tar")


@pytest.mark.parametrize("sub", ["", "sub"])
def test_not_listed(world, sub) -> None:
    with _client() as c:
        r = c.get("/api/files/browse", params={"library_id": "removable:usb", "path": sub})
    assert r.status_code == 200, r.text
    names = {e["name"] for e in r.json()["entries"]}
    assert not names & set(BACKUP_NAMES), names
    assert "SECRETBACKUP" not in r.text
    if not sub:
        assert "holiday.txt" in names


@pytest.mark.parametrize("name", BACKUP_NAMES)
def test_not_downloadable(world, name) -> None:
    with _client() as c:
        for path in (name, f"sub/{name}"):
            r = c.get("/api/files/download", params={"library_id": "removable:usb", "path": path})
            assert r.status_code == 404, r.text
            assert "SECRETBACKUP" not in r.text
            r = c.post("/api/files/download-ticket",
                       json={"library_id": "removable:usb", "path": path})
            assert r.status_code == 404, r.text


def test_not_in_a_folder_zip(world) -> None:
    with _client() as c:
        for path in ("", "sub"):
            r = c.get("/api/files/download", params={"library_id": "removable:usb", "path": path})
            assert r.status_code == 200, r.text
            with zipfile.ZipFile(io.BytesIO(r.content)) as z:
                inside = " ".join(z.namelist()).lower()
                assert "domovoi-backup" not in inside, inside
                assert b"SECRETBACKUP" not in b"".join(z.read(n) for n in z.namelist())
        # The drive's root listing really was zipped (holiday.txt is in it).
        with zipfile.ZipFile(io.BytesIO(c.get(
                "/api/files/download",
                params={"library_id": "removable:usb", "path": ""}).content)) as z:
            assert any(n.endswith("holiday.txt") for n in z.namelist())


@pytest.mark.parametrize("name", BACKUP_NAMES)
def test_cannot_be_uploaded(world, name) -> None:
    home = world["home"]
    for f in home.iterdir():
        f.unlink()
    with _client() as c:
        r = c.post("/api/files/upload", params={"library_id": "core:files", "path": "",
                                                "device_id": "browser-test"},
                   files={"files": (name, b"planted")}, headers=XRW)
        assert not (home / name).exists(), r.text
        r = c.post("/api/files/upload-stream",
                   params={"library_id": "core:files", "path": "", "device_id": "browser-test",
                           "rel_path": name}, content=b"planted", headers=XRW)
        assert r.status_code >= 400, r.text
        r = c.post("/api/files/upload-stream",
                   params={"library_id": "core:files", "path": "", "device_id": "browser-test",
                           "rel_path": f"newdir/{name}"}, content=b"planted", headers=XRW)
        assert r.status_code >= 400, r.text
        r = c.post("/api/files/upload-check",
                   json={"library_id": "core:files", "path": "", "device_id": "browser-test",
                         "rel_paths": [name]}, headers=XRW)
        assert name in r.json()["refused"], r.text
    assert list(home.iterdir()) == []


@pytest.mark.parametrize("name", BACKUP_NAMES)
def test_cannot_be_moved_or_imported_into_place(world, name) -> None:
    home = world["home"]
    (home / "dest").mkdir()
    with _client() as c:
        r = c.post("/api/files/move", json={
            "source_library_id": "core:files", "paths": [name], "target_library_id": "core:files",
            "target_path": "dest", "device_id": "browser-test"}, headers=XRW)
        assert r.status_code == 200, r.text
        assert r.json()["moved"] == [], r.text
        assert (home / name).exists() and not (home / "dest" / name).exists()
        r = c.post("/api/files/import", json={
            "source_library_id": "removable:usb", "source_path": name,
            "target_library_id": "core:files", "target_path": "dest",
            "device_id": "browser-test"}, headers=XRW)
        assert r.status_code == 400, r.text
        assert not (home / "dest" / name).exists()
        # A folder holding one is copied without it.
        r = c.post("/api/files/import", json={
            "source_library_id": "removable:usb", "source_path": "sub",
            "target_library_id": "core:files", "target_path": "dest",
            "device_id": "browser-test"}, headers=XRW)
        assert r.status_code == 200, r.text
    assert not any(p.name == name for p in (home / "dest").rglob("*"))
