"""What Settings says about the AI engine beside its version
(``domovoi.ollama_engine``, ``GET /api/models/installed`` ``ai_engine``), and
the words the dashboard makes of it."""

from __future__ import annotations

import json
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from domovoi import egress, ollama_engine
from domovoi.config import settings

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def house(tmp_path, monkeypatch):
    """A house whose Ollama Domovoi installed, pinned to 0.40.26."""
    doc = tmp_path / "LINUX_HOST.md"
    doc.write_text("OLLAMA_VERSION=0.40.26\n", encoding="utf-8")
    unit = tmp_path / "ollama.service"
    unit.write_text("[Service]\nExecStart=/usr/local/bin/ollama serve\n", encoding="utf-8")
    stamp = tmp_path / "stamp"
    stamp.write_text("0.34.4 " + "a" * 64 + "\n", encoding="utf-8")
    monkeypatch.setattr(ollama_engine, "PIN_DOC", doc)
    monkeypatch.setattr(ollama_engine, "UNIT_FILE", unit)
    monkeypatch.setattr(ollama_engine, "STAMP_FILE", stamp)
    monkeypatch.setattr(ollama_engine, "UPDATE_DEFAULTS", tmp_path / "defaults")
    monkeypatch.setattr(ollama_engine, "WORK_DIR", tmp_path / "work")
    monkeypatch.setattr(ollama_engine, "PROC_DIR", tmp_path / "proc")
    (tmp_path / "work").mkdir()
    monkeypatch.setattr(settings, "ollama_url", "http://127.0.0.1:11434")
    with egress.override_policy("always"):
        yield tmp_path


def test_an_older_one_of_domovoi_s_is_installed_at_the_next_update(house):
    assert ollama_engine.describe("0.34.4") == {"ships": "0.40.26", "remote": False, "installs": "next-update",
                                                "reason": None, "retry_at": None}


def test_under_never_it_needs_internet(house):
    with egress.override_policy("never"):
        assert ollama_engine.describe("0.34.4")["installs"] == "needs-internet"


def test_a_newer_one_is_kept_and_the_same_says_nothing(house):
    assert ollama_engine.describe("0.41.0")["installs"] == "kept"
    assert ollama_engine.describe("0.40.26")["installs"] is None
    assert ollama_engine.describe(None)["installs"] is None


@pytest.mark.parametrize("what", ["no stamp", "another unit", "opted out"])
def test_an_ollama_domovoi_does_not_manage_is_never_said_to_be_updated(house, what):
    if what == "no stamp":
        (house / "stamp").unlink()
    elif what == "another unit":
        (house / "ollama.service").write_text("ExecStart=/opt/ollama serve\n", encoding="utf-8")
    else:
        (house / "defaults").write_text("DOMOVOI_MANAGE_OLLAMA_RELEASE=0\n", encoding="utf-8")
    assert ollama_engine.describe("0.34.4")["installs"] == "not-managed"


def test_an_ollama_on_another_computer_is_remote(house, monkeypatch):
    monkeypatch.setattr(settings, "ollama_url", "http://192.168.1.30:11434")
    assert ollama_engine.describe("0.34.4") == {"ships": "0.40.26", "remote": True, "installs": None,
                                                "reason": None, "retry_at": None}


def test_from_inside_a_mac_s_vm_nobody_is_named(house, monkeypatch):
    monkeypatch.setattr(settings, "ollama_url", "http://host.lima.internal:11434")
    assert ollama_engine.describe("0.34.4")["installs"] == "unknown"


def test_a_kits_ollama_is_wanted_only_when_newer_than_domovoi_s(house):
    assert ollama_engine.kit_is_newer("0.40.26")
    assert not ollama_engine.kit_is_newer("0.34.4")
    (house / "stamp").unlink()
    assert not ollama_engine.kit_is_newer("0.40.26")


