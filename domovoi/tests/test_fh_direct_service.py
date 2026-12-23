"""Fast transfer's running side (direct_service.py) against the test
database, with the helper and the Tor signalling faked: the settings and
consent rows, the responder's refusals and its accepted attempt, Test
alone and with a friend (every step in order, the speed), the router
mapping released at the end, STATUS from a friend, and nothing stored or
logged that names an internet address."""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from domovoi.friend_houses import direct as dr
from domovoi.friend_houses import direct_runtime as drt
from domovoi.friend_houses import direct_service as ds
from domovoi.friend_houses import direct_vendor as dv
from domovoi.friend_houses import direct_wire as dw
from domovoi.friend_houses import identity as fid
from domovoi.friend_houses import store
from domovoi.tests.conftest import requires_db
from domovoi.tests.friend_houses_testkit import no_tasks_left_behind  # noqa: F401  (autouse)

pytestmark = requires_db

PUBLIC = "203.0.113.7"
THEIRS = "198.51.100.9"
REPORT = {"ev": "nat-report", "port": 6372, "port_bound": True, "lan": ["192.168.1.20"], "ipv6": [],
          "router": "upnp", "mapping_ok": True, "external": PUBLIC, "external_port": 6372,
          "stun": [{"name": "stun.nextcloud.com", "ok": True}, {"name": "stun.freeswitch.org", "ok": False}],
          "mapped": {"address": PUBLIC, "port": 6372}, "nat": "keeps_port", "carrier_nat": False,
          "two_routers": False}
FULL = dw.F_ON_FOR_FRIEND | dw.F_CONSENT | dw.F_HELPER_UP | dw.F_LOOKUPS


class FakeHelper:
    running = True
    bound = True
    port = 6372

    def __init__(self, **script):
        self.calls: list[tuple[str, dict]] = []
        self.script = {
            "hello": {"ev": "hello", "version": dr.HELPER_VERSION, "port": 6372, "bound": True},
            "probe-nat": REPORT,
            "upnp-unmap": {"ev": "unmapped", "ok": True},
            "prepare": {"ev": "prepared", "public_key": "aa" * 32, "token": "bb" * 32},
            "attempt": {"ev": "step", "ok": True, "remote_kind": "stun", "family": 4},
            "test-transfer": {"ev": "tested", "sent": dr.TEST_BYTES, "received": dr.TEST_BYTES, "ms": 800,
                              "rtt_ms": 40, "wire_in": 1, "wire_out": 1},
            "cancel": {"ev": "cancelled"},
        }
        self.script.update(script)

    async def call(self, op, timeout=30.0, **kw):
        self.calls.append((op, kw))
        r = self.script[op]
        return dict(r(kw) if callable(r) else r)

    def ops(self):
        return [op for op, _ in self.calls]


class FakeSignal:
    sent: list[tuple[str, dw.Frame]] = []
    on_send = None

    def __init__(self, f):
        self.f = f

        async def ping(timeout=45.0):
            return 0.01

        self.sess = SimpleNamespace(ping=ping)

    async def open(self):
        pass

    async def send(self, body):
        frame = dw.parse(body)
        FakeSignal.sent.append((self.f.id, frame))
        if FakeSignal.on_send is not None:
            FakeSignal.on_send(frame)

    async def rtt(self):
        return 0.4

    async def close(self):
        pass


def _sent(t: dw.Type) -> list[dw.Frame]:
    return [f for _, f in FakeSignal.sent if f.type is t]


@pytest.fixture
async def house(tmp_path, monkeypatch, db_session):
    from domovoi import egress
    from domovoi.config import settings

    monkeypatch.setattr(settings, "friend_houses_enabled", True, raising=False)
    monkeypatch.setattr(egress, "policy", lambda: "always")
    monkeypatch.setattr(ds, "is_mac", lambda: False)
    monkeypatch.setattr(ds, "_native_windows", lambda: False)  # the server's Linux side
    monkeypatch.setattr(ds, "schedule_reconcile", lambda: None)
    monkeypatch.setattr(ds, "_spawn", lambda coro, name: coro.close())
    monkeypatch.setattr(ds, "_Signal", FakeSignal)
    monkeypatch.setattr(ds, "RATES", dr.Rates())
    monkeypatch.setattr(ds, "_LIVE", {})
    monkeypatch.setattr(ds, "_STATE", dict(ds._STATE, helper=None, last_probe=None, map_users=0, problem=None))
    FakeSignal.sent = []
    FakeSignal.on_send = None
    helper = FakeHelper()
    ds._STATE["helper"] = helper
    them = fid.create(tmp_path / "them.json")
    async with ds._db() as s:
        await s.execute(text("DELETE FROM household_settings WHERE key = :k"), {"k": dr.SETTINGS_KEY})
        await store.set_epoch(s, b"\x01" * 8, "marker")
        await store.insert_friend(
            s, id="fthem", house_key=them.house_key, session_key=them.session_key, onion_key=b"\x05" * 32,
            statement=them.address_statement(b"\x05" * 32, 100).to_bytes(), statement_at=100,
            reach_public=b"\x01" * 32, reach_private=b"\x02" * 32, local_name="The Smiths", code="1234",
            added_by="t")
        await s.execute(text("UPDATE friend_houses_friends SET state = 'active', peer_proto = 3"))
    yield SimpleNamespace(them=them, helper=helper)
    async with ds._db() as s:
        await s.execute(text("DELETE FROM household_settings WHERE key = :k"), {"k": dr.SETTINGS_KEY})


async def _turn_on(peer_flags: int | None = FULL) -> None:
    await ds.save_settings({"accept_data_use": True, "enabled": True}, by="admin")
    await ds.set_friend("fthem", enabled=True, consent=True, by="admin")
    if peer_flags is not None:
        f = await ds.friend(friend_id="fthem")
        await ds._record_peer_status(f, dw.Status(peer_flags, dw.Router.NONE, dw.Nat.KEEPS_PORT, 1))


async def _rows(sql: str):
    async with ds._db() as s:
        return [tuple(r) for r in await s.execute(text(sql))]


# ─── settings and consent ─────────────────────────────────────────────────


async def test_settings_and_the_accept_step(house) -> None:
    assert (await ds.load_settings()).enabled is False
    with pytest.raises(dr.DirectError):
        await ds.save_settings({"enabled": True}, by="admin")
    s = await ds.save_settings({"accept_data_use": True, "enabled": True, "port": 7001}, by="admin")
    assert s.enabled and s.port == 7001
    assert (await ds.load_settings()) == s


