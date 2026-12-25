"""Shared albums between friend houses, kept in step ONE way (1.6.0, P2).

Design note 1.6.0/FRIEND-SHARES.md section 1.1, owner question 5. An album
here shared with a friend house is the source; the friend's copy, an album
in its own Photos, follows it. It rides the shared-state layer
(:mod:`domovoi.friend_houses.spaces`, a space of kind ``album``): small
signed ``KIND_SPACE`` batches over Tor carry ``share``, ``add``,
``remove``, ``title`` and ``leave``; the photos themselves move as
``KIND_SHARE`` offers over fast transfer (:mod:`domovoi.friend_houses.shares`).

* **At the source** (:func:`sync_local`, every pass): photos added to the
  album become a new offer (only this house's own photos: received ones
  stay here, owner question 8); photos taken out become ``remove``; a
  rename becomes ``title``; a deleted album or "Stop sharing" becomes
  ``leave``. Hearts, captions, tags, faces, names and places never leave.
* **At the follower** (:func:`on_batch`): only ops whose author is the
  space's origin house apply (any other ``add`` or ``remove`` is refused
  and logged); ``remove`` is final, and the received file is deleted too
  unless someone here hearted it or put it in another album (owner
  question 6); a rename shows as "<friend> calls it <name>"; ``leave``
  turns the copy into an ordinary album. A received photo deleted here is
  marked hidden: never sent again, and the sender isn't told.
"""

from __future__ import annotations

import logging
import secrets
import time
from typing import Any

from sqlalchemy import text

from domovoi.friend_houses import envelope as fe
from domovoi.friend_houses import identity as fid
from domovoi.friend_houses import spaces as sp

log = logging.getLogger("domovoi.friend_houses.shares")

MAX_ALBUMS_OFFERED_PER_FRIEND = 10
# What a friend can make this house store per album, as for shared lists
# (shared_lists.py: MAX_WAITING_OPS, MAX_ITEMS_KEPT, OPS_KEPT; R8-FHCORE-2).
MAX_INVITED_OPS = 20      # an offered album keeps only what shows the invite: its share and title changes
MAX_PHOTOS_KEPT = 5_000   # "removed" markers an album remembers for photos that haven't arrived yet
OPS_KEPT = 2_000          # applied changes from a friend kept for spotting repeats


def _db():
    from domovoi.friend_houses import store

    return store.gated_session()  # level 0 of the lock order (store.py)


async def _queue_ops(s: Any, space_id: bytes, house_key: bytes, ops: list[sp.Op]) -> None:
    from domovoi.friend_houses import messages

    keys = fid.load()
    if keys is None or not ops:
        return
    for start in range(0, len(ops), sp.MAX_OPS_PER_BATCH):
        chunk = ops[start:start + sp.MAX_OPS_PER_BATCH]
        body = sp.encode_batch(sp.Batch(space_id, sp.KIND_ALBUM, tuple(chunk)))
        epoch, seq = await messages._next_seq(s)
        env = fe.signed(keys, kind=fe.KIND_SPACE, to=house_key, body=body, epoch=epoch, seq=seq,
                        sent_at=int(time.time()))
        for i, op in enumerate(chunk):
            await s.execute(text(
                "INSERT INTO friend_houses_space_ops (space_id, direction, author, op_id, lamport, op, item_uid, "
                "value, envelope, msg_id, state) VALUES (:s, 'out', :a, :o, :l, :op, :u, :v, :env, :m, 'queued')"),
                {"s": space_id, "a": keys.house_key, "o": op.op_id, "l": op.lamport, "op": op.op,
                 "u": None if op.item_uid == sp.NO_ITEM else op.item_uid, "v": op.value,
                 "env": env.to_bytes() if i == 0 else None, "m": env.msg_id})
    from domovoi.friend_houses import shares

    shares._flush_soon(house_key)


