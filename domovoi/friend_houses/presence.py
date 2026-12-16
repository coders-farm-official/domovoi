"""Presence: whether a friend's house is online, and its newest address.

Friend Houses ("serverless messaging and friend system between households").
Owner decision 18: presence is only whether a friend's **house** is online
right now. Nothing about the people in it, its rooms, or what it is doing.

**Heard from.** Every connection that works, either way, counts: a friend
calling this house (the listener's ``connected`` and ``im_back`` events),
this house delivering a message, an accept, an "I'm back". Between those,
:func:`check_all` pings each friend not heard from for a while, every
:data:`CHECK_EVERY_SEC`. A house is **online** when it was heard from in
the last :data:`ONLINE_WITHIN_SEC`.

Friends already learn when a house is on from how fast it answers (finding
29), so showing it costs no extra privacy; the check adds one short Tor
connection per friend per 10 minutes.

**Newest address.** Every connection also carries the other house's signed
address statement. When it is newer than the one kept (issued later, signed
by the same house key), it replaces it (finding 4). That is how a friend
that moved to a new address after a block (:mod:`domovoi.friend_houses.blocking`)
is followed: its first connection to each friend brings the new address.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import text

from domovoi.friend_houses import identity as fid
from domovoi.friend_houses import store

log = logging.getLogger(__name__)

ONLINE_WITHIN_SEC = 15 * 60
CHECK_EVERY_SEC = 10 * 60


def _db():
    from domovoi.db.session import session_scope

    return session_scope()


def _service():
    from domovoi.friend_houses import service

    return service


#: house key -> the address's socket an inbound session from it came in on,
#: noted by the service's event handler and taken by the next :func:`saw` for
#: that house (a friend being moved to that address has used it: its move ends).
INBOUND_SOCKET: dict[bytes, int] = {}


def note_socket(house_key: bytes, shard: int) -> None:
    if len(INBOUND_SOCKET) < 4096:
        INBOUND_SOCKET[house_key] = int(shard)


async def saw(house_key: bytes, statement: bytes | fid.AddressStatement | None = None, *,
              dialled: bytes | None = None) -> None:
    """Record that ``house_key`` was just heard from, and take its address
    statement when it is newer than the one kept. ``dialled``: the onion this
    house called, when the statement is the answer to its own call."""
    socket_shard = INBOUND_SOCKET.pop(house_key, None)
    finished = False
    parsed = statement if isinstance(statement, fid.AddressStatement) else (
        fid.AddressStatement.parse(statement) if statement else None)
    moved = False

    def newer(kept_at: Any, kept_onion: Any) -> bool:
        # A house signs one statement per hidden address in one go, so the
        # statements of its addresses share an issue time: one that names
        # ANOTHER address at the same time, given as the ANSWER to a call on
        # an address it doesn't name, is the house moving this friend (its
        # listener answers with the address it wants the friend on; Testing,
        # cycle 160 item 9d). On the friend's own calls it is not: a call
        # begun just before a move finished still carries the old address's
        # statement, and taking it sent this house back to the old address
        # (retest 3, 9d's 13 s flap).
        return parsed.issued_at > int(kept_at) or (
            parsed.issued_at == int(kept_at) and parsed.onion_key != bytes(kept_onion)
            and dialled is not None and parsed.onion_key != dialled)

    async with _db() as s:
        row = (await s.execute(text(
            "SELECT id, statement_at, onion_key, session_key FROM friend_houses_friends "
            "WHERE house_key = :h AND state = 'active'"), {"h": house_key})).first()
        if row is None:
            return
        await s.execute(text(
            "UPDATE friend_houses_friends SET last_seen_at = now() WHERE id = :i"), {"i": row[0]})
        if socket_shard is not None:
            from domovoi.friend_houses import shard_move

            finished = await shard_move.finish(s, house_key, socket_shard)
        if parsed is not None and parsed.house_key == house_key and parsed.issued_at >= int(row[1]):
            # 1.6.0 (PQ-HYBRID 3, H2): the version only goes up, and the
            # ML-DSA commitment is sticky from first sight. That does not
            # wait for the address to be "newer": a house signs its v1 and
            # v2 statements with one issue time, so the v2 one arriving
            # after the v1 one has the same time and must still pin the
            # version and the commitment (R8M-HANDSHAKES-4). Only an
            # older statement is left alone; the address below needs
            # ``newer``.
            from domovoi.friend_houses import hybrid

            f = await hybrid.friend_pq(s, house_key)
            rule = hybrid.statement_rule(f, parsed) if f is not None else "take"
            if rule == "key_changed" and f is not None:
                await hybrid.key_changed(s, f)
            if rule != "take":
                log.warning("Friend Houses: a friend house's newer statement was refused (%s)", rule)
                parsed = None
            elif f is not None:
                await hybrid.took_statement(s, f, parsed)
        if (parsed is not None and parsed.house_key == house_key and newer(row[1], row[2])
                and await store.address_clash(s, house_key, parsed.onion_key, parsed.session_key)):
            log.warning("Friend Houses: a friend house named an address another friend uses; ignored")
            parsed = None
        if parsed is not None and parsed.house_key == house_key and newer(row[1], row[2]):
            moved = bytes(row[2]) != parsed.onion_key
            if bytes(row[3]) != parsed.session_key:
                log.warning("Friend Houses: a friend house changed its connection key (signed by its house key)")
            await s.execute(text(
                "UPDATE friend_houses_friends SET onion_key = :o, session_key = :k, statement = :st, "
                "statement_at = :at WHERE id = :i"),
                {"o": parsed.onion_key, "k": parsed.session_key, "st": parsed.to_bytes(),
                 "at": parsed.issued_at, "i": row[0]})
    if finished and not moved:
        _service().schedule_reconcile()  # the old address's key goes
    if moved:
        log.info("Friend Houses: a friend house moved to a new address; following it")
        _service().schedule_reconcile()  # Tor's key file names the onion


CAPS_CARRY_EVERY_SEC = 3600
_CAPS_CARRIED: dict[str, float] = {}


async def _caps_to_carry(friend_id: str) -> tuple[tuple[str, ...], bytes] | None:
    """This house's CAPS for a presence dial, or None: only for a friend
    with "Apps with this friend" on and ``peer_proto >= 2``, at most hourly
    (a house before 1.5.0 is never sent it here)."""
    from domovoi.friend_houses import plugin_mail, plugin_wire

    if time.monotonic() - _CAPS_CARRIED.get(friend_id, -1e9) < CAPS_CARRY_EVERY_SEC:
        return None
    try:
        async with _db() as s:
            friend = await plugin_mail.friend_row(s, friend_id=friend_id)
            if friend is None or not friend["apps_on"] or (friend["peer_proto"] or 0) < 2:
                return None
            slugs = tuple(await plugin_mail.caps_slugs(s, friend))
    except Exception:  # noqa: BLE001 — presence never fails on apps
        return None
    return slugs, plugin_wire.encode_caps(slugs)


async def _caps_for_nudge(friend_id: str) -> tuple[tuple[str, ...], bytes] | None:
    """This house's CAPS for a friend being moved to another address, or
    None. The friend answers a CAPS by calling this house back (its own
    inbound connection to the address it now has) when its own CAPS last
    went out more than 10 minutes ago (plugin_mail.on_caps), whether or not
    apps are on: that call arriving on the new address's socket finishes
    the move. Only for a friend known to speak plugin mail (``peer_proto``
    2+, 1.5.0 and later); an older one never answers, and the move's time
    bound (shard_move.MOVE_DROP_AFTER_SEC) ends it instead."""
    from domovoi.friend_houses import plugin_mail, plugin_wire

    try:
        async with _db() as s:
            friend = await plugin_mail.friend_row(s, friend_id=friend_id)
            if friend is None or (friend["peer_proto"] or 0) < 2:
                return None
            slugs = tuple(await plugin_mail.caps_slugs(s, friend))
    except Exception:  # noqa: BLE001 — the nudge is a courtesy
        return None
    return slugs, plugin_wire.encode_caps(slugs)


#: friend id -> when this house last nudged it to call back (monotonic).
NUDGED: dict[str, float] = {}


async def _caps_carried(friend_id: str, slugs: tuple[str, ...]) -> None:
    """The PING after the CAPS was answered: clear ``caps_needed`` when that
    is still what this house wants to say."""
    from domovoi.friend_houses import plugin_mail

    _CAPS_CARRIED[friend_id] = time.monotonic()
    try:
        async with _db() as s:
            friend = await plugin_mail.friend_row(s, friend_id=friend_id, lock=True)
            if friend is not None and tuple(await plugin_mail.caps_slugs(s, friend)) == slugs:
                await s.execute(text(
                    "UPDATE friend_houses_friends SET caps_needed = FALSE, caps_sent_at = now() "
                    "WHERE id = :i"), {"i": friend_id})
    except Exception:  # noqa: BLE001
        pass


def online(last_seen_at: datetime | None, *, now: float | None = None) -> bool:
    if last_seen_at is None:
        return False
    current = now if now is not None else time.time()
    return current - last_seen_at.timestamp() <= ONLINE_WITHIN_SEC


def view(last_seen_at: datetime | None) -> dict[str, Any]:
    return {"online": online(last_seen_at),
            "last_seen_at": last_seen_at.isoformat() if last_seen_at else None}


CHECK_AT_ONCE = 4
CHECK_ONE_EVERY_SEC = 10 * 60
_CHECKED_ONE: dict[str, float] = {}
# The per-friend rule above lives in memory only, and the route is open to the
# whole household, so the on-demand checks are also bounded house-wide
# (R8-FHSCALE-3): at most this many dialling at once, and this many in any
# minute, whatever the friends' own clocks say (a restart forgets those).
CHECK_ONE_AT_ONCE = 2
CHECK_ONE_PER_MINUTE = 6
_CHECK_ONE_RUNNING = {"n": 0}
_CHECK_ONE_TIMES: list[float] = []
# ...and no one caller (a device, told apart by its source address, which the
# web process forwards) may take the whole house-wide budget (R8-SHARDMOVE-6):
# each gets at most this many a minute and this many in flight, under the caps
# above.
CHECK_ONE_PER_CALLER_PER_MINUTE = 2
CHECK_ONE_PER_CALLER_AT_ONCE = 1
_CALLER_TIMES: dict[str, list[float]] = {}
_CALLER_RUNNING: dict[str, int] = {}


async def _dial(f, keys, hello, stale: bool) -> bool:
    """One friend's presence dial: connect, an optional CAPS, a ping, close.
    True when the friend answered. Each call uses its own sessions."""
    from domovoi.friend_houses import connect as fc
    from domovoi.friend_houses import session as fs

    try:
        sess = await fc.open_session(_service().socks_path(), onion=fid.onion_address(f.onion_key),
                                     keys=keys, me=hello, friend=fs.Friend(f.house_key, f.session_key))
    except (fc.Unreachable, fs.SessionRefused):
        return False
    caps = await _caps_to_carry(f.id)
    if caps is None and f.moving_from is not None:
        # A friend being moved to another address: this call carries the new
        # address's statement; our CAPS in the same session makes it call
        # back on that address (see _caps_for_nudge).
        caps = await _caps_for_nudge(f.id)
        if caps is not None:
            NUDGED[f.id] = time.monotonic()
    try:
        if caps is not None:
            # A carrier of this house's CAPS (§6.8): only to a friend
            # with apps on that speaks plugin mail, at most hourly.
            await sess.send(fs.Kind.CAPS, caps[1])
        await sess.ping(timeout=45)
    except (fs.SessionRefused, ConnectionError, OSError):
        fc.fresh_route(fid.onion_address(f.onion_key))  # the next try: a new circuit
        return False
    finally:
        await sess.close()
    if caps is not None:
        await _caps_carried(f.id, caps[0])
    await saw(f.house_key, sess.peer.statement, dialled=getattr(sess, "dialled_onion", None))
    async with _db() as s:  # it now has this house's address on the shard it was called on
        await store.announced(s, f.house_key, f.tell_shard, clear=stale)
    from domovoi.friend_houses import messages

    if f.house_key in messages._FAILS:  # a friend that just answered gets its queue now
        _service().spawn(messages._flush_now(f.house_key), "friend-houses-flush")
    return True


async def check_all() -> int:
    """Ping every close friend not heard from in :data:`CHECK_EVERY_SEC`,
    and tell any friend still waiting for this house's new address (close
    or not). Other friends are never polled. Up to :data:`CHECK_AT_ONCE`
    at a time. Returns how many answered."""
    keys = fid.load()
    if keys is None:
        return 0
    cutoff = datetime.fromtimestamp(time.time() - CHECK_EVERY_SEC + 30, tz=timezone.utc)
    async with _db() as s:
        friends = await store.active_friends(s)
        stale = {bytes(r[0]): bool(r[1]) for r in await s.execute(text(
            "SELECT house_key, announce_needed FROM friend_houses_friends WHERE state = 'active' "
            "AND (close OR announce_needed) "
            "AND (last_seen_at IS NULL OR last_seen_at < :c OR announce_needed)"), {"c": cutoff})}
    gate = asyncio.Semaphore(CHECK_AT_ONCE)

    async def one(f) -> bool:
        async with gate:
            # Each friend is called with this house's address on the shard it
            # is on (FRIEND-SHARDS): never another shard's statement.
            hello = await _service().hello_for(f)
            if hello is None:
                return False
            return await _dial(f, keys, hello, stale[f.house_key])

    results = await asyncio.gather(*(one(f) for f in friends if f.house_key in stale),
                                   return_exceptions=True)
    return sum(1 for r in results if r is True)


async def check_one(friend_id: str, caller: str | None = None) -> dict[str, Any] | None:
    """An on-demand check of one friend (opening their card): the same
    connect and ping as one step of :func:`check_all`, at most once per
    friend per :data:`CHECK_ONE_EVERY_SEC`; inside that, nothing is dialled
    and the current view is returned. ``{"online", "last_seen_at",
    "checked"}``, or None for no such active friend. ``caller`` (the
    device's source address) bounds one caller to its own share of the
    house-wide budget; over it the current view comes back, unchecked."""
    async with _db() as s:
        f = await store.friend(s, friend_id)
        if f is None or f.state != "active":
            return None
        announce = bool((await s.execute(text(
            "SELECT announce_needed FROM friend_houses_friends WHERE id = :i"), {"i": friend_id})).scalar())
    now = time.monotonic()
    if now - _CHECKED_ONE.get(friend_id, -1e9) < CHECK_ONE_EVERY_SEC:
        return {**view(f.last_seen_at), "checked": False}
    keys = fid.load()
    hello = await _service().hello_for(f)
    if keys is None or hello is None:
        return {**view(f.last_seen_at), "checked": False}
    _CHECK_ONE_TIMES[:] = [t for t in _CHECK_ONE_TIMES if now - t < 60]
    if _CHECK_ONE_RUNNING["n"] >= CHECK_ONE_AT_ONCE or len(_CHECK_ONE_TIMES) >= CHECK_ONE_PER_MINUTE:
        return {**view(f.last_seen_at), "checked": False}  # busy: the current view, nothing dialled
    if caller is not None:
        for c in [c for c, ts in _CALLER_TIMES.items() if not any(now - t < 60 for t in ts)]:
            del _CALLER_TIMES[c]
        mine = [t for t in _CALLER_TIMES.get(caller, []) if now - t < 60]
        if (len(mine) >= CHECK_ONE_PER_CALLER_PER_MINUTE
                or _CALLER_RUNNING.get(caller, 0) >= CHECK_ONE_PER_CALLER_AT_ONCE):
            return {**view(f.last_seen_at), "checked": False}  # this caller's share is used
        _CALLER_TIMES[caller] = [*mine, now]
        _CALLER_RUNNING[caller] = _CALLER_RUNNING.get(caller, 0) + 1
    _CHECKED_ONE[friend_id] = now
    _CHECK_ONE_TIMES.append(now)
    _CHECK_ONE_RUNNING["n"] += 1
    try:
        await _dial(f, keys, hello, announce)
    except Exception:  # noqa: BLE001 — a check never fails the card
        log.debug("Friend Houses: the on-demand check failed", exc_info=True)
    finally:
        _CHECK_ONE_RUNNING["n"] -= 1
        if caller is not None:
            left = _CALLER_RUNNING.get(caller, 1) - 1
            if left > 0:
                _CALLER_RUNNING[caller] = left
            else:
                _CALLER_RUNNING.pop(caller, None)
    async with _db() as s:
        f = await store.friend(s, friend_id)
    return {**view(f.last_seen_at if f else None), "checked": True}
