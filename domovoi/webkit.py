"""``domovoi.webkit`` — the ONLY ``domovoi.*`` module a plugin's web
entry may import (design §5.1/§5.2).

The web dashboard runs as a separate process (:6369) that must never
load core-runtime code (DLL-order-sensitive imports, single-process
state, worker machinery). Plugin ``web.py`` modules therefore get a
deliberately tiny surface:

* :func:`session_scope` / ``SessionLocal`` — the shared async-Postgres
  session factory (same DB both processes read).
* :class:`CoreClient` / :exc:`CoreDown` — the typed
  HTTP client for calling the core service (:6370), with admin-auth
  forwarding for gated endpoints.
* :func:`paginate` — the offset/limit clamp helper most list endpoints
  want.
* :func:`device_endpoint` / :func:`open_endpoint` / :func:`admin_required`
  — the auth surface for plugin routers, shared with the core process
  (``domovoi.plugin_http`` re-exports these). Both processes mount plugin
  routers behind the same default-deny gate (:func:`enforce_route_tier`):
  every non-GET route requires an admin session unless its function is
  decorated ``@device_endpoint`` (the household device tier — any paired
  device) or ``@open_endpoint`` (no credential at all); a GET that wants
  gating adds ``Depends(admin_required)``.
* :mod:`domovoi.net_safety` (re-exported as ``webkit.net_safety``) — the
  shared outbound-URL check and its safe fetchers, so a plugin web module
  that fetches a caller-chosen URL goes through the same gate the core
  does.
* :mod:`domovoi.egress` (re-exported as ``webkit.egress``) — the
  household's internet answer (``INTERNET_ACCESS``) and its gate:
  ``egress.policy()``, ``egress.require_destination(url)``,
  ``egress.async_client()`` and the 409 ``egress.http_exception()``. Under
  ``never`` a plugin web route that would reach the internet refuses with
  it rather than trying.

Everything else in ``domovoi.*`` is refused at runtime in the web
process by a ``sys.meta_path`` guard (``web.backend.plugin_host``), so
"imports only webkit" is an enforced invariant, not a convention. This
module must therefore keep its own import footprint minimal: db.session,
admin_auth (already part of the web backend's preloaded core set) plus
stdlib/httpx/fastapi only.
"""

from __future__ import annotations

import contextvars
import logging
import os
from pathlib import Path
from typing import Any, Callable, Iterable, Literal

import httpx
from fastapi import HTTPException, Request

from domovoi import egress, net_safety, outside_gate, route_markers, web_hop
from domovoi.admin_auth import (
    DEVICE_TOKEN_HEADER,
    check_admin_request,
    require_device,
    require_device_media,
    require_device_read,
)
from domovoi.db.session import SessionLocal, engine, session_scope

__all__ = [
    "SessionLocal",
    "engine",
    "egress",
    "net_safety",
    "session_scope",
    "CoreClient",
    "CoreDown",
    "core_url",
    "paginate",
    "device_endpoint",
    "is_device_endpoint",
    "is_loaded_by_url",
    "DEVICE_ENDPOINT_BY_URL",
    "by_url_conflicts",
    "PLUGIN_BY_URL_SCOPE_KEY",
    "plugin_opts_into_by_url",
    "set_plugin_by_url_rule",
    "plugin_by_url_rule",
    "open_endpoint",
    "is_open_endpoint",
    "EndpointTierConflict",
    "endpoint_tier",
    "tier_conflicts",
    "iter_plugin_routes",
    "ungated_routes",
    "websocket_routes",
    "refused_websocket_routes",
    "WEBSOCKET_UNSUPPORTED",
    "unlisted_tier_routes",
    "enforce_route_tier",
    "admin_required",
    "REQUEST_TIER",
]

log = logging.getLogger(__name__)

# Attributes the gates look for on a route function. One set of markers
# for both processes so a plugin author learns exactly one decorator per
# tier, and it means the same thing wherever the route is mounted.
_OPEN_MARKER = "_domovoi_open_endpoint"
_DEVICE_MARKER = "_domovoi_device_endpoint"
# SDK 1.27 (R7F-WEB-3): a @device_endpoint GET that a dashboard page loads
# BY URL (an <img>, <audio>, <video>, window.open or a download link).
_BY_URL_MARKER = "_domovoi_loaded_by_url"

