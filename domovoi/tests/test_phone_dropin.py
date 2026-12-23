"""Tests for the phone drop-in endpoint (domovoi/phone_dropin.py).

Covers the phone-side feasibility helper and the PhoneDropinSession
lifecycle against a real StreamSession peer: pairing through the shared
_begin_dropin, both relay directions, initiator-flag correction, hang-up
from either side, and registry cleanup. Mirrors the doubles used in
test_dropin.py — no sockets, no DB (the audit row is best-effort).
"""

from __future__ import annotations

import array
import asyncio
import json
from types import SimpleNamespace

import pytest

from domovoi.config import settings
from domovoi.dropin_common import OK
from domovoi.phone_dropin import PhoneDropinSession, phone_dropin_feasibility
from domovoi.streaming import StreamSession


def make_app(*, active=None, fd=None, dropins=None):
    return SimpleNamespace(
        state=SimpleNamespace(
            active_sessions=active if active is not None else {},
            satellite_full_duplex=fd if fd is not None else {},
            active_dropins=dropins if dropins is not None else {},
            pending_dropins={},
            dropin_lock=asyncio.Lock(),
            resumable_music={},
            pending_music_start={},
            satellite_voice={},
            satellite_volume={},
        )
    )


class FakeWS:
    """Minimal WebSocket capturing sends; feeds scripted receive() frames."""

    def __init__(self, app):
        self.app = app
        self.sent_bytes: list[bytes] = []
        self.sent_text: list[str] = []
        self.inbox: asyncio.Queue = asyncio.Queue()
        self.accepted = False
        self.closed = False

    async def accept(self):
        self.accepted = True

    async def receive(self):
        return await self.inbox.get()

    async def send_bytes(self, b):
        self.sent_bytes.append(b)

    async def send_text(self, t):
        self.sent_text.append(t)

    async def close(self):
        self.closed = True

    # scripting helpers
    def feed_audio(self, data: bytes):
        self.inbox.put_nowait({"type": "websocket.receive", "bytes": data})

    def feed_text(self, payload: dict):
        self.inbox.put_nowait(
            {"type": "websocket.receive", "text": json.dumps(payload)}
        )

    def feed_disconnect(self):
        self.inbox.put_nowait({"type": "websocket.disconnect"})


LOUD = array.array("h", [12000] * 32).tobytes()


# ─── phone_dropin_feasibility ────────────────────────────────────────────────


def test_phone_feasibility_ok():
    app = make_app(active={"kitchen": 1}, fd={"kitchen": True})
    assert phone_dropin_feasibility(app, "phone-x", "kitchen") == OK


def test_phone_feasibility_disabled(monkeypatch):
    monkeypatch.setattr(settings, "dropin_enabled", False, raising=False)
    app = make_app(active={"kitchen": 1}, fd={"kitchen": True})
    assert phone_dropin_feasibility(app, "phone-x", "kitchen") == "disabled"


def test_phone_feasibility_target_offline():
    app = make_app(fd={"kitchen": True})
    assert phone_dropin_feasibility(app, "phone-x", "kitchen") == "target_offline"


def test_phone_feasibility_target_no_aec():
    app = make_app(active={"kitchen": 1}, fd={"kitchen": False})
    assert phone_dropin_feasibility(app, "phone-x", "kitchen") == "target_no_aec"


def test_phone_feasibility_target_busy():
    app = make_app(
        active={"kitchen": 1},
        fd={"kitchen": True},
        dropins={"kitchen": {"peer": "office"}},
    )
    assert phone_dropin_feasibility(app, "phone-x", "kitchen") == "target_busy"


def test_phone_feasibility_initiator_busy():
    app = make_app(
        active={"kitchen": 1, "office": 1},
        fd={"kitchen": True, "office": True},
        dropins={"phone-x": {"peer": "office"}},
    )
    assert phone_dropin_feasibility(app, "phone-x", "kitchen") == "initiator_busy"


