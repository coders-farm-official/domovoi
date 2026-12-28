"""Who counts as outside the home, and what an outside caller needs
(domovoi/outside_gate.py, domovoi/onlink.py). DB-free: the auth primitives
are the in-memory fakes of auth_testkit, and the gate wraps a stand-in app.
The real apps' routes are walked in test_outside_gate_routes.py."""

from __future__ import annotations

import ast
import ipaddress
import socket
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from starlette.requests import HTTPConnection
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from domovoi import admin_auth, onlink, outside_gate
from domovoi.tests.auth_testkit import COOKIE, HEADER, bearer, install_fake_db

REPO = Path(__file__).resolve().parents[2]

HOME_V4 = "192.168.1.20"
PUBLIC_V4 = "203.0.113.9"
ON_LINK = "2001:db8:1:2::50"       # the server's own /64 (fixture below)
OTHER_V6 = "2001:db8:ffff:1::50"
ADMIN = "admin-session-token"
DEVICE = "d3v1ce-t0ken"


@pytest.fixture(autouse=True)
def _interfaces(monkeypatch):
    """The server's interfaces: one LAN /64 and a tunnel that must not
    count."""
    import psutil

    def addr(a: str) -> Any:
        return SimpleNamespace(family=socket.AF_INET6, address=a)

    monkeypatch.setattr(psutil, "net_if_addrs", lambda: {
        "lo": [addr("::1")],
        "eth0": [addr("fe80::1%eth0"), addr("2001:db8:1:2::10"), addr("fd00::10")],
        "wg0": [addr("2001:db8:ffff:1::10")],
    })
    onlink.reset()
    yield
    onlink.reset()


def _conn(peer: str | None, headers: list[tuple[str, str]] | None = None) -> HTTPConnection:
    raw = [(k.lower().encode(), v.encode()) for k, v in (headers or [])]
    return HTTPConnection({
        "type": "http", "headers": raw, "query_string": b"",
        "client": None if peer is None else (peer, 1234),
    })


# ─── addresses ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("address", "kind"), [
    ("127.0.0.1", "home"), ("127.8.8.8", "home"), ("::1", "home"),
    ("10.1.2.3", "home"), ("172.16.0.9", "home"), ("172.31.255.1", "home"),
    (HOME_V4, "home"), ("169.254.10.1", "home"),
    ("fe80::1", "home"), ("fe80::1%eth0", "home"), ("fd12::5", "home"),
    ("::ffff:192.168.1.5", "home"), ("[fd12::5]", "home"),
    ("100.64.0.1", "shared"), ("100.127.255.254", "shared"),
    ("fd7a:115c:a1e0::1", "shared"), ("::ffff:100.64.0.1", "shared"),
    (ON_LINK, "home"), ("2001:db8:1:2:aaaa:bbbb:cccc:dddd", "home"),
    (OTHER_V6, "outside"), ("2001:db8:1:3::1", "outside"),
    (PUBLIC_V4, "outside"), ("8.8.8.8", "outside"), ("100.128.0.1", "outside"),
    ("172.32.0.1", "outside"), ("::ffff:8.8.8.8", "outside"),
    ("2002:c0a8:0101::1", "outside"), ("64:ff9b::c0a8:101", "outside"),
    ("2001:0:4136:e378:8000:63bf:3fff:fdd2", "outside"),
    ("", "unknown"), ("unknown", "unknown"), ("_hidden", "unknown"),
    ("house.example.com", "unknown"), ("0.0.0.0", "unknown"), ("::", "unknown"),
    ("testclient", "unknown"), (None, "unknown"),
])
def test_address_classes(address, kind) -> None:
    assert outside_gate.address_class(address) == kind


