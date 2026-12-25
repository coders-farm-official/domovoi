"""Removing a friend tells the other house (1.6.0, owner 2026-12-08;
domovoi/friend_houses/goodbye.py).

Both directions:
* this house removes the friend: the notice goes through the friend's REAL
  listener (over loopback, the way connect.dial calls it: DFH2 or plain
  DFH1), after a CAPS, and is acked; then the friend is dropped here;
* the friend removes this house: its notice drops the friendship here,
  shows "<house> removed you as a friend", and what arrived stays.
And: an older friend (its CAPS never said the word core_unfriend, even
at protocol 4) gets no notice and no error; two houses with fast transfer
and apps off still learn each other's word and the notice goes;
blocking sends nothing; an offline friend gets the queued notice when it
comes back (and Tor keeps only the key to reach it); a replay or an
unknown sender changes nothing.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import time
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from domovoi.friend_houses import connect as fc
from domovoi.friend_houses import envelope as fe
from domovoi.friend_houses import friending as fr
from domovoi.friend_houses import goodbye
from domovoi.friend_houses import identity as fid
from domovoi.friend_houses import listener as fl
from domovoi.friend_houses import messages as fm
from domovoi.friend_houses import session as fs
from domovoi.friend_houses import store
from domovoi.friend_houses import shares
from domovoi.tests.conftest import requires_db
from domovoi.tests.test_friend_houses_messages import house  # noqa: F401

pytestmark = requires_db


#: What a removal sends in the background (goodbye.send_now / say_caps):
#: run by _unfriend, closed after each test.
_BACKGROUND: list = []


async def _unfriend(friend_id: str = "fthem") -> bool:
    """A removal, then what it sends in the background, to the end."""
    done = await fr.unfriend(friend_id)
    while _BACKGROUND:
        name, coro = _BACKGROUND.pop(0)
        if name.startswith("friend-houses-goodbye"):
            await coro
        else:
            coro.close()
    return done


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    async def reconcile(*a, **k):
        return None

    _BACKGROUND.clear()
    monkeypatch.setattr(fr, "_service", lambda: SimpleNamespace(reconcile=reconcile,
                                                                spawn=lambda c, n: _BACKGROUND.append((n, c))))
    monkeypatch.setattr(shares, "_service", lambda: SimpleNamespace(spawn=lambda c, n: c.close()))
    # The notice is sent with this house's hello and socks path, as messages are.
    monkeypatch.setattr(goodbye, "_service", lambda: fm._service())
    yield
    while _BACKGROUND:
        _BACKGROUND.pop()[1].close()


@pytest.fixture(autouse=True)
async def _no_goodbyes_left(db_session):
    async with fm._db() as s:
        await s.execute(text("DELETE FROM friend_houses_goodbyes"))
    yield
    # None left for the next module either (a waiting one would put a
    # "leaving" entry in its friends.json).
    async with fm._db() as s:
        await s.execute(text("DELETE FROM friend_houses_goodbyes"))


async def _proto(n: int | None, *, knows: bool = True) -> None:
    """The friend's last CAPS: protocol ``n``, and the removal notice's
    feature word when ``knows``."""
    from domovoi.friend_houses import plugin_wire

    async with fm._db() as s:
        await s.execute(text("UPDATE friend_houses_friends SET state = 'active', peer_proto = :p, "
                             "peer_caps = :c, peer_caps_at = CASE WHEN :heard THEN now() ELSE NULL END "
                             "WHERE id = 'fthem'"),
                        {"p": n, "c": [plugin_wire.FEATURE_UNFRIEND] if knows else [], "heard": n is not None})


def _tag(house, own: bytes = b"\x01" * 32, theirs: bytes = b"\x02" * 32) -> bytes:
    """The friendship's tag as both houses derive it: from this house's
    friend row's reach keys (the fixture's, unless given)."""
    return goodbye.tag_for({"house_key": house.them.house_key, "reach_public": own, "reach_private": theirs,
                            "code": "1234"}, house.us.house_key)


def _their_listener(tmp_path, them, us, *, pq_ok: bool) -> fl.State:
    folder = tmp_path / ("listener-" + os.urandom(3).hex())
    folder.mkdir()
    onion = bytes([5]) * 32
    (folder / fl.HELLO_FILE).write_bytes(fs.Hello(them.address_statement(onion, int(time.time())),
                                                  b"\x02" * 8).to_bytes())
    (folder / fl.HELLO2_FILE).write_bytes(fs.Hello(them.address_statement_v2(onion, int(time.time())),
                                                   b"\x02" * 8).to_bytes())
    (folder / fl.FRIENDS_FILE).write_text(json.dumps(
        {us.session_key.hex(): {"house": us.house_key.hex(), "pending": False}}), encoding="utf-8")
    return fl.State(folder, them, pq_ok=pq_ok)


def _dial_into(monkeypatch, port: int, house, *, hybrid_first: bool, calls: list | None = None) -> None:
    from domovoi.friend_houses import hybrid

    us_h2 = fs.Hello(house.us.address_statement_v2(bytes([8]) * 32, int(time.time())), b"\x01" * 8)

    async def plan(_house_key):
        friend = fs.Friend(house.them.house_key, house.them.session_key)
        return hybrid.DialPlan(True, True, False, friend) if hybrid_first else None

    async def hello2(_me):
        return us_h2 if hybrid_first else None

    async def nothing(*_a):
        return None

    async def open_session(socks, *, onion, keys, me, friend, timeout=0, plan=None):
        if calls is not None:
            calls.append(plan)

        async def connect():
            return await asyncio.open_connection("127.0.0.1", port)

        return await fc.dial(connect, keys=keys, me=me, friend=friend, plan=plan)

    monkeypatch.setattr(fc, "PLAN", plan)
    monkeypatch.setattr(fc, "HYBRID_HELLO", hello2)
    monkeypatch.setattr(fc, "PINNED", nothing)
    monkeypatch.setattr(fc, "FELL_BACK", nothing)
    monkeypatch.setattr(fc, "open_session", open_session)


async def _their_core(state: fl.State, capsys, seen: list, stop: asyncio.Event) -> None:
    while not stop.is_set():
        for line in capsys.readouterr().out.splitlines():
            if line.startswith("{"):
                ev = json.loads(line)
                seen.append(ev)
                if ev["event"] in ("unfriend", "message", "share"):
                    state.answer(f"stored {bytes.fromhex(ev['envelope'])[66:82].hex()}\n")
        await asyncio.sleep(0.02)


async def _friend_row():
    async with fm._db() as s:
        return (await s.execute(text("SELECT id FROM friend_houses_friends WHERE id = 'fthem'"))).first()


async def _goodbyes():
    async with fm._db() as s:
        return (await s.execute(text("SELECT house_key, attempts FROM friend_houses_goodbyes"))).all()


@pytest.mark.parametrize("hybrid_first", [True, False], ids=["dfh2", "dfh1"])
async def test_removing_a_friend_tells_its_house_then_drops_it(
        tmp_path, house, monkeypatch, capsys, hybrid_first) -> None:  # noqa: F811
    await _proto(4 if hybrid_first else 3)
    state = _their_listener(tmp_path, house.them, house.us, pq_ok=hybrid_first)
    server = await asyncio.start_server(lambda r, w: fl.handle(r, w, state), "127.0.0.1", 0)
    _dial_into(monkeypatch, server.sockets[0].getsockname()[1], house, hybrid_first=hybrid_first)
    seen: list = []
    stop = asyncio.Event()
    async with server:
        task = asyncio.create_task(_their_core(state, capsys, seen, stop))
        try:
            assert await _unfriend()
            await asyncio.sleep(0.1)
        finally:
            stop.set()
            await task
    kinds = [e["event"] for e in seen]
    assert "unfriend" in kinds and kinds.index("caps") < kinds.index("unfriend")
    got = next(e for e in seen if e["event"] == "unfriend")
    env = fe.parse(bytes.fromhex(got["envelope"]), sender=house.us.house_key, recipient=house.them.house_key)
    assert env.kind == fe.KIND_UNFRIEND and env.body == fe.unfriend_body(_tag(house))
    assert await _goodbyes() == []                     # delivered: nothing kept
    assert await _friend_row() is None                 # and then dropped here


async def test_a_late_notice_leaves_the_request_they_have_made_since(house) -> None:  # noqa: F811
    """M3, the receiver's half."""
    await _proto(4)
    async with fm._db() as s:
        await store.insert_request(
            s, id="r0123456789ab", direction="in", state="waiting", house_key=house.them.house_key,
            session_key=house.them.session_key, their_name="The Smiths", local_name=None, invite_id="ab" * 16,
            reach_public=b"\x0b" * 32, reach_gift=None, days=7, shard=0, code="222222")
    env = fe.signed(house.them, kind=fe.KIND_UNFRIEND, to=house.us.house_key, body=fe.unfriend_body(_tag(house)),
                    epoch=b"\x09" * 8, seq=2, sent_at=int(time.time()))
    assert await goodbye.on_event({"event": "unfriend", "house": house.them.house_key.hex(),
                                   "envelope": env.to_bytes().hex()})
    assert await _friend_row() is None
    async with fm._db() as s:
        left = [r[0] for r in await s.execute(text("SELECT id FROM friend_houses_requests"))]
        await s.execute(text("DELETE FROM friend_houses_requests"))
    assert left == ["r0123456789ab"]


