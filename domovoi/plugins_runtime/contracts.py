"""Install-time contract checks (design §13.2) — run at every load
(install step 13, enable, boot). Failure ⇒ ``load_error``, never a crash.

Checks:

1. Handler contract: ``name == tool_schema["name"]``; band in a
   plugin-usable range; unanchored greedy catch-all ⇒ band ≥ 900;
   ``requires_network != "no"`` ⇒ ``fallback_offline`` overridden;
   ``confirmation_kinds`` all ``<slug>.``-prefixed; ``choice_kinds`` a
   subset of them, with ``handle_choice_reply`` overridden; ``display`` present;
   ``offline_ok`` only set on degraded handlers' paths.
2. **Utterance-corpus collision test**: the core-owned corpus merged with
   every currently-enabled plugin's manifest-declared ``corpus`` phrases,
   routed through the merged registry dry-run — every utterance must
   still resolve to its owning handler.
3. Manifest/code drift: declared handlers/workers/startup hooks/
   capabilities ⊆ registered and vice versa; **value mismatches are hard
   failures naming both values** (code is authoritative).
4. Config FieldSpecs — validated at registration by
   :mod:`.config_bridge`; re-surfaced here as contract failures.
5. Import-time budget (< 10 s) + best-effort CUDA-init check.
6. Router auth audit — plugin routers mounted through the SDK are gated
   by construction (§4.11); anything mounted around it is warn-flagged.
   A route function may carry at most one tier marker: one wearing both
   ``@open_endpoint`` and ``@device_endpoint`` is a load failure, not a
   precedence puzzle; every route that is off the admin tier at runtime
   must be one the install preview's source walk lists on that tier; and
   every route must be one FastAPI runs the plugin gate for — a plain
   Starlette ``Route`` / ``Mount`` would mount with no gate at all. A
   websocket route must be a ``@device_endpoint`` FastAPI websocket route
   (the gate's websocket form is the device tier only). Each is a load failure
   (:func:`check_route_tiers`).
7. Web page routes: every ``[[web.pages]].route`` is a valid hash slug
   and collides with neither a core dashboard route nor another enabled
   plugin's page (F-026 — the shell resolves core-first, so a colliding
   page got a nav item that silently opened the core page).
8. Containers (SDK 1.5): every ``ctx.add_container`` id is a
   ``[[containers]]`` id in the manifest (the trust screen lists the
   manifest, so a container it doesn't name can't be watched), and no
   declared container name belongs to another enabled plugin.
"""

from __future__ import annotations

import inspect
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from domovoi.handlers.base import Handler, as_fast_path, registry_sort_key
from domovoi.plugins_runtime.manifest import (
    CORE_WEB_ROUTES,
    PLUGIN_BAND_MAX,
    PLUGIN_BAND_MIN,
    WEB_ROUTE_RE,
    PluginManifest,
    nav_icon_problem,
)

IMPORT_TIME_BUDGET_SEC = 10.0

# Core capability slugs (design §12) — always satisfy `consumes`.
CORE_CAPABILITY_SLUGS = frozenset(
    {
        "media-acquisition-queue",
        "event-bus",
        "playback",
        "library",
        "sessions",
        "realtime-notify",
        "canned-sounds",
    }
)

