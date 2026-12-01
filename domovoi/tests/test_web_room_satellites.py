"""Satellites live inside their room (1.5.0), driven through the real JSX
(jsx_interact_harness.js):

* every way that opened the separate satellite drawer opens the room drawer
  on that satellite: the addresses (#settings/rooms/room/<room>/sat/<id>,
  #settings/rooms/sat/<id>, the old #satellites/… ones), a card of the
  Rooms page, a second device's own row (folded into its room, no card of
  its own), and a satellite in no room yet (the drawer opens on it alone);
* the room cards' satellite icons (components.jsx SatelliteHealthIcons):
  one per satellite but a screen, each a link to the drawer on it, its
  health in words as its aria name, four on a phone then "+N", the room's
  roll-up in words; Home's card the same, its link opening the room;
* the drawer's Satellites tab: icon, name, health, version; a satellite
  opened in place; "Upgrade all" posting each behind device in turn to
  the per-device endpoint.

The web never works health out: every state and word here comes from the
GET /api/rooms fixture (domovoi/room_health.py makes them; its own test
pins the rules). No DB; needs ``node``.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from domovoi.tests.test_web_satellite_supports import FILES, _SETUP, _row

REPO_ROOT = Path(__file__).resolve().parents[2]
HARNESS = Path(__file__).with_name("jsx_interact_harness.js")
HOME_FILES = ["web/static/components.jsx", "web/static/satellites.jsx", "web/static/home.jsx"]


def _h(state: str, label: str, *codes: str) -> dict:
    sev = {"ok": "warn", "warn": "warn", "down": "down", "off": "off"}[state]
    return {"state": state, "label": label, "hears": state in ("ok", "warn"),
            "reasons": [{"code": c, "label": c.replace("_", " "), "severity": sev} for c in codes]}


def _sat(sid, name, *, kind="voice", board=None, connected=True, health=None, version="abc1234"):
    return {"satellite_id": sid, "name": name, "sat_type": "video" if kind == "video" else "voice",
            "board": board, "paired": True, "connected": connected, "speaks_for_room": sid == "kitchen",
            "output_latency_us": None, "calibrated_at": None, "needs_update": False, "kind": kind,
            "version": version, "last_seen_at": None, "health": health or _h("ok", "online")}


KITCHEN = {
    "room_id": "kitchen", "name": "Kitchen", "shared": True, "linked_rooms": [],
    "tunable_speakers": 0, "calibration": None,
    "satellites": [
        _sat("kitchen", "Kitchen Pi", health=_h("warn", "online, needs upgrade", "needs_upgrade"),
             version="old1111"),
        _sat("kitchen_2", "Kitchen phone", kind="phone", board="android_room",
             health=_h("warn", "online, needs upgrade", "needs_upgrade"), version="old1111"),
        _sat("kitchen_3", "Kitchen laptop", board="linux_pc", connected=False,
             health=_h("down", "offline", "offline")),
        _sat("kitchen_4", None, health=_h("off", "not set up yet", "not_set_up"), connected=False),
        _sat("kitchen_5", "Kitchen hall Pi"),
        _sat("kitchen_tv", "Kitchen screen", kind="video"),
    ],
    "health": {"state": "warn", "label": "2 satellites need attention", "hearing": 3,
               "total": 6, "problems": 3},
}
DEN = {"room_id": "den", "name": "Den", "shared": False, "linked_rooms": [], "tunable_speakers": 0,
       "calibration": None,
       "satellites": [_sat("den", "Den Pi", connected=False, health=_h("down", "offline", "offline"))],
       "health": {"state": "deaf", "label": "can't hear", "hearing": 0, "total": 1, "problems": 1}}
ROOMS = {"rooms": [DEN, KITCHEN], "merge_offers": [], "link_suggestions": []}

_HASH = r"""
window.__replaced = [];
window.history = { replaceState: (s, t, url) => { window.__replaced.push(url); window.location.hash = url; } };
if (__HASH) window.location.hash = __HASH;
"""


def _page(hash_: str = "", rows=None, rooms=ROOMS, script: str = "") -> dict:
    api = {
        "GET /api/satellites": rows if rows is not None else [_row("kitchen"), _row("den"),
                                                              _row("kitchen_2"), _row("garage")],
        "GET /api/satellites/approvals": [],
        "GET /api/satellites/pending": [],
        "GET /api/config/version": {"sha": "new2222"},
        "GET /api/capabilities": {"host_kind": "linux"},
    }
    if rooms is not None:
        api["GET /api/rooms"] = rooms
    return {"files": FILES, "component": "SatellitesPanel",
            "setup": f"const __HASH = {json.dumps(hash_)};\n" + _SETUP + _HASH,
            "api": api, "script": script or _OPENED}


# What the drawer on screen is about: its label and the device open.
_OPENED = r"""
const w = h.global('window'); h.render(); await w.__settle(h, 8);
const aside = h.find({ type: 'aside' });
const view = h.find((e) => w.__cls(e).includes('sat-device-view'));
return { aside: aside ? aside.props['aria-label'] : null,
         device: view ? view.props['data-satellite'] : null };