async def test_when_the_friend_removes_this_house_it_is_dropped_here_and_what_arrived_stays(house) -> None:  # noqa: F811
    await _proto(4)
    async with fm._db() as s:
        await s.execute(text(
            "INSERT INTO friend_houses_messages (house_key, friend_id, friend_name, direction, msg_id, epoch, seq, "
            "sent_at, body, envelope, state) VALUES (:h, 'fthem', 'The Smiths', 'in', :m, :e, 1, 1, 'hi', '\\x00', "
            "'read')"), {"h": house.them.house_key, "m": secrets.token_bytes(16), "e": b"\x09" * 8})
    env = fe.signed(house.them, kind=fe.KIND_UNFRIEND, to=house.us.house_key, body=fe.unfriend_body(_tag(house)),
                    epoch=b"\x09" * 8, seq=2, sent_at=int(time.time()))
    event = {"event": "unfriend", "house": house.them.house_key.hex(), "envelope": env.to_bytes().hex()}
    assert await goodbye.on_event(event)
    assert await _friend_row() is None
    notice = await fr.notice()
    assert notice["kind"] == "unfriended" and notice["text"] == "The Smiths removed you as a friend."
    async with fm._db() as s:
        kept = (await s.execute(text("SELECT count(*) FROM friend_houses_messages WHERE house_key = :h"),
                                {"h": house.them.house_key})).scalar()
    assert kept == 1                                   # the conversation stays
    # A replay of the same notice: acknowledged, nothing more happens.
    await fr.dismiss_notice()
    assert await goodbye.on_event(event)
    assert await fr.notice() is None


async def test_an_unknown_sender_or_a_forged_notice_changes_nothing(tmp_path, house) -> None:  # noqa: F811
    await _proto(4)
    stranger = fid.create(tmp_path / "x.json")
    env = fe.signed(stranger, kind=fe.KIND_UNFRIEND, to=house.us.house_key, body=fe.unfriend_body(_tag(house)),
                    epoch=b"\x09" * 8, seq=1, sent_at=int(time.time()))
    assert await goodbye.on_event({"event": "unfriend", "house": stranger.house_key.hex(),
                                   "envelope": env.to_bytes().hex()})
    # Signed by the stranger but claiming to come from the friend: refused.
    assert not await goodbye.on_event({"event": "unfriend", "house": house.them.house_key.hex(),
                                       "envelope": env.to_bytes().hex()})
    # A message signed as a notice can't pass as one (its own context), nor the other way.
    msg = fe.text_message(house.them, to=house.us.house_key, text="hi", epoch=b"\x09" * 8, seq=1, sent_at=1)
    raw = bytearray(msg.to_bytes())
    raw[1] = fe.KIND_UNFRIEND
    assert not await goodbye.on_event({"event": "unfriend", "house": house.them.house_key.hex(),
                                       "envelope": bytes(raw).hex()})
    assert await _friend_row() is not None


@pytest.mark.parametrize("proto", [2, 3, 4])
async def test_an_older_friend_gets_no_notice_and_no_error(house, monkeypatch, proto) -> None:  # noqa: F811
    """Whatever its protocol (a 1.6.0 test build already said 3 and 4
    without knowing the kind, r19): no word, no notice."""
    await _proto(proto, knows=False)
    calls: list = []

    async def open_session(*a, **k):
        calls.append(1)
        raise AssertionError("an older house is never called with a notice")

    monkeypatch.setattr(fc, "open_session", open_session)
    assert await _unfriend()
    assert calls == [] and await _goodbyes() == [] and await _friend_row() is None


async def test_their_listener_refuses_a_notice_after_a_caps_without_the_word(
        tmp_path, house, monkeypatch, capsys) -> None:  # noqa: F811
    """The listener takes the notice only after a CAPS saying core_unfriend
    on that connection, whatever the protocol number."""
    from domovoi.friend_houses import plugin_wire

    state = _their_listener(tmp_path, house.them, house.us, pq_ok=False)
    server = await asyncio.start_server(lambda r, w: fl.handle(r, w, state), "127.0.0.1", 0)
    _dial_into(monkeypatch, server.sockets[0].getsockname()[1], house, hybrid_first=False)
    seen: list = []
    stop = asyncio.Event()
    env = goodbye.notice_envelope(house.us, to=house.them.house_key, epoch=b"\x01" * 8, seq=99, tag=_tag(house))
    async with server:
        task = asyncio.create_task(_their_core(state, capsys, seen, stop))
        try:
            sess = await fc.open_session(None, onion="x", keys=house.us, me=await fm._service().hello_for("fthem"),
                                         friend=fs.Friend(house.them.house_key, house.them.session_key))
            try:
                await sess.send(fs.Kind.CAPS, plugin_wire.encode_caps([], proto=4, features=False))
                await sess.send(fs.Kind.MESSAGE, env.to_bytes())
                with pytest.raises((fs.SessionRefused, ConnectionError, OSError, asyncio.IncompleteReadError)):
                    await sess.recv(timeout=5)
            finally:
                await sess.close()
            await asyncio.sleep(0.1)
        finally:
            stop.set()
            await task
    assert not any(e["event"] == "unfriend" for e in seen)


