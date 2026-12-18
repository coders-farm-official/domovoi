"""Phone backup of edits (1.6.0, V116; HEIC-ON-PHONE §2b and §6, owner
answers 2026-12-08: Revert removes the edit; only the latest edit counts).

Pins: a new edit takes the place of the phone's own earlier edit with no
"(earlier)" file, only when (a) the name is an edit's, (b) this phone's
backup wrote it with exactly those bytes, (c) nobody changed it on the
house since; the finish checks again and a refused finish leaves the
upload to finish as a plain one; the limit counts the new size less the
replaced edit's, and use counts only the latest edit; a hard link of the
old bytes elsewhere stays; Revert (POST /remove) removes only the phone's
own unchanged edit.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from domovoi.db.session import session_scope
from domovoi.tests.auth_testkit import _db, web_client  # noqa: F401 — fixture
from domovoi.tests.conftest import requires_db
from domovoi.tests.test_phone_backup import _claimed, _folder, _phone, _upload, house, sha  # noqa: F401
from web.backend.api import phone_backup as pb

PLACE = "Phone backups/Sam/Pixel 8/Camera"


def test_an_edit_name_is_a_stem_ending_in_edited_in_any_case() -> None:
    assert pb.is_edit_name("IMG_1-edited.jpg")
    assert pb.is_edit_name("2024/IMG_1-EDITED.JPG")
    assert pb.is_edit_name("IMG_1.HEIC-edited.jpg")         # the collision fallback
    assert not pb.is_edit_name("IMG_1.jpg")
    assert not pb.is_edit_name("IMG_1.HEIC")
    assert not pb.is_edit_name("IMG_1-edited/IMG_1.jpg")    # the last segment's stem only
    assert not pb.is_edit_name("IMG_1-edited.jpg.HEIC")


async def _check(c, phone, folder, path, data, replaces=None) -> dict:
    f = {"path": path, "size": len(data), "sha256": sha(data)}
    if replaces is not None:
        f["replaces_sha256"] = sha(replaces)
    r = await c.post("/api/phone-backup/check", json={"folder_id": folder, "files": [f]}, headers=phone["h"])
    assert r.status_code == 200, r.text
    return r.json()["files"][0]


async def _begin(c, phone, folder, path, data, replaces=None):
    body = {"folder_id": folder, "path": path, "size": len(data), "sha256": sha(data)}
    if replaces is not None:
        body["replaces_sha256"] = sha(replaces)
    return await c.post("/api/phone-backup/uploads", json=body, headers=phone["h"])


async def _send(c, phone, uid, data) -> None:
    r = await c.put(f"/api/phone-backup/uploads/{uid}", params={"offset": 0}, content=data,
                    headers={**phone["h"], "Content-Type": "application/octet-stream"})
    assert r.status_code == 200, r.text


async def _replace(c, phone, folder, path, data, old) -> dict:
    r = await _begin(c, phone, folder, path, data, replaces=old)
    assert r.status_code == 200, r.text
    await _send(c, phone, r.json()["upload_id"], data)
    r = await c.post(f"/api/phone-backup/uploads/{r.json()['upload_id']}/finish", headers=phone["h"])
    assert r.status_code == 200, r.text
    return r.json()


async def _rows(folder: int) -> dict[str, str]:
    async with session_scope() as s:
        return {r[0]: r[1] for r in (await s.execute(text(
            "SELECT rel_path, sha256 FROM phone_backup_files WHERE folder_id = :f"), {"f": folder})).all()}


@requires_db
@pytest.mark.asyncio
async def test_a_new_edit_takes_the_place_of_the_old_one(_db, db_session, house) -> None:
    pics, _ = house
    one, two = b"the first edit" * 3, b"the second edit, longer" * 3
    async with web_client() as c:
        base, _ = await _claimed(c)
        phone = await _phone(c, base)
        folder = await _folder(c, phone)
        await _upload(c, phone, folder, "IMG_1.HEIC", b"the original")
        await _upload(c, phone, folder, "IMG_1.jpg", b"the jpeg copy")
        first = await _upload(c, phone, folder, "IMG_1-edited.jpg", one)
        assert first["replaced"] is False
        # The same bytes backed up again elsewhere by this person: a hard link.
        assert (await _check(c, phone, folder, "kept/elsewhere.jpg", one))["status"] == "linked"
        got = await _check(c, phone, folder, "IMG_1-edited.jpg", two, replaces=one)
        assert got == {"path": "IMG_1-edited.jpg", "status": "upload", "replaces": True}
        done = await _replace(c, phone, folder, "IMG_1-edited.jpg", two, one)
        assert done["replaced"] is True and done["kept_earlier"] is False
        assert done["stored"] == f"{PLACE}/IMG_1-edited.jpg"
        here = pics / PLACE
        assert (here / "IMG_1-edited.jpg").read_bytes() == two
        assert not [p for p in here.iterdir() if "earlier" in p.name]
        # Only this name changed: the linked copy of the old bytes stays.
        assert (here / "kept" / "elsewhere.jpg").read_bytes() == one
        assert (here / "IMG_1.HEIC").read_bytes() == b"the original"
        assert (here / "IMG_1.jpg").read_bytes() == b"the jpeg copy"
        rows = await _rows(folder)
        assert rows["IMG_1-edited.jpg"] == sha(two) and not [k for k in rows if k.startswith("/")]
        # Use: the original, the copy, the new edit, and the old bytes still kept elsewhere.
        want = len(b"the original") + len(b"the jpeg copy") + len(two) + len(one)
        assert done["used_bytes"] == want
        # The new bytes are there now; a third edit replaces the second.
        assert (await _check(c, phone, folder, "IMG_1-edited.jpg", two, replaces=one))["status"] == "have"
        three = b"third"
        done = await _replace(c, phone, folder, "IMG_1-edited.jpg", three, two)
        assert done["replaced"] is True and (here / "IMG_1-edited.jpg").read_bytes() == three
        # Only the latest edit counts (the second is gone from use).
        assert done["used_bytes"] == want - len(two) + len(three)
        # Any case: "-EDITED.JPG" is an edit too.
        await _upload(c, phone, folder, "IMG_2-EDITED.JPG", b"upper one")
        done = await _replace(c, phone, folder, "IMG_2-EDITED.JPG", b"upper two", b"upper one")
        assert done["replaced"] is True


@requires_db
@pytest.mark.asyncio
async def test_a_replace_is_refused_unless_every_condition_holds(_db, db_session, house) -> None:
    pics, _ = house
    async with web_client() as c:
        base, _ = await _claimed(c)
        phone = await _phone(c, base)
        other = await _phone(c, base, person="Alex", name="iPhone")
        folder = await _folder(c, phone)
        theirs = await _folder(c, other)
        await _upload(c, phone, folder, "IMG_1.jpg", b"original")
        await _upload(c, phone, folder, "IMG_1-edited.jpg", b"edit one")

        async def refused(ph, fo, path, data, old, *, status=409) -> None:
            got = await _check(c, ph, fo, path, data, replaces=old)
            assert got["status"] == "refused" and got["code"] == "not_replaceable", got
            assert got["detail"]
            r = await _begin(c, ph, fo, path, data, replaces=old)
            assert r.status_code == status and r.json()["code"] == "not_replaceable", r.text

        # (a) not an edit's name: an original (or a copy) is never replaced.
        await refused(phone, folder, "IMG_1.jpg", b"new bytes", b"original")
        # (b) nothing this phone backed up there, or other bytes than said.
        await refused(phone, folder, "IMG_9-edited.jpg", b"new bytes", b"edit one")
        await refused(phone, folder, "IMG_1-edited.jpg", b"new bytes", b"not what is there")
        # (b) another phone: its own folder has no such edit ...
        await refused(other, theirs, "IMG_1-edited.jpg", b"new bytes", b"edit one")
        # ... and this phone's folder isn't its to address.
        r = await _begin(c, other, folder, "IMG_1-edited.jpg", b"new bytes", replaces=b"edit one")
        assert r.status_code == 404 and r.json()["code"] == "no_folder"
        # (c) changed on the house since (Files, say): kept as it is.
        stored = pics / PLACE / "IMG_1-edited.jpg"
        stored.write_bytes(b"changed by hand")
        await refused(phone, folder, "IMG_1-edited.jpg", b"new bytes", b"edit one")
        assert stored.read_bytes() == b"changed by hand"
        # A bad replaces_sha256 is a bad hash.
        r = await c.post("/api/phone-backup/check", json={"folder_id": folder, "files": [
            {"path": "IMG_1-edited.jpg", "size": 1, "sha256": sha(b"1"), "replaces_sha256": "z" * 64}]},
            headers=phone["h"])
        assert r.json()["files"][0]["code"] == "bad_hash"


@requires_db
@pytest.mark.asyncio
async def test_the_finish_checks_again_and_the_upload_finishes_plainly(_db, db_session, house) -> None:
    pics, _ = house
    async with web_client() as c:
        base, _ = await _claimed(c)
        phone = await _phone(c, base)
        folder = await _folder(c, phone)
        await _upload(c, phone, folder, "IMG_1-edited.jpg", b"edit one")
        new = b"edit two"
        r = await _begin(c, phone, folder, "IMG_1-edited.jpg", new, replaces=b"edit one")
        assert r.status_code == 200, r.text
        uid = r.json()["upload_id"]
        await _send(c, phone, uid, new)
        stored = pics / PLACE / "IMG_1-edited.jpg"
        stored.write_bytes(b"edited in Files meanwhile")       # (c) fails now
        r = await c.post(f"/api/phone-backup/uploads/{uid}/finish", headers=phone["h"])
        assert r.status_code == 409 and r.json()["code"] == "not_replaceable"
        assert stored.read_bytes() == b"edited in Files meanwhile"   # never overwritten silently
        # The upload is still there, whole: sent again without replaces_sha256,
        # it resumes and finishes as a plain upload, keeping the other "(earlier)".
        r = await _begin(c, phone, folder, "IMG_1-edited.jpg", new)
        assert r.status_code == 200 and r.json()["upload_id"] == uid and r.json()["received"] == len(new)
        r = await c.post(f"/api/phone-backup/uploads/{uid}/finish", headers=phone["h"])
        assert r.status_code == 200, r.text
        assert r.json()["replaced"] is False and r.json()["kept_earlier"] is True
        assert stored.read_bytes() == new
        assert (pics / PLACE / "IMG_1-edited (earlier).jpg").read_bytes() == b"edited in Files meanwhile"


@requires_db
@pytest.mark.asyncio
async def test_the_limit_counts_an_edit_less_the_one_it_replaces(_db, db_session, house) -> None:
    async with web_client() as c:
        base, admin = await _claimed(c)
        phone = await _phone(c, base)
        r = await c.put(f"/api/phone-backup/people/{phone['person_id']}/limit", json={"limit_bytes": 100},
                        headers=admin)
        assert r.status_code == 200
        folder = await _folder(c, phone)
        await _upload(c, phone, folder, "IMG_1-edited.jpg", b"o" * 60)
        # 70 more bytes don't fit 40 left ...
        r = await _begin(c, phone, folder, "IMG_2.jpg", b"n" * 70)
        assert r.status_code == 403 and r.json()["code"] == "limit_reached"
        r = await _begin(c, phone, folder, "IMG_1-edited.jpg", b"n" * 70)      # plain: (earlier) kept
        assert r.status_code == 403 and r.json()["code"] == "limit_reached"
        # ... but in the place of the 60-byte edit they do (60 + 70 - 60).
        done = await _replace(c, phone, folder, "IMG_1-edited.jpg", b"n" * 70, b"o" * 60)
        assert done["used_bytes"] == 70
        st = (await c.get("/api/phone-backup/status", headers=phone["h"])).json()
        assert st["used_bytes"] == 70 and st["folders"][0]["files"] == 1


@requires_db
@pytest.mark.asyncio
async def test_revert_removes_only_the_phones_own_unchanged_edit(_db, db_session, house) -> None:
    pics, _ = house
    async with web_client() as c:
        base, _ = await _claimed(c)
        phone = await _phone(c, base)
        other = await _phone(c, base, person="Alex", name="iPhone")
        folder = await _folder(c, phone)
        theirs = await _folder(c, other)
        here = pics / PLACE
        await _upload(c, phone, folder, "IMG_1.HEIC", b"original")
        await _upload(c, phone, folder, "IMG_1.jpg", b"copy")
        await _upload(c, phone, folder, "IMG_1-edited.jpg", b"edit")
        await _upload(c, phone, folder, "IMG_2-edited.jpg", b"edit two")

        async def remove(ph, fo, path, data):
            return await c.post("/api/phone-backup/remove", json={"folder_id": fo, "path": path,
                                                                  "sha256": sha(data)}, headers=ph["h"])

        # Never an original or a copy, even with their right bytes.
        for path, data in (("IMG_1.HEIC", b"original"), ("IMG_1.jpg", b"copy")):
            r = await remove(phone, folder, path, data)
            assert r.status_code == 409 and r.json()["code"] == "not_replaceable"
            assert (here / path).read_bytes() == data
        # Other bytes than the phone backed up there.
        r = await remove(phone, folder, "IMG_1-edited.jpg", b"something else")
        assert r.status_code == 409 and r.json()["code"] == "not_replaceable"
        # Another phone: not its folder, and nothing of its own there.
        r = await remove(other, folder, "IMG_1-edited.jpg", b"edit")
        assert r.status_code == 404 and r.json()["code"] == "no_folder"
        r = await remove(other, theirs, "IMG_1-edited.jpg", b"edit")
        assert r.status_code == 404 and r.json()["code"] == "no_file"
        assert (here / "IMG_1-edited.jpg").read_bytes() == b"edit"
        # Changed on the house since: kept.
        (here / "IMG_2-edited.jpg").write_bytes(b"changed in Files")
        r = await remove(phone, folder, "IMG_2-edited.jpg", b"edit two")
        assert r.status_code == 409 and r.json()["code"] == "not_replaceable"
        assert (here / "IMG_2-edited.jpg").read_bytes() == b"changed in Files"
        # The phone's own unchanged edit: removed, and its row and its use with it.
        r = await remove(phone, folder, "IMG_1-edited.jpg", b"edit")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["status"] == "removed" and body["limit_bytes"] > 0
        assert not (here / "IMG_1-edited.jpg").exists()
        assert "IMG_1-edited.jpg" not in await _rows(folder)
        assert body["used_bytes"] == len(b"original") + len(b"copy") + len(b"edit two")
        assert (here / "IMG_1.HEIC").exists() and (here / "IMG_1.jpg").exists()
        # A repeat: nothing there.
        r = await remove(phone, folder, "IMG_1-edited.jpg", b"edit")
        assert r.status_code == 404 and r.json()["code"] == "no_file"
        # Deleted in Files already: nothing there either (and the row goes).
        await _upload(c, phone, folder, "IMG_3-edited.jpg", b"edit three")
        (here / "IMG_3-edited.jpg").unlink()
        r = await remove(phone, folder, "IMG_3-edited.jpg", b"edit three")
        assert r.status_code == 404 and r.json()["code"] == "no_file"
        assert "IMG_3-edited.jpg" not in await _rows(folder)
        # A file copied in by hand (the backup never wrote it): kept, and said so.
        (here / "IMG_4-edited.jpg").write_bytes(b"copied in by hand")
        r = await remove(phone, folder, "IMG_4-edited.jpg", b"copied in by hand")
        assert r.status_code == 409 and r.json()["code"] == "not_replaceable"
        assert r.json()["detail"] == ("That file wasn't put there by this phone's backup, so the house "
                                      "keeps it as it is.")
        assert (here / "IMG_4-edited.jpg").read_bytes() == b"copied in by hand"
        # Nothing on disk at all: 404.
        r = await remove(phone, folder, "IMG_5-edited.jpg", b"never here")
        assert r.status_code == 404 and r.json()["code"] == "no_file"
    # The same tier as every phone backup write (household token and
    # X-Requested-With; the phone's own key, at home, in backup_caller).
    route = next(r for r in pb.router.routes if r.path == "/api/phone-backup/remove")
    assert [d.dependency for d in route.dependencies] == [d.dependency for d in pb.PHONE_WRITE]


@requires_db
@pytest.mark.asyncio
async def test_dropping_the_replace_on_resume_checks_the_limit_again(_db, db_session, house) -> None:
    """R8M-ARCHIVES-5: an upload admitted as "its size less the edit it
    replaces" that then goes on as a plain upload (which keeps the old edit)
    is checked against the limit without that credit."""
    async with web_client() as c:
        base, admin = await _claimed(c)
        phone = await _phone(c, base)
        r = await c.put(f"/api/phone-backup/people/{phone['person_id']}/limit", json={"limit_bytes": 100},
                        headers=admin)
        assert r.status_code == 200
        folder = await _folder(c, phone)
        await _upload(c, phone, folder, "IMG_1-edited.jpg", b"o" * 60)
        new = b"n" * 70
        r = await _begin(c, phone, folder, "IMG_1-edited.jpg", new, replaces=b"o" * 60)
        assert r.status_code == 200, r.text
        uid = r.json()["upload_id"]
        # Resumed with the replace kept: still admitted.
        r = await _begin(c, phone, folder, "IMG_1-edited.jpg", new, replaces=b"o" * 60)
        assert r.status_code == 200 and r.json()["upload_id"] == uid
        # Resumed without it: 60 kept + 70 is over 100.
        r = await _begin(c, phone, folder, "IMG_1-edited.jpg", new)
        assert r.status_code == 403 and r.json()["code"] == "limit_reached"
