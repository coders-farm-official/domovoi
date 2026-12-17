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
from domovoi.friend_houses import direct_wire as dw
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
            "friend_shared_photos, friend_houses_spaces, photo_albums, friend_houses_friends, "
            "friend_houses_direct_usage CASCADE"))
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


@pytest.fixture(params=["as_listed", "reversed"])
def walk_order(request, monkeypatch):
    """The catalogue numbers files in the order the folder lists them
    (catalog.walk_full, os.scandir), and on Linux that is the filesystem's
    hash order, not the names': on some CI runners b.jpg got the lower id,
    went first in the offer (shares.pick orders by id), and a test that
    took row 0 for a.jpg failed (#160). Both orders run here, so a test of
    this file that assumes one fails on every machine, not one runner in a
    few. Requested before ``fh``, whose sync it reorders."""
    from domovoi.media_understanding import catalog

    real = catalog.walk_full

    def walk(*a, **kw):
        w = real(*a, **kw)
        keys = list(w.found)
        if request.param == "reversed":
            keys.reverse()
        reordered = {k: w.found[k] for k in keys}
        w.found.clear()
        w.found.update(reordered)
        return w

    monkeypatch.setattr(catalog, "walk_full", walk)
    return request.param


async def test_preparing_queues_a_clean_offer_with_per_friend_ids(walk_order, fh) -> None:
    out = await shares.send_photos(fh.admin, "fthem", [fh.ids["trip/a.jpg"], fh.ids["trip/b.jpg"]])
    await shares.prepare_pending()
    sid = bytes.fromhex(out["id"])
    rows = await _q("SELECT idx, name, staged, photo_id, size_bytes, media_item_id FROM friend_share_items "
                    "WHERE share_id = :i ORDER BY idx", i=sid)
    assert [r[1] for r in rows] == ["2025-07-04 1015.jpg", "2025-07-04 1015 (2).jpg"]
    for r in rows:
        data = (fh.tmp / "fh" / "direct" / "out" / r[2]).read_bytes()
        assert b"SecretCam" not in data and len(data) == r[4]
    # The id is keyed per friend, never the original's hash. Each row is
    # matched to its own photo: which of the two goes first is the
    # catalogue's id order, not the order they were picked in.
    import hashlib

    rel_of = {v: k for k, v in fh.ids.items()}
    assert sorted(rel_of[int(r[5])] for r in rows) == ["trip/a.jpg", "trip/b.jpg"]
    for r in rows:
        orig = hashlib.sha256((fh.lib.root / rel_of[int(r[5])]).read_bytes()).digest()
        assert bytes(r[3]) == fh.us.photo_id(fh.them.house_key, orig, True)
        assert bytes(r[3]) != orig[:16]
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
    assert out["left_out"] == ["1 photo came from a friend's house, so it won't be sent."]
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


async def _scanned(*item_ids: int, state: str = "done") -> None:
    """The face stage's own row: what "scanned" means (R8-SHARE-3)."""
    async with session_scope() as s:
        for i in item_ids:
            await s.execute(text(
                "INSERT INTO media_item_stages (item_id, analyser, state) VALUES (:i, 'faces', :st) "
                "ON CONFLICT (item_id, analyser) DO UPDATE SET state = :st"), {"i": i, "st": state})


@pytest.fixture
def models_ready(monkeypatch):
    from domovoi.media_understanding import face_models

    monkeypatch.setattr(face_models, "ready", lambda: True)


async def test_photos_of_children_wait_for_an_admin(fh, models_ready) -> None:
    await _scanned(fh.ids["trip/a.jpg"], fh.ids["trip/b.jpg"])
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
    # As share_transfer.receive reads it: the album's title is the friend's.
    rows = (await _q("SELECT sh.friend_name, coalesce(sp.their_title, sp.title), sh.local_album_id, sh.space_id, "
                     "sh.resize FROM friend_shares sh LEFT JOIN friend_houses_spaces sp ON sp.id = sh.space_id "
                     "WHERE sh.id = :i", i=sid))[0]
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
    assert card["text"].startswith("Ana at The Smiths wants to send you photos: 1 photo,")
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
    assert rel == "From ..The Smiths/Photos/2025-07-04 1015.jpg" and "‮" not in rel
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


async def test_r8_removing_the_friend_drops_its_queued_share_envelopes(fh) -> None:
    out = await shares.send_photos(fh.admin, "fthem", [fh.ids["trip/c.jpg"]])
    await shares.prepare_pending()
    sid = bytes.fromhex(out["id"])
    queued = "SELECT count(*) FROM friend_share_envelopes WHERE share_id = :i AND state = 'queued'"
    assert (await _q(queued, i=sid))[0][0] >= 1
    async with session_scope() as s:
        await store.delete_friend(s, "fthem")
    assert (await _q(queued, i=sid))[0][0] == 0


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
                   "sizes": {0: entries[0][0], 1: entries[1][0]},
                   "dirty": set(), "flushed": 1e18, "bytes": 0, "room": entries[1][0]}
    try:
        st.on_helper_event({"ev": "share-index", "share": sid,
                            "index": [{"size": n, "digest": d.hex()} for n, d in entries]})
        assert st._IN[sid]["index"] == entries
        for c in (0, 1, 9):
            st.on_helper_event({"ev": "share-chunk", "share": sid, "item": 1, "chunk": c})
        assert st._IN[sid]["have"][1] == bytearray([0b11, 0b10])
        # Real bytes: a small photo is one short chunk; chunks past its end are nothing.
        assert st._IN[sid]["new_bytes"] == st._IN[sid]["bytes"] == entries[1][0]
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
                   "sizes": {0: offer.items[0].size},
                   "dirty": set(), "flushed": 1e18, "bytes": 0, "room": 10 ** 12}
    try:
        st.on_helper_event({"ev": "share-index", "share": bad, "index": [{"size": 1, "digest": "00" * 32}]})
        assert st._IN[bad]["stopped"] and st._IN[bad]["index"] is None
        await asyncio.gather(*list(st._LANDING))
    finally:
        st._IN.pop(bad, None)
    assert (await _q("SELECT state, reason FROM friend_shares WHERE id = :i", i=offer.share_id))[0] == ("failed", "damaged")


async def _index_try(fh, declared: list[int], sent: list[int], *, accepted: int | None = None):
    """An accepted offer declaring ``declared`` sizes, then a friend's index
    saying ``sent`` (signed to hash right: only the sizes differ from the
    offer). Returns the live ctx and the share's state."""
    import asyncio
    import hashlib

    datas = [_jpeg(color=(i, 9, 9)) for i in range(len(sent))]
    digests = [pp.hashlist_digest(d) for d in datas]
    entries = list(zip(sent, digests))
    items = tuple(sw.Item(f"2025-07-04 10{i:02d}.jpg", "image/jpeg", declared[i], "none", secrets.token_bytes(16),
                          1751624100, 0) for i in range(len(declared)))
    offer = sw.Offer(secrets.token_bytes(16), "photos", b"\x07" * 16, "Ana", items, sum(declared),
                     hashlib.sha256(sw.index_bytes(entries)).digest(), "", sw.NO_ID, True)
    env = fe.signed(fh.them, kind=fe.KIND_SHARE, to=fh.us.house_key, body=sw.encode_offer(offer),
                    epoch=b"\x09" * 8, seq=1, sent_at=int(time.time()))
    await _deliver(fh, env)
    await shares.accept(fh.admin, offer.share_id.hex(), allow_sender=True)
    sizes = {w["id"]: w for w in await st._in_shares("fthem")}[offer.share_id]["sizes"]
    assert sizes == dict(enumerate(declared))
    sid = offer.share_id.hex()
    st._IN[sid] = {"friend_id": "fthem", "hashlist": offer.hashlist, "count": len(sent), "have": {}, "index": None,
                   "sizes": sizes, "dirty": set(), "flushed": 1e18, "bytes": 0, "room": 10 ** 12}
    try:
        st.on_helper_event({"ev": "share-index", "share": sid,
                            "index": [{"size": n, "digest": d.hex()} for n, d in entries]})
        ctx = dict(st._IN[sid])
        await asyncio.gather(*list(st._LANDING))
    finally:
        st._IN.pop(sid, None)
    state = (await _q("SELECT state, reason FROM friend_shares WHERE id = :i", i=offer.share_id))[0]
    return ctx, state, offer


async def test_r8_share_1_an_index_bigger_than_the_offer_is_refused(fh) -> None:
    ctx, state, _o = await _index_try(fh, [1000], [10_000_000])
    assert ctx["stopped"] and ctx["index"] is None
    assert tuple(state) == ("failed", "damaged")


async def test_r8_share_1_an_index_smaller_than_the_offer_is_refused(fh) -> None:
    ctx, state, _o = await _index_try(fh, [1000, 2000], [1000, 5])
    assert ctx["stopped"] and ctx["index"] is None
    assert tuple(state) == ("failed", "damaged")


async def test_r8_share_1_an_index_of_the_offered_sizes_is_taken(fh) -> None:
    ctx, state, _o = await _index_try(fh, [1000, 2000], [1000, 2000])
    assert not ctx.get("stopped") and [n for n, _d in ctx["index"]] == [1000, 2000]
    assert state[0] != "failed"


def test_r8_share_1_an_item_the_offer_doesnt_have_is_refused() -> None:
    d = b"\x00" * 32
    assert st.index_matches_offer({0: 5, 1: 6}, [(5, d), (6, d)])
    assert not st.index_matches_offer({0: 5}, [(5, d), (6, d)])          # an extra item
    assert not st.index_matches_offer({0: 5, 1: 6}, [(5, d)])            # a missing one
    assert not st.index_matches_offer({0: 5, 2: 6}, [(5, d), (6, d)])    # not the offered position
    assert not st.index_matches_offer({}, [(5, d)])


def test_r8_share_1_the_helper_gets_no_more_than_the_biggest_accepted_size() -> None:
    waiting = [{"sizes": {0: 700, 1: 4000}}, {"sizes": {0: 900}}]
    assert st._item_ceiling(waiting, 10 ** 9) == 4000
    assert st._item_ceiling(waiting, 3000) == 3000       # never over the general limit
    assert st._item_ceiling([{"sizes": {}}], 10 ** 9) == 1


# ─── adding to an album that is shared (R8-SHARE-2) ──────────────────────