async def _next(s: Any, space_id: bytes, n: int = 1) -> int:
    clock = int((await s.execute(text("SELECT clock FROM friend_houses_spaces WHERE id = :i FOR UPDATE"),
                                 {"i": space_id})).scalar() or 1)
    await s.execute(text("UPDATE friend_houses_spaces SET clock = :c WHERE id = :i"), {"c": clock + n, "i": space_id})
    return clock


# ─── the source ───────────────────────────────────────────────────────────


async def start(s: Any, f: Any, album_id: int, title: str) -> bytes:
    """A new space for an album shared with ``f``; the ``share`` op queued."""
    space_id = secrets.token_bytes(16)
    await s.execute(text(
        "INSERT INTO friend_houses_spaces (id, kind, house_key, friend_id, state, origin, title, local_album_id, "
        "their_title, clock) VALUES (:i, 'album', :h, :f, 'active', 'us', :t, :a, :tt, 2)"),
        {"i": space_id, "h": f.house_key, "f": f.id, "t": title[:60], "a": album_id, "tt": title[:80]})
    await _queue_ops(s, space_id, f.house_key, [sp.Op("share", 1, value=title[:80])])
    return space_id


async def note_sent(s: Any, f: Any, space_id: bytes, ids: list[int]) -> None:
    """Nothing to record yet: each photo's id is made when it is prepared
    (:func:`note_photo_ids`)."""
    return None


async def note_photo_ids(s: Any, share_id: bytes) -> None:
    """A share's photos are prepared: remember each one's per-friend id
    (``friend_shared_photos``, direction out), and for an album queue the
    ``add`` ops."""
    sh = (await s.execute(text("SELECT house_key, friend_id, friend_name, space_id FROM friend_shares WHERE id = :i"),
                          {"i": share_id})).first()
    if sh is None:
        return
    house, friend_id, fname, space_id = bytes(sh[0]), sh[1], sh[2], (bytes(sh[3]) if sh[3] else None)
    rows = (await s.execute(text(
        "SELECT photo_id, media_item_id, coalesce(extract(epoch FROM taken_at), 0)::bigint FROM friend_share_items "
        "WHERE share_id = :i AND photo_id IS NOT NULL ORDER BY idx"), {"i": share_id})).all()
    ops = []
    clock = await _next(s, space_id, len(rows) + 1) if space_id else 0
    for pid, item_id, taken in rows:
        await s.execute(text(
            "INSERT INTO friend_shared_photos (direction, house_key, friend_id, friend_name, space_id, photo_id, "
            "item_id, state, share_id) VALUES ('out', :h, :f, :n, :sp, :p, :i, 'offered', :sh) "
            "ON CONFLICT DO NOTHING"),
            {"h": house, "f": friend_id, "n": fname, "sp": space_id, "p": bytes(pid), "i": item_id, "sh": share_id})
        if space_id:
            clock += 1
            ops.append(sp.Op("add", clock, bytes(pid), str(int(taken)) if taken and taken > 0 else ""))
    if space_id:
        await _queue_ops(s, space_id, house, ops)


async def note_skip(s: Any, space_id: bytes, item_id: int, why: str) -> None:
    await s.execute(text(
        "INSERT INTO friend_shared_album_skips (space_id, item_id, why) SELECT :sp, :i, :w "
        "WHERE EXISTS (SELECT 1 FROM media_items WHERE id = :i) ON CONFLICT DO NOTHING"),
        {"sp": space_id, "i": item_id, "w": why})


async def _why_skipped(s: Any, item_id: int) -> str:
    received = (await s.execute(text(
        "SELECT 1 FROM friend_shared_photos WHERE item_id = :i AND direction = 'in'"), {"i": item_id})).first()
    if received:
        return "received"
    heic = (await s.execute(text(
        "SELECT 1 FROM media_items WHERE id = :i AND lower(rel_path) ~ '[.]hei[cf]$'"), {"i": item_id})).first()
    return "heic" if heic else "refused"  # too big at full size counts as refused


