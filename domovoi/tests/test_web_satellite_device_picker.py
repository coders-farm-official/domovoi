"""Each satellite of a room on its own (1.5.0): a room with several
satellites lists them in the room drawer's Satellites tab, and each one
opens its own view, so its Diagnostics and its support switch are
addressed to it alone. The picker that used to sit on the drawer's
Diagnostics and Settings tabs went with the separate satellite drawer
("satellites live inside their room"). A single device, or a row from an
older server (no ``devices``, no room in GET /api/rooms), opens on that
one device and addresses the room as before. The web half (``devices`` on
GET /api/satellites) is checked against ``_satellite_for`` directly.

Driven through domovoi/tests/jsx_interact_harness.js like
test_web_satellite_diagnostics.py. No DB; needs ``node``.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from domovoi.tests.test_web_satellite_diagnostics import _RESULTS
from domovoi.tests.test_web_satellite_supports import FILES, _SETUP, _row

REPO_ROOT = Path(__file__).resolve().parents[2]
HARNESS = Path(__file__).with_name("jsx_interact_harness.js")

_AUTH = r"""
globalThis.Auth = {
  status: { authenticated: true }, isLoggedIn: () => true,
  subscribe: () => () => {}, refreshStatus: () => Promise.resolve({ authenticated: true }),
};
// The dashboard's window is its global scope; this sandbox keeps them apart,
// so the drawer's bare SatSupportControl reads what support_session.jsx put
// on window.
Object.defineProperty(globalThis, 'SatSupportControl',
                      { get: () => window.SatSupportControl, configurable: true });
"""

# Open a satellite (by the name its row shows, or the only device), run its
# checks, then its Settings' support switch.
_SCRIPT = r"""
const w = h.global('window'); h.render(); await w.__settle(h);
await h.click((e) => w.__cls(e).includes('sat-card')); await w.__settle(h);
await h.click({ type: 'button', title: 'Satellites' }); await w.__settle(h);
const listed = h.findAll((e) => w.__cls(e).includes('room-sat-open')).map((e) => w.__deep(e).trim());
const want = %WANT%;
if (want) { await h.click((e) => w.__cls(e).includes('room-sat-open') && w.__deep(e).trim() === want); await w.__settle(h); }
const pickers = h.findAll({ type: 'select' }).length;
const hasChecks = !!h.find({ type: 'button', text: 'Diagnostics' });
if (hasChecks) {
  await h.click({ type: 'button', text: 'Diagnostics' }); await w.__settle(h);
  await h.click((e) => e.type === 'button' && w.__deep(e).includes('Run all')); await w.__settle(h);
}
await h.click({ type: 'button', text: 'Settings' }); await w.__settle(h);
const isBox = (e) => e.type === 'input' && e.props.type === 'checkbox'
  && h.inside(e, (a) => w.__deep(a).includes('Allow support sessions'));
const box = h.find(isBox);
if (box) { await h.change(isBox, true); await w.__settle(h); }
return { listed, pickers, hasChecks, box: !!box, text: h.text().join(' | '),
         calls: h.calls.map((c) => `${c.method} ${c.path}`) };
