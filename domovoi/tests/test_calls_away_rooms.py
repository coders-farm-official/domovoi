"""Calls from away: the rooms ``call.listen``'s answer names, and the
"Calls from away: on/off because ..." line an admin reads.

Pinned: the list is on the away link only, to a member's own phone; only
online rooms with echo cancelling, never a kids' room; a room that asks
first is listed (the call asks it); ids and names only, at most 32; left out
when nothing could carry the sound or the rooms can't be checked. The admin
line names the first thing in the way, needs no enrolled phone, is on the
admin tier on both hops, and carries no address.
"""

from __future__ import annotations

import json
import re
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from domovoi import admin_auth, calls, calls_away, calls_store, kids_room
from domovoi.config import settings
from domovoi.friend_houses import direct_service as ds
from domovoi.tests.conftest import requires_db
from domovoi.tests.test_calls import _fresh, _room  # noqa: F401 — _fresh is autouse
from domovoi.tests.test_calls_away import _away_house, _req, sent  # noqa: F401 — fixture


def _helper(monkeypatch, *, calls_ok=True, bound=True):
    h = SimpleNamespace(calls=calls_ok, bound=bound)
    monkeypatch.setattr(ds, "helper", lambda: h)
    return h


async def _listen(sent, device="dad-phone", *, ring_only=False) -> dict:
    await calls_away.handle(7, 1, device, _req({"op": "call.listen", **({"ring_only": True} if ring_only else {})}),
                            ring_only=ring_only)
    return sent[-1][3]


# ─── The room list ───────────────────────────────────────────────────────


@requires_db
async def test_the_listen_names_only_rooms_this_phone_may_call(db_session, monkeypatch, sent):
    _ids, app = await _away_house(db_session, monkeypatch)
    _helper(monkeypatch)
    kitchen = _room(app, "kitchen")
    office = _room(app, "office")
    _room(app, "nursery")                                   # a kids' room
    _room(app, "garage")
    app.state.satellite_full_duplex["garage"] = False       # no echo cancelling
    app.state.satellite_full_duplex["den"] = True           # offline
    await calls_store.set_asks_first(db_session, "office", True)
    await db_session.commit()
    body = await _listen(sent)
    # Office asks first: listed, and the call into it asks (AwayDropin.away).
    assert body["audio"] is True
    assert body["rooms"] == [{"id": "kitchen", "name": "Kitchen"}, {"id": "office", "name": "Office"}]
    assert await calls_store.asks_first_now("office", away=True) is True
    # Listing disturbs no room.
    for room in (kitchen, office):
        assert room.ws.sent_text == [] and room.ws.sent_bytes == [] and room.said == []
    # The always-on link learns them too (it is what a ringing phone holds).
    assert (await _listen(sent, ring_only=True))["rooms"] == body["rooms"]
    # A kids' room isn't named even to its parent.
    await db_session.execute(text(
        "INSERT INTO away_phones (device_id, device_key_hash, tor_auth_pub, noise_pub) "
        "SELECT device_id, device_key_hash, :t, :n FROM devices WHERE device_id = 'mom-phone'"),
        {"t": "B" * 52, "n": b"m" * 32})
    await db_session.commit()
    assert [r["id"] for r in (await _listen(sent, "mom-phone"))["rooms"]] == ["kitchen", "office"]


@requires_db
async def test_a_room_whose_speaker_cant_cancel_echo_is_neither_listed_nor_called(db_session, monkeypatch, sent):
    """Several satellites: the call opens the speaker's microphone, so its
    own echo cancelling counts, not only that of the room's namesake."""
    _ids, app = await _away_house(db_session, monkeypatch)
    _helper(monkeypatch)
    office = _room(app, "office")
    office.satellite_id = "spare_pi"                         # the speaker
    app.state.satellite_full_duplex["spare_pi"] = False
    assert (await _listen(sent))["rooms"] == []
    await calls_away.handle(7, 2, "dad-phone", _req(
        {"op": "call.start", "room_id": "office", "client_id": "6f1c2b9e-0d4a-4f7e-9c3b-2a1d5e8f7a01"}),
        ring_only=False)
    assert sent[-1][3]["code"] == "room_no_aec"
    app.state.satellite_full_duplex["spare_pi"] = True
    assert [r["id"] for r in (await _listen(sent))["rooms"]] == ["office"]


@requires_db
async def test_no_room_list_for_anyone_who_isnt_a_member(db_session, monkeypatch, sent):
    _ids, app = await _away_house(db_session, monkeypatch)
    _helper(monkeypatch)
    _room(app, "kitchen")
    for device in ("guest-phone", "kitchen-screen"):
        body = await _listen(sent, device)
        assert body["code"] == "not_a_member" and "rooms" not in body
    monkeypatch.setattr(settings, "calls_away_enabled", False, raising=False)
    body = await _listen(sent)
    assert body["code"] == "calls_away_off" and "rooms" not in body


