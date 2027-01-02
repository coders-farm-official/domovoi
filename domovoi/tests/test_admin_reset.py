"""The forgotten-password reset code (domovoi/admin_reset.py, POST
/api/auth/reset): the two gates (a code armed on a Windows PC finishes only
on that PC; one armed by ``--reset-admin`` on a server, from the home
network), the tries, the single use, what a finished reset ends and what it
leaves alone, the household notice, and that nothing secret is logged.

The Windows side has windows/tests/AdminResetTests.cs, which reads the same
vectors (windows/tests/admin-reset-vectors.json).
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import sys
import threading
import time
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from starlette.requests import Request

import domovoi.host_kind
import domovoi.main as core_main
from domovoi import admin_auth, admin_reset
from domovoi.db.session import engine
from domovoi.house_backup import contents
from domovoi.tests.auth_testkit import (
    STRONG_PW,
    _db,  # noqa: F401 — fixture
    _db_sync,  # noqa: F401 — fixture
    bearer,
)
from domovoi.tests.conftest import requires_db
from web.backend import away_bridge
from web.backend.api import auth as auth_api
from web.backend.main import app as web_app

REPO = Path(__file__).resolve().parents[2]
VECTORS = json.loads(
    (REPO / "windows" / "tests" / "admin-reset-vectors.json").read_text(encoding="utf-8")
)

CODE = "K7M4QX2P9TRA"
SHOWN = "K7M4-QX2P-9TRA"
NEW_PW = "a-brand-new-password"
PC = "localhost:6369"
PC_ORIGIN = "http://localhost:6369"
LAN = "192.168.1.20:6369"
LAN_ORIGIN = "http://192.168.1.20:6369"

PC_SRC = admin_reset.SOURCE_PC
SERVER_SRC = admin_reset.SOURCE_SERVER


@pytest.fixture(autouse=True)
def _tmp_config(tmp_path, monkeypatch):
    monkeypatch.setattr(admin_auth, "CONFIG_DIR", tmp_path)


def _host(monkeypatch, kind: str) -> None:
    monkeypatch.setattr(auth_api, "host_kind", lambda: kind)


TRAY = admin_reset.BY_TRAY
COMMAND = admin_reset.BY_COMMAND


def _arm(source: str = PC_SRC, code: str = CODE, by: str = TRAY) -> None:
    admin_reset.write_code(admin_reset.code_sha256(code), source, by)


def _claim(typed: str, source: str) -> str:
    return admin_reset.claim(typed, source)[0]


def _record() -> dict:
    return json.loads((admin_auth.CONFIG_DIR / admin_reset.FILE_NAME).read_text(encoding="utf-8"))


def _request(
    peer: str = "127.0.0.1", headers: list[tuple[str, str]] | None = None, method: str = "POST",
) -> Request:
    return Request({
        "type": "http", "method": method, "scheme": "http", "path": "/api/auth/reset",
        "query_string": b"", "server": ("127.0.0.1", 6369), "client": (peer, 40000),
        "headers": [(k.lower().encode(), v.encode()) for k, v in (headers or [])],
    })


def _headers(host: str = PC, origin: str | None = PC_ORIGIN, extra=()) -> list[tuple[str, str]]:
    out = [("host", host), ("x-requested-with", "XMLHttpRequest")]
    if origin:
        out.append(("origin", origin))
    return [*out, *extra]


# ─── codes ────────────────────────────────────────────────────────────────


def test_codes_match_the_vectors_the_windows_side_reads() -> None:
    assert admin_reset.ALPHABET == VECTORS["alphabet"]
    assert len(VECTORS["vectors"]) >= 4
    for row in VECTORS["vectors"]:
        assert admin_reset.normalize_code(row["typed"]) == row["code"]
        assert admin_reset.display_code(row["code"]) == row["display"]
        assert admin_reset.code_sha256(row["code"]) == row["sha256"]


def test_a_new_code_is_twelve_characters_of_the_alphabet() -> None:
    codes = {admin_reset.generate_code() for _ in range(200)}
    assert len(codes) == 200
    assert all(len(c) == 12 and set(c) <= set(admin_reset.ALPHABET) for c in codes)


def test_the_file_holds_the_hash_never_the_code() -> None:
    _arm()
    raw = (admin_auth.CONFIG_DIR / admin_reset.FILE_NAME).read_text(encoding="utf-8")
    assert CODE not in raw and SHOWN not in raw
    assert _record()["tries"] == 5 and _record()["source"] == PC_SRC


def test_the_right_code_works_once() -> None:
    _arm()
    assert _claim(SHOWN.lower(), PC_SRC) == "ok"
    assert _claim(SHOWN, PC_SRC) == "none"


def test_five_wrong_codes_end_it() -> None:
    _arm()
    for _ in range(5):
        assert _claim("ZZZZ-ZZZZ-ZZZZ", PC_SRC) == "wrong"
    assert _claim(SHOWN, PC_SRC) == "none"


def test_a_malformed_code_or_the_other_source_uses_no_try() -> None:
    _arm()
    for bad in ("", "hello", "K7M4-QX2P", "K7M4-QX2P-9TRU", "x" * 500):
        assert _claim(bad, PC_SRC) == "malformed"
    assert _claim(SHOWN, SERVER_SRC) == "none"
    assert _record()["tries"] == 5


@pytest.mark.parametrize("change", [
    {"expires_at": -1},
    {"created_at": 3600, "expires_at": 3700},
    {"expires_at": 3600},
    {"tries": 0},
    {"tries": 99},
    {"source": "lan"},
    {"by": "someone"},
    {"code_sha256": CODE},
])
def test_an_expired_future_or_damaged_record_is_deleted(change) -> None:
    _arm()
    path = admin_auth.CONFIG_DIR / admin_reset.FILE_NAME
    for key in ("created_at", "expires_at"):   # given as seconds from now
        if key in change:
            change = {**change, key: time.time() + change[key]}
    path.write_text(json.dumps({**_record(), **change}), encoding="utf-8")
    assert _claim(SHOWN, PC_SRC) == "none"
    assert not path.exists()


def test_a_newer_code_replaces_the_older_one() -> None:
    _arm()
    _arm(code="0123456789AB")
    assert _claim(SHOWN, PC_SRC) == "wrong"
    assert _claim("0123456789AB", PC_SRC) == "ok"


def _race(typed: list[str]) -> list[str]:
    out: list[str] = []
    gate = threading.Barrier(len(typed))

    def one(value: str) -> None:
        gate.wait()
        out.append(_claim(value, PC_SRC))

    threads = [threading.Thread(target=one, args=(v,)) for v in typed]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    return out


def test_concurrent_right_codes_claim_it_once() -> None:
    _arm()
    got = _race([SHOWN] * 12)
    assert got.count("ok") == 1 and got.count("none") == 11, got


def test_concurrent_wrong_codes_are_judged_at_most_five_times() -> None:
    _arm()
    got = _race(["ZZZZ-ZZZZ-ZZZZ"] * 20)
    assert got.count("wrong") == 5 and got.count("none") == 15, got


def test_the_code_file_stays_out_of_backups() -> None:
    assert {"admin-reset.json", "admin-reset.lock"} <= set(contents.HOME_SKIP)
    assert contents.home_skipped(".admin-reset.json.12.abcd")
    # A restore never writes over the record of resets.
    assert contents.home_skipped("admin-reset-notice.json")


# ─── the two gates ────────────────────────────────────────────────────────


def test_the_pc_gate_takes_the_pc_s_own_browser(monkeypatch) -> None:
    _host(monkeypatch, "wsl")
    for host in ("localhost:6369", "127.0.0.1:6369", "[::1]:6369"):
        req = _request(headers=_headers(host, f"http://{host}"))
        assert auth_api.reset_caller_ok(req, PC_SRC), host


@pytest.mark.parametrize("peer, headers", [
    ("192.168.1.30", _headers()),
    ("192.168.1.30", _headers(LAN, LAN_ORIGIN)),
    ("127.0.0.1", _headers(LAN, LAN_ORIGIN)),
    ("127.0.0.1", _headers("0.0.0.0:6369", "http://0.0.0.0:6369")),
    ("127.0.0.1", _headers("domovoi.local:6369", "http://domovoi.local:6369")),
    ("127.0.0.1", _headers(extra=[("host", PC)])),
    ("127.0.0.1", [("x-requested-with", "x"), ("origin", PC_ORIGIN)]),
    ("127.0.0.1", [("host", PC), ("origin", PC_ORIGIN)]),
    ("127.0.0.1", _headers(origin=None)),
    ("127.0.0.1", _headers(origin=LAN_ORIGIN)),
    ("127.0.0.1", _headers(origin="null")),
    *[
        ("127.0.0.1", _headers(extra=[(name, "192.168.1.30")]))
        for name in ("x-forwarded-for", "forwarded", "x-real-ip", "x-forwarded-host",
                     "x-forwarded-proto")
    ],
])
def test_the_pc_gate_refuses(monkeypatch, peer, headers) -> None:
    _host(monkeypatch, "wsl")
    assert not auth_api.reset_caller_ok(_request(peer, headers), PC_SRC)


@pytest.mark.parametrize("kind", ["linux", "mac", "windows", "darwin"])
def test_a_pc_code_is_only_for_a_windows_install(monkeypatch, kind) -> None:
    _host(monkeypatch, kind)
    assert not auth_api.reset_caller_ok(_request(headers=_headers()), PC_SRC)


def test_the_server_gate_takes_the_home_network(monkeypatch) -> None:
    _host(monkeypatch, "linux")
    assert auth_api.reset_caller_ok(_request("192.168.1.30", _headers(LAN, LAN_ORIGIN)), SERVER_SRC)
    assert auth_api.reset_caller_ok(_request(headers=_headers()), SERVER_SRC)


@pytest.mark.parametrize("peer, headers", [
    ("8.8.8.8", _headers(LAN, LAN_ORIGIN)),
    ("192.168.1.30", _headers(LAN, "http://192.168.1.40:6369")),
    ("192.168.1.30", _headers(LAN, None)),
    ("192.168.1.30", _headers(LAN, LAN_ORIGIN, [("x-forwarded-for", "8.8.8.8")])),
    ("192.168.1.30", _headers("example.com:6369", "http://example.com:6369")),
    ("127.0.0.1", _headers("abcdefgh.onion:6369", "http://abcdefgh.onion:6369")),
    ("192.168.1.30", [("host", LAN), ("origin", LAN_ORIGIN)]),
    ("192.168.1.30", _headers(LAN, LAN_ORIGIN, [("host", LAN)])),
    *[
        ("192.168.1.30", _headers(LAN, LAN_ORIGIN, [(name, "192.168.1.31")]))
        for name in ("forwarded", "x-real-ip", "x-forwarded-host", "x-forwarded-proto")
    ],
    ("2001:4860:4860::8888", _headers(LAN, LAN_ORIGIN)),
])
def test_the_server_gate_refuses(monkeypatch, peer, headers) -> None:
    _host(monkeypatch, "linux")
    assert not auth_api.reset_caller_ok(_request(peer, headers), SERVER_SRC)


def test_the_status_read_of_a_lan_browser_over_plain_http_passes(monkeypatch) -> None:
    """A same-origin GET to http://192.168.x.x sends no Origin and no
    Sec-Fetch-Site; the POST always sends Origin and must."""
    _host(monkeypatch, "linux")
    bare = _headers(LAN, None)
    assert auth_api.reset_caller_ok(_request("192.168.1.30", bare, "GET"), SERVER_SRC)
    assert not auth_api.reset_caller_ok(_request("192.168.1.30", bare), SERVER_SRC)
    other = _headers(LAN, "http://192.168.1.40:6369")
    assert not auth_api.reset_caller_ok(_request("192.168.1.30", other, "GET"), SERVER_SRC)
    crossed = _headers(LAN, None, [("sec-fetch-site", "cross-site")])
    assert not auth_api.reset_caller_ok(_request("192.168.1.30", crossed, "GET"), SERVER_SRC)
    assert not auth_api.reset_caller_ok(_request("192.168.1.30", [("host", LAN)], "GET"), SERVER_SRC)


@pytest.mark.parametrize("peer", ["100.64.0.7", "fe80::1", "fd00::20", "::ffff:192.168.1.30"])
def test_the_server_gate_counts_a_tailnet_and_home_ipv6_as_home(monkeypatch, peer) -> None:
    _host(monkeypatch, "linux")
    assert auth_api.reset_caller_ok(_request(peer, _headers(LAN, LAN_ORIGIN)), SERVER_SRC)


@pytest.mark.parametrize("kind", ["wsl", "mac"])
def test_windows_and_mac_installs_have_no_server_gate(monkeypatch, kind) -> None:
    _host(monkeypatch, kind)
    assert not auth_api.reset_caller_ok(_request("192.168.1.30", _headers(LAN, LAN_ORIGIN)), SERVER_SRC)


@pytest.mark.parametrize("kind, source", [("wsl", PC_SRC), ("linux", SERVER_SRC)])
def test_a_request_the_house_builds_for_itself_passes_neither(monkeypatch, kind, source) -> None:
    """Away chat's request names a loopback peer, but no Host and no Origin."""
    _host(monkeypatch, kind)
    assert not auth_api.reset_caller_ok(away_bridge.build_request("phone-1", "token"), source)


