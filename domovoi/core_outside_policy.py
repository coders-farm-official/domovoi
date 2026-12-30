"""What the core (:6370) lets an outside caller reach without a household
token or admin session (:mod:`domovoi.outside_gate`). Everything else,
plugin routers included, is refused by default.

Pinned by ``domovoi/tests/test_outside_gate_core.py``.
"""

from __future__ import annotations

import re
from typing import Any

from domovoi import outside_gate

#: ``(method, path)`` open to anyone: is the house there, and who is it.
OPEN_ROUTES: frozenset[tuple[str, str]] = frozenset({
    ("GET", "/v1/health"),
    ("GET", "/v1/alive"),
})

#: HTTP routes with a check of their own that no outside caller passes, so
#: they answer in their own words: the tray's and the helper's "this PC only"
#: routes, and the player relay (no forwarding header, its own token).
OWN_CHECK_ROUTES: frozenset[tuple[str, str]] = frozenset({
    ("GET", "/v1/windows/update"),
    ("POST", "/v1/windows/update/claim"),
    ("POST", "/v1/windows/update/result"),
    ("GET", "/v1/mac/ai-engine"),
    ("POST", "/v1/mac/ai-engine/claim"),
    ("POST", "/v1/mac/ai-engine/report"),
    ("GET", "/v1/mac/update"),
    ("POST", "/v1/mac/update/claim"),
    ("POST", "/v1/mac/update/result"),
    ("POST", "/v1/host/media-changed"),
    ("GET", "/v1/windows/media/open"),
    ("POST", "/v1/windows/media/open/claim"),
    ("POST", "/v1/windows/media/open/result"),
    ("GET", "/v1/player-relay/{token}"),
})
_RELAY = re.compile(r"/v1/player-relay/[^/]+\Z")

#: The live-audio sockets: each asks for a household token or admin Bearer
#: itself, with no pre-setup grace, and tells the app why in its own words.
#: Calls and kids' listening also have their own home-network check
#: (web_hop.home_caller), which is narrower than this gate's: behind a proxy
#: elsewhere on the LAN it judges the proxy's address.
_OWN_CHECK_SOCKETS = re.compile(
    r"/v1/(dropin/[^/]+|kids-listen/[^/]+|calls/listen|calls/[^/]+/audio)\Z")

#: The room devices' sockets: a paired device proves itself in its hello.
_ROOM_SOCKETS = re.compile(r"/v1/(stream|room-audio)/[^/]+\Z")

#: What a room device downloads with no credential.
ROOM_FETCH_PREFIXES: tuple[str, ...] = (
    "/v1/time",
    "/v1/sounds/",
    "/v1/satellite-code/",
    "/v1/satellite-plugins/",
    "/v1/satellite-linux/",
    "/v1/satellite-windows/files/",
    "/v1/wake-models/",
    "/v1/wake-base/",
    "/v1/music/cover/",
    "/v1/room-media/",
)


def is_open(scope: dict[str, Any]) -> bool:
    path = scope.get("path", "")
    if scope.get("type") == "websocket":
        return bool(_OWN_CHECK_SOCKETS.match(path))
    method = scope.get("method", "")
    if method == "HEAD":
        method = "GET"
    if method == "GET" and _RELAY.match(path):
        return True
    return (method, path) in OPEN_ROUTES or (method, path) in OWN_CHECK_ROUTES


def room_socket(scope: dict[str, Any]) -> bool:
    return bool(_ROOM_SOCKETS.match(scope.get("path", "")))


def room_fetch(conn: Any) -> bool:
    """Whether a download from outside is a paired room's own: its address is
    that of a room socket connected now that proved its pairing key."""
    scope = conn.scope
    path = scope.get("path", "")
    if scope.get("method") not in ("GET", "HEAD") or ".." in path.split("/"):
        return False
    if not (path == "/v1/time" or path.startswith(ROOM_FETCH_PREFIXES[1:])):
        return False
    origin = outside_gate.origin_address(conn)
    if origin is None:
        return False
    state = getattr(scope.get("app"), "state", None)
    for session in list((getattr(state, "active_satellites", None) or {}).values()):
        ws = getattr(session, "ws", None)
        if ws is None or not getattr(session, "token_authenticated", False):
            continue
        if outside_gate.origin_address(ws) == origin:
            return True
    return False
