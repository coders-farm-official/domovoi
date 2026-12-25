"""Off switches work when domovoi/.env can't be written
(domovoi/off_switches.py): live at once, said to be unsaved, retried, and
back after a restart if never saved. Turning something on, or any other
change, still needs the write. No database."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from domovoi import ai_features, config_env_writer as writer, egress, live_env, off_switches
from domovoi import reapply
from domovoi.config import Settings, settings
from domovoi.config_schema import FIELD_BY_NAME
from domovoi.tests.test_internet_config_api import TOKEN, _core, _post, _web, box  # noqa: F401 (fixture)
from domovoi.tests.auth_testkit import bearer
from domovoi.tests.conftest import requires_db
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
    for attr, value in (("_HELD", {}), ("_ENV_AT", {}), ("_SEQ", 0), ("_seen", ("", 0)),
                        ("_closed", False), ("_owner", False), ("_record_seq", 0), ("_kept", ""),
                        ("_retry_task", None)):
        monkeypatch.setattr(off_switches, attr, value)
    run = box["env"].parent / "run"
    home = box["env"].parent / "home"
    run.mkdir()
    home.mkdir()
    monkeypatch.setenv("DOMOVOI_HELD_OFF_RUN", str(run))
    monkeypatch.setenv("DOMOVOI_HELD_OFF_HOME", str(home))
    box["run"], box["home"] = run, home
    # The database's copy, in memory; ``db["down"]`` makes it not answer.
    db: dict = {"down": False}

    async def db_run(sql, params):
        if db["down"]:
            raise OSError("no database")
        if sql.startswith("SELECT"):
            return (db["row"],) if "row" in db else None
        if sql.startswith("DELETE"):
            db.pop("row", None)
        else:
            db["row"] = params["v"]
        return None

    monkeypatch.setattr(off_switches, "_db_run", db_run)
    for attr in ("_db_ok", "_db_dirty", "_db_unread", "_db_garbled"):
        monkeypatch.setattr(off_switches, attr, False)
    monkeypatch.setattr(off_switches, "_released", set())
    monkeypatch.setattr(off_switches, "on_late_hold", None)
    box["db"] = db
    monkeypatch.setattr(off_switches, "RETRY_SEC", 3600.0)
    monkeypatch.setattr(reapply, "_HOOKS", {})
    real = writer.os.replace
    disk = {"full": False}

    def replace(src, dst):
        # A full disk; /run is memory and still takes writes.
        if disk["full"] and Path(dst).parent.name != "run":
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
    assert "Not saved yet" in body["rejected"][name]
    assert "restarts first" in body["rejected"][name]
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


# ─── The record: held across restarts ─────────────────────────────────────


def _restart(monkeypatch) -> None:
    """A new process: nothing in memory, the files as they are."""
    for attr, value in (("_HELD", {}), ("_ENV_AT", {}), ("_record_seq", 0), ("_kept", ""),
                        ("_owner", False), ("_seen", ("", 0)), ("_db_ok", False), ("_db_dirty", False), ("_db_unread", False),
                        ("_db_garbled", False), ("_released", set())):
        monkeypatch.setattr(off_switches, attr, value)


async def _hold_dropin(house) -> None:
    off_switches.load(settings)  # the core owns the record
    _set_up(house, "dropin_enabled", True)
    await _post({"changes": {"dropin_enabled": False}})


@pytest.mark.asyncio
async def test_a_service_restart_keeps_it_off_and_saves_it_later(house, monkeypatch) -> None:
    await _hold_dropin(house)
    # The full disk takes only /run.
    assert (house["run"] / "held-off.json").is_file()
    _restart(monkeypatch)
    settings.dropin_enabled = True  # what .env says
    assert off_switches.load(settings) == {"dropin_enabled": False}
    assert settings.dropin_enabled is False
    from domovoi import house_check

    assert await house_check.check_unsaved_settings(admin=True) is not None
    house["disk"]["full"] = False
    assert off_switches.save_held(settings) is True
    assert _saved(house, "dropin_enabled") == "false" and off_switches.recorded() == {}
    _restart(monkeypatch)
    assert off_switches.load(settings) == {}


@pytest.mark.asyncio
async def test_a_reboot_keeps_it_when_a_disk_took_the_record(house, monkeypatch) -> None:
    house["db"]["down"] = True
    await _hold_dropin(house)  # replace() fails for .env and the record alike
    assert off_switches.kept() == "restart"
    real = writer.os.replace

    def only_env_fails(src, dst):
        if str(dst).endswith(".env"):
            raise OSError("read only")
        house["disk"]["full"] = False
        real(src, dst)

    monkeypatch.setattr(writer.os, "replace", only_env_fails)
    body = await _post({"changes": {"calls_away_enabled": False}})
    assert off_switches.kept() == "all"
    assert "through restarts" in body["rejected"]["calls_away_enabled"]
    (house["run"] / "held-off.json").unlink()  # the reboot
    _restart(monkeypatch)
    assert off_switches.load(settings)["dropin_enabled"] is False


@pytest.mark.asyncio
async def test_with_nowhere_to_note_it_the_answer_says_so(house, monkeypatch) -> None:
    house["db"]["down"] = True
    await _hold_dropin(house)
    off_switches.release(["dropin_enabled"])
    monkeypatch.setattr(off_switches, "record_paths", lambda: [])
    settings.dropin_enabled = True
    body = await _post({"changes": {"dropin_enabled": False}})
    assert "if Domovoi or the computer restarts" in body["rejected"]["dropin_enabled"]


def test_a_changed_env_line_ends_the_hold(house, monkeypatch) -> None:
    writer.write_env_values({"dropin_enabled": True}, env_path=house["env"])
    off_switches.load(settings)
    off_switches.hold("dropin_enabled", False)
    _restart(monkeypatch)
    writer.write_env_values({"dropin_enabled": False}, env_path=house["env"])
    assert off_switches.recorded() == {}


@pytest.mark.parametrize("body", [
    b"not json", b"[]", b'{"seq": "1", "held": {}}', b'{"seq": 1, "held": []}',
    b'{"seq": 1, "held": {"dropin_enabled": {"value": true, "env": null}}}',
    b'{"seq": 1, "held": {"database_url": {"value": "x", "env": null}}}',
    b'{"seq": 1, "held": {"dropin_accept_mode": {"value": ["ring"], "env": null}}}',
    b'{"seq": 1, "held": {"dropin_enabled": {"value": false, "env": null}}}' + b" " * 5000,
    b"[" * 4000,
])
def test_a_record_only_ever_turns_known_things_off(house, body: bytes) -> None:
    (house["run"] / "held-off.json").write_bytes(body)
    assert off_switches.recorded() == {}
    assert off_switches.load(settings) == {}


def test_the_newest_record_wins(house) -> None:
    old = b'{"seq": 3, "held": {"dropin_enabled": {"value": false, "env": null}}}'
    (house["home"] / ".domovoi").mkdir()
    (house["home"] / ".domovoi" / "held-off.json").write_bytes(old)
    (house["run"] / "held-off.json").write_bytes(b'{"seq": 4, "held": {}}')
    assert off_switches.recorded() == {}


def test_the_update_unit_hears_a_held_no(house, capsys) -> None:
    writer.write_env_values({"internet_access": "always"}, env_path=house["env"])
    off_switches.load(settings)
    off_switches.hold("internet_access", "never")
    off_switches._HELD.clear()  # another process: only the record
    assert egress.main(["--print-policy"]) == 0
    assert capsys.readouterr().out.strip() == "never"


# ─── Restart and update while held ────────────────────────────────────────


@pytest.fixture
def systemd(monkeypatch):
    from domovoi import git_version, self_restart

    spawned: list[str] = []

    async def capable():
        return True, None

    mode = {"is": "restart"}
    monkeypatch.setattr(self_restart, "restart_mode", lambda: mode["is"])
    monkeypatch.setattr(self_restart, "capable_async", capable)
    monkeypatch.setattr(self_restart, "underway", lambda *a: False)
    monkeypatch.setattr(self_restart, "_spawn_restart", spawned.append)
    monkeypatch.setattr(self_restart, "_RESTART_DELAY_SEC", 0.0)
    monkeypatch.setattr(self_restart, "_REQUEST", None)
    monkeypatch.setattr(git_version, "read_last_update", lambda: None)
    return mode


@pytest.mark.asyncio
async def test_a_restart_is_refused_until_confirmed(house, systemd) -> None:
    from domovoi import self_restart

    await _hold_dropin(house)
    said = await self_restart.restart()
    assert said["ok"] is False and said["needs_confirm"] is True
    assert "Enable drop-in" in said["error"] and "stay as they are" in said["error"]
    assert (await self_restart.restart(restart_anyway=True))["ok"] is True


@pytest.mark.asyncio
async def test_a_restart_saves_first_when_it_can(house, systemd) -> None:
    from domovoi import self_restart

    await _hold_dropin(house)
    house["disk"]["full"] = False
    assert (await self_restart.restart())["ok"] is True
    assert _saved(house, "dropin_enabled") == "false" and off_switches.held_all() == {}


@pytest.mark.asyncio
async def test_no_update_past_a_held_no_that_is_on_no_record(house, systemd, monkeypatch) -> None:
    from domovoi import self_restart

    systemd["is"] = "update"
    monkeypatch.setattr(off_switches, "record_paths", lambda: [])
    monkeypatch.setattr(settings, "internet_access", "always")
    house["disk"]["full"] = True
    await _post({"changes": {"internet_access": "never"}})
    said = await self_restart.restart(restart_anyway=True)
    assert said["ok"] is False and said["needs_confirm"] is False
    assert "download" in said["error"]


@pytest.mark.asyncio
async def test_a_restart_that_would_lose_it_says_it_comes_back(house, systemd, monkeypatch) -> None:
    from domovoi import self_restart

    monkeypatch.setattr(off_switches, "record_paths", lambda: [])
    _set_up(house, "dropin_enabled", True)
    await _post({"changes": {"dropin_enabled": False}})
    said = await self_restart.restart()
    assert "come back on" in said["error"] and said["needs_confirm"] is True


# ─── The web process ──────────────────────────────────────────────────────


def test_an_older_snapshot_is_ignored(house) -> None:
    off_switches.note_answer({"internet_access": "never"}, {
        "off_unsaved": ["internet_access"], "held_version": ["core-1", 5]})
    off_switches.replace({}, ["core-1", 4])  # asked before the save
    assert off_switches.held_all() == {"internet_access": "never"}
    off_switches.replace({}, ["core-1", 6])
    assert off_switches.held_all() == {}
    off_switches.replace({"internet_access": "never"}, ["core-2", 1])  # the core restarted
    assert off_switches.held_all() == {"internet_access": "never"}


def test_the_web_is_closed_until_the_core_answers(house, monkeypatch) -> None:
    monkeypatch.setattr(off_switches, "_closed", True)  # what fail_closed() does
    assert egress.policy() == "never" and ai_features.enabled() is False
    assert live_env.flag("lookup_always_allow", True) is False
    off_switches.replace({}, ["core", 0])
    assert egress.policy() != "never" and ai_features.enabled() is True


# ─── Retry beside a save, the trainer, the extractor ──────────────────────


@pytest.mark.asyncio
async def test_a_retry_during_a_save_never_writes_the_old_off_back(house, monkeypatch) -> None:
    monkeypatch.setattr(off_switches, "RETRY_SEC", 0.0)
    _set_up(house, "dropin_enabled", True)
    await _post({"changes": {"dropin_enabled": False}})
    house["disk"]["full"] = False
    await _post({"changes": {"dropin_enabled": True}})
    await asyncio.wait_for(off_switches._retry_task, 2)
    assert settings.dropin_enabled is True and _saved(house, "dropin_enabled") == "true"


@pytest.mark.asyncio
async def test_turning_the_trainer_off_clears_its_command(house, monkeypatch) -> None:
    from domovoi import wake_trainer_setup as wts

    monkeypatch.setattr(wts, "busy", lambda: False)
    monkeypatch.setattr(wts, "footprint",
                        lambda: {"image_present": False, "volume_present": False, "image": "i", "volume": "v"})
    monkeypatch.setattr(wts, "_run", lambda argv, timeout: SimpleNamespace(returncode=0, stdout="", stderr=""))
    monkeypatch.setattr(wts, "_STARTING", False)
    monkeypatch.setattr(settings, "wake_word_train_command", "run-it")
    off_switches.load(settings)
    _set_up(house, "wake_word_trainer_enabled", True)
    out = await wts.turn_off()
    assert out["not_saved"].startswith("Off now. Not saved yet")
    assert off_switches.held_all() == {"wake_word_trainer_enabled": False, "wake_word_train_command": ""}
    assert settings.wake_word_train_command == ""
    house["disk"]["full"] = False
    assert off_switches.save_held(settings) is True
    assert _saved(house, "wake_word_train_command") == ""


def test_the_extractor_switch_applies_without_a_restart() -> None:
    assert FIELD_BY_NAME["memory_extractor_enabled"].tier == "hot"


def test_the_units_keep_run_domovoi_across_restarts() -> None:
    linux = Path(__file__).resolve().parents[2] / "scripts" / "linux"
    for unit in ("domovoi-core.service", "domovoi-web.service"):
        lines = (linux / "units" / unit).read_text(encoding="utf-8").splitlines()
        assert "RuntimeDirectory=domovoi" in lines, unit
        assert "RuntimeDirectoryPreserve=yes" in lines, unit
    # ...and an install from before them gets the same from the update.
    update = (linux / "apply-update.sh").read_text(encoding="utf-8")
    assert "\n  reconcile_runtime_dir\n" in update
    assert "RuntimeDirectoryPreserve=yes\\n" in update


@pytest.mark.asyncio
async def test_the_windows_update_hears_what_is_held(house) -> None:
    from domovoi import windows_side

    off_switches.load(settings)
    off_switches.hold("internet_access", "never")
    off_switches._HELD.clear()  # DomovoiHost's own process: only the record
    said = await windows_side.linux_update()
    assert said["ok"] is False and "Internet" in said["error"]


def test_a_hold_made_while_env_could_not_be_read_stays(house, monkeypatch) -> None:
    house["env"].write_bytes(b"DROPIN_ENABLED=\xff\n")
    off_switches.load(settings)
    off_switches.hold("dropin_enabled", False)
    _restart(monkeypatch)
    house["env"].write_text("DROPIN_ENABLED=true\n", encoding="utf-8")
    assert off_switches.recorded() == {"dropin_enabled": False}


def test_the_retry_leaves_a_later_hand_edit_alone(house) -> None:
    writer.write_env_values({"dropin_enabled": True}, env_path=house["env"])
    off_switches.load(settings)
    settings.dropin_enabled = False
    off_switches.hold("dropin_enabled", False)
    house["env"].write_text("DROPIN_ENABLED=1\n", encoding="utf-8")
    assert off_switches.save_held(settings) is True
    assert house["env"].read_text(encoding="utf-8") == "DROPIN_ENABLED=1\n"


@pytest.mark.asyncio
async def test_the_speech_watchdog_can_still_restart(house, systemd) -> None:
    from domovoi import self_restart

    await _hold_dropin(house)
    assert (await self_restart.restart(restart_anyway=True))["ok"] is True


def test_the_dashboard_closes_at_its_start(monkeypatch) -> None:
    source = (Path(__file__).resolve().parents[2] / "web" / "backend" / "main.py").read_text(encoding="utf-8")
    assert "off_switches.fail_closed()" in source


# ─── The database's copy, and saying when nothing kept it ────────────────


def _reboot(house, monkeypatch) -> None:
    (house["run"] / "held-off.json").unlink(missing_ok=True)
    _restart(monkeypatch)
    settings.dropin_enabled = True  # what .env says


@pytest.mark.asyncio
async def test_the_database_keeps_it_over_a_reboot(house, monkeypatch) -> None:
    await _hold_dropin(house)
    assert off_switches.kept() == "all" and "row" in house["db"]
    _reboot(house, monkeypatch)
    assert off_switches.load(settings) == {}
    await off_switches.load_db(settings)
    assert off_switches.held_all() == {"dropin_enabled": False} and settings.dropin_enabled is False
    assert off_switches.lost(settings) == []
    house["disk"]["full"] = False
    assert off_switches.save_held(settings) is True
    await off_switches.save_db()
    assert "row" not in house["db"]


@pytest.mark.asyncio
async def test_an_off_that_nothing_kept_is_said_until_dismissed(house, monkeypatch) -> None:
    from domovoi import house_check

    house["db"]["down"] = True
    await _hold_dropin(house)
    assert off_switches.kept() == "restart"
    _restart(monkeypatch)  # a service restart: /run still has it
    off_switches.load(settings)
    assert off_switches.lost(settings) == [] and settings.dropin_enabled is False
    _reboot(house, monkeypatch)
    off_switches.load(settings)
    await off_switches.load_db(settings)
    assert settings.dropin_enabled is True
    check = await house_check.check_lost_settings(admin=True)
    assert "put them back: Enable drop-in" in check.text
    assert await house_check.check_lost_settings(admin=False) is None
    _restart(monkeypatch)  # still said after another start
    off_switches.load(settings)
    async with _core() as c:
        r = await c.post("/v1/admin/held-off/dismiss", headers=bearer(TOKEN))
    assert r.json() == {"dismissed": ["dropin_enabled"], "left": []}
    assert await house_check.check_lost_settings(admin=True) is None


@pytest.mark.asyncio
async def test_a_restart_asks_the_database_to_take_it(house, systemd) -> None:
    from domovoi import self_restart

    house["db"]["down"] = True
    await _hold_dropin(house)
    assert "row" not in house["db"]
    house["db"]["down"] = False
    await self_restart.restart(restart_anyway=True)
    assert "row" in house["db"]


def test_saving_it_on_by_any_path_ends_every_record(house) -> None:
    off_switches.load(settings)
    off_switches.hold("dropin_enabled", False)
    writer.write_env_values({"dropin_enabled": True}, env_path=house["env"])
    assert off_switches.held_all() == {} and off_switches.recorded() == {}
    for path, _ in off_switches.record_paths():
        assert not path.is_file() or b'"held": {}' in path.read_bytes()


def test_only_the_held_keys_own_line_ends_a_hold(house, monkeypatch) -> None:
    writer.write_env_values({"dropin_enabled": True}, env_path=house["env"])
    off_switches.load(settings)
    off_switches.hold("dropin_enabled", False)
    _restart(monkeypatch)
    # A hand edit of another line, a script, a touch: the hold stays.
    with house["env"].open("a", encoding="utf-8") as fh:
        fh.write("BOT_NAME=Jeeves\n")
    assert off_switches.recorded() == {"dropin_enabled": False}
    writer_line = house["env"].read_text(encoding="utf-8").replace("DROPIN_ENABLED=true", "DROPIN_ENABLED=1")
    house["env"].write_text(writer_line, encoding="utf-8")
    assert off_switches.recorded() == {}


def test_the_core_keeps_its_hold_across_its_own_other_saves(house) -> None:
    off_switches.load(settings)
    off_switches.hold("dropin_enabled", False)
    writer.write_env_values({"calls_away_enabled": True}, env_path=house["env"])
    assert off_switches.recorded() == {"dropin_enabled": False}


@pytest.mark.parametrize("name", ["held-off.json", "held-unkept.dropin_enabled", ".held.x.tmp"])
def test_house_backups_leave_the_records_out(name: str) -> None:
    from domovoi.house_backup import contents

    assert contents.home_skipped(name)


# ─── What the dashboard says before it has heard from the core ───────────


def test_closed_is_not_said_to_be_turned_off(house) -> None:
    writer.write_env_values({"internet_access": "always", "ai_features": True}, env_path=house["env"])
    off_switches.replace({}, None)
    off_switches._closed = True
    assert egress.policy() == "never" and egress.stated_policy() == "always"
    assert ai_features.enabled() is False and ai_features.stated_enabled() is True
    for refusal in (egress.http_exception("x"), ai_features.http_exception("x")):
        assert refusal.status_code == 503 and refusal.detail == off_switches.UNREACHED_REASON
        assert not refusal.headers
    assert egress.check_destination("https://example.com/x") == off_switches.UNREACHED_REASON
    off_switches.replace({}, ["core", 0])
    assert egress.http_exception("x").status_code == 409


def test_closed_still_says_what_the_house_chose(house) -> None:
    off_switches.replace({"internet_access": "never", "ai_features": False}, None)
    off_switches._closed = True
    assert egress.stated_policy() == "never" and ai_features.stated_enabled() is False


def test_health_shows_both_rows() -> None:
    source = (Path(__file__).resolve().parents[2] / "web" / "static" / "health.jsx").read_text(encoding="utf-8")
    assert "'unsaved_settings', 'lost_settings'" in source
    assert "/api/config/held-off/dismiss" in source


@pytest.mark.asyncio
async def test_the_dashboard_forwards_the_dismiss(house, monkeypatch) -> None:
    from web.backend.api import config as config_api

    sent: list[str] = []

    async def post_admin(path, body, **kw):
        sent.append(path)
        return 200, {"dismissed": []}

    monkeypatch.setattr(config_api, "post_admin", post_admin)
    async with _web() as c:
        r = await c.post("/api/config/held-off/dismiss", headers=bearer(TOKEN))
    assert r.status_code == 200 and sent == ["/v1/admin/held-off/dismiss"]


@pytest.mark.asyncio
async def test_a_newer_database_copy_is_added_not_overwritten(house, monkeypatch) -> None:
    """An older file and a newer database copy (only it took the second)."""
    await _hold_dropin(house)
    old = b'{"seq": 1, "held": {"dropin_enabled": {"value": false, "env": null}}}'
    settings.calls_away_enabled = True
    await _post({"changes": {"calls_away_enabled": False}})
    assert "calls_away_enabled" in house["db"]["row"]
    (house["home"] / ".domovoi").mkdir(exist_ok=True)
    (house["home"] / ".domovoi" / "held-off.json").write_bytes(old)
    _reboot(house, monkeypatch)
    settings.calls_away_enabled = True
    off_switches.load(settings)
    off_switches.save_held(settings)  # still full: rewrites the files first
    await off_switches.load_db(settings)
    assert settings.calls_away_enabled is False and settings.dropin_enabled is False
    assert set(off_switches.held_all()) == {"dropin_enabled", "calls_away_enabled"}
    assert "calls_away_enabled" in house["db"]["row"]


@pytest.mark.asyncio
async def test_a_database_that_answers_late_is_read_not_written_over(house, monkeypatch) -> None:
    await _hold_dropin(house)
    _reboot(house, monkeypatch)
    house["db"]["down"] = True
    late: list = []
    off_switches.load(settings)
    await off_switches.load_db(settings)
    monkeypatch.setattr(off_switches, "on_late_hold", late.extend)
    await off_switches.save_db()
    assert "row" in house["db"] and settings.dropin_enabled is True
    assert off_switches.lost(settings) == ["dropin_enabled"]  # said meanwhile
    house["db"]["down"] = False
    await off_switches.save_db()
    assert settings.dropin_enabled is False and late == ["dropin_enabled"]
    assert off_switches.lost(settings) == []


@pytest.mark.asyncio
async def test_a_hold_only_the_database_had_is_said_when_dropped(house, monkeypatch) -> None:
    writer.write_env_values({"dropin_enabled": True}, env_path=house["env"])
    await _hold_dropin(house)
    _reboot(house, monkeypatch)
    house["env"].write_text("DROPIN_ENABLED=1\n", encoding="utf-8")  # its own line, by hand
    off_switches.load(settings)
    await off_switches.load_db(settings)
    assert settings.dropin_enabled is True and off_switches.lost(settings) == ["dropin_enabled"]


def test_a_choice_that_loosened_part_way_is_said(house, monkeypatch) -> None:
    off_switches.load(settings)
    off_switches.hold("dropin_accept_mode", "ring")
    _restart(monkeypatch)
    (house["run"] / "held-off.json").unlink()
    for path, _ in off_switches.record_paths():
        path.unlink(missing_ok=True)
    settings.dropin_accept_mode = "confirm"
    off_switches.load(settings)
    assert off_switches.lost(settings) == ["dropin_accept_mode"]
    settings.dropin_accept_mode = "ring"
    assert off_switches.lost(settings) == []


def test_nothing_shown_or_stored_says_off_while_closed() -> None:
    api = Path(__file__).resolve().parents[2] / "web" / "backend" / "api"
    for name in ("chat.py", "chat_documents.py", "chat_letters.py", "chat_doc_jobs.py"):
        source = (api / name).read_text(encoding="utf-8")
        assert "ai_on=not ai_features" not in source and "ai_on=not ai_turned" not in source and '"ai": not _docs' not in source, name
    assert "egress.stated_policy()" in (api / "music.py").read_text(encoding="utf-8")


def test_what_the_database_held_late_takes_effect(house, monkeypatch) -> None:
    from domovoi import main

    ran: list[str] = []
    reapply.on_reapply("friend_houses_enabled", lambda: ran.append("friend houses"), key="t")
    followed: list[str] = []
    monkeypatch.setattr(main, "_follow_held_never", followed.append)
    main._apply_held(["friend_houses_enabled", "internet_access"], "always")
    assert ran == ["friend houses"] and followed == ["always"]


# ─── Sources that disagree ───────────────────────────────────────────────

CHOICES = [("dropin_accept_mode", "auto", "confirm", "ring"),
           ("home_problems_visibility", "everyone", "summary", "admins")]


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "open_", "middle", "strict"), CHOICES)
async def test_the_stricter_choice_wins_over_an_older_file(house, monkeypatch, name, open_, middle, strict) -> None:
    off_switches.load(settings)
    _set_up(house, name, open_)
    house["disk"]["full"] = True
    # The first choice reaches the files and the database.
    real = writer.os.replace

    def only_env_fails(src, dst):
        if str(dst).endswith(".env"):
            raise OSError("read only")
        house["disk"]["full"] = False
        real(src, dst)

    monkeypatch.setattr(writer.os, "replace", only_env_fails)
    await _post({"changes": {name: middle}})
    # Then the files stop taking writes: only /run and the database get the next.
    monkeypatch.setattr(writer.os, "replace", real)
    house["disk"]["full"] = True
    await _post({"changes": {name: strict}})
    _reboot(house, monkeypatch)
    setattr(settings, name, open_)
    off_switches.load(settings)
    assert off_switches.lost(settings) == [name]  # said until the database is read
    await off_switches.load_db(settings)
    assert getattr(settings, name) == strict and off_switches.held_all() == {name: strict}
    assert f'"{strict}"' in house["db"]["row"] and off_switches.lost(settings) == []


@pytest.mark.asyncio
async def test_nothing_is_written_to_env_before_the_database_is_read(house, monkeypatch) -> None:
    writer.write_env_values({"calls_away_enabled": True}, env_path=house["env"])
    writer.write_env_values({"dropin_enabled": True}, env_path=house["env"])
    off_switches.load(settings)
    settings.dropin_enabled = settings.calls_away_enabled = True
    house["disk"]["full"] = True
    await _post({"changes": {"dropin_enabled": False, "calls_away_enabled": False}})
    old = (b'{"seq": 1, "held": {"dropin_enabled": {"value": false, "env": "true"}}}')
    _reboot(house, monkeypatch)
    (house["home"] / ".domovoi").mkdir(exist_ok=True)
    (house["home"] / ".domovoi" / "held-off.json").write_bytes(old)
    house["disk"]["full"] = False  # the disk is fine again
    house["db"]["down"] = True
    settings.calls_away_enabled = True
    off_switches.load(settings)
    await off_switches.load_db(settings)
    assert off_switches.save_held(settings) is False and _saved(house, "dropin_enabled") == "true"
    house["db"]["down"] = False
    await off_switches.save_db()
    assert settings.calls_away_enabled is False
    assert off_switches.save_held(settings) is True
    assert _saved(house, "calls_away_enabled") == "false"


@pytest.mark.asyncio
async def test_on_again_while_the_database_is_down_is_not_undone_or_reported(house, monkeypatch) -> None:
    writer.write_env_values({"dropin_enabled": True}, env_path=house["env"])
    await _hold_dropin(house)
    assert "row" in house["db"]
    house["disk"]["full"], house["db"]["down"] = False, True
    await _post({"changes": {"dropin_enabled": True}})  # the same line as before
    _restart(monkeypatch)
    house["db"]["down"] = False
    settings.dropin_enabled = True
    off_switches.load(settings)
    await off_switches.load_db(settings)
    assert settings.dropin_enabled is True and off_switches.lost(settings) == []
    assert "row" not in house["db"]


@pytest.mark.asyncio
async def test_a_failed_delete_is_tried_again(house, monkeypatch) -> None:
    monkeypatch.setattr(off_switches, "RETRY_SEC", 0.01)
    await _hold_dropin(house)
    house["disk"]["full"], house["db"]["down"] = False, True
    await _post({"changes": {"dropin_enabled": True}})
    assert "row" in house["db"]
    house["db"]["down"] = False
    await asyncio.wait_for(off_switches._retry_task, 2)
    assert "row" not in house["db"]


@pytest.mark.asyncio
@pytest.mark.parametrize("row", ["junk", "[]", '{"seq": "x"}'])
async def test_a_garbled_database_copy_is_said(house, caplog, row: str) -> None:
    from domovoi import house_check

    house["db"]["row"] = row
    off_switches.load(settings)
    await off_switches.load_db(settings)
    assert off_switches.copy_unreadable() and "makes no sense" in caplog.text
    assert await house_check.check_held_copy(admin=True) is not None
    assert await house_check.check_held_copy(admin=False) is None
    assert "row" not in house["db"]


@requires_db
@pytest.mark.asyncio
async def test_the_databases_copy_against_postgres(db_session, tmp_path, monkeypatch) -> None:
    """The real SELECT, upsert and DELETE (the rest use a stand-in)."""
    from sqlalchemy import text

    async def row():
        await db_session.rollback()
        return (await db_session.execute(
            text("SELECT value FROM household_settings WHERE key = 'held_off'"))).first()

    monkeypatch.setattr(writer, "_ENV_FILE", tmp_path / ".env")
    monkeypatch.setenv("DOMOVOI_HELD_OFF_HOME", str(tmp_path))
    fake = SimpleNamespace(dropin_accept_mode="auto")
    try:
        off_switches.load(fake)
        off_switches.hold("dropin_accept_mode", "ring")
        await off_switches.save_db()
        stored = (await row())[0]
        assert stored["held"]["dropin_accept_mode"]["value"] == "ring"
        await off_switches.save_db()  # nothing changed
        off_switches.hold("dropin_enabled", False)
        await off_switches.save_db()  # the upsert's second half
        assert (await row())[0]["held"]["dropin_enabled"]["value"] is False

        for record, _ in off_switches.record_paths():
            record.unlink(missing_ok=True)
        monkeypatch.setattr(off_switches, "_HELD", {})
        monkeypatch.setattr(off_switches, "_ENV_AT", {})
        await off_switches.load_db(fake)
        assert fake.dropin_accept_mode == "ring" and fake.dropin_enabled is False

        off_switches.release(off_switches.held_all())
        await off_switches.save_db()
        assert await row() is None

        await db_session.execute(text(
            "INSERT INTO household_settings (key, value) VALUES ('held_off', CAST(:v AS jsonb))"),
            {"v": '{"seq": "junk"}'})  # the table takes only JSON objects
        await db_session.commit()
        await off_switches.load_db(fake)
        assert off_switches.copy_unreadable() and await row() is None
    finally:
        await db_session.rollback()
        await db_session.execute(text("DELETE FROM household_settings WHERE key = 'held_off'"))
        await db_session.commit()
