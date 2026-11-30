"""The games hub: hello, rooms, seats, starting, moves, reconnects, idling."""

from __future__ import annotations

import random

import pytest

from domovoi_plugin_games.hub import ROOM_IDLE_SEC, Hub


class Counter:
    """A toy game: players take turns adding 1; first to reach N wins."""

    id = "counter"
    name = "Counter"
    plugin = "tests"
    min_players = 2
    max_players = 3
    description = "add one"
    options = [{"key": "goal", "label": "Goal", "choices": [3, 5], "default": 3}]

    def create(self, players, options, seed):
        return CounterSession([p["id"] for p in players], options["goal"])


class CounterSession:
    def __init__(self, order, goal):
        self.order, self.goal, self.n, self.turn = order, goal, 0, 0
        self.finished = False
        self.left: list[str] = []

    def apply(self, pid, payload):
        if pid != self.order[self.turn]:
            raise ValueError("not your turn")
        self.n += 1
        self.finished = self.n >= self.goal
        self.turn = (self.turn + 1) % len(self.order)

    def view(self, pid):
        return {"n": self.n, "turn": self.order[self.turn], "me": pid}

    def player_left(self, pid):
        self.left.append(pid)


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


def drain(conn) -> list[dict]:
    out = []
    while not conn.outbox.empty():
        out.append(conn.outbox.get_nowait())
    return out


def last(conn, t: str) -> dict:
    msgs = [m for m in drain(conn) if m["t"] == t]
    assert msgs, f"no {t!r} message"
    return msgs[-1]


def profile(n: int) -> dict:
    return {"id": f"player-{n:04d}", "name": f"P{n}", "color": "#112233"}


@pytest.fixture
def hub():
    return Hub(lambda: [Counter()], clock=Clock(), rng=random.Random(4))


def hello(hub, n):
    c = hub.connect()
    hub.receive(c, {"t": "hello", "profile": profile(n), "key": f"key-of-player-{n:04d}"})
    return c


def test_nothing_before_hello(hub) -> None:
    c = hub.connect()
    hub.receive(c, {"t": "rooms"})
    assert last(c, "error")["message"].startswith("say hello")


def test_hello_validates_the_profile(hub) -> None:
    c = hub.connect()
    hub.receive(c, {"t": "hello", "profile": {"id": "x", "name": "A"}})
    assert "profile id" in last(c, "error")["message"]
    hub.receive(c, {"t": "hello", "profile": {"id": "abcdefgh", "name": "  "}})
    assert "name" in last(c, "error")["message"]
    hub.receive(c, {"t": "hello", "profile": {"id": "abcdefgh", "name": "A", "color": "red"}})
    w = last(c, "welcome")
    assert w["games"][0]["id"] == "counter"
    assert hub.profiles["abcdefgh"].color == "#888888"


def test_create_join_start_play_finish(hub) -> None:
    a, b = hello(hub, 1), hello(hub, 2)
    hub.receive(a, {"t": "create", "game": "counter", "options": {"goal": 5}})
    room = last(a, "room")["room"]
    code = room["code"]
    assert room["options"] == {"goal": 5} and room["state"] == "lobby"
    hub.receive(b, {"t": "start"})
    assert "not in a room" in last(b, "error")["message"]
    hub.receive(b, {"t": "join", "code": code.lower()})
    assert len(last(b, "room")["room"]["players"]) == 2
    hub.receive(a, {"t": "start"})
    assert last(a, "view")["view"] == {"n": 0, "turn": "player-0001", "me": "player-0001"}
    hub.receive(b, {"t": "act"})
    assert last(b, "error")["message"] == "not your turn"
    for c in [a, b, a, b, a]:
        hub.receive(c, {"t": "act"})
    assert last(a, "room")["room"]["state"] == "finished"
    hub.receive(a, {"t": "rematch"})
    assert last(b, "view")["view"]["n"] == 0


def test_only_the_host_starts_and_player_limits(hub) -> None:
    a, b = hello(hub, 1), hello(hub, 2)
    hub.receive(a, {"t": "create", "game": "counter"})
    code = last(a, "room")["room"]["code"]
    hub.receive(a, {"t": "start"})
    assert "2-3 players" in last(a, "error")["message"]
    hub.receive(b, {"t": "join", "code": code})
    hub.receive(b, {"t": "start"})
    assert "only the host" in last(b, "error")["message"]
    c, d = hello(hub, 3), hello(hub, 4)
    hub.receive(c, {"t": "join", "code": code})
    hub.receive(d, {"t": "join", "code": code})
    assert "full" in last(d, "error")["message"]


