"""Docker names fail closed (domovoi/docker_names.py, the 1.6.0 review):
Friend Houses' stops wait for the names, an unreadable mount source never
declines a house's own Tor, a changed identity leaves no second Tor, a copy
of a house takes an identity of its own, an unknown identity names and
removes nothing, and the uninstall and the wake-word cache touch only this
house's things.

Docker is always faked; the database tests use the lane's test database."""

from __future__ import annotations

import asyncio
import importlib.util
import logging
import os
import subprocess
from pathlib import Path

import pytest
from sqlalchemy import text

from domovoi import docker_names as dn
from domovoi.container_guard.detect import detect
from domovoi.container_guard.docker_cli import Claimer
from domovoi.container_guard.expected import ExpectedSet
from domovoi.container_guard.model import (
    RESERVED_CONTAINER_PREFIXES,
    RUNNING,
    TAMPER,
    DockerView,
    Expected,
    Listed,
    Observed,
)
from domovoi.tests.conftest import requires_db
from domovoi.tests.test_apply_update_script import requires_bash

HOUSE_A = "1a2b3c4d-0000-4000-8000-000000000001"
SFX_A, SFX_OLD = "1a2b3c4d", "0badc0de"
FH_ADOPTED = {(dn.CORE, dn.FH_GROUP): (True, dn.FH_BASES)}
NOW = 1_800_000_000.0
REPO = Path(__file__).resolve().parents[2]
DESKTOP_SRC = "/run/desktop/mnt/host/wsl/docker-desktop-bind-mounts/Ubuntu/5f1e0c2b9a"


@pytest.fixture(autouse=True)
def _clean_identity():
    dn.reset_for_tests()
    yield
    dn.reset_for_tests()


def _inspect(table):
    async def look(name):
        value = table.get(name)
        if isinstance(value, Exception):
            raise value
        return value
    return look


def _lister(table):
    async def names(filters):
        out = []
        for f in filters:
            out += table.get(f, [])
        return out
    return names


# ─── R1: Friend Houses' stops wait for the names ──────────────────────────

class _TorDocker:
    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []

    async def __call__(self, *args, timeout=60.0, stdin=None):
        self.calls.append(args)
        return 0, "true\n", ""


async def _unknown(**kw):
    return "unknown"


@pytest.mark.parametrize("op", ["state", "stop", "restart", "reload", "remove"])
async def test_a_tor_operation_fails_while_its_name_is_unknown(monkeypatch, op) -> None:
    from domovoi.friend_houses import tor_runtime as rt

    dn.set_for_tests(HOUSE_A, required=True)          # identity known, FH undecided
    docker = _TorDocker()
    monkeypatch.setattr(rt, "_docker", docker)
    monkeypatch.setattr(dn, "adopt_core_legacy", _unknown)
    with pytest.raises(rt.DockerFailed):
        await getattr(rt, op)()
    assert docker.calls == []                          # never "absent", never "stopped"


async def test_going_dark_with_the_name_unknown_is_an_error_that_retries(monkeypatch) -> None:
    from domovoi.friend_houses import direct_service
    from domovoi.friend_houses import service as svc
    from domovoi.friend_houses import tor_runtime as rt

    dn.set_for_tests(HOUSE_A, required=True)
    docker = _TorDocker()
    monkeypatch.setattr(rt, "_docker", docker)
    monkeypatch.setattr(dn, "adopt_core_legacy", _unknown)
    retried: list[bool] = []

    async def go_dark():
        await rt.stop()
        svc._STATE.update(status="stopped")

    monkeypatch.setattr(svc, "_reconcile", go_dark)
    monkeypatch.setattr(svc, "_retry_reconcile_later", lambda: retried.append(True))
    monkeypatch.setattr(direct_service, "schedule_reconcile", lambda: None)
    monkeypatch.setitem(svc._STATE, "status", "on")
    await svc.reconcile()
    assert svc._STATE["status"] == "error" and retried == [True]
    assert docker.calls == []


# The owner's answer (2026-12-06), privacy first: while a copy question is
# open, Friend Houses goes dark and its Tor is stopped, even though the
# container under that name may be the other copy's. Nothing else runs.

@pytest.mark.parametrize("op", ["state", "restart", "reload", "remove"])
async def test_only_a_stop_goes_on_while_a_copy_question_is_open(monkeypatch, op) -> None:
    from domovoi.friend_houses import tor_runtime as rt

    dn.set_for_tests(HOUSE_A, FH_ADOPTED, required=True)
    dn._STATE.home_problem = "Domovoi can't tell whether this house is a copy"
    assert dn.unresolved()
    docker = _TorDocker()
    monkeypatch.setattr(rt, "_docker", docker)
    with pytest.raises(rt.DockerFailed, match="copy"):
        await getattr(rt, op)()
    assert docker.calls == []
    await rt.stop()
    assert docker.calls == [("stop", "-t", "10", "domovoi-tor"), ("stop", "-t", "10", "domovoi-fh-torclient")]


