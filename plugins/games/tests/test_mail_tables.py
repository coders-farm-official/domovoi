"""Tables played by mail (correspondence): kept as a seed plus an event log
and rebuilt by replaying it; several tables per player; "your move".
Also the two-house version, and the store against a real database."""

from __future__ import annotations

import json
import os
import random
import sys
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from domovoi_plugin_games.hub import TURN_SEC_MAIL, Hub
from domovoi_plugin_games.link.link import Link

sys.path.insert(0, str(Path(__file__).parents[2] / "cards"))
from domovoi_plugin_cards.games import CardGames  # noqa: E402
from test_online import HA, HB, End, pump  # noqa: E402


class FakeStore:
    def __init__(self):
        self.tables: dict[str, dict] = {}
        self.guests: dict[tuple, dict] = {}

    def save_table(self, code, data):
        self.tables[code] = json.loads(json.dumps(data))      # as JSON would keep it

    def drop_table(self, code):
        self.tables.pop(code, None)

    def save_guest(self, house, code, data):
        self.guests[(house, code)] = json.loads(json.dumps(data))

    def drop_guest(self, house, code):
        self.guests.pop((house, code), None)


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def hub(store, seed=5, wall=None):
    return Hub(lambda: CardGames().game_types(), rng=random.Random(seed), store=store,
               clock=Clock(), wall=wall or Clock(1_700_000_000.0))


def player(h, pid, name):
    conn = h.connect()
    h.receive(conn, {"t": "hello", "profile": {"id": pid, "name": name}, "key": f"key-of-{pid}"})
    return conn


def drain(conn):
    out = []
    while not conn.outbox.empty():
        out.append(conn.outbox.get_nowait())
    return out


def last(conn, t):
    msgs = [m for m in drain(conn) if m["t"] == t]
    assert msgs, f"no {t!r}"
    return msgs[-1]


# ── one house ───────────────────────────────────────────────────────────
@pytest.mark.parametrize("turns", [12, 80])       # resign mid-game, and after the end
def test_a_mail_table_is_rebuilt_exactly_from_its_log(turns):
    store = FakeStore()
    h = hub(store)
    a, b = player(h, "p-alex-0001", "Alex"), player(h, "p-sam-00001", "Sam")
    h.receive(a, {"t": "create", "game": "gofish", "mode": "mail", "options": {"bots": 2}})
    code = last(a, "room")["room"]["code"]
    h.receive(b, {"t": "join", "code": code})
    h.receive(a, {"t": "start"})
    room = h.rooms[code]
    rng = random.Random(1)
    for _ in range(turns):                     # people and computer players take turns
        eng = room.session.engine
        if eng.finished:
            break
        cur = eng.current
        if cur.bot:
            room.session._next = 0.0
            h.tick()
        else:
            target = rng.choice([s.id for s in eng.seats if s is not cur and s.hand])
            conn = a if cur.id == "p-alex-0001" else b
            h.receive(conn, {"t": "act", "kind": "ask", "target": target, "rank": cur.hand[0].rank})
    h._leave_room("p-sam-00001", room)         # Sam resigns: a computer plays on
    saved = store.tables[code]
    assert int(saved["seed"]) == room.seed and any(e[0] == "tick" for e in saved["events"])
    assert [x["id"] for x in saved["seats"]] == ["p-alex-0001", "p-sam-00001"]   # Sam keeps the seat
    assert saved["resigned"] == ["p-sam-00001"]
    assert turns == 80 or not room.session.engine.finished

    fresh = hub(FakeStore())
    assert fresh.restore_table(code, saved)
    again = fresh.rooms[code]
    assert again.session.view("p-alex-0001") == room.session.view("p-alex-0001")
    assert again.mode == "mail" and again.seats == room.seats


