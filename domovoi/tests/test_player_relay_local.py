"""A plugin's own audio file played through the player relay (SDK 1.21):
``sdk.playback.relay_file`` and the relay's ``kind="local"`` grants.

The file is read from disk by the core, never fetched: these tests use a
real file in ``tmp_path`` and the relay's own router, with the room's
player at a fixed address like ``test_player_relay.py``."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from domovoi import player_relay
from domovoi.player_route import PlayerRoute

PLAYER = "172.17.0.5"
ROUTE = PlayerRoute(host="172.17.0.1", peer=PLAYER)
# An Ogg start (a local file is served only when its bytes are audio,
# R7-MEDIA-1), then 16 KiB a byte range can be checked against.
DATA = b"OggS" + bytes(range(256)) * 64


@pytest.fixture(autouse=True)
def _fresh_grants():
    player_relay.reset_for_tests()
    yield
    player_relay.reset_for_tests()


@pytest.fixture
def app() -> FastAPI:
    a = FastAPI()
    a.include_router(player_relay.router)
    return a


@pytest.fixture
def sound(tmp_path) -> Path:
    path = tmp_path / "data" / "sounds" / "rain.ogg"
    path.parent.mkdir(parents=True)
    path.write_bytes(DATA)
    return path


async def _get(app: FastAPI, url: str, *, caller: str = PLAYER, **headers: str) -> httpx.Response:
    transport = httpx.ASGITransport(app=app, client=(caller, 40000))
    async with httpx.AsyncClient(transport=transport, base_url="http://core") as c:
        return await c.get(httpx.URL(url).raw_path.decode(), headers=headers)


def _local(path: Path, room: str = "kitchen") -> str:
    return player_relay.mint(room, str(path), ROUTE, kind=player_relay.LOCAL)


# ─── Minting ─────────────────────────────────────────────────────────────


def test_a_local_grant_needs_an_absolute_path_to_a_file(tmp_path, sound) -> None:
    with pytest.raises(ValueError):
        player_relay.mint("kitchen", "sounds/rain.ogg", ROUTE, kind=player_relay.LOCAL)
    with pytest.raises(ValueError):
        player_relay.mint("kitchen", str(tmp_path / "missing.ogg"), ROUTE, kind=player_relay.LOCAL)
    with pytest.raises(ValueError):
        player_relay.mint("kitchen", str(tmp_path), ROUTE, kind=player_relay.LOCAL)
    url = _local(sound)
    assert url.startswith("http://172.17.0.1:6370/v1/player-relay/")
    assert player_relay.target_for(url) == str(sound)
    assert player_relay.record_for(url).kind == player_relay.LOCAL


def test_local_is_not_a_relay_url_kind() -> None:
    """``relay_url`` takes remote kinds only; a path is never fetched."""
    assert player_relay.LOCAL not in player_relay.KINDS


# ─── Serving ─────────────────────────────────────────────────────────────


async def test_the_player_gets_the_whole_file(app, sound) -> None:
    r = await _get(app, _local(sound))
    assert r.status_code == 200
    assert r.content == DATA
    assert r.headers["content-type"] == "audio/ogg"
    assert r.headers["accept-ranges"] == "bytes"
    assert r.headers["content-length"] == str(len(DATA))


@pytest.mark.parametrize(
    "wanted, start, end",
    [("bytes=100-", 100, len(DATA) - 1), ("bytes=10-19", 10, 19), ("bytes=-16", len(DATA) - 16, len(DATA) - 1),
     ("bytes=16000-99999", 16000, len(DATA) - 1)],
)
async def test_a_seek_gets_its_byte_range(app, sound, wanted, start, end) -> None:
    url = _local(sound)
    r = await _get(app, url, range=wanted)
    assert r.status_code == 206
    assert r.content == DATA[start:end + 1]
    assert r.headers["content-range"] == f"bytes {start}-{end}/{len(DATA)}"


async def test_a_range_past_the_end_is_416(app, sound) -> None:
    r = await _get(app, _local(sound), range=f"bytes={len(DATA)}-")
    assert r.status_code == 416
    assert r.headers["content-range"] == f"bytes */{len(DATA)}"


async def test_a_file_can_be_reopened_while_the_grant_lasts(app, sound) -> None:
    url = _local(sound)
    assert (await _get(app, url)).status_code == 200
    assert (await _get(app, url, range="bytes=50-")).status_code == 206


async def test_only_the_rooms_player_gets_it(app, sound) -> None:
    url = _local(sound)
    r = await _get(app, url, caller="192.168.1.30")
    assert r.status_code == 404
    assert (await _get(app, url)).status_code == 200          # nothing was spent


async def test_a_forwarding_header_is_refused(app, sound) -> None:
    r = await _get(app, _local(sound), **{"x-forwarded-for": PLAYER})
    assert r.status_code == 404


async def test_a_stop_ends_it(app, sound) -> None:
    url = _local(sound)
    player_relay.revoke_room("kitchen")
    assert (await _get(app, url)).status_code == 404


async def test_a_file_that_went_is_404(app, sound) -> None:
    url = _local(sound)
    sound.unlink()
    assert (await _get(app, url)).status_code == 404


async def test_only_audio_types_are_served(app, tmp_path) -> None:
    page = tmp_path / "notes.txt"
    page.write_text("not audio")
    r = await _get(app, _local(page))
    assert r.status_code == 415


@pytest.mark.parametrize("body", [
    b'<?xml version="1.0"?><MPD profiles="urn:mpeg:dash:profile:isoff-live:2011">'
    b"<BaseURL>http://192.168.1.1/</BaseURL></MPD>",
    b"#EXTM3U\nhttp://192.168.1.1/a.mp3\n",
    b"<html><body>hi</body></html>",
], ids=["dash_mpd", "m3u", "html"])
async def test_a_manifest_named_like_audio_is_not_served(app, tmp_path, body) -> None:
    """R7-MEDIA-1: the extension says audio, the bytes say a manifest the
    player's decoder would follow; refused by its bytes."""
    fake = tmp_path / "episode.m4a"
    fake.write_bytes(body)
    r = await _get(app, _local(fake))
    assert r.status_code == 415
    assert body[:6] not in r.content


