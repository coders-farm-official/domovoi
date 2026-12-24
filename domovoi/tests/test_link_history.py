"""The room drawer's two lines about a satellite's links: how it gets the
room's music and why, and when its voice socket last closed. Also: a room
player that is slow to set up never holds back `ready`."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from domovoi import link_history, room_sound


def _app(refused=None):
    pl = SimpleNamespace(refused=refused or {})
    return SimpleNamespace(state=SimpleNamespace(room_playout=pl))


def _live(syncs: bool):
    return SimpleNamespace(abilities=SimpleNamespace(allows=lambda name: syncs))


def test_music_path(monkeypatch):
    speakers: list[str] = []
    monkeypatch.setattr(room_sound, "synced_speakers", lambda app, room: speakers)
    app = _app({"den": ("pairing_rejected", None)})
    path = lambda live: link_history.music_path(app, live, "den", "den")  # noqa: E731
    assert path(None) is None
    assert path(_live(False))["path"] == "own_player"
    assert "software can't" in path(_live(False))["label"]
    assert "pairing" in path(_live(True))["label"]
    app.state.room_playout.refused["den"] = ("pairing_rejected", "192.0.2.9")
    assert "pairing" not in path(_live(True))["label"], "a stranger's knock is ignored"
    speakers.append("kitchen")
    assert path(_live(True))["path"] == "none"
    speakers.append("den")
    assert path(_live(True)) == {"path": "synced", "label": "plays in step with the room"}


def test_last_close_says_why_in_fixed_words():
    app = _app()
    assert link_history.last_close(app, "den") is None
    link_history.note_close(app, "den", 1006)
    assert "Wi-Fi or power" in link_history.last_close(app, "den")["label"]
    link_history.note_close(app, "den", None)
    assert link_history.last_close(app, "den")["label"] == "the connection closed"
    link_history.note_close(app, "den", 1001, replaced=True)
    assert "replacing" in link_history.last_close(app, "den")["label"]


def test_a_hanging_player_setup_is_not_waited_for_and_still_finishes():
    async def scenario():
        gate = asyncio.Event()
        finished: list[str] = []

        async def ensure_room(room_id):
            await gate.wait()
            finished.append(room_id)

        await asyncio.wait_for(
            link_history.bounded_player_setup(ensure_room, "den", wait_s=0.05), 2.0)
        assert finished == []
        gate.set()
        await asyncio.sleep(0.01)
        assert finished == ["den"]

    asyncio.run(scenario())


def test_a_quick_setup_failure_still_reaches_the_caller():
    async def ensure_room(room_id):
        raise RuntimeError("no docker")

    with pytest.raises(RuntimeError):
        asyncio.run(link_history.bounded_player_setup(ensure_room, "den"))


@pytest.mark.parametrize("reason", ["pairing_rejected", "proto_unsupported",
                                    "not_in_room", "bad_hello"])
def test_every_room_audio_refusal_has_words(reason):
    assert reason in link_history._AUDIO_REFUSALS
