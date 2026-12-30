"""FastAPI entrypoint for the web management UI.

Single process, separate from the Domovoi server (port 6369 by
default). Reuses the Domovoi server's Postgres connection via
``web.backend.db.session_scope``.

Registers the route modules and the WebSocket, and runs the state
poll loop in lifespan.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import os
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from domovoi import (
    admin_auth, chat_access, config_env_writer, host_kind, house_id, outside_gate, remembered_settings,
    server_identity, settings_file, web_hop,
)
from domovoi import log_offload, offloop_spawn
from domovoi.build_info import build_info
from domovoi.config import settings
from domovoi.transport_guard import (
    # Aliased: WEB-4 ships a SECOND body limiter
    # (web.backend.middleware) with tighter, per-upload-route
    # budgets. Both run — see the stack below — so neither name may
    # shadow the other.
    BodyLimitMiddleware as TransportBodyLimitMiddleware,
    LanHostMiddleware,
)
from web.backend.api import acquisitions as acquisitions_api
from web.backend.api import auth as auth_api
from web.backend.api import calendar as calendar_api
from web.backend.api import captures as captures_api
from web.backend.api import capabilities as capabilities_api
from web.backend.api import chat as chat_api
from web.backend.api import collab as collab_api
from web.backend.api import help as help_api
from web.backend.api import house_copy as house_copy_api
from web.backend.api import freezes as freezes_api
from web.backend.api import recent_problems as recent_problems_api
from web.backend.api import config as config_api
from web.backend.api import containers as containers_api
from web.backend.api import denylist as denylist_api
from web.backend.api import devices as devices_api
from web.backend.api import claim_requests as claim_requests_api
from web.backend.api import device_moves as device_moves_api
from web.backend.api import audiobooks as audiobooks_api
from web.backend.api import documents as documents_api
from web.backend.api import files as files_api
from web.backend.api import files_archive as files_archive_api
from web.backend.api import fonts as fonts_api
from web.backend.api import friend_houses as friend_houses_api
from web.backend.api import away as away_api
from web.backend.api import offline_kit as offline_kit_api
from web.backend.api import printers as printers_api
from web.backend.api import guest_wifi as guest_wifi_api
from web.backend.api import phone_backup as phone_backup_api
from web.backend.api import kids_rooms as kids_rooms_api
from web.backend.api import calls as calls_api
from web.backend.api import house_backup as house_backup_api
from web.backend.api import files_security
from web.backend.api import greetings as greetings_api
from web.backend.api import images as images_api
from web.backend.api import models as models_api
from web.backend.api import music as music_api
from web.backend.api import music_aliases as music_aliases_api
from web.backend.api import music_listens as music_listens_api
from web.backend.api import music_artists as music_artists_api
from web.backend.api import music_genres as music_genres_api
from web.backend.api import lyrics as lyrics_api
from web.backend.api import lists as lists_api
from web.backend.api import recipes as recipes_api
from web.backend.api import music_queue as music_queue_api
from web.backend.api import music_groups as music_groups_api
from web.backend.api import routines as routines_api
from web.backend.api import library_tools as library_tools_api
from web.backend.api import nav_layout as nav_layout_api
from web.backend.api import news as news_api
from web.backend.api import playlists as playlists_api
from web.backend.api import people as people_api
from web.backend.api import podcasts as podcasts_api
# Radio is a PLUGIN feature: its web router mounts dynamically at
# /api/plugins/radio via the plugin host — no static import.
from web.backend.api import plugins as plugins_api
from web.backend.api import satellite_media as satellite_media_api
from web.backend.api import short_address as short_address_api
from web.backend.api import rooms as rooms_api
from web.backend.api import satellites as satellites_api
from web.backend.api import support_sessions as support_sessions_api
from web.backend.api import stats as stats_api
from web.backend.api import up_next as up_next_api
from web.backend.api import up_next_history as up_next_history_api
from web.backend.api import media_details as media_details_api
from web.backend.api import media_search as media_search_api
from web.backend.api import media_understanding as media_understanding_api
from web.backend.api import faces as faces_api
from web.backend.api import photos_organize as photos_organize_api
from web.backend.api import friend_shares as friend_shares_api
from web.backend.api import music_mix as music_mix_api
from web.backend.api import home_location as home_location_api
from web.backend.api import videos as videos_api
from web.backend.api import visualizer as visualizer_api
from web.backend.api import voice as voice_api
from web.backend.api import voice_history as voice_history_api
from web.backend.api import voices as voices_api
from web.backend.api import wake_words as wake_words_api
from web.backend.static_cache import (
    BUNDLE_ROUTE,
    RevalidatingStaticFiles,
    current_bundle,
)
from web.backend import outside_policy
from web.backend import plugin_host
from web.backend import short_address
from web.backend import realtime as realtime_mod
from web.backend.middleware import (
    BodyLimitMiddleware as UploadBodyLimitMiddleware,
    MediaCookieMiddleware,
    RequireRequestedWithMiddleware,
    SecurityHeadersMiddleware,
    cors_origin_regex,
)
from web.backend.realtime import (
    DEFAULT_POLL_INTERVAL_SEC,
    ListenTask,
    StateBroadcaster,
    StatePollLoop,
)
from web.backend.schemas import HealthResponse

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
# S5 (delta review 2026-10-16): no log line this process writes may carry
# the household token. Its uvicorn access log printed every
# ``?device_token=`` URL the dashboard builds, into the journal (kept on
# disk); every record now has credential values blanked as it is made,
# whatever logger or handler it goes through (domovoi/log_privacy.py).
from domovoi import log_privacy  # noqa: E402

log_privacy.install()
# Recent problems (Settings → System → Health): this process's last
# warnings and errors, in memory only, redacted like the lines above
# (domovoi/recent_problems.py; web/backend/api/recent_problems.py).
from domovoi import recent_problems  # noqa: E402

recent_problems.install()
log = logging.getLogger(__name__)


class _SnapshotPollOnlyAtDebug(logging.Filter):
    """Drop ``httpx`` INFO lines for the Domovoi server's snapshot
    endpoint unless the operator explicitly raised the verbosity to
    DEBUG. The realtime poll loop calls ``/v1/admin/snapshot`` every
    1.5 s; logging each one is ~40 noise lines per minute that drown
    real events. Other ``httpx`` INFO lines (a one-off ``announce-all``
    request, a 4xx anywhere) pass through unchanged.

    Implementation choice: keep the ``httpx`` logger at INFO so its
    other messages still flow. Filter checks the root logger's
    effective level — when the operator runs with ``LOG_LEVEL=DEBUG``
    to chase a problem, the snapshot polls come back into the log so
    timing / ordering can be inspected.
    """

    _SUPPRESSED_PATTERNS = ("/v1/admin/snapshot",)

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:
            return True
        if not any(p in msg for p in self._SUPPRESSED_PATTERNS):
            return True
        # It IS the snapshot poll line. Show it only when the root
        # logger is at DEBUG or below — otherwise drop.
        return logging.getLogger().getEffectiveLevel() <= logging.DEBUG


logging.getLogger("httpx").addFilter(_SnapshotPollOnlyAtDebug())


class _RoutinePollAccessOnlyAtDebug(logging.Filter):
    """Drop uvicorn access-log lines for the routine GETs the
    dashboard fires on a schedule, unless ``LOG_LEVEL=DEBUG``. Same
    level-aware idea as :py:class:`_SnapshotPollOnlyAtDebug`: bumping
    the operator's log level brings them back for timing inspection,
    but at the default ``INFO`` they're noise.

    The list is the set of endpoints the dashboard hits in a polling
    rhythm: ``/api/satellites`` (subscribed to wifi/presence events),
    the five sidebar-count GETs (``useSidebarCounts``), and the
    health probe. User-driven CRUD and one-shot fetches (search,
    drawer opens, detection feeds) keep logging normally so the log
    still shows interesting activity.
    """

    _SUPPRESSED_FRAGMENTS = (
        '"GET /api/satellites ',
        '"GET /api/people ',
        '"GET /api/calendar/events ',
        '"GET /api/music/library?limit=1 ',
        '"GET /api/plugins/manifest ',
        '"GET /api/health ',
    )

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:
            return True
        if not any(frag in msg for frag in self._SUPPRESSED_FRAGMENTS):
            return True
        return logging.getLogger().getEffectiveLevel() <= logging.DEBUG


logging.getLogger("uvicorn.access").addFilter(_RoutinePollAccessOnlyAtDebug())


# Where Claude Design's exported bundle lands.
_STATIC_DIR = Path(__file__).resolve().parent.parent / "static"

# Default LAN-friendly bind. Override via WEB_HOST + WEB_PORT.
_HOST = os.environ.get("WEB_HOST", "0.0.0.0")
_PORT = int(os.environ.get("WEB_PORT", "6369"))
_POLL_INTERVAL = float(
    os.environ.get("WEB_POLL_INTERVAL_SEC", str(DEFAULT_POLL_INTERVAL_SEC))
)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Start the state poll loop + LISTEN task alongside the FastAPI
    app, stop them on shutdown. The broadcaster is process-scoped so
    all workers (if multi-worker uvicorn) share it within a worker;
    cross-worker fanout would need Redis pub/sub but isn't required
    at homelab scale.

    The LISTEN task is the sub-second accelerator on top of the poll
    loop — see ``realtime.py``'s module docstring for the full
    contract. Start order: poll loop first (so emit_for_channel is
    operational), then listen task; reverse on shutdown.
    """
    # The internet answer as THIS process reads it (its own environment
    # and domovoi/.env), said once at boot like the core's.
    from domovoi import egress as _egress

    log_offload.install()  # only in the real server (main() asked for it)
    log.info("internet answer: %s", _egress.describe_policy())

    # Off switches the core holds but .env doesn't (domovoi/off_switches.py):
    # take what the record says, and stay closed until the core has answered.
    from domovoi import off_switches

    off_switches.replace(off_switches.recorded())
    off_switches.fail_closed()

    # A missing settings file with nothing remembered: the database says
    # whether that is a new house (domovoi/remembered_settings.py).
    if remembered_settings.needs_database():
        set_up: bool | None = None
        try:
            from web.backend.db import session_scope

            async with session_scope() as s:
                set_up = await asyncio.wait_for(admin_auth.has_admin_auth(s), 10)
        except Exception as e:  # noqa: BLE001 - counts as set up
            log.warning("settings: couldn't tell whether this house is set up: %s", type(e).__name__)
        remembered_settings.resolve(settings, set_up=set_up, keep=False)

    # Pillow's picture-size limit, set explicitly for this whole process,
    # plugins included (domovoi/image_safety.py; delta review S7, OPS-16).
    from domovoi import image_safety

    image_safety.configure_pillow()

    # This process signs too (satellite-media prepare bakes the server
    # identity into a card): say once at boot which library does it, or,
    # at ERROR, that cryptography is missing (domovoi/crypto_backend.py).
    from domovoi import crypto_backend

    crypto_backend.backend()

    # Fonts: a download a restart cut short leaves a staging folder behind.
    try:
        from web.backend.api import fonts as _fonts_api

        _fonts_api.sweep_staging()
    except Exception as e:  # never fatal
        log.warning("fonts staging sweep raised: %s", e)

    # Household device token (device tier): the web boots the same hook as
    # the core so a web-only throwaway has a token row and
    # ~/.domovoi/device-token.txt (0600) too. Whichever process boots first
    # mints; the other reads the row back. Never fatal.
    try:
        await admin_auth.ensure_device_token()
    except Exception as e:
        log.warning("device-token boot hook raised: %s", e)

    # Make the configured media libraries exist before anything reads the
    # Files registry. Nothing in the product used to create them, so a
    # headless server (which has no XDG desktop dirs) had no ~/Documents and
    # no ~/Pictures: build_core_libraries() dropped both libraries silently,
    # taking the "+ New document / spreadsheet / drawing" menu — which renders
    # only for core:documents — with them. The paths are CORE settings, but
    # the WEB process is the one that serves these libraries and writes into
    # them (uploads, document save, image save) and it owns CORE_LIBRARIES,
    # the table that drives the creation; the core cannot import web at all.
    # Both processes run as the same user (they share ~/.domovoi and the
    # device-token file), so web-created dirs are core-writable. Never fatal.
    try:
        files_security.ensure_core_library_dirs()
    except Exception as e:  # noqa: BLE001 — a media dir must not stop boot
        log.warning("media-library dir boot hook raised: %s", e)

    # Long-document jobs (web/backend/api/chat_doc_jobs.py): an upload a
    # phone's private job left behind when the process stopped goes now.
    from web.backend.api import chat_doc_jobs

    chat_doc_jobs.boot()
    chat_doc_jobs.start_sweeper()
    from web.backend.api import chat as chat_api
    chat_api.start_unsent_sweeper()

    broadcaster = StateBroadcaster()
    poll_loop = StatePollLoop(broadcaster, interval_sec=_POLL_INTERVAL)
    listen_task = ListenTask(poll_loop)

    app.state.broadcaster = broadcaster
    app.state.poll_loop = poll_loop
    app.state.listen_task = listen_task

    # The poster and thumbnail worker (web/backend/api/media_thumbs.py):
    # "ready" goes out on the state socket; the failure marks written
    # before the worker are cleared once. Never fatal.
    from web.backend.api import media_thumbs, thumb_prefetch

    media_thumbs.WORKER.on_ready = broadcaster.broadcast
    try:
        await media_thumbs.boot()
    except Exception as e:  # noqa: BLE001 — a cache folder must not stop boot
        log.warning("media thumbs boot hook raised: %s", e)

    # The newest photos' thumbnails, made ahead of anyone asking
    # (web/backend/api/thumb_prefetch.py). Not under stubs.
    if not settings.use_stubs:
        thumb_prefetch.start()

    # ── Plugin host boot (design §5.1) ───────────────────────────────
    # 1. Install the web-process import guard: after this point, no NEW
    #    domovoi.* module can load here except domovoi.webkit — plugin
    #    web code cannot drag core runtime into this process.
    # 2. Read the plugins registry, mount enabled plugins' web routers +
    #    realtime wiring, and wire the resync callbacks so a
    #    plugins_changed NOTIFY re-mounts live and refreshes the LISTEN
    #    channel set (§3.2 step 15).
    plugin_host.install_import_guard()
    plugin_host.HOST.broadcast = broadcaster.broadcast

    async def _refresh_listen_channels() -> None:
        listen_task.refresh_channels()

    plugin_host.HOST.on_channels_changed = _refresh_listen_channels
    realtime_mod.ON_PLUGINS_CHANGED = lambda: plugin_host.HOST.resync(app)
    try:
        await plugin_host.HOST.resync(app)
    except Exception as e:
        log.warning("plugin web host boot resync failed: %s", e)

    await poll_loop.start()
    await listen_task.start()
    # Claim approval's hourly sweep: what ran out, finished blocks, old asks.
    claim_requests_api.start_sweeper(broadcaster)

    # This process's model requests ask the core's queue for a slot first,
    # so a voice turn goes ahead of a chat reply (web/backend/
    # model_slot_client.py). Not under stubs: the suite has no core.
    from web.backend import model_slot_client

    if not settings.use_stubs:
        model_slot_client.install()
    # Memory use (domovoi/smart_memory.py): this process's model calls (the
    # text chat, a plugin's) read the live choice from the core's snapshot;
    # its own settings copy goes stale when Settings saves it.
    from domovoi import smart_memory
    from web.backend.domovoi_client import get_cached_snapshot

    smart_memory.set_mode_reader(lambda: (get_cached_snapshot() or {}).get("memory_use"))
    # ... and never counts the talking hours itself: it doesn't hear voice
    # history being deleted, so it uses the default hours (the core counts).
    smart_memory.set_counts_hours(False)

    # The short address (web/backend/short_address.py): port 80 hands a
    # browser over to this port, when port 80 is free and the admin's
    # switch is on. Not under stubs: the suite never binds port 80.
    if not settings.use_stubs:
        await short_address.SERVICE.start(host=_HOST, target_port=_PORT)

    # NOTE (stage C6): the Office-Suite stale-lock sweeper
    # (domovoi/workers/document_lock_sweeper.py) moved onto the core
    # process's declarative worker registry (design §4.5) with the rest
    # of the background workers — this lifespan no longer hand-wires it.
    # document_sessions rows are still written only by THIS process
    # (web/backend/api/documents.py); the core just sweeps the stale ones.

    # Read the build now, while the checkout is the code that was imported.
    await asyncio.to_thread(build_info)

    log.info("web backend started: bind=%s:%d", _HOST, _PORT)
    try:
        yield
    finally:
        model_slot_client.uninstall()
        smart_memory.set_mode_reader(None)
        await short_address.SERVICE.stop()
        await chat_doc_jobs.shutdown()
        await thumb_prefetch.stop()
        await chat_api.stop_unsent_sweeper()
        await claim_requests_api.stop_sweeper()
        # Co-editing rooms: last edits to Postgres, a version kept, sockets
        # told the server is restarting (they reconnect and resync).
        from web.backend.collab import workers as collab_workers
        from web.backend.collab.rooms import MANAGER as collab_rooms

        await collab_rooms.shutdown()
        await collab_workers.stop_scratch()
        await listen_task.stop()
        await poll_loop.stop()
        # Uninstall the import guard on shutdown. Irrelevant for a real
        # web process (it exits), essential for the test suite, where
        # web and core share one Python process and a persisting guard
        # would poison later core-side lazy imports.
        plugin_host.remove_import_guard()
        log.info("web backend stopped")


