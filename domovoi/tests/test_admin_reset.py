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
from domovoi import admin_auth, admin_reset, chat_access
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


def _arm(source: str = PC_SRC, code: str = CODE) -> None:
    admin_reset.write_code(admin_reset.code_sha256(code), source)


def _record() -> dict:
    return json.loads((admin_auth.CONFIG_DIR / admin_reset.FILE_NAME).read_text(encoding="utf-8"))


def _request(peer: str = "127.0.0.1", headers: list[tuple[str, str]] | None = None) -> Request:
    return Request({
        "type": "http", "method": "POST", "scheme": "http", "path": "/api/auth/reset",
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
    assert admin_reset.claim(SHOWN.lower(), PC_SRC) == "ok"
    assert admin_reset.claim(SHOWN, PC_SRC) == "none"


def test_five_wrong_codes_end_it() -> None:
    _arm()
    for _ in range(5):
        assert admin_reset.claim("ZZZZ-ZZZZ-ZZZZ", PC_SRC) == "wrong"
    assert admin_reset.claim(SHOWN, PC_SRC) == "none"


def test_a_malformed_code_or_the_other_source_uses_no_try() -> None:
    _arm()
    for bad in ("", "hello", "K7M4-QX2P", "K7M4-QX2P-9TRU", "x" * 500):
        assert admin_reset.claim(bad, PC_SRC) == "malformed"
    assert admin_reset.claim(SHOWN, SERVER_SRC) == "none"
    assert _record()["tries"] == 5


@pytest.mark.parametrize("change", [
    {"expires_at": -1},
    {"created_at": 3600, "expires_at": 3700},
    {"expires_at": 3600},
    {"tries": 0},
    {"tries": 99},
    {"source": "lan"},
    {"code_sha256": CODE},
])
def test_an_expired_future_or_damaged_record_is_deleted(change) -> None:
    _arm()
    path = admin_auth.CONFIG_DIR / admin_reset.FILE_NAME
    for key in ("created_at", "expires_at"):   # given as seconds from now
        if key in change:
            change = {**change, key: time.time() + change[key]}
    path.write_text(json.dumps({**_record(), **change}), encoding="utf-8")
    assert admin_reset.claim(SHOWN, PC_SRC) == "none"
    assert not path.exists()


def test_a_newer_code_replaces_the_older_one() -> None:
    _arm()
    _arm(code="0123456789AB")
    assert admin_reset.claim(SHOWN, PC_SRC) == "wrong"
    assert admin_reset.claim("0123456789AB", PC_SRC) == "ok"


def _race(typed: list[str]) -> list[str]:
    out: list[str] = []
    gate = threading.Barrier(len(typed))

    def one(value: str) -> None:
        gate.wait()
        out.append(admin_reset.claim(value, PC_SRC))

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
    assert not contents.home_skipped("admin-reset-notice.json")   # the history is kept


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
])
def test_the_server_gate_refuses(monkeypatch, peer, headers) -> None:
    _host(monkeypatch, "linux")
    assert not auth_api.reset_caller_ok(_request(peer, headers), SERVER_SRC)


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
@pytest.mark.parametrize("kind, source, peer, base", [
    ("wsl", PC_SRC, "127.0.0.1", PC_ORIGIN),
    ("linux", SERVER_SRC, "192.168.1.30", LAN_ORIGIN),
])
async def test_a_reset_end_to_end(_db, monkeypatch, caplog, kind, source, peer, base) -> None:
    _host(monkeypatch, kind)
    caplog.set_level(logging.DEBUG)
    async with _client(peer, base) as c:
        old = await _claim_house(c)
        async with admin_auth.session_scope() as s:
            await admin_auth.issue_phone_grant(s, "phone-1", "a phone")
        token_before = await _household_token()
        claimed_at = await _one("SELECT created_at FROM admin_auth")
        _arm(source)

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
    assert await admin_reset.arm(admin_reset.code_sha256(CODE), PC_SRC) == "not_set_up"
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
    assert admin_reset.notice(None)["resets"] == []


@requires_db
@pytest.mark.asyncio
async def test_no_notice_no_reset(_db, monkeypatch) -> None:
    _host(monkeypatch, "wsl")

    def _full_disk(source):
        raise OSError("no space")

    async with _client() as c:
        await _claim_house(c)
        password_before = await _one("SELECT password_hash FROM admin_auth")
        monkeypatch.setattr(admin_reset, "add_notice", _full_disk)
        _arm()
        assert (await c.post("/api/auth/reset", json=_reset_body())).status_code == 500
    assert await _one("SELECT password_hash FROM admin_auth") == password_before


