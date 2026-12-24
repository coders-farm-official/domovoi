"""Moving friends off an over-full hidden address (FRIEND-SHARDS, 1.6.0).

A house that reached 1.6.0 with more than ``SHARD_SIZE`` friends keeps them
all on shard 0 (only new friends are placed by ``assign_shard``), and a Tor
reload on an address with many authorized clients can cut a connected friend
off for minutes. So the overflow is moved, a few friends at a time, as an
ordinary address change (no new wire format):

1. :func:`step` picks up to :data:`MOVE_AT_ONCE` friends from an over-full
   shard (not close friends first, then the most recently seen), sets
   ``shard`` to the lowest shard with room and ``moving_from`` to the old
   one, and marks ``announce_needed``.
2. The reconcile keeps the friend's key on BOTH addresses while
   ``moving_from`` is set, and the listener answers the friend with the NEW
   address's statement even on the old address's socket (friends.json
   ``shard``), so a call on the old address never undoes the move.
3. Every call to the friend carries the new address's statement
   (``hello_for`` follows ``shard``). When that call works the friend is
   noted as told (``move_acked_at``) and, to make a quiet friend call in,
   this house sends its CAPS in the same session: the friend answers a CAPS
   by calling back (plugin_mail.on_caps) on the address it now has.
4. The move FINISHES when the friend calls in on the new address's socket
   (``presence.saw`` calls :func:`finish`): only that proves it can reach the new onion. The
   old address's key then goes at the next reconcile. If it never does, the
   move ends anyway :data:`MOVE_DROP_AFTER_SEC` after the first delivery
   (never before one): no friend stays on two addresses forever.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import text

from domovoi.friend_houses import identity as fid
from domovoi.friend_houses import limits, store

log = logging.getLogger(__name__)

#: Friends moving at once; no more start while this many are unfinished.
MOVE_AT_ONCE = 4
#: A move ends this long after the friend was first told, call-in or not.
MOVE_DROP_AFTER_SEC = 7 * 24 * 3600
#: A move whose friend was never told the new address is undone this long
#: after it began (the friend never learned the new address, so going back is
#: safe); the same friend is not picked again for as long.
MOVE_UNDO_AFTER_SEC = 7 * 24 * 3600
#: Tor serves a key this long after the reload that included it: only then is
#: the move "ready" and the friend told the new address (R8-SHARDMOVE-1).
MOVE_SETTLE_SEC = 120
#: A told friend that hasn't called in is nudged (our CAPS) this often.
NUDGE_EVERY_SEC = 3600


def _db():
    from domovoi.db.session import session_scope

    return session_scope()


def _service():
    from domovoi.friend_houses import service

    return service


def _now() -> datetime:
    """The clock the bound reads (tests replace it)."""
    return datetime.now(timezone.utc)


async def _start_moves(s: Any, room: int) -> int:
    """Start up to ``room`` moves off shards holding more than SHARD_SIZE
    ACTIVE FRIENDS. Returns how many started.

    Only friends count toward the excess: an open friend file or a pending
    request merely reserves a place and is never moved, so it must not make a
    friend move (cycle 160, item 9a: two friends and one unused file on a
    size-1 shard moved BOTH friends and left the shard empty). The target
    (``assign_shard``) still counts every place, reservations included."""
    if all(n <= limits.SHARD_SIZE for n in (await store.shard_summary(s)).values()):
        return 0  # nothing to move: no lock taken
    # The friend rows, then the state row (plugin_mail's lock order).
    from domovoi.friend_houses import plugin_mail

    await plugin_mail.lock_friends(s, "state = 'active'")
    await store.lock_places(s)
    counts = await store.shard_summary(s)
    started = 0
    for shard in sorted(counts):
        excess = counts[shard] - limits.SHARD_SIZE
        if excess <= 0 or started >= room:
            continue
        rows = (await s.execute(text(
            "SELECT id FROM friend_houses_friends WHERE state = 'active' AND shard = :sh "
            "AND moving_from IS NULL AND (move_undone_at IS NULL OR move_undone_at <= :undo_cut) "
            "ORDER BY close ASC, last_seen_at DESC NULLS LAST, id LIMIT :n"),
            {"sh": shard, "n": min(excess, room - started),
             "undo_cut": _now() - timedelta(seconds=MOVE_UNDO_AFTER_SEC)})).all()
        for (fid_,) in rows:
            target = await store.assign_shard(s)
            if target == shard:  # no room anywhere else is not a thing (it makes a new one)
                continue
            await s.execute(text(
                "UPDATE friend_houses_friends SET shard = :t, moving_from = :f, move_acked_at = NULL, "
                "move_ready_at = NULL, move_loaded_at = NULL, move_started_at = :now, "
                "announce_needed = TRUE WHERE id = :i"), {"t": target, "f": shard, "i": fid_, "now": _now()})
            started += 1
    return started


async def _end_overdue(s: Any) -> int:
    """A move is finished or undone, never left for ever.

    Told (``move_acked_at``) and past its bound: the old key goes, and the
    friend is told its address once more (a friend that still dials the old
    one fails once and hears the new one on this house's next call).

    Not acknowledged (``move_acked_at`` empty: no call of THIS house's
    carrying the new statement worked) and past :data:`MOVE_UNDO_AFTER_SEC`
    since it began: undone in ONE statement, the shard back to
    ``moving_from``, every move column cleared, and the friend marked to be
    told its address again. "Not acknowledged" isn't "never learned": a
    ready mover that called in was answered with the new statement by the
    listener and may hold it (Security, R8F-SHARDMOVE-2a), so this house
    calls it with its old address again once the statements are rebuilt.
    The next reconcile takes the target's key away (and the target out of
    the torrc first when this move made it and it is now empty)."""
    now = _now()
    res = await s.execute(text(
        "UPDATE friend_houses_friends SET moving_from = NULL, move_acked_at = NULL, move_ready_at = NULL, "
        "move_loaded_at = NULL, move_started_at = NULL, announce_needed = TRUE "
        "WHERE state = 'active' AND moving_from IS NOT NULL AND move_acked_at IS NOT NULL "
        "AND move_acked_at <= :c"), {"c": now - timedelta(seconds=MOVE_DROP_AFTER_SEC)})
    n = int(res.rowcount or 0)
    res = await s.execute(text(
        "UPDATE friend_houses_friends SET shard = moving_from, moving_from = NULL, move_acked_at = NULL, "
        "move_ready_at = NULL, move_loaded_at = NULL, move_started_at = NULL, move_undone_at = :now, "
        "announce_needed = TRUE "
        "WHERE state = 'active' AND moving_from IS NOT NULL AND move_acked_at IS NULL "
        "AND move_started_at IS NOT NULL AND move_started_at <= :c"),
        {"c": now - timedelta(seconds=MOVE_UNDO_AFTER_SEC), "now": now})
    if res.rowcount:
        log.info("Friend Houses: %d friend(s) never reached in seven days stay on their old address", res.rowcount)
    return n + int(res.rowcount or 0)


async def settle() -> int:
    """Moves whose key Tor loaded :data:`MOVE_SETTLE_SEC` ago or more become
    ready (R8-SHARDMOVE-1): the friend is told the new address and the
    listener answers it with that address on any socket. Returns how many."""
    async with _db() as s:
        res = await s.execute(text(
            "UPDATE friend_houses_friends SET move_ready_at = :now "
            "WHERE state = 'active' AND moving_from IS NOT NULL AND move_ready_at IS NULL "
            "AND move_loaded_at IS NOT NULL AND move_loaded_at <= :c"),
            {"now": _now(), "c": _now() - timedelta(seconds=MOVE_SETTLE_SEC)})
        n = int(res.rowcount or 0)
    if n:
        log.info("Friend Houses: %d friend(s) can now be told their new address", n)
        _service().schedule_reconcile()  # rewrites the listener's list
        _service().tell_moved_soon()
    return n


async def step() -> int:
    """One pass of the retry loop. Returns how many friends changed state
    (a move started or ended); a change schedules a reconcile."""
    changed = 0
    async with _db() as s:
        ended = await _end_overdue(s)
    changed += ended
    if ended:
        # Ended or undone moves are marked to be told their address again:
        # told after the reconcile that rebuilds the statements, the way
        # settle() does it (Security note on R8F-SHARDMOVE-2a).
        _service().schedule_reconcile()
        _service().tell_moved_soon()
    await settle()
    async with _db() as s:
        in_flight = int((await s.execute(text(
            "SELECT count(*) FROM friend_houses_friends WHERE state = 'active' "
            "AND moving_from IS NOT NULL"))).scalar() or 0)
        if in_flight < MOVE_AT_ONCE:
            changed += await _start_moves(s, MOVE_AT_ONCE - in_flight)
    if changed:
        log.info("Friend Houses: moving friends between this house's hidden addresses (%d changed)", changed)
        _service().schedule_reconcile()
    await nudge_quiet()
    return changed


async def nudge_quiet() -> int:
    """A friend told its new address but not yet heard on it: call it once
    an hour with our CAPS (presence._dial), so it calls back on the new
    address. At most MOVE_AT_ONCE at a time. Returns how many answered."""
    from domovoi.friend_houses import presence

    keys = fid.load()
    if keys is None:
        return 0
    async with _db() as s:
        due = {str(r[0]) for r in await s.execute(text(
            "SELECT id FROM friend_houses_friends WHERE state = 'active' AND moving_from IS NOT NULL "
            "AND move_acked_at IS NOT NULL"))}
        friends = [f for f in await store.active_friends(s) if f.id in due]
    now = time.monotonic()
    friends = [f for f in friends if now - presence.NUDGED.get(f.id, -1e9) >= NUDGE_EVERY_SEC]
    answered = 0
    for f in friends[:MOVE_AT_ONCE]:
        hello = await _service().hello_for(f)
        presence.NUDGED[f.id] = now
        if hello is None:
            continue
        if await presence._dial(f, keys, hello, False):
            answered += 1
    return answered


async def finish(s: Any, house_key: bytes, socket_shard: int) -> bool:
    """End the move of the friend ``house_key`` if it is being moved TO
    ``socket_shard`` (it called in on that address's socket). The caller
    schedules the reconcile that takes the old key away."""
    res = await s.execute(text(
        "UPDATE friend_houses_friends SET moving_from = NULL, move_acked_at = NULL, move_ready_at = NULL, "
        "move_loaded_at = NULL, move_started_at = NULL, announce_needed = TRUE "
        "WHERE state = 'active' AND house_key = :h AND moving_from IS NOT NULL AND shard = :sh"),
        {"h": house_key, "sh": int(socket_shard)})
    if res.rowcount:
        log.info("Friend Houses: a friend called in on its new address; its old address's key goes")
    return bool(res.rowcount)
