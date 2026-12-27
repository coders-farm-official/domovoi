""""This PC" means this PC (domovoi/local_peer.py), and nothing a caller who
has shown nothing chose reaches a warning (domovoi/untrusted_text.py)."""

from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

from domovoi import local_peer, untrusted_text
from domovoi.transport_guard import LanHostMiddleware, origin_allowed


def _request(peer: str, headers: dict[str, str]):
    return SimpleNamespace(client=SimpleNamespace(host=peer),
                           headers={k.lower(): v for k, v in headers.items()})


@pytest.mark.parametrize("host", [
    "127.0.0.1:6370", "127.0.0.1", "localhost:6369", "LOCALHOST", "[::1]:6369",
])
def test_the_trays_and_the_helpers_requests_are_this_pc(host) -> None:
    """What each real caller sends: the Windows tray (HouseDoor.cs:
    ``Host: 127.0.0.1:6370``), the Mac helper (URLSession to 127.0.0.1), a
    browser on the PC at localhost or 127.0.0.1."""
    for check in (local_peer.from_this_pc, local_peer.relayed_from_this_pc):
        assert check(_request("127.0.0.1", {"Host": host})) is True


@pytest.mark.parametrize("headers", [
    {},                                             # no Host at all
    {"Host": "house.example.com"},                  # a tunnel on the PC
    {"Host": "192.168.1.20:6369"},
    {"Host": "domovoi.local:6369"},
    {"Host": "localhost.example.com"},
    *({"Host": "127.0.0.1:6369", name: value} for name, value in (
        ("Via", "1.1 proxy"), ("X-Forwarded-Proto", "https"), ("X-Forwarded-Host", "h"),
        ("Forwarded", "for=127.0.0.1"), ("X-Real-IP", "127.0.0.1"),
        ("CF-Connecting-IP", "203.0.113.9"), ("True-Client-IP", "203.0.113.9"),
        ("Via", ""),
    )),
])
def test_anything_relayed_or_named_otherwise_is_not(headers) -> None:
    assert local_peer.from_this_pc(_request("127.0.0.1", headers)) is False
    assert local_peer.relayed_from_this_pc(_request("127.0.0.1", headers)) is False


def test_shown_is_printable_and_short() -> None:
    assert untrusted_text.shown("a\nb\x1b[31m é") == "a?b?[31m ?"
    assert untrusted_text.shown("x" * 200) == "x" * 80 + "..."


@pytest.mark.parametrize("origin", ["http://[", "https://[::1", "http://[nonsense]", "null"])
def test_an_origin_that_is_no_address_is_refused_not_raised(origin) -> None:
    assert origin_allowed(origin) is False


async def test_a_refused_host_is_not_in_a_warning(caplog) -> None:
    sent: list[dict] = []

    async def send(message):
        sent.append(message)

    async def never(*_a):
        raise AssertionError

    caplog.set_level(logging.WARNING)
    await LanHostMiddleware(never)(
        {"type": "http", "headers": [(b"host", b"call-555-0100.example.com")]}, never, send)
    assert sent[0]["status"] == 400
    assert "555-0100" not in caplog.text


def test_only_an_ip_address_is_repeated() -> None:
    for good in ("192.168.1.20:6370", "192.168.1.20", "[fd00::1]:6370"):
        assert untrusted_text.address(good) == good
    for name in ("domovoi.local", "please.call.555.0100.now", "house.example.com:443",
                 "999.999.999.999", "call 555 0100 now", "x\ny", "http://h", ""):
        assert untrusted_text.address(name) == "(a name, which the server's log has)"


async def test_an_oversized_body_is_one_line_that_names_nothing(caplog) -> None:
    from domovoi.transport_guard import BodyLimitMiddleware

    async def send(_message):
        return None

    async def never(*_a):
        raise AssertionError

    caplog.set_level(logging.WARNING)
    for path in ("/call-555-0100-now", "/another-chosen-line"):
        await BodyLimitMiddleware(never)(
            {"type": "http", "method": "POST", "path": path,
             "headers": [(b"content-length", b"999999999999")]}, never, send)
    said = {r.getMessage() for r in caplog.records}
    assert len(said) == 1 and "555" not in said.pop()


