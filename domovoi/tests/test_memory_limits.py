"""The memory limits (scripts/linux/memory-limits.sh) and what the house says
when they bite (domovoi/memory_limits.py, the house check).

The installers running the script is the bash harnesses' part
(scripts/linux/tests, the memory_limits_* cases). Whether the kernel really
ends the right process needs a real small computer.
"""

from __future__ import annotations

import os
import subprocess
import time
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


def _run(action: str, units: Path, proc: Path, url: str = "") -> str:
    env = units.parent / "env"
    env.write_text(f"OLLAMA_URL={url}\n" if url else "", encoding="utf-8", newline="\n")
    return _script(action, units, proc, env)


def _script(action: str, units: Path, proc: Path, env: Path, code: int = 0) -> str:
    out = subprocess.run([BASH, SCRIPT.as_posix(), action, "--units", units.as_posix(), "--proc", proc.as_posix(),
                          "--cgroup", (units.parent / "cgroup").as_posix(),
                          "--state", (units.parent / "state").as_posix(), "--env-file", env.as_posix()],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == code, out.stdout + out.stderr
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


# No limit from a size too small or unreadable to set one from.
@requires_bash
@pytest.mark.parametrize(("meminfo", "limit"), [
    (None, None),
    ("", None),
    ("MemTotal: lots\n", None),
    ("MemTotal:       0 kB\n", None),
    (f"MemTotal:       {2999 * 1024} kB\n", None),
    (f"MemTotal:       {3000 * 1024} kB\n", "MemoryMax=2250M"),
    (f"MemTotal:       {3800 * 1024} kB\n", "MemoryMax=2850M"),
])
def test_odd_memory_sizes(tmp_path, meminfo, limit):
    units, proc = _box(tmp_path, 8000)
    if meminfo is None:
        (proc / "meminfo").unlink()
    else:
        (proc / "meminfo").write_text(meminfo, newline="\n")
    text = _run("render", units, proc)
    if limit is None:
        assert "MemoryMax=" not in text and "Slice=domovoi.slice" in text
    else:
        assert f"\n{limit}\n" in text


def _shim(tmp_path, monkeypatch, name: str, body: str) -> None:
    """A stand-in for a program the script runs, first on PATH."""
    shims = tmp_path / "bin"
    shims.mkdir(exist_ok=True)
    (shims / name).write_text(f"#!/bin/sh\n{body}\n", newline="\n")
    (shims / name).chmod(0o755)
    if str(shims) not in os.environ["PATH"]:
        monkeypatch.setenv("PATH", f"{shims}{os.pathsep}{os.environ['PATH']}")


@pytest.fixture
def systemd(tmp_path, monkeypatch):
    """A systemctl that reloads and calls every limit unlimited."""
    _shim(tmp_path, monkeypatch, "systemctl", '[ "$1" != show ] || echo infinity')


def _scores(text: str) -> dict[str, int]:
    scores: dict[str, int] = {}
    name = ""
    for line in text.splitlines():
        if line.startswith(("# domovoi-", "# ollama")):
            name = line[2:].split(".")[0]
        elif line.startswith("OOMScoreAdjust="):
            scores[name] = int(line.split("=")[1])
    return scores


@requires_bash
@pytest.mark.parametrize("url", ["", "http://localhost:11434", "http://127.0.0.1:11434/", "http://[::1]:11434",
                                 "127.0.0.1", "HTTP://LocalHost:11434"])
def test_the_ollama_domovoi_uses_is_ended_first(tmp_path, url):
    units, proc = _box(tmp_path, 15900)
    scores = _scores(_run("render", units, proc, url))
    assert 0 < scores["domovoi-web"] < scores["domovoi-core"] < scores["ollama"]


@requires_bash
@pytest.mark.parametrize("url", ["http://192.0.2.7:11434", "https://[2001:db8::2]"])
def test_an_ollama_on_another_computer_leaves_the_local_one_alone(tmp_path, url):
    units, proc = _box(tmp_path, 15900)
    text = _run("render", units, proc, url)
    assert "ollama.service.d" not in text and _scores(text)["domovoi-core"] == 300


@requires_bash
@pytest.mark.parametrize(("unit", "url"), [
    (False, ""),                              # run some other way, no such unit
    (True, "http://localhost:11500"),         # another instance, another port
    (True, "http://localhost"),               # port 80
])
def test_beside_an_ollama_it_cannot_rank_the_core_is_not_first(tmp_path, unit, url):
    units, proc = _box(tmp_path, 15900, ollama=unit)
    text = _run("render", units, proc, url)
    scores = _scores(text)
    assert "ollama.service.d" not in text and scores["domovoi-core"] == 0 and scores["domovoi-web"] == 0


# A name is looked up (house.lan can be this computer).
@requires_bash
@pytest.mark.parametrize(("address", "ours", "core"), [
    ("127.0.1.1", True, 300),      # this computer under another name
    ("192.0.2.7", False, 300),     # another computer
    (None, False, 0),              # doesn't resolve: the core is not first
])
def test_a_named_ollama(tmp_path, monkeypatch, address, ours, core):
    units, proc = _box(tmp_path, 15900)
    shims = tmp_path / "bin"
    shims.mkdir()
    answer = f'echo "{address} STREAM house.lan"' if address else "exit 2"
    (shims / "getent").write_text(f"#!/bin/sh\n{answer}\n", newline="\n")
    (shims / "getent").chmod(0o755)
    monkeypatch.setenv("PATH", f"{shims}{os.pathsep}{os.environ['PATH']}")
    text = _run("render", units, proc, "http://house.lan:11434")
    assert ("ollama.service.d" in text) is ours and _scores(text)["domovoi-core"] == core


@requires_bash
def test_a_distro_ollama_unit_is_not_touched(tmp_path):
    units, proc = _box(tmp_path, 15900, ollama=False)
    (units / "ollama.service").write_text("[Service]\nExecStart=/usr/bin/ollama serve\n", newline="\n")
    text = _run("render", units, proc)
    assert "ollama.service.d" not in text and _scores(text)["domovoi-core"] == 0


@requires_bash
def test_apply_and_remove_take_full_effect(tmp_path, monkeypatch):
    units, proc = _box(tmp_path, 15900)
    live = tmp_path / "cgroup" / "domovoi.slice"
    live.mkdir(parents=True)
    for name in ("memory.max", "memory.swap.max"):
        (live / name).write_text("1000\n", newline="\n")
    shims = tmp_path / "bin"
    shims.mkdir()
    log, answer = tmp_path / "systemctl.log", tmp_path / "limit"
    answer.write_text("infinity\n", newline="\n")
    (shims / "systemctl").write_text(
        f'#!/bin/sh\necho "$*" >>"{log.as_posix()}"\n[ "$1" != show ] || cat "{answer.as_posix()}"\n', newline="\n")
    (shims / "systemctl").chmod(0o755)
    monkeypatch.setenv("PATH", f"{shims}{os.pathsep}{os.environ['PATH']}")
    # An empty slice file (a power cut) is written again.
    (units / "domovoi.slice").write_text("", newline="\n")
    assert _run("apply", units, proc).strip() == "installed"
    assert "MemoryMax=" in (units / "domovoi.slice").read_text()
    assert _run("apply", units, proc).strip() == "in place"
    # The address moves to another computer: the drop-in goes, Ollama restarts.
    log.write_text("")
    assert _run("apply", units, proc, "http://192.0.2.7:11434").strip() == "installed"
    assert not (units / "ollama.service.d").exists()
    assert "try-restart ollama.service" in log.read_text()
    _run("apply", units, proc)
    log.write_text("")
    assert _run("remove", units, proc).strip() == "removed"
    assert "daemon-reload" in log.read_text() and "try-restart ollama.service" in log.read_text()
    assert (live / "memory.max").read_text() == "max\n" and (live / "memory.swap.max").read_text() == "max\n"
    # A limit systemd still reports (the household's: a drop-in or
    # set-property) is left in force.
    _run("apply", units, proc)
    answer.write_text("12884901888\n", newline="\n")
    (live / "memory.max").write_text("1000\n", newline="\n")
    _run("remove", units, proc)
    assert (live / "memory.max").read_text() == "1000\n"
    # A remove cut short (files gone, limit still there) is finished.
    answer.write_text("infinity\n", newline="\n")
    log.write_text("")
    assert _run("remove", units, proc).strip() == "in place"
    assert "daemon-reload" in log.read_text()
    assert (live / "memory.max").read_text() == "max\n"
    # A VM gets no limit: apply lifts one left on the live slice.
    (live / "memory.max").write_text("1000\n", newline="\n")
    (proc / "sys" / "kernel" / "osrelease").write_text("6.6-microsoft-standard-WSL2\n", newline="\n")
    assert _run("apply", units, proc).strip() == "installed"
    assert (live / "memory.max").read_text() == "max\n"


@requires_bash
@pytest.mark.parametrize("line", [
    "OLLAMA_URL=http://192.0.2.7:11434  # the big box",
    "OLLAMA_URL=http://192.0.2.7:11434   ",
    "export OLLAMA_URL=http://192.0.2.7:11434",
    'OLLAMA_URL="http://192.0.2.7:11434" # quoted',
    "ollama_url = 'http://192.0.2.7:11434'",
    "OLLAMA_URL=http://localhost:11434\r\nOLLAMA_URL=http://192.0.2.7:11434\r",
])
def test_the_address_is_read_one_way(tmp_path, systemd, line):
    units, proc = _box(tmp_path, 15900)
    env = tmp_path / "env"
    env.write_bytes(line.encode() + b"\n")
    _script("apply", units, proc, env)
    assert (tmp_path / "state" / "ollama").read_text() == "remote\n"


# What the service user writes there never holds up root's run, and a line
# inside another value is not the address.
@requires_bash
def test_a_long_line_and_a_value_over_several_lines(tmp_path, systemd):
    units, proc = _box(tmp_path, 15900)
    env = tmp_path / "env"
    env.write_text("OLLAMA_URL=http://localhost:11434\n"
                   'NOTE="first line\nOLLAMA_URL=http://192.0.2.7:11434\nlast"\n'
                   "OLLAMA_URL=x" + " " * 60000 + "\n", encoding="utf-8", newline="\n")
    # Nothing here is certain: recorded so, and nothing of Ollama's touched.
    started = time.monotonic()
    _script("apply", units, proc, env)
    assert time.monotonic() - started < 30
    assert (tmp_path / "state" / "ollama").read_text() == "unknown\n"


# The reviewer's input: many lines just under the old cap.
@requires_bash
@pytest.mark.parametrize("spaces", [2030, 480])
def test_many_long_address_lines_are_quick(tmp_path, spaces):
    env = tmp_path / "env"
    env.write_text(("OLLAMA_URL=x" + " " * spaces + "\n") * 32, newline="\n")
    # The reader alone, inside one bash, so a slow CI machine's process
    # starts aren't counted.
    out = _read_url(env, 'start=${EPOCHREALTIME/./}; read_url >/dev/null; rc=$?; '
                         'echo "$rc $(( ${EPOCHREALTIME/./} - start ))"')
    status, micros = out.split()
    assert int(micros) < 900_000, f"{int(micros) / 1e6:.2f} s"
    assert status == ("2" if spaces > 500 else "0")


def _read_url(env: Path, then: str) -> str:
    """``then`` run in a bash that has the script's read_url for ``env``."""
    text = SCRIPT.read_text(encoding="utf-8")
    function = text[text.index("read_url() {"):text.index("# Is ADDRESS one of")]
    harness = env.parent / "read.sh"
    harness.write_text(f'set -u\nENV_FILE="{env.as_posix()}" SVC_USER=""\n{function}\n{then}\n',
                       encoding="utf-8", newline="\n")
    out = subprocess.run([BASH, harness.as_posix()], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stdout + out.stderr
    return out.stdout


# The script answers as the core's parser does, or says it can't ("unsure").
@requires_bash
@pytest.mark.parametrize(("text", "certain"), [
    ("OLLAMA_URL=http://192.0.2.7:11434\n", True),
    ("export OLLAMA_URL = http://192.0.2.7:11434   # the big box\n", True),
    ('OLLAMA_URL="http://192.0.2.7:11434" # quoted\n', True),
    ("ollama_url='http://192.0.2.7:11434'\n", True),
    ("OLLAMA_URL=http://a:1\r\nOLLAMA_URL=http://b:2\r\n", True),
    ("# OLLAMA_URL=http://a:1\n\nOTHER=\"say \\\"hi\\\"\"\nOLLAMA_URL=http://b:2#frag\n", True),
    ("OTHER=1\n", True),
    ("\ufeff# saved by an editor\nOLLAMA_URL=http://b:2\n", True),
    ("LONG=" + "k" * 3000 + "\nOLLAMA_URL=http://b:2\n", True),
    ('A="abc\nOLLAMA_URL=http://192.0.2.7:11434\n', False),
    ('A="first\nOLLAMA_URL=http://192.0.2.7:11434\nlast"\n', False),
    ('A="a \\"b\\"\nOLLAMA_URL=http://c:3\n"\n', False),
    ("OLLAMA_URL=http://${BOX}:11434\n", False),
    ("OLLAMA_URL=http://a:1\nollama_url=http://b:2\n", False),
    ("OLLAMA_URL=http://a:1\rOLLAMA_URL=http://b:2\r", False),
    ("junk without a value\nOLLAMA_URL=http://b:2\n", False),
])
def test_the_reader_agrees_with_python_dotenv(tmp_path, text, certain):
    from dotenv import dotenv_values

    env = tmp_path / "env"
    env.write_bytes(text.encode())
    status, _, value = _read_url(env, 'out=$(read_url); echo "$?"; printf %s "$out"').partition("\n")
    if not certain:
        assert status == "2"
        return
    core = {k.upper(): v for k, v in dotenv_values(env).items()}.get("OLLAMA_URL") or ""
    assert (status, value) == ("0", core)


# A house's own .env is never the unsure kind: the shipped example, and what
# the dashboard's writer makes of awkward values.
@requires_bash
def test_the_files_domovoi_writes_are_read_for_certain(tmp_path):
    from domovoi import config_env_writer

    env = tmp_path / "env"
    env.write_bytes((REPO / "domovoi" / ".env.example").read_bytes())
    config_env_writer.write_env_values({
        "OLLAMA_URL": "http://192.0.2.7:11434", "MUSIC_DIR": "C:\\Users\\a b\\Music",
        "ASSISTANT_NAME": "it's \"Dom\" # one", "EMPTY_ONE": ""}, env)
    status, _, value = _read_url(env, 'out=$(read_url); echo "$?"; printf %s "$out"').partition("\n")
    assert (status, value) == ("0", "http://192.0.2.7:11434"), env.read_text(encoding="utf-8")


@requires_bash
def test_a_file_it_cannot_read_for_certain_touches_nothing_of_ollamas(tmp_path, systemd):
    units, proc = _box(tmp_path, 15900)
    _run("apply", units, proc)
    env = tmp_path / "env"
    env.write_text('A="abc\nOLLAMA_URL=http://192.0.2.7:11434\n', newline="\n")
    _script("apply", units, proc, env)
    assert (tmp_path / "state" / "ollama").read_text() == "unknown\n"
    assert (units / "ollama.service.d").exists()


@requires_bash
def test_the_address_is_never_run(tmp_path, systemd):
    units, proc = _box(tmp_path, 15900)
    marker = (tmp_path / "ran").as_posix()
    env = tmp_path / "env"
    env.write_text(f"OLLAMA_URL=$(touch {marker})`touch {marker}`\nX=$(touch {marker})\n", newline="\n")
    _script("apply", units, proc, env)
    assert not (tmp_path / "ran").exists()


def _getent(tmp_path, monkeypatch, body: str) -> None:
    _shim(tmp_path, monkeypatch, "getent", body)


# A lookup that fails or hangs changes nothing that was applied.
@requires_bash
@pytest.mark.parametrize("failing", ["exit 2", "sleep 60"])
def test_a_failed_lookup_keeps_what_was_applied(tmp_path, systemd, monkeypatch, failing):
    units, proc = _box(tmp_path, 15900)
    url, record = "http://house.lan:11434", tmp_path / "state" / "ollama"
    _getent(tmp_path, monkeypatch, 'echo "127.0.1.1 STREAM house.lan"')
    _run("apply", units, proc, url)
    assert record.read_text() == "own\n"
    _getent(tmp_path, monkeypatch, failing)
    started = time.monotonic()
    assert _run("apply", units, proc, url).strip() == "in place"
    assert time.monotonic() - started < 30
    assert record.read_text() == "own\n" and (units / "ollama.service.d").exists()


@requires_bash
def test_a_failed_first_lookup_touches_nothing_of_ollamas(tmp_path, systemd, monkeypatch):
    units, proc = _box(tmp_path, 15900)
    _getent(tmp_path, monkeypatch, "exit 2")
    _run("apply", units, proc, "http://house.lan:11434")
    assert (tmp_path / "state" / "ollama").read_text() == "unknown\n"
    assert not (units / "ollama.service.d").exists()
    # A drop-in from before there was a record counts as what was applied.
    (tmp_path / "state" / "ollama").unlink()
    _run("apply", units, proc)
    (tmp_path / "state" / "ollama").unlink()
    _run("apply", units, proc, "http://house.lan:11434")
    assert (tmp_path / "state" / "ollama").read_text() == "own\n"


@requires_bash
def test_a_file_that_cannot_be_written_or_removed_is_said(tmp_path, systemd):
    units, proc = _box(tmp_path, 15900)
    (units / "domovoi.slice").mkdir()          # in the way of the write
    (units / "domovoi.slice" / "x").write_text("x")
    env = tmp_path / "env"
    assert "could not be written" in _script("apply", units, proc, env, code=3)
    assert "could not be removed" in _script("remove", units, proc, env, code=3)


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
    monkeypatch.setattr(memory_limits, "STATE_DIR", tmp_path / "record")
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


def test_health_goes_by_the_scripts_record(cgroups):
    root = memory_limits.CGROUP_ROOT
    (root / "domovoi.slice" / "ollama.service" / "memory.events").unlink()
    (root / "system.slice" / "ollama.service").mkdir(parents=True)
    (root / "system.slice" / "ollama.service" / "memory.events").write_text("oom_kill 1\n")
    memory_limits.STATE_DIR.mkdir()
    for kind in ("", "remote", "unknown"):
        (memory_limits.STATE_DIR / "ollama").write_text(kind)
        assert memory_limits.observe(now=NOW) is None
        assert (memory_limits.lookup_note() is not None) is (kind == "unknown")
    (memory_limits.STATE_DIR / "ollama").write_text("own\n")
    assert memory_limits.observe(now=NOW) == {"at": NOW, "ai": True}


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
    (proc / "self" / "cgroup").write_text("0::/system.slice/domovoi-core.service\n")
    assert "isn't limited" in memory_limits.not_limited_reason()
    (proc / "self" / "cgroup").write_text("0::/domovoi.slice/domovoi-core.service\n")
    (etc / "domovoi.slice").write_text("[Slice]\nMemoryMax=5000M\n")
    # The old layout (v1): its own file.
    assert "can't limit" in memory_limits.not_limited_reason()
    (root / "memory" / "domovoi.slice").mkdir(parents=True)
    (root / "memory" / "domovoi.slice" / "memory.limit_in_bytes").write_text("5242880000\n")
    assert memory_limits.not_limited_reason() is None
    (root / "cgroup.controllers").write_text("memory\n")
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


@requires_bash
@pytest.mark.parametrize(("url", "kind"), [("", "own"), ("http://192.0.2.7:11434", "remote")])
def test_another_model_servers_settings_change_nothing_here(tmp_path, url, kind):
    """The llm_* lines a save writes to .env (domovoi/llm_endpoint.py) leave
    the file readable, and OLLAMA_URL alone still says which Ollama."""
    from domovoi.config_env_writer import write_env_values

    units, proc = _box(tmp_path, 15900)
    env = tmp_path / "env"
    env.write_text(f"OLLAMA_URL={url}\n" if url else "", encoding="utf-8", newline="\n")
    write_env_values({
        "llm_kind": "openai", "llm_openai_url": "https://models.example.com", "llm_api_key": "sk-a/b+c=",
        "llm_openai_model": "C:\\models\\my model.gguf", "llm_plain_http_ok": "",
    }, env_path=env)
    assert ("# ollama.service.d/" in _script("render", units, proc, env)) == (kind == "own")
