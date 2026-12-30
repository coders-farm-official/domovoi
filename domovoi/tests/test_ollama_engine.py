"""The AI engine's state and its Update button (``domovoi.ollama_engine``,
``GET /api/models/installed`` ``ai_engine``), and the words the dashboard
makes of it."""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from domovoi import ai_engine_host, egress, ollama_engine
from domovoi.config import settings

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def house(tmp_path, monkeypatch):
    """A house whose Ollama Domovoi installed (0.34.4), the release here
    having checked 0.40.26, and the button set up."""
    doc = tmp_path / "LINUX_HOST.md"
    doc.write_text("OLLAMA_VERSION=0.40.26\n", encoding="utf-8")
    unit = tmp_path / "ollama.service"
    unit.write_text("[Service]\nExecStart=/usr/local/bin/ollama serve\n", encoding="utf-8")
    stamp = tmp_path / "stamp"
    stamp.write_text("0.34.4 " + "a" * 64 + "\n", encoding="utf-8")
    pin = tmp_path / "pin"
    pin.write_text("0.40.26 " + "b" * 64 + " ollama-linux-amd64.tar.zst /opt/x/.env\n", encoding="utf-8")
    (tmp_path / "work").mkdir()
    for name, value in (("PIN_DOC", doc), ("UNIT_FILE", unit), ("STAMP_FILE", stamp), ("PIN_FILE", pin),
                        ("UPDATE_DEFAULTS", tmp_path / "defaults"), ("WORK_DIR", tmp_path / "work"),
                        ("PROC_DIR", tmp_path / "proc")):
        monkeypatch.setattr(ollama_engine, name, value)
    monkeypatch.setattr(ollama_engine, "_pressed_at", 0.0)
    monkeypatch.setattr(ai_engine_host, "host_engine", lambda: None)
    monkeypatch.setattr(settings, "ollama_url", "http://127.0.0.1:11434")
    with egress.override_policy("always"):
        yield tmp_path


def _running(house: Path, step: str = "downloading", what: bytes = b"/x/ollama-upgrade.sh") -> None:
    (house / "work" / "running").write_text("4242\n", encoding="utf-8")
    (house / "work" / "state").write_text(step + "\n", encoding="utf-8")
    (house / "proc" / "4242").mkdir(parents=True, exist_ok=True)
    (house / "proc" / "4242" / "cmdline").write_bytes(b"/bin/bash\x00" + what + b"\x00--run\x00")


def test_an_older_one_of_domovoi_s_gets_the_button(house):
    assert ollama_engine.describe("0.34.4") == {"ships": "0.40.26", "remote": False, "installs": "ready",
                                                "phase": None, "reason": None, "on_hand": False,
                                                "host_side": False}


def test_the_dashboard_s_read_starts_no_process(house, monkeypatch):
    """The web unit sets NoNewPrivileges, so a sudo question there would
    always say no and the button would never show."""
    for name in ("run", "Popen"):
        monkeypatch.setattr(ollama_engine.subprocess, name, lambda *a, **k: pytest.fail("a process"))
    assert ollama_engine.describe("0.34.4")["installs"] == "ready"



@pytest.mark.parametrize("host", [True, False])
def test_health_mentions_a_mac_s_ready_update_too(house, monkeypatch, host):
    from domovoi import house_check
    from domovoi.clients import ollama as ollama_client

    async def _version(*a, **k):
        return {"version": "0.34.4"}

    monkeypatch.setattr(ollama_client, "server_version", _version)
    monkeypatch.setattr(settings, "ollama_url", "http://host.lima.internal:11434")
    (house / "stamp").unlink()          # no Ollama of the VM's own
    if host:
        monkeypatch.setattr(ai_engine_host, "host_engine", lambda: {"version": "0.40.26"})
    found = asyncio.run(house_check.check_ai_engine(admin=True))
    assert (found is not None) is host


def test_a_reason_about_another_release_is_not_said(house):
    (house / "work" / "status").write_text("It did not answer.\n0.39.0\n", encoding="utf-8")
    assert ollama_engine.describe("0.34.4")["installs"] == "ready"
    (house / "work" / "status").write_text("It did not answer.\n0.40.26\n", encoding="utf-8")
    assert ollama_engine.describe("0.34.4")["installs"] == "failed"


def test_the_button_names_what_it_would_install(house):
    (house / "LINUX_HOST.md").write_text("OLLAMA_VERSION=0.41.0\n", encoding="utf-8")
    assert ollama_engine.describe("0.34.4")["ships"] == "0.40.26"


def test_a_try_that_did_not_work_says_why_and_can_be_tried_again(house):
    (house / "work" / "status").write_text("Ollama 0.40.26 did not answer.\n", encoding="utf-8")
    state = ollama_engine.describe("0.34.4")
    assert (state["installs"], state["reason"]) == ("failed", "Ollama 0.40.26 did not answer.")


def test_under_never_only_a_file_on_hand_gets_the_button(house):
    with egress.override_policy("never"):
        assert ollama_engine.describe("0.34.4")["installs"] == "needs-internet"
        (house / "work" / "kit-ready").write_text("0.40.26 " + "b" * 64 + "\n", encoding="utf-8")
        assert ollama_engine.describe("0.34.4")["installs"] == "needs-internet"      # the file is gone
        (house / "work" / "0.40.26-ollama-linux-amd64.tar.zst.part").write_bytes(b"x")
        state = ollama_engine.describe("0.34.4")
        assert (state["installs"], state["on_hand"]) == ("ready", True)


def test_current_or_newer_has_no_button(house):
    assert ollama_engine.describe("0.40.26")["installs"] is None
    assert ollama_engine.describe("0.41.0")["installs"] == "kept"
    assert ollama_engine.describe(None)["installs"] is None


