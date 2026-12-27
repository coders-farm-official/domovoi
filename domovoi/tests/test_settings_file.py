"""A settings file that can't be read never turns anything on
(domovoi/settings_file.py): the last value read stands, and a process that
never read one takes the careful answer. A file that was never there is a
new house, and takes the defaults."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from domovoi import (ai_features, config_env_writer, egress, live_env, model_place, remembered_settings,
                     settings_file)
from domovoi.config import Settings

SWITCHES = ("AI_FEATURES", "INTERNET_ACCESS", "LOOKUP_ALWAYS_ALLOW")


@pytest.fixture
def env(tmp_path, monkeypatch) -> Path:
    path = tmp_path / ".env"
    monkeypatch.setattr(config_env_writer, "_ENV_FILE", path)
    monkeypatch.setattr(ai_features, "_cache", None)
    monkeypatch.setattr(egress, "_cache", None)
    monkeypatch.setattr(live_env, "_cache", {})
    monkeypatch.setattr(egress, "_overrides", [])
    for name in SWITCHES:
        monkeypatch.delenv(name, raising=False)
    return path


def _answers() -> tuple[bool, str, bool]:
    return ai_features.enabled(), egress.policy(), live_env.flag("lookup_always_allow", True)


def test_a_new_house_has_no_file_and_takes_the_defaults(env) -> None:
    assert _answers() == (True, "", True)
    assert settings_file.problem() is None


def _unreadable(path: Path) -> None:
    path.write_bytes(b"\xff\xfe not text \xff\n")


def _a_folder(path: Path) -> None:
    path.unlink(missing_ok=True)
    path.mkdir()


def _broken_lines(path: Path) -> None:
    path.write_text("".join(f'{name}="x" and more\n' for name in SWITCHES), encoding="utf-8")


@pytest.mark.parametrize("break_it", [_unreadable, _a_folder, _broken_lines])
def test_never_read_means_off(env, break_it) -> None:
    break_it(env)
    assert _answers() == (False, "never", False)
    assert settings_file.problem() == settings_file.NEVER_LINE


def _emptied(path: Path) -> None:
    path.write_text("", encoding="utf-8")


def _gone(path: Path) -> None:
    path.unlink()


@pytest.mark.parametrize("break_it", [_unreadable, _a_folder, _broken_lines, _emptied, _gone])
@pytest.mark.parametrize(("text", "expected"), [
    ("AI_FEATURES=false\nINTERNET_ACCESS=never\nLOOKUP_ALWAYS_ALLOW=false\n", (False, "never", False)),
    ("AI_FEATURES=true\nINTERNET_ACCESS=always\nLOOKUP_ALWAYS_ALLOW=true\n", (True, "always", True)),
])
def test_a_failed_read_keeps_what_was_last_read(env, break_it, text, expected) -> None:
    env.write_text(text, encoding="utf-8")
    assert _answers() == expected
    break_it(env)
    assert _answers() == expected
    assert settings_file.problem() == settings_file.LAST_LINE


def test_a_file_that_reads_again_is_believed(env) -> None:
    _unreadable(env)
    assert not ai_features.enabled()
    env.write_text("AI_FEATURES=true\n", encoding="utf-8")
    assert ai_features.enabled() and settings_file.problem() is None


def test_a_broken_line_about_something_else_is_no_matter(env) -> None:
    env.write_text('BOT_NAME="half\nAI_FEATURES=false\n', encoding="utf-8")
    state, found = settings_file.value(env, "INTERNET_ACCESS")
    assert state == settings_file.READ and found is None


def test_the_environment_needs_no_file(env, monkeypatch) -> None:
    _unreadable(env)
    monkeypatch.setenv("AI_FEATURES", "true")
    assert ai_features.enabled()


def test_an_agreement_that_cannot_be_read_is_no_agreement(env) -> None:
    model_place.remember_keys(["m@http://x:11434"])
    assert model_place.agreed("m", "http://x:11434")
    _unreadable(env)
    assert not model_place.agreed("m", "http://x:11434")


def test_a_junk_line_does_not_stop_a_saved_answer_being_read(env) -> None:
    env.write_text("INTERNET_ACCESS=always\nINTERNET_ACCESS never\nAI_FEATURES never\n", encoding="utf-8")
    assert egress.policy() == "always"
    # The writer replaces the good line and leaves the junk where it is.
    config_env_writer.write_env_values({"internet_access": "never", "ai_features": False})
    assert egress.policy() == "never" and not ai_features.enabled()
    assert settings_file.problem() is None


def test_a_value_written_as_a_reference_is_still_expanded(env, monkeypatch) -> None:
    monkeypatch.delenv("NOT_SET_HERE", raising=False)
    env.write_text("AI_FEATURES=${NOT_SET_HERE:-false}\nINTERNET_ACCESS=${NOT_SET_HERE:-never}\n",
                   encoding="utf-8")
    assert not ai_features.enabled() and egress.policy() == "never"


@pytest.mark.parametrize("then", [_emptied, _gone])
def test_a_file_that_was_there_but_never_read_is_not_a_new_house(env, then) -> None:
    _unreadable(env)
    assert not ai_features.enabled()
    then(env)
    assert not ai_features.enabled()


def test_health_names_what_is_off(env) -> None:
    env.write_text("INTERNET_ACCESS never\n", encoding="utf-8")
    assert egress.policy() == "never" and ai_features.enabled()
    assert settings_file.problem() == settings_file.OTHERS_LINE


@pytest.mark.parametrize("then", [_unreadable, _emptied, _gone])
def test_the_server_choice_survives_a_failed_read(env, then) -> None:
    from domovoi import llm_endpoint

    env.write_text("LLM_KIND=openai\nLLM_OPENAI_URL=http://192.168.1.20:8000\n", encoding="utf-8")
    assert llm_endpoint.active()
    then(env)
    assert llm_endpoint.active() and llm_endpoint.current().url == "http://192.168.1.20:8000"


def test_a_server_choice_that_failed_to_read_is_read_again(env, monkeypatch) -> None:
    from dotenv import dotenv_values

    from domovoi import llm_endpoint

    env.write_text("LLM_KIND=openai\nLLM_OPENAI_URL=http://192.168.1.20:8000\n", encoding="utf-8")
    assert llm_endpoint.active()
    env.write_text("LLM_KIND=ollama\n", encoding="utf-8")

    def busy(*a, **k):
        raise PermissionError("in use")

    monkeypatch.setattr("dotenv.dotenv_values", busy)
    assert llm_endpoint.active()  # the last one, while it can't be read
    monkeypatch.setattr("dotenv.dotenv_values", dotenv_values)
    assert not llm_endpoint.active()


def test_health_says_nothing_about_a_switch_the_environment_sets(env, monkeypatch) -> None:
    from web.backend import main

    _unreadable(env)
    for name in SWITCHES:
        monkeypatch.setenv(name, "true" if name != "INTERNET_ACCESS" else "always")
    assert main._settings_problem(household=False) is None
    monkeypatch.delenv("AI_FEATURES")
    assert main._settings_problem(household=False) == settings_file.NEVER_LINE


# ─── Damaged, emptied and lost files (the batch's integration read, F2) ───


def _zeros(path: Path) -> None:
    path.write_bytes(b"\x00" * 64)


def _nuls_inside(path: Path) -> None:
    path.write_bytes(b"BOT_NAME=x\n\x00\x00\x00\n")


def _restart(monkeypatch) -> None:
    """A new process: nothing remembered but what is on disk."""
    settings_file.forget()
    monkeypatch.setattr(ai_features, "_cache", None)
    monkeypatch.setattr(egress, "_cache", None)
    monkeypatch.setattr(live_env, "_cache", {})


def _core_start(env: Path, set_up: bool | None):
    """As the core starts: settings from the file, then the set-up question."""
    built = Settings(_env_file=str(env))
    remembered_settings.apply(built, env)
    asked = remembered_settings.needs_database()
    remembered_settings.resolve(built, set_up=set_up if asked else None)
    return built


@pytest.fixture
def house_env(env, monkeypatch) -> Path:
    for name in [*remembered_settings.CAREFUL, "database_url"]:
        monkeypatch.delenv(name.upper(), raising=False)
    return env


@pytest.mark.parametrize("damage", [_zeros, _nuls_inside])
def test_zero_bytes_are_never_read_as_no_answer(env, damage) -> None:
    damage(env)
    assert _answers() == (False, "never", False)


@pytest.mark.parametrize("damage", [_zeros, _nuls_inside])
def test_zero_bytes_keep_what_was_read(env, damage) -> None:
    env.write_text("AI_FEATURES=false\nINTERNET_ACCESS=never\nLOOKUP_ALWAYS_ALLOW=false\n", encoding="utf-8")
    assert _answers() == (False, "never", False)
    damage(env)
    assert _answers() == (False, "never", False)


@pytest.mark.parametrize("damage", [_zeros, _emptied, _gone])
def test_a_set_up_house_with_nothing_remembered_is_careful_about_both(house_env, monkeypatch, damage) -> None:
    house_env.write_text("BOT_NAME=x\n", encoding="utf-8")
    damage(house_env)
    _restart(monkeypatch)
    assert ai_features.enabled() or damage is _zeros  # before the database has said
    built = _core_start(house_env, True)
    assert built.dropin_enabled is False
    assert _answers() == (False, "never", False)
    _restart(monkeypatch)  # and at the next start, the database not asked yet
    assert _answers() == (False, "never", False)


@pytest.mark.parametrize("damage", [_zeros, _emptied, _gone])
def test_a_damaged_file_gives_the_remembered_answers_after_a_restart(house_env, monkeypatch, damage) -> None:
    house_env.write_text(
        "DROPIN_ENABLED=false\nAI_FEATURES=true\nINTERNET_ACCESS=sometimes\nLOOKUP_ALWAYS_ALLOW=false\n",
        encoding="utf-8")
    _core_start(house_env, True)
    damage(house_env)
    _restart(monkeypatch)
    assert _core_start(house_env, True).dropin_enabled is False
    assert _answers() == (True, "sometimes", False)


@pytest.mark.parametrize("damage", [_emptied, _gone])
def test_a_new_house_takes_the_defaults_for_both(house_env, monkeypatch, damage) -> None:
    house_env.write_text("BOT_NAME=x\n", encoding="utf-8")
    damage(house_env)
    _restart(monkeypatch)
    assert _core_start(house_env, False).dropin_enabled is True
    assert _answers() == (True, "", True)


def test_a_file_made_again_does_not_reopen_a_switch(house_env, monkeypatch) -> None:
    house_env.write_text("AI_FEATURES=false\nINTERNET_ACCESS=never\n", encoding="utf-8")
    _core_start(house_env, True)
    house_env.write_text("BOT_NAME=x\n", encoding="utf-8")  # emptied, then the update's repair
    _restart(monkeypatch)
    assert not ai_features.enabled() and egress.policy() == "never"
    assert settings_file.problem() == settings_file.KEPT_LINE
    # Saying so turns it back on.
    config_env_writer.write_env_values({"ai_features": True, "internet_access": "always"})
    _restart(monkeypatch)
    assert ai_features.enabled() and egress.policy() == "always"


def test_the_server_choice_is_not_read_from_a_file_of_zeros(env) -> None:
    from domovoi import llm_endpoint

    env.write_text("LLM_KIND=openai\nLLM_OPENAI_URL=http://192.168.1.20:8000\n", encoding="utf-8")
    assert llm_endpoint.active()
    _zeros(env)
    assert llm_endpoint.active()


# ─── Lifting a restriction, and nothing reopening it ───


def test_a_save_over_zero_bytes_applies(house_env, monkeypatch) -> None:
    house_env.write_text("AI_FEATURES=true\nINTERNET_ACCESS=always\n", encoding="utf-8")
    _core_start(house_env, True)
    _zeros(house_env)
    _restart(monkeypatch)
    config_env_writer.write_env_values(
        {"ai_features": False, "internet_access": "never", "lookup_always_allow": False})
    assert b"\x00" not in house_env.read_bytes()
    assert _answers() == (False, "never", False)


def _repair(path: Path) -> None:
    """What an update and Setup run over the file."""
    from domovoi import env_bootstrap

    env_bootstrap.repair_env_file(path)


def test_damage_from_before_the_update_is_not_hidden_by_the_repair(house_env, monkeypatch) -> None:
    _zeros(house_env)  # nothing remembered: the first update to this
    _repair(house_env)
    assert b"\x00" in house_env.read_bytes()
    _restart(monkeypatch)
    assert _core_start(house_env, True).dropin_enabled is False
    assert _answers() == (False, "never", False)


def test_damage_after_the_repair_keeps_the_remembered_values(house_env, monkeypatch) -> None:
    house_env.write_text(
        "DROPIN_ENABLED=false\nAI_FEATURES=true\nINTERNET_ACCESS=sometimes\n", encoding="utf-8")
    _core_start(house_env, True)
    _zeros(house_env)
    _repair(house_env)
    _restart(monkeypatch)
    assert _core_start(house_env, True).dropin_enabled is False
    assert _answers() == (True, "sometimes", True)


def test_the_repair_of_a_healthy_file_marks_nothing(house_env, monkeypatch) -> None:
    house_env.write_text("BOT_NAME=x\n", encoding="utf-8")
    _repair(house_env)
    assert not remembered_settings.path(house_env).exists()
    _restart(monkeypatch)
    assert _core_start(house_env, True).dropin_enabled is True
    assert _answers() == (True, "", True)


def test_a_save_over_damage_keeps_the_lost_lines_careful(house_env, monkeypatch) -> None:
    _zeros(house_env)  # and a setup step writes a key before anything started
    _restart(monkeypatch)
    config_env_writer.write_env_values({"bot_name": "y"})
    assert b"\x00" not in house_env.read_bytes()
    _restart(monkeypatch)
    assert _core_start(house_env, True).dropin_enabled is False
    assert _answers() == (False, "never", False)


def test_a_file_made_again_with_nothing_remembered_stays_careful(house_env, monkeypatch) -> None:
    house_env.write_text("BOT_NAME=x\n", encoding="utf-8")
    _gone(house_env)
    _restart(monkeypatch)
    _core_start(house_env, True)
    config_env_writer.write_env_values({"bot_name": "y"})  # any save makes the file again
    _restart(monkeypatch)
    assert _answers() == (False, "never", False)


@pytest.mark.parametrize("damage", [_zeros, _unreadable, _gone])
def test_a_stricter_line_typed_by_hand_survives_damage_and_a_restart(house_env, monkeypatch, damage) -> None:
    house_env.write_text("AI_FEATURES=true\nINTERNET_ACCESS=always\n", encoding="utf-8")
    _core_start(house_env, True)
    house_env.write_text("AI_FEATURES=false\nINTERNET_ACCESS=never\n", encoding="utf-8")
    assert not ai_features.enabled() and egress.policy() == "never"
    damage(house_env)
    _restart(monkeypatch)
    assert not ai_features.enabled() and egress.policy() == "never"


def _real_start(env: Path, monkeypatch, *, set_up: bool = True):
    """The core's own settling step, the database standing in."""
    import asyncio
    from contextlib import asynccontextmanager

    from domovoi import config, internet_profile
    from domovoi import main as core

    @asynccontextmanager
    async def session():
        yield None

    async def claimed(_session) -> bool:
        return set_up

    monkeypatch.setenv("HF_HUB_OFFLINE", "")  # set then restored, so nothing leaks
    monkeypatch.setattr(config, "HF_HUB_OFFLINE_SET_BY_PROFILE", False)
    built = Settings(_env_file=str(env))
    monkeypatch.setattr(core, "settings", built)
    monkeypatch.setattr(internet_profile, "settings", built)
    monkeypatch.setattr(core, "session_scope", session)
    monkeypatch.setattr(core.admin_auth_mod, "has_admin_auth", claimed)
    remembered_settings.apply(built, env)
    asyncio.run(core._settle_remembered_settings())
    return built