async def _shared_album(fh) -> int:
    async with session_scope() as s:
        aid = await org.create_album(s, org.Viewer(admin=True), "Ours", False)
        await org.add_items(s, aid, [fh.ids["trip/a.jpg"]])
    await shares.share_album(fh.admin, aid, "fthem")
    return aid


async def _out_shares_for(item_id: int):
    return await _q("SELECT sh.person_name, sh.person_id FROM friend_shares sh JOIN friend_share_items i "
                    "ON i.share_id = sh.id WHERE sh.direction = 'out' AND i.media_item_id = :i", i=item_id)


async def test_r8_share_2_only_admins_on_a_non_admin_cant_add_to_a_shared_album(fh) -> None:
    aid = await _shared_album(fh)
    await shares.write_settings({"who_may_share": "admins"})
    b = fh.ids["trip/b.jpg"]
    with pytest.raises(shares.ShareError) as e:
        await shares.add_to_album(fh.adult, aid, [b], accept_notice_now=True)
    assert e.value.code == 403 and "can't share photos" in str(e.value)
    assert await _q("SELECT 1 FROM photo_album_items WHERE album_id = :a AND item_id = :i", a=aid, i=b) == []
    assert await _out_shares_for(b) == []
    # An admin can, and the record is theirs.
    assert await shares.add_to_album(fh.admin, aid, [b]) == 1
    assert [tuple(r) for r in await _out_shares_for(b)] == [("admin", None)]


async def test_r8_share_2_with_the_setting_off_an_adult_adds_and_is_named(fh) -> None:
    aid = await _shared_album(fh)
    b = fh.ids["trip/b.jpg"]
    # The responsibility notice is asked for first, like a share.
    with pytest.raises(shares.ShareError) as e:
        await shares.add_to_album(fh.adult, aid, [b])
    assert e.value.reason == "notice"
    assert await _q("SELECT 1 FROM photo_album_items WHERE album_id = :a AND item_id = :i", a=aid, i=b) == []
    assert await shares.add_to_album(fh.adult, aid, [b], accept_notice_now=True) == 1
    assert [tuple(r) for r in await _out_shares_for(b)] == [("Sam", fh.adult.person_id)]
    # The first sharer isn't named for it, and the sync doesn't offer it twice.
    from domovoi.friend_houses import shared_albums as sa
    await sa.sync_local()
    assert len(await _out_shares_for(b)) == 1


async def test_r8_share_2_a_child_is_still_refused_and_the_web_gate_says_so(fh) -> None:
    aid = await _shared_album(fh)
    async with session_scope() as s:
        a = await org.album(s, org.Viewer(person_id=fh.kid.person_id, child=True), aid)
    assert a["can_change_items"] is False
    with pytest.raises(shares.ShareError) as e:
        await shares.add_to_album(fh.kid, aid, [fh.ids["trip/b.jpg"]], accept_notice_now=True)
    assert e.value.code == 403


async def test_r8_share_2_the_albums_add_route_goes_through_the_share_check(fh, monkeypatch) -> None:
    from fastapi import HTTPException

    from web.backend.api import photos_organize as po

    aid = await _shared_album(fh)
    await shares.write_settings({"who_may_share": "admins"})
    who = {"v": org.Viewer(person_id=fh.adult.person_id), "a": fh.adult}

    async def viewer(request, s):
        return who["v"]

    async def actor(request):
        return who["a"]

    monkeypatch.setattr(po, "viewer", viewer)
    monkeypatch.setattr(shares, "actor_from_request", actor)
    b, c = fh.ids["trip/b.jpg"], fh.ids["trip/c.jpg"]
    with pytest.raises(HTTPException) as e:
        await po.add_to_album(aid, None, {"item_ids": [b]})
    assert e.value.status_code == 403 and "can't share" in e.value.detail
    assert await _q("SELECT 1 FROM photo_album_items WHERE album_id = :a AND item_id = :i", a=aid, i=b) == []
    who.update(v=org.Viewer(admin=True), a=fh.admin)
    out = await po.add_to_album(aid, None, {"item_ids": [b]})
    assert out["added"] == 1 and out["album"]["count"] == 2
    # Setting off: the notice comes first (409), then the add with it accepted.
    await shares.write_settings({"who_may_share": "people"})
    who.update(v=org.Viewer(person_id=fh.adult.person_id), a=fh.adult)
    with pytest.raises(HTTPException) as e:
        await po.add_to_album(aid, None, {"item_ids": [c]})
    assert e.value.status_code == 409 and "responsible" in e.value.detail
    out = await po.add_to_album(aid, None, {"item_ids": [c], "accept_notice": True})
    assert out["added"] == 1
    assert [tuple(r) for r in await _out_shares_for(c)] == [("Sam", fh.adult.person_id)]


# ─── photos not scanned yet are not sent as if checked (R8-SHARE-3) ──────


async def _faces_switch(on: bool = True) -> None:
    async with session_scope() as s:
        await switches.write(s, {**switches.DEFAULTS, "enabled": True, "faces": on})


async def test_r8_share_3_a_photo_not_scanned_yet_is_held_for_an_admin(fh, models_ready) -> None:
    await _faces_switch()
    a, b = fh.ids["trip/a.jpg"], fh.ids["trip/b.jpg"]
    await _scanned(a)                       # b has no face rows only because it wasn't scanned
    out = await shares.send_photos(fh.admin, "fthem", [a, b])
    assert out["checking"] == 1
    sid = bytes.fromhex(out["id"])
    assert (await _q("SELECT state FROM friend_shares WHERE id = :i", i=sid))[0][0] == "checking"
    held = await _q("SELECT media_item_id FROM friend_share_items WHERE share_id = :i AND state = 'held'", i=sid)
    assert [r[0] for r in held] == [b]
    pre = await shares.preview(fh.admin, item_ids=[a, b])
    assert pre["unchecked"] == 1 and "hasn't been checked for faces" in pre["unchecked_line"]
    assert "An admin here checks it" in pre["unchecked_line"] and "adult" not in pre["unchecked_line"]
    assert pre["children"] == 0


async def test_r8_share_3_a_scanned_photo_with_a_child_is_held_and_one_without_goes(fh, models_ready) -> None:
    await _faces_switch()
    a, b = fh.ids["trip/a.jpg"], fh.ids["trip/b.jpg"]
    await _scanned(a, b)
    async with session_scope() as s:
        await s.execute(text(
            "INSERT INTO media_faces (item_id, box, embedding, model, person_id) VALUES (:i, '{0,0,1,1}', '\\x00', "
            "'m', :p)"), {"i": b, "p": fh.kid.person_id})
    clear = await shares.send_photos(fh.admin, "fthem", [a])
    assert clear["checking"] == 0
    assert (await _q("SELECT state FROM friend_shares WHERE id = :i", i=bytes.fromhex(clear["id"])))[0][0] == "offered"
    held = await shares.send_photos(fh.admin, "fthem", [b])
    assert held["checking"] == 1
    pre = await shares.preview(fh.admin, item_ids=[b])
    assert pre["children"] == 1 and pre["unchecked"] == 0


async def test_r8_share_3_a_photo_the_scan_gave_up_on_or_cant_run_for_is_held(fh, models_ready, monkeypatch) -> None:
    from domovoi.media_understanding import face_models

    await _faces_switch()
    a, b = fh.ids["trip/a.jpg"], fh.ids["trip/b.jpg"]
    await _scanned(a, state="skipped")
    assert (await shares.send_photos(fh.admin, "fthem", [a]))["checking"] == 1
    monkeypatch.setattr(face_models, "ready", lambda: False)        # nothing can be scanned at all
    assert (await shares.send_photos(fh.admin, "fthem", [b]))["checking"] == 1


async def test_r8_share_3_faces_off_nothing_is_held(fh) -> None:
    out = await shares.send_photos(fh.admin, "fthem", [fh.ids["trip/a.jpg"], fh.ids["trip/b.jpg"]])
    assert out["checking"] == 0
    pre = await shares.preview(fh.admin, item_ids=[fh.ids["trip/c.jpg"]])
    assert pre["unchecked"] == 0 and pre["unchecked_line"] is None


async def test_r8_share_3_album_sync_waits_for_the_scan_then_offers(fh, models_ready) -> None:
    await _faces_switch()
    a, b, c = fh.ids["trip/a.jpg"], fh.ids["trip/b.jpg"], fh.ids["trip/c.jpg"]
    await _scanned(a)
    async with session_scope() as s:
        aid = await org.create_album(s, org.Viewer(admin=True), "Ours", False)
        await org.add_items(s, aid, [a])
    await shares.share_album(fh.admin, aid, "fthem")
    async with session_scope() as s:
        await org.add_items(s, aid, [b, c])
    await _scanned(c)
    from domovoi.friend_houses import shared_albums as sa
    await sa.sync_local()
    # c was scanned and clear: offered. b wasn't scanned: not offered, and not given up on.
    assert len(await _out_shares_for(c)) == 1 and await _out_shares_for(b) == []
    assert await _q("SELECT 1 FROM friend_shared_album_skips WHERE item_id = :i", i=b) == []
    await sa.sync_local()
    assert await _out_shares_for(b) == []
    await _scanned(b)
    await sa.sync_local()
    assert len(await _out_shares_for(b)) == 1


# ─── a photo taken out before the friend has it never reaches them (R8F-FHCORE-2a) ──