# The core-owned collision corpus (design §13.2 check 2): one canonical
# utterance per ordering guarantee. Kept in sync with the §4.2
# band table; test_router.py exercises the same phrases.
CORE_CORPUS: list[tuple[str, str]] = [
    ("i'm good", "dismiss"),
    ("i'm fine", "dismiss"),
    ("never mind", "dismiss"),
    ("false alarm", "dismiss"),
    ("i'm sarah", "voice_profile"),
    ("forget me", "voice_profile"),
    ("who am i", "voice_profile"),
    ("fix the wifi", "wifi"),
    ("what voices do you have", "voice"),
    ("switch to ryan", "voice"),
    ("remind me to feed the cat in 10 minutes", "reminder"),
    ("set a timer for 5 minutes", "timer"),
    ("what's 5 plus 3", "calculator"),
    ("what time is it", "clock"),
    ("say that again", "repeat"),
    ("double check that", "double_check"),
    ("are you sure", "double_check"),
    ("drop in on the kitchen", "dropin"),
    ("hang up", "dropin"),
    ("tell everyone dinner is ready", "intercom"),
    ("let's have a chat", "chat_mode"),
    ("remember that i like jazz", "memory"),
    ("my favorite team is the mariners", "memory"),
    ("homelab status", "homelab"),
    ("what's the news", "news"),
    ("any news about spacex", "news"),
    ("play the latest episode of the daily", "spoken_audio"),
    ("resume my book", "spoken_audio"),
    ("next chapter", "spoken_audio"),
    ("what am i listening to", "spoken_audio"),
    ("what's this podcast", "spoken_audio"),
    ("play my favorites", "playlist"),
    ("play the chill playlist", "playlist"),
    ("shuffle the chill playlist", "playlist"),
    ("make a new playlist called chill", "playlist"),
    # music_alias's anchored "also called" phrases (band 295) before
    # music's ^play catch-all; memory's "forget that X" leaves it a bare
    # "forget that name"
    ("when i say gramps i mean hearth ensemble", "music_alias"),
    ("forget that name", "music_alias"),
    ("what else is hearth ensemble called", "music_alias"),
    ("play the beatles", "music"),
    ("play creep by radiohead", "music"),
    ("pause", "music"),
    ("stop the music", "music"),
    ("skip this", "music"),
    # The headline now-playing phrase: spoken_audio (270) must not poach it
    # from music (300) — see SpokenAudioHandler._NOW_LISTENING_RE.
    ("what's playing", "music"),
    ("what is playing", "music"),
    ("find creep in my library", "library"),
    ("how many songs do i have", "library"),
    ("what did i add today", "library"),
]


class ContractError(RuntimeError):
    """One or more §13.2 contract checks failed."""

    def __init__(self, slug: str, errors: list[str], warnings: list[str] | None = None):
        self.slug = slug
        self.errors = errors
        self.warnings = warnings or []
        super().__init__(
            f"plugin {slug!r} failed {len(errors)} contract check(s): "
            + " | ".join(errors)
        )


@dataclass
class ContractReport:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    # Soft: the core entry module imported slowly. Never a failure (a busy
    # box at boot is not the plugin's fault); the loader shows it on the
    # plugin's card as a note while the plugin stays enabled.
    slow_import: str | None = None

    def ok(self) -> bool:
        return not self.errors


# ─── routing dry-run (shared with /v1/admin/route-dry-run later) ────────────

def dry_run_winner(transcript: str, handlers: list[Handler]) -> str | None:
    """Replicate the router's normalization + band-ordered fast-path scan
    WITHOUT dispatching. ``handlers`` must be band-sorted (the live
    registry list is)."""
    from domovoi.router import (
        first_fast_path,
        normalize_transcript,
        strip_leading_filler,
        strip_request_preamble,
    )

    t = strip_request_preamble(strip_leading_filler(normalize_transcript(transcript)), handlers)
    hit = first_fast_path(t, handlers)
    return hit[0].name if hit is not None else None


# ─── greedy-catch-all heuristic (§4.2 registration check) ───────────────────

_CAPTURE_ALL_RE = re.compile(r"\((?:\?P<[^>]+>)?\.\+\)?")
_LITERAL_WORD_RE = re.compile(r"[a-z][a-z']+", re.I)
_REGEX_SYNTAX_STRIP_RE = re.compile(
    r"\\[wsdbWSDB]|\(\?P<[^>]+>|\(\?:|[\^\$\(\)\[\]\{\}\|\?\*\+\\]|\d+,?\d*"
)


def is_greedy_unanchored(pattern: re.Pattern[str]) -> bool:
    """True when a fast-path regex contains an unanchored ``(.+)`` capture
    with fewer than two literal anchor words — the mechanical "prove you
    don't poach ``play X``" rule (§4.2): such a path needs band ≥ 900."""
    src = pattern.pattern
    if not _CAPTURE_ALL_RE.search(src):
        return False
    stripped = _REGEX_SYNTAX_STRIP_RE.sub(" ", src)
    words = _LITERAL_WORD_RE.findall(stripped)
    return len(words) < 2


# ─── the checks ─────────────────────────────────────────────────────────────

