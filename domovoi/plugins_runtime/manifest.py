"""``domovoi-plugin.toml`` — parse + validate the FULL manifest spec (design §2.2).

Everything an installable plugin declares lives here: identity, entry
points, capabilities, pinned requirements (+ hashed lockfile), handler
and worker cross-check declarations, config env prefix, the permission
trust-warning surface, web pages/scripts/player sources, realtime
NOTIFY wiring, the Docker containers it runs (``[[containers]]``, for the
container guard), Android capability strings, and asset dir overrides.

Two layers:

* :func:`parse_manifest` — TOML text → :class:`PluginManifest`, raising
  :class:`ManifestError` on any spec violation that is decidable from
  the manifest alone.
* :func:`validate_plugin_dir` — directory-level checks (package layout,
  entry-point files, migration filename lint + gapless sequence) used by
  the installer's stage phase and the ``domovoi plugin`` CLI.
* :func:`check_web_import_hygiene` — the §3.2 step-5 AST tripwire: the
  web entry module (and the plugin-internal modules it imports) may
  import only ``domovoi.webkit``, stdlib, and declared requirements —
  never the core runtime or the plugin's own core entry module.

The **manifest/code drift rule** (§2.2) means most values here are
*cross-checked declarations* — code is authoritative; the install-time
contract checks (:mod:`.contracts`) fail hard on any value mismatch.
"""

from __future__ import annotations

import ast
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from domovoi.plugins_runtime.lockfile import (
    LockfileError,
    normalize_name,
    parse_lockfile,
)

# The core SDK semver the `domovoi_api` range is checked against.
from domovoi.sdk import API_VERSION
from domovoi.ai_features import PluginAI, plugin_ai_from_manifest

SLUG_RE = re.compile(r"^[a-z][a-z0-9_]{1,31}\Z")
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+\Z")
MIGRATION_FILE_RE = re.compile(r"^V(\d{3})__[A-Za-z0-9_]+\.sql\Z")
_PINNED_REQ_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\[\],-]*==[A-Za-z0-9.!+*]+\Z")
# Debian package-name charset (policy §5.6.1: lowercase alnum, +, -, .).
_APT_PKG_RE = re.compile(r"^[a-z0-9][a-z0-9+.-]+\Z")
_SPECIFIER_RE = re.compile(r"^(>=|<=|==|!=|>|<|~=)\s*(\d+(?:\.\d+)*)\Z")

# Reserved slugs: core identities, the ``public`` schema, and the path
# segments the plugin HTTP surfaces already own — ``/v1/plugins/install``,
# ``/api/plugins/manifest``, ``/v1/plugins/{slug}/status``, ``/plugins/
# {slug}/static``, ``api``, and ``updates`` (``/v1/plugins/updates``,
# ``/api/plugins/updates/check``, the update checks) — so a plugin can never mount a router at
# the address of a core route.
RESERVED_SLUGS = frozenset(
    {
        "core", "domovoi", "admin", "test", "public",
        "install", "manifest", "status", "static", "api", "updates",
        # Friend Houses' feature words, carried in its CAPS beside the apps
        # (friend_houses.plugin_wire.FEATURES).
        "core_unfriend",
    }
)

# Routes the dashboard shell owns: the keys of window.DomovoiCore.pages in
# web/static/index.html (the sidebar's CORE_NAV plus the un-navigated
# "manual" and "containers"). The shell resolves a route core-first, so a plugin page
# declared on one of these loads, gets a nav item, and never renders
# (F-026) — the contract check refuses it at install / enable / boot.
# test_plugin_web_routes.py pins this set to index.html and plugin_host.
CORE_WEB_ROUTES = frozenset(
    {
        "home", "chat", "music", "podcasts", "audiobooks", "videos", "photos", "faces", "news",
        "people", "satellites", "calendar", "lists", "routines", "recipes", "files", "plugins", "settings",
        "manual", "containers",
    }
)
# A page route becomes the URL hash (#<route>): lowercase slug charset only.
WEB_ROUTE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}\Z")

WORKER_KINDS = frozenset({"poll", "longrun", "startup"})
REQUIRES_NETWORK_VALUES = frozenset({"no", "degraded", "yes"})

# [[media_libraries]] (design §7.1): per-plugin id + the fixed base vocabulary
# the web-side resolver maps to an absolute path.
MEDIA_LIBRARY_ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}\Z")
MEDIA_LIBRARY_BASES = frozenset(
    {"install_dir", "data_dir", "music_dir", "absolute", "config"}
)

# Plugin-usable priority bands (design §4.2 named ranges): everything in
# 100–999; 0–99 stays core-reserved. The greedy-catch-all ≥900 rule is a
# contract check (it needs the compiled regexes, not the manifest).
PLUGIN_BAND_MIN = 100
PLUGIN_BAND_MAX = 999


class ManifestError(ValueError):
    """A manifest (or plugin-dir layout) violates the §2.2 spec."""


# ─── domovoi_api range evaluation ───────────────────────────────────────────

def _version_tuple(v: str) -> tuple[int, ...]:
    return tuple(int(p) for p in v.split("."))


def _cmp(a: tuple[int, ...], b: tuple[int, ...]) -> int:
    # Pad to equal length so ">=1.0" matches "1.0.0".
    n = max(len(a), len(b))
    a = a + (0,) * (n - len(a))
    b = b + (0,) * (n - len(b))
    return (a > b) - (a < b)


def api_range_satisfied(range_str: str, version: str = API_VERSION) -> bool:
    """Evaluate a PEP-440-style comma-separated specifier set (the subset
    plugin manifests need: ``>= <= == != > < ~=``) against ``version``.
    Raises :class:`ManifestError` on an unparseable specifier."""
    try:
        current = _version_tuple(version)
    except ValueError as e:  # pragma: no cover — API_VERSION is ours
        raise ManifestError(f"bad core version {version!r}: {e}") from e
    for clause in range_str.split(","):
        clause = clause.strip()
        if not clause:
            continue
        m = _SPECIFIER_RE.match(clause)
        if not m:
            raise ManifestError(
                f"domovoi_api: unparseable specifier {clause!r} "
                f"(supported: >=, <=, ==, !=, >, <, ~=)"
            )
        op, target_s = m.group(1), m.group(2)
        target = _version_tuple(target_s)
        c = _cmp(current, target)
        if op == ">=":
            ok = c >= 0
        elif op == "<=":
            ok = c <= 0
        elif op == "==":
            ok = c == 0
        elif op == "!=":
            ok = c != 0
        elif op == ">":
            ok = c > 0
        elif op == "<":
            ok = c < 0
        else:  # "~=" — ~=X.Y ⇒ >=X.Y,<X+1 ; ~=X.Y.Z ⇒ >=X.Y.Z,<X.Y+1
            if len(target) < 2:
                raise ManifestError(
                    f"domovoi_api: ~= needs at least two version components "
                    f"({clause!r})"
                )
            upper = target[:-2] + (target[-2] + 1,)
            ok = c >= 0 and _cmp(current, upper) < 0
        if not ok:
            return False
    return True


# ─── parsed-manifest dataclasses ────────────────────────────────────────────

@dataclass(frozen=True)
class HandlerDecl:
    name: str
    band: int
    requires_network: str = "no"
    chat_exposed: bool = False
    label: str = ""
    tone: str = "neutral"
    icon: str | None = None
    corpus: tuple[str, ...] = ()
    # SDK 1.14: the handler's work is a model's (Handler.needs_ai); off
    # with the household's AI switch.
    needs_ai: bool = False


@dataclass(frozen=True)
class WorkerDecl:
    name: str
    kind: str  # poll | longrun | startup


@dataclass(frozen=True)
class SystemRequirement:
    tool: str
    required: bool = False
    help: str = ""


# The dashboard's sidebar groups a plugin page may join ([[web.pages]]
# nav_group). Kept in step with web/static/components.jsx NAV_GROUPS and
# web/backend/plugin_host.py (test_plugin_nav_group.py holds them together).
NAV_GROUPS: tuple[str, ...] = ("media", "tools")


