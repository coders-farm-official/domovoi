"""Friend Houses rows in Postgres (V066, V067).

Friend Houses ("serverless messaging and friend system between households").
SQL through ``text()`` with bound parameters only. The house's private keys
and the invite secrets are never here (domovoi/friend_houses/identity.py).

LOCK ORDER (every Friend Houses transaction; take in this order, skip levels,
never go back up):

0. **The gate** (an advisory lock). A transaction that REMOVES a friend (a
   removal, the other house's notice, a block, a replacing accept) takes it
   exclusively, first (:func:`close_gate`). Messages, shared lists, shared
   albums and photo or file shares write rows that hang off a friend in their
   own order, so each of their transactions holds it shared
   (:func:`gated_session`). The two never overlap, so those writers can't
   deadlock with a removal. A removal only TRIES the gate, again and again,
   so it never queues ahead of a writer and a nested session can't hang.
1. **Friend rows** (several at once in ``id`` order).
2. **Plugin pair rows**, 3. the **plugin sender row** (plugin_mail.py).
4. **The state row** (``friend_houses_state``; :func:`lock_places`).
5. Request and invite rows; spaces, shares, mail and other child rows.
6. The **household_settings row** (:func:`lock_settings`).
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Callable

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from domovoi.friend_houses import limits

log = logging.getLogger("domovoi.friend_houses")


#: The gate's advisory lock (level 0 of the lock order above).
GATE_KEY = 0x646D76_6668
#: How long a removal tries for the gate, and waits for any row, before it
#: gives up with nothing changed.
GATE_TRIES, GATE_PAUSE_SEC = 300, 0.05


class GateBusy(Exception):
    """A removal couldn't get the gate: nothing was changed."""


@asynccontextmanager
async def gated_session() -> AsyncIterator[AsyncSession]:
    """``session_scope`` for a writer of rows that hang off a friend: the gate
    is held shared until the transaction ends."""
    from domovoi.db.session import session_scope

    async with session_scope() as s:
        await s.execute(text("SELECT pg_advisory_xact_lock_shared(:k)"), {"k": GATE_KEY})
        yield s


async def close_gate(s: AsyncSession) -> None:
    """The gate, exclusively: the first statement of a transaction that
    removes a friend."""
    await s.execute(text("SET LOCAL lock_timeout = '10s'"))
    for _ in range(GATE_TRIES):
        if (await s.execute(text("SELECT pg_try_advisory_xact_lock(:k)"), {"k": GATE_KEY})).scalar():
            return
        await asyncio.sleep(GATE_PAUSE_SEC)
    raise GateBusy("Domovoi is busy with friend houses right now.")


def _b(v: Any) -> bytes | None:
    return bytes(v) if v is not None else None


@dataclass(frozen=True)
class FriendRow:
    id: str
    house_key: bytes
    session_key: bytes
    onion_key: bytes
    reach_public: bytes
    reach_private: bytes | None
    local_name: str
    state: str
    code: str | None = None
    verified_at: datetime | None = None
    added_at: datetime | None = None
    alert: str = "inbox"
    last_seen_at: datetime | None = None
    close: bool = False
    # Which of this house's hidden addresses the friend uses (FRIEND-SHARDS).
    shard: int = 0
    # The address the friend is leaving while it is being moved (V123).
    moving_from: int | None = None
    # "Ready" (move_ready_at, V123): the reload that included the friend's key
    # on ``shard`` was delivered MOVE_SETTLE_SEC ago. A time, not a check: the
    # house does not know that Tor serves the key.
    move_ready: bool = False
    # This house has delivered the new address to the friend (move_acked_at, V123).
    move_told: bool = False
    # When the move became ready (move_ready_at): the test-only tell delay counts from it.
    move_ready_at: datetime | None = None

    @property
    def tell_shard(self) -> int:
        """The shard whose statement THIS house's own calls to the friend
        carry: ``address_shard``, and until the test-only tell delay
        (limits.MOVE_TELL_DELAY_SEC) has passed since the move became ready,
        still the old one. The listener's answer (``address_shard``) is never
        held, so a call the friend makes on the old address meanwhile is
        answered with the new statement."""
        if self.moving_from is not None and tell_held(self.move_ready_at):
            return self.moving_from
        return self.address_shard

    @property
    def address_shard(self) -> int:
        """The shard whose statement this house gives the friend now: its
        own, except while it is being moved and Tor hasn't loaded its key on
        the new one yet (then still the old: a friend that took the new
        address before it works could not reach this house)."""
        if self.moving_from is not None and not self.move_ready:
            return self.moving_from
        return self.shard

    @property
    def known_shard(self) -> int:
        """The address the friend itself knows: the one it is leaving while
        it has not been told the new one (``move_acked_at`` empty), else its
        own. A notice for it goes there (R8-SHARDMOVE-5)."""
        if self.moving_from is not None and not self.move_told:
            return self.moving_from
        return self.shard


