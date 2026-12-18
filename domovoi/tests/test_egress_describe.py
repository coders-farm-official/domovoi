"""The boot log's internet answer says where it came from (retest 5,
step 8: a house set to never downloaded at start, and no log said what
the core had read)."""

from __future__ import annotations

from domovoi import config_env_writer, egress


def _env(monkeypatch, tmp_path, text: str | None):
    p = tmp_path / ".env"
    if text is not None:
        p.write_text(text, encoding="utf-8")
    monkeypatch.setattr(config_env_writer, "_ENV_FILE", p)
    monkeypatch.setattr(egress, "_overrides", [])   # the suite pins an answer
    for k in list(__import__("os").environ):
        if k.upper() == "INTERNET_ACCESS":
            monkeypatch.delenv(k)
    return p


def test_the_env_file_answer_names_the_file(monkeypatch, tmp_path):
    p = _env(monkeypatch, tmp_path, "INTERNET_ACCESS=never\n")
    assert egress.describe_policy() == f"never (from {p})"


def test_an_empty_environment_value_is_shown_shadowing_the_file(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path, "INTERNET_ACCESS=never\n")
    monkeypatch.setenv("INTERNET_ACCESS", "")
    d = egress.describe_policy()
    assert d.startswith("unanswered (from the INTERNET_ACCESS environment variable, empty")
    assert egress.policy() == ""


def test_nothing_set_is_unanswered(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path, None)
    assert egress.describe_policy().startswith("unanswered (no INTERNET_ACCESS")


def test_an_override_says_so(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path, "INTERNET_ACCESS=always\n")
    with egress.override_policy("never"):
        assert egress.describe_policy() == "never (pinned by an override)"
