"""Photos between friend houses against the test database (1.6.0, P2;
design note 1.6.0/FRIEND-SHARES.md section 7, "Database tests").

The test plays this house; the friend's side is real signed envelopes
built with the friend's own keys. Photos are real JPEGs in a throwaway
Pictures folder. The decode-only container is a stand-in here
(``photo_decoder.DECODER``): its own contract (exact buffers) is pinned in
test_friend_shares_wire.py.

Pinned:

* who may share (owner questions 1-3): a linked adult or an admin; never a
  child, a shared screen or an unlinked browser; "admins only" narrows it;
* passing on (owner question 8, security F1): received photos are left out
  of every send path and counted; only received photos is 409
  ``received_item``; a followed album can't be shared on; "Make my own
  copy" makes a photo that can be sent;
* a private album: only its owner shares it (404 for anyone else);
* preparing: an offer is queued with date-based names and per-friend photo
  ids, the prepared files in the outbox, nothing of the original's name;
* photos of children wait for an admin while faces are on (owner Q2);
* receiving: a first sender needs an admin (owner Q16); children can't
  accept; the photo lands rebuilt in Pictures/From <friend>/<album>/ with
  cleaned folder names (F6), in the album, marked received; the followed
  album refuses changes (can_change_items false);
* dedupe by photo id; a deleted received photo is hidden and never taken
  again; a remove at the source deletes the file unless hearted (Q6);
* one way: a friend's add or remove for an album it doesn't own is refused;
* expiry and an ended friendship stop shares and tell the other side.
"""

from __future__ import annotations

import io
import os
import secrets
import time
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from domovoi.db.session import session_scope
from domovoi.friend_houses import direct as dr
from domovoi.friend_houses import direct_service as ds
from domovoi.friend_houses import envelope as fe
from domovoi.friend_houses import identity as fid
from domovoi.friend_houses import photo_decoder
from domovoi.friend_houses import photo_prep as pp
from domovoi.friend_houses import share_transfer as st
from domovoi.friend_houses import share_wire as sw
from domovoi.friend_houses import shared_albums
from domovoi.friend_houses import shares
from domovoi.friend_houses import spaces as sp
from domovoi.friend_houses import store
from domovoi.media_understanding import organize as org
from domovoi.media_understanding import switches
from domovoi.tests.conftest import requires_db
from domovoi.tests.friend_houses_testkit import no_tasks_left_behind  # noqa: F401  (autouse)
from domovoi.tests.test_media_understanding import _sync, house  # noqa: F401

pytestmark = requires_db


def _jpeg(color=(10, 120, 200), size=(64, 48), date: str | None = "2025:07:04 10:15:00") -> bytes:
    from PIL import Image

    img = Image.new("RGB", size, color)
    exif = Image.Exif()
    if date:
        exif.get_ifd(0x8769)[36867] = date
    exif[0x010F] = "SecretCam"
    buf = io.BytesIO()
    img.save(buf, "JPEG", exif=exif.tobytes())
    return buf.getvalue()


