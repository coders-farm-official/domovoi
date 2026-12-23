"""Phone backup (1.6.0, V101, web/backend/api/phone_backup.py).

Pins: who may back up (a paired phone's own key, at home: not a guest, a
browser, a shared screen, an ownerless phone or the away path); the
chunked upload and its resume; the sha256 check; dedupe (a person's own
copy linked without an upload, the household's linked after one); the
per-person limit (its stored default, the admin's change, the message);
the disk reserve; path traversal in folder and file names; the size caps;
an earlier version kept; a file deleted on the house is backed up again;
videos to the Videos folder and everything else to Pictures (V109), each
listed once on the Videos page and never as a photo.
"""

from __future__ import annotations

import collections
import hashlib
import os
import threading
import types
import uuid

import pytest
from sqlalchemy import text

from domovoi import chat_access
from domovoi.config import settings as core_settings
from domovoi.db.session import session_scope
from domovoi.tests.auth_testkit import (
    HEADER,
    _db,  # noqa: F401 — fixture
    bearer,
    claim_admin_with_cookie,
    db_device_token,
    web_client,
)
from domovoi.tests.conftest import requires_db
from web.backend.api import phone_backup as pb

RW = {"X-Requested-With": "domovoi-tests"}
KEY = chat_access.DEVICE_KEY_HEADER
GiB = 1024 ** 3
Usage = collections.namedtuple("Usage", "total used free")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ═══ DB-free: names, sizes, the message ═══════════════════════════════════


def test_the_limit_message_names_who_can_change_it() -> None:
    assert pb.limit_message(50 * GiB) == (
        "You've reached your 50 GB phone backup limit. An admin can change it in "
        "Settings → Household → People.")
    assert pb.fmt_size(int(1.5 * GiB)) == "1.5 GB"
    assert pb.fmt_size(300 * 1024 ** 2) == "300 MB"


@pytest.mark.parametrize("raw", ["../../etc", "a/b\\c", "..", "  .. ", "con", "C:evil", ".ssh", "x" * 300, ""])
def test_a_folder_name_never_leaves_its_place(raw: str) -> None:
    name = pb.clean_dir_name(raw, "Folder")
    assert "/" not in name and "\\" not in name and ":" not in name
    assert name not in ("", ".", "..") and len(name) <= 60
    from web.backend.api.files import upload_segment_problem

    assert upload_segment_problem(name) is None


@pytest.mark.parametrize("rel", ["../x.jpg", "a/../../b.jpg", "/abs.jpg", "C:/x.jpg", "a//b.jpg", ".ssh/id_rsa",
                                 "a/./b.jpg", "nul.txt", "a\\..\\b.jpg", "x\x00.jpg", "a/" * 30 + "b.jpg"])
def test_a_bad_file_path_is_refused(rel: str) -> None:
    assert pb.rel_problem(rel) is not None