"""


def _devices(*devs: dict) -> list[dict]:
    base = {"name": None, "connected": True, "diagnostics": False, "support_allowed": False,
            "support_shell": False, "support_key_pinned": True, "support_key_changed": False}
    return [{**base, **d} for d in devs]


def _room_sat(sid: str, name: str | None) -> dict:
    return {"satellite_id": sid, "name": name, "sat_type": "voice", "board": None, "paired": True,
            "connected": True, "speaks_for_room": sid == "office", "output_latency_us": None,
            "calibrated_at": None, "needs_update": False, "kind": "voice", "version": "abc1234",
            "last_seen_at": None,
            "health": {"state": "ok", "label": "online", "hears": True, "reasons": []}}


_ROOMS = {"rooms": [{"room_id": "office", "name": "Office", "shared": True, "linked_rooms": [],
                     "tunable_speakers": 0, "calibration": None,
                     "satellites": [_room_sat("office", "Office speaker"),
                                    _room_sat("office_b", "Office desk")],
                     "health": {"state": "ok", "label": "all satellites fine", "hearing": 2,
                                "total": 2, "problems": 0}}],
          "merge_offers": [], "link_suggestions": []}


def _scenario(row: dict, *, rooms: dict | None = None, want: str | None = None) -> dict:
    api = {
        "GET /api/satellites": [row],
        "GET /api/satellites/approvals": [],
        "GET /api/satellites/pending": [],
        "GET /api/config/version": {"sha": "44f0fff"},
        "GET /api/capabilities": {"host_kind": "linux"},
    }
    if rooms is not None:
        api["GET /api/rooms"] = rooms
    for sid in ("office", "office_b"):
        api[f"POST /api/satellites/{sid}/diagnostics"] = {**_RESULTS, "room_id": sid}
        api[f"POST /api/satellites/{sid}/support/allow"] = {"satellite_id": sid, "allowed": True}
    return {
        "files": [*FILES, "web/static/support_session.jsx"], "component": "SatellitesPanel",
        "setup": _SETUP + _AUTH, "api": api,
        "script": _SCRIPT.replace("%WANT%", json.dumps(want)),
    }


@pytest.fixture(scope="module")
def driven(tmp_path_factory) -> dict:
    node = shutil.which("node")
    assert node, "node is required to drive web/static JSX"
    shared = _row("office", board=None, supports=None)
    shared["diagnostics"] = True
    # The office's speaker (its id is the room's) offers no checks; the
    # second satellite does.
    shared["devices"] = _devices({"satellite_id": "office", "name": "Office speaker"},
                                 {"satellite_id": "office_b", "name": "Office desk",
                                  "diagnostics": True, "support_shell": True})
    single = _row("office", board=None, supports=None)
    single["diagnostics"] = True
    single["devices"] = _devices({"satellite_id": "office", "diagnostics": True})
    older = _row("office", board=None, supports=None)
    older["diagnostics"] = True  # an older server: no "devices"
    for row in (single, older):
        row["support_key_pinned"] = True  # the switch asks nothing first
    scenarios = {"desk": _scenario(shared, rooms=_ROOMS, want="Office desk"),
                 "speaker": _scenario(shared, rooms=_ROOMS, want="Office speaker"),
                 "single": _scenario(single), "older": _scenario(older)}
    spec = tmp_path_factory.mktemp("sat-dev") / "scenarios.json"
    spec.write_text(json.dumps(scenarios), encoding="utf-8")
    proc = subprocess.run([node, str(HARNESS), str(REPO_ROOT), f"@{spec}"],
                          capture_output=True, text=True, encoding="utf-8", timeout=180)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    broken = {k: v["__harness_error"] for k, v in out.items()
              if isinstance(v, dict) and "__harness_error" in v}
    assert not broken, broken
    return out


def test_the_satellites_tab_lists_every_satellite_of_the_room(driven):
    assert driven["desk"]["listed"] == ["Office speaker", "Office desk"]
    # No device picker anywhere: each satellite has its own view.
    assert driven["desk"]["pickers"] == 0


def test_a_satellites_checks_and_support_switch_are_its_own(driven):
    r = driven["desk"]
    assert r["hasChecks"] is True and r["box"] is True
    assert "POST /api/satellites/office_b/diagnostics" in r["calls"]
    assert "POST /api/satellites/office_b/support/allow" in r["calls"]
    assert "POST /api/satellites/office/diagnostics" not in r["calls"]
    assert "POST /api/satellites/office/support/allow" not in r["calls"]


def test_a_satellite_that_offers_no_checks_has_no_diagnostics_tab(driven):
    r = driven["speaker"]
    assert r["hasChecks"] is False
    assert not any("/diagnostics" in c for c in r["calls"])


@pytest.mark.parametrize("case", ["single", "older"])
def test_one_device_or_an_older_server_opens_that_device(driven, case):
    r = driven[case]
    assert r["pickers"] == 0
    assert "POST /api/satellites/office/diagnostics" in r["calls"]
    assert "POST /api/satellites/office/support/allow" in r["calls"]


# --- the web half: GET /api/satellites carries the room's devices ----------


async def test_the_list_names_each_device_with_its_own_facts(monkeypatch):
    from web.backend.api import satellites as web_sats

    async def no_np(*a, **kw):
        return None

    monkeypatch.setattr(web_sats, "_now_playing_for", no_np)
    row = {"room_id": "office", "control_port": 6650, "http_port": 8050, "last_connected_at": None}
    meta = {"office": {"room_id": "office", "name": "Office speaker", "support_allowed": True},
            "office_b": {"room_id": "office", "name": "Office desk", "support_key_pinned": True},
            "office_c": {"room_id": "office"}, "den": {"room_id": "den"}}
    snap = {"active_rooms": ["office", "den"], "active_satellites": ["den", "office", "office_b"],
            "satellite_diagnostics": ["office_b"], "satellite_support_shell": ["office_b"],
            "satellite_support_key_changed": ["office"]}
    sat = await web_sats._satellite_for(row, snap, {}, meta, {})
    devs = {d.satellite_id: d for d in sat.devices}
    assert list(devs) == ["office", "office_b", "office_c"]
    assert sat.diagnostics is True  # the room offers the tab: one device has checks
    assert (devs["office"].connected, devs["office"].diagnostics) == (True, False)
    assert devs["office"].support_allowed and devs["office"].support_key_changed
    assert devs["office"].name == "Office speaker"
    b = devs["office_b"]
    assert b.connected and b.diagnostics and b.support_shell and b.support_key_pinned
    assert not b.support_allowed and not b.support_key_changed
    assert devs["office_c"].connected is False and devs["office_c"].diagnostics is False
    # Offline, nothing is live; the stored switch stays.
    off = await web_sats._satellite_for(row, {**snap, "active_rooms": ["den"],
                                              "active_satellites": ["den"]}, {}, meta, {})
    assert off.diagnostics is False
    assert not any(d.connected or d.diagnostics for d in off.devices)
    assert {d.satellite_id: d.support_allowed for d in off.devices}["office"] is True


async def test_an_older_servers_snapshot_counts_the_rooms_own_device(monkeypatch):
    from web.backend.api import satellites as web_sats

    async def no_np(*a, **kw):
        return None

    monkeypatch.setattr(web_sats, "_now_playing_for", no_np)
    row = {"room_id": "office", "control_port": 6650, "http_port": 8050, "last_connected_at": None}
    meta = {"office": {"room_id": "office"}}
    snap = {"active_rooms": ["office"], "satellite_diagnostics": ["office"]}  # no active_satellites
    sat = await web_sats._satellite_for(row, snap, {}, meta, {})
    assert sat.diagnostics is True
    assert [(d.satellite_id, d.connected, d.diagnostics) for d in sat.devices] == [
        ("office", True, True)]
