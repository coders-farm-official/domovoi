"""The installer fetches every needful whatever the internet answer (owner,
2026-12-07: "even if they answer no right then but have internet, it should
still download all the needfuls"; an offline setup is the offline kit's
job). The core keeps "never" as it is: only the install's own snippets in
scripts/linux/provision.sh (which the Windows installer runs inside its WSL
distro, and the Mac installer inside its VM) hold the gate open.

Two gaps this closes:

* The whisper step's download goes through huggingface_hub, which never
  asks the egress gate: under "never" domovoi.config sets HF_HUB_OFFLINE=1
  at import (egress.apply_process_env), so ``--internet never`` died at the
  whisper step with LocalEntryNotFoundError. PY_WHISPER puts "0" in the
  environment before anything imports domovoi (a value already there wins).
* Domovoi's wake word (domovoi_v1) and the openWakeWord base models were
  only ever copied from an offline kit: online the piper step now fetches
  both (PY_WAKE_DOWNLOAD), held open, never fatal.

This file runs the snippets as the script holds them, with the downloads
replaced (no network). The step's bash side (the warning, the finish
step's repeat, the rerun until they are here) is the hermetic harness's
(scripts/linux/tests/test-provision.sh, ``wake_*`` cases).
"""

from __future__ import annotations

import dataclasses
import hashlib
import logging
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from domovoi import egress, kit_rooms
from domovoi import wake_default as wd
from domovoi.config import settings
from domovoi.satellite_media import cache, fetchers

REPO = Path(__file__).resolve().parents[2]
PROVISION = REPO / "scripts" / "linux" / "provision.sh"


def _script() -> str:
    return PROVISION.read_text(encoding="utf-8")


def _snippet(var: str) -> str:
    m = re.search(rf"^{var}='(#provision:[^']*)'$", _script(), re.MULTILINE)
    assert m, f"{var} not found in provision.sh"
    return m.group(1)


def _bash_function(name: str) -> str:
    s = _script()
    start = s.index(f"\n{name}() {{\n") + 1
    return s[start:s.index("\n}\n", start) + 2]


def _run(var: str, argv: list[str], monkeypatch, capsys) -> tuple[int, list[str]]:
    monkeypatch.setattr("sys.argv", ["-c", *argv])
    monkeypatch.setattr(logging, "basicConfig", lambda **kw: None)
    capsys.readouterr()
    code = 0
    try:
        exec(compile(_snippet(var), f"<provision.sh {var}>", "exec"), {"__name__": "__main__"})  # noqa: S102 — the script's own snippet
    except SystemExit as e:
        code = int(e.code or 0)
    return code, capsys.readouterr().out.splitlines()


# ─── whisper: HF_HUB_OFFLINE ─────────────────────────────────────────────


def test_whisper_snippet_turns_hf_offline_off_before_any_import():
    lines = [ln.strip() for ln in _snippet("PY_WHISPER").splitlines()]
    sets = lines.index('os.environ["HF_HUB_OFFLINE"] = "0"')
    imports = [i for i, ln in enumerate(lines) if re.match(r"(from|import) (domovoi|faster_whisper|huggingface_hub)\b", ln)]
    assert imports and sets < min(imports), "HF_HUB_OFFLINE=0 must be set before domovoi (config) or the hub is imported"


def test_a_value_already_set_wins_over_never(monkeypatch):
    """What the snippet relies on: under never, apply_process_env leaves a
    non-empty HF_HUB_OFFLINE alone, so "0" stands and the hub downloads."""
    monkeypatch.setenv("HF_HUB_OFFLINE", "0")
    with egress.override_policy("never"):
        assert egress.apply_process_env() is False
    assert os.environ["HF_HUB_OFFLINE"] == "0"