def tell_held(ready_at: datetime | None) -> bool:
    """Whether a move that became ready at ``ready_at`` is still inside the
    test-only tell delay (never, unless that is set)."""
    delay = limits.MOVE_TELL_DELAY_SEC
    if delay <= 0 or ready_at is None:
        return False
    if ready_at.tzinfo is None:
        ready_at = ready_at.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - ready_at).total_seconds() < delay


_FRIEND_COLS = ("id, house_key, session_key, onion_key, reach_public, reach_private, "
                "local_name, state, code, verified_at, added_at, alert, last_seen_at, close, shard, moving_from, "
                "move_ready_at IS NOT NULL, move_acked_at IS NOT NULL, move_ready_at")


def _friend(r: Any) -> FriendRow:
    return FriendRow(str(r[0]), bytes(r[1]), bytes(r[2]), bytes(r[3]), bytes(r[4]), _b(r[5]),
                     str(r[6]), str(r[7]), r[8], r[9], r[10], str(r[11]), r[12], bool(r[13]), int(r[14]),
                     None if r[15] is None else int(r[15]), bool(r[16]), bool(r[17]), r[18])


async def active_friends(s: AsyncSession) -> list[FriendRow]:
    rows = await s.execute(text(
        f"SELECT {_FRIEND_COLS} FROM friend_houses_friends WHERE state = 'active' ORDER BY id"))
    return [_friend(r) for r in rows]


async def friend_count(s: AsyncSession, *, except_house: bytes | None = None,
                       invites: bool = True) -> int:
    """Friends this house has or has committed to: active friends, plus the
    requests it sent that wait for an answer, plus the friend files it handed
    out that are unused, not cancelled and not expired. A request that came
    in is not counted until it is accepted. ``except_house``: not counting
    this house's own outgoing request (accepting its incoming one replaces it).
    ``invites=False`` leaves the open friend files out: each is already a
    place held for the house that will use it."""
    row = (await s.execute(text(
        "SELECT (SELECT count(*) FROM friend_houses_friends WHERE state = 'active') "
        "+ (SELECT count(*) FROM friend_houses_requests WHERE direction = 'out' "
        "AND state IN ('unsent', 'sent') AND expires_at > now() "
        "AND (CAST(:h AS bytea) IS NULL OR house_key <> CAST(:h AS bytea))) "
        f"+ (SELECT count(*) FROM friend_houses_invites WHERE {_OPEN} AND :inv)"),
        {"h": except_house, "inv": invites})).first()
    return int(row[0])


async def lock_places(s: AsyncSession) -> None:
    """The lock every count-then-add takes FIRST (held to the end of the
    transaction): without it two adds at one below the limit both count, and
    both succeed. :func:`assign_shard` takes the same one."""
    await s.execute(text("SELECT 1 FROM friend_houses_state WHERE id = 1 FOR NO KEY UPDATE"))


async def is_full(s: AsyncSession, *, except_house: bytes | None = None, invites: bool = True) -> bool:
    return await friend_count(s, except_house=except_house, invites=invites) >= await friend_max(s)


async def friend_max(s: AsyncSession) -> int:
    """The most friends this household takes on: what an admin chose, else
    :data:`limits.DEFAULT_MAX_FRIENDS`. This is the total; each address still
    holds at most :data:`limits.SHARD_SIZE` (:func:`assign_shard`)."""
    value = (await household_settings(s)).get("max_friends")
    if type(value) is not int:
        return limits.DEFAULT_MAX_FRIENDS
    return min(limits.HARD_MAX_FRIENDS, max(limits.CLOSE_MAX, value))


# ─── shards: which hidden address a friend is on (V120) ───────────────────


async def shard_counts(s: AsyncSession, *, except_request: str | None = None) -> dict[int, int]:
    """Places taken on each hidden address: its active friends, the friend
    files that reserve it (unused, not cancelled, not expired), the requests
    this house sent (they hold a key on it) and the requests that arrived
    and wait for an answer (their friend file reserved it). ``except_request``
    leaves one request out (the one being turned into a friend)."""
    rows = await s.execute(text(
        "SELECT shard, count(*) FROM ("
        "SELECT shard FROM friend_houses_friends WHERE state = 'active' "
        f"UNION ALL SELECT shard FROM friend_houses_invites WHERE {_OPEN} "
        "UNION ALL SELECT shard FROM friend_houses_requests WHERE expires_at > now() "
        "AND id <> COALESCE(CAST(:skip AS text), '') AND ((direction = 'out' AND state IN ('unsent', 'sent')) "
        "OR (direction = 'in' AND state = 'waiting'))"
        ") t GROUP BY shard"), {"skip": except_request})
    return {int(r[0]): int(r[1]) for r in rows}


