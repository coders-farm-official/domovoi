"""The on-demand functional test tools (tests/functional) never target a real house.

A real Domovoi answers on 6369 (dashboard), 6370 (core), 6432 (Postgres)
and 11434 (Ollama). tests/functional/_safety.py refuses those ports on any
host, and no tool may name one as a default target. Files only: no Docker,
database or network.
"""

from __future__ import annotations

import ast
import importlib.util
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SUITE = REPO_ROOT / "tests" / "functional"
LIVE = (6369, 6370, 6432, 11434)
# The README documents the refused ports and _safety.py defines them; every
# other file must not mention them at all.
MAY_NAME_LIVE_PORTS = {"README.md", "_safety.py"}
RUN_DIRS = {"runs", "runs-mobile", "voice-runs", "rs-runs", "android-runs", "cache", "__pycache__"}


def _load_safety():
    spec = importlib.util.spec_from_file_location("functional_safety", SUITE / "_safety.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def safety():
    return _load_safety()


def test_the_live_ports_are_the_refused_set(safety) -> None:
    assert safety.LIVE_PORTS == frozenset(LIVE)


@pytest.mark.parametrize("port", LIVE)
def test_each_live_port_is_refused(safety, port: int) -> None:
    with pytest.raises(SystemExit):
        safety.check_port(port)
    with pytest.raises(SystemExit):
        safety.check_port(str(port))
    for url in (f"http://127.0.0.1:{port}", f"ws://localhost:{port}/v1/stream/x",
                f"http://192.168.1.20:{port}/v1/health", f"postgresql+asyncpg://u:p@db.example:{port}/x",
                f"10.0.2.2:{port}", f"[::1]:{port}"):
        with pytest.raises(SystemExit):
            safety.check_url(url)
    with pytest.raises(SystemExit):
        safety.check_env({"OLLAMA_URL": f"http://127.0.0.1:{port}"})
    with pytest.raises(SystemExit):
        safety.check_env({"OUTBOUND_ALLOW_HOSTS": f"127.0.0.1:6391,example.test:{port}"})


def test_throwaway_ports_pass(safety) -> None:
    for port in (6390, 6391, 6392, 6393, 6394, 6434, 6435, 6636, 6690, 6694, 9):
        assert safety.check_port(port) == port
        assert safety.check_url(f"http://127.0.0.1:{port}/x")
    assert safety.check_url("http://example.test/")          # scheme default port 80
    safety.check_env({"OLLAMA_URL": "http://127.0.0.1:9", "MUSIC_DIR": "/home/alex/Music",
                      "OUTBOUND_ALLOW_HOSTS": "127.0.0.1:6391"})


def _suite_files() -> list[Path]:
    out = []
    for p in sorted(SUITE.rglob("*")):
        if p.is_file() and not (RUN_DIRS & set(p.relative_to(SUITE).parts)):
            out.append(p)
    return out


def test_the_suite_exists() -> None:
    names = {p.name for p in _suite_files()}
    assert {"_safety.py", "ft.py", "vt.py", "rs.py", "at.py", "README.md"} <= names


def test_no_tool_names_a_live_port() -> None:
    """No file but the README and _safety.py mentions 6369/6370/6432/11434,
    so none can carry one as a default target, URL or example."""
    pattern = re.compile(r"(?<![0-9])(" + "|".join(str(p) for p in LIVE) + r")(?![0-9])")
    found = []
    for p in _suite_files():
        if p.name in MAY_NAME_LIVE_PORTS:
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        for m in pattern.finditer(text):
            line = text.count("\n", 0, m.start()) + 1
            found.append(f"{p.relative_to(REPO_ROOT).as_posix()}:{line}: {m.group(1)}")
    assert not found, "a live-house port in the functional tools:\n" + "\n".join(found)


def test_safety_names_live_ports_only_in_its_definition() -> None:
    """_safety.py's code uses the numbers only to build LIVE_PORTS (its
    docstrings may name them; they are text, not targets)."""
    tree = ast.parse((SUITE / "_safety.py").read_text(encoding="utf-8"))
    inside = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "LIVE_PORTS" for t in node.targets):
            inside |= {id(n) for n in ast.walk(node)}
    stray = [n.lineno for n in ast.walk(tree)
             if isinstance(n, ast.Constant) and type(n.value) is int and n.value in LIVE
             and id(n) not in inside]
    assert not stray, f"a live port outside LIVE_PORTS in _safety.py, line(s) {stray}"
    assert inside, "LIVE_PORTS assignment not found"


@pytest.mark.parametrize("tool", ["ft.py", "vt.py", "rs.py", "at.py"])
def test_every_tool_uses_the_safety_helper(tool: str) -> None:
    text = (SUITE / tool).read_text(encoding="utf-8")
    assert "import _safety" in text and "_safety.check_" in text, tool

def test_every_ft_lane_is_disjoint_and_clear_of_live_ports() -> None:
    """Parallel board agents each run their own ft.py lane: no two lanes may
    share a port or a container name, and none may touch a live port."""
    import importlib.util
    import sys as _sys
    here = Path(__file__).resolve().parents[2] / "tests" / "functional"
    _sys.path.insert(0, str(here))
    try:
        spec = importlib.util.spec_from_file_location("ft_lanes_probe", here / "ft.py")
        ft = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ft)
        safety = ft._safety
    finally:
        _sys.path.remove(str(here))
    assert {"web", "mobile", *(f"l{n}" for n in range(3, 10))} <= set(ft.LANES)
    seen_ports: dict[int, str] = {}
    seen_names: set[str] = set()
    for name, lane in ft.LANES.items():
        ports = [lane["pg_port"], lane["web_port"], lane["feed_port"], lane["core_port"]]
        ports += [lane["mpd_ctrl"] + 39, lane["mpd_http"] + 39]      # the seeded room's pair
        for port in ports:
            safety.check_port(port, f"lane {name}")
            assert port not in seen_ports, f"lane {name} reuses {port} from {seen_ports.get(port)}"
            seen_ports[port] = name
        for key in ("pg_container", "mpd_prefix", "runs"):
            assert lane[key] not in seen_names, (name, key)
            seen_names.add(lane[key])
    for n in range(3, 10):
        lo, hi = ft.LANES[f"l{n}"]["mpd_ctrl"], ft.LANES[f"l{n}"]["mpd_ctrl"] + 49
        for other in ("web", "mobile"):
            assert not lo <= ft.LANES[other]["mpd_ctrl"] <= hi


def test_throwaway_cores_name_their_own_port() -> None:
    """A throwaway core that isn't told its port believes it is the live
    core's and hands the room's MPD container player-relay URLs there."""
    here = Path(__file__).resolve().parents[2] / "tests" / "functional"
    for name in ("ft.py", "vt.py"):
        src = (here / name).read_text(encoding="utf-8")
        assert '"CORE_PORT": str(CORE_PORT)' in src, name
        assert '"LETTA_TOOL_CALLBACK_URL": f"http://host.docker.internal:{CORE_PORT}"' in src, name
