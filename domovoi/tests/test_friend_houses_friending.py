"""Friending end to end in the core (domovoi/friend_houses/friending.py),
against the test database, with Tor and the service faked.

Each test plays one house. "A" makes friend files and accepts; "B" imports
a file, asks, and is accepted. The other house is a second key file, so the
signatures, codes and keys are real.
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from domovoi.friend_houses import connect as fc
from domovoi.friend_houses import friend_file as ff
from domovoi.friend_houses import friending as fr
from domovoi.friend_houses import identity as fid
from domovoi.friend_houses import pairing as fp
from domovoi.friend_houses import session as fs
from domovoi.tests.conftest import requires_db
from domovoi.tests.friend_houses_testkit import no_tasks_left_behind  # noqa: F401  (autouse)

pytestmark = requires_db

PAIRING = bytes([7]) * 32
ONION = bytes([8]) * 32


@pytest.fixture
async def house(tmp_path, monkeypatch, db_session):
    from domovoi import egress
    from domovoi.config import settings

    await db_session.execute(text("DELETE FROM household_settings WHERE key = 'friend_houses'"))
    await db_session.commit()
    keys_path = tmp_path / "us" / "house-keys.json"
    monkeypatch.setattr(fid, "keys_path", lambda: keys_path)
    monkeypatch.setattr(settings, "friend_houses_enabled", True, raising=False)
    monkeypatch.setattr(egress, "policy", lambda: "always")
    calls: list[str] = []
    announced: list[str] = []

    async def reconcile_within(timeout=60.0):
        calls.append("reconcile")
        return True

    async def apply_soon():
        calls.append("reconcile")

    async def reconcile(*_why):
        calls.append("reconcile")

    async def hello_for(peer):
        keys = fid.load()
        return fs.Hello(keys.address_statement(ONION, int(time.time())), b"\x01" * 8)

    def spawn(coro, name):
        calls.append(name)
        coro.close()

    fake = SimpleNamespace(
        reconcile_within=reconcile_within, apply_soon=apply_soon, reconcile=reconcile, spawn=spawn,
        schedule_deliveries=lambda: calls.append("deliver"),
        pairing_onion=lambda: PAIRING, hello_for=hello_for, socks_path=lambda: tmp_path / "socks",
        shard_onions=lambda: {},
    )
    monkeypatch.setattr(fr, "_service", lambda: fake)

    async def new_friend(name):
        announced.append(name)

    monkeypatch.setattr(fr, "_new_friend", new_friend)
    yield SimpleNamespace(calls=calls, announced=announced, tmp=tmp_path)
    await db_session.execute(text("DELETE FROM household_settings WHERE key = 'friend_houses'"))
    await db_session.commit()


def _other(tmp_path, name: str) -> fid.HouseKeys:
    return fid.create(tmp_path / name / "house-keys.json")


# ─── A: friend files ──────────────────────────────────────────────────────


async def test_off_means_no_friend_files(house, monkeypatch) -> None:
    from domovoi.config import settings

    monkeypatch.setattr(settings, "friend_houses_enabled", False, raising=False)
    with pytest.raises(fr.FriendingError, match="off"):
        await fr.make_invite()


async def test_never_means_no_friend_files(house, monkeypatch) -> None:
    from domovoi import egress

    monkeypatch.setattr(egress, "policy", lambda: "never")
    with pytest.raises(fr.FriendingError, match="never"):
        await fr.make_invite()


async def test_a_friend_file_uses_the_household_default_or_a_chosen_length(house) -> None:
    made = await fr.make_invite(label="for the Smiths")
    f = ff.parse(made["file"]["text"])
    assert f.pairing_onion == PAIRING and f.invite_id.hex() == made["id"]
    assert f.house_key == fid.load().house_key
    assert made["file"]["filename"].endswith(".domovoi-friend")
    assert made["file"]["older_houses_cannot_use"] is (f.version >= ff.VERSION_PQ)
    days = lambda m: round((ff.parse(m["file"]["text"]).expires_day * 86400 - time.time()) / 86400)  # noqa: E731
    assert days(made) in (7, 8)          # the default, rounded up to a whole day
    assert await fr.set_invite_days_default(30) == 30
    assert days(await fr.make_invite()) in (30, 31)
    assert days(await fr.make_invite(days=1)) in (1, 2)
    for bad in (0, 31, "x"):
        with pytest.raises(fr.FriendingError, match="between 1 and 30"):
            await fr.make_invite(days=bad)


async def test_no_more_than_ten_open_friend_files(house) -> None:
    for _ in range(fr.MAX_OPEN_INVITES):
        await fr.make_invite()
    with pytest.raises(fr.FriendingError, match="Cancel one"):
        await fr.make_invite()
    first = (await fr.list_invites())[0]["id"]
    assert await fr.cancel_invite(first)
    await fr.make_invite()


async def test_the_house_name_goes_in_the_file(house) -> None:
    await fr.set_house_name("The Smiths‮")
    made = await fr.make_invite()
    assert ff.parse(made["file"]["text"]).name == "The Smiths"


# ─── A: a request arrives, is accepted ────────────────────────────────────


def _request_event(invite_id: str, asker: fid.HouseKeys, code: str = "123456") -> dict:
    return {"event": "request", "invite": invite_id,
            "statement": asker.address_statement(bytes([5]) * 32, int(time.time())).to_bytes().hex(),
            "reach_private": (b"\x09" * 32).hex(), "name": "The Patels", "code": code}


async def test_a_request_uses_the_file_up_once(house) -> None:
    made = await fr.make_invite()
    b = _other(house.tmp, "b")
    await fr.on_request(_request_event(made["id"], b))
    await fr.on_request(_request_event(made["id"], _other(house.tmp, "c")))  # same file again
    reqs = await fr.list_requests()
    assert len(reqs) == 1 and reqs[0]["direction"] == "in" and reqs[0]["state"] == "waiting"
    assert reqs[0]["their_name"] == "The Patels" and reqs[0]["code"] == "123456"
    assert await fr.list_invites() == []
    with pytest.raises(fr.FriendingError):
        await fr.invite_with_file(made["id"])


async def test_a_request_on_a_cancelled_file_leaves_nothing(house) -> None:
    made = await fr.make_invite()
    await fr.cancel_invite(made["id"])
    await fr.on_request(_request_event(made["id"], _other(house.tmp, "b")))
    assert await fr.list_requests() == []


async def test_a_malformed_event_is_dropped(house) -> None:
    made = await fr.make_invite()
    event = _request_event(made["id"], _other(house.tmp, "b"))
    # Flip a bit of the signature: always broken. (Writing "00" over the last
    # byte left it valid whenever that byte already was 00: 1 run in 256 that
    # stored a real request, the CI flake of 2026-11-17.)
    raw = bytearray.fromhex(event["statement"])
    raw[-1] ^= 0x01
    event["statement"] = raw.hex()
    await fr.on_request(event)
    await fr.on_request({"event": "request"})
    assert await fr.list_requests() == []
    assert len(await fr.list_invites()) == 1  # not used up by junk


async def test_declining_stores_nothing_and_tells_nobody(house) -> None:
    made = await fr.make_invite()
    await fr.on_request(_request_event(made["id"], _other(house.tmp, "b")))
    req = (await fr.list_requests())[0]
    assert await fr.decline(req["id"])
    assert await fr.list_requests() == [] and await fr.list_friends() == []
    assert house.announced == []


async def test_accepting_adds_the_friend_announces_it_and_delivers(house, monkeypatch) -> None:
    made = await fr.make_invite()
    b = _other(house.tmp, "b")
    await fr.on_request(_request_event(made["id"], b, code="004200"))
    req = (await fr.list_requests())[0]
    result = await fr.accept(req["id"], local_name="Patels")
    assert house.announced == ["Patels"]
    friends = await fr.list_friends()
    assert friends[0]["name"] == "Patels" and friends[0]["code"] == "004200"
    assert friends[0]["verified"] is False  # "Not verified" until compared
    assert friends[0]["id"] == result["friend_id"]

    sent: list = []

    class _Sess:
        async def send(self, kind, body=b""):
            sent.append((kind, body))

        async def recv(self, timeout=60):
            return fs.Kind.ACCEPT_OK, b""

        async def close(self):
            sent.append("closed")

    async def open_session(socks, *, onion, keys, me, friend, timeout=0):
        assert friend.house_key == b.house_key and onion == fid.onion_address(bytes([5]) * 32)
        return _Sess()

    monkeypatch.setattr(fc, "open_session", open_session)
    await fr.deliver_pending()
    assert sent[0][0] is fs.Kind.ACCEPT and len(sent[0][1]) == 32
    assert await fr.list_requests() == []  # delivered: the gift is gone with the row
    assert await fr.mark_verified(result["friend_id"])
    assert (await fr.list_friends())[0]["verified"] is True


async def test_an_unreachable_friend_keeps_the_accept_for_later(house, monkeypatch) -> None:
    made = await fr.make_invite()
    await fr.on_request(_request_event(made["id"], _other(house.tmp, "b")))
    await fr.accept((await fr.list_requests())[0]["id"], local_name="Patels")

    async def unreachable(*a, **k):
        raise fc.Unreachable("timed out reaching the friend house")

    monkeypatch.setattr(fc, "open_session", unreachable)
    await fr.deliver_pending()
    req = (await fr.list_requests())[0]
    assert req["state"] == "accepted" and "timed out" in req["last_error"]


async def test_an_unreachable_accept_goes_again_at_30_and_90_seconds(house, monkeypatch) -> None:
    """Testing r25 M2: Tor reloads or restarts around an accept, and the
    other house listed the friendship only ~5.5 min later (the next
    5-minute pass). An accept that can't reach it goes again at +30 s and
    +90 s, then only on the pass; delivered, the count is forgotten."""
    import asyncio

    made = await fr.make_invite()
    await fr.on_request(_request_event(made["id"], _other(house.tmp, "b")))
    await fr.accept((await fr.list_requests())[0]["id"], local_name="Patels")
    req_id = (await fr.list_requests())[0]["id"]
    waits: list[float] = []
    real_sleep = asyncio.sleep
    tasks: list[asyncio.Task] = []

    async def sleep(sec, *a, **k):
        waits.append(sec)
        await real_sleep(0)

    def spawn(coro, name):
        task = asyncio.get_running_loop().create_task(coro)
        tasks.append(task)
        return task

    deliveries: list[int] = []
    fake = fr._service()
    monkeypatch.setattr(fake, "spawn", spawn)
    monkeypatch.setattr(fake, "schedule_deliveries", lambda: deliveries.append(1))
    monkeypatch.setattr(fr, "QUICK_RETRY_SEC", (30.0, 90.0))
    monkeypatch.setattr(fr.asyncio, "sleep", sleep)

    async def unreachable(*a, **k):
        raise fc.Unreachable("timed out reaching the friend house")

    monkeypatch.setattr(fc, "open_session", unreachable)
    for _ in range(3):
        await fr.deliver_pending()
        await asyncio.gather(*tasks)
        tasks.clear()
    assert waits == [30.0, 90.0] and deliveries == [1, 1]  # the third failure waits for the pass
    assert fr._QUICK_FAILS[req_id] == 3

    class _Sess:
        async def send(self, kind, body=b""):
            pass

        async def recv(self, timeout=60):
            return fs.Kind.ACCEPT_OK, b""

        async def close(self):
            pass

    async def reachable(*a, **k):
        return _Sess()

    monkeypatch.setattr(fc, "open_session", reachable)
    await fr.deliver_pending()
    assert req_id not in fr._QUICK_FAILS and await fr.list_requests() == []


async def test_an_unreachable_request_goes_again_soon_but_a_broken_off_one_does_not(
        house, monkeypatch) -> None:
    """Testing r25 M2: the first request of a run took 288 s."""
    _a, text_ = _their_file(house.tmp)
    await fr.send_request(text_, local_name="Smiths")
    req_id = (await fr.list_requests())[0]["id"]
    spawned: list[str] = []
    fake = fr._service()

    def spawn(coro, name):
        spawned.append(name)
        coro.close()

    monkeypatch.setattr(fake, "spawn", spawn)
    monkeypatch.setattr(fr, "QUICK_RETRY_SEC", (30.0, 90.0))

    async def unreachable(socks, *, onion, timeout=0, own_cut=False):
        raise fc.Unreachable("no route")

    monkeypatch.setattr(fc, "open_stream", unreachable)
    await fr.deliver_pending()
    assert spawned == ["friend-houses-deliver-soon"] and fr._QUICK_FAILS[req_id] == 1

    async def open_stream(socks, *, onion, timeout=0, own_cut=False):
        return None, SimpleNamespace(close=lambda: None)

    async def ask(r, w, **kw):
        raise fp.PairingRefused("the other house didn't take the request", after_nonces=True)

    monkeypatch.setattr(fc, "open_stream", open_stream)
    monkeypatch.setattr(fp, "ask", ask)
    fr._QUICK.clear()
    await fr.deliver_pending()
    assert spawned == ["friend-houses-deliver-soon"] and req_id not in fr._QUICK_FAILS


def test_the_friends_page_promises_no_time_it_cant_keep() -> None:
    """Retest 9 measured ~4.5 min before a new friend file is reachable; the
    page said "usually under a minute". It now says what is true, and the
    asking house is told its request may take a few minutes."""
    from pathlib import Path

    jsx = (Path(__file__).resolve().parents[2] / "web/static/friend_houses.jsx").read_text(encoding="utf-8")
    assert "usually under a minute" not in jsx
    assert "Setting up this friend file's address… this can take a few minutes." in jsx
    assert "Your friend’s house may need a few minutes to reach this file after you send it." in jsx
    assert "Their house may still be getting ready — this can take a few minutes. We’ll keep trying." in jsx


def test_the_retry_ladder_tries_often_for_about_ten_minutes() -> None:
    """Retest 9: a new house's pairing address took ~4.5 min to be reachable,
    and the request then waited for the 5-minute pass (304 s). The ladder
    keeps trying at most 2 min apart for about 10 min first."""
    ladder = fr.RETRY_LADDER_SEC
    assert ladder[:3] == (30.0, 60.0, 120.0)
    assert max(ladder) <= 120.0
    assert 600.0 <= sum(ladder) <= 720.0


async def test_a_row_follows_the_ladder_then_leaves_it_to_the_pass(house, monkeypatch) -> None:
    _a, text_ = _their_file(house.tmp)
    await fr.send_request(text_, local_name="Smiths")
    req_id = (await fr.list_requests())[0]["id"]
    spawned: list[str] = []
    fake = fr._service()

    def spawn(coro, name):
        spawned.append(name)
        coro.close()

    monkeypatch.setattr(fake, "spawn", spawn)
    monkeypatch.setattr(fr, "QUICK_RETRY_SEC", fr.RETRY_LADDER_SEC)

    async def unreachable(socks, *, onion, timeout=0, own_cut=False):
        raise fc.Unreachable("no route")

    monkeypatch.setattr(fc, "open_stream", unreachable)
    for _ in range(len(fr.RETRY_LADDER_SEC) + 3):
        fr._QUICK.clear()                                  # the last try ran
        await fr.deliver_pending()
    assert spawned == ["friend-houses-deliver-soon"] * len(fr.RETRY_LADDER_SEC)   # then the 5-minute pass
    assert fr._QUICK_FAILS[req_id] == len(fr.RETRY_LADDER_SEC) + 3


@pytest.mark.parametrize("name", ["", "   ", "‮"])
async def test_a_friend_needs_a_name(house, name) -> None:
    made = await fr.make_invite()
    await fr.on_request(_request_event(made["id"], _other(house.tmp, "b")))
    with pytest.raises(fr.FriendingError, match="name"):
        await fr.accept((await fr.list_requests())[0]["id"], local_name=name)


# ─── B: importing a file, asking, being accepted ──────────────────────────


def _their_file(tmp_path, *, days=7, name="The Smiths") -> tuple[fid.HouseKeys, str]:
    a = _other(tmp_path, "a")
    f = ff.make(a, pairing_onion=PAIRING, invite_id=b"\x33" * 16,
                expires_day=int(time.time() // 86400) + days, name=name)
    return a, f.to_text()


async def test_preview_says_what_the_file_is_without_sending(house) -> None:
    a, text_ = _their_file(house.tmp)
    seen = await fr.preview(text_)
    assert seen["name"] == "The Smiths" and seen["fingerprint"] == fid.fingerprint(a.house_key)
    assert not seen["expired"] and not seen["already_friends"]
    assert await fr.list_requests() == []


async def test_own_and_expired_files_are_refused(house) -> None:
    fid.create()
    own = ff.make(fid.load(), pairing_onion=PAIRING, invite_id=b"\x01" * 16,
                  expires_day=int(time.time() // 86400) + 3, name="Us")
    with pytest.raises(fr.FriendingError, match="own"):
        await fr.send_request(own.to_text(), local_name="Us")
    _, old = _their_file(house.tmp, days=-2)
    with pytest.raises(fr.FriendingError, match="expired"):
        await fr.send_request(old, local_name="Smiths")


async def test_asking_then_being_accepted(house, monkeypatch) -> None:
    a, text_ = _their_file(house.tmp)
    req = await fr.send_request(text_, local_name="Smiths")
    assert req["state"] == "unsent" and "deliver" in house.calls
    with pytest.raises(fr.FriendingError, match="already asked"):
        await fr.send_request(text_, local_name="Smiths")

    async def open_stream(socks, *, onion, timeout=0, own_cut=False):
        assert onion == fid.onion_address(PAIRING)
        return None, SimpleNamespace(close=lambda: None)

    async def ask(r, w, *, file, keys, statement, reach_private, name):
        assert statement.house_key == keys.house_key and len(reach_private) == 32
        return "567890"

    monkeypatch.setattr(fc, "open_stream", open_stream)
    monkeypatch.setattr(fp, "ask", ask)
    await fr.deliver_pending()
    sent = (await fr.list_requests())[0]
    assert sent["state"] == "sent" and sent["code"] == "567890"

    # A's accept arrives (the listener checked the session; core checks the match).
    statement = a.address_statement(ONION, int(time.time()))
    await fr.on_accepted({"event": "accepted", "house": a.house_key.hex(),
                          "statement": statement.to_bytes().hex(),
                          "reach_private": (b"\x44" * 32).hex()})
    friends = await fr.list_friends()
    assert [f["name"] for f in friends] == ["Smiths"] and friends[0]["code"] == "567890"
    assert house.announced == ["Smiths"]
    assert await fr.list_requests() == []
    # A repeat accept (our ACCEPT_OK was lost) changes nothing.
    await fr.on_accepted({"event": "accepted", "house": a.house_key.hex(),
                          "statement": statement.to_bytes().hex(),
                          "reach_private": (b"\x44" * 32).hex()})
    assert len(await fr.list_friends()) == 1


async def test_an_accept_that_beats_our_own_send_is_taken_on_its_next_try(house, monkeypatch) -> None:
    """Retest 6: the other house accepted 0.4 s after seeing the request,
    while this house was still inside its own send (the row still unsent).
    That accept was dropped and answered "stored", so it never came again
    and the friendship was one-sided. Now it is answered "not settled"
    (False), and the accepting house's next try lands on a sent request."""
    a, text_ = _their_file(house.tmp)
    await fr.send_request(text_, local_name="Smiths")
    statement = a.address_statement(ONION, int(time.time()))
    event = {"event": "accepted", "house": a.house_key.hex(),
             "statement": statement.to_bytes().hex(), "reach_private": (b"\x44" * 32).hex()}
    early: list[bool] = []

    async def open_stream(socks, *, onion, timeout=0, own_cut=False):
        return None, SimpleNamespace(close=lambda: None)

    async def ask(r, w, *, file, keys, statement, reach_private, name):
        # The accept arrives while our side of the pairing hasn't returned.
        early.append(await fr.on_accepted(event))
        return "567890"

    monkeypatch.setattr(fc, "open_stream", open_stream)
    monkeypatch.setattr(fp, "ask", ask)
    await fr.deliver_pending()
    assert early == [False]                     # not settled: the other house tries again
    assert await fr.list_friends() == []
    assert (await fr.list_requests())[0]["state"] == "sent"
    assert await fr.on_accepted(event) is True  # its next try
    assert [f["name"] for f in await fr.list_friends()] == ["Smiths"]