"""

_TARGETS = r"""
const w = h.global('window');
const t = w.__rdt;
const rooms = [
  { room_id: 'kitchen', satellites: [{ satellite_id: 'kitchen' }, { satellite_id: 'kitchen_2' }] },
  { room_id: 'den', satellites: [{ satellite_id: 'den' }] },
  { room_id: 'porch', satellites: [] },
];
const sats = [{ room_id: 'kitchen' }, { room_id: 'den' }, { room_id: 'kitchen_2' }, { room_id: 'garage' }];
const withDevices = [{ room_id: 'kitchen', devices: [{ satellite_id: 'kitchen' }, { satellite_id: 'kitchen_2' }] },
                     { room_id: 'kitchen_2', devices: [] }];
const porchRooms = [{ room_id: 'porch', name: 'Porch',
                      satellites: [{ satellite_id: 'porch_pi' }, { satellite_id: 'porch_phone' }] }];
const porchRows = [{ room_id: 'porch_pi' }, { room_id: 'porch_phone' }];
const watchDoc = ({ connected, version, reasons }) => ({ rooms: [{ room_id: 'r', satellites: [
  { satellite_id: 's1', connected, version, health: { reasons: reasons.map((code) => ({ code })) } }] }] });
const p = (s) => s.split('/');
return {
  room: t(p('room/kitchen'), rooms, sats),
  roomSat: t(p('room/kitchen/sat/kitchen_2'), rooms, sats),
  moved: t(p('room/den/sat/kitchen_2'), rooms, sats),
  sat: t(p('sat/kitchen_2'), rooms, sats),
  satIsRoom: t(p('sat/den'), rooms, sats),
  noRoom: t(p('sat/garage'), rooms, sats),
  emptyRoom: t(p('room/porch'), rooms, sats),
  unknown: t(p('sat/nowhere'), rooms, sats),
  nothing: t([], rooms, sats),
  forRow: w.__rfr({ room_id: 'kitchen' }, rooms),
  forStray: w.__rfr({ room_id: 'kitchen_2' }, rooms),
  forLoose: w.__rfr({ room_id: 'garage' }, rooms),
  stray: [w.rowIsOtherRoomsSatellite(sats[2], rooms, sats),
          w.rowIsOtherRoomsSatellite(sats[0], rooms, sats),
          w.rowIsOtherRoomsSatellite(sats[3], rooms, sats),
          w.rowIsOtherRoomsSatellite(sats[2], null, sats)],
  // Before the rooms answer: a row another row lists among its devices.
  early: [w.rowIsOtherRoomsSatellite(withDevices[1], null, withDevices),
          w.rowIsOtherRoomsSatellite(withDevices[0], null, withDevices)],
  // A room with no row of its own (its satellites still waiting): its first
  // satellite's row stands in for it; the second is folded into that card.
  standIn: [w.rowIsOtherRoomsSatellite(porchRows[0], porchRooms, porchRows),
            w.rowIsOtherRoomsSatellite(porchRows[1], porchRooms, porchRows),
            (w.roomForRow(porchRows[0], porchRooms) || {}).room_id],
  watch: {
    running: w.__ruw(watchDoc({ connected: true, version: 'old1', reasons: ['upgrading'] }), 's1', 'new2'),
    restarting: w.__ruw(watchDoc({ connected: false, version: 'old1', reasons: ['upgrading'] }), 's1', 'new2'),
    done: w.__ruw(watchDoc({ connected: true, version: 'new2', reasons: [] }), 's1', 'new2'),
    rolled: w.__ruw(watchDoc({ connected: true, version: 'old1', reasons: ['upgrade_rolled_back'] }), 's1', 'new2'),
    old: w.__ruw(watchDoc({ connected: true, version: 'old1', reasons: ['needs_upgrade'] }), 's1', 'new2'),
    gone: w.__ruw(watchDoc({ connected: false, version: 'old1', reasons: ['offline'] }), 's1', 'new2'),
    unread: w.__ruw(null, 's1', 'new2'),
  },
  hrefs: [w.roomDrawerHref('kitchen'), w.roomDrawerHref('kitchen', 'kitchen_2'), w.satDrawerHref('den')],
};
"""

_ICONS = r"""
const w = h.global('window'); h.render(); await w.__settle(h);
const links = h.findAll((e) => e.type === 'a').map((e) => ({
  href: e.props.href, label: e.props['aria-label'], cls: e.props.className,
  state: e.props['data-state'] || null, icon: (h.findAll((x) => x.type === 'Icon' && h.ancestors(x).includes(e))[0] || {}).props }));
