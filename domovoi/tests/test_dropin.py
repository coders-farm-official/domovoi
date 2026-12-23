"""Tests for two-way drop-in (Feature 4).

Covers the feasibility helper, DropInHandler fast-path parsing + spoken
responses (including full-duplex / connectivity / busy gating), the
accept/decline confirmation contract, and the streaming-layer relay +
teardown. The satellite open-mic client (chunk D) is Pi-side and
untestable on the dev host — see ui_testing_needs.txt.
"""

from __future__ import annotations

import array
import asyncio
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from domovoi.config import settings
from domovoi.dropin_common import OK, dropin_feasibility, pretty_room
from domovoi.handlers.dropin import _END_RE, _START_RE, DropInHandler
from domovoi.models import Context
from domovoi.streaming import StreamSession
from domovoi.tests.conftest import requires_db


# ─── Test doubles ──────────────────────────────────────────────────────────


def make_app(*, active=None, fd=None, dropins=None):
    """A stand-in FastAPI app exposing just the app.state dicts drop-in reads."""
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


def ctx_for(room, app):
    return Context(session_id=uuid4(), room_id=room, online=True, app=app)


class FakeWS:
    """Minimal WebSocket: captures sent bytes/text, never fails."""

    def __init__(self, app):
        self.app = app
        self.sent_bytes: list[bytes] = []
        self.sent_text: list[str] = []

    async def send_bytes(self, b):
        self.sent_bytes.append(b)

    async def send_text(self, t):
        self.sent_text.append(t)


# ─── dropin_feasibility ──────────────────────────────────────────────────────


def test_feasibility_ok():
    app = make_app(active={"a": 1, "b": 1}, fd={"a": True, "b": True})
    assert dropin_feasibility(app, "a", "b") == OK


def test_feasibility_same_room():
    app = make_app(active={"a": 1}, fd={"a": True})
    assert dropin_feasibility(app, "a", "a") == "same_room"


def test_feasibility_target_offline():
    app = make_app(active={"a": 1}, fd={"a": True, "b": True})
    assert dropin_feasibility(app, "a", "b") == "target_offline"


def test_feasibility_initiator_offline():
    app = make_app(active={"b": 1}, fd={"a": True, "b": True})
    assert dropin_feasibility(app, "a", "b") == "initiator_offline"


def test_feasibility_no_aec():
    app = make_app(active={"a": 1, "b": 1}, fd={"a": True, "b": False})
    assert dropin_feasibility(app, "a", "b") == "target_no_aec"
    app2 = make_app(active={"a": 1, "b": 1}, fd={"a": False, "b": True})
    assert dropin_feasibility(app2, "a", "b") == "initiator_no_aec"


def test_feasibility_busy():
    app = make_app(
        active={"a": 1, "b": 1},
        fd={"a": True, "b": True},
        dropins={"b": {"peer": "c"}},
    )
    assert dropin_feasibility(app, "a", "b") == "target_busy"


def test_pretty_room():
    assert pretty_room("living_room") == "living room"


# ─── Fast-path regexes ───────────────────────────────────────────────────────


def test_start_regex_matches():
    for s in (
        "drop in on the kitchen",
        "drop-in on kitchen",
        "dropin on the office",
        "drop in to the garage",
        "connect me to the living room",
    ):
        assert _START_RE.match(s), s


def test_start_regex_rejects_unrelated():
    for s in ("play the kitchen", "stop", "drop it", "call mom"):
        assert not _START_RE.match(s), s


def test_end_regex_matches():
    for s in (
        "hang up",
        "hang up the call",
        "hang up the phone",
        "end the call",
        "end call",
        "stop the call",
        "end the drop-in",
        "stop drop in",
        "end dropin",
    ):
        assert _END_RE.match(s), s


def test_end_regex_never_poaches_bare_stop_or_music():
    # The handler sits ABOVE Music/Radio; a bare stop/end must fall through.
    for s in ("stop", "end", "stop the music", "stop the radio", "hang on", "end of story"):
        assert not _END_RE.match(s), s


