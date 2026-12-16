"""R8M-ARCHIVES-1: the Files name rules judge the name a folder HOLDS.

On FAT, and on NTFS, a file also answers to an 8.3 short name
(``DOMOVO~1.TAR``). The deny list knows long names only, so a backup or the
house identity file was served under its short name. The rule now looks each
existing segment up in its parent's listing (``os.scandir`` gives long names
only) and answers 404 when the spelling sent is not an entry there.

A real short name needs a Windows or FAT volume, so most tests simulate the
alias: ``os.lstat`` is told that the short spelling exists (it does on such a
volume), while the listing, as on such a volume, only has the long name.
"""

from __future__ import annotations

import os
import sys

import pytest
from fastapi import HTTPException

from domovoi.tests.conftest import requires_db
from domovoi.tests.test_files_api import _client, registry, roots  # noqa: F401
from web.backend.api import files_security as fs

LONG = "domovoi-backup-20261201-101500.tar"
SHORT = "DOMOVO~1.TAR"


@pytest.fixture
def aliased(monkeypatch):
    """Make ``<dir>/SHORT`` answer ``lstat``/``stat`` as ``<dir>/LONG`` does."""
    real_lstat, real_stat = os.lstat, os.stat

    def _swap(p):
        s = os.fspath(p)
        base = os.path.basename(s)
        if base == SHORT:
            return os.path.join(os.path.dirname(s), LONG)
        return p

    monkeypatch.setattr(os, "lstat", lambda p, *a, **k: real_lstat(_swap(p), *a, **k))
    monkeypatch.setattr(os, "stat", lambda p, *a, **k: real_stat(_swap(p), *a, **k))


def test_entry_names_returns_the_names_the_folders_hold(tmp_path):
    root = tmp_path.resolve()
    (root / "Photos").mkdir()
    (root / "Photos" / "a.jpg").write_bytes(b"x")
    assert fs.entry_names(root, ["Photos", "a.jpg"]) == ["Photos", "a.jpg"]
    # Not there yet: returned as sent, and so is everything after it.
    assert fs.entry_names(root, ["Photos", "new", "b.txt"]) == ["Photos", "new", "b.txt"]
    assert fs.entry_names(root, ["", ".", "Photos"]) == ["Photos"]


def test_an_alias_is_not_an_entry(tmp_path, aliased):
    root = tmp_path.resolve()
    (root / LONG).write_bytes(b"secret")
    assert fs.entry_names(root, [LONG]) == [LONG]
    assert fs.entry_names(root, [SHORT]) is None
    assert fs.name_is_alias(root, SHORT) is True
    assert fs.name_is_alias(root, LONG) is False
    assert fs.name_is_alias(root, "nothing-here.txt") is False


def test_an_alias_of_a_folder_is_refused_deep_in_a_path(tmp_path, aliased):
    root = tmp_path.resolve()
    (root / LONG).write_bytes(b"x")
    with pytest.raises(HTTPException) as ei:
        fs.safe_join(root, f"{SHORT}/inside")
    assert ei.value.status_code == 404


def test_safe_join_answers_404_for_a_short_name(tmp_path, aliased):
    root = tmp_path.resolve()
    (root / LONG).write_bytes(b"secret")
    with pytest.raises(HTTPException) as ei:
        fs.safe_join(root, SHORT)
    assert ei.value.status_code == 404
    # The ordinary spelling still resolves (and the name rule refuses it).
    target = fs.safe_join(root, LONG)
    assert fs.has_sensitive_segment(LONG, target, root)


def test_has_sensitive_segment_refuses_a_target_reached_by_a_short_name(tmp_path, aliased):
    root = tmp_path.resolve()
    (root / LONG).write_bytes(b"secret")
    assert fs.has_sensitive_segment(SHORT, root / SHORT, root) is True
    # A walk that came out of listings opts out of the lookups.
    assert fs.has_sensitive_segment(SHORT, root / SHORT, root, verify_names=False) is False