async def leave(s: Any, space_id: bytes) -> None:
    """Stop sharing, or stop following: a ``leave`` goes to the friend; this
    house's album stays as an ordinary album."""
    row = (await s.execute(text("SELECT house_key, state FROM friend_houses_spaces WHERE id = :i"),
                           {"i": space_id})).first()
    if row is None or row[1] == "left":
        return
    clock = await _next(s, space_id)
    await _queue_ops(s, space_id, bytes(row[0]), [sp.Op("leave", clock)])
    await s.execute(text("UPDATE friend_houses_spaces SET state = 'left', local_album_id = NULL WHERE id = :i"),
                    {"i": space_id})


async def sync_space(s: Any, space_id: bytes, house: bytes, friend_id: str, album_id: int | None,
                     sent_title: str | None, by: Any = None, only: set[int] | None = None) -> int:
    """One shared album, kept in step (call under ``shares._LOCK``). New
    photos are offered as ``by`` when given (the person who just added
    ``only`` these ones: R8-SHARE-2), else as the person who first shared
    the album."""
    from domovoi.friend_houses import shares

    changed = 0
    if album_id is None:
        await leave(s, space_id)  # the album was deleted here
        return 1
    name = (await s.execute(text("SELECT name FROM photo_albums WHERE id = :a"), {"a": album_id})).scalar()
    if name and name != sent_title:
        clock = await _next(s, space_id)
        await _queue_ops(s, space_id, house, [sp.Op("title", clock, value=name[:80])])
        await s.execute(text("UPDATE friend_houses_spaces SET their_title = :t WHERE id = :i"),
                        {"t": name[:80], "i": space_id})
        changed += 1
    raw = set(await shares._album_item_ids(s, int(album_id)))
    # A photo goes as its shown member (an edit, else a HEIC's JPEG copy): compare as that.
    swap = {int(r[0]): int(r[1]) for r in await s.execute(text(
        "SELECT id, paired_jpeg_id FROM media_items WHERE id = ANY(CAST(:ids AS bigint[])) "
        "AND paired_jpeg_id IS NOT NULL"), {"ids": sorted(raw)})}
    in_album = {swap.get(i, i) for i in raw}
    await s.execute(text(
        "DELETE FROM friend_shared_album_skips WHERE space_id = :sp "
        "AND NOT (item_id = ANY(CAST(:ids AS bigint[])))"), {"sp": space_id, "ids": sorted(raw | in_album)})
    skipped = {int(r[0]) for r in await s.execute(text(
        "SELECT item_id FROM friend_shared_album_skips WHERE space_id = :sp"), {"sp": space_id})}
    sent = {int(r[0]): (bytes(r[1]), r[2]) for r in await s.execute(text(
        "SELECT item_id, photo_id, state FROM friend_shared_photos WHERE direction = 'out' "
        "AND space_id = :sp AND item_id IS NOT NULL"), {"sp": space_id})}
    pending = {int(r[0]) for r in await s.execute(text(
        "SELECT i.media_item_id FROM friend_share_items i JOIN friend_shares sh ON sh.id = i.share_id "
        "WHERE sh.space_id = :sp AND sh.direction = 'out' AND sh.state = ANY(:live) "
        "AND i.media_item_id IS NOT NULL"), {"sp": space_id, "live": list(shares.LIVE)})}
    # A photo already sent whose shown member became an edit (or a copy)
    # that someone wrote into Pictures: what the album sends doesn't change
    # by a file appearing (R8-PHOTOS-3). The original stays sent and in
    # place, and the new member waits for someone with the right to share to
    # add it (the album add passes ``only``).
    replaced = {int(r[0]): int(r[1]) for r in await s.execute(text(
        "SELECT id, paired_jpeg_id FROM media_items WHERE id = ANY(CAST(:ids AS bigint[])) "
        "AND paired_jpeg_id IS NOT NULL"), {"ids": sorted(sent)})}
    replaced = {o: n for o, n in replaced.items() if o not in in_album and n in in_album and n not in sent
                and not (by is not None and only is not None and n in {swap.get(x, x) for x in only})}
    held_back = set(replaced.values())
    # Taken out of the album here (or the file deleted: the row's item
    # went NULL): remove, final.
    gone = [(iid, pid) for iid, (pid, st) in sent.items()
            if iid not in in_album and iid not in replaced and st != "removed"]
    orphans = [bytes(r[0]) for r in await s.execute(text(
        "SELECT photo_id FROM friend_shared_photos WHERE direction = 'out' AND space_id = :sp "
        "AND item_id IS NULL AND state <> 'removed'"), {"sp": space_id})]
    if gone or orphans:
        clock = await _next(s, space_id, len(gone) + len(orphans))
        ops = [sp.Op("remove", clock + k + 1, pid) for k, (_i, pid) in enumerate(gone)]
        ops += [sp.Op("remove", clock + len(gone) + k + 1, pid) for k, pid in enumerate(orphans)]
        await _queue_ops(s, space_id, house, ops)
        await s.execute(text(
            "UPDATE friend_shared_photos SET state = 'removed', updated_at = now() WHERE direction = 'out' "
            "AND space_id = :sp AND (item_id = ANY(CAST(:ids AS bigint[])) OR item_id IS NULL)"),
            {"sp": space_id, "ids": [i for i, _ in gone]})
        changed += 1
    # Photos the person adding now named are looked at again, whatever an
    # earlier pass, a restore or a pairing skipped (what the catalogue moved
    # onto a pairing's shown file is marked skipped by carry_marks: a
    # membership nobody with the right to share put there, R8F-PHOTOS-3a).
    released = {swap.get(x, x) for x in only} if by is not None and only is not None else set()
    if released & skipped:
        # The release lasts: if this pass defers a photo (not scanned yet),
        # a later periodic pass must still send it.
        await s.execute(text(
            "DELETE FROM friend_shared_album_skips WHERE space_id = :sp AND item_id = ANY(CAST(:ids AS bigint[]))"),
            {"sp": space_id, "ids": sorted(released & skipped)})
    fresh = sorted(in_album - set(sent) - pending - (skipped - released) - held_back)
    if only is not None:
        fresh = [i for i in fresh if i in {swap.get(x, x) for x in only}]
    if fresh:
        first_resize = (await s.execute(text(
            "SELECT resize FROM friend_shares WHERE space_id = :sp AND direction = 'out' "
            "ORDER BY created_at LIMIT 1"), {"sp": space_id})).scalar()
        picked = await shares.pick(s, fresh, resize=first_resize is not False, defer_unscanned=True)
        # What pick leaves out (received, a HEIC with no copy) is
        # remembered, so it isn't looked at again every pass.
        for gone_id in sorted(set(fresh) - set(picked.ids) - set(picked.waiting)):
            await note_skip(s, space_id, gone_id, await _why_skipped(s, gone_id))
        if picked.ids:
            first = (await s.execute(text(
                "SELECT person_id, person_name, resize FROM friend_shares WHERE space_id = :sp AND "
                "direction = 'out' ORDER BY created_at LIMIT 1"), {"sp": space_id})).first()
            actor = by or shares.Actor(person_id=first[0] if first else None,
                                       name=first[1] if first else None,
                                       admin=first is None or first[0] is None)
            f, why = await shares.friend_ready(friend_id) if friend_id else (None, "gone")
            if f is not None and why is None:
                for chunk in shares._chunks(picked.ids):
                    await shares._new_out_share(
                        s, actor, f, chunk, children=[i for i in picked.children if i in chunk],
                        resize=bool(first[2]) if first else True, space_id=space_id, left_out=0,
                        album_name=name)
                changed += 1
    return changed


