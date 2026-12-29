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
    inv, stderr = repo_inventory
    by_key = {it["key"]: it for it in inv["items"]}
    assert re.fullmatch(r"[0-9a-f]{40}|unknown", inv["sha"])
    assert "api:GET /api/rooms" in by_key, f"web routes missing; inventory said:\n{stderr}"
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


def test_handler_and_core_gates_set_the_tier(repo_inventory) -> None:
    """A gate the handler applies in its body (check_admin_request + 401),
    and the core's gate on a web route that forwards the caller's
    credentials, count: the dependencies alone tiered these public."""
    inv, _ = repo_inventory
    by_key = {it["key"]: it["details"] for it in inv["items"]}
    for key in ("api:DELETE /api/auth/phone-grants/{grant_id}", "api:GET /api/auth/phone-grants",
                "api:GET /api/auth/sessions", "api:DELETE /api/auth/sessions/{token_hash}",
                "api:POST /api/auth/password", "api:POST /api/auth/phone-grant"):
        d = by_key[key]
        assert (d["auth"], d["dep_auth"], d["gate_in"]) == ("admin", "public", "handler"), key
        assert "handler:check_admin_request" in d["gates"], key
    assert by_key["api:POST /api/auth/phone-grant/exchange"]["auth"] == "read"
    for key in ("api:POST /api/auth/login", "api:POST /api/auth/setup", "api:GET /api/auth/status"):
        assert by_key[key]["auth"] == "public", key        # genuinely open (a credential in the body)
    enable = by_key["api:POST /api/plugins/{slug}/enable"]
    assert (enable["auth"], enable["gate_in"]) == ("admin", "core")
    assert "core:/v1/plugins/{}/enable" in enable["gates"]
    rooms = by_key["api:GET /api/rooms"]
    assert (rooms["auth"], rooms["dep_auth"], rooms["gate_in"]) == ("read", "read", "dependency")
    # A conditional check in the body is not the route's gate.
    episodes = by_key["api:GET /api/podcasts/subscriptions/{sub_id}/episodes"]
    assert episodes["auth"] == "public"


def test_route_tiers_on_a_static_scan(inventory_mod, tmp_path) -> None:
    api = tmp_path / "web" / "backend" / "api"
    api.mkdir(parents=True)
    (tmp_path / "domovoi").mkdir()
    (api / "things.py").write_text(
        "from fastapi import APIRouter, Depends, HTTPException, Request\n"
        "from domovoi import admin_auth\n"
        "from web.backend.domovoi_client import auth_forward_headers, post_admin\n"
        "router = APIRouter(prefix='/api/things')\n\n"
        "async def _need_token(request):\n"
        "    if await admin_auth.check_device_request(request) != 'ok':\n"
        "        raise HTTPException(status_code=401, detail='token')\n\n"
        "@router.delete('/{tid}')\n"
        "async def drop(tid: int, request: Request):\n"
        "    result = await admin_auth.check_admin_request(request, activity=True)\n"
        "    if result != 'ok':\n"
        "        raise HTTPException(status_code=401, detail='admin')\n\n"
        "@router.post('/swap')\n"
        "async def swap(request: Request):\n"
        "    await _need_token(request)\n\n"
        "@router.get('/peek')\n"
        "async def peek(request: Request, all: bool = False):\n"
        "    if all:\n"
        "        await admin_auth.require_admin_read(request)\n\n"
        "@router.get('/look', dependencies=[Depends(admin_auth.require_device_read)])\n"
        "async def look(request: Request):\n"
        "    result = await admin_auth.check_admin_request(request)\n"
        "    return {'admin': result == 'ok'}\n\n"
        "@router.post('/{tid}/go')\n"
        "async def go(tid: str, request: Request):\n"
        "    return await post_admin(f'/v1/admin/things/{tid}/go', headers=auth_forward_headers(request))\n",
        encoding="utf-8")
    (tmp_path / "domovoi" / "main.py").write_text(
        "from fastapi import FastAPI, Depends\n"
        "app = FastAPI()\n\n"
        "@app.post('/v1/admin/things/{thing_id}/go', dependencies=[Depends(require_admin_mutation)])\n"
        "async def core_go(thing_id: str):\n"
        "    return {}\n",
        encoding="utf-8")
    rows = {"web": inventory_mod.static_routes(tmp_path, "web"),
            "core": inventory_mod.static_routes(tmp_path, "core")}
    tiers = inventory_mod.route_tiers(tmp_path, rows)
    got = {(r["methods"][0], r["path"]): t for r, t in zip(rows["web"], tiers["web"])}
    assert got[("DELETE", "/api/things/{tid}")][0] == "admin"
    assert got[("DELETE", "/api/things/{tid}")][1]["gate_in"] == "handler"
    assert got[("POST", "/api/things/swap")][0] == "read"
    assert "handler:_need_token" in got[("POST", "/api/things/swap")][1]["gates"]
    assert got[("GET", "/api/things/peek")][0] == "public"          # only under an if
    assert got[("GET", "/api/things/look")] == ("read", {"dep_auth": "read", "gate_in": "dependency",
                                                         "gates": []})       # classifies, never refuses
    go = got[("POST", "/api/things/{tid}/go")]
    assert go[0] == "admin" and go[1]["gate_in"] == "core"
    assert go[1]["gates"] == ["core:/v1/admin/things/{}/go"]
    assert inventory_mod._path_matches("/v1/a/{}/b", "/v1/a/{x}/b")
    assert not inventory_mod._path_matches("/v1/a/{}/b", "/v1/a/{x}/c")
    assert inventory_mod._path_matches("/v1/files/{}/x/y", "/v1/files/{path:path}")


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