async def test_two_houses_with_fast_transfer_off_learn_the_word_and_the_notice_goes(
        tmp_path, house, monkeypatch, capsys) -> None:  # noqa: F811
    """r19: fast transfer off at both houses, apps off, nothing ever said
    (peer_proto unknown). At start each house's CAPS is due to the other;
    the plugin sender's CAPS (no apps, the feature word) reaches the
    friend's real listener; the friend's CAPS back sets the word here; and
    the removal notice then goes and is taken."""
    from domovoi.friend_houses import direct_service, plugin_mail, plugin_sender, plugin_wire

    async with fm._db() as s:
        await s.execute(text("UPDATE friend_houses_friends SET peer_proto = NULL, peer_caps = '{}', "
                             "apps_on = FALSE, caps_needed = FALSE WHERE id = 'fthem'"))
    assert direct_service.helper() is None             # fast transfer is off here
    await plugin_mail.caps_due_at_start()
    woken: list = []
    monkeypatch.setattr(plugin_sender, "gate_open", lambda: True)
    monkeypatch.setattr(plugin_sender, "wake", woken.append)
    await plugin_sender.caps_pass()
    assert woken == ["fthem"]                          # due, apps or not, protocol unknown
    async with fm._db() as s:
        friend = await plugin_mail.friend_row(s, friend_id="fthem")
    assert plugin_sender._Sender("fthem")._caps_due(friend, ())
    # What that sender says (pw.offer, its CAPS for a friend without apps),
    # into the friend's real listener with fast transfer off there too.
    state = _their_listener(tmp_path, house.them, house.us, pq_ok=False)
    server = await asyncio.start_server(lambda r, w: fl.handle(r, w, state), "127.0.0.1", 0)
    _dial_into(monkeypatch, server.sockets[0].getsockname()[1], house, hybrid_first=False)
    seen: list = []
    stop = asyncio.Event()
    async with server:
        task = asyncio.create_task(_their_core(state, capsys, seen, stop))
        try:
            sess = await fc.open_session(None, onion="x", keys=house.us, me=await fm._service().hello_for("fthem"),
                                         friend=fs.Friend(house.them.house_key, house.them.session_key))
            try:
                caps = await plugin_mail.caps_slugs(None, friend)
                got = await plugin_wire.offer(sess, plugin_wire.encode_caps(caps), known=plugin_wire.Known(),
                                              saw=lambda *_a: asyncio.sleep(0))
            finally:
                await sess.close()
            assert got is plugin_wire.Offer.DELIVERED
            for _ in range(100):
                if any(e["event"] == "caps" for e in seen):
                    break
                await asyncio.sleep(0.02)
            their_caps = [e for e in seen if e["event"] == "caps"]
            assert their_caps and plugin_wire.FEATURE_UNFRIEND in their_caps[0]["apps"].split(",")
            # Their house answers the same way: its CAPS, protocol 2 or 3
            # (no fast transfer), saying the word.
            await plugin_mail.on_caps(house.them.house_key, 3, (plugin_wire.FEATURE_UNFRIEND,), b"\x07" * 8)
            async with fm._db() as s:
                row = (await s.execute(text("SELECT peer_proto, peer_caps, caps_needed FROM friend_houses_friends "
                                            "WHERE id = 'fthem'"))).first()
            assert row[0] == 3 and plugin_wire.FEATURE_UNFRIEND in row[1]
            seen.clear()
            assert await _unfriend()
            await asyncio.sleep(0.1)
        finally:
            stop.set()
            await task
    assert any(e["event"] == "unfriend" for e in seen)
    assert await _goodbyes() == [] and await _friend_row() is None


async def test_a_word_heard_for_the_first_time_is_answered_with_this_houses_caps(house, monkeypatch) -> None:  # noqa: F811
    from domovoi.friend_houses import plugin_mail, plugin_sender, plugin_wire

    async with fm._db() as s:
        await s.execute(text("UPDATE friend_houses_friends SET peer_proto = 3, peer_caps = '{}', "
                             "caps_needed = FALSE WHERE id = 'fthem'"))
    woken: list = []
    monkeypatch.setattr(plugin_sender, "wake", woken.append)
    await plugin_mail.on_caps(house.them.house_key, 3, (plugin_wire.FEATURE_UNFRIEND,), b"\x07" * 8)
    async with fm._db() as s:
        needed = (await s.execute(text("SELECT caps_needed FROM friend_houses_friends WHERE id = 'fthem'"))).scalar()
    assert needed and woken == ["fthem"]
    # Heard again: nothing new to answer.
    # Heard again, this house's own CAPS sent just now: nothing to answer.
    async with fm._db() as s:
        await s.execute(text("UPDATE friend_houses_friends SET caps_needed = FALSE, caps_sent_at = now() "
                             "WHERE id = 'fthem'"))
    woken.clear()
    await plugin_mail.on_caps(house.them.house_key, 3, (plugin_wire.FEATURE_UNFRIEND,), b"\x07" * 8)
    async with fm._db() as s:
        needed = (await s.execute(text("SELECT caps_needed FROM friend_houses_friends WHERE id = 'fthem'"))).scalar()
    assert not needed


def test_every_caps_carries_the_word_and_older_parsers_take_it() -> None:
    from domovoi.friend_houses import plugin_wire
    from domovoi.plugins_runtime.manifest import RESERVED_SLUGS

    caps = plugin_wire.parse_caps(plugin_wire.encode_caps([]))
    assert caps.knows(plugin_wire.FEATURE_UNFRIEND)
    assert plugin_wire.FEATURE_UNFRIEND in RESERVED_SLUGS       # no app can wear it
    assert all(fe.valid_slug(w) for w in plugin_wire.FEATURES)  # 1.5.0's parser takes it
    apps = [f"app{i:02d}" for i in range(plugin_wire.MAX_APPS)]
    assert len(plugin_wire.parse_caps(plugin_wire.encode_caps(apps)).slugs) == plugin_wire.MAX_SLUGS


async def test_blocking_sends_nothing(house, monkeypatch) -> None:  # noqa: F811
    from domovoi.friend_houses import blocking

    await _proto(4)
    calls: list = []

    async def open_session(*a, **k):
        calls.append(1)
        raise AssertionError("blocking stays silent")

    monkeypatch.setattr(fc, "open_session", open_session)

    async def reconcile(*a, **k):
        return None

    monkeypatch.setattr(blocking, "_service", lambda: SimpleNamespace(reconcile=reconcile,
                                                                     move_to_new_address=reconcile,
                                                                     tor_wanted=lambda: False,
                                                                     shard_onions=dict,
                                                                     apply_soon=reconcile))
    await blocking.block("fthem", new_address=False)
    assert calls == [] and await _goodbyes() == []


