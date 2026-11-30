"""Security review round 7 (R7-PLG-1..4): the games hub's bounds on tables
and invites, the shapes it accepts from a friend house, and a player's key."""

from __future__ import annotations

import random
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from domovoi import plugin_http
from domovoi.tests.auth_testkit import install_fake_db

from domovoi_plugin_games import hub as hubmod
from domovoi_plugin_games.core import build_router
from domovoi_plugin_games.hub import Hub
from domovoi_plugin_games.link.link import INVITE_MAIL_SEC, INVITES_PER_HOUSE, GuestTable, Link

sys.path.insert(0, str(Path(__file__).parents[2] / "cards"))
from domovoi_plugin_cards.games import CardGames  # noqa: E402
from test_mail_tables import FakeStore  # noqa: E402

HOUSE = "f" * 32


class Clock:
    def __init__(self, t: float = 1_000_000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def make_hub(store=None, wall=None) -> Hub:
    return Hub(lambda: CardGames().game_types(), rng=random.Random(3), store=store,
               clock=Clock(), wall=wall or Clock(1_700_000_000.0))


def drain(conn) -> list[dict]:
    out = []
    while not conn.outbox.empty():
        out.append(conn.outbox.get_nowait())
    return out


def errors(conn) -> list[dict]:
    return [m for m in drain(conn) if m["t"] == "error"]


def player(h: Hub, pid: str, *, key: str | None = None, source: str | None = None):
    conn = h.connect(source=source)
    msg = {"t": "hello", "profile": {"id": pid, "name": pid[:8]}}
    msg["key"] = key if key is not None else f"key-of-{pid}"
    h.receive(conn, msg)
    return conn


def mail_create(h: Hub, conn) -> None:
    h.receive(conn, {"t": "create", "game": "spades", "mode": "mail"})


# ── R7-PLG-1: tables are bounded and swept ──────────────────────────
def test_one_player_hosts_a_bounded_number_of_mail_tables() -> None:
    h = make_hub()
    alex = player(h, "p-alex-0001")
    for _ in range(hubmod.MAIL_TABLES_PER_PLAYER):
        mail_create(h, alex)
    assert len(h.rooms) == hubmod.MAIL_TABLES_PER_PLAYER
    drain(alex)
    mail_create(h, alex)
    assert len(h.rooms) == hubmod.MAIL_TABLES_PER_PLAYER
    assert "by-mail tables going" in errors(alex)[-1]["message"]


def test_one_device_opens_a_bounded_number_of_mail_tables_whatever_ids_it_uses() -> None:
    h = make_hub()
    made = 0
    for n in range(hubmod.MAIL_TABLES_PER_SOURCE + 4):
        conn = player(h, f"p-flood-{n:04d}", source="192.168.1.50")
        mail_create(h, conn)
        mail_create(h, conn)
        made = len(h.rooms)
    assert made == hubmod.MAIL_TABLES_PER_SOURCE
    other = player(h, "p-sam-00001", source="192.168.1.51")
    mail_create(h, other)
    assert len(h.rooms) == hubmod.MAIL_TABLES_PER_SOURCE + 1


def test_the_hub_holds_a_bounded_number_of_tables(monkeypatch) -> None:
    monkeypatch.setattr(hubmod, "ROOMS_MAX", 5)
    h = make_hub()
    conns = [player(h, f"p-many-{n:04d}") for n in range(7)]
    for c in conns:
        h.receive(c, {"t": "create", "game": "spades"})
    assert len(h.rooms) == 5
    assert "too many tables" in errors(conns[-1])[-1]["message"]
    # a player at a live table can still make a new one: theirs is left
    h.receive(conns[0], {"t": "create", "game": "gofish"})
    assert len(h.rooms) == 5 and not errors(conns[0])


def test_a_full_code_space_is_an_error_not_a_hang(monkeypatch) -> None:
    h = make_hub()
    monkeypatch.setattr(hubmod, "CODE_ALPHABET", "B")      # one possible code
    a, b = player(h, "p-alex-0001"), player(h, "p-sam-00001")
    h.receive(a, {"t": "create", "game": "spades"})
    h.receive(b, {"t": "create", "game": "spades"})
    assert len(h.rooms) == 1
    assert "too many tables" in errors(b)[-1]["message"]


def test_a_mail_table_nobody_started_is_swept_after_a_day() -> None:
    store, wall = FakeStore(), Clock(1_700_000_000.0)
    h = make_hub(store, wall)
    alex = player(h, "p-alex-0001")
    mail_create(h, alex)
    code = next(iter(h.rooms))
    h.receive(alex, {"t": "back"})               # not looking at it
    wall.t += hubmod.MAIL_LOBBY_SEC - 10
    h.tick()
    assert code in h.rooms                       # not yet
    wall.t += 20
    h.tick()
    assert code not in h.rooms and code not in store.tables


def test_a_mail_lobby_someone_is_looking_at_stays() -> None:
    wall = Clock(1_700_000_000.0)
    h = make_hub(FakeStore(), wall)
    alex = player(h, "p-alex-0001")
    mail_create(h, alex)
    wall.t += hubmod.MAIL_LOBBY_SEC * 3
    h.tick()
    assert len(h.rooms) == 1
    h.disconnect(alex)
    h.tick()
    assert not h.rooms


def test_a_started_mail_table_is_never_swept_as_a_lobby() -> None:
    wall = Clock(1_700_000_000.0)
    h = make_hub(FakeStore(), wall)
    a, b = player(h, "p-alex-0001"), player(h, "p-sam-00001")
    h.receive(a, {"t": "create", "game": "gofish", "mode": "mail"})
    code = next(iter(h.rooms))
    h.receive(b, {"t": "join", "code": code})
    h.receive(a, {"t": "start"})
    h.disconnect(a)
    h.disconnect(b)
    wall.t += hubmod.MAIL_LOBBY_SEC * 3
    h.tick()
    assert code in h.rooms


def test_a_connection_that_stops_reading_is_cut_off(monkeypatch) -> None:
    monkeypatch.setattr(hubmod, "OUTBOX_MAX", 4)
    h = make_hub()
    slow = player(h, "p-slow-0001")
    busy = player(h, "p-busy-0001")
    for _ in range(6):
        h.receive(busy, {"t": "create", "game": "spades"})   # each one broadcasts the room list
        drain(busy)
    assert slow.dead and slow.outbox.qsize() <= 4
    assert not busy.dead


SLUG = "games"
TOKEN = "household-token"


def _client(monkeypatch, *, admin: bool):
    install_fake_db(monkeypatch, admin=admin, sessions={"admin"} if admin else set(), device_token=TOKEN)
    for d in (plugin_http._mounted, plugin_http._plugin_enabled, plugin_http._open_sockets):
        d.pop(SLUG, None)
    app = FastAPI()
    plugin_http.mount_plugin_router(app, SLUG, build_router(Hub(lambda: [])))
    return TestClient(app)


def _cleanup():
    for d in (plugin_http._mounted, plugin_http._plugin_enabled, plugin_http._open_sockets):
        d.pop(SLUG, None)


def test_before_setup_the_socket_still_needs_the_household_token(monkeypatch) -> None:
    client = _client(monkeypatch, admin=False)
    try:
        with pytest.raises(WebSocketDisconnect) as exc:
            with client.websocket_connect(f"/v1/plugins/{SLUG}/live") as ws:
                ws.send_text('{"t":"hello","profile":{"id":"player-0001","name":"Alex"}}')
                ws.receive_json()
        assert exc.value.code == 1008
        with client.websocket_connect(f"/v1/plugins/{SLUG}/live?token={TOKEN}") as ws:
            ws.send_text('{"t":"hello","profile":{"id":"player-0001","name":"Alex"}}')
            assert ws.receive_json()["t"] == "welcome"
    finally:
        _cleanup()


# ── R7-PLG-2: a friend's odd shapes never lock a player out ─────────
def _guest_link(h: Hub) -> Link:
    link = Link(h, transport=None, clock=Clock(1_700_000_000.0))
    h.attach_link(link)
    return link


INFO = {"game": {"id": "spades", "name": "Spades", "plugin": "cards", "min_players": 2, "max_players": 4},
        "host": "p-host-0001", "state": "playing", "mode": "mail",
        "players": [{"id": "p-host-0001", "name": "Host"}, {"id": f"{HOUSE}|p-alex-0001", "name": "Alex", "mine": True}]}


def test_a_view_that_is_not_an_object_is_dropped() -> None:
    h = make_hub()
    link = _guest_link(h)
    t = GuestTable(HOUSE, "BCDF", "mail", {"p-alex-0001"})
    link.guest[(HOUSE, "BCDF")] = t
    link._dispatch(HOUSE, {"t": "room", "room": "BCDF", "n": 1, "info": INFO})
    link._dispatch(HOUSE, {"t": "view", "room": "BCDF", "player": "p-alex-0001", "n": 2, "view": [0]})
    assert "p-alex-0001" not in t.views
    alex = player(h, "p-alex-0001")
    welcome = [m for m in drain(alex) if m["t"] == "welcome"][0]
    assert [x["where"] for x in welcome["tables"]] == [f"@{HOUSE}|BCDF"]


def test_a_bad_stored_friend_table_cannot_break_hello() -> None:
    h = make_hub()
    link = _guest_link(h)
    link.restore_guest(HOUSE, "BCDF", {"mode": "mail", "players": ["p-alex-0001"], "info": INFO,
                                       "views": {"p-alex-0001": [0]}, "first": {"p-alex-0001": "x"}})
    link.restore_guest(HOUSE, "GHJK", {"mode": "mail", "players": ["p-alex-0001"],
                                       "info": {"game": [1], "players": 7}, "views": {}})
    alex = player(h, "p-alex-0001")
    welcome = [m for m in drain(alex) if m["t"] == "welcome"][0]
    assert [x["where"] for x in welcome["tables"]] == [f"@{HOUSE}|BCDF"]


def test_a_room_info_of_the_wrong_shape_is_dropped() -> None:
    h = make_hub()
    link = _guest_link(h)
    t = GuestTable(HOUSE, "BCDF", "mail", {"p-alex-0001"})
    link.guest[(HOUSE, "BCDF")] = t
    link._dispatch(HOUSE, {"t": "room", "room": "BCDF", "n": 1,
                           "info": {**INFO, "game": {"id": "spades", "name": 5}}})
    assert t.info is None


def test_one_listing_failure_does_not_hide_the_other_tables() -> None:
    h = make_hub()
    link = _guest_link(h)
    for code in ("BCDF", "GHJK"):
        link.guest[(HOUSE, code)] = GuestTable(HOUSE, code, "mail", {"p-alex-0001"}, info=dict(INFO))
    link.guest[(HOUSE, "BCDF")].info = {**INFO, "players": [{"id": 1}]}     # slipped past somehow
    assert [x["where"] for x in link.tables_for("p-alex-0001")] == [f"@{HOUSE}|GHJK"]


def test_an_unexpected_failure_is_an_error_reply_not_a_dead_socket(monkeypatch) -> None:
    h = make_hub()
    alex = player(h, "p-alex-0001")
    drain(alex)
    monkeypatch.setattr(h, "room_list", lambda: 1 / 0)
    h.receive(alex, {"t": "rooms"})
    assert errors(alex)[-1]["message"].startswith("something went wrong")


# ── R7-PLG-3: invites from a friend are bounded ────────────────────
def _invite(n: int, expires: int) -> dict:
    return {"t": "invite", "invite": f"inv{n:08d}", "room": "BCDF", "game": "spades", "game_v": 1,
            "game_name": "Spades", "host_name": "Host", "seats": 3, "expires": expires, "mode": "mail"}


def test_a_friends_invite_expiry_is_held_to_a_day() -> None:
    h = make_hub()
    link = _guest_link(h)
    now = link.clock()
    link._dispatch(HOUSE, _invite(1, 2 ** 53 - 1))
    (inv,) = link.in_invites.values()
    assert inv["expires"] == int(now + INVITE_MAIL_SEC)


def test_a_friend_keeps_only_a_few_invites_and_expired_ones_go() -> None:
    h = make_hub()
    link = _guest_link(h)
    now = int(link.clock())
    for n in range(50):
        link._dispatch(HOUSE, _invite(n, now + 600))
    link._dispatch("e" * 32, _invite(99, now + 600))           # another friend's isn't touched
    mine = [k for k in link.in_invites if k[0] == HOUSE]
    assert len(mine) == INVITES_PER_HOUSE
    assert mine[-1] == (HOUSE, "inv00000049")                   # the newest kept
    assert len(link.in_invites) == INVITES_PER_HOUSE + 1
    link.clock.t += 601
    h.tick()
    assert not link.in_invites


# ── R7-PLG-4: a player is their key, not just their id ─────────────
def test_another_device_cannot_say_hello_as_a_seated_player() -> None:
    h = make_hub()
    alex, sam = player(h, "p-alex-0001"), player(h, "p-sam-00001")
    h.receive(alex, {"t": "create", "game": "gofish"})
    code = next(iter(h.rooms))
    h.receive(sam, {"t": "join", "code": code})
    h.receive(alex, {"t": "start"})
    room = [m for m in drain(sam) if m["t"] == "room"][-1]["room"]
    assert all("key" not in p for p in room["players"])        # the key is never told
    h.disconnect(alex)
    for key in (None, "", "an-entirely-other-key"):
        thief = h.connect()
        msg = {"t": "hello", "profile": {"id": "p-alex-0001", "name": "Alex"}}
        if key is not None:
            msg["key"] = key
        h.receive(thief, msg)
        out = drain(thief)
        assert [m["t"] for m in out] == ["error"] and out[0]["code"] == "profile_taken"
        assert thief.player is None
    back = player(h, "p-alex-0001")
    assert {m["t"] for m in drain(back)} >= {"welcome", "room", "view"}


def test_a_hello_with_no_key_is_given_one_to_keep() -> None:
    h = make_hub()
    conn = h.connect()
    h.receive(conn, {"t": "hello", "profile": {"id": "p-old-00001", "name": "Old"}})
    (welcome,) = drain(conn)
    key = welcome["key"]
    other = player(h, "p-sam-00001")
    assert all("key" not in m for m in drain(other))
    again = h.connect()
    h.receive(again, {"t": "hello", "profile": {"id": "p-old-00001", "name": "Old"}, "key": key})
    assert drain(again)[0]["t"] == "welcome"


def test_an_id_nobody_holds_any_more_is_free_again() -> None:
    h = make_hub()
    a = player(h, "p-alex-0001")
    h.disconnect(a)
    h.tick()
    assert "p-alex-0001" not in h.keys
    b = player(h, "p-alex-0001", key="a-new-device-key-0001")
    assert drain(b)[0]["t"] == "welcome"


def test_the_binding_outlives_a_restart_with_the_mail_table() -> None:
    store, wall = FakeStore(), Clock(1_700_000_000.0)
    h = make_hub(store, wall)
    a, b = player(h, "p-alex-0001"), player(h, "p-sam-00001")
    h.receive(a, {"t": "create", "game": "gofish", "mode": "mail"})
    code = next(iter(h.rooms))
    h.receive(b, {"t": "join", "code": code})
    h.receive(a, {"t": "start"})
    seats = store.tables[code]["seats"]
    assert all(len(s["key"]) == 64 and "key-of" not in s["key"] for s in seats)   # a hash only
    h2 = make_hub(store, wall)
    h2.restore_table(code, store.tables[code])
    thief = h2.connect()
    h2.receive(thief, {"t": "hello", "profile": {"id": "p-sam-00001", "name": "Sam"}, "key": "guessed-key-000000"})
    assert drain(thief)[0]["code"] == "profile_taken"
    sam = player(h2, "p-sam-00001")
    assert drain(sam)[0]["t"] == "welcome"


def test_a_friend_table_seat_keeps_its_binding_across_a_restart() -> None:
    store = FakeStore()
    h = make_hub(store)
    link = Link(h, transport=None, clock=Clock(1_700_000_000.0), store=store)
    h.attach_link(link)
    player(h, "p-alex-0001")
    t = GuestTable(HOUSE, "BCDF", "mail", {"p-alex-0001"}, info=dict(INFO))
    link.guest[(HOUSE, "BCDF")] = t
    link._save(t)
    h2 = make_hub(store)
    link2 = Link(h2, transport=None, clock=Clock(1_700_000_000.0), store=store)
    h2.attach_link(link2)
    link2.restore_guest(HOUSE, "BCDF", store.guests[(HOUSE, "BCDF")])
    thief = h2.connect()
    h2.receive(thief, {"t": "hello", "profile": {"id": "p-alex-0001", "name": "Alex"}})
    assert drain(thief)[0]["code"] == "profile_taken"


def test_a_bad_key_is_refused() -> None:
    h = make_hub()
    conn = h.connect()
    h.receive(conn, {"t": "hello", "profile": {"id": "p-alex-0001", "name": "Alex"}, "key": "short"})
    assert "player key" in errors(conn)[-1]["message"] and conn.player is None



def test_a_friend_joining_restarts_the_unstarted_table_timer() -> None:
    """A friend who accepts an invite late joins a table that stays: their
    join counts as a change, as a local join does, so the one-day sweep of
    unstarted by-mail tables counts from the join."""
    wall = Clock(1_700_000_000.0)
    store = FakeStore()
    h = make_hub(store, wall)
    a = player(h, "p-alex-0001")
    h.receive(a, {"t": "create", "game": "gofish", "mode": "mail"})
    code = next(iter(h.rooms))
    h.disconnect(a)
    wall.t += hubmod.MAIL_LOBBY_SEC - 60
    h.remote_join(code, "f0f0f0f0|p-sam-00001", "Sam", "#3d7fd9")
    assert h.rooms[code].last_change_wall == wall.t
    wall.t += 120
    h.tick()
    assert code in h.rooms
