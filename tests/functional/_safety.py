"""Live-house safety for the functional test tools.

Every tool in this folder starts or drives a THROWAWAY Domovoi: its own
Postgres container, its own core and web on their own ports, its own home
folder. None of them may ever reach a real house. A real install answers
on the service ports below, on any host (this machine, a server on the
LAN, a virtual machine), so a target on one of those ports is refused outright,
whatever the host:

    6369   the web dashboard
    6370   the core voice API
    6432   Postgres as an install publishes it
    11434  Ollama

A plugin's own service on this machine is just as live. A throwaway that
installs that plugin would, by default, dial the real one:

    7676   RomM (the romm plugin's default http_port)

Those are LIVE_SERVICE_PORTS: refused the same way. A plugin service port
nobody lists here is caught by :func:`port_answers` instead: ft.py's plugin
guard moves every plugin port into its lane's band, and refuses a plugin
whose port it can't move while something already answers there (something
that answers before the throwaway's plugin starts is not the throwaway's).

Each tool calls :func:`check_port`, :func:`check_url` or :func:`check_env`
on every address it is about to use or hand to a child process, and its
own default ports are checked when it is imported. A refusal is a
``SystemExit`` with a message that says which address and why.

Stdlib only.
"""

from __future__ import annotations

import re
import socket
from typing import Iterable, Mapping
from urllib.parse import urlsplit

#: The ports a real Domovoi house answers on. Never a tool's target.
LIVE_PORTS = frozenset({6369, 6370, 6432, 11434})
#: Live plugin services on the owner's machines (RomM). Never a tool's target.
LIVE_SERVICE_PORTS = frozenset({7676})
#: Everything check_port / check_url refuse.
REFUSED_PORTS = LIVE_PORTS | LIVE_SERVICE_PORTS

_DEFAULT_PORTS = {"http": 80, "ws": 80, "https": 443, "wss": 443, "postgresql": 5432,
                  "postgres": 5432, "postgresql+asyncpg": 5432}
_URL = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]*://[^\s,;'\"<>]+")
_HOSTPORT = re.compile(r"^\[?[A-Za-z0-9.\-:]+\]?:(\d{1,5})$")


class LiveTargetRefused(SystemExit):
    """Raised when a tool is pointed at a live-house port."""


def _refuse(port: int, what: str) -> None:
    raise LiveTargetRefused(
        f"refusing {what}: port {port} is where a real Domovoi house or one of its "
        f"plugin services answers (refused ports: {', '.join(str(p) for p in sorted(REFUSED_PORTS))}). "
        "These tools only ever target their own throwaway instance; pick another port."
    )


def check_port(port: object, what: str = "the target") -> int:
    """``port`` as an int, or a refusal when it is a live-house port."""
    try:
        number = int(port)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        raise LiveTargetRefused(f"refusing {what}: {port!r} is not a port number") from None
    if number in REFUSED_PORTS:
        _refuse(number, what)
    return number


def url_port(url: str) -> int | None:
    """The port a URL (or a bare ``host:port``) names, the scheme default
    when it names none, or None when there is no way to tell."""
    text = (url or "").strip()
    m = _HOSTPORT.match(text)
    if m and "://" not in text:
        return int(m.group(1))
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        raise LiveTargetRefused(f"refusing {text!r}: not a URL the tools can check") from None
    if port is not None:
        return port
    return _DEFAULT_PORTS.get(parts.scheme.lower())


def check_url(url: str, what: str = "the target") -> str:
    """``url`` unchanged, or a refusal when it names a live-house port."""
    port = url_port(url)
    if port is not None and port in REFUSED_PORTS:
        _refuse(port, f"{what} ({url})")
    return url


def check_text(text: str, what: str = "a setting") -> str:
    """Refuse any URL or ``host:port`` inside ``text`` that names a live port."""
    value = str(text or "")
    for m in _URL.finditer(value):
        check_url(m.group(0), what)
    for piece in re.split(r"[\s,;]+", value):
        if _HOSTPORT.match(piece) and "://" not in piece:
            check_url(piece, what)
    return value


def check_env(env: Mapping[str, str], keys: Iterable[str] | None = None) -> None:
    """Refuse an environment that points a child process at a live port.

    Every value is scanned (or only ``keys`` when given): a URL, a DSN or a
    ``host:port`` naming 6369, 6370, 6432 or 11434 is refused, so an
    ``--env OLLAMA_URL=...`` or ``--env DATABASE_URL=...`` override cannot
    sneak a real house in."""
    for key in (keys if keys is not None else env.keys()):
        value = env.get(key)
        if value:
            check_text(value, f"environment {key}")


#: Settings whose product default, when the variable is ABSENT, names a live
#: port (6369/6370/6432/11434): domovoi/config.py (database_url, ollama_url,
#: core_port, letta_tool_callback_url), domovoi/away/bridge.py and
#: domovoi/setup_qr.py (WEB_HOST/WEB_PORT -> 127.0.0.1:6369), webkit.py and
#: web/backend (DOMOVOI_URL -> localhost:6370). check_env only sees values
#: that ARE set, so an unset one would silently aim a throwaway at the live
#: house. Every child env ft starts (core and web) must set all of these;
#: test_functional_live_defaults scans the product for new ones.
LIVE_DEFAULT_KEYS = (
    "DATABASE_URL",
    "OLLAMA_URL",
    "CORE_PORT",
    "WEB_HOST",
    "WEB_PORT",
    "DOMOVOI_URL",
    "LETTA_TOOL_CALLBACK_URL",
)


def require_sandboxed(env: Mapping[str, str], what: str) -> None:
    """Refuse to start ``what`` unless every LIVE_DEFAULT_KEYS entry is set
    (so no product default can fall back to a live port), then scan the
    keys with check_env (the rest of ft's own values are checked where
    they are built)."""
    missing = [k for k in LIVE_DEFAULT_KEYS if not str(env.get(k) or "").strip()]
    if missing:
        raise SystemExit(
            f"refusing to start {what}: {', '.join(missing)} not set, and the product "
            "default for each names the live house (6369/6370/6432/11434)"
        )
    check_env(env, LIVE_DEFAULT_KEYS)


def check_ports(ports: Iterable[object], what: str = "a default port") -> None:
    """Check a tool's own fixed ports (called at import)."""
    for p in ports:
        check_port(p, what)


def port_answers(port: int, host: str = "127.0.0.1", timeout: float = 0.5) -> bool:
    """True when something already accepts TCP connections on ``host:port``.

    A refused port is never dialled: it counts as answering (it is live by
    definition), so no probe ever touches a real house or its services."""
    number = int(port)
    if number in REFUSED_PORTS:
        return True
    try:
        with socket.create_connection((host, number), timeout=timeout):
            return True
    except OSError:
        return False
