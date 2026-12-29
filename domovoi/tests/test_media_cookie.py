"""The read-only media cookie (R7F-WEB-1).

The web dashboard used to put the household token itself in every media
URL (``?device_token=``). Its own ``<img>``/``<video>``/``window.open``
reads now ride a cookie the server derives from the token instead
(``domovoi.admin_auth`` "The read-only media cookie"):

* ``require_device_read`` takes it on GET/HEAD and nothing else; no other
  gate looks at it;
* it stops working the moment the household token rotates, on its own
  expiry, and when tampered with — and a bad one is not charged to the
  wrong-token backoff (a forged cookie is no token guess);
* it never contains the token; it is HttpOnly + SameSite=Strict, path /;
* the web process sets it on the answer to a request whose
  ``X-Device-Token`` validated, and re-mints it only when it is missing,
  stale or past half its life;
* ``?device_token=`` still works (the phone apps' media loaders);
* ``withDeviceToken`` (web/static/data.js) leaves a same-origin URL alone
  and keeps the token only for a dashboard pointed at another server.

The gate tests are DB-free (``install_fake_db`` plus a fake for the one
primitive this feature reads); the end-to-end ones are ``requires_db``.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from fastapi import Depends, FastAPI
from httpx import ASGITransport, AsyncClient

from domovoi import admin_auth
from domovoi.tests.auth_testkit import (  # noqa: F401 — _db is a fixture
    HEADER,
    _db,
    claim_admin,
    db_device_token,
    install_fake_db,
    web_client,
)
from domovoi.tests.conftest import requires_db
from domovoi.tests.test_web_device_token_pairing import HARNESS_JS, OK, STATIC

DEVICE = "alex-household-token"
KEY = b"k" * 43
NAME = admin_auth.MEDIA_COOKIE_NAME


# ─── DB-free: the gates ────────────────────────────────────────────────────


class _Material:
    def __init__(self) -> None:
        self.token_hash = admin_auth._sha256(DEVICE)

    def rotate(self, new_token: str) -> None:
        self.token_hash = admin_auth._sha256(new_token)


@pytest.fixture
def material(monkeypatch) -> _Material:
    install_fake_db(monkeypatch, admin=True, sessions={"admin-token"}, device_token=DEVICE)
    m = _Material()

    async def fake_material(_s, *, mint_key: bool = False):
        return KEY, m.token_hash

    monkeypatch.setattr(admin_auth, "_media_cookie_material", fake_material)
    return m


def _app() -> FastAPI:
    app = FastAPI()
    media = [Depends(admin_auth.require_device_media)]

    @app.api_route("/media", methods=["GET", "HEAD", "POST", "PUT", "DELETE", "PATCH"],
                   dependencies=media)
    async def _media() -> dict[str, bool]:
        return {"ok": True}

    @app.api_route("/read", methods=["GET", "HEAD", "POST"],
                   dependencies=[Depends(admin_auth.require_device_read)])
    async def _read() -> dict[str, bool]:
        return {"ok": True}

    @app.api_route("/device", methods=["GET", "POST"],
                   dependencies=[Depends(admin_auth.require_device)])
    async def _device() -> dict[str, bool]:
        return {"ok": True}

    @app.get("/admin-read", dependencies=[Depends(admin_auth.require_admin_read)])
    async def _admin_read() -> dict[str, bool]:
        return {"ok": True}

    @app.get("/security-read", dependencies=[Depends(admin_auth.require_admin_security_read)])
    async def _security_read() -> dict[str, bool]:
        return {"ok": True}

    return app


def _client(cookie: str | None = None, name: str = NAME) -> AsyncClient:
    cookies = {name: cookie} if cookie else None
    return AsyncClient(transport=ASGITransport(app=_app()), base_url="http://test", cookies=cookies)


async def _mint(now: float | None = None) -> str:
    minted = await admin_auth.issue_media_cookie(None, now=now)
    assert minted is not None
    value, max_age = minted
    assert max_age == admin_auth.MEDIA_COOKIE_MAX_AGE_SEC
    return value


@pytest.mark.asyncio
async def test_a_get_with_a_good_media_cookie_and_no_token_reads(material) -> None:
    cookie = await _mint()
    async with _client(cookie) as c:
        assert (await c.get("/media")).status_code == 200
        assert (await c.head("/media")).status_code == 200
    # Port-qualified names count as well (two Domovoi servers on one host).
    async with _client(cookie, name=f"{NAME}_6370") as c:
        assert (await c.get("/media")).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH"])
async def test_a_write_with_only_the_media_cookie_is_refused(material, method) -> None:
    cookie = await _mint()
    async with _client(cookie) as c:
        r = await c.request(method, "/media")
    assert r.status_code == 401, r.text


@pytest.mark.asyncio
async def test_no_other_gate_looks_at_the_media_cookie(material) -> None:
    cookie = await _mint()
    async with _client(cookie) as c:
        assert (await c.get("/device")).status_code == 401
        assert (await c.post("/device")).status_code == 401
        assert (await c.get("/admin-read")).status_code == 401
        assert (await c.get("/security-read")).status_code == 401
        # ...while the header still passes require_device beside it.
        assert (await c.post("/device", headers={HEADER: DEVICE})).status_code == 200


@pytest.mark.asyncio
async def test_the_media_cookie_dies_with_a_rotation(material) -> None:
    cookie = await _mint()
    async with _client(cookie) as c:
        assert (await c.get("/media")).status_code == 200
        material.rotate("sam-new-household-token")
        assert (await c.get("/media")).status_code == 401


@pytest.mark.asyncio
async def test_expired_tampered_and_overlong_cookies_are_refused_uncharged(material) -> None:
    now = time.time()
    good = await _mint()
    expiry, _, mac = good.partition(".")
    flipped = ("A" if mac[0] != "A" else "B") + mac[1:]
    far = int(now) + 10 * admin_auth.MEDIA_COOKIE_MAX_AGE_SEC
    bad = [
        await _mint(now=now - admin_auth.MEDIA_COOKIE_MAX_AGE_SEC - 5),   # expired
        f"{expiry}.{flipped}",                                            # tampered MAC
        f"{int(expiry) + 60}.{mac}",                                      # tampered expiry
        f"{far}.{admin_auth._media_mac(KEY, material.token_hash, far)}",  # outlives a fresh one
        f"{expiry}.{admin_auth._media_mac(b'x' * 43, material.token_hash, int(expiry))}",  # other key
        "garbage", ".", f"{expiry}.", "-5.abc",
    ]
    for value in bad:
        async with _client(value) as c:
            for _ in range(5):
                r = await c.get("/media")
                assert r.status_code == 401, (value, r.status_code)
    # Not one of those was charged: a forged cookie is no token guess, and a
    # stale one is a household browser right after a rotation.
    assert admin_auth.DEVICE_TOKEN_BACKOFF.retry_after("127.0.0.1") == 0
    async with _client(bad[0]) as c:
        assert (await c.get("/media", headers={HEADER: DEVICE})).status_code == 200


@pytest.mark.asyncio
async def test_a_throttled_source_presenting_a_token_stays_429_cookie_alone_reads(material) -> None:
    cookie = await _mint()
    async with _client(cookie) as c:
        statuses = [(await c.get("/media", headers={HEADER: "wrong-guess"})).status_code
                    for _ in range(12)]
        assert 429 in statuses
        # A token presented again: the 429 stands, the cookie beside it
        # does not lift it.
        assert (await c.get("/media", headers={HEADER: "wrong-guess"})).status_code == 429
        # The cookie alone from the same throttled source still reads
        # (accepted: a cookie is no token guess).
        assert admin_auth.DEVICE_TOKEN_BACKOFF.retry_after("127.0.0.1") > 0
        assert (await c.get("/media")).status_code == 200


# Shapes that used to crash the check into a 503: "²" passes str.isdigit()
# and then int() raises; a non-ASCII MAC makes hmac.compare_digest raise.
def _bad_shapes(good: str) -> list[str]:
    expiry, _, mac = good.partition(".")
    return [
        f"{expiry[:-1]}².{mac}",
        f"³{expiry[1:]}.{mac}",
        f"{expiry}.{mac[:-1]}é",
        f"{expiry}.{mac}é",
        f"{expiry}.{mac[:-1]}",          # 42 characters
        f"{expiry}.{mac}A",              # 44 characters
        f"{expiry}.{mac[:-1]}=",         # padding is not our alphabet
        f" {expiry}.{mac[:-1]}+",
    ]


@pytest.mark.asyncio
async def test_bad_characters_are_refused_never_raise(material) -> None:
    good = await _mint()
    for value in _bad_shapes(good):
        assert await admin_auth.media_cookie_expiry(None, value) is None, value
        assert await admin_auth.refresh_media_cookie(None, value) is not None, value
    assert await admin_auth.media_cookie_expiry(None, good) is not None


@pytest.mark.asyncio
async def test_bad_characters_on_the_wire_are_401_and_uncharged(material) -> None:
    good = await _mint()
    app = _app()
    for value in _bad_shapes(good):
        raw = f"{NAME}={value}".encode("utf-8")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            for _ in range(4):
                r = await c.get("/media", headers={"cookie": raw})
                assert r.status_code == 401, (value, r.status_code, r.text)
    assert admin_auth.DEVICE_TOKEN_BACKOFF.retry_after("127.0.0.1") == 0


@pytest.mark.asyncio
async def test_a_good_cookie_behind_a_bad_one_still_reads(material) -> None:
    good = await _mint()
    for bad in [*_bad_shapes(good), "garbage", f"{good.partition('.')[0]}.{'A' * 43}"]:
        raw = f"{NAME}={bad}; {NAME}_6370={good}".encode("utf-8")
        async with AsyncClient(transport=ASGITransport(app=_app()), base_url="http://test") as c:
            r = await c.get("/media", headers={"cookie": raw})
        assert r.status_code == 200, (bad, r.status_code)


@pytest.mark.asyncio
async def test_key_and_token_hash_are_read_once_per_request(monkeypatch, material) -> None:
    good = await _mint()
    calls: list[int] = []
    real = admin_auth._media_cookie_material

    async def counting(s, *, mint_key: bool = False):
        calls.append(1)
        return await real(s, mint_key=mint_key)

    monkeypatch.setattr(admin_auth, "_media_cookie_material", counting)
    expiry = good.partition(".")[0]
    wrong = [f"{expiry}.{c * 43}" for c in "ABC"]
    raw = "; ".join(
        [f"{NAME}_{6370 + i}={w}" for i, w in enumerate(wrong)] + [f"{NAME}_7000={good}"]
    )
    async with AsyncClient(transport=ASGITransport(app=_app()), base_url="http://test") as c:
        r = await c.get("/media", headers={"cookie": raw})
    assert r.status_code == 200
    assert len(calls) == 1
    # Nothing well-shaped and alive: the database is not asked at all.
    calls.clear()
    async with AsyncClient(transport=ASGITransport(app=_app()), base_url="http://test") as c:
        r = await c.get("/media", headers={"cookie": f"{NAME}=garbage"})
    assert r.status_code == 401
    assert calls == []


@pytest.mark.asyncio
async def test_the_media_cookie_never_carries_the_token(material) -> None:
    cookie = await _mint()
    assert DEVICE not in cookie
    assert admin_auth._sha256(DEVICE) not in cookie
    assert admin_auth.normalize_device_token(DEVICE) not in cookie


@pytest.mark.asyncio
async def test_the_query_token_still_reads(material) -> None:
    async with _client() as c:
        assert (await c.get("/media", params={"device_token": DEVICE})).status_code == 200
        assert (await c.get("/media", params={"device_token": "nope"})).status_code == 401
        # (What keeps the query off writes is that write routes wear
        # require_device, which never reads it: pinned above.)
        assert (await c.post("/device", params={"device_token": DEVICE})).status_code == 401


@pytest.mark.asyncio
async def test_the_middleware_mints_from_the_gates_own_database(monkeypatch, material) -> None:
    """The cookie is minted through admin_auth.session_scope, the same seam
    the gate validated the token through (CI 2026-12-07: the middleware
    used its own import of the real session while a test faked the gate's,
    so with a token row left in the lane it minted a cookie the faked gate
    could not read back, and a later "no credential" request carrying it
    became a 503)."""
    from contextlib import asynccontextmanager

    from web.backend.middleware import MediaCookieMiddleware

    used: list[str] = []
    faked = admin_auth.session_scope

    @asynccontextmanager
    async def recording_scope():
        used.append("gate-scope")
        async with faked() as s:
            yield s

    monkeypatch.setattr(admin_auth, "session_scope", recording_scope)
    app = MediaCookieMiddleware(_app())
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get("/media", headers={HEADER: DEVICE, "Host": "192.168.1.20:6370"})
        assert r.status_code == 200
        [header] = [h for h in r.headers.get_list("set-cookie") if h.startswith(NAME)]
        assert "gate-scope" in used
        # ...and the gate reads back what was minted.
        name, value = header.split(";", 1)[0].split("=", 1)
        c.cookies.clear()
        c.cookies.set(name, value)
        assert (await c.get("/media")).status_code == 200
        c.cookies.clear()
        assert (await c.get("/media")).status_code == 401


@pytest.mark.asyncio
async def test_the_read_gate_no_longer_takes_the_media_cookie(material) -> None:
    """R7F-WEB-2: only require_device_media reads the cookie. The household
    read gate answers a cookie-only GET with 401, and still takes the
    header and the query token."""
    cookie = await _mint()
    async with _client(cookie) as c:
        assert (await c.get("/read")).status_code == 401
        assert (await c.head("/read")).status_code == 401
        assert (await c.get("/media")).status_code == 200
        assert (await c.get("/read", headers={HEADER: DEVICE})).status_code == 200
        assert (await c.get("/read", params={"device_token": DEVICE})).status_code == 200


@pytest.mark.asyncio
async def test_the_requests_own_port_cookie_is_tried_first(material) -> None:
    """Eight junk domovoi_media_* cookies ahead of it cannot push the one
    named for this request's own port past the cap."""
    good = await _mint()
    expiry = good.partition(".")[0]
    junk = [f"{NAME}_{6000 + i}={expiry}.{chr(65 + i) * 43}" for i in range(10)]
    raw = "; ".join([*junk, f"{NAME}_6370={good}"])
    async with AsyncClient(transport=ASGITransport(app=_app()), base_url="http://test") as c:
        r = await c.get("/media", headers={"cookie": raw, "Host": "192.168.1.20:6370"})
        assert r.status_code == 200
        # Same jar, another port's request: its own name is absent and the
        # good cookie sits past the cap of junk.
        r = await c.get("/media", headers={"cookie": raw, "Host": "192.168.1.20:6390"})
        assert r.status_code == 401


