"""TURN-18 (F-V019), the satellite's half: a short reply's response_end —
and its `pi_action` — arrives before the reply's first word plays. A
barge-in over the reply after that drains the speaker exactly as the end
of playback does, so the action thread must notice the barge-in and not
run ("fix the wifi", talked over, must not reassociate)."""

from __future__ import annotations

import threading
import types

from satellite.tests._client_import import import_client

client = import_client()


def _sat(barges: int = 0) -> types.SimpleNamespace:
    ran: list[str] = []
    idle = threading.Event()
    idle.set()
    return types.SimpleNamespace(
        _playback_idle=idle,
        _barge_count=barges,
        _reassociate_wifi=lambda: ran.append("wifi"),
        _apply_voice_switch=lambda arg: ran.append(f"voice:{arg}"),
        _restart_service=lambda: ran.append("restart"),
        ran=ran,
    )


def test_action_runs_when_nobody_barged() -> None:
    sat = _sat(barges=2)
    client.Satellite._deferred_pi_action(sat, "reassociate_wifi", None, 2)
    assert sat.ran == ["wifi"]


def test_action_dropped_after_a_barge_in() -> None:
    sat = _sat(barges=2)
    client.Satellite._note_barge(sat)
    client.Satellite._deferred_pi_action(sat, "reassociate_wifi", None, 2)
    client.Satellite._deferred_pi_action(sat, "set_voice", "sam", 2)
    assert sat.ran == []


def test_restart_frame_path_unchanged() -> None:
    """The `restart` frame (and the held-restart path) pass no count."""
    sat = _sat(barges=5)
    client.Satellite._deferred_pi_action(sat, "restart", None)
    assert sat.ran == ["restart"]