const label = h.find((e) => w.__cls(e).includes('room-health-label'));
return { links: links.map((l) => ({ ...l, icon: l.icon ? l.icon.name : null })),
         label: label ? w.__deep(label) : null, labelState: label ? label.props['data-health'] : null,
         text: h.text().join(' | ') };
"""

_HOME_ROW = r"""
const w = h.global('window'); h.render(); await w.__settle(h);
const card = h.find((e) => w.__cls(e).includes('home-room'));
const main = h.find((e) => w.__cls(e).includes('home-room-main'));
const icons = h.findAll((e) => w.__cls(e).includes('sat-hicon')).map((e) => e.props.href);
return { health: card.props['data-health'] || null, main: main.props.href, icons };
"""

_DRAWER = r"""
const w = h.global('window'); h.render(); await w.__settle(h);
const view = h.find((e) => w.__cls(e).includes('sat-device-view'));
const reasons = h.findAll((e) => e.type === 'li' && e.props['data-code']).map((e) => e.props['data-code']);
const opened = view ? view.props['data-satellite'] : null;
const text = h.text().join(' | ');
let listed = null;
if (view) {
  await h.click({ type: 'button', title: 'All satellites' }); await w.__settle(h);
}
listed = h.findAll((e) => w.__cls(e).includes('room-sat-row')).map((e) => [
  e.props['data-state'], w.__deep(h.find((x) => w.__cls(x).includes('room-sat-open') && h.ancestors(x).includes(e)) || '')]);
const upgradeAll = !!h.find({ type: 'button', text: 'Upgrade all' });
if (upgradeAll) { await h.click({ type: 'button', text: 'Upgrade all' }); await w.__settle(h); }
return { opened, reasons, text, listed, upgradeAll, listText: h.text().join(' | '),
         calls: h.calls.filter((c) => c.method !== 'GET').map((c) => `${c.method} ${c.path}`),
         asked: h.global('window').__asked || [], fired: h.fnCalls.map((c) => [c.name].concat(c.args)) };
