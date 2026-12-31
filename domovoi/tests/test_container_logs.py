"""Every long-running container the house starts keeps a bounded log, and the
box's default for the others (scripts/linux/docker-log-default.py) only ever
adds to a daemon.json that chooses nothing itself."""

from __future__ import annotations

import ast
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest
import yaml

from domovoi import container_logs
from domovoi.friend_houses import tor_config as tc
from domovoi.friend_houses import tor_runtime

REPO = Path(__file__).resolve().parents[2]
CAP = {"driver": "json-file", "options": {"max-size": "10m", "max-file": "3"}}


def _helper():
    spec = importlib.util.spec_from_file_location(
        "docker_log_default", REPO / "scripts" / "linux" / "docker-log-default.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_every_compose_service_that_stays_up_is_capped() -> None:
    services = yaml.safe_load((REPO / "domovoi" / "docker-compose.yml").read_text(encoding="utf-8"))["services"]
    staying = {name for name, s in services.items() if "restart" in s}
    assert staying == {"postgres", "searxng", "letta"}
    for name in staying:
        assert services[name]["logging"] == CAP, name
    # The database gets time to write its checkpoint when it is stopped.
    assert services["postgres"]["stop_grace_period"] == "2m"


def test_the_run_arguments_say_what_the_compose_file_says() -> None:
    assert container_logs.run_args() == [
        "--log-driver", CAP["driver"],
        "--log-opt", "max-size=10m", "--log-opt", "max-file=3"]


@pytest.mark.parametrize("role", [tor_runtime.SERVE, tor_runtime.CLIENT])
def test_the_tors_are_capped(role) -> None:
    args = tor_runtime.run_args(image_id="sha256:x", data=tc.Path("/d"), run=tc.Path("/r"),
                                uid=1, gid=1, role=role)
    assert " ".join(container_logs.run_args()) in " ".join(args)


def test_no_detached_container_is_made_without_a_log_choice() -> None:
    """A new ``docker run -d`` anywhere in the core has to say what happens to
    its log: the cap, or no log at all."""
    found = []
    for path in (REPO / "domovoi").rglob("*.py"):
        if "tests" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, (ast.List, ast.Tuple, ast.Call)):
                continue
            items = node.args if isinstance(node, ast.Call) else node.elts
            words = [i.value for i in items if isinstance(i, ast.Constant)]
            if words[:2] != ["run", "-d"] and words[:3] != ["docker", "run", "-d"]:
                continue
            text = ast.unparse(node)
            found.append(path.name)
            assert "container_logs.run_args()" in text or "--log-driver" in text, f"{path}: {text[:80]}"
    assert {"mpd_provisioner.py", "tor_runtime.py"} <= set(found)


# ─── daemon.json ─────────────────────────────────────────────────────────

@pytest.fixture
def helper(monkeypatch):
    module = _helper()
    monkeypatch.setattr(module.shutil, "which", lambda name: None)
    monkeypatch.setattr(module, "docker_start_line", lambda: "/usr/bin/dockerd -H fd://")
    return module


def _run(helper, tmp_path: Path, *extra: str) -> int:
    return helper.main(["--config", str(tmp_path / "daemon.json"),
                        "--state-dir", str(tmp_path / "state"), *extra])


def test_no_file_gets_the_cap(helper, tmp_path, capsys) -> None:
    assert _run(helper, tmp_path) == 0
    written = json.loads((tmp_path / "daemon.json").read_text(encoding="utf-8"))
    assert written == {"log-driver": "json-file", "log-opts": {"max-size": "10m", "max-file": "3"}}
    assert capsys.readouterr().out.startswith("docker-log-default: set: ")


def test_the_rest_of_the_file_stays_and_the_old_one_is_kept(helper, tmp_path, capsys) -> None:
    before = {"runtimes": {"nvidia": {"path": "nvidia-container-runtime", "args": []}}}
    (tmp_path / "daemon.json").write_text(json.dumps(before), encoding="utf-8")
    assert _run(helper, tmp_path) == 0
    written = json.loads((tmp_path / "daemon.json").read_text(encoding="utf-8"))
    assert written["runtimes"] == before["runtimes"] and written["log-opts"]["max-size"] == "10m"
    assert json.loads((tmp_path / "state" / "daemon.json.before").read_text(encoding="utf-8")) == before
    capsys.readouterr()
    assert _run(helper, tmp_path) == 0
    assert "already in place" in capsys.readouterr().out
    assert sorted(p.name for p in tmp_path.iterdir()) == ["daemon.json", "state"]


@pytest.mark.parametrize("text", [
    '{"log-driver": "journald"}', '{"log-opts": {"max-size": "1g"}}', "{not json", "[1]"])
def test_a_file_that_chooses_or_cannot_be_read_is_left_alone(helper, tmp_path, text) -> None:
    (tmp_path / "daemon.json").write_text(text, encoding="utf-8")
    assert _run(helper, tmp_path) == 0
    assert (tmp_path / "daemon.json").read_text(encoding="utf-8") == text


@pytest.mark.parametrize("flag", ["--log-driver=journald", "--log-opt max-size=1g"])
def test_docker_started_with_log_flags_is_left_alone(helper, tmp_path, monkeypatch, flag) -> None:
    # The same setting as a flag and in daemon.json stops Docker from starting.
    monkeypatch.setattr(helper, "docker_start_line", lambda: f"/usr/bin/dockerd {flag}")
    assert _run(helper, tmp_path) == 0
    assert not (tmp_path / "daemon.json").exists()


def test_log_flags_in_an_environment_file_of_the_unit_are_seen(monkeypatch, tmp_path) -> None:
    helper = _helper()
    env = tmp_path / "docker-default"
    env.write_text('# --log-opt commented\nDOCKER_OPTS="--log-driver=journald"\n', encoding="utf-8")

    def run(argv):
        out = f"{env} (ignore_errors=yes)\n" if "EnvironmentFiles" in argv else ""
        return subprocess.CompletedProcess(argv, 0, out, "")

    monkeypatch.setattr(helper, "_run", run)
    said = helper.docker_start_line()
    assert "--log-driver=journald" in said and "commented" not in said


def test_a_file_docker_rejects_is_never_put_in_place(helper, tmp_path, monkeypatch) -> None:
    (tmp_path / "daemon.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(helper.shutil, "which", lambda name: "/usr/bin/dockerd")
    monkeypatch.setattr(helper, "_run", lambda argv: subprocess.CompletedProcess(argv, 1, "", "bad value"))
    assert _run(helper, tmp_path) == 1
    assert (tmp_path / "daemon.json").read_text(encoding="utf-8") == "{}"
    assert not list(tmp_path.glob(".daemon.json.*"))


def test_check_changes_nothing(helper, tmp_path) -> None:
    assert _run(helper, tmp_path, "--check") == 1
    assert not (tmp_path / "daemon.json").exists()
