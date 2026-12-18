"""Friend Houses in the running core (domovoi/friend_houses/service.py), the
Tor container's arguments (tor_runtime.py) and the guard's expectation.

Docker and the database are fakes here: what's pinned is what the core
DECIDES (off means nothing runs, "never" stops the container, the first
friend restarts rather than reloads) and the hardening it asks Docker for.
"""

from __future__ import annotations

import json
import sys
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

import pytest

from domovoi.container_guard.expected import tor_expectation
from domovoi.container_guard.model import RESERVED_CONTAINER_NAMES, RUNNING, STOPPED
from domovoi.friend_houses import service as svc
from domovoi.friend_houses import store
from domovoi.friend_houses import tor_config as tc
from domovoi.friend_houses import tor_runtime as rt
from domovoi.tests.friend_houses_testkit import no_tasks_left_behind  # noqa: F401  (autouse)

linux_only = pytest.mark.skipif(sys.platform == "win32", reason="Friend Houses runs on Linux")


class _Docker:
    def __init__(self, state: str = "absent") -> None:
        self.calls: list[str] = []
        self.restarted: list[tuple[str, ...]] = []   # which Tors each restart was for
        self.reloaded: list[tuple[str, ...]] = []    # ...and each reload
        self.container = state

    async def state(self) -> str:
        self.calls.append("state")
        return self.container

    async def start(self, *, data, run) -> None:
        self.calls.append("start")
        self.container = "running"

    async def stop(self) -> None:
        self.calls.append("stop")
        self.container = "stopped"

    async def restart(self, roles=("serve", "client")) -> None:
        self.calls.append("restart")
        self.restarted.append(tuple(roles))

    async def reload(self, roles=("serve", "client")) -> None:
        self.calls.append("reload")
        self.reloaded.append(tuple(roles))

    async def image_current(self) -> bool:
        return self.container != "absent" and self.image_ok

    image_ok = True


class KnowsEveryone(dict):
    """Remembered pins that count every friend as known (and unpinned): a
    friend missing from the pins is written pinned (R8M-HANDSHAKES-6), which
    these fixtures, with no database, are not about."""

    def __contains__(self, _key) -> bool:
        return True


def _friend(n: int) -> store.FriendRow:
    return store.FriendRow(f"f{n}", bytes([n]) * 32, bytes([n + 1]) * 32, bytes(range(32)),
                           bytes([n + 2]) * 32, bytes([n + 3]) * 32, f"Friend {n}", "active")


@pytest.fixture
def house(tmp_path, monkeypatch):
    from domovoi import egress
    from domovoi.config import settings
    from domovoi.friend_houses import identity as fid

    docker = _Docker()
    friends: list[store.FriendRow] = []
    listener = {"running": False}
    monkeypatch.setattr(svc, "_root", lambda: tmp_path / "friend-houses")
    monkeypatch.setattr(fid, "keys_path", lambda: tmp_path / "friend-houses" / "house-keys.json")
    for name in ("state", "start", "stop", "restart", "reload", "image_current"):
        monkeypatch.setattr(rt, name, getattr(docker, name))

    @asynccontextmanager
    async def fake_scope():
        yield None

    invites: dict[str, float] = {}

    async def fake_inputs():
        peers = [svc._Peer(f.id, f.reach_public, f.reach_private, f.onion_key, f.session_key,
                           f.house_key, False) for f in friends]
        return peers, dict(invites)

    async def fake_onion(_folder, service="hs-main"):
        return bytes(range(32)) if service == "hs-main" else bytes([1]) * 32

    async def fake_epoch():
        return b"\x05" * 8

    async def fake_ensure(_folder, **_kw):
        listener["running"] = True

    async def fake_stop():
        listener["running"] = False

    monkeypatch.setattr("domovoi.db.session.session_scope", fake_scope)
    # This house has no database, so the hybrid pins can't be read: it
    # starts from "a good read found none", not from whatever pins an
    # earlier test left (None there means fail closed, R8-PQ-3).
    monkeypatch.setattr(svc, "_LAST_PINS", {"pins": KnowsEveryone(), "versions": {}})
    monkeypatch.setattr(svc, "_inputs", fake_inputs)
    # Away chat (1.5.0) rides the same reconcile: no phones unless a test
    # adds some (domovoi/tests/test_away_service.py).
    phones: list = []
    away = {"on": True}

    async def fake_away_rows():
        return away["on"], (list(phones) if away["on"] else [])

    # The stored rows are faked; _away_inputs' own filter (unusable Tor keys
    # count as not enrolled) runs as in production.
    monkeypatch.setattr(svc, "_away_rows", fake_away_rows)
    monkeypatch.setattr(svc, "_start_retries", lambda: None)
    # The Tor watch (a crash restarts Tor through a reconcile) is driven by
    # hand here: svc.check_tor().
    monkeypatch.setattr(svc, "_start_tor_watch", lambda: None)
    monkeypatch.setattr(svc, "_TOR_WATCH", {"task": None, "crashes": [], "gave_up": False})
    monkeypatch.setitem(svc._STATE, "tor_died", False)
    # Background work a reconcile starts ("I'm back" to every friend, event
    # handling) is recorded, not run: a task left running would touch the
    # database after the next test's TRUNCATE.
    spawned: list[str] = []

    def no_spawn(coro, name):
        spawned.append(name)
        coro.close()

    monkeypatch.setattr(svc, "spawn", no_spawn)
    monkeypatch.setattr(svc, "_wait_for_onion", fake_onion)
    monkeypatch.setattr(svc, "current_epoch", fake_epoch)

    async def fake_epoch_locked(**kw):
        return b"" * 8

    async def no_apps(s):
        return {}

    from domovoi.friend_houses import plugin_mail

    # The listener files' single writer (M2) reads the apps and the epoch
    # under its own lock: no database here.
    monkeypatch.setattr(svc, "_current_epoch_locked", fake_epoch_locked)
    monkeypatch.setattr(plugin_mail, "listener_apps", no_apps)
    monkeypatch.setattr(svc, "_ensure_listener", fake_ensure)
    monkeypatch.setattr(svc, "_stop_listener", fake_stop)
    monkeypatch.setattr(svc, "RELOAD_MIN_INTERVAL_SEC", 0.0)
    monkeypatch.setattr(svc, "firewall_state", lambda: "in_place")
    monkeypatch.setitem(svc._STATE, "applied", None)
    monkeypatch.setitem(svc._STATE, "applied_digest", None)
    monkeypatch.setitem(svc._STATE, "last_reload", float("-inf"))
    monkeypatch.setitem(svc._STATE, "reload_owed", False)
    monkeypatch.setitem(svc._STATE, "away_early_at", None)
    # "Came online" is read from was_on: a test that ran earlier in this
    # worker (any order under xdist) must not leave the house already on.
    monkeypatch.setitem(svc._STATE, "was_on", False)
    monkeypatch.setitem(svc._STATE, "onion", None)
    monkeypatch.setitem(svc._STATE, "pairing", None)
    monkeypatch.setattr(settings, "friend_houses_enabled", False, raising=False)
    policy = {"value": "always"}
    monkeypatch.setattr(egress, "policy", lambda: policy["value"])

    class House:
        pass

    h = House()
    h.docker, h.friends, h.listener, h.policy, h.root = docker, friends, listener, policy, tmp_path
    h.invites = invites
    h.phones, h.away = phones, away
    h.spawned = spawned
    h.enable = lambda on=True: monkeypatch.setattr(settings, "friend_houses_enabled", on, raising=False)
    return h