app = FastAPI(
    title="Domovoi Web",
    description="Management UI for the local-first voice domovoi.",
    lifespan=log_offload.around(lifespan),
)


@app.exception_handler(RequestValidationError)
async def _validation_error_body(request: Request, exc: RequestValidationError) -> JSONResponse:
    """FastAPI's own 422, minus what the caller sent (R8-MAIN151-1), as the
    core's handler does (domovoi/main.py). Its default body carries each
    error's ``input`` (and ``ctx``), so a too-short new admin password came
    straight back in the refusal, and so would any other secret posted in
    the wrong shape. Where (``loc``) and why (``msg``, ``type``) stay."""
    errors = [{k: v for k, v in e.items() if k not in ("input", "ctx")} for e in exc.errors()]
    return JSONResponse(status_code=422, content={"detail": jsonable_encoder(errors)})


# ─── Transport guards ─────────────────────────────────────────────────────
#
# Starlette wraps `user_middleware[0]` — the most recently added — around
# everything else, so this stack is written INNERMOST FIRST. What a request
# actually meets, outermost in:
#
#   SecurityHeaders → CORS → process-wide body cap → Host → upload budgets
#   → X-Requested-With → admin activity stamp → the router
#
# Every one of those refuses before a route is chosen, and the header
# middleware is outermost so its headers are stamped on their refusals too.

