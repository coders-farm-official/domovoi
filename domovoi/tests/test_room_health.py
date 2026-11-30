"""Room and satellite health, defined once (domovoi/room_health.py).

Every state and reason a satellite can get, the room roll-up, the icon
kind, and the fields GET /v1/admin/rooms carries for the dashboard and the
phone apps (docs/API_REFERENCE.md, "Room and satellite health").
"""

from __future__ import annotations

import datetime as dt
from types import SimpleNamespace

import pytest

from domovoi import room_devices, room_health
from domovoi.main import app as core_app
from domovoi.room_health import Signals, room_health as rollup, satellite_health
from domovoi.satellite_abilities import Abilities
from domovoi.tests.auth_testkit import _db  # noqa: F401 — fixture
from domovoi.tests.conftest import requires_db
from domovoi.tests.test_rooms_registry import _core, admin, house  # noqa: F401 — fixtures

IDLE = {"mic_expected": True, "mic_fps": 31.2, "idle": True, "wake_loop_age_s": 0.1}


def _codes(sig: Signals) -> list[str]:
    return [r["code"] for r in satellite_health(sig)["reasons"]]


# ─── per satellite: every state ───────────────────────────────────────────


def test_online_and_fine_is_ok_and_hears() -> None:
    h = satellite_health(Signals(connected=True, sample=IDLE, synced_sha="abc", server_sha="abc"))
    assert h == {"state": "ok", "reasons": [], "label": "online", "hears": True}


def test_offline_is_down_and_deaf() -> None:
    h = satellite_health(Signals(connected=False))
    assert h["state"] == "down" and h["hears"] is False
    assert h["label"] == "offline" and _codes(Signals(connected=False)) == ["offline"]


def test_never_connected_is_off_not_set_up() -> None:
    sig = Signals(connected=False, paired=False, ever_seen=False)
    h = satellite_health(sig)
    assert h["state"] == "off" and h["label"] == "not set up yet" and h["hears"] is False
    # Approved or adopted (paired) but never connected: still being set up.
    assert satellite_health(Signals(connected=False, paired=True, ever_seen=False))["state"] == "off"
    # Heard from once: it is set up, so it is offline.
    assert satellite_health(Signals(connected=False, paired=True, ever_seen=True))["state"] == "down"
    assert satellite_health(Signals(connected=False, paired=False, ever_seen=True))["state"] == "down"


def test_last_heard_is_the_newest_sample_else_a_hello_after_the_pairing() -> None:
    t0 = dt.datetime(2026, 11, 29, 9, 0, tzinfo=dt.timezone.utc)
    later = t0 + dt.timedelta(minutes=5)
    sample = t0 + dt.timedelta(minutes=9)
    lh = room_health.last_heard
    assert lh(sample_at=sample, hello_at=later, paired_at=t0) == sample
    assert lh(sample_at=None, hello_at=later, paired_at=t0) == later
    # The approval stamps both at once: never heard.
    assert lh(sample_at=None, hello_at=t0, paired_at=t0) is None
    assert lh(sample_at=None, hello_at=None, paired_at=t0) is None
    assert lh(sample_at=None, hello_at=later, paired_at=None) == later


def test_needs_upgrade_is_warn_and_still_hears() -> None:
    sig = Signals(connected=True, sample=IDLE, synced_sha="old1234", server_sha="new5678")
    h = satellite_health(sig)
    assert h["state"] == "warn" and h["hears"] is True
    assert h["label"] == "online, needs upgrade"
    assert h["reasons"] == [{"code": "needs_upgrade", "label": "needs upgrade", "severity": "warn"}]


@pytest.mark.parametrize("sig", [
    Signals(connected=True, synced_sha=None, server_sha="new"),        # never reported a version
    Signals(connected=True, synced_sha="old", server_sha=None),        # no git on the server
    Signals(connected=True, synced_sha="old", server_sha="unknown"),
    Signals(connected=True, synced_sha="old", server_sha="new", can_code_sync=False),  # a phone
])
def test_an_unknown_version_or_a_device_that_updates_itself_is_not_behind(sig) -> None:
    assert "needs_upgrade" not in _codes(sig)


# ─── per satellite: every reason ──────────────────────────────────────────


