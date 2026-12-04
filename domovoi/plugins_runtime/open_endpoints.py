"""Find a staged plugin's ``@open_endpoint`` and ``@device_endpoint``
routes for the install preview (design §4.11 / §5.1, PLG-1).

Both processes gate plugin mutations on the admin tier by default; a
route author moves a route off it with ``@device_endpoint`` (any paired
household device — the household token or an admin Bearer) or, rarely,
``@open_endpoint`` (no credential at all), both from ``domovoi.sdk`` /
``domovoi.webkit``. The trust screen promises to list every such route,
each tier under its own heading, so the admin sees who can call the
plugin BEFORE confirming. That list has to come from the staged source
without importing it — importing runs plugin code, and nothing runs
pre-confirm — so the package's Python files are walked with :mod:`ast`
(:mod:`domovoi.route_markers`, the one walk the load-time check uses
too) and every function that carries a marker is reported together with
the router decorator on the same ``def``. A function carrying BOTH
markers is reported as a conflict, which the installer refuses (the
runtime refuses to load it too).

The walk runs in a **throwaway subprocess** (``python -I route_markers.py
<package dir>`` — that file imports only the stdlib): ``ast.parse`` never
executes code, but a crafted source can still exhaust the parser
(recursion depth, memory), and that must not take the core down. The
subprocess is time-boxed; a failure refuses the install (fail closed —
a package the parser cannot read is one the trust screen cannot
describe).

The walk is static: it knows the documented shape (``@router.post("/x")``
over the marker over the ``def``, the marker imported under its own name
or a local alias). A marker applied any other way — ``setattr`` of the
marker attribute, a call instead of a decorator — is invisible HERE, and
that is why the load holds every route that is off the admin tier at
runtime against this same walk and refuses the ones it does not list
(``domovoi.webkit.unlisted_tier_routes``): what the trust screen did not
show never serves.
"""

from __future__ import annotations

import json
import logging
import subprocess
import sys
from pathlib import Path
from typing import Any

from domovoi import route_markers
from domovoi.route_markers import MARKERS, scan_marked_endpoints  # noqa: F401

log = logging.getLogger(__name__)

__all__ = [
    "scan_marked_endpoints",
    "scan_open_endpoints",
    "scan_device_endpoints",
    "collect_marked_endpoints",
    "collect_open_endpoints",
    "OpenEndpointScanError",
]

# The scan's time budget. It reads only the plugin's own .py files (a
# fraction of a second on an idle house), so running out means the house
# was starved: an install while the core booted on a loaded machine ran
# out of 60 s three times on Testing's plugin board (2026-12-04). The
# budget grows with the code to read, and a scan that runs out is tried
# once more with twice the time before the install is refused, with a
# reason that says the house was busy (``timed_out``).
SCAN_TIMEOUT_SEC = 60
SCAN_SEC_PER_MB = 30
SCAN_TIMEOUT_MAX_SEC = 300


class OpenEndpointScanError(RuntimeError):
    """The subprocess scan failed or timed out. ``timed_out``: it ran out
    of time twice (the house was busy), not a package it couldn't read."""

    def __init__(self, message: str, *, timed_out: bool = False) -> None:
        super().__init__(message)
        self.timed_out = timed_out


def scan_budget(package_dir: Path) -> float:
    """The scan's first budget for ``package_dir``: SCAN_TIMEOUT_SEC, plus
    SCAN_SEC_PER_MB for every megabyte of .py it holds, at most
    SCAN_TIMEOUT_MAX_SEC."""
    size = 0
    try:
        for f in Path(package_dir).rglob("*.py"):
            if "__pycache__" not in f.parts:
                try:
                    size += f.stat().st_size
                except OSError:
                    pass
    except OSError:
        pass
    return float(min(SCAN_TIMEOUT_MAX_SEC, SCAN_TIMEOUT_SEC + SCAN_SEC_PER_MB * size / 1_000_000))


def scan_open_endpoints(package_dir: Path) -> list[dict[str, Any]]:
    """The ``@open_endpoint`` routes of :func:`scan_marked_endpoints`."""
    return scan_marked_endpoints(package_dir)["open"]


def scan_device_endpoints(package_dir: Path) -> list[dict[str, Any]]:
    """The ``@device_endpoint`` routes of :func:`scan_marked_endpoints`."""
    return scan_marked_endpoints(package_dir)["device"]


def collect_open_endpoints(
    package_dir: Path, *, timeout: float | None = None
) -> list[dict[str, Any]]:
    """The ``open`` half of :func:`collect_marked_endpoints`."""
    return collect_marked_endpoints(package_dir, timeout=timeout)["open"]


def collect_marked_endpoints(
    package_dir: Path, *, timeout: float | None = None
) -> dict[str, list[dict[str, Any]]]:
    """Run :func:`scan_marked_endpoints` in a throwaway subprocess and
    return its ``{"open", "device", "conflicts"}`` records. ``timeout``:
    the first try's budget (default :func:`scan_budget`); a try that runs
    out is made once more with twice that. Raises
    :class:`OpenEndpointScanError` when the scan fails, runs out of time
    twice (``timed_out``), or reports a file it could not parse."""
    budget = scan_budget(package_dir) if timeout is None else float(timeout)
    try:
        return _collect_once(package_dir, budget)
    except subprocess.TimeoutExpired:
        log.warning("open-endpoint scan of %s ran out of %.0fs (a busy house?); trying once more "
                    "with %.0fs", Path(package_dir).name, budget, budget * 2)
    try:
        return _collect_once(package_dir, budget * 2)
    except subprocess.TimeoutExpired:
        raise OpenEndpointScanError(
            f"open-endpoint scan of {Path(package_dir).name} ran out of time twice "
            f"({budget:.0f}s, then {budget * 2:.0f}s): the house was too busy",
            timed_out=True,
        ) from None


def _collect_once(package_dir: Path, timeout: float) -> dict[str, list[dict[str, Any]]]:
    """One scan in its subprocess; ``subprocess.TimeoutExpired`` propagates."""
    # Run the walk's own file as a plain script: it imports only the
    # stdlib, so the child needs no domovoi on its path, and -I (isolated:
    # no env vars, no site customisation, no script dir or cwd on
    # sys.path) keeps the walk inert.
    proc_args = [
        sys.executable, "-I", "-X", "utf8",
        str(Path(route_markers.__file__).resolve()), str(package_dir),
    ]
    try:
        proc = subprocess.run(
            proc_args, capture_output=True, text=True, encoding="utf-8",
            timeout=timeout,
        )
    except OSError as e:  # pragma: no cover — interpreter missing
        raise OpenEndpointScanError(f"open-endpoint scan could not start: {e}")
    try:
        payload = json.loads(proc.stdout or "")
    except json.JSONDecodeError:
        payload = None
    if isinstance(payload, dict) and payload.get("error"):
        raise OpenEndpointScanError(f"open-endpoint scan: {payload['error']}")
    if proc.returncode != 0 or not isinstance(payload, dict):
        raise OpenEndpointScanError(
            "open-endpoint scan failed: "
            + (proc.stderr or proc.stdout or "").strip()[-1500:]
        )
    return {
        "open": list(payload.get("endpoints") or []),
        "device": list(payload.get("device_endpoints") or []),
        "conflicts": list(payload.get("conflicts") or []),
    }
