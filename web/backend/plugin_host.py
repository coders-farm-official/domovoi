"""Plugin hosting for the web dashboard process (design §5).

The web process discovers plugins WITHOUT importing any core plugin
machinery: it reads the ``plugins`` registry table (the ``manifest``
JSONB column is the whole contract) and, for each enabled row whose
manifest declares a ``web`` entry point, imports
``domovoi_plugin_<slug>.web`` and mounts its router. Three surfaces
live here:

* **Import guard** (§5.1) — a ``sys.meta_path`` finder installed at web
  boot that refuses to load any not-yet-imported ``domovoi.*`` module
  other than ``domovoi.webkit`` (and its submodules). The web backend's
  own small set of core imports is preloaded first, so the guard turns
  "plugin web code cannot drag core runtime into this process" into a
  runtime invariant rather than a lint suggestion.
* **Router + static hosting** — plugin routers mount at
  ``/api/plugins/<slug>`` behind a per-slug gate dependency that 404s
  while the slug is disabled (the gate is the unmount: this process
  tears nothing down on disable and never re-runs ``register_web``, so
  the routes mounted once keep a live context — the core, whose disable
  DOES tear its SDK down, replaces a slug's routes on every enable
  instead) and that applies the same default-deny auth rule as the
  core's ``domovoi.plugin_http`` (``webkit.enforce_route_tier``): every
  non-GET route requires an admin session unless its function is
  decorated ``@domovoi.webkit.device_endpoint`` (household token or admin
  Bearer) or ``@domovoi.webkit.open_endpoint`` (no credential). Static
  assets serve from ``<install_dir>/web/static`` via a single
  parameterized route with a containment check.
* **Frontend manifest** (§5.2) — ``GET /api/plugins/manifest`` payload:
  scripts, pages, player sources, realtime channels, and the published
  core nav orders, all derived from registry JSONB.

Realtime wiring (§5.3) extends ``NOTIFY_CHANNEL_TO_REALTIME`` and the
poll loop's snapshot helpers from manifest ``[[realtime]]`` entries;
snapshot callables resolve against the plugin web module's module-level
``SNAPSHOTS`` dict and run with a plugin-schema-scoped session.

Hot pickup: the ListenTask subscribes this module's :func:`resync` to
the ``plugins_changed`` NOTIFY channel. New plugins mount live;
*upgraded* plugin web code cannot be re-imported into a running
process (same corollary as design §3.4). The host remembers the version
it mounted (:meth:`PluginHost.stale_mounts`), and ``GET
/api/config/version`` lists a plugin whose registry row has moved past it
next to the core's own staged upgrades, so Settings → About & updates and the
Plugins page offer the restart that loads it.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import urlsplit

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from sqlalchemy import text

from domovoi.plugins_runtime.accent import manifest_accent
from domovoi.plugins_runtime.manifest import (
    NAV_GROUPS,
    nav_icon_problem,
    top_level_module_errors,
)
from domovoi.plugins_runtime import tree_hash
from web.backend.db import session_scope
from web.backend.static_cache import STATIC_CACHE_CONTROL

log = logging.getLogger(__name__)

# ─── Published core nav orders (§5.2 — versioned API surface) ─────────────
# Plugins slot anywhere; equal values sort core-first then slug.
CORE_NAV: dict[str, int] = {
    # Home, the default page. First in order; on a desktop its row is the
    # sidebar's brand row, on a phone the first tab of the phone bar.
    "home": 1,
    "chat": 8,
    "music": 10,
    "podcasts": 12,
    "audiobooks": 14,
    "videos": 15,
    # Photos and Faces (1.5.0, media understanding), in the Media group.
    "photos": 17,
    "faces": 19,
    "news": 18,
    "people": 20,
    # No sidebar row since 2026-10-11 (a Settings tab; #settings/rooms opens it),
    # like settings below: the published order stays, so a plugin that
    # slotted itself against it sorts as before.
    "satellites": 30,
    "calendar": 40,
    # The household's lists (V048), in Tools beside Calendar.
    "lists": 42,
    # Routines (1.6.0), in Tools after Lists.
    "routines": 43,
    # Recipes (1.6.0), in Tools after Lists (and Routines).
    "recipes": 44,
    "files": 45,
    "plugins": 95,
    "settings": 100,
}

# Every route the shell resolves itself (CORE_NAV plus the un-navigated
# manual and containers pages) — window.DomovoiCore.pages in
# web/static/index.html. The
# core refuses a plugin page on one of these at install / enable / boot
# (plugins_runtime.contracts check 7, F-026); this host drops such a page
# from the frontend manifest too, so a row written before that check
# existed never puts a nav item on screen that opens the wrong page.
CORE_ROUTES: frozenset[str] = frozenset(CORE_NAV) | {"manual", "containers"}


def web_route_collision_message(route: str, page: str | None) -> str:
    """Same words as the core's contract failure (kept in step by
    test_plugin_web_routes.py) so the Plugins page reads the same
    whichever side caught it."""
    return (
        f"web page {page!r} uses route {route!r}, which is the dashboard's "
        f"core {route} page (#{route}) — the shell resolves core routes "
        f"first, so the page would never render; pick another route "
        f"(core routes: {', '.join(sorted(CORE_ROUTES))})"
    )


# ─── Import guard (§5.1) ───────────────────────────────────────────────────

# Core modules the web backend itself legitimately uses. They are
# preloaded by install_import_guard() so later lazy imports resolve from
# sys.modules (the meta_path is never consulted for cached modules).
_WEB_BACKEND_CORE_IMPORTS = (
    "domovoi.webkit",
    "domovoi.config",
    "domovoi.net_safety",
    # The internet answer (INTERNET_ACCESS): net_safety consults it lazily
    # on every check, the config proxy reports it, and the egress module
    # reads .env through config_env_writer.
    "domovoi.egress",
    "domovoi.config_env_writer",
    "domovoi.db.session",
    "domovoi.db.repositories",
    "domovoi.admin_auth",
    # Guest bans and the guests-seen record (V023), checked and listed by
    # the room-queue router; imported at its top, listed here as well.
    "domovoi.guest_bans",
    "domovoi.handlers.shared.library_match",
    # Lazily imported INSIDE request handlers (audiobooks reindex, music
    # upload's post-write index, podcast poll, satellites tz). Anything
    # imported after the guard is installed must be preloaded here or the
    # request 500s (web F-001) — or, when the call site catches its own
    # failure, quietly does nothing (F-A017).
    "domovoi.workers.audiobook_indexer",
    "domovoi.workers.library_indexer",
    "domovoi.workers.podcast_feed_poller",
    "domovoi.host_time",
    # Wake-word tuning (the household's own copy of the published word):
    # the wake-words router imports it lazily inside request handlers.
    "domovoi.wake_tuning",
    # Files compress/extract (1.6.0): files_archive imports the WinZip AES
    # reader/writer lazily, inside the compress and extract handlers.
    "domovoi.zip_aes",
    # Satellite-media prepare (SAT-1) bakes this server's Ed25519 fingerprint
    # into the image, so the WEB process signs and therefore needs the
    # identity module, the crypto backend it signs through, and the
    # pure-Python encoding checks that backend runs before ``cryptography``.
    # ``_ed25519`` used to be imported lazily INSIDE server_identity's
    # functions, so the refusal surfaced only when someone actually pressed
    # Prepare, as a failed job rather than a boot error; both are preloaded
    # here so a later lazy import can't bring that back.
    "domovoi.server_identity",
    "domovoi.crypto_backend",
    "domovoi._ed25519",
    # The container guard's expected set: the plugins list
    # (web/backend/api/plugins.py) reads each manifest's declared
    # containers through it, lazily, on every GET /api/plugins.
    "domovoi.container_guard.expected",
    # Capabilities, Files and the satellite surfaces ask what kind of host
    # this is (WSL sees no removable drives).
    "domovoi.host_kind",
    # Memory use (1.6.0): the import route rings its cache-trim doorbell,
    # and the SDK's model requests ask it for their keep-alive, lazily.
    "domovoi.smart_memory",
    # The music room-cast path resolves MPD_HTTP_BASE=auto lazily
    # (``from domovoi import lan_address`` inside the handler). It only
    # worked because satellite_adoption happened to import it first.
    "domovoi.lan_address",
    # The tag reader and the MPD client that replaced mutagen and
    # python-mpd2 (2026-10-15, GPL/LGPL clean-up) are core modules, not
    # third-party packages, so the guard sees them: music.py imports them
    # inside handlers (embedded cover art, every room's now-playing read).
    "domovoi.media_tags",
    "domovoi.clients.mpd_protocol",
    # Library tools (V058): the duplicates rules, the trash, the cover-art
    # writer (Undo), and what the indexer reads lazily when a restored copy
    # is indexed again.
    "domovoi.library_duplicates",
    "domovoi.library_trash",
    "domovoi.cover_art_writer",
    "domovoi.library_file_ids",
    "domovoi.library_playlists_import",
    # The cover version (V059): cover URLs, the Undo bump.
    "domovoi.library_cover_version",
    "domovoi.clients.musicbrainz",
    # The Version card's "restart the core" when the core doesn't answer
    # (web/backend/core_restart.py): the restart grant probe, and the update
    # unit's state it reads through git_version, for the sudo route.
    "domovoi.self_restart",
    "domovoi.git_version",
    # ...and, once it has ended a frozen core, the note the Version card
    # shows (core-watchdog-last.json), written the core's own way.
    "domovoi.loop_watchdog",
    # The household's AI switch: Capabilities, Chat and the Models page
    # read it, and every plugin http() client carries its request hook.
    "domovoi.ai_features",
    # The core's model queue: every model request here asks it for a slot
    # (web/backend/model_slot_client.py; clients.ollama imports it too).
    "domovoi.model_slots",
    # Domovoi's help desk (part 9): /api/help and Chat's help turns read
    # the help index, the facts, the troubleshooting summaries and the
    # report through these; error_codes is imported lazily by the index.
    "domovoi.lookup",
    "domovoi.help_desk.index",
    "domovoi.help_desk.error_codes",
    "domovoi.help_desk.source",
    "domovoi.help_desk.redact",
    "domovoi.help_desk.troubleshoot",
    "domovoi.help_desk.facts",
    "domovoi.help_desk.answer",
    "domovoi.help_desk.diagnostics",
    "domovoi.help_desk.delivery",
    # The Documents editor's formatted documents (web/backend/api/
    # documents.py): the allowlist, the file wrapper, the readers' text,
    # and the Word conversion, which documents.py imports lazily.
    "domovoi.richdoc",
    "domovoi.richdoc.word",
    "domovoi.richdoc.runner",
    # Typed chat plans each message on the core's fast paths in this
    # process (router.plan_route). Music's bare-group pattern
    # (handlers/music_rooms.GroupPlacePattern) reads the named groups
    # lazily on EVERY message that reaches its band, and the room paths'
    # place reader (handlers/shared/rooms.py) does too, so without this
    # every chat message no earlier fast path took was a raw 500
    # ("In the office, tell Alex dinner is ready", "hello there"). The web
    # holds no groups (an empty list): such a message plans as no fast
    # path, and the core, which has them, is asked ("maybe").
    "domovoi.music_groups",
    # ...and the Documents read claim on that same planning ("read me the
    # lease"): voice_docs.reading matches a document's name through the
    # print lookup's word splitter, lazily. Refused, the claim logged an
    # error on every such message and planned it as no fast path.
    "domovoi.printing.lookup",
    # "Prepare a room's SD card" runs the satellite media fetchers in this
    # process, and they import these lazily: the Pi wheel hashes
    # (fetchers.pi_wheel_hashes), the package-name rule, and the kit note
    # an internet-off refresh adds. Loaded here, before the guard, as every
    # core module this process uses is (SAT-11: the fetch failed 3 s in
    # with "'domovoi.kit_builder' is not importable"). The guard still
    # refuses every module NOT listed to a plugin's web module.
    # test_web_guard_satellite_media.py tries every lazy import there.
    "domovoi.kit_builder.wheels",
    "domovoi.satellite_linux",
    "domovoi.kit_rooms",
    # Files and a file received from a friend house (1.6.0, FRIEND-SHARES
    # P3): Files keeps the received mark right on every write, and the
    # thumbnails, the editor and printing read it. Only these two pure
    # modules: nothing that loads the house's keys or the share wire
    # (shares, share_files) is preloaded; "Make my own copy" goes to the core.
    "domovoi.friend_houses.received_files",
    "domovoi.friend_houses.file_flags",
)


class _WebProcessImportGuard:
    """Meta-path finder that refuses NEW ``domovoi.*`` imports in the web
    process, ``domovoi.webkit`` (and submodules) excepted. Modules already
    in ``sys.modules`` are unaffected — Python resolves those before
    consulting finders — which is exactly the property we want: the web
    backend's own preloaded imports keep working, while a plugin web
    module spelling ``importlib.import_module("domovoi.streaming")`` (or
    any other core-runtime module) fails at runtime, however the import
    is spelled."""

    def find_spec(self, fullname: str, path=None, target=None):
        if fullname == "domovoi" or not fullname.startswith("domovoi."):
            return None
        if fullname == "domovoi.webkit" or fullname.startswith("domovoi.webkit."):
            return None
        raise ImportError(
            f"{fullname!r} is not importable in the web dashboard process — "
            "plugin web modules may import only domovoi.webkit (design §5.1)"
        )


_GUARD: _WebProcessImportGuard | None = None


def install_import_guard() -> None:
    """Preload the web backend's own core imports, then install the
    guard. Idempotent."""
    global _GUARD
    for mod in _WEB_BACKEND_CORE_IMPORTS:
        try:
            importlib.import_module(mod)
        except Exception as e:  # pragma: no cover - defensive
            log.warning("import-guard preload of %s failed: %s", mod, e)
    if _GUARD is None:
        _GUARD = _WebProcessImportGuard()
        sys.meta_path.insert(0, _GUARD)
        log.info("web-process import guard installed (domovoi.* → webkit only)")


def remove_import_guard() -> None:
    """Test hook — uninstall the guard."""
    global _GUARD
    if _GUARD is not None:
        try:
            sys.meta_path.remove(_GUARD)
        except ValueError:
            pass
        _GUARD = None


# ─── Registry access (raw SQL — the web process never imports
#     domovoi.plugins_runtime) ─────────────────────────────────────────────


async def fetch_plugin_rows() -> list[dict[str, Any]]:
    """Every ``plugins`` row, manifest JSONB parsed. Missing table (fresh
    DB mid-migration) degrades to an empty list."""
    try:
        async with session_scope() as s:
            rows = (
                await s.execute(
                    text(
                        "SELECT slug, name, version, publisher, license, "
                        "enabled, bundled, install_source, source_ref, "
                        "install_dir, manifest, status, last_error, "
                        "installed_at, updated_at "
                        "FROM plugins ORDER BY slug"
                    )
                )
            ).all()
    except Exception as e:
        log.warning("plugins registry read failed: %s", e)
        return []
    out: list[dict[str, Any]] = []
    for r in rows:
        manifest = r.manifest
        if isinstance(manifest, str):
            try:
                manifest = json.loads(manifest)
            except Exception:
                manifest = {}
        out.append(
            {
                "slug": r.slug,
                "name": r.name,
                "version": r.version,
                "publisher": r.publisher,
                "license": r.license,
                "enabled": bool(r.enabled),
                "bundled": bool(r.bundled),
                "install_source": r.install_source,
                "source_ref": r.source_ref,
                "install_dir": r.install_dir,
                "manifest": manifest or {},
                "status": r.status,
                "last_error": r.last_error,
                "installed_at": r.installed_at.isoformat() if r.installed_at else None,
                "updated_at": r.updated_at.isoformat() if r.updated_at else None,
            }
        )
    return out


def _on_disk_version(install_dir: Path) -> str | None:
    """``[plugin].version`` of the manifest next to the code being imported,
    or None when it can't be read. The row can lag the files it describes
    (a bundled plugin after a pull, before the core refreshes its row), and
    what this process runs is the code on disk."""
    import tomllib

    try:
        with open(install_dir / "domovoi-plugin.toml", "rb") as f:
            version = (tomllib.load(f).get("plugin") or {}).get("version")
    except (OSError, ValueError):
        return None
    return version if isinstance(version, str) and version else None


# ─── The host state ────────────────────────────────────────────────────────


def _home_cards_out(raw: object) -> list[dict]:
    """The plugin's ``[[web.home_cards]]`` as the browser gets them; a
    malformed row (written by a newer core) is skipped, never an error."""
    out: list[dict] = []
    for c in raw if isinstance(raw, list) else []:
        if not isinstance(c, dict) or not isinstance(c.get("id"), str):
            continue
        if not isinstance(c.get("component"), str) or not isinstance(c.get("title"), str):
            continue
        order = c.get("order", 50)
        out.append({
            "id": c["id"], "title": c["title"], "component": c["component"],
            "default_on": c.get("default_on", True) is not False,
            "order": order if isinstance(order, int) and not isinstance(order, bool) else 50,
        })
    return out


class WebPluginContext:
    """Handed to a plugin's ``register_web(ctx)`` (design §5.1)."""

    def __init__(self, slug: str) -> None:
        from domovoi import webkit

        self.slug = slug
        self.log = logging.getLogger(f"webplugin.{slug}")
        self.core = webkit.CoreClient(slug)
        self.routers: list[APIRouter] = []

        schema = f"plugin_{slug}"

        class _ScopedSession:
            """Async context manager yielding a session whose
            ``search_path`` starts in the plugin's own schema."""

            def __init__(self) -> None:
                self._scope = webkit.session_scope()

            async def __aenter__(self):
                s = await self._scope.__aenter__()
                await s.execute(text(f'SET search_path TO "{schema}", public'))
                return s

            async def __aexit__(self, *exc):
                return await self._scope.__aexit__(*exc)

        self.db_session_scope = _ScopedSession

    def http(self, **kwargs):
        """UA-preset httpx.AsyncClient factory (mirror of ``sdk.http``),
        with the internet-answer hook (``egress.async_request_hook``)
        first in ``event_hooks["request"]``: under INTERNET_ACCESS=never a
        request to a host that is not on this network raises
        ``egress.InternetTurnedOff`` before anything is sent; and while the
        household's AI features are off, a request that runs a model on
        this box's Ollama raises ``ai_features.AITurnedOff``
        (``domovoi/ai_features.py``)."""
        from domovoi import ai_features, egress

        headers = kwargs.pop("headers", {}) or {}
        headers.setdefault(
            "User-Agent",
            "domovoi (+github.com/coders-farm-official/domovoi)",
        )
        return egress.async_client(
            client_class=ai_features.client_class(), headers=headers, **ai_features.with_request_hook(kwargs)
        )

    def add_router(self, router: APIRouter) -> None:
        self.routers.append(router)