def test_the_default_limit_is_the_smaller_of_50gb_and_a_tenth(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(pb, "_disk_usage", lambda p: Usage(2000 * GiB, 0, 1000 * GiB))
    assert pb.default_limit(tmp_path) == 50 * GiB
    monkeypatch.setattr(pb, "_disk_usage", lambda p: Usage(400 * GiB, 0, 200 * GiB))
    assert pb.default_limit(tmp_path) == 20 * GiB
    assert pb.reserve_bytes(40 * GiB) == 5 * GiB and pb.reserve_bytes(1000 * GiB) == 50 * GiB


# ═══ DB-backed ════════════════════════════════════════════════════════════


@pytest.fixture
def house(tmp_path_factory, monkeypatch):
    """A Pictures folder and a Videos folder of its own (side by side, as
    on a house: :func:`videos_of`) and a roomy fake disk."""
    pics = tmp_path_factory.mktemp("house") / "Pictures"
    pics.mkdir()
    (pics.parent / "Videos").mkdir()
    monkeypatch.setattr(core_settings, "pictures_dir", str(pics))
    monkeypatch.setattr(core_settings, "videos_dir", str(pics.parent / "Videos"))
    disk = {"free": 1000 * GiB, "total": 2000 * GiB}
    monkeypatch.setattr(pb, "_disk_usage", lambda p: Usage(disk["total"], 0, disk["free"]))
    pb._RATE.clear()
    pb._RECONCILED.clear()
    pb._HASHERS.clear()
    return pics.resolve(), disk


def videos_of(pics):
    return pics.parent / "Videos"


async def _claimed(c):
    token, _cookie = await claim_admin_with_cookie(c)
    c.cookies.clear()
    base = {**RW, HEADER: await db_device_token()}
    return base, {**base, **bearer(token)}


async def _phone(c, base, person: str | None = "Sam", name: str = "Pixel 8") -> dict:
    dev = f"android-{uuid.uuid4().hex[:10]}"
    r = await c.post("/api/devices/register", json={"device_id": dev, "want_device_key": True, "name": name},
                     headers=base)
    assert r.status_code == 200, r.text
    key = r.json()["device_key"]
    c.cookies.clear()
    pid = None
    async with session_scope() as s:
        await s.execute(text("UPDATE devices SET name = :n WHERE device_id = :d"), {"n": name, "d": dev})
        if person:
            pid = (await s.execute(text("INSERT INTO people (name) VALUES (:n) RETURNING id"),
                                   {"n": person})).scalar_one()
            await s.execute(text("UPDATE devices SET owner_person_id = :p WHERE device_id = :d"),
                            {"p": pid, "d": dev})
    return {"h": {**base, KEY: key}, "id": dev, "person_id": pid, "key": key}


async def _folder(c, phone, key="camera", label="Camera") -> int:
    r = await c.post("/api/phone-backup/folders", json={"key": key, "label": label}, headers=phone["h"])
    assert r.status_code == 200, r.text
    return r.json()["id"]


async def _upload(c, phone, folder: int, path: str, data: bytes, *, mtime_ms: int | None = None,
                  chunk: int = 7) -> dict:
    r = await c.post("/api/phone-backup/uploads", json={
        "folder_id": folder, "path": path, "size": len(data), "sha256": sha(data), "mtime_ms": mtime_ms},
        headers=phone["h"])
    assert r.status_code == 200, r.text
    uid, got = r.json()["upload_id"], r.json()["received"]
    while got < len(data):
        r = await c.put(f"/api/phone-backup/uploads/{uid}", params={"offset": got},
                        content=data[got:got + chunk],
                        headers={**phone["h"], "Content-Type": "application/octet-stream"})
        assert r.status_code == 200, r.text
        got = r.json()["received"]
    r = await c.post(f"/api/phone-backup/uploads/{uid}/finish", headers=phone["h"])
    assert r.status_code == 200, r.text
    return r.json()


@requires_db
@pytest.mark.asyncio
async def test_a_paired_phone_backs_up_a_folder(_db, db_session, house) -> None:
    pics, _ = house
    async with web_client() as c:
        base, _admin = await _claimed(c)
        phone = await _phone(c, base)
        st = await c.get("/api/phone-backup/status", headers=phone["h"])
        assert st.status_code == 200, st.text
        body = st.json()
        assert body["person"]["name"] == "Sam" and body["used_bytes"] == 0
        assert body["limit_bytes"] == 50 * GiB and body["limit_set_by"] == "default"
        assert body["house_disk"]["free_bytes"] == 1000 * GiB
        assert body["house_path"] == "Pictures › Phone backups › Sam › Pixel 8"
        folder = await _folder(c, phone)
        data = b"a photo, really" * 3
        r = await c.post("/api/phone-backup/check", json={"folder_id": folder, "files": [
            {"path": "2024/IMG_1.jpg", "size": len(data), "sha256": sha(data)}]}, headers=phone["h"])
        assert r.json()["files"][0]["status"] == "upload"
        done = await _upload(c, phone, folder, "2024/IMG_1.jpg", data, mtime_ms=1_600_000_000_000)
        assert done["stored"] == "Phone backups/Sam/Pixel 8/Camera/2024/IMG_1.jpg"
        stored = pics / done["stored"]
        assert stored.read_bytes() == data
        assert int(stored.stat().st_mtime) == 1_600_000_000          # the phone's time kept
        r = await c.post("/api/phone-backup/check", json={"folder_id": folder, "files": [
            {"path": "2024/IMG_1.jpg", "size": len(data), "sha256": sha(data)}]}, headers=phone["h"])
        assert r.json()["files"][0]["status"] == "have"
        assert r.json()["used_bytes"] == len(data)
        # Nothing left staged.
        assert list((pics / "Phone backups" / pb.STAGING_DIR).iterdir()) == []
        # The household view (a keyless household caller reads it; can't change limits).
        r = await c.get("/api/phone-backup/people", headers=base)
        assert r.status_code == 200
        sam = next(p for p in r.json()["people"] if p["name"] == "Sam")
        assert sam["used_bytes"] == len(data) and sam["phones"][0]["folders"][0]["files"] == 1
        assert r.json()["can_change_limits"] is False


@requires_db
@pytest.mark.asyncio
async def test_who_may_back_up(_db, db_session, house) -> None:
    async with web_client() as c:
        base, admin = await _claimed(c)
        phone = await _phone(c, base)
        url = "/api/phone-backup/status"
        # A guest: no household token, even holding a phone's key.
        assert (await c.get(url, headers={**RW, KEY: phone["key"]})).status_code == 401
        # The household token without a device key.
        r = await c.get(url, headers=base)
        assert r.status_code == 403 and r.json()["code"] == "not_paired"
        # An admin Bearer alone is not a phone either.
        assert (await c.get(url, headers=admin)).json()["code"] == "not_paired"
        # A wrong key.
        assert (await c.get(url, headers={**base, KEY: "nope"})).json()["code"] == "not_paired"
        # A browser's key cookie.
        c.cookies.set(chat_access.DEVICE_KEY_COOKIE, phone["key"])
        r = await c.get(url, headers=base)
        c.cookies.clear()
        assert r.status_code == 403 and r.json()["code"] == "phones_only"
        # The away path (a request the away bridge built names its device in headers/state).
        r = await c.get(url, headers={**phone["h"], chat_access.AWAY_DEVICE_HEADER: phone["id"]})
        assert r.status_code == 403 and r.json()["code"] == "away"
        assert "only at home" in r.json()["detail"]
        # A phone nobody owns.
        nobody = await _phone(c, base, person=None)
        r = await c.get(url, headers=nobody["h"])
        assert r.status_code == 409 and r.json()["code"] == "no_owner"
        # A shared screen.
        tablet = await _phone(c, base, person="Alex", name="Hall tablet")
        r = await c.patch(f"/api/devices/{tablet['id']}/shared-screen", json={"shared_screen": True}, headers=admin)
        assert r.status_code == 200, r.text
        r = await c.get(url, headers=tablet["h"])
        assert r.status_code == 403 and r.json()["code"] == "shared_screen"
        # The paired phone itself.
        assert (await c.get(url, headers=phone["h"])).status_code == 200
        # Another phone can't use this phone's folder or upload.
        folder = await _folder(c, phone)
        other = await _phone(c, base, person="Alex", name="Moto")
        r = await c.post("/api/phone-backup/check", json={"folder_id": folder, "files": [
            {"path": "a.jpg", "size": 1, "sha256": sha(b"x")}]}, headers=other["h"])
        assert r.status_code == 404 and r.json()["code"] == "no_folder"
        r = await c.post("/api/phone-backup/uploads", json={
            "folder_id": folder, "path": "a.jpg", "size": 1, "sha256": sha(b"x")}, headers=phone["h"])
        uid = r.json()["upload_id"]
        r = await c.put(f"/api/phone-backup/uploads/{uid}", params={"offset": 0}, content=b"x", headers=other["h"])
        assert r.status_code == 404
        # Writes need X-Requested-With (WEB-6), as every app call has.
        no_rw = {k: v for k, v in phone["h"].items() if k != "X-Requested-With"}
        async with web_client(headers={}) as bare:
            r = await bare.post("/api/phone-backup/folders", json={"key": "k", "label": "L"}, headers=no_rw)
        assert r.status_code == 403


@requires_db
@pytest.mark.asyncio
async def test_an_upload_resumes_where_it_stopped(_db, db_session, house) -> None:
    pics, _ = house
    data = os.urandom(50)
    async with web_client() as c:
        base, _ = await _claimed(c)
        phone = await _phone(c, base)
        folder = await _folder(c, phone)
        spec = {"folder_id": folder, "path": "VID_1.mp4", "size": len(data), "sha256": sha(data)}
        uid = (await c.post("/api/phone-backup/uploads", json=spec, headers=phone["h"])).json()["upload_id"]
        r = await c.put(f"/api/phone-backup/uploads/{uid}", params={"offset": 0}, content=data[:20], headers=phone["h"])
        assert r.json()["received"] == 20
        # The phone lost track: asking again answers the same upload.
        again = (await c.post("/api/phone-backup/uploads", json=spec, headers=phone["h"])).json()
        assert again["upload_id"] == uid and again["received"] == 20 and again["resumed"] is True
        assert (await c.get(f"/api/phone-backup/uploads/{uid}", headers=phone["h"])).json()["received"] == 20
        # A chunk from the wrong place.
        r = await c.put(f"/api/phone-backup/uploads/{uid}", params={"offset": 10}, content=data[10:30],
                        headers=phone["h"])
        assert r.status_code == 409 and r.json()["received"] == 20
        # Finishing early.
        r = await c.post(f"/api/phone-backup/uploads/{uid}/finish", headers=phone["h"])
        assert r.status_code == 409 and r.json()["code"] == "not_complete"
        # The running hash is lost (a restart): finish reads the file instead.
        pb._HASHERS.clear()
        await c.put(f"/api/phone-backup/uploads/{uid}", params={"offset": 20}, content=data[20:], headers=phone["h"])
        r = await c.post(f"/api/phone-backup/uploads/{uid}/finish", headers=phone["h"])
        assert r.status_code == 200, r.text
        assert r.json()["library"] == "videos"
        assert (videos_of(pics) / r.json()["stored"]).read_bytes() == data
        assert list((videos_of(pics) / "Phone backups" / pb.STAGING_DIR).iterdir()) == []
        # A chunk past the end of the file.
        uid2 = (await c.post("/api/phone-backup/uploads", json={**spec, "path": "b.bin"},
                             headers=phone["h"])).json()["upload_id"]
        r = await c.put(f"/api/phone-backup/uploads/{uid2}", params={"offset": 0}, content=data + b"!",
                        headers=phone["h"])
        assert r.status_code == 413
        # Cancelled: gone, and its bytes too.
        assert (await c.delete(f"/api/phone-backup/uploads/{uid2}", headers=phone["h"])).status_code == 200
        assert (await c.get(f"/api/phone-backup/uploads/{uid2}", headers=phone["h"])).status_code == 404
        assert list((pics / "Phone backups" / pb.STAGING_DIR).iterdir()) == []


@requires_db
@pytest.mark.asyncio
async def test_a_damaged_upload_is_not_kept(_db, db_session, house) -> None:
    pics, _ = house
    async with web_client() as c:
        base, _ = await _claimed(c)
        phone = await _phone(c, base)
        folder = await _folder(c, phone)
        uid = (await c.post("/api/phone-backup/uploads", json={
            "folder_id": folder, "path": "a.jpg", "size": 4, "sha256": sha(b"good")},
            headers=phone["h"])).json()["upload_id"]
        await c.put(f"/api/phone-backup/uploads/{uid}", params={"offset": 0}, content=b"evil", headers=phone["h"])
        r = await c.post(f"/api/phone-backup/uploads/{uid}/finish", headers=phone["h"])
        assert r.status_code == 422 and r.json()["code"] == "hash_mismatch"
        assert not (pics / "Phone backups/Sam/Pixel 8/Camera/a.jpg").exists()
        assert list((pics / "Phone backups" / pb.STAGING_DIR).iterdir()) == []


@requires_db
@pytest.mark.asyncio
async def test_the_same_bytes_are_stored_once(_db, db_session, house) -> None:
    pics, _ = house
    data = os.urandom(64)
    async with web_client() as c:
        base, _ = await _claimed(c)
        sam = await _phone(c, base)
        cam = await _folder(c, sam)
        first = await _upload(c, sam, cam, "IMG_1.jpg", data)
        # The same photo in another of Sam's folders: linked, no upload.
        wa = await _folder(c, sam, key="whatsapp", label="WhatsApp Images")
        r = await c.post("/api/phone-backup/check", json={"folder_id": wa, "files": [
            {"path": "IMG-2024.jpg", "size": len(data), "sha256": sha(data)}]}, headers=sam["h"])
        assert r.json()["files"][0]["status"] == "linked"
        assert r.json()["used_bytes"] == len(data)          # counted once
        linked = pics / "Phone backups/Sam/Pixel 8/WhatsApp Images/IMG-2024.jpg"
        assert linked.read_bytes() == data
        assert linked.stat().st_ino == (pics / first["stored"]).stat().st_ino
        # Another person's phone with the same bytes still uploads them (it
        # learns nothing), and the house keeps one copy on disk.
        alex = await _phone(c, base, person="Alex", name="Moto")
        af = await _folder(c, alex)
        r = await c.post("/api/phone-backup/check", json={"folder_id": af, "files": [
            {"path": "same.jpg", "size": len(data), "sha256": sha(data)}]}, headers=alex["h"])
        assert r.json()["files"][0]["status"] == "upload"
        theirs = await _upload(c, alex, af, "same.jpg", data)
        assert (pics / theirs["stored"]).stat().st_ino == (pics / first["stored"]).stat().st_ino
        assert theirs["used_bytes"] == len(data)            # it counts for Alex too


@requires_db
@pytest.mark.asyncio
async def test_the_limit(_db, db_session, house) -> None:
    pics, disk = house
    disk["free"] = 200 * GiB
    async with web_client() as c:
        base, admin = await _claimed(c)
        phone = await _phone(c, base)
        st = (await c.get("/api/phone-backup/status", headers=phone["h"])).json()
        assert st["limit_bytes"] == 20 * GiB                 # a tenth of the free space
        disk["free"] = 900 * GiB                             # stored, never recomputed silently
        assert (await c.get("/api/phone-backup/status", headers=phone["h"])).json()["limit_bytes"] == 20 * GiB
        # Only an admin changes it.
        url = f"/api/phone-backup/people/{phone['person_id']}/limit"
        assert (await c.put(url, json={"limit_bytes": 10}, headers=base)).status_code in (401, 403)
        r = await c.put(url, json={"limit_bytes": 100}, headers=admin)
        assert r.status_code == 200 and r.json()["limit_set_by"] == "admin"
        folder = await _folder(c, phone)
        await _upload(c, phone, folder, "a.jpg", b"x" * 60)
        r = await c.post("/api/phone-backup/uploads", json={
            "folder_id": folder, "path": "b.jpg", "size": 60, "sha256": sha(b"y" * 60)}, headers=phone["h"])
        assert r.status_code == 403
        body = r.json()
        assert body["code"] == "limit_reached" and body["changed_by"] == "admin"
        assert body["detail"] == ("You've reached your 1 MB phone backup limit. An admin can change it in "
                                  "Settings → Household → People.")
        # Open uploads count too: two 30-byte files fit 40 bytes left only once.
        ok = await c.post("/api/phone-backup/uploads", json={
            "folder_id": folder, "path": "c.jpg", "size": 30, "sha256": sha(b"c" * 30)}, headers=phone["h"])
        assert ok.status_code == 200
        r = await c.post("/api/phone-backup/uploads", json={
            "folder_id": folder, "path": "d.jpg", "size": 30, "sha256": sha(b"d" * 30)}, headers=phone["h"])
        assert r.json()["code"] == "limit_reached"
        # Bytes the person already has don't count again.
        r = await c.post("/api/phone-backup/uploads", json={
            "folder_id": folder, "path": "copy.jpg", "size": 60, "sha256": sha(b"x" * 60)}, headers=phone["h"])
        assert r.status_code == 200
        # Back to the default (computed now).
        r = await c.put(url, json={"limit_bytes": None}, headers=admin)
        assert r.json()["limit_bytes"] == 50 * GiB and r.json()["limit_set_by"] == "default"
        people = (await c.get("/api/phone-backup/people", headers=admin)).json()
        assert people["can_change_limits"] is True


@requires_db
@pytest.mark.asyncio
async def test_the_house_keeps_a_reserve(_db, db_session, house) -> None:
    _, disk = house
    async with web_client() as c:
        base, _ = await _claimed(c)
        phone = await _phone(c, base)
        folder = await _folder(c, phone)
        disk["total"] = 50 * GiB                             # the reserve is 5 GB
        disk["free"] = 5 * GiB + 10                          # just over it
        r = await c.post("/api/phone-backup/uploads", json={
            "folder_id": folder, "path": "big.mp4", "size": 100, "sha256": sha(b"q")}, headers=phone["h"])
        assert r.status_code == 507 and r.json()["code"] == "house_full"
        disk["free"] = 6 * GiB
        uid = (await c.post("/api/phone-backup/uploads", json={
            "folder_id": folder, "path": "big.mp4", "size": 100, "sha256": sha(b"q")},
            headers=phone["h"])).json()["upload_id"]
        disk["free"] = 5 * GiB                               # filled up meanwhile
        r = await c.put(f"/api/phone-backup/uploads/{uid}", params={"offset": 0}, content=b"z" * 10,
                        headers=phone["h"])
        assert r.status_code == 507


@requires_db
@pytest.mark.asyncio
async def test_names_and_sizes(_db, db_session, house, monkeypatch) -> None:
    pics, _ = house
    async with web_client() as c:
        base, _ = await _claimed(c)
        phone = await _phone(c, base, person="../../Sam", name="..\\Pixel:8")
        folder = await _folder(c, phone, key="x", label="../../../etc")
        st = (await c.get("/api/phone-backup/status", headers=phone["h"])).json()
        where = st["folders"][0]["house_path"]
        assert where == "Pictures › Phone backups › Sam › Pixel 8 › etc"
        made = [p for p in (pics / "Phone backups").rglob("*") if p.is_dir() and p.name != pb.STAGING_DIR]
        for p in made:
            p.resolve().relative_to(pics / "Phone backups")      # nothing outside
        bad = ["../x.jpg", "a/../../x.jpg", "/etc/passwd", "C:/x.jpg", ".ssh/id_rsa", "con.txt"]
        r = await c.post("/api/phone-backup/check", json={"folder_id": folder, "files": [
            {"path": b, "size": 1, "sha256": sha(b"1")} for b in bad]}, headers=phone["h"])
        assert [f["status"] for f in r.json()["files"]] == ["refused"] * len(bad)
        for b in bad:
            r = await c.post("/api/phone-backup/uploads", json={
                "folder_id": folder, "path": b, "size": 1, "sha256": sha(b"1")}, headers=phone["h"])
            assert r.status_code == 400 and r.json()["code"] == "bad_name", b
        # Too big for one file.
        huge = pb.MAX_FILE_BYTES + 1
        r = await c.post("/api/phone-backup/check", json={"folder_id": folder, "files": [
            {"path": "huge.mp4", "size": huge, "sha256": sha(b"h")}]}, headers=phone["h"])
        assert r.json()["files"][0]["code"] == "too_big"
        r = await c.post("/api/phone-backup/uploads", json={
            "folder_id": folder, "path": "huge.mp4", "size": huge, "sha256": sha(b"h")}, headers=phone["h"])
        assert r.status_code == 413 and r.json()["code"] == "too_big"
        # A chunk bigger than a chunk may be is refused before it is read.
        uid = (await c.post("/api/phone-backup/uploads", json={
            "folder_id": folder, "path": "ok.bin", "size": 100, "sha256": sha(b"o")},
            headers=phone["h"])).json()["upload_id"]
        monkeypatch.setattr(pb, "CHUNK_MAX", 8)
        r = await c.put(f"/api/phone-backup/uploads/{uid}", params={"offset": 0}, content=b"z" * 9,
                        headers=phone["h"])
        assert r.status_code == 413
        # The route's body cap sits in both middlewares.
        from domovoi import transport_guard
        from web.backend import middleware

        assert transport_guard.body_limit_for(f"/api/phone-backup/uploads/{uid}") < 17 * 1024 ** 2
        assert middleware.body_limit_for(f"/api/phone-backup/uploads/{uid}") < 17 * 1024 ** 2
        # At most MAX_OPEN_UPLOADS open at once.
        for i in range(pb.MAX_OPEN_UPLOADS):
            await c.post("/api/phone-backup/uploads", json={
                "folder_id": folder, "path": f"n{i}.bin", "size": 1, "sha256": sha(bytes([i]))}, headers=phone["h"])
        r = await c.post("/api/phone-backup/uploads", json={
            "folder_id": folder, "path": "last.bin", "size": 1, "sha256": sha(b"L")}, headers=phone["h"])
        assert r.status_code == 429 and r.json()["code"] == "too_many_uploads"


@requires_db
@pytest.mark.asyncio
async def test_a_changed_file_keeps_its_earlier_version(_db, db_session, house) -> None:
    pics, _ = house
    async with web_client() as c:
        base, _ = await _claimed(c)
        phone = await _phone(c, base)
        folder = await _folder(c, phone)
        await _upload(c, phone, folder, "notes.txt", b"version one")
        done = await _upload(c, phone, folder, "notes.txt", b"version two!")
        assert done["kept_earlier"] is True
        place = pics / "Phone backups/Sam/Pixel 8/Camera"
        assert (place / "notes.txt").read_bytes() == b"version two!"
        assert (place / "notes (earlier).txt").read_bytes() == b"version one"
        assert done["used_bytes"] == len(b"version one") + len(b"version two!")


@requires_db
@pytest.mark.asyncio
async def test_a_file_deleted_on_the_house_is_backed_up_again(_db, db_session, house) -> None:
    pics, _ = house
    async with web_client() as c:
        base, _ = await _claimed(c)
        phone = await _phone(c, base)
        folder = await _folder(c, phone)
        done = await _upload(c, phone, folder, "a.jpg", b"abc")
        (pics / done["stored"]).unlink()
        await pb.reconcile(phone["person_id"], force=True)
        r = await c.post("/api/phone-backup/check", json={"folder_id": folder, "files": [
            {"path": "a.jpg", "size": 3, "sha256": sha(b"abc")}]}, headers=phone["h"])
        assert r.json()["files"][0]["status"] == "upload" and r.json()["used_bytes"] == 0
        # A file replaced by hand (other bytes, same name) is not taken for the backup either.
        done = await _upload(c, phone, folder, "a.jpg", b"abc")
        (pics / done["stored"]).write_bytes(b"xyz")
        r = await c.post("/api/phone-backup/check", json={"folder_id": folder, "files": [
            {"path": "a.jpg", "size": 3, "sha256": sha(b"abc")}]}, headers=phone["h"])
        assert r.json()["files"][0]["status"] == "upload"


# ═══ Videos to Videos, everything else to Pictures (owner, 2026-12-07) ═════


def test_a_video_is_what_the_media_catalogue_calls_one() -> None:
    from domovoi.media_understanding import catalog

    for ext in catalog.VIDEO_EXTENSIONS:
        assert pb.library_for(f"2024/clip{ext}") == "videos", ext
        assert pb.library_for(f"CLIP{ext.upper()}") == "videos", ext
    for name in ("IMG_1.jpg", "IMG_2.HEIC", "shot.png", "notes.txt", "voice.m4a", "noext", "a.mp4/b.jpg"):
        assert pb.library_for(name) == "pictures", name


@requires_db
@pytest.mark.asyncio
async def test_videos_go_to_videos_and_photos_to_pictures(_db, db_session, house) -> None:
    pics, _ = house
    vids = videos_of(pics)
    photo, video, note = b"a photo" * 5, os.urandom(70), b"a note"
    async with web_client() as c:
        base, _ = await _claimed(c)
        phone = await _phone(c, base)
        st = (await c.get("/api/phone-backup/status", headers=phone["h"])).json()
        assert st["house_path"] == "Pictures › Phone backups › Sam › Pixel 8"
        assert st["videos_house_path"] == "Videos › Phone backups › Sam › Pixel 8"
        folder = await _folder(c, phone)
        r = await c.post("/api/phone-backup/check", json={"folder_id": folder, "files": [
            {"path": "IMG_1.jpg", "size": len(photo), "sha256": sha(photo)},
            {"path": "VID_1.mp4", "size": len(video), "sha256": sha(video)}]}, headers=phone["h"])
        assert [f["status"] for f in r.json()["files"]] == ["upload", "upload"]
        p = await _upload(c, phone, folder, "IMG_1.jpg", photo)
        v = await _upload(c, phone, folder, "2024/VID_1.mp4", video)
        n = await _upload(c, phone, folder, "notes.txt", note)
        assert (p["library"], p["stored"]) == ("pictures", "Phone backups/Sam/Pixel 8/Camera/IMG_1.jpg")
        assert (v["library"], v["stored"]) == ("videos", "Phone backups/Sam/Pixel 8/Camera/2024/VID_1.mp4")
        assert v["house_path"] == "Videos › Phone backups › Sam › Pixel 8 › Camera › 2024 › VID_1.mp4"
        assert n["library"] == "pictures"
        assert (pics / p["stored"]).read_bytes() == photo and (vids / v["stored"]).read_bytes() == video
        assert not (pics / v["stored"]).exists() and not (vids / p["stored"]).exists()
        # The limit counts both folders together.
        assert n["used_bytes"] == len(photo) + len(video) + len(note)
        r = await c.post("/api/phone-backup/check", json={"folder_id": folder, "files": [
            {"path": "2024/VID_1.mp4", "size": len(video), "sha256": sha(video)}]}, headers=phone["h"])
        assert r.json()["files"][0]["status"] == "have"
        # Nothing left staged in either.
        for root in (pics, vids):
            assert list((root / "Phone backups" / pb.STAGING_DIR).iterdir()) == []
        # The same video in another of Sam's folders: linked in Videos, no upload.
        wa = await _folder(c, phone, key="whatsapp", label="WhatsApp Video")
        r = await c.post("/api/phone-backup/check", json={"folder_id": wa, "files": [
            {"path": "VID-2024.mp4", "size": len(video), "sha256": sha(video)}]}, headers=phone["h"])
        assert r.json()["files"][0]["status"] == "linked"
        linked = vids / "Phone backups/Sam/Pixel 8/WhatsApp Video/VID-2024.mp4"
        assert linked.stat().st_ino == (vids / v["stored"]).stat().st_ino
        assert r.json()["used_bytes"] == len(photo) + len(video) + len(note)     # counted once
        # Another person's same video: uploaded, stored once on disk (a hard link).
        alex = await _phone(c, base, person="Alex", name="Moto")
        theirs = await _upload(c, alex, await _folder(c, alex), "same.mov", video)
        assert theirs["library"] == "videos"
        assert (vids / theirs["stored"]).stat().st_ino == (vids / v["stored"]).stat().st_ino
        # A changed video keeps its earlier version, beside it in Videos.
        again = await _upload(c, phone, folder, "2024/VID_1.mp4", video + b"!")
        assert again["kept_earlier"] is True
        place = vids / "Phone backups/Sam/Pixel 8/Camera/2024"
        assert (place / "VID_1 (earlier).mp4").read_bytes() == video
        assert again["used_bytes"] == len(photo) + 2 * len(video) + 1 + len(note)
        # A video deleted on the house is backed up again.
        (vids / theirs["stored"]).unlink()
        await pb.reconcile(alex["person_id"], force=True)
        r = await c.post("/api/phone-backup/check", json={"folder_id": await _folder(c, alex), "files": [
            {"path": "same.mov", "size": len(video), "sha256": sha(video)}]}, headers=alex["h"])
        assert r.json()["files"][0]["status"] == "upload"
        # The household view names both places.
        people = (await c.get("/api/phone-backup/people", headers=base)).json()
        sam = next(x for x in people["people"] if x["name"] == "Sam")
        assert sam["phones"][0]["videos_house_path"] == "Videos › Phone backups › Sam › Pixel 8"
        assert people["videos_files_library"] == "core:videos"


@requires_db
@pytest.mark.asyncio
async def test_no_videos_folder_refuses_videos_plainly(_db, db_session, house, monkeypatch) -> None:
    pics, _ = house
    monkeypatch.setattr(core_settings, "videos_dir", str(pics.parent / "nowhere"))
    async with web_client() as c:
        base, _ = await _claimed(c)
        phone = await _phone(c, base)
        assert (await c.get("/api/phone-backup/status", headers=phone["h"])).json()["videos_house_path"] is None
        folder = await _folder(c, phone)
        r = await c.post("/api/phone-backup/check", json={"folder_id": folder, "files": [
            {"path": "a.jpg", "size": 1, "sha256": sha(b"a")},
            {"path": "b.mp4", "size": 1, "sha256": sha(b"b")}]}, headers=phone["h"])
        got = r.json()["files"]
        assert got[0]["status"] == "upload"
        assert got[1]["status"] == "refused" and got[1]["code"] == "no_videos_folder"
        assert "no Videos folder" in got[1]["detail"]
        r = await c.post("/api/phone-backup/uploads", json={
            "folder_id": folder, "path": "b.mp4", "size": 1, "sha256": sha(b"b")}, headers=phone["h"])
        assert r.status_code == 503 and r.json()["code"] == "no_videos_folder"
        # Never put in Pictures instead.
        assert not list(pics.rglob("b.mp4"))


async def _videos_page(c, headers, monkeypatch, tmp_dir):
    """GET /api/videos/list over the REAL core libraries (no plugins, no
    drives), the rows by (library, rel)."""
    import web.backend.api.videos as videos_api
    from web.backend.api import files_security as fs

    for attr in ("music_dir", "audiobooks_dir", "podcasts_dir", "documents_dir"):
        monkeypatch.setattr(fs.core_settings, attr, str(tmp_dir / "elsewhere" / attr))
    monkeypatch.setattr(videos_api.core_settings, "video_posters_dir", str(tmp_dir / "posters"))

    async def _core():
        return fs.build_core_libraries(fs._allowed_under_config())
    monkeypatch.setattr(videos_api, "build_libraries", _core)
    r = await c.get("/api/videos/list", params={"refresh": "true"}, headers=headers)
    assert r.status_code == 200, r.text
    return [(v["library_id"], v["rel"]) for v in r.json()["videos"]]


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize("layout", ["side_by_side", "videos_inside_pictures", "one_folder"])
async def test_a_backed_up_video_shows_once_and_never_as_a_photo(_db, db_session, house, monkeypatch,
                                                                 layout) -> None:
    from domovoi.media_understanding import catalog

    pics, _ = house
    if layout == "videos_inside_pictures":
        vids = pics / "Videos"
        vids.mkdir()
    elif layout == "one_folder":
        vids = pics
    else:
        vids = videos_of(pics)
    monkeypatch.setattr(core_settings, "videos_dir", str(vids))
    video, photo = os.urandom(40), b"a photo" * 3
    async with web_client() as c:
        base, _ = await _claimed(c)
        phone = await _phone(c, base)
        folder = await _folder(c, phone)
        v = await _upload(c, phone, folder, "VID_1.mp4", video)
        await _upload(c, phone, folder, "IMG_1.jpg", photo)
        assert (vids / v["stored"]).read_bytes() == video
        rows = await _videos_page(c, base, monkeypatch, pics.parent)
    # The Videos page: the video once, from the Videos folder (one folder
    # for both: once, under the first of them).
    mine = [r for r in rows if r[1].endswith("VID_1.mp4")]
    want = "core:pictures" if layout == "one_folder" else "core:videos"
    assert mine == [(want, v["stored"])], rows
    assert not [r for r in rows if r[1].endswith("IMG_1.jpg")]
    # The media catalogue (Photos lists only its images): the video is a
    # video in exactly one library, the photo an image in Pictures.
    libs = catalog.core_libraries(core_settings)
    clip = str((vids / v["stored"]).resolve())
    where = [(lib.id, lib.kind_of("VID_1.mp4")) for lib in libs if clip.startswith(str(lib.root) + os.sep)]
    assert len(where) == 1 and where[0][1] == "video", where
    shot = (pics / "Phone backups/Sam/Pixel 8/Camera/IMG_1.jpg").resolve()
    owners = [lib for lib in libs if str(shot).startswith(str(lib.root) + os.sep)]
    assert [lib.id for lib in owners] == ["core:pictures"] and owners[0].kind_of(shot.name) == "image"


@requires_db
@pytest.mark.asyncio
async def test_a_known_hash_with_another_size_counts_against_the_limit(_db, db_session, house) -> None:
    async with web_client() as c:
        base, admin = await _claimed(c)
        phone = await _phone(c, base)
        await c.put(f"/api/phone-backup/people/{phone['person_id']}/limit", json={"limit_bytes": 100},
                    headers=admin)
        folder = await _folder(c, phone)
        await _upload(c, phone, folder, "a.jpg", b"x" * 60)
        # Same hash, a declared size bigger than the real file: counted, refused.
        r = await c.post("/api/phone-backup/uploads", json={
            "folder_id": folder, "path": "big.jpg", "size": 90, "sha256": sha(b"x" * 60)}, headers=phone["h"])
        assert r.status_code == 403 and r.json()["code"] == "limit_reached"
        # Same hash and same size: still exempt.
        r = await c.post("/api/phone-backup/uploads", json={
            "folder_id": folder, "path": "same.jpg", "size": 60, "sha256": sha(b"x" * 60)}, headers=phone["h"])
        assert r.status_code == 200
        # A mismatched size that fits is accepted, and pending counts it.
        r = await c.post("/api/phone-backup/uploads", json={
            "folder_id": folder, "path": "s.jpg", "size": 30, "sha256": sha(b"x" * 60)}, headers=phone["h"])
        assert r.status_code == 200
        async with session_scope() as s:
            assert await pb.pending_bytes(s, phone["person_id"]) == 30
            assert await pb.person_has_sha(s, phone["person_id"], sha(b"x" * 60), 60)
            assert not await pb.person_has_sha(s, phone["person_id"], sha(b"x" * 60), 30)


@requires_db
@pytest.mark.asyncio
async def test_a_person_has_a_most_files_limit(_db, db_session, house, monkeypatch) -> None:
    pics, _ = house
    monkeypatch.setattr(pb, "MAX_FILES_PER_PERSON", 2)
    data = os.urandom(32)
    async with web_client() as c:
        base, _ = await _claimed(c)
        phone = await _phone(c, base)
        cam = await _folder(c, phone)
        wa = await _folder(c, phone, key="whatsapp", label="WhatsApp Images")
        await _upload(c, phone, cam, "a.jpg", data)
        r = await c.post("/api/phone-backup/check", json={"folder_id": wa, "files": [
            {"path": "b.jpg", "size": len(data), "sha256": sha(data)}]}, headers=phone["h"])
        assert r.json()["files"][0]["status"] == "linked"
        r = await c.post("/api/phone-backup/check", json={"folder_id": wa, "files": [
            {"path": "c.jpg", "size": len(data), "sha256": sha(data)},
            {"path": "b.jpg", "size": len(data), "sha256": sha(data)}]}, headers=phone["h"])
        first, second = r.json()["files"]
        assert first["status"] == "refused" and first["code"] == "limit_reached"
        assert "most files" in first["detail"]
        assert second["status"] == "have"
        assert not (pics / "Phone backups/Sam/Pixel 8/WhatsApp Images/c.jpg").exists()
        r = await c.post("/api/phone-backup/uploads", json={
            "folder_id": cam, "path": "d.jpg", "size": 5, "sha256": sha(b"hello")}, headers=phone["h"])
        assert r.status_code == 403 and r.json()["code"] == "limit_reached"
        # Other bytes for a path already backed up would keep the old ones as
        # an "earlier" row: at the cap that is refused too (R8F-PHONEBAK-2a).
        r = await c.post("/api/phone-backup/uploads", json={
            "folder_id": cam, "path": "a.jpg", "size": 5, "sha256": sha(b"hello")}, headers=phone["h"])
        assert r.status_code == 403 and r.json()["code"] == "limit_reached"
        # And /check can't link the other copy's bytes onto a backed-up path
        # (alternating two hashes on one path made a row and a file each time).
        r = await c.post("/api/phone-backup/check", json={"folder_id": cam, "files": [
            {"path": "a.jpg", "size": 5, "sha256": sha(b"hello")}]}, headers=phone["h"])
        assert r.json()["files"][0]["status"] in ("refused", "upload")
        r = await c.post("/api/phone-backup/check", json={"folder_id": wa, "files": [
            {"path": "b.jpg", "size": 5, "sha256": sha(b"hello")}]}, headers=phone["h"])
        out = r.json()["files"][0]
        assert out["status"] == "refused" and out["code"] == "limit_reached"


# ═══ Round 8 final review: ARCHIVES-2, -8, -9 ═════════════════════════════


def test_files_never_opens_the_staging_folder() -> None:
    """R8M-ARCHIVES-2: the staging folder is not a Files path."""
    from web.backend.api.files import upload_segment_problem
    from web.backend.api.files_security import has_sensitive_segment, is_sensitive_name

    assert is_sensitive_name(pb.STAGING_DIR)
    assert has_sensitive_segment(f"Phone backups/{pb.STAGING_DIR}/abc.part")
    assert upload_segment_problem(pb.STAGING_DIR) is not None


def test_a_part_must_be_a_plain_file_of_the_declared_size(tmp_path) -> None:
    p = tmp_path / "x.part"
    p.write_bytes(b"abcd")
    assert pb._part_is_plain(p, 4)
    assert not pb._part_is_plain(p, 5)
    assert not pb._part_is_plain(tmp_path / "missing", 4)
    assert not pb._part_is_plain(tmp_path, 4)
    os.link(p, tmp_path / "second-name")
    assert not pb._part_is_plain(p, 4)                 # two names: bytes could change through the other


@requires_db
@pytest.mark.asyncio
async def test_bytes_swapped_in_the_staging_file_are_not_vouched_for(_db, db_session, house) -> None:
    """R8M-ARCHIVES-2: ``finish`` trusts the running hash only while the
    part file is the one that was written (its stamp)."""
    pics, _ = house
    good = b"the real photo"
    async with web_client() as c:
        base, _ = await _claimed(c)
        phone = await _phone(c, base)
        folder = await _folder(c, phone)
        r = await c.post("/api/phone-backup/uploads", json={
            "folder_id": folder, "path": "a.jpg", "size": len(good), "sha256": sha(good)}, headers=phone["h"])
        uid = r.json()["upload_id"]
        await c.put(f"/api/phone-backup/uploads/{uid}", params={"offset": 0}, content=good, headers=phone["h"])
        part = pics / "Phone backups" / pb.STAGING_DIR / f"{uid}.part"
        st = part.stat()
        part.write_bytes(b"x" * len(good))             # same size, other bytes
        os.utime(part, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
        r = await c.post(f"/api/phone-backup/uploads/{uid}/finish", headers=phone["h"])
        assert r.status_code == 422 and r.json()["code"] == "hash_mismatch"
        assert not (pics / "Phone backups/Sam/Pixel 8/Camera/a.jpg").exists()


@requires_db
@pytest.mark.asyncio
async def test_a_part_with_a_second_name_is_refused(_db, db_session, house, tmp_path) -> None:
    pics, _ = house
    good = b"the real photo"
    async with web_client() as c:
        base, _ = await _claimed(c)
        phone = await _phone(c, base)
        folder = await _folder(c, phone)
        r = await c.post("/api/phone-backup/uploads", json={
            "folder_id": folder, "path": "a.jpg", "size": len(good), "sha256": sha(good)}, headers=phone["h"])
        uid = r.json()["upload_id"]
        await c.put(f"/api/phone-backup/uploads/{uid}", params={"offset": 0}, content=good, headers=phone["h"])
        part = pics / "Phone backups" / pb.STAGING_DIR / f"{uid}.part"
        os.link(part, tmp_path / "other-name")
        r = await c.post(f"/api/phone-backup/uploads/{uid}/finish", headers=phone["h"])
        assert r.status_code == 422 and r.json()["code"] == "hash_mismatch"


@requires_db
@pytest.mark.asyncio
async def test_an_honest_finish_still_uses_the_running_hash(_db, db_session, house, monkeypatch) -> None:
    good = b"photo bytes" * 5
    reads: list[object] = []
    real = pb._hash_file
    monkeypatch.setattr(pb, "_hash_file", lambda p: reads.append(p) or real(p))
    async with web_client() as c:
        base, _ = await _claimed(c)
        phone = await _phone(c, base)
        folder = await _folder(c, phone)
        await _upload(c, phone, folder, "a.jpg", good)
    assert reads == []


@requires_db
@pytest.mark.asyncio
async def test_no_running_hash_outlives_its_upload(_db, db_session, house) -> None:
    """R8M-ARCHIVES-8: the same content began again with another size."""
    async with web_client() as c:
        base, _ = await _claimed(c)
        phone = await _phone(c, base)
        folder = await _folder(c, phone)
        h = sha(b"same content")
        ids = []
        for size in (12, 13, 12, 13):
            r = await c.post("/api/phone-backup/uploads", json={
                "folder_id": folder, "path": "a.jpg", "size": size, "sha256": h}, headers=phone["h"])
            assert r.status_code == 200, r.text
            ids.append(r.json()["upload_id"])
        assert set(pb._HASHERS) == {ids[-1]}


@requires_db
@pytest.mark.asyncio
async def test_the_sweep_drops_a_running_hash_whose_row_is_gone(_db, db_session, house) -> None:
    async with web_client() as c:
        base, _ = await _claimed(c)
        phone = await _phone(c, base)
        folder = await _folder(c, phone)
        r = await c.post("/api/phone-backup/uploads", json={
            "folder_id": folder, "path": "a.jpg", "size": 3, "sha256": sha(b"abc")}, headers=phone["h"])
        uid = r.json()["upload_id"]
        pb._HASHERS["ghost"] = (hashlib.sha256(), 0, None)
        pb._SWEPT = None
        async with session_scope() as s:
            await pb._drop_stale(s, "nobody", pb.present_roots())
        assert uid in pb._HASHERS and "ghost" not in pb._HASHERS


@requires_db
@pytest.mark.asyncio
async def test_a_file_moved_aside_for_a_case_twin_stays_counted(_db, db_session, house) -> None:
    """R8M-ARCHIVES-9 (only where the disk ignores case)."""
    pics, _ = house
    probe = pics / "CaseProbe"
    probe.write_bytes(b"")
    if not (pics / "caseprobe").exists():
        pytest.skip("this disk tells a.jpg from A.jpg")
    first, second = b"first photo", b"second photo, longer"
    async with web_client() as c:
        base, _ = await _claimed(c)
        phone = await _phone(c, base)
        folder = await _folder(c, phone)
        await _upload(c, phone, folder, "a.jpg", first)
        await _upload(c, phone, folder, "A.jpg", second)
        assert await pb.reconcile(phone["person_id"], force=True) == 0
        async with session_scope() as s:
            rows = (await s.execute(text(
                "SELECT rel_path, stored_rel FROM phone_backup_files WHERE folder_id = :f"),
                {"f": folder})).all()
        by = {r[0]: r[1] for r in rows}
        assert "a.jpg" in by and (pics / by["a.jpg"]).read_bytes() == first
        assert (pics / by["A.jpg"]).read_bytes() == second


@requires_db
@pytest.mark.asyncio
async def test_a_part_replaced_between_chunks_is_read_not_trusted(_db, db_session, house) -> None:
    """R8M-ARCHIVES-2: the running hash goes on only while every chunk went
    into the same file. A part replaced before the LAST chunk (that chunk is
    written into the new file, so its stamp is the one noted) is read at
    finish, and other bytes are refused."""
    pics, _ = house
    good = b"the real photo, two chunks"
    half = len(good) // 2
    async with web_client() as c:
        base, _ = await _claimed(c)
        phone = await _phone(c, base)
        folder = await _folder(c, phone)
        r = await c.post("/api/phone-backup/uploads", json={
            "folder_id": folder, "path": "a.jpg", "size": len(good), "sha256": sha(good)}, headers=phone["h"])
        uid = r.json()["upload_id"]
        await c.put(f"/api/phone-backup/uploads/{uid}", params={"offset": 0}, content=good[:half],
                    headers=phone["h"])
        part = pics / "Phone backups" / pb.STAGING_DIR / f"{uid}.part"
        part.unlink()
        part.write_bytes(b"x" * half)                  # another file at the part's name
        r = await c.put(f"/api/phone-backup/uploads/{uid}", params={"offset": half}, content=good[half:],
                        headers=phone["h"])
        assert r.status_code == 200
        r = await c.post(f"/api/phone-backup/uploads/{uid}/finish", headers=phone["h"])
        assert r.status_code == 422 and r.json()["code"] == "hash_mismatch"
        assert not (pics / "Phone backups/Sam/Pixel 8/Camera/a.jpg").exists()


def test_the_file_moved_into_place_is_the_one_checked(tmp_path) -> None:
    """R8M-ARCHIVES-2 (3): a part swapped between finish's check and the
    move is not placed, and nothing is left at its place."""
    part = tmp_path / "x.part"
    part.write_bytes(b"checked")
    checked = pb.stamp_of(part)
    part.unlink()
    part.write_bytes(b"swapped")
    dest = tmp_path / "a.jpg"
    with pytest.raises(pb._PartChanged):
        pb._move_checked(part, dest, checked)
    assert not dest.exists()
    part.unlink()
    part.write_bytes(b"checked")
    good = pb.stamp_of(part)
    pb._move_checked(part, dest, good)
    assert dest.read_bytes() == b"checked"


# ═══ The disk is never read on the server's loop (the 2026-12-20 freeze) ══


@requires_db
@pytest.mark.asyncio
async def test_a_backup_never_touches_the_disk_on_the_loop(_db, db_session, house, monkeypatch) -> None:
    """disk_usage, lstat, the folder lookup, the listing-cache delete and a
    big chunk's hashing all run in worker threads: one slow call on the
    loop stops the whole server, and the watchdog restarts it."""
    loop_thread = threading.get_ident()
    seen: set[str] = set()
    on_loop: set[str] = set()

    def spy(name, real):
        def wrapper(*args, **kwargs):
            seen.add(name)
            if threading.get_ident() == loop_thread:
                on_loop.add(name)
            return real(*args, **kwargs)
        return wrapper

    class Hasher:
        def __init__(self) -> None:
            self._h = hashlib.sha256()
            self.update = spy("hash", self._h.update)

        def hexdigest(self) -> str:
            return self._h.hexdigest()

    async with web_client() as c:
        base, _admin = await _claimed(c)
        phone = await _phone(c, base)
        monkeypatch.setattr(pb, "HASH_ON_LOOP_MAX", 4)
        monkeypatch.setattr(pb, "hashlib", types.SimpleNamespace(sha256=Hasher))
        monkeypatch.setattr(pb, "_disk_usage", spy("disk_usage", pb._disk_usage))
        monkeypatch.setattr(pb, "stamp_of", spy("lstat", pb.stamp_of))
        monkeypatch.setattr(pb, "core_library", spy("library", pb.core_library))
        monkeypatch.setattr(pb.listing_cache, "invalidate", spy("invalidate", pb.listing_cache.invalidate))
        assert (await c.get("/api/phone-backup/status", headers=phone["h"])).status_code == 200
        folder = await _folder(c, phone)
        data = b"a photo, really" * 3
        await _upload(c, phone, folder, "IMG_1.jpg", data, chunk=16)
        r = await c.post("/api/phone-backup/check", json={"folder_id": folder, "files": [
            {"path": "copy.jpg", "size": len(data), "sha256": sha(data)}]}, headers=phone["h"])
        assert r.json()["files"][0]["status"] == "linked", r.text
        assert (await c.get("/api/phone-backup/people", headers=base)).status_code == 200
    assert seen == {"disk_usage", "lstat", "library", "invalidate", "hash"}
    assert on_loop == set()
