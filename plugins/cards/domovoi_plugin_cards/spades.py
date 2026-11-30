"""Spades: the rules engine (pure Python, no I/O). House rules.

No bidding and no points: a game is one deal of 13 books. Whoever takes
the most books wins the game; the table keeps a tally of games won.

* Four hands of 13 are always dealt.
* **Four hands in play** (four people, or computer players filling the
  empty seats): partners sit across (seats 0+2 vs 1+3) and play as a team;
  the team with more books wins (13 books: never a tie).
* **Ghost hands** (two or three people who'd rather not play with
  computers): the four hands are dealt face down and each player picks one
  in turn; the hands nobody picked are set aside unseen. Each player plays
  for themselves; the most books wins (a tie shares the win).

  - Two players: after the first game they may play the two ghost hands
    (each picks one, the loser of the first game first) or deal again.
  - Three players: the ghost hand is shown at the end; no replay.

* Play: follow suit if you can. Spades are trump. Spades can't be led until
  "broken" (a spade was played on another suit), unless you hold only
  spades. Highest spade wins the book, else the highest card of the suit
  led. The book's winner leads next. The first lead rotates game to game.
"""

from __future__ import annotations

import hashlib
import json
import random
from dataclasses import dataclass, field

from domovoi_plugin_cards.countdown import RANKS, SUITS, Card, RuleError

ORDER = {r: i for i, r in enumerate(["2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K", "A"])}
SUIT_ORDER = {"C": 0, "D": 1, "S": 2, "H": 3}
MODES = ("computers", "ghosts")
BOOKS = 13


@dataclass
class Player:
    id: str
    name: str
    bot: bool = False
    hand_index: int | None = None        # which of the four dealt hands they play
    hand: list[Card] = field(default_factory=list)
    books: int = 0
    books_last: int = 0                   # books in the last game (who picks first next)
    wins: int = 0


def _sorted(cards: list[Card]) -> list[Card]:
    return sorted(cards, key=lambda c: (SUIT_ORDER[c.suit], ORDER[c.rank]))


