"""Moving friends off an over-full hidden address (FRIEND-SHARDS, shard_move.py).

A house that reached 1.6.0 with more than SHARD_SIZE friends has them all on
shard 0. The mover gives a few at a time another address as an ordinary
address change: the friend's key is on BOTH addresses, every call carries the
NEW address's statement, the listener answers the friend with the new
statement even on the old socket, and the move finishes only when the friend
calls in on the new address's socket (or, bounded, a week after it was told).

Not here: whether real Tor serves both addresses and reloads well meanwhile
(Testing's real-Tor run).
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from domovoi.friend_houses import blocking
from domovoi.friend_houses import connect as fc
from domovoi.friend_houses import friending as fr
from domovoi.friend_houses import goodbye
from domovoi.friend_houses import identity as fid
from domovoi.friend_houses import limits
from domovoi.friend_houses import listener as fl
from domovoi.friend_houses import plugin_wire, presence, shard_move
from domovoi.friend_houses import service as svc
from domovoi.friend_houses import session as fs
from domovoi.friend_houses import store
from domovoi.friend_houses import tor_config as tc
from domovoi.tests.conftest import requires_db
from domovoi.tests.friend_houses_testkit import no_tasks_left_behind  # noqa: F401  (autouse)
from domovoi.tests.test_friend_houses_shards import (  # noqa: F401  (fixtures and helpers)
    EPOCH, ONIONS, _hello_files, dbhouse, dials)
from domovoi.tests.waiting import Served


@pytest.fixture
def mover(dbhouse, monkeypatch):
    """The mover with a service stand-in that records reconciles and answers
    ``hello_for`` for real (the shard's own statement)."""
    calls: list[str] = []
    fake = SimpleNamespace(hello_for=svc.hello_for, hello_pq_for=svc.hello_pq_for,
                           schedule_reconcile=lambda: calls.append("reconcile"),
                           tell_moved_soon=lambda: calls.append("tell"),
                           socks_path=lambda: dbhouse.tmp / "socks")
    monkeypatch.setattr(shard_move, "_service", lambda: fake)
    monkeypatch.setattr(presence, "_service", lambda: fake)
    presence.NUDGED.clear()
    monkeypatch.setattr(fid, "valid_onion_key", lambda k: True)   # the fixtures' onions are made up
    for held in (presence.PENDING, presence._HELD_AT, presence._TRIED_AT):
        held.clear()
    dbhouse.reconciles = calls
    dbhouse.friends = {}
    return dbhouse


async def _put(h, n: int, shard: int = 0, *, close: bool = False, seen: int | None = None) -> fid.HouseKeys:
    """Friend ``f<n>`` on ``shard`` (a house of its own)."""
    keys = fid.create(h.tmp / f"friend{n}" / "house-keys.json")
    onion = bytes([0xB0 + n]) * 32
    async with fr._db() as s:
        await store.insert_friend(
            s, id=f"f{n}", house_key=keys.house_key, session_key=keys.session_key, onion_key=onion,
            statement=keys.address_statement(onion, 100).to_bytes(), statement_at=100,
            reach_public=bytes([n]) * 32, reach_private=bytes([n + 10]) * 32, local_name=f"House {n}",
            code="1234", added_by="t", shard=shard)
        await s.execute(text("UPDATE friend_houses_friends SET close = :c, last_seen_at = "
                             "now() - make_interval(secs => :ago) WHERE id = :i"),
                        {"c": close, "i": f"f{n}", "ago": None if seen is None else seen})
    h.friends[n] = keys
    return keys


async def _row(friend_id: str) -> dict:
    async with fr._db() as s:
        r = (await s.execute(text(
            "SELECT shard, moving_from, move_acked_at, announce_needed FROM friend_houses_friends "
            "WHERE id = :i"), {"i": friend_id})).first()
    return {"shard": r[0], "moving_from": r[1], "acked": r[2], "announce": r[3]}


async def _set(friend_id: str, **cols) -> None:
    """Update a friend row. A friend set up as moving is READY by default
    (Tor has its key on the new address); pass ``move_ready_at=None`` for not yet."""
    if cols.get("moving_from") is not None and "move_ready_at" not in cols:
        cols["move_ready_at"] = dt.datetime.now(dt.timezone.utc)
    sets = ", ".join(f"{k} = :{k}" for k in cols)
    async with fr._db() as s:
        await s.execute(text(f"UPDATE friend_houses_friends SET {sets} WHERE id = :i"), {**cols, "i": friend_id})


async def _on_connected(event: dict) -> None:
    """What the service does with the listener's "connected" event (service.on_event)."""
    try:
        house = bytes.fromhex(str(event.get("house", "")))
    except ValueError:
        return
    if len(house) != 32:
        return
    try:
        presence.note_socket(house, int(str(event["shard"])))
    except (KeyError, ValueError):
        pass
    await presence.saw(house)


def _finish_event(keys: fid.HouseKeys, shard: int) -> dict:
    return {"event": "connected", "house": keys.house_key.hex(), "shard": str(shard),
            "epoch": EPOCH.hex(), "statement": ""}


# ─── the migration ────────────────────────────────────────────────────────


@requires_db
async def test_the_migration_adds_the_move_columns_empty(mover, db_session) -> None:
    rows = (await db_session.execute(text(
        "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
        "WHERE table_name = 'friend_houses_friends' AND column_name IN ('moving_from', 'move_acked_at')"))).all()
    assert {r[0]: (r[1], r[2]) for r in rows} == {"moving_from": ("smallint", "YES"),
                                                  "move_acked_at": ("timestamp with time zone", "YES")}
    await _put(mover, 1)
    assert (await _row("f1"))["moving_from"] is None


# ─── the mover: who moves, how many, when ─────────────────────────────────


@requires_db
async def test_a_house_at_or_under_the_size_everywhere_moves_nobody(mover, monkeypatch) -> None:
    monkeypatch.setattr(limits, "SHARD_SIZE", 2)
    await _put(mover, 1, 0)
    await _put(mover, 2, 0)
    await _put(mover, 3, 1)
    assert await shard_move.step() == 0
    assert [(await _row(f"f{i}"))["moving_from"] for i in (1, 2, 3)] == [None, None, None]
    assert mover.reconciles == []


@requires_db
async def test_the_overflow_moves_a_few_at_a_time_to_the_lowest_shard_with_room(mover) -> None:
    for n in range(1, 7):           # SHARD_SIZE is 1: six friends on shard 0
        await _put(mover, n, 0, seen=n * 3600)  # an hour apart: each insert reads its own now()
    assert await shard_move.step() == shard_move.MOVE_AT_ONCE == 4
    moved = {n: await _row(f"f{n}") for n in range(1, 7)}
    # The most recently seen go first (f1 is the freshest); each lands on the lowest shard with room.
    assert [n for n, r in moved.items() if r["moving_from"] == 0] == [1, 2, 3, 4]
    assert [moved[n]["shard"] for n in (1, 2, 3, 4)] == [1, 2, 3, 4]
    assert all(moved[n]["announce"] and moved[n]["acked"] is None for n in (1, 2, 3, 4))
    assert moved[5]["moving_from"] is None and moved[5]["shard"] == 0 and moved[6]["shard"] == 0
    assert mover.reconciles == ["reconcile"]
    # Four are in flight: no more start however full shard 0 still is.
    assert await shard_move.step() == 0
    # Two finish; one place of the two over is still to move (shard 0 holds 2, size 1).
    await _on_connected(_finish_event(mover.friends[1], 1))
    await _on_connected(_finish_event(mover.friends[2], 2))
    assert await shard_move.step() == 1
    assert (await _row("f5"))["moving_from"] == 0 and (await _row("f5"))["shard"] == 5
    assert await shard_move.step() == 0         # shard 0 is back to its size: done


@requires_db
async def test_close_friends_stay_and_the_most_recently_seen_go_first(mover, monkeypatch) -> None:
    monkeypatch.setattr(limits, "SHARD_SIZE", 2)
    await _put(mover, 1, 0, close=True, seen=1)    # close: moves last, whatever its age
    await _put(mover, 2, 0, seen=500)
    await _put(mover, 3, 0, seen=None)             # never seen: after every friend that was seen
    await _put(mover, 4, 0, seen=5)
    assert await shard_move.step() == 2            # four on a shard of two: two move
    moving = {n for n in (1, 2, 3, 4) if (await _row(f"f{n}"))["moving_from"] == 0}
    assert moving == {2, 4}
    assert {(await _row(f"f{n}"))["shard"] for n in moving} == {1}


@requires_db
async def test_a_reserved_place_counts_but_only_a_friend_moves(mover, monkeypatch) -> None:
    monkeypatch.setattr(limits, "SHARD_SIZE", 2)
    await _put(mover, 1, 0)
    invite = await fr.make_invite()                # reserves the second place on shard 0
    async with fr._db() as s:
        assert (await store.invite(s, invite["id"]))["shard"] == 0
    assert await shard_move.step() == 0            # two places, two held: not over
    monkeypatch.setattr(limits, "SHARD_SIZE", 1)   # one friend + one reserved place on a size-1 shard
    assert await shard_move.step() == 0            # a reservation is not a friend: nobody moves for it
    assert (await _row("f1"))["moving_from"] is None
    await _put(mover, 2, 0)                        # now two FRIENDS on shard 0: exactly one moves
    assert await shard_move.step() == 1
    moved = [n for n in (1, 2) if (await _row(f"f{n}"))["moving_from"] == 0]
    assert len(moved) == 1
    async with fr._db() as s:
        assert (await store.invite(s, invite["id"]))["shard"] == 0   # the file keeps its place


@requires_db
async def test_two_friends_and_an_open_invite_on_a_size_one_shard_move_exactly_one(mover) -> None:
    """Cycle 160 item 9a: the unused friend file's place made the excess 2 and both friends moved."""
    await _put(mover, 1, 0, seen=10)
    await _put(mover, 2, 0, seen=20)
    await fr.make_invite()                         # an open file reserving a place on shard 0
    async with fr._db() as s:
        await s.execute(text("UPDATE friend_houses_invites SET shard = 0"))
        assert (await store.shard_counts(s))[0] == 3
    assert await shard_move.step() == 1
    moving = [n for n in (1, 2) if (await _row(f"f{n}"))["moving_from"] == 0]
    stay = [n for n in (1, 2) if (await _row(f"f{n}"))["moving_from"] is None]
    assert len(moving) == 1 and len(stay) == 1 and (await _row(f"f{stay[0]}"))["shard"] == 0


@requires_db
async def test_a_used_and_accepted_friend_file_counts_only_as_the_friend(mover) -> None:
    """Cycle 160 item 9a (second look): the friend file is used when the request ARRIVES (the request
    then holds the place) and the accepted request drops out, so afterwards only the friend counts."""
    invite = await fr.make_invite()
    async with fr._db() as s:
        shard = (await store.invite(s, invite["id"]))["shard"]
        assert (await store.shard_counts(s)) == {shard: 1} and await store.friend_count(s) == 1
    keys = fid.create(mover.tmp / "asker" / "house-keys.json")
    onion = bytes([0xC1]) * 32
    async with fr._db() as s:
        assert await store.use_invite(s, invite["id"])
        await store.insert_request(
            s, id="r1", direction="in", state="waiting", house_key=keys.house_key, session_key=keys.session_key,
            statement=keys.address_statement(onion, 100).to_bytes(), their_name="Asker", code="1234",
            invite_id=invite["id"], reach_private=bytes([9]) * 32, days=1, shard=shard)
        assert (await store.shard_counts(s)) == {shard: 1}   # the waiting request holds the place...
        assert await store.friend_count(s) == 0              # ...and the cap does not count a request that came in
    async with fr._db() as s:
        await store.insert_friend(
            s, id="f1", house_key=keys.house_key, session_key=keys.session_key, onion_key=onion,
            statement=keys.address_statement(onion, 100).to_bytes(), statement_at=100,
            reach_public=bytes([1]) * 32, reach_private=bytes([2]) * 32, local_name="Asker",
            code="1234", added_by="t", shard=shard)
        await store.update_request(s, "r1", state="accepted")
    async with fr._db() as s:
        assert (await store.shard_counts(s)) == {shard: 1}
        assert await store.friend_count(s) == 1


@requires_db
async def test_after_any_sequence_of_moves_no_shard_is_over_the_size_and_nobody_is_lost(mover, monkeypatch) -> None:
    monkeypatch.setattr(limits, "SHARD_SIZE", 3)
    for n in range(1, 11):
        await _put(mover, n, 0, seen=n)
    for _ in range(10):
        in_flight = await shard_move.step()
        async with fr._db() as s:
            rows = [r for r in await store.active_friends(s) if r.moving_from is not None]
            assert len(rows) <= shard_move.MOVE_AT_ONCE
        for r in rows:
            await _on_connected(_finish_event(mover.friends[int(r.id[1:])], r.shard))
        if not in_flight and not rows:
            break
    async with fr._db() as s:
        counts = await store.shard_counts(s)
        assert await store.friend_count(s) == 10
        assert all(r.moving_from is None for r in await store.active_friends(s))
    assert sum(counts.values()) == 10 and max(counts.values()) <= 3 and len(counts) == 4
    assert limits.SHARD_SIZE * 1 <= limits.SECOND_WARNING_ABOVE


# ─── Tor's key folders: both addresses while moving ───────────────────────


def _peers(friends: dict[str, tuple[int, int | None]]) -> list[svc._Peer]:
    return [svc._Peer(i, bytes([n + 1]) * 32, None, None, bytes([n + 20]) * 32, bytes([n + 40]) * 32, False,
                      shard=sh, moving_from=mv) for n, (i, (sh, mv)) in enumerate(friends.items())]


def test_a_moving_friend_holds_its_key_on_both_addresses_until_it_has_finished(tmp_path) -> None:
    folder = tc.TorFolder(tmp_path)
    folder.ensure()
    peers = _peers({"f1": (1, 0), "f2": (0, None)})
    svc._sync_key_files(folder, peers)
    assert folder.authorized_by_shard() == {0: {"f1", "f2"}, 1: {"f1"}}
    assert svc._shards_in_use(peers) == (0, 1)
    # Finished: the next reconcile takes the old address's key away and keeps the new.
    svc._sync_key_files(folder, _peers({"f1": (1, None), "f2": (0, None)}))
    assert folder.authorized_by_shard() == {0: {"f2"}, 1: {"f1"}}


def test_the_old_address_is_still_served_while_a_friend_leaves_it(tmp_path) -> None:
    # Its last friend is moving off shard 0: shard 0 must still be named in the torrc (a key on it).
    peers = _peers({"f1": (1, 0)})
    assert svc._shards_in_use(peers) == (0, 1)
    assert svc._shards_in_use(_peers({"f1": (1, None)})) == (1,)


def test_a_restore_to_a_fresh_folder_brings_both_authorizations_back(tmp_path) -> None:
    peers = _peers({"f1": (1, 0)})
    fresh = tc.TorFolder(tmp_path / "restored")
    fresh.ensure()
    svc._sync_key_files(fresh, peers)            # everything comes from the database
    assert fresh.authorized_by_shard() == {0: {"f1"}, 1: {"f1"}}


# ─── statements: the new address's, from the moment the row moves ─────────


@requires_db
async def test_every_call_carries_the_new_addresss_statement_v1_and_v2(mover, monkeypatch) -> None:
    monkeypatch.setattr(svc, "pq_ready", lambda: True)
    await _put(mover, 1, 0)
    await shard_move.step()                       # SHARD_SIZE 1 and one friend: nothing moves
    await _set("f1", shard=2, moving_from=0)
    async with fr._db() as s:
        f = await store.friend(s, "f1")
    assert f.shard == 2 and f.moving_from == 0
    h1 = await svc.hello_for(f)                   # a friend on 1.5.x speaks DFH1 only: the v1 statement
    assert h1.statement.version < fid.STATEMENT_V2 and h1.statement.onion_key == ONIONS[2]
    h2 = await svc.hello_pq_for(f)                # a 1.6.0 friend: the v2 statement of the same address
    assert h2.statement.version == fid.STATEMENT_V2 and h2.statement.onion_key == ONIONS[2]


@requires_db
async def test_presence_calls_a_moving_friend_with_the_new_address(mover, dials) -> None:
    keys = await _put(mover, 1, 0)
    await _set("f1", shard=1, moving_from=0, announce_needed=True)
    await presence.check_all()
    assert [d.me for d in dials if d.house == keys.house_key] == [ONIONS[1]]


# ─── the listener: a moving friend is answered with its new statement ─────


async def _moving_listener(tmp_path, us, friend, *, v2=False, pq_ok=False, moving_to: int | None = 1):
    folder = tmp_path / "listener"
    folder.mkdir()
    _hello_files(folder, us, v2=v2)
    entry = {"house": friend.house_key.hex(), "pending": False}
    if moving_to is not None:
        entry["shard"] = moving_to
    (folder / fl.FRIENDS_FILE).write_text(json.dumps({friend.session_key.hex(): entry}))
    state = fl.State(folder, us, pq_ok=pq_ok)
    servers = {}
    for n in ONIONS:
        counted = Served(lambda r, w, k=n: fl.handle(r, w, state, k))
        servers[n] = await asyncio.start_server(counted, "127.0.0.1", 0)
        servers[n].counted = counted
    return state, servers


async def _call(servers, shard: int, us, them, *, hybrid: bool = False):
    mine = fs.Hello((them.address_statement_v2 if hybrid else them.address_statement)(bytes(32), 1_800_000_000),
                    b"\x03" * 8)
    r, w = await asyncio.open_connection("127.0.0.1", servers[shard].sockets[0].getsockname()[1])
    return await fs.initiate(r, w, keys=them, me=mine, friend=fs.Friend(us.house_key, us.session_key),
                             hybrid=hybrid)


async def _close(servers) -> None:
    for server in servers.values():
        server.close()
        await server.wait_closed()


async def test_the_old_socket_answers_a_moving_friend_with_the_new_statement(tmp_path) -> None:
    us = fid.create(tmp_path / "us" / "house-keys.json")
    them = fid.create(tmp_path / "them" / "house-keys.json")
    state, servers = await _moving_listener(tmp_path, us, them, moving_to=1)
    try:
        for socket in (0, 1):                      # the old address's socket, then the new one's
            sess = await _call(servers, socket, us, them)
            assert sess.peer.statement.onion_key == ONIONS[1], socket   # never the old statement
            await sess.close()
    finally:
        await _close(servers)


async def test_9d_a_call_on_the_old_address_is_logged_as_answered_with_the_new_statement(tmp_path, caplog) -> None:
    us = fid.create(tmp_path / "us" / "house-keys.json")
    them = fid.create(tmp_path / "them" / "house-keys.json")
    state, servers = await _moving_listener(tmp_path, us, them, moving_to=1)
    try:
        with caplog.at_level("INFO", logger=fl.log.name):
            sess = await _call(servers, 1, us, them)        # its new address: nothing to say
            await sess.close()
            assert "statement" not in caplog.text
            sess = await _call(servers, 0, us, them)        # the old one: answered with address 1's
            await sess.close()
        assert f"answered {them.house_key.hex()[:8]} on address 0 with address 1's statement" in caplog.text
        assert them.house_key.hex() not in caplog.text and ONIONS[1].hex() not in caplog.text  # prefixes only
    finally:
        await _close(servers)


async def test_9d_the_tell_delay_holds_back_this_houses_calls_but_not_the_listeners_answer(
        tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(limits, "MOVE_TELL_DELAY_SEC", 600.0)
    now = dt.datetime.now(dt.timezone.utc)

    def row(ready_ago: float | None, **kw):
        return store.FriendRow("f1", b"\x01" * 32, b"\x02" * 32, b"\x03" * 32, b"\x04" * 32, None, "F", "active",
                               shard=1, moving_from=0, move_ready=ready_ago is not None,
                               move_ready_at=None if ready_ago is None else now - dt.timedelta(seconds=ready_ago), **kw)

    held, past, early = row(30), row(700), row(None)
    assert (held.tell_shard, held.address_shard) == (0, 1)      # calls say the old one; the listener says the new
    assert (past.tell_shard, past.address_shard) == (1, 1)      # the delay is over
    assert (early.tell_shard, early.address_shard) == (0, 0)    # not ready: both the old, as before
    assert await svc._shard_for(held) == 0 and await svc._shard_for(past) == 1
    monkeypatch.setattr(limits, "MOVE_TELL_DELAY_SEC", 0.0)
    assert held.tell_shard == 1                                  # unset: nothing is held
    # The listener never reads the delay: the old socket still answers with the new statement.
    monkeypatch.setattr(limits, "MOVE_TELL_DELAY_SEC", 600.0)
    us = fid.create(tmp_path / "us" / "house-keys.json")
    them = fid.create(tmp_path / "them" / "house-keys.json")
    state, servers = await _moving_listener(tmp_path, us, them, moving_to=1)
    try:
        sess = await _call(servers, 0, us, them)
        assert sess.peer.statement.onion_key == ONIONS[1]
        await sess.close()
    finally:
        await _close(servers)


async def test_9d_the_tell_delay_setting_reads_seconds_in_range_only_and_warns(caplog) -> None:
    for raw, want in (("0", 0.0), ("45", 45.0), ("3600", 3600.0), ("1.5", 1.5), ("3601", 0.0), ("-1", 0.0),
                      ("soon", 0.0), ("nan", 0.0), ("", 0.0), (None, 0.0)):
        assert limits._tell_delay(raw) == want, raw
    with caplog.at_level("WARNING", logger=limits.__name__):
        assert limits.warn_if_test_tell_delay("90", delay=90.0)
    assert "only for test houses" in caplog.text and limits.MOVE_TELL_DELAY_ENV in caplog.text
    assert not limits.warn_if_test_tell_delay(None, delay=0.0) and not limits.warn_if_test_tell_delay("0", delay=0.0)


async def test_the_old_socket_answers_a_moving_dfh2_friend_with_the_new_v2_statement(tmp_path) -> None:
    us = fid.create(tmp_path / "us" / "house-keys.json")
    them = fid.create(tmp_path / "them" / "house-keys.json")
    state, servers = await _moving_listener(tmp_path, us, them, v2=True, pq_ok=True, moving_to=2)
    try:
        sess = await _call(servers, 0, us, them, hybrid=True)
        assert sess.hybrid and sess.peer.statement.onion_key == ONIONS[2]
        assert sess.peer.statement.version == fid.STATEMENT_V2
        await sess.close()
        # A 1.5.x friend (DFH1 only) calling a 1.6.0 listener: the new v1 statement.
        sess = await _call(servers, 0, us, them)
        assert sess.peer.statement.onion_key == ONIONS[2] and sess.peer.statement.version < fid.STATEMENT_V2
        await sess.close()
    finally:
        await _close(servers)


async def test_a_friend_not_moving_is_answered_with_its_sockets_statement(tmp_path) -> None:
    us = fid.create(tmp_path / "us" / "house-keys.json")
    them = fid.create(tmp_path / "them" / "house-keys.json")
    state, servers = await _moving_listener(tmp_path, us, them, moving_to=None)
    try:
        for socket in (0, 1, 2):
            sess = await _call(servers, socket, us, them)
            assert sess.peer.statement.onion_key == ONIONS[socket]
            await sess.close()
    finally:
        await _close(servers)


async def test_a_moving_friend_is_refused_not_given_the_old_statement_while_its_new_one_isnt_ready(tmp_path) -> None:
    us = fid.create(tmp_path / "us" / "house-keys.json")
    them = fid.create(tmp_path / "them" / "house-keys.json")
    state, servers = await _moving_listener(tmp_path, us, them, moving_to=1)
    (state.folder / fl.hello_name(1)).unlink()
    try:
        with pytest.raises((fs.SessionRefused, ConnectionError, asyncio.IncompleteReadError, OSError)):
            await _call(servers, 0, us, them)
    finally:
        await _close(servers)


async def test_the_connected_event_names_the_socket_it_came_on(tmp_path, monkeypatch) -> None:
    us = fid.create(tmp_path / "us" / "house-keys.json")
    them = fid.create(tmp_path / "them" / "house-keys.json")
    events: list[tuple] = []
    monkeypatch.setattr(fl, "emit", lambda event, **f: events.append((event, f)))
    state, servers = await _moving_listener(tmp_path, us, them, moving_to=1)
    try:
        for socket in (0, 1):
            sess = await _call(servers, socket, us, them)
            await sess.close()
            await asyncio.sleep(0.05)
    finally:
        await _close(servers)
    assert [f["shard"] for e, f in events if e == "connected"] == ["0", "1"]


def _peer(n: int, shard: int, **kw) -> svc._Peer:
    return svc._Peer(f"f{n}", bytes([n]) * 32, None, None, bytes([n + 20]) * 32, bytes([n + 40]) * 32,
                     kw.pop("pending", False), shard=shard, **kw)


def _friend_list(tmp_path, monkeypatch, peers) -> dict:
    monkeypatch.setattr(svc, "_listener_folder", lambda: tmp_path / "lf")
    svc._write_friend_list(peers, {})
    doc = json.loads((tmp_path / "lf" / fl.FRIENDS_FILE).read_text())
    return {e["house"]: e for e in doc.values()}


def test_the_friend_list_names_every_friends_address(tmp_path, monkeypatch) -> None:
    """R8F-SHARDMOVE-7a: not only a ready mover: every friend's address_shard, so
    a friend whose move just ended is answered with the new address on the old socket."""
    peers = [_peer(1, 1, moving_from=0, move_ready=True),    # ready: the new address
             _peer(2, 1, moving_from=0, move_ready=False),   # before ready: still the OLD address
             _peer(3, 1),                                    # a move that ended, or a friend placed here
             _peer(4, 0, pending=True),                      # a request in flight: as today
             _peer(5, 0, leaving=True, leaving_pins=(False, None, False), leaving_until=9e9)]
    by_house = _friend_list(tmp_path, monkeypatch, peers)
    shards = {n: by_house[peers[n - 1].house_key.hex()].get("shard") for n in range(1, 6)}
    assert shards == {1: 1, 2: 0, 3: 1, 4: None, 5: None}


async def test_after_a_move_ends_a_call_on_the_old_socket_gets_the_new_address(tmp_path) -> None:
    us = fid.create(tmp_path / "us" / "house-keys.json")
    them = fid.create(tmp_path / "them" / "house-keys.json")
    state, servers = await _moving_listener(tmp_path, us, them, moving_to=1)   # the list after the move ended
    try:
        sess = await _call(servers, 0, us, them)
        assert sess.peer.statement.onion_key == ONIONS[1]
        await sess.close()
    finally:
        await _close(servers)


async def test_any_friend_on_any_socket_is_answered_with_its_own_shards_statement(tmp_path) -> None:
    us = fid.create(tmp_path / "us" / "house-keys.json")
    them = fid.create(tmp_path / "them" / "house-keys.json")
    state, servers = await _moving_listener(tmp_path, us, them, moving_to=0)   # not moving: just on shard 0
    try:
        for socket in (0, 1, 2):
            sess = await _call(servers, socket, us, them)
            assert sess.peer.statement.onion_key == ONIONS[0], socket
            await sess.close()
    finally:
        await _close(servers)


# ─── finishing: only a call in on the new address ends a move ─────────────


@requires_db
async def test_a_call_on_the_new_socket_finishes_the_move_and_one_on_the_old_does_not(mover) -> None:
    keys = await _put(mover, 1, 0)
    await _set("f1", shard=1, moving_from=0, announce_needed=False, move_acked_at=None)
    await _on_connected(_finish_event(keys, 0))     # it dialled the old address
    assert (await _row("f1"))["moving_from"] == 0 and mover.reconciles == []
    await _on_connected(_finish_event(keys, 1))     # it used the new one
    assert (await _row("f1"))["moving_from"] is None and mover.reconciles == ["reconcile"]
    assert (await _row("f1"))["announce"] is True   # told promptly that this is the address
    await _on_connected(_finish_event(keys, 1))     # nothing more to finish
    assert mover.reconciles == ["reconcile"]
    for bad in ({"house": "zz", "shard": "1"}, {"house": keys.house_key.hex(), "shard": "x"},
                {"house": "ab", "shard": "1"}, {"house": keys.house_key.hex()}):
        await _on_connected(bad)                    # junk is ignored


@requires_db
async def test_the_connected_event_reaches_the_mover_through_the_services_handler(mover, monkeypatch) -> None:
    keys = await _put(mover, 1, 0)
    await _set("f1", shard=1, moving_from=0)
    done = []
    monkeypatch.setattr(svc, "_event", lambda coro, name: done.append(asyncio.ensure_future(coro)))
    from domovoi.friend_houses import plugin_mail

    monkeypatch.setattr(plugin_mail, "on_connected", lambda *a: None)
    svc.handle_event(_finish_event(keys, 1))
    await asyncio.gather(*done, return_exceptions=True)
    assert (await _row("f1"))["moving_from"] is None


# ─── a friend offline for days ────────────────────────────────────────────


@requires_db
async def test_a_friend_offline_for_days_stays_on_both_until_it_is_told_and_calls_in(mover, dials, monkeypatch) -> None:
    keys = await _put(mover, 1, 0)
    await _put(mover, 2, 0)
    await shard_move.step()
    assert (await _row("f1"))["moving_from"] == 0
    await _set("f1", move_ready_at=dt.datetime.now(dt.timezone.utc))   # Tor has its key on the new address
    # Days pass; every call fails (offline): it is never dropped, it is still to be told.
    monkeypatch.setattr(shard_move, "_now", lambda: dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=3))
    for _ in range(3):
        assert await presence.check_all() == 0
        assert await shard_move.step() == 0
    row = await _row("f1")
    assert row["moving_from"] == 0 and row["announce"] and row["acked"] is None
    assert [d.me for d in dials if d.house == keys.house_key] == [ONIONS[1]] * 3   # each try: the new statement
    # It comes back: the call is delivered, and it finishes on its first call in on the new socket.
    monkeypatch.setattr(shard_move, "_now", lambda: dt.datetime.now(dt.timezone.utc))
    await _on_connected(_finish_event(keys, 1))
    assert (await _row("f1"))["moving_from"] is None


@requires_db
async def test_four_never_reachable_friends_are_undone_after_the_bound_and_dont_block_a_fifth(
        mover, monkeypatch) -> None:
    """R8-SHARDMOVE-2: a move whose friend was never told is undone after the
    bound: the friend is back on its old address, the places are free, and the
    same friends are not picked again at once."""
    for n in range(1, 7):                          # SHARD_SIZE 1: six friends on shard 0
        await _put(mover, n, 0, seen=n * 3600)
    assert await shard_move.step() == 4
    assert [(await _row(f"f{n}"))["moving_from"] for n in range(1, 7)] == [0, 0, 0, 0, None, None]
    assert await shard_move.step() == 0            # every place is held by a friend that never answers
    day = dt.timedelta(seconds=shard_move.MOVE_UNDO_AFTER_SEC)
    monkeypatch.setattr(shard_move, "_now", lambda: dt.datetime.now(dt.timezone.utc) + day + dt.timedelta(hours=1))
    assert await shard_move.step() == 4 + 2        # four undone, then the two that were not tried start
    for n in (1, 2, 3, 4):
        r = await _row(f"f{n}")
        assert r["shard"] == 0 and r["moving_from"] is None and r["acked"] is None    # reachable at the old address
    assert (await _row("f5"))["moving_from"] == 0 and (await _row("f6"))["moving_from"] == 0
    async with fr._db() as s:
        row = (await s.execute(text(
            "SELECT move_ready_at, move_loaded_at, move_started_at, move_undone_at FROM friend_houses_friends "
            "WHERE id = 'f1'"))).first()
    assert row[0] is None and row[1] is None and row[2] is None and row[3] is not None
    # Later, once the same bound has passed since the undo, f1 may be tried again.
    monkeypatch.setattr(shard_move, "_now", lambda: dt.datetime.now(dt.timezone.utc) + 3 * day)
    await shard_move.step()
    assert (await _row("f1"))["moving_from"] in (0, None)


@requires_db
async def test_a_told_move_is_never_undone_and_an_undone_one_keeps_the_friend_on_its_old_address(
        mover, monkeypatch) -> None:
    await _put(mover, 1, 0)
    await _put(mover, 2, 0)
    await shard_move.step()
    await _set("f1", move_acked_at=dt.datetime.now(dt.timezone.utc))      # it was told
    monkeypatch.setattr(shard_move, "_now", lambda: dt.datetime.now(dt.timezone.utc) + dt.timedelta(
        seconds=shard_move.MOVE_UNDO_AFTER_SEC - 60))
    await shard_move.step()
    assert (await _row("f1"))["moving_from"] == 0 and (await _row("f1"))["shard"] == 1   # not undone, not ended yet
    async with fr._db() as s:
        f = await store.friend(s, "f1")
    assert f.address_shard in (0, 1)
    # Undone (never told): the friend is answered with the old address and its entry says so.
    await _set("f2", shard=2, moving_from=0, move_acked_at=None, move_started_at=dt.datetime.now(dt.timezone.utc))
    monkeypatch.setattr(shard_move, "_now", lambda: dt.datetime.now(dt.timezone.utc) + dt.timedelta(
        seconds=shard_move.MOVE_UNDO_AFTER_SEC + 60))
    assert (await _row("f2"))["shard"] == 2
    await shard_move.step()
    async with fr._db() as s:
        g = await store.friend(s, "f2")
    assert g.shard == 0 and g.moving_from is None and g.address_shard == 0
    assert (await svc.hello_for(g)).statement.onion_key == ONIONS[0]
    # It may have learned the new address by calling in (R8F-SHARDMOVE-2a):
    # it is marked to be told its old address again.
    assert (await _row("f2"))["announce"] is True
    # ...and told after the reconcile that rebuilds the statements, as settle does.
    assert mover.reconciles.index("reconcile") < len(mover.reconciles) and "tell" in mover.reconciles


# ─── the announce: acked only for the statement of the shard it is on ─────


@requires_db
async def test_an_announce_that_carried_the_old_statement_proves_nothing(mover) -> None:
    keys = await _put(mover, 1, 0)
    await _set("f1", shard=1, moving_from=0, announce_needed=True)
    async with fr._db() as s:
        await store.announced(s, keys.house_key, 0)   # a call begun before the move: old statement
    row = await _row("f1")
    assert row["acked"] is None and row["announce"] is True
    async with fr._db() as s:
        await store.announced(s, keys.house_key, 1)
    row = await _row("f1")
    assert row["acked"] is not None and row["announce"] is False and row["moving_from"] == 0


# ─── the nudge: our CAPS in the call that delivers the new statement ──────


class _Sess:
    def __init__(self, keys, log):
        self.log, self.peer = log, SimpleNamespace(statement=keys.address_statement(bytes([9]) * 32, 100))

    async def send(self, kind, body=b""):
        self.log.append(kind)

    async def ping(self, timeout=0):
        self.log.append("ping")

    async def close(self):
        self.log.append("close")


def _answering(monkeypatch, friend_keys, log):
    async def open_session(socks, *, onion, keys, me, friend, timeout=0, plan=None):
        log.append(("dial", me.statement.onion_key))
        return _Sess(friend_keys, log)

    monkeypatch.setattr(fc, "open_session", open_session)


@requires_db
async def test_the_delivering_call_carries_our_caps_so_the_friend_calls_back(mover, monkeypatch) -> None:
    keys = await _put(mover, 1, 0)
    await _set("f1", shard=1, moving_from=0, announce_needed=True, peer_proto=2)
    log: list = []
    _answering(monkeypatch, keys, log)
    assert await presence.check_all() == 1
    assert ("dial", ONIONS[1]) in log and fs.Kind.CAPS in log and log.index(fs.Kind.CAPS) < log.index("ping")
    row = await _row("f1")
    assert row["acked"] is not None and row["announce"] is False and row["moving_from"] == 0
    # The friend answers by calling back on the address it now has: that finishes the move.
    await _on_connected(_finish_event(keys, 1))
    assert (await _row("f1"))["moving_from"] is None


@requires_db
async def test_a_friend_not_known_to_speak_plugin_mail_gets_no_caps_and_the_bound_covers_it(mover, monkeypatch) -> None:
    keys = await _put(mover, 1, 0)
    await _set("f1", shard=1, moving_from=0, announce_needed=True)       # peer_proto unknown
    log: list = []
    _answering(monkeypatch, keys, log)
    assert await presence.check_all() == 1
    assert fs.Kind.CAPS not in log and (await _row("f1"))["acked"] is not None


@requires_db
async def test_a_friend_that_is_not_moving_is_never_nudged(mover, monkeypatch) -> None:
    keys = await _put(mover, 1, 1)
    await _set("f1", announce_needed=True, peer_proto=2)
    log: list = []
    _answering(monkeypatch, keys, log)
    await presence.check_all()
    assert fs.Kind.CAPS not in log


@requires_db
async def test_a_quiet_told_friend_is_nudged_hourly_until_it_calls_in(mover, monkeypatch) -> None:
    keys = await _put(mover, 1, 0)
    await _set("f1", shard=1, moving_from=0, announce_needed=False, peer_proto=2, move_acked_at=None)
    log: list = []
    _answering(monkeypatch, keys, log)
    assert await shard_move.nudge_quiet() == 0           # not told yet: the announce comes first
    await _set("f1", move_acked_at=dt.datetime.now(dt.timezone.utc))
    assert await shard_move.nudge_quiet() == 1 and log.count(fs.Kind.CAPS) == 1
    assert await shard_move.nudge_quiet() == 0           # not again within the hour
    presence.NUDGED["f1"] -= shard_move.NUDGE_EVERY_SEC + 1
    assert await shard_move.nudge_quiet() == 1 and log.count(fs.Kind.CAPS) == 2


# ─── the bound: a week after it was told ──────────────────────────────────


@requires_db
async def test_a_move_ends_a_week_after_the_friend_was_told_and_never_before(mover, monkeypatch) -> None:
    await _put(mover, 1, 0)
    await _put(mover, 2, 0)
    await _set("f1", shard=1, moving_from=0, announce_needed=False, move_acked_at=None)
    await _set("f2", shard=2, moving_from=0, announce_needed=False,
               move_acked_at=dt.datetime.now(dt.timezone.utc))
    far = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=365)
    monkeypatch.setattr(shard_move, "_now", lambda: far)
    # f1 was never told: a year later it is STILL moving (never dropped before an ack).
    # f2 was told: its week is over.
    assert await shard_move.step() == 1
    assert (await _row("f1"))["moving_from"] == 0
    r2 = await _row("f2")
    assert r2["moving_from"] is None and r2["acked"] is None and r2["announce"] is True   # told its address once more
    assert r2["shard"] == 2                                                              # it stays on the new one
    # Just short of a week, a told friend is kept.
    await _set("f2", moving_from=0, announce_needed=False, move_acked_at=dt.datetime.now(dt.timezone.utc))
    monkeypatch.setattr(shard_move, "_now", lambda: dt.datetime.now(dt.timezone.utc)
                        + dt.timedelta(seconds=shard_move.MOVE_DROP_AFTER_SEC - 3600))
    await shard_move.step()
    assert (await _row("f2"))["moving_from"] == 0
    assert mover.reconciles


