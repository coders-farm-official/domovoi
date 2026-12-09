"""The cards plugin's game types, as the games hub sees them.

The hub (a separate plugin) finds these through the ``household-games``
capability: :class:`CardGames` is registered under it, and the hub calls
``game_types()``. Each type's ``create(players, options, seed)`` returns a
session with ``apply(player_id, payload)``, ``view(player_id)`` and
``finished``. Renderers live in ``web/static/cards.jsx``.
"""

from __future__ import annotations

import time
from typing import Any

from domovoi_plugin_cards import countdown as cd
from domovoi_plugin_cards import euchre as eu
from domovoi_plugin_cards import gofish as gf
from domovoi_plugin_cards import solitaire as so
from domovoi_plugin_cards import spades as sp

PLUGIN = "cards"


class CountdownSession:
    def __init__(self, players: list[dict], seed: int) -> None:
        self.players = {p["id"]: p for p in players}
        self.looks = _looks(players)
        self.game = cd.Countdown([(p["id"], p["name"]) for p in players], seed=seed)
        self.gone: set[str] = set()

    @property
    def finished(self) -> bool:
        return self.game.phase == "game_over"

    def apply(self, player_id: str, payload: dict) -> None:
        kind = payload.get("kind")
        if kind not in ("take_discard", "draw", "place_king", "next_round"):
            raise cd.RuleError("unknown move")
        slot = payload.get("slot")
        if slot is not None and not isinstance(slot, int):
            raise cd.RuleError("slot must be a number")
        self.game.apply(cd.Action(player_id, kind, slot))
        self._skip_gone()

    def player_left(self, player_id: str) -> None:
        """A player who leaves mid-game: their turns pass automatically
        (draw, a King goes on the first face-down slot)."""
        self.gone.add(player_id)
        self._skip_gone()

    def player_returned(self, player_id: str) -> None:
        """A player whose seat was played for (a quiet friend house) is back."""
        self.gone.discard(player_id)

    def awaiting(self) -> str | None:
        """Whose move the game is waiting for (None: anyone may go on)."""
        g = self.game
        return g.current.id if g.phase in ("choose_source", "place_king") else None

    def deal_matches(self, view: dict, player_id: str) -> bool | None:
        """Did this fresh session deal what ``view`` (the first view a
        friend house's player got) showed? None when it can't tell."""
        if [e.get("event") for e in view.get("log", [])] != ["round_start"]:
            return None
        return view.get("discard_top") == self.view(player_id)["discard_top"]

    def _skip_gone(self) -> None:
        g = self.game
        for _ in range(500):
            if g.phase in ("game_over", "round_over") or g.current.id not in self.gone:
                return
            if g.phase == "place_king":
                g.apply(cd.Action(g.current.id, "place_king", g.current.face_down()[0]))
            else:
                g.apply(cd.Action(g.current.id, "draw"))

    def view(self, player_id: str | None) -> dict:
        v = self.game.view(player_id)
        _dress(v["players"], self.looks)
        for p in v["players"]:
            p["gone"] = p["id"] in self.gone
        v["log"] = self.game.log[-12:]
        v["log_n"] = len(self.game.log)       # events so far: the page plays out the new ones
        return v


class CountdownGame:
    # Play Online (the games hub's link): playable with friend houses; bump
    # online_version whenever a move or a view changes shape.
    online = True
    online_version = 1
    id = "countdown"
    name = "Countdown"
    plugin = PLUGIN
    min_players = cd.MIN_PLAYERS
    max_players = cd.MAX_PLAYERS
    description = "Flip your row from Ace to 10 before anyone else; Kings are wild"
    options: list[dict] = []

    def create(self, players: list[dict], options: dict, seed: int) -> CountdownSession:
        return CountdownSession(players, seed)


BOT_NAMES = ["Pip", "Mittens", "Tumble", "Biscuit", "Clover", "Juniper"]
BOT_ICONS = ["robot", "cat", "owl", "fox", "frog", "bear"]


def _looks(players: list[dict]) -> dict[str, dict]:
    """Each person's colour and picture, for the views (computers get their own)."""
    out = {p["id"]: {"color": p.get("color"), "icon": p.get("icon")} for p in players}
    for i, name in enumerate(BOT_NAMES):
        out.setdefault(f"bot-{i}", {"color": "#9aa0a6", "icon": BOT_ICONS[i % len(BOT_ICONS)]})
    return out


