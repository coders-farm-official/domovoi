"""Core-process entry point for the games hub.

* ``GET  /v1/plugins/games/catalog`` — installed game types (device tier).
* ``WS   /v1/plugins/games/live``    — the live connection (device tier:
  the household token as ``?token=`` from a browser, or ``X-Device-Token``).
* a ``games_clock`` long-run worker ticks timed games and sweeps idle rooms.

Game types come from every enabled plugin that registers the
``household-games`` capability: an object with ``game_types()`` returning
:class:`~domovoi_plugin_games.hub.GameType` objects. The hub asks again on
every lookup, so a game plugin enabled later appears without a restart.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from domovoi.sdk import LongRunWorker, device_endpoint

from domovoi_plugin_games import GAMES_CAPABILITY
from domovoi_plugin_games.hub import Hub
from domovoi_plugin_games.link import contract
from domovoi_plugin_games.link.fh import FriendHousesTransport
from domovoi_plugin_games.link.link import Link
from domovoi_plugin_games.store import TableStore

log = logging.getLogger(__name__)

# One message may carry a finished drawing; nothing legitimate is bigger.
MAX_MESSAGE_BYTES = 768 * 1024
TICK_SEC = 0.5
FRIENDS_EVERY_SEC = 300.0     # re-read friends (and say hello) this often


def _catalog(sdk: Any):
    def games():
        for provider in sdk.capabilities.get_all(GAMES_CAPABILITY):
            try:
                yield from provider.game_types()
            except Exception:  # noqa: BLE001 — one broken plugin must not hide the rest
                log.exception("a household-games provider failed")
    return games


class GamesClock(LongRunWorker):
    name = "games_clock"
    stub_suppressed = False

    def __init__(self, hub: Hub) -> None:
        self.hub = hub

    async def run(self, shutdown: asyncio.Event) -> None:
        last_friends = -FRIENDS_EVERY_SEC
        loop = asyncio.get_running_loop()
        while not shutdown.is_set():
            try:
                self.hub.tick()
            except Exception:  # noqa: BLE001
                log.exception("games tick failed")
            if self.hub.link is not None and loop.time() - last_friends >= FRIENDS_EVERY_SEC:
                last_friends = loop.time()
                try:
                    await asyncio.wait_for(self.hub.link.refresh_friends(), 30)
                    self.hub.push_friends()
                except Exception:  # noqa: BLE001 — Friend Houses off or slow: try next time
                    log.info("games: friend houses not reachable right now")
            try:
                await asyncio.wait_for(shutdown.wait(), self.hub.tick_interval(TICK_SEC))
            except asyncio.TimeoutError:
                pass


def build_router(hub: Hub) -> APIRouter:
    router = APIRouter()

    # Device tier, not an open GET: core flags a friend_houses plugin that
    # has routes anyone on the network could call (SDK 1.19 "Tiers").
    @router.get("/catalog")
    @device_endpoint
    async def catalog() -> dict:
        return {"games": [hub.describe(g) for g in hub.game_types().values()]}

    @router.websocket("/live")
    @device_endpoint
    async def live(ws: WebSocket) -> None:
        await ws.accept()
        conn = hub.connect()

        async def pump() -> None:
            while True:
                msg = await conn.outbox.get()
                await ws.send_text(json.dumps(msg, separators=(",", ":")))

        sender = asyncio.create_task(pump())
        try:
            while True:
                raw = await ws.receive_text()
                if len(raw) > MAX_MESSAGE_BYTES:
                    conn.outbox.put_nowait({"t": "error", "message": "message too large"})
                    continue
                try:
                    msg = json.loads(raw)
                except ValueError:
                    conn.outbox.put_nowait({"t": "error", "message": "not JSON"})
                    continue
                hub.receive(conn, msg)
        except WebSocketDisconnect:
            pass
        finally:
            hub.disconnect(conn)
            sender.cancel()

    return router


def register(ctx: Any) -> None:
    sdk = ctx.sdk
    store = TableStore(sdk.db.session_scope)
    hub = Hub(_catalog(sdk), store=store)
    fh = getattr(sdk, "friend_houses", None)
    link = None
    if fh is not None:
        # Play Online (SDK 1.19): the same games hub in friend houses an
        # admin turned "Apps with this friend" on for.
        link = Link(hub, FriendHousesTransport(fh), store=store)
        hub.attach_link(link)
        fh.on_mail(link.on_mail, contract.SCHEMA, images=True)

        async def friends_changed() -> None:
            await link.refresh_friends()
            hub.push_friends()

        fh.on_friends_changed(friends_changed)
    async def restore_tables() -> None:
        """By-mail tables survive restarts: deal each again from its seed
        and replay its changes; put our players back at friends' tables."""
        tables, guests = await store.load()
        for code, row in tables:
            if not hub.restore_table(code, row):
                log.warning("games: a by-mail table (%s) couldn't be restored: its game isn't installed", row.get("game"))
        if link is not None:
            for house, code, data in guests:
                link.restore_guest(house, code, data)

    ctx.add_startup_hook(restore_tables, name="restore_tables", after="core.db_ready")
    if hasattr(ctx, "on_disable"):
        ctx.on_disable(store.stop)
    ctx.add_router(build_router(hub))
    ctx.add_worker(GamesClock(hub))