#: Feature flag for ``@device_endpoint(by_url=True)`` (SDK 1.27): a plugin
#: that must also load on an older core checks
#: ``getattr(sdk, "DEVICE_ENDPOINT_BY_URL", False)`` before passing it
#: (an older ``device_endpoint`` takes no arguments), as a plain assignment
#: and an ``if``: an older core's route walk does not read a conditional
#: expression (docs/PLUGIN_DEVELOPMENT.md §4.15).
DEVICE_ENDPOINT_BY_URL = True

#: Where :func:`enforce_route_tier` records, per request, whether the
#: matched plugin route is a by-URL device GET (True / False; absent for
#: any other route). Read by tests now, and by the switch (see there).
PLUGIN_BY_URL_SCOPE_KEY = "domovoi.plugin_by_url"

EndpointTier = Literal["open", "device", "admin"]

#: The tier the plugin route being served was let in at: ``"open"`` (no
#: credential was asked for: an ``@open_endpoint``, or a GET that is neither
#: ``@device_endpoint`` nor behind :func:`admin_required`), ``"device"`` or
#: ``"admin"``; None outside a plugin request (a voice turn, a worker, a
#: mail handler). Set by :func:`enforce_route_tier` and
#: :func:`admin_required`; ``sdk.friend_houses`` refuses its calls on
#: ``"open"`` (SDK 1.19, L16).
REQUEST_TIER: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "domovoi_request_tier", default=None)


class EndpointTierConflict(TypeError):
    """A route function carries both ``@open_endpoint`` and
    ``@device_endpoint``. The two say different things about who may call
    it, so the combination is refused outright rather than resolved by a
    rule the author has to remember: at decoration time, again by the
    core's load-time contract check and the web mount, and at install by
    the trust-screen scan."""


def _conflict_message(fn: Callable[..., Any]) -> str:
    name = getattr(fn, "__qualname__", None) or getattr(fn, "__name__", repr(fn))
    return (
        f"{name} carries both @open_endpoint and @device_endpoint — pick one: "
        "@device_endpoint for a household action any paired device may take, "
        "@open_endpoint only for a route that must answer with no credential "
        "at all"
    )


