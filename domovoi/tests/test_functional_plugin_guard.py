"""ft.py's plugin service-port guard (tests/functional/_plugin_guard.py).

A throwaway house that installs a real plugin must never let it dial the
owner's real service on the plugin's default port. Static: no Docker,
database or core. The only network use is a socket this test binds itself
on a random free loopback port, to stand in for "something already answers".
"""

from __future__ import annotations

import importlib.util
import io
import socket
import sys
import zipfile
from pathlib import Path

import pytest

SUITE = Path(__file__).resolve().parents[2] / "tests" / "functional"


def _load(name: str, filename: str):
    sys.path.insert(0, str(SUITE))
    try:
        spec = importlib.util.spec_from_file_location(name, SUITE / filename)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        sys.modules[name] = module          # dataclasses look their module up
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(SUITE))


@pytest.fixture(scope="module")
def guard():
    return _load("ft_plugin_guard_probe", "_plugin_guard.py")


@pytest.fixture(scope="module")
def ft():
    return _load("ft_plugin_guard_lanes", "ft.py")


@pytest.fixture
def listener():
    """A loopback port that answers: bound by this test, never a live one."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(4)
    try:
        yield sock.getsockname()[1]
    finally:
        sock.close()


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


SAMPLE_MANIFEST = {
    "plugin": {"slug": "gamebox", "version": "1.0.0"},
    "config": {
        "env_prefix": "GAMEBOX_",
        "settings": [
            {"name": "http_port", "kind": "int", "default": 7676},
            {"name": "port", "type": "integer", "default": 5000},
            {"name": "admin", "kind": "port", "default": 5001},          # schema marks it a port
            {"name": "listen", "type": "int", "format": "port", "default": 5002},
            {"name": "report", "kind": "text", "default": "daily"},      # ends in "port", not an int
            {"name": "workers", "kind": "int", "default": 4},
            {"name": "ollama_url", "kind": "text", "default": "http://127.0.0.1:6370"},
        ],
    },
}


def test_port_settings_are_found_from_a_manifest_dict(guard) -> None:
    rows = guard.settings_from_manifest(SAMPLE_MANIFEST)
    ports = sorted(r["name"] for r in rows if guard.is_port_setting(r))
    assert ports == ["admin", "http_port", "listen", "port"]
    assert all(r["env_prefix"] == "GAMEBOX_" for r in rows)


def test_port_settings_from_keyed_and_json_schema_tables(guard) -> None:
    keyed = {"plugin": {"slug": "x"}, "settings": {"ui_port": {"type": "int", "default": 1}}}
    assert [r["name"] for r in guard.settings_from_manifest(keyed) if guard.is_port_setting(r)] == ["ui_port"]
    assert guard.settings_from_manifest(keyed)[0]["env_prefix"] == "X_"
    schema = {"plugin": {"slug": "y"}, "config": {"schema": {"properties": {
        "web": {"type": "integer", "format": "port", "default": 9}}}}}
    assert [r["name"] for r in guard.settings_from_manifest(schema) if guard.is_port_setting(r)] == ["web"]


def test_admin_config_rows_are_settings_too(guard) -> None:
    row = {"name": "http_port", "kind": "int", "value": 9467, "plugin": "kiwix"}
    assert guard.is_port_setting(row)
    assert not guard.is_port_setting({"name": "http_port", "kind": "text", "value": "x"})


def _plugin_zip(settings_src: str, toml: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("domovoi-plugin.toml", toml)
        zf.writestr("gamebox/settings.py", settings_src)
        zf.writestr("tests/test_x.py", "class T(BaseSettings):\n    test_port: int = 1\n")
    return buf.getvalue()


def test_a_zip_is_scanned_without_running_it(guard) -> None:
    src = (
        "raise SystemExit('never executed')\n"
        "from pydantic_settings import BaseSettings, SettingsConfigDict\n"
        "from pydantic import Field\n"
        "class GameboxSettings(BaseSettings):\n"
        "    model_config = SettingsConfigDict(env_prefix='GB_')\n"
        "    http_port: int = 7676\n"
        "    db_port: int | None = Field(3306, ge=1)\n"
        "    name: str = 'x'\n"
        "class NotSettings:\n"
        "    other_port: int = 1\n"
    )
    found = guard.scan_zip(_plugin_zip(src, '[plugin]\nslug = "gamebox"\n[config]\nenv_prefix = "GAMEBOX_"\n'))
    assert found.slug == "gamebox"
    ports = {r["name"]: (r["default"], r["env_prefix"]) for r in found.ports()}
    assert ports == {"http_port": (7676, "GB_"), "db_port": (3306, "GB_")}


def _never_answers(_port: int) -> bool:
    return False


def test_ports_move_into_the_lane_band_and_seed_the_env_file(guard, tmp_path) -> None:
    found = guard.PluginSettings("gamebox", "GAMEBOX_", guard.settings_from_manifest(SAMPLE_MANIFEST))
    alloc = guard.PortAllocator(range(40000, 40010), answers=_never_answers)
    plan = guard.plan(found, alloc, {}, "http://127.0.0.1:9", "http://127.0.0.1:9", "l3",
                      answers=_never_answers)
    assert plan.ports == {"http_port": 40000, "port": 40001, "admin": 40002, "listen": 40003}
    assert plan.env_file_values["GAMEBOX_HTTP_PORT"] == "40000"
    assert plan.env_file_values["GAMEBOX_OLLAMA_URL"] == "http://127.0.0.1:9"     # named a live port
    env = tmp_path / "plugins" / "gamebox.env"
    env.parent.mkdir()
    env.write_text("GAMEBOX_WORKERS=2\nGAMEBOX_HTTP_PORT=1\n", encoding="utf-8")
    guard.write_env_file(env, plan.env_file_values)
    lines = env.read_text(encoding="utf-8").splitlines()
    assert "GAMEBOX_WORKERS=2" in lines and "GAMEBOX_HTTP_PORT=40000" in lines
    assert "GAMEBOX_HTTP_PORT=1" not in lines


def test_the_allocator_skips_a_port_that_already_answers(guard, listener) -> None:
    alloc = guard.PortAllocator(range(listener, listener + 1))
    assert alloc.next_free() is None
    free = _free_port()
    alloc = guard.PortAllocator(guard.lane_band(listener, 1))
    assert alloc.next_free() is None
    alloc = guard.PortAllocator(range(free, free + 1))
    assert alloc.next_free() == free


def test_refused_when_the_port_cant_move_and_answers(guard, listener) -> None:
    """Band full (its only port answers) and the default answers: refused,
    naming the plugin, the setting and the port."""
    rows = [{"name": "http_port", "kind": "int", "default": listener, "env_prefix": "GB_"}]
    found = guard.PluginSettings("gamebox", "GB_", rows)
    alloc = guard.PortAllocator(range(listener, listener + 1))
    with pytest.raises(SystemExit) as err:
        guard.plan(found, alloc, {}, "http://127.0.0.1:9", "http://127.0.0.1:9", "l3")
    msg = str(err.value)
    assert "gamebox" in msg and "http_port" in msg and str(listener) in msg
    assert isinstance(err.value, guard.PluginPortRefused)


def test_refused_when_the_environment_pins_an_answering_port(guard, listener) -> None:
    rows = [{"name": "http_port", "kind": "int", "default": 1, "env_prefix": "GB_"}]
    found = guard.PluginSettings("gamebox", "GB_", rows)
    alloc = guard.PortAllocator(range(40000, 40010), answers=_never_answers)
    with pytest.raises(SystemExit) as err:
        guard.plan(found, alloc, {"GB_HTTP_PORT": str(listener)}, "http://127.0.0.1:9",
                   "http://127.0.0.1:9", "l3")
    assert "GB_HTTP_PORT" in str(err.value) and str(listener) in str(err.value)
    # Pinned to a port nobody answers on: left alone, not moved.
    quiet = _free_port()
    plan = guard.plan(found, alloc, {"GB_HTTP_PORT": str(quiet)}, "http://127.0.0.1:9",
                      "http://127.0.0.1:9", "l3")
    assert plan.ports == {}


def test_not_refused_when_nothing_answers(guard) -> None:
    quiet = _free_port()
    rows = [{"name": "http_port", "kind": "int", "default": quiet, "env_prefix": "GB_"}]
    plan = guard.plan(guard.PluginSettings("gamebox", "GB_", rows), guard.PortAllocator(range(0)),
                      {}, "http://127.0.0.1:9", "http://127.0.0.1:9", "l3")
    assert plan.ports == {}


def test_a_loopback_url_that_answers_is_moved(guard, listener) -> None:
    rows = [{"name": "comfyui_url", "kind": "text", "default": f"http://127.0.0.1:{listener}",
             "env_prefix": "IG_"}]
    plan = guard.plan(guard.PluginSettings("imagegen", "IG_", rows),
                      guard.PortAllocator(range(0)), {}, "http://127.0.0.1:9",
                      "http://127.0.0.1:9", "l3")
    assert plan.env_file_values == {"IG_COMFYUI_URL": "http://127.0.0.1:9"}


def test_the_post_install_backstop_refuses_what_it_cant_repoint(guard, listener) -> None:
    rows = [{"plugin": "gamebox", "name": "http_port", "kind": "int", "value": listener}]
    calls = []

    def repoint(name, port):
        calls.append((name, port))
        return False

    alloc = guard.PortAllocator(range(40000, 40002), answers=_never_answers)
    with pytest.raises(SystemExit) as err:
        guard.check_rows("gamebox", rows, {}, range(40000, 40002), repoint, alloc)
    assert calls == [("http_port", 40000)]
    assert "gamebox" in str(err.value) and "http_port" in str(err.value) and str(listener) in str(err.value)
    # The core takes the lane port: re-pointed, no refusal.
    alloc = guard.PortAllocator(range(40000, 40002), answers=_never_answers)
    assert guard.check_rows("gamebox", rows, {}, range(40000, 40002), lambda n, p: True, alloc) == {
        "http_port": 40000}
    # Already the planned lane port: nothing to do.
    assert guard.check_rows("gamebox", [{**rows[0], "value": 40001}], {"http_port": 40001},
                            range(40000, 40002), repoint, alloc) == {}


def test_the_live_romm_port_is_refused_and_never_dialled(guard, monkeypatch) -> None:
    safety = guard._safety
    assert 7676 in safety.REFUSED_PORTS
    with pytest.raises(SystemExit):
        safety.check_port(7676)
    with pytest.raises(SystemExit):
        safety.check_url("http://127.0.0.1:7676/api")

    def boom(*_a, **_k):
        raise AssertionError("dialled a live port")

    monkeypatch.setattr(safety.socket, "create_connection", boom)
    assert safety.port_answers(7676) is True
    # A plugin whose default is the live port and can't move: refused, no dial.
    rows = [{"name": "http_port", "kind": "int", "default": 7676, "env_prefix": "ROMM_"}]
    with pytest.raises(SystemExit):
        guard.plan(guard.PluginSettings("romm", "ROMM_", rows), guard.PortAllocator(range(0)),
                   {}, "http://127.0.0.1:9", "http://127.0.0.1:9", "l3")


def test_lane_plugin_bands_dont_overlap(ft) -> None:
    """Every lane's plugin-port band is disjoint from every other lane's
    band and ports, from vt.py's ports and from every refused port."""
    vt_ports = {6392, 6393, 6434}
    owned: dict[int, str] = {}
    for name, lane in ft.LANES.items():
        for port in (lane["pg_port"], lane["web_port"], lane["feed_port"], lane["core_port"]):
            owned[port] = name
        for port in range(lane["mpd_ctrl"], lane["mpd_ctrl"] + 50):
            owned[port] = name
        for port in range(lane["mpd_http"], lane["mpd_http"] + 50):
            owned[port] = name
    seen: dict[int, str] = {}
    for name, lane in ft.LANES.items():
        band = ft._plugin_guard.lane_band(lane["plugin_ports"])
        assert len(band) == ft._plugin_guard.BAND_WIDTH
        for port in band:
            assert port not in seen, f"lane {name} band reuses {port} from {seen[port]}"
            assert port not in owned, f"lane {name} band hits {owned[port]}'s port {port}"
            assert port not in vt_ports
            assert port not in ft._safety.REFUSED_PORTS
            seen[port] = name
    for n in range(3, 10):
        assert ft.LANES[f"l{n}"]["plugin_ports"] == 7390 + 10 * (n - 3)
