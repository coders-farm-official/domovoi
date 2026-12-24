"""Close friends (1.6.0): only a house's close friends are watched and told
"I'm back", the friend cap, and what the core says about both. Against the
test database, with Tor and the service faked."""

from __future__ import annotations

import asyncio
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from domovoi.friend_houses import connect as fc
from domovoi.friend_houses import friend_file as ff
from domovoi.friend_houses import friending as fr
from domovoi.friend_houses import identity as fid
from domovoi.friend_houses import limits
from domovoi.friend_houses import messages as fm
from domovoi.friend_houses import pairing as fp
from domovoi.friend_houses import presence
from domovoi.friend_houses import session as fs
from domovoi.friend_houses import store
from domovoi.friend_houses import tor_config as tc
from domovoi.tests.conftest import requires_db
from domovoi.tests.friend_houses_testkit import no_tasks_left_behind  # noqa: F401  (autouse)

MIGRATION = Path(__file__).resolve().parents[1] / "db" / "migrations" / "V119__friend_houses_close.sql"
FULL_WORDS = ("This house has reached 4 friends, its limit. "
              "Remove a friend to add another, or an admin can raise the limit on the dashboard, "
              "under Settings → Household → Friend Houses.")
CLOSE_WORDS = "You can have up to 8 close friends. Remove one first."


def test_the_limits_and_their_words() -> None:
    assert (limits.CLOSE_MAX, limits.DEFAULT_MAX_FRIENDS, limits.SECOND_WARNING_ABOVE) == (8, 42, 150)
    assert limits.friends_full_words(4) == FULL_WORDS
    assert limits.friends_full_words(limits.HARD_MAX_FRIENDS).endswith(
        "the most Domovoi can hold. Remove a friend to add another.")
    assert limits.CLOSE_FULL_WORDS == CLOSE_WORDS
    assert limits.OTHER_HOUSE_FULL_WORDS == "That house has reached its limit of friends."
    assert "368" in (limits.__doc__ or "") and "intro" in (limits.__doc__ or "")  # measured


def test_the_friends_onion_keeps_tors_default_introduction_points() -> None:
    """SHARD_SIZE friends per address is safe only while the friends' onion
    uses Tor's
    default 3 introduction points: every authorized client is a line in the
    onion's descriptor, which has a size cap, and at 20 introduction points
    only about 112-128 clients fit."""
    torrc = tc.render_torrc(tc.Wanted(True, True, True, ()))
    assert "hs-main" in torrc
    for line in torrc.splitlines():
        if line.strip().startswith("HiddenServiceNumIntroductionPoints"):
            assert int(line.split()[1]) <= 3, (
                "the friends' onion descriptor has a size cap and every friend is an auth-client line "
                "in it: more than 3 introduction points would lower the number of friends that fit "
                f"below SHARD_SIZE ({limits.SHARD_SIZE_DEFAULT})")


pytestmark = requires_db


@pytest.fixture
async def house(tmp_path, monkeypatch, db_session):
    from domovoi import egress
    from domovoi.config import settings

    await db_session.execute(text("DELETE FROM household_settings WHERE key = 'friend_houses'"))
    await db_session.commit()
    us = fid.create(tmp_path / "us" / "house-keys.json")
    monkeypatch.setattr(fid, "keys_path", lambda: tmp_path / "us" / "house-keys.json")
    monkeypatch.setattr(settings, "friend_houses_enabled", True, raising=False)
    monkeypatch.setattr(egress, "policy", lambda: "always")
    calls: list[str] = []

    async def hello_for(peer):
        return fs.Hello(us.address_statement(bytes([8]) * 32, int(time.time())), b"\x01" * 8)

    async def noop(*a, **k):
        calls.append("reconcile")
        return True

    fake = SimpleNamespace(hello_for=hello_for, socks_path=lambda: tmp_path / "socks",
                           schedule_reconcile=lambda: None, reconcile=noop, reconcile_within=noop,
                           apply_soon=noop, schedule_deliveries=lambda: None,
                           pairing_onion=lambda: bytes([7]) * 32,
                           spawn=lambda coro, name: coro.close(),
                           listener_files_soon=lambda: None)
    for mod in (presence, fr, fm):
        monkeypatch.setattr(mod, "_service", lambda: fake)

    async def new_friend(name):
        calls.append(f"announced {name}")

    monkeypatch.setattr(fr, "_new_friend", new_friend)
    presence._CHECKED_ONE.clear()
    async with presence._db() as s:
        await store.set_epoch(s, b"\x01" * 8, "marker")
    yield SimpleNamespace(us=us, tmp=tmp_path, calls=calls)
    await db_session.execute(text("DELETE FROM household_settings WHERE key = 'friend_houses'"))
    await db_session.commit()


