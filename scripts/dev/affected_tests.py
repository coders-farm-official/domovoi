#!/usr/bin/env python3
"""Which test files a change touches (dev disk load, 2026-12-03:
design-notes DEV-DISK-LOAD.md item 6).

Run what your change touches locally and leave the full suite to CI:

    python scripts/dev/affected_tests.py                 # changes since origin/main, working tree included
    python scripts/dev/affected_tests.py --base main     # against another base
    python scripts/dev/affected_tests.py path/a.py ...   # for these paths instead
    pytest -n 2 $(python scripts/dev/affected_tests.py)  # run them

How a changed path maps to tests (domovoi/tests/, satellite/tests/):

* a test file: itself;
* any other file: every test file that names it, by its path from the
  repo root, its dotted module (``domovoi.handlers.timer``, for Python),
  or its file name (``home.jsx``, ``V094__search_credits_qualified.sql``);
* a migration also: the dump-and-restore test.

It searches only the repo's own test folders (``git grep``), never data
folders. A change it finds no test for is listed on stderr, so you know CI
is what checks it.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
TEST_DIRS = ("domovoi/tests", "satellite/tests")
ALWAYS = {
    "domovoi/db/migrations/": ["domovoi/tests/test_db_dump_restores.py"],
}
#: The test setup every test runs under: a change there is the full suite's
#: to check (CI), not a list of hundreds of files.
EVERY_TEST = {
    "conftest.py",
    "domovoi/tests/conftest.py",
    "domovoi/tests/xdist_db.py",
    "domovoi/tests/machine_slot.py",
    "satellite/tests/conftest.py",
}


def _git(*args: str) -> list[str]:
    r = subprocess.run(["git", *args], cwd=REPO, capture_output=True, text=True)
    if r.returncode not in (0, 1):  # 1: git grep found nothing
        raise SystemExit(r.stderr.strip() or f"git {' '.join(args)} failed")
    return [line.strip() for line in r.stdout.splitlines() if line.strip()]


def changed_paths(base: str) -> list[str]:
    """Committed since the merge base with ``base``, staged, unstaged and new files."""
    paths = set(_git("diff", "--name-only", f"{base}...HEAD"))
    paths |= set(_git("diff", "--name-only", "HEAD"))
    paths |= set(_git("ls-files", "--others", "--exclude-standard"))
    return sorted(p for p in paths if (REPO / p).exists())


def is_test_file(path: str) -> bool:
    p = Path(path)
    return path.startswith(TEST_DIRS) and p.suffix == ".py" and p.name.startswith("test_")


def keys_for(path: str) -> list[str]:
    """What a test would write to name this file."""
    p = Path(path)
    keys = [path, p.name]
    if p.suffix == ".py":
        dotted = ".".join(p.with_suffix("").parts)
        if dotted.endswith(".__init__"):
            dotted = dotted[: -len(".__init__")]
        keys.append(dotted)
        parent, _, stem = dotted.rpartition(".")
        if parent:
            keys.append(f"from {parent} import {stem}")
    # A bare name like "main.py" or "README.md" names half the repo: only
    # the path and the dotted module count for it.
    if p.name in {"__init__.py", "main.py", "README.md", "conftest.py", "index.html"}:
        keys = [k for k in keys if k != p.name]
    return keys


def tests_naming(key: str) -> set[str]:
    return set(_git("grep", "-l", "-F", "-e", key, "--", *TEST_DIRS))


def affected(paths: list[str]) -> tuple[list[str], list[str]]:
    """(test files to run, changed paths no test names)."""
    found: set[str] = set()
    unmatched: list[str] = []
    for path in paths:
        if path in EVERY_TEST:
            print(f"{path}: every test runs under it; CI runs them all", file=sys.stderr)
            if path == "domovoi/tests/machine_slot.py":
                found.add("domovoi/tests/test_machine_slot.py")
            continue
        if is_test_file(path):
            found.add(path)
            continue
        hits: set[str] = set()
        for key in keys_for(path):
            hits |= tests_naming(key)
        for prefix, extra in ALWAYS.items():
            if path.startswith(prefix):
                hits |= set(extra)
        hits = {h for h in hits if is_test_file(h)}
        if hits:
            found |= hits
        else:
            unmatched.append(path)
    return sorted(found), unmatched


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("paths", nargs="*", help="paths to map (default: what changed since --base)")
    ap.add_argument("--base", default="origin/main", help="the branch to compare with (default origin/main)")
    args = ap.parse_args(argv)
    paths = args.paths or changed_paths(args.base)
    tests, unmatched = affected(paths)
    for t in tests:
        print(t)
    if unmatched:
        print(f"no test names these ({len(unmatched)}); CI checks them: " + ", ".join(unmatched), file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
