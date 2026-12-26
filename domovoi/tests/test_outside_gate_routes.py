"""Every route of the dashboard against an outside caller
(domovoi/outside_gate.py, web/backend/outside_policy.py). DB-free: the auth
primitives are auth_testkit's in-memory fakes."""

from __future__ import annotations

import re
from typing import Any

import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from domovoi import admin_auth, outside_gate
from domovoi.tests.auth_testkit import install_fake_db, web_app, web_client
from domovoi.tests.route_walk import iter_route_contexts
from web.backend import outside_policy
from web.backend.main import _STATIC_DIR

PUBLIC = "203.0.113.9"

#: Every gate a route can wear (test_route_auth_matrix explains each). A route
#: with none of them says below what an outside caller gets.
GATES = frozenset({
    "require_admin", "require_admin_mutation", "require_admin_security",
    "require_admin_read", "require_admin_bearer_read", "require_admin_security_read",
    "require_kids_admin_read", "require_device", "require_device_read",
    "require_device_media", "require_device_after_setup", "require_bridge",
    "require_chat_callback", "require_slot_secret",
})

#: The dashboard's routes that wear no gate, and what an outside caller with
#: nothing gets from each: "refused" (the middleware's default), "open" (the
#: sign-in surface, outside_policy.OPEN_ROUTES), "own" (a stricter check of
#: its own, OWN_CHECK_ROUTES) or "static" (shipped files).
#: A new ungated route fails the test below until it is written here.
POLICY: dict[tuple[str, str], str] = {
    ("GET", "/api/audiobooks"): "refused",
    ("GET", "/api/audiobooks/"): "refused",
    ("GET", "/api/audiobooks/{book_id}"): "refused",
    ("GET", "/api/audiobooks/{book_id}/audio"): "refused",
    ("GET", "/api/audiobooks/{book_id}/cover"): "refused",
    ("POST", "/api/auth/login"): "open",
    ("POST", "/api/auth/logout"): "refused",
    ("POST", "/api/auth/password"): "refused",
    ("POST", "/api/auth/phone-grant"): "refused",
    ("POST", "/api/auth/phone-grant/exchange"): "open",
    ("POST", "/api/auth/phone-grant/revoke"): "open",
    ("GET", "/api/auth/phone-grants"): "refused",
    ("DELETE", "/api/auth/phone-grants/{grant_id}"): "refused",
    ("POST", "/api/auth/resume"): "open",
    ("GET", "/api/auth/sessions"): "refused",
    ("DELETE", "/api/auth/sessions/{token_hash}"): "refused",
    ("POST", "/api/auth/setup"): "refused",
    ("GET", "/api/auth/status"): "open",
    ("GET", "/api/bundle"): "refused",
    ("GET", "/api/capabilities"): "refused",
    ("GET", "/api/capabilities/manual"): "refused",
    ("GET", "/api/chat/models"): "refused",
    ("WEBSOCKET", "/api/collab/{doc_id}"): "refused",
    ("GET", "/api/config"): "refused",
    ("GET", "/api/config/server-identity"): "refused",
    ("GET", "/api/config/version"): "refused",
    ("GET", "/api/containers/summary"): "refused",
    ("GET", "/api/devices/android-app"): "refused",
    ("POST", "/api/documents/upload"): "refused",
    ("GET", "/api/files/download"): "refused",
    ("GET", "/api/greetings"): "refused",
    ("GET", "/api/guest-wifi/screen"): "refused",
    ("GET", "/api/health"): "open",
    ("GET", "/api/help/search"): "refused",
    ("GET", "/api/house"): "open",
    ("GET", "/api/models/active"): "refused",
    ("GET", "/api/models/ai"): "refused",
    ("GET", "/api/models/hardware"): "refused",
    ("GET", "/api/models/slots"): "refused",
    ("POST", "/api/music/add-by-url"): "refused",
    ("GET", "/api/music/aliases"): "refused",
    ("GET", "/api/music/aliases/for-track/{track_id}"): "refused",
    ("GET", "/api/music/aliases/status"): "refused",
    ("GET", "/api/music/artist"): "refused",
    ("GET", "/api/music/artists"): "refused",
    ("GET", "/api/music/genre"): "refused",
    ("GET", "/api/music/genres"): "refused",
    ("GET", "/api/music/library"): "refused",
    ("GET", "/api/music/library/matching"): "refused",
    ("GET", "/api/music/library/stats"): "refused",
    ("GET", "/api/music/library/{track_id}"): "refused",
    ("GET", "/api/music/library/{track_id}/audio"): "refused",
    ("GET", "/api/music/library/{track_id}/cover"): "refused",
    ("GET", "/api/music/library/{track_id}/playlists"): "refused",
    ("GET", "/api/music/now-playing"): "refused",
    ("POST", "/api/music/pause/{room_id}"): "refused",
    ("POST", "/api/music/previous/{room_id}"): "refused",
    ("GET", "/api/music/queue/{room_id}"): "refused",
    ("POST", "/api/music/queue/{room_id}/add"): "refused",
    ("POST", "/api/music/queue/{room_id}/move"): "refused",
    ("POST", "/api/music/queue/{room_id}/play"): "refused",
    ("POST", "/api/music/queue/{room_id}/remove"): "refused",
    ("POST", "/api/music/resume/{room_id}"): "refused",
    ("POST", "/api/music/skip/{room_id}"): "refused",
    ("POST", "/api/music/stop/{room_id}"): "refused",
    ("GET", "/api/music/up-next/room/{room_id}"): "refused",
    ("GET", "/api/nav-layout"): "refused",
    ("GET", "/api/news/categories"): "refused",
    ("GET", "/api/offline-kit/{build_id}/{name}"): "refused",
    ("GET", "/api/playlists"): "refused",
    ("GET", "/api/playlists/{playlist_id}/tracks"): "refused",
    ("GET", "/api/plugins"): "refused",
    ("POST", "/api/plugins/install"): "refused",
    ("POST", "/api/plugins/install/{staged_id}/confirm"): "refused",
    ("GET", "/api/plugins/manifest"): "refused",
    ("POST", "/api/plugins/sources/check-all"): "refused",
    ("GET", "/api/plugins/updates"): "refused",
    ("POST", "/api/plugins/updates/check"): "refused",
    ("POST", "/api/plugins/{slug}/check-source"): "refused",
    ("POST", "/api/plugins/{slug}/disable"): "refused",
    ("POST", "/api/plugins/{slug}/enable"): "refused",
    ("POST", "/api/plugins/{slug}/uninstall"): "refused",
    ("POST", "/api/plugins/{slug}/upgrade"): "refused",
    ("GET", "/api/podcasts/discover/artwork/{key}"): "refused",
    ("GET", "/api/podcasts/episodes/{episode_id}/audio"): "refused",
    ("GET", "/api/podcasts/subscriptions"): "refused",
    ("GET", "/api/podcasts/subscriptions/{sub_id}/artwork"): "refused",
    ("GET", "/api/podcasts/subscriptions/{sub_id}/episodes"): "refused",
    ("POST", "/api/satellites/media/claim"): "own",
    ("POST", "/api/satellites/{room_id}/dropin/end"): "refused",
    ("POST", "/api/satellites/{room_id}/dropin/start"): "refused",
    ("GET", "/api/satellites/{room_id}/timer-announcements"): "refused",
    ("GET", "/api/satellites/{room_id}/timers"): "refused",
    ("WEBSOCKET", "/api/support-sessions/{session_id}/terminal"): "refused",
    ("GET", "/api/timers"): "refused",
    ("GET", "/api/timers/fires"): "refused",
    ("GET", "/api/voices"): "refused",
    ("GET", "/api/voices/{voice_id}/sample"): "refused",
    ("GET", "/api/wake-words"): "refused",
    ("GET", "/api/wake-words/{wake_word_id}/clips"): "refused",
    ("GET", "/fonts/{slug}/{name}"): "refused",
    ("GET", "/plugins/{slug}/static/{path:path}"): "static",
    ("WEBSOCKET", "/ws/state"): "refused",
}


