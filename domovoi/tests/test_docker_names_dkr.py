"""Docker names, the Testing follow-ups (domovoi/docker_names.py):

* DKR-8: Friend Houses' network is ONE network every house on the Docker
  shares, unlabelled on purpose (the installers' firewall is keyed to its
  subnet and bridge). A house uses it as it finds it, and nothing ever
  removes it.
* DKR-4: a copy of a house restored next to it is found without Friend
  Houses, by the home stamp on its containers, and takes an identity of its
  own; the original, the older houses' unlabelled objects and anything
  unclear never trigger it.

Docker is always faked."""

from __future__ import annotations

import logging
import os
import re
import time
from pathlib import Path

import pytest

from domovoi import docker_names as dn
from domovoi.tests.test_apply_update_script import requires_bash

HOUSE_A = "1a2b3c4d-0000-4000-8000-000000000001"
SFX_A = "1a2b3c4d"
REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _clean_identity():
    dn.reset_for_tests()
    yield
    dn.reset_for_tests()


# ─── DKR-8: the shared Friend Houses network ─────────────────────────────

class _NetDocker:
    """tor_runtime._docker for the network calls: ``existing`` is what
    ``network inspect`` says (None: no such network); ``race``: the create
    loses to another house's create, which then exists."""

    def __init__(self, existing: str | None, *, race: bool = False) -> None:
        self.existing = existing
        self.race = race
        self.calls: list[tuple[str, ...]] = []

    async def __call__(self, *args, timeout=60.0, stdin=None):
        self.calls.append(args)
        if args[:2] == ("network", "inspect"):
            if self.existing is None:
                return 1, "", "Error: No such network: domovoi-fh"
            return 0, self.existing + "\n", ""
        if args[:2] == ("network", "create"):
            if self.race:
                self.existing = "172.31.254.0/24 |domovoi-fh0"
                return 1, "", "Error response from daemon: network with name domovoi-fh already exists"
            self.existing = "172.31.254.0/24 |domovoi-fh0"
            return 0, "abc\n", ""
        return 0, "", ""


@pytest.mark.parametrize("shape", ["172.31.254.0/24 |domovoi-fh0", "172.31.254.0/24 |<no value>", "|"])
async def test_an_existing_network_another_house_made_is_used_as_it_is(monkeypatch, shape) -> None:
    from domovoi.friend_houses import tor_runtime as rt

    docker = _NetDocker(shape)
    monkeypatch.setattr(rt, "_docker", docker)
    await rt.ensure_network()
    assert [c[:2] for c in docker.calls] == [("network", "inspect")]     # never made again


async def test_a_missing_network_is_made_once(monkeypatch) -> None:
    from domovoi.friend_houses import tor_runtime as rt

    docker = _NetDocker(None)
    monkeypatch.setattr(rt, "_docker", docker)
    await rt.ensure_network()
    create = [c for c in docker.calls if c[:2] == ("network", "create")]
    assert len(create) == 1 and "172.31.254.0/24" in create[0] \
        and "com.docker.network.bridge.name=domovoi-fh0" in create[0]


async def test_two_houses_making_it_at_once_both_carry_on(monkeypatch) -> None:
    from domovoi.friend_houses import tor_runtime as rt

    docker = _NetDocker(None, race=True)
    monkeypatch.setattr(rt, "_docker", docker)
    await rt.ensure_network()                                  # the other house's is used


async def test_a_network_under_the_name_outside_the_firewall_is_refused(monkeypatch) -> None:
    from domovoi.friend_houses import tor_runtime as rt

    monkeypatch.setattr(rt, "_docker", _NetDocker("10.9.0.0/24 |br-1234"))
    with pytest.raises(rt.DockerFailed, match="firewall"):
        await rt.ensure_network()


def test_no_house_owns_the_shared_network() -> None:
    from domovoi.plugins_runtime.loader import PluginContext

    dn.set_for_tests(HOUSE_A, {("plugin:x", "g"): (True, ("domovoi-fh",))})
    assert not dn.owns("domovoi-fh", {dn.HOUSE_LABEL: SFX_A})
    assert not dn.owns("domovoi-fh", None, owner="plugin:x")
    # A plugin's purge asks docker_owned before it removes anything.
    assert not PluginContext("x", object()).docker_owned("domovoi-fh", {})