# ─── block, remove, backup mid-move ───────────────────────────────────────


@requires_db
async def test_blocking_a_friend_mid_move_frees_both_addresses_and_renews_both(mover, monkeypatch) -> None:
    await _put(mover, 1, 0)
    await _put(mover, 2, 2)
    await _put(mover, 3, 0)
    await _set("f1", shard=1, moving_from=0)
    moved: list[tuple] = []

    async def move(shard, *also):
        moved.append((shard, also))
        return True

    async def nothing(*a, **k):
        return None

    from domovoi.friend_houses import shares

    fake = SimpleNamespace(move_to_new_address=move, reconcile=nothing, apply_soon=nothing,
                           tor_wanted=lambda: True, shard_onions=lambda: {0: b"x", 1: b"y"})
    monkeypatch.setattr(blocking, "_service", lambda: fake)
    async def no_shares(*a, **k):
        return []

    monkeypatch.setattr(shares, "end_for_removal", no_shares)
    await blocking.block("f1")
    assert [{n, *also} for n, also in moved] == [{0, 1}]  # BOTH of its addresses get a new onion
    flags = {i: (await _row(i))["announce"] for i in ("f2", "f3")}
    assert flags == {"f2": False, "f3": True}    # the friends on the address it left are told; shard 2's are not
    async with fr._db() as s:
        assert await store.friend(s, "f1") is None
    # The friend row is gone, so neither address holds its key any more.
    peers, _ = await svc._inputs()
    assert {p.id for p in peers} == {"f2", "f3"} and all(p.moving_from is None for p in peers)


