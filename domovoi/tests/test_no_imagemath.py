"""No Python here uses Pillow's ImageMath.

osv-scanner.toml accepts GHSA-rr9w-vmjp-9cg9 (integer divide or modulo by -1
in ImageMath crashes the process) because Domovoi never calls it. This keeps
that reason true. Pure file checks: git's file list, no network, no DB.
"""

from __future__ import annotations

import subprocess
from pathlib import Path, PurePosixPath

REPO = Path(__file__).resolve().parents[2]
NAME = "Image" "Math"


def _is_test(rel: str) -> bool:
    path = PurePosixPath(rel)
    return ("tests" in path.parts[:-1] or path.name.startswith("test_")
            or path.name == "conftest.py")


def _users(root: Path, files: list[str]) -> list[str]:
    return [rel for rel in files
            if not _is_test(rel) and (root / rel).is_file()
            and NAME.encode() in (root / rel).read_bytes()]


def _python_files() -> list[str]:
    """Tracked files, and new ones git doesn't ignore."""
    out = subprocess.run(
        ["git", "-C", str(REPO), "ls-files", "-z", "--cached", "--others",
         "--exclude-standard", "--", "*.py", "*.pyw"],
        capture_output=True, check=True, timeout=60,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ).stdout
    return [f for f in out.decode("utf-8").split("\0") if f]


def test_no_python_outside_tests_references_it():
    files = _python_files()
    assert "domovoi/image_safety.py" in files, "the file list is incomplete"
    assert _users(REPO, files) == [], (
        f"{NAME} is in use: remove GHSA-rr9w-vmjp-9cg9 from the osv-scanner.toml "
        "files (bump Pillow) or don't use it")


def test_the_check_sees_a_use(tmp_path):
    (tmp_path / "tests").mkdir()
    for rel in ("app.py", "tests/helper.py", "test_app.py"):
        (tmp_path / rel).write_text(f"from PIL import {NAME}\n", "utf-8")
    (tmp_path / "clean.py").write_text("from PIL import Image\n", "utf-8")
    assert _users(tmp_path, ["app.py", "tests/helper.py", "test_app.py", "clean.py"]) == ["app.py"]