"""

_CONFIRM_YES = "window.__asked = []; window.confirm = (m) => { window.__asked.push(m); return true; };"


def _drawer(focus=None, admin=True, room=KITCHEN, row=None):
    return {"files": FILES, "component": "RoomDrawer",
            "setup": _SETUP + "Auth = { status: {}, subscribe: () => () => {}, isLoggedIn: () => true,"
                     " headers: () => ({}), modalOpen: false };" + _CONFIRM_YES,
            "props": {"room": room, "row": row, "rooms": ROOMS["rooms"], "sats": [_row("kitchen")],
                      "admin": admin, "focus": focus},
            "fnProps": ["onClose", "onAddSatellite", "fire", "refresh"],
            "api": {"GET /api/config/version": {"sha": "new2222"},
                    "GET /api/rooms": {"rooms": [{**KITCHEN, "satellites": [
                        {**x, "version": "new2222", "health": _h("ok", "online")}
                        for x in KITCHEN["satellites"]]}]},
                    "POST /api/satellites/kitchen/upgrade": {"requested": True, "expected_sha": "new2222"},
                    "POST /api/satellites/kitchen_2/upgrade": {"requested": True, "expected_sha": "new2222"}},
            "script": _DRAWER}


SCENARIOS = {
    "targets": {"files": FILES,
                "component": "(window.__rdt = roomDrawerTarget, window.__rfr = roomDrawerForRow,"
                             " window.__ruw = roomUpgradeWatch, () => null)",
                "script": _TARGETS},
    "icons": {"files": FILES, "component": "SatelliteHealthIcons", "props": {"room": KITCHEN},
              "setup": _SETUP, "script": _ICONS},
    "icons_deaf": {"files": FILES, "component": "SatelliteHealthIcons", "props": {"room": DEN},
                   "setup": _SETUP, "script": _ICONS},
    "home_row": {"files": HOME_FILES, "component": "HomeRoomRow",
                 "props": {"s": _row("kitchen"), "stale": False, "sinceFetchSec": 0, "busy": False,
                           "room": KITCHEN},
                 "fnProps": ["onAct"], "setup": _SETUP, "script": _HOME_ROW},
    "home_row_stale": {"files": HOME_FILES, "component": "HomeRoomRow",
                       "props": {"s": _row("kitchen"), "stale": True, "sinceFetchSec": 0, "busy": False,
                                 "room": KITCHEN},
                       "fnProps": ["onAct"], "setup": _SETUP, "script": _HOME_ROW},
    "home_row_no_rooms": {"files": HOME_FILES, "component": "HomeRoomRow",
                          "props": {"s": _row("kitchen"), "stale": False, "sinceFetchSec": 0, "busy": False},
                          "fnProps": ["onAct"], "setup": _SETUP, "script": _HOME_ROW},
    "drawer_focus": _drawer(focus={"satId": "kitchen_3", "at": 1}, row=_row("kitchen")),
    "drawer_list": _drawer(),
    "drawer_screen": {**_drawer(focus={"satId": "kitchen_tv", "at": 1}, row=_row("kitchen")),
                      "props": {"room": KITCHEN, "row": _row("kitchen"), "rooms": ROOMS["rooms"],
                                "sats": [_row("kitchen"), {**_row("kitchen_tv"), "sat_type": "video"}],
                                "admin": True, "focus": {"satId": "kitchen_tv", "at": 1}}},
    "drawer_household": _drawer(admin=False),
    "link_room_sat": _page("#settings/rooms/room/kitchen/sat/kitchen_2"),
    "link_sat": _page("#settings/rooms/sat/kitchen_3"),
    "link_old": _page("#satellites/sat/kitchen_2"),
    "link_room": _page("#settings/rooms/room/den"),
    "link_loose": _page("#settings/rooms/sat/garage"),
    "no_link": _page(""),
    "close_clears": _page("#settings/rooms/sat/kitchen_2", script=r"""
const w = h.global('window'); h.render(); await w.__settle(h, 8);
const before = !!h.find({ type: 'aside' });
await h.click((e) => e.type === 'button' && h.inside(e, (a) => a.type === 'aside')
  && !!h.find((x) => x.type === 'Icon' && x.props.name === 'x' && h.ancestors(x).includes(e)));
await w.__settle(h);
return { before, after: !!h.find({ type: 'aside' }), replaced: w.__replaced };
"""),
    "card_opens_room": _page("", script=r"""
const w = h.global('window'); h.render(); await w.__settle(h, 8);
const cards = h.findAll((e) => w.__cls(e).includes('sat-card'));
const wraps = h.findAll((e) => w.__cls(e).includes('sat-card-wrap')).map((e) => e.props['data-health'] || null);
// The card reads the room's name, "Kitchen", not its id (owner, 2026-11-30).
const named = cards.map((c) => w.__deep(c)).filter((t) => t.includes('Kitchen')).length;
await h.click((e) => w.__cls(e).includes('sat-card') && w.__deep(e).includes('Kitchen')); await w.__settle(h);
const aside = h.find({ type: 'aside' });
return { cards: cards.length, named, wraps, aside: aside ? aside.props['aria-label'] : null,
         tab: !!h.find((e) => w.__cls(e).includes('sat-device-view')) };
