"""Moving a share's photos (P2) or files (P3) over fast transfer, and
landing them (1.6.0).

Design note 1.6.0/FRIEND-SHARES.md sections 1.4, 3.3 and 3.5; TRANSPORT.md
section 10. The offer and its answer went over Tor
(:mod:`domovoi.friend_houses.shares`); this is the bulk part, which never
touches Tor and never falls back to it.

* **The sender** (:func:`start_ready`) starts an attempt with purpose
  ``photos`` for each accepted share (one per friend, four per house:
  ``direct.Rates``), and once connected orders the helper to
  ``send-share`` the share's prepared files from the outbox.
* **The receiver** answers that attempt only while it has accepted a share
  from that friend and today's limits allow it (:func:`expects`), then
  orders ``receive-share``: the helper pulls item by item into ``.part``
  files in the inbox, reporting each verified chunk (kept as the have-list,
  so a resume moves only what's missing) and each finished item.
* **Landing** (:func:`land`): core checks the index against the signed
  offer and each finished file against the index (size and chunk-hash
  digest), decodes it ONLY in the decode-only container
  (:mod:`domovoi.friend_houses.photo_decoder`), encodes this house's own
  file from the pixels with only the date taken, and stores it in
  ``Pictures/From <friend>/<album>/`` (both names cleaned like file names),
  adds it to the album and marks it received.
* **Files** (P3) move the same way under purpose ``files``; each finished
  file lands through :func:`domovoi.friend_houses.share_files.land`
  (re-hashed, checked for programs, named cleanly, in
  ``Documents/From <friend>/``, never opened, marked as received).
* **Daily limits** (3.3): the share pauses when today's limit for the
  friend or the house is used up, and continues the next day.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import shutil
import time
from pathlib import Path
from typing import Any

from sqlalchemy import text

from domovoi.friend_houses import direct_wire as dw
from domovoi.friend_houses import photo_prep as pp

log = logging.getLogger("domovoi.friend_houses.shares")

SEND_TIMEOUT_SEC = 6 * 3600.0
HAVE_FLUSH_SEC = 2.0
#: While bytes arrive, the disk is looked at again every this many bytes
#: (R8M-DIRECT-3): the free-space floor holds while data comes in, not only
#: when a share is accepted.
DISK_CHECK_EVERY = 8 * 1024 * 1024
RECEIVE_SHARES_MAX = 8
#: The helper's own cap on one item (control.js ITEM_BYTES_MAX).
FILE_ITEM_MAX = 50 * 1024 ** 3
_OUT: dict[bytes, asyncio.Task] = {}
#: Receiving, per share id: the index from the helper, the have-list, bytes.
_IN: dict[str, dict[str, Any]] = {}
_LANDING: set[asyncio.Task] = set()
#: Sending, per share id: bytes sent and what today's house limit leaves.
_SENT: dict[bytes, dict[str, Any]] = {}


def _db():
    from domovoi.friend_houses import store

    return store.gated_session()  # level 0 of the lock order (store.py)


def _shares():
    from domovoi.friend_houses import shares

    return shares


def stop(sid: bytes) -> None:
    """A share ended (cancelled, expired, unfriended): its transfer stops."""
    task = _OUT.pop(sid, None)
    if task is not None and not task.done():
        task.cancel()
    ctx = _IN.get(sid.hex())
    if ctx is not None:
        ctx["stopped"] = True
        _cancel_attempt(ctx.get("friend_id"))


def _cancel_attempt(friend_id: str | None) -> None:
    if not friend_id:
        return
    from domovoi.friend_houses import direct_service as ds

    live = ds.live_for_friend(friend_id)
    if live is not None:
        live.cancel(dw.Reason.CANCELLED)
        h = ds.helper()
        if h is not None:
            try:
                ds._spawn(h.call("cancel", timeout=10.0, attempt=live.attempt.attempt_id.hex()), "fh-share-cancel")
            except RuntimeError:
                pass


# ─── the sender ───────────────────────────────────────────────────────────


async def start_ready() -> int:
    """Start moving every accepted share that can move now."""
    from domovoi.friend_houses import direct_service as ds

    if ds.helper() is None:
        return 0
    async with _db() as s:
        rows = (await s.execute(text(
            "SELECT id, friend_id, purpose FROM friend_shares WHERE direction = 'out' "
            "AND state IN ('waiting', 'paused') "
            "AND hashlist_sha256 IS NOT NULL AND friend_id IS NOT NULL ORDER BY accepted_at, created_at"))).all()
    started = 0
    # Friends whose shares wait on them: ask for their fresh status (a stale
    # "helper down" mustn't keep a share waiting, Testing r17).
    waiting_on = sorted({str(r[1]) for r in rows})
    if waiting_on:
        ds._spawn(ds.refresh_waiting(waiting_on), "fh-share-refresh")
    busy = {t_.get_name() for t_ in _OUT.values() if not t_.done()}
    for sid, friend_id, purpose in rows:
        sid = bytes(sid)
        if sid in _OUT and not _OUT[sid].done():
            continue
        if f"fh-share-out-{friend_id}" in busy:
            continue  # one share moving per friend
        busy.add(f"fh-share-out-{friend_id}")
        _OUT[sid] = asyncio.get_running_loop().create_task(_run_out(sid, friend_id, str(purpose)),
                                                           name=f"fh-share-out-{friend_id}")
        started += 1
    return started


#: A failed attempt for one of these is tried again after RETRY_SOON_SEC.
RETRY_SOON = frozenset({"no_packets", "busy", "helper_down"})
RETRY_SOON_SEC = 10.0
RETRY_SOON_MAX = 2     # in a row per share; then the 30-second passes
_SOON: dict[bytes, int] = {}


def _retry_soon(sid: bytes) -> None:
    _SOON[sid] = _SOON.get(sid, 0) + 1
    if _SOON[sid] > RETRY_SOON_MAX:
        return

    async def later() -> None:
        await asyncio.sleep(RETRY_SOON_SEC)
        await start_ready()

    try:
        _shares()._service().spawn(later(), "friend-shares-retry")
    except RuntimeError:
        pass


def purpose_of(name: str) -> dw.Purpose:
    return dw.Purpose.FILES if name == "files" else dw.Purpose.PHOTOS


async def withdrawn_items(s: Any, sid: bytes) -> list[int]:
    """The items of an album share that must not go: their row at this house
    says "removed", or they are no longer in the album (R8F-FHCORE-2a). The
    helper serves every staged file of a share (its index covers all of
    them), so one withdrawn item means the share doesn't start."""
    sh = (await s.execute(text("SELECT space_id FROM friend_shares WHERE id = :i"), {"i": sid})).first()
    if sh is None:
        return []
    space_id = bytes(sh[0]) if sh[0] else None
    rows = (await s.execute(text(
        "SELECT i.idx, i.media_item_id, EXISTS (SELECT 1 FROM friend_shared_photos fp WHERE fp.direction = 'out' "
        "AND fp.state = 'removed' AND fp.photo_id = i.photo_id AND fp.space_id IS NOT DISTINCT FROM :sp) "
        "FROM friend_share_items i WHERE i.share_id = :i ORDER BY i.idx"), {"i": sid, "sp": space_id})).all()
    if space_id is None:
        return [int(r[0]) for r in rows if r[2]]
    album = (await s.execute(text(
        "SELECT local_album_id, state FROM friend_houses_spaces WHERE id = :i"), {"i": space_id})).first()
    in_album: set[int] = set()
    if album is not None and album[0] is not None and album[1] == "active":
        in_album = {int(r[0]) for r in await s.execute(text(
            "SELECT coalesce(m.paired_jpeg_id, m.id) FROM photo_album_items ai JOIN media_items m "
            "ON m.id = ai.item_id WHERE ai.album_id = :a"), {"a": album[0]})}
        # An original that only a pairing replaced (someone else's upload of
        # an edit moved its place) is still in the album: that can't
        # withdraw an offer that was already made (R8F-PHOTOS-3a).
        if in_album:
            in_album |= {int(r[0]) for r in await s.execute(text(
                "SELECT id FROM media_items WHERE paired_jpeg_id = ANY(CAST(:ids AS bigint[]))"),
                {"ids": sorted(in_album)})}
    return [int(r[0]) for r in rows if r[2] or (r[1] is not None and int(r[1]) not in in_album)]


