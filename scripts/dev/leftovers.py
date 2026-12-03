#!/usr/bin/env python3
"""What development left behind on this machine, and removing it with your
yes, one item at a time (owner, 2026-12-03: "don't leave things behind").

    python scripts/dev/leftovers.py            # report only
    python scripts/dev/leftovers.py --remove   # ask about each item, remove on "y"
    scripts/dev/leftovers.sh / .\\scripts\\dev\\leftovers.ps1   # the same

Run it when you start a session and when you finish one. It looks for:

* **Worktrees** of this repository that are done: their HEAD is already
  in origin/main, `git status` is clean, and nothing in them changed for
  48 hours (``--min-age-hours``). Removed with ``git worktree remove``,
  never forced: one with changes is refused and stays. Then
  ``git worktree prune``.
* **Containers our dev scripts made** that are no longer running
  (label ``org.domovoi.dev``: scripts/dev/test-db, one-off builds).
* **Per-worker test database copies** (``<lane>_gw<N>_test``,
  domovoi/tests/xdist_db.py) whose lane database is gone, on the server
  ``TEST_DATABASE_URL`` names (``--database-url``).
* **Old pytest temp folders**: pytest keeps the last 3 runs' basetemp and
  can leave ``garbage-*`` folders behind on Windows; anything past the
  newest 3 is listed.

Nothing is removed without a "y" for that item, and a run without a
terminal to ask on only reports. The live house is never looked at: no
container, database or folder it uses matches any of the above.
"""

from __future__ import annotations

import argparse
import getpass
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

REPO = Path(__file__).resolve().parents[2]
DEV_LABEL = "org.domovoi.dev"
PYTEST_KEEP = 3
_GW_RE = re.compile(r"^(?P<stem>.+)_gw\d+_test\Z")


@dataclass
class Item:
    kind: str
    what: str
    why: str
    remove: Callable[[], str] = field(repr=False)


def _run(args: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True)


# ─── worktrees ───────────────────────────────────────────────────────────


def _worktrees(repo: Path) -> list[tuple[Path, str]]:
    """(path, HEAD) for every linked worktree (not the main checkout)."""
    out = _run(["git", "worktree", "list", "--porcelain"], cwd=repo)
    if out.returncode != 0:
        return []
    found, path, head, first = [], None, "", True
    for line in out.stdout.splitlines() + [""]:
        if line.startswith("worktree "):
            path = Path(line[len("worktree "):])
        elif line.startswith("HEAD "):
            head = line[len("HEAD "):]
        elif not line.strip():
            if path is not None and not first:
                found.append((path, head))
            if path is not None:
                first = False
            path, head = None, ""
    return found


def _newest_change(path: Path, git_dir: Path | None) -> float:
    """When anything in the worktree last changed: its index and HEAD (in
    its git dir), and the top of the tree."""
    stamps = []
    for p in ([git_dir / "index", git_dir / "HEAD"] if git_dir else []) + [path]:
        try:
            stamps.append(p.stat().st_mtime)
        except OSError:
            pass
    return max(stamps) if stamps else time.time()


def _git_dir(path: Path) -> Path | None:
    out = _run(["git", "rev-parse", "--absolute-git-dir"], cwd=path)
    return Path(out.stdout.strip()) if out.returncode == 0 and out.stdout.strip() else None


def _remove_worktree(repo: Path, path: Path) -> str:
    r = _run(["git", "worktree", "remove", str(path)], cwd=repo)
    if r.returncode != 0 and sys.platform == "win32" and "too long" in (r.stderr or "").lower():
        r = _run(["git", "-c", "core.longpaths=true", "worktree", "remove", str(path)], cwd=repo)
    _run(["git", "worktree", "prune"], cwd=repo)
    return "removed" if r.returncode == 0 else f"left: {r.stderr.strip() or r.stdout.strip()}"


def find_worktrees(repo: Path, base: str, min_age_hours: float, now: float | None = None) -> list[Item]:
    now = time.time() if now is None else now
    here = Path.cwd().resolve()
    items: list[Item] = []
    for path, head in _worktrees(repo):
        if not path.exists():
            continue
        try:
            if here == path.resolve() or path.resolve() in here.parents:
                continue   # never the one you're standing in
        except OSError:
            continue
        if not head or _run(["git", "merge-base", "--is-ancestor", head, base], cwd=repo).returncode != 0:
            continue
        status = _run(["git", "status", "--porcelain"], cwd=path)
        if status.returncode != 0 or status.stdout.strip():
            continue
        age_h = (now - _newest_change(path, _git_dir(path))) / 3600
        if age_h < min_age_hours:
            continue
        items.append(Item("worktree", str(path), f"in {base}, clean, untouched {age_h:.0f} h",
                          lambda p=path: _remove_worktree(repo, p)))
    return items


# ─── containers ──────────────────────────────────────────────────────────


