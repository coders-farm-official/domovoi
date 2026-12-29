"""Upload limits: a plugin zip that can be installed can be upgraded, and a
new route that takes a file cannot quietly get the 1 MiB default.

DB-free: the limit lookups are pure, and the proxy tests run the auth check
over ``install_fake_db``'s fakes with the core hop stubbed out.
"""

from __future__ import annotations

import inspect
import re

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from domovoi import transport_guard as tg
from domovoi.main import app as core_app
from domovoi.plugins_runtime import installer
from domovoi.tests.auth_testkit import bearer, install_fake_db, web_app
from domovoi.tests.route_walk import iter_route_contexts
from web.backend import middleware as mw
from web.backend.api import plugins as plugins_api

MB = 1024 * 1024
BROWSER = {"X-Requested-With": "XMLHttpRequest"}


# ─── Install and upgrade agree at every hop ───────────────────────────────


@pytest.mark.parametrize("root", ["/v1", "/api"])
def test_the_transport_guard_gives_upgrade_what_it_gives_install(root) -> None:
    assert tg.body_limit_for(f"{root}/plugins/demo_app/upgrade") == tg.body_limit_for(f"{root}/plugins/install")


def test_the_web_upload_budget_gives_upgrade_what_it_gives_install() -> None:
    assert mw.body_limit_for("/api/plugins/demo_app/upgrade") == mw.body_limit_for("/api/plugins/install")


def test_every_hop_holds_the_same_number_with_room_for_the_form() -> None:
    assert installer.MAX_ZIP_BYTES == tg.PLUGIN_ZIP_MAX_BYTES
    assert plugins_api._MAX_PROXY_BODY_BYTES == tg.PLUGIN_UPLOAD_BODY_BYTES
    assert mw.body_limit_for("/api/plugins/install") == tg.PLUGIN_UPLOAD_BODY_BYTES
    assert tg.body_limit_for("/v1/plugins/install") == tg.PLUGIN_UPLOAD_BODY_BYTES
    assert tg.PLUGIN_UPLOAD_BODY_BYTES > installer.MAX_ZIP_BYTES


@pytest.mark.parametrize(
    "path",
    [
        "/api/plugins/demo/upgrade/",
        "/api/plugins/demo/upgrade/more",
        "/api/plugins/demo/files/upgrade",
        "/api/plugins/demo/upgrades",
        "/api/plugins//upgrade",
        "/api/plugins/../upgrade",
        "/api/plugins/demo/upgrade\n",
        "/x/api/plugins/demo/upgrade",
        "/api/chat/doc-jobs/abc/stop",
    ],
)
def test_the_patterns_match_the_whole_path_only(path) -> None:
    assert tg.body_limit_for(path) == tg.default_body_limit()
    assert mw.body_limit_for(path) is None


@pytest.mark.parametrize("method", ["GET", "PUT", "PATCH", "DELETE"])
def test_the_bigger_upgrade_limit_is_for_post_only(method) -> None:
    assert tg.body_limit_for("/api/plugins/demo/upgrade", method) == tg.default_body_limit()
    assert mw.body_limit_for("/api/plugins/demo/upgrade", method) is None


@pytest.mark.parametrize("path", ["/api/plugins/install", "/v1/plugins/demo/upgrade"])
def test_a_too_large_plugin_says_the_limit_in_mb(path) -> None:
    body = tg.coded_413(path, tg.PLUGIN_UPLOAD_BODY_BYTES)
    assert body["code"] == "zip_too_large" and body["max_mb"] == 100
    assert "100 MB" in body["detail"]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/api/plugins/install", "/api/plugins/demo/upgrade"])
async def test_the_dashboard_hears_the_limit_in_mb(path) -> None:
    async with AsyncClient(transport=ASGITransport(app=web_app), base_url="http://test", headers=BROWSER) as c:
        r = await c.post(path, content=b"x", headers={"content-length": str(200 * MB)})
    assert r.status_code == 413
    assert "up to 100 MB" in r.json()["detail"]


# ─── The proxy holds a big body for an admin only ─────────────────────────