async def assign_shard(s: AsyncSession, *, preferred: int | None = None,
                       except_request: str | None = None) -> int:
    """The shard a new friend (or friend file, or request) goes to: the
    ``preferred`` one while it has room, else the lowest with room. A new
    shard is made only when every existing one is full. Takes the state
    row's lock first, so two being made at once can't both take the last
    place (the caller's transaction then writes the row)."""
    await lock_places(s)
    counts = await shard_counts(s, except_request=except_request)
    size = limits.SHARD_SIZE
    if preferred is not None and counts.get(preferred, 0) < size:
        return preferred
    n = 0
    while counts.get(n, 0) >= size:
        n += 1
    if n >= limits.ADDRESSES_MAX:
        # Only reachable with tens of thousands of places held: refused here,
        # not by an address Tor's folders can't name.
        from domovoi.friend_houses.friending import NoAddressLeft

        raise NoAddressLeft()
    return n


async def shard_summary(s: AsyncSession) -> dict[int, int]:
    """Active friends on each shard, for the admin's detail."""
    rows = await s.execute(text(
        "SELECT shard, count(*) FROM friend_houses_friends WHERE state = 'active' GROUP BY shard"))
    return {int(r[0]): int(r[1]) for r in rows}


async def shard_moving(s: AsyncSession) -> dict[int, int]:
    """Friends being moved off each shard (V123): ``{old shard: count}``."""
    rows = await s.execute(text(
        "SELECT moving_from, count(*) FROM friend_houses_friends "
        "WHERE state = 'active' AND moving_from IS NOT NULL GROUP BY moving_from"))
    return {int(r[0]): int(r[1]) for r in rows}


async def announced(s: AsyncSession, house_key: bytes, shard: int, *, clear: bool = True) -> None:
    """This house just delivered its address on ``shard`` to the friend
    (a call that carried that shard's statement worked): the friend no
    longer waits for it (``clear``), and a friend being moved to ``shard``
    is noted as told (``move_acked_at``, the clock of the move's bound).
    Only while the friend is still on ``shard``: a call started before a
    move began carried the old statement and proves nothing about the new."""
    if clear:
        await s.execute(text(
            "UPDATE friend_houses_friends SET announce_needed = FALSE "
            "WHERE house_key = :h AND shard = :sh"), {"h": house_key, "sh": int(shard)})
    await s.execute(text(
        "UPDATE friend_houses_friends SET move_acked_at = COALESCE(move_acked_at, now()) "
        "WHERE house_key = :h AND shard = :sh AND moving_from IS NOT NULL AND move_ready_at IS NOT NULL"),
        {"h": house_key, "sh": int(shard)})


async def close_note(s: AsyncSession) -> bool:
    row = (await s.execute(text("SELECT close_note FROM friend_houses_state WHERE id = 1"))).first()
    return bool(row[0]) if row else False


async def clear_close_note(s: AsyncSession) -> None:
    await s.execute(text("UPDATE friend_houses_state SET close_note = FALSE WHERE id = 1"))


async def set_close(s: AsyncSession, friend_id: str, close: bool) -> str:
    """Make a friend close or not. Returns "ok", "unknown" (no such active
    friend) or "full" (a 9th close friend). Any change clears the note."""
    # The friend row, then the state row: the order a plugin mail send takes
    # them in (plugin_mail's lock order), so the two can't deadlock.
    row = (await s.execute(text(
        "SELECT close FROM friend_houses_friends WHERE id = :i AND state = 'active' FOR NO KEY UPDATE"),
        {"i": friend_id})).first()
    await lock_places(s)
    if row is None:
        return "unknown"
    if close and not row[0]:
        n = (await s.execute(text(
            "SELECT count(*) FROM friend_houses_friends WHERE state = 'active' AND close"))).scalar()
        if int(n) >= limits.CLOSE_MAX:
            return "full"
    await s.execute(text("UPDATE friend_houses_friends SET close = :c WHERE id = :i"),
                    {"c": close, "i": friend_id})
    await clear_close_note(s)
    return "ok"


