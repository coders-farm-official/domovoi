"""Chat mode's tool calls are held to what was said, as routed turns are
(handlers/music_misheard.py): a "play" with no song, from a turn that named
something, asks instead of shuffling. No database."""

from __future__ import annotations

import types

import pytest

from domovoi import letta_tools
from domovoi.handlers.music import MusicHandler
from domovoi.handlers.music_misheard import asks_to_shuffle_in_chat
from domovoi.handlers.shared import rooms as rooms_mod
from domovoi.handlers.shared.rooms import Room
from domovoi.models import Response

ASKS = "Tell me the song or the artist to play."


class _NoSession:
    async def __aenter__(self):
        return None

    async def __aexit__(self, *exc):
        return False


@pytest.fixture
def played(monkeypatch):
    seen: list = []

    async def household_rooms(session, app):
        return [Room("kitchen", "Kitchen", online=True, has_player=True)]

    async def _shuffle(self, ctx, session):
        seen.append("shuffle")
        return Response(text="Shuffling.", matched_handler="music")

    async def _play(self, query, ctx, session, **kw):
        seen.append(query)
        return Response(text="Playing.", matched_handler="music")

    monkeypatch.setattr(rooms_mod, "household_rooms", household_rooms)
    import domovoi.db.session as db_session

    monkeypatch.setattr(db_session, "session_scope", lambda: _NoSession())
    monkeypatch.setattr(MusicHandler, "_play_random", _shuffle)
    monkeypatch.setattr(MusicHandler, "_play", _play)
    return seen


def _app(*words: str):
    sessions = {
        f"r{i}": types.SimpleNamespace(conversational_mode=True, chat_turn_words=w)
        for i, w in enumerate(words)
    }
    return types.SimpleNamespace(state=types.SimpleNamespace(active_sessions=sessions, probe=None))


async def _tool(args: dict, *words: str) -> str:
    return await letta_tools._dispatch_handler(
        "music", {"room_id": "kitchen", **args}, app=_app(*words))


@pytest.mark.parametrize("words", [
    ("Put on that lantern one.",),
    ("clay through heaven's eyes",),
    # Two chats at once: the callback names neither.
    ("surprise me", "put on that lantern one"),
])
async def test_a_play_with_no_song_from_a_named_request_asks(played, words) -> None:
    assert await _tool({"action": "play"}, *words) == ASKS
    assert played == []


@pytest.mark.parametrize("said", [
    "surprise me", "play some music", "play anything", "yes please", "sure",
    "oh why don't you just play some music", "I can't decide, surprise me!",
])
async def test_asking_for_anything_still_shuffles(played, said) -> None:
    assert await _tool({"action": "play"}, said) == "Shuffling."
    assert played == ["shuffle"]


async def test_a_name_from_earlier_in_the_chat_is_played(played) -> None:
    said = await _tool({"action": "play", "artist": "Mariah Carey"}, "yes, that one")
    assert said == "Playing." and played == [{"artist": "Mariah Carey"}]


@pytest.mark.parametrize("said", [
    "play some music by that lantern band", "don't surprise me with that lantern one",
])
def test_a_longer_request_is_not_a_shuffle(said) -> None:
    assert not asks_to_shuffle_in_chat(said)
