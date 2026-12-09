"""Solitaire: Klondike and FreeCell (pure Python, no I/O). One player.

Piles are named the same way in both games, in moves and in views:

* ``t0`` … ``t6`` (Klondike) / ``t7`` (FreeCell): the columns.
* ``fS`` ``fH`` ``fD`` ``fC``: the foundations, Ace up to King of one suit.
  A move *to* the foundations names just ``f``: the card's own suit.
* ``stock`` and ``waste`` (Klondike), ``c0`` … ``c3`` (FreeCell's cells).

**Klondike.** 28 cards in seven columns (1 to 7, the top card of each face
up), the rest in the stock. Draw one card or three to the waste (chosen at
the start); an empty stock turns the waste over again, as often as you
like. Build columns down in alternating colours; only a King goes on an
empty column. Face-up runs move together; the card under a move turns up.

**FreeCell.** All 52 cards face up in eight columns (7, 7, 7, 7, 6, 6, 6,
6), plus four cells that hold one card each. Build down in alternating
colours; any card goes on an empty column. A run moves as one if there is
room to do it card by card: (free cells + 1) × 2 ^ (empty columns).

Both: a card on top of a foundation may come back down to a column. Moves
can be undone one by one. **Finish** plays every card up to the
foundations when nothing is left in the way.
"""

from __future__ import annotations

import copy
import random
from dataclasses import dataclass

from domovoi_plugin_cards.countdown import SUITS, Card, RuleError

RANKS = ["A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K"]
VALUE = {r: i + 1 for i, r in enumerate(RANKS)}
RED = {"H", "D"}
UNDO_LIMIT = 500
LOG_KEEP = 50          # the page shows the last 8 events; log_n counts them all (R8-MAIN151-6)


def red(c: Card) -> bool:
    return c.suit in RED


def stacks_on(card: Card, onto: Card) -> bool:
    """Can ``card`` go on ``onto`` in a column (one lower, other colour)?"""
    return VALUE[card.rank] == VALUE[onto.rank] - 1 and red(card) != red(onto)


def is_run(cards: list[Card]) -> bool:
    return all(stacks_on(cards[i + 1], cards[i]) for i in range(len(cards) - 1))


@dataclass
class Slot:
    card: Card
    up: bool = True


