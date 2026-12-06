"""Profile icons are the kit's own ids only (security F): "constructor" or
"__proto__" looked up in the page's ICONS object broke every other
player's room page. The hub drops an unknown icon (an old profile still
loads, with its initial) for a local profile, a by-mail seat restored from
the store and a friend host's players; the page's Avatar draws only an
icon ICONS itself holds.
"""

from __future__ import annotations

import json
import random
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from domovoi_plugin_games.hub import ICON_IDS, Hub, clean_icon
from domovoi_plugin_games.link.link import _clean_players

REPO = Path(__file__).resolve().parents[3]
GAMES = REPO / "plugins" / "games" / "web" / "static" / "games.jsx"
HARNESS = REPO / "domovoi" / "tests" / "jsx_render_harness.js"
BAD = ["constructor", "__proto__", "toString", "hasOwnProperty", "valueOf", "prototype", "nope"]


def test_the_hub_knows_the_pages_icon_ids_in_order() -> None:
    src = GAMES.read_text(encoding="utf-8")
    body = src[src.index("const ICONS = {"):src.index("const ICON_IDS")]
    assert tuple(re.findall(r"^  ([a-z_]+): \(\) =>", body, re.M)) == ICON_IDS


@pytest.mark.parametrize("icon", BAD + [None, 7, ["cat"]])
def test_an_unknown_icon_is_dropped_not_refused(icon) -> None:
    h = Hub(lambda: [], rng=random.Random(1))
    c = h.connect()
    h.receive(c, {"t": "hello", "profile": {"id": "p-alex-0001", "name": "Alex", "icon": icon},
                  "key": "key-of-p-alex-0001"})
    msgs = []
    while not c.outbox.empty():
        msgs.append(c.outbox.get_nowait())
    assert msgs[0]["t"] == "welcome"
    assert h.profiles["p-alex-0001"].icon is None


def test_a_known_icon_is_kept() -> None:
    assert all(clean_icon(i) == i for i in ICON_IDS)


@pytest.mark.parametrize("icon", BAD)
def test_a_stored_seat_with_an_unknown_icon_loads_without_it(icon) -> None:
    from test_seat_ids import Tag

    h = Hub(lambda: [Tag()], rng=random.Random(1))
    row = {"game": "tag", "mode": "mail", "host": "p-alex-0001", "options": {}, "seed": None, "events": [],
           "seats": [{"id": "p-alex-0001", "name": "Alex", "color": "#112233", "icon": icon},
                     {"id": "b" * 32 + "|p-sam-00001", "name": "Sam", "color": "#112233", "icon": icon}]}
    assert h.restore_table("BCDF", row)
    assert [h.profiles[s].icon for s in h.rooms["BCDF"].seats] == [None, None]


def test_a_friend_hosts_players_keep_only_known_icons() -> None:
    got = _clean_players([{"id": "a", "name": "A", "icon": "constructor"},
                          {"id": "b", "name": "B", "icon": "fox"},
                          {"id": "c", "name": "C"}])
    assert got == [{"id": "a", "name": "A", "icon": None}, {"id": "b", "name": "B", "icon": "fox"},
                   {"id": "c", "name": "C"}]


@pytest.mark.skipif(shutil.which("node") is None, reason="node isn't installed")
def test_avatar_draws_an_inherited_name_as_the_initial() -> None:
    file = "plugins/games/web/static/games.jsx"
    # Named by position: the harness's answer is a plain object ("__proto__" can't be a key in it).
    icons = [*BAD, "fox"]
    scenarios = {
        f"icon{i}": {"file": file, "component": "Avatar",
               "rawPreload": ["plugins/games/tests/react_component_stub.js"],
               "props": {"p": {"id": "s-0123456789ab", "name": "Kim", "color": "#112233", "icon": icon}}}
        for i, icon in enumerate(icons)
    }
    out = subprocess.run(["node", str(HARNESS), str(REPO), json.dumps(scenarios)],
                         capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert out.returncode == 0, out.stderr
    rendered = json.loads(out.stdout)
    by_icon = {icon: rendered[f"icon{i}"] for i, icon in enumerate(icons)}
    for icon in BAD:
        types = [e["type"] for e in by_icon[icon]]
        assert "svg" not in types and "span" in types, (icon, by_icon[icon])
    assert "svg" in [e["type"] for e in by_icon["fox"]]


def test_lookups_by_a_chosen_string_go_through_own() -> None:
    src = GAMES.read_text(encoding="utf-8")
    assert "ICONS[p.icon]" not in src and "store.profiles[store.current]" not in src
    assert "room.options[o.key]" not in src
    assert re.search(r"<GameBoundary [^>]*what=\"This table couldn't be shown.\">\s*<RoomView", src)
