"""The dashboard's hop to the core on a Windows (WSL) host.

On a Linux server, loopback is the server's own processes, so the core
believes the ``X-Forwarded-For`` a loopback caller sends: that is how the
dashboard says who it relays for (:data:`domovoi.admin_auth.TRUSTED_PROXIES`).
Under WSL's mirrored networking it isn't: every program of every Windows
account on the PC reaches the core from ``127.0.0.1``, and could name any
address it liked, a new login-throttle bucket with every guess (WIN-1,
WIN-7). So on WSL:

* neither process lets uvicorn rewrite a loopback caller's address from
  ``X-Forwarded-For`` (:func:`proxy_headers_enabled`);
* the dashboard adds a secret to its hop (:func:`hop_headers`), and the core
  takes the forwarded address only with it (:class:`WebHopMiddleware`).

The secret is a file in ``~/.domovoi`` (0600, the service user's), made by
whichever process needs it first, so an install that updates gets it by
itself. A hop without it is still served: its caller counts as
``127.0.0.1``. No other host kind is changed.

Stdlib only; importable by both processes.
"""

from __future__ import annotations

import hmac
import ipaddress
import logging
import os
import re
import secrets
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

log = logging.getLogger(__name__)

HEADER = "X-Domovoi-Web-Hop"
SECRET_NAME = "web-hop-secret"
#: Set in the ASGI scope of a request the dashboard proved it sent.
SCOPE_KEY = "domovoi.web_hop"

_HEADER_BYTES = HEADER.lower().encode("ascii")
_MIN_SECRET = 32


def _wsl() -> bool:
    from domovoi import host_kind

    return host_kind.is_wsl()


def proxy_headers_enabled() -> bool:
    """``uvicorn.run(proxy_headers=...)`` for the core and the dashboard."""
    return not _wsl()


def secret_path() -> Path:
    from domovoi import admin_auth

    return admin_auth.CONFIG_DIR / SECRET_NAME


def _read(path: Path) -> str | None:
    try:
        value = path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        return None
    return value if len(value) >= _MIN_SECRET else None


def load_or_create() -> str | None:
    """The hop's secret, made if this install has none. The file appears
    whole or not at all (written aside, then linked into place), so the
    other process never reads half of one. None when it can't be kept."""
    path = secret_path()
    have = _read(path)
    if have is not None:
        return have
    tmp = path.with_name(f".{SECRET_NAME}.{os.getpid()}.{secrets.token_hex(4)}")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, secrets.token_hex(32).encode("ascii"))
            os.fsync(fd)
        finally:
            os.close(fd)
        try:
            os.link(tmp, path)
        except FileExistsError:
            if _read(path) is None:     # a damaged file: replace it
                os.replace(tmp, path)
    except OSError as e:
        log.warning("could not make the dashboard's hop secret %s: %s", path, e)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
    return _read(path)


def _loopback(host: str | None) -> bool:
    if host == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(host or "")
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_loopback


def renew() -> None:
    """A new secret, written by the core each time it starts on WSL: one
    that something else on the PC read off the loopback port while the core
    was down is no use once the core is back. The dashboard reads the file
    for every hop, so it follows by itself."""
    if not _wsl():
        return
    path = secret_path()
    tmp = path.with_name(f".{SECRET_NAME}.{os.getpid()}.{secrets.token_hex(4)}")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, secrets.token_hex(32).encode("ascii"))
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except OSError as e:
        log.warning("could not renew the dashboard's hop secret %s: %s", path, e)
        try:
            tmp.unlink()
        except OSError:
            pass


def claimed_address(conn: Any) -> str | None:
    """On WSL, what a loopback caller of the DASHBOARD says it relays for (a
    proxy or tunnel on the PC, such as a tailnet's), or None. Nothing proves
    it, so it must only ever take something away from the caller: use it for
    "is this the home network", never as who to trust or to throttle."""
    client = getattr(conn, "client", None)
    if client is None or not _wsl() or not _loopback(client.host):
        return None
    values = _values(conn, "x-forwarded-for")
    forwarded = values[-1].split(",")[-1].strip() if values else ""
    return forwarded[:64] or None


def forwarded_for(conn: Any) -> str:
    """The ``X-Forwarded-For`` the dashboard sends the core for ``conn``.
    The caller's address comes last, which is the one the core takes; an
    unproven :func:`claimed_address` rides ahead of it, so the core never
    takes such a request for one made at this PC."""
    claimed = claimed_address(conn)
    return f"{claimed}, {conn.client.host}" if claimed else conn.client.host


def _values(conn: Any, name: str) -> list[str]:
    """Every instance of a request header: a proxy may add its own line
    after one the caller sent."""
    getlist = getattr(conn.headers, "getlist", None)
    if getlist is not None:
        return list(getlist(name))
    value = conn.headers.get(name)
    return [] if value is None else [value]


def _forwarded_for_names(value: str) -> list[str]:
    """The addresses a ``Forwarded`` header's ``for=`` parts name."""
    names = []
    for part in re.split("[,;]", value):
        key, sep, name = part.partition("=")
        if not sep or key.strip().lower() != "for":
            continue
        name = name.strip().strip('"')
        if name.startswith("["):
            name = name[1:].partition("]")[0]
        elif name.count(":") == 1:
            name = name.partition(":")[0]
        names.append(name)
    return names