@pytest.mark.parametrize(
    "long_name,short_name",
    [
        ("domovoi-house-identity.json", "DOMOVO~1.JSO"),
        ("secrets.kdbx", "SECRET~1.KDB"),
        ("id_ed25519", "ID_ED2~1"),
    ],
)
def test_the_whole_refuse_list_is_covered(tmp_path, monkeypatch, long_name, short_name):
    root = tmp_path.resolve()
    (root / long_name).write_bytes(b"k")
    real_lstat = os.lstat

    def _lstat(p, *a, **k):
        s = os.fspath(p)
        if os.path.basename(s) == short_name:
            s = os.path.join(os.path.dirname(s), long_name)
        return real_lstat(s, *a, **k)

    monkeypatch.setattr(os, "lstat", _lstat)
    with pytest.raises(HTTPException) as ei:
        fs.safe_join(root, short_name)
    assert ei.value.status_code == 404


@pytest.mark.skipif(sys.platform != "win32", reason="8.3 short names of NTFS")
def test_a_real_ntfs_short_name_is_refused(tmp_path):
    import ctypes

    root = tmp_path.resolve()
    f = root / LONG
    f.write_bytes(b"secret")
    buf = ctypes.create_unicode_buffer(1024)
    n = ctypes.windll.kernel32.GetShortPathNameW(str(f), buf, 1024)
    short = os.path.basename(buf.value) if n else ""
    if not short or short.lower() == LONG.lower():
        pytest.skip("this volume makes no 8.3 short names")
    assert os.path.exists(root / short)
    with pytest.raises(HTTPException) as ei:
        fs.safe_join(root, short)
    assert ei.value.status_code == 404


# ─── through the routes ─────────────────────────────────────────────────────
@requires_db
def test_download_by_short_name_is_refused(registry, roots, aliased):  # noqa: F811
    (roots["usb"] / LONG).write_bytes(b"secret")
    with _client() as c:
        r = c.get("/api/files/download", params={"library_id": "removable:E", "path": SHORT})
        assert r.status_code == 404
        r = c.get("/api/files/download", params={"library_id": "removable:E", "path": LONG})
        assert r.status_code == 404           # by name, as before
    assert (roots["usb"] / LONG).read_bytes() == b"secret"


@requires_db
def test_upload_stream_replace_by_short_name_is_refused(registry, roots, aliased):  # noqa: F811
    (roots["music"] / LONG).write_bytes(b"secret")
    with _client() as c:
        r = c.post(
            "/api/files/upload-stream",
            params={"library_id": "core:music", "rel_path": SHORT, "path": "", "device_id": "dev-test",
                    "on_conflict": "replace"},
            content=b"overwritten",
        )
    assert r.status_code == 404, r.text
    assert (roots["music"] / LONG).read_bytes() == b"secret"


@requires_db
def test_upload_check_does_not_report_a_file_reached_through_a_folders_short_name(
        registry, roots, monkeypatch):  # noqa: F811
    """Security round 8f, Info 2: every segment is judged, not only the last."""
    long_dir, short_dir = "Holiday Recordings", "HOLIDA~1"
    folder = roots["music"] / long_dir
    folder.mkdir()
    (folder / "a.mp3").write_bytes(b"x")
    real_lstat, real_stat = os.lstat, os.stat

    def _swap(p):
        return os.fspath(p).replace(short_dir, long_dir)

    monkeypatch.setattr(os, "lstat", lambda p, *a, **k: real_lstat(_swap(p), *a, **k))
    monkeypatch.setattr(os, "stat", lambda p, *a, **k: real_stat(_swap(p), *a, **k))
    real_scandir = os.scandir
    # Listing the folder by its short name works too (it is the folder).
    monkeypatch.setattr(os, "scandir", lambda p=".": real_scandir(_swap(p)))
    with _client() as c:
        r = c.post("/api/files/upload-check", json={
            "library_id": "core:music", "path": "", "device_id": "dev-test",
            "rel_paths": [f"{short_dir}/a.mp3", f"{long_dir}/a.mp3"]})
    assert r.status_code == 200, r.text
    assert r.json()["existing"] == [f"{long_dir}/a.mp3"]