@requires_db
async def test_the_list_is_capped_and_holds_ids_and_names_only(db_session, monkeypatch, sent):
    _ids, app = await _away_house(db_session, monkeypatch)
    _helper(monkeypatch)
    for n in range(40):
        _room(app, f"room{n:02d}")
    long_name = "\U0001F600" * 60                            # 120 UTF-16 units
    await db_session.execute(text("INSERT INTO rooms (room_id, name) VALUES ('room00', :n)"), {"n": long_name})
    await db_session.commit()
    rooms = (await _listen(sent))["rooms"]
    assert len(rooms) == calls_away.MAX_LISTEN_ROOMS == 32
    assert all(set(r) == {"id", "name"} for r in rooms)
    assert all(len(r["name"].encode("utf-16-le")) // 2 <= 64 for r in rooms)
    # By name, so the long one (an emoji) sorts last and is cut: alone, it is clipped.
    app.state.active_sessions = {"room00": app.state.active_sessions["room00"]}
    assert await calls_away.call_rooms(app) == [{"id": "room00", "name": "\U0001F600" * 32}]


@requires_db
async def test_an_empty_list_is_said_and_an_unchecked_one_left_out(db_session, monkeypatch, sent):
    _ids, app = await _away_house(db_session, monkeypatch)
    helper = _helper(monkeypatch)
    _room(app, "nursery")
    assert (await _listen(sent))["rooms"] == []
    _room(app, "kitchen")

    async def broken(*_a, **_k):
        raise RuntimeError("no database")

    # The kids' rooms can't be checked: nothing is offered, the phone keeps
    # what it knew, and the listen itself still works.
    with monkeypatch.context() as m:
        m.setattr(kids_room, "get_kids_room", broken)
        body = await _listen(sent)
    assert body["calls"] == 1 and "rooms" not in body
    # No sound can be carried: no list either.
    helper.calls = False
    body = await _listen(sent)
    assert body["audio"] is False and "rooms" not in body


# ─── Why calls from away are on or off ───────────────────────────────────


@pytest.fixture
def house(monkeypatch):
    """A house where calls from away work, with no database and no phone."""
    from domovoi.away import store as away_store
    from domovoi.db import session

    state = SimpleNamespace(away="on", fast=True)

    @asynccontextmanager
    async def scope():
        yield None

    async def house_state(_s):
        return state.away

    async def load_settings():
        return SimpleNamespace(enabled=state.fast)

    monkeypatch.setattr(session, "session_scope", scope)
    monkeypatch.setattr(away_store, "house_state", house_state)
    monkeypatch.setattr(ds, "load_settings", load_settings)
    monkeypatch.setattr(ds, "is_mac", lambda: False)
    monkeypatch.setattr(ds, "_native_windows", lambda: False)
    monkeypatch.setattr(ds, "_fh_enabled", lambda: True)
    monkeypatch.setitem(ds._STATE, "problem", None)
    monkeypatch.setattr(settings, "dropin_enabled", True, raising=False)
    monkeypatch.setattr(settings, "calls_away_enabled", True, raising=False)
    state.helper = _helper(monkeypatch)
    return state


async def test_on_is_said_with_the_helpers_own_word(house):
    assert await calls_away.admin_status() == {
        "on": True, "reason": None, "detail": "Calls from away are on.",
        "helper": {"running": True, "call_audio": True}}


@pytest.mark.parametrize("reason", sorted(calls_away.OFF_BECAUSE))
async def test_each_reason_is_one_plain_sentence(reason, house, monkeypatch):
    def no_helper():
        monkeypatch.setattr(ds, "helper", lambda: None)

    def broken():
        raise RuntimeError("no database")

    {
        "calls_off": lambda: monkeypatch.setattr(settings, "dropin_enabled", False, raising=False),
        "calls_away_off": lambda: monkeypatch.setattr(settings, "calls_away_enabled", False, raising=False),
        "chat_away_off": lambda: setattr(house, "away", "away_off"),
        "internet_off": lambda: setattr(house, "away", "internet_off"),
        "mac": lambda: (no_helper(), monkeypatch.setattr(ds, "is_mac", lambda: True)),
        "not_linux": lambda: (no_helper(), monkeypatch.setattr(ds, "_native_windows", lambda: True)),
        "friend_houses_off": lambda: (no_helper(), monkeypatch.setattr(ds, "_fh_enabled", lambda: False)),
        "fast_transfer_off": lambda: (no_helper(), setattr(house, "fast", False)),
        "not_installed": lambda: (no_helper(), monkeypatch.setitem(ds._STATE, "problem", "not_installed")),
        "helper_down": no_helper,
        "port_busy": lambda: setattr(house.helper, "bound", False),
        "no_call_audio": lambda: setattr(house.helper, "calls", False),
        "unknown": lambda: (no_helper(), monkeypatch.setattr(ds, "_fh_enabled", broken)),
    }[reason]()
    said = await calls_away.admin_status()
    assert (said["on"], said["reason"]) == (False, reason)
    assert said["detail"].startswith("Calls from away are off because ") and said["detail"].endswith(".")
    assert said["detail"].count(". ") == 0
    # No address, no port number, nothing about a phone.
    assert not re.search(r"\d+\.\d+|[0-9a-f]*:[0-9a-f]*:|\d{4}", json.dumps(said, ensure_ascii=False))
    assert set(said) == {"on", "reason", "detail", "helper"}


async def test_a_helper_without_its_port_carries_no_call(house):
    """What phones are told agrees with the admin's line."""
    assert calls_away.audio_ready() is True
    house.helper.bound = False
    assert calls_away.audio_ready() is False


async def test_the_core_route_is_on_the_admin_tier(monkeypatch):
    from domovoi.main import app as core_app
    from domovoi.tests.auth_testkit import bearer, install_fake_db
    from domovoi.tests.test_core_route_tiers import ADMIN_TOKEN, DEVICE_TOKEN, _gates_for

    assert admin_auth.require_admin_read in _gates_for("GET", "/v1/admin/away/calls")
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN_TOKEN}, device_token=DEVICE_TOKEN)

    async def status():
        return {"on": True}

    monkeypatch.setattr(calls_away, "admin_status", status)
    async with AsyncClient(transport=ASGITransport(app=core_app), base_url="http://core") as c:
        assert (await c.get("/v1/admin/away/calls")).status_code == 401
        device = {admin_auth.DEVICE_TOKEN_HEADER: DEVICE_TOKEN}
        assert (await c.get("/v1/admin/away/calls", headers=device)).status_code == 401
        r = await c.get("/v1/admin/away/calls", headers=bearer(ADMIN_TOKEN))
        assert r.status_code == 200 and r.json() == {"on": True}


