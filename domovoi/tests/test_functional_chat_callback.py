"""ft.py and vt.py seed the core's chat-callback secret and expose it.

``POST /v1/admin/chat-tool`` needs ``X-Chat-Callback`` with the secret the
core holds in memory for this boot. The harness picks it, seeds it through
the core's boot body (no product change) and records it in current.json.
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


def test_headers_need_a_recorded_secret(cb) -> None:
    with pytest.raises(SystemExit, match="no chat-callback secret"):
        cb.headers(None)
    assert cb.headers("abc")[cb.HEADER] == "abc"


def test_both_tools_have_the_subcommand(ft, vt) -> None:
    for mod in (ft, vt):
        args = mod.build_parser().parse_args(["chat-tool", '{"tool": "x"}'])
        assert args.fn.__name__ == "cmd_chat_tool"