def test_away_chat_has_no_way_to_the_reset() -> None:
    for name in ("web/backend/away_bridge.py", "domovoi/away/wire.py", "domovoi/away/bridge.py"):
        source = (REPO / name).read_text(encoding="utf-8")
        assert "admin_reset" not in source and "auth_reset" not in source
        assert "/api/auth" not in source, name


# ─── the whole flow ───────────────────────────────────────────────────────


def _client(peer: str = "127.0.0.1", base: str = PC_ORIGIN, *, raises: bool = True) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=web_app, client=(peer, 40000), raise_app_exceptions=raises),
        base_url=base, headers={"X-Requested-With": "domovoi-tests", "Origin": base},
    )


async def _claim_house(client: AsyncClient) -> str:
    code = admin_auth.generate_setup_code()
    admin_auth.write_setup_code(code)
    r = await client.post("/api/auth/setup", json={"setup_code": code, "password": STRONG_PW})
    assert r.status_code == 200, r.text
    return r.json()["token"]


async def _one(sql: str, **p):
    async with engine.begin() as conn:
        return (await conn.execute(text(sql), p)).scalar_one_or_none()


async def _household_token() -> str | None:
    async with admin_auth.session_scope() as s:
        return await admin_auth.get_device_token(s)


def _reset_body(code: str = SHOWN) -> dict:
    return {"code": code, "password": NEW_PW}


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize("kind, source, peer, base, by", [
    ("wsl", PC_SRC, "127.0.0.1", PC_ORIGIN, admin_reset.BY_TRAY),
    ("wsl", PC_SRC, "127.0.0.1", PC_ORIGIN, admin_reset.BY_COMMAND),
    ("linux", SERVER_SRC, "192.168.1.30", LAN_ORIGIN, admin_reset.BY_COMMAND),
])
async def test_a_reset_end_to_end(_db, monkeypatch, caplog, kind, source, peer, base, by) -> None:
    _host(monkeypatch, kind)
    caplog.set_level(logging.DEBUG)
    async with _client(peer, base) as c:
        old = await _claim_house(c)
        async with admin_auth.session_scope() as s:
            await admin_auth.issue_phone_grant(s, "phone-1", "a phone")
        token_before = await _household_token()
        claimed_at = await _one("SELECT created_at FROM admin_auth")
        _arm(source, by=by)

        r = await c.post("/api/auth/reset", json=_reset_body())
        assert r.status_code == 200, r.text
        new = r.json()["token"]
        assert r.headers["cache-control"] == "no-store" and "domovoi_admin" in r.headers["set-cookie"]

        assert "reset_waiting" not in (await c.get("/api/auth/status")).json()
        assert await _one("SELECT count(*) FROM admin_sessions") == 1
        assert await _one("SELECT count(*) FROM admin_phone_grants") == 0
        assert await _one("SELECT label FROM admin_sessions") == "password reset"
        assert await _household_token() == token_before
        assert await _one("SELECT created_at FROM admin_auth") == claimed_at
        assert (await c.post("/api/auth/reset", json=_reset_body())).status_code == 409
        assert new != old

        notice = (await c.get("/api/auth/reset-notice", headers=bearer(new))).json()
        assert notice["show"] and notice["resets"][0]["source"] == source
        assert notice["resets"][0]["by"] == by

        assert (await c.post("/api/auth/login", json={"password": NEW_PW})).status_code == 200
        assert (await c.post("/api/auth/login", json={"password": STRONG_PW})).status_code == 401

    said = caplog.text
    for secret in (CODE, SHOWN, admin_reset.code_sha256(CODE), NEW_PW):
        assert secret not in said