# ─── Session lifecycle ───────────────────────────────────────────────────────


@pytest.fixture
def quiet_dropin(monkeypatch):
    """No watchdog task, no relay gate — tests drive tiny frames."""
    monkeypatch.setattr(settings, "dropin_silence_timeout_sec", 0.0, raising=False)
    monkeypatch.setattr(settings, "dropin_relay_gate_dbfs", -120.0, raising=False)


async def _run_phone(app, target_room="kitchen", phone_id="phone-test"):
    """Start a PhoneDropinSession.run() as a task; return (phone, task)."""
    phone = PhoneDropinSession(
        FakeWS(app), phone_id=phone_id, target_room=target_room
    )
    task = asyncio.create_task(phone.run())
    # Let the handshake (accept → feasibility → _begin_dropin → dropin_start
    # frames) complete. dropin_peer is set under the lock before the frames
    # go out, so wait for the start frame (or closure on refusal).
    #
    # Budget generously: _begin_dropin writes its best-effort audit row
    # between the pairing and the frames, and when Postgres is unreachable
    # (the DB-free run) that failing connect is what the wait is actually
    # spent on. A short budget returned a paired-but-frameless session.
    for _ in range(400):
        await asyncio.sleep(0.01)
        if phone.ws.closed or any('"dropin_start"' in t for t in phone.ws.sent_text):
            break
    return phone, task


async def test_phone_call_full_lifecycle(quiet_dropin):
    app = make_app(fd={"kitchen": True})
    pi = StreamSession(FakeWS(app), "kitchen")
    app.state.active_sessions["kitchen"] = pi

    phone, task = await _run_phone(app)

    # Paired both ways through the shared bridge.
    assert phone.dropin_peer is pi and pi.dropin_peer is phone

    # Phone asserted AEC for the duration.
    assert app.state.satellite_full_duplex["phone-test"] is True

    # Both ends got dropin_start; the phone's frame names the room and
    # carries the forced 16 kHz rate + full_duplex true.
    starts = [json.loads(t) for t in phone.ws.sent_text if '"dropin_start"' in t]
    assert starts and starts[0]["peer_room"] == "kitchen"
    assert starts[0]["audio_sample_rate"] == 16000
    assert starts[0]["full_duplex"] is True
    assert any('"dropin_start"' in t for t in pi.ws.sent_text)

    # The phone placed the call — initiator flags read true after the flip.
    assert app.state.active_dropins["phone-test"]["initiator"] is True
    assert app.state.active_dropins["kitchen"]["initiator"] is False

    # Phone → Pi relay.
    phone.ws.feed_audio(LOUD)
    await asyncio.sleep(0.01)
    assert pi.ws.sent_bytes[-1] == LOUD

    # Pi → phone relay via the existing StreamSession path.
    await pi._on_audio(b"\x05\x06\x07\x08")
    assert phone.ws.sent_bytes[-1] == b"\x05\x06\x07\x08"

    # Phone hangs up: both sides cleared, registries cleaned, socket closed.
    phone.ws.feed_text({"type": "dropin_end"})
    await asyncio.wait_for(task, timeout=2)
    assert phone.dropin_peer is None and pi.dropin_peer is None
    assert "phone-test" not in app.state.active_dropins
    assert "kitchen" not in app.state.active_dropins
    assert "phone-test" not in app.state.satellite_full_duplex
    assert any('"dropin_end"' in t for t in pi.ws.sent_text)
    assert any('"dropin_end"' in t for t in phone.ws.sent_text)
    assert phone.ws.closed


async def test_phone_call_target_offline(quiet_dropin):
    app = make_app()
    phone, task = await _run_phone(app, target_room="kitchen")
    await asyncio.wait_for(task, timeout=2)
    errs = [json.loads(t) for t in phone.ws.sent_text if '"error"' in t]
    assert errs and errs[0]["code"] == "target_offline"
    assert phone.ws.closed
    assert "phone-test" not in app.state.satellite_full_duplex