async def friend(s: AsyncSession, friend_id: str) -> FriendRow | None:
    row = (await s.execute(text(f"SELECT {_FRIEND_COLS} FROM friend_houses_friends WHERE id = :i"),
                           {"i": friend_id})).first()
    return _friend(row) if row else None


async def friend_by_house(s: AsyncSession, house_key: bytes) -> FriendRow | None:
    row = (await s.execute(
        text(f"SELECT {_FRIEND_COLS} FROM friend_houses_friends WHERE house_key = :h"),
        {"h": house_key})).first()
    return _friend(row) if row else None


async def insert_friend(s: AsyncSession, *, id: str, house_key: bytes, session_key: bytes,
                        onion_key: bytes, statement: bytes, statement_at: int,
                        reach_public: bytes, reach_private: bytes | None, local_name: str,
                        code: str | None, added_by: str | None, pinned: bool = False,
                        shard: int = 0) -> None:
    """A new friend. Its hybrid columns (V103) come from ``statement``: a
    v2 statement pins its ML-DSA commitment from first sight and, when it
    says DFH2, the friend; ``pinned`` also pins it (a DFP3 friending).
    ``shard``: the hidden address of this house the friend uses (V120)."""
    from domovoi.friend_houses import hybrid
    from domovoi.friend_houses import identity as fid

    pq = hybrid.new_friend_columns(fid.AddressStatement.parse(statement))
    await s.execute(
        text(
            "INSERT INTO friend_houses_friends (id, house_key, session_key, onion_key, statement, "
            "statement_at, reach_public, reach_private, local_name, state, code, added_by, "
            "statement_version, pq_commit, pq_since, caps_needed, shard) "
            "VALUES (:i, :h, :s, :o, :st, :sa, :rp, :rv, :n, 'active', :c, :by, :sv, :pc, "
            "CASE WHEN :pin THEN now() ELSE NULL END, TRUE, :sh)"
        ),
        {"i": id, "h": house_key, "s": session_key, "o": onion_key, "st": statement,
         "sa": statement_at, "rp": reach_public, "rv": reach_private, "n": local_name,
         "c": code, "by": added_by, "sv": pq["statement_version"], "pc": pq["pq_commit"],
         "pin": bool(pq["pinned"] or pinned), "sh": int(shard)},
    )
    # A new friendship with a house drops any removal notice still queued
    # for it (r20: a resent notice ended the new friendship).
    await s.execute(text("DELETE FROM friend_houses_goodbyes WHERE house_key = :h"), {"h": house_key})
    await forget_withdrawn(s, house_key)
    # A new friend is close while the house has a close slot free. The same
    # lock as set_close, so two friends added at once can't both take the
    # last slot.
    await s.execute(text("SELECT 1 FROM friend_houses_state WHERE id = 1 FOR NO KEY UPDATE"))
    await s.execute(text(
        "UPDATE friend_houses_friends SET close = TRUE WHERE id = :i AND "
        "(SELECT count(*) FROM friend_houses_friends WHERE state = 'active' AND close) < :m"),
        {"i": id, "m": limits.CLOSE_MAX})


async def delete_friend(s: AsyncSession, friend_id: str) -> bool:
    """Remove a friend (unfriend or block). What was still waiting to go to
    that house never goes, even if it is friended again later: queued
    messages are marked not delivered, queued share envelopes are dropped,
    lists shared with it stop being
    shared (both copies stay as ordinary lists), and a list it offered that
    was not accepted is dropped."""
    row = (await s.execute(text(
        "DELETE FROM friend_houses_friends WHERE id = :i RETURNING house_key"),
        {"i": friend_id})).first()
    if row is None:
        return False
    house = bytes(row[0])
    await s.execute(text(
        "UPDATE friend_houses_messages SET state = 'failed', "
        "last_error = 'Not delivered: the house was removed' "
        "WHERE house_key = :h AND direction = 'out' AND state = 'queued'"), {"h": house})
    await s.execute(text(
        "DELETE FROM friend_houses_space_ops o USING friend_houses_spaces sp "
        "WHERE sp.id = o.space_id AND sp.house_key = :h AND o.direction = 'out' "
        "AND o.state = 'queued'"), {"h": house})
    # Queued share offers and replies for it never go either (R8-FHCORE-3).
    await s.execute(text(
        "DELETE FROM friend_share_envelopes WHERE house_key = :h AND state = 'queued'"), {"h": house})
    await s.execute(text(
        "UPDATE friend_houses_spaces SET state = 'left', local_list_id = NULL "
        "WHERE house_key = :h AND state = 'active'"), {"h": house})
    # What its albums left here goes too: the applied changes kept for
    # spotting repeats, and the "removed" markers for photos that never
    # came (the spaces are left now and refuse any further batch).
    await s.execute(text(
        "DELETE FROM friend_houses_space_ops o USING friend_houses_spaces sp "
        "WHERE sp.id = o.space_id AND sp.house_key = :h AND sp.kind = 'album' AND o.direction = 'in'"),
        {"h": house})
    await s.execute(text(
        "DELETE FROM friend_shared_photos WHERE direction = 'in' AND house_key = :h AND state = 'removed' "
        "AND item_id IS NULL"), {"h": house})
    # An album space of its that nobody here followed (left, no local album)
    # leaves nothing behind either (R8M-FRIEND-7).
    await s.execute(text(
        "DELETE FROM friend_houses_spaces WHERE house_key = :h AND kind = 'album' AND state = 'left' "
        "AND local_album_id IS NULL"), {"h": house})
    # A list it offered and nobody accepted yet goes with it.
    await s.execute(text(
        "DELETE FROM friend_houses_spaces WHERE house_key = :h AND state = 'invited'"),
        {"h": house})
    return True


