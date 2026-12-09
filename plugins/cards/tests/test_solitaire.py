"""Solitaire (Klondike and FreeCell): the engines and their hub sessions."""

from __future__ import annotations

import pytest

from domovoi_plugin_cards import solitaire as so
from domovoi_plugin_cards.countdown import Card, RuleError
from domovoi_plugin_cards.games import CardGames, FreeCellGame, KlondikeGame


def c(text: str) -> Card:
    return Card(text[:-1], text[-1])


def col(*cards: str, down: int = 0) -> list[so.Slot]:
    return [so.Slot(c(x), up=i >= down) for i, x in enumerate(cards)]


def empty_klondike(draw=1) -> so.Klondike:
    g = so.Klondike(seed=1, draw=draw)
    g.cols = [[] for _ in range(7)]
    g.stock, g.waste = [], []
    g.found = {s: 0 for s in "SHDC"}
    return g


# ── Klondike: the deal ───────────────────────────────────────────────
def test_klondike_deal() -> None:
    g = so.Klondike(seed=3)
    assert [len(x) for x in g.cols] == [1, 2, 3, 4, 5, 6, 7]
    assert all(x[-1].up and not any(s.up for s in x[:-1]) for x in g.cols)
    assert len(g.stock) == 24 and not g.waste
    seen = [s.card for x in g.cols for s in x] + g.stock
    assert len(set(seen)) == 52
    v = g.view()
    assert v["columns"][6][:6] == [None] * 6 and v["columns"][6][6]       # face-down cards stay hidden
    assert v["stock"] == 24 and v["draw"] == 1


def test_draw_one_or_three_and_the_stock_turns_over() -> None:
    g = so.Klondike(seed=3, draw=3)
    g.draw()
    assert len(g.waste) == 3 and len(g.stock) == 21
    for _ in range(7):
        g.draw()
    assert not g.stock and len(g.waste) == 24
    top = g.waste[-1]
    g.draw()                                         # turn the waste over
    assert len(g.stock) == 24 and not g.waste and g.passes == 1
    assert g.stock[0] == top                         # the waste's top card is at the bottom again
    with pytest.raises(RuleError):
        so.Klondike(seed=1, draw=2)


# ── Klondike: moves ──────────────────────────────────────────────────
def test_build_down_alternating_colours_and_only_kings_on_empty_columns() -> None:
    g = empty_klondike()
    g.cols[0] = col("9S")
    g.cols[1] = col("8H")
    g.cols[2] = col("8C")
    g.cols[3] = col("QD")
    g.move("t1", "t0")
    assert [s.card for s in g.cols[0]] == [c("9S"), c("8H")]
    with pytest.raises(RuleError):
        g.move("t2", "t0")                           # 8 on 8
    with pytest.raises(RuleError):
        g.move("t3", "t4")                           # a Queen on an empty column
    g.cols[3] = col("KD")
    g.move("t3", "t4")
    assert not g.cols[3] and g.cols[4][0].card == c("KD")


def test_runs_move_together_and_the_card_under_turns_up() -> None:
    g = empty_klondike()
    g.cols[0] = col("3S", "9C", "8D", "7S", down=1)
    g.cols[1] = col("10H")
    g.move("t0", "t1", 3)
    assert [s.card.rank for s in g.cols[1]] == ["10", "9", "8", "7"]
    assert g.cols[0][0].up and g.log[-2]["event"] == "flip"
    with pytest.raises(RuleError):
        g.move("t1", "t0", 5)                        # more cards than there are


def test_foundations_go_up_by_suit_and_can_come_back_down() -> None:
    g = empty_klondike()
    g.cols[0] = col("2H", "AH")
    g.waste = [c("3H")]
    with pytest.raises(RuleError):
        g.move("waste", "f")                         # the 3 can't go up before the Ace and 2
    g.move("t0", "f")
    g.move("t0", "f")
    g.move("waste", "f")
    assert g.found["H"] == 3
    g.cols[1] = col("4S")
    g.move("fH", "t1")                               # the 3 of hearts back down onto a black 4
    assert g.found["H"] == 2 and g.cols[1][-1].card == c("3H")


def test_undo_takes_moves_back_one_at_a_time() -> None:
    g = so.Klondike(seed=5)
    before = g.view()
    g.draw()
    g.draw()
    g.undo()
    g.undo()
    after = g.view()
    assert after["columns"] == before["columns"] and after["stock"] == before["stock"] and not after["waste"]
    with pytest.raises(RuleError):
        g.undo()


def test_double_tap_goes_up_first_then_to_a_column() -> None:
    g = empty_klondike()
    g.cols[0] = col("AS")
    g.cols[1] = col("5D")
    g.cols[2] = col("6C")
    assert g.auto("t0") == "f" and g.found["S"] == 1
    assert g.auto("t1") == "t2"
    g.cols[3] = col("KH")
    with pytest.raises(RuleError):
        g.auto("t3")                                 # a King already heads its column: nowhere better


def test_finish_plays_everything_up_once_nothing_is_hidden() -> None:
    g = empty_klondike()
    for s in "SHDC":
        g.found[s] = 10
    g.cols[0] = col("KS", "QH", "JS")
    g.cols[1] = col("KH", "QS", "JH")
    g.cols[2] = col("KD", "QC", "JD")
    g.cols[3] = col("KC", "QD", "JC")
    assert g.view()["can_finish"]
    g.finish(now=50.0)
    assert g.won and g.view()["won"] and g.won_count == 1 and g.log[-1]["event"] == "won"
    with pytest.raises(RuleError):
        g.move("t0", "t1")


def test_finish_waits_while_cards_are_face_down_or_in_the_stock() -> None:
    g = so.Klondike(seed=2)
    assert not g.can_finish()
    with pytest.raises(RuleError):
        g.finish()


