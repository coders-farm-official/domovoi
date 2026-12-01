"""Room cards show the room's display name, never its id (owner, 2026-11-30).

Home's room cards and the Settings -> Rooms cards used to title a room's
own card with its id ("kitchen", "living_room") while the room drawer's
header and the old rooms list showed its name from GET /api/rooms
("Kitchen", "Living room"). Now every word a person reads on those cards,
titles and aria-labels included, uses the name; the id only for a room
with no name (here the porch) or before the rooms read answers.

Driven by jsx_interact_harness.js on the real auth.js and data.js, with the
scripted fetch of test_web_home_page.py (like test_web_room_cards_live.py).
No DB; needs ``node``.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from domovoi.tests.test_web_home_page import (
    FILES, NOW, PAIRED_LS, PRELUDE, STATUS_ADMIN, house, room,
)
from domovoi.tests.test_web_room_satellites import _sat

REPO_ROOT = Path(__file__).resolve().parents[2]
HARNESS = Path(__file__).with_name("jsx_interact_harness.js")

GROUP = {"id": None, "name": None, "rooms": ["kitchen", "living_room"]}


def _room(rid: str, name, sats: list) -> dict:
    return {"room_id": rid, "name": name, "shared": False, "linked_rooms": [],
            "tunable_speakers": 0, "calibration": None, "satellites": sats,
            "health": {"state": "ok", "label": "all satellites fine", "hearing": len(sats),
                       "total": len(sats), "problems": 0}}


ROOMS = {"rooms": [_room("kitchen", "Kitchen", [_sat("kitchen", None)]),
                   _room("living_room", "Living room", [_sat("living_room", None)]),
                   _room("porch", None, [_sat("porch", None)])],
         "merge_offers": [], "link_suggestions": []}


def _np(rid: str) -> dict:
    return {"room_id": rid, "state": "play", "elapsed_sec": 30, "group": GROUP,
            "song": {"file": "music/Creep.mp3", "title": "Creep", "artist": "Radiohead",
                     "duration_sec": 238}}


def _table() -> dict:
    return house(**{"GET /api/auth/status": STATUS_ADMIN,
                    "GET /api/satellites": [
                        room("kitchen", now_playing=_np("kitchen"), in_call_with="living_room"),
                        room("living_room", now_playing=_np("living_room")),
                        room("porch")],
                    "GET /api/rooms": ROOMS,
                    "GET /api/capabilities": {"host_kind": "linux"},
                    "GET /api/satellites/join-problems": {"problems": []}})


# Every string a person reads inside an element: its text, titles and
# aria-labels, down through the children as written.
_WALK = r"""
const words = (n, out = []) => {
  if (n == null || typeof n === 'boolean') return out;
  if (typeof n === 'string' || typeof n === 'number') { out.push(String(n)); return out; }
  if (Array.isArray(n)) { n.forEach((x) => words(x, out)); return out; }
  if (n.props) {
    for (const k of ['title', 'aria-label']) if (typeof n.props[k] === 'string') out.push(n.props[k]);
    words(n.props.children, out);
  }
  return out;
};
"""

_HOME = _WALK + r"""
const cards = h.findAll((e) => w.__cls(e).includes('home-room') && e.props['data-room']);
const read = cards.map((c) => ({ room: c.props['data-room'], words: words(c) }));
await h.click((e) => e.type === 'button' && e.props.title === 'Kitchen: other rooms'); await w.__flush(h);
const menu = h.findAll((e) => e.props && e.props.role === 'menuitem').map((e) => words(e).join(' '));
return { cards: read, menu };
"""

_PAGE = _WALK + r"""
const cards = h.findAll((e) => e.type === 'button' && w.__cls(e).includes('sat-card'));
return { cards: cards.map((c) => words(c).join(' ')) };
"""


def _scenario(component: str, script: str, files: list) -> dict:
    head = (f"const __NOW0 = {NOW}; const __TABLE = {json.dumps(_table())};"
            f" const __LS = {json.dumps(PAIRED_LS)}; const __PHONE = null; const __MANIFEST = null;\n")
    return {"files": files, "component": component, "props": {"counts": {}},
            "setup": head + PRELUDE,
            "script": "const w = h.global('window'); h.render(); await w.__flush(h);\n" + script}


ROOMS_FILES = [f for f in FILES if f != "web/static/satellites.jsx"]
ROOMS_FILES.insert(ROOMS_FILES.index("web/static/calendar.jsx"), "web/static/satellite_media.jsx")
ROOMS_FILES.insert(ROOMS_FILES.index("web/static/calendar.jsx"), "web/static/satellites.jsx")


@pytest.fixture(scope="module")
def driven(tmp_path_factory) -> dict:
    node = shutil.which("node")
    assert node, "node is required to drive web/static JSX (see jsxcheck)"
    scenarios = {
        "home": _scenario("(window.__Auth = Auth, HomePage)", _HOME, FILES),
        "rooms_page": _scenario("(window.__Auth = Auth, SatellitesPage)", _PAGE, ROOMS_FILES),
    }
    spec = tmp_path_factory.mktemp("room-card-names") / "scenarios.json"
    spec.write_text(json.dumps(scenarios), encoding="utf-8")
    proc = subprocess.run([node, str(HARNESS), str(REPO_ROOT), f"@{spec}"],
                          capture_output=True, text=True, encoding="utf-8", timeout=180,
                          env={**os.environ, "TZ": "UTC"})
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    broken = {k: v["__harness_error"] for k, v in out.items()
              if isinstance(v, dict) and "__harness_error" in v}
    assert not broken, broken
    return out


# An id where a person reads: "kitchen" as a word in lower case, or the
# underscore id of the living room.
_ID = re.compile(r"\bkitchen\b|living_room")


def _card(d: dict, rid: str) -> str:
    found = [c for c in d["cards"] if c["room"] == rid]
    assert found, d["cards"]
    return " | ".join(found[0]["words"])


def test_home_cards_read_the_room_names(driven):
    d = driven["home"]
    kitchen = _card(d, "kitchen")
    assert "Kitchen" in kitchen
    for t in ("pause Kitchen", "Kitchen's queue", "open Kitchen's queue",
              "Kitchen in Settings → Rooms", "stop the group: Kitchen, Living room",
              "with Living room"):
        assert t in kitchen, (t, kitchen)
    # The chip's words are two children: "in call with " and the name.
    assert "in call with Living room" in kitchen.replace(" | ", ""), kitchen
    assert not _ID.search(kitchen), kitchen
    living = _card(d, "living_room")
    assert "Living room" in living and "pause Living room" in living
    assert not _ID.search(living), living


def test_home_group_menu_names_the_other_rooms(driven):
    menu = " | ".join(driven["home"]["menu"])
    assert "play in porch too" in menu, menu        # porch has no name: its id
    assert not _ID.search(menu), menu


def test_a_room_with_no_name_falls_back_to_its_id(driven):
    assert "porch" in _card(driven["home"], "porch")
    assert any(c.startswith("porch") or " porch " in f" {c} " for c in driven["rooms_page"]["cards"])


def test_rooms_page_cards_read_the_room_names(driven):
    cards = driven["rooms_page"]["cards"]
    assert any("Kitchen" in c for c in cards), cards
    assert any("Living room" in c for c in cards), cards
    for c in cards:
        assert not _ID.search(c), c
