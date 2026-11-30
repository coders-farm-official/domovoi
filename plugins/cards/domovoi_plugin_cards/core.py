"""Core entry point for the cards plugin: registers its card games with
the games hub through the ``household-games`` capability."""

from __future__ import annotations

from typing import Any

from domovoi_plugin_cards.games import CardGames

GAMES_CAPABILITY = "household-games"


def register(ctx: Any) -> None:
    ctx.add_capability(GAMES_CAPABILITY, CardGames())