@pytest.fixture
async def fh(house, tmp_path, monkeypatch):  # noqa: F811
    lib = house
    us = fid.create(tmp_path / "us" / "house-keys.json")
    them = fid.create(tmp_path / "them" / "house-keys.json")
    monkeypatch.setattr(fid, "keys_path", lambda: tmp_path / "us" / "house-keys.json")
    fake = SimpleNamespace(spawn=lambda coro, name: coro.close(), _root=lambda: tmp_path / "fh")
    monkeypatch.setattr(shares, "_service", lambda: fake)
    monkeypatch.setattr(shares, "kick", lambda: None)
    monkeypatch.setattr(ds, "_fh_enabled", lambda: True)
    monkeypatch.setattr(ds, "_policy", lambda: "auto")
    monkeypatch.setattr(ds, "is_mac", lambda: False)

    async def settings():
        return dr.Settings(enabled=True, cap_accepted_at=1.0)

    monkeypatch.setattr(ds, "load_settings", settings)
    monkeypatch.setattr(st, "_pictures_root", lambda: lib.root)
    from domovoi.media_understanding import catalog

    monkeypatch.setattr(catalog, "core_libraries", lambda settings=None: [lib])

    async def decoder(data: bytes):
        # The container's contract, in-process for the test only.
        from PIL import Image

        with Image.open(io.BytesIO(data)) as im:
            rgb = im.convert("RGB")
            return rgb.size[0], rgb.size[1], 3, rgb.tobytes()

    monkeypatch.setattr(photo_decoder, "DECODER", decoder)
    async with session_scope() as s:
        await s.execute(text(
            "TRUNCATE friend_shares, friend_share_senders, friend_share_rules, friend_share_notice, "
            "friend_shared_photos, friend_houses_spaces, photo_albums, friend_houses_friends CASCADE"))
        await s.execute(text("DELETE FROM household_settings WHERE key = 'friend_shares'"))
        await store.set_epoch(s, b"\x01" * 8, "marker")
        await store.insert_friend(
            s, id="fthem", house_key=them.house_key, session_key=them.session_key, onion_key=bytes([5]) * 32,
            statement=them.address_statement(bytes([5]) * 32, 1).to_bytes(), statement_at=1,
            reach_public=b"\x01" * 32, reach_private=b"\x02" * 32, local_name="The Smiths", code="1234",
            added_by="t")
        await s.execute(text("UPDATE friend_houses_friends SET state = 'active', peer_proto = 3 WHERE id = 'fthem'"))
        await s.execute(text(
            "INSERT INTO friend_houses_direct_friends (friend_id, enabled, consent_at) VALUES ('fthem', true, now())"))
        adult = int((await s.execute(text("INSERT INTO people (name) VALUES ('Sam') RETURNING id"))).scalar())
        kid = int((await s.execute(text(
            "INSERT INTO people (name, is_child) VALUES ('Kit', true) RETURNING id"))).scalar())
    for name, color in (("trip/a.jpg", (200, 10, 10)), ("trip/b.jpg", (10, 200, 10)), ("trip/c.jpg", (10, 10, 200))):
        p = lib.root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(_jpeg(color))
    await _sync(lib)
    async with session_scope() as s:
        ids = {r[1]: int(r[0]) for r in await s.execute(text("SELECT id, rel_path FROM media_items"))}
    yield SimpleNamespace(
        lib=lib, us=us, them=them, ids=ids, tmp=tmp_path,
        adult=shares.Actor(adult, "Sam"), kid=shares.Actor(kid, "Kit", child=True),
        admin=shares.Actor(admin=True), shared=shares.Actor(adult, "Sam", shared=True),
        unlinked=shares.Actor())


async def _q(sql: str, **p):
    async with session_scope() as s:
        r = await s.execute(text(sql), p)
        return r.all() if r.returns_rows else None


# ─── who may share (owner questions 1-3) ─────────────────────────────────


async def test_only_linked_adults_and_admins_may_share(fh) -> None:
    ids = [fh.ids["trip/a.jpg"]]
    for who in (fh.kid, fh.shared, fh.unlinked):
        with pytest.raises(shares.ShareError) as e:
            await shares.send_photos(who, "fthem", ids, accept_notice_now=True)
        assert e.value.code == 403
    out = await shares.send_photos(fh.adult, "fthem", ids, accept_notice_now=True)
    assert out["count"] == 1 and out["left_out"] == []
    await shares.write_settings({"who_may_share": "admins"})
    with pytest.raises(shares.ShareError):
        await shares.send_photos(fh.adult, "fthem", ids)
    assert (await shares.send_photos(fh.admin, "fthem", ids))["count"] == 1


async def test_the_first_send_asks_for_the_responsibility_notice(fh) -> None:
    with pytest.raises(shares.ShareError) as e:
        await shares.send_photos(fh.adult, "fthem", [fh.ids["trip/a.jpg"]])
    assert e.value.reason == "notice" and "responsible" in str(e.value)
    await shares.send_photos(fh.adult, "fthem", [fh.ids["trip/a.jpg"]], accept_notice_now=True)
    await shares.send_photos(fh.adult, "fthem", [fh.ids["trip/b.jpg"]])   # once per person


async def test_a_friend_whose_house_is_too_old_isnt_offered(fh) -> None:
    await _q("UPDATE friend_houses_friends SET peer_proto = 2 WHERE id = 'fthem'")
    assert not await shares.can_share(fh.adult)
    with pytest.raises(shares.ShareError) as e:
        await shares.send_photos(fh.admin, "fthem", [fh.ids["trip/a.jpg"]])
    assert "needs an update" in str(e.value)


# ─── preparing and offering ───────────────────────────────────────────────


