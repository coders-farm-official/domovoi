"""scripts/release/check_tor_pin.py: both apps ship the Tor library of the
tree's own sources (native/canonical/README.md; Security's 1.6.1 condition 5)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("check_tor_pin", REPO / "scripts/release/check_tor_pin.py")
chk = importlib.util.module_from_spec(_spec)  # type: ignore[arg-type]
_spec.loader.exec_module(chk)  # type: ignore[union-attr]

URL = "https://github.com/coders-farm-official/domovoi-models/releases/download"


def _tree(tmp: Path, arti: str, android: str | None, iphone: str | None) -> Path:
    (tmp / "native/domovoi-tor").mkdir(parents=True)
    (tmp / chk.LOCK).write_text(
        f'[[package]]\nname = "arti-client"\nversion = "{arti}"\nsource = "registry+x"\n', encoding="utf-8")
    (tmp / "android/app").mkdir(parents=True)
    (tmp / "android/app/build.gradle.kts").write_text(
        (f'val domovoiTorRelease = "domovoi-tor-arti-{android}"\n' if android else "\n"), encoding="utf-8")
    (tmp / "ios/Vendor/domovoi-tor").mkdir(parents=True)
    (tmp / "ios/Vendor/domovoi-tor/Package.swift").write_text(
        (f'let release = "{URL}/domovoi-tor-arti-{iphone}"\n' if iphone else "\n"), encoding="utf-8")
    return tmp


def test_both_apps_on_the_same_release_pass(tmp_path) -> None:
    assert chk.problems(_tree(tmp_path, "0.49.0", "0.49.0-pq1", "0.49.0-pq1")) == []


def test_android_may_pin_the_canonical_linux_build(tmp_path) -> None:
    assert chk.problems(_tree(tmp_path, "0.49.0", "0.49.0-pq1-linux1", "0.49.0-pq1")) == []


def test_apps_on_different_releases_are_refused(tmp_path) -> None:
    bad = chk.problems(_tree(tmp_path, "0.49.0", "0.49.0-pq2-linux1", "0.49.0-pq1"))
    assert len(bad) == 1 and "one source" in bad[0]


def test_a_release_of_other_sources_is_refused(tmp_path) -> None:
    bad = chk.problems(_tree(tmp_path, "0.50.0", "0.49.0-pq1", "0.49.0-pq1"))
    assert len(bad) == 2 and all("0.50.0" in b for b in bad)


def test_a_missing_pin_is_refused(tmp_path) -> None:
    bad = chk.problems(_tree(tmp_path, "0.49.0", None, "0.49.0-pq1"))
    assert any("pins no published" in b for b in bad)


def test_the_patterns_read_this_repository() -> None:
    for rel, rx in chk.PINS.values():
        assert rx.search((REPO / rel).read_text(encoding="utf-8")), rel
    assert chk.problems() == []


def test_every_release_path_runs_it() -> None:
    for script in ("android/scripts/release.sh", "android/scripts/release.ps1",
                   "android/scripts/play-bundle.sh", "android/scripts/play-bundle.ps1"):
        assert "check_tor_pin.py" in (REPO / script).read_text(encoding="utf-8"), script
    fin = (REPO / "scripts/release/finish_release.py").read_text(encoding="utf-8")
    assert fin.count("_tor_pin_check(t, ") == fin.count("_calls_pin_check(t, ") >= 4
