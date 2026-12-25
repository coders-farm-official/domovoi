"""Friend Houses: the household's limit of friends (owner, 2026-12-24).

The default is 42. An admin may choose more, with a warning above one hidden
address and a second, separate one above the old limit of 150. There is no
policy ceiling; what holds for any total is the size of one address.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from domovoi.friend_houses import friending as fr
from domovoi.friend_houses import identity as fid
from domovoi.friend_houses import limits, listener_runtime, presence, store
from domovoi.friend_houses import tor_config as tc
from domovoi.tests.conftest import requires_db
from domovoi.tests.friend_houses_testkit import no_tasks_left_behind  # noqa: F401  (autouse)
from domovoi.tests.test_friend_houses_close import _add, _count, _file_from, house  # noqa: F401

REPO_ROOT = Path(__file__).resolve().parents[2]
MIGRATION = REPO_ROOT / "domovoi" / "db" / "migrations" / "V129__friend_houses_max_friends.sql"


def test_the_default_the_bounds_and_the_words() -> None:
    assert (limits.DEFAULT_MAX_FRIENDS, limits.SECOND_WARNING_ABOVE, limits.SHARD_SIZE_DEFAULT) == (42, 150, 64)
    assert limits.HARD_MAX_FRIENDS == 999 * 64 == tc.SHARD_MAX * limits.SHARD_SIZE_DEFAULT
    assert limits.ADDRESSES_MAX == tc.SHARD_MAX + 1
    assert limits.friends_full_words(42) == (
        "This house has reached 42 friends, its limit. "
        "Remove a friend to add another, or an admin can raise the limit on the dashboard, "
        "under Settings → Household → Friend Houses.")
    for most in (8, 42, limits.HARD_MAX_FRIENDS - 1, limits.HARD_MAX_FRIENDS):
        said = limits.friends_full_words(most)
        assert len(said) < 300 and "\n" not in said, said
    assert "meant for friends and family" in limits.many_friends_words()
    words = limits.untested_words(1000)
    for part in ("1000 friends is more than the 150 Domovoi was built around", "has been run", "about 16 hidden addresses",
                 "may fail", "for minutes at a time", "run out of memory", "keeps every address to 64 friends",
                 "It's your hardware and your choice; Domovoi can't promise it works."):
        assert part in words, part
    assert "{" not in words


@pytest.mark.parametrize("total", [42, 150, 1000, 10_000])
async def test_however_large_the_total_no_address_gets_more_than_64(monkeypatch, total: int) -> None:
    counts: dict[int, int] = {}

    async def shard_counts(s, **_kw):
        return dict(counts)

    class Session:
        async def execute(self, *_a, **_kw):
            return None

    monkeypatch.setattr(store, "shard_counts", shard_counts)
    for _ in range(total):
        n = await store.assign_shard(Session())
        counts[n] = counts.get(n, 0) + 1
    assert sum(counts.values()) == total
    assert max(counts.values()) <= 64
    assert len(counts) == limits.addresses_for(total) == -(-total // 64)


async def test_past_the_last_address_the_code_can_name_it_refuses(monkeypatch) -> None:
    async def shard_counts(s, **_kw):
        return {n: 64 for n in range(limits.ADDRESSES_MAX)}

    class Session:
        async def execute(self, *_a, **_kw):
            return None

    monkeypatch.setattr(store, "shard_counts", shard_counts)
    with pytest.raises(fr.NoAddressLeft):
        await store.assign_shard(Session())


def test_only_an_enormous_house_gets_a_bigger_listener(tmp_path) -> None:
    def args(shards: int) -> list[str]:
        return listener_runtime.run_args(image_id="i", keys=tmp_path / "k", files=tmp_path, sockets=tmp_path,
                                         uid=1, gid=1, shards=shards)

    for shards in (1, 3, listener_runtime.MANY_SOCKETS):
        got = args(shards)
        assert got[got.index("--memory") + 1] == "192m" and "--ulimit" not in got
    big = args(listener_runtime.MANY_SOCKETS + 1)
    assert big[big.index("--memory") + 1] == "768m" and "nofile=4096:4096" in big


# ─── the setting ──────────────────────────────────────────────────────────


async def _most() -> int:
    async with presence._db() as s:
        return await store.friend_max(s)


async def _put(**body):
    from domovoi import main

    return await main.admin_friend_houses_settings(main._FhSettingsBody(**body))


async def _refused(status: int, **body) -> str:
    with pytest.raises(HTTPException) as e:
        await _put(**body)
    assert e.value.status_code == status, e.value.detail
    return e.value.detail


@requires_db
async def test_a_house_starts_at_42_and_stops_there(house) -> None:
    assert await _most() == 42
    await _add(41)
    await fr.make_invite()  # 42
    with pytest.raises(fr.FriendsFull) as e:
        await fr.make_invite()
    assert str(e.value) == limits.friends_full_words(42)
    view = await fr.max_friends_view()
    assert (view["max_friends"], view["min_friends"], view["many_friends_above"], view["untested_above"]) == (
        42, 42, 64, 150)
    assert (await fr.friend_limits())["friend_full_words"] == limits.friends_full_words(42)


@requires_db
async def test_up_to_64_needs_no_warning_and_other_settings_are_kept(house) -> None:
    await _put(house_name="The Alex house", invite_days=3)
    out = await _put(max_friends=64)
    assert out["max_friends"] == 64 and out["house_name"] == "The Alex house" and out["invite_days"] == 3
    await _put(house_name="The Sam house")
    assert await _most() == 64


@requires_db
async def test_above_64_needs_the_warning_accepted(house) -> None:
    detail = await _refused(409, max_friends=65, house_name="Not saved")
    assert detail == limits.many_friends_words()
    assert await _most() == 42 and await fr.house_name() != "Not saved"
    await _put(max_friends=65, confirm_many_friends=True)
    assert await _most() == 65
    await _put(max_friends=150, confirm_many_friends=True)
    assert await _most() == 150


@requires_db
async def test_above_the_tested_number_needs_a_second_yes(house) -> None:
    assert await _refused(409, max_friends=151) == limits.many_friends_words()
    assert await _refused(409, max_friends=151, confirm_many_friends=True) == limits.untested_words(151)
    assert await _refused(409, max_friends=151, accept_untested_friends=True) == limits.many_friends_words()
    assert await _most() == 42
    await _put(max_friends=1000, confirm_many_friends=True, accept_untested_friends=True)
    assert await _most() == 1000
    # Lowering, or saving the same number, asks nothing.
    await _put(max_friends=1000)
    await _put(max_friends=200)
    assert await _most() == 200


@requires_db
async def test_the_floor_is_what_the_house_has_and_never_under_the_close_friends(house) -> None:
    assert await _refused(400, max_friends=7) == "Choose 8 or more."
    await _put(max_friends=8)
    await _put(max_friends=42)
    await _add(20)
    assert "already has 20" in await _refused(400, max_friends=19)
    await _put(max_friends=20)
    assert await _most() == 20 and await _count() == 20  # nobody dropped
    with pytest.raises(fr.FriendsFull):
        await fr.send_request(_file_from(house.tmp, "z"), local_name="Z")
    assert await _refused(400, max_friends=limits.HARD_MAX_FRIENDS + 1) == limits.too_many_words()
    assert await _refused(400, max_friends=10**30) == limits.too_many_words()
    assert await _refused(400, max_friends=-5)


@requires_db
async def test_a_damaged_stored_value_falls_back_or_is_clamped(house) -> None:
    for stored, want in (("lots", 42), (True, 42), (None, 42), (1, 8), (10**9, limits.HARD_MAX_FRIENDS)):
        async with presence._db() as s:
            await store.patch_settings(s, {"max_friends": stored})
        assert await _most() == want, stored


# ─── two at once, against the real database ──────────────────────────────


async def _blocked() -> int:
    """How many connections to this database are waiting on a lock. A new
    session each time: a transaction sees one snapshot of the view."""
    async with presence._db() as s:
        return (await s.execute(text(
            "SELECT count(*) FROM pg_stat_activity "
            "WHERE datname = current_database() AND wait_event_type = 'Lock'"))).scalar()


async def _at_once(lock_sql: str, *calls) -> list:
    """Start every call while another transaction holds the row they all need,
    and let it go only once Postgres says every one is waiting on a lock: each
    has then read as much as it reads before locking, so a check or a read made
    before the lock is stale."""
    async with presence._db() as holder:
        assert (await holder.execute(text(lock_sql))).first() is not None
        tasks = [asyncio.create_task(c) for c in calls]
        for _ in range(200):
            if await _blocked() >= len(tasks):
                break
            assert not any(t.done() for t in tasks), [t.exception() for t in tasks if t.done()]
            await asyncio.sleep(0.1)
        else:
            raise AssertionError("not every call reached a lock")
    return await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 30)


_PLACES_LOCK = "SELECT 1 FROM friend_houses_state WHERE id = 1 FOR UPDATE"
_SETTINGS_LOCK = "SELECT 1 FROM household_settings WHERE key = 'friend_houses' FOR UPDATE"


def _one_in_one_full(got: list) -> None:
    refused = [g for g in got if isinstance(g, BaseException)]
    assert len(refused) == 1 and isinstance(refused[0], fr.FriendsFull), got


@requires_db
async def test_two_friend_files_at_one_below_the_limit_make_one(house) -> None:
    await _add(41)
    _one_in_one_full(await _at_once(_PLACES_LOCK, fr.make_invite(), fr.make_invite()))
    assert await _count() == 42


@requires_db
async def test_two_requests_sent_at_one_below_the_limit_send_one(house) -> None:
    await _add(41)
    _one_in_one_full(await _at_once(
        _PLACES_LOCK,
        fr.send_request(_file_from(house.tmp, "b"), local_name="B"),
        fr.send_request(_file_from(house.tmp, "c"), local_name="C")))
    assert await _count() == 42


@requires_db
async def test_two_accepts_at_one_below_the_limit_accept_one(house) -> None:
    await _add(41)
    for n in (1, 2):
        asker = fid.create(house.tmp / f"in{n}" / "house-keys.json")
        async with presence._db() as s:
            await store.insert_request(
                s, id=f"rin{n}", direction="in", state="waiting", house_key=asker.house_key,
                session_key=asker.session_key,
                statement=asker.address_statement(bytes([n]) * 32, int(time.time())).to_bytes(),
                their_name=f"In {n}", code="123456", invite_id=str(n) * 32, reach_private=bytes([n]) * 32, days=5)
    _one_in_one_full(await _at_once(_PLACES_LOCK, fr.accept("rin1", local_name="One"),
                                    fr.accept("rin2", local_name="Two")))
    assert await _count() == 42


@requires_db
async def test_settings_written_at_once_never_lose_each_other(house) -> None:
    made = await fr.make_invite()
    await _put(house_name="Before")

    async def notice() -> None:
        async with presence._db() as s:
            await fr._set_notice(s, {"kind": "x", "text": "t", "at": "now"})

    got = await _at_once(
        _SETTINGS_LOCK, fr.set_house_name("After"), fr.set_invite_days_default(3), fr.set_max_friends(50),
        fr.on_try_used({"invite": made["id"]}), fr._hold(["one"]), fr._hold(["two"]), notice())
    assert not [g for g in got if isinstance(g, BaseException)], got
    async with presence._db() as s:
        kept = await store.household_settings(s)
    assert (kept["house_name"], kept["invite_days"], kept["max_friends"]) == ("After", 3, 50)
    assert kept["invite_tries"] == {made["id"]: 1}
    assert sorted(kept["held_announcements"]) == ["one", "two"]
    assert [n["kind"] for n in kept["notices"]] == ["x"]
    await fr.dismiss_notice()
    async with presence._db() as s:
        after = await store.household_settings(s)
    assert "notices" not in after and after["max_friends"] == 50


@requires_db
@pytest.mark.parametrize("bad", [{"invite_days": 99}, {"house_name": "   "}, {"max_friends": 7}])
async def test_one_refused_value_saves_none_of_them(house, bad) -> None:
    await _put(house_name="Kept", invite_days=3)
    good = {"max_friends": 50, "house_name": "New", "invite_days": 5}
    await _refused(400, **{**good, **bad})
    assert (await _most(), await fr.house_name(), await fr.invite_days_default()) == (42, "Kept", 3)


@requires_db
async def test_a_request_declined_while_an_accept_waits_makes_no_friend(house) -> None:
    asker = fid.create(house.tmp / "in" / "house-keys.json")
    async with presence._db() as s:
        await store.insert_request(
            s, id="rin", direction="in", state="waiting", house_key=asker.house_key,
            session_key=asker.session_key,
            statement=asker.address_statement(bytes([1]) * 32, int(time.time())).to_bytes(),
            their_name="In", code="123456", invite_id="1" * 32, reach_private=bytes([1]) * 32, days=5)
    async with presence._db() as holder:
        await holder.execute(text(_PLACES_LOCK))
        task = asyncio.create_task(fr.accept("rin", local_name="In"))
        for _ in range(200):
            if await _blocked():
                break
            await asyncio.sleep(0.1)
        async with presence._db() as s:
            await store.delete_request(s, "rin")
    with pytest.raises(fr.FriendingError, match="isn't waiting"):
        await asyncio.wait_for(task, 30)
    assert await _count() == 0


# ─── the update (V129) ────────────────────────────────────────────────────


async def _migrate() -> None:
    sql = "\n".join(line for line in MIGRATION.read_text(encoding="utf-8").splitlines()
                    if not line.startswith("--"))
    statements = [p.strip() for p in sql.split(";") if p.strip()]
    assert len(statements) == 1
    async with presence._db() as s:
        await s.execute(text(statements[0]))


@requires_db
@pytest.mark.parametrize("have, want", [(0, 42), (42, 42), (43, 43), (100, 100), (150, 150), (170, 170)])
async def test_the_update_keeps_every_friend_and_covers_what_the_house_has(house, have, want) -> None:
    await _put(house_name="Kept")
    await _add(have)
    await _migrate()
    assert await _most() == want
    assert await _count() == have and await fr.house_name() == "Kept"
    async with presence._db() as s:
        moved = (await s.execute(text(
            "SELECT count(*) FROM friend_houses_friends WHERE shard <> 0 OR moving_from IS NOT NULL"))).scalar()
    assert moved == 0


@requires_db
async def test_the_update_counts_requests_and_open_files_and_keeps_a_chosen_number(house) -> None:
    await _add(41)
    await fr.send_request(_file_from(house.tmp, "b"), local_name="B")
    async with presence._db() as s:
        await store.insert_invite(s, invite_id="a" * 32, label=None, days=3, created_by="t")
    await _migrate()  # no settings row yet: one is made
    assert await _most() == 43
    await _put(max_friends=64)
    await _migrate()  # run again: the choice stays
    assert await _most() == 64


@requires_db
async def test_a_full_settings_row_takes_the_updates_in_version_order(house) -> None:
    """A row at its 32 KB cap, full of removal history, has no room for the
    limit until the history has left: run the other way round, the update
    fails on the row's CHECK and every later one with it."""
    ended = {f"{n:064x}": [f"{n:032x}"] for n in range(280)}
    ended["padding"] = ""  # not a house: the history move leaves it behind
    async with presence._db() as s:
        await store.patch_settings(s, {"house_name": "Kept", "fh_ended_friendships": ended})
    size = "SELECT octet_length(value::text) FROM household_settings WHERE key = 'friend_houses'"
    async with presence._db() as s:
        ended["padding"] = "x" * (32768 - (await s.execute(text(size))).scalar())
        await store.patch_settings(s, {"fh_ended_friendships": ended})
    await _add(60)
    async with presence._db() as s:
        assert (await s.execute(text(size))).scalar() == 32768
    files = sorted((*MIGRATION.parent.glob("V*__friend_houses_ended.sql"), MIGRATION),
                   key=lambda p: int(p.name[1:].split("__")[0]))
    for f in files:
        sql = "\n".join(line for line in f.read_text(encoding="utf-8").splitlines() if not line.startswith("--"))
        async with presence._db() as s:
            for statement in filter(str.strip, sql.split(";")):
                await s.execute(text(statement))
    assert await _most() == 60 and await _count() == 60
    async with presence._db() as s:
        assert await store.household_settings(s) == {"house_name": "Kept", "max_friends": 60}
        assert (await s.execute(text("SELECT count(*) FROM friend_houses_ended"))).scalar() == 280