@requires_db
@pytest.mark.asyncio
async def test_refusals_change_nothing_and_use_no_try(_db, monkeypatch) -> None:
    _host(monkeypatch, "wsl")
    async with _client() as c:
        await _claim_house(c)
    _arm()
    async with _client("192.168.1.30", LAN_ORIGIN) as lan:
        assert (await lan.post("/api/auth/reset", json=_reset_body())).status_code == 403
        assert "reset_waiting" not in (await lan.get("/api/auth/status")).json()
    async with _client() as c:
        # A page on another machine's port 6369, opened on this PC.
        r = await c.post("/api/auth/reset", json=_reset_body(),
                         headers={"Origin": "http://192.168.1.40:6369"})
        assert r.status_code == 403
        r = await c.post("/api/auth/reset", json=_reset_body(),
                         headers={"X-Forwarded-For": "192.168.1.30"})
        assert r.status_code == 403
        assert (await c.post("/api/auth/reset", json=_reset_body("nope"))).status_code == 400
        short = await c.post("/api/auth/reset", json={"code": SHOWN, "password": "short"})
        assert short.status_code == 422 and SHOWN not in short.text
        status = (await c.get("/api/auth/status", headers={"Sec-Fetch-Site": "same-origin"})).json()
        assert status["reset_waiting"] is True
        assert _record()["tries"] == 5
        wrong = await c.post("/api/auth/reset", json=_reset_body("ZZZZ-ZZZZ-ZZZZ"))
        assert wrong.status_code == 403
        assert _record()["tries"] == 4
        # Many failed sign-ins elsewhere don't hold the reset back.
        for _ in range(3):
            admin_auth.LOGIN_BACKOFF.record_failure("127.0.0.1")
        assert (await c.post("/api/auth/reset", json=_reset_body())).status_code == 200
        assert admin_auth.LOGIN_BACKOFF.retry_after("127.0.0.1") == 0


