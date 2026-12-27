"""A muted microphone is never opened for someone else (domovoi/mic_state.py):
refused in words, ended when muted mid-call, a person's call told."""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from domovoi import dropin_common, mic_state, phone_dropin

KITCHEN, OFFICE = "kitchen", "office"


class _Sat:
    """What mic_state touches of a session."""

    def __init__(self, app: Any, sid: str, room: str, *, aec: bool = True) -> None:
        self.ws = SimpleNamespace(app=app)
        self.satellite_id, self.room_id = sid, room
        self.dropin_peer: Any = None
        self.ended: list[dict] = []
        self.lines: list[str] = []
        app.state.active_satellites[sid] = self
        app.state.active_sessions.setdefault(room, self)
        app.state.satellite_full_duplex[sid] = aec

    async def _end_dropin(self, **kw: Any) -> None:
        self.ended.append(kw)
        self.dropin_peer = None

    async def say_call_line(self, text: str) -> None:
        self.lines.append(text)


class _Phone:
    def __init__(self, **marks: Any) -> None:
        self.frames: list[dict] = []
        self.audio: list[bytes] = []
        self.__dict__.update(marks)
        self.ws = SimpleNamespace(send_bytes=self._bytes)

    async def _bytes(self, data: bytes) -> None:
        self.audio.append(data)

    async def _safe_send_text(self, frame: dict) -> None:
        self.frames.append(frame)


def _app() -> Any:
    return SimpleNamespace(state=SimpleNamespace(
        active_sessions={}, active_satellites={}, satellite_full_duplex={},
        active_dropins={}, calls_ringing={}))


async def test_the_words_say_what_is_true() -> None:
    app = _app()
    one = _Sat(app, "k1", KITCHEN)
    assert mic_state.refusal(app, KITCHEN) is None
    await mic_state.heard(one, True)
    assert mic_state.refusal(app, KITCHEN) == mic_state.ONE
    two = _Sat(app, "k2", KITCHEN)
    # Another microphone that can take the call: it is the one used.
    assert mic_state.refusal(app, KITCHEN) is None
    assert mic_state.target_for(app, KITCHEN) is two
    await mic_state.heard(two, True)
    assert mic_state.refusal(app, KITCHEN) == mic_state.ALL
    await mic_state.heard(two, False)
    app.state.satellite_full_duplex["k2"] = False       # no echo cancellation
    assert mic_state.refusal(app, KITCHEN) == mic_state.ONLY


async def test_a_reconnect_keeps_what_was_last_known(monkeypatch) -> None:
    app = _app()
    await mic_state.heard(_Sat(app, "k1", KITCHEN), True)
    again = _Sat(app, "k1", KITCHEN)
    await mic_state.recall(again)                       # known: nothing is read
    assert mic_state.is_muted(again)


@pytest.mark.parametrize("expected", [False, True, None])
async def test_after_a_restart_the_last_health_sample_is_read(monkeypatch, expected) -> None:
    from contextlib import asynccontextmanager

    from domovoi.db import repositories, session

    class _Repo:
        def __init__(self, _s: Any) -> None:
            pass

        async def latest(self, _sid: str) -> dict:
            return {"sample": {} if expected is None else {"mic_expected": expected}}

    @asynccontextmanager
    async def scope():
        yield None

    monkeypatch.setattr(repositories, "SatelliteHealthRepository", _Repo)
    monkeypatch.setattr(session, "session_scope", scope)
    sat = _Sat(_app(), "k1", KITCHEN)
    await mic_state.recall(sat)
    assert mic_state.is_muted(sat) is (expected is False)


async def test_every_way_in_refuses_a_muted_room() -> None:
    app = _app()
    _Sat(app, "o1", OFFICE)
    kitchen = _Sat(app, "k1", KITCHEN)
    await mic_state.heard(kitchen, True)
    assert dropin_common.dropin_feasibility(app, OFFICE, KITCHEN) == mic_state.CODE
    # Room to room opens both: muted on the asking side refuses too.
    assert dropin_common.dropin_feasibility(app, KITCHEN, OFFICE) == "initiator_muted"
    assert phone_dropin.phone_dropin_feasibility(app, "phone-1", KITCHEN) == mic_state.CODE


@pytest.mark.parametrize("who", ["listen_in", "drop_in", "room"])
async def test_a_mute_ends_a_drop_in_and_says_why(who) -> None:
    app = _app()
    kitchen = _Sat(app, "k1", KITCHEN)
    if who == "room":
        peer: Any = _Sat(app, "o1", OFFICE)
    else:
        peer = _Phone(kids_listen=who == "listen_in")
    kitchen.dropin_peer = peer
    await mic_state.heard(kitchen, True)
    assert kitchen.ended == [{"ended_by": KITCHEN, "reason": mic_state.CODE}]
    if who == "listen_in":
        assert peer.frames == [{"type": "listen_stopped", "code": mic_state.CODE,
                                "detail": mic_state.ONE}]
    if who == "room":
        assert peer.lines == ["The kitchen's microphone was muted, so the call ended."]


async def test_a_call_a_person_answered_stays_up_and_is_told(monkeypatch) -> None:
    from domovoi import streaming

    async def spoken(_session: Any, _text: str) -> bytes:
        return b"\x01\x00" * 160

    monkeypatch.setattr(streaming, "spoken_call_audio", spoken)
    app = _app()
    kitchen = _Sat(app, "k1", KITCHEN)
    phone = _Phone(person_call=True)
    kitchen.dropin_peer = phone
    await mic_state.heard(kitchen, True)
    await mic_state.heard(kitchen, False)
    assert kitchen.ended == [] and kitchen.dropin_peer is phone
    assert [(f["type"], f["muted"]) for f in phone.frames] == [("peer_mic", True), ("peer_mic", False)]
    assert phone.audio == [b"\x01\x00" * 160]
