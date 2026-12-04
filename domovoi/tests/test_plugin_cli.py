"""``domovoi plugin`` CLI — pack staging hygiene.

Focus: ``domovoi plugin pack`` must not stage dev/build detritus (a
virtualenv, build/dist trees, node_modules) into the installable zip.
On Windows an in-tree ``.venv`` is thousands of deep-path entries that
both bloat the package and trip MAX_PATH (WinError 206) during staging.
"""

from __future__ import annotations

import argparse
import os
import zipfile
from pathlib import Path

import pytest

from domovoi.plugins_runtime.cli import _cmd_new, _cmd_pack


def _scaffold(tmp_path: Path, slug: str = "packdemo") -> Path:
    rc = _cmd_new(argparse.Namespace(slug=slug, dir=str(tmp_path)))
    assert rc == 0
    return tmp_path / slug


def test_pack_excludes_venv_and_build_dirs(tmp_path: Path) -> None:
    root = _scaffold(tmp_path)

    # An in-tree virtualenv (deep nested files) + other build detritus.
    venv_deep = root / ".venv" / "Lib" / "site-packages" / "somedep"
    venv_deep.mkdir(parents=True)
    (venv_deep / "__init__.py").write_text("x = 1", encoding="utf-8")
    (root / ".venv" / "pyvenv.cfg").write_text("home = /python", encoding="utf-8")
    for junk in ("venv", "env", ".tox", "dist", "build", "node_modules"):
        d = root / junk
        d.mkdir()
        (d / "junk.txt").write_text("junk", encoding="utf-8")

    out = tmp_path / "packdemo.zip"
    rc = _cmd_pack(argparse.Namespace(path=str(root), output=str(out)))
    assert rc == 0
    assert out.is_file()

    with zipfile.ZipFile(out) as zf:
        names = zf.namelist()

    # None of the excluded dirs contributed any entry.
    for junk in (".venv", "venv", "env", ".tox", "dist", "build", "node_modules"):
        assert not any(
            n == junk or n.startswith(f"{junk}/") for n in names
        ), f"{junk}/ leaked into the pack: {[n for n in names if junk in n]}"

    # The real plugin payload IS packed.
    assert "domovoi-plugin.toml" in names
    assert "domovoi_plugin_packdemo/core.py" in names


# ─── where -o puts the zip ────────────────────────────────────────────────

ZIP = "packdemo-0.1.0.zip"


def _pack(tmp_path: Path, root: Path, output: str | None, monkeypatch) -> int:
    monkeypatch.chdir(tmp_path)
    return _cmd_pack(argparse.Namespace(path=str(root), output=output))


@pytest.mark.parametrize("output", ["dist/", "dist" + "\\", "out/dist/", "out" + "\\" + "dist" + "\\"])
def test_an_output_ending_in_a_separator_is_a_folder_made_for_the_zip(tmp_path, monkeypatch, output) -> None:
    if "\\" in output.rstrip("\\") and os.sep != "\\":
        pytest.skip("a backslash inside a path is a separator on Windows only")
    root = _scaffold(tmp_path)
    assert _pack(tmp_path, root, output, monkeypatch) == 0
    folder = tmp_path / Path(output.replace("\\", "/").rstrip("/"))
    assert folder.is_dir() and (folder / ZIP).is_file()       # never a FILE named "dist"


def test_an_existing_folder_gets_the_zip_inside(tmp_path, monkeypatch) -> None:
    root = _scaffold(tmp_path)
    (tmp_path / "dist").mkdir()
    assert _pack(tmp_path, root, "dist", monkeypatch) == 0
    assert (tmp_path / "dist" / ZIP).is_file()


def test_a_file_path_is_still_the_zip(tmp_path, monkeypatch) -> None:
    root = _scaffold(tmp_path)
    assert _pack(tmp_path, root, "my.zip", monkeypatch) == 0
    assert zipfile.is_zipfile(tmp_path / "my.zip")
    assert _pack(tmp_path, root, None, monkeypatch) == 0
    assert (tmp_path / ZIP).is_file()


def test_a_file_path_in_a_missing_folder_says_so(tmp_path, monkeypatch, capsys) -> None:
    root = _scaffold(tmp_path)
    assert _pack(tmp_path, root, str(Path("nope") / "my.zip"), monkeypatch) == 1
    err = capsys.readouterr().err
    assert "doesn't exist" in err and "nope" in err
    assert not (tmp_path / "nope").exists()


def test_a_separator_on_an_existing_file_is_refused(tmp_path, monkeypatch, capsys) -> None:
    root = _scaffold(tmp_path)
    (tmp_path / "dist").write_text("x", encoding="utf-8")
    assert _pack(tmp_path, root, "dist/", monkeypatch) == 1
    assert "is a file" in capsys.readouterr().err


def test_a_zip_written_inside_the_plugin_doesnt_pack_itself(tmp_path, monkeypatch) -> None:
    root = _scaffold(tmp_path)
    assert _pack(tmp_path, root, str(root / "self.zip"), monkeypatch) == 0
    with zipfile.ZipFile(root / "self.zip") as zf:
        assert "self.zip" not in zf.namelist()