class PluginHost:
    """Singleton owning mounted plugin web modules + the cached
    frontend manifest."""

    def __init__(self) -> None:
        self.app: FastAPI | None = None
        self.rows: dict[str, dict[str, Any]] = {}       # slug → registry row
        self.mounted: set[str] = set()                   # router already included
        # slug → the version of the web module this process imported. A
        # row that moves past it needs a restart to reach this process.
        self.mounted_versions: dict[str, str] = {}
        # Mounted slugs whose registry row went away (uninstalled) since,
        # and those installed again after that: this process still runs the
        # web module it imported first, whatever the new copy holds, so
        # they wait for a restart at any version (stale_mounts).
        self._gone: set[str] = set()
        self.reinstalled: set[str] = set()
        self.load_errors: dict[str, str] = {}            # slug → error string
        self.snapshots: dict[str, Callable[[], Awaitable[Any]]] = {}
        self._manifest_cache: dict[str, Any] | None = None
        self._resync_lock = asyncio.Lock()
        # What the last resync read, for telling a change from a re-read
        # (None until the first one).
        self._seen: list[tuple] | None = None
        # web/realtime callbacks installed by main.py at startup:
        self.on_channels_changed: Callable[[], Awaitable[None]] | None = None
        self.broadcast: Callable[[str, dict], Awaitable[None]] | None = None

    # ── helpers ──────────────────────────────────────────────────────
    def row(self, slug: str) -> dict[str, Any] | None:
        return self.rows.get(slug)

    def enabled(self, slug: str) -> bool:
        r = self.rows.get(slug)
        return bool(r and r["enabled"])

    def static_root(self, slug: str) -> Path | None:
        r = self.rows.get(slug)
        if not r:
            return None
        return Path(r["install_dir"]) / "web" / "static"

    def effective_status(self, slug: str) -> str | None:
        """The plugin's status as the household should read it: the
        registry's (the core writes it; ``load_error`` when the CORE
        refused the load), except that a plugin THIS process refused to
        mount (its web module failed to import, or a load check refused
        its routes: ``load_errors``) reads ``load_error`` too, even while
        the core loaded its half fine. Its web routes all 404 then, so
        "ok" would be wrong; the reason is ``web_load_error``. Other
        statuses (``uninstalled``, an existing ``load_error``) stand."""
        r = self.rows.get(slug)
        if r is None:
            return None
        status = r["status"]
        if status in ("ok", "degraded") and self.load_errors.get(slug):
            return "load_error"
        return status

    def page_route_errors(self, slug: str) -> list[str]:
        """One message per declared page whose route the shell owns
        (F-026). Such pages are left out of the frontend manifest and the
        messages ride on it and on /api/plugins for the Plugins page."""
        r = self.rows.get(slug)
        if not r:
            return []
        web = (r.get("manifest") or {}).get("web") or {}
        return [
            web_route_collision_message(pg.get("route"), pg.get("page"))
            for pg in (web.get("pages") or [])
            if isinstance(pg, dict) and pg.get("route") in CORE_ROUTES
        ]

    # ── mounting ─────────────────────────────────────────────────────
    def _slug_gate(self, slug: str):
        """The per-router dependency every plugin web route runs behind.
        Mirrors ``domovoi.plugin_http._make_gate``: 404 while the plugin
        is disabled, then the tier rule both processes share
        (``webkit.enforce_route_tier``) — GET/HEAD/OPTIONS pass; any other
        method requires an admin session (``webkit.admin_required`` —
        Bearer-only for mutations, 401 with no credential, 403
        cookie-only), unless the route function carries
        ``@webkit.device_endpoint`` (the household token or an admin
        Bearer, exactly ``admin_auth.require_device``) or
        ``@webkit.open_endpoint`` (no credential)."""
        from domovoi.webkit import enforce_route_tier

        async def gate(request: Request) -> None:
            if not self.enabled(slug):
                raise HTTPException(
                    status_code=404, detail=f"plugin {slug!r} is not enabled"
                )
            await enforce_route_tier(request, slug)
            self._refuse_if_ai_off(slug, request)

        return gate

    def _refuse_if_ai_off(self, slug: str, request: Request) -> None:
        """While the household's AI switch is off, a non-GET request to a
        route the plugin's manifest says makes something with a model
        (``[ai] routes``, or the routes core knows for a capability it
        provides: ``ai_features.KNOWN_AI_CAPABILITIES``) is refused with
        the spoken line ("AI is off on this house, so I can't make
        pictures. …") and ``X-Domovoi-Refusal: ai-off``."""
        from domovoi import ai_features

        row = self.rows.get(slug) or {}
        try:
            decl = ai_features.plugin_ai_from_manifest(row.get("manifest") or {})
        except ValueError:
            decl = None  # the core refuses such a manifest at install
        route = request.scope.get("route")
        path = ai_features.route_path_under(
            getattr(route, "path", None), request.url.path, f"/api/plugins/{slug}"
        )
        refusal = ai_features.plugin_route_refusal(decl, request.method, path)
        if refusal is not None:
            raise refusal

    def _mount_one(self, row: dict[str, Any]) -> None:
        """Import + register one plugin's web module. Exception-isolated:
        a broken plugin surfaces as a load error chip, never a web-process
        crash."""
        slug = row["slug"]
        manifest = row["manifest"]
        entry_web = (manifest.get("entry_points") or {}).get("web")
        if not entry_web:
            return  # core-only plugin — nothing to mount
        if slug in self.mounted:
            return  # router gate handles enable/disable; re-import is unsafe
        install_dir = row["install_dir"]
        try:
            # The core refuses to load such a folder too (PLG-5); this
            # process checks for itself, by the row's install_source,
            # before the folder goes first on its own sys.path: no
            # top-level module file (not for a dev registration, the
            # developer's working copy); and a zip or GitHub install must
            # be installed/<slug> itself, hold the files the confirm
            # recorded (looked up by the row's version, the record taken
            # from beside installed/), and loses its __pycache__ folders
            # before the import. That holds for every installed source,
            # any git host included; only bundled and dev are not checked
            # (Security D10). Only the core records a missing hash; this
            # process reads.
            source = row.get("install_source")
            if source != "dev":
                shadowing = top_level_module_errors(Path(install_dir))
                if shadowing:
                    raise RuntimeError("; ".join(shadowing))
            if source not in ("bundled", "dev"):
                problem = tree_hash.check_install(
                    slug, str(row.get("version") or ""), Path(install_dir),
                    installed=tree_hash.installed_root(), record_missing=False,
                )
                if problem:
                    raise RuntimeError(problem)
            if install_dir not in sys.path:
                sys.path.insert(0, install_dir)
            module = importlib.import_module(entry_web)
            register_web = getattr(module, "register_web", None)
            if register_web is None:
                raise RuntimeError(f"{entry_web} does not expose register_web(ctx)")
            ctx = WebPluginContext(slug)
            register_web(ctx)
            assert self.app is not None
            from domovoi.webkit import (
                WEBSOCKET_UNSUPPORTED,
                by_url_conflicts,
                plugin_opts_into_by_url,
                set_plugin_by_url_rule,
                tier_conflicts,
                ungated_routes,
                unlisted_tier_routes,
                websocket_routes,
            )

            # A route that says both "any paired device" and "no credential"
            # is refused whole rather than resolved by a precedence rule —
            # the core's contract check refuses the same plugin at load.
            conflicts = tier_conflicts(ctx.routers)
            if conflicts:
                raise RuntimeError(
                    "route(s) carry both @open_endpoint and @device_endpoint: "
                    + "; ".join(conflicts)
                )
            # SDK 1.27's by-URL marker only means something on a device-tier
            # GET; anywhere else it is refused like a tier conflict.
            misplaced = by_url_conflicts(ctx.routers)
            if misplaced:
                raise RuntimeError(
                    "@device_endpoint(by_url=True) on a route that is not a "
                    "device-tier GET: " + "; ".join(misplaced)
                )
            # The dashboard process serves no plugin websocket: this gate
            # is HTTP-only (its dependency takes a Request). A plugin page
            # opens the CORE's socket instead, a @device_endpoint route on
            # the core router, where the gate has a websocket form.
            sockets = websocket_routes(ctx.routers)
            if sockets:
                raise RuntimeError(
                    f"{WEBSOCKET_UNSUPPORTED}: " + "; ".join(sockets)
                )
            # A route FastAPI would mount WITHOUT this gate (a plain
            # Starlette Route or Mount) would answer with no tier and no
            # disabled-404 at all.
            ungated = ungated_routes(ctx.routers)
            if ungated:
                raise RuntimeError(
                    "route(s) the plugin gate cannot cover — register them "
                    "with the router's own decorators or add_api_route: "
                    + "; ".join(ungated)
                )
            # And a route off the admin tier that the install preview's
            # source walk does not list (a marker set by hand, or applied
            # by a call) never serves: the trust screen never showed it.
            package_dir = Path(install_dir) / entry_web.split(".", 1)[0]
            unlisted = unlisted_tier_routes(ctx.routers, package_dir)
            if unlisted:
                raise RuntimeError(
                    "route(s) off the admin tier that the install preview "
                    "does not list — put @device_endpoint / @open_endpoint "
                    "directly on the route function: " + "; ".join(unlisted)
                )
            # The per-plugin by-URL rule (SDK 1.27): decided from the whole
            # package's walk, so this mount and the core's agree.
            set_plugin_by_url_rule(slug, plugin_opts_into_by_url(ctx.routers, package_dir))
            from fastapi import Depends

            for router in ctx.routers:
                self.app.include_router(
                    router,
                    prefix=f"/api/plugins/{slug}",
                    dependencies=[Depends(self._slug_gate(slug))],
                    tags=[f"plugin:{slug}"],
                )
            # The frontend StaticFiles mount at "/" is a catch-all that
            # was registered at import time — routes appended after it
            # would never match. Keep it LAST.
            self._sink_static_mount()
            # Snapshot helpers for [[realtime]] wiring (§5.3).
            from web.backend.realtime import CORE_REALTIME_CHANNELS

            snapshots = getattr(module, "SNAPSHOTS", {}) or {}
            for decl in manifest.get("realtime") or []:
                name = decl.get("snapshot")
                channel = decl.get("realtime_channel")
                if not name or not channel or channel in self.snapshots:
                    continue
                # Refuse a realtime_channel that collides with a CORE channel:
                # the snapshot-helper map is a shared namespace, so accepting
                # it would let this plugin overwrite (and, on disable, pop) a
                # core snapshot helper. NOTIFY channels are already namespaced
                # (plugin_<slug>_) elsewhere; this closes the realtime side.
                if channel in CORE_REALTIME_CHANNELS:
                    log.warning(
                        "plugin %s: realtime_channel %r collides with a core "
                        "channel — refusing (a plugin may not displace a core "
                        "snapshot helper)",
                        slug, channel,
                    )
                    continue
                fn = snapshots.get(name)
                if fn is None:
                    log.warning(
                        "plugin %s: [[realtime]] snapshot %r not in SNAPSHOTS",
                        slug, name,
                    )
                    continue
                self.snapshots[channel] = self._snapshot_wrapper(slug, fn)
            self.mounted.add(slug)
            self.mounted_versions[slug] = (
                _on_disk_version(Path(install_dir)) or row["version"]
            )
            self.load_errors.pop(slug, None)
            log.info("mounted plugin web module %s (%d router(s))",
                     slug, len(ctx.routers))
        except Exception as e:
            self.load_errors[slug] = f"{type(e).__name__}: {e}"
            log.exception("plugin %s web module failed to load", slug)

    def stale_mounts(self) -> list[dict[str, Any]]:
        """Plugins whose web module this process imported at one version
        while the registry now says another (an upgrade, a dev re-register,
        a core that refreshed a bundled row). Python won't re-import it, so
        each needs a restart of the Domovoi services to reach this process.
        Same entry shape as the core's ``plugins_pending_restart``."""
        out: list[dict[str, Any]] = []
        for slug in sorted(self.mounted_versions):
            r = self.rows.get(slug)
            if not r or r["status"] == "uninstalled":
                continue
            running = self.mounted_versions[slug]
            if r["version"] != running or slug in self.reinstalled:
                out.append(
                    {"slug": slug, "from_version": running,
                     "to_version": r["version"], "where": ["web"]}
                )
        return out

    def _sink_static_mount(self) -> None:
        """Move the catch-all ``/`` StaticFiles mount (name="static") to
        the end of the route table so dynamically-mounted plugin routes
        stay reachable."""
        assert self.app is not None
        routes = self.app.router.routes
        from starlette.routing import Mount

        static_mounts = [
            r for r in routes
            if isinstance(r, Mount) and getattr(r, "path", None) == ""
            or (isinstance(r, Mount) and getattr(r, "name", None) == "static")
        ]
        for r in static_mounts:
            routes.remove(r)
            routes.append(r)

    @staticmethod
    def _snapshot_wrapper(slug: str, fn) -> Callable[[], Awaitable[Any]]:
        schema = f"plugin_{slug}"

        async def helper() -> Any:
            async with session_scope() as s:
                await s.execute(text(f'SET search_path TO "{schema}", public'))
                return await fn(s)

        return helper

    # ── the resync cycle ─────────────────────────────────────────────
    async def resync(self, app: FastAPI | None = None) -> None:
        """(Re)read the registry, mount anything new, refresh realtime
        wiring, invalidate caches. Called at boot, on every
        ``plugins_changed`` NOTIFY, once on every (re)connect of the
        LISTEN task (what changed while nothing listened), and after every
        plugin lifecycle action this process proxies to the core
        (web/backend/api/plugins.py), so the list the Plugins page reads
        next is the registry's (F-054).

        Only a resync that read something new pushes ``plugins.changed``
        to the open dashboards: that push is the "plugins changed — reload"
        toast, and a re-read that found the same rows is no news."""
        async with self._resync_lock:
            if app is not None:
                self.app = app
            rows = await fetch_plugin_rows()
            self.rows = {r["slug"]: r for r in rows}
            self._manifest_cache = None
            for slug in self.mounted_versions:
                r = self.rows.get(slug)
                if not r or r["status"] == "uninstalled":
                    self._gone.add(slug)
                elif slug in self._gone:
                    self._gone.discard(slug)
                    self.reinstalled.add(slug)
            seen = [
                (r["slug"], r.get("version"), r.get("enabled"), r.get("status"),
                 r.get("last_error"), r.get("updated_at"))
                for r in rows
            ]
            changed = seen != self._seen
            self._seen = seen

            if self.app is not None:
                for r in rows:
                    if r["enabled"] and r["status"] in ("ok", "degraded"):
                        self._mount_one(r)
                # OpenAPI cache invalidation (§5.4) — the live doc must
                # reflect newly-mounted routers.
                self.app.openapi_schema = None

            # Realtime channel map (§5.3): NOTIFY channel → realtime
            # channel from every enabled manifest, snapshot helpers into
            # the poll loop.
            from web.backend import realtime as rt

            plugin_map: dict[str, str] = {}
            for r in rows:
                if not r["enabled"]:
                    continue
                for decl in r["manifest"].get("realtime") or []:
                    nc, rc = decl.get("notify_channel"), decl.get("realtime_channel")
                    if nc and rc and nc.startswith(f"plugin_{r['slug']}_"):
                        plugin_map[nc] = rc
            rt.set_plugin_notify_channels(plugin_map)
            for channel, helper in self.snapshots.items():
                # Defense in depth: never let a plugin helper key touch a core
                # channel's slot (the pop below would otherwise delete a core
                # helper). _mount_one already refuses these, so this only fires
                # if a colliding channel ever slipped into self.snapshots.
                if channel in rt.CORE_REALTIME_CHANNELS:
                    continue
                # Only expose helpers whose plugin is currently enabled.
                slug_enabled = any(
                    r["enabled"] and channel in {
                        d.get("realtime_channel")
                        for d in (r["manifest"].get("realtime") or [])
                    }
                    for r in rows
                )
                if slug_enabled:
                    rt.StatePollLoop._CHANNEL_HELPERS[channel] = helper
                else:
                    rt.StatePollLoop._CHANNEL_HELPERS.pop(channel, None)

            if self.on_channels_changed is not None:
                try:
                    await self.on_channels_changed()
                except Exception as e:
                    log.warning("listen-channel refresh failed: %s", e)

            if self.broadcast is not None and changed:
                try:
                    await self.broadcast(
                        "plugins.changed",
                        {"data": [
                            {"slug": r["slug"], "enabled": r["enabled"],
                             "version": r["version"], "status": r["status"]}
                            for r in rows
                        ]},
                    )
                except Exception:
                    pass

    # ── frontend manifest (§5.2) ─────────────────────────────────────
    def frontend_manifest(self) -> dict[str, Any]:
        if self._manifest_cache is not None:
            return self._manifest_cache
        plugins: list[dict[str, Any]] = []
        for slug in sorted(self.rows):
            r = self.rows[slug]
            if not r["enabled"] or r["status"] not in ("ok", "degraded"):
                continue
            m = r["manifest"]
            web = m.get("web") or {}
            static_base = f"/plugins/{slug}/static"

            def _asset_url(p: str | None) -> str | None:
                if not p:
                    return None
                rel = p.replace("\\", "/")
                for prefix in ("web/static/", "static/"):
                    if rel.startswith(prefix):
                        rel = rel[len(prefix):]
                        break
                return f"{static_base}/{rel}"  # noqa: B023 - called inside the iteration, never kept

            def _icon_url(p: Any) -> str | None:
                # nav_icon / nav_icon_dark: one of the plugin's own static
                # files or nothing (the dashboard then shows the puzzle
                # glyph); the loader logged why (contracts.check_web_routes).
                if not isinstance(p, str) or nav_icon_problem(p):
                    return None
                return _asset_url(p)

            pages = []
            for pg in web.get("pages") or []:
                if pg.get("route") in CORE_ROUTES:
                    continue        # unreachable behind the core page (F-026)
                pages.append(
                    {
                        "route": pg.get("route"),
                        "page": pg.get("page"),
                        "nav_label": pg.get("nav_label"),
                        "nav_icon": _icon_url(pg.get("nav_icon")),
                        # Only beside a light icon: a lone dark one is ignored.
                        "nav_icon_dark": (
                            _icon_url(pg.get("nav_icon_dark"))
                            if _icon_url(pg.get("nav_icon")) else None
                        ),
                        "nav_order": pg.get("nav_order", 50),
                        # The sidebar group it asked for (manifest.NAV_GROUPS),
                        # or None: a top-level row. A value this dashboard
                        # doesn't know (a row written by a newer core) is
                        # top level too, never an error.
                        "nav_group": (
                            pg.get("nav_group")
                            if pg.get("nav_group") in NAV_GROUPS else None
                        ),
                        "badge": pg.get("badge"),
                    }
                )
            realtime_channels = sorted(
                {
                    d.get("realtime_channel")
                    for d in (m.get("realtime") or [])
                    if d.get("realtime_channel")
                }
            )
            plugins.append(
                {
                    "slug": slug,
                    "version": r["version"],
                    "name": r["name"],
                    # The plugin page frame (components.jsx PluginPageFrame):
                    # who made it, and the colour its page takes in each
                    # theme (plugins_runtime.accent: validated, contrast-
                    # checked; the neutral plugin slate without one).
                    "publisher": r.get("publisher"),
                    "accent": manifest_accent(m).as_dict(),
                    "status": r["status"],
                    "scripts": [
                        _asset_url(sc) for sc in (web.get("scripts") or [])
                    ],
                    "pages": pages,
                    # Its [[web.home_cards]] (home.jsx PluginHomeCards).
                    "home_cards": _home_cards_out(web.get("home_cards")),
                    "page_errors": self.page_route_errors(slug),
                    "player_sources": web.get("player_sources") or [],
                    "realtime_channels": realtime_channels,
                    # Open and cached for every caller: only THAT it failed.
                    # The exception text (which can carry install paths)
                    # is on /api/plugins, for an admin.
                    "web_load_error": (
                        WEB_LOAD_ERROR_OPEN if self.load_errors.get(slug) else None
                    ),
                }
            )
        self._manifest_cache = {
            "domovoi_api": "1.0.0",
            # Where a page opens the core's own sockets (the games hub's
            # live connection carries the household token there).
            "core_port": browser_core_port(),
            "core_nav": CORE_NAV,
            "plugins": plugins,
        }
        return self._manifest_cache


