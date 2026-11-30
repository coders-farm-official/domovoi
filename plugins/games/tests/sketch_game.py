"""A test-only game for the hub's picture path: each player hands in one
picture, and every view shows them all.

The hub carries pictures for any game (``link/pictures.py``), so its own
tests use this instead of a real drawing game: the hub has to work with
whatever game plugins a house has installed, and none of them is required.
"""

from __future__ import annotations

from typing import Any


class SketchError(ValueError):
    pass


class SketchSession:
    def __init__(self, players: list[dict], options: dict, seed: int) -> None:
        self.order = [p["id"] for p in players]
        self.pictures: dict[str, dict[str, str]] = {}
        self.ended = False

    @property
    def finished(self) -> bool:
        return self.ended

    def apply(self, player_id: str, payload: dict) -> None:
        kind = payload.get("kind")
        if kind == "picture":
            data = payload.get("data")
            if not isinstance(data, str) or not data.startswith("data:image/"):
                raise SketchError("hand in a picture")
            self.pictures[player_id] = {"picture": data, "title": str(payload.get("title") or "")[:40]}
        elif kind == "end":
            self.ended = True
        else:
            raise SketchError("unknown move")

    def picture_of(self, player_id: str) -> str | None:
        return (self.pictures.get(player_id) or {}).get("picture")

    def tick(self, now: float) -> bool:
        return False

    def player_left(self, player_id: str) -> None:
        pass

    def view(self, player_id: str | None) -> dict:
        return {
            "phase": "done" if self.ended else "sketching",
            "gallery": [{"artist": pid, **self.pictures[pid]} for pid in self.order if pid in self.pictures],
        }


class SketchGame:
    online = True
    online_version = 1
    takes_pictures = True
    by_mail = False
    id = "sketch"
    name = "Sketch"
    plugin = "sketch"
    min_players = 2
    max_players = 8
    description = "Everyone hands in a picture (a test game)"
    options: list[dict] = []

    def create(self, players: list[dict], options: dict, seed: int) -> SketchSession:
        return SketchSession(players, options, seed)


class SketchGames:
    def game_types(self) -> list[Any]:
        return [SketchGame()]
