"""Hybrid Friend Houses rules that live in the database (V103/V104):
pins, the statement rules (H2), the admin's allowance and its expiry, this
house's own ML-DSA key after a restore, the invites' versions, and away
chat's phone pins. Design note PQ-HYBRID 3, 5; the wire tests are in
test_pq_hybrid.py."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from domovoi.friend_houses import hybrid
from domovoi.friend_houses import identity as fid
from domovoi.friend_houses import presence as fpres
from domovoi.friend_houses import store
from domovoi.tests.conftest import requires_db
from domovoi.tests.friend_houses_testkit import no_tasks_left_behind  # noqa: F401  (autouse)

pytestmark = requires_db

ONION = bytes([5]) * 32


@pytest.fixture
async def house(tmp_path, monkeypatch, db_session):
    from domovoi.friend_houses import service

    us = fid.create(tmp_path / "us" / "house-keys.json")
    them = fid.create(tmp_path / "them" / "house-keys.json")
    monkeypatch.setattr(fid, "keys_path", lambda: tmp_path / "us" / "house-keys.json")
    monkeypatch.setattr(service, "listener_files_soon", lambda **_: None)
    monkeypatch.setattr(service, "schedule_reconcile", lambda: None)
    monkeypatch.setattr(fpres, "_service", lambda: SimpleNamespace(schedule_reconcile=lambda: None))
    async with hybrid._db() as s:
        await store.set_epoch(s, b"\x01" * 8, "marker")
        await store.insert_friend(
            s, id="fthem", house_key=them.house_key, session_key=them.session_key, onion_key=ONION,
            statement=them.address_statement(ONION, 100).to_bytes(), statement_at=100,
            reach_public=b"\x01" * 32, reach_private=b"\x02" * 32, local_name="The Smiths", code="123456",
            added_by="t")
    yield SimpleNamespace(us=us, them=them, tmp=tmp_path)
    hybrid._HOUSE.update(core=None, listener=None, key_problem=None)


async def _f(house_key: bytes) -> hybrid.FriendPQ:
    async with hybrid._db() as s:
        f = await hybrid.friend_pq(s, house_key)
    assert f is not None
    return f


async def _log(house_key: bytes) -> list[str]:
    return [e["event"] for e in await hybrid.log_for(house_key)]


async def test_a_friend_made_from_a_v2_statement_is_pinned_with_its_commitment(house) -> None:
    other = fid.create(house.tmp / "other.json")
    async with hybrid._db() as s:
        await store.insert_friend(
            s, id="fother", house_key=other.house_key, session_key=other.session_key, onion_key=bytes([6]) * 32,
            statement=other.address_statement_v2(bytes([6]) * 32, 100).to_bytes(), statement_at=100,
            reach_public=b"\x01" * 32, reach_private=None, local_name="O", code=None, added_by="t")
    f = await _f(other.house_key)
    assert f.pinned and f.pq_commit == other.pq_commit and f.statement_version == 2
    assert not (await _f(house.them.house_key)).pinned


async def test_statement_version_only_goes_up_and_the_commitment_is_sticky(house) -> None:
    them = house.them
    await fpres.saw(them.house_key, them.address_statement_v2(ONION, 200))
    f = await _f(them.house_key)
    assert f.statement_version == 2 and f.pq_commit == them.pq_commit and f.pinned and f.statement_at == 200
    # A v1 statement after the v2 one, with a LATER issue time: refused.
    await fpres.saw(them.house_key, them.address_statement(bytes([9]) * 32, 300))
    f = await _f(them.house_key)
    assert f.statement_at == 200 and f.statement_version == 2
    # A v2 with another commitment (a forger, or a lost key): refused, marked.
    forged = fid.HouseKeys(them.house_seed, them.session_private, None, b"\x77" * 32)
    await fpres.saw(them.house_key, forged.address_statement_v2(bytes([9]) * 32, 400))
    f = await _f(them.house_key)
    assert f.statement_at == 200 and f.pq_commit == them.pq_commit and f.pq_problem == "key_changed"
    # The same commitment, newer: taken.
    await fpres.saw(them.house_key, them.address_statement_v2(ONION, 500))
    assert (await _f(them.house_key)).statement_at == 500


async def test_a_v2_statement_with_the_issue_time_of_the_v1_one_held_still_pins(house) -> None:
    """R8M-HANDSHAKES-4: a house signs its v1 and v2 statements with one issue
    time, so the v2 one that comes second must pin the version and the
    commitment all the same (the address stays what it was)."""
    them = house.them
    await fpres.saw(them.house_key, them.address_statement_v2(ONION, 100))  # same time, same onion as the v1 held
    f = await _f(them.house_key)
    assert f.statement_version == 2 and f.pq_commit == them.pq_commit and f.pinned and f.statement_at == 100


async def test_an_older_statement_still_pins_nothing(house) -> None:
    them = house.them
    await fpres.saw(them.house_key, them.address_statement_v2(ONION, 50))
    f = await _f(them.house_key)
    assert f.statement_version == 1 and f.pq_commit is None and not f.pinned


async def test_a_same_time_statement_naming_another_onion_pins_but_never_moves_the_address(house) -> None:
    """The statement rule of presence.saw stays: another onion at the same
    time is the address only as the answer to this house's own call."""
    them = house.them
    other = bytes([9]) * 32
    await fpres.saw(them.house_key, them.address_statement_v2(other, 100))   # not the answer to a call
    async with hybrid._db() as s:
        row = (await s.execute(text("SELECT onion_key FROM friend_houses_friends WHERE id = 'fthem'"))).first()
    assert bytes(row[0]) == ONION
    assert (await _f(them.house_key)).statement_version == 2
    # The answer to a call on the old address: held (R8M-FRIEND-2, -6), and
    # taken once this house reaches the friend at the new one.
    await fpres.saw(them.house_key, them.address_statement_v2(other, 100), dialled=ONION)
    async with hybrid._db() as s:
        row = (await s.execute(text("SELECT onion_key FROM friend_houses_friends WHERE id = 'fthem'"))).first()
    assert bytes(row[0]) == ONION and fpres.pending_for(them.house_key).onion_key == other
    await fpres.saw(them.house_key, them.address_statement_v2(other, 100), dialled=other)
    async with hybrid._db() as s:
        row = (await s.execute(text("SELECT onion_key FROM friend_houses_friends WHERE id = 'fthem'"))).first()
    assert bytes(row[0]) == other


