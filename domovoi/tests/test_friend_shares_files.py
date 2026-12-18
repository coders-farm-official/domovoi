"""Files between friend houses against the test database (1.6.0, P3; design
note 1.6.0/FRIEND-SHARES.md section 7, "P3 (files)", Database tests).

The test plays this house; the friend's side is real signed envelopes built
with the friend's own keys (the photos' fixture, test_friend_shares.py).
Files live in a throwaway Documents folder that Files serves.

Pinned:

* who may send (owner question 3): a linked adult or an admin; never a
  child, a shared screen or an unlinked browser; "admins only" narrows it;
* passing on (F1): a file marked as received is left out of a send and
  counted; only marked files is 409 ``received_item``; a folder that holds
  one sends the rest; "Make my own copy" makes a file that can be sent;
* the outbox: a picture without its location, a folder as one zip without
  secret-shaped names, the offer queued as ``files`` with the flags;
* receiving: too big or no room is refused before anyone sees it; the
  card says files, where they land, the free space after, who is
  responsible; a first sender needs an admin; children can't accept;
* auto-accept (owner question 4): off by default; on, only up to its GB,
  never for a flagged item or a sender not allowed yet;
* landing: re-checked for programs by content, a clean name in
  Documents/From <friend>/ with " (2)" on a clash, never executable,
  marked as received;
* the readers (F2): the catalogue never lists a marked file, wherever it
  is moved; the music indexer and reading aloud stay away; a photo moved
  out of its "From <friend>" folder stays received (the P2 TODO).
"""

from __future__ import annotations

import io
import os
import secrets
import sys
import time
from pathlib import Path

import pytest
from sqlalchemy import text

from domovoi.db.session import session_scope
from domovoi.friend_houses import direct as dr
from domovoi.friend_houses import direct_service as ds
from domovoi.friend_houses import envelope as fe
from domovoi.friend_houses import photo_prep as pp
from domovoi.friend_houses import received_files as rf
from domovoi.friend_houses import share_files as sf
from domovoi.friend_houses import share_wire as sw
from domovoi.friend_houses import shares
from domovoi.tests.conftest import requires_db
from domovoi.tests.friend_houses_testkit import no_tasks_left_behind  # noqa: F401  (autouse)
from domovoi.tests.test_friend_shares import (  # noqa: F401
    _deliver, _faces_switch, _jpeg, _land, _offer_env, _q, _scanned, fh, models_ready,
)
from domovoi.tests.test_media_understanding import _sync, house  # noqa: F401
from web.backend.api.files_security import MediaLibrary

pytestmark = requires_db


def _lib(lid: str, root: Path, **kw) -> MediaLibrary:
    base = dict(id=lid, label=lid, kind="core", icon="folder", kind_icon="folder", owner=None, root_path=root,
                editable=True, importable=True, doc_editing=lid == "core:documents", reindex_kind=None,
                present=True,
                # The real registry's view (files_security.build_core_libraries).
                view="documents" if lid == "core:documents" else None)
    base.update(kw)
    return MediaLibrary(**base)


@pytest.fixture
async def ff(fh, tmp_path, monkeypatch):  # noqa: F811
    """The photos' fixture, plus a Documents folder and a USB stick in Files."""
    from web.backend.api import files_security

    docs = tmp_path / "Documents"
    usb = tmp_path / "usb"
    docs.mkdir()
    usb.mkdir()
    libs = [_lib("core:documents", docs), _lib("core:pictures", fh.lib.root),
            _lib("removable:E", usb, kind="removable", editable=False, importable=False)]

    async def build():
        return list(libs)

    monkeypatch.setattr(files_security, "build_libraries", build)
    monkeypatch.setattr(files_security, "CONFIG_DIR", tmp_path / "cfg")
    monkeypatch.setattr(sf, "documents_root", lambda: docs)
    monkeypatch.setattr(sf, "_floor", lambda p: 0)
    async with session_scope() as s:
        await s.execute(text("TRUNCATE friend_received_files"))
    fh.docs, fh.usb = docs, usb
    return fh


def _items(*paths: str, lib: str = "core:documents") -> list[dict[str, str]]:
    return [{"library_id": lib, "path": p} for p in paths]


async def _mark(lib: str, rel: str, *, flag: str = "none", rebuilt: bool = False) -> None:
    async with session_scope() as s:
        await rf.record(s, lib, rel, friend_id="fthem", house_key=None, friend_name="The Smiths", share_id=None,
                        flag=flag, rebuilt=rebuilt)


# ─── who may send (owner question 3) ──────────────────────────────────────


async def test_only_linked_adults_and_admins_may_send_files(ff) -> None:
    (ff.docs / "a.txt").write_text("hello")
    for who in (ff.kid, ff.shared, ff.unlinked):
        with pytest.raises(shares.ShareError) as e:
            await sf.send(who, "fthem", _items("a.txt"), accept_notice_now=True)
        assert e.value.code == 403
        with pytest.raises(shares.ShareError) as e:
            await sf.preview(who, _items("a.txt"))
        assert e.value.code == 403
    await shares.write_settings({"who_may_share": "admins"})
    with pytest.raises(shares.ShareError):
        await sf.send(ff.adult, "fthem", _items("a.txt"), accept_notice_now=True)
    got = await sf.send(ff.admin, "fthem", _items("a.txt"))
    assert got["count"] == 1
    assert (await _q("SELECT purpose, person_name FROM friend_shares"))[0] == ("files", "admin")