#: The core's port when nothing says otherwise.
DEFAULT_CORE_PORT = 6370
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def browser_core_port() -> int:
    """The port a browser reaches this house's core on, for the frontend
    manifest's ``core_port``: the core's own ``core_port`` setting (env
    CORE_PORT, same .env as the core) when it moved off the default; else
    the port of ``DOMOVOI_URL`` when that names a core on this same
    machine (a second core started on another port with no CORE_PORT);
    else 6370."""
    port = DEFAULT_CORE_PORT
    try:
        from domovoi.config import settings as core_settings

        port = int(core_settings.core_port)
    except Exception:  # noqa: BLE001 - a stripped-down process: the default
        port = DEFAULT_CORE_PORT
    if port != DEFAULT_CORE_PORT:
        return port
    try:
        u = urlsplit(os.environ.get("DOMOVOI_URL", ""))
        if (u.hostname or "").lower() in _LOOPBACK_HOSTS and u.port:
            return int(u.port)
    except ValueError:  # a malformed port in the address
        pass
    return port


#: What an open read says in place of a web module's load error.
WEB_LOAD_ERROR_OPEN = "the plugin's server web module failed to load"

HOST = PluginHost()


# ─── Open routes: frontend manifest + plugin static assets ────────────────

router = APIRouter(tags=["plugins"])