def test_a_reconnect_gets_the_seat_and_the_view_back(hub) -> None:
    a, b = hello(hub, 1), hello(hub, 2)
    hub.receive(a, {"t": "create", "game": "counter"})
    hub.receive(b, {"t": "join", "code": last(a, "room")["room"]["code"]})
    hub.receive(a, {"t": "start"})
    hub.disconnect(b)
    players = last(a, "room")["room"]["players"]
    assert [p["connected"] for p in players] == [True, False]
    b2 = hello(hub, 2)
    msgs = drain(b2)
    assert {m["t"] for m in msgs} >= {"welcome", "room", "view"}


def test_leaving_hands_host_on_and_tells_the_game(hub) -> None:
    a, b = hello(hub, 1), hello(hub, 2)
    hub.receive(a, {"t": "create", "game": "counter"})
    code = last(a, "room")["room"]["code"]
    hub.receive(b, {"t": "join", "code": code})
    hub.receive(a, {"t": "start"})
    session = hub.rooms[code].session
    hub.receive(a, {"t": "leave"})
    assert session.left == ["player-0001"]
    assert last(b, "room")["room"]["host"] == "player-0002"
    hub.receive(b, {"t": "leave"})
    assert code not in hub.rooms


def test_idle_rooms_are_swept_and_profiles_forgotten(hub) -> None:
    a = hello(hub, 1)
    hub.receive(a, {"t": "create", "game": "counter"})
    hub.disconnect(a)
    hub.tick()
    hub.clock.t += ROOM_IDLE_SEC + 1
    hub.tick()
    assert not hub.rooms and not hub.profiles   # nothing about the player is kept


def test_unknown_game_and_message(hub) -> None:
    a = hello(hub, 1)
    hub.receive(a, {"t": "create", "game": "nope"})
    assert "no such game" in last(a, "error")["message"]
    hub.receive(a, {"t": "dance"})
    assert "unknown message" in last(a, "error")["message"]
    hub.receive(a, ["not", "an", "object"])
    assert "JSON objects" in last(a, "error")["message"]


def test_real_time_sessions_speed_the_clock_and_inputs_do_not_push(hub) -> None:
    class Fast(CounterSession):
        tick_hz = 30

        def apply(self, pid, payload):
            return False

    class FastGame(Counter):
        id = "fast"

        def create(self, players, options, seed):
            return Fast([p["id"] for p in players], 3)

    hub._games = lambda: [Counter(), FastGame()]
    assert hub.tick_interval(0.5) == 0.5
    a, b = hello(hub, 1), hello(hub, 2)
    hub.receive(a, {"t": "create", "game": "fast"})
    hub.receive(b, {"t": "join", "code": last(a, "room")["room"]["code"]})
    hub.receive(a, {"t": "start"})
    drain(a); drain(b)
    hub.receive(a, {"t": "act", "x": 1})
    assert drain(b) == []
    assert hub.tick_interval(0.5) == pytest.approx(1 / 30)


def test_a_profile_carries_its_picture_and_junk_is_dropped() -> None:
    from domovoi_plugin_games.hub import clean_profile

    p = clean_profile({"id": "p-alex-0001", "name": "Alex", "color": "#3d7fd9", "icon": "fox"})
    assert p.icon == "fox" and p.public()["icon"] == "fox"
    for junk in ("<svg>", "x" * 40, 7, None, "Fox"):
        assert clean_profile({"id": "p-alex-0001", "name": "Alex", "icon": junk}).icon is None


def test_profile_fields_refuse_a_trailing_newline():
    r"""The validators end in \Z, not $ ($ also matches before a final
    newline): an id, colour or picture name with one on the end is refused."""
    import pytest as _pytest

    from domovoi_plugin_games.hub import GameError, clean_profile

    with _pytest.raises(GameError):
        clean_profile({"id": "p-alex-0001\n", "name": "Alex"})
    p = clean_profile({"id": "p-alex-0001", "name": "Alex", "color": "#3d7fd9\n", "icon": "fox\n"})
    assert p.color == "#888888" and p.icon is None