async def test_the_first_send_asks_for_the_responsibility_notice(ff) -> None:
    (ff.docs / "a.txt").write_text("hello")
    with pytest.raises(shares.ShareError) as e:
        await sf.send(ff.adult, "fthem", _items("a.txt"))
    assert e.value.reason == "notice"
    pre = await sf.preview(ff.adult, _items("a.txt"), friend_id="fthem")
    assert pre["notice"] and pre["repass"] == "The Smiths can make their own copy of anything you send, and share that."


# ─── passing on (F1) ──────────────────────────────────────────────────────


async def test_received_files_are_never_sent_on(ff) -> None:
    (ff.docs / "mine.txt").write_text("mine")
    (ff.docs / "From The Smiths").mkdir()
    (ff.docs / "From The Smiths" / "theirs.txt").write_text("theirs")
    (ff.docs / "moved.txt").write_text("theirs, moved")
    await _mark("core:documents", "From The Smiths/theirs.txt")
    await _mark("core:documents", "moved.txt")
    pre = await sf.preview(ff.adult, _items("mine.txt", "From The Smiths/theirs.txt", "moved.txt"))
    assert pre["count"] == 1 and pre["received"] == 2
    assert pre["left_out"] == ["2 files came from a friend's house, so they won't be sent."]
    for only in (_items("moved.txt"), _items("From The Smiths/theirs.txt"), _items("From The Smiths")):
        with pytest.raises(shares.ShareError) as e:
            await sf.send(ff.adult, "fthem", only, accept_notice_now=True)
        assert e.value.code == 409 and e.value.reason == shares.RECEIVED_ITEM
    got = await sf.send(ff.adult, "fthem", _items("mine.txt", "moved.txt"), accept_notice_now=True)
    assert got["count"] == 1 and got["left_out"]
    # Through Other too (the same folder, another door).
    pre = await sf.preview(ff.adult, _items("moved.txt", lib="core:other"))
    assert pre["count"] == 0 and pre["received"] == 1


async def test_a_folder_sends_the_rest_and_says_what_stayed(ff) -> None:
    trip = ff.docs / "Trip"
    trip.mkdir()
    (trip / "plan.txt").write_text("plan")
    (trip / ".env").write_text("KEY=1")
    (trip / "theirs.txt").write_text("theirs")
    await _mark("core:documents", "Trip/theirs.txt")
    pre = await sf.preview(ff.adult, _items("Trip"))
    assert pre["count"] == 1 and pre["items"][0]["label"] == "Trip.zip (made when you send)"
    assert pre["received"] == 1 and pre["secrets"] == 1
    assert "Left out: 1 file that looks like passwords or keys." in pre["left_out"]


async def test_a_whole_library_or_a_secret_cant_be_sent(ff) -> None:
    (ff.docs / "id_rsa").write_text("key")
    for bad, code in ((_items(""), 422), (_items("id_rsa"), 404), (_items("../x"), 404),
                      ([{"library_id": "nope", "path": "a"}], 404)):
        with pytest.raises(shares.ShareError) as e:
            await sf.preview(ff.adult, bad)
        assert e.value.code == code


# ─── the outbox and the offer ─────────────────────────────────────────────


def _jpeg_with_gps() -> bytes:
    from PIL import Image

    ex = Image.Exif()
    ex.get_ifd(0x8825)[2] = (52.0, 1.0, 2.0)
    buf = io.BytesIO()
    Image.new("RGB", (20, 20), (1, 2, 3)).save(buf, "JPEG", exif=ex.tobytes())
    return buf.getvalue()


async def test_the_outbox_holds_clean_copies_and_the_offer_says_files(ff) -> None:
    from PIL import Image

    (ff.docs / "beach.jpg").write_bytes(_jpeg_with_gps())
    pack = ff.docs / "Pack"
    pack.mkdir()
    (pack / "readme.txt").write_text("hi")
    (pack / "setup.exe").write_bytes(b"MZ\x90\x00 program")
    (pack / "id_ed25519").write_text("key")
    (ff.docs / "plain.txt").write_text("x" * 10)
    pre = await sf.preview(ff.adult, _items("beach.jpg", "Pack", "plain.txt"))
    lines = {i["name"]: i for i in pre["items"]}
    assert lines["beach.jpg"]["location"] == "Location removed"
    assert lines["Pack.zip"]["flag"] == "program"
    got = await sf.send(ff.adult, "fthem", _items("beach.jpg", "Pack", "plain.txt"), note="for the trip",
                        accept_notice_now=True)
    sid = bytes.fromhex(got["id"])
    await sf.prepare(sid)
    out = ff.tmp / "fh" / "direct" / "out"
    staged = sorted(p.name for p in out.iterdir())
    assert staged == [f"{sid.hex()}-{i}.bin" for i in range(3)]
    assert dict(Image.open(out / f"{sid.hex()}-0.bin").getexif().get_ifd(0x8825)) == {}
    import zipfile

    with zipfile.ZipFile(out / f"{sid.hex()}-1.bin") as z:
        assert sorted(z.namelist()) == ["Pack/readme.txt", "Pack/setup.exe"]
    # The plain file is a hard link where the disk allows it: no extra space.
    assert (out / f"{sid.hex()}-2.bin").read_text() == "x" * 10
    envs = await shares.queued_envelopes(ff.them.house_key)
    offer = sw.parse_offer(fe.parse(envs[-1][1], sender=ff.us.house_key, recipient=ff.them.house_key).body)
    assert offer.purpose == "files" and offer.note == "for the trip"
    assert [(i.name, i.flag) for i in offer.items] == [("beach.jpg", "none"), ("Pack.zip", "program"),
                                                       ("plain.txt", "none")]
    assert not any("Documents" in i.name for i in offer.items)
    rows = await _q("SELECT staged, flag FROM friend_share_items WHERE share_id = :i ORDER BY idx", i=sid)
    assert [r[0] for r in rows] == staged