@linux_only
async def test_off_by_default_nothing_runs_and_docker_is_never_asked(house) -> None:
    await svc.reconcile()
    assert house.docker.calls == []
    assert not (house.root / "friend-houses").exists()  # no keys, no folder
    assert svc.status()["status"] == "off"
    assert not svc.tor_wanted()


@linux_only
async def test_on_with_no_friends_still_runs_nothing(house) -> None:
    house.enable()
    await svc.reconcile()
    assert house.docker.calls == []
    assert svc.status()["status"] == "stopped"


@linux_only
async def test_the_first_friend_starts_tor_with_the_friend_already_authorized(house) -> None:
    house.enable()
    house.friends.append(_friend(1))
    await svc.reconcile()
    assert house.docker.calls == ["start"]
    tor = house.root / "friend-houses" / "tor" / "data"
    torrc = (tor / "torrc").read_text()
    assert "hs-main" in torrc and "ControlPort" not in torrc
    # The client key is on disk BEFORE the daemon first starts: never an
    # open onion (spike S1 finding 1).
    assert (tor / "hs-main" / "authorized_clients" / "f1.auth").exists()
    assert (tor / "clientauth" / "f1.auth_private").exists()
    assert house.listener["running"]
    assert svc.tor_wanted() and svc.status()["status"] == "on"
    assert (house.root / "friend-houses" / "house-keys.json").exists()
    assert house.spawned == ["friend-houses-im-back"]  # friends hear it's online, once


@linux_only
async def test_never_stops_the_container_and_the_listener(house) -> None:
    house.enable()
    house.friends.append(_friend(1))
    await svc.reconcile()
    house.policy["value"] = "never"
    await svc.reconcile()
    assert house.docker.calls == ["start", "stop"]
    assert not house.listener["running"]
    assert not svc.tor_wanted()
    assert "never" in svc.status()["detail"]


@linux_only
async def test_never_stops_tor_even_when_the_database_is_down(house, monkeypatch) -> None:
    house.enable()
    house.friends.append(_friend(1))
    await svc.reconcile()

    async def db_down():
        raise OSError("database unavailable")

    monkeypatch.setattr(svc, "_inputs", db_down)
    house.policy["value"] = "never"
    await svc.reconcile()
    assert house.docker.calls == ["start", "stop"]
    assert not svc.tor_wanted()


@linux_only
async def test_turning_it_off_stops_everything_but_keeps_the_keys(house) -> None:
    house.enable()
    house.friends.append(_friend(1))
    await svc.reconcile()
    house.enable(False)
    await svc.reconcile()
    assert house.docker.calls[-1] == "stop"
    assert (house.root / "friend-houses" / "house-keys.json").exists()
    assert svc.status()["status"] == "off"


@linux_only
async def test_a_container_left_running_is_stopped_at_boot_under_never(house) -> None:
    house.enable()
    house.friends.append(_friend(1))
    await svc.reconcile()            # sets the house up
    svc._STATE["applied"] = None     # a core restart: nothing applied yet
    house.docker.container = "running"
    house.policy["value"] = "never"
    await svc.reconcile()
    assert house.docker.calls[-1] == "stop"