@requires_db
async def test_removing_a_friend_mid_move_says_goodbye_with_the_new_address_once_it_was_told(mover, dials) -> None:
    keys = await _put(mover, 1, 0)
    await _set("f1", shard=1, moving_from=0, peer_proto=2, peer_caps=[plugin_wire.FEATURE_UNFRIEND],
               move_acked_at=dt.datetime.now(dt.timezone.utc))
    assert await goodbye.queue("f1") is True
    row = next(r for r in await goodbye._pending() if bytes(r["house_key"]) == keys.house_key)
    assert row["shard"] == 1
    with pytest.raises(fc.Unreachable):
        await goodbye._open(row)
    assert [d.me for d in dials] == [ONIONS[1]]
    assert await fr.drop_friend("f1")
    peers, _ = await svc._inputs()
    bye = [p for p in peers if p.id.startswith("bye")]
    assert bye and all(p.outbound_only and p.moving_from is None and p.shard == 1 for p in bye)


@requires_db
async def test_removing_a_friend_ready_but_never_told_says_goodbye_on_the_address_it_knows(mover, dials) -> None:
    """R8-SHARDMOVE-5: ready (Tor has the new key) but never told: the notice
    and its 24-hour key go on the OLD address, not one the friend never knew."""
    keys = await _put(mover, 1, 0)
    await _set("f1", shard=1, moving_from=0, peer_proto=2, peer_caps=[plugin_wire.FEATURE_UNFRIEND])
    async with fr._db() as s:
        f = await store.friend(s, "f1")
    assert f.move_ready and not f.move_told and f.address_shard == 1 and f.known_shard == 0
    assert await goodbye.queue("f1") is True
    row = next(r for r in await goodbye._pending() if bytes(r["house_key"]) == keys.house_key)
    assert row["shard"] == 0
    with pytest.raises(fc.Unreachable):
        await goodbye._open(row)
    assert [d.me for d in dials] == [ONIONS[0]]
    assert await fr.drop_friend("f1")
    peers, _ = await svc._inputs()
    bye = [p for p in peers if p.id.startswith("bye")]
    assert bye and all(p.outbound_only and p.shard == 0 for p in bye)


