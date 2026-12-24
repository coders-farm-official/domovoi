"""The memory limits (scripts/linux/memory-limits.sh) and what the house says
when they bite (domovoi/memory_limits.py, the house check).

The installers running the script is the bash harnesses' part
(scripts/linux/tests, the memory_limits_* cases). Whether the kernel really
ends the right process needs a real small computer.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from domovoi import house_check, memory_limits
from domovoi.tests.test_apply_update_script import BASH, requires_bash

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "linux" / "memory-limits.sh"
NOW = 1_800_000_000.0


def test_the_script_is_lf_only():
    assert b"\r\n" not in SCRIPT.read_bytes()


# ─── The script ───────────────────────────────────────────────────────────


def _box(tmp_path: Path, mem_mib: int, *, release: str = "6.8.0-45-generic",
         ollama: bool = True) -> tuple[Path, Path]:
    units, proc = tmp_path / "units", tmp_path / "proc"
    units.mkdir()
    (proc / "sys" / "kernel").mkdir(parents=True)
    (proc / "meminfo").write_text(f"MemTotal:       {mem_mib * 1024} kB\n", newline="\n")
    (proc / "sys" / "kernel" / "osrelease").write_text(release + "\n", newline="\n")
    if ollama:
        (units / "ollama.service").write_text("[Service]\nExecStart=/usr/local/bin/ollama serve\n", newline="\n")
    return units, proc


def _run(action: str, units: Path, proc: Path) -> str:
    out = subprocess.run([BASH, SCRIPT.as_posix(), action, "--units", units.as_posix(), "--proc", proc.as_posix()],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stdout + out.stderr
    return out.stdout


# MemTotal as such computers report it, the house's limit, its swap limit.
@requires_bash
@pytest.mark.parametrize(("total", "limit", "swap"), [
    (7800, 5850, 3900),      # 8 GB: a quarter is less than the 2 GB floor
    (15900, 13852, 4096),    # 16 GB: the 2 GB floor
    (31900, 27913, 4096),    # 32 GB: one eighth
    (64200, 60104, 4096),    # 64 GB: the 4 GB ceiling
])
def test_the_limit_comes_from_the_computers_memory(tmp_path, total, limit, swap):
    units, proc = _box(tmp_path, total)
    text = _run("render", units, proc)
    assert f"\nMemoryMax={limit}M\n" in text and f"\nMemorySwapMax={swap}M\n" in text
    assert "MemoryHigh" not in text    # it would slow a working house


@requires_bash
@pytest.mark.parametrize("release", ["6.6.87.2-microsoft-standard-WSL2", "vm-guard"])
def test_a_vm_its_host_caps_gets_no_tighter_limit(tmp_path, release):
    units, proc = _box(tmp_path, 10000, release=release)
    if release == "vm-guard":
        (units / "domovoi-vm-guard.service").write_text("", newline="\n")
    text = _run("render", units, proc)
    assert "MemoryMax=" not in text and "OOMScoreAdjust=800" in text


@requires_bash
def test_ollama_is_ended_first_and_only_domovois_own(tmp_path):
    units, proc = _box(tmp_path, 15900, ollama=False)
    text = _run("render", units, proc)
    assert "ollama.service.d" not in text
    scores: dict[str, int] = {}
    name = ""
    for line in text.splitlines():
        if line.startswith("# domovoi-"):
            name = line[2:].split(".")[0]
        elif line.startswith("OOMScoreAdjust="):
            scores[name] = int(line.split("=")[1])
    core, web = scores["domovoi-core"], scores["domovoi-web"]
    assert 0 < web < core < 800


# ─── What the house says ──────────────────────────────────────────────────


@pytest.fixture
def cgroups(tmp_path, monkeypatch):
    root, proc, etc = tmp_path / "cgroup", tmp_path / "proc", tmp_path / "etc"
    (root / "domovoi.slice" / "ollama.service").mkdir(parents=True)
    (proc / "sys" / "kernel" / "random").mkdir(parents=True)
    etc.mkdir()
    monkeypatch.setattr(memory_limits, "CGROUP_ROOT", root)
    monkeypatch.setattr(memory_limits, "PROC", proc)
    monkeypatch.setattr(memory_limits, "UNIT_DIR", etc)
    monkeypatch.setattr(memory_limits, "state_path", lambda: tmp_path / "state" / "memory-limit.json")

    def counters(*, ai: int = 0, house: int = 0, boot: str = "a") -> None:
        (root / "domovoi.slice" / "ollama.service" / "memory.events").write_text(f"oom 0\noom_kill {ai}\n")
        (root / "domovoi.slice" / "memory.events.local").write_text(f"oom {house}\n")
        (proc / "sys" / "kernel" / "random" / "boot_id").write_text(boot)

    counters()
    return counters


def test_a_stop_is_seen_once_and_kept_over_a_reboot(cgroups):
    assert memory_limits.observe(now=NOW) is None
    cgroups(ai=1)
    assert memory_limits.observe(now=NOW) == {"at": NOW, "ai": True}
    # The same count again is the same stop.
    assert memory_limits.observe(now=NOW + 60) == {"at": NOW, "ai": True}
    # After a reboot the counter starts at nothing; what was seen stays.
    cgroups(boot="b")
    assert memory_limits.observe(now=NOW + 90) == {"at": NOW, "ai": True}
    cgroups(ai=1, boot="b")
    assert memory_limits.observe(now=NOW + 120) == {"at": NOW + 120, "ai": True}
    assert memory_limits.recent(now=NOW + 120 + memory_limits.SHOW_FOR_SEC + 1) is None


def test_the_house_limit_without_the_ai_is_part_of_domovoi(cgroups):
    cgroups(house=2)
    assert memory_limits.observe(now=NOW) == {"at": NOW, "ai": False}


def test_a_unit_made_again_counts_from_zero(cgroups):
    cgroups(ai=3)
    memory_limits.observe(now=NOW)
    cgroups(ai=1)
    assert memory_limits.observe(now=NOW + 5) == {"at": NOW + 5, "ai": True}


def test_nothing_to_read_is_nothing_to_say(tmp_path, monkeypatch):
    monkeypatch.setattr(memory_limits, "CGROUP_ROOT", tmp_path / "none")
    monkeypatch.setattr(memory_limits, "state_path", lambda: tmp_path / "s.json")
    assert memory_limits.observe() is None and not (tmp_path / "s.json").exists()


async def test_the_house_check_says_the_ai_was_stopped(cgroups, monkeypatch):
    from domovoi import ai_features

    cgroups(ai=1)
    monkeypatch.setattr(ai_features, "turned_off", lambda: False)
    check = await house_check.check_memory(admin=True, now=NOW)
    assert check.tone == house_check.WARN
    assert check.text.startswith("AI was stopped because this computer ran out of memory.")
    assert "Turn AI off" in check.text and "more memory" in check.text
    assert check.fix == ("#settings/models", "models")
    assert (await house_check.check_memory(admin=False, now=NOW)).fix == ("", "")
    # With AI turned off, as the line asked, there is nothing left to do.
    monkeypatch.setattr(ai_features, "turned_off", lambda: True)
    assert await house_check.check_memory(admin=True, now=NOW) is None


def test_a_house_that_cannot_be_limited_says_so(cgroups, monkeypatch, tmp_path):
    monkeypatch.setattr(memory_limits.sys, "platform", "linux")
    root, proc, etc = memory_limits.CGROUP_ROOT, memory_limits.PROC, memory_limits.UNIT_DIR
    (proc / "self").mkdir()
    (proc / "self" / "cgroup").write_text("1:name=systemd:/system.slice/domovoi-core.service\n")
    assert "can't limit" in memory_limits.not_limited_reason()      # cgroup v1
    (root / "cgroup.controllers").write_text("memory\n")
    (proc / "self" / "cgroup").write_text("0::/system.slice/domovoi-core.service\n")
    assert "isn't limited" in memory_limits.not_limited_reason()
    (proc / "self" / "cgroup").write_text("0::/domovoi.slice/domovoi-core.service\n")
    (etc / "domovoi.slice").write_text("[Slice]\nMemoryMax=5000M\n")
    (root / "domovoi.slice" / "memory.max").write_text("max\n")
    assert "can't limit" in memory_limits.not_limited_reason()
    (root / "domovoi.slice" / "memory.max").write_text("5242880000\n")
    assert memory_limits.not_limited_reason() is None
    # A VM its host caps has no limit of its own, and nothing to say.
    (proc / "sys" / "kernel" / "osrelease").write_text("6.6-microsoft-standard-WSL2\n")
    (proc / "self" / "cgroup").write_text("0::/system.slice/domovoi-core.service\n")
    assert memory_limits.not_limited_reason() is None


def test_a_development_run_says_nothing(cgroups, monkeypatch):
    monkeypatch.setattr(memory_limits.sys, "platform", "linux")
    (memory_limits.PROC / "self").mkdir()
    (memory_limits.PROC / "self" / "cgroup").write_text("0::/system.slice/actions.runner.service\n")
    assert memory_limits.not_limited_reason() is None