async def test_files_from_documents_and_other_both_go(ff) -> None:
    """Documents (view "documents") and Other (view "other") are one folder:
    a file sent through either door is prepared (review item 1)."""
    (ff.docs / "letter.pdf").write_bytes(b"%PDF-1.4")
    (ff.docs / "setup.apk").write_bytes(b"PK\x03\x04")
    items = [{"library_id": "core:documents", "path": "letter.pdf"}, {"library_id": "core:other", "path": "setup.apk"}]
    got = await sf.send(ff.adult, "fthem", items, accept_notice_now=True)
    sid = bytes.fromhex(got["id"])
    await sf.prepare(sid)
    rows = await _q("SELECT name, state, staged IS NOT NULL FROM friend_share_items WHERE share_id = :i ORDER BY idx",
                    i=sid)
    assert rows == [("letter.pdf", "pending", True), ("setup.apk", "pending", True)]


async def test_a_promised_clean_that_cant_be_kept_doesnt_go(ff) -> None:
    """The sheet says "Keeps its location" for a .jpg it can't clean, and a
    file that was cleanable when picked but isn't when staged is refused,
    never sent with its location (review item 6)."""
    (ff.docs / "really a heic.jpg").write_bytes(b"\x00\x00\x00\x18ftypheic")
    (ff.docs / "beach.jpg").write_bytes(_jpeg_with_gps())
    pre = await sf.preview(ff.adult, _items("really a heic.jpg", "beach.jpg"))
    assert [i["location"] for i in pre["items"]] == ["Keeps its location", "Location removed"]
    got = await sf.send(ff.adult, "fthem", _items("really a heic.jpg", "beach.jpg"), accept_notice_now=True)
    sid = bytes.fromhex(got["id"])
    assert await _q("SELECT strip_location FROM friend_share_items WHERE share_id = :i ORDER BY idx", i=sid) == \
        [(False,), (True,)]
    (ff.docs / "beach.jpg").write_bytes(b"not a jpeg any more")
    await sf.prepare(sid)
    assert await _q("SELECT name FROM friend_share_items WHERE share_id = :i", i=sid) == [("really a heic.jpg",)]


async def test_make_my_own_copy_by_id_keeps_the_files_rules(ff) -> None:
    (ff.docs / "theirs.txt").write_text("theirs")
    await _mark("core:documents", "theirs.txt")
    with pytest.raises(shares.ShareError) as e:
        await sf.make_own_copy_to(ff.adult, "core:documents", "theirs.txt", "", "removable:E")
    assert e.value.code == 403
    got = await sf.make_own_copy_to(ff.adult, "core:other", "theirs.txt", "", "core:documents")
    assert got["path"] == "theirs (2).txt"


async def test_my_own_copy_never_goes_into_a_withheld_folder(ff) -> None:
    """Security round 8f, Info 1: the destination is judged like every
    Files write's (R8M-ARCHIVES-2)."""
    (ff.docs / "theirs.txt").write_text("theirs")
    await _mark("core:documents", "theirs.txt")
    staging = ff.docs / ".domovoi-upload-staging"
    staging.mkdir()
    with pytest.raises(shares.ShareError) as e:
        await sf.make_own_copy_to(ff.adult, "core:documents", "theirs.txt", ".domovoi-upload-staging",
                                  "core:documents")
    assert e.value.code == 404
    assert list(staging.iterdir()) == []


async def test_a_file_marked_after_it_was_picked_doesnt_go(ff) -> None:
    (ff.docs / "a.txt").write_text("a")
    (ff.docs / "b.txt").write_text("b")
    got = await sf.send(ff.adult, "fthem", _items("a.txt", "b.txt"), accept_notice_now=True)
    await _mark("core:documents", "b.txt")
    sid = bytes.fromhex(got["id"])
    await sf.prepare(sid)
    assert await _q("SELECT name FROM friend_share_items WHERE share_id = :i", i=sid) == [("a.txt",)]


# ─── an offer arrives ─────────────────────────────────────────────────────


