"""Friend Houses: accepting a request that replaces a one-sided friendship,
and what may happen while it is accepted (review of PR #251).

The other house is played on the same database: what this house sends is
kept, the friend tables are emptied, and this house "becomes" the other one.
"""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path

import pytest
from sqlalchemy import text

from domovoi.friend_houses import blocking
from domovoi.friend_houses import connect as fc
from domovoi.friend_houses import friending as fr
from domovoi.friend_houses import goodbye, limits, plugin_mail, store
from domovoi.friend_houses import identity as fid
from domovoi.friend_houses import session as fs
from domovoi.tests.conftest import requires_db
from domovoi.tests.friend_houses_testkit import no_tasks_left_behind  # noqa: F401  (autouse)
from domovoi.tests.test_friend_houses_friending import ONION, _other, _request_event, house  # noqa: F401

MIGRATION = Path(__file__).resolve().parents[1] / "db" / "migrations" / "V128__friend_houses_ended.sql"


async def _rows(sql: str, **params) -> list:
    async with fr._db() as s:
        return (await s.execute(text(sql), params)).all()


async def _half_friends(house) -> tuple[fid.HouseKeys, str, str]:
    """Us and B are friends here; B has since removed us and asks again on a
    new friend file. Returns B's keys, the old friend's id, the request's."""
    us = fid.create(fid.keys_path())
    assert us is not None
    async with fr._db() as s:
        await store.set_epoch(s, b"\x01" * 8, "marker")
    b = _other(house.tmp, "b")
    first = await fr.make_invite()
    await fr.on_request(_request_event(first["id"], b, code="111111"))
    old = (await fr.accept((await fr.list_requests())[0]["id"], local_name="Patels"))["friend_id"]
    async with fr._db() as s:  # the first accept was delivered
        await store.delete_requests_for(s, b.house_key)
    second = await fr.make_invite()
    await fr.on_request(_request_event(second["id"], b, code="222222"))
    request = [r for r in await fr.list_requests() if r["direction"] == "in"][0]
    return b, old, request["id"]


async def _friend_ids() -> list[str]:
    return [f["id"] for f in await fr.list_friends()]


@pytest.fixture
def meanwhile(monkeypatch):
    """Run something after accept's first look, before it takes any lock."""
    real = plugin_mail.lock_friend_to_remove
    state: dict = {}

    async def hooked(s, friend_id):
        todo = state.pop("do", None)
        if todo is not None:
            await todo()
        await real(s, friend_id)

    monkeypatch.setattr(plugin_mail, "lock_friend_to_remove", hooked)
    monkeypatch.setattr(blocking, "_service", fr._service, raising=False)
    return state


@requires_db
async def test_a_replacing_accept_reaches_the_other_house_and_both_are_friends(house, monkeypatch) -> None:
    b, old, request_id = await _half_friends(house)
    us = fid.load()
    result = await fr.accept(request_id, local_name="Patels")
    assert await _friend_ids() == [result["friend_id"]] and result["friend_id"] != old
    row = (await _rows("SELECT state, reach_gift, reach_public FROM friend_houses_requests WHERE id = :i",
                       i=request_id))[0]
    assert row[0] == "accepted" and row[1] is not None and row[2] is not None

    sent: list = []

    class _Sess:
        async def send(self, kind, body=b""):
            sent.append((kind, body))

        async def recv(self, timeout=60):
            return fs.Kind.ACCEPT_OK, b""

        async def close(self):
            pass

    async def open_session(socks, *, onion, keys, me, friend, timeout=0):
        assert friend.house_key == b.house_key
        return _Sess()

    monkeypatch.setattr(fc, "open_session", open_session)
    await fr.deliver_pending()
    assert [k for k, _ in sent] == [fs.Kind.ACCEPT] and sent[0][1] == bytes(row[1])

    # Now this database is B's: it asked us and waits.
    statement = us.address_statement(ONION, int(time.time()))
    async with fr._db() as s:
        for table in ("friend_houses_friends", "friend_houses_requests", "friend_houses_invites",
                      "friend_houses_goodbyes", "friend_houses_ended"):
            await s.execute(text(f"DELETE FROM {table}"))
        await store.insert_request(
            s, id="rout", direction="out", state="sent", house_key=us.house_key, session_key=us.session_key,
            their_name="Us", local_name="Us", code="222222", invite_id="c" * 32, reach_public=b"\x07" * 32,
            reach_gift=b"\x08" * 32, friend_file="x", days=5, shard=0)
    monkeypatch.setattr(fid, "keys_path", lambda: house.tmp / "b" / "house-keys.json")
    assert fid.load().house_key == b.house_key
    assert await fr.on_accepted({"event": "accepted", "house": us.house_key.hex(),
                                 "statement": statement.to_bytes().hex(),
                                 "reach_private": sent[0][1].hex()}) is True
    assert [f["name"] for f in await fr.list_friends()] == ["Us"]


