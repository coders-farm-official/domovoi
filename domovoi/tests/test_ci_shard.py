"""CI's suite split (scripts/dev/ci_shard.py) and its fail-on-NEW-only
opt-in (domovoi/tests/known_failures.py, ``only_known``).

Pure file reads: no DB, never skips.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

from domovoi.tests import known_failures

REPO_ROOT = Path(__file__).resolve().parents[2]

_spec = importlib.util.spec_from_file_location("ci_shard", REPO_ROOT / "scripts" / "dev" / "ci_shard.py")
ci_shard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ci_shard)


def test_every_test_file_lands_in_exactly_one_shard() -> None:
    files = ci_shard.test_files()
    assert Path(__file__).relative_to(REPO_ROOT) in files
    assert any(f.as_posix().startswith("satellite/tests/") for f in files)
    assert any(f.as_posix().startswith("plugins/radio/tests/") for f in files)
    # Every bundled plugin's suite runs in CI, the Games store's DB test too.
    for slug in sorted(p.name for p in (REPO_ROOT / "plugins").iterdir() if (p / "tests").is_dir()):
        assert any(f.as_posix().startswith(f"plugins/{slug}/tests/") for f in files), slug
    assert Path("plugins/games/tests/test_mail_tables.py") in files
    for n in (1, 4, 6):
        parts = ci_shard.shards(files, n)
        assert len(parts) == n
        flat = [f for part in parts for f in part]
        assert sorted(flat) == sorted(files), f"{n} shards drop or repeat a file"
        assert all(parts), f"an empty shard among {n}"


def test_the_split_is_the_same_every_time() -> None:
    files = ci_shard.test_files()
    assert ci_shard.shards(files, 6) == ci_shard.shards(list(reversed(files)), 6)


def test_the_shards_weigh_about_the_same() -> None:
    files = ci_shard.test_files()
    w = ci_shard.weights(files)
    loads = [sum(w[f] for f in part) for part in ci_shard.shards(files, 6)]
    assert max(loads) - min(loads) <= max(w.values())


def test_a_file_without_a_recorded_time_is_guessed_from_its_size(tmp_path) -> None:
    for name, size in (("test_a.py", 100), ("test_b.py", 300), ("test_new.py", 200)):
        (tmp_path / name).write_bytes(b"x" * size)
    files = [Path("test_a.py"), Path("test_b.py"), Path("test_new.py")]
    w = ci_shard.weights(files, tmp_path, {"test_a.py": 30.0, "test_b.py": 10.0, "test_gone.py": 9.0})
    assert [w[f] for f in files] == [30.0, 10.0, 20.0]
    assert ci_shard.weights(files, tmp_path, {})[Path("test_b.py")] == 300


def test_times_are_read_from_junit_reports(tmp_path) -> None:
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "test_a.py").write_bytes(b"")
    for run, seconds in (("r1", 1.0), ("r2", 3.0), ("r3", 100.0)):
        (tmp_path / run).mkdir()
        (tmp_path / run / "junit-1.xml").write_text(
            f'<testsuites><testsuite><testcase classname="pkg.test_a" time="{seconds}"/>'
            '<testcase classname="pkg.test_a.TestThing" time="1.0"/>'
            '<testcase classname="pkg.test_gone" time="5"/></testsuite></testsuites>',
            encoding="utf-8")
    got = ci_shard.times_from_junit([tmp_path / r for r in ("r1", "r2", "r3")], tmp_path)
    assert got == {"pkg/test_a.py": 4.0}                     # the median run


def test_every_recorded_time_is_a_positive_number() -> None:
    times = ci_shard.recorded_times()
    assert times, "scripts/dev/ci_shard_times.json is missing or empty"
    assert all(isinstance(v, (int, float)) and v >= 0 for v in times.values())


def _rep(nodeid: str) -> SimpleNamespace:
    return SimpleNamespace(nodeid=nodeid)


@pytest.mark.parametrize(
    "stats, expected",
    [
        ({}, False),  # nothing failed: nothing to excuse
        ({"failed": [_rep("a/test_x.py::test_known")]}, True),
        ({"error": [_rep("a/test_x.py::test_known@pg-roles")]}, True),
        ({"failed": [_rep("a/test_x.py::test_known"), _rep("a/test_x.py::test_new")]}, False),
        ({"failed": [_rep("a/test_y.py::anything")]}, True),
    ],
)
def test_only_known(stats: dict, expected: bool) -> None:
    entries = [
        known_failures.Known("a/test_x.py::test_known", "r", "abc"),
        known_failures.Known("a/test_y.py::*", "r", "abc"),
    ]
    assert known_failures.only_known(stats, entries) is expected
