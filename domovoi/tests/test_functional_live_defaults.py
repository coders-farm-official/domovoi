"""The throwaway harnesses never let a product default reach the live house.

A setting the harness leaves UNSET falls back to the product default, and
several of those defaults name the live house's ports (web 6369, core
6370, Postgres 6432, Ollama 11434). ``_safety.check_env`` only sees values
that are set, so an unset WEB_PORT once sent a throwaway core's away-chat
relay to 127.0.0.1:6369. These tests pin the rule:

* every env-read default in the product that names a live port is in
  ``_safety.LIVE_DEFAULT_KEYS`` (a new one fails here until it is listed
  and set by the harnesses);
* ``require_sandboxed`` refuses an env missing any of them, or naming a
  live port in one;
* ft.py's core and web envs and vt.py's core env set all of them.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
FT_DIR = ROOT / "tests" / "functional"
sys.path.insert(0, str(FT_DIR))

import _safety  # noqa: E402

LIVE = r"(?:6369|6370|6432|11434)"
# os.environ.get("KEY", "...6369...") / os.environ.get("KEY", "") or 6369
_ENV_DEFAULT = re.compile(
    r"""os\.environ\.get\(\s*["']([A-Z0-9_]+)["']\s*,\s*["'][^"']*\b""" + LIVE + r"""\b"""
    r"""|os\.environ\.get\(\s*["']([A-Z0-9_]+)["'][^)]*\)\s*or\s*\(?\s*["']?[^\n]*?\b""" + LIVE + r"""\b"""
)
# pydantic settings fields in domovoi/config.py: name: type = "...6432..." / = 6370
_SETTINGS_DEFAULT = re.compile(r"^\s{4}([a-z0-9_]+)\s*:\s*[^=\n]+=\s*[^\n#]*\b" + LIVE + r"\b", re.M)


def _product_files():
    for base in (ROOT / "domovoi", ROOT / "web" / "backend"):
        for p in base.rglob("*.py"):
            if "tests" in p.parts:
                continue
            yield p


def test_every_live_port_env_default_is_guarded():
    found: dict[str, str] = {}
    for p in _product_files():
        text = p.read_text(encoding="utf-8", errors="replace")
        for m in _ENV_DEFAULT.finditer(text):
            key = m.group(1) or m.group(2)
            found.setdefault(key, str(p.relative_to(ROOT)))
    cfg = (ROOT / "domovoi" / "config.py").read_text(encoding="utf-8")
    for m in _SETTINGS_DEFAULT.finditer(cfg):
        found.setdefault(m.group(1).upper(), "domovoi/config.py")
    assert {"WEB_PORT", "DOMOVOI_URL", "DATABASE_URL", "OLLAMA_URL", "CORE_PORT"} <= set(found), found
    missing = {k: v for k, v in found.items() if k not in _safety.LIVE_DEFAULT_KEYS}
    assert not missing, (
        "product defaults that name a live port but the harness does not force: "
        f"{missing}; add them to _safety.LIVE_DEFAULT_KEYS and set them in ft.py/vt.py"
    )


def _full_env(**over):
    env = {k: "http://127.0.0.1:9" for k in _safety.LIVE_DEFAULT_KEYS}
    env.update(CORE_PORT="8404", WEB_PORT="8400", WEB_HOST="127.0.0.1")
    env.update(over)
    return env


def test_require_sandboxed_accepts_a_full_env():
    _safety.require_sandboxed(_full_env(), "the core")


@pytest.mark.parametrize("key", _safety.LIVE_DEFAULT_KEYS)
def test_require_sandboxed_refuses_a_missing_key(key):
    env = _full_env()
    env.pop(key)
    with pytest.raises(SystemExit) as e:
        _safety.require_sandboxed(env, "the core")
    assert key in str(e.value)
    env[key] = "  "
    with pytest.raises(SystemExit):
        _safety.require_sandboxed(env, "the core")


@pytest.mark.parametrize("key,value", [
    ("DOMOVOI_URL", "http://localhost:6370"),
    ("OLLAMA_URL", "http://127.0.0.1:11434"),
    ("DATABASE_URL", "postgresql+asyncpg://u:p@localhost:6432/x"),
    ("WEB_PORT", "127.0.0.1:6369"),
])
def test_require_sandboxed_refuses_a_live_value(key, value):
    with pytest.raises(SystemExit):
        _safety.require_sandboxed(_full_env(**{key: value}), "the core")


def _args():
    return SimpleNamespace(
        whisper_model="tiny.en", whisper_device="cpu", whisper_compute_type=None,
        ollama_url="http://127.0.0.1:9", ollama_model="m", ollama_tool_model="m",
        env=None, internet="never",
    )


def test_ft_core_env_names_its_own_web(tmp_path, monkeypatch):
    for k in _safety.LIVE_DEFAULT_KEYS:
        monkeypatch.delenv(k, raising=False)
    import ft

    monkeypatch.setattr(ft, "seed_run_voices", lambda dom: dom / "piper_voices")
    env = ft.core_env(tmp_path, _args(), {})
    assert env["WEB_HOST"] == "127.0.0.1"
    assert env["WEB_PORT"] == str(ft.WEB_PORT)
    assert env["DOMOVOI_URL"] == ft.CORE_URL
    for k in _safety.LIVE_DEFAULT_KEYS:
        assert env[k].strip(), k


def test_ft_web_env_sets_every_guarded_key():
    text = (FT_DIR / "ft.py").read_text(encoding="utf-8")
    start = text.index("web_own = {")
    block = text[start:text.index("\n    }\n", start)]
    for k in _safety.LIVE_DEFAULT_KEYS:
        assert f'"{k}"' in block, k
    assert '_safety.require_sandboxed(env, "the web")' in text


def test_vt_core_env_sets_every_guarded_key():
    text = (FT_DIR / "vt.py").read_text(encoding="utf-8")
    start = text.index("def core_env(")
    block = text[start:text.index("\ndef internet_env(", start)]
    for k in _safety.LIVE_DEFAULT_KEYS:
        assert f'"{k}"' in block, k
    assert '_safety.require_sandboxed(env, "the core")' in block


def test_ft_core_probe_stays_on_loopback(tmp_path, monkeypatch):
    monkeypatch.delenv("CONNECTIVITY_PROBE_TARGET", raising=False)
    import ft

    monkeypatch.setattr(ft, "seed_run_voices", lambda dom: dom / "piper_voices")
    env = ft.core_env(tmp_path, _args(), {})
    assert env["CONNECTIVITY_PROBE_TARGET"] == "127.0.0.1:9"
    env = ft.core_env(tmp_path, _args(), {"CONNECTIVITY_PROBE_TARGET": "127.0.0.1:7349"})
    assert env["CONNECTIVITY_PROBE_TARGET"] == "127.0.0.1:7349"


def test_seed_never_prints_the_raw_pairing_token():
    """Seed results are printed to the console; the room's pairing token must
    not be in them (`ft.py room --token seeded` derives it instead)."""
    src = (FT_DIR / "ft.py").read_text(encoding="utf-8")
    assert '"pairing_token": raw_token' not in src
    assert '"pairing_token": seed_room_token(' not in src
    assert 'args.token == "seeded"' in src
