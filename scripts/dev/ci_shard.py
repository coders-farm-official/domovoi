"""Split the pytest suite's files into N shards for CI (.github/workflows/ci.yml).

    python scripts/dev/ci_shard.py 3 6     # the files of shard 3 of 6, one per line
    python scripts/dev/ci_shard.py --summary 6   # every shard's file count and weight
    python scripts/dev/ci_shard.py --satellites-friends     # the 3.13 job's files
    python scripts/dev/ci_shard.py --record DIR [DIR ...]   # new timings

Every test file under the ``testpaths`` in pyproject.toml (pytest's default
``test_*.py`` / ``*_test.py``) lands in exactly one shard. A file's weight
is the seconds its tests took in CI (ci_shard_times.json, beside this
script); a file not listed there (a new one) is guessed from its size. The
table only balances the shards, so a stale or missing entry costs time and
nothing else. To refresh it, download a few green runs' JUnit reports
(``gh run download <id> -p "pytest-junit-*" -D <dir>``, one dir per run)
and pass those dirs to ``--record``. The files go,
heaviest first, to the lightest shard so far (ties: the lower shard, then
the path), so a given tree always splits the same way on every machine.
Whole files, never single tests: a module's fixtures and its xdist_group
stay together.

Standard library only.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import tomllib
import xml.etree.ElementTree as ET
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
TIMES = Path(__file__).with_name("ci_shard_times.json")


def test_files(repo: Path = REPO) -> list[Path]:
    """Every test file pytest would collect from the testpaths, repo-relative."""
    conf = tomllib.loads((repo / "pyproject.toml").read_text(encoding="utf-8"))
    paths = conf["tool"]["pytest"]["ini_options"]["testpaths"]
    found: set[Path] = set()
    for tp in paths:
        root = repo / tp
        for pattern in ("test_*.py", "*_test.py"):
            for f in root.rglob(pattern):
                if "__pycache__" in f.parts or "node_modules" in f.parts:
                    continue
                found.add(f.relative_to(repo))
    return sorted(found, key=lambda p: p.as_posix())


def recorded_times(path: Path = TIMES) -> dict[str, float]:
    """File (posix, repo-relative) -> seconds; empty without the table."""
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def weights(files: list[Path], repo: Path = REPO, times: dict[str, float] | None = None) -> dict[Path, float]:
    """Each file's estimated seconds: recorded, else its size at the
    recorded files' average seconds per byte (with no records, its size)."""
    times = recorded_times() if times is None else times
    size = {f: (repo / f).stat().st_size for f in files}
    known = [f for f in files if f.as_posix() in times]
    bytes_known = sum(size[f] for f in known)
    rate = sum(times[f.as_posix()] for f in known) / bytes_known if bytes_known else 1.0
    return {f: times.get(f.as_posix(), size[f] * rate) for f in files}


def times_from_junit(dirs: list[Path], repo: Path = REPO) -> dict[str, float]:
    """Each test file's seconds in the JUnit reports under ``dirs`` (one dir
    per CI run): the sum of its tests in a run, the median over the runs."""
    runs: dict[str, list[float]] = {}
    for d in dirs:
        total: dict[str, float] = {}
        for report in sorted(d.rglob("*.xml")):
            for case in ET.parse(report).getroot().iter("testcase"):
                parts = case.get("classname", "").split(".")
                # "pkg.test_x.TestClass": drop trailing class names.
                while parts and not (repo / ("/".join(parts) + ".py")).is_file():
                    parts.pop()
                if parts:
                    name = "/".join(parts) + ".py"
                    total[name] = total.get(name, 0.0) + float(case.get("time") or 0)
        for name, seconds in total.items():
            runs.setdefault(name, []).append(seconds)
    return {name: round(statistics.median(v), 1) for name, v in sorted(runs.items())}


#: A satellite test file heavier than this stays out of the Python 3.13 job.
REDUCED_SATELLITE_SECONDS = 30.0


def satellites_friends(files: list[Path], times: dict[str, float] | None = None) -> list[Path]:
    """The Python 3.13 job's files (ci.yml): every Friend Houses and
    fast-transfer test, and the satellite tests except the slow ones, so the
    job takes about as long as one shard. A file with no recorded time is in.
    The six shards run every file."""
    times = recorded_times() if times is None else times
    out = []
    for f in files:
        name = f.as_posix()
        if name.startswith(("domovoi/tests/test_friend_", "domovoi/tests/test_fh_")):
            out.append(f)
        elif name.startswith("satellite/tests/") and times.get(name, 0.0) <= REDUCED_SATELLITE_SECONDS:
            out.append(f)
    return out


def shards(files: list[Path], n: int, repo: Path = REPO) -> list[list[Path]]:
    """``files`` split into ``n`` lists of about equal weight (seconds)."""
    if n < 1:
        raise ValueError("need at least one shard")
    w = weights(files, repo)
    weighted = sorted((w[f], f.as_posix(), f) for f in files)
    weighted.sort(key=lambda t: (-t[0], t[1]))
    loads = [0] * n
    out: list[list[Path]] = [[] for _ in range(n)]
    for seconds, _, f in weighted:
        i = min(range(n), key=lambda k: (loads[k], k))
        loads[i] += seconds
        out[i].append(f)
    return [sorted(s, key=lambda p: p.as_posix()) for s in out]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--summary", action="store_true", help="print each shard's file count and weight")
    ap.add_argument("numbers", type=int, nargs="*", metavar="[shard] total",
                    help="which shard (1-based) and how many shards")
    ap.add_argument("--record", type=Path, nargs="+", metavar="DIR",
                    help="rewrite ci_shard_times.json from these runs' JUnit reports")
    ap.add_argument("--satellites-friends", action="store_true", help="list the Python 3.13 job's files")
    args = ap.parse_args(argv)
    if args.satellites_friends:
        for f in satellites_friends(test_files()):
            print(f.as_posix())
        return 0
    if args.record:
        times = times_from_junit(args.record)
        if not times:
            ap.error("no test cases found in those directories")
        TIMES.write_text(json.dumps(times, indent=0) + "\n", encoding="utf-8", newline="\n")
        print(f"{TIMES.name}: {len(times)} files")
        return 0
    if len(args.numbers) not in (1, 2) or args.numbers[-1] < 1:
        ap.error("give the shard and a total of at least 1")
    total = args.numbers[-1]
    shard = args.numbers[0] if len(args.numbers) == 2 else None
    files = test_files()
    parts = shards(files, total)
    if args.summary:
        w = weights(files)
        for i, part in enumerate(parts, 1):
            print(f"shard {i}/{total}: {len(part)} files, {sum(w[f] for f in part):,.0f} s of tests")
        return 0
    if shard is None or not 1 <= shard <= total:
        ap.error(f"shard must be between 1 and {total}")
    for f in parts[shard - 1]:
        print(f.as_posix())
    return 0


if __name__ == "__main__":
    sys.exit(main())
