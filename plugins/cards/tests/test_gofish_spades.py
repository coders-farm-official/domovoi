"""Go Fish and Spades engines, plus their hub sessions."""

from __future__ import annotations

import pytest

from domovoi_plugin_cards import gofish as gf
from domovoi_plugin_cards import spades as sp
from domovoi_plugin_cards.countdown import Card, RuleError
from domovoi_plugin_cards.games import CardGames, GoFishGame, SpadesGame


def c(rank: str, suit: str = "S") -> Card:
    return Card(rank, suit)


# ── Go Fish ──────────────────────────────────────────────────────────
def gofish(n=2, bots=False, seed=1):
    return gf.GoFish([(f"p{i}", f"P{i}", bots) for i in range(n)], seed=seed)


def test_gofish_deal_sizes() -> None:
    assert len(gofish(2).seats[0].hand) + len(gofish(2).seats[0].books) * 4 == 7
    g = gofish(4)
    assert all(len(s.hand) + 4 * len(s.books) == 5 for s in g.seats)


def test_gofish_ask_rules() -> None:
    g = gofish(3)
    g.seats[0].hand = [c("5", "H"), c("9", "S")]
    g.seats[1].hand = [c("5", "S"), c("5", "D"), c("2", "C")]
    g.turn = 0
    with pytest.raises(RuleError):
        g.ask("p1", "p0", "5")           # not your turn
    with pytest.raises(RuleError):
        g.ask("p0", "p1", "K")           # must hold the rank
    with pytest.raises(RuleError):
        g.ask("p0", "p0", "5")
    g.ask("p0", "p1", "5")
    assert sum(1 for x in g.seats[0].hand if x.rank == "5") == 3
    assert g.current.id == "p0"           # a catch means go again


def test_gofish_miss_passes_unless_lucky() -> None:
    g = gofish(2)
    g.seats[0].hand = [c("7", "H")]
    g.seats[1].hand = [c("2", "C")]
    g.pond = [c("3", "D")]
    g.turn = 0
    g.ask("p0", "p1", "7")
    assert g.current.id == "p1"
    g.seats[0].hand = [c("7", "H")]
    g.pond = [c("Q", "D"), c("7", "D")]
    g.turn = 0
    g.ask("p0", "p1", "7")
    assert g.current.id == "p0"


def test_gofish_book_of_four() -> None:
    g = gofish(2)
    g.seats[0].hand = [c("K", "H"), c("K", "S"), c("K", "D"), c("4", "D")]
    g.seats[1].hand = [c("K", "C"), c("2", "C")]
    g.turn = 0
    g.ask("p0", "p1", "K")
    assert "K" in g.seats[0].books and not any(x.rank == "K" for x in g.seats[0].hand)


@pytest.mark.parametrize("seed", range(30))
def test_gofish_bots_finish_and_all_books_are_made(seed) -> None:
    g = gofish(2 + seed % 5, bots=True, seed=seed)
    for _ in range(5000):
        if g.finished:
            break
        g.ask(g.current.id, *g.bot_move())
    assert g.finished and sum(len(s.books) for s in g.seats) == 13 and g.winners


# ── Spades (house rules: no bids or points; ghost hands) ────────────
def spades(bots=True, seed=1):
    return sp.Spades([(f"p{i}", f"P{i}", bots) for i in range(4)], mode="computers", seed=seed)


def play_out(g, mover=None):
    """Play the game to its end: computers move themselves, people play
    their first legal card."""
    for _ in range(200):
        if g.phase != "play":
            return
        if not g.bot_act():
            card = g.legal(g.turn)[0]
            g.play(g.current.id, card.rank, card.suit)


def test_spades_starts_straight_into_play_with_no_bids() -> None:
    g = spades(bots=False)
    assert g.phase == "play" and g.teams and all(len(p.hand) == 13 for p in g.players)
    v = g.view("p0")
    assert "bid" not in str(v["players"]) and v["book_no"] == 0 and v["books_total"] == 13