def _files_offer(ff, files: list[tuple[str, bytes]], *, handle: bytes = b"\x07" * 16, flags=None):
    import hashlib

    sid = secrets.token_bytes(16)
    entries = [(len(d), pp.hashlist_digest(d)) for _n, d in files]
    items = tuple(sw.Item(n, "application/octet-stream", len(d), (flags or {}).get(n, "none")) for n, d in files)
    offer = sw.Offer(sid, "files", handle, "Ana", items, sum(e[0] for e in entries),
                     hashlib.sha256(sw.index_bytes(entries)).digest(), "the photos you asked for", sw.NO_ID, False)
    env = fe.signed(ff.them, kind=fe.KIND_SHARE, to=ff.us.house_key, body=sw.encode_offer(offer),
                    epoch=b"\x09" * 8, seq=1, sent_at=int(time.time()))
    return env, offer


async def test_a_files_offer_card_says_what_and_where(ff) -> None:
    env, offer = _files_offer(ff, [("notes.txt", b"hello"), ("tool.exe", b"MZ..")])
    assert await _deliver(ff, env)
    card = (await shares.listing(ff.adult, direction="in"))["shares"][0]
    assert card["text"] == "Ana at The Smiths wants to send you 2 files (9 bytes)."
    assert card["saved_to"] == "Saved to: Documents → From The Smiths"
    assert card["checks"] == ("Domovoi checks the size and the type, not what's inside. "
                              "Ana is responsible for what they send.")
    assert card["needs_sender_ok"] and card["note"] == "the photos you asked for"
    one = await shares.one(ff.adult, offer.share_id.hex())
    assert [i["flag"] for i in one["items"]] == [None, "program"]   # the receiver's own name check
    assert one["flags"] == ["Program: only open it if you expected it"]
    assert one["free_after"].startswith("Free here after it arrives: ")
    events = await shares.events()
    assert events[0]["text"] == "Ana at The Smiths wants to send you 2 files"


async def test_too_big_or_no_room_is_refused_before_anyone_sees_it(ff, monkeypatch) -> None:
    async def small():
        return dr.Settings(enabled=True, cap_accepted_at=1.0, limits={**dr.LIMIT_DEFAULTS, "share_items": 1})

    monkeypatch.setattr(ds, "load_settings", small)
    env, offer = _files_offer(ff, [("a.txt", b"a"), ("b.txt", b"b")])
    await _deliver(ff, env)
    assert (await _q("SELECT state, reason FROM friend_shares WHERE id = :i", i=offer.share_id))[0] == \
        ("declined", "too_big")
    monkeypatch.setattr(sf, "_free_after", lambda total: (5, 10))

    async def ok():
        return dr.Settings(enabled=True, cap_accepted_at=1.0)

    monkeypatch.setattr(ds, "load_settings", ok)
    env, offer = _files_offer(ff, [("a.txt", b"a")])
    await _deliver(ff, env)
    assert (await _q("SELECT state, reason FROM friend_shares WHERE id = :i", i=offer.share_id))[0] == \
        ("declined", "disk_full")
    # Both told the sender why.
    states = [sw.parse_state(fe.parse(e, sender=ff.us.house_key, recipient=ff.them.house_key).body)
              for _m, e in await shares.queued_envelopes(ff.them.house_key)]
    assert [s.state for s in states] == ["declined", "declined"]


async def test_a_first_sender_needs_an_admin_and_children_cant_accept_files(ff) -> None:
    env, offer = _files_offer(ff, [("a.txt", b"a")])
    await _deliver(ff, env)
    for who in (ff.kid, ff.shared, ff.unlinked):
        with pytest.raises(shares.ShareError) as e:
            await shares.accept(who, offer.share_id.hex())
        assert e.value.code == 403
    with pytest.raises(shares.ShareError) as e:
        await shares.accept(ff.adult, offer.share_id.hex())
    assert e.value.reason == "sender"
    got = await shares.accept(ff.admin, offer.share_id.hex(), allow_sender=True)
    assert got["state"] == "waiting" and got["album_id"] is None
    # Then any linked adult accepts that sender's next share.
    env2, offer2 = _files_offer(ff, [("b.txt", b"b")])
    await _deliver(ff, env2)
    assert (await shares.accept(ff.adult, offer2.share_id.hex()))["state"] == "waiting"


async def test_auto_accept_is_off_by_default_and_never_for_a_flag_or_a_new_sender(ff) -> None:
    async def state(o):
        return (await _q("SELECT state FROM friend_shares WHERE id = :i", i=o.share_id))[0][0]

    env, o = _files_offer(ff, [("a.txt", b"a")])
    await _deliver(ff, env)
    assert await state(o) == "offered"                                    # off by default
    await shares.set_rules("fthem", auto_accept_gb=1, ask_each_batch=False)
    env, o = _files_offer(ff, [("b.txt", b"b")])
    await _deliver(ff, env)
    assert await state(o) == "offered"                                    # a sender not allowed yet
    await _q("INSERT INTO friend_share_senders (friend_id, handle, last_name, allowed_by) "
             "VALUES ('fthem', :h, 'Ana', 'admin')", h=b"\x07" * 16)
    env, o = _files_offer(ff, [("c.txt", b"c")])
    await _deliver(ff, env)
    assert await state(o) == "waiting"                                    # accepted without asking
    for files, flags in (([("d.exe", b"x")], None), ([("e.doc", b"x")], None),
                         ([("f.zip", b"x")], {"f.zip": "locked"}), ([("g.zip", b"x")], {"g.zip": "nested"})):
        env, o = _files_offer(ff, files, flags=flags)
        await _deliver(ff, env)
        assert await state(o) == "offered", files