def home_caller(conn: Any) -> bool:
    """For the core's "home network only" routes: is this caller at home?
    :func:`domovoi.net_safety.is_home_peer` of its address, and on WSL, for
    what arrives from loopback or through the dashboard, also of every
    address the request names:

    * a loopback caller that names nobody (no ``X-Forwarded-For``,
      ``Forwarded``, ``X-Real-IP`` or ``X-Forwarded-Host``) is home, as
      before. Nothing has shown that every house's LAN phones arrive with
      their own address, so refusing it could lock a household out;
    * a loopback caller that a proxy or tunnel on the PC labels is at home
      only if it has an ``X-Forwarded-For`` whose every entry is, and no
      ``Forwarded`` or ``X-Real-IP`` names an address that isn't. Anything
      unreadable is not home;
    * a request the dashboard proved is at home only if every
      ``X-Forwarded-For`` entry is."""
    from domovoi import net_safety

    client = getattr(conn, "client", None)
    peer = client.host if client is not None else None
    if not net_safety.is_home_peer(peer):
        return False
    if not _wsl():
        return True
    proved = bool((getattr(conn, "scope", None) or {}).get(SCOPE_KEY))
    if not proved and not _loopback(peer):
        return True
    forwarded = _values(conn, "x-forwarded-for")
    named = [a.strip() for value in forwarded for a in value.split(",")]
    if proved:
        return all(net_safety.is_home_peer(a) for a in named if a)
    others = _values(conn, "forwarded")
    real = _values(conn, "x-real-ip")
    if not (forwarded or others or real or _values(conn, "x-forwarded-host")):
        return True
    if not forwarded:
        return False
    named += [a.strip() for value in real for a in value.split(",")]
    named += [a for value in others for a in _forwarded_for_names(value)]
    return all(net_safety.is_home_peer(a) for a in named)


_lan_seen = False


def note_lan_caller(conn: Any) -> None:
    """On WSL, say once per core start that a socket arrived from an address
    that isn't loopback: the evidence that mirrored networking hands the
    core LAN callers' own addresses, which would let :func:`home_caller`
    refuse every unproven loopback caller. No address is logged."""
    global _lan_seen
    if _lan_seen or not _wsl() or (getattr(conn, "scope", None) or {}).get(SCOPE_KEY):
        return
    client = getattr(conn, "client", None)
    if client is None or _loopback(client.host):
        return
    try:
        ipaddress.ip_address(client.host)
    except ValueError:
        return
    _lan_seen = True
    log.info("LAN callers reach this house with their own addresses")


def hop_headers(core_url: str) -> dict[str, str]:
    """What the dashboard adds to a request for ``core_url`` that carries
    ``X-Forwarded-For``. Empty off WSL, and for a core on another machine:
    the secret never leaves this one."""
    if not _wsl():
        return {}
    try:
        host = urlsplit(core_url).hostname
    except ValueError:
        return {}
    if not _loopback(host):
        return {}
    value = load_or_create()
    return {HEADER: value} if value else {}


class ForwardedProtoMiddleware:
    """The dashboard's side on WSL, where uvicorn's proxy headers are off: an
    HTTPS proxy on the PC still says the page came over ``https``, which the
    sign-in resume compares with the page's ``Origin``. The scheme only; who
    the caller is stays the connection's own address."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        kind = scope.get("type")
        client = scope.get("client")
        if kind in ("http", "websocket") and client and _loopback(client[0]) and _wsl():
            values = [v for k, v in scope.get("headers") or [] if k.lower() == b"x-forwarded-proto"]
            proto = values[-1].decode("latin-1").strip().lower() if values else ""
            if proto in ("http", "https"):
                scope = dict(scope)
                scope["scheme"] = proto if kind == "http" else proto.replace("http", "ws")
        await self.app(scope, receive, send)


class WebHopMiddleware:
    """The core's side, outermost. A loopback request carrying the secret is
    the dashboard's: on WSL its forwarded address becomes the caller's, as
    uvicorn does for it on any other host. The secret header is removed from
    every request before anything else (plugins included) sees it."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope.get("type") in ("http", "websocket"):
            scope = self._apply(scope)
        await self.app(scope, receive, send)

    def _apply(self, scope: Any) -> Any:
        headers = scope.get("headers") or []
        presented = [v for k, v in headers if k.lower() == _HEADER_BYTES]
        if not presented:
            return scope
        scope = dict(scope)
        scope["headers"] = [(k, v) for k, v in headers if k.lower() != _HEADER_BYTES]
        client = scope.get("client")
        if not _wsl() or not client or not _loopback(client[0]):
            return scope
        secret = load_or_create()
        if secret is None or not hmac.compare_digest(presented[0], secret.encode("ascii")):
            return scope
        scope[SCOPE_KEY] = True
        forwarded = [v for k, v in scope["headers"] if k.lower() == b"x-forwarded-for"]
        if forwarded:
            address = forwarded[-1].decode("latin-1").split(",")[-1].strip()
            if address:
                scope["client"] = (address, 0)
        return scope
