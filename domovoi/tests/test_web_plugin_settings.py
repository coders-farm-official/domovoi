"""Plugin settings on the Plugins page, and Radio asking for the state.

The core has sent ``plugin_fields`` since the config bridge; no screen read
them. The Plugins page now draws them in the plugin's card and saves through
``PATCH /api/config/editable`` with ``plugin`` named, and the Stations
page's FCC import asks which state instead of pointing at an env variable.

The real JSX runs in ``jsx_interact_harness.js``.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from domovoi.plugins_runtime.config_bridge import FieldSpec, PluginConfigRegistry

REPO_ROOT = Path(__file__).resolve().parents[2]
HARNESS = Path(__file__).with_name("jsx_interact_harness.js")
STATIONS = "plugins/radio/web/static/stations.jsx"
API = "/api/plugins/radio"


def _field(name: str, kind: str, value, **extra) -> dict:
    return {"name": name, "label": name.replace("_", " "), "help": "h", "group": "G",
            "tier": "hot", "kind": kind, "choices": [], "min": None, "max": None,
            "value": value, "plugin": "demo", **extra}


FIELDS = [
    _field("interval", "int", 180, min=30),
    _field("token", "secret", "\u2022\u2022\u2022\u2022 set"),
    _field("pinned", "text", "a", set_in_environment=True),
]

SETTINGS_SCRIPT = r"""
  h.render();
  await h.settle();
  h.rerender();
  const inputs = () => h.findAll((el) => el.type === 'input').map((el) => h.plain(el).props);
  const before = inputs();
  await h.type((el) => el.type === 'input' && el.props['aria-label'] === 'interval', '240');
  await h.type((el) => el.type === 'input' && el.props['aria-label'] === 'token', 'new-token');
  await h.click((el) => el.type === 'button' && (el.text || '').includes('save settings'));
  const saved = h.calls.slice();
  await h.click((el) => el.type === 'button' && (el.text || '').includes('remove'));
  return { before, saved, after: h.calls.slice(saved.length), said: h.fnCalls };
"""

IMPORT_SCRIPT = r"""
  h.render();
  await h.settle();
  h.rerender();
  const press = (words) => h.click((el) => el.type === 'button' && (el.text || '').includes(words));
  await press('Import FCC FM');
  const asked = h.find((el) => el.type === 'select');
  const options = h.findAll((el) => el.type === 'option').length;
  const unchosen = h.plain(h.find((el) => el.type === 'button' && (el.text || '').includes('import stations')));
  await press('cancel');
  const afterCancel = h.calls.filter((c) => c.method !== 'GET').length;
  await press('Import FCC FM');
  await h.change((el) => el.type === 'select', 'CO');
  await press('import stations');
  return { asked: !!asked, options, unchosen, afterCancel,
           mutations: h.calls.filter((c) => c.method !== 'GET') };