def test_the_cookie_name_is_port_qualified() -> None:
    assert admin_auth.media_cookie_name("192.168.1.20:6370") == f"{NAME}_6370"
    assert admin_auth.media_cookie_name("[fd00::1]:6390") == f"{NAME}_6390"
    assert admin_auth.media_cookie_name("domovoi.lan") == NAME
    assert admin_auth.media_cookie_name("fd00::1") == NAME
    assert admin_auth.media_cookie_name("host:junk") == NAME
    assert admin_auth.media_cookie_name(None) == NAME


# ─── DB-backed: the real web app sets it ──────────────────────────────────


def _media_set_cookies(response) -> list[str]:
    return [h for h in response.headers.get_list("set-cookie") if h.startswith(NAME)]


def _cookie_value(header: str) -> tuple[str, str]:
    pair = header.split(";", 1)[0]
    name, _, value = pair.partition("=")
    return name.strip(), value.strip()


# A device-tier read on the web process that answers on its own (no core
# hop): the file libraries list.
READ_ROUTE = "/api/files/libraries"
# A media-gate route that answers past the gate without any library set up:
# a document that does not exist is a 404, the gate's refusal a 401.
MEDIA_ROUTE = "/api/documents/raw/no-such-file-r7f.txt"
HOST = {"Host": "192.168.1.20:6370"}


