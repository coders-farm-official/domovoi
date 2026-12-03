"""Pre-compressed plugin assets (1.6.0): ``/plugins/<slug>/static/*``
labels ``.gz`` / ``.br`` / ``.unityweb`` files with ``Content-Encoding``
and the Content-Type of the file underneath, so a compressed Unity WebGL
build runs without Unity's blob:-URL decompression fallback (which the
dashboard's CSP refuses).

No database: the plugin host's registry row is planted in memory.
"""

from __future__ import annotations

import gzip
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from web.backend.main import app as web_app
from web.backend.middleware import CSP
from web.backend.plugin_host import (
    HOST,
    PLUGIN_ASSET_CACHE_CONTROL,
    _precompressed_encoding,
)

_SLUG = "encdemo"
_REPO = Path(__file__).resolve().parents[2]

# Not real brotli (nothing here decodes it) — the route never looks inside
# a .br file, it only labels it.
_FAKE_BR = b"\x8b\x02\x80fake-brotli-bytes\x03"
_UNITY_BR = b"\x6b\x8d\x00UnityWeb Compressed Content (brotli)\x00rest"


def _web() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=web_app), base_url="http://test")


def _url(name: str) -> str:
    return f"/plugins/{_SLUG}/static/{name}"


@pytest.fixture
def plugin_dir(tmp_path, monkeypatch):
    static = tmp_path / "web" / "static"
    build = static / "Build"
    build.mkdir(parents=True)
    (build / "game.framework.js.gz").write_bytes(gzip.compress(b"var unity = 1;"))
    (build / "game.wasm.gz").write_bytes(gzip.compress(b"\x00asm\x01\x00\x00\x00"))
    (build / "game.data.gz").write_bytes(gzip.compress(b"data-bytes"))
    (build / "game.framework.js.br").write_bytes(_FAKE_BR)
    (build / "game.wasm.br").write_bytes(_FAKE_BR)  # no plain game.wasm beside it
    (build / "game.framework.js").write_text("var plain = 1;", encoding="utf-8")
    (build / "game.wasm.unityweb").write_bytes(gzip.compress(b"\x00asm"))
    (build / "game.framework.js.unityweb").write_bytes(_UNITY_BR)
    (build / "game.data.unityweb").write_bytes(b"UnityFS raw, not compressed")
    (build / "game.unityweb").write_bytes(gzip.compress(b"x"))
    (static / "bundle.tar.gz").write_bytes(gzip.compress(b"tar"))
    (static / "panel.jsx").write_text("window.x = 1;", encoding="utf-8")
    (tmp_path / "outside.js.gz").write_bytes(gzip.compress(b"secret"))
    monkeypatch.setitem(
        HOST.rows, _SLUG, {"slug": _SLUG, "enabled": True, "install_dir": str(tmp_path)}
    )
    return static


# ─── headers + Content-Type mapping ───────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name, ctype",
    [
        ("Build/game.framework.js.gz", "application/javascript"),
        ("Build/game.wasm.gz", "application/wasm"),
        ("Build/game.data.gz", "application/octet-stream"),
        ("Build/game.wasm.unityweb", "application/wasm"),
        ("Build/game.unityweb", "application/octet-stream"),
    ],
)
async def test_gzip_assets_are_labelled(plugin_dir, name, ctype) -> None:
    raw = (plugin_dir / name).read_bytes()
    async with _web() as client:
        # Even a request that names no gzip gets it: every browser takes it.
        r = await client.get(_url(name), headers={"Accept-Encoding": "identity"})
    assert r.status_code == 200
    assert r.headers["content-encoding"] == "gzip"
    assert r.headers["content-type"].split(";")[0] == ctype
    assert r.headers["cache-control"] == PLUGIN_ASSET_CACHE_CONTROL
    assert r.headers.get("etag")
    assert r.headers.get("last-modified")
    # Stored bytes go out exactly once-compressed: httpx decodes the one
    # gzip layer, and what it gets is the original content.
    assert r.content == gzip.decompress(raw)
    assert int(r.headers["content-length"]) == len(raw)


@pytest.mark.asyncio
async def test_no_double_compression(plugin_dir) -> None:
    """No gzip middleware sits in this process, and the body on the wire is
    the stored file byte for byte."""
    names = {m.cls.__name__ for m in web_app.user_middleware}
    assert not any("gzip" in n.lower() or "compress" in n.lower() for n in names), names
    raw = (plugin_dir / "Build/game.framework.js.gz").read_bytes()
    async with _web() as client:
        async with client.stream(
            "GET", _url("Build/game.framework.js.gz"),
            headers={"Accept-Encoding": "gzip, deflate, br"},
        ) as r:
            wire = b"".join([c async for c in r.aiter_raw()])
    assert r.headers["content-encoding"] == "gzip"
    assert wire == raw


@pytest.mark.asyncio
async def test_range_still_served_on_compressed_bytes(plugin_dir) -> None:
    raw = (plugin_dir / "Build/game.data.gz").read_bytes()
    async with _web() as client:
        async with client.stream(
            "GET", _url("Build/game.data.gz"), headers={"Range": "bytes=0-3"}
        ) as r:
            wire = b"".join([c async for c in r.aiter_raw()])
    assert r.status_code == 206
    assert r.headers["content-encoding"] == "gzip"
    assert wire == raw[:4]


