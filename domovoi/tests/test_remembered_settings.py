"""A household's choice is never silently replaced by a more open default
because the settings file couldn't be read (domovoi/remembered_settings.py).

Every setting against every state of the file, with and without a remembered
value, on a new house and on a set-up one."""

from __future__ import annotations

from pathlib import Path

import pytest

from domovoi import config_env_writer, remembered_settings
from domovoi.config import Settings

NAMES = list(remembered_settings.CAREFUL)
#: name -> a household's choice that is neither the default nor the careful value
#: where there is a third one.
CHOSEN = {name: careful for name, careful in remembered_settings.CAREFUL.items()} | {
    "dropin_accept_mode": "confirm", "home_problems_visibility": "summary",
}


def _default(name: str):
    return Settings.model_fields[name].default


def _line(name: str, value) -> str:
    return f"{name.upper()}={str(value).lower()}\n"


@pytest.fixture
def house(tmp_path, monkeypatch):
    """A .env path and a settings object as a start builds it."""
    for name in [*NAMES, "database_url"]:
        monkeypatch.delenv(name.upper(), raising=False)
    env = tmp_path / ".env"

    def start(*, set_up: bool | None = True) -> Settings:
        built = Settings(_env_file=str(env))
        remembered_settings.apply(built, env)
        remembered_settings.resolve(built, set_up=set_up)
        return built

    return env, start


def _broken(env: Path, name: str) -> None:
    env.write_text(f'BOT_NAME=x\n{name.upper()}="oops\n', encoding="utf-8")


def _empty(env: Path, name: str) -> None:
    env.write_text("", encoding="utf-8")


def _missing(env: Path, name: str) -> None:
    env.unlink(missing_ok=True)


FAILURES = [_broken, _empty, _missing]


@pytest.mark.parametrize("name", NAMES)
def test_a_good_file_is_believed(house, name) -> None:
    env, start = house
    env.write_text(_line(name, CHOSEN[name]), encoding="utf-8")
    assert getattr(start(), name) == CHOSEN[name]
    assert remembered_settings.problem(env) is None


@pytest.mark.parametrize("break_it", FAILURES)
@pytest.mark.parametrize("name", NAMES)
def test_a_file_that_cannot_be_read_gives_the_remembered_choice(house, name, break_it) -> None:
    env, start = house
    env.write_text(_line(name, CHOSEN[name]), encoding="utf-8")
    start()
    break_it(env, name)
    assert getattr(start(), name) == CHOSEN[name]
    assert remembered_settings.LABELS[name] in remembered_settings.problem(env)


@pytest.mark.parametrize("break_it", FAILURES)
@pytest.mark.parametrize("name", NAMES)
def test_a_set_up_house_with_nothing_remembered_takes_the_careful_value(house, name, break_it) -> None:
    env, start = house
    break_it(env, name)
    assert getattr(start(set_up=True), name) == remembered_settings.CAREFUL[name]
    assert remembered_settings.LABELS[name] in remembered_settings.problem(env)


@pytest.mark.parametrize("break_it", FAILURES)
@pytest.mark.parametrize("name", NAMES)
def test_a_database_that_does_not_answer_counts_as_set_up(house, name, break_it) -> None:
    env, start = house
    break_it(env, name)
    assert getattr(start(set_up=None), name) == remembered_settings.CAREFUL[name]


@pytest.mark.parametrize("break_it", FAILURES)
@pytest.mark.parametrize("name", NAMES)
def test_a_new_house_takes_the_defaults(house, name, break_it) -> None:
    env, start = house
    break_it(env, name)
    assert getattr(start(set_up=False), name) == _default(name)
    assert remembered_settings.problem(env) is None


@pytest.mark.parametrize("name", NAMES)
def test_a_careful_value_sticks_on_a_house_known_to_be_set_up(house, monkeypatch, name) -> None:
    env, start = house
    monkeypatch.setattr(config_env_writer, "_ENV_FILE", env)
    _missing(env, name)
    start(set_up=True)
    # Saving one other thing makes the file again: the rest stay careful.
    config_env_writer.write_env_values({"bot_name": "Jeeves"})
    assert getattr(start(), name) == remembered_settings.CAREFUL[name]
    config_env_writer.write_env_values({name: _default(name)})  # until it is said
    assert getattr(start(), name) == _default(name)


@pytest.mark.parametrize("name", NAMES)
def test_a_careful_value_does_not_stick_while_the_database_is_silent(house, name) -> None:
    env, start = house
    _missing(env, name)
    start(set_up=None)
    assert getattr(start(set_up=False), name) == _default(name)


@pytest.mark.parametrize("break_it", [_missing, _empty])
@pytest.mark.parametrize("name", NAMES)
def test_restarting_again_and_again_stays_careful(house, name, break_it) -> None:
    env, start = house
    break_it(env, name)
    for _ in range(3):  # nothing written in between
        assert getattr(start(set_up=True), name) == remembered_settings.CAREFUL[name]


@pytest.mark.parametrize("set_up", [True, None])
def test_a_save_while_careful_keeps_the_others_careful(house, monkeypatch, set_up) -> None:
    env, start = house
    monkeypatch.setattr(config_env_writer, "_ENV_FILE", env)
    start(set_up=set_up)  # no file, nothing remembered
    config_env_writer.write_env_values({"guest_queue_editing": True})
    after = start()
    assert after.guest_queue_editing is True
    assert after.dropin_enabled is False and after.satellite_adoption_enabled is False