def check_handlers(
    slug: str, handlers: list[Handler], report: ContractReport
) -> None:
    prefix = f"{slug}."
    for h in handlers:
        name = getattr(h, "name", None)
        schema = getattr(h, "tool_schema", None) or {}
        if not name:
            report.errors.append("a registered handler has no name")
            continue
        if schema.get("name") != name:
            report.errors.append(
                f"handler {name!r}: tool_schema name {schema.get('name')!r} "
                f"!= Handler.name {name!r}"
            )
        band = getattr(h, "priority_band", None)
        if not isinstance(band, int):
            report.errors.append(f"handler {name!r}: priority_band missing")
        elif not (PLUGIN_BAND_MIN <= band <= PLUGIN_BAND_MAX):
            report.errors.append(
                f"handler {name!r}: band {band} outside the plugin-usable "
                f"ranges ({PLUGIN_BAND_MIN}-{PLUGIN_BAND_MAX})"
            )
        display = getattr(h, "display", None)
        if display is None:
            report.errors.append(f"handler {name!r}: display metadata missing")
        for kind in getattr(h, "confirmation_kinds", ()):
            if not kind.startswith(prefix):
                report.errors.append(
                    f"handler {name!r}: confirmation kind {kind!r} must be "
                    f"namespaced {prefix}<kind>"
                )
        choice = tuple(getattr(h, "choice_kinds", ()) or ())
        if choice:
            # SDK 1.10: a plugin's free-text question. Every reply to it
            # reaches handle_choice_reply first, so it must be one of the
            # handler's own (namespaced) kinds and have a reader.
            stray = [k for k in choice if k not in getattr(h, "confirmation_kinds", ())]
            if stray:
                report.errors.append(
                    f"handler {name!r}: choice_kinds {stray!r} are not in its "
                    f"confirmation_kinds"
                )
            if type(h).handle_choice_reply is Handler.handle_choice_reply:
                report.errors.append(
                    f"handler {name!r}: declares choice_kinds but does not "
                    f"override handle_choice_reply"
                )
        rn = getattr(h, "requires_network", "no")
        if rn != "no" and type(h).fallback_offline is Handler.fallback_offline:
            report.errors.append(
                f"handler {name!r}: requires_network={rn!r} but "
                f"fallback_offline() is not overridden (local-first contract)"
            )
        for entry in getattr(h, "fast_paths", []):
            fp = as_fast_path(entry)
            if inspect.ismethod(fp.method):
                report.errors.append(
                    f"handler {name!r}: fast path {fp.pattern.pattern!r} is "
                    f"bound to an instance — the router calls "
                    f"method(handler, m, ctx, session), so declare it as "
                    f"{type(h).__name__}.{fp.method.__name__} (F-V002)"
                )
            if fp.offline_ok is not None and rn != "degraded":
                report.errors.append(
                    f"handler {name!r}: fast path {fp.pattern.pattern!r} sets "
                    f"offline_ok but requires_network={rn!r} (only 'degraded' "
                    f"handlers may)"
                )
            if getattr(fp, "early_commit", None) is not None:
                # Only core tiers are checked against the prefix-hazard
                # corpus, so a plugin's is ignored (domovoi/early_commit.py).
                report.warnings.append(
                    f"handler {name!r}: fast path {fp.pattern.pattern!r} sets "
                    f"early_commit={fp.early_commit!r}, which is ignored on "
                    f"plugin fast paths: they never end a capture early"
                )
            if is_greedy_unanchored(fp.pattern) and (band or 0) < 900:
                report.errors.append(
                    f"handler {name!r}: fast path {fp.pattern.pattern!r} is an "
                    f"unanchored greedy catch-all — band must be >= 900, got "
                    f"{band}"
                )


def check_corpus_collisions(
    slug: str,
    plugin_handlers: list[Handler],
    merged_registry: list[Handler],
    foreign_corpus: list[tuple[str, str]],
    report: ContractReport,
) -> None:
    """Check 2 — the merged corpus must keep resolving to its owners with
    the candidate plugin's handlers in the registry."""
    plugin_names = {h.name for h in plugin_handlers}
    corpus = CORE_CORPUS + foreign_corpus
    handlers = sorted(merged_registry, key=registry_sort_key)
    for utterance, owner in corpus:
        winner = dry_run_winner(utterance, handlers)
        if winner != owner and (winner in plugin_names or owner in plugin_names):
            report.errors.append(
                f"utterance-corpus collision: {utterance!r} routes to "
                f"{winner!r} but belongs to {owner!r}"
            )
        elif winner != owner:
            # Pre-existing breakage this plugin didn't cause — surface it,
            # don't fail the newcomer's install for it.
            report.warnings.append(
                f"corpus phrase {utterance!r} resolves to {winner!r} (owner "
                f"{owner!r}) independently of plugin {slug!r}"
            )