@pytest.mark.asyncio
async def test_tarball_stays_a_plain_download(plugin_dir) -> None:
    async with _web() as client:
        r = await client.get(_url("bundle.tar.gz"))
    assert r.status_code == 200
    assert "content-encoding" not in r.headers
    assert r.content == (plugin_dir / "bundle.tar.gz").read_bytes()


@pytest.mark.asyncio
async def test_uncompressed_unityweb_is_not_labelled(plugin_dir) -> None:
    async with _web() as client:
        r = await client.get(_url("Build/game.data.unityweb"))
    assert r.status_code == 200
    assert "content-encoding" not in r.headers
    assert r.content == b"UnityFS raw, not compressed"


# ─── brotli negotiation ───────────────────────────────────────────────────


async def _raw_get(name: str, accept: str):
    async with _web() as client:
        async with client.stream("GET", _url(name), headers={"Accept-Encoding": accept}) as r:
            body = b"".join([c async for c in r.aiter_raw()])
            return r, body


@pytest.mark.asyncio
@pytest.mark.parametrize("accept", ["gzip, deflate, br", "br;q=0.5", "*", "BR"])
async def test_br_sent_when_accepted(plugin_dir, accept) -> None:
    r, body = await _raw_get("Build/game.wasm.br", accept)
    assert r.status_code == 200
    assert r.headers["content-encoding"] == "br"
    assert r.headers["content-type"] == "application/wasm"
    assert r.headers["vary"] == "Accept-Encoding"
    assert body == _FAKE_BR


@pytest.mark.asyncio
async def test_unity_brotli_unityweb_is_sniffed(plugin_dir) -> None:
    r, body = await _raw_get("Build/game.framework.js.unityweb", "gzip, br")
    assert r.headers["content-encoding"] == "br"
    assert r.headers["content-type"].startswith("application/javascript")
    assert body == _UNITY_BR


@pytest.mark.asyncio
async def test_br_falls_back_to_plain_sibling(plugin_dir) -> None:
    r, body = await _raw_get("Build/game.framework.js.br", "gzip, deflate")
    assert r.status_code == 200
    assert "content-encoding" not in r.headers
    assert r.headers["vary"] == "Accept-Encoding"
    assert body == b"var plain = 1;"


@pytest.mark.asyncio
@pytest.mark.parametrize("accept", ["gzip, deflate", "br;q=0", ""])
async def test_br_without_sibling_is_406(plugin_dir, accept) -> None:
    r, _ = await _raw_get("Build/game.wasm.br", accept)
    assert r.status_code == 406
    assert r.headers["vary"] == "Accept-Encoding"
    assert "content-encoding" not in r.headers


# ─── path safety + unaffected assets ──────────────────────────────────────


@pytest.mark.asyncio
async def test_path_safety_still_holds(plugin_dir) -> None:
    async with _web() as client:
        r = await client.get(_url("../../outside.js.gz"))
        assert r.status_code in (400, 404)
        r = await client.get(_url("..%2F..%2Foutside.js.gz"))
        assert r.status_code in (400, 404)
        r = await client.get(_url("Build/missing.js.gz"))
        assert r.status_code == 404
        r = await client.get(f"/plugins/not-a-plugin/static/Build/game.wasm.gz")
        assert r.status_code == 404


@pytest.mark.asyncio
async def test_disabled_plugin_serves_nothing(plugin_dir, monkeypatch) -> None:
    monkeypatch.setitem(HOST.rows[_SLUG], "enabled", False)
    async with _web() as client:
        r = await client.get(_url("Build/game.wasm.gz"))
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_plain_asset_unchanged(plugin_dir) -> None:
    async with _web() as client:
        r = await client.get(_url("panel.jsx"))
    assert r.status_code == 200
    assert "content-encoding" not in r.headers
    assert "vary" not in r.headers
    assert r.headers["cache-control"] == PLUGIN_ASSET_CACHE_CONTROL
    assert r.text == "window.x = 1;"


def test_bundled_plugins_ship_nothing_this_relabels() -> None:
    """Every bundled plugin's static asset still goes out unlabelled."""
    statics = sorted((_REPO / "plugins").glob("*/web/static"))
    assert statics, "no bundled plugin static dirs found"
    for static in statics:
        for f in static.rglob("*"):
            if f.is_file():
                assert _precompressed_encoding(f) is None, f


@pytest.mark.asyncio
async def test_bundled_radio_assets_served_as_before(monkeypatch) -> None:
    monkeypatch.setitem(
        HOST.rows, _SLUG,
        {"slug": _SLUG, "enabled": True, "install_dir": str(_REPO / "plugins" / "radio")},
    )
    async with _web() as client:
        r = await client.get(_url("icon.svg"))
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("image/svg+xml")
    assert "content-encoding" not in r.headers


def test_csp_still_refuses_blob_scripts() -> None:
    script_src = next(d for d in CSP.split("; ") if d.startswith("script-src"))
    assert "blob:" not in script_src
