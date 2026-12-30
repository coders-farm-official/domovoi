"""What a satellite's hello cached isn't dropped by its old connection.

A reconnect says hello, then waits (its room's music player) before it is
registered. The old connection's teardown in that window still counted as
the live one and dropped the new hello's version, so the satellite looked
as if it had none.
"""

from __future__ import annotations

import json
import time
import types

import pytest
from fastapi.testclient import TestClient

from domovoi.main import app
from domovoi.streaming import StreamSession


@pytest.fixture(autouse=True)
def _accept_every_hello(monkeypatch: pytest.MonkeyPatch):
    async def _accept(self, ctrl):
        self.token_authenticated = True
        return True

    monkeypatch.setattr(StreamSession, "_validate_pairing", _accept)
    monkeypatch.setattr(StreamSession, "_apply_wake_default", lambda self, reported: None)


def _until(check, timeout: float = 15.0) -> bool:
    deadline = time.monotonic() + timeout
    while not check():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.02)
    return True


def _hello(ws, room: str) -> None:
    ws.send_text(json.dumps({"type": "hello", "room_id": room, "synced_sha": "abc1234"}))
    assert ws.receive_json()["type"] == "ready"
    ws.send_text(json.dumps({"type": "ping"}))
    assert ws.receive_json() == {"type": "pong"}


def test_a_close_drops_the_version_it_said() -> None:
    with TestClient(app) as client:
        state = app.state
        with client.websocket_connect("/v1/stream/porch") as ws:
            _hello(ws, "porch")
            assert state.satellite_synced_sha.get("porch") == "abc1234"
            # The hello itself took the facts: what the race fix rests on.
            assert state.satellite_fact_owners["porch"] is state.active_satellites["porch"]
        assert _until(lambda: "porch" not in state.satellite_synced_sha)


def test_an_old_close_keeps_a_reconnects_new_version() -> None:
    with TestClient(app) as client:
        state = app.state
        with client.websocket_connect("/v1/stream/loft") as ws:
            _hello(ws, "loft")
            # The new connection's hello, before it is registered.
            newer = object.__new__(StreamSession)
            newer.ws = types.SimpleNamespace(app=types.SimpleNamespace(state=state))
            newer.satellite_id = "loft"
            newer._hold_device_facts()
            state.satellite_synced_sha["loft"] = "def5678"
        assert _until(lambda: "loft" not in state.active_satellites)
        time.sleep(0.2)         # the rest of the old one's teardown
        assert state.satellite_synced_sha.get("loft") == "def5678"
        state.satellite_synced_sha.pop("loft", None)
        state.satellite_fact_owners.pop("loft", None)


async def test_a_hello_that_fails_before_registering_leaves_nothing(monkeypatch) -> None:
    state = types.SimpleNamespace(satellite_synced_sha={}, active_satellites={}, active_sessions={})

    async def accept():
        return None

    sess = object.__new__(StreamSession)
    sess.ws = types.SimpleNamespace(app=types.SimpleNamespace(state=state), accept=accept)
    sess.satellite_id = "shed"

    async def hello_then_fail(self):
        self._hold_device_facts()
        state.satellite_synced_sha["shed"] = "abc1234"
        raise RuntimeError("database away")

    monkeypatch.setattr(StreamSession, "_await_hello", hello_then_fail)
    with pytest.raises(RuntimeError):
        await sess.run()
    assert "shed" not in state.satellite_synced_sha
    assert "shed" not in state.satellite_fact_owners