async def test_consent_and_the_friend_switch(house) -> None:
    f = await ds.set_friend("fthem", consent=True, by="admin")
    assert f.consent and not f.enabled
    f = await ds.set_friend("fthem", enabled=True, by="admin")
    assert f.enabled and f.consent
    f = await ds.set_friend("fthem", consent=False, by="admin")
    assert not f.consent
    with pytest.raises(dr.DirectError):
        await ds.set_friend("nobody", enabled=True, by="admin")


async def test_revoking_consent_ends_a_live_attempt(house) -> None:
    await _turn_on()
    f = await ds.friend(friend_id="fthem")
    live = ds._Live(dr.Attempt(b"\x07" * 16, "fthem", initiator=True, purpose=dw.Purpose.TEST), f)
    ds._LIVE[live.attempt.attempt_id] = live
    await ds.set_friend("fthem", consent=False, by="admin")
    assert live.cancelled is dw.Reason.NO_CONSENT
    frame = live.inbox.get_nowait()
    assert frame.type is dw.Type.CANCEL


async def _live_with(friend_id: str, n: int, purpose=dw.Purpose.TEST, initiator=True) -> "ds._Live":
    f = await ds.friend(friend_id=friend_id)
    live = ds._Live(dr.Attempt(bytes([n]) * 16, friend_id, initiator=initiator, purpose=purpose), f)
    ds._LIVE[live.attempt.attempt_id] = live
    return live


@pytest.mark.parametrize("change,reason", [({"consent": False}, dw.Reason.NO_CONSENT),
                                           ({"enabled": False}, dw.Reason.OFF_FOR_FRIEND)])
async def test_r8_withdrawing_cancels_the_helpers_link_at_once(house, change, reason) -> None:
    await _turn_on()
    send = await _live_with("fthem", 7, initiator=True)
    receive = await _live_with("fthem", 8, initiator=False)
    await ds.set_friend("fthem", by="admin", **change)
    for live in (send, receive):
        assert live.cancelled is reason
    cancelled = {kw["attempt"] for op, kw in house.helper.calls if op == "cancel"}
    assert cancelled == {(b"\x07" * 16).hex(), (b"\x08" * 16).hex()}


async def test_r8_a_different_friends_link_is_left_alone(house, tmp_path) -> None:
    await _turn_on()
    other = fid.create(tmp_path / "other.json")
    async with ds._db() as s:
        await store.insert_friend(
            s, id="fother", house_key=other.house_key, session_key=other.session_key, onion_key=b"\x06" * 32,
            statement=other.address_statement(b"\x06" * 32, 100).to_bytes(), statement_at=100,
            reach_public=b"\x03" * 32, reach_private=b"\x04" * 32, local_name="The Joneses", code="5678",
            added_by="t")
        await s.execute(text("UPDATE friend_houses_friends SET state = 'active', peer_proto = 3"))
    mine = await _live_with("fthem", 7)
    theirs = await _live_with("fother", 9)
    await ds.set_friend("fthem", consent=False, by="admin")
    assert mine.cancelled is dw.Reason.NO_CONSENT and theirs.cancelled is None
    assert [kw["attempt"] for op, kw in house.helper.calls if op == "cancel"] == [(b"\x07" * 16).hex()]
    # Switching something on, or nothing at all, ends nothing.
    await ds.set_friend("fother", enabled=True, by="admin")
    assert theirs.cancelled is None


async def test_r8_ending_a_friendship_ends_its_live_links(house, monkeypatch) -> None:
    """Removing or blocking a friend both go through forget_friend: their
    live links end at once and the helper is told to drop them."""
    await _turn_on()
    spawned: list = []
    monkeypatch.setattr(ds, "_spawn", lambda coro, name: spawned.append((name, coro)))
    send = await _live_with("fthem", 7, initiator=True)
    receive = await _live_with("fthem", 8, initiator=False)
    ds.forget_friend("fthem")
    assert send.cancelled is dw.Reason.CANCELLED and receive.cancelled is dw.Reason.CANCELLED
    (name, coro), = [(n, c) for n, c in spawned if n == "fh-direct-end-friend"]
    await coro
    cancelled = {kw["attempt"] for op, kw in house.helper.calls if op == "cancel"}
    assert cancelled == {(b"\x07" * 16).hex(), (b"\x08" * 16).hex()}


async def test_r8_a_helper_that_is_down_does_not_stop_the_cancel(house) -> None:
    await _turn_on()

    def down(kw):
        raise ds.HelperDown("gone")

    house.helper.script["cancel"] = down
    live = await _live_with("fthem", 7)
    await ds.set_friend("fthem", enabled=False, by="admin")
    assert live.cancelled is dw.Reason.OFF_FOR_FRIEND


