"""The plugin loader (design §3.7, §4.1) — core process only.

Import-order guarantees (dossier §7 invariant 1): plugin modules are
imported only inside :meth:`PluginLoader.load_plugin`, which asserts
``bootstrap.dlls_registered`` first — a refactor that reorders startup
fails loudly at boot, not silently at the first Whisper call.

Hot enable/disable never unloads modules (Python can't, and we don't
pretend to): the imported module stays cached; enable re-runs
``register()`` against a fresh :class:`PluginContext` (whose routers
replace the torn-down context's on the app — ``domovoi.plugin_http``),
and disable is a context teardown. **Code changes therefore need a core
restart** — stated plainly per design §3.4; the dev loop is
``domovoi plugin dev`` (§3.8).

The same holds for an upgrade: once this process has imported a
plugin's package, ``import_module`` hands back the OLD module however the
files on disk changed. So an upgrade of such a plugin is staged for the
restart instead of hot-loaded (``installer.confirm_upgrade``): files
swapped, migrations applied, row written, and a marker in
:attr:`PluginLoader.pending_restart` that ``/v1/plugins`` and
``/v1/admin/version`` report until the process restarts and imports the
new code — the marker lives exactly as long as the stale import does.
And for a fresh install of a slug this process imported before (an
uninstall unloads a plugin but can't un-import it): it is staged the same
way (``installer.confirm_install``), from the version
:attr:`PluginLoader.imported_versions` remembers.
"""

from __future__ import annotations

import asyncio
import importlib
import logging
import shutil
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

from domovoi import ai_features, bootstrap, webkit
from domovoi.config import settings
from domovoi.handlers import register_handler, unregister_handler, HANDLERS
from domovoi.handlers.base import Handler
from domovoi.plugin_http import mount_plugin_routers, set_plugin_enabled
from domovoi.plugins_runtime import registry as reg
from domovoi.plugins_runtime import tree_hash
from domovoi.plugins_runtime.config_bridge import PLUGIN_CONFIG, FieldSpec
from domovoi.plugins_runtime.contracts import ContractError, run_contract_checks
from domovoi.plugins_runtime.manifest import (
    ManifestError,
    PluginManifest,
    load_layout_problems,
    parse_manifest,
    validate_plugin_dir,
)
from domovoi.plugins_runtime.migrations import PluginMigrationRunner, discover_migrations
from domovoi.plugins_runtime.workers import WORKERS, LongRunWorker, Worker
from domovoi.sdk.facade import PluginSDK, build_sdk

log = logging.getLogger(__name__)

# unload_plugin's bounds: one on_disable callback, and the plugin's workers
# in all (WorkerRunner.stop_owner's default).
_ON_DISABLE_SEC = 5.0
_WORKER_STOP_SEC = 10.0
# The uninstall hook's budget (SDK 1.22), for all of one plugin's
# ctx.on_uninstall callbacks together (and, for a disabled plugin, the
# cleanup-only import and register() before them). On time out the
# uninstall goes on and says the cleanup failed.
#
# A plugin that declares [[containers]] gets 180 s: a purge may be a
# compose down plus several `docker volume rm`, each a Docker CLI call that
# can take ~30 s on a slow Docker (WSL, a busy disk), and a stop alone is
# 10 s before Docker kills the container. Every other plugin gets 60 s, so
# the admin's uninstall still answers within about a minute when a cleanup
# hangs.
_ON_UNINSTALL_SEC = 60.0
_ON_UNINSTALL_CONTAINERS_SEC = 180.0


# How load_plugin words a failure of the plugin's own code in the registry
# row's last_error (import, register()), as opposed to a contract refusal.
_CODE_FAILURE_PREFIXES = ("import failed:", "register() raised:")
_NO_REGISTER_SUFFIX = " does not expose register(ctx)"


def uninstall_budget(manifest: PluginManifest) -> float:
    """The seconds ``manifest``'s plugin gets for its uninstall hook."""
    if manifest.containers:
        return _ON_UNINSTALL_CONTAINERS_SEC
    return _ON_UNINSTALL_SEC
# How long a timed-out uninstall callback gets to unwind once cancelled
# before the uninstall stops waiting for it.
_UNINSTALL_CANCEL_GRACE_SEC = 2.0


def installed_root() -> Path:
    return Path.home() / ".domovoi" / "plugins" / "installed"


async def bundled_migrations_problem(slug: str, migrations_dir: Path) -> str | None:
    """Why the bundled copy's migrations can't carry on from what this
    slug's schema has applied, on any target database; None when they can
    (nothing applied, or every applied version is a bundled file with the
    same checksum). Read before a bundled copy takes over a zip install
    or comes back from a tombstone: a version the bundled copy doesn't
    have means its code is older than the schema, and a different checksum
    would refuse the catch-up."""
    files = {mf.version: mf.checksum for mf in discover_migrations(migrations_dir)}
    runner = PluginMigrationRunner(slug, migrations_dir)
    for url in runner.database_urls:
        for version, checksum in sorted((await runner.ledger(url)).items()):
            if version not in files:
                return f"its applied migration V{version:03d} is newer than the bundled copy"
            if files[version] != checksum:
                return f"its applied migration V{version:03d} is not the bundled copy's"
    return None


def bundled_root() -> Path:
    """Bundled plugins live at ``<repo>/plugins/`` (design §2.1) —
    ``settings.repo_dir`` is the repo root."""
    return Path(settings.repo_dir) / "plugins"


# Context providers (ctx.extras plumbing, design §4.1/§11): key → coroutine.
# The per-turn Context builder reads this registry; teardown removes a
# slug's keys.
CONTEXT_PROVIDERS: dict[str, tuple[str, Callable[[], Awaitable[Any]]]] = {}