# ─── DropInHandler._start ────────────────────────────────────────────────────


@pytest.fixture
def rooms_office_kitchen():
    """Provision office+kitchen for _resolve_target_rooms; clean up after."""
    from domovoi.clients import mpd as mpd_module

    mpd_module._room_ports = {"office": (6600, 8001), "kitchen": (6601, 8002)}
    try:
        yield
    finally:
        mpd_module._room_ports = {}


async def test_start_request_auto(rooms_office_kitchen, monkeypatch):
    monkeypatch.setattr(settings, "dropin_accept_mode", "auto", raising=False)
    app = make_app(active={"office": 1, "kitchen": 1}, fd={"office": True, "kitchen": True})
    r = DropInHandler()._start("the kitchen", ctx_for("office", app))
    assert r.dropin_action == "request"
    assert r.dropin_room == "kitchen"
    assert r.dropin_peer_label == "kitchen"
    assert "kitchen" in r.text.lower()


async def test_start_request_confirm_wording(rooms_office_kitchen, monkeypatch):
    monkeypatch.setattr(settings, "dropin_accept_mode", "confirm", raising=False)
    app = make_app(active={"office": 1, "kitchen": 1}, fd={"office": True, "kitchen": True})
    r = DropInHandler()._start("kitchen", ctx_for("office", app))
    assert r.dropin_action == "request"
    assert "asking" in r.text.lower()


async def test_start_target_offline(rooms_office_kitchen):
    app = make_app(active={"office": 1}, fd={"office": True, "kitchen": True})
    r = DropInHandler()._start("the kitchen", ctx_for("office", app))
    assert r.dropin_action is None
    assert "isn't connected" in r.text


async def test_start_target_no_aec(rooms_office_kitchen):
    app = make_app(active={"office": 1, "kitchen": 1}, fd={"office": True, "kitchen": False})
    r = DropInHandler()._start("kitchen", ctx_for("office", app))
    assert r.dropin_action is None
    assert "echo-cancelling" in r.text


async def test_start_same_room(rooms_office_kitchen):
    app = make_app(active={"office": 1}, fd={"office": True})
    r = DropInHandler()._start("the office", ctx_for("office", app))
    assert r.dropin_action is None
    assert "your own room" in r.text


async def test_start_busy(rooms_office_kitchen):
    app = make_app(
        active={"office": 1, "kitchen": 1},
        fd={"office": True, "kitchen": True},
        dropins={"kitchen": {"peer": "garage"}},
    )
    r = DropInHandler()._start("kitchen", ctx_for("office", app))
    assert r.dropin_action is None
    assert "already in a call" in r.text


async def test_start_unknown_room(rooms_office_kitchen):
    app = make_app(active={"office": 1}, fd={"office": True})
    r = DropInHandler()._start("the bathroom", ctx_for("office", app))
    assert r.dropin_action is None
    assert "don't know" in r.text.lower()


async def test_start_broadcast_rejected(rooms_office_kitchen):
    app = make_app(active={"office": 1, "kitchen": 1}, fd={"office": True, "kitchen": True})
    r = DropInHandler()._start("everyone", ctx_for("office", app))
    assert r.dropin_action is None
    assert "one room at a time" in r.text


async def test_start_no_app():
    ctx = Context(session_id=uuid4(), room_id="office", online=True, app=None)
    r = DropInHandler()._start("kitchen", ctx)
    assert r.dropin_action is None
    assert "only works from a room" in r.text.lower()


async def test_start_disabled(rooms_office_kitchen, monkeypatch):
    monkeypatch.setattr(settings, "dropin_enabled", False, raising=False)
    app = make_app(active={"office": 1, "kitchen": 1}, fd={"office": True, "kitchen": True})
    r = DropInHandler()._start("kitchen", ctx_for("office", app))
    assert r.dropin_action is None
    assert "turned off" in r.text


# ─── DropInHandler._end + confirmation + tool ────────────────────────────────