async def test_the_page_view(house, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(drt, "installed", lambda: True)
    await _turn_on()
    v = await ds.view()
    assert v["available"] and v["settings"]["enabled"] and v["settings"]["no_outside_lookups"] is False
    friend = v["friends"][0]
    assert friend["name"] == "The Smiths" and friend["enabled"] and friend["consent"]
    assert friend["peer"]["on"] and friend["peer"]["consent"] and not friend["needs_update"]
    monkeypatch.setattr(ds, "is_mac", lambda: True)
    v = await ds.view()
    assert v["available"] is False and v["unavailable"] == "Fast transfer isn't available on a Mac house yet."
    monkeypatch.setattr(ds, "is_mac", lambda: False)
    # Not downloaded yet: what the page says hangs on the pin, not on
    # whatever vendor.json holds today.
    monkeypatch.setattr(drt, "installed", lambda: False)
    monkeypatch.setattr(dv, "CACHE_DIR", tmp_path / "vendor-cache")
    monkeypatch.setattr(dv, "pin", lambda: None)
    v = await ds.view()
    assert v["available"] is False
    assert v["unavailable"] == "Fast transfer isn't available yet: this house doesn't have the helper."
    monkeypatch.setattr(dv, "pin", lambda: dv.Pin("a" * 64, 1000, "b" * 64))
    monkeypatch.setattr(dv, "_release_tag", lambda: "v1.6.0")   # a release build: turning it on downloads
    v = await ds.view()
    assert v["available"] is True and v["unavailable"] is None


# ─── the responder ────────────────────────────────────────────────────────


def _offer(purpose=dw.Purpose.TEST, aid=b"\x09" * 16) -> dw.Frame:
    cands = (dw.candidate(4, dw.Kind.STUN, 6372, THEIRS),)
    return dw.parse(dw.offer(aid, dw.Offer(purpose, dr.TEST_BYTES, b"\x33" * 32, b"\x44" * 32,
                                           dw.STEPS_DIAL | dw.STEPS_PUNCH, cands)))


@pytest.mark.parametrize(("setup", "want"), [
    ("off", dw.Reason.OFF_HERE),
    ("no_consent", dw.Reason.NO_CONSENT),
    ("friend_off", dw.Reason.OFF_FOR_FRIEND),
    # Photos (P2) are taken only while a share from this friend is
    # accepted here: with none, the attempt is refused.
    ("photos", dw.Reason.CANCELLED),
    ("daily", dw.Reason.DAILY_LIMIT),
    ("helper", dw.Reason.HELPER_DOWN),
])
async def test_the_responder_refuses_with_the_reason(house, setup, want) -> None:
    if setup != "off":
        await _turn_on()
    if setup == "no_consent":
        await ds.set_friend("fthem", consent=False, by="admin")
    if setup == "friend_off":
        await ds.set_friend("fthem", enabled=False, by="admin")
    if setup == "daily":
        async with ds._db() as s:
            await s.execute(text("INSERT INTO friend_houses_direct_usage (day, friend_id, direction, bytes) "
                                 "VALUES (current_date, 'fthem', 'in', :b)"), {"b": 20 * dr.GB})
    if setup == "helper":
        ds._STATE["helper"] = None
    f = await ds.friend(friend_id="fthem")
    await ds._respond(f, _offer(dw.Purpose.PHOTOS if setup == "photos" else dw.Purpose.TEST))
    (answer,) = _sent(dw.Type.ANSWER)
    assert answer.msg.accept is False and answer.msg.reason is want
    assert "prepare" not in house.helper.ops()        # nothing about this house was gathered or sent


async def test_the_responder_accepts_runs_the_step_and_releases_the_router(house) -> None:
    await _turn_on()
    f = await ds.friend(friend_id="fthem")
    offer = _offer()

    def on_send(frame):
        if frame.type is dw.Type.ANSWER and frame.msg.accept:
            ds._LIVE[offer.attempt_id].inbox.put_nowait(
                dw.parse(dw.go(offer.attempt_id, dw.Go(dw.Step.PUNCH, 0))))

    FakeSignal.on_send = on_send
    await ds._respond(f, offer)
    (answer,) = _sent(dw.Type.ANSWER)
    assert answer.msg.accept and answer.msg.key == b"\xaa" * 32
    assert {c.address for c in answer.msg.candidates} == {"192.168.1.20", PUBLIC}
    ops = house.helper.ops()
    assert ops[:2] == ["prepare", "probe-nat"] and "attempt" in ops and "test-transfer" in ops
    assert ops[-2:] == ["cancel", "upnp-unmap"]        # mapping only while needed
    att = [kw for op, kw in house.helper.calls if op == "attempt"][0]
    assert att["initiator"] is False and att["step"] == "punch" and att["remote"][0]["address"] == THEIRS
    rows = await _rows("SELECT outcome, step, reason, bytes_in, bytes_out, initiator FROM friend_houses_direct_attempts")
    assert rows == [("connected", "punch", None, dr.TEST_BYTES, dr.TEST_BYTES, False)]
    assert ds._LIVE == {} and ds.RATES.live == {}


async def test_the_responder_stops_on_cancel(house) -> None:
    await _turn_on()
    f = await ds.friend(friend_id="fthem")
    offer = _offer()

    def on_send(frame):
        if frame.type is dw.Type.ANSWER:
            ds._LIVE[offer.attempt_id].inbox.put_nowait(
                dw.parse(dw.cancel(offer.attempt_id, dw.Cancel(dw.Reason.NO_PACKETS, 0))))

    FakeSignal.on_send = on_send
    await ds._respond(f, offer)
    rows = await _rows("SELECT outcome, reason FROM friend_houses_direct_attempts")
    assert rows == [("failed", "no_packets")]
    assert "upnp-unmap" in house.helper.ops()


async def test_a_frame_for_another_friends_attempt_is_ignored(house) -> None:
    await _turn_on()
    f = await ds.friend(friend_id="fthem")
    live = ds._Live(dr.Attempt(b"\x08" * 16, "someone-else", initiator=True, purpose=dw.Purpose.TEST),
                    SimpleNamespace(id="someone-else"))
    ds._LIVE[live.attempt.attempt_id] = live
    await ds._on_frame(f.house_key, dw.parse(dw.cancel(b"\x08" * 16, dw.Cancel(dw.Reason.CANCELLED, 0))))
    assert live.inbox.empty()


async def test_a_friends_status_is_kept_without_addresses(house) -> None:
    f = await ds.friend(friend_id="fthem")
    await ds._on_frame(f.house_key, dw.parse(dw.status(dw.Status(FULL | dw.F_MAPPING_WORKS, dw.Router.UPNP,
                                                                  dw.Nat.ONE_MAPPING, 1))))
    f = await ds.friend(friend_id="fthem")
    assert f.peer_status.has(dw.F_MAPPING_WORKS) and f.peer_status.router is dw.Router.UPNP
    (raw,) = await _rows("SELECT peer_status::text FROM friend_houses_direct_friends")
    assert set(__import__("json").loads(raw[0])) == {"flags", "router", "nat", "helper"}


async def test_a_status_that_cant_go_is_tried_again_with_backoff(house, monkeypatch, caplog) -> None:
    """r18: right after a restart (Tor not up yet) the STATUS failed
    "Unreachable" and was never sent again; the friend kept an old "off"."""
    from domovoi.friend_houses import connect as fc

    await _turn_on()
    async with ds._db() as s:
        await s.execute(text("UPDATE friend_houses_friends SET peer_proto = 3 WHERE id = 'fthem'"))
    monkeypatch.setattr(ds, "_STATUS_SENT", {})
    monkeypatch.setattr(ds, "_STATUS_RETRY", {})
    monkeypatch.setattr(ds, "STATUS_RETRY_SEC", (0.0, 0.0, 0.0))
    spawned: list = []
    monkeypatch.setattr(ds, "_spawn", lambda coro, name: spawned.append(coro))
    tries = {"n": 0}

    class Flaky(FakeSignal):
        async def open(self):
            tries["n"] += 1
            if tries["n"] <= 2:
                raise fc.Unreachable("Tor isn't up yet")

    monkeypatch.setattr(ds, "_Signal", Flaky)
    caplog.set_level(logging.INFO)
    await ds.send_status("fthem", force=True)
    while spawned:
        await spawned.pop(0)
    assert tries["n"] == 3 and _sent(dw.Type.STATUS)      # the third try went
    # r20: measurable, without addresses.
    assert "fast transfer: status to The Smiths sent after 3 tries" in caplog.text
    assert "fthem" in ds._STATUS_SENT
    # Never forever: a friend that stays unreachable stops after the last wait.
    tries["n"] = -100
    ds._STATUS_SENT.clear()
    await ds.send_status("fthem", force=True)
    while spawned:
        await spawned.pop(0)
    assert tries["n"] == -100 + 1 + len(ds.STATUS_RETRY_SEC)


# ─── Test with a friend ───────────────────────────────────────────────────


def _answering(accept=True, reason=None):
    def on_send(frame):
        if frame.type is not dw.Type.OFFER:
            return
        cands = (dw.candidate(4, dw.Kind.STUN, 6372, THEIRS),)
        ans = (dw.Answer(True, None, 0, b"\x55" * 32, b"\x66" * 32, dw.STEPS_DIAL | dw.STEPS_PUNCH, cands)
               if accept else dw.Answer(False, reason, 0))
        ds._LIVE[frame.attempt_id].inbox.put_nowait(dw.parse(dw.answer(frame.attempt_id, ans)))
    return on_send


async def test_test_with_a_friend_connects_and_measures(house, caplog) -> None:
    caplog.set_level(logging.INFO)
    await _turn_on()
    FakeSignal.on_send = _answering()
    out = await ds.friend_test("fthem")
    assert out["ok"] is True, out
    assert out["speed"]["bytes_each_way"] == dr.TEST_BYTES and out["speed"]["mbit"] > 0
    # this house has a working mapping: the dial back goes first, and it worked
    assert [s["step"] for s in out["steps"]] == ["dial_back"]
    (go,) = _sent(dw.Type.GO)
    assert go.msg.step is dw.Step.DIAL_BACK
    (offer,) = _sent(dw.Type.OFFER)
    assert offer.msg.purpose is dw.Purpose.TEST and offer.msg.key == b"\xaa" * 32
    assert _sent(dw.Type.RESULT)[0].msg.ok
    assert not _sent(dw.Type.CANCEL)
    assert house.helper.ops()[-1] == "upnp-unmap"
    rows = await _rows("SELECT outcome, step, remote_kind, bytes_in, bytes_out, nat_labels::text, "
                       "friend_name FROM friend_houses_direct_attempts")
    assert rows == [("connected", "dial_back", "stun", dr.TEST_BYTES, dr.TEST_BYTES, "{keeps_port}", "The Smiths")]
    usage = await ds.usage_today("fthem")
    assert usage["friend_in"] == usage["friend_out"] == dr.TEST_BYTES
    # nothing stored or logged names an address
    dump = "\n".join(map(str, await _rows("SELECT * FROM friend_houses_direct_attempts")
                         + await _rows("SELECT * FROM friend_houses_direct_friends")))
    for addr in (PUBLIC, THEIRS, "192.168.1.20"):
        assert addr not in dump and addr not in caplog.text


async def test_every_step_in_order_then_why_it_failed(house) -> None:
    await _turn_on()
    house.helper.script["attempt"] = {"ev": "step", "ok": False, "reason": "no_packets"}
    FakeSignal.on_send = _answering()
    out = await ds.friend_test("fthem")
    assert out["ok"] is False and out["reason"] == "no_packets"
    assert [s["step"] for s in out["steps"]] == ["dial_back", "punch"]
    assert all("didn't work" in s["text"] for s in out["steps"])
    assert [f.msg.step for f in _sent(dw.Type.GO)] == [dw.Step.DIAL_BACK, dw.Step.PUNCH]
    punch = [kw for op, kw in house.helper.calls if op == "attempt"][1]
    assert punch["delay_ms"] == 200                      # half the Tor round trip (0.4 s)
    (cancel,) = _sent(dw.Type.CANCEL)                    # the friend is told to stop
    assert cancel.msg.reason is dw.Reason.NO_PACKETS
    assert "test-transfer" not in house.helper.ops()


async def test_the_friends_refusal_is_shown_in_plain_words(house) -> None:
    await _turn_on()
    FakeSignal.on_send = _answering(False, dw.Reason.NO_CONSENT)
    out = await ds.friend_test("fthem")
    assert out == {"ok": False, "reason": "no_consent", "steps": [],
                   "text": "The Smiths hasn't agreed to share their internet address with you yet."}
    rows = await _rows("SELECT outcome, reason FROM friend_houses_direct_attempts")
    assert rows == [("failed", "no_consent")]


@pytest.mark.parametrize(("setup", "want"), [
    ("no_consent", "no_consent"),
    ("peer_no_consent", "no_consent"),
    ("peer_off", "off_for_friend"),
    ("old", "version"),
    ("daily", "daily_limit"),
    ("mac", "not_available"),
    ("never", "internet_off"),
])
async def test_test_with_a_friend_stops_at_each_gate_before_sending_anything(house, setup, want, monkeypatch) -> None:
    await _turn_on(FULL & ~dw.F_CONSENT if setup == "peer_no_consent"
                   else FULL & ~dw.F_ON_FOR_FRIEND if setup == "peer_off" else FULL)
    if setup == "no_consent":
        await ds.set_friend("fthem", consent=False, by="admin")
    if setup == "old":
        async with ds._db() as s:
            await s.execute(text("UPDATE friend_houses_friends SET peer_proto = 2"))
    if setup == "daily":
        async with ds._db() as s:
            await s.execute(text("INSERT INTO friend_houses_direct_usage (day, friend_id, direction, bytes) "
                                 "VALUES (current_date, 'x', 'out', :b)"), {"b": 50 * dr.GB})
    if setup == "mac":
        monkeypatch.setattr(ds, "is_mac", lambda: True)
    if setup == "never":
        from domovoi import egress

        monkeypatch.setattr(egress, "policy", lambda: "never")
    out = await ds.friend_test("fthem")
    assert out["ok"] is False and out["reason"] == want, out
    assert out["text"] and "_" not in out["text"]
    assert FakeSignal.sent == [] and house.helper.calls == []


async def test_one_attempt_per_friend_at_a_time(house) -> None:
    await _turn_on()
    ds.RATES.start("fthem", b"\x01" * 16)
    out = await ds.friend_test("fthem")
    assert out["reason"] == "busy"


# ─── Test alone ───────────────────────────────────────────────────────────


async def test_test_this_house(house) -> None:
    await _turn_on()
    out = await ds.self_test()
    ids = {c["id"]: c for c in out["checks"]}
    assert out["ok"] and ids["helper"]["ok"] and ids["port"]["ok"]
    assert ids["router"]["ok"] and "opened the port while this test ran" in ids["router"]["text"]
    assert ids["lookups"]["text"] == "1 of 2 outside servers answered."
    assert ids["outside"]["ok"] is None and "test with a friend" in ids["outside"]["text"]
    assert out["addresses"]["router_external"] == PUBLIC     # on the screen, live
    assert house.helper.ops() == ["hello", "probe-nat", "upnp-unmap"]
    probe = dict(house.helper.calls[1][1])
    assert probe["map"] is True and len(probe["stun"]) == 2
    # what's kept for the page has no address
    assert PUBLIC not in str(ds._public_probe())


async def test_test_this_house_without_outside_servers_or_upnp(house) -> None:
    await _turn_on()
    await ds.save_settings({"no_outside_lookups": True, "upnp": False}, by="admin")
    house.helper.script["probe-nat"] = dict(REPORT, router="off", mapping_ok=None, stun=[], mapped=None, nat="unknown")
    out = await ds.self_test()
    probe = dict(house.helper.calls[1][1])
    assert probe["stun"] == [] and probe["map"] is False and probe["router"] is False
    ids = {c["id"]: c for c in out["checks"]}
    assert ids["lookups"]["text"] == "Asking outside servers is off."
    assert "guess" in ids["network"]["text"]
    assert "upnp-unmap" not in house.helper.ops()            # nothing was mapped


async def test_test_this_house_says_why_when_it_cant(house) -> None:
    out = await ds.self_test()
    assert out["ok"] is False and out["checks"][0]["text"] == "Fast transfer is off in this house."
    await _turn_on()
    ds._STATE["helper"] = None
    out = await ds.self_test()
    assert out["checks"][0]["text"] == "The fast-transfer part of Domovoi isn't running."


async def test_a_share_connects_through_the_same_steps_then_runs_its_work(house) -> None:
    """P2: run_initiator shares Test's connection steps (_connect_out), then
    runs the share's own work instead of the 4 MB test."""
    await _turn_on()
    FakeSignal.on_send = _answering()
    ran = []

    async def work(h, live):
        ran.append(live.attempt.purpose)
        return {"in": 0, "out": 12345}

    f = await ds.friend(friend_id="fthem")
    out = await ds.run_initiator(f, dw.Purpose.PHOTOS, 12345, work)
    assert out == {"ok": True} and ran == [dw.Purpose.PHOTOS]
    (offer,) = _sent(dw.Type.OFFER)
    assert offer.msg.purpose is dw.Purpose.PHOTOS and offer.msg.size == 12345
    assert "test-transfer" not in house.helper.ops() and house.helper.ops()[-1] == "upnp-unmap"
    # The attempt's log has the bytes; a share's usage is added by the
    # share itself as bytes move (share_transfer), never a second time here.
    assert (await _rows("SELECT bytes_out FROM friend_houses_direct_attempts"))[-1] == (12345,)
    assert (await ds.usage_today("fthem"))["friend_out"] == 0


async def test_a_share_that_stops_says_why_and_releases_the_router(house) -> None:
    await _turn_on()
    FakeSignal.on_send = _answering()

    async def work(h, live):
        raise ds.ShareStopped(dw.Reason.DAMAGED)

    f = await ds.friend(friend_id="fthem")
    out = await ds.run_initiator(f, dw.Purpose.PHOTOS, 10, work)
    assert out == {"ok": False, "reason": "damaged"}
    assert house.helper.ops()[-1] == "upnp-unmap"
    FakeSignal.on_send = _answering(accept=False, reason=dw.Reason.DAILY_LIMIT)
    out = await ds.run_initiator(f, dw.Purpose.PHOTOS, 10, work)
    assert out == {"ok": False, "reason": "daily_limit"}


async def test_turning_fast_transfer_on_tells_friends_at_once(house, monkeypatch) -> None:
    """Testing 2026-12-07: for minutes after both sides turned it on, Test
    said the friend's house hadn't said yet. Now turning it on (house or per
    friend) tells each friend at once: STATUS to one known to speak it, a
    CAPS to one not heard from yet."""
    spawned: list = []
    monkeypatch.setattr(ds, "_spawn", lambda coro, name: spawned.append((name, coro)))
    told: list = []

    async def say_caps(f):
        told.append(("caps", f.id))

    async def send_status(fid_, *, force=False):
        told.append(("status", fid_))

    monkeypatch.setattr(ds, "say_caps", say_caps)
    monkeypatch.setattr(ds, "send_status", send_status)
    ds._STATE["house_on"] = False
    async with ds._db() as s:
        await s.execute(text("UPDATE friend_houses_friends SET peer_proto = NULL"))
    await ds.save_settings({"accept_data_use": True, "enabled": True}, by="admin")
    assert [n for n, _ in spawned] == ["fh-direct-on"]
    for _n, coro in spawned:
        await coro
    assert told == [("caps", "fthem")]
    # Per friend, with their protocol known: their STATUS goes at once.
    spawned.clear()
    told.clear()
    async with ds._db() as s:
        await s.execute(text("UPDATE friend_houses_friends SET peer_proto = 3"))
    await ds.set_friend("fthem", enabled=True, by="admin")
    for _n, coro in spawned:
        await coro
    assert told == [("status", "fthem")]


async def test_a_helper_that_dies_by_itself_is_started_again_with_backoff(monkeypatch) -> None:
    """Testing r17 step 3: a killed receiving helper never came back
    ("running": false) until fast transfer was toggled."""
    import asyncio

    monkeypatch.setattr(ds, "_STATE", dict(ds._STATE, helper=None, problem=None, map_users=0))
    monkeypatch.setattr(ds, "_LIVE", {})
    monkeypatch.setattr(ds, "_RESTARTS", {"n": 0, "task": None})
    monkeypatch.setattr(ds, "RESTART_BACKOFF_SEC", (0.0, 0.05, 0.1))
    reconciled: list = []
    monkeypatch.setattr(ds, "schedule_reconcile", lambda: reconciled.append(1))

    class _Out:
        def __aiter__(self):
            return self

        async def __anext__(self):
            raise StopAsyncIteration  # the container went away

    h = ds.HelperProc(6372)
    h.proc = type("P", (), {"stdout": _Out(), "returncode": 137})()
    ds._STATE["helper"] = h
    await h._read()
    assert ds._STATE["helper"] is None and ds._STATE["problem"] == "helper_down"
    await asyncio.sleep(0.02)
    assert reconciled == [1]
    # A crash loop waits longer each time; a stop the core asked for is not a death.
    h2 = ds.HelperProc(6372)
    h2.proc = type("P", (), {"stdout": _Out(), "returncode": 1})()
    ds._STATE["helper"] = h2
    await h2._read()
    assert ds._RESTARTS["n"] == 2
    h3 = ds.HelperProc(6372)
    h3.stopping = True
    h3.proc = type("P", (), {"stdout": _Out(), "returncode": 0})()
    ds._STATE["helper"] = h3
    await h3._read()
    assert ds._STATE["helper"] is h3 and ds._RESTARTS["n"] == 2
    task = ds._RESTARTS["task"]
    if task is not None:
        await task


async def test_a_helper_that_fails_to_start_is_tried_again_with_backoff(monkeypatch) -> None:
    """Testing F-7: two houses turned fast transfer on at once; one helper
    start failed (DockerFailed) and was never tried again (down 5+ min)."""
    import asyncio

    from domovoi.friend_houses.tor_runtime import DockerFailed

    monkeypatch.setattr(ds, "_STATE", dict(ds._STATE, helper=None, problem=None, map_users=0))
    monkeypatch.setattr(ds, "_RESTARTS", {"n": 0, "task": None})
    monkeypatch.setattr(ds, "RESTART_BACKOFF_SEC", (0.0, 0.05, 0.1))
    reconciled: list = []
    monkeypatch.setattr(ds, "schedule_reconcile", lambda: reconciled.append(1))
    starts: list = []

    async def failing_start(self) -> None:
        starts.append(1)
        raise DockerFailed("build failed")

    async def stop(self) -> None:
        return None

    monkeypatch.setattr(ds.HelperProc, "start", failing_start)
    monkeypatch.setattr(ds.HelperProc, "stop", stop)
    assert await ds._start_helper(6372) is None
    assert ds._STATE["problem"] == "helper_down" and starts == [1]
    await asyncio.sleep(0.02)
    assert reconciled == [1]  # a reconcile comes again, which starts it again
    assert await ds._start_helper(6372) is None
    assert ds._RESTARTS["n"] == 2  # and waits longer the next time
    task = ds._RESTARTS["task"]
    if task is not None:
        await task


async def test_a_stale_helper_down_isnt_trusted_and_waiting_shares_ask_again(house, monkeypatch) -> None:
    """Testing r17 step 4: a friend's "helper down" from 12 minutes before
    kept a share waiting until a Test was started from the other side."""
    from datetime import datetime, timedelta, timezone

    f = await ds.friend(friend_id="fthem")
    down = dw.Status(FULL & ~dw.F_HELPER_UP, dw.Router.NONE, dw.Nat.KEEPS_PORT, 1)
    fresh = SimpleNamespace(**{**f.__dict__, "peer_status": down, "peer_status_at": datetime.now(timezone.utc)})
    old = SimpleNamespace(**{**f.__dict__, "peer_status": down,
                             "peer_status_at": datetime.now(timezone.utc) - timedelta(minutes=12)})
    assert not ds.trusted_status(fresh).has(dw.F_HELPER_UP)
    assert ds.trusted_status(old).has(dw.F_HELPER_UP)
    asked: list = []

    async def say_caps(fr):
        asked.append(fr.id)

    monkeypatch.setattr(ds, "say_caps", say_caps)
    monkeypatch.setattr(ds, "_REFRESHED", {})
    await ds.refresh_waiting(["fthem"])
    await ds.refresh_waiting(["fthem"])          # at most every few minutes
    assert asked == ["fthem"]


# ─── Testing r24: a re-friend starts with clean fast-transfer state ──────


async def _answer_caps(house, monkeypatch) -> None:
    """Run on_peer_caps's answer task to its end."""
    spawned: list = []
    monkeypatch.setattr(ds, "_spawn", lambda coro, name: spawned.append(coro))
    ds.on_peer_caps(house.them.house_key, 3)
    while spawned:
        await spawned.pop(0)


async def test_r24_a_first_caps_is_answered_before_its_row_says_protocol_3(house, monkeypatch) -> None:
    """The CAPS is stored by another task: answered at once, the friend's
    row still said no protocol, so send_status quietly did nothing, and the
    friend was marked answered for ten minutes (a share waited 13+ min)."""
    await _turn_on()
    async with ds._db() as s:
        await s.execute(text("UPDATE friend_houses_friends SET peer_proto = NULL WHERE id = 'fthem'"))
    monkeypatch.setattr(ds, "_CAPS_ANSWERED", {})
    monkeypatch.setattr(ds, "_STATUS_SENT", {})
    ds._STATE["house_on"] = True
    FakeSignal.sent = []
    await _answer_caps(house, monkeypatch)
    assert len(_sent(dw.Type.STATUS)) == 1
    assert "fthem" in ds._CAPS_ANSWERED  # keyed on the friendship, set once it went


async def test_r24_an_answer_that_couldnt_go_isnt_remembered(house, monkeypatch) -> None:
    from domovoi.friend_houses import connect as fc

    await _turn_on()
    monkeypatch.setattr(ds, "_CAPS_ANSWERED", {})
    monkeypatch.setattr(ds, "_STATUS_SENT", {})
    monkeypatch.setattr(ds, "_STATUS_RETRY", {})
    monkeypatch.setattr(ds, "STATUS_RETRY_SEC", ())
    ds._STATE["house_on"] = True

    class Down(FakeSignal):
        async def open(self):
            raise fc.Unreachable("not yet")

    monkeypatch.setattr(ds, "_Signal", Down)
    await _answer_caps(house, monkeypatch)
    assert ds._CAPS_ANSWERED == {}  # the friend's next CAPS is answered again
    monkeypatch.setattr(ds, "_Signal", FakeSignal)
    FakeSignal.sent = []
    await _answer_caps(house, monkeypatch)
    assert len(_sent(dw.Type.STATUS)) == 1


async def test_r24_ending_a_friendship_forgets_its_fast_transfer_memory(house, monkeypatch) -> None:
    import asyncio

    monkeypatch.setattr(ds, "_CAPS_ANSWERED", {"fthem": 1.0, "fother": 2.0})
    monkeypatch.setattr(ds, "_STATUS_SENT", {"fthem": (b"x", 1.0)})
    monkeypatch.setattr(ds, "_REFRESHED", {"fthem": 1.0})
    waiting = asyncio.get_running_loop().create_task(asyncio.sleep(60))
    monkeypatch.setattr(ds, "_STATUS_RETRY", {"fthem": waiting})
    monkeypatch.setattr(ds, "_CAPS_RETRY", {})
    ds.forget_friend("fthem")
    assert ds._CAPS_ANSWERED == {"fother": 2.0}
    assert ds._STATUS_SENT == {} and ds._REFRESHED == {} and ds._STATUS_RETRY == {}
    await asyncio.sleep(0)
    assert waiting.cancelled()


async def test_r24_a_caps_that_couldnt_go_is_tried_again(house, monkeypatch, caplog) -> None:
    from domovoi.friend_houses import connect as fc

    await _turn_on()
    monkeypatch.setattr(ds, "CAPS_RETRY_SEC", (0.0, 0.0))
    monkeypatch.setattr(ds, "_CAPS_RETRY", {})
    spawned: list = []
    monkeypatch.setattr(ds, "_spawn", lambda coro, name: spawned.append(coro))
    tries = {"n": 0}

    class Flaky(FakeSignal):
        async def open(self):
            tries["n"] += 1
            if tries["n"] <= 2:
                raise fc.Unreachable("not yet")

    monkeypatch.setattr(ds, "_Signal", Flaky)
    await ds.say_caps(await ds.friend(friend_id="fthem"))
    while spawned:
        await spawned.pop(0)
    assert tries["n"] == 3  # +30 s, +90 s
    tries["n"] = -100
    await ds.say_caps(await ds.friend(friend_id="fthem"))
    while spawned:
        await spawned.pop(0)
    assert tries["n"] == -100 + 1 + len(ds.CAPS_RETRY_SEC)  # never forever


# ─── R8-FHDIRECT-PY-1: cancelled after connect, before the long call ──────


def _cancel_after_connect(monkeypatch) -> None:
    real = ds._connect_out

    async def connect(f, house, a, live, *rest):
        h = await real(f, house, a, live, *rest)
        live.cancel(dw.Reason.CANCELLED)            # a switch-off lands in the gap
        return h

    monkeypatch.setattr(ds, "_connect_out", connect)


async def test_r8_a_cancel_after_connect_means_the_test_transfer_is_never_called(house, monkeypatch) -> None:
    await _turn_on()
    FakeSignal.on_send = _answering()
    _cancel_after_connect(monkeypatch)
    out = await ds.friend_test("fthem")
    assert out["ok"] is False
    assert "test-transfer" not in house.helper.ops()
    assert ds._LIVE == {}


async def test_r8_a_cancel_after_connect_means_a_shares_work_is_never_run(house, monkeypatch) -> None:
    await _turn_on()
    FakeSignal.on_send = _answering()
    _cancel_after_connect(monkeypatch)
    ran = []

    async def work(h, live):
        ran.append(1)
        return {"in": 0, "out": 0}

    f = await ds.friend(friend_id="fthem")
    out = await ds.run_initiator(f, dw.Purpose.PHOTOS, 10, work)
    assert out["ok"] is False and ran == []
    assert not {"send-share", "receive-share", "test-transfer"} & set(house.helper.ops())


async def test_r8_a_cancel_after_connect_means_the_responder_makes_no_long_call(house, monkeypatch) -> None:
    await _turn_on()
    f = await ds.friend(friend_id="fthem")
    offer = _offer()
    real = ds._mark_pq

    def mark(live, out):
        real(live, out)
        live.cancel(dw.Reason.CANCELLED)

    def on_send(frame):
        if frame.type is dw.Type.ANSWER and frame.msg.accept:
            ds._LIVE[offer.attempt_id].inbox.put_nowait(
                dw.parse(dw.go(offer.attempt_id, dw.Go(dw.Step.PUNCH, 0))))

    FakeSignal.on_send = on_send
    monkeypatch.setattr(ds, "_mark_pq", mark)
    await ds._respond(f, offer)
    assert "test-transfer" not in house.helper.ops() and "receive-share" not in house.helper.ops()
    assert ds._LIVE == {}


# ─── R8M-DIRECT-4: consent taken back while an attempt is being set up ────


def _withdraw_during_probe(monkeypatch, **change) -> None:
    real = ds.probe

    async def probe(*a, **kw):
        out = await real(*a, **kw)
        await ds.set_friend("fthem", by="admin", **change)      # lands in the gap before the frame goes
        return out

    monkeypatch.setattr(ds, "probe", probe)


@pytest.mark.parametrize("change", [{"consent": False}, {"enabled": False}])
async def test_r8m_withdrawing_while_the_offer_is_prepared_sends_no_offer(house, monkeypatch, change) -> None:
    await _turn_on()
    FakeSignal.on_send = _answering()
    _withdraw_during_probe(monkeypatch, **change)
    f = await ds.friend(friend_id="fthem")
    out = await ds.run_initiator(f, dw.Purpose.PHOTOS, 10, lambda h, live: None)
    assert out["ok"] is False
    assert not _sent(dw.Type.OFFER) and not _sent(dw.Type.GO)
    assert ds._LIVE == {}


@pytest.mark.parametrize("change", [{"consent": False}, {"enabled": False}])
async def test_r8m_withdrawing_while_the_answer_is_prepared_sends_no_answer(house, monkeypatch, change) -> None:
    await _turn_on()
    f = await ds.friend(friend_id="fthem")
    _withdraw_during_probe(monkeypatch, **change)
    await ds._respond(f, _offer())
    assert not _sent(dw.Type.ANSWER)             # no frame with this house's addresses left
    assert ds._LIVE == {}


async def test_r8m_a_helper_stopped_on_purpose_ends_the_calls_from_away(house, monkeypatch) -> None:
    from domovoi import calls_away_media

    gone = []
    monkeypatch.setattr(calls_away_media, "helper_gone", lambda: gone.append(1))

    class Stoppable:
        async def stop(self):
            pass

    ds._STATE["helper"] = Stoppable()
    await ds.shutdown()
    assert gone == [1]


# ─── R8M-DIRECT-7: a mapping an earlier helper left ───────────────────────


async def _mapping_row():
    return await _rows(f"SELECT value FROM household_settings WHERE key = '{ds.MAPPING_KEY}'")


@pytest.fixture
async def _no_mapping_row(house):
    await ds._mapping_record(None)
    yield
    await ds._mapping_record(None)


async def test_r8m_a_mapping_made_is_recorded_and_forgotten_once_removed(house, _no_mapping_row) -> None:
    await _turn_on()
    h = await ds.load_settings()
    report = await ds.probe(h, map_router=True)
    assert report["_mapped"] and (await _mapping_row())[0][0] == {"port": h.port}
    await ds.release_mapping()
    assert await _mapping_row() == []
    # a removal the helper says failed keeps the record
    house.helper.script["upnp-unmap"] = {"ev": "unmapped", "ok": False}
    await ds.probe(h, map_router=True)
    await ds.release_mapping()
    assert (await _mapping_row())[0][0] == {"port": h.port}


async def test_r8m_a_fresh_helper_removes_the_mapping_an_earlier_one_left(house, _no_mapping_row) -> None:
    await ds._mapping_record(6372)                      # the earlier helper died with it up
    await ds._remove_stale_mapping(house.helper)
    assert ("upnp-unmap", {"stale_port": 6372}) in house.helper.calls
    assert await _mapping_row() == []
    # nothing recorded: nothing asked
    house.helper.calls.clear()
    await ds._remove_stale_mapping(house.helper)
    assert house.helper.calls == []


async def test_r8m_a_stale_removal_that_fails_is_tried_again_next_start(house, _no_mapping_row) -> None:
    await ds._mapping_record(6372)
    house.helper.script["upnp-unmap"] = {"ev": "unmapped", "ok": False}
    await ds._remove_stale_mapping(house.helper)
    assert (await _mapping_row())[0][0] == {"port": 6372}


async def test_r8m_a_stop_forgets_the_mapping_only_when_its_removal_is_confirmed(house, monkeypatch,
                                                                                 _no_mapping_row) -> None:
    monkeypatch.setattr(ds, "_calls_helper_gone", lambda: None)

    class Stoppable(FakeHelper):
        async def stop(self):
            pass

    await ds._mapping_record(6372)
    for answer in ({"ev": "unmapped", "ok": False}, {"ev": "failed", "reason": "helper_down"}):
        ds._STATE["helper"] = Stoppable(**{"upnp-unmap": answer})
        await ds.shutdown()
        assert (await _mapping_row())[0][0] == {"port": 6372}, answer
    ds._STATE["helper"] = Stoppable()
    await ds.shutdown()
    assert await _mapping_row() == []


async def test_the_mapping_is_recorded_before_the_router_is_asked(house, _no_mapping_row) -> None:
    await _turn_on()
    h = await ds.load_settings()

    async def dies(op, timeout=30.0, **kw):
        if op == "probe-nat":
            assert (await _mapping_row())[0][0] == {"port": h.port}
        raise ds.HelperDown()                           # killed mid-probe

    house.helper.call = dies
    with pytest.raises(ds.HelperDown):
        await ds.probe(h, map_router=True)
    assert (await _mapping_row())[0][0] == {"port": h.port}


async def test_a_helper_that_does_not_hold_the_port_removes_nothing_and_keeps_the_record(
        house, _no_mapping_row, monkeypatch) -> None:
    monkeypatch.setattr(ds, "_calls_helper_gone", lambda: None)
    await _turn_on()
    h = await ds.load_settings()

    async def stop():
        pass

    for bound, port in ((False, 6372), (True, 6400)):   # in use elsewhere; another port
        await ds._mapping_record(6372)
        helper = FakeHelper()
        helper.bound, helper.port, helper.stop = bound, port, stop
        ds._STATE["helper"] = helper
        await ds._remove_stale_mapping(helper)
        assert helper.calls == []
        await ds.shutdown()
        assert (await _mapping_row())[0][0] == {"port": 6372}
    # A probe on an unbound helper asks for no mapping and leaves the record.
    helper = FakeHelper()
    helper.bound = False
    ds._STATE["helper"] = helper
    report = await ds.probe(h, map_router=True)
    assert not report["_mapped"] and helper.calls[0][1]["map"] is False
    assert (await _mapping_row())[0][0] == {"port": 6372}


async def test_an_old_mapping_is_removed_before_anyone_can_use_the_helper(house, _no_mapping_row,
                                                                         monkeypatch) -> None:
    """A probe (a call, a Test) that arrives while the removal is still
    going finds no helper, so it can't lose its new mapping or record."""
    await _turn_on()
    h = await ds.load_settings()
    await ds._mapping_record(6372)
    asked, answer = asyncio.Event(), asyncio.Event()

    class Slow(FakeHelper):
        async def call(self, op, timeout=30.0, **kw):
            if op == "upnp-unmap" and "stale_port" in kw:
                asked.set()
                await answer.wait()
            return await super().call(op, timeout, **kw)

    helper = Slow()

    async def start(port):
        return helper

    async def vendor():
        return True

    monkeypatch.setattr(ds, "_start_helper", start)
    monkeypatch.setattr(ds, "_ensure_vendor", vendor)
    monkeypatch.setattr(ds, "_note_firewall", lambda *a: None)
    ds._STATE["helper"] = None
    starting = asyncio.create_task(ds.reconcile())
    await asyncio.wait_for(asked.wait(), 10)
    with pytest.raises(ds.HelperDown):
        await ds.probe(h, map_router=True)
    assert ds.helper() is None
    answer.set()
    await starting
    assert ds.helper() is helper and await _mapping_row() == []
    await ds.probe(h, map_router=True)
    assert (await _mapping_row())[0][0] == {"port": h.port}
    await ds.release_mapping()


async def test_a_helper_whose_output_ended_is_not_put_to_use(house, monkeypatch) -> None:
    h = ds.HelperProc(6372)
    h.proc = SimpleNamespace(returncode=None)           # not reaped yet
    assert h.running
    h.gone = True
    assert not h.running


class _SweepHelper(FakeHelper):
    """Stands in for the helper a sweep starts."""

    made: list = []

    def __init__(self, port, *, build=True):
        assert build is False                           # a cleanup never builds
        super().__init__()
        self.port = port
        self.stopped = False
        _SweepHelper.made.append(self)

    async def start(self):
        self.ready = asyncio.get_running_loop().create_future()
        self.ready.set_result(True)

    async def stop(self):
        self.stopped = True


@pytest.fixture
def sweeper(monkeypatch):
    _SweepHelper.made = []
    monkeypatch.setattr(ds, "HelperProc", _SweepHelper)
    monkeypatch.setattr(drt, "installed", lambda: True)
    ds._STATE["helper"] = None
    ds._STATE["swept"] = False
    return _SweepHelper.made


@pytest.mark.parametrize("friend_houses", [True, False])
async def test_a_start_with_fast_transfer_off_removes_a_recorded_mapping_once(house, sweeper, monkeypatch,
                                                                               friend_houses,
                                                                               _no_mapping_row) -> None:
    from domovoi.config import settings

    monkeypatch.setattr(settings, "friend_houses_enabled", friend_houses, raising=False)
    monkeypatch.setattr(ds, "_note_firewall", lambda *a: None)
    await ds._mapping_record(6372)
    await ds.reconcile()                                # fast transfer is off (never turned on)
    assert [(h.port, h.calls, h.stopped) for h in sweeper] == \
        [(6372, [("upnp-unmap", {"stale_port": 6372})], True)]
    assert await _mapping_row() == [] and ds._STATE["helper"] is None
    await ds.reconcile()
    assert len(sweeper) == 1


async def test_the_sweep_starts_nothing_without_a_record_or_under_never(house, sweeper, monkeypatch,
                                                                        _no_mapping_row) -> None:
    from domovoi import egress

    monkeypatch.setattr(ds, "_note_firewall", lambda *a: None)
    await ds.reconcile()
    assert sweeper == []
    await ds._mapping_record(6372)
    ds._STATE["swept"] = False
    monkeypatch.setattr(egress, "policy", lambda: "never")
    await ds.reconcile()
    assert sweeper == [] and (await _mapping_row())[0][0] == {"port": 6372}