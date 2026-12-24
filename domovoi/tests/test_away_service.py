"""Away chat's onion in the Tor plan (tor_config) and the core's reconcile.

DB-free. The plan rules (the S1 rules from spike S1, applied to
``hs-away``): absent until the first phone has enrolled, the first one is a
reload whose keys are written first (AWAY-RESTART-STALL), later phones ride the batched reloads; Tor runs
for it with no friends and Friend Houses off; "never" or "Chat from away"
off removes it. The reconcile reuses test_friend_houses_service's fake
house (Docker and the database faked), run as on Linux.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from domovoi.away import keys as away_keys
from domovoi.away import listener as al
from domovoi.away.store import Phone, tor_auth_raw
from domovoi.friend_houses import service as svc
from domovoi.friend_houses import tor_config as tc
from domovoi.tests.friend_houses_testkit import no_tasks_left_behind  # noqa: F401  (autouse)
from domovoi.tests.test_friend_houses_service import _friend, house  # noqa: F401  (fixture)

# A real X25519 key: 52 "A"s (32 zero bytes) is a small-order point Tor must never get.
TOR_KEY = "R5AMLLNWR4SWESXFWIKOU5T2N3EU3AU5HV5V4GWRXJXT4IJYFBPQ"


@pytest.fixture(autouse=True)
async def _away_words_settled(monkeypatch):
    """No listener word or kicked reconcile outlives a test, and the
    listener-files lock is this test's own: a module-level asyncio.Lock
    binds to the loop it first had a waiter in, so a test where two writers
    meet (a held reconcile and the at-once word) bound it to its own loop
    and the next test to contend failed."""
    import asyncio as _asyncio

    from domovoi.away import routes

    monkeypatch.setattr(svc, "_FILES_LOCK", _asyncio.Lock())
    monkeypatch.setattr(svc, "_PHONES_LOCK", _asyncio.Lock())
    routes._NOW.update(task=None, again=False)
    routes._KICK.update(task=None, again=False)
    yield
    import asyncio

    for d in (routes._NOW, routes._KICK):
        task = d.get("task")
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except BaseException:  # noqa: BLE001 - cancelled on purpose
                pass
        d.update(task=None, again=False)
    # And whatever else a reconcile spawned (its listener-file writes): let
    # it finish here, so no lock is left held into the next test's loop.
    me = asyncio.current_task()
    for _ in range(200):
        others = [t for t in asyncio.all_tasks() if t is not me and not t.done()]
        if not others:
            break
        await asyncio.sleep(0.01)


def _plain(doc: dict) -> dict:
    """The file without the not-ready-yet flag (R8-DAC2-1), which a fresh test process always has."""
    doc.pop("pq_wait", None)
    return doc


def _phone(n: int) -> Phone:
    # A different real key per phone: a middle character changes (the last
    # one carries padding bits, so changing it isn't a key at all).
    return Phone(f"android-{n}", TOR_KEY[:10] + "ABCDEFGH"[n % 8] + TOR_KEY[11:], bytes([n]) * 32)


# ─── the plan (pure) ─────────────────────────────────────────────────────


def test_no_phone_no_away_onion() -> None:
    assert tc.wanted(enabled=False, internet_policy="always", friends=0, open_invites=0,
                     away_on=True, away_phones=0) == tc.Wanted(False, False, False)


def test_one_phone_runs_tor_for_away_alone() -> None:
    w = tc.wanted(enabled=False, internet_policy="always", friends=0, open_invites=0,
                  away_on=True, away_phones=1)
    assert (w.run, w.main_onion, w.pairing_onion, w.away_onion) == (True, False, False, True)
    torrc = tc.render_torrc(w)
    assert f"HiddenServiceDir {tc.DATA_MOUNT}/hs-away" in torrc
    assert f"HiddenServicePort 80 unix:{tc.RUN_MOUNT}/listen/away.sock" in torrc
    assert "hs-main" not in torrc and "hs-pairing" not in torrc


@pytest.mark.parametrize("policy,on", [("never", True), ("always", False)])
def test_never_or_away_off_removes_it(policy: str, on: bool) -> None:
    w = tc.wanted(enabled=True, internet_policy=policy, friends=1, open_invites=0,
                  away_on=on, away_phones=3)
    assert not w.away_onion
    if policy == "never":
        assert not w.run


def test_friends_unchanged_by_away() -> None:
    w = tc.wanted(enabled=True, internet_policy="sometimes", friends=2, open_invites=1)
    assert (w.run, w.main_onion, w.pairing_onion, w.away_onion) == (True, True, True, False)


def test_the_away_onion_comes_and_goes_by_reload() -> None:
    """AWAY-RESTART-STALL (retest 6): a restart replaces every onion's intro
    points and clients wait minutes for the new descriptor. The away onion
    comes with its keys already on disk (never open) and goes with the torrc
    written first, so both are reloads."""
    friends = tc.wanted(enabled=True, internet_policy="always", friends=1, open_invites=0)
    with_away = tc.wanted(enabled=True, internet_policy="always", friends=1, open_invites=0,
                          away_on=True, away_phones=1)
    two = tc.wanted(enabled=True, internet_policy="always", friends=1, open_invites=0,
                    away_on=True, away_phones=2)
    assert tc.plan_change(friends, with_away) == "reload"       # its keys first (Security 2026-12-16)
    assert tc.plan_change(with_away, two) == "reload"           # batched
    assert tc.plan_change(two, friends) == "reload"             # away off / last phone gone: torrc first
    assert tc.plan_change(None, with_away) == "start"
    alone = tc.wanted(enabled=False, internet_policy="always", friends=0, open_invites=0,
                      away_on=True, away_phones=1)
    assert tc.plan_change(alone, tc.wanted(enabled=False, internet_policy="never", friends=0,
                                           open_invites=0, away_on=True, away_phones=1)) == "stop"


def test_phone_keys_have_a_folder_of_their_own(tmp_path) -> None:
    folder = tc.TorFolder(tmp_path / "tor")
    folder.ensure()
    folder.authorize_phone("p" + "a" * 31, TOR_KEY)
    auth = folder.data / "hs-away" / "authorized_clients" / ("p" + "a" * 31 + ".auth")
    assert auth.read_text() == f"descriptor:x25519:{TOR_KEY}\n"
    assert folder.phones_authorized() == {"p" + "a" * 31}
    assert folder.authorized() == set()                        # never hs-main's
    folder.deauthorize_phone("p" + "a" * 31)
    assert folder.phones_authorized() == set()
    with pytest.raises(ValueError):
        folder.authorize_phone("../x", TOR_KEY)
    assert folder.away_socket.parent == folder.listen


def test_a_phone_file_id_follows_tors_rule() -> None:
    for device in ("android-abc", "browser:Ünï", "x" * 64):
        fid = Phone(device, TOR_KEY, bytes(32)).file_id
        assert len(fid) == 32 and fid.isalnum() and fid == fid.lower()


def test_tor_auth_key_shape() -> None:
    assert tor_auth_raw("A" * 52) == bytes(32)                  # the shape is right ...
    assert len(tor_auth_raw(TOR_KEY)) == 32
    for bad in ("A" * 51, "A" * 53, "a" * 52, "A" * 51 + "1", "A" * 51 + "=", 5, None):
        assert tor_auth_raw(bad) is None


def test_the_onion_key_tor_gets_is_the_address_the_phone_got(tmp_path) -> None:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from domovoi.friend_houses import identity as fid

    seed = bytes(range(32))
    away_keys.write_tor_keys(tmp_path, seed)
    secret = (tmp_path / "hs_ed25519_secret_key").read_bytes()
    assert secret[:32] == b"== ed25519v1-secret: type0 ==\x00\x00\x00" and len(secret) == 96
    public = (tmp_path / "hs_ed25519_public_key").read_bytes()
    assert public[32:] == Ed25519PrivateKey.from_private_bytes(seed).public_key().public_bytes_raw()
    address = (tmp_path / "hostname").read_text().strip()
    assert address == away_keys.onion_address(seed) and fid.parse_onion(address) == public[32:]
    # The expanded secret's scalar half is clamped as ed25519 does.
    assert secret[32] & 7 == 0 and secret[63] & 0x80 == 0 and secret[63] & 0x40


# ─── the reconcile ───────────────────────────────────────────────────────


@pytest.fixture
def away(house, tmp_path, monkeypatch):  # noqa: F811 — the imported fixture
    from domovoi import admin_auth

    monkeypatch.setattr(svc, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(admin_auth, "CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr(svc, "_start_away_watch", lambda: None)
    monkeypatch.setattr(svc, "_start_tor_watch", lambda: None)
    monkeypatch.setattr(svc, "_TOR_WATCH", {"task": None, "crashes": [], "gave_up": False})
    monkeypatch.setitem(svc._AWAY, "state", None)
    monkeypatch.setitem(svc._AWAY, "authorized", frozenset())
    monkeypatch.setitem(svc._AWAY, "keys", frozenset())
    monkeypatch.setitem(svc._AWAY, "publishing", {})
    monkeypatch.setitem(svc._LISTENER, "mode", (True, False))
    return house


def _tor(house):
    return house.root / "friend-houses" / "tor" / "data"


async def test_the_first_phone_starts_tor_with_its_key_already_there(away) -> None:
    away.phones.append(_phone(1))
    await svc.reconcile()
    assert away.docker.calls == ["start"]
    tor = _tor(away)
    assert "hs-away" in (tor / "torrc").read_text() and "hs-main" not in (tor / "torrc").read_text()
    # The client key, and the onion key the phone was told, are on disk
    # BEFORE Tor first starts: never an open onion.
    assert (tor / "hs-away" / "authorized_clients" / f"{_phone(1).file_id}.auth").exists()
    assert (tor / "hs-away" / "hostname").read_text().strip() == away_keys.onion_address(away_keys.onion_seed())
    phones = _plain(json.loads((away.root / "friend-houses" / "listener" / al.PHONES_FILE).read_text()))
    assert phones == {"on": True, "phones": {(bytes([1]) * 32).hex(): "android-1"}}
    # Tor has its key; the descriptor carrying it is still on its way.
    assert svc.away_status("android-1") == "publishing" and svc.away_status("android-2") == "starting"
    # Friend Houses stays off: no house keys, its status says off.
    assert not (away.root / "friend-houses" / "house-keys.json").exists()
    assert svc.status()["status"] == "off"


async def test_a_second_phone_is_a_batched_reload_and_removal_too(away) -> None:
    away.phones.append(_phone(1))
    await svc.reconcile()
    away.phones.append(_phone(2))
    await svc.reconcile()
    away.phones.pop(0)
    await svc.reconcile()
    assert away.docker.calls == ["start", "reload", "reload"]
    assert _tor(away).joinpath("hs-away", "authorized_clients").exists()
    assert {p.stem for p in (_tor(away) / "hs-away" / "authorized_clients").glob("*.auth")} == {_phone(2).file_id}


async def test_a_reconcile_logs_who_asked_its_lock_wait_and_what_it_did(away, caplog) -> None:
    """Security, retest 9, item 3a: 26 s with no timed line. A reconcile now
    logs its start (who asked, the lock wait) and its end (time, action),
    and nothing else about the house."""
    caplog.set_level("INFO", logger=svc.__name__)
    away.phones.append(_phone(1))
    await svc.reconcile("away chat")
    text = caplog.text
    assert "reconcile starts (away chat; waited " in text
    assert "reconcile done in " in text and "(start)" in text
    assert "android-1" not in text                         # no phone named
    caplog.clear()
    await svc.reconcile()
    assert "reconcile starts (unnamed; waited " in caplog.text and "(none)" in caplog.text


async def test_away_off_or_never_takes_it_away(away) -> None:
    away.phones.append(_phone(1))
    await svc.reconcile()
    away.away["on"] = False
    await svc.reconcile()
    assert away.docker.calls == ["start", "stop"]          # nothing else to do: stopped
    assert svc.away_status("android-1") is None
    away.away["on"] = True
    await svc.reconcile()
    away.policy["value"] = "never"
    await svc.reconcile()
    assert away.docker.calls == ["start", "stop", "start", "stop"]


async def test_with_friends_too_the_phones_change_is_a_reload(away) -> None:
    """AWAY-RESTART-STALL: the away onion comes and goes by reload, so the
    friends' onion keeps its intro points and descriptor."""
    away.enable()
    away.friends.append(_friend(1))
    await svc.reconcile()
    away.phones.append(_phone(1))
    await svc.reconcile()
    assert away.docker.calls == ["start", "reload"]
    torrc = (_tor(away) / "torrc").read_text()
    assert "hs-main" in torrc and "hs-away" in torrc
    away.away["on"] = False
    await svc.reconcile()
    assert away.docker.calls == ["start", "reload", "reload"]
    assert "hs-away" not in (_tor(away) / "torrc").read_text()


