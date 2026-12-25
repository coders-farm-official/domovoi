"""Blocking a friend house: end it for good, and move to a new address.

Friend Houses ("serverless messaging and friend system between households").
**Remove** (friending.unfriend) already stops a house reaching this one: the
listener refuses it from its next connection and Tor's key for it goes at
the next reload. **Block** goes further:

1. **Keep or save first.** The conversation stays (marked "no longer a
   friend") unless the admin chooses to delete it; the dashboard offers a
   saved copy with the signed proof beforehand (finding 31).
2. **Refused for good.** The house goes on a blocked list. A friend request
   (from a new friend file) or an accept from it is dropped without a word,
   and this house won't send it one, until an admin unblocks it.
3. **A new address.** The onion the blocked house used is deleted and Tor
   makes a new one (a house with several hidden addresses, FRIEND-SHARDS,
   moves only that one: the friends on the others keep theirs).
   The blocked house is left with an address that no longer exists, so it
   can't even knock (and can't keep narrowing down this house's Tor guard,
   finding 25). The remaining friends learn the new address from the signed
   statement this house sends them on its next connection: at once with an
   "I'm back" to each, and on every retry pass until each is reached
   (presence.check_all). A friend that is offline meanwhile can't reach this
   house until then; this house reaches it, not the other way round.

Moving costs everyone a few minutes: Tor restarts and publishes the new
address (spike S1), so messages either way wait in the outboxes meanwhile.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from sqlalchemy import text

from domovoi.friend_houses import identity as fid

log = logging.getLogger(__name__)


ADDRESS_MOVED_WORDS = ("This house moved to a new address, so they can't answer this request any more. "
                       "Take it back and ask them for a new friend file.")


class BlockError(Exception):
    """Something a person can fix; the message says how."""


def _db():
    from domovoi.db.session import session_scope

    return session_scope()


def _service():
    from domovoi.friend_houses import service

    return service


async def blocked_in(s: Any, house_key: bytes) -> bool:
    """:func:`is_blocked` inside the caller's transaction."""
    return bool((await s.execute(text(
        "SELECT 1 FROM friend_houses_blocked WHERE house_key = :h"), {"h": house_key})).first())


async def is_blocked(house_key: bytes) -> bool:
    async with _db() as s:
        return await blocked_in(s, house_key)


#: How soon a cleanup that couldn't run is tried again.
FINISH_AGAIN_SEC = (5.0, 15.0, 60.0, 300.0, 900.0)


async def block(friend_id: str, *, keep_messages: bool = True, new_address: bool = True,
                house: bytes | None = None) -> dict[str, Any]:
    """Block a friend house. It can never be refused: ``house`` (its key, as
    the friends list gives it) is blocked whether or not its row is still
    there (removed or replaced a moment ago), and blocking it again is the
    same block. The block is recorded
    first, in a transaction of its own that waits for no writer, and the house
    is refused from that moment. The cleanup (shares, mail, its row, the new
    address) follows, and is tried again until it is done."""
    from domovoi.friend_houses import direct_service, plugin_mail, share_transfer, store

    async def cut_off() -> tuple[list[str], list[bytes]]:
        async with _db() as s:
            row = (await s.execute(text(
                "SELECT house_key, local_name FROM friend_houses_friends WHERE id = :i FOR NO KEY UPDATE"),
                {"i": friend_id})).first()
            key = bytes(row[0]) if row is not None else house
            if key is None or len(key) != 32:
                raise BlockError("No such friend house.")
            # The state row (after the friend row): an accept being taken for
            # this house finishes first and is cut off with the rest, or waits
            # and finds the block.
            await store.lock_places(s)
            await s.execute(text(
                "INSERT INTO friend_houses_blocked (house_key, name, keep_messages, new_address) "
                "VALUES (:h, :n, :k, :a) ON CONFLICT (house_key) DO UPDATE SET "
                "keep_messages = EXCLUDED.keep_messages, new_address = EXCLUDED.new_address"),
                {"h": key, "n": row[1] if row is not None else "A friend house",
                 "k": keep_messages, "a": new_address})
            # A statement of its own, so a row a replacing accept just made
            # for the same house is cut off too.
            ids = [r[0] for r in await s.execute(text(
                "UPDATE friend_houses_friends SET state = 'blocked' WHERE house_key = :h RETURNING id"),
                {"h": key})]
            await s.execute(text("DELETE FROM friend_houses_requests WHERE house_key = :h"), {"h": key})
            # A removal notice still queued for it goes: blocking says nothing.
            await s.execute(text("DELETE FROM friend_houses_goodbyes WHERE house_key = :h"), {"h": key})
            sids = [bytes(r[0]) for r in await s.execute(text(
                "SELECT sh.id FROM friend_shares sh JOIN friend_houses_friends f ON f.id = sh.friend_id "
                "WHERE f.house_key = :h"), {"h": key})]
            return ids, sids

    ids, moving = await plugin_mail.retry_transient(cut_off)
    log.warning("Friend Houses: a friend house was blocked%s",
                "; moving this house to a new address" if new_address else "")
    for sid in moving:  # nothing more goes to it or comes from it
        share_transfer.stop(sid)
    for gone in {friend_id, *ids}:
        direct_service.forget_friend(gone)  # an unblock and re-friend starts clean
    await _service().apply_soon()  # the listener refuses it from its next frame
    out: dict[str, Any] = {"blocked": True, "new_address": False, "messages_deleted": 0}
    if not ids and not keep_messages and house is not None:  # its row had already gone
        from domovoi.friend_houses import messages

        out["messages_deleted"] = await messages.delete_conversation(house)
    for each in ids:
        done = await _finish(each, keep_messages=keep_messages, new_address=new_address)
        if done is None:
            out["finishing"] = True
            _service().spawn(_finish_later(), "friend-houses-finish-blocks")
        else:
            out["new_address"] = out["new_address"] or done["new_address"]
            out["messages_deleted"] += done["messages_deleted"]
    return out