async def test_phone_call_pi_side_hangup_ends_loop(quiet_dropin):
    app = make_app(fd={"kitchen": True})
    pi = StreamSession(FakeWS(app), "kitchen")
    app.state.active_sessions["kitchen"] = pi

    phone, task = await _run_phone(app)
    assert phone.dropin_peer is pi

    # Pi (or admin) ends the call; the phone's next inbound frame exits
    # the pump and the socket closes.
    await pi._end_dropin(ended_by="kitchen")
    phone.ws.feed_audio(LOUD)
    await asyncio.wait_for(task, timeout=2)
    assert phone.dropin_peer is None
    assert phone.ws.closed
    assert "phone-test" not in app.state.active_dropins


async def test_phone_disconnect_tears_down_call(quiet_dropin):
    app = make_app(fd={"kitchen": True})
    pi = StreamSession(FakeWS(app), "kitchen")
    app.state.active_sessions["kitchen"] = pi

    phone, task = await _run_phone(app)
    assert pi.dropin_peer is phone

    phone.ws.feed_disconnect()
    await asyncio.wait_for(task, timeout=2)
    assert pi.dropin_peer is None
    assert "kitchen" not in app.state.active_dropins
    assert "phone-test" not in app.state.satellite_full_duplex


async def test_phone_relay_failure_tears_down(quiet_dropin):
    app = make_app(fd={"kitchen": True})
    pi = StreamSession(FakeWS(app), "kitchen")
    app.state.active_sessions["kitchen"] = pi

    phone, task = await _run_phone(app)

    async def boom(_):
        raise ConnectionError("pi gone")

    pi.ws.send_bytes = boom
    phone.ws.feed_audio(LOUD)
    for _ in range(50):
        await asyncio.sleep(0.01)
        if phone.dropin_peer is None:
            break
    assert phone.dropin_peer is None and pi.dropin_peer is None
    # Loop exits on the next frame once unpaired.
    phone.ws.feed_audio(LOUD)
    await asyncio.wait_for(task, timeout=2)


async def test_second_phone_refused_while_room_busy(quiet_dropin):
    app = make_app(fd={"kitchen": True})
    pi = StreamSession(FakeWS(app), "kitchen")
    app.state.active_sessions["kitchen"] = pi

    phone1, task1 = await _run_phone(app, phone_id="phone-one")
    assert phone1.dropin_peer is pi

    phone2, task2 = await _run_phone(app, phone_id="phone-two")
    await asyncio.wait_for(task2, timeout=2)
    errs = [json.loads(t) for t in phone2.ws.sent_text if '"error"' in t]
    assert errs and errs[0]["code"] == "target_busy"

    # First call is undisturbed.
    assert phone1.dropin_peer is pi and pi.dropin_peer is phone1
    phone1.ws.feed_text({"type": "dropin_end"})
    await asyncio.wait_for(task1, timeout=2)


# ─── CORE-2: ring mode — the room decides ────────────────────────────────


@pytest.fixture
def ring_mode(monkeypatch):
    """Ring mode with the DB-backed prompt stubbed out: the parking of the
    pending confirmation is StreamSession's business and is covered in
    test_dropin; here we care that the phone waits."""
    monkeypatch.setattr(settings, "dropin_accept_mode", "ring", raising=False)
    monkeypatch.setattr(settings, "dropin_ring_timeout_sec", 2.0, raising=False)
    rung: list[tuple[str, str]] = []

    async def fake_ring(initiator_room, target, *, caller=None, **_named):
        from domovoi import dropin_common

        rung.append((initiator_room, target.room_id))
        # The real one notes the ask, naming the calling phone's own session.
        dropin_common.note_ask(target.ws.app, target.room_id, initiator_room, caller=caller)
        return True

    import domovoi.streaming as streaming_mod

    monkeypatch.setattr(streaming_mod, "ring_target_for_dropin", fake_ring)
    return rung


