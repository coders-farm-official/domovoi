"""Off switches work when domovoi/.env can't be written
(domovoi/off_switches.py): live at once, said to be unsaved, retried, and
back after a restart if never saved. Turning something on, or any other
change, still needs the write. No database."""

from __future__ import annotations

import asyncio

import pytest

from domovoi import ai_features, config_env_writer as writer, egress, live_env, off_switches
from domovoi import reapply
from domovoi.config import Settings, settings
from domovoi.config_schema import FIELD_BY_NAME
from domovoi.tests.test_internet_config_api import _post, box  # noqa: F401 (fixture)
from domovoi.tests.test_web_acoustid_key import COMPONENTS, SETTINGS, _editable, _READ, _setup
from domovoi.tests.test_web_plugin_settings import _run

#: name -> (the on/looser value, the off/safer value)
CASES: dict[str, tuple[object, object]] = {
    **{name: (not safe, safe) for name, safe in off_switches.SAFE_BOOL.items()},
    "dropin_accept_mode": ("auto", "ring"),
    "home_problems_visibility": ("everyone", "admins"),
}


@pytest.fixture
def house(box, monkeypatch):  # noqa: F811
    """The internet-config box with every off switch turned on, and a
    ``disk`` whose writes can be made to fail."""
    for name in [*CASES, "internet_access"]:
        monkeypatch.delenv(name.upper(), raising=False)
        monkeypatch.setattr(settings, name, getattr(settings, name))
    # The suite pins the internet answer; these tests read it for real.
    monkeypatch.setattr(egress, "_overrides", [])
    monkeypatch.setattr(ai_features, "_overrides", [])
    monkeypatch.setattr(off_switches, "_HELD", {})
    monkeypatch.setattr(off_switches, "_retry_task", None)
    monkeypatch.setattr(off_switches, "RETRY_SEC", 3600.0)
    monkeypatch.setattr(reapply, "_HOOKS", {})
    real = writer.os.replace
    disk = {"full": False}

    def replace(src, dst):
        if disk["full"]:
            raise OSError("disk full")
        real(src, dst)

    monkeypatch.setattr(writer.os, "replace", replace)
    box["disk"] = disk
    return box


def _saved(box, name: str) -> str | None:
    return writer.get_value(name, env_path=box["env"])


def _set_up(house, name: str, value: object) -> None:
    writer.write_env_values({name: value}, env_path=house["env"])
    setattr(settings, name, value)
    house["disk"]["full"] = True


def test_every_off_switch_is_a_live_setting() -> None:
    for name in CASES:
        assert FIELD_BY_NAME[name].tier != "restart", name
        assert name in Settings.model_fields


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(CASES))
async def test_the_off_switch_works_when_the_write_fails(house, name: str) -> None:
    on, off = CASES[name]
    _set_up(house, name, on)
    before = house["env"].read_text(encoding="utf-8")
    body = await _post({"changes": {name: off}})
    assert getattr(settings, name) == off
    assert body["off_unsaved"] == [name]
    assert name in body["applied"]
    assert "couldn't be saved" in body["rejected"][name]
    assert "at the next restart" in body["rejected"][name]
    assert body["rejected"]["__persist__"] == "couldn't save the settings"
    assert body["restart_required"] == []
    assert off_switches.held_all() == {name: off}
    # A restart now reads the file, so the saved value comes back.
    assert house["env"].read_text(encoding="utf-8") == before
    assert getattr(Settings(_env_file=house["env"]), name) == on

    # Asked again with the disk still full: said the same way.
    assert (await _post({"changes": {name: off}}))["off_unsaved"] == [name]

    house["disk"]["full"] = False
    body = await _post({"changes": {name: off}})
    assert body["off_unsaved"] == [] and body["rejected"] == {}
    assert off_switches.held_all() == {}
    assert getattr(Settings(_env_file=house["env"]), name) == off


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(CASES))
async def test_a_failed_write_never_turns_it_back_on(house, name: str) -> None:
    on, off = CASES[name]
    _set_up(house, name, off)
    body = await _post({"changes": {name: on}})
    assert getattr(settings, name) == off
    assert body["off_unsaved"] == [] and body["applied"] == []
    assert body["rejected"][name] == "couldn't save the settings"
    assert off_switches.held_all() == {}