async def unfinished() -> bool:
    async with _db() as s:
        return (await s.execute(text(
            "SELECT 1 FROM friend_houses_friends WHERE state = 'blocked' "
            "UNION ALL SELECT 1 FROM friend_houses_blocked WHERE move_from IS NOT NULL LIMIT 1"))).first() is not None


async def _move(house_key: bytes) -> bool:
    """Hand over the new address a block asked for. ``move_from`` holds, per
    address still to move, the onion it had; it stays until Tor runs that
    address with another one, however many tries and restarts that takes. A
    friend blocked mid-move knew two addresses: both get new onions."""
    async with _db() as s:
        row = (await s.execute(text(
            "SELECT move_from FROM friend_houses_blocked WHERE house_key = :h"), {"h": house_key})).first()
    if row is None or row[0] is None:
        return False
    stored = json.loads(row[0]) if isinstance(row[0], str) else row[0]
    waiting: dict[int, str | None] = {int(n): old for n, old in stored.items()}

    def running() -> dict[int, str]:
        return {n: key.hex() for n, key in _service().shard_onions().items()}

    async def keep() -> None:
        async with _db() as s:
            await s.execute(text(
                "UPDATE friend_houses_blocked SET move_from = CAST(:m AS jsonb) WHERE house_key = :h"),
                {"m": json.dumps(waiting) if waiting else None, "h": house_key})

    def drop_moved() -> None:
        now = running()
        for n, old in list(waiting.items()):
            if old is not None and now.get(n) not in (None, old):
                del waiting[n]

    drop_moved()
    now = running()
    ask = sorted(n for n in waiting if n in now)
    if ask and _service().tor_wanted():
        for n in ask:
            waiting[n] = waiting[n] or now[n]
        await keep()  # before: a restart must still know what it replaces
        await _service().move_to_new_address(*ask)
        drop_moved()
    await keep()
    return not waiting


async def finish_blocks() -> None:
    """The cleanup of blocks not yet finished, with what the admin chose
    (kept and moved when an unblock has taken the choice with it)."""
    async with _db() as s:
        rows = (await s.execute(text(
            "SELECT f.id, COALESCE(b.keep_messages, TRUE), COALESCE(b.new_address, TRUE) "
            "FROM friend_houses_friends f LEFT JOIN friend_houses_blocked b ON b.house_key = f.house_key "
            "WHERE f.state = 'blocked'"))).all()
    for friend_id, keep_messages, new_address in rows:
        await _finish(friend_id, keep_messages=bool(keep_messages), new_address=bool(new_address))
    async with _db() as s:
        waiting = [bytes(r[0]) for r in await s.execute(text(
            "SELECT house_key FROM friend_houses_blocked WHERE move_from IS NOT NULL"))]
    for house in waiting:
        await _move(house)


