"""The live websocket, mounted the way the core mounts it (behind the
plugin gate): the household token opens it, and a hello round-trips."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from domovoi import plugin_http
from domovoi.tests.auth_testkit import install_fake_db

from domovoi_plugin_games.core import build_router
from domovoi_plugin_games.hub import Hub

SLUG = "games"
TOKEN = "household-token"


@pytest.fixture
def client(monkeypatch):
    install_fake_db(monkeypatch, admin=True, sessions={"admin"}, device_token=TOKEN)
    plugin_http._mounted.pop(SLUG, None)
    app = FastAPI()
    plugin_http.mount_plugin_router(app, SLUG, build_router(Hub(lambda: [])))
    try:
        yield TestClient(app)
    finally:
        plugin_http._plugin_enabled.pop(SLUG, None)
        plugin_http._mounted.pop(SLUG, None)
        plugin_http._open_sockets.pop(SLUG, None)


def test_the_token_opens_the_socket_and_hello_is_welcomed(client) -> None:
    with client.websocket_connect(f"/v1/plugins/{SLUG}/live?token={TOKEN}") as ws:
        ws.send_text('{"t":"hello","profile":{"id":"player-0001","name":"Alex"}}')
        msg = ws.receive_json()
        assert msg["t"] == "welcome" and msg["you"] == "player-0001"
        ws.send_text("not json")
        assert ws.receive_json() == {"t": "error", "message": "not JSON"}


def test_no_token_no_socket(client) -> None:
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect(f"/v1/plugins/{SLUG}/live") as ws:
            ws.receive_json()
    assert exc.value.code == 1008


def test_catalog_needs_the_household_token(client) -> None:
    assert client.get(f"/v1/plugins/{SLUG}/catalog").status_code == 401
    r = client.get(f"/v1/plugins/{SLUG}/catalog", headers={"X-Device-Token": TOKEN})
    assert r.json() == {"games": []}