REASON_CASES = [
    (Signals(connected=True, sample={**IDLE, "mic_blocked": True}), "mic_blocked", "down", False),
    (Signals(connected=True, sample={**IDLE, "mic_fps": 0.0}), "mic_silent", "down", False),
    (Signals(connected=True, sample={**IDLE, "mic_fps": 8.0}), "mic_dropping", "warn", True),
    (Signals(connected=True, sample={**IDLE, "wake_loop_age_s": 95.0}), "not_listening", "down", False),
    (Signals(connected=True, sample={**IDLE, "wake_loop_age_s": None}), "not_listening", "down", False),
    (Signals(connected=True, upgrade_state="running"), "upgrading", "warn", True),
    (Signals(connected=False, upgrade_state="running"), "upgrading", "warn", False),
    (Signals(connected=True, upgrade_state="rolled_back"), "upgrade_rolled_back", "warn", True),
    (Signals(connected=True, synced_sha="a", server_sha="b"), "needs_upgrade", "warn", True),
    (Signals(connected=True, cannot_claim=True), "update_on_device", "warn", True),
    (Signals(connected=True, sample={"reboot_needed": "network settings"}), "reboot_needed", "warn", True),
    (Signals(connected=True, sample={"throttled_flags": ["under_voltage"]}), "power_weak", "warn", True),
    (Signals(connected=True, settings_ignored=("music device setting ignored",)),
     "setting_ignored", "warn", True),
    (Signals(connected=True, sample={"settings_ignored": ["x"]}), "setting_ignored", "warn", True),
    (Signals(connected=True, sample={"battery": {"percent": 12, "charging": False, "on_power": False}}),
     "battery_low", "warn", True),
    (Signals(connected=True, mic_enabled=False), "no_mic", "ok", False),
    (Signals(connected=True, sample={**IDLE, "mic_expected": False}), "mic_off", "ok", False),
    (Signals(connected=False), "offline", "down", False),
    (Signals(connected=False, paired=False, ever_seen=False), "not_set_up", "off", False),
    (Signals(connected=False, paired=True, ever_seen=False), "not_set_up", "off", False),
]


@pytest.mark.parametrize("sig, code, state, hears", REASON_CASES)
def test_each_reason(sig, code, state, hears) -> None:
    h = satellite_health(sig)
    assert code in _codes(sig)
    assert h["state"] == state and h["hears"] is hears
    label = room_health.REASONS[code][1]
    assert label in h["label"]


def test_every_reason_code_is_covered_by_a_case() -> None:
    covered = {case[1] for case in REASON_CASES}
    assert covered == set(room_health.REASONS)


@pytest.mark.parametrize("sample", [
    {**IDLE, "wake_loop_age_s": 95.0, "idle": False},                 # a turn is open
    {**IDLE, "mic_fps": 0.0, "mic_expected": False},                  # a mic-less build
    {"throttled_flags": ["under_voltage_occurred"]},                  # in the past only
    {"battery": {"percent": 12, "charging": True}},                   # on its charger
    {"battery": {"percent": 40, "charging": False}},
    {"mic_fps": 31.0},                                                # no wake-loop field at all
])
def test_signals_that_are_not_problems(sample) -> None:
    assert satellite_health(Signals(connected=True, sample=sample))["state"] == "ok"


def test_the_most_serious_reason_comes_first_and_sets_the_state() -> None:
    sig = Signals(connected=True, sample={**IDLE, "mic_blocked": True},
                  synced_sha="a", server_sha="b")
    h = satellite_health(sig)
    assert h["state"] == "down" and _codes(sig) == ["mic_blocked", "needs_upgrade"]
    assert h["label"] == "online, microphone blocked, needs upgrade"


def test_a_mic_less_device_is_not_called_broken_for_a_silent_mic() -> None:
    sig = Signals(connected=True, mic_enabled=False, sample={**IDLE, "mic_fps": 0.0})
    assert _codes(sig) == ["no_mic"]


def test_a_muted_or_gated_mic_does_not_hear() -> None:
    # A phone in room mode paused, a Pi's voice gate: the sample says the mic
    # isn't expected now. It is not counted as hearing, so its room is deaf.
    sig = Signals(connected=True, sample={**IDLE, "mic_expected": False, "mic_fps": 0.0})
    h = satellite_health(sig)
    assert _codes(sig) == ["mic_off"] and h["hears"] is False
    assert h["label"] == "online, microphone turned off"
    assert rollup([h])["state"] == "deaf"
    with_pi = rollup([h, satellite_health(Signals(connected=True, sample=IDLE))])
    assert with_pi["state"] == "ok" and with_pi["hearing"] == 1


