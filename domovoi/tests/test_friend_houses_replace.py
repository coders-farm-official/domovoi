"""Friend Houses: accepting a request that replaces a one-sided friendship,
and what may happen while it is accepted (review of PR #251).

The other house is played on the same database: what this house sends is
kept, the friend tables are emptied, and this house "becomes" the other one.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from domovoi.friend_houses import blocking
from domovoi.friend_houses import connect as fc
from domovoi.friend_houses import friend_file as ff
from domovoi.friend_houses import friending as fr
from domovoi.friend_houses import goodbye, limits, plugin_mail, store
from domovoi.friend_houses import identity as fid
from domovoi.friend_houses import pairing as fp
from domovoi.friend_houses import session as fs
from domovoi.tests.conftest import requires_db
from domovoi.tests.friend_houses_testkit import no_tasks_left_behind  # noqa: F401  (autouse)
from domovoi.tests.test_friend_houses_friending import ONION, _other, _request_event, house  # noqa: F401

MIGRATION = Path(__file__).resolve().parents[1] / "db" / "migrations" / "V128__friend_houses_ended.sql"


async def _rows(sql: str, **params) -> list:
    async with fr._db() as s:
        return (await s.execute(text(sql), params)).all()


async def _delivered() -> None:
    """The waiting accepts get through, by the real delivery pass."""
    class _Sess:
        async def send(self, kind, body=b""):
            pass

        async def recv(self, timeout=60):
            return fs.Kind.ACCEPT_OK, b""

        async def close(self):
            pass

    async def open_session(*_a, **_k):
        return _Sess()

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(fc, "open_session", open_session)
        await fr.deliver_pending()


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
    await _delivered()  # the first accept
    second = await fr.make_invite()
    await fr.on_request(_request_event(second["id"], b, code="222222"))
    request = [r for r in await fr.list_requests() if r["direction"] == "in"][0]
    return b, old, request["id"]


async def _friend_ids() -> list[str]:
    return [f["id"] for f in await fr.list_friends()]


@pytest.fixture
def meanwhile(monkeypatch):
    """Run something after accept's first look, before it takes any lock."""
    real = store.close_gate
    state: dict = {}

    async def hooked(s):
        todo = state.pop("do", None)
        if todo is not None:
            await todo()
        await real(s)

    monkeypatch.setattr(store, "close_gate", hooked)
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


# ─── removal and its notice: both or neither ─────────────────────────────


@requires_db
@pytest.mark.parametrize("fails", [None, "store_notice", "note_ended"])
async def test_a_removal_and_its_notice_happen_together(house, monkeypatch, fails) -> None:
    b, old, request_id = await _half_friends(house)
    if fails:
        async def boom(*a, **k):
            raise RuntimeError("boom")

        monkeypatch.setattr(goodbye, fails, boom)
        with pytest.raises(fr.FriendingError, match="nothing changed"):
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


# ─── the two houses agree (review 3 of PR #251) ──────────────────────────


@requires_db
async def test_a_double_accept_never_deletes_the_accept_before_it_is_sent(house, monkeypatch) -> None:
    fid.create(fid.keys_path())
    async with fr._db() as s:
        await store.set_epoch(s, b"\x01" * 8, "marker")
    b = _other(house.tmp, "b")
    made = await fr.make_invite()
    await fr.on_request(_request_event(made["id"], b, code="111111"))
    request_id = (await fr.list_requests())[0]["id"]
    real = store.friend_by_house

    async def first_accept_lands_between(s, house_key):
        monkeypatch.setattr(store, "friend_by_house", real)
        await fr.accept(request_id, local_name="Patels")
        return await real(s, house_key)

    monkeypatch.setattr(store, "friend_by_house", first_accept_lands_between)
    with pytest.raises(fr.FriendingError, match="still one of your friend"):
        await fr.accept(request_id, local_name="Patels")
    assert (await _rows("SELECT state FROM friend_houses_requests WHERE id = :i", i=request_id))[0][0] == "accepted"


@requires_db
async def test_a_repeat_request_from_a_listed_house_says_so(house) -> None:
    await _half_friends(house)
    assert [(r["again"], r["unconfirmed"]) for r in await fr.list_requests() if r["direction"] == "in"] == [
        (True, False)]


# ─── this house asked (A), then took it back or let it expire ────────────