async def test_a_stop_under_the_suffixed_name_while_friend_houses_copy_doubt_is_open(monkeypatch) -> None:
    from domovoi.friend_houses import tor_runtime as rt

    dn.set_for_tests(HOUSE_A, required=True)            # FH undecided: never adopted
    dn._STATE.copy_problem = "Domovoi's container uses another house's files"
    dn._STATE.copy_doubt = True
    docker = _TorDocker()
    monkeypatch.setattr(rt, "_docker", docker)
    monkeypatch.setattr(dn, "adopt_core_legacy", _unknown)  # never asked
    await rt.stop()
    assert docker.calls == [("stop", "-t", "10", f"domovoi-tor-{SFX_A}"),
                            ("stop", "-t", "10", f"domovoi-fh-torclient-{SFX_A}")]


def test_health_says_friend_houses_is_stopped_while_the_copy_question_is_open() -> None:
    dn.set_for_tests(HOUSE_A, required=True)
    dn._STATE.home_problem = "Domovoi can't tell whether this house is a copy of another."
    (line,) = [t for _, t in dn.problems() if "copy" in t]
    assert line.endswith(dn.FH_WAITS)
    assert "stays stopped" in line and "other copy's" in line
    assert "may still be running" not in line


class _Folder:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.applied: list = []

    def set_applied(self, value) -> None:
        self.applied.append(value)


async def _going_dark_for_a_copy(monkeypatch, tmp_path, *, enabled: bool):
    import sys as _sys

    from domovoi.config import settings
    from domovoi.friend_houses import direct_service
    from domovoi.friend_houses import service as svc
    from domovoi.friend_houses import tor_runtime as rt

    dn.set_for_tests(HOUSE_A, FH_ADOPTED, required=True)
    dn._STATE.home_problem = "Domovoi can't tell whether this house is a copy of another."
    docker = _TorDocker()
    retried: list[bool] = []
    folder = _Folder(tmp_path)
    stopped_listener: list[bool] = []

    async def stop_listener():
        stopped_listener.append(True)

    async def never(*a, **k):
        raise AssertionError("nothing but the stop runs while a copy question is open")

    monkeypatch.setattr(_sys, "platform", "linux")
    monkeypatch.setattr(settings, "friend_houses_enabled", enabled, raising=False)
    monkeypatch.setattr(rt, "_docker", docker)
    monkeypatch.setattr(rt, "start", never)
    monkeypatch.setattr(svc, "_inputs", never)
    monkeypatch.setattr(svc, "_away_inputs", never)
    monkeypatch.setattr(svc, "_folder", lambda: folder)
    monkeypatch.setattr(svc, "_stop_listener", stop_listener)
    monkeypatch.setattr(svc, "_retry_reconcile_later", lambda: retried.append(True))
    monkeypatch.setattr(direct_service, "schedule_reconcile", lambda: None)
    monkeypatch.setattr(svc, "_STATE", dict(svc._STATE, status="on", onion="abc.onion"))
    monkeypatch.setattr(svc, "_AWAY", dict(svc._AWAY))
    await svc.reconcile()
    return svc, docker, retried, folder, stopped_listener


async def test_friend_houses_goes_dark_while_a_copy_question_is_open(monkeypatch, tmp_path) -> None:
    svc, docker, retried, folder, stopped_listener = await _going_dark_for_a_copy(
        monkeypatch, tmp_path, enabled=True)
    assert docker.calls == [("stop", "-t", "10", "domovoi-tor"), ("stop", "-t", "10", "domovoi-fh-torclient")]
    assert stopped_listener == [True] and folder.applied == [None]
    assert svc._STATE["status"] == "stopped" and svc._STATE["onion"] is None
    assert svc._STATE["detail"] == svc.COPY_QUESTION_STOPPED
    assert "copy of another Domovoi" in svc._STATE["detail"]
    assert svc._STATE["applied"] is None             # the next reconcile starts it again
    assert retried == [True]                         # looked at again until it is settled


async def test_a_left_running_tor_is_stopped_even_with_friend_houses_off(monkeypatch, tmp_path) -> None:
    svc, docker, retried, _, _ = await _going_dark_for_a_copy(monkeypatch, tmp_path, enabled=False)
    assert docker.calls == [("stop", "-t", "10", "domovoi-tor"), ("stop", "-t", "10", "domovoi-fh-torclient")]
    assert svc._STATE["status"] == "off" and svc._STATE["detail"] is None


async def test_an_untouched_house_never_asks_docker_while_a_copy_question_is_open(
        monkeypatch, tmp_path) -> None:
    svc, docker, _, folder, _ = await _going_dark_for_a_copy(
        monkeypatch, tmp_path / "never-made", enabled=True)
    assert docker.calls == [] and folder.applied == []
    assert svc._STATE["status"] == "stopped"


