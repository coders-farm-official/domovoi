"""A visitor from outside the home network must be paired or signed in.

Domovoi gives a lot to anyone who can reach it, on the understanding that
whoever can reach it is at home. A household that puts its own reverse proxy,
tunnel or public address in front breaks that understanding. This middleware
restores it: a request that comes from outside gets nothing without a
credential, whatever the route behind it would have allowed. Requests from
home are passed straight through, untouched.

**Who is outside** (:func:`is_outside`). The connection's address (after
uvicorn has taken a trusted loopback proxy's ``X-Forwarded-For``) must be a
home address, and so must every address the request names in a forwarding
header. A header never turns a public connection address into a home one. A
request that says it was relayed and names nobody, or an address that can't
be read, is outside. What a household's proxy says is only as good as the
proxy: it has to set or append ``X-Forwarded-For`` itself (limit below).

**Home** is :func:`domovoi.net_safety.is_home_peer`, plus a global IPv6
address on the server's own link (:mod:`domovoi.onlink`).

**What passes from outside**: a valid household token or a live admin
session; on reads also the dashboard cookie, the media cookie and
``?device_token=``. Never the pre-setup grace, never a cookie for a write.
Each route's own check still runs afterwards.

A caller on the server itself (loopback, one of its own addresses, a Docker
network of its own) that names nobody is also outside when a browser says a
public page sent it (``Origin`` or ``Referer``).

Limits, stated in docs/SECURITY_PRIVACY.md: a forwarder that passes on no
address and no forwarding header at all looks like home to anything that
sends neither of those (most page loads, and any program that isn't a
browser), and so does one that
passes a visitor's own ``X-Forwarded-For`` through without adding theirs.

Importable by both processes (stdlib, starlette and :mod:`domovoi.admin_auth`).
"""

from __future__ import annotations

import datetime
import ipaddress
import logging
from typing import Any, Awaitable, Callable

from starlette.requests import HTTPConnection
from starlette.responses import HTMLResponse, JSONResponse

from domovoi import admin_auth, local_peer, net_safety, onlink, web_hop

log = logging.getLogger(__name__)

CODE = "outside_home"
MESSAGE = (
    "You're connecting from outside your home network. "
    "Sign in or pair this browser to continue."
)
#: What a caller who sent a household token that wasn't taken is told: the
#: device tier's own words, which the released apps read as "this token is
#: refused" (they stop sending it and ask to pair), with the same code.
TOKEN_MESSAGE = f"{admin_auth.DEVICE_TOKEN_HEADER} or admin session required"
SOCKET_CLOSE_REFUSED = 1008
SOCKET_CLOSE_BUSY = 1013
#: Set in the scope of a room socket let through from outside: its own
#: pairing check then takes a paired device only (domovoi/streaming.py).
SCOPE_KEY = "domovoi.outside"

#: The shared range (CGNAT) and a Tailscale tailnet count as home today.
#: Flip this and those callers need a credential too.
SHARED_IS_OUTSIDE = False
_SHARED = (
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("fd7a:115c:a1e0::/48"),
)

#: More named addresses than this and the request is treated as outside.
MAX_NAMED = 32
_NAMING_HEADERS = ("x-forwarded-for", "x-real-ip", "cf-connecting-ip", "true-client-ip")
_RELAY_HEADERS = (
    "via", "forwarded", "x-forwarded-for", "x-forwarded-host",
    "x-forwarded-proto", "x-real-ip",
)
_READS = ("GET", "HEAD")

#: When this process last turned an outside caller away, for Health.
_last_refused: str | None = None


# ─── Where is the caller? ────────────────────────────────────────────────


def address_class(raw: str | None) -> str:
    """``"home"``, ``"shared"`` (the CGNAT range or a tailnet),
    ``"outside"`` or ``"unknown"`` for one address as written."""
    text = (raw or "").strip()
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1]
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return "unknown"
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip.is_unspecified:
        return "unknown"
    if any(ip.version == net.version and ip in net for net in _SHARED):
        return "shared"
    if net_safety.is_home_peer(str(ip)):
        return "home"
    if ip.version == 6 and onlink.is_on_link(ip):
        return "home"
    return "outside"


def _is_home(raw: str | None) -> bool:
    kind = address_class(raw)
    return kind == "home" or (kind == "shared" and not SHARED_IS_OUTSIDE)


def _without_port(value: str) -> str:
    value = value.strip().strip('"')
    if value.startswith("["):
        return value[1:].partition("]")[0]
    if value.count(":") == 1:
        return value.partition(":")[0]
    return value


def named_addresses(conn: Any) -> list[str]:
    """Every address a forwarding header of ``conn`` names."""
    names: list[str] = []
    for header in _NAMING_HEADERS:
        for value in conn.headers.getlist(header):
            names += [_without_port(p) for p in value.split(",") if p.strip()]
    for value in conn.headers.getlist("forwarded"):
        names += web_hop._forwarded_for_names(value)
    return names