def check_manifest_drift(
    slug: str,
    manifest: PluginManifest,
    handlers: list[Handler],
    worker_names: dict[str, str],
    hook_names: list[str],
    capability_names: list[str],
    report: ContractReport,
) -> None:
    """Check 3 — the manifest is a cross-checked declaration; code is
    authoritative and any VALUE mismatch is a hard failure naming both."""
    by_name = {h.name: h for h in handlers}

    for decl in manifest.handlers:
        h = by_name.get(decl.name)
        if h is None:
            report.errors.append(
                f"manifest declares handler {decl.name!r} but register() did "
                f"not register it"
            )
            continue
        if h.priority_band != decl.band:
            report.errors.append(
                f"handler {decl.name!r}: manifest says band={decl.band}, code "
                f"registers {h.priority_band}"
            )
        if h.requires_network != decl.requires_network:
            report.errors.append(
                f"handler {decl.name!r}: manifest says requires_network="
                f"{decl.requires_network!r}, code registers "
                f"{h.requires_network!r}"
            )
        if bool(getattr(h, "chat_exposed", False)) != decl.chat_exposed:
            report.errors.append(
                f"handler {decl.name!r}: manifest says chat_exposed="
                f"{decl.chat_exposed}, code registers "
                f"{bool(getattr(h, 'chat_exposed', False))}"
            )
        if bool(getattr(h, "needs_ai", False)) != decl.needs_ai:
            report.errors.append(
                f"handler {decl.name!r}: manifest says needs_ai="
                f"{decl.needs_ai}, code registers "
                f"{bool(getattr(h, 'needs_ai', False))}"
            )
        display = getattr(h, "display", None)
        if display is not None and decl.label and display.label != decl.label:
            report.errors.append(
                f"handler {decl.name!r}: manifest says label={decl.label!r}, "
                f"code registers {display.label!r}"
            )
    declared_handler_names = {d.name for d in manifest.handlers}
    for h in handlers:
        if h.name not in declared_handler_names:
            report.warnings.append(
                f"handler {h.name!r} registered but not declared in the "
                f"manifest [[handlers]] (declare it — the web process and "
                f"Android read display from the manifest JSONB)"
            )

    declared_workers = {d.name: d.kind for d in manifest.workers}
    code_workers = dict(worker_names)
    for hook in hook_names:
        code_workers.setdefault(hook, "startup")
    for wname, wkind in declared_workers.items():
        actual = code_workers.get(wname)
        if actual is None:
            report.errors.append(
                f"manifest declares worker {wname!r} (kind={wkind!r}) but "
                f"register() did not register it"
            )
        elif actual != wkind:
            report.errors.append(
                f"worker {wname!r}: manifest says kind={wkind!r}, code "
                f"registers {actual!r}"
            )
    for wname in code_workers:
        if wname not in declared_workers:
            report.warnings.append(
                f"worker {wname!r} registered but not declared in the "
                f"manifest [[workers]]"
            )

    registered_caps = set(capability_names)
    for cap in manifest.provides:
        if cap not in registered_caps:
            report.errors.append(
                f"manifest declares capability {cap!r} but register() never "
                f"registered it (nothing registers 'implicitly at first use' "
                f"— design §2.2)"
            )
    for cap in registered_caps:
        # A lookup source has its own SDK call (ctx.add_lookup_source) and
        # nothing consumes it by name: no manifest line is asked for, so a
        # plugin can register one on a 1.8 core and still load on older.
        if cap == "lookup-source":
            continue
        if cap not in manifest.provides:
            report.warnings.append(
                f"capability {cap!r} registered but not declared in the "
                f"manifest [capabilities].provides"
            )


def check_consumes(
    manifest: PluginManifest, report: ContractReport
) -> None:
    """Hard `consumes` requirements — install fails if unsatisfied; the
    error lists what IS available so a typo is spottable at a glance."""
    from domovoi.capabilities import CAPABILITIES

    available = set(CORE_CAPABILITY_SLUGS) | set(CAPABILITIES.names())
    for cap in manifest.consumes:
        if cap not in available:
            report.errors.append(
                f"consumes {cap!r} is not provided by core or any enabled "
                f"plugin — available: {sorted(available)}"
            )