def test_under_never_the_snippets_preamble_leaves_the_hub_online(tmp_path):
    """The real thing, in a fresh interpreter: INTERNET_ACCESS=never, the
    snippet's own lines up to (not including) the download, then
    domovoi.config (apply_process_env) and huggingface_hub's own reading of
    its constant. No download is made."""
    lines = _snippet("PY_WHISPER").splitlines()
    # Up to the download: drop the faster_whisper import (not installed in
    # CI's test environment) and the download itself.
    preamble = "\n".join(
        ln for ln in lines
        if not ln.startswith(("print(download_model", "import_faster_whisper()",
                              "from faster_whisper")))
    # huggingface_hub reads HF_HUB_OFFLINE once, at import: the variable
    # after domovoi.config's apply_process_env is what decides. Where the
    # library is installed (not in CI's test environment), its own reading
    # is checked too; elsewhere it prints "-".
    probe = preamble + (
        "\nimport domovoi.config"
        "\nfrom domovoi import egress"
        "\nassert egress.policy() == 'never', egress.policy()"
        "\ntry:"
        "\n    import huggingface_hub.constants as c"
        "\n    hub = str(c.HF_HUB_OFFLINE)"
        "\nexcept ImportError:"
        "\n    hub = '-'"
        "\nprint(os.environ.get('HF_HUB_OFFLINE'), hub)\n")
    env = {k: v for k, v in os.environ.items() if k != "HF_HUB_OFFLINE"}
    env.update(INTERNET_ACCESS="never", HF_HOME=str(tmp_path / "hf"), PYTHONPATH=str(REPO))
    out = subprocess.run([sys.executable, "-c", probe, "small.en", "rev"], cwd=REPO, env=env,
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-2000:]
    assert out.stdout.split()[-2] == "0", out.stdout
    assert out.stdout.split()[-1] in ("False", "-"), out.stdout
    assert not (tmp_path / "hf").exists(), "nothing downloaded"

    # The control: without the snippet's line, never turns the hub offline.
    control = probe.replace('os.environ["HF_HUB_OFFLINE"] = "0"', "pass")
    out = subprocess.run([sys.executable, "-c", control, "small.en", "rev"], cwd=REPO, env=env,
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-2000:]
    assert out.stdout.split()[-2] == "1", out.stdout
    assert out.stdout.split()[-1] in ("True", "-"), out.stdout


def test_whisper_snippet_runs_online_only():
    """Kit mode copies the model off the stick and never runs the download
    (whose environment would otherwise override the kit's offline one)."""
    body = _bash_function("do_whisper")
    kit_branch, online_branch = body.split("  else\n", 1)
    assert "kit_whisper" in kit_branch and "PY_WHISPER" not in kit_branch
    assert 'svc_py -c "$PY_WHISPER"' in online_branch


# ─── wake words ──────────────────────────────────────────────────────────


@pytest.fixture
def wake_dirs(tmp_path, monkeypatch):
    """Throwaway wake-models folder and satellite media cache, two fake
    base models and a fake published word, each pinned to its fake bytes."""
    monkeypatch.setattr(settings, "wake_models_dir", str(tmp_path / "wake_models"))
    monkeypatch.setattr(cache, "CACHE_ROOT", tmp_path / "cache")
    monkeypatch.setattr(kit_rooms, "read_record", lambda *a, **k: None)
    blobs = {"melspectrogram.onnx": b"mel", "embedding_model.onnx": b"emb", "domovoi_v1.onnx": b"word"}
    pin = {n: (hashlib.sha256(b).hexdigest(), len(b)) for n, b in blobs.items()}
    monkeypatch.setattr(fetchers, "OWW_MODEL_FILES", {n: pin[n] for n in ("melspectrogram.onnx", "embedding_model.onnx")})
    word = wd.PUBLISHED[wd.NEW_INSTALL_WORD]
    monkeypatch.setitem(wd.PUBLISHED, word.slug, dataclasses.replace(
        word, sha256=pin["domovoi_v1.onnx"][0], size=pin["domovoi_v1.onnx"][1]))
    monkeypatch.setattr(wd, "ALLOW_DOWNLOAD_UNDER_STUBS", True)
    wd.reset_for_tests()
    calls: list[tuple[str, str]] = []
    state = {"fail": False}

    def fake_fetch(url, dest, *, sha256, size, progress=None):
        calls.append((Path(dest).name, egress.policy()))
        if state["fail"]:
            raise fetchers.PinnedFetchError("HTTP 503", reason=fetchers.PinnedFetchError.server_answered(503))
        Path(dest).write_bytes(blobs[Path(dest).name])

    monkeypatch.setattr(fetchers, "_fetch_pinned", fake_fetch)
    yield tmp_path, calls, state
    wd.reset_for_tests()