@dataclass(frozen=True)
class WebPageDecl:
    route: str
    page: str
    nav_label: str
    nav_icon: str | None = None
    # Optional dark-theme variant of nav_icon (2026-10-17). With both, the
    # dashboard shows each in its theme as drawn; with nav_icon alone it
    # paints the icon's shape in the theme's text colour.
    nav_icon_dark: str | None = None
    nav_order: int = 50
    # Optional sidebar group (2026-11-09): one of NAV_GROUPS ("media",
    # "tools"); None = a top-level row, as before. The dashboard draws the
    # page inside that group (components.jsx resolveNavTree).
    nav_group: str | None = None
    badge: dict[str, str] | None = None


HOME_CARD_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}\Z")
HOME_CARD_COMPONENT_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]{0,63}\Z")


@dataclass(frozen=True)
class HomeCardDecl:
    """A ``[[web.home_cards]]`` entry (SDK 1.15): a card on the dashboard's
    Home page. ``component`` names a key in
    ``window.DomovoiPlugins.<slug>.homeCards``."""

    id: str
    title: str
    component: str
    default_on: bool = True
    order: int = 50


@dataclass(frozen=True)
class PlayerSourceDecl:
    kind: str
    stream_url_template: str
    # SDK 1.10, optional: where the browser player's cast POSTs
    # ``{"room_id": ...}`` to play one of this kind's items in a room
    # instead of refusing it ("only library songs can be cast"). One of the
    # plugin's own dashboard routes, ``{id}`` standing for the item's id.
    room_play_template: str | None = None


@dataclass(frozen=True)
class RealtimeDecl:
    notify_channel: str
    realtime_channel: str
    snapshot: str | None = None


@dataclass(frozen=True)
class MediaLibraryDecl:
    """A ``[[media_libraries]]`` entry (design §7.1): a browsable media root the
    Files tab exposes. Rides ``manifest.raw`` into ``plugins.manifest`` JSONB
    (no registry change); the web-side resolver reads it via
    ``fetch_plugin_rows()`` and maps ``base`` to an absolute path without
    importing plugin code."""

    id: str
    label: str
    base: str  # install_dir | data_dir | music_dir | absolute | config
    path: str  # base=config → the config KEY; else a rel/abs path
    icon: str = "puzzle"
    separator: str | None = None  # base=config only: split multi-path values
    read_only: bool = True
    extensions: tuple[str, ...] = ()


@dataclass(frozen=True)
class SatelliteDecl:
    """The optional ``[satellite]`` payload section: what this plugin wants
    installed ON the satellites (synced over ``/v1/satellite-plugins`` and
    baked into prepared media). ``post_install`` / ``apt_packages`` run as
    ROOT on every satellite — they require the ``satellite_root`` permission
    plus at least one ``permissions.warnings`` entry (the same honesty
    contract as subprocess/hardware), surfaced at install-confirm time."""

    apt_packages: tuple[str, ...] = ()
    pip_requirements: tuple[str, ...] = ()
    pip_lockfile: str | None = None
    files_dir: str | None = None
    post_install: str | None = None
    max_payload_mb: int = 64


@dataclass(frozen=True)
class ContainerDecl:
    """A ``[[containers]]`` entry (SDK 1.5): one Docker container the plugin
    runs, for the core's container guard (docs/CONTAINER_GUARD.md) and the
    install trust screen. ``name`` / ``image`` are the defaults; the
    plugin's ``ctx.add_container`` resolver reports the live values."""

    id: str
    name: str
    image: str
    required: bool = True
    label: str = ""
    allow: tuple[str, ...] = ()

    @property
    def pinned(self) -> bool:
        return "@sha256:" in self.image


@dataclass(frozen=True)
class IsolatedDecl:
    """The ``[isolated]`` table (core 1.5.0): the plugin's decode-only
    decoder, run out of process in containers the core builds and runs
    (:mod:`domovoi.plugins_runtime.isolated`). ``decoder`` is
    ``domovoi_isolated_<slug>.<module>[.<module>...]:<function>``: a
    top-level, Python-only package of its own beside the plugin's package,
    so nothing of the in-process plugin (its ``__init__`` included) runs in
    the container. The image holds only that package's ``.py`` files, the
    core's runner and helpers, and the Debian packages named in ``debian``
    (from the core's allowlist)."""

    decoder: str
    debian: tuple[str, ...] = ()

    @property
    def module(self) -> str:
        return self.decoder.split(":", 1)[0]

    @property
    def function(self) -> str:
        return self.decoder.split(":", 1)[1]

    @property
    def package(self) -> str:
        """The top-level package copied into the image."""
        return self.module.split(".")[0]


#: The most characters an ``[uninstall]`` keep/purge line may hold: one
#: plain sentence or two in the uninstall confirm.
UNINSTALL_LINE_MAX = 240
_UNINSTALL_KEYS = frozenset({"hook", "keep", "purge"})
# Something that reads as markup (a tag, a comment, a doctype): the line is
# plain text, rendered as text, so a "<b>" would show up literally.
_MARKUP_RE = re.compile(r"<[A-Za-z/!?]")


@dataclass(frozen=True)
class UninstallDecl:
    """The ``[uninstall]`` table (SDK 1.22): whether the plugin cleans up
    on uninstall (``hook``: its ``register()`` calls ``ctx.on_uninstall``),
    and the line the uninstall confirm shows for each choice (``keep``,
    ``purge``): what happens to the plugin's server and data. A line is
    allowed only with ``hook = true``: without the hook nothing of the
    plugin runs on uninstall, so a line about its server would describe
    something that never happens."""

    hook: bool = False
    keep: str | None = None
    purge: str | None = None


def uninstall_line_problem(text: Any) -> str | None:
    """Why ``text`` can't be an ``[uninstall]`` keep/purge line, or None."""
    if not isinstance(text, str):
        return "must be a string"
    if not text.strip():
        return "is empty"
    if len(text) > UNINSTALL_LINE_MAX:
        return f"exceeds {UNINSTALL_LINE_MAX} chars"
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        return "must be one line of plain text (no control characters or line breaks)"
    if _MARKUP_RE.search(text):
        return "must be plain text, not HTML (it is shown as text)"
    return None


def _parse_uninstall(raw: Any) -> UninstallDecl | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ManifestError("[uninstall] must be a table")
    unknown = sorted(set(raw) - _UNINSTALL_KEYS)
    if unknown:
        raise ManifestError(
            f"[uninstall] has unknown key(s) {', '.join(unknown)} "
            f"(allowed: hook, keep, purge)"
        )
    hook = _opt_bool(raw, "hook", "uninstall")
    lines: dict[str, str | None] = {}
    for key in ("keep", "purge"):
        if key not in raw:
            lines[key] = None
            continue
        problem = uninstall_line_problem(raw[key])
        if problem:
            raise ManifestError(f"uninstall.{key} {problem}")
        lines[key] = raw[key].strip()
    if not hook and (lines["keep"] or lines["purge"]):
        raise ManifestError(
            "uninstall.keep / uninstall.purge describe cleanup the plugin runs "
            "when it is uninstalled, but uninstall.hook is not true: set "
            "uninstall.hook = true and call ctx.on_uninstall in register(), "
            "or remove the lines (the confirm must say what really happens)"
        )
    return UninstallDecl(hook=hook, keep=lines["keep"], purge=lines["purge"])


def uninstall_notes(raw_manifest: Any) -> dict[str, Any] | None:
    """The ``[uninstall]`` table of a stored manifest (a registry row's
    JSONB) for the Plugins page: ``{hook, keep, purge}`` or None. Never
    raises: the row was validated when it was written, and anything that
    no longer reads as valid is left out rather than shown."""
    table = (raw_manifest or {}).get("uninstall") if isinstance(raw_manifest, dict) else None
    if not isinstance(table, dict):
        return None
    hook = table.get("hook") is True
    out: dict[str, Any] = {"hook": hook, "keep": None, "purge": None}
    if hook:
        for key in ("keep", "purge"):
            text = table.get(key)
            if text is not None and uninstall_line_problem(text) is None:
                out[key] = text.strip()
    return out