def check_import_budget(
    slug: str,
    import_seconds: float,
    cuda_initialized: bool,
    report: ContractReport,
    import_cpu_seconds: float | None = None,
) -> None:
    """A slow import is SOFT (a warning + ``report.slow_import``): it is
    judged on CPU time when the loader measured it, so a box busy with
    other work does not count against the plugin. CUDA initialized at
    import stays a hard error."""
    judged = import_seconds if import_cpu_seconds is None else import_cpu_seconds
    if judged > IMPORT_TIME_BUDGET_SEC:
        msg = (
            f"loaded slowly: importing the core entry module took "
            f"{import_seconds:.1f}s"
        )
        if import_cpu_seconds is not None:
            msg += f" ({import_cpu_seconds:.1f}s of CPU)"
        msg += (
            f", budget {IMPORT_TIME_BUDGET_SEC:.0f}s — load heavy libraries "
            f"lazily inside worker/handler bodies (design §4.1)"
        )
        report.warnings.append(msg)
        report.slow_import = msg
    if cuda_initialized:
        report.errors.append(
            "importing the core entry module initialized CUDA — this breaks "
            "the Windows DLL bootstrap order (design §4.1); defer GPU work "
            "into handler/worker bodies"
        )


def web_route_collision_message(route: str, page: str) -> str:
    """The one sentence a colliding page fails with — shared with the
    web host, which drops such a page from the frontend manifest with
    the same words (a row written before this check existed)."""
    return (
        f"web page {page!r} uses route {route!r}, which is the dashboard's "
        f"core {route} page (#{route}) — the shell resolves core routes "
        f"first, so the page would never render; pick another route "
        f"(core routes: {', '.join(sorted(CORE_WEB_ROUTES))})"
    )


def check_web_routes(
    slug: str,
    manifest: PluginManifest,
    foreign_routes: list[tuple[str, str]],
    report: ContractReport,
) -> None:
    """Check 7 — ``[[web.pages]].route`` is a hash slug and unique
    across the core shell, this plugin and every other enabled plugin.
    ``foreign_routes`` is ``[(route, slug), ...]`` from the registry."""
    seen: dict[str, str] = {}
    for page in manifest.web_pages:
        route = page.route
        if not WEB_ROUTE_RE.match(route):
            report.errors.append(
                f"web page {page.page!r} route {route!r} is not a valid route — "
                f"it becomes the URL hash #{route}; use lowercase letters, "
                f"digits, '-' or '_' (up to 64 characters)"
            )
            continue
        if route in CORE_WEB_ROUTES:
            report.errors.append(web_route_collision_message(route, page.page))
        if route in seen:
            report.errors.append(
                f"web pages {seen[route]!r} and {page.page!r} both declare "
                f"route {route!r} — each page needs its own route"
            )
        seen[route] = page.page
        # Icons: a warning, not an error — a bad icon path costs the page its
        # icon (the dashboard shows the puzzle glyph), never the plugin.
        for key in ("nav_icon", "nav_icon_dark"):
            icon = getattr(page, key, None)
            problem = nav_icon_problem(icon) if icon is not None else None
            if problem:
                report.warnings.append(
                    f"web page {page.page!r} {key} {icon!r} {problem}; "
                    f"the dashboard ignores it"
                )
        if page.nav_icon_dark and not page.nav_icon:
            report.warnings.append(
                f"web page {page.page!r} has nav_icon_dark but no nav_icon; "
                f"the dark icon is used only beside a light one (nav_icon)"
            )
        for other_route, other_slug in foreign_routes:
            if other_route == route and other_slug != slug:
                report.errors.append(
                    f"web page {page.page!r} route {route!r} is already used "
                    f"by the enabled plugin {other_slug!r} — pick another route"
                )


def check_accent(manifest: PluginManifest, report: ContractReport) -> None:
    """``[plugin].accent`` / ``accent_dark`` (2026-10-17): a warning, never
    an error. A value that isn't a colour (or is core's amber) gets the
    default plugin accent; one that fails the contrast rules is moved until
    it passes. The warnings say which, and the colour the page gets."""
    from domovoi.plugins_runtime.accent import resolve_accent

    report.warnings.extend(resolve_accent(manifest.accent, manifest.accent_dark).warnings)