def test_the_core_never_removes_a_network() -> None:
    hits = []
    for path in (REPO / "domovoi").rglob("*.py"):
        if "tests" in path.parts:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if re.search(r"""["']network["'],\s*["'](rm|remove|prune)["']|network (rm|remove|prune)\b""", text):
            hits.append(str(path))
    assert hits == []


DOCKER_SHARED_NET = """#!/usr/bin/env bash
printf 'docker %s\\n' "$*" >>"$STUB_LOG"
case "$1 $2" in
  "ps -a") printf '%s\\n' \\
    'domovoi-postgres||domovoi' \\
    'domovoi-tor-1a2b3c4d|1a2b3c4d|' \\
    'domovoi-tor-9f8e7d6c|9f8e7d6c|' ;;
  "volume ls") printf '%s\\n' 'domovoi_domovoi-pgdata||domovoi' ;;
  "network ls") printf '%s\\n' 'domovoi-fh' 'bridge' ;;
  "network inspect") printf '%s\\n' 'domovoi-tor-9f8e7d6c' ;;
esac
exit 0
"""


@requires_bash
def test_uninstall_leaves_the_shared_network_with_another_houses_tor_on_it(tmp_path) -> None:
    from domovoi.tests import test_linux_uninstall_script as t

    box = t.Box(tmp_path)
    (box.bin / "docker").write_bytes(DOCKER_SHARED_NET.encode("utf-8"))
    (box.identity.parent / "docker-names.txt").write_text(
        f"instance_id {HOUSE_A}\nsuffix {SFX_A}\n", encoding="utf-8")
    proc = box.run("--remove-everything", "--yes")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    calls = box.calls
    assert f"docker rm -f domovoi-tor-{SFX_A}" in calls
    assert "domovoi-tor-9f8e7d6c" not in calls.replace("ps -a", "")
    assert "network rm" not in calls and "network prune" not in calls


# ─── DKR-4: a copy found by the home stamp ───────────────────────────────

ORIG_STAMP, COPY_STAMP = "a1" * 6, "c0" * 6


def _house(tmp_path, name: str) -> Path:
    d = tmp_path / name / ".domovoi"
    d.mkdir(parents=True)
    (d / "docker-names.txt").write_text(f"instance_id {HOUSE_A}\nsuffix {SFX_A}\n", encoding="utf-8")
    return d


def _rows(*rows):
    async def stamped(sfx):
        assert sfx == SFX_A
        return list(rows)
    return stamped


@pytest.fixture
def took(monkeypatch):
    seen: list[bool] = []

    async def reidentify(session_factory=None, *, file=None, copy=False, copy_from=None, former_iid=None):
        seen.append(copy)  # the automatic paths always mark the copy
        dn._STATE.instance_id = "2b3c4d5e-0000-4000-8000-000000000003"
        return "2b3c4d5e"

    monkeypatch.setattr(dn, "reidentify", reidentify)
    return seen


async def test_a_copy_with_only_music_players_takes_its_own_identity(tmp_path, took) -> None:
    orig, copy = _house(tmp_path, "alex"), _house(tmp_path, "alex-copy")
    now = time.time()
    dn.set_for_tests(HOUSE_A, required=True, home=COPY_STAMP, home_dir=str(copy))
    dn._STATE.home_since = now                     # this folder became a house just now
    out = await dn.check_home_copy(list_stamped=_rows(
        (f"domovoi-mpd-kitchen-{SFX_A}", ORIG_STAMP, str(orig), now - 3600),   # the original's
    ))
    assert out is True and took == [True]
    # Said on Health as a soft line: this house was a copy and took its own.
    assert dn.problems() == [("warn", dn._STATE.notice)] and "was a copy" in dn._STATE.notice


async def test_the_original_never_takes_a_new_identity(tmp_path, took) -> None:
    orig, copy = _house(tmp_path, "alex"), _house(tmp_path, "alex-copy")
    now = time.time()
    dn.set_for_tests(HOUSE_A, required=True, home=ORIG_STAMP, home_dir=str(orig))
    dn._STATE.home_since = now - 86400              # a house for a day
    rows = _rows(
        (f"domovoi-mpd-kitchen-{SFX_A}", ORIG_STAMP, str(orig), now - 3600),   # its own
        (f"domovoi-mpd-garage-{SFX_A}", COPY_STAMP, str(copy), now - 60),      # a copy's, later
    )
    assert await dn.check_home_copy(list_stamped=rows) is False and took == []
    # Even with none of its own stamped yet: the copy's container is newer
    # than this house, so it proves nothing.
    rows = _rows((f"domovoi-mpd-garage-{SFX_A}", COPY_STAMP, str(copy), now - 60))
    assert await dn.check_home_copy(list_stamped=rows) is False and took == []


