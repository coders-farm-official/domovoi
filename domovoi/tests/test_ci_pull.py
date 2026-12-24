"""scripts/dev/ci_pull.sh: CI's Docker Hub images, tried again and from a
mirror when the registry answers with an error.

``docker`` here is a stand-in on PATH that writes down how it was called;
nothing is pulled.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from domovoi.tests.test_apply_update_script import BASH, requires_bash

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "dev" / "ci_pull.sh"
IMAGE = "flyway/flyway:10.22.0@sha256:" + "a" * 64

FAKE_DOCKER = r"""#!/usr/bin/env bash
echo "$*" >>"$CALLS"
echo "a line of docker's own"
[ "$(wc -l <"$CALLS")" -gt "${FAIL_PULLS:-0}" ]
"""


def _run(tmp_path: Path, image: str = IMAGE, fail: int = 0) -> tuple[subprocess.CompletedProcess, list[str]]:
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "docker").write_bytes(FAKE_DOCKER.encode("utf-8"))
    (fake / "docker").chmod(0o755)
    calls = tmp_path / "calls"
    calls.write_bytes(b"")
    proc = subprocess.run(
        [BASH, "-c", 'PATH="$(cd "$1" && pwd):/usr/bin:/bin:$PATH" exec bash "$2" "$3"',
         "_", fake.as_posix(), SCRIPT.as_posix(), image],
        env={**os.environ, "CALLS": calls.as_posix(), "CI_PULL_PAUSE": "0", "FAIL_PULLS": str(fail)},
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return proc, calls.read_text(encoding="utf-8").splitlines()


@requires_bash
def test_a_first_try_that_works_is_all_there_is(tmp_path):
    proc, calls = _run(tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == IMAGE + "\n"                     # the name alone, for docker run
    assert calls == [f"pull --quiet {IMAGE}"]


@requires_bash
def test_a_registry_error_is_tried_again_from_the_mirror(tmp_path):
    proc, calls = _run(tmp_path, fail=1)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == f"mirror.gcr.io/{IMAGE}\n"
    assert calls == [f"pull --quiet {IMAGE}", f"pull --quiet mirror.gcr.io/{IMAGE}"]


@requires_bash
def test_it_gives_up_after_five_tries(tmp_path):
    proc, calls = _run(tmp_path, fail=99)
    assert proc.returncode == 1 and proc.stdout == "" and len(calls) == 5
    assert "could not pull" in proc.stderr


@requires_bash
def test_an_image_without_a_digest_is_refused(tmp_path):
    proc, calls = _run(tmp_path, image="flyway/flyway:10.22.0")
    assert proc.returncode == 2 and calls == []


def test_the_shards_pull_flyway_through_it():
    ci = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    step = ci.split("- name: Migrate the test database", 1)[1].split("- name:", 1)[0]
    assert "scripts/dev/ci_pull.sh flyway/flyway:10.22.0@sha256:" in step
    assert '"$image"' in step