def _dress(rows: list[dict], looks: dict[str, dict]) -> None:
    for r in rows:
        r.update({k: v for k, v in looks.get(r["id"], {}).items() if v})
BOT_STEP_SEC = 0.7


def _seats(players: list[dict], total: int) -> list[tuple[str, str, bool]]:
    seats = [(p["id"], p["name"], False) for p in players]
    for i in range(total - len(seats)):
        seats.append((f"bot-{i}", f"{BOT_NAMES[i % len(BOT_NAMES)]} (computer)", True))
    return seats


class _BotPaced:
    """Computer players move on the hub's clock, one move per step, so
    people can follow what they did."""

    engine: Any
    _next = 0.0
    step_sec = BOT_STEP_SEC     # long enough for the page to play each move out

    def tick(self, now: float) -> bool:
        if self.finished or now < self._next:
            return False
        moved = self._bot_step()
        if moved:
            self._next = now + self.step_sec
        return moved

    @property
    def finished(self) -> bool:
        return self.engine.finished


class GoFishSession(_BotPaced):
    step_sec = 2.4              # an ask, the answer, the cards changing hands

    def __init__(self, players: list[dict], options: dict, seed: int) -> None:
        bots = int(options.get("bots") or 0)
        total = min(gf.MAX_SEATS, max(len(players) + bots, gf.MIN_SEATS))
        self.looks = _looks(players)
        self.engine = gf.GoFish(_seats(players, total), seed=seed)

    def apply(self, player_id: str, payload: dict) -> None:
        if payload.get("kind") != "ask":
            raise gf.RuleError("unknown move")
        self.engine.ask(player_id, str(payload.get("target")), str(payload.get("rank")))

    def _bot_step(self) -> bool:
        move = self.engine.bot_move()
        if move is None:
            return False
        self.engine.ask(self.engine.current.id, *move)
        return True

    def player_left(self, player_id: str) -> None:
        for s in self.engine.seats:
            if s.id == player_id:
                s.bot = True

    def player_returned(self, player_id: str) -> None:
        for s in self.engine.seats:
            if s.id == player_id:
                s.bot = False

    def awaiting(self) -> str | None:
        return None if self.engine.finished else self.engine.current.id

    def deal_matches(self, view: dict, player_id: str) -> bool | None:
        if any(e.get("event") in ("gave", "fished", "drew") for e in view.get("log", [])):
            return None
        return view.get("hand") == self.view(player_id)["hand"]

    def view(self, player_id: str | None) -> dict:
        v = self.engine.view(player_id)
        _dress(v.get("seats") or v.get("players") or [], self.looks)
        v["log"] = self.engine.log[-16:]
        v["log_n"] = len(self.engine.log)     # events so far: the page plays out the new ones
        return v


class GoFishGame:
    # Play Online (the games hub's link): playable with friend houses; bump
    # online_version whenever a move or a view changes shape.
    online = True
    online_version = 1
    id = "gofish"
    name = "Go Fish"
    plugin = PLUGIN
    min_players = 1
    max_players = gf.MAX_SEATS
    description = "Ask for ranks, make books of four; computer players can join"
    options = [{"key": "bots", "label": "computer players", "choices": [0, 1, 2, 3, 4, 5], "default": 0}]

    def create(self, players: list[dict], options: dict, seed: int) -> GoFishSession:
        return GoFishSession(players, options, seed)


