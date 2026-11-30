"""Countdown rules engine — each house rule, pinned with a rigged deal."""

from __future__ import annotations

import random

import pytest

from domovoi_plugin_cards.countdown import (
    Action,
    Card,
    Countdown,
    RuleError,
    Slot,
    decks_for,
)


def c(rank: str) -> Card:
    return Card(rank, "S")


def game(n: int = 2, seed: int = 1) -> Countdown:
    return Countdown([(f"p{i}", f"P{i}") for i in range(n)], seed=seed)


def rig(g: Countdown, pid: str, ranks: list[str], up: set[int] = frozenset()) -> None:
    """Give player ``pid`` exactly these slot cards (slot 1 first)."""
    p = next(p for p in g.players if p.id == pid)
    p.slots = [Slot(c(r), (i + 1) in up) for i, r in enumerate(ranks)]
    p.target = len(ranks)


def stack(g: Countdown, *top_first: str) -> None:
    """Put these cards on top of the deck, first one drawn first."""
    g.deck = [c("Q")] * 20 + [c(r) for r in reversed(top_first)]


def test_deck_count_by_players() -> None:
    assert decks_for(4) == 1 and decks_for(5) == 2 and decks_for(8) == 2
    g = game(5)
    in_play = len(g.deck) + len(g.discard) + sum(len(p.slots) for p in g.players)
    assert in_play == 104
    assert all(len(p.slots) == 10 for p in g.players)


def test_player_limits() -> None:
    with pytest.raises(RuleError):
        game(1)
    with pytest.raises(RuleError):
        game(9)


def test_a_chain_of_fits_then_a_dead_card() -> None:
    g = game()
    rig(g, "p0", ["5", "J", "3", "4", "2", "6", "7", "8", "9", "10"])
    stack(g, "A")
    g.apply(Action("p0", "draw"))
    # A → slot1 reveals 5 → slot5 reveals 2 → slot2 reveals J → dead.
    p0 = g.players[0]
    assert [s.face_up for s in p0.slots[:5]] == [True, True, False, False, True]
    assert g.discard[-1].rank == "J"
    assert g.turn == 1 and g.phase == "choose_source"


def test_a_card_whose_slot_is_already_up_ends_the_turn() -> None:
    g = game()
    rig(g, "p0", ["A", "2", "3", "4", "5", "6", "7", "8", "9", "10"], up={3})
    stack(g, "3")
    g.apply(Action("p0", "draw"))
    assert g.discard[-1].rank == "3" and g.turn == 1


def test_take_the_discard() -> None:
    g = game()
    rig(g, "p0", ["Q", "2", "3", "4", "5", "6", "7", "8", "9", "10"])
    g.discard = [c("A")]
    g.apply(Action("p0", "take_discard"))
    assert g.players[0].slots[0].face_up and g.discard[-1].rank == "Q"


def test_a_king_asks_for_a_slot_and_goes_on_with_what_was_there() -> None:
    g = game()
    rig(g, "p0", ["Q", "2", "3", "4", "5", "6", "J", "8", "9", "10"])
    stack(g, "K")
    g.apply(Action("p0", "draw"))
    assert g.phase == "place_king"
    with pytest.raises(RuleError):
        g.apply(Action("p1", "place_king", slot=7))   # not your turn
    g.apply(Action("p0", "place_king", slot=7))
    # slot 7 had a J: dead.
    assert g.players[0].slots[6].card.rank == "K" and g.discard[-1].rank == "J"


def test_the_real_card_swaps_a_king_out_and_the_king_moves_on() -> None:
    g = game()
    rig(g, "p0", ["Q", "2", "3", "K", "5", "6", "7", "8", "9", "J"], up={4})
    stack(g, "4")
    g.apply(Action("p0", "draw"))
    p0 = g.players[0]
    assert p0.slots[3].card.rank == "4" and p0.slots[3].face_up
    assert g.phase == "place_king" and g.hand.rank == "K"
    g.apply(Action("p0", "place_king", slot=10))   # J under it: dead
    assert p0.slots[9].card.rank == "K" and g.turn == 1


def test_a_card_for_a_slot_you_no_longer_have_is_dead() -> None:
    g = game()
    rig(g, "p0", ["A", "2", "3", "4", "5", "6", "7", "8", "Q"])  # 9 slots
    stack(g, "10")
    g.apply(Action("p0", "draw"))
    assert g.discard[-1].rank == "10" and g.turn == 1


def test_everyone_else_gets_one_last_turn_and_finishers_drop_a_slot() -> None:
    g = game(3)
    rig(g, "p0", ["2", "A"])                     # goes out on its turn
    rig(g, "p1", ["A", "Q", "3"], up={1, 3})      # needs only a 2
    rig(g, "p2", ["J", "Q", "Q"])
    for p in g.players:
        p.target = len(p.slots)
    stack(g, "A", "2", "5")
    g.apply(Action("p0", "draw"))   # A → slot1 → 2 → slot2 → A dead; out
    assert g.players[0].done() and set(g.last_turns) == {1, 2}
    assert g.turn == 1
    g.apply(Action("p1", "draw"))   # draws 2: out too
    assert g.players[1].done()
    g.apply(Action("p2", "draw"))   # 5: dead
    assert g.phase == "round_over"
    assert [p.target for p in g.players] == [1, 2, 3]
    g.apply(Action("p0", "next_round"))
    assert g.round == 2 and [len(p.slots) for p in g.players] == [1, 2, 3]
    assert g.turn == 1   # the opener rotates


def test_one_slot_and_the_ace_wins_and_ties_share() -> None:
    g = game(2)
    rig(g, "p0", ["Q"])
    rig(g, "p1", ["Q"])
    stack(g, "A", "K")
    g.apply(Action("p0", "draw"))    # Ace: out
    g.apply(Action("p1", "draw"))    # King on the only slot: out
    assert g.phase == "game_over" and g.winners == ["p0", "p1"]


def test_the_deck_reshuffles_from_the_discard() -> None:
    g = game()
    rig(g, "p0", ["Q"] * 10)
    g.deck = []
    g.discard = [c("J"), c("Q"), c("5")]
    g.apply(Action("p0", "draw"))
    assert g.discard[0].rank == "5" or g.discard[-1].rank in ("J", "Q")


def test_views_hide_face_down_cards() -> None:
    g = game()
    v = g.view("p0")
    assert all(s is None for p in v["players"] for s in p["slots"])
    assert v["discard_top"] is not None and v["turn"] == "p0"


@pytest.mark.parametrize("seed", range(40))
def test_random_games_always_finish(seed: int) -> None:
    rng = random.Random(seed)
    n = rng.randint(2, 8)
    g = game(n, seed)
    for _ in range(20000):
        if g.phase == "game_over":
            break
        if g.phase == "round_over":
            g.apply(Action(g.players[0].id, "next_round"))
        elif g.phase == "place_king":
            g.apply(Action(g.current.id, "place_king", slot=rng.choice(g.current.face_down())))
        else:
            kind = "take_discard" if g.discard and rng.random() < 0.3 else "draw"
            g.apply(Action(g.current.id, kind))
        cards = len(g.deck) + len(g.discard) + sum(len(p.slots) for p in g.players)
        cards += 1 if g.hand else 0
        assert cards == 52 * (1 if n <= 4 else 2)
    assert g.phase == "game_over" and g.winners