"""


def _run(scenarios: dict) -> dict:
    node = shutil.which("node")
    assert node, "node is required to drive web/static JSX (see jsxcheck)"
    proc = subprocess.run(
        [node, str(HARNESS), str(REPO_ROOT), json.dumps(scenarios)],
        capture_output=True, text=True, encoding="utf-8", timeout=180,
    )
    assert proc.returncode == 0, proc.stderr
    res = json.loads(proc.stdout)
    for name in scenarios:
        assert "__harness_error" not in res[name], res[name].get("__harness_error")
    return res


@pytest.fixture(scope="module")
def outcome() -> dict:
    return _run({
        "settings": {
            "files": ["web/static/components.jsx", "web/static/plugins.jsx"],
            "component": "PluginSettings",
            "props": {"slug": "demo", "rows": FIELDS},
            "fnProps": ["fire", "onSaved"],
            "api": {"PATCH /api/config/editable":
                    {"applied": [], "restart_required": [], "rejected": {}}},
            "script": SETTINGS_SCRIPT,
        },
        "fcc": {
            "files": ["web/static/components.jsx", STATIONS],
            "component": "window.DomovoiPlugins.radio.pages.StationsPage",
            "setup": "globalThis.usePlayback = () => ({ available: true, playItems() {} });\n"
                     "globalThis.setTimeout = (fn) => { Promise.resolve().then(fn); return 0; };\n",
            "api": {"PATCH /api/config/editable": {"rejected": {}},
                    f"GET {API}/fcc-import": {"state": "done", "result":
                        {"state": "CO", "inserted": 2, "updated": 0}}},
            "script": IMPORT_SCRIPT,
        },
    })


def test_a_secret_is_never_shown_and_a_pinned_value_is_locked(outcome) -> None:
    inputs = {i["aria-label"]: i for i in outcome["settings"]["before"]}
    assert inputs["token"]["type"] == "password"
    assert inputs["token"]["value"] == ""
    assert inputs["pinned"]["disabled"] is True


def test_save_sends_only_what_changed_to_the_plugin(outcome) -> None:
    assert outcome["settings"]["saved"] == [{
        "method": "PATCH", "path": "/api/config/editable",
        "body": {"plugin": "demo", "changes": {"interval": "240", "token": "new-token"}},
    }]
    assert outcome["settings"]["after"][0]["body"] == {"plugin": "demo", "changes": {"token": ""}}


def test_the_fcc_import_asks_for_the_state(outcome) -> None:
    fcc = outcome["fcc"]
    assert fcc["asked"] and fcc["options"] > 50
    assert fcc["unchosen"]["props"]["disabled"] is True
    assert fcc["afterCancel"] == 0
    assert fcc["mutations"][:2] == [
        {"method": "PATCH", "path": "/api/config/editable",
         "body": {"plugin": "radio", "changes": {"market_state": "CO"}}},
        {"method": "POST", "path": f"{API}/fcc-import?state=CO", "body": {}},
    ]


def test_the_web_hop_forwards_the_plugin_name(monkeypatch) -> None:
    import asyncio

    from web.backend.api import config as web_config
    from web.backend.schemas import ConfigUpdateRequest

    sent = []

    async def _post(path, payload, headers=None):
        sent.append((path, payload))
        return 200, {}

    monkeypatch.setattr(web_config, "post_admin", _post)
    monkeypatch.setattr(web_config, "auth_forward_headers", lambda request: {})
    body = ConfigUpdateRequest(plugin="radio", changes={"market_state": "CO"})
    asyncio.run(web_config.patch_editable_config(body, request=None))
    assert sent == [("/v1/admin/config",
                     {"changes": {"market_state": "CO"}, "plugin": "radio"})]


class _Secretive(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SECRETIVE_", extra="ignore")
    token: SecretStr = SecretStr("")


def test_a_secretstr_is_saved_as_typed_and_env_pins_are_reported(tmp_path, monkeypatch) -> None:
    env = tmp_path / "s.env"
    spec = [FieldSpec(name="token", label="t", help="h", group="g", kind="secret")]
    registry = PluginConfigRegistry()
    registry.register("secretive", _Secretive, spec, env_file=env)
    monkeypatch.delenv("SECRETIVE_TOKEN", raising=False)
    registry.write_values("secretive", {"token": "s3cret-value"})
    assert "SECRETIVE_TOKEN=s3cret-value" in env.read_text(encoding="utf-8")
    row = registry.dashboard_group("secretive")[0]
    assert "s3cret" not in json.dumps(row) and row["set_in_environment"] is False
    monkeypatch.setenv("SECRETIVE_TOKEN", "from-outside")
    assert registry.dashboard_group("secretive")[0]["set_in_environment"] is True


def test_the_manual_map_holds_every_node_on_a_phone() -> None:
    """The stage's height follows the number of nodes: it was fixed for
    seven, and the thirteenth topic drew off the top of a phone."""
    res = _run({"map": {
        "files": ["web/static/manual.jsx"],
        "component": "(window.__um = { umRing, umDims, umStageHeight }, () => null)",
        "script": """
          const um = h.global('window').__um;
          const out = [];
          for (const W of [286, 343]) for (let n = 1; n <= 24; n++) {
            const d = um.umDims(W), H = um.umStageHeight(W, n);
            if (um.umRing(n, W, H, d).some((p) => Math.abs(p.y) + d.NH / 2 > H / 2)) out.push([W, n]);
          }
          return { out };
        """,
    }})
    assert res["map"]["out"] == []


def test_a_refused_save_never_quotes_a_secret(tmp_path) -> None:
    class Strict(BaseSettings):
        model_config = SettingsConfigDict(env_prefix="STRICT_", extra="ignore")
        token: str = ""

        @field_validator("token")
        @classmethod
        def _short(cls, v: str) -> str:
            if len(v) > 8:
                raise ValueError(f"too long: {v}")
            return v

    registry = PluginConfigRegistry()
    registry.register("strict", Strict, [FieldSpec(name="token", label="t", help="h",
                      group="g", kind="secret")], env_file=tmp_path / "s.env")
    typed = "abcdefgh" * 20
    with pytest.raises(ValueError, match="config rejected: token") as caught:
        registry.write_values("strict", {"token": typed})
    assert "abcdefgh" not in str(caught.value)


def test_the_import_still_runs_before_there_is_an_admin_password() -> None:
    res = _run({"fresh": {
        "files": ["web/static/components.jsx", STATIONS],
        "component": "window.DomovoiPlugins.radio.pages.StationsPage",
        "setup": "globalThis.usePlayback = () => ({ available: true, playItems() {} });\n"
                 "globalThis.setTimeout = (fn) => { Promise.resolve().then(fn); return 0; };\n",
        "api": {"PATCH /api/config/editable": {"__error": {"status": 501}},
                f"GET {API}/fcc-import": {"state": "done", "result":
                    {"state": "CO", "inserted": 2, "updated": 0}}},
        "script": IMPORT_SCRIPT,
    }})
    assert res["fresh"]["mutations"][1]["path"] == f"{API}/fcc-import?state=CO"