def peer_address(conn: Any) -> str | None:
    client = conn.client
    return client.host if client is not None else None


def is_outside(conn: Any) -> bool:
    """Whether ``conn`` (a request or a socket) comes from outside the
    home. What can't be told is outside."""
    peer = peer_address(conn)
    if not _is_home(peer):
        return True
    named = named_addresses(conn)
    if len(named) > MAX_NAMED:
        return True
    if named:
        return not all(_is_home(a) for a in named)
    # Relayed for somebody it doesn't name.
    if any(conn.headers.get(h) is not None for h in _RELAY_HEADERS):
        return True
    # From this machine or one of its containers, naming nobody, on behalf of
    # a page out on the internet: a proxy on the server that adds no header.
    # A browser saying it is ANOTHER site's page asking is not that: it is a
    # page driving a browser here, refused as cross-site by the checks that
    # come after, which say so.
    if (conn.headers.get("sec-fetch-site") or "").lower() in ("cross-site", "same-site"):
        return False
    return local_peer.from_a_public_page(conn.headers) and onlink.is_this_server(peer)


def origin_address(conn: Any) -> str | None:
    """The one outside address an outside caller speaks from, or None when
    it can't be told (no address, or more than one, as a forged forwarding
    header beside a proxy's own makes). Behind a household's proxy every
    visitor shares the proxy's address, so this reads the one it names."""
    values = [peer_address(conn) or ""] + named_addresses(conn)
    seen = set()
    for value in values:
        if _is_home(value):
            continue
        if address_class(value) == "unknown":
            return None
        seen.add(str(ipaddress.ip_address(value.strip("[]"))))
    return seen.pop() if len(seen) == 1 else None


def hop_credential(request: Any) -> dict[str, str]:
    """For the dashboard's hop to the core on behalf of an outside caller
    who reads with ``?device_token=`` alone: the token as a header, so the
    core's gate sees what the dashboard's gate admitted."""
    try:
        query = getattr(request, "query_params", None) or {}
        value = (query.get(admin_auth.DEVICE_TOKEN_QUERY) or "").strip()
    except KeyError:        # a request built in-process, with no query at all
        return {}
    if not (value and value.isascii() and value.isprintable()):
        return {}
    if getattr(request, "method", "") not in _READS or not is_outside(request):
        return {}
    if admin_auth.device_token_from_request(request):
        return {}
    return {admin_auth.DEVICE_TOKEN_HEADER: value}


# ─── What did the caller show? ───────────────────────────────────────────


async def _setup_done() -> bool:
    try:
        async with admin_auth.session_scope() as s:
            return await admin_auth.has_admin_auth(s)
    except Exception as e:  # noqa: BLE001 — fail closed, as "try again"
        log.warning("outside gate: couldn't read setup state: %s", type(e).__name__)
        raise admin_auth.AuthCheckUnavailable() from e


async def _admin_cookie_ok(conn: Any) -> bool:
    cookie = admin_auth.cookie_token(conn)
    if not cookie:
        return False
    try:
        async with admin_auth.session_scope() as s:
            return await admin_auth.validate_cookie(s, cookie)
    except Exception as e:  # noqa: BLE001
        log.warning("outside gate: couldn't check a cookie: %s", type(e).__name__)
        raise admin_auth.AuthCheckUnavailable() from e


async def _query_token(conn: Any) -> str:
    """``""`` (not presented), ``"ok"``, ``"throttled"`` or ``"no"``."""
    value = (conn.query_params.get(admin_auth.DEVICE_TOKEN_QUERY) or "").strip()
    if not value:
        return ""
    result = await admin_auth.check_device_credential(
        conn, value, ledger=admin_auth.query_token_ledger(conn))
    if result in ("ok", "admin"):
        return "ok"
    return "throttled" if result == "throttled" else "no"


async def admit_request(conn: Any, method: str) -> str:
    """``"yes"``, ``"no"`` or ``"throttled"`` for an outside HTTP caller.
    A wrong household token is charged to the backoff here, once: the
    request never reaches the route's own check."""
    if not await _setup_done():
        return "no"     # nothing before first-run setup is a credential here
    result = await admin_auth.check_device_request(conn)
    if result in ("ok", "admin"):
        return "yes"
    if method in _READS:
        if result == "cookie-only" or await _admin_cookie_ok(conn):
            return "yes"
        if await admin_auth.media_cookie_passes(conn):
            return "yes"
        if result != "throttled":
            query = await _query_token(conn)
            if query == "ok":
                return "yes"
            if query == "throttled":
                return "throttled"
    return "throttled" if result == "throttled" else "no"


def _own_page(conn: Any, origin_ok: Callable[[Any], bool]) -> bool:
    try:
        return origin_ok(conn)
    except ValueError:      # an Origin that is no address at all
        return False


