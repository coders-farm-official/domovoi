"""F-P018: an ICY stream whose metadata block starts on a 4096-byte
boundary read as "no ICY".

``_read_metadata_block`` read the stream in 4096-byte chunks. When the
audio/metadata boundary fell at a chunk's very end (``icy-metaint: 4096``,
Testing's fixture stream) or a metadata block ran past the chunk it began
in, it asked the response for more bytes through a SECOND ``aiter_raw()``,
and httpx refuses a second read of a streamed response (StreamConsumed).
That landed in the catch-all: ``supported=False``, so the poller counted a
working ICY station as a miss and, after a few, set icy_supported=false.
A metaint of 5000 (the harness's own server) put the boundary mid-chunk
and the small block fit, which is why that one worked.

DB-free: DNS faked public, the station an httpx MockTransport streaming
the body in the pieces given.
"""

from __future__ import annotations

import ipaddress
from typing import Any

import httpx
import pytest

from domovoi.sdk import net_safety

from domovoi_plugin_radio.clients.icy_metadata import RealIcyClient

TITLE = "Fixture Band - Lantern Song"


def _meta(title: str) -> bytes:
    if not title:
        return b"\x00"
    body = f"StreamTitle='{title}';".encode()
    n = (len(body) + 15) // 16
    return bytes([n]) + body.ljust(n * 16, b"\x00")


def _icy_body(metaint: int, blocks: list[bytes], audio: bytes = b"\x55") -> bytes:
    out = b""
    for block in blocks:
        out += audio * metaint + block
    return out + audio * metaint


@pytest.fixture()
def station(monkeypatch):
    """``station(metaint, body, pieces)``: serve ``body`` with that
    icy-metaint, in pieces of ``pieces`` bytes (the network's own
    chunking)."""
    monkeypatch.setattr(net_safety, "resolve_host",
                        lambda host: [ipaddress.ip_address("93.184.216.34")])
    real = httpx.AsyncClient

    def serve(metaint: int, body: bytes, pieces: int):
        async def stream():
            for i in range(0, len(body), pieces):
                yield body[i:i + pieces]

        def answer(request: httpx.Request) -> httpx.Response:
            assert request.headers.get("icy-metadata") == "1"
            return httpx.Response(200, headers={"icy-metaint": str(metaint),
                                                "content-type": "audio/mpeg"},
                                  content=stream())

        def client(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
            kwargs["transport"] = httpx.MockTransport(answer)
            return real(*args, **kwargs)

        monkeypatch.setattr(httpx, "AsyncClient", client)

    return serve


@pytest.mark.parametrize("pieces", [417, 4096, 4097, 65536])
async def test_metaint_4096_reads_the_title(station, pieces) -> None:
    """Testing's fixture: metaint 4096, a StreamTitle block every interval."""
    station(4096, _icy_body(4096, [_meta(TITLE)] * 3), pieces)
    result = await RealIcyClient().fetch("http://fixture.example/icy.mp3")
    assert result.error is None, result.error
    assert result.supported is True
    assert result.stream_title == TITLE


@pytest.mark.parametrize("metaint", [4096, 8192, 16000])
async def test_an_empty_first_block_is_supported_with_no_title(station, metaint) -> None:
    station(metaint, _icy_body(metaint, [b"\x00", _meta(TITLE)]), 1000)
    result = await RealIcyClient().fetch("http://fixture.example/live")
    assert result.supported is True and result.error is None, result.error
    assert result.stream_title is None


@pytest.mark.parametrize("metaint", [4000, 4090, 5000, 8191])
async def test_a_block_that_runs_past_its_chunk_is_read_whole(station, metaint) -> None:
    """A long title whose block crosses a 4096-byte chunk edge."""
    long_title = "Artist - " + "x" * 300
    station(metaint, _icy_body(metaint, [_meta(long_title)] * 2), 4096)
    result = await RealIcyClient().fetch("http://fixture.example/live")
    assert result.error is None, result.error
    assert result.supported is True
    assert result.stream_title == long_title


async def test_a_stream_without_the_header_is_still_unsupported(station, monkeypatch) -> None:
    real = httpx.AsyncClient

    def client(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = httpx.MockTransport(
            lambda request: httpx.Response(200, content=b"\x55" * 9000))
        return real(*args, **kwargs)

    monkeypatch.setattr(net_safety, "resolve_host",
                        lambda host: [ipaddress.ip_address("93.184.216.34")])
    monkeypatch.setattr(httpx, "AsyncClient", client)
    result = await RealIcyClient().fetch("http://fixture.example/noicy.mp3")
    assert result.supported is False and result.error == "no icy-metaint header"


async def test_a_boundary_past_the_audio_budget_is_unreachable_not_unsupported(station) -> None:
    station(300_000, b"\x55" * 280_000, 4096)
    result = await RealIcyClient().fetch("http://fixture.example/live")
    assert result.supported is True and result.stream_title is None
    assert result.error == "metadata block unreachable"
