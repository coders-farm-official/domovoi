"""sources.sh's check of a submodule's local changes: deleted files the
compiler never reads are allowed (F-Droid's recipe removes some), anything
that could change what is built is refused."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SOURCES = Path(__file__).resolve().parents[2] / "native" / "domovoi-calls" / "sources.sh"

# On Windows a bare `bash` can be WSL's; CI's Linux jobs run this.
pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None, reason="needs bash")


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
         *args], check=True, capture_output=True, text=True).stdout.strip()


def _build_check(tmp_path: Path, change, name: str = "libsodium"):
    repo = tmp_path / "third_party" / name
    for rel in ("src/libsodium/a.c", "include/a.h", "celt.mk", "package.json",
                "docs/a diagram/Index.zip"):
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x\n")
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "pin")
    commit = _git(repo, "rev-parse", "HEAD")
    change(repo)
    script = (f'set -euo pipefail; source "{SOURCES}"; '
              f'DC_PINS=("{name}|unused|{commit}|test"); DC_NO_FETCH=1 dc_sources "{tmp_path}"')
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True)


def _rm(*rels):
    return lambda repo: [(repo / rel).unlink() for rel in rels]


@pytest.mark.parametrize("change", [
    lambda repo: None,
    _rm("package.json", "docs/a diagram/Index.zip"),
    lambda repo: _git(repo, "rm", "-q", "package.json"),
])
def test_unused_files_may_be_gone(tmp_path, change):
    result = _build_check(tmp_path, change)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("change", [
    _rm("src/libsodium/a.c"),
    _rm("include/a.h"),
    _rm("celt.mk"),
    lambda repo: (repo / "package.json").write_text("changed\n"),
    lambda repo: _git(repo, "mv", "package.json", "other.c"),
    lambda repo: (repo / "src/libsodium/added.c").write_text("int x;\n"),
])
def test_anything_that_could_change_the_build_is_refused(tmp_path, change):
    result = _build_check(tmp_path, change)
    assert result.returncode != 0
    assert "domovoi-calls: libsodium" in result.stderr