async def test_a_same_time_statement_with_another_commitment_is_still_refused(house) -> None:
    them = house.them
    await fpres.saw(them.house_key, them.address_statement_v2(ONION, 100))
    forged = fid.HouseKeys(them.house_seed, them.session_private, None, b"\x77" * 32)
    await fpres.saw(them.house_key, forged.address_statement_v2(ONION, 100))
    f = await _f(them.house_key)
    assert f.pq_commit == them.pq_commit and f.pq_problem == "key_changed"


async def test_a_different_commitment_is_refused_during_an_allowance_too(house) -> None:
    them = house.them
    await fpres.saw(them.house_key, them.address_statement_v2(ONION, 200))
    async with hybrid._db() as s:
        await s.execute(text("UPDATE friend_houses_friends SET pq_problem = 'went_back' WHERE id = 'fthem'"))
    await hybrid.allow_classical("fthem", by="admin")
    forged = fid.HouseKeys(them.house_seed, them.session_private, None, b"\x77" * 32)
    await fpres.saw(them.house_key, forged.address_statement_v2(ONION, 400))
    f = await _f(them.house_key)
    assert f.pq_commit == them.pq_commit and f.statement_at == 200


async def test_pinning_and_going_back(house) -> None:
    them = house.them
    await hybrid.went_back(them.house_key)  # not pinned: nothing to say
    assert (await _f(them.house_key)).pq_problem is None
    await hybrid.pin(them.house_key, "caps")
    assert (await _f(them.house_key)).pinned
    await hybrid.went_back(them.house_key)
    assert (await _f(them.house_key)).pq_problem == "went_back"
    await hybrid.pin(them.house_key, "dfh2")  # it updated
    assert (await _f(them.house_key)).pq_problem is None


async def test_the_allowance_lasts_seven_days_ends_on_dfh2_and_is_logged(house) -> None:
    them = house.them
    with pytest.raises(hybrid.AllowanceError):
        await hybrid.allow_classical("fthem", by="admin")  # not pinned: nothing to allow
    await hybrid.pin(them.house_key, "dfh2")
    got = await hybrid.allow_classical("fthem", by="admin")
    f = await _f(them.house_key)
    until = datetime.fromisoformat(got["until"])
    assert timedelta(days=6, hours=23) < until - datetime.now(timezone.utc) <= timedelta(days=7)
    assert f.classical_ok() and f.classical_by == "admin"
    plan = hybrid.plan_for(f, ready=True)
    assert plan.fallback and plan.friend.classical_ok
    await hybrid.pin(them.house_key, "dfh2")  # their next DFH2 ends it
    f = await _f(them.house_key)
    assert f.classical_until is None and f.pinned
    assert await _log(them.house_key) == ["ended_updated", "allowed"]


