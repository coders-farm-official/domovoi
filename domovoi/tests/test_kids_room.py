"""Kids' room listen-in (1.6.0): who may listen, the 30-minute limit and
renew, the chime, the light, the log and its readers, and that nothing is
recorded. domovoi/kids_room.py, domovoi/kids_listen.py, the core's
/v1/kids-listen socket and the drop-in gates into a kids' room.

The auth matrix: a parent, an admin, a non-parent adult, a child, a guest
(no device key), a shared screen, another person's phone (claimed after
the admin picked the parent, without an approval), and a self-asserted id.
"""

from __future__ import annotations

import array
import asyncio
import hashlib
import json
import re
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import text

from domovoi import admin_auth, kids_room, satellite_abilities
from domovoi.config import settings
from domovoi.db.session import session_scope
from domovoi.dropin_chimes import END_CHIME_PCM, START_CHIME_PCM
from domovoi.kids_listen import KidsListenSession, listen_feasibility, listen_sign
from domovoi.tests.auth_testkit import make_request
from domovoi.tests.conftest import requires_db

pytestmark = requires_db

ROOT = Path(__file__).resolve().parents[2]
KEY_HEADER = "X-Domovoi-Device-Key"


def _h(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


async def _house(s) -> dict[str, int]:
    """A nursery whose parent is Sam; Alex is an adult who isn't a parent;
    Kit is a child. Phones: Sam's (claimed before the pick), Alex's, Kit's,
    the kitchen tablet (a shared screen), an unclaimed phone, and a phone
    that claimed Sam AFTER the pick with no approval."""
    await s.execute(text("INSERT INTO rooms (room_id, name) VALUES ('nursery', 'Nursery'), ('kitchen', 'Kitchen')"))
    ids = {}
    for name, child in (("Sam", False), ("Alex", False), ("Kit", True)):
        ids[name] = (await s.execute(
            text("INSERT INTO people (name, is_child) VALUES (:n, :c) RETURNING id"), {"n": name, "c": child},
        )).scalar_one()
    devices = [
        ("sam-phone", "Sam's phone", ids["Sam"], False, "now() - interval '1 day'"),
        ("alex-phone", "Alex's phone", ids["Alex"], False, "now() - interval '1 day'"),
        ("kit-phone", "Kit's phone", ids["Kit"], False, "now() - interval '1 day'"),
        ("tablet", "Kitchen tablet", None, True, "NULL"),
        ("spare-phone", "Spare phone", None, False, "NULL"),
    ]
    for dev, name, owner, shared, claimed in devices:
        await s.execute(
            text("INSERT INTO devices (device_id, name, platform, owner_person_id, shared_screen, "
                 f"device_key_hash, owner_claimed_at) VALUES (:d, :n, 'android', :o, :sh, :k, {claimed})"),
            {"d": dev, "n": name, "o": owner, "sh": shared, "k": _h(f"key-{dev}")},
        )
    await kids_room.save_room(s, "nursery", enabled=True, chime=True, parents=[ids["Sam"]])
    # Picked a moment ago; the late claim comes after it.
    await s.execute(text("UPDATE kids_room_parents SET devices_confirmed_at = now() - interval '1 hour'"))
    await s.execute(
        text("INSERT INTO devices (device_id, name, platform, owner_person_id, device_key_hash, owner_claimed_at) "
             "VALUES ('late-phone', 'Late phone', 'android', :o, :k, now())"),
        {"o": ids["Sam"], "k": _h("key-late-phone")},
    )
    await s.commit()
    return ids


async def _who(s, device: str | None, *, admin: bool = False, monkeypatch=None, extra=None):
    headers = dict(extra or {})
    if device is not None:
        headers[KEY_HEADER] = f"key-{device}"
    if monkeypatch is not None:
        async def fake_check(request, session=None, **kw):
            return "ok" if admin else "no-auth"
        monkeypatch.setattr(admin_auth, "check_admin_request", fake_check)
    return await kids_room.listener_from(make_request(headers), s)


# ─── The auth matrix ─────────────────────────────────────────────────────


async def test_auth_matrix(db_session, monkeypatch):
    s = db_session
    await _house(s)

    async def code_for(device, admin=False, extra=None):
        who = await _who(s, device, admin=admin, monkeypatch=monkeypatch, extra=extra)
        _, code = await kids_room.authorize(s, "nursery", who)
        return code

    assert await code_for("sam-phone") is None                          # a parent
    assert await code_for("alex-phone", admin=True) is None             # an admin, keyed device
    assert await code_for("alex-phone") == kids_room.NOT_ALLOWED        # an adult who isn't a parent
    assert await code_for("kit-phone") == kids_room.NOT_ALLOWED         # a child
    assert await code_for(None) == kids_room.DEVICE_KEY_MISSING         # a guest / keyless
    assert await code_for(None, admin=True) == kids_room.DEVICE_KEY_MISSING   # admin, no device
    assert await code_for("tablet", admin=True) == kids_room.SHARED_SCREEN   # shared screen, even admin
    assert await code_for("spare-phone") == kids_room.NOT_ALLOWED       # an unclaimed phone
    # Another phone that claimed Sam after the pick, unapproved.
    assert await code_for("late-phone") == kids_room.PARENT_DEVICE_UNCONFIRMED
    # Self-asserted ids are ignored: naming Sam's phone without its key.
    assert await code_for(None, extra={"X-Device-Id": "sam-phone"}) == kids_room.DEVICE_KEY_MISSING
    # A wrong key is no key.
    who = await kids_room.listener_from(make_request({KEY_HEADER: "guess"}), s)
    assert who.device_id is None
    # Not a kids' room at all.
    who = await _who(s, "sam-phone", monkeypatch=monkeypatch)
    assert (await kids_room.authorize(s, "kitchen", who))[1] == kids_room.NOT_KIDS_ROOM


async def test_late_claim_counts_after_allow_devices_or_an_approval(db_session, monkeypatch):
    s = db_session
    ids = await _house(s)
    who = await _who(s, "late-phone", monkeypatch=monkeypatch)
    assert (await kids_room.authorize(s, "nursery", who))[1] == kids_room.PARENT_DEVICE_UNCONFIRMED
    # An approved claim request whose collection is this claim.
    await s.execute(
        text("INSERT INTO claim_requests (id, kind, person_id, asker_device_id, asker_name, asker_kind, "
             "match_code, expires_at, status, collected_at) SELECT 'cr_' || repeat('a', 24), 'claim', :p, "
             "'late-phone', 'Late phone', 'android', '1234', now(), 'collected', owner_claimed_at "
             "FROM devices WHERE device_id = 'late-phone'"),
        {"p": ids["Sam"]},
    )
    assert (await kids_room.authorize(s, "nursery", who))[1] is None
    await s.execute(text("DELETE FROM claim_requests"))
    assert (await kids_room.authorize(s, "nursery", who))[1] == kids_room.PARENT_DEVICE_UNCONFIRMED
    assert await kids_room.confirm_devices(s, "nursery", ids["Sam"])
    assert (await kids_room.authorize(s, "nursery", who))[1] is None


async def test_a_child_cannot_be_a_parent_and_marking_one_removes_them(db_session):
    s = db_session
    ids = await _house(s)
    with pytest.raises(kids_room.SettingsError) as e:
        await kids_room.save_room(s, "nursery", enabled=True, chime=True, parents=[ids["Kit"]])
    assert e.value.code == "child_as_parent"
    await s.rollback()
    assert await kids_room.set_child(s, ids["Sam"], True)
    left = (await s.execute(text("SELECT count(*) FROM kids_room_parents"))).scalar_one()
    assert left == 0


async def test_listenable_rooms_for_the_phone(db_session, monkeypatch):
    s = db_session
    await _house(s)
    sam = await _who(s, "sam-phone", monkeypatch=monkeypatch)
    assert [r["room_id"] for r in await kids_room.listenable_rooms(s, sam) if r["allowed"]] == ["nursery"]
    alex = await _who(s, "alex-phone", monkeypatch=monkeypatch)
    assert await kids_room.listenable_rooms(s, alex) == []


# ─── The socket: gates before anything opens ─────────────────────────────


async def test_kids_listen_socket_refuses_before_anything_opens(db_session, monkeypatch):
    from domovoi.main import kids_listen
    from domovoi.tests.test_ws_gates import Upgrade

    await _house(db_session)

    # No household credential: closed 1008, nothing logged.
    up = Upgrade()
    up.disconnect()
    await asyncio.wait_for(kids_listen(up.ws, "nursery"), timeout=5)
    assert up.close_code == 1008 and up.error_code() in ("unauthorized", "setup_required")

    async def admitted(ws):
        return "ok"
    monkeypatch.setattr(admin_auth, "live_mic_websocket_admission", admitted)

    async def no_admin(request, session=None, **kw):
        return "no-auth"
    monkeypatch.setattr(admin_auth, "check_admin_request", no_admin)
    kids_room.reset_refusal_log_limit()

    # A household phone that isn't a parent: refused AND written to the log.
    up = Upgrade(headers={KEY_HEADER: "key-alex-phone"})
    up.disconnect()
    await asyncio.wait_for(kids_listen(up.ws, "nursery"), timeout=5)
    assert up.close_code == 1008 and up.error_code() == kids_room.NOT_ALLOWED
    async with session_scope() as s:
        rows = await kids_room.read_log(s)
    assert [(r["kind"], r["device_name"], r["end_reason"]) for r in rows] == [
        ("refused", "Alex's phone", "not_allowed")]

    # A caller on the public internet never gets as far as the check.
    up = Upgrade(headers={KEY_HEADER: "key-sam-phone"}, client_host="203.0.113.9")
    up.disconnect()
    await asyncio.wait_for(kids_listen(up.ws, "nursery"), timeout=5)
    assert up.error_code() == "not_home_network"


async def test_kids_listen_socket_refuses_an_unreadable_client_address(db_session):
    """R8-KIDS-3: the home check fails closed, like the calls sockets."""
    from domovoi.main import kids_listen
    from domovoi.tests.test_ws_gates import Upgrade

    await _house(db_session)
    for host in ("", "not-an-address", "203.0.113.9"):
        up = Upgrade(headers={KEY_HEADER: "key-sam-phone"}, client_host=host)
        up.disconnect()
        await asyncio.wait_for(kids_listen(up.ws, "nursery"), timeout=5)
        assert up.close_code == 1008 and up.error_code() == "not_home_network", host


async def test_ordinary_dropin_into_a_kids_room_is_refused(db_session, monkeypatch):
    from fastapi import HTTPException

    from domovoi import main as core_main
    from domovoi.clients import mpd as mpd_module
    from domovoi.handlers.dropin import DropInHandler
    from domovoi.models import Context
    from domovoi.tests.test_ws_gates import Upgrade

    await _house(db_session)
    app = SimpleNamespace(state=SimpleNamespace(
        active_sessions={"kitchen": 1, "nursery": 1},
        satellite_full_duplex={"kitchen": True, "nursery": True},
        active_dropins={}, pending_dropins={}, dropin_lock=asyncio.Lock(),
    ))
    monkeypatch.setattr(mpd_module, "_room_ports", {"kitchen": (6600, 8001), "nursery": (6601, 8002)})
    ctx = Context(session_id=uuid4(), room_id="kitchen", online=True, app=app)
    r = await DropInHandler()._start_checked("the nursery", ctx)
    assert not getattr(r, "dropin_action", None)
    # Said with the room's own name (Settings' "Nursery"), not its id.
    assert r.text == "The Nursery is a kids' room. Only its parents or an admin can listen in, from the phone app."
    # The kitchen is not a kids' room: an ordinary drop-in still asks.
    ctx2 = Context(session_id=uuid4(), room_id="nursery", online=True, app=app)
    r2 = await DropInHandler()._start_checked("the kitchen", ctx2)
    assert r2.dropin_action == "request"

    # The dashboard's "start call".
    monkeypatch.setattr(core_main.app, "state", app.state)
    with pytest.raises(HTTPException) as e:
        await core_main.admin_dropin_start(core_main._AdminDropInStartBody(
            initiator_room="kitchen", target_room="nursery"))
    assert e.value.status_code == 409 and e.value.detail == "kids_room"
    # Nor with the kids' room as the "initiator": that opens its microphone too.
    with pytest.raises(HTTPException) as e:
        await core_main.admin_dropin_start(core_main._AdminDropInStartBody(
            initiator_room="nursery", target_room="kitchen"))
    assert e.value.status_code == 409 and e.value.detail == "kids_room"

    # A phone's /v1/dropin.
    async def admitted(ws):
        return "ok"
    monkeypatch.setattr(admin_auth, "live_mic_websocket_admission", admitted)
    up = Upgrade(app=app)
    up.disconnect()
    await asyncio.wait_for(core_main.phone_dropin(up.ws, "nursery"), timeout=5)
    assert up.error_code() == "kids_room"
    assert app.state.active_dropins == {}


# ─── The session: chime, light, limit, renew, log ────────────────────────


def _app():
    return SimpleNamespace(state=SimpleNamespace(
        active_sessions={}, satellite_full_duplex={}, active_dropins={}, pending_dropins={},
        dropin_lock=asyncio.Lock(), resumable_music={}, pending_music_start={},
        satellite_voice={}, satellite_volume={},
    ))


class FakeWS:
    def __init__(self, app):
        self.app = app
        self.sent_bytes: list[bytes] = []
        self.sent_text: list[str] = []
        self.inbox: asyncio.Queue = asyncio.Queue()
        self.closed = False

    async def accept(self):
        pass

    async def receive(self):
        return await self.inbox.get()

    async def send_bytes(self, b):
        self.sent_bytes.append(b)

    async def send_text(self, t):
        self.sent_text.append(t)

    async def close(self, *a, **k):
        self.closed = True

    def frames(self, kind):
        return [json.loads(t) for t in self.sent_text if f'"{kind}"' in t]

    def feed(self, payload):
        self.inbox.put_nowait({"type": "websocket.receive", "text": json.dumps(payload)})


@pytest.fixture
def quiet(monkeypatch):
    monkeypatch.setattr(settings, "dropin_silence_timeout_sec", 0.0, raising=False)
    monkeypatch.setattr(settings, "dropin_relay_gate_dbfs", -120.0, raising=False)
    monkeypatch.setattr(settings, "dropin_accept_mode", "ring", raising=False)   # ignored by a listen-in


def _pi(app, *, light=True, hello=None, board=None):
    """The nursery's device: a Pi (with or without a working light), or
    with ``hello`` any device (a phone in room mode), ``board`` its board."""
    from domovoi.streaming import StreamSession

    pi = StreamSession(FakeWS(app), "nursery")
    if hello is None:
        hello = {"supports_full_duplex": True}
        if light:
            hello["listen_light"] = True
    pi.abilities = satellite_abilities.from_hello(hello, room_id="nursery")
    if board is not None:
        pi.board = board
    app.state.active_sessions["nursery"] = pi
    app.state.satellite_full_duplex["nursery"] = True
    return pi


#: A phone in room mode: a screen, echo cancellation, no light.
ROOM_PHONE_HELLO = {"supports": ["room_display", "full_duplex"], "supports_full_duplex": True}


async def _start(db, *, device="sam-phone", chime=True, hello=None):
    async with session_scope() as s:
        if not chime:
            await s.execute(text("UPDATE kids_rooms SET chime = false"))
        room = await kids_room.get_kids_room(s, "nursery")
        who = await kids_room._listener_for_device(s, device, admin=False)
    app = _app()
    pi = _pi(app, hello=hello)
    phone = KidsListenSession(FakeWS(app), phone_id="phone-sam", room=room, listener=who)

    async def resolve(s):
        return await kids_room._listener_for_device(s, device, admin=False)
    phone.resolve_listener = resolve
    task = asyncio.create_task(phone.run())
    for _ in range(300):
        await asyncio.sleep(0.01)
        if phone.ws.closed or phone.ws.frames("listen_start"):
            break
    return app, pi, phone, task


async def _log_rows():
    async with session_scope() as s:
        return await kids_room.read_log(s)


async def test_chime_on_by_default_light_on_and_never_rings(db_session, quiet):
    await _house(db_session)
    app, pi, phone, task = await _start(db_session)
    assert phone.dropin_peer is pi
    start = phone.ws.frames("listen_start")[0]
    assert start["chime"] is True and start["limit_sec"] == kids_room.LISTEN_LIMIT_SEC
    # The room's satellite: the call frame says listen_in (the steady light),
    # and it heard the connected chime. No ring prompt, whatever the mode.
    room_start = [json.loads(t) for t in pi.ws.sent_text if '"dropin_start"' in t]
    assert room_start and room_start[0]["listen_in"] is True
    assert START_CHIME_PCM in pi.ws.sent_bytes
    assert not app.state.pending_dropins
    # Talk-back reaches the room.
    loud = array.array("h", [12000] * 32).tobytes()
    phone.ws.inbox.put_nowait({"type": "websocket.receive", "bytes": loud})
    await asyncio.sleep(0.05)
    assert pi.ws.sent_bytes[-1] == loud
    # No silence watchdog on a listen-in.
    assert pi._dropin_silence_task is None and phone._dropin_silence_task is None
    phone.ws.feed({"type": "listen_end"})
    await asyncio.wait_for(task, timeout=3)
    assert END_CHIME_PCM in pi.ws.sent_bytes
    rows = await _log_rows()
    assert rows[0]["kind"] == "listen" and rows[0]["person_name"] == "Sam"
    assert rows[0]["device_name"] == "Sam's phone" and rows[0]["end_reason"] == "ended"
    assert rows[0]["chime"] is True and rows[0]["ended_at"]


async def test_chime_off_when_an_admin_turns_it_off(db_session, quiet):
    await _house(db_session)
    app, pi, phone, task = await _start(db_session, chime=False)
    assert phone.ws.frames("listen_start")[0]["chime"] is False
    assert START_CHIME_PCM not in pi.ws.sent_bytes
    # The light is NOT switchable: the frame still says listen_in.
    assert [json.loads(t) for t in pi.ws.sent_text if '"dropin_start"' in t][0]["listen_in"] is True
    phone.ws.feed({"type": "dropin_end"})
    await asyncio.wait_for(task, timeout=3)
    assert END_CHIME_PCM not in pi.ws.sent_bytes
    # The listener's phone still hears its own chimes.
    assert START_CHIME_PCM in phone.ws.sent_bytes


async def test_an_ordinary_phone_dropin_carries_no_listen_in(quiet, monkeypatch):
    from domovoi.phone_dropin import PhoneDropinSession

    async def ordinary(_room_id):
        return False

    # The room here is not a kids' room (pairing asks).
    monkeypatch.setattr(kids_room, "is_kids_room", ordinary)
    app = _app()
    pi = _pi(app)
    monkey = PhoneDropinSession(FakeWS(app), phone_id="phone-x", target_room="nursery")
    await monkey._begin_dropin(pi)
    frame = [json.loads(t) for t in pi.ws.sent_text if '"dropin_start"' in t][0]
    assert "listen_in" not in frame
    assert START_CHIME_PCM in pi.ws.sent_bytes
    await pi._end_dropin(ended_by="test")


async def test_no_light_is_not_refused_and_the_sign_says_what_shows(quiet):
    # Owner, 2026-12-07: a room may be a phone in room mode with no light.
    # Nothing is refused for a missing light; the sign says what the room
    # will see instead.
    cases = (
        ({"light": True}, "light"),
        ({"light": False}, "none"),
        ({"hello": ROOM_PHONE_HELLO}, "screen"),
        ({"hello": {"supports": ["full_duplex"], "supports_full_duplex": True}, "board": "linux_pc"}, "tray"),
        ({"hello": {"supports": ["full_duplex"], "supports_full_duplex": True}, "board": "windows_pc"}, "tray"),
    )
    for kwargs, sign in cases:
        app = _app()
        target = _pi(app, **kwargs)
        assert listen_feasibility(app, "phone-sam", "nursery") == "ok", kwargs
        assert listen_sign(target) == sign, kwargs
        assert sign in kids_room.LISTEN_SIGNS
    # The code is gone from the server (an app may still map it; harmless).
    for rel in ("domovoi/kids_listen.py", "domovoi/kids_room.py", "domovoi/phone_dropin.py"):
        assert "target_no_light" not in (ROOT / rel).read_text(encoding="utf-8"), rel


async def test_a_room_mode_phone_is_listened_to_and_told_who(db_session, quiet):
    await _house(db_session)
    app, room, phone, task = await _start(db_session, hello=ROOM_PHONE_HELLO)
    assert phone.dropin_peer is room
    assert phone.ws.frames("listen_start")
    # The room phone's dropin_start: listen_in and who listens, so its
    # screen can say "Sam is listening"; peer_label too, for an app that
    # doesn't know listen_in yet ("Drop-in with Sam", not a phone id).
    start = [json.loads(t) for t in room.ws.sent_text if '"dropin_start"' in t][0]
    assert start["listen_in"] is True
    assert start["listener"] == "Sam" and start["peer_label"] == "Sam"
    # The chime and the log are as on a satellite with a light.
    assert START_CHIME_PCM in room.ws.sent_bytes
    phone.ws.feed({"type": "listen_end"})
    await asyncio.wait_for(task, timeout=3)
    assert END_CHIME_PCM in room.ws.sent_bytes
    rows = await _log_rows()
    assert rows[0]["kind"] == "listen" and rows[0]["person_name"] == "Sam" and rows[0]["chime"] is True


async def test_an_admin_with_no_person_is_a_phone_on_the_room_screen(quiet, monkeypatch):
    from domovoi.kids_listen import KidsListenSession as S

    async def allowed(_s, _room_id, _who):
        return None, None

    async def same_listener(_self, _s):
        return _self.listener

    # Still allowed when pairing asks again.
    monkeypatch.setattr(kids_room, "authorize", allowed)
    monkeypatch.setattr(S, "resolve_listener", same_listener)
    app = _app()
    room = _pi(app, hello=ROOM_PHONE_HELLO)
    who = kids_room.Listener(device_id="d", device_name="Admin phone", admin=True)
    listen = S(FakeWS(app), phone_id="phone-admin",
               room=kids_room.KidsRoom(room_id="nursery", name="Nursery", chime=True), listener=who)
    await listen._begin_dropin(room)
    start = [json.loads(t) for t in room.ws.sent_text if '"dropin_start"' in t][0]
    assert start["listen_in"] is True and start["listener"] is None and start["peer_label"] == "a phone"
    await room._end_dropin(ended_by="test")


async def test_the_card_reads_each_rooms_sign(db_session, monkeypatch):
    from web.backend.api import kids_rooms as api

    await _house(db_session)
    monkeypatch.setattr(api, "get_cached_snapshot", lambda: {"satellite_listen_sign": {"nursery": "screen"}})
    out = await api.read_settings()
    assert [(r["room_id"], r["listen_sign"]) for r in out["rooms"]] == [("nursery", "screen")]
    # Offline (no word from the core), or a word the card doesn't know: null.
    monkeypatch.setattr(api, "get_cached_snapshot", lambda: {"satellite_listen_sign": {"nursery": "laser"}})
    assert (await api.read_settings())["rooms"][0]["listen_sign"] is None
    monkeypatch.setattr(api, "get_cached_snapshot", lambda: None)
    assert (await api.read_settings())["rooms"][0]["listen_sign"] is None


def test_the_card_says_plainly_what_the_room_sees():
    src = (ROOT / "web" / "static" / "satellites.jsx").read_text(encoding="utf-8")
    fn = src[src.index("const kidsSignText"):src.index("const kidsWho")]
    assert "This room’s device has no light. Listening shows on its screen" in fn
    # The screen part only for a device that has one.
    none_line = [ln for ln in fn.splitlines() if "sign === 'none'" in ln][0]
    assert "screen to show listening" in none_line and "shows on its screen" not in none_line
    assert "kidsSignText(cfg.listen_sign, cfg.chime)" in src


async def test_it_ends_at_the_time_limit(db_session, quiet, monkeypatch):
    # The clock counts from before the log line and the pairing (a few
    # hundred milliseconds here), so the test limit leaves room for them.
    monkeypatch.setattr(kids_room, "LISTEN_LIMIT_SEC", 2.0)
    monkeypatch.setattr(kids_room, "EXPIRY_WARNING_SEC", 1.5)
    await _house(db_session)
    app, pi, phone, task = await _start(db_session)
    await asyncio.wait_for(task, timeout=5)
    assert phone.ws.frames("listen_expiring")
    assert phone.ws.frames("listen_time_up")
    assert pi.dropin_peer is None and app.state.active_dropins == {}
    rows = await _log_rows()
    assert rows[0]["end_reason"] == "time_limit" and rows[0]["renewals"] == 0


async def test_renew_is_explicit_and_checked(db_session, quiet, monkeypatch):
    monkeypatch.setattr(kids_room, "LISTEN_LIMIT_SEC", 2.0)
    monkeypatch.setattr(kids_room, "EXPIRY_WARNING_SEC", 0.2)
    await _house(db_session)
    app, pi, phone, task = await _start(db_session)
    await asyncio.sleep(1.2)
    phone.ws.feed({"type": "listen_renew"})
    await asyncio.sleep(1.4)            # past the first limit: still on
    assert phone.ws.frames("listen_renewed") and phone.dropin_peer is pi
    assert not phone.ws.frames("listen_time_up")
    # Sam stops being a parent: the next renew is refused and it ends.
    async with session_scope() as s:
        await s.execute(text("DELETE FROM kids_room_parents"))
    phone.ws.feed({"type": "listen_renew"})
    await asyncio.wait_for(task, timeout=3)
    assert phone.ws.frames("listen_renew_refused")[0]["code"] == kids_room.NOT_ALLOWED
    rows = await _log_rows()
    assert rows[0]["renewals"] == 1 and rows[0]["end_reason"] == "not_allowed"


async def test_a_parent_taken_off_the_room_hears_why(db_session, quiet):
    await _house(db_session)
    app, pi, phone, task = await _start(db_session)
    async with session_scope() as s:
        await s.execute(text("DELETE FROM kids_room_parents WHERE room_id = 'nursery'"))
    assert await phone.still_allowed() is False
    assert phone.stopped_code == "not_allowed" and phone.end_reason == "not_allowed"
    stopped = phone.ws.frames("listen_stopped")[0]
    assert stopped == {"type": "listen_stopped", "code": "not_allowed",
                       "detail": "You're no longer a parent for the Nursery, so listening stopped."}
    phone.ws.feed({"type": "listen_end"})
    await asyncio.wait_for(task, timeout=3)


async def test_the_recheck_closes_with_the_kids_room_code(monkeypatch):
    """run_while_admitted: a `still` that answers a code closes 1008 with
    that code, not the credential reason."""
    monkeypatch.setattr(admin_auth, "LIVE_MIC_RECHECK_SEC", 0.01)
    closed = {}

    class WS:
        async def close(self, code=1000, reason=""):
            closed.update(code=code, reason=reason)

    async def work():
        await asyncio.sleep(5)

    async def still():
        return "not_allowed"

    await asyncio.wait_for(admin_auth.run_while_admitted(WS(), None, work(), still=still), timeout=3)
    assert closed == {"code": 1008, "reason": "not_allowed"}

    async def lost():
        return False
    closed.clear()
    await asyncio.wait_for(admin_auth.run_while_admitted(WS(), None, work(), still=lost), timeout=3)
    assert closed == {"code": 1008, "reason": "household device token or admin session required"}


def test_the_dashboard_drop_in_leaves_kids_rooms_out_and_says_why():
    src = (ROOT / "web" / "static" / "satellites.jsx").read_text(encoding="utf-8")
    body = src[src.index("const OverviewBody"):src.index("const hangUp")]
    # The picker never offers a kids' room.
    assert "&& !kidsNames[p.room_id]" in body
    # The server's `kids_room` is said in words, never as the raw code.
    assert "e.detail.detail === 'kids_room'" in body and "kidsRoomRefusal(kidsNames, [peer, s.room_id])" in body
    words = src[src.index("const kidsRoomRefusal"):src.index("const OverviewBody")]
    assert "is a kids’ room. Only its parents or an admin can listen in, from the phone app." in words
    # A kids' room's own drawer says it can't start one.
    assert "This is a kids’ room, so drop-in calls can’t start here." in src


async def test_the_recheck_ends_a_session_its_listener_lost(db_session, quiet):
    await _house(db_session)
    app, pi, phone, task = await _start(db_session)
    assert await phone.still_allowed() is True
    async with session_scope() as s:
        await s.execute(text("UPDATE devices SET owner_person_id = NULL WHERE device_id = 'sam-phone'"))
    assert await phone.still_allowed() is False
    assert phone.end_reason == "not_allowed"
    phone.ws.feed({"type": "listen_end"})
    await asyncio.wait_for(task, timeout=3)


# ─── The log: tiers, clearing, kept honest by the database ───────────────


async def test_log_read_tiers(db_session, monkeypatch):
    s = db_session
    await _house(s)

    async def tier(device, admin=False):
        async def fake_check(request, session=None, **kw):
            return "ok" if admin else "no-auth"
        monkeypatch.setattr(admin_auth, "check_admin_request", fake_check)
        headers = {KEY_HEADER: f"key-{device}"} if device else {}
        return await kids_room.log_reader(s, make_request(headers))

    assert await tier(None, admin=True) == "admin"
    assert await tier("sam-phone") == "member"        # a parent
    assert await tier("alex-phone") == "member"       # every adult, not only parents
    assert await tier("kit-phone") is None            # a child
    assert await tier("tablet") is None               # a shared screen
    assert await tier("spare-phone") is None          # nobody's phone
    assert await tier(None) is None                   # keyless / a guest


async def test_clearing_is_admin_only_logged_and_kept(db_session):
    s = db_session
    ids = await _house(s)
    room = await kids_room.get_kids_room(s, "nursery")
    sam = await kids_room._listener_for_device(s, "sam-phone", admin=False)
    done = await kids_room.log_start(s, room, sam, expires_at=kids_room.expiry_from_now())
    await kids_room.log_end(s, done, "ended")
    live = await kids_room.log_start(s, room, sam, expires_at=kids_room.expiry_from_now())
    admin = await kids_room._listener_for_device(s, "alex-phone", admin=True)
    assert await kids_room.clear_log(s, admin) == 1
    rows = await kids_room.read_log(s)
    assert [r["kind"] for r in rows] == ["cleared", "listen"]
    assert rows[0]["cleared_count"] == 1 and rows[0]["device_name"] == "Alex's phone"
    assert rows[1]["id"] == live and rows[1]["live"] is True
    # Clearing again never removes the clearing line.
    await kids_room.log_end(s, live, "ended")
    await kids_room.clear_log(s, admin)
    kinds = [r["kind"] for r in await kids_room.read_log(s)]
    assert kinds == ["cleared", "cleared"]
    # The database itself keeps them: a raw delete or edit does nothing.
    await s.execute(text("DELETE FROM kids_listen_log"))
    await s.execute(text("UPDATE kids_listen_log SET cleared_count = 0"))
    rows = await kids_room.read_log(s)
    assert len(rows) == 2 and all(r["cleared_count"] is not None for r in rows)
    assert ids  # the house was set up


async def test_web_clear_needs_an_admin_bearer_and_log_needs_an_adult(db_session):
    from httpx import ASGITransport, AsyncClient

    from web.backend.main import app as web_app

    await _house(db_session)
    async with session_scope() as s:
        await admin_auth.set_password(s, "correct-horse-battery")
        token = await admin_auth.ensure_device_token_row(s)
    household = {admin_auth.DEVICE_TOKEN_HEADER: token, "Origin": "http://test"}
    async with AsyncClient(transport=ASGITransport(app=web_app), base_url="http://test") as c:
        # Changes and clearing: an admin's only (the household token isn't).
        for method, path, body in (("DELETE", "/api/kids-rooms/log", None),
                                   ("PUT", "/api/kids-rooms/nursery", {"enabled": False}),
                                   ("PUT", "/api/kids-rooms/people/1/child", {"is_child": True})):
            r = await c.request(method, path, json=body, headers=household)
            assert r.status_code in (401, 403), (path, r.status_code, r.text)
        assert (await c.get("/api/kids-rooms", headers=household)).status_code == 401
        # The log: a household adult reads it; a child's phone doesn't; no
        # household token is nothing at all.
        r = await c.get("/api/kids-rooms/log", headers={**household, KEY_HEADER: "key-alex-phone"})
        assert r.status_code == 200 and r.json()["can_clear"] is False
        r = await c.get("/api/kids-rooms/log", headers={**household, KEY_HEADER: "key-kit-phone"})
        assert r.status_code == 403 and r.json()["code"] == "not_a_household_adult"
        # The household token's answers set the read-only media cookie
        # (#131, R7F-WEB-1). With it alone the log is never read: 403 (not
        # an adult's phone) while the cookie reads like the household
        # token, 401 once it opens only the media routes (R7F-WEB-2)...
        r = await c.get("/api/kids-rooms/log")
        assert r.status_code in (401, 403), (r.status_code, r.text)
        # ...and with neither the token nor the cookie it is nothing at all.
        c.cookies.clear()
        assert (await c.get("/api/kids-rooms/log")).status_code == 401
        # The phone's list: Sam's phone may listen to the nursery.
        r = await c.get("/api/kids-rooms/mine", headers={**household, KEY_HEADER: "key-sam-phone"})
        assert [x["room_id"] for x in r.json()["rooms"] if x["allowed"]] == ["nursery"]


async def test_kids_room_routes_fail_closed_before_setup_and_work_after(db_session):
    """R8-KIDS-1: who may open a child's room, the chime and the log's
    clearing are the security tier: 501 while the house has no admin."""
    from httpx import ASGITransport, AsyncClient

    from web.backend.main import app as web_app

    ids = await _house(db_session)
    calls = (
        ("GET", "/api/kids-rooms", None),
        ("PUT", "/api/kids-rooms/nursery", {"enabled": True, "chime": False, "parents": [ids["Sam"]]}),
        ("POST", f"/api/kids-rooms/nursery/parents/{ids['Sam']}/allow-devices", None),
        ("PUT", f"/api/kids-rooms/people/{ids['Alex']}/child", {"is_child": False}),
        ("DELETE", "/api/kids-rooms/log", None),
    )
    async with AsyncClient(transport=ASGITransport(app=web_app), base_url="http://test") as c:
        for method, path, body in calls:
            r = await c.request(method, path, json=body, headers={"Origin": "http://test", "X-Requested-With": "domovoi"})
            assert r.status_code == 501, (method, path, r.status_code, r.text)
        # The room is unchanged: the chime is still on.
        async with session_scope() as s:
            assert (await kids_room.read_settings(s))["rooms"][0]["chime"] is True
        async with session_scope() as s:
            await admin_auth.set_password(s, "correct-horse-battery")
            token = await admin_auth.create_session(s, "test")
        admin = {"Authorization": f"Bearer {token}", "Origin": "http://test", "X-Requested-With": "domovoi"}
        for method, path, body in calls:
            r = await c.request(method, path, json=body, headers=admin)
            assert r.status_code == 200, (method, path, r.status_code, r.text)


async def test_device_person_link_before_setup_cannot_make_an_admin_set_parent_device(db_session):
    """R8-KIDS-1: before setup a link with no claim time must not reach a
    kids' room parent's person; any other person still links."""
    from httpx import ASGITransport, AsyncClient

    from web.backend.main import app as web_app

    ids = await _house(db_session)
    hdr = {"Origin": "http://test", "X-Requested-With": "domovoi"}
    async with AsyncClient(transport=ASGITransport(app=web_app), base_url="http://test") as c:
        r = await c.put("/api/devices/spare-phone/person", json={"person_id": ids["Sam"]}, headers=hdr)
        assert r.status_code == 403, r.text
        async with session_scope() as s:
            row = (await s.execute(text(
                "SELECT owner_person_id FROM devices WHERE device_id = 'spare-phone'"))).scalar_one()
        assert row is None
        r = await c.put("/api/devices/spare-phone/person", json={"person_id": ids["Alex"]}, headers=hdr)
        assert r.status_code == 200, r.text
        # A link made before setup carries a claim time, so it never reads as
        # an admin's, even if that person becomes a parent later (R8F-KIDS-1a).
        async with session_scope() as s:
            claimed = (await s.execute(text(
                "SELECT owner_claimed_at FROM devices WHERE device_id = 'spare-phone'"))).scalar_one()
        assert claimed is not None
        async with session_scope() as s:
            await admin_auth.set_password(s, "correct-horse-battery")
            token = await admin_auth.create_session(s, "test")
        r = await c.put("/api/devices/spare-phone/person", json={"person_id": ids["Sam"]},
                        headers={**hdr, "Authorization": f"Bearer {token}"})
        assert r.status_code == 200, r.text


@pytest.mark.parametrize("by", ["the room", "the listener's id"])
async def test_ending_a_listen_in_needs_the_right_to_listen_and_is_logged(db_session, quiet, monkeypatch, by):
    """R8-KIDS-2: POST /v1/admin/dropin/end on a kids' room listen-in."""
    from fastapi import HTTPException

    import domovoi.main as core
    from domovoi.tests.auth_testkit import make_request

    await _house(db_session)
    app, pi, phone, task = await _start(db_session)
    monkeypatch.setattr(core.app.state, "active_sessions", app.state.active_sessions, raising=False)
    monkeypatch.setattr(core.app.state, "dropin_sessions", app.state.dropin_sessions, raising=False)
    body = core._AdminDropInEndBody(room_id="nursery" if by == "the room" else phone.room_id)

    async def no_admin(request, session=None, **kw):
        return "no-auth"
    monkeypatch.setattr(admin_auth, "check_admin_request", no_admin)

    # Alex is a household adult who is not a parent: refused, still live.
    with pytest.raises(HTTPException) as e:
        await core.admin_dropin_end(body, make_request({KEY_HEADER: "key-alex-phone"}))
    assert e.value.status_code == 403 and e.value.detail == kids_room.NOT_ALLOWED
    # A keyless caller: refused too.
    with pytest.raises(HTTPException) as e:
        await core.admin_dropin_end(body, make_request({}))
    assert e.value.status_code == 403
    assert phone.dropin_peer is pi

    # Sam (a parent, allowed) ends it, and the log names Sam.
    r = await core.admin_dropin_end(body, make_request({KEY_HEADER: "key-sam-phone"}))
    assert r["ended"] is True
    await asyncio.wait_for(task, timeout=5)
    rows = await _log_rows()
    assert rows[0]["kind"] == "listen" and rows[0]["end_reason"] == "ended_by:Sam"
    assert rows[0]["live"] is False


# ─── Nothing is recorded ─────────────────────────────────────────────────


async def test_no_recording_paths(db_session):
    # The log has no place for sound or words.
    cols = set((await db_session.execute(text(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'kids_listen_log'"
    ))).scalars().all())
    assert cols == {
        "id", "kind", "room_id", "room_name", "person_id", "person_name", "device_id", "device_name",
        "as_admin", "chime", "started_at", "expires_at", "ended_at", "end_reason", "renewals",
        "cleared_count",
    }
    # The listen-in code writes no file and touches no capture or recording store.
    for rel in ("domovoi/kids_listen.py", "domovoi/kids_room.py"):
        src = (ROOT / rel).read_text(encoding="utf-8")
        for banned in (r"\bopen\(", r"write_bytes", r"write_text", r"\bwave\b", r"command_captures",
                       r"wake_clips", r"voice_sample", r"soundfile", r"tempfile"):
            assert not re.search(banned, src), f"{rel}: {banned}"


def test_unmarking_the_room_logs_its_own_end_reason():
    from domovoi import kids_listen, kids_room
    assert kids_listen.end_reason_for(kids_room.NOT_KIDS_ROOM) == "not_kids_room"
    assert kids_listen.end_reason_for("not_allowed") == "not_allowed"
    assert kids_listen.end_reason_for("shared_screen") == "not_allowed"


def test_the_log_keeps_not_kids_room():
    from domovoi import kids_room
    assert "not_kids_room" in kids_room.END_REASONS


async def test_a_line_turned_refused_is_finished_and_stays_so(db_session):
    """A listen-in refused at the pairing: the database takes the change of
    kind, and the finished line can't be changed again."""
    await _house(db_session)
    room = await kids_room.get_kids_room(db_session, "nursery")
    who = await kids_room._listener_for_device(db_session, "sam-phone", admin=False)
    log_id = await kids_room.log_start(db_session, room, who, expires_at=kids_room.expiry_from_now())
    await kids_room.log_turned_refused(db_session, log_id, "not_allowed")
    await kids_room.log_end(db_session, log_id, "ended")
    await db_session.commit()
    row = (await kids_room.read_log(db_session))[0]
    assert (row["kind"], row["end_reason"]) == ("refused", "not_allowed")
    assert row["ended_at"] and not row.get("live")