def test_what_an_upgrade_is_doing_is_said(house):
    work, sha = house / "work", "b" * 64
    doc = house / "LINUX_HOST.md"
    doc.write_text(f"OLLAMA_VERSION=0.40.26\nOLLAMA_SHA256={sha}\nOLLAMA_SHA256_ARM64={sha}\n", encoding="utf-8")
    (work / "status").write_text("Ollama 0.40.26 did not answer.\n", encoding="utf-8")
    state = ollama_engine.describe("0.34.4")
    assert (state["installs"], state["reason"]) == ("failed", "Ollama 0.40.26 did not answer.")
    now = int(time.time())
    (work / "failed").write_text(f"0.40.26 {sha} {now}\n", encoding="utf-8")
    state = ollama_engine.describe("0.34.4")
    assert (state["installs"], state["retry_at"]) == ("retry-later", now + 86400)
    assert ollama_engine.pending_upgrade()["installs"] == "retry-later"
    # A day later, or for another pin, it is simply a try that failed.
    (work / "failed").write_text(f"0.40.26 {sha} {now - 90000}\n", encoding="utf-8")
    assert ollama_engine.describe("0.34.4")["installs"] == "failed"
    (work / "failed").write_text(f"0.40.26 {'c' * 64} {now}\n", encoding="utf-8")
    assert ollama_engine.describe("0.34.4")["installs"] == "failed"
    (work / "running").write_text("4242\n", encoding="utf-8")
    assert ollama_engine.describe("0.34.4")["installs"] == "failed"      # no such process
    (house / "proc" / "4242").mkdir(parents=True)
    (house / "proc" / "4242" / "cmdline").write_bytes(b"/usr/bin/sleep\x00")
    assert ollama_engine.describe("0.34.4")["installs"] == "failed"      # the number reused
    (house / "proc" / "4242" / "cmdline").write_bytes(b"/bin/bash\x00/usr/local/lib/x/ollama-upgrade.sh\x00")
    assert ollama_engine.describe("0.34.4")["installs"] == "installing"


def test_the_pin_shipped_is_the_document_s():
    assert ollama_engine.shipped()


def test_the_words(tmp_path):
    node = shutil.which("node")
    assert node, "node is required to read web/static JSX"
    source = (REPO_ROOT / "web" / "static" / "components.jsx").read_text(encoding="utf-8")
    start = source.index("const aiEngineWords")
    body = source[start:source.index("const AiEngineVersion", start)]
    cases = [
        {"ollama_version": {"version": "0.34.4"}, "ai_engine": {"ships": "0.40.26", "remote": False, "installs": "next-update"}},
        {"ollama_version": {"version": "0.40.26"}, "ai_engine": {"ships": "0.40.26", "remote": False, "installs": None}},
        {"ollama_version": {"version": None}, "ai_engine": {"ships": "0.40.26", "remote": True, "installs": None}},
        {"kind": "openai", "ollama_version": {"version": None}, "ai_engine": None},
        {"ollama_version": {"version": "0.34.4"}},
        {"ollama_version": {"version": "0.34.4"}, "ai_engine": {"ships": "0.40.26", "installs": "retry-later",
                                                               "reason": "It did not answer.", "retry_at": 2000000000}},
    ]
    js = tmp_path / "words.js"
    js.write_text(body + f"console.log(JSON.stringify({json.dumps(cases)}.map(aiEngineWords)));\n", encoding="utf-8")
    proc = subprocess.run([node, str(js)], capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert proc.returncode == 0, proc.stderr
    old, same, remote, other, older_web, held = json.loads(proc.stdout)
    assert "It did not answer." in held["note"] and "not tried again before" in held["note"]
    assert "Restart" not in held["note"]
    assert old["line"] == "AI engine: Ollama 0.34.4"
    assert old["note"] == "This Domovoi ships 0.40.26; it is installed at the next update, or when you press Restart Domovoi."
    assert same == {"line": "AI engine: Ollama 0.40.26", "note": None}
    assert "(version not known), on another computer" in remote["line"] and remote["note"] is None
    assert "not known" in other["line"] and "Ollama" not in other["line"]
    assert older_web is None
