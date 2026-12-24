"""Which stream URLs the radio web tier will store and fetch.

The web process reaches out for a station in exactly one place (the
browser stream proxy), and it stores a URL it will later reach out for in
two (``POST /stations`` favorites one, ``POST /play`` persists a
directory hit so the proxy has an id to resolve). All three go through
the shared outbound-URL check, so a station URL can never point the
server at the house's own services.

DB-free: the router is mounted against a context whose session scope
records that it was opened and refuses — so "no row was written" is an
assertion. ``resolve_host`` is patched, so nothing here touches DNS.
"""

from __future__ import annotations

import ipaddress
from contextlib import asynccontextmanager
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

# Pins USE_STUBS + the *_test DATABASE_URL guard before any domovoi import.
from domovoi.tests.conftest import requires_db  # noqa: F401
from domovoi.webkit import net_safety

from domovoi_plugin_radio import stream_types

PUBLIC_V4 = "93.184.216.34"

# Everything a station row must never be allowed to point at.
REFUSED_STREAM_URLS = [
    "file:///etc/passwd",
    "concat:a.mp3|b.mp3",
    "ftp://kexp.example/stream.mp3",
    "http://localhost:6369/api/config/editable",
    "http://127.0.0.1:6370/v1/admin/snapshot",
    "http://127.1:6391/fm.mp3",
    "http://0x7f000001:6391/fm.mp3",
    "http://[::1]:6370/v1/admin/snapshot",
    "http://10.0.0.5/stream",
    "http://172.16.9.9/stream",
    "http://192.168.1.50/stream",
    "http://169.254.169.254/latest/meta-data/",
    "http://100.64.0.1/stream",
    "http://[fc00::1]/stream",
]


class _DBTouched(Exception):
    """The handler opened a session — i.e. it was about to write."""


class _NoDBContext:
    """WebPluginContext shape whose DB is a tripwire."""

    def __init__(self) -> None:
        import logging

        self.slug = "radio"
        self.log = logging.getLogger("webplugin.radio")
        self.core = None
        self.routers: list[Any] = []
        self.opened = False

    @asynccontextmanager
    async def db_session_scope(self):
        self.opened = True
        raise _DBTouched("handler opened a database session")
        yield  # pragma: no cover

    def add_router(self, router: Any) -> None:
        self.routers.append(router)


@pytest.fixture
def no_db_client(monkeypatch):
    from domovoi_plugin_radio import web as radio_web

    monkeypatch.setattr(
        net_safety,
        "resolve_host",
        lambda host: (
            [ipaddress.ip_address(PUBLIC_V4)]
            if host.lower().endswith("example")
            else []
        ),
    )
    ctx = _NoDBContext()
    radio_web.register_web(ctx)
    app = FastAPI()
    for router in ctx.routers:
        app.include_router(router, prefix="/api/plugins/radio")
    with TestClient(app) as client:
        client.ctx = ctx
        yield client


# ─── POST /stations — favoriting a station (WEB-7) ───────────────────────


@pytest.mark.parametrize("url", REFUSED_STREAM_URLS)
def test_favoriting_a_house_local_stream_is_refused(no_db_client, url) -> None:
    resp = no_db_client.post(
        "/api/plugins/radio/stations",
        json={"name": "Nope", "source": "online", "stream_url": url},
    )
    assert resp.status_code == 400, resp.text
    assert "stream URL" in resp.json()["detail"]
    assert no_db_client.ctx.opened is False


def test_favoriting_a_public_stream_reaches_the_database(no_db_client) -> None:
    """The check is about the URL, not about refusing stations: a real
    stream URL goes straight through to the insert."""
    with pytest.raises(_DBTouched):
        no_db_client.post(
            "/api/plugins/radio/stations",
            json={
                "name": "KEXP",
                "source": "online",
                "stream_url": "http://kexp.example/stream.mp3",
            },
        )
    assert no_db_client.ctx.opened is True


def test_an_fm_station_without_a_stream_url_still_saves(no_db_client) -> None:
    """FM rows carry a frequency and no URL — there is nothing to check,
    and they must keep working."""
    with pytest.raises(_DBTouched):
        no_db_client.post(
            "/api/plugins/radio/stations",
            json={"name": "WKAR", "source": "fm", "frequency_mhz": 90.5},
        )
    assert no_db_client.ctx.opened is True


# ─── POST /play — persisting a directory hit (ADD-4) ─────────────────────


