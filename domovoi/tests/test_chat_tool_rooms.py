"""RAD-12: the chat tool's radio stream ({"action": "stream", "query":
"hearth fm", "room_id": "vt-sat"}) answered "I ran into a problem trying to
radio that." The chat tool ignored the room the call named, and with no
single chat-mode room the radio had no room to play in.

Now: a room the call names (checked against the house's rooms) is used;
else the single chat-mode room, else the house's only room with a player;
with none of those the house asks which room, in words. A failure is said
with a phrase per tool, never "trying to radio that"."""

from __future__ import annotations

import types
from typing import Any

import pytest

from domovoi import letta_tools
from domovoi.handlers import HANDLER_BY_NAME
from domovoi.handlers.shared import rooms as rooms_mod
from domovoi.handlers.shared.rooms import Room
from domovoi.models import Response


class _NoSession:
    async def __aenter__(self):
        return None

    async def __aexit__(self, *exc):
        return False


def _house(monkeypatch, rooms: list[Room]) -> None:
    async def household_rooms(session, app):
        return list(rooms)

    monkeypatch.setattr(rooms_mod, "household_rooms", household_rooms)
    import domovoi.db.session as db_session

    monkeypatch.setattr(db_session, "session_scope", lambda: _NoSession())


def _tool(monkeypatch, name: str = "radio", *, needs_room: bool = True, props: dict | None = None):
    seen: list[Any] = []

    class _Tool:
        chat_exposed = True
        requires_network = "no"
        plugin_slug = None
        tool_schema = {"name": name, "parameters": {"properties": props or {
            "action": {"type": "string"}, "query": {"type": "string"}}}}

        async def execute_from_tool(self, args, ctx, session):
            seen.append((dict(args), ctx.room_id))
            if needs_room and not ctx.room_id:
                raise ValueError("relay needs a room")
            return Response(text=f"Streaming in {ctx.room_id}.")

    _Tool.name = name
    monkeypatch.setitem(HANDLER_BY_NAME, name, _Tool())
    return seen


TWO_ROOMS = [Room("vt-sat", "Den", online=True, has_player=True),
             Room("kitchen", "Kitchen", online=True, has_player=True)]


def _app(chat_rooms: list[str] = ()):
    sessions = {rid: types.SimpleNamespace(conversational_mode=True) for rid in chat_rooms}
    return types.SimpleNamespace(state=types.SimpleNamespace(active_sessions=sessions, probe=None))


async def test_the_named_room_is_used_and_not_passed_on(monkeypatch) -> None:
    _house(monkeypatch, TWO_ROOMS)
    seen = _tool(monkeypatch)
    said = await letta_tools._dispatch_handler(
        "radio", {"action": "stream", "query": "hearth fm", "room_id": "vt-sat"}, app=_app())
    assert said == "Streaming in vt-sat."
    assert seen == [({"action": "stream", "query": "hearth fm"}, "vt-sat")]


async def test_a_room_named_as_people_say_it(monkeypatch) -> None:
    _house(monkeypatch, TWO_ROOMS)
    seen = _tool(monkeypatch)
    await letta_tools._dispatch_handler("radio", {"action": "stream", "room_id": "the kitchen"}, app=_app())
    assert seen[-1][1] == "kitchen"


async def test_a_room_the_house_does_not_have_is_said_back_not_acted_on(monkeypatch) -> None:
    _house(monkeypatch, TWO_ROOMS)
    seen = _tool(monkeypatch)
    said = await letta_tools._dispatch_handler("radio", {"action": "stream", "room_id": "attic"}, app=_app())
    assert said == "I don't know a room called attic. Which room should I use?"
    assert seen == []


async def test_without_a_named_room_the_chat_room_then_the_only_player(monkeypatch) -> None:
    _house(monkeypatch, TWO_ROOMS)
    seen = _tool(monkeypatch)
    await letta_tools._dispatch_handler("radio", {"action": "stream"}, app=_app(["kitchen"]))
    assert seen[-1][1] == "kitchen"
    _house(monkeypatch, [Room("den", "Den", has_player=True), Room("hall", "Hall", has_player=False)])
    await letta_tools._dispatch_handler("radio", {"action": "stream"}, app=_app())
    assert seen[-1][1] == "den"


async def test_no_room_to_choose_asks_which_in_words(monkeypatch) -> None:
    _house(monkeypatch, TWO_ROOMS)
    _tool(monkeypatch)
    said = await letta_tools._dispatch_handler("radio", {"action": "stream"}, app=_app())
    assert said == "Which room should I play that station in? Tell me the room's name."
    assert "trying to radio" not in said


async def test_a_failure_with_a_room_says_what_it_was_doing(monkeypatch) -> None:
    _house(monkeypatch, TWO_ROOMS)
    seen = _tool(monkeypatch)

    async def boom(args, ctx, session):
        raise RuntimeError("stream unreachable")

    HANDLER_BY_NAME["radio"].execute_from_tool = boom
    said = await letta_tools._dispatch_handler("radio", {"action": "stream", "room_id": "kitchen"}, app=_app())
    assert said == "I ran into a problem trying to play that station."
    assert seen == []


async def test_a_declined_call_is_said_in_words(monkeypatch) -> None:
    _house(monkeypatch, TWO_ROOMS)
    _tool(monkeypatch, "playlist")

    async def declined(args, ctx, session):
        return None

    HANDLER_BY_NAME["playlist"].execute_from_tool = declined
    said = await letta_tools._dispatch_handler("playlist", {}, app=_app(["kitchen"]))
    assert said == "I can't do that with the playlist from here."


async def test_a_tool_with_its_own_room_argument_keeps_it(monkeypatch) -> None:
    _house(monkeypatch, TWO_ROOMS)
    seen = _tool(monkeypatch, "music", needs_room=False,
                 props={"action": {"type": "string"}, "room_id": {"type": "string"}})
    await letta_tools._dispatch_handler("music", {"action": "play", "room_id": "kitchen"}, app=_app())
    assert seen[-1][0] == {"action": "play", "room_id": "kitchen"}


def test_every_chat_tool_can_name_the_room() -> None:
    src = letta_tools._proxy_source({"name": "radio", "parameters": {"properties": {
        "action": {"type": "string", "enum": ["stream"]}}, "required": ["action"]}}, "http://127.0.0.1:1")
    compile(src, "<t>", "exec")
    assert "room_id: str = None" in src and "_a['room_id'] = room_id" in src
    own = letta_tools._proxy_source({"name": "music", "parameters": {"properties": {
        "room": {"type": "string"}}}}, "http://127.0.0.1:1")
    assert "room_id" not in own


@pytest.mark.parametrize("name", ["radio", "music", "playlist", "library", "spoken_audio", "weather"])
def test_no_tool_name_is_used_as_a_verb(name) -> None:
    # "trying to radio that" used the tool's name as the verb.
    phrase = letta_tools._tool_phrase(name)
    assert phrase.split()[0] in {"play", "do", "look"}, phrase