@pytest.fixture
def core_hop(monkeypatch):
    """The core, stubbed: records what the proxy forwards."""
    sent: list[bytes] = []
    real = httpx.AsyncClient

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request.content)
        return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr(
        plugins_api.httpx, "AsyncClient",
        lambda **kw: real(transport=httpx.MockTransport(answer), **kw),
    )

    async def no_resync(_path):
        return None

    monkeypatch.setattr(plugins_api, "_resync_registry", no_resync)
    return sent, real


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/api/plugins/install", "/api/plugins/demo/upgrade"])
@pytest.mark.parametrize(("token", "forwarded"), [("admin-token", True), ("wrong", False), (None, False)])
async def test_a_big_plugin_upload_is_forwarded_for_an_admin_only(
    path, token, forwarded, monkeypatch, core_hop
) -> None:
    sent, client = core_hop
    install_fake_db(monkeypatch, admin=True, sessions={"admin-token"})
    body = b"P" * (3 * MB)
    headers = {**BROWSER, **(bearer(token) if token else {})}
    async with client(transport=ASGITransport(app=web_app), base_url="http://test") as c:
        r = await c.post(path, content=body, headers=headers)
    assert r.status_code == 200  # the stub's answer: the core is who refuses
    assert sent == [body if forwarded else b""]


# ─── A route that takes a file has a limit ────────────────────────────────

#: What a handler that reads a big or binary body looks like.
_TAKES_A_BODY = re.compile(
    r"UploadFile|request\.stream\(|request\.body\(|request\.form\(|read_multipart\("
    r"|_read_install_body\(|_proxy_post\(|_read_body\(|_queue\.upload\("
)

#: Routes the pattern finds that are meant to keep the ordinary limit.
SMALL_ON_PURPOSE = {
    "/v1/phone/voice": "a voice turn is at most 30 seconds (960 kB)",
    "/api/chat/threads/{thread_id}/voice": "a voice turn is at most 30 seconds (960 kB)",
    "/api/plugins/updates/check": "JSON",
    "/api/plugins/sources/check-all": "JSON",
    "/api/plugins/{slug}/check-source": "JSON",
    "/api/plugins/{slug}/enable": "no body",
    "/api/plugins/{slug}/disable": "no body",
    "/api/plugins/{slug}/uninstall": "JSON",
}


def _body_routes():
    found = []
    for app in (core_app, web_app):
        for rc in iter_route_contexts(app.routes):
            endpoint = getattr(getattr(rc, "dependant", None), "call", None)
            path = getattr(rc, "path", None)
            methods = (getattr(rc, "methods", None) or set()) & {"POST", "PUT", "PATCH"}
            if endpoint is None or not path or not methods:
                continue
            if _TAKES_A_BODY.search(inspect.getsource(endpoint)):
                found += [(m, path) for m in methods]
    return sorted(set(found))


@pytest.mark.parametrize(
    "path",
    ["/api/plugins/install", "/api/plugins/{slug}/upgrade", "/v1/plugins/install",
     "/v1/plugins/{slug}/upgrade", "/api/chat/doc-jobs"],
)
def test_these_uploads_are_read_only_after_the_sign_in(path) -> None:
    """A File()/Form() parameter has FastAPI read the body before any
    dependency runs: under a big limit, that is anyone's body."""
    found = [
        rc for app in (core_app, web_app) for rc in iter_route_contexts(app.routes)
        if getattr(rc, "path", None) == path and "POST" in (getattr(rc, "methods", None) or ())
    ]
    assert len(found) == 1
    assert not found[0].dependant.body_params


def test_every_upload_route_has_a_limit_of_its_own() -> None:
    """A new route that takes a file needs an entry in
    ``transport_guard.UPLOAD_LIMITS`` (or ``POST_UPLOAD_LIMITS`` when its
    path has a name in the middle), or a reason in ``SMALL_ON_PURPOSE``.
    Before raising a limit, see that the route reads its body after its
    sign-in check (the test above)."""
    routes = _body_routes()
    # The walk found the routes it is about (route_walk.py: never vacuous).
    assert ("POST", "/api/plugins/{slug}/upgrade") in routes
    assert ("POST", "/v1/plugins/{slug}/upgrade") in routes
    assert ("POST", "/api/files/upload") in routes
    missing = []
    for method, path in routes:
        concrete = re.sub(r"\{[^}]+\}", "abc", path)
        if tg.body_limit_for(concrete, method) <= tg.default_body_limit() and path not in SMALL_ON_PURPOSE:
            missing.append(f"{method} {path}")
    assert missing == []
