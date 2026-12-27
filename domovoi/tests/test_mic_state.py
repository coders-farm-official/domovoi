"""A muted microphone is never opened for someone else (domovoi/mic_state.py):
refused in words, ended when muted mid-call, a person's call told."""
from __future__ import annotations

import asyncio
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


@pytest.mark.parametrize("expected", [False, True, None, "muted", "unmuted"])
async def test_after_a_restart_the_last_health_sample_is_read(monkeypatch, expected) -> None:
    from contextlib import asynccontextmanager

    from domovoi.db import repositories, session

    class _Repo:
        def __init__(self, _s: Any) -> None:
            pass

        async def latest(self, _sid: str) -> dict:
            if isinstance(expected, str):
                return {"sample": {"mic_expected": False, "muted": expected == "muted"}}
            return {"sample": {} if expected is None else {"mic_expected": expected}}

    @asynccontextmanager
    async def scope():
        yield None

    monkeypatch.setattr(repositories, "SatelliteHealthRepository", _Repo)
    monkeypatch.setattr(session, "session_scope", scope)
    sat = _Sat(_app(), "k1", KITCHEN)
    await mic_state.recall(sat)
    assert mic_state.is_muted(sat) is (expected is False or expected == "muted")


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
        await asyncio.gather(*mic_state._TELLING)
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
    await asyncio.gather(*mic_state._TELLING)
    await mic_state.heard(kitchen, False)
    assert kitchen.ended == [] and kitchen.dropin_peer is phone
    assert [(f["type"], f["muted"]) for f in phone.frames] == [("peer_mic", True), ("peer_mic", False)]
    assert phone.audio == [(b"\x01\x00" * 160).ljust(640, b"\0")]


# ─── the real session: frames in, calls out ───────────────────────────────


def _pair_of_sessions() -> tuple[Any, Any, Any]:
    from domovoi.tests.test_wake_claims import _app, _session

    app = _app()
    app.state.satellite_full_duplex = {"k_sat": True, "o_sat": True}
    app.state.active_dropins = {}
    a, b = _session(app, "k_sat", KITCHEN), _session(app, "o_sat", OFFICE)
    app.state.active_sessions.update({KITCHEN: a, OFFICE: b})
    app.state.active_satellites = {"k_sat": a, "o_sat": b}
    return app, a, b


@pytest.mark.parametrize("frame", [
    {"type": "capture_cancel", "reason": "muted"},
    {"type": "quiet_end", "claim": 1, "reason": "muted"},
], ids=["capture_cancel", "quiet_end"])
async def test_a_muted_frame_marks_the_device_and_a_wake_clears_it(frame) -> None:
    _, kitchen, _ = _pair_of_sessions()
    await kitchen._on_control(frame)
    assert mic_state.is_muted(kitchen)
    await kitchen._on_control({"type": "utterance_start", "trigger": "wake_word", "utt": 1})
    assert not mic_state.is_muted(kitchen)


async def test_the_mic_state_frame_is_taken_only_from_a_device_that_declared_it() -> None:
    from domovoi.satellite_abilities import Abilities

    _, kitchen, _ = _pair_of_sessions()
    await kitchen._on_control({"type": "mic_state", "muted": True})
    assert not mic_state.is_muted(kitchen)
    kitchen.abilities = Abilities(declared=True, names=frozenset({"mic_state"}))
    await kitchen._on_control({"type": "mic_state", "muted": True})
    assert mic_state.is_muted(kitchen)
    # Its health samples no longer decide anything about its mute.
    await mic_state.from_health(kitchen, {"mic_expected": True, "uptime_s": 2})
    assert mic_state.is_muted(kitchen)


async def test_a_resent_health_sample_changes_nothing() -> None:
    """A room phone resends its last sample when the battery moves."""
    _, kitchen, _ = _pair_of_sessions()
    listening = {"mic_expected": True, "uptime_s": 60, "seq": 1, "battery": {"percent": 80}}
    await mic_state.from_health(kitchen, listening)
    await mic_state.heard(kitchen, True)            # muted since (a cancel)
    await mic_state.from_health(kitchen, {**listening, "seq": 2, "battery": {"percent": 79}})
    assert mic_state.is_muted(kitchen)
    await mic_state.from_health(kitchen, {**listening, "seq": 3, "uptime_s": 120})
    assert not mic_state.is_muted(kitchen)