# ─── landing ──────────────────────────────────────────────────────────────


async def test_a_received_file_lands_cleanly_named_flagged_and_marked(ff) -> None:
    (ff.docs / "From The Smiths").mkdir()
    (ff.docs / "From The Smiths" / "notes.txt").write_text("already here")
    datas = [b"new notes", b"MZ\x90\x00 a program dressed as text", b"bad"]
    env, offer = _files_offer(ff, [("notes.txt", datas[0]), ("../.hidden:x.txt", datas[1]), ("c.txt", datas[2])])
    await _deliver(ff, env)
    await shares.accept(ff.admin, offer.share_id.hex(), allow_sender=True)
    inbox = ff.tmp / "fh" / "direct" / "in"
    inbox.mkdir(parents=True, exist_ok=True)
    ctx = {"friend_id": "fthem", "friend_name": "The Smiths", "house_key": ff.them.house_key,
           "index": [(len(d), pp.hashlist_digest(d)) for d in datas], "purpose": "files"}
    for i, d in enumerate(datas):
        (inbox / f"{offer.share_id.hex()}-{i}.part").write_bytes(d if i != 2 else b"BAD")   # damaged
        await sf.land(offer.share_id, i, ctx)
    folder = ff.docs / "From The Smiths"
    assert sorted(p.name for p in folder.iterdir()) == ["hidden x.txt", "notes (2).txt", "notes.txt"]
    assert (folder / "notes (2).txt").read_bytes() == b"new notes"
    if sys.platform != "win32":
        assert not os.stat(folder / "hidden x.txt").st_mode & 0o111
    marks = {r[0]: r[1] for r in await _q("SELECT rel_path, flag FROM friend_received_files")}
    assert marks == {"From The Smiths/notes (2).txt": "none", "From The Smiths/hidden x.txt": "program"}
    items = await _q("SELECT idx, state, flag FROM friend_share_items WHERE share_id = :i ORDER BY idx",
                     i=offer.share_id)
    assert items == [(0, "done", "none"), (1, "done", "program"), (2, "refused", "none")]
    assert not list(inbox.iterdir())                       # nothing left behind


async def test_a_file_whose_mark_cant_be_written_never_lands(ff, monkeypatch) -> None:
    """The mark is written before the move, in one transaction: when it
    fails, the friend's bytes don't stay in Files unmarked (review item 2)."""
    datas = [b"hello"]
    env, offer = _files_offer(ff, [("a.txt", datas[0])])
    await _deliver(ff, env)
    await shares.accept(ff.admin, offer.share_id.hex(), allow_sender=True)

    async def broken(*a, **k):
        raise RuntimeError("foreign key")

    monkeypatch.setattr(rf, "record", broken)
    inbox = ff.tmp / "fh" / "direct" / "in"
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / f"{offer.share_id.hex()}-0.part").write_bytes(datas[0])
    ctx = {"friend_id": "fthem", "friend_name": "The Smiths", "house_key": ff.them.house_key,
           "index": [(len(datas[0]), pp.hashlist_digest(datas[0]))], "purpose": "files"}
    assert not await sf.land(offer.share_id, 0, ctx)
    folder = ff.docs / "From The Smiths"
    assert not folder.exists() or not list(folder.iterdir())
    assert await _q("SELECT state FROM friend_share_items WHERE share_id = :i", i=offer.share_id) == [("refused",)]


async def _land_one(ff, data: bytes):
    env, offer = _files_offer(ff, [("a.txt", data)])
    await _deliver(ff, env)
    await shares.accept(ff.admin, offer.share_id.hex(), allow_sender=True)
    inbox = ff.tmp / "fh" / "direct" / "in"
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / f"{offer.share_id.hex()}-0.part").write_bytes(data)
    ctx = {"friend_id": "fthem", "friend_name": "The Smiths", "house_key": ff.them.house_key,
           "index": [(len(data), pp.hashlist_digest(data))], "purpose": "files"}
    return offer, ctx