async def sync_local() -> int:
    """Send what changed in this house's shared albums. Cheap while
    nothing is shared."""
    from domovoi.friend_houses import shares

    changed = 0
    async with _db() as s:
        spaces = (await s.execute(text(
            "SELECT id, house_key, friend_id, local_album_id, their_title FROM friend_houses_spaces "
            "WHERE kind = 'album' AND origin = 'us' AND state = 'active'"))).all()
        # Received photos deleted here: hidden, never sent again.
        await s.execute(text(
            "UPDATE friend_shared_photos SET state = 'hidden', updated_at = now() "
            "WHERE direction = 'in' AND state = 'here' AND item_id IS NULL"))
    for space_id, house, friend_id, album_id, sent_title in spaces:
        async with shares._LOCK, _db() as s:
            changed += await sync_space(s, bytes(space_id), bytes(house), friend_id, album_id, sent_title)
    return changed


# ─── the follower ─────────────────────────────────────────────────────────


async def accept_space(s: Any, space_id: bytes, friend_id: str, house_key: bytes, friend_name: str, actor: Any,
                       *, album_name: str | None, private: bool) -> int:
    """The album here that a friend's shared album lands in: the one this
    house already follows, or a new one (named "From <friend>: <their
    title>" unless the person chose a name)."""
    from domovoi.media_understanding import organize as org

    row = (await s.execute(text(
        "SELECT state, local_album_id, coalesce(their_title, title), house_key FROM friend_houses_spaces "
        "WHERE id = :i"), {"i": space_id})).first()
    if row is not None and bytes(row[3]) != house_key:
        raise ValueError("another house's space")
    if row is not None:
        kind_origin = (await s.execute(text("SELECT kind, origin FROM friend_houses_spaces WHERE id = :i"),
                                       {"i": space_id})).first()
        if kind_origin is None or tuple(kind_origin) != ("album", "them"):
            raise ValueError("not this friend's shared album")
    if row is not None and row[0] == "active" and row[1] is not None:
        return int(row[1])
    title = (row[2] if row else None) or "their album"
    try:
        name = org.clean_name(album_name) if album_name else org.clean_name(f"From {friend_name}: {title}"[:80])
    except ValueError:
        name = "From a friend"
    aid = int((await s.execute(text(
        "INSERT INTO photo_albums (name, private_to, created_by) VALUES (:n, :p, :c) RETURNING id"),
        {"n": name, "p": actor.person_id if private and actor.linked else None,
         "c": actor.person_id if actor.linked else None})).scalar())
    if row is None:
        await s.execute(text(
            "INSERT INTO friend_houses_spaces (id, kind, house_key, friend_id, state, origin, title, local_album_id, "
            "clock) VALUES (:i, 'album', :h, :f, 'active', 'them', :t, :a, 2)"),
            {"i": space_id, "h": house_key, "f": friend_id, "t": title[:60], "a": aid})
    else:
        await s.execute(text(
            "UPDATE friend_houses_spaces SET state = 'active', local_album_id = :a WHERE id = :i"),
            {"a": aid, "i": space_id})
    return aid


