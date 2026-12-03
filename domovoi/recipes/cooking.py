"""Cooking sessions: which recipe a room (or a chat) is cooking, and which step.

"Let's cook banana bread" starts one (``domovoi/handlers/cooking.py``);
"next", "repeat", "go back", "what are the ingredients", "how much flour"
work only while one is going, and "stop cooking" ends it. One session per
place:

* a room's own turns (its satellite, its room-mode phone) share the room's
  session (``room:<room id>``), so anyone in the kitchen can say "next";
* a typed chat, or a phone's own voice turn, has the session of that chat
  (``chat:<session id>``).

Kept in the core's memory only: a copy of the recipe's title, ingredients
and steps (so an edit on the Recipes page mid-cook doesn't move the step
under the cook), the step, and when it was last used. A session nobody
used for :data:`IDLE_SEC` ends by itself; a core restart ends them all
(the person says "let's cook …" again). Nothing is written to the database.

A room's screen shows the current step: the ``room_display`` frame's
``cooking`` part (:func:`frame_part`, ``domovoi/room_display.py``) and the
dashboard display's ``GET /v1/recipes/cooking/room/{room}``.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

#: A session nobody spoke to for this long is over.
IDLE_SEC = 6 * 3600
#: At most this many sessions at once (the oldest goes first).
MAX_SESSIONS = 200


@dataclass
class CookingSession:
    key: str
    recipe_id: int
    title: str
    ingredients: list[str]
    steps: list[dict[str, Any]]
    room_id: str | None = None
    index: int = 0
    used_at: float = field(default_factory=time.monotonic)

    @property
    def step(self) -> dict[str, Any] | None:
        if 0 <= self.index < len(self.steps):
            return self.steps[self.index]
        return None

    def view(self) -> dict[str, Any]:
        """What a screen shows: the recipe, the step, where it is."""
        step = self.step or {}
        return {
            "recipe_id": self.recipe_id, "title": self.title, "step": self.index + 1,
            "of": len(self.steps), "text": str(step.get("text") or ""),
            "section": step.get("section"), "ingredients": list(self.ingredients),
        }


_SESSIONS: dict[str, CookingSession] = {}


def key_for(*, room_id: str | None, session_id: Any, room_turn: bool) -> str | None:
    """The session key for a turn: the room's for a room's own turn, else
    the chat's; None when the turn has neither."""
    if room_turn and room_id:
        return f"room:{room_id}"
    if session_id:
        return f"chat:{session_id}"
    return None


def _expired(sess: CookingSession, now: float) -> bool:
    return now - sess.used_at > IDLE_SEC


def get(key: str | None, *, clock: Callable[[], float] = time.monotonic) -> CookingSession | None:
    """The live session at ``key``, or None (an idle one is ended here)."""
    if not key:
        return None
    sess = _SESSIONS.get(key)
    if sess is None:
        return None
    if _expired(sess, clock()):
        _SESSIONS.pop(key, None)
        return None
    return sess


def active(key: str | None) -> bool:
    """Whether ``key`` has a session going: a dict lookup, cheap enough for
    every routed turn."""
    return bool(key) and key in _SESSIONS and get(key) is not None


def start(key: str, recipe: dict[str, Any], *, room_id: str | None, app: Any = None,
          clock: Callable[[], float] = time.monotonic) -> CookingSession:
    """A new session at ``key`` on step 1 of ``recipe`` (a store row),
    replacing any there."""
    now = clock()
    if key not in _SESSIONS and len(_SESSIONS) >= MAX_SESSIONS:
        oldest = min(_SESSIONS.values(), key=lambda x: x.used_at)
        _SESSIONS.pop(oldest.key, None)
    sess = CookingSession(
        key=key, recipe_id=int(recipe["id"]), title=str(recipe.get("title") or "the recipe"),
        ingredients=[str(x) for x in recipe.get("ingredients") or []],
        steps=[dict(s) for s in recipe.get("steps") or [] if isinstance(s, dict) and s.get("text")],
        room_id=room_id, index=0, used_at=now,
    )
    _SESSIONS[key] = sess
    _poke(app, room_id)
    return sess


def touch(sess: CookingSession, *, app: Any = None, moved: bool = False,
          clock: Callable[[], float] = time.monotonic) -> None:
    sess.used_at = clock()
    if moved:
        _poke(app, sess.room_id)


def end(key: str | None, *, app: Any = None) -> CookingSession | None:
    """End the session at ``key``; the one that ended, or None."""
    if not key:
        return None
    sess = _SESSIONS.pop(key, None)
    if sess is not None:
        _poke(app, sess.room_id)
    return sess


def for_room(room_id: str | None) -> CookingSession | None:
    """The room's own session (what its screen shows), or None."""
    if not room_id:
        return None
    return get(f"room:{room_id}")


def clear() -> None:
    """Every session gone (tests)."""
    _SESSIONS.clear()


def frame_part(room_id: str) -> dict[str, Any] | None:
    """The ``room_display`` frame's ``cooking`` part: the room's step while
    it cooks, else None."""
    sess = for_room(room_id)
    if sess is None or sess.step is None:
        return None
    v = sess.view()
    return {k: v[k] for k in ("recipe_id", "title", "step", "of", "text", "section")}


def _poke(app: Any, room_id: str | None) -> None:
    """Send the room's screens a new frame now (not at the next tick)."""
    if app is None or not room_id:
        return
    try:
        from domovoi import room_media

        for sess in room_media.room_displays(app, room_id):
            feed = getattr(sess, "room_display", None)
            if feed is not None:
                feed.poke()
    except Exception:  # noqa: BLE001 — the next frame carries it anyway
        pass


__all__ = ["CookingSession", "IDLE_SEC", "active", "clear", "end", "for_room", "frame_part", "get",
           "key_for", "start", "touch"]