async def mark_verified(s: AsyncSession, friend_id: str) -> bool:
    res = await s.execute(text(
        "UPDATE friend_houses_friends SET verified_at = now() WHERE id = :i AND state = 'active'"),
        {"i": friend_id})
    return bool(res.rowcount)


async def rename_friend(s: AsyncSession, friend_id: str, local_name: str) -> bool:
    res = await s.execute(text("UPDATE friend_houses_friends SET local_name = :n WHERE id = :i"),
                          {"i": friend_id, "n": local_name})
    return bool(res.rowcount)


# ─── the epoch (V066) ─────────────────────────────────────────────────────


async def epoch_row(s: AsyncSession) -> tuple[bytes | None, str | None]:
    row = (await s.execute(text("SELECT epoch, marker FROM friend_houses_state WHERE id = 1"))).first()
    return (bytes(row[0]), str(row[1])) if row else (None, None)


async def set_epoch(s: AsyncSession, epoch: bytes, marker: str) -> None:
    """A new epoch restarts the sequence at 1."""
    await s.execute(
        text(
            "INSERT INTO friend_houses_state (id, epoch, marker, next_seq) VALUES (1, :e, :m, 1) "
            "ON CONFLICT (id) DO UPDATE SET epoch = EXCLUDED.epoch, marker = EXCLUDED.marker, "
            "next_seq = 1, updated_at = now()"
        ),
        {"e": epoch, "m": marker},
    )


async def set_marker(s: AsyncSession, marker: str) -> None:
    """A fresh restore marker, same epoch (written at every core start,
    before the file: M1 of the slice-4 re-check)."""
    await s.execute(text(
        "UPDATE friend_houses_state SET marker = :m, updated_at = now() WHERE id = 1"), {"m": marker})


# ─── friend files (V067) ──────────────────────────────────────────────────

_OPEN = "used_at IS NULL AND cancelled_at IS NULL AND expires_at > now()"


async def open_invites(s: AsyncSession) -> list[dict[str, Any]]:
    rows = await s.execute(text(
        f"SELECT id, label, created_at, expires_at, version, shard FROM friend_houses_invites WHERE {_OPEN} "
        "ORDER BY created_at"))
    return [{"id": r[0], "label": r[1], "created_at": r[2], "expires_at": r[3], "version": int(r[4]),
             "shard": int(r[5])}
            for r in rows]


async def invite(s: AsyncSession, invite_id: str) -> dict[str, Any] | None:
    row = (await s.execute(text(
        "SELECT id, label, created_at, expires_at, used_at, cancelled_at, version, shard "
        "FROM friend_houses_invites WHERE id = :i"), {"i": invite_id})).first()
    if row is None:
        return None
    return {"id": row[0], "label": row[1], "created_at": row[2], "expires_at": row[3],
            "used_at": row[4], "cancelled_at": row[5], "version": int(row[6]), "shard": int(row[7])}


async def insert_invite(s: AsyncSession, *, invite_id: str, label: str | None, days: int,
                        created_by: str | None, version: int = 2) -> int:
    """``version``: the friend file it hands out (3 once the house speaks
    the hybrid pairing, DFP3; else 2). The file reserves a place on the
    lowest hidden address with room (V120); returns that shard."""
    shard = await assign_shard(s)
    await s.execute(
        text(
            "INSERT INTO friend_houses_invites (id, label, expires_at, created_by, version, shard) "
            "VALUES (:i, :l, now() + make_interval(days => :d), :by, :v, :sh)"
        ),
        {"i": invite_id, "l": label, "d": days, "by": created_by, "v": int(version), "sh": shard},
    )
    return shard


