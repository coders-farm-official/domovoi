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


class Changing(Ticking):
    """A healthy real-time session: every tick changes what players see."""

    def tick(self, now):
        super().tick(now)
        return True

    def view(self, pid):
        return {"ticks": self.ticks}


def test_a_raising_table_is_closed_while_the_others_keep_their_timers_and_views() -> None:
    from domovoi_plugin_games import hub as hubmod

    h = make_hub()
    conn = h.connect()
    h.receive(conn, {"t": "hello", "profile": {"id": "p-sam-00001", "name": "Sam"}, "key": "key-of-p-sam-00001"})
    g = h.game_types()["spades"]
    bad = Room("BBBB", g, "p-alex-0001", ["p-alex-0001"], {}, mode="live")
    bad.session = Ticking(True)
    good = Room("CCCC", g, "p-sam-00001", ["p-sam-00001"], {}, mode="live")
    good.session = Changing(False)
    h.rooms.update({"BBBB": bad, "CCCC": good})
    h.seat_of["p-sam-00001"] = "CCCC"
    rounds = hubmod.TICK_FAILS_MAX + 2
    for _ in range(rounds):
        h.tick()
    assert "BBBB" not in h.rooms and "CCCC" in h.rooms      # closed after TICK_FAILS_MAX in a row
    assert good.session.ticks == rounds                       # its timer never missed a beat
    views = []
    while not conn.outbox.empty():
        m = conn.outbox.get_nowait()
        if m["t"] == "view":
            views.append(m["view"]["ticks"])
    assert views == list(range(1, rounds + 1))                # ... nor its player a view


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


def test_a_table_that_fails_every_tick_is_closed_and_its_players_told(caplog) -> None:
    from domovoi_plugin_games import hub as hubmod

    h = make_hub()
    conn = h.connect()
    h.receive(conn, {"t": "hello", "profile": {"id": "p-alex-0001", "name": "Alex"}, "key": "key-of-p-alex-0001"})
    room = Room("BBBB", h.game_types()["spades"], "p-alex-0001", ["p-alex-0001"], {}, mode="mail")
    room.session = Ticking(True)
    room.last_change_wall = h.wall()
    h.rooms["BBBB"] = room
    h.seat_of["p-alex-0001"] = "BBBB"
    while not conn.outbox.empty():
        conn.outbox.get_nowait()
    for _ in range(hubmod.TICK_FAILS_MAX - 1):
        h.tick()
    assert "BBBB" in h.rooms
    tracebacks = [r for r in caplog.records if r.exc_info]
    assert len(tracebacks) == 1                          # logged in full once, not every tick
    h.tick()
    assert "BBBB" not in h.rooms
    out = []
    while not conn.outbox.empty():
        out.append(conn.outbox.get_nowait())
    assert any(m["t"] == "error" and "paused until Domovoi is updated" in m["message"] for m in out)
    assert any(m["t"] == "left" for m in out)


def test_a_table_that_recovers_is_not_closed() -> None:
    from domovoi_plugin_games import hub as hubmod

    h = make_hub()
    room = Room("BBBB", h.game_types()["spades"], "p-alex-0001", ["p-alex-0001"], {}, mode="mail")
    room.session = s = Ticking(True)
    room.last_change_wall = h.wall()
    h.rooms["BBBB"] = room
    for _ in range(hubmod.TICK_FAILS_MAX - 1):
        h.tick()
    s.boom = False
    h.tick()
    s.boom = True
    for _ in range(hubmod.TICK_FAILS_MAX - 1):
        h.tick()
    assert "BBBB" in h.rooms


def test_a_restored_friend_table_goes_through_the_same_game_check() -> None:
    h, link = _guest()
    link.restore_guest(HOUSE, "BCDF", {"mode": "mail", "players": ["p-alex-0001"], "info": _info("brawl", "brawl")})
    t = link.guest[(HOUSE, "BCDF")]
    assert t.info is None and t.game is None             # saved before 0.1.10 naming a non-online game
    link._dispatch(HOUSE, {"t": "room", "room": "BCDF", "n": 1, "info": _info("spades", "cards")})
    assert t.game == "spades" and t.info is not None      # it heals with the next good room info
    link.restore_guest(HOUSE, "GHJK", {"mode": "mail", "players": ["p-alex-0001"], "info": _info("spades", "brawl")})
    t2 = link.guest[(HOUSE, "GHJK")]
    assert t2.game == "spades" and t2.info["game"]["plugin"] == h.game_types()["spades"].plugin


def _failing_room(h, code, mode):
    room = Room(code, h.game_types()["spades"], "p-alex-0001", ["p-alex-0001"], {}, mode=mode)
    room.session = Ticking(True)
    room.last_change_wall = h.wall()
    h.rooms[code] = room
    return room