# CORE-42. The very innermost: an admin write restarts the idle hour only
# once the route answered 2xx, never on a refusal (422, 404, 409...).
app.add_middleware(admin_auth.AdminActivityMiddleware)

# A visitor from outside the home network is paired or signed in before they
# get anything (domovoi/outside_gate.py). Inside the house-cookie and media-
# cookie middlewares, so it reads this house's cookies and a paired browser's
# media cookie is still renewed; outside every route, static mounts and
# plugin routers included.
app.add_middleware(
    outside_gate.OutsideGate,
    is_open=lambda scope: outside_policy.is_open(scope, _STATIC_DIR),
    socket_token=lambda conn: (
        admin_auth.device_token_from_request(conn)
        or _offered_token_subprotocol(conn)[0]
        or admin_auth.device_token_from_websocket(conn)
    ),
    origin_ok=lambda conn: collab_api.origin_ok(conn),
)

# R7F-WEB-1. The read-only media cookie the dashboard's <img>/<video>
# requests carry instead of ?device_token=: set on the answer to a request
# whose X-Device-Token just validated (domovoi/admin_auth.py).
app.add_middleware(MediaCookieMiddleware)

# Two houses, one browser: the device cookies are named per house, so this
# learns this house's id before a route reads them (domovoi/house_id.py).
app.add_middleware(house_id.HouseCookieMiddleware)