async def test_preparing_queues_a_clean_offer_with_per_friend_ids(fh) -> None:
    out = await shares.send_photos(fh.admin, "fthem", [fh.ids["trip/a.jpg"], fh.ids["trip/b.jpg"]])
    await shares.prepare_pending()
    sid = bytes.fromhex(out["id"])
    rows = await _q("SELECT idx, name, staged, photo_id, size_bytes FROM friend_share_items WHERE share_id = :i "
                    "ORDER BY idx", i=sid)
    assert [r[1] for r in rows] == ["2025-07-04 1015.jpg", "2025-07-04 1015 (2).jpg"]
    for r in rows:
        data = (fh.tmp / "fh" / "direct" / "out" / r[2]).read_bytes()
        assert b"SecretCam" not in data and len(data) == r[4]
    # The id is keyed per friend, never the original's hash.
    import hashlib

    orig = hashlib.sha256((fh.lib.root / "trip/a.jpg").read_bytes()).digest()
    assert bytes(rows[0][3]) == fh.us.photo_id(fh.them.house_key, orig, True)
    env = (await _q("SELECT envelope FROM friend_share_envelopes WHERE share_id = :i", i=sid))[0][0]
    parsed = fe.parse(bytes(env), sender=fh.us.house_key, recipient=fh.them.house_key)
    offer = sw.parse_offer(parsed.body)
    assert offer.person == "admin" and len(offer.items) == 2 and offer.items[0].name.startswith("2025-07-04")
    assert b"trip" not in parsed.body and b"a.jpg" not in parsed.body


# ─── passing on (owner question 8, security F1) ──────────────────────────


async def _mark_received(item_id: int, fh) -> None:
    await _q("INSERT INTO friend_shared_photos (direction, house_key, friend_id, friend_name, photo_id, item_id, "
             "state) VALUES ('in', :h, 'fthem', 'The Smiths', :p, :i, 'here')",
             h=fh.them.house_key, p=secrets.token_bytes(16), i=item_id)


async def test_received_photos_are_never_sent_on(fh) -> None:
    await _mark_received(fh.ids["trip/a.jpg"], fh)
    out = await shares.send_photos(fh.admin, "fthem", [fh.ids["trip/a.jpg"], fh.ids["trip/b.jpg"]])
    assert out["count"] == 1
    assert out["left_out"] == ["1 photos came from a friend's house, so they won't be sent."]
    with pytest.raises(shares.ShareError) as e:
        await shares.send_photos(fh.admin, "fthem", [fh.ids["trip/a.jpg"]])
    assert e.value.code == 409 and e.value.reason == "received_item"
    # An album holding a received photo sends only the house's own.
    async with session_scope() as s:
        aid = await org.create_album(s, org.Viewer(admin=True), "Trip", False)
        await org.add_items(s, aid, [fh.ids["trip/a.jpg"], fh.ids["trip/c.jpg"]])
    res = await shares.share_album(fh.admin, aid, "fthem")
    assert res["count"] == 1 and res["left_out"]
    # "Make my own copy": the copy is this house's own and can be sent.
    with pytest.raises(shares.ShareError):
        await shares.make_own_copy(fh.unlinked, fh.ids["trip/a.jpg"])
    copy = await shares.make_own_copy(fh.adult, fh.ids["trip/a.jpg"])
    assert (fh.lib.root / copy["path"]).is_file()
    assert (await shares.send_photos(fh.admin, "fthem", [copy["id"]]))["count"] == 1
    with pytest.raises(shares.ShareError):
        await shares.make_own_copy(fh.adult, copy["id"])        # already its own


async def test_a_private_album_is_shared_only_by_its_owner(fh) -> None:
    async with session_scope() as s:
        aid = await org.create_album(s, org.Viewer(person_id=fh.adult.person_id), "Mine", True)
        await org.add_items(s, aid, [fh.ids["trip/b.jpg"]])
    for who in (fh.admin, shares.Actor(fh.kid.person_id, "Kit")):
        with pytest.raises(shares.ShareError) as e:
            await shares.share_album(who, aid, "fthem")
        assert e.value.code == 404
    out = await shares.share_album(fh.adult, aid, "fthem", accept_notice_now=True)
    assert out["count"] == 1
    async with session_scope() as s:
        a = await org.album(s, org.Viewer(person_id=fh.adult.person_id), aid)
    assert a["shared_with"] == ["The Smiths"]


async def test_photos_of_children_wait_for_an_admin(fh) -> None:
    async with session_scope() as s:
        await switches.write(s, {**switches.DEFAULTS, "enabled": True, "faces": True})
        await s.execute(text(
            "INSERT INTO media_faces (item_id, box, embedding, model, person_id) VALUES (:i, '{0,0,1,1}', '\\x00', 'm', :p)"),
            {"i": fh.ids["trip/b.jpg"], "p": fh.kid.person_id})
    out = await shares.send_photos(fh.admin, "fthem", [fh.ids["trip/a.jpg"], fh.ids["trip/b.jpg"]])
    assert out["checking"] == 1
    sid = out["id"]
    assert (await _q("SELECT state FROM friend_shares WHERE id = :i", i=bytes.fromhex(sid)))[0][0] == "checking"
    with pytest.raises(shares.ShareError) as e:
        await shares.approve(fh.adult, sid)
    assert e.value.code == 403
    await shares.approve(fh.admin, sid)
    assert (await _q("SELECT state FROM friend_shares WHERE id = :i", i=bytes.fromhex(sid)))[0][0] == "offered"