async def test_a_block_mid_move_renews_every_running_address_the_friend_knew(monkeypatch) -> None:
    """R8-SHARDMOVE-3: the target is a brand-new shard that doesn't run yet;
    the address the friend knew (moving_from) still runs and must be renewed."""
    asked: list[set] = []

    async def reconcile(*_why):
        asked.append(set(svc._STATE.get("new_address") or ()))
        svc._STATE["onions"] = {0: b"\x09" * 32}   # the old address got its new onion

    monkeypatch.setattr(svc, "reconcile", reconcile)
    monkeypatch.setattr(svc, "tor_wanted", lambda: True)
    monkeypatch.setitem(svc._STATE, "onions", {0: ONIONS[0]})
    assert await svc.move_to_new_address(1, 0) is True    # target 1 is not running, 0 is
    assert asked == [{0, 1}]
    # Neither runs: nothing to renew.
    monkeypatch.setitem(svc._STATE, "onions", {2: ONIONS[2]})
    assert await svc.move_to_new_address(1, 0) is False and len(asked) == 1


@requires_db
async def test_a_restore_that_lost_a_shards_key_still_tells_a_moving_friend(mover) -> None:
    await _put(mover, 1, 0)
    await _put(mover, 2, 0)
    now_acked = dt.datetime.now(dt.timezone.utc)
    await _set("f1", shard=1, moving_from=0, announce_needed=False, move_acked_at=now_acked)
    await _set("f2", shard=2, moving_from=0, announce_needed=False, move_acked_at=now_acked)
    a, b, c = bytes([1]) * 32, bytes([2]) * 32, bytes([3]) * 32
    assert await fr.note_shard_onions({0: a, 1: b, 2: c}) == []
    # The restore lost shard 1's key: the friend moving TO it hasn't heard the new onion, so it is told again.
    assert await fr.note_shard_onions({0: a, 1: bytes([9]) * 32, 2: c}) == [1]
    r1, r2 = await _row("f1"), await _row("f2")
    assert r1["announce"] and r1["acked"] is None and r1["moving_from"] == 0
    assert r2["announce"] is False and r2["acked"] is not None       # shard 2 is as it was
    # Lost shard 0 (the OLD address): the friend is told again too, its ack stays.
    await _set("f1", announce_needed=False, move_acked_at=now_acked)
    assert await fr.note_shard_onions({0: bytes([7]) * 32, 1: bytes([9]) * 32, 2: c}) == [0]
    r1 = await _row("f1")
    assert r1["announce"] and r1["acked"] is not None