async def test_the_mark_is_visible_to_other_sessions_before_any_byte_is_in_place(ff, monkeypatch) -> None:
    """R8M-FRIEND-1: while the file is being moved in, another session already
    sees the mark; the bytes are under a hidden name, never at the final path."""
    from web.backend.api.files_security import DOCUMENTS_LIBRARY_ID

    offer, ctx = await _land_one(ff, b"hello there")
    seen: dict = {}
    real = sf._move_in

    def spy(part, dest):
        import asyncio as _a

        seen["marked"] = _a.run_coroutine_threadsafe(
            rf.raw_now(DOCUMENTS_LIBRARY_ID, dest.relative_to(ff.docs).as_posix()), seen["loop"]).result(10)
        seen["final_bytes"] = dest.read_bytes() if dest.exists() else None
        real(part, dest)

    import asyncio

    seen["loop"] = asyncio.get_running_loop()
    monkeypatch.setattr(sf, "_move_in", spy)
    assert await sf.land(offer.share_id, 0, ctx)
    assert seen["marked"] is True
    assert not seen["final_bytes"]                       # empty claim, never the friend's bytes
    folder = ff.docs / "From The Smiths"
    assert [p.name for p in folder.iterdir()] == ["a.txt"]
    assert (folder / "a.txt").read_bytes() == b"hello there"


async def test_a_failed_move_or_item_update_takes_the_file_and_the_mark_away(ff, monkeypatch) -> None:
    offer, ctx = await _land_one(ff, b"hello there")

    def broken(part, dest):
        dest.write_bytes(b"half")
        raise OSError("disk full")

    monkeypatch.setattr(sf, "_move_in", broken)
    assert not await sf.land(offer.share_id, 0, ctx)
    folder = ff.docs / "From The Smiths"
    assert not folder.exists() or not list(folder.iterdir())
    assert await _q("SELECT count(*) FROM friend_received_files") == [(0,)]
    assert await _q("SELECT state FROM friend_share_items WHERE share_id = :i", i=offer.share_id) == [("refused",)]


async def test_the_audiobook_indexer_never_reads_a_received_book(ff, monkeypatch) -> None:
    from domovoi.config import settings
    from domovoi.workers import audiobook_indexer as ai

    books = ff.tmp / "Audiobooks"
    (books / "Their Book").mkdir(parents=True)
    (books / "Their Book" / "01.mp3").write_bytes(b"ID3")
    (books / "theirs.m4b").write_bytes(b"x")
    (books / "mine.m4b").write_bytes(b"x")
    await _mark("core:audiobooks", "Their Book/01.mp3")
    await _mark("core:audiobooks", "THEIRS.m4b")          # however it is spelled
    monkeypatch.setattr(settings, "audiobooks_dir", str(books))
    read = []

    async def file(path):
        read.append(path.name)
        return {"title": path.stem, "author": None, "chapters": [], "duration_sec": None}

    async def folder(path):
        read.append(path.name)
        return None

    async def no_rooms(*a, **k):
        return None

    monkeypatch.setattr(ai, "_resolve_book_file", file)
    monkeypatch.setattr(ai, "_resolve_book_folder", folder)
    monkeypatch.setattr(ai, "update_rooms_for", no_rooms)
    monkeypatch.setattr(ai, "_upsert_book", lambda *a, **k: _zero())
    await ai.index_audiobooks_dir()
    assert read == ["mine.m4b"]


async def _zero() -> int:
    return 0


# ─── "Make my own copy" (2.4 step 5) ──────────────────────────────────────


async def test_make_my_own_copy_gives_a_file_that_can_be_sent(ff) -> None:
    (ff.docs / "theirs.txt").write_text("theirs")
    await _mark("core:documents", "theirs.txt")
    docs = _lib("core:documents", ff.docs)
    with pytest.raises(shares.ShareError) as e:
        await sf.make_own_copy(ff.shared, "core:documents", "theirs.txt", "", docs)
    assert e.value.code == 403
    got = await sf.make_own_copy(ff.adult, "core:documents", "theirs.txt", "", docs)
    assert got["path"] == "theirs (2).txt"
    assert (ff.docs / "theirs (2).txt").read_text() == "theirs"
    async with session_scope() as s:
        assert await rf.lookup(s, "core:documents", "theirs.txt") is not None   # the original keeps it
        assert await rf.lookup(s, "core:documents", "theirs (2).txt") is None
    assert (await sf.send(ff.adult, "fthem", _items("theirs (2).txt"), accept_notice_now=True))["count"] == 1
    with pytest.raises(shares.ShareError) as e:
        await sf.make_own_copy(ff.adult, "core:documents", "theirs (2).txt", "", docs)
    assert e.value.code == 409


# ─── the readers (F2) ─────────────────────────────────────────────────────


async def test_the_catalogue_never_lists_a_received_file_wherever_it_goes(ff) -> None:
    lib = ff.lib
    (lib.root / "From The Smiths").mkdir(exist_ok=True)
    (lib.root / "From The Smiths" / "pic.jpg").write_bytes(_jpeg())
    (lib.root / "elsewhere").mkdir(exist_ok=True)
    await _sync(lib)
    assert await _q("SELECT 1 FROM media_items WHERE rel_path = 'From The Smiths/pic.jpg'")
    await _mark("core:pictures", "From The Smiths/pic.jpg")                 # the friend's bytes
    await _sync(lib)
    assert not await _q("SELECT 1 FROM media_items WHERE rel_path LIKE '%pic.jpg'")
    os.replace(lib.root / "From The Smiths" / "pic.jpg", lib.root / "elsewhere" / "pic.jpg")
    async with session_scope() as s:
        await rf.follow_move(s, "core:pictures", "From The Smiths/pic.jpg", "core:pictures", "elsewhere/pic.jpg")
    await _sync(lib)
    assert not await _q("SELECT 1 FROM media_items WHERE rel_path LIKE '%pic.jpg'")
    # A photo this house rebuilt (P2) is read like any other.
    (lib.root / "elsewhere" / "rebuilt.jpg").write_bytes(_jpeg())
    await _mark("core:pictures", "elsewhere/rebuilt.jpg", rebuilt=True)
    await _sync(lib)
    assert await _q("SELECT 1 FROM media_items WHERE rel_path = 'elsewhere/rebuilt.jpg'")