class _Solitaire:
    """What both games share: foundations, moves, undo, finish."""

    kind = ""
    columns = 0

    def __init__(self, seed: int | None = None, now: float = 0.0) -> None:
        self.rng = random.Random(seed)
        self.played = 0
        self.won_count = 0
        self.log: list[dict] = []           # the last LOG_KEEP events only
        self.log_n = 0                      # every event so far
        self.deal(now)

    # ── a deal ───────────────────────────────────────────────────────
    def deal(self, now: float) -> None:
        self.deal_no = self.rng.randrange(1, 1_000_000)
        deck = [Card(r, s) for s in SUITS for r in RANKS]
        random.Random(self.deal_no).shuffle(deck)
        self.found: dict[str, int] = {s: 0 for s in SUITS}
        self.cols: list[list[Slot]] = [[] for _ in range(self.columns)]
        self._lay_out(deck)
        self.moves = 0
        self.started = now
        self.won = False
        self.won_at: float | None = None
        self.history: list[dict] = []
        self.played += 1
        self._note({"event": "deal", "deal": self.deal_no})

    def _note(self, event: dict) -> None:
        """Add an event, keeping only a short tail: draws and new games
        never end, and the table lives in the core's process."""
        self.log.append(event)
        self.log_n += 1
        del self.log[:-LOG_KEEP]

    def _lay_out(self, deck: list[Card]) -> None:
        raise NotImplementedError

    def new_game(self, now: float) -> None:
        self.deal(now)

    # ── undo ─────────────────────────────────────────────────────────
    _STATE = ("found", "cols", "moves")

    def _state_keys(self) -> tuple[str, ...]:
        return self._STATE

    def _save(self) -> None:
        self.history.append({k: copy.deepcopy(getattr(self, k)) for k in self._state_keys()})
        del self.history[:-UNDO_LIMIT]

    def undo(self) -> None:
        if self.won:
            raise RuleError("you've won this one: start a new game")
        if not self.history:
            raise RuleError("nothing to undo")
        for k, v in self.history.pop().items():
            setattr(self, k, v)
        self.moves += 1
        self._note({"event": "undo"})

    # ── piles ────────────────────────────────────────────────────────
    def _col(self, name: str) -> int:
        if name[:1] == "t" and name[1:].isdigit() and int(name[1:]) < self.columns:
            return int(name[1:])
        raise RuleError("no such pile")

    def _found_top(self, suit: str) -> Card | None:
        n = self.found[suit]
        return Card(RANKS[n - 1], suit) if n else None

    def _take(self, src: str, n: int) -> list[Card]:
        """The cards a move would pick up (not removed yet)."""
        if src[:1] == "f" and src[1:] in SUITS:
            top = self._found_top(src[1:])
            if top is None or n != 1:
                raise RuleError("that pile is empty")
            return [top]
        if src[:1] == "t":
            col = self.cols[self._col(src)]
            if not 1 <= n <= len(col):
                raise RuleError("not that many cards there")
            part = col[-n:]
            if not all(s.up for s in part):
                raise RuleError("only face-up cards move")
            cards = [s.card for s in part]
            if not is_run(cards):
                raise RuleError("those cards aren't in order")
            return cards
        return self._take_other(src, n)

    def _take_other(self, src: str, n: int) -> list[Card]:
        raise RuleError("no such pile")

    def _remove(self, src: str, n: int) -> None:
        if src[:1] == "f":
            self.found[src[1:]] -= 1
        elif src[:1] == "t":
            col = self.cols[self._col(src)]
            del col[-n:]
            if col and not col[-1].up:
                col[-1].up = True
                self._note({"event": "flip", "pile": src, "card": col[-1].card.to_dict()})
        else:
            self._remove_other(src, n)

    def _remove_other(self, src: str, n: int) -> None:
        raise RuleError("no such pile")

    def _check_to(self, src: str, cards: list[Card], dst: str) -> None:
        if dst == "f":
            if len(cards) != 1:
                raise RuleError("one card at a time goes up")
            c = cards[0]
            if src == f"f{c.suit}":
                raise RuleError("it's already there")
            if VALUE[c.rank] != self.found[c.suit] + 1:
                raise RuleError(f"that goes up after the {RANKS[VALUE[c.rank] - 2]}" if c.rank != "A"
                                else "that can't go up")
            return
        if dst[:1] == "t":
            i = self._col(dst)
            if src == dst:
                raise RuleError("it's already there")
            col = self.cols[i]
            if col:
                if not stacks_on(cards[0], col[-1].card):
                    raise RuleError("build down in alternating colours")
            else:
                self._check_empty_column(cards)
            self._check_run_size(src, cards, i)
            return
        self._check_to_other(src, cards, dst)

    def _check_empty_column(self, cards: list[Card]) -> None:
        pass

    def _check_run_size(self, src: str, cards: list[Card], dst_col: int) -> None:
        pass

    def _check_to_other(self, src: str, cards: list[Card], dst: str) -> None:
        raise RuleError("cards can't go there")

    def _put(self, cards: list[Card], dst: str) -> None:
        if dst == "f":
            self.found[cards[0].suit] += 1
        elif dst[:1] == "t":
            self.cols[self._col(dst)].extend(Slot(c) for c in cards)
        else:
            self._put_other(cards, dst)

    def _put_other(self, cards: list[Card], dst: str) -> None:
        raise RuleError("cards can't go there")

    def move(self, src: str, dst: str, n: int = 1, now: float = 0.0) -> None:
        if self.won:
            raise RuleError("you've won this one: start a new game")
        if not isinstance(n, int) or n < 1:
            raise RuleError("move at least one card")
        cards = self._take(src, n)
        dst = self._resolve(dst, cards)
        self._check_to(src, cards, dst)
        self._save()
        self._remove(src, n)
        self._put(cards, dst)
        self.moves += 1
        self._note({"event": "move", "from": src, "to": f"f{cards[0].suit}" if dst == "f" else dst,
                         "cards": [c.to_dict() for c in cards]})
        self._check_won(now)

    def _resolve(self, dst: str, cards: list[Card]) -> str:
        return "f" if dst[:1] == "f" else dst

    def _check_won(self, now: float) -> None:
        if sum(self.found.values()) == 52 and not self.won:
            self.won = True
            self.won_at = now
            self.won_count += 1
            self._note({"event": "won", "moves": self.moves, "secs": round(now - self.started)})

    # ── a move picked for you (a double tap) ─────────────────────────
    def targets(self) -> list[str]:
        return ["f"] + [f"t{i}" for i in range(self.columns)]

    def best_move(self, src: str, n: int = 1) -> str | None:
        """Where a double tap sends these cards: up to the foundation if it
        can go, else the first column (a non-empty one before an empty
        one, and never a King that already heads its column)."""
        cards = self._take(src, n)
        order = self.targets()
        if n > 1:
            order = [t for t in order if t != "f"]
        nonempty = [t for t in order if t[:1] != "t" or self.cols[self._col(t)]]
        empty = [t for t in order if t not in nonempty]
        heads = src[:1] == "t" and len(self.cols[self._col(src)]) == n
        for dst in nonempty + ([] if heads else empty):
            try:
                self._check_to(src, cards, dst)
                return dst
            except RuleError:
                continue
        return None

    def auto(self, src: str, n: int = 1, now: float = 0.0) -> str:
        dst = self.best_move(src, n)
        if dst is None:
            raise RuleError("that has nowhere to go")
        self.move(src, dst, n, now)
        return dst

    # ── finish: every card up ─────────────────────────────────────────
    def _sources(self) -> list[str]:
        return [f"t{i}" for i in range(self.columns)]

    def _finish_plan(self) -> list[str] | None:
        """The order cards would go up in, if the rest is a formality."""
        if self.won or not self._open_board():
            return None
        keep = self.history, self.log, self.rng
        self.history, self.log, self.rng = [], [], None        # not copied: undo can run to 500 boards
        try:
            sim = copy.deepcopy(self)
        finally:
            self.history, self.log, self.rng = keep
        plan = []
        for _ in range(60):
            if sum(sim.found.values()) == 52:
                return plan
            for src in sim._sources():
                try:
                    cards = sim._take(src, 1)
                    sim._check_to(src, cards, "f")
                except RuleError:
                    continue
                sim._remove(src, 1)
                sim._put(cards, "f")
                plan.append(src)
                break
            else:
                return None
        return None

    def _open_board(self) -> bool:
        return all(s.up for col in self.cols for s in col)

    def can_finish(self) -> bool:
        return self._finish_plan() is not None

    def finish(self, now: float = 0.0) -> None:
        plan = self._finish_plan()
        if plan is None:
            raise RuleError("not yet: some cards are still in the way")
        self._save()
        for src in plan:
            cards = self._take(src, 1)
            self._remove(src, 1)
            self._put(cards, "f")
            self.moves += 1
            self._note({"event": "move", "from": src, "to": f"f{cards[0].suit}",
                             "cards": [cards[0].to_dict()], "finish": True})
        self._check_won(now)

    # ── what the player sees ─────────────────────────────────────────
    def view(self) -> dict:
        return {
            "game": self.kind,
            "deal": self.deal_no,
            "columns": [[s.card.to_dict() if s.up else None for s in col] for col in self.cols],
            "foundations": {s: self._found_top(s).to_dict() if self.found[s] else None for s in SUITS},
            "found_count": sum(self.found.values()),
            "moves": self.moves,
            "started": self.started,
            "won": self.won,
            "won_at": self.won_at,
            "can_undo": bool(self.history) and not self.won,
            "can_finish": self.can_finish(),
            "played": self.played,
            "won_count": self.won_count,
        }