@requires_db
async def test_a_decline_during_a_replacing_accept_adds_nobody(house, meanwhile) -> None:
    _, old, request_id = await _half_friends(house)

    async def decline():
        assert await fr.decline(request_id) is True

    meanwhile["do"] = decline
    with pytest.raises(fr.FriendingError, match="isn't waiting"):
        await fr.accept(request_id, local_name="Patels")
    assert await _friend_ids() == [old]
    assert (await fr.list_friends())[0]["code"] == "111111"


@requires_db
async def test_a_block_during_a_replacing_accept_leaves_the_house_blocked(house, meanwhile) -> None:
    b, old, request_id = await _half_friends(house)

    async def block():
        await blocking.block(old, new_address=False)

    meanwhile["do"] = block
    with pytest.raises(fr.FriendingError, match="isn't waiting"):
        await fr.accept(request_id, local_name="Patels")
    assert await _friend_ids() == []
    assert await blocking.is_blocked(b.house_key)


@requires_db
async def test_a_block_list_entry_is_read_under_the_lock(house, meanwhile) -> None:
    """The house blocked while the request's row is still there."""
    b, old, request_id = await _half_friends(house)

    async def block_entry():
        async with fr._db() as s:
            await s.execute(text("INSERT INTO friend_houses_blocked (house_key, name) VALUES (:h, 'B')"),
                            {"h": b.house_key})

    meanwhile["do"] = block_entry
    with pytest.raises(fr.FriendingError, match="You blocked"):
        await fr.accept(request_id, local_name="Patels")
    assert await _friend_ids() == [old]


@requires_db
async def test_an_add_during_a_replace_waits_and_the_limit_holds(house, monkeypatch) -> None:
    """A friend file asked for while the old friend is already deleted (not
    committed) waits, then counts what the replace left: the new friend, and
    the place the used friend file gave back, which is all it can take."""
    _, old, request_id = await _half_friends(house)
    async with fr._db() as s:  # one friend and one open file (the second); the limit is what there is
        await store.patch_settings(s, {"max_friends": limits.CLOSE_MAX})
        while await store.friend_count(s) < limits.CLOSE_MAX:
            await store.insert_invite(s, invite_id=os.urandom(16).hex(), label=None, days=3, created_by="t")
    real = store.assign_shard
    tasks: list[asyncio.Task] = []

    async def assign_shard(s, **kw):
        monkeypatch.setattr(store, "assign_shard", real)
        tasks.append(asyncio.create_task(fr.make_invite()))
        await asyncio.sleep(1.0)
        assert not tasks[0].done(), "it didn't wait for the replace"
        return await real(s, **kw)

    monkeypatch.setattr(store, "assign_shard", assign_shard)
    result = await fr.accept(request_id, local_name="Patels")
    await asyncio.wait_for(tasks[0], 30)
    assert await _friend_ids() == [result["friend_id"]]
    async with fr._db() as s:
        assert await store.friend_count(s) == limits.CLOSE_MAX


@requires_db
async def test_a_refused_replace_leaves_the_old_friendship_and_the_request(house, monkeypatch) -> None:
    _, old, request_id = await _half_friends(house)

    async def clash(*a, **k):
        return True

    monkeypatch.setattr(store, "address_clash", clash)
    with pytest.raises(fr.FriendingError, match="clashes"):
        await fr.accept(request_id, local_name="Patels")
    assert await _friend_ids() == [old]
    assert (await _rows("SELECT state FROM friend_houses_requests WHERE id = :i", i=request_id))[0][0] == "waiting"


@requires_db
async def test_a_decline_after_the_accept_takes_nothing_back(house) -> None:
    _, _, request_id = await _half_friends(house)
    await fr.accept(request_id, local_name="Patels")
    assert await fr.decline(request_id) is False
    async with fr._db() as s:
        assert await store.delete_request(s, request_id, states=("waiting",)) is False
    assert len(await _rows("SELECT 1 FROM friend_houses_requests WHERE id = :i", i=request_id)) == 1


@requires_db
@pytest.mark.parametrize("how", ["withdrawn", "expired and full", "expired"])
async def test_an_accept_for_a_request_that_is_gone_makes_no_friend(house, how) -> None:
    fid.create(fid.keys_path())
    a = _other(house.tmp, "a")
    async with fr._db() as s:
        await store.set_epoch(s, b"\x01" * 8, "marker")
        await store.insert_request(
            s, id="rout", direction="out", state="sent", house_key=a.house_key, session_key=a.session_key,
            their_name="A", local_name="A", code="222222", invite_id="c" * 32, reach_public=b"\x07" * 32,
            reach_gift=b"\x08" * 32, friend_file="x", days=5, shard=0)
    if how == "withdrawn":
        assert await fr.withdraw("rout") is True
    else:
        async with fr._db() as s:
            await s.execute(text("UPDATE friend_houses_requests SET expires_at = now() - interval '1 minute'"))
            if how == "expired and full":
                await store.patch_settings(s, {"max_friends": limits.CLOSE_MAX})
                for _ in range(limits.CLOSE_MAX):
                    await store.insert_invite(s, invite_id=os.urandom(16).hex(), label=None, days=3,
                                              created_by="t")
    assert await fr.on_accepted({"event": "accepted", "house": a.house_key.hex(),
                                 "statement": a.address_statement(ONION, int(time.time())).to_bytes().hex(),
                                 "reach_private": (b"\x44" * 32).hex()}) is True
    assert len(await _friend_ids()) == (1 if how == "expired" else 0)


