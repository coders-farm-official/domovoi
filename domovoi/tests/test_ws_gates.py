"""What the core's WebSocket UPGRADES require before anything exists
(CORE-2, CORE-8).

An HTTP gate can answer late — the handler has done nothing yet when the
dependency raises. A WebSocket gate cannot: by the time a session object
exists it has already registered itself, and on ``/v1/dropin`` that
registration IS the call. So both checks run in the route function,
before any session is constructed, and the assertions here are as much
about what did NOT happen (``active_dropins`` untouched, the room never
disturbed) as about the close code.

DB-FREE. The auth primitives are faked with the B0 kit
(``install_fake_db``), and the socket is a real Starlette ``WebSocket``
over a scripted ASGI scope — so ``headers``, ``cookies`` and
``query_params`` behave exactly as they do in production, including the
``?token=`` fallback a browser needs.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from starlette.websockets import WebSocket

from domovoi import admin_auth, kids_room
from domovoi.main import phone_dropin, stream
from domovoi.tests.auth_testkit import HEADER, install_fake_db

ADMIN_TOKEN = "admin-token"
DEVICE_TOKEN = "household-token"


@pytest.fixture(autouse=True)
def not_a_kids_room(monkeypatch):
    """The drop-in's kids'-room check reads the database, and counts a
    database that can't answer as yes. Unfaked it made this "DB-free" file
    wait on a real connection (and fail without one); test_kids_room.py is
    where the check itself is tested."""
    async def no(_room_id):
        return False

    monkeypatch.setattr(kids_room, "is_kids_room", no)


# ─── A scripted WS upgrade ────────────────────────────────────────────────


def make_app_state() -> SimpleNamespace:
    """The app.state surface the drop-in route and session read."""
    return SimpleNamespace(
        state=SimpleNamespace(
            active_sessions={},
            satellite_full_duplex={},
            active_dropins={},
            pending_dropins={},
            dropin_lock=asyncio.Lock(),
            resumable_music={},
            pending_music_start={},
        )
    )


class Upgrade:
    """One WebSocket upgrade, driven far enough to be accepted or refused.

    Wraps a real ``starlette.websockets.WebSocket`` so the route sees the
    genuine header/cookie/query-param parsing, and records what the server
    sent back (accept, frames, close code).
    """

    def __init__(
        self,
        *,
        headers: dict[str, str] | None = None,
        query: str = "",
        app: SimpleNamespace | None = None,
        client_host: str = "192.168.1.50",
    ) -> None:
        raw = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
        scope = {
            "type": "websocket",
            "path": "/v1/dropin/kitchen",
            "headers": raw,
            "query_string": query.encode(),
            "client": (client_host, 51515),
            "app": app if app is not None else make_app_state(),
        }
        self.sent: list[dict] = []
        self._inbox: asyncio.Queue = asyncio.Queue()
        self._inbox.put_nowait({"type": "websocket.connect"})
        self.ws = WebSocket(scope, receive=self._inbox.get, send=self._send)

    async def _send(self, message: dict) -> None:
        self.sent.append(message)

    # ── what happened ────────────────────────────────────────────────────
    @property
    def accepted(self) -> bool:
        return any(m["type"] == "websocket.accept" for m in self.sent)

    @property
    def close_code(self) -> int | None:
        for m in self.sent:
            if m["type"] == "websocket.close":
                return m.get("code")
        return None

    def frames(self) -> list[dict]:
        out = []
        for m in self.sent:
            if m["type"] == "websocket.send" and m.get("text"):
                try:
                    out.append(json.loads(m["text"]))
                except ValueError:
                    pass
        return out

    def error_code(self) -> str | None:
        for f in self.frames():
            if f.get("type") == "error":
                return f.get("code")
        return None

    def disconnect(self) -> None:
        self._inbox.put_nowait({"type": "websocket.disconnect", "code": 1000})


def device(token: str = DEVICE_TOKEN) -> dict[str, str]:
    return {HEADER: token}


# ─── CORE-2: the drop-in upgrade is on the device tier ────────────────────


async def _dropin(up: Upgrade) -> None:
    """Run the real route function to completion."""
    up.disconnect()  # so a session that DOES start ends immediately
    await asyncio.wait_for(phone_dropin(up.ws, "kitchen"), timeout=5)


def _refused(up: Upgrade) -> bool:
    return up.close_code == 1008 and up.error_code() == "unauthorized"


async def test_dropin_upgrade_without_a_token_is_closed_1008(monkeypatch):
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN_TOKEN},
                    device_token=DEVICE_TOKEN)
    up = Upgrade()
    await _dropin(up)
    assert _refused(up)


async def test_a_refused_upgrade_leaves_the_registries_untouched(monkeypatch):
    """The point of gating the UPGRADE: a refusal must not register the
    caller, mark it full-duplex, or let the target room notice at all."""
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN_TOKEN},
                    device_token=DEVICE_TOKEN)
    app = make_app_state()
    pi = SimpleNamespace(room_id="kitchen", dropin_peer=None, sent=[])
    app.state.active_sessions["kitchen"] = pi
    app.state.satellite_full_duplex["kitchen"] = True

    up = Upgrade(app=app)
    await _dropin(up)

    assert _refused(up)
    assert app.state.active_dropins == {}
    assert app.state.pending_dropins == {}
    assert set(app.state.satellite_full_duplex) == {"kitchen"}
    assert pi.dropin_peer is None


async def test_dropin_upgrade_with_a_stale_token_is_closed_1008(monkeypatch):
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN_TOKEN},
                    device_token=DEVICE_TOKEN)
    up = Upgrade(headers=device("a-token-that-was-rotated-away"))
    await _dropin(up)
    assert _refused(up)


async def test_dropin_upgrade_with_the_cookie_alone_is_closed_1008(monkeypatch):
    """The dashboard cookie renders GET state; it never opens a mic."""
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN_TOKEN},
                    device_token=DEVICE_TOKEN)
    up = Upgrade(headers={"cookie": f"{admin_auth.COOKIE_NAME}={ADMIN_TOKEN}"})
    await _dropin(up)
    assert _refused(up)


@pytest.mark.parametrize(
    ("label", "headers", "query"),
    [
        ("device-token header", device(), ""),
        ("token query param", {}, f"token={DEVICE_TOKEN}"),
        ("admin bearer", {"authorization": f"Bearer {ADMIN_TOKEN}"}, ""),
    ],
)
async def test_dropin_upgrade_with_a_household_credential_proceeds(
    monkeypatch, label, headers, query
):
    """Past the gate the session runs and answers on its own terms — the
    target room is offline here, so ``target_offline`` (not
    ``unauthorized``) is proof the credential was accepted."""
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN_TOKEN},
                    device_token=DEVICE_TOKEN)
    up = Upgrade(headers=headers, query=query)
    await _dropin(up)
    assert up.accepted
    assert up.error_code() == "target_offline", label


@pytest.mark.parametrize(
    ("label", "headers", "query"),
    [
        ("nothing at all", {}, ""),
        ("device-token header", device(), ""),
        ("token query param", {}, f"token={DEVICE_TOKEN}"),
    ],
)
async def test_dropin_upgrade_is_closed_before_setup(monkeypatch, label, headers, query):
    """CORE-14: the pre-setup grace keeps the daily surface working on a
    fresh box (and after --reset-admin), but a room's live microphone is
    not part of it. Closed 1008 with ``setup_required`` — the socket form
    of the security tier's 501 — whatever is presented, and nothing is
    registered: the target room is online and full duplex here, and never
    hears of it."""
    install_fake_db(monkeypatch, admin=False, device_token=DEVICE_TOKEN)
    app = make_app_state()
    pi = SimpleNamespace(room_id="kitchen", dropin_peer=None, sent=[])
    app.state.active_sessions["kitchen"] = pi
    app.state.satellite_full_duplex["kitchen"] = True

    up = Upgrade(headers=headers, query=query, app=app)
    await _dropin(up)

    assert up.close_code == 1008, label
    assert up.error_code() == "setup_required", label
    assert app.state.active_dropins == {} and app.state.pending_dropins == {}
    assert pi.dropin_peer is None


async def test_dropin_upgrade_opens_once_setup_is_done(monkeypatch):
    """The same household token is accepted the moment an admin exists."""
    state = install_fake_db(monkeypatch, admin=False, sessions={ADMIN_TOKEN},
                            device_token=DEVICE_TOKEN)
    up = Upgrade(headers=device())
    await _dropin(up)
    assert up.error_code() == "setup_required"
    state.admin = True
    up = Upgrade(headers=device())
    await _dropin(up)
    assert up.accepted and up.error_code() == "target_offline"


async def test_the_query_param_token_is_validated_not_just_present(monkeypatch):
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN_TOKEN},
                    device_token=DEVICE_TOKEN)
    up = Upgrade(query="token=not-the-household-token")
    await _dropin(up)
    assert _refused(up)


# ─── The classifier behind the gate ───────────────────────────────────────


def _conn(headers: dict[str, str] | None = None, query: str = "") -> WebSocket:
    return Upgrade(headers=headers, query=query).ws


async def test_check_device_websocket_prefers_the_header(monkeypatch):
    """A client that can set headers is never downgraded to the query
    string — which also means a stale ?token= alongside a good header
    cannot lock it out."""
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN_TOKEN},
                    device_token=DEVICE_TOKEN)
    ws = _conn(headers=device(), query="token=stale")
    assert admin_auth.device_token_from_websocket(ws) == DEVICE_TOKEN
    assert await admin_auth.check_device_websocket(ws) == "ok"


async def test_check_device_websocket_result_vocabulary(monkeypatch):
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN_TOKEN},
                    device_token=DEVICE_TOKEN)
    assert await admin_auth.check_device_websocket(_conn(device())) == "ok"
    assert await admin_auth.check_device_websocket(
        _conn(query="token=" + DEVICE_TOKEN)
    ) == "ok"
    assert await admin_auth.check_device_websocket(
        _conn({"authorization": f"Bearer {ADMIN_TOKEN}"})
    ) == "admin"
    assert await admin_auth.check_device_websocket(_conn(device("stale"))) == "invalid"
    assert await admin_auth.check_device_websocket(_conn()) == "no-auth"


async def test_http_requests_still_refuse_a_query_string_token(monkeypatch):
    """``?token=`` is a WebSocket-only affordance: a query string lands in
    access logs and Referer headers, and every HTTP client can set the
    header instead."""
    from domovoi.tests.auth_testkit import make_request

    install_fake_db(monkeypatch, admin=True, sessions={ADMIN_TOKEN},
                    device_token=DEVICE_TOKEN)
    request = make_request()
    request.scope["query_string"] = f"token={DEVICE_TOKEN}".encode()
    assert await admin_auth.check_device_request(request) == "no-auth"


# ─── /v1/stream keeps its own front door ──────────────────────────────────


async def test_stream_upgrade_is_not_device_gated(monkeypatch):
    """The satellite socket authenticates with its PAIRING token in the
    hello frame (V002), not the household token — gating the upgrade too
    would lock out every already-provisioned Pi. Guard that this stayed
    the case: an upgrade with no household credential must reach the
    hello gate, which closes it 1008 for a MISSING HELLO, not for a
    missing token.
    """
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN_TOKEN},
                    device_token=DEVICE_TOKEN)
    up = Upgrade()
    up.disconnect()
    await asyncio.wait_for(stream(up.ws, "kitchen"), timeout=5)
    assert up.accepted
    assert up.error_code() != "unauthorized"


# ─── CORE-8: Origin on both upgrades ──────────────────────────────────────
#
# The same-origin policy does not apply to WebSocket upgrades: any page,
# anywhere, may open one to any host it can reach. `Origin` is the only
# thing that says which page did — so it is the whole check, and it has to
# be made before a session exists on either route.


def _cross_origin(up: Upgrade) -> bool:
    return up.close_code == 1008 and up.error_code() == "cross_origin"


@pytest.mark.parametrize("origin", ["https://attacker.example", "null"])
async def test_dropin_upgrade_from_a_foreign_origin_is_refused(monkeypatch, origin):
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN_TOKEN},
                    device_token=DEVICE_TOKEN)
    app = make_app_state()
    # Even WITH a valid household token: a page that stole it still may
    # not open the socket from off-LAN.
    up = Upgrade(headers={**device(), "origin": origin}, app=app)
    await _dropin(up)
    assert _cross_origin(up)
    assert app.state.active_dropins == {}


@pytest.mark.parametrize("origin", ["https://attacker.example", "null"])
async def test_stream_upgrade_from_a_foreign_origin_is_refused(monkeypatch, origin):
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN_TOKEN},
                    device_token=DEVICE_TOKEN)
    app = make_app_state()
    up = Upgrade(headers={"origin": origin}, app=app)
    up.disconnect()
    await asyncio.wait_for(stream(up.ws, "kitchen"), timeout=5)
    assert _cross_origin(up)
    assert app.state.active_sessions == {}


@pytest.mark.parametrize(
    "origin", ["http://192.168.1.20:6369", "http://localhost:6369", "https://domovoi.local"]
)
async def test_lan_origins_reach_the_next_gate(monkeypatch, origin):
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN_TOKEN},
                    device_token=DEVICE_TOKEN)
    up = Upgrade(headers={**device(), "origin": origin})
    await _dropin(up)
    assert up.error_code() == "target_offline"


async def test_an_absent_origin_passes_on_both_routes(monkeypatch):
    """Satellites send no Origin. If this ever fails, every Pi in the
    house is off the air."""
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN_TOKEN},
                    device_token=DEVICE_TOKEN)

    up = Upgrade(headers=device())
    await _dropin(up)
    assert up.error_code() == "target_offline"

    up = Upgrade()
    up.disconnect()
    await asyncio.wait_for(stream(up.ws, "kitchen"), timeout=5)
    assert up.accepted
    assert up.error_code() != "cross_origin"


async def test_the_origin_check_runs_before_the_token_check(monkeypatch):
    """Order matters for what the refusal TELLS a caller: a page that
    should not be talking to us at all learns nothing about whether the
    token it presented was any good."""
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN_TOKEN},
                    device_token=DEVICE_TOKEN)
    up = Upgrade(headers={"origin": "https://attacker.example"})
    await _dropin(up)
    assert up.error_code() == "cross_origin"


# ─── CORE-44: an open drop-in is re-checked like a plugin socket ──────────


@pytest.fixture
def open_call(monkeypatch):
    """A drop-in whose call stays open (carrying audio) until the socket
    goes: the real route and gate, a session that only pumps."""
    from domovoi import phone_dropin as pd

    monkeypatch.setattr(admin_auth, "LIVE_MIC_RECHECK_SEC", 0.02)
    calls = {"ended": False, "frames": 0, "rechecks": 0}
    real_still = admin_auth.device_websocket_still_admitted

    async def still(ws, admitted):
        ok = await real_still(ws, admitted)
        calls["rechecks"] += 1
        return ok

    monkeypatch.setattr(admin_auth, "device_websocket_still_admitted", still)

    async def run(self) -> None:
        await self.ws.accept()
        try:
            while True:
                msg = await self.ws.receive()
                if msg.get("type") == "websocket.disconnect":
                    return
                calls["frames"] += 1
        finally:
            calls["ended"] = True

    monkeypatch.setattr(pd.PhoneDropinSession, "run", run)
    return calls


async def _until(condition, task: asyncio.Future) -> None:
    """Wait for ``condition`` (never a fixed sleep: a loaded runner can take
    longer than any). Fails at once if the call ends first."""
    async with asyncio.timeout(10):
        while not condition():
            assert not task.done(), "the call ended early"
            await asyncio.sleep(0.005)


@pytest.mark.parametrize(
    ("label", "headers", "revoke"),
    [
        ("household token rotated (a lost phone)", device(),
         lambda st: setattr(st, "device_token", "the-new-household-token")),
        ("admin signed out / idled out", {"authorization": f"Bearer {ADMIN_TOKEN}"},
         lambda st: st.sessions.discard(ADMIN_TOKEN)),
    ],
)
async def test_an_open_dropin_ends_when_its_credential_goes(monkeypatch, open_call, label, headers, revoke):
    """The card's proof of concept: open /v1/dropin/kitchen, rotate the
    household token (or end the admin session), and the room's microphone
    must not keep flowing. Closed 1008 within a recheck."""
    state = install_fake_db(monkeypatch, admin=True, sessions={ADMIN_TOKEN},
                            device_token=DEVICE_TOKEN)
    up = Upgrade(headers=headers)
    task = asyncio.ensure_future(phone_dropin(up.ws, "kitchen"))
    await _until(lambda: up.accepted and open_call["rechecks"] >= 3, task)
    assert not open_call["ended"], label      # several rechecks: still open
    up._inbox.put_nowait({"type": "websocket.receive", "bytes": b"\0" * 320})
    await _until(lambda: open_call["frames"] == 1, task)
    revoke(state)
    await asyncio.wait_for(task, timeout=10)
    assert up.close_code == 1008, label
    assert open_call["ended"], label


async def test_an_open_dropin_ends_when_the_credential_can_not_be_checked(monkeypatch, open_call):
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN_TOKEN}, device_token=DEVICE_TOKEN)
    up = Upgrade(headers=device())
    task = asyncio.ensure_future(phone_dropin(up.ws, "kitchen"))
    await _until(lambda: up.accepted and open_call["rechecks"] >= 1, task)

    async def down(*_a, **_k):
        raise OSError("database down")

    monkeypatch.setattr(admin_auth, "validate_device_token", down)
    await asyncio.wait_for(task, timeout=10)
    assert up.close_code == 1011 and open_call["ended"]


async def test_a_dropin_that_hangs_up_stops_its_recheck(monkeypatch, open_call):
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN_TOKEN}, device_token=DEVICE_TOKEN)
    up = Upgrade(headers=device())
    task = asyncio.ensure_future(phone_dropin(up.ws, "kitchen"))
    await _until(lambda: up.accepted and open_call["rechecks"] >= 1, task)
    up.disconnect()
    await asyncio.wait_for(task, timeout=10)
    assert open_call["ended"] and up.close_code is None


# ─── phone_id on the drop-in socket ───────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("phone_id", ["x" * 65, "a%20b", "a%0Ab", "%2E%2E"])
async def test_dropin_refuses_a_phone_id_that_is_not_a_device_id(monkeypatch, phone_id):
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN_TOKEN},
                    device_token=DEVICE_TOKEN)
    up = Upgrade(headers=device(), query=f"phone_id={phone_id}")
    await _dropin(up)
    assert up.close_code == 1008 and up.error_code() == "bad_phone_id"


@pytest.mark.asyncio
async def test_dropin_refuses_a_phone_id_that_names_a_connected_room(monkeypatch):
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN_TOKEN},
                    device_token=DEVICE_TOKEN)
    app = make_app_state()
    app.state.active_sessions["phone-anon-hall"] = SimpleNamespace(room_id="phone-anon-hall")
    up = Upgrade(headers=device(), query="phone_id=hall", app=app)
    await _dropin(up)
    assert up.close_code == 1008 and up.error_code() == "bad_phone_id"
    assert app.state.active_dropins == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["", "phone_id=android-1a2b", "phone_id=ios-4F2A.x:1"])
async def test_dropin_takes_an_app_device_id(monkeypatch, query):
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN_TOKEN},
                    device_token=DEVICE_TOKEN)
    up = Upgrade(headers=device(), query=query)
    await _dropin(up)
    assert up.accepted and up.error_code() == "target_offline"