def test_a_stale_sample_says_nothing() -> None:
    old = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=30)).isoformat()
    fresh = dt.datetime.now(dt.timezone.utc).isoformat()
    live = SimpleNamespace(mic_enabled=True, abilities=Abilities(declared=False, names=frozenset()))
    for at, expect in ((old, []), (fresh, ["mic_blocked"])):
        state = SimpleNamespace(satellite_health={"s1": {"received_at": at, "sample": {"mic_blocked": True}}},
                                satellite_synced_sha={})
        sig = room_health.signals_for(state, satellite_id="s1", live=live, paired=True, ever_seen=True,
                                      server_sha=None, cannot_claim=False, upgrades={})
        assert _codes(sig) == expect


# ─── the room roll-up ─────────────────────────────────────────────────────


def _h(state, hears, *codes):
    return {"state": state, "hears": hears, "reasons": [{"code": c} for c in codes]}


@pytest.mark.parametrize("sats, state", [
    ([], "empty"),
    ([_h("ok", True)], "ok"),
    ([_h("ok", True), _h("ok", True)], "ok"),
    ([_h("ok", True), _h("off", False)], "ok"),           # a satellite not set up yet is no problem
    ([_h("ok", True), _h("warn", True)], "warn"),
    ([_h("ok", True), _h("down", False)], "warn"),        # one offline, the room still hears
    ([_h("warn", True)], "warn"),
    ([_h("down", False)], "deaf"),
    ([_h("down", False), _h("down", False)], "deaf"),
    ([_h("off", False)], "deaf"),                         # nothing in the room can hear
    ([_h("ok", False, "mic_off")], "deaf"),               # a muted mic alone
    ([_h("ok", False, "no_mic")], "ok"),                  # a screen with no mic: listens by design never
    ([_h("ok", False, "no_mic"), _h("ok", False, "no_mic")], "ok"),
    ([_h("warn", False, "no_mic", "needs_upgrade")], "warn"),
    ([_h("ok", False, "no_mic"), _h("down", False)], "deaf"),   # the room's listener is offline
    ([_h("warn", False), _h("off", False)], "deaf"),      # upgrading, offline for now
])
def test_room_rollup(sats, state) -> None:
    r = rollup(sats)
    assert r["state"] == state and r["total"] == len(sats)
    assert r["hearing"] == sum(1 for s in sats if s["hears"])
    assert r["label"]


def test_room_rollup_labels() -> None:
    assert rollup([])["label"] == "no satellites"
    assert rollup([_h("down", False)])["label"] == "can't hear"
    assert rollup([_h("ok", True), _h("warn", True)])["label"] == "a satellite needs attention"
    assert rollup([_h("ok", True), _h("warn", True), _h("down", False)])["label"] == \
        "2 satellites need attention"
    assert rollup([_h("ok", True), _h("ok", True)])["label"] == "all satellites fine"
    assert rollup([_h("ok", False, "no_mic")])["label"] == "no microphone"


# ─── icon kind ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("board, sat_type, kind", [
    (None, "voice", "voice"), ("raspberry_pi_zero_2_w", None, "voice"), ("linux_pc", "voice", "voice"),
    ("windows_pc", "voice", "voice"), ("android_room", "voice", "phone"), ("ios_room", None, "phone"),
    (None, "video", "video"), ("android_room", "video", "video"),
])
def test_kind(board, sat_type, kind) -> None:
    assert room_health.satellite_kind(board, sat_type) == kind


@pytest.mark.parametrize("board, sat_type, form_factor, kind", [
    ("android_room", "voice", "tablet", "tablet"), ("ios_room", None, "tablet", "tablet"),
    ("android_room", "voice", "phone", "phone"), ("ios_room", "voice", None, "phone"),
    # Only a room-mode board has a form factor; a screen stays a screen.
    ("linux_pc", "voice", "tablet", "voice"), (None, None, "tablet", "voice"),
    ("android_room", "video", "tablet", "video"),
])
def test_kind_follows_a_room_mode_device_s_form_factor(board, sat_type, form_factor, kind) -> None:
    assert room_health.satellite_kind(board, sat_type, form_factor) == kind