# The same answer web/static gives an unversioned name, and imported from
# there rather than spelled again, so the two doors a front-end change
# comes through cannot drift apart.
PLUGIN_ASSET_CACHE_CONTROL = STATIC_CACHE_CONTROL


@router.get("/api/plugins/manifest")
async def plugins_manifest() -> dict[str, Any]:
    """Open (no auth — daily use, §5.2): everything the frontend shell
    needs to load plugin pages without a rebuild."""
    return HOST.frontend_manifest()


@router.get("/plugins/{slug}/static/{path:path}")
async def plugin_static(slug: str, path: str, request: Request) -> FileResponse:
    """Serve a plugin's ``web/static`` assets. Containment-checked so a
    crafted path can't escape the plugin's static dir.

    ``Cache-Control: no-cache`` — the second door of the delivery bug
    web/backend/static_cache.py exists for, and the same disease. A
    bare ``FileResponse`` sends ``ETag`` and ``Last-Modified`` and NO
    freshness at all, so a browser falls to the RFC 9111 §4.2.2
    heuristic and reuses a panel script for days without asking. These
    URLs cannot be versioned the way the dashboard's are — they come
    out of the plugin manifest, which a plugin author writes by hand —
    so they are revalidated instead: one conditional GET per declared
    script per page load, answered 304 with no body until the operator
    actually upgrades the plugin. That is the whole cost of a plugin
    upgrade being visible on the next reload rather than next week.

    A pre-compressed file (``.gz``, ``.br``, ``.unityweb``) goes out
    labelled with its ``Content-Encoding`` — see the section below.
    """
    root = HOST.static_root(slug)
    if root is None or not HOST.enabled(slug):
        raise HTTPException(status_code=404, detail=f"plugin {slug!r} not enabled")
    root = root.resolve(strict=False)
    target = (root / path).resolve(strict=False)
    try:
        target.relative_to(root)
    except ValueError:
        raise HTTPException(status_code=400, detail="path escapes plugin static dir")
    if not target.is_file():
        raise HTTPException(status_code=404, detail=f"no such asset: {path}")
    encoding = _precompressed_encoding(target)
    if encoding is None:
        return FileResponse(
            str(target), headers={"Cache-Control": PLUGIN_ASSET_CACHE_CONTROL}
        )
    return _precompressed_response(request, root, target, encoding)


