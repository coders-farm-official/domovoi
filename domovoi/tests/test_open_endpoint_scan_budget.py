"""The open-endpoint scan on a busy house (2026-12-04, Testing's plugin board).

An install runs a scan of the plugin's own .py files in a subprocess (the
trust screen's list of routes that need no sign-in). It used a fixed 60 s
and refused the install with a bare ``open_endpoint_scan_failed`` when it
ran out: kiwix twice while a second core booted, a crash-test plugin once.
The files take a fraction of a second on an idle house, so running out
means the house was starved, not the plugin wrong.

Now: the budget grows with the code to read (60 s plus 30 s a megabyte,
at most 300 s); a scan that runs out is tried once more with twice the
time; and two in a row refuse with ``open_endpoint_scan_busy``, whose
help text says the house was busy and to try again in a minute. A package
the parser can't read is still ``open_endpoint_scan_failed``.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from domovoi.help_desk import error_codes
from domovoi.plugins_runtime import installer
from domovoi.plugins_runtime import open_endpoints as oe


def _pkg(tmp_path: Path, py_bytes: int = 100) -> Path:
    pkg = tmp_path / "domovoi_plugin_demo"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("x = 1\n" + "#" * max(0, py_bytes - 6), encoding="utf-8")
    return pkg


def test_the_budget_grows_with_the_code_and_is_capped(tmp_path) -> None:
    small = _pkg(tmp_path / "a")
    assert oe.scan_budget(small) == pytest.approx(oe.SCAN_TIMEOUT_SEC, abs=0.1)
    two_mb = _pkg(tmp_path / "b", 2_000_000)
    assert oe.scan_budget(two_mb) == pytest.approx(oe.SCAN_TIMEOUT_SEC + 2 * oe.SCAN_SEC_PER_MB, abs=0.5)
    huge = _pkg(tmp_path / "c", 40_000_000)
    assert oe.scan_budget(huge) == oe.SCAN_TIMEOUT_MAX_SEC


class _Runs:
    """subprocess.run that runs out of time ``timeouts`` times, then answers."""

    def __init__(self, timeouts: int) -> None:
        self.timeouts = timeouts
        self.budgets: list[float] = []

    def __call__(self, args, **kw):
        self.budgets.append(kw["timeout"])
        if len(self.budgets) <= self.timeouts:
            raise subprocess.TimeoutExpired(args, kw["timeout"])
        return subprocess.CompletedProcess(args, 0, stdout='{"endpoints": [], "device_endpoints": [], '
                                                          '"conflicts": []}', stderr="")


def test_one_time_out_is_tried_again_with_twice_the_time(tmp_path, monkeypatch) -> None:
    runs = _Runs(timeouts=1)
    monkeypatch.setattr(oe.subprocess, "run", runs)
    assert oe.collect_marked_endpoints(_pkg(tmp_path)) == {"open": [], "device": [], "conflicts": []}
    assert runs.budgets == [pytest.approx(60, abs=0.1), pytest.approx(120, abs=0.2)]


def test_two_time_outs_say_the_house_was_busy(tmp_path, monkeypatch) -> None:
    runs = _Runs(timeouts=2)
    monkeypatch.setattr(oe.subprocess, "run", runs)
    with pytest.raises(oe.OpenEndpointScanError) as e:
        oe.collect_marked_endpoints(_pkg(tmp_path), timeout=5)
    assert e.value.timed_out is True
    assert "too busy" in str(e.value)
    assert runs.budgets == [5, 10]


def test_the_installer_refuses_a_busy_scan_with_its_own_code(tmp_path, monkeypatch) -> None:
    def busy(_dir, **_kw):
        raise oe.OpenEndpointScanError("ran out of time twice: the house was too busy", timed_out=True)

    monkeypatch.setattr(installer, "collect_marked_endpoints", busy)
    manifest = type("M", (), {"package_name": "domovoi_plugin_demo"})()
    with pytest.raises(installer.InstallError) as e:
        installer._collect_marked_endpoints(tmp_path, manifest)
    assert e.value.code == "open_endpoint_scan_busy"
    entry = error_codes.lookup("open_endpoint_scan_busy")
    assert entry is not None and "try the install again" in str(entry).lower()


def test_an_unreadable_package_is_still_a_scan_failure(tmp_path, monkeypatch) -> None:
    def broken(_dir, **_kw):
        raise oe.OpenEndpointScanError("open-endpoint scan: helper.py: invalid syntax")

    monkeypatch.setattr(installer, "collect_marked_endpoints", broken)
    manifest = type("M", (), {"package_name": "domovoi_plugin_demo"})()
    with pytest.raises(installer.InstallError) as e:
        installer._collect_marked_endpoints(tmp_path, manifest)
    assert e.value.code == "open_endpoint_scan_failed"