class PluginContext:
    """The object handed to a plugin's ``register(ctx)`` (design §4.1).

    Everything registered through it is recorded against the slug, which
    is what makes disable a clean teardown (§3.4)."""

    def __init__(self, slug: str, sdk: PluginSDK) -> None:
        self.slug = slug
        self.sdk = sdk
        # Recorded registrations (the loader applies + tears these down).
        self.handlers: list[Handler] = []
        self.workers: list[Worker | LongRunWorker] = []
        self.routers: list[Any] = []
        self.capabilities: list[str] = []
        self.disable_callbacks: list[Callable[[], Awaitable[None]]] = []
        # ctx.on_uninstall (SDK 1.22): run with "keep" or "purge".
        self.uninstall_callbacks: list[Callable[[str], Awaitable[None]]] = []
        # [[containers]] id -> resolver (SDK 1.5; read by the container guard).
        self.containers: dict[str, Any] = {}
        self._config_registered = False

    # ── voice plane ─────────────────────────────────────────────────────────

    def add_handler(self, handler: Handler) -> None:
        handler.plugin_slug = self.slug
        self.handlers.append(handler)
        register_handler(handler)

    # ── background work ─────────────────────────────────────────────────────

    def add_worker(self, worker: Worker | LongRunWorker) -> None:
        self.workers.append(worker)
        WORKERS.add_worker(
            worker, owner=self.slug, settings_source=self.sdk.config or settings
        )

    def add_startup_hook(
        self,
        fn: Callable[[], Awaitable[None]],
        *,
        name: str,
        requires_online: bool = False,
        after: str | None = None,
    ) -> None:
        WORKERS.add_startup_hook(
            fn, owner=self.slug, name=name,
            requires_online=requires_online, after=after,
        )

    # ── HTTP ────────────────────────────────────────────────────────────────

    def add_router(self, router: Any) -> None:
        """Queued; mounted at ``/v1/plugins/<slug>`` (behind the enable +
        default-DENY auth gates, §4.11) once the loader has an app."""
        self.routers.append(router)

    # ── containers (SDK 1.5) ────────────────────────────────────────────────

    def add_container(self, container_id: str, resolve: Any = None) -> None:
        """Tell the core's container guard how to see one of this plugin's
        Docker containers right now (docs/CONTAINER_GUARD.md).
        ``container_id`` is a ``[[containers]]`` id from the manifest;
        ``resolve`` is a sync or async callable returning a
        :class:`domovoi.sdk.ContainerExpectation` (None: the manifest's
        values, expected to run while the plugin is enabled)."""
        if not isinstance(container_id, str) or not container_id:
            raise ValueError("add_container needs the [[containers]] id")
        if container_id in self.containers:
            raise ValueError(f"container {container_id!r} registered twice")
        if resolve is not None and not callable(resolve):
            raise TypeError("add_container's resolve must be callable")
        self.containers[container_id] = resolve

    # ── Docker names (SDK 1.27) ─────────────────────────────────────────────
    # Two houses on one machine must not fight over Docker names
    # (domovoi/docker_names.py, docs/PLUGIN_DEVELOPMENT.md "Docker names").
    # A plugin written for an older core checks hasattr(ctx, "docker_name")
    # and keeps its bare names there.

    def docker_name(self, base: str) -> str:
        """This house's name for ``base`` (a container, volume, compose
        project or network): ``<base>-<house suffix>``, or the bare ``base``
        when this plugin adopted it (:meth:`adopt_legacy`). Call
        :meth:`adopt_legacy` for the group first, so an existing house's
        objects are never named anew. Raises
        ``domovoi.docker_names.IdentityUnknown`` while the house doesn't know
        its identity yet (its database unreadable at boot), or while it can't
        tell whether it is a copy of another house on this machine (the name
        may be the other copy's): create nothing then, and try again later."""
        from domovoi import docker_names

        _not_while_unresolved()
        return docker_names.docker_name(base, docker_names.plugin_owner(self.slug))

    def docker_labels(self) -> dict[str, str]:
        """The labels every CONTAINER this plugin creates should carry
        (compose ``labels:`` on each service, ``--label`` on ``docker run``):
        ``org.domovoi.house`` and the house's home stamp (``org.domovoi.home``,
        ``org.domovoi.home-dir``), which can change when the house's data
        folder moves: fine on a container, made again freely, but never on a
        volume (use :meth:`docker_volume_labels`). Raises ``IdentityUnknown``
        like :meth:`docker_name`."""
        from domovoi import docker_names

        _not_while_unresolved()
        return docker_names.labels()

    def docker_volume_labels(self) -> dict[str, str]:
        """The labels a VOLUME this plugin creates gets (compose ``labels:``
        on each volume, ``--label`` on ``docker volume create``):
        ``{"org.domovoi.house": <suffix>}`` only, the same for good. Never put
        :meth:`docker_labels` on a volume: it carries the home stamp, which
        changes when the house's data folder moves, and compose, finding a
        volume whose labels changed, asks to recreate it (the data is lost).
        Raises ``IdentityUnknown`` like :meth:`docker_name`."""
        from domovoi import docker_names

        _not_while_unresolved()
        return docker_names.volume_labels()

    @property
    def house_suffix(self) -> str | None:
        """The house's suffix; None while it isn't known (or before 1.6.0)."""
        from domovoi import docker_names

        try:
            return docker_names.require()
        except docker_names.IdentityUnknown:
            return None

    async def adopt_legacy(self, bases: list[str] | tuple[str, ...], ours: bool, *,
                           group: str | None = None) -> bool:
        """Decide, once, about one group of bare-named Docker objects an
        older version of this plugin made (its container, compose project
        and volumes together): ``ours`` True keeps them as they are, under
        their bare names, for good; False (none there, or they aren't this
        house's) means :meth:`docker_name` suffixes them. ``group`` names the
        decision (default: the first base). The first decision stands:
        returns it, whatever ``ours`` says on a later call. Call it before
        creating or reconciling anything, even on a fresh install (with
        ``ours=False``). While the house doesn't know its identity it waits
        up to 30 seconds, then raises ``IdentityUnknown`` (nothing is
        recorded)."""
        from domovoi import docker_names

        if isinstance(bases, str) or not bases:
            raise ValueError("adopt_legacy needs a list of Docker names")
        await docker_names.wait_ready()
        return await docker_names.decide(
            docker_names.plugin_owner(self.slug), group or bases[0], bases, bool(ours),
        )

    def legacy_adoptable(self) -> bool | None:
        """Whether :meth:`adopt_legacy` can answer True in this house at all:
        False in a house Domovoi proved to be a copy of another on this
        machine (the bare-named objects are the original's), True otherwise,
        None while the house's identity isn't known yet or a copy question
        is still open (it may yet turn out a copy). Read-only: ask it
        before making any mark of your own in Docker (a claim volume), so a
        copy never leaves one on the original's objects."""
        from domovoi import docker_names

        try:
            docker_names.require()
        except docker_names.IdentityUnknown:
            return None
        if docker_names.unresolved():
            return None
        return docker_names.adoptable()

    def legacy_decision(self, group: str) -> bool | None:
        """The recorded :meth:`adopt_legacy` decision for ``group`` (None:
        not decided yet, or the house's identity isn't known yet), so a
        plugin can skip looking at Docker again."""
        from domovoi import docker_names

        try:
            docker_names.require()
        except docker_names.IdentityUnknown:
            return None
        return docker_names.decision(docker_names.plugin_owner(self.slug), group)

    def docker_owned(self, name: str, labels: dict[str, str] | None = None) -> bool:
        """Whether a Docker object is this house's to stop or remove (an
        uninstall, a purge, a clean-up): it carries this house's label, or
        it is a name this plugin adopted. ``labels``: the object's labels as
        Docker reports them (``docker inspect`` / ``docker volume
        inspect``). Never true for another house's object, nor for anything
        while the house doesn't know its identity."""
        from domovoi import docker_names

        return docker_names.owns(name, labels, owner=docker_names.plugin_owner(self.slug))

    # ── capabilities ────────────────────────────────────────────────────────

    def add_capability(self, name: str, impl: object) -> None:
        from domovoi.capabilities import CAPABILITIES

        CAPABILITIES.register(name, impl, slug=self.slug)
        self.capabilities.append(name)

    def add_lookup_source(self, source: object) -> None:
        """Register a lookup source (SDK 1.8, :mod:`domovoi.lookup`):
        ``search(query)`` / ``fetch(id)`` and a ``lookup_class`` of local,
        api or web. The core orders sources by class, never by anything the
        source says about itself; one plugin registers one source."""
        from domovoi import lookup

        if lookup.LOOKUP_SOURCE in self.capabilities:
            raise ValueError("a plugin registers one lookup source")
        lookup.register(source, slug=self.slug, core=False)
        self.capabilities.append(lookup.LOOKUP_SOURCE)

    # ── config ──────────────────────────────────────────────────────────────

    def add_config(self, model: type, fields: list[FieldSpec]) -> None:
        instance = PLUGIN_CONFIG.register(self.slug, model, fields)
        self.sdk.config = instance
        self._config_registered = True

    def on_reapply(self, field_name: str, cb: Callable[[], None]) -> None:
        PLUGIN_CONFIG.on_reapply(self.slug, field_name, cb)

    # ── lifecycle / misc ────────────────────────────────────────────────────

    def on_disable(self, cb: Callable[[], Awaitable[None]]) -> None:
        self.disable_callbacks.append(cb)

    #: True only for the cleanup-only load of a DISABLED plugin being
    #: uninstalled (:class:`CleanupContext`): nothing registered then is
    #: started, mounted or offered; only ``on_uninstall`` callbacks run.
    cleanup_only: bool = False

    def on_uninstall(self, cb: Callable[[str], Awaitable[None]]) -> None:
        """SDK 1.22: an async callback run when the plugin is uninstalled,
        with ``"keep"`` or ``"purge"`` (the admin's data choice), before
        its files and (on purge) its schema go. Stop and remove what the
        plugin runs outside the core here, such as its Docker containers.
        Needs ``[uninstall] hook = true`` in the manifest."""
        if not callable(cb):
            raise TypeError("on_uninstall needs an async callable")
        self.uninstall_callbacks.append(cb)

    def add_canned_sounds(self, sounds: list[Any]) -> None:
        self.sdk.assets.add_canned_sounds(sounds)

    def add_context_provider(
        self, key: str, fn: Callable[[], Awaitable[Any]]
    ) -> None:
        existing = CONTEXT_PROVIDERS.get(key)
        if existing is not None and existing[0] != self.slug:
            raise ValueError(
                f"context provider key {key!r} already registered by "
                f"plugin {existing[0]!r}"
            )
        CONTEXT_PROVIDERS[key] = (self.slug, fn)

    # ── registered-capability introspection for the contract checks ────────

    def registered_capability_names(self) -> list[str]:
        """Plain slugs from add_capability + the colon-namespaced ones the
        dedicated SDK calls recorded (design §2.2 provides mapping)."""
        from domovoi.acquisitions import ACQUISITIONS
        from domovoi.now_playing import NOW_PLAYING

        names = list(self.capabilities)
        sources = getattr(NOW_PLAYING, "_sources", {})
        for source_slug, owner in sources.items():
            if owner == self.slug:
                names.append(f"now-playing-source:{source_slug}")
        matchers = getattr(NOW_PLAYING, "_matchers", {})
        if any(owner == self.slug for owner, _fn in matchers.values()):
            names.append("now-playing-matcher")
        availability = ACQUISITIONS.availability()
        if self.slug in getattr(availability, "fulfillers", []):
            names.append("media-acquisition-fulfiller")
        return names