# ─── Pre-compressed plugin assets (1.6.0) ─────────────────────────────────
#
# A Unity WebGL build ships its framework, code and data compressed
# (Build/X.framework.js.gz, X.wasm.br, X.data.unityweb, ...). Served as
# plain bytes, the browser can't run them, and Unity's own answer to that —
# its JavaScript "decompression fallback" — starts the framework from a
# blob: URL, which the dashboard's CSP (script-src without blob:) refuses
# on purpose. So this route labels them: the stored bytes go out unchanged
# with ``Content-Encoding`` naming how they are compressed and
# ``Content-Type`` naming what they are underneath, and the browser
# decompresses them itself, as it does any compressed response.
#
# Nothing re-compresses them on the way out: this process has no gzip
# middleware (domovoi/tests/test_web_plugin_static_encoding.py holds that).

#: Content-Type of the file underneath the compression, by its own suffix.
#: Deliberately a fixed table rather than ``mimetypes`` (which reads the
#: Windows registry): ``X-Content-Type-Options: nosniff`` is on every
#: response, so a script labelled anything but a JavaScript type is
#: refused, and wasm streaming compilation wants exactly application/wasm.
_UNDERLYING_TYPES: dict[str, str] = {
    ".js": "application/javascript",
    ".mjs": "application/javascript",
    ".wasm": "application/wasm",
    ".json": "application/json",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".html": "text/html; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
}