async def withdraw(sid: bytes, gone: list[int]) -> None:
    """A photo was taken out of the album before the friend's house had it:
    this offer ends (its signed list can't change), the photos taken out
    are told to the friend as removed, and the rest go again as a new offer
    on the next album pass."""
    from domovoi.friend_houses import shared_albums
    from domovoi.friend_houses import spaces as sp

    shares = _shares()
    async with shares._LOCK, _db() as s:
        row = (await s.execute(text("SELECT house_key, space_id FROM friend_shares WHERE id = :i"), {"i": sid})).first()
        if row is None:
            return
        house, space_id = bytes(row[0]), bytes(row[1]) if row[1] else None
        if await shares._end(s, sid, "cancelled", reason="cancelled", by="a photo was taken out"):
            await shares._queue_state(s, sid, house, "cancelled", int(dw.Reason.CANCELLED))
        if space_id is not None:
            ids = [bytes(r[0]) for r in await s.execute(text(
                "SELECT i.photo_id FROM friend_share_items i JOIN friend_shared_photos fp ON fp.photo_id = i.photo_id "
                "AND fp.direction = 'out' AND fp.space_id = :sp AND fp.state <> 'removed' "
                "WHERE i.share_id = :i AND i.idx = ANY(CAST(:g AS int[]))"), {"i": sid, "sp": space_id, "g": gone})]
            if ids:
                clock = await shared_albums._next(s, space_id, len(ids))
                await shared_albums._queue_ops(s, space_id, house,
                                               [sp.Op("remove", clock + k + 1, pid) for k, pid in enumerate(ids)])
                await s.execute(text(
                    "UPDATE friend_shared_photos SET state = 'removed', updated_at = now() WHERE direction = 'out' "
                    "AND space_id = :sp AND photo_id = ANY(CAST(:p AS bytea[]))"), {"sp": space_id, "p": ids})
            # What stays in the album was never delivered: forgotten, so the
            # next pass offers it again as a fresh share.
            await s.execute(text("DELETE FROM friend_shared_photos WHERE direction = 'out' AND share_id = :i "
                                 "AND state <> 'removed'"), {"i": sid})
    log.info("Friend Houses: a share was withdrawn: a photo was taken out before it was received")