async def test_end_in_call():
    app = make_app(dropins={"office": {"peer": "kitchen"}})
    r = DropInHandler()._end(ctx_for("office", app))
    assert r.dropin_action == "end"
    assert "hang" in r.text.lower()


async def test_end_not_in_call():
    app = make_app()
    r = DropInHandler()._end(ctx_for("office", app))
    assert r.dropin_action is None
    assert "not in a call" in r.text


async def test_confirmation_accept():
    import time

    from domovoi import dropin_common

    app = make_app()
    ask = dropin_common.note_ask(app, "kitchen", "office")
    r = await DropInHandler().handle_confirmation(
        "core.dropin_invite", {"initiator_room": "office", "ask_id": ask, "expires_at": time.time() + 30},
        True, ctx_for("kitchen", app), None
    )
    assert r.dropin_action == "accept"
    assert r.dropin_room == "office"
    assert r.text == "Okay, connecting you with the office."
    # Answered once: a second yes is a call that has ended.
    r = await DropInHandler().handle_confirmation(
        "core.dropin_invite", {"initiator_room": "office", "ask_id": ask, "expires_at": time.time() + 30},
        True, ctx_for("kitchen", app), None
    )
    assert r.dropin_action is None and r.text == "That call has ended."


async def test_a_late_yes_opens_nothing():
    """Testing F-2: a "yes" 50 s after the ask opened both rooms' mics.
    Past the ring window, and for an ask with no expiry at all, a yes
    connects nothing and says so."""
    import time

    from domovoi import dropin_common

    app = make_app()
    for extra in ({"expires_at": time.time() - 1},
                  {},
                  {"expires_at": "soon"},
                  {"expires_at": "nan"},
                  {"expires_at": float("inf")}):
        ask = dropin_common.note_ask(app, "kitchen", "office")
        data = {"initiator_room": "office", "ask_id": ask, **extra}
        r = await DropInHandler().handle_confirmation(
            "core.dropin_invite", data, True, ctx_for("kitchen", app), None)
        assert r.dropin_action is None
        assert r.dropin_room is None
        assert r.text == ("That call from the office has ended. "
                          "If you want to talk, call the office back.")
        assert dropin_common.ask_for(app, "kitchen")["outcome"] == dropin_common.ASK_EXPIRED


async def test_a_late_yes_to_a_phone_names_its_person_never_its_id():
    """The late-yes wording says the phone's person ("Mom", or "a phone"),
    never its id (testing F-3)."""
    import time

    from domovoi import dropin_common

    app = make_app()
    for label, said, back in (("Mom", "Mom", "Mom"), (None, "a phone", "them")):
        ask = dropin_common.note_ask(app, "kitchen", "phone-android-moma0001")
        r = await DropInHandler().handle_confirmation(
            "core.dropin_invite",
            {"initiator_room": "phone-android-moma0001", "ask_id": ask, "phone": True, "caller_label": label,
             "expires_at": time.time() - 1},
            True, ctx_for("kitchen", app), None)
        assert r.dropin_action is None
        assert r.text == f"That call from {said} has ended. If you want to talk, call {back} back."
        assert "moma0001" not in r.text


async def test_the_ask_outlives_the_ring_by_the_prompt_allowance(monkeypatch):
    """The ring clock starts after the prompt is spoken: an ask older than
    the ring timeout is still answerable inside the allowance, and ended
    past it."""
    import time

    from domovoi import dropin_common

    monkeypatch.setattr(settings, "dropin_ring_timeout_sec", 30.0, raising=False)
    allowance = dropin_common.DROPIN_ASK_PROMPT_ALLOWANCE_SEC
    h = DropInHandler()
    app = make_app()
    ask = dropin_common.note_ask(app, "kitchen", "office")
    app.state.dropin_asks["kitchen"]["at"] -= 30.0 + allowance - 5
    r = await h.handle_confirmation(
        "core.dropin_invite", {"initiator_room": "office", "ask_id": ask, "expires_at": time.time() + 5},
        True, ctx_for("kitchen", app), None)
    assert r.dropin_action == "accept"
    ask = dropin_common.note_ask(app, "kitchen", "office")
    app.state.dropin_asks["kitchen"]["at"] -= 30.0 + allowance + 5
    r = await h.handle_confirmation(
        "core.dropin_invite", {"initiator_room": "office", "ask_id": ask, "expires_at": time.time() + 5},
        True, ctx_for("kitchen", app), None)
    assert r.dropin_action is None and r.text == "That call has ended."


