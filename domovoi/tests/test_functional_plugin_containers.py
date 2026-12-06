"""ft.py and plugin containers: lane names, `down` cleanup, fixed names.

Static: no Docker. `down`'s docker calls go through a recorder that stands
in for ``ft.sh``.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

SUITE = Path(__file__).resolve().parents[2] / "tests" / "functional"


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
    return _load("ft_plugin_containers_guard", "_plugin_guard.py")


@pytest.fixture(scope="module")
def ft():
    return _load("ft_plugin_containers_ft", "ft.py")


# --- lane container names and `down` ------------------------------------------


def test_a_container_name_setting_gets_the_lane_suffix_and_is_recorded(guard) -> None:
    found = guard.PluginSettings(slug="kiwix", env_prefix="KIWIX_", rows=[
        {"name": "container_name", "kind": "text", "default": "domovoi-kiwix"},
        {"name": "image_tag", "kind": "text", "default": "kiwix/kiwix-serve:3.7.0"},
    ])
    alloc = guard.PortAllocator(range(0), answers=lambda _p: False)
    p = guard.plan(found, alloc, {}, "http://127.0.0.1:9", "http://127.0.0.1:9", "l5",
                   answers=lambda _p: False)
    assert p.env_file_values == {"KIWIX_CONTAINER_NAME": "domovoi-kiwix-ft-l5"}
    assert p.containers == ["domovoi-kiwix-ft-l5"]


def test_a_pinned_container_name_is_not_recorded(guard) -> None:
    found = guard.PluginSettings(slug="kiwix", env_prefix="KIWIX_", rows=[
        {"name": "container_name", "kind": "text", "default": "domovoi-kiwix"}])
    alloc = guard.PortAllocator(range(0), answers=lambda _p: False)
    p = guard.plan(found, alloc, {"KIWIX_CONTAINER_NAME": "mine"}, "x", "y", "l5",
                   answers=lambda _p: False)
    assert p.containers == []


def test_only_recorded_names_with_this_lanes_suffix_are_removed(guard) -> None:
    remove, refused = guard.containers_to_remove(
        ["domovoi-kiwix-ft-l5", "domovoi-kiwix-ft-l5", "domovoi-kiwix", "domovoi-kiwix-ft-l6",
         "-ft-l5", "bad name-ft-l5", None], "l5")
    assert remove == ["domovoi-kiwix-ft-l5"]
    assert refused == ["domovoi-kiwix", "domovoi-kiwix-ft-l6", "-ft-l5", "bad name-ft-l5", ""]


def test_plugin_containers_collects_every_plan(ft) -> None:
    plans = {"kiwix": {"containers": ["domovoi-kiwix-ft-web"]},
             "jellyfin": {"containers": ["domovoi-jellyfin-ft-web", "domovoi-kiwix-ft-web"]},
             "weather": {"ports": {}}}
    assert ft.plugin_containers(plans) == ["domovoi-kiwix-ft-web", "domovoi-jellyfin-ft-web"]


class _Docker:
    """Stands in for ft.sh: answers `docker inspect` from ``existing``."""

    def __init__(self, existing: dict[str, str]):
        self.existing = existing
        self.calls: list[list[str]] = []

    def __call__(self, cmd, check=True, **_kw):
        self.calls.append(list(cmd))
        if cmd[:2] == ["docker", "inspect"]:
            name = cmd[-1]
            if name in self.existing:
                return subprocess.CompletedProcess(cmd, 0, self.existing[name] + "\n", "")
            return subprocess.CompletedProcess(cmd, 1, "", "Error: No such object")
        return subprocess.CompletedProcess(cmd, 0, "", "")


def test_down_removes_exactly_the_recorded_lane_containers(ft, monkeypatch) -> None:
    docker = _Docker({"domovoi-kiwix-ft-l5": "/domovoi-kiwix-ft-l5", "domovoi-kiwix": "/domovoi-kiwix"})
    monkeypatch.setattr(ft, "sh", docker)
    ft.remove_plugin_containers({"lane": "l5", "plugin_containers": [
        "domovoi-kiwix-ft-l5", "domovoi-jellyfin-ft-l5", "domovoi-kiwix"]})
    removed = [c[-1] for c in docker.calls if c[:2] == ["docker", "rm"]]
    assert removed == ["domovoi-kiwix-ft-l5"]
    assert all(c[:3] == ["docker", "rm", "-f"] or c[:2] == ["docker", "inspect"] for c in docker.calls)
    # Never a filter / pattern call.
    assert not any("--filter" in c for c in docker.calls)
    # The real container name was never even inspected.
    assert ["docker", "inspect", "-f", "{{.Name}}", "domovoi-kiwix"] not in docker.calls


def test_down_leaves_a_name_docker_resolves_to_something_else(ft, monkeypatch) -> None:
    docker = _Docker({"domovoi-kiwix-ft-l5": "/other"})
    monkeypatch.setattr(ft, "sh", docker)
    ft.remove_plugin_containers({"lane": "l5", "plugin_containers": ["domovoi-kiwix-ft-l5"]})
    assert not any(c[:2] == ["docker", "rm"] for c in docker.calls)


def test_down_with_no_record_touches_nothing(ft, monkeypatch) -> None:
    docker = _Docker({})
    monkeypatch.setattr(ft, "sh", docker)
    ft.remove_plugin_containers(None)
    ft.remove_plugin_containers({"lane": "web"})
    assert docker.calls == []


# --- container names fixed in code ---------------------------------------------

ROMM_LIKE = '''
import secrets
PROJECT_NAME = "domovoi-romm"
APP_CONTAINER = "domovoi-romm"
DB_CONTAINER: str = "domovoi-romm-db"
CONTAINER_ID = "server"
CONTAINER_STATES = ("running",)
MESSAGE_CONTAINER = "A container with this name already exists."

class Settings(BaseSettings):
    container_name: str = "domovoi-gamebox"

class Runner:
    CONTAINER = "domovoi-runner"

def run(name):
    cmd = ["docker", "run", "--name", "domovoi-fixed-run", "img"]
    other = ["docker", "run", "--name", name, "img"]
    rnd = ["docker", "run", "--name", f"purge-{secrets.token_hex(4)}"]
    return cmd, other, rnd

COMPOSE = """services:
  app:
    container_name: domovoi-compose-app
  db:
    container_name: {DB}