@pytest.mark.parametrize("name", NAMES)
def test_a_save_is_the_new_choice(house, monkeypatch, name) -> None:
    env, start = house
    monkeypatch.setattr(config_env_writer, "_ENV_FILE", env)
    env.write_text(_line(name, _default(name)), encoding="utf-8")
    start()
    config_env_writer.write_env_values({name: CHOSEN[name]})
    _empty(env, name)
    assert getattr(start(), name) == CHOSEN[name]


@pytest.mark.parametrize("name", NAMES)
def test_the_environment_decides_over_everything(house, monkeypatch, name) -> None:
    env, start = house
    monkeypatch.setenv(name.upper(), str(CHOSEN[name]).lower())
    _broken(env, name)
    assert getattr(start(), name) == CHOSEN[name]
    assert remembered_settings.problem(env) is None


def test_an_environment_configured_house_has_no_file_to_lose(house, monkeypatch) -> None:
    _env, start = house
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://x:y@127.0.0.1:9/z")
    assert start(set_up=True).dropin_enabled is True


def test_an_unknown_accept_mode_is_not_the_open_one(house) -> None:
    env, start = house
    env.write_text("DROPIN_ACCEPT_MODE=rign\n", encoding="utf-8")
    assert start().dropin_accept_mode == "ring"


def test_the_copy_holds_these_settings_and_nothing_secret(house) -> None:
    env, start = house
    env.write_text("LLM_API_KEY=sk-secret\nDROPIN_ENABLED=false\n", encoding="utf-8")
    start()
    kept = remembered_settings.path().read_text(encoding="utf-8")
    assert "sk-secret" not in kept and '"dropin_enabled": false' in kept


@pytest.mark.parametrize("name", NAMES)
def test_a_file_lost_and_written_again_keeps_the_stricter_choice(house, monkeypatch, name) -> None:
    env, start = house
    monkeypatch.setattr(config_env_writer, "_ENV_FILE", env)
    env.write_text(_line(name, CHOSEN[name]), encoding="utf-8")
    start()
    env.unlink()
    start()
    # A save of something else, the update's repair or an installer makes it again.
    config_env_writer.write_env_values({"bot_name": "Jeeves"})
    assert getattr(start(), name) == CHOSEN[name]
    assert getattr(start(), name) == CHOSEN[name]  # and still at the start after
    assert remembered_settings.LABELS[name] in remembered_settings.problem(env)


@pytest.mark.parametrize("name", NAMES)
def test_removing_a_line_that_was_no_stricter_than_the_default_is_the_default(house, name) -> None:
    env, start = house
    env.write_text("BOT_NAME=x\n" + _line(name, _default(name)), encoding="utf-8")
    start()
    env.write_text("BOT_NAME=x\n", encoding="utf-8")
    assert getattr(start(), name) == _default(name)
    assert remembered_settings.problem(env) is None


def test_going_back_to_the_open_setting_is_said_in_the_file(house) -> None:
    env, start = house
    env.write_text("DROPIN_ENABLED=false\n", encoding="utf-8")
    start()
    env.write_text("DROPIN_ENABLED=true\n", encoding="utf-8")
    assert start().dropin_enabled is True


@pytest.mark.parametrize("content", [b"\x00" * 64, b"DROPIN_ENABLED\n", b"BOT_NAME=x\n\x00\x00\n"])
def test_a_damaged_file_is_not_read_as_no_choice(house, content) -> None:
    env, start = house
    env.write_text("DROPIN_ENABLED=false\n", encoding="utf-8")
    start()
    env.write_bytes(content)
    assert start().dropin_enabled is False


def test_a_byte_order_mark_does_not_hide_the_first_line(house) -> None:
    env, start = house
    env.write_bytes(b"\xef\xbb\xbfDROPIN_ENABLED=false\n")
    assert start().dropin_enabled is False


def test_the_accept_mode_is_read_in_any_case(house) -> None:
    env, start = house
    env.write_text("DROPIN_ACCEPT_MODE=Ring\n", encoding="utf-8")
    assert start().dropin_accept_mode == "ring"


def test_a_switch_held_because_the_file_would_not_take_it_is_remembered(house) -> None:
    env, start = house
    env.write_text("DROPIN_ENABLED=true\n", encoding="utf-8")
    start()
    remembered_settings.held("dropin_enabled", False)
    _empty(env, "dropin_enabled")
    assert start().dropin_enabled is False


@pytest.mark.asyncio
@pytest.mark.parametrize(("claimed", "expected"), [(True, False), (False, True)])
async def test_the_core_asks_the_database_whether_the_house_is_set_up(house, monkeypatch, claimed, expected) -> None:
    import contextlib

    from domovoi import main

    env, _start = house

    @contextlib.asynccontextmanager
    async def session():
        yield None

    async def has_admin(_s):
        return claimed

    built = Settings(_env_file=str(env))  # no file at all
    remembered_settings.apply(built, env)
    monkeypatch.setattr(main, "settings", built)
    monkeypatch.setattr(main, "session_scope", session)
    monkeypatch.setattr(main.admin_auth_mod, "has_admin_auth", has_admin)
    await main._settle_remembered_settings()
    assert built.dropin_enabled is expected