async def test_r8f_the_sender_doesnt_serve_a_photo_taken_out_of_the_album(fh, monkeypatch) -> None:
    import asyncio

    a, b = fh.ids["trip/a.jpg"], fh.ids["trip/b.jpg"]
    async with session_scope() as s:
        aid = await org.create_album(s, org.Viewer(admin=True), "Ours", False)
        await org.add_items(s, aid, [a, b])
    await shares.share_album(fh.admin, aid, "fthem")
    sid = (await _q("SELECT id FROM friend_shares WHERE direction = 'out'"))[0][0]
    outbox, _in = shares.ensure_staging()
    rows = await _q("SELECT idx FROM friend_share_items WHERE share_id = :i ORDER BY idx", i=sid)
    for (idx,) in rows:
        name = f"{bytes(sid).hex()}-{idx}.jpg"
        (outbox / name).write_bytes(b"x" * 10)
        await _q("UPDATE friend_share_items SET staged = :n, size_bytes = 10 WHERE share_id = :i AND idx = :x",
                 n=name, i=sid, x=idx)
    await _q("UPDATE friend_share_items SET photo_id = decode(md5(random()::text), 'hex') WHERE share_id = :i", i=sid)
    async with session_scope() as s:
        await shared_albums.note_photo_ids(s, bytes(sid))
    # The photo is taken out here; the album pass hasn't run yet.
    await _q("DELETE FROM photo_album_items WHERE album_id = :a AND item_id = :i", a=aid, i=b)
    called = []

    async def run_initiator(f, purpose, total, work):
        called.append(1)
        return {"ok": True}

    async def friend(**_k):
        return SimpleNamespace(id="fthem", name="The Smiths")

    async def usage(_f):
        return {"house_out": 0, "house_in": 0, "friend_in": 0, "friend_out": 0}

    with monkeypatch.context() as m:
        m.setattr(ds, "friend", friend)
        m.setattr(ds, "usage_today", usage)
        m.setattr(ds, "run_initiator", run_initiator)
        await asyncio.wait_for(st._run_out(bytes(sid), "fthem"), 10)
    assert called == []                      # nothing was sent, not even the rest
    assert (await _q("SELECT state FROM friend_shares WHERE id = :i", i=sid))[0][0] == "cancelled"
    state = {r[0]: r[1] for r in await _q("SELECT item_id, state FROM friend_shared_photos WHERE direction = 'out'")}
    assert state == {b: "removed"}           # the other was forgotten: the next pass offers it again
    from domovoi.friend_houses import shared_albums as sa
    await sa.sync_local()
    assert len(await _out_shares_for(a)) == 2 and len(await _out_shares_for(b)) == 1   # a again; b only the old one
    live = await _q("SELECT count(*) FROM friend_shares sh JOIN friend_share_items i ON i.share_id = sh.id "
                    "WHERE sh.direction = 'out' AND sh.state <> 'cancelled' AND i.media_item_id = :b", b=b)
    assert live[0][0] == 0


async def test_r8f_a_remove_for_an_offered_photo_is_kept_while_invited_and_it_never_lands(fh) -> None:
    space_id, offer, datas, items = await _album_share(fh, photos=2)
    friend = await _friend_row()
    await shared_albums.on_batch(friend, sp.Batch(space_id, sp.KIND_ALBUM, (
        sp.Op("remove", 2, items[0][0]), sp.Op("remove", 3, secrets.token_bytes(16)))))
    rows = await _q("SELECT photo_id, state FROM friend_shared_photos WHERE space_id = :s AND direction = 'in'",
                    s=space_id)
    assert [(bytes(r[0]), r[1]) for r in rows] == [(items[0][0], "removed")]   # the unoffered id is dropped
    assert await _ops_in(space_id) == 2                                      # the share and the kept remove
    got = await shares.accept(fh.admin, offer.share_id.hex(), allow_sender=True)
    await _land(fh, offer, datas)
    arrived = await _q("SELECT photo_id FROM friend_shared_photos WHERE space_id = :s AND direction = 'in' "
                       "AND state = 'here'", s=space_id)
    assert [bytes(r[0]) for r in arrived] == [items[1][0]]
    assert got["album_id"]


# ─── an upload can't change what a shared album sends (R8-PHOTOS-3) ──────


async def _write_edit_for(fh, rel: str = "trip/a-edited.jpg") -> int:
    from domovoi.media_understanding import catalog

    (fh.lib.root / rel).write_bytes(_jpeg(color=(1, 2, 3)))
    await _sync(fh.lib)
    async with session_scope() as s:
        await catalog.pair_photos(s, fh.lib.id)
    return int((await _q("SELECT id FROM media_items WHERE rel_path = :r", r=rel))[0][0])


async def test_r8_photos_3_an_edit_uploaded_for_a_shared_photo_isnt_offered_or_swapped(fh) -> None:
    from domovoi.friend_houses import shared_albums as sa

    a = fh.ids["trip/a.jpg"]
    async with session_scope() as s:
        aid = await org.create_album(s, org.Viewer(admin=True), "Ours", False)
        await org.add_items(s, aid, [a])
    await shares.share_album(fh.admin, aid, "fthem")
    sid = (await _q("SELECT id FROM friend_shares WHERE direction = 'out'"))[0][0]
    await _q("UPDATE friend_share_items SET photo_id = decode(md5(random()::text), 'hex') WHERE share_id = :i", i=sid)
    async with session_scope() as s:
        await shared_albums.note_photo_ids(s, bytes(sid))
        await shares._end(s, bytes(sid), "done", reason=None, by=None)      # the friend has the original
    edit = await _write_edit_for(fh)
    assert (await _q("SELECT paired_jpeg_id FROM media_items WHERE id = :i", i=a))[0][0] == edit   # Photos shows the edit
    await sa.sync_local()
    assert await _out_shares_for(edit) == []                                  # the edit isn't offered...
    assert (await _q("SELECT state FROM friend_shared_photos WHERE direction = 'out' AND item_id = :i", i=a))[0][0] \
        != "removed"                                                          # ...and the original isn't taken back
    await sa.sync_local()
    assert await _out_shares_for(edit) == []
    # Someone with the right to share adds it on purpose: now it goes, under their name.
    await shares.add_to_album(fh.adult, aid, [edit], accept_notice_now=True)
    assert [tuple(r) for r in await _out_shares_for(edit)] == [("Sam", fh.adult.person_id)]


async def test_r8_photos_3_an_album_shared_with_nobody_pairs_as_before(fh) -> None:
    a = fh.ids["trip/a.jpg"]
    async with session_scope() as s:
        aid = await org.create_album(s, org.Viewer(admin=True), "Mine", False)
        await org.add_items(s, aid, [a])
    edit = await _write_edit_for(fh)
    members = {r[0] for r in await _q("SELECT item_id FROM photo_album_items WHERE album_id = :a", a=aid)}
    assert members == {edit}


async def test_r8_photos_3_a_restored_parked_photo_isnt_offered_until_someone_adds_it(fh) -> None:
    from datetime import datetime, timezone

    from domovoi.friend_houses import shared_albums as sa

    a, b = fh.ids["trip/a.jpg"], fh.ids["trip/b.jpg"]
    async with session_scope() as s:
        aid = await org.create_album(s, org.Viewer(admin=True), "Ours", False)
        await org.add_items(s, aid, [a])
    await shares.share_album(fh.admin, aid, "fthem")
    size = (fh.lib.root / "trip/b.jpg").stat().st_size
    async with session_scope() as s:
        await s.execute(text(
            "INSERT INTO photo_parked (library_id, rel_path, size_bytes, album_id, added_at) "
            "VALUES ('core:pictures', 'trip/b.jpg', :z, :a, :t)"),
            {"z": size, "a": aid, "t": datetime.now(timezone.utc)})
        n = await org.relink_parked(s, fh.lib, {"trip/b.jpg": (size, 0.0, "image")}, complete=False)
    assert n == 1
    assert await _q("SELECT 1 FROM photo_album_items WHERE album_id = :a AND item_id = :i", a=aid, i=b)
    await sa.sync_local()
    assert await _out_shares_for(b) == []                      # a restore isn't a share
    await shares.add_to_album(fh.adult, aid, [b], accept_notice_now=True)
    assert [tuple(r) for r in await _out_shares_for(b)] == [("Sam", fh.adult.person_id)]


async def test_r8_a_share_cancelled_after_connect_makes_no_long_helper_call(fh, monkeypatch) -> None:
    import asyncio

    out = await shares.send_photos(fh.admin, "fthem", [fh.ids["trip/a.jpg"]])
    sid = bytes.fromhex(out["id"])
    outbox, _in = shares.ensure_staging()
    name = f"{sid.hex()}-0.jpg"
    (outbox / name).write_bytes(b"x" * 10)
    await _q("UPDATE friend_share_items SET staged = :n, size_bytes = 10 WHERE share_id = :i", n=name, i=sid)
    calls = []

    class H:
        async def call(self, op, **kw):
            calls.append(op)
            return {}

    live = SimpleNamespace(cancelled=dw.Reason.CANCELLED, attempt=SimpleNamespace(attempt_id=b"\x01" * 16))

    async def run_initiator(f, purpose, total, work):
        try:
            await work(H(), live)
        except ds.ShareStopped as e:
            return {"ok": False, "reason": dw.REASON_CODES[e.reason]}
        return {"ok": True}

    async def friend(**_k):
        return SimpleNamespace(id="fthem", name="The Smiths")

    async def usage(_f):
        return {"house_out": 0, "house_in": 0, "friend_in": 0, "friend_out": 0}

    monkeypatch.setattr(ds, "friend", friend)
    monkeypatch.setattr(ds, "usage_today", usage)
    monkeypatch.setattr(ds, "run_initiator", run_initiator)
    await asyncio.wait_for(st._run_out(sid, "fthem"), 10)
    assert calls == []


async def test_r8_a_receive_cancelled_after_connect_makes_no_long_call_and_keeps_the_share_waiting(fh) -> None:
    space_id, offer, datas, items = await _album_share(fh, photos=1)
    await shares.accept(fh.admin, offer.share_id.hex(), allow_sender=True)
    calls = []

    class H:
        async def call(self, op, **kw):
            calls.append(op)
            return {}

    live = SimpleNamespace(cancelled=dw.Reason.CANCELLED, friend=SimpleNamespace(id="fthem", name="The Smiths"),
                           attempt=SimpleNamespace(purpose=dw.Purpose.PHOTOS, attempt_id=b"\x01" * 16))
    with pytest.raises(ds.ShareStopped):
        await st.receive(H(), live)
    assert calls == []
    assert (await _q("SELECT state FROM friend_shares WHERE id = :i", i=offer.share_id))[0][0] == "waiting"
    assert st._IN == {}


async def test_r8f_photos_3a_an_edit_for_a_photo_not_sent_yet_isnt_offered_or_withdrawing(fh) -> None:
    from domovoi.friend_houses import shared_albums as sa

    a = fh.ids["trip/a.jpg"]
    async with session_scope() as s:
        aid = await org.create_album(s, org.Viewer(admin=True), "Ours", False)
        await org.add_items(s, aid, [a])
    await shares.share_album(fh.admin, aid, "fthem")        # offered, nothing delivered yet
    sid = (await _q("SELECT id FROM friend_shares WHERE direction = 'out'"))[0][0]
    edit = await _write_edit_for(fh)                         # someone else's upload pairs with it
    assert (await _q("SELECT paired_jpeg_id FROM media_items WHERE id = :i", i=a))[0][0] == edit
    await sa.sync_local()
    await sa.sync_local()
    assert await _out_shares_for(edit) == []                 # not offered by the periodic pass
    async with session_scope() as s:
        assert await st.withdrawn_items(s, bytes(sid)) == []   # and the pending offer isn't withdrawn
    assert (await _q("SELECT state FROM friend_shares WHERE id = :i", i=sid))[0][0] == "offered"
    # An entitled add still sends it.
    await shares.add_to_album(fh.adult, aid, [edit], accept_notice_now=True)
    assert [tuple(r) for r in await _out_shares_for(edit)] == [("Sam", fh.adult.person_id)]


