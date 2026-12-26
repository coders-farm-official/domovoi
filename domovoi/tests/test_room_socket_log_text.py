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
