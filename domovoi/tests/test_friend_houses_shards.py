"""Several hidden addresses ("shards") for Friend Houses (FRIEND-SHARDS, 1.6.0).

A house keeps its friends over several friends-only onions of its own, 64
each: ``hs-main`` stays shard 0 and shards 1, 2, ... are ``hs-main-N``. The
risk this file guards is the one the design names: a path that sends a
friend ANOTHER shard's statement makes that friend take it as this house's
new address and lose the house. So, with the shard size forced to 1, every
way this house calls a friend is checked to send that friend's own shard's
statement, and the listener to answer on socket N with shard N's.

Not here: whether real Tor really serves several onions and takes a reload
for one of them well (that needs the real-Tor two-house run).
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import re
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from domovoi import admin_auth
from domovoi.friend_houses import connect as fc
from domovoi.friend_houses import direct_service as ds
from domovoi.friend_houses import friend_file as ff
from domovoi.friend_houses import friending as fr
from domovoi.friend_houses import goodbye
from domovoi.friend_houses import identity as fid
from domovoi.friend_houses import limits
from domovoi.friend_houses import listener as fl
from domovoi.friend_houses import listener_runtime as lrt
from domovoi.friend_houses import messages
from domovoi.friend_houses import pairing as fp
from domovoi.friend_houses import plugin_mail as pm
from domovoi.friend_houses import plugin_sender, presence
from domovoi.friend_houses import service as svc
from domovoi.friend_houses import session as fs
from domovoi.friend_houses import store
from domovoi.friend_houses import tor_config as tc
from domovoi.tests.conftest import requires_db
from domovoi.tests.friend_houses_testkit import no_tasks_left_behind  # noqa: F401  (autouse)
from domovoi.tests.test_friend_houses_service import _friend, house, linux_only  # noqa: F401  (the Tor/Docker fakes)

REPO = Path(__file__).resolve().parents[2]
EPOCH = b"\x05" * 8
PAIRING = bytes([7]) * 32
ONIONS = {0: bytes([0xA0]) * 32, 1: bytes([0xA1]) * 32, 2: bytes([0xA2]) * 32}
FRIEND_ONION = {"f1": bytes([0xB1]) * 32, "f2": bytes([0xB2]) * 32}


# ─── the torrc: one onion service per shard ───────────────────────────────


def _torrc(shards: tuple[int, ...]) -> str:
    w = tc.wanted(enabled=True, internet_policy="always", friends=len(shards), open_invites=0, shards=shards)
    return tc.render_torrc(w)


def test_the_torrc_has_one_onion_service_and_socket_per_shard() -> None:
    lines = _torrc((0, 1, 2)).splitlines()
    dirs = [ln for ln in lines if ln.startswith("HiddenServiceDir")]
    ports = [ln for ln in lines if ln.startswith("HiddenServicePort")]
    assert dirs == ["HiddenServiceDir /var/lib/fh/hs-main", "HiddenServiceDir /var/lib/fh/hs-main-1",
                    "HiddenServiceDir /var/lib/fh/hs-main-2"]
    assert ports == ["HiddenServicePort 80 unix:/run/fh/listen/main.sock",
                     "HiddenServicePort 80 unix:/run/fh/listen/main-1.sock",
                     "HiddenServicePort 80 unix:/run/fh/listen/main-2.sock"]
    # Each port line follows its own dir line (Tor reads them in order).
    assert [lines.index(p) - lines.index(d) for d, p in zip(dirs, ports)] == [1, 1, 1]


def test_every_shard_keeps_tors_default_introduction_points() -> None:
    for line in _torrc((0, 1)).splitlines():
        if line.strip().startswith("HiddenServiceNumIntroductionPoints"):
            assert int(line.split()[1]) <= 3  # none is the default 3: the size of a shard assumes it


def test_shard_zero_is_the_house_s_old_address_with_nothing_changed() -> None:
    single = tc.render_torrc(tc.wanted(enabled=True, internet_policy="always", friends=3, open_invites=0))
    explicit = _torrc((0,))
    assert single == explicit
    assert "HiddenServiceDir /var/lib/fh/hs-main\n" in single and "hs-main-" not in single
    assert tc.shard_dir(0) == "hs-main" and tc.shard_socket_name(0) == "main.sock"
    assert tc.shard_dir(3) == "hs-main-3" and tc.shard_socket_name(3) == "main-3.sock"
    for bad in (-1, True, "1", 10_000):
        with pytest.raises(ValueError):
            tc.shard_dir(bad)  # type: ignore[arg-type]


def test_a_shard_coming_or_going_is_a_reload() -> None:
    """AWAY-RESTART-STALL: a restart replaces every onion's intro points; a
    shard comes with its friends' keys already on disk (retest 5 step 3b)."""
    def w(*shards: int) -> tc.Wanted:
        return tc.wanted(enabled=True, internet_policy="always", friends=2, open_invites=0, shards=shards)

    assert tc.plan_change(w(0), w(0, 1)) == "reload"    # its keys are on disk before the torrc names it
    assert tc.plan_change(w(0, 1), w(0)) == "reload"    # one going can't be left open (retest 4)
    assert tc.plan_change(w(0, 1), w(1)) == "reload"
    assert tc.plan_change(w(0), w(1)) == "reload"      # one comes in, one goes
    assert tc.plan_change(w(0, 1), w(0, 1)) == "reload"
    assert w(0, 1).shards == (0, 1) and w(1, 0, 1).shards == (0, 1)
    # No friends: no friends' onion at all.
    assert tc.wanted(enabled=True, internet_policy="always", friends=0, open_invites=1, shards=(0, 1)).shards == ()


# ─── Tor's folders: a friend's key only on its own shard ──────────────────


def test_authorize_and_deauthorize_touch_only_the_friends_own_shard(tmp_path) -> None:
    folder = tc.TorFolder(tmp_path)
    folder.ensure()
    a, b = tc.ReachKey.generate(), tc.ReachKey.generate()
    folder.authorize("f1", a.public, 0)
    folder.authorize("f2", b.public, 1)
    assert (tmp_path / "data/hs-main/authorized_clients/f1.auth").exists()
    assert (tmp_path / "data/hs-main-1/authorized_clients/f2.auth").exists()
    assert not (tmp_path / "data/hs-main/authorized_clients/f2.auth").exists()
    assert not (tmp_path / "data/hs-main-1/authorized_clients/f1.auth").exists()
    assert folder.authorized(0) == {"f1"} and folder.authorized(1) == {"f2"} and folder.authorized() == {"f1", "f2"}
    assert folder.authorized_by_shard() == {0: {"f1"}, 1: {"f2"}}
    folder.deauthorize("f2", 0)                 # the wrong shard: nothing happens
    assert folder.authorized(1) == {"f2"}
    folder.deauthorize("f2", 1)
    assert folder.authorized(1) == set() and folder.authorized(0) == {"f1"}
    assert folder.shards_on_disk() == {0, 1}    # an empty shard's folder stays, to be reused
    assert (tmp_path / "data/hs-main-1/authorized_clients").is_dir()