@requires_db
@pytest.mark.asyncio
async def test_web_sets_the_media_cookie_on_a_validated_token(_db) -> None:
    async with web_client() as c:
        await claim_admin(c)
        token = await db_device_token()
        assert token
        c.cookies.clear()  # the sign-in's admin cookie would pass on its own

        r = await c.get(READ_ROUTE, headers={**HOST, HEADER: token})
        assert r.status_code == 200, r.text
        [header] = _media_set_cookies(r)
        name, value = _cookie_value(header)
        assert name == f"{NAME}_6370"
        lowered = header.lower()
        assert "httponly" in lowered
        assert "samesite=strict" in lowered
        assert "path=/" in lowered
        assert f"max-age={admin_auth.MEDIA_COOKIE_MAX_AGE_SEC}" in lowered
        assert "secure" not in lowered.replace("samesite", "")
        # Not the token, in any spelling.
        assert token not in value
        assert admin_auth.normalize_device_token(token) not in value
        assert admin_auth._sha256(token) not in value

        # The cookie alone passes the media gate (GET), no token anywhere,
        # and not the household read gate.
        c.cookies.clear()
        c.cookies.set(name, value)
        r = await c.get(MEDIA_ROUTE, headers=HOST)
        assert r.status_code == 404, r.text
        assert (await c.get(READ_ROUTE, headers=HOST)).status_code == 401
        # A fresh cookie is not re-minted on the next validated call.
        r = await c.get(READ_ROUTE, headers={**HOST, HEADER: token})
        assert r.status_code == 200
        assert _media_set_cookies(r) == []

        # No cookie on an answer whose token did not validate.
        c.cookies.clear()
        r = await c.get(READ_ROUTE, headers={**HOST, HEADER: "not-the-token"})
        assert r.status_code == 401
        assert _media_set_cookies(r) == []