async def _run_out(sid: bytes, friend_id: str, purpose: str = "photos") -> None:
    from domovoi.friend_houses import direct as dr
    from domovoi.friend_houses import direct_service as ds

    shares = _shares()
    try:
        f = await ds.friend(friend_id=friend_id)
        if f is None:
            return
        async with _db() as s:
            total = int((await s.execute(text(
                "SELECT coalesce(sum(size_bytes) FILTER (WHERE state NOT IN ('have', 'refused')), 0) "
                "FROM friend_share_items WHERE share_id = :i"), {"i": sid})).scalar() or 0)
            files = [{"name": r[0], "size": int(r[1])} for r in await s.execute(text(
                "SELECT staged, size_bytes FROM friend_share_items WHERE share_id = :i ORDER BY idx"), {"i": sid})]
        if any(not x["name"] or not (shares._outbox() / x["name"]).is_file() for x in files):
            await shares._set_state(sid, "failed", reason="damaged")
            return
        async with _db() as s:
            gone = await withdrawn_items(s, sid)
        if gone:
            await withdraw(sid, gone)
            return
        house = await ds.load_settings()
        used = await ds.usage_today(friend_id)
        if dr.daily_out_reason(size=min(total, dr.GB), house_out_today=used["house_out"], house=house,
                               friend_out_today=used["friend_out"]):
            await shares._set_state(sid, "paused", reason="daily_limit")
            return

        async def work(h: Any, live: Any) -> dict[str, int]:
            # Again, now the link is up: nothing taken out meanwhile is served.
            async with _db() as s:
                gone_now = await withdrawn_items(s, sid)
            if gone_now:
                await withdraw(sid, gone_now)
                raise ds.ShareStopped(dw.Reason.CANCELLED)
            await shares._set_state(sid, "moving")
            if live.cancelled is not None:
                raise ds.ShareStopped(live.cancelled)      # told to stop since the link connected
            cap = house.limit("mbit")
            out = await h.call("send-share", timeout=SEND_TIMEOUT_SEC, attempt=live.attempt.attempt_id.hex(),
                               share=sid.hex(), files=files, **({"mbit": int(cap)} if cap else {}))
            if out.get("ev") != "shared":
                why = dw.reason_from_code(str(out.get("reason"))) or dw.Reason.NO_PACKETS
                if str(out.get("reason")) == "changed":
                    why = dw.Reason.DAMAGED
                raise ds.ShareStopped(why)
            return {"in": 0, "out": int(out.get("bytes") or 0)}

        _SENT[sid] = {"friend_id": friend_id, "bytes": 0, "sid": sid, "unrecorded": 0,
                      "room": max(0, min((house.limit("house_out_day_gb") or 0) * dr.GB - used["house_out"],
                                         dr.friend_out_day_bytes(house) - used["friend_out"]))}
        got = await ds.run_initiator(f, purpose_of(purpose), total, work)
        sent_ctx = _SENT.pop(sid, {})
        if sent_ctx:
            await _record_sent_now(sent_ctx)
        paused = bool(sent_ctx.get("paused"))
        if got.get("ok"):
            async with _db() as s:
                st = (await s.execute(text("SELECT state FROM friend_shares WHERE id = :i"), {"i": sid})).scalar()
                if st not in shares.LIVE:
                    return  # it ended meanwhile (cancelled, expired): nothing comes back to life
                # Sent: "done" waits for the friend's house to say every item
                # landed (it asks again for any that didn't).
                await s.execute(text("UPDATE friend_shares SET state = 'accepted', reason = NULL, "
                                     "updated_at = now() WHERE id = :i AND state <> ALL(:ended)"),
                                {"i": sid, "ended": list(shares.ENDED)})
            _SOON.pop(sid, None)
            log.info("Friend Houses: %s sent to %s", purpose, f.name)
            return
        reason = "daily_limit" if paused else str(got.get("reason") or "no_packets")
        if reason in ("damaged", "too_big", "disk_full", "declined"):
            await shares._set_state(sid, "failed", reason=reason)
        else:
            await shares._set_state(sid, "paused" if reason == "daily_limit" else "waiting", reason=reason)
            if reason in RETRY_SOON:
                # Nothing got through this time (a cold path, the other
                # house's helper still starting): tried again shortly, not
                # at the next pass (Testing r18: 2-3 minutes after accept).
                _retry_soon(sid)
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001 — tried again on the next pass
        log.warning("Friend Houses: sending a share failed (%s)", type(e).__name__)
    finally:
        _OUT.pop(sid, None)
        left = _SENT.pop(sid, None)
        if left:
            # Moved before a cancel or a stop: it counts, written before
            # this task ends (Testing r18: a task spawned here during a
            # core restart never ran, and the sender undercounted).
            await _record_sent_now(left)


# ─── the receiver ─────────────────────────────────────────────────────────


async def _in_shares(friend_id: str, purpose: str = "photos") -> list[dict[str, Any]]:
    async with _db() as s:
        rows = (await s.execute(text(
            "SELECT id, hashlist_sha256, item_count, total_bytes, bytes_done FROM friend_shares "
            "WHERE direction = 'in' AND friend_id = :f AND state IN ('waiting', 'moving', 'paused') "
            "AND purpose = :p AND hashlist_sha256 IS NOT NULL ORDER BY accepted_at LIMIT :n"),
            {"f": friend_id, "p": purpose, "n": RECEIVE_SHARES_MAX})).all()
        out = []
        for sid, hl, count, total, done in rows:
            skip = [int(r[0]) for r in await s.execute(text(
                "SELECT idx FROM friend_share_items WHERE share_id = :i AND state IN ('have', 'done', 'refused')"),
                {"i": sid})]
            have = {int(r[0]): bytes(r[1]) for r in await s.execute(text(
                "SELECT idx, bitmap FROM friend_share_have WHERE share_id = :i"), {"i": sid})}
            # What the accepted offer said each item weighs: the only sizes
            # this house will take (R8-SHARE-1).
            sizes = {int(r[0]): int(r[1] or 0) for r in await s.execute(text(
                "SELECT idx, size_bytes FROM friend_share_items WHERE share_id = :i"), {"i": sid})}
            out.append({"id": bytes(sid), "hashlist": bytes(hl), "count": int(count), "skip": skip, "have": have,
                        "left": max(0, int(total) - int(done)), "sizes": sizes})
        return out