# ─── receiving ────────────────────────────────────────────────────────────


def _offer_env(fh, items: list[tuple[bytes, bytes]], *, space_id: bytes = sw.NO_ID, handle: bytes = b"\x07" * 16,
               person: str = "Ana") -> tuple[fe.Envelope, sw.Offer]:
    """An offer from the friend: items are (photo_id, jpeg bytes)."""
    sid = secrets.token_bytes(16)
    entries = [(len(d), pp.hashlist_digest(d)) for _pid, d in items]
    import hashlib

    offer = sw.Offer(sid, "photos", handle, person,
                     tuple(sw.Item(f"2025-07-04 10{i:02d}.jpg", "image/jpeg", len(d), "none", pid, 1751624100, 0)
                           for i, (pid, d) in enumerate(items)),
                     sum(e[0] for e in entries), hashlib.sha256(sw.index_bytes(entries)).digest(), "",
                     space_id, True)
    env = fe.signed(fh.them, kind=fe.KIND_SHARE, to=fh.us.house_key, body=sw.encode_offer(offer),
                    epoch=b"\x09" * 8, seq=1, sent_at=int(time.time()))
    return env, offer


async def _deliver(fh, env: fe.Envelope) -> bool:
    return await shares.on_event({"house": fh.them.house_key.hex(), "envelope": env.to_bytes().hex()})


async def _land(fh, offer: sw.Offer, datas: list[bytes]) -> None:
    """What the helper does, then core's landing: .part files, then land()."""
    sid = offer.share_id
    inbox = fh.tmp / "fh" / "direct" / "in"
    inbox.mkdir(parents=True, exist_ok=True)
    rows = (await _q("SELECT friend_name, album_name, local_album_id, space_id, resize FROM friend_shares "
                     "WHERE id = :i", i=sid))[0]
    ctx = {"friend_id": "fthem", "friend_name": rows[0], "album_name": rows[1], "album_id": rows[2],
           "space_id": bytes(rows[3]) if rows[3] else None, "resize": rows[4], "house_key": fh.them.house_key,
           "index": [(len(d), pp.hashlist_digest(d)) for d in datas]}
    for i, d in enumerate(datas):
        (inbox / f"{sid.hex()}-{i}.part").write_bytes(d)
        await st.land(sid, i, ctx)


async def test_a_first_sender_needs_an_admin_and_children_cant_accept(fh) -> None:
    env, offer = _offer_env(fh, [(secrets.token_bytes(16), _jpeg())])
    assert await _deliver(fh, env)
    assert await _deliver(fh, env)            # a repeat: kept once
    assert len(await _q("SELECT 1 FROM friend_shares WHERE id = :i", i=offer.share_id)) == 1
    listing = await shares.listing(fh.adult, direction="in")
    card = listing["shares"][0]
    assert card["needs_sender_ok"] and card["sender_question"].startswith("Allow Ana at The Smiths")
    assert card["text"].startswith("Ana at The Smiths wants to send you photos: 1 photos")
    for who in (fh.kid, fh.shared, fh.unlinked):
        with pytest.raises(shares.ShareError) as e:
            await shares.accept(who, offer.share_id.hex())
        assert e.value.code == 403
    with pytest.raises(shares.ShareError) as e:
        await shares.accept(fh.adult, offer.share_id.hex())
    assert e.value.reason == "sender"
    with pytest.raises(shares.ShareError):
        await shares.accept(fh.adult, offer.share_id.hex(), allow_sender=True)   # needs an admin
    got = await shares.accept(fh.admin, offer.share_id.hex(), allow_sender=True)
    assert got["state"] == "waiting"
    # The accept went back to the friend, signed for them.
    envs = await shares.queued_envelopes(fh.them.house_key)
    state = sw.parse_state(fe.parse(envs[-1][1], sender=fh.us.house_key, recipient=fh.them.house_key).body)
    assert state.state == "accepted" and state.have == ()


