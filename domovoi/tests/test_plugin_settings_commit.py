"""Plugin settings: the env file is the commit point, every saved value
reads back exactly, and the Wake words form keeps what a refused create
was typed with. No database."""

from __future__ import annotations

import io
import os
import random
from pathlib import Path
from types import SimpleNamespace

import pytest
from dotenv import dotenv_values
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from domovoi import config_env_writer as writer
from domovoi.plugins_runtime.config_bridge import (
    ConfigNotSaved,
    FieldSpec,
    PluginConfigRegistry,
)
from domovoi.tests.test_web_plugin_settings import _run

HOSTILE = [
    "plain",
    "two words",
    "",
    "${HOME}",
    "a${PATH}b",
    "${UNSET_X:-fallback}",
    "$HOME",
    "$$",
    "$${x}",
    "${",
    "${:-$}{",
    "`id`",
    "$(id)",
    "'quoted'",
    "'",
    '"quoted"',
    '"',
    "it's ${x}",
    "a;reboot",
    "a&b|c>d<e",
    "#not a comment",
    "a #b",
    "a=b",
    "C:\\Users\\x\\new",
    "\\\\server\\share",
    "ends with \\",
    "ends with \\ and $\\",
    "\\'$",
    "\\n stays two characters $",
    "  padded  ",
    "~root",
    "café ☕ ${é}",
    "export X=1",
]


def _fuzz(count: int) -> list[str]:
    rng = random.Random(20261224)
    atoms = ["a", "1", " ", "$", "{", "}", "(", ")", "`", "'", '"', "\\", "#", "=", ":",
             "-", ";", "n", "é", "${", "\\\\"]
    return ["".join(rng.choice(atoms) for _ in range(rng.randint(1, 14))) for _ in range(count)]