async def _ringing_phone(app, rung, phone_id="phone-test"):
    """Start a phone call in ring mode and wait for the ringing frame."""
    phone = PhoneDropinSession(FakeWS(app), phone_id=phone_id, target_room="kitchen")
    task = asyncio.create_task(phone.run())
    for _ in range(100):
        await asyncio.sleep(0.01)
        if rung or phone.ws.closed:
            break
    return phone, task


async def test_phone_call_in_ring_mode_opens_no_bridge_until_the_room_says_yes(
    quiet_dropin, ring_mode
):
    app = make_app(fd={"kitchen": True})
    pi = StreamSession(FakeWS(app), "kitchen")
    app.state.active_sessions["kitchen"] = pi

    phone, task = await _ringing_phone(app, ring_mode)

    # Rung, and nothing else: no pairing, no registry entry, and the Pi
    # has not been told to open its microphone.
    assert ring_mode == [("phone-test", "kitchen")]
    assert phone.dropin_peer is None and pi.dropin_peer is None
    assert app.state.active_dropins == {}
    assert not any('"dropin_start"' in t for t in pi.ws.sent_text)
    # The caller is told it is ringing, and is findable by the room's
    # accept turn.
    assert any('"dropin_ringing"' in t for t in phone.ws.sent_text)
    assert app.state.pending_dropins["phone-test"] is phone

    # The room answers: its accept turn pairs with whoever is waiting.
    await phone._begin_dropin(pi)
    await asyncio.sleep(0.2)

    assert phone.dropin_peer is pi and pi.dropin_peer is phone
    assert any('"dropin_start"' in t for t in phone.ws.sent_text)
    # The phone placed the call, even though the room closed it.
    assert app.state.active_dropins["phone-test"]["initiator"] is True
    assert app.state.active_dropins["kitchen"]["initiator"] is False

    phone.ws.feed_text({"type": "dropin_end"})
    await asyncio.wait_for(task, timeout=2)
    assert "phone-test" not in app.state.pending_dropins


async def test_phone_call_in_ring_mode_gives_up_when_nobody_answers(
    quiet_dropin, ring_mode, monkeypatch
):
    monkeypatch.setattr(settings, "dropin_ring_timeout_sec", 0.3, raising=False)
    app = make_app(fd={"kitchen": True})
    pi = StreamSession(FakeWS(app), "kitchen")
    app.state.active_sessions["kitchen"] = pi

    phone, task = await _ringing_phone(app, ring_mode)
    await asyncio.wait_for(task, timeout=3)

    ends = [json.loads(t) for t in phone.ws.sent_text if '"dropin_end"' in t]
    assert ends and ends[-1]["reason"] == "no_answer"
    assert app.state.active_dropins == {}
    assert "phone-test" not in app.state.pending_dropins
    assert "phone-test" not in app.state.satellite_full_duplex
    assert phone.ws.closed


async def test_phone_call_in_auto_mode_still_opens_immediately(quiet_dropin):
    """The default path is untouched by ring mode."""
    app = make_app(fd={"kitchen": True})
    pi = StreamSession(FakeWS(app), "kitchen")
    app.state.active_sessions["kitchen"] = pi

    phone, task = await _run_phone(app)
    assert phone.dropin_peer is pi
    assert app.state.pending_dropins == {}

    phone.ws.feed_text({"type": "dropin_end"})
    await asyncio.wait_for(task, timeout=2)


# ─── R8-CALLS-1: a room's yes connects only the caller it was asked about ──