async def test_an_offline_friend_gets_the_notice_when_it_comes_back(
        tmp_path, house, monkeypatch, capsys) -> None:  # noqa: F811
    await _proto(4)

    async def offline(*a, **k):
        raise fc.Unreachable("onion descriptor not found")

    monkeypatch.setattr(fc, "open_session", offline)
    assert await _unfriend()
    assert await _friend_row() is None                 # dropped here at once
    rows = await _goodbyes()
    assert len(rows) == 1 and rows[0][1] == 1          # waiting, tried once
    # Tor keeps only the key to reach that house: it can't reach this one.
    from domovoi.friend_houses import service

    peers, _inv = await service._inputs()
    bye = [p for p in peers if p.outbound_only]
    assert len(bye) == 1 and bye[0].house_key == house.them.house_key
    # It comes back: the retry pass delivers it, calling it the way it
    # accepts (its pins, kept with the notice).
    state = _their_listener(tmp_path, house.them, house.us, pq_ok=True)
    server = await asyncio.start_server(lambda r, w: fl.handle(r, w, state), "127.0.0.1", 0)
    calls: list = []
    _dial_into(monkeypatch, server.sockets[0].getsockname()[1], house, hybrid_first=True, calls=calls)
    seen: list = []
    stop = asyncio.Event()
    async with server:
        task = asyncio.create_task(_their_core(state, capsys, seen, stop))
        try:
            async with fm._db() as s:   # its backed-off time came
                await s.execute(text("UPDATE friend_houses_goodbyes SET next_at = now()"))
            assert await goodbye.deliver() == 1
        finally:
            stop.set()
            await task
    assert any(e["event"] == "unfriend" for e in seen)
    assert calls and calls[0] is not None and calls[0].hybrid_first
    assert await _goodbyes() == []
    # After a week it is given up silently.
    async with fm._db() as s:
        await s.execute(text(
            "INSERT INTO friend_houses_goodbyes (house_key, friend_name, session_key, onion_key, msg_id, envelope, "
            "expires_at) VALUES (:h, 'x', :k, :k, :m, '\\x00', now() - interval '1 minute')"),
            {"h": secrets.token_bytes(32), "k": secrets.token_bytes(32), "m": secrets.token_bytes(16)})
    assert await goodbye.deliver() == 0 and await _goodbyes() == []


async def test_a_day_away_and_a_restart_later_the_notice_arrives_and_they_drop_us(
        tmp_path, house, monkeypatch, capsys) -> None:  # noqa: F811
    await _proto(4)

    async def offline(*a, **k):
        raise fc.Unreachable("onion descriptor not found")

    real_open = fc.open_session
    monkeypatch.setattr(fc, "open_session", offline)
    assert await _unfriend()
    for _ in range(20):  # a day of backed-off tries
        async with fm._db() as s:
            await s.execute(text("UPDATE friend_houses_goodbyes SET next_at = now()"))
        await goodbye.deliver()
    async with fm._db() as s:
        await s.execute(text("UPDATE friend_houses_goodbyes SET next_at = now() + interval '6 hours', "
                             "created_at = created_at - interval '1 day', expires_at = expires_at - interval '1 day'"))
    assert await goodbye.deliver() == 0 and len(await _goodbyes()) == 1
    # A restart: what was waiting is in the database, and is due at once.
    goodbye._IN_FLIGHT.clear()
    await goodbye.try_all_again()
    monkeypatch.setattr(fc, "open_session", real_open)
    state = _their_listener(tmp_path, house.them, house.us, pq_ok=True)
    server = await asyncio.start_server(lambda r, w: fl.handle(r, w, state), "127.0.0.1", 0)
    _dial_into(monkeypatch, server.sockets[0].getsockname()[1], house, hybrid_first=True, calls=[])
    seen: list = []
    stop = asyncio.Event()
    async with server:
        task = asyncio.create_task(_their_core(state, capsys, seen, stop))
        try:
            assert await goodbye.deliver() == 1
        finally:
            stop.set()
            await task
    assert await _goodbyes() == []
    notice = next(e for e in seen if e["event"] == "unfriend")
    # Now this database is theirs: they still list us, and the notice ends it.
    async with fm._db() as s:
        await s.execute(text("DELETE FROM friend_houses_ended"))
        await store.insert_friend(
            s, id="fus", house_key=house.us.house_key, session_key=house.us.session_key,
            onion_key=bytes([9]) * 32, statement=house.us.address_statement(bytes([9]) * 32, 1).to_bytes(),
            statement_at=1, reach_public=b"\x01" * 32, reach_private=b"\x02" * 32, local_name="Us",
            code="1234", added_by="t")
    monkeypatch.setattr(fid, "load", lambda: house.them)
    assert await goodbye.on_event(notice) is True
    async with fm._db() as s:
        assert await store.friend_by_house(s, house.us.house_key) is None


# ─── Testing r20 ─────────────────────────────────────────────────────────


async def _goodbye_row():
    async with fm._db() as s:
        return (await s.execute(text(
            "SELECT attempts, sent_once, word_known, reach_public IS NOT NULL, next_at > now() "
            "FROM friend_houses_goodbyes"))).first()


async def test_r20_a_stale_notice_never_ends_the_next_friendship(tmp_path, house, monkeypatch, capsys) -> None:  # noqa: F811
    """The exact repro: friends, the word known, A removes B, B applies it
    but its ack is lost (B's last friend gone, the connection reset), A
    and B become friends again at once, the retry pass runs. B keeps the
    new friendship; A's queued notice went with the new friendship."""
    from domovoi.friend_houses import store

    await _proto(4)
    # B's side (this database): the notice for the friendship with code
    # 1234 is applied once...
    old = goodbye.notice_envelope(house.them, to=house.us.house_key, epoch=b"\x09" * 8, seq=7, tag=_tag(house))
    event = {"event": "unfriend", "house": house.them.house_key.hex(), "envelope": old.to_bytes().hex()}
    reconciled: list = []

    async def reconcile(*a, **k):
        reconciled.append(1)

    spawned: list = []
    monkeypatch.setattr(fr, "_service", lambda: SimpleNamespace(reconcile=reconcile,
                                                                spawn=lambda c, n: spawned.append(c)))
    assert await goodbye.on_event(event)
    assert await _friend_row() is None
    # ...and the listener's files change only after the ack could leave.
    assert reconciled == [] and len(spawned) == 1
    spawned.pop().close()
    # (c) A repeat of the applied notice: acknowledged, nothing else.
    assert await goodbye.on_event(event)
    # Friends again at once: a new friendship, a new code.
    async with fm._db() as s:
        await store.insert_friend(
            s, id="fthem", house_key=house.them.house_key, session_key=house.them.session_key,
            onion_key=bytes([5]) * 32, statement=house.them.address_statement(bytes([5]) * 32, 1).to_bytes(),
            statement_at=1, reach_public=b"\x03" * 32, reach_private=b"\x04" * 32,
            local_name="The Smiths", code="567890", added_by="test")
    # (a) A sends the old notice again (its ack was lost): never applied to
    # the new friendship.
    assert await goodbye.on_event(event)
    assert await _friend_row() is not None
    # A notice for THIS friendship still works.
    new = goodbye.notice_envelope(house.them, to=house.us.house_key, epoch=b"\x09" * 8, seq=8,
                                  tag=_tag(house, b"\x03" * 32, b"\x04" * 32))
    assert await goodbye.on_event({"event": "unfriend", "house": house.them.house_key.hex(),
                                   "envelope": new.to_bytes().hex()})
    assert await _friend_row() is None
    for c in spawned:
        c.close()