async def test_an_adopted_tor_is_stopped_under_its_bare_name(monkeypatch) -> None:
    from domovoi.friend_houses import tor_runtime as rt

    dn.set_for_tests(HOUSE_A, FH_ADOPTED, required=True)
    docker = _TorDocker()
    monkeypatch.setattr(rt, "_docker", docker)
    await rt.stop()
    assert docker.calls == [("stop", "-t", "10", "domovoi-tor"), ("stop", "-t", "10", "domovoi-fh-torclient")]


# ─── R2: a mount source that can't be read never declines ─────────────────

def test_the_desktop_wsl_bind_mount_form_is_opaque() -> None:
    assert dn.opaque(DESKTOP_SRC)
    assert not dn.under(DESKTOP_SRC, "/home/alex/.domovoi/friend-houses")
    assert not dn.opaque("/home/alex/.domovoi/friend-houses/tor/data")
    assert not dn.opaque("/run/desktop/mnt/host/c/Users/alex/.domovoi/friend-houses")


async def test_a_legacy_tor_with_an_unreadable_mount_is_neither_adopted_nor_declined(
        monkeypatch, tmp_path, caplog) -> None:
    dn.set_for_tests(HOUSE_A, required=True)
    decided: list = []

    async def decide(*a, **k):
        decided.append(a)
        return False

    monkeypatch.setattr(dn, "decide", decide)
    with caplog.at_level(logging.ERROR, logger="domovoi.docker_names"):
        out = await dn.adopt_core_legacy(
            inspect=_inspect({"domovoi-tor": [(DESKTOP_SRC, "/var/lib/fh")],
                              "domovoi-fh-listener": [("/home/sam/.domovoi/friend-houses/listener",
                                                       "/var/lib/fh-listener")]}),
            root=tmp_path / "friend-houses")
    assert out == "uncertain" and decided == []        # nothing recorded
    assert "docker rm -f domovoi-tor" in (dn.problem() or "")
    assert any("Friend Houses stays off" in r.getMessage() for r in caplog.records)
    # And Friend Houses stays stopped: it won't make a second Tor.
    monkeypatch.setattr(dn, "adopt_core_legacy", lambda **k: _ret("uncertain"))
    with pytest.raises(dn.DockerUnavailable):
        await dn.fh_ready()


async def _ret(value):
    return value


async def test_decline_only_when_every_mount_is_clearly_another_folder(monkeypatch, tmp_path) -> None:
    dn.set_for_tests(HOUSE_A, required=True)
    seen: list[bool] = []

    async def decide(owner, group, bases, adopted, session_factory=None):
        seen.append(adopted)
        return adopted

    monkeypatch.setattr(dn, "decide", decide)
    out = await dn.adopt_core_legacy(
        inspect=_inspect({"domovoi-tor": [("/home/sam/.domovoi/friend-houses/tor/data", "/var/lib/fh")]}),
        root=tmp_path / "friend-houses")
    assert out == "declined" and seen == [False]


# ─── R4: a changed identity leaves no second Tor ─────────────────────────

async def test_an_old_suffix_tor_on_this_houses_keys_is_removed(tmp_path) -> None:
    dn.set_for_tests(HOUSE_A, required=True)
    root = tmp_path / "friend-houses"
    removed: list[str] = []

    async def rm(name):
        removed.append(name)

    out = await dn.remove_fh_orphans(
        list_names=_lister({"name=^/?domovoi-tor-": [f"domovoi-tor-{SFX_OLD}", f"domovoi-tor-{SFX_A}",
                                                     "domovoi-tor-9f8e7d6c", "domovoi-tor-extra"]}),
        inspect=_inspect({
            f"domovoi-tor-{SFX_OLD}": [(str(root / "tor" / "data"), "/var/lib/fh")],
            f"domovoi-tor-{SFX_A}": [(str(root / "tor" / "data"), "/var/lib/fh")],
            "domovoi-tor-9f8e7d6c": [("/home/sam/.domovoi/friend-houses/tor/data", "/var/lib/fh")],
        }),
        remove=rm, root=root)
    # Ours from before (same keys): gone. Ours now, another house's, and a
    # name that isn't a suffix: untouched.
    assert out == removed == [f"domovoi-tor-{SFX_OLD}"]


@requires_db
async def test_a_lost_identity_row_comes_back_from_the_data_folder(db_session, tmp_path) -> None:
    file = tmp_path / "docker-names.txt"
    first = await dn.load(file=file)
    assert f"instance_id {dn.instance_id()}" in file.read_text(encoding="utf-8")
    async with dn._session() as s:                       # a pre-1.6.0 dump restored
        await s.execute(text("DELETE FROM house_identity"))
    dn.reset_for_tests()
    assert await dn.load(file=file) == first