async def test_the_ask_carries_the_ring_window(monkeypatch):
    """ring_target_for_dropin parks the ask with an expiry the length of
    the caller's ring (dropin_ring_timeout_sec)."""
    import time
    from domovoi import confirmations, streaming

    parked = {}

    async def _park(s, session_id, *, kind, handler, data, **kw):
        parked.update(kind=kind, data=data)

    class _Repo:
        def __init__(self, s):
            pass

        async def get_or_create(self, sid, room):
            return "sid-1"

    class _Scope:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(confirmations, "request_confirmation", _park)
    monkeypatch.setattr("domovoi.db.repositories.SessionRepository", _Repo)
    monkeypatch.setattr(streaming, "session_scope", lambda: _Scope())
    monkeypatch.setattr(streaming.settings, "dropin_ring_timeout_sec", 30.0, raising=False)

    class _Target:
        session_id = None
        room_id = "kitchen"
        ws = SimpleNamespace(app=make_app())

        def __getattr__(self, name):
            raise RuntimeError("stop after parking")

    before = time.time()
    try:
        await streaming.ring_target_for_dropin("office", _Target())
    except RuntimeError:
        pass
    assert parked["kind"] == "core.dropin_invite"
    allowance = streaming.DROPIN_ASK_PROMPT_ALLOWANCE_SEC
    assert before + 30 + allowance - 1 <= parked["data"]["expires_at"] <= time.time() + 30 + allowance + 1


async def test_confirmation_decline():
    from domovoi import dropin_common

    app = make_app()
    ask = dropin_common.note_ask(app, "kitchen", "office")
    r = await DropInHandler().handle_confirmation(
        "core.dropin_invite", {"initiator_room": "office", "ask_id": ask}, False, ctx_for("kitchen", app), None
    )
    assert r.dropin_action is None
    assert "never mind" in r.text.lower()
    assert dropin_common.ask_for(app, "kitchen")["outcome"] == dropin_common.ASK_DECLINED


async def test_a_yes_to_an_ask_that_ended_opens_nothing(monkeypatch):
    """Testing F-2/F-4: the caller gave up (or the ask timed out, or it
    was never recorded): a late yes is refused plainly, never 'connecting'."""
    from domovoi import dropin_common

    app = make_app()
    h = DropInHandler()
    # Never recorded (a question parked before this build).
    r = await h.handle_confirmation("core.dropin_invite", {"initiator_room": "office"}, True,
                                    ctx_for("kitchen", app), None)
    assert r.dropin_action is None and r.text == "That call has ended."
    # Timed out.
    ask = dropin_common.note_ask(app, "kitchen", "office")
    app.state.dropin_asks["kitchen"]["at"] -= 31.0 + dropin_common.DROPIN_ASK_PROMPT_ALLOWANCE_SEC
    monkeypatch.setattr(settings, "dropin_ring_timeout_sec", 30.0, raising=False)
    r = await h.handle_confirmation("core.dropin_invite", {"initiator_room": "office", "ask_id": ask}, True,
                                    ctx_for("kitchen", app), None)
    assert r.dropin_action is None and r.text == "That call has ended."
    # The caller gave up (a phone: expired by its own wait).
    ask = dropin_common.note_ask(app, "kitchen", "phone-moma0001")
    dropin_common.settle_ask(app, "kitchen", ask, dropin_common.ASK_EXPIRED)
    r = await h.handle_confirmation("core.dropin_invite", {"initiator_room": "phone-moma0001", "ask_id": ask,
                                    "phone": True, "caller_label": "Mom"}, True, ctx_for("kitchen", app), None)
    assert r.text == "That call has ended."