def test_several_tables_and_your_move():
    store = FakeStore()
    h = hub(store)
    a, b = player(h, "p-alex-0001", "Alex"), player(h, "p-sam-00001", "Sam")
    codes = []
    for game in ("countdown", "spades"):
        h.receive(a, {"t": "create", "game": game, "mode": "mail"})
        codes.append(last(a, "room")["room"]["code"])
        h.receive(b, {"t": "join", "code": codes[-1]})
        h.receive(a, {"t": "start"})
        h.receive(a, {"t": "back"})                        # step away: the table stays
    tables = {t["where"]: t for t in h.tables_for("p-alex-0001")}
    assert set(tables) == set(codes)
    assert tables[codes[0]]["your_move"] is True           # Alex opens Countdown
    assert "p-alex-0001" not in h.seat_of
    h.receive(a, {"t": "open", "where": codes[0]})
    assert h.seat_of["p-alex-0001"] == codes[0]
    h.receive(a, {"t": "act", "kind": "draw"})
    assert not {t["where"]: t for t in h.tables_for("p-alex-0001")}[codes[0]]["your_move"] or \
        h.rooms[codes[0]].session.awaiting() == "p-alex-0001"


def test_creating_another_table_doesnt_leave_a_mail_one():
    h = hub(FakeStore())
    a = player(h, "p-alex-0001", "Alex")
    h.receive(a, {"t": "create", "game": "countdown", "mode": "mail"})
    first = last(a, "room")["room"]["code"]
    h.receive(a, {"t": "create", "game": "gofish"})
    assert first in h.rooms and "p-alex-0001" in h.rooms[first].seats


def test_only_online_games_go_by_mail():
    from domovoi_plugin_games.hub import Hub as H

    class Toy:
        id, name, plugin, min_players, max_players = "toy", "Toy", "t", 1, 2

        def create(self, *a):
            raise AssertionError

    h = H(lambda: [Toy()], store=FakeStore())
    a = player(h, "p-alex-0001", "Alex")
    h.receive(a, {"t": "create", "game": "toy", "mode": "mail"})
    assert "can't be played by mail" in last(a, "error")["message"]


def test_two_quiet_days_on_your_turn_bring_a_computer():
    wall = Clock(1_700_000_000.0)
    h = hub(FakeStore(), wall=wall)
    a, b = player(h, "p-alex-0001", "Alex"), player(h, "p-sam-00001", "Sam")
    h.receive(a, {"t": "create", "game": "spades", "mode": "mail"})
    code = last(a, "room")["room"]["code"]
    h.receive(b, {"t": "join", "code": code})
    h.receive(a, {"t": "start"})
    room = h.rooms[code]
    who = room.session.awaiting()
    wall.t += TURN_SEC_MAIL - 60
    h.tick()
    assert who not in room.afk
    wall.t += 120
    h.tick()
    assert who in room.afk and room.events[-1] == ["left", who]


def test_a_finished_mail_table_goes_after_a_few_days():
    wall = Clock(1_700_000_000.0)
    store = FakeStore()
    h = hub(store, wall=wall)
    a = player(h, "p-alex-0001", "Alex")
    h.receive(a, {"t": "create", "game": "spades", "mode": "mail"})
    code = last(a, "room")["room"]["code"]
    h.receive(a, {"t": "start"})
    room = h.rooms[code]
    room.session.engine.finished = True
    h.tick()                         # the tick after it ends sends the final views (0.1.11)
    assert code in h.rooms
    wall.t += 4 * 86_400
    h.tick()
    assert code not in h.rooms and code not in store.tables


# ── two houses ──────────────────────────────────────────────────────────
class House:
    def __init__(self, end, store):
        self.clock = Clock()
        self.store = store
        self.hub = Hub(lambda: CardGames().game_types(), rng=random.Random(7), clock=self.clock,
                       wall=self.clock, store=store)
        self.end = end
        self.link = Link(self.hub, end, clock=self.clock, store=store)
        end.link = self.link
        self.hub.attach_link(self.link)


@pytest.fixture
async def houses():
    ea = End(HA, [{"house_id": HB, "name": "Sam's House", "online": True, "has_plugin": True}])
    eb = End(HB, [{"house_id": HA, "name": "Alex's House", "online": True, "has_plugin": True}])
    ea.peer, eb.peer = eb, ea
    a, b = House(ea, FakeStore()), House(eb, FakeStore())
    await a.link.refresh_friends()
    await b.link.refresh_friends()
    await pump(a, b)
    return a, b