@requires_db
@pytest.mark.asyncio
async def test_a_house_with_no_password_is_never_claimed_by_a_code(_db, monkeypatch) -> None:
    _host(monkeypatch, "wsl")
    assert await admin_reset.arm(admin_reset.code_sha256(CODE), PC_SRC, TRAY) == "not_set_up"
    assert not (admin_auth.CONFIG_DIR / admin_reset.FILE_NAME).exists()
    _arm()     # left over from before the row went away
    async with _client() as c:
        assert (await c.post("/api/auth/reset", json=_reset_body())).status_code == 409
    assert await _one("SELECT count(*) FROM admin_auth") == 0
    assert not (admin_auth.CONFIG_DIR / admin_reset.FILE_NAME).exists()
    async with admin_auth.session_scope() as s:
        assert await admin_reset.replace_password(s, NEW_PW) is False


@requires_db
@pytest.mark.asyncio
async def test_setup_sign_in_password_change_and_reset_admin_drop_the_code(_db) -> None:
    path = admin_auth.CONFIG_DIR / admin_reset.FILE_NAME
    async with _client() as c:
        _arm()
        await _claim_house(c)
        assert not path.exists()
        _arm()
        r = await c.post("/api/auth/login", json={"password": STRONG_PW})
        assert r.status_code == 200 and not path.exists()
        _arm()
        r = await c.post(
            "/api/auth/password", headers=bearer(r.json()["token"]),
            json={"old_password": STRONG_PW, "new_password": NEW_PW},
        )
        assert r.status_code == 200 and not path.exists()
    _arm()
    await admin_auth.reset_admin()
    assert not path.exists()