class Spades:
    def __init__(self, players: list[tuple[str, str, bool]], *, mode: str = "computers",
                 seed: int | None = None) -> None:
        if mode not in MODES:
            raise RuleError("seats are filled by computers or left as ghost hands")
        if mode == "computers" and len(players) != 4:
            raise RuleError("with computer players, all four seats are filled")
        if mode == "ghosts" and not 2 <= len(players) <= 3:
            raise RuleError("ghost hands are for two or three players")
        if len({p[0] for p in players}) != len(players):
            raise RuleError("player ids must be unique")
        self.rng = random.Random(seed)
        self.mode = mode
        self.players = [Player(i, n, b) for i, n, b in players]
        self.teams = len(self.players) == 4
        self.game_no = 0
        self.log: list[dict] = []
        self.finished = False                 # the table never ends by itself: new games follow
        self.winners: list[str] = []
        self.ghost_round_played = False
        self._new_deal()

    # ── a deal ───────────────────────────────────────────────────────
    def _new_deal(self) -> None:
        deck = [Card(r, s) for s in SUITS for r in RANKS]
        self.rng.shuffle(deck)
        self.hands: list[list[Card]] = [_sorted(deck[i * 13:(i + 1) * 13]) for i in range(4)]
        self.round = "first"                  # "first", or "ghosts" (the two-player replay)
        self.ghost_round_played = False
        self._start_game()

    def _start_game(self) -> None:
        self.game_no += 1
        self.winners = []
        for p in self.players:
            p.books, p.hand, p.hand_index = 0, [], None
        self.trick: list[tuple[int, Card]] = []
        self.last_trick: list[tuple[int, Card]] = []
        self.broken = False
        self.book_no = 0
        n = len(self.players)
        self.first = (self.game_no - 1) % n          # who picks or leads first rotates
        self.log.append({"event": "deal", "game": self.game_no, "round": self.round})
        if self.mode == "computers":
            for i, p in enumerate(self.players):
                self._take(p, i)
            self._begin_play()
        else:
            self.phase = "pick"
            self.turn = self.first
            if self.round == "ghosts":
                # the one who lost the first game picks first
                loser = min(range(n), key=lambda i: (self.players[i].books_last, i))
                self.turn = loser

    def _take(self, p: Player, index: int) -> None:
        p.hand_index = index
        p.hand = list(self.hands[index])

    def available(self) -> list[int]:
        if self.round == "ghosts":
            return [i for i in self.ghost_indices() if i not in self._taken()]
        return [i for i in range(4) if i not in self._taken()]

    def _taken(self) -> set[int]:
        return {p.hand_index for p in self.players if p.hand_index is not None}

    def ghost_indices(self) -> list[int]:
        """The hands nobody played in the first game of this deal."""
        return [i for i in range(4) if i not in self.first_hands]

    def _begin_play(self) -> None:
        if self.round == "first":
            self.first_hands = sorted(p.hand_index for p in self.players)
        self.phase = "play"
        self.turn = self.first

    @property
    def current(self) -> Player:
        return self.players[self.turn]

    def deal_id(self) -> str:
        """A fingerprint of the deal: shows two houses got the same cards
        without showing any of them."""
        raw = json.dumps([[c.rank + c.suit for c in h] for h in self.hands])
        return hashlib.sha256(raw.encode()).hexdigest()[:16]

    # ── picking a hand (ghost hands) ─────────────────────────────────
    def pick(self, pid: str, index: int) -> None:
        if self.phase != "pick":
            raise RuleError("not now: hands are picked before play")
        if self.current.id != pid:
            raise RuleError("it isn't your pick")
        if not isinstance(index, int) or index not in self.available():
            raise RuleError("pick one of the face-down hands still on the table")
        p = self.current
        self._take(p, index)
        self.log.append({"event": "pick", "player": pid, "hand": index})
        n = len(self.players)
        if all(x.hand_index is not None for x in self.players):
            self._begin_play()
        else:
            self.turn = (self.turn + 1) % n
            while self.players[self.turn].hand_index is not None:
                self.turn = (self.turn + 1) % n

    # ── play ─────────────────────────────────────────────────────────
    def legal(self, i: int) -> list[Card]:
        hand = self.players[i].hand
        if self.trick:
            led = self.trick[0][1].suit
            follow = [c for c in hand if c.suit == led]
            return follow or list(hand)
        if self.broken or all(c.suit == "S" for c in hand):
            return list(hand)
        return [c for c in hand if c.suit != "S"]

    def play(self, pid: str, rank: str, suit: str) -> None:
        if self.phase != "play":
            raise RuleError("not now")
        if self.current.id != pid:
            raise RuleError("it is not your turn")
        p = self.current
        card = next((c for c in p.hand if c.rank == rank and c.suit == suit), None)
        if card is None:
            raise RuleError("you don't hold that card")
        if card not in self.legal(self.turn):
            if self.trick:
                raise RuleError("you must follow suit")
            raise RuleError("spades aren't broken yet")
        p.hand.remove(card)
        broke = card.suit == "S" and not self.broken
        if broke:
            self.broken = True
        self.trick.append((self.turn, card))
        self.log.append({"event": "play", "player": pid, "card": card.to_dict()})
        if broke:
            self.log.append({"event": "broken", "player": pid})
        n = len(self.players)
        if len(self.trick) < n:
            self.turn = (self.turn + 1) % n
            return
        winner = self._trick_winner()
        self.players[winner].books += 1
        self.book_no += 1
        self.log.append({"event": "book", "player": self.players[winner].id, "book": self.book_no})
        self.last_trick, self.trick = self.trick, []
        self.turn = winner
        if not any(x.hand for x in self.players):
            self._end_game()

    def _trick_winner(self) -> int:
        led = self.trick[0][1].suit

        def strength(entry: tuple[int, Card]) -> tuple[int, int]:
            c = entry[1]
            return (2 if c.suit == "S" else 1 if c.suit == led else 0, ORDER[c.rank])

        return max(self.trick, key=strength)[0]

    # ── the end of a game, and what comes next ───────────────────────
    def team_books(self) -> list[int]:
        return [self.players[0].books + self.players[2].books, self.players[1].books + self.players[3].books]

    def _end_game(self) -> None:
        if self.teams:
            tb = self.team_books()
            t = 0 if tb[0] > tb[1] else 1
            self.winners = [self.players[t].id, self.players[t + 2].id]
        else:
            best = max(p.books for p in self.players)
            self.winners = [p.id for p in self.players if p.books == best]
        for p in self.players:
            p.books_last = p.books
            if p.id in self.winners:
                p.wins += 1
        if self.round == "ghosts":
            self.ghost_round_played = True
        self.phase = "over"
        self.turn = 0
        self.log.append({"event": "game_over", "game": self.game_no, "winners": self.winners,
                         "books": {p.id: p.books for p in self.players}})

    def can_play_ghosts(self) -> bool:
        return (self.phase == "over" and self.mode == "ghosts" and len(self.players) == 2
                and self.round == "first")

    def next_game(self, pid: str, ghosts: bool = False) -> None:
        if self.phase != "over":
            raise RuleError("the game isn't over")
        if pid not in {p.id for p in self.players if not p.bot}:
            raise RuleError("you're not at this table")
        if ghosts:
            if not self.can_play_ghosts():
                raise RuleError("the ghost hands can only be played once, by two players")
            self.round = "ghosts"
            self._start_game()
        else:
            self._new_deal()

    # ── computer players ─────────────────────────────────────────────
    def bot_act(self) -> bool:
        """Make the current player's move if it is a computer. True if it moved."""
        if self.phase != "play" or not self.current.bot:
            return False
        i, p = self.turn, self.current
        legal = self.legal(i)
        if self.trick:
            led = self.trick[0][1].suit
            partner_winning = (self.teams and len(self.trick) >= 2
                               and self._trick_winner() == (i + 2) % 4)
            current_best = max(
                self.trick,
                key=lambda e: (2 if e[1].suit == "S" else 1 if e[1].suit == led else 0, ORDER[e[1].rank]),
            )[1]

            def beats(c: Card) -> bool:
                if c.suit == current_best.suit:
                    return ORDER[c.rank] > ORDER[current_best.rank]
                return c.suit == "S" and current_best.suit != "S"

            winners = [c for c in legal if beats(c)]
            if winners and not partner_winning:
                card = min(winners, key=lambda c: (c.suit == "S", ORDER[c.rank]))
            else:
                card = min(legal, key=lambda c: (c.suit == "S", ORDER[c.rank]))
        else:
            card = max(legal, key=lambda c: (c.suit != "S", ORDER[c.rank]))
        self.play(p.id, card.rank, card.suit)
        return True

    # ── what a player may see ────────────────────────────────────────
    def view(self, viewer: str | None) -> dict:
        me = next((i for i, p in enumerate(self.players) if p.id == viewer), None)
        v: dict = {
            "game": "spades",
            "mode": self.mode,
            "teams": self.teams,
            "phase": self.phase,
            "round": self.round,
            "game_no": self.game_no,
            "turn": self.current.id if self.phase in ("pick", "play") else None,
            "you": viewer,
            "broken": self.broken,
            "book_no": self.book_no,
            "books_total": BOOKS,
            "deal_id": self.deal_id(),
            "hand": [c.to_dict() for c in self.players[me].hand] if me is not None else [],
            "legal": [c.to_dict() for c in self.legal(me)]
            if me is not None and self.phase == "play" and self.turn == me else [],
            "trick": [{"player": self.players[i].id, "card": c.to_dict()} for i, c in self.trick],
            "last_trick": [{"player": self.players[i].id, "card": c.to_dict()} for i, c in self.last_trick],
            "players": [
                {"id": p.id, "name": p.name, "bot": p.bot, "team": (i % 2) if self.teams else None,
                 "books": p.books, "cards": len(p.hand), "wins": p.wins, "hand_index": p.hand_index}
                for i, p in enumerate(self.players)
            ],
            "winners": self.winners,
            "can_play_ghosts": self.can_play_ghosts(),
        }
        if self.phase == "pick":
            taken = {p.hand_index: p.id for p in self.players if p.hand_index is not None}
            pool = self.ghost_indices() if self.round == "ghosts" else list(range(4))
            v["pick"] = [{"index": i, "taken_by": taken.get(i)} for i in pool]
        if self.teams:
            v["team_books"] = self.team_books()
        if self.phase == "over" and self.mode == "ghosts" and len(self.players) == 3:
            # three players: the hand nobody picked is shown at the end
            ghost = [i for i in range(4) if i not in self.first_hands]
            v["ghost_hands"] = [{"index": i, "cards": [c.to_dict() for c in self.hands[i]]} for i in ghost]
        return v