def test_each_shard_has_its_own_digest_and_its_own_socket(tmp_path) -> None:
    folder = tc.TorFolder(tmp_path)
    folder.ensure()
    k = tc.ReachKey.generate()
    folder.authorize("f1", k.public, 0)
    folder.authorize("f2", k.public, 1)
    before = folder.shard_digests()
    folder.authorize("f3", k.public, 1)         # a friend arrives on shard 1
    after = folder.shard_digests()
    assert after[0] == before[0] and after[1] != before[1]   # shard 0's clients are as they were
    assert folder.shard_socket_path(0).name == "main.sock" and folder.shard_socket_path(2).name == "main-2.sock"
    # The whole-config digest (what decides "nothing to reload") sees a shard's change too.
    d = folder.config_digest()
    folder.deauthorize("f3", 1)
    assert folder.config_digest() != d
    folder.authorize("f3", k.public, 1)
    assert folder.config_digest() == d


def test_a_shard_folder_is_private_and_a_stray_name_is_no_shard(tmp_path) -> None:
    folder = tc.TorFolder(tmp_path)
    folder.ensure()
    folder.ensure_shard(2)
    assert (tmp_path / "data/hs-main-2/authorized_clients").is_dir()
    (tmp_path / "data/hs-main-x").mkdir()
    (tmp_path / "data/hs-main-07").mkdir()
    (tmp_path / "data/hs-main-1").write_text("a file")
    assert folder.shards_on_disk() == {0, 2}
    with pytest.raises(ValueError):
        folder.authorize("../x", tc.ReachKey.generate().public, 1)


# ─── the listener answers on socket N with shard N's hello ────────────────


def _hello_files(folder: Path, us: fid.HouseKeys, *, v2: bool = False) -> None:
    for shard, onion in ONIONS.items():
        (folder / fl.hello_name(shard)).write_bytes(fs.Hello(us.address_statement(onion, 1_800_000_000), EPOCH).to_bytes())
        if v2:
            (folder / fl.hello2_name(shard)).write_bytes(
                fs.Hello(us.address_statement_v2(onion, 1_800_000_000), EPOCH).to_bytes())


def test_hello_file_names_and_sockets() -> None:
    assert [fl.hello_name(n) for n in (0, 1, 12)] == ["hello.bin", "hello-1.bin", "hello-12.bin"]
    assert [fl.hello2_name(n) for n in (0, 1)] == ["hello2.bin", "hello2-1.bin"]
    assert fl.shard_of_hello_file("hello.bin") == 0 and fl.shard_of_hello_file("hello2-3.bin") == 3
    for other in ("friends.json", "hello-0.bin", "hello-01.bin", "hello-.bin", "hello3.bin"):
        assert fl.shard_of_hello_file(other) is None
    base = Path("/run/fh-listen/main.sock")
    assert [fl.socket_for(base, n).name for n in (0, 1, 2)] == ["main.sock", "main-1.sock", "main-2.sock"]


async def _listener_state(tmp_path, us, friend, *, v2: bool = False, pq_ok: bool = False):
    folder = tmp_path / "listener"
    folder.mkdir()
    _hello_files(folder, us, v2=v2)
    (folder / fl.FRIENDS_FILE).write_text(json.dumps(
        {friend.session_key.hex(): {"house": friend.house_key.hex(), "pending": False}}))
    state = fl.State(folder, us, pq_ok=pq_ok)
    servers = {}
    for shard in ONIONS:
        servers[shard] = await asyncio.start_server(lambda r, w, n=shard: fl.handle(r, w, state, n), "127.0.0.1", 0)
    return state, servers


async def test_the_listener_answers_on_socket_n_with_shard_n(tmp_path) -> None:
    us = fid.create(tmp_path / "us" / "house-keys.json")
    them = fid.create(tmp_path / "them" / "house-keys.json")
    state, servers = await _listener_state(tmp_path, us, them)
    mine = fs.Hello(them.address_statement(bytes(32), 1_800_000_000), b"\x03" * 8)
    try:
        for shard, onion in ONIONS.items():
            port = servers[shard].sockets[0].getsockname()[1]
            r, w = await asyncio.open_connection("127.0.0.1", port)
            sess = await fs.initiate(r, w, keys=them, me=mine, friend=fs.Friend(us.house_key, us.session_key))
            assert sess.peer.statement.onion_key == onion, shard
            await sess.close()
    finally:
        for server in servers.values():
            server.close()
            await server.wait_closed()


async def test_the_listener_answers_dfh2_with_shard_n_s_v2_hello(tmp_path) -> None:
    us = fid.create(tmp_path / "us" / "house-keys.json")
    them = fid.create(tmp_path / "them" / "house-keys.json")
    state, servers = await _listener_state(tmp_path, us, them, v2=True, pq_ok=True)
    mine = fs.Hello(them.address_statement_v2(bytes(32), 1_800_000_000), b"\x03" * 8)
    try:
        for shard, onion in ONIONS.items():
            port = servers[shard].sockets[0].getsockname()[1]
            r, w = await asyncio.open_connection("127.0.0.1", port)
            sess = await fs.initiate(r, w, keys=them, me=mine, friend=fs.Friend(us.house_key, us.session_key),
                                     hybrid=True)
            assert sess.hybrid and sess.peer.statement.onion_key == onion, shard
            await sess.close()
    finally:
        for server in servers.values():
            server.close()
            await server.wait_closed()


async def test_a_shard_with_no_hello_yet_answers_nobody(tmp_path) -> None:
    us = fid.create(tmp_path / "us" / "house-keys.json")
    them = fid.create(tmp_path / "them" / "house-keys.json")
    state, servers = await _listener_state(tmp_path, us, them)
    (state.folder / fl.hello_name(1)).unlink()          # shard 1 isn't running: no hello
    mine = fs.Hello(them.address_statement(bytes(32), 1_800_000_000), b"\x03" * 8)
    try:
        r, w = await asyncio.open_connection("127.0.0.1", servers[1].sockets[0].getsockname()[1])
        with pytest.raises((fs.SessionRefused, ConnectionError, asyncio.IncompleteReadError, OSError)):
            await fs.initiate(r, w, keys=them, me=mine, friend=fs.Friend(us.house_key, us.session_key))
        r, w = await asyncio.open_connection("127.0.0.1", servers[0].sockets[0].getsockname()[1])
        sess = await fs.initiate(r, w, keys=them, me=mine, friend=fs.Friend(us.house_key, us.session_key))
        assert sess.peer.statement.onion_key == ONIONS[0]  # shard 0 is unaffected
        await sess.close()
    finally:
        for server in servers.values():
            server.close()
            await server.wait_closed()


