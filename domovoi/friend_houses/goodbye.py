"""Removing a friend tells the other house (1.6.0, owner 2026-12-08).

When this house removes a friend (Friend Houses → Friends → Remove; not a
block, which stays silent), it sends one small signed notice, an envelope
of kind :data:`domovoi.friend_houses.envelope.KIND_UNFRIEND`, over the
Friend Houses channel like any envelope, then drops the friend as before.
The other house drops the friendship on its side and shows "<house>
removed you as a friend". What already arrived stays at both houses:
messages, shared photos and files. Live shares end (shares.before_unfriend).

**Order.** The notice is built and tried while the friend is still a
friend (its keys and Tor's client key are still there), with a short
deadline (:data:`SEND_NOW_SEC`); only then is the friend dropped. A friend
that is offline gets it later: the notice waits in
``friend_houses_goodbyes`` (V117) with what reaching that one house takes,
and the retry pass tries again for up to seven days. Never delivered:
nothing more happens.

**Who gets it.** Only a friend whose own CAPS said the feature word
``core_unfriend`` (:data:`domovoi.friend_houses.plugin_wire.FEATURE_UNFRIEND`),
the build that knows this kind. Every CAPS carries the words, and every
friend not known to be older than 1.5.0 is sent one (at each start, on a
new friendship, and back when a word is first heard), whether fast
transfer or apps are on or not (Testing r19: gated on protocol 3, the
notice never went with fast transfer off, and protocol 3 was already said
by builds that didn't know the kind). An older house never gets a frame it
would refuse, nor an error, and keeps today's behaviour (it simply can't
reach this house any more). The listener takes the notice only after a
CAPS saying the word on that same connection.

**On arrival** (:func:`on_event`): checked like every envelope (the
session's authenticated house, the signature under its own context); a
notice from a house that isn't a current friend, or a replay after the
friendship already ended, changes nothing.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import text

from domovoi.friend_houses import envelope as fe
from domovoi.friend_houses import identity as fid

log = logging.getLogger("domovoi.friend_houses")

SEND_NOW_SEC = 10.0
KEEP_DAYS = 7
BODY = b"\x01"     # version 1; nothing else travels
NOTICE_TEXT = "{name} removed you as a friend."


def _db():
    from domovoi.db.session import session_scope

    return session_scope()


def _service():
    from domovoi.friend_houses import service

    return service


def notice_envelope(keys: fid.HouseKeys, *, to: bytes, epoch: bytes, seq: int) -> fe.Envelope:
    return fe.signed(keys, kind=fe.KIND_UNFRIEND, to=to, body=BODY, epoch=epoch, seq=seq,
                     sent_at=int(time.time()))


async def queue(friend_id: str) -> bool:
    """Before a removal: the notice for this friend, queued with what
    reaching it takes. False (nothing queued) for an older house, or
    without this house's keys."""
    from domovoi.friend_houses import hybrid, messages, store

    keys = fid.load()
    if keys is None:
        return False
    async with _db() as s:
        row = await store.friend(s, friend_id)
        if row is None or row.state != "active":
            return False
        from domovoi.friend_houses import plugin_wire

        peer = (await s.execute(text("SELECT peer_proto, peer_caps FROM friend_houses_friends WHERE id = :i"),
                                {"i": friend_id})).first()
        if peer is None or (peer[0] or 0) < 2 or not plugin_wire.knows(peer[1], plugin_wire.FEATURE_UNFRIEND):
            return False  # an older house: today's behaviour, no frame it would refuse
        pq = await hybrid.friend_pq(s, row.house_key)
        epoch, seq = await messages._next_seq(s)
        env = notice_envelope(keys, to=row.house_key, epoch=epoch, seq=seq)
        await s.execute(text(
            "INSERT INTO friend_houses_goodbyes (house_key, friend_name, session_key, onion_key, reach_private, "
            "pq_pinned, pq_commit, v2_seen, msg_id, envelope, expires_at) VALUES (:h, :n, :sk, :ok, :rp, :pin, "
            ":pc, :v2, :m, :e, now() + make_interval(days => :d)) ON CONFLICT (house_key) DO UPDATE SET "
            "session_key = EXCLUDED.session_key, onion_key = EXCLUDED.onion_key, "
            "reach_private = EXCLUDED.reach_private, pq_pinned = EXCLUDED.pq_pinned, "
            "pq_commit = EXCLUDED.pq_commit, v2_seen = EXCLUDED.v2_seen, msg_id = EXCLUDED.msg_id, "
            "envelope = EXCLUDED.envelope, attempts = 0, last_error = NULL, expires_at = EXCLUDED.expires_at"),
            {"h": row.house_key, "n": row.local_name[:60], "sk": row.session_key, "ok": row.onion_key,
             "rp": row.reach_private, "pin": bool(pq.pinned) if pq else False,
             "pc": pq.pq_commit if pq else None,
             "v2": bool(pq and pq.statement_version >= fid.STATEMENT_V2), "m": env.msg_id,
             "e": env.to_bytes(), "d": KEEP_DAYS})
    return True