async def test_the_listener_serves_away_alone_without_the_house_keys(away, monkeypatch) -> None:
    modes = []

    async def ensure(_folder, mode=(True, False)):
        modes.append(mode)

    monkeypatch.setattr(svc, "_ensure_listener", ensure)
    away.phones.append(_phone(1))
    await svc.reconcile()
    assert modes == [(False, True)]
    monkeypatch.setitem(svc._LISTENER, "mode", (False, True))
    monkeypatch.setitem(svc._LISTENER, "image", "sha256:img")
    command = svc._listener_command(tc.TorFolder(away.root / "tor"))
    assert "--away-socket" in command and "--keys" not in command
    assert any(a.endswith(":/etc/fh/away-noise.key:ro") for a in command)
    assert not any("house-keys.json" in a for a in command)


async def test_the_listener_files_say_nobody_when_the_database_fails(away, monkeypatch) -> None:
    async def down():
        raise OSError("database unavailable")

    folder = away.root / "friend-houses" / "listener"
    folder.mkdir(parents=True)
    monkeypatch.setattr(svc, "_away_inputs", down)
    await svc._write_phones(folder)
    assert _plain(json.loads((folder / al.PHONES_FILE).read_text())) == {"on": False, "phones": {}}


# ─── the core's two routes for the web ───────────────────────────────────