async def test_a_received_photo_lands_rebuilt_in_its_cleaned_folder(fh) -> None:
    await _q("UPDATE friend_houses_friends SET local_name = :n WHERE id = 'fthem'", n="..The/Smiths‮")
    data = _jpeg(date="2025:07:04 10:15:00")
    env, offer = _offer_env(fh, [(secrets.token_bytes(16), data)])
    await _deliver(fh, env)
    await shares.accept(fh.admin, offer.share_id.hex(), allow_sender=True)
    await _land(fh, offer, [data])
    row = (await _q("SELECT state, rel_path, media_item_id FROM friend_share_items WHERE share_id = :i",
                    i=offer.share_id))[0]
    assert row[0] == "done"
    rel = row[1]
    # The friend's name came with a slash and a bidi override: cleaned like a
    # file name (F6), so the photo lands exactly two folders down.
    assert rel == "From ..The Smiths/From ..The Smiths/2025-07-04 1015.jpg" and "‮" not in rel
    stored = (fh.lib.root / rel).read_bytes()
    assert b"SecretCam" not in stored
    album_id = (await _q("SELECT local_album_id FROM friend_shares WHERE id = :i", i=offer.share_id))[0][0]
    assert (await _q("SELECT 1 FROM photo_album_items WHERE album_id = :a AND item_id = :i",
                     a=album_id, i=row[2]))
    async with session_scope() as s:
        assert await shares.is_received(s, row[2])


async def _album_share(fh, title="Summer", photos=1):
    space_id = secrets.token_bytes(16)
    batch = sp.Batch(space_id, sp.KIND_ALBUM, (sp.Op("share", 1, value=title),))
    await shared_albums.on_batch(await _friend_row(), batch)
    datas = [_jpeg(color=(i * 40, 0, 0)) for i in range(photos)]
    items = [(secrets.token_bytes(16), d) for d in datas]
    env, offer = _offer_env(fh, items, space_id=space_id)
    await _deliver(fh, env)
    return space_id, offer, datas, items


async def _friend_row():
    async with session_scope() as s:
        return await store.friend(s, "fthem")


async def test_a_followed_album_is_kept_in_step_one_way(fh) -> None:
    space_id, offer, datas, items = await _album_share(fh, photos=2)
    got = await shares.accept(fh.admin, offer.share_id.hex(), allow_sender=True)
    await _land(fh, offer, datas)
    aid = got["album_id"]
    async with session_scope() as s:
        a = await org.album(s, org.Viewer(admin=True), aid)
    assert a["name"] == "From The Smiths: Summer" and a["count"] == 2
    assert a["follows"] == {"friend_name": "The Smiths", "their_title": "Summer"}
    assert a["can_change_items"] is False
    # Their rename shows as theirs; ours keeps its name.
    await shared_albums.on_batch(await _friend_row(), sp.Batch(space_id, sp.KIND_ALBUM,
                                                               (sp.Op("title", 2, value="Summer 2025"),)))
    async with session_scope() as s:
        a = await org.album(s, org.Viewer(admin=True), aid)
    assert a["name"] == "From The Smiths: Summer" and a["follows"]["their_title"] == "Summer 2025"
    # A new batch for a followed album arrives without asking (owner Q4)...
    env2, offer2 = _offer_env(fh, [(secrets.token_bytes(16), _jpeg(color=(1, 2, 3)))], space_id=space_id)
    await _deliver(fh, env2)
    assert (await _q("SELECT state FROM friend_shares WHERE id = :i", i=offer2.share_id))[0][0] == "waiting"
    # ...unless an admin asked to be asked.
    await shares.set_rules("fthem", auto_accept_gb=None, ask_each_batch=True)
    env3, offer3 = _offer_env(fh, [(secrets.token_bytes(16), _jpeg(color=(3, 2, 1)))], space_id=space_id)
    await _deliver(fh, env3)
    assert (await _q("SELECT state FROM friend_shares WHERE id = :i", i=offer3.share_id))[0][0] == "offered"
    # A remove at the source: the first photo is hearted here, so it stays;
    # the second goes, file and all.
    rows = await _q("SELECT photo_id, item_id FROM friend_shared_photos WHERE space_id = :sp AND direction = 'in' "
                    "ORDER BY id", sp=space_id)
    kept_item, gone_item = rows[0][1], rows[1][1]
    await _q("INSERT INTO photo_favorites (person_id, item_id) VALUES (:p, :i)", p=fh.adult.person_id, i=kept_item)
    gone_path = (await _q("SELECT rel_path FROM media_items WHERE id = :i", i=gone_item))[0][0]
    await shared_albums.on_batch(await _friend_row(), sp.Batch(space_id, sp.KIND_ALBUM, (
        sp.Op("remove", 3, bytes(rows[0][0])), sp.Op("remove", 4, bytes(rows[1][0])))))
    assert (await _q("SELECT 1 FROM media_items WHERE id = :i", i=kept_item))
    assert not (await _q("SELECT 1 FROM media_items WHERE id = :i", i=gone_item))
    assert not (fh.lib.root / gone_path).exists()
    # Stop following: an ordinary album, the sender is told.
    await shares.stop_following(fh.admin, aid)
    async with session_scope() as s:
        a = await org.album(s, org.Viewer(admin=True), aid)
    assert a["follows"] is None and a["can_change_items"] is True


