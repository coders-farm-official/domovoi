"""tests/functional/inventory.py and board_sync.py: the test-board sync tools.

inventory.py lists every testable surface of the code; board_sync.py
compares a board dump with it. Files only: the route extractor builds the
two FastAPI apps in a child process with dead database and Ollama
addresses, so no database, Docker or network is touched.
"""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SUITE = REPO_ROOT / "tests" / "functional"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"functional_{name}", SUITE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def inventory_mod():
    return _load("inventory")


@pytest.fixture(scope="module")
def sync_mod():
    return _load("board_sync")


@pytest.fixture(scope="module")
def safety():
    return _load("_safety")


@pytest.fixture(scope="module")
def repo_inventory(tmp_path_factory):
    out = tmp_path_factory.mktemp("inventory") / "inventory.json"
    proc = subprocess.run(
        [sys.executable, str(SUITE / "inventory.py"), "--repo", str(REPO_ROOT), "-o", str(out)],
        cwd=str(SUITE), capture_output=True, text=True, timeout=600)
    assert proc.returncode == 0, proc.stderr
    return json.loads(out.read_text(encoding="utf-8")), proc.stderr


def _keys(inv: dict) -> list[str]:
    return [it["key"] for it in inv["items"]]


def test_inventory_finds_the_known_surfaces(repo_inventory) -> None:
    inv, _ = repo_inventory
    by_key = {it["key"]: it for it in inv["items"]}
    assert re.fullmatch(r"[0-9a-f]{40}|unknown", inv["sha"])
    rooms = by_key["api:GET /api/rooms"]
    assert rooms["board"] == "api" and rooms["details"]["auth"] == "read"
    assert by_key["api:POST /api/rooms"]["details"]["auth"] == "admin"
    assert any(k.startswith("api:core:") for k in by_key)
    assert any(k.startswith("ws:") for k in by_key)
    assert by_key["page:#music"]["board"] == "web"
    assert "setting:rooms" in by_key and by_key["setting:rooms"]["details"]["words"]
    assert any(k.startswith("plugin:games:") for k in by_key)
    intents = [it for it in inv["items"] if it["kind"] == "intent"]
    assert intents and all(it["board"] == "voice" for it in intents)
    assert "intent:timer.create" in by_key
    assert "app:android:home" in by_key and "app:ios:home" in by_key
    for it in inv["items"]:
        assert re.fullmatch(r"[^:\s]+:\d+|<[\w.]+>", it["source"]), it


def test_every_key_is_unique(repo_inventory) -> None:
    inv, stderr = repo_inventory
    keys = _keys(inv)
    assert len(keys) == len(set(keys))
    assert "duplicate key" not in stderr, stderr


def test_the_static_route_scan_agrees_on_a_known_route(inventory_mod) -> None:
    rows = inventory_mod.static_routes(REPO_ROOT, "web")
    hit = [r for r in rows if r["path"] == "/api/rooms" and r["methods"] == ["GET"]]
    assert hit and inventory_mod.tier_of(hit[0]["deps"]) == "read"


def test_a_plugin_dir_is_read(inventory_mod, tmp_path) -> None:
    pdir = tmp_path / "plugs" / "example"
    (pdir / "example_pkg").mkdir(parents=True)
    (pdir / "domovoi-plugin.toml").write_text(
        '[plugin]\nslug = "example"\nname = "Example"\n\n'
        '[[handlers]]\nname = "example"\nband = 400\ncorpus = ["do the example"]\n\n'
        '[web]\n[[web.pages]]\nroute = "example"\npage = "ExamplePage"\n\n'
        '[[web.home_cards]]\nid = "glance"\ntitle = "Glance"\ncomponent = "GlanceCard"\n',
        encoding="utf-8")
    (pdir / "example_pkg" / "settings.py").write_text(
        'FIELDS = [FieldSpec(name="level", label="Level", help="How much.", group="Main", kind="int")]\n',
        encoding="utf-8")
    result = inventory_mod.build(REPO_ROOT, {"plugin"}, [tmp_path / "plugs"])
    keys = set(_keys(result))
    assert {"plugin:example:page:example", "plugin:example:handler:example",
            "plugin:example:setting:level", "plugin:example:home-card:glance"} <= keys
    for it in result["items"]:
        assert str(tmp_path) not in it["source"]


def _item(key: str, kind: str, board: str, title: str, **details) -> dict:
    return {"key": key, "kind": kind, "board": board, "title": title, "source": "x.py:1", "details": details}


SYNTH_INVENTORY = {
    "sha": "a" * 40,
    "generated": "2026-01-01T00:00:00+00:00",
    "items": [
        _item("api:GET /api/widgets", "api", "api", "GET /api/widgets (web dashboard)",
              path="/api/widgets", method="GET", auth="read", gates=["require_device_read"],
              service="web dashboard"),
        _item("api:POST /api/widgets", "api", "api", "POST /api/widgets (web dashboard)",
              path="/api/widgets", method="POST", auth="admin", gates=["require_admin_mutation"],
              service="web dashboard"),
        _item("api:GET /api/gadgets/{gadget_id}", "api", "api", "GET /api/gadgets/{gadget_id} (web dashboard)",
              path="/api/gadgets/{gadget_id}", method="GET", auth="public", gates=[],
              service="web dashboard"),
        _item("setting:widgets", "setting", "web", "Widgets", route="#settings/widgets",
              group="Household", words="widget widgets"),
    ],
}


