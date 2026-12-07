"""``sdk.rooms`` (SDK 1.25): plugins read rooms the way the core does.

Plugins matched spoken rooms by id only ("living room" never found the
room ``living_room`` labelled "Living Room"); Sleep 1.5.5 copied the core's
rules to get it right. ``sdk.rooms.resolve`` hands them the core's own
reading (domovoi/handlers/shared/rooms.py read_place), so every plugin
agrees with the voice commands.
"""

from __future__ import annotations

import pytest

from domovoi import sdk
from domovoi.handlers.shared.rooms import Room
from domovoi.sdk import rooms as sdk_rooms

HOUSE = [
    Room("garage", None, online=True, has_player=True),
    Room("living_room", "Living Room", online=True, has_player=True),
    Room("kitchen", "Kitchen", online=False, has_player=True),
]


@pytest.fixture
def house(monkeypatch):
    async def household():
        return list(HOUSE)

    monkeypatch.setattr(sdk_rooms, "_household", household)
    return sdk_rooms.RoomsAPI()


def test_the_sdk_version_and_the_facade_carry_it() -> None:
    assert tuple(int(p) for p in sdk.API_VERSION.split(".")) >= (1, 25, 0)
    from domovoi.sdk.facade import PluginSDK
    import inspect

    assert "self.rooms = RoomsAPI()" in inspect.getsource(PluginSDK.__init__)


async def test_rooms_lists_every_room_with_how_it_is_said(house) -> None:
    rows = await house.rooms()
    assert [r["room_id"] for r in rows] == ["garage", "living_room", "kitchen"]
    lr = rows[1]
    assert lr == {"room_id": "living_room", "name": "Living Room", "spoken": "the living room",
                  "online": True, "has_player": True}


@pytest.mark.parametrize("said", ["living room", "the Living Room", "in the living room",
                                  "living rooms", "room living"])
async def test_a_room_is_found_by_its_name_said_any_way(house, said) -> None:
    hit = await house.resolve(said)
    assert hit["kind"] == "rooms"
    assert [r["room_id"] for r in hit["rooms"]] == ["living_room"]


async def test_here_everywhere_unknown_and_nothing(house) -> None:
    here = await house.resolve("here", here_room_id="kitchen")
    assert here["kind"] == "here" and [r["room_id"] for r in here["rooms"]] == ["kitchen"]
    every = await house.resolve("everywhere")
    assert every["kind"] == "everywhere" and len(every["rooms"]) == 3
    unknown = await house.resolve("the attic")
    assert unknown["kind"] == "unknown" and unknown["rooms"] == []
    assert (await house.resolve(""))["kind"] == "none"


def test_spoken_says_a_room_as_a_reply_does() -> None:
    api = sdk_rooms.RoomsAPI()
    assert api.spoken("living_room", "Living Room") == "the living room"
    assert api.spoken("garage") == "the garage"