def disk_room() -> tuple[int, int]:
    """Free bytes on the disk that incoming parts are written to, and the
    floor this house keeps free there."""
    from domovoi.friend_houses import share_files

    p = _shares()._inbox_parent()
    return shutil.disk_usage(p).free, share_files._floor(p)


def below_floor() -> bool:
    """True when one more chunk would take the disk under its floor."""
    free, floor = disk_room()
    return free < floor + pp.CHUNK


async def committed_bytes(s: Any) -> int:
    """What accepted incoming shares still have to receive, all friends
    together: the disk has to hold it on top of any new share (R8M-DIRECT-3)."""
    return int((await s.execute(text(
        "SELECT coalesce(sum(greatest(0, total_bytes - bytes_done)), 0) FROM friend_shares "
        "WHERE direction = 'in' AND state IN ('waiting', 'moving', 'paused')"))).scalar() or 0)


async def expects(friend_id: str, purpose: str = "photos") -> dw.Reason | None:
    """Whether this house takes a photos (or files) attempt from this
    friend now: a share of that kind from them is accepted here, and
    today's limits allow it."""
    from domovoi.friend_houses import direct as dr
    from domovoi.friend_houses import direct_service as ds

    waiting = await _in_shares(friend_id, purpose)
    if not waiting:
        return dw.Reason.CANCELLED
    house = await ds.load_settings()
    used = await ds.usage_today(friend_id)
    if dr.daily_reason(size=min(min(w["left"] for w in waiting), dr.GB), friend_in_today=used["friend_in"],
                       house_in_today=used["house_in"], house=house):
        async with _db() as s:
            for w in waiting:
                await s.execute(text("UPDATE friend_shares SET state = 'paused', reason = 'daily_limit', "
                                     "updated_at = now() WHERE id = :i"), {"i": w["id"]})
        return dw.Reason.DAILY_LIMIT
    if await asyncio.to_thread(below_floor):
        # The disk is at its floor: nothing more is taken until room is made.
        # The friend's house tries again later ("busy"), it isn't failed.
        async with _db() as s:
            for w in waiting:
                await s.execute(text("UPDATE friend_shares SET state = 'paused', reason = 'disk_full', "
                                     "updated_at = now() WHERE id = :i"), {"i": w["id"]})
        return dw.Reason.BUSY
    return None


def _item_ceiling(waiting: list[dict[str, Any]], general: int) -> int:
    """The helper takes one ceiling per call, so it gets the biggest size any
    accepted offer here declares (never more than the general limit). The
    exact per-item check is made where the index arrives (R8-SHARE-1)."""
    biggest = max((z for w in waiting for z in w["sizes"].values()), default=1)
    return max(1, min(general, biggest))


def index_matches_offer(sizes: dict[int, int], index: list[tuple[int, bytes]]) -> bool:
    """Every item's size in the friend's index is exactly the size the
    accepted offer declared for it (and no item is missing or extra)."""
    return len(sizes) == len(index) and all(sizes.get(i) == size for i, (size, _d) in enumerate(index))


