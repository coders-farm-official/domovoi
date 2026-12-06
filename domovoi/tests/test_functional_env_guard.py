"""ft.py and vt.py keep a throwaway's settings out of its checkout.

The core's Settings env_file is fixed to ``<checkout>/domovoi/.env``, and
every dashboard or admin save writes there, so a throwaway writes into the
checkout it boots from. `up` refuses to boot over an existing file (keys
named, values never), and `down` deletes the file only with --clean-env and
only when the run created it. Every file here is a fake under tmp_path: no
Docker, database, core or network.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

SUITE = Path(__file__).resolve().parents[2] / "tests" / "functional"

ENV_TEXT = (
    "# a comment=with an equals\n"
    "\n"
    "INTERNET_ACCESS=never\n"
    "export ADMIN_SECRET_KEY=hunter2-do-not-print\n"
    "  OLLAMA_URL = http://example.invalid:9/x=y\n"
    "not a setting\n"
)
SECRET = "hunter2-do-not-print"


def _load(name: str, filename: str):
    sys.path.insert(0, str(SUITE))
    try:
        spec = importlib.util.spec_from_file_location(name, SUITE / filename)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        sys.modules[name] = module
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(SUITE))


@pytest.fixture(scope="module")
def guard():
    return _load("functional_env_guard_probe", "_env_guard.py")


@pytest.fixture(scope="module")
def ft():
    return _load("ft_env_guard_probe", "ft.py")


@pytest.fixture(scope="module")
def vt():
    return _load("vt_env_guard_probe", "vt.py")


@pytest.fixture
def repo(tmp_path) -> Path:
    root = tmp_path / "checkout"
    (root / "domovoi").mkdir(parents=True)
    return root


@pytest.fixture
def runs(tmp_path) -> Path:
    d = tmp_path / "runs"
    d.mkdir()
    return d


def _env(repo: Path) -> Path:
    return repo / "domovoi" / ".env"


# --- _env_guard.py --------------------------------------------------------------


def test_keys_only_never_values(guard, repo) -> None:
    _env(repo).write_text(ENV_TEXT, encoding="utf-8")
    keys = guard.env_file_keys(_env(repo))
    assert keys == ["ADMIN_SECRET_KEY", "INTERNET_ACCESS", "OLLAMA_URL"]
    assert SECRET not in " ".join(keys)


def test_the_settings_file_is_the_checkouts_domovoi_env(guard, repo) -> None:
    assert guard.repo_env_file(repo) == repo / "domovoi" / ".env"


def test_up_with_no_file_records_its_absence(guard, repo, runs) -> None:
    rec = guard.check_env_at_up(repo, False, "ft.py", runs)
    assert rec["existed_at_up"] is False and rec["path"] == str(_env(repo))
    assert not _env(repo).exists()


def test_up_refuses_an_existing_file_naming_keys_not_values(guard, repo, runs) -> None:
    _env(repo).write_text(ENV_TEXT, encoding="utf-8")
    with pytest.raises(SystemExit) as e:
        guard.check_env_at_up(repo, False, "ft.py", runs)
    msg = str(e.value)
    assert "INTERNET_ACCESS" in msg and "ADMIN_SECRET_KEY" in msg and "--allow-existing-env" in msg
    assert SECRET not in msg and "never\n" not in msg
    assert _env(repo).read_text(encoding="utf-8") == ENV_TEXT


def test_allow_existing_records_it_and_leaves_it(guard, repo, runs) -> None:
    _env(repo).write_text(ENV_TEXT, encoding="utf-8")
    rec = guard.check_env_at_up(repo, True, "ft.py", runs)
    assert rec["existed_at_up"] is True and rec["keys_at_up"] == guard.env_file_keys(_env(repo))
    assert rec["sha256_at_up"] == guard.file_sha256(_env(repo))
    assert _env(repo).read_text(encoding="utf-8") == ENV_TEXT


def test_down_without_clean_keeps_a_created_file_and_warns(guard, repo, runs) -> None:
    rec = guard.check_env_at_up(repo, False, "ft.py", runs)
    _env(repo).write_text("INTERNET_ACCESS=never\n", encoding="utf-8")   # the run's own save
    notes = guard.check_env_at_down(rec, repo, runs, clean=False, tool="ft.py", stamp="s1")
    assert _env(repo).exists()
    assert any("created" in n and "INTERNET_ACCESS" in n and "--clean-env" in n for n in notes)
    assert json.loads((runs / guard.CREATED_ENV_MARKER).read_text(encoding="utf-8"))["stamp"] == "s1"


def test_down_with_clean_deletes_a_created_file(guard, repo, runs) -> None:
    rec = guard.check_env_at_up(repo, False, "ft.py", runs)
    _env(repo).write_text("INTERNET_ACCESS=never\n", encoding="utf-8")
    notes = guard.check_env_at_down(rec, repo, runs, clean=True, tool="ft.py", stamp="s1")
    assert not _env(repo).exists()
    assert any("deleted" in n for n in notes)


def test_down_never_deletes_a_file_that_was_there_before_up(guard, repo, runs) -> None:
    _env(repo).write_text(ENV_TEXT, encoding="utf-8")
    rec = guard.check_env_at_up(repo, True, "ft.py", runs)
    assert guard.check_env_at_down(rec, repo, runs, clean=True, tool="ft.py") == []
    assert _env(repo).read_text(encoding="utf-8") == ENV_TEXT
    # Changed by the run: a warning naming the new key, still not deleted.
    _env(repo).write_text(ENV_TEXT + "TTS_SPEED=1.2\n", encoding="utf-8")
    notes = guard.check_env_at_down(rec, repo, runs, clean=True, tool="ft.py")
    assert _env(repo).exists()
    assert any("TTS_SPEED" in n and "existing" in n for n in notes)
    assert all(SECRET not in n for n in notes)


def test_down_with_no_file_says_nothing(guard, repo, runs) -> None:
    rec = guard.check_env_at_up(repo, False, "ft.py", runs)
    assert guard.check_env_at_down(rec, repo, runs, clean=True, tool="ft.py") == []


def test_a_later_clean_down_deletes_only_an_unchanged_leftover(guard, repo, runs) -> None:
    rec = guard.check_env_at_up(repo, False, "ft.py", runs)
    _env(repo).write_text("INTERNET_ACCESS=never\n", encoding="utf-8")
    guard.check_env_at_down(rec, repo, runs, clean=False, tool="ft.py", stamp="s1")
    # The next up refuses, and says how to remove the leftover.
    with pytest.raises(SystemExit) as e:
        guard.check_env_at_up(repo, False, "ft.py", runs)
    assert "ft.py down --clean-env" in str(e.value) and "s1" in str(e.value)
    # No run recorded: a clean down removes it via the marker.
    notes = guard.check_env_at_down(None, repo, runs, clean=True, tool="ft.py")
    assert not _env(repo).exists() and not (runs / guard.CREATED_ENV_MARKER).exists()
    assert any("deleted" in n for n in notes)


def test_a_leftover_someone_changed_is_not_deleted(guard, repo, runs) -> None:
    rec = guard.check_env_at_up(repo, False, "ft.py", runs)
    _env(repo).write_text("INTERNET_ACCESS=never\n", encoding="utf-8")
    guard.check_env_at_down(rec, repo, runs, clean=False, tool="ft.py", stamp="s1")
    _env(repo).write_text("INTERNET_ACCESS=never\nMY_OWN=1\n", encoding="utf-8")
    notes = guard.check_env_at_down(None, repo, runs, clean=True, tool="ft.py")
    assert _env(repo).exists() and any("changed" in n for n in notes)


def test_no_run_and_no_marker_touches_nothing(guard, repo, runs) -> None:
    _env(repo).write_text(ENV_TEXT, encoding="utf-8")
    assert guard.check_env_at_down(None, repo, runs, clean=True, tool="ft.py") == []
    assert _env(repo).read_text(encoding="utf-8") == ENV_TEXT


# --- ft.py / vt.py wiring -------------------------------------------------------


def test_ft_flags(ft) -> None:
    ap = ft.build_parser()
    assert ap.parse_args(["up"]).allow_existing_env is False
    assert ap.parse_args(["up", "--allow-existing-env"]).allow_existing_env is True
    assert ap.parse_args(["down"]).clean_env is True          # the default since 2026-12-04
    assert ap.parse_args(["down", "--no-clean-env"]).clean_env is False
    assert ap.parse_args(["down", "--clean-env"]).clean_env is True
    assert ap.parse_args(["reset", "--clean-env"]).clean_env is True


def test_vt_flags(vt) -> None:
    ap = vt.build_parser()
    assert ap.parse_args(["up", "--allow-existing-env"]).allow_existing_env is True
    assert ap.parse_args(["down", "--clean-env"]).clean_env is True


def _no_start(*_a, **_k):
    pytest.fail("up must refuse before starting anything")


@pytest.mark.parametrize("tool", ["ft", "vt"])
def test_up_refuses_before_starting_anything(request, tool, repo, tmp_path, monkeypatch) -> None:
    mod = request.getfixturevalue(tool)
    _env(repo).write_text(ENV_TEXT, encoding="utf-8")
    monkeypatch.setattr(mod, "REPO", repo)
    monkeypatch.setattr(mod, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(mod, "CURRENT", tmp_path / "runs" / "current.json")
    monkeypatch.setattr(mod, "docker_ready", _no_start)
    monkeypatch.setattr(mod, "sh", _no_start)
    with pytest.raises(SystemExit) as e:
        mod.cmd_up(mod.build_parser().parse_args(["up"]))
    assert "ADMIN_SECRET_KEY" in str(e.value) and SECRET not in str(e.value)
    assert _env(repo).read_text(encoding="utf-8") == ENV_TEXT


def _fake_down(mod, monkeypatch, repo, tmp_path, record: dict) -> Path:
    runs = tmp_path / "runs"
    run_dir = runs / "s1"
    run_dir.mkdir(parents=True)
    current = runs / "current.json"
    current.write_text(json.dumps({"stamp": "s1", "run_dir": str(run_dir), "repo_env": record}),
                       encoding="utf-8")
    monkeypatch.setattr(mod, "REPO", repo)
    monkeypatch.setattr(mod, "RUNS", runs)
    monkeypatch.setattr(mod, "CURRENT", current)
    monkeypatch.setattr(mod, "LAST_LOGS", runs / "last-run-logs")
    monkeypatch.setattr(mod, "_mpd_cleanup", lambda: None)
    monkeypatch.setattr(mod, "container_state", lambda *a: None)
    monkeypatch.setattr(mod, "kill_tree", lambda pid: None)
    if hasattr(mod, "stop_lane_processes"):
        monkeypatch.setattr(mod, "stop_lane_processes", lambda pids, *a, **k: [])
    return runs


@pytest.mark.parametrize("tool", ["ft", "vt"])
@pytest.mark.parametrize("clean", [False, True])
def test_down_handles_a_created_env(request, tool, clean, repo, tmp_path, monkeypatch, capsys) -> None:
    mod = request.getfixturevalue(tool)
    record = mod._env_guard.check_env_at_up(repo, False, f"{tool}.py", tmp_path / "runs")
    _env(repo).write_text("INTERNET_ACCESS=never\n", encoding="utf-8")
    _fake_down(mod, monkeypatch, repo, tmp_path, record)
    mod.cmd_down(mod.build_parser().parse_args(["down"] if clean else ["down", "--no-clean-env"]))
    out = capsys.readouterr().out
    assert _env(repo).exists() is (not clean)
    assert "INTERNET_ACCESS" in out


@pytest.mark.parametrize("tool", ["ft", "vt"])
def test_down_leaves_a_preexisting_env(request, tool, repo, tmp_path, monkeypatch) -> None:
    mod = request.getfixturevalue(tool)
    _env(repo).write_text(ENV_TEXT, encoding="utf-8")
    record = mod._env_guard.check_env_at_up(repo, True, f"{tool}.py", tmp_path / "runs")
    _fake_down(mod, monkeypatch, repo, tmp_path, record)
    mod.cmd_down(mod.build_parser().parse_args(["down", "--clean-env"]))
    assert _env(repo).read_text(encoding="utf-8") == ENV_TEXT
