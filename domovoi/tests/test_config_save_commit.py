"""Core settings: ``domovoi/.env`` is the commit point of a save. Nothing
(but an off switch, test_off_switches.py) is applied, listed as needing a restart or logged when the file can't be
written; the answer names every unsaved field. Setting text is capped.
No database (the internet-config box: fake auth, ``.env`` in tmp)."""

from __future__ import annotations

import pytest
from pydantic_settings import BaseSettings, SettingsConfigDict

from domovoi import config_env_writer as writer
from domovoi import reapply
from domovoi.config import settings
from domovoi.config_schema import FIELD_BY_NAME, MAX_SETTING_CHARS, coerce_and_validate
from domovoi.plugins_runtime.config_bridge import (
    ConfigFieldRejected,
    FieldSpec,
    PluginConfigRegistry,
)
from domovoi.tests.test_internet_config_api import _post, box  # noqa: F401 (fixture)
from domovoi.tests.test_web_plugin_settings import _run
from domovoi.tests.test_web_acoustid_key import (
    COMPONENTS,
    SETTINGS,
    _editable,
    _READ,
    _setup,
)

NOT_SAVED = "couldn't save the settings"
# One of each tier: hot, reapply, restart.
CHANGES = {"quiet_hours_start": "23:15", "log_level": "DEBUG", "mpd_host": "mpd.lan"}


@pytest.fixture
def ran(box, monkeypatch) -> list[str]:  # noqa: F811
    for name in CHANGES:
        monkeypatch.setattr(settings, name, getattr(settings, name))
    calls: list[str] = []
    monkeypatch.setattr(reapply, "_HOOKS", {"log_level": {"t": lambda: calls.append("log_level")}})
    return calls


def _tiers() -> None:
    assert [FIELD_BY_NAME[n].tier for n in CHANGES] == ["hot", "reapply", "restart"]


@pytest.mark.asyncio
async def test_a_failed_write_changes_nothing(box, ran, monkeypatch) -> None:  # noqa: F811
    _tiers()
    box["env"].write_text("MPD_HOST=old\n", encoding="utf-8")
    before = {n: getattr(settings, n) for n in CHANGES}

    def fail(src, dst):
        raise OSError("disk full at /home/someone/domovoi/.env")

    monkeypatch.setattr(writer.os, "replace", fail)
    body = await _post({
        "changes": {**CHANGES, "internet_access": "always", "log_level": "DEBUG"},
        "follow_internet": ["news_enabled"],
    })
    assert body["applied"] == body["restart_required"] == body["followed"] == []
    assert body["normalized"] == {}
    assert body["rejected"] == {
        n: NOT_SAVED for n in [*CHANGES, "__persist__", "internet_access", "news_enabled"]
    }
    assert {n: getattr(settings, n) for n in CHANGES} == before
    assert settings.internet_access == ""
    assert ran == [] and box["logged"] == []
    assert box["env"].read_text(encoding="utf-8") == "MPD_HOST=old\n"
    assert list(box["env"].parent.glob(".env.*")) == []


@pytest.mark.asyncio
async def test_values_go_live_only_after_the_file_is_in_place(box, ran, monkeypatch) -> None:  # noqa: F811
    seen: list[dict] = []
    before = {n: getattr(settings, n) for n in CHANGES}
    real = writer.os.replace

    def replace(src, dst):
        seen.append({n: getattr(settings, n) for n in CHANGES})
        real(src, dst)

    monkeypatch.setattr(writer.os, "replace", replace)
    body = await _post({"changes": CHANGES})
    assert seen == [before]
    assert body["rejected"] == {}
    assert body["applied"] == ["quiet_hours_start", "log_level"]
    assert body["restart_required"] == ["mpd_host"]
    assert (settings.quiet_hours_start, settings.log_level) == ("23:15", "DEBUG")
    assert settings.mpd_host == before["mpd_host"]
    assert ran == ["log_level"]


@pytest.mark.asyncio
async def test_an_unreadable_env_file_gets_the_fixed_sentence(box, ran) -> None:  # noqa: F811
    box["env"].write_bytes(b"BOT_NAME=\xff\xfe\n")
    body = await _post({"changes": {"bot_name": "Jeeves"}})
    assert body["rejected"]["bot_name"] == NOT_SAVED
    assert settings.bot_name != "Jeeves"


@pytest.mark.asyncio
async def test_too_long_a_text_is_refused_by_field(box, ran) -> None:  # noqa: F811
    body = await _post({"changes": {"bot_name": "x" * (MAX_SETTING_CHARS + 1),
                                    "log_level": "DEBUG"}})
    assert body["rejected"] == {"bot_name": "is too long (4096 characters at most)"}
    assert body["applied"] == ["log_level"]
    assert "BOT_NAME" not in box["env"].read_text(encoding="utf-8")


def test_the_longest_text_still_saves() -> None:
    spec = FIELD_BY_NAME["bot_name"]
    assert len(coerce_and_validate(spec, "x" * MAX_SETTING_CHARS)) == MAX_SETTING_CHARS


@pytest.mark.parametrize("bad", ["nan", "inf", "-inf", "1e999"])
def test_numbers_that_are_not_finite_are_refused(bad: str) -> None:
    for kind in ("int", "float"):
        spec = next(s for s in FIELD_BY_NAME.values() if s.type == kind)
        with pytest.raises(ValueError, match="expected a"):
            coerce_and_validate(spec, bad)


def test_nan_is_not_true() -> None:
    spec = next(s for s in FIELD_BY_NAME.values() if s.type == "bool")
    for bad in (float("nan"), float("inf")):
        with pytest.raises(ValueError, match="true or false"):
            coerce_and_validate(spec, bad)


class _Demo(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="DEMO_")
    name: str = "a"


def test_a_plugin_text_is_capped_too(tmp_path) -> None:
    registry = PluginConfigRegistry()
    env = tmp_path / "demo.env"
    registry.register("demo", _Demo, [FieldSpec(name="name", label="n", help="h", group="g")],
                      env_file=env)
    with pytest.raises(ConfigFieldRejected, match="too long"):
        registry.write_values("demo", {"name": "x" * (MAX_SETTING_CHARS + 1)})
    assert not env.exists()


def test_the_settings_page_says_once_that_nothing_changed() -> None:
    res = _run({"failed": {
        "files": [COMPONENTS, SETTINGS], "component": "ConfigPanel",
        "setup": _setup(),
        "api": {"GET /api/config/editable": _editable(is_set=True),
                "PATCH /api/config/editable": {
                    "applied": [], "restart_required": [],
                    "rejected": {"bot_name": NOT_SAVED, "__persist__": NOT_SAVED}}},
        "script": _READ + r"""
          h.render(); await w.__settle(h);
          const box = () => h.find((e) => e.type === 'input' && e.props.value === 'Domovoi');
          await h.type((e) => e === box(), 'Jeeves');
          await h.click((e) => e === save()); await w.__settle(h);
          return { alert: h.findAll((e) => e.props && e.props.role === 'alert').map((e) => w.__deep(e)),
                   words: h.text().join(' ') };
        """,
    }})["failed"]
    assert "Nothing changed" in " ".join(res["alert"])
    assert "__persist__" not in res["words"]
    assert "1 unsaved" in res["words"]