async def test_the_web_route_asks_the_core_with_the_admins_own_credentials(monkeypatch):
    from web.backend.api import away
    from web.backend.main import app as web_app
    from domovoi.tests.auth_testkit import bearer, install_fake_db

    install_fake_db(monkeypatch, admin=True, sessions={"admin-token"}, device_token="device-token")
    asked: list[tuple] = []

    async def get_admin(path, **kw):
        asked.append((path, kw["headers"].get("Authorization")))
        return 200, {"on": False, "reason": "fast_transfer_off"}

    monkeypatch.setattr(away, "get_admin", get_admin)
    async with AsyncClient(transport=ASGITransport(app=web_app), base_url="http://web") as c:
        device = {admin_auth.DEVICE_TOKEN_HEADER: "device-token"}
        assert (await c.get("/api/away/calls", headers=device)).status_code == 401
        assert asked == []
        r = await c.get("/api/away/calls", headers=bearer("admin-token"))
        assert r.json() == {"on": False, "reason": "fast_transfer_off"}
    assert asked == [("/v1/admin/away/calls", "Bearer admin-token")]


# ─── The card (Settings → System → Chat from away) ───────────────────────


def _card(data, error=None) -> str:
    import shutil
    import subprocess
    from pathlib import Path

    if shutil.which("node") is None:
        pytest.skip("node not installed")
    root = Path(__file__).resolve().parents[2]
    scenario = {"c": {"file": "web/static/away_chat.jsx", "component": "AwayCallsCard", "props": {"chatOn": True},
                      "apiObject": {"data": data, "error": error}}}
    out = subprocess.run(
        ["node", str(Path(__file__).with_name("jsx_render_harness.js")), str(root), json.dumps(scenario)],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert out.returncode == 0, out.stderr
    return " ".join(e["text"] for e in json.loads(out.stdout)["c"])


def test_the_card_says_the_cores_sentence_and_the_helpers_state():
    why = calls_away.OFF_BECAUSE["fast_transfer_off"]
    said = _card({"on": False, "reason": "fast_transfer_off", "detail": why,
                  "helper": {"running": False, "call_audio": False}})
    assert why in said and "not running" in said
    said = _card({"on": True, "reason": None, "detail": "Calls from away are on.",
                  "helper": {"running": True, "call_audio": True}})
    assert "Calls from away are on." in said and "ready" in said
    assert "couldn’t check" in _card(None, error={"message": "502"})