async def test_a_second_socket_with_a_parked_id_is_refused_and_the_first_stays(
    quiet_dropin, ring_mode
):
    app = make_app(fd={"kitchen": True})
    pi = StreamSession(FakeWS(app), "kitchen")
    app.state.active_sessions["kitchen"] = pi
    first, first_task = await _ringing_phone(app, ring_mode)
    assert app.state.pending_dropins["phone-test"] is first

    second = PhoneDropinSession(FakeWS(app), phone_id="phone-test", target_room="kitchen")
    await asyncio.wait_for(second.run(), timeout=2)

    assert any('"initiator_busy"' in t for t in second.ws.sent_text)
    assert second.ws.closed
    # The first caller still waits, parked, and the room was rung only once.
    assert app.state.pending_dropins["phone-test"] is first
    assert ring_mode == [("phone-test", "kitchen")]
    assert not first_task.done()
    first.ws.closed = True          # the waiting caller hangs up
    await asyncio.wait_for(first_task, timeout=2)
    assert "phone-test" not in app.state.pending_dropins


async def test_cleanup_only_removes_its_own_parked_entry(quiet_dropin, ring_mode):
    app = make_app(fd={"kitchen": True})
    app.state.active_sessions["kitchen"] = StreamSession(FakeWS(app), "kitchen")
    first, first_task = await _ringing_phone(app, ring_mode)
    # An unrelated entry under the same id (another object) is never removed
    # by this caller's cleanup.
    other = object()
    app.state.pending_dropins["phone-test"] = other
    first.ws.closed = True
    await asyncio.wait_for(first_task, timeout=2)
    assert app.state.pending_dropins["phone-test"] is other


async def _accept(room, phone_id):
    from domovoi.models import Response

    from domovoi import dropin_common

    # As the handler's "yes" does: the room's open ask, accepted, by id.
    ask = dropin_common.ask_for(room.ws.app, room.room_id)
    ask_id = ask["id"] if ask else None
    dropin_common.settle_ask(room.ws.app, room.room_id, ask_id, dropin_common.ASK_ACCEPTED)
    await room._handle_dropin_action(Response(
        text="Okay.", dropin_action="accept", dropin_room=phone_id, dropin_ask_id=ask_id))


async def test_a_yes_from_another_room_does_not_connect_the_phone(quiet_dropin, ring_mode):
    app = make_app(fd={"kitchen": True, "office": True})
    kitchen = StreamSession(FakeWS(app), "kitchen")
    office = StreamSession(FakeWS(app), "office")
    app.state.active_sessions.update({"kitchen": kitchen, "office": office})
    phone, task = await _ringing_phone(app, ring_mode)       # asks the kitchen
    from domovoi import dropin_common

    # The office has an ask of its own that names the same id (it was
    # forged or stale): the caller's target is still the kitchen.
    dropin_common.note_ask(app, "office", "phone-test", caller=phone)
    await _accept(office, "phone-test")
    await asyncio.sleep(0.1)
    assert phone.dropin_peer is None and office.dropin_peer is None
    assert app.state.active_dropins == {}
    # The room that was asked can still say yes.
    await _accept(kitchen, "phone-test")
    await asyncio.sleep(0.2)
    assert phone.dropin_peer is kitchen and kitchen.dropin_peer is phone
    phone.ws.feed_text({"type": "dropin_end"})
    await asyncio.wait_for(task, timeout=2)


async def test_a_yes_for_another_caller_with_the_same_id_connects_nobody(quiet_dropin, ring_mode):
    app = make_app(fd={"kitchen": True})
    kitchen = StreamSession(FakeWS(app), "kitchen")
    app.state.active_sessions["kitchen"] = kitchen
    phone, task = await _ringing_phone(app, ring_mode)
    # Whoever now holds the id is not the caller the room was asked about.
    intruder = PhoneDropinSession(FakeWS(app), phone_id="phone-test", target_room="kitchen")
    app.state.pending_dropins["phone-test"] = intruder
    await _accept(kitchen, "phone-test")
    await asyncio.sleep(0.1)
    assert intruder.dropin_peer is None and phone.dropin_peer is None
    assert kitchen.dropin_peer is None
    app.state.pending_dropins["phone-test"] = phone
    phone.ws.closed = True
    await asyncio.wait_for(task, timeout=2)