# WEB-6. A write under /api/ without X-Requested-With is refused in front
# of the router, so no endpoint runs and nothing reads the body.
# Registered FIRST and therefore INNERMOST, so CORS still answers its own
# preflight (which carries no such header) and an oversized body is still
# refused 413 whether or not it brought one.
app.add_middleware(RequireRequestedWithMiddleware)

# WEB-4. The per-route upload budgets — a Piper voice, a plugin zip on its
# way to the core — sized to what those two handlers actually accept, and
# tighter than the transport ceilings below. Inside the process-wide cap,
# so the narrower number is the one a caller meets.
app.add_middleware(UploadBodyLimitMiddleware)

# ─── Host ─────────────────────────────────────────────────────────────────
# CORE-8: which names this server answers to at all. CORS (below) governs
# what a browser may READ cross-origin; a public name pointed at this box
# (DNS rebinding) is same-origin as far as the browser is concerned, so
# CORS never sees it — only the Host header does.

app.add_middleware(LanHostMiddleware)
# CORE-7: added after the host check so it wraps it — the cheapest
# possible refusal for a body nobody is going to read anyway. 1 MiB for
# an ordinary route; the upload routes keep the much larger ceilings in
# transport_guard.UPLOAD_LIMITS, two of which WEB-4 narrows above.
app.add_middleware(TransportBodyLimitMiddleware)


# ─── CORS (WEB-8) ─────────────────────────────────────────────────────────
# LAN-trust, narrowed to THIS PORT: a browser opening the dashboard by IP
# works, and so does the server switcher pointing one dashboard at another
# Domovoi — both are this port on a LAN host. Every other service on the
# same machine is a different origin but the same site, and the old
# any-port regex let a page served by one of them read this API with the
# dashboard's cookie attached.