@pytest.mark.parametrize(("peer", "headers", "outside"), [
    (HOME_V4, [], False),
    (PUBLIC_V4, [], True),
    (None, [], True),
    ("testclient-is-not-an-address", [], True),
    # A forwarded address restricts, from any peer.
    ("127.0.0.1", [("X-Forwarded-For", PUBLIC_V4)], True),
    ("192.168.1.2", [("X-Forwarded-For", PUBLIC_V4)], True),
    ("192.168.1.2", [("X-Forwarded-For", f"192.168.1.9, {PUBLIC_V4}")], True),
    ("192.168.1.2", [("X-Forwarded-For", f"{PUBLIC_V4}, 192.168.1.9")], True),
    ("127.0.0.1", [("X-Forwarded-For", "192.168.1.9"), ("X-Forwarded-For", PUBLIC_V4)], True),
    ("127.0.0.1", [("X-Real-IP", PUBLIC_V4)], True),
    ("127.0.0.1", [("CF-Connecting-IP", PUBLIC_V4)], True),
    ("127.0.0.1", [("True-Client-IP", PUBLIC_V4)], True),
    ("127.0.0.1", [("Forwarded", f'for="{PUBLIC_V4}:4711";proto=https')], True),
    ("127.0.0.1", [("Forwarded", f'for="[{OTHER_V6}]:4711"')], True),
    ("127.0.0.1", [("Forwarded", "for=_hidden")], True),
    ("127.0.0.1", [("X-Forwarded-For", "unknown")], True),
    ("127.0.0.1", [("X-Forwarded-For", ",".join(["192.168.1.9"] * 33))], True),
    # ... and never makes anyone home.
    (PUBLIC_V4, [("X-Forwarded-For", HOME_V4)], True),
    (PUBLIC_V4, [("Forwarded", f"for={HOME_V4}")], True),
    # A home proxy naming home devices.
    ("127.0.0.1", [("X-Forwarded-For", HOME_V4)], False),
    ("127.0.0.1", [("X-Forwarded-For", f"{HOME_V4}:5000")], False),
    ("127.0.0.1", [("X-Forwarded-For", ON_LINK)], False),
    ("127.0.0.1", [("Forwarded", f"for={HOME_V4}")], False),
    ("192.168.1.2", [("X-Forwarded-For", "100.100.1.1")], False),
    # Relayed for somebody it doesn't name.
    ("127.0.0.1", [("X-Forwarded-For", "")], True),
    ("127.0.0.1", [("Via", "1.1 proxy")], True),
    ("127.0.0.1", [("X-Forwarded-Proto", "https")], True),
    ("192.168.1.2", [("X-Forwarded-Host", "house.example.com")], True),
    ("127.0.0.1", [("Forwarded", "proto=https")], True),
    # A public name in Host alone is not evidence (a household may use its own
    # domain at home): a stated limit.
    (HOME_V4, [("Host", "house.example.com")], False),
])
def test_who_is_outside(peer, headers, outside) -> None:
    assert outside_gate.is_outside(_conn(peer, headers)) is outside


def test_shared_range_is_one_switch(monkeypatch) -> None:
    assert outside_gate.is_outside(_conn("100.64.0.1")) is False
    monkeypatch.setattr(outside_gate, "SHARED_IS_OUTSIDE", True)
    assert outside_gate.is_outside(_conn("100.64.0.1")) is True
    assert outside_gate.is_outside(_conn(HOME_V4)) is False


def test_on_link_is_only_this_servers_prefix(monkeypatch) -> None:
    assert onlink.prefixes() == {ipaddress.IPv6Network("2001:db8:1:2::/64")}
    import psutil

    def broken():
        raise OSError("refused")

    onlink.reset()
    monkeypatch.setattr(psutil, "net_if_addrs", broken)
    # Can't be read: not on-link, so outside.
    assert outside_gate.address_class(ON_LINK) == "outside"
    # IPv4 and local IPv6 don't depend on it.
    assert outside_gate.address_class(HOME_V4) == "home"


def test_prefixes_are_read_again_after_a_change(monkeypatch) -> None:
    import psutil

    clock = [0.0]
    monkeypatch.setattr(onlink, "_clock", lambda: clock[0])
    assert outside_gate.address_class(ON_LINK) == "home"
    monkeypatch.setattr(psutil, "net_if_addrs", lambda: {})
    assert outside_gate.address_class(ON_LINK) == "home"      # cached
    clock[0] = onlink.CACHE_SEC + 1
    assert outside_gate.address_class(ON_LINK) == "outside"


# ─── what an outside caller needs ─────────────────────────────────────────


async def _stand_in(scope, receive, send) -> None:
    if scope["type"] == "http":
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"reached"})
        return
    await receive()
    await send({"type": "websocket.accept"})
    await send({"type": "websocket.close", "code": 1000})


def _gated(origin_ok=lambda conn: True) -> outside_gate.OutsideGate:
    return outside_gate.OutsideGate(
        _stand_in,
        is_open=lambda scope: scope.get("path") == "/open",
        socket_token=admin_auth.device_token_from_websocket,
        origin_ok=origin_ok,
    )


async def _call(method: str, path: str = "/thing", peer: str = PUBLIC_V4, **kw):
    async with AsyncClient(transport=ASGITransport(app=_gated(), client=(peer, 5000)),
                           base_url="http://test") as c:
        return await c.request(method, path, **kw)


