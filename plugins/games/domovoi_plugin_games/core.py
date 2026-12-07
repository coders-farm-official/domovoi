"""Core-process entry point for the games hub.

* ``GET  /v1/plugins/games/catalog`` — installed game types (device tier).
* ``WS   /v1/plugins/games/live``    — the live connection (device tier:
  the household token as the ``domovoi.device-token-b64.`` subprotocol
  from a browser, or ``X-Device-Token``; never the pre-setup LAN grace,
  R7-PLG-1).
* a ``games_clock`` long-run worker ticks timed games and sweeps idle rooms.

Game types come from every enabled plugin that registers the
``household-games`` capability: an object with ``game_types()`` returning
:class:`~domovoi_plugin_games.hub.GameType` objects. The hub asks again on
every lookup, so a game plugin enabled later appears without a restart;
the clock worker pushes the new list to open pages when it changes
(CRD-W02: a page showed "no games installed" until it was reloaded).
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from domovoi.sdk import LongRunWorker, device_endpoint

from domovoi_plugin_games import GAMES_CAPABILITY
from domovoi_plugin_games.hub import MESSAGE_MAX, Hub
from domovoi_plugin_games.link import contract
from domovoi_plugin_games.link.fh import FriendHousesTransport
from domovoi_plugin_games.link.pictures import MAX_FILLED_BYTES
from domovoi_plugin_games.link.link import Link
from domovoi_plugin_games.store import TableStore

log = logging.getLogger(__name__)

# One message may carry a finished drawing; nothing legitimate is bigger.
MAX_MESSAGE_BYTES = MESSAGE_MAX
# The largest message sent to a page. A friend's table's view filled with
# the most pictures it may hold (pictures.MAX_FILLED_BYTES) plus the view
# itself (a friend's mail is at most 64 KiB) fits with room to spare. A
# view of a table hosted HERE is the game's own and may gather pictures
# from many moves, so it is not bounded by that sum; past this it is
# replaced by an error (R7-FHMAIL-1).
MAX_OUT_BYTES = MAX_FILLED_BYTES + 2 * 1024 * 1024
TICK_SEC = 0.5
# How often open pages are told about a game plugin switched on or off.
GAMES_EVERY_SEC = 2.0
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
        last_games = -GAMES_EVERY_SEC
        loop = asyncio.get_running_loop()
        while not shutdown.is_set():
            try:
                self.hub.tick()
            except Exception:  # noqa: BLE001
                log.exception("games tick failed")
            if loop.time() - last_games >= GAMES_EVERY_SEC:
                last_games = loop.time()
                try:
                    self.hub.push_games_if_changed()
                except Exception:  # noqa: BLE001
                    log.exception("games: reading the installed games failed")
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


async def _household_credential(ws: WebSocket) -> bool:
    """The core's gate admits a device-tier socket on the pre-setup LAN
    grace too; the games socket asks for the household token or an admin
    session even then (R7-PLG-1): nothing about setting a box up needs it.
    The gate already checked the credential itself; this only refuses the
    grace."""
    try:
        from domovoi import admin_auth

        return await admin_auth.check_device_websocket(ws) in ("ok", "admin")
    except Exception:  # noqa: BLE001 — a check that can't run is a refusal
        return False


def _source(ws: WebSocket) -> str | None:
    """The device's address, for the per-device table cap."""
    try:
        from domovoi import admin_auth

        return admin_auth.request_source(ws)
    except Exception:  # noqa: BLE001
        return ws.client.host if ws.client else None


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
        if not await _household_credential(ws):
            await ws.close(code=1008)
            return
        await ws.accept()
        conn = hub.connect(source=_source(ws))

        async def pump() -> None:
            while not conn.dead:
                msg = await conn.outbox.get()
                text = json.dumps(msg, separators=(",", ":"))
                if len(text) > MAX_OUT_BYTES:
                    log.warning("games: a %s message too large for the page was dropped", msg.get("t"))
                    hub.not_delivered(conn, msg)
                    text = json.dumps({"t": "error", "message": "that was too big to show"})
                await ws.send_text(text)
            # Its outbox filled: a client this far behind is cut off (R7-PLG-1).
            await ws.close(code=1008)

        sender = asyncio.create_task(pump())
        try:
            while not conn.dead:
                raw = await ws.receive_text()
                if len(raw) > MAX_MESSAGE_BYTES:
                    conn.put({"t": "error", "message": "message too large"})
                    continue
                try:
                    msg = json.loads(raw)
                except ValueError:
                    conn.put({"t": "error", "message": "not JSON"})
                    continue
                hub.receive(conn, msg)
        except (WebSocketDisconnect, RuntimeError):
            pass                       # closed (by the client, or by pump above)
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
