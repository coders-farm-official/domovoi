"""Euchre: the engine's rules, and its hub session."""

from __future__ import annotations

import pytest

from domovoi_plugin_cards import euchre as eu
from domovoi_plugin_cards.countdown import Card, RuleError
from domovoi_plugin_cards.games import CardGames, EuchreGame


def c(text: str) -> Card:
    return Card(text[:-1], text[-1])


def table(bots=False, seed=1):
    return eu.Euchre([(f"p{i}", f"P{i}", bots) for i in range(4)], seed=seed)


def rig(g, hands, up="9H", dealer=3):
    """Set the cards: four hands of five (seat order) and the turned card."""
    g.dealer = dealer
    for p, h in zip(g.players, hands):
        p.hand = [c(x) for x in h]
    g.up = c(up)
    g.kitty = [g.up, c("9C"), c("10C"), c("QC")]
    g.phase, g.turn, g.turned_down, g.trump = "order", (dealer + 1) % 4, None, None


HANDS = [
    ["JH", "JD", "AH", "KS", "9C"],    # p0: both bowers if hearts are trump
    ["AS", "QS", "10D", "9D", "KC"],
    ["KH", "QH", "AD", "JS", "10S"],
    ["10H", "AC", "KD", "QD", "JC"],
]


# ── the deal ─────────────────────────────────────────────────────────
def test_the_deal_is_24_cards_five_each_and_one_turned_up() -> None:
    g = table()
    seen = [x for p in g.players for x in p.hand] + g.kitty
    assert len(seen) == 24 and len(set(seen)) == 24
    assert all(len(p.hand) == 5 for p in g.players) and g.up == g.kitty[0]
    assert {x.rank for x in seen} == {"9", "10", "J", "Q", "K", "A"}
    assert g.phase == "order" and g.turn == (g.dealer + 1) % 4


# ── bowers and following suit ────────────────────────────────────────
def test_right_and_left_bowers_top_trump_and_the_left_follows_trump() -> None:
    t = "H"
    assert eu.power(c("JH"), t, "S") > eu.power(c("JD"), t, "S") > eu.power(c("AH"), t, "S")
    assert eu.suit_of(c("JD"), t) == "H" and eu.suit_of(c("JS"), t) == "S"
    assert eu.power(c("AS"), t, "S") > eu.power(c("KS"), t, "S") > eu.power(c("AD"), t, "S") == 0
    g = table()
    rig(g, HANDS)
    g.order("p0")                                    # hearts; dealer p3 picks up the 9H
    g.discard("p3", "J", "C")
    assert g.phase == "play" and g.turn == 0 and g.trump == "H"
    g.play("p0", "A", "H")                          # hearts led
    # p1 holds no heart (its Jack of diamonds would be one), so anything goes
    assert {x.rank + x.suit for x in g.legal(1)} == {"AS", "QS", "10D", "9D", "KC"}


def test_left_bower_must_be_played_on_a_trump_lead_not_its_own_suit() -> None:
    g = table()
    rig(g, [["AH", "9S", "9C", "10C", "QC"], ["JD", "AD", "KS", "QS", "10S"],
            ["KH", "QH", "JS", "AS", "AC"], ["10H", "KC", "KD", "QD", "9D"]])
    g.order("p0")                                    # hearts
    g.discard("p3", "K", "C")
    g.play("p0", "A", "H")
    assert [x.rank + x.suit for x in g.legal(1)] == ["JD"]            # its only "heart"
    g.play("p1", "J", "D")
    g.play("p2", "K", "H")
    g.play("p3", "9", "H")
    assert g.players[1].books == 1                                   # the left bower beat the ace


def test_follow_suit_is_enforced() -> None:
    g = table()
    rig(g, HANDS)
    g.order("p0")
    g.discard("p3", "J", "C")
    g.play("p0", "K", "S")
    with pytest.raises(RuleError):
        g.play("p1", "K", "C")                      # p1 holds spades
    g.play("p1", "A", "S")
    assert g.turn == 2


# ── picking trump ────────────────────────────────────────────────────
def test_round_one_order_up_dealer_picks_up_and_discards_face_down() -> None:
    g = table()
    rig(g, HANDS)
    g.pass_("p0")
    g.order("p1")
    assert g.trump == "H" and g.maker == 1 and g.phase == "discard" and g.turn == 3
    assert len(g.players[3].hand) == 6 and c("9H") in g.players[3].hand
    assert g.view("p3")["legal"] and not g.view("p0")["legal"]
    g.discard("p3", "A", "C")
    assert len(g.players[3].hand) == 5 and g.phase == "play" and g.turn == 0
    assert g.log[-1]["event"] in ("discard", "alone") and "card" not in g.log[-1]