class Klondike(_Solitaire):
    kind = "klondike"
    columns = 7

    def __init__(self, seed: int | None = None, draw: int = 1, now: float = 0.0) -> None:
        if draw not in (1, 3):
            raise RuleError("draw one card or three")
        self.draw_n = draw
        super().__init__(seed, now)

    def _lay_out(self, deck: list[Card]) -> None:
        k = 0
        for i in range(7):
            for j in range(i + 1):
                self.cols[i].append(Slot(deck[k], up=j == i))
                k += 1
        self.stock = deck[k:]
        self.waste: list[Card] = []
        self.passes = 0

    def _state_keys(self) -> tuple[str, ...]:
        return self._STATE + ("stock", "waste", "passes")

    def draw(self) -> None:
        if self.won:
            raise RuleError("you've won this one: start a new game")
        if not self.stock and not self.waste:
            raise RuleError("the stock is empty")
        self._save()
        if self.stock:
            got = [self.stock.pop() for _ in range(min(self.draw_n, len(self.stock)))]
            self.waste.extend(got)
            self._note({"event": "draw", "cards": [c.to_dict() for c in got]})
        else:
            self.stock = list(reversed(self.waste))
            self.waste = []
            self.passes += 1
            self._note({"event": "redeal"})
        self.moves += 1

    def _take_other(self, src: str, n: int) -> list[Card]:
        if src == "waste":
            if not self.waste or n != 1:
                raise RuleError("the waste is empty" if not self.waste else "one card at a time from the waste")
            return [self.waste[-1]]
        raise RuleError("no such pile")

    def _remove_other(self, src: str, n: int) -> None:
        self.waste.pop()

    def _check_empty_column(self, cards: list[Card]) -> None:
        if cards[0].rank != "K":
            raise RuleError("only a King goes on an empty column")

    def _sources(self) -> list[str]:
        return ["waste"] + super()._sources()

    def _open_board(self) -> bool:
        return not self.stock and not self.waste and super()._open_board()

    def view(self) -> dict:
        v = super().view()
        v.update({"draw": self.draw_n, "stock": len(self.stock),
                  "waste": [c.to_dict() for c in self.waste[-3:]], "waste_count": len(self.waste),
                  "passes": self.passes})
        return v


