"""Ollama's answers-at-once helper (scripts/linux/ollama-parallel.py, 1.5.0).

The core decides how many requests Ollama answers at once and writes the
number into a request file; this root-owned helper, started by a path
unit, puts it into Ollama's unit and restarts Ollama when it changed.
These cover what it decides: the request's validation (one digit 1-4,
never a link, a pipe or a long file, never quoted back), the unit edit
(byte-identical to provision.sh's own text for every number, Domovoi's
unit only), the restart only on a change, and the state it leaves.

No root, no systemd: the script takes its paths and its systemctl as
parameters.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "linux" / "ollama-parallel.py"
PROVISION = REPO_ROOT / "scripts" / "linux" / "provision.sh"
UNITS = REPO_ROOT / "scripts" / "linux" / "units"

_spec = importlib.util.spec_from_file_location("domovoi_ollama_parallel_script", SCRIPT)
op = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(op)


def provision_unit(n: int) -> str:
    """What provision.sh's ollama_unit_text writes for ``n``: its two
    heredocs with the Environment= line between them for more than 1."""
    script = PROVISION.read_text(encoding="utf-8")
    m = re.search(r"^ollama_unit_text\(\) \{\n(.*?)\n\}$", script, re.M | re.S)
    assert m, "ollama_unit_text() not found in provision.sh"
    parts = re.findall(r"cat <<'EOF'\n(.*?)\nEOF", m.group(1), re.S)
    assert len(parts) == 2
    mid = f"Environment=OLLAMA_NUM_PARALLEL={n}\n" if n > 1 else ""
    return parts[0] + "\n" + mid + parts[1] + "\n"


class FakeSystemctl:
    def __init__(self, fail: str | None = None) -> None:
        self.calls: list[list[str]] = []
        self.fail = fail

    def __call__(self, args: list[str]) -> int:
        self.calls.append(list(args))
        return 1 if self.fail and self.fail == args[0] else 0


@pytest.fixture
def box(tmp_path: Path):
    unit = tmp_path / "etc" / "ollama.service"
    unit.parent.mkdir()
    unit.write_text(provision_unit(1), encoding="utf-8", newline="\n")
    req = tmp_path / "state" / "request" / "parallel"
    req.parent.mkdir(parents=True)
    state = tmp_path / "state" / "applied.json"
    return unit, req, state


def _apply(box, fake: FakeSystemctl | None = None) -> tuple[dict, FakeSystemctl]:
    unit, req, state = box
    fake = fake or FakeSystemctl()
    doc = op.apply(request_path=str(req), state_path=str(state), unit_path=str(unit), run=fake,
                   chown_root=False, now=0.0)
    on_disk = json.loads(state.read_text(encoding="utf-8"))
    assert on_disk == doc
    return doc, fake


def _write(path: Path, data: bytes) -> None:
    path.write_bytes(data)


@pytest.mark.parametrize("n", [1, 2, 3, 4])
def test_the_edit_is_provisions_own_text_for_every_number(n: int) -> None:
    for start in (1, 2, 3, 4):
        assert op.set_parallel(provision_unit(start), n) == provision_unit(n)
    assert op.unit_parallel(provision_unit(n)) == n


def test_a_request_applies_and_restarts_ollama_once(box) -> None:
    unit, req, _state = box
    _write(req, b"2\n")
    doc, fake = _apply(box)
    assert unit.read_text(encoding="utf-8") == provision_unit(2)
    assert fake.calls == [["daemon-reload"], ["restart", "ollama.service"]]
    assert doc["requested"] == 2 and doc["applied"] == 2 and doc["restarted"] is True
    assert doc["error"] is None and doc["at"] == "1970-01-01T00:00:00Z"


def test_the_same_number_again_changes_nothing(box) -> None:
    unit, req, _state = box
    unit.write_text(provision_unit(3), encoding="utf-8", newline="\n")
    _write(req, b"3")
    doc, fake = _apply(box)
    assert fake.calls == []
    assert doc["applied"] == 3 and doc["restarted"] is False and doc["error"] is None
    assert unit.read_text(encoding="utf-8") == provision_unit(3)


def test_one_takes_the_line_out(box) -> None:
    unit, req, _state = box
    unit.write_text(provision_unit(4), encoding="utf-8", newline="\n")
    _write(req, b"1\n")
    doc, fake = _apply(box)
    assert unit.read_text(encoding="utf-8") == provision_unit(1)
    assert "OLLAMA_NUM_PARALLEL" not in unit.read_text(encoding="utf-8")
    assert doc["applied"] == 1 and doc["restarted"] is True
    assert ["restart", "ollama.service"] in fake.calls


SECRET = b"hunter2-secret"


@pytest.mark.parametrize("data", [
    b"5\n", b"0", b"22\n", b"2\n\n", b" 2", b"2 \n", b"", b"two", b"\xff", b"2\r\n",
    b"9" * 17, SECRET,
])
def test_a_bad_request_changes_nothing_and_is_never_quoted(box, data: bytes, capsys) -> None:
    unit, req, state = box
    before = unit.read_bytes()
    _write(req, data)
    doc, fake = _apply(box)
    assert fake.calls == [] and unit.read_bytes() == before
    # No number claimed for a refused request: provision.sh would read one
    # as "the core owns this" (review L3).
    assert doc["requested"] is None and doc["error"] and doc["applied"] is None
    assert '"applied": null' in state.read_text(encoding="utf-8")
    if len(data.strip()) >= 4:
        assert data.decode("latin-1") not in state.read_text(encoding="utf-8")
        assert data.decode("latin-1") not in capsys.readouterr().out


def test_a_missing_request_changes_nothing(box) -> None:
    doc, fake = _apply(box)
    assert fake.calls == [] and doc["error"] == "no request" and doc["requested"] is None
    assert doc["applied"] is None


@pytest.mark.skipif(not hasattr(os, "symlink") or sys.platform == "win32", reason="needs POSIX links")
def test_a_link_is_refused(box, tmp_path: Path) -> None:
    unit, req, _state = box
    target = tmp_path / "elsewhere"
    target.write_bytes(b"2\n")
    os.symlink(target, req)
    before = unit.read_bytes()
    doc, fake = _apply(box)
    assert fake.calls == [] and unit.read_bytes() == before
    assert doc["error"] == "the request is a link"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs POSIX pipes")
def test_a_pipe_is_refused_without_blocking(box) -> None:
    unit, req, _state = box
    os.mkfifo(req)
    doc, fake = _apply(box)
    assert fake.calls == [] and doc["error"] == "the request is not a plain file"


def test_a_folder_is_refused(box) -> None:
    unit, req, _state = box
    req.mkdir()
    doc, fake = _apply(box)
    assert fake.calls == [] and doc["requested"] is None and doc["error"]


def test_a_unit_that_is_not_domovois_is_left_alone(box) -> None:
    unit, req, _state = box
    theirs = "[Service]\nExecStart=/usr/bin/ollama serve\nEnvironment=OLLAMA_NUM_PARALLEL=4\n"
    unit.write_text(theirs, encoding="utf-8", newline="\n")
    _write(req, b"2\n")
    doc, fake = _apply(box)
    assert unit.read_text(encoding="utf-8") == theirs
    assert fake.calls == []
    assert doc["error"] == "not Domovoi's ollama.service" and doc["applied"] is None and doc["requested"] == 2


def test_no_unit_at_all(box) -> None:
    unit, req, _state = box
    unit.unlink()
    _write(req, b"2\n")
    doc, fake = _apply(box)
    assert fake.calls == [] and doc["error"] == "no ollama.service to change"


def test_a_failed_restart_is_recorded(box) -> None:
    unit, req, _state = box
    _write(req, b"2\n")
    doc, _ = _apply(box, FakeSystemctl(fail="restart"))
    assert unit.read_text(encoding="utf-8") == provision_unit(2)
    assert doc["applied"] == 2 and doc["restarted"] is False
    assert doc["error"] == "ollama.service did not restart"


def test_the_state_is_what_provision_reads(box, tmp_path: Path) -> None:
    """provision.sh's ollama_parallel_owned reads ``"applied": n`` line by
    line; the helper's JSON must keep that shape."""
    _unit, req, state = box
    _write(req, b"3\n")
    _apply(box)
    text = state.read_text(encoding="utf-8")
    assert re.search(r'^\s*"applied":\s*3,?\s*$', text, re.M)
    script = PROVISION.read_text(encoding="utf-8")
    assert "OLLAMA_PARALLEL_STATE=${ROOT:-}/var/lib/domovoi-ollama-parallel/applied.json" in script