# ─── the admin's detail, and the wiring ───────────────────────────────────


@requires_db
async def test_the_shards_view_says_how_many_are_moving_off_each_address(mover, monkeypatch) -> None:
    await _put(mover, 1, 0)
    await _put(mover, 2, 0)
    await _set("f1", shard=1, moving_from=0)
    monkeypatch.setitem(svc._STATE, "onions", {0: ONIONS[0], 1: ONIONS[1]})
    view = await fr.shards_view()
    assert [(v["shard"], v["friends"], v["moving"]) for v in view] == [(0, 1, 1), (1, 1, 0)]


def test_the_mover_runs_in_the_retry_loop_and_never_in_the_start_up_path() -> None:
    import inspect

    loop = inspect.getsource(svc._retry_loop)
    assert "shard_move.step" in loop and "_after_reconcile(shard_move.step)" in loop
    assert "shard_move" not in inspect.getsource(svc._reconcile)
    assert "shard_move" not in inspect.getsource(svc._start_retries)


# ─── R8-FHSCALE-1: a removed friend's notice outlives its address ─────────


@requires_db
async def test_a_removed_friend_alone_on_its_shard_still_gets_its_notice_with_that_shards_statement(
        mover, dials, monkeypatch) -> None:
    """Its shard left the torrc with it (an onion with no clients is never
    served), but the notice is still tried for a week: the statement it
    carries needs only the onion's name, kept on disk."""
    keys = await _put(mover, 1, 1)                 # alone on shard 1
    await _set("f1", peer_proto=2, peer_caps=[plugin_wire.FEATURE_UNFRIEND])
    folder = tc.TorFolder(mover.tmp / "tor")
    folder.ensure()
    folder.ensure_shard(1)
    (folder.data / "hs-main-1" / "hostname").write_text(fid.onion_address(ONIONS[1]) + "\n")
    monkeypatch.setattr(svc, "_folder", lambda: folder)
    monkeypatch.setattr(svc, "_listener_folder", lambda: mover.tmp / "lf")
    monkeypatch.setattr(svc, "_write_phones", lambda f: asyncio.sleep(0))
    assert await goodbye.queue("f1") is True
    assert await fr.drop_friend("f1")
    monkeypatch.setitem(svc._STATE, "hellos", {})
    monkeypatch.setitem(svc._STATE, "hellos2", {})
    # Only shard 0 runs now (shard 1 lost its last friend): the hellos are rebuilt.
    await svc.write_listener_files(onion={0: ONIONS[0]})
    assert set(svc._STATE["hellos"]) == {0}                              # hello_for never answers for a shard that doesn't run
    assert svc._STATE["dormant_hellos"][1].statement.onion_key == ONIONS[1]
    assert await svc.hello_for({"shard": 1}) is None
    assert svc.goodbye_hello_for({"shard": 1}).statement.onion_key == ONIONS[1]
    assert svc.goodbye_hello_for({"shard": 0}).statement.onion_key == ONIONS[0]
    assert not (mover.tmp / "lf" / fl.hello_name(1)).exists()        # no socket answers there: no listener file
    row = next(r for r in await goodbye._pending() if bytes(r["house_key"]) == keys.house_key)
    with pytest.raises(fc.Unreachable):
        await goodbye._open(row)
    assert [d.me for d in dials] == [ONIONS[1]]                        # tried, with that address's statement
    # The very last friend: no address runs at all, the notice is still called with its address.
    monkeypatch.setitem(svc._STATE, "hellos", {})
    await svc.write_listener_files(onion=None)
    assert svc._STATE["hellos"] == {} and await svc.hello_for({"shard": 1}) is None
    assert svc.goodbye_hello_for({"shard": 1}).statement.onion_key == ONIONS[1]
    # Once it is delivered or given up, nothing is kept for it.
    async with fr._db() as s:
        await s.execute(text("DELETE FROM friend_houses_goodbyes"))
    await svc.write_listener_files(onion=None)
    assert svc._STATE["hellos"] == {} and svc._STATE["dormant_hellos"] == {}