@linux_only
async def test_friend_changes_reload_and_rewrite_the_key_files(house) -> None:
    house.enable()
    house.friends.extend([_friend(1), _friend(2)])
    await svc.reconcile()
    house.friends.pop(0)              # friend 1 removed
    await svc.reconcile()
    assert house.docker.calls == ["start", "reload"]
    auth = house.root / "friend-houses" / "tor" / "data" / "hs-main" / "authorized_clients"
    assert sorted(p.name for p in auth.iterdir()) == ["f2.auth"]
    listed = json.loads((house.root / "friend-houses" / "listener" / "friends.json").read_text())
    assert list(listed) == [bytes([3]).hex() * 32]  # only friend 2's session key
    assert listed[bytes([3]).hex() * 32] == {"house": bytes([2]).hex() * 32, "pending": False, "apps": [],
                                             "shard": 0}  # every friend's address (R8F-SHARDMOVE-7a)


@linux_only
async def test_a_spaced_serving_reload_does_not_hold_back_the_clients(house, monkeypatch) -> None:
    """The serving Tor's reloads are spaced; the client's are not: a new
    friend's key is read at once, and the serving reload follows."""
    monkeypatch.setattr(svc, "RELOAD_MIN_INTERVAL_SEC", 3600.0)
    later: list[float] = []
    monkeypatch.setattr(svc, "_reload_later", lambda wait: later.append(wait))
    house.enable()
    house.friends.append(_friend(1))
    await svc.reconcile()
    import dataclasses
    import time as _time

    svc._STATE["last_reload"] = _time.monotonic()           # a serving reload just now
    house.friends.append(dataclasses.replace(_friend(2), onion_key=bytes([93]) * 32))
    await svc.reconcile()
    assert house.docker.reloaded and house.docker.reloaded[-1] == ("client",)
    assert later and svc._STATE["reload_owed"] is True


@linux_only
async def test_a_reload_goes_only_to_the_tor_whose_files_changed(house, monkeypatch) -> None:
    """Item 10 / R8M-STRANGER-2: a friend's new address touches only the
    keys this house holds for friends (the client Tor); a friend's access
    touches this house's onions (the serving Tor). Neither disturbs the
    other, and only the serving Tor's reloads are spaced."""
    import dataclasses

    monkeypatch.setattr(svc, "RELOAD_MIN_INTERVAL_SEC", 0.0)
    house.enable()
    house.friends.extend([_friend(1), _friend(2)])
    await svc.reconcile()
    house.friends[0] = dataclasses.replace(house.friends[0], onion_key=bytes([90]) * 32)  # friend 1 moved
    await svc.reconcile()
    assert house.docker.calls == ["start", "reload"] and house.docker.reloaded == [("client",)]
    # A new friend (on an onion of its own: one key file per onion, R8M-STRANGER-1):
    # its key on this house's onion, and ours for its.
    house.friends.append(dataclasses.replace(_friend(3), onion_key=bytes([92]) * 32))
    await svc.reconcile()
    assert house.docker.reloaded[-1] == ("serve", "client")
    house.friends[2] = dataclasses.replace(house.friends[2], reach_public=bytes([91]) * 32)  # access only
    await svc.reconcile()
    assert house.docker.reloaded[-1] == ("serve",)


@linux_only
async def test_the_last_friend_leaving_stops_tor(house) -> None:
    house.enable()
    house.friends.append(_friend(1))
    await svc.reconcile()
    house.friends.clear()
    await svc.reconcile()
    assert house.docker.calls == ["start", "stop"]


# ─── the container itself ─────────────────────────────────────────────────


def test_the_container_is_locked_down() -> None:
    args = rt.run_args(image_id="sha256:abc", data=tc.Path("/d"), run=tc.Path("/r"), uid=990, gid=990)
    joined = " ".join(args)
    for flag in ("--read-only", "--cap-drop ALL", "--security-opt no-new-privileges",
                 "--user 990:990", "--network domovoi-fh",
                 "--memory 256m", "--pids-limit 128"):
        assert flag in joined
    # No restart policy at all: only the core starts Tor, with the settings
    # in force then (Testing r24: on-failure brought it back after a reboot
    # with an old internet answer). A crash is the core's Tor watch's.
    for forbidden in ("--privileged", "--network host", "-p ", "--publish", "docker.sock",
                      "--restart", "unless-stopped", "always", "on-failure"):
        assert forbidden not in joined
    assert args[-1] == "sha256:abc"  # runs the exact image ID the core built


def test_the_image_is_rebuilt_when_the_dockerfile_changes_or_it_gets_old() -> None:
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    fresh = rt.ImageInfo("sha256:x", rt.dockerfile_sha(), now - timedelta(days=3))
    assert fresh.stale(now=now) is None
    assert "changed" in rt.ImageInfo("sha256:x", "other", now).stale(now=now)
    assert "days old" in rt.ImageInfo("sha256:x", rt.dockerfile_sha(),
                                      now - timedelta(days=rt.MAX_AGE_DAYS)).stale(now=now)
    assert rt.ImageInfo("sha256:x", rt.dockerfile_sha(), None).stale(now=now)


def test_dockers_created_time_parses() -> None:
    parsed = rt._parse_created("2026-11-17T14:25:30.123456789Z")
    assert parsed == datetime(2026, 11, 17, 14, 25, 30, 123456, tzinfo=timezone.utc)
    assert rt._parse_created("") is None