@requires_db
@pytest.mark.asyncio
async def test_a_rotation_ends_the_cookie_and_the_next_call_replaces_it(_db) -> None:
    async with web_client() as c:
        admin = await claim_admin(c)
        token = await db_device_token()
        c.cookies.clear()
        r = await c.get(READ_ROUTE, headers={**HOST, HEADER: token})
        name, value = _cookie_value(_media_set_cookies(r)[0])

        async with admin_auth.session_scope() as s:
            new_token = await admin_auth.rotate_device_token(s)
        assert new_token != token

        c.cookies.clear()
        c.cookies.set(name, value)
        assert (await c.get(MEDIA_ROUTE, headers=HOST)).status_code == 401
        # The stale cookie was not charged: the new token reads at once, and
        # its answer carries a replacement cookie.
        r = await c.get(READ_ROUTE, headers={**HOST, HEADER: new_token})
        assert r.status_code == 200, r.text
        [header] = _media_set_cookies(r)
        _, fresh = _cookie_value(header)
        assert fresh != value
        c.cookies.clear()
        c.cookies.set(name, fresh)
        assert (await c.get(MEDIA_ROUTE, headers=HOST)).status_code == 404
        # An admin Bearer is not what mints it (only a validated token is).
        c.cookies.clear()
        r = await c.get(READ_ROUTE, headers={**HOST, "Authorization": f"Bearer {admin}"})
        assert r.status_code == 200
        assert _media_set_cookies(r) == []


@requires_db
@pytest.mark.asyncio
async def test_one_key_is_shared_and_kept(_db) -> None:
    async with admin_auth.session_scope() as s:
        await admin_auth.ensure_device_token_row(s)
        first = await admin_auth._media_cookie_material(s, mint_key=True)
        again = await admin_auth._media_cookie_material(s, mint_key=True)
    assert first is not None and first == again
    assert len(first[0]) >= 32