def _calls(dependant: Any):
    for dep in getattr(dependant, "dependencies", ()):
        if dep.call is not None:
            yield dep.call
        yield from _calls(dep)


def _routes() -> list[tuple[str, str, Any]]:
    out = []
    for rc in iter_route_contexts(web_app.routes):
        path, dependant = getattr(rc, "path", None), getattr(rc, "dependant", None)
        if not path or dependant is None:
            continue
        methods = getattr(rc, "methods", None) or {"WEBSOCKET"}
        out += [(m, path, dependant) for m in sorted(methods) if m not in ("HEAD", "OPTIONS")]
    return out


ROUTES = _routes()


def _url(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "x", path)


def test_every_ungated_route_says_what_outside_gets() -> None:
    assert len(ROUTES) > 300
    missing = sorted(
        (m, p) for m, p, d in ROUTES
        if not GATES & {getattr(c, "__name__", "") for c in _calls(d)} and (m, p) not in POLICY)
    assert not missing, f"say what an outside caller gets, in POLICY: {missing}"
    gone = sorted(set(POLICY) - {(m, p) for m, p, _ in ROUTES})
    assert not gone, f"POLICY names routes that no longer exist: {gone}"
    assert {k for k, v in POLICY.items() if v == "open"} == set(outside_policy.OPEN_ROUTES)
    assert {k for k, v in POLICY.items() if v == "own"} == set(outside_policy.OWN_CHECK_ROUTES)