@pytest.fixture
def quiet_listener(monkeypatch):
    """The listener's immediate word (routes._listener_now), recorded."""
    told: list[str] = []

    async def write(*a, **kw):
        told.append("files")

    async def tell(line):
        told.append(line)
        return True

    monkeypatch.setattr(svc, "write_phones_now", write)
    monkeypatch.setattr(svc, "send_listener_line", tell)
    return told


async def test_the_listener_hears_at_once_even_while_a_reconcile_is_busy(monkeypatch, quiet_listener) -> None:
    """Retest 9, item 3a: for 26 s the phone stayed admitted and heard no BYE,
    because only a reconcile rewrote the listener's list. Now every word
    rewrites it and tells the listener before any reconcile runs."""
    import asyncio

    from domovoi.away import routes

    busy = asyncio.Event()

    async def reconcile(*_why):
        await busy.wait()                          # a reconcile stuck on something

    monkeypatch.setattr(svc, "reconcile", reconcile)
    monkeypatch.setitem(routes._KICK, "task", None)
    monkeypatch.setitem(routes._KICK, "again", False)
    await routes.away_reconcile()                  # the first, now busy
    for _ in range(5):
        await asyncio.sleep(0)
    quiet_listener.clear()
    await routes.away_reconcile()                  # the admin turns away chat off
    for _ in range(5):
        await asyncio.sleep(0)
    assert quiet_listener == ["files", "away-check"]   # at once, not after the busy one
    busy.set()
    await routes._KICK["task"]


async def test_a_failing_listener_word_never_stops_the_reconcile(monkeypatch) -> None:
    import asyncio

    from domovoi.away import routes

    async def broken(*a, **kw):
        raise OSError("disk")

    ran: list[int] = []

    async def reconcile(*_why):
        ran.append(1)

    monkeypatch.setattr(svc, "write_phones_now", broken)
    monkeypatch.setattr(svc, "reconcile", reconcile)
    monkeypatch.setitem(routes._KICK, "task", None)
    monkeypatch.setitem(routes._KICK, "again", False)
    await routes.away_reconcile()
    await routes._KICK["task"]
    for _ in range(3):
        await asyncio.sleep(0)
    assert ran == [1]


async def test_words_during_a_reconcile_share_one_more_run_and_none_is_dropped(monkeypatch, quiet_listener) -> None:
    """Retest 9, item 3a: a word that came while a reconcile ran was dropped,
    and away chat turned off waited 26 s for the 30 s away watch. Now the
    running one goes once more; several words meanwhile share that run."""
    import asyncio

    from domovoi.away import routes

    gate, calls = asyncio.Event(), []

    async def reconcile(*_why):
        calls.append(1)
        await gate.wait()

    monkeypatch.setattr(svc, "reconcile", reconcile)
    monkeypatch.setitem(routes._KICK, "task", None)
    monkeypatch.setitem(routes._KICK, "again", False)
    assert await routes.away_reconcile() == {"ok": True}
    await asyncio.sleep(0)
    await routes.away_reconcile()                 # two words while the first runs
    await routes.away_reconcile()
    assert calls == [1]
    gate.set()
    await routes._KICK["task"]
    assert calls == [1, 1]                        # one more run, not two, not none
    await routes.away_reconcile()
    await routes._KICK["task"]
    assert calls == [1, 1, 1]


async def test_a_setting_changed_during_a_reconcile_is_applied_right_after(monkeypatch, quiet_listener) -> None:
    import asyncio

    from domovoi.away import routes

    setting = {"on": True}
    seen: list[bool] = []
    first = asyncio.Event()

    async def reconcile(*_why):
        seen.append(setting["on"])                # what this run read
        if len(seen) == 1:
            await first.wait()

    monkeypatch.setattr(svc, "reconcile", reconcile)
    monkeypatch.setitem(routes._KICK, "task", None)
    monkeypatch.setitem(routes._KICK, "again", False)
    await routes.away_reconcile()
    await asyncio.sleep(0)
    setting["on"] = False                         # the admin turns it off meanwhile
    await routes.away_reconcile()
    first.set()
    await routes._KICK["task"]
    assert seen == [True, False]                  # applied at once, not by the 30 s watch


async def test_the_state_route_says_what_the_core_knows(monkeypatch) -> None:
    from domovoi.away import routes

    # Not within the start-up wait (R8-DAC2-1): a young test process would
    # otherwise say pq_pending (CI 49037144771).
    monkeypatch.setattr(svc, "away_pq_pending", lambda: False)
    monkeypatch.setitem(svc._AWAY, "state", "ready")
    monkeypatch.setitem(svc._AWAY, "authorized", frozenset({_phone(1).file_id, _phone(2).file_id}))
    monkeypatch.setitem(svc._AWAY, "publishing", {_phone(2).file_id: (svc.time.monotonic() + 60, "")})
    assert await routes.away_state("android-1") == {"state": "ready", "seconds_left": None, "pq": False, "pq_pending": False, "pq_idle": False, "calls": False}
    said = await routes.away_state("android-2")
    assert said["state"] == "publishing" and type(said["seconds_left"]) is int and 59 <= said["seconds_left"] <= 60
    assert await routes.away_state("android-9") == {"state": "starting", "seconds_left": None, "pq": False, "pq_pending": False, "pq_idle": False, "calls": False}  # waits for a reload
    monkeypatch.setitem(svc._AWAY, "state", None)
    assert await routes.away_state("android-1") == {"state": None, "seconds_left": None, "pq": False, "pq_pending": False, "pq_idle": False, "calls": False}
    assert await routes.away_state(None) == {"state": None, "seconds_left": None, "pq": False, "pq_pending": False, "pq_idle": False, "calls": False}



async def test_no_torrc_names_the_away_onion_without_a_client_key_on_disk(away, monkeypatch) -> None:
    """L2: the client keys are written before the torrc, and an away onion
    whose keys aren't on disk is never configured (it would be open)."""
    monkeypatch.setattr(svc, "_retry_reconcile_later", lambda: None)
    monkeypatch.setattr(tc.TorFolder, "authorize_phone", lambda self, *a: None)   # a write that "failed"
    away.phones.append(_phone(1))
    await svc.reconcile()
    torrc = _tor(away) / "torrc"
    assert not torrc.exists() or "hs-away" not in torrc.read_text()
    assert away.docker.calls == []
    assert svc._STATE["status"] == "error"


# ─── "publishing": a new key's descriptor on its way ─────────────────────


@pytest.fixture
def clock(monkeypatch):
    """The service's monotonic clock, moved by hand."""
    import time as real_time

    now = [1000.0]
    monkeypatch.setattr(svc, "time", SimpleNamespace(monotonic=lambda: now[0], time=real_time.time))
    return now