def test_wake_snippet_fetches_both_under_never(wake_dirs, monkeypatch, capsys):
    tmp, calls, _ = wake_dirs
    with egress.override_policy("never"):
        assert _run("PY_WAKE_DOWNLOAD", ["check"], monkeypatch, capsys)[0] == 1
        code, out = _run("PY_WAKE_DOWNLOAD", [], monkeypatch, capsys)
        assert code == 0, out
        assert _run("PY_WAKE_DOWNLOAD", ["check"], monkeypatch, capsys)[0] == 0
    assert sorted(n for n, _ in calls) == ["domovoi_v1.onnx", "embedding_model.onnx", "melspectrogram.onnx"]
    assert {p for _, p in calls} == {"always"}, "every fetch ran with the gate held open"
    assert (tmp / "wake_models" / "domovoi_v1.onnx").read_bytes() == b"word"
    assert (tmp / "cache" / "oww_models" / "melspectrogram.onnx").is_file()
    assert out[0].startswith("wake word: ") and out[1].startswith("base wake models: ")


def test_without_the_override_never_refuses_before_any_request(wake_dirs):
    """The control: the same two calls, not held open, ask nothing under
    never (the core's gate is unchanged)."""
    _, calls, _ = wake_dirs
    with egress.override_policy("never"):
        assert wd.fetch_published(wd.NEW_INSTALL_WORD)[0] is False
        assert fetchers.fetch_oww_models()[0] is False
    assert calls == []


def test_wake_snippet_failure_is_status_1_with_the_reason(wake_dirs, monkeypatch, capsys):
    tmp, calls, state = wake_dirs
    state["fail"] = True
    code, out = _run("PY_WAKE_DOWNLOAD", [], monkeypatch, capsys)
    assert code == 1
    assert len(calls) == 3, "every file is tried"
    assert "HTTP 503" in out[1]
    assert not (tmp / "wake_models" / "domovoi_v1.onnx").exists()


def test_check_holds_the_base_models_to_their_pins(wake_dirs, monkeypatch, capsys):
    """An old refresh's file of the right name but not the pinned bytes
    doesn't count as here."""
    tmp, _, _ = wake_dirs
    assert _run("PY_WAKE_DOWNLOAD", [], monkeypatch, capsys)[0] == 0
    assert _run("PY_WAKE_DOWNLOAD", ["check"], monkeypatch, capsys)[0] == 0
    mel = tmp / "cache" / "oww_models" / "melspectrogram.onnx"
    mel.write_bytes(b"MEL")                        # same size, other digest
    assert _run("PY_WAKE_DOWNLOAD", ["check"], monkeypatch, capsys)[0] == 1
    mel.write_bytes(b"mel, longer")                # other size
    assert _run("PY_WAKE_DOWNLOAD", ["check"], monkeypatch, capsys)[0] == 1
    assert mel.read_bytes() == b"mel, longer", "check removes nothing"


def test_check_writes_nothing(wake_dirs, monkeypatch, capsys):
    tmp, _, _ = wake_dirs
    assert _run("PY_WAKE_DOWNLOAD", ["check"], monkeypatch, capsys)[0] == 1
    assert not (tmp / "cache").exists() and not (tmp / "wake_models").exists()


def test_piper_step_fetches_online_and_copies_from_a_kit():
    body = _bash_function("do_piper")
    assert "if kit; then kit_wake_word; else fetch_wake_models; fi" in body
    fetch = _bash_function("fetch_wake_models")
    assert 'no_net "the wake word download"' in fetch
    assert "die " not in fetch, "never fatal"
    assert 'warn "$WAKE_MISSING_SAY' in fetch
    # Under never the core fetches neither and Refresh caches is refused:
    # its own words, from the household's answer.
    assert '[ "$(internet_policy)" = never ]' in fetch and "WAKE_MISSING_NEVER_MSG" in fetch
    snippet = _snippet("PY_WAKE_DOWNLOAD")
    held = snippet.split('with egress.override_policy("always"):\n', 1)[1]
    assert "wd.fetch_published(word)" in held and "fetchers.fetch_oww_models()" in held
    # A rerun after one with no internet tries again: online, the step's
    # check needs both here.
    assert "wake_ready" in _bash_function("check_piper")
    assert 'log "$WAKE_MISSING_SAY"' in _bash_function("do_finish")