@requires_db
async def test_a_second_satellite_s_supports_board_and_kind_are_its_own(house, admin, monkeypatch) -> None:  # noqa: F811
    """A shared room: the Pi speaks for it and declared no list; the second
    satellite, a tablet in room mode, declared its own. Neither reads the
    other's, in the rooms API or the snapshot (by satellite id), and the
    per-room maps still describe the room's speaker for older readers."""
    from domovoi.db.repositories import SatellitesRepository
    from domovoi.db.session import session_scope

    h = house
    async with session_scope() as s:
        await SatellitesRepository(s).upsert_board(h["b"], "android_room")
    reg = room_devices.registry(core_app)
    await reg.refresh()
    pi = SimpleNamespace(satellite_id=h["a"], room_id=h["kitchen"], mic_enabled=True, board=None,
                         abilities=Abilities(declared=False, names=frozenset()))
    tablet = SimpleNamespace(satellite_id=h["b"], room_id=h["kitchen"], mic_enabled=True,
                             board="android_room", form_factor="tablet",
                             abilities=Abilities(declared=True, names=frozenset({"volume", "logs"})))
    core_app.state.active_sessions = {h["kitchen"]: pi}
    core_app.state.active_satellites = {h["a"]: pi, h["b"]: tablet}
    # What the lifespan would set up, for the snapshot to read.
    for name in ("active_dropins", "resumable_music", "wifi_status", "satellite_full_duplex",
                 "satellite_sat_type", "satellite_mic_enabled", "satellite_display",
                 "satellite_voice", "satellite_volume", "satellite_synced_sha"):
        monkeypatch.setattr(core_app.state, name, {}, raising=False)
    async with _core() as c:
        body = (await c.get("/v1/admin/rooms", headers=admin)).json()
        snap = (await c.get("/v1/admin/snapshot", headers=admin)).json()
    kitchen = next(r for r in body["rooms"] if r["room_id"] == h["kitchen"])
    sats = {s["satellite_id"]: s for s in kitchen["satellites"]}
    a, b = sats[h["a"]], sats[h["b"]]
    assert a["supports"] is None and a["kind"] == "voice"
    assert b["supports"] == ["logs", "volume"] and b["board"] == "android_room"
    assert b["kind"] == "tablet"
    assert snap["satellite_supports_by_satellite"][h["a"]] is None
    assert snap["satellite_supports_by_satellite"][h["b"]] == ["logs", "volume"]
    assert snap["satellite_board_by_satellite"][h["a"]] is None
    assert snap["satellite_board_by_satellite"][h["b"]] == "android_room"
    # The per-room maps: the room's speaker only (a Pi: absent), as before.
    assert h["kitchen"] not in snap["satellite_supports"]
    assert h["kitchen"] not in snap["satellite_board"]
    # Offline, an older app's (or a forgotten) form factor is a phone.
    core_app.state.active_satellites = {h["a"]: pi}
    monkeypatch.setattr(core_app.state, "satellite_form_factor", {}, raising=False)
    async with _core() as c:
        body = (await c.get("/v1/admin/rooms", headers=admin)).json()
    kitchen = next(r for r in body["rooms"] if r["room_id"] == h["kitchen"])
    b = next(s for s in kitchen["satellites"] if s["satellite_id"] == h["b"])
    assert b["supports"] is None and b["kind"] == "phone"


# ─── the API carries it ───────────────────────────────────────────────────