async def use_invite(s: AsyncSession, invite_id: str) -> bool:
    """Mark an invite used, atomically: True only for the first request
    that proved it while it was still open."""
    res = await s.execute(
        text(f"UPDATE friend_houses_invites SET used_at = now() WHERE id = :i AND {_OPEN}"),
        {"i": invite_id})
    return bool(res.rowcount)


async def invite_open(s: AsyncSession, invite_id: str) -> bool:
    """Whether the invite is still open (not used, cancelled or expired)."""
    return (await s.execute(text(f"SELECT 1 FROM friend_houses_invites WHERE id = :i AND {_OPEN}"),
                            {"i": invite_id})).first() is not None


async def cancel_invite(s: AsyncSession, invite_id: str) -> bool:
    res = await s.execute(text(
        f"UPDATE friend_houses_invites SET cancelled_at = now() WHERE id = :i AND {_OPEN}"),
        {"i": invite_id})
    return bool(res.rowcount)


# ─── friend requests (V067) ───────────────────────────────────────────────

_REQUEST_COLS = ("id, direction, state, house_key, session_key, statement, their_name, local_name, "
                 "code, invite_id, reach_private, reach_public, reach_gift, friend_file, created_at, "
                 "expires_at, attempts, last_error, shard")


def _request(r: Any) -> dict[str, Any]:
    keys = [c.strip() for c in _REQUEST_COLS.split(",")]
    out = dict(zip(keys, r))
    for k in ("house_key", "session_key", "statement", "reach_private", "reach_public", "reach_gift"):
        out[k] = _b(out[k])
    out["shard"] = int(out["shard"])
    return out


async def requests(s: AsyncSession, *, direction: str | None = None,
                   states: tuple[str, ...] | None = None) -> list[dict[str, Any]]:
    where, params = ["expires_at > now()"], {}
    if direction:
        where.append("direction = :d")
        params["d"] = direction
    if states:
        where.append("state = ANY(:st)")
        params["st"] = list(states)
    rows = await s.execute(text(
        f"SELECT {_REQUEST_COLS} FROM friend_houses_requests WHERE {' AND '.join(where)} "
        "ORDER BY created_at"), params)
    return [_request(r) for r in rows]


async def request(s: AsyncSession, request_id: str) -> dict[str, Any] | None:
    row = (await s.execute(text(
        f"SELECT {_REQUEST_COLS} FROM friend_houses_requests WHERE id = :i AND expires_at > now()"),
        {"i": request_id})).first()
    return _request(row) if row else None


async def request_by_house(s: AsyncSession, direction: str, house_key: bytes) -> dict[str, Any] | None:
    row = (await s.execute(text(
        f"SELECT {_REQUEST_COLS} FROM friend_houses_requests WHERE direction = :d AND house_key = :h"),
        {"d": direction, "h": house_key})).first()
    return _request(row) if row else None


async def insert_request(s: AsyncSession, **fields: Any) -> None:
    """``fields``: column names of friend_houses_requests, plus ``days``
    (how long until it expires)."""
    days = int(fields.pop("days"))
    cols = sorted(fields)
    await s.execute(
        text(
            f"INSERT INTO friend_houses_requests ({', '.join(cols)}, expires_at) VALUES "
            f"({', '.join(':' + c for c in cols)}, now() + make_interval(days => :days))"
        ),
        {**fields, "days": days},
    )


_REQUEST_UPDATABLE = frozenset({"state", "local_name", "code", "reach_public", "reach_gift",
                                "friend_file", "attempts", "last_error"})


async def update_request(s: AsyncSession, request_id: str, **fields: Any) -> None:
    bad = set(fields) - _REQUEST_UPDATABLE
    if bad:
        raise ValueError(f"not updatable: {sorted(bad)}")
    sets = ", ".join(f"{c} = :{c}" for c in sorted(fields))
    await s.execute(text(f"UPDATE friend_houses_requests SET {sets} WHERE id = :id"),
                    {**fields, "id": request_id})


async def delete_request(s: AsyncSession, request_id: str, *, states: tuple[str, ...] = ()) -> bool:
    """``states``: only while it is still in one of these."""
    q = "DELETE FROM friend_houses_requests WHERE id = :i"
    if states:
        q += " AND state = ANY(:st)"
    res = await s.execute(text(q), {"i": request_id, **({"st": list(states)} if states else {})})
    return bool(res.rowcount)