# ─── R8-FHSCALE-3: the on-demand check is bounded house-wide ──────────────


@requires_db
async def test_on_demand_checks_are_capped_in_flight_and_per_minute_whatever_the_friends_clocks_say(
        mover, monkeypatch) -> None:
    for n in range(1, 11):
        await _put(mover, n, 0)
    presence._CHECKED_ONE.clear()
    presence._CHECK_ONE_TIMES.clear()
    presence._CHECK_ONE_RUNNING["n"] = 0
    # The per-caller shares too (R8-SHARDMOVE-6): another test in this
    # worker may have left a caller's times (CI 49037144771).
    presence._CALLER_TIMES.clear()
    presence._CALLER_RUNNING.clear()
    gate = asyncio.Event()
    dialled: list[str] = []

    async def dial(f, keys, hello, stale):
        dialled.append(f.id)
        await gate.wait()
        return True

    monkeypatch.setattr(presence, "_dial", dial)
    monkeypatch.setattr(svc, "hello_for", svc.hello_for)
    # Every friend at once: only two dial, the rest answer with the current view and no check.
    tasks = [asyncio.ensure_future(presence.check_one(f"f{n}")) for n in range(1, 6)]
    # Wait for the five to settle (two dialling, three answered), not a fixed
    # 0.2 s: each reads the database first, slower on a CI runner (CI 49044909794).
    for _ in range(200):
        if len(dialled) >= 2 and sum(t.done() for t in tasks) >= 3:
            break
        await asyncio.sleep(0.05)
    assert len(dialled) == presence.CHECK_ONE_AT_ONCE == 2
    gate.set()
    out = await asyncio.gather(*tasks)
    assert sorted(o["checked"] for o in out) == [False, False, False, True, True]
    # A restart forgets the per-friend rule: the house-wide minute still holds.
    presence._CHECKED_ONE.clear()
    more = [await presence.check_one(f"f{n}") for n in range(1, 11)]
    assert sum(1 for o in more if o["checked"]) == presence.CHECK_ONE_PER_MINUTE - 2
    assert len(dialled) == presence.CHECK_ONE_PER_MINUTE
    # The minute passes: checks work again.
    presence._CHECK_ONE_TIMES[:] = [t - 61 for t in presence._CHECK_ONE_TIMES]
    presence._CHECKED_ONE.clear()
    assert (await presence.check_one("f9"))["checked"] is True
    presence._CHECKED_ONE.clear()
    presence._CHECK_ONE_TIMES.clear()


