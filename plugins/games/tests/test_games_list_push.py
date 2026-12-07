"""CRD-W02: switching a game plugin off and on again while the Games page
is open. The page showed "no games installed" until it was reloaded: it
learns the game list in its welcome, and nothing told it when the list
changed. The clock worker now pushes the list when it differs, and the
page's socket uses the household token as a subprotocol (SDK 1.26)."""

from __future__ import annotations

import asyncio
import base64

from fastapi import FastAPI
from fastapi.testclient import TestClient

from domovoi import plugin_http
from domovoi.tests.auth_testkit import install_fake_db

from domovoi_plugin_games import core
from domovoi_plugin_games.core import GamesClock, build_router
from domovoi_plugin_games.hub import Hub


class _Game:
    def __init__(self, gid: str) -> None:
        self.id = gid
        self.name = gid.title()
        self.plugin = "cards"
        self.min_players = 1
        self.max_players = 4


def _drain(conn) -> list[dict]:
    out = []
    while not conn.outbox.empty():
        out.append(conn.outbox.get_nowait())
    return out


def _hello(hub: Hub, n: int):
    c = hub.connect()
    hub.receive(c, {"t": "hello", "profile": {"id": f"player-{n:04d}", "name": f"P{n}"},
                    "key": f"key-of-player-{n:04d}"})
    _drain(c)
    return c


def test_a_game_plugin_switched_off_and_on_reaches_open_pages() -> None:
    installed = [_Game("rummy")]
    hub = Hub(lambda: list(installed))
    page = _hello(hub, 1)
    not_hello = hub.connect()

    assert hub.push_games_if_changed() is False          # the first look only records
    assert _drain(page) == []

    installed.clear()                                     # Cards switched off
    assert hub.push_games_if_changed() is True
    assert _drain(page) == [{"t": "games", "games": []}]

    assert hub.push_games_if_changed() is False          # nothing new: nothing sent
    assert _drain(page) == []

    installed.append(_Game("rummy"))                      # and on again
    assert hub.push_games_if_changed() is True
    (msg,) = _drain(page)
    assert msg["t"] == "games" and [g["id"] for g in msg["games"]] == ["rummy"]
    assert _drain(not_hello) == []                        # only pages that said hello


def test_the_clock_worker_pushes_the_change(monkeypatch) -> None:
    monkeypatch.setattr(core, "GAMES_EVERY_SEC", 0.0)
    monkeypatch.setattr(core, "TICK_SEC", 0.01)
    installed = [_Game("rummy")]
    hub = Hub(lambda: list(installed))
    page = _hello(hub, 1)

    async def run() -> list[dict]:
        stop = asyncio.Event()
        task = asyncio.create_task(GamesClock(hub).run(stop))
        await asyncio.sleep(0.05)
        installed.clear()
        for _ in range(100):
            await asyncio.sleep(0.01)
            if not page.outbox.empty():
                break
        stop.set()
        await asyncio.wait_for(task, 5)
        return _drain(page)

    assert {"t": "games", "games": []} in asyncio.run(run())


def test_the_page_opens_the_socket_with_the_token_as_a_subprotocol(monkeypatch) -> None:
    token = "household-token"
    install_fake_db(monkeypatch, admin=True, sessions={"admin"}, device_token=token)
    for d in (plugin_http._mounted, plugin_http._plugin_enabled, plugin_http._open_sockets):
        d.pop("games", None)
    app = FastAPI()
    plugin_http.mount_plugin_router(app, "games", build_router(Hub(lambda: [])))
    offer = "domovoi.device-token-b64." + base64.urlsafe_b64encode(token.encode()).decode().rstrip("=")
    try:
        with TestClient(app).websocket_connect("/v1/plugins/games/live", subprotocols=[offer]) as ws:
            assert ws.accepted_subprotocol == offer
            ws.send_text('{"t":"hello","profile":{"id":"player-0001","name":"Alex"}}')
            assert ws.receive_json()["t"] == "welcome"
    finally:
        for d in (plugin_http._mounted, plugin_http._plugin_enabled, plugin_http._open_sockets):
            d.pop("games", None)