async def test_the_pairing_itself_refuses_a_muted_side_and_relays_nothing_muted() -> None:
    _, kitchen, office = _pair_of_sessions()
    await mic_state.heard(office, True)
    assert await kitchen._begin_dropin(office) == mic_state.CODE
    assert kitchen.dropin_peer is None
    heard: list[bytes] = []

    async def send_bytes(data: bytes) -> None:
        heard.append(data)

    office.ws.send_bytes = send_bytes
    kitchen.dropin_peer = office
    await mic_state.heard(office, False)
    await mic_state.heard(kitchen, False)
    await kitchen._on_audio(b"\x00\x20" * 480)
    assert len(heard) == 1
    from domovoi.satellite_abilities import Abilities

    kitchen.abilities = Abilities(declared=True, names=frozenset({"mic_state"}))
    kitchen.ws.app.state.mic_muted["k_sat"] = True
    await kitchen._on_audio(b"\x00\x20" * 480)
    assert len(heard) == 1


def test_an_answered_person_call_is_marked_so_a_mute_leaves_it_up() -> None:
    import inspect

    from domovoi import calls

    assert "peer.person_call = True" in inspect.getsource(calls)


async def test_a_device_with_no_microphone_is_never_the_stand_in() -> None:
    app = _app()
    speaker, screen = _Sat(app, "k1", KITCHEN), _Sat(app, "k2", KITCHEN)
    screen.mic_enabled = False
    await mic_state.heard(speaker, True)
    assert mic_state.refusal(app, KITCHEN) == mic_state.ONLY


async def test_a_copy_resent_after_a_reconnect_is_still_a_copy() -> None:
    from domovoi.tests.test_wake_claims import _session

    app, kitchen, _ = _pair_of_sessions()
    listening = {"mic_expected": True, "uptime_s": 60, "seq": 1}
    await mic_state.from_health(kitchen, listening)
    await mic_state.heard(kitchen, True)
    again = _session(app, "k_sat", KITCHEN)
    await mic_state.from_health(again, {**listening, "seq": 2})
    assert mic_state.is_muted(again)


async def test_a_mute_while_the_call_is_being_logged_opens_nothing(monkeypatch) -> None:
    from domovoi import kids_room, streaming

    _, kitchen, office = _pair_of_sessions()

    async def logged(self: Any, peer: Any) -> int:
        await mic_state.heard(office, True)          # pressed during the write
        return 7

    async def allowed(*_a: Any, **_kw: Any) -> None:
        return None

    finished: list[int] = []

    async def unopened(self: Any, call_id: int) -> None:
        finished.append(call_id)

    monkeypatch.setattr(streaming.StreamSession, "_write_call_row", logged)
    monkeypatch.setattr(streaming.StreamSession, "_finish_unopened_row", unopened)
    monkeypatch.setattr(kids_room, "pairing_refusal", allowed)
    kitchen.ws.app.state.dropin_lock = asyncio.Lock()
    assert await kitchen._begin_dropin(office) == mic_state.CODE
    assert kitchen.dropin_peer is None and office.dropin_peer is None and finished == [7]


async def test_a_microphone_not_capturing_yet_is_not_muted() -> None:
    _, kitchen, _ = _pair_of_sessions()
    await mic_state.from_health(kitchen, {"mic_expected": False, "muted": False, "uptime_s": 1})
    assert not mic_state.is_muted(kitchen)
    await mic_state.from_health(kitchen, {"mic_expected": False, "muted": True, "uptime_s": 2})
    assert mic_state.is_muted(kitchen)


async def test_a_wake_frame_does_not_clear_the_mute_of_a_device_that_says_it() -> None:
    """It may have left the device before Mute was pressed."""
    from domovoi.satellite_abilities import Abilities

    _, kitchen, _ = _pair_of_sessions()
    kitchen.abilities = Abilities(declared=True, names=frozenset({"mic_state", "wake_claim"}))
    await kitchen._on_control({"type": "mic_state", "muted": True})
    await kitchen._on_control({"type": "utterance_start", "trigger": "wake_word", "utt": 1})
    await kitchen._on_control({"type": "wake_claim", "claim": 2, "word": "w", "score": 0.9})
    assert mic_state.is_muted(kitchen)
    await kitchen._on_control({"type": "mic_state", "muted": False})
    assert not mic_state.is_muted(kitchen)