async def _finish_later() -> None:
    for wait in FINISH_AGAIN_SEC:
        await asyncio.sleep(wait)
        await finish_blocks()
        if not await unfinished():
            return


async def _finish(friend_id: str, *, keep_messages: bool, new_address: bool) -> dict[str, Any] | None:
    """Remove what hangs on a blocked house; None when it couldn't be done
    now (the house is blocked either way)."""
    from domovoi.friend_houses import messages, plugin_mail, shares, store

    async def remove() -> tuple[Any, list[tuple[str, str]], list[bytes]]:
        async with _db() as s:
            await store.close_gate(s)  # the lock order (store.py)
            # plugin_mail's lock order: the friend rows first, in id order (the
            # one deleted FOR UPDATE, the others this marks FOR NO KEY UPDATE),
            # before any pair or mail row.
            if new_address:
                await plugin_mail.lock_friends(s, "state = 'active' AND id < :i", {"i": friend_id})
            await plugin_mail.lock_friend_for_delete(s, friend_id)
            if new_address:
                await plugin_mail.lock_friends(s, "state = 'active' AND id > :i", {"i": friend_id})
            await plugin_mail.lock_friend_to_remove(s, friend_id)
            friend = await store.friend(s, friend_id)
            if friend is None:
                return None, [], []
            # Apps with friends (§6.9): the closure in this transaction; the
            # friend row's delete cascades to its pairs, mail and sender.
            pairs = await plugin_mail.close_pairs(s, friend_id=friend_id)
            # Shares stop with the friendship; a blocked house isn't told.
            ended = await shares.end_for_removal(s, friend_id)
            await store.delete_friend(s, friend_id)
            if new_address:
                # The address it is on first, then the one it was being moved off.
                moved_from = list(dict.fromkeys(
                    [friend.shard, *([] if friend.moving_from is None else [friend.moving_from])]))
                # Kept until the move has been handed over (:func:`_move`).
                onions = _service().shard_onions()
                await s.execute(text(
                    "UPDATE friend_houses_blocked SET move_from = CAST(:m AS jsonb) WHERE house_key = :h"),
                    {"m": json.dumps({n: onions[n].hex() if n in onions else None for n in moved_from}),
                     "h": friend.house_key})
                # Only the friends on the blocked house's address learn a new one.
                await s.execute(text(
                    "UPDATE friend_houses_friends SET announce_needed = TRUE "
                    "WHERE state = 'active' AND (shard = ANY(:sh) OR moving_from = ANY(:sh))"),
                    {"sh": moved_from})
                # A house this one asked, on that address, can't answer there.
                await s.execute(text(
                    "UPDATE friend_houses_requests SET last_error = :e "
                    "WHERE direction = 'out' AND state = 'sent' AND shard = ANY(:sh)"),
                    {"sh": moved_from, "e": ADDRESS_MOVED_WORDS})
        return friend, pairs, ended

    try:
        friend, pairs, ended = await plugin_mail.retry_transient(remove)
    except Exception as e:  # noqa: BLE001 — busy or a fault: the pass tries again
        log.warning("Friend Houses: a block's cleanup isn't done yet (%s); it is tried again",
                    type(e).__name__)
        return None
    if friend is None:
        return {"new_address": False, "messages_deleted": 0}
    shares.clear_ended(ended)
    await plugin_mail.after_close(pairs)
    messages.forget_house(friend.house_key)
    deleted = 0 if keep_messages else await messages.delete_conversation(friend.house_key)
    moved = await _move(friend.house_key) if new_address else False
    if not moved:
        await _service().reconcile()
    return {"new_address": moved, "messages_deleted": deleted}


async def unblock(house_hex: str) -> bool:
    try:
        house = bytes.fromhex(house_hex)
    except ValueError:
        return False
    async with _db() as s:
        res = await s.execute(text("DELETE FROM friend_houses_blocked WHERE house_key = :h"),
                              {"h": house})
    return bool(res.rowcount)


async def blocked() -> list[dict[str, Any]]:
    async with _db() as s:
        rows = await s.execute(text(
            "SELECT house_key, name, blocked_at FROM friend_houses_blocked ORDER BY blocked_at"))
        return [{"house": bytes(r[0]).hex(), "name": r[1], "fingerprint": fid.fingerprint(bytes(r[0])),
                 "blocked_at": r[2].isoformat()} for r in rows]