@requires_db
async def test_one_device_cannot_take_the_whole_on_demand_budget(mover, monkeypatch) -> None:
    """R8-SHARDMOVE-6: a caller gets 2 a minute and 1 in flight; another device's check still works."""
    for n in range(1, 8):
        await _put(mover, n, 0)
    presence._CHECKED_ONE.clear()
    presence._CHECK_ONE_TIMES.clear()
    presence._CHECK_ONE_RUNNING["n"] = 0
    presence._CALLER_TIMES.clear()
    presence._CALLER_RUNNING.clear()
    gate = asyncio.Event()
    dialled: list[str] = []

    async def dial(f, keys, hello, stale):
        dialled.append(f.id)
        await gate.wait()
        return True

    monkeypatch.setattr(presence, "_dial", dial)
    # In flight: the hammering device gets one dial, its second request is the plain view.
    first = asyncio.ensure_future(presence.check_one("f1", caller="10.0.0.5"))
    for _ in range(200):   # until it dials (a database read first; slow on CI)
        if dialled:
            break
        await asyncio.sleep(0.05)
    second = await presence.check_one("f2", caller="10.0.0.5")
    assert second["checked"] is False and dialled == ["f1"]
    # Another device is not starved: it dials while the first is still in flight.
    other = asyncio.ensure_future(presence.check_one("f3", caller="10.0.0.6"))
    for _ in range(200):
        if len(dialled) >= 2:
            break
        await asyncio.sleep(0.05)
    assert dialled == ["f1", "f3"]
    gate.set()
    assert (await first)["checked"] is True and (await other)["checked"] is True
    # Per minute: the hammering device gets a second check, then no more; the other still can.
    assert (await presence.check_one("f4", caller="10.0.0.5"))["checked"] is True
    assert (await presence.check_one("f5", caller="10.0.0.5"))["checked"] is False
    assert (await presence.check_one("f6", caller="10.0.0.6"))["checked"] is True
    assert presence._CALLER_RUNNING == {}
    presence._CHECKED_ONE.clear()
    presence._CHECK_ONE_TIMES.clear()
    presence._CALLER_TIMES.clear()


# ─── not ready until Tor has the key: the old statement keeps going out ───


async def _moving_not_ready(h, n: int = 1) -> fid.HouseKeys:
    keys = await _put(h, n, 0)
    await _set(f"f{n}", shard=1, moving_from=0, announce_needed=True, move_ready_at=None, peer_proto=2)
    return keys


@requires_db
async def test_a_move_not_yet_loaded_by_tor_keeps_giving_the_old_statement_v1_and_v2(mover, monkeypatch) -> None:
    monkeypatch.setattr(svc, "pq_ready", lambda: True)
    await _moving_not_ready(mover)
    async with fr._db() as s:
        f = await store.friend(s, "f1")
    assert f.shard == 1 and f.moving_from == 0 and f.move_ready is False and f.address_shard == 0
    assert (await svc.hello_for(f)).statement.onion_key == ONIONS[0]
    assert (await svc.hello_pq_for(f)).statement.onion_key == ONIONS[0]
    assert (await svc.hello_for("f1")).statement.onion_key == ONIONS[0]      # by id too
    await _set("f1", move_ready_at=dt.datetime.now(dt.timezone.utc))        # Tor loaded it
    async with fr._db() as s:
        f = await store.friend(s, "f1")
    assert f.address_shard == 1
    assert (await svc.hello_for(f)).statement.onion_key == ONIONS[1]
    assert (await svc.hello_pq_for("f1")).statement.onion_key == ONIONS[1]


@requires_db
async def test_a_call_before_tor_has_the_key_carries_the_old_statement_and_is_no_ack(mover, monkeypatch) -> None:
    keys = await _moving_not_ready(mover)
    log: list = []
    _answering(monkeypatch, keys, log)
    assert await presence.check_all() == 1
    assert ("dial", ONIONS[0]) in log and ("dial", ONIONS[1]) not in log     # the OLD address
    row = await _row("f1")
    assert row["acked"] is None and row["announce"] is True and row["moving_from"] == 0
    # The friend is not nudged to call back on an address that doesn't work yet.
    await _set("f1", move_ready_at=dt.datetime.now(dt.timezone.utc))
    log.clear()
    assert await presence.check_all() == 1
    assert ("dial", ONIONS[1]) in log                                         # now the NEW address
    row = await _row("f1")
    assert row["acked"] is not None and row["announce"] is False


@requires_db
async def test_the_listener_names_the_new_address_only_once_tor_has_the_key(mover, monkeypatch) -> None:
    await _moving_not_ready(mover)
    monkeypatch.setattr(svc, "_listener_folder", lambda: mover.tmp / "lf")
    path = mover.tmp / "lf" / fl.FRIENDS_FILE
    peers, _ = await svc._inputs()
    svc._write_friend_list(peers, {})
    assert next(iter(json.loads(path.read_text()).values()))["shard"] == 0     # still the OLD address, on any socket
    await _set("f1", move_ready_at=dt.datetime.now(dt.timezone.utc))
    peers, _ = await svc._inputs()
    svc._write_friend_list(peers, {})
    assert next(iter(json.loads(path.read_text()).values()))["shard"] == 1


async def _loaded(friend_id: str):
    async with fr._db() as s:
        return (await s.execute(text("SELECT move_loaded_at, move_ready_at FROM friend_houses_friends "
                                     "WHERE id = :i"), {"i": friend_id})).first()


@requires_db
async def test_the_reconcile_notes_a_loaded_key_only_on_a_running_shard_and_ready_waits_for_the_settle(
        mover, monkeypatch) -> None:
    """R8-SHARDMOVE-1: a delivered reload is not a key Tor serves: ready comes
    MOVE_SETTLE_SEC after the reload that included the key, on a later pass."""
    await _moving_not_ready(mover, 1)
    await _put(mover, 2, 0)
    await _set("f2", shard=2, moving_from=0, move_ready_at=None)
    peers, _ = await svc._inputs()
    await svc._moves_ready(peers, {0: ONIONS[0], 1: ONIONS[1]})            # shard 2 isn't running
    loaded1, ready1 = await _loaded("f1")
    loaded2, ready2 = await _loaded("f2")
    assert loaded1 is not None and ready1 is None                          # loaded, NOT ready
    assert loaded2 is None and ready2 is None
    await svc._moves_ready(peers, {})                                       # nothing runs: nothing noted
    assert (await _loaded("f2"))[0] is None
    # The very next pass: still inside the settle time, nothing is ready.
    assert await shard_move.settle() == 0
    async with fr._db() as s:
        assert (await store.friend(s, "f1")).move_ready is False
    # Once the settle time has passed, the next pass marks it ready and tells the friend.
    spawned: list[str] = []
    fake = SimpleNamespace(schedule_reconcile=lambda: mover.reconciles.append("reconcile"),
                           tell_moved_soon=lambda: spawned.append("told"))
    monkeypatch.setattr(shard_move, "_service", lambda: fake)
    later = dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=shard_move.MOVE_SETTLE_SEC + 5)
    monkeypatch.setattr(shard_move, "_now", lambda: later)
    assert await shard_move.settle() == 1                                   # f2 was never loaded
    async with fr._db() as s:
        ready = {f.id: f.move_ready for f in await store.active_friends(s)}
    assert ready == {"f1": True, "f2": False} and spawned == ["told"] and mover.reconciles == ["reconcile"]
    assert await shard_move.settle() == 0                                   # once


def test_a_deferred_or_failed_reload_never_reaches_the_ready_mark() -> None:
    import inspect

    src = inspect.getsource(svc._reconcile)
    deferred = src.index("_reload_later(wait)")
    applied = src.index("await rt.reload(reload_roles)")
    ready = src.index("await _moves_ready(peers, onions)")
    assert deferred < applied < ready                 # past the deferred return and the awaited Tor action
    assert src.count("_moves_ready") == 1


