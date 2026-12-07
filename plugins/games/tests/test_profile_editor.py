"""The Play page's profile editor (owner reports, 2026-12): the name box is
the dashboard's own text input, and after making a first profile the
person gets back to where they came from (an asked-for return route, or a
"back to …" button for the dashboard page they were on). The profile store
another app shares ("domovoi.games.v1") keeps its exact shape.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

GAMES = Path(__file__).parents[1] / "web" / "static" / "games.jsx"
SRC = GAMES.read_text(encoding="utf-8")
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node isn't installed")


def _back_js() -> str:
    return SRC[SRC.index("const PLAY_ROUTE"):SRC.index("function ProfileEditor")]


def _node(href: str, body: str, manifest: dict | None = None):
    script = (
        "const handlers = [];\n"
        f"globalThis.window = {{ location: new URL({json.dumps(href)}),"
        f" DomovoiPluginManifest: {json.dumps(manifest or {})},"
        " addEventListener: (t, f) => { if (t === 'hashchange') handlers.push(f); } };\n"
        "const hop = (oldURL, newURL) => handlers.forEach((f) => f({ oldURL, newURL }));\n"
        + _back_js() + "\n"
        + f"process.stdout.write(JSON.stringify((() => {{ {body} }})()));"
    )
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30, check=True)
    return json.loads(out.stdout)


def test_the_name_box_is_the_dashboards_text_input() -> None:
    editor = SRC[SRC.index("function ProfileEditor"):SRC.index("function Invites")]
    assert 'aria-label="profile name"' in editor
    assert re.search(r'<input className="cal-inp" value=\{draft\.name\}', editor)
    assert 'className="input"' not in SRC


@needs_node
@pytest.mark.parametrize("raw, want", [
    ("ranch", "ranch"),
    ("#settings/models", "settings/models"),
    ("household-games", None),                 # never back to Play itself
    ("HOUSEHOLD-GAMES/x", None),
    ("https://example.com", None),             # only a dashboard route
    ("//example.com", None),
    ("javascript:alert(1)", None),
    ("ranch/../x?y", None),
    ("", None),
])
def test_only_a_dashboard_route_is_a_return_target(raw, want) -> None:
    assert _node("http://192.168.1.20:6369/", f"return cleanReturn({json.dumps(raw)});") == want


@needs_node
def test_a_page_can_ask_for_its_return_route() -> None:
    href = "http://192.168.1.20:6369/#household-games?return=ranch%2Fmonsters"
    assert _node(href, "return askedReturn();") == "ranch/monsters"
    assert _node("http://192.168.1.20:6369/#household-games", "return askedReturn();") is None
    assert _node("http://192.168.1.20:6369/#household-games?return=https%3A%2F%2Fx.example",
                 "return askedReturn();") is None


@needs_node
def test_the_page_before_play_is_remembered_with_its_nav_label() -> None:
    manifest = {"plugins": [{"slug": "ranch", "pages": [{"route": "ranch", "nav_label": "Ranch"}]}]}
    got = _node("http://h:6369/#household-games", """
        const before = cameFrom;
        hop('http://h:6369/#ranch', 'http://h:6369/#household-games');
        const fromRanch = cameFrom;
        hop('http://h:6369/#household-games', 'http://h:6369/#household-games/x');   // within Play: kept
        const kept = cameFrom;
        hop('http://h:6369/#settings/models', 'http://h:6369/#home');                // not to Play: kept
        return [before, fromRanch, kept, cameFrom, routeLabel('ranch'), routeLabel('settings/models')];
    """, manifest)
    assert got == [None, "ranch", "ranch", "ranch", "Ranch", "Settings"]


def test_saving_a_first_profile_goes_back_and_a_later_edit_stays() -> None:
    page = SRC[SRC.index("function GamesPage"):SRC.index("/* Shared helpers")]
    assert "<ProfileEditor profiles={profiles} onDone={profileSaved} />" in page
    saved = page[page.index("const profileSaved"):page.index("React.useEffect")]
    assert saved.index("if (!firstProfile) return;") < saved.index("window.location.hash = '#' + sentFrom")
    assert "back to {routeLabel(backTo)}" in page


def test_the_shared_profile_store_keeps_its_shape() -> None:
    """Kinfield writes the same store: profile id "p-" + 24 hex, key "k-" +
    48 hex, name at most 24, colour from PALETTE, icon from the kit's
    ICON_IDS, character null, version 1."""
    assert "const GAMES_STORE = 'domovoi.games.v1';" in SRC
    assert "const newId = () => 'p-' + randomHex(12);" in SRC
    assert "const newKey = () => 'k-' + randomHex(24);" in SRC
    assert "const KEY_OK = /^[A-Za-z0-9_-]{16,128}$/;" in SRC
    new_profile = SRC[SRC.index("const newProfile"):SRC.index("const validProfile")]
    for part in ("id: newId()", "key: newKey()", "PALETTE[", "ICON_IDS[", "character: null", "version: 1"):
        assert part in new_profile
    assert "draft.name.trim().slice(0, 24)" in SRC and "maxLength={24}" in SRC