def test_round_two_names_another_suit_never_the_turned_down_one() -> None:
    g = table()
    rig(g, HANDS)
    for p in ("p0", "p1", "p2", "p3"):
        g.pass_(p)
    assert g.phase == "call" and g.turned_down == "H" and g.up is None and g.turn == 0
    with pytest.raises(RuleError):
        g.call("p0", "H")
    g.pass_("p0")
    g.call("p1", "S")
    assert g.trump == "S" and g.maker == 1 and g.phase == "play" and g.turn == 0


def test_stuck_dealer_can_name_trump_but_not_pass() -> None:
    g = table()
    rig(g, HANDS)
    for p in ("p0", "p1", "p2", "p3", "p0", "p1", "p2"):
        g.pass_(p)
    assert g.turn == 3 and g.view("p3")["can_throw_in"] and not g.view("p3")["can_pass"]
    with pytest.raises(RuleError):
        g.pass_("p3")
    g.call("p3", "D")
    assert g.trump == "D" and g.maker == 3


def test_throw_in_needs_one_yes_from_the_other_three() -> None:
    g = table()
    rig(g, HANDS)
    for p in ("p0", "p1", "p2", "p3", "p0", "p1", "p2"):
        g.pass_(p)
    hand_no = g.hand_no
    g.ask_throw_in("p3")
    assert g.phase == "vote" and g.turn == 0
    g.vote("p0", False)
    g.vote("p1", True)                               # one yes is enough
    assert g.hand_no == hand_no + 1 and g.dealer == 0 and g.phase == "order"
    assert [e["event"] for e in g.log[-3:]] == ["vote", "thrown_in", "deal"]


def test_throw_in_refused_by_all_three_leaves_the_dealer_stuck() -> None:
    g = table()
    rig(g, HANDS)
    for p in ("p0", "p1", "p2", "p3", "p0", "p1", "p2"):
        g.pass_(p)
    g.ask_throw_in("p3")
    for p in ("p0", "p1", "p2"):
        g.vote(p, False)
    assert g.phase == "call" and g.turn == 3 and g.throw_refused
    with pytest.raises(RuleError):
        g.ask_throw_in("p3")
    g.call("p3", "C")
    assert g.trump == "C"


def test_only_the_stuck_dealer_can_ask_to_throw_it_in() -> None:
    g = table()
    rig(g, HANDS)
    with pytest.raises(RuleError):
        g.ask_throw_in("p0")


# ── going alone and points ───────────────────────────────────────────
def test_going_alone_sits_the_partner_out_and_a_march_scores_four() -> None:
    g = table()
    rig(g, [["JH", "JD", "AH", "KH", "QH"], ["AS", "QS", "10D", "9D", "KC"],
            ["10H", "QD", "AD", "JS", "10S"], ["9S", "AC", "KD", "KS", "JC"]], up="9H", dealer=3)
    g.order("p0", alone=True)
    assert g.out == 2 and g.phase == "discard"
    g.discard("p3", "J", "C")
    assert g.turn == 0
    for _ in range(5):
        while g.phase == "play" and g.book_no < 5:
            i = g.turn
            assert i != 2                                 # the partner never plays
            card = g.legal(i)[0] if i else max(g.legal(i), key=lambda x: eu.power(x, "H", None))
            before = g.book_no
            g.play(g.players[i].id, card.rank, card.suit)
            if g.book_no != before or g.hand_no != 1:
                break
    assert g.score == [4, 0] and g.last_hand["march"] and g.last_hand["alone"]


def test_dealers_partner_alone_means_the_dealer_does_not_pick_up() -> None:
    g = table()
    rig(g, HANDS, dealer=3)
    g.pass_("p0")
    g.order("p1", alone=True)                       # p1's partner is p3, the dealer
    assert g.out == 3 and g.phase == "play" and len(g.players[3].hand) == 5 and g.turn == 0


@pytest.mark.parametrize("books,points,to", [(3, 1, 0), (4, 1, 0), (5, 2, 0), (2, 2, 1), (0, 2, 1)])
def test_points_for_a_hand(books, points, to) -> None:
    g = table()
    g.maker, g.alone = 0, False
    g.players[0].books, g.players[1].books = books, 5 - books
    g.book_no = 5
    g._score_hand()
    assert g.score[to] == points and g.score[1 - to] == 0
    assert g.last_hand["euchred"] == (books < 3)