@pytest.mark.parametrize("url", REFUSED_STREAM_URLS)
def test_playing_a_house_local_stream_is_refused(no_db_client, url) -> None:
    """``/play`` writes a row the stream proxy fetches by id, so it is a
    way into the same fetch — and refuses the same URLs."""
    resp = no_db_client.post(
        "/api/plugins/radio/play",
        json={"name": "Nope", "source": "online", "stream_url": url},
    )
    assert resp.status_code == 400, resp.text
    assert "stream URL" in resp.json()["detail"]
    assert no_db_client.ctx.opened is False


def test_playing_a_public_stream_reaches_the_database(no_db_client) -> None:
    with pytest.raises(_DBTouched):
        no_db_client.post(
            "/api/plugins/radio/play",
            json={
                "name": "KEXP",
                "source": "online",
                "stream_url": "http://kexp.example/stream.mp3",
                "external_id": "uuid-kexp",
            },
        )
    assert no_db_client.ctx.opened is True


def test_playing_a_station_by_id_carries_no_url_to_check(no_db_client) -> None:
    """Replaying a row that already exists sends no ``stream_url`` — the
    check has nothing to say, and the request goes through to the row."""
    with pytest.raises(_DBTouched):
        no_db_client.post("/api/plugins/radio/play", json={"station_id": 3})
    assert no_db_client.ctx.opened is True


# ─── PATCH /stations/{id} — editing one afterwards ───────────────────────


def test_editing_a_station_cannot_swap_in_a_house_local_stream(no_db_client) -> None:
    resp = no_db_client.patch(
        "/api/plugins/radio/stations/1",
        json={"stream_url": "http://127.0.0.1:11434/api/tags"},
    )
    assert resp.status_code == 400, resp.text
    assert no_db_client.ctx.opened is False


# ─── GET /stations/{id}/stream — the browser proxy ───────────────────────


class _OneRowSession:
    """Answers the proxy's single SELECT with one station row."""

    def __init__(self, row: tuple[Any, ...] | None) -> None:
        self.row = row

    async def execute(self, statement, params=None):
        outer = self

        class _Result:
            def first(self):
                return outer.row

        return _Result()


@pytest.fixture
def proxy_client(monkeypatch):
    """Router mounted over a session that hands back whatever station row
    the test sets, and an httpx that refuses to be used."""
    from domovoi_plugin_radio import web as radio_web

    monkeypatch.setattr(
        net_safety,
        "resolve_host",
        lambda host: (
            [ipaddress.ip_address(PUBLIC_V4)]
            if host.lower().endswith("example")
            else []
        ),
    )

    holder: dict[str, Any] = {"row": None}

    class _Ctx(_NoDBContext):
        @asynccontextmanager
        async def db_session_scope(self):
            self.opened = True
            yield _OneRowSession(holder["row"])

    import httpx

    def never(*args, **kwargs):  # pragma: no cover — opening IS the failure
        raise AssertionError("the proxy opened an upstream connection")

    monkeypatch.setattr(httpx, "AsyncClient", never)

    ctx = _Ctx()
    radio_web.register_web(ctx)
    app = FastAPI()
    for router in ctx.routers:
        app.include_router(router, prefix="/api/plugins/radio")
    with TestClient(app) as client:
        client.station = lambda **kw: holder.__setitem__(
            "row", (kw.get("name", "Station"), kw.get("source", "online"), kw.get("stream_url"))
        )
        yield client


@pytest.mark.parametrize("url", REFUSED_STREAM_URLS)
def test_the_proxy_refuses_to_fetch_a_house_local_station(proxy_client, url) -> None:
    """Rows written before the check existed (or whose name now points
    somewhere else) are caught here, where the fetch would happen."""
    proxy_client.station(name="Seeded", stream_url=url)
    resp = proxy_client.get("/api/plugins/radio/stations/1/stream")
    assert resp.status_code == 409, resp.text
    assert "Seeded" not in resp.json()["detail"]   # an open route: it names nothing


def test_the_proxy_still_explains_an_fm_row_without_a_url(proxy_client) -> None:
    proxy_client.station(name="WKAR", source="fm", stream_url=None)
    resp = proxy_client.get("/api/plugins/radio/stations/1/stream")
    assert resp.status_code == 409
    assert "satellite room" in resp.json()["detail"]


def test_the_proxy_404s_for_a_station_that_is_not_there(proxy_client) -> None:
    resp = proxy_client.get("/api/plugins/radio/stations/9999/stream")
    assert resp.status_code == 404