async def test_a_new_key_is_publishing_for_its_window_then_ready(away, clock) -> None:
    away.phones.append(_phone(1))
    await svc.reconcile()                                            # a start: the longer window
    assert svc.away_status("android-1") == "publishing"
    clock[0] += svc.AWAY_PUBLISH_AFTER_START_SEC - 1
    assert svc.away_status("android-1") == "publishing"
    clock[0] += 2
    assert svc.away_status("android-1") == "ready"
    away.phones.append(_phone(2))
    await svc.reconcile()                                            # a batched reload
    assert away.docker.calls == ["start", "reload"]
    assert (svc.away_status("android-1"), svc.away_status("android-2")) == ("ready", "publishing")
    clock[0] += svc.AWAY_PUBLISH_AFTER_RELOAD_SEC + 1
    assert svc.away_status("android-2") == "ready"
    # Enrolling again with a new Tor key: that phone waits out a window again.
    away.phones[1] = Phone("android-2", TOR_KEY[:20] + "Z" + TOR_KEY[21:], bytes([9]) * 32)
    await svc.reconcile()
    assert (svc.away_status("android-1"), svc.away_status("android-2")) == ("ready", "publishing")
    # A reload with nothing new starts no window.
    clock[0] += svc.AWAY_PUBLISH_AFTER_RELOAD_SEC + 1
    await svc.reconcile()
    assert (svc.away_status("android-1"), svc.away_status("android-2")) == ("ready", "ready")
    # The house without a device asked about: the onion's own state.
    assert svc.away_status(None) == "ready"


async def test_seconds_left_counts_down_the_window_and_is_null_outside_it(away, clock) -> None:
    assert svc.away_seconds_left("android-1") is None                # not running
    away.phones.append(_phone(1))
    await svc.reconcile()                                            # a start: the longer window
    assert svc.away_seconds_left("android-1") == int(svc.AWAY_PUBLISH_AFTER_START_SEC)
    clock[0] += 30.4
    assert svc.away_seconds_left("android-1") == int(svc.AWAY_PUBLISH_AFTER_START_SEC) - 30  # rounded up
    clock[0] = 1000.0 + svc.AWAY_PUBLISH_AFTER_START_SEC - 0.2
    assert svc.away_seconds_left("android-1") == 1                   # still publishing: never 0 early
    clock[0] += 0.2
    assert svc.away_status("android-1") == "ready"
    assert svc.away_seconds_left("android-1") is None                # window over: null, not 0 or negative
    clock[0] += 500
    assert svc.away_seconds_left("android-1") is None
    assert svc.away_seconds_left("android-9") is None                # not authorized: starting
    assert svc.away_seconds_left(None) is None
    away.phones.append(_phone(2))
    await svc.reconcile()                                            # a batched reload: the shorter one
    assert svc.away_seconds_left("android-2") == int(svc.AWAY_PUBLISH_AFTER_RELOAD_SEC)
    svc.away_reached("android-2", away.phones[1].noise_pub.hex())     # found over the onion: ready
    assert svc.away_seconds_left("android-2") is None


async def test_a_restart_republishes_every_phone(away, clock) -> None:
    away.phones.append(_phone(1))
    await svc.reconcile()
    clock[0] += svc.AWAY_PUBLISH_AFTER_START_SEC + 1
    assert svc.away_status("android-1") == "ready"
    away.enable()
    away.friends.append(_friend(1))                                  # the house onion appears
    await svc.reconcile()
    # ...and the client Tor reloads for the friend's key (retest 5).
    assert away.docker.calls == ["start", "restart", "reload"]
    assert svc.away_status("android-1") == "publishing"


async def test_a_request_from_the_phone_ends_publishing_early(away, clock) -> None:
    away.phones.append(_phone(1))
    await svc.reconcile()
    svc.away_reached("android-1", (bytes([7]) * 32).hex())           # not its key: no proof
    svc.away_reached("android-2", (bytes([1]) * 32).hex())
    assert svc.away_status("android-1") == "publishing"
    svc.away_reached("android-1", (bytes([1]) * 32).hex())
    assert svc.away_status("android-1") == "ready"


async def test_the_away_onion_going_forgets_the_windows(away, clock) -> None:
    away.phones.append(_phone(1))
    await svc.reconcile()
    away.away["on"] = False
    await svc.reconcile()
    assert svc._AWAY["publishing"] == {} and svc._AWAY["keys"] == frozenset()
    assert svc.away_status("android-1") is None


# ─── the last phone leaving (S1: an onion with no clients is open) ────────


async def test_the_last_phone_leaving_stops_tor_when_nothing_else_runs(away) -> None:
    away.phones.append(_phone(1))
    await svc.reconcile()
    away.phones.clear()                                              # what away.leave leaves behind
    await svc.reconcile()
    assert away.docker.calls == ["start", "stop"]                    # never a reload with no clients
    assert svc.away_status("android-1") is None and svc._AWAY["authorized"] == frozenset()


async def test_the_last_phone_leaving_reloads_tor_without_hs_away(away) -> None:
    away.enable()
    away.friends.append(_friend(1))
    away.phones.append(_phone(1))
    await svc.reconcile()
    assert "hs-away" in (_tor(away) / "torrc").read_text()
    away.phones.clear()
    await svc.reconcile()
    assert away.docker.calls == ["start", "reload"]                  # the torrc went first
    assert "hs-away" not in (_tor(away) / "torrc").read_text()
    assert tc.TorFolder(_tor(away).parent).phones_authorized() == set()
    phones = _plain(json.loads((away.root / "friend-houses" / "listener" / al.PHONES_FILE).read_text()))
    assert phones == {"on": True, "phones": {}}


async def test_the_torrc_goes_before_the_last_phones_key(away, monkeypatch) -> None:
    """R7-AWAY-4: when hs-away goes and Tor keeps running for friends, the
    torrc without it is written first; a write that fails leaves the
    phone's key where it was, never a torrc naming hs-away over an empty
    client folder (an onion a self-restarting Tor would serve open)."""
    away.enable()
    away.friends.append(_friend(1))
    away.phones.append(_phone(1))
    await svc.reconcile()
    monkeypatch.setattr(svc, "_retry_reconcile_later", lambda: None)

    def full_disk(self, w):
        raise OSError("no space left on device")

    monkeypatch.setattr(tc.TorFolder, "write_torrc", full_disk)
    away.phones.clear()
    await svc.reconcile()
    assert svc._STATE["status"] == "error"
    assert "hs-away" in (_tor(away) / "torrc").read_text()
    assert tc.TorFolder(_tor(away).parent).phones_authorized() == {_phone(1).file_id}
    assert away.docker.calls == ["start"]


# ─── a reconcile with nothing new, and the core coming back (R7-AWAY-3/-5) ─


async def test_a_reconcile_that_changed_nothing_doesnt_reload_tor(away) -> None:
    away.phones.append(_phone(1))
    await svc.reconcile()
    await svc.reconcile()                                            # the web said "changed", nothing did
    await svc.reconcile()
    assert away.docker.calls == ["start"]
    away.phones.append(_phone(2))
    await svc.reconcile()                                            # a real change still reloads
    assert away.docker.calls == ["start", "reload"]
    await svc.reconcile()
    assert away.docker.calls == ["start", "reload"]


def _core_restarted(monkeypatch) -> None:
    """What a core restart forgets (the Tor container keeps running)."""
    monkeypatch.setitem(svc._STATE, "applied", None)
    monkeypatch.setitem(svc._STATE, "applied_digest", None)
    monkeypatch.setitem(svc._AWAY, "state", None)
    monkeypatch.setitem(svc._AWAY, "authorized", frozenset())
    monkeypatch.setitem(svc._AWAY, "keys", frozenset())
    monkeypatch.setitem(svc._AWAY, "publishing", {})