async def test_r20_friending_again_drops_a_queued_notice_and_retries_back_off_and_end(house, monkeypatch) -> None:  # noqa: F811
    """(b) A's side: a notice queued for B goes when they become friends
    again. (d) Retries back off, and a notice that went out once counts as
    applied when B then refuses A at the handshake."""
    from domovoi.friend_houses import store

    await _proto(4)
    calls: list = []

    async def offline(*a, **k):
        calls.append(1)
        raise fc.Unreachable("onion descriptor not found")

    monkeypatch.setattr(fc, "open_session", offline)
    assert await _unfriend()
    attempts, sent_once, word, leaving, later = await _goodbye_row()
    assert attempts == 1 and not sent_once and word and not leaving and later   # backed off
    assert await goodbye.deliver() == 0 and len(calls) == 1                      # not due yet
    async with fm._db() as s:
        await store.insert_friend(
            s, id="fthem2", house_key=house.them.house_key, session_key=house.them.session_key,
            onion_key=bytes([5]) * 32, statement=house.them.address_statement(bytes([5]) * 32, 1).to_bytes(),
            statement_at=1, reach_public=b"\x01" * 32, reach_private=b"\x02" * 32,
            local_name="The Smiths", code="567890", added_by="test")
    assert await _goodbyes() == []                                               # (b)
    # (d) went out once, its ack lost; B now refuses A at the handshake.
    async with fm._db() as s:
        await s.execute(text("DELETE FROM friend_houses_friends WHERE id = 'fthem2'"))
        await s.execute(text(
            "INSERT INTO friend_houses_goodbyes (house_key, friend_name, session_key, onion_key, msg_id, envelope, "
            "sent_once) VALUES (:h, 'x', :k, :k, :m, '\\x00', TRUE)"),
            {"h": house.them.house_key, "k": house.them.session_key, "m": secrets.token_bytes(16)})

    async def refused(*a, **k):
        raise fs.ClosedBeforeAnswer("not a friend")

    monkeypatch.setattr(fc, "open_session", refused)
    assert await goodbye.deliver() == 0                                          # once may be the network
    async with fm._db() as s:
        await s.execute(text("UPDATE friend_houses_goodbyes SET next_at = now()"))
    assert await goodbye.deliver() == 1 and await _goodbyes() == []


@pytest.mark.parametrize("hybrid_first", [True, False], ids=["unpinned", "classic"])
async def test_a_house_that_dropped_this_one_ends_the_notice_the_real_way(
        tmp_path, house, monkeypatch, hybrid_first) -> None:  # noqa: F811
    """L3: their real listener no longer lists this house. It went out once;
    closed on the handshake twice running, it counts as applied."""
    state = _their_listener(tmp_path, house.them, house.us, pq_ok=True)
    (state.folder / fl.FRIENDS_FILE).write_text("{}", encoding="utf-8")
    server = await asyncio.start_server(lambda r, w: fl.handle(r, w, state), "127.0.0.1", 0)
    _dial_into(monkeypatch, server.sockets[0].getsockname()[1], house, hybrid_first=hybrid_first)
    await _a_notice(house, sent_once=True)
    async with server:
        for applied in (False, True):
            async with fm._db() as s:
                await s.execute(text("UPDATE friend_houses_goodbyes SET next_at = now()"))
            assert await goodbye.deliver() == int(applied)
    assert await _goodbyes() == []