async def receive(h: Any, live: Any) -> dict[str, Any]:
    """Pull the friend's share over the live link (the responder's side)."""
    from domovoi.friend_houses import direct as dr
    from domovoi.friend_houses import direct_service as ds

    from domovoi.friend_houses import photo_decoder

    f = live.friend
    purpose = "files" if live.attempt.purpose is dw.Purpose.FILES else "photos"
    waiting = await _in_shares(f.id, purpose)
    if not waiting:
        return {"bytes": 0}
    house = await ds.load_settings()
    used = await ds.usage_today(f.id)
    room = min((house.limit("friend_in_day_gb") or 0) * dr.GB - used["friend_in"],
               (house.limit("house_in_day_gb") or 0) * dr.GB - used["house_in"])
    async with _db() as s:
        await s.execute(text("UPDATE friend_shares SET state = 'moving', reason = NULL, updated_at = now() "
                             "WHERE id = ANY(:ids) AND state <> 'moving'"), {"ids": [w["id"] for w in waiting]})
        meta = {}
        for w in waiting:
            r = (await s.execute(text(
                "SELECT sh.friend_name, coalesce(sp.their_title, sp.title), sh.local_album_id, sh.space_id, "
                "sh.resize, sh.house_key FROM friend_shares sh LEFT JOIN friend_houses_spaces sp "
                "ON sp.id = sh.space_id WHERE sh.id = :i"), {"i": w["id"]})).first()
            # The album's folder is the friend's own title for it, never
            # this house's "From <friend>: ..." album name (Testing r17).
            meta[w["id"].hex()] = {"friend_name": r[0], "album_name": r[1], "album_id": r[2],
                                   "space_id": bytes(r[3]) if r[3] else None, "resize": bool(r[4]),
                                   "house_key": bytes(r[5]), "purpose": purpose,
                                   "album_folder": await album_folder_of(s, bytes(r[3])) if r[3] else None}
    for w in waiting:
        _IN[w["id"].hex()] = {"friend_id": f.id, "hashlist": w["hashlist"], "count": w["count"],
                              "have": {i: bytearray(b) for i, b in w["have"].items()}, "index": None,
                              "sizes": w["sizes"], "dirty": set(), "flushed": time.monotonic(), "bytes": 0, "room": room,
                              "attempt": live.attempt.attempt_id, **meta[w["id"].hex()]}
    try:
        if live.cancelled is not None:
            # Told to stop since the link connected: no long call. The code
            # below puts the shares back to waiting, as for any stop.
            out = {"ev": "cancelled", "reason": dw.REASON_CODES.get(live.cancelled)}
        else:
            out = await h.call(
                "receive-share", timeout=SEND_TIMEOUT_SEC, attempt=live.attempt.attempt_id.hex(),
                # A photo is at most what the decode-only container takes; a
                # file at most this house's one-file limit (the helper's cap).
                max_item_bytes=_item_ceiling(waiting, photo_decoder.MAX_INPUT if purpose == "photos" else
                                             min(FILE_ITEM_MAX, (house.limit("file_gb") or 1) * dr.GB)),
                shares=[{"share": w["id"].hex(), "hashlist": w["hashlist"].hex(), "count": w["count"], "skip": w["skip"],
                         "have": {str(i): __import__("base64").b64encode(b).decode("ascii") for i, b in w["have"].items()}}
                        for w in waiting])
    finally:
        paused: dict[bytes, str] = {}
        for w in waiting:
            ctx = _IN.pop(w["id"].hex(), None)
            if ctx is not None:
                if ctx.get("paused"):
                    paused[w["id"]] = ctx["paused"] if isinstance(ctx["paused"], str) else "daily_limit"
                await _flush_have(w["id"], ctx)
        if _LANDING:
            await asyncio.gather(*list(_LANDING), return_exceptions=True)
    moved = int(out.get("bytes") or 0) if isinstance(out, dict) else 0
    done_here = str(out.get("share") or "") if isinstance(out, dict) and out.get("ev") == "received" else ""
    async with _db() as s:
        for w in waiting:
            left = int((await s.execute(text(
                "SELECT count(*) FROM friend_share_items WHERE share_id = :i AND state = 'pending'"),
                {"i": w["id"]})).scalar() or 0)
            st = (await s.execute(text("SELECT state FROM friend_shares WHERE id = :i"), {"i": w["id"]})).scalar()
            if left == 0 and st == "moving":
                await _shares()._end(s, w["id"], "done", reason=None, by=None)
                # Every item landed or was refused with a reason: the friend
                # hears so, and only then says "up to date".
                await _shares()._queue_state(s, w["id"], f.house_key, "done")
                log.info("Friend Houses: %s from %s arrived", purpose, f.name)
            elif st == "moving" and done_here == w["id"].hex():
                # The link finished but some items didn't land yet: ask for
                # them again (the sender resends only what isn't held here).
                held = [int(r[0]) for r in await s.execute(text(
                    "SELECT idx FROM friend_share_items WHERE share_id = :i AND state IN ('done', 'have', 'refused')"),
                    {"i": w["id"]})]
                await s.execute(text("UPDATE friend_shares SET state = 'waiting', updated_at = now() WHERE id = :i"),
                                {"i": w["id"]})
                await _shares()._queue_state(s, w["id"], f.house_key, "accepted", 0, tuple(held))
            elif st == "moving":
                pause = paused.get(w["id"])
                await s.execute(text("UPDATE friend_shares SET state = :st, reason = :r, updated_at = now() "
                                     "WHERE id = :i"),
                                {"st": "paused" if pause else "waiting", "r": pause or None,
                                 "i": w["id"]})
    if out.get("ev") != "received":
        why = dw.reason_from_code(str(out.get("reason"))) or dw.Reason.NO_PACKETS
        raise ds.ShareStopped(why)
    return {"bytes": moved}


def on_helper_event(msg: dict[str, Any]) -> None:
    """The helper's progress for a share being received (never trusted
    beyond its bounds: core re-checks every finished file)."""
    sid = str(msg.get("share") or "")
    if msg.get("ev") == "share-sent":
        return _on_sent(msg)
    ctx = _IN.get(sid)
    if ctx is None or ctx.get("stopped"):
        return
    ev = msg.get("ev")
    if ev == "share-index":
        entries = msg.get("index")
        if not isinstance(entries, list) or len(entries) != ctx["count"]:
            return _stop_damaged(sid, ctx)
        try:
            raw = b"".join(int(e["size"]).to_bytes(8, "big") + bytes.fromhex(str(e["digest"])) for e in entries)
        except (KeyError, ValueError, TypeError, OverflowError):
            return _stop_damaged(sid, ctx)
        if len(raw) != 40 * ctx["count"] or hashlib.sha256(raw).digest() != ctx["hashlist"]:
            return _stop_damaged(sid, ctx)
        index = [(int(e["size"]), bytes.fromhex(str(e["digest"]))) for e in entries]
        # The offer's sizes are what was accepted, what the limits and the
        # disk check were made on: the index may not say anything else.
        if not index_matches_offer(ctx.get("sizes") or {}, index):
            return _stop_damaged(sid, ctx)
        ctx["index"] = index
        return None
    item, chunk = msg.get("item"), msg.get("chunk")
    if not isinstance(item, int) or not 0 <= item < ctx["count"]:
        return None
    if ev == "share-chunk" and isinstance(chunk, int) and 0 <= chunk < 100_000:
        bm = ctx["have"].setdefault(item, bytearray())
        if len(bm) <= chunk >> 3:
            bm.extend(b"\x00" * ((chunk >> 3) + 1 - len(bm)))
        bm[chunk >> 3] |= 1 << (chunk & 7)
        ctx["dirty"].add(item)
        # The chunk's real size: the last one of an item is shorter.
        size = ctx["index"][item][0] if ctx["index"] else pp.CHUNK * (chunk + 1)
        real = max(0, min(pp.CHUNK, size - chunk * pp.CHUNK))
        ctx["bytes"] += real
        ctx["new_bytes"] = ctx.get("new_bytes", 0) + real
        if ctx["bytes"] > ctx["room"]:
            # Today's limit is used up: pause, continue tomorrow (3.3).
            ctx["paused"] = "daily_limit"
            ctx["stopped"] = True
            _cancel_attempt(ctx["friend_id"])
        ctx["since_disk"] = ctx.get("since_disk", 0) + real
        if not ctx.get("stopped") and ctx["since_disk"] >= DISK_CHECK_EVERY:
            ctx["since_disk"] = 0
            if below_floor():
                # The disk is at its floor: stop cleanly, keep what arrived,
                # continue when there is room (R8M-DIRECT-3).
                ctx["paused"] = "disk_full"
                ctx["stopped"] = True
                _cancel_attempt(ctx["friend_id"])
        if time.monotonic() - ctx["flushed"] > HAVE_FLUSH_SEC:
            ctx["flushed"] = time.monotonic()
            _spawn(_flush_have(bytes.fromhex(sid), ctx))
    elif ev == "share-item" and ctx["index"] is not None:
        if ctx.get("purpose") == "files":
            from domovoi.friend_houses import share_files

            _spawn(land_bounded(share_files.land, bytes.fromhex(sid), item, ctx))
        else:
            _spawn(land_bounded(land, bytes.fromhex(sid), item, ctx))


