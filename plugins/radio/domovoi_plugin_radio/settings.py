"""Radio plugin settings — env prefix ``RADIO_`` (design §4.6, §9.1).

Every radio knob lives in the plugin namespace, including the
fingerprinter's (``RADIO_FINGERPRINTER_*`` — no exceptions, design
review #4). Values persist to
``~/.domovoi/plugins/radio.env`` via the core config bridge; OS env vars
shadow the file (documented core-wide caveat).
"""

from __future__ import annotations

import dataclasses

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from domovoi.sdk import FieldSpec

from domovoi_plugin_radio.clients.rtl_sdr import is_wildcard_host


def _range(lo: float | None = None, hi: float | None = None) -> dict:
    """``min=`` / ``max=`` for a number setting, on a core whose FieldSpec
    takes them (SDK 1.24: the core refuses a save outside the range). An
    older core's FieldSpec has neither, and gets nothing."""
    names = {f.name for f in dataclasses.fields(FieldSpec)}
    return {k: v for k, v in (("min", lo), ("max", hi)) if v is not None and k in names}


def _without_wildcard_bind(source):
    """A stored or environment ``sdr_bind_host`` that means every interface
    is read as unset (what the tuner does with it), so an old line can't
    stop the plugin loading. A value being SAVED is refused instead."""
    def read():
        values = source()
        if is_wildcard_host(str(values.get("sdr_bind_host") or "")):
            values = {k: v for k, v in values.items() if k != "sdr_bind_host"}
        return values

    return read


class RadioSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="RADIO_", env_file_encoding="utf-8", extra="ignore"
    )

    @classmethod
    def settings_customise_sources(
        cls, settings_cls, init_settings, env_settings, dotenv_settings, file_secret_settings,
    ):
        return (init_settings, _without_wildcard_bind(env_settings),
                _without_wildcard_bind(dotenv_settings), file_secret_settings)

    @field_validator("sdr_bind_host")
    @classmethod
    def _one_interface(cls, value: str) -> str:
        if is_wildcard_host(value):
            raise ValueError(
                "use one address of this computer, not every interface; or leave it empty")
        return value

    # ── Passive detection: audio sampler ───────────────────────────────
    sampler_enabled: bool = True
    # Per-station default sampling cadence; voice/web override per row.
    default_sample_interval_sec: int = 180
    # Outer-loop "any stations due?" cadence.
    sampler_inner_loop_sec: float = 30.0
    # Drop a detection when the same (station, artist, title) landed
    # within this window.
    dedup_window_sec: int = 1800
    # ffmpeg wall-clock limit per sample grab.
    ffmpeg_timeout_sec: float = 20.0
    # Concurrent ffmpeg grabs (Semaphore size).
    sample_concurrency: int = 5
    # ── Passive detection: ICY metadata poller ─────────────────────────
    icy_poller_enabled: bool = True
    icy_poll_interval_sec: float = 30.0
    icy_concurrency: int = 10
    icy_request_timeout_sec: float = 6.0

    # ── Detections retention (locked 19 — the unbounded-table fix) ─────
    # Days of radio_detections history to keep. 0 = keep forever.
    detections_retention_days: int = 90
    # Reaper tick cadence. The tick doubles as the soft-ref
    # reconciliation sweep (design §4.9/§6.1), so don't set it too slow:
    # bounded staleness of missed bus events = one interval.
    detections_reaper_interval_sec: float = 3600.0

    # ── FM market (FCC import + bare-frequency voice commands) ─────────
    market_city: str = ""
    market_state: str = ""          # 2-letter ('CO', 'WA', ...)
    # Run the FCC FM import once at startup (as a connectivity-gated
    # startup hook — never a blocking request).
    fcc_import_on_boot: bool = False

    # ── FM via RTL-SDR (optional hardware) ──────────────────────────────
    sdr_enabled: bool = False
    sdr_device_index: int = 0
    # Port ffmpeg's single-connection HTTP listener binds for the demodulated
    # FM stream. Default deliberately avoids commonly-used local ports.
    sdr_http_port: int = 6391
    # Scheme+host the room's MPD dials to reach that listener. MPD runs in
    # a container: ITS localhost is not the Domovoi server's localhost —
    # set this to a LAN hostname/IP that resolves from inside the MPD
    # container. The listener binds that same host (never every
    # interface); sdr_bind_host overrides the bind alone.
    sdr_stream_base: str = "http://127.0.0.1"
    # The address ffmpeg's single-connection listener binds. Empty = the
    # host of sdr_stream_base, resolved once. A name that does not resolve
    # binds loopback; 0.0.0.0 is never used.
    sdr_bind_host: str = ""

    # ── Local library fingerprinting (locked 8 — wholly in-plugin) ─────
    fingerprinter_enabled: bool = True
    fingerprinter_interval_sec: float = 60.0
    # Minimum aligned-hash count for a local fingerprint match.
    fingerprinter_match_threshold: int = 10
    # Wall-clock limit for decoding and hashing one library track. The
    # work runs in a child process (clients/fingerprint.py); past this it
    # is killed, and the track is marked so it is not tried again.
    fingerprinter_timeout_sec: float = 300.0