async def delete_requests_for(s: AsyncSession, house_key: bytes, direction: str | None = None, *,
                              keep: str | None = None) -> int:
    """Every request to or from one house (or one direction of them), except
    the one with id ``keep``."""
    q = "DELETE FROM friend_houses_requests WHERE house_key = :h"
    params: dict[str, Any] = {"h": house_key}
    if direction is not None:
        q += " AND direction = :d"
        params["d"] = direction
    if keep is not None:
        q += " AND id <> :keep"
        params["keep"] = keep
    res = await s.execute(text(q), params)
    return int(res.rowcount or 0)


async def address_clash(s: AsyncSession, house_key: bytes, onion_key: bytes,
                        session_key: bytes) -> bool:
    """Whether another friend already uses this onion or session key. A
    friend's address is self-asserted: two friends naming one onion make
    Tor refuse its config (audit R6 FH-13), and one naming another's
    session key would take that friend's place in the listener's list."""
    from domovoi.friend_houses import service

    if onion_key == service._STATE.get("pairing") or onion_key in service.own_onions():
        return True  # one of this house's own addresses
    row = (await s.execute(text(
        "SELECT 1 FROM friend_houses_friends WHERE house_key <> :h "
        "AND (onion_key = :o OR session_key = :k) LIMIT 1"),
        {"h": house_key, "o": onion_key, "k": session_key})).first()
    if row is not None:
        return True
    # A removed house whose notice still waits keeps a Tor key file for its
    # onion too (R8M-STRANGER-1).
    gone = (await s.execute(text(
        "SELECT 1 FROM friend_houses_goodbyes WHERE house_key <> :h "
        "AND (onion_key = :o OR session_key = :k) LIMIT 1"),
        {"h": house_key, "o": onion_key, "k": session_key})).first()
    return gone is not None


async def session_key_taken(s: AsyncSession, session_key: bytes) -> bool:
    """Whether a friend or any request already uses this session key (the
    listener's friend list is keyed by it: audit R6 FH-11)."""
    row = (await s.execute(text(
        "SELECT 1 FROM friend_houses_friends WHERE session_key = :k "
        "UNION ALL SELECT 1 FROM friend_houses_requests WHERE session_key = :k AND expires_at > now() "
        "LIMIT 1"), {"k": session_key})).first()
    return row is not None


async def drop_expired(s: AsyncSession) -> int:
    await remember_withdrawn(s)  # theirs may still accept what expires now
    res = await s.execute(text("DELETE FROM friend_houses_requests WHERE expires_at <= now()"))
    old = await s.execute(text("DELETE FROM friend_houses_withdrawn WHERE until <= now()"))
    return int(res.rowcount or 0) + int(old.rowcount or 0)


# ─── requests this house gave up (V130) ───────────────────────────────────

#: How long a request this house gave up (taken back, or expired) keeps the
#: asked house's way in, for its accept only: a request waits
#: REQUEST_WAIT_DAYS (30) there, so no accept comes later.
WITHDRAWN_DAYS = 31
#: At most this many are remembered (the newest): each holds a key on one of
#: this house's addresses.
WITHDRAWN_MAX = 16


#: An accept not yet delivered is kept this long: the asking house may still
#: have its request (31 days) or answer a late accept (31 more).
ACCEPT_KEEP_DAYS = 62


async def keep_accept(s: AsyncSession, request_id: str) -> None:
    """The request just accepted stays until its ACCEPT arrives: the sweep
    must not drop it while this house already lists them."""
    await s.execute(text(
        "UPDATE friend_houses_requests SET expires_at = GREATEST(expires_at, now() + make_interval(days => :d)) "
        "WHERE id = :i"), {"i": request_id, "d": ACCEPT_KEEP_DAYS})


async def remember_withdrawn(s: AsyncSession, request_id: str | None = None) -> None:
    """Keep what answering a late accept takes, for this house's own request
    ``request_id`` (being taken back), or for every expired one (None)."""
    which = "id = :i" if request_id is not None else "expires_at <= now()"
    await s.execute(text(
        "INSERT INTO friend_houses_withdrawn (house_key, session_key, reach_public, reach_gift, invite_id, "
        "state, expired, code, shard, name, until) "
        "SELECT house_key, session_key, reach_public, reach_gift, invite_id, state, "
        f"{'FALSE' if request_id is not None else 'TRUE'}, code, shard, COALESCE(local_name, their_name), "
        "now() + make_interval(days => :d) FROM friend_houses_requests "
        f"WHERE direction = 'out' AND state IN ('unsent', 'sent') AND reach_public IS NOT NULL AND {which} "
        "ON CONFLICT (house_key) DO UPDATE SET session_key = EXCLUDED.session_key, "
        "reach_public = EXCLUDED.reach_public, reach_gift = EXCLUDED.reach_gift, "
        "invite_id = EXCLUDED.invite_id, state = EXCLUDED.state, expired = EXCLUDED.expired, "
        "code = EXCLUDED.code, shard = EXCLUDED.shard, "
        "name = EXCLUDED.name, until = EXCLUDED.until"),
        {"d": WITHDRAWN_DAYS, **({"i": request_id} if request_id is not None else {})})
    await s.execute(text(
        "DELETE FROM friend_houses_withdrawn WHERE house_key NOT IN "
        "(SELECT house_key FROM friend_houses_withdrawn ORDER BY until DESC, house_key LIMIT :n)"),
        {"n": WITHDRAWN_MAX})