# ─── the dashboard ────────────────────────────────────────────────────────

_LIMITS = {"max_friends": 42, "min_friends": 8, "friends_hard_max": 63936, "friends_hard_max_words": "too many",
           "many_friends_above": 64, "many_friends_words": "MANY", "untested_above": 150,
           "untested_words": ["{friends} friends", "about {addresses} hidden addresses"],
           "untested_ack_words": "I understand"}

_WRAP = """(() => { globalThis.__saved = [];
  return function Wrap() { return React.createElement(FhMaxFriends,
    { limits: %s, saving: false, save: (body) => globalThis.__saved.push(JSON.stringify(body)) }); }; })()"""

_SCRIPT = """
const input = (e) => e.type === 'input' && e.props.type === 'number';
const button = (label) => (e) => e.type === 'button' && h.text && (e.text === label
  || (Array.isArray(e.props.children) && e.props.children.includes(label)));
const out = {};
h.render();
for (const n of ['50', '100', '1000']) {
  await h.type(input, n);
  const step = { texts: h.text(), saved: h.global('__saved').length };
  await h.click(button('Save'));
  step.first = h.text();
  if (n === '100') await h.click(button('Allow'));
  if (n === '1000') {
    await h.click(button('Continue'));
    step.second = h.text();
    step.blocked = !!h.find(button('Allow anyway')).props.disabled;
    await h.type((e) => e.type === 'input' && e.props.type === 'checkbox', true);
    step.unblocked = !h.find(button('Allow anyway')).props.disabled;
    await h.click(button('Allow anyway'));
  }
  step.body = h.global('__saved').slice(-1)[0];
  out[n] = step;
}
return out;
"""


