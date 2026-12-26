"""The core (:6370) against an outside caller (domovoi/outside_gate.py,
domovoi/core_outside_policy.py), and the dashboard's hops to it. DB-free:
the auth primitives are auth_testkit's in-memory fakes."""

from __future__ import annotations

import ipaddress
import re
from types import SimpleNamespace
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from starlette.requests import HTTPConnection, Request
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from domovoi import admin_auth, core_outside_policy, outside_gate, streaming, webkit
from domovoi.main import app as core_app
from domovoi.tests.auth_testkit import COOKIE, HEADER, bearer, install_fake_db
from domovoi.tests.route_walk import iter_route_contexts

PUBLIC = "203.0.113.9"
OTHER_PUBLIC = "198.51.100.7"
PROXY = "192.168.1.2"
ADMIN = "admin-session-token"
DEVICE = "d3v1ce-t0ken"

#: Every gate a route can wear. A route with none says below what an outside
#: caller gets.
GATES = frozenset({
    "require_admin", "require_admin_mutation", "require_admin_security",
    "require_admin_read", "require_admin_bearer_read", "require_admin_security_read",
    "require_device", "require_device_read", "require_device_media",
    "require_device_after_setup", "require_chat_callback", "require_slot_secret",
})

#: The core's routes that wear no gate, and what an outside caller with no
#: credential gets: "refused" (the default), "open", "own" (a check of the
#: route's own that no such caller passes) or "room" (a paired room device:
#: its socket by its pairing, its downloads by that socket's address).
#: A new ungated route fails the test below until it is written here.
POLICY: dict[tuple[str, str], str] = {
    ("GET", "/join"): "refused",
    ("GET", "/join/{asset}"): "refused",
    ("POST", "/v1/admin/music/add-by-url"): "refused",
    ("GET", "/v1/admin/music/queue/{room_id}"): "refused",
    ("POST", "/v1/admin/music/queue/{room_id}/add"): "refused",
    ("POST", "/v1/admin/music/queue/{room_id}/move"): "refused",
    ("POST", "/v1/admin/music/queue/{room_id}/play"): "refused",
    ("POST", "/v1/admin/music/queue/{room_id}/remove"): "refused",
    ("GET", "/v1/admin/music/up-next/room/{room_id}"): "refused",
    ("POST", "/v1/admin/music/{action}/{room_id}"): "refused",
    ("WEBSOCKET", "/v1/admin/support-sessions/{session_id}/terminal"): "refused",
    ("GET", "/v1/alive"): "open",
    ("GET", "/v1/android-app"): "refused",
    ("GET", "/v1/android-app/files/{name}"): "refused",
    ("WEBSOCKET", "/v1/calls/listen"): "own",
    ("WEBSOCKET", "/v1/calls/{call_id}/audio"): "own",
    ("GET", "/v1/capabilities"): "refused",
    ("GET", "/v1/connectivity"): "refused",
    ("WEBSOCKET", "/v1/dropin/{room_id}"): "own",
    ("GET", "/v1/guest-wifi/screen"): "refused",
    ("GET", "/v1/handlers"): "refused",
    ("GET", "/v1/health"): "open",
    ("POST", "/v1/host/media-changed"): "own",
    ("WEBSOCKET", "/v1/kids-listen/{room_id}"): "own",
    ("GET", "/v1/mac/update"): "own",
    ("POST", "/v1/mac/update/claim"): "own",
    ("POST", "/v1/mac/update/result"): "own",
    ("GET", "/v1/music/cover/{track_id}"): "room",
    ("GET", "/v1/offline-kit/{build_id}/{name}"): "refused",
    ("GET", "/v1/player-relay/{token}"): "own",
    ("GET", "/v1/plugins"): "refused",
    ("GET", "/v1/plugins/updates"): "refused",
    ("GET", "/v1/plugins/{slug}/status"): "refused",
    ("WEBSOCKET", "/v1/room-audio/{satellite_id}"): "room",
    ("GET", "/v1/room-media/{token}"): "room",
    ("GET", "/v1/satellite-code/bundle.sha256"): "room",
    ("GET", "/v1/satellite-code/bundle.tar.gz"): "room",
    ("GET", "/v1/satellite-code/manifest"): "room",
    ("GET", "/v1/satellite-code/manifest.sig"): "room",
    ("GET", "/v1/satellite-code/{path:path}"): "room",
    ("GET", "/v1/satellite-linux/files/{name}"): "room",
    ("GET", "/v1/satellite-linux/wheels/{lock}/"): "room",
    ("GET", "/v1/satellite-linux/wheels/{lock}/{name}"): "room",
    ("GET", "/v1/satellite-plugins/manifest"): "room",
    ("GET", "/v1/satellite-plugins/manifest.sig"): "room",
    ("GET", "/v1/satellite-plugins/{path:path}"): "room",
    ("GET", "/v1/satellite-setup/codes/{code}"): "refused",
    ("GET", "/v1/satellite-setup/download/{code}"): "refused",
    ("GET", "/v1/satellite-windows/files/{name}"): "room",
    ("GET", "/v1/sounds/manifest"): "room",
    ("GET", "/v1/sounds/manifest.sig"): "room",
    ("GET", "/v1/sounds/{path:path}"): "room",
    ("WEBSOCKET", "/v1/stream/{room_id}"): "room",
    ("GET", "/v1/time"): "room",
    ("GET", "/v1/usb-stick/{build_id}/domovoi-room-stick.img"): "refused",
    ("GET", "/v1/usb-stick/{build_id}/domovoi-room-stick.rpi-imager-manifest"): "refused",
    ("GET", "/v1/usb-stick/{build_id}/os-list.json"): "refused",
    ("GET", "/v1/wake-base/manifest.sig"): "room",
    ("GET", "/v1/wake-base/{name}"): "room",
    ("GET", "/v1/wake-models/manifest"): "room",
    ("GET", "/v1/wake-models/manifest.sig"): "room",
    ("GET", "/v1/wake-models/{path:path}"): "room",
    ("GET", "/v1/windows/media/open"): "own",
    ("POST", "/v1/windows/media/open/claim"): "own",
    ("POST", "/v1/windows/media/open/result"): "own",
    ("GET", "/v1/windows/update"): "own",
    ("POST", "/v1/windows/update/claim"): "own",
    ("POST", "/v1/windows/update/result"): "own",
    ("GET", "/win/{code}"): "refused",
}