USAGE_EVERY_BYTES = 2 * 1024 * 1024


async def add_usage(friend_id: str, direction: str, n: int) -> None:
    """Today's bytes for the daily limits, as they move (not when an
    attempt ends: what moved before a cancel or a crash counts too)."""
    if n <= 0 or not friend_id:
        return
    async with _db() as s:
        await s.execute(text(
            "INSERT INTO friend_houses_direct_usage (day, friend_id, direction, bytes) "
            "VALUES (current_date, :f, :d, :n) ON CONFLICT (day, friend_id, direction) "
            "DO UPDATE SET bytes = friend_houses_direct_usage.bytes + EXCLUDED.bytes"),
            {"f": friend_id, "d": direction, "n": int(n)})


def _record_sent(ctx: dict[str, Any], *, all_of_it: bool = False) -> None:
    n = ctx.get("unrecorded", 0)
    if n and (all_of_it or n >= USAGE_EVERY_BYTES):
        ctx["unrecorded"] = 0
        _spawn(add_usage(ctx["friend_id"], "out", n))
        if ctx.get("sid"):
            _spawn(_sent_progress(ctx["sid"], n))


async def flush_usage() -> None:
    """Every share being sent: what is still unrecorded, written now (core
    shutdown, after the helper stopped, so nothing more comes)."""
    for ctx in list(_SENT.values()):
        await _record_sent_now(ctx)


async def _record_sent_now(ctx: dict[str, Any]) -> None:
    """What is still unrecorded, written now (awaited, shielded from the
    task's own cancel), not spawned."""
    n = ctx.get("unrecorded", 0)
    if not n:
        return
    ctx["unrecorded"] = 0

    async def both() -> None:
        await add_usage(ctx["friend_id"], "out", n)
        if ctx.get("sid"):
            await _sent_progress(ctx["sid"], n)

    try:
        await asyncio.shield(both())
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001 — usage is best effort; the share goes on
        log.info("Friend Houses: recording a share's usage failed (%s)", type(e).__name__)


async def _sent_progress(sid: bytes, n: int) -> None:
    """The sender's progress moves as bytes go (Testing r17: "Sending: 0 of
    8 photos." the whole way): bytes_done, from which the page counts the
    photos sent."""
    async with _db() as s:
        await s.execute(text(
            "UPDATE friend_shares SET bytes_done = least(total_bytes, bytes_done + :n), updated_at = now(), "
            "expires_at = now() + make_interval(days => :d) WHERE id = :i AND direction = 'out'"),
            {"n": int(n), "d": _shares().EXPIRE_DAYS, "i": sid})


def _on_sent(msg: dict[str, Any]) -> None:
    """The sender's progress: past today's house limit for sending, the
    share pauses and continues tomorrow (FRIEND-SHARES 3.3)."""
    try:
        sid = bytes.fromhex(str(msg.get("share") or ""))
    except ValueError:
        return
    ctx = _SENT.get(sid)
    n = msg.get("bytes")
    if ctx is None or ctx.get("paused") or not isinstance(n, int) or not 0 < n <= 2 * pp.CHUNK:
        return
    ctx["bytes"] += n
    ctx["unrecorded"] = ctx.get("unrecorded", 0) + n
    _record_sent(ctx)
    if ctx["bytes"] > ctx["room"]:
        ctx["paused"] = True
        _cancel_attempt(ctx["friend_id"])


# Landing is bounded (Testing r17: 17 of 200 photos were "refused" with
# TooManyConnectionsError within 30 ms, during the decoder's first build):
# a few at a time, and a transient failure (the database's connection
# limit, the decoder busy or still building) is tried again later, never
# refused. After the last try the item stays pending: the share is not
# complete, and the friend's house is asked for it again.
LAND_AT_ONCE = 3
LAND_RETRIES: tuple[float, ...] = (2.0, 5.0, 15.0, 30.0, 60.0)
_LAND_SEM: dict[str, asyncio.Semaphore] = {}
_TRANSIENT = frozenset({"TooManyConnectionsError", "ConnectionDoesNotExistError", "CannotConnectNowError",
                        "InterfaceError", "OperationalError", "PoolTimeout", "TimeoutError",
                        "ConnectionRefusedError", "DecoderBusy"})


class Transient(Exception):
    """Landing failed for a reason that passes (try again; never refuse)."""


def is_transient(e: BaseException) -> bool:
    seen: set[int] = set()
    cur: BaseException | None = e
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if type(cur).__name__ in _TRANSIENT:
            return True
        orig = getattr(cur, "orig", None)
        if isinstance(orig, BaseException) and type(orig).__name__ in _TRANSIENT:
            return True
        cur = cur.__cause__ or cur.__context__
    return False


def _land_sem() -> asyncio.Semaphore:
    sem = _LAND_SEM.get("sem")
    if sem is None:
        sem = _LAND_SEM["sem"] = asyncio.Semaphore(LAND_AT_ONCE)
    return sem