async def test_a_friends_mail_table_survives_both_houses_restarting(houses):
    a, b = houses
    alex, sam = player(a.hub, "p-alex-0001", "Alex"), player(b.hub, "p-sam-00001", "Sam")
    a.hub.receive(alex, {"t": "create", "game": "countdown", "mode": "mail"})
    a.hub.receive(alex, {"t": "invite", "house": HB})
    await pump(a, b)
    inv = last(sam, "invites")["invites"][0]
    assert inv["mode"] == "mail"
    b.hub.receive(sam, {"t": "accept_invite", "house": HA, "invite": inv["invite"]})
    await pump(a, b)
    a.hub.receive(alex, {"t": "start"})
    await pump(a, b)
    a.hub.receive(alex, {"t": "act", "kind": "draw"})
    await pump(a, b)
    code = next(iter(a.hub.rooms))
    b.hub.receive(sam, {"t": "back"})
    yours = b.hub.tables_for("p-sam-00001")
    assert len(yours) == 1 and yours[0]["with"] == "Alex's House"
    turn_is_sams = a.hub.rooms[code].session.awaiting() == HB + "|p-sam-00001"
    assert yours[0]["your_move"] is turn_is_sams

    # Both houses restart: the tables come back from their stores.
    a2 = House(a.end, a.store)
    for c, row in a.store.tables.items():
        assert a2.hub.restore_table(c, row)
    b2 = House(b.end, b.store)
    for (house, c), data in b.store.guests.items():
        b2.link.restore_guest(house, c, data)
    a2.end.link, b2.end.link = a2.link, b2.link
    a2.link.friends, b2.link.friends = a.link.friends, b.link.friends
    assert a2.hub.rooms[code].session.view("p-alex-0001") == a.hub.rooms[code].session.view("p-alex-0001")

    sam2 = player(b2.hub, "p-sam-00001", "Sam")
    assert [t["where"] for t in last(sam2, "welcome")["tables"]] == [f"@{HA}|{code}"]
    b2.hub.receive(sam2, {"t": "open", "where": f"@{HA}|{code}"})
    msgs = drain(sam2)
    assert any(m["t"] == "room" for m in msgs) and any(m["t"] == "view" for m in msgs)
    if turn_is_sams:
        b2.hub.receive(sam2, {"t": "act", "kind": "draw"})
        await pump(a2, b2)
        assert a2.hub.rooms[code].session.awaiting() != HB + "|p-sam-00001" or \
            a2.hub.rooms[code].session.game.phase == "place_king"


# ── the store against a real database ───────────────────────────────────
DB = os.environ.get("TEST_DATABASE_URL")


@pytest.mark.skipif(not DB or not DB.rsplit("/", 1)[-1].endswith("_test"), reason="needs a *_test database")
async def test_the_store_saves_and_loads():
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    from domovoi_plugin_games.store import TableStore

    engine = create_async_engine(DB)
    schema = f"games_t_{uuid.uuid4().hex[:8]}"
    sql = (Path(__file__).parents[1] / "migrations" / "V001__mail_tables.sql").read_text()
    sql = "\n".join(line.split("--", 1)[0] for line in sql.splitlines())
    async with engine.begin() as conn:
        await conn.execute(text(f"CREATE SCHEMA {schema}"))
        await conn.execute(text(f"SET search_path = {schema}"))
        for stmt in sql.split(";"):
            if stmt.strip():
                await conn.execute(text(stmt))

    @asynccontextmanager
    async def scope():
        async with engine.connect() as conn:
            async with AsyncSession(bind=conn) as s:
                await s.execute(text(f"SET search_path = {schema}, public"))
                yield s
                await s.commit()

    try:
        st = TableStore(scope)
        st.save_table("ABCD", {"seed": 1, "events": []})
        st.save_table("ABCD", {"seed": 2, "events": [["tick"]]})     # newest wins
        st.save_guest(HA, "WXYZ", {"players": ["p"]})
        st.save_table("GONE", {"seed": 3})
        st.drop_table("GONE")
        await st.flush()
        tables, guests = await st.load()
        assert tables == [("ABCD", {"seed": 2, "events": [["tick"]]})]
        assert guests == [(HA, "WXYZ", {"players": ["p"]})]
        await st.stop()
    finally:
        async with engine.begin() as conn:
            await conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        await engine.dispose()