async def _asked(house, monkeypatch, before=None) -> tuple[fid.HouseKeys, fid.HouseKeys, str]:
    """This house imports B's friend file and its request is delivered, all
    through the real functions (B's side of the pairing is faked on the
    wire). Returns both houses' keys and the request's id."""
    a = fid.create(fid.keys_path())
    b = _other(house.tmp, "b")
    async with fr._db() as s:
        await store.set_epoch(s, b"\x01" * 8, "marker")

    async def open_stream(socks, *, onion, timeout=0, own_cut=False):
        return None, SimpleNamespace(close=lambda: None)

    async def ask(r, w, **_kw):
        return "222222"

    monkeypatch.setattr(fc, "open_stream", open_stream)
    monkeypatch.setattr(fp, "ask", ask)
    file_text = ff.make(b, pairing_onion=bytes([9]) * 32, invite_id=os.urandom(16),
                        expires_day=int(time.time() // 86400) + 5, name="B").to_text()
    if before is not None:
        await before(b)
    request_id = (await fr.send_request(file_text, local_name="B"))["id"]
    await fr.deliver_pending()
    assert [(r["state"], r["code"]) for r in await fr.list_requests()] == [("sent", "222222")]
    return a, b, request_id


def _their_accept(b: fid.HouseKeys) -> dict:
    return {"event": "accepted", "house": b.house_key.hex(),
            "statement": b.address_statement(ONION, int(time.time())).to_bytes().hex(),
            "reach_private": (b"\x44" * 32).hex()}


async def _way_in() -> list:
    from domovoi.friend_houses import service as svc

    peers, _ = await svc._inputs()
    return [p.house_key for p in peers if not p.outbound_only]


@requires_db
async def test_taking_a_request_back_closes_their_way_in_at_once(house, monkeypatch) -> None:
    _, b, request_id = await _asked(house, monkeypatch)
    assert await _way_in() == [b.house_key]
    assert await fr.withdraw(request_id) is True
    assert await _way_in() == []
    # Their accept, had it been in flight, is neither taken nor acknowledged.
    assert await fr.on_accepted(_their_accept(b)) is fr.DECLINED
    assert await _friend_ids() == []


@requires_db
async def test_an_expired_request_never_becomes_a_friendship(house, monkeypatch) -> None:
    _, b, _ = await _asked(house, monkeypatch)
    async with fr._db() as s:
        await s.execute(text("UPDATE friend_houses_requests SET expires_at = now() - interval '1 minute'"))
    assert await _way_in() == []
    assert await fr.on_accepted(_their_accept(b)) is fr.DECLINED
    await fr.deliver_pending()  # the sweep
    assert await fr.on_accepted(_their_accept(b)) is fr.DECLINED
    assert await _friend_ids() == [] and await _rows("SELECT 1 FROM friend_houses_requests") == []


# ─── this house accepted (B), and they never take it ─────────────────────


async def _accepted(house, monkeypatch, fails: type[Exception]) -> tuple[fid.HouseKeys, str]:
    """This house accepts a request whose accept then never gets through."""
    fid.create(fid.keys_path())
    async with fr._db() as s:
        await store.set_epoch(s, b"\x01" * 8, "marker")
    a = _other(house.tmp, "a")
    _tor_proven(monkeypatch)

    async def open_session(*_a, **_k):
        raise fails("nope")

    monkeypatch.setattr(fc, "open_session", open_session)
    made = await fr.make_invite()
    await fr.on_request(_request_event(made["id"], a, code="111111"))
    friend = (await fr.accept((await fr.list_requests())[0]["id"], local_name="Patels"))["friend_id"]
    return a, friend


async def _runs() -> dict:
    """kind -> (days, tries)."""
    stored = (await _rows("SELECT give_up_runs FROM friend_houses_friends"))[0][0]
    return {kind: (v[0], v[1]) for kind, v in fr._runs(stored).items() if kind in fr._RUN_KINDS}


async def _store_runs(runs: object) -> None:
    async with fr._db() as s:
        await s.execute(text("UPDATE friend_houses_friends SET give_up_runs = CAST(:r AS jsonb)"),
                        {"r": json.dumps(runs)})


async def _next_day(days: int = 1) -> None:
    """Everything stored happened ``days`` earlier."""
    def back(day: str) -> str:
        return (date.fromisoformat(day) - timedelta(days=days)).isoformat()

    stored = fr._runs((await _rows("SELECT give_up_runs FROM friend_houses_friends"))[0][0])
    await _store_runs({k: back(v) if isinstance(v, str) else [v[0], v[1], back(v[2])] for k, v in stored.items()})


def _tor_proven(monkeypatch) -> None:
    """This house's Tor is shown to work (test_friend_houses_give_up)."""
    async def works(_house_key):
        return True

    monkeypatch.setattr(fr, "_our_tor_works", works)


def _fail(monkeypatch, fails: type[Exception]) -> None:
    async def open_session(*_a, **_k):
        raise fails("nope")

    monkeypatch.setattr(fc, "open_session", open_session)


@requires_db
@pytest.mark.parametrize("fails, days", [(fs.AcceptRefused, 3), (fc.Gone, 14)], ids=["refused", "silent"])
async def test_an_accept_never_taken_is_given_up_after_days_of_trying(house, monkeypatch, fails, days) -> None:
    a, friend = await _accepted(house, monkeypatch, fails)
    monkeypatch.setattr(fr, "GIVE_UP_REFUSED_TRIES", 2)
    monkeypatch.setattr(fr, "GIVE_UP_SILENT_TRIES", 2)
    for _ in range(days - 1):
        await fr.deliver_pending()
        await fr.deliver_pending()  # tries enough, days not yet
        await _next_day()
    assert await _friend_ids() == [friend]
    await fr.deliver_pending()
    assert await _friend_ids() == [] and await fr.list_requests() == []
    notice = await fr.notice()
    assert notice["kind"] == "not_completed" and "wasn't completed" in notice["text"] and "Patels" in notice["text"]
    assert len(await _rows("SELECT 1 FROM friend_houses_goodbyes WHERE house_key = :h", h=a.house_key)) == 1


@requires_db
@pytest.mark.parametrize("ours", [fs.SessionRefused, fs.ClosedBeforeAnswer, fc.Unreachable],
                         ids=["not-ready", "closed", "no-tor"])
async def test_time_passing_and_our_own_failures_give_nothing_up(house, monkeypatch, ours) -> None:
    """M1: one refusal, this house off for a month, then a failure of its own."""
    _, friend = await _accepted(house, monkeypatch, fs.AcceptRefused)
    monkeypatch.setattr(fr, "GIVE_UP_REFUSED_TRIES", 1)
    await fr.deliver_pending()
    async with fr._db() as s:
        await s.execute(text("UPDATE friend_houses_friends SET unconfirmed_since = now() - interval '30 days'"))
    await _next_day()
    _fail(monkeypatch, ours)
    for _ in range(3):
        await fr.deliver_pending()
        await _next_day()
    assert await _friend_ids() == [friend]
    assert await _runs() == {"refused": (1, 1)}


@requires_db
async def test_a_house_off_every_night_still_counts_its_refusals(house, monkeypatch) -> None:
    """L3: each kind keeps its own days."""
    await _accepted(house, monkeypatch, fs.AcceptRefused)
    monkeypatch.setattr(fr, "GIVE_UP_REFUSED_DAYS", 2)
    monkeypatch.setattr(fr, "GIVE_UP_REFUSED_TRIES", 2)
    await fr.deliver_pending()
    _fail(monkeypatch, fc.Gone)  # the night
    await fr.deliver_pending()
    assert await _runs() == {"refused": (1, 1)}  # a day it refused isn't a silent one
    await _next_day()
    _fail(monkeypatch, fs.AcceptRefused)
    await fr.deliver_pending()
    assert await _friend_ids() == []


@requires_db
async def test_found_by_day_and_gone_by_night_is_never_given_up(house, monkeypatch) -> None:
    """The docs' "can't be found for 14 days": nights with no descriptor add
    nothing while days find the house, however the day's try then fails."""
    _, friend = await _accepted(house, monkeypatch, fc.Gone)
    monkeypatch.setattr(fr, "GIVE_UP_SILENT_DAYS", 2)
    monkeypatch.setattr(fr, "GIVE_UP_SILENT_TRIES", 1)

    async def through_then_nothing(*_a, **_k):
        fc._REACHED[_a_key[0]] = time.monotonic()
        raise fs.SessionRefused("no answer in time")

    _a_key = [(await _rows("SELECT house_key FROM friend_houses_friends"))[0][0]]
    monkeypatch.setattr(fc, "_REACHED", {})
    for _ in range(4):
        _fail(monkeypatch, fc.Gone)  # the night before
        await fr.deliver_pending()
        monkeypatch.setattr(fc, "open_session", through_then_nothing)
        await fr.deliver_pending()
        _fail(monkeypatch, fc.Gone)  # that evening
        await fr.deliver_pending()
        assert await _runs() == {}
        await _next_day()
    assert await _friend_ids() == [friend]


@requires_db
async def test_only_days_in_a_row_add_up(house, monkeypatch) -> None:
    await _accepted(house, monkeypatch, fc.Gone)
    await fr.deliver_pending()
    await _next_day()
    await fr.deliver_pending()
    assert await _runs() == {"silent": (2, 2)}
    await _next_day(2)  # a day with no countable try
    await fr.deliver_pending()
    assert await _runs() == {"silent": (1, 1)}


def test_a_clock_stepping_back_and_forth_counts_each_day_once() -> None:
    runs: dict = {}
    first = date(2026, 12, 24)
    for n in range(20):
        fr._count(runs, "silent", first + timedelta(days=n % 2))
    assert runs["silent"][0] == 2
    for n in range(20):  # or jumping further: nothing adds up
        fr._count(runs, "refused", first + timedelta(days=10 * (n % 2)))
    assert runs["refused"][0] == 1


BAD_RUNS = ['"x"', '[1, 2]', '5', 'true', '{"silent": [1, 2]}', '{"other": [99, 999, "2026-01-01"]}',
            '{"silent": {"days": 99}}', '{"silent": [99, 999, 5]}', '{"silent": [99, 999, "soon"]}',
            '{"silent": [1e30, 999, "2026-01-01"]}', '{"silent": [99, 100000000000000000000, "2026-01-01"]}',
            '{"silent": [true, 999, "2026-01-01"]}', '{"there": [1]}', '{"silent": [[99], 999, "2026-01-01"]}',
            '{"refused": [99, 999, "2026-01-01"], "silent": "x"}']


@pytest.mark.parametrize("stored", BAD_RUNS)
def test_a_damaged_count_reads_as_empty(stored) -> None:
    assert fr._runs(json.loads(stored)) == {}


@requires_db
@pytest.mark.parametrize("stored", ['"x"', '[1, 2]', '{"other": [99, 999, "2026-01-01"]}'])
async def test_a_damaged_count_never_stops_the_pass(house, monkeypatch, stored) -> None:
    a, friend = await _accepted(house, monkeypatch, fc.Gone)
    async with fr._db() as s:
        await s.execute(text("UPDATE friend_houses_friends SET give_up_runs = CAST(:r AS jsonb)"), {"r": stored})
    assert await fr.give_up(a.house_key) is False
    await fr.deliver_pending()
    assert await _runs() == {"silent": (1, 1)} and await _friend_ids() == [friend]


@requires_db
async def test_a_confirmation_between_the_decision_and_the_removal_wins(house, monkeypatch, meanwhile) -> None:
    """L1."""
    a, friend = await _accepted(house, monkeypatch, fc.Gone)
    today = (await _rows("SELECT CAST(now() AS date)"))[0][0].isoformat()
    await _store_runs({"refused": [99, 999, today]})

    async def they_confirm() -> None:
        await fr.confirmed(a.house_key)

    meanwhile["do"] = they_confirm
    assert await fr.give_up(a.house_key) is False
    assert await _friend_ids() == [friend] and await fr.notice() is None
    assert await _rows("SELECT 1 FROM friend_houses_goodbyes") == []


@requires_db
async def test_a_new_request_from_them_is_never_given_up_over(house, monkeypatch) -> None:
    """M2: they ask again (their accept row goes), and the old friendship's
    days are up."""
    a, friend = await _accepted(house, monkeypatch, fc.Gone)
    await fr.deliver_pending()
    second = await fr.make_invite()
    today = (await _rows("SELECT CAST(now() AS date)"))[0][0].isoformat()
    await _store_runs({"silent": [99, 999, today]})
    await fr.on_request(_request_event(second["id"], a, code="222222"))
    assert await _runs() == {}
    await _store_runs({"orphan": [99, 999, today]})
    await fr.deliver_pending()
    assert await _friend_ids() == [friend]
    assert [(r["state"], r["code"]) for r in await fr.list_requests()] == [("waiting", "222222")]
    # Were the friendship given up all the same, the request would stay.
    assert await fr.drop_friend(friend, tell=True, keep_waiting=True) is True
    assert [(r["state"], r["code"]) for r in await fr.list_requests()] == [("waiting", "222222")]


@requires_db
async def test_an_orphan_is_given_up_by_days_this_house_was_up(house, monkeypatch) -> None:
    await _accepted(house, monkeypatch, fc.Gone)
    async with fr._db() as s:
        await s.execute(text("DELETE FROM friend_houses_requests"))
        await s.execute(text("UPDATE friend_houses_friends SET unconfirmed_since = now() - interval '30 days'"))
    monkeypatch.setattr(fr, "GIVE_UP_ORPHAN_DAYS", 2)
    await fr.deliver_pending()
    await fr.deliver_pending()
    assert await _runs() == {"orphan": (1, 2)}
    assert [f["unconfirmed"] for f in await fr.list_friends()] == [False]  # nothing is being sent
    await _next_day()
    await fr.deliver_pending()
    assert await _friend_ids() == []


@requires_db
async def test_their_request_waits_no_longer_than_their_own_does(house, monkeypatch) -> None:
    """L5: the friend file's time, not a month."""
    fid.create(fid.keys_path())
    async with fr._db() as s:
        await store.set_epoch(s, b"\x01" * 8, "marker")
    made = await fr.make_invite(days=7)
    await fr.on_request(_request_event(made["id"], _other(house.tmp, "a")))
    assert 6 <= (await _rows("SELECT extract(day FROM expires_at - now()) FROM friend_houses_requests"))[0][0] <= 8


@requires_db
async def test_notices_wait_side_by_side(house, monkeypatch) -> None:
    """L6."""
    async with fr._db() as s:
        for name in ("one", "two"):
            await fr._set_notice(s, {"kind": "not_completed", "text": name, "at": "now"})
    assert [n["text"] for n in await fr.notices()] == ["two", "one"]
    await fr.make_invite()  # a new file answers a "file closed" notice only
    assert len(await fr.notices()) == 2
    await fr.dismiss_notice()
    assert await fr.notices() == []


@requires_db
async def test_a_blocks_new_address_waits_until_tor_has_handed_it_over(house, monkeypatch) -> None:
    """L3 and L4."""
    _, old, _ = await _half_friends(house)
    async with fr._db() as s:
        await s.execute(text(
            "INSERT INTO friend_houses_goodbyes (house_key, friend_name, session_key, onion_key, msg_id, envelope) "
            "SELECT house_key, 'x', session_key, onion_key, :m, '\\x00' FROM friend_houses_friends"),
            {"m": b"\x07" * 16})
    onions, asked, works = {0: b"x"}, [], []

    async def move(*shards):
        asked.append(shards)
        if works:
            onions[0] = b"y"
        return bool(works)

    fake = fr._service()
    fake.move_to_new_address, fake.tor_wanted, fake.shard_onions = move, lambda: False, lambda: dict(onions)
    monkeypatch.setattr(blocking, "_service", lambda: fake)
    assert (await blocking.block(old))["new_address"] is False
    assert await _rows("SELECT 1 FROM friend_houses_goodbyes") == []
    assert asked == [] and await blocking.unfinished() is True
    fake.tor_wanted = lambda: True
    await blocking.finish_blocks()  # asked for, and nothing moved
    assert asked == [(0,)] and await blocking.unfinished() is True
    works.append(1)
    await blocking.finish_blocks()
    assert asked == [(0,), (0,)] and await blocking.unfinished() is False
    await blocking.finish_blocks()
    assert len(asked) == 2  # once handed over, never again


@requires_db
async def test_a_queued_notice_waits_while_this_house_asks_again(house, monkeypatch) -> None:
    """L2: held while the request is out, sent if it ends with no friendship."""
    async def queued(b: fid.HouseKeys) -> None:
        async with fr._db() as s:
            await s.execute(text(
                "INSERT INTO friend_houses_goodbyes (house_key, friend_name, session_key, onion_key, msg_id, "
                "envelope, expires_at) VALUES (:h, 'x', :k, :k, :m, '\\x00', now() + interval '1 minute')"),
                {"h": b.house_key, "k": b.session_key, "m": b"\x07" * 16})

    _, b, request_id = await _asked(house, monkeypatch, before=queued)
    assert await goodbye._pending() == [] and await goodbye._pending(b.house_key) == []
    await goodbye._expire()  # held: it keeps its seven days
    assert (await _rows("SELECT expires_at > now() + interval '6 days' FROM friend_houses_goodbyes"))[0][0]
    assert await fr.withdraw(request_id) is True
    assert [r["house_key"] for r in await goodbye._pending(b.house_key)] == [b.house_key]


@requires_db
async def test_a_full_house_can_still_accept_a_house_it_already_lists(house, monkeypatch) -> None:
    """Accepting an "again" request adds nobody."""
    b, old, request_id = await _half_friends(house)

    async def one(_s):
        return 1

    monkeypatch.setattr(store, "friend_max", one)
    async with fr._db() as s:
        assert await store.is_full(s) is True
    assert [r["again"] for r in await fr.list_requests() if r["id"] == request_id] == [True]
    new = (await fr.accept(request_id, local_name="Patels"))["friend_id"]
    assert await _friend_ids() == [new] and new != old


@requires_db
async def test_a_request_kept_past_a_removal_still_uses_up_its_friend_file(house, monkeypatch) -> None:
    """L1: a repeat request leaves its file open; accepting it closes it,
    also when the old friendship has gone meanwhile."""
    _, old, request_id = await _half_friends(house)
    assert await fr.drop_friend(old, removed_by_them=True) is True
    open_files = "SELECT 1 FROM friend_houses_invites WHERE used_at IS NULL AND cancelled_at IS NULL"
    assert len(await _rows(open_files)) == 1
    await fr.accept(request_id, local_name="Patels")
    assert await _rows(open_files) == []


@requires_db
async def test_only_a_call_from_them_confirms_a_friendship(house, monkeypatch) -> None:
    """This house's own calls out prove nothing (a house that only asked
    takes them too); their call here does."""
    from domovoi.friend_houses import presence

    a, friend = await _accepted(house, monkeypatch, fc.Gone)
    monkeypatch.setattr(fr, "GIVE_UP_SILENT_DAYS", 1)
    monkeypatch.setattr(fr, "GIVE_UP_SILENT_TRIES", 1)
    await presence.saw(a.house_key)  # what every call of ours records
    assert [r[0] is None for r in await _rows("SELECT unconfirmed_since FROM friend_houses_friends")] == [False]
    presence.note_call(a.house_key)  # what their call here does, then records
    await presence.saw(a.house_key)
    await fr.deliver_pending()
    assert await _friend_ids() == [friend]
    import inspect

    from domovoi.friend_houses import service as svc

    assert "presence.note_call(house_key)" in inspect.getsource(svc)


@requires_db
@pytest.mark.parametrize("how", ["they_called", "they_took_the_accept"])
async def test_a_confirmed_friend_three_weeks_off_is_never_dropped(house, monkeypatch, how) -> None:
    """A holiday: offline for weeks, however many tries fail, however old."""
    from domovoi.friend_houses import presence

    a, friend = await _accepted(house, monkeypatch, fc.Unreachable)
    if how == "they_called":
        presence.note_call(a.house_key)
        await presence.saw(a.house_key)
    else:
        await _delivered()

        async def offline(*_a, **_k):
            raise fc.Unreachable("gone")

        monkeypatch.setattr(fc, "open_session", offline)
    monkeypatch.setattr(fr, "GIVE_UP_SILENT_DAYS", 0)
    monkeypatch.setattr(fr, "GIVE_UP_REFUSED_DAYS", 0)
    monkeypatch.setattr(fr, "GIVE_UP_SILENT_TRIES", 1)
    monkeypatch.setattr(fr, "GIVE_UP_REFUSED_TRIES", 1)
    async with fr._db() as s:
        await s.execute(text("UPDATE friend_houses_friends SET added_at = now() - interval '22 days', "
                             "last_seen_at = last_seen_at - interval '22 days'"))
    for _ in range(3):
        await fr.deliver_pending()
    assert await fr.give_up(a.house_key) is False
    assert await _friend_ids() == [friend]


@requires_db
async def test_the_friends_list_says_who_is_still_being_tried(house, monkeypatch) -> None:
    await _accepted(house, monkeypatch, fc.Unreachable)
    assert [f["unconfirmed"] for f in await fr.list_friends()] == [True]
    await _delivered()
    assert [f["unconfirmed"] for f in await fr.list_friends()] == [False]


def test_the_give_up_limits() -> None:
    assert (fr.GIVE_UP_REFUSED_DAYS, fr.GIVE_UP_REFUSED_TRIES) == (3, 50)
    assert (fr.GIVE_UP_SILENT_DAYS, fr.GIVE_UP_SILENT_TRIES, fr.GIVE_UP_ORPHAN_DAYS) == (14, 200, 14)
    assert goodbye.KEEP_DAYS == 7


@requires_db
async def test_only_a_deadlock_is_tried_again(house) -> None:
    ran: list = []

    async def clash():
        ran.append(1)
        async with fr._db() as s:
            for _ in range(2):
                await s.execute(text("INSERT INTO friend_houses_blocked (house_key, name) VALUES (:h, 'x')"),
                                {"h": b"\x0a" * 32})

    with pytest.raises(Exception, match="(?i)duplicate|unique"):
        await plugin_mail.retry_transient(clash)
    assert len(ran) == 1


# ─── block by the house's key ────────────────────────────────────────────


@requires_db
async def test_block_lands_on_a_house_whose_row_just_went_and_twice_is_once(house, monkeypatch) -> None:
    b, old, _ = await _half_friends(house)
    monkeypatch.setattr(blocking, "_service", fr._service)
    assert await fr.unfriend(old) is True  # gone a moment before Block
    with pytest.raises(blocking.BlockError):  # an app that sends no key
        await blocking.block(old, new_address=False)
    for _ in range(2):
        got = await blocking.block(old, new_address=False, house=b.house_key)
        assert got["blocked"] is True
    assert await blocking.is_blocked(b.house_key)
    assert len(await blocking.blocked()) == 1
    assert await _friend_ids() == [] and await _way_in() == []


@requires_db
async def test_a_delivered_accept_is_confirmed(house, monkeypatch) -> None:
    await _accepted(house, monkeypatch, fc.Unreachable)

    class _Sess:
        async def send(self, kind, body=b""):
            pass

        async def recv(self, timeout=60):
            return fs.Kind.ACCEPT_OK, b""

        async def close(self):
            pass

    async def open_session(*_a, **_k):
        return _Sess()

    monkeypatch.setattr(fc, "open_session", open_session)
    await fr.deliver_pending()
    assert [r[0] for r in await _rows("SELECT unconfirmed_since FROM friend_houses_friends")] == [None]


@requires_db
async def test_an_undelivered_accept_outlives_its_requests_time(house, monkeypatch) -> None:
    await _accepted(house, monkeypatch, fc.Unreachable)
    async with fr._db() as s:
        await s.execute(text("UPDATE friend_houses_requests SET expires_at = now() - interval '1 day'"))
    await fr.deliver_pending()
    assert [r["state"] for r in await fr.list_requests()] == ["accepted"]


@requires_db
async def test_the_give_up_notice_drops_us_at_a_house_that_did_list_us(house, monkeypatch) -> None:
    """Two houses: theirs took the accept and its answer was lost, and it
    never called: our notice takes this house off its list too."""
    a, _ = await _accepted(house, monkeypatch, fc.Gone)
    us = fid.load()
    monkeypatch.setattr(fr, "GIVE_UP_SILENT_DAYS", 1)
    monkeypatch.setattr(fr, "GIVE_UP_SILENT_TRIES", 1)
    await fr.deliver_pending()
    envelope = bytes((await _rows("SELECT envelope FROM friend_houses_goodbyes"))[0][0])
    async with fr._db() as s:  # now this database is theirs
        for table in ("friend_houses_requests", "friend_houses_goodbyes", "friend_houses_ended"):
            await s.execute(text(f"DELETE FROM {table}"))
    monkeypatch.setattr(fid, "keys_path", lambda: house.tmp / "a" / "house-keys.json")
    monkeypatch.setattr(goodbye, "_service", fr._service)
    async with fr._db() as s:
        await store.insert_friend(
            s, id="fus", house_key=us.house_key, session_key=us.session_key, onion_key=ONION,
            statement=us.address_statement(ONION, 1).to_bytes(), statement_at=1, reach_public=b"\x0b" * 32,
            reach_private=b"\x0c" * 32, local_name="Us", code="111111", added_by="t")
    assert fid.load().house_key == a.house_key
    assert await goodbye.on_event({"event": "unfriend", "house": us.house_key.hex(),
                                   "envelope": envelope.hex()}) is True
    assert await _friend_ids() == []


@requires_db
@pytest.mark.parametrize("how", ["declined", "ignored"])
async def test_a_repeat_request_never_leaves_an_unconfirmed_friend_for_good(house, monkeypatch, how) -> None:
    """Their second request replaced the accept not yet sent: saying no to it,
    or saying nothing, ends the friendship here too."""
    a, friend = await _accepted(house, monkeypatch, fc.Unreachable)
    second = await fr.make_invite()
    await fr.on_request(_request_event(second["id"], a, code="222222"))
    assert [(r["state"], r["unconfirmed"]) for r in await fr.list_requests()] == [("waiting", True)]
    if how == "declined":
        assert await fr.decline((await fr.list_requests())[0]["id"]) is True
    else:
        monkeypatch.setattr(fr, "GIVE_UP_ORPHAN_DAYS", 1)
        async with fr._db() as s:  # their request runs out, unanswered
            await s.execute(text("UPDATE friend_houses_requests SET expires_at = now() - interval '1 minute'"))
        await fr.deliver_pending()
    assert await _friend_ids() == []


# ─── block: never refused ────────────────────────────────────────────────


@requires_db
async def test_block_is_never_refused_and_is_finished_later(house, monkeypatch) -> None:
    b, old, _ = await _half_friends(house)
    monkeypatch.setattr(blocking, "_service", fr._service)
    monkeypatch.setattr(store, "GATE_TRIES", 2)
    async with store.gated_session():  # a share action walking a big folder
        got = await blocking.block(old, new_address=False)
        assert got["blocked"] is True and got["finishing"] is True
        assert await blocking.is_blocked(b.house_key)
        assert await _friend_ids() == [] and await _way_in() == []
    await fr.deliver_pending()
    assert await _rows("SELECT 1 FROM friend_houses_friends") == []


@requires_db
async def test_a_new_address_marks_the_requests_that_cannot_be_answered(house, monkeypatch) -> None:
    _, _, request_id = await _asked(house, monkeypatch)
    async with fr._db() as s:
        await store.insert_friend(
            s, id="fc", house_key=b"\x0d" * 32, session_key=b"\x0e" * 32, onion_key=b"\x0f" * 32,
            statement=_other(house.tmp, "c").address_statement(ONION, 1).to_bytes(), statement_at=1,
            reach_public=b"\x0b" * 32, reach_private=b"\x0c" * 32, local_name="C", code="111111", added_by="t")

    async def moved(*_a):
        return True

    fake = fr._service()
    fake.move_to_new_address, fake.tor_wanted, fake.shard_onions = moved, lambda: True, lambda: {0: b"x"}
    monkeypatch.setattr(blocking, "_service", lambda: fake)
    await blocking.block("fc")
    assert [r["last_error"] for r in await fr.list_requests()] == [blocking.ADDRESS_MOVED_WORDS]


# ─── the gate ─────────────────────────────────────────────────────────────


@requires_db
async def test_a_removal_waits_for_writers_and_gives_up_cleanly(house, monkeypatch) -> None:
    _, old, _ = await _half_friends(house)
    async with store.gated_session():  # a share or list write under way
        removal = asyncio.create_task(fr.unfriend(old))
        await asyncio.sleep(0.5)
        assert not removal.done() and await _friend_ids() == [old]
    assert await asyncio.wait_for(removal, 30) is True


@requires_db
async def test_a_removal_that_cannot_get_the_gate_changes_nothing(house, monkeypatch) -> None:
    _, old, _ = await _half_friends(house)
    monkeypatch.setattr(store, "GATE_TRIES", 3)
    async with store.gated_session():
        with pytest.raises(fr.FriendingError, match="busy"):
            await fr.unfriend(old)
    assert await _friend_ids() == [old]
    assert await _rows("SELECT 1 FROM friend_houses_goodbyes") == []


def test_every_writer_of_a_friends_rows_takes_the_gate() -> None:
    """Level 0 of the lock order (store.py): these modules' transactions hold
    it shared, and every path that deletes a friend takes it first."""
    here = Path(store.__file__).parent
    for name in ("shares", "shared_albums", "shared_lists", "messages", "direct_service", "share_transfer",
                 "share_files"):
        src = (here / f"{name}.py").read_text(encoding="utf-8")
        assert "return store.gated_session()" in src, name
    for path in here.glob("*.py"):
        src = path.read_text(encoding="utf-8")
        if path.name != "store.py" and "store.delete_friend(" in src:
            assert "store.close_gate(s)" in src, path.name
