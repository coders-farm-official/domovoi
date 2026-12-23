"""scripts/dev/ci_apt.sh: CI's system packages, from the cached .deb files or
from apt with a time limit and three tries.

apt-get and dpkg here are stand-ins on PATH that write down how they were
called; CI_APT_SUDO is empty and CI_APT_ROOT a temporary folder, so nothing
on the machine is changed and nothing is downloaded.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from domovoi.tests.test_apply_update_script import BASH, requires_bash

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "dev" / "ci_apt.sh"

FAKE_APT = r"""#!/usr/bin/env bash
echo "apt-get $*" >>"$CALLS"
case " $* " in
  *" update "*)
    n=$(($(cat "$COUNT" 2>/dev/null || echo 0) + 1)); echo "$n" >"$COUNT"
    if [ "$n" -le "${HANG_UPDATES:-0}" ]; then sleep 60; fi ;;
  *" install "*)
    for a in "$@"; do
      case "$a" in Dir::Cache::Archives=*) : >"${a#*=}fake_1.0_amd64.deb" ;; esac
    done ;;
esac
exit 0
"""


FAKE_DPKG = r"""#!/usr/bin/env bash
echo "dpkg $*" >>"$CALLS"
if [ "$1" = -i ]; then exit "${CACHED_EXIT:-0}"; fi
"""


def test_the_android_repro_compare_installs_diffoscope_through_it():
    ci = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    job = ci.split("\n  android-repro-compare:\n", 1)[1].split("\n  android-release-rehearsal", 1)[0]
    assert 'scripts/dev/ci_apt.sh" "$RUNNER_TEMP/apt-debs" diffoscope-minimal' in job
    assert "apt-get" not in job
    assert "sparse-checkout: scripts/dev" in job


def _run(tmp_path: Path, *, debs: bool = False, **env: str) -> tuple[subprocess.CompletedProcess, list[str]]:
    fake, root, cache = tmp_path / "bin", tmp_path / "root", tmp_path / "debs"
    fake.mkdir()
    for name, body in (("apt-get", FAKE_APT), ("dpkg", FAKE_DPKG)):
        (fake / name).write_bytes(body.encode("utf-8"))
        (fake / name).chmod(0o755)
    (root / "etc" / "apt").mkdir(parents=True)
    (root / "etc" / "apt" / "apt-mirrors.txt").write_bytes(b"http://azure.archive.ubuntu.com/ubuntu/\tpriority:1\n")
    if debs:
        cache.mkdir()
        (cache / "kept_1.0_amd64.deb").write_bytes(b"x")
    calls = tmp_path / "calls"
    calls.write_bytes(b"")
    proc = subprocess.run(
        # PATH set inside bash: on Windows, System32 has another `timeout`.
        [BASH, "-c", 'PATH="$(cd "$1" && pwd):/usr/bin:/bin:$PATH" exec bash "$2" "$3" ffmpeg tesseract-ocr',
         "_", fake.as_posix(), SCRIPT.as_posix(), cache.as_posix()],
        env={**os.environ, "CI_APT_SUDO": "", "CI_APT_ROOT": root.as_posix(), "CALLS": calls.as_posix(),
             "COUNT": (tmp_path / "count").as_posix(), **env},
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return proc, calls.read_text(encoding="utf-8").splitlines()


def _mirrors(tmp_path: Path) -> str:
    return (tmp_path / "root" / "etc" / "apt" / "apt-mirrors.txt").read_text(encoding="utf-8")


def test_the_script_is_lf_only() -> None:
    assert b"\r\n" not in SCRIPT.read_bytes()


@requires_bash
def test_cached_debs_install_with_no_update(tmp_path: Path) -> None:
    proc, calls = _run(tmp_path, debs=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert len(calls) == 1 and calls[0].startswith("dpkg -i ") and calls[0].endswith("kept_1.0_amd64.deb"), calls


@requires_bash
def test_without_debs_it_downloads_into_the_cache_folder(tmp_path: Path) -> None:
    proc, calls = _run(tmp_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert [" update" in c for c in calls] == [True, False], calls
    assert calls[1].endswith("install -y --fix-broken --no-install-recommends ffmpeg tesseract-ocr")
    assert (tmp_path / "debs" / "fake_1.0_amd64.deb").is_file()
    assert not (tmp_path / "debs" / "partial").exists(), "apt's own folder can't be cached"
    assert "azure.archive.ubuntu.com" in _mirrors(tmp_path), "the mirror stays when the first try works"


@requires_bash
def test_cached_debs_that_fail_are_dropped_and_downloaded_again(tmp_path: Path) -> None:
    proc, calls = _run(tmp_path, debs=True, CACHED_EXIT="100")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not (tmp_path / "debs" / "kept_1.0_amd64.deb").exists()
    assert any(c.startswith("dpkg --configure -a") for c in calls), calls
    assert calls[-1].endswith("ffmpeg tesseract-ocr")


@requires_bash
def test_a_hung_mirror_is_cut_off_and_tried_again_on_another(tmp_path: Path) -> None:
    proc, calls = _run(tmp_path, HANG_UPDATES="1", CI_APT_UPDATE_LIMIT="3")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert sum(" update" in c for c in calls) == 2, calls
    assert "azure" not in _mirrors(tmp_path) and "archive.ubuntu.com" in _mirrors(tmp_path)


@requires_bash
def test_it_gives_up_after_three_tries(tmp_path: Path) -> None:
    proc, calls = _run(tmp_path, HANG_UPDATES="9", CI_APT_UPDATE_LIMIT="3")
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert sum(" update" in c for c in calls) == 3, calls
    assert not any(" install " in c for c in calls), calls