class CleanupContext(PluginContext):
    """The context of a cleanup-only load (SDK 1.22): a DISABLED plugin
    being uninstalled, whose manifest declares ``[uninstall] hook = true``.

    A disabled plugin is not loaded, so its ``on_uninstall`` callback was
    never registered. The core imports it and runs ``register()`` against
    this context so the callback can be found, with the plugin's settings
    (``add_config``) and SDK facade live as usual. Everything else is only
    recorded, never applied: no handler joins the router, no worker or
    startup hook starts, no route is mounted, no capability, lookup source,
    context provider, sound or reapply hook is offered, and nothing
    registered here (``on_disable`` included) is called.
    ``ctx.cleanup_only`` is True, so a ``register()`` that does real work up
    front (opens a client, reads a file) can skip it."""

    cleanup_only = True

    def add_handler(self, handler: Handler) -> None:
        handler.plugin_slug = self.slug
        self.handlers.append(handler)

    def add_worker(self, worker: Worker | LongRunWorker) -> None:
        self.workers.append(worker)

    def add_startup_hook(
        self,
        fn: Callable[[], Awaitable[None]],
        *,
        name: str,
        requires_online: bool = False,
        after: str | None = None,
    ) -> None:
        return None

    def add_capability(self, name: str, impl: object) -> None:
        self.capabilities.append(name)

    def add_lookup_source(self, source: object) -> None:
        return None

    def on_reapply(self, field_name: str, cb: Callable[[], None]) -> None:
        return None

    def add_canned_sounds(self, sounds: list[Any]) -> None:
        return None

    def add_context_provider(
        self, key: str, fn: Callable[[], Awaitable[Any]]
    ) -> None:
        return None


@dataclass
class UninstallCleanup:
    """What a plugin's uninstall hook did (SDK 1.22): the reason it failed,
    in plain words, or None when it finished. ``skipped``: it never ran,
    because the plugin's code failed to load before (``error`` says so)."""

    error: str | None = None
    skipped: bool = False

    @property
    def ok(self) -> bool:
        return self.error is None


def _plain_reason(e: BaseException) -> str:
    """An exception as a short reason an admin can read: its message's
    first line, without control characters, capped; never a traceback."""
    lines = str(e).strip().splitlines()
    text = "".join(ch for ch in (lines[0] if lines else "") if ch.isprintable()).strip()
    if not text:
        return f"it raised {type(e).__name__}"
    return text[:200] + ("..." if len(text) > 200 else "")


async def _run_uninstall_callbacks(
    slug: str,
    data: str,
    prepare: Callable[[], Awaitable[list[Callable[[str], Awaitable[None]]]]],
    *,
    budget: float,
) -> UninstallCleanup:
    """Run ``prepare()`` (which yields the callbacks) and then every
    callback with ``data``, under one ``budget`` (:func:`uninstall_budget`). Every
    callback runs even when one before it failed; the failures are joined.
    A callback still running at the deadline is cancelled and given
    ``_UNINSTALL_CANCEL_GRACE_SEC``; one that swallows the cancel is left
    behind, never waited on."""
    errors: list[str] = []

    async def run_all() -> None:
        for cb in await prepare():
            try:
                await cb(data)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 — reported, not raised
                errors.append(_plain_reason(e))

    task = asyncio.ensure_future(run_all())
    try:
        done, _ = await asyncio.wait({task}, timeout=budget)
    except asyncio.CancelledError:
        # The uninstall itself is cancelled (core shutdown): the plugin's
        # cleanup must not run on after the lifecycle lock is released.
        task.cancel()
        raise
    if not done:
        task.cancel()
        await asyncio.wait({task}, timeout=_UNINSTALL_CANCEL_GRACE_SEC)
        errors.append(f"it did not finish within {budget:.0f} seconds")
    elif not task.cancelled() and task.exception() is not None:
        errors.append(_plain_reason(task.exception()))
    elif task.cancelled():
        errors.append("it was cancelled")
    if errors:
        reason = "; ".join(errors)
        log.warning("plugin %s uninstall cleanup failed: %s", slug, reason)
        return UninstallCleanup(error=reason)
    log.info("plugin %s uninstall cleanup finished (%s)", slug, data)
    return UninstallCleanup()


@dataclass
class LoadedPlugin:
    slug: str
    manifest: PluginManifest
    install_dir: Path
    module: Any
    sdk: PluginSDK
    context: PluginContext
    degraded_reasons: list[str] = field(default_factory=list)


