"""The install trust screen (web/static/plugins.jsx TrustConfirmModal)
renders what the preview carries — rendered outside a browser with
domovoi/tests/jsx_render_harness.js (the same vendored Babel, a
plain-object React), so the assertions run without Postgres or a server.

Covers: each resolved dependency's origin and the off-index flag (PLG-2),
the satellite root-payload panel (PLG-1), the open-endpoints list (PLG-1)
and, in a panel of its own, the device-tier routes any paired household
device can call.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
HARNESS = Path(__file__).with_name("jsx_render_harness.js")
PLUGINS = "web/static/plugins.jsx"
MODAL_FNS = ["onDone", "onCancel", "fire"]

BASE_PREVIEW = {
    "slug": "demo", "name": "Demo", "version": "1.2.3", "publisher": "Coders Farm", "license": "MIT",
    "description": "a demo", "permissions": {"warnings": []},
    "requirements": {"direct": [], "transitive": []},
    "handlers": [], "migration_count": 0, "capabilities": [],
    "open_endpoints": [], "device_endpoints": [], "satellite": None,
    "trust_statement": "This plugin runs with full access to your Domovoi server.",
}


def _modal(preview_overrides: dict) -> dict:
    return {
        "file": PLUGINS, "component": "TrustConfirmModal",
        "props": {"stagedId": "abc", "preview": {**BASE_PREVIEW, **preview_overrides},
                  "sourceLabel": "demo.zip", "verb": "install"},
        "fnProps": MODAL_FNS,
    }


SCENARIOS = {
    "origins": _modal({
        "requirements": {
            "direct": ["certifi==2024.2.2"],
            "transitive": [
                {"name": "certifi", "version": "2024.2.2", "hashed": True,
                 "origin": "https://files.pythonhosted.org", "origin_ok": True},
                {"name": "idna", "version": "3.6", "hashed": True,
                 "origin": "https://mirror.example", "origin_ok": False},
            ],
        },
    }),
    "origins_clean": _modal({
        "requirements": {
            "direct": ["certifi==2024.2.2"],
            "transitive": [
                {"name": "certifi", "version": "2024.2.2", "hashed": True,
                 "origin": "https://files.pythonhosted.org", "origin_ok": True},
            ],
        },
    }),
    "satellite_root": _modal({
        "permissions": {"satellite_root": True,
                        "warnings": ["Installs a kernel overlay on every satellite."]},
        "satellite": {
            "apt_packages": ["i2c-tools", "libasound2-plugins"],
            "post_install": "satellite/post-install.sh",
            "pip_requirements": ["smbus2==0.4.3"],
            "files_count": 3,
            "payload_mb": 1.25,
        },
    }),
    "satellite_files_only": _modal({
        "satellite": {
            "apt_packages": [], "post_install": None, "pip_requirements": [],
            "files_count": 2, "payload_mb": 0.01,
        },
    }),
    "no_satellite": _modal({"satellite": None}),
    "open_endpoints": _modal({
        "open_endpoints": [
            {"method": "POST", "path": "/tune", "module": "domovoi_plugin_demo.core",
             "function": "tune", "process": "core"},
            {"method": "POST", "path": "/play", "module": "domovoi_plugin_demo.web",
             "function": "play", "process": "web"},
        ],
    }),
    "device_endpoints": _modal({
        "device_endpoints": [
            {"method": "POST", "path": "/play", "module": "domovoi_plugin_demo.web",
             "function": "play_station", "process": "web"},
            {"method": "POST", "path": "/stations/{station_id}/resolve-simulcast",
             "module": "domovoi_plugin_demo.core", "function": "resolve", "process": "core"},
        ],
    }),
    # A preview from a core older than the device tier has no such key.
    "no_device_key": _modal({"device_endpoints": None}),
    # SDK 1.27 (R7F-WEB-3): device-tier GETs and no by-URL marker anywhere,
    # the older rule; and the same plugin once it marks its picture route.
    "device_gets_unmarked": _modal({
        "device_endpoints": [
            {"method": "GET", "path": "/history", "module": "domovoi_plugin_demo.web",
             "function": "history", "process": "web"},
            {"method": "GET", "path": "/file/{name}", "module": "domovoi_plugin_demo.web",
             "function": "file", "process": "web"},
        ],
    }),
    "device_gets_marked": _modal({
        "device_endpoints": [
            {"method": "GET", "path": "/history", "module": "domovoi_plugin_demo.web",
             "function": "history", "process": "web"},
            {"method": "GET", "path": "/file/{name}", "module": "domovoi_plugin_demo.web",
             "function": "file", "process": "web", "by_url": True},
        ],
    }),
}


@pytest.fixture(scope="module")
def rendered() -> dict:
    node = shutil.which("node")
    assert node, "node is required to render web/static JSX (see jsxcheck)"
    proc = subprocess.run(
        [node, str(HARNESS), str(REPO_ROOT), json.dumps(SCENARIOS)],
        capture_output=True, text=True, encoding="utf-8", timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def _texts(elements: list[dict]) -> list[str]:
    return [e["text"] for e in elements if e.get("text")]


# ─── PLG-2: origins ───────────────────────────────────────────────────────


def test_each_resolved_dependency_shows_its_origin(rendered) -> None:
    texts = _texts(rendered["origins"])
    assert any("certifi==2024.2.2" in t and "from files.pythonhosted.org" in t for t in texts), texts
    assert any("idna==3.6" in t and "from mirror.example" in t for t in texts), texts


def test_an_off_index_origin_is_flagged(rendered) -> None:
    texts = _texts(rendered["origins"])
    assert any("idna==3.6" in t and "NOT the configured index" in t for t in texts), texts
    assert any("from outside the configured package index" in t for t in texts), texts
    clean = _texts(rendered["origins_clean"])
    assert not any("outside the configured package index" in t for t in clean)
    assert not any("NOT the configured index" in t for t in clean)


# ─── PLG-1: the satellite root payload gets its own warning panel ────────


def test_satellite_payload_renders_in_its_own_panel(rendered) -> None:
    texts = _texts(rendered["satellite_root"])
    assert any("runs as root on every room device" in t for t in texts), texts
    assert any("i2c-tools" in t and "libasound2-plugins" in t for t in texts), texts
    assert any("satellite/post-install.sh" in t for t in texts), texts
    assert any("smbus2==0.4.3" in t for t in texts), texts
    assert any("3 files" in t and "1.25 MB" in t for t in texts), texts


def test_satellite_files_only_payload_is_still_listed(rendered) -> None:
    texts = _texts(rendered["satellite_files_only"])
    assert any("2 files" in t for t in texts), texts
    assert not any("runs as root" in t for t in texts), texts


def test_no_satellite_section_means_no_panel(rendered) -> None:
    texts = _texts(rendered["no_satellite"])
    assert not any("satellite" in t.lower() and "payload" in t.lower() for t in texts), texts


# ─── PLG-1: open endpoints ────────────────────────────────────────────────


def test_open_endpoints_are_listed_with_their_full_paths(rendered) -> None:
    texts = _texts(rendered["open_endpoints"])
    assert any("POST /v1/plugins/demo/tune" in t for t in texts), texts
    assert any("POST /api/plugins/demo/play" in t for t in texts), texts
    assert any("without signing in" in t for t in texts), texts


# ─── device-tier routes: their own panel, never folded into "anyone" ─────


def test_device_endpoints_are_listed_in_their_own_panel(rendered) -> None:
    texts = _texts(rendered["device_endpoints"])
    assert any("any paired household device" in t for t in texts), texts
    assert any("POST /api/plugins/demo/play" in t and "play_station" in t for t in texts), texts
    assert any(
        "POST /v1/plugins/demo/stations/{station_id}/resolve-simulcast" in t for t in texts
    ), texts
    # Not presented as open to anyone on the network.
    assert not any("without signing in" in t for t in texts), texts


def test_open_endpoints_alone_show_no_device_panel(rendered) -> None:
    texts = _texts(rendered["open_endpoints"])
    assert not any("any paired household device" in t for t in texts), texts


def test_a_preview_without_the_device_key_still_renders(rendered) -> None:
    texts = _texts(rendered["no_device_key"])
    assert any("full access to your Domovoi server" in t for t in texts), texts
    assert not any("any paired household device" in t for t in texts), texts


# ─── FE-7: the trust statement names the browser half ─────────────────────


def test_the_trust_statement_says_the_pages_run_in_every_household_browser(rendered) -> None:
    """A plugin's ``web.scripts`` run in the dashboard's own origin, beside
    the admin bearer, the household token and the session cookie of
    whoever has the dashboard open. "Full access to your Domovoi server"
    did not say so; the standing statement now does, on every preview."""
    for scenario in ("origins", "no_satellite", "no_device_key"):
        statement = " ".join(
            t for t in _texts(rendered[scenario]) if "full access to your Domovoi server" in t
            or "dashboard pages" in t
        )
        assert "dashboard pages run as part of the dashboard" in statement, statement
        assert "every household browser" in statement, statement
        assert "signed-in admin session and the household token" in statement, statement


# ─── F-044: only an explicit answer closes the trust screen ──────────────


def test_a_click_on_the_dimmed_page_does_not_close_the_trust_screen(rendered) -> None:
    """The §7.5 trust screen takes an answer: "cancel" (or the ✕) or "I
    trust this publisher". Escape was already ignored; a click on the
    backdrop used to cancel, dropping the staged upload (web board F-044)."""
    elements = rendered["no_satellite"]
    backdrops = [e for e in elements if e["props"].get("className") == "cal-modal-bg"]
    assert len(backdrops) == 1, elements
    assert backdrops[0]["on"] == [], "the backdrop must not handle clicks"
    panel = next(e for e in elements if e["props"].get("className") == "cal-modal")
    assert panel["on"] == [], "nothing to stop from bubbling once the backdrop ignores clicks"
    # The two ways out are still there, and still wired.
    buttons = {e["text"]: e["on"] for e in elements if e["type"] == "Button"}
    assert "onClick" in buttons.get("cancel", []), buttons
    assert any(t.startswith("I trust this publisher") and "onClick" in on for t, on in buttons.items()), buttons
    close = [e for e in elements if e["type"] == "IconButton" and e["props"].get("name") == "x"]
    assert close and "onClick" in close[0]["on"], close


# ─── R7F-WEB-3: the older picture-link rule, said plainly ─────────────────

OLDER_RULE = "Uses the older picture-link rule"


def test_device_gets_without_a_by_url_marker_say_the_older_rule(rendered) -> None:
    texts = _texts(rendered["device_gets_unmarked"])
    assert any(OLDER_RULE in t and "can also read this plugin's info" in t for t in texts), texts
    assert not any("loaded by URL" in t for t in texts), texts


def test_a_plugin_that_marks_its_picture_routes_says_which(rendered) -> None:
    texts = _texts(rendered["device_gets_marked"])
    assert not any(OLDER_RULE in t for t in texts), texts
    assert any("GET /api/plugins/demo/file/{name}" in t for t in texts), texts
    # The note sits on the marked route's line (its own text node there).
    assert sum("loaded by URL" in t for t in texts) == 1, texts


def test_device_mutations_alone_say_nothing_about_the_rule(rendered) -> None:
    assert not any(OLDER_RULE in t for t in _texts(rendered["device_endpoints"]))
