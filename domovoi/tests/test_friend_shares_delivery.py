"""Share envelopes reach the friend's REAL listener (1.6.0, P2; Testing's
two-house run on testvm, 4a47bed8b: a share stayed queued with attempts 0
while a chat message got through).

The friend's listener takes a ``KIND_SHARE`` envelope only after a CAPS
saying fast transfer on the same connection. ``messages.flush`` sent share
envelopes without one, and a DFH2 call (what every current pair uses)
sends none on its own: the listener closed the connection at the first
share, so nothing was acked and the envelope stayed queued for ever.

The earlier tests missed it: the delivery test's session was a fake that
acked anything, and the share tests handed envelopes to
``shares.on_event`` directly, so no test ever pushed a share envelope from
``messages.flush`` through the listener's own frame handling. These do:
this house's real flush, dialling over loopback (``connect.dial``, DFH2 and
plain DFH1) into the friend's real listener (``listener.handle``), which
emits the "share" event and acks only once its core says it stored it.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import time

import pytest
from sqlalchemy import text

from domovoi.friend_houses import connect as fc
from domovoi.friend_houses import envelope as fe
from domovoi.friend_houses import hybrid
from domovoi.friend_houses import listener as fl
from domovoi.friend_houses import messages as fm
from domovoi.friend_houses import session as fs
from domovoi.friend_houses import share_wire as sw
from domovoi.friend_houses import shares
from domovoi.tests.conftest import requires_db
from domovoi.tests.test_friend_houses_messages import house  # noqa: F401

pytestmark = requires_db


@pytest.fixture(autouse=True)
def _no_background_flush(monkeypatch):
    """Queuing an envelope wakes a delivery a second later; these tests
    flush by hand, so that wake-up is left out."""
    from types import SimpleNamespace

    monkeypatch.setattr(shares, "_service", lambda: SimpleNamespace(spawn=lambda coro, name: coro.close()))


def _hellos(keys, onion: bytes):
    return (fs.Hello(keys.address_statement(onion, int(time.time())), b"\x02" * 8),
            fs.Hello(keys.address_statement_v2(onion, int(time.time())), b"\x02" * 8))


def _their_listener(tmp_path, them, us, *, pq_ok: bool) -> fl.State:
    folder = tmp_path / ("listener-" + os.urandom(3).hex())
    folder.mkdir()
    h1, h2 = _hellos(them, bytes([5]) * 32)
    (folder / fl.HELLO_FILE).write_bytes(h1.to_bytes())
    (folder / fl.HELLO2_FILE).write_bytes(h2.to_bytes())
    (folder / fl.FRIENDS_FILE).write_text(json.dumps(
        {us.session_key.hex(): {"house": us.house_key.hex(), "pending": False}}), encoding="utf-8")
    return fl.State(folder, them, pq_ok=pq_ok)


async def _queue_offer(house) -> bytes:
    """A real share offer from us to them, queued as flush finds it."""
    sid = secrets.token_bytes(16)
    offer = sw.Offer(sid, "photos", b"\x07" * 16, "Sam",
                     (sw.Item("2025-07-04 1015.jpg", "image/jpeg", 10, "none", secrets.token_bytes(16)),),
                     10, secrets.token_bytes(32))
    async with fm._db() as s:
        await s.execute(text(
            "INSERT INTO friend_shares (id, direction, purpose, friend_id, house_key, friend_name, state, "
            "item_count) VALUES (:i, 'out', 'photos', 'fthem', :h, 'The Smiths', 'offered', 1)"),
            {"i": sid, "h": house.them.house_key})
        await shares._queue(s, sid, house.them.house_key, sw.encode_offer(offer), house.us)
    return sid


def _dial_into(monkeypatch, port: int, house, *, hybrid_first: bool) -> None:
    """open_session as the core does it (connect.dial), into the loopback
    listener: DFH2 first (what current pairs use), or plain DFH1."""
    _, us_h2 = _hellos(house.us, bytes([8]) * 32)

    async def plan(_house_key):
        friend = fs.Friend(house.them.house_key, house.them.session_key)
        return hybrid.DialPlan(True, False, False, friend) if hybrid_first else None

    async def hello2(_me):
        return us_h2

    async def pinned(*_a):
        return None

    async def open_session(socks, *, onion, keys, me, friend, timeout=0):
        async def connect():
            return await asyncio.open_connection("127.0.0.1", port)

        return await fc.dial(connect, keys=keys, me=me, friend=friend)

    monkeypatch.setattr(fc, "PLAN", plan)
    monkeypatch.setattr(fc, "HYBRID_HELLO", hello2)
    monkeypatch.setattr(fc, "PINNED", pinned)
    monkeypatch.setattr(fc, "open_session", open_session)


async def _core_answers(state: fl.State, capsys, seen: list[dict], stop: asyncio.Event) -> None:
    """The friend's core: reads the listener's events and says "stored"."""
    while not stop.is_set():
        for line in capsys.readouterr().out.splitlines():
            if not line.startswith("{"):
                continue
            ev = json.loads(line)
            seen.append(ev)
            if ev["event"] in ("share", "message"):
                raw = bytes.fromhex(ev["envelope"])
                state.answer(f"stored {raw[66:82].hex()}\n")
        await asyncio.sleep(0.02)


async def _flush_through(tmp_path, house, monkeypatch, capsys, *, hybrid_first: bool) -> list[dict]:
    state = _their_listener(tmp_path, house.them, house.us, pq_ok=hybrid_first)
    server = await asyncio.start_server(lambda r, w: fl.handle(r, w, state), "127.0.0.1", 0)
    _dial_into(monkeypatch, server.sockets[0].getsockname()[1], house, hybrid_first=hybrid_first)
    seen: list[dict] = []
    stop = asyncio.Event()
    async with server:
        answering = asyncio.create_task(_core_answers(state, capsys, seen, stop))
        try:
            await asyncio.wait_for(fm.flush(house.them.house_key), 30)
            await asyncio.sleep(0.1)
        finally:
            stop.set()
            await answering
    return seen


@pytest.mark.parametrize("hybrid_first", [True, False], ids=["dfh2", "dfh1"])
async def test_a_share_offer_reaches_the_friends_listener_and_is_acked(
        tmp_path, house, monkeypatch, capsys, hybrid_first) -> None:  # noqa: F811
    async with fm._db() as s:
        await s.execute(text("UPDATE friend_houses_friends SET peer_proto = 4 WHERE id = 'fthem'"))
    sid = await _queue_offer(house)
    seen = await _flush_through(tmp_path, house, monkeypatch, capsys, hybrid_first=hybrid_first)
    kinds = [e["event"] for e in seen]
    # This house's CAPS came first on that connection, then the share.
    assert "caps" in kinds and "share" in kinds and kinds.index("caps") < kinds.index("share")
    got = next(e for e in seen if e["event"] == "share")
    env = fe.parse(bytes.fromhex(got["envelope"]), sender=house.us.house_key, recipient=house.them.house_key)
    assert env.kind == fe.KIND_SHARE and sw.parse_offer(env.body).share_id == sid
    async with fm._db() as s:
        state = (await s.execute(text("SELECT state FROM friend_share_envelopes WHERE share_id = :i"),
                                 {"i": sid})).scalar()
    assert state == "sent"


async def test_a_friend_that_never_said_fast_transfer_gets_no_shares(
        tmp_path, house, monkeypatch, capsys) -> None:  # noqa: F811
    """The downgrade rule: shares wait for a friend whose own CAPS never said
    protocol 3, and a chat message still goes."""
    async with fm._db() as s:
        await s.execute(text("UPDATE friend_houses_friends SET peer_proto = 2 WHERE id = 'fthem'"))
    sid = await _queue_offer(house)
    assert await shares.queued_envelopes(house.them.house_key) == []
    await fm.send("fthem", "See you at six")
    seen = await _flush_through(tmp_path, house, monkeypatch, capsys, hybrid_first=True)
    assert [e["event"] for e in seen if e["event"] in ("share", "message")] == ["message"]
    async with fm._db() as s:
        state = (await s.execute(text("SELECT state FROM friend_share_envelopes WHERE share_id = :i"),
                                 {"i": sid})).scalar()
    assert state == "queued"


async def test_a_held_offer_goes_when_the_friends_fast_transfer_caps_arrives(
        house, monkeypatch) -> None:  # noqa: F811
    """Testing r25 M1: a share made right after a re-friend waited for the
    friend's first CAPS and then for the 5-minute pass (317 s to 11.6 min).
    The CAPS that says fast transfer now starts the delivery."""
    from domovoi.friend_houses import plugin_mail

    async with fm._db() as s:
        await s.execute(text("UPDATE friend_houses_friends SET peer_proto = NULL WHERE id = 'fthem'"))
    woken: list[bytes] = []
    monkeypatch.setattr(shares, "_flush_soon", woken.append)
    # Nothing held: a CAPS starts no delivery.
    await plugin_mail.on_caps(house.them.house_key, 4, (), b"\x07" * 8)
    assert woken == []
    async with fm._db() as s:
        await s.execute(text("UPDATE friend_houses_friends SET peer_proto = NULL WHERE id = 'fthem'"))
    await _queue_offer(house)
    woken.clear()  # queuing wakes a delivery of its own
    assert await shares.queued_envelopes(house.them.house_key) == []  # held
    # An older house's CAPS doesn't free it.
    await plugin_mail.on_caps(house.them.house_key, 2, (), b"\x07" * 8)
    assert woken == []
    await plugin_mail.on_caps(house.them.house_key, 4, (), b"\x07" * 8)
    assert woken == [house.them.house_key]


async def test_a_flush_asked_for_while_one_runs_is_not_lost(monkeypatch) -> None:
    """Testing r17: an envelope queued while a flush ran sat until the
    five-minute retry pass; the running flush now goes round again."""
    house_key = b"\x01" * 32
    gate = asyncio.Event()
    rounds: list[int] = []

    async def once(h):
        rounds.append(1)
        if len(rounds) == 1:
            await gate.wait()
        return 1

    monkeypatch.setattr(fm, "_flush_once", once)
    monkeypatch.setattr(fm, "_FLUSHING", {})
    monkeypatch.setattr(fm, "_AGAIN", {})
    first = asyncio.create_task(fm.flush(house_key))
    await asyncio.sleep(0)
    assert await fm.flush(house_key) == 0       # another flush is running: it is told to go again
    gate.set()
    assert await first == 2 and len(rounds) == 2
    assert await fm.flush(house_key) == 1 and len(rounds) == 3   # nothing pending: one round