async def test_a_phone_is_named_by_its_person_never_its_id():
    """Testing F-3."""
    import time

    from domovoi import dropin_common

    app = make_app()
    h = DropInHandler()
    for label, said in (("Mom", "Okay, connecting you with Mom."), (None, "Okay, connecting you with a phone.")):
        ask = dropin_common.note_ask(app, "kitchen", "phone-android-moma0001")
        r = await h.handle_confirmation(
            "core.dropin_invite", {"initiator_room": "phone-android-moma0001", "ask_id": ask, "phone": True,
                                   "caller_label": label, "expires_at": time.time() + 30}, True, ctx_for("kitchen", app), None)
        assert r.text == said and "moma0001" not in r.text and "moma0001" not in (r.dropin_peer_label or "")


def test_tool_schema_shape():
    h = DropInHandler()
    assert h.name == "dropin"
    assert h.requires_network == "no"
    assert h.tool_schema["name"] == "dropin"
    assert set(h.tool_schema["parameters"]["properties"]) == {"room", "action"}


async def test_execute_from_tool_start_and_end(rooms_office_kitchen):
    app = make_app(active={"office": 1, "kitchen": 1}, fd={"office": True, "kitchen": True})
    h = DropInHandler()
    r = await h.execute_from_tool({"action": "start", "room": "kitchen"}, ctx_for("office", app), None)
    assert r.dropin_action == "request" and r.dropin_room == "kitchen"

    app2 = make_app(dropins={"office": {"peer": "kitchen"}})
    r2 = await h.execute_from_tool({"action": "end"}, ctx_for("office", app2), None)
    assert r2.dropin_action == "end"


# ─── Streaming relay + teardown ──────────────────────────────────────────────


async def test_relay_pairs_forwards_and_tears_down(monkeypatch):
    # Disable the silence watchdog so the test doesn't spawn a timer task.
    monkeypatch.setattr(settings, "dropin_silence_timeout_sec", 0.0, raising=False)
    app = make_app(fd={"office": True, "kitchen": True})
    a = StreamSession(FakeWS(app), "office")
    b = StreamSession(FakeWS(app), "kitchen")
    app.state.active_sessions["office"] = a
    app.state.active_sessions["kitchen"] = b

    await a._begin_dropin(b)

    # Both ends got the soft "connected" chime.
    from domovoi.dropin_chimes import END_CHIME_PCM, START_CHIME_PCM
    assert START_CHIME_PCM in a.ws.sent_bytes
    assert START_CHIME_PCM in b.ws.sent_bytes

    # Paired both directions + recorded in active_dropins.
    assert a.dropin_peer is b and b.dropin_peer is a
    assert app.state.active_dropins["office"]["peer"] == "kitchen"
    assert app.state.active_dropins["office"]["initiator"] is True
    assert app.state.active_dropins["kitchen"]["initiator"] is False

    # Each side got a dropin_start with the forced 16 kHz inbound rate.
    starts_a = [json.loads(t) for t in a.ws.sent_text if '"dropin_start"' in t]
    starts_b = [json.loads(t) for t in b.ws.sent_text if '"dropin_start"' in t]
    assert starts_a and starts_a[0]["audio_sample_rate"] == 16000
    assert starts_a[0]["peer_room"] == "kitchen"
    assert starts_a[0]["full_duplex"] is True
    assert starts_b and starts_b[0]["peer_room"] == "office"

    # Relay: A's mic frame is forwarded to B and NOT buffered for STT.
    await a._on_audio(b"\x01\x02\x03\x04")
    assert b.ws.sent_bytes[-1] == b"\x01\x02\x03\x04"
    assert len(a.audio_buf) == 0

    # Mid-call command capture: an active utterance buffers (for "hang up"
    # STT) instead of relaying.
    a.utterance_active = True
    await a._on_audio(b"\xaa\xbb")
    assert bytes(a.audio_buf) == b"\xaa\xbb"
    assert b"\xaa\xbb" not in b.ws.sent_bytes
    a.utterance_active = False
    a.audio_buf.clear()

    # Teardown clears both sides + emits the end chime then dropin_end to each.
    await a._end_dropin(ended_by="office")
    assert a.dropin_peer is None and b.dropin_peer is None
    assert "office" not in app.state.active_dropins
    assert "kitchen" not in app.state.active_dropins
    assert END_CHIME_PCM in a.ws.sent_bytes
    assert END_CHIME_PCM in b.ws.sent_bytes
    assert any('"dropin_end"' in t for t in a.ws.sent_text)
    assert any('"dropin_end"' in t for t in b.ws.sent_text)