@requires_db
async def test_an_identity_that_differs_from_the_data_folder_is_said(db_session, tmp_path, caplog) -> None:
    file = tmp_path / "docker-names.txt"
    file.write_text(f"instance_id {HOUSE_A}\n", encoding="utf-8")
    async with dn._session() as s:
        await s.execute(text("INSERT INTO house_identity (id, instance_id) VALUES (1, :i)"),
                        {"i": "9f8e7d6c-0000-4000-8000-000000000002"})
    with caplog.at_level(logging.ERROR, logger="domovoi.docker_names"):
        assert await dn.load(file=file) == "9f8e7d6c"
    assert any("not the one its data folder remembers" in r.getMessage() for r in caplog.records)


# ─── R5: the suffixed Friend Houses names are reserved ───────────────────

@pytest.mark.parametrize("name", [f"domovoi-tor-{SFX_A}", f"domovoi-fh-listener-{SFX_A}",
                                  f"domovoi-fh-direct-{SFX_A}"])
def test_a_plugin_cannot_take_a_suffixed_friend_houses_name(name) -> None:
    from domovoi.container_guard.expected import _plugin_name_ok

    assert name.startswith(RESERVED_CONTAINER_PREFIXES)
    assert not _plugin_name_ok(name)


# ─── R6 ───────────────────────────────────────────────────────────────────

def test_an_older_houses_unlabelled_room_player_is_not_claimed() -> None:
    dn.set_for_tests(HOUSE_A)
    exp = ExpectedSet(house=SFX_A, mpd_prefix="domovoi-mpd-", mpd_tag_ref="domovoi-mpd:latest",
                      mpd_image_id="sha256:" + "4" * 64)
    exp.add([Expected(name="domovoi-mpd-kitchen", owner="core", role="mpd", label="kitchen",
                      state=RUNNING, required=True, image_ref="domovoi-mpd:latest",
                      image_id="sha256:" + "4" * 64, room_id="kitchen")])
    v = DockerView(ok=True)
    for i, name in enumerate(("domovoi-mpd-kitchen", "domovoi-mpd-garage")):
        cid = str(i + 1) * 64
        v.listed[name] = Listed(id=cid, name=name)
        v.containers[name] = Observed(id=cid, name=name, status="running", running=True,
                                      config_image="other/image:1", image_id="sha256:" + "5" * 64)
    claim = Claimer(exp.claimed_names(), compose_project=None, prefixes=exp.prefixes(), house=SFX_A)
    assert claim(v.listed["domovoi-mpd-kitchen"])          # its own room, by its row's name
    assert not claim(v.listed["domovoi-mpd-garage"])       # an older house's, by prefix only
    det = detect(exp, v, now_wall=NOW, boot_wall=NOW - 3600)
    assert "domovoi-mpd-garage" in det.unrecognized
    assert not [f for f in det.findings if f.container == "domovoi-mpd-garage"]
    # Its own room on another image is still judged.
    assert [f.container for f in det.findings if f.cls == TAMPER] == ["domovoi-mpd-kitchen"]


def test_the_memory_page_names_the_room_not_the_suffix() -> None:
    from domovoi.host_memory import container_label

    dn.set_for_tests(HOUSE_A)
    assert container_label(f"domovoi-mpd-kitchen-{SFX_A}", mpd_prefix="domovoi-mpd-",
                           guard_labels={}) == "music player for kitchen"


def _wrapper(monkeypatch, house: str):
    monkeypatch.setenv("WAKE_TRAINER_HOUSE", house)
    path = REPO / "scripts" / "wake_word" / "train_wake_word.py"
    spec = importlib.util.spec_from_file_location("_wake_wrapper_safety", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_trainer_stop_takes_this_houses_pre_upgrade_run_too(monkeypatch) -> None:
    mod = _wrapper(monkeypatch, SFX_A)

    class R:
        returncode = 0
        stdout = (f"aaa111\tdomovoi-wake-train-{SFX_A}\t{SFX_A}\n"
                  "bbb222\tdomovoi-wake-train\t\n"                     # this house's, from before
                  "ccc333\tdomovoi-wake-train-9f8e7d6c\t9f8e7d6c\n"     # another house's
                  "ddd444\tsomething-else\t\n")                         # unlabelled, not our name

    monkeypatch.setattr(mod, "_docker", lambda argv, timeout: R())
    assert mod._own_containers(mod.LABEL) == ["aaa111", "bbb222"]


# ─── Q2: the shared wake-word cache ──────────────────────────────────────

def _sh(script: str) -> subprocess.CompletedProcess:
    return subprocess.run(["sh", "-c", script], capture_output=True, text=True, timeout=60)


@pytest.mark.skipif(not __import__("shutil").which("sh"), reason="needs a POSIX sh")
def test_the_cache_clean_up_never_touches_a_folder_a_running_run_uses(monkeypatch, tmp_path) -> None:
    mod = _wrapper(monkeypatch, SFX_A)
    runs = tmp_path / "runs"
    live = "abcdef123456" + "0" * 52
    for slug in ("busy", "idle"):
        (runs / slug / slug / "positive_train").mkdir(parents=True)
        (runs / slug / slug / "positive_train" / "real_0001.wav").write_bytes(b"x")
    (runs / "busy" / ".in-use").write_text("abcdef123456", encoding="utf-8")
    root = runs.as_posix()
    assert _sh(mod.real_copies_script([live], root)).returncode == 0
    assert (runs / "busy" / "busy" / "positive_train" / "real_0001.wav").exists()
    assert not (runs / "idle" / "idle" / "positive_train" / "real_0001.wav").exists()
    assert _sh(mod.forget_script(["busy", "idle"], [live], root)).returncode == 0
    assert (runs / "busy").exists() and not (runs / "idle").exists()
    # The run ended (its container is gone): its folder is fair game.
    assert _sh(mod.forget_script(["busy"], [], root)).returncode == 0
    assert not (runs / "busy").exists()


def test_the_entrypoint_leaves_another_runs_clip_copies(monkeypatch, tmp_path) -> None:
    spec = importlib.util.spec_from_file_location(
        "_wake_entry_safety", REPO / "scripts" / "wake_word" / "docker" / "entrypoint.py")
    ep = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ep)
    runs = tmp_path / "runs"
    for slug in ("busy", "idle"):
        (runs / slug / slug / "positive_train").mkdir(parents=True)
        (runs / slug / slug / "positive_train" / "real_0001.wav").write_bytes(b"x")
    (runs / "busy" / ep.IN_USE).write_text("abcdef123456", encoding="utf-8")
    assert ep.scrub_real_copies(runs, ["abcdef123456" + "0" * 52]) == 1
    assert (runs / "busy" / "busy" / "positive_train" / "real_0001.wav").exists()