async def on_batch(friend: Any, batch: sp.Batch) -> bool:
    """A batch of album changes from ``friend``. True to acknowledge it
    (also when refused, so it isn't sent forever)."""
    from domovoi.friend_houses import shares

    async with shares._LOCK, _db() as s:
        row = (await s.execute(text(
            "SELECT kind, house_key, origin, state, local_album_id, clock FROM friend_houses_spaces WHERE id = :i"),
            {"i": batch.space_id})).first()
        if row is None:
            share = next((op for op in batch.ops if op.op == "share"), None)
            if share is None or not sp.first_clock_allowed(share.lamport):
                return True
            offered = (await s.execute(text(
                "SELECT count(*) FROM friend_houses_spaces WHERE house_key = :h AND kind = 'album' "
                "AND state = 'invited'"), {"h": friend.house_key})).scalar_one()
            if offered >= MAX_ALBUMS_OFFERED_PER_FRIEND:
                return True
            title = fe.clean_text(share.value)[:80] or "their album"
            await s.execute(text(
                "INSERT INTO friend_houses_spaces (id, kind, house_key, friend_id, state, origin, title, their_title, "
                "clock) VALUES (:i, 'album', :h, :f, 'invited', 'them', :t, :tt, :c)"),
                {"i": batch.space_id, "h": friend.house_key, "f": friend.id, "t": title[:60], "tt": title,
                 "c": share.lamport + 1})
            row = ("album", friend.house_key, "them", "invited", None, share.lamport + 1)
        kind, house, origin, state, album_id, clock = row
        if kind != "album" or bytes(house) != friend.house_key:
            log.warning("Friend Houses: a friend tried to change an album it isn't part of; refused")
            return True
        if state == "left":
            return True
        album = sp.Album(origin=friend.house_key if origin == "them" else b"\x00" * 32)
        stored = 0
        if state == "invited":
            stored = (await s.execute(text(
                "SELECT count(*) FROM friend_houses_space_ops WHERE space_id = :s"),
                {"s": batch.space_id})).scalar_one()
        for op in batch.ops:
            if state == "invited" and op.op != "leave":
                # Nobody here accepted it: keep only what shows the invite,
                # and only so many (a list's offer is capped the same way).
                # A remove is kept only for a photo of one of this house's
                # offers for the album (it may not be taken in), so a photo
                # taken out before the invite is answered never arrives.
                if stored >= MAX_INVITED_OPS or not (
                        op.op in ("share", "title")
                        or (op.op == "remove" and await _offered_here(s, batch.space_id, op.item_uid))):
                    continue
            if not sp.clock_allowed(int(clock), op.lamport):
                continue
            dup = (await s.execute(text(
                "SELECT 1 FROM friend_houses_space_ops WHERE space_id = :s AND author = :a AND op_id = :o"),
                {"s": batch.space_id, "a": friend.house_key, "o": op.op_id})).first()
            if dup:
                continue
            try:
                sp.album_merge(album, op, friend.house_key)
            except sp.NotOrigin:
                log.warning("Friend Houses: %s sent '%s' for an album it doesn't own; refused (one way only)",
                            friend.local_name, op.op)
                continue
            await s.execute(text(
                "INSERT INTO friend_houses_space_ops (space_id, direction, author, op_id, lamport, op, item_uid, "
                "value, state) VALUES (:s, 'in', :a, :o, :l, :op, :u, :v, 'applied') ON CONFLICT DO NOTHING"),
                {"s": batch.space_id, "a": friend.house_key, "o": op.op_id, "l": op.lamport, "op": op.op,
                 "u": None if op.item_uid == sp.NO_ITEM else op.item_uid, "v": op.value[:200]})
            stored += 1
            clock = sp.next_clock(int(clock), op.lamport)
            if op.op == "leave":
                if state == "invited":
                    # Withdrawn before anyone here accepted it: nothing local
                    # to keep, so the offer and its changes are forgotten as a
                    # decline would (R8M-FRIEND-7; lists do the same).
                    await shares._cancel_live_for_space(s, batch.space_id, by=friend.local_name)
                    await s.execute(text("DELETE FROM friend_houses_spaces WHERE id = :i"),
                                    {"i": batch.space_id})
                    log.info("Friend Houses: %s withdrew an album offer", friend.local_name)
                    return True
                await s.execute(text(
                    "UPDATE friend_houses_spaces SET state = 'left', local_album_id = NULL WHERE id = :i"),
                    {"i": batch.space_id})
                await shares._cancel_live_for_space(s, batch.space_id, by=friend.local_name)
                log.info("Friend Houses: %s stopped sharing (or following) an album", friend.local_name)
                state = "left"
                break
            if op.op == "title":
                await s.execute(text("UPDATE friend_houses_spaces SET their_title = :t WHERE id = :i"),
                                {"t": fe.clean_text(op.value)[:80], "i": batch.space_id})
            elif op.op == "remove":
                await _remove_received(s, batch.space_id, friend, op.item_uid, album_id)
        if state != "left":
            await s.execute(text("UPDATE friend_houses_spaces SET clock = :c WHERE id = :i"),
                            {"c": clock, "i": batch.space_id})
        if state == "active":
            await _prune_ops(s, batch.space_id)
    return True