# ── FreeCell ─────────────────────────────────────────────────────────
def test_freecell_deal_is_all_face_up() -> None:
    g = so.FreeCell(seed=4)
    assert [len(x) for x in g.cols] == [7, 7, 7, 7, 6, 6, 6, 6]
    assert all(s.up for x in g.cols for s in x)
    assert g.view()["cells"] == [None] * 4 and g.view()["capacity"] == 5


def test_freecell_cells_hold_one_card_each() -> None:
    g = so.FreeCell(seed=4)
    for i in range(4):
        g.move(f"t{i}", "c")
    assert all(g.cells)
    with pytest.raises(RuleError):
        g.move("t5", "c")
    g.cols[7].append(so.Slot(c("KS")))
    g.cols[6] = []
    g.move("c0", "t6")                               # any card goes on an empty column in FreeCell
    assert g.cells[0] is None and len(g.cols[6]) == 1


def test_freecell_run_size_depends_on_free_cells_and_empty_columns() -> None:
    g = so.FreeCell(seed=4)
    g.cols = [[] for _ in range(8)]
    g.found = {s: 0 for s in "SHDC"}
    g.cols[0] = col("10S", "9H", "8S", "7H", "6S")
    g.cols[1] = col("JH")
    g.cols[2] = col("2C")
    for k in range(3, 8):
        g.cols[k] = col(f"{k + 2}D")                 # no empty columns
    g.cells = [c("AD"), c("AC"), c("AH"), None]      # one free cell: two cards at once
    with pytest.raises(RuleError):
        g.move("t0", "t1", 5)
    g.cells = [None] * 4                             # four free cells: five at once
    g.move("t0", "t1", 5)
    assert len(g.cols[1]) == 6


def test_freecell_finish_needs_every_column_running_down() -> None:
    g = so.FreeCell(seed=4)
    g.cols = [[] for _ in range(8)]
    for s in "SHDC":
        g.found[s] = 11
    g.cols[0] = col("KS", "QH")
    g.cols[1] = col("KH", "QS")
    g.cells = [c("QD"), c("QC"), None, None]
    g.cols[2] = col("KD")
    g.cols[3] = col("KC")
    assert g.can_finish()
    g.cols[4] = col("QH")                            # stand-in: a column running the wrong way
    g.cols[0] = col("QH", "KS")
    assert not g.can_finish()


# ── through the hub ──────────────────────────────────────────────────
ME = [{"id": "me", "name": "Alex", "color": "#3d7fd9", "icon": "fox"}]


def test_catalogue_lists_both_solitaires_last() -> None:
    assert [x.id for x in CardGames().game_types()][-2:] == ["klondike", "freecell"]
    for gt in (KlondikeGame(), FreeCellGame()):
        assert gt.min_players == gt.max_players == 1 and not getattr(gt, "online", False)


def test_klondike_session_draw_option_and_moves() -> None:
    s = KlondikeGame().create(ME, {"draw": "three cards"}, 9)
    assert s.engine.draw_n == 3 and s.awaiting() == "me"
    s.apply("me", {"kind": "draw"})
    assert s.view("me")["waste_count"] == 3
    s.apply("me", {"kind": "undo"})
    assert s.view("me")["stock"] == 24
    with pytest.raises(RuleError):
        s.apply("someone", {"kind": "draw"})
    with pytest.raises(RuleError):
        s.apply("me", {"kind": "move", "from": "t0", "to": "t1", "n": "two"})
    with pytest.raises(RuleError):
        s.apply("me", {"kind": "cheat"})
    s.apply("me", {"kind": "new_game"})
    v = s.view("me")
    assert v["played"] == 2 and v["moves"] == 0 and v["player"]["icon"] == "fox"
    assert KlondikeGame().create(ME, {}, 9).engine.draw_n == 1


def test_event_log_keeps_a_short_tail_and_counts_every_event() -> None:
    """Draws and new games never end: the log the core holds stays short,
    while log_n still counts every event the page plays out (R8-MAIN151-6)."""
    s = KlondikeGame().create(ME, {}, 9)
    first = s.view("me")["log_n"]
    for i in range(1000):
        s.apply("me", {"kind": "new_game" if i % 100 == 99 else "draw"})
    g = s.engine
    assert len(g.log) <= so.LOG_KEEP
    v = s.view("me")
    assert v["log_n"] == first + 1000 == g.log_n
    assert v["log"] == g.log[-8:] and v["log"][-1]["event"] == "deal"
    assert len(g.history) <= so.UNDO_LIMIT


def test_freecell_session_has_no_stock() -> None:
    s = FreeCellGame().create(ME, {}, 9)
    with pytest.raises(RuleError):
        s.apply("me", {"kind": "draw"})
    s.apply("me", {"kind": "move", "from": "t0", "to": "c", "n": 1})
    assert s.view("me")["cells"][0]


@pytest.mark.parametrize("seed", range(20))
def test_greedy_play_never_breaks_the_rules(seed) -> None:
    """Play double taps until stuck: the deck always stays 52 cards."""
    for g in (so.Klondike(seed=seed), so.FreeCell(seed=seed)):
        for _ in range(300):
            moved = False
            for src in g._sources() + [f"t{i}" for i in range(g.columns)]:
                try:
                    g.auto(src)
                    moved = True
                    break
                except RuleError:
                    continue
            if not moved and isinstance(g, so.Klondike) and (g.stock or g.waste) and g.passes < 3:
                g.draw()
                continue
            if not moved:
                break
        cards = [s.card for x in g.cols for s in x] + [x for x in getattr(g, "cells", []) if x]
        cards += getattr(g, "stock", []) + getattr(g, "waste", [])
        assert len(cards) + sum(g.found.values()) == 52