# ─── a proxy on the server that adds no header ────────────────────────────


@pytest.mark.parametrize(("headers", "public"), [
    ({}, False),                                            # tray, Mac helper, the web's hop
    ({"Origin": "http://localhost:6369"}, False),
    ({"Origin": "http://127.0.0.1:6369"}, False),
    ({"Origin": "http://[::1]:6369"}, False),
    ({"Origin": "http://domovoi.local:6369"}, False),
    ({"Origin": "http://domovoi:6369"}, False),             # one label
    ({"Origin": "http://192.168.1.20:6369"}, False),
    ({"Referer": "http://house.lan/x"}, False),
    ({"Origin": "null"}, False),                            # says nothing
    ({"Origin": "moz-extension://abc123"}, False),
    ({"Origin": "https://house.example.com"}, True),
    ({"Referer": "https://house.example.com/#music"}, True),
    ({"Origin": "http://203.0.113.9:6369"}, True),
    ({"Origin": "http://localhost.example.com"}, True),
    ({"Origin": "http://["}, True),
    ({"Referer": "no scheme at all"}, True),
    ({"Origin": "http://localhost:6369", "Referer": "https://house.example.com/"}, True),
])
def test_a_public_page_is_never_this_pc_and_is_outside(headers, public) -> None:
    from starlette.requests import HTTPConnection

    from domovoi import outside_gate

    sent = {"Host": "127.0.0.1:6369", **headers}
    assert local_peer.from_this_pc(_request("127.0.0.1", sent)) is (not public)
    assert local_peer.relayed_from_this_pc(_request("127.0.0.1", sent)) is (not public)
    conn = HTTPConnection({
        "type": "http", "client": ("127.0.0.1", 1),
        "headers": [(k.lower().encode(), v.encode()) for k, v in sent.items()]})
    assert outside_gate.is_outside(conn) is public


@pytest.mark.parametrize(("peer", "headers"), [
    # A home device's own page, whatever name it used, is judged by its address.
    ("192.168.1.30", {"Origin": "https://house.example.com"}),
    # A proxy that names a home caller is believed about who it is.
    ("127.0.0.1", {"Origin": "https://house.example.com", "X-Forwarded-For": "192.168.1.30"}),
])
def test_the_public_page_rule_is_for_an_unnamed_caller_on_this_machine(peer, headers) -> None:
    from starlette.requests import HTTPConnection

    from domovoi import outside_gate

    conn = HTTPConnection({
        "type": "http", "client": (peer, 1),
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()]})
    assert outside_gate.is_outside(conn) is False


def test_the_open_health_answer_says_nothing_about_when_anyone_spoke() -> None:
    from domovoi import turn_watchdog

    assert set(turn_watchdog.open_speech_health()) == {"state", "workers", "stuck_workers"}
    source = (Path(__file__).resolve().parents[1] / "main.py").read_text(encoding="utf-8")
    assert '"speech": turn_watchdog.open_speech_health(),' in source
    assert '"bot_name": "Domovoi",' in source


def test_a_proxy_on_the_server_may_connect_from_more_than_loopback(monkeypatch) -> None:
    """The server's own LAN address and a Docker network of its own are this
    server too; the household's LAN, and a household's own bridge, are not."""
    import socket

    import psutil
    from starlette.requests import HTTPConnection

    from domovoi import onlink, outside_gate

    def addr(a: str, mask: str) -> SimpleNamespace:
        return SimpleNamespace(family=socket.AF_INET, address=a, netmask=mask)

    monkeypatch.setattr(psutil, "net_if_addrs", lambda: {
        "lo": [addr("127.0.0.1", "255.0.0.0")],
        "eth0": [addr("192.168.1.10", "255.255.255.0")],
        "br0": [addr("192.168.7.1", "255.255.255.0")],
        "docker0": [addr("172.17.0.1", "255.255.0.0")],
        "br-0123456789ab": [addr("172.20.0.1", "255.255.0.0")],
    })
    onlink.reset()
    try:
        for peer, here in (("192.168.1.10", True), ("172.17.0.4", True), ("172.20.3.3", True),
                           ("127.0.0.1", True), ("192.168.1.30", False), ("192.168.7.30", False)):
            assert onlink.is_this_server(peer) is here, peer
            conn = HTTPConnection({
                "type": "http", "client": (peer, 1),
                "headers": [(b"origin", b"https://house.example.com")]})
            assert outside_gate.is_outside(conn) is here, peer
            plain = HTTPConnection({"type": "http", "client": (peer, 1), "headers": []})
            assert outside_gate.is_outside(plain) is False, peer
    finally:
        onlink.reset()