def test_spades_must_follow_suit_and_cannot_lead_unbroken_spades() -> None:
    g = spades(bots=False)
    g.players[0].hand = [c("A", "S"), c("2", "H")]
    with pytest.raises(RuleError, match="broken"):
        g.play("p0", "A", "S")
    g.play("p0", "2", "H")
    g.players[1].hand = [c("5", "H"), c("K", "S")]
    with pytest.raises(RuleError, match="follow suit"):
        g.play("p1", "K", "S")


def test_spades_book_winner_and_breaking() -> None:
    g = spades(bots=False)
    g.players[0].hand = [c("2", "H"), c("3", "C")]
    g.players[1].hand = [c("2", "S"), c("3", "D")]    # void in hearts: may trump
    g.players[2].hand = [c("A", "H"), c("3", "S")]
    g.players[3].hand = [c("K", "H"), c("4", "S")]
    g.play("p0", "2", "H")
    g.play("p1", "2", "S")
    g.play("p2", "A", "H")
    g.play("p3", "K", "H")
    assert g.broken and g.players[1].books == 1 and g.current.id == "p1" and g.book_no == 1
    events = [e["event"] for e in g.log]
    assert events[-2:] == ["play", "book"] and "broken" in events


@pytest.mark.parametrize("seed", range(8))
def test_spades_a_game_is_one_deal_and_the_team_with_more_books_wins(seed) -> None:
    g = spades(seed=seed)
    play_out(g)
    assert g.phase == "over" and sum(p.books for p in g.players) == 13
    tb = g.team_books()
    win = 0 if tb[0] > tb[1] else 1
    assert g.winners == [f"p{win}", f"p{win + 2}"]
    assert [p.wins for p in g.players] == [1 if i % 2 == win else 0 for i in range(4)]
    assert g.log[-1]["event"] == "game_over" and not g.finished       # the table goes on
    with pytest.raises(RuleError, match="not at this table"):
        g.next_game("p0")                                # a computer can't deal again
    g.players[0].bot = False
    g.next_game("p0")
    assert g.game_no >= 2 and g.phase == "play" and all(p.books == 0 for p in g.players)


def ghosts(n=2, seed=3):
    return sp.Spades([(f"p{i}", f"P{i}", False) for i in range(n)], mode="ghosts", seed=seed)


def test_ghost_hands_two_players_pick_play_then_play_the_ghosts() -> None:
    g = ghosts(2)
    assert g.phase == "pick" and g.current.id == "p0" and not g.teams
    with pytest.raises(RuleError, match="your pick"):
        g.pick("p1", 0)
    g.pick("p0", 2)
    with pytest.raises(RuleError, match="face-down"):
        g.pick("p1", 2)                                  # taken
    g.pick("p1", 0)
    assert g.phase == "play" and g.players[0].hand == g.hands[2] and g.players[1].hand == g.hands[0]
    play_out(g)
    assert g.phase == "over" and g.players[0].books + g.players[1].books == 13
    assert len(g.winners) == 1                           # 13 books between two: no tie
    v = g.view("p0")
    assert v["can_play_ghosts"] and "ghost_hands" not in v
    loser = next(p for p in g.players if p.id not in g.winners)
    g.next_game("p0", ghosts=True)
    assert g.phase == "pick" and g.round == "ghosts" and g.current.id == loser.id
    assert [x["index"] for x in g.view("p0")["pick"]] == [1, 3]   # only the two ghost hands
    with pytest.raises(RuleError):
        g.pick(loser.id, 2)                              # a hand already played
    g.pick(loser.id, 3)
    other = next(p for p in g.players if p.id != loser.id)
    g.pick(other.id, 1)
    play_out(g)
    assert g.phase == "over" and not g.view("p0")["can_play_ghosts"]
    with pytest.raises(RuleError, match="only be played once"):
        g.next_game("p0", ghosts=True)
    g.next_game("p1")                                    # a new deal
    assert g.phase == "pick" and g.round == "first" and g.game_no == 3