@pytest.mark.parametrize("text", [
    "2026-11-17T09:25:30.123456789-05:00",          # local time with an offset
    "2026-11-17T14:25:30.123456789+00:00",
    "2026-11-17T09:25:30-05:00",                    # no fraction
    "2026-11-17 09:25:30.123456789 -0500 EST",      # Go's own form
    "2026-11-17T14:25:30.123456",                   # no zone at all: taken as UTC
])
def test_every_created_form_parses_to_the_same_aware_instant(text) -> None:
    # The offset's digits used to be counted into the fraction, which made
    # an offset time naive, and every reconcile then failed with "can't
    # subtract offset-naive and offset-aware datetimes" (a house,
    # 2026-11-22).
    parsed = rt._parse_created(text)
    assert parsed is not None and parsed.tzinfo is not None
    assert parsed.replace(microsecond=0) == datetime(2026, 11, 17, 14, 25, 30, tzinfo=timezone.utc)


def test_an_offset_created_time_never_breaks_the_age_check() -> None:
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    info = rt.ImageInfo("sha256:x", rt.dockerfile_sha(),
                        rt._parse_created("2026-11-28T10:00:00.5-05:00"))
    assert info.stale(now=now) is None
    old = rt.ImageInfo("sha256:x", rt.dockerfile_sha(),
                       rt._parse_created("2026-01-01T10:00:00.5-05:00"))
    assert "days old" in old.stale(now=now)


def test_an_unreadable_created_time_is_unknown_not_an_error() -> None:
    assert rt._parse_created("yesterday") is None


def test_the_dockerfile_pins_its_base_by_digest() -> None:
    text = rt.DOCKERFILE.read_text(encoding="utf-8")
    from_lines = [line for line in text.splitlines() if line.startswith("FROM ")]
    assert len(from_lines) == 1 and "@sha256:" in from_lines[0]
    assert "ControlPort" not in text


# ─── the container guard ──────────────────────────────────────────────────


def test_the_guard_expects_tor_running_only_when_wanted() -> None:
    assert "domovoi-tor" in RESERVED_CONTAINER_NAMES
    on = tor_expectation(running=True, image_id="sha256:built")
    off = tor_expectation(running=False, image_id="sha256:built")
    assert on.state == RUNNING and on.required
    assert off.state == STOPPED and not off.required
    assert on.pin == "id"  # only the image the core built


def test_a_same_tag_image_the_house_didn_t_build_is_flagged() -> None:
    """Review round 7, container guard G1: Tor and the listener pass only
    with the image ID the core built and recorded; a same-tag image with
    another ID is tampering; with nothing on record yet it is "no data"
    only while the container runs the image its tag names now (the runtime
    adopts and records that one at its next start), else foreign; never
    passed by its tag name."""
    from domovoi.container_guard import detect
    from domovoi.container_guard.expected import listener_expectation
    from domovoi.container_guard.model import DockerView, Observed

    view = DockerView(ok=True, tag_ids={"domovoi-tor:latest": "sha256:planted",
                                        "domovoi-fh-listener:latest": "sha256:planted"})
    for make, tag, name in ((lambda i: tor_expectation(running=True, image_id=i), "domovoi-tor:latest", "domovoi-tor"),
                            (lambda i: listener_expectation(image_id=i), "domovoi-fh-listener:latest",
                             "domovoi-fh-listener")):
        planted = Observed(id="c1", name=name, status="running", running=True, config_image=tag,
                           image_id="sha256:planted")
        assert detect.image_verdict(make("sha256:built"), planted, view) == detect.FOREIGN
        assert detect.image_verdict(make(None), planted, view) == detect.NO_DATA, "the tag's own image, not yet recorded"
        other = Observed(id="c1", name=name, status="running", running=True, config_image=tag,
                         image_id="sha256:elsewhere")
        assert detect.image_verdict(make(None), other, view) == detect.FOREIGN, "not the tag's image: foreign"
        assert detect.image_verdict(make(None), planted, DockerView(ok=True)) == detect.FOREIGN, "tag unread"
        built = Observed(id="c1", name=name, status="running", running=True, config_image=tag,
                         image_id="sha256:built")
        assert detect.image_verdict(make("sha256:built"), built, view) == detect.OK
    # The looks read those tags while nothing is on record (and only then).
    from domovoi.container_guard.expected import ExpectedSet

    exp = ExpectedSet()
    exp.add([tor_expectation(running=True, image_id=None), listener_expectation(image_id="sha256:built")])
    assert exp.image_refs() == ("domovoi-tor:latest",)