class FreeCell(_Solitaire):
    kind = "freecell"
    columns = 8

    def _lay_out(self, deck: list[Card]) -> None:
        for k, c in enumerate(deck):
            self.cols[k % 8].append(Slot(c))
        self.cells: list[Card | None] = [None] * 4

    def _state_keys(self) -> tuple[str, ...]:
        return self._STATE + ("cells",)

    def _cell(self, name: str) -> int:
        if name[:1] == "c" and name[1:].isdigit() and int(name[1:]) < 4:
            return int(name[1:])
        raise RuleError("no such cell")

    def _take_other(self, src: str, n: int) -> list[Card]:
        c = self.cells[self._cell(src)]
        if c is None or n != 1:
            raise RuleError("that cell is empty")
        return [c]

    def _remove_other(self, src: str, n: int) -> None:
        self.cells[self._cell(src)] = None

    def _resolve(self, dst: str, cards: list[Card]) -> str:
        if dst == "c":                          # any free cell
            free = [i for i, c in enumerate(self.cells) if c is None]
            if not free:
                raise RuleError("the cells are full")
            return f"c{free[0]}"
        return super()._resolve(dst, cards)

    def _check_to_other(self, src: str, cards: list[Card], dst: str) -> None:
        i = self._cell(dst)
        if len(cards) != 1:
            raise RuleError("a cell holds one card")
        if self.cells[i] is not None:
            raise RuleError("that cell is taken")
        if src[:1] == "c":
            raise RuleError("it's already in a cell")

    def _put_other(self, cards: list[Card], dst: str) -> None:
        self.cells[self._cell(dst)] = cards[0]

    def capacity(self, to_empty: bool) -> int:
        free = sum(1 for c in self.cells if c is None)
        empty = sum(1 for col in self.cols if not col) - (1 if to_empty else 0)
        return (free + 1) * 2 ** max(0, empty)

    def _check_run_size(self, src: str, cards: list[Card], dst_col: int) -> None:
        room = self.capacity(not self.cols[dst_col])
        if len(cards) > room:
            raise RuleError(f"only {room} card{'s' if room != 1 else ''} can move at once right now")

    def targets(self) -> list[str]:
        cells = [f"c{i}" for i, c in enumerate(self.cells) if c is None][:1]
        return super().targets() + cells

    def _sources(self) -> list[str]:
        return [f"c{i}" for i in range(4)] + super()._sources()

    def _finish_plan(self) -> list[str] | None:
        # FreeCell's board is always open: finish once every column runs
        # downward (each card higher than the one on it), so nothing blocks
        if self.won:
            return None
        for col in self.cols:
            ranks = [VALUE[s.card.rank] for s in col]
            if any(ranks[i] < ranks[i + 1] for i in range(len(ranks) - 1)):
                return None
        return super()._finish_plan()

    def view(self) -> dict:
        v = super().view()
        v["cells"] = [c.to_dict() if c else None for c in self.cells]
        v["capacity"] = self.capacity(False)
        return v