class PluginLoader:
    """Owns the set of live (loaded) plugins in the core process."""

    def __init__(self) -> None:
        self.loaded: dict[str, LoadedPlugin] = {}
        self._app: Any | None = None
        self.unregistered_dirs: list[str] = []   # dashboard flag (§3.7 step 3)
        # slug → {slug, from_version, to_version, since}: an upgrade whose
        # new code waits for the next restart (see the module docstring).
        # In memory on purpose: a restart is what clears it.
        self.pending_restart: dict[str, dict[str, Any]] = {}
        # slug → the version whose code this process imported (cached in
        # sys.modules for good, through disable and uninstall alike).
        self.imported_versions: dict[str, str] = {}
        # slug → why its code failed to import or register() in this
        # process (cleared by a load that succeeds). An uninstall skips the
        # cleanup-only load of such a plugin (:meth:`uninstall_cleanup`).
        self.load_failures: dict[str, str] = {}
        # slug → the version whose code loaded successfully in this process
        # (the registry's ran_version, V091, is the record across restarts).
        self.ran_versions: dict[str, str] = {}

    def bind_app(self, app: Any) -> None:
        self._app = app
        # Mount routers of anything loaded before the app existed.
        for lp in self.loaded.values():
            mount_plugin_routers(app, lp.slug, lp.context.routers)

    @property
    def app(self) -> Any | None:
        """The core's FastAPI app once ``bind_app`` ran (None before, and
        in a process that never binds one). ``sdk.playback.dispatch``
        reads the live satellite sessions from its state."""
        return self._app

    # ── load / unload ────────────────────────────────────────────────────────

    async def load_plugin(
        self,
        *,
        slug: str,
        install_dir: Path,
        manifest: PluginManifest,
        foreign_corpus: list[tuple[str, str]] | None = None,
        foreign_web_routes: list[tuple[str, str]] | None = None,
        update_registry_status: bool = True,
        tree_checked: bool = False,
        registry_version: str | None = None,
        install_source: str | None = None,
    ) -> LoadedPlugin:
        """Import + register + contract-check one plugin (install step 13,
        enable, boot). Raises on failure AFTER tearing its registrations
        back down; the caller decides registry status handling (default:
        write ``ok``/``load_error`` to the plugins row).

        Before anything is imported, the folder passes
        :meth:`install_tree_problem` (the layout rules and, for an
        installed plugin, the install-time tree hash), unless the caller
        ran it already (``tree_checked``: boot and enable check before the
        migration catch-up). ``registry_version`` is the row's version, which
        the hash is looked up by (default: the manifest's, right for a
        confirm that just wrote both). ``install_source`` is the row's, which
        decides what the folder is held to (None: decided by its path)."""
        if not bootstrap.dlls_registered:
            raise RuntimeError(
                "PluginLoader.load_plugin called before "
                "bootstrap.register_nvidia_dlls() — the import order is "
                "load-bearing (design §4.1); fix the startup sequence"
            )
        if slug in self.pending_restart:
            # The cached module is the version before the staged upgrade;
            # registering it against the new manifest is the bug the
            # staging exists to prevent.
            raise RuntimeError(
                f"plugin {slug!r} was upgraded to "
                f"{self.pending_restart[slug]['to_version']} — restart the "
                f"Domovoi services to load it"
            )
        if slug in self.loaded:
            log.info("plugin %s already loaded — re-registering", slug)
            await self.unload_plugin(slug)

        given_dir = Path(install_dir)   # checked as given: a symlink stays one
        install_dir = install_dir.resolve()
        if not tree_checked:
            problem = await self.install_tree_problem(
                slug, given_dir, manifest, version=registry_version,
                install_source=install_source,
            )
            if problem:
                self.load_failures[slug] = problem
                await self._record_status(
                    slug, "load_error", problem, update=update_registry_status
                )
                raise ContractError(slug, [problem])
        dir_str = str(install_dir)
        if dir_str not in sys.path:
            sys.path.insert(0, dir_str)
        first_import = not code_imported(slug)
        if first_import:
            # A directory swapped in since the last import (an upgrade of a
            # plugin this process never imported) must not be looked up
            # through a stale finder listing.
            importlib.invalidate_caches()

        cuda_before = _cuda_initialized()
        t0 = time.monotonic()
        cpu0 = time.process_time()
        try:
            module = importlib.import_module(manifest.entry_core)
        except Exception as e:
            if first_import and code_imported(slug):
                # A failed import still leaves part of the package cached.
                self.imported_versions[slug] = manifest.version
            self.load_failures[slug] = f"import failed: {e}"
            await self._record_status(
                slug, "load_error", f"import failed: {e}",
                update=update_registry_status,
            )
            raise
        import_seconds = time.monotonic() - t0
        import_cpu_seconds = time.process_time() - cpu0
        if first_import:
            self.imported_versions[slug] = manifest.version
        cuda_initialized = _cuda_initialized() and not cuda_before

        register_fn = getattr(module, "register", None)
        if not callable(register_fn):
            msg = f"{manifest.entry_core} does not expose register(ctx)"
            self.load_failures[slug] = msg
            await self._record_status(
                slug, "load_error", msg, update=update_registry_status
            )
            raise ContractError(slug, [msg])

        sdk = build_sdk(
            slug,
            version=manifest.version,
            data_dir=Path.home() / ".domovoi" / "plugins" / "data" / slug,
            permissions=dict(manifest.permissions),
        )
        ctx = PluginContext(slug, sdk)
        try:
            result = register_fn(ctx)
            if asyncio.iscoroutine(result):
                await result
        except Exception as e:
            self.load_failures[slug] = f"register() raised: {e}"
            await self._teardown_context(slug, ctx, sdk)
            await self._record_status(
                slug, "load_error", f"register() raised: {e}",
                update=update_registry_status,
            )
            raise

        report = run_contract_checks(
            slug=slug,
            manifest=manifest,
            handlers=ctx.handlers,
            merged_registry=HANDLERS,
            worker_names=WORKERS.worker_names(slug),
            hook_names=WORKERS.hook_names(slug),
            capability_names=ctx.registered_capability_names(),
            foreign_corpus=foreign_corpus
            if foreign_corpus is not None
            else await self._foreign_corpus(exclude=slug),
            foreign_web_routes=foreign_web_routes
            if foreign_web_routes is not None
            else await self._foreign_web_routes(exclude=slug),
            import_seconds=import_seconds,
            import_cpu_seconds=import_cpu_seconds,
            cuda_initialized=cuda_initialized,
            routers=ctx.routers,
            package_dir=install_dir / manifest.package_name,
            container_ids=list(ctx.containers),
            foreign_container_names=await self._foreign_container_names(exclude=slug),
            uninstall_hook_registered=bool(ctx.uninstall_callbacks),
        )
        for warning in report.warnings:
            log.warning("plugin %s: %s", slug, warning)
        if not report.ok():
            await self._teardown_context(slug, ctx, sdk)
            await self._record_status(
                slug, "load_error", " | ".join(report.errors),
                update=update_registry_status,
            )
            raise ContractError(slug, report.errors, report.warnings)

        # System-tool probe (§2.2 [requirements].system): missing+required
        # ⇒ plugin loads DEGRADED with the help text surfaced, never crashes.
        degraded = _probe_system_tools(manifest)

        # Mount routers / start workers now that the contract holds.
        # Every router at once: mounting is per slug (each call replaces
        # the slug's previous mount — on a re-enable, the torn-down load's
        # routes), so a router-at-a-time loop would leave only the last.
        # What it makes with a model ([ai]): read by the router for a
        # needs_ai handler's line and by the route gate (plugin_http).
        ai_features.set_plugin_ai(slug, manifest.ai)
        # The per-plugin by-URL rule (SDK 1.27): decided from the whole
        # package's walk, the same one the web mount reads, so they agree.
        webkit.set_plugin_by_url_rule(slug, webkit.plugin_opts_into_by_url(
            ctx.routers, install_dir / manifest.package_name))
        if self._app is not None:
            mount_plugin_routers(self._app, slug, ctx.routers)
        set_plugin_enabled(slug, True)
        try:
            await WORKERS.start_owner(slug)
        except RuntimeError:
            # No running event loop (sync test contexts) — workers stay
            # registered and start when the lifespan calls start_owner.
            pass

        lp = LoadedPlugin(
            slug=slug,
            manifest=manifest,
            install_dir=install_dir,
            module=module,
            sdk=sdk,
            context=ctx,
            degraded_reasons=degraded,
        )
        self.loaded[slug] = lp
        self.load_failures.pop(slug, None)
        self.ran_versions[slug] = manifest.version
        if getattr(manifest, "isolated", None) is not None:
            # Its decode-only containers (core 1.5.0): the pool is registered
            # here; the image is built and a friend's container started on
            # first use, through the build gate. Never fails the load.
            from domovoi.plugins_runtime import isolated

            isolated.start_for(slug, install_dir, manifest)
            if sdk.friend_houses.schema is not None:
                # SDK 1.19: on_mail's schema checks the decoder's answers.
                isolated.set_schema(slug, sdk.friend_houses.schema)
        status = "degraded" if degraded else "ok"
        # A slow import rides along as a soft note (the plugin stays
        # enabled and loaded); the card shows it without an error pill.
        notes = [*degraded, *([report.slow_import] if report.slow_import else [])]
        await self._record_status(
            slug, status, "; ".join(notes) or None,
            update=update_registry_status,
        )
        if update_registry_status:
            # The record that this version's code has run here (V091): a
            # later uninstall of it while disabled may load it for cleanup.
            try:
                await reg.update_plugin(slug, ran_version=manifest.version)
            except Exception as e:  # noqa: BLE001 — best-effort like the status
                log.debug("could not write plugin %s ran_version: %s", slug, e)
        log.info(
            "plugin %s v%s loaded (%d handler(s), %d worker(s)%s)",
            slug, manifest.version, len(ctx.handlers), len(ctx.workers),
            " — DEGRADED" if degraded else "",
        )
        return lp

    async def unload_plugin(
        self, slug: str, *, worker_timeout: float = _WORKER_STOP_SEC,
        uninstall: str | None = None,
    ) -> UninstallCleanup | None:
        """Full §3.4 teardown: routers (404 gate) → on_disable hooks →
        workers → handlers → SDK teardown (capabilities, subscriptions,
        stamps, open-enum values, canned sounds, state) → config. The gate
        closes first: the hooks and the worker stop await, and a request
        let through meanwhile would run against a load being torn down.

        Bounded: each on_disable callback gets ``_ON_DISABLE_SEC`` and the
        plugin's workers ``worker_timeout`` in all, so one plugin that
        hangs on the way out cannot hold a disable, an upgrade or the
        core's shutdown open.

        ``uninstall`` ("keep" or "purge", SDK 1.22): this unload is an
        uninstall, so the plugin's ``on_uninstall`` callbacks run too, and
        the answer says how they went (None: it has none). They run after
        the gate closes and the plugin's workers stop (so no worker of its
        own restarts a container the hook just stopped, and the container
        guard no longer expects its containers, the plugin being out of
        ``loaded``) and before the ``on_disable`` callbacks and the SDK
        teardown, so the plugin's settings, state and facade are live."""
        set_plugin_enabled(slug, False)
        ai_features.set_plugin_ai(slug, None)
        lp = self.loaded.pop(slug, None)
        if lp is None:
            return None
        cleanup: UninstallCleanup | None = None
        if uninstall is not None and lp.context.uninstall_callbacks:
            callbacks = list(lp.context.uninstall_callbacks)

            async def prepare() -> list[Callable[[str], Awaitable[None]]]:
                return callbacks

            try:
                await WORKERS.stop_owner(slug, timeout=worker_timeout)
                cleanup = await _run_uninstall_callbacks(
                    slug, uninstall, prepare, budget=uninstall_budget(lp.manifest),
                )
            except Exception as e:  # noqa: BLE001 — the teardown below must run
                log.warning("plugin %s uninstall cleanup failed: %s", slug, e, exc_info=True)
                cleanup = UninstallCleanup(error=f"it failed unexpectedly: {_plain_reason(e)}")
        for cb in lp.context.disable_callbacks:
            try:
                await asyncio.wait_for(cb(), timeout=_ON_DISABLE_SEC)
            except asyncio.TimeoutError:
                log.warning(
                    "plugin %s on_disable callback did not finish within %.0f s; "
                    "moving on", slug, _ON_DISABLE_SEC,
                )
            except Exception as e:  # noqa: BLE001 — teardown isolation
                log.warning("plugin %s on_disable callback failed: %s", slug, e)
        await WORKERS.stop_owner(slug, timeout=worker_timeout)
        WORKERS.remove_owner(slug)
        if getattr(lp.manifest, "isolated", None) is not None:
            from domovoi.plugins_runtime import isolated

            await isolated.stop_for(slug)
        for handler in lp.context.handlers:
            unregister_handler(handler)
        lp.sdk.teardown()
        PLUGIN_CONFIG.unregister(slug)
        for key in [k for k, (owner, _) in CONTEXT_PROVIDERS.items() if owner == slug]:
            del CONTEXT_PROVIDERS[key]
        log.info("plugin %s unloaded", slug)
        return cleanup

    async def uninstall_cleanup(
        self,
        slug: str,
        data: str,
        *,
        declared: bool,
        install_dir: Path,
        load_error: str | None = None,
        has_run: bool = False,
        ran_version: str | None = None,
        install_source: str | None = None,
    ) -> UninstallCleanup | None:
        """Run ``slug``'s uninstall hook (SDK 1.22) and, when it is loaded,
        unload it. None when the plugin has no hook: nothing of it runs and
        nothing is unloaded here, so the uninstall goes exactly as it did
        before the hook existed.

        * Loaded (enabled): :meth:`unload_plugin` with ``uninstall``, which
          runs the callbacks the live ``register()`` registered.
        * Not loaded (disabled, or it failed to load) and ``declared`` (the
          stored manifest's ``[uninstall] hook = true``): a cleanup-only
          load (:class:`CleanupContext`) finds the callbacks; the SDK and
          settings it set up are torn down after. Skipped (``skipped``)
          when the plugin's code failed to import or register before, in
          this process or as the registry row's ``load_error``: running
          code that broke once more could hang the core. Skipped too unless
          ``has_run``: this version's code loaded before (in this process,
          or the row's ``ran_version``), so the cleanup-only load is never
          the first time a plugin's code runs.

        The installer refuses an uninstall while the plugin waits for a
        restart after an upgrade or a reinstall (:attr:`pending_restart`),
        so the code here is never older than the manifest that asks for
        the hook."""
        lp = self.loaded.get(slug)
        if lp is not None:
            if lp.context.uninstall_callbacks:
                return await self.unload_plugin(slug, uninstall=data)
            if declared:
                # Loaded code without the hook under a manifest with it: only
                # an upgrade waiting for a restart, which the installer
                # refuses first. Kept as a guard, never a silent success.
                await self.unload_plugin(slug)
                return UninstallCleanup(error="it registered no cleanup step")
            return None
        if not declared:
            return None
        if self.failed_to_load(slug, load_error):
            log.warning(
                "plugin %s uninstall cleanup skipped: its code failed to load (%s)",
                slug, self.load_failures.get(slug) or load_error,
            )
            return UninstallCleanup(error="it failed to load", skipped=True)
        if not has_run:
            log.warning(
                "plugin %s uninstall cleanup skipped: its code never ran here", slug,
            )
            return UninstallCleanup(error="it never ran", skipped=True)
        return await self._cleanup_only_hook(
            slug, data, install_dir, ran_version=ran_version, install_source=install_source,
        )

    def failed_to_load(self, slug: str, load_error: str | None = None) -> bool:
        """Whether ``slug``'s code failed to import or register: in this
        process (:attr:`load_failures`), or as recorded on its registry row
        (``load_error``, the row's ``last_error`` while its status is
        ``load_error``, in the words :meth:`load_plugin` writes)."""
        if slug in self.load_failures:
            return True
        if not load_error:
            return False
        text = str(load_error)
        return text.startswith(_CODE_FAILURE_PREFIXES) or text.endswith(_NO_REGISTER_SUFFIX)

    async def _cleanup_only_hook(
        self, slug: str, data: str, install_dir: Path, *, ran_version: str | None = None,
        install_source: str | None = None,
    ) -> UninstallCleanup:
        """A disabled plugin's uninstall hook: import it (cached if this
        process imported it before), run ``register()`` against a
        :class:`CleanupContext`, run its ``on_uninstall`` callbacks, tear
        the context down. Any failure on the way is the answer's reason."""
        if not bootstrap.dlls_registered:
            return UninstallCleanup(error="the core was not ready to run it")
        # The row's folder as given (a symlink must be seen as one, PLG-5).
        given_dir = Path(install_dir)
        install_dir = install_dir.resolve()
        try:
            manifest = parse_manifest(
                (install_dir / "domovoi-plugin.toml").read_text(encoding="utf-8")
            )
        except Exception as e:  # noqa: BLE001 — OSError, ManifestError, a bad encoding
            log.warning("plugin %s uninstall cleanup: manifest unreadable: %s", slug, e)
            return UninstallCleanup(error="its files could not be read")
        if manifest.slug != slug:
            return UninstallCleanup(error="its files belong to another plugin")
        if ran_version is not None and manifest.version != ran_version:
            # The files on disk are not the version whose code ran here (a
            # bundled plugin's files pulled before the restart that syncs
            # its row, say): never their first run (R7F-PLUGRUN-1).
            log.warning(
                "plugin %s uninstall cleanup skipped: its files are %s, but %s is what ran",
                slug, manifest.version, ran_version,
            )
            return UninstallCleanup(error="it never ran", skipped=True)
        problem = await self.install_tree_problem(
            slug, given_dir, manifest, version=ran_version, install_source=install_source,
        )
        if problem:
            log.warning("plugin %s uninstall cleanup skipped: %s", slug, problem)
            return UninstallCleanup(error=f"its files were not loaded: {problem}")

        try:
            sdk = build_sdk(
                slug,
                version=manifest.version,
                data_dir=Path.home() / ".domovoi" / "plugins" / "data" / slug,
                permissions=dict(manifest.permissions),
            )
        except Exception as e:  # noqa: BLE001 — reported, never raised
            log.warning("plugin %s uninstall cleanup: no SDK: %s", slug, e, exc_info=True)
            return UninstallCleanup(error=f"it failed unexpectedly: {_plain_reason(e)}")
        ctx = CleanupContext(slug, sdk)

        async def prepare() -> list[Callable[[str], Awaitable[None]]]:
            dir_str = str(install_dir)
            if dir_str not in sys.path:
                sys.path.insert(0, dir_str)
            first_import = not code_imported(slug)
            if first_import:
                importlib.invalidate_caches()
            try:
                # In a worker thread: an import that hangs (or is just slow)
                # then holds a thread, not the event loop, and the budget
                # still ends the cleanup. register() runs on the loop (it
                # may be async and touches loop-bound state); a sync one
                # that blocks is the remaining risk, as at any load.
                module = await asyncio.to_thread(
                    importlib.import_module, manifest.entry_core
                )
            except Exception as e:
                self.load_failures[slug] = f"import failed: {e}"
                raise RuntimeError(f"it could not be loaded: {_plain_reason(e)}") from e
            finally:
                if first_import and code_imported(slug):
                    # Cached for good, like any import: a reinstall of this
                    # slug is staged for a restart (installer.confirm_install).
                    self.imported_versions[slug] = manifest.version
            register_fn = getattr(module, "register", None)
            if not callable(register_fn):
                raise RuntimeError("it has no register(ctx)")
            try:
                result = register_fn(ctx)
                if asyncio.iscoroutine(result):
                    await result
            except Exception as e:
                self.load_failures[slug] = f"register() raised: {e}"
                raise RuntimeError(f"its register() failed: {_plain_reason(e)}") from e
            if not ctx.uninstall_callbacks:
                raise RuntimeError("it registered no cleanup step")
            return list(ctx.uninstall_callbacks)

        try:
            return await _run_uninstall_callbacks(
                slug, data, prepare, budget=uninstall_budget(manifest),
            )
        finally:
            try:
                sdk.teardown()
            except Exception as e:  # noqa: BLE001 — the uninstall goes on
                log.warning("plugin %s cleanup-only teardown failed: %s", slug, e)
            PLUGIN_CONFIG.unregister(slug)

    async def shutdown(self, *, worker_timeout: float = _WORKER_STOP_SEC) -> None:
        """Unload every plugin (core shutdown)."""
        for slug in list(self.loaded):
            await self.unload_plugin(slug, worker_timeout=worker_timeout)

    # ── upgrades staged for the next restart ─────────────────────────────────

    def stage_restart(
        self, slug: str, *, from_version: str, to_version: str, reason: str = "upgrade",
    ) -> None:
        """Record that ``slug``'s installed version waits for a restart.
        A second upgrade before that restart keeps the first
        ``from_version``: the code this process imported is still that one.
        ``reason`` is what put it there, the latest step: ``upgrade`` or
        ``reinstall`` (installed again after an uninstall, same version or
        not), so a refusal can name the step the admin actually took."""
        earlier = self.pending_restart.get(slug)
        self.pending_restart[slug] = {
            "slug": slug,
            "from_version": earlier["from_version"] if earlier else from_version,
            "to_version": to_version,
            "reason": reason,
            "since": earlier["since"] if earlier else _utc_now_iso(),
            # Which process holds the old code (the web adds its own).
            "where": ["core"],
        }

    def pending_restarts(self) -> list[dict[str, Any]]:
        """Every staged upgrade, in slug order (``/v1/admin/version``)."""
        return [dict(self.pending_restart[s]) for s in sorted(self.pending_restart)]

    # ── §3.7 boot-time discovery ─────────────────────────────────────────────

    async def discover_and_load_all(self) -> None:
        """Scan bundled + installed dirs, reconcile with the registry
        table, and load every enabled plugin in slug order. Each plugin
        is exception-isolated — a failing plugin degrades to
        ``load_error`` without affecting others or the core."""
        if not bootstrap.dlls_registered:
            raise RuntimeError(
                "discover_and_load_all before register_nvidia_dlls() — "
                "design §4.1 import order"
            )

        rows = {r.slug: r for r in await reg.list_plugins()}

        # 1. Bundled plugins with NO registry row at all → auto-register
        #    (enabled, migrations applied). A status='uninstalled' tombstone
        #    is respected — never auto-re-registered (§3.5/§3.7). Isolated
        #    per plugin like step 3: one plugin whose migrations can't
        #    apply (a missing ``<db>_test`` database, a lint refusal) is
        #    skipped for this boot and retried on the next, and every
        #    other plugin still loads.
        broot = bundled_root()
        if broot.is_dir():
            for child in sorted(broot.iterdir()):
                manifest_path = child / "domovoi-plugin.toml"
                if not manifest_path.is_file():
                    continue
                try:
                    manifest = parse_manifest(
                        manifest_path.read_text(encoding="utf-8")
                    )
                    errors = validate_plugin_dir(child, manifest)
                    if errors:
                        raise ManifestError("; ".join(errors))
                except ManifestError as e:
                    log.error("bundled plugin at %s: invalid manifest: %s", child, e)
                    continue
                row = rows.get(manifest.slug)
                if row is None:
                    log.info("auto-registering bundled plugin %s", manifest.slug)
                    try:
                        runner = PluginMigrationRunner(
                            manifest.slug, child / manifest.migrations_dir
                        )
                        await runner.apply_all()
                        await reg.insert_plugin(
                            slug=manifest.slug,
                            name=manifest.name,
                            version=manifest.version,
                            publisher=manifest.publisher,
                            license=manifest.license,
                            domovoi_api=manifest.domovoi_api,
                            enabled=True,
                            bundled=True,
                            install_source="bundled",
                            source_ref=None,
                            install_dir=str(child.resolve()),
                            manifest=manifest.raw,
                        )
                    except Exception as e:  # noqa: BLE001 — per-plugin isolation
                        # No registry row is written, so the dashboard has
                        # nothing to show: this log line is the record.
                        log.error(
                            "bundled plugin %s could not be registered, so it "
                            "is not loaded this boot (retried next boot; other "
                            "plugins are unaffected): %s: %s",
                            manifest.slug, type(e).__name__, e,
                        )
                        continue
                    rows = {r.slug: r for r in await reg.list_plugins()}
                elif row.bundled and row.status != "uninstalled":
                    self._park_leftover_install(manifest.slug)
                elif not row.bundled and row.status != "uninstalled":
                    # 1b. The same slug installed from a zip or GitHub
                    #     before Domovoi shipped it: the bundled copy takes
                    #     over when it is at least as new (_adopt_bundled).
                    try:
                        if await self._adopt_bundled(row, child, manifest):
                            rows = {r.slug: r for r in await reg.list_plugins()}
                    except Exception as e:  # noqa: BLE001 — per-plugin isolation
                        log.error(
                            "plugin %s: could not switch to the bundled copy, "
                            "so the installed %s stays (retried next boot): %s: %s",
                            manifest.slug, row.version, type(e).__name__, e,
                        )

        # 2. Installed dirs with no registry row → ignored + flagged
        #    (hand-copying is not an install path, §3.4/§3.7).
        self.unregistered_dirs = []
        iroot = installed_root()
        if iroot.is_dir():
            registered_dirs = {
                str(Path(r.install_dir).resolve()) for r in rows.values()
            }
            for child in sorted(iroot.iterdir()):
                if child.is_dir() and str(child.resolve()) not in registered_dirs:
                    self.unregistered_dirs.append(str(child))
                    log.warning(
                        "unregistered plugin dir %s — not loaded (use "
                        "`domovoi plugin dev` or the dashboard install flow)",
                        child,
                    )

        # 3. Bundled rows follow THIS checkout, before anything loads: every
        #    other plugin's contract checks read them too. Tombstones stay
        #    as they are (§3.5).
        for slug in sorted(rows):
            row = rows[slug]
            if not row.bundled or row.status == "uninstalled":
                continue
            try:
                await self._sync_bundled_row(row)
            except Exception as e:  # noqa: BLE001 — per-plugin isolation
                log.error("plugin %s: could not refresh its registry row: %s", slug, e)
        rows = {r.slug: r for r in await reg.list_plugins()}

        # 4. Load enabled rows in slug order (deterministic — §3.7 step 4).
        for slug in sorted(rows):
            row = rows[slug]
            if not row.enabled or row.status == "uninstalled":
                set_plugin_enabled(slug, False)
                continue
            install_dir = Path(row.install_dir)
            if not install_dir.is_dir():
                log.error("plugin %s: install dir %s missing", slug, install_dir)
                await reg.set_status(
                    slug, "load_error", f"install dir missing: {install_dir}"
                )
                continue
            try:
                manifest = parse_manifest(
                    (install_dir / "domovoi-plugin.toml").read_text(encoding="utf-8")
                )
                # The folder is checked before its migrations run, not
                # only before its code is imported (PLG-5).
                problem = await self.install_tree_problem(
                    slug, install_dir, manifest, version=row.version,
                    install_source=row.install_source,
                )
                if problem:
                    log.error("plugin %s not loaded: %s", slug, problem)
                    self.load_failures[slug] = problem
                    await self._record_status(slug, "load_error", problem, update=True)
                    continue
                # Migration catch-up (a newer version may have been copied
                # in while disabled; checksum drift refuses the load).
                runner = PluginMigrationRunner(
                    slug, install_dir / manifest.migrations_dir
                )
                await runner.apply_all()
                await self.load_plugin(
                    slug=slug, install_dir=install_dir, manifest=manifest,
                    tree_checked=True,
                )
            except Exception as e:  # noqa: BLE001 — per-plugin isolation
                log.error("plugin %s failed to load: %s", slug, e)
                try:
                    await reg.set_status(slug, "load_error", str(e))
                except Exception:  # pragma: no cover
                    pass

    # ── helpers ──────────────────────────────────────────────────────────────

    async def _adopt_bundled(
        self, row: reg.PluginRecord, bundled_dir: Path, manifest: PluginManifest
    ) -> bool:
        """Switch a zip or GitHub install to the bundled copy of the same
        slug, at boot, before anything is imported. True when it did.

        Houses that installed a plugin from its release zip before Domovoi
        bundled it keep that zip install, since step 1 registers a bundled
        plugin only when no row exists. So the bundled copy takes over here
        when its version is at least the installed one (semver, not string
        order), and only when:

        * the row came from a zip or GitHub (``dev`` registrations, the
          developer's working copy, are never touched);
        * it is not a tombstone (the caller checks: the user uninstalled it);
        * the bundled migrations extend the applied ones: every applied
          version is a bundled file with the same checksum. Otherwise the
          catch-up would refuse the load, so the installed copy stays.

        What stays: the plugin's schema and its migration ledger (only the
        newer bundled files run), its data folder (``plugins/data/<slug>``,
        which was never inside the install dir), its enabled state, status
        and pip report. What changes: the row becomes a bundled row
        pointing at the checkout, with the bundled manifest. The old files
        (``installed/<slug>``, code only) move to a new
        ``.previous/<slug>-<version>[-N]``; nothing is deleted."""
        from domovoi.plugins_runtime import installer
        from domovoi.plugins_runtime.update_check import compare, parse_version

        slug = manifest.slug
        if row.install_source not in ("zip", "github", "git"):
            return False
        have, ship = parse_version(row.version), parse_version(manifest.version)
        if have is None or ship is None:
            log.warning(
                "plugin %s: keeping the installed %s (its version and the "
                "bundled %s can't be compared)", slug, row.version, manifest.version,
            )
            return False
        if compare(ship, have) < 0:
            log.info(
                "plugin %s: keeping the installed %s (newer than the bundled %s)",
                slug, row.version, manifest.version,
            )
            return False

        migrations_dir = bundled_dir / manifest.migrations_dir
        problem = await bundled_migrations_problem(slug, migrations_dir)
        if problem:
            log.warning(
                "plugin %s: keeping the installed %s: %s, so the bundled %s "
                "can't take over its data", slug, row.version, problem, manifest.version,
            )
            return False

        # The old files move aside FIRST, then migrations, then the row: a
        # failure puts the files back and leaves the zip row as it was. A
        # crash after the move leaves the zip row naming a dir that is gone,
        # and the next boot's takeover finishes the job (nothing to move).
        old_dir = Path(row.install_dir)
        parked: Path | None = None
        if installer._owns_install_dir(row) and old_dir.is_dir():
            try:
                parked = installer._park_previous(slug, old_dir, row.version)
            except OSError as e:
                log.warning(
                    "plugin %s: keeping the installed %s: its files at %s "
                    "couldn't be moved aside: %s", slug, row.version, old_dir, e,
                )
                return False
        try:
            await PluginMigrationRunner(slug, migrations_dir).apply_all()
            await reg.update_plugin(
                slug,
                bundled=True, install_source="bundled", source_ref=None,
                install_dir=str(bundled_dir.resolve()),
                name=manifest.name, version=manifest.version,
                domovoi_api=manifest.domovoi_api, publisher=manifest.publisher,
                license=manifest.license, manifest=manifest.raw,
                # Other code than the zip copy that ran (R7F-PLUGRUN-1).
                ran_version=None,
            )
        except BaseException:
            if parked is not None and not old_dir.exists():
                try:
                    shutil.move(str(parked), str(old_dir))
                except OSError as e:  # pragma: no cover — double fault
                    log.error("plugin %s: %s couldn't be put back from %s: %s",
                              slug, old_dir, parked, e)
            raise

        source = {"github": "GitHub", "git": "a git repo"}.get(row.install_source, "a zip")
        log.info(
            "plugin %s: using the bundled %s (was installed from %s, %s)",
            slug, manifest.version, source, row.version,
        )
        if manifest.version != row.version:
            await installer._fh_hook_upgrade(slug, row.manifest, manifest.raw)
        return True

    @staticmethod
    def _park_leftover_install(slug: str) -> None:
        """A bundled row whose slug still has an ``installed/<slug>`` copy
        of the same plugin (a takeover that couldn't move it): park it in
        ``.previous`` so it isn't flagged every boot and a later zip install
        isn't refused with ``install_dir_exists``. Only a dir whose manifest
        names this slug; anything else stays where it is."""
        from domovoi.plugins_runtime import installer

        leftover = installed_root() / slug
        try:
            found = parse_manifest(
                (leftover / "domovoi-plugin.toml").read_text(encoding="utf-8")
            )
        except (OSError, ManifestError):
            return
        if found.slug != slug:
            return
        try:
            parked = installer._park_previous(slug, leftover, found.version)
        except OSError as e:
            log.warning("plugin %s: the old copy at %s stays: %s", slug, leftover, e)
            return
        log.info("plugin %s: moved the old installed copy %s to %s", slug, found.version, parked)

    async def _sync_bundled_row(self, row: reg.PluginRecord) -> None:
        """Bring a bundled plugin's registry row up to the checkout.

        The row is written once, at first registration (step 1), and a pull
        changes the files under it but nothing else. Yet the web shell
        (pages, nav, scripts, realtime), the Plugins page, the capabilities
        Android reads and every other plugin's corpus and route checks all
        read the row. So each boot:

        * heals ``install_dir`` — a bundled plugin's home is THIS checkout's
          ``plugins/<slug>``, not the absolute path stored when the row was
          first written, which goes stale whenever the repo moves (or the
          row came from another checkout);
        * refreshes name, version, domovoi_api, publisher, license and the
          manifest JSONB from the manifest on disk. update_plugin's IS
          DISTINCT FROM guard keeps an unchanged row silent (no NOTIFY).

        An unreadable or invalid manifest refreshes nothing; for an enabled
        row the load that follows records the error."""
        slug = row.slug
        fields: dict[str, Any] = {}
        install_dir = Path(row.install_dir)
        current = (bundled_root() / slug).resolve()
        if current.is_dir() and str(current) != row.install_dir:
            log.info(
                "plugin %s: healing bundled install dir %s -> %s",
                slug, row.install_dir, current,
            )
            fields["install_dir"] = str(current)
            install_dir = current
        try:
            manifest = parse_manifest(
                (install_dir / "domovoi-plugin.toml").read_text(encoding="utf-8")
            )
        except (OSError, ManifestError) as e:
            log.debug("plugin %s: bundled manifest not refreshed: %s", slug, e)
            manifest = None
        if manifest is not None and manifest.slug == slug:
            if manifest.version != row.version:
                log.info(
                    "plugin %s: registry row follows the checkout, %s -> %s",
                    slug, row.version, manifest.version,
                )
            fields.update(
                name=manifest.name, version=manifest.version,
                domovoi_api=manifest.domovoi_api, publisher=manifest.publisher,
                license=manifest.license, manifest=manifest.raw,
            )
            if manifest.raw != (row.manifest or {}) or manifest.version != row.version:
                # The checkout brought other code: it hasn't run until it
                # loads (R7F-PLUGRUN-1).
                fields["ran_version"] = None
        if "install_dir" in fields:
            fields["ran_version"] = None
        if fields:
            await reg.update_plugin(slug, **fields)

    async def _foreign_web_routes(self, *, exclude: str) -> list[tuple[str, str]]:
        """``(route, slug)`` for every page of every ENABLED plugin except
        the candidate (contract check 7, F-026)."""
        routes: list[tuple[str, str]] = []
        try:
            for row in await reg.list_plugins():
                if row.slug == exclude or not row.enabled:
                    continue
                web = row.manifest.get("web") or {}
                for page in web.get("pages", []) or []:
                    route = page.get("route")
                    if route:
                        routes.append((route, row.slug))
        except Exception as e:  # noqa: BLE001 — DB-less unit contexts
            log.debug("foreign web routes unavailable: %s", e)
        return routes

    async def _foreign_container_names(self, *, exclude: str) -> list[tuple[str, str]]:
        """``(container name, slug)`` for every ``[[containers]]`` entry of
        every ENABLED plugin except the candidate: two plugins may not
        claim one container."""
        names: list[tuple[str, str]] = []
        try:
            for row in await reg.list_plugins():
                if row.slug == exclude or not row.enabled:
                    continue
                for decl in row.manifest.get("containers", []) or []:
                    if isinstance(decl, dict) and isinstance(decl.get("name"), str):
                        names.append((decl["name"], row.slug))
        except Exception as e:  # noqa: BLE001 — DB-less unit contexts
            log.debug("foreign container names unavailable: %s", e)
        return names

    async def _foreign_corpus(self, *, exclude: str) -> list[tuple[str, str]]:
        """Manifest-declared corpus phrases of every ENABLED plugin except
        the candidate (design §13.2 check 2)."""
        corpus: list[tuple[str, str]] = []
        try:
            for row in await reg.list_plugins():
                if row.slug == exclude or not row.enabled:
                    continue
                for hdecl in row.manifest.get("handlers", []) or []:
                    for utterance in hdecl.get("corpus", []) or []:
                        corpus.append((utterance, hdecl.get("name", row.slug)))
        except Exception as e:  # noqa: BLE001 — DB-less unit contexts
            log.debug("foreign corpus unavailable: %s", e)
        return corpus

    async def _teardown_context(
        self, slug: str, ctx: PluginContext, sdk: PluginSDK
    ) -> None:
        """Rollback of a partially-registered context (register() raised or
        contract checks failed)."""
        try:
            await WORKERS.stop_owner(slug)
        except Exception:  # pragma: no cover
            pass
        WORKERS.remove_owner(slug)
        for handler in ctx.handlers:
            unregister_handler(handler)
        set_plugin_enabled(slug, False)
        sdk.teardown()
        PLUGIN_CONFIG.unregister(slug)
        for key in [k for k, (owner, _) in CONTEXT_PROVIDERS.items() if owner == slug]:
            del CONTEXT_PROVIDERS[key]

    @staticmethod
    async def install_tree_problem(
        slug: str, install_dir: Path, manifest: PluginManifest,
        *, version: str | None = None, install_source: str | None = None,
    ) -> str | None:
        """Why ``install_dir`` must not be loaded, or None (PLG-5): a
        manifest path leading outside the folder (every plugin), a
        top-level module file (installed and bundled plugins; a dev
        registration is the developer's working copy, where a top-level
        ``conftest.py`` or ``setup.py`` is normal), or files changed since
        the confirm (an installed plugin:
        :mod:`domovoi.plugins_runtime.tree_hash`). ``version`` is the
        registry row's version, which the hash is looked up by; never take
        it from the folder's own manifest, which the folder's files can
        change.

        What the folder is held to follows the row's ``install_source``
        (note 1 of the round-8 read): a zip or GitHub install must be
        ``installed/<slug>`` itself (no symlink, nowhere else), is hashed
        against the record beside ``installed_root()``, and has its
        ``__pycache__`` folders removed before the import
        (:func:`tree_hash.check_install`); ``bundled`` keeps the layout
        rules; ``dev`` is exempt from the top-level module rule. With no
        source given (an internal caller without a row) the folder's place
        decides. One read of the folder per load, in a worker thread."""

        def check() -> str | None:
            root = installed_root()
            source = install_source
            if source is None:
                try:
                    in_installed = Path(install_dir).resolve().parent == root.resolve()
                except OSError:
                    in_installed = False
                source = (
                    "zip" if in_installed
                    else "bundled" if _is_inside(install_dir, bundled_root())
                    else "dev"
                )
            problems = load_layout_problems(
                Path(install_dir), manifest, modules=source != "dev"
            )
            if problems:
                return "; ".join(problems)
            # Every installed source (zip, GitHub, any git host) is held to
            # its confirmed files; only bundled plugins and dev
            # registrations are not (Security D10).
            if source not in ("bundled", "dev"):
                return tree_hash.check_install(
                    slug, version or manifest.version, Path(install_dir),
                    installed=root, record_missing=True,
                )
            return None

        return await asyncio.to_thread(check)

    async def _record_status(
        self, slug: str, status: str, last_error: str | None, *, update: bool
    ) -> None:
        if not update:
            return
        try:
            if status == "load_error":
                await reg.update_plugin(
                    slug, status=status, last_error=last_error, enabled=False
                )
            else:
                await reg.set_status(slug, status, last_error)
        except Exception as e:  # noqa: BLE001 — status write is best-effort
            log.debug("could not write plugin %s status: %s", slug, e)