def check_route_tiers(
    routers: list[Any], report: ContractReport, package_dir: Path | None = None
) -> None:
    """Check 6 — every core route the plugin registered names at most one
    tier. ``@open_endpoint`` (no credential) and ``@device_endpoint`` (any
    paired device) on the same function contradict each other; the
    decorators already refuse to stack, so this catches markers copied
    across by a wrapper or set by hand.

    With ``package_dir`` (the loader always passes the plugin's package),
    every route that is off the admin tier at runtime must also be one
    the install preview's source walk lists on that tier
    (:func:`domovoi.webkit.unlisted_tier_routes`): a marker the trust
    screen could not see — set with ``setattr``, applied by a call instead
    of a decorator — fails the load instead of serving a route the admin
    was never shown. And a route FastAPI would mount without the gate
    dependency (a plain Starlette ``Route``, ``Mount`` or ``Host``) fails
    it too, as does a websocket route that is not a ``@device_endpoint``
    FastAPI websocket route (:func:`domovoi.webkit.refused_websocket_routes`
    — the gate's websocket form is the device tier only, SDK 1.11). Nested
    routers are walked (:func:`domovoi.webkit.iter_plugin_routes`). The
    web process refuses the same routes when it mounts them."""
    from domovoi.webkit import (
        WEBSOCKET_UNSUPPORTED,
        by_url_conflicts,
        refused_websocket_routes,
        tier_conflicts,
        ungated_routes,
        unlisted_tier_routes,
    )

    for conflict in tier_conflicts(routers):
        report.errors.append(
            f"route {conflict} carries both @open_endpoint and "
            f"@device_endpoint — pick one tier"
        )
    for misplaced in by_url_conflicts(routers):
        report.errors.append(
            f"route {misplaced} carries @device_endpoint(by_url=True) where it "
            "means nothing — only a device-tier GET route a page loads by URL "
            "may carry it"
        )
    for ws in refused_websocket_routes(routers):
        report.errors.append(
            f"route {ws}: {WEBSOCKET_UNSUPPORTED} (a socket takes the "
            "household device token at the handshake; for live dashboard "
            "updates alone, [[realtime]] channels in the manifest are enough)"
        )
    for ungated in ungated_routes(routers):
        report.errors.append(
            f"route {ungated}, which FastAPI mounts without the plugin gate "
            "(no auth tier, no 404 while disabled) — register it with the "
            "router's own decorators or add_api_route"
        )
    if package_dir is None:
        return
    for unlisted in unlisted_tier_routes(routers, package_dir):
        report.errors.append(
            f"route {unlisted}, but the install preview does not list it — "
            "put @device_endpoint / @open_endpoint directly on the route "
            "function (under the router decorator) so the trust screen shows it"
        )


FRIEND_HOUSES_OPEN_ROUTES = (
    "it holds permissions.friend_houses and has open routes (no sign-in at "
    "all): never let one reach friends() or send_mail; those belong on "
    "device-tier or admin routes (docs/PLUGIN_DEVELOPMENT.md, \"Apps with friends\")"
)


def friend_houses_open_routes(manifest: PluginManifest, open_routes: list[Any]) -> bool:
    """The trust screen's flag (review D13): a ``friend_houses`` plugin that
    also answers with no credential at all."""
    return bool(manifest.permissions.get("friend_houses")) and bool(open_routes)


def check_friend_houses_routes(
    manifest: PluginManifest, routers: list[Any], report: ContractReport
) -> None:
    """A warning, never an error: a ``friend_houses`` plugin with open
    routes (SDK 1.19). The trust screen flags the same."""
    if not manifest.permissions.get("friend_houses"):
        return
    from domovoi.webkit import endpoint_tier, iter_plugin_routes

    open_routes = [r for r in iter_plugin_routes(routers)
                   if endpoint_tier(getattr(r, "endpoint", None)) == "open"]
    if friend_houses_open_routes(manifest, open_routes):
        report.warnings.append(FRIEND_HOUSES_OPEN_ROUTES)


def check_containers(
    slug: str,
    manifest: PluginManifest,
    container_ids: list[str],
    foreign_names: list[tuple[str, str]],
    report: ContractReport,
) -> None:
    """Check 8 — ``ctx.add_container`` ids against ``[[containers]]``, and
    container names against every other enabled plugin's."""
    declared = {c.id for c in manifest.containers}
    for cid in container_ids:
        if cid not in declared:
            report.errors.append(
                f"register() added container {cid!r}, which the manifest's "
                f"[[containers]] does not declare (declare it: the install "
                f"trust screen lists the manifest)"
            )
    for decl in manifest.containers:
        for other_name, other_slug in foreign_names:
            if other_name == decl.name and other_slug != slug:
                report.errors.append(
                    f"container {decl.name!r} is already declared by the "
                    f"enabled plugin {other_slug!r} — pick another name"
                )