@dataclass(frozen=True)
class PluginManifest:
    # [plugin]
    slug: str
    name: str
    version: str
    publisher: str
    license: str
    description: str
    domovoi_api: str
    homepage: str | None = None
    # Optional help file (SDK 1.8): a short Markdown file inside the plugin
    # that Domovoi's help desk indexes with the manual (domovoi/help_desk).
    # Optional for third parties; required for Coders Farm's own plugins.
    help: str | None = None
    # Optional page colour (2026-10-17): the raw values, judged by
    # plugins_runtime.accent (a bad one is a load warning, never an error).
    accent: Any = None
    accent_dark: Any = None
    # [entry_points]
    entry_core: str = ""
    entry_web: str | None = None
    # [capabilities]
    provides: tuple[str, ...] = ()
    consumes: tuple[str, ...] = ()
    consumes_optional: tuple[str, ...] = ()
    # [requirements]
    python_requirements: tuple[str, ...] = ()
    lockfile: str | None = None
    system_requirements: tuple[SystemRequirement, ...] = ()
    # [[handlers]] / [[workers]]
    handlers: tuple[HandlerDecl, ...] = ()
    workers: tuple[WorkerDecl, ...] = ()
    # [config]
    env_prefix: str = ""
    # [permissions]
    permissions: dict[str, bool] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()
    # [web]
    web_scripts: tuple[str, ...] = ()
    web_pages: tuple[WebPageDecl, ...] = ()
    player_sources: tuple[PlayerSourceDecl, ...] = ()
    home_cards: tuple[HomeCardDecl, ...] = ()
    # [[realtime]]
    realtime: tuple[RealtimeDecl, ...] = ()
    # [[media_libraries]]
    media_libraries: tuple[MediaLibraryDecl, ...] = ()
    # [satellite]
    satellite: SatelliteDecl | None = None
    # [[containers]] (SDK 1.5)
    containers: tuple[ContainerDecl, ...] = ()
    # [isolated] (core 1.5.0): the decode-only container mode
    isolated: IsolatedDecl | None = None
    # [uninstall] (SDK 1.22): the uninstall hook and the confirm's lines.
    uninstall: UninstallDecl | None = None
    # [android]
    android_capabilities: tuple[str, ...] = ()
    # [assets]
    migrations_dir: str = "migrations"
    sounds_dir: str = "sounds"
    # [ai] (SDK 1.14): what the plugin makes with a model and the routes
    # that make it; for a manifest without the table, what core knows for
    # a capability it provides (ai_features.KNOWN_AI_CAPABILITIES).
    ai: PluginAI | None = None
    # The raw parsed TOML — persisted verbatim into plugins.manifest JSONB
    # (the web process and /api/capabilities read THIS, design §3.1/§8).
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def package_name(self) -> str:
        return f"domovoi_plugin_{self.slug}"


# ─── field helpers ──────────────────────────────────────────────────────────

def _req_str(table: dict, key: str, where: str, *, max_len: int | None = None) -> str:
    val = table.get(key)
    if not isinstance(val, str) or not val.strip():
        raise ManifestError(f"{where}.{key} is required and must be a non-empty string")
    if max_len is not None and len(val) > max_len:
        raise ManifestError(f"{where}.{key} exceeds {max_len} chars")
    return val


def _opt_str(table: dict, key: str, where: str) -> str | None:
    val = table.get(key)
    if val is None:
        return None
    if not isinstance(val, str):
        raise ManifestError(f"{where}.{key} must be a string")
    return val


def nav_icon_problem(path: str) -> str | None:
    """Why a ``[[web.pages]]`` icon path can't be one of the plugin's own
    static files, or None when it can. The dashboard serves icons through
    ``/plugins/<slug>/static/<path>``, which refuses anything outside the
    plugin's ``web/static`` folder; this says so at load time, for
    ``nav_icon`` and ``nav_icon_dark`` alike, instead of a broken image.
    """
    rel = path.replace("\\", "/")
    if not rel.strip():
        return "is empty"
    if any(ord(ch) < 32 for ch in rel):
        return "contains a control character"
    if rel.startswith("/") or (len(rel) > 1 and rel[1] == ":") or "://" in rel:
        return "must be a path inside the plugin (web/static/...), not an absolute path or URL"
    if any(part == ".." for part in rel.split("/")):
        return "must stay inside the plugin's web/static folder (no '..')"
    return None


#: The most a plugin's help file may hold (the help index reads no more).
HELP_FILE_MAX_BYTES = 32 * 1024


def help_file_problem(path: str) -> str | None:
    """Why ``[plugin] help`` can't be the plugin's help file, or None: a
    relative ``.md`` path inside the plugin."""
    rel = path.replace("\\", "/")
    if not rel.strip():
        return "is empty"
    if any(ord(ch) < 32 for ch in rel):
        return "contains a control character"
    if rel.startswith("/") or (len(rel) > 1 and rel[1] == ":") or "://" in rel:
        return "must be a path inside the plugin, not an absolute path or URL"
    if any(part == ".." for part in rel.split("/")):
        return "must stay inside the plugin (no '..')"
    if not rel.lower().endswith(".md"):
        return "must be a Markdown file (.md)"
    return None


def plugin_path_problem(path: str) -> str | None:
    """Why a manifest path (a lockfile, the migrations or sounds folder,
    the satellite payload's folder, lockfile and script) can't name
    something inside the plugin, or None when it can: relative, no
    ``..``, no drive, root or URL (PLG-5). An absolute path would replace
    the plugin folder outright in ``root / value``. Symlinks are checked
    against the files themselves (:func:`plugin_path_errors`)."""
    rel = path.replace("\\", "/")
    if not rel.strip():
        return "is empty"
    if any(ord(ch) < 32 for ch in rel):
        return "contains a control character"
    if rel.startswith("/") or (len(rel) > 1 and rel[1] == ":") or "://" in rel:
        return "must be a path inside the plugin, not an absolute path or URL"
    if any(part == ".." for part in rel.split("/")):
        return "must stay inside the plugin (no '..')"
    return None


def _check_plugin_path(value: str | None, where: str) -> None:
    if value is None:
        return
    problem = plugin_path_problem(value)
    if problem:
        raise ManifestError(f"{where} {value!r} {problem}")


def _opt_bool(table: dict, key: str, where: str) -> bool:
    v = table.get(key, False)
    if not isinstance(v, bool):
        raise ManifestError(f"{where}.{key} must be true or false")
    return v


def _str_list(table: dict, key: str, where: str) -> tuple[str, ...]:
    val = table.get(key, [])
    if not isinstance(val, list) or not all(isinstance(v, str) for v in val):
        raise ManifestError(f"{where}.{key} must be an array of strings")
    return tuple(val)


# ─── the parser ─────────────────────────────────────────────────────────────