app.add_middleware(
    CORSMiddleware,
    # cors_origin_regex is lan_origin_regex() with the port pinned, so the
    # host alternatives here and the core's WebSocket Origin check
    # (domovoi/transport_guard.py) stay ONE source: a page that cannot call
    # the REST API cannot open a socket either.
    allow_origin_regex=cors_origin_regex(_PORT),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Outside everything that reads the request: on a WSL host only, the scheme
# an HTTPS proxy on the PC names (domovoi/web_hop.py).
app.add_middleware(web_hop.ForwardedProtoMiddleware)


# ─── Response headers (WEB-8) ─────────────────────────────────────────────
# Registered last, so it wraps everything above and stamps CSP,
# X-Frame-Options, nosniff and Referrer-Policy onto every response this
# process makes — including a CORS preflight and the refusals from the two
# middlewares above.
app.add_middleware(SecurityHeadersMiddleware)


# ─── API routes ───────────────────────────────────────────────────────────

app.include_router(auth_api.router)
# plugin_host.router first: its literal /api/plugins/manifest (open) and
# /plugins/<slug>/static/* asset routes must win before the /{slug}
# matchers in plugins_api.
app.include_router(plugin_host.router)
app.include_router(plugins_api.router)
# The household's web menu (Settings → System → App layout): an open read
# beside the manifest, admin writes (V045 household_settings).
app.include_router(nav_layout_api.router)
# The Now Playing visualizer's added presets: household read, admin writes
# (files under visualizer_presets_dir; the standard set is static).
app.include_router(visualizer_api.router)
app.include_router(capabilities_api.router)
app.include_router(acquisitions_api.router)
app.include_router(music_api.router)
# "Also called" names (V019): its own module so /api/music/aliases/* stays
# clear of music_api's /library/{track_id} matchers.
app.include_router(music_aliases_api.router)
app.include_router(music_artists_api.router)
# Genres (V050): the Music page's Genres tab, open reads like Artists.
app.include_router(music_genres_api.router)
# Library tools (V058): /api/music/library-tools/* — its own literal
# prefix, clear of music_api's /library/{track_id} matchers.
app.include_router(library_tools_api.router)
# Listening history (V051, Up next P1): the players' listens, the summary,
# clearing a person's and deleting all. Literal paths, its own module.
app.include_router(music_listens_api.router)
app.include_router(up_next_api.router)
# Queue history (1.4.0): /api/music/up-next/history — admin reads of
# what Up next picked and why; read-only, its own literal prefix.
app.include_router(up_next_history_api.router)
app.include_router(music_mix_api.router)
app.include_router(media_understanding_api.router)
app.include_router(media_search_api.router)
# One photo's or video's details (the Photos Info sheet): household, the
# search's tier; places and faces follow their switches and shared screens.
app.include_router(media_details_api.router)
# Faces and people (1.5.0): household views and trains, admin merges named
# people; guests and shared screens get nothing.
app.include_router(faces_api.router)
# Photos organizing (1.6.0): Timeline, Favorites, Albums (household or
# "Only me"), Places, Memories, More like this. Guests get nothing.
app.include_router(photos_organize_api.router)
app.include_router(home_location_api.router)
# Groups (V060): /api/music/groups — named sets of rooms and the shared
# queues; its own literal prefix, proxied to the core.
app.include_router(music_groups_api.router)
# Listen along (1.5.0): /api/music/listen — a paired phone plays a room's
# music itself; proxied to the core like the groups.
app.include_router(music_groups_api.listen_router)
# Routines (1.6.0): /api/routines, proxied to the core, which runs them.
app.include_router(routines_api.router)
# Lyrics (V021): the household tier's synced-lyrics reads. Its own module,
# like the names above, so /api/music/lyrics/* and the /lyrics leaves stay
# clear of music_api's /library/{track_id} matchers.
app.include_router(lyrics_api.router)
# Room-queue editing + the device blocklist. Its own module so the
# /api/music/queue/{room_id} matcher stays clear of music_api's literal
# paths, and so the blocks sit on a prefix no room id can shadow.
app.include_router(music_queue_api.router)
app.include_router(music_queue_api.blocks_router)
app.include_router(music_queue_api.guests_router)
app.include_router(music_queue_api.guest_bans_router)
app.include_router(devices_api.router)
# Claim approval (1.5.0, design-notes CLAIM-APPROVAL.md): "this is me" on a
# second device, asked of the person's devices; first and lost device keys
# confirmed the same way (R7-CHAT-1); and the admin's move of an old id's
# chats to the device's new one.
app.include_router(claim_requests_api.asker_router)
app.include_router(claim_requests_api.people_router)
app.include_router(claim_requests_api.answer_router)
app.include_router(claim_requests_api.admin_router)
app.include_router(device_moves_api.router)
app.include_router(people_api.router)
app.include_router(denylist_api.router)
# People → Voice history: "Keep voice history" and "Delete all voice history".
app.include_router(voice_history_api.router)
# Media-prep BEFORE satellites: its /api/satellites/media/* paths must
# never be captured by the satellites router's /{room_id} parameters.
app.include_router(satellite_media_api.router)
# The card helper's one-time pass: no admin session, loopback only.
app.include_router(satellite_media_api.claim_router)
# The container guard: the banner's reads and the admin actions (docs/CONTAINER_GUARD.md).
app.include_router(containers_api.router)
# Satellite support sessions (1.5.0): literal /support paths and the
# /api/support-sessions prefix, ahead of the /{room_id} matchers.
app.include_router(support_sessions_api.router)
# Rooms and their satellites (1.5.0): the room drawer, proxied to the core.
app.include_router(rooms_api.router)
app.include_router(satellites_api.router)
app.include_router(satellites_api.timers_router)
app.include_router(calendar_api.router)
app.include_router(lists_api.router)
# Tools → Recipes (1.6.0): the recipe library; imports go through the core.
app.include_router(recipes_api.router)
app.include_router(config_api.router)
app.include_router(short_address_api.router)
app.include_router(playlists_api.router)
app.include_router(greetings_api.router)
app.include_router(voices_api.router)
app.include_router(voice_api.router)
app.include_router(wake_words_api.router)
app.include_router(captures_api.router)
app.include_router(documents_api.router)
# Co-editing (editors v1): the /api/collab/{doc_id} socket and version history.
app.include_router(collab_api.router)
app.include_router(files_api.router)
app.include_router(files_api.blocks_router)
app.include_router(files_archive_api.router)
# The editors' fonts: /api/fonts* and the /fonts/<family>/<file> files
# (bundled under web/static/fonts, added ones under FONTS_DIR), before the
# static mount so an added family is found too.
app.include_router(fonts_api.router)
# Printers, printing and scanning: proxies to the core's /v1/printers, /v1/print, /v1/scan.
app.include_router(printers_api.router)
app.include_router(guest_wifi_api.router)
# Phone backup (1.6.0): paired phones copy folders to Pictures/Phone backups.
app.include_router(phone_backup_api.router)
# Kids' rooms (1.6.0): settings and the listen log; listening is the core's /v1/kids-listen.
app.include_router(kids_rooms_api.router)
# Calls (1.6.0): ring keys, ringing choices, ask-first, the call log.
app.include_router(calls_api.router)
app.include_router(house_backup_api.router)
app.include_router(offline_kit_api.router)
# Friend Houses: proxies to the core's /v1/admin/friend-houses (security tier at both hops).
app.include_router(friend_houses_api.router)
# Photos between friend houses (1.6.0, P2): shares, album sharing, send to a friend.
app.include_router(friend_shares_api.router)
# Away chat (1.5.0): the phone's setup on the home network, System's list
# and switch, and the core's relay for requests from away.
app.include_router(away_api.router)
app.include_router(podcasts_api.router)
app.include_router(audiobooks_api.router)
app.include_router(videos_api.router)
app.include_router(images_api.router)
app.include_router(chat_api.router)


# A chat the caller can see but may not do this to (domovoi/chat_access.py):
# 403/409 as {"detail", "code"}, the shape the apps branch on.
async def _chat_access_refused(request, exc):  # noqa: ANN001 — FastAPI's handler signature
    from domovoi import chat_access as _chat_access

    return _chat_access.refusal_response(exc)


from domovoi.chat_access import ChatAccessRefused as _ChatAccessRefused  # noqa: E402

app.add_exception_handler(_ChatAccessRefused, _chat_access_refused)


# A claim-approval refusal: {"detail", "code"} (web/backend/api/claim_requests.py).
async def _claim_refused(request, exc):  # noqa: ANN001 — FastAPI's handler signature
    return claim_requests_api.refusal_response(exc)


app.add_exception_handler(claim_requests_api.ClaimRefused, _claim_refused)


# A phone-backup refusal: {"detail", "code", ...} (web/backend/api/phone_backup.py).
async def _backup_refused(request, exc):  # noqa: ANN001 — FastAPI's handler signature
    return phone_backup_api.refusal_response(exc)


app.add_exception_handler(phone_backup_api.BackupRefused, _backup_refused)
app.include_router(help_api.router)
# Settings → System → Health → Recent problems: this process's and the
# core's last warnings and errors, an admin read.
app.include_router(recent_problems_api.router)
app.include_router(freezes_api.router)
app.include_router(house_copy_api.router)
app.include_router(models_api.router)
app.include_router(news_api.router)
app.include_router(stats_api.router)


@app.get(BUNDLE_ROUTE)
async def bundle() -> dict[str, str | None]:
    """What the box would serve as the dashboard page right now.

    Open, like ``/api/plugins/manifest``: the answer is a digest of a
    page anyone on the LAN can already GET, it names no file and no
    version, and the browser has to be able to ask it before it holds a
    credential or after one has expired — a dashboard that cannot tell it
    is stale is exactly the thing this release exists to stop.

    The page carries the same value in ``window.__DOMOVOI_BUNDLE__``
    (web/backend/static_cache.py). A tab comparing the two is asking one
    question: am I running what is on the box? That is the only kind of
    staleness no cache header can reach — the tab stopped asking for
    the page the moment it finished loading it.

    ``None`` when there is no static tree (a backend-only deployment,
    and the tests that run one): the browser-side check treats a missing
    answer as "no opinion" and stays quiet rather than nagging.
    """
    return {"bundle": current_bundle(_STATIC_DIR)}


# The ``?challenge=`` /api/health forwards: the core's own cap
# (domovoi.server_identity.CHALLENGE_MAX_LEN) and the core's own alphabet —
# URL-safe characters only, no whitespace, so a nonce rides the hop's URL
# verbatim and nothing with a newline in it is ever signed. The Android app
# sends 32 hex characters.
HEALTH_CHALLENGE_MAX_LEN = 128
_HEALTH_CHALLENGE_RE = re.compile(rf"^[A-Za-z0-9._~-]{{1,{HEALTH_CHALLENGE_MAX_LEN}}}\Z")


def health_challenge_ok(challenge: str) -> bool:
    return bool(_HEALTH_CHALLENGE_RE.match(challenge))


@app.get("/api/health", response_model=HealthResponse)
async def health(challenge: str | None = None, request: Request = None) -> HealthResponse:
    """Cheap readiness probe — DB ping + domovoi ping. Returns
    'degraded' (HTTP 200, not 503) when the Domovoi server is down so
    the UI can show a partial-degradation banner instead of refusing
    to render. ``stt`` passes the core's speech-recognition state through
    from the same ping, so a page can say "the kitchen can't hear you"
    without the costly hardware probe.

    ``identity`` passes the core's identity block through from that same
    ping (its Ed25519 public key and fingerprint; see
    ``domovoi/server_identity.py``), and with ``?challenge=<nonce>`` the
    core's signature over that nonce too — what lets the Android app tell
    the server it paired with from anything else answering at the saved
    address after a network change (security round 3, A6-03). Open, like
    the rest of this answer (one sentence of ``settings_problem`` is not:
    see :func:`_of_the_household`): everything in it is public, and the client
    asking has no credential yet by design. Absent when the core did not
    answer (or predates identity)."""
    from sqlalchemy import text

    if challenge is not None and not health_challenge_ok(challenge):
        raise HTTPException(
            status_code=400, detail="challenge is too long or has characters that cannot be signed"
        )

    db_ok = True
    try:
        from web.backend.db import session_scope
        async with session_scope() as s:
            await s.execute(text("SELECT 1"))
    except Exception as e:
        log.warning("health: DB ping failed: %s", e)
        db_ok = False

    # Domovoi ping: best-effort against /v1/health on the
    # configured domovoi URL. Doesn't fail the response.
    core_ok = False
    core_alive: bool | None = None
    stt: str | None = None
    stt_engine: dict[str, Any] | None = None
    speech: dict[str, Any] | None = None
    identity: dict[str, str] | None = None
    import httpx
    domovoi_url = os.environ.get("DOMOVOI_URL", "http://localhost:6370")
    try:
        from urllib.parse import quote
        url = f"{domovoi_url}/v1/health"
        if challenge:
            url += f"?challenge={quote(challenge, safe='')}"
        async with httpx.AsyncClient(timeout=2.0) as client:
            r = await client.get(url)
            core_ok = r.status_code == 200
            if core_ok:
                # The core's speech-recognition state, passed through as-is
                # (ok / fallback / unavailable / stub / not_loaded — see
                # clients.whisper.stt_status). It is a signal, never a cause
                # for "degraded": the core boots without STT on purpose.
                doc = r.json()
                if isinstance(doc, dict) and isinstance(doc.get("stt"), str):
                    stt = doc["stt"]
                # The Mac's speech service, when the core has one: passed
                # through (only the known keys), the same signal-not-cause.
                if isinstance(doc, dict) and isinstance(doc.get("stt_engine"), dict):
                    stt_engine = {k: doc["stt_engine"].get(k) for k in (
                        "active", "host_state", "local_standby", "use_host",
                        "shares_gpu")}
                # The turn watchdog's speech-recognition block (ok / slow /
                # stalled), for the Health page's row; absent from an older
                # core.
                if isinstance(doc, dict) and isinstance(doc.get("speech"), dict):
                    speech = doc["speech"]
                if isinstance(doc, dict):
                    identity = core_identity_block(doc.get("identity"))
    except Exception:
        pass
    if identity is not None and host_kind.is_wsl():
        identity = own_identity_block(identity)
    # Not healthy: is its loop running at all? Any answer on /v1/alive says
    # it is (incident 2026-10-14: running but sick, or frozen, are two
    # different pages for the household).
    if core_ok:
        core_alive = True
    else:
        try:
            async with httpx.AsyncClient(timeout=2.0) as client:
                await client.get(f"{domovoi_url}/v1/alive")
            core_alive = True
        except Exception:
            core_alive = False

    return HealthResponse(
        status="ok" if db_ok and core_ok else "degraded",
        db_reachable=db_ok,
        domovoi_reachable=core_ok,
        stt=stt,
        stt_engine=stt_engine,
        speech=speech,
        identity=identity,
        core_alive=core_alive,
        settings_problem=_settings_problem(
            household=bool(config_env_writer.damaged_copies()) and await _of_the_household(request)),
    )


async def _of_the_household(request: Request | None) -> bool:
    """Whether this caller is paired or signed in: what GET /api/house-check
    asks before it says when a request timed out (the outside gate, then the
    device-tier read). Unsure reads as no, and so does no request at all."""
    if request is None:
        return False
    try:
        if outside_gate.is_outside(request) and await outside_gate.admit_request(request, "GET") != "yes":
            return False
        await admin_auth.require_device_read(request)
    except Exception:  # noqa: BLE001 - refused, throttled or no database
        return False
    return True


def _settings_problem(*, household: bool) -> str | None:
    """Reads the household's switches, then says whether that failed. Asked of
    the file itself, so a switch nothing reads again can't keep the notice up.
    The copy of a damaged file holds secrets, so only ``household`` callers are
    told it is there."""
    for name in ("AI_FEATURES", "INTERNET_ACCESS", "LOOKUP_ALWAYS_ALLOW"):
        if not any(key.upper() == name for key in os.environ):  # the environment decides
            settings_file.value(config_env_writer._ENV_FILE, name)
    # And what runs on a remembered value: the core's word, else this process's.
    from web.backend.domovoi_client import get_cached_snapshot

    snapshot = get_cached_snapshot() or {}
    remembered = (snapshot["settings_problem"] if "settings_problem" in snapshot
                  else remembered_settings.problem(config_env_writer._ENV_FILE))
    copies = config_env_writer.damaged_copies() if household else []
    kept = (f"Domovoi found domovoi/.env damaged and kept it as it was in domovoi/{copies[-1].name}. "
            "Check your settings, then delete that copy.") if copies else None
    return " ".join(line for line in (settings_file.problem(), remembered, kept) if line) or None


async def _knows_browser_id(s: Any, request: Request) -> bool:
    """A household-token holder naming a browser this house has a row for."""
    from sqlalchemy import text

    ident = devices_api.valid_device_id(request.headers.get("x-domovoi-device-id"))
    if ident is None or not request.headers.get(admin_auth.DEVICE_TOKEN_HEADER):
        return False
    if await admin_auth.check_device_request(request) not in ("ok", "admin"):
        return False
    row = await s.execute(text("SELECT 1 FROM devices WHERE device_id = :d"), {"d": ident})
    return row.first() is not None


@app.get("/api/house")
async def which_house(request: Request, response: Response) -> dict[str, Any]:
    """``{house_id, known_browser}``. The id is random and says only "the
    same house as before" (domovoi/house_id.py). Open, and asked by the
    dashboard with no cookie and no header before it sends anything that
    names the person. ``known_browser`` is true only when the request
    carries a device key this house holds a hash of, or a household token it
    takes together with the id of a browser it has a row for (the dashboard
    asks those ways only to tell "our token changed" from "another house");
    a caller learns nothing it did not already hold or could not list."""
    from web.backend.db import session_scope

    response.headers["Cache-Control"] = "no-store"
    try:
        async with session_scope() as s:
            house = await house_id.get_or_create(s)
            known = await chat_access.device_for_key(
                s, chat_access.presented_device_key(request)) is not None
            if not known:
                known = await _knows_browser_id(s, request)
    except Exception:  # noqa: BLE001 — the dashboard asks again
        # The id alone, to a caller that showed nothing: "not known" for one
        # that did would be taken as this house's answer about it.
        showed = request.cookies or request.headers.get(admin_auth.DEVICE_TOKEN_HEADER)
        house, known = (None if showed else house_id.last_known()), False
        if house is None:
            raise HTTPException(status_code=503, detail="the database did not answer") from None
    return {"house_id": house, "known_browser": known}


def core_identity_block(raw: object) -> dict[str, str] | None:
    """The core's ``identity`` as /api/health forwards it: the string fields
    of a dict, verbatim, or None. Nothing is interpreted here — the client
    verifies the signature against the key it pinned."""
    if not isinstance(raw, dict):
        return None
    block = {k: v for k, v in raw.items() if isinstance(k, str) and isinstance(v, str)}
    return block or None


def own_identity_block(block: dict[str, str]) -> dict[str, str] | None:
    """``block`` when it carries this house's key, else this house's own key
    and fingerprint alone, read from the identity file beside the dashboard
    (None without one). On a WSL host the Windows tray checks card zips with
    this key, and whatever holds the core's loopback port while the core is
    down must not get to choose it."""
    own = server_identity.load_existing()
    if own is None:
        return None
    mine = own.public_document()
    if block.get("public_key") == mine["public_key"] and block.get("fingerprint") == mine["fingerprint"]:
        return block
    return mine


# ─── WebSocket ────────────────────────────────────────────────────────────


# How a BROWSER presents the household device token on this socket: it
# cannot set a request header, but it can offer a subprotocol, and that
# travels in the handshake rather than in the URL (a query string would
# land in every access log).
#
# The token is base64url-encoded into that element, and this is the whole
# reason a household token may now be any printable ASCII. RFC 6455
# requires each Sec-WebSocket-Protocol element to be an RFC 9110 *token*:
# no space and none of " ( ) , / : ; < = > ? @ [ \ ] { }. A browser handed
# anything else THROWS inside `new WebSocket(...)` before a byte is sent,
# and uvicorn+websockets answers such a handshake 400 before this app is
# called at all — so the grammar bound every client, not just browsers.
# base64url's alphabet (A-Za-z0-9-_) is a legal token for ANY value, so
# encoding at the transport lifts the restriction off the token itself.
#
# The LEGACY raw form is still read, for one release: a browser holding a
# cached data.js from before this change offers it, and refusing would kill
# its live state stream. (web/static/sw.js bumps SHELL_CACHE in the same
# release so that window is short.) Note the two prefixes do not collide —
# the character after "token" is "-" in one and "." in the other — which is
# also why an OLD server correctly ignores the new element.
WS_DEVICE_TOKEN_SUBPROTOCOL = "domovoi.device-token."
WS_DEVICE_TOKEN_SUBPROTOCOL_B64 = "domovoi.device-token-b64."

_REFUSE = object()


def _decode_b64_token(payload: str) -> str | None:
    """The token inside a ``domovoi.device-token-b64.`` element.

    base64url with the ``=`` padding stripped (what ``btoa`` + replace
    produces in the browser); the padding is put back before decoding.
    Anything that is not valid base64url of valid UTF-8 is ``None`` — a
    malformed offer is not a credential."""
    pad = "=" * (-len(payload) % 4)
    try:
        return base64.urlsafe_b64decode(payload + pad).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return None


def _offered_token_subprotocol(ws: WebSocket) -> tuple[str | None, str | None]:
    """``(token, subprotocol)`` from ``Sec-WebSocket-Protocol``, or
    ``(None, None)``. The subprotocol has to be echoed back on accept —
    exactly the string that was offered, or the browser drops the
    connection — so it is returned even when the token in it turns out to
    be useless.

    EVERY offered element is scanned for the base64url form before any of
    them is read as the legacy raw form, because a browser mid-rollout
    offers both (b64 first) and the raw one may be a truncated or mangled
    spelling of the same token: the header is split on "," and each part
    stripped, so a token containing a comma or edge whitespace does not
    survive the raw form at all. It survives the b64 one intact."""
    raw = ws.headers.get("sec-websocket-protocol") or ""
    offers = [part.strip() for part in raw.split(",")]
    for offered in offers:
        if offered.startswith(WS_DEVICE_TOKEN_SUBPROTOCOL_B64):
            token = _decode_b64_token(offered[len(WS_DEVICE_TOKEN_SUBPROTOCOL_B64):])
            return (token or None), offered
    for offered in offers:
        if offered.startswith(WS_DEVICE_TOKEN_SUBPROTOCOL):
            token = offered[len(WS_DEVICE_TOKEN_SUBPROTOCOL):].strip()
            return (token or None), offered
    return None, None


async def _authorize_state_socket(ws: WebSocket) -> object | None:
    """Decide whether this socket may subscribe, and with which
    subprotocol echoed back. Returns ``_REFUSE`` to turn the handshake
    away.

    What counts, in the order a caller is likely to have it:

    * ``X-Device-Token`` — the Android app and any other header-setting
      client (``check_device_request``);
    * an admin ``Bearer``, or the dashboard's session cookie: this socket
      only renders state, which is the read tier's bar (the cookie is
      ``SameSite=Strict``, so another site's page cannot bring it here);
    * the ``domovoi.device-token-b64.<base64url(token)>`` subprotocol (or
      the legacy ``domovoi.device-token.<token>`` one), for a browser that
      is paired but not signed in — a kiosk display, mostly, which has no
      cookie and for which the subprotocol is the ONLY credential;
    * the pre-setup grace, so a fresh install's dashboard is live before
      anyone has claimed the admin password.

    Anything else is refused before the socket is accepted, which means an
    unauthenticated subscriber is never registered with the broadcaster and
    is pushed nothing at all. A source that has presented too many wrong
    household tokens is refused without its token being looked at —
    ``check_device_credential`` puts this transport behind the same backoff
    as the header and the query, so the subprotocol is not a free oracle.
    """
    token, offered = _offered_token_subprotocol(ws)
    try:
        result = await admin_auth.check_device_request(ws)
        if result in ("ok", "admin"):
            return offered
        # What a browser attaches on its own (the cookie, or nothing before
        # setup) counts only from a page of this dashboard: the cookie
        # reaches every port of this host, and another service's page must
        # not read the household's state with it (the collab socket's rule).
        if result in ("pre-setup", "cookie-only") and collab_api.origin_ok(ws):
            return offered
        if result != "throttled" and token:
            if await admin_auth.check_device_credential(ws, token) in ("ok", "admin"):
                return offered
    except admin_auth.AuthCheckUnavailable:
        pass   # the database did not answer: refused, and the client retries
    return _REFUSE


async def _state_socket_still_admitted(ws: WebSocket) -> bool:
    """Would the credentials this open socket carries still let it in? Read
    only (nothing charged to the wrong-token backoff, no session clock
    moved): a rotated household token, a sign-out or an idled-out session
    ends the subscription instead of leaving it fed until it reconnects.
    The ambient credentials count under the handshake's Origin rule."""
    token, _ = _offered_token_subprotocol(ws)
    ambient = collab_api.origin_ok(ws)
    async with admin_auth.session_scope() as s:
        if not await admin_auth.has_admin_auth(s):
            return ambient
        for candidate in (admin_auth.device_token_from_request(ws), token):
            if candidate and await admin_auth.validate_device_token(s, candidate):
                return True
        bearer = admin_auth.bearer_token(ws)
        if bearer and await admin_auth.validate_token(s, bearer):
            return True
        return ambient and await admin_auth.validate_cookie(s, admin_auth.cookie_token(ws))


@app.websocket("/ws/state")
async def websocket_state(ws: WebSocket) -> None:
    """Client subscribes to channels; server pushes state-change
    events as they're emitted by the poll loop. Subscription frame
    format::

        {"subscribe": ["music", "satellites", "downloads", ...],
         "device_token": "<the household device token>"}

    Empty list / no frame = subscribed to all channels.

    **The handshake needs a household credential** (WEB-9): this stream
    carries who is home, what the calendar says and which devices are on
    the network, so it is not for any socket that can reach the port. See
    :func:`_authorize_state_socket` for what counts; without one the
    handshake is refused (the socket is closed before it is accepted, which
    the server answers as HTTP 403) and nothing is ever pushed to it.

    ``device_token`` in the first frame is accepted and ignored: a browser
    WebSocket cannot set request headers, so the dashboard used to put the
    household token here (FE-2), and an older client that still does is
    unaffected. The credential is settled during the handshake now — a
    browser offers it as the ``domovoi.device-token.<token>``
    subprotocol — because a frame arrives only after the socket has been
    accepted, which is too late to refuse it.
    """
    subprotocol = await _authorize_state_socket(ws)
    if subprotocol is _REFUSE:
        await ws.close(code=1008, reason="household device token or admin session required")
        return
    await ws.accept(subprotocol=subprotocol)
    broadcaster: StateBroadcaster = ws.app.state.broadcaster
    await broadcaster.connect(ws)

    async def _serve() -> None:
        while True:
            # Keep the socket alive + accept subscription updates.
            try:
                msg = await ws.receive_json()
            except (WebSocketDisconnect, ValueError):
                break
            channels = msg.get("subscribe") if isinstance(msg, dict) else None
            if isinstance(channels, list):
                await broadcaster.set_subscriptions(
                    ws, [str(c) for c in channels if isinstance(c, str)]
                )

    try:
        # The credential is read again while the socket lives (the drop-in
        # socket's cadence), not only at the handshake.
        await admin_auth.run_while_admitted(
            ws, None, _serve(), what="state socket",
            still=lambda: _state_socket_still_admitted(ws),
        )
    finally:
        await broadcaster.disconnect(ws)


# ─── Static frontend ──────────────────────────────────────────────────────
# Mounted last so /api and /ws routes win when paths overlap. The
# directory may be empty during early development; FastAPI handles
# that fine and just returns 404 for any path under /.
#
# RevalidatingStaticFiles, not StaticFiles: this mount is how EVERY
# front-end change reaches a browser, and plain StaticFiles sends no
# Cache-Control at all, so a browser that opened the dashboard before
# keeps serving the old bundle out of its own HTTP cache for days
# after a deploy. See web/backend/static_cache.py for what that costs
# and what it buys.

if _STATIC_DIR.exists():
    app.mount(
        "/",
        RevalidatingStaticFiles(directory=str(_STATIC_DIR), html=True),
        name="static",
    )
else:
    log.warning("static dir %s does not exist; frontend not served", _STATIC_DIR)


def main() -> None:
    import uvicorn

    # Before any thread starts: the unit's CAP_NET_BIND_SERVICE (for the
    # short address on port 80) stays with this process and out of every
    # program it runs (web/backend/short_address.py).
    short_address.keep_bind_capability_from_children()
    # As the core does: helper programs start and log lines are written off
    # the event loop, so a stalled disk doesn't take the dashboard with it
    # (the page that says what is wrong).
    offloop_spawn.install()
    log_offload.request()
    uvicorn.run(
        "web.backend.main:app",
        host=_HOST,
        port=_PORT,
        log_level=os.environ.get("LOG_LEVEL", "info").lower(),
        # Multi-worker is OK here (no GPU pinning); start at 1 and
        # bump only if the dashboard's request count justifies it.
        workers=1,
        # CORE-7: the same connection ceiling the core runs with.
        limit_concurrency=settings.max_concurrent_connections,
        # Off on a WSL host, where loopback is every program on the Windows
        # PC (domovoi/web_hop.py). Nothing relays to the dashboard there.
        proxy_headers=web_hop.proxy_headers_enabled(),
    )


if __name__ == "__main__":
    main()