def _calls(dependant: Any):
    for dep in getattr(dependant, "dependencies", ()):
        if dep.call is not None:
            yield dep.call
        yield from _calls(dep)


def _routes() -> list[tuple[str, str, Any]]:
    out = []
    for rc in iter_route_contexts(core_app.routes):
        path, dependant = getattr(rc, "path", None), getattr(rc, "dependant", None)
        if not path or dependant is None:
            continue
        methods = getattr(rc, "methods", None) or {"WEBSOCKET"}
        out += [(m, path, dependant) for m in sorted(methods) if m not in ("HEAD", "OPTIONS")]
    return out


ROUTES = _routes()


def _url(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "x", path)


def test_the_gate_is_on_the_core_inside_the_web_hop() -> None:
    order = [m.cls.__name__ for m in core_app.user_middleware]
    assert order[0] == "WebHopMiddleware"
    assert order.index("HouseCookieMiddleware") < order.index("OutsideGate")


def test_every_ungated_route_says_what_outside_gets() -> None:
    assert len(ROUTES) > 200
    missing = sorted(
        (m, p) for m, p, d in ROUTES
        if not GATES & {getattr(c, "__name__", "") for c in _calls(d)} and (m, p) not in POLICY)
    assert not missing, f"say what an outside caller gets, in POLICY: {missing}"
    gone = sorted(set(POLICY) - {(m, p) for m, p, _ in ROUTES})
    assert not gone, f"POLICY names routes that no longer exist: {gone}"