@pytest.mark.parametrize("which", ["tor", "listener"])
async def test_only_the_recorded_image_runs_and_a_house_without_a_record_adopts_once(monkeypatch, which) -> None:
    """ensure_image (Tor and the listener): the image under the tag is
    reused when it is the recorded one; with no record at all it is adopted
    once (recorded, logged, never rebuilt: a rebuild pulls, which an offline
    house can't); one that differs from a record is rebuilt, and the
    rebuild is what gets recorded (review round 7, G1)."""
    from datetime import datetime, timezone

    from domovoi.container_guard import engine as guard_engine
    from domovoi.friend_houses import listener_runtime as lrt

    mod, note_name = (rt, "note_tor_image") if which == "tor" else (lrt, "note_listener_image")
    built, noted = [], []
    label = rt.dockerfile_sha() if which == "tor" else lrt.build_sha(lrt.context_tar())
    current = mod.ImageInfo("sha256:current", label, datetime.now(timezone.utc))

    async def image_info():
        return current

    async def build_image(**kw):
        built.append(1)
        return "sha256:rebuilt"

    async def note(image_id):
        noted.append(image_id)

    monkeypatch.setattr(mod, "image_info", image_info)
    monkeypatch.setattr(mod, "build_image", build_image)
    monkeypatch.setattr(guard_engine, note_name, note)
    assert current.stale() is None

    def recorded(value):
        async def read():
            return value
        monkeypatch.setattr(mod, "_recorded", read)

    recorded("sha256:current")
    assert await mod.ensure_image() == "sha256:current" and not built and not noted
    recorded(None)
    assert await mod.ensure_image() == "sha256:current" and not built and noted == ["sha256:current"]
    noted.clear()
    recorded("sha256:other")
    assert await mod.ensure_image() == "sha256:rebuilt" and built and noted == ["sha256:rebuilt"]
    # A record that can't be read is not "no record": nothing is adopted,
    # rebuilt or started (the current container stays as it is).
    built.clear()
    noted.clear()

    async def unreadable():
        raise rt.RecordUnreadable("the database didn't answer")

    monkeypatch.setattr(mod, "_recorded", unreadable)
    with pytest.raises(rt.DockerFailed):
        await mod.ensure_image()
    assert not built and not noted

    async def guard_down():
        raise ConnectionError("no database")

    from domovoi.container_guard import engine as guard_engine2

    monkeypatch.undo()
    monkeypatch.setattr(mod, "image_info", image_info)
    monkeypatch.setattr(mod, "build_image", build_image)
    monkeypatch.setattr(guard_engine2, note_name, note)
    monkeypatch.setattr(guard_engine2, "tor_image_record" if which == "tor" else "listener_image_record", guard_down)
    with pytest.raises(rt.RecordUnreadable):
        await mod._recorded()
    with pytest.raises(rt.DockerFailed):
        await mod.ensure_image()
    assert not built and not noted


@linux_only
async def test_an_open_friend_file_runs_only_the_pairing_onion(house) -> None:
    house.enable()
    house.invites["ab" * 16] = 4_000_000_000.0
    await svc.reconcile()
    assert house.docker.calls == ["start"]
    torrc = (house.root / "friend-houses" / "tor" / "data" / "torrc").read_text()
    assert "hs-pairing" in torrc and "hs-main" not in torrc
    listed = json.loads((house.root / "friend-houses" / "listener" / "invites.json").read_text())
    # v2: made by a classical house; core derives the file's secret (the listener holds no seed)
    # and keeps the tries used at its code (R8M-STRANGER-4, -5)
    secret = svc.fid.load().invite_secret(bytes.fromhex("ab" * 16)).hex()
    assert listed == {"ab" * 16: {"expires": 4_000_000_000.0, "version": 2, "tries": 0, "secret": secret}}
    assert svc.pairing_onion() == bytes([1]) * 32
    assert await svc.hello_for({"shard": 0}) is None  # no onion of its own yet
    assert house.listener["running"]


@linux_only
async def test_the_pairing_address_is_forgotten_when_the_last_file_goes(house) -> None:
    house.enable()
    house.invites["ab" * 16] = 4_000_000_000.0
    await svc.reconcile()
    pairing = house.root / "friend-houses" / "tor" / "data" / "hs-pairing"
    (pairing / "hostname").write_text("x")
    house.invites.clear()
    await svc.reconcile()
    assert house.docker.calls == ["start", "stop"]
    assert not (pairing / "hostname").exists()  # the next file gets a new address


@linux_only
async def test_a_new_address_after_a_block_restarts_tor_and_tells_friends(house) -> None:
    house.enable()
    house.friends.extend([_friend(1), _friend(2)])
    await svc.reconcile()
    main = house.root / "friend-houses" / "tor" / "data" / "hs-main"
    (main / "hostname").write_text("old")
    (main / "hs_ed25519_secret_key").write_text("old key")
    house.spawned.clear()
    await svc.move_to_new_address(0)
    assert house.docker.calls == ["start", "restart"]  # a restart, never a reload
    assert not (main / "hs_ed25519_secret_key").exists()  # Tor makes a new address
    assert house.spawned == ["friend-houses-im-back"]  # friends get the new address


@linux_only
async def test_no_new_address_while_nothing_runs(house) -> None:
    house.enable()
    assert await svc.move_to_new_address(0) is False
    assert house.docker.calls == []


@linux_only
async def test_no_firewall_rules_no_tor(house, monkeypatch) -> None:
    # Audit R6 FH-14: core used to start Tor with only a warning.
    monkeypatch.setattr(svc, "firewall_state", lambda: "missing")
    monkeypatch.setattr(svc, "_retry_reconcile_later", lambda: None)
    monkeypatch.delenv("DOMOVOI_MANAGE_FH_FIREWALL", raising=False)
    house.enable()
    house.friends.append(_friend(1))
    await svc.reconcile()
    assert "start" not in house.docker.calls
    assert svc.status()["status"] == "error" and "firewall" in svc.status()["detail"]
    monkeypatch.setenv("DOMOVOI_MANAGE_FH_FIREWALL", "0")  # the administrator's own firewall
    await svc.reconcile()
    assert "start" in house.docker.calls


# ─── Testing r24: pairing changes never wait on Tor ──────────────────────


def _spaced(monkeypatch) -> None:
    """Reloads 60 s apart, and one just happened."""
    import time as _time

    monkeypatch.setattr(svc, "RELOAD_MIN_INTERVAL_SEC", 60.0)
    svc._STATE["last_reload"] = _time.monotonic()


def _cancel_reload_timer() -> None:
    handle = svc._STATE.pop("reload_handle", None)
    if handle is not None:
        handle.cancel()