async def test_a_core_restart_over_a_running_tor_with_the_same_config_leaves_it(away, monkeypatch) -> None:
    away.phones.append(_phone(1))
    await svc.reconcile()
    _core_restarted(monkeypatch)
    await svc.reconcile()
    assert away.docker.calls == ["start", "state"]                   # no start that applies nothing, no restart
    assert svc.away_status("android-1") == "publishing"             # never "ready" on faith


async def test_a_core_restart_over_a_running_tor_with_new_keys_restarts_it(away, monkeypatch) -> None:
    """A phone enrolled (or removed) while the core was down: "docker start"
    on the running container would apply nothing and be recorded as
    applied. It restarts instead, and the phone waits out a window."""
    away.phones.append(_phone(1))
    await svc.reconcile()
    _core_restarted(monkeypatch)
    away.phones.append(_phone(2))
    await svc.reconcile()
    assert away.docker.calls == ["start", "state", "restart"]
    assert svc.away_status("android-2") == "publishing"
    # A core that died between writing the files and applying them: the
    # record says nothing was applied, so the next boot restarts too.
    tc.TorFolder(_tor(away).parent).set_applied(None)
    _core_restarted(monkeypatch)
    await svc.reconcile()
    assert away.docker.calls[-2:] == ["state", "restart"]


async def test_a_core_restart_with_a_new_tor_image_recreates_it(away, monkeypatch) -> None:
    away.phones.append(_phone(1))
    await svc.reconcile()
    _core_restarted(monkeypatch)
    away.docker.image_ok = False
    await svc.reconcile()
    assert away.docker.calls == ["start", "state", "start"]          # start recreates on the new image


async def test_the_applied_record_lives_outside_what_tor_mounts(away) -> None:
    away.phones.append(_phone(1))
    await svc.reconcile()
    folder = tc.TorFolder(_tor(away).parent)
    assert folder.applied_digest() == folder.config_digest()
    assert not (folder.data / tc.TorFolder.APPLIED_NAME).exists()
    away.away["on"] = False
    await svc.reconcile()                                            # Tor stops: nothing is applied
    assert folder.applied_digest() is None


async def test_a_failed_reload_never_lets_the_same_config_skip_the_next(away, monkeypatch) -> None:
    """The reload for phone 2 fails (Tor may have half taken it); phone 2
    then goes, so the files say exactly what was applied before. That
    reconcile still reloads: nothing counts as applied after a failure."""
    from domovoi.friend_houses import tor_runtime as rt

    monkeypatch.setattr(svc, "_retry_reconcile_later", lambda: None)
    away.phones.append(_phone(1))
    await svc.reconcile()
    good = svc._STATE["applied_digest"]
    assert good is not None
    real_reload = rt.reload

    async def broken(roles=rt.ROLES):
        away.docker.calls.append("reload-failed")
        raise RuntimeError("docker: no answer")

    monkeypatch.setattr(rt, "reload", broken)
    away.phones.append(_phone(2))
    await svc.reconcile()
    assert svc._STATE["status"] == "error" and svc._STATE["applied_digest"] is None
    assert tc.TorFolder(_tor(away).parent).applied_digest() is None
    monkeypatch.setattr(rt, "reload", real_reload)
    away.phones.pop()
    await svc.reconcile()
    assert tc.TorFolder(_tor(away).parent).config_digest() == good
    assert away.docker.calls == ["start", "reload-failed", "reload"]
    assert svc._STATE["applied_digest"] == good


async def test_replacing_the_only_phone_writes_the_new_key_before_removing_the_old(away, monkeypatch) -> None:
    """One phone removed and another enrolled in the same reconcile: the
    client folder is never empty, not even when writing the new key fails."""
    monkeypatch.setattr(svc, "_retry_reconcile_later", lambda: None)
    away.phones.append(_phone(1))
    await svc.reconcile()
    folder = tc.TorFolder(_tor(away).parent)
    seen: list[set[str]] = []
    real_deauthorize = tc.TorFolder.deauthorize_phone

    def watched(self, phone_id):
        real_deauthorize(self, phone_id)
        seen.append(self.phones_authorized())

    monkeypatch.setattr(tc.TorFolder, "deauthorize_phone", watched)
    away.phones[:] = [_phone(2)]
    await svc.reconcile()
    assert seen == [{_phone(2).file_id}]                             # the old went with the new already there
    assert folder.phones_authorized() == {_phone(2).file_id}
    # And a new key that can't be written leaves the old one in place.
    real_authorize = tc.TorFolder.authorize_phone

    def full_disk(self, phone_id, key):
        if phone_id == _phone(3).file_id:
            raise OSError("no space left on device")
        real_authorize(self, phone_id, key)

    monkeypatch.setattr(tc.TorFolder, "authorize_phone", full_disk)
    away.phones[:] = [_phone(3)]
    await svc.reconcile()
    assert svc._STATE["status"] == "error"
    assert folder.phones_authorized() == {_phone(2).file_id}



# ─── AWAY-RESTART-STALL (Security's conditions, 2026-12-16) ──────────────


async def test_coming_the_phones_key_is_on_disk_before_the_torrc_names_hs_away(away, monkeypatch) -> None:
    """Condition 1: phone keys, then the torrc, then the reload."""
    away.enable()
    away.friends.append(_friend(1))
    await svc.reconcile()
    seen: list[bool] = []
    real = tc.TorFolder.write_torrc

    def watch(self, w):
        if w.away_onion:
            seen.append(bool(self.phones_authorized()))
        return real(self, w)

    monkeypatch.setattr(tc.TorFolder, "write_torrc", watch)
    away.phones.append(_phone(1))
    await svc.reconcile()
    assert seen and all(seen)
    assert away.docker.calls == ["start", "reload"]


async def test_coming_a_failure_between_the_key_and_the_torrc_names_nothing_and_reloads_nothing(
        away, monkeypatch) -> None:
    away.enable()
    away.friends.append(_friend(1))
    await svc.reconcile()
    monkeypatch.setattr(svc, "_retry_reconcile_later", lambda: None)

    def full_disk(self, w):
        raise OSError("no space left on device")

    monkeypatch.setattr(tc.TorFolder, "write_torrc", full_disk)
    away.phones.append(_phone(1))
    await svc.reconcile()
    assert "hs-away" not in (_tor(away) / "torrc").read_text()
    assert away.docker.calls == ["start"]


