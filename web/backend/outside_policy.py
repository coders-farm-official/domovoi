"""What the dashboard gives an outside caller who shows nothing
(:mod:`domovoi.outside_gate`): the sign-in surface, and nothing else.

Every other route, mount and plugin router is refused by default, so a new
one is closed without being listed anywhere. The list is pinned by
``domovoi/tests/test_outside_gate_routes.py``.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from domovoi import outside_gate

#: ``(method, path)`` an outside caller may use with nothing.
OPEN_ROUTES: frozenset[tuple[str, str]] = frozenset({
    ("GET", "/api/health"),
    # The open-tab hold asks which house this is before it sends anything;
    # a refusal here would read as an older house (and raise its card).
    ("GET", "/api/house"),
    ("GET", "/api/auth/status"),
    ("POST", "/api/auth/login"),
    ("POST", "/api/auth/resume"),
    ("POST", "/api/auth/phone-grant/exchange"),
    ("POST", "/api/auth/phone-grant/revoke"),
})

#: Routes with a check of their own that no outside caller passes: they
#: answer for themselves, in their own words.
OWN_CHECK_ROUTES: frozenset[tuple[str, str]] = frozenset({
    # A one-time pass, this PC only, no forwarding header.
    ("POST", "/api/satellites/media/claim"),
})

_MAX_STATIC_PATH = 512
_PLUGIN_STATIC = re.compile(r"/plugins/[A-Za-z0-9_-]+/static/[^\\]+\Z")


def _static_file(path: str, static_dir: Path) -> bool:
    """Whether ``path`` names a file the dashboard ships (the page itself,
    its scripts and pictures): matched against the files, never "anything
    that isn't an API"."""
    if path == "/":
        path = "/index.html"
    # The router matches the path as written while the file system would fold
    # "..": a path with dot segments names no file here. Nor is a long one
    # worth resolving.
    if "\\" in path or "\x00" in path or len(path) > _MAX_STATIC_PATH:
        return False
    if any(part in (".", "..") for part in path.split("/")) or path.startswith("/api/"):
        return False
    try:
        root = static_dir.resolve()
        target = (root / path.lstrip("/")).resolve()
        return target.is_relative_to(root) and target.is_file()
    except (OSError, ValueError):
        return False


def is_open(scope: dict[str, Any], static_dir: Path) -> bool:
    if scope.get("type") != "http":
        return False
    method, path = scope.get("method", ""), scope.get("path", "")
    if method == "HEAD":
        method = "GET"
    if (method, path) in OPEN_ROUTES:
        return True
    if (method, path) in OWN_CHECK_ROUTES:
        return outside_gate.this_pc_rule_can_judge(scope)
    if method != "GET":
        return False
    if len(path) <= _MAX_STATIC_PATH and _PLUGIN_STATIC.match(path):
        return ".." not in path.split("/")
    return _static_file(path, static_dir)