@requires_db
@pytest.mark.asyncio
async def test_one_policy_decides_whether_password_use_drops_the_code(_db, monkeypatch) -> None:
    """The owner question: both routes ask one function, so flipping it is
    one line there and the test above."""
    monkeypatch.setattr(auth_api, "_password_use_drops_reset_code", lambda request: False)
    path = admin_auth.CONFIG_DIR / admin_reset.FILE_NAME
    async with _client() as c:
        await _claim_house(c)
        _arm()
        r = await c.post("/api/auth/login", json={"password": STRONG_PW})
        assert r.status_code == 200 and path.exists()
        r = await c.post(
            "/api/auth/password", headers=bearer(r.json()["token"]),
            json={"old_password": STRONG_PW, "new_password": NEW_PW},
        )
        assert r.status_code == 200 and path.exists()


@requires_db
@pytest.mark.asyncio
async def test_a_sign_in_waits_for_a_reset_and_then_reads_the_new_password(_db) -> None:
    async with _client() as c:
        await _claim_house(c)
        async with admin_auth.session_scope() as s:     # a reset, not yet committed
            assert await admin_reset.replace_password(s, NEW_PW)
            signing_in = asyncio.create_task(c.post("/api/auth/login", json={"password": STRONG_PW}))
            await asyncio.sleep(1.5)
            assert not signing_in.done()
        assert (await asyncio.wait_for(signing_in, 30)).status_code == 401


@requires_db
@pytest.mark.parametrize("missing", ["token file", "folder"])
def test_reset_admin_as_the_wrong_user_writes_nothing(_db_sync, monkeypatch, tmp_path, missing) -> None:
    monkeypatch.setattr(domovoi.host_kind, "is_mac_vm", lambda: False)
    asyncio.run(_claim_by_sql())
    other = tmp_path / "another-users-home"
    if missing == "token file":
        other.mkdir()
    monkeypatch.setattr(admin_auth, "CONFIG_DIR", other)
    out = _Stdout(tty=True)
    monkeypatch.setattr(sys, "stdout", out)
    with pytest.raises(SystemExit) as stop:
        core_main._reset_admin_cli()
    assert stop.value.code == 1
    assert "sudo -u domovoi" in out.getvalue() and "reset code:" not in out.getvalue()
    assert not other.exists() or not list(other.iterdir())


