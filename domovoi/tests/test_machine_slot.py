"""The machine-wide test slot, low priority and quiet git (dev disk load,
2026-12-03; domovoi/tests/machine_slot.py)."""

from __future__ import annotations

import subprocess
import sys
import time

from domovoi.tests import machine_slot as ms


def test_quiet_git_is_added_once_after_what_is_there() -> None:
    env = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "user.name", "GIT_CONFIG_VALUE_0": "alex"}
    ms.quiet_git_env(env)
    ms.quiet_git_env(env)
    n = int(env["GIT_CONFIG_COUNT"])
    pairs = {env[f"GIT_CONFIG_KEY_{i}"]: env[f"GIT_CONFIG_VALUE_{i}"] for i in range(n)}
    assert n == 1 + len(ms.QUIET_GIT)
    assert pairs["user.name"] == "alex" and pairs["core.fsync"] == "none" and pairs["gc.auto"] == "0"


def test_this_run_has_quiet_git() -> None:
    """The conftest set it for every git a test starts."""
    out = subprocess.run(["git", "config", "--get", "gc.auto"], capture_output=True, text=True)
    assert out.stdout.strip() == "0"


def test_the_disk_line_speaks_above_two_workers() -> None:
    assert ms.disk_line(None) is None and ms.disk_line(2) is None
    line = ms.disk_line(6)
    assert line and "-n 2" in line and "-n 4" in line


def test_the_slot_is_opt_in_and_never_in_ci_or_inside_a_run(monkeypatch) -> None:
    """Owner, 2026-12-03: off by default; DOMOVOI_TEST_SLOT=on asks for it."""
    for k in ("CI", ms.HELD_ENV, ms.SLOT_ENV):
        monkeypatch.delenv(k, raising=False)
    assert not ms.slot_wanted()
    monkeypatch.setenv(ms.SLOT_ENV, "on")
    assert ms.slot_wanted()
    monkeypatch.setenv("CI", "true")
    assert not ms.slot_wanted()
    monkeypatch.delenv("CI")
    monkeypatch.setenv(ms.HELD_ENV, "123")
    assert not ms.slot_wanted()
    monkeypatch.delenv(ms.HELD_ENV)
    monkeypatch.setenv(ms.SLOT_ENV, "off")
    assert not ms.slot_wanted()
    monkeypatch.setenv(ms.FULL_PRIORITY_ENV, "1")
    assert ms.lower_priority() is False


_HOLDER = r"""
import os, sys, time
sys.path.insert(0, sys.argv[1])
for k in ("CI", "DOMOVOI_TEST_SLOT_HELD"):
    os.environ.pop(k, None)
os.environ["DOMOVOI_TEST_SLOT"] = "on"
from domovoi.tests import machine_slot as ms
assert ms.take_slot()
print("held", flush=True)
time.sleep(60)
"""


def test_a_second_run_waits_until_the_holder_is_gone(tmp_path, monkeypatch) -> None:
    """A real second process holds the slot: this one can't lock it, and
    can the moment that process dies (no stale lock left behind)."""
    from pathlib import Path

    repo = str(Path(ms.__file__).resolve().parents[2])
    env_key = "LOCALAPPDATA" if sys.platform == "win32" else "XDG_RUNTIME_DIR"
    monkeypatch.setenv(env_key, str(tmp_path))
    import os

    holder = subprocess.Popen([sys.executable, "-c", _HOLDER, repo], stdout=subprocess.PIPE, text=True,
                              env={**os.environ, env_key: str(tmp_path)})
    try:
        assert holder.stdout.readline().strip() == "held"
        assert "pid" in (ms.slot_dir() / "test-slot.info").read_text(encoding="utf-8")
        with open(ms.slot_dir() / "test-slot.lock", "a+", encoding="utf-8") as fh:
            assert ms._try_lock(fh) is False
            holder.kill()
            holder.wait(timeout=30)
            deadline = time.monotonic() + 10
            got = False
            while time.monotonic() < deadline and not got:
                got = ms._try_lock(fh)
                time.sleep(0.2)
            assert got
    finally:
        if holder.poll() is None:
            holder.kill()