@pytest.mark.parametrize("what", ["no stamp", "another unit", "opted out"])
def test_an_ollama_domovoi_does_not_manage_has_no_button(house, what):
    if what == "no stamp":
        (house / "stamp").unlink()
    elif what == "another unit":
        (house / "ollama.service").write_text("ExecStart=/opt/ollama serve\n", encoding="utf-8")
    else:
        (house / "defaults").write_text("DOMOVOI_MANAGE_OLLAMA_RELEASE=0\n", encoding="utf-8")
    assert ollama_engine.describe("0.34.4")["installs"] == "not-managed"


def test_a_server_that_cannot_start_it_has_no_button(house):
    (house / "pin").unlink()
    assert ollama_engine.describe("0.34.4")["installs"] == "not-ready"


def test_another_computer_s_and_a_vm_s_host_have_no_button(house, monkeypatch):
    monkeypatch.setattr(settings, "ollama_url", "http://192.168.1.30:11434")
    assert ollama_engine.describe("0.34.4")["installs"] is None
    assert ollama_engine.describe("0.34.4")["remote"] is True
    # A Mac whose side says nothing about the AI engine.
    monkeypatch.setattr(settings, "ollama_url", "http://host.lima.internal:11434")
    assert ollama_engine.describe("0.34.4")["installs"] == "unknown"


def test_a_running_one_says_its_step_and_a_reused_number_does_not(house):
    _running(house, "waiting")
    state = ollama_engine.describe(None)
    assert (state["installs"], state["phase"]) == ("installing", "waiting")
    _running(house, "waiting", what=b"/usr/bin/sleep")
    assert ollama_engine.describe(None)["installs"] is None


def _start(updating: bool = False, running: str = "0.34.4") -> dict:
    return asyncio.run(ollama_engine.start(running, updating))


def test_one_press_starts_one_run(house, monkeypatch):
    started = []
    monkeypatch.setattr(ollama_engine, "_start_unit", lambda: (started.append(1) or True, None))
    assert _start() == {"ok": True, "error": None, "in_progress": False}
    second = _start()
    assert (second["ok"], second["in_progress"]) == (False, True)
    assert started == [1]


@pytest.mark.parametrize("why", ["updating", "running", "current"])
def test_a_press_is_refused(house, monkeypatch, why):
    monkeypatch.setattr(ollama_engine, "_start_unit", lambda: pytest.fail("started"))
    if why == "running":
        _running(house)
    answer = _start(updating=why == "updating", running="0.40.26" if why == "current" else "0.34.4")
    assert answer["ok"] is False and answer["error"]


def test_the_start_command_is_fixed(monkeypatch):
    seen = {}

    def _run(cmd, **kw):
        seen["cmd"] = cmd
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(ollama_engine, "_systemctl", lambda: "/usr/bin/systemctl")
    monkeypatch.setattr(ollama_engine.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(ollama_engine.subprocess, "run", _run)
    assert ollama_engine._start_unit() == (True, None)
    assert seen["cmd"] == ["/usr/bin/sudo", "-n", "/usr/bin/systemctl", "--no-block", "start",
                           "domovoi-ollama-upgrade.service"]


def test_a_kits_ollama_is_wanted_only_when_newer_than_domovoi_s(house):
    assert ollama_engine.kit_is_newer("0.40.26")
    assert not ollama_engine.kit_is_newer("0.34.4")
    (house / "stamp").unlink()
    assert not ollama_engine.kit_is_newer("0.40.26")


def test_the_pin_shipped_is_the_document_s():
    assert ollama_engine.shipped()


def test_the_words(tmp_path):
    node = shutil.which("node")
    assert node, "node is required to read web/static JSX"
    source = (REPO_ROOT / "web" / "static" / "components.jsx").read_text(encoding="utf-8")
    start = source.index("const AI_ENGINE_PHASES")
    body = source[start:source.index("/* The Models page's card.", start)]
    version = {"version": "0.34.4"}

    def engine(installs, **kw):
        return {"ollama_version": version, "ai_engine": {"ships": "0.40.26", "installs": installs, **kw}}

    cases = [engine("ready"), engine("ready", on_hand=True), engine("installing", phase="waiting"), engine("installing", phase="waiting", host_side=True),
             engine("failed", reason="It did not answer."), engine("needs-internet"), engine("not-ready"),
             engine(None), {"kind": "openai", "ai_engine": None}, {"ollama_version": version}]
    js = tmp_path / "words.js"
    js.write_text(body + f"console.log(JSON.stringify({json.dumps(cases)}.map(aiEngineWords)));\n",
                  encoding="utf-8")
    proc = subprocess.run([node, str(js)], capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert proc.returncode == 0, proc.stderr
    ready, kit, waiting, waiting_mac, failed, never, not_ready, current, other, older_web = json.loads(proc.stdout)
    assert ready["button"] == "Update" and "About 2 GB" in ready["note"]
    assert "offline kit" in kit["note"] and "2 GB" not in kit["note"]
    assert waiting["busy"] and waiting["button"] is None and "Waiting for a reply" in waiting["note"]
    assert "then it switches" in waiting["note"] and "stops" in waiting_mac["note"] and "then it switches" not in waiting_mac["note"]
    assert failed["button"] == "Try again" and "It did not answer." in failed["note"]
    assert never["button"] is None and "internet access is turned off" in never["note"]
    assert not_ready["button"] is None and "can’t be updated from this page" in not_ready["note"]
    assert current == {"value": "Ollama 0.34.4", "note": None, "button": None, "busy": False}
    assert "Ollama" not in other["value"] and other["button"] is None
    assert older_web is None
