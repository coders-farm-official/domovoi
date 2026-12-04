"""The dev disk load tools (2026-12-03, design-notes DEV-DISK-LOAD.md):
scripts/dev/affected_tests.py and scripts/dev/test-db.{sh,ps1}."""

from __future__ import annotations

import importlib.util
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def _affected():
    spec = importlib.util.spec_from_file_location("affected_tests", REPO / "scripts" / "dev" / "affected_tests.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_a_change_maps_to_the_tests_that_name_it() -> None:
    at = _affected()
    tests, unmatched = at.affected([
        "domovoi/tests/test_machine_slot.py",            # a test: itself
        "web/backend/api/claim_requests.py",              # named by path / module
        "domovoi/db/migrations/V094__search_credits_qualified.sql",
    ])
    assert "domovoi/tests/test_machine_slot.py" in tests
    assert "domovoi/tests/test_claim_approval.py" in tests
    assert "domovoi/tests/test_db_dump_restores.py" in tests
    assert unmatched == []


def test_the_shared_test_setup_is_left_to_ci() -> None:
    at = _affected()
    tests, unmatched = at.affected(["domovoi/tests/conftest.py"])
    assert tests == [] and unmatched == []


def test_keys_cover_path_module_and_import_forms() -> None:
    at = _affected()
    keys = at.keys_for("domovoi/tests/machine_slot.py")
    assert "domovoi.tests.machine_slot" in keys and "from domovoi.tests import machine_slot" in keys
    assert "__init__.py" not in at.keys_for("domovoi/handlers/__init__.py")


def test_the_ram_database_is_throwaway_and_never_on_a_house_port() -> None:
    for name in ("test-db.sh", "test-db.ps1"):
        src = (REPO / "scripts" / "dev" / name).read_text(encoding="utf-8")
        for flag in ("fsync=off", "synchronous_commit=off", "full_page_writes=off",
                     "wal_level=minimal", "max_wal_senders=0", "--tmpfs", "--memory"):
            assert flag in src, (name, flag)
        for port in ("6369", "6370", "6432", "11434"):
            assert port in src, (name, port)        # refused by name
        assert "6436" in src and "migrate" in src
        # The same images as the compose file and CI, by digest.
        assert "postgres:16.15-trixie@sha256:" in src and "flyway/flyway:10.22.0@sha256:" in src
        # Said plainly: its data goes when the container stops.
        assert "THROWN AWAY when the container stops" in src, name
        # `replace` swaps a durable one only while nothing is connected,
        # and names the old volume without removing it (no prune either).
        assert "replace" in src and "pg_stat_activity" in src and "client backend" in src, name
        for line in src.splitlines():
            code = line.strip()
            if code.startswith("#") or "echo" in code or "Write-Output" in code:
                continue
            assert "volume rm" not in code and "prune" not in code, (name, line)


def test_the_bash_ram_database_migrates_under_git_bash_too() -> None:
    """Git Bash rewrote "/flyway/sql" into a Windows path: Flyway saw no
    migrations and "succeeded" with an empty schema. The script stops path
    rewriting and checks that migrations were really applied."""
    src = (REPO / "scripts" / "dev" / "test-db.sh").read_text(encoding="utf-8")
    assert "MSYS_NO_PATHCONV=1" in src and "pwd -W" in src
    assert "SELECT count(*) FROM flyway_schema_history WHERE success" in src


# ─── scripts/dev/leftovers.py ────────────────────────────────────────────


def _leftovers():
    import sys

    spec = importlib.util.spec_from_file_location("leftovers", REPO / "scripts" / "dev" / "leftovers.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["leftovers"] = mod     # @dataclass looks its module up there
    spec.loader.exec_module(mod)
    return mod


def test_a_worker_copy_is_stale_only_when_its_lane_is_gone() -> None:
    lo = _leftovers()
    names = ["domovoi_test", "domovoi_gw0_test", "domovoi8_gw1_test", "postgres", "domovoi_s150_x_gw2_test"]
    assert lo.stale_copies(names) == [("domovoi8_gw1_test", "domovoi8_test"),
                                      ("domovoi_s150_x_gw2_test", "domovoi_s150_x_test")]


def test_pytest_keeps_its_last_three_and_garbage_goes(tmp_path) -> None:
    lo = _leftovers()
    for n in (3, 10, 7, 12, 9):
        (tmp_path / f"pytest-{n}").mkdir()
    (tmp_path / "garbage-abc").mkdir()
    (tmp_path / "pytest-current").mkdir()      # pytest's symlink name: never listed
    old = sorted(p.name for p in lo.old_pytest_dirs(tmp_path))
    assert old == ["garbage-abc", "pytest-3", "pytest-7"]


def _git(cwd, *args) -> str:
    import subprocess

    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True)
    return r.stdout.strip()


def test_only_merged_clean_and_untouched_worktrees_are_listed(tmp_path) -> None:
    import os
    import time

    lo = _leftovers()
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "--allow-empty", "-m", "a")
    for name in ("done", "dirty", "young", "ahead"):
        _git(repo, "worktree", "add", "-q", "-b", f"wt-{name}", str(tmp_path / name), "main")
    (tmp_path / "dirty" / "new.txt").write_text("x", encoding="utf-8")
    _git(tmp_path / "ahead", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
         "commit", "-q", "--allow-empty", "-m", "b")
    now = time.time()
    old = now - 72 * 3600
    for name in ("done", "dirty", "ahead"):
        gd = Path(_git(tmp_path / name, "rev-parse", "--absolute-git-dir"))
        for p in (gd / "index", gd / "HEAD", tmp_path / name):
            if p.exists():
                os.utime(p, (old, old))
    found = lo.find_worktrees(repo, "main", 48, now=now)
    assert [Path(i.what).name for i in found] == ["done"]
    # Removing it is git worktree remove, never forced, then prune.
    assert found[0].remove() == "removed"
    assert not (tmp_path / "done").exists()
    assert (tmp_path / "dirty" / "new.txt").exists()


def test_remove_without_a_terminal_removes_nothing(monkeypatch, capsys) -> None:
    lo = _leftovers()
    gone: list[str] = []
    item = lo.Item("pytest temp", "/tmp/x", "old", lambda: gone.append("x") or "removed")
    for name in ("find_worktrees", "find_containers", "find_db_copies", "find_pytest_dirs"):
        monkeypatch.setattr(lo, name, (lambda *a, **k: [item]) if name == "find_pytest_dirs" else (lambda *a, **k: []))

    class NoTty:
        def isatty(self) -> bool:
            return False

    monkeypatch.setattr(lo.sys, "stdin", NoTty())
    assert lo.main(["--remove"]) == 0
    assert gone == [] and "nothing was removed" in capsys.readouterr().out


def test_our_dev_containers_carry_the_label_leftovers_looks_for() -> None:
    lo = _leftovers()
    for name in ("test-db.sh", "test-db.ps1"):
        assert f"--label {lo.DEV_LABEL}=test-db" in (REPO / "scripts" / "dev" / name).read_text(encoding="utf-8")
