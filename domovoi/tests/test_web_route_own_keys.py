"""Round 7, R7-WEB-1: a name from the address (``#__proto__``) or from a
plugin's manifest is looked up as an OWN key only.

``window.DomovoiCore.pages[page]`` on a plain object answered
``#__proto__`` with ``Object.prototype``: truthy, not callable, so the
dashboard's App threw above every error boundary and the whole tab went
blank (``#constructor`` / ``#toString`` rendered a non-component). The same
shape was in the plugin page and Home card lookups.

The shell's lookup helpers are run for real in node (the inline script's
functions, cut out of index.html), and Home's card list through the JSX
harness with the vendored Babel. DB-free.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
STATIC = REPO_ROOT / "web" / "static"
HARNESS = Path(__file__).with_name("jsx_interact_harness.js")

PROTO_NAMES = ["__proto__", "constructor", "toString", "valueOf", "hasOwnProperty",
               "__defineGetter__", "isPrototypeOf"]


def _node() -> str:
    node = shutil.which("node")
    assert node, "node is required to run the dashboard's scripts (see jsxcheck)"
    return node


def _shell_helpers() -> str:
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    own = re.search(r"const ownEntry = .*?;\n", html, re.S)
    page = re.search(r"const pluginPage = \(slug, pageName\) => \{.*?\n    \};\n", html, re.S)
    assert own and page, "index.html's ownEntry / pluginPage went missing"
    return own.group(0) + page.group(0)


@pytest.fixture(scope="module")
def shell_lookups() -> dict:
    script = (
        "const window = { DomovoiPlugins: { demo: { pages: { DemoPage: function DemoPage() {} } } } };\n"
        + _shell_helpers()
        + "const pages = { music: () => 'MusicPage', home: () => 'HomePage' };\n"
        + f"const names = {json.dumps(PROTO_NAMES)};\n"
        # Pairs, not object keys: `out.core['__proto__'] = …` would set
        # the prototype, which is the very trap under test.
        + "const out = { core: [], plugin: [], slug: [] };\n"
        + "for (const n of names) {\n"
        + "  out.core.push([n, typeof ownEntry(pages, n)]);\n"
        + "  out.plugin.push([n, typeof pluginPage('demo', n)]);\n"
        + "  out.slug.push([n, typeof pluginPage(n, 'DemoPage')]);\n"
        + "}\n"
        + "out.music = typeof ownEntry(pages, 'music');\n"
        + "out.demo = typeof pluginPage('demo', 'DemoPage');\n"
        + "process.stdout.write(JSON.stringify(out));\n"
    )
    proc = subprocess.run([_node(), "-e", script], capture_output=True, text=True,
                          encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    for part in ("core", "plugin", "slug"):
        out[part] = dict(out[part])
    return out


@pytest.mark.parametrize("name", PROTO_NAMES)
def test_a_prototype_name_in_the_address_finds_no_page(shell_lookups, name) -> None:
    assert shell_lookups["core"][name] == "undefined"
    assert shell_lookups["plugin"][name] == "undefined"
    assert shell_lookups["slug"][name] == "undefined"


def test_real_pages_are_still_found(shell_lookups) -> None:
    assert shell_lookups["music"] == "function"
    assert shell_lookups["demo"] == "function"


def test_the_app_resolves_core_pages_through_the_own_key_lookup() -> None:
    """The App's route map looks the page up by own key only (the helper,
    or a Map built from the object's own entries, which CodeQL reads as
    safe), so an unknown route then falls to Home, as before; never a bare
    index into the pages object."""
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert (
        "ownEntry(window.DomovoiCore.pages, page)" in html
        or "new Map(Object.entries(window.DomovoiCore.pages || {})).get(page)" in html
    )
    assert re.search(r"window\.DomovoiCore\.pages\[\s*page\s*\]", html) is None


SCENARIOS = {
    "cards": {
        "files": ["web/static/components.jsx", "web/static/home.jsx"],
        "component": "HomePluginCardList",
        "script": (
            "const w = h.global('window');"
            "const Good = function Good() { return null; };"
            "w.DomovoiPlugins = { demo: { homeCards: { Good } } };"
            "const cards = ['__proto__', 'constructor', 'toString', 'valueOf', 'Good']"
            "  .map((c, i) => ({ id: 'c' + i, title: c, component: c }));"
            "const list = w.__component({ plugins: ["
            "  { slug: 'demo', status: 'ok', home_cards: cards },"
            "  { slug: '__proto__', status: 'ok', home_cards: [{ id: 'p', title: 'p', component: 'toString' }] },"
            "  { slug: 'constructor', status: 'ok', home_cards: [{ id: 'q', title: 'q', component: 'name' }] },"
            "] });"
            "return list.map((x) => x.title);"
        ),
    },
}


def test_home_cards_take_only_a_plugins_own_components() -> None:
    proc = subprocess.run(
        [_node(), str(HARNESS), str(REPO_ROOT), json.dumps(SCENARIOS)],
        capture_output=True, text=True, encoding="utf-8", timeout=180,
    )
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert "__harness_error" not in out["cards"], out["cards"]
    assert out["cards"] == ["Good"]