def test_a_covers_checklist_claims_keys_for_a_hand_card(sync_mod) -> None:
    """A hand card can't have its description edited, so it claims keys in a
    "Covers" checklist; no duplicate card is drafted for them."""
    board = json.loads(json.dumps(SYNTH_BOARD))
    hand = next(c for c in board["cards"] if c["id"] == "c3")
    hand["checklists"] = [
        {"name": "Run history", "items": [{"name": "2026-01-01 PASS ⟦api:POST /api/widgets⟧"}]},
        {"name": "Covers", "items": [{"name": "gadget detail ⟦api:GET /api/gadgets/{gadget_id}⟧"}]},
    ]
    assert sync_mod.checklist_covers(hand) == ["api:GET /api/gadgets/{gadget_id}"]
    api = sync_mod.sync(SYNTH_INVENTORY, board, "api", today="2026-01-02")
    # Only the Covers checklist counts: a key in another checklist is still added.
    assert {a["key"] for a in api["add"]} == {"api:POST /api/widgets"}
    assert "c3" not in {o["card_id"] for o in api["obsolete"]}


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


_FILE_LINE = re.compile(r"(?<![\w./-])([\w./-]+):[0-9]+(?![0-9.:])")


def _without_line_numbers(text: str) -> str:
    """``text`` with ``path:123`` cut to ``path`` where ``path`` is a file of
    the repository: a route on line 6370 of main.py is not a port."""
    return _FILE_LINE.sub(lambda m: m[1] if (REPO_ROOT / m[1]).is_file() else m[0], text)


def _live_target(safety) -> re.Pattern[str]:
    ports = "|".join(str(p) for p in sorted(safety.LIVE_PORTS))
    return re.compile(rf"(?:[:@]|\bport[ =]|localhost |127\.0\.0\.1 )(?:{ports})(?![0-9])", re.I)


def test_no_output_targets_a_live_port(repo_inventory, sync_mod, safety) -> None:
    inv, _ = repo_inventory
    outputs = [inv]
    for board in ("web", "api", "voice", "plugin", "android", "ios"):
        outputs.append(sync_mod.sync(inv, {"cards": [], "lists": []}, board))
    outputs.append(sync_mod.sync_grouped(inv, {"cards": [], "lists": []}, "api"))
    as_target = _live_target(safety)
    for out in outputs:
        for s in map(_without_line_numbers, _strings(out)):
            safety.check_text(s, "board tool output")     # a URL or host:port naming one
            assert not as_target.search(s), s


def test_a_source_line_is_not_read_as_a_port(safety) -> None:
    as_target = _live_target(safety)
    for port in sorted(safety.LIVE_PORTS):
        source = f"domovoi/main.py:{port}"
        for text in (source, f"**Source:** {source} (GET)", f"`{source}`, then"):
            assert not as_target.search(_without_line_numbers(text)), text
        # Real targets are still caught, beside a source line too.
        for text in (f"http://127.0.0.1:{port}/api", f"localhost:{port}", f"127.0.0.1 {port}",
                     f"port={port}", f"see {source} and http://house.lan:{port}"):
            assert as_target.search(_without_line_numbers(text)), text


# ---------------------------------------------------------------------------
# Grouped mode: the API board, one card per area.


