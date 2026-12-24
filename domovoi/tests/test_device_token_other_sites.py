"""CORE-27: a web page must not use up a device's wrong-token allowance.

A page on any site can make a household member's browser send this server
a wrong ``?device_token=`` or socket token from that member's own address.
What it sends must not throttle the address: a browser that says the page
is elsewhere is refused without the token being looked at or charged, and
the query's ledger is apart from the header's (over plain http an
``<img>`` says nothing about where it came from). No database."""

from __future__ import annotations

import pytest
from fastapi import Depends, FastAPI
from httpx import ASGITransport, AsyncClient

from domovoi import admin_auth
from domovoi.tests.auth_testkit import install_fake_db

HEADER = admin_auth.DEVICE_TOKEN_HEADER
TOKEN = "household-token"
FREE = admin_auth.DEVICE_TOKEN_FREE_ATTEMPTS
#: What a browser says for a page that is not on the home network.
ELSEWHERE = [
    {"sec-fetch-site": "cross-site", "origin": "https://evil.example.com"},
    {"origin": "https://evil.example.com"},
    {"origin": "null"},
    {"origin": "http://["},
]


@pytest.fixture(autouse=True)
def _house(monkeypatch):
    install_fake_db(monkeypatch, admin=True, sessions={"admin"}, device_token=TOKEN)


def _client() -> AsyncClient:
    app = FastAPI()

    @app.get("/read", dependencies=[Depends(admin_auth.require_device_read)])
    async def _read() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/write", dependencies=[Depends(admin_auth.require_device)])
    async def _write() -> dict[str, bool]:
        return {"ok": True}

    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


@pytest.mark.asyncio
@pytest.mark.parametrize("says", ELSEWHERE)
async def test_another_sites_page_is_refused_and_not_charged(says) -> None:
    async with _client() as c:
        for i in range(FREE + 5):
            r = await c.get("/read", params={"device_token": f"junk-{i}"}, headers=says)
            assert r.status_code == 401, r.text
            r = await c.post("/write", headers={**says, HEADER: f"junk-{i}"})
            assert r.status_code == 401, r.text
        # Not looked at either: the right token is no better from there.
        assert (await c.get("/read", params={"device_token": TOKEN}, headers=says)).status_code == 401
        assert (await c.get("/read", params={"device_token": TOKEN})).status_code == 200
        assert (await c.post("/write", headers={HEADER: TOKEN})).status_code == 200


@pytest.mark.asyncio
async def test_wrong_query_tokens_do_not_lock_out_the_header() -> None:
    """The plain-http case: an ``<img>`` from another site carries no
    ``Origin``, no ``Referer`` and no ``Sec-Fetch-Site``."""
    async with _client() as c:
        statuses = [(await c.get("/read", params={"device_token": f"junk-{i}"})).status_code
                    for i in range(FREE + 4)]
        assert statuses[0] == 401 and statuses[-1] == 429
        # The query is still throttled, with its own Retry-After...
        r = await c.get("/read", params={"device_token": TOKEN})
        assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1
        # ...and the device's header, from the same address, is not.
        assert (await c.get("/read", headers={HEADER: TOKEN})).status_code == 200
        assert (await c.post("/write", headers={HEADER: TOKEN})).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("says", [
    {},
    {"origin": "http://192.168.1.20:6369"},
    {"origin": "http://domovoi.local:6369", "sec-fetch-site": "cross-site"},
    {"sec-fetch-site": "same-origin"},
])
async def test_the_households_own_callers_still_pass_and_still_pay(says) -> None:
    async with _client() as c:
        assert (await c.get("/read", params={"device_token": TOKEN}, headers=says)).status_code == 200
        for i in range(FREE + 2):
            await c.post("/write", headers={**says, HEADER: f"junk-{i}"})
        assert (await c.post("/write", headers={**says, HEADER: TOKEN})).status_code == 429


@pytest.mark.asyncio
async def test_a_cross_site_picture_load_has_its_own_ledger() -> None:
    """https and localhost: ``<img>`` sends ``Sec-Fetch-Site`` and no
    ``Origin``, from another site's page and from the server switcher
    alike. The switcher's good token passes; junk locks out nothing else."""
    cross = {"sec-fetch-site": "cross-site"}
    async with _client() as c:
        assert (await c.get("/read", params={"device_token": TOKEN}, headers=cross)).status_code == 200
        for i in range(FREE + 4):
            await c.get("/read", params={"device_token": f"junk-{i}"}, headers=cross)
        assert (await c.get("/read", params={"device_token": TOKEN}, headers=cross)).status_code == 429
        assert (await c.get("/read", params={"device_token": TOKEN})).status_code == 200
        assert (await c.get("/read", headers={HEADER: TOKEN})).status_code == 200


class _Socket:
    """As much of a WebSocket upgrade as the check reads."""

    cookies: dict = {}
    scope: dict = {}

    def __init__(self, origin: str) -> None:
        self.headers = {"origin": origin}
        self.client = type("C", (), {"host": "192.168.1.30"})()


@pytest.mark.asyncio
async def test_another_sites_socket_is_not_charged() -> None:
    for i in range(FREE + 5):
        r = await admin_auth.check_device_credential(_Socket("https://evil.example.com"), f"junk-{i}")
        assert r == "invalid"
    assert admin_auth.DEVICE_TOKEN_BACKOFF.retry_after("192.168.1.30") == 0.0
    assert await admin_auth.check_device_credential(
        _Socket("http://192.168.1.20:6369"), TOKEN) == "ok"


@pytest.mark.asyncio
async def test_the_documents_socket_query_counts_on_the_query_ledger() -> None:
    from web.backend.api import collab

    ws = _Socket("")
    ws.query_params = {"device_token": "junk"}
    for _ in range(FREE + 2):
        with pytest.raises(Exception):
            await collab.socket_access(ws, None)
    assert admin_auth.DEVICE_TOKEN_BACKOFF.retry_after("192.168.1.30") == 0.0
    assert admin_auth.DEVICE_TOKEN_BACKOFF.retry_after("query:192.168.1.30") > 0
