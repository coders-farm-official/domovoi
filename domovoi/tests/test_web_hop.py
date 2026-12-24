"""On a WSL host, loopback is every program on the Windows PC: the core
believes a forwarded address only from the dashboard, which proves itself
with a secret (WIN-1, WIN-7; domovoi/web_hop.py)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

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