def test_every_value_reads_back_exactly(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("X", "expanded")
    env = tmp_path / ".env"
    values = {f"v{i}": v for i, v in enumerate(HOSTILE + _fuzz(3000))}
    writer.write_env_values(values, env_path=env)
    read = dotenv_values(env)
    wrong = {v: read.get(k.upper()) for k, v in values.items() if read.get(k.upper()) != v}
    assert wrong == {}
    # A second save rewrites one line and leaves the others as they read.
    writer.write_env_values({"v0": "${HOME}"}, env_path=env)
    assert dotenv_values(env) == {**read, "V0": "${HOME}"}
    assert writer.get_value("v0", env) == "${HOME}"


def test_a_shell_or_compose_takes_a_dollar_or_backtick_literally(tmp_path) -> None:
    """Single-quoted is the one form all three readers take as written."""
    for value in ("$HOME", "a`id`b", "$(id)", "p$ss word"):
        assert writer._format_value(value) == f"'{value}'"
    for value in ("a;reboot", "a&b", "(x)"):
        assert writer._format_value(value) == f'"{value}"'
    assert writer._format_value("http://host:8080/a-b_c.d") == "http://host:8080/a-b_c.d"


@pytest.mark.parametrize("bad", ["a\nB=1", "a\rb", "a\tb", "a\x00b", "a\u2028b"])
def test_control_characters_are_refused_and_nothing_is_written(tmp_path, bad) -> None:
    env = tmp_path / ".env"
    with pytest.raises(ValueError):
        writer.write_env_values({"k": bad}, env_path=env)
    assert not env.exists()


class _Demo(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="DEMO_", extra="ignore")
    name: str = "before"
    token: SecretStr = SecretStr("")


SPECS = [
    FieldSpec(name="name", label="n", help="h", group="g", tier="reapply"),
    FieldSpec(name="token", label="t", help="h", group="g", kind="secret"),
]


@pytest.mark.parametrize("value", HOSTILE)
def test_a_plugin_value_survives_the_next_start(tmp_path, value) -> None:
    env = tmp_path / "demo.env"
    first = PluginConfigRegistry()
    first.register("demo", _Demo, SPECS, env_file=env)
    first.write_values("demo", {"name": value, "token": value})
    again = PluginConfigRegistry().register("demo", _Demo, SPECS, env_file=env)
    assert (again.name, again.token.get_secret_value()) == (value, value)


@pytest.mark.parametrize("step", ["fsync", "replace"])
def test_a_failed_write_changes_nothing(tmp_path, monkeypatch, step) -> None:
    env = tmp_path / "demo.env"
    registry = PluginConfigRegistry()
    live = registry.register("demo", _Demo, SPECS, env_file=env)
    ran: list[str] = []
    registry.on_reapply("demo", "name", lambda: ran.append(live.name))
    registry.write_values("demo", {"name": "saved"})
    on_disk = env.read_bytes()

    def boom(*a, **k):
        raise OSError(28, "No space left on device", str(env))

    monkeypatch.setattr(writer.os, step, boom)
    with pytest.raises(ConfigNotSaved) as caught:
        registry.write_values("demo", {"name": "lost", "token": "s3cret"})
    assert live.name == "saved" and live.token.get_secret_value() == ""
    assert env.read_bytes() == on_disk and ran == ["saved"]
    assert list(tmp_path.glob(".env.*")) == []
    assert str(caught.value) == "couldn't save the settings"


def test_the_save_is_applied_only_after_the_file_holds_it(tmp_path, monkeypatch) -> None:
    env = tmp_path / "demo.env"
    registry = PluginConfigRegistry()
    live = registry.register("demo", _Demo, SPECS, env_file=env)
    real = writer.os.replace
    seen: list[str] = []

    def replace(src, dst):
        seen.append(live.name)
        real(src, dst)

    monkeypatch.setattr(writer.os, "replace", replace)
    registry.write_values("demo", {"name": "after"})
    assert seen == ["before"] and live.name == "after"


def test_the_endpoint_says_nothing_was_saved(monkeypatch) -> None:
    import asyncio

    from domovoi import main
    from domovoi.plugins_runtime.config_bridge import PLUGIN_CONFIG

    def fail(slug, changes):
        raise ConfigNotSaved("couldn't save the settings")

    monkeypatch.setattr(PLUGIN_CONFIG, "write_values", fail)
    monkeypatch.setattr(main.app.state, "config_apply_lock", asyncio.Lock(), raising=False)
    body = SimpleNamespace(plugin="demo", changes={"name": "x"}, follow_internet=None)
    assert asyncio.run(main.admin_update_config(body)) == {
        "applied": [], "restart_required": [],
        "rejected": {"__persist__": "couldn't save the settings"},
    }


def test_the_file_browser_reads_a_plugin_folder_as_the_plugin_does(tmp_path, monkeypatch) -> None:
    from web.backend.api import files_security

    env = tmp_path / "plugins" / "demo.env"
    env.parent.mkdir()
    folder = "C:\\Users\\x\\My ${Books}"
    writer.write_env_values({"demo_library_dir": folder}, env_path=env)
    monkeypatch.setattr(files_security, "CONFIG_DIR", tmp_path)
    assert files_security._read_plugin_env("demo") == {"DEMO_LIBRARY_DIR": folder}


PERSIST_SCRIPT = r"""
  h.render();
  await h.settle();
  h.rerender();
  await h.type((el) => el.type === 'input' && el.props['aria-label'] === 'name', 'typed');
  await h.click((el) => el.type === 'button' && (el.text || '').includes('save settings'));
  h.rerender();
  return { text: h.findAll((el) => el.props && el.props.role === 'alert').map((el) => el.text),
           kept: h.plain(h.find((el) => el.type === 'input')).props.value };
"""

WAKE_SCRIPT = r"""
  h.render();
  await h.settle();
  h.rerender();
  const boxes = () => h.findAll((el) => el.type === 'input' && el.props.type !== 'checkbox')
    .map((el) => h.plain(el).props.value);
  const fill = async () => {
    await h.type((el) => el.type === 'input' && el.props.placeholder === 'Name (e.g. Hey Domovoi)', 'Hey Bob');
    await h.type((el) => el.type === 'input' && el.props['aria-label'] === 'spoken phrase', 'hey bob');
  };
  const create = () => h.submit((el) => el.type === 'form');
  await fill();
  await create();
  await h.settle();
  h.rerender();
  return { boxes: boxes(),
           alert: h.findAll((el) => el.props && el.props.role === 'alert').map((el) => el.text) };
"""


def test_a_save_that_could_not_be_written_is_said_and_the_text_kept() -> None:
    row = {"name": "name", "label": "name", "help": "h", "group": "G", "tier": "hot",
           "kind": "text", "choices": [], "min": None, "max": None, "value": "a", "plugin": "demo"}
    res = _run({"persist": {
        "files": ["web/static/components.jsx", "web/static/plugins.jsx"],
        "component": "PluginSettings",
        "props": {"slug": "demo", "rows": [row]},
        "fnProps": ["fire", "onSaved"],
        "api": {"PATCH /api/config/editable": {
            "applied": [], "restart_required": [],
            "rejected": {"__persist__": "couldn't save the settings"}}},
        "script": PERSIST_SCRIPT,
    }})["persist"]
    assert res["kept"] == "typed"
    assert "Nothing changed" in " ".join(res["text"])


def test_a_refused_wake_word_keeps_what_was_typed_and_says_why() -> None:
    why = "You already have a wake word with that name or one very like it; pick another name."
    res = _run({"wake": {
        "files": ["web/static/components.jsx", "web/static/settings.jsx"],
        "component": "WakeWordsPanel",
        "api": {"GET /api/wake-words": [], "GET /api/satellites": [],
                "GET /api/config": {}, "GET /api/wake-words/trainer": {"enabled": False},
                "POST /api/wake-words": {"__error": {"status": 409, "detail": {"detail": why}}}},
        "script": WAKE_SCRIPT,
    }})["wake"]
    assert res["boxes"][:2] == ["Hey Bob", "hey bob"]
    assert why in res["alert"]


def test_the_radio_proxy_encodes_the_state(monkeypatch) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "plugins" / "radio"))
    from domovoi.webkit import egress
    from domovoi_plugin_radio import web

    sent: list[str] = []

    async def post_admin(path, *, request=None, **kw):
        sent.append(path)
        return {}

    monkeypatch.setattr(egress, "internet_turned_off", lambda: False)
    router = web.build_router(SimpleNamespace(
        db_session_scope=None, core=SimpleNamespace(post_admin=post_admin)))
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    assert client.post("/fcc-import", params={"state": "CO&x=1#y ../"}).status_code == 200
    assert client.post("/fcc-import", params={"state": "CO"}).status_code == 200
    assert sent == ["fcc-import?state=CO%26x%3D1%23y+..%2F", "fcc-import?state=CO"]


def test_a_problem_report_knows_a_plugin_secret_as_typed(tmp_path, monkeypatch) -> None:
    from domovoi.help_desk import known

    monkeypatch.setattr(known.Path, "home", classmethod(lambda cls: tmp_path))
    env = tmp_path / ".domovoi" / "plugins" / "demo.env"
    env.parent.mkdir(parents=True)
    typed = ["abc\\def12345", "tok${x}en12345", "ends12345\\", "it's$ecret123", 'qu"ote12345']
    writer.write_env_values({f"demo_{i}_token": v for i, v in enumerate(typed)}, env_path=env)
    assert set(typed) <= set(known.secret_values())

    registry = PluginConfigRegistry()
    registry.register("demo", _Demo, SPECS, env_file=tmp_path / "other.env")
    registry.write_values("demo", {"token": "held-only-in-memory"})
    from domovoi.plugins_runtime import config_bridge

    monkeypatch.setattr(config_bridge, "PLUGIN_CONFIG", registry)
    assert "held-only-in-memory" in known.secret_values()