_N = [0]


async def _add(n: int = 1, *, close: bool | None = None, last_seen: datetime | None = None,
               state: str = "active") -> list[str]:
    """Friends by raw SQL (fast; random keys). ``close`` None leaves the default."""
    ids = []
    async with presence._db() as s:
        for _ in range(n):
            _N[0] += 1
            fid_ = f"x{_N[0]:05d}"
            ids.append(fid_)
            await s.execute(text(
                "INSERT INTO friend_houses_friends (id, house_key, session_key, onion_key, statement, "
                "statement_at, reach_public, local_name, state, last_seen_at, close) "
                "VALUES (:i, :h, :s, :o, :st, 1, :rp, :n, :state, :ls, :c)"),
                {"i": fid_, "h": os.urandom(32), "s": os.urandom(32), "o": os.urandom(32), "st": b"x",
                 "rp": os.urandom(32), "n": f"House {_N[0]}", "state": state, "ls": last_seen,
                 "c": bool(close)})
    return ids


async def _close_ids() -> set[str]:
    async with presence._db() as s:
        return {r[0] for r in await s.execute(text(
            "SELECT id FROM friend_houses_friends WHERE close"))}


class _Sess:
    def __init__(self, friend, log):
        self.friend, self.peer, self.log = friend, SimpleNamespace(statement=None), log

    async def ping(self, timeout=45):
        return 0.1

    async def send(self, *a, **k):
        pass

    async def close(self):
        pass


def _fake_open(monkeypatch, *, delay: float = 0.0):
    dialled: list[bytes] = []
    state = {"now": 0, "peak": 0}

    async def open_session(socks, *, onion, keys, me, friend, timeout=0):
        dialled.append(friend.house_key)
        state["now"] += 1
        state["peak"] = max(state["peak"], state["now"])
        try:
            if delay:
                await asyncio.sleep(delay)
        finally:
            state["now"] -= 1
        return _Sess(friend, dialled)

    monkeypatch.setattr(fc, "open_session", open_session)
    return dialled, state


# ─── the migration's backfill ─────────────────────────────────────────────


def _backfill_statements() -> list[str]:
    body = "\n".join(line for line in MIGRATION.read_text(encoding="utf-8").splitlines()
                     if not line.startswith("--"))
    return [s.strip() for s in body.split(";") if s.strip().startswith("UPDATE")]


async def _run_backfill() -> None:
    async with presence._db() as s:
        await s.execute(text("UPDATE friend_houses_friends SET close = FALSE"))
        await s.execute(text("UPDATE friend_houses_state SET close_note = FALSE"))
        for stmt in _backfill_statements():
            await s.execute(text(stmt))


async def test_a_house_with_eight_or_fewer_friends_makes_them_all_close(house) -> None:
    ids = await _add(5)
    await _run_backfill()
    assert await _close_ids() == set(ids)
    async with presence._db() as s:
        assert await store.close_note(s) is False


async def test_a_house_with_more_makes_the_eight_most_recently_seen_close_and_leaves_a_note(house) -> None:
    now = datetime.now(timezone.utc)
    recent = []
    for i in range(8):
        recent += await _add(last_seen=now - timedelta(hours=i))
    await _add(3, last_seen=now - timedelta(days=30))
    await _add(2)  # never heard from: last
    await _add(4, state="blocked", last_seen=now)  # not active: never close
    await _run_backfill()
    assert await _close_ids() == set(recent)
    async with presence._db() as s:
        assert await store.close_note(s) is True
    await _run_backfill()  # running it again picks the same
    assert await _close_ids() == set(recent)


