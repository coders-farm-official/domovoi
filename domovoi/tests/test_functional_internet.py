"""The functional throwaways start with the internet answer at `never`.

ft.py sets it through the throwaway core's own admin config API after the
admin claim (so `ft.py internet on|off` and the dashboard can toggle it);
vt.py, which never claims admin, pins it in the core's environment. These
tests cover the request building, the read-back checks and the argument
parsing. No core, Docker, database or network: the HTTP calls are fakes.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

SUITE = Path(__file__).resolve().parents[2] / "tests" / "functional"


def _load(name: str, filename: str):
    sys.path.insert(0, str(SUITE))
    try:
        spec = importlib.util.spec_from_file_location(name, SUITE / filename)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        sys.modules[name] = module
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(SUITE))


@pytest.fixture(scope="module")
def net():
    return _load("functional_internet_probe", "_internet.py")


@pytest.fixture(scope="module")
def ft():
    return _load("ft_internet_probe", "ft.py")


@pytest.fixture(scope="module")
def vt():
    return _load("vt_internet_probe", "vt.py")


# --- _internet.py ---------------------------------------------------------------


def test_the_default_answer_is_never(net) -> None:
    assert net.INTERNET_DEFAULT == "never"
    assert set(net.INTERNET_CHOICES) == {"never", "always", "unset"}


@pytest.mark.parametrize("answer", ["never", "always"])
def test_config_body_sets_the_one_field(net, answer: str) -> None:
    assert net.internet_config_body(answer) == {"changes": {"internet_access": answer}}


def test_unset_sends_nothing(net) -> None:
    assert net.internet_config_body("unset") is None
    assert net.expected_answer("unset") == ""


def test_config_body_refuses_an_unknown_answer(net) -> None:
    with pytest.raises(ValueError):
        net.internet_config_body("sometimes-ish")


def test_switch_words(net) -> None:
    assert net.internet_switch("on") == "always"
    assert net.internet_switch("off") == "never"
    with pytest.raises(ValueError):
        net.internet_switch("maybe")


def test_config_response_accepts_an_applied_answer(net) -> None:
    net.check_config_response(200, json.dumps({"applied": ["internet_access"], "rejected": {}}))


@pytest.mark.parametrize("status, body, needle", [
    (401, "admin session required", "401"),
    (200, json.dumps({"applied": [], "rejected": {"internet_access": "set in the environment"}}),
     "set in the environment"),
    (200, json.dumps({"applied": [], "rejected": {}}), "did not apply"),
    (200, "<html>", "not JSON"),
])
def test_config_response_refusals(net, status: int, body: str, needle: str) -> None:
    with pytest.raises(SystemExit) as e:
        net.check_config_response(status, body)
    assert needle in str(e.value)


def test_readback_accepts_the_asked_answer(net) -> None:
    doc = net.check_internet_readback(200, json.dumps({"answer": "never"}), "never")
    assert doc["answer"] == "never"


def test_readback_refuses_a_different_answer(net) -> None:
    body = json.dumps({"answer": "always", "answer_locked": True, "answer_source": "environment"})
    with pytest.raises(SystemExit) as e:
        net.check_internet_readback(200, body, "never")
    assert "did not take" in str(e.value) and "environment" in str(e.value)


def test_readback_refuses_an_unset_answer_when_never_was_asked(net) -> None:
    with pytest.raises(SystemExit):
        net.check_internet_readback(200, json.dumps({"answer": ""}), "never")


def test_readback_of_unset_checks_nothing(net) -> None:
    assert net.check_internet_readback(200, json.dumps({"answer": "always"}), "unset")["answer"] == "always"


def test_readback_refuses_a_failed_read(net) -> None:
    with pytest.raises(SystemExit):
        net.check_internet_readback(500, "boom", "never")


def test_an_inherited_pin_is_found_and_dropped_in_any_case(net) -> None:
    env = {"internet_access": "always", "PATH": "x"}
    assert net.pinned_internet(env) == "always"
    assert net.without_internet_pin(env) == {"PATH": "x"}
    assert net.pinned_internet({"PATH": "x"}) is None


# --- ft.py ----------------------------------------------------------------------


@pytest.mark.parametrize("cmd", ["up", "reset"])
def test_ft_up_defaults_to_never(ft, cmd: str) -> None:
    assert ft.build_parser().parse_args([cmd]).internet == "never"


@pytest.mark.parametrize("answer", ["never", "always", "unset"])
def test_ft_up_takes_each_answer(ft, answer: str) -> None:
    assert ft.build_parser().parse_args(["up", "--with-core", "--internet", answer]).internet == answer


def test_ft_up_refuses_sometimes(ft) -> None:
    with pytest.raises(SystemExit):
        ft.build_parser().parse_args(["up", "--internet", "sometimes"])


@pytest.mark.parametrize("action", ["on", "off", "status"])
def test_ft_internet_subcommand(ft, action: str) -> None:
    args = ft.build_parser().parse_args(["internet", action])
    assert args.action == action and args.fn is ft.cmd_internet


def test_ft_internet_subcommand_refuses_other_words(ft) -> None:
    with pytest.raises(SystemExit):
        ft.build_parser().parse_args(["internet", "sometimes"])


def test_ft_apply_internet_posts_to_the_runs_own_core_and_reads_back(ft, monkeypatch) -> None:
    calls = []

    def fake_post(url, obj, token=None, timeout=120.0):
        calls.append(("POST", url, obj, token))
        return 200, json.dumps({"applied": ["internet_access"], "rejected": {}})

    def fake_request(method, url, body=None, headers=None, timeout=120.0, device=True):
        calls.append((method, url, None, (headers or {}).get("authorization")))
        return 200, json.dumps({"answer": "never", "answer_locked": False})

    monkeypatch.setattr(ft, "_post_json", fake_post)
    monkeypatch.setattr(ft, "_request", fake_request)
    rec = ft.apply_internet(ft.CORE_URL, "tok", "never")
    assert calls == [
        ("POST", f"{ft.CORE_URL}/v1/admin/config", {"changes": {"internet_access": "never"}}, "tok"),
        ("GET", f"{ft.CORE_URL}/v1/admin/internet", None, "Bearer tok"),
    ]
    assert rec == {"requested": "never", "answer": "never", "pinned": False, "how": "admin config API"}
    ft._safety.check_url(ft.CORE_URL)


def test_ft_apply_internet_unset_only_reads(ft, monkeypatch) -> None:
    monkeypatch.setattr(ft, "_post_json", lambda *a, **k: pytest.fail("unset must not POST"))
    monkeypatch.setattr(ft, "_request", lambda *a, **k: (200, json.dumps({"answer": ""})))
    assert ft.apply_internet(ft.CORE_URL, "tok", "unset")["answer"] == ""


def test_ft_apply_internet_fails_when_it_did_not_take(ft, monkeypatch) -> None:
    monkeypatch.setattr(ft, "_post_json",
                        lambda *a, **k: (200, json.dumps({"applied": ["internet_access"], "rejected": {}})))
    monkeypatch.setattr(ft, "_request", lambda *a, **k: (200, json.dumps({"answer": "always"})))
    with pytest.raises(SystemExit):
        ft.apply_internet(ft.CORE_URL, "tok", "never")


def test_ft_plan_internet(ft) -> None:
    core = ft.plan_internet("never", None, with_core=True)
    assert core["requested"] == "never" and not core["pinned"]
    stub = ft.plan_internet("never", None, with_core=False)
    assert stub["pinned"] and "no core" in stub["how"]
    assert not ft.plan_internet("unset", None, with_core=False)["pinned"]
    pinned = ft.plan_internet("never", " Always ", with_core=True)
    assert pinned["answer"] == "always" and pinned["pinned"]


def test_ft_core_env_drops_an_inherited_answer(ft, monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(ft, "seed_run_voices", lambda dom: dom / "piper_voices")
    monkeypatch.setenv("Internet_Access", "always")
    args = ft.build_parser().parse_args(["up", "--with-core"])
    env = ft.core_env(tmp_path, args, {})
    assert ft._internet.pinned_internet(env) is None
    env = ft.core_env(tmp_path, args, {"INTERNET_ACCESS": "never"})
    assert ft._internet.pinned_internet(env) == "never"


def _write_current(ft, monkeypatch, tmp_path, state: dict) -> Path:
    current = tmp_path / "current.json"
    current.write_text(json.dumps(state), encoding="utf-8")
    monkeypatch.setattr(ft, "CURRENT", current)
    return current


def test_ft_internet_on_switches_and_records(ft, monkeypatch, tmp_path) -> None:
    current = _write_current(ft, monkeypatch, tmp_path, {
        "admin_token": "tok", "core_url": ft.CORE_URL,
        "internet": {"requested": "never", "answer": "never", "pinned": False, "how": "admin config API"}})
    seen = []

    def fake_apply(core_url, token, answer):
        seen.append((core_url, token, answer))
        return {"requested": answer, "answer": answer, "pinned": False, "how": "admin config API"}

    monkeypatch.setattr(ft, "apply_internet", fake_apply)
    ft.cmd_internet(ft.build_parser().parse_args(["internet", "on"]))
    assert seen == [(ft.CORE_URL, "tok", "always")]
    assert json.loads(current.read_text(encoding="utf-8"))["internet"]["answer"] == "always"


def test_ft_internet_refuses_a_pinned_or_coreless_run(ft, monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(ft, "apply_internet", lambda *a: pytest.fail("must not send"))
    _write_current(ft, monkeypatch, tmp_path, {
        "admin_token": "tok", "core_url": ft.CORE_URL,
        "internet": {"answer": "never", "pinned": True, "how": "--env INTERNET_ACCESS"}})
    with pytest.raises(SystemExit):
        ft.cmd_internet(ft.build_parser().parse_args(["internet", "off"]))
    _write_current(ft, monkeypatch, tmp_path, {"internet": {"answer": "never", "pinned": True}})
    with pytest.raises(SystemExit):
        ft.cmd_internet(ft.build_parser().parse_args(["internet", "on"]))


# --- vt.py ----------------------------------------------------------------------


def test_vt_up_defaults_to_never_in_the_core_environment(vt, monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("internet_access", "always")      # the shell's own: dropped
    args = vt.build_parser().parse_args(["up"])
    assert args.internet == "never"
    env = vt.core_env(tmp_path, args)
    assert vt._internet.pinned_internet(env) == "never"
    assert "internet_access" not in env


def test_vt_up_internet_choices(vt, tmp_path) -> None:
    always = vt.core_env(tmp_path, vt.build_parser().parse_args(["up", "--internet", "always"]))
    assert always["INTERNET_ACCESS"] == "always"
    assert vt.internet_env(vt.build_parser().parse_args(["up", "--internet", "unset"])) == {}
    pinned = vt.core_env(tmp_path, vt.build_parser().parse_args(
        ["up", "--env", "INTERNET_ACCESS=always"]))
    assert pinned["INTERNET_ACCESS"] == "always"
    with pytest.raises(SystemExit):
        vt.build_parser().parse_args(["up", "--internet", "sometimes"])


def test_seed_writes_the_answer_before_boot(net, tmp_path) -> None:
    env = tmp_path / ".env"
    assert net.seed_env_file(env, "never", None, False) is True
    assert env.read_text(encoding="utf-8") == "INTERNET_ACCESS=never\n"


@pytest.mark.parametrize("answer,pin,existed", [
    ("unset", None, False),
    ("never", "always", False),
    ("never", None, True),
])
def test_seed_leaves_things_alone(net, tmp_path, answer, pin, existed) -> None:
    env = tmp_path / ".env"
    assert net.seed_env_file(env, answer, pin, existed) is False
    assert not env.exists()


def test_seed_never_overwrites_a_file(net, tmp_path) -> None:
    env = tmp_path / ".env"
    env.write_text("OTHER=1\n", encoding="utf-8")
    assert net.seed_env_file(env, "never", None, False) is False
    assert env.read_text(encoding="utf-8") == "OTHER=1\n"


def test_ft_seeds_before_the_core_starts() -> None:
    src = (SUITE / "ft.py").read_text(encoding="utf-8")
    seed = src.index("_internet.seed_env_file(")
    boot = src.index('core_pid = start_detached([sys.executable, "-c", core_boot(bind)]')
    assert seed < boot