async def withdrawn(s: AsyncSession) -> list[dict[str, Any]]:
    rows = await s.execute(text(
        "SELECT house_key, session_key, reach_public, reach_gift, invite_id, state, expired, code, shard, name "
        "FROM friend_houses_withdrawn WHERE until > now() ORDER BY house_key"))
    return [{**dict(r), "house_key": bytes(r["house_key"]), "session_key": bytes(r["session_key"]),
             "reach_public": bytes(r["reach_public"]), "reach_gift": _b(r["reach_gift"])}
            for r in rows.mappings()]


async def forget_withdrawn(s: AsyncSession, house_key: bytes) -> None:
    await s.execute(text("DELETE FROM friend_houses_withdrawn WHERE house_key = :h"), {"h": house_key})


# ─── household setting (household_settings, key 'friend_houses') ──────────

SETTINGS_KEY = "friend_houses"


async def household_settings(s: AsyncSession) -> dict[str, Any]:
    row = (await s.execute(text("SELECT value FROM household_settings WHERE key = :k"),
                           {"k": SETTINGS_KEY})).first()
    return dict(row[0]) if row and isinstance(row[0], dict) else {}


# The row has several writers that can run at once, so none of them writes it
# back whole: each changes only its own keys, in one statement
# (:func:`patch_settings`) or under the row's lock (:func:`update_setting`).
# Either takes the row's lock, so a transaction writes it after its other
# locks, never before.


async def patch_settings(s: AsyncSession, changes: dict[str, Any] | None = None, *,
                         drop: tuple[str, ...] = ()) -> None:
    """Set ``changes`` and remove ``drop``, leaving every other key as it is."""
    import json

    await s.execute(
        text(
            "INSERT INTO household_settings (key, value) VALUES (:k, CAST(:v AS jsonb)) "
            "ON CONFLICT (key) DO UPDATE SET value = (household_settings.value - CAST(:drop AS text[])) "
            "|| EXCLUDED.value, updated_at = now()"
        ),
        {"k": SETTINGS_KEY, "v": json.dumps(changes or {}), "drop": list(drop)},
    )


async def lock_settings(s: AsyncSession) -> Any:
    """Lock the settings row (made if there is none) until the transaction
    ends; returns it. Take it before reading anything a change depends on."""
    await s.execute(
        text("INSERT INTO household_settings (key, value) VALUES (:k, CAST('{}' AS jsonb)) "
             "ON CONFLICT (key) DO NOTHING"), {"k": SETTINGS_KEY})
    return (await s.execute(text("SELECT value FROM household_settings WHERE key = :k FOR UPDATE"),
                            {"k": SETTINGS_KEY})).first()


async def update_setting(s: AsyncSession, key: str, change: Callable[[Any], Any]) -> Any:
    """Read one key and write ``change(old)`` with the row locked until the
    transaction ends, so two of these never lose each other's work. ``old``
    is None when there is none; a result of None removes the key."""
    row = await lock_settings(s)
    new = change(row[0].get(key) if row and isinstance(row[0], dict) else None)
    if new is None:
        await patch_settings(s, drop=(key,))
    else:
        await patch_settings(s, {key: new})
    return new


def friend_gone(exc: BaseException) -> bool:
    """A write keyed by a friend that was removed meanwhile (its foreign
    key to friend_houses_friends failed): nothing to do for it any more
    (Testing r21, F-11: a plugin mail sender's dial note raced a removal)."""
    text_ = f"{type(exc).__name__} {exc}"
    return "ForeignKeyViolation" in text_ and "friend_houses_friends" in text_


async def quiet_if_gone(coro: Any) -> Any:
    """``coro``, with a friend-gone write ending it quietly."""
    try:
        return await coro
    except Exception as e:  # noqa: BLE001 — anything else is raised again
        if friend_gone(e):
            log.info("Friend Houses: a friend was removed while something for it was being written; dropped")
            return None
        raise