async def test_an_early_accept_with_another_session_key_is_still_dropped(house) -> None:
    a, text_ = _their_file(house.tmp)
    await fr.send_request(text_, local_name="Smiths")
    other = _other(house.tmp, "x")
    forged = other.address_statement(ONION, int(time.time()))
    assert forged.house_key != a.house_key
    assert await fr.on_accepted({"event": "accepted", "house": other.house_key.hex(),
                                 "statement": forged.to_bytes().hex(),
                                 "reach_private": (b"\x44" * 32).hex()}) is fr.DECLINED  # not acknowledged
    assert await fr.list_friends() == []
    assert (await fr.list_requests())[0]["state"] == "unsent"


async def test_an_accept_nobody_asked_for_is_dropped(house) -> None:
    stranger = _other(house.tmp, "x")
    await fr.on_accepted({"event": "accepted", "house": stranger.house_key.hex(),
                          "statement": stranger.address_statement(ONION, 1).to_bytes().hex(),
                          "reach_private": (b"\x44" * 32).hex()})
    assert await fr.list_friends() == [] and house.announced == []


async def test_a_friend_added_either_way_arms_the_lookup_trigger(house, monkeypatch) -> None:
    """Retest 8, S1a round 3: a house re-friended a minute after its removal
    couldn't be reached for 7 minutes (a lookup lockout), and nothing armed
    the client-Tor restart because it never said "I'm back". Adding a
    friend now arms it, both when this house accepts and when an accept
    arrives (back_lookup.note_friend_added)."""
    from domovoi.friend_houses import back_lookup as bl

    bl._reset_for_tests()
    made = await fr.make_invite()
    b = _other(house.tmp, "b")
    await fr.on_request(_request_event(made["id"], b))
    await fr.accept((await fr.list_requests())[0]["id"], local_name="Patels")
    assert b.house_key in bl._BACK                            # this house accepted

    a, text_ = _their_file(house.tmp)
    await fr.send_request(text_, local_name="Smiths")

    async def open_stream(socks, *, onion, timeout=0, own_cut=False):
        return None, SimpleNamespace(close=lambda: None)

    async def ask(r, w, *, file, keys, statement, reach_private, name):
        return "567890"

    monkeypatch.setattr(fc, "open_stream", open_stream)
    monkeypatch.setattr(fp, "ask", ask)
    await fr.deliver_pending()
    statement = a.address_statement(ONION, int(time.time()))
    assert await fr.on_accepted({"event": "accepted", "house": a.house_key.hex(),
                                 "statement": statement.to_bytes().hex(),
                                 "reach_private": (b"\x44" * 32).hex()}) is True
    assert a.house_key in bl._BACK                            # its accept arrived
    bl._reset_for_tests()