def open_endpoint(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Opt a plugin route OUT of every gate (design §4.11 core, §5.1 web):
    anyone who can reach the port may call it, with no credential at all.
    Rarely the right choice — a daily household action (play, favorite, a
    tune) belongs on :func:`device_endpoint`, which any paired phone or
    browser passes. Every opted-out route is listed on the install preview
    as part of the plugin's open surface. Stack it directly on the route
    function::

        @router.post("/tune")
        @open_endpoint
        async def tune(...): ...
    """
    if is_device_endpoint(fn):
        raise EndpointTierConflict(_conflict_message(fn))
    setattr(fn, _OPEN_MARKER, True)
    return fn


def is_open_endpoint(fn: Callable[..., Any]) -> bool:
    return bool(getattr(fn, _OPEN_MARKER, False))


def device_endpoint(
    fn: Callable[..., Any] | None = None, *, by_url: bool = False
) -> Any:
    """Put a plugin route on the DEVICE tier instead of the default admin
    gate: daily household actions any paired device may take — play a
    station, favorite it, edit your own list. The caller presents the
    household ``X-Device-Token`` (every paired browser, phone and
    satellite does) or an admin Bearer; nothing, a stale token, or the
    dashboard cookie alone is refused exactly as the core's own
    device-tier routes refuse it (``admin_auth.require_device``: 401 / 403
    cookie-only / 429 once a source keeps guessing), and the pre-setup LAN
    grace applies. On a GET it gates the read the way the core's household
    reads are gated (``require_device_read`` — the dashboard cookie and
    ``?device_token=`` also pass); a GET marked ``by_url=True`` (below)
    takes the media gate, which also takes the read-only media cookie.

    Keep code-adjacent, destructive-beyond-recovery and long server-side
    jobs on the admin default. Every device-tier route is listed on the
    install preview beside the open ones. Stack it directly on the route
    function::

        @router.post("/play")
        @device_endpoint
        async def play(...): ...

    **SDK 1.27: ``by_url=True``** marks a device-tier GET that a dashboard
    page loads BY URL — an ``<img>``, ``<audio>``, ``<video>``,
    ``window.open`` or a download link, which cannot carry a header::

        @router.get("/file/{name}")
        @device_endpoint(by_url=True)
        async def file(name: str): ...

    Such a GET takes the dashboard's read-only media cookie
    (``require_device_media``); every other device-tier GET takes only the
    household read gate (``require_device_read``: the header, the dashboard
    cookie, ``?device_token=``). The install preview's source walk lists
    which routes are marked, and both processes hold the runtime marker to
    it at load (:func:`unlisted_tier_routes`). Only a
    GET (or HEAD) route may carry it: a marked route with any other method,
    or a websocket route, fails the load (:func:`by_url_conflicts`). A
    plugin that must also load on an older core feature-detects it with
    :data:`DEVICE_ENDPOINT_BY_URL`.
    """
    if not isinstance(by_url, bool):
        raise TypeError("device_endpoint(by_url=...) takes True or False")

    def _mark(f: Callable[..., Any]) -> Callable[..., Any]:
        if not callable(f):
            raise TypeError(
                "@device_endpoint(by_url=True) decorates a route function; "
                "write @device_endpoint(by_url=True), not @device_endpoint(True)"
            )
        if is_open_endpoint(f):
            raise EndpointTierConflict(_conflict_message(f))
        setattr(f, _DEVICE_MARKER, True)
        if by_url:
            setattr(f, _BY_URL_MARKER, True)
        return f

    if fn is None:
        return _mark
    return _mark(fn)


def is_device_endpoint(fn: Callable[..., Any]) -> bool:
    return bool(getattr(fn, _DEVICE_MARKER, False))


def is_loaded_by_url(fn: Callable[..., Any] | None) -> bool:
    """Whether ``fn`` is a ``@device_endpoint(by_url=True)`` route: a
    device-tier GET a page loads by URL (SDK 1.27). False for anything
    without the device marker too, so a hand-set attribute alone never
    counts."""
    return fn is not None and is_device_endpoint(fn) and bool(getattr(fn, _BY_URL_MARKER, False))


def endpoint_tier(fn: Callable[..., Any] | None) -> EndpointTier:
    """Which gate a plugin route answers to: ``"device"``, ``"open"`` or
    the ``"admin"`` default. The one predicate both processes' gates, the
    load-time contract check and the route-tier tests consult. A function
    that somehow carries BOTH markers (set by hand, or copied across by a
    wrapper — the decorators themselves refuse to stack) resolves to
    ``"device"``: the stricter of the two, so a slipped check never opens
    a route wider than its author asked for."""
    if fn is None:
        return "admin"
    if is_device_endpoint(fn):
        return "device"
    if is_open_endpoint(fn):
        return "open"
    return "admin"


def iter_plugin_routes(routers: Iterable[Any]) -> Iterable[Any]:
    """Every route on ``routers``, with routers a plugin included INTO its
    own flattened. FastAPI >= 0.139 keeps an included router nested as one
    ``_IncludedRouter`` entry (its routes live on ``.original_router``)
    where older releases copied them in, so a walk of ``router.routes``
    alone would never see a nested route's markers — while the gate, which
    reads the matched route's endpoint, would still honour them."""
    seen: set[int] = set()

    def _walk(routes: Iterable[Any]) -> Iterable[Any]:
        for route in routes:
            inner = getattr(route, "original_router", None)
            if inner is None:
                yield route
            elif id(inner) not in seen:
                seen.add(id(inner))
                yield from _walk(getattr(inner, "routes", None) or [])

    for router in routers:
        yield from _walk(getattr(router, "routes", None) or [])


def ungated_routes(routers: Iterable[Any]) -> list[str]:
    """Every HTTP route on ``routers`` that the per-slug gate would never
    run for. The gate is a router-level dependency, and FastAPI applies
    those to its own route classes only: a plain Starlette ``Route`` (from
    ``router.add_route``), a ``Mount`` or a ``Host`` is mounted with no
    dependency at all — no auth tier, and no 404 while the plugin is
    disabled. Both processes refuse a plugin with any. Websocket routes of
    either kind are :func:`websocket_routes`' to report."""
    from fastapi.routing import APIRoute
    from starlette.routing import WebSocketRoute

    out: list[str] = []
    for route in iter_plugin_routes(routers):
        if isinstance(route, (APIRoute, WebSocketRoute)):
            continue
        fn = getattr(route, "endpoint", None)
        label = _route_label(route, fn) if fn is not None else (
            f"{type(route).__name__} {getattr(route, 'path', '?')}"
        )
        out.append(f"{label} is a {type(route).__name__}")
    return out


# The one sentence both processes' load errors carry for a plugin
# websocket route they will not serve, so a plugin author can search for
# it. The core serves a websocket route that is ``@device_endpoint`` on a
# FastAPI router (:func:`refused_websocket_routes`, SDK 1.11); the web
# dashboard process serves none (a plugin page opens the core's socket).
WEBSOCKET_UNSUPPORTED = (
    "plugin websocket routes must be @device_endpoint routes on the core "
    "router (core.py)"
)


def websocket_routes(routers: Iterable[Any]) -> list[str]:
    """``"WEBSOCKET path (module.function)"`` for every websocket route on
    ``routers`` — ``@router.websocket`` / ``add_api_websocket_route``
    (FastAPI's ``APIWebSocketRoute``) or a plain Starlette
    ``WebSocketRoute``. The web process refuses a plugin with any
    (:data:`WEBSOCKET_UNSUPPORTED`): its gate is HTTP-only. The core
    refuses only :func:`refused_websocket_routes`."""
    from starlette.routing import WebSocketRoute

    out: list[str] = []
    for route in iter_plugin_routes(routers):
        if not isinstance(route, WebSocketRoute):   # APIWebSocketRoute too
            continue
        out.append(_websocket_label(route))
    return out


def refused_websocket_routes(routers: Iterable[Any]) -> list[str]:
    """The websocket routes on ``routers`` the CORE will not serve, each
    as ``"WEBSOCKET path (module.function) <why>"``.

    A plugin websocket is served only when it is a FastAPI
    ``APIWebSocketRoute`` (``@router.websocket`` / ``add_api_websocket_route``)
    whose function is ``@device_endpoint``:

    * the tier is fixed. A socket is a live, two-way stream for as long as
      it stays open, so it takes the household device token (or an admin
      Bearer) at the handshake: never the open tier, and not the admin
      default either, which a browser cannot present on an upgrade without
      putting a session token into the URL;
    * a plain Starlette ``WebSocketRoute`` is mounted with no router
      dependency at all, so the gate (enable, ``Origin``, tier, limits)
      would never run for it."""
    from fastapi.routing import APIWebSocketRoute
    from starlette.routing import WebSocketRoute

    out: list[str] = []
    for route in iter_plugin_routes(routers):
        if not isinstance(route, WebSocketRoute):
            continue
        label = _websocket_label(route)
        if not isinstance(route, APIWebSocketRoute):
            out.append(
                f"{label} is a plain Starlette WebSocketRoute, which the "
                "plugin gate never runs for: use @router.websocket"
            )
        elif endpoint_tier(getattr(route, "endpoint", None)) != "device":
            out.append(f"{label} is not @device_endpoint")
    return out


def _websocket_label(route: Any) -> str:
    fn = getattr(route, "endpoint", None)
    where = f"{getattr(fn, '__module__', '?')}.{getattr(fn, '__qualname__', '?')}"
    return f"WEBSOCKET {getattr(route, 'path', '?')} ({where})"


def tier_conflicts(routers: Iterable[Any]) -> list[str]:
    """``"METHOD path (module.function)"`` for every route on ``routers``
    whose function carries both markers — what the core's contract check
    and the web mount refuse to load."""
    out: list[str] = []
    for route in iter_plugin_routes(routers):
        fn = getattr(route, "endpoint", None)
        if fn is None or not (is_open_endpoint(fn) and is_device_endpoint(fn)):
            continue
        out.append(_route_label(route, fn))
    return out


def by_url_conflicts(routers: Iterable[Any]) -> list[str]:
    """``"METHOD path (module.function)"`` for every route whose function
    carries the by-URL marker (SDK 1.27) where it cannot mean anything: on
    a method other than GET/HEAD, on a websocket route, or without the
    device-tier marker (set by hand). Both processes refuse to load a
    plugin with any, as they refuse a tier conflict."""
    out: list[str] = []
    for route in iter_plugin_routes(routers):
        fn = getattr(route, "endpoint", None)
        if fn is None or not getattr(fn, _BY_URL_MARKER, False):
            continue
        methods = set(getattr(route, "methods", None) or ())
        is_socket = not methods  # a websocket route carries no methods
        if is_socket or not methods <= {"GET", "HEAD"} or not is_device_endpoint(fn):
            out.append(_route_label(route, fn) if methods else
                       f"WEBSOCKET {getattr(route, 'path', '?')} "
                       f"({getattr(fn, '__module__', '?')}.{getattr(fn, '__qualname__', '?')})")
    return out


# slug -> whether the plugin opted into the narrower by-URL rule (owner
# decision 2026-12-07, "per plugin"): set by each process when it loads the
# plugin, from the same source walk, so the core and web mounts agree.
_BY_URL_RULE: dict[str, bool] = {}


def plugin_opts_into_by_url(routers: Iterable[Any], package_dir: Path | str | None) -> bool:
    """Whether a plugin marks ANY route ``@device_endpoint(by_url=True)``,
    in either process: what the install preview's walk of its whole package
    lists (``core`` and ``web`` modules alike), or a marked route among
    ``routers``. A plugin that does opts into the narrower rule for all its
    device-tier GETs; one that does not keeps the older rule."""
    if any(is_loaded_by_url(getattr(r, "endpoint", None)) for r in iter_plugin_routes(routers)):
        return True
    if package_dir is None:
        return False
    try:
        scanned = route_markers.scan_marked_endpoints(Path(package_dir))
    except (OSError, SyntaxError, RecursionError, ValueError) as e:
        log.warning("route-marker walk of %s failed: %s", package_dir, e)
        return False
    return any(rec.get("by_url") for rec in scanned.get("device") or [])


def set_plugin_by_url_rule(slug: str, opted_in: bool) -> None:
    """Record, for this process, whether ``slug`` takes the narrower by-URL
    rule (:func:`enforce_route_tier`). Both processes call it when they
    load the plugin, with :func:`plugin_opts_into_by_url`."""
    _BY_URL_RULE[slug] = bool(opted_in)


def plugin_by_url_rule(slug: str | None) -> bool:
    """Whether ``slug`` takes the narrower by-URL rule. False for a slug
    never recorded: the older rule, which takes the media cookie."""
    return bool(slug) and _BY_URL_RULE.get(slug or "", False)


def _route_label(route: Any, fn: Any) -> str:
    methods = ",".join(sorted(getattr(route, "methods", None) or [])) or "?"
    where = f"{getattr(fn, '__module__', '?')}.{getattr(fn, '__qualname__', '?')}"
    return f"{methods} {getattr(route, 'path', '?')} ({where})"


def unlisted_tier_routes(routers: Iterable[Any], package_dir: Path | str) -> list[str]:
    """Every route on ``routers`` that is off the admin tier at RUNTIME but
    that the install preview's source walk (:mod:`domovoi.route_markers`)
    of ``package_dir`` — the plugin's ``domovoi_plugin_<slug>`` package —
    does not list on that tier. The core's contract check and the web
    mount refuse to serve a plugin with any.

    The trust screen can only show what the walk reads off the source: a
    marker decorator on a ``def`` in the package. A marker put on any
    other way — ``setattr`` of the marker attribute, ``device_endpoint(fn)``
    called rather than stacked, a route function from outside the package
    — moves a route off the admin tier without the admin ever seeing it.
    Holding the runtime tiers to the walk closes that for both markers
    alike; a route the walk lists that is admin at runtime is harmless
    (the screen overstated it) and is not reported. Matching is by
    ``(module, function name, tier)``. This keeps an honest mistake — or a
    lazy evasion — from shipping an unlisted route; it is not a sandbox:
    plugin code is unsandboxed (docs/SECURITY_PRIVACY.md).

    The by-URL marker (SDK 1.27) is held the same way: a device-tier route
    that is ``by_url`` at RUNTIME (so the dashboard's media cookie opens
    it) must be listed ``by_url`` by the walk too — the marker attribute
    set by hand on a ``@device_endpoint`` GET is refused. The other way
    round (the walk says by_url, the runtime does not, e.g. a feature-
    detect that fell back) only narrows what the screen showed, and is
    not reported."""
    off_admin: list[tuple[Any, Any, str]] = []
    for route in iter_plugin_routes(routers):
        fn = getattr(route, "endpoint", None)
        if fn is None:
            continue
        tier = endpoint_tier(fn)
        if tier != "admin":
            off_admin.append((route, fn, tier))
            if tier == "device" and is_loaded_by_url(fn):
                off_admin.append((route, fn, "by_url"))
    if not off_admin:
        return []
    try:
        scanned = route_markers.scan_marked_endpoints(Path(package_dir))
    except (OSError, SyntaxError, RecursionError, ValueError) as e:
        # The package was readable enough to import; if its source cannot
        # be walked now, nothing off the admin tier can be vouched for.
        log.warning("route-marker walk of %s failed: %s", package_dir, e)
        scanned = {}
    listed = {
        (rec.get("module"), rec.get("function"), tier)
        for tier in ("open", "device")
        for rec in scanned.get(tier) or []
    } | {
        (rec.get("module"), rec.get("function"), "by_url")
        for rec in scanned.get("device") or []
        if rec.get("by_url")
    }
    return [
        (f"{_route_label(route, fn)} is loaded by URL (device tier, by_url=True)"
         if tier == "by_url" else f"{_route_label(route, fn)} is {tier} tier")
        for route, fn, tier in off_admin
        if (getattr(fn, "__module__", None), getattr(fn, "__name__", None), tier)
        not in listed
    ]


async def enforce_route_tier(request: Request, slug: str | None = None) -> None:
    """The auth half of the per-slug gate BOTH processes mount plugin
    routers behind (``domovoi.plugin_http`` on the core,
    ``web.backend.plugin_host`` on the dashboard) — one body so the two
    cannot drift.

    * ``OPTIONS`` always passes (a CORS preflight carries no credential).
    * ``GET`` / ``HEAD`` pass unless the route is ``@device_endpoint``,
      which gates them as a device-tier read; a GET that wants the admin
      tier adds ``Depends(admin_required)`` itself.
    * every other method: ``@open_endpoint`` passes, ``@device_endpoint``
      takes the household token or an admin Bearer, and everything else
      requires an admin session (:func:`admin_required`).

    ``slug`` names the plugin, for the per-plugin by-URL rule
    (:func:`plugin_by_url_rule`).
    """
    method = request.method
    if method == "OPTIONS":
        REQUEST_TIER.set("open")
        return
    endpoint = request.scope.get("endpoint")
    tier = endpoint_tier(endpoint)
    if method in ("GET", "HEAD"):
        if tier == "device":
            by_url = is_loaded_by_url(endpoint)
            request.scope[PLUGIN_BY_URL_SCOPE_KEY] = by_url
            # Per plugin (owner decision 2026-12-07). A plugin that marks
            # its by-URL GETs (@device_endpoint(by_url=True), SDK 1.27) gets
            # the narrower rule: a marked GET takes the media gate (an
            # <img>/<audio> on the dashboard's own server carries only the
            # read-only media cookie), and its other device-tier GETs, the
            # household reads a page fetches with its headers, take
            # require_device_read, which the cookie does not open
            # (R7F-WEB-3). A plugin with no marker anywhere keeps the older
            # rule, every device-tier GET on the media gate, so a house
            # that updates the core before its plugins loses nothing.
            if by_url or not plugin_by_url_rule(slug):
                gate = require_device_media
            else:
                gate = require_device_read
            await gate(request)
            REQUEST_TIER.set("device")
            return
        # No credential was asked for; a Depends(admin_required) on the
        # route raises this to "admin" when it passes.
        REQUEST_TIER.set("open")
        return
    if tier == "open":
        REQUEST_TIER.set("open")
        return
    if tier == "device":
        await require_device(request)
        REQUEST_TIER.set("device")
        return
    await admin_required(request)


async def admin_required(request: Request) -> None:
    """Shared admin-gate dependency (usable by plugin GETs that want
    gating: ``Depends(admin_required)``). Mutations behind this gate are
    Bearer-only — a cookie-only request is refused with 403 so the
    dashboard cookie can never authorize a cross-site POST (§7.3). Keeps
    the pre-setup LAN-trust grace (a fresh install works before the admin
    password exists); afterwards a request with no usable credential is
    refused with 401. A write that passes with the Bearer is an admin
    action and restarts the session's idle hour; a GET never does."""
    result = await check_admin_request(request, activity=True)
    if result in ("ok", "pre-setup"):
        REQUEST_TIER.set("admin")
        return
    if result == "cookie-only":
        if request.method in ("GET", "HEAD"):
            REQUEST_TIER.set("admin")
            return  # cookies may render GET state (§7.3)
        raise HTTPException(
            status_code=403,
            detail=(
                "mutations require Authorization: Bearer — the dashboard "
                "cookie only renders GET state"
            ),
        )
    raise HTTPException(status_code=401, detail="admin session required")


def core_url() -> str:
    """Base URL of the core voice service (:6370 by default)."""
    return os.environ.get("DOMOVOI_URL", "http://localhost:6370")


class CoreDown(RuntimeError):
    """The core service (:6370) is unreachable. Web routers map this to
    a 503 with a friendly "core is not running" body (§5.1)."""


class CoreClient:
    """Typed HTTP client a plugin web router uses to reach the core.

    ``path`` may be absolute (``"/v1/..."``) or plugin-relative
    (``"stations/refresh"`` → ``"/v1/plugins/<slug>/stations/refresh"``).
    ``post_admin(..., forward_auth=True)`` forwards the INCOMING
    request's credentials to the core-side gate — the admin Bearer, the
    cookie and the household ``X-Device-Token`` alike, so a core route on
    either tier sees exactly what the caller presented. The web process
    holds no ambient credential of its own (§5.1).
    """

    def __init__(self, slug: str | None = None, *, timeout: float = 30.0) -> None:
        self._slug = slug
        self._timeout = timeout

    # ── internals ────────────────────────────────────────────────────
    def _url(self, path: str) -> str:
        if not path.startswith("/"):
            if not self._slug:
                raise ValueError(
                    f"relative path {path!r} needs a plugin-scoped client"
                )
            path = f"/v1/plugins/{self._slug}/{path}"
        return f"{core_url().rstrip('/')}{path}"

    @staticmethod
    def _auth_headers(request: Any | None) -> dict[str, str]:
        headers: dict[str, str] = {}
        if request is None:
            return headers
        auth = request.headers.get("authorization")
        if auth:
            headers["Authorization"] = auth
        cookie = request.headers.get("cookie")
        if cookie:
            headers["Cookie"] = cookie
        # The household token rides the hop too (same as the core pages'
        # web.backend.domovoi_client.auth_forward_headers): a
        # @device_endpoint route on the core must see the token a phone
        # presented to the web process, or a paired device that passed the
        # web gate is refused one hop later.
        device_token = request.headers.get(DEVICE_TOKEN_HEADER.lower())
        if device_token:
            headers[DEVICE_TOKEN_HEADER] = device_token
        client = getattr(request, "client", None)
        if client is not None and getattr(client, "host", None):
            headers["X-Forwarded-For"] = web_hop.forwarded_for(request)
            headers.update(web_hop.hop_headers(core_url()))
            headers.update(outside_gate.hop_credential(request))
        return headers

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        json_body: Any = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        url = self._url(path)
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                r = await client.request(
                    method, url, params=params, json=json_body, headers=headers
                )
        except Exception as e:
            raise CoreDown(
                f"core service unreachable at {core_url()}: {e}"
            ) from e
        if r.status_code >= 400:
            # Surface the core's own error verbatim — FastAPI routers can
            # re-raise as HTTPException(status_code=r.status_code, ...).
            from fastapi import HTTPException

            try:
                detail = r.json().get("detail", r.text)
            except Exception:
                detail = r.text
            raise HTTPException(status_code=r.status_code, detail=detail)
        try:
            return r.json()
        except Exception:
            return r.text

    # ── public surface (normative — design §5.1) ─────────────────────
    async def get(self, path: str, *, params: dict | None = None) -> Any:
        return await self._request("GET", path, params=params)

    async def post(self, path: str, *, json: Any = None) -> Any:
        return await self._request("POST", path, json_body=json)

    async def post_admin(
        self,
        path: str,
        *,
        json: Any = None,
        forward_auth: bool = True,
        request: Any | None = None,
    ) -> Any:
        headers = self._auth_headers(request) if forward_auth else {}
        return await self._request("POST", path, json_body=json, headers=headers)


def paginate(limit: int, offset: int, *, max_limit: int = 200) -> tuple[int, int]:
    """Clamp a caller-supplied ``limit``/``offset`` pair to sane bounds."""
    return max(1, min(int(limit), max_limit)), max(0, int(offset))