# ─── Q4: a copy of a house takes its own identity ────────────────────────

@requires_db
async def test_a_restored_copy_next_to_its_original_takes_a_new_identity(db_session, tmp_path) -> None:
    file = tmp_path / "docker-names.txt"
    sfx = await dn.load(file=file)
    await dn.decide(dn.CORE, dn.FH_GROUP, dn.FH_BASES, True)
    async with dn._session() as s:
        await s.execute(text("DELETE FROM mpd_rooms WHERE room_id = 'kitchen'"))
        await s.execute(text("INSERT INTO mpd_rooms (room_id, control_port, http_port, container_name) "
                             "VALUES ('kitchen', 6650, 8050, :n)"), {"n": f"domovoi-mpd-kitchen-{sfx}"})
    from domovoi import mpd_provisioner as mp

    mp._room_containers["kitchen"] = f"domovoi-mpd-kitchen-{sfx}"   # this process's memory
    mp._conf_pending["kitchen"] = (6650, 8050, f"domovoi-mpd-kitchen-{sfx}")

    async def never():
        await asyncio.sleep(3600)

    retry = asyncio.get_running_loop().create_task(never())
    mp._warm_retry_task = retry
    try:
        took = await dn.check_copy(
            inspect=_inspect({f"domovoi-tor-{sfx}": [("/home/sam/.domovoi/friend-houses/tor/data",
                                                      "/var/lib/fh")]}),
            root=tmp_path / "friend-houses", file=file)
        assert took and dn.suffix() != sfx
        # Nothing this process remembers can start the original's player.
        await asyncio.sleep(0)
        assert mp._room_containers == {} and mp._conf_pending == {}
        assert retry.cancelled() and mp._warm_retry_task is None
        assert dn.decision(dn.CORE, dn.FH_GROUP) is None    # the original's decisions dropped
        async with dn._session() as s:
            name = (await s.execute(text(
                "SELECT container_name FROM mpd_rooms WHERE room_id = 'kitchen'"))).scalar()
            n = (await s.execute(text("SELECT count(*) FROM docker_adoptions"))).scalar()
        assert name == f"domovoi-mpd-kitchen-{dn.suffix()}" and n == 0
        assert f"suffix {dn.suffix()}" in file.read_text(encoding="utf-8")
    finally:
        async with dn._session() as s:
            await s.execute(text("DELETE FROM mpd_rooms WHERE room_id = 'kitchen'"))


@requires_db
async def test_a_restore_onto_a_new_machine_keeps_its_identity(db_session, tmp_path) -> None:
    sfx = await dn.load(file=tmp_path / "docker-names.txt")
    root = tmp_path / "friend-houses"
    for table in ({}, {f"domovoi-tor-{sfx}": [(str(root / "tor" / "data"), "/var/lib/fh")]}):
        took = await dn.check_copy(inspect=_inspect(table), root=root,
                                   file=tmp_path / "docker-names.txt")
        assert not took and dn.suffix() == sfx
    # A mount that can't be read never makes it a copy either.
    took = await dn.check_copy(
        inspect=_inspect({f"domovoi-tor-{sfx}": [(DESKTOP_SRC, "/var/lib/fh")]}),
        root=root, file=tmp_path / "docker-names.txt")
    assert not took and dn.suffix() == sfx


async def _no_reidentify(*a, **k):
    raise AssertionError("re-identified on a false trigger")