"""
'''


def test_fixed_container_names_are_found_without_running_code(guard) -> None:
    hits = guard.fixed_containers_from_source("raise SystemExit('never run')\n" + ROMM_LIKE)
    assert sorted(h["name"] for h in hits) == sorted([
        "domovoi-romm", "domovoi-romm-db", "domovoi-runner", "domovoi-fixed-run",
        "domovoi-compose-app"])
    hows = {h["name"]: h["how"] for h in hits}
    assert hows["domovoi-romm"] == "constant APP_CONTAINER"
    assert hows["domovoi-fixed-run"] == "docker --name"
    assert hows["domovoi-compose-app"] == "compose container_name"
    assert guard.fixed_containers_from_source("def (:") == []


def _zip(files: dict[str, str]) -> bytes:
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return buf.getvalue()


def test_a_plugin_with_fixed_names_is_refused_unless_allowed(guard, tmp_path) -> None:
    z = tmp_path / "romm.zip"
    z.write_bytes(_zip({
        "domovoi-plugin.toml": '[plugin]\nslug = "romm"\n',
        "domovoi_plugin_romm/compose.py": 'APP_CONTAINER = "domovoi-romm"\n',
        "tests/test_x.py": 'CONTAINER = "domovoi-test-only"\n',
    }))
    found = guard.scan_zip(z)
    assert [(h["name"], h["file"]) for h in found.fixed_containers] == [
        ("domovoi-romm", "domovoi_plugin_romm/compose.py")]
    with pytest.raises(guard.FixedContainerRefused, match="'romm'.*domovoi-romm.*--allow-fixed-containers"):
        guard.check_plugin_fixed_containers([z], allow=False)
    notes = guard.check_plugin_fixed_containers([z], allow=True)
    assert len(notes) == 1 and "domovoi-romm" in notes[0]


def test_a_plugin_whose_name_is_a_setting_passes(guard, tmp_path) -> None:
    z = tmp_path / "kiwix.zip"
    z.write_bytes(_zip({
        "domovoi-plugin.toml": '[plugin]\nslug = "kiwix"\n',
        "domovoi_plugin_kiwix/settings.py": (
            "class KiwixSettings(BaseSettings):\n    container_name: str = 'domovoi-kiwix'\n"),
        "domovoi_plugin_kiwix/provision.py": (
            "def args(name):\n    return ['docker', 'run', '--name', name]\nCONTAINER_ID = 'server'\n"),
    }))
    assert guard.check_plugin_fixed_containers([z], allow=False) == []


#: What ft.py / vt.py pass as their own: the run's throwaway Postgres.
OWN = {"DOMOVOI_PG_CONTAINER": "domovoi-l3-pg"}


@pytest.mark.parametrize("env", [
    {"FRIEND_HOUSES_ENABLED": "true"},
    {"friend_houses_enabled": "1"},
    {"WAKE_WORD_TRAINER_ENABLED": "yes"},
    {"DOMOVOI_MANAGE_SEARXNG": "1"},
])
def test_core_features_with_fixed_names_are_refused(guard, env) -> None:
    merged = guard.fixed_container_env({}, env, own=OWN)
    with pytest.raises(guard.FixedContainerRefused, match="--allow-fixed-containers"):
        guard.check_core_fixed_containers(merged, allow=False)
    assert guard.check_core_fixed_containers(merged, allow=True)


def test_the_shell_cannot_turn_one_on_behind_the_harness(guard) -> None:
    merged = guard.fixed_container_env({"FRIEND_HOUSES_ENABLED": "true"}, {}, own=OWN)
    with pytest.raises(guard.FixedContainerRefused, match="domovoi-tor"):
        guard.check_core_fixed_containers(merged, allow=False)
    # ...but the shell's search-helper management is overridden by the harness.
    merged = guard.fixed_container_env({"DOMOVOI_MANAGE_SEARXNG": "1"}, {}, own=OWN)
    assert merged["DOMOVOI_MANAGE_SEARXNG"] == "0"
    assert guard.check_core_fixed_containers(merged, allow=False) == []


@pytest.mark.parametrize("env", [{}, {"FRIEND_HOUSES_ENABLED": "false"},
                                 {"WAKE_WORD_TRAINER_ENABLED": ""}])
def test_off_is_fine(guard, env) -> None:
    assert guard.check_core_fixed_containers(guard.fixed_container_env({}, env, own=OWN), allow=False) == []


def test_both_cores_opt_out_of_search_helper_management(ft) -> None:
    vt = _load("vt_plugin_containers_vt", "vt.py")
    assert ft._plugin_guard.CORE_FIXED_CONTAINER_DEFAULTS == {"DOMOVOI_MANAGE_SEARXNG": "0"}
    for src in ((SUITE / "ft.py").read_text(encoding="utf-8"), (SUITE / "vt.py").read_text(encoding="utf-8")):
        assert "**_plugin_guard.CORE_FIXED_CONTAINER_DEFAULTS" in src
    from domovoi import searxng_service

    assert searxng_service.MANAGE_ENV == "DOMOVOI_MANAGE_SEARXNG"
    assert "0" in searxng_service._OPT_OUT_VALUES
    for mod in (ft, vt):
        if mod is ft:
            args = mod.build_parser().parse_args(["up", "--with-core", "--allow-fixed-containers"])
        else:
            args = mod.build_parser().parse_args(["up", "--allow-fixed-containers"])
        assert args.allow_fixed_containers is True


def test_the_table_names_every_fixed_container_the_core_has(guard) -> None:
    """A new machine-wide container in the core must be added to
    CORE_FIXED_CONTAINERS (with the setting that turns it on)."""
    repo = SUITE.parents[1]
    found: set[str] = set()
    for f in (repo / "domovoi").rglob("*.py"):
        if "tests" in f.relative_to(repo).parts:
            continue
        found |= {h["name"] for h in guard.fixed_containers_from_source(f.read_text(encoding="utf-8"))}
    listed = {n for names in guard.CORE_FIXED_CONTAINERS.values() for n in names if "<" not in n}
    listed |= set(guard.CORE_NAMED_CONTAINERS.values())
    assert found == listed


def test_backup_never_points_at_the_real_postgres(guard) -> None:
    """House backup/restore `docker exec` into DOMOVOI_PG_CONTAINER, default
    the real house's `domovoi-postgres`: unset or that name is refused; the
    tool's own throwaway name passes; --env can't put the real one back."""
    own = {"DOMOVOI_PG_CONTAINER": "domovoi-l3-pg"}
    with pytest.raises(SystemExit, match="docker exec into domovoi-postgres"):
        guard.check_core_fixed_containers(guard.fixed_container_env({}, {}), allow=False)
    assert guard.check_core_fixed_containers(guard.fixed_container_env({}, {}, own=own), allow=False) == []
    with pytest.raises(SystemExit, match="domovoi-postgres"):
        guard.check_core_fixed_containers(
            guard.fixed_container_env({}, {"DOMOVOI_PG_CONTAINER": "domovoi-postgres"}, own=own), allow=False)
    # The shell's value never beats the tool's own.
    merged = guard.fixed_container_env({"DOMOVOI_PG_CONTAINER": "domovoi-postgres"}, {}, own=own)
    assert merged["DOMOVOI_PG_CONTAINER"] == "domovoi-l3-pg"


def test_both_tools_name_their_own_postgres_for_backup() -> None:
    for name in ("ft.py", "vt.py"):
        src = (SUITE / name).read_text(encoding="utf-8")
        assert '"DOMOVOI_PG_CONTAINER": PG_CONTAINER' in src, name
        assert 'own={"DOMOVOI_PG_CONTAINER": PG_CONTAINER}' in src, name