# The states the FCC lists FM stations for (the Stations page's picker has
# the same codes, with their names). "" is "not set".
US_STATE_CODES = tuple(
    "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO "
    "MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY "
    "AS GU MP PR VI".split()
)


# The three worker switches (sampler, ICY poller, fingerprinter) are hot:
# the worker runtime reads a worker's enabled_setting every pass, so a save
# stops or starts it within a tick (Testing's plugin board, 2026-12-05: they
# answered restart_required although the workers stopped in 7-16 s). The
# SDR fields stay restart: core.py reads them once, at load.
RADIO_FIELDSPECS: list[FieldSpec] = [
    FieldSpec(
        name="sampler_enabled", label="Audio sampler worker",
        help="Sample favorited stations with ffmpeg and identify songs.",
        group="Detection", kind="bool",
    ),
    FieldSpec(
        name="default_sample_interval_sec", **_range(30, 86400),
        label="Default sample interval",
        help="Seconds between samples for newly favorited stations.",
        group="Detection", kind="int",
    ),
    FieldSpec(
        name="dedup_window_sec", **_range(0, 86400),
        label="Re-detection cooldown",
        help="Ignore a repeat of the same song on the same station within this many seconds.",
        group="Detection", kind="int",
    ),
    FieldSpec(
        name="icy_poller_enabled", label="ICY metadata poller",
        help="Read now-playing titles from stations' stream metadata (cheap; preferred over sampling).",
        group="Detection", kind="bool",
    ),
    FieldSpec(
        name="detections_retention_days", label="Detections retention (days)",
        help="Delete detection rows older than this. 0 keeps them forever.",
        group="Detection", kind="int",
    ),
    FieldSpec(
        name="market_city", label="Market city",
        help="Preferred city for bare-frequency voice commands ('play 97.5 fm').",
        group="FM market", kind="text",
    ),
    FieldSpec(
        name="market_state", label="Your state",
        help="For FM radio in the US: the stations Import FCC FM loads, and which one "
             "'play 97.5 FM' means.",
        group="FM market", kind="select", choices=("", *US_STATE_CODES),
    ),
    FieldSpec(
        name="fcc_import_on_boot", label="FCC import on boot",
        help="Refresh the FCC FM catalog once at startup (when online).",
        group="FM market", kind="bool",
    ),
    FieldSpec(
        name="sdr_enabled", label="RTL-SDR FM tuner",
        help="Enable FM tuning through an RTL-SDR dongle (optional hardware; needs rtl_fm on PATH).",
        group="FM / SDR", kind="bool", tier="restart",
    ),
    FieldSpec(
        name="sdr_stream_base", label="SDR stream base URL",
        help="Host the room's MPD dials for FM audio — MPD runs in a container, so its "
             "localhost is NOT this machine's localhost; use a LAN hostname/IP.",
        group="FM / SDR", kind="text",
    ),
    FieldSpec(
        name="sdr_http_port", label="SDR stream port",
        help="Port ffmpeg serves the demodulated FM stream on.",
        group="FM / SDR", kind="int", tier="restart",
    ),
    FieldSpec(
        name="sdr_bind_host", label="SDR listener address",
        help="Address the FM stream listener binds. Leave empty to use the stream base "
             "URL's host (never every interface: the listener serves one client).",
        group="FM / SDR", kind="text", tier="restart",
    ),
    FieldSpec(
        name="fingerprinter_enabled", label="Library fingerprinter",
        help="Fingerprint library tracks so radio samples match songs you already own without an online lookup.",
        group="Fingerprinting", kind="bool",
    ),
    FieldSpec(
        name="fingerprinter_match_threshold", label="Match threshold",
        help="Minimum aligned-hash score for a local fingerprint match.",
        group="Fingerprinting", kind="int",
    ),
]
