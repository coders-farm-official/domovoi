"""Games hardening after the plugin review: one table's failure never stops
the others' ticks, and a friend's table stays the game we were invited to."""

from __future__ import annotations

import random
import sys
from pathlib import Path

from domovoi_plugin_games.hub import Hub, Room
from domovoi_plugin_games.link.link import GuestTable, Link

sys.path.insert(0, str(Path(__file__).parents[2] / "cards"))
from domovoi_plugin_cards.games import CardGames  # noqa: E402

HOUSE = "f" * 32


class Clock:
    def __init__(self, t: float = 1_700_000_000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


class Ticking:
    """A session whose tick counts, or raises when told to."""

    finished = False

    def __init__(self, boom: bool) -> None:
        self.boom, self.ticks = boom, 0

    def tick(self, now):
        if self.boom:
            raise TypeError("a view this game can't build")
        self.ticks += 1
        return False

    def view(self, pid):
        return {}


class Offline:
    """A game this house has but doesn't play with friend houses."""

    id, name, plugin, min_players, max_players = "brawl", "Brawl", "brawl", 1, 4
    online = False


def games():
    return [*CardGames().game_types(), Offline()]


def make_hub() -> Hub:
    return Hub(games, rng=random.Random(2), clock=Clock(), wall=Clock())


def test_one_failing_table_does_not_stop_the_others_ticking() -> None:
    h = make_hub()
    g = h.game_types()["spades"]
    bad, good = Ticking(True), Ticking(False)
    for code, session in (("BBBB", bad), ("CCCC", good)):
        room = Room(code, g, "p-alex-0001", ["p-alex-0001"], {}, mode="mail")
        room.session = session
        room.last_change_wall = h.wall()
        h.rooms[code] = room
    h.tick()
    h.tick()
    assert good.ticks == 2 and set(h.rooms) == {"BBBB", "CCCC"}


def test_a_failing_link_tick_does_not_stop_the_tables(monkeypatch) -> None:
    h = make_hub()
    link = Link(h, transport=None, clock=Clock())
    h.attach_link(link)
    monkeypatch.setattr(link, "tick", lambda: 1 / 0)
    room = Room("CCCC", h.game_types()["spades"], "p-alex-0001", ["p-alex-0001"], {}, mode="mail")
    room.session = good = Ticking(False)
    room.last_change_wall = h.wall()
    h.rooms["CCCC"] = room
    h.tick()
    assert good.ticks == 1


def _guest():
    h = make_hub()
    link = Link(h, transport=None, clock=Clock())
    h.attach_link(link)
    return h, link


def _info(game_id: str, plugin: str) -> dict:
    return {"game": {"id": game_id, "name": game_id.title(), "plugin": plugin, "min_players": 2, "max_players": 4},
            "host": "p-host-0001", "state": "lobby", "mode": "live",
            "players": [{"id": "p-host-0001", "name": "Host"}, {"id": f"{HOUSE}|p-alex-0001", "name": "Alex", "mine": True}]}


def _invite(game: str) -> dict:
    return {"t": "invite", "invite": "inv00000001", "room": "BCDF", "game": game, "game_v": 1,
            "game_name": game, "host_name": "Host", "seats": 3, "expires": int(Clock()() + 600), "mode": "live"}


def test_an_invite_to_a_game_we_dont_play_online_is_ignored() -> None:
    h, link = _guest()
    link._dispatch(HOUSE, _invite("brawl"))
    link._dispatch(HOUSE, _invite("nosuchgame"))
    assert not link.in_invites


def test_a_friends_table_must_stay_the_invited_game_and_renders_with_our_copy() -> None:
    h, link = _guest()
    t = GuestTable(HOUSE, "BCDF", "live", {"p-alex-0001"}, game="spades")
    link.guest[(HOUSE, "BCDF")] = t
    link._dispatch(HOUSE, {"t": "room", "room": "BCDF", "n": 1, "info": _info("brawl", "brawl")})
    assert t.info is None                                   # switched to another game: dropped
    link._dispatch(HOUSE, {"t": "room", "room": "BCDF", "n": 2, "info": _info("gofish", "cards")})
    assert t.info is None                                   # another online game: dropped too
    link._dispatch(HOUSE, {"t": "room", "room": "BCDF", "n": 3, "info": _info("spades", "brawl")})
    assert t.info["game"]["id"] == "spades"
    assert t.info["game"]["plugin"] == h.game_types()["spades"].plugin   # our renderer, not the host's pick


def test_accepting_pins_the_table_to_the_invited_game() -> None:
    h, link = _guest()
    conn = h.connect()
    h.receive(conn, {"t": "hello", "profile": {"id": "p-alex-0001", "name": "Alex"}, "key": "key-of-p-alex-0001"})
    link._dispatch(HOUSE, _invite("spades"))
    link.accept("p-alex-0001", HOUSE, "inv00000001")
    assert link.guest[(HOUSE, "BCDF")].game == "spades"
    assert link.guest[(HOUSE, "BCDF")].to_store()["game"] == "spades"


def test_a_stored_table_keeps_its_game_and_drops_info_for_another() -> None:
    d = {"mode": "mail", "players": ["p-alex-0001"], "info": _info("brawl", "brawl"), "game": "spades"}
    assert GuestTable.from_store(HOUSE, "BCDF", d).info is None
    old = {"mode": "mail", "players": ["p-alex-0001"], "info": _info("spades", "cards")}     # saved before 0.1.10
    assert GuestTable.from_store(HOUSE, "BCDF", old).game == "spades"