async def test_begin_refused_when_already_paired(monkeypatch):
    monkeypatch.setattr(settings, "dropin_silence_timeout_sec", 0.0, raising=False)
    app = make_app(fd={"office": True, "kitchen": True, "garage": True})
    a = StreamSession(FakeWS(app), "office")
    b = StreamSession(FakeWS(app), "kitchen")
    c = StreamSession(FakeWS(app), "garage")
    for s in (a, b, c):
        app.state.active_sessions[s.room_id] = s

    await a._begin_dropin(b)
    # A is already in a call; a second begin (A↔C) must be refused without
    # disturbing the existing A↔B pairing.
    await a._begin_dropin(c)
    assert a.dropin_peer is b
    assert c.dropin_peer is None
    assert "garage" not in app.state.active_dropins

    await a._end_dropin(ended_by="office")


async def test_relay_failure_tears_down(monkeypatch):
    monkeypatch.setattr(settings, "dropin_silence_timeout_sec", 0.0, raising=False)
    app = make_app(fd={"office": True, "kitchen": True})
    a = StreamSession(FakeWS(app), "office")
    b = StreamSession(FakeWS(app), "kitchen")
    app.state.active_sessions["office"] = a
    app.state.active_sessions["kitchen"] = b
    await a._begin_dropin(b)

    # Make B's socket dead — a relay send failure must tear the call down
    # on BOTH sides rather than stream into a void.
    async def boom(_):
        raise ConnectionError("peer gone")

    b.ws.send_bytes = boom
    await a._on_audio(b"\x01\x02")
    assert a.dropin_peer is None and b.dropin_peer is None
    assert "office" not in app.state.active_dropins


# ─── Echo mitigation: relay noise gate + in-call volume trim ─────────────────


def test_pcm_dbfs_levels():
    from domovoi.streaming import _pcm_dbfs

    assert _pcm_dbfs(b"") <= -120.0
    assert _pcm_dbfs(b"\x00\x00" * 16) <= -120.0  # silence
    loud = array.array("h", [20000] * 16).tobytes()
    assert _pcm_dbfs(loud) > -20.0


async def test_relay_noise_gate(monkeypatch):
    monkeypatch.setattr(settings, "dropin_silence_timeout_sec", 0.0, raising=False)
    monkeypatch.setattr(settings, "dropin_relay_gate_dbfs", -55.0, raising=False)
    app = make_app(fd={"office": True, "kitchen": True})
    a = StreamSession(FakeWS(app), "office")
    b = StreamSession(FakeWS(app), "kitchen")
    app.state.active_sessions["office"] = a
    app.state.active_sessions["kitchen"] = b
    await a._begin_dropin(b)

    loud = array.array("h", [12000] * 32).tobytes()
    silent = b"\x00\x00" * 32

    n0 = len(b.ws.sent_bytes)
    await a._on_audio(loud)
    assert b.ws.sent_bytes[-1] == loud          # above gate → relayed
    assert len(b.ws.sent_bytes) == n0 + 1
    t_after_loud = a._dropin_last_audio

    await a._on_audio(silent)
    assert len(b.ws.sent_bytes) == n0 + 1       # below gate → NOT relayed
    assert a._dropin_last_audio == t_after_loud  # silence doesn't reset the timer

    await a._end_dropin(ended_by="office")


