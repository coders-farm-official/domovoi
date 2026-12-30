"""The AI engine's update on a host side (``domovoi.ai_engine_host``): what a
Mac declares, the one claim, its reports, and the card's state."""

from __future__ import annotations

import pytest

from domovoi import ai_engine_host, egress, ollama_engine, windows_side
from domovoi.config import settings


@pytest.fixture
def mac(tmp_path, monkeypatch):
    monkeypatch.setenv("DOMOVOI_WINDOWS_UPDATE_DIR", str(tmp_path))
    monkeypatch.setattr(ai_engine_host, "host_engine", lambda: {"version": "0.40.26"})
    monkeypatch.setattr(ollama_engine, "_pressed_at", 0.0)
    monkeypatch.setattr(ollama_engine, "WORK_DIR", tmp_path / "none")
    monkeypatch.setattr(settings, "ollama_url", "http://host.lima.internal:11434")
    with egress.override_policy("always"):
        yield tmp_path


def test_a_mac_that_declares_it_gets_the_button(mac):
    state = ollama_engine.describe("0.34.4")
    assert (state["installs"], state["ships"], state["remote"]) == ("ready", "0.40.26", False)
    assert ollama_engine.describe("0.40.26")["installs"] is None
    with egress.override_policy("never"):
        assert ollama_engine.describe("0.34.4")["installs"] == "needs-internet"


def test_the_request_is_claimed_once_and_only_the_claimer_reports(mac):
    ai_engine_host.new_request()
    request = ai_engine_host.pending_request()
    assert request and set(request) == {"id", "at"}
    assert ollama_engine.describe("0.34.4")["phase"] == "waiting-host"
    token = ai_engine_host.claim(request["id"])
    assert token and ai_engine_host.claim(request["id"]) is None and ai_engine_host.pending_request() is None
    assert not ai_engine_host.report(request["id"], "x" * 32, phase="downloading")
    assert not ai_engine_host.report(request["id"], token, phase="anything")
    assert not ai_engine_host.report(request["id"], token, outcome="perhaps")
    assert ai_engine_host.report(request["id"], token, phase="switching")
    assert ollama_engine.describe(None)["phase"] == "switching"
    assert ai_engine_host.report(request["id"], token, outcome="failed", reason="It did not\nanswer.")
    state = ollama_engine.describe("0.34.4")
    assert (state["installs"], state["reason"]) == ("failed", "It did not answer.")
    assert not ai_engine_host.report(request["id"], token, outcome="ok")       # finished


def test_a_failed_switch_is_said_even_when_ollama_is_down(mac):
    ai_engine_host.new_request()
    rid = ai_engine_host.pending_request()["id"]
    token = ai_engine_host.claim(rid)
    assert ai_engine_host.report(rid, token, outcome="failed", reason="The new AI engine did not start.")
    state = ollama_engine.describe(None)
    assert (state["installs"], state["reason"]) == ("failed", "The new AI engine did not start.")


def test_a_failed_switch_with_ollama_down_is_no_button_under_never(mac):
    ai_engine_host.new_request()
    rid = ai_engine_host.pending_request()["id"]
    token = ai_engine_host.claim(rid)
    assert ai_engine_host.report(rid, token, outcome="failed", reason="The new AI engine did not start.")
    with egress.override_policy("never"):
        state = ollama_engine.describe(None)
    assert (state["installs"], state["reason"]) == ("needs-internet", "The new AI engine did not start.")


@pytest.mark.parametrize("claimed, after", [(False, ai_engine_host.UNCLAIMED_SEC),
                                            (True, ai_engine_host.SILENT_SEC)])
def test_a_request_nobody_finishes_fails(mac, monkeypatch, claimed, after):
    ai_engine_host.new_request()
    if claimed:
        ai_engine_host.claim(ai_engine_host.pending_request()["id"])
    now = ai_engine_host.time.time()
    monkeypatch.setattr(ai_engine_host.time, "time", lambda: now + after + 1)
    assert ai_engine_host.current()[0] == "failed"


@pytest.mark.parametrize("engine, declared", [
    ({"updates": 1, "version": "v0.40.26"}, {"version": "0.40.26"}),
    ({"updates": 0, "version": "0.40.26"}, None),
    ({"updates": 1, "version": "latest"}, None),
    (None, None),
])
def test_what_side_json_must_say(monkeypatch, tmp_path, engine, declared):
    doc = {"version": "1.6.2", "kind": "mac", **({"ai_engine": engine} if engine else {})}
    monkeypatch.setattr(windows_side, "read_side", lambda: None)
    monkeypatch.setattr(windows_side, "_read_side_doc", lambda path, what: doc)
    assert windows_side.read_host_side().get("ai_engine") == declared