async def land_bounded(fn: Any, sid: bytes, idx: int, ctx: dict[str, Any]) -> bool:
    """``fn`` (a photo's or a file's landing), a few at a time, tried
    again after a transient failure."""
    for wait in (*LAND_RETRIES, None):
        async with _land_sem():
            try:
                return await fn(sid, idx, ctx)
            except Transient:
                if wait is None:
                    log.info("Friend Houses: a received item couldn't be landed yet; it will be asked for again")
                    return False
        await asyncio.sleep(wait)
    return False


def _spawn(coro: Any) -> None:
    try:
        task = asyncio.get_running_loop().create_task(coro)
    except RuntimeError:
        return
    _LANDING.add(task)
    task.add_done_callback(_LANDING.discard)


def _stop_damaged(sid: str, ctx: dict[str, Any]) -> None:
    ctx["stopped"] = True
    _cancel_attempt(ctx["friend_id"])
    log.warning("Friend Houses: a friend's share didn't match its signed offer; stopped")
    _spawn(_shares()._set_state(bytes.fromhex(sid), "failed", reason="damaged"))


async def _flush_have(sid: bytes, ctx: dict[str, Any]) -> None:
    dirty, ctx["dirty"] = ctx["dirty"], set()
    moved, ctx["new_bytes"] = ctx.get("new_bytes", 0), 0
    if not dirty:
        return
    async with _db() as s:
        for item in dirty:
            await s.execute(text(
                "INSERT INTO friend_share_have (share_id, idx, bitmap) VALUES (:s, :i, :b) "
                "ON CONFLICT (share_id, idx) DO UPDATE SET bitmap = :b, updated_at = now()"),
                {"s": sid, "i": item, "b": bytes(ctx["have"][item])})
        await s.execute(text(
            "UPDATE friend_shares SET bytes_done = least(total_bytes, bytes_done + :n), updated_at = now(), "
            "expires_at = now() + make_interval(days => :d) WHERE id = :i"),
            {"n": moved, "d": _shares().EXPIRE_DAYS, "i": sid})
    # Today's bytes in, as they arrive.
    await add_usage(ctx.get("friend_id") or "", "in", moved)


# ─── landing a photo ──────────────────────────────────────────────────────


def _pictures_root() -> Path | None:
    from domovoi.media_understanding import catalog

    lib = next((x for x in catalog.core_libraries() if x.id == "core:pictures"), None)
    return lib.root if lib is not None else None


async def land(sid: bytes, idx: int, ctx: dict[str, Any]) -> bool:
    """One finished item: checked, decoded in the container, rebuilt from its
    pixels, stored, catalogued, put in its album and marked received."""
    from domovoi.friend_houses import photo_decoder

    shares = _shares()
    part = shares._inbox() / f"{sid.hex()}-{idx}.part"
    keep = False
    try:
        size, digest = ctx["index"][idx]
        # The size first (never read a file bigger than the decoder takes),
        # then the chunk-hash digest from the path, streaming.
        if size > photo_decoder.MAX_INPUT or part.stat().st_size != size:
            raise ValueError("damaged")
        if await asyncio.to_thread(pp.hashlist_digest, None, part) != digest:
            raise ValueError("damaged")
        async with _db() as s:
            it = (await s.execute(text(
                "SELECT i.photo_id, coalesce(extract(epoch FROM i.taken_at), 0)::bigint, i.name, i.state, sh.state "
                "FROM friend_share_items i JOIN friend_shares sh ON sh.id = i.share_id "
                "WHERE i.share_id = :i AND i.idx = :x"), {"i": sid, "x": idx})).first()
        if it is None or it[3] != "pending" or it[4] not in shares.LIVE:
            return False  # already landed, or the share ended (cancelled, expired)
        photo_id, taken = bytes(it[0]), int(it[1] or 0)
        # Only a sane date (not in the future, not before 1900), kept in UTC:
        # the offset isn't stored, so the rebuilt photo says +00:00.
        taken = taken if pp.sane_date(taken) else 0
        data = part.read_bytes()
        w, h, c, px = await photo_decoder.decode(data)
        out, _mime, ext = await asyncio.to_thread(pp.encode_pixels, w, h, c, px, full=not ctx["resize"],
                                                  taken=taken, offset_min=0)
        return await _store(sid, idx, ctx, photo_id, taken, out, ext)
    except Exception as e:  # noqa: BLE001 — that photo is refused; the share goes on
        if is_transient(e):
            keep = True  # the file stays for the next try
            raise Transient(type(e).__name__) from e
        log.info("Friend Houses: a received photo was refused (%s)", type(e).__name__)
        async with _db() as s:
            await s.execute(text("UPDATE friend_share_items SET state = 'refused' WHERE share_id = :i AND idx = :x "
                                 "AND state = 'pending'"), {"i": sid, "x": idx})
        return False
    finally:
        if not keep:
            try:
                part.unlink(missing_ok=True)
            except OSError:
                pass


async def album_folder_of(s: Any, space_id: bytes) -> str | None:
    """The folder a shared album's photos already land in, keyed by the
    album (its space id), never by its title: renamed at the friend's
    house, the album keeps its first folder (FRIEND-SHARES 2.4 step 4,
    Testing r18: "Summer 200/" then "Summer 2024/"). None before the first
    photo arrived. Relative to Pictures."""
    rel = (await s.execute(text(
        "SELECT mi.rel_path FROM friend_shared_photos p JOIN media_items mi ON mi.id = p.item_id "
        "WHERE p.direction = 'in' AND p.space_id = :sp AND mi.library_id = 'core:pictures' "
        "ORDER BY p.id LIMIT 1"), {"sp": space_id})).scalar()
    if not rel or "/" not in str(rel):
        return None
    return str(rel).rsplit("/", 1)[0]