def test_every_route_has_an_area_in_range(repo_inventory) -> None:
    inv, stderr = repo_inventory
    routes = [it for it in inv["items"] if it["kind"] in ("api", "ws")]
    assert routes
    per_area: dict[str, int] = {}
    for it in routes:
        assert it.get("area") and it["details"].get("area") == it["area"], it["key"]
        assert it["details"].get("area_title"), it["key"]
        assert it["area"].startswith("core:") == it["key"].startswith(("api:core:", "ws:core:")), it["key"]
        per_area[it["area"]] = per_area.get(it["area"], 0) + 1
    # 141 since the wake-word test (the wake-words area passed MAX_AREA and split).
    assert 60 <= len(per_area) <= 160, len(per_area)
    assert max(per_area.values()) <= 40, max(per_area.items(), key=lambda kv: kv[1])
    assert f"{len(per_area)} api areas" in stderr
    by_key = {it["key"]: it for it in routes}
    assert by_key["api:GET /api/rooms"]["area"] == "rooms"
    assert not any(it.get("area") for it in inv["items"] if it["kind"] not in ("api", "ws"))


def test_an_oversized_area_splits_by_path_segment(inventory_mod) -> None:
    inv = inventory_mod.Inventory()
    for i in range(30):
        inv.add(f"api:GET /api/widgets/{{wid}}/part{i}", "api", "t", "web/backend/api/widgets.py:1",
                {"path": f"/api/widgets/{{wid}}/part{i}", "auth": "read"})
    for i in range(15):
        inv.add(f"api:GET /api/widgets/extra{i}", "api", "t", "web/backend/api/widgets.py:1",
                {"path": f"/api/widgets/extra{i}", "auth": "read"})
    counts = inventory_mod.assign_areas(inv)
    assert counts == {"widgets/{wid}": 30, "widgets": 15}
    assert inv.items["api:GET /api/widgets/{wid}/part0"]["details"]["area_title"] == "Widgets · {wid}"


def _route(key: str, path: str, auth: str, area: str, title: str) -> dict:
    kind = "ws" if key.startswith("ws:") else "api"
    method = None if kind == "ws" else key.split(":", 1)[1].split(" ")[0].replace("core:", "")
    it = _item(key, kind, "api", key, path=path, auth=auth, service="web dashboard",
               area=area, area_title=title, **({"method": method} if method else {}))
    it["area"] = area
    return it


def _grouped_inventory(tier: str = "admin", with_new: bool = True, with_gone_area: bool = False) -> dict:
    items = [
        _route("api:GET /api/widgets", "/api/widgets", "read", "widgets", "Widgets"),
        _route("api:POST /api/widgets", "/api/widgets", tier, "widgets", "Widgets"),
        _route("ws:/ws/widgets", "/ws/widgets", "handler", "widgets", "Widgets"),
        _route("api:GET /api/gizmos", "/api/gizmos", "public", "gizmos", "Gizmos"),
    ]
    if with_new:
        items.append(_route("api:DELETE /api/widgets/{wid}", "/api/widgets/{wid}", "admin", "widgets", "Widgets"))
    return {"sha": "b" * 40, "generated": "2026-01-01T00:00:00+00:00", "items": items}


def _cl(card_id: str, texts: list[str]) -> list[dict]:
    return [{"name": "Routes × callers",
             "items": [{"id": f"{card_id}-i{n}", "name": t, "state": "incomplete"} for n, t in enumerate(texts)]}]


def test_route_items_fold_callers_by_tier_and_round_trip_the_key(sync_mod) -> None:
    admin = _route("api:POST /api/widgets", "/api/widgets", "admin", "widgets", "Widgets")
    items = sync_mod.route_items(admin)
    assert items == [
        "POST /api/widgets · signed out, wrong token → expect 401 ⟦api:POST /api/widgets⟧",
        "POST /api/widgets · paired device, member → expect 401/403 ⟦api:POST /api/widgets⟧",
        "POST /api/widgets · admin → expect 2xx ⟦api:POST /api/widgets⟧",
    ]
    for t in items:
        assert sync_mod.item_key(t) == "api:POST /api/widgets" and len(t) <= 400
    ws = sync_mod.route_items(_route("ws:/ws/widgets", "/ws/widgets", "handler", "widgets", "Widgets"))
    assert ws == ["WS /ws/widgets · signed out, paired device, member, admin, wrong token"
                  " → expect TODO(session): ⟦ws:/ws/widgets⟧"]
    long = _route("api:GET /api/" + "x" * 180, "/api/" + "x" * 180, "read", "x", "X")
    for t in sync_mod.route_items(long):
        assert len(t) <= 400 and sync_mod.item_key(t) == long["key"]
    assert sync_mod.item_key("OBSOLETE @ abc · GET /a · admin → expect 2xx ⟦api:GET /a⟧") == "api:GET /a"