def check_uninstall_hook(
    manifest: PluginManifest, registered: bool, report: ContractReport
) -> None:
    """Check 9 (SDK 1.22) — ``ctx.on_uninstall`` against the manifest's
    ``[uninstall] hook``. They go together: the core finds a DISABLED
    plugin's hook through the manifest (it loads the plugin for cleanup
    only when the manifest says there is one), and the uninstall confirm's
    lines are allowed only with the hook. Either one without the other
    would make the confirm, or the cleanup, depend on whether the plugin
    happened to be enabled."""
    declared = bool(manifest.uninstall and manifest.uninstall.hook)
    if registered and not declared:
        report.errors.append(
            "register() called ctx.on_uninstall, but the manifest does not "
            "declare [uninstall] hook = true (declare it: a disabled plugin's "
            "cleanup is found through the manifest)"
        )
    elif declared and not registered:
        report.errors.append(
            "the manifest declares [uninstall] hook = true, but register() "
            "never called ctx.on_uninstall (the uninstall confirm would "
            "promise cleanup that never runs)"
        )


def run_contract_checks(
    *,
    slug: str,
    manifest: PluginManifest,
    handlers: list[Handler],
    merged_registry: list[Handler],
    worker_names: dict[str, str],
    hook_names: list[str],
    capability_names: list[str],
    foreign_corpus: list[tuple[str, str]] | None = None,
    foreign_web_routes: list[tuple[str, str]] | None = None,
    import_seconds: float = 0.0,
    import_cpu_seconds: float | None = None,
    cuda_initialized: bool = False,
    routers: list[Any] | None = None,
    package_dir: Path | None = None,
    container_ids: list[str] | None = None,
    foreign_container_names: list[tuple[str, str]] | None = None,
    uninstall_hook_registered: bool = False,
) -> ContractReport:
    """Run every §13.2 check; returns a report (caller raises
    :class:`ContractError` / sets ``load_error`` on ``errors``)."""
    report = ContractReport()
    check_handlers(slug, handlers, report)
    check_route_tiers(list(routers or []), report, package_dir)
    check_friend_houses_routes(manifest, list(routers or []), report)
    check_consumes(manifest, report)
    check_manifest_drift(
        slug, manifest, handlers, worker_names, hook_names,
        capability_names, report,
    )
    check_web_routes(slug, manifest, list(foreign_web_routes or []), report)
    check_accent(manifest, report)
    check_containers(
        slug, manifest, list(container_ids or []),
        list(foreign_container_names or []), report,
    )
    check_uninstall_hook(manifest, uninstall_hook_registered, report)
    # The plugin's own declared corpus phrases must route to their owning
    # handler too — "canonical utterances this handler must win" (§2.2).
    own_corpus = [
        (utterance, decl.name)
        for decl in manifest.handlers
        for utterance in decl.corpus
    ]
    check_corpus_collisions(
        slug, handlers, merged_registry,
        list(foreign_corpus or []) + own_corpus, report,
    )
    check_import_budget(
        slug, import_seconds, cuda_initialized, report, import_cpu_seconds
    )
    return report


def media_library_drift_warnings(
    manifest: PluginManifest, install_dir: str | None
) -> list[str]:
    """Optional §7.1 drift check for ``[[media_libraries]]`` — WARN (never
    fail) when a *static*-base root (``install_dir`` / ``data_dir`` /
    ``absolute``) does not exist at install time. ``config``- and
    ``music_dir``-based roots resolve at runtime from user config, so their
    absence is expected and not warned. Kept standalone (no signature change to
    :func:`run_contract_checks`) so installers/loaders can surface these as
    load warnings without importing the web-side resolver."""
    from pathlib import Path

    warnings: list[str] = []
    for decl in manifest.media_libraries:
        if decl.base == "install_dir":
            if not install_dir:
                continue
            root = Path(install_dir) / decl.path
        elif decl.base == "absolute":
            root = Path(decl.path).expanduser()
        elif decl.base == "data_dir":
            root = (
                Path.home() / ".domovoi" / "plugins" / "data" / manifest.slug / decl.path
            )
        else:
            # config / music_dir → resolved from user config at runtime.
            continue
        if not root.exists():
            warnings.append(
                f"media_libraries.{decl.id}: static {decl.base} root {str(root)!r} "
                f"does not exist yet (the library is skipped until it does)"
            )
    return warnings
