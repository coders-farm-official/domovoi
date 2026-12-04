"""vt.py builds ft.py's audiobook fixtures into its run home.

Needs ffmpeg on PATH (skipped otherwise); writes only under a pytest tmp dir.
"""

from __future__ import annotations

import importlib.util
import shutil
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
def vt():
    return _load("vt_fixtures_probe", "vt.py")


def test_the_audiobooks_land_in_the_cores_audiobooks_dir(vt, tmp_path) -> None:
    if not shutil.which("ffmpeg"):
        pytest.skip("needs ffmpeg")
    home = tmp_path / "home"
    got = vt.build_audiobook_fixtures(home)
    root = home / ".domovoi" / "audiobooks"
    assert got["count"] == 2
    assert (root / "The Hearth Spirit.m4b").is_file()
    assert sorted(p.name for p in (root / "Cellar Tales").glob("*.mp3")) == [
        "01 - Intro.mp3", "02 - Middle.mp3", "03 - End.mp3"]
    # The core is told to index exactly that folder.
    src = (SUITE / "vt.py").read_text(encoding="utf-8")
    assert '"AUDIOBOOKS_DIR": str(dom / "audiobooks")' in src