def parse_manifest(toml_text: str) -> PluginManifest:
    """Parse + validate a ``domovoi-plugin.toml``. Raises ManifestError
    with a human-readable message on the FIRST violation found."""
    try:
        data = tomllib.loads(toml_text)
    except tomllib.TOMLDecodeError as e:
        raise ManifestError(f"manifest is not valid TOML: {e}") from e

    plugin = data.get("plugin")
    if not isinstance(plugin, dict):
        raise ManifestError("missing required [plugin] table")

    slug = _req_str(plugin, "slug", "plugin")
    if not SLUG_RE.match(slug):
        raise ManifestError(
            f"plugin.slug {slug!r} must match ^[a-z][a-z0-9_]{{1,31}}$"
        )
    if slug in RESERVED_SLUGS:
        raise ManifestError(f"plugin.slug {slug!r} is reserved")

    name = _req_str(plugin, "name", "plugin", max_len=64)
    version = _req_str(plugin, "version", "plugin")
    if not SEMVER_RE.match(version):
        raise ManifestError(f"plugin.version {version!r} must be strict semver X.Y.Z")
    publisher = _req_str(plugin, "publisher", "plugin")
    license_ = _req_str(plugin, "license", "plugin")
    description = _req_str(plugin, "description", "plugin")
    homepage = _opt_str(plugin, "homepage", "plugin")
    help_file = _opt_str(plugin, "help", "plugin")
    if help_file is not None:
        problem = help_file_problem(help_file)
        if problem:
            raise ManifestError(f"plugin.help {help_file!r} {problem}")
    domovoi_api = _req_str(plugin, "domovoi_api", "plugin")
    if not api_range_satisfied(domovoi_api):
        raise ManifestError(
            f"plugin.domovoi_api {domovoi_api!r} is not satisfiable by this "
            f"core's SDK version {API_VERSION} — the plugin targets a "
            f"different Domovoi release"
        )

    entries = data.get("entry_points")
    if not isinstance(entries, dict):
        raise ManifestError("missing required [entry_points] table")
    entry_core = _req_str(entries, "core", "entry_points")
    expected_core = f"domovoi_plugin_{slug}.core"
    if entry_core != expected_core:
        raise ManifestError(
            f"entry_points.core must be {expected_core!r}, got {entry_core!r}"
        )
    entry_web = _opt_str(entries, "web", "entry_points")
    if entry_web is not None and entry_web != f"domovoi_plugin_{slug}.web":
        raise ManifestError(
            f"entry_points.web must be 'domovoi_plugin_{slug}.web', got {entry_web!r}"
        )

    caps = data.get("capabilities", {})
    if not isinstance(caps, dict):
        raise ManifestError("[capabilities] must be a table")
    provides = _str_list(caps, "provides", "capabilities")
    consumes = _str_list(caps, "consumes", "capabilities")
    consumes_optional = _str_list(caps, "consumes_optional", "capabilities")
    try:
        ai = plugin_ai_from_manifest(data)
    except ValueError as e:
        raise ManifestError(str(e)) from e

    reqs = data.get("requirements", {})
    if not isinstance(reqs, dict):
        raise ManifestError("[requirements] must be a table")
    python_reqs = _str_list(reqs, "python", "requirements")
    for r in python_reqs:
        if not _PINNED_REQ_RE.match(r):
            raise ManifestError(
                f"requirements.python entry {r!r} must be an exact pin "
                f"(name==version) — non-pinned specs are rejected at install"
            )
    lockfile = _opt_str(reqs, "lockfile", "requirements")
    if python_reqs and lockfile is None:
        lockfile = "requirements.lock"  # documented default (§2.2)
    _check_plugin_path(lockfile, "requirements.lockfile")
    system_raw = reqs.get("system", [])
    if not isinstance(system_raw, list):
        raise ManifestError("requirements.system must be an array of tables")
    system: list[SystemRequirement] = []
    for entry in system_raw:
        if not isinstance(entry, dict) or not isinstance(entry.get("tool"), str):
            raise ManifestError(
                "each requirements.system entry needs at least {tool = \"...\"}"
            )
        system.append(
            SystemRequirement(
                tool=entry["tool"],
                required=bool(entry.get("required", False)),
                help=str(entry.get("help", "")),
            )
        )

    handlers_raw = data.get("handlers", [])
    if not isinstance(handlers_raw, list):
        raise ManifestError("[[handlers]] must be an array of tables")
    handlers: list[HandlerDecl] = []
    for h in handlers_raw:
        if not isinstance(h, dict):
            raise ManifestError("each [[handlers]] entry must be a table")
        hname = _req_str(h, "name", "handlers")
        band = h.get("band")
        if not isinstance(band, int) or isinstance(band, bool):
            raise ManifestError(f"handlers.{hname}.band must be an integer")
        if not (PLUGIN_BAND_MIN <= band <= PLUGIN_BAND_MAX):
            raise ManifestError(
                f"handlers.{hname}.band {band} is outside the plugin-usable "
                f"ranges ({PLUGIN_BAND_MIN}-{PLUGIN_BAND_MAX}; 0-99 is core-reserved)"
            )
        rn = h.get("requires_network", "no")
        if rn not in REQUIRES_NETWORK_VALUES:
            raise ManifestError(
                f"handlers.{hname}.requires_network must be one of "
                f"{sorted(REQUIRES_NETWORK_VALUES)}, got {rn!r}"
            )
        label = _req_str(h, "label", f"handlers.{hname}")
        handlers.append(
            HandlerDecl(
                name=hname,
                band=band,
                requires_network=rn,
                chat_exposed=bool(h.get("chat_exposed", False)),
                label=label,
                tone=str(h.get("tone", "neutral")),
                icon=_opt_str(h, "icon", f"handlers.{hname}"),
                corpus=tuple(_str_list(h, "corpus", f"handlers.{hname}")),
                needs_ai=_opt_bool(h, "needs_ai", f"handlers.{hname}"),
            )
        )

    workers_raw = data.get("workers", [])
    if not isinstance(workers_raw, list):
        raise ManifestError("[[workers]] must be an array of tables")
    workers: list[WorkerDecl] = []
    for w in workers_raw:
        if not isinstance(w, dict):
            raise ManifestError("each [[workers]] entry must be a table")
        wname = _req_str(w, "name", "workers")
        kind = w.get("kind")
        if kind not in WORKER_KINDS:
            raise ManifestError(
                f"workers.{wname}.kind must be one of {sorted(WORKER_KINDS)}, "
                f"got {kind!r}"
            )
        workers.append(WorkerDecl(name=wname, kind=kind))

    config = data.get("config", {})
    if not isinstance(config, dict):
        raise ManifestError("[config] must be a table")
    env_prefix = config.get("env_prefix", f"{slug.upper()}_")
    if not isinstance(env_prefix, str) or not env_prefix:
        raise ManifestError("config.env_prefix must be a non-empty string")

    perms_raw = data.get("permissions", {})
    if not isinstance(perms_raw, dict):
        raise ManifestError("[permissions] must be a table")
    warnings = _str_list(perms_raw, "warnings", "permissions")
    permissions: dict[str, bool] = {}
    for key in (
        "network",
        "subprocess",
        "hardware",
        "filesystem_outside_data",
        "satellite_root",
        "friend_houses",
    ):
        val = perms_raw.get(key, False)
        if not isinstance(val, bool):
            raise ManifestError(f"permissions.{key} must be a boolean")
        permissions[key] = val

    web = data.get("web", {})
    if not isinstance(web, dict):
        raise ManifestError("[web] must be a table")
    web_scripts = _str_list(web, "scripts", "web")
    pages_raw = web.get("pages", [])
    if not isinstance(pages_raw, list):
        raise ManifestError("[[web.pages]] must be an array of tables")
    web_pages: list[WebPageDecl] = []
    for p in pages_raw:
        if not isinstance(p, dict):
            raise ManifestError("each [[web.pages]] entry must be a table")
        badge = p.get("badge")
        if badge is not None and (
            not isinstance(badge, dict)
            or not isinstance(badge.get("endpoint"), str)
            or not isinstance(badge.get("key"), str)
        ):
            raise ManifestError("web.pages badge must be {endpoint = ..., key = ...}")
        nav_order = p.get("nav_order", 50)
        if not isinstance(nav_order, int) or isinstance(nav_order, bool):
            raise ManifestError("web.pages.nav_order must be an integer")
        nav_group = p.get("nav_group")
        if nav_group is not None and nav_group not in NAV_GROUPS:
            raise ManifestError(
                "web.pages.nav_group must be one of "
                + ", ".join(repr(g) for g in NAV_GROUPS)
                + " (leave it out for a top-level page)"
            )
        web_pages.append(
            WebPageDecl(
                route=_req_str(p, "route", "web.pages"),
                page=_req_str(p, "page", "web.pages"),
                nav_label=_req_str(p, "nav_label", "web.pages"),
                nav_icon=_opt_str(p, "nav_icon", "web.pages"),
                nav_icon_dark=_opt_str(p, "nav_icon_dark", "web.pages"),
                nav_order=nav_order,
                nav_group=nav_group,
                badge=badge,
            )
        )
    sources_raw = web.get("player_sources", [])
    if not isinstance(sources_raw, list):
        raise ManifestError("[[web.player_sources]] must be an array of tables")
    player_sources = tuple(
        PlayerSourceDecl(
            kind=_req_str(s, "kind", "web.player_sources"),
            stream_url_template=_req_str(
                s, "stream_url_template", "web.player_sources"
            ),
            room_play_template=_room_play_template(s, slug),
        )
        for s in sources_raw
        if isinstance(s, dict) or _bad_table("web.player_sources")
    )

    home_cards = _home_cards(web.get("home_cards", []))

    realtime_raw = data.get("realtime", [])
    if not isinstance(realtime_raw, list):
        raise ManifestError("[[realtime]] must be an array of tables")
    realtime: list[RealtimeDecl] = []
    channel_prefix = f"plugin_{slug}_"
    for r in realtime_raw:
        if not isinstance(r, dict):
            raise ManifestError("each [[realtime]] entry must be a table")
        notify_channel = _req_str(r, "notify_channel", "realtime")
        if not notify_channel.startswith(channel_prefix):
            raise ManifestError(
                f"realtime.notify_channel {notify_channel!r} must start with "
                f"{channel_prefix!r}"
            )
        realtime.append(
            RealtimeDecl(
                notify_channel=notify_channel,
                realtime_channel=_req_str(r, "realtime_channel", "realtime"),
                snapshot=_opt_str(r, "snapshot", "realtime"),
            )
        )

    media_libraries_raw = data.get("media_libraries", [])
    if not isinstance(media_libraries_raw, list):
        raise ManifestError("[[media_libraries]] must be an array of tables")
    media_libraries: list[MediaLibraryDecl] = []
    seen_lib_ids: set[str] = set()
    for ml in media_libraries_raw:
        if not isinstance(ml, dict):
            raise ManifestError("each [[media_libraries]] entry must be a table")
        ml_id = _req_str(ml, "id", "media_libraries")
        if not MEDIA_LIBRARY_ID_RE.match(ml_id):
            raise ManifestError(
                f"media_libraries.id {ml_id!r} must match ^[a-z][a-z0-9_]{{0,31}}$"
            )
        if ml_id in seen_lib_ids:
            raise ManifestError(
                f"media_libraries.id {ml_id!r} is declared more than once "
                f"(must be unique per plugin)"
            )
        seen_lib_ids.add(ml_id)
        label = _req_str(ml, "label", f"media_libraries.{ml_id}")
        base = _req_str(ml, "base", f"media_libraries.{ml_id}")
        if base not in MEDIA_LIBRARY_BASES:
            raise ManifestError(
                f"media_libraries.{ml_id}.base {base!r} must be one of "
                f"{sorted(MEDIA_LIBRARY_BASES)}"
            )
        path = _req_str(ml, "path", f"media_libraries.{ml_id}")
        separator = _opt_str(ml, "separator", f"media_libraries.{ml_id}")
        read_only = ml.get("read_only", True)
        if not isinstance(read_only, bool):
            raise ManifestError(
                f"media_libraries.{ml_id}.read_only must be a boolean"
            )
        extensions = _str_list(ml, "extensions", f"media_libraries.{ml_id}")
        media_libraries.append(
            MediaLibraryDecl(
                id=ml_id,
                label=label,
                base=base,
                path=path,
                icon=_opt_str(ml, "icon", f"media_libraries.{ml_id}") or "puzzle",
                separator=separator,
                read_only=read_only,
                extensions=extensions,
            )
        )

    satellite_raw = data.get("satellite")
    satellite: SatelliteDecl | None = None
    if satellite_raw is not None:
        if not isinstance(satellite_raw, dict):
            raise ManifestError("[satellite] must be a table")
        apt_packages = _str_list(satellite_raw, "apt_packages", "satellite")
        for pkg_name_ in apt_packages:
            if not _APT_PKG_RE.match(pkg_name_):
                raise ManifestError(
                    f"satellite.apt_packages entry {pkg_name_!r} is not a valid "
                    f"Debian package name"
                )
        sat_pips = _str_list(satellite_raw, "pip_requirements", "satellite")
        for r in sat_pips:
            if not _PINNED_REQ_RE.match(r):
                raise ManifestError(
                    f"satellite.pip_requirements entry {r!r} must be an exact "
                    f"pin (name==version)"
                )
        sat_lock = _opt_str(satellite_raw, "pip_lockfile", "satellite")
        if sat_pips and not sat_lock:
            raise ManifestError(
                "satellite.pip_requirements declared without satellite."
                "pip_lockfile (hashed lockfile required, like [requirements])"
            )
        files_dir = _opt_str(satellite_raw, "files_dir", "satellite")
        post_install = _opt_str(satellite_raw, "post_install", "satellite")
        _check_plugin_path(sat_lock, "satellite.pip_lockfile")
        _check_plugin_path(files_dir, "satellite.files_dir")
        _check_plugin_path(post_install, "satellite.post_install")
        max_mb = satellite_raw.get("max_payload_mb", 64)
        if not isinstance(max_mb, int) or isinstance(max_mb, bool) or max_mb < 1:
            raise ManifestError("satellite.max_payload_mb must be a positive integer")
        # Root-on-satellite honesty contract: installing system packages or
        # running a post_install script is arbitrary root code on every
        # satellite — the plugin must say so, loudly.
        if (apt_packages or post_install) and not permissions.get("satellite_root"):
            raise ManifestError(
                "satellite.apt_packages / satellite.post_install require "
                "permissions.satellite_root = true"
            )
        if permissions.get("satellite_root") and not warnings:
            raise ManifestError(
                "permissions.satellite_root requires at least one "
                "permissions.warnings entry explaining what runs on satellites"
            )
        if not (apt_packages or sat_pips or files_dir or post_install):
            raise ManifestError(
                "[satellite] is present but declares nothing — remove the "
                "table or declare a payload"
            )
        satellite = SatelliteDecl(
            apt_packages=apt_packages,
            pip_requirements=sat_pips,
            pip_lockfile=sat_lock,
            files_dir=files_dir,
            post_install=post_install,
            max_payload_mb=max_mb,
        )

    containers = _parse_containers(data.get("containers", []), warnings)
    isolated = _parse_isolated(data.get("isolated"), slug)
    if permissions.get("friend_houses"):
        # Friend bytes are decoded only out of process (owner decision
        # 2026-11-23: required for friend_houses plugins from 1.5.0).
        if isolated is None:
            raise ManifestError(
                "permissions.friend_houses requires an [isolated] decoder: what "
                "friend houses send is decoded only in the plugin's decode-only "
                "container (docs/PLUGIN_DEVELOPMENT.md, \"[isolated]\")"
            )
        if not warnings:
            raise ManifestError(
                "permissions.friend_houses requires at least one "
                "permissions.warnings entry saying what the plugin exchanges "
                "with friend houses"
            )

    uninstall = _parse_uninstall(data.get("uninstall"))

    android = data.get("android", {})
    if not isinstance(android, dict):
        raise ManifestError("[android] must be a table")
    android_caps = _str_list(android, "capabilities", "android")

    assets = data.get("assets", {})
    if not isinstance(assets, dict):
        raise ManifestError("[assets] must be a table")
    migrations_dir = assets.get("migrations_dir", "migrations")
    sounds_dir = assets.get("sounds_dir", "sounds")
    if not isinstance(migrations_dir, str) or not isinstance(sounds_dir, str):
        raise ManifestError("assets.migrations_dir / assets.sounds_dir must be strings")
    _check_plugin_path(migrations_dir, "assets.migrations_dir")
    _check_plugin_path(sounds_dir, "assets.sounds_dir")

    return PluginManifest(
        slug=slug,
        name=name,
        version=version,
        publisher=publisher,
        license=license_,
        description=description,
        domovoi_api=domovoi_api,
        homepage=homepage,
        help=help_file,
        accent=plugin.get("accent"),
        accent_dark=plugin.get("accent_dark"),
        entry_core=entry_core,
        entry_web=entry_web,
        provides=provides,
        consumes=consumes,
        consumes_optional=consumes_optional,
        python_requirements=python_reqs,
        lockfile=lockfile,
        system_requirements=tuple(system),
        handlers=tuple(handlers),
        workers=tuple(workers),
        env_prefix=env_prefix,
        permissions=permissions,
        warnings=warnings,
        web_scripts=web_scripts,
        web_pages=tuple(web_pages),
        player_sources=player_sources,
        home_cards=home_cards,
        realtime=tuple(realtime),
        media_libraries=tuple(media_libraries),
        satellite=satellite,
        containers=containers,
        isolated=isolated,
        uninstall=uninstall,
        android_capabilities=android_caps,
        migrations_dir=migrations_dir,
        sounds_dir=sounds_dir,
        ai=ai,
        raw=data,
    )


