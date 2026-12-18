"""Volumes carry only labels that never change, and compose never stops on
a question (domovoi/docker_names.py ``volume_labels``, SDK 1.27
``ctx.docker_volume_labels``).

A volume's labels can't change after it is made. Compose, finding an
existing volume whose labels differ from its file, asks to recreate it: with
no terminal it keeps the data, under a terminal it hangs, with ``-y`` it
deletes the data. The home stamp (DKR-4) changes when the data folder moves,
so it goes on containers only."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from domovoi import docker_names as dn

HOUSE_A = "1a2b3c4d-0000-4000-8000-000000000001"
SFX_A = "1a2b3c4d"
REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _clean_identity():
    dn.reset_for_tests()
    yield
    dn.reset_for_tests()


async def _volume_create_args(monkeypatch) -> list[tuple[str, ...]]:
    from domovoi import mpd_provisioner as mp

    calls: list[tuple[str, ...]] = []

    async def run(*args, timeout=60.0):
        calls.append(args)
        return 0, "", ""

    monkeypatch.setattr(mp, "_run_docker", run)
    await mp._label_new_volume(f"domovoi-mpd-office-data-{SFX_A}")
    return calls


async def test_moving_the_home_changes_no_volume_label(monkeypatch, tmp_path) -> None:
    dn.set_for_tests(HOUSE_A, home="a1" * 6, home_dir=str(tmp_path / "old" / ".domovoi"))
    before = await _volume_create_args(monkeypatch)
    containers_before = dn.labels()
    dn.set_for_tests(HOUSE_A, home="b2" * 6, home_dir=str(tmp_path / "new" / ".domovoi"))
    after = await _volume_create_args(monkeypatch)
    assert before == after == [("volume", "create", "--label", f"org.domovoi.house={SFX_A}",
                                f"domovoi-mpd-office-data-{SFX_A}")]
    assert not any(dn.HOME_LABEL in a or dn.HOME_DIR_LABEL in a for c in after for a in c)
    # Containers do carry the stamp, and it moved with the home.
    assert dn.labels() != containers_before and dn.labels()[dn.HOME_LABEL] == "b2" * 6


def test_a_plugins_volume_labels_survive_a_new_salt(tmp_path) -> None:
    from domovoi.plugins_runtime.loader import PluginContext

    ctx = PluginContext("romm", object())
    dn.set_for_tests(HOUSE_A)
    f = tmp_path / "alex" / ".domovoi" / "docker-names.txt"
    dn._set_home(f)                                    # no file yet: a salt of its own
    first_volume, first_container = ctx.docker_volume_labels(), ctx.docker_labels()
    dn._set_home(f)                                    # the file couldn't be written: a new salt
    assert ctx.docker_volume_labels() == first_volume == {"org.domovoi.house": SFX_A}
    assert ctx.docker_labels() != first_container      # the containers' stamp moved


def test_volume_labels_fail_closed_like_the_others() -> None:
    dn.set_for_tests(None, required=True)
    with pytest.raises(dn.IdentityUnknown):
        dn.volume_labels()


# ─── compose: never -y / --force-recreate, never a terminal ──────────────

def _core_files():
    for pattern in ("domovoi/**/*.py", "scripts/**/*.sh", "scripts/**/*.py", "domovoi/scripts/*.ps1",
                    "domovoi/scripts/*.sh", "scripts/linux/units/*", "windows/**/*.ps1",
                    "windows/**/*.cs", "mac/**/*.sh", "mac/**/*.swift"):
        for p in REPO.glob(pattern):
            if p.is_file() and "tests" not in p.relative_to(REPO).parts and "vendor" not in p.parts:
                yield p


def test_no_compose_call_forces_a_recreate() -> None:
    bad = []
    for p in _core_files():
        text = p.read_text(encoding="utf-8", errors="replace")
        for i, line in enumerate(text.splitlines(), 1):
            if re.search(r"--force-recreate|--renew-anon-volumes|--always-recreate-deps", line):
                bad.append(f"{p.relative_to(REPO)}:{i}")
            elif "compose" in line and re.search(r"""(\s|["'])-y(\s|["']|$)|--yes\b""", line):
                bad.append(f"{p.relative_to(REPO)}:{i}")
    assert bad == []


_SHELL_COMPOSE = re.compile(r"\bdocker compose\b.*\b(up|run|pull|config|ps|down|create|start)\b")


def test_every_compose_call_in_the_shell_scripts_has_no_terminal() -> None:
    """A compose command a script runs reads /dev/null (or a pipe that
    ends); systemd units have no stdin of their own. Messages that only
    NAME a command (echo, log, die, ...) are not runs."""
    bad = []
    for rel in ("scripts/linux/provision.sh", "scripts/linux/apply-update.sh",
                "scripts/linux/install-update-unit.sh", "domovoi/scripts/dev.sh"):
        for i, line in enumerate((REPO / rel).read_text(encoding="utf-8").splitlines(), 1):
            code = line.strip()
            if code.startswith("#") or not _SHELL_COMPOSE.search(code):
                continue
            if re.match(r"^(echo|log|warn|say|die|stop|line|add_step|finish|no_net|STEP_|local -a cmd=)", code):
                continue
            if code[:code.index("docker compose")].count('"') % 2 == 1:
                continue                  # inside a message, not a run
            if "</dev/null" in code or "| as_svc docker compose -f docker-compose.yml -f -" in code:
                continue
            bad.append(f"{rel}:{i}: {code[:120]}")
    assert bad == []
    # The searxng start the update unit runs builds its argv in cmd=(...):
    upd = (REPO / "scripts/linux/apply-update.sh").read_text(encoding="utf-8")
    assert '"${cmd[@]}" </dev/null || rc=$?' in upd
    # And the PowerShell dev script pipes nothing in.
    ps1 = (REPO / "domovoi/scripts/dev.ps1").read_text(encoding="utf-8")
    runs = [line.strip() for line in ps1.splitlines()
            if re.match(r"^\s*(\$null \| )?docker compose (up|run)", line)]
    assert runs and all(r.startswith("$null | ") for r in runs)


def test_the_core_runs_compose_with_no_stdin(monkeypatch) -> None:
    from domovoi import searxng_service
    from domovoi.house_backup import jobs

    seen: list[dict] = []

    def run(argv, **kw):
        seen.append({"argv": list(argv), **kw})
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(subprocess, "run", run)
    searxng_service._run(["docker", "compose", "-f", "x.yml", "up", "-d", "--no-deps", "searxng"], 5)
    jobs.run_migrations()
    compose = [c for c in seen if c["argv"][:2] == ["docker", "compose"]]
    assert len(compose) == 2
    assert all(c.get("stdin") is subprocess.DEVNULL for c in compose)


def test_the_compose_file_puts_no_label_on_a_volume() -> None:
    text = (REPO / "domovoi" / "docker-compose.yml").read_text(encoding="utf-8")
    volumes = text[text.index("\nvolumes:"):]
    assert "labels:" not in volumes