async def test_going_with_the_reload_put_off_the_torrc_and_keys_are_already_right(away, monkeypatch) -> None:
    """Condition 2, and the put-off reload: the torrc without hs-away and the
    keys out at once; the listener's phones.json says nobody at once; the
    reload follows when the spacing allows."""
    import time as _time

    away.enable()
    away.friends.append(_friend(1))
    away.phones.append(_phone(1))
    await svc.reconcile()
    later: list[float] = []
    monkeypatch.setattr(svc, "RELOAD_MIN_INTERVAL_SEC", 3600.0)
    monkeypatch.setattr(svc, "_reload_later", lambda wait: later.append(wait))
    svc._STATE["last_reload"] = _time.monotonic()
    away.phones.clear()
    await svc.reconcile()
    assert "hs-away" not in (_tor(away) / "torrc").read_text()
    assert tc.TorFolder(_tor(away).parent).phones_authorized() == set()
    phones = _plain(json.loads((away.root / "friend-houses" / "listener" / al.PHONES_FILE).read_text()))
    assert phones == {"on": True, "phones": {}}
    assert later and away.docker.calls == ["start"]          # the reload is owed, not lost
    assert svc._STATE["reload_owed"] is True


async def test_away_back_on_right_after_off_reloads_at_once_once_per_window(away, monkeypatch) -> None:
    """Retest 10: a quick off and on left the away address out for the 60 s
    reload spacing, though the listener was back in under 5 s. Coming back
    on reloads at once; a second quick toggle within the window waits the
    spacing as before (never more than one extra reload per window)."""
    import time as _time

    away.enable()
    away.friends.append(_friend(1))
    away.phones.append(_phone(1))
    await svc.reconcile()
    later: list[float] = []
    monkeypatch.setattr(svc, "RELOAD_MIN_INTERVAL_SEC", 3600.0)
    monkeypatch.setattr(svc, "_reload_later", lambda wait: later.append(wait))
    svc._STATE["last_reload"] = float("-inf")             # never (not 0.0: a fresh runner's clock is low)
    away.phones.clear()                                       # off: Tor drops the away address
    await svc.reconcile()
    assert later == [] and svc._STATE["last_action"] == "reload"
    assert not svc._STATE["applied"].away_onion
    assert svc._STATE["last_reload"] > _time.monotonic() - 60  # inside the spacing now
    away.phones.append(_phone(1))                             # on again at once
    await svc.reconcile()
    assert later == [] and svc._STATE["last_action"] == "reload"
    assert svc._STATE["applied"].away_onion
    assert "hs-away" in (_tor(away) / "torrc").read_text()
    assert svc._STATE["away_early_at"] is not None
    svc._STATE["last_reload"] = float("-inf")             # never (not 0.0: a fresh runner's clock is low)
    away.phones.clear()                                       # a second quick toggle ...
    await svc.reconcile()
    assert later == [] and not svc._STATE["applied"].away_onion
    away.phones.append(_phone(1))                             # ... inside the window: spaced again
    await svc.reconcile()
    assert later and svc._STATE["last_action"] == "reload put off"


async def test_a_reload_with_away_already_on_is_still_spaced(away, monkeypatch) -> None:
    """Only away chat coming back skips the spacing: another change while it
    is on (a second phone) waits as before."""
    import time as _time

    away.enable()
    away.friends.append(_friend(1))
    away.phones.append(_phone(1))
    await svc.reconcile()
    later: list[float] = []
    monkeypatch.setattr(svc, "RELOAD_MIN_INTERVAL_SEC", 3600.0)
    monkeypatch.setattr(svc, "_reload_later", lambda wait: later.append(wait))
    svc._STATE["last_reload"] = _time.monotonic()
    away.phones.append(_phone(2))
    await svc.reconcile()
    assert later and svc._STATE["last_action"] == "reload put off"
    assert svc._STATE["away_early_at"] is None


@pytest.mark.parametrize("raw", [
    bytes(32),                                                                       # zero
    bytes([1]) + bytes(31),                                                          # one
    bytes.fromhex("e0eb7a7c3b41b8ae1656e3faf19fc46ada098deb9c32b1fd866205165f49b800"),  # order 8
])
def test_a_small_order_tor_key_is_not_usable(raw) -> None:
    from domovoi.away.store import tor_auth_usable

    assert not tor_auth_usable(raw)


def test_a_real_tor_key_is_usable_and_a_wrong_length_is_not() -> None:
    from domovoi.away.store import tor_auth_usable

    assert tor_auth_usable(tor_auth_raw(TOR_KEY))
    assert not tor_auth_usable(None) and not tor_auth_usable(b"\x09" * 31)


async def test_a_phone_with_an_unusable_tor_key_is_never_given_to_tor_and_counts_as_not_set_up(away) -> None:
    """Security's Info (2026-12-16): a key stored before enrolment checked it
    is skipped; alone, it leaves no away onion at all (never an open one)."""
    away.phones.append(Phone("android-zero", "A" * 52, bytes([9]) * 32))
    await svc.reconcile()
    assert away.docker.calls == []
    assert not (_tor(away) / "torrc").exists() or "hs-away" not in (_tor(away) / "torrc").read_text()
    away.phones.append(_phone(1))
    await svc.reconcile()
    assert tc.TorFolder(_tor(away).parent).phones_authorized() == {_phone(1).file_id}



# ─── R8-DELTA-2: an unusable key counts as not enrolled everywhere ───────


ZERO_PHONE = Phone("android-zero", "A" * 52, bytes([9]) * 32)


def _watch_writes(monkeypatch) -> list[str]:
    """Every torrc write: a failure if it names hs-away while the phones'
    key folder is empty (the on-disk state R7-AWAY-4 closed)."""
    bad: list[str] = []
    real = tc.TorFolder.write_torrc
    real_sync = svc._sync_phone_files

    def write(self, w):
        if w.away_onion and not self.phones_authorized():
            bad.append("torrc names hs-away over an empty folder")
        return real(self, w)

    def sync(folder, phones):
        real_sync(folder, phones)
        try:
            named = "hs-away" in (folder.data / "torrc").read_text()
        except OSError:
            named = False
        if named and not folder.phones_authorized():
            bad.append("keys emptied while the torrc names hs-away")

    monkeypatch.setattr(tc.TorFolder, "write_torrc", write)
    monkeypatch.setattr(svc, "_sync_phone_files", sync)
    return bad


async def test_r8_delta_2_the_last_usable_phone_leaving_takes_hs_away_by_reload(away, monkeypatch) -> None:
    """Security's case 1: a friend, one good phone and one stored with 52 "A"s;
    the good phone leaves. Before: status "error", the torrc still naming
    hs-away over an empty folder, no reload."""
    bad = _watch_writes(monkeypatch)
    away.enable()
    away.friends.append(_friend(1))
    away.phones.extend([_phone(1), ZERO_PHONE])
    await svc.reconcile()
    assert "hs-away" in (_tor(away) / "torrc").read_text()
    away.phones.remove(_phone(1))
    await svc.reconcile()
    assert svc._STATE["status"] == "on"
    assert away.docker.calls == ["start", "reload"]
    assert "hs-away" not in (_tor(away) / "torrc").read_text()
    assert tc.TorFolder(_tor(away).parent).phones_authorized() == set()
    phones = _plain(json.loads((away.root / "friend-houses" / "listener" / al.PHONES_FILE).read_text()))
    assert phones == {"on": True, "phones": {}}
    assert bad == []


