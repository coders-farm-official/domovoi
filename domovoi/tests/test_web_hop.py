"""On a WSL host, loopback is every program on the Windows PC: the core
believes a forwarded address only from the dashboard, which proves itself
with a secret (WIN-1, WIN-7; domovoi/web_hop.py)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from domovoi import admin_auth, host_kind, web_hop
from domovoi.webkit import CoreClient
from web.backend import domovoi_client


@pytest.fixture
def secret_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(admin_auth, "CONFIG_DIR", tmp_path)
    return tmp_path


def _host(monkeypatch, kind: str) -> None:
    monkeypatch.setattr(host_kind, "host_kind", lambda: kind)


def _app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(web_hop.WebHopMiddleware)

    @app.get("/who")
    def who(request: Request) -> dict:
        return {
            "peer": request.client.host,
            "source": admin_auth.request_source(request),
            "agent": admin_auth.request_user_agent(request),
            "secret_seen": web_hop.HEADER.lower() in request.headers,
        }

    return app


def _who(headers: dict[str, str], peer: str = "127.0.0.1") -> dict:
    client = TestClient(_app(), client=(peer, 50000))
    return client.get("/who", headers={"User-Agent": "hop", **headers}).json()


FORWARDED = {"X-Forwarded-For": "192.168.1.77", "X-Forwarded-User-Agent": "a phone"}


def test_on_wsl_a_loopback_caller_cannot_name_its_own_address(secret_dir, monkeypatch):
    _host(monkeypatch, "wsl")
    for n in range(3):
        got = _who({"X-Forwarded-For": f"10.0.0.{n}", "X-Forwarded-User-Agent": "made up"})
        assert got["source"] == got["peer"] == "127.0.0.1"
        assert got["agent"] == "hop"


def test_on_wsl_the_dashboard_hop_carries_the_callers_address(secret_dir, monkeypatch):
    _host(monkeypatch, "wsl")
    got = _who({**FORWARDED, **web_hop.hop_headers("http://localhost:6370")})
    assert got == {"peer": "192.168.1.77", "source": "192.168.1.77", "agent": "a phone",
                   "secret_seen": False}


@pytest.mark.parametrize("presented", ["", "x" * 64])
def test_on_wsl_a_wrong_secret_is_no_secret(secret_dir, monkeypatch, presented):
    _host(monkeypatch, "wsl")
    web_hop.load_or_create()
    got = _who({**FORWARDED, web_hop.HEADER: presented})
    assert got["source"] == "127.0.0.1" and got["agent"] == "hop" and not got["secret_seen"]


def test_on_wsl_the_secret_is_no_use_from_the_network(secret_dir, monkeypatch):
    _host(monkeypatch, "wsl")
    got = _who({**FORWARDED, **web_hop.hop_headers("http://127.0.0.1:6370")}, peer="192.168.1.50")
    assert got["source"] == got["peer"] == "192.168.1.50" and got["agent"] == "hop"


def test_on_linux_loopback_is_trusted_as_before(secret_dir, monkeypatch):
    _host(monkeypatch, "linux")
    assert _who(FORWARDED)["source"] == "192.168.1.77"
    assert web_hop.hop_headers("http://localhost:6370") == {}
    assert web_hop.proxy_headers_enabled()
    _host(monkeypatch, "wsl")
    assert not web_hop.proxy_headers_enabled()


def test_the_secret_is_made_once_and_replaced_only_when_damaged(secret_dir):
    first = web_hop.load_or_create()
    assert first and len(first) == 64 and web_hop.load_or_create() == first
    web_hop.secret_path().write_text("short", encoding="ascii")
    second = web_hop.load_or_create()
    assert second and len(second) == 64 and second != first
    assert [p.name for p in secret_dir.iterdir()] == [web_hop.SECRET_NAME]


def test_the_core_makes_a_new_secret_at_each_start(secret_dir, monkeypatch):
    _host(monkeypatch, "wsl")
    captured = web_hop.hop_headers("http://localhost:6370")
    web_hop.renew()
    assert _who({**FORWARDED, **captured})["source"] == "127.0.0.1"
    assert _who({**FORWARDED, **web_hop.hop_headers("http://localhost:6370")})["source"] == "192.168.1.77"
    before = web_hop.load_or_create()
    _host(monkeypatch, "linux")
    web_hop.renew()
    assert web_hop.load_or_create() == before


def test_what_a_proxy_on_the_pc_says_only_ever_takes_away(secret_dir, monkeypatch):
    from domovoi import local_peer

    relayed = SimpleNamespace(headers={"x-forwarded-for": "203.0.113.9"},
                              client=SimpleNamespace(host="127.0.0.1"))
    _host(monkeypatch, "wsl")
    assert web_hop.claimed_address(relayed) == "203.0.113.9"
    hop = {"X-Forwarded-For": web_hop.forwarded_for(relayed),
           **web_hop.hop_headers("http://localhost:6370")}
    # The core keys on this PC, and never takes it for someone at this PC.
    assert _who(hop)["source"] == "127.0.0.1"
    assert not local_peer.relayed_from_this_pc(SimpleNamespace(
        headers={"x-forwarded-for": web_hop.forwarded_for(relayed)},
        client=SimpleNamespace(host="127.0.0.1")))
    lan = SimpleNamespace(headers={"x-forwarded-for": "10.0.0.1"},
                          client=SimpleNamespace(host="192.168.1.77"))
    assert web_hop.claimed_address(lan) is None and web_hop.forwarded_for(lan) == "192.168.1.77"
    _host(monkeypatch, "linux")
    assert web_hop.claimed_address(relayed) is None


def test_the_secret_is_not_in_a_house_backup():
    from domovoi.house_backup import contents

    assert contents.home_skipped(web_hop.SECRET_NAME)


def test_the_secret_never_goes_to_another_machine(secret_dir, monkeypatch):
    _host(monkeypatch, "wsl")
    assert web_hop.hop_headers("http://192.168.1.20:6370") == {}
    assert web_hop.HEADER in web_hop.hop_headers("http://[::1]:6370")


def test_both_dashboard_hops_add_it_with_the_address(secret_dir, monkeypatch):
    _host(monkeypatch, "wsl")
    monkeypatch.setenv("DOMOVOI_URL", "http://127.0.0.1:6370")
    request = SimpleNamespace(headers={}, client=SimpleNamespace(host="192.168.1.77"))
    core_pages = domovoi_client.auth_forward_headers(request)
    plugin_pages = CoreClient._auth_headers(request)
    for headers in (core_pages, plugin_pages):
        assert headers["X-Forwarded-For"] == "192.168.1.77"
        assert headers[web_hop.HEADER] == web_hop.load_or_create()


def test_the_core_takes_the_hop_before_anything_else():
    from domovoi.main import app

    assert app.user_middleware[0].cls is web_hop.WebHopMiddleware


# ── "home network only" on the core (calls, kids' room listen-in) ────────

_LAN, _PUBLIC = "192.168.1.50", "203.0.113.9"
_SOCKETS = ["/v1/calls/listen", "/v1/calls/" + "A" * 43 + "/audio", "/v1/kids-listen/nursery"]


def _refusal(monkeypatch, path: str, peer: str, headers: dict[str, str] | None = None) -> str:
    """The code the core's own socket route refuses with, through its real
    middleware. The sign-in check that follows the home check is stubbed, so
    "setup_required" means the caller passed as being at home."""
    from domovoi import main

    codes: list[str] = []

    async def refuse(ws, code: str, detail: str) -> None:
        codes.append(code)
        await ws.accept()
        await ws.close(code=1008)

    async def admission(ws) -> str:
        return "setup_required"

    monkeypatch.setattr(main, "_refuse_ws", refuse)
    monkeypatch.setattr(main.admin_auth_mod, "live_mic_websocket_admission", admission)
    client = TestClient(main.app, client=(peer, 50000))
    with client.websocket_connect(path, headers=headers or {}) as ws:
        with pytest.raises(WebSocketDisconnect):
            ws.receive_text()
    return codes[0]


@pytest.mark.parametrize("path", _SOCKETS)
def test_on_wsl_a_tunnel_that_labels_an_outside_caller_is_not_home(secret_dir, monkeypatch, path):
    _host(monkeypatch, "wsl")
    proof = web_hop.hop_headers("http://localhost:6370")
    outside = [
        {"X-Forwarded-For": _PUBLIC},                                 # cloudflared, tailscale serve
        {"X-Forwarded-For": f"{_LAN}, {_PUBLIC}"},
        {"X-Forwarded-For": f"{_PUBLIC}, {_LAN}"},
        {"X-Forwarded-For": "unknown"},
        {"X-Forwarded-For": ""},
        {"X-Forwarded-For": f"{_LAN}:443"},
        {"X-Real-IP": _LAN},                                          # a label, but no X-Forwarded-For
        {"Forwarded": f"for={_LAN}"},
        {"X-Forwarded-Host": "house.example.com"},
        {"X-Forwarded-For": _LAN, "X-Real-IP": _PUBLIC},
        {"X-Forwarded-For": _LAN, "Forwarded": f'for="{_PUBLIC}:4711";proto=https'},
        {"X-Forwarded-For": _LAN, "Forwarded": "for=_hidden"},
        {"X-Forwarded-For": f"{_PUBLIC}, 127.0.0.1", **proof},
        {"X-Forwarded-For": _PUBLIC, **proof},
    ]
    for headers in outside:
        assert _refusal(monkeypatch, path, "127.0.0.1", headers) == "not_home_network", headers
    assert _refusal(monkeypatch, path, "::1", {"X-Forwarded-For": _PUBLIC}) == "not_home_network"
    assert _refusal(monkeypatch, path, _PUBLIC) == "not_home_network"


@pytest.mark.parametrize("path", _SOCKETS)
def test_on_wsl_an_unlabelled_loopback_caller_is_home_as_before(secret_dir, monkeypatch, path):
    """Nothing has shown that every house's LAN phones arrive with their own
    address, so this must not be able to lock a household out."""
    _host(monkeypatch, "wsl")
    assert _refusal(monkeypatch, path, "127.0.0.1") == "setup_required"
    assert _refusal(monkeypatch, path, "::1") == "setup_required"
    for headers in ({"X-Forwarded-For": _LAN},
                    {"X-Forwarded-For": f"{_LAN}, 10.0.0.2", "X-Real-IP": _LAN,
                     "Forwarded": f"for={_LAN};proto=https", "X-Forwarded-Host": "domovoi.local"}):
        assert _refusal(monkeypatch, path, "127.0.0.1", headers) == "setup_required", headers


def test_every_forwarded_for_line_is_read(secret_dir, monkeypatch):
    """A proxy may add its own line after one the caller sent."""
    _host(monkeypatch, "wsl")

    def conn(*values: str, scope: dict | None = None) -> Request:
        return Request({"type": "http", "client": ("127.0.0.1", 1), **(scope or {}),
                        "headers": [(b"x-forwarded-for", v.encode()) for v in values]})

    for proved in ({}, {web_hop.SCOPE_KEY: True}):
        assert web_hop.home_caller(conn(_LAN, "10.0.0.2", scope=proved))
        assert not web_hop.home_caller(conn(_LAN, _PUBLIC, scope=proved))
        assert not web_hop.home_caller(conn(_PUBLIC, _LAN, scope=proved))
    assert web_hop.claimed_address(conn(_LAN, _PUBLIC)) == _PUBLIC


def test_the_first_lan_socket_is_logged_once_and_without_its_address(monkeypatch, caplog):
    def conn(host: str, **scope) -> Request:
        return Request({"type": "http", "client": (host, 1), "headers": [], **scope})

    _host(monkeypatch, "wsl")
    monkeypatch.setattr(web_hop, "_lan_seen", False)
    caplog.set_level("INFO", logger="domovoi.web_hop")
    for quiet in (conn("127.0.0.1"), conn("::1"), conn("testclient"),
                  conn(_LAN, **{web_hop.SCOPE_KEY: True})):
        web_hop.note_lan_caller(quiet)
    assert not caplog.records
    web_hop.note_lan_caller(conn(_LAN))
    web_hop.note_lan_caller(conn("10.0.0.2"))
    assert [r.getMessage() for r in caplog.records] == [
        "LAN callers reach this house with their own addresses"]
    monkeypatch.setattr(web_hop, "_lan_seen", False)
    _host(monkeypatch, "linux")
    caplog.clear()
    web_hop.note_lan_caller(conn(_LAN))
    assert not caplog.records


@pytest.mark.parametrize("path", _SOCKETS)
def test_on_wsl_callers_at_home_still_pass(secret_dir, monkeypatch, path):
    _host(monkeypatch, "wsl")
    assert _refusal(monkeypatch, path, _LAN) == "setup_required"
    proof = web_hop.hop_headers("http://localhost:6370")
    for forwarded in (_LAN, "127.0.0.1"):        # a phone, and the PC's own browser
        headers = {"X-Forwarded-For": forwarded, **proof}
        assert _refusal(monkeypatch, path, "127.0.0.1", headers) == "setup_required", forwarded


@pytest.mark.parametrize("path", _SOCKETS)
def test_on_linux_the_home_check_is_unchanged(secret_dir, monkeypatch, path):
    _host(monkeypatch, "linux")
    assert _refusal(monkeypatch, path, "127.0.0.1") == "setup_required"
    assert _refusal(monkeypatch, path, _LAN) == "setup_required"
    assert _refusal(monkeypatch, path, _PUBLIC) == "not_home_network"


@pytest.mark.parametrize("kind, peer, expected", [
    ("wsl", "127.0.0.1", "https"), ("wsl", _LAN, "http"), ("linux", "127.0.0.1", "http")])
def test_an_https_proxy_on_the_pc_still_names_the_scheme(monkeypatch, kind, peer, expected):
    """The sign-in resume compares it with the page's Origin. Only the scheme
    is taken: the caller's address stays the connection's own."""
    _host(monkeypatch, kind)
    app = FastAPI()
    app.add_middleware(web_hop.ForwardedProtoMiddleware)

    @app.get("/s")
    def s(request: Request) -> list:
        return [request.url.scheme, request.client.host]

    got = TestClient(app, client=(peer, 50000)).get(
        "/s", headers={"X-Forwarded-Proto": "https", "X-Forwarded-For": _PUBLIC}).json()
    assert got == [expected, peer]


def test_the_dashboard_has_it_outside_everything_that_reads_the_request():
    from web.backend.main import app
    from web.backend.middleware import SecurityHeadersMiddleware

    assert [m.cls for m in app.user_middleware[:2]] == [
        SecurityHeadersMiddleware, web_hop.ForwardedProtoMiddleware]