@pytest.mark.asyncio
async def test_one_save_with_both_takes_only_the_off(house) -> None:
    _set_up(house, "dropin_enabled", True)
    settings.calls_away_enabled = False
    hours = settings.quiet_hours_start
    body = await _post({"changes": {"dropin_enabled": False, "calls_away_enabled": True,
                                    "quiet_hours_start": "01:23"}})
    assert body["off_unsaved"] == body["applied"] == ["dropin_enabled"]
    assert settings.calls_away_enabled is False and settings.quiet_hours_start == hours
    assert body["rejected"]["calls_away_enabled"] == "couldn't save the settings"
    assert house["logged"] == ["[ui] update config dropin_enabled"]


@pytest.mark.asyncio
async def test_internet_no_holds_for_every_reader(house, monkeypatch) -> None:
    writer.write_env_values({"internet_access": "always"}, env_path=house["env"])
    monkeypatch.setattr(settings, "internet_access", "always")
    monkeypatch.setattr(settings, "music_alias_fetch_enabled", True)
    assert egress.policy() == "always"
    ran: list[str] = []
    reapply.on_reapply("internet_access", lambda: ran.append(egress.policy()), key="t")
    house["disk"]["full"] = True
    body = await _post({"changes": {"internet_access": "never"}})
    assert settings.internet_access == "never" and egress.policy() == "never"
    assert ran == ["never"]
    assert settings.music_alias_fetch_enabled is False
    assert body["off_unsaved"] == ["internet_access"]
    assert body["rejected"]["internet_access"].startswith("The internet is off now")
    assert body["restart_required"] == []
    # The next boot reads the file.
    assert egress.read_policy(house["env"], environ={}) == "always"

    # Neither "sometimes" nor "always" gets through a failed write.
    for loose in ("sometimes", "always"):
        body = await _post({"changes": {"internet_access": loose}})
        assert settings.internet_access == "never" == egress.policy()
        assert body["rejected"]["internet_access"] == "couldn't save the settings"

    house["disk"]["full"] = False
    body = await _post({"changes": {"internet_access": "always"}})
    assert body["rejected"] == {} and egress.policy() == "always"
    assert off_switches.held_all() == {}


@pytest.mark.asyncio
async def test_sometimes_needs_the_write(house, monkeypatch) -> None:
    monkeypatch.setattr(settings, "internet_access", "always")
    house["disk"]["full"] = True
    body = await _post({"changes": {"internet_access": "sometimes"}})
    assert settings.internet_access == "always" and body["off_unsaved"] == []


@pytest.mark.asyncio
async def test_ai_off_and_always_allow_off_reach_the_env_readers(house) -> None:
    writer.write_env_values({"ai_features": True, "lookup_always_allow": True}, env_path=house["env"])
    settings.ai_features = settings.lookup_always_allow = True
    house["disk"]["full"] = True
    await _post({"changes": {"ai_features": False, "lookup_always_allow": False}})
    assert ai_features.enabled() is False
    assert live_env.flag("lookup_always_allow", True) is False


@pytest.mark.asyncio
async def test_the_retry_saves_it_once_the_disk_is_back(house, monkeypatch) -> None:
    monkeypatch.setattr(off_switches, "RETRY_SEC", 0.01)
    _set_up(house, "dropin_enabled", True)
    await _post({"changes": {"dropin_enabled": False}})
    await asyncio.sleep(0.05)
    assert off_switches.held_all() == {"dropin_enabled": False}
    house["disk"]["full"] = False
    await asyncio.wait_for(off_switches._retry_task, 2)
    assert off_switches.held_all() == {}
    assert _saved(house, "dropin_enabled") == "false"


