"""A plugin websocket opened with the household token as a SUBPROTOCOL
(SDK 1.26), never in the URL.

The Games page put the token in ``?token=``: a browser prints a failed
socket's URL in its console, and a proxy logs it. The page now offers
``domovoi.device-token-b64.<base64url(token)>`` (the element /ws/state and
the document sockets already read); the core's gate reads it, and the
plugin's own ``ws.accept()`` echoes it, which a browser requires.
"""

from __future__ import annotations

import base64

import pytest
from fastapi import APIRouter, FastAPI, WebSocket
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from domovoi import admin_auth, plugin_http, webkit
from domovoi.tests.auth_testkit import install_fake_db

SLUG = "wsproto"
TOKEN = "household-token"
PATH = f"/v1/plugins/{SLUG}/live"


def sub(token: str) -> str:
    b64 = base64.urlsafe_b64encode(token.encode("utf-8")).decode("ascii").rstrip("=")
    return admin_auth.WS_DEVICE_TOKEN_SUBPROTOCOL_B64 + b64


def _router(own: str | None = None) -> APIRouter:
    router = APIRouter()

    @router.websocket("/live")
    @webkit.device_endpoint
    async def live(websocket: WebSocket) -> None:
        if own:
            await websocket.accept(subprotocol=own)
        else:
            await websocket.accept()
        await websocket.send_json({"hello": True})

    return router


def _forget() -> None:
    for d in (plugin_http._plugin_enabled, plugin_http._mounted, plugin_http._open_sockets):
        d.pop(SLUG, None)


@pytest.fixture
def client(monkeypatch):
    install_fake_db(monkeypatch, admin=True, sessions={"admin"}, device_token=TOKEN)
    _forget()
    app = FastAPI()
    plugin_http.mount_plugin_router(app, SLUG, _router())
    try:
        yield TestClient(app)
    finally:
        _forget()


def test_the_subprotocol_opens_the_socket_and_is_echoed(client) -> None:
    with client.websocket_connect(PATH, subprotocols=[sub(TOKEN)]) as ws:
        assert ws.accepted_subprotocol == sub(TOKEN)
        assert ws.receive_json() == {"hello": True}


@pytest.mark.parametrize("offer", [sub("not-the-token"), "domovoi.device-token-b64.%%%", "other"])
def test_a_wrong_or_broken_subprotocol_is_refused(client, offer) -> None:
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect(PATH, subprotocols=[offer]) as ws:
            ws.receive_json()
    assert exc.value.code == 1008


def test_a_plugin_that_names_its_own_subprotocol_keeps_it(monkeypatch) -> None:
    install_fake_db(monkeypatch, admin=True, sessions={"admin"}, device_token=TOKEN)
    _forget()
    app = FastAPI()
    plugin_http.mount_plugin_router(app, SLUG, _router(own="game.v1"))
    try:
        with TestClient(app).websocket_connect(PATH, subprotocols=["game.v1", sub(TOKEN)]) as ws:
            assert ws.accepted_subprotocol == "game.v1"
    finally:
        _forget()


def test_the_query_token_still_opens_it_for_older_pages(client) -> None:
    with client.websocket_connect(f"{PATH}?token={TOKEN}") as ws:
        assert ws.accepted_subprotocol is None
        assert ws.receive_json() == {"hello": True}


class _Ws:
    def __init__(self, headers: dict, query: dict | None = None) -> None:
        self.headers = headers
        self.query_params = query or {}


@pytest.mark.parametrize("token", ["household-token", "#Sam's (den) key!*", "ключ, с запятой "])
def test_any_token_survives_the_subprotocol(token) -> None:
    ws = _Ws({"sec-websocket-protocol": f"other, {sub(token)}"})
    assert admin_auth.offered_device_subprotocol(ws) == (token.strip(), sub(token))
    assert admin_auth.device_token_from_websocket(ws) == token.strip()


def test_the_header_wins_then_the_subprotocol_then_the_query() -> None:
    both = {"sec-websocket-protocol": sub("from-sub")}
    assert admin_auth.device_token_from_websocket(
        _Ws({**both, "x-device-token": "from-header"}, {"token": "from-query"})) == "from-header"
    assert admin_auth.device_token_from_websocket(_Ws(both, {"token": "from-query"})) == "from-sub"
    assert admin_auth.device_token_from_websocket(_Ws({}, {"token": "from-query"})) == "from-query"
    assert admin_auth.device_token_from_websocket(_Ws({})) is None