async def _heic_pair(fh) -> int:
    """A phone photo saved as IMG_9.HEIC + IMG_9.jpg: Photos shows the JPEG."""
    (fh.lib.root / "trip/IMG_9.HEIC").write_bytes(b"\x00" * 50)
    (fh.lib.root / "trip/IMG_9.jpg").write_bytes(_jpeg(color=(9, 1, 1)))
    await _sync(fh.lib)
    ids = {r[1]: int(r[0]) for r in await _q("SELECT id, rel_path FROM media_items")}
    assert (await _q("SELECT paired_jpeg_id FROM media_items WHERE id = :i", i=ids["trip/IMG_9.HEIC"]))[0][0] \
        == ids["trip/IMG_9.jpg"]
    return ids["trip/IMG_9.jpg"]


async def test_r8f_photos_3a_an_entitled_add_of_a_paired_photo_waits_for_the_scan_then_goes(fh, models_ready) -> None:
    from domovoi.friend_houses import shared_albums as sa

    await _faces_switch()
    a = fh.ids["trip/a.jpg"]
    await _scanned(a)
    pair = await _heic_pair(fh)
    async with session_scope() as s:
        aid = await org.create_album(s, org.Viewer(admin=True), "Ours", False)
        await org.add_items(s, aid, [a])
    await shares.share_album(fh.admin, aid, "fthem")
    await shares.add_to_album(fh.adult, aid, [pair], accept_notice_now=True)
    assert await _out_shares_for(pair) == []                 # not scanned: not sent on that pass
    await sa.sync_local()
    assert await _out_shares_for(pair) == []
    await _scanned(pair)
    await sa.sync_local()                                    # a later periodic pass sends it
    assert len(await _out_shares_for(pair)) == 1


async def test_r8f_photos_3a_the_first_share_of_an_unscanned_pair_waits_then_goes(fh, models_ready) -> None:
    from domovoi.friend_houses import shared_albums as sa

    await _faces_switch()
    a = fh.ids["trip/a.jpg"]
    await _scanned(a)
    pair = await _heic_pair(fh)
    async with session_scope() as s:
        aid = await org.create_album(s, org.Viewer(admin=True), "Ours", False)
        await org.add_items(s, aid, [a, pair])
    await shares.share_album(fh.admin, aid, "fthem")
    assert await _out_shares_for(pair) == []
    await sa.sync_local()
    assert await _out_shares_for(pair) == []
    await _scanned(pair)
    await sa.sync_local()
    assert len(await _out_shares_for(pair)) == 1


async def test_r8f_photos_3a_a_photo_taken_out_isnt_kept_in_the_album_by_its_pair(fh) -> None:
    pair = await _heic_pair(fh)
    async with session_scope() as s:
        aid = await org.create_album(s, org.Viewer(admin=True), "Ours", False)
        await org.add_items(s, aid, [fh.ids["trip/a.jpg"], pair])
    await shares.share_album(fh.admin, aid, "fthem")
    sid = (await _q("SELECT id FROM friend_shares WHERE direction = 'out'"))[0][0]
    async with session_scope() as s:
        assert await st.withdrawn_items(s, bytes(sid)) == []
        await org.remove_items(s, aid, [pair])               # the person takes the photo out
    async with session_scope() as s:
        gone = await st.withdrawn_items(s, bytes(sid))
    idx = {r[0]: r[1] for r in await _q("SELECT media_item_id, idx FROM friend_share_items WHERE share_id = :i",
                                        i=sid)}
    assert gone == [idx[pair]]                               # its HEIC pair doesn't keep it "in the album"


# ─── events, the unread count, the data-cap line ─────────────────────────


async def test_share_events_and_the_unread_count(fh) -> None:
    data = _jpeg()
    env, offer = _offer_env(fh, [(secrets.token_bytes(16), data)], person="Ana")
    await _deliver(fh, env)
    assert await shares.unread() == {"offers": 1, "arrived": 0, "total": 1}
    (ev,) = await shares.events()
    assert ev["kind"] == "share_offer" and ev["friend_name"] == "The Smiths" and ev["sender_name"] == "Ana"
    assert ev["text"] == "Ana at The Smiths wants to share 1 photo"
    await shares.accept(fh.admin, offer.share_id.hex(), allow_sender=True)
    await _land(fh, offer, [data])
    async with session_scope() as s:
        await shares._end(s, offer.share_id, "done", reason=None, by=None)
    (ev,) = await shares.events()
    assert ev["kind"] == "share_arrived" and ev["text"] == "1 photo from The Smiths arrived"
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


# ─── review of 1d1a1e528 ─────────────────────────────────────────────────


async def _state_of(sid: bytes):
    return (await _q("SELECT state, reason FROM friend_shares WHERE id = :i", i=sid))[0]


async def test_1_a_photo_bigger_than_the_decoder_takes_is_refused_and_never_read(fh) -> None:
    big = photo_decoder.MAX_INPUT + 1
    sid = secrets.token_bytes(16)
    import hashlib

    entries = [(big, b"\x00" * 32)]
    offer = sw.Offer(sid, "photos", b"\x07" * 16, "Ana",
                     (sw.Item("2025-07-04 1000.jpg", "image/jpeg", big, "none", secrets.token_bytes(16)),),
                     big, hashlib.sha256(sw.index_bytes(entries)).digest())
    env = fe.signed(fh.them, kind=fe.KIND_SHARE, to=fh.us.house_key, body=sw.encode_offer(offer),
                    epoch=b"\x09" * 8, seq=1, sent_at=int(time.time()))
    assert await _deliver(fh, env)
    assert await _state_of(sid) == ("declined", "too_big")
    envs = await shares.queued_envelopes(fh.them.house_key)
    st_ = sw.parse_state(fe.parse(envs[-1][1], sender=fh.us.house_key, recipient=fh.them.house_key).body)
    assert st_.state == "declined" and st_.reason == int(dw.Reason.TOO_BIG)
    # A finished file that isn't the size its index says is refused by its
    # size alone, before it is read.
    data = _jpeg()
    env2, offer2 = _offer_env(fh, [(secrets.token_bytes(16), data)])
    await _deliver(fh, env2)
    await shares.accept(fh.admin, offer2.share_id.hex(), allow_sender=True)
    inbox = fh.tmp / "fh" / "direct" / "in"
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / f"{offer2.share_id.hex()}-0.part").write_bytes(data + b"extra")
    index = [(len(data), pp.hashlist_digest(data))]
    read = []
    real = st.pp.hashlist_digest

    def spy(data=None, path=None):
        read.append(path)
        return real(data, path)

    import domovoi.friend_houses.photo_prep as ppmod

    ppmod.hashlist_digest = spy
    try:
        assert not await st.land(offer2.share_id, 0, {"index": index,
                                                      "resize": True, "friend_name": "x",
                                                      "house_key": fh.them.house_key})
    finally:
        ppmod.hashlist_digest = real
    assert read == []


async def test_2_photos_an_album_cant_send_are_not_offered_again_and_again(fh) -> None:
    lib = fh.lib
    (lib.root / "trip/IMG_9.HEIC").write_bytes(b"\x00" * 50)            # no JPEG copy
    (lib.root / "trip/IMG_8.HEIC").write_bytes(b"\x00" * 50)            # with one
    (lib.root / "trip/IMG_8.jpg").write_bytes(_jpeg(color=(1, 1, 1)))
    (lib.root / "trip/broken.jpg").write_bytes(b"\xff\xd8 not really")  # won't rebuild
    await _sync(lib)
    ids = {r[1]: int(r[0]) for r in await _q("SELECT id, rel_path FROM media_items")}
    await _mark_received(ids["trip/c.jpg"], fh)
    async with session_scope() as s:
        aid = await org.create_album(s, org.Viewer(admin=True), "Mixed", False)
        await s.execute(text("INSERT INTO photo_album_items (album_id, item_id) SELECT :a, unnest(CAST(:i AS bigint[]))"),
                        {"a": aid, "i": [ids[k] for k in ("trip/a.jpg", "trip/c.jpg", "trip/IMG_9.HEIC",
                                                         "trip/IMG_8.HEIC", "trip/broken.jpg")]})
    await shares.share_album(fh.admin, aid, "fthem")
    await shares.prepare_pending()
    before = (await _q("SELECT count(*) FROM friend_shares WHERE direction = 'out'"))[0][0]
    for _ in range(3):
        await shared_albums.sync_local()
        await shares.prepare_pending()
    assert (await _q("SELECT count(*) FROM friend_shares WHERE direction = 'out'"))[0][0] == before
    skips = {(r[0], r[1]) for r in await _q("SELECT item_id, why FROM friend_shared_album_skips")}
    assert (ids["trip/c.jpg"], "received") in skips and (ids["trip/IMG_9.HEIC"], "heic") in skips
    assert (ids["trip/broken.jpg"], "refused") in skips


async def test_2_a_photo_with_an_edit_goes_as_the_edit(fh) -> None:
    """HEIC-ON-PHONE section 6 (V116): a photo goes as the member Photos
    shows, the edit when there is one (else the JPEG copy), once."""
    lib = fh.lib
    (lib.root / "trip/IMG_7.HEIC").write_bytes(b"\x00" * 50)
    (lib.root / "trip/IMG_7.jpg").write_bytes(_jpeg(color=(1, 2, 3)))
    (lib.root / "trip/IMG_7-Edited.JPG").write_bytes(_jpeg(color=(9, 9, 9)))
    (lib.root / "trip/DSC_1.jpg").write_bytes(_jpeg(color=(4, 5, 6)))        # an original JPEG
    (lib.root / "trip/dsc_1-edited.jpg").write_bytes(_jpeg(color=(7, 8, 9)))  # and its edit
    await _sync(lib)
    ids = {r[1]: int(r[0]) for r in await _q("SELECT id, rel_path FROM media_items")}
    edit, jpeg_edit = ids["trip/IMG_7-Edited.JPG"], ids["trip/dsc_1-edited.jpg"]
    async with session_scope() as s:
        got = await shares.pick(s, [ids["trip/IMG_7.HEIC"], ids["trip/IMG_7.jpg"], edit, ids["trip/DSC_1.jpg"]])
    assert sorted(got.ids) == sorted([edit, jpeg_edit]) and got.heic == 0