def test_another_user_s_folder_is_not_ours(monkeypatch) -> None:
    admin_auth.write_device_token_file("t")
    assert admin_reset.house_folder_is_ours()
    owner = admin_auth.CONFIG_DIR.stat().st_uid
    monkeypatch.setattr(admin_reset.os, "geteuid", lambda: owner + 1, raising=False)
    assert not admin_reset.house_folder_is_ours()


@requires_db
@pytest.mark.asyncio
async def test_a_wrong_password_leaves_the_code(_db) -> None:
    async with _client() as c:
        await _claim_house(c)
        _arm()
        assert (await c.post("/api/auth/login", json={"password": "not-it-at-all"})).status_code == 401
    assert (admin_auth.CONFIG_DIR / admin_reset.FILE_NAME).exists()


@requires_db
@pytest.mark.asyncio
async def test_password_sessions_and_grants_change_together_or_not_at_all(_db, monkeypatch) -> None:
    _host(monkeypatch, "wsl")
    async with _client(raises=False) as c:
        old = await _claim_house(c)
        async with admin_auth.session_scope() as s:
            await admin_auth.issue_phone_grant(s, "phone-1", "a phone")
        password_before = await _one("SELECT password_hash FROM admin_auth")
        _arm()

        async def _broken(*a, **kw):
            raise RuntimeError("the database went away")

        monkeypatch.setattr(admin_auth, "create_session", _broken)
        assert (await c.post("/api/auth/reset", json=_reset_body())).status_code == 500
    assert await _one("SELECT password_hash FROM admin_auth") == password_before
    assert await _one("SELECT count(*) FROM admin_phone_grants") == 1
    assert await _one(
        "SELECT count(*) FROM admin_sessions WHERE token_hash = :h", h=admin_auth.token_sha256(old)
    ) == 1
    assert admin_reset.notice()["resets"] == []


@requires_db
@pytest.mark.asyncio
async def test_a_sign_in_in_flight_does_not_outlive_the_reset(_db, monkeypatch) -> None:
    _host(monkeypatch, "wsl")
    async with _client() as c:
        await _claim_house(c)
        _arm()
        async with admin_auth.session_scope() as s:     # a sign-in, not yet committed
            await admin_auth.lock_password_row(s)
            late = await admin_auth.create_session(s, label="in flight")
            reset = asyncio.create_task(c.post("/api/auth/reset", json=_reset_body()))
            await asyncio.sleep(1.5)
            assert not reset.done()
        assert (await asyncio.wait_for(reset, 30)).status_code == 200
    assert await _one(
        "SELECT count(*) FROM admin_sessions WHERE token_hash = :h", h=admin_auth.token_sha256(late)
    ) == 0
    source = (REPO / "web" / "backend" / "api" / "auth.py").read_text(encoding="utf-8")
    assert source.count("await admin_auth.lock_password_row(s)") == 2    # login and phone grant
    assert source.count("await admin_auth.lock_password_row(s, write=True)") == 1


@requires_db
@pytest.mark.asyncio
async def test_a_password_change_in_flight_does_not_write_over_a_reset(_db) -> None:
    async with _client() as c:
        admin = bearer(await _claim_house(c))
        async with admin_auth.session_scope() as s:     # a reset, not yet committed
            assert await admin_reset.replace_password(s, NEW_PW)
            change = asyncio.create_task(c.post(
                "/api/auth/password", headers=admin,
                json={"old_password": STRONG_PW, "new_password": "the-intruder-s-own"},
            ))
            await asyncio.sleep(1.5)
            assert not change.done()
        assert (await asyncio.wait_for(change, 30)).status_code == 401
    async with admin_auth.session_scope() as s:
        assert admin_auth.verify_password(await admin_auth.get_password_hash(s), NEW_PW)


def test_an_unreadable_record_is_never_written_over(monkeypatch) -> None:
    at = admin_reset.add_notice(PC_SRC, TRAY)
    real = Path.read_text

    def _denied(self, *a, **kw):
        if self.name == admin_reset.NOTICE_NAME:
            raise PermissionError("no")
        return real(self, *a, **kw)

    monkeypatch.setattr(Path, "read_text", _denied)
    with pytest.raises(OSError):
        admin_reset.add_notice(PC_SRC, TRAY)
    admin_reset.remove_notice(at)
    monkeypatch.setattr(Path, "read_text", real)
    assert [r["at"] for r in admin_reset.notice()["resets"]] == [at]


