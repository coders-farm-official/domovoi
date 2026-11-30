"""Go Fish — the rules engine (pure Python, no I/O).

Standard rules:

* 2–6 seats (computer players may fill some). 7 cards each for 2–3
  players, 5 for 4 or more; the rest is the pond.
* On your turn, ask one other player for a rank you hold. If they have
  any, they hand them all over and you go again. If not: "go fish" — draw
  one from the pond. Drawing the rank you asked for lets you go again;
  otherwise the turn passes.
* Four of a rank make a book, laid down at once.
* A player with no cards draws one when their turn comes (if the pond is
  empty, they sit out). The game ends when all 13 books are made; most
  books wins (ties share).
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field

from domovoi_plugin_cards.countdown import RANKS, SUITS, Card, RuleError

MIN_SEATS, MAX_SEATS = 2, 6


@dataclass
class Seat:
    id: str
    name: str
    bot: bool = False
    hand: list[Card] = field(default_factory=list)
    books: list[str] = field(default_factory=list)

    def ranks(self) -> set[str]:
        return {c.rank for c in self.hand}


class GoFish:
    def __init__(self, seats: list[tuple[str, str, bool]], *, seed: int | None = None) -> None:
        if not MIN_SEATS <= len(seats) <= MAX_SEATS:
            raise RuleError(f"Go Fish needs {MIN_SEATS}-{MAX_SEATS} players")
        self.rng = random.Random(seed)
        self.seats = [Seat(i, n, b) for i, n, b in seats]
        self.log: list[dict] = []
        self.winners: list[str] = []
        self.finished = False
        self.turn = 0
        self.pond = [Card(r, s) for s in SUITS for r in RANKS]
        self.rng.shuffle(self.pond)
        deal = 7 if len(seats) <= 3 else 5
        for _ in range(deal):
            for s in self.seats:
                s.hand.append(self.pond.pop())
        for s in self.seats:
            self._books(s)
        self._settle(again=True)

    @property
    def current(self) -> Seat:
        return self.seats[self.turn]

    def seat(self, sid: str) -> Seat:
        for s in self.seats:
            if s.id == sid:
                return s
        raise RuleError("no such player")

    def _books(self, s: Seat) -> None:
        for rank in sorted(s.ranks()):
            if sum(1 for c in s.hand if c.rank == rank) == 4:
                s.hand = [c for c in s.hand if c.rank != rank]
                s.books.append(rank)
                self.log.append({"event": "book", "player": s.id, "rank": rank})

    def ask(self, asker: str, target: str, rank: str) -> None:
        if self.finished:
            raise RuleError("the game is over")
        me = self.current
        if me.id != asker:
            raise RuleError("it is not your turn")
        if target == asker:
            raise RuleError("ask someone else")
        other = self.seat(target)
        if rank not in me.ranks():
            raise RuleError("you can only ask for a rank you hold")
        got = [c for c in other.hand if c.rank == rank]
        if got:
            other.hand = [c for c in other.hand if c.rank != rank]
            me.hand.extend(got)
            self.log.append({"event": "gave", "player": asker, "target": target,
                             "rank": rank, "count": len(got)})
            self._books(me)
            self._settle(again=True)
            return
        self.log.append({"event": "go_fish", "player": asker, "target": target, "rank": rank})
        again = False
        if self.pond:
            card = self.pond.pop()
            me.hand.append(card)
            again = card.rank == rank
            self.log.append({"event": "fished", "player": asker, "lucky": again})
            self._books(me)
        self._settle(again=again)

    def _done(self) -> bool:
        return sum(len(s.books) for s in self.seats) == 13

    def _draw_for(self, s: Seat) -> None:
        s.hand.append(self.pond.pop())
        self.log.append({"event": "drew", "player": s.id})
        self._books(s)

    def _settle(self, again: bool = False) -> None:
        """Advance to the next player who can ask someone, refilling empty
        hands from the pond; end the game when every book is made."""
        if not again:
            self.turn = (self.turn + 1) % len(self.seats)
        for _ in range(200):
            if self._done():
                return self._end()
            s = self.current
            if not s.hand and self.pond:
                self._draw_for(s)
                continue
            if s.hand and any(o.hand for o in self.seats if o is not s):
                return
            if s.hand and self.pond:
                # Nobody to ask: fish once and pass.
                self._draw_for(s)
            self.turn = (self.turn + 1) % len(self.seats)
        self._end()   # pragma: no cover — cannot loop that long

    def _end(self) -> None:
        self.finished = True
        best = max(len(s.books) for s in self.seats)
        self.winners = [s.id for s in self.seats if len(s.books) == best]
        self.log.append({"event": "game_over", "winners": self.winners})

    # ── computer players ─────────────────────────────────────────────
    def bot_move(self) -> tuple[str, str] | None:
        """(target, rank) for the current seat if it is a bot."""
        me = self.current
        if self.finished or not me.bot or not me.hand:
            return None
        # Prefer a rank someone was seen asking for (they hold it).
        seen = {}
        for e in self.log[-30:]:
            if e["event"] in ("go_fish", "gave") and e["player"] != me.id:
                seen[e["rank"]] = e["player"]
        for rank, holder in seen.items():
            if rank in me.ranks() and self.seat(holder).hand:
                return holder, rank
        counts = {r: sum(1 for c in me.hand if c.rank == r) for r in me.ranks()}
        rank = max(sorted(counts), key=lambda r: counts[r])
        others = [s.id for s in self.seats if s is not me and s.hand]
        return self.rng.choice(others), rank

    def view(self, viewer: str | None) -> dict:
        return {
            "game": "gofish",
            "turn": self.current.id,
            "you": viewer,
            "pond": len(self.pond),
            "finished": self.finished,
            "winners": self.winners,
            "hand": sorted(
                (c.to_dict() for c in self.seat(viewer).hand),
                key=lambda c: RANKS.index(c["rank"]),
            ) if viewer and any(s.id == viewer for s in self.seats) else [],
            "seats": [
                {"id": s.id, "name": s.name, "bot": s.bot, "cards": len(s.hand), "books": s.books}
                for s in self.seats
            ],
            "log": self.log[-10:],
        }
