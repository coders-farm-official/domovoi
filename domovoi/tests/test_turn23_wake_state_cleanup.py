"""TURN-23: a room's wake facts from its device's hello don't outlive it.

`satellite_wake_words` (the words the device runs) and `satellite_wake_max`
(how many it can) are live device facts: they go when nobody speaks for
the room any more, and the dashboard reads the room's stored copy
(room_wake_words) while it is offline. `satellite_wake_word`, the room's
last known word, stays past a disconnect (the user manual names it,
test_satellite_wake_word) and goes when the room is deleted or merged
away.
"""

from __future__ import annotations

import inspect
import json
import types

import pytest
from fastapi.testclient import TestClient

from domovoi import main as core_main
from domovoi.main import app
from domovoi.streaming import StreamSession, forget_room_wake_state


@pytest.fixture(autouse=True)
def _accept_every_hello(monkeypatch: pytest.MonkeyPatch):
    async def _accept(self, ctrl):
        self.token_authenticated = True
        return True

    monkeypatch.setattr(StreamSession, "_validate_pairing", _accept)
    # The household word's push after a hello (wake_default.on_hello) reads
    # the test lane's real database, whatever these tests patch: a room it
    # has never seen gets `set_wake_word` whenever the lane's household
    # word is one that is always available (the boot word, after a wake-
    # word test removed the setting), at any moment around the turn's own
    # frames. Not what these tests are about: test_wake_default covers it.
    monkeypatch.setattr(StreamSession, "_apply_wake_default", lambda self, reported: None)


def test_session_close_drops_device_facts_keeps_last_word() -> None:
    with TestClient(app) as client:
        state = app.state
        with client.websocket_connect("/v1/stream/den") as ws:
            ws.send_text(json.dumps({
                "type": "hello", "room_id": "den", "wake_word": "hey_jarvis",
                "wake_words": ["hey_jarvis", "alexa"], "wake_words_max": 3,
            }))
            assert ws.receive_json()["type"] == "ready"
            ws.send_text(json.dumps({"type": "ping"}))
            assert ws.receive_json() == {"type": "pong"}
            assert state.satellite_wake_words.get("den") == ["hey_jarvis", "alexa"]
            assert state.satellite_wake_max.get("den") == 3
            assert state.satellite_wake_word.get("den") == "hey_jarvis"
        assert "den" not in state.satellite_wake_words
        assert "den" not in state.satellite_wake_max
        assert state.satellite_wake_word.get("den") == "hey_jarvis"
        state.satellite_wake_word.pop("den", None)


def test_old_socket_closing_keeps_a_reconnects_new_words() -> None:
    """The reconnect race: the new socket's hello has written its words but
    it is not registered yet when the old socket finally closes. The new
    one holds the room's facts from its hello on."""
    with TestClient(app) as client:
        state = app.state
        with client.websocket_connect("/v1/stream/attic") as ws:
            ws.send_text(json.dumps({
                "type": "hello", "room_id": "attic", "wake_word": "hey_jarvis",
                "wake_words": ["hey_jarvis"], "wake_words_max": 1,
            }))
            assert ws.receive_json()["type"] == "ready"
            # The new device's hello, mid-handshake (not in active_sessions).
            newer = _session("attic", state)
            newer._hold_wake_facts(state)
            state.satellite_wake_words["attic"] = ["alexa", "hey_jarvis"]
            state.satellite_wake_max["attic"] = 2
        assert state.satellite_wake_words.get("attic") == ["alexa", "hey_jarvis"]
        assert state.satellite_wake_max.get("attic") == 2
        newer._release_wake_facts()
        assert "attic" not in state.satellite_wake_words
        assert "attic" not in state.satellite_wake_max


def _session(room: str, state) -> StreamSession:
    """A session as far as the wake-fact bookkeeping goes."""
    sess = object.__new__(StreamSession)
    sess.ws = types.SimpleNamespace(app=types.SimpleNamespace(state=state))
    sess.room_id = room
    sess._wake_token = object()
    sess._wake_room = None
    return sess


def test_several_devices_the_last_one_out_clears_whoever_wrote_last() -> None:
    """A (the room's speaker) says hello, then B, whose hello wrote last;
    B leaves first, A last: A's leaving clears them."""
    state = types.SimpleNamespace(
        satellite_wake_word={}, satellite_wake_words={}, satellite_wake_max={},
    )
    a, b = _session("den", state), _session("den", state)
    for s in (a, b):
        s._hold_wake_facts(state)
    state.satellite_wake_words["den"] = ["hey_jarvis", "alexa"]
    state.satellite_wake_max["den"] = 2
    b._release_wake_facts()
    assert state.satellite_wake_words.get("den") == ["hey_jarvis", "alexa"]
    a._release_wake_facts()
    assert "den" not in state.satellite_wake_words
    assert "den" not in state.satellite_wake_max
    a._release_wake_facts()           # twice is harmless


def test_a_session_moved_to_another_room_releases_the_first() -> None:
    state = types.SimpleNamespace(satellite_wake_words={"den": ["x"]}, satellite_wake_max={"den": 1})
    a = _session("den", state)
    a._hold_wake_facts(state)
    a.room_id = "loft"
    a._hold_wake_facts(state)
    assert "den" not in state.satellite_wake_words
    assert state.satellite_wake_holders == {"loft": {a._wake_token}}


def test_room_deleted_forgets_everything() -> None:
    app_ = types.SimpleNamespace(state=types.SimpleNamespace(
        satellite_wake_word={"den": "hey_jarvis", "loft": "alexa"},
        satellite_wake_words={"den": ["hey_jarvis"]},
        satellite_wake_max={"den": 2},
    ))
    forget_room_wake_state(app_, "den", keep_word=True)
    assert app_.state.satellite_wake_word == {"den": "hey_jarvis", "loft": "alexa"}
    assert app_.state.satellite_wake_words == {} and app_.state.satellite_wake_max == {}
    forget_room_wake_state(app_, "den", keep_word=False)
    assert app_.state.satellite_wake_word == {"loft": "alexa"}
    # An app with none of the tables is fine.
    forget_room_wake_state(types.SimpleNamespace(state=types.SimpleNamespace()), "den",
                           keep_word=False)


def test_delete_and_merge_call_it() -> None:
    for fn in (core_main.admin_delete_room, core_main.admin_merge_rooms):
        assert "forget_room_wake_state(app, " in inspect.getsource(fn)