@requires_db
async def test_a_new_move_and_a_lost_key_start_not_ready(mover) -> None:
    for n in (1, 2):
        await _put(mover, n, 0)
    await shard_move.step()
    async with fr._db() as s:
        moved = [f for f in await store.active_friends(s) if f.moving_from is not None]
    assert moved and all(not f.move_ready and f.address_shard == 0 for f in moved)
    await _set(moved[0].id, move_ready_at=dt.datetime.now(dt.timezone.utc))
    a, b = bytes([1]) * 32, bytes([2]) * 32
    await fr.note_shard_onions({0: a, 1: b})
    await fr.note_shard_onions({0: a, 1: bytes([9]) * 32})                  # the new shard's key was lost
    async with fr._db() as s:
        assert (await store.friend(s, moved[0].id)).move_ready is False


@requires_db
async def test_removing_a_friend_whose_new_address_isnt_loaded_says_goodbye_on_the_old_one(mover, dials) -> None:
    keys = await _moving_not_ready(mover)
    await _set("f1", peer_caps=[plugin_wire.FEATURE_UNFRIEND])
    assert await goodbye.queue("f1") is True
    row = next(r for r in await goodbye._pending() if bytes(r["house_key"]) == keys.house_key)
    assert row["shard"] == 0


def test_a_house_still_a_friend_here_is_refused_with_what_to_do() -> None:
    # Testing's real-Tor run: when a removal notice never arrived, both
    # houses said "already friends" and nothing more. Both refusals (a
    # friend file, an incoming request) now say what to do.
    import inspect

    assert "remove it here too, then add it again" in fr.STILL_FRIENDS
    src = inspect.getsource(fr)
    assert src.count("raise FriendingError(STILL_FRIENDS)") == 2
    assert "You're already friends with that house." not in src



def test_the_test_only_shard_size_logs_a_warning(caplog) -> None:
    with caplog.at_level("WARNING", logger=limits.__name__):
        assert limits.warn_if_test_size("2", size=2) is True
    assert "only for test houses" in caplog.text and limits.SHARD_SIZE_ENV in caplog.text
    caplog.clear()
    assert limits.warn_if_test_size("999", size=limits.SHARD_SIZE_DEFAULT) is False   # ignored value: nothing in force


async def test_9d_telling_a_ready_move_waits_for_the_delay(monkeypatch) -> None:
    events: list = []
    spawned: list = []
    monkeypatch.setattr(svc, "spawn", lambda coro, name: spawned.append(coro))

    async def after(fn):
        events.append(("told", fn.__name__))

    async def sleep(secs, *a, **k):
        events.append(("slept", secs))

    monkeypatch.setattr(svc, "_after_reconcile_then", after)
    monkeypatch.setattr(svc.asyncio, "sleep", sleep)
    monkeypatch.setattr(limits, "MOVE_TELL_DELAY_SEC", 0.0)
    svc.tell_moved_soon()
    await spawned.pop()
    assert events == [("told", "_tell_moved")]                  # no delay: told at once, as before
    events.clear()
    monkeypatch.setattr(limits, "MOVE_TELL_DELAY_SEC", 600.0)
    svc.tell_moved_soon()
    assert events == []                                         # nothing yet
    await spawned.pop()
    assert events == [("slept", 600.0), ("told", "_tell_moved")]


def test_fast_transfer_calls_follow_the_tell_delay_too(monkeypatch) -> None:
    # Security's note on 9d: direct_service picked the shard by its own SQL
    # and ignored the test-only tell delay; it now holds the old address the
    # same way FriendRow.tell_shard does.
    from domovoi.friend_houses import direct_service as ds

    ready = dt.datetime.now(dt.timezone.utc)
    row = ["f1", "n", b"h" * 32, b"s" * 32, b"o" * 32, 2, True, False, False, None, None,
           None, None, None, None, None, 1, 0, ready]       # target 1, moving from 0, ready now
    monkeypatch.setattr(limits, "MOVE_TELL_DELAY_SEC", 600.0)
    assert ds._friend_info(row).shard == 0                  # held on the old address
    monkeypatch.setattr(limits, "MOVE_TELL_DELAY_SEC", 0.0)
    assert ds._friend_info(row).shard == 1
    row[17] = None                                          # not moving: its own shard
    monkeypatch.setattr(limits, "MOVE_TELL_DELAY_SEC", 600.0)
    assert ds._friend_info(row).shard == 1


# ─── cycle 160 retest 2: the friend follows; events don't run out ─────────


@requires_db
async def test_9d_a_statement_of_the_same_time_naming_another_address_is_taken(mover) -> None:
    """A house signs its addresses' statements together (one issue time), so
    the friend that holds address 0's must take address 1's of the SAME
    time; never an older one, and the same address again changes nothing."""
    keys = await _put(mover, 1, 0)                  # it holds a statement issued at 100
    old_onion = bytes([0xB1]) * 32
    async with fr._db() as s:
        assert bytes((await s.execute(text(
            "SELECT onion_key FROM friend_houses_friends WHERE id = 'f1'"))).scalar()) == old_onion
    new_onion = bytes([0xC1]) * 32
    async def kept() -> bytes:
        async with fr._db() as s:
            return bytes((await s.execute(text(
                "SELECT onion_key FROM friend_houses_friends WHERE id = 'f1'"))).scalar())

    await presence.saw(keys.house_key, keys.address_statement(new_onion, 99), dialled=old_onion)   # older
    await presence.saw(keys.house_key, keys.address_statement(old_onion, 100), dialled=old_onion)  # same
    assert await kept() == old_onion
    # Retest 3: the same-time statement on the friend's OWN call (a call it
    # began just before the move finished) is not taken.
    await presence.saw(keys.house_key, keys.address_statement(new_onion, 100))
    assert await kept() == old_onion
    # The answer to this house's call on the old address: taken.
    await presence.saw(keys.house_key, keys.address_statement(new_onion, 100), dialled=old_onion)
    assert await kept() == old_onion                # only a claim: held (R8M-FRIEND-2, -6)
    # ... until this house has called that address and been answered there.
    await presence.saw(keys.house_key, keys.address_statement(new_onion, 100), dialled=new_onion)
    assert await kept() == new_onion
    # Then the friend's own call still naming the old address (the flap): ignored.
    await presence.saw(keys.house_key, keys.address_statement(old_onion, 100))
    assert await kept() == new_onion
    # ... and so is the answer on the address the statement itself names.
    await presence.saw(keys.house_key, keys.address_statement(old_onion, 100), dialled=old_onion)
    assert await kept() == new_onion
    a, b = keys.address_statement(old_onion, 100), keys.address_statement(new_onion, 100)
    assert b.supersedes(a, dialled=old_onion) and not b.supersedes(a) and not b.supersedes(a, dialled=new_onion)
    assert not a.supersedes(a, dialled=new_onion)


async def test_a_friend_calling_often_is_one_connected_a_minute_per_address(tmp_path, monkeypatch) -> None:
    """Testing, cycle 160: a fresh session per message made every send a
    "connected" (and a DFH2 one a "pq_pin" too) against the 120 an hour, so
    a lively chat starved presence and a move's finish. Now: one connected
    a minute per address, a pin at most hourly."""
    us = fid.create(tmp_path / "us" / "house-keys.json")
    them = fid.create(tmp_path / "them" / "house-keys.json")
    events: list[tuple[str, str]] = []
    monkeypatch.setattr(fl, "emit", lambda event, **f: events.append((event, f.get("shard", ""))))
    state, servers = await _moving_listener(tmp_path, us, them, moving_to=None)
    try:
        for _ in range(3):
            sess = await _call(servers, 0, us, them)
            await sess.close()
        await servers[0].counted.done(3)
        assert [e for e in events if e[0] == "connected"] == [("connected", "0")]
        sess = await _call(servers, 1, us, them)        # another address: its own minute
        await sess.close()
        await servers[1].counted.done(1)
        assert [e for e in events if e[0] == "connected"] == [("connected", "0"), ("connected", "1")]
        key = next(iter(state._connected_at))            # a minute later: told again
        state._connected_at[key] -= fl.CONNECTED_EVERY_SEC + 1
        sess = await _call(servers, key[1], us, them)
        await sess.close()
        await servers[key[1]].counted.done(4 if key[1] == 0 else 2)
        assert len([e for e in events if e[0] == "connected"]) == 3
    finally:
        await _close(servers)