@requires_db
@pytest.mark.asyncio
async def test_a_bad_cookie_under_the_right_name_is_replaced(_db) -> None:
    async with web_client() as c:
        await claim_admin(c)
        token = await db_device_token()
        c.cookies.clear()
        for bad in ("garbage", "17².x", "1.éé"):
            raw = f"{NAME}_6370={bad}".encode("utf-8")
            r = await c.get(READ_ROUTE, headers={**HOST, HEADER: token, "cookie": raw})
            assert r.status_code == 200, (bad, r.text)
            [header] = _media_set_cookies(r)
            name, value = _cookie_value(header)
            assert name == f"{NAME}_6370"
            assert value != bad


@requires_db
@pytest.mark.asyncio
async def test_the_renew_endpoint_mints_on_a_token_only(_db) -> None:
    async with web_client() as c:
        await claim_admin(c)
        token = await db_device_token()
        c.cookies.clear()
        r = await c.get("/api/auth/media-cookie", headers={**HOST, HEADER: token})
        assert r.status_code == 204, r.text
        assert r.headers["cache-control"] == "no-store"
        [header] = _media_set_cookies(r)
        name, value = _cookie_value(header)
        # The cookie alone is not enough for the renew call (device tier,
        # not the read half): it cannot keep itself alive.
        c.cookies.set(name, value)
        r = await c.get("/api/auth/media-cookie", headers=HOST)
        assert r.status_code == 401
        assert _media_set_cookies(r) == []


# ─── Gated media is never cached by a shared cache ───────────────────────

_REPO = Path(__file__).resolve().parents[2]
PRIVATE_CACHE_FILES = (
    "web/backend/api/audio_serve.py",
    "web/backend/api/images.py",
    "web/backend/api/music.py",
    "web/backend/api/fonts.py",
)


def test_gated_media_answers_are_cache_control_private() -> None:
    for rel in PRIVATE_CACHE_FILES:
        src = (_REPO / rel).read_text(encoding="utf-8")
        assert not re.search(r"""["']public\b""", src), f"{rel}: a Cache-Control: public is back"
    from web.backend.api import audio_serve, fonts, music

    assert music._COVER_CACHE_CONTROL.startswith("private,")
    assert music._COVER_MISS_CACHE_CONTROL.startswith("private,")
    assert fonts.FILE_CACHE_CONTROL.startswith("private,")
    assert '"Cache-Control": "private, max-age=86400"' in (
        _REPO / "web/backend/api/images.py").read_text(encoding="utf-8")
    assert '"Cache-Control": "private, max-age=86400"' in (
        _REPO / "web/backend/api/audio_serve.py").read_text(encoding="utf-8")
    assert audio_serve  # imported: the module still loads


# ─── Writes on the read gate: a closed list ───────────────────────────────

# Every non-GET route whose dependency tree holds require_device_read, and
# whether it ALSO wears a gate that never reads the media cookie or the
# query token (require_device / an admin gate). The ones with only the read
# gate are the two writes a read-tier caller may make; a new one must be
# looked at (and added here) on purpose.
_STRONG = {
    "require_device", "require_device_after_setup", "require_admin_mutation",
    "require_admin_security", "require_admin_read", "require_admin_security_read",
}
EXPECTED_READ_GATE_WRITES = {
    ("web", "POST", "/api/documents/convert/docx"): False,
    ("web", "POST", "/api/files/download-ticket"): False,
}


def _gate_names(dependant) -> set[str]:
    """Qualified names (``module.function``) of every dependency in the
    tree: by name, not identity, so a re-imported module cannot make the
    walk silently match nothing."""
    out: set[str] = set()
    for d in dependant.dependencies:
        call = d.call
        out.add(f"{getattr(call, '__module__', '')}.{getattr(call, '__qualname__', '')}")
        out |= _gate_names(d)
    return out


_READ_GATE = f"{admin_auth.__name__}.require_device_read"
_STRONG_QUALIFIED = {f"{admin_auth.__name__}.{n}" for n in _STRONG}


def test_the_non_get_routes_on_the_read_gate_are_a_closed_list() -> None:
    from domovoi.main import app as core_app
    from domovoi.tests.route_walk import iter_route_contexts
    from web.backend.main import app as web_app

    found = {}
    walked = 0
    for service, app in (("web", web_app), ("core", core_app)):
        # iter_route_contexts, not isinstance(APIRoute): from FastAPI 0.139
        # an included router is one entry and the isinstance walk sees
        # nothing (domovoi/tests/route_walk.py; CI runs the newer one).
        for route in iter_route_contexts(app.routes):
            dependant = getattr(route, "dependant", None)
            if dependant is None:
                continue
            walked += 1
            names = _gate_names(dependant)
            if _READ_GATE not in names:
                continue
            strong = bool(names & _STRONG_QUALIFIED)
            for method in sorted(set(getattr(route, "methods", None) or ()) - {"GET", "HEAD"}):
                found[(service, method, route.path)] = strong
    assert walked > 200, f"the walk saw only {walked} routes"
    assert found == EXPECTED_READ_GATE_WRITES
    only_read = sorted(k for k, strong in found.items() if not strong)
    assert only_read == [("web", "POST", "/api/documents/convert/docx"),
                         ("web", "POST", "/api/files/download-ticket")]