@requires_db
@pytest.mark.asyncio
async def test_no_notice_no_reset(_db, monkeypatch) -> None:
    _host(monkeypatch, "wsl")

    def _full_disk(source, by):
        raise OSError("no space")

    async with _client() as c:
        await _claim_house(c)
        password_before = await _one("SELECT password_hash FROM admin_auth")
        monkeypatch.setattr(admin_reset, "add_notice", _full_disk)
        _arm()
        assert (await c.post("/api/auth/reset", json=_reset_body())).status_code == 500
    assert await _one("SELECT password_hash FROM admin_auth") == password_before


# ─── the record and the admins' notice ────────────────────────────────────


def test_a_dismissal_takes_the_notice_down_and_keeps_the_record() -> None:
    at = admin_reset.add_notice(PC_SRC, TRAY)
    assert admin_reset.notice()["show"] == at
    assert not admin_reset.dismiss("not-a-reset")
    assert admin_reset.dismiss(at)
    got = admin_reset.notice()
    assert got["show"] is None and got["resets"] == [{"at": at, "source": PC_SRC, "by": TRAY}]


def test_a_second_reset_is_shown_again_and_every_record_is_kept() -> None:
    first = admin_reset.add_notice(PC_SRC, TRAY)
    admin_reset.dismiss(first)
    stamps = [first] + [admin_reset.add_notice(SERVER_SRC, COMMAND) for _ in range(30)]
    got = admin_reset.notice()
    assert got["show"] == stamps[-1]
    assert [r["at"] for r in got["resets"]] == list(reversed(stamps))


def test_the_notice_expires_after_seven_days_and_the_record_does_not() -> None:
    from datetime import datetime, timedelta, timezone

    at = admin_reset.add_notice(PC_SRC, TRAY)
    now = datetime.now(timezone.utc)
    assert admin_reset.notice(now + timedelta(days=6, hours=23))["show"] == at
    later = admin_reset.notice(now + timedelta(days=400))
    assert later["show"] is None and [r["at"] for r in later["resets"]] == [at]


def test_a_damaged_record_is_set_aside_not_written_over() -> None:
    (admin_auth.CONFIG_DIR / admin_reset.NOTICE_NAME).write_text("{broken", encoding="utf-8")
    admin_reset.add_notice(PC_SRC, TRAY)
    aside = list(admin_auth.CONFIG_DIR.glob(admin_reset.NOTICE_NAME + ".damaged-*"))
    assert len(aside) == 1 and aside[0].read_text(encoding="utf-8") == "{broken"
    assert len(admin_reset.notice()["resets"]) == 1


def test_no_route_deletes_the_record() -> None:
    mine = [r for r in auth_api.router.routes if "reset-notice" in r.path]
    assert {(r.path, tuple(sorted(r.methods))) for r in mine} == {
        ("/api/auth/reset-notice", ("GET",)),
        ("/api/auth/reset-notice/dismiss", ("POST",)),
    }


@requires_db
@pytest.mark.asyncio
async def test_only_admins_see_it_and_one_dismissal_clears_it_for_all(_db) -> None:
    async with _client() as c:
        first = bearer(await _claim_house(c))
        second = bearer(
            (await c.post("/api/auth/login", json={"password": STRONG_PW})).json()["token"]
        )
        token = await _household_token()
    at = admin_reset.add_notice(PC_SRC, TRAY)

    # A household member (paired, not signed in) and a stranger: nothing.
    async with _client() as c:
        for extra in ({admin_auth.DEVICE_TOKEN_HEADER: token}, {}):
            r = await c.get("/api/auth/reset-notice", headers=extra)
            assert r.status_code == 401 and at not in r.text
            r = await c.post("/api/auth/reset-notice/dismiss", json={"reset": at}, headers=extra)
            assert r.status_code == 401
    assert admin_reset.notice()["show"] == at

    async with _client() as c:
        assert (await c.get("/api/auth/reset-notice", headers=second)).json()["show"] == at
        r = await c.post("/api/auth/reset-notice/dismiss", json={"reset": at}, headers=first)
        assert r.status_code == 200
        got = (await c.get("/api/auth/reset-notice", headers=second)).json()
        assert got["show"] is None and [x["at"] for x in got["resets"]] == [at]
        r = await c.post("/api/auth/reset-notice/dismiss", json={"reset": "nope"}, headers=first)
        assert r.status_code == 404


@requires_db
@pytest.mark.asyncio
async def test_a_house_back_before_setup_shows_the_record_to_nobody(_db) -> None:
    admin_reset.add_notice(PC_SRC, TRAY)
    async with _client() as c:
        assert (await c.get("/api/auth/reset-notice")).status_code == 401