def test_grouped_add_on_an_empty_board(sync_mod) -> None:
    out = sync_mod.sync_grouped(_grouped_inventory(), {"cards": [], "lists": []}, "api", today="2026-01-02")
    cards = {a["card"]["name"]: a["card"] for a in out["add"]}
    assert set(cards) == {"API-WIDGETS · Widgets", "API-GIZMOS · Gizmos"}
    w = cards["API-WIDGETS · Widgets"]
    assert w["desc"].startswith("Pile: HARNESS") and len(w["desc"]) <= 2048
    covers = sync_mod.covers_of(w["desc"])
    assert set(covers) == {"api:GET /api/widgets", "api:POST /api/widgets", "ws:/ws/widgets",
                           "api:DELETE /api/widgets/{wid}"}
    assert [cl["name"] for cl in w["checklists"]] == ["Routes × callers"]
    keys = {sync_mod.item_key(t) for t in w["checklists"][0]["items"]}
    assert keys == set(covers)
    c = out["summary"]["counts"]
    assert c["add"] == 2 and c["areas"] == 2
    assert c["add_items"] == sum(len(x["card"]["checklists"][0]["items"]) for x in out["add"])


def test_grouped_desc_falls_back_to_the_area_form(sync_mod) -> None:
    items = [_route(f"api:GET /api/widgets/{'p' * 60}{i}", f"/api/widgets/{'p' * 60}{i}", "read",
                    "widgets", "Widgets") for i in range(40)]
    inv = {"sha": "c" * 40, "items": items}
    out = sync_mod.sync_grouped(inv, {"cards": [], "lists": []}, "api", today="2026-01-02")
    card = out["add"][0]["card"]
    assert len(card["desc"]) <= 2048
    assert "**Covers:** area:widgets" in card["desc"] and "**Covers-count:** 40" in card["desc"]
    # Read back: an area-form card covers what its checklist items name.
    board = {"lists": [], "cards": [{"id": "w", "name": card["name"], "desc": card["desc"], "list": "l",
                                     "closed": False, "checklists": _cl("w", card["checklists"][0]["items"])}]}
    again = sync_mod.sync_grouped(inv, board, "api", today="2026-01-02")
    assert again["add"] == [] and again["add_items"] == [] and again["obsolete_items"] == []
    assert again["summary"]["counts"]["covered"] == 40
    # A new route in the area: items onto the card, and the count line moves.
    inv2 = {"sha": "c" * 40, "items": items + [_route("api:PUT /api/widgets", "/api/widgets", "admin",
                                                       "widgets", "Widgets")]}
    more = sync_mod.sync_grouped(inv2, board, "api", today="2026-01-02")
    assert [a["keys"] for a in more["add_items"]] == [["api:PUT /api/widgets"]]
    assert more["update_covers"] == [{"card_id": "w", "card_name": card["name"],
                                      "old_line": "**Covers-count:** 40", "new_line": "**Covers-count:** 41"}]


