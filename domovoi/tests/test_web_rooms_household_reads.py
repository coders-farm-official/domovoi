"""Settings -> Rooms, opened by a paired household browser, asks for nothing
admin-only (SAT-19).

The page read /api/satellites/approvals, /join-problems and the SD card's
/media/status, /media/targets and /media/jobs for everyone. Each answered
401 to a household browser, and the refusal popped the admin sign-in over a
page the household may read. Now those reads are the admin's alone: a
household browser gets the room list and no prompt; the admin still gets
every one of them.

Drives the real ``SatellitesPage`` through ``jsx_interact_harness.js``; no
DB, needs ``node``.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
INTERACT = Path(__file__).with_name("jsx_interact_harness.js")
FILES = ["web/static/components.jsx", "web/static/satellite_media.jsx",
         "web/static/satellites.jsx"]

ADMIN_ONLY = ("/api/satellites/approvals", "/api/satellites/join-problems",
              "/api/satellites/media/status", "/api/satellites/media/targets",
              "/api/satellites/media/jobs")

SAT = {"room_id": "kitchen", "name": "Kitchen", "online": True, "board": "pi5", "sat_type": "voice"}


def _setup(admin: bool) -> str:
    a = str(admin).lower()
    return f"""
globalThis.Auth = {{ status: {{ authenticated: {a} }}, subscribe: () => () => {{}},
  isLoggedIn: () => {a}, headers: () => ({{}}), modalOpen: false,
  requestLogin: () => {{ globalThis.__prompted = (globalThis.__prompted || 0) + 1; }} }};
"""


def _scenario(admin: bool) -> dict:
    return {
        "files": FILES,
        "component": "SatellitesPage",
        "api": {
            "GET /api/satellites": [SAT],
            "GET /api/satellites/pending": [],
            "GET /api/satellites/approvals": [],
            "GET /api/satellites/join-problems": {"problems": []},
            "GET /api/satellites/media/status": {},
            "GET /api/satellites/media/targets": [],
            "GET /api/satellites/media/jobs": [],
        },
        "setup": _setup(admin),
        "script": "h.render(); await h.settle(); h.rerender(); await h.settle();"
                  " return { paths: h.hookCalls.map((p) => 'GET ' + p).concat(h.calls.map((c) => c.method + ' ' + c.path)),"
                  " texts: h.text().map(String),"
                  " prompted: h.global('globalThis').__prompted || 0 };",
    }


@pytest.fixture(scope="module")
def driven() -> dict:
    node = shutil.which("node")
    assert node, "node is required to drive web/static JSX (see jsxcheck)"
    scenarios = {"household": _scenario(False), "admin": _scenario(True)}
    proc = subprocess.run(
        [node, str(INTERACT), str(REPO_ROOT), json.dumps(scenarios)],
        capture_output=True, text=True, encoding="utf-8", timeout=180,
    )
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    broken = {k: v["__harness_error"] for k, v in out.items() if "__harness_error" in v}
    assert not broken, broken
    return out


def _asked(paths: list[str], prefix: str) -> bool:
    return any(p.split("?")[0] == f"GET {prefix}" for p in paths)


def test_a_household_browser_asks_for_nothing_admin_only(driven) -> None:
    h = driven["household"]
    for path in ADMIN_ONLY:
        assert not _asked(h["paths"], path), (path, h["paths"])
    assert _asked(h["paths"], "/api/satellites")        # the room list still loads
    assert h["prompted"] == 0
    assert "prepare a room's SD card" not in " ".join(h["texts"])


def test_the_admin_still_reads_them(driven) -> None:
    a = driven["admin"]
    for path in ("/api/satellites/approvals", "/api/satellites/join-problems",
                 "/api/satellites/media/status"):
        assert _asked(a["paths"], path), (path, a["paths"])
