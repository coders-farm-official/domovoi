"""Euchre: the rules engine (pure Python, no I/O).

Four seats, always: partners sit across (seats 0+2 against 1+3). People
who'd rather not wait for a fourth get computer players in the empty seats.

* **The deal.** 24 cards (9 to Ace). Five each; the other four are the
  kitty, and its top card is turned up. The deal moves left every hand.
* **Picking trump, round one.** Starting left of the dealer, each player
  either tells the dealer to pick the turned card up (its suit is trump)
  or passes. The dealer may pick it up themselves. The dealer then takes
  the card and discards one, face down.
* **Round two.** The turned card goes face down and, again from the
  dealer's left, each player may name any other suit as trump, or pass.
* **Stuck dealer, or throw it in.** When the other three pass round two,
  the dealer must name a suit, or may ask to throw the hand in. The other
  three are asked in turn; if any one of them agrees, the cards are thrown
  in and the deal moves left. If none does, the dealer names a suit.
* **Going alone.** Whoever picks trump may play alone: their partner puts
  their hand down and sits the hand out.
* **Bowers.** The Jack of trump (the right bower) is the highest card; the
  other Jack of the same colour (the left bower) is next and counts as a
  trump, then A K Q 10 9 of trump. Other suits run A K Q J 10 9.
* **Play.** Five books. The player left of the dealer leads (skipping a
  partner who sits out). Follow the suit led if you can (the left bower
  follows trump, not its printed suit). The highest trump wins the book,
  else the highest card of the suit led; the book's winner leads next.
* **Points.** The team that picked trump (the makers) scores 1 for 3 or 4
  books and 2 for all five; alone, all five scores 4. Makers who take
  fewer than 3 are euchred: the other team scores 2. First to 10 wins.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import random
import secrets
from dataclasses import dataclass, field

from domovoi_plugin_cards.countdown import SUITS, Card, RuleError

RANKS = ["9", "10", "J", "Q", "K", "A"]
ORDER = {r: i for i, r in enumerate(RANKS)}
SUIT_ORDER = {"C": 0, "D": 1, "S": 2, "H": 3}
SAME_COLOUR = {"S": "C", "C": "S", "H": "D", "D": "H"}
BOOKS = 5
TO_WIN = 10
PHASES = ("order", "discard", "call", "vote", "play", "over")


@dataclass
class Player:
    id: str
    name: str
    bot: bool = False
    hand: list[Card] = field(default_factory=list)
    books: int = 0
    wins: int = 0


# ── cards and trump ──────────────────────────────────────────────────
def left_bower(trump: str) -> Card:
    return Card("J", SAME_COLOUR[trump])


def suit_of(c: Card, trump: str | None) -> str:
    """The suit a card plays as: the left bower is a trump."""
    if trump and c.rank == "J" and c.suit == SAME_COLOUR[trump]:
        return trump
    return c.suit


def power(c: Card, trump: str | None, led: str | None) -> int:
    """How strong a card is in a book (higher wins; 0 can't win it)."""
    if trump and c.rank == "J" and c.suit == trump:
        return 100                                     # the right bower
    if trump and c.rank == "J" and c.suit == SAME_COLOUR[trump]:
        return 99                                      # the left bower
    s = suit_of(c, trump)
    if s == trump:
        return 50 + ORDER[c.rank]
    if s == led:
        return 10 + ORDER[c.rank]
    return 0


def sort_hand(cards: list[Card], trump: str | None) -> list[Card]:
    """Suits together (trump last, its bowers on top), low to high."""
    def key(c: Card) -> tuple[int, int]:
        s = suit_of(c, trump)
        return (9 if s == trump else SUIT_ORDER[s], power(c, trump, s))
    return sorted(cards, key=key)


def strength(hand: list[Card], trump: str) -> float:
    """A computer's rough read of a hand with this suit as trump."""
    pts = 0.0
    trumps = 0
    for c in hand:
        p = power(c, trump, None)
        if p == 100:
            pts += 3.2
        elif p == 99:
            pts += 2.6
        elif p >= 50:
            pts += 1.0 + 0.25 * ORDER[c.rank]
        elif c.rank == "A":
            pts += 0.9
        if p >= 50:
            trumps += 1
    voids = len({"S", "H", "D", "C"} - {trump} - {suit_of(c, trump) for c in hand})
    return pts + 0.5 * trumps + 0.4 * voids


class Euchre:
    def __init__(self, players: list[tuple[str, str, bool]], seed: int | None = None,
                 to_win: int = TO_WIN) -> None:
        if len(players) != 4:
            raise RuleError("euchre is for four seats")
        if len({p[0] for p in players}) != 4:
            raise RuleError("player ids must be unique")
        self.rng = random.Random(seed)
        # deal_id's key: the table's seed, which never reaches a player's
        # view (a friend house learns it only when the deal is proved), so a
        # fresh session from the same seed gives the same fingerprint, but
        # a player can't try every way the 18 cards they can't see were
        # dealt against it (R8-MAIN151-2). No seed: a secret of our own.
        self._deal_key = (b"euchre-deal:" + str(seed).encode() if seed is not None
                          else secrets.token_bytes(32))
        self.players = [Player(i, n, b) for i, n, b in players]
        self.to_win = to_win
        self.score = [0, 0]
        self.game_no = 1
        self.hand_no = 0
        self.dealer = self.rng.randrange(4)
        self.log: list[dict] = []
        self.finished = False                 # the table never ends by itself: new games follow
        self.winners: list[str] = []
        self.last_hand: dict | None = None
        self._deal()

    # ── a deal ───────────────────────────────────────────────────────
    def _deal(self) -> None:
        self.hand_no += 1
        deck = [Card(r, s) for s in SUITS for r in RANKS]
        self.rng.shuffle(deck)
        for i, p in enumerate(self.players):
            p.hand = sort_hand(deck[i * 5:(i + 1) * 5], None)
            p.books = 0
        self.kitty = deck[20:]
        self.up: Card | None = self.kitty[0]        # turned up until round two
        self.turned_down: str | None = None
        self.trump: str | None = None
        self.maker: int | None = None
        self.alone = False
        self.out: int | None = None                 # the partner sitting out
        self.throw_refused = False
        self.votes: dict[str, bool] = {}
        self.trick: list[tuple[int, Card]] = []
        self.last_trick: list[tuple[int, Card]] = []
        self.book_no = 0
        self.phase = "order"
        self.turn = (self.dealer + 1) % 4
        self.dealt = [[c.rank + c.suit for c in p.hand] for p in self.players] + [[c.rank + c.suit for c in self.kitty]]
        self.log.append({"event": "deal", "game": self.game_no, "hand": self.hand_no,
                         "dealer": self.players[self.dealer].id, "up": self.up.to_dict()})

    def deal_id(self) -> str:
        """A fingerprint of the deal: shows two houses got the same cards
        without showing any of them. Keyed with the seed: unkeyed, the
        24-card deck leaves few enough deals to brute-force the hidden hands
        and the kitty from one's own hand."""
        msg = json.dumps(self.dealt).encode()
        return hmac.new(self._deal_key, msg, hashlib.sha256).hexdigest()[:16]

    @property
    def current(self) -> Player:
        return self.players[self.turn]

    def _idx(self, pid: str) -> int:
        for i, p in enumerate(self.players):
            if p.id == pid:
                return i
        raise RuleError("you're not at this table")

    def _mine(self, pid: str, *phases: str) -> int:
        if self.phase not in phases:
            raise RuleError("not now")
        if self.current.id != pid:
            raise RuleError("it isn't your turn")
        return self.turn

    @staticmethod
    def team(i: int) -> int:
        return i % 2

    # ── picking trump ────────────────────────────────────────────────
    def order(self, pid: str, alone: bool = False) -> None:
        """Round one: tell the dealer to pick the turned card up (the
        dealer's own "pick it up")."""
        i = self._mine(pid, "order")
        assert self.up is not None
        self.log.append({"event": "order", "player": pid, "alone": bool(alone), "suit": self.up.suit})
        self._set_trump(i, self.up.suit, alone)
        dealer = self.players[self.dealer]
        if self.out == self.dealer:
            # the dealer sits out: the turned card just shows trump
            self.log.append({"event": "kitty", "player": dealer.id})
            self.up = None
            self._begin_play()
            return
        dealer.hand.append(self.up)
        self.log.append({"event": "pickup", "player": dealer.id, "card": self.up.to_dict()})
        dealer.hand = sort_hand(dealer.hand, self.trump)
        self.up = None
        self.phase = "discard"
        self.turn = self.dealer

    def pass_(self, pid: str) -> None:
        i = self._mine(pid, "order", "call")
        if self.phase == "call" and i == self.dealer:
            raise RuleError("everyone passed: name a suit, or ask to throw it in")
        self.log.append({"event": "pass", "player": pid, "round": 1 if self.phase == "order" else 2})
        if self.phase == "order" and i == self.dealer:
            assert self.up is not None
            self.turned_down = self.up.suit
            self.log.append({"event": "turn_down", "player": pid, "suit": self.up.suit})
            self.up = None
            self.phase = "call"
        self.turn = (i + 1) % 4

    def discard(self, pid: str, rank: str, suit: str) -> None:
        i = self._mine(pid, "discard")
        p = self.players[i]
        card = next((c for c in p.hand if c.rank == rank and c.suit == suit), None)
        if card is None:
            raise RuleError("you don't hold that card")
        p.hand.remove(card)
        self.kitty[0] = card
        self.log.append({"event": "discard", "player": pid})      # face down: nobody else sees it
        self._begin_play()

    def call(self, pid: str, suit: str, alone: bool = False) -> None:
        """Round two (or a stuck dealer): name trump."""
        i = self._mine(pid, "call")
        if suit not in SUITS:
            raise RuleError("name a suit")
        if suit == self.turned_down:
            raise RuleError("that suit was turned down: name another")
        self.log.append({"event": "call", "player": pid, "suit": suit, "alone": bool(alone)})
        self._set_trump(i, suit, alone)
        self._begin_play()

    def ask_throw_in(self, pid: str) -> None:
        """A stuck dealer asks to throw the hand in instead of naming trump."""
        i = self._mine(pid, "call")
        if i != self.dealer:
            raise RuleError("only a stuck dealer can ask to throw it in")
        if self.throw_refused:
            raise RuleError("nobody wanted to throw it in: name a suit")
        self.votes = {}
        self.log.append({"event": "throw_ask", "player": pid})
        self.phase = "vote"
        self.turn = (i + 1) % 4

    def vote(self, pid: str, agree: bool) -> None:
        """Throw it in? One yes from the other three is enough."""
        i = self._mine(pid, "vote")
        self.votes[pid] = bool(agree)
        self.log.append({"event": "vote", "player": pid, "agree": bool(agree)})
        if agree:
            self.log.append({"event": "thrown_in", "player": self.players[self.dealer].id, "by": pid})
            self.dealer = (self.dealer + 1) % 4
            self._deal()
            return
        nxt = (i + 1) % 4
        if nxt == self.dealer:
            self.throw_refused = True
            self.log.append({"event": "stuck", "player": self.players[self.dealer].id})
            self.phase = "call"
        self.turn = nxt

    def _set_trump(self, i: int, suit: str, alone: bool) -> None:
        self.trump = suit
        self.maker = i
        self.alone = bool(alone)
        self.out = (i + 2) % 4 if alone else None
        for p in self.players:
            p.hand = sort_hand(p.hand, suit)

    def _begin_play(self) -> None:
        self.phase = "play"
        self.turn = self._next_seat(self.dealer)
        if self.out is not None:
            self.log.append({"event": "alone", "player": self.players[self.maker].id,
                             "out": self.players[self.out].id})

    def _next_seat(self, i: int) -> int:
        j = (i + 1) % 4
        return (j + 1) % 4 if j == self.out else j

    # ── play ─────────────────────────────────────────────────────────
    def legal(self, i: int) -> list[Card]:
        hand = self.players[i].hand
        if self.phase == "discard" and i == self.dealer:
            return list(hand)
        if self.phase != "play" or i == self.out:
            return []
        if not self.trick:
            return list(hand)
        led = suit_of(self.trick[0][1], self.trump)
        follow = [c for c in hand if suit_of(c, self.trump) == led]
        return follow or list(hand)

    def play(self, pid: str, rank: str, suit: str) -> None:
        i = self._mine(pid, "play")
        p = self.players[i]
        card = next((c for c in p.hand if c.rank == rank and c.suit == suit), None)
        if card is None:
            raise RuleError("you don't hold that card")
        if card not in self.legal(i):
            raise RuleError("you must follow suit")
        p.hand.remove(card)
        self.trick.append((i, card))
        self.log.append({"event": "play", "player": pid, "card": card.to_dict()})
        if len(self.trick) < (3 if self.out is not None else 4):
            self.turn = self._next_seat(i)
            return
        w = self._trick_winner()
        self.players[w].books += 1
        self.book_no += 1
        self.log.append({"event": "book", "player": self.players[w].id, "book": self.book_no})
        self.last_trick, self.trick = self.trick, []
        self.turn = w
        if self.book_no == BOOKS:
            self._score_hand()

    def _trick_winner(self) -> int:
        led = suit_of(self.trick[0][1], self.trump)
        return max(self.trick, key=lambda e: power(e[1], self.trump, led))[0]

    def team_books(self) -> list[int]:
        return [self.players[0].books + self.players[2].books, self.players[1].books + self.players[3].books]

    # ── a hand's points, and what comes next ─────────────────────────
    def _score_hand(self) -> None:
        assert self.maker is not None
        makers = self.team(self.maker)
        got = self.team_books()[makers]
        if got < 3:
            to, pts = 1 - makers, 2
        else:
            to, pts = makers, (4 if self.alone else 2) if got == BOOKS else 1
        self.score[to] += pts
        self.last_hand = {"makers": makers, "maker": self.players[self.maker].id, "trump": self.trump,
                          "alone": self.alone, "books": self.team_books(), "to": to, "points": pts,
                          "euchred": got < 3, "march": got == BOOKS, "score": list(self.score)}
        self.log.append({"event": "hand_over", **self.last_hand})
        if max(self.score) >= self.to_win:
            t = 0 if self.score[0] >= self.to_win else 1
            self.winners = [self.players[t].id, self.players[t + 2].id]
            for k in (t, t + 2):
                self.players[k].wins += 1
            self.phase = "over"
            self.log.append({"event": "game_over", "game": self.game_no, "winners": self.winners,
                             "score": list(self.score)})
            return
        self.dealer = (self.dealer + 1) % 4
        self._deal()

    def next_game(self, pid: str) -> None:
        if self.phase != "over":
            raise RuleError("the game isn't over")
        if pid not in {p.id for p in self.players if not p.bot}:
            raise RuleError("you're not at this table")
        self.game_no += 1
        self.hand_no = 0
        self.score = [0, 0]
        self.winners = []
        self.last_hand = None
        self.dealer = (self.dealer + 1) % 4
        self._deal()

    # ── computer players ─────────────────────────────────────────────
    def bot_act(self) -> bool:
        """Make the current player's move if it is a computer. True if it moved."""
        if self.phase == "over" or not self.current.bot:
            return False
        i, p = self.turn, self.current
        if self.phase == "order":
            assert self.up is not None
            s = self.up.suit
            hand = list(p.hand)
            if i == self.dealer:                       # would pick it up and drop the worst
                hand = sorted(hand + [self.up], key=lambda c: power(c, s, c.suit))[1:]
            st = strength(hand, s)
            if i != self.dealer:
                bump = 0.6 * (power(self.up, s, None) >= 99) + 0.4
                st += bump if self.team(i) == self.team(self.dealer) else -bump
            if st >= 7.0:
                self.order(p.id, alone=st >= 11.5 and any(power(c, s, None) == 100 for c in hand))
            else:
                self.pass_(p.id)
            return True
        if self.phase == "discard":
            self.discard(p.id, *self._bot_discard(p.hand))
            return True
        if self.phase == "call":
            options = [s for s in SUITS if s != self.turned_down]
            best = max(options, key=lambda s: strength(p.hand, s))
            st = strength(p.hand, best)
            if i != self.dealer and st < 6.5:
                self.pass_(p.id)
            elif i == self.dealer and st < 4.5 and not self.throw_refused:
                self.ask_throw_in(p.id)
            else:
                self.call(p.id, best, alone=st >= 11.5 and any(power(c, best, None) == 100 for c in p.hand))
            return True
        if self.phase == "vote":
            options = [s for s in SUITS if s != self.turned_down]
            st = max(strength(p.hand, s) for s in options)
            partner = self.team(i) == self.team(self.dealer)
            # a partner spares the dealer a weak call; the others agree only
            # when their own hands are weak too (a fair new deal)
            self.vote(p.id, st < (6.0 if partner else 3.5))
            return True
        card = self._bot_card(i)
        self.play(p.id, card.rank, card.suit)
        return True

    def _bot_discard(self, hand: list[Card]) -> tuple[str, str]:
        t = self.trump
        off = [c for c in hand if suit_of(c, t) != t and c.rank != "A"]
        pool = off or [c for c in hand if suit_of(c, t) != t] or hand
        # short-suit: drop from the suit held least, then the lowest card
        counts = {s: sum(1 for c in hand if suit_of(c, t) == s) for s in SUITS}
        c = min(pool, key=lambda c: (counts[suit_of(c, t)], power(c, t, c.suit)))
        return c.rank, c.suit

    def _bot_card(self, i: int) -> Card:
        t = self.trump
        legal = self.legal(i)
        if not self.trick:
            trumps = [c for c in legal if suit_of(c, t) == t]
            if self.team(i) == self.team(self.maker) and trumps and max(power(c, t, None) for c in trumps) >= 99:
                return max(trumps, key=lambda c: power(c, t, None))        # draw trump with a bower
            aces = [c for c in legal if c.rank == "A" and suit_of(c, t) != t]
            if aces:
                return aces[0]
            return min(legal, key=lambda c: (suit_of(c, t) == t, power(c, t, c.suit)))
        led = suit_of(self.trick[0][1], t)
        best = max(power(c, t, led) for _, c in self.trick)
        partner_winning = self._trick_winner() == (i + 2) % 4
        winners = [c for c in legal if power(c, t, led) > best]
        if winners and not partner_winning:
            return min(winners, key=lambda c: power(c, t, led))
        return min(legal, key=lambda c: (suit_of(c, t) == t, power(c, t, led), ORDER[c.rank]))

    # ── what a player may see ────────────────────────────────────────
    def view(self, viewer: str | None) -> dict:
        me = next((i for i, p in enumerate(self.players) if p.id == viewer), None)
        mine = me is not None and self.turn == me and self.phase != "over"
        v: dict = {
            "game": "euchre",
            "phase": self.phase,
            "game_no": self.game_no,
            "hand_no": self.hand_no,
            "turn": self.current.id if self.phase != "over" else None,
            "you": viewer,
            "dealer": self.players[self.dealer].id,
            "up": self.up.to_dict() if self.up else None,
            "turned_down": self.turned_down,
            "trump": self.trump,
            "maker": self.players[self.maker].id if self.maker is not None else None,
            "alone": self.alone,
            "out": self.players[self.out].id if self.out is not None else None,
            "book_no": self.book_no,
            "books_total": BOOKS,
            "to_win": self.to_win,
            "score": list(self.score),
            "team_books": self.team_books(),
            "deal_id": self.deal_id(),
            "hand": [c.to_dict() for c in self.players[me].hand] if me is not None else [],
            "legal": [c.to_dict() for c in self.legal(me)] if mine and self.phase in ("play", "discard") else [],
            "can_call": [s for s in SUITS if s != self.turned_down] if mine and self.phase == "call" else [],
            "can_pass": mine and self.phase in ("order", "call") and not (self.phase == "call" and me == self.dealer),
            "can_throw_in": mine and self.phase == "call" and me == self.dealer and not self.throw_refused,
            "throw_refused": self.throw_refused,
            "votes": dict(self.votes),
            "trick": [{"player": self.players[i].id, "card": c.to_dict()} for i, c in self.trick],
            "last_trick": [{"player": self.players[i].id, "card": c.to_dict()} for i, c in self.last_trick],
            "players": [
                {"id": p.id, "name": p.name, "bot": p.bot, "team": self.team(i), "books": p.books,
                 "cards": len(p.hand), "wins": p.wins, "out": i == self.out, "dealer": i == self.dealer}
                for i, p in enumerate(self.players)
            ],
            "last_hand": self.last_hand,
            "winners": self.winners,
        }
        return v
