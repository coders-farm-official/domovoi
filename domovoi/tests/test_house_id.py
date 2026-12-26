"""Two houses, one browser (the server half): the open ``GET /api/house``,
the per-house names of the device cookies, not clearing another house's
admin cookie, and a restore keeping the id."""

from __future__ import annotations

import sys
import types
import uuid

import pytest

from domovoi import chat_access, house_id
from domovoi.house_backup import jobs
from domovoi.tests.auth_testkit import (  # noqa: F401
    COOKIE,
    _db,
    claim_admin,
    db_device_token,
    web_client,
)
from domovoi.tests.chat_devices import key_cookie, key_cookie_names
from domovoi.tests.conftest import requires_db


@requires_db
async def test_the_house_route_is_open_stable_and_says_nothing_else(_db) -> None:
    async with web_client(headers={}) as c:
        first = await c.get("/api/house")
    await _claim()
    async with web_client(headers={}) as c:
        second = await c.get("/api/house")
    assert first.status_code == second.status_code == 200
    body = first.json()
    assert set(body) == {"house_id", "known_browser"}
    assert len(body["house_id"]) == 32 and int(body["house_id"], 16) >= 0
    assert body == second.json() and body["known_browser"] is False
    assert first.headers["cache-control"] == "no-store"
    assert "set-cookie" not in first.headers


async def _claim() -> None:
    async with web_client() as c:
        await claim_admin(c)


@requires_db
async def test_the_device_cookies_are_named_for_the_house(_db) -> None:
    dev = f"dev-{uuid.uuid4().hex[:10]}"
    async with web_client() as c:
        house = (await c.get("/api/house")).json()["house_id"]
        r = await c.post("/api/devices/register", json={"device_id": dev, "want_device_key": True})
        key = r.json()["device_key"]
        name = f"{chat_access.DEVICE_KEY_COOKIE}-{house[:house_id.SUFFIX_LEN]}"
        assert key_cookie_names(c) == [name] and key_cookie(c) == key
        cookies = r.headers.get_list("set-cookie")
        assert any(h.startswith(f"domovoi-device-id-{house[:16]}={dev}") for h in cookies)
        [key_header] = [h.lower() for h in cookies if h.startswith(name + "=")]
        assert "httponly" in key_header and "samesite=strict" in key_header and "path=/" in key_header
        # A key this house holds: known. The process forgot the id: the
        # middleware reads it for a named cookie.
        house_id.forget_cached()
        assert (await c.get("/api/house")).json()["known_browser"] is True
        # Another house's cookie under the old name changes nothing here.
        c.cookies.set(chat_access.DEVICE_KEY_COOKIE, "another-houses-key")
        again = (await c.post("/api/devices/register",
                              json={"device_id": dev, "want_device_key": True})).json()
        assert again["device_key_ok"] is True


@requires_db
async def test_a_household_token_and_a_known_browser_id_say_it_is_the_same_house(_db) -> None:
    dev = f"dev-{uuid.uuid4().hex[:10]}"
    async with web_client() as c:
        await c.post("/api/devices/register", json={"device_id": dev})
    await _claim()
    token = {"X-Device-Token": await db_device_token()}
    async with web_client(headers={}) as c:
        yes = await c.get("/api/house", headers={**token, "X-Domovoi-Device-Id": dev})
        other = await c.get("/api/house", headers={**token, "X-Domovoi-Device-Id": "browser-never-seen"})
        no_token = await c.get("/api/house", headers={"X-Domovoi-Device-Id": dev})
    assert yes.json()["known_browser"] is True
    assert other.json()["known_browser"] is False and no_token.json()["known_browser"] is False


@requires_db
async def test_a_good_old_cookie_is_accepted_and_set_again_under_the_new_name(_db) -> None:
    dev = f"dev-{uuid.uuid4().hex[:10]}"
    async with web_client() as c:
        key = (await c.post("/api/devices/register",
                            json={"device_id": dev, "want_device_key": True})).json()["device_key"]
    async with web_client() as c:
        # As a browser from before 1.6.2 holds it.
        c.cookies.set(chat_access.DEVICE_KEY_COOKIE, key)
        r = await c.post("/api/devices/register", json={"device_id": dev, "want_device_key": True})
        assert r.json()["device_key_ok"] is True and r.json()["device_key"] is None
        named = [h for h in r.headers.get_list("set-cookie")
                 if h.startswith(chat_access.DEVICE_KEY_COOKIE + "-")]
        assert len(named) == 1 and f"={key};" in named[0]
        # The old name is never deleted or rewritten.
        assert not [h for h in r.headers.get_list("set-cookie")
                    if h.startswith(chat_access.DEVICE_KEY_COOKIE + "=")]


@requires_db
async def test_an_admin_cookie_this_house_never_made_is_left_alone(_db) -> None:
    await _claim()
    async with web_client() as c:
        c.cookies.set(COOKIE, "another-houses-session")
        r = await c.get("/api/auth/status")
    assert r.json()["authenticated"] is False
    assert "set-cookie" not in r.headers


@pytest.mark.parametrize("live,expected", [("\"x\"", ["x"]), (None, [])])
def test_a_restore_carries_this_houses_id_into_a_backup_without_one(monkeypatch, live, expected) -> None:
    written: list = []

    class Conn:
        def __init__(self, dsn: str) -> None:
            self.dsn = dsn

        async def fetchval(self, sql: str):
            assert self.dsn == "live"
            return live

        async def execute(self, sql: str, value: str) -> None:
            assert self.dsn == "restored" and "ON CONFLICT (key) DO NOTHING" in sql
            written.append("x" if value == live else value)

        async def close(self) -> None:
            pass

    async def connect(dsn, timeout=None):
        return Conn(dsn)

    monkeypatch.setitem(sys.modules, "asyncpg", types.SimpleNamespace(connect=connect))
    pg = types.SimpleNamespace(t=types.SimpleNamespace(dsn=lambda db=None: "restored" if db else "live"))
    jobs.carry_house_id(pg, "restored_db")
    assert written == expected