async def test_the_backfill_never_undoes_a_choice(house) -> None:
    await _add(12)
    ids = await _add(1, close=True)
    async with presence._db() as s:
        for stmt in _backfill_statements():
            await s.execute(text(stmt))
    assert await _close_ids() == set(ids)


# ─── presence ─────────────────────────────────────────────────────────────


async def test_the_check_dials_only_close_friends_and_those_waiting_for_an_address(house, monkeypatch) -> None:
    close = await _add(2, close=True)
    others = await _add(3)
    waiting = others[0]
    async with presence._db() as s:
        await s.execute(text("UPDATE friend_houses_friends SET announce_needed = TRUE WHERE id = :i"),
                        {"i": waiting})
        want = {bytes(r[0]) for r in await s.execute(text(
            "SELECT house_key FROM friend_houses_friends WHERE id = ANY(:i)"), {"i": [*close, waiting]})}
    dialled, _ = _fake_open(monkeypatch)
    assert await presence.check_all() == 3
    assert set(dialled) == want
    async with presence._db() as s:
        flag = (await s.execute(text(
            "SELECT announce_needed FROM friend_houses_friends WHERE id = :i"), {"i": waiting})).scalar()
    assert flag is False


async def test_the_check_runs_four_at_a_time(house, monkeypatch) -> None:
    await _add(8, close=True)
    dialled, state = _fake_open(monkeypatch, delay=0.05)
    assert await presence.check_all() == 8
    assert len(dialled) == 8 and state["peak"] == presence.CHECK_AT_ONCE == 4


# ─── "I'm back" ───────────────────────────────────────────────────────────


async def _queue_message_to(friend_id: str) -> None:
    async with presence._db() as s:
        row = (await s.execute(text(
            "SELECT house_key, local_name FROM friend_houses_friends WHERE id = :i"), {"i": friend_id})).first()
        await s.execute(text(
            "INSERT INTO friend_houses_messages (house_key, friend_id, friend_name, direction, msg_id, "
            "epoch, seq, sent_at, body, envelope, state, expires_at) VALUES (:h, :f, :n, 'out', :m, "
            ":e, 1, 1, 'hi', :env, 'queued', now() + interval '1 day')"),
            {"h": row[0], "f": friend_id, "n": row[1], "m": os.urandom(16), "e": b"\x01" * 8,
             "env": b"x"})


async def test_im_back_with_a_thousand_friends_is_eight_plus_what_is_owed(house, monkeypatch) -> None:
    close = await _add(8, close=True)
    await _add(1000)
    owed = (await _add(1))[0]
    await _queue_message_to(owed)
    waiting = (await _add(1))[0]
    async with presence._db() as s:
        await s.execute(text("UPDATE friend_houses_friends SET announce_needed = TRUE WHERE id = :i"),
                        {"i": waiting})
        want = {bytes(r[0]) for r in await s.execute(text(
            "SELECT house_key FROM friend_houses_friends WHERE id = ANY(:i)"), {"i": [*close, owed, waiting]})}
    dialled, state = _fake_open(monkeypatch, delay=0.01)
    flushed: list[int] = []

    async def flush_all():
        flushed.append(1)

    monkeypatch.setattr(fm, "flush_all", flush_all)
    await fm.say_im_back()
    assert set(dialled) == want and len(dialled) == 10
    assert state["peak"] <= 4 == fm.IM_BACK_AT_ONCE
    assert flushed == [1]


async def test_im_back_follows_every_kind_of_queued_mail(house, monkeypatch) -> None:
    # The plugin outbox is the one that names the friend by id.
    cols = (await _columns("friend_houses_plugin_outbox"))
    assert "friend_id" in cols
    sql = fm._IM_BACK_WHO
    for table in ("friend_houses_messages", "friend_houses_space_ops", "friend_houses_spaces",
                  "friend_share_envelopes", "friend_houses_plugin_outbox"):
        assert table in sql
    dialled, _ = _fake_open(monkeypatch)

    async def flush_all():
        pass

    monkeypatch.setattr(fm, "flush_all", flush_all)
    await fm.say_im_back()
    assert dialled == []  # nobody close, nothing owed