async def test_3_an_offer_cant_target_this_houses_own_album_or_a_list(fh) -> None:
    async with session_scope() as s:
        aid = await org.create_album(s, org.Viewer(admin=True), "Ours", False)
        await org.add_items(s, aid, [fh.ids["trip/a.jpg"]])
    ours = bytes.fromhex((await shares.share_album(fh.admin, aid, "fthem"))["space_id"])
    env, offer = _offer_env(fh, [(secrets.token_bytes(16), _jpeg())], space_id=ours)
    await _deliver(fh, env)
    assert await _state_of(offer.share_id) == ("declined", "damaged")
    # Accepting checks again: a space that turned into something else is refused.
    lst = secrets.token_bytes(16)
    env2, offer2 = _offer_env(fh, [(secrets.token_bytes(16), _jpeg())], space_id=lst)
    await _deliver(fh, env2)
    await _q("INSERT INTO friend_houses_spaces (id, kind, house_key, friend_id, state, origin, title, clock) "
             "VALUES (:i, 'list', :h, 'fthem', 'active', 'them', 'Groceries', 1)", i=lst, h=fh.them.house_key)
    with pytest.raises(shares.ShareError) as e:
        await shares.accept(fh.admin, offer2.share_id.hex(), allow_sender=True)
    assert e.value.code == 409


class _FakeProc:
    def __init__(self, out: bytes, rc: int = 0) -> None:
        import asyncio

        self.stdout = asyncio.StreamReader()
        self.stdout.feed_data(out)
        self.stdout.feed_eof()
        self.stdin = SimpleNamespace(write=lambda b: None, close=lambda: None, drain=self._drain)
        self.returncode = None
        self._rc = rc

    async def _drain(self):
        return None

    async def wait(self):
        self.returncode = self._rc
        return self._rc


async def test_4_the_decoders_answer_is_read_in_bounds() -> None:
    import struct as _struct

    ok = _struct.pack(">IIB", 2, 1, 3) + b"\x01" * 6
    assert await photo_decoder.read_answer(_FakeProc(ok), b"x") == (2, 1, 3, b"\x01" * 6)
    for bad in (_struct.pack(">IIB", 10_000, 5_000, 3),                 # past 40 MP: refused on the header
                _struct.pack(">IIB", 2, 1, 3) + b"\x01" * 5,            # short
                ok + b"\x00",                                           # more than it said
                b"\x00\x00"):                                           # no header
        with pytest.raises(photo_decoder.PhotoRejected):
            await photo_decoder.read_answer(_FakeProc(bad), b"x")
    with pytest.raises(photo_decoder.PhotoRejected):
        await photo_decoder.read_answer(_FakeProc(ok, rc=2), b"x")     # a failed exit


async def test_5_an_ended_share_stays_ended(fh, monkeypatch) -> None:
    stopped = []
    monkeypatch.setattr(st, "stop", lambda sid: stopped.append(sid))
    out = await shares.send_photos(fh.admin, "fthem", [fh.ids["trip/a.jpg"]])
    sid = bytes.fromhex(out["id"])
    body = sw.encode_state(sw.State(sid, "cancelled", int(dw.Reason.CANCELLED)))
    env = fe.signed(fh.them, kind=fe.KIND_SHARE, to=fh.us.house_key, body=body, epoch=b"\x09" * 8, seq=2,
                    sent_at=int(time.time()))
    await _deliver(fh, env)
    assert stopped == [sid] and (await _state_of(sid))[0] == "cancelled"
    await shares._set_state(sid, "waiting", reason="no_packets")
    await shares._set_state(sid, "failed", reason="damaged")
    assert (await _state_of(sid))[0] == "cancelled"
    # A photo finishing after the share was cancelled never lands.
    data = _jpeg()
    env2, offer2 = _offer_env(fh, [(secrets.token_bytes(16), data)])
    await _deliver(fh, env2)
    await shares.accept(fh.admin, offer2.share_id.hex(), allow_sender=True)
    await shares.cancel(fh.adult, offer2.share_id.hex())
    await _land(fh, offer2, [data])
    assert not await _q("SELECT 1 FROM friend_shared_photos WHERE share_id = :i", i=offer2.share_id)


async def _faces_on() -> None:
    async with session_scope() as s:
        await switches.write(s, {**switches.DEFAULTS, "enabled": True, "faces": True})


def _emb(i: int):
    import numpy as np

    v = np.zeros(128, np.float32)
    v[i] = 1.0
    return v


async def test_6_and_7_received_faces_group_and_hand_edits_keep_them_theirs(fh) -> None:
    from domovoi.media_understanding import faces
    from domovoi.media_understanding.face_engine import Found

    await _faces_on()
    a, b = fh.ids["trip/a.jpg"], fh.ids["trip/b.jpg"]
    await _mark_received(a, fh)
    await _mark_received(b, fh)
    async with session_scope() as s:
        fa = (await faces.store(s, a, [Found([0, 0, 1, 1], 0.9, 0.9, _emb(0))]))[0]
        fb = (await faces.store(s, b, [Found([0, 0, 1, 1], 0.9, 0.9, _emb(0))]))[0]
        ga, gb = [(await s.execute(text("SELECT group_id FROM media_faces WHERE id = :f"), {"f": x})).scalar()
                  for x in (fa, fb)]
        assert ga == gb                                     # 6: the same friend's same face groups
        # Someone here names it by hand, then says "not this person": it goes
        # back among the friend's faces, never to this house's people.
        kid = fh.kid.person_id
        await faces.name_group(s, ga, kid)
        await faces.reject_face(s, fa)
        row = (await s.execute(text(
            "SELECT f.person_id, g.from_house FROM media_faces f JOIN face_groups g ON g.id = f.group_id "
            "WHERE f.id = :f"), {"f": fa})).first()
        assert row[0] is None and bytes(row[1]) == fh.them.house_key
        # A split keeps the group theirs.
        out = await faces.split_faces(s, [fb])
        house = (await s.execute(text("SELECT from_house FROM face_groups WHERE id = :g"),
                                  {"g": out["group_id"]})).scalar()
        assert bytes(house) == fh.them.house_key


async def test_9_two_photos_of_the_same_minute_never_overwrite_each_other(tmp_path) -> None:
    folder = tmp_path / "album"
    folder.mkdir()
    taken = int(time.time()) - 3600
    one = st.reserve_name(folder, taken, "jpg")
    two = st.reserve_name(folder, taken, "jpg")
    assert one != two and one.exists() and two.exists() and "(2)" in two.name


async def test_8_a_photo_left_in_a_from_friend_folder_stays_received(fh) -> None:
    data = _jpeg()
    env, offer = _offer_env(fh, [(secrets.token_bytes(16), data)])
    await _deliver(fh, env)
    await shares.accept(fh.admin, offer.share_id.hex(), allow_sender=True)
    await _land(fh, offer, [data])
    rel = (await _q("SELECT rel_path FROM friend_share_items WHERE share_id = :i", i=offer.share_id))[0][0]
    # A copy made inside that folder (Files): a new row with no mark.
    copy = fh.lib.root / rel.rsplit("/", 1)[0] / "copy.jpg"
    copy.write_bytes((fh.lib.root / rel).read_bytes())
    await _sync(fh.lib)
    cid = (await _q("SELECT id FROM media_items WHERE rel_path = :r", r=copy.relative_to(fh.lib.root).as_posix()))[0][0]
    with pytest.raises(shares.ShareError) as e:
        await shares.send_photos(fh.admin, "fthem", [cid])
    assert e.value.reason == "received_item"


async def test_low_offers_per_hour_type_length_and_a_bare_preview(fh) -> None:
    from fastapi import HTTPException

    from domovoi.friend_houses import share_routes

    # The type's first part: at most 40, as the database allows.
    with pytest.raises(sw.BadShare):
        body = sw.encode_offer(_offer_env(fh, [(secrets.token_bytes(16), _jpeg())])[1])
        sw.parse_offer(body.replace(b"\x0aimage/jpeg", b"\x2d" + b"a" * 41 + b"/jpe", 1))
    assert not sw._type_ok("a" * 41 + "/jpeg") and sw._type_ok("a" * 40 + "/" + "b" * 60)
    # Offers an hour from one friend, refused ones included.
    monkey = dr.OFFERS_PER_HOUR
    try:
        dr.OFFERS_PER_HOUR = 2
        sids = []
        for _ in range(3):
            env, offer = _offer_env(fh, [(secrets.token_bytes(16), _jpeg())])
            await _deliver(fh, env)
            sids.append(offer.share_id)
        assert not await _q("SELECT 1 FROM friend_shares WHERE id = :i", i=sids[2])
    finally:
        dr.OFFERS_PER_HOUR = monkey

    class _Req:
        async def json(self):
            return {}

    with pytest.raises(HTTPException) as e:
        await share_routes.photos_preview(_Req())
    assert e.value.status_code == 400


async def test_low_the_house_out_limit_pauses_a_share_mid_way() -> None:
    sid = secrets.token_bytes(16)
    st._SENT[sid] = {"friend_id": "nobody", "bytes": 0, "room": 3}
    try:
        st.on_helper_event({"ev": "share-sent", "share": sid.hex(), "bytes": 2})
        assert not st._SENT[sid].get("paused")
        st.on_helper_event({"ev": "share-sent", "share": sid.hex(), "bytes": 2})
        assert st._SENT[sid]["paused"]
    finally:
        st._SENT.pop(sid, None)


# ─── Testing's two-house run (2026-12-07) ────────────────────────────────


