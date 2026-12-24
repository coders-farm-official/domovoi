"""Removing a friend tells the other house (1.6.0, owner 2026-12-08).

When this house removes a friend (Friend Houses → Friends → Remove; not a
block, which stays silent), it sends one small signed notice, an envelope
of kind :data:`domovoi.friend_houses.envelope.KIND_UNFRIEND`, over the
Friend Houses channel like any envelope, then drops the friend as before.
The other house drops the friendship on its side and shows "<house>
removed you as a friend". What already arrived stays at both houses:
messages, shared photos and files. Live shares end (shares.end_for_removal).

**Order.** The notice is read and built while the house is still a friend and
queued in the removal's own transaction, so it exists exactly when the friend
is gone here (:func:`prepare`, :func:`store_notice`); it is sent at once
afterwards, with a short deadline (:data:`SEND_NOW_SEC`). A friend that is
offline gets it later: the notice waits in ``friend_houses_goodbyes`` (V117)
with what reaching that one house takes, and the retry pass tries again for up
to seven days. Never delivered: nothing more happens.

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
derive from their two keys and the friendship's two reach keys; the
receiver ignores it only when its tag is one of a friendship with that
house it already ended (:func:`note_ended`), and otherwise applies it,
logging both tags hashed if they differ (Testing r21). A new friendship with the
house drops any notice still queued for it (store.insert_friend). Retries
back off (:data:`RETRY_AFTER_SEC`) and stop after :data:`MAX_ATTEMPTS`; a
notice that went out once without its ack counts as applied when the house
then refuses this one at the handshake (it already dropped this house).
Tries that can't get through end the notice early: 3 in a row after it
went out once, 3 in a row refused at the handshake (the house removed this
one too; a try that then finds it unreachable counts as refused, since it
withdrew this house's key), else 6 in a row unreachable.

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
from types import SimpleNamespace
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
RETRY_AFTER_SEC: tuple[int, ...] = (30, 90, 300, 600, 1200, 2400, 4800, 9600, 21600)
MAX_ATTEMPTS = 40
#: Tries in a row that couldn't reach the house before the notice is given
#: up: after it went out once (its ack lost; the house most likely applied
#: it and no longer lets this one in), and when it never went (the house
#: removed this one too, or stays away). Testing r22: such a row retried
#: for days.
UNREACHABLE_AFTER_SENT = 3
UNREACHABLE_MAX = 6
#: Tries in a row refused at the handshake (its listener no longer knows
#: this house: it removed this one too) before the notice is given up as
#: pointless (Testing r23: two houses that removed each other kept their
#: notices for days; only "Unreachable" counted).
REFUSED_MAX = 3
#: last_error for a try that couldn't reach a house which refused this one
#: at the handshake before: it ended the friendship too, and then withdrew
#: this house's key, so its onion can't be reached any more. Counted
#: toward :data:`REFUSED_MAX`, not :data:`UNREACHABLE_MAX` (Testing r24: two
#: houses removed each other; once A gave up and withdrew B's key, B's
#: tries turned "Unreachable" and ran 6 tries, ~38 minutes).
REFUSED_THEN_UNREACHABLE = "Unreachable (refused before)"
#: last_error words the give-up streak counts.
_NO_WAY = ("Unreachable", "Refused", REFUSED_THEN_UNREACHABLE)
#: The receiver's reconcile after applying a notice waits this long, so the
#: ack leaves first.
APPLY_AFTER_SEC = 3.0
_TAG_CONTEXT = b"domovoi-fh-friendship-v2"
#: Ended friendships remembered per house (their tags), so a late notice
#: for one of them is told from a notice for this one.
ENDED_KEEP = 8
#: ...and for this long. A notice is sent for at most :data:`KEEP_DAYS` (7)
#: after it is queued, so a late one for an ended friendship comes within
#: days of its end; 30 leaves room for a house restored from a backup or
#: with a clock that was wrong.
ENDED_DAYS = 30


def friendship_tag(house_a: bytes, house_b: bytes, reach_publics: tuple[bytes, bytes] | None,
                   code: str | None = None) -> bytes:
    """The tag of one friendship, the same at both houses: the two houses'
    keys and the two reach keys the friendship was made with (the asking
    house's, in its request; the accepting house's, in its accept), in
    order. Each house holds one public half and the other's private half,
    so each derives both. Testing r21: the pairing code was used before,
    and on fast re-pairing the two houses could keep different codes (two
    runs of one request at once; see friending.deliver_pending). Without
    the reach keys (an old row), the code stands in."""
    lo, hi = sorted((house_a, house_b))
    if reach_publics is not None:
        k1, k2 = sorted(reach_publics)
        material = b"keys" + k1 + k2
    else:
        material = b"code" + (code or "").encode("ascii", "replace")
    return hashlib.sha256(_TAG_CONTEXT + lo + hi + material).digest()[:16]


def tag_for(row: Any, my_house: bytes) -> bytes:
    """A friend row's friendship tag (store.FriendRow, or a mapping with
    house_key, reach_public, reach_private, code)."""
    get = row.get if isinstance(row, dict) else (lambda k: getattr(row, k, None))
    pubs = None
    own, theirs = get("reach_public"), get("reach_private")
    if own and theirs:
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

        from domovoi.friend_houses.noise import public_bytes

        pubs = (bytes(own), public_bytes(X25519PrivateKey.from_private_bytes(bytes(theirs))))
    return friendship_tag(my_house, bytes(get("house_key")), pubs, get("code"))


def _short(b: bytes | str | None) -> str:
    """A hash prefix for the log: diagnosable, not the value."""
    raw = b.encode("utf-8", "replace") if isinstance(b, str) else (b or b"")
    return hashlib.sha256(raw).hexdigest()[:8]


async def note_ended(s: Any, house_key: bytes, *tags: bytes) -> None:
    """Remember the tags of a friendship with this house that just ended
    (table ``friend_houses_ended``). Old ones go: see :data:`ENDED_DAYS`."""
    for t in tags:
        await s.execute(text(
            "INSERT INTO friend_houses_ended (house_key, tag) VALUES (:h, :t) "
            "ON CONFLICT (house_key, tag) DO UPDATE SET ended_at = now()"), {"h": house_key, "t": t})
    await s.execute(text("DELETE FROM friend_houses_ended WHERE ended_at < now() - make_interval(days => :d)"),
                    {"d": ENDED_DAYS})
    await s.execute(text(
        "DELETE FROM friend_houses_ended WHERE house_key = :h AND tag NOT IN "
        "(SELECT tag FROM friend_houses_ended WHERE house_key = :h ORDER BY ended_at DESC, tag LIMIT :n)"),
        {"h": house_key, "n": ENDED_KEEP})


async def _ended(s: Any, house_key: bytes) -> list[str]:
    rows = await s.execute(text(
        "SELECT tag FROM friend_houses_ended WHERE house_key = :h "
        "AND ended_at >= now() - make_interval(days => :d)"), {"h": house_key, "d": ENDED_DAYS})
    return [bytes(r[0]).hex() for r in rows]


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
    """The notice for this friend, queued with what reaching it takes, in a
    transaction of its own (a removal queues it in the removal's:
    :func:`prepare`, :func:`store_notice`). True: queued, the friend reads
    it; None: queued, waiting for the friend's word (its CAPS hasn't come
    yet); False: nothing queued (an older house, or no keys here)."""
    async with _db() as s:
        notice = await prepare(s, friend_id)
        return False if notice is None else await store_notice(s, notice)


async def prepare(s: Any, friend_id: str) -> tuple[Any, ...] | None:
    """What the notice needs, read while the house is still a friend; None:
    no notice is due."""
    from domovoi.friend_houses import hybrid, store

    keys = fid.load()
    if keys is None:
        return None
    row = await store.friend(s, friend_id)
    if row is None or row.state != "active":
        return None
    from domovoi.friend_houses import plugin_wire

    peer = (await s.execute(text(
        "SELECT peer_proto, peer_caps, peer_caps_at FROM friend_houses_friends WHERE id = :i"),
        {"i": friend_id})).first()
    if peer is None or (peer[0] is not None and peer[0] < 2):
        return None  # older than 1.5.0: today's behaviour, no frame it would refuse
    word = plugin_wire.knows(peer[1], plugin_wire.FEATURE_UNFRIEND)
    if not word and peer[2] is not None:
        return None  # its CAPS came without the word: an older house, nothing sent, no error
    pq = await hybrid.friend_pq(s, row.house_key)
    if not word and pq is not None and (pq.pinned or pq.statement_version >= fid.STATEMENT_V2):
        # No CAPS from it yet, but it speaks the hybrid handshake (a v2
        # statement): every released Domovoi that does reads this notice
        # (1.6.0). Sent now, not left waiting for a CAPS that may never
        # come (Testing r22: removed in a friendship's first seconds,
        # the notice waited and the other house kept the friendship).
        word = True
    return keys, row, pq, word


async def queue_for(s: Any, *, statement: Any, reach_private: bytes, reach_public: bytes, name: str,
                    code: str | None, shard: int) -> bool | None:
    """The removal notice for a house this one never listed: it accepted a
    request this house gave up, so it lists this one. Built from its accept
    (statement and key to reach it) and what was kept of the request. True
    or None as :func:`queue` says."""
    from domovoi.friend_houses import hybrid

    keys = fid.load()
    row = SimpleNamespace(house_key=statement.house_key, local_name=name, session_key=statement.session_key,
                          onion_key=statement.onion_key, reach_private=reach_private,
                          reach_public=reach_public, code=code, known_shard=shard)
    pins = hybrid.new_friend_columns(statement)
    pq = SimpleNamespace(pinned=pins["pinned"], pq_commit=pins["pq_commit"],
                         statement_version=pins["statement_version"])
    word = bool(pq.pinned or pq.statement_version >= fid.STATEMENT_V2)
    return await store_notice(s, (keys, row, pq, word))


async def store_notice(s: Any, notice: tuple[Any, ...]) -> bool | None:
    """Queue the notice :func:`prepare` read (it takes the state row, for the
    sequence). True or None as :func:`queue` says."""
    from domovoi.friend_houses import messages

    keys, row, pq, word = notice
    epoch, seq = await messages._next_seq(s)
    env = notice_envelope(keys, to=row.house_key, epoch=epoch, seq=seq,
                          tag=tag_for(row, keys.house_key))
    await s.execute(text(
        "INSERT INTO friend_houses_goodbyes (house_key, friend_name, session_key, onion_key, reach_private, "
        "pq_pinned, pq_commit, v2_seen, msg_id, envelope, expires_at, word_known, reach_public, shard) "
        "VALUES (:h, :n, :sk, :ok, :rp, :pin, :pc, :v2, :m, :e, "
        "now() + CASE WHEN :w THEN make_interval(days => :d) ELSE make_interval(hours => :wh) END, :w, :rpub, :sh) "
        "ON CONFLICT (house_key) DO UPDATE SET "
        "session_key = EXCLUDED.session_key, onion_key = EXCLUDED.onion_key, "
        "reach_private = EXCLUDED.reach_private, pq_pinned = EXCLUDED.pq_pinned, "
        "pq_commit = EXCLUDED.pq_commit, v2_seen = EXCLUDED.v2_seen, msg_id = EXCLUDED.msg_id, "
        "envelope = EXCLUDED.envelope, attempts = 0, last_error = NULL, expires_at = EXCLUDED.expires_at, "
        "word_known = EXCLUDED.word_known, reach_public = EXCLUDED.reach_public, sent_once = FALSE, "
        "shard = EXCLUDED.shard, next_at = now()"),
        {"h": row.house_key, "n": row.local_name[:60], "sk": row.session_key, "ok": row.onion_key,
         "rp": row.reach_private, "pin": bool(pq.pinned) if pq else False,
         "pc": pq.pq_commit if pq else None,
         "v2": bool(pq and pq.statement_version >= fid.STATEMENT_V2), "m": env.msg_id,
         "e": env.to_bytes(), "d": KEEP_DAYS, "w": word, "wh": WORD_WAIT_HOURS,
         "rpub": None if word else row.reach_public, "sh": row.known_shard})
    return True if word else None


async def _pending(house_key: bytes | None = None) -> list[dict[str, Any]]:
    """The notices due now (or one house's, due or not), word known."""
    async with _db() as s:
        rows = (await s.execute(text(
            "SELECT house_key, session_key, onion_key, pq_pinned, pq_commit, v2_seen, msg_id, envelope, "
            "sent_once, attempts, last_error, CASE WHEN last_error = ANY(:no_way) THEN attempts ELSE 0 END "
            "AS unreachable, shard "
            "FROM friend_houses_goodbyes WHERE word_known AND "
            "(CAST(:h AS bytea) IS NULL AND next_at <= now() OR house_key = :h)"),
            {"h": house_key, "no_way": list(_NO_WAY)})).mappings().all()
    return [dict(r) for r in rows]


async def _expire() -> int:
    """Notices past their seven days (or MAX_ATTEMPTS): gone, logged once."""
    async with _db() as s:
        gone = (await s.execute(text(
            "DELETE FROM friend_houses_goodbyes WHERE word_known AND (expires_at <= now() OR attempts >= :m) "
            "RETURNING house_key"), {"m": MAX_ATTEMPTS})).all()
    if gone:
        log.info("Friend Houses: %d removal notice(s) never delivered in seven days; dropped", len(gone))
    return len(gone)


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
    hello = _service().goodbye_hello_for(row)  # the shard the removed friend was on (may be dormant)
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
            "SELECT house_key, session_key, onion_key, pq_pinned, pq_commit, v2_seen, shard "
            "FROM friend_houses_goodbyes WHERE house_key = :h"), {"h": house_key})).mappings().first()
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
    """Try every waiting notice (or one house's). Delivered ones go. A
    house already being tried (the retry pass, the 30-second sweep and a
    removal's first try all call this) is skipped."""
    from domovoi.friend_houses import session as fs

    return await _deliver(fs, house_key)


