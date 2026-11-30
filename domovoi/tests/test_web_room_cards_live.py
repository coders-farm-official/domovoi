"""Room cards follow an upgrade live, with no reload (2026-11-30).

Live bug: after "Upgrade satellite" the room cards on Home and in Settings
-> Rooms kept "needs upgrade" and the issues; a reload showed every room
healthy. The cards' health comes from GET /api/rooms, and neither page read
it again: Home only after a rooms push re-read /api/satellites, Settings ->
Rooms only when the NUMBER of satellites changed, and neither listened to
``satellites.health.changed`` (since this fix the push a device's
connection, code version and upgrade state move: web/backend/realtime.py
``satellites_health_digest``; domovoi/tests/test_satellites_health_push.py
drives the server half).

Here: the house as it was before the upgrade (one room, its Pi behind),
the server's answer changing to the upgraded one, then the push the core's
reconnect sends. The card must change on the push alone. Home re-reads only
/api/rooms on it (the cheap read: /api/satellites opens an MPD connection
per room), debounced, and not while the tab is hidden.

Driven by jsx_interact_harness.js on the REAL auth.js and data.js, with the
scripted fetch and socket of test_web_home_page.py. No DB; needs ``node``.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from domovoi.tests.test_web_home_page import (
    FILES, NOW, PAIRED_LS, PRELUDE, STATUS_ADMIN, house, room,
)
from domovoi.tests.test_web_room_satellites import _h, _sat

REPO_ROOT = Path(__file__).resolve().parents[2]
HARNESS = Path(__file__).with_name("jsx_interact_harness.js")


def _rooms(health: dict, version: str, room_health: dict) -> dict:
    return {"rooms": [{"room_id": "kitchen", "name": "Kitchen", "shared": False, "linked_rooms": [],
                       "tunable_speakers": 0, "calibration": None,
                       "satellites": [_sat("kitchen", "Kitchen Pi", health=health, version=version)],
                       "health": room_health}],
            "merge_offers": [], "link_suggestions": []}


BEHIND = _rooms(_h("warn", "online, needs upgrade", "needs_upgrade"), "old1111",
                {"state": "warn", "label": "1 satellite needs attention", "hearing": 1,
                 "total": 1, "problems": 1})
UPGRADED = _rooms(_h("ok", "online"), "new2222",
                  {"state": "ok", "label": "all good", "hearing": 1, "total": 1, "problems": 0})
# What the push carries after the hello on the new code (the digest).
PUSH = {"type": "satellites.health.changed",
        "data": {"kitchen": {"connected": True, "version": "new2222", "upgrade": "done"}}}


def _scenario(table: dict, component: str, script: str, *, ls: dict, files: list = FILES) -> dict:
    head = (f"const __NOW0 = {NOW}; const __TABLE = {json.dumps(table)};"
            f" const __LS = {json.dumps(ls)}; const __PHONE = null; const __MANIFEST = null;\n")
    return {"files": files, "component": component, "props": {"counts": {}},
            "setup": head + PRELUDE,
            "script": "const w = h.global('window'); h.render(); await w.__flush(h);\n" + script}


# Read the card, swap the server's answer, push, wait out the debounce.
_COMMON = r"""
const n = (p) => w.__fetches.filter((f) => f.path === p).length;
const wait = async () => { await new Promise((r) => setTimeout(r, 450)); await w.__flush(h); };
const card = () => {
  const el = h.find((e) => (w.__cls(e).includes('home-room') || w.__cls(e).includes('sat-card-wrap'))
                           && e.props['data-health']);
  return el ? { health: el.props['data-health'], text: w.__deepText(el) } : null;
};
const blob = () => h.tree().map((e) => [e.text].concat(Object.values(e.props || {})
  .filter((v) => typeof v === 'string')).join(' ')).join('\n');
w.__wsOpen(); await w.__flush(h);
const before = { card: card(), behind: blob().includes('needs upgrade') };
const rooms0 = n('/api/rooms'); const sats0 = n('/api/satellites');
w.__table['GET /api/rooms'] = __UPGRADED;
"""

_LIVE = _COMMON + r"""
const doc = h.global('document');
if (__HIDDEN) doc.hidden = true;
w.__wsEmit(__PUSH);
const immediately = n('/api/rooms') - rooms0;
await wait();
const hidden = { rooms: n('/api/rooms') - rooms0, card: card() };
if (__HIDDEN) { doc.hidden = false; w.__setNow(__T + 20000); w.__fire('focus'); await wait(); await wait(); }
return { before, immediately, hidden, after: card(), behind: blob().includes('needs upgrade'),
         rooms: n('/api/rooms') - rooms0, sats: n('/api/satellites') - sats0 };
"""


def _script(*, hidden: bool = False) -> str:
    return (f"const __UPGRADED = {json.dumps(UPGRADED)}; const __PUSH = {json.dumps(PUSH)};"
            f" const __HIDDEN = {json.dumps(hidden)}; const __T = {NOW};\n" + _LIVE)


def _table() -> dict:
    return house(**{"GET /api/auth/status": STATUS_ADMIN,
                    "GET /api/satellites": [room("kitchen")],
                    "GET /api/rooms": BEHIND,
                    "GET /api/capabilities": {"host_kind": "linux"},
                    "GET /api/satellites/join-problems": {"problems": []}})


HOME = "(window.__Auth = Auth, HomePage)"
ROOMS_PAGE = "(window.__Auth = Auth, SatellitesPage)"
# The Rooms page shows a room's photo and video results too.
ROOMS_FILES = [f for f in FILES if f != "web/static/satellites.jsx"]
ROOMS_FILES.insert(ROOMS_FILES.index("web/static/calendar.jsx"), "web/static/satellite_media.jsx")
ROOMS_FILES.insert(ROOMS_FILES.index("web/static/calendar.jsx"), "web/static/satellites.jsx")


@pytest.fixture(scope="module")
def driven(tmp_path_factory) -> dict:
    node = shutil.which("node")
    assert node, "node is required to drive web/static JSX (see jsxcheck)"
    scenarios = {
        "home": _scenario(_table(), HOME, _script(), ls=PAIRED_LS),
        "home_hidden": _scenario(_table(), HOME, _script(hidden=True), ls=PAIRED_LS),
        "rooms_page": _scenario(_table(), ROOMS_PAGE, _script(), ls=PAIRED_LS, files=ROOMS_FILES),
    }
    spec = tmp_path_factory.mktemp("room-cards-live") / "scenarios.json"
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


def test_home_card_turns_green_on_the_push_after_an_upgrade(driven) -> None:
    out = driven["home"]
    assert out["before"]["card"]["health"] == "warn" and out["before"]["behind"]
    assert out["immediately"] == 0                  # debounced, like the other room pushes
    assert out["rooms"] == 1                        # one re-read of the rooms' health...
    assert out["sats"] == 0                         # ...and not of /api/satellites (MPD per room)
    assert out["after"]["health"] == "ok"
    assert not out["behind"]


def test_home_hidden_tab_reads_the_health_when_it_is_back(driven) -> None:
    out = driven["home_hidden"]
    assert out["hidden"]["rooms"] == 0 and out["hidden"]["card"]["health"] == "warn"
    assert out["after"]["health"] == "ok" and not out["behind"]


def test_settings_rooms_card_turns_green_on_the_push_after_an_upgrade(driven) -> None:
    out = driven["rooms_page"]
    assert out["before"]["card"]["health"] == "warn" and out["before"]["behind"]
    assert out["rooms"] >= 1
    assert out["after"]["health"] == "ok"
    assert not out["behind"]