async def test_a_full_size_photo_over_what_the_friend_takes_is_refused_here(fh, monkeypatch) -> None:
    monkeypatch.setattr(photo_decoder, "MAX_INPUT", 100)     # every fixture photo is bigger
    pre = await shares.preview(fh.admin, item_ids=[fh.ids["trip/a.jpg"]], resize=False)
    assert pre["count"] == 0 and pre["too_big"] == 1
    assert pre["left_out"] == ["1 photo is too big to send at full size. "
                               "Tick \u201cMake photos smaller\u201d to send it."]
    assert (await shares.preview(fh.admin, item_ids=[fh.ids["trip/a.jpg"]], resize=True))["too_big"] == 0
    with pytest.raises(shares.ShareError) as e:
        await shares.send_photos(fh.admin, "fthem", [fh.ids["trip/a.jpg"], fh.ids["trip/b.jpg"]], resize=False)
    assert e.value.reason == "too_big" and str(e.value).startswith("2 photos are too big")
    # Made smaller, they go.
    assert (await shares.send_photos(fh.admin, "fthem", [fh.ids["trip/a.jpg"]], resize=True))["count"] == 1


async def test_the_friends_reason_for_saying_no_is_kept_and_shown(fh) -> None:
    out = await shares.send_photos(fh.admin, "fthem", [fh.ids["trip/a.jpg"]])
    sid = bytes.fromhex(out["id"])
    body = sw.encode_state(sw.State(sid, "declined", int(dw.Reason.TOO_BIG)))
    env = fe.signed(fh.them, kind=fe.KIND_SHARE, to=fh.us.house_key, body=body, epoch=b"\x09" * 8, seq=2,
                    sent_at=int(time.time()))
    await _deliver(fh, env)
    assert await _state_of(sid) == ("declined", "too_big")
    card = next(c for c in (await shares.listing(fh.admin, direction="out"))["shares"] if c["id"] == out["id"])
    assert card["text"] == "This is bigger than The Smiths's limit for one share."
    # A plain no stays a plain no.
    out2 = await shares.send_photos(fh.admin, "fthem", [fh.ids["trip/b.jpg"]])
    sid2 = bytes.fromhex(out2["id"])
    env2 = fe.signed(fh.them, kind=fe.KIND_SHARE, to=fh.us.house_key,
                     body=sw.encode_state(sw.State(sid2, "declined", int(dw.Reason.DECLINED))),
                     epoch=b"\x09" * 8, seq=3, sent_at=int(time.time()))
    await _deliver(fh, env2)
    card2 = next(c for c in (await shares.listing(fh.admin, direction="out"))["shares"] if c["id"] == out2["id"])
    assert card2["text"] == "The Smiths said no."


def test_counted_sentences_say_one_and_many_right() -> None:
    assert pp.received_left_out(1) == "1 photo came from a friend's house, so it won't be sent."
    assert pp.received_left_out(3) == "3 photos came from a friend's house, so they won't be sent."
    assert pp.heic_left_out(1) == "1 photo is in a format that can't be sent yet."
    assert pp.heic_left_out(4) == "4 photos are in a format that can't be sent yet."
    assert pp.received_left_out(1, "file", "files") == "1 file came from a friend's house, so it won't be sent."
    from domovoi.friend_houses import share_files

    assert share_files.secrets_left_out(1) == "Left out: 1 file that looks like passwords or keys."
    assert share_files.secrets_left_out(2) == "Left out: 2 files that look like passwords or keys."
    base = {"friend_name": "Birch House", "direction": "in", "state": "offered", "item_count": 1,
            "total_bytes": 10, "sender_name": "Ana"}
    assert shares.sentence(base).startswith("Ana at Birch House wants to send you photos: 1 photo,")
    assert shares.sentence({**base, "direction": "out", "state": "moving", "items_done": 0}) == \
        "Sending: 0 of 1 photo."
    assert shares.sentence({**base, "state": "checking", "held": 1}) == "Waiting for an adult to check 1 photo."
    # r18: a reason reads as one; a person still reads "by".
    assert shares.sentence({**base, "state": "cancelled", "cancelled_by": shares.FRIENDSHIP_ENDED}) ==         "Cancelled: the friendship ended."
    assert shares.sentence({**base, "state": "cancelled", "cancelled_by": "an admin"}) == "Cancelled by an admin."


# ─── Testing r17 ─────────────────────────────────────────────────────────


async def test_r17_landing_is_bounded_and_a_transient_failure_is_tried_again(monkeypatch) -> None:
    import asyncio

    monkeypatch.setattr(st, "LAND_RETRIES", (0.0, 0.0, 0.0))
    monkeypatch.setattr(st, "_LAND_SEM", {})
    live = {"now": 0, "max": 0}
    calls: dict[int, int] = {}

    async def fn(sid, idx, ctx):
        live["now"] += 1
        live["max"] = max(live["max"], live["now"])
        try:
            await asyncio.sleep(0.01)
            calls[idx] = calls.get(idx, 0) + 1
            if idx == 0 and calls[idx] < 3:
                raise st.Transient("TooManyConnectionsError")
            if idx == 1:
                raise st.Transient("DecoderBusy")       # never gets better
            return True
        finally:
            live["now"] -= 1

    got = await asyncio.gather(*(st.land_bounded(fn, b"s" * 16, i, {}) for i in range(10)))
    assert live["max"] <= st.LAND_AT_ONCE
    assert got[0] is True and calls[0] == 3              # tried again, then landed
    assert got[1] is False and calls[1] == 4             # every try, then left pending (asked for again)
    assert all(got[2:])

    class TooManyConnectionsError(Exception):
        pass

    wrapped = RuntimeError("db")
    wrapped.orig = TooManyConnectionsError()
    assert st.is_transient(wrapped) and not st.is_transient(ValueError("damaged"))


async def test_r17_a_busy_decoder_keeps_the_photo_pending_with_its_file(fh, monkeypatch) -> None:
    data = _jpeg()
    env, offer = _offer_env(fh, [(secrets.token_bytes(16), data)])
    await _deliver(fh, env)
    await shares.accept(fh.admin, offer.share_id.hex(), allow_sender=True)

    async def busy(_data):
        raise photo_decoder.DecoderBusy("no decoder yet")

    monkeypatch.setattr(photo_decoder, "DECODER", busy)
    inbox = fh.tmp / "fh" / "direct" / "in"
    inbox.mkdir(parents=True, exist_ok=True)
    part = inbox / f"{offer.share_id.hex()}-0.part"
    part.write_bytes(data)
    ctx = {"index": [(len(data), pp.hashlist_digest(data))], "resize": True, "friend_name": "The Smiths",
           "house_key": fh.them.house_key, "friend_id": "fthem", "album_name": None, "album_id": None,
           "space_id": None}
    with pytest.raises(st.Transient):
        await st.land(offer.share_id, 0, ctx)
    assert part.exists()
    assert (await _q("SELECT state FROM friend_share_items WHERE share_id = :i", i=offer.share_id))[0][0] == "pending"


async def test_r17_the_sender_is_up_to_date_only_when_the_friend_says_everything_landed(fh) -> None:
    out = await shares.send_photos(fh.admin, "fthem", [fh.ids["trip/a.jpg"], fh.ids["trip/b.jpg"]])
    sid = bytes.fromhex(out["id"])

    async def state(s_, have=()):
        env = fe.signed(fh.them, kind=fe.KIND_SHARE, to=fh.us.house_key,
                        body=sw.encode_state(sw.State(sid, s_, 0, tuple(have))), epoch=b"\x09" * 8,
                        seq=secrets.randbelow(10 ** 6) + 10, sent_at=int(time.time()))
        await _deliver(fh, env)

    await state("accepted")
    # The link finished: the sender waits for the friend's word.
    await _q("UPDATE friend_shares SET state = 'accepted' WHERE id = :i", i=sid)
    card = next(c for c in (await shares.listing(fh.admin, direction="out"))["shares"] if c["id"] == out["id"])
    assert card["text"] == "Sent. Waiting for The Smiths to say everything arrived."
    # The friend asks again for what didn't land (item 1): it moves again.
    await state("accepted", have=(0,))
    assert (await _state_of(sid))[0] == "waiting"
    rows = await _q("SELECT idx, state FROM friend_share_items WHERE share_id = :i ORDER BY idx", i=sid)
    assert rows == [(0, "have"), (1, "pending")]
    await state("done")
    assert (await _state_of(sid))[0] == "done"
    assert (await _q("SELECT state FROM friend_share_items WHERE share_id = :i AND idx = 1", i=sid))[0][0] == "done"


async def test_friend_7_an_album_offer_withdrawn_before_anyone_followed_it_leaves_nothing(fh) -> None:
    ids = [secrets.token_bytes(16) for _ in range(3)]
    for n, space_id in enumerate(ids):
        await shared_albums.on_batch(await _friend_row(), sp.Batch(space_id, sp.KIND_ALBUM, (
            sp.Op("share", 1, value=f"Album {n}"), sp.Op("leave", 2))))
    assert await _q("SELECT count(*) FROM friend_houses_spaces WHERE kind = 'album'") == [(0,)]
    assert await _q("SELECT count(*) FROM friend_houses_space_ops") == [(0,)]


async def test_friend_4_a_friend_cant_ask_for_the_same_share_for_ever(fh) -> None:
    out = await shares.send_photos(fh.admin, "fthem", [fh.ids["trip/a.jpg"]])
    sid = bytes.fromhex(out["id"])
    shares._RESENDS.clear()

    async def accepted():
        env = fe.signed(fh.them, kind=fe.KIND_SHARE, to=fh.us.house_key,
                        body=sw.encode_state(sw.State(sid, "accepted", 0, ())), epoch=b"\x09" * 8,
                        seq=secrets.randbelow(10 ** 6) + 10, sent_at=int(time.time()))
        await _deliver(fh, env)

    await accepted()                                         # the first accept
    for _ in range(shares.MAX_RESENDS):
        await _q("UPDATE friend_shares SET state = 'accepted' WHERE id = :i", i=sid)
        await accepted()
        assert (await _state_of(sid))[0] == "waiting"
    await _q("UPDATE friend_shares SET state = 'accepted' WHERE id = :i", i=sid)
    await accepted()
    assert (await _state_of(sid))[0] == "failed"


async def test_r17_a_share_moving_when_the_core_stopped_moves_again_after_boot(fh) -> None:
    out = await shares.send_photos(fh.admin, "fthem", [fh.ids["trip/a.jpg"]])
    sid = bytes.fromhex(out["id"])
    await _q("UPDATE friend_shares SET state = 'moving' WHERE id = :i", i=sid)
    await shares.startup_clean()
    assert (await _state_of(sid))[0] == "waiting"