async def test_r20_removed_before_the_word_came_the_notice_waits_and_goes_when_it_does(
        tmp_path, house, monkeypatch, capsys) -> None:  # noqa: F811
    """A friendship's first moments: no CAPS from the friend yet. The notice
    is queued waiting for the word; this house says its own CAPS; the
    removed house may call for CAPS and PING only (anything else closes);
    its CAPS with the word sends the notice; without it, nothing is sent."""
    from domovoi.friend_houses import plugin_wire, service

    await _proto(None, knows=False)
    said: list = []

    async def say_caps(h):
        said.append(h)
        return True

    monkeypatch.setattr(goodbye, "say_caps", say_caps)
    assert await _unfriend()
    assert said == [house.them.house_key]
    attempts, sent_once, word, leaving, _later = await _goodbye_row()
    assert not word and leaving and attempts == 0
    assert await goodbye.deliver() == 0                 # waits for the word
    # Tor and the listener: it may call this house, as "leaving".
    peers, _inv = await service._inputs()
    (bye,) = [p for p in peers if p.house_key == house.them.house_key]
    assert bye.leaving and not bye.outbound_only and bye.reach_public == b"\x01" * 32
    monkeypatch.setattr(service, "_listener_folder", lambda: tmp_path / "lf")
    folder = service._write_friend_list([bye], {})
    entry = json.loads((folder / fl.FRIENDS_FILE).read_text())[house.them.session_key.hex()]
    assert entry["leaving"] is True and entry["apps"] == []
    # Its listener-side rights: CAPS and PING, nothing else.
    us_state = fl.State(folder, house.us, pq_ok=False)
    onion = bytes([8]) * 32
    (folder / fl.HELLO_FILE).write_bytes(fs.Hello(house.us.address_statement(onion, int(time.time())),
                                                  b"\x01" * 8).to_bytes())
    assert house.them.session_key not in us_state.friends()
    server = await asyncio.start_server(lambda r, w: fl.handle(r, w, us_state), "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    them_hello = fs.Hello(house.them.address_statement(bytes([5]) * 32, int(time.time())), b"\x02" * 8)

    async def connect():
        return await asyncio.open_connection("127.0.0.1", port)

    async with server:
        sess = await fs.initiate(*(await connect()), keys=house.them, me=them_hello,
                                 friend=fs.Friend(house.us.house_key, house.us.session_key))
        try:
            await sess.send(fs.Kind.CAPS, plugin_wire.encode_caps([]))
            assert await sess.ping() >= 0
            msg = fe.text_message(house.them, to=house.us.house_key, text="hi", epoch=b"\x02" * 8, seq=1,
                                  sent_at=1)
            await sess.send(fs.Kind.MESSAGE, msg.to_bytes())
            with pytest.raises((fs.SessionRefused, ConnectionError, OSError, asyncio.IncompleteReadError)):
                await sess.recv(timeout=5)
        finally:
            await sess.close()
    events = [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.startswith("{")]
    assert [e["event"] for e in events] == ["caps"]     # no "connected", no message
    # Its CAPS with the word: the notice goes (delivery seam).
    delivered: list = []

    async def deliver(h=None):
        delivered.append(h)
        return 1

    async def reconcile(*a, **k):
        return None

    monkeypatch.setattr(goodbye, "deliver", deliver)
    monkeypatch.setattr(goodbye, "_service", lambda: SimpleNamespace(reconcile=reconcile))
    await goodbye.on_caps(house.them.house_key, (plugin_wire.FEATURE_UNFRIEND,))
    assert delivered == [house.them.house_key]
    attempts, sent_once, word, leaving, _later = await _goodbye_row()
    assert word and not leaving                         # its way in goes with the next reconcile
    # Without the word (an older house): the wait ends, nothing is sent.
    async with fm._db() as s:
        await s.execute(text("UPDATE friend_houses_goodbyes SET word_known = FALSE"))
    await goodbye.on_caps(house.them.house_key, ())
    assert await _goodbyes() == []


async def test_r20_a_new_friendship_says_its_caps_at_once_on_both_sides(house, monkeypatch) -> None:  # noqa: F811
    from domovoi.friend_houses import plugin_sender

    woken: list = []
    monkeypatch.setattr(plugin_sender, "wake", woken.append)
    spawned: list = []
    monkeypatch.setattr(fr, "_service", lambda: SimpleNamespace(spawn=lambda c, n: spawned.append(c)))
    fr._caps_soon("fthem")
    fr._caps_soon("fthem", delay=0.0)
    for c in spawned:
        await c
    assert woken == ["fthem", "fthem"]


async def _waiting_notice(house, monkeypatch, *, age_hours: float) -> None:
    """A friend removed before its word came, ``age_hours`` ago."""
    async def say_caps(_h):
        return True

    monkeypatch.setattr(goodbye, "say_caps", say_caps)
    await _proto(None, knows=False)
    assert await _unfriend()
    async with fm._db() as s:
        await s.execute(text(
            "UPDATE friend_houses_goodbyes SET created_at = now() - make_interval(secs => :a), "
            "expires_at = now() - make_interval(secs => :a) + make_interval(hours => :w)"),
            {"a": int(age_hours * 3600), "w": goodbye.WORD_WAIT_HOURS})


async def _call_as_leaving(tmp_path, house, capsys, monkeypatch):
    """The removed house calls with its CAPS and a PING; what the listener
    did (events, and whether the ping was answered)."""
    from domovoi.friend_houses import plugin_wire, service

    peers, _inv = await service._inputs()
    monkeypatch.setattr(service, "_listener_folder", lambda: tmp_path / ("lf" + os.urandom(3).hex()))
    folder = service._write_friend_list(peers, {})
    (folder / fl.HELLO_FILE).write_bytes(fs.Hello(house.us.address_statement(bytes([8]) * 32, int(time.time())),
                                                  b"\x01" * 8).to_bytes())
    state = fl.State(folder, house.us, pq_ok=False)
    server = await asyncio.start_server(lambda r, w: fl.handle(r, w, state), "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    them_hello = fs.Hello(house.them.address_statement(bytes([5]) * 32, int(time.time())), b"\x02" * 8)
    answered = False
    capsys.readouterr()
    async with server:
        try:
            sess = await fs.initiate(*(await asyncio.open_connection("127.0.0.1", port)), keys=house.them,
                                     me=them_hello, friend=fs.Friend(house.us.house_key, house.us.session_key))
            try:
                await sess.send(fs.Kind.CAPS, plugin_wire.encode_caps([]))
                answered = await sess.ping() >= 0
            finally:
                await sess.close()
        except (fs.SessionRefused, ConnectionError, OSError, asyncio.IncompleteReadError):
            answered = False
    events = [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.startswith("{")]
    return answered, events


async def test_r20_after_24_hours_a_waiting_notice_goes_and_the_way_in_closes(
        tmp_path, house, monkeypatch, capsys) -> None:  # noqa: F811
    """Owner 2026-12-08: a notice waits for the removed house's word at
    most 24 hours. After them the row is gone and a CAPS or ping from that
    house is refused at once, even before the retry pass reconciles."""
    await _waiting_notice(house, monkeypatch, age_hours=23.5)
    answered, events = await _call_as_leaving(tmp_path, house, capsys, monkeypatch)
    assert answered and [e["event"] for e in events] == ["caps"]      # within its 24 hours
    async with fm._db() as s:   # an hour later: 24.5 hours since the removal
        await s.execute(text("UPDATE friend_houses_goodbyes SET created_at = created_at - interval '1 hour', "
                             "expires_at = expires_at - interval '1 hour'"))
    # The listener's files still list it (no reconcile yet): refused all the same.
    answered, events = await _call_as_leaving(tmp_path, house, capsys, monkeypatch)
    assert not answered and events == []
    reconciled: list = []

    async def reconcile(*a, **k):
        reconciled.append(1)

    monkeypatch.setattr(goodbye, "_service", lambda: SimpleNamespace(reconcile=reconcile))
    assert await goodbye.end_waits() == 1 and reconciled == [1]
    assert await _goodbyes() == []
    from domovoi.friend_houses import service

    peers, _inv = await service._inputs()
    assert not [p for p in peers if p.house_key == house.them.house_key]   # Tor's key and the entry go


async def test_r20_the_word_at_23_hours_sends_the_notice_with_the_usual_limits(house, monkeypatch) -> None:  # noqa: F811
    from domovoi.friend_houses import plugin_wire

    await _waiting_notice(house, monkeypatch, age_hours=23)
    delivered: list = []

    async def deliver(h=None):
        delivered.append(h)
        return 1

    async def reconcile(*a, **k):
        return None

    monkeypatch.setattr(goodbye, "deliver", deliver)
    monkeypatch.setattr(goodbye, "_service", lambda: SimpleNamespace(reconcile=reconcile))
    await goodbye.on_caps(house.them.house_key, (plugin_wire.FEATURE_UNFRIEND,))
    assert delivered == [house.them.house_key]
    async with fm._db() as s:
        row = (await s.execute(text(
            "SELECT word_known, reach_public IS NULL, expires_at - created_at FROM friend_houses_goodbyes"))).first()
    assert row[0] and row[1] and row[2].days == goodbye.KEEP_DAYS             # the usual seven days now
    assert await goodbye.end_waits() == 0



# ─── Testing r21 ─────────────────────────────────────────────────────────


async def test_r21_both_houses_derive_the_same_tag_from_the_reach_keys() -> None:
    """F-9: the tag no longer rests on the pairing code. Each house holds
    one reach key's public half and the other's private half."""
    from domovoi.friend_houses import tor_config as tc

    asker_gift, accept_gift = tc.ReachKey.generate(), tc.ReachKey.generate()
    a, b = os.urandom(32), os.urandom(32)
    # The accepting house (a): its own gift's public, the asker's private.
    at_a = goodbye.tag_for({"house_key": b, "reach_public": accept_gift.public,
                            "reach_private": asker_gift.private, "code": "111111"}, a)
    at_b = goodbye.tag_for({"house_key": a, "reach_public": asker_gift.public,
                            "reach_private": accept_gift.private, "code": "222222"}, b)
    assert at_a == at_b                                 # codes differ, tags agree


async def test_r21_a_notice_with_a_tag_not_ended_here_is_applied_and_logged(house, caplog) -> None:  # noqa: F811
    """Even if the two houses ever disagree, a notice for this pair is
    applied unless its tag is one of a friendship already ended here; both
    tags are logged (hashed)."""
    import logging

    caplog.set_level(logging.INFO)
    await _proto(4)
    odd = fe.unfriend_body(os.urandom(16))
    env = fe.signed(house.them, kind=fe.KIND_UNFRIEND, to=house.us.house_key, body=odd,
                    epoch=b"\x09" * 8, seq=3, sent_at=int(time.time()))
    assert await goodbye.on_event({"event": "unfriend", "house": house.them.house_key.hex(),
                                   "envelope": env.to_bytes().hex()})
    assert await _friend_row() is None
    assert "tag differs" in caplog.text and "applied" in caplog.text


async def test_r21_four_rapid_friend_and_remove_cycles_end_consistent(house, monkeypatch) -> None:  # noqa: F811
    """Four friendships in a row with the same house, each removed about
    11 s in by the other house: every notice is applied to the friendship
    it ends, a late copy of an earlier one never ends a later one, and both
    sides end consistent (no friend left here)."""
    from domovoi.friend_houses import store
    from domovoi.friend_houses import tor_config as tc

    sent: list = []
    for n in range(4):
        mine, theirs = tc.ReachKey.generate(), tc.ReachKey.generate()
        async with fm._db() as s:
            await s.execute(text("DELETE FROM friend_houses_friends WHERE house_key = :h"),
                            {"h": house.them.house_key})
            await store.insert_friend(
                s, id=f"fc{n}", house_key=house.them.house_key, session_key=house.them.session_key,
                onion_key=bytes([5]) * 32, statement=house.them.address_statement(bytes([5]) * 32, 1).to_bytes(),
                statement_at=1, reach_public=mine.public, reach_private=theirs.private,
                local_name="The Smiths", code=f"{n:06d}", added_by="test")
        # Every earlier notice arrives again first (their acks were lost):
        # none ends this friendship.
        for old in sent:
            assert await goodbye.on_event(old)
            assert await _friend_row_any() is not None, n
        # Removed by them ~11 s in: their tag, from their halves.
        tag = goodbye.tag_for({"house_key": house.us.house_key, "reach_public": theirs.public,
                               "reach_private": mine.private, "code": f"{n + 7:06d}"}, house.them.house_key)
        env = goodbye.notice_envelope(house.them, to=house.us.house_key, epoch=b"\x09" * 8, seq=10 + n, tag=tag)
        ev = {"event": "unfriend", "house": house.them.house_key.hex(), "envelope": env.to_bytes().hex()}
        assert await goodbye.on_event(ev)
        assert await _friend_row_any() is None, n
        sent.append(ev)


async def _friend_row_any():
    async with fm._db() as s:
        return (await s.execute(text("SELECT id FROM friend_houses_friends"))).first()


async def test_r21_removal_returns_at_once_and_the_notice_goes_in_the_background(house, monkeypatch) -> None:  # noqa: F811
    """F-10: an unreachable friend kept the removal waiting ~2 minutes."""
    await _proto(4)
    spawned: list = []
    monkeypatch.setattr(fr, "_service", lambda: SimpleNamespace(
        reconcile=lambda *a, **k: asyncio.sleep(0), spawn=lambda c, n: spawned.append((n, c))))

    async def never(*a, **k):
        raise AssertionError("not called inline")

    monkeypatch.setattr(goodbye, "send_now", lambda h: never())
    t0 = time.monotonic()
    assert await fr.unfriend("fthem")
    assert time.monotonic() - t0 < 5 and await _friend_row() is None
    assert [n for n, _ in spawned] == ["friend-houses-reconcile-after-removal", "friend-houses-goodbye-send"]
    for _, c in spawned:
        c.close()


async def test_r21_the_word_wait_sweep_runs_every_minute() -> None:
    from domovoi.friend_houses import service

    assert service.WORD_WAIT_SWEEP_SEC <= 60


async def test_r21_a_write_for_a_friend_removed_meanwhile_ends_quietly(house, caplog) -> None:  # noqa: F811
    """F-11: the plugin mail sender's dial note for a friend removed while it
    dialed raised a ForeignKeyViolation traceback."""
    import logging

    from domovoi.friend_houses import plugin_sender, store

    caplog.set_level(logging.INFO)
    sender = plugin_sender._Sender("gone-friend")
    with pytest.raises(Exception) as err:
        await sender._note_dial()
    assert store.friend_gone(err.value)
    assert await store.quiet_if_gone(sender._note_dial()) is None
    assert "Traceback" not in caplog.text



# ─── Testing r22 ─────────────────────────────────────────────────────────


async def test_r22_a_house_that_speaks_the_hybrid_handshake_gets_the_notice_without_a_caps(house) -> None:  # noqa: F811
    """Removed in the friendship's first seconds, before its CAPS came: a
    house with a v2 statement (every 1.6.0 that speaks DFH2) reads the
    notice, so it is sent at once rather than waiting for a word."""
    await _proto(None, knows=False)
    async with fm._db() as s:
        await s.execute(text("UPDATE friend_houses_friends SET statement_version = 2 WHERE id = 'fthem'"))
    assert await goodbye.queue("fthem") is True
    attempts, sent_once, word, leaving, _later = await _goodbye_row()
    assert word and not leaving


async def test_r22_a_caps_from_a_friend_is_answered_when_ours_is_old(house, monkeypatch) -> None:  # noqa: F811
    """The house that removed this one sends its CAPS to learn this house's
    word; this house answers even though it heard that word before."""
    from domovoi.friend_houses import plugin_mail, plugin_sender, plugin_wire

    monkeypatch.setattr(plugin_sender, "wake", lambda f: None)
    async with fm._db() as s:
        await s.execute(text("UPDATE friend_houses_friends SET peer_proto = 3, peer_caps = :c, caps_needed = FALSE, "
                             "caps_sent_at = now() - interval '11 minutes' WHERE id = 'fthem'"),
                        {"c": [plugin_wire.FEATURE_UNFRIEND]})
    await plugin_mail.on_caps(house.them.house_key, 3, (plugin_wire.FEATURE_UNFRIEND,), b"\x07" * 8)
    async with fm._db() as s:
        assert (await s.execute(text("SELECT caps_needed FROM friend_houses_friends WHERE id = 'fthem'"))).scalar()


async def test_r22_a_new_request_from_a_one_sided_friend_is_listed_beside_it(
        tmp_path, house, monkeypatch) -> None:  # noqa: F811
    """The removed house never heard (its notice was lost) and still counts
    the other as a friend; that house now asks again on a fresh friend file:
    a new pairing, a new code. The core never ends the friendship on the
    listener's word (R8M-STRANGER-3): the request is listed beside the friend
    and the file stays open; the admin's accept replaces the old friendship.
    An identical resend (same code) is still dropped."""
    from domovoi.friend_houses import store

    async with fm._db() as s:
        await s.execute(text(
            "INSERT INTO friend_houses_invites (id, expires_at) VALUES ('a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1', now() + interval '1 day')"))
    statement = house.them.address_statement(bytes([5]) * 32, int(time.time()))
    event = {"invite": "a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1", "statement": statement.to_bytes().hex(), "reach_private": (b"\x09" * 32).hex(),
             "code": "765432", "name": "The Smiths"}
    await fr.on_request(event)
    async with fm._db() as s:
        old = await store.friend_by_house(s, house.them.house_key)
        assert old is not None                                  # the friend is NOT dropped on the event alone
        assert await store.invite_open(s, "a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1")  # nor the file used up
        req = await store.request_by_house(s, "in", house.them.house_key)
    assert req is not None and req["code"] == "765432"
    # The same pairing again (same code): dropped.
    await fr.on_request(event)
    async with fm._db() as s:
        assert (await s.execute(text("SELECT count(*) FROM friend_houses_requests WHERE direction = 'in'"))).scalar() == 1


async def test_r8m_stranger_3_a_forged_request_cannot_end_a_friendship_or_use_a_file(house) -> None:  # noqa: F811
    """What a taken-over listener can send: a friend's own statement, an open
    file's id and any code. Nothing is removed, nothing used up."""
    from domovoi.friend_houses import store

    async with fm._db() as s:
        await s.execute(text(
            "INSERT INTO friend_houses_invites (id, expires_at) VALUES ('c3c3c3c3c3c3c3c3c3c3c3c3c3c3c3c3', now() + interval '1 day')"))
        before = await store.friend_by_house(s, house.them.house_key)
    statement = house.them.address_statement(bytes([5]) * 32, int(time.time()))
    for code in ("111111", "222222", "333333"):
        await fr.on_request({"invite": "c3c3c3c3c3c3c3c3c3c3c3c3c3c3c3c3", "statement": statement.to_bytes().hex(),
                             "reach_private": (b"\x09" * 32).hex(), "code": code, "name": "x"})
    async with fm._db() as s:
        after = await store.friend_by_house(s, house.them.house_key)
        assert after is not None and after.id == before.id
        assert await store.invite_open(s, "c3c3c3c3c3c3c3c3c3c3c3c3c3c3c3c3")


async def test_r8m_stranger_3_a_request_naming_this_houses_own_key_is_dropped(house) -> None:  # noqa: F811
    from domovoi.friend_houses import store

    own = fid.load()
    async with fm._db() as s:
        await s.execute(text(
            "INSERT INTO friend_houses_invites (id, expires_at) VALUES ('d4d4d4d4d4d4d4d4d4d4d4d4d4d4d4d4', now() + interval '1 day')"))
    statement = own.address_statement(bytes([5]) * 32, int(time.time()))
    await fr.on_request({"invite": "d4d4d4d4d4d4d4d4d4d4d4d4d4d4d4d4", "statement": statement.to_bytes().hex(),
                         "reach_private": (b"\x09" * 32).hex(), "code": "123456", "name": "me"})
    async with fm._db() as s:
        assert await store.request_by_house(s, "in", own.house_key) is None
        assert await store.invite_open(s, "d4d4d4d4d4d4d4d4d4d4d4d4d4d4d4d4")


async def test_r22_a_request_with_the_friendships_own_code_is_a_repeat(house) -> None:  # noqa: F811
    from domovoi.friend_houses import store

    async with fm._db() as s:
        await s.execute(text(
            "INSERT INTO friend_houses_invites (id, expires_at) VALUES ('b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2', now() + interval '1 day')"))
    statement = house.them.address_statement(bytes([5]) * 32, int(time.time()))
    await fr.on_request({"invite": "b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2", "statement": statement.to_bytes().hex(),
                         "reach_private": (b"\x09" * 32).hex(), "code": "1234", "name": "The Smiths"})
    async with fm._db() as s:
        assert await store.friend_by_house(s, house.them.house_key) is not None



# ─── Testing r23 ─────────────────────────────────────────────────────────


async def _a_notice(house, **cols) -> None:
    async with fm._db() as s:
        await s.execute(text("DELETE FROM friend_houses_goodbyes"))
        await s.execute(text(
            "INSERT INTO friend_houses_goodbyes (house_key, friend_name, session_key, onion_key, msg_id, envelope) "
            "VALUES (:h, 'x', :k, :k, :m, '\\x00')"),
            {"h": house.them.house_key, "k": house.them.session_key, "m": secrets.token_bytes(16)})
        for col, val in cols.items():
            await s.execute(text(f"UPDATE friend_houses_goodbyes SET {col} = :v"), {"v": val})


@pytest.mark.parametrize("error", [fc.Unreachable("onion descriptor not found"),
                                   fs.ClosedBeforeAnswer("the stream closed before message 2"),
                                   fs.SessionRefused("this house isn't ready for DFH2 yet")],
                         ids=["unreachable", "refused", "our-own"])
@pytest.mark.parametrize("sent_once", [False, True])
async def test_a_notice_is_tried_for_its_whole_seven_days(house, monkeypatch, error, sent_once) -> None:  # noqa: F811
    """However often it fails (it was dropped after 3 or 6 tries, about 40
    minutes). Refused after it once went out still counts as applied."""
    async def failing(*a, **k):
        raise error

    monkeypatch.setattr(fc, "open_session", failing)
    await _a_notice(house, sent_once=sent_once)
    applied = sent_once and isinstance(error, fs.ClosedBeforeAnswer)
    for _ in range(60):
        async with fm._db() as s:
            await s.execute(text("UPDATE friend_houses_goodbyes SET next_at = now()"))
        await goodbye.deliver()
    assert (await _goodbyes() == []) is applied
    async with fm._db() as s:
        await s.execute(text("UPDATE friend_houses_goodbyes SET expires_at = now() - interval '1 second'"))
    await goodbye.deliver()
    assert await _goodbyes() == []


async def test_r23_a_first_try_that_failed_goes_again_at_30_then_90_seconds(house, monkeypatch) -> None:  # noqa: F811
    async def slow(*a, **k):
        raise fc.Unreachable("timed out reaching the friend house")

    monkeypatch.setattr(fc, "open_session", slow)
    await _a_notice(house)
    waits = []
    for _ in range(3):
        async with fm._db() as s:
            await s.execute(text("UPDATE friend_houses_goodbyes SET next_at = now()"))
        await goodbye.deliver()
        async with fm._db() as s:
            waits.append(int((await s.execute(text(
                "SELECT extract(epoch FROM next_at - now()) FROM friend_houses_goodbyes"))).scalar()))
    assert 25 <= waits[0] <= 30 and 85 <= waits[1] <= 90 and 295 <= waits[2] <= 300


async def test_r23_the_seven_day_expiry_is_logged_and_withdraws_the_key(house, monkeypatch, caplog) -> None:  # noqa: F811
    import logging

    caplog.set_level(logging.INFO)
    reconciled: list = []

    async def reconcile(*a, **k):
        reconciled.append(1)

    monkeypatch.setattr(goodbye, "_service", lambda: SimpleNamespace(reconcile=reconcile))
    await _a_notice(house)
    async with fm._db() as s:
        await s.execute(text("UPDATE friend_houses_goodbyes SET expires_at = now() - interval '1 minute'"))
    await goodbye.deliver()
    assert await _goodbyes() == [] and reconciled == [1]
    assert "never delivered in seven days" in caplog.text


# ─── Testing r24 ─────────────────────────────────────────────────────────