def test_the_listener_container_gets_a_socket_per_shard() -> None:
    common = dict(image_id="sha256:x", keys=Path("/k"), files=Path("/f"), sockets=Path("/s"), uid=1, gid=1)
    one = lrt.run_args(**common)
    assert "--shards" not in one                       # a house with one address: the arguments of before
    many = lrt.run_args(**common, shards=3)
    assert many[many.index("--shards") + 1] == "3"
    assert many[many.index("--socket") + 1] == "/run/fh-listen/main.sock"


# ─── the database: which shard a friend, a friend file, a request is on ───


@pytest.fixture
async def dbhouse(tmp_path, monkeypatch, db_session):
    """This house, one shard per friend (SHARD_SIZE 1), with a hello for each
    of three shards in the service's state and a service stand-in for the
    friending module that uses the REAL ``hello_for``."""
    from domovoi import egress
    from domovoi.config import settings

    await db_session.execute(text("DELETE FROM household_settings WHERE key = 'friend_houses'"))
    await db_session.execute(text("DELETE FROM friend_houses_goodbyes"))
    await db_session.commit()
    keys_path = tmp_path / "us" / "house-keys.json"
    us = fid.create(keys_path)
    monkeypatch.setattr(fid, "keys_path", lambda: keys_path)
    monkeypatch.setattr(settings, "friend_houses_enabled", True, raising=False)
    monkeypatch.setattr(egress, "policy", lambda: "always")
    monkeypatch.setattr(limits, "SHARD_SIZE", 1)
    now = int(time.time())
    monkeypatch.setitem(svc._STATE, "hellos", {n: fs.Hello(us.address_statement(o, now), EPOCH) for n, o in ONIONS.items()})
    monkeypatch.setitem(svc._STATE, "hellos2", {n: fs.Hello(us.address_statement_v2(o, now), EPOCH)
                                                for n, o in ONIONS.items()})
    monkeypatch.setitem(svc._STATE, "onions", dict(ONIONS))
    monkeypatch.setitem(svc._STATE, "onion", ONIONS[0])
    spawned: list[str] = []

    def spawn(coro, name):
        spawned.append(name)
        coro.close()

    monkeypatch.setattr(svc, "spawn", spawn)
    calls: list[str] = []

    async def noop(*a, **k):
        return None

    fake = SimpleNamespace(
        hello_for=svc.hello_for, hello_pq_for=svc.hello_pq_for, apply_soon=noop, reconcile=noop,
        reconcile_within=noop, schedule_deliveries=lambda: calls.append("deliver"), spawn=spawn,
        pairing_onion=lambda: PAIRING, socks_path=lambda: tmp_path / "socks")
    monkeypatch.setattr(fr, "_service", lambda: fake)
    announced: list[str] = []

    async def new_friend(name):
        announced.append(name)

    monkeypatch.setattr(fr, "_new_friend", new_friend)
    async with fr._db() as s:
        await store.set_epoch(s, EPOCH, "marker")
    yield SimpleNamespace(us=us, tmp=tmp_path, calls=calls, announced=announced, now=now)
    await db_session.rollback()
    await db_session.execute(text("DELETE FROM household_settings WHERE key = 'friend_houses'"))
    await db_session.execute(text("DELETE FROM friend_houses_goodbyes"))
    await db_session.commit()


@pytest.fixture
def dials(monkeypatch):
    """Every ``open_session`` is recorded (the shard's onion this house calls
    with, the house it calls) and fails as unreachable."""
    seen: list[SimpleNamespace] = []

    async def open_session(socks, *, onion, keys, me, friend, timeout=0, plan=None):
        seen.append(SimpleNamespace(onion=onion, me=me.statement.onion_key, house=friend.house_key))
        raise fc.Unreachable("no route (test)")

    monkeypatch.setattr(fc, "open_session", open_session)
    return seen


async def _add_friends(dbhouse, tmp_path, n: int = 2):
    """f1 on shard 0, f2 on shard 1, ...: each a house of its own."""
    out = []
    async with fr._db() as s:
        for i in range(1, n + 1):
            keys = fid.create(tmp_path / f"friend{i}" / "house-keys.json")
            onion = bytes([0xB0 + i]) * 32
            await store.insert_friend(
                s, id=f"f{i}", house_key=keys.house_key, session_key=keys.session_key, onion_key=onion,
                statement=keys.address_statement(onion, 100).to_bytes(), statement_at=100,
                reach_public=bytes([i]) * 32, reach_private=bytes([i + 10]) * 32, local_name=f"House {i}",
                code="1234", added_by="t", shard=i - 1)
            out.append(keys)
    return out


def _mine_on(dials, keys) -> set[bytes]:
    """The shard onions this house called ``keys`` with."""
    return {d.me for d in dials if d.house == keys.house_key}


@requires_db
async def test_the_migration_defaults_every_existing_row_to_shard_zero(dbhouse, db_session) -> None:
    rows = (await db_session.execute(text(
        "SELECT table_name, data_type, column_default, is_nullable FROM information_schema.columns "
        "WHERE column_name = 'shard' AND table_name IN ('friend_houses_friends', 'friend_houses_invites', "
        "'friend_houses_requests', 'friend_houses_goodbyes')"))).all()
    assert {r[0] for r in rows} == {"friend_houses_friends", "friend_houses_invites",
                                    "friend_houses_requests", "friend_houses_goodbyes"}
    assert all(r[1] == "smallint" and r[2] == "0" and r[3] == "NO" for r in rows)
    # A row written the way every release before this one wrote it: no shard named.
    keys = fid.create(dbhouse.tmp / "old" / "house-keys.json")
    await db_session.execute(text(
        "INSERT INTO friend_houses_friends (id, house_key, session_key, onion_key, statement, statement_at, "
        "reach_public, local_name, state) VALUES ('fold', :h, :s, :o, :st, 1, :rp, 'Old', 'active')"),
        {"h": keys.house_key, "s": keys.session_key, "o": bytes(32), "st": b"x", "rp": bytes(32)})
    await db_session.execute(text(
        "INSERT INTO friend_houses_invites (id, expires_at) VALUES (repeat('ab', 16), now() + interval '1 day')"))
    await db_session.commit()
    assert (await db_session.execute(text("SELECT shard FROM friend_houses_friends WHERE id = 'fold'"))).scalar() == 0
    assert (await db_session.execute(text("SELECT shard FROM friend_houses_invites WHERE id = repeat('ab', 16)"))).scalar() == 0
    async with fr._db() as s:
        assert (await store.friend(s, "fold")).shard == 0