# ─── The SDK call ────────────────────────────────────────────────────────


async def test_relay_file_plays_a_file_from_the_plugins_data_folder(tmp_path, sound) -> None:
    from domovoi.sdk import PlaybackAPI

    api = PlaybackAPI("sleep", data_dir=tmp_path / "data")
    url = await api.relay_file("bedroom", sound)
    assert url.startswith("http://127.0.0.1:6370/v1/player-relay/")   # stubs: loopback
    assert api.relay_target(url) == os.path.realpath(sound)


async def test_relay_file_refuses_anything_outside_the_data_folder(tmp_path, sound) -> None:
    from domovoi.sdk import PlaybackAPI

    api = PlaybackAPI("sleep", data_dir=tmp_path / "data")
    outside = tmp_path / "Music" / "song.mp3"
    outside.parent.mkdir()
    outside.write_bytes(DATA)
    for path in (outside, tmp_path / "data" / ".." / "Music" / "song.mp3",
                 tmp_path / "data", tmp_path / "data" / "sounds" / "missing.ogg"):
        with pytest.raises(ValueError):
            await api.relay_file("bedroom", path)
    with pytest.raises(ValueError):
        await PlaybackAPI("sleep").relay_file("bedroom", sound)      # no data folder


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
async def test_relay_file_follows_links_before_it_judges(tmp_path, sound) -> None:
    from domovoi.sdk import PlaybackAPI

    secret = tmp_path / "elsewhere.ogg"
    secret.write_bytes(DATA)
    link = tmp_path / "data" / "sounds" / "link.ogg"
    link.symlink_to(secret)
    with pytest.raises(ValueError):
        await PlaybackAPI("sleep", data_dir=tmp_path / "data").relay_file("bedroom", link)


def test_a_plugins_sdk_hands_playback_its_data_folder(tmp_path) -> None:
    from domovoi.sdk.facade import PluginSDK

    sdk = PluginSDK(slug="sleep", data_dir=tmp_path / "data")
    assert sdk.playback.data_dir == tmp_path / "data"


async def test_the_recording_playback_mints_and_records(sound) -> None:
    from domovoi.sdk.testing import RecordingPlayback

    pb = RecordingPlayback()
    url = await pb.relay_file("bedroom", sound)
    assert player_relay.target_for(url) == os.path.realpath(sound)
    assert pb.calls[-1] == {"action": "relay_file", "room_id": "bedroom",
                            "path": os.path.realpath(sound)}


# ─── A queued local entry moving rooms ───────────────────────────────────


async def test_a_queued_local_entry_is_reminted_without_an_outbound_check(monkeypatch, sound) -> None:
    from domovoi import net_safety, relay_queue

    async def no_fetch(*_a, **_k):
        raise AssertionError("a local file is never vetted as a URL")

    monkeypatch.setattr(net_safety, "avet_outbound_url", no_fetch)
    url = await relay_queue._mint("den", str(sound), player_relay.LOCAL, ROUTE)
    assert url is not None and player_relay.target_for(url) == str(sound)


# ─── A queue of local files in one room ─────────────────────────────────


async def test_queued_local_files_share_the_room(app, tmp_path, sound) -> None:
    """A story queues its next passage while the last one plays: minting
    the second must not end the first."""
    second = tmp_path / "data" / "sounds" / "two.ogg"
    second.write_bytes(DATA)
    first_url, second_url = _local(sound), _local(second)
    assert (await _get(app, first_url)).status_code == 200
    assert (await _get(app, second_url)).status_code == 200


async def test_a_queued_local_file_opens_when_its_turn_comes(app, monkeypatch, sound) -> None:
    """No 30-second window: the player reaches a queued entry minutes
    later (or reads it ahead for a gapless start)."""
    now = [1000.0]
    monkeypatch.setattr(player_relay, "_clock", lambda: now[0])
    url = _local(sound)
    now[0] += 20 * 60
    assert (await _get(app, url)).status_code == 200
    now[0] += player_relay.FILE_TTL_SEC
    assert (await _get(app, url)).status_code == 404


async def test_a_remote_relay_ends_the_rooms_local_files(app, sound) -> None:
    url = _local(sound)
    player_relay.mint("kitchen", "http://files.example/song.flac", ROUTE, kind="file")
    assert (await _get(app, url)).status_code == 404


async def test_a_local_mint_ends_the_rooms_remote_relay(app, sound) -> None:
    remote = player_relay.mint("kitchen", "http://files.example/song.flac", ROUTE, kind="file")
    _local(sound)
    assert player_relay.token_of(remote) not in player_relay._GRANTS


def test_a_room_holds_a_bounded_number_of_local_files(sound) -> None:
    urls = [_local(sound) for _ in range(player_relay.MAX_LOCAL_PER_ROOM + 5)]
    live = [u for u in urls if player_relay.token_of(u) in player_relay._GRANTS]
    assert len(live) == player_relay.MAX_LOCAL_PER_ROOM
    assert live == urls[-player_relay.MAX_LOCAL_PER_ROOM:]           # the oldest went
    other = _local(sound, room="den")
    assert player_relay.token_of(other) in player_relay._GRANTS      # per room