"""),
}


@pytest.fixture(scope="module")
def driven(tmp_path_factory) -> dict:
    node = shutil.which("node")
    assert node, "node is required to drive web/static JSX"
    spec = tmp_path_factory.mktemp("room-sats") / "scenarios.json"
    spec.write_text(json.dumps(SCENARIOS), encoding="utf-8")
    proc = subprocess.run([node, str(HARNESS), str(REPO_ROOT), f"@{spec}"],
                          capture_output=True, text=True, encoding="utf-8", timeout=180)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    broken = {k: v["__harness_error"] for k, v in out.items()
              if isinstance(v, dict) and "__harness_error" in v}
    assert not broken, broken
    return out


# ─── where a link opens the drawer ────────────────────────────────────────


def test_addresses_resolve_to_the_room_a_satellite_is_in_now(driven):
    t = driven["targets"]
    assert t["room"] == {"roomId": "kitchen", "rowId": None, "satId": None}
    assert t["roomSat"] == {"roomId": "kitchen", "rowId": None, "satId": "kitchen_2"}
    assert t["moved"] == {"roomId": "kitchen", "rowId": None, "satId": "kitchen_2"}
    assert t["sat"] == {"roomId": "kitchen", "rowId": None, "satId": "kitchen_2"}
    assert t["satIsRoom"] == {"roomId": "den", "rowId": None, "satId": "den"}
    assert t["noRoom"] == {"roomId": None, "rowId": "garage", "satId": "garage"}
    assert t["emptyRoom"] == {"roomId": "porch", "rowId": None, "satId": None}
    assert t["unknown"] is None and t["nothing"] is None


def test_a_card_opens_its_room_a_second_devices_row_opens_its_room_on_it(driven):
    t = driven["targets"]
    assert t["forRow"] == {"roomId": "kitchen", "rowId": None, "satId": None}
    assert t["forStray"] == {"roomId": "kitchen", "rowId": None, "satId": "kitchen_2"}
    assert t["forLoose"] == {"roomId": None, "rowId": "garage", "satId": None}
    # Folded into its room; without the rooms list (and no `devices`) not.
    assert t["stray"] == [True, False, False, False]
    assert t["early"] == [True, False]
    assert t["standIn"] == [False, True, "porch"]
    assert t["hrefs"] == ["#settings/rooms/room/kitchen", "#settings/rooms/room/kitchen/sat/kitchen_2",
                          "#settings/rooms/sat/den"]


@pytest.mark.parametrize("case, aside, device", [
    ("link_room_sat", "Kitchen room", "kitchen_2"),
    ("link_sat", "Kitchen room", "kitchen_3"),
    ("link_old", "Kitchen room", "kitchen_2"),        # #satellites/… lands in Settings → Rooms
    ("link_room", "Den room", None),
    ("link_loose", "garage, not in a room yet", "garage"),
    ("no_link", None, None),
])
def test_a_link_opens_the_room_drawer_on_the_satellite(driven, case, aside, device):
    r = driven[case]
    assert r["aside"] == aside
    assert r["device"] == device


def test_closing_a_linked_drawer_takes_the_address_back(driven):
    r = driven["close_clears"]
    assert r["before"] is True and r["after"] is False
    assert r["replaced"][-1] == "#settings/rooms"


def test_the_rooms_page_folds_a_second_devices_row_into_its_room(driven):
    r = driven["card_opens_room"]
    # kitchen, den and garage: kitchen_2 is the Kitchen's, not a room.
    assert r["cards"] == 3
    assert r["wraps"] == ["warn", "deaf", None]   # kitchen, den, garage (in no room)
    assert r["aside"] == "Kitchen room" and r["tab"] is False
    assert r["named"] == 1


# ─── the icons ────────────────────────────────────────────────────────────


def test_one_icon_per_satellite_but_a_screen_each_a_link_with_its_health(driven):
    links = driven["icons"]["links"]
    icons = [x for x in links if "sat-hicon" in x["cls"]]
    assert [x["href"] for x in icons] == [f"#settings/rooms/room/kitchen/sat/{s}" for s in
                                         ("kitchen", "kitchen_2", "kitchen_3", "kitchen_4", "kitchen_5")]
    assert [x["state"] for x in icons] == ["warn", "warn", "down", "off", "ok"]
    assert [x["icon"] for x in icons] == ["audio-lines", "smartphone", "audio-lines", "audio-lines",
                                         "audio-lines"]
    assert icons[0]["label"] == "Kitchen Pi, online, needs upgrade"
    assert icons[2]["label"] == "Kitchen laptop, offline"
    assert icons[3]["label"] == "Satellite for the Kitchen, not set up yet"
    # Never colour alone: every icon carries its words.
    assert all(x["label"] for x in icons)


def test_a_phone_shows_four_then_plus_n(driven):
    links = driven["icons"]["links"]
    icons = [x for x in links if "sat-hicon" in x["cls"]]
    assert [("extra" in x["cls"]) for x in icons] == [False, False, False, False, True]
    more = [x for x in links if "sat-hmore" in x["cls"]]
    assert len(more) == 1 and more[0]["href"] == "#settings/rooms/room/kitchen"
    assert "+1" in driven["icons"]["text"]


def test_the_room_says_its_health_in_words(driven):
    assert driven["icons"]["label"] == "2 satellites need attention"
    assert driven["icons"]["labelState"] == "warn"
    assert driven["icons_deaf"]["label"] == "can't hear"
    assert driven["icons_deaf"]["labelState"] == "deaf"


def test_homes_card_opens_the_room_and_carries_the_icons(driven):
    r = driven["home_row"]
    assert r["health"] == "warn" and r["main"] == "#settings/rooms/room/kitchen"
    assert r["icons"][:2] == ["#settings/rooms/room/kitchen/sat/kitchen",
                              "#settings/rooms/room/kitchen/sat/kitchen_2"]
    # The core down (a stale read): no health guessed from the last one.
    assert driven["home_row_stale"]["health"] is None and driven["home_row_stale"]["icons"] == []
    # No rooms read (a guest): the card as before.
    plain = driven["home_row_no_rooms"]
    assert plain["main"] == "#settings/rooms" and plain["icons"] == [] and plain["health"] is None


# ─── the drawer's Satellites tab ──────────────────────────────────────────


def test_the_drawer_opens_on_the_focused_satellite_with_its_reasons(driven):
    r = driven["drawer_focus"]
    assert r["opened"] == "kitchen_3"
    assert r["reasons"] == ["offline"]
    assert "Kitchen laptop" in r["text"] and "Restart satellite" in r["text"]


def test_the_satellites_tab_lists_name_health_and_version(driven):
    r = driven["drawer_list"]
    assert r["opened"] is None
    assert r["listed"][:4] == [["warn", "Kitchen Pi"], ["warn", "Kitchen phone"],
                               ["down", "Kitchen laptop"], ["off", "Satellite for the Kitchen"]]
    assert "old1111" in r["text"] and "online, needs upgrade" in r["text"]


def test_upgrade_all_posts_each_behind_satellite_in_turn(driven):
    r = driven["drawer_list"]
    assert r["upgradeAll"] is True
    assert r["calls"] == ["POST /api/satellites/kitchen/upgrade", "POST /api/satellites/kitchen_2/upgrade"]
    assert "Kitchen Pi" in r["asked"][0] and "Kitchen phone" in r["asked"][0]
    assert "One at a time" in r["asked"][0] and "may stop listening" in r["asked"][0]
    assert ["fire", "Upgraded 2 of 2"] in r["fired"]
    assert "Kitchen Pi upgraded" in r["listText"] and "Kitchen phone upgraded" in r["listText"]


def test_upgrade_all_waits_for_each_satellite_to_come_back(driven):
    w = driven["targets"]["watch"]
    assert (w["running"], w["restarting"], w["unread"]) == ("running", "running", "running")
    assert w["done"] == "done" and w["rolled"] == "rolled_back"
    assert w["old"] == "old_code" and w["gone"] == "not_back"


def test_a_screen_satellite_keeps_its_controls_in_its_own_view(driven):
    r = driven["drawer_screen"]
    assert r["opened"] == "kitchen_tv"
    assert "Restart kiosk" in r["text"] and "Restart satellite" in r["text"]


def test_upgrade_all_is_the_admins(driven):
    r = driven["drawer_household"]
    assert r["upgradeAll"] is False and r["calls"] == []
