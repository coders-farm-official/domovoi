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

**Removed before the word came** (Testing r20): in a friendship's first
moments the friend's CAPS may not have come yet. The notice is queued all
the same, waiting for the word (``word_known`` false): this house says its
own CAPS to the friend at once, the friend answers with its own (a word
first heard is answered), and until then the friend may still call this
house, for CAPS and PING only (the listener's "leaving" entry, Tor's key
kept). Once its CAPS says the word the notice goes, with the usual retries
and seven days. A CAPS without it (an older house) or
:data:`WORD_WAIT_HOURS` (24, owner 2026-12-08) end the wait: the notice is
dropped and the removed house's way in closes at once (the listener
refuses it past its ``until``; the retry pass drops the row and
reconciles).

**Bound to one friendship** (Testing r20: a notice whose ack was lost was
sent again after the two houses became friends again, and ended the new
friendship). The notice carries :func:`friendship_tag`, which both houses
derive from that friendship's code and their two keys; the receiver
applies it only to the friendship with that tag. A new friendship with the
house drops any notice still queued for it (store.insert_friend). Retries
back off (:data:`RETRY_AFTER_SEC`) and stop after :data:`MAX_ATTEMPTS`; a
notice that went out once without its ack counts as applied when the house
then refuses this one at the handshake (it already dropped this house).