async def test_a_friend_cant_change_an_album_it_doesnt_own(fh) -> None:
    async with session_scope() as s:
        aid = await org.create_album(s, org.Viewer(admin=True), "Ours", False)
        await org.add_items(s, aid, [fh.ids["trip/a.jpg"]])
    out = await shares.share_album(fh.admin, aid, "fthem")
    space_id = bytes.fromhex(out["space_id"])
    before = await _q("SELECT count(*) FROM photo_album_items WHERE album_id = :a", a=aid)
    await shared_albums.on_batch(await _friend_row(), sp.Batch(space_id, sp.KIND_ALBUM, (
        sp.Op("add", 5, secrets.token_bytes(16)), sp.Op("title", 6, value="Mine now"))))
    assert await _q("SELECT count(*) FROM photo_album_items WHERE album_id = :a", a=aid) == before
    assert (await _q("SELECT their_title FROM friend_houses_spaces WHERE id = :i", i=space_id))[0][0] == "Ours"


async def test_dedupe_and_hidden_photos_are_never_taken_again(fh) -> None:
    pid, data = secrets.token_bytes(16), _jpeg()
    env, offer = _offer_env(fh, [(pid, data)])
    await _deliver(fh, env)
    await shares.accept(fh.admin, offer.share_id.hex(), allow_sender=True)
    await _land(fh, offer, [data])
    # The same photo again (another album, or sent twice): not transferred.
    env2, offer2 = _offer_env(fh, [(pid, data), (secrets.token_bytes(16), _jpeg(color=(9, 9, 9)))])
    await _deliver(fh, env2)
    got = await shares.accept(fh.adult, offer2.share_id.hex())
    assert got["already_here"] == 1
    # Deleted here: hidden, never taken again, and the sender isn't told why.
    item = (await _q("SELECT item_id FROM friend_shared_photos WHERE photo_id = :p", p=pid))[0][0]
    await _q("DELETE FROM media_items WHERE id = :i", i=item)
    await shared_albums.sync_local()
    assert (await _q("SELECT state FROM friend_shared_photos WHERE photo_id = :p", p=pid))[0][0] == "hidden"
    env3, offer3 = _offer_env(fh, [(pid, data)])
    await _deliver(fh, env3)
    await shares.accept(fh.adult, offer3.share_id.hex())
    assert (await _q("SELECT state FROM friend_share_items WHERE share_id = :i", i=offer3.share_id))[0][0] == "refused"


async def test_a_bad_file_never_lands(fh) -> None:
    data = _jpeg()
    env, offer = _offer_env(fh, [(secrets.token_bytes(16), data)])
    await _deliver(fh, env)
    await shares.accept(fh.admin, offer.share_id.hex(), allow_sender=True)
    ctx_index = [(len(data), pp.hashlist_digest(data))]
    inbox = fh.tmp / "fh" / "direct" / "in"
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / f"{offer.share_id.hex()}-0.part").write_bytes(data[:-1] + b"\x00")   # not what the index said
    assert not await st.land(offer.share_id, 0, {"index": ctx_index, "resize": True, "friend_name": "x",
                                                 "house_key": fh.them.house_key})
    assert (await _q("SELECT state FROM friend_share_items WHERE share_id = :i", i=offer.share_id))[0][0] == "refused"


async def test_offers_expire_and_an_ended_friendship_stops_shares(fh) -> None:
    env, offer = _offer_env(fh, [(secrets.token_bytes(16), _jpeg())])
    await _deliver(fh, env)
    await _q("UPDATE friend_shares SET expires_at = now() - interval '1 minute' WHERE id = :i", i=offer.share_id)
    assert await shares.expire() == 1
    assert (await _q("SELECT state FROM friend_shares WHERE id = :i", i=offer.share_id))[0][0] == "expired"
    out = await shares.send_photos(fh.admin, "fthem", [fh.ids["trip/c.jpg"]])
    await _q("UPDATE friend_houses_friends SET state = 'blocked' WHERE id = 'fthem'")
    assert await shares.stop_for_gone_friends() == 1
    assert (await _q("SELECT state FROM friend_shares WHERE id = :i", i=bytes.fromhex(out["id"])))[0][0] == "cancelled"


