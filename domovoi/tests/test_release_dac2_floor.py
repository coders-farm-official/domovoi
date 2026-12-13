"""R8-DAC2-2: a release fails when an app carrying the DAC2 handshake is
below its first DAC2 version (scripts/release/check_dac2_floor.py, run by
release.yml's plan job before anything is built)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("check_dac2_floor", REPO / "scripts/release/check_dac2_floor.py")
chk = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(chk)  # type: ignore[union-attr]


def _repo(tmp_path: Path, *, android="1.6.0", iphone="1.0.0", floors='{"android": "1.6.0", "iphone": "1.0.0"}',
          android_pq=True, iphone_pq=True) -> Path:
    (tmp_path / "domovoi/away").mkdir(parents=True)
    (tmp_path / "domovoi/away/wire.py").write_text(
        f"DAC2_FIRST_VERSION: dict[str, str | None] = {floors}\n", encoding="utf-8")
    (tmp_path / "android/app").mkdir(parents=True)
    (tmp_path / "android/app/build.gradle.kts").write_text(
        f'android {{\n    defaultConfig {{\n        versionName = "{android}"\n    }}\n}}\n', encoding="utf-8")
    (tmp_path / "ios").mkdir()
    (tmp_path / "ios/project.yml").write_text(f'settings:\n  MARKETING_VERSION: "{iphone}"\n', encoding="utf-8")
    for on, marker in ((android_pq, chk.APPS["android"][2]), (iphone_pq, chk.APPS["iphone"][2])):
        if on:
            (tmp_path / marker).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / marker).write_text("// DAC2\n", encoding="utf-8")
    return tmp_path


def test_apps_at_their_floors_pass(tmp_path) -> None:
    assert chk.problems(_repo(tmp_path)) == []
    assert chk.problems(_repo(tmp_path / "b", android="1.6.1", iphone="1.0.0-rc.1")) == []


def test_an_app_under_its_floor_fails_and_says_which(tmp_path) -> None:
    out = chk.problems(_repo(tmp_path, android="1.5.0"))
    assert len(out) == 1 and out[0].startswith("android is version 1.5.0")
    out = chk.problems(_repo(tmp_path / "b", iphone="0.9.9"))
    assert len(out) == 1 and out[0].startswith("iphone is version 0.9.9")


def test_an_app_without_the_handshake_is_not_held_to_a_floor(tmp_path) -> None:
    assert chk.problems(_repo(tmp_path, android="1.5.0", android_pq=False)) == []


def test_a_handshake_without_a_floor_fails(tmp_path) -> None:
    out = chk.problems(_repo(tmp_path, floors='{"android": "1.6.0", "iphone": None}'))
    assert len(out) == 1 and "has no floor" in out[0]


def test_versions_compare_as_numbers_not_text() -> None:
    assert chk.version_tuple("1.10.0") > chk.version_tuple("1.9.9")
    assert chk.version_tuple("1.6.0-beta.2") == (1, 6, 0)


def test_the_floors_are_read_from_the_real_wire_file() -> None:
    assert chk.floors() == {"android": "1.6.0", "iphone": "1.0.0"}


def test_release_runs_it_before_building() -> None:
    wf = (REPO / ".github/workflows/release.yml").read_text(encoding="utf-8")
    plan = wf[wf.index("\n  plan:"):wf.index("\n  build-app:")]
    assert "python3 scripts/release/check_dac2_floor.py" in plan


def test_the_marker_files_exist_in_the_real_tree() -> None:
    # The check holds an app to its floor only if its marker file exists:
    # renaming or moving one must fail here, not turn the check off.
    for app, (path, _pattern, marker) in chk.APPS.items():
        assert (REPO / marker).is_file(), f"{app}: {marker} is gone; point APPS at the file that carries DAC2"
        assert (REPO / path).is_file(), f"{app}: {path} is gone"


def test_the_real_tree_has_no_floor_problems_beyond_the_release_bump() -> None:
    """Security's ask (R8-DAC2-2), at every push. On the integration branch
    the server and the Android app keep the last release's versions; the
    release commit raises both together (docs/CONTRIBUTING.md "Releasing";
    finish_release.py refuses a release commit that doesn't raise
    pyproject). So the only problem allowed here is the Android app being
    below a floor that is exactly the NEXT minor release of the server: the
    release commit fixes it, and release.yml's plan job runs check_dac2_floor
    on that commit and stops the release otherwise. Anything else (the
    iPhone below its floor, a floor that isn't the next release, a missing
    marker or version) fails now."""
    import tomllib

    server = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    major, minor = chk.version_tuple(server)[:2]
    next_release = f"{major}.{minor + 1}.0"
    floors = chk.floors()
    allowed = []
    if chk.version_tuple(server) < chk.version_tuple(floors["android"]):
        assert floors["android"] == next_release, (
            f"the Android floor {floors['android']} isn't the next release ({next_release}) of the "
            f"server's {server}: the release commit wouldn't bring the app up to it")
        allowed = [p for p in chk.problems() if p.startswith("android is version ")]
    assert [p for p in chk.problems() if p not in allowed] == []