async def test_a_photo_moved_out_of_its_from_folder_stays_received(ff) -> None:
    """The TODO of the security review of 1d1a1e528, item 8: a received
    photo moved out of its "From <friend>" folder in Files keeps its mark."""
    env, offer = _offer_env(ff, [(secrets.token_bytes(16), _jpeg())])
    await _deliver(ff, env)
    await shares.accept(ff.admin, offer.share_id.hex(), allow_sender=True)
    await _land(ff, offer, [_jpeg()])
    rel, item = (await _q("SELECT rel_path, id FROM media_items WHERE rel_path LIKE 'From %'"))[0]
    assert await _q("SELECT rebuilt FROM friend_received_files WHERE rel_path = :r", r=rel) == [(True,)]
    (ff.lib.root / "mine").mkdir(exist_ok=True)
    os.replace(ff.lib.root / rel, ff.lib.root / "mine" / "moved.jpg")
    async with session_scope() as s:
        await rf.follow_move(s, "core:pictures", rel, "core:pictures", "mine/moved.jpg")
        # A copy of it, as Files' import or a fresh catalogue row would be.
        await s.execute(text("DELETE FROM friend_shared_photos"))
    await _sync(ff.lib)
    moved = (await _q("SELECT id FROM media_items WHERE rel_path = 'mine/moved.jpg'"))[0][0]
    async with session_scope() as s:
        p = await shares.pick(s, [int(moved)])
    assert p.ids == [] and p.received == 1


async def test_reading_aloud_and_the_music_indexer_stay_away(ff, monkeypatch) -> None:
    from domovoi.printing import lookup
    from domovoi.voice_docs import reading
    from domovoi.workers import library_indexer as li

    (ff.docs / "lease.txt").write_text("The lease says hello.")
    await _mark("core:documents", "lease.txt")
    monkeypatch.setattr(lookup, "documents_root", lambda: ff.docs)
    with pytest.raises(reading.ReadRefused) as e:
        await reading.load("lease.txt", ff.docs)
    assert str(e.value) == lookup.FROM_FRIEND
    music = ff.tmp / "Music"
    (music / "From The Smiths").mkdir(parents=True)
    a, b = music / "From The Smiths" / "song.mp3", music / "mine.mp3"
    a.write_bytes(b"ID3")
    b.write_bytes(b"ID3")
    await _mark("core:music", "From The Smiths/song.mp3")
    assert await li._not_received([a, b], music) == [b]


# ─── pictures sent as files go through the photo hold (R8-SHARE-4) ────────


async def _state(got) -> str:
    return (await _q("SELECT state FROM friend_shares WHERE id = :i", i=bytes.fromhex(got["id"])))[0][0]


async def test_r8_share_4_faces_off_a_picture_file_goes_as_before(ff) -> None:
    (ff.docs / "beach.jpg").write_bytes(_jpeg())
    got = await sf.send(ff.adult, "fthem", _items("beach.jpg"), accept_notice_now=True)
    assert got["checking"] == 0 and await _state(got) == "offered"
    assert (await sf.preview(ff.adult, _items("beach.jpg")))["checking_line"] is None


async def test_r8_share_4_a_picture_the_house_never_scanned_waits_for_an_admin(ff, models_ready) -> None:
    await _faces_switch()
    (ff.docs / "beach.jpg").write_bytes(_jpeg())
    (ff.docs / "plain.txt").write_text("x")
    pre = await sf.preview(ff.adult, _items("beach.jpg", "plain.txt"))
    assert pre["checking"] == 1 and "1 file holds pictures" in pre["checking_line"]
    got = await sf.send(ff.adult, "fthem", _items("beach.jpg", "plain.txt"), accept_notice_now=True)
    assert got["checking"] == 1 and await _state(got) == "checking"
    rows = await _q("SELECT name, state FROM friend_share_items WHERE share_id = :i ORDER BY idx",
                    i=bytes.fromhex(got["id"]))
    assert [tuple(r) for r in rows] == [("beach.jpg", "held"), ("plain.txt", "pending")]
    # Not offered while it waits, and an admin's OK lets it go.
    assert await _q("SELECT 1 FROM friend_shares WHERE id = :i AND state = 'offered'", i=bytes.fromhex(got["id"])) == []
    await shares.approve(ff.admin, got["id"])
    assert await _state(got) == "offered"
    assert {r[0] for r in await _q("SELECT state FROM friend_share_items WHERE share_id = :i",
                                   i=bytes.fromhex(got["id"]))} == {"pending"}