@requires_db
async def test_the_rooms_api_carries_satellite_and_room_health(house, admin, monkeypatch) -> None:  # noqa: F811
    from domovoi import git_version

    async def sha(*a, **kw):
        return "new5678"

    monkeypatch.setattr(git_version, "cached_current_sha", sha)
    h = house
    reg = room_devices.registry(core_app)
    await reg.refresh()
    pi = SimpleNamespace(satellite_id=h["a"], room_id=h["kitchen"], mic_enabled=True,
                         abilities=Abilities(declared=True,
                                             names=frozenset({"code_sync", "wake_claim"})))
    reg.satellites.update({h["a"]: pi})
    monkeypatch.setattr(core_app.state, "satellite_synced_sha", {h["a"]: "old1234"}, raising=False)
    async with _core() as c:
        body = (await c.get("/v1/admin/rooms", headers=admin)).json()
    rooms = {r["room_id"]: r for r in body["rooms"]}
    kitchen, den = rooms[h["kitchen"]], rooms[h["den"]]
    sats = {s["satellite_id"]: s for s in kitchen["satellites"]}
    a, b = sats[h["a"]], sats[h["b"]]
    # Every old field is still there.
    for key in ("satellite_id", "name", "sat_type", "board", "paired", "connected",
                "speaks_for_room", "output_latency_us", "calibrated_at", "needs_update"):
        assert key in a
    assert a["kind"] == "voice" and a["version"] == "old1234"
    assert a["health"]["state"] == "warn" and a["health"]["hears"] is True
    assert a["health"]["label"] == "online, needs upgrade"
    assert [r["code"] for r in a["health"]["reasons"]] == ["needs_upgrade"]
    # Paired by the fixture, never connected: not set up yet, never heard.
    assert b["health"]["state"] == "off" and b["health"]["label"] == "not set up yet"
    assert b["last_seen_at"] is None
    assert kitchen["health"] == {"state": "warn", "label": "a satellite needs attention",
                                 "hearing": 1, "total": 2, "problems": 1}
    assert den["health"]["state"] == "deaf"


@requires_db
async def test_last_heard_comes_from_the_newest_health_sample(house, admin, monkeypatch) -> None:  # noqa: F811
    h = house
    at = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    monkeypatch.setattr(core_app.state, "satellite_health",
                        {h["c"]: {"received_at": at.isoformat(), "sample": {"idle": True}}},
                        raising=False)
    async with _core() as c:
        body = (await c.get("/v1/admin/rooms", headers=admin)).json()
    den = next(r for r in body["rooms"] if r["room_id"] == h["den"])
    c_sat = den["satellites"][0]
    assert dt.datetime.fromisoformat(c_sat["last_seen_at"]) == at
    # Heard from, now gone: offline, not "not set up".
    assert c_sat["health"]["state"] == "down" and c_sat["health"]["label"] == "offline"


# ─── the per-device routes answer for that device only ────────────────────


def _speaker(sid, room):
    async def restart():
        _speaker.restarted.append(sid)

    return SimpleNamespace(satellite_id=sid, room_id=room, mic_enabled=True, request_restart=restart,
                           abilities=Abilities(declared=False, names=frozenset()))


_speaker.restarted = []


@requires_db
async def test_an_offline_satellite_is_not_answered_by_another_device(house, admin) -> None:  # noqa: F811
    from domovoi.main import _live_device

    h = house
    reg = room_devices.registry(core_app)
    await reg.refresh()
    phone = _speaker(h["b"], h["kitchen"])
    core_app.state.active_sessions = {h["kitchen"]: phone}
    core_app.state.active_satellites = {h["b"]: phone}
    _speaker.restarted.clear()
    # The Pi (a known satellite) is offline: nothing, never the phone.
    assert _live_device(h["a"]) is None
    assert _live_device(h["b"]) is phone
    # An older caller's room id (no satellite has it): the room's speaker.
    assert _live_device(h["kitchen"]) is phone
    async with _core() as c:
        r = await c.post("/v1/admin/satellite/restart", json={"room_id": h["a"]}, headers=admin)
        assert r.status_code == 404 and "not connected" in r.json()["detail"]
        assert _speaker.restarted == []
        r = await c.post("/v1/admin/satellite/restart", json={"room_id": h["kitchen"]}, headers=admin)
        assert r.status_code == 200, r.text
    assert _speaker.restarted == [h["b"]]


def test_a_device_whose_id_is_its_rooms_is_still_itself() -> None:
    """A satellite from before 1.5.0 connects by its room's id and may be
    only in the room map; it is the device asked for, not another one."""
    from domovoi.main import _live_device

    state = SimpleNamespace(active_sessions={}, active_satellites={})
    reg = room_devices.RoomDevices(state)
    reg.note("study", "study")
    pi = SimpleNamespace(satellite_id="study", room_id="study")
    phone = SimpleNamespace(satellite_id="study_phone", room_id="study")
    saved = getattr(core_app.state, "room_devices", None)
    core_app.state.room_devices = reg
    try:
        state.active_sessions["study"] = pi
        assert _live_device("study") is pi
        # The Pi gone, the phone speaking for the room: "study" names the Pi.
        state.active_sessions["study"] = phone
        state.active_satellites["study_phone"] = phone
        assert _live_device("study") is None
        assert _live_device("study_phone") is phone
    finally:
        core_app.state.room_devices = saved