@requires_db
async def test_a_new_friend_goes_to_the_lowest_shard_with_room(dbhouse, monkeypatch) -> None:
    monkeypatch.setattr(limits, "SHARD_SIZE", 2)
    async with fr._db() as s:
        assert await store.assign_shard(s) == 0
    keys = []
    async with fr._db() as s:
        for i in range(1, 6):
            k = fid.create(dbhouse.tmp / f"x{i}" / "house-keys.json")
            keys.append(k)
            shard = await store.assign_shard(s)
            await store.insert_friend(
                s, id=f"x{i}", house_key=k.house_key, session_key=k.session_key, onion_key=bytes([i]) * 32,
                statement=b"s", statement_at=1, reach_public=bytes([i]) * 32, reach_private=None,
                local_name=f"X{i}", code=None, added_by="t", shard=shard)
        shards = {r.id: r.shard for r in await store.active_friends(s)}
    assert shards == {"x1": 0, "x2": 0, "x3": 1, "x4": 1, "x5": 2}  # a new shard only when all are full
    async with fr._db() as s:
        await store.delete_friend(s, "x1")      # removing a friend frees its place...
        assert await store.assign_shard(s) == 0  # ...and the lowest shard with room is taken again
        assert await store.shard_summary(s) == {0: 1, 1: 2, 2: 1}


@requires_db
async def test_a_friend_file_reserves_its_shard_and_the_friend_lands_on_it(dbhouse) -> None:
    first, second = await fr.make_invite(), await fr.make_invite()
    async with fr._db() as s:
        assert [(await store.invite(s, i["id"]))["shard"] for i in (first, second)] == [0, 1]
    # The second file's request arrives first: its friend is on shard 1, though shard 0 still has room.
    b = fid.create(dbhouse.tmp / "b" / "house-keys.json")
    await fr.on_request(_request_event(second["id"], b))
    req = (await fr.list_requests())[0]
    async with fr._db() as s:
        assert (await store.request(s, req["id"]))["shard"] == 1   # the request keeps the file's place
    await fr.accept(req["id"], local_name="Patels")
    async with fr._db() as s:
        assert (await store.friend_by_house(s, b.house_key)).shard == 1
    # Shard 0 is held by the first file, shard 1 by the friend: a third file needs a new shard.
    third = await fr.make_invite()
    async with fr._db() as s:
        assert (await store.invite(s, third["id"]))["shard"] == 2
    assert await fr.cancel_invite(first["id"])
    fourth = await fr.make_invite()
    async with fr._db() as s:
        assert (await store.invite(s, fourth["id"]))["shard"] == 0  # the cancelled file's place is free again
    # An expired file frees its place the same way (Core, retest 3 item 8).
    async with fr._db() as s:
        await s.execute(text("UPDATE friend_houses_invites SET expires_at = now() - interval '1 minute' "
                             "WHERE id = :i"), {"i": third["id"]})
    fifth = await fr.make_invite()
    async with fr._db() as s:
        assert (await store.invite(s, fifth["id"]))["shard"] == 2  # the expired file's place is free again


def _asker_onion(asker: fid.HouseKeys) -> bytes:
    import hashlib

    return hashlib.sha256(b"test asker onion" + asker.house_key).digest()


def test_asker_onions_never_clash_with_each_other_or_this_house() -> None:
    """The helper's onions: distinct per house, never one of this house's."""
    keys = [fid.HouseKeys(bytes([i]) * 32, bytes([i + 1]) * 32, None, None) for i in range(1, 200)]
    onions = {_asker_onion(k) for k in keys}
    assert len(onions) == len(keys) and not onions & ({PAIRING} | set(ONIONS.values()))


def _request_event(invite_id: str, asker: fid.HouseKeys, code: str = "123456") -> dict:
    # Each asking house has an onion of its own, from its whole house key (CI
    # on 874178eda: bytes([5 + key[0] % 100]) * 32 gave two random askers the
    # same onion, or this house's own pairing onion, about once in 50 runs,
    # and the accept was refused as an address clash).
    onion = _asker_onion(asker)
    return {"event": "request", "invite": invite_id,
            "statement": asker.address_statement(onion, int(time.time())).to_bytes().hex(),
            "reach_private": (b"\x09" * 32).hex(), "name": "The Patels", "code": code}


@requires_db
async def test_an_accept_tells_the_new_friend_the_address_of_its_own_shard(dbhouse, dials) -> None:
    f1, f2 = await fr.make_invite(), await fr.make_invite()          # shards 0 and 1
    b1 = fid.create(dbhouse.tmp / "b1" / "house-keys.json")
    b2 = fid.create(dbhouse.tmp / "b2" / "house-keys.json")
    await fr.on_request(_request_event(f2["id"], b2))
    await fr.on_request(_request_event(f1["id"], b1))
    for req in await fr.list_requests():
        await fr.accept(req["id"], local_name="Patels" if req["fingerprint"] == fid.fingerprint(b1.house_key) else "Joneses")
    await fr.deliver_pending()      # the ACCEPT to each, called with this house's hello
    assert _mine_on(dials, b1) == {ONIONS[0]} and _mine_on(dials, b2) == {ONIONS[1]}