async def test_every_route_refuses_an_outside_caller_with_nothing(monkeypatch) -> None:
    """Admin-gated and ungated alike, by the middleware, before the route."""
    install_fake_db(monkeypatch, admin=True, device_token="d3v1ce-t0ken")
    through: list[tuple[str, str, int]] = []
    async with _outside_client() as c:
        for method, path, _ in ROUTES:
            if method == "WEBSOCKET" or POLICY.get((method, path)) in ("open", "own", "static"):
                continue
            r = await c.request(method, _url(path))
            refused = r.status_code == 401 and r.json().get("code") == outside_gate.CODE
            static = method == "GET" and outside_policy._static_file(_url(path), _STATIC_DIR)
            if not refused and not static:
                through.append((method, path, r.status_code))
    assert not through, through


def _outside_client():
    from httpx import ASGITransport, AsyncClient

    return AsyncClient(
        transport=ASGITransport(app=web_app, client=(PUBLIC, 5000)),
        base_url="http://test", headers={"X-Requested-With": "domovoi-tests"},
    )


@pytest.mark.parametrize("path", sorted({p for m, p, _ in ROUTES if m == "WEBSOCKET"}))
def test_every_socket_refuses_an_outside_caller_with_nothing(monkeypatch, path) -> None:
    install_fake_db(monkeypatch, admin=True, device_token="d3v1ce-t0ken")
    client = TestClient(web_app, client=(PUBLIC, 5000))
    with pytest.raises(WebSocketDisconnect) as e:
        with client.websocket_connect(_url(path)):
            pass
    assert (e.value.code, e.value.reason) == (1008, outside_gate.CODE)


@pytest.mark.parametrize(("method", "path", "open_"), [
    ("GET", "/", True),
    ("HEAD", "/index.html", True),
    ("GET", "/auth.js", True),
    ("GET", "/display.html", True),
    ("GET", "/plugins/radio/static/panel.js", True),
    ("GET", "/api/health", True),
    ("POST", "/api/auth/login", True),
    ("POST", "/", False),
    ("GET", "/nothing-here.js", False),
    ("GET", "/api/plugins/radio/stations", False),
    ("GET", "/plugins/radio/static/../../api", False),
    ("GET", "/../backend/main.py", False),
    ("GET", "/api/health/recent-problems", False),
    ("GET", "/api/auth/status/", False),
    ("GET", "/api/documents/text/../../../data.js", False),
    ("GET", "/x/../data.js", False),
    ("GET", "/./data.js", False),
    ("GET", "/" + "a" * 600, False),
])
def test_what_is_open(method, path, open_) -> None:
    scope = {"type": "http", "method": method, "path": path}
    assert outside_policy.is_open(scope, _STATIC_DIR) is open_


def test_no_socket_is_open() -> None:
    assert outside_policy.is_open({"type": "websocket", "path": "/"}, _STATIC_DIR) is False


async def test_a_home_caller_meets_the_route_as_before(monkeypatch) -> None:
    install_fake_db(monkeypatch, admin=False)
    async with web_client() as c:
        r = await c.get("/api/auth/sessions")
    assert r.json().get("code") != outside_gate.CODE
    assert admin_auth.DEVICE_TOKEN_BACKOFF.retry_after("127.0.0.1") == 0
