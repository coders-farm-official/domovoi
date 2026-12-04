"""The satellite media fetch runs in the web process, under its import guard.

SAT-11 (satellite board, 2026-12-04): "Prepare a room's SD card" failed
about 3 s into its fetch with "'domovoi.kit_builder' is not importable in
the web dashboard process". The fetch runs in the web dashboard, whose
import guard (web/backend/plugin_host.py) refuses every NEW domovoi.*
import once it is installed; the core modules this process uses are
loaded before it (_WEB_BACKEND_CORE_IMPORTS). fetchers.pi_wheel_hashes
imports domovoi.kit_builder.wheels lazily, and it wasn't listed; nor were
domovoi.satellite_linux (the same function) and domovoi.kit_rooms (an
internet-off refresh).

This test starts the web app as it starts, installs the guard, and then
imports every module the satellite media code imports inside a function,
and runs the real pi_wheel_hashes. In a subprocess, so the guard never
reaches the rest of the run.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

_PROBE = r"""
import ast, importlib, json, pathlib, sys
sys.path.insert(0, sys.argv[1])
import web.backend.main  # the web app, as it starts
from web.backend import plugin_host
plugin_host.install_import_guard()
root = pathlib.Path(sys.argv[1])
targets = set()
for p in sorted((root / "domovoi" / "satellite_media").glob("*.py")):
    for fn in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for node in ast.walk(fn):
            if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("domovoi"):
                targets.update(f"domovoi.{a.name}" for a in node.names) if node.module == "domovoi" \
                    else targets.add(node.module)
blocked = {}
for t in sorted(targets):
    try:
        importlib.import_module(t)
    except ImportError as e:
        blocked[t] = str(e)
from domovoi.satellite_media import fetchers
hashes = fetchers.pi_wheel_hashes(root, "3.11")
try:
    importlib.import_module("domovoi.streaming")
    guard_holds = False
except ImportError:
    guard_holds = True
print(json.dumps({"targets": sorted(targets), "blocked": blocked,
                  "hashes": len(hashes), "guard_holds": guard_holds}))
"""


def _probe() -> dict:
    proc = subprocess.run(
        [sys.executable, "-P", "-c", _PROBE, str(REPO)],
        capture_output=True, text=True, encoding="utf-8", timeout=180, cwd=str(REPO),
    )
    assert proc.returncode == 0, proc.stderr[-3000:]
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_the_sd_card_fetch_imports_what_it_needs_under_the_guard() -> None:
    out = _probe()
    assert "domovoi.kit_builder.wheels" in out["targets"]      # the probe found the lazy imports
    assert out["blocked"] == {}, out["blocked"]
    assert out["hashes"] > 0                                   # pi_wheel_hashes ran for real
    # And the guard still refuses a core module no web code preloads.
    assert out["guard_holds"] is True
