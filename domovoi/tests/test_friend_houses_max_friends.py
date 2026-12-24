"""Friend Houses: the household's limit of friends (owner, 2026-12-24).

The default is 42. An admin may choose more, with a warning above one hidden
address and a second, separate one above what has been tested. There is no
policy ceiling; what holds for any total is the size of one address.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from domovoi.friend_houses import friending as fr
from domovoi.friend_houses import limits, listener_runtime, presence, store
from domovoi.friend_houses import tor_config as tc
from domovoi.tests.conftest import requires_db
from domovoi.tests.friend_houses_testkit import no_tasks_left_behind  # noqa: F401  (autouse)
from domovoi.tests.test_friend_houses_close import _add, _count, _file_from, house  # noqa: F401

REPO_ROOT = Path(__file__).resolve().parents[2]
MIGRATION = REPO_ROOT / "domovoi" / "db" / "migrations" / "V128__friend_houses_max_friends.sql"


def test_the_default_the_bounds_and_the_words() -> None:
    assert (limits.DEFAULT_MAX_FRIENDS, limits.TESTED_MAX_FRIENDS, limits.SHARD_SIZE_DEFAULT) == (42, 150, 64)
    assert limits.HARD_MAX_FRIENDS == 999 * 64 == tc.SHARD_MAX * limits.SHARD_SIZE_DEFAULT
    assert limits.ADDRESSES_MAX == tc.SHARD_MAX + 1
    assert limits.friends_full_words(42) == (
        "This house has reached 42 friends, its limit. "
        "Remove a friend to add another, or change the limit in Settings.")
    assert "meant for friends and family" in limits.many_friends_words()
    words = limits.untested_words(1000)
    for part in ("1000 friends is beyond what Domovoi has been tested with (150)", "about 16 hidden addresses",
                 "may take much longer or fail", "unreachable for stretches", "keeps every address to 64 friends",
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
            await store.save_friend_max(s, stored)
        assert await _most() == want, stored


@requires_db
async def test_other_settings_writes_keep_the_limit_and_still_remove_their_own_keys(house) -> None:
    await _put(max_friends=50)
    async with presence._db() as s:
        stale = {"notice": {"kind": "x"}, "max_friends": 200}  # read before the admin chose 50
        await store.save_household_settings(s, stale)
    assert await _most() == 50
    await fr.dismiss_notice()
    async with presence._db() as s:
        assert "notice" not in await store.household_settings(s)
    assert await _most() == 50


# ─── the update (V128) ────────────────────────────────────────────────────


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
    assert "beyond what has been tested" in big["texts"] and "MANY" in big["first"]
    assert "1000 friends" in big["second"] and "about 16 hidden addresses" in big["second"]
    assert big["blocked"] and big["unblocked"]
    assert json.loads(big["body"]) == {"max_friends": 1000, "confirm_many_friends": True,
                                       "accept_untested_friends": True}