@pytest.mark.parametrize("case,mounts", [
    # A plugin's container with this house's label, mounting a /var/lib/fh:
    # never looked at (only the three Friend Houses names are).
    ("plugin", {"romm-1a2b3c4d": [("/home/sam/.domovoi/friend-houses/tor", "/var/lib/fh")]}),
    # No path boundary: /var/lib/fhem is not a Friend Houses mount.
    ("fhem", {"domovoi-tor-1a2b3c4d": [("/home/sam/.domovoi/friend-houses/tor", "/var/lib/fhem")]}),
    # Docker Desktop's other WSL bind-mount form: can't be read.
    ("mnt-wsl", {"domovoi-tor-1a2b3c4d": [("/mnt/wsl/docker-desktop-bind-mounts/Ubuntu/9a8b7c",
                                           "/var/lib/fh")]}),
    # A readable folder that isn't recognisably a house's friend-houses.
    ("elsewhere", {"domovoi-tor-1a2b3c4d": [("/srv/backup/tor-data", "/var/lib/fh")]}),
    # One mount is this house's: whatever the other says, not a copy.
    ("mixed", {"domovoi-tor-1a2b3c4d": [("/home/sam/.domovoi/friend-houses/tor", "/var/lib/fh")],
               "domovoi-fh-listener-1a2b3c4d": [("{root}/listener", "/var/lib/fh-listener")]}),
])
async def test_the_copy_check_has_no_false_triggers(monkeypatch, tmp_path, case, mounts) -> None:
    dn.set_for_tests(HOUSE_A, required=True)
    monkeypatch.setattr(dn, "reidentify", _no_reidentify)
    root = tmp_path / "friend-houses"
    table = {n: [(src.replace("{root}", str(root)), d) for src, d in m] for n, m in mounts.items()}
    took = await dn.check_copy(inspect=_inspect(table), root=root)
    assert not took and dn.suffix() == SFX_A
    if case in ("mnt-wsl", "elsewhere"):
        assert "can't tell which house's files" in (dn.problem() or "")
    else:
        assert dn.problem() is None


def test_friend_houses_destinations_need_a_path_boundary() -> None:
    assert dn._fh_dest("/var/lib/fh") and dn._fh_dest("/var/lib/fh/")
    assert dn._fh_dest("/var/lib/fh-listener") and dn._fh_dest("/var/lib/fh-direct/out")
    assert not dn._fh_dest("/var/lib/fhem") and not dn._fh_dest("/var/lib/fh-other")
    assert dn.classify("/home/sam/.domovoi/friend-houses/tor/data", "/home/alex/.domovoi/friend-houses") == "other"
    assert dn.classify("/home/sam/fh", "/home/alex/.domovoi/friend-houses") == "uncertain"


# ─── Q5: an unknown identity names, labels, adopts and removes nothing ───

def test_an_unknown_identity_fails_closed() -> None:
    dn.set_for_tests(None, required=True)
    with pytest.raises(dn.IdentityUnknown):
        dn.docker_name("domovoi-tor")
    with pytest.raises(dn.IdentityUnknown):
        dn.label_args()
    assert not dn.owns("domovoi-romm", {dn.HOUSE_LABEL: SFX_A})
    # Loaded but not yet checked against Docker (a possible copy): the same.
    dn.set_for_tests(HOUSE_A, required=True, verified=False)
    with pytest.raises(dn.IdentityUnknown):
        dn.docker_name("domovoi-mpd-kitchen")


async def test_a_plugin_can_neither_name_nor_adopt_while_the_identity_is_unknown(monkeypatch) -> None:
    from domovoi.plugins_runtime.loader import PluginContext

    dn.set_for_tests(None, required=True)
    monkeypatch.setattr(dn, "ADOPT_WAIT_SEC", 0.2)
    ctx = PluginContext("romm", object())
    with pytest.raises(dn.IdentityUnknown):
        ctx.docker_name("domovoi-romm")
    with pytest.raises(dn.IdentityUnknown):
        ctx.docker_labels()
    with pytest.raises(dn.IdentityUnknown):
        await ctx.adopt_legacy(["domovoi-romm"], True)
    assert ctx.house_suffix is None and ctx.legacy_decision("domovoi-romm") is None
    assert not ctx.docker_owned("domovoi-romm", {})


async def test_core_objects_are_not_made_while_the_identity_is_unknown(monkeypatch) -> None:
    from domovoi import mpd_provisioner as mp
    from domovoi.plugins_runtime import isolated

    dn.set_for_tests(None, required=True)
    monkeypatch.setattr(mp, "_room_containers", {})
    with pytest.raises(dn.IdentityUnknown):
        mp._container_name("office")                      # a new room: no name, no player
    removed: list[str] = []

    async def rm(name):
        removed.append(name)

    async def no_image(slug):
        return None

    monkeypatch.setattr(isolated, "remove_container", rm)
    monkeypatch.setattr(isolated, "remove_image", no_image)
    await isolated.forget("cards")                        # an uninstall goes on, removing nothing
    assert removed == [] and "cards" in isolated.LEFT_BEHIND
    isolated.LEFT_BEHIND.discard("cards")


