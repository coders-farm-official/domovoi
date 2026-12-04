"""`ft.py down` stops the run's real processes, not just the pids it recorded.

Under a venv on Windows, ``Scripts\\python.exe`` is a launcher and the real
interpreter is its child; ft.py records the launcher. `down` therefore also
stops whatever listens on the lane's own ports. These tests use only a port
the test picks itself (a random free loopback port), never a live one.
"""

from __future__ import annotations

import importlib.util
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

SUITE = Path(__file__).resolve().parents[2] / "tests" / "functional"


@pytest.fixture(scope="module")
def ft():
    sys.path.insert(0, str(SUITE))
    try:
        spec = importlib.util.spec_from_file_location("ft_down_probe", SUITE / "ft.py")
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        sys.modules["ft_down_probe"] = module
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(SUITE))


NETSTAT = """
Active Connections

  Proto  Local Address          Foreign Address        State           PID
  TCP    0.0.0.0:135            0.0.0.0:0              LISTENING       1188
  TCP    127.0.0.1:7304         0.0.0.0:0              LISTENING       4242
  TCP    0.0.0.0:7300           0.0.0.0:0              ABHOEREN        5151
  TCP    127.0.0.1:7301         127.0.0.1:50123        ESTABLISHED     6262
  TCP    127.0.0.1:50123        127.0.0.1:7301         ESTABLISHED     7373
  TCP    [::1]:7301             [::]:0                 LISTENING       8484
  TCP    0.0.0.0:7304           0.0.0.0:0              LISTENING       4
"""


def test_netstat_listeners_are_parsed_for_the_lane_ports_only(ft) -> None:
    got = ft.parse_netstat_listeners(NETSTAT, [7300, 7301, 7304])
    # LISTENING in any locale (foreign *:0), IPv6 too; never a connected
    # socket, never another port, never the System process.
    assert got == {7304: {4242}, 7300: {5151}, 7301: {8484}}


def test_the_lane_process_ports_are_the_lanes_own(ft) -> None:
    # The chat-tool relay (it holds the run's chat-callback secret in memory)
    # is a lane process too: `down` stops it.
    assert set(ft.LANE_PROCESS_PORTS) == {ft.WEB_PORT, ft.FEED_PORT, ft.CORE_PORT, ft.CHAT_RELAY_PORT}
    for port in ft.LANE_PROCESS_PORTS:
        ft._safety.check_port(port)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _answers(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


@pytest.mark.skipif(os.name != "nt" and not __import__("shutil").which("lsof"),
                    reason="needs netstat (Windows) or lsof")
def test_down_stops_an_orphaned_child_that_holds_a_lane_port(ft, tmp_path) -> None:
    """A launcher-shaped pair: the recorded pid starts the real server as a
    child. Kill only the recorded pid (the leak), then the sweep must stop
    the child that still listens."""
    port = _free_port()
    # Accepts and closes, so the probes never fill its backlog.
    child = (f"import socket,time; s=socket.socket(); s.bind(('127.0.0.1',{port})); s.listen(16); "
             "t=time.time()\nwhile time.time()-t<120: s.accept()[0].close()")
    parent = (f"import subprocess,sys,time; subprocess.Popen([sys.executable,'-c',{child!r}]); "
              "time.sleep(120)")
    launcher = ft.start_detached([sys.executable, "-c", parent], cwd=tmp_path, env=os.environ.copy(),
                                 log_path=tmp_path / "launcher.log")
    try:
        deadline = time.time() + 90            # two interpreter starts on a busy PC
        while not _answers(port):
            log = tmp_path / "launcher.log"
            assert time.time() < deadline, (
                "the test server never came up: "
                + (log.read_text(errors="replace")[-500:] if log.exists() else "no log"))
            time.sleep(0.2)
        held = ft.listening_pids([port])
        assert held and launcher not in held[port], "the listener is the child, not the recorded pid"
        # The leak: the recorded pid dies, its child keeps the port.
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(launcher), "/F"], capture_output=True)
        else:
            os.kill(launcher, 9)
        time.sleep(0.5)
        assert _answers(port)
        assert ft.stop_lane_processes([launcher], ports=(port,), timeout=15.0) == []
        assert not _answers(port)
        assert ft.listening_pids([port]) == {}
    finally:
        for pids in ft.listening_pids([port]).values():
            for pid in pids:
                ft.kill_tree(pid)
        ft.kill_tree(launcher)