def test_grouped_actions_on_an_existing_board(sync_mod) -> None:
    base = sync_mod.sync_grouped(_grouped_inventory(with_new=False), {"cards": [], "lists": []}, "api",
                                 today="2026-01-02")
    w = next(a["card"] for a in base["add"] if a["area"] == "widgets")
    retired = "GET /api/retired · signed out → expect 401 ⟦api:GET /api/retired⟧"
    board = {"lists": [{"id": "l1", "name": "Widgets"}], "cards": [
        {"id": "w", "name": w["name"], "desc": w["desc"], "list": "l1", "closed": False,
         "checklists": _cl("w", w["checklists"][0]["items"] + [retired])},
        # An area card whose every route left the code.
        {"id": "o", "name": "API-OLDIES · Oldies", "desc": "Pile: HARNESS\n**Covers:** api:GET /api/oldies",
         "list": "l1", "closed": False,
         "checklists": _cl("o", ["GET /api/oldies · admin → expect 2xx ⟦api:GET /api/oldies⟧"])},
        {"id": "h", "name": "Gizmo smoke test", "desc": "Open GET /api/gizmos.", "list": "l1", "closed": False},
    ]}
    # POST /api/widgets changes tier admin -> public; DELETE is new.
    out = sync_mod.sync_grouped(_grouped_inventory(tier="public"), board, "api", today="2026-01-02")

    added = {a["area"]: a for a in out["add"]}
    assert set(added) == {"gizmos"}
    assert added["gizmos"]["card"]["list"] == "API · Web dashboard"

    by_card = {a["card_id"]: a for a in out["add_items"]}
    assert "api:DELETE /api/widgets/{wid}" in by_card["w"]["keys"]
    assert by_card["w"]["checklist"] == "Routes × callers"
    assert all(sync_mod.item_key(t) for t in by_card["w"]["items"])

    upd = {u["card_id"]: u for u in out["update_covers"]}
    assert "api:DELETE /api/widgets/{wid}" in upd["w"]["new_line"]
    assert upd["w"]["old_line"].startswith("**Covers:**")

    obs = {(o["card_id"], o["key"]): o for o in out["obsolete_items"]}
    gone = obs[("w", "api:GET /api/retired")]
    assert gone["new_text"] == f"OBSOLETE @ bbbbbbbbbb · {retired}"
    assert gone["item_id"] == f"w-i{len(w['checklists'][0]['items'])}"
    assert ("o", "api:GET /api/oldies") in obs
    assert [o["card_id"] for o in out["obsolete"]] == ["o"]
    assert out["obsolete"][0]["prepend"].startswith("Pile: OBSOLETE - api:GET /api/oldies")

    # admin -> public: three items become two, reworded in place; the third retired.
    rw = [r for r in out["reword_items"] if r["key"] == "api:POST /api/widgets"]
    assert rw and all(r["card_id"] == "w" and r["item_id"].startswith("w-i") for r in rw)
    want = set(sync_mod.route_items(_route("api:POST /api/widgets", "/api/widgets", "public", "w", "W")))
    assert {r["new_text"] for r in rw} <= want and len(rw) == 2
    assert ("w", "api:POST /api/widgets") in obs

    assert [s["card_id"] for s in out["suggest_covers"]] == ["h"]
    c = out["summary"]["counts"]
    assert (c["add"], c["obsolete"], c["reword_items"], c["update_covers"]) == (1, 1, 2, 1)
    assert c["obsolete_items"] == len(out["obsolete_items"]) == 3

    # An obsolete item is not read as covering its key again.
    board["cards"][0]["checklists"][0]["items"][-1]["name"] = gone["new_text"]
    again = sync_mod.sync_grouped(_grouped_inventory(tier="public"), board, "api", today="2026-01-02")
    assert ("w", "api:GET /api/retired") not in {(o["card_id"], o["key"]) for o in again["obsolete_items"]}


