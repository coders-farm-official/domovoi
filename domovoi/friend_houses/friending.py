"""Friending, from making a friend file to two houses being friends.

Friend Houses ("serverless messaging and friend system between households"),
phase F2. The design is DESIGN-friend-file-and-handshake.md (kept with the
Friend Houses notes, outside the repo); the owner's decisions 11–14 set the
limits. In plain steps, with house A inviting and house B asking:

1. **An admin at A makes a friend file** (:func:`make_invite`): valid for
   the household's default number of days, or a number chosen for this file,
   1 to 30. At most :data:`MAX_OPEN_INVITES` are open at once. A's pairing
   onion runs while any is open.
2. **An admin at B imports it** (:func:`preview`, then :func:`send_request`).
   B makes a Tor client key for A, authorizes it on its own onion, and asks
   on A's pairing onion (:mod:`domovoi.friend_houses.pairing`). Both houses
   now hold the same 6-digit code (4 digits for friends made before
   1.5.0, whose pairing was v1). If A can't be reached, B tries again
   every few minutes until the file expires.
3. **A's listener reports the request**; core uses the invite up (once,
   atomically) and lists the request for an admin (:func:`on_request`).
   Nothing is announced: no notifications by default (owner decision 2).
4. **An admin at A accepts** (:func:`accept`) and names the friend. A adds
   the friend, authorizes a key for B, and tells B over B's onion with an
   ACCEPT frame carrying that key (retried until B is reached).
   **Declining** stores nothing and tells B nothing (finding 29).
5. **B's listener reports the accept**; core checks it matches a request B
   sent and adds the friend (:func:`on_accepted`).

Both houses then **announce the new friend aloud and log it** (owner
decision 13), and show it "Not verified" until someone compares the codes
and says so (:func:`mark_verified`, decision 14).

Every route that reaches this is admin-only, GETs included (finding 10).
"""

from __future__ import annotations

import asyncio
import enum
import json
import logging
import secrets
import time
from datetime import date, datetime, timezone
from typing import Any

from sqlalchemy import text

from domovoi import off_answers
from domovoi.friend_houses import connect as fc
from domovoi.friend_houses import friend_file as ff
from domovoi.friend_houses import identity as fid
from domovoi.friend_houses import limits
from domovoi.friend_houses import pairing as fp
from domovoi.friend_houses import presence
from domovoi.friend_houses import session as fs
from domovoi.friend_houses import store
from domovoi.friend_houses import tor_config as tc

log = logging.getLogger(__name__)

MAX_OPEN_INVITES = 10
MIN_DAYS, MAX_DAYS, DEFAULT_DAYS = 1, 30, 7
REQUEST_WAIT_DAYS = 30        # a request nobody answers is dropped after this
ACCEPT_GRACE_DAYS = 1         # how long past the file's expiry B keeps waiting
NAME_MAX = 60


class FriendingError(Exception):
    """Something a person can fix; the message says how."""


class FriendsFull(FriendingError):
    """This house is at its household's limit of friends, counting the
    requests it sent and the friend files it handed out (HTTP 409)."""

    def __init__(self, most: int) -> None:
        super().__init__(limits.friends_full_words(most))


class ConfirmManyFriends(FriendingError):
    """A limit past one hidden address, or past the old limit, needs
    the admin to say yes to the warning first (HTTP 409)."""


class NoAddressLeft(FriendingError):
    """Every hidden address the code can make is full."""

    def __init__(self) -> None:
        super().__init__("Every hidden address this house can make is full. Remove a friend to add another.")


def _db():
    from domovoi.db.session import session_scope

    return session_scope()


def _service():
    from domovoi.friend_houses import service

    return service


def _pq_ready() -> bool:
    """Whether this house speaks the hybrid protocols now (the service's
    word; a service without one, as in a test, is classical)."""
    ready = getattr(_service(), "pq_ready", None)
    return bool(ready()) if callable(ready) else False


async def _hello_pq(peer):
    """The DFH2 hello on ``peer``'s shard (a request or friend row)."""
    hello = getattr(_service(), "hello_pq_for", None)
    return await hello(peer) if callable(hello) else None


def _new_id(prefix: str) -> str:
    return prefix + secrets.token_hex(6)


def _local_name(name: object) -> str:
    cleaned = ff.clean_name(str(name or ""))[:NAME_MAX].strip()
    if not cleaned:
        raise FriendingError("Give the house a name, for example \"The Smiths\".")
    return cleaned


def _require_on() -> fid.HouseKeys:
    from domovoi.config import settings

    if not getattr(settings, "friend_houses_enabled", False):
        raise FriendingError(
            off_answers.with_turn_on("Friend Houses is off.", off_answers.FRIEND_HOUSES)
        )
    from domovoi import egress

    if egress.policy() == "never":
        raise FriendingError(off_answers.with_turn_on(
            "The internet answer is \"never\", so Friend Houses can't connect.",
            off_answers.INTERNET,
        ))
    return fid.load() or fid.create()


# ─── settings ─────────────────────────────────────────────────────────────


def _lowest_max(count: int) -> int:
    """The lowest limit an admin can choose: never below the close friends,
    nor below what the house has now."""
    return min(max(limits.CLOSE_MAX, count), limits.HARD_MAX_FRIENDS)


async def max_friends_view() -> dict[str, Any]:
    """The household's limit, its bounds, the bands and the warnings."""
    async with _db() as s:
        most = await store.friend_max(s)
        low = _lowest_max(await store.friend_count(s))
    return {"max_friends": most, "min_friends": low, "friends_hard_max": limits.HARD_MAX_FRIENDS,
            "friends_hard_max_words": limits.too_many_words(),
            "many_friends_above": limits.SHARD_SIZE, "many_friends_words": limits.many_friends_words(),
            "untested_above": limits.SECOND_WARNING_ABOVE, "untested_words": list(limits.UNTESTED_WARNING),
            "untested_ack_words": limits.UNTESTED_ACK_WORDS}


async def update_settings(*, max_friends: int | None = None, confirmed: bool = False,
                          untested_ok: bool = False, house_name: str | None = None,
                          invite_days: int | None = None) -> None:
    """Change any of the household's Friend Houses settings. Every value is
    checked before anything is written, and they are written in one go: a
    refused one saves nothing.

    ``max_friends``: lowering it removes nobody (it can't go below what the
    house has). Raising it past one hidden address needs ``confirmed``; past
    :data:`limits.SECOND_WARNING_ABOVE` it needs ``untested_ok`` too.
    Addresses change only as new friends arrive."""
    changes: dict[str, Any] = {}
    if house_name is not None:
        changes["house_name"] = _local_name(house_name)[: ff.NAME_MAX_BYTES]
    if invite_days is not None:
        changes["invite_days"] = _days(invite_days)
    async with _db() as s:
        if max_friends is not None:
            await store.lock_places(s)  # no friend is added meanwhile
            count = await store.friend_count(s)
            low = _lowest_max(count)
            if max_friends > limits.HARD_MAX_FRIENDS:
                raise FriendingError(limits.too_many_words())
            if max_friends < low:
                if count > limits.CLOSE_MAX:
                    raise FriendingError(f"This house already has {count} friends, requests and friend files, "
                                         f"so choose {low} or more.")
                raise FriendingError(f"Choose {low} or more.")
            if max_friends > await store.friend_max(s):
                if max_friends > limits.SHARD_SIZE and not confirmed:
                    raise ConfirmManyFriends(limits.many_friends_words())
                if max_friends > limits.SECOND_WARNING_ABOVE and not untested_ok:
                    raise ConfirmManyFriends(limits.untested_words(max_friends))
            changes["max_friends"] = max_friends
        if changes:
            await store.patch_settings(s, changes)
    if max_friends is not None:
        await _service().apply_soon()  # the listener's "full" answer follows
        log.info("Friend Houses: the most friends is now %d", max_friends)


async def set_max_friends(value: int, *, confirmed: bool = False, untested_ok: bool = False) -> int:
    await update_settings(max_friends=value, confirmed=confirmed, untested_ok=untested_ok)
    return value


async def invite_days_default() -> int:
    async with _db() as s:
        value = (await store.household_settings(s)).get("invite_days", DEFAULT_DAYS)
    try:
        return min(MAX_DAYS, max(MIN_DAYS, int(value)))
    except (TypeError, ValueError):
        return DEFAULT_DAYS


async def set_invite_days_default(days: int) -> int:
    days = _days(days)
    await update_settings(invite_days=days)
    return days


def _days(days: object) -> int:
    try:
        value = int(days)  # type: ignore[call-overload]
    except (TypeError, ValueError) as exc:
        raise FriendingError(f"Choose between {MIN_DAYS} and {MAX_DAYS} days.") from exc
    if not MIN_DAYS <= value <= MAX_DAYS:
        raise FriendingError(f"Choose between {MIN_DAYS} and {MAX_DAYS} days.")
    return value


# ─── 1. friend files ──────────────────────────────────────────────────────