def test_the_retry_never_writes_over_a_newer_value(house) -> None:
    off_switches.hold("dropin_enabled", False)
    settings.dropin_enabled = True  # turned on by another path since
    assert off_switches.save_held(settings) is True
    assert off_switches.held_all() == {} and _saved(house, "dropin_enabled") is None


@pytest.mark.asyncio
async def test_the_web_process_holds_it_as_soon_as_it_forwards_the_save(house, monkeypatch) -> None:
    from web.backend.api import config as config_api

    async def post_admin(path, body, **kw):
        return 200, {"applied": ["internet_access"], "off_unsaved": ["internet_access"]}

    writer.write_env_values({"internet_access": "always"}, env_path=house["env"])
    monkeypatch.setattr(config_api, "post_admin", post_admin)
    monkeypatch.setattr(config_api, "auth_forward_headers", lambda r: {})
    body = config_api.ConfigUpdateRequest(changes={"internet_access": "never"})
    await config_api.patch_editable_config(body, request=None)
    assert egress.policy() == "never"
    # ...and lets go as soon as a later save is taken.
    off_switches.note_answer({}, {"applied": ["internet_access"], "off_unsaved": []})
    assert egress.policy() == "always"


@pytest.mark.asyncio
async def test_a_new_internet_answer_leaves_a_held_off_switch_off(house, monkeypatch) -> None:
    name = "music_popularity_enabled"
    monkeypatch.setattr(settings, "internet_access", "always")
    monkeypatch.setattr(settings, name, True)
    house["disk"]["full"] = True
    await _post({"changes": {name: False}})
    house["disk"]["full"] = False  # back, before the retry has run
    await _post({"changes": {"internet_access": "sometimes"}})
    assert getattr(settings, name) is False
    assert off_switches.save_held(settings) is True and _saved(house, name) == "false"


@pytest.mark.asyncio
async def test_the_house_check_keeps_saying_it(house) -> None:
    from domovoi import house_check

    assert await house_check.check_unsaved_settings(admin=True) is None
    off_switches.hold("friend_houses_enabled", False)
    check = await house_check.check_unsaved_settings(admin=True)
    assert check.tone == house_check.WARN and "Friend Houses" in check.text
    member = await house_check.check_unsaved_settings(admin=False)
    assert "Friend Houses" not in member.text


def test_the_web_process_takes_only_off_values(house) -> None:
    from web.backend import domovoi_client

    before = domovoi_client.get_cached_snapshot()
    try:
        domovoi_client.set_cached_snapshot({"held_off": {
            "internet_access": "never", "ai_features": True, "dropin_accept_mode": "auto",
            "database_url": "x"}})
        assert off_switches.held_all() == {"internet_access": "never"}
        domovoi_client.set_cached_snapshot(None)  # an unanswered poll keeps it
        assert egress.policy() == "never"
        domovoi_client.set_cached_snapshot({})
        assert off_switches.held_all() == {}
    finally:
        domovoi_client.set_cached_snapshot(before)


def test_the_settings_page_says_what_is_off_but_unsaved() -> None:
    said = off_switches.words("dropin_enabled", False)
    res = _run({"failed": {
        "files": [COMPONENTS, SETTINGS], "component": "ConfigPanel",
        "setup": _setup(),
        "api": {"GET /api/config/editable": _editable(is_set=True),
                "PATCH /api/config/editable": {
                    "applied": ["bot_name"], "restart_required": [], "off_unsaved": ["bot_name"],
                    "rejected": {"bot_name": said, "__persist__": "couldn't save the settings"}}},
        "script": _READ + r"""
          h.render(); await w.__settle(h);
          const box = () => h.find((e) => e.type === 'input' && e.props.value === 'Domovoi');
          await h.type((e) => e === box(), 'Jeeves');
          await h.click((e) => e === save()); await w.__settle(h);
          return { alert: h.findAll((e) => e.props && e.props.role === 'alert').map((e) => w.__deep(e)),
                   words: h.text().join(' ') };
        """,
    }})["failed"]
    words = " ".join(res["alert"])
    assert "Off now" in words and "Nothing changed" not in words
    assert "rejected:" not in res["words"]
