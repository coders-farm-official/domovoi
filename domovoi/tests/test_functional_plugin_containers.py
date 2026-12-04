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