# ─── The media gate: a pinned set of by-URL routes (R7F-WEB-2) ────────────

# Every route a dashboard page loads BY URL (an <img>/<video>/<audio>,
# window.open or a download link) and only those: the routes behind the
# withDeviceToken call sites in web/static, the useMediaThumb paths and the
# room display's thumbnails. Adding one is a deliberate act: put it here.
# (Plugin @device_endpoint GETs take the same gate through
# domovoi.webkit.enforce_route_tier; they are not in the app's route table.)
EXPECTED_MEDIA_ROUTES = {
    ("web", "GET", "/api/audiobooks/{book_id}/download"),
    ("web", "GET", "/api/chat/documents/{token}/file"),
    ("web", "GET", "/api/chat/drafts/{draft_id}/export"),
    ("web", "GET", "/api/chat/uploads/{token}"),
    ("web", "GET", "/api/documents/export/doc/{rel_path:path}"),
    ("web", "GET", "/api/documents/export/sheet/{rel_path:path}"),
    ("web", "GET", "/api/documents/raw/{rel_path:path}"),
    ("web", "GET", "/api/faces/face/{face_id}/thumb"),
    ("web", "GET", "/api/files/download"),
    ("web", "GET", "/api/recipes/{recipe_id}/image"),
    ("web", "GET", "/api/images/raw"),
    ("web", "GET", "/api/images/thumb"),
    ("web", "GET", "/api/videos/poster"),
    ("web", "GET", "/api/videos/stream"),
    ("web", "GET", "/api/wake-words/preview/{job}/{name}/audio"),
    ("web", "GET", "/api/wake-words/{wake_word_id}/test/samples/{name}/audio"),
    ("web", "GET", "/api/wake-words/{wake_word_id}/clips/{name}/audio"),
}
_MEDIA_GATE = f"{admin_auth.__name__}.require_device_media"
# /api/files/download takes a one-use ticket OR the gate, so the gate is
# called inside this dependency rather than declared (pinned below).
_DOWNLOAD_GRANT = "web.backend.api.files._download_grant"


def _media_gate_routes() -> set[tuple[str, str, str]]:
    from domovoi.main import app as core_app
    from domovoi.tests.route_walk import iter_route_contexts
    from web.backend.main import app as web_app

    found = set()
    for service, app in (("web", web_app), ("core", core_app)):
        for route in iter_route_contexts(app.routes):
            dependant = getattr(route, "dependant", None)
            if dependant is None:
                continue
            names = _gate_names(dependant)
            if _MEDIA_GATE in names or _DOWNLOAD_GRANT in names:
                for method in sorted(getattr(route, "methods", None) or ()):
                    found.add((service, method, route.path))
    return found


def test_the_media_gate_routes_are_a_pinned_set() -> None:
    import inspect

    from web.backend.api import files

    assert _media_gate_routes() == EXPECTED_MEDIA_ROUTES
    src = inspect.getsource(files._download_grant)
    assert "await require_device_media(request)" in src
    assert "require_device_read" not in src


def _concrete(path: str) -> str:
    path = path.replace("{rel_path:path}", "no-such-file-r7f.txt")
    return re.sub(r"\{[^}]+\}", "1", path)


# JSON reads the dashboard fetches with its headers: the media cookie alone
# is not enough for any of them.
JSON_READS = (
    "/api/chat/threads",
    "/api/lists",
    "/api/people",
    "/api/calendar/events",
    "/api/documents",
    "/api/files/libraries",
    "/api/videos/list",
    "/api/rooms",
)


@requires_db
@pytest.mark.asyncio
async def test_the_cookie_opens_the_media_routes_and_no_json_read(_db) -> None:
    async with web_client() as c:
        await claim_admin(c)
        token = await db_device_token()
        c.cookies.clear()
        r = await c.get(READ_ROUTE, headers={**HOST, HEADER: token})
        name, value = _cookie_value(_media_set_cookies(r)[0])

        for path in JSON_READS:
            c.cookies.clear()
            assert (await c.get(path, headers=HOST)).status_code == 401, path
            c.cookies.set(name, value)
            r = await c.get(path, headers=HOST)
            assert r.status_code == 401, (path, r.status_code)

        for _, method, path in sorted(EXPECTED_MEDIA_ROUTES):
            url = _concrete(path)
            c.cookies.clear()
            bare = await c.request(method, url, headers=HOST)
            assert bare.status_code == 401, (url, bare.status_code)
            c.cookies.set(name, value)
            r = await c.request(method, url, headers=HOST)
            # Past the gate: whatever the route says about a thing that does
            # not exist (404, a 400/422 for missing parameters), never the
            # gate's 401, never a 403/503.
            assert r.status_code not in (401, 403, 429, 503), (url, r.status_code, r.text[:200])


# ─── The dashboard: withDeviceToken ───────────────────────────────────────