# ─── removal and its notice: both or neither ─────────────────────────────


@requires_db
@pytest.mark.parametrize("fails", [None, "store_notice", "note_ended"])
async def test_a_removal_and_its_notice_happen_together(house, monkeypatch, fails) -> None:
    b, old, request_id = await _half_friends(house)
    if fails:
        async def boom(*a, **k):
            raise RuntimeError("boom")

        monkeypatch.setattr(goodbye, fails, boom)
        with pytest.raises(RuntimeError):
            await fr.unfriend(old)
    else:
        assert await fr.unfriend(old) is True
    notices = await _rows("SELECT 1 FROM friend_houses_goodbyes WHERE house_key = :h", h=b.house_key)
    friends = await _friend_ids()
    assert (friends, len(notices)) == (([old], 0) if fails else ([], 1))


# ─── the ended friendships ───────────────────────────────────────────────


@requires_db
async def test_hundreds_of_ended_friendships_never_stop_a_removal(house) -> None:
    async with fr._db() as s:
        for n in range(400):
            await goodbye.note_ended(s, n.to_bytes(32, "big"), b"\x06" * 16)
        for t in range(12):
            await goodbye.note_ended(s, b"\x05" * 32, bytes([t]) * 16)
        assert len(await goodbye._ended(s, b"\x05" * 32)) == goodbye.ENDED_KEEP
        await s.execute(text("UPDATE friend_houses_ended SET ended_at = now() - interval '31 days' "
                             "WHERE house_key <> :h"), {"h": b"\x05" * 32})
        assert await goodbye._ended(s, (1).to_bytes(32, "big")) == []
        await goodbye.note_ended(s, b"\x09" * 32, b"\x0a" * 16)
    assert (await _rows("SELECT count(*) FROM friend_houses_ended"))[0][0] == goodbye.ENDED_KEEP + 1
    assert goodbye.ENDED_DAYS > goodbye.KEEP_DAYS


@requires_db
async def test_the_update_moves_the_history_out_of_the_settings_row(house) -> None:
    async with fr._db() as s:
        await store.patch_settings(s, {"house_name": "Kept", "fh_ended_friendships": {
            "05" * 32: ["06" * 16, "07" * 16], "not hex": ["06" * 16], "08" * 32: "junk"}})
    sql = "\n".join(line for line in MIGRATION.read_text(encoding="utf-8").splitlines()
                    if not line.startswith("--"))
    statements = [p.strip() for p in sql.split(";") if p.strip()]
    async with fr._db() as s:
        for statement in statements:
            await s.execute(text(statement))
        for statement in statements:  # again: nothing changes
            await s.execute(text(statement))
        assert sorted(await goodbye._ended(s, b"\x05" * 32)) == ["06" * 16, "07" * 16]
        # A small history also stays, for a rollback to 1.6.1 (V128's header).
        kept = await store.household_settings(s)
        assert set(kept) == {"house_name", "fh_ended_friendships"}
        assert kept["fh_ended_friendships"]["05" * 32] == ["06" * 16, "07" * 16]


# ─── lock order ──────────────────────────────────────────────────────────


async def test_set_close_takes_the_friend_row_before_the_state_row() -> None:
    """A plugin mail send locks the friend, then the state row
    (plugin_mail's lock order); the other order deadlocks with it."""
    seen: list[str] = []

    class Result:
        def first(self):
            return (False,)

        def scalar(self):
            return 0

    class Session:
        async def execute(self, q, params=None):
            seen.append(str(q))
            return Result()

    assert await store.set_close(Session(), "f1", True) == "ok"
    locks = [q for q in seen if "FOR " in q]
    assert "friend_houses_friends" in locks[0] and "FOR NO KEY UPDATE" in locks[0]
    assert "friend_houses_state" in locks[1]


async def test_a_removal_takes_the_locks_in_plugin_mails_order() -> None:
    seen: list[str] = []

    class Session:
        async def execute(self, q, params=None):
            seen.append(str(q))
            return []

    await plugin_mail.lock_friend_to_remove(Session(), "f1")
    tables = ["friend_houses_friends", "friend_houses_plugin_pairs", "friend_houses_plugin_sender",
              "friend_houses_state"]
    assert [next(t for t in tables if t in q) for q in seen] == tables


@pytest.mark.parametrize("state, tries", [("40P01", 3), ("23505", 1)])
async def test_only_a_deadlock_is_tried_again(state, tries) -> None:
    ran: list[int] = []

    class Boom(Exception):
        sqlstate = state

    async def run():
        ran.append(1)
        raise Boom()

    with pytest.raises(Boom):
        await plugin_mail.retry_transient(run)
    assert len(ran) == tries