class SpadesSession(_BotPaced):
    step_sec = 1.3              # a card onto the table (a book sweep takes a moment more)

    def __init__(self, players: list[dict], options: dict, seed: int) -> None:
        humans = len(players)
        self.looks = _looks(players)
        ghosts = 2 <= humans <= 3 and options.get("empty_seats") == "ghost hands"
        if ghosts:
            seats = [(p["id"], p["name"], False) for p in players]
            self.engine = sp.Spades(seats, mode="ghosts", seed=seed)
        else:
            seats = _seats(players, 4)
            if humans == 2:
                # two people with computers: partners across from each other
                seats[1], seats[2] = seats[2], seats[1]
            self.engine = sp.Spades(seats, mode="computers", seed=seed)

    @property
    def finished(self) -> bool:
        return self.engine.finished

    def apply(self, player_id: str, payload: dict) -> None:
        kind = payload.get("kind")
        if kind == "pick":
            n = payload.get("hand")
            if not isinstance(n, int):
                raise sp.RuleError("pick a hand")
            self.engine.pick(player_id, n)
        elif kind == "play":
            self.engine.play(player_id, str(payload.get("rank")), str(payload.get("suit")))
        elif kind == "new_game":
            self.engine.next_game(player_id)
            self._next = 0.0
        elif kind == "ghost_round":
            self.engine.next_game(player_id, ghosts=True)
        else:
            raise sp.RuleError("unknown move")

    def _bot_step(self) -> bool:
        return self.engine.bot_act()

    def player_left(self, player_id: str) -> None:
        for p in self.engine.players:
            if p.id == player_id:
                p.bot = True
        g = self.engine
        if g.phase == "pick" and g.current.bot:
            g.pick(g.current.id, g.available()[0])      # a hand for whoever left

    def player_returned(self, player_id: str) -> None:
        for p in self.engine.players:
            if p.id == player_id:
                p.bot = False

    def awaiting(self) -> str | None:
        g = self.engine
        return g.current.id if g.phase in ("pick", "play") else None

    def deal_matches(self, view: dict, player_id: str) -> bool | None:
        """The first view a friend house's player got shows the first
        deal's fingerprint: does a fresh session deal the same?"""
        if view.get("game_no") != 1 or not view.get("deal_id"):
            return None
        return view["deal_id"] == self.engine.deal_id()

    def view(self, player_id: str | None) -> dict:
        v = self.engine.view(player_id)
        _dress(v.get("seats") or v.get("players") or [], self.looks)
        v["log"] = self.engine.log[-16:]
        v["log_n"] = len(self.engine.log)     # events so far: the page plays out the new ones
        return v


class SpadesGame:
    # Play Online (the games hub's link): playable with friend houses; bump
    # online_version whenever a move or a view changes shape.
    online = True
    online_version = 2          # 2: house rules (no bids or points; ghost hands)
    id = "spades"
    name = "Spades"
    plugin = PLUGIN
    min_players = 1
    max_players = 4
    description = "Quick games of 13 books; spades are trump; computers or ghost hands fill empty seats"
    options = [
        {"key": "empty_seats", "label": "empty seats", "choices": ["computers", "ghost hands"], "default": "computers"},
    ]

    def create(self, players: list[dict], options: dict, seed: int) -> SpadesSession:
        return SpadesSession(players, options, seed)


class EuchreSession(_BotPaced):
    step_sec = 1.3              # a call or a card onto the table

    def __init__(self, players: list[dict], options: dict, seed: int) -> None:
        self.looks = _looks(players)
        seats = _seats(players, 4)
        if len(players) == 2:
            # two people with computers: partners across from each other
            seats[1], seats[2] = seats[2], seats[1]
        self.engine = eu.Euchre(seats, seed=seed)

    def apply(self, player_id: str, payload: dict) -> None:
        g = self.engine
        kind = payload.get("kind")
        alone = payload.get("alone") is True
        if kind == "order":
            g.order(player_id, alone=alone)
        elif kind == "pass":
            g.pass_(player_id)
        elif kind == "discard":
            g.discard(player_id, str(payload.get("rank")), str(payload.get("suit")))
        elif kind == "call":
            g.call(player_id, str(payload.get("suit")), alone=alone)
        elif kind == "throw_in":
            g.ask_throw_in(player_id)
        elif kind == "vote":
            if not isinstance(payload.get("agree"), bool):
                raise eu.RuleError("throw it in: yes or no")
            g.vote(player_id, payload["agree"])
        elif kind == "play":
            g.play(player_id, str(payload.get("rank")), str(payload.get("suit")))
        elif kind == "new_game":
            g.next_game(player_id)
            self._next = 0.0
        else:
            raise eu.RuleError("unknown move")

    def _bot_step(self) -> bool:
        return self.engine.bot_act()

    def player_left(self, player_id: str) -> None:
        for p in self.engine.players:
            if p.id == player_id:
                p.bot = True

    def player_returned(self, player_id: str) -> None:
        for p in self.engine.players:
            if p.id == player_id:
                p.bot = False

    def awaiting(self) -> str | None:
        g = self.engine
        return None if g.phase == "over" else g.current.id

    def deal_matches(self, view: dict, player_id: str) -> bool | None:
        """The first view a friend house's player got shows the first
        deal's fingerprint: does a fresh session deal the same?"""
        if view.get("game_no") != 1 or view.get("hand_no") != 1 or not view.get("deal_id"):
            return None
        return view["deal_id"] == self.engine.deal_id()

    def view(self, player_id: str | None) -> dict:
        v = self.engine.view(player_id)
        _dress(v["players"], self.looks)
        v["log"] = self.engine.log[-16:]
        v["log_n"] = len(self.engine.log)     # events so far: the page plays out the new ones
        return v