async def test_the_allowance_expires_by_itself(house) -> None:
    them = house.them
    await hybrid.pin(them.house_key, "dfh2")
    await hybrid.allow_classical("fthem", by="admin")
    async with hybrid._db() as s:
        await s.execute(text("UPDATE friend_houses_friends SET classical_until = now() - interval '1 second' "
                             "WHERE id = 'fthem'"))
    assert await hybrid.expire_allowances() == 1
    assert (await _f(them.house_key)).classical_until is None
    assert (await _log(them.house_key))[0] == "ended_expired"
    assert await hybrid.end_classical("fthem") is False


async def test_the_allowance_never_clears_the_pins_and_is_refused_for_a_changed_key(house) -> None:
    them = house.them
    await fpres.saw(them.house_key, them.address_statement_v2(ONION, 200))
    await hybrid.allow_classical("fthem", by="admin")
    await hybrid.end_classical("fthem", by="admin")
    f = await _f(them.house_key)
    assert f.pq_commit == them.pq_commit and f.statement_version == 2 and f.pinned
    async with hybrid._db() as s:
        await s.execute(text("UPDATE friend_houses_friends SET pq_problem = 'key_changed' WHERE id = 'fthem'"))
    with pytest.raises(hybrid.AllowanceError):
        await hybrid.allow_classical("fthem", by="admin")
    assert (await _log(them.house_key))[:2] == ["ended_admin", "allowed"]


async def test_a_fallback_is_remembered_and_a_new_statement_tries_dfh2_again(house, monkeypatch) -> None:
    from domovoi.friend_houses import service

    monkeypatch.setattr(service, "pq_ready", lambda: True)
    them = house.them
    await hybrid.spoke_dfh1(them.house_key)
    plan = await hybrid.dial_plan(them.house_key)
    assert not plan.hybrid_first and plan.gate
    await fpres.saw(them.house_key, them.address_statement(ONION, 300))
    assert (await hybrid.dial_plan(them.house_key)).hybrid_first


async def test_own_key_made_when_nobody_can_have_pinned_it(house) -> None:
    doc = json.loads((house.tmp / "us" / "house-keys.json").read_text())
    doc.pop("mldsa65_seed"), doc.pop("pq_commit")
    (house.tmp / "us" / "house-keys.json").write_text(json.dumps(doc))
    keys = await hybrid.ensure_own_key(fid.load())
    assert keys.mldsa_seed is not None and hybrid._HOUSE["key_problem"] is None
    async with hybrid._db() as s:
        row = (await s.execute(text("SELECT own_pq_commit FROM friend_houses_state"))).scalar_one()
    assert bytes(row) == keys.pq_commit


async def test_a_restore_without_the_key_warns_and_makes_none(house) -> None:
    keys = await hybrid.ensure_own_key(fid.load())  # remembered
    assert keys.pq_commit is not None
    path = house.tmp / "us" / "house-keys.json"
    doc = json.loads(path.read_text())
    doc.pop("mldsa65_seed"), doc.pop("pq_commit")
    path.write_text(json.dumps(doc))  # a key file from before 1.6.0
    after = await hybrid.ensure_own_key(fid.load())
    assert after.mldsa_seed is None and fid.load().mldsa_seed is None
    assert hybrid.house_state()["problem"] == "key_missing"
    assert not hybrid.house_ready()
    # The admin's "Make a new key".
    assert await hybrid.make_new_key()
    assert fid.load().mldsa_seed is not None and hybrid._HOUSE["key_problem"] is None


async def test_a_pinned_friend_without_a_remembered_key_also_warns(house) -> None:
    await hybrid.pin(house.them.house_key, "dfh2")
    path = house.tmp / "us" / "house-keys.json"
    doc = json.loads(path.read_text())
    doc.pop("mldsa65_seed"), doc.pop("pq_commit")
    path.write_text(json.dumps(doc))
    await hybrid.ensure_own_key(fid.load())
    assert hybrid._HOUSE["key_problem"] == "missing" and fid.load().mldsa_seed is None


async def test_invites_remember_their_friend_file_version(house) -> None:
    async with hybrid._db() as s:
        await store.insert_invite(s, invite_id="a" * 32, label=None, days=3, created_by="admin", version=3)
        await store.insert_invite(s, invite_id="b" * 32, label=None, days=3, created_by="admin")
        got = {i["id"]: i["version"] for i in await store.open_invites(s)}
        assert got == {"a" * 32: 3, "b" * 32: 2}
        assert (await store.invite(s, "a" * 32))["version"] == 3