async def test_the_boot_retries_until_the_identity_can_be_read(monkeypatch, caplog) -> None:
    calls = {"n": 0}

    async def load(session_factory=None, *, file=None):
        calls["n"] += 1
        if calls["n"] < 3:
            raise OSError("the database isn't answering")
        dn._STATE.instance_id = HOUSE_A
        return SFX_A

    async def nothing():
        return None

    monkeypatch.setattr(dn, "load", load)
    monkeypatch.setattr(dn, "_note_room_names", nothing)
    monkeypatch.setattr(dn, "RETRY_FIRST_SEC", 0.01)
    with caplog.at_level(logging.ERROR, logger="domovoi.docker_names"):
        await dn.boot(use_docker=False)
        assert not dn.ready() and "makes, starts or removes no container" in (dn.problem() or "")
        with pytest.raises(dn.IdentityUnknown):
            dn.docker_name("domovoi-tor")
        for _ in range(200):
            if dn.ready():
                break
            await asyncio.sleep(0.01)
    assert dn.ready() and dn.docker_name("domovoi-tor") == f"domovoi-tor-{SFX_A}"
    assert dn.problem() is None and calls["n"] == 3
    assert any("can't read this house's Docker identity" in r.getMessage() for r in caplog.records)


def test_the_retry_waits_a_minute_at_most() -> None:
    assert dn.RETRY_MAX_SEC == 60.0
    delays, d = [], dn.RETRY_FIRST_SEC
    for _ in range(8):
        delays.append(d)
        d = dn.next_delay(d)
    assert delays[:4] == [10.0, 20.0, 40.0, 60.0] and max(delays) == 60.0


async def test_docker_answering_retries_at_once(monkeypatch) -> None:
    calls = {"n": 0}

    async def settle(*, use_docker):
        calls["n"] += 1
        if calls["n"] == 1:
            return False
        dn._STATE.instance_id, dn._STATE.verified = HOUSE_A, True
        return True

    dn.set_for_tests(None, required=True)
    monkeypatch.setattr(dn, "settle", settle)
    monkeypatch.setattr(dn, "RETRY_FIRST_SEC", 30.0)      # the timer alone would take 30 s
    task = asyncio.get_running_loop().create_task(dn._retry_loop(True))
    for _ in range(100):
        if dn._STATE.wake is not None and calls["n"] == 1:
            break
        await asyncio.sleep(0.01)
    dn.docker_answered()                                   # the container guard saw Docker answer
    await asyncio.wait_for(task, timeout=2.0)
    assert dn.ready() and calls["n"] == 2


def test_the_guard_tells_the_names_when_docker_answers() -> None:
    src = (REPO / "domovoi" / "container_guard" / "engine.py").read_text(encoding="utf-8")
    assert "docker_names.docker_answered()" in src


# ─── Q1: the Linux uninstall removes only this house's ───────────────────

DOCKER_TWO_HOUSES = """#!/usr/bin/env bash
printf 'docker %s\\n' "$*" >>"$STUB_LOG"
case "$1 $2" in
  "ps -a") printf '%s\\n' \\
    'domovoi-postgres||domovoi' \\
    'domovoi-tor-1a2b3c4d|1a2b3c4d|' \\
    'domovoi-tor-9f8e7d6c|9f8e7d6c|' \\
    'domovoi-mpd-kitchen||' \\
    'domovoi-mpd-garage||' \\
    'romm-1a2b3c4d|1a2b3c4d|' \\
    'someone-else||' ;;
  "volume ls") printf '%s\\n' \\
    'domovoi_domovoi-pgdata||domovoi' \\
    'domovoi-mpd-kitchen-data||' \\
    'domovoi-mpd-garage-data||' \\
    'domovoi-mpd-office-data-1a2b3c4d|1a2b3c4d|' \\
    'domovoi-mpd-office-data-9f8e7d6c|9f8e7d6c|' ;;
esac
exit 0
"""


def _box(tmp_path):
    from domovoi.tests import test_linux_uninstall_script as t

    box = t.Box(tmp_path)
    (box.bin / "docker").write_bytes(DOCKER_TWO_HOUSES.encode("utf-8"))
    return box


@requires_bash
def test_uninstall_removes_only_this_houses_objects(tmp_path) -> None:
    box = _box(tmp_path)
    (box.identity.parent / "docker-names.txt").write_text(
        f"instance_id {HOUSE_A}\nsuffix {SFX_A}\nown domovoi-mpd-kitchen\nown domovoi-mpd-kitchen-data\n",
        encoding="utf-8")
    proc = box.run("--remove-everything", "--yes")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    calls = box.calls
    for gone in ("rm -f domovoi-postgres", f"rm -f domovoi-tor-{SFX_A}", "rm -f domovoi-mpd-kitchen\n",
                 f"rm -f romm-{SFX_A}", "volume rm domovoi_domovoi-pgdata",
                 "volume rm domovoi-mpd-kitchen-data\n", f"volume rm domovoi-mpd-office-data-{SFX_A}"):
        assert f"docker {gone}" in calls + "\n", gone
    for kept in ("domovoi-tor-9f8e7d6c", "rm -f domovoi-mpd-garage", "someone-else",
                 "volume rm domovoi-mpd-garage-data", "domovoi-mpd-office-data-9f8e7d6c"):
        assert kept not in calls.replace("ps -a", ""), kept


