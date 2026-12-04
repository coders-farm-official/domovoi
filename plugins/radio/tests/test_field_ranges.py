"""The radio's number settings declare their range (SDK 1.24: the core
refuses a save outside it; plugin board 2026-12-04: dedup_window_sec -5
was applied), passed only to a core whose FieldSpec takes min/max."""

from __future__ import annotations

import dataclasses

import pytest

from domovoi_plugin_radio import settings as settings_mod


@dataclasses.dataclass
class _OldFieldSpec:
    name: str


def test_an_older_core_gets_no_range(monkeypatch) -> None:
    monkeypatch.setattr(settings_mod, "FieldSpec", _OldFieldSpec)
    assert settings_mod._range(0, 86400) == {}


def test_the_declared_ranges() -> None:
    specs = {s.name: s for s in settings_mod.RADIO_FIELDSPECS}
    if "min" not in {f.name for f in dataclasses.fields(type(specs["dedup_window_sec"]))}:
        pytest.skip("this core's FieldSpec has no ranges (SDK < 1.24)")
    assert (specs["dedup_window_sec"].min, specs["dedup_window_sec"].max) == (0, 86400)
    # The same 30 s floor and one-day ceiling as a station's own interval.
    assert (specs["default_sample_interval_sec"].min,
            specs["default_sample_interval_sec"].max) == (30, 86400)