def _card(cid: str, name: str, desc: str, closed: bool = False) -> dict:
    return {"id": cid, "name": name, "desc": desc, "list": "l1", "closed": closed}


SYNTH_BOARD = {
    "lists": [{"id": "l1", "name": "Widgets"}, {"id": "l2", "name": "Other things"}],
    "cards": [
        # Covers a live key; quotes the wrong tier -> reword, and the key is covered.
        _card("c1", "API-07 · widgets list", "Pile: HARNESS\n**Expected:** Auth tier: admin\n"
              "**Covers:** api:GET /api/widgets"),
        # Every key gone -> obsolete.
        _card("c2", "API-03 · old route", "**Covers:** api:GET /api/retired, api:DELETE /api/retired"),
        # A hand card (no Covers line): never obsolete, may get a suggestion.
        _card("c3", "Gadget detail checks", "Open GET /api/gadgets/{gadget_id} with a seeded id."),
        # Mixed: one key gone, one live -> reword, not obsolete.
        _card("c4", "SETG-02 · widgets", "**Covers:** setting:widgets · api:PUT /api/retired"),
        # Archived: ignored, so its key is still added.
        _card("c5", "API-09 · archived", "**Covers:** api:POST /api/widgets", closed=True),
    ],
}


def test_board_sync_add_obsolete_and_hand_cards(sync_mod) -> None:
    api = sync_mod.sync(SYNTH_INVENTORY, SYNTH_BOARD, "api", today="2026-01-02")
    added = {a["key"]: a["card"] for a in api["add"]}
    assert set(added) == {"api:POST /api/widgets", "api:GET /api/gadgets/{gadget_id}"}
    # Numbers continue after the highest API-NN on the board, archived cards included.
    assert sorted(c["name"].split(" ")[0] for c in added.values()) == ["API-10", "API-11"]
    post = added["api:POST /api/widgets"]
    assert post["list"] == "Widgets" and post["list_exists"] is True
    assert added["api:GET /api/gadgets/{gadget_id}"]["list_exists"] is False
    for card in added.values():
        desc = card["desc"]
        assert desc.startswith("Pile: HARNESS")
        for field in ("Page", "Method", "Target", "Preconditions", "Steps", "Expected", "Assert",
                      "Refs", "Covers"):
            assert f"**{field}:**" in desc, field
        assert desc.rstrip().endswith("Generated 2026-01-02 @ aaaaaaaaaa")
        assert len(desc) <= 2048
    assert "Auth tier: admin" in post["desc"] and "Bearer" in post["desc"]

    assert [o["card_id"] for o in api["obsolete"]] == ["c2"]
    assert api["obsolete"][0]["prepend"].startswith("Pile: OBSOLETE - api:GET /api/retired")
    reworded = {r["card_id"]: r["reason"] for r in api["reword"]}
    assert "c1" in reworded and "auth tier" in reworded["c1"]
    assert "c4" in reworded and "no longer in the code" in reworded["c4"]
    assert "c3" not in {o["card_id"] for o in api["obsolete"]}
    assert "c5" not in reworded
    sugg = {s["card_id"]: s for s in api["suggest_covers"]}
    assert sugg["c3"]["keys"] == ["api:GET /api/gadgets/{gadget_id}"] and sugg["c3"]["confidence"] == "low"
    assert api["summary"]["card"]["name"] == "Sync 2026-01-02 @ aaaaaaaaaa"
    assert api["summary"]["counts"]["add"] == 2

    web = sync_mod.sync(SYNTH_INVENTORY, SYNTH_BOARD, "web", today="2026-01-02")
    assert web["add"] == []          # setting:widgets is covered by c4


def test_covers_line_forms(sync_mod) -> None:
    assert sync_mod.covers_of("x\n**Covers:** a:b, c:d\n") == ["a:b", "c:d"]
    assert sync_mod.covers_of("Covers: `a:b` · c:d") == ["a:b", "c:d"]
    assert sync_mod.covers_of("no covers here") == []


def test_a_long_desc_is_cut_to_fit(sync_mod) -> None:
    item = _item("intent:example.go", "intent", "voice", "Example: go", handler="example", action="go",
                 samples=["say this example phrase " * 20] * 4, fast_paths=["_go"] * 200)
    desc = sync_mod._render(item, "abc", "2026-01-02", sync_mod._template(item))
    assert len(desc) <= 2048 and "**Covers:** intent:example.go" in desc


def _strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield from _strings(k)
            yield from _strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _strings(v)


def test_no_output_targets_a_live_port(repo_inventory, sync_mod, safety) -> None:
    inv, _ = repo_inventory
    outputs = [inv]
    for board in ("web", "api", "voice", "plugin", "android", "ios"):
        outputs.append(sync_mod.sync(inv, {"cards": [], "lists": []}, board))
    ports = "|".join(str(p) for p in sorted(safety.LIVE_PORTS))
    as_target = re.compile(rf"(?:[:@]|\bport[ =]|localhost |127\.0\.0\.1 )(?:{ports})(?![0-9])", re.I)
    for out in outputs:
        for s in _strings(out):
            safety.check_text(s, "board tool output")     # a URL or host:port naming one
            assert not as_target.search(s), s
