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
from fastapi import params
from httpx import ASGITransport, AsyncClient

from domovoi import admin_auth
from domovoi import transport_guard as tg
from domovoi.auth import require_admin
from domovoi.main import app as core_app
from domovoi.plugins_runtime import installer
from domovoi.signin_first import SignInBeforeBodyRoute, sign_in_gates
from domovoi.tests.auth_testkit import COOKIE, bearer, install_fake_db, web_app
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
    read = 0

    async def counting(scope, receive, send):
        async def counted():
            nonlocal read
            message = await receive()
            if message.get("type") == "http.request":
                read += len(message.get("body") or b"")
            return message

        await web_app(scope, counted, send)

    async with client(transport=ASGITransport(app=counting), base_url="http://test") as c:
        r = await c.post(path, content=body, headers=headers)
    assert r.status_code == 200  # the stub's answer: the core is who refuses
    assert sent == [body if forwarded else b""]
    assert read == (len(body) if forwarded else 0)


# ─── The two limit tables agree ───────────────────────────────────────────
#
# The web app has two: the outer transport guard (the core has only that one)
# and, inside it, web/backend/middleware.py. A limit the inner one raises
# means nothing unless the outer one lets the body reach it.


def test_every_prefix_the_web_table_raises_gets_as_much_from_the_outer_guard() -> None:
    short = [
        f"{method} {path}: {tg.body_limit_for(path, method)} < {limit}"
        for prefix, limit in mw.BODY_LIMITS
        for path in (prefix, prefix + "/abc")
        for method in ("POST", "PUT", "PATCH", "DELETE")
        if tg.body_limit_for(path, method) < limit
    ]
    assert short == []


def test_every_web_route_gets_as_much_from_the_outer_guard_as_the_web_table_says() -> None:
    """The same over the app's own routes, which also reaches the limits
    matched by a whole-path pattern."""
    seen, short = set(), []
    for rc in iter_route_contexts(web_app.routes):
        path = getattr(rc, "path", None)
        if not path:
            continue
        for method in (getattr(rc, "methods", None) or set()) & {"POST", "PUT", "PATCH", "DELETE"}:
            limit = mw.body_limit_for(_concrete(path), method)
            if limit is None:
                continue
            seen.add((method, path))
            if tg.body_limit_for(_concrete(path), method) < limit:
                short.append(f"{method} {path}")
    assert {("PUT", "/api/calendar/phones/{device_id}"), ("POST", "/api/plugins/{slug}/upgrade")} <= seen
    assert short == []


def test_a_phone_s_calendar_share_gets_eight_mb_at_both_web_hops_for_put_only() -> None:
    path = "/api/calendar/phones/phone-1"
    assert tg.body_limit_for(path, "PUT") == mw.body_limit_for(path, "PUT") == 8 * MB
    for method in ("POST", "PATCH", "DELETE"):
        assert tg.body_limit_for(path, method) == tg.default_body_limit()
        assert mw.body_limit_for(path, method) is None
    for other in (path + "/", path + "/more", "/api/calendar/phones"):
        assert tg.body_limit_for(other, "PUT") == tg.default_body_limit()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        b'{"calendars": [' + b"0," * MB + b"0]}",
        b'{"calendars": [{"calendar_id": "1", "name": "a", "events": [' + b"0," * MB + b"0]}]}",
    ],
    ids=["junk calendars", "junk events"],
)
async def test_a_2_mb_snapshot_gets_in_and_junk_in_it_is_one_error(body, monkeypatch) -> None:
    """Past both web guards and the sign-in to the validator (422, not 413),
    which stops at the first bad element."""
    install_fake_db(monkeypatch, admin=True, device_token="house-token")
    headers = {**BROWSER, "Content-Type": "application/json", "X-Device-Token": "house-token"}
    async with AsyncClient(transport=ASGITransport(app=web_app), base_url="http://test") as c:
        r = await c.put("/api/calendar/phones/phone-1", content=body, headers=headers)
    assert r.status_code == 422
    assert len(r.json()["detail"]) == 1


@pytest.mark.asyncio
async def test_a_snapshot_over_8_mb_is_413(monkeypatch) -> None:
    install_fake_db(monkeypatch, admin=True, device_token="house-token")
    headers = {**BROWSER, "Content-Type": "application/json", "X-Device-Token": "house-token"}
    async with AsyncClient(transport=ASGITransport(app=web_app), base_url="http://test") as c:
        r = await c.put("/api/calendar/phones/phone-1", content=b" " * (8 * MB + 1), headers=headers)
    assert r.status_code == 413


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


#: Gates that refuse before the first-run admin setup too; the others keep
#: the pre-setup LAN grace.
_CLOSED_BEFORE_SETUP = {require_admin, admin_auth.require_admin_security, admin_auth.require_device_after_setup}

#: Every path a limit table names.
_PREFIXES = sorted({p for p, _ in tg.UPLOAD_LIMITS} | {p for p, _ in mw.BODY_LIMITS})


def _concrete(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "abc", path)


def _spelled_under(template: str, prefix: str) -> str | None:
    """``template`` asked so that it lies under ``prefix``: a path parameter
    takes the prefix's own word. None when no spelling gets there."""
    have, want = template.strip("/").split("/"), prefix.strip("/").split("/")
    out: list[str] = []
    for i, word in enumerate(want):
        if i >= len(have):
            if not have[-1].endswith(":path}"):
                return None
            out.append(word)
        elif have[i].endswith(":path}"):
            return "/" + "/".join(out + want[i:])
        elif have[i].startswith("{") or have[i] == word:
            out.append(word)
        else:
            return None
    return "/" + "/".join(out + [_concrete(s) for s in have[len(want):]])