async def test_declining_keeps_nothing_and_tells_them(fh) -> None:
    env, offer = _offer_env(fh, [(secrets.token_bytes(16), _jpeg())])
    await _deliver(fh, env)
    await shares.decline(fh.adult, offer.share_id.hex())
    row = (await _q("SELECT state, offer, declined_by FROM friend_shares WHERE id = :i", i=offer.share_id))[0]
    assert row[0] == "declined" and row[1] is None and row[2] == "Sam"
    envs = await shares.queued_envelopes(fh.them.house_key)
    assert sw.parse_state(fe.parse(envs[-1][1], sender=fh.us.house_key, recipient=fh.them.house_key).body).state \
        == "declined"


async def test_the_sender_hears_the_answer(fh) -> None:
    out = await shares.send_photos(fh.admin, "fthem", [fh.ids["trip/a.jpg"]])
    sid = bytes.fromhex(out["id"])
    body = sw.encode_state(sw.State(sid, "accepted", 0, (0,)))
    env = fe.signed(fh.them, kind=fe.KIND_SHARE, to=fh.us.house_key, body=body, epoch=b"\x09" * 8, seq=2,
                    sent_at=int(time.time()))
    assert await _deliver(fh, env)
    assert (await _q("SELECT state FROM friend_shares WHERE id = :i", i=sid))[0][0] == "waiting"
    assert (await _q("SELECT state FROM friend_share_items WHERE share_id = :i", i=sid))[0][0] == "have"
    # Another friend's answer for our share is ignored.
    stranger = fid.create(fh.tmp / "x.json")
    env2 = fe.signed(stranger, kind=fe.KIND_SHARE, to=fh.us.house_key,
                     body=sw.encode_state(sw.State(sid, "cancelled")), epoch=b"\x09" * 8, seq=3, sent_at=1)
    assert not await shares.on_event({"house": stranger.house_key.hex(), "envelope": env2.to_bytes().hex()})
    assert (await _q("SELECT state FROM friend_shares WHERE id = :i", i=sid))[0][0] == "waiting"
    _ = os  # noqa: F841


# ─── faces in received photos (owner question 17) ────────────────────────


async def test_received_faces_are_never_auto_named_and_go_with_the_friendship(fh) -> None:
    import numpy as np

    from domovoi.media_understanding import faces
    from domovoi.media_understanding.face_engine import Found

    async with session_scope() as s:
        await switches.write(s, {**switches.DEFAULTS, "enabled": True, "faces": True})
    emb = np.zeros(128, np.float32)
    emb[0] = 1.0
    own, theirs = fh.ids["trip/a.jpg"], fh.ids["trip/b.jpg"]
    await _mark_received(theirs, fh)
    async with session_scope() as s:
        # Grandma is a named person of this house, with this very face.
        gid = (await faces.store(s, own, [Found([0, 0, 1, 1], 0.9, 0.9, emb)]))[0]
        gma = int((await s.execute(text("INSERT INTO people (name) VALUES ('Grandma') RETURNING id"))).scalar())
        group = (await s.execute(text("SELECT group_id FROM media_faces WHERE id = :f"), {"f": gid})).scalar()
        await faces.name_group(s, group, gma)
        # The same face in a photo from the friend: never suggested as Grandma.
        fid_ = (await faces.store(s, theirs, [Found([0, 0, 1, 1], 0.9, 0.9, emb)]))[0]
        row = (await s.execute(text(
            "SELECT f.person_id, g.from_house, g.person_id FROM media_faces f JOIN face_groups g ON g.id = f.group_id "
            "WHERE f.id = :f"), {"f": fid_})).first()
        assert row[0] is None and bytes(row[1]) == fh.them.house_key and row[2] is None
        groups = await faces.unnamed_groups(s, more=True)
    assert [g["from_friend"] for g in groups] == ["The Smiths"]
    # The friendship ends: their face data goes, the photo stays.
    await _q("UPDATE friend_houses_friends SET state = 'blocked' WHERE id = 'fthem'")
    await shares.stop_for_gone_friends()
    assert not await _q("SELECT 1 FROM media_faces WHERE item_id = :i", i=theirs)
    assert await _q("SELECT 1 FROM media_items WHERE id = :i", i=theirs)
    assert await _q("SELECT 1 FROM media_faces WHERE item_id = :i", i=own)


# ─── the helper's progress (share_transfer.on_helper_event) ──────────────