async def test_the_older_houses_unstamped_objects_never_trigger_it(tmp_path, took) -> None:
    copy = _house(tmp_path, "alex")
    dn.set_for_tests(HOUSE_A, required=True, home=COPY_STAMP, home_dir=str(copy))
    dn._STATE.home_since = time.time()
    rows = _rows((f"domovoi-mpd-kitchen-{SFX_A}", "", "", time.time() - 99999),   # 1.6.0 before the stamp
                 (f"domovoi-tor-{SFX_A}", "", "", None))
    assert await dn.check_home_copy(list_stamped=rows) is False
    assert took == [] and dn.problem() is None


@pytest.mark.parametrize("case", ["bad-stamp", "folder-gone", "other-identity", "opaque", "no-time"])
async def test_anything_unclear_is_a_health_line_only(tmp_path, took, case) -> None:
    copy = _house(tmp_path, "alex-copy")
    orig = _house(tmp_path, "alex")
    now = time.time()
    dn.set_for_tests(HOUSE_A, required=True, home=COPY_STAMP, home_dir=str(copy))
    dn._STATE.home_since = now
    stamp, folder, created = ORIG_STAMP, str(orig), now - 3600
    if case == "bad-stamp":
        stamp = "not-a-stamp"
    elif case == "folder-gone":
        folder = str(tmp_path / "moved-away" / ".domovoi")
    elif case == "other-identity":
        (orig / "docker-names.txt").write_text("instance_id 9f8e7d6c-0000-4000-8000-000000000002\n",
                                               encoding="utf-8")
    elif case == "opaque":
        folder = "/mnt/wsl/docker-desktop-bind-mounts/Ubuntu/9a8b7c"
    elif case == "no-time":
        created = None
    out = await dn.check_home_copy(list_stamped=_rows((f"domovoi-mpd-kitchen-{SFX_A}", stamp, folder, created)))
    assert out is False and took == []
    assert "can't tell whether this house is a copy" in (dn.problem() or "")


async def test_a_reinstall_in_the_same_folder_is_the_same_house(tmp_path, took) -> None:
    here = _house(tmp_path, "alex")
    dn.set_for_tests(HOUSE_A, required=True, home=COPY_STAMP, home_dir=str(here))
    dn._STATE.home_since = time.time()
    rows = _rows((f"domovoi-mpd-kitchen-{SFX_A}", ORIG_STAMP, str(here), time.time() - 3600))
    assert await dn.check_home_copy(list_stamped=rows) is False
    assert took == [] and dn.problem() is None


def test_the_stamp_is_stable_here_and_new_in_another_folder(tmp_path) -> None:
    dn.set_for_tests(HOUSE_A)
    f = tmp_path / "alex" / ".domovoi" / "docker-names.txt"
    dn._set_home(f)
    first = (dn._STATE.home, dn._STATE.home_since)
    dn.write_identity_file((), path=f)
    dn._set_home(f)
    assert (dn._STATE.home, dn._STATE.home_since) == first          # the next boot
    # The same file restored into another folder (a copy): a stamp of its own.
    g = tmp_path / "alex-copy" / ".domovoi" / "docker-names.txt"
    g.parent.mkdir(parents=True)
    g.write_text(f.read_text(encoding="utf-8"), encoding="utf-8")
    dn._set_home(g)
    assert dn._STATE.home != first[0]
    assert dn.labels()[dn.HOME_LABEL] == dn._STATE.home
    assert dn.labels()[dn.HOME_DIR_LABEL] == dn._STATE.home_dir


def test_docker_s_created_time_is_read() -> None:
    assert dn.parse_created("2026-12-04 10:11:12 +0000 UTC") == 1796379072.0
    assert dn.parse_created("2026-12-04 10:11:12.123 -0100 X") == 1796379072.0 + 3600
    assert dn.parse_created("soon") is None