# ─── Admin endpoints (/v1/admin/dropin/*) ────────────────────────────────────


ADMIN = "admin-token"


def _as_admin(monkeypatch) -> dict[str, str]:
    """An admin exists and this is its Bearer. The HTTP start is on the
    security tier (CORE-14): no pre-setup grace, so these drive it the way
    the dashboard does after setup."""
    from domovoi.tests.auth_testkit import bearer, install_fake_db

    install_fake_db(monkeypatch, admin=True, sessions={ADMIN})
    return bearer(ADMIN)


def _seed_two_rooms(app, *, fd_kitchen=True):
    """Register office+kitchen as live sessions on a real app for admin tests."""
    a = StreamSession(FakeWS(app), "office")
    b = StreamSession(FakeWS(app), "kitchen")
    app.state.active_sessions = {"office": a, "kitchen": b}
    app.state.satellite_full_duplex = {"office": True, "kitchen": fd_kitchen}
    app.state.active_dropins = {}
    return a, b


@requires_db
async def test_admin_dropin_start_happy(monkeypatch):
    monkeypatch.setattr(settings, "dropin_silence_timeout_sec", 0.0, raising=False)
    from domovoi.main import app

    auth = _as_admin(monkeypatch)
    async with app.router.lifespan_context(app):
        a, b = _seed_two_rooms(app)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            r = await client.post(
                "/v1/admin/dropin/start",
                json={"initiator_room": "office", "target_room": "kitchen"},
                headers=auth,
            )
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "active"
        assert a.dropin_peer is b and b.dropin_peer is a
        await a._end_dropin(ended_by="office")


@requires_db
async def test_admin_dropin_start_404_when_target_offline(monkeypatch):
    from domovoi.main import app

    auth = _as_admin(monkeypatch)
    async with app.router.lifespan_context(app):
        _seed_two_rooms(app)
        del app.state.active_sessions["kitchen"]  # provisioned in fd but not connected
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            r = await client.post(
                "/v1/admin/dropin/start",
                json={"initiator_room": "office", "target_room": "kitchen"},
                headers=auth,
            )
        assert r.status_code == 404


@requires_db
async def test_admin_dropin_start_409_when_no_aec(monkeypatch):
    from domovoi.main import app

    auth = _as_admin(monkeypatch)
    async with app.router.lifespan_context(app):
        _seed_two_rooms(app, fd_kitchen=False)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            r = await client.post(
                "/v1/admin/dropin/start",
                json={"initiator_room": "office", "target_room": "kitchen"},
                headers=auth,
            )
        assert r.status_code == 409
        assert r.json()["detail"] == "target_no_aec"


@requires_db
async def test_admin_dropin_end_happy_and_404(monkeypatch):
    monkeypatch.setattr(settings, "dropin_silence_timeout_sec", 0.0, raising=False)
    from domovoi.main import app

    async with app.router.lifespan_context(app):
        a, b = _seed_two_rooms(app)
        await a._begin_dropin(b)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            r = await client.post("/v1/admin/dropin/end", json={"room_id": "kitchen"})
            assert r.status_code == 200, r.text
            assert r.json() == {"ended": True, "peer": "office"}
            assert a.dropin_peer is None and b.dropin_peer is None
            # Second end on a room no longer in a call → 404.
            r2 = await client.post("/v1/admin/dropin/end", json={"room_id": "kitchen"})
            assert r2.status_code == 404


# ─── CORE-2: the HTTP start rings the room when told to ──────────────────