# ─── the household notice ─────────────────────────────────────────────────


def test_one_person_s_dismissal_hides_it_from_nobody_else() -> None:
    at = admin_reset.add_notice(PC_SRC)
    assert admin_reset.notice("person:1")["show"] == at
    assert admin_reset.dismiss("person:1", at)
    mine, theirs = admin_reset.notice("person:1"), admin_reset.notice("person:2")
    assert mine["show"] is None and theirs["show"] == at and admin_reset.notice(None)["show"] == at
    # Dismissing removes no history.
    assert [r["at"] for r in mine["resets"]] == [at]
    assert not admin_reset.dismiss("person:2", "not-a-reset")


def test_a_second_reset_is_shown_again_and_history_is_kept() -> None:
    first = admin_reset.add_notice(PC_SRC)
    admin_reset.dismiss("person:1", first)
    stamps = [first] + [admin_reset.add_notice(SERVER_SRC) for _ in range(6)]
    got = admin_reset.notice("person:1")
    assert got["show"] == stamps[-1]
    assert [r["at"] for r in got["resets"]] == list(reversed(stamps))[:admin_reset.NOTICE_KEEP]


def test_the_notice_is_up_for_seven_days() -> None:
    from datetime import datetime, timedelta, timezone

    at = admin_reset.add_notice(PC_SRC)
    now = datetime.now(timezone.utc)
    assert admin_reset.notice(None, now + timedelta(days=6, hours=23))["show"] == at
    later = admin_reset.notice(None, now + timedelta(days=7, minutes=1))
    assert later["show"] is None and later["resets"]


def test_there_is_no_way_to_clear_it_for_everyone() -> None:
    paths = {r.path for r in auth_api.router.routes if "reset-notice" in r.path}
    assert paths == {"/api/auth/reset-notice", "/api/auth/reset-notice/dismiss"}
    assert not [r for r in auth_api.router.routes
                if "reset-notice" in r.path and "DELETE" in r.methods]


@requires_db
@pytest.mark.asyncio
async def test_the_notice_routes_keep_a_dismissal_per_person(_db, monkeypatch) -> None:
    async def _device(s, request):
        name = request.headers.get("x-test-device")
        return (name, False) if name else None

    async def _person(s, device_id):
        return {"ann-phone": 1, "ann-laptop": 1, "bo-phone": 2}.get(device_id)

    monkeypatch.setattr(chat_access, "request_device", _device)
    monkeypatch.setattr(admin_reset, "device_person", _person)
    at = admin_reset.add_notice(PC_SRC)
    async with _client() as c:
        admin = bearer(await _claim_house(c))

        async def shown(device: str | None) -> str | None:
            extra = {"X-Test-Device": device} if device else {}
            return (await c.get("/api/auth/reset-notice", headers={**admin, **extra})).json()["show"]

        async def dismiss(device: str | None, stamp: str):
            extra = {"X-Test-Device": device} if device else {}
            return await c.post("/api/auth/reset-notice/dismiss", json={"reset": stamp},
                                headers={**admin, **extra})

        assert (await dismiss("ann-phone", at)).json() == {"ok": True, "stored": True}
        assert await shown("ann-phone") is None and await shown("ann-laptop") is None
        assert await shown("bo-phone") == at and await shown("guest-screen") == at
        assert (await dismiss(None, at)).json() == {"ok": True, "stored": False}
        assert await shown(None) == at
        assert (await dismiss("bo-phone", "nope")).status_code == 404
    # Not without a credential.
    async with _client() as c:
        assert (await c.get("/api/auth/reset-notice")).status_code == 401
        assert (await c.post("/api/auth/reset-notice/dismiss", json={"reset": at})).status_code == 401


# ─── `arm` (DomovoiHost) ──────────────────────────────────────────────────


def _stdin(monkeypatch, value: str) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO(value))


def test_arm_takes_the_hash_on_stdin_and_says_one_word(monkeypatch, capsys) -> None:
    async def _armed(code_hash, source):
        assert (code_hash, source) == (admin_reset.code_sha256(CODE), PC_SRC)
        return "armed"

    monkeypatch.setattr(admin_reset, "arm", _armed)
    _stdin(monkeypatch, admin_reset.code_sha256(CODE) + "\n")
    assert admin_reset.main(["arm"]) == 0
    assert capsys.readouterr().out == "armed\n"


def test_arm_says_error_not_not_set_up_when_the_database_fails(monkeypatch, capsys) -> None:
    async def _down(code_hash, source):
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
