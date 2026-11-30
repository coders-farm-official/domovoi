"""No web route is caught by a parametrised route declared before it.

MUS-21: ``GET /api/music/library/{track_id}`` was declared before
``GET /api/music/library/tag-changes``, so Starlette matched the word as a
track id and answered 422; the undo list never loaded. Starlette tries
routes in order, so a literal path must come before any route whose
pattern also matches it.
"""

from __future__ import annotations

from fastapi.routing import APIRoute
from starlette.routing import Match

from web.backend.main import app as web_app


def _shadowed() -> list[str]:
    routes = [r for r in web_app.routes if isinstance(r, APIRoute)]
    found: list[str] = []
    for i, later in enumerate(routes):
        if later.param_convertors:
            continue  # only literal paths: a {param} route has no one path to test
        for method in sorted(later.methods or ()):
            scope = {"type": "http", "path": later.path, "method": method, "root_path": ""}
            for earlier in routes[:i]:
                match, _ = earlier.matches(scope)
                if match is Match.FULL and earlier.path != later.path:
                    found.append(f"{method} {later.path} is caught by {earlier.path}")
                    break
    return found


def test_no_literal_route_is_caught_by_an_earlier_parametrised_one() -> None:
    assert _shadowed() == []


def test_the_tag_changes_list_is_reached_and_not_read_as_a_track_id() -> None:
    from fastapi.testclient import TestClient

    with TestClient(web_app) as client:
        r = client.get("/api/music/library/tag-changes")
    # Admin-only (security read): refused for want of a sign-in (501 before
    # the first-run setup, 401/403 after), never the 422 of "tag-changes"
    # read as a track id.
    assert r.status_code in (401, 403, 501), r.text
    assert "track_id" not in r.text