async def test_the_asking_room_s_refusal_names_it() -> None:
    app = _app()
    await mic_state.heard(_Sat(app, "k1", KITCHEN), True)
    assert mic_state.refusal(app, KITCHEN, name="Kitchen") == "The Kitchen's microphone is muted."
    assert mic_state.in_room(mic_state.ONLY, "Kitchen") == (
        "The only microphone in the Kitchen that can take a call is muted.")


def _declared(session: Any) -> Any:
    from domovoi.satellite_abilities import Abilities

    session.abilities = Abilities(declared=True, names=frozenset({"mic_state", "wake_claim"}))
    return session


async def test_a_call_waits_for_a_just_connected_device_to_say() -> None:
    """Nothing opens on the strength of not having heard yet."""
    _, kitchen, office = _pair_of_sessions()
    _declared(office)
    mic_state.expect_report(office)
    call = asyncio.ensure_future(kitchen._begin_dropin(office))
    await asyncio.sleep(0.05)
    assert not call.done() and kitchen.dropin_peer is None
    await office._on_control({"type": "mic_state", "muted": True})
    # At once, not when the wait runs out: the frame itself ends it.
    assert await asyncio.wait_for(call, 0.5) == mic_state.CODE and kitchen.dropin_peer is None


async def test_one_that_never_says_is_taken_as_last_known(monkeypatch, caplog) -> None:
    monkeypatch.setattr(mic_state, "REPORT_WAIT_SEC", 0.05)
    _, kitchen, office = _pair_of_sessions()
    mic_state.expect_report(_declared(office))
    await mic_state.settled(kitchen, office)
    assert not mic_state.is_muted(office) and "hasn't said" in caplog.text
    caplog.clear()
    await mic_state.settled(office)                 # no second wait
    assert caplog.text == ""
    # A device that doesn't declare it is never waited for.
    mic_state.expect_report(kitchen)
    assert getattr(kitchen, "_mic_report", None) is None


async def test_a_late_muted_cancel_does_not_re_mute_a_device_that_says_it() -> None:
    _, kitchen, _ = _pair_of_sessions()
    _declared(kitchen)
    await kitchen._on_control({"type": "mic_state", "muted": True})
    await kitchen._on_control({"type": "mic_state", "muted": False})
    await kitchen._on_control({"type": "capture_cancel", "claim": 1, "reason": "muted"})
    await kitchen._on_control({"type": "quiet_end", "claim": 1, "reason": "muted"})
    assert not mic_state.is_muted(kitchen)


async def test_the_dashboard_s_refusal_names_the_asking_room(monkeypatch) -> None:
    import json

    from domovoi import calls_store, main

    async def label(_room: str) -> str:
        return "Kitchen"

    monkeypatch.setattr(calls_store, "room_label_now", label)
    monkeypatch.setattr(main.mic_state, "refusal", lambda *_a, **_kw: mic_state.ONE)
    asking = await main._muted_refusal(KITCHEN, asking=True)
    called = await main._muted_refusal(OFFICE)
    assert json.loads(asking.body)["message"] == "The Kitchen's microphone is muted."
    assert json.loads(called.body)["message"] == mic_state.ONE


def test_the_server_keeps_a_health_sample_s_muted() -> None:
    from domovoi import satellite_health

    assert satellite_health.validate_sample({"muted": True, "uptime_s": 1})["muted"] is True


async def test_the_wait_starts_again_at_ready() -> None:
    _, _, office = _pair_of_sessions()
    mic_state.expect_report(_declared(office))
    first = office._mic_report
    office._mic_report_by = 0.0
    mic_state.expect_report(office)
    assert office._mic_report is first and office._mic_report_by > 0.0


def test_the_wait_is_set_before_the_session_can_be_found_and_at_ready() -> None:
    import inspect

    from domovoi import main, streaming

    run = inspect.getsource(streaming.StreamSession.run)
    first = run.index("mic_state.expect_report(self)")
    assert first < run.index(".register(self)")
    assert run.index("mic_state.expect_report(self)", first + 1) < run.index("_safe_send_text(ready)")
    # The dashboard says which room at both of its refusals.
    assert inspect.getsource(main).count("asking=asking)") == 2