async def _prune_ops(s: Any, space_id: bytes) -> None:
    """Keep the newest :data:`OPS_KEPT` applied changes from a friend (for
    spotting a batch sent twice), counted by rows."""
    await s.execute(text(
        "DELETE FROM friend_houses_space_ops WHERE space_id = :s AND direction = 'in' "
        "AND state = 'applied' AND id NOT IN (SELECT id FROM friend_houses_space_ops "
        "WHERE space_id = :s AND direction = 'in' AND state = 'applied' "
        "ORDER BY lamport DESC, id DESC LIMIT :k)"), {"s": space_id, "k": OPS_KEPT})


async def _offered_here(s: Any, space_id: bytes, photo_id: bytes) -> bool:
    """Whether a pending offer here for this album lists that photo id."""
    return (await s.execute(text(
        "SELECT 1 FROM friend_share_items i JOIN friend_shares sh ON sh.id = i.share_id "
        "WHERE sh.direction = 'in' AND sh.space_id = :sp AND i.photo_id = :p LIMIT 1"),
        {"sp": space_id, "p": photo_id})).first() is not None


async def _remove_received(s: Any, space_id: bytes, friend: Any, photo_id: bytes, album_id: int | None) -> None:
    """A photo taken out at the source: it leaves the copy here, final. Its
    file goes too, unless someone here hearted it or put it in another
    album here (owner question 6). Its face data goes with the file."""
    row = (await s.execute(text(
        "SELECT id, item_id FROM friend_shared_photos WHERE direction = 'in' AND house_key = :h AND space_id = :sp "
        "AND photo_id = :p"), {"h": friend.house_key, "sp": space_id, "p": photo_id})).first()
    if row is None:
        # Not here yet: remembered as removed, so a late arrival is dropped,
        # but only for a photo this friend announced with an "add" (a remove
        # for an id never announced stores nothing) and only so many.
        announced = (await s.execute(text(
            "SELECT 1 FROM friend_houses_space_ops WHERE space_id = :sp AND direction = 'in' "
            "AND author = :a AND op = 'add' AND item_uid = :p LIMIT 1"),
            {"sp": space_id, "a": friend.house_key, "p": photo_id})).first()
        if announced is None and not await _offered_here(s, space_id, photo_id):
            return
        kept = (await s.execute(text(
            "SELECT count(*) FROM friend_shared_photos WHERE direction = 'in' AND space_id = :sp"),
            {"sp": space_id})).scalar_one()
        if kept >= MAX_PHOTOS_KEPT:
            return
        await s.execute(text(
            "INSERT INTO friend_shared_photos (direction, house_key, friend_id, friend_name, space_id, photo_id, state) "
            "VALUES ('in', :h, :f, :n, :sp, :p, 'removed') ON CONFLICT DO NOTHING"),
            {"h": friend.house_key, "f": friend.id, "n": friend.local_name[:60], "sp": space_id, "p": photo_id})
        return
    await s.execute(text("UPDATE friend_shared_photos SET state = 'removed', updated_at = now() WHERE id = :i"),
                    {"i": row[0]})
    item_id = row[1]
    if item_id is None:
        return
    if album_id is not None:
        await s.execute(text("DELETE FROM photo_album_items WHERE album_id = :a AND item_id = :i"),
                        {"a": album_id, "i": item_id})
    kept = (await s.execute(text(
        "SELECT EXISTS (SELECT 1 FROM photo_favorites WHERE item_id = :i) "
        "OR EXISTS (SELECT 1 FROM photo_album_items WHERE item_id = :i) "
        "OR EXISTS (SELECT 1 FROM friend_shared_photos WHERE item_id = :i AND direction = 'in' "
        "AND state = 'here' AND id <> :r)"), {"i": item_id, "r": row[0]})).scalar()
    if kept:
        return
    await delete_received_file(s, int(item_id))


async def delete_received_file(s: Any, item_id: int) -> None:
    """The received file and its catalogue row (faces, results and all)."""
    from domovoi.friend_houses import shares

    path = await shares._source_path(s, item_id)
    await s.execute(text("DELETE FROM media_items WHERE id = :i"), {"i": item_id})
    if path is not None:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            log.info("Friend Houses: a removed photo's file couldn't be deleted")
