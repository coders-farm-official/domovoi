"""``sdk.rooms`` (SDK 1.25): the house's rooms, and what spoken words name.

    rooms = await sdk.rooms.rooms()
    # [{"room_id": "kitchen", "name": "Kitchen", "spoken": "the kitchen",
    #   "online": True, "has_player": True}, ...]

    hit = await sdk.rooms.resolve("the living room")
    # {"kind": "rooms", "said": "the living room", "rooms": [<room>, ...]}

    sdk.rooms.spoken("living_room", "Living Room")   # "the living room"

``resolve`` reads words the way the core's own voice commands do
(domovoi/handlers/shared/rooms.py): a room's name or id in any case, with
or without "the", singular or plural, words in any order ("room living"),
a leading preposition ("in the garage"), and also "here" (pass the room the
request came from as ``here_room_id``), "everywhere", or a named group of
rooms ("upstairs"). Plugins matched room ids only before this (Sleep 1.5.5
copied the core's rules to get "the living room" right).

``kind``: ``"rooms"`` (the room or rooms those words name: one, or several
sharing a name), ``"group"`` (a named group; ``group`` is its name),
``"here"``, ``"everywhere"`` (``rooms`` is every room), ``"unknown"`` (words
that sound like a room the house doesn't have) or ``"none"`` (no place at
all). Read-only; phone rooms are never listed.
"""

from __future__ import annotations

from typing import Any

__all__ = ["RoomsAPI"]


def _row(room: Any) -> dict[str, Any]:
    return {"room_id": room.room_id, "name": room.label or None, "spoken": room.spoken,
            "online": bool(room.online), "has_player": bool(room.has_player)}


async def _household() -> list[Any]:
    from domovoi.db.session import session_scope
    from domovoi.handlers.shared import rooms as core_rooms
    from domovoi.plugins_runtime.loader import LOADER

    async with session_scope() as s:
        return await core_rooms.household_rooms(s, LOADER.app)


class RoomsAPI:
    async def rooms(self) -> list[dict[str, Any]]:
        """Every room of the house, sorted by id."""
        return [_row(r) for r in await _household()]

    async def resolve(self, spoken: str, *, here_room_id: str | None = None) -> dict[str, Any]:
        """What ``spoken`` names (see the module docstring)."""
        from domovoi.handlers.shared import rooms as core_rooms

        said = " ".join(str(spoken or "").lower().split())
        house = await _household()
        place = core_rooms.read_place(said, house) if said else None
        if place is None:
            return {"kind": "none", "said": said, "rooms": []}
        if place.kind == "here":
            here = [r for r in house if here_room_id and r.room_id == here_room_id]
            return {"kind": "here", "said": place.said, "rooms": [_row(r) for r in here]}
        if place.kind == "everywhere":
            return {"kind": "everywhere", "said": place.said, "rooms": [_row(r) for r in house]}
        out: dict[str, Any] = {"kind": place.kind, "said": place.said,
                               "rooms": [_row(r) for r in place.rooms]}
        if place.kind == "group" and place.group is not None:
            out["group"] = getattr(place.group, "name", None)
        return out

    def spoken(self, room_id: str, name: str | None = None) -> str:
        """How a reply says a room: "the garage", "Alex's office"."""
        from domovoi.handlers.shared.rooms import spoken_room

        return spoken_room(room_id, name)