_IN_FLIGHT: set[bytes] = set()


async def _deliver(fs: Any, house_key: bytes | None) -> int:
    sent = 0
    gave_up: list[bytes] = []
    expired = await _expire()
    for row in await _pending(house_key):
        hk = bytes(row["house_key"])
        if hk in _IN_FLIGHT:
            continue
        _IN_FLIGHT.add(hk)
        try:
            ok = await _send(row)
            err = None if ok else "not acknowledged"
        except _Applied:
            ok, err = True, None
            log.info("Friend Houses: a removal notice was already applied (the house refuses this one now)")
        except fs.SessionRefused:
            ok, err = False, "Refused"  # its listener closed on this house: not a friend there
        except Exception as e:  # noqa: BLE001 — offline: tried again on the next pass
            ok, err = False, type(e).__name__
        finally:
            _IN_FLIGHT.discard(hk)
        async with _db() as s:
            if ok:
                await s.execute(text("DELETE FROM friend_houses_goodbyes WHERE house_key = :h"),
                                {"h": row["house_key"]})
                sent += 1
            else:
                if err == "Unreachable" and row.get("last_error") in ("Refused", REFUSED_THEN_UNREACHABLE):
                    err = REFUSED_THEN_UNREACHABLE
                refused = err in ("Refused", REFUSED_THEN_UNREACHABLE)
                unreachable = err in _NO_WAY
                streak = int(row.get("unreachable") or 0) + 1 if unreachable else 0
                limit = (UNREACHABLE_AFTER_SENT if row.get("sent_once")
                         else REFUSED_MAX if refused else UNREACHABLE_MAX)
                if unreachable and streak >= limit:
                    await s.execute(text("DELETE FROM friend_houses_goodbyes WHERE house_key = :h"),
                                    {"h": row["house_key"]})
                    why = ("it no longer knows this house (it ended the friendship too)" if refused
                           else "it couldn't be reached")
                    log.info("Friend Houses: a removal notice was given up: %s, %d tries in a row%s", why, streak,
                             " after it went out once (most likely applied)" if row.get("sent_once") else "")
                    gave_up.append(row["house_key"])
                    continue
                wait = RETRY_AFTER_SEC[min(int(row["attempts"]), len(RETRY_AFTER_SEC) - 1)]
                await s.execute(text(
                    "UPDATE friend_houses_goodbyes SET attempts = attempts + 1, last_error = :e, "
                    "next_at = now() + make_interval(secs => :w) WHERE house_key = :h"),
                    {"e": (err if unreachable else (err or ""))[:200], "w": wait, "h": row["house_key"]})
    if sent:
        log.info("Friend Houses: %d removal notice(s) delivered", sent)
    if sent or gave_up or expired:
        # Their Tor keys (bye keys) go with the rows (Testing r23: an
        # expired row's key stayed until some later reconcile).
        try:
            await _service().reconcile()
        except Exception:  # noqa: BLE001 — the next reconcile does it
            pass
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
            "pq_pinned, pq_commit, v2_seen, shard, extract(epoch FROM expires_at) AS until FROM friend_houses_goodbyes "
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
        ended = await _ended(s, house)
    if friend is None or friend.state != "active" or keys is None:
        return True  # not a current friend (any more): a replay, or a stranger; nothing changes
    theirs, ours = env.body[1:], tag_for(friend, keys.house_key)
    if theirs != ours:
        if theirs.hex() in ended:
            # Provably for a friendship already ended here (its ack was
            # lost and the houses are friends again): acknowledged, never
            # applied to this one.
            log.info("Friend Houses: a removal notice for an earlier friendship was ignored "
                     "(its tag %s, this friendship's %s, code %s)", _short(theirs), _short(ours),
                     _short(friend.code))
            return True
        # Not one this house ended: it names this house pair and no older
        # friendship, so it is this one (Testing r21: the houses kept
        # different codes; ignoring it left a one-sided friendship).
        log.warning("Friend Houses: a removal notice's tag differs from this friendship's (its %s, ours %s, "
                    "code %s); applied", _short(theirs), _short(ours), _short(friend.code))
    # Their tag is remembered in the removal's own transaction: noted before
    # it, a removal that failed would have ignored the notice's next try.
    await friending.drop_friend(friend.id, removed_by_them=True, reconcile_after=APPLY_AFTER_SEC,
                                ended_tags=(theirs,))
    async with _db() as s:
        await friending._set_notice(s, {"kind": "unfriended", "text": NOTICE_TEXT.format(name=friend.local_name),
                                        "at": datetime.now(timezone.utc).isoformat()})
    log.warning("Friend Houses: a friend house removed this house as a friend")
    return True
