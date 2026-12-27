""""This PC" means this PC (domovoi/local_peer.py), and nothing a caller who
has shown nothing chose reaches a warning (domovoi/untrusted_text.py)."""

from __future__ import annotations

import logging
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
