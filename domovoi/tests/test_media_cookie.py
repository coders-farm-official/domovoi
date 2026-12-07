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
    read = [Depends(admin_auth.require_device_read)]

    @app.api_route("/read", methods=["GET", "HEAD", "POST", "PUT", "DELETE", "PATCH"],
                   dependencies=read)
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
        assert (await c.get("/read")).status_code == 200
        assert (await c.head("/read")).status_code == 200
    # Port-qualified names count as well (two Domovoi servers on one host).
    async with _client(cookie, name=f"{NAME}_6370") as c:
        assert (await c.get("/read")).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH"])
async def test_a_write_with_only_the_media_cookie_is_refused(material, method) -> None:
    cookie = await _mint()
    async with _client(cookie) as c:
        r = await c.request(method, "/read")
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
        assert (await c.get("/read")).status_code == 200
        material.rotate("sam-new-household-token")
        assert (await c.get("/read")).status_code == 401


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
                r = await c.get("/read")
                assert r.status_code == 401, (value, r.status_code)
    # Not one of those was charged: a forged cookie is no token guess, and a
    # stale one is a household browser right after a rotation.
    assert admin_auth.DEVICE_TOKEN_BACKOFF.retry_after("127.0.0.1") == 0
    async with _client(bad[0]) as c:
        assert (await c.get("/read", headers={HEADER: DEVICE})).status_code == 200


@pytest.mark.asyncio
async def test_a_throttled_source_is_not_let_through_on_the_cookie(material) -> None:
    cookie = await _mint()
    async with _client(cookie) as c:
        statuses = [(await c.get("/read", headers={HEADER: "wrong-guess"})).status_code
                    for _ in range(12)]
        assert 429 in statuses
        assert (await c.get("/read", headers={HEADER: "wrong-guess"})).status_code == 429


@pytest.mark.asyncio
async def test_the_media_cookie_never_carries_the_token(material) -> None:
    cookie = await _mint()
    assert DEVICE not in cookie
    assert admin_auth._sha256(DEVICE) not in cookie
    assert admin_auth.normalize_device_token(DEVICE) not in cookie


@pytest.mark.asyncio
async def test_the_query_token_still_reads(material) -> None:
    async with _client() as c:
        assert (await c.get("/read", params={"device_token": DEVICE})).status_code == 200
        assert (await c.get("/read", params={"device_token": "nope"})).status_code == 401
        # (What keeps the query off writes is that write routes wear
        # require_device, which never reads it: pinned above.)
        assert (await c.post("/device", params={"device_token": DEVICE})).status_code == 401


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

        # The cookie alone reads media (GET), no token anywhere.
        c.cookies.clear()
        c.cookies.set(name, value)
        r = await c.get(READ_ROUTE, headers=HOST)
        assert r.status_code == 200, r.text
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
        assert (await c.get(READ_ROUTE, headers=HOST)).status_code == 401
        # The stale cookie was not charged: the new token reads at once, and
        # its answer carries a replacement cookie.
        r = await c.get(READ_ROUTE, headers={**HOST, HEADER: new_token})
        assert r.status_code == 200, r.text
        [header] = _media_set_cookies(r)
        _, fresh = _cookie_value(header)
        assert fresh != value
        c.cookies.clear()
        c.cookies.set(name, fresh)
        assert (await c.get(READ_ROUTE, headers=HOST)).status_code == 200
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


def test_the_dashboard_source_says_so() -> None:
    src = (Path(STATIC) / "data.js").read_text(encoding="utf-8")
    assert "if (!_isCrossOriginUrl(url)) return url;" in src
