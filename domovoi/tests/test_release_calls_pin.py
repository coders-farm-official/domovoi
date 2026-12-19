"""scripts/release/check_calls_pin.py: never a release with a calls library
STAGED (Security round 8f, R8M-CALLSNATIVE-1 release-head condition)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("check_calls_pin", REPO / "scripts/release/check_calls_pin.py")
chk = importlib.util.module_from_spec(_spec)  # type: ignore[arg-type]
_spec.loader.exec_module(chk)  # type: ignore[union-attr]


def _tree(tmp: Path, sources: str, android: str | None, iphone: str | None, published: bool = True) -> Path:
    (tmp / "native/domovoi-calls").mkdir(parents=True)
    (tmp / chk.SOURCES).write_text(f"#!/bin/bash\n\nDC_VERSION={sources}\n", encoding="utf-8")
    (tmp / "android/app").mkdir(parents=True)
    pin = f'"domovoi-calls-{android}"' if android else "null"
    (tmp / "android/app/build.gradle.kts").write_text(
        f"val domovoiCallsRelease: String? = {pin}\n", encoding="utf-8")
    (tmp / "ios/Vendor/domovoi-calls").mkdir(parents=True)
    url = "https://github.com/coders-farm-official/domovoi-models/releases/download"
    (tmp / "ios/Vendor/domovoi-calls/Package.swift").write_text(
        f"let published = {'true' if published else 'false'}\n"
        + (f'let release = "{url}/domovoi-calls-{iphone}"\n' if iphone else "let release = nil\n"),
        encoding="utf-8")
    return tmp


def test_both_apps_on_the_sources_version_passes(tmp_path) -> None:
    assert chk.problems(_tree(tmp_path, "1.0.2", "1.0.2", "1.0.2")) == []


def test_a_staged_version_is_refused_for_each_app(tmp_path) -> None:
    bad = chk.problems(_tree(tmp_path, "1.0.2", "1.0.1", "1.0.1"))
    assert len(bad) == 2 and all("1.0.1" in b and "1.0.2" in b for b in bad)


def test_one_app_left_behind_is_refused(tmp_path) -> None:
    bad = chk.problems(_tree(tmp_path, "1.0.2", "1.0.2", "1.0.1"))
    assert len(bad) == 1 and bad[0].startswith("iphone")


def test_an_app_with_no_published_pin_is_refused(tmp_path) -> None:
    bad = chk.problems(_tree(tmp_path, "1.0.2", None, "1.0.2"))
    assert len(bad) == 1 and "pins no published" in bad[0]


def test_an_iphone_package_left_unpublished_is_refused(tmp_path) -> None:
    """Security round 8f note: ``published = false`` builds the app with the
    empty stand-in, though the release name matches."""
    bad = chk.problems(_tree(tmp_path, "1.0.2", "1.0.2", "1.0.2", published=False))
    assert len(bad) == 1 and "published" in bad[0]


def test_the_patterns_read_this_repository() -> None:
    """The real files still match (a reworded pin must not pass by matching nothing)."""
    for rel, rx in chk.PINS.values():
        assert rx.search((REPO / rel).read_text(encoding="utf-8")), rel
    assert chk.PUBLISHED.search((REPO / chk.PINS["iphone"][0]).read_text(encoding="utf-8"))


def test_every_release_path_runs_it() -> None:
    wf = (REPO / ".github/workflows/release.yml").read_text(encoding="utf-8")
    assert "python3 scripts/release/check_calls_pin.py" in wf
    for script in ("android/scripts/release.sh", "android/scripts/release.ps1",
                   "android/scripts/play-bundle.sh", "android/scripts/play-bundle.ps1"):
        assert "check_calls_pin.py" in (REPO / script).read_text(encoding="utf-8"), script
    fin = (REPO / "scripts/release/finish_release.py").read_text(encoding="utf-8")
    assert fin.count("_calls_pin_check(t, ") == fin.count("_dac2_floor_check(t, ") >= 4


def test_android_may_pin_the_canonical_linux_build(tmp_path) -> None:
    """native/canonical/README.md: the Linux files of the same sources are
    published as domovoi-calls-<version>-linux<N>."""
    assert chk.problems(_tree(tmp_path, "1.0.2", "1.0.2-linux1", "1.0.2")) == []


def test_a_linux_suffix_does_not_hide_a_staged_version(tmp_path) -> None:
    bad = chk.problems(_tree(tmp_path, "1.0.3", "1.0.2-linux1", "1.0.3"))
    assert len(bad) == 1 and bad[0].startswith("android")