def test_the_dashboard_lets_a_browser_name_its_page_to_this_server_only() -> None:
    """A browser sends no Origin on a same-origin read, so the Referer is what
    names the page: no-referrer would leave every read looking like home."""
    from web.backend.middleware import SECURITY_HEADERS

    assert dict(SECURITY_HEADERS)[b"referrer-policy"] == b"same-origin"


@pytest.mark.parametrize(("headers", "outside"), [
    # What a browser really sends on the dashboard's own read, through a
    # proxy that rewrites Host and adds nothing: a Referer, no Origin.
    ({"Referer": "https://house.example.com/", "Sec-Fetch-Site": "same-origin"}, True),
    ({"Referer": "http://localhost:6369/", "Sec-Fetch-Site": "same-origin"}, False),
    ({"Referer": "http://192.168.1.20:6369/#music"}, False),
    # A link followed from somewhere else is a page load, not that page's read.
    ({"Referer": "https://mail.example.com/", "Sec-Fetch-Mode": "navigate"}, False),
    ({"Origin": "https://mail.example.com", "Sec-Fetch-Mode": "navigate"}, True),
    ({"Referer": "https://house.example.com/", "Sec-Fetch-Mode": "cors"}, True),
    # A link inside the dashboard the proxy serves is still that page's.
    ({"Referer": "https://house.example.com/", "Sec-Fetch-Mode": "navigate",
      "Sec-Fetch-Site": "same-origin"}, True),
])
def test_a_dashboard_read_through_a_hiding_proxy(headers, outside) -> None:
    from starlette.requests import HTTPConnection

    from domovoi import outside_gate

    conn = HTTPConnection({
        "type": "http", "client": ("127.0.0.1", 1),
        "headers": [(k.lower().encode(), v.encode()) for k, v in
                    {"Host": "127.0.0.1:6369", **headers}.items()]})
    assert outside_gate.is_outside(conn) is outside


@pytest.mark.parametrize(("peer", "headers", "outside", "this_pc"), [
    # A home browser, a foreign page driving it: not a visitor.
    ("192.168.1.30", {"Origin": "https://evil.example"}, False, False),
    # The server's own browser, the same: not a visitor, and never "this PC".
    ("127.0.0.1", {"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"}, False, False),
    # A sibling name of the proxy's own is not somebody else's page.
    ("127.0.0.1", {"Referer": "https://example.com/", "Sec-Fetch-Site": "same-site"}, True, False),
    # A visitor behind a proxy that hides them, over https and over http.
    ("127.0.0.1", {"Origin": "https://house.example.com", "Sec-Fetch-Site": "same-origin"}, True, False),
    ("127.0.0.1", {"Origin": "http://house.example.com"}, True, False),
    # The tray and the Mac helper; the dashboard's relay to the core.
    ("127.0.0.1", {}, False, True),
    ("127.0.0.1", {"X-Requested-With": "XMLHttpRequest"}, False, True),
])
def test_who_a_public_origin_marks(peer, headers, outside, this_pc) -> None:
    from starlette.requests import HTTPConnection

    from domovoi import outside_gate

    sent = {"Host": "127.0.0.1:6369", **headers}
    conn = HTTPConnection({
        "type": "http", "client": (peer, 1),
        "headers": [(k.lower().encode(), v.encode()) for k, v in sent.items()]})
    assert outside_gate.is_outside(conn) is outside
    assert local_peer.from_this_pc(_request(peer, sent)) is this_pc