@pytest.mark.parametrize("answer", ["never", "sometimes"])
def test_the_settings_built_at_start_follow_the_switches(house_env, monkeypatch, answer) -> None:
    house_env.write_text(
        f"AI_FEATURES=false\nINTERNET_ACCESS={answer}\nLOOKUP_ALWAYS_ALLOW=false\n", encoding="utf-8")
    _core_start(house_env, True)
    _zeros(house_env)
    _restart(monkeypatch)
    built = _real_start(house_env, monkeypatch)
    assert (built.ai_features, built.internet_access, built.lookup_always_allow) == (False, answer, False)
    # Restart-tier followers too: the workers are built after this.
    assert built.podcast_feed_poller_enabled is False
    assert built.news_enabled is (answer == "sometimes")


def test_a_copy_without_the_switches_and_a_lost_file_stays_careful(house_env, monkeypatch) -> None:
    import json

    house_env.write_text("DROPIN_ENABLED=true\n", encoding="utf-8")
    _core_start(house_env, True)
    copy = remembered_settings.path(house_env)
    kept = json.loads(copy.read_text(encoding="utf-8"))
    del kept["switches"]  # as an earlier build wrote it
    copy.write_text(json.dumps(kept), encoding="utf-8")
    _gone(house_env)
    _restart(monkeypatch)
    _real_start(house_env, monkeypatch)
    config_env_writer.write_env_values({"bot_name": "y"})
    _restart(monkeypatch)
    assert _answers() == (False, "never", False)


