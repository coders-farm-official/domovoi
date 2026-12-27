"""A settings file that can't be read never turns anything on
(domovoi/settings_file.py): the last value read stands, and a process that
never read one takes the careful answer. A file that was never there is a
new house, and takes the defaults."""

from __future__ import annotations

from pathlib import Path

import pytest

from domovoi import ai_features, config_env_writer, egress, live_env, model_place, settings_file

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
    assert main._settings_problem() is None
    monkeypatch.delenv("AI_FEATURES")
    assert main._settings_problem() == settings_file.NEVER_LINE