def test_the_policy_and_the_table_agree() -> None:
    for (method, path), kind in POLICY.items():
        url = _url(path)
        if method == "WEBSOCKET":
            scope = {"type": "websocket", "path": url}
            assert core_outside_policy.is_open(scope) is (kind == "own"), path
            assert core_outside_policy.room_socket(scope) is (kind == "room"), path
        else:
            scope = {"type": "http", "method": method, "path": url}
            assert core_outside_policy.is_open(scope) is (kind in ("open", "own")), path


async def test_every_route_refuses_an_outside_caller_with_nothing(monkeypatch) -> None:
    install_fake_db(monkeypatch, admin=True, device_token=DEVICE)
    through: list[tuple[str, str, int]] = []
    async with AsyncClient(transport=ASGITransport(app=core_app, client=(PUBLIC, 5000)),
                           base_url="http://test") as c:
        for method, path, _ in ROUTES:
            if method == "WEBSOCKET" or POLICY.get((method, path)) in ("open", "own"):
                continue
            r = await c.request(method, _url(path))
            if not (r.status_code == 401 and r.json().get("code") == outside_gate.CODE):
                through.append((method, path, r.status_code))
    assert not through, through


async def test_routes_with_their_own_check_still_refuse_outside(monkeypatch) -> None:
    install_fake_db(monkeypatch, admin=True, device_token=DEVICE)
    async with AsyncClient(transport=ASGITransport(app=core_app, client=(PUBLIC, 5000),
                                                   raise_app_exceptions=False),
                           base_url="http://test") as c:
        for method, path in sorted(core_outside_policy.OWN_CHECK_ROUTES):
            r = await c.request(method, _url(path), json={} if method == "POST" else None)
            assert 400 <= r.status_code < 500, (method, path, r.status_code)


@pytest.mark.parametrize("path", sorted(
    p for (m, p), kind in POLICY.items() if m == "WEBSOCKET" and kind == "refused"))
def test_refused_sockets(monkeypatch, path) -> None:
    install_fake_db(monkeypatch, admin=True, device_token=DEVICE)
    client = TestClient(core_app, client=(PUBLIC, 5000))
    with pytest.raises(WebSocketDisconnect) as e:
        with client.websocket_connect(_url(path)):
            pass
    assert e.value.reason == outside_gate.CODE


@pytest.mark.parametrize("path", [
    "/v1/dropin/kitchen", "/v1/kids-listen/nursery", "/v1/calls/listen",
    "/v1/calls/" + "A" * 43 + "/audio",
])
def test_live_audio_sockets_still_refuse_in_their_own_words(monkeypatch, path) -> None:
    from domovoi import main

    install_fake_db(monkeypatch, admin=True, device_token=DEVICE)
    codes: list[str] = []

    async def refuse(ws, code: str, detail: str) -> None:
        codes.append(code)
        await ws.accept()
        await ws.close(code=1008)

    monkeypatch.setattr(main, "_refuse_ws", refuse)
    client = TestClient(core_app, client=(PUBLIC, 5000))
    with client.websocket_connect(path) as ws:
        with pytest.raises(WebSocketDisconnect):
            ws.receive_text()
    assert codes and codes[0] in ("unauthorized", "not_home_network"), codes


@pytest.mark.parametrize("header", ["Via", "X-Forwarded-Proto", "CF-Connecting-IP",
                                    "True-Client-IP"])
def test_a_this_pc_route_behind_a_proxy_it_cannot_see_is_the_gates(header) -> None:
    scope = {"type": "http", "method": "POST", "path": "/v1/host/media-changed",
             "headers": [(header.lower().encode(), b"x")]}
    assert core_outside_policy.is_open(scope) is False
    assert core_outside_policy.is_open({**scope, "headers": []}) is True