def _raised_limit_routes():
    """``(app, method, path, asked, route, dependant)`` for every write some
    spelling of which has a body limit above the ordinary one, from the
    apps' own route tables."""
    out = []
    for app in (core_app, web_app):
        for rc in iter_route_contexts(app.routes):
            path = getattr(rc, "path", None)
            dependant = getattr(rc, "dependant", None)
            if not path or dependant is None:
                continue
            spellings = [_concrete(path)] + [s for p in _PREFIXES if (s := _spelled_under(path, p))]
            for method in sorted((getattr(rc, "methods", None) or set()) & {"POST", "PUT", "PATCH", "DELETE"}):
                for asked in spellings:
                    if tg.body_limit_for(asked, method) > tg.default_body_limit():
                        route = getattr(rc, "original_route", None) or getattr(rc, "route", rc)
                        out.append((app, method, path, asked, route, dependant))
                        break
    return out


RAISED = _raised_limit_routes()


def _proxies_to_the_core(path: str, dependant) -> bool:
    """The web plugin proxy has no sign-in dependency: it holds a big body
    only for an admin (the proxy tests above)."""
    return path.startswith("/api/plugins/") and dependant.call.__module__ == plugins_api.__name__


def test_every_route_with_a_raised_limit_asks_who_is_calling_first() -> None:
    """A new route under a raised limit needs a sign-in gate, and, when
    FastAPI reads its body (File(), Form(), a model), the route class that
    runs the gate before that (domovoi/signin_first.py)."""
    found = {(method, asked) for _, method, _, asked, _, _ in RAISED}
    assert {("POST", "/api/chat/documents"), ("POST", "/api/files/upload"), ("POST", "/v1/print/jobs"),
            ("PATCH", "/api/voices/piper"), ("PATCH", "/api/wake-words/import"),
            ("POST", "/v1/plugins/install/uninstall")} <= found
    missed = []
    for _, method, path, _, route, dependant in RAISED:
        if _proxies_to_the_core(path, dependant):
            assert not dependant.body_params, path
            continue
        if not list(sign_in_gates(dependant)):
            missed.append(f"{method} {path}: no sign-in gate")
        elif dependant.body_params and not (
            isinstance(route, SignInBeforeBodyRoute) and list(sign_in_gates(route.dependant))
        ):
            missed.append(f"{method} {path}: its body is read before the gate")
    assert missed == []


def _two_mib_body(dependant) -> tuple[str, bytes]:
    """A body the route would read: a form for a File()/Form() route (sent
    as anything else, Starlette takes it for an empty form and reads nothing)."""
    filler = b"z" * (2 * MB)
    if not any(isinstance(p.field_info, params.Form) for p in dependant.body_params):
        return "application/json", filler
    head = b'--edge\r\nContent-Disposition: form-data; name="file"; filename="a.bin"\r\n\r\n'
    return "multipart/form-data; boundary=edge", head + filler + b"\r\n--edge--\r\n"


async def _ask(app, method: str, path: str, dependant, headers: dict, cookies: dict | None) -> tuple[int, int]:
    """``(status, body bytes the app took)``."""
    read = 0

    async def counting(scope, receive, send):
        async def counted():
            nonlocal read
            message = await receive()
            if message.get("type") == "http.request":
                read += len(message.get("body") or b"")
            return message

        await app(scope, counted, send)

    kind, body = _two_mib_body(dependant)
    async with AsyncClient(transport=ASGITransport(app=counting), base_url="http://test", cookies=cookies) as c:
        r = await c.request(method, path, content=body,
                            headers={**BROWSER, "Content-Type": kind, **headers})
    return r.status_code, read


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", ["nobody", "a wrong token", "only the cookie", "before setup"])
async def test_a_refused_caller_s_body_is_never_read(caller, monkeypatch) -> None:
    failed = []
    for app, method, path, asked, _, dependant in RAISED:
        gates = set(sign_in_gates(dependant))
        if _proxies_to_the_core(path, dependant):
            continue
        if caller == "only the cookie" and gates == {admin_auth.require_device_read}:
            continue  # a cookie passes this read gate
        if caller == "before setup" and not gates & _CLOSED_BEFORE_SETUP:
            continue
        install_fake_db(monkeypatch, admin=caller != "before setup", sessions={"admin-token"},
                        device_token="house-token")
        headers = bearer("wrong") if caller == "a wrong token" else {}
        cookies = {COOKIE: "admin-token"} if caller == "only the cookie" else None
        status, read = await _ask(app, method, asked, dependant, headers, cookies)
        if status not in (401, 403, 429, 501) or read:
            failed.append(f"{method} {asked}: {status}, {read} bytes read")
    assert failed == []


def test_every_upload_route_has_a_limit_of_its_own() -> None:
    """A new route that takes a file needs an entry in
    ``transport_guard.UPLOAD_LIMITS`` (or ``ROUTE_UPLOAD_LIMITS`` when its
    path has a name in the middle), or a reason in ``SMALL_ON_PURPOSE``.
    Before raising a limit, see that the route reads its body after its
    sign-in check (the tests above)."""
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