_LOCATION = "location: { host: 'domovoi.lan:6369', hostname: 'domovoi.lan', protocol: 'http:', "
assert _LOCATION in HARNESS_JS, "the shared harness's window.location changed shape"
# A real browser's location has href and origin; the shared stub predates
# withDeviceToken needing them.
MEDIA_HARNESS = HARNESS_JS.replace(
    _LOCATION,
    _LOCATION + "href: 'http://domovoi.lan:6369/', origin: 'http://domovoi.lan:6369', ",
)

OTHER = "http://192.168.1.30:6370"
SCENARIOS = {
    "same_origin": {
        "storage": {"domovoi-device-token": "alex-household-token"},
        "responses": [OK],
        "script": r"""
          return {
            rel: h.w.withDeviceToken('/api/images/thumb?library_id=core%3Apictures&path=a.jpg'),
            abs: h.w.withDeviceToken('http://domovoi.lan:6369/api/videos/poster?path=v.mp4'),
            bare: h.w.withDeviceToken('/api/chat/uploads/abc'),
          };
        """,
    },
    "other_server": {
        "storage": {"domovoi-server": OTHER,
                    f"domovoi-device-token@{OTHER}": "sam-other-token",
                    "domovoi-device-token": "alex-household-token"},
        "responses": [OK],
        "script": rf"""
          return {{
            other: h.w.withDeviceToken('{OTHER}/api/images/thumb?path=a.jpg'),
            otherBare: h.w.withDeviceToken('{OTHER}/api/chat/uploads/abc'),
          }};
        """,
    },
    "recover_renews_once": {
        "storage": {"domovoi-device-token": "alex-household-token"},
        "responses": [{"status": 204, "body": ""}],
        "script": r"""
          const atLoad = h.calls.length;
          const [a, b] = await Promise.all([h.w.MediaCookie.recover(), h.w.MediaCookie.recover()]);
          const c = await h.w.MediaCookie.recover();      // inside the 30 s gap
          return { atLoad, a, b, c, calls: h.calls.map((x) => ({ url: x.url, method: x.method,
                   token: x.headers['X-Device-Token'] || null })) };
        """,
    },
    "recover_without_a_token_asks_nothing": {
        "storage": {},
        "responses": [OK],
        "script": r"""
          const ok = await h.w.MediaCookie.recover();
          return { ok, calls: h.calls.length };
        """,
    },
    "recover_for_another_server_asks_nothing": {
        "storage": {"domovoi-server": OTHER, f"domovoi-device-token@{OTHER}": "sam-other-token"},
        "responses": [OK],
        "script": r"""
          const ok = await h.w.MediaCookie.recover();
          return { ok, calls: h.calls.length };
        """,
    },
    "a_refused_token_is_not_sent_again": {
        "storage": {"domovoi-device-token": "alex-household-token"},
        "responses": [{"status": 401, "body": {"detail": "X-Device-Token or admin session required"}},
                      {"status": 204, "body": ""}],
        "script": r"""
          const first = await h.w.MediaCookie.touch();
          const again = await h.w.MediaCookie.touch();       // same refused token: not sent
          const afterRefusal = h.calls.length;
          h.Auth.pair('sam-new-household-token');
          const fresh = await h.w.MediaCookie.touch();       // a new token goes out
          return { first, again, afterRefusal, fresh,
                   tokens: h.calls.map((x) => x.headers['X-Device-Token'] || null) };
        """,
    },
    "a_refused_renewal_says_so": {
        "storage": {"domovoi-device-token": "alex-household-token"},
        "responses": [{"status": 401, "body": {"detail": "X-Device-Token or admin session required"}}],
        "script": r"""
          const ok = await h.w.MediaCookie.recover();
          const again = await h.w.MediaCookie.recover();
          return { ok, again, calls: h.calls.length };
        """,
    },
}