# ─── The damaged file is kept before anything is dropped from it ───

DAMAGED = b"BOT_NAME=x\n\x00\x00DATABASE_URL=postgresql://u:p@h/d\n"


def _save_something(path: Path) -> None:
    config_env_writer.write_env_values({"bot_name": "y"})


def _remove_something(path: Path) -> None:
    config_env_writer.remove_env_keys(["BOT_NAME"], path)


@pytest.mark.parametrize("rewrite", [_save_something, _remove_something])
def test_a_rewrite_keeps_the_damaged_file_first(env, rewrite) -> None:
    env.write_bytes(DAMAGED)
    rewrite(env)
    assert b"\x00" not in env.read_bytes()
    (copy,) = config_env_writer.damaged_copies(env)
    assert copy.name.startswith(".env.damaged-") and copy.read_bytes() == DAMAGED
    if os.name == "posix":
        assert copy.stat().st_mode & 0o777 == 0o600


def test_a_second_damage_does_not_write_over_the_first_copy(env) -> None:
    for data in (DAMAGED, DAMAGED + b"\x00"):
        env.write_bytes(data)
        _save_something(env)
    assert sorted(c.read_bytes() for c in config_env_writer.damaged_copies(env)) == [DAMAGED, DAMAGED + b"\x00"]


@pytest.mark.parametrize("rewrite", [_save_something, _remove_something])
def test_no_copy_no_rewrite(env, monkeypatch, rewrite) -> None:
    env.write_bytes(DAMAGED)
    real = os.open

    def refuse(path, *args, **kwargs):
        if ".damaged-" in str(path):
            raise OSError(28, "no space")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(config_env_writer.os, "open", refuse)
    with pytest.raises(config_env_writer.DamagedNotKept, match="nothing was changed"):
        rewrite(env)
    assert env.read_bytes() == DAMAGED


def test_health_says_where_the_copy_is(env) -> None:
    from web.backend import main as web

    env.write_bytes(DAMAGED)
    _save_something(env)
    (copy,) = config_env_writer.damaged_copies(env)
    assert f"domovoi/{copy.name}" in web._settings_problem(household=True)
    assert ".env.damaged-" not in (web._settings_problem(household=False) or "")