async def _columns(table: str) -> set[str]:
    async with presence._db() as s:
        return {r[0] for r in await s.execute(text(
            "SELECT column_name FROM information_schema.columns WHERE table_name = :t"), {"t": table})}


# ─── the on-demand check ──────────────────────────────────────────────────


async def test_the_card_check_dials_once_per_friend_per_ten_minutes(house, monkeypatch) -> None:
    ids = await _add(2)
    dialled, _ = _fake_open(monkeypatch)
    first = await presence.check_one(ids[0])
    assert first["checked"] is True and first["online"] is True and first["last_seen_at"]
    again = await presence.check_one(ids[0])
    assert again["checked"] is False and again["online"] is True
    assert len(dialled) == 1
    other = await presence.check_one(ids[1])  # another friend: its own allowance
    assert other["checked"] is True and len(dialled) == 2
    presence._CHECKED_ONE[ids[0]] -= presence.CHECK_ONE_EVERY_SEC + 1
    assert (await presence.check_one(ids[0]))["checked"] is True and len(dialled) == 3


async def test_the_card_check_of_an_unreachable_house_is_still_a_check(house, monkeypatch) -> None:
    ids = await _add(1)

    async def open_session(*a, **k):
        raise fc.Unreachable("timed out")

    monkeypatch.setattr(fc, "open_session", open_session)
    out = await presence.check_one(ids[0])
    assert out == {"online": False, "last_seen_at": None, "checked": True}


async def test_the_card_check_knows_no_stranger(house) -> None:
    assert await presence.check_one("nobody") is None
    blocked = (await _add(1, state="blocked"))[0]
    assert await presence.check_one(blocked) is None


# ─── a new friend ─────────────────────────────────────────────────────────


async def test_new_friends_are_close_while_a_slot_is_free(house) -> None:
    ids = []
    async with presence._db() as s:
        for i in range(10):
            keys = fid.create(house.tmp / f"n{i}" / "house-keys.json")
            onion = bytes([40 + i]) * 32
            await store.insert_friend(
                s, id=f"n{i}", house_key=keys.house_key, session_key=keys.session_key, onion_key=onion,
                statement=keys.address_statement(onion, 100).to_bytes(), statement_at=100,
                reach_public=b"\x01" * 32, reach_private=b"\x02" * 32, local_name=f"N{i}",
                code="1234", added_by="t")
            ids.append(f"n{i}")
    assert await _close_ids() == set(ids[:8])
    # One leaves 'active': its slot is free again for the next new friend.
    async with presence._db() as s:
        await s.execute(text("DELETE FROM friend_houses_friends WHERE id = 'n0'"))
        keys = fid.create(house.tmp / "late" / "house-keys.json")
        await store.insert_friend(
            s, id="late", house_key=keys.house_key, session_key=keys.session_key, onion_key=b"\x77" * 32,
            statement=keys.address_statement(b"\x77" * 32, 100).to_bytes(), statement_at=100,
            reach_public=b"\x01" * 32, reach_private=b"\x02" * 32, local_name="Late", code="1234",
            added_by="t")
    assert "late" in await _close_ids()


async def test_both_ways_a_friend_is_made_it_is_close(house) -> None:
    """Accepting (house A) and being accepted (house B) both insert through
    store.insert_friend."""
    made = await fr.make_invite()
    asker = fid.create(house.tmp / "b" / "house-keys.json")
    await fr.on_request({"event": "request", "invite": made["id"],
                         "statement": asker.address_statement(bytes([5]) * 32, int(time.time())).to_bytes().hex(),
                         "reach_private": (b"\x09" * 32).hex(), "name": "The Patels", "code": "123456"})
    request_id = (await fr.list_requests())[0]["id"]
    done = await fr.accept(request_id, local_name="Patels")
    assert done["friend_id"] in await _close_ids()
    src = Path(fr.__file__).read_text(encoding="utf-8")
    assert src.count("store.insert_friend(") == 2  # accept and on_accepted: no other way in


