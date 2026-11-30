"""The cards plugin's game types as the games hub drives them."""

from __future__ import annotations

import random

import pytest

from domovoi_plugin_cards import countdown as cd
from domovoi_plugin_cards.games import CardGames, CountdownGame

PLAYERS = [{"id": f"p{i}", "name": f"P{i}", "color": "#112233"} for i in range(3)]


def test_bad_moves_are_rule_errors() -> None:
    s = CountdownGame().create(PLAYERS, {}, 1)
    with pytest.raises(cd.RuleError):
        s.apply("p0", {"kind": "teleport"})
    with pytest.raises(cd.RuleError):
        s.apply("p0", {"kind": "place_king", "slot": "3"})
    with pytest.raises(cd.RuleError):
        s.apply("p1", {"kind": "draw"})


def test_view_carries_colors_and_a_log() -> None:
    s = CountdownGame().create(PLAYERS, {}, 1)
    s.apply("p0", {"kind": "draw"})
    v = s.view("p1")
    assert v["players"][0]["color"] == "#112233" and v["log"]


@pytest.mark.parametrize("seed", range(10))
def test_a_player_who_leaves_is_played_for_and_the_game_ends(seed: int) -> None:
    rng = random.Random(seed)
    s = CountdownGame().create(PLAYERS, {}, seed)
    s.player_left("p2")
    for _ in range(20000):
        if s.finished:
            break
        g = s.game
        if g.phase == "round_over":
            s.apply("p0", {"kind": "next_round"})
        elif g.phase == "place_king":
            s.apply(g.current.id, {"kind": "place_king", "slot": rng.choice(g.current.face_down())})
        else:
            assert g.current.id != "p2"
            s.apply(g.current.id, {"kind": rng.choice(["draw", "take_discard"])})
    assert s.finished


def test_through_the_hub() -> None:
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).parents[2] / "games"))
    from domovoi_plugin_games.hub import Hub

    hub = Hub(lambda: CardGames().game_types(), rng=random.Random(2))
    a, b = hub.connect(), hub.connect()
    hub.receive(a, {"t": "hello", "profile": {"id": "player-a1", "name": "A"}})
    hub.receive(b, {"t": "hello", "profile": {"id": "player-b1", "name": "B"}})
    hub.receive(a, {"t": "create", "game": "countdown"})
    code = next(iter(hub.rooms))
    hub.receive(b, {"t": "join", "code": code})
    hub.receive(a, {"t": "start"})
    hub.receive(a, {"t": "act", "kind": "draw"})
    msgs = []
    while not b.outbox.empty():
        msgs.append(b.outbox.get_nowait())
    views = [m for m in msgs if m["t"] == "view"]
    assert views and views[-1]["view"]["game"] == "countdown"
    assert not [m for m in msgs if m["t"] == "error"]