@linux_only
async def test_r24_a_reload_inside_the_spacing_is_put_off_not_waited_for(house, monkeypatch) -> None:
    """An accept waited ~60 s: the reconcile slept out the reload spacing
    under its lock. Now it returns at once; the listener's files are
    already written, and the reload follows when the spacing is up."""
    import time as _time

    house.enable()
    house.friends.append(_friend(1))
    await svc.reconcile()
    assert house.docker.calls == ["start"]
    _spaced(monkeypatch)
    house.friends.append(_friend(2))
    house.invites["ab" * 16] = 4_000_000_000.0
    try:
        started = _time.monotonic()
        await svc.reconcile()
        assert _time.monotonic() - started < 5
        assert house.docker.calls == ["start"]  # no reload yet
        friends = json.loads((house.root / "friend-houses" / "listener" / "friends.json").read_text())
        assert len(friends) == 2  # but the listener knows the new friend already
        assert svc.pairing_onion() is None  # the new file's address isn't handed out yet
        assert svc._STATE["reload_owed"]
        assert svc._STATE.get("reload_handle") is not None
        svc._STATE["last_reload"] = float("-inf")  # the spacing is up: the timer's reconcile
        await svc.reconcile()
        assert house.docker.calls == ["start", "reload"]
        assert svc.pairing_onion() == bytes([1]) * 32
        assert not svc._STATE["reload_owed"]
        # An accept tried before the reload goes again right after it.
        assert "friend-houses-deliver" in house.spawned
    finally:
        _cancel_reload_timer()


@linux_only
async def test_r24_a_file_withdrawn_then_a_new_one_still_gets_its_reload(house, monkeypatch) -> None:
    """Both inside the spacing: Tor's config ends where it began, but the
    pairing keys were forgotten, so the owed reload still runs and the new
    file gets a new address."""
    house.enable()
    house.friends.append(_friend(1))
    house.invites["ab" * 16] = 4_000_000_000.0
    await svc.reconcile()
    assert svc.pairing_onion() is not None
    _spaced(monkeypatch)
    try:
        house.invites.clear()
        await svc.reconcile()
        assert svc.pairing_onion() is None  # withdrawn: not handed out again
        house.invites["cd" * 16] = 4_000_000_000.0
        await svc.reconcile()
        assert house.docker.calls == ["start"]
        svc._STATE["last_reload"] = float("-inf")
        await svc.reconcile()
        assert house.docker.calls == ["start", "reload"]
    finally:
        _cancel_reload_timer()


@linux_only
async def test_r24_apply_soon_writes_the_listener_files_and_leaves_tor_to_the_background(house,
                                                                                        monkeypatch) -> None:
    house.enable()
    house.friends.append(_friend(1))
    await svc.reconcile()
    order: list[str] = []

    async def write(**kw):
        order.append("files")

    monkeypatch.setattr(svc, "write_listener_files", write)
    monkeypatch.setattr(svc, "schedule_reconcile", lambda: order.append("reconcile"))
    await svc.apply_soon()
    assert order == ["files", "reconcile"]


@linux_only
async def test_r24_the_first_friend_restart_says_why(house, caplog) -> None:
    import logging

    caplog.set_level(logging.INFO, logger="domovoi.friend_houses.service")
    house.enable()
    house.invites["ab" * 16] = 4_000_000_000.0
    await svc.reconcile()
    house.friends.append(_friend(1))
    await svc.reconcile()
    # The serving Tor restarts (the main onion comes); the client Tor is
    # reloaded for the friend's key it now holds (retest 5).
    assert house.docker.calls == ["start", "restart", "reload"]
    assert house.docker.restarted == [("serve",)] and house.docker.reloaded == [("client",)]
    assert "never goes in by reload" in caplog.text


# ─── Testing r24: Tor has no restart policy; the core restarts a crash ───


def _crashed(house, monkeypatch) -> list:
    asked: list = []
    monkeypatch.setattr(svc, "schedule_reconcile", lambda: asked.append("reconcile"))
    house.docker.container = "stopped"  # it exited by itself
    return asked


@linux_only
async def test_r24_a_crashed_tor_is_started_again_with_the_current_settings(house, monkeypatch, caplog) -> None:
    import logging

    caplog.set_level(logging.WARNING, logger="domovoi.friend_houses.service")
    house.enable()
    house.friends.append(_friend(1))
    await svc.reconcile()
    assert await svc.check_tor() is True and house.docker.calls == ["start", "state"]  # running: nothing
    asked = _crashed(house, monkeypatch)
    assert await svc.check_tor() is True
    assert asked == ["reconcile"]
    assert "stopped by itself; starting it again with the current settings" in caplog.text
    await svc.reconcile()  # what the watch asked for
    assert house.docker.calls[-1] == "start" and house.docker.container == "running"
    assert svc.status()["status"] == "on"
    assert "friend-houses-im-back" in house.spawned  # friends hear it's back


@linux_only
@pytest.mark.parametrize("now", ["never", "off"])
async def test_r24_a_crashed_tor_stays_stopped_under_never_or_off(house, monkeypatch, now) -> None:
    house.enable()
    house.friends.append(_friend(1))
    await svc.reconcile()
    _crashed(house, monkeypatch)
    assert await svc.check_tor() is True
    if now == "never":
        house.policy["value"] = "never"
    else:
        house.enable(False)
    await svc.reconcile()
    assert "start" not in house.docker.calls[1:]  # never started again
    assert not svc.tor_wanted()


