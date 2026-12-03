"""1.6.0 item 9: Home's room data (``GET /api/satellites``, what the web's and
both apps' Home read) carries each room's now-playing ``stream_url``, by the
same rules as Music's room cards (``GET /api/music/now-playing``): the one
``_now_playing_for`` builds both, a shared queue's member room naming its
host's stream. That is what lets Home's room cards offer "Listen along"
exactly where Music's do (LISTEN-ALONG.md §7: playing or paused, with a
stream to play)."""

from __future__ import annotations

import pytest

from web.backend.api import music as web_music
from web.backend.api import satellites as web_sats
from web.backend.schemas import NowPlaying


def test_home_and_music_build_now_playing_with_one_function() -> None:
    assert web_sats._now_playing_for is web_music._now_playing_for


@pytest.mark.asyncio
async def test_a_room_row_carries_its_stream_url(monkeypatch) -> None:
    seen: list[tuple] = []

    async def np(room):
        seen.append(room)
        return NowPlaying(room_id=room[0], state="play", stream_url=f"http://192.168.1.20:{room[2]}")

    monkeypatch.setattr(web_sats, "_now_playing_for", np)
    snap = {"active_rooms": ["kitchen"]}
    row = {"room_id": "kitchen", "control_port": 6651, "http_port": 8051, "last_connected_at": None}
    kitchen = await web_sats._satellite_for(row, snap, {}, {}, {})
    assert seen == [("kitchen", 6651, 8051)]
    assert kitchen.now_playing is not None
    assert kitchen.now_playing.stream_url == "http://192.168.1.20:8051"
    assert kitchen.model_dump()["now_playing"]["stream_url"] == "http://192.168.1.20:8051"
    # A room set up but never connected has no player yet: no now-playing,
    # so no Listen along.
    waiting = await web_sats._satellite_for(
        {"room_id": "attic", "control_port": None, "http_port": None, "last_connected_at": None}, snap, {}, {}, {})
    assert waiting.now_playing is None