async def test_r17_unfriending_stops_shares_at_once_and_tells_the_friend(fh, monkeypatch) -> None:
    from domovoi.friend_houses import friending
    from domovoi.friend_houses import messages as fm

    flushed: list = []

    async def flush(house):
        flushed.append(house)
        return 0

    monkeypatch.setattr(fm, "flush", flush)
    stopped: list = []
    monkeypatch.setattr(st, "stop", lambda sid: stopped.append(sid))
    out = await shares.send_photos(fh.admin, "fthem", [fh.ids["trip/a.jpg"]])
    sid = bytes.fromhex(out["id"])
    async with session_scope() as s:
        aid = await org.create_album(s, org.Viewer(admin=True), "Trip", False)
        await org.add_items(s, aid, [fh.ids["trip/b.jpg"]])
    space = bytes.fromhex((await shares.share_album(fh.admin, aid, "fthem"))["space_id"])
    assert await shares.before_unfriend("fthem") == 2
    assert (await _state_of(sid))[0] == "cancelled" and sid in stopped
    envs = [sw.parse_body(fe.parse(e, sender=fh.us.house_key, recipient=fh.them.house_key).body)
            for _m, e in await shares.queued_envelopes(fh.them.house_key)]
    assert any(isinstance(x, sw.State) and x.share_id == sid and x.state == "cancelled" for x in envs)
    assert (await _q("SELECT state FROM friend_houses_spaces WHERE id = :i", i=space))[0][0] == "left"
    assert (await _q("SELECT count(*) FROM friend_houses_space_ops WHERE space_id = :i AND op = 'leave'",
                     i=space))[0][0] == 1
    assert flushed == [fh.them.house_key]
    # The removal itself runs it first.
    called: list = []

    async def before(fid_, tell=True):
        called.append((fid_, tell))
        return 0

    monkeypatch.setattr(shares, "before_unfriend", before)

    async def reconcile(*_why):
        return None

    monkeypatch.setattr(friending, "_service", lambda: SimpleNamespace(reconcile=reconcile,
                                                                      spawn=lambda c, n: c.close()))
    assert await friending.unfriend("fthem")
    assert called == [("fthem", True)]


async def test_r17_the_reason_shows_on_both_sides_and_an_admin_is_lower_case(fh, monkeypatch) -> None:
    monkeypatch.setattr(photo_decoder, "MAX_INPUT", 100)     # every offered photo is too big here
    env, offer = _offer_env(fh, [(secrets.token_bytes(16), _jpeg())])
    await _deliver(fh, env)
    monkeypatch.setattr(photo_decoder, "MAX_INPUT", 64 * 1024 * 1024)
    env2, offer2 = _offer_env(fh, [(secrets.token_bytes(16), _jpeg())])
    await _deliver(fh, env2)
    await shares.decline(fh.adult, offer2.share_id.hex())
    cards = {c["id"]: c for c in (await shares.listing(fh.adult, direction="in"))["shares"]}
    assert cards[offer.share_id.hex()]["text"] == "Declined: it's bigger than this house's limit for one share."
    assert cards[offer2.share_id.hex()]["text"] == "Declined by Sam."
    out = await shares.send_photos(fh.admin, "fthem", [fh.ids["trip/a.jpg"]])
    await shares.cancel(fh.admin, out["id"])
    card = next(c for c in (await shares.listing(fh.admin, direction="out"))["shares"] if c["id"] == out["id"])
    assert card["text"] == "Cancelled by an admin."


async def test_r17_bytes_count_toward_today_as_they_move(fh) -> None:
    import asyncio

    async def today(direction):
        r = await _q("SELECT coalesce(sum(bytes), 0) FROM friend_houses_direct_usage WHERE day = current_date "
                     "AND friend_id = 'fthem' AND direction = :d", d=direction)
        return int(r[0][0])

    # Sending: counted as the helper reports chunks, and what's left at the
    # end (a cancel, a crash) too.
    sid = secrets.token_bytes(16)
    st._SENT[sid] = {"friend_id": "fthem", "bytes": 0, "room": 10 ** 12}
    try:
        for _ in range(5):
            st.on_helper_event({"ev": "share-sent", "share": sid.hex(), "bytes": pp.CHUNK})
        await asyncio.gather(*list(st._LANDING))
        assert await today("out") == 4 * pp.CHUNK            # recorded every 4 MiB
        st._record_sent(st._SENT[sid], all_of_it=True)
        await asyncio.gather(*list(st._LANDING))
        assert await today("out") == 5 * pp.CHUNK
    finally:
        st._SENT.pop(sid, None)
    # Receiving: counted with the have-list, the real bytes.
    ctx = {"friend_id": "fthem", "dirty": {0}, "have": {0: bytearray([1])}, "new_bytes": 1234}
    out = await shares.send_photos(fh.admin, "fthem", [fh.ids["trip/a.jpg"]])
    await st._flush_have(bytes.fromhex(out["id"]), ctx)
    assert await today("in") == 1234


async def test_r17_the_senders_progress_moves(fh) -> None:
    out = await shares.send_photos(fh.admin, "fthem", [fh.ids["trip/a.jpg"], fh.ids["trip/b.jpg"]])
    sid = bytes.fromhex(out["id"])
    await _q("UPDATE friend_share_items SET size_bytes = 1000 WHERE share_id = :i", i=sid)
    await _q("UPDATE friend_shares SET state = 'moving', total_bytes = 2000 WHERE id = :i", i=sid)

    async def text_now():
        return next(c for c in (await shares.listing(fh.admin, direction="out"))["shares"]
                    if c["id"] == out["id"])["text"]

    assert await text_now() == "Sending: 0 of 2 photos."
    await st._sent_progress(sid, 1200)
    assert await text_now() == "Sending: 1 of 2 photos."
    await st._sent_progress(sid, 900)
    assert await text_now() == "Sending: 2 of 2 photos."



def test_r17_the_album_folder_is_the_friends_title_not_cut_short() -> None:
    assert st.album_folder_name("Summer 2006", "Maple House") == "Summer 2006"
    assert st.album_folder_name("From Maple House: Summer 2006", "Maple House") == "Summer 2006"
    assert st.album_folder_name(None, "Maple House") == "Photos"
    assert st.album_folder_name("From Maple House", "Maple House") == "Photos"
    long = "Our trip to the coast and the mountains, summer of 2006, with the whole family"
    assert st.album_folder_name(long, "Maple House") == long          # 80 characters: whole
    assert st.album_folder_name("a/b: c", "Maple House") == "a b c"
    assert st.album_folder_name("From Maple Houses Trip", "Maple House") == "From Maple Houses Trip"


# ─── Testing r19 ─────────────────────────────────────────────────────────


async def test_r19_an_accept_moves_first_and_a_kick_during_a_tick_is_never_lost(monkeypatch) -> None:
    """r18: shares waited 2-3 minutes after accept. Moving runs first in a
    tick (never behind other shares' preparing), and a kick that lands while
    a tick runs runs that tick once more."""
    import asyncio

    calls: list[str] = []
    gate = asyncio.Event()

    async def start_ready():
        calls.append("move")
        return 0

    async def slow_prepare():
        calls.append("prepare")
        await gate.wait()

    async def nothing():
        calls.append("x")

    monkeypatch.setattr(st, "start_ready", start_ready)
    monkeypatch.setattr(shares, "prepare_pending", slow_prepare)
    monkeypatch.setattr(shares, "expire", nothing)
    monkeypatch.setattr(shares, "stop_for_gone_friends", nothing)
    monkeypatch.setattr(shared_albums, "sync_local", nothing)
    first = asyncio.create_task(shares.tick())
    await asyncio.sleep(0.05)
    assert calls[0] == "move"                          # before anything slower
    await shares.tick()                                # the accept's kick, mid-tick: noted
    gate.set()
    await first
    assert calls.count("prepare") == 2 and calls.count("move") == 4   # it ran once more


async def test_r19_a_failed_attempt_is_tried_again_soon_but_not_forever(monkeypatch) -> None:
    spawned: list = []
    monkeypatch.setattr(shares, "_service", lambda: SimpleNamespace(spawn=lambda c, n: spawned.append(c)))
    monkeypatch.setattr(st, "_SOON", {})
    sid = b"\x01" * 16
    for _ in range(st.RETRY_SOON_MAX + 2):
        st._retry_soon(sid)
    assert len(spawned) == st.RETRY_SOON_MAX
    for c in spawned:
        c.close()
    assert {"no_packets", "busy", "helper_down"} <= st.RETRY_SOON


async def test_r19_a_renamed_album_keeps_its_first_folder(tmp_path) -> None:
    """r18: after a rename at the friend's house, new photos went to a second
    folder ("Summer 2024/" beside "Summer 200/"). The folder is the one the
    album's photos already land in, keyed by the album, not its title."""
    class _S:
        def __init__(self, rel):
            self.rel = rel

        async def execute(self, *_a, **_k):
            return SimpleNamespace(scalar=lambda: self.rel)

    assert await st.album_folder_of(_S("From Maple House/Summer 200/2024-07-23 0810.jpg"), b"\x01" * 16) == \
        "From Maple House/Summer 200"
    assert await st.album_folder_of(_S(None), b"\x01" * 16) is None      # nothing arrived yet: its title
    root = tmp_path / "Pictures"
    root.mkdir()
    assert st._kept_folder(root, "From Maple House/Summer 200") == root / "From Maple House" / "Summer 200"
    assert st._kept_folder(root, "../outside") is None
    assert st._kept_folder(root, None) is None