def _is_inside(path: Path, root: Path) -> bool:
    try:
        return Path(path).resolve().is_relative_to(Path(root).resolve())
    except OSError:
        return False


def code_imported(slug: str) -> bool:
    """Whether this process has imported any module of ``slug``'s package
    (``domovoi_plugin_<slug>``, fixed by the manifest rules). Python never
    re-imports a cached module, so loading a newer copy of such a plugin
    needs a restart. A failed import still leaves the package's
    ``__init__`` cached, which is why the whole prefix counts."""
    pkg = f"domovoi_plugin_{slug}"
    return any(name == pkg or name.startswith(pkg + ".") for name in list(sys.modules))


def _utc_now_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()


def _cuda_initialized() -> bool:
    torch = sys.modules.get("torch")
    if torch is None:
        return False
    try:
        return bool(torch.cuda.is_initialized())
    except Exception:  # pragma: no cover
        return False


def _probe_system_tools(manifest: PluginManifest) -> list[str]:
    """§2.2 [requirements].system: never blocks install; missing+required
    ⇒ degraded status with the help text surfaced."""
    import shutil

    reasons: list[str] = []
    for req in manifest.system_requirements:
        if shutil.which(req.tool) is None and req.required:
            reasons.append(
                f"required system tool {req.tool!r} not found"
                + (f" — {req.help}" if req.help else "")
            )
    return reasons


LOADER = PluginLoader()


def _not_while_unresolved() -> None:
    """A plugin names and labels nothing while the house can't tell whether
    it is a copy of another house on this machine (DKR-4): its compose up
    could otherwise make the other copy's containers again, or write into
    its volumes. The same error a plugin already meets at boot; what it
    already runs is left alone."""
    from domovoi import docker_names

    if docker_names.unresolved():
        raise docker_names.IdentityUnknown(docker_names.create_refusal()
                                           or "this house may be a copy of another")
