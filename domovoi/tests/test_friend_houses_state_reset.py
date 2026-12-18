"""The test-side reset of Friend Houses' process-wide state
(domovoi/tests/fh_state_reset.py, conftest's _reset_friend_houses_state).

Fails closed: a new module-level object the reset doesn't cover fails here
until it is a container, a lock, one of STATEFUL_OBJECTS (reset) or one of
ALLOWED (left as is, with its reason)."""

from __future__ import annotations

import asyncio

from domovoi.tests import fh_state_reset as r


def test_every_module_level_object_of_friend_houses_is_covered() -> None:
    unknown = sorted(k for mod in r.modules() for k, kind in r.classify(mod).items() if kind == "unknown")
    assert unknown == [], (
        f"not covered by the test-state reset: {unknown}. Add each to fh_state_reset.STATEFUL_OBJECTS "
        "(its attributes are put back after every test) or to ALLOWED with the reason it holds no state.")


def test_the_lists_name_only_what_exists() -> None:
    seen = {k for mod in r.modules() for k in r.classify(mod)}
    assert r.STATEFUL_OBJECTS <= seen and set(r.ALLOWED) <= seen
    assert all(reason.strip() for reason in r.ALLOWED.values())


def test_the_reset_puts_containers_locks_and_objects_back() -> None:
    from domovoi.friend_houses import back_lookup, direct_service, hybrid, plugin_wire, presence, service

    base = r.Baseline()
    lock = service._LOCK
    before_house = dict(hybrid._HOUSE)
    service._STATE["onion"] = b"\x05" * 32                      # what leaked on CI, and its like
    hybrid._HOUSE.update(key_problem="unknown", listener=False)
    presence.PENDING[b"k" * 32] = object()
    back_lookup._HOUSE_RESTARTS.append(1.0)
    plugin_wire.KNOWN._friends[b"k" * 32] = object()
    direct_service.RATES.live["f"] = b"a"
    service._RETRY = {"rebound": True}                          # rebound, not through monkeypatch

    async def hold() -> None:
        await service._LOCK.acquire()                          # left held

    asyncio.run(hold())
    base.restore()
    assert service._STATE.get("onion") != b"\x05" * 32
    assert hybrid._HOUSE == before_house
    assert b"k" * 32 not in presence.PENDING and 1.0 not in back_lookup._HOUSE_RESTARTS
    assert b"k" * 32 not in plugin_wire.KNOWN._friends and "f" not in direct_service.RATES.live
    assert service._RETRY != {"rebound": True}
    assert not service._LOCK.locked() and service._LOCK is not lock  # a fresh lock, not one left held


def test_state_one_test_leaves_is_gone_in_the_next_part_1() -> None:
    from domovoi.friend_houses import presence, service

    service._STATE["pairing"] = b"\x07" * 32
    presence.PENDING[b"z" * 32] = object()


def test_state_one_test_leaves_is_gone_in_the_next_part_2() -> None:
    from domovoi.friend_houses import presence, service

    assert service._STATE.get("pairing") != b"\x07" * 32 and b"z" * 32 not in presence.PENDING