def test_ghost_hands_three_players_see_the_ghost_at_the_end() -> None:
    g = ghosts(3, seed=5)
    for pid, hand in (("p0", 1), ("p1", 3), ("p2", 0)):
        g.pick(pid, hand)
    assert "ghost_hands" not in g.view("p0")
    play_out(g)
    v = g.view("p2")
    assert v["phase"] == "over" and [x["index"] for x in v["ghost_hands"]] == [2]
    assert len(v["ghost_hands"][0]["cards"]) == 13 and not v["can_play_ghosts"]
    assert sum(p["books"] for p in v["players"]) == 13


def test_ghost_hands_need_two_or_three_people() -> None:
    with pytest.raises(RuleError):
        sp.Spades([("a", "A", False)], mode="ghosts")
    with pytest.raises(RuleError):
        sp.Spades([("a", "A", False), ("b", "B", False)], mode="computers")


# ── sessions through the hub's interface ────────────────────────────
def test_catalogue_lists_the_games_in_order() -> None:
    assert [g.id for g in CardGames().game_types()][:4] == ["countdown", "gofish", "spades", "euchre"]


def test_spades_session_fills_seats_with_bots_and_paces_them() -> None:
    s = SpadesGame().create([{"id": "me", "name": "Me"}], {}, 3)
    v = s.view("me")
    assert sum(1 for x in v["players"] if x["bot"]) == 3 and len(v["hand"]) == 13
    now = 100.0
    moved = 0
    while s.engine.current.id != "me" and moved < 10:
        assert s.tick(now)
        assert not s.tick(now)              # one move per step
        assert not s.tick(now + s.step_sec - 0.01)
        now += s.step_sec
        moved += 1
    assert s.engine.current.id == "me"


def test_spades_session_two_people_choose_computers_or_ghost_hands() -> None:
    two = [{"id": "a", "name": "A"}, {"id": "b", "name": "B"}]
    s = SpadesGame().create(two, {"empty_seats": "computers"}, 1)
    ids = [p.id for p in s.engine.players]
    assert ids[0] == "a" and ids[2] == "b"              # partners across
    g = SpadesGame().create(two, {"empty_seats": "ghost hands"}, 1)
    assert g.engine.mode == "ghosts" and g.view("a")["phase"] == "pick" and g.awaiting() == "a"
    g.apply("a", {"kind": "pick", "hand": 1})
    g.apply("b", {"kind": "pick", "hand": 2})
    assert g.view("a")["phase"] == "play"
    # the fair-deal check compares the first deal's fingerprint
    fresh = SpadesGame().create(two, {"empty_seats": "ghost hands"}, 1)
    first = fresh.view("a")
    assert g.deal_matches(first, "a") and not SpadesGame().create(two, {"empty_seats": "ghost hands"}, 2).deal_matches(first, "a")


def test_gofish_session_alone_gets_a_bot() -> None:
    s = GoFishGame().create([{"id": "me", "name": "Me"}], {"bots": 0}, 1)
    assert len(s.engine.seats) == 2 and s.engine.seats[1].bot
    with pytest.raises(RuleError):
        s.apply("me", {"kind": "steal"})


def test_leaving_turns_a_seat_into_a_bot() -> None:
    s = SpadesGame().create([{"id": "a", "name": "A"}, {"id": "b", "name": "B"}], {}, 1)
    s.player_left("b")
    assert next(x for x in s.engine.players if x.id == "b").bot


def test_every_card_game_shows_each_players_colour_and_picture() -> None:
    from domovoi_plugin_cards.games import CountdownGame

    people = [{"id": "a", "name": "A", "color": "#3d7fd9", "icon": "fox"},
              {"id": "b", "name": "B", "color": "#e0563b", "icon": "owl"}]
    cd = CountdownGame().create(people, {}, 1).view("a")["players"]
    gf_ = GoFishGame().create(people, {"bots": 1}, 1).view("a")["seats"]
    sp_ = SpadesGame().create(people, {}, 1).view("a")["players"]
    for rows in (cd, gf_, sp_):
        mine = next(r for r in rows if r["id"] == "a")
        assert mine["color"] == "#3d7fd9" and mine["icon"] == "fox"
    bot = next(r for r in gf_ if r["id"].startswith("bot-"))
    assert bot["icon"] and bot["color"]                 # computers get a picture too