async def make_invite(*, days: int | None = None, label: str | None = None,
                      created_by: str | None = None) -> dict[str, Any]:
    """Make a friend file. Returns the invite at once, with ``file`` (text
    and a download name) when the pairing address is ready; otherwise the
    page asks again (:func:`invite_with_file`) until it is: up to a minute
    while Tor's next reload is due, a few minutes on a first run (the Tor
    image is built)."""
    _require_on()
    days = _days(days) if days is not None else await invite_days_default()
    label = ff.clean_name(label)[:80] if label else None
    async with _db() as s:
        await store.lock_places(s)  # before counting: see store.lock_places
        if len(await store.open_invites(s)) >= MAX_OPEN_INVITES:
            raise FriendingError(
                f"There are already {MAX_OPEN_INVITES} unused friend files. Cancel one first.")
        if await store.is_full(s):
            raise FriendsFull(await store.friend_max(s))
        invite_id = secrets.token_hex(16)
        # A house that speaks the hybrid pairing hands out v3 files only
        # (PQ-HYBRID 2.4); the version is the invite's, signed in its file.
        await store.insert_invite(s, invite_id=invite_id, label=label, days=days,
                                  created_by=created_by,
                                  version=ff.VERSION_PQ if _pq_ready() else ff.VERSION)
        await _drop_file_notices(s)
    await _service().apply_soon()  # Tor follows in the background (r24)
    log.info("Friend Houses: made a friend file (%d days)", days)
    return await invite_with_file(invite_id)


