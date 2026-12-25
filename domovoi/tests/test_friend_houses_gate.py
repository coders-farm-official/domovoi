"""Friend Houses: removal, replace and block against list sync, album sync,
share actions and messages, at once and against the real database (the lock
order in store.py). No database error may reach a caller, or be swallowed."""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from types import SimpleNamespace

import pytest
from sqlalchemy import exc, text

from domovoi.db.session import session_scope
from domovoi.friend_houses import blocking
from domovoi.friend_houses import friending as fr
from domovoi.friend_houses import identity as fid
from domovoi.friend_houses import messages
from domovoi.friend_houses import shared_albums, shared_lists, shares, store
from domovoi.media_understanding import organize as org
from domovoi.tests.conftest import requires_db
from domovoi.tests.friend_houses_testkit import no_tasks_left_behind  # noqa: F401  (autouse)
from domovoi.tests.test_friend_houses_shared_lists import _bump, _list
from domovoi.tests.test_friend_shares import fh, house  # noqa: F401

pytestmark = requires_db


async def _setup(fh, monkeypatch) -> SimpleNamespace:
    async def reconcile(*_why):
        return None

    async def apply_soon():
        return None

    async with session_scope() as s:  # what outlives the fixture's tables
        await s.execute(text("TRUNCATE friend_houses_requests, friend_houses_invites, friend_houses_goodbyes, "
                             "friend_houses_ended, friend_houses_blocked"))
    fake = SimpleNamespace(reconcile=reconcile, apply_soon=apply_soon, move_to_new_address=reconcile,
                           tor_wanted=lambda: False, shard_onions=dict,
                           schedule_deliveries=lambda: None, spawn=lambda c, n: c.close(),
                           write_listener_files=reconcile)
    for module in (fr, blocking, shared_lists, messages):
        monkeypatch.setattr(module, "_service", lambda: fake)

    async def quiet(*_a, **_k):
        return None

    monkeypatch.setattr(fr, "_new_friend", quiet)
    monkeypatch.setattr(fr, "announce", quiet)
    monkeypatch.setattr(fr, "_require_on", lambda: fid.load())
    tag = secrets.token_hex(4)  # lists outlive a test
    lists = [await _list(f"List {tag} {n}", ["milk", "eggs"]) for n in range(2)]
    for list_id in lists:
        await shared_lists.share(list_id, "fthem")
    async with session_scope() as s:
        album = await org.create_album(s, org.Viewer(admin=True), "Trip", False)
        await org.add_items(s, album, [fh.ids["trip/b.jpg"]])
    await shares.share_album(fh.admin, album, "fthem")
    share = await shares.send_photos(fh.admin, "fthem", [fh.ids["trip/a.jpg"]])
    for list_id in lists:
        await _bump(list_id)
    async with session_scope() as s:
        await org.add_items(s, album, [fh.ids["trip/c.jpg"]])
    return SimpleNamespace(share=share["id"], lists=lists)


async def _replacing_request(fh) -> str:
    """They ask again on an open friend file, with another code."""
    async with session_scope() as s:
        await store.insert_invite(s, invite_id="e" * 32, label=None, days=3, created_by="t")
        await store.insert_request(
            s, id="ragain", direction="in", state="waiting", house_key=fh.them.house_key,
            session_key=fh.them.session_key,
            statement=fh.them.address_statement(bytes([5]) * 32, int(time.time())).to_bytes(),
            their_name="The Smiths", code="999999", invite_id="e" * 32, reach_private=b"\x09" * 32,
            days=5, shard=0)
    return "ragain"


@pytest.mark.parametrize("delay", [0.0, 0.01, 0.03])
@pytest.mark.parametrize("removal", ["unfriend", "replace", "block"])
async def test_no_deadlock_between_a_removal_and_the_writers(fh, monkeypatch, caplog, removal, delay) -> None:
    made = await _setup(fh, monkeypatch)
    request_id = await _replacing_request(fh) if removal == "replace" else None
    caplog.set_level(logging.INFO)

    async def remove():
        await asyncio.sleep(delay)
        if removal == "unfriend":
            assert await fr.unfriend("fthem")
        elif removal == "block":
            await blocking.block("fthem", new_address=False)
        else:
            await fr.accept(request_id, local_name="The Smiths")

    async def again(call, times: int = 4):
        for _ in range(times):
            try:
                await call()
            except exc.DBAPIError:
                raise
            except Exception:  # noqa: BLE001 — "that house isn't a friend any more" and the like
                pass

    writers = [again(shared_lists.sync_local), again(shared_albums.sync_local),
               again(lambda: shares.cancel(fh.admin, made.share)), again(shares.expire),
               again(lambda: shares.send_photos(fh.admin, "fthem", [fh.ids["trip/c.jpg"]])),
               again(lambda: messages.send("fthem", "hello"))]
    got = await asyncio.wait_for(asyncio.gather(remove(), *writers, return_exceptions=True), 60)
    assert got == [None] * len(got), got
    assert "deadlock" not in caplog.text.lower()
    async with session_scope() as s:
        friends = [r[0] for r in await s.execute(text("SELECT id FROM friend_houses_friends"))]
    assert "fthem" not in friends and len(friends) == (1 if removal == "replace" else 0)


async def test_a_removal_that_fails_leaves_the_shares_as_they_were(fh, monkeypatch) -> None:
    from domovoi.friend_houses import goodbye

    made = await _setup(fh, monkeypatch)

    async def boom(*_a, **_k):
        raise RuntimeError("boom")

    monkeypatch.setattr(goodbye, "store_notice", boom)
    before = await _state(made.share)
    with pytest.raises(fr.FriendingError, match="nothing changed"):
        await fr.unfriend("fthem")
    assert await _state(made.share) == before and before != "cancelled"


async def _state(share_hex: str) -> str:
    async with session_scope() as s:
        return (await s.execute(text("SELECT state FROM friend_shares WHERE id = :i"),
                                {"i": bytes.fromhex(share_hex)})).scalar()