# ─── room devices ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(("peer", "forwarded", "origin"), [
    (PUBLIC, None, PUBLIC),
    (PROXY, PUBLIC, PUBLIC),
    ("127.0.0.1", f"{PUBLIC}, 192.168.1.9", PUBLIC),
    ("127.0.0.1", f"{OTHER_PUBLIC}, {PUBLIC}", None),   # a forged entry beside the proxy's
    (PROXY, "unknown", None),
    (PROXY, None, None),
])
def test_origin_address(peer, forwarded, origin) -> None:
    headers = [] if forwarded is None else [(b"x-forwarded-for", forwarded.encode())]
    conn = HTTPConnection({"type": "http", "headers": headers, "client": (peer, 1)})
    assert outside_gate.origin_address(conn) == origin


def _scope(path: str, peer: str, forwarded: str, sessions: dict, method: str = "GET"):
    app = SimpleNamespace(state=SimpleNamespace(active_satellites=sessions))
    return HTTPConnection({
        "type": "http", "method": method, "path": path, "app": app, "client": (peer, 1),
        "headers": [(b"x-forwarded-for", forwarded.encode())],
    })


def _room(origin: str, *, proven: bool = True):
    ws = HTTPConnection({"type": "websocket", "client": (PROXY, 2),
                         "headers": [(b"x-forwarded-for", origin.encode())]})
    return SimpleNamespace(ws=ws, token_authenticated=proven)


def test_a_paired_rooms_downloads_follow_its_address() -> None:
    live = {"attic": _room(PUBLIC)}
    ok = core_outside_policy.room_fetch
    assert ok(_scope("/v1/sounds/manifest", PROXY, PUBLIC, live))
    assert ok(_scope("/v1/time", PROXY, PUBLIC, live))
    assert not ok(_scope("/v1/sounds/manifest", PROXY, OTHER_PUBLIC, live))
    assert not ok(_scope("/v1/sounds/manifest", PROXY, f"{PUBLIC}, {OTHER_PUBLIC}", live))
    assert not ok(_scope("/v1/sounds/manifest", PROXY, PUBLIC, {}))
    assert not ok(_scope("/v1/sounds/manifest", PROXY, PUBLIC, {"attic": _room(PUBLIC, proven=False)}))
    assert not ok(_scope("/v1/admin/snapshot", PROXY, PUBLIC, live))
    assert not ok(_scope("/v1/sounds/../admin/snapshot", PROXY, PUBLIC, live))
    assert not ok(_scope("/v1/sounds/manifest", PROXY, PUBLIC, live, method="POST"))


@pytest.mark.parametrize(("row", "presented", "accepted"), [
    ("right", "right", True),
    ("right", "wrong", False),
    ("right", None, False),
    (None, "right", False),    # no first pairing from outside
    (None, None, False),       # no tokenless hello, whatever strict pairing says
])
async def test_a_room_from_outside_must_already_be_paired(
    monkeypatch, row, presented, accepted,
) -> None:
    paired: list[str] = []

    class Repo:
        def __init__(self, _s) -> None: ...

        async def get_pairing(self, _sid):
            return None if row is None else (admin_auth.token_sha256(row),)

        async def touch_last_seen(self, _sid):
            return None

        async def pair(self, sid, _hash):
            paired.append(sid)

    @__import__("contextlib").asynccontextmanager
    async def scope():
        yield object()

    async def send(_msg):
        return None

    monkeypatch.setattr(streaming, "SatellitePairingRepository", Repo)
    monkeypatch.setattr(streaming, "session_scope", scope)
    monkeypatch.setattr(streaming.settings, "satellite_pairing_strict", False)
    me = SimpleNamespace(
        ws=SimpleNamespace(scope={outside_gate.SCOPE_KEY: True}), satellite_id="attic",
        token_authenticated=False, _safe_send_text=send)
    ctrl = {"approval_code": "123456", "approval_pake": {}}
    if presented:
        ctrl["pairing_token"] = presented
    assert await streaming.StreamSession._validate_pairing(me, ctrl) is accepted
    assert me.token_authenticated is accepted and not paired