async def admit_socket(
    conn: Any, token: str | None, origin_ok: Callable[[Any], bool],
) -> str:
    """:func:`admit_request` for a socket upgrade. ``token`` is the
    household token as that process reads it from a socket."""
    if not await _setup_done():
        return "no"
    result = await admin_auth.check_device_credential(conn, token)
    if result in ("ok", "admin"):
        return "yes"
    # What a browser attaches by itself counts only from its own page.
    if _own_page(conn, origin_ok) and (result == "cookie-only" or await _admin_cookie_ok(conn)):
        return "yes"
    if result != "throttled":
        query = await _query_token(conn)
        if query == "ok":
            return "yes"
        if query == "throttled":
            return "throttled"
    return "throttled" if result == "throttled" else "no"


# ─── The answer ──────────────────────────────────────────────────────────


def note_refusal() -> None:
    global _last_refused
    if _last_refused is None:
        log.info("someone outside the home network was asked to sign in")
    _last_refused = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def last_refused_at() -> str | None:
    return _last_refused


def reset() -> None:
    """Tests."""
    global _last_refused
    _last_refused = None


def _wants_page(conn: Any, method: str) -> bool:
    return method in _READS and "text/html" in (conn.headers.get("accept") or "")


_PAGE = (
    "<!doctype html><meta charset=utf-8>"
    "<meta name=viewport content='width=device-width,initial-scale=1'>"
    f"<title>Domovoi</title><p>{MESSAGE}</p><p><a href='/'>Continue</a></p>"
)


class OutsideGate:
    """The middleware, pure ASGI, for ``http`` and ``websocket``.

    ``is_open(scope)`` names what passes to the route with no check here: the
    sign-in surface, and routes whose own check is as strict or stricter.
    ``socket_token(conn)`` and ``origin_ok(conn)`` are that process's own
    reading of a socket upgrade. On the core, ``room_socket(scope)`` names
    the room devices' sockets, let through marked so their pairing check
    takes a paired device only, and ``room_fetch(conn)`` says whether a
    download is a paired room's own."""

    def __init__(
        self,
        app: Any,
        *,
        is_open: Callable[[dict[str, Any]], bool],
        socket_token: Callable[[Any], str | None],
        origin_ok: Callable[[Any], bool],
        room_socket: Callable[[dict[str, Any]], bool] | None = None,
        room_fetch: Callable[[Any], bool] | None = None,
    ) -> None:
        self.app = app
        self.room_socket = room_socket
        self.room_fetch = room_fetch
        self.is_open = is_open
        self.socket_token = socket_token
        self.origin_ok = origin_ok

    async def __call__(
        self, scope: dict[str, Any], receive: Callable[[], Awaitable[dict[str, Any]]],
        send: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> None:
        kind = scope.get("type")
        if kind == "lifespan":
            await self.app(scope, receive, send)
            return
        if kind not in ("http", "websocket"):
            return      # nothing else is served
        conn = HTTPConnection(scope)
        if not is_outside(conn) or self.is_open(scope):
            await self.app(scope, receive, send)
            return
        if kind == "websocket" and self.room_socket is not None and self.room_socket(scope):
            scope[SCOPE_KEY] = True
            await self.app(scope, receive, send)
            return
        if kind == "http" and self.room_fetch is not None and self.room_fetch(conn):
            await self.app(scope, receive, send)
            return
        try:
            if kind == "http":
                verdict = await admit_request(conn, scope["method"])
            else:
                verdict = await admit_socket(conn, self.socket_token(conn), self.origin_ok)
        except admin_auth.AuthCheckUnavailable as e:
            if kind == "websocket":
                await _close(receive, send, SOCKET_CLOSE_BUSY)
                return
            await JSONResponse(
                {"detail": e.detail}, status_code=e.status_code, headers=e.headers,
            )(scope, receive, send)
            return
        if verdict == "yes":
            await self.app(scope, receive, send)
            return
        note_refusal()
        if kind == "websocket":
            await _close(receive, send, SOCKET_CLOSE_REFUSED)
            return
        await self._refuse(conn, scope, receive, send, verdict)

    async def _refuse(
        self, conn: Any, scope: Any, receive: Any, send: Any, verdict: str,
    ) -> None:
        headers = {"Cache-Control": "no-store"}
        if verdict == "throttled":
            by_header = admin_auth.device_token_from_request(conn)
            error = admin_auth.device_token_throttled_error(
                conn, ledger="" if by_header else admin_auth.query_token_ledger(conn))
            headers.update(error.headers or {})
            response: Any = JSONResponse(
                {"detail": error.detail, "code": CODE}, status_code=429, headers=headers)
        elif _wants_page(conn, scope["method"]):
            response = HTMLResponse(_PAGE, status_code=401, headers=headers)
        else:
            detail = TOKEN_MESSAGE if admin_auth.device_token_from_request(conn) else MESSAGE
            response = JSONResponse(
                {"detail": detail, "code": CODE}, status_code=401, headers=headers)
        await response(scope, receive, send)


async def _close(receive: Any, send: Any, code: int) -> None:
    """Refuse an upgrade before it is accepted."""
    message = await receive()
    if message.get("type") == "websocket.connect":
        await send({"type": "websocket.close", "code": code, "reason": CODE})