def _refused(r) -> bool:
    detail = outside_gate.TOKEN_MESSAGE if r.request.headers.get(HEADER) else outside_gate.MESSAGE
    return r.status_code == 401 and r.json() == {"detail": detail, "code": "outside_home"}


# credential -> (may read, may write)
CREDENTIALS: dict[str, tuple[dict[str, Any], bool, bool]] = {
    "nothing": ({}, False, False),
    "household token": ({"headers": {HEADER: DEVICE}}, True, True),
    "wrong token": ({"headers": {HEADER: "nope"}}, False, False),
    "admin bearer": ({"headers": bearer(ADMIN)}, True, True),
    "ended bearer": ({"headers": bearer("old")}, False, False),
    "dashboard cookie": ({"headers": {"Cookie": f"{COOKIE}={ADMIN}"}}, True, False),
    "cookie and a stale token": (
        {"headers": {"Cookie": f"{COOKIE}={ADMIN}", HEADER: "nope"}}, True, False),
    "token in the address": ({"params": {"device_token": DEVICE}}, True, False),
    "wrong token in the address": ({"params": {"device_token": "nope"}}, False, False),
}


@pytest.mark.parametrize("name", CREDENTIALS)
async def test_outside_credentials(monkeypatch, name) -> None:
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN}, device_token=DEVICE)
    kw, read, write = CREDENTIALS[name]
    for method, allowed in (("GET", read), ("HEAD", read), ("POST", write),
                            ("PUT", write), ("PATCH", write), ("DELETE", write)):
        admin_auth.DEVICE_TOKEN_BACKOFF.reset()
        r = await _call(method, **kw)
        assert (r.status_code == 200) is allowed, (name, method, r.status_code)
        if not allowed and method != "HEAD":
            assert _refused(r), (name, method, r.text)


@pytest.mark.parametrize("name", CREDENTIALS)
async def test_home_callers_are_untouched(monkeypatch, name) -> None:
    async def never(*_a, **_k):
        raise AssertionError("the gate must not look at a home caller")

    monkeypatch.setattr(outside_gate, "admit_request", never)
    kw = CREDENTIALS[name][0]
    for method in ("GET", "POST"):
        assert (await _call(method, peer=HOME_V4, **kw)).status_code == 200


async def test_media_cookie_reads_only(monkeypatch) -> None:
    install_fake_db(monkeypatch, admin=True, device_token=DEVICE)

    async def good(conn) -> bool:
        return conn.headers.get("cookie") == "m=1"

    monkeypatch.setattr(admin_auth, "media_cookie_passes", good)
    assert (await _call("GET", headers={"Cookie": "m=1"})).status_code == 200
    assert _refused(await _call("POST", headers={"Cookie": "m=1"}))


async def test_a_refused_token_is_told_in_the_words_the_apps_read(monkeypatch) -> None:
    install_fake_db(monkeypatch, admin=True, device_token=DEVICE)
    r = await _call("GET", headers={HEADER: "rotated"})
    assert r.json() == {"detail": "X-Device-Token or admin session required",
                        "code": "outside_home"}


def test_an_origin_that_is_no_address_is_not_the_dashboard(monkeypatch) -> None:
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN}, device_token=DEVICE)

    def origin_ok(conn) -> bool:
        raise ValueError("Invalid IPv6 URL")

    client = TestClient(_gated(origin_ok=origin_ok), client=(PUBLIC_V4, 5000),
                        cookies={COOKIE: ADMIN})
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/sock"):
            pass


async def test_nothing_before_setup(monkeypatch) -> None:
    """The pre-setup grace never counts from outside, whatever is shown."""
    install_fake_db(monkeypatch, admin=False, sessions={ADMIN}, device_token=DEVICE)
    for kw, _r, _w in CREDENTIALS.values():
        for method in ("GET", "POST"):
            assert _refused(await _call(method, **kw)), (kw, method)
    assert (await _call("GET", "/open")).status_code == 200


async def test_the_refusal_is_the_same_before_and_after_setup(monkeypatch) -> None:
    state = install_fake_db(monkeypatch, admin=False, device_token=DEVICE)
    before = await _call("GET")
    state.admin = True
    after = await _call("GET")
    assert (before.status_code, before.content) == (after.status_code, after.content)