async def test_r19_bytes_sent_before_a_stop_still_count_at_the_sender(fh, monkeypatch) -> None:
    """r18: across a core restart the sender's 'out' usage came up short by
    what moved since the last report: the write was spawned while the task
    was being cancelled, and never ran. It is awaited now."""
    import asyncio

    out = await shares.send_photos(fh.admin, "fthem", [fh.ids["trip/a.jpg"]])
    sid = bytes.fromhex(out["id"])
    outbox, _in = shares.ensure_staging()
    name = f"{sid.hex()}-0.jpg"
    (outbox / name).write_bytes(b"x" * 10)
    await _q("UPDATE friend_share_items SET staged = :n, size_bytes = 10 WHERE share_id = :i", n=name, i=sid)
    started = asyncio.Event()

    async def run_initiator(f, purpose, total, work):
        for _ in range(3):
            st.on_helper_event({"ev": "share-sent", "share": sid.hex(), "bytes": pp.CHUNK})
        started.set()
        await asyncio.sleep(3600)

    async def friend(**_k):
        return SimpleNamespace(id="fthem", name="The Smiths")

    async def settings():
        return dr.Settings()

    async def usage(_f):
        return {"house_out": 0, "house_in": 0, "friend_in": 0, "friend_out": 0}

    monkeypatch.setattr(ds, "friend", friend)
    monkeypatch.setattr(ds, "load_settings", settings)
    monkeypatch.setattr(ds, "usage_today", usage)
    monkeypatch.setattr(ds, "run_initiator", run_initiator)
    task = asyncio.create_task(st._run_out(sid, "fthem"))
    await asyncio.wait_for(started.wait(), 10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    r = await _q("SELECT coalesce(sum(bytes), 0) FROM friend_houses_direct_usage WHERE day = current_date "
                 "AND friend_id = 'fthem' AND direction = 'out'")
    assert int(r[0][0]) == 3 * pp.CHUNK


async def test_r20_core_shutdown_writes_the_senders_unrecorded_bytes(fh) -> None:
    """r20 (and r18): after a core restart the sender's 'out' was short by
    exactly what it had sent since its last 2 MiB write (1,054,028 bytes):
    the share's task wrote it only after the core had stopped. Shutdown now
    writes it, after the helper stopped."""
    import asyncio

    sid = secrets.token_bytes(16)
    st._SENT[sid] = {"friend_id": "fthem", "bytes": 0, "room": 10 ** 12, "unrecorded": 0}
    try:
        for _ in range(3):
            st.on_helper_event({"ev": "share-sent", "share": sid.hex(), "bytes": pp.CHUNK})
        await asyncio.gather(*list(st._LANDING))
        await ds.shutdown()
        r = await _q("SELECT coalesce(sum(bytes), 0) FROM friend_houses_direct_usage WHERE day = current_date "
                     "AND friend_id = 'fthem' AND direction = 'out'")
        assert int(r[0][0]) == 3 * pp.CHUNK
    finally:
        st._SENT.pop(sid, None)


# ─── R8-FHCORE-2: what a friend can make this house store per album ─────


async def _ops_in(space_id: bytes) -> int:
    return int((await _q("SELECT count(*) FROM friend_houses_space_ops WHERE space_id = :s AND direction = 'in'",
                         s=space_id))[0][0])


async def test_r8_an_offered_album_keeps_only_what_shows_the_invite(fh) -> None:
    space_id = secrets.token_bytes(16)
    friend = await _friend_row()
    await shared_albums.on_batch(friend, sp.Batch(space_id, sp.KIND_ALBUM, (sp.Op("share", 1, value="Summer"),)))
    lamport = 2
    for _ in range(5):
        ops = []
        for _ in range(100):
            ops.append(sp.Op("add", lamport, secrets.token_bytes(16)))
            lamport += 1
        await shared_albums.on_batch(friend, sp.Batch(space_id, sp.KIND_ALBUM, tuple(ops)))
    assert await _ops_in(space_id) == 1  # the share; no photo changes stored before anyone accepts
    titles = tuple(sp.Op("title", 1000 + i, value=f"T{i}") for i in range(60))
    await shared_albums.on_batch(friend, sp.Batch(space_id, sp.KIND_ALBUM, titles))
    assert await _ops_in(space_id) <= shared_albums.MAX_INVITED_OPS


async def test_r8_an_accepted_album_keeps_a_bounded_number_of_changes(fh, monkeypatch) -> None:
    monkeypatch.setattr(shared_albums, "OPS_KEPT", 50)
    space_id, offer, datas, items = await _album_share(fh, photos=1)
    await shares.accept(fh.admin, offer.share_id.hex(), allow_sender=True)
    friend = await _friend_row()
    lamport = 10
    for _ in range(3):
        ops = []
        for _ in range(100):
            ops.append(sp.Op("add", lamport, secrets.token_bytes(16)))
            lamport += 1
        await shared_albums.on_batch(friend, sp.Batch(space_id, sp.KIND_ALBUM, tuple(ops)))
    assert await _ops_in(space_id) <= 50


async def test_r8_a_remove_for_a_photo_never_announced_stores_nothing(fh) -> None:
    space_id, offer, datas, items = await _album_share(fh, photos=1)
    await shares.accept(fh.admin, offer.share_id.hex(), allow_sender=True)
    friend = await _friend_row()
    stranger, announced = secrets.token_bytes(16), secrets.token_bytes(16)
    await shared_albums.on_batch(friend, sp.Batch(space_id, sp.KIND_ALBUM, (
        sp.Op("remove", 10, stranger), sp.Op("add", 11, announced), sp.Op("remove", 12, announced))))
    rows = await _q("SELECT photo_id, state FROM friend_shared_photos WHERE space_id = :s AND direction = 'in' "
                    "AND item_id IS NULL", s=space_id)
    # Only the photo the friend announced is remembered as removed, so its late arrival is dropped.
    assert [(bytes(r[0]), r[1]) for r in rows] == [(announced, "removed")]


async def test_r8_removing_the_friend_clears_what_its_albums_left(fh) -> None:
    space_id, offer, datas, items = await _album_share(fh, photos=1)
    await shares.accept(fh.admin, offer.share_id.hex(), allow_sender=True)
    friend = await _friend_row()
    pid = secrets.token_bytes(16)
    await shared_albums.on_batch(friend, sp.Batch(space_id, sp.KIND_ALBUM, (
        sp.Op("add", 10, pid), sp.Op("remove", 11, pid))))
    assert await _ops_in(space_id) >= 2
    async with session_scope() as s:
        await store.delete_friend(s, "fthem")
    assert await _ops_in(space_id) == 0
    assert not await _q("SELECT 1 FROM friend_shared_photos WHERE space_id = :s AND item_id IS NULL", s=space_id)


def test_the_web_sheets_show_the_servers_hold_lines() -> None:
    """R8-SHARE-3 / R8-SHARE-4: the lines the server sends about photos not
    checked for faces are on screen (unchecked_line, checking_line), and
    no sheet says "an adult" checks them: approving needs an admin."""
    from pathlib import Path

    src = (Path(__file__).resolve().parents[2] / "web" / "static" / "friend_shares.jsx").read_text(encoding="utf-8")
    assert "pre.unchecked_line" in src and "pre.checking_line" in src and "pre.children_line" in src
    assert "an adult to check" not in src


# ─── R8M-DIRECT-3: the free-disk floor holds while bytes arrive ──────────


def _fake_disk(free: int):
    total = 100 * 1024 ** 3
    return lambda _p: SimpleNamespace(total=total, used=total - free, free=free)


async def test_r8m_accepted_shares_still_to_arrive_count_against_the_floor(fh, monkeypatch) -> None:
    floor = 10 * 1024 ** 3
    e1, o1 = _offer_env(fh, [(secrets.token_bytes(16), _jpeg())])
    e2, o2 = _offer_env(fh, [(secrets.token_bytes(16), _jpeg(color=(1, 2, 3), size=(640, 480)))])
    assert await _deliver(fh, e1) and await _deliver(fh, e2)
    # room for either share alone, not for both
    monkeypatch.setattr(shares.shutil, "disk_usage", _fake_disk(floor + o1.total + o2.total // 2))
    got = await shares.accept(fh.admin, o1.share_id.hex(), allow_sender=True)
    assert got["state"] == "waiting"
    async with session_scope() as s:
        assert await st.committed_bytes(s) == o1.total
    with pytest.raises(shares.ShareError) as e:
        await shares.accept(fh.admin, o2.share_id.hex())
    assert e.value.reason == "disk_full"
    # The decline is kept (and queued for the friend), not rolled back with the refusal.
    async with session_scope() as s:
        state = (await s.execute(text("SELECT state, reason FROM friend_shares WHERE id = :i"),
                                 {"i": o2.share_id})).one()
    assert tuple(state) == ("declined", "disk_full")


async def test_r8m_bytes_arriving_stop_at_the_floor_and_the_share_pauses(fh, monkeypatch) -> None:
    sid = secrets.token_bytes(16).hex()
    big = 4 * pp.CHUNK
    monkeypatch.setattr(st, "DISK_CHECK_EVERY", 2 * pp.CHUNK)
    cancelled = []
    monkeypatch.setattr(st, "_cancel_attempt", lambda fid: cancelled.append(fid))
    low = [False]
    monkeypatch.setattr(st, "below_floor", lambda: low[0])
    st._IN[sid] = {"friend_id": "fthem", "hashlist": b"", "count": 1, "have": {}, "index": [(big, b"")],
                   "sizes": {0: big}, "dirty": set(), "flushed": 1e18, "bytes": 0, "room": 10 * big}
    try:
        st.on_helper_event({"ev": "share-chunk", "share": sid, "item": 0, "chunk": 0})
        st.on_helper_event({"ev": "share-chunk", "share": sid, "item": 0, "chunk": 1})   # disk is fine
        assert not st._IN[sid].get("paused") and not cancelled
        low[0] = True
        st.on_helper_event({"ev": "share-chunk", "share": sid, "item": 0, "chunk": 2})
        st.on_helper_event({"ev": "share-chunk", "share": sid, "item": 0, "chunk": 3})   # now under the floor
        assert st._IN[sid]["paused"] == "disk_full" and st._IN[sid]["stopped"]
        assert cancelled == ["fthem"]
    finally:
        st._IN.pop(sid, None)


async def test_r8m_no_attempt_is_answered_while_the_disk_is_at_its_floor(fh, monkeypatch) -> None:
    env, offer = _offer_env(fh, [(secrets.token_bytes(16), _jpeg())])
    assert await _deliver(fh, env)
    monkeypatch.setattr(shares.shutil, "disk_usage", _fake_disk(10 * 1024 ** 3 + 10 * offer.total))
    await shares.accept(fh.admin, offer.share_id.hex(), allow_sender=True)
    monkeypatch.setattr(st, "disk_room", lambda: (50 * 1024 ** 3, 10 * 1024 ** 3))
    assert await st.expects("fthem") is None
    monkeypatch.setattr(st, "disk_room", lambda: (1024, 10 * 1024 ** 3))
    assert await st.expects("fthem") is dw.Reason.BUSY            # the friend's house tries again later
    assert (await _q("SELECT state, reason FROM friend_shares WHERE id = :i", i=offer.share_id))[0] == \
        ("paused", "disk_full")
    card = (await shares.listing(fh.admin, direction="in"))["shares"][0]
    assert card["text"].startswith("Paused: this house is running low on room")