async def test_unfriending_removes_the_friend(house, monkeypatch) -> None:
    made = await fr.make_invite()
    await fr.on_request(_request_event(made["id"], _other(house.tmp, "b")))
    result = await fr.accept((await fr.list_requests())[0]["id"], local_name="Patels")
    assert await fr.unfriend(result["friend_id"])
    assert await fr.list_friends() == []


# ─── audit R6 FH-11: friending state holes ───────────────────────────────


async def _a_friend(keys: fid.HouseKeys, fid_: str = "fv") -> None:
    from domovoi.friend_houses import store

    async with fr._db() as s:
        await store.insert_friend(
            s, id=fid_, house_key=keys.house_key, session_key=keys.session_key, onion_key=ONION,
            statement=keys.address_statement(ONION, 100).to_bytes(), statement_at=100,
            reach_public=b"\x01" * 32, reach_private=b"\x02" * 32, local_name="V", code="1234",
            added_by="t")


def _file_of(keys: fid.HouseKeys, name="X") -> str:
    return ff.make(keys, pairing_onion=PAIRING, invite_id=b"\x44" * 16,
                   expires_day=int(time.time() // 86400) + 5, name=name).to_text()


async def test_fh11_a_file_naming_a_friends_session_key_is_refused(house) -> None:
    # The PoC: X's file carries friend V's public session key; importing it
    # replaced V's entry in the listener's list and locked V out.
    fid.create(fid.keys_path())
    v = _other(house.tmp, "v")
    await _a_friend(v)
    x = _other(house.tmp, "x")
    x_with_vs_key = fid.HouseKeys(house_seed=x.house_seed, session_private=v.session_private)
    with pytest.raises(fr.FriendingError, match="clashes"):
        await fr.send_request(_file_of(x_with_vs_key), local_name="X")
    assert await fr.list_requests() == []


async def test_fh11_a_request_this_house_sent_can_be_taken_back(house) -> None:
    fid.create(fid.keys_path())
    x = _other(house.tmp, "x")
    made = await fr.send_request(_file_of(x), local_name="X")
    house.calls.clear()
    assert await fr.withdraw(made["id"])
    assert await fr.list_requests() == [] and "reconcile" in house.calls
    assert not await fr.withdraw(made["id"])


async def test_fh11_removing_a_friend_clears_its_requests(house) -> None:
    from domovoi.friend_houses import store

    fid.create(fid.keys_path())
    v = _other(house.tmp, "v")
    await _a_friend(v)
    async with fr._db() as s:
        await store.insert_request(
            s, id="rleft", direction="in", state="accepted", house_key=v.house_key,
            session_key=v.session_key, their_name="V", local_name="V", days=5)
    assert await fr.unfriend("fv")
    assert await fr.list_requests() == []


async def test_fh8_a_new_friend_in_quiet_hours_is_said_when_they_end(house, monkeypatch) -> None:
    # Audit R6 FH-8: the announcement was a notice, and quiet hours (on by
    # default, 22:00-07:00) dropped it for good.
    from domovoi.friend_houses import messages

    async def phrases():
        return ["hey jarvis"]

    monkeypatch.setattr(messages, "wake_phrases", phrases)
    said: list[str] = []

    async def speak(text_):
        said.append(text_)
        return True

    monkeypatch.setattr(fr, "_speak", speak)
    quiet = {"now": True}
    monkeypatch.setattr(fr, "_house_quiet_now", lambda: quiet["now"])
    await fr.announce("The Smiths are now a Friend House.")
    assert said == []
    assert await fr.announce_held() == 0  # still quiet
    quiet["now"] = False
    assert await fr.announce_held() == 1 and said == ["The Smiths are now a Friend House."]
    assert await fr.announce_held() == 0


async def test_an_announcement_no_room_heard_waits_and_is_tried_again(house, monkeypatch) -> None:
    rooms: list[str] = []

    class _Speech:
        def __init__(self, slug):
            pass

        async def announce(self, room, said):
            return list(rooms)

    monkeypatch.setattr("domovoi.sdk.speech.SpeechAPI", _Speech)
    monkeypatch.setattr(fr, "_house_quiet_now", lambda: False)
    await fr.announce("The Smiths are now a Friend House.")
    assert await fr.announce_held() == 0  # still nobody to hear it
    rooms.append("kitchen")
    assert await fr.announce_held() == 1
    assert await fr.announce_held() == 0


async def test_fh8_the_weeks_changes_name_new_friends(house) -> None:
    fid.create(fid.keys_path())
    v = _other(house.tmp, "v")
    await _a_friend(v)
    changes = await fr.recent_changes()
    assert changes[0]["kind"] == "friend" and changes[0]["friend"] == "V"


# ─── pairing v2 (1.5.0): 6-digit codes, old houses and old files ──────────


def _v1_text(keys: fid.HouseKeys, days: int = 5) -> str:
    """A friend file as a house before 1.5.0 makes it (version byte 1)."""
    import base64
    import struct

    name, invite = b"Old House", b"\x55" * 16
    body = struct.pack(">B32s32s32s16s32sIB", 1, keys.house_key, keys.session_key, PAIRING, invite,
                       keys.invite_secret(invite), int(time.time() // 86400) + days, len(name)) + name
    raw = body + keys.sign(fid.CTX_FRIEND_FILE, body)
    return ff.PREFIX + base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


async def test_v2_an_old_houses_file_is_refused_with_a_plain_message(house) -> None:
    fid.create()
    old = _v1_text(_other(house.tmp, "old"))
    for call in (fr.preview(old), fr.send_request(old, local_name="Old")):
        with pytest.raises(ff.OldFriendFile, match="needs updating to add friends"):
            await call
    assert await fr.list_requests() == []


async def test_v2_a_request_imported_before_the_update_stops_with_the_message(house, monkeypatch) -> None:
    from domovoi.friend_houses import store

    fid.create()
    old = _other(house.tmp, "old")
    async with fr._db() as s:
        await store.insert_request(
            s, id="rold", direction="out", state="unsent", house_key=old.house_key,
            session_key=old.session_key, their_name="Old House", local_name="Old",
            invite_id=("55" * 16), reach_public=b"\x01" * 32, reach_gift=b"\x02" * 32,
            friend_file=_v1_text(old), days=5)
    dialled: list = []

    async def open_stream(socks, *, onion, timeout=0, own_cut=False):
        dialled.append(onion)
        raise fc.Unreachable("not expected")

    monkeypatch.setattr(fc, "open_stream", open_stream)
    await fr.deliver_pending()
    await fr.deliver_pending()
    assert dialled == []  # never asked with the old pairing, never dialled
    req = (await fr.list_requests())[0]
    assert req["last_error"] == ff.OLD_FILE and req["trying"] is False and req["state"] == "unsent"


async def test_v2_a_4_digit_code_from_the_listener_is_dropped(house) -> None:
    made = await fr.make_invite()
    await fr.on_request(_request_event(made["id"], _other(house.tmp, "b"), code="1234"))
    assert await fr.list_requests() == []
    assert len(await fr.list_invites()) == 1  # not used up


async def test_v2_friends_made_with_4_digits_keep_their_code(house, db_session) -> None:
    import sqlalchemy.exc

    from domovoi.friend_houses import store

    old = _other(house.tmp, "old")
    await _a_friend(old, "fold")  # code "1234", made before 1.5.0
    friends = await fr.list_friends()
    assert [(f["id"], f["code"], f["verified"]) for f in friends] == [("fold", "1234", False)]
    assert await fr.mark_verified("fold")
    for bad in ("12345", "1234567"):
        with pytest.raises(sqlalchemy.exc.IntegrityError):
            async with fr._db() as s:
                await store.insert_friend(
                    s, id="fbad", house_key=b"\x61" * 32, session_key=b"\x62" * 32,
                    onion_key=b"\x63" * 32, statement=b"x", statement_at=1,
                    reach_public=b"\x01" * 32, reach_private=None, local_name="Bad", code=bad,
                    added_by="t")


async def test_a_request_broken_off_partway_is_not_retried_and_closes_the_file(
        house, monkeypatch) -> None:
    # B: a run that failed after the nonces were out stops the retries.
    _a, text_ = _their_file(house.tmp)
    await fr.send_request(text_, local_name="Smiths")
    tries: list[int] = []

    async def open_stream(socks, *, onion, timeout=0, own_cut=False):
        return None, SimpleNamespace(close=lambda: None)

    async def ask(r, w, **kw):
        tries.append(1)
        raise fp.PairingRefused("the other house didn't take the request", after_nonces=True)

    monkeypatch.setattr(fc, "open_stream", open_stream)
    monkeypatch.setattr(fp, "ask", ask)
    await fr.deliver_pending()
    await fr.deliver_pending()
    req = (await fr.list_requests())[0]
    assert tries == [1] and req["trying"] is False and req["last_error"] == fr.STOPPED_ERROR

    # A: the listener's "closed" event closes the file for good.
    made = await fr.make_invite()
    assert await fr.notice() is None
    await fr.on_event({"event": "invite_closed", "invite": made["id"]})
    assert made["id"] not in [i["id"] for i in await fr.list_invites()]


async def test_a_closed_friend_file_leaves_a_notice_until_dismissed_or_replaced(house) -> None:
    from domovoi import main

    made = await fr.make_invite()
    await fr.on_event({"event": "invite_closed", "invite": made["id"]})
    shown = (await main.admin_friend_houses_status())["notice"]
    assert shown["kind"] == "invite_closed" and shown["text"] == fr.INVITE_CLOSED_NOTICE
    await fr.make_invite()  # a new file answers it
    assert await fr.notice() is None
    other = await fr.make_invite()
    await fr.on_event({"event": "invite_closed", "invite": other["id"]})
    assert await fr.notice() is not None
    await main.admin_friend_houses_dismiss_notice()
    assert (await main.admin_friend_houses_status())["notice"] is None


# ─── Testing r21, F-9: one friend request, one pairing, one code ─────────


async def test_r21_delivery_passes_never_overlap_and_one_asked_meanwhile_runs_after(monkeypatch) -> None:
    """The import's pass and the retry pass both asked the same friend file
    at once; both pairings completed at the other house, which kept the
    first code while this house kept the last: the codes differed."""
    import asyncio

    live = {"now": 0, "max": 0, "runs": 0}
    gate = asyncio.Event()

    async def once():
        live["now"] += 1
        live["max"] = max(live["max"], live["now"])
        live["runs"] += 1
        await gate.wait()
        live["now"] -= 1

    monkeypatch.setattr(fr, "_deliver_pending_once", once)
    monkeypatch.setattr(fr, "_DELIVERING", {"lock": None, "again": False})
    first = asyncio.create_task(fr.deliver_pending())
    await asyncio.sleep(0.02)
    await fr.deliver_pending()       # the retry pass, mid-run: noted, not run alongside
    await fr.deliver_pending()
    gate.set()
    await first
    assert live["max"] == 1 and live["runs"] == 2


def test_r21_the_listener_finishes_one_pairing_per_friend_file(tmp_path) -> None:
    """A second run on the same friend file can't start while one runs, nor
    after one finished (another code would be computed at the asking house)."""
    from domovoi.friend_houses import listener as fl

    keys = fid.create(tmp_path / "k.json")
    state = fl.State(tmp_path, keys, pq_ok=True)
    invite = b"\x07" * 16
    state.invite_open = lambda i: True        # an open friend file
    state.pairing_allowed = lambda i: True
    assert state.start_try(invite)
    assert not state.start_try(invite)        # one at a time
    state.end_try(invite, counts=False)
    assert state.start_try(invite)
    state._answered.add(invite)                # that run finished
    state.end_try(invite, counts=False)
    assert not state.start_try(invite)


# ─── Each try's dial limit (retest 10, item 4) ────────────────────────────
# The first accept dial waited out Tor's 120 s SocksTimeout before the
# ladder began (157 s in all). A try now dials for 45 s, then 90 s, then
# the full limit; a cut-short try is a failed try and feeds the ladder.


async def test_an_accept_dial_is_never_cut_short(house, monkeypatch) -> None:
    """An accept dials the friend's house onion with the full limit: a cut
    there would hide back_lookup's restart signal (Security, push B)."""
    made = await fr.make_invite()
    await fr.on_request(_request_event(made["id"], _other(house.tmp, "b")))
    await fr.accept((await fr.list_requests())[0]["id"], local_name="Patels")
    req_id = (await fr.list_requests())[0]["id"]
    monkeypatch.setattr(fr._service(), "spawn", lambda coro, name: coro.close())
    monkeypatch.setattr(fr, "QUICK_RETRY_SEC", fr.RETRY_LADDER_SEC)
    calls: list[dict] = []

    async def pending(socks, *, onion, keys, me, friend, **kw):
        calls.append(kw)
        raise fc.Unreachable("timed out reaching the friend house")

    monkeypatch.setattr(fc, "open_session", pending)
    for _ in range(2):
        fr._QUICK.clear()
        await fr.deliver_pending()
    assert calls == [{}, {}]                                  # the default (full) limit, no cut, every try
    assert fr._QUICK_FAILS[req_id] == 2


async def test_each_try_dials_longer_then_the_full_limit(house, monkeypatch) -> None:
    """45 s, 90 s, then the full dial: a slow but working rendezvous on a
    slow Tor is not cut short on every try."""
    _a, text_ = _their_file(house.tmp)
    await fr.send_request(text_, local_name="Smiths")
    req_id = (await fr.list_requests())[0]["id"]
    fake = fr._service()
    monkeypatch.setattr(fake, "spawn", lambda coro, name: coro.close())
    limits: list[float] = []

    async def pending(socks, *, onion, timeout=fc.CONNECT_TIMEOUT_SEC, own_cut=False):
        limits.append(timeout)
        raise fc.Unreachable("timed out reaching the other house")

    monkeypatch.setattr(fc, "open_stream", pending)
    for _ in range(5):
        fr._QUICK.clear()
        await fr.deliver_pending()
    assert limits == [45.0, 90.0, fc.CONNECT_TIMEOUT_SEC, fc.CONNECT_TIMEOUT_SEC, fc.CONNECT_TIMEOUT_SEC]
    assert fr.try_timeout(req_id) == fc.CONNECT_TIMEOUT_SEC
    fr._reached(req_id)
    assert fr.try_timeout(req_id) == 45.0                     # reached: the next row starts short again


async def test_tries_never_stack_two_dials_to_one_friend(house, monkeypatch) -> None:
    """A try asked for while a dial is in flight (a ladder step, an import,
    a reconcile) never opens a second dial: the running pass goes once
    more after it."""
    import asyncio

    _a, text_ = _their_file(house.tmp)
    await fr.send_request(text_, local_name="Smiths")
    monkeypatch.setattr(fr._service(), "spawn", lambda coro, name: coro.close())
    release = asyncio.Event()
    in_flight = {"now": 0, "most": 0, "dials": 0}

    async def slow(socks, *, onion, timeout=fc.CONNECT_TIMEOUT_SEC, own_cut=False):
        in_flight["now"] += 1
        in_flight["dials"] += 1
        in_flight["most"] = max(in_flight["most"], in_flight["now"])
        try:
            await release.wait()
            raise fc.Unreachable("timed out reaching the other house")
        finally:
            in_flight["now"] -= 1

    monkeypatch.setattr(fc, "open_stream", slow)
    first = asyncio.create_task(fr.deliver_pending())
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    for _ in range(3):
        await fr.deliver_pending()                            # asked again while dialling
    release.set()
    await first
    assert in_flight["most"] == 1 and in_flight["dials"] == 2  # once more after, never alongside


def test_a_cut_short_try_is_not_tor_looking_stuck(monkeypatch) -> None:
    """The limit is this house's own: a try cut short under the full wait
    never counts toward "Tor looks stuck" nor back_lookup's failures; a
    full-length wait still does."""
    import inspect

    from domovoi.friend_houses import back_lookup

    assert fr.DIAL_TRY_SEC[0] == 45.0 and fr.DIAL_TRY_SEC[1] == 90.0
    assert fr.DIAL_TRY_SEC[-1] == fc.CONNECT_TIMEOUT_SEC
    assert fc.CUT_SHORT not in fc.TOR_TIMEOUTS and fc.CUT_SHORT not in back_lookup.LOOKUP_FAILURES
    routes: list[str] = []
    monkeypatch.setattr(fc, "fresh_route", routes.append)
    monkeypatch.setitem(fc._TOR, "since", None)
    monkeypatch.setitem(fc._TOR, "failures", 0)
    for _ in fr.DIAL_TRY_SEC[:-1]:
        err = fc._timed_out("x.onion", True, "timed out reaching the friend house")
        assert str(err) == fc.CUT_SHORT
    assert fc._TOR["failures"] == 0 and fc._TOR["since"] is None
    err = fc._timed_out("x.onion", False, "timed out reaching the friend house")
    assert str(err) == "timed out reaching the friend house" and fc._TOR["failures"] == 1
    assert routes == ["x.onion"] * len(fr.DIAL_TRY_SEC)              # a new circuit after every cut
    src = inspect.getsource(fc.open_stream)                          # the request's dial opts in ...
    assert "raise _timed_out(onion, own_cut and timeout < CONNECT_TIMEOUT_SEC," in src
    assert inspect.signature(fc.open_stream).parameters["own_cut"].default is False
    assert "own_cut" not in inspect.signature(fc.open_session).parameters   # ... a house-onion dial can't
    assert 'raise _timed_out(onion, False, "timed out reaching the friend house")' in inspect.getsource(fc.open_session)
    assert "own_cut=True" in inspect.getsource(fr.deliver_request)
    assert "own_cut" not in inspect.getsource(fr.deliver_accept)


# ─── Retest 11: a failed try says why and how far it got ─────────────────


async def test_a_failed_accept_says_why_and_how_far_it_got(house, monkeypatch, caplog) -> None:
    import asyncio
    import logging

    caplog.set_level(logging.INFO, logger="domovoi.friend_houses.friending")
    made = await fr.make_invite()
    await fr.on_request(_request_event(made["id"], _other(house.tmp, "b")))
    await fr.accept((await fr.list_requests())[0]["id"], local_name="Patels")
    monkeypatch.setattr(fr._service(), "spawn", lambda coro, name: coro.close())
    monkeypatch.setattr(fr, "QUICK_RETRY_SEC", (30.0, 60.0))
    fr._QUICK_FAILS.clear()
    fr._QUICK.clear()

    async def unreachable(socks, *, onion, keys, me, friend, **kw):
        raise fc.Unreachable("timed out reaching the friend house")

    monkeypatch.setattr(fc, "open_session", unreachable)
    await fr.deliver_pending()
    line = next(r.getMessage() for r in caplog.records if "didn't get through" in r.getMessage())
    assert line.startswith("Friend Houses: an accept didn't get through (timed out reaching the friend house; "
                           "connecting; ")
    assert "tried again in 30 s" in line
    caplog.clear()

    class _Silent:                                             # the retest 11 case: connected, no answer
        async def send(self, kind, body=b""):
            pass

        async def recv(self, timeout=60):
            raise fs.SessionRefused("stream ended")

        async def close(self):
            pass

    async def connects(socks, *, onion, keys, me, friend, **kw):
        await asyncio.sleep(0)
        return _Silent()

    monkeypatch.setattr(fc, "open_session", connects)
    fr._QUICK.clear()
    await fr.deliver_pending()
    line = next(r.getMessage() for r in caplog.records if "didn't get through" in r.getMessage())
    assert "(stream ended; accept sent after " in line and "waiting for its answer" in line


def test_the_reason_in_the_log_is_plain_words_only() -> None:
    assert fr._why_words("timed out reaching the friend house") == "timed out reaching the friend house"
    assert fr._why_words("bad\n\x1b[31mtext{}") == "bad31mtext"
    assert fr._why_words("") == "no reason given" and len(fr._why_words("a" * 500)) == 160
    assert fr._why_words("caf\u00e9 \u202eevil\r\nline") == "caf evilline"     # ASCII only, no controls



@pytest.mark.parametrize(("why", "says"), [
    ("this house isn't ready for DFH2 yet; not calling a friend on DFH1 that would be refused",
     "as soon as this house speaks DFH2, at the latest in 30 s"),
    ("timed out reaching the friend house", "tried again in 30 s"),
    ("this house can't speak DFH2 (its check failed or its key is missing); not calling a friend on DFH1 "
     "that would be refused", "tried again in 30 s"),
], ids=["not-ready", "timeout", "cant"])
def test_the_retry_line_says_when_it_really_goes(monkeypatch, caplog, why, says) -> None:
    """Retest 13: a not-ready failure goes again when DFH2 is back, not at
    the 30 s timer; the line said only "in 30 s"."""
    import logging

    from domovoi.friend_houses import connect as fc_

    caplog.set_level(logging.INFO, logger="domovoi.friend_houses.friending")
    monkeypatch.setattr(fr, "QUICK_RETRY_SEC", (30.0,))
    monkeypatch.setattr(fr, "_QUICK_FAILS", {})
    monkeypatch.setattr(fr, "_QUICK", {})
    fr._unreached("row1", why, what="an accept")
    line = next(r.getMessage() for r in caplog.records if "didn't get through" in r.getMessage())
    assert line.endswith(says)
    assert fc_._why_not_dfh1().startswith((fr.NOT_READY_FOR_DFH2, "this house can't speak DFH2"))