@pytest.fixture(scope="module")
def js_outcomes(tmp_path_factory) -> dict:
    node = shutil.which("node")
    assert node, "node is required to exercise web/static/auth.js + data.js"
    harness = tmp_path_factory.mktemp("media_cookie") / "harness.js"
    harness.write_text(MEDIA_HARNESS, encoding="utf-8")
    proc = subprocess.run(
        [node, str(harness), str(STATIC), json.dumps(SCENARIOS)],
        capture_output=True, text=True, encoding="utf-8", timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    for name, o in out.items():
        assert "__harness_error" not in o, f"{name}: {o.get('__harness_error')}"
    return out


def test_with_device_token_leaves_same_origin_urls_alone(js_outcomes) -> None:
    o = js_outcomes["same_origin"]
    assert o == {
        "rel": "/api/images/thumb?library_id=core%3Apictures&path=a.jpg",
        "abs": "http://domovoi.lan:6369/api/videos/poster?path=v.mp4",
        "bare": "/api/chat/uploads/abc",
    }
    assert all("device_token" not in v and "alex-household-token" not in v for v in o.values())


def test_with_device_token_keeps_the_query_for_another_server(js_outcomes) -> None:
    # A cross-site <img> carries no SameSite=Strict cookie, so a dashboard
    # pointed at another Domovoi still sends THAT server's token.
    o = js_outcomes["other_server"]
    assert o["other"] == f"{OTHER}/api/images/thumb?path=a.jpg&device_token=sam-other-token"
    assert o["otherBare"] == f"{OTHER}/api/chat/uploads/abc?device_token=sam-other-token"


def test_a_failed_picture_renews_the_cookie_once_with_the_token(js_outcomes) -> None:
    o = js_outcomes["recover_renews_once"]
    assert o["atLoad"] == 0                  # no call at load: the page's own calls renew
    assert o["a"] is True and o["b"] is True and o["c"] is True
    assert o["calls"] == [{"url": "/api/auth/media-cookie", "method": "GET",
                           "token": "alex-household-token"}]


def test_no_renewal_without_a_token_or_for_another_server(js_outcomes) -> None:
    assert js_outcomes["recover_without_a_token_asks_nothing"] == {"ok": False, "calls": 0}
    assert js_outcomes["recover_for_another_server_asks_nothing"] == {"ok": False, "calls": 0}
    assert js_outcomes["a_refused_renewal_says_so"] == {"ok": False, "again": False, "calls": 1}


def test_a_refused_token_is_not_presented_again_until_it_changes(js_outcomes) -> None:
    o = js_outcomes["a_refused_token_is_not_sent_again"]
    assert o["first"] is False and o["again"] is False
    assert o["afterRefusal"] == 1
    assert o["fresh"] is True
    assert o["tokens"] == ["alex-household-token", "sam-new-household-token"]


def test_the_early_timer_check_is_half_the_interval_on_a_monotonic_clock() -> None:
    src = (Path(STATIC) / "data.js").read_text(encoding="utf-8")
    assert "if (mono() < due - MEDIA_COOKIE_RENEW_MS / 2) return;" in src
    assert "performance.now()" in src
    assert "due - 1000" not in src


def test_use_media_thumb_retries_once_after_a_renewal() -> None:
    src = (Path(STATIC) / "data.js").read_text(encoding="utf-8")
    start = src.index("const useMediaThumb = (url) => {")
    body = src[start:src.index("\n};\n", start)]
    assert "MediaCookie.recover().then((renewed) =>" in body
    assert "if (recovered.current) { setWaiting(true); return; }" in body


def test_the_dashboard_source_says_so() -> None:
    src = (Path(STATIC) / "data.js").read_text(encoding="utf-8")
    assert "if (!_isCrossOriginUrl(url)) return url;" in src


# ─── The renewal clock never spins under a fake or immediate setTimeout ───
#
# CI 2026-12-07: test_web_paged_lists' SETUP makes setTimeout run its
# callback on the next microtask; the first renewal clock re-armed itself
# from inside its own callback, so data.js span forever and every
# jsx_interact_harness.js page test timed out. The clock now starts only
# on a real page with a token, and a timer that fires early is not re-armed.

_SANDBOX = "  const sandbox = { window, console, fetch, localStorage: storage, WebSocket, setTimeout, clearTimeout,\n"
assert _SANDBOX in HARNESS_JS, "the shared harness's sandbox line changed shape"
FAKE_TIMER_HARNESS = MEDIA_HARNESS.replace(
    _SANDBOX,
    "  let __timers = 0;\n"
    "  const __st = (fn) => { __timers += 1; Promise.resolve().then(() => { try { fn(); } catch (_) {} }); return 0; };\n"
    "  globalThis.__timerCount = () => __timers;\n"
    "  const document = { visibilityState: 'visible', addEventListener() {}, removeEventListener() {} };\n"
    + _SANDBOX.replace("setTimeout, clearTimeout,", "setTimeout: __st, clearTimeout, document,"),
)

TIMER_SCENARIOS = {
    "real_page_with_token": {
        "storage": {"domovoi-device-token": "alex-household-token"},
        "responses": [{"status": 204, "body": ""}],
        "script": r"""
          await h.settle(); await h.settle();
          const atLoad = globalThis.__timerCount();
          await h.w.MediaCookie.recover();
          await h.settle(); await h.settle();
          return { atLoad, after: globalThis.__timerCount(), calls: h.calls.length };
        """,
    },
    "real_page_without_token": {
        "storage": {},
        "responses": [OK],
        "script": r"""
          await h.settle(); await h.settle();
          return { timers: globalThis.__timerCount(), calls: h.calls.length };
        """,
    },
}


def test_the_renewal_clock_cannot_spin_under_an_immediate_set_timeout(tmp_path) -> None:
    node = shutil.which("node")
    assert node
    harness = tmp_path / "harness.js"
    harness.write_text(FAKE_TIMER_HARNESS, encoding="utf-8")
    proc = subprocess.run(
        [node, str(harness), str(STATIC), json.dumps(TIMER_SCENARIOS)],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    for name, o in out.items():
        assert "__harness_error" not in o, f"{name}: {o.get('__harness_error')}"
    with_token = out["real_page_with_token"]
    # Armed once at load (a token, a real page); fired early, not re-armed.
    assert with_token["atLoad"] <= 2, with_token
    assert with_token["after"] - with_token["atLoad"] <= 2, with_token
    assert with_token["calls"] == 1
    assert out["real_page_without_token"] == {"timers": 0, "calls": 0}