def test_first_team_to_ten_wins_and_a_new_game_resets_the_score() -> None:
    g = table()
    g.score = [9, 4]
    g.maker, g.alone = 1, False
    g.players[1].books = 1
    g.players[0].books = 4
    g._score_hand()                                  # makers euchred: +2 to team 0
    assert g.phase == "over" and g.winners == ["p0", "p2"] and g.players[0].wins == 1
    with pytest.raises(RuleError):
        g.play("p0", "9", "H")
    g.next_game("p1")
    assert g.score == [0, 0] and g.game_no == 2 and g.phase == "order"


# ── computers ────────────────────────────────────────────────────────
@pytest.mark.parametrize("seed", range(12))
def test_four_computers_play_a_whole_game_to_ten(seed) -> None:
    g = table(bots=True, seed=seed)
    for _ in range(5000):
        if g.phase == "over":
            break
        assert g.bot_act()
    assert g.phase == "over" and max(g.score) >= 10
    events = [e["event"] for e in g.log]
    assert "hand_over" in events and events[-1] == "game_over"
    books = [e for e in g.log if e["event"] == "hand_over"]
    assert all(sum(h["books"]) == 5 for h in books)


# ── the hub session ──────────────────────────────────────────────────
def test_catalogue_has_euchre_after_spades() -> None:
    assert [x.id for x in CardGames().game_types()][:4] == ["countdown", "gofish", "spades", "euchre"]


def test_session_fills_seats_and_paces_the_computers() -> None:
    s = EuchreGame().create([{"id": "me", "name": "Me"}], {}, 3)
    v = s.view("me")
    assert sum(1 for x in v["players"] if x["bot"]) == 3 and len(v["hand"]) == 5
    assert v["up"] and v["phase"] == "order"
    now = 100.0
    for _ in range(12):
        if s.awaiting() == "me" or s.engine.phase == "over":
            break
        assert s.tick(now)
        assert not s.tick(now + s.step_sec - 0.01)       # one move per step
        now += s.step_sec
    assert s.awaiting() == "me"


def test_session_two_people_are_partners_and_moves_go_through() -> None:
    two = [{"id": "a", "name": "A"}, {"id": "b", "name": "B"}]
    s = EuchreGame().create(two, {}, 1)
    ids = [p.id for p in s.engine.players]
    assert ids[0] == "a" and ids[2] == "b"
    with pytest.raises(RuleError):
        s.apply("a", {"kind": "vote", "agree": "yes"})
    with pytest.raises(RuleError):
        s.apply("a", {"kind": "shuffle"})
    fresh = EuchreGame().create(two, {}, 1)
    assert fresh.deal_matches(s.view("a"), "a")
    assert not EuchreGame().create(two, {}, 2).deal_matches(s.view("a"), "a")


def test_deal_id_is_keyed_so_the_cards_alone_do_not_give_it() -> None:
    """R8-MAIN151-2: the fingerprint can't be recomputed from the dealt
    cards (an unkeyed hash of a 24-card deal is brute-forceable from one's
    own hand), yet the same seed still deals the same fingerprint."""
    import hashlib
    import json

    two = [{"id": "a", "name": "A"}, {"id": "b", "name": "B"}]
    s = EuchreGame().create(two, {}, 7)
    g = s.engine
    did = s.view("a")["deal_id"]
    assert did == g.deal_id() and len(did) == 16
    assert did != hashlib.sha256(json.dumps(g.dealt).encode()).hexdigest()[:16]
    # Two engines dealt the very same cards under different keys disagree.
    other = EuchreGame().create(two, {}, 7).engine
    other._deal_key = b"another table"
    assert other.dealt == g.dealt and other.deal_id() != did
    # No seed: a key of its own, never one an outsider can name.
    unseeded = eu.Euchre([("a", "A", False), ("b", "B", True), ("c", "C", True), ("d", "D", True)])
    assert len(unseeded._deal_key) == 32
    # The friend-house check (same seed, fresh session) still matches.
    assert EuchreGame().create(two, {}, 7).deal_matches(s.view("a"), "a")
    assert EuchreGame.online_version == 2


def test_a_player_who_leaves_is_played_for() -> None:
    s = EuchreGame().create([{"id": "a", "name": "A"}, {"id": "b", "name": "B"},
                             {"id": "c", "name": "C"}, {"id": "d", "name": "D"}], {}, 5)
    s.player_left(s.engine.current.id)
    assert s.tick(10.0)


def test_views_hide_other_hands_and_the_discard() -> None:
    s = EuchreGame().create([{"id": "me", "name": "Me", "color": "#3d7fd9", "icon": "fox"}], {}, 2)
    v = s.view("me")
    assert "hand" in v and all("hand" not in p for p in v["players"])
    mine = next(r for r in v["players"] if r["id"] == "me")
    assert mine["color"] == "#3d7fd9" and mine["icon"] == "fox"