@linux_only
async def test_r24_a_crash_loop_stops_the_restarts_and_says_so(house, monkeypatch, caplog) -> None:
    import logging

    caplog.set_level(logging.WARNING, logger="domovoi.friend_houses.service")
    house.enable()
    house.friends.append(_friend(1))
    await svc.reconcile()
    for n in range(1, svc.TOR_CRASHES_MAX + 1):
        asked = _crashed(house, monkeypatch)
        alive = await svc.check_tor()
        if n < svc.TOR_CRASHES_MAX:
            assert alive and asked == ["reconcile"]
            await svc.reconcile()
        else:
            assert alive is False and asked == []  # the watch ends; no more starts
    starts = house.docker.calls.count("start")
    assert starts == svc.TOR_CRASHES_MAX  # the first start and four restarts
    st = svc.status()
    assert st["status"] == "error" and "stopped by itself 5 times in 10 minutes" in st["detail"]
    assert "not starting it again" in caplog.text
    await svc.reconcile()  # any later reconcile (an accept, say) doesn't start it either
    assert house.docker.calls.count("start") == starts and svc.status()["status"] == "error"
    # Turning Friend Houses off and on tries again.
    house.enable(False)
    await svc.reconcile()
    house.enable()
    await svc.reconcile()
    assert house.docker.calls.count("start") == starts + 1 and svc.status()["status"] == "on"


def _bye_peer(n: int) -> svc._Peer:
    """A removed house whose goodbye is still pending: outbound only."""
    return svc._Peer(f"bye{n:024x}", b"", bytes([n]) * 32, bytes(range(32)), bytes([n + 2]) * 32,
                     bytes([n + 3]) * 32, False, outbound_only=True)


def _with_pending(monkeypatch, house, *pending) -> None:
    async def inputs():
        peers = [svc._Peer(f.id, f.reach_public, f.reach_private, f.onion_key, f.session_key,
                           f.house_key, False) for f in house.friends]
        return peers + list(pending), {}

    monkeypatch.setattr(svc, "_inputs", inputs)


@linux_only
async def test_r8_last_friend_removed_with_a_goodbye_pending_leaves_no_main_onion(house, monkeypatch) -> None:
    house.enable()
    house.friends.append(_friend(1))
    await svc.reconcile()
    tor = house.root / "friend-houses" / "tor" / "data"
    assert "HiddenServiceDir" in (tor / "torrc").read_text()
    house.friends.clear()
    _with_pending(monkeypatch, house, _bye_peer(1))
    await svc.reconcile()
    torrc = (tor / "torrc").read_text()
    assert "HiddenService" not in torrc
    assert not (tor / "hs-main" / "authorized_clients" / "f1.auth").exists()
    # Tor still runs, outbound, for the notice.
    assert svc.tor_wanted() and svc.status()["status"] == "on"
    # The onion goes (a restart of the serving Tor); the client Tor's keys
    # changed too (the friend's key is now the notice's), so it reloads.
    assert house.docker.calls[-2:] == ["restart", "reload"] and house.docker.reloaded[-1] == ("client",)
    assert (tor / "clientauth" / ("bye" + f"{1:024x}" + ".auth_private")).exists()
    assert svc._STATE["onion"] is None


@linux_only
async def test_r8_one_friend_plus_a_pending_goodbye_keeps_the_main_onion(house, monkeypatch) -> None:
    house.enable()
    house.friends.append(_friend(1))
    _with_pending(monkeypatch, house, _bye_peer(2))
    await svc.reconcile()
    tor = house.root / "friend-houses" / "tor" / "data"
    assert "hs-main" in (tor / "torrc").read_text()
    assert (tor / "hs-main" / "authorized_clients" / "f1.auth").exists()
    assert not any("bye" in p.name for p in (tor / "hs-main" / "authorized_clients").iterdir())


@linux_only
async def test_r8_only_a_pending_goodbye_runs_tor_without_any_onion(house, monkeypatch) -> None:
    house.enable()
    _with_pending(monkeypatch, house, _bye_peer(3))
    await svc.reconcile()
    tor = house.root / "friend-houses" / "tor" / "data"
    assert "HiddenService" not in (tor / "torrc").read_text()
    assert svc.tor_wanted()
    w = tc.wanted(enabled=True, internet_policy="always", friends=0, open_invites=0, outbound_only=1)
    assert w.run and not w.main_onion and w.outbound
    # Off or "never": nothing runs, whatever is pending.
    assert not tc.wanted(enabled=False, internet_policy="always", friends=0, open_invites=0,
                         outbound_only=1).run
    assert not tc.wanted(enabled=True, internet_policy="never", friends=0, open_invites=0,
                         outbound_only=1).run
    assert svc._why_stopped("always", 0).startswith("No friends")


# ─── A friend added again: restart the client, not a SIGHUP (READD-RESTART) ──


@pytest.fixture
def readd(house, monkeypatch):
    """The house above, plus what back_lookup's checks read: Docker's age
    of the client Tor, the friend rows (every friend active), a clean slate
    of restarts."""
    import contextlib
    import time as _time
    from types import SimpleNamespace

    from domovoi.friend_houses import back_lookup as bl
    from domovoi.friend_houses import messages

    bl._reset_for_tests()
    monkeypatch.setattr(svc, "_TOR_RESTARTED", {"at": -1e9})

    async def client_age():
        return 3600.0

    @contextlib.asynccontextmanager
    async def db():
        yield None

    async def friend_by_house(_s, key):
        return SimpleNamespace(state="active")

    monkeypatch.setattr(rt, "client_age", client_age)
    monkeypatch.setattr(messages, "_db", db)
    monkeypatch.setattr(store, "friend_by_house", friend_by_house)
    house.bl, house.now = bl, _time.monotonic
    yield house
    bl._reset_for_tests()