_GZIP_MAGIC = b"\x1f\x8b"
#: Unity writes this comment into the first metadata block of a brotli
#: stream it calls .unityweb (brotli itself has no magic number).
_UNITY_BROTLI_MARKER = b"UnityWeb Compressed Content (brotli)"


def _precompressed_encoding(target: Path) -> str | None:
    """``"gzip"``, ``"br"`` or None (serve the file as it is).

    ``.gz`` is gzip and ``.br`` brotli by name. ``.unityweb`` is Unity's
    name for EITHER, so it is sniffed: the gzip magic (1f 8b) makes it
    gzip, Unity's brotli marker makes it brotli, and anything else (an
    uncompressed .unityweb) is served unlabelled. A ``.tar.gz`` stays a
    plain download (``application/gzip``, no encoding) so a browser saves
    the archive rather than unpacking it into a .tar.
    """
    name = target.name.lower()
    if name.endswith(".gz"):
        return None if name.endswith(".tar.gz") else "gzip"
    if name.endswith(".br"):
        return "br"
    if name.endswith(".unityweb"):
        try:
            with target.open("rb") as fh:
                head = fh.read(64)
        except OSError:
            return None
        if head.startswith(_GZIP_MAGIC):
            return "gzip"
        if _UNITY_BROTLI_MARKER in head:
            return "br"
    return None


