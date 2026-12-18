"""Round 7: how a room's music player runs and what it may open.

* R7-SUPPLY2-3: the room players get the confinement every other Domovoi
  container has (no capabilities, no new privileges, a read-only root,
  memory and process caps, not root), and their data volume is handed to
  the account they run as first, since a player made before ran as root.
* R7-MEDIA-1: the player's own inputs and playlist readers that would open
  other URLs by themselves are off in mpd.conf.
* Both reach an existing room the way a changed mpd.conf does: the
  fingerprint on its container covers the run arguments too.

DB-free: Docker is faked at ``mpd_provisioner._run_docker``.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from domovoi import mpd_provisioner
from domovoi.container_guard.detect import room_player_shape
from domovoi.container_guard.model import Observed

CONF = Path(mpd_provisioner.__file__).resolve().parent / "mpd.conf"


def _blocks(text: str) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for kind, body in re.findall(r"^(\w+)\s*\{(.*?)^\}", text, re.S | re.M):
        block = {"_kind": kind}
        block.update(dict(re.findall(r'^\s*(\w+)\s+"([^"]*)"', body, re.M)))
        out.append(block)
    return out


# ─── the run arguments ───────────────────────────────────────────────────

def test_the_player_runs_confined_and_not_as_root() -> None:
    args = mpd_provisioner.hardening_args("1000:1000")
    joined = " ".join(args)
    assert args[args.index("--user") + 1] == "1000:1000"
    assert "--read-only" in args
    assert args[args.index("--cap-drop") + 1] == "ALL"
    assert "--cap-add" not in args
    assert args[args.index("--security-opt") + 1] == "no-new-privileges"
    assert args[args.index("--memory") + 1] == mpd_provisioner.RUN_MEMORY
    assert args[args.index("--memory-swap") + 1] == mpd_provisioner.RUN_MEMORY
    assert args[args.index("--pids-limit") + 1] == mpd_provisioner.RUN_PIDS
    tmpfs = args[args.index("--tmpfs") + 1]
    assert tmpfs.startswith("/tmp:") and "noexec" in tmpfs and "nosuid" in tmpfs
    assert "--privileged" not in joined and "--network host" not in joined


def test_the_player_joins_the_core_s_groups() -> None:
    """A NAS or USB library the core reads through a group plays in the
    rooms too: each supplementary group is added (review of bb215d42)."""
    args = mpd_provisioner.hardening_args("1000:1000", [27, 1001])
    pairs = [args[i + 1] for i, a in enumerate(args) if a == "--group-add"]
    assert pairs == ["27", "1001"]
    assert "--group-add" not in mpd_provisioner.hardening_args("1000:1000")


def test_the_groups_are_the_core_s_supplementary_ones(monkeypatch) -> None:
    import os

    if not hasattr(os, "getgroups"):
        assert mpd_provisioner.run_groups() == []
        return
    monkeypatch.setattr(os, "getgid", lambda: 1000)
    monkeypatch.setattr(os, "getgroups", lambda: [1000, 27, 1001, 27])
    assert mpd_provisioner.run_groups() == [27, 1001]


def test_the_fingerprint_follows_the_groups(monkeypatch) -> None:
    monkeypatch.setattr(mpd_provisioner, "run_groups", lambda: [])
    before = mpd_provisioner.conf_fingerprint()
    monkeypatch.setattr(mpd_provisioner, "run_groups", lambda: [1001])
    assert mpd_provisioner.conf_fingerprint() != before


def test_the_player_runs_as_the_core_s_own_account() -> None:
    import os

    user = mpd_provisioner.run_user()
    if hasattr(os, "getuid"):
        assert user == f"{os.getuid()}:{os.getgid()}"
    else:
        assert user == "10001:10001"


class FakeDocker:
    def __init__(self, monkeypatch) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.fail_chown = False
        monkeypatch.setattr(mpd_provisioner, "_run_docker", self.run)
        monkeypatch.setattr(mpd_provisioner, "run_user", lambda: "1000:1000")
        monkeypatch.setattr(mpd_provisioner, "run_groups", lambda: [1001])

    async def run(self, *args: str, timeout: float = 60.0):
        self.calls.append(args)
        if "--entrypoint" in args and self.fail_chown:
            return 125, "", "no such volume driver"
        return 0, "id\n", ""


async def _create(tmp_path) -> None:
    await mpd_provisioner._create_container(
        name="domovoi-mpd-office", image="domovoi-mpd:latest", control_port=6650,
        http_port=8050, music_dir=str(tmp_path), volume_name="domovoi-mpd-office-data")


@pytest.fixture
def no_nested(monkeypatch):
    monkeypatch.setattr(mpd_provisioner, "_nested_mountpoints", lambda music_dir: [])


async def test_the_data_volume_is_handed_over_before_the_player_is_made(monkeypatch, tmp_path,
                                                                       no_nested) -> None:
    docker = FakeDocker(monkeypatch)
    await _create(tmp_path)
    # (then the look at its published ports, mpd_provisioner._check_ports)
    runs = [c for c in docker.calls if c[0] != "inspect"]
    assert [c[0] for c in runs] == ["run", "run"]
    chown, make = runs
    # The one-off: only the right to change owners, no network, gone after.
    assert chown[:2] == ("run", "--rm")
    assert chown[chown.index("--network") + 1] == "none"
    assert chown[chown.index("--cap-drop") + 1] == "ALL"
    assert chown[chown.index("--cap-add") + 1] == "CHOWN"
    assert chown.count("--cap-add") == 1
    assert chown[chown.index("--security-opt") + 1] == "no-new-privileges"
    assert "domovoi-mpd-office-data:/var/lib/mpd" in chown
    assert chown[chown.index("--entrypoint") + 1] == "chown"
    assert chown[-5:] == ("domovoi-mpd:latest", "-R", "-h", "1000:1000", "/var/lib/mpd")
    assert "--name" not in chown and "-p" not in chown
    # The player: confined, as that account, with the volume it was handed.
    assert make[:2] == ("run", "-d")
    for a in mpd_provisioner.hardening_args("1000:1000", [1001]):
        assert a in make
    assert make[make.index("--user") + 1] == "1000:1000"
    assert make[make.index("--group-add") + 1] == "1001"
    assert "domovoi-mpd-office-data:/var/lib/mpd" in make


async def test_a_volume_that_can_t_be_handed_over_makes_no_player(monkeypatch, tmp_path,
                                                                 no_nested) -> None:
    docker = FakeDocker(monkeypatch)
    docker.fail_chown = True
    with pytest.raises(RuntimeError, match="hand domovoi-mpd-office-data"):
        await _create(tmp_path)
    assert len(docker.calls) == 1


def test_the_fingerprint_covers_how_the_player_is_run(monkeypatch) -> None:
    """A room made before the hardening has another label, so the core's
    start (or the sweeper, once the room is quiet) makes it again."""
    before = mpd_provisioner.conf_fingerprint()
    monkeypatch.setattr(mpd_provisioner, "RUN_SHAPE", "hardened-0")
    assert mpd_provisioner.conf_fingerprint() != before


def test_the_guard_still_knows_a_hardened_player() -> None:
    """The scratch tmpfs, should Docker list it as a mount, is part of a
    room player's shape, not a sign of someone else's container."""
    mounts = (("/srv/media/music", "/music"), ("vol", "/var/lib/mpd"),
              ("/opt/domovoi/domovoi/mpd.conf", "/etc/mpd.conf"), ("", "/tmp"))
    obs = Observed(id="x", name="domovoi-mpd-office", status="running", running=True,
                   config_image="domovoi-mpd:latest", image_id="sha256:" + "a" * 64,
                   mounts=mounts, restart_policy="unless-stopped")
    assert room_player_shape(obs) is None


# ─── what the player may open (mpd.conf) ──────────────────────────────────

def test_the_player_opens_nothing_but_files_and_http() -> None:
    blocks = _blocks(CONF.read_text(encoding="utf-8"))
    inputs = {b["plugin"]: b.get("enabled") for b in blocks if b["_kind"] == "input"}
    for name in ("ffmpeg", "mms", "smbclient", "nfs", "qobuz", "cdio_paranoia", "alsa"):
        assert inputs.get(name) == "no", name
    assert "curl" not in inputs          # the relay's http stays on


def test_the_player_reads_no_playlist_of_other_urls() -> None:
    blocks = _blocks(CONF.read_text(encoding="utf-8"))
    readers = {b["name"]: b.get("enabled") for b in blocks if b["_kind"] == "playlist_plugin"}
    for name in ("extm3u", "m3u", "pls", "xspf", "asx", "rss", "soundcloud"):
        assert readers.get(name) == "no", name
    assert "cue" not in readers and "embcue" not in readers