# ─── the toggle, the note, the list ───────────────────────────────────────


async def test_the_friends_list_carries_close_and_the_limits(house) -> None:
    from domovoi import main

    ids = await _add(3, close=True)
    await _add(2)
    out = await main.admin_friend_houses_friends()
    assert out["close_max"] == 8 and out["friend_max"] == 42 and out["friend_count"] == 5
    assert out["close_note"] is False
    assert {i: True for i in ids}.items() <= {f["id"]: f["close"] for f in out["friends"]}.items()
    assert sum(1 for f in out["friends"] if f["close"]) == 3


async def test_the_close_toggle_and_its_ninth_refusal(house) -> None:
    from domovoi import main

    close = await _add(8, close=True)
    other = (await _add(1))[0]
    with pytest.raises(HTTPException) as e:
        await main.admin_friend_houses_close(other, main._FhCloseBody(close=True))
    assert e.value.status_code == 409 and e.value.detail == CLOSE_WORDS
    assert await main.admin_friend_houses_close(close[0], main._FhCloseBody(close=False)) == {
        "ok": True, "close": False}
    assert await main.admin_friend_houses_close(other, main._FhCloseBody(close=True)) == {
        "ok": True, "close": True}
    # Already close: setting it again is fine even at 8.
    assert (await main.admin_friend_houses_close(other, main._FhCloseBody(close=True)))["ok"]
    with pytest.raises(HTTPException) as e:
        await main.admin_friend_houses_close("nobody", main._FhCloseBody(close=True))
    assert e.value.status_code == 404
    blocked = (await _add(1, state="blocked"))[0]
    with pytest.raises(HTTPException) as e:
        await main.admin_friend_houses_close(blocked, main._FhCloseBody(close=True))
    assert e.value.status_code == 404


async def test_any_change_clears_the_note_and_it_can_be_dismissed(house) -> None:
    from domovoi import main

    ids = await _add(2)
    async with presence._db() as s:
        await s.execute(text("UPDATE friend_houses_state SET close_note = TRUE"))
    assert (await main.admin_friend_houses_friends())["close_note"] is True
    await main.admin_friend_houses_close(ids[0], main._FhCloseBody(close=True))
    assert (await main.admin_friend_houses_friends())["close_note"] is False
    async with presence._db() as s:
        await s.execute(text("UPDATE friend_houses_state SET close_note = TRUE"))
    assert await main.admin_friend_houses_dismiss_close_note() == {"ok": True}
    assert (await main.admin_friend_houses_friends())["close_note"] is False


async def test_the_card_check_route(house, monkeypatch) -> None:
    from domovoi import main

    ids = await _add(1)
    _fake_open(monkeypatch)
    req = SimpleNamespace(client=SimpleNamespace(host="10.0.0.9"), headers={})   # the caller's own share
    presence._CALLER_TIMES.clear()
    out = await main.admin_friend_houses_check(ids[0], req)
    assert set(out) == {"online", "last_seen_at", "checked"} and out["checked"] is True
    with pytest.raises(HTTPException) as e:
        await main.admin_friend_houses_check("nobody", req)
    assert e.value.status_code == 404


def test_the_changes_are_admin_only_and_the_check_follows_the_list() -> None:
    from domovoi import main
    from domovoi import admin_auth

    want = {("PUT", "/v1/admin/friend-houses/friends/{friend_id}/close"): admin_auth.require_admin_security,
            ("POST", "/v1/admin/friend-houses/close-note/dismiss"): admin_auth.require_admin_security,
            ("POST", "/v1/admin/friend-houses/friends/{friend_id}/check"): admin_auth.require_device_after_setup}
    seen = set()
    for r in main.app.routes:
        key = (next(iter(getattr(r, "methods", None) or [""])), getattr(r, "path", ""))
        if key in want:
            assert want[key] in {d.call for d in r.dependant.dependencies}, key
            seen.add(key)
    assert seen == set(want)


# ─── the friend cap ───────────────────────────────────────────────────────