def _kept_folder(root: Path, rel: str | None) -> Path | None:
    """``rel`` (from :func:`album_folder_of`) under ``root``, only if it
    stays inside it."""
    if not rel:
        return None
    folder = root / rel
    try:
        folder.resolve(strict=False).relative_to(root.resolve(strict=False))
    except ValueError:
        return None
    if ".." in Path(rel).parts:
        return None
    return folder


def album_folder_name(title: str | None, friend_name: str) -> str:
    """``Pictures/From <friend>/<this>/``: the friend's title for the album
    (one-off photos: "Photos"), cleaned like a file name, without a "From
    <friend>" its folder already says, never cut short below 100 bytes
    (Testing r17: "From Maple House/From Maple House Summer 200/")."""
    raw = " ".join(str(title or "").split())
    for lead in (f"From {friend_name}:", f"From {friend_name} -", f"From {friend_name}"):
        rest = raw[len(lead):]
        if raw.lower().startswith(lead.lower()) and (not rest or lead[-1] in ":-" or rest[0] in " :-"):
            raw = rest.strip(" :-")
            break
    return pp.clean_folder_name(raw or "Photos", "Photos")


def reserve_name(folder: Path, taken: int, ext: str) -> Path:
    """A date-based name in ``folder`` that nothing else holds, claimed by
    creating it exclusively: two photos taken in the same minute and landing
    at once get "<date>.jpg" and "<date> (2).jpg", never one over the other."""
    taken_names = {p.name.lower() for p in folder.iterdir()}
    for _ in range(10_000):
        name = pp.date_name(taken, 0, ext, taken_names)
        dest = folder / name
        try:
            fd = os.open(dest, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            continue  # date_name added it to taken_names: the next try counts up
        os.close(fd)
        return dest
    raise OSError("no free name")


async def _store(sid: bytes, idx: int, ctx: dict[str, Any], photo_id: bytes, taken: int, data: bytes,
                 ext: str) -> bool:
    root = _pictures_root()
    if root is None:
        raise ValueError("no Pictures folder")
    friend_dir = pp.clean_folder_name(f"From {ctx['friend_name']}", "From a friend")
    album_dir = album_folder_name(ctx.get("album_name"), ctx["friend_name"])
    folder = _kept_folder(root, ctx.get("album_folder")) or root / friend_dir / album_dir
    async with _db() as s:
        removed = (await s.execute(text(
            "SELECT 1 FROM friend_shared_photos WHERE direction = 'in' AND house_key = :h AND photo_id = :p "
            "AND state IN ('removed', 'hidden') AND space_id IS NOT DISTINCT FROM :sp"),
            {"h": ctx["house_key"], "p": photo_id, "sp": ctx["space_id"]})).first()
        if removed:
            # Taken out at the source (or deleted here) before it arrived.
            await s.execute(text("UPDATE friend_share_items SET state = 'refused' WHERE share_id = :i AND idx = :x"),
                            {"i": sid, "x": idx})
            return False
    folder.mkdir(parents=True, exist_ok=True)
    dest = reserve_name(folder, taken, ext)
    tmp = folder / f".{dest.name}.tmp"
    tmp.write_bytes(data)
    os.chmod(tmp, 0o644)
    os.replace(tmp, dest)  # replaces only the empty file reserved for it
    st = dest.stat()
    rel = dest.relative_to(root).as_posix()
    async with _db() as s:
        item_id = int((await s.execute(text(
            "INSERT INTO media_items (library_id, rel_path, kind, size_bytes, mtime, taken_at, new_arrival) "
            "VALUES ('core:pictures', :r, 'image', :z, :m, CASE WHEN :t > 0 THEN to_timestamp(:t) ELSE NULL END, true) "
            "ON CONFLICT (library_id, rel_path) DO UPDATE SET size_bytes = EXCLUDED.size_bytes RETURNING id"),
            {"r": rel, "z": st.st_size, "m": st.st_mtime, "t": taken})).scalar())
        await s.execute(text(
            "INSERT INTO friend_shared_photos (direction, house_key, friend_id, friend_name, space_id, photo_id, "
            "item_id, state, share_id) VALUES ('in', :h, :f, :n, :sp, :p, :i, 'here', :sh) ON CONFLICT DO NOTHING"),
            {"h": ctx["house_key"], "f": ctx["friend_id"], "n": ctx["friend_name"][:60], "sp": ctx["space_id"],
             "p": photo_id, "i": item_id, "sh": sid})
        if ctx.get("album_id"):
            await s.execute(text("INSERT INTO photo_album_items (album_id, item_id) SELECT :a, :i "
                                 "WHERE EXISTS (SELECT 1 FROM photo_albums WHERE id = :a) ON CONFLICT DO NOTHING"),
                            {"a": ctx["album_id"], "i": item_id})
        await s.execute(text(
            "UPDATE friend_share_items SET state = 'done', library_id = 'core:pictures', rel_path = :r, "
            "media_item_id = :i, sha256 = :h WHERE share_id = :s AND idx = :x"),
            {"r": rel, "i": item_id, "h": hashlib.sha256(data).digest(), "s": sid, "x": idx})
        # The Files mark (V113): it follows the photo through Files' moves,
        # copies, zips and extracts (F1). Rebuilt here from its pixels, so
        # the house's own readers may read it.
        from domovoi.friend_houses import received_files

        await received_files.record(s, "core:pictures", rel, friend_id=ctx["friend_id"],
                                    house_key=ctx["house_key"], friend_name=ctx["friend_name"], share_id=sid,
                                    rebuilt=True)
    return True