async def invite_with_file(invite_id: str) -> dict[str, Any]:
    """An open invite and, when the pairing address exists, its file. The
    file can be downloaded again while the invite is unused (the secret is
    derived, never stored)."""
    async with _db() as s:
        row = await store.invite(s, invite_id)
    if row is None or row["used_at"] or row["cancelled_at"] or row["expires_at"].timestamp() <= time.time():
        raise FriendingError("That friend file has been used, cancelled or has expired.")
    out = _invite_view(row)
    keys = fid.load()
    pairing = _service().pairing_onion()
    if keys is None or pairing is None:
        out["file"] = None
        return out
    f = ff.make(keys, pairing_onion=pairing, invite_id=bytes.fromhex(invite_id),
                expires_day=int(row["expires_at"].timestamp() // 86400) + 1,
                name=await house_name(), version=int(row.get("version") or ff.VERSION))
    # A v3 file (hybrid pairing) says "from a newer Domovoi" on a house before
    # 1.6.0; such a house can still make a file this one opens (retest 3, 8).
    out["file"] = {"text": f.to_text(), "filename": ff.filename_for(f.name),
                   "older_houses_cannot_use": f.version >= ff.VERSION_PQ}
    return out


def _invite_view(row: dict[str, Any]) -> dict[str, Any]:
    return {"id": row["id"], "label": row["label"],
            "created_at": row["created_at"].isoformat(), "expires_at": row["expires_at"].isoformat()}


async def list_invites() -> list[dict[str, Any]]:
    async with _db() as s:
        return [_invite_view(r) for r in await store.open_invites(s)]


async def cancel_invite(invite_id: str) -> bool:
    async with _db() as s:
        done = await store.cancel_invite(s, invite_id)
    if done:
        await _service().apply_soon()  # Tor follows in the background (r24)
    return done


async def house_name() -> str:
    """What this house calls itself in friend files: the household's name
    when one is set, else "A Domovoi house"."""
    async with _db() as s:
        name = (await store.household_settings(s)).get("house_name")
    return ff.clean_name(name or "") or "A Domovoi house"


async def set_house_name(name: str) -> str:
    cleaned = _local_name(name)[: ff.NAME_MAX_BYTES]
    await update_settings(house_name=cleaned)
    return cleaned


# ─── 2. importing a friend file (house B) ─────────────────────────────────


async def preview(text: str) -> dict[str, Any]:
    """What a friend file says, before anything is sent."""
    f = ff.parse(text)
    keys = fid.load()
    if keys is not None and f.house_key == keys.house_key:
        raise FriendingError("That's this house's own friend file.")
    expired = (f.expires_day * 86400) < time.time()
    async with _db() as s:
        already = await store.friend_by_house(s, f.house_key)
        asked = await store.request_by_house(s, "out", f.house_key)
    from domovoi.friend_houses import blocking

    return {"name": f.name, "fingerprint": f.fingerprint, "expired": expired,
            "already_friends": already is not None, "already_asked": asked is not None,
            "blocked": await blocking.is_blocked(f.house_key)}


async def send_request(text: str, *, local_name: str, by: str | None = None) -> dict[str, Any]:
    """Import a friend file: record the request and start asking. Returns
    the request; the code appears once the other house has been reached."""
    keys = _require_on()
    f = ff.parse(text)
    name = _local_name(local_name)
    if f.house_key == keys.house_key:
        raise FriendingError("That's this house's own friend file.")
    if f.expires_day * 86400 < time.time():
        raise FriendingError("That friend file has expired. Ask for a new one.")
    from domovoi.friend_houses import blocking

    if await blocking.is_blocked(f.house_key):
        raise FriendingError("You blocked that house. Unblock it first if you want to be friends again.")
    reach = tc.ReachKey.generate()
    days = max(1, int((f.expires_day * 86400 - time.time()) // 86400) + 1 + ACCEPT_GRACE_DAYS)
    request_id = _new_id("r")
    async with _db() as s:
        await store.lock_places(s)  # before counting: see store.lock_places
        if await blocking.blocked_in(s, f.house_key):
            raise FriendingError("You blocked that house. Unblock it first if you want to be friends again.")
        if await store.friend_by_house(s, f.house_key):
            raise FriendingError(STILL_FRIENDS)
        if await store.request_by_house(s, "out", f.house_key):
            raise FriendingError("You've already asked that house. Wait for them to accept.")
        if await store.is_full(s):
            raise FriendsFull(await store.friend_max(s))
        if await store.session_key_taken(s, f.session_key):
            # A file naming a key a friend (or another request) already
            # uses would take that friend's place in the listener's list
            # and lock it out (audit R6 FH-11). No honest file does that.
            raise FriendingError("That friend file clashes with a friend house you already have. "
                                 "Ask for a new one.")
        # The key given to that house goes on the lowest hidden address with
        # room, and the request names that address: the friend made from it
        # stays on it (FRIEND-SHARDS).
        shard = await store.assign_shard(s)
        await store.insert_request(
            s, id=request_id, direction="out", state="unsent", house_key=f.house_key,
            session_key=f.session_key, their_name=f.name, local_name=name,
            invite_id=f.invite_id.hex(), reach_public=reach.public, reach_gift=reach.private,
            friend_file=f.to_text(), days=min(days, MAX_DAYS + ACCEPT_GRACE_DAYS), shard=shard)
    log.info("Friend Houses: friend file imported; asking %s", f.fingerprint)
    await _service().apply_soon()  # Tor follows in the background (r24)
    _service().schedule_deliveries()
    return {"id": request_id, "state": "unsent"}


async def deliver_request(row: dict[str, Any]) -> bool:
    """Try once to send an outgoing request. True when it arrived."""
    keys = fid.load()
    hello = await _service().hello_for(row)  # the shard this request holds its key on
    if keys is None or hello is None:
        return False
    try:
        f = ff.parse(row["friend_file"])
    except ff.BadFriendFile as e:
        # Imported before this house updated: a v1 file, whose pairing this
        # house no longer speaks (pairing.py, "Versions"). Not retried as
        # a connection; the request shows why until it expires.
        reason = str(e)[:200]
        if row["last_error"] != reason:
            async with _db() as s:
                await store.update_request(s, row["id"], last_error=reason)
        return False
    statement = hello.statement
    if f.version >= ff.VERSION_PQ:
        # A v3 file is asked with the hybrid pairing only: this house must
        # speak it too (its v2 statement goes in the request).
        hello2 = await _hello_pq(row)
        if hello2 is None:
            reason = PQ_FILE_ERROR
            if row["last_error"] != reason:
                async with _db() as s:
                    await store.update_request(s, row["id"], last_error=reason)
            return False
        statement = hello2.statement
    try:
        r, w = await fc.open_stream(_service().socks_path(), onion=f.pairing_address,
                                    timeout=try_timeout(row["id"]), own_cut=True)
        code = await fp.ask(r, w, file=f, keys=keys, statement=statement,
                            reach_private=row["reach_gift"], name=await house_name())
        w.close()
    except fp.PairingFull:
        # The other house is at its friend limit: shown on the request, and
        # tried again later (it may have made room).
        async with _db() as s:
            await store.update_request(s, row["id"], attempts=row["attempts"] + 1,
                                       last_error=limits.OTHER_HOUSE_FULL_WORDS)
        _unreached(row["id"], "the other house is full", what="a friend request")
        return False
    except (fc.Unreachable, fp.PairingRefused) as e:
        stop = isinstance(e, fp.PairingRefused) and e.after_nonces
        async with _db() as s:
            if stop:
                # Broken off after the nonces were out: not retried on its
                # own (each run is a try at the code). Dropping the file
                # stops the retries; the person decides what next.
                await store.update_request(s, row["id"], attempts=row["attempts"] + 1,
                                           friend_file=None, last_error=STOPPED_ERROR)
            else:
                await store.update_request(s, row["id"], attempts=row["attempts"] + 1,
                                           last_error=str(e)[:200])
        if stop:
            log.warning("Friend Houses: a friend request was broken off partway; not retrying it")
            _reached(row["id"])
        else:
            _unreached(row["id"], str(e), what="a friend request")
        return False
    _reached(row["id"])
    async with _db() as s:
        # Sent: the file and our copy of the key we gave them are no longer needed.
        await store.update_request(s, row["id"], state="sent", code=code, friend_file=None,
                                   reach_gift=None, last_error=None,
                                   attempts=row["attempts"] + 1)
    log.info("Friend Houses: friend request delivered (code shown on both houses)")
    return True


PQ_FILE_ERROR = ("This friend file needs this house's future-proof connections, which aren't "
                 "working right now. Restart Domovoi, or update it if this keeps happening.")
STOPPED_ERROR = ("Stopped: the other house broke off partway through. Withdraw this "
                 "request and import the friend file again, or ask for a new one.")


# ─── 3. a request arrives (house A) ───────────────────────────────────────


def _wait_days(invite_row: dict[str, Any] | None) -> int:
    """How long a request waits here: no longer than the asking house keeps
    its own, which ends a day or two after the friend file does."""
    if invite_row is None:
        return REQUEST_WAIT_DAYS
    left = int((invite_row["expires_at"].timestamp() - time.time()) // 86400) + 1
    return max(1, min(REQUEST_WAIT_DAYS, left))


async def on_request(event: dict[str, Any]) -> None:
    """The listener's ``request`` event. Uses the invite up first; a second
    request on the same file (or a used, cancelled or expired one) is
    dropped without a trace."""
    try:
        invite_id = str(event["invite"])
        statement = fid.AddressStatement.parse(bytes.fromhex(event["statement"]))
        reach_private = bytes.fromhex(event["reach_private"])
        code = str(event["code"])
        their_name = ff.clean_name(str(event.get("name", "")))
    except (KeyError, ValueError, TypeError):
        log.warning("Friend Houses: a malformed request event was dropped")
        return
    if statement is None or len(reach_private) != 32 or not fp.is_code(code):
        log.warning("Friend Houses: a request event failed its checks and was dropped")
        return
    from domovoi.friend_houses import blocking

    own = fid.load()
    if own is not None and statement.house_key == own.house_key:
        log.warning("Friend Houses: a request naming this house's own key was dropped")
        return
    if await blocking.is_blocked(statement.house_key):
        log.info("Friend Houses: a request from a blocked house was dropped")
        return
    async with _db() as s:
        # A request on a file that is itself a place held (so the open
        # files are not counted) is refused only by a house already at its
        # limit. The listener normally answered "full" already.
        if await store.is_full(s, invites=False) and await store.friend_by_house(s, statement.house_key) is None:
            log.info("Friend Houses: a friend request was dropped: this house is at its friend limit")
            return
        # A house this one counts as a friend asks again on a file still
        # open here, with another code: a new pairing, so on its side the
        # old friendship is over (its removal notice was lost: Testing
        # r22). The core cannot know that from the listener's word alone
        # (R8M-STRANGER-3): the request is listed beside the friend, the
        # file stays open, and an admin's accept replaces the old friendship.
        friend = await store.friend_by_house(s, statement.house_key)
        replaces = (friend is not None and friend.code != code
                    and await store.invite_open(s, invite_id))
    async with _db() as s:
        invite_row = await store.invite(s, invite_id)
        if replaces:
            if not await store.invite_open(s, invite_id):
                return
        elif not await store.use_invite(s, invite_id):
            log.info("Friend Houses: a request on a used or closed friend file was dropped")
            return
        if not replaces and await store.friend_by_house(s, statement.house_key):
            log.info("Friend Houses: a repeat request from a known house was dropped")
            return
        # They are reachable and asking: nothing about an unconfirmed
        # friendship with them is given up on what went before.
        await s.execute(text(
            "UPDATE friend_houses_friends SET give_up_runs = NULL WHERE house_key = :h"), {"h": statement.house_key})
        earlier = await store.request_by_house(s, "in", statement.house_key)
        if earlier is not None:
            if earlier["code"] == code:
                log.info("Friend Houses: a repeat request from a known house was dropped")
                return
            await store.delete_request(s, earlier["id"])  # an earlier request, replaced by this pairing
        await store.insert_request(
            s, id=_new_id("r"), direction="in", state="waiting", house_key=statement.house_key,
            session_key=statement.session_key, statement=statement.to_bytes(),
            their_name=their_name, code=code, invite_id=invite_id,
            reach_private=reach_private, days=_wait_days(invite_row),
            shard=invite_row["shard"] if invite_row else 0)  # the address the friend file reserved
    log.info("Friend Houses: a friend request arrived (%s)", fid.fingerprint(statement.house_key))
    await _service().reconcile()  # the invite is used: maybe no pairing onion now


SHARD_KEY_LOST_NOTICE = ("One of this house's hidden addresses came back with a new key, as if its key "
                         "file was lost (a backup restored without it, say). Friends on it are being told "
                         "the new address, but until they have heard it they can't reach this house. "
                         "Check that the backup you restored includes every address folder.")


async def note_shard_onions(onions: dict[int, bytes], *, moved: Any = None) -> list[int]:
    """Remember each hidden address this house runs, and say so when one
    comes back as a different onion than the one remembered: its key file
    was lost (a backup restored without it), so the friends on it hold a
    dead address. They are marked to be told the new one, and the page shows
    a notice (the same honesty as a missing hybrid key). ``moved``: the shards
    this house moved on purpose (a block; one number or several): not a loss. Returns the shards
    found lost."""
    lost: list[int] = []
    async with _db() as s:
        current = await store.household_settings(s)
        known = dict(current.get("shard_onions") or {})
        for m in ([] if moved is None else [moved] if isinstance(moved, int) else moved):
            known.pop(str(m), None)  # a new address on purpose: remember the new one
        for n, onion in sorted(onions.items()):
            now = onion.hex()
            before = known.get(str(n))
            if before is not None and before != now:
                lost.append(n)
            known[str(n)] = now
        if lost:
            await s.execute(text(
                "UPDATE friend_houses_friends SET announce_needed = TRUE, "
                "move_acked_at = CASE WHEN shard = ANY(:sh) THEN NULL ELSE move_acked_at END, "
                "move_ready_at = CASE WHEN shard = ANY(:sh) THEN NULL ELSE move_ready_at END, "
                "move_loaded_at = CASE WHEN shard = ANY(:sh) THEN NULL ELSE move_loaded_at END "
                "WHERE state = 'active' AND (shard = ANY(:sh) OR moving_from = ANY(:sh))"), {"sh": lost})
        if known != (current.get("shard_onions") or {}) or lost:
            # Only the reconcile (one at a time) writes "shard_onions".
            changes: dict[str, Any] = {"shard_onions": known}
            if lost:
                await _set_notice(s, {"kind": "shard_key_lost", "text": SHARD_KEY_LOST_NOTICE,
                                      "at": datetime.now(timezone.utc).isoformat()})
            await store.patch_settings(s, changes)
    if lost:
        log.warning("Friend Houses: hidden address(es) %s came back with a new key; friends on them "
                    "are being told", lost)
    return lost


INVITE_CLOSED_NOTICE = ("A friend file was closed after repeated failed tries. "
                        "If you still want to connect, make a new one.")


#: How many notices wait to be dismissed; the oldest goes past this.
NOTICES_MAX = 10


async def _set_notice(s, notice: dict[str, Any] | None) -> None:
    """Add a notice for the Friend Houses page (None: dismiss them all)."""
    if notice is None:
        await store.patch_settings(s, drop=("notice", "notices"))
    else:
        await store.update_setting(s, "notices", lambda old: [*list(old or []), notice][-NOTICES_MAX:])


async def notices() -> list[dict[str, Any]]:
    """The notices not yet dismissed, newest first."""
    async with _db() as s:
        stored = await store.household_settings(s)
    found = [n for n in [stored.get("notice"), *list(stored.get("notices") or [])] if isinstance(n, dict)]
    return found[::-1]


async def notice() -> dict[str, Any] | None:
    """The newest of :func:`notices` (what apps show)."""
    found = await notices()
    return found[0] if found else None


async def dismiss_notice() -> None:
    async with _db() as s:
        await _set_notice(s, None)


async def _drop_file_notices(s) -> None:
    """A new friend file answers a "file closed" notice, and only that."""
    await store.update_setting(
        s, "notices", lambda old: [n for n in list(old or []) if n.get("kind") != "invite_closed"] or None)


async def on_invite_closed(event: dict[str, Any]) -> None:
    """The listener closed a friend file after several requests on it were
    broken off partway (pairing.ABANDONED_MAX): close it for good, and say
    so on the dashboard."""
    invite_id = str(event.get("invite", ""))
    if len(invite_id) != 32:
        return
    if await cancel_invite(invite_id):
        async with _db() as s:
            await _set_notice(s, {"kind": "invite_closed", "text": INVITE_CLOSED_NOTICE,
                                  "at": datetime.now(timezone.utc).isoformat()})
        log.warning("Friend Houses: %s", INVITE_CLOSED_NOTICE)


_TRIES_KEY = "invite_tries"


async def invite_tries(s) -> dict[str, int]:
    """The tries at each open friend file's code already used (kept here,
    so a listener start doesn't give them back: R8M-STRANGER-5)."""
    raw = (await store.household_settings(s)).get(_TRIES_KEY)
    if not isinstance(raw, dict):
        return {}
    return {str(k): int(v) for k, v in raw.items() if isinstance(v, int) and not isinstance(v, bool)}


async def on_try_used(event: dict[str, Any]) -> None:
    """The listener's ``try_used`` event: a run on a friend file broke off
    after this house's nonce went out, one look at the code. Counted per
    file, kept in the database; at :data:`pairing.ABANDONED_MAX` the file is
    closed for good (the listener tells too, ``invite_closed``)."""
    invite_id = str(event.get("invite", ""))
    if len(invite_id) != 32:
        return
    async with _db() as s:
        if not await store.invite_open(s, invite_id):
            return
        # Files that are no longer open take their count with them. Locked
        # first, so the list can't be older than what is stored.
        await store.lock_settings(s)
        open_ids = {i["id"] for i in await store.open_invites(s)}

        def one_more(old: Any) -> dict[str, int]:
            kept = {k: v for k, v in old.items() if k in open_ids} if isinstance(old, dict) else {}
            kept[invite_id] = min(int(kept.get(invite_id, 0)) + 1, fp.ABANDONED_MAX)
            return kept

        tries = await store.update_setting(s, _TRIES_KEY, one_more)
        used_up = tries[invite_id] >= fp.ABANDONED_MAX
    if used_up:
        await on_invite_closed({"invite": invite_id})
    else:
        _service().listener_files_soon()


#: Refusing a friend file or a request from a house that is still a friend
#: HERE. That house may have removed this one and its notice never reached
#: it (testing, 2026-12-12): say what to do, never a dead end.
STILL_FRIENDS = ("That house is still one of your friend houses here. If it removed you, "
                 "remove it here too, then add it again.")


# ─── 4. accepting (house A) ───────────────────────────────────────────────


async def accept(request_id: str, *, local_name: str, by: str | None = None) -> dict[str, Any]:
    from domovoi.friend_houses import blocking

    _require_on()
    name = _local_name(local_name)
    gift = tc.ReachKey.generate()
    friend_id = _new_id("f")
    async with _db() as s:
        row = await store.request(s, request_id)
        if row is None or row["direction"] != "in" or row["state"] != "waiting":
            raise FriendingError("That request isn't waiting any more.")
        statement = fid.AddressStatement.parse(row["statement"])
        if statement is None:
            raise FriendingError("That request is damaged; ask them to send a new one.")
        old_friend = await store.friend_by_house(s, statement.house_key)
        # The house asked again with another code, on a file still open
        # here: on its side the old friendship is over, so the admin's
        # accept replaces it (R8M-STRANGER-3; Testing r22).
        replaces = (old_friend is not None and old_friend.code != row["code"]
                    and row["invite_id"] is not None)
        already = old_friend is not None and not replaces
        if already:
            # Both houses imported each other's files and theirs accepted
            # first: already friends (this used to be a 500, R6 FH-11).
            await store.delete_request(s, request_id, states=("waiting",))
    if already:
        raise FriendingError(STILL_FRIENDS)
    from domovoi.friend_houses import plugin_mail

    # One transaction: whatever refuses it, an old friendship being replaced
    # stays exactly as it was, and so does the request.
    async def add() -> tuple[Any, list[tuple[str, str]], list[bytes]]:
        old: Any = None
        pairs: list[tuple[str, str]] = []
        ended: list[bytes] = []
        async with _db() as s:
            if replaces:
                # The lock order (store.py), up to the state row. Nothing is
                # counted: one friend goes and one comes.
                await store.close_gate(s)
                await plugin_mail.lock_friend_to_remove(s, old_friend.id)
            else:
                await store.lock_places(s)  # before counting: see store.lock_places
            # Read again, with the request's row locked: it may have been
            # declined, replaced or accepted since the look above.
            await s.execute(text("SELECT 1 FROM friend_houses_requests WHERE id = :i FOR UPDATE"),
                            {"i": request_id})
            row = await store.request(s, request_id)
            if row is None or row["direction"] != "in" or row["state"] != "waiting":
                raise FriendingError("That request isn't waiting any more.")
            if await blocking.blocked_in(s, statement.house_key):
                raise FriendingError("You blocked that house. Unblock it first if you want to be friends again.")
            friend = await store.friend_by_house(s, statement.house_key)
            if (friend.id if friend else None) != (old_friend.id if replaces else None):
                raise FriendingError("That house's friendship changed meanwhile. Look again and try once more.")
            if replaces:
                # The request being accepted stays: its ACCEPT is sent from it.
                old, pairs, ended = await _remove_friend(s, old_friend.id, keep_request=request_id)
            # The friend file is used up here, if the request didn't already
            # (a repeat request leaves it open, and may outlive the old friend).
            if row["invite_id"] is not None:
                await store.use_invite(s, row["invite_id"])
            if await store.address_clash(s, statement.house_key, statement.onion_key, statement.session_key):
                raise FriendingError("That house's address clashes with another friend house's. "
                                     "Ask them for a new friend file.")
            if not replaces and await store.is_full(s, except_house=statement.house_key):
                raise FriendsFull(await store.friend_max(s))
            # The friend lands on the address its friend file reserved (the
            # request's shard) while that has room, else the lowest with room.
            shard = await store.assign_shard(s, preferred=row["shard"], except_request=request_id)
            # Our own request to the same house is done with (R6 FH-11).
            await store.delete_requests_for(s, statement.house_key, "out")
            await store.insert_friend(
                s, id=friend_id, house_key=statement.house_key, session_key=statement.session_key,
                onion_key=statement.onion_key, statement=statement.to_bytes(),
                statement_at=statement.issued_at, reach_public=gift.public,
                reach_private=row["reach_private"], local_name=name, code=row["code"], added_by=by,
                shard=shard)
            await store.update_request(s, request_id, state="accepted", local_name=name,
                                       reach_public=gift.public, reach_gift=gift.private)
            # Listed here, not yet confirmed there (:func:`give_up`).
            await s.execute(text("UPDATE friend_houses_friends SET unconfirmed_since = now() WHERE id = :i"),
                            {"i": friend_id})
            if replaces:
                await _note_removed(s, old)
        return old, pairs, ended

    try:
        old, pairs, ended = await plugin_mail.retry_transient(add)
    except store.GateBusy as e:
        raise FriendingError(f"{e} Nothing was changed; try again in a moment.") from e
    if replaces:
        log.warning("Friend Houses: a friend house asked to be friends again and was accepted; its old "
                    "friendship here was removed")
        await _after_removed(old_friend.id, old, pairs, ended)
    await _new_friend(name)
    from domovoi.friend_houses import back_lookup

    back_lookup.note_friend_added(statement.house_key)   # our accept may meet a locked-out onion
    back_lookup.note_readd(statement.house_key)          # ... and the reconcile may restart for it
    await _service().apply_soon()  # Tor follows in the background (r24)
    _service().schedule_deliveries()
    return {"friend_id": friend_id, "name": name}


async def withdraw(request_id: str) -> bool:
    """Take back a request this house sent (a file imported by mistake,
    say): its author loses the way in it gave them, at once, and can't accept
    it (audit R6 FH-11). If they had already pressed Accept, their house
    finds it can't deliver and gives the friendship up (:func:`give_up`)."""
    async with _db() as s:
        row = await store.request(s, request_id)
        if row is None or row["direction"] != "out" or row["state"] not in ("unsent", "sent"):
            return False
        done = await store.delete_request(s, request_id, states=("unsent", "sent"))
    if done:
        await _service().apply_soon()  # their reach key leaves Tor in the background
    return done


async def decline(request_id: str) -> bool:
    """Forget the request. The other house is never told. A repeat request
    from a house whose friendship was never confirmed ends that too."""
    async with _db() as s:
        row = await store.request(s, request_id)
        if row is None or row["direction"] != "in" or row["state"] != "waiting":
            return False
        unconfirmed = (await s.execute(text(
            f"SELECT id FROM friend_houses_friends WHERE house_key = :h AND {_UNCONFIRMED}"),
            {"h": row["house_key"]})).scalar()
        if unconfirmed is None:
            # Still waiting when the row is ours: an accept under way wins.
            return await store.delete_request(s, request_id, states=("waiting",))
    # They asked again, so their house doesn't have the friendship: saying no
    # to the new request ends it here too (the removal takes the request).
    return await drop_friend(unconfirmed, tell=True)


# An accept the asking house never takes is given up, and the friendship
# with it (:func:`give_up`): they took the request back, it expired, or their
# house is gone. Counted in DAYS IN A ROW that this house was up and really
# tried, and in tries; both are needed (:func:`note_attempt`). A day with no
# countable try, or one on which their house was there, ends a run.

#: Their house says no: ACCEPT_NO over the authenticated session, or (what a
#: taken-back or expired request really looks like) their onion no longer
#: opens to our key. Not waiting for anything. Three days of it is long
#: enough for a restart, an update or an old descriptor to have passed.
GIVE_UP_REFUSED_DAYS = 3
GIVE_UP_REFUSED_TRIES = 50
#: Their address has no descriptor while our Tor demonstrably works: a house
#: with no other friend that took the request back looks like this, and so
#: does a house switched off, so it takes two weeks of days (a holiday). A
#: house that has confirmed the friendship is never given up, however long
#: it is off.
GIVE_UP_SILENT_DAYS = 14
GIVE_UP_SILENT_TRIES = 200
#: No accept left to send (a repeat request replaced it): days alone.
GIVE_UP_ORPHAN_DAYS = 14

#: Listed here, and nothing yet shows their house lists this one: their
#: accept isn't delivered and they have never called here (presence.saw).
_UNCONFIRMED = "state = 'active' AND unconfirmed_since IS NOT NULL"


async def confirmed(house_key: bytes) -> None:
    async with _db() as s:
        await s.execute(text(
            "UPDATE friend_houses_friends SET unconfirmed_since = NULL, give_up_runs = NULL "
            "WHERE house_key = :h AND unconfirmed_since IS NOT NULL"), {"h": house_key})


#: ``give_up_runs``: each kind of failure -> [days in a row, tries in them,
#: the last day]; "there" -> the last day their house was reachable and not
#: refusing; "heard" -> the last day it refused.
_RUN_KINDS = ("refused", "silent", "orphan")
_RUN_MARKS = ("there", "heard")
_BAD_RUNS_LOGGED: set[bytes] = set()


def _runs(stored: Any, house_key: bytes = b"") -> dict[str, Any]:
    """``give_up_runs`` as stored, or empty when it isn't what
    :func:`note_attempt` writes (said once per house): one damaged row never
    stops the pass, and never counts towards a give-up."""
    try:
        value = json.loads(stored) if isinstance(stored, str) else stored
        if value is None:
            return {}
        out: dict[str, Any] = {}
        for key, run in value.items():
            if key in _RUN_MARKS:
                date.fromisoformat(run)
            else:
                days, tries, last = run
                if key not in _RUN_KINDS or not all(type(n) is int and 0 <= n < 10**9 for n in (days, tries)):
                    raise ValueError
                date.fromisoformat(last)
            out[key] = run
        return out
    except Exception:  # noqa: BLE001 — any shape at all
        if house_key not in _BAD_RUNS_LOGGED and len(_BAD_RUNS_LOGGED) < 1024:
            _BAD_RUNS_LOGGED.add(house_key)
            log.warning("Friend Houses: a friendship's count of failed tries is damaged; it starts again")
        return {}


def _count(runs: dict[str, Any], kind: str, today: date) -> None:
    """One more failure of ``kind`` today: only days in a row add up."""
    run = runs.get(kind)
    since = (today - date.fromisoformat(run[2])).days if run else None
    if since == 0:
        runs[kind] = [run[0], run[1] + 1, run[2]]
    elif since == 1:
        runs[kind] = [run[0] + 1, run[1] + 1, today.isoformat()]
    elif since != -1:  # no run yet, or a day was missed
        runs[kind] = [1, 1, today.isoformat()]
    # -1: a clock that stepped back over midnight; it counts nothing


async def note_attempt(s: Any, house_key: bytes, kind: str) -> None:
    """What one real try of an unconfirmed friendship showed: ``refused``,
    ``silent`` (no descriptor), ``orphan`` (nothing left to send), or
    ``there`` (their house answers and isn't saying no). A give-up takes days
    IN A ROW of one kind: a day their house was there counts for neither, a
    day it refused doesn't count as silent. A silent night leaves a run of
    refusals alone."""
    row = (await s.execute(text(
        "SELECT id, give_up_runs, CAST(now() AS date) FROM friend_houses_friends "
        "WHERE house_key = :h AND unconfirmed_since IS NOT NULL FOR NO KEY UPDATE"), {"h": house_key})).first()
    if row is None:
        return
    runs, today = _runs(row[1], house_key), row[2]
    day = today.isoformat()
    if kind == "there":
        runs.pop("refused", None)
        runs.pop("silent", None)
        runs["there"] = day
    elif kind == "refused":
        runs.pop("silent", None)
        runs["heard"] = day
        if runs.get("there") != day:
            _count(runs, kind, today)
    elif kind != "silent" or day not in (runs.get("there"), runs.get("heard")):
        _count(runs, kind, today)
    await s.execute(text("UPDATE friend_houses_friends SET give_up_runs = CAST(:r AS jsonb) WHERE id = :i"),
                    {"r": json.dumps(runs), "i": row[0]})


#: While a request of theirs waits for an answer here they are clearly
#: reachable and asking: nothing is given up.
_NOT_ASKING = ("NOT EXISTS (SELECT 1 FROM friend_houses_requests w WHERE w.direction = 'in' "
               "AND w.state = 'waiting' AND w.expires_at > now() AND w.house_key = friend_houses_friends.house_key)")


def not_completed_words(name: str) -> str:
    return (f"The friendship with {name} wasn't completed, so they're no longer in your friends: their house "
            "never confirmed it. They may have taken the request back, it may have expired, or their house has "
            "been out of reach for weeks. To try again, make them a new friend file.")


async def give_up(house_key: bytes) -> bool:
    """Stop listing a house that never confirmed the friendship, when one
    kind of failure (:func:`note_attempt`) has gone on long enough. Its house is
    sent the removal notice in case it does list this one. True when it was
    given up."""
    async with _db() as s:
        row = (await s.execute(text(
            "SELECT id, local_name, give_up_runs FROM friend_houses_friends "
            f"WHERE house_key = :h AND {_UNCONFIRMED} AND {_NOT_ASKING}"), {"h": house_key})).first()
    if row is None:
        return False
    limit = {"refused": (GIVE_UP_REFUSED_DAYS, GIVE_UP_REFUSED_TRIES),
             "silent": (GIVE_UP_SILENT_DAYS, GIVE_UP_SILENT_TRIES),
             "orphan": (GIVE_UP_ORPHAN_DAYS, 1)}
    runs = _runs(row[2], house_key)
    if not any(runs[kind][0] >= days and runs[kind][1] >= tries
               for kind, (days, tries) in limit.items() if kind in runs):
        return False
    try:
        # keep_waiting: a request of theirs that came in meanwhile stays.
        if not await drop_friend(row[0], tell=True, keep_waiting=True, only_unconfirmed=True):
            return False
    except FriendingError as e:  # busy: the next pass tries again
        log.info("Friend Houses: an unconfirmed friendship isn't given up yet (%s)", e)
        return False
    async with _db() as s:
        await _set_notice(s, {"kind": "not_completed", "text": not_completed_words(row[1]),
                              "at": datetime.now(timezone.utc).isoformat()})
    log.warning("Friend Houses: the friendship with %s was never confirmed there; given up", row[1])
    return True


async def give_up_orphans() -> None:
    """Unconfirmed friendships with no accept left to send (a repeat request
    replaced it): each day this house is up counts."""
    async with _db() as s:
        houses = [bytes(r[0]) for r in await s.execute(text(
            f"SELECT house_key FROM friend_houses_friends WHERE {_UNCONFIRMED} AND {_NOT_ASKING} "
            "AND NOT EXISTS (SELECT 1 FROM friend_houses_requests r WHERE r.direction = 'in' "
            "AND r.state = 'accepted' AND r.house_key = friend_houses_friends.house_key)"))]
    for house in houses:
        async with _db() as s:
            await note_attempt(s, house, "orphan")
        await give_up(house)


#: How recently a call to another house proves this house's Tor works.
TOR_PROOF_SEC = 3600.0


async def _our_tor_works(house_key: bytes) -> bool:
    """Asked before "their address has no descriptor" is counted against
    them: a call to another friend got through lately, or one of this
    house's own onions can be looked up now."""
    if fc.reached_other(house_key, within=TOR_PROOF_SEC):
        return True
    service = _service()
    for key in service.shard_onions().values():
        return await fc.reaches_own_onion(service.socks_path(), fid.onion_address(key))
    return False


async def deliver_accept(row: dict[str, Any]) -> bool:
    """Tell the asking house it was accepted. True when it arrived."""
    keys = fid.load()
    statement = fid.AddressStatement.parse(row["statement"] or b"")
    if statement is None:
        return False
    # The new friend hears this house's address on the shard it is on.
    async with _db() as s:
        friend_row = await store.friend_by_house(s, statement.house_key)
    hello = await _service().hello_for(friend_row if friend_row is not None else row)
    if keys is None or hello is None or row["reach_gift"] is None:
        return False
    friend = fs.Friend(statement.house_key, statement.session_key)
    began = time.monotonic()
    stage = "connecting"   # for the log line of a failed try (retest 11: one went unexplained)
    sess = None
    try:
        sess = await fc.open_session(_service().socks_path(), onion=statement.onion, keys=keys,
                                     me=hello, friend=friend)
        try:
            stage = f"connected after {time.monotonic() - began:.1f} s, sending the accept"
            await sess.send(fs.Kind.ACCEPT, row["reach_gift"])
            stage = f"accept sent after {time.monotonic() - began:.1f} s, waiting for its answer"
            kind, _ = await sess.recv(timeout=60)
            if kind is fs.Kind.ACCEPT_NO:
                raise fs.AcceptRefused("their house won't have it")
            if kind is not fs.Kind.ACCEPT_OK:
                raise fs.SessionRefused("no confirmation")
        finally:
            await sess.close()
    except (fc.Unreachable, fs.SessionRefused) as e:
        async with _db() as s:
            await store.update_request(s, row["id"], attempts=row["attempts"] + 1,
                                       last_error=str(e)[:200])
        _unreached(row["id"], f"{e}; {stage}; {time.monotonic() - began:.1f} s in all", what="an accept")
        outcome = None
        if isinstance(e, (fs.AcceptRefused, fc.Shut)):
            outcome = "refused"
        elif isinstance(e, fc.Gone):
            if await _our_tor_works(statement.house_key):
                outcome = "silent"
        elif (sess is not None or fc.reached_since(statement.house_key, began)
                or getattr(e, "code", None) in fc.STILL_THERE):
            outcome = "there"
        if outcome is not None:  # anything else is ours, or says nothing about them
            async with _db() as s:
                await note_attempt(s, statement.house_key, outcome)
            await give_up(statement.house_key)
        return False
    _reached(row["id"])
    await confirmed(statement.house_key)  # the friend row, then (below) the request's
    async with _db() as s:
        await store.delete_request(s, row["id"])  # the gift is gone with it
        friend_row = await store.friend_by_house(s, statement.house_key)
    log.info("Friend Houses: the accept reached the new friend")
    if friend_row is not None:
        _caps_soon(friend_row.id, delay=CAPS_AFTER_ACCEPT_SEC)
    return True


#: The accepting house's CAPS waits this long after its accept arrived, so
#: the asking house has made it a friend in its listener first.
CAPS_AFTER_ACCEPT_SEC = 10.0


def _caps_soon(friend_id: str, *, delay: float = 0.0) -> None:
    """This house's CAPS (with its feature words) to a brand-new friend now,
    not at the next 5-minute pass (Testing r20: the word took 42 s to 4
    minutes, and a removal in those first minutes sent nothing)."""
    from domovoi.friend_houses import plugin_sender

    async def go() -> None:
        if delay:
            await asyncio.sleep(delay)
        plugin_sender.wake(friend_id)

    try:
        _service().spawn(go(), "friend-houses-caps-new-friend")
    except Exception:  # noqa: BLE001 — the 5-minute pass sends it
        pass


# ─── 5. accepted (house B) ────────────────────────────────────────────────


class _Verdict(enum.Enum):
    """:func:`on_accepted`'s "this house won't have it" (falsy: not stored)."""

    DECLINED = "declined"

    def __bool__(self) -> bool:
        return False


DECLINED = _Verdict.DECLINED


async def on_accepted(event: dict[str, Any], settled: Any = None) -> Any:
    """The listener's ``accepted`` event: the house B asked has accepted.
    True when it is settled (made a friend, or a repeat of one): the listener
    then sends ACCEPT_OK. :data:`DECLINED` for one this house won't have
    (blocked, taken back, expired, matching no request): the listener says
    ACCEPT_NO, and the accepting house gives the friendship up after a few
    days of that (:func:`give_up`). False, or an exception: nothing is
    answered and it is sent again.
    ``settled`` (async, optional) is awaited once the new friend is
    committed, before Tor's reconcile, which can take longer than the
    listener waits for the answer."""
    try:
        statement = fid.AddressStatement.parse(bytes.fromhex(event["statement"]))
        gift = bytes.fromhex(event["reach_private"])
    except (KeyError, ValueError, TypeError):
        log.warning("Friend Houses: a malformed accept event was dropped")
        return True
    if statement is None or len(gift) != 32:
        log.warning("Friend Houses: an accept with a bad statement or key was dropped")
        return True
    from domovoi.friend_houses import blocking

    if await blocking.is_blocked(statement.house_key):
        log.info("Friend Houses: an accept from a blocked house was dropped")
        return DECLINED
    async with _db() as s:
        # The state row, then our request's row (accept's order): a request
        # taken back meanwhile makes no friend.
        await store.lock_places(s)
        if await blocking.blocked_in(s, statement.house_key):
            return DECLINED  # blocked while this waited for the lock
        await s.execute(text("SELECT 1 FROM friend_houses_requests WHERE direction = 'out' "
                             "AND house_key = :h FOR UPDATE"), {"h": statement.house_key})
        existing = await store.friend_by_house(s, statement.house_key)
        if existing is not None:
            return True  # a repeat accept (our ACCEPT_OK was lost): already friends
        row = await store.request_by_house(s, "out", statement.house_key)
        if row is not None and row["expires_at"].timestamp() <= time.time():
            row = None  # expired: it never becomes a friendship
        if row is not None and row["state"] == "unsent" and row["session_key"] == statement.session_key:
            # Our own request is still being sent: the other house saw it and
            # accepted before deliver_request recorded it as sent (retest 6:
            # an accept 0.4 s after the request was seen came about 26 s
            # before that, was dropped as matching nothing and answered
            # "stored", and this house never listed the friend). Not settled:
            # the accepting house sends it again, by then onto a sent request.
            log.info("Friend Houses: an accept came before this house finished sending its "
                     "request; it will be sent again")
            return False
        if row is None or row["state"] != "sent" or row["session_key"] != statement.session_key:
            log.info("Friend Houses: an accept that matches no request was not taken")
            return DECLINED
        name = row["local_name"] or row["their_name"] or "A friend house"
        if await store.address_clash(s, statement.house_key, statement.onion_key, statement.session_key):
            # Not "stored": the accepting house keeps trying, and its page
            # shows the friendship isn't made yet (R8M-FRIEND-6).
            log.warning("Friend Houses: an accept naming another friend's address was not taken")
            return False
        # The key given to that house sits on the request's shard, and the
        # request's statement named that shard's onion: the friend stays there.
        shard = await store.assign_shard(s, preferred=row["shard"], except_request=row["id"])
        await store.insert_friend(
            s, id=_new_id("f"), house_key=statement.house_key, session_key=statement.session_key,
            onion_key=statement.onion_key, statement=statement.to_bytes(),
            statement_at=statement.issued_at, reach_public=row["reach_public"],
            reach_private=gift, local_name=name, code=row["code"], added_by="accepted", shard=shard)
        if shard != row["shard"]:
            # Never in practice (the place was held): if it happens the friend
            # knows the other address, so it is told this one.
            await s.execute(text("UPDATE friend_houses_friends SET announce_needed = TRUE "
                                 "WHERE house_key = :h"), {"h": statement.house_key})
        await store.delete_requests_for(s, statement.house_key)  # both directions (R6 FH-11)
        new_id = (await store.friend_by_house(s, statement.house_key)).id
    if settled is not None:
        await settled()
    await _new_friend(name)
    from domovoi.friend_houses import back_lookup

    back_lookup.note_friend_added(statement.house_key)
    back_lookup.note_readd(statement.house_key)
    await _service().reconcile()
    _caps_soon(new_id)
    return True


# ─── friends ──────────────────────────────────────────────────────────────


async def _new_friend(name: str) -> None:
    """Every new friend is announced aloud and logged (owner decision 13),
    so an addition nobody in the house made can't go unnoticed (finding 3).
    The dashboard and the phones also show it for a week (the status's
    ``changes``), and during the house's quiet hours the announcement waits
    for them to end instead of being dropped (audit R6 FH-8)."""
    log.warning("Friend Houses: %s is now a friend house", name)
    from domovoi.friend_houses import messages

    said = messages.safe_name(name, await messages.wake_phrases())
    await announce(f"{said} is now a Friend House.")
    try:  # "ask <the new friend> …" works at once, not after the names' minute
        from domovoi.handlers import friend_houses as voice

        await voice.refresh_names()
    except Exception as e:  # noqa: BLE001 — the voice patterns catch up within a minute
        log.debug("Friend Houses: friend names not refreshed: %s", e)


HELD_MAX = 20  # announcements waiting for quiet hours to end


def _house_quiet_now() -> bool:
    from domovoi import quiet_hours

    hours = quiet_hours.house_hours()
    return hours is not None and quiet_hours.in_window(quiet_hours._local_now(), *hours)


async def announce(text: str) -> None:
    """A trust change said aloud in the rooms: now, or (in the house's
    quiet hours) as soon as they end. Never dropped: when no room was
    reached, it waits and is tried again too."""
    if _house_quiet_now():
        await _hold([text])
        log.info("Friend Houses: quiet hours; the announcement waits for them to end")
        return
    if not await _speak(text):
        await _hold([text])


async def _hold(texts: list[str]) -> None:
    async with _db() as s:
        await store.update_setting(
            s, "held_announcements",
            lambda old: (list(old or []) + [t[:200] for t in texts])[-HELD_MAX:])


async def _speak(text: str) -> bool:
    """Whether at least one room said it."""
    try:
        from domovoi.sdk.speech import SpeechAPI
        from domovoi.speech_sanitize import sanitize_for_speech

        return bool(await SpeechAPI("core").announce(None, sanitize_for_speech(text)))
    except Exception as e:  # noqa: BLE001 — the log line and the status are the record
        log.info("Friend Houses: an announcement failed: %s", e)
        return False


async def announce_held() -> int:
    """Say what waited for quiet hours (run by the service's retry loop):
    the messages each room held back, as its own quiet hours end
    (messages.say_held), then the trust changes, once the house's end."""
    from domovoi.friend_houses import messages

    try:
        await messages.say_held()
    except Exception:  # noqa: BLE001 — tried again on the next pass
        log.exception("Friend Houses: saying held messages failed")
    if _house_quiet_now():
        return 0
    held: list[Any] = []

    def take(old: Any) -> list[Any]:
        held.extend(old or [])
        return []

    async with _db() as s:
        if not (await store.household_settings(s)).get("held_announcements"):
            return 0
        await store.update_setting(s, "held_announcements", take)
    unsaid = [str(t) for t in held if not await _speak(str(t))]
    if unsaid:
        await _hold(unsaid)  # no room reached: tried again on the next pass
    return len(held) - len(unsaid)


async def recent_changes(days: int = 7) -> list[dict[str, Any]]:
    """Trust changes of the last week, newest first, for the dashboard's
    and the phones' notice: new friends, lists shared with a friend, and
    friends an admin turned "Apps with this friend" on for (§6.11)."""
    async with _db() as s:
        rows = (await s.execute(text(
            "SELECT 'friend' AS kind, local_name, NULL AS list, added_at FROM friend_houses_friends "
            "WHERE added_at > now() - make_interval(days => :d) "
            "UNION ALL SELECT 'apps', local_name, NULL, apps_on_at FROM friend_houses_friends "
            "WHERE apps_on AND state = 'active' AND apps_on_at > now() - make_interval(days => :d) "
            "UNION ALL SELECT 'shared_list', f.local_name, sp.title, sp.created_at "
            "FROM friend_houses_spaces sp JOIN friend_houses_friends f ON f.id = sp.friend_id "
            "WHERE sp.origin = 'us' AND sp.state = 'active' AND sp.kind = 'list' "
            "AND sp.created_at > now() - make_interval(days => :d) "
            "ORDER BY 4 DESC LIMIT 20"), {"d": days})).all()
    return [{"kind": r[0], "friend": r[1], "list": r[2], "at": r[3].isoformat()} for r in rows]


async def list_friends() -> list[dict[str, Any]]:
    """The friends. ``protection`` (1.6.0, PQ-HYBRID 8): null, or the
    friend's future-proof state for its card (the badge, an admin's
    allowance, or "Can't connect safely"), with its words."""
    from domovoi.friend_houses import hybrid

    async with _db() as s:
        rows = await store.active_friends(s)
        pins = await hybrid.all_friends_pq(s)
        unconfirmed = {bytes(r[0]) for r in await s.execute(text(
            f"SELECT house_key FROM friend_houses_friends WHERE {_UNCONFIRMED} AND EXISTS ("
            "SELECT 1 FROM friend_houses_requests r WHERE r.direction = 'in' AND r.state = 'accepted' "
            "AND r.house_key = friend_houses_friends.house_key)"))}
    by_house = {p.house_key: p for p in pins.values()}
    ready = _pq_ready()
    return [{"id": f.id, "name": f.local_name, "fingerprint": fid.fingerprint(f.house_key),
             "house": f.house_key.hex(), "alert": f.alert, **presence.view(f.last_seen_at),
             "code": f.code, "verified": f.verified_at is not None,
             "added_at": f.added_at.isoformat() if f.added_at else None, "close": f.close,
             "protection": hybrid.card(by_house.get(f.house_key), ready=ready),
             # Accepted here, and their house hasn't confirmed it yet (give_up).
             "unconfirmed": f.house_key in unconfirmed} for f in rows]


async def shards_view() -> list[dict[str, Any]]:
    """This house's hidden addresses, for an admin's detail only (the
    friends list is read by the whole household, so it never carries
    these): ``[{"shard", "onion", "friends", "size", "moving"}]``. ``onion`` is the
    address Tor runs now, or None while that one isn't running (an empty
    address is kept but not served). Shard 0 is always listed."""
    from domovoi.friend_houses import service

    async with _db() as s:
        counts = await store.shard_summary(s)
        leaving = await store.shard_moving(s)
    onions = service.shard_onions()
    numbers = sorted({0} | set(counts) | set(onions) | set(leaving))
    # ``moving``: friends being moved off this address (they hold a key on it
    # until they have called in on their new one; shard_move.py).
    return [{"shard": n, "onion": fid.onion_address(onions[n]) if n in onions else None,
             "friends": counts.get(n, 0), "size": limits.SHARD_SIZE, "moving": leaving.get(n, 0)}
            for n in numbers]


async def friend_limits() -> dict[str, Any]:
    """What the friends list says about the limits: ``close_max``,
    ``friend_count`` (friends, requests sent and friend files out),
    ``friend_max`` and ``close_note`` (the one-time note after an update
    that had more than 8 friends)."""
    async with _db() as s:
        most = await store.friend_max(s)
        return {"close_max": limits.CLOSE_MAX, "friend_count": await store.friend_count(s),
                "friend_max": most, "friend_full_words": limits.friends_full_words(most),
                "close_note": await store.close_note(s)}


async def set_close(friend_id: str, close: bool) -> str:
    """Make a friend close or not: "ok", "unknown" or "full" (see
    :func:`store.set_close`)."""
    async with _db() as s:
        return await store.set_close(s, friend_id, close)


async def dismiss_close_note() -> None:
    async with _db() as s:
        await store.clear_close_note(s)


async def list_requests() -> list[dict[str, Any]]:
    async with _db() as s:
        rows = await store.requests(s)
        friends = {f.house_key for f in await store.active_friends(s)}
        unconfirmed = {bytes(r[0]) for r in await s.execute(text(
            f"SELECT house_key FROM friend_houses_friends WHERE {_UNCONFIRMED}"))}
    return [{"id": r["id"], "direction": r["direction"], "state": r["state"],
             "their_name": r["their_name"], "name": r["local_name"],
             "fingerprint": fid.fingerprint(r["house_key"]), "code": r["code"],
             "created_at": r["created_at"].isoformat(), "expires_at": r["expires_at"].isoformat(),
             "trying": r["direction"] == "out" and r["state"] == "unsent"
             and bool(r["friend_file"]) and r["last_error"] != ff.OLD_FILE,
             "last_error": r["last_error"],
             # A house already listed here asks again: its side doesn't have
             # the friendship, and accepting this one completes it.
             "again": r["direction"] == "in" and r["state"] == "waiting" and r["house_key"] in friends,
             # Declining it also takes them off the list (decline).
             "unconfirmed": r["direction"] == "in" and r["house_key"] in unconfirmed}
            for r in rows]


async def mark_verified(friend_id: str) -> bool:
    async with _db() as s:
        return await store.mark_verified(s, friend_id)


async def rename(friend_id: str, local_name: str) -> bool:
    async with _db() as s:
        return await store.rename_friend(s, friend_id, _local_name(local_name))


async def unfriend(friend_id: str) -> bool:
    """Remove a friend. In one transaction its shares end, it is dropped and
    the "removed you" notice for its house is queued (owner, 2026-12-08:
    goodbye.py), which ends that house's shares too. The listener refuses it
    from the next connection; Tor's key is withdrawn at the next (batched)
    reload."""
    return await drop_friend(friend_id, tell=True)


async def _remove_friend(s: Any, friend_id: str, *,
                         keep_request: str | None = None, keep_waiting: bool = False
                         ) -> tuple[Any, list[tuple[str, str]], list[bytes]]:
    """In the caller's transaction (which closed the gate): the friend and
    what hangs on it go, its shares ended first. ``keep_request``: a request
    of that house to keep, the one being accepted in its place. Returns the
    friend's row (None: there is no such friend), the closed plugin pairs and
    the ended shares (for :func:`_after_removed`, once committed)."""
    from domovoi.friend_houses import plugin_mail, shares

    # The row is deleted below: lock it FOR UPDATE first, so the delete is
    # never an upgrade (plugin_mail's lock order).
    await plugin_mail.lock_friend_for_delete(s, friend_id)
    row = await store.friend(s, friend_id)
    if row is None:
        return None, [], []
    # Its photo and file shares end and albums become ordinary ones, here so
    # a removal that fails leaves them as they were.
    ended = await shares.end_for_removal(s, friend_id)
    # Apps with friends (§6.9): the closure in the same transaction; the
    # friend row's delete then cascades to its pairs, mail and sender.
    pairs = await plugin_mail.close_pairs(s, friend_id=friend_id)
    if not await store.delete_friend(s, friend_id):
        return None, pairs, ended
    # An accept still waiting to be delivered goes too (R6 FH-11).
    # ``keep_waiting``: the removal is about the friendship that was, not a
    # request made since (theirs waiting here, or one of ours under way).
    await store.delete_requests_for(s, row.house_key, keep=keep_request,
                                    only=("accepted",) if keep_waiting else None)
    return row, pairs, ended


async def _note_removed(s: Any, row: Any, *tags: bytes) -> None:
    """The ended friendship's tag is remembered, so a late notice for it is
    told from one for a later friendship (goodbye.on_event)."""
    from domovoi.friend_houses import goodbye, identity

    keys = identity.load()
    if keys is not None:
        await goodbye.note_ended(s, row.house_key, goodbye.tag_for(row, keys.house_key), *tags)


async def _after_removed(friend_id: str, row: Any, pairs: list[tuple[str, str]],
                         ended: list[bytes]) -> None:
    """What follows a removal that committed."""
    from domovoi.friend_houses import direct_service, messages, plugin_mail, shares

    shares.clear_ended(ended)
    await plugin_mail.after_close(pairs)
    # Fast transfer's and the outbox's memory of this friendship go with it,
    # so a re-friend starts clean (Testing r24).
    direct_service.forget_friend(friend_id)
    messages.forget_house(row.house_key)


async def drop_friend(friend_id: str, *, removed_by_them: bool = False, reconcile_after: float = 0.0,
                      tell: bool = False, ended_tags: tuple[bytes, ...] = (), keep_waiting: bool = False,
                      only_unconfirmed: bool = False) -> bool:
    """The friend goes from this house (a removal here, or the friend's own
    notice that it removed this house). What already arrived stays.
    ``tell``: the removal notice (goodbye.py) is queued in the same
    transaction, so the other house hears of it exactly when the friend is
    gone here. ``only_unconfirmed`` (a give-up): nothing happens if the
    friendship has been confirmed, or they have asked again, meanwhile."""
    from domovoi.friend_houses import goodbye, messages, plugin_mail

    async def remove() -> tuple[Any, list[tuple[str, str]], list[bytes], bool | None]:
        queued: bool | None = False
        async with _db() as s:
            notice = None
            await store.close_gate(s)
            if tell:
                await plugin_mail.lock_friend_to_remove(s, friend_id)
            # Looked at again with the row locked: a confirmation that landed
            # since the decision wins (it updates this row, so it is either
            # seen here or waits).
            if only_unconfirmed and (await s.execute(text(
                    "SELECT 1 FROM friend_houses_friends "
                    f"WHERE id = :i AND {_UNCONFIRMED} AND {_NOT_ASKING} FOR UPDATE"),
                    {"i": friend_id})).first() is None:
                return None, [], [], False
            if tell:
                notice = await goodbye.prepare(s, friend_id)  # read while it is a friend
            row, pairs, ended = await _remove_friend(s, friend_id,
                                                     keep_waiting=keep_waiting or removed_by_them)
            if row is not None:
                await _note_removed(s, row, *ended_tags)
                if notice is not None:
                    try:
                        queued = await goodbye.store_notice(s, notice)
                    except messages.MessageError as e:  # Friend Houses never ran: no notice can exist
                        log.warning("Friend Houses: no removal notice could be made (%s)", e)
        return row, pairs, ended, queued

    try:
        row, pairs, ended, queued = await plugin_mail.retry_transient(remove)
    except store.GateBusy as e:
        raise FriendingError(f"{e} Nothing was changed; try again in a moment.") from e
    except Exception as e:
        # A fault in the database (or a bug) while the notice or the removal
        # was written: rolled back whole.
        log.exception("Friend Houses: removing a friend failed")
        raise FriendingError("Couldn't remove that house, so nothing changed. Try again.") from e
    done = row is not None
    if done:
        log.warning("Friend Houses: a friend house was removed%s", " (by its own choice)" if removed_by_them else "")
        await _after_removed(friend_id, row, pairs, ended)
        # The listener's files were rewritten just above (it refuses the
        # friend from its next frame); Tor's key goes with a reconcile in the
        # background. A removal never waits on one (Testing r22: a reconcile
        # waits up to a minute to batch Tor reloads, or on a slow listener
        # restart, and the removal took 17-67 s). After a notice from them
        # it waits a moment more, so the ack leaves first (r20).
        async def later() -> None:
            if reconcile_after > 0:
                await asyncio.sleep(reconcile_after)
            await _service().reconcile()

        _service().spawn(later(), "friend-houses-reconcile-after-removal")
    # The notice (or, removed before its CAPS came, this house's CAPS so it
    # answers with its word) goes in the background: the removal returns at
    # once (Testing r21: ~2 minutes for an unreachable friend). Its keys
    # stay with the queued notice, so it can still be reached.
    if queued:
        _service().spawn(goodbye.send_now(row.house_key), "friend-houses-goodbye-send")
    elif queued is None:
        _service().spawn(goodbye.say_caps(row.house_key), "friend-houses-goodbye-caps")
    return done


# ─── retries ──────────────────────────────────────────────────────────────


_DELIVERING = {"lock": None, "again": False}

#: A request or accept that couldn't reach the other house goes again on its
#: own ladder, not only at the 5-minute pass: +30, +60, +120 s, then every
#: 120 s, for about 11 minutes in all; after that the 5-minute pass takes
#: it. Per request row. (Testing r25 M2: Tor reloads or restarts around an
#: accept, and the friendship showed ~5.5 min later; retest 9: a new
#: house's pairing address took ~4.5 min to be reachable, and the request
#: then waited for the next 5-minute pass, 304 s in all.) Every try is one
#: deliver_pending pass under its lock, so dials never stack: a try asked
#: for while a pass (or a 180 s dial) runs makes that pass go once more.
RETRY_LADDER_SEC: tuple[float, ...] = (30.0, 60.0, 120.0, 120.0, 120.0, 120.0, 120.0)
QUICK_RETRY_SEC: tuple[float, ...] = RETRY_LADDER_SEC
_QUICK_FAILS: dict[str, int] = {}
_QUICK: dict[str, asyncio.Task] = {}

#: How long one try of a REQUEST (its dial to the other house's pairing
#: address) may dial before it counts as a failed try and the ladder above
#: takes over: 45 s, then 90 s, then the full dial. Escalating, so a slow
#: but working rendezvous on a slow Tor is not cut short on every try. A
#: cut-short try is a time-out of this house's own (not one of Tor's), so it
#: never counts toward "Tor looks stuck"; it does give the next try a new
#: circuit (connect.fresh_route). An ACCEPT's dial is never cut: it goes to
#: the friend's house onion, which back_lookup watches, and cutting it would
#: hide the restart signal a locked-out lookup needs (Security, push B;
#: design-notes/1.6.0/READD-RESTART.md covers the accept side).
DIAL_TRY_SEC: tuple[float, ...] = (45.0, 90.0, fc.CONNECT_TIMEOUT_SEC)


def try_timeout(row_id: str) -> float:
    """This try's dial limit, by how many tries of the row failed so far."""
    n = _QUICK_FAILS.get(row_id, 0)
    return DIAL_TRY_SEC[min(n, len(DIAL_TRY_SEC) - 1)]


def _reached(row_id: str) -> None:
    _QUICK_FAILS.pop(row_id, None)
    task = _QUICK.pop(row_id, None)
    if task is not None and not task.done() and task is not asyncio.current_task():
        task.cancel()


_WHY_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 .,;:'()-")


#: connect.dial's refusal while this house's DFH2 readiness is still unknown.
NOT_READY_FOR_DFH2 = "this house isn't ready for DFH2 yet"


def _why_words(why: str) -> str:
    """A failure's reason for the log. Every reason that reaches it is this
    house's own wording (the Unreachable, SessionRefused and PairingRefused
    texts in connect, session and pairing are fixed strings, a local SOCKS
    code number or a local frame kind's name; none carries what the other
    house sent). As a backstop it is cut to plain ASCII letters, digits and
    a few marks, 160 of them: no newline or control character gets through."""
    return "".join(c for c in why if c in _WHY_CHARS)[:160] or "no reason given"


def _unreached(row_id: str, why: str = "", *, what: str = "a request or accept") -> None:
    """One more failed try for this request or accept: the next pass at
    the next quick-retry time, while there is one. The log says why
    (retest 11: a first accept failed with no reason anywhere once its row
    was gone)."""
    n = _QUICK_FAILS.get(row_id, 0)
    _QUICK_FAILS[row_id] = n + 1
    if n >= len(QUICK_RETRY_SEC):
        log.info("Friend Houses: %s didn't get through (%s); the regular pass tries it again",
                 what, _why_words(why))
        return
    old = _QUICK.get(row_id)
    if old is not None and not old.done():
        log.info("Friend Houses: %s didn't get through (%s); a try is already due", what, _why_words(why))
        return

    if why.startswith(NOT_READY_FOR_DFH2):
        # Retest 13: this try goes again when this house speaks DFH2
        # (service._pq_changed), usually within seconds; the timer is the
        # latest it waits. Saying only "in 30 s" read as a 30 s wait.
        log.info("Friend Houses: %s didn't get through (%s); it will be tried again as soon as this house "
                 "speaks DFH2, at the latest in %d s", what, _why_words(why), int(QUICK_RETRY_SEC[n]))
    else:
        log.info("Friend Houses: %s didn't get through (%s); it will be tried again in %d s",
                 what, _why_words(why), int(QUICK_RETRY_SEC[n]))

    async def later() -> None:
        await asyncio.sleep(QUICK_RETRY_SEC[n])
        if _QUICK.get(row_id) is asyncio.current_task():
            _QUICK.pop(row_id, None)
        _service().schedule_deliveries()

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    task = _service().spawn(later(), "friend-houses-deliver-soon")
    if isinstance(task, asyncio.Task):
        _QUICK[row_id] = task


async def deliver_pending() -> None:
    """One pass: send unsent requests, deliver unsent accepts, drop expired.
    Never two at once (Testing r21, F-9: the import's pass and the retry
    pass both asked the same friend file; both pairings completed at the
    other house's listener, which kept the first code, while this house
    kept the code of whichever finished last, and the two houses' codes
    differed). A pass asked for while one runs runs once more after it."""
    lock = _DELIVERING["lock"]
    if lock is None:
        lock = _DELIVERING["lock"] = asyncio.Lock()
    if lock.locked():
        _DELIVERING["again"] = True
        return
    async with lock:
        while True:
            _DELIVERING["again"] = False
            await _deliver_pending_once()
            if not _DELIVERING["again"]:
                break


async def _deliver_pending_once() -> None:
    async with _db() as s:
        dropped = await store.drop_expired(s)
        outgoing = await store.requests(s, direction="out", states=("unsent",))
        accepts = await store.requests(s, direction="in", states=("accepted",))
    # Before any dial: a pass cut short by its deadline still closes the way
    # in of what expired, and finishes what is due.
    if dropped:
        await _service().apply_soon()
    await give_up_orphans()
    from domovoi.friend_houses import blocking

    await blocking.finish_blocks()
    for row in outgoing:
        if row["friend_file"]:  # none: stopped (see deliver_request)
            await deliver_request(row)
    for row in accepts:
        await deliver_accept(row)


async def on_event(event: dict[str, Any]) -> None:
    kind = event.get("event")
    try:
        if kind == "request":
            await on_request(event)
        elif kind == "accepted":
            await on_accepted(event)  # the service answers these itself (_accept_and_answer)
        elif kind == "invite_closed":
            await on_invite_closed(event)
        elif kind == "try_used":
            await on_try_used(event)
    except Exception:  # noqa: BLE001 — one bad event never stops the others
        log.exception("Friend Houses: handling a %s event failed", kind)


__all__ = ["FriendingError", "accept", "cancel_invite", "decline", "deliver_pending",
           "list_friends", "list_invites", "list_requests", "make_invite", "mark_verified",
           "on_event", "preview", "rename", "send_request", "unfriend"]