**On arrival** (:func:`on_event`): checked like every envelope (the
session's authenticated house, the signature under its own context); a
notice from a house that isn't a current friend, for another friendship,
or a replay after the friendship already ended, is acknowledged and
changes nothing. The ack goes before the listener's files change (the drop
waits :data:`APPLY_AFTER_SEC`'s reconcile), so a removal that leaves no
friend (Tor drops the main onion) doesn't cut it off.
"""

from __future__ import annotations

import asyncio
import hashlib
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
#: How long a notice waits for the removed house's word (owner 2026-12-08).
WORD_WAIT_HOURS = 24
NOTICE_TEXT = "{name} removed you as a friend."
#: Waits between tries (then the last, repeated), and the most tries; the
#: seven days still bound it.
RETRY_AFTER_SEC: tuple[int, ...] = (300, 600, 1200, 2400, 4800, 9600, 21600)
MAX_ATTEMPTS = 40
#: The receiver's reconcile after applying a notice waits this long, so the
#: ack leaves first.
APPLY_AFTER_SEC = 3.0
_TAG_CONTEXT = b"domovoi-fh-friendship-v1"


def friendship_tag(code: str | None, house_a: bytes, house_b: bytes) -> bytes:
    """The tag of one friendship, the same at both houses: its code (both
    show the same one) and the two house keys, in order."""
    lo, hi = sorted((house_a, house_b))
    return hashlib.sha256(_TAG_CONTEXT + (code or "").encode("ascii", "replace") + lo + hi).digest()[:16]


def _db():
    from domovoi.db.session import session_scope

    return session_scope()


def _service():
    from domovoi.friend_houses import service

    return service


def notice_envelope(keys: fid.HouseKeys, *, to: bytes, epoch: bytes, seq: int, tag: bytes) -> fe.Envelope:
    return fe.signed(keys, kind=fe.KIND_UNFRIEND, to=to, body=fe.unfriend_body(tag), epoch=epoch, seq=seq,
                     sent_at=int(time.time()))


async def queue(friend_id: str) -> bool | None:
    """Before a removal: the notice for this friend, queued with what
    reaching it takes. True: queued, the friend reads it; None: queued,
    waiting for the friend's word (its CAPS hasn't come yet); False:
    nothing queued (an older house, or no keys here)."""
    from domovoi.friend_houses import hybrid, messages, store

    keys = fid.load()
    if keys is None:
        return False
    async with _db() as s:
        row = await store.friend(s, friend_id)
        if row is None or row.state != "active":
            return False
        from domovoi.friend_houses import plugin_wire

        peer = (await s.execute(text(
            "SELECT peer_proto, peer_caps, peer_caps_at FROM friend_houses_friends WHERE id = :i"),
            {"i": friend_id})).first()
        if peer is None or (peer[0] is not None and peer[0] < 2):
            return False  # older than 1.5.0: today's behaviour, no frame it would refuse
        word = plugin_wire.knows(peer[1], plugin_wire.FEATURE_UNFRIEND)
        if not word and peer[2] is not None:
            return False  # its CAPS came without the word: an older house, nothing sent, no error
        pq = await hybrid.friend_pq(s, row.house_key)
        epoch, seq = await messages._next_seq(s)
        env = notice_envelope(keys, to=row.house_key, epoch=epoch, seq=seq,
                              tag=friendship_tag(row.code, keys.house_key, row.house_key))
        await s.execute(text(
            "INSERT INTO friend_houses_goodbyes (house_key, friend_name, session_key, onion_key, reach_private, "
            "pq_pinned, pq_commit, v2_seen, msg_id, envelope, expires_at, word_known, reach_public) "
            "VALUES (:h, :n, :sk, :ok, :rp, :pin, :pc, :v2, :m, :e, "
            "now() + CASE WHEN :w THEN make_interval(days => :d) ELSE make_interval(hours => :wh) END, :w, :rpub) "
            "ON CONFLICT (house_key) DO UPDATE SET "
            "session_key = EXCLUDED.session_key, onion_key = EXCLUDED.onion_key, "
            "reach_private = EXCLUDED.reach_private, pq_pinned = EXCLUDED.pq_pinned, "
            "pq_commit = EXCLUDED.pq_commit, v2_seen = EXCLUDED.v2_seen, msg_id = EXCLUDED.msg_id, "
            "envelope = EXCLUDED.envelope, attempts = 0, last_error = NULL, expires_at = EXCLUDED.expires_at, "
            "word_known = EXCLUDED.word_known, reach_public = EXCLUDED.reach_public, sent_once = FALSE, "
            "next_at = now()"),
            {"h": row.house_key, "n": row.local_name[:60], "sk": row.session_key, "ok": row.onion_key,
             "rp": row.reach_private, "pin": bool(pq.pinned) if pq else False,
             "pc": pq.pq_commit if pq else None,
             "v2": bool(pq and pq.statement_version >= fid.STATEMENT_V2), "m": env.msg_id,
             "e": env.to_bytes(), "d": KEEP_DAYS, "w": word, "wh": WORD_WAIT_HOURS,
             "rpub": None if word else row.reach_public})
    return True if word else None


async def _pending(house_key: bytes | None = None) -> list[dict[str, Any]]:
    """The notices due now (or one house's, due or not), word known."""
    async with _db() as s:
        await s.execute(text("DELETE FROM friend_houses_goodbyes WHERE expires_at <= now() "
                             "OR attempts >= :m"), {"m": MAX_ATTEMPTS})
        rows = (await s.execute(text(
            "SELECT house_key, session_key, onion_key, pq_pinned, pq_commit, v2_seen, msg_id, envelope, "
            "sent_once, attempts FROM friend_houses_goodbyes WHERE word_known AND "
            "(CAST(:h AS bytea) IS NULL AND next_at <= now() OR house_key = :h)"),
            {"h": house_key})).mappings().all()
    return [dict(r) for r in rows]


def _friend_of(row: dict[str, Any]) -> Any:
    from domovoi.friend_houses import session as fs

    return fs.Friend(bytes(row["house_key"]), bytes(row["session_key"]), pq_pinned=bool(row["pq_pinned"]),
                     pq_commit=bytes(row["pq_commit"]) if row["pq_commit"] else None,
                     v2_seen=bool(row["v2_seen"]))


async def _open(row: dict[str, Any]) -> Any:
    """A session with that house, called the way it accepts (its pins kept
    here: after the friend row is gone the usual plan can't be read; DFH2
    first, DFH1 only for a house never seen to speak DFH2, behind the CAPS
    check)."""
    from domovoi.friend_houses import connect as fc
    from domovoi.friend_houses import hybrid

    keys = fid.load()
    hello = await _service().my_hello()
    if keys is None or hello is None:
        raise fc.Unreachable("no keys or address here yet")
    friend = _friend_of(row)
    plan = hybrid.DialPlan(True, not bool(row["pq_pinned"]), True, friend)
    return await fc.open_session(_service().socks_path(), onion=fid.onion_address(bytes(row["onion_key"])),
                                 keys=keys, me=hello, friend=friend, plan=plan)


class _Applied(Exception):
    """The house refused this one at the handshake after the notice went
    out: it already applied it."""


async def _send(row: dict[str, Any]) -> bool:
    """One try: call that house the way it accepts (its pins), say this
    house's CAPS, send the notice, wait for the ack."""
    from domovoi.friend_houses import connect as fc
    from domovoi.friend_houses import messages
    from domovoi.friend_houses import session as fs

    try:
        sess = await _open(row)
    except fs.SessionRefused as e:
        if row.get("sent_once"):
            raise _Applied() from e
        raise
    try:
        await sess.send(fs.Kind.CAPS, await fc.GATE_CAPS(_friend_of(row)))
        await sess.send(fs.Kind.MESSAGE, bytes(row["envelope"]))
        async with _db() as s:
            await s.execute(text("UPDATE friend_houses_goodbyes SET sent_once = TRUE WHERE house_key = :h"),
                            {"h": row["house_key"]})
        row["sent_once"] = True
        kind, _ = await messages._await_ack(sess, bytes(row["msg_id"]))
        return kind is fs.Kind.MESSAGE_ACK
    finally:
        await sess.close()


async def say_caps(house_key: bytes) -> bool:
    """This house's CAPS (with its words) and a PING to a house removed
    before its own CAPS came: it learns this house's word and answers with
    its own (plugin_mail.on_caps), which lets the notice go."""
    from domovoi.friend_houses import connect as fc
    from domovoi.friend_houses import session as fs

    async with _db() as s:
        row = (await s.execute(text(
            "SELECT house_key, session_key, onion_key, pq_pinned, pq_commit, v2_seen FROM friend_houses_goodbyes "
            "WHERE house_key = :h"), {"h": house_key})).mappings().first()
    if row is None:
        return False
    try:
        sess = await _open(dict(row))
        try:
            await sess.send(fs.Kind.CAPS, await fc.GATE_CAPS(_friend_of(dict(row))))
            await sess.ping(timeout=30)
        finally:
            await sess.close()
        return True
    except Exception as e:  # noqa: BLE001 — its next start or CAPS still tells it
        log.info("Friend Houses: a removed house couldn't be told this house's CAPS (%s)", type(e).__name__)
        return False


async def on_caps(house: bytes, slugs: tuple[str, ...]) -> None:
    """A CAPS from a house whose notice waits for its word: with the word
    the notice goes now; without it (an older house) the wait ends and
    nothing is sent."""
    from domovoi.friend_houses import plugin_wire

    async with _db() as s:
        row = (await s.execute(text(
            "SELECT word_known FROM friend_houses_goodbyes WHERE house_key = :h"), {"h": house})).first()
        if row is None or row[0]:
            return
        if plugin_wire.FEATURE_UNFRIEND in slugs:
            # Within its 24 hours: it goes now, with the usual seven days.
            await s.execute(text("UPDATE friend_houses_goodbyes SET word_known = TRUE, reach_public = NULL, "
                                 "next_at = now(), expires_at = created_at + make_interval(days => :d) "
                                 "WHERE house_key = :h AND expires_at > now()"), {"h": house, "d": KEEP_DAYS})
        else:
            await s.execute(text("DELETE FROM friend_houses_goodbyes WHERE house_key = :h"), {"h": house})
    await deliver(house)
    try:
        await _service().reconcile()  # its way in (CAPS only) goes
    except Exception:  # noqa: BLE001 — the next reconcile does it
        pass


async def deliver(house_key: bytes | None = None) -> int:
    """Try every waiting notice (or one house's). Delivered ones go."""
    sent = 0
    for row in await _pending(house_key):
        try:
            ok = await _send(row)
            err = None if ok else "not acknowledged"
        except _Applied:
            ok, err = True, None
            log.info("Friend Houses: a removal notice was already applied (the house refuses this one now)")
        except Exception as e:  # noqa: BLE001 — offline: tried again on the next pass
            ok, err = False, type(e).__name__
        async with _db() as s:
            if ok:
                await s.execute(text("DELETE FROM friend_houses_goodbyes WHERE house_key = :h"),
                                {"h": row["house_key"]})
                sent += 1
            else:
                wait = RETRY_AFTER_SEC[min(int(row["attempts"]), len(RETRY_AFTER_SEC) - 1)]
                await s.execute(text(
                    "UPDATE friend_houses_goodbyes SET attempts = attempts + 1, last_error = :e, "
                    "next_at = now() + make_interval(secs => :w) WHERE house_key = :h"),
                    {"e": (err or "")[:200], "w": wait, "h": row["house_key"]})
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


async def end_waits() -> int:
    """Notices still waiting for their word past :data:`WORD_WAIT_HOURS`:
    dropped, and the removed houses' way in closed (a reconcile). Returns
    how many."""
    async with _db() as s:
        gone = (await s.execute(text(
            "DELETE FROM friend_houses_goodbyes WHERE NOT word_known AND expires_at <= now() "
            "RETURNING house_key"))).all()
    if gone:
        log.info("Friend Houses: %d removal notice(s) never got their word in 24 hours; dropped", len(gone))
        await _service().reconcile()
    return len(gone)


async def pending_houses() -> list[dict[str, Any]]:
    """What Tor's key folders and the listener keep for the notices still
    on their way: the client key to reach each of those houses' onion; and,
    only while a notice waits for that house's word, its way in for CAPS and
    PING (``reach_public``, its pins)."""
    async with _db() as s:
        rows = (await s.execute(text(
            "SELECT house_key, session_key, onion_key, reach_private, reach_public, word_known, "
            "pq_pinned, pq_commit, v2_seen, extract(epoch FROM expires_at) AS until FROM friend_houses_goodbyes "
            "WHERE expires_at > now() AND reach_private IS NOT NULL"))).mappings().all()
    return [dict(r) for r in rows]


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
    if keys is None or env.body[1:] != friendship_tag(friend.code, keys.house_key, house):
        # For an earlier friendship (its ack was lost, the houses are
        # friends again): acknowledged, never applied to this one.
        log.info("Friend Houses: a removal notice for an earlier friendship was ignored")
        return True
    await friending.drop_friend(friend.id, removed_by_them=True, reconcile_after=APPLY_AFTER_SEC)
    async with _db() as s:
        await friending._set_notice(s, {"kind": "unfriended", "text": NOTICE_TEXT.format(name=friend.local_name),
                                        "at": datetime.now(timezone.utc).isoformat()})
    log.warning("Friend Houses: a friend house removed this house as a friend")
    return True