def test_main_refuses_without_root(monkeypatch) -> None:
    monkeypatch.setattr(op.os, "geteuid", lambda: 1000, raising=False)
    assert op.main([]) == 2


def test_the_fixed_paths() -> None:
    assert op.REQUEST_FILE == "/var/lib/domovoi-ollama-parallel/request/parallel"
    assert op.STATE_FILE == "/var/lib/domovoi-ollama-parallel/applied.json"
    assert op.UNIT_FILE == "/etc/systemd/system/ollama.service"


def test_the_units() -> None:
    path = (UNITS / "domovoi-ollama-parallel.path").read_text(encoding="utf-8")
    lines = path.splitlines()
    assert "PathChanged=/var/lib/domovoi-ollama-parallel/request/parallel" in lines
    assert "Unit=domovoi-ollama-parallel.service" in lines
    assert "WantedBy=paths.target" in lines
    svc = (UNITS / "domovoi-ollama-parallel.service").read_text(encoding="utf-8")
    lines = svc.splitlines()
    assert "ExecStart=/usr/bin/python3 -I -S /usr/local/lib/domovoi-ollama-parallel/ollama-parallel.py" in lines
    assert "Type=oneshot" in lines and "User=" not in svc
    assert "StartLimitBurst=6" in lines and "StartLimitIntervalSec=10min" in lines
    assert "ReadWritePaths=/etc/systemd/system" in lines and "ProtectSystem=strict" in lines
    for f in (SCRIPT, UNITS / "domovoi-ollama-parallel.path", UNITS / "domovoi-ollama-parallel.service"):
        assert b"\r\n" not in f.read_bytes(), f"{f.name} has CRLF line endings"


def test_the_script_uses_the_standard_library_only() -> None:
    import ast

    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    mods: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module.split(".")[0])
    assert mods <= {"__future__", "argparse", "errno", "json", "os", "re", "stat", "subprocess", "sys",
                    "time", "typing"}