def _underlying_type(target: Path) -> str:
    """``X.js.gz`` → application/javascript, ``X.wasm.br`` → application/
    wasm; ``X.data.gz``, a bare ``X.unityweb`` or anything unknown →
    application/octet-stream."""
    inner = Path(target.name.rsplit(".", 1)[0])
    return _UNDERLYING_TYPES.get(inner.suffix.lower(), "application/octet-stream")


def _accepts_br(request: Request) -> bool:
    """True when the request's Accept-Encoding allows brotli (``br`` or
    ``*``, with a q-value above zero)."""
    header = request.headers.get("accept-encoding", "")
    for part in header.split(","):
        token, _, params = part.strip().partition(";")
        if token.strip().lower() not in ("br", "*"):
            continue
        q = 1.0
        for p in params.split(";"):
            key, _, value = p.strip().partition("=")
            if key.strip().lower() == "q":
                try:
                    q = float(value)
                except ValueError:
                    q = 0.0
        if q > 0:
            return True
    return False


def _precompressed_response(
    request: Request, root: Path, target: Path, encoding: str
) -> FileResponse:
    """The labelled response for a pre-compressed asset.

    gzip goes out unconditionally — every browser accepts it. Brotli only
    when the request's Accept-Encoding allows it; otherwise the plain file
    beside it (``X.js`` for ``X.js.br``) when the plugin ships one, else
    406. That matters on an ordinary LAN install: browsers advertise br
    only over HTTPS, so a dashboard on plain http:// never gets brotli —
    the plugin guide says to ship gzip for that reason. Every brotli
    answer, including the fallback and the 406, carries ``Vary:
    Accept-Encoding``, because what comes back for that URL depends on it.
    ``FileResponse`` keeps its ETag, Last-Modified and byte ranges (a range
    counts bytes of the compressed file, which is what HTTP means by it).
    """
    headers = {"Cache-Control": PLUGIN_ASSET_CACHE_CONTROL}
    if encoding == "br":
        headers["Vary"] = "Accept-Encoding"
        if not _accepts_br(request):
            plain = _plain_sibling(root, target)
            if plain is not None:
                return FileResponse(str(plain), headers=headers)
            raise HTTPException(
                status_code=406,
                detail="this asset is brotli-compressed and the request does "
                "not accept br",
                headers=headers,
            )
    headers["Content-Encoding"] = encoding
    return FileResponse(
        str(target), media_type=_underlying_type(target), headers=headers
    )


def _plain_sibling(root: Path, target: Path) -> Path | None:
    """The uncompressed file next to ``target`` (its name minus the last
    suffix), held to the same containment check as the request path."""
    stem = target.name.rsplit(".", 1)[0]
    if not stem:
        return None
    plain = (target.parent / stem).resolve(strict=False)
    try:
        plain.relative_to(root)
    except ValueError:
        return None
    return plain if plain.is_file() else None
