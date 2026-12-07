"""Forgetting a station asks first (plugin board RAD-W06).

"forget" on a Stations row sent DELETE at once, and the station's song
detections went with it. Now it asks; cancelling sends nothing.

The real Stations page runs in ``jsx_interact_harness.js`` (which answers
``askConfirm`` through the scenario's ``window.confirm``): open a row's
details, press forget, answer, and read what the page sent.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
INTERACT_HARNESS = Path(__file__).with_name("jsx_interact_harness.js")
STATIONS = "plugins/radio/web/static/stations.jsx"
API = "/api/plugins/radio"

STATION = {
    "id": 7, "name": "KEXP", "source": "online",
    "stream_url": "https://example.com/kexp.mp3", "external_id": "uuid-kexp",
    "country_code": "US", "language": "english", "tags": ["indie"],
    "favorited": True, "sample_interval_sec": 180,
}


def _setup(answer: bool) -> str:
    return (
        "globalThis.usePlayback = () => ({ available: true, playItems() {} });\n"
        "globalThis.setTimeout = (fn) => 0;\n"
        "globalThis.clearTimeout = () => {};\n"
        "globalThis.__asked = [];\n"
        f"window.confirm = (msg) => {{ globalThis.__asked.push(msg); return {str(answer).lower()}; }};\n"
    )


SCRIPT = r"""
  h.render();
  await h.settle();
  h.rerender();
  const details = h.findAll({ type: 'button', title: 'details & detections' });
  if (!details.length) return { error: 'no details chevron', text: h.text() };
  await details[0].props.onClick();
  await h.settle();
  h.rerender();
  const forget = h.findAll((el) => el.type === 'button' && (el.text || '').includes('forget'));
  if (!forget.length) return { error: 'no forget button', text: h.text() };
  await forget[0].props.onClick();
  await h.settle();
  return {
    asked: h.global('__asked'),
    mutations: h.calls.filter((c) => c.method !== 'GET').map((c) => ({ method: c.method, path: c.path })),
  };
"""


def _scenario(answer: bool) -> dict:
    return {
        "files": ["web/static/components.jsx", STATIONS],
        "component": "window.DomovoiPlugins.radio.pages.StationsPage",
        "setup": _setup(answer),
        "api": {
            f"GET {API}/stations?favorited_only=true&limit=20&offset=0": [STATION],
            f"GET {API}/badge": {"favorites": 1},
            f"DELETE {API}/stations/7": None,
        },
        "script": SCRIPT,
    }


@pytest.fixture(scope="module")
def outcome() -> dict:
    node = shutil.which("node")
    assert node, "node is required to drive web/static JSX (see jsxcheck)"
    proc = subprocess.run(
        [node, str(INTERACT_HARNESS), str(REPO_ROOT),
         json.dumps({"cancel": _scenario(False), "confirm": _scenario(True)})],
        capture_output=True, text=True, encoding="utf-8", timeout=180,
    )
    assert proc.returncode == 0, proc.stderr
    res = json.loads(proc.stdout)
    for name in ("cancel", "confirm"):
        assert "__harness_error" not in res[name], res[name].get("__harness_error")
        assert "error" not in res[name], res[name]
    return res


def test_forget_asks_first_and_cancel_sends_nothing(outcome) -> None:
    cancel = outcome["cancel"]
    assert len(cancel["asked"]) == 1 and "Forget KEXP?" in cancel["asked"][0]
    assert cancel["mutations"] == [], cancel


def test_forget_confirmed_deletes_the_station(outcome) -> None:
    confirm = outcome["confirm"]
    assert len(confirm["asked"]) == 1
    assert confirm["mutations"] == [{"method": "DELETE", "path": f"{API}/stations/7"}], confirm