# [[containers]] (SDK 1.5): id charset, and the image reference shape.
CONTAINER_ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}\Z")
_IMAGE_REF_RE = re.compile(
    r"^[a-z0-9][A-Za-z0-9._/:-]{0,254}(@sha256:[0-9a-f]{64})?\Z"
)


def _parse_containers(raw: Any, warnings: tuple[str, ...]) -> tuple[ContainerDecl, ...]:
    """``[[containers]]``: each Docker container the plugin runs. A plugin
    that runs none leaves the table out; one that runs containers and
    declares none still loads, and simply isn't watched."""
    from domovoi.container_guard.model import (
        ALLOWANCES,
        CONTAINER_NAME_RE,
        RESERVED_CONTAINER_NAMES,
        RESERVED_CONTAINER_PREFIXES,
    )

    if not isinstance(raw, list):
        raise ManifestError("[[containers]] must be an array of tables")
    out: list[ContainerDecl] = []
    ids: set[str] = set()
    names: set[str] = set()
    for c in raw:
        if not isinstance(c, dict):
            raise ManifestError("each [[containers]] entry must be a table")
        cid = _req_str(c, "id", "containers")
        if not CONTAINER_ID_RE.match(cid):
            raise ManifestError(
                f"containers.id {cid!r} must match ^[a-z][a-z0-9_]{{0,31}}$"
            )
        if cid in ids:
            raise ManifestError(f"containers.id {cid!r} is declared more than once")
        ids.add(cid)
        name = _req_str(c, "name", f"containers.{cid}")
        if not CONTAINER_NAME_RE.match(name):
            raise ManifestError(
                f"containers.{cid}.name {name!r} is not a Docker container name"
            )
        if name in RESERVED_CONTAINER_NAMES or name.startswith(RESERVED_CONTAINER_PREFIXES):
            raise ManifestError(
                f"containers.{cid}.name {name!r} is a name the Domovoi core's own "
                f"containers use; pick another"
            )
        if name in names:
            raise ManifestError(f"containers.{cid}.name {name!r} is declared more than once")
        names.add(name)
        image = _req_str(c, "image", f"containers.{cid}")
        if not _IMAGE_REF_RE.match(image):
            raise ManifestError(
                f"containers.{cid}.image {image!r} is not an image reference "
                f"(repo[:tag], optionally pinned with @sha256:<64 hex>)"
            )
        required = c.get("required", True)
        if not isinstance(required, bool):
            raise ManifestError(f"containers.{cid}.required must be a boolean")
        label = c.get("label", "")
        if not isinstance(label, str) or len(label) > 80:
            raise ManifestError(f"containers.{cid}.label must be a string of at most 80 characters")
        allow = _str_list(c, "allow", f"containers.{cid}")
        unknown = sorted(set(allow) - ALLOWANCES)
        if unknown:
            raise ManifestError(
                f"containers.{cid}.allow names {unknown}; allowed values are "
                f"{sorted(ALLOWANCES)}"
            )
        if allow and not warnings:
            raise ManifestError(
                f"containers.{cid}.allow lets the container run {sorted(allow)}, "
                f"which requires at least one permissions.warnings entry "
                f"explaining why"
            )
        out.append(
            ContainerDecl(
                id=cid, name=name, image=image, required=required,
                label=label.strip(), allow=tuple(sorted(set(allow))),
            )
        )
    return tuple(out)