def test_the_page_shows_the_band_and_asks_once_or_twice() -> None:
    node = shutil.which("node")
    assert node, "node is required to drive the page"
    sc = {"files": ["web/static/components.jsx", "web/static/friend_houses.jsx"],
          "component": _WRAP % json.dumps(_LIMITS), "script": _SCRIPT}
    out = subprocess.run([node, str(Path(__file__).with_name("jsx_interact_harness.js")), str(REPO_ROOT),
                          json.dumps({"s": sc})], capture_output=True, text=True, encoding="utf-8",
                         timeout=120, check=True)
    got = json.loads(out.stdout)["s"]
    assert "__harness_error" not in got, got
    assert "one address" in got["50"]["texts"] and "MANY" not in got["50"]["first"]
    assert json.loads(got["50"]["body"]) == {"max_friends": 50}
    assert "several addresses" in got["100"]["texts"] and "MANY" in got["100"]["first"]
    assert json.loads(got["100"]["body"]) == {"max_friends": 100, "confirm_many_friends": True}
    big = got["1000"]
    assert "beyond the old limit" in big["texts"] and "MANY" in big["first"]
    assert "1000 friends" in big["second"] and "about 16 hidden addresses" in big["second"]
    assert big["blocked"] and big["unblocked"]
    assert json.loads(big["body"]) == {"max_friends": 1000, "confirm_many_friends": True,
                                       "accept_untested_friends": True}