def find_containers() -> list[Item]:
    docker = shutil.which("docker")
    if not docker:
        return []
    out = _run([docker, "ps", "-a", "--filter", f"label={DEV_LABEL}",
                "--filter", "status=exited", "--filter", "status=created", "--filter", "status=dead",
                "--format", "{{.Names}}\t{{.Status}}"])
    if out.returncode != 0:
        return []
    items = []
    for line in out.stdout.splitlines():
        name, _, state = line.partition("\t")
        if name:
            items.append(Item("container", name, state or "not running",
                              lambda n=name: "removed" if _run([docker, "rm", n]).returncode == 0 else "left"))
    return items


# ─── per-worker test database copies ─────────────────────────────────────


def stale_copies(names: list[str]) -> list[tuple[str, str]]:
    """(copy, its lane) for each ``<stem>_gw<N>_test`` whose lane
    ``<stem>_test`` isn't among ``names``."""
    have = set(names)
    out = []
    for n in names:
        m = _GW_RE.match(n)
        if m and f"{m.group('stem')}_test" not in have:
            out.append((n, f"{m.group('stem')}_test"))
    return out


def find_db_copies(url: str | None) -> list[Item]:
    if not url:
        return []
    try:
        import asyncio

        import asyncpg
        from sqlalchemy.engine import make_url
    except ImportError:
        return []
    u = make_url(url)
    kw = dict(user=u.username, password=u.password, host=u.host or "127.0.0.1", port=u.port or 5432,
              database="postgres", timeout=5)

    async def names() -> list[str]:
        c = await asyncpg.connect(**kw)
        try:
            return [r[0] for r in await c.fetch("SELECT datname FROM pg_database")]
        finally:
            await c.close()

    async def drop(name: str) -> str:
        c = await asyncpg.connect(**kw)
        try:
            await c.execute(f'DROP DATABASE "{name}"')   # never WITH (FORCE): one in use stays
            return "dropped"
        except Exception as e:  # noqa: BLE001
            return f"left: {e}"
        finally:
            await c.close()

    try:
        found = asyncio.run(names())
    except Exception:  # noqa: BLE001 — no server: nothing to report
        return []
    return [Item("test db copy", n, f"its lane {lane} is gone", lambda n=n: asyncio.run(drop(n)))
            for n, lane in stale_copies(found)]


# ─── pytest temp folders ─────────────────────────────────────────────────


def _rmtree(path: Path) -> str:
    def unlock(func, p, _exc):
        os.chmod(p, stat.S_IWRITE)
        func(p)

    target = str(path)
    if sys.platform == "win32" and not target.startswith("\\\\?\\"):
        target = "\\\\?\\" + os.path.abspath(target)   # past MAX_PATH
    try:
        shutil.rmtree(target, onerror=unlock)
        return "removed"
    except OSError as e:
        return f"left: {e}"


def old_pytest_dirs(root: Path, keep: int = PYTEST_KEEP) -> list[Path]:
    """Past the newest ``keep`` ``pytest-N`` folders, and every ``garbage-*``."""
    if not root.is_dir():
        return []
    runs = sorted((p for p in root.iterdir() if p.is_dir() and re.fullmatch(r"pytest-\d+", p.name)),
                  key=lambda p: int(p.name.split("-")[1]))
    garbage = [p for p in root.iterdir() if p.is_dir() and p.name.startswith("garbage-")]
    return runs[:-keep] + garbage if keep else runs + garbage


def find_pytest_dirs() -> list[Item]:
    try:
        user = getpass.getuser()
    except Exception:  # noqa: BLE001
        return []
    root = Path(tempfile.gettempdir()) / f"pytest-of-{user}"
    return [Item("pytest temp", str(p), "older than pytest's last 3 runs" if p.name.startswith("pytest-")
                 else "left by a run that couldn't delete it", lambda p=p: _rmtree(p))
            for p in old_pytest_dirs(root)]


# ─── main ────────────────────────────────────────────────────────────────


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--remove", action="store_true", help="ask about each item and remove it on a 'y'")
    ap.add_argument("--base", default="origin/main", help="a worktree is done once its HEAD is in this (origin/main)")
    ap.add_argument("--min-age-hours", type=float, default=48.0, help="untouched this long (48)")
    ap.add_argument("--database-url", default=os.environ.get("TEST_DATABASE_URL"),
                    help="the test Postgres to look at (default TEST_DATABASE_URL)")
    args = ap.parse_args(argv)

    items = (find_worktrees(REPO, args.base, args.min_age_hours) + find_containers()
             + find_db_copies(args.database_url) + find_pytest_dirs())
    if not items:
        print("leftovers: nothing found")
        return 0
    for it in items:
        print(f"{it.kind}: {it.what}  ({it.why})")
    if not args.remove:
        print(f"\n{len(items)} found. Run with --remove to be asked about each.")
        return 0
    if not sys.stdin.isatty():
        print("\n--remove asks about each item; there's no terminal to ask on, so nothing was removed.")
        return 0
    for it in items:
        answer = input(f"remove {it.kind} {it.what}? [y/N] ").strip().lower()
        if answer in ("y", "yes"):
            print(f"  {it.remove()}")
        else:
            print("  kept")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