class _RoomDouble:
    """A satellite session as ``admin_dropin_start`` uses it: something
    that can be rung, or bridged, and remembers which happened."""

    def __init__(self, room_id):
        self.room_id = room_id
        self.dropin_peer = None
        self.rung_by = []
        self.bridged_with = []

    async def _prompt_target_for_dropin(self, target):
        target.rung_by.append(self.room_id)

    async def _begin_dropin(self, peer, *, rooms=(), still_wanted=None):
        self.bridged_with.append(peer.room_id)
        self.dropin_peer = peer
        peer.dropin_peer = self


def _two_room_doubles(monkeypatch):
    from domovoi.main import app

    office, kitchen = _RoomDouble("office"), _RoomDouble("kitchen")
    monkeypatch.setattr(
        app.state, "active_sessions", {"office": office, "kitchen": kitchen},
        raising=False,
    )
    monkeypatch.setattr(
        app.state, "satellite_full_duplex", {"office": True, "kitchen": True},
        raising=False,
    )
    monkeypatch.setattr(app.state, "active_dropins", {}, raising=False)
    monkeypatch.setattr(app.state, "pending_dropins", {}, raising=False)
    return app, office, kitchen


async def test_http_start_in_ring_mode_rings_and_opens_nothing(monkeypatch):
    """``dropin_accept_mode='ring'``: a dashboard click asks the room
    instead of opening its microphone. No bridge exists until someone
    there answers their own satellite."""
    from domovoi.main import _AdminDropInStartBody, admin_dropin_start

    monkeypatch.setattr(settings, "dropin_accept_mode", "ring", raising=False)
    app, office, kitchen = _two_room_doubles(monkeypatch)

    out = await admin_dropin_start(
        _AdminDropInStartBody(initiator_room="office", target_room="kitchen")
    )

    assert out["status"] == "ringing"
    assert kitchen.rung_by == ["office"]
    assert office.bridged_with == [] and kitchen.bridged_with == []
    assert office.dropin_peer is None and kitchen.dropin_peer is None
    assert app.state.active_dropins == {}


async def test_http_start_in_auto_mode_still_opens_immediately(monkeypatch):
    """The default is unchanged: a dashboard click is its own consent."""
    from domovoi.main import _AdminDropInStartBody, admin_dropin_start

    monkeypatch.setattr(settings, "dropin_accept_mode", "auto", raising=False)
    _app, office, kitchen = _two_room_doubles(monkeypatch)

    out = await admin_dropin_start(
        _AdminDropInStartBody(initiator_room="office", target_room="kitchen")
    )

    assert out["status"] == "active"
    assert office.bridged_with == ["kitchen"]
    assert kitchen.rung_by == []


async def test_spoken_start_in_ring_mode_says_it_is_asking(
    rooms_office_kitchen, monkeypatch
):
    monkeypatch.setattr(settings, "dropin_accept_mode", "ring", raising=False)
    app = make_app(
        active={"office": 1, "kitchen": 1}, fd={"office": True, "kitchen": True}
    )
    r = DropInHandler()._start("kitchen", ctx_for("office", app))
    assert r.dropin_action == "request"
    assert "asking" in r.text.lower()


# ─── the open snapshot names a phone leg "phone" ──────────────────────────


@requires_db
@pytest.mark.asyncio
async def test_admin_snapshot_names_a_phone_leg_phone() -> None:
    """The snapshot is open: a phone in a drop-in call is shown as "phone",
    never by its device id."""
    from domovoi.main import app

    transport = ASGITransport(app=app)
    async with app.router.lifespan_context(app):
        app.state.active_sessions = {"kitchen": object()}
        app.state.active_dropins = {
            "phone-android-1a2b": {"peer": "kitchen", "initiator": True, "started_at": 1.0},
            "kitchen": {"peer": "phone-android-1a2b", "initiator": False, "started_at": 1.0},
        }
        try:
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                r = await client.get("/v1/admin/snapshot")
        finally:
            app.state.active_dropins = {}
            app.state.active_sessions = {}
        assert r.status_code == 200, r.text
        assert r.json()["active_dropins"] == [
            {"initiator": "phone", "target": "kitchen", "started_at": 1.0}
        ]
        assert "android-1a2b" not in r.text