async def test_away_phone_pins_follow_the_noise_key(house) -> None:
    from domovoi.away import store as away_store

    async with hybrid._db() as s:
        await s.execute(text("INSERT INTO devices (device_id, name) VALUES ('dev1', 'dev1') ON CONFLICT DO NOTHING"))
        await away_store.enroll(s, "dev1", "h", "A" * 52, b"\x01" * 32)
        assert await away_store.pin_phone(s, "dev1", b"\x02" * 32) is False  # another key: no
        assert await away_store.pin_phone(s, "dev1", b"\x01" * 32) is True
        assert await away_store.pin_phone(s, "dev1", b"\x01" * 32) is False  # already
        await away_store.enroll(s, "dev1", "h", "A" * 52, b"\x03" * 32)  # set up again at home
        pinned = (await s.execute(text("SELECT pq_since FROM away_phones WHERE device_id = 'dev1'"))).scalar_one()
    assert pinned is None


# ─── R8-PQ-5: "Make a new key" sets the old key aside, outside the backup ──


async def test_make_new_key_sets_the_old_key_aside_outside_the_backup(house, monkeypatch) -> None:
    import os
    import sys as _sys

    from domovoi.house_backup import contents

    keys = await hybrid.ensure_own_key(fid.load())
    old_seed, old_commit = keys.mldsa_seed, keys.pq_commit
    async with hybrid._db() as s:                          # friends saw another key: this one isn't it
        await s.execute(text("UPDATE friend_houses_state SET own_pq_commit = :c"), {"c": b"\x77" * 32})
    await hybrid.ensure_own_key(fid.load())
    assert hybrid._HOUSE["key_problem"] == "missing" and hybrid.house_state()["problem"] == "key_missing"
    assert await hybrid.make_new_key()
    assert fid.load().pq_commit != old_commit
    aside = list((house.tmp / "us" / hybrid.OLD_KEYS_DIR).iterdir())
    assert len(aside) == 1
    doc = json.loads(aside[0].read_text(encoding="utf-8"))
    assert doc["mldsa65_seed"] and doc["pq_commit"]
    import base64

    assert base64.b64decode(doc["mldsa65_seed"]) == old_seed     # the very key, kept
    if _sys.platform != "win32":
        assert (aside[0].stat().st_mode & 0o777) == 0o600 and (aside[0].parent.stat().st_mode & 0o777) == 0o700
    # The backup's walk of ~/.domovoi leaves it out, and keeps the key file.
    home = house.tmp / "home"
    (home / "friend-houses" / hybrid.OLD_KEYS_DIR).mkdir(parents=True)
    (home / "friend-houses" / "house-keys.json").write_text("{}")
    (home / "friend-houses" / hybrid.OLD_KEYS_DIR / aside[0].name).write_text("{}")
    rels = [rel for _p, rel, _n in contents.walk_files(home, skip_dirs=[], skip_rel=contents.home_skipped)]
    assert "friend-houses/house-keys.json" in rels
    assert not any(hybrid.OLD_KEYS_DIR in r for r in rels)
    assert os.path.exists(aside[0])


async def test_nothing_is_removed_when_the_old_key_cant_be_set_aside(house, monkeypatch) -> None:
    keys = await hybrid.ensure_own_key(fid.load())
    async with hybrid._db() as s:
        await s.execute(text("UPDATE friend_houses_state SET own_pq_commit = :c"), {"c": b"\x77" * 32})
    await hybrid.ensure_own_key(fid.load())

    def fail(path, doc):
        raise OSError("disk full")

    monkeypatch.setattr(hybrid, "set_aside", fail)
    with pytest.raises(OSError):
        await hybrid.make_new_key()
    assert fid.load().mldsa_seed == keys.mldsa_seed                # still in the key file



@pytest.mark.parametrize("problem", ["unknown", None])
async def test_make_new_key_refuses_unless_the_key_is_known_missing(house, problem) -> None:
    """Its own precondition, whoever calls it (Security on 6710bb2b2)."""
    keys = await hybrid.ensure_own_key(fid.load())
    hybrid._HOUSE["key_problem"] = problem
    assert await hybrid.make_new_key() is False
    assert fid.load().mldsa_seed == keys.mldsa_seed and not (house.tmp / "us" / hybrid.OLD_KEYS_DIR).exists()