# ─── What the relay will SERVE (A2-02) ───────────────────────────────────
#
# The relay answers on the dashboard's own origin, so an upstream that
# says ``text/html`` must never come back as a page: only audio is
# relayed, always as a download-if-navigated, never sniffed.


async def _streamed(body: bytes):
    yield body


@pytest.fixture
def relay_client(monkeypatch):
    """Router over one public station row, with httpx answering from a
    mock upstream whose Content-Type the test sets."""
    from domovoi_plugin_radio import web as radio_web

    monkeypatch.setattr(
        net_safety,
        "resolve_host",
        lambda host: (
            [ipaddress.ip_address(PUBLIC_V4)]
            if host.lower().endswith("example")
            else []
        ),
    )

    upstream: dict[str, Any] = {
        "content_type": None, "body": b"ID3" + b"\x00" * 64, "encoding": None,
    }
    opened: list[str] = []
    accepted: list[str | None] = []

    import httpx

    def answer(request: httpx.Request) -> httpx.Response:
        opened.append(str(request.url))
        accepted.append(request.headers.get("accept-encoding"))
        headers: list[tuple[bytes, bytes]] = []
        if upstream["encoding"]:
            headers.append((b"content-encoding", upstream["encoding"].encode("ascii")))
        declared = upstream["content_type"]
        if declared is not None:
            # Bytes go on the wire as they are: how a test sends a type
            # that is not ASCII.
            raw = declared if isinstance(declared, bytes) else declared.encode("ascii")
            headers.append((b"content-type", raw))
        body = upstream["body"]
        if upstream["encoding"]:
            # Unread, as off the network: a bytes body is decoded when the
            # response is built.
            body = _streamed(body)
        return httpx.Response(200, headers=headers, content=body)

    real_client = httpx.AsyncClient
    closed: list[bool] = []

    class _Tracked(real_client):  # type: ignore[misc, valid-type]
        async def aclose(self) -> None:
            closed.append(True)
            await super().aclose()

    def factory(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(answer)
        return _Tracked(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", factory)

    class _Ctx(_NoDBContext):
        @asynccontextmanager
        async def db_session_scope(self):
            self.opened = True
            yield _OneRowSession(
                ("Evil FM", "online", "http://evil.example/s")
            )

    ctx = _Ctx()
    radio_web.register_web(ctx)
    app = FastAPI()
    for router in ctx.routers:
        app.include_router(router, prefix="/api/plugins/radio")
    with TestClient(app) as client:
        client.upstream = upstream
        client.opened = opened
        client.accepted = accepted
        client.closed = closed
        yield client


@pytest.mark.parametrize(
    "declared",
    [
        "text/html",
        "text/html; charset=utf-8",
        "TEXT/HTML",
        "application/xhtml+xml",
        "image/svg+xml",
        "application/javascript",
        "text/javascript",
        "text/plain",
        "text/xml",
        "application/xml",
        "application/json",
        "application/pdf",
        "video/mp4",
        "audio/",
        "audio/<script>",
    ],
)
def test_the_relay_refuses_anything_that_is_not_audio(relay_client, declared) -> None:
    """An attacker-controlled station that answers with a page (or a
    script, or an SVG) gets a 502, never its bytes under its type."""
    relay_client.upstream["content_type"] = declared
    relay_client.upstream["body"] = b"<script>document.title='xss'</script>"
    resp = relay_client.get("/api/plugins/radio/stations/1/stream")
    assert resp.status_code == 502, resp.text
    assert "not an audio stream" in resp.json()["detail"]
    assert not resp.headers["content-type"].startswith("text/html")
    assert b"<script>" not in resp.content
    assert relay_client.opened, "the upstream was never asked (test is vacuous)"


@pytest.mark.parametrize(
    ("declared", "served"),
    [
        ("audio/mpeg", "audio/mpeg"),
        ("audio/aacp", "audio/aacp"),
        ("audio/aac; charset=binary", "audio/aac"),
        ("Audio/OGG", "audio/ogg"),
        ("application/ogg", "application/ogg"),
        ("application/octet-stream", "audio/mpeg"),
        (None, "audio/mpeg"),
    ],
)
def test_the_relay_serves_audio_inert_on_the_dashboard_origin(
    relay_client, declared, served
) -> None:
    """Real streams keep playing (a media element ignores the download
    and sandbox headers), but navigating to the relay can never render
    it as a page."""
    relay_client.upstream["content_type"] = declared
    resp = relay_client.get("/api/plugins/radio/stations/1/stream")
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"] == served
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["content-disposition"] == "attachment"
    assert resp.headers["content-security-policy"] == "sandbox"
    assert resp.content == relay_client.upstream["body"]


def _nested_gzip(layers: int = 2) -> bytes:
    import gzip

    body = b"\x00" * (1 << 20)
    for _ in range(layers):
        body = gzip.compress(body)
    return body


def test_the_relay_asks_for_the_stream_uncompressed(relay_client) -> None:
    relay_client.upstream["content_type"] = "audio/mpeg"
    resp = relay_client.get("/api/plugins/radio/stations/1/stream")
    assert resp.status_code == 200, resp.text
    assert relay_client.accepted == ["identity"]


@pytest.mark.parametrize("encoding", ["gzip, gzip", "gzip", "br", "identity, gzip"])
def test_the_relay_never_inflates_a_compressed_stream(relay_client, encoding) -> None:
    """A station that answers compressed anyway gets a 502 and its body
    is never decoded or relayed."""
    relay_client.upstream["content_type"] = "audio/mpeg"
    relay_client.upstream["encoding"] = encoding
    relay_client.upstream["body"] = _nested_gzip()
    resp = relay_client.get("/api/plugins/radio/stations/1/stream")
    assert resp.status_code == 502, resp.text
    assert "compressed" in resp.json()["detail"]
    assert len(resp.content) < 1000
    assert relay_client.opened, "the upstream was never asked (test is vacuous)"
    assert relay_client.closed


# ─── The ICY poller's own fetch ──────────────────────────────────────────


@pytest.mark.parametrize("url", REFUSED_STREAM_URLS)
def test_the_icy_poller_never_fetches_a_house_local_station(monkeypatch, url) -> None:
    """The ICY poller runs unattended every few minutes against station
    rows — the last place a URL pointing at the house should be opened.
    It reports the refusal the same way it reports "no ICY here", so the
    tristate logic upstream is unchanged."""
    import asyncio

    import httpx

    from domovoi_plugin_radio.clients.icy_metadata import RealIcyClient

    monkeypatch.setattr(net_safety, "resolve_host", lambda host: [])

    def never(*args, **kwargs):  # pragma: no cover — opening IS the failure
        raise AssertionError(f"the ICY poller opened {url}")

    monkeypatch.setattr(httpx.AsyncClient, "send", never)

    result = asyncio.run(RealIcyClient().fetch(url))
    assert result.supported is False
    assert result.error.startswith("refused:")


# A hostile station's type must be refused like any other non-audio type:
# ``str.isalnum`` took any Unicode letter, so ``audio/m\u0131`` passed as
# audio and broke the latin-1 response header — a 500, with the upstream
# connection and client never closed (REV-B3 nit).


@pytest.mark.parametrize(
    "declared",
    [
        "audio/m\u0131".encode("utf-8"),
        "audio/mp\u00e9g".encode("utf-8"),
        "audio/\u0430ac".encode("utf-8"),   # a Cyrillic a
    ],
    ids=["dotless-i", "e-acute", "cyrillic-a"],
)
def test_a_type_that_is_not_ascii_is_refused_and_closed(relay_client, declared) -> None:
    relay_client.upstream["content_type"] = declared
    resp = relay_client.get("/api/plugins/radio/stations/1/stream")
    assert resp.status_code == 502, resp.text
    assert "not an audio stream" in resp.json()["detail"]
    assert "(unrecognised)" in resp.json()["detail"]
    assert relay_client.opened, "the upstream was never asked (test is vacuous)"
    assert relay_client.closed, "the upstream client was left open"


@pytest.mark.parametrize("declared", sorted(stream_types.PLAYLIST_TYPES))
def test_every_playlist_spelling_is_refused_alike(relay_client, declared) -> None:
    """``audio/x-mpegurl`` is the same HLS playlist as
    ``application/vnd.apple.mpegurl``: one rule for the relay, whichever
    spelling a station uses."""
    relay_client.upstream["content_type"] = declared
    relay_client.upstream["body"] = b"#EXTM3U\nhttp://elsewhere.example/a.aac\n"
    resp = relay_client.get("/api/plugins/radio/stations/1/stream")
    assert resp.status_code == 502, resp.text
    assert "not an audio stream" in resp.json()["detail"]
    assert b"#EXTM3U" not in resp.content
    assert relay_client.closed


def test_the_sampler_and_the_relay_agree_on_playlists() -> None:
    for declared in stream_types.PLAYLIST_TYPES:
        assert stream_types.audio_media_type(declared) is None, declared
        assert stream_types.samplable_audio_type(declared) is False, declared
