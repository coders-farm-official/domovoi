"""Which radio settings answer ``restart_required`` on a save.

The worker on/off switches (sampler, ICY poller, fingerprinter) take
effect live: the worker runtime reads a worker's ``enabled_setting`` every
pass. Testing's plugin board (2026-12-05) measured the workers stop within
7-16 s and start again when switched on, while the save answered
"restart required". They are hot now; the SDR fields, which ``core.py``
reads once at load, still say restart."""

from __future__ import annotations

from domovoi.plugins_runtime.config_bridge import PluginConfigRegistry
from domovoi_plugin_radio import settings as settings_mod
from domovoi_plugin_radio.workers.icy_poller import RadioIcyPoller
from domovoi_plugin_radio.workers.sampler import RadioSampler
from domovoi_plugin_radio.workers.track_fingerprinter import TrackFingerprinter

WORKER_SWITCHES = ("sampler_enabled", "icy_poller_enabled", "fingerprinter_enabled")


def test_the_worker_switches_are_the_workers_own() -> None:
    assert {RadioSampler.enabled_setting, RadioIcyPoller.enabled_setting,
            TrackFingerprinter.enabled_setting} == set(WORKER_SWITCHES)


def test_a_worker_switch_applies_live_and_sdr_still_restarts(tmp_path) -> None:
    reg = PluginConfigRegistry()
    live = reg.register("radio", settings_mod.RadioSettings, settings_mod.RADIO_FIELDSPECS,
                        env_file=tmp_path / "radio.env")
    for name in WORKER_SWITCHES:
        assert reg.write_values("radio", {name: False}) == [], name
        assert getattr(live, name) is False, name
    assert reg.write_values("radio", {"sdr_enabled": True}) == ["sdr_enabled"]