# ─── the dashboard's hops ─────────────────────────────────────────────────


async def _stand_in(scope, receive, send) -> None:
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"reached"})


def _core_gate() -> outside_gate.OutsideGate:
    return outside_gate.OutsideGate(
        _stand_in, is_open=core_outside_policy.is_open,
        socket_token=admin_auth.device_token_from_websocket, origin_ok=lambda conn: True)


def _visitor(method: str, headers: dict[str, str], query: str = "") -> Request:
    """An outside caller as the dashboard sees them, behind their proxy."""
    raw = [(k.lower().encode(), v.encode()) for k, v in headers.items()]
    raw.append((b"x-forwarded-for", PUBLIC.encode()))
    return Request({"type": "http", "method": method, "path": "/api/x", "headers": raw,
                    "query_string": query.encode(), "client": (PUBLIC, 1)})


async def _builders(request: Request) -> dict[str, dict[str, str]]:
    """Every function the web uses to head a hop on a caller's behalf."""
    from web.backend.api import chat, friend_shares, music_groups, music_queue, printers
    from web.backend.domovoi_client import auth_forward_headers

    return {
        "auth_forward_headers": auth_forward_headers(request),
        "printers": printers._headers(request),
        "friend_shares": friend_shares._headers(request),
        "listen_along": music_groups._listen_headers(request),
        "queue": await music_queue._guest_hop_headers(request, "android-1"),
        "chat_router": chat._router_hop_headers(request),
        "plugin_pages": webkit.CoreClient._auth_headers(request),
    }


@pytest.mark.parametrize(("method", "headers", "query"), [
    ("GET", {HEADER: DEVICE}, ""),
    ("POST", {HEADER: DEVICE}, ""),
    ("GET", bearer(ADMIN), ""),
    ("POST", bearer(ADMIN), ""),
    ("GET", {"Cookie": f"{COOKIE}={ADMIN}"}, ""),
    ("GET", {}, f"device_token={DEVICE}"),
])
async def test_a_paired_outside_user_gets_through_every_hop(
    monkeypatch, method, headers, query,
) -> None:
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN}, device_token=DEVICE)
    built = await _builders(_visitor(method, headers, query))
    async with AsyncClient(transport=ASGITransport(app=_core_gate()), base_url="http://test") as c:
        for name, hop in built.items():
            assert PUBLIC in hop["X-Forwarded-For"], name
            r = await c.request(method, "/v1/anything", headers=hop)
            assert r.status_code == 200, (name, r.text)


async def test_a_hop_adds_no_credential_of_its_own(monkeypatch) -> None:
    install_fake_db(monkeypatch, admin=True, device_token=DEVICE)
    built = await _builders(_visitor("GET", {}))
    async with AsyncClient(transport=ASGITransport(app=_core_gate()), base_url="http://test") as c:
        for name, hop in built.items():
            r = await c.get("/v1/anything", headers=hop)
            assert r.status_code == 401 and r.json()["code"] == "outside_home", name


def test_the_query_token_rides_an_outside_read_only() -> None:
    query = f"device_token={DEVICE}"
    assert outside_gate.hop_credential(_visitor("GET", {}, query)) == {HEADER: DEVICE}
    assert outside_gate.hop_credential(_visitor("POST", {}, query)) == {}
    assert outside_gate.hop_credential(_visitor("GET", {HEADER: "mine"}, query)) == {}
    at_home = Request({"type": "http", "method": "GET", "headers": [], "client": (PROXY, 1),
                       "query_string": query.encode()})
    assert outside_gate.hop_credential(at_home) == {}
    assert ipaddress.ip_address(PROXY).is_private