def test_a_failing_by_mail_game_is_paused_and_its_saved_row_kept() -> None:
    from domovoi_plugin_games import hub as hubmod
    from test_mail_tables import FakeStore

    store = FakeStore()
    h = Hub(games, rng=random.Random(2), clock=Clock(), wall=Clock(), store=store)
    room = _failing_room(h, "BBBB", "mail")
    h._persist(room)
    assert "BBBB" in store.tables
    for _ in range(hubmod.TICK_FAILS_MAX):
        h.tick()
    assert "BBBB" not in h.rooms and "BBBB" in store.tables     # out of memory, still saved


def test_a_failing_live_table_is_closed() -> None:
    from domovoi_plugin_games import hub as hubmod

    h = make_hub()
    conn = h.connect()
    h.receive(conn, {"t": "hello", "profile": {"id": "p-alex-0001", "name": "Alex"}, "key": "key-of-p-alex-0001"})
    _failing_room(h, "CCCC", "live")
    for _ in range(hubmod.TICK_FAILS_MAX):
        h.tick()
    assert "CCCC" not in h.rooms
    msgs = []
    while not conn.outbox.empty():
        msgs.append(conn.outbox.get_nowait())
    assert any(m["t"] == "error" and "stopped working and was closed" in m["message"] for m in msgs)


def test_a_second_invite_for_another_game_to_the_same_table_is_refused() -> None:
    import pytest

    from domovoi_plugin_games.hub import GameError

    h, link = _guest()
    for pid in ("p-alex-0001", "p-sam-00001"):
        c = h.connect()
        h.receive(c, {"t": "hello", "profile": {"id": pid, "name": pid[2:6]}, "key": f"key-of-{pid}"})
    link.guest[(HOUSE, "BCDF")] = GuestTable(HOUSE, "BCDF", "live", {"p-alex-0001"}, game="spades")
    link._dispatch(HOUSE, {**_invite("gofish"), "invite": "inv00000002"})
    with pytest.raises(GameError):
        link.accept("p-sam-00001", HOUSE, "inv00000002")
    assert link.guest[(HOUSE, "BCDF")].players == {"p-alex-0001"}


def test_a_restored_table_without_its_info_asks_the_host_again(monkeypatch) -> None:
    h, link = _guest()
    sent = []
    monkeypatch.setattr(link, "send", lambda house, msg, **kw: sent.append((house, msg)))
    link.restore_guest(HOUSE, "BCDF", {"mode": "mail", "players": ["p-alex-0001"], "info": _info("brawl", "brawl")})
    assert sent == [(HOUSE, {"t": "resync", "room": "BCDF"})]
    sent.clear()
    link.restore_guest(HOUSE, "GHJK", {"mode": "mail", "players": ["p-alex-0001"], "info": _info("spades", "cards")})
    assert sent == []


def test_paused_tables_still_count_toward_the_limits_and_keep_their_codes(monkeypatch) -> None:
    from domovoi_plugin_games import hub as hubmod

    h = make_hub()
    conn = h.connect(source="192.168.1.50")
    h.receive(conn, {"t": "hello", "profile": {"id": "p-alex-0001", "name": "Alex"}, "key": "key-of-p-alex-0001"})
    for n in range(hubmod.MAIL_TABLES_PER_PLAYER):
        room = _failing_room(h, f"Q{n:03d}"[:4], "mail")
        room.source = "192.168.1.50"
    for _ in range(hubmod.TICK_FAILS_MAX):
        h.tick()
    assert not h.rooms and len(h.paused) == hubmod.MAIL_TABLES_PER_PLAYER
    while not conn.outbox.empty():
        conn.outbox.get_nowait()
    h.receive(conn, {"t": "create", "game": "spades", "mode": "mail"})
    assert not h.rooms                                   # the paused ones still count
    h2 = make_hub()
    h2.paused = {"BBBB": {"host": "x", "source": None}}
    monkeypatch.setattr(hubmod, "CODE_ALPHABET", "B")
    import pytest

    with pytest.raises(hubmod.GameError):
        h2._new_code()                                   # BBBB is a paused table's code


def test_a_friends_move_for_a_paused_table_is_told_paused_not_gone(monkeypatch) -> None:
    h, link = _guest()
    sent = []
    monkeypatch.setattr(link, "send", lambda house, msg, **kw: sent.append(msg))
    h.paused["BBBB"] = {"host": "p-alex-0001", "source": None}
    link._remote_act(HOUSE, "BBBB", "p-sam-00001", {"card": "AS"})
    assert sent and sent[-1]["t"] == "error" and "paused" in sent[-1]["message"]
    link._remote_act(HOUSE, "CCCC", "p-sam-00001", {"card": "AS"})
    assert sent[-1] == {"t": "bye", "room": "CCCC", "reason": "gone"}