# ─── `arm` (DomovoiHost) ──────────────────────────────────────────────────


def _stdin(monkeypatch, value: str) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO(value))


def test_arm_takes_the_hash_on_stdin_and_says_one_word(monkeypatch, capsys) -> None:
    async def _armed(code_hash, source, by):
        assert (code_hash, source, by) == (admin_reset.code_sha256(CODE), PC_SRC, TRAY)
        return "armed"

    monkeypatch.setattr(admin_reset, "arm", _armed)
    _stdin(monkeypatch, admin_reset.code_sha256(CODE) + "\n")
    assert admin_reset.main(["arm"]) == 0
    assert capsys.readouterr().out == "armed\n"


def test_arm_says_error_not_not_set_up_when_the_database_fails(monkeypatch, capsys) -> None:
    async def _down(code_hash, source, by):
        raise ConnectionRefusedError("postgres")

    monkeypatch.setattr(admin_reset, "arm", _down)
    _stdin(monkeypatch, admin_reset.code_sha256(CODE) + "\n")
    assert admin_reset.main(["arm"]) == 1
    assert capsys.readouterr().out == "error\n"


def test_arm_refuses_anything_but_a_hash(monkeypatch, capsys) -> None:
    _stdin(monkeypatch, SHOWN + "\n")
    assert admin_reset.main(["arm"]) == 1
    assert SHOWN not in "".join(capsys.readouterr())
    assert admin_reset.main(["--arm"]) == 2


# ─── --reset-admin ────────────────────────────────────────────────────────


class _Stdout(io.StringIO):
    def __init__(self, tty: bool) -> None:
        super().__init__()
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


async def _claim_by_sql() -> None:
    async with admin_auth.session_scope() as s:
        await admin_auth.set_password(s, STRONG_PW)
        await admin_auth.create_session(s, label="kept")
    admin_auth.write_device_token_file("as-the-core-s-boot-leaves-it")


@requires_db
@pytest.mark.parametrize("wsl, source", [(False, SERVER_SRC), (True, PC_SRC)])
def test_reset_admin_on_a_claimed_house_only_makes_a_code(
    _db_sync, monkeypatch, caplog, wsl, source
) -> None:
    monkeypatch.setattr(domovoi.host_kind, "is_wsl", lambda: wsl)
    monkeypatch.setattr(domovoi.host_kind, "is_mac_vm", lambda: False)
    asyncio.run(_claim_by_sql())
    out = _Stdout(tty=True)
    monkeypatch.setattr(sys, "stdout", out)
    with caplog.at_level(logging.DEBUG):
        core_main._reset_admin_cli()
    shown = next(line for line in out.getvalue().splitlines() if line.startswith("reset code: "))
    code = admin_reset.normalize_code(shown.split(": ", 1)[1])
    assert code is not None and code not in caplog.text
    assert _record()["source"] == source
    assert _record()["by"] == COMMAND       # also inside the Windows install
    assert _record()["code_sha256"] == admin_reset.code_sha256(code)
    # Nothing else changed: the password, the session, no setup code.
    assert asyncio.run(_one("SELECT count(*) FROM admin_sessions")) == 1
    assert asyncio.run(_one("SELECT count(*) FROM admin_auth")) == 1
    assert admin_auth.read_setup_code() is None


@requires_db
def test_reset_admin_off_a_terminal_changes_nothing(_db_sync, monkeypatch) -> None:
    monkeypatch.setattr(domovoi.host_kind, "is_mac_vm", lambda: False)
    asyncio.run(_claim_by_sql())
    out = _Stdout(tty=False)
    monkeypatch.setattr(sys, "stdout", out)
    with pytest.raises(SystemExit):
        core_main._reset_admin_cli()
    assert "nothing was changed" in out.getvalue()
    assert not (admin_auth.CONFIG_DIR / admin_reset.FILE_NAME).exists()
    assert asyncio.run(_one("SELECT count(*) FROM admin_sessions")) == 1


@requires_db
def test_reset_admin_on_a_mac_is_as_before(_db_sync, monkeypatch) -> None:
    monkeypatch.setattr(domovoi.host_kind, "is_mac_vm", lambda: True)
    asyncio.run(_claim_by_sql())
    monkeypatch.setattr(sys, "stdout", _Stdout(tty=True))
    core_main._reset_admin_cli()
    assert asyncio.run(_one("SELECT count(*) FROM admin_auth")) == 0
    assert admin_auth.read_setup_code() is not None