@requires_bash
def test_uninstall_of_a_house_from_before_1_6_keeps_labelled_objects(tmp_path) -> None:
    box = _box(tmp_path)                   # no docker-names.txt
    proc = box.run("--remove-everything", "--yes")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    calls = box.calls
    assert "docker rm -f domovoi-mpd-garage" in calls   # unlabelled: as before 1.6.0
    assert "domovoi-tor-1a2b3c4d" not in calls          # labelled: some 1.6.0 house's
    assert "romm-1a2b3c4d" not in calls


def test_reading_the_house_file_keeps_its_own_test_values(tmp_path) -> None:
    f = tmp_path / "docker-names.txt"
    dn.set_for_tests(HOUSE_A)
    dn.write_identity_file(["domovoi-mpd-kitchen"], path=f)
    assert dn.read_identity_file(f) == (HOUSE_A, ["domovoi-mpd-kitchen"])


DOCKER_ONE_HOUSE = """#!/usr/bin/env bash
printf 'docker %s\\n' "$*" >>"$STUB_LOG"
case "$1 $2" in
  "ps -a") printf '%s\\n' \\
    'domovoi-postgres||domovoi' \\
    'domovoi-tor-1a2b3c4d|1a2b3c4d|' \\
    'domovoi-jellyfin||' \\
    'domovoi-mpd-garage||' \\
    'someone-else||' ;;
  "volume ls") printf '%s\\n' \\
    'domovoi-jellyfin-config||' \\
    'domovoi-mpd-office-data-1a2b3c4d|1a2b3c4d|' ;;
esac
exit 0
"""


@requires_bash
def test_uninstall_on_a_one_house_docker_removes_an_older_plugins_objects(tmp_path) -> None:
    """An older plugin (before SDK 1.27) never recorded its bare objects; with
    no other house's label on this Docker they are this house's, removed as
    before 1.6.0."""
    from domovoi.tests import test_linux_uninstall_script as t

    box = t.Box(tmp_path)
    (box.bin / "docker").write_bytes(DOCKER_ONE_HOUSE.encode("utf-8"))
    (box.identity.parent / "docker-names.txt").write_text(
        f"instance_id {HOUSE_A}\nsuffix {SFX_A}\n", encoding="utf-8")
    proc = box.run("--remove-everything", "--yes")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    calls = box.calls
    for gone in ("rm -f domovoi-jellyfin", "rm -f domovoi-mpd-garage", f"rm -f domovoi-tor-{SFX_A}",
                 "volume rm domovoi-jellyfin-config", f"volume rm domovoi-mpd-office-data-{SFX_A}"):
        assert f"docker {gone}" in calls, gone
    assert "someone-else" not in calls.replace("ps -a", "")


def test_a_symlinked_home_whose_docker_reports_the_real_path_is_ours(tmp_path) -> None:
    """The house's folder is reached through a symlink (a moved home linked
    back); Docker reports the resolved path. Still ours: adopted, never a
    copy."""
    real_home = tmp_path / "disk2" / "alex"
    (real_home / ".domovoi" / "friend-houses" / "tor" / "data").mkdir(parents=True)
    link = tmp_path / "home-alex"
    try:
        os.symlink(real_home, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("can't make a symlink here")
    folder = link / ".domovoi" / "friend-houses"                 # what the core sees
    reported = str(real_home / ".domovoi" / "friend-houses" / "tor" / "data")   # what Docker says
    assert dn.under(reported, folder)
    assert dn.classify(reported, folder) == "ours"
    # And the other way round: Docker reports the link, the core the real path.
    assert dn.under(str(folder / "tor" / "data"), real_home / ".domovoi" / "friend-houses")


def test_resolved_paths_are_compared_where_symlinks_cant_be_made(monkeypatch) -> None:
    """The same check without a real symlink (Windows): the house's folder
    resolves to where Docker says it is."""
    links = {"/home/alex/.domovoi/friend-houses": "/disk2/alex/.domovoi/friend-houses"}
    monkeypatch.setattr(dn, "_real", lambda path: links.get(str(path).replace("\\", "/")))
    folder = "/home/alex/.domovoi/friend-houses"
    reported = "/disk2/alex/.domovoi/friend-houses/tor/data"
    assert dn.under(reported, folder) and dn.classify(reported, folder) == "ours"
    assert dn.classify("/home/sam/.domovoi/friend-houses/tor/data", folder) == "other"