async def test_a_browser_opening_a_page_gets_words(monkeypatch) -> None:
    install_fake_db(monkeypatch, admin=True)
    r = await _call("GET", headers={"Accept": "text/html,*/*"})
    assert r.status_code == 401 and outside_gate.MESSAGE in r.text
    assert r.headers["content-type"].startswith("text/html")


async def test_wrong_tokens_from_outside_are_counted_once(monkeypatch) -> None:
    install_fake_db(monkeypatch, admin=True, device_token=DEVICE)
    seen: list[str] = []
    real = admin_auth.DEVICE_TOKEN_BACKOFF.record_failure
    monkeypatch.setattr(admin_auth.DEVICE_TOKEN_BACKOFF, "record_failure",
                        lambda source: (seen.append(source), real(source))[1])
    await _call("GET", headers={HEADER: "nope"})
    assert seen == [PUBLIC_V4]
    for _ in range(12):
        r = await _call("GET", headers={HEADER: "nope"})
    assert r.status_code == 429 and r.json()["code"] == "outside_home"
    assert r.headers["Retry-After"]


async def test_a_database_that_does_not_answer_is_503(monkeypatch) -> None:
    async def broken(_s):
        raise OSError("down")

    install_fake_db(monkeypatch, admin=True, device_token=DEVICE)
    monkeypatch.setattr(admin_auth, "has_admin_auth", broken)
    r = await _call("GET", headers={HEADER: DEVICE})
    assert r.status_code == 503 and r.headers["Retry-After"]
    assert (await _call("GET", peer=HOME_V4)).status_code == 200


async def test_a_refusal_is_noted_for_health(monkeypatch) -> None:
    install_fake_db(monkeypatch, admin=True, device_token=DEVICE)
    await _call("GET", headers={HEADER: DEVICE})
    assert outside_gate.last_refused_at() is None
    await _call("GET")
    assert outside_gate.last_refused_at()


@pytest.mark.parametrize(("headers", "cookies", "query", "allowed"), [
    ({}, None, "", False),
    ({HEADER: DEVICE}, None, "", True),
    ({}, None, f"?token={DEVICE}", True),
    ({}, None, "?token=nope", False),
    ({}, None, f"?device_token={DEVICE}", True),
    (bearer(ADMIN), None, "", True),
    ({}, {COOKIE: ADMIN}, "", True),
])
def test_outside_sockets(monkeypatch, headers, cookies, query, allowed) -> None:
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN}, device_token=DEVICE)
    client = TestClient(_gated(), client=(PUBLIC_V4, 5000), cookies=cookies)
    if allowed:
        with client.websocket_connect("/sock" + query, headers=headers):
            pass
        return
    with pytest.raises(WebSocketDisconnect) as e:
        with client.websocket_connect("/sock" + query, headers=headers):
            pass
    assert e.value.code == 1008


def test_an_outside_socket_cookie_needs_its_own_page(monkeypatch) -> None:
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN}, device_token=DEVICE)
    client = TestClient(_gated(origin_ok=lambda conn: False), client=(PUBLIC_V4, 5000),
                        cookies={COOKIE: ADMIN})
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/sock"):
            pass


# ─── guards ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("module", [
    "domovoi/outside_gate.py", "domovoi/onlink.py", "web/backend/outside_policy.py",
    "domovoi/core_outside_policy.py",
])
def test_the_gate_has_no_test_or_debug_way_in(module) -> None:
    source = (REPO / module).read_text(encoding="utf-8")
    for word in ("testclient", "TestClient", "os.environ", "getenv", "pytest", "settings."):
        assert word not in source, (module, word)


def test_both_listeners_are_ipv4_only_by_default() -> None:
    """The outside gate's "a default install never sees a global IPv6 caller"
    (domovoi/outside_gate.py, docs/SECURITY_PRIVACY.md) depends on this. If a
    listener is to take IPv6, look at the gate again first: many home networks
    give every device a global address, and on-link can't be told on every
    host (the Mac install's VM, a house with several /64s)."""
    web = (REPO / "web" / "backend" / "main.py").read_text(encoding="utf-8")
    assert '_HOST = os.environ.get("WEB_HOST", "0.0.0.0")' in web
    core = ast.parse((REPO / "domovoi" / "main.py").read_text(encoding="utf-8"))
    hosts = [
        ast.literal_eval(kw.value)
        for node in ast.walk(core)
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "run"
        and getattr(getattr(node.func, "value", None), "id", "") == "uvicorn"
        for kw in node.keywords if kw.arg == "host"
    ]
    assert hosts == ["0.0.0.0"]