async def test_r8_delta_2_a_boot_with_only_an_unusable_phone_starts_tor_for_the_friends(away, monkeypatch) -> None:
    """Security's case 2: before, status "error" and no Docker call at all
    (Friend Houses down for as long as that row existed)."""
    bad = _watch_writes(monkeypatch)
    away.enable()
    away.friends.append(_friend(1))
    away.phones.append(ZERO_PHONE)
    await svc.reconcile()
    assert svc._STATE["status"] == "on"
    assert away.docker.calls == ["start"]
    torrc = (_tor(away) / "torrc").read_text()
    assert "hs-main" in torrc and "hs-away" not in torrc
    assert bad == []


async def test_r8_delta_2_only_an_unusable_phone_and_no_friends_runs_nothing(away) -> None:
    away.phones.append(ZERO_PHONE)
    await svc.reconcile()
    assert away.docker.calls == [] and svc._STATE["status"] != "error"


# ─── retest 8, S4: phones hear BYE away_off before Tor takes hs-away down ─


def _order(away, monkeypatch, *, listener="answers"):
    """Record the order of: phones.json written, the listener told, the
    reload, the stop. ``listener``: "answers", "absent" or "hangs"."""
    import asyncio

    events: list[str] = []
    monkeypatch.setattr(svc, "AWAY_BYE_FLUSH_SEC", 0.2)
    real_write = svc.write_phones_now

    async def write(*a, **kw):
        await real_write(*a, **kw)
        doc = json.loads((away.root / "friend-houses" / "listener" / al.PHONES_FILE).read_text())
        events.append("phones.json on" if doc.get("on") and doc.get("phones") else "phones.json off")

    async def tell(line):
        if listener == "absent":
            return False
        if listener == "hangs":
            await asyncio.sleep(10)
        events.append(f"told {line}")
        return True

    from domovoi.friend_houses import tor_runtime as rt

    real_reload, real_stop = rt.reload, rt.stop

    async def reload(roles=rt.ROLES):
        events.append("reload")
        await real_reload(roles)

    async def stop(*a, **kw):
        events.append("stop")
        await real_stop(*a, **kw)

    monkeypatch.setattr(svc, "write_phones_now", write)
    monkeypatch.setattr(svc, "send_listener_line", tell)
    monkeypatch.setattr(rt, "reload", reload)
    monkeypatch.setattr(rt, "stop", stop)
    return events


async def test_away_off_by_reload_tells_the_listener_after_the_files_and_before_the_hup(away, monkeypatch) -> None:
    away.enable()
    away.friends.append(_friend(1))
    away.phones.append(_phone(1))
    await svc.reconcile()
    events = _order(away, monkeypatch)
    away.away["on"] = False
    await svc.reconcile()
    told = events.index("told away-check")
    assert "phones.json off" in events[:told]                 # the file first
    assert events.index("reload") > told                       # then the HUP, after the listener
    assert "hs-away" not in (_tor(away) / "torrc").read_text()


async def test_the_phone_list_never_waits_for_the_friend_files(away, monkeypatch) -> None:
    """The friend files can take seconds (fsync on a busy disk): away chat
    off reaches phones.json while their lock is held."""
    import asyncio

    away.enable()
    away.phones.append(_phone(1))
    await svc.reconcile()
    phones = away.root / "friend-houses" / "listener" / al.PHONES_FILE
    assert json.loads(phones.read_text())["on"] is True
    away.away["on"] = False
    async with svc._FILES_LOCK:                      # a slow write of the friend files
        await asyncio.wait_for(svc.write_phones_now(), 2)
    assert _plain(json.loads(phones.read_text())) == {"on": False, "phones": {}}


async def test_a_change_during_a_long_reconcile_reaches_phones_json_at_once(away, monkeypatch) -> None:
    """Security's condition for retest 9, 3a: with a reconcile held in its
    Tor step, away chat switched off is on disk for the listener at once
    (well before that reconcile ends), and one more reconcile follows."""
    import asyncio

    from domovoi.away import routes
    from domovoi.friend_houses import tor_runtime as rt

    away.enable()
    away.friends.append(_friend(1))
    away.phones.extend([_phone(1), _phone(2)])
    await svc.reconcile()
    held = asyncio.Event()
    entered = asyncio.Event()
    real_reload = rt.reload

    async def slow_reload(roles=rt.ROLES):
        entered.set()
        await held.wait()                                  # a long Tor step
        await real_reload(roles)

    monkeypatch.setattr(rt, "reload", slow_reload)
    monkeypatch.setitem(routes._KICK, "task", None)
    monkeypatch.setitem(routes._KICK, "again", False)
    away.phones.pop()                                      # one phone leaves: a reload, held
    routes.kick()
    await asyncio.wait_for(entered.wait(), 5)
    away.away["on"] = False                                # the admin turns away chat off meanwhile
    routes.kick()
    phones = away.root / "friend-houses" / "listener" / al.PHONES_FILE
    for _ in range(200):
        if not json.loads(phones.read_text()).get("on"):
            break
        await asyncio.sleep(0.01)
    assert _plain(json.loads(phones.read_text())) == {"on": False, "phones": {}}   # on disk, at once
    assert not routes._KICK["task"].done()                 # the held reconcile is still running
    held.set()
    await asyncio.wait_for(routes._KICK["task"], 10)
    assert "hs-away" not in (_tor(away) / "torrc").read_text()   # the one more reconcile took it away


async def test_away_off_by_stop_tells_the_listener_before_the_stop(away, monkeypatch) -> None:
    away.phones.append(_phone(1))
    await svc.reconcile()
    events = _order(away, monkeypatch)
    away.away["on"] = False
    await svc.reconcile()
    assert events.index("told away-check") < events.index("stop")
    assert "phones.json off" in events[:events.index("told away-check")]


async def test_a_hung_listener_holds_the_hup_no_longer_than_the_flush_time(away, monkeypatch) -> None:
    import time as _time

    away.enable()
    away.friends.append(_friend(1))
    away.phones.append(_phone(1))
    await svc.reconcile()
    events = _order(away, monkeypatch, listener="hangs")
    away.away["on"] = False
    t0 = _time.monotonic()
    await svc.reconcile()
    assert "reload" in events and _time.monotonic() - t0 < 2.0    # bounded by 0.2 s, not 10 s
    assert "hs-away" not in (_tor(away) / "torrc").read_text()


async def test_no_listener_means_no_wait(away, monkeypatch) -> None:
    away.enable()
    away.friends.append(_friend(1))
    away.phones.append(_phone(1))
    await svc.reconcile()
    events = _order(away, monkeypatch, listener="absent")
    away.away["on"] = False
    await svc.reconcile()
    assert "reload" in events and not any(e.startswith("told") for e in events)


@pytest.mark.parametrize("change", ["second phone leaves", "shard goes"])
async def test_nothing_waits_unless_hs_away_goes(away, monkeypatch, change) -> None:
    away.enable()
    away.friends.append(_friend(1))
    away.phones.extend([_phone(1), _phone(2)])
    await svc.reconcile()
    events = _order(away, monkeypatch)
    if change == "second phone leaves":
        away.phones.pop()
    else:
        away.friends.append(_friend(2))
    await svc.reconcile()
    assert not any(e.startswith("told") for e in events)


