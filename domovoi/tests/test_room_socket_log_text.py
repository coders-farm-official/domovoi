"""Room sockets refused before anything proved who asked: no warning carries
a word the caller chose (domovoi/untrusted_text.py)."""

from __future__ import annotations

import logging

import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from domovoi.main import app as core_app

CHOSEN = "call-5550100-now"


def _warnings(caplog) -> str:
    return "\n".join(r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING)


@pytest.mark.parametrize(("path", "frame"), [
    (f"/v1/stream/{CHOSEN}", '{"type": "' + CHOSEN + '"}'),
    (f"/v1/stream/{CHOSEN}", '{"type": "hello", "satellite_id": "' + CHOSEN + '-2"}'),
    (f"/v1/room-audio/{CHOSEN}", '{"type": "' + CHOSEN + '"}'),
])
def test_a_first_frame_names_nothing_in_a_warning(path, frame, caplog) -> None:
    caplog.set_level(logging.WARNING)
    with TestClient(core_app).websocket_connect(path) as ws:
        ws.send_text(frame)
        with pytest.raises(WebSocketDisconnect):
            for _ in range(3):
                ws.receive_text()
    assert _warnings(caplog), "the refusal is still said"
    assert CHOSEN not in _warnings(caplog)


@pytest.mark.parametrize("path", [f"/v1/dropin/{CHOSEN}%20x", f"/v1/stream/{CHOSEN}%0Ax"])
def test_a_refused_upgrade_names_nothing_in_a_warning(path, caplog) -> None:
    caplog.set_level(logging.WARNING)
    with TestClient(core_app).websocket_connect(path) as ws:
        ws.receive_text()
    assert "ws upgrade refused" in _warnings(caplog)
    assert CHOSEN not in _warnings(caplog)


def test_a_first_hellos_free_fields_are_cut_to_what_they_are() -> None:
    from domovoi import streaming

    assert streaming._shown_mac("b8:27:eb:12:34:56") == "b8:27:eb:12:34:56"
    assert streaming._shown_mac("call " + CHOSEN) is None
    assert streaming._shown_mac(7) is None
    assert streaming._shown_sat_type("voice") == "voice"
    assert streaming._shown_sat_type("Call 555-0100!") == "voice"


HALF = "\ud800key"      # what {"pairing_token": "\\ud800key"} decodes to


def test_half_a_surrogate_pair_is_hashed_not_raised() -> None:
    from domovoi import admin_auth

    assert admin_auth.token_sha256(HALF) != admin_auth.token_sha256("key")


@pytest.mark.parametrize(("strict", "connected", "accepted"), [
    (True, False, False),
    (False, False, True),      # the lenient house's fallback, as before
    (False, True, False),      # but never in a connected satellite's place
])
async def test_a_check_that_cannot_run_never_takes_a_connected_satellites_place(
    monkeypatch, strict, connected, accepted,
) -> None:
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    from domovoi import streaming

    @asynccontextmanager
    async def broken():
        raise OSError("the database did not answer")
        yield

    async def send(_msg):
        return None

    async def read_names():
        return None

    monkeypatch.setattr(streaming, "session_scope", broken)
    monkeypatch.setattr(streaming.settings, "satellite_pairing_strict", strict)
    live = {"attic": object()} if connected else {}
    app = SimpleNamespace(state=SimpleNamespace(active_satellites=live))
    me = SimpleNamespace(
        ws=SimpleNamespace(scope={}, app=app), satellite_id="attic", token_authenticated=False,
        _safe_send_text=send, _read_names=read_names, _named=lambda: "attic")
    assert await streaming.StreamSession._validate_pairing(me, {"pairing_token": "k"}) is accepted
    assert me.token_authenticated is False