async def _pending(house_key: bytes | None = None) -> list[dict[str, Any]]:
    async with _db() as s:
        await s.execute(text("DELETE FROM friend_houses_goodbyes WHERE expires_at <= now()"))
        rows = (await s.execute(text(
            "SELECT house_key, session_key, onion_key, pq_pinned, pq_commit, v2_seen, msg_id, envelope "
            "FROM friend_houses_goodbyes WHERE (CAST(:h AS bytea) IS NULL OR house_key = :h)"),
            {"h": house_key})).mappings().all()
    return [dict(r) for r in rows]


async def _send(row: dict[str, Any]) -> bool:
    """One try: call that house the way it accepts (its pins), say this
    house's CAPS, send the notice, wait for the ack."""
    from domovoi.friend_houses import connect as fc
    from domovoi.friend_houses import hybrid, messages
    from domovoi.friend_houses import session as fs

    keys = fid.load()
    hello = await _service().my_hello()
    if keys is None or hello is None:
        return False
    friend = fs.Friend(bytes(row["house_key"]), bytes(row["session_key"]), pq_pinned=bool(row["pq_pinned"]),
                       pq_commit=bytes(row["pq_commit"]) if row["pq_commit"] else None,
                       v2_seen=bool(row["v2_seen"]))
    pinned = bool(row["pq_pinned"])
    # After the friend row is gone the usual plan can't be read: the pins
    # kept here say how to call (DFH2 first; DFH1 only for a house never
    # seen to speak DFH2, behind the CAPS check).
    plan = hybrid.DialPlan(True, not pinned, True, friend)
    sess = await fc.open_session(_service().socks_path(), onion=fid.onion_address(bytes(row["onion_key"])),
                                 keys=keys, me=hello, friend=friend, plan=plan)
    try:
        await sess.send(fs.Kind.CAPS, await fc.GATE_CAPS(friend))
        await sess.send(fs.Kind.MESSAGE, bytes(row["envelope"]))
        kind, _ = await messages._await_ack(sess, bytes(row["msg_id"]))
        return kind is fs.Kind.MESSAGE_ACK
    finally:
        await sess.close()


async def deliver(house_key: bytes | None = None) -> int:
    """Try every waiting notice (or one house's). Delivered ones go."""
    sent = 0
    for row in await _pending(house_key):
        try:
            ok = await _send(row)
            err = None if ok else "not acknowledged"
        except Exception as e:  # noqa: BLE001 — offline: tried again on the next pass
            ok, err = False, type(e).__name__
        async with _db() as s:
            if ok:
                await s.execute(text("DELETE FROM friend_houses_goodbyes WHERE house_key = :h"),
                                {"h": row["house_key"]})
                sent += 1
            else:
                await s.execute(text(
                    "UPDATE friend_houses_goodbyes SET attempts = attempts + 1, last_error = :e "
                    "WHERE house_key = :h"), {"e": (err or "")[:200], "h": row["house_key"]})
    if sent:
        log.info("Friend Houses: %d removal notice(s) delivered", sent)
    return sent


async def send_now(house_key: bytes) -> bool:
    """The notice's first try, bounded (the removal waits at most this)."""
    try:
        return bool(await asyncio.wait_for(deliver(house_key), SEND_NOW_SEC))
    except asyncio.TimeoutError:
        log.info("Friend Houses: a removal notice will be tried again later")
        return False


async def pending_houses() -> list[Any]:
    """What Tor's key folders keep for the notices still on their way: the
    client key to reach each of those houses' onion (no way in for them)."""
    async with _db() as s:
        rows = (await s.execute(text(
            "SELECT house_key, session_key, onion_key, reach_private FROM friend_houses_goodbyes "
            "WHERE expires_at > now() AND reach_private IS NOT NULL"))).all()
    return [tuple(r) for r in rows]


# ─── arriving ─────────────────────────────────────────────────────────────


async def on_event(event: dict[str, Any]) -> bool:
    """The listener's ``unfriend`` event. True: acknowledge it (also when it
    changes nothing, so it isn't sent again)."""
    from domovoi.friend_houses import friending, store

    keys = fid.load()
    try:
        house = bytes.fromhex(event["house"])
        env = fe.parse(bytes.fromhex(event["envelope"]), sender=house,
                       recipient=keys.house_key if keys else b"")
    except (KeyError, ValueError, TypeError, fe.BadEnvelope):
        log.warning("Friend Houses: a removal notice failed its checks and was dropped")
        return False
    if env.kind != fe.KIND_UNFRIEND:
        return False
    async with _db() as s:
        friend = await store.friend_by_house(s, house)
    if friend is None or friend.state != "active":
        return True  # not a current friend (any more): a replay, or a stranger; nothing changes
    await friending.drop_friend(friend.id, removed_by_them=True)
    async with _db() as s:
        await friending._set_notice(s, {"kind": "unfriended", "text": NOTICE_TEXT.format(name=friend.local_name),
                                        "at": datetime.now(timezone.utc).isoformat()})
    log.warning("Friend Houses: a friend house removed this house as a friend")
    return True