def test_fail_items_only_drafts_no_checklist_and_never_diffs_missing_routes(sync_mod, tmp_path) -> None:
    inv = _grouped_inventory()          # widgets: 4 routes, gizmos: 1
    empty = sync_mod.sync_grouped(inv, {"cards": [], "lists": []}, "api", today="2026-01-02",
                                  fail_items_only=True)
    cards = {a["area"]: a["card"] for a in empty["add"]}
    assert set(cards) == {"widgets", "gizmos"}
    for card in cards.values():
        assert "checklists" not in card
    assert "**Covers:** area:widgets" in cards["widgets"]["desc"]
    assert "**Covers-count:** 4" in cards["widgets"]["desc"]
    assert empty["summary"]["counts"]["add_items"] == 0 and empty["fail_items_only"] is True

    # An existing area card holding one failure item (route still in the
    # code) and one whose route left the code; the count is stale (3 -> 4).
    fail = "FAIL OPEN-GAP · GET /api/widgets · signed out → 200 (want 401) ⟦api:GET /api/widgets⟧"
    gone = "FAIL TOO-STRICT · GET /api/retired · admin → 401 ⟦api:GET /api/retired⟧"
    desc = cards["widgets"]["desc"].replace("**Covers-count:** 4", "**Covers-count:** 3")
    board = {"lists": [], "cards": [
        {"id": "w", "name": "API-WIDGETS · Widgets", "desc": desc, "list": "l", "closed": False,
         "checklists": _cl("w", [fail, gone])},
        # Its area left the code: obsoleted.
        {"id": "o", "name": "API-OLDIES · Oldies",
         "desc": "Pile: HARNESS\n**Covers:** area:oldies\n**Covers-count:** 2", "list": "l", "closed": False},
    ]}
    # POST /api/widgets changes tier too: no reword under the flag.
    out = sync_mod.sync_grouped(_grouped_inventory(tier="public"), board, "api", today="2026-01-02",
                                fail_items_only=True)
    assert out["add_items"] == [] and out["reword_items"] == []
    assert [(o["card_id"], o["key"]) for o in out["obsolete_items"]] == [("w", "api:GET /api/retired")]
    assert out["update_covers"] == [{"card_id": "w", "card_name": "API-WIDGETS · Widgets",
                                     "old_line": "**Covers-count:** 3", "new_line": "**Covers-count:** 4"}]
    assert [a["area"] for a in out["add"]] == ["gizmos"]          # widgets is covered by its area
    assert [o["card_id"] for o in out["obsolete"]] == ["o"]
    assert out["summary"]["counts"]["covered"] == 4

    # Count right: nothing to do for the card. Without the flag the same
    # board drafts the full checklist onto it.
    board["cards"][0]["desc"] = cards["widgets"]["desc"]
    again = sync_mod.sync_grouped(_grouped_inventory(tier="public"), board, "api", today="2026-01-02",
                                  fail_items_only=True)
    assert again["update_covers"] == [] and again["add_items"] == []
    plain = sync_mod.sync_grouped(_grouped_inventory(tier="public"), board, "api", today="2026-01-02")
    assert any(a["card_id"] == "w" for a in plain["add_items"])

    # A card still in the key form moves to the area form.
    board["cards"][0]["desc"] = "Pile: HARNESS\n**Covers:** api:GET /api/widgets, api:POST /api/widgets"
    moved = sync_mod.sync_grouped(_grouped_inventory(), board, "api", today="2026-01-02", fail_items_only=True)
    assert moved["update_covers"][0]["new_line"] == "**Covers:** area:widgets\n**Covers-count:** 4"

    # The command line: the flag, and only in grouped mode.
    inv_p, board_p, out_p = tmp_path / "inv.json", tmp_path / "board.json", tmp_path / "out.json"
    inv_p.write_text(json.dumps(inv), encoding="utf-8")
    board_p.write_text(json.dumps({"cards": [], "lists": []}), encoding="utf-8")
    assert sync_mod.main(["--inventory", str(inv_p), "--board", str(board_p), "--board-name", "api",
                          "--fail-items-only", "-o", str(out_p)]) == 0
    res = json.loads(out_p.read_text(encoding="utf-8"))
    assert res["fail_items_only"] is True and all("checklists" not in a["card"] for a in res["add"])
    with pytest.raises(SystemExit):
        sync_mod.main(["--inventory", str(inv_p), "--board", str(board_p), "--board-name", "web",
                       "--fail-items-only", "-o", str(out_p)])


def test_fail_items_only_reads_an_area_named_by_its_area_name(sync_mod) -> None:
    items = [_route("api:core:GET /v1/admin/config", "/v1/admin/config", "admin", "core:admin/config",
                    "Core · admin/config"),
             _route("api:core:PUT /v1/admin/config", "/v1/admin/config", "admin", "core:admin/config",
                    "Core · admin/config")]
    inv = {"sha": "f" * 40, "items": items}
    board = {"lists": [], "cards": [{
        "id": "k", "name": "API-CORE-ADMIN-CONFIG · Core · admin/config", "list": "l", "closed": False,
        "desc": "Pile: HARNESS\n**Covers:** area:core:admin/config\n**Covers-count:** 2"}]}
    out = sync_mod.sync_grouped(inv, board, "api", today="2026-01-02", fail_items_only=True)
    assert out["add"] == [] and out["update_covers"] == [] and out["obsolete"] == []
    assert out["summary"]["counts"]["covered"] == 2


def test_grouped_mode_is_the_api_default_on_the_command_line(sync_mod, tmp_path) -> None:
    inv = tmp_path / "inv.json"
    board = tmp_path / "board.json"
    inv.write_text(json.dumps(_grouped_inventory()), encoding="utf-8")
    board.write_text(json.dumps({"cards": [], "lists": []}), encoding="utf-8")
    for extra, grouped in (([], True), (["--no-group-by-area"], False)):
        out = tmp_path / "out.json"
        assert sync_mod.main(["--inventory", str(inv), "--board", str(board), "--board-name", "api",
                              "-o", str(out), *extra]) == 0
        assert bool(json.loads(out.read_text(encoding="utf-8")).get("grouped")) is grouped
