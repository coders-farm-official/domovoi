"""Friend Houses 1.6.0 S2: plugins and friends that aren't close.

Only close friends are asked for their CAPS on a timer. A friend that isn't
close keeps ``has_plugin`` from its last word however old it is (``recent``
says how fresh), is dialled on demand when there is mail for it, gets the
mail only after its fresh CAPS, and a plugin can ask for it with
``refresh(house_id)``.
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone

import pytest

from domovoi.friend_houses import plugin_mail as pm
from domovoi.friend_houses import plugin_sender as ps
from domovoi.friend_houses.loopback import LoopbackPair
from domovoi.sdk import friend_houses as sdk
from domovoi.tests.conftest import requires_db
from domovoi.tests.fh_plugin_mail_kit import (  # noqa: F401  (fixtures)
    EPOCH_F,
    add_friend,
    fake_docker,
    house,
    inbound,
    q,
)
from domovoi.tests.friend_houses_testkit import no_tasks_left_behind  # noqa: F401  (autouse)

HOUR = 3600


def _row(*, close: bool, age_h: float, caps=("games",), epoch=EPOCH_F, **extra) -> dict:
    at = datetime.fromtimestamp(time.time() - age_h * HOUR, tz=timezone.utc)
    row = {"close": close, "peer_proto": 2, "peer_caps": list(caps), "peer_caps_at": at,
           "peer_caps_epoch": epoch, "peer_epoch": epoch, "apps_on": True, "caps_needed": False,
           "caps_sent_at": None, "probe_at": None}
    row.update(extra)
    return row


# ─── has_plugin and recent ───────────────────────────────────────────────


def test_a_friend_that_isnt_close_keeps_has_plugin_however_old_its_word() -> None:
    old = _row(close=False, age_h=100)
    assert pm.has_plugin(old, "games") and not pm.caps_recent(old)
    assert not pm.has_plugin(old, "chess")
    assert pm.caps_recent(_row(close=False, age_h=1))


def test_a_close_friend_with_an_old_word_has_no_plugin_as_before() -> None:
    old = _row(close=True, age_h=7)
    assert not pm.has_plugin(old, "games") and not pm.caps_recent(old)
    assert pm.has_plugin(_row(close=True, age_h=5), "games")


def test_a_non_close_friends_old_word_still_needs_its_epoch_and_a_plugin_house() -> None:
    assert not pm.has_plugin(_row(close=False, age_h=50, peer_epoch=b"\x09" * 8), "games")
    assert not pm.has_plugin(_row(close=False, age_h=50, peer_proto=1), "games")
    assert not pm.has_plugin(_row(close=False, age_h=50, peer_caps_at=None), "games")


# ─── the timed refresh is for close friends only ─────────────────────────


def test_caps_due_on_a_timer_only_for_close_friends() -> None:
    s = ps._Sender("fa")
    old = datetime.fromtimestamp(time.time() - 4 * HOUR, tz=timezone.utc)
    assert s._caps_due(_row(close=True, age_h=1, caps_sent_at=old), ("games",))
    assert not s._caps_due(_row(close=False, age_h=1, caps_sent_at=old), ("games",))
    # A change, or a due-again flag, goes to anyone.
    assert s._caps_due(_row(close=False, age_h=1, caps_sent_at=old, caps_needed=True), ("games",))


def test_mail_waiting_on_a_stale_word_makes_a_non_close_friend_due() -> None:
    s = ps._Sender("fa")
    long_ago = datetime.fromtimestamp(time.time() - HOUR, tz=timezone.utc)
    just_now = datetime.fromtimestamp(time.time() - 60, tz=timezone.utc)
    stale = _row(close=False, age_h=30, caps_sent_at=long_ago)
    assert s._caps_due(stale, ("games",), True)
    assert not s._caps_due(stale, ("games",), False)
    # Asked within 10 minutes: not again until its house had time to answer.
    assert not s._caps_due(_row(close=False, age_h=30, caps_sent_at=just_now), ("games",), True)
    # A fresh word: nothing to ask for.
    assert not s._caps_due(_row(close=False, age_h=1, caps_sent_at=long_ago), ("games",), True)


def test_a_protocol_probe_is_for_close_friends_or_friends_with_mail() -> None:
    s = ps._Sender("fa")
    for proto in (None, 1):
        base = {"peer_proto": proto, "peer_caps_at": None, "peer_caps": []}
        assert s._caps_due(_row(close=True, age_h=0, **base), ("games",))
        assert not s._caps_due(_row(close=False, age_h=0, **base), ("games",))
        assert s._caps_due(_row(close=False, age_h=0, **base), ("games",), True)
        assert s._caps_due(_row(close=False, age_h=0, caps_needed=True, **base), ("games",))


@requires_db
async def test_caps_pass_picks_close_friends_for_the_timed_refresh_only(house, tmp_path, monkeypatch) -> None:
    await add_friend("fclose", tmp=tmp_path, caps=True)
    await add_friend("fother", tmp=tmp_path, caps=True)
    await q("UPDATE friend_houses_friends SET close = (id = 'fclose'), "
            "caps_sent_at = now() - interval '4 hours'")
    woken: list[str] = []
    monkeypatch.setattr(ps, "gate_open", lambda: True)
    monkeypatch.setattr(ps, "wake", woken.append)
    await ps.caps_pass()
    assert woken == ["fclose"]
    # Mail for the other one, or a change to tell it, picks it too.
    await pm.send("games", "fother", b'{"a":"1"}')
    woken.clear()
    await ps.caps_pass()
    assert sorted(woken) == ["fclose", "fother"]
    await q("DELETE FROM friend_houses_plugin_outbox")
    await q("UPDATE friend_houses_friends SET caps_needed = (id = 'fother')")
    woken.clear()
    await ps.caps_pass()
    assert sorted(woken) == ["fclose", "fother"]


# ─── sending to a friend that isn't close, with a stale word ─────────────


async def _sender_pair(tmp_path, monkeypatch):
    monkeypatch.setattr(ps, "gate_open", lambda: True)
    monkeypatch.setattr(ps, "wake", lambda friend_id: None)     # the test drives each round
    seen: list[dict] = []

    def core(event):
        seen.append(event)
        return "stored " + bytes.fromhex(event["envelope"])[66:82].hex()

    pair = LoopbackPair(tmp_path, apps=("games",), home="a", core=core)
    await pair.__aenter__()
    await pair.befriend()
    return pair, seen


@requires_db
async def test_mail_for_a_non_close_friend_with_a_stale_word_dials_then_goes_after_the_fresh_caps(
        house, tmp_path, monkeypatch) -> None:
    pair, seen = await _sender_pair(tmp_path, monkeypatch)
    dials: list[int] = []
    real = ps.DIAL

    async def counting(friend):
        dials.append(1)
        return await real(friend)

    monkeypatch.setattr(ps, "DIAL", counting)
    sender = ps._Sender("fa")
    try:
        await q("UPDATE friend_houses_friends SET close = FALSE, caps_sent_at = now() - interval '2 hours', "
                "peer_caps_at = now() - interval '9 hours'")
        await pm.send("games", "fa", b'{"move":"e4"}')
        assert (await sender.round()) is None
        # It dialled, said its CAPS, and held the mail: nothing went yet.
        assert len(dials) == 1 and seen == []
        assert [e["event"] for e in pair.events if e["event"] == "caps"]
        assert len(await q("SELECT 1 FROM friend_houses_plugin_outbox WHERE state = 'queued'")) == 1
        # Another round on the same connection still sends nothing and doesn't redial.
        await sender.round()
        assert len(dials) == 1 and seen == []
        # The friend's house answers with its own CAPS: the mail goes on the held connection.
        epoch = (await q("SELECT peer_epoch FROM friend_houses_friends"))[0][0]
        await pm.on_caps(pair.b.house_key, 2, ("games",), bytes(epoch))
        await sender.round()
        assert len(seen) == 1 and len(dials) == 1
        assert await q("SELECT 1 FROM friend_houses_plugin_outbox") == []
    finally:
        sender.drop()
        await asyncio.gather(*list(pm._TASKS), return_exceptions=True)
        await pair.__aexit__(None, None, None)


@requires_db
async def test_a_fresh_word_without_the_plugin_leaves_the_mail_waiting(house, tmp_path, monkeypatch) -> None:
    pair, seen = await _sender_pair(tmp_path, monkeypatch)
    sender = ps._Sender("fa")
    try:
        await q("UPDATE friend_houses_friends SET close = FALSE, caps_sent_at = now() - interval '2 hours', "
                "peer_caps_at = now() - interval '9 hours'")
        await pm.send("games", "fa", b'{"move":"e4"}')
        await sender.round()
        epoch = (await q("SELECT peer_epoch FROM friend_houses_friends"))[0][0]
        await pm.on_caps(pair.b.house_key, 2, (), bytes(epoch))
        await sender.round()
        # Not handed over (the existing lacks-the-plugin path: it waits out its ttl).
        assert seen == []
        assert len(await q("SELECT 1 FROM friend_houses_plugin_outbox WHERE state = 'queued'")) == 1
        assert not pm.has_plugin(await _friend(), "games")
    finally:
        sender.drop()
        await asyncio.gather(*list(pm._TASKS), return_exceptions=True)
        await pair.__aexit__(None, None, None)


async def _friend(friend_id: str = "fa") -> dict:
    from domovoi.db.session import session_scope

    async with session_scope() as s:
        return await pm.friend_row(s, friend_id=friend_id)


# ─── refresh(house_id) ───────────────────────────────────────────────────


@requires_db
async def test_refresh_marks_the_friend_wakes_its_sender_and_is_limited_to_one_in_ten_minutes(
        house, tmp_path, monkeypatch) -> None:
    friend = await add_friend(tmp=tmp_path)
    house_id = house.keys.plugin_house_id("games", friend.house_key)
    woken: list[str] = []
    monkeypatch.setattr(ps, "gate_open", lambda: True)
    monkeypatch.setattr(ps, "wake", woken.append)
    pm._REFRESHED.clear()
    assert await house.api.refresh(house_id) is True
    assert woken == ["fa"]
    assert (await q("SELECT caps_needed FROM friend_houses_friends"))[0][0] is True
    assert await house.api.refresh(house_id) is False          # within 10 minutes
    assert woken == ["fa"]
    pm._REFRESHED["fa"] -= pm.REFRESH_EVERY_SEC + 1
    assert await house.api.refresh(house_id) is True
    assert woken == ["fa", "fa"]
    pm._REFRESHED.clear()


@requires_db
async def test_refresh_is_false_for_an_unknown_friend_a_dark_house_or_a_plugin_that_is_off(
        house, tmp_path, monkeypatch) -> None:
    friend = await add_friend(tmp=tmp_path)
    house_id = house.keys.plugin_house_id("games", friend.house_key)
    monkeypatch.setattr(ps, "wake", lambda friend_id: None)
    pm._REFRESHED.clear()
    monkeypatch.setattr(ps, "gate_open", lambda: False)         # Friend Houses off or dark
    assert await house.api.refresh(house_id) is False
    monkeypatch.setattr(ps, "gate_open", lambda: True)
    assert await house.api.refresh("0" * 32) is False          # not a friend this plugin may mail
    house.states["games"] = "off"
    assert await house.api.refresh(house_id) is False
    house.states["games"] = "ready"
    assert (await q("SELECT caps_needed FROM friend_houses_friends"))[0][0] is False
    with pytest.raises(ValueError):
        await house.api.refresh("not an id")
    pm._REFRESHED.clear()


async def test_refresh_without_the_permission_is_false() -> None:
    api = sdk.FriendHousesAPI("nope", permitted=False, register=False)
    assert await api.refresh("0" * 32) is False


@requires_db
async def test_friends_carries_recent_and_a_close_friends_old_word_isnt_a_plugin(
        house, tmp_path, monkeypatch) -> None:
    await add_friend("fclose", tmp=tmp_path, caps=True)
    await add_friend("fother", tmp=tmp_path, caps=True)
    await add_friend("ffresh", tmp=tmp_path, caps=True)
    await q("UPDATE friend_houses_friends SET close = (id = 'fclose')")
    await q("UPDATE friend_houses_friends SET peer_caps_at = now() - interval '8 hours' "
            "WHERE id IN ('fclose', 'fother')")
    monkeypatch.setattr(ps, "gate_open", lambda: True)
    by_name = {f.name.text: f for f in await house.api.friends()}
    assert (by_name["House fclose"].has_plugin, by_name["House fclose"].recent) == (False, False)
    assert (by_name["House fother"].has_plugin, by_name["House fother"].recent) == (True, False)
    assert (by_name["House ffresh"].has_plugin, by_name["House ffresh"].recent) == (True, True)


def test_the_testkit_stub_knows_refresh_and_recent() -> None:
    from domovoi.sdk.testing import make_stub_sdk

    stub = make_stub_sdk("games")
    assert asyncio.run(stub.friend_houses.refresh("a" * 32)) is True
    assert stub.friend_houses.refreshed == ["a" * 32]
    assert sdk.FriendHouse("a" * 32, sdk.FriendText("x"), True, True).recent is False
    assert sdk.FriendHouse("a" * 32, sdk.FriendText("x"), True, True, True).recent is True


def test_the_sdk_is_1_28() -> None:
    from domovoi import sdk as top

    assert tuple(int(p) for p in top.API_VERSION.split(".")) >= (1, 28, 0)


# ─── inbound from a friend that isn't close ──────────────────────────────


@requires_db
async def test_mail_from_a_non_close_friend_with_an_old_view_is_accepted(house, tmp_path) -> None:
    friend = await add_friend(tmp=tmp_path, caps=True)
    await q("UPDATE friend_houses_friends SET close = FALSE, peer_caps_at = now() - interval '40 hours'")
    event, _env = inbound(friend, house.keys, {"card": "Q"})
    assert await pm.store_mail(event) == "stored"


def test_the_listeners_known_view_is_only_the_probes_not_the_mail_gate() -> None:
    """``Known.has_plugin`` (6 h) serves the probe and tests; inbound mail is gated
    by the allowed pair, never by how old a friend's word is."""
    import inspect

    src = inspect.getsource(pm.store_mail)
    assert "caps_at" not in src and "has_plugin" not in src and "STALE" not in src
