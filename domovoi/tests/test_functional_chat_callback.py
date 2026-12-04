"""ft.py and vt.py seed the core's chat-callback secret and expose it.

``POST /v1/admin/chat-tool`` needs ``X-Chat-Callback`` with the secret the
core holds in memory for this boot. The harness picks it, seeds it through
the core's boot body (no product change) and hands it, by environment only,
to a loopback relay; it is never written to current.json or any file.
These tests boot nothing: the seed is checked in a bare interpreter that
imports only ``domovoi.admin_auth``.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

SUITE = Path(__file__).resolve().parents[2] / "tests" / "functional"
REPO = Path(__file__).resolve().parents[2]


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
def cb():
    return _load("functional_chat_callback_probe", "_chat_callback.py")


@pytest.fixture(scope="module")
def ft():
    return _load("ft_chat_callback_probe", "ft.py")


@pytest.fixture(scope="module")
def vt():
    return _load("vt_chat_callback_probe", "vt.py")


def test_the_header_and_path_match_the_product(cb) -> None:
    from domovoi.admin_auth import CHAT_CALLBACK_HEADER

    assert cb.HEADER == CHAT_CALLBACK_HEADER
    main_src = (REPO / "domovoi" / "main.py").read_text(encoding="utf-8")
    assert f'"{cb.PATH}"' in main_src


def test_the_boot_prefix_seeds_the_secret_and_drops_the_env_key(cb) -> None:
    secret = cb.new_secret()
    assert len(secret) == 64
    code = (cb.boot_prefix()
            + "import domovoi.admin_auth as a; import os; "
            f"print(a.chat_callback_secret()); print(os.environ.get({cb.ENV_KEY!r}, 'GONE'))")
    env = {**os.environ, cb.ENV_KEY: secret}
    r = subprocess.run([sys.executable, "-c", code], cwd=str(REPO), env=env,
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]
    assert r.stdout.split() == [secret, "GONE"]


def test_without_the_env_key_the_core_mints_its_own(cb) -> None:
    code = cb.boot_prefix() + "import domovoi.admin_auth as a; print(len(a.chat_callback_secret()))"
    env = {k: v for k, v in os.environ.items() if k != cb.ENV_KEY}
    r = subprocess.run([sys.executable, "-c", code], cwd=str(REPO), env=env,
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]
    assert r.stdout.strip() == "64"


def test_both_boot_bodies_start_with_the_seed(cb, ft, vt) -> None:
    for body in (ft.core_boot("127.0.0.1"), vt.CORE_BOOT):
        assert body.startswith(cb.boot_prefix())
        compile(body, "<core boot>", "exec")
        assert "uvicorn.run('domovoi.main:app'" in body


@pytest.mark.parametrize("text, want", [
    ('{"tool": "play_music"}', {"tool": "play_music", "args": {}}),
    ('{"tool": "t", "args": {"q": 1}}', {"tool": "t", "args": {"q": 1}}),
    ('{"tool": "t", "args": null}', {"tool": "t", "args": {}}),
])
def test_parse_body_accepts(cb, text: str, want: dict) -> None:
    assert cb.parse_body(text) == want


@pytest.mark.parametrize("text", ["not json", "[]", '{"args": {}}', '{"tool": ""}',
                                  '{"tool": "t", "args": [1]}'])
def test_parse_body_refuses(cb, text: str) -> None:
    with pytest.raises(SystemExit):
        cb.parse_body(text)


def test_post_via_relay_needs_a_recorded_relay(cb) -> None:
    with pytest.raises(SystemExit, match="no chat relay"):
        cb.post_via_relay(None, {"tool": "x", "args": {}})
    with pytest.raises(SystemExit, match="not loopback"):
        cb.post_via_relay("http://192.0.2.1:1/chat-tool", {"tool": "x", "args": {}})


def test_the_relay_cmd_refuses_a_non_loopback_core(cb) -> None:
    with pytest.raises(SystemExit, match="not a loopback core"):
        cb.relay_cmd(1, "http://192.0.2.1:7304")
    argv = cb.relay_cmd(7306, "http://127.0.0.1:7304")
    assert argv[-4:] == ["--port", "7306", "--core", "http://127.0.0.1:7304"]


def test_the_relay_adds_the_header_and_forwards_to_its_core(cb) -> None:
    """A fake core on a random loopback port records what the relay sends;
    a relay handler (in-process) forwards a client body to it."""
    import http.server
    import threading

    seen = {}

    class FakeCore(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):  # noqa: N802
            n = int(self.headers.get("content-length") or 0)
            seen["path"] = self.path
            seen["header"] = self.headers.get(cb.HEADER)
            seen["body"] = self.rfile.read(n)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"reply": "ok"}')

    core = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeCore)
    relay = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), cb.make_handler(f"http://127.0.0.1:{core.server_port}", "s3cr3t"))
    for srv in (core, relay):
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        status, text = cb.post_via_relay(cb.relay_url(relay.server_port),
                                         {"tool": "t", "args": {"q": 1}}, timeout=10)
        assert status == 200 and "ok" in text
        assert seen["path"] == cb.PATH and seen["header"] == "s3cr3t"
        assert b'"tool": "t"' in seen["body"]
    finally:
        core.shutdown()
        relay.shutdown()


def test_no_tool_writes_the_secret_to_current_json() -> None:
    """The secret reaches the core and the relay by environment only."""
    for name in ("ft.py", "vt.py"):
        src = (SUITE / name).read_text(encoding="utf-8")
        assert '"chat_callback":' not in src, name
        assert '"chat_tool_url": _chat_callback.relay_url(CHAT_RELAY_PORT)' in src, name


def test_both_tools_have_the_subcommand(ft, vt) -> None:
    for mod in (ft, vt):
        args = mod.build_parser().parse_args(["chat-tool", '{"tool": "x"}'])
        assert args.fn.__name__ == "cmd_chat_tool"