# ── a deal made before 0.1.15, checked after the guest updates ──────────
@pytest.mark.parametrize(("host_formula", "saved_field", "ok"), [
    (1, False, True),     # dealt before the update, saved without seed_v: the old formula
    (2, True, True),      # a new table: the new formula
    (2, False, False),    # a seed that isn't the one the old formula promised: caught
    (1, True, False),     # ... and the other way round
])
async def test_a_mail_deal_is_checked_with_the_formula_it_was_dealt_with(
        houses, monkeypatch, host_formula, saved_field, ok):
    from domovoi_plugin_games.link import link as link_mod

    a, b = houses
    real = link_mod.derive_seed
    monkeypatch.setattr(link_mod, "derive_seed",
                        lambda host, guests, version=2: real(host, guests, host_formula))
    alex, sam = player(a.hub, "p-alex-0001", "Alex"), player(b.hub, "p-sam-00001", "Sam")
    a.hub.receive(alex, {"t": "create", "game": "spades", "mode": "mail"})
    a.hub.receive(alex, {"t": "invite", "house": HB})
    await pump(a, b)
    inv = last(sam, "invites")["invites"][0]
    b.hub.receive(sam, {"t": "accept_invite", "house": HA, "invite": inv["invite"]})
    await pump(a, b)
    a.hub.receive(alex, {"t": "start"})
    await pump(a, b)                                     # commit, reveal, deal
    monkeypatch.setattr(link_mod, "derive_seed", real)   # the guest house updates
    code = next(iter(a.hub.rooms))
    room = a.hub.rooms[code]
    assert room.seed == real(room.deal["secret"], room.deal["secrets"], host_formula)
    assert (room.seed < 1 << 30) is (host_formula == 1)

    (key, row), = b.store.guests.items()
    assert row["seed_v"] == 2                            # what 0.1.15 saves
    if not saved_field:
        del row["seed_v"]                                # a row saved by 0.1.14
    b2 = House(b.end, b.store)
    b2.link.restore_guest(key[0], key[1], row)
    b.end.link = b2.link
    b2.link.friends = b.link.friends
    assert b2.link.guest[key].seed_v == (2 if saved_field else 1)
    sam2 = player(b2.hub, "p-sam-00001", "Sam")
    b2.hub.receive(sam2, {"t": "open", "where": f"@{HA}|{code}"})
    drain(sam2)
    a.link.reveal_deal(room)                             # as at the game's end
    await pump(a, b2)
    assert last(sam2, "deal_check")["ok"] is ok


def test_derive_seed_keeps_the_old_formula_for_checks_only():
    from domovoi_plugin_games.link.link import SEED_V, derive_seed

    host, guests = bytes(range(32)), [bytes(32)]
    old, new = derive_seed(host, guests, 1), derive_seed(host, guests)
    assert SEED_V == 2 and new == derive_seed(host, guests, 2)
    assert old < 1 << 30 and old == (new >> 96) % (1 << 30) and new.bit_length() > 100


async def test_a_rematch_dealt_by_a_host_still_on_proto_1_is_checked_with_the_old_formula(
        houses, monkeypatch):
    from domovoi_plugin_games.link import link as link_mod

    a, b = houses
    real = link_mod.derive_seed
    alex, sam = player(a.hub, "p-alex-0001", "Alex"), player(b.hub, "p-sam-00001", "Sam")
    a.hub.receive(alex, {"t": "create", "game": "spades", "mode": "mail"})
    a.hub.receive(alex, {"t": "invite", "house": HB})
    await pump(a, b)
    inv = last(sam, "invites")["invites"][0]
    b.hub.receive(sam, {"t": "accept_invite", "house": HA, "invite": inv["invite"]})
    await pump(a, b)
    # The table was made before the update; the host never updated.
    b.link.peers[HA]["proto"] = [1]

    def old_host_finish(room):                           # 0.1.14's _finish_deal
        d, room.dealing = room.dealing, None
        theirs = sorted(d["got"].values())
        room.deal = {"secret": d["secret"], "secrets": theirs}
        a.hub.finish_start(room, real(d["secret"], theirs, 1))

    monkeypatch.setattr(a.link, "_finish_deal", old_host_finish)
    a.hub.receive(alex, {"t": "start"})
    await pump(a, b)
    (key, row), = b.store.guests.items()
    assert row["seed_v"] == 1 and b.link.guest[key].seed_v == 1
    b.hub.receive(sam, {"t": "open", "where": f"@{HA}|{next(iter(a.hub.rooms))}"})
    drain(sam)
    a.link.reveal_deal(next(iter(a.hub.rooms.values())))
    await pump(a, b)
    assert last(sam, "deal_check")["ok"] is True