def _file_from(tmp: Path, name: str, *, expired: bool = False) -> str:
    keys = fid.create(tmp / name / "house-keys.json")
    day = int(time.time() // 86400) + (-3 if expired else 5)
    return ff.make(keys, pairing_onion=bytes([9]) * 32, invite_id=os.urandom(16), expires_day=day,
                   name=name).to_text()


async def _count() -> int:
    async with presence._db() as s:
        return await store.friend_count(s)


async def test_the_count_is_friends_plus_requests_sent_plus_open_files(house) -> None:
    await _add(2)
    await _add(3, state="blocked")  # a blocked house is not a friend
    assert await _count() == 2
    await fr.send_request(_file_from(house.tmp, "b"), local_name="B")
    assert await _count() == 3
    made = await fr.make_invite()
    assert await _count() == 4
    await fr.cancel_invite(made["id"])
    assert await _count() == 3
    made = await fr.make_invite()
    async with presence._db() as s:  # an expired file can no longer become a friend
        await s.execute(text("UPDATE friend_houses_invites SET expires_at = now() - interval '1 hour' "
                             "WHERE id = :i"), {"i": made["id"]})
    assert await _count() == 3
    # A request that came in is not counted until it is accepted.
    made = await fr.make_invite()
    asker = fid.create(house.tmp / "c" / "house-keys.json")
    await fr.on_request({"event": "request", "invite": made["id"],
                         "statement": asker.address_statement(bytes([5]) * 32, int(time.time())).to_bytes().hex(),
                         "reach_private": (b"\x09" * 32).hex(), "name": "C", "code": "123456"})
    assert await _count() == 3


async def test_at_the_cap_a_request_a_file_and_an_accept_are_refused_in_exact_words(house, monkeypatch) -> None:
    monkeypatch.setattr(limits, "DEFAULT_MAX_FRIENDS", 4)
    await _add(2)
    made = await fr.make_invite()  # 3
    # An incoming request on that file, waiting for an admin.
    asker = fid.create(house.tmp / "c" / "house-keys.json")
    await fr.on_request({"event": "request", "invite": made["id"],
                         "statement": asker.address_statement(bytes([5]) * 32, int(time.time())).to_bytes().hex(),
                         "reach_private": (b"\x09" * 32).hex(), "name": "C", "code": "123456"})
    request_id = (await fr.list_requests())[0]["id"]
    await fr.send_request(_file_from(house.tmp, "b"), local_name="B")  # 3
    await fr.make_invite()  # 4: full
    with pytest.raises(fr.FriendsFull) as e:
        await fr.make_invite()
    assert str(e.value) == FULL_WORDS
    with pytest.raises(fr.FriendsFull) as e:
        await fr.send_request(_file_from(house.tmp, "d"), local_name="D")
    assert str(e.value) == FULL_WORDS
    with pytest.raises(fr.FriendsFull) as e:
        await fr.accept(request_id, local_name="C")
    assert str(e.value) == FULL_WORDS
    from domovoi import main

    err = main._fh_error(e.value)
    assert err.status_code == 409 and err.detail == FULL_WORDS
    # Room again: a friend file is cancelled and the accept goes through.
    await fr.cancel_invite((await fr.list_invites())[0]["id"])
    assert (await fr.accept(request_id, local_name="C"))["name"] == "C"


async def test_accepting_does_not_count_our_own_request_to_the_same_house_twice(house, monkeypatch) -> None:
    monkeypatch.setattr(limits, "DEFAULT_MAX_FRIENDS", 2)
    await _add(1)
    mine = fid.create(house.tmp / "p" / "house-keys.json")
    ff_text = ff.make(mine, pairing_onion=bytes([9]) * 32, invite_id=os.urandom(16),
                      expires_day=int(time.time() // 86400) + 5, name="P").to_text()
    await fr.send_request(ff_text, local_name="P")  # friends 1 + request 1 = 2: full
    made_before = await _count()
    assert made_before == 2
    async with presence._db() as s:  # P's own request to us arrives as an incoming one
        await store.insert_request(
            s, id="rin1", direction="in", state="waiting", house_key=mine.house_key,
            session_key=mine.session_key, statement=mine.address_statement(bytes([5]) * 32, int(time.time())).to_bytes(),
            their_name="P", code="123456", invite_id="a" * 32, reach_private=b"\x09" * 32, days=5)
    assert (await fr.accept("rin1", local_name="P"))["name"] == "P"


async def test_a_request_arriving_over_the_limit_is_dropped_and_a_held_place_is_not(house, monkeypatch) -> None:
    monkeypatch.setattr(limits, "DEFAULT_MAX_FRIENDS", 2)
    await _add(1)
    made = await fr.make_invite()  # 2 with the file: "full", yet this file is that place
    asker = fid.create(house.tmp / "c" / "house-keys.json")
    event = {"event": "request", "invite": made["id"],
             "statement": asker.address_statement(bytes([5]) * 32, int(time.time())).to_bytes().hex(),
             "reach_private": (b"\x09" * 32).hex(), "name": "C", "code": "123456"}
    await fr.on_request(event)
    assert len(await fr.list_requests()) == 1  # the file's own place: taken
    # Now friends + requests sent are at the limit: a request on another file is dropped.
    await fr.send_request(_file_from(house.tmp, "b"), local_name="B")
    monkeypatch.setattr(limits, "DEFAULT_MAX_FRIENDS", 2)
    other = await _insert_open_invite()
    async with presence._db() as s:
        assert await store.is_full(s, invites=False)
    asker2 = fid.create(house.tmp / "d" / "house-keys.json")
    await fr.on_request({**event, "invite": other,
                         "statement": asker2.address_statement(bytes([6]) * 32, int(time.time())).to_bytes().hex(),
                         "code": "654321"})
    assert len(await fr.list_requests()) == 2  # the earlier incoming + our outgoing; nothing new
    async with presence._db() as s:
        assert await store.invite_open(s, other)  # the file was not used up


async def _insert_open_invite() -> str:
    invite_id = os.urandom(16).hex()
    async with presence._db() as s:
        await store.insert_invite(s, invite_id=invite_id, label=None, days=3, created_by="t")
    return invite_id


async def test_a_house_already_over_the_cap_keeps_every_friend_and_refuses_more(house, monkeypatch) -> None:
    from domovoi import main

    await _add(6)
    monkeypatch.setattr(limits, "DEFAULT_MAX_FRIENDS", 4)
    out = await main.admin_friend_houses_friends()
    assert len(out["friends"]) == 6 and out["friend_count"] == 6 and out["friend_max"] == 4
    for call in (fr.make_invite(), fr.send_request(_file_from(house.tmp, "z"), local_name="Z")):
        with pytest.raises(fr.FriendsFull):
            await call
    async with presence._db() as s:
        assert (await s.execute(text(
            "SELECT count(*) FROM friend_houses_friends WHERE state = 'active'"))).scalar() == 6


# ─── the wire: "full" on the pairing onion ────────────────────────────────


async def _pair(tmp_path: Path, full) -> tuple[object, object]:
    a = fid.create(tmp_path / "pa.json")
    b = fid.create(tmp_path / "pb.json")
    f = ff.make(a, pairing_onion=bytes(range(32)), invite_id=b"\x11" * 16, expires_day=20_500, name="A")
    reach = tc.ReachKey.generate()
    results: list = []

    async def invite_open(invite_id: bytes) -> bool:
        return invite_id == f.invite_id

    async def handler(reader, writer):
        try:
            results.append(await fp.answer(reader, writer, keys=a, invite_open=invite_open, full=full))
        except fp.PairingRefused as e:
            results.append(e)
        finally:
            writer.close()

    server = await asyncio.start_server(handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        r, w = await asyncio.open_connection("127.0.0.1", port)
        try:
            out = await fp.ask(r, w, file=ff.parse(f.to_text()), keys=b,
                               statement=b.address_statement(bytes([9]) * 32, 1_800_000_000),
                               reach_private=reach.private, name="B")
        except fp.PairingRefused as e:
            out = e
        w.close()
        for _ in range(50):
            if results:
                break
            await asyncio.sleep(0.02)
    return out, results[0]


async def test_a_full_house_answers_the_asker_full_not_received(tmp_path) -> None:
    asker, inviter = await _pair(tmp_path, lambda: True)
    assert isinstance(asker, fp.PairingFull) and asker.after_nonces is False
    assert isinstance(inviter, fp.PairingFull)


async def test_a_house_with_room_answers_as_before(tmp_path) -> None:
    asker, inviter = await _pair(tmp_path, lambda: False)
    assert isinstance(asker, str) and fp.is_code(asker)
    assert isinstance(inviter, fp.Request)


async def test_the_asking_house_shows_the_other_houses_limit_on_the_request(house, monkeypatch) -> None:
    await fr.send_request(_file_from(house.tmp, "b"), local_name="B")
    row = (await fr.list_requests())[0]

    async def open_stream(*a, **k):
        return object(), SimpleNamespace(close=lambda: None)

    async def ask(*a, **k):
        raise fp.PairingFull("full")

    monkeypatch.setattr(fc, "open_stream", open_stream)
    monkeypatch.setattr(fp, "ask", ask)
    async with presence._db() as s:
        full = await store.request(s, row["id"])
    assert await fr.deliver_request(full) is False
    shown = (await fr.list_requests())[0]
    assert shown["last_error"] == "That house has reached its limit of friends."
    assert shown["state"] == "unsent"  # still tried again later


async def test_core_tells_the_listener_when_the_house_is_full(house, monkeypatch) -> None:
    from domovoi.friend_houses import listener as fl
    from domovoi.friend_houses import service

    monkeypatch.setattr(limits, "DEFAULT_MAX_FRIENDS", 2)
    await _add(2)
    folder = house.tmp / "listener"
    folder.mkdir()
    await service._write_full_flag(folder)
    assert (folder / fl.FULL_FILE).exists()
    state = fl.State(folder, None)
    assert state.at_friend_limit() is True
    async with presence._db() as s:
        await s.execute(text("DELETE FROM friend_houses_friends WHERE id = (SELECT min(id) FROM friend_houses_friends)"))
    await service._write_full_flag(folder)
    assert not (folder / fl.FULL_FILE).exists() and state.at_friend_limit() is False


def test_the_wire_doc_says_what_an_old_house_sees() -> None:
    doc = (Path(__file__).resolve().parents[2] / "docs" / "FRIEND_HOUSES_WIRE.md").read_text(encoding="utf-8")
    assert re.search(r"0x02", doc) and "friend limit" in doc.lower()


async def test_r8m_stranger_3_an_admins_accept_replaces_a_one_sided_friendship(house) -> None:
    """A friend asks again on an open file with another code (its notice of
    leaving never came): the request waits beside the friendship; only the
    admin's accept replaces it, and uses the file."""
    asker = fid.create(house.tmp / "c" / "house-keys.json")
    async with presence._db() as s:
        await store.insert_friend(
            s, id="foldx", house_key=asker.house_key, session_key=asker.session_key,
            onion_key=bytes([5]) * 32, statement=b"x", statement_at=1, reach_public=b"\x01" * 32,
            reach_private=None, local_name="Old", code="111111", added_by=None)
    made = await fr.make_invite()
    event = {"event": "request", "invite": made["id"],
             "statement": asker.address_statement(bytes([5]) * 32, int(time.time())).to_bytes().hex(),
             "reach_private": (b"\x09" * 32).hex(), "name": "C", "code": "222222"}
    await fr.on_request(event)
    async with presence._db() as s:
        assert (await store.friend_by_house(s, asker.house_key)).id == "foldx"   # still a friend
        assert await store.invite_open(s, made["id"])                            # file not used up
    request_id = (await fr.list_requests())[0]["id"]
    done = await fr.accept(request_id, local_name="New")
    async with presence._db() as s:
        row = await store.friend_by_house(s, asker.house_key)
        assert row.id == done["friend_id"] != "foldx" and row.code == "222222"
        assert not await store.invite_open(s, made["id"])
