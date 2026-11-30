"""The games page opens its live socket (household token in the query) on
the core's REAL port, which the web names in its frontend manifest
(``core_port``), not a hard-coded 6370: a dashboard whose core is elsewhere
would hand its token to whatever answers on 6370."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from web.backend import plugin_host

ROOT = Path(__file__).resolve().parents[2]
GAMES = ROOT / "plugins" / "games" / "web" / "static" / "games.jsx"


def test_the_manifest_names_the_core_port_from_the_setting(monkeypatch) -> None:
    from domovoi.config import settings as core_settings

    monkeypatch.setattr(core_settings, "core_port", 6394)
    monkeypatch.setenv("DOMOVOI_URL", "http://localhost:6370")
    assert plugin_host.browser_core_port() == 6394


@pytest.mark.parametrize(
    "url, want",
    [
        ("http://127.0.0.1:6394", 6394),       # a second core on this machine
        ("http://localhost:6395/", 6395),
        ("http://[::1]:6396", 6396),
        ("http://core:6371", 6370),            # another host: its port says nothing of the browser's
        ("http://localhost", 6370),
        ("", 6370),
    ],
)
def test_the_manifest_falls_back_to_a_local_core_url(monkeypatch, url, want) -> None:
    from domovoi.config import settings as core_settings

    monkeypatch.setattr(core_settings, "core_port", 6370)
    monkeypatch.setenv("DOMOVOI_URL", url)
    assert plugin_host.browser_core_port() == want


def test_the_frontend_manifest_carries_core_port(monkeypatch) -> None:
    monkeypatch.setattr(plugin_host, "browser_core_port", lambda: 6394)
    host = plugin_host.PluginHost()
    assert host.frontend_manifest()["core_port"] == 6394


def _live_url_js() -> str:
    src = GAMES.read_text(encoding="utf-8")
    port = src[src.index("const DEFAULT_CORE_PORT"):src.index("const PALETTE")]
    live = src[src.index("const deviceToken"):src.index("const PICS_KEEP")]
    return port + live


def _live_url(manifest) -> str:
    script = (
        "globalThis.window = { location: new URL('http://192.168.1.20:6369/'),"
        f" DomovoiPluginManifest: {json.dumps(manifest)} }};\n"
        + _live_url_js()
        + "\nprocess.stdout.write(JSON.stringify(liveUrl('tok')));"
    )
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True,
                         timeout=30, check=True).stdout
    return json.loads(out)


@pytest.mark.skipif(shutil.which("node") is None, reason="node isn't installed")
def test_the_games_socket_uses_the_manifest_port() -> None:
    assert _live_url({"core_port": 6394}) == "ws://192.168.1.20:6394/v1/plugins/games/live?token=tok"


@pytest.mark.skipif(shutil.which("node") is None, reason="node isn't installed")
@pytest.mark.parametrize("manifest", [None, {}, {"core_port": "6394"}, {"core_port": 0}, {"core_port": 70000}])
def test_the_games_socket_defaults_to_6370_only_when_nothing_is_known(manifest) -> None:
    assert _live_url(manifest) == "ws://192.168.1.20:6370/v1/plugins/games/live?token=tok"


def test_no_page_hard_codes_the_core_port_next_to_a_token() -> None:
    """A literal 6370 in a page script is a placeholder or a comment, never
    a socket or fetch address (those take the manifest's core_port)."""
    bad = []
    for path in list((ROOT / "web" / "static").glob("*.js*")) + list(ROOT.glob("plugins/*/web/static/*.js*")):
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if "6370" in line and ("ws://" in line or "wss://" in line or "fetch(" in line):
                if line.lstrip().startswith(("*", "//", "/*")):
                    continue
                bad.append(f"{path.name}:{n}")
            if "= 6370" in line and "DEFAULT_CORE_PORT" not in line:
                bad.append(f"{path.name}:{n}")
    assert bad == []