@requires_db
async def test_a_request_this_house_sends_holds_a_shard_and_says_that_shards_address(dbhouse, monkeypatch) -> None:
    now_day = int(time.time() // 86400) + 7
    a1, a2 = (fid.create(dbhouse.tmp / n / "house-keys.json") for n in ("a1", "a2"))
    texts = [ff.make(a, pairing_onion=PAIRING, invite_id=bytes([i]) * 16, expires_day=now_day, name="The Smiths").to_text()
             for i, a in ((3, a1), (4, a2))]
    for t in texts:
        await fr.send_request(t, local_name="Smiths")
    async with fr._db() as s:
        rows = await store.requests(s, direction="out")
    assert [r["shard"] for r in rows] == [0, 1]       # the first holds shard 0, so the second goes to 1
    said: list[bytes] = []

    async def open_stream(socks, *, onion, timeout=0, own_cut=False):
        return None, SimpleNamespace(close=lambda: None)

    async def ask(r, w, *, file, keys, statement, reach_private, name):
        said.append(statement.onion_key)
        return "123456"

    monkeypatch.setattr(fc, "open_stream", open_stream)
    monkeypatch.setattr(fp, "ask", ask)
    await fr.deliver_pending()
    assert said == [ONIONS[0], ONIONS[1]]             # each request carries the address its key sits on
    # House 2 accepts: the friend is on the request's shard, as its key and statement said.
    event = {"event": "accepted", "statement": a2.address_statement(bytes([6]) * 32, int(time.time())).to_bytes().hex(),
             "reach_private": (b"\x08" * 32).hex()}
    assert await fr.on_accepted(event)
    async with fr._db() as s:
        friend = await store.friend_by_house(s, a2.house_key)
    assert friend.shard == 1
    async with fr._db() as s:
        peers = await svc._inputs()
    assert {p.id: p.shard for p in peers[0] if p.pending} == {r["id"]: 0 for r in rows[:1]}  # a1's request stays on 0


# ─── every way this house calls a friend sends that friend's own shard ────


@requires_db
async def test_there_is_no_peerless_hello_left(dbhouse) -> None:
    assert not hasattr(svc, "my_hello") and not hasattr(svc, "my_hello_pq")
    assert (await svc.hello_for({"shard": 1})).statement.onion_key == ONIONS[1]
    assert (await svc.hello_for(SimpleNamespace(shard=2))).statement.onion_key == ONIONS[2]
    assert await svc.hello_for({"shard": 7}) is None             # a shard that isn't running: no hello
    assert await svc.hello_for("nobody") is None                  # not a friend: no hello
    with pytest.raises(TypeError):
        await svc.hello_for({"id": "x"})                          # a row that doesn't say its shard
    with pytest.raises(TypeError):
        await svc.hello_for(object())


@requires_db
async def test_the_dfh2_hello_is_the_same_shards_as_the_classical_one(dbhouse, monkeypatch) -> None:
    monkeypatch.setattr(svc, "pq_ready", lambda: True)
    for shard, onion in ONIONS.items():
        h1 = await svc.hello_for({"shard": shard})
        h2 = await svc.hello_pq_for({"shard": shard})
        assert h1.statement.onion_key == h2.statement.onion_key == onion
        assert (await fc._hybrid_hello(h1)) is h2                 # connect.dial picks it from the classical one
    monkeypatch.setattr(svc, "pq_ready", lambda: False)
    assert await svc.hello_pq_for({"shard": 1}) is None and await fc._hybrid_hello(
        await svc.hello_for({"shard": 1})) is None


@requires_db
async def test_presence_checks_send_each_friend_its_own_shard(dbhouse, dials) -> None:
    f1, f2 = await _add_friends(dbhouse, dbhouse.tmp)
    assert await presence.check_all() == 0
    assert _mine_on(dials, f1) == {ONIONS[0]} and _mine_on(dials, f2) == {ONIONS[1]}
    dials.clear()
    presence._CHECKED_ONE.clear()
    await presence.check_one("f1")
    await presence.check_one("f2")
    assert _mine_on(dials, f1) == {ONIONS[0]} and _mine_on(dials, f2) == {ONIONS[1]}
    presence._CHECKED_ONE.clear()


@requires_db
async def test_im_back_sends_each_friend_its_own_shard(dbhouse, dials) -> None:
    f1, f2 = await _add_friends(dbhouse, dbhouse.tmp)
    await messages.say_im_back()
    assert _mine_on(dials, f1) == {ONIONS[0]} and _mine_on(dials, f2) == {ONIONS[1]}


@requires_db
async def test_flushing_messages_sends_each_friend_its_own_shard(dbhouse, dials) -> None:
    f1, f2 = await _add_friends(dbhouse, dbhouse.tmp)
    await messages.send("f1", "hello one")
    await messages.send("f2", "hello two")
    await messages._flush_once(f1.house_key)
    await messages._flush_once(f2.house_key)
    assert _mine_on(dials, f1) == {ONIONS[0]} and _mine_on(dials, f2) == {ONIONS[1]}
    assert len(dials) == 2


@requires_db
async def test_the_plugin_sender_dials_with_the_friends_own_shard(dbhouse, dials) -> None:
    f1, f2 = await _add_friends(dbhouse, dbhouse.tmp)
    for friend_id in ("f1", "f2"):
        async with pm._db() as s:
            friend = await pm.friend_row(s, friend_id=friend_id)
        assert friend["shard"] == int(friend_id[1]) - 1
        with pytest.raises(fc.Unreachable):
            await plugin_sender._dial_tor(friend)
    assert _mine_on(dials, f1) == {ONIONS[0]} and _mine_on(dials, f2) == {ONIONS[1]}


@requires_db
async def test_fast_transfer_signalling_uses_the_friends_own_shard(dbhouse, dials) -> None:
    f1, f2 = await _add_friends(dbhouse, dbhouse.tmp)
    for friend_id in ("f1", "f2"):
        info = await ds.friend(friend_id=friend_id)
        assert info.shard == int(friend_id[1]) - 1
        with pytest.raises(fc.Unreachable):
            await ds._Signal(info).open()
    assert _mine_on(dials, f1) == {ONIONS[0]} and _mine_on(dials, f2) == {ONIONS[1]}


@requires_db
async def test_the_removal_notice_and_the_key_for_a_removed_house_keep_the_friends_shard(dbhouse, dials) -> None:
    from domovoi.friend_houses import plugin_wire

    f1, f2 = await _add_friends(dbhouse, dbhouse.tmp)
    async with fr._db() as s:
        await s.execute(text("UPDATE friend_houses_friends SET peer_proto = 2, peer_caps = :c, "
                             "peer_caps_at = now()"), {"c": [plugin_wire.FEATURE_UNFRIEND]})
    assert await goodbye.queue("f1") is True and await goodbye.queue("f2") is True
    rows = {bytes(r["house_key"]): r for r in await goodbye._pending()}
    assert {r["shard"] for r in rows.values()} == {0, 1} and rows[f2.house_key]["shard"] == 1
    for row in rows.values():
        with pytest.raises(fc.Unreachable):
            await goodbye._open(row)                 # called with the shard the friend was on
    assert _mine_on(dials, f1) == {ONIONS[0]} and _mine_on(dials, f2) == {ONIONS[1]}
    # The friend rows go, and tor's key for each removed house stays on ITS shard until the notice is out.
    for friend_id in ("f1", "f2"):
        assert await fr.drop_friend(friend_id)
    peers, _ = await svc._inputs()
    assert {p.shard for p in peers if p.id.startswith("bye")} == {0, 1}
    assert all(p.outbound_only for p in peers if p.id.startswith("bye"))


@requires_db
async def test_the_inputs_say_which_shard_each_key_belongs_on(dbhouse) -> None:
    await _add_friends(dbhouse, dbhouse.tmp, 3)
    peers, _ = await svc._inputs()
    assert {p.id: p.shard for p in peers} == {"f1": 0, "f2": 1, "f3": 2}


# ─── the service: onions, key folders, hellos, reload ─────────────────────


@pytest.fixture
def two_shards(house, monkeypatch):
    """The service fixture of test_friend_houses_service, with shard-aware
    inputs and one onion per hidden-service folder."""
    async def inputs():
        peers = [svc._Peer(f.id, f.reach_public, f.reach_private, f.onion_key, f.session_key, f.house_key,
                           False, shard=f.shard, moving_from=f.moving_from, move_ready=f.move_ready)
                 for f in house.friends]   # as service._inputs builds them
        return peers, dict(house.invites)

    onions = {"hs-main": bytes([0x10]) * 32, "hs-main-1": bytes([0x11]) * 32, "hs-main-2": bytes([0x12]) * 32,
              "hs-pairing": bytes([0x1F]) * 32}

    async def wait_for_onion(_folder, service="hs-main"):
        return onions[service]

    noted: list[tuple] = []

    async def note(onions_, *, moved=None):
        noted.append((dict(onions_), moved))
        return []

    monkeypatch.setattr(svc, "_inputs", inputs)
    monkeypatch.setattr(svc, "_wait_for_onion", wait_for_onion)
    monkeypatch.setattr(fr, "note_shard_onions", note)
    house.noted = noted
    house.onions = onions
    house.tor = house.root / "friend-houses" / "tor" / "data"
    return house


def _on(friend, shard: int):
    return dataclasses.replace(friend, shard=shard)


@linux_only
async def test_each_shard_is_an_onion_service_with_its_own_keys_and_hello(two_shards) -> None:
    house = two_shards
    house.enable()
    house.friends.extend([_on(_friend(1), 0), _on(_friend(2), 1)])
    await svc.reconcile()
    assert house.docker.calls == ["start"]
    torrc = (house.tor / "torrc").read_text()
    assert "HiddenServiceDir /var/lib/fh/hs-main\n" in torrc and "HiddenServiceDir /var/lib/fh/hs-main-1\n" in torrc
    assert "unix:/run/fh/listen/main-1.sock" in torrc
    # Each friend's key is in its own shard's folder only, before tor starts.
    assert {p.name for p in (house.tor / "hs-main" / "authorized_clients").iterdir()} == {"f1.auth"}
    assert {p.name for p in (house.tor / "hs-main-1" / "authorized_clients").iterdir()} == {"f2.auth"}
    assert svc.shard_onions() == {0: house.onions["hs-main"], 1: house.onions["hs-main-1"]}
    assert svc._LISTENER["want_shards"] == 2          # the listener gets a socket for each
    listener = house.root / "friend-houses" / "listener"
    for shard, name in ((0, "hs-main"), (1, "hs-main-1")):
        hello = fs.Hello.parse((listener / fl.hello_name(shard)).read_bytes())
        assert hello.statement.onion_key == house.onions[name]
        assert svc._STATE["hellos"][shard].statement.onion_key == house.onions[name]
    assert not (listener / fl.hello_name(2)).exists()
    assert house.noted == [({0: house.onions["hs-main"], 1: house.onions["hs-main-1"]}, None)]
    assert svc.own_onions() >= {house.onions["hs-main"], house.onions["hs-main-1"]}


@linux_only
async def test_a_change_on_shard_one_is_a_reload_and_leaves_shard_zeros_files_alone(two_shards) -> None:
    house = two_shards
    house.enable()
    house.friends.extend([_on(_friend(1), 0), _on(_friend(2), 1)])
    await svc.reconcile()
    folder = tc.TorFolder(house.root / "friend-houses" / "tor")
    before = folder.shard_digests()
    house.friends.append(_on(_friend(3), 1))             # a third friend, on shard 1
    await svc.reconcile()
    after = folder.shard_digests()
    # Tor's reload is one signal for the whole process (what a real Tor does with the
    # shards it doesn't need to change is for the real-Tor run to say); what core
    # can promise is that only shard 1's client folder changed.
    assert house.docker.calls == ["start", "reload"]
    assert after[0] == before[0] and after[1] != before[1]
    assert folder.authorized(1) == {"f2", "f3"} and folder.authorized(0) == {"f1"}
    house.friends.remove(next(f for f in house.friends if f.id == "f3"))
    await svc.reconcile()
    assert house.docker.calls == ["start", "reload", "reload"] and folder.authorized(1) == {"f2"}


@linux_only
async def test_an_undone_move_takes_the_target_out_of_the_torrc_before_its_last_key_goes(two_shards) -> None:
    """R8-SHARDMOVE-2: the move's target shard held only the mover; undone, the
    friend is back on shard 0 and the emptied target is never named over an
    empty client folder (the torrc without it is written first)."""
    house = two_shards
    house.enable()
    mover = dataclasses.replace(_friend(2), shard=1, moving_from=0)
    house.friends.extend([_on(_friend(1), 0), mover])
    await svc.reconcile()
    folder = tc.TorFolder(house.root / "friend-houses" / "tor")
    assert folder.authorized(1) == {"f2"} and folder.authorized(0) == {"f1", "f2"}
    house.friends[:] = [_on(_friend(1), 0), dataclasses.replace(mover, shard=0, moving_from=None)]
    # The ORDER, not only the end state (Security's note): the torrc that no
    # longer names shard 1 is written before shard 1's last key goes.
    order: list[str] = []
    real_write, real_deauth = tc.TorFolder.write_torrc, tc.TorFolder.deauthorize

    def write_torrc(self, w):
        order.append("torrc names 1" if 1 in tuple(w.shards) else "torrc without 1")
        return real_write(self, w)

    def deauthorize(self, friend_id, shard):
        order.append(f"key {friend_id} off {shard}")
        return real_deauth(self, friend_id, shard)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(tc.TorFolder, "write_torrc", write_torrc)
        mp.setattr(tc.TorFolder, "deauthorize", deauthorize)
        await svc.reconcile()
    assert "key f2 off 1" in order and "torrc without 1" in order
    assert order.index("torrc without 1") < order.index("key f2 off 1"), order
    assert "hs-main-1" not in (house.tor / "torrc").read_text()
    assert folder.authorized(1) == set() and folder.authorized(0) == {"f1", "f2"}
    assert svc.shard_onions() == {0: house.onions["hs-main"]}


@linux_only
async def test_an_empty_shard_is_not_served_open_but_keeps_its_folder_and_key(two_shards) -> None:
    house = two_shards
    house.enable()
    house.friends.extend([_on(_friend(1), 0), _on(_friend(2), 1)])
    await svc.reconcile()
    (house.tor / "hs-main-1" / "hs_ed25519_secret_key").write_text("the shard's key")
    (house.tor / "hs-main-1" / "hostname").write_text("old.onion")
    house.friends.remove(next(f for f in house.friends if f.id == "f2"))   # shard 1 loses its last friend
    await svc.reconcile()
    assert house.docker.calls == ["start", "reload"]    # a shard going is a reload (retest 4): it can't be left open
    assert "hs-main-1" not in (house.tor / "torrc").read_text()            # never named with no clients (open)
    assert (house.tor / "hs-main-1" / "hs_ed25519_secret_key").read_text() == "the shard's key"  # kept, to reuse
    assert not any((house.tor / "hs-main-1" / "authorized_clients").iterdir())
    assert svc.shard_onions() == {0: house.onions["hs-main"]}
    # A friend arriving on it later gets the same address back.
    house.friends.append(_on(_friend(4), 1))
    await svc.reconcile()
    assert house.docker.calls == ["start", "reload", "reload"]    # one coming too: its keys first
    assert "serve" in house.docker.reloaded[-1]
    assert "hs-main-1" in (house.tor / "torrc").read_text()
    assert (house.tor / "hs-main-1" / "hs_ed25519_secret_key").read_text() == "the shard's key"


@linux_only
async def test_a_friend_on_a_new_shard_reloads_the_serving_and_the_client_tor(two_shards) -> None:
    """Retest 5 (d60c79a04): a friend landing on a new shard brings an onion
    to the serving Tor and that friend's key to the client Tor, which must be
    reloaded too or it never reads the key ("Fail to decrypt descriptor ...
    client authorization"). AWAY-RESTART-STALL: the new shard comes by
    reload, with its keys first, so both go in one reload and no other
    onion loses its intro points."""
    house = two_shards
    house.enable()
    house.friends.append(_on(_friend(1), 0))
    await svc.reconcile()
    new = dataclasses.replace(_on(_friend(2), 1), onion_key=bytes([92]) * 32)  # its own onion
    house.friends.append(new)
    await svc.reconcile()
    assert house.docker.calls == ["start", "reload"]
    assert house.docker.restarted == []
    assert set(house.docker.reloaded[-1]) == {"serve", "client"}  # the new shard, and the friend's key
    assert "HiddenServiceDir /var/lib/fh/hs-main-1\n" in (house.tor / "torrc").read_text()
    assert (house.tor / "clientauth" / "f2.auth_private").exists()


@linux_only
async def test_a_first_friend_arriving_on_shard_zero_after_it_emptied_is_served_again(two_shards) -> None:
    house = two_shards
    house.enable()
    house.friends.append(_on(_friend(2), 1))     # only shard 1 has a friend
    await svc.reconcile()
    torrc = (house.tor / "torrc").read_text()
    assert "HiddenServiceDir /var/lib/fh/hs-main-1\n" in torrc and "HiddenServiceDir /var/lib/fh/hs-main\n" not in torrc
    assert svc._LISTENER["want_shards"] == 2 and svc.shard_onions() == {1: house.onions["hs-main-1"]}
    house.friends.append(_on(_friend(1), 0))
    await svc.reconcile()
    assert house.docker.calls == ["start", "reload"]             # shard 0 comes by reload, keys first
    assert "HiddenServiceDir /var/lib/fh/hs-main\n" in (house.tor / "torrc").read_text()


@linux_only
async def test_a_block_gives_only_the_blocked_friends_shard_a_new_address(two_shards) -> None:
    house = two_shards
    house.enable()
    house.friends.extend([_on(_friend(1), 0), _on(_friend(2), 1), _on(_friend(5), 1)])
    await svc.reconcile()
    for name in ("hs-main", "hs-main-1"):
        (house.tor / name / "hostname").write_text("old")
        (house.tor / name / "hs_ed25519_secret_key").write_text("old key")
    house.friends.remove(next(f for f in house.friends if f.id == "f5"))   # the blocked friend was on shard 1
    house.spawned.clear()
    await svc.move_to_new_address(1)
    assert house.docker.calls == ["start", "restart"]
    assert not (house.tor / "hs-main-1" / "hs_ed25519_secret_key").exists()   # shard 1: a new address
    assert (house.tor / "hs-main" / "hs_ed25519_secret_key").read_text() == "old key"   # shard 0 keeps its own
    assert house.noted[-1][1] == 1                  # told "moved on purpose": not a lost key
    assert house.spawned == ["friend-houses-im-back"]


@linux_only
async def test_no_new_address_for_a_shard_that_isnt_running(two_shards) -> None:
    house = two_shards
    house.enable()
    house.friends.append(_on(_friend(1), 0))
    await svc.reconcile()
    assert await svc.move_to_new_address(3) is False and house.docker.calls == ["start"]


# ─── a shard's key lost in a restore is said, and its friends told ────────


@requires_db
async def test_a_shard_that_comes_back_as_another_onion_is_reported_and_its_friends_told(dbhouse) -> None:
    await _add_friends(dbhouse, dbhouse.tmp, 2)
    a, b, c = bytes([1]) * 32, bytes([2]) * 32, bytes([3]) * 32
    assert await fr.note_shard_onions({0: a, 1: b}) == []          # first time: just remembered
    assert await fr.note_shard_onions({0: a, 1: b}) == []          # the same: nothing to say
    assert await fr.notice() is None
    assert await fr.note_shard_onions({0: a, 1: c}) == [1]         # shard 1's key file was lost
    notice = await fr.notice()
    assert notice["kind"] == "shard_key_lost" and "backup" in notice["text"]
    async with fr._db() as s:
        flags = {r[0]: r[1] for r in await s.execute(text("SELECT id, announce_needed FROM friend_houses_friends"))}
    assert flags == {"f1": False, "f2": True}                      # only the friends on that shard are told
    assert await fr.note_shard_onions({0: a, 1: c}) == []          # said once
    # A new address on purpose (a block) is no loss.
    await fr.dismiss_notice()
    assert await fr.note_shard_onions({0: a, 1: b}, moved=1) == []
    assert await fr.notice() is None


# ─── the whole-house backup carries every shard ───────────────────────────


def test_the_whole_house_backup_carries_every_hs_main_folder(tmp_path) -> None:
    from domovoi.house_backup import contents

    home = tmp_path / "home"
    data = home / "friend-houses" / "tor" / "data"
    for name in ("hs-main", "hs-main-1", "hs-main-2"):
        (data / name / "authorized_clients").mkdir(parents=True)
        (data / name / "hs_ed25519_secret_key").write_bytes(b"k" + name.encode())
        (data / name / "hostname").write_text("x.onion")
        (data / name / "authorized_clients" / "f1.auth").write_text("descriptor:x25519:AAAA")
    rels = {rel for _, rel, _ in contents.walk_files(home, skip_dirs=[], skip_rel=contents.home_skipped)}
    for name in ("hs-main", "hs-main-1", "hs-main-2"):
        base = f"friend-houses/tor/data/{name}"
        assert {f"{base}/hs_ed25519_secret_key", f"{base}/hostname", f"{base}/authorized_clients/f1.auth"} <= rels
    assert not any(contents.home_skipped(r) for r in rels)


# ─── the admin's shards detail: never in the household's friends list ─────


@requires_db
async def test_the_shards_view_lists_each_address_and_how_full_it_is(dbhouse, monkeypatch) -> None:
    await _add_friends(dbhouse, dbhouse.tmp, 3)
    monkeypatch.setitem(svc._STATE, "onions", {0: ONIONS[0], 1: ONIONS[1]})   # shard 2's isn't running
    view = await fr.shards_view()
    assert [(v["shard"], v["friends"], v["size"]) for v in view] == [(0, 1, 1), (1, 1, 1), (2, 1, 1)]
    assert view[0]["onion"] == fid.onion_address(ONIONS[0]) and re.fullmatch(r"[a-z2-7]{56}\.onion", view[1]["onion"])
    assert view[2]["onion"] is None
    friend = (await fr.list_friends())[0]
    assert "shard" not in friend and "onion" not in friend                       # the household's list has none of it


@requires_db
async def test_shard_zero_is_listed_even_before_any_friend(dbhouse, monkeypatch) -> None:
    monkeypatch.setitem(svc._STATE, "onions", {})
    assert await fr.shards_view() == [{"shard": 0, "onion": None, "friends": 0, "size": 1, "moving": 0}]


def _core_route(path: str, method: str = "GET"):
    from domovoi.main import app as core_app
    from domovoi.tests.route_walk import iter_route_contexts

    for rc in iter_route_contexts(core_app.routes):
        if getattr(rc, "path", None) == path and method in (getattr(rc, "methods", None) or set()):
            return {d.call for d in rc.dependant.dependencies if d.call is not None}
    raise AssertionError(f"{method} {path} is not a route")


def test_the_shards_route_is_admin_only_and_the_friends_list_is_the_households() -> None:
    shards = _core_route("/v1/admin/friend-houses/shards")
    assert admin_auth.require_admin_security_read in shards
    assert admin_auth.require_device_after_setup not in shards and admin_auth.require_device not in shards
    friends = _core_route("/v1/admin/friend-houses/friends")
    assert admin_auth.require_device_after_setup in friends          # the household reads this one...
    assert admin_auth.require_admin_security_read not in friends     # ...so it carries no shard detail


# ─── the page: closed by default, in the admin zone, nothing for others ───


def _page() -> str:
    return (REPO / "web" / "static" / "friend_houses.jsx").read_text(encoding="utf-8")


def test_the_page_shows_the_addresses_in_a_closed_section_at_the_bottom_of_the_admin_zone() -> None:
    src = _page()
    start = src.index("const FhShardsDetail")
    block = src[start:src.index("/* ---- the section", start)]
    assert "<details" in block and not re.search(r"<details[^>]*\sopen[\s=>]", block)   # closed until opened
    assert "Advanced: this house’s hidden addresses" in block
    assert "`Address ${i + 1} of ${list.length}: ${a.onion || 'not running now'} — ${a.friends} of ${a.size} friends`" in block
    assert "if (!list.length) return null;" in block                                      # nothing without the data
    # Fetched only while the admin zone is open (the admin sign-in), listed last inside it.
    assert "useApiObject(zone && enabled ? `${FH_API}/shards` : null, opts)" in src
    zone = src[src.index("<FhAdminZone open"):src.index("</FhAdminZone>")]
    assert zone.rstrip().endswith("<FhShardsDetail shards={shardsInfo.data}/>")
    assert zone.index("<FhBlockedCard") < zone.index("<FhShardsDetail")
    # The households' friends list never reads a shard.
    assert "f.shard" not in src and "friend.shard" not in src


def test_the_test_override_can_only_lower_the_shard_size() -> None:
    from domovoi.friend_houses import limits

    assert limits._shard_size(None) == 64
    assert limits._shard_size("1") == 1
    assert limits._shard_size(" 2 ") == 2
    for raw in ("0", "65", "500", "-1", "abc", ""):
        assert limits._shard_size(raw) == 64, raw


def test_the_address_size_stays_well_under_the_measured_tor_cliff() -> None:
    # Measured (Testing, 2026-12-12, tor 0.4.9.15): 368 authorized clients
    # fit on one onion; at 369 Tor refuses to publish and every friend loses
    # the house at once, with no error a friend can see. Raising the size of an
    # address past 350 needs a new measurement first. The household's total
    # has no such cliff: it is spread over more addresses.
    from domovoi.friend_houses import limits

    assert limits.SHARD_SIZE_DEFAULT <= 350
    assert limits.SHARD_SIZE <= 350
    # A house that has one address holds at most the tested number on it.
    assert limits.TESTED_MAX_FRIENDS <= 350


@linux_only
async def test_a_tor_start_or_restart_flushes_the_outbox_and_says_im_back(two_shards, monkeypatch) -> None:
    """Cycle 160, 9b: a send that failed while this house's own Tor was down
    goes as soon as Tor is back, not at the next 5-minute pass."""
    house = two_shards
    spawned: list[str] = []

    def spawn(coro, name, *a, **kw):
        spawned.append(name)
        coro.close()

    monkeypatch.setattr(svc, "spawn", spawn)
    house.enable()
    house.friends.append(_on(_friend(1), 0))
    await svc.reconcile()                                   # Tor starts: the house comes online
    assert house.docker.calls[-1] == "start"
    assert "friend-houses-im-back" in spawned             # say_im_back flushes the outbox itself
    spawned.clear()
    house.friends.append(_on(_friend(2), 1))                # a new shard: a reload now (keys first)
    await svc.reconcile()
    assert house.docker.calls[-1] == "reload"
    assert "friend-houses-flush-after-restart" not in spawned
    spawned.clear()
    await svc.move_to_new_address(1)                        # a block's new address: still a restart
    assert house.docker.calls[-1] == "restart"
    # Its own path says "I'm back", which flushes the outbox itself.
    assert {"friend-houses-flush-after-restart", "friend-houses-im-back"} & set(spawned)