async def test_the_listener_runs_its_check_on_away_check_and_ignores_other_lines() -> None:
    import asyncio

    from domovoi.friend_houses import listener as fl

    checks: list[int] = []
    away_state = SimpleNamespace(watch_once=lambda: checks.append(1), from_core=lambda b: None)
    answers: list[str] = []
    state = SimpleNamespace(answer=answers.append)
    reader = asyncio.StreamReader()
    for line in (b"away-check\n", b"away-check now\n", b"AWAY-CHECK\n", b"\n"):
        reader.feed_data(line)
    reader.feed_eof()
    await fl.read_answers(reader, state, away_state)
    assert checks == [1]                                        # only the exact line
    assert all("away-check" not in a.lower() or a.strip() != "away-check" for a in answers)


@pytest.mark.parametrize("error", [OSError("pipe"), ValueError("odd")])
@pytest.mark.parametrize("path", ["stop", "reload"])
async def test_a_tell_that_raises_never_keeps_tor_from_the_stop_or_the_reload(away, monkeypatch, error, path) -> None:
    """Security, read of 293efbea0: before, an exception from the tell left
    Tor running (stop) or the reload unsent, retried 120 s later."""
    if path == "reload":
        away.enable()
        away.friends.append(_friend(1))
    away.phones.append(_phone(1))
    await svc.reconcile()
    events = _order(away, monkeypatch)

    async def raises(line):
        raise error

    monkeypatch.setattr(svc, "send_listener_line", raises)
    away.away["on"] = False
    await svc.reconcile()
    assert path in events
    assert svc._STATE["status"] != "error"


async def test_a_failing_check_on_away_check_never_ends_the_reader() -> None:
    import asyncio

    from domovoi.friend_houses import listener as fl

    def broken():
        raise RuntimeError("phones.json unreadable")

    answered: list[str] = []
    reader = asyncio.StreamReader()
    for line in (b"away-check\n", b"stored 00\n"):
        reader.feed_data(line)
    reader.feed_eof()
    await fl.read_answers(reader, SimpleNamespace(answer=answered.append),
                          SimpleNamespace(watch_once=broken, from_core=lambda b: None))
    assert answered == ["stored 00\n"]                          # the next line was still read


# ─── the fold's asks (Security and Core, retest 9) ───────────────────────


async def test_listener_words_meanwhile_share_one_more_run(monkeypatch) -> None:
    """One word running and one more after: a burst of words (status polls)
    never piles up tasks on the writer's lock (Security's option)."""
    import asyncio

    from domovoi.away import routes

    gate, writes = asyncio.Event(), []

    async def write(*a, **kw):
        writes.append(1)
        if len(writes) == 1:
            await gate.wait()

    async def tell(line):
        return True

    monkeypatch.setattr(svc, "write_phones_now", write)
    monkeypatch.setattr(svc, "send_listener_line", tell)
    routes._listener_soon()
    await asyncio.sleep(0)
    for _ in range(5):
        routes._listener_soon()                                  # five words while it runs
    gate.set()
    await routes._NOW["task"]
    assert writes == [1, 1]                                      # one more run, not five


async def test_a_slow_listener_word_says_where_the_time_went(monkeypatch, caplog) -> None:
    import asyncio

    from domovoi.away import routes

    caplog.set_level("INFO", logger=routes.__name__)
    monkeypatch.setattr(routes, "SLOW_WORD_SEC", 0.05)

    async def slow_write(*a, **kw):
        await asyncio.sleep(0.1)

    async def tell(line):
        return True

    monkeypatch.setattr(svc, "write_phones_now", slow_write)
    monkeypatch.setattr(svc, "send_listener_line", tell)
    routes._listener_soon()
    await routes._NOW["task"]
    assert "the listener's word took" in caplog.text and "(the files" in caplog.text


async def test_a_web_word_the_core_missed_is_sent_again_soon(monkeypatch) -> None:
    """Core's ask: the web gives up on the core after 5 s; the word is then
    sent again in the background, not left to the core's 30 s watch."""
    import asyncio

    from web.backend.api import away as wa

    tries: list[int] = []

    async def post():
        tries.append(1)
        return len(tries) >= 2                                   # the first try fails

    monkeypatch.setattr(wa, "_post_reconcile", post)
    monkeypatch.setattr(wa, "TELL_CORE_RETRY_SEC", (0.01, 0.01, 0.01))
    monkeypatch.setitem(wa._RETRYING, "task", None)
    assert await wa.tell_core(None) is False
    await asyncio.wait_for(wa._RETRYING["task"], 2)
    assert tries == [1, 1]                                       # told on the next try, then stopped


async def test_a_web_word_that_reaches_the_core_starts_no_retry(monkeypatch) -> None:
    from web.backend.api import away as wa

    async def post():
        return True

    monkeypatch.setattr(wa, "_post_reconcile", post)
    monkeypatch.setitem(wa._RETRYING, "task", None)
    assert await wa.tell_core(None) is True and wa._RETRYING["task"] is None


async def test_a_reader_that_fails_is_named_as_the_cause(monkeypatch) -> None:
    import asyncio

    from domovoi.friend_houses import listener as fl

    async def broken(reader, state, away):
        raise OSError("pipe read")

    monkeypatch.setattr(fl, "read_answers", broken)
    why = await asyncio.wait_for(fl.until_stopped(asyncio.StreamReader(), None, None, asyncio.Event()), 2)
    assert why == "reading core's lines failed (OSError)"


@pytest.mark.parametrize("how", ["sigterm", "pipe"])
async def test_the_listener_stops_on_sigterm_or_its_pipe_closing(how) -> None:
    """Core's ask: the listener (PID 1 in its container) stops promptly on
    SIGTERM as on its pipe closing; serve() then closes its sockets first
    and says its BYEs."""
    import asyncio

    from domovoi.friend_houses import listener as fl

    reader = asyncio.StreamReader()
    stop = asyncio.Event()
    state = SimpleNamespace(answer=lambda line: None)
    if how == "sigterm":
        asyncio.get_running_loop().call_later(0.05, stop.set)
        why = await asyncio.wait_for(fl.until_stopped(reader, state, None, stop), 2)
        assert why == "SIGTERM"
    else:
        reader.feed_eof()
        why = await asyncio.wait_for(fl.until_stopped(reader, state, None, stop), 2)
        assert why == "core closed the pipe"


def test_a_refusal_is_logged_with_its_op_and_code_only(caplog) -> None:
    """A refusal comes back as HTTP 200 from the web; the log must not read
    it as served (D16)."""
    import logging

    from domovoi.away import bridge

    caplog.set_level(logging.INFO, logger=bridge.__name__)
    payload = {"device_id": "android-alex", "request": {"op": "chat.send", "text": "secret words"}}
    bridge._log_not_served(payload, "bye", {"code": "away_off"})
    assert "away chat: chat.send not served: bye away_off" in caplog.text
    bridge._log_not_served({"request": {"op": "evil\nline"}}, "err", {"code": "Nope; rm -rf", "detail": "x"})
    assert "away chat: a request not served: err ?" in caplog.text
    for private in ("android-alex", "secret words", "evil", "rm -rf"):
        assert private not in caplog.text