async def _house_with_one_friend(house) -> None:
    house.enable()
    house.friends.append(_friend(1))
    await svc.reconcile()


def _new_friend(n: int = 3):
    import dataclasses

    return dataclasses.replace(_friend(n), onion_key=bytes([90 + n]) * 32)   # an onion of its own


@linux_only
async def test_readd_a_friend_dialled_before_restarts_the_client_not_a_sighup(readd) -> None:
    await _house_with_one_friend(readd)
    f = _new_friend()
    readd.bl.note_dial(f.house_key, readd.now() - 60)   # the removal notice reached it a minute ago
    readd.bl.note_readd(f.house_key)                    # ... and it is added again
    readd.friends.append(f)
    await svc.reconcile()
    assert readd.docker.restarted[-1] == ("client",)    # a restart reads the key AND looks it up afresh
    assert readd.docker.reloaded[-1] == ("serve",)      # the serving Tor's own reload as before
    assert readd.bl._READD == {}                        # the hand-off is used up


@linux_only
async def test_a_first_friending_is_a_sighup_even_with_its_own_dial_begun(readd) -> None:
    """Condition 8: the accept's own dial can begin before the reconcile."""
    await _house_with_one_friend(readd)
    f = _new_friend()
    readd.bl.note_readd(f.house_key)
    readd.bl.note_dial(f.house_key, readd.now())        # deliver_accept's dial, after the add
    readd.friends.append(f)
    await svc.reconcile()
    assert readd.docker.restarted == [] and readd.docker.reloaded[-1] == ("serve", "client")


@linux_only
async def test_an_unrelated_reconcile_cannot_use_a_spent_hand_off(readd) -> None:
    await _house_with_one_friend(readd)
    f = _new_friend()
    readd.bl.note_dial(f.house_key, readd.now() - 60)
    readd.bl.note_readd(f.house_key)
    await svc.reconcile()                               # a reconcile with nothing for the client to read
    readd.friends.append(f)                             # the change comes later, with no hand-off
    await svc.reconcile()
    assert readd.docker.restarted == [] and readd.docker.reloaded[-1] == ("serve", "client")


@linux_only
async def test_a_capped_readd_falls_back_to_the_sighup(readd) -> None:
    await _house_with_one_friend(readd)
    f = _new_friend()
    readd.bl._FRIEND_RESTARTS[f.house_key] = [readd.now() - 100] * readd.bl.FRIEND_DAILY_MAX
    readd.bl.note_dial(f.house_key, readd.now() - 60)
    readd.bl.note_readd(f.house_key)
    readd.friends.append(f)
    await svc.reconcile()
    assert readd.docker.restarted == [] and readd.docker.reloaded[-1] == ("serve", "client")


@linux_only
async def test_a_readd_with_a_spaced_serving_reload_still_restarts_the_client(readd, monkeypatch) -> None:
    """The put-off branch reads the client's keys at once: a re-add there
    restarts too, and the serving reload still waits its turn."""
    import time as _time

    monkeypatch.setattr(svc, "RELOAD_MIN_INTERVAL_SEC", 3600.0)
    monkeypatch.setattr(svc, "_reload_later", lambda wait: None)
    await _house_with_one_friend(readd)
    svc._STATE["last_reload"] = _time.monotonic()
    f = _new_friend(2)
    readd.bl.note_dial(f.house_key, readd.now() - 60)
    readd.bl.note_readd(f.house_key)
    readd.friends.append(f)
    await svc.reconcile()
    assert readd.docker.restarted[-1] == ("client",) and svc._STATE["last_action"] == "reload put off"


@linux_only
async def test_an_error_deciding_a_readd_still_reloads_and_the_reconcile_finishes(readd, monkeypatch) -> None:
    """Security, push B: an error while deciding (the friend read) is a
    "no": the same single SIGHUP as before, and the reconcile completes."""
    async def broken(_s, key):
        raise OSError("db down")

    monkeypatch.setattr(store, "friend_by_house", broken)
    await _house_with_one_friend(readd)
    f = _new_friend()
    readd.bl.note_dial(f.house_key, readd.now() - 60)
    readd.bl.note_readd(f.house_key)
    readd.friends.append(f)
    await svc.reconcile()
    assert readd.docker.restarted == [] and readd.docker.reloaded[-1] == ("serve", "client")
    assert svc._STATE["status"] != "error" and svc._STATE["last_action"] == "reload"


def test_never_reloaded_is_never_and_not_the_clocks_zero() -> None:
    """CI on 00e3b3162: time.monotonic() counts from the host's boot, so a
    first value of 0.0 meant "a reload just now" on a host up under a
    minute (its first serving reload put off) and "an hour ago" elsewhere.
    The start state says "never"; so does plugin mail's hourly reset."""
    import inspect

    from domovoi.friend_houses import plugin_mail as pm

    assert '"last_reload": float("-inf"),' in inspect.getsource(svc)
    assert '_HOUR = {"at": float("-inf")}' in inspect.getsource(pm)
    boot = 5.0                                             # a host booted 5 s ago
    assert svc.RELOAD_MIN_INTERVAL_SEC - (boot - float("-inf")) < 0   # its first reload is not put off
    assert boot - float("-inf") >= 3600                    # and the hourly reset runs at the first sweep