# [isolated] (core 1.5.0): the decoder reference, and the Debian packages
# a decode-only image may add, with the top-level modules each provides
# (the import check in validate_plugin_dir). Nothing else is installed:
# no pip, no other apt package.
ISOLATED_DECODER_RE = re.compile(
    r"^(domovoi_isolated_[a-z][a-z0-9_]{1,31})((?:\.[a-z_][a-z0-9_]{0,63}){1,4}):([A-Za-z_][A-Za-z0-9_]{0,63})\Z"
)


def isolated_package_name(slug: str) -> str:
    """The decoder's own top-level package (``[isolated]``, core 1.5.0)."""
    return f"domovoi_isolated_{slug}"
ISOLATED_DEBIAN_ALLOWLIST: dict[str, tuple[str, ...]] = {
    "python3-pil": ("PIL",),
    "python3-msgpack": ("msgpack",),
    "python3-cbor2": ("cbor2",),
}


def _parse_isolated(raw: Any, slug: str) -> IsolatedDecl | None:
    """``[isolated]``: the plugin's decode-only decoder."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ManifestError("[isolated] must be a table")
    unknown = sorted(set(raw) - {"decoder", "debian"})
    if unknown:
        raise ManifestError(f"[isolated] has unknown keys {unknown}; allowed: decoder, debian")
    decoder = _req_str(raw, "decoder", "isolated", max_len=200)
    m = ISOLATED_DECODER_RE.match(decoder)
    if not m or m.group(1) != isolated_package_name(slug):
        raise ManifestError(
            f"isolated.decoder {decoder!r} must be "
            f"'{isolated_package_name(slug)}.<module>:<function>': a function in "
            f"the decoder's own top-level package, beside the plugin's package "
            f"(only that package is copied into the container, and importing it "
            f"never runs the plugin's own code)"
        )
    debian = _str_list(raw, "debian", "isolated")
    bad = sorted(set(debian) - set(ISOLATED_DEBIAN_ALLOWLIST))
    if bad:
        raise ManifestError(
            f"isolated.debian names {bad}; a decode-only container may add only "
            f"{sorted(ISOLATED_DEBIAN_ALLOWLIST)}"
        )
    if len(set(debian)) != len(debian):
        raise ManifestError("isolated.debian lists a package more than once")
    return IsolatedDecl(decoder=decoder, debian=tuple(sorted(debian)))


_ROOM_PLAY_CHARS = re.compile(r"/[A-Za-z0-9_.~{}/-]*")


def _home_cards(raw: object) -> tuple[HomeCardDecl, ...]:
    """``[[web.home_cards]]`` (SDK 1.15): id, title, component, default_on, order."""
    if not isinstance(raw, list):
        raise ManifestError("[[web.home_cards]] must be an array of tables")
    cards: list[HomeCardDecl] = []
    for c in raw:
        if not isinstance(c, dict):
            raise ManifestError("each [[web.home_cards]] entry must be a table")
        cid = _req_str(c, "id", "web.home_cards")
        if not HOME_CARD_ID_RE.match(cid):
            raise ManifestError(
                "web.home_cards.id must be lowercase letters, digits, '_' and '-' "
                "(1-40 characters, starting with a letter or digit)"
            )
        if any(x.id == cid for x in cards):
            raise ManifestError(f"web.home_cards.id {cid!r} is declared twice")
        title = _req_str(c, "title", "web.home_cards")
        if len(title) > 60:
            raise ManifestError("web.home_cards.title must be at most 60 characters")
        component = _req_str(c, "component", "web.home_cards")
        if not HOME_CARD_COMPONENT_RE.match(component):
            raise ManifestError(
                "web.home_cards.component must be a plain name (letters, digits, '_' or '$')"
            )
        default_on = c.get("default_on", True)
        if not isinstance(default_on, bool):
            raise ManifestError("web.home_cards.default_on must be true or false")
        order = c.get("order", 50)
        if not isinstance(order, int) or isinstance(order, bool):
            raise ManifestError("web.home_cards.order must be an integer")
        cards.append(HomeCardDecl(cid, title, component, default_on, order))
    return tuple(cards)


def _room_play_template(source: dict, slug: str) -> str | None:
    """``[[web.player_sources]].room_play_template`` (SDK 1.10): one of the
    plugin's OWN dashboard routes with an ``{id}`` in it. The browser
    player POSTs a room to it with the household's credentials, so it may
    not point anywhere else."""
    val = _opt_str(source, "room_play_template", "web.player_sources")
    if val is None:
        return None
    prefix = f"/api/plugins/{slug}/"
    # PLG-13 (round 6): a literal ".." was the only thing refused, and a
    # browser treats %2e%2e as a dot segment too, so
    # /api/plugins/<slug>/%2e%2e/%2e%2e/auth/logout#{id} named any dashboard
    # route. Now only plain path characters (no %, #, ?, backslash), and
    # no "." or ".." segment at all: what the browser resolves is what is
    # written here, and it stays under the plugin's own prefix.
    segments = val[len(prefix):].split("/") if val.startswith(prefix) else []
    if (
        not val.startswith(prefix) or "{id}" not in val
        or not _ROOM_PLAY_CHARS.fullmatch(val)
        or any(seg in (".", "..") for seg in segments)
    ):
        raise ManifestError(
            f"web.player_sources.room_play_template must be one of the "
            f"plugin's own routes ({prefix}...) containing {{id}}"
        )
    return val


def _bad_table(where: str) -> bool:
    raise ManifestError(f"each [[{where}]] entry must be a table")


def parse_manifest_dir(root: Path) -> PluginManifest:
    """Parse + fully validate a plugin DIRECTORY: manifest + layout."""
    manifest_path = root / "domovoi-plugin.toml"
    if not manifest_path.is_file():
        raise ManifestError(f"no domovoi-plugin.toml at {root}")
    manifest = parse_manifest(manifest_path.read_text(encoding="utf-8"))
    errors = validate_plugin_dir(root, manifest)
    if errors:
        raise ManifestError("; ".join(errors))
    return manifest


# ─── directory-level validation ─────────────────────────────────────────────

def validate_plugin_dir(
    root: Path, manifest: PluginManifest, *, modules: bool = True
) -> list[str]:
    """Layout checks (§3.2 step 4): package dir is exactly
    ``domovoi_plugin_<slug>``, entry-point files exist, migration files
    match the filename lint and form a gapless V001.. sequence, declared
    lockfile exists. Returns a list of error strings (empty = OK)."""
    errors: list[str] = []
    pkg = root / manifest.package_name
    if not pkg.is_dir():
        errors.append(f"missing required package dir {manifest.package_name}/")
    else:
        if not (pkg / "__init__.py").is_file():
            errors.append(f"{manifest.package_name}/__init__.py missing")
        if not (pkg / "core.py").is_file():
            errors.append(
                f"core entry module {manifest.package_name}/core.py missing"
            )
        if manifest.entry_web and not (pkg / "web.py").is_file():
            errors.append(
                f"web entry module {manifest.package_name}/web.py declared "
                f"but missing"
            )
    # Stray extra top-level python packages would collide on sys.path. The
    # one exception is an [isolated] decoder's own package, named for the
    # slug (core 1.5.0).
    allowed_pkgs = {manifest.package_name}
    if manifest.isolated is not None:
        allowed_pkgs.add(manifest.isolated.package)
    for child in root.iterdir() if root.is_dir() else ():
        if (
            child.is_dir()
            and (child / "__init__.py").is_file()
            and child.name not in allowed_pkgs
        ):
            errors.append(
                f"unexpected top-level python package {child.name}/ — the only "
                f"package allowed at the plugin root is {manifest.package_name}/"
                + (f" (and the decoder's {manifest.isolated.package}/)" if manifest.isolated else "")
            )
    if modules:   # off for `domovoi plugin dev` / `pack` (a working copy)
        errors.extend(top_level_module_errors(root))
    errors.extend(plugin_path_errors(root, manifest))

    migrations = root / manifest.migrations_dir
    if migrations.is_dir():
        versions: list[int] = []
        for f in sorted(migrations.iterdir()):
            if f.is_symlink() or not f.is_file():
                errors.append(f"migrations/{f.name} is not a regular file")
                continue
            m = MIGRATION_FILE_RE.match(f.name)
            if not m:
                errors.append(
                    f"migration filename {f.name!r} must match V###__name.sql"
                )
                continue
            versions.append(int(m.group(1)))
        versions.sort()
        if versions and versions != list(range(1, len(versions) + 1)):
            errors.append(
                f"migration versions must be gapless from V001 — found "
                f"{['V%03d' % v for v in versions]}"
            )

    if manifest.python_requirements:
        lock = root / (manifest.lockfile or "requirements.lock")
        if not lock.is_file():
            errors.append(
                f"requirements.python declared but lockfile {lock.name!r} is "
                f"missing (pip-compile --generate-hashes output required)"
            )
        else:
            lock_text = lock.read_text(encoding="utf-8", errors="replace")
            if "--hash=" not in lock_text:
                errors.append(
                    f"lockfile {lock.name!r} carries no --hash= entries — "
                    f"install runs pip with --require-hashes and would reject "
                    f"every dist"
                )
            # Every direct dep must appear in the lockfile at the same
            # version. The lockfile is PARSED (each line an exact pin, or
            # the file is refused) — never substring-matched, so a name
            # that merely appears inside another line cannot satisfy this.
            try:
                pinned = {
                    (r.key, r.version.lower()) for r in parse_lockfile(lock_text)
                }
            except LockfileError as e:
                errors.append(f"lockfile {lock.name!r}: {e}")
            else:
                for req in manifest.python_requirements:
                    name = req.split("[")[0].split("==")[0]
                    ver = req.split("==", 1)[1].lower()
                    if (normalize_name(name), ver) not in pinned:
                        errors.append(
                            f"direct requirement {req!r} not found at that "
                            f"version in {lock.name}"
                        )

    if manifest.help:
        hp = root / manifest.help
        if not hp.is_file() or not _inside(root, hp):
            errors.append(f"plugin.help {manifest.help!r} is missing or outside the plugin root")
        else:
            data = hp.read_bytes()
            if len(data) > HELP_FILE_MAX_BYTES:
                errors.append(
                    f"plugin.help {manifest.help!r} is {len(data)} bytes, over the "
                    f"{HELP_FILE_MAX_BYTES}-byte cap (keep it short: the manual has the rest)"
                )
            else:
                try:
                    data.decode("utf-8")
                except UnicodeDecodeError:
                    errors.append(f"plugin.help {manifest.help!r} is not UTF-8 text")

    sat = manifest.satellite
    if sat is not None:
        if sat.files_dir:
            fd = root / sat.files_dir
            if not fd.is_dir() or not _inside(root, fd):
                errors.append(
                    f"satellite.files_dir {sat.files_dir!r} missing or outside "
                    f"the plugin root"
                )
            else:
                total = 0
                for f in fd.rglob("*"):
                    if f.is_symlink():
                        errors.append(
                            f"satellite.files_dir contains a symlink "
                            f"({f.relative_to(root)}) — not allowed"
                        )
                        break
                    if f.is_file():
                        total += f.stat().st_size
                if total > sat.max_payload_mb * 1024 * 1024:
                    errors.append(
                        f"satellite.files_dir is {total // (1024 * 1024)} MiB — "
                        f"over the {sat.max_payload_mb} MiB payload cap"
                    )
        if sat.post_install:
            ps = root / sat.post_install
            if not ps.is_file() or not _inside(root, ps):
                errors.append(
                    f"satellite.post_install {sat.post_install!r} missing or "
                    f"outside the plugin root"
                )
            else:
                head = ps.read_text(encoding="utf-8", errors="replace")[:2]
                if head != "#!":
                    errors.append(
                        f"satellite.post_install {sat.post_install!r} must "
                        f"start with a shebang"
                    )
        if sat.pip_requirements:
            slock = root / (sat.pip_lockfile or "")
            if not sat.pip_lockfile or not slock.is_file():
                errors.append(
                    f"satellite.pip_lockfile {sat.pip_lockfile!r} is missing"
                )
            elif "--hash=" not in slock.read_text(encoding="utf-8", errors="replace"):
                errors.append(
                    f"satellite.pip_lockfile {sat.pip_lockfile!r} carries no "
                    f"--hash= entries"
                )
    if manifest.isolated is not None:
        errors.extend(isolated_dir_problems(root, manifest))
    return errors


# The decode-only image (domovoi/plugins_runtime/isolated.py) holds at most
# this much of the plugin: its decoder package's .py files.
ISOLATED_MAX_FILES = 200
ISOLATED_MAX_BYTES = 2 * 1024 * 1024


def isolated_sources(root: Path, manifest: PluginManifest) -> tuple[list[tuple[str, Path]], list[str]]:
    """``([(relative name, path)], problems)``: the ``.py`` files of the
    ``[isolated]`` decoder's top-level package, sorted, that go into the
    image. The package is Python only: a symlink, any other file, files
    past the caps and anything outside the package are problems, never
    copied (``__pycache__`` folders are skipped)."""
    assert manifest.isolated is not None
    pkg = manifest.isolated.package
    base = root / pkg
    problems: list[str] = []
    out: list[tuple[str, Path]] = []
    if base.is_symlink() or not base.is_dir() or not (base / "__init__.py").is_file():
        return [], [f"isolated.decoder: {pkg}/ must be a package (a folder with __init__.py)"]
    total = 0
    for path in sorted(base.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if "__pycache__" in path.relative_to(base).parts:
            continue
        if path.is_symlink():
            problems.append(f"isolated: {rel} is a symlink; the decoder's files must be plain files")
            continue
        if path.is_dir():
            continue
        if not path.is_file() or path.suffix != ".py":
            problems.append(f"isolated: {rel} is not a .py file; the decoder's package is Python only")
            continue
        if not _inside(base, path):
            problems.append(f"isolated: {rel} is outside {pkg}/")
            continue
        total += path.stat().st_size
        out.append((rel, path))
    if len(out) > ISOLATED_MAX_FILES:
        problems.append(f"isolated: {pkg}/ has {len(out)} .py files; at most {ISOLATED_MAX_FILES}")
    if total > ISOLATED_MAX_BYTES:
        problems.append(f"isolated: {pkg}/ holds {total} bytes of code; at most {ISOLATED_MAX_BYTES}")
    module_file = root / Path(*manifest.isolated.module.split("."))
    if not (module_file.with_suffix(".py").is_file() or (module_file / "__init__.py").is_file()):
        problems.append(f"isolated.decoder: module {manifest.isolated.module} is missing")
    return out, problems


def isolated_dir_problems(root: Path, manifest: PluginManifest) -> list[str]:
    """The ``[isolated]`` package's layout and imports. It runs in a
    container with only Python's standard library and the declared Debian
    packages, so it may import nothing else: not Domovoi, not the plugin's
    in-process package, not a pip requirement."""
    import sys

    assert manifest.isolated is not None
    files, problems = isolated_sources(root, manifest)
    own = manifest.isolated.package
    allowed = set(sys.stdlib_module_names)
    for pkg_name in manifest.isolated.debian:
        allowed.update(ISOLATED_DEBIAN_ALLOWLIST.get(pkg_name, ()))
    for rel, path in files:
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
        except (SyntaxError, UnicodeDecodeError, ValueError) as e:
            problems.append(f"isolated: {rel} does not parse: {e}")
            continue
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    # Relative: fine while it stays inside the package.
                    if node.level > len(rel.split("/")) - 1:
                        problems.append(
                            f"isolated: {rel} imports from outside its package "
                            f"({'.' * node.level}{node.module or ''})"
                        )
                    continue
                names = [node.module or ""]
            for name in names:
                if name == own or name.startswith(own + "."):
                    continue
                if name.split(".")[0] in allowed:
                    continue
                problems.append(
                    f"isolated: {rel} imports {name!r}; the decoder may import only the "
                    f"standard library, its own package and isolated.debian packages"
                )
    return problems


def top_level_module_files(root: Path) -> list[str]:
    """The importable files at ``root``'s top level (``json.py``,
    ``yaml.pyd``, ``ssl.cpython-312-x86_64-linux-gnu.so``, a bare
    ``.pyc``), sorted. See :func:`top_level_module_errors`."""
    import importlib.machinery

    # This platform's suffixes, plus every platform's: a zip is checked on
    # whatever the house runs.
    suffixes = tuple(importlib.machinery.all_suffixes()) + (".pyw", ".pyc", ".pyd", ".so")
    if not root.is_dir():
        return []
    return [
        child.name for child in sorted(root.iterdir())
        if child.name.lower().endswith(suffixes) and not child.is_dir()
    ]


def top_level_module_errors(root: Path) -> list[str]:
    """The plugin folder goes first on ``sys.path`` in both processes, so
    an importable file at its top level would shadow the module of that
    name, the standard library's or a dependency's, for the whole process
    (PLG-5). A plugin's code lives in its package; the top level may hold
    no module file at all. (Extra top-level packages are refused by
    :func:`validate_plugin_dir`.)"""
    return [
        f"top-level module file {name} — the plugin folder is on the "
        f"import path, so it would shadow any module named "
        f"{name.split('.')[0]!r}; move it into the plugin's package"
        for name in top_level_module_files(root)
    ]


def plugin_path_errors(root: Path, manifest: PluginManifest) -> list[str]:
    """Every path the manifest names resolves inside ``root``: the parse
    already refuses absolute paths and ``..`` (:func:`plugin_path_problem`);
    this catches a symlink that leads out (PLG-5). A path that doesn't
    exist is left to the checks that need it."""
    named: list[tuple[str, str | None]] = [
        ("requirements.lockfile", manifest.lockfile),
        ("assets.migrations_dir", manifest.migrations_dir),
        ("assets.sounds_dir", manifest.sounds_dir),
    ]
    if manifest.satellite is not None:
        named += [
            ("satellite.pip_lockfile", manifest.satellite.pip_lockfile),
            ("satellite.files_dir", manifest.satellite.files_dir),
            ("satellite.post_install", manifest.satellite.post_install),
        ]
    errors: list[str] = []
    for where, value in named:
        if not value:
            continue
        problem = plugin_path_problem(value)
        if problem:
            errors.append(f"{where} {value!r} {problem}")
            continue
        p = root / value
        if (p.exists() or p.is_symlink()) and not _inside(root, p):
            errors.append(f"{where} {value!r} leads outside the plugin folder")
    return errors


def load_layout_problems(
    root: Path, manifest: PluginManifest, *, modules: bool = True
) -> list[str]:
    """What the loader checks before it puts ``root`` on ``sys.path``,
    at every load: every manifest path inside the folder and, with
    ``modules`` (not for a dev registration), no top-level module file
    (PLG-5). Cheap: one directory listing and a few ``resolve`` calls."""
    shadowing = top_level_module_errors(root) if modules else []
    return shadowing + plugin_path_errors(root, manifest)


def _inside(root: Path, p: Path) -> bool:
    try:
        p.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


# ─── §3.2 step 5 — web-entry import hygiene (AST tripwire) ─────────────────

def check_web_import_hygiene(root: Path, manifest: PluginManifest) -> list[str]:
    """AST-walk ``web.py`` and every plugin-internal module it imports;
    reject any import resolving to ``domovoi.*`` outside ``domovoi.webkit``,
    or to the plugin's core entry module. This is a TRIPWIRE (design §5.1)
    — the web process's runtime meta_path guard is the real enforcement."""
    if not manifest.entry_web:
        return []
    pkg_name = manifest.package_name
    pkg_dir = root / pkg_name
    errors: list[str] = []
    seen: set[str] = set()
    queue: list[str] = ["web"]

    def module_path(rel_mod: str) -> Path | None:
        parts = rel_mod.split(".")
        as_file = pkg_dir.joinpath(*parts).with_suffix(".py")
        if as_file.is_file():
            return as_file
        as_pkg = pkg_dir.joinpath(*parts, "__init__.py")
        if as_pkg.is_file():
            return as_pkg
        return None

    while queue:
        rel_mod = queue.pop()
        if rel_mod in seen:
            continue
        seen.add(rel_mod)
        path = module_path(rel_mod)
        if path is None:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError as e:
            errors.append(f"{pkg_name}.{rel_mod}: syntax error: {e}")
            continue
        for node in ast.walk(tree):
            targets: list[str] = []
            if isinstance(node, ast.Import):
                targets = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                targets = [node.module]
                if node.module == pkg_name:
                    # `from domovoi_plugin_x import helpers` — the imported
                    # names may be submodules; walk them too.
                    targets += [f"{pkg_name}.{a.name}" for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level > 0:
                # relative import — plugin-internal; walk it too.
                base = rel_mod.split(".")[: -node.level] if node.level <= rel_mod.count(".") + 1 else []
                mod = ".".join(base + ([node.module] if node.module else []))
                if mod:
                    queue.append(mod)
                continue
            for target in targets:
                if target == "domovoi.webkit" or target.startswith("domovoi.webkit."):
                    continue
                if target == "domovoi" or target.startswith("domovoi."):
                    errors.append(
                        f"{pkg_name}.{rel_mod} imports {target!r} — web entry "
                        f"modules may import only domovoi.webkit, stdlib, and "
                        f"declared requirements (design §3.2 step 5)"
                    )
                elif target == f"{pkg_name}.core" or target.startswith(
                    f"{pkg_name}.core."
                ):
                    errors.append(
                        f"{pkg_name}.{rel_mod} imports the core entry module "
                        f"{target!r} — web.py must not transitively import core.py"
                    )
                elif target == pkg_name:
                    queue.append("__init__")
                elif target.startswith(f"{pkg_name}."):
                    queue.append(target.removeprefix(f"{pkg_name}."))
    return errors