async def test_the_index_must_match_the_signed_offer_and_limits_pause(fh) -> None:
    import asyncio
    import hashlib

    data = [_jpeg(), _jpeg(color=(5, 5, 5))]
    entries = [(len(d), pp.hashlist_digest(d)) for d in data]
    good = hashlib.sha256(sw.index_bytes(entries)).digest()
    sid = secrets.token_bytes(16).hex()
    st._IN[sid] = {"friend_id": "fthem", "hashlist": good, "count": 2, "have": {}, "index": None,
                   "dirty": set(), "flushed": 1e18, "bytes": 0, "room": 3 * pp.CHUNK}
    try:
        st.on_helper_event({"ev": "share-index", "share": sid,
                            "index": [{"size": n, "digest": d.hex()} for n, d in entries]})
        assert st._IN[sid]["index"] == entries
        for c in (0, 1, 9):
            st.on_helper_event({"ev": "share-chunk", "share": sid, "item": 1, "chunk": c})
        assert st._IN[sid]["have"][1] == bytearray([0b11, 0b10])
        assert not st._IN[sid].get("paused")
        st.on_helper_event({"ev": "share-chunk", "share": sid, "item": 0, "chunk": 0})
        assert st._IN[sid]["paused"] and st._IN[sid]["stopped"]     # today's room is used up
        # Out of bounds: ignored.
        st.on_helper_event({"ev": "share-chunk", "share": sid, "item": 7, "chunk": 0})
    finally:
        st._IN.pop(sid, None)
    # An index that isn't the offered one stops the share as damaged.
    env, offer = _offer_env(fh, [(secrets.token_bytes(16), data[0])])
    await _deliver(fh, env)
    bad = offer.share_id.hex()
    st._IN[bad] = {"friend_id": "fthem", "hashlist": offer.hashlist, "count": 1, "have": {}, "index": None,
                   "dirty": set(), "flushed": 1e18, "bytes": 0, "room": 10 ** 12}
    try:
        st.on_helper_event({"ev": "share-index", "share": bad, "index": [{"size": 1, "digest": "00" * 32}]})
        assert st._IN[bad]["stopped"] and st._IN[bad]["index"] is None
        await asyncio.gather(*list(st._LANDING))
    finally:
        st._IN.pop(bad, None)
    assert (await _q("SELECT state, reason FROM friend_shares WHERE id = :i", i=offer.share_id))[0] == ("failed", "damaged")


# ─── events, the unread count, the data-cap line ─────────────────────────


async def test_share_events_and_the_unread_count(fh) -> None:
    data = _jpeg()
    env, offer = _offer_env(fh, [(secrets.token_bytes(16), data)], person="Ana")
    await _deliver(fh, env)
    assert await shares.unread() == {"offers": 1, "arrived": 0, "total": 1}
    (ev,) = await shares.events()
    assert ev["kind"] == "share_offer" and ev["friend_name"] == "The Smiths" and ev["sender_name"] == "Ana"
    assert ev["text"] == "Ana at The Smiths wants to share 1 photos"
    await shares.accept(fh.admin, offer.share_id.hex(), allow_sender=True)
    await _land(fh, offer, [data])
    async with session_scope() as s:
        await shares._end(s, offer.share_id, "done", reason=None, by=None)
    (ev,) = await shares.events()
    assert ev["kind"] == "share_arrived" and ev["text"] == "1 photos from The Smiths arrived"
    card = (await shares.listing(fh.adult, direction="in"))["shares"][0]
    assert card["new"] is True
    assert await shares.mark_seen(fh.shared, None) == 0        # a shared screen doesn't clear it
    assert await shares.mark_seen(fh.adult, [offer.share_id.hex()]) == 1
    assert await shares.events() == [] and (await shares.unread())["total"] == 0


async def test_the_data_cap_line_uses_real_numbers_only(fh, monkeypatch) -> None:
    env, offer = _offer_env(fh, [(secrets.token_bytes(16), _jpeg())])
    await _deliver(fh, env)
    card = (await shares.listing(fh.adult, direction="in"))["shares"][0]
    assert card["data_cap_line"] is None                      # no cap entered: no line, never a guess

    async def capped():
        return dr.Settings(enabled=True, cap_accepted_at=1.0, monthly_cap_gb=1)

    monkeypatch.setattr(ds, "load_settings", capped)
    await _q("INSERT INTO friend_houses_direct_usage (day, friend_id, direction, bytes) VALUES "
             "(current_date, 'fthem', 'in', :b)", b=dr.GB - 10 * offer.total)
    card = (await shares.listing(fh.adult, direction="in"))["shares"][0]
    assert card["data_cap_line"] == "This uses about 10% of what's left this month."
    assert shares.cap_line(100, 0) == "This month's data cap is used up already."
    assert shares.cap_line(300, 100) == "This is more than what's left of this month's data cap."