_AGAIN = """(() => function Wrap() { return React.createElement(FhIncoming,
  { req: %s, fire: () => {}, onChanged: () => {}, full: false }); })()"""


@pytest.mark.parametrize("again", [True, False])
def test_the_page_says_when_a_listed_house_asks_again(again) -> None:
    node = shutil.which("node")
    assert node, "node is required to drive the page"
    req = {"id": "r1", "their_name": "The Smiths", "fingerprint": "abcd", "again": again}
    sc = {"files": ["web/static/components.jsx", "web/static/friend_houses.jsx"],
          "component": _AGAIN % json.dumps(req), "script": "h.render(); return h.text().join(' ');"}
    out = subprocess.run([node, str(Path(__file__).with_name("jsx_interact_harness.js")), str(REPO_ROOT),
                          json.dumps({"s": sc})], capture_output=True, text=True, encoding="utf-8",
                         timeout=120, check=True)
    got = json.loads(out.stdout)["s"]
    assert ("Accept to complete it" in got) is again, got


@pytest.mark.parametrize("again", [True, False])
def test_at_the_limit_only_a_house_already_listed_can_be_accepted(again) -> None:
    node = shutil.which("node")
    assert node, "node is required to drive the page"
    req = {"id": "r1", "their_name": "The Smiths", "fingerprint": "abcd", "again": again}
    script = """
const accept = (e) => e.type === 'button'
  && (e.text === 'Accept' || (Array.isArray(e.props.children) && e.props.children.includes('Accept')));
h.render();
return { disabled: !!h.find(accept).props.disabled };
"""
    sc = {"files": ["web/static/components.jsx", "web/static/friend_houses.jsx"],
          "component": (_AGAIN % json.dumps(req)).replace("full: false", "full: true"), "script": script}
    out = subprocess.run([node, str(Path(__file__).with_name("jsx_interact_harness.js")), str(REPO_ROOT),
                          json.dumps({"s": sc})], capture_output=True, text=True, encoding="utf-8",
                         timeout=120, check=True)
    got = json.loads(out.stdout)["s"]
    assert got == {"disabled": not again}, got


_CARD = """(() => function Wrap() { return React.createElement(FhFriend,
  { friend: %s, quiet: null, fire: () => {}, onChanged: () => {}, onMessage: () => {}, onShare: () => {},
    explainer: null, closeFull: false }); })()"""


@pytest.mark.parametrize("unconfirmed", [True, False])
def test_the_page_says_it_is_still_trying_to_reach_them(unconfirmed) -> None:
    node = shutil.which("node")
    assert node, "node is required to drive the page"
    friend = {"id": "f1", "name": "The Smiths", "house": "ab" * 32, "alert": "inbox", "verified": True,
              "unconfirmed": unconfirmed}
    sc = {"files": ["web/static/components.jsx", "web/static/friend_houses.jsx"],
          "component": _CARD % json.dumps(friend), "script": "h.render(); return h.text().join(' ');"}
    out = subprocess.run([node, str(Path(__file__).with_name("jsx_interact_harness.js")), str(REPO_ROOT),
                          json.dumps({"s": sc})], capture_output=True, text=True, encoding="utf-8",
                         timeout=120, check=True)
    got = json.loads(out.stdout)["s"]
    assert "__harness_error" not in got, got
    assert ("Still trying to reach them" in got) is unconfirmed, got