async def test_r8_share_4_a_scanned_picture_goes_unless_it_shows_a_child(ff, models_ready) -> None:
    await _faces_switch()
    a, b = ff.ids["trip/a.jpg"], ff.ids["trip/b.jpg"]
    await _scanned(a, b)
    async with session_scope() as s:
        await s.execute(text(
            "INSERT INTO media_faces (item_id, box, embedding, model, person_id) VALUES (:i, '{0,0,1,1}', '\\x00', "
            "'m', :p)"), {"i": b, "p": ff.kid.person_id})
    clear = await sf.send(ff.adult, "fthem", _items("trip/a.jpg", lib="core:pictures"), accept_notice_now=True)
    assert clear["checking"] == 0 and await _state(clear) == "offered"
    child = await sf.send(ff.adult, "fthem", _items("trip/b.jpg", lib="core:pictures"))
    assert child["checking"] == 1 and await _state(child) == "checking"


async def test_r8_share_4_a_picture_not_scanned_yet_or_inside_a_folder_waits(ff, models_ready) -> None:
    await _faces_switch()
    await _scanned(ff.ids["trip/a.jpg"])
    waiting = await sf.send(ff.adult, "fthem", _items("trip/c.jpg", lib="core:pictures"), accept_notice_now=True)
    assert waiting["checking"] == 1
    pack = ff.docs / "Pack"
    pack.mkdir()
    (pack / "readme.txt").write_text("hi")
    (pack / "kid.jpg").write_bytes(_jpeg())
    inside = await sf.send(ff.adult, "fthem", _items("Pack"))
    assert inside["checking"] == 1 and await _state(inside) == "checking"
    (ff.docs / "Notes").mkdir()
    (ff.docs / "Notes" / "a.txt").write_text("hi")
    assert (await sf.send(ff.adult, "fthem", _items("Notes")))["checking"] == 0


async def test_r8f_share_4a_a_picture_under_an_unusual_or_no_name_is_held_like_any_other(ff, models_ready) -> None:
    """The faces hold and the location cleaner tell a picture the same way:
    a JPEG named .jfif (or .jpe, or with no extension) waits for an admin."""
    await _faces_switch()
    for name in ("shot.jfif", "shot.jpe", "shot.mpo", "shot"):
        (ff.docs / name).write_bytes(_jpeg())
        pre = await sf.preview(ff.adult, _items(name))
        assert pre["checking"] == 1, name
        got = await sf.send(ff.adult, "fthem", _items(name), accept_notice_now=True)
        assert got["checking"] == 1 and await _state(got) == "checking", name
    (ff.docs / "words").write_text("not a picture")
    assert (await sf.preview(ff.adult, _items("words")))["checking"] == 0
    # inside a folder too
    (ff.docs / "Odd").mkdir()
    (ff.docs / "Odd" / "pic").write_bytes(_jpeg())
    assert (await sf.preview(ff.adult, _items("Odd")))["checking"] == 1


def test_r8f_share_4a_one_picture_test_for_the_cleaner_and_the_hold() -> None:
    from domovoi.friend_houses import location_strip as ls

    jpeg = b"\xff\xd8\xff\xe0" + b"\0" * 12
    assert ls.is_picture("a.jfif") and ls.is_picture("a.JPE") and ls.is_picture("a.heic") and ls.is_picture("a.gif")
    assert ls.is_picture("noext", jpeg) and not ls.is_picture("noext")
    assert not ls.is_picture("clip.mp4", jpeg) and not ls.is_picture("notes.txt", b"hello")
    assert ls.is_picture("x", b"\0\0\0\x18ftypheic" + b"\0" * 4) and not ls.is_picture("x", b"\0\0\0\x18ftypmp42" + b"\0" * 4)
    # whatever the cleaner treats as a picture by name, the hold does too
    assert all(ls.is_picture("f" + e) for e in ls.CLEANABLE_EXTS)



def test_r8f_share_4a_pictures_the_sheet_knows_by_content_are_held_by_content_too() -> None:
    # Security: JPEG XL and JPEG 2000 (which the cleaner's sniff calls "other",
    # a picture that keeps its location) and BMP, with no extension.
    from domovoi.friend_houses import location_strip as ls

    heads = {
        "jxl codestream": b"\xff\x0a" + b"\0" * 14,
        "jxl container": b"\x00\x00\x00\x0cJXL \r\n\x87\n" + b"\0" * 4,
        "j2k codestream": b"\xff\x4f\xff\x51" + b"\0" * 12,
        "jp2": b"\x00\x00\x00\x0cjP  \r\n\x87\n" + b"\0" * 4,
        "bmp": b"BM" + (1234).to_bytes(4, "little") + b"\0\0\0\0" + (54).to_bytes(4, "little"),
    }
    for what, head in heads.items():
        assert ls.is_picture("noext", head), what
    # A BMP is named a picture by extension; the content test needs the
    # zero reserved field, so "BM" text isn't one.
    assert not ls.is_picture("notes", b"BM is a band name" + b"\0" * 4)
    # Every head the sheet calls a picture ("other" included, videos aside)
    # is held as one.
    for what, head in heads.items():
        if ls.sniff(head) is not None:
            assert ls.is_picture("noext", head), what