class EuchreGame:
    # Play Online (the games hub's link): playable with friend houses; bump
    # online_version whenever a move or a view changes shape.
    online = True
    online_version = 2          # 2: deal_id keyed with the seed (R8-MAIN151-2)
    id = "euchre"
    name = "Euchre"
    plugin = PLUGIN
    min_players = 1
    max_players = 4
    description = "Partners, five books a hand, pick trump and play to 10; computers fill empty seats"
    options: list[dict] = []

    def create(self, players: list[dict], options: dict, seed: int) -> EuchreSession:
        return EuchreSession(players, options, seed)


class SolitaireSession:
    """One person's solitaire table: Klondike or FreeCell. Nobody else's
    turn ever comes, so the hub needs no clock for it; a new game deals
    again at the same table."""

    def __init__(self, engine: Any, player: dict) -> None:
        self.engine = engine
        self.player = player
        self.finished = False

    def apply(self, player_id: str, payload: dict) -> None:
        if player_id != self.player["id"]:
            raise so.RuleError("this is someone else's game")
        g = self.engine
        now = time.time()
        kind = payload.get("kind")
        n = payload.get("n", 1)
        if not isinstance(n, int) or isinstance(n, bool):
            raise so.RuleError("how many cards?")
        if kind == "move":
            g.move(str(payload.get("from")), str(payload.get("to")), n, now)
        elif kind == "auto":
            g.auto(str(payload.get("from")), n, now)
        elif kind == "draw" and isinstance(g, so.Klondike):
            g.draw()
        elif kind == "undo":
            g.undo()
        elif kind == "finish":
            g.finish(now)
        elif kind == "new_game":
            g.new_game(now)
        else:
            raise so.RuleError("unknown move")

    def awaiting(self) -> str | None:
        return None if self.engine.won else self.player["id"]

    def view(self, player_id: str | None) -> dict:
        v = self.engine.view()
        v["you"] = player_id
        v["player"] = {k: self.player.get(k) for k in ("id", "name", "color", "icon")}
        v["log"] = self.engine.log[-8:]
        v["log_n"] = self.engine.log_n
        return v


class KlondikeGame:
    id = "klondike"
    name = "Klondike Solitaire"
    plugin = PLUGIN
    min_players = 1
    max_players = 1
    description = "The classic solitaire: Aces up to Kings, draw one card or three"
    options = [{"key": "draw", "label": "draw", "choices": ["one card", "three cards"], "default": "one card"}]

    def create(self, players: list[dict], options: dict, seed: int) -> SolitaireSession:
        draw = 3 if options.get("draw") == "three cards" else 1
        return SolitaireSession(so.Klondike(seed, draw=draw, now=time.time()), players[0])


class FreeCellGame:
    id = "freecell"
    name = "FreeCell"
    plugin = PLUGIN
    min_players = 1
    max_players = 1
    description = "Solitaire with every card face up and four free cells; nearly every deal can be won"
    options: list[dict] = []

    def create(self, players: list[dict], options: dict, seed: int) -> SolitaireSession:
        return SolitaireSession(so.FreeCell(seed, now=time.time()), players[0])


class CardGames:
    """The object registered under ``household-games``."""

    def __init__(self) -> None:
        self._types: list[Any] = [CountdownGame(), GoFishGame(), SpadesGame(), EuchreGame(), KlondikeGame(), FreeCellGame()]

    def add(self, game_type: Any) -> None:
        self._types.append(game_type)

    def game_types(self) -> list[Any]:
        return list(self._types)
