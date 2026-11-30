"""Countdown — the rules engine (pure Python, no I/O).

House rules, as the household plays it:

* Each player has a row of face-down SLOTS, numbered 1..N (N starts at 10).
  Slot 1 wants an Ace, slot n wants an n. One deck for up to 4 players,
  two decks from 5 (max 8).
* One card is turned face up to start the discard pile. On your turn you
  take the top discard or draw from the deck.
* The card in your hand:
  - an n (Ace = 1) whose slot is still face down → it goes there, the
    face-down card comes up into your hand, and you go again with it;
  - an n whose slot holds a face-up KING (a wild you placed earlier) → it
    replaces the King, and the King comes back into your hand;
  - a KING → wild: you choose any face-down slot for it, and go on with the
    card that was there;
  - anything else (a slot you no longer have, a slot already showing its
    real card, a Jack, a Queen) → discarded, and your turn is over.
* When a player turns their last slot up, everyone else gets ONE last
  turn. Every player whose row is all face up when the round ends drops a
  slot next round (10 → 9 → … → 1).
* A player who finishes a round with ONE slot (their Ace, or a King on it)
  wins the game. Two such players in the same round share the win.

The engine is a state machine. Callers apply :class:`Action`s for the
player whose turn it is; :meth:`Countdown.view` renders what a given
player may see (face-down cards are hidden from everyone, owner included).
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Literal

RANKS = ["A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K"]
SUITS = ["S", "H", "D", "C"]
START_SLOTS = 10
MAX_PLAYERS = 8
MIN_PLAYERS = 2

Phase = Literal["choose_source", "place_king", "round_over", "game_over"]


class RuleError(ValueError):
    """An action the rules do not allow right now (wrong player, wrong
    phase, a slot that is not face down…). The game state is unchanged."""


@dataclass(frozen=True)
class Card:
    rank: str
    suit: str
    deck: int = 0   # which physical deck (0/1), so two decks' cards stay distinct

    @property
    def value(self) -> int | None:
        """1..10 for Ace..10; None for J/Q/K."""
        if self.rank == "A":
            return 1
        if self.rank.isdigit():
            return int(self.rank)
        return None

    @property
    def wild(self) -> bool:
        return self.rank == "K"

    def to_dict(self) -> dict:
        return {"rank": self.rank, "suit": self.suit}


@dataclass
class Slot:
    card: Card
    face_up: bool = False


@dataclass
class Player:
    id: str
    name: str
    target: int = START_SLOTS        # slots dealt this round
    slots: list[Slot] = field(default_factory=list)
    wins: int = 0

    def done(self) -> bool:
        return bool(self.slots) and all(s.face_up for s in self.slots)

    def face_down(self) -> list[int]:
        """1-based slot numbers still face down."""
        return [i + 1 for i, s in enumerate(self.slots) if not s.face_up]


@dataclass
class Action:
    player: str
    kind: Literal["take_discard", "draw", "place_king", "next_round"]
    slot: int | None = None          # for place_king (1-based)


def decks_for(players: int) -> int:
    return 1 if players <= 4 else 2


def new_shoe(decks: int, rng: random.Random) -> list[Card]:
    cards = [Card(r, s, d) for d in range(decks) for s in SUITS for r in RANKS]
    rng.shuffle(cards)
    return cards


class Countdown:
    def __init__(
        self, players: list[tuple[str, str]], *, seed: int | None = None
    ) -> None:
        if not MIN_PLAYERS <= len(players) <= MAX_PLAYERS:
            raise RuleError(f"Countdown needs {MIN_PLAYERS}-{MAX_PLAYERS} players")
        ids = [p[0] for p in players]
        if len(set(ids)) != len(ids):
            raise RuleError("player ids must be unique")
        self.rng = random.Random(seed)
        self.players = [Player(pid, name) for pid, name in players]
        self.round = 0
        self.first = 0               # who opens the round; rotates
        self.log: list[dict] = []
        self.winners: list[str] = []
        self._deal()

    # ── round setup ──────────────────────────────────────────────────
    def _deal(self) -> None:
        self.round += 1
        self.deck = new_shoe(decks_for(len(self.players)), self.rng)
        for p in self.players:
            p.slots = [Slot(self.deck.pop()) for _ in range(p.target)]
        self.discard: list[Card] = [self.deck.pop()]
        self.turn = self.first
        self.phase: Phase = "choose_source"
        self.hand: Card | None = None
        self.closer: int | None = None   # index of who went out first
        self.last_turns: set[int] = set()  # players still owed a last turn
        self._event("round_start", round=self.round)

    # ── helpers ──────────────────────────────────────────────────────
    @property
    def current(self) -> Player:
        return self.players[self.turn]

    def _event(self, kind: str, **data) -> None:
        self.log.append({"event": kind, **data})

    def _draw(self) -> Card:
        if not self.deck:
            # Reshuffle everything under the top discard back into the deck.
            top = self.discard.pop()
            self.deck = self.discard
            self.rng.shuffle(self.deck)
            self.discard = [top]
            self._event("reshuffle")
        if not self.deck:   # pragma: no cover — 52 cards cannot all be on tables
            raise RuleError("no cards left to draw")
        return self.deck.pop()

    def _check(self, action: Action, *phases: Phase) -> None:
        if self.phase not in phases:
            raise RuleError(f"not now: the game is at {self.phase}")
        if action.kind != "next_round" and action.player != self.current.id:
            raise RuleError("it is not your turn")

    # ── the turn ─────────────────────────────────────────────────────
    def apply(self, action: Action) -> None:
        if action.kind in ("take_discard", "draw"):
            self._check(action, "choose_source")
            if action.kind == "take_discard":
                if not self.discard:
                    raise RuleError("the discard pile is empty")
                self.hand = self.discard.pop()
            else:
                self.hand = self._draw()
            self._event("took", player=self.current.id, source=action.kind,
                        card=self.hand.to_dict())
            self._play_hand()
        elif action.kind == "place_king":
            self._check(action, "place_king")
            p = self.current
            if action.slot is None or action.slot not in p.face_down():
                raise RuleError("a King goes on one of your face-down slots")
            self._lay(p, action.slot)
            self._play_hand()
        elif action.kind == "next_round":
            if self.phase != "round_over":
                raise RuleError("the round is not over")
            self.first = (self.first + 1) % len(self.players)
            self._deal()
        else:  # pragma: no cover
            raise RuleError(f"unknown action {action.kind!r}")

    def _lay(self, p: Player, slot: int) -> None:
        """Put the hand card on ``slot`` and pick up what was there."""
        assert self.hand is not None
        s = p.slots[slot - 1]
        under, was_up = s.card, s.face_up
        s.card, s.face_up = self.hand, True
        self.hand = under
        self._event("laid", player=p.id, slot=slot, card=s.card.to_dict(),
                    revealed=under.to_dict(), swapped_king=was_up)

    def _play_hand(self) -> None:
        """Resolve the hand card for the current player until it is dead
        (turn over) or a King needs a slot chosen (phase place_king)."""
        p = self.current
        while self.hand is not None:
            if p.done():
                # Everything is up: whatever is in hand is surplus.
                self._discard_hand()
                break
            card = self.hand
            if card.wild:
                if len(p.face_down()) == 1:
                    self._lay(p, p.face_down()[0])   # only one choice
                    continue
                self.phase = "place_king"
                return
            n = card.value
            if n is not None and n <= len(p.slots):
                s = p.slots[n - 1]
                if not s.face_up or s.card.wild:
                    self._lay(p, n)
                    continue
            self._discard_hand()
            break
        self._end_turn()

    def _discard_hand(self) -> None:
        assert self.hand is not None
        self.discard.append(self.hand)
        self._event("discarded", player=self.current.id, card=self.hand.to_dict())
        self.hand = None

    def _end_turn(self) -> None:
        idx = self.turn
        p = self.players[idx]
        if self.closer is None and p.done():
            self.closer = idx
            self.last_turns = {i for i in range(len(self.players)) if i != idx}
            self._event("went_out", player=p.id)
        elif self.closer is not None:
            self.last_turns.discard(idx)
            if p.done():
                self._event("went_out", player=p.id)
        if self.closer is not None and not self.last_turns:
            self._end_round()
            return
        # next player (skipping nobody — everyone plays until the round ends)
        self.turn = (idx + 1) % len(self.players)
        if self.closer is not None:
            while self.turn not in self.last_turns:
                self.turn = (self.turn + 1) % len(self.players)
        self.phase = "choose_source"

    def _end_round(self) -> None:
        out = [p for p in self.players if p.done()]
        self.winners = [p.id for p in out if p.target == 1]
        for p in out:
            p.target -= 1
        if self.winners:
            for p in self.players:
                if p.id in self.winners:
                    p.wins += 1
            self.phase = "game_over"
            self._event("game_over", winners=self.winners)
        else:
            self.phase = "round_over"
            self._event("round_over", out=[p.id for p in out])

    # ── what a player may see ────────────────────────────────────────
    def view(self, viewer: str | None = None) -> dict:
        def slot(s: Slot) -> dict | None:
            return s.card.to_dict() if s.face_up else None

        return {
            "game": "countdown",
            "round": self.round,
            "phase": self.phase,
            "turn": self.current.id,
            "you": viewer,
            "hand": self.hand.to_dict() if self.hand else None,
            "discard_top": self.discard[-1].to_dict() if self.discard else None,
            "deck_count": len(self.deck),
            "last_turns": [self.players[i].id for i in sorted(self.last_turns)],
            "winners": self.winners,
            "players": [
                {
                    "id": p.id, "name": p.name, "target": p.target,
                    "slots": [slot(s) for s in p.slots],
                    "done": p.done(),
                }
                for p in self.players
            ],
        }