async def test_the_boot_checks_the_stamp_when_friend_houses_says_nothing(monkeypatch) -> None:
    order: list[str] = []

    async def fh(**k):
        order.append("fh")
        return False

    async def home(**k):
        order.append("home")
        return False

    async def nothing(*a, **k):
        return None

    dn.set_for_tests(HOUSE_A, required=True, verified=False)
    monkeypatch.setattr(dn, "check_copy", fh)
    monkeypatch.setattr(dn, "check_home_copy", home)
    monkeypatch.setattr(dn, "adopt_core_legacy", nothing)
    monkeypatch.setattr(dn, "remove_fh_orphans", nothing)
    monkeypatch.setattr(dn, "_note_room_names", nothing)
    monkeypatch.setattr(dn, "_docker_present", lambda: True)
    assert await dn.settle(use_docker=True) and order == ["fh", "home"] and dn.ready()


# ─── another folder's file, read with care; a file that can't be written ─

async def test_another_folders_file_that_is_a_fifo_is_not_read(tmp_path) -> None:
    fifo = tmp_path / "docker-names.txt"
    if not hasattr(os, "mkfifo"):
        pytest.skip("no FIFOs here")
    os.mkfifo(fifo)
    assert await dn.read_other_identity(fifo) is None       # never blocks on it


async def test_another_folders_file_that_is_a_device_is_not_read() -> None:
    dev = Path("/dev/zero")
    if not dev.exists():
        pytest.skip("no /dev/zero here")
    assert await dn.read_other_identity(dev) is None        # never reads forever


async def test_an_oversized_file_is_read_only_so_far(tmp_path) -> None:
    big = tmp_path / "docker-names.txt"
    big.write_text("x" * (dn.OTHER_FILE_MAX + 10) + f"\ninstance_id {HOUSE_A}\n", encoding="utf-8")
    assert await dn.read_other_identity(big) is None        # the id lies past the cap
    small = tmp_path / "small.txt"
    small.write_text(f"instance_id {HOUSE_A}\n", encoding="utf-8")
    assert await dn.read_other_identity(small) == HOUSE_A
    assert dn._read_other_sync(big) is not None and len(dn._read_other_sync(big)) <= dn.OTHER_FILE_MAX


async def test_a_slow_read_is_given_up(monkeypatch, tmp_path) -> None:
    def slow(path):
        time.sleep(0.5)
        return f"instance_id {HOUSE_A}"

    monkeypatch.setattr(dn, "_read_other_sync", slow)
    monkeypatch.setattr(dn, "OTHER_FILE_TIMEOUT_SEC", 0.05)
    assert await dn.read_other_identity(tmp_path / "x") is None


def test_a_names_file_that_cant_be_written_is_said_once(tmp_path, caplog) -> None:
    dn.set_for_tests(HOUSE_A)
    blocker = tmp_path / "not-a-folder"
    blocker.write_text("a file where the folder should be", encoding="utf-8")
    target = blocker / "docker-names.txt"
    with caplog.at_level(logging.ERROR, logger="domovoi.docker_names"):
        dn.write_identity_file((), path=target)
        dn.write_identity_file((), path=target)
    said = [r for r in caplog.records if r.levelno == logging.ERROR and "can't be written" in r.getMessage()]
    assert len(said) == 1 and str(target) in said[0].getMessage()


def test_a_special_file_is_refused_without_opening_it(monkeypatch, tmp_path) -> None:
    """The same refusal where no FIFO can be made: stat says FIFO, then
    character device; the file is never opened."""
    import stat as st

    f = tmp_path / "docker-names.txt"
    f.write_text(f"instance_id {HOUSE_A}", encoding="utf-8")
    real_stat = os.stat
    opened: list[str] = []
    monkeypatch.setattr("builtins.open", lambda *a, **k: opened.append(str(a[0])) or (_ for _ in ()).throw(OSError()))
    for mode in (st.S_IFIFO | 0o644, st.S_IFCHR | 0o644):
        class S:
            st_mode = mode
        monkeypatch.setattr(dn.os, "stat", lambda p, _s=S: _s() if str(p) == str(f) else real_stat(p))
        assert dn._read_other_sync(f) is None
    assert opened == []
