"""Plugin config contribution (design §4.6): FieldSpec validation,
kind=secret masking, per-plugin .env persistence, and reapply hooks."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic_settings import BaseSettings, SettingsConfigDict

from domovoi.plugins_runtime.config_bridge import (
    FieldSpec,
    PluginConfigRegistry,
)

SLUG = "cfgtest"


class CfgTestSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CFGTEST_", extra="ignore")

    sample_interval_sec: float = 30.0
    station_limit: int = 5
    api_token: str = ""


SPECS = [
    FieldSpec(
        name="sample_interval_sec", label="Sample interval",
        help="Seconds between samples.", group="Sampling", tier="reapply",
        kind="float",
    ),
    FieldSpec(
        name="station_limit", label="Station limit",
        help="Max stations.", group="Sampling", tier="hot", kind="int",
    ),
    FieldSpec(
        name="api_token", label="API token",
        help="Long-lived upstream token.", group="Auth", kind="secret",
    ),
]


@pytest.fixture
def registry(tmp_path: Path) -> PluginConfigRegistry:
    r = PluginConfigRegistry()
    r.register(SLUG, CfgTestSettings, SPECS, env_file=tmp_path / f"{SLUG}.env")
    return r


def test_fieldspec_names_must_be_model_fields(tmp_path: Path) -> None:
    r = PluginConfigRegistry()
    bad = [FieldSpec(name="nope", label="x", help="x", group="x")]
    with pytest.raises(ValueError, match="nope"):
        r.register(SLUG, CfgTestSettings, bad, env_file=tmp_path / "x.env")


def test_fieldspec_cannot_target_satellite_config(tmp_path: Path) -> None:
    from domovoi.satellite_config_schema import EDITABLE_FIELDS

    sat_field = EDITABLE_FIELDS[0].name

    class Colliding(BaseSettings):
        model_config = SettingsConfigDict(env_prefix="CFGTEST_", extra="ignore")
        pass

    Colliding.model_fields[sat_field] = CfgTestSettings.model_fields[
        "station_limit"
    ]
    r = PluginConfigRegistry()
    spec = [FieldSpec(name=sat_field, label="x", help="x", group="x")]
    try:
        with pytest.raises(ValueError, match="satellite"):
            r.register(SLUG, Colliding, spec, env_file=tmp_path / "x.env")
    finally:
        Colliding.model_fields.pop(sat_field, None)


def test_select_kind_requires_choices(tmp_path: Path) -> None:
    r = PluginConfigRegistry()
    spec = [
        FieldSpec(name="station_limit", label="x", help="x", group="x",
                  kind="select")
    ]
    with pytest.raises(ValueError, match="choices"):
        r.register(SLUG, CfgTestSettings, spec, env_file=tmp_path / "x.env")


def test_secret_masked_in_dashboard_rows(registry: PluginConfigRegistry) -> None:
    rows = {row["name"]: row for row in registry.dashboard_group(SLUG)}
    assert rows["api_token"]["value"] == "not set"
    registry.write_values(SLUG, {"api_token": "super-secret-token"})
    rows = {row["name"]: row for row in registry.dashboard_group(SLUG)}
    assert rows["api_token"]["value"] == "•••• set"
    assert "super-secret-token" not in str(rows)
    # Non-secret values render plainly, tagged with the plugin slug.
    assert rows["station_limit"]["value"] == 5
    assert rows["station_limit"]["plugin"] == SLUG


def test_write_values_persists_and_reapplies(
    registry: PluginConfigRegistry, tmp_path: Path
) -> None:
    fired: list[str] = []
    registry.on_reapply(SLUG, "sample_interval_sec", lambda: fired.append("hook"))

    restart = registry.write_values(
        SLUG, {"sample_interval_sec": 12.5, "station_limit": 9}
    )
    assert restart == []                        # no restart-tier fields here
    assert fired == ["hook"]                    # reapply tier ran its hook
    inst = registry.get(SLUG)
    assert inst.sample_interval_sec == 12.5     # live apply
    assert inst.station_limit == 9

    env = (tmp_path / f"{SLUG}.env").read_text(encoding="utf-8")
    assert "CFGTEST_SAMPLE_INTERVAL_SEC=12.5" in env
    assert "CFGTEST_STATION_LIMIT=9" in env


def test_write_values_rejects_unknown_and_invalid(
    registry: PluginConfigRegistry,
) -> None:
    with pytest.raises(ValueError, match="unknown"):
        registry.write_values(SLUG, {"not_a_field": 1})
    with pytest.raises(ValueError):
        registry.write_values(SLUG, {"station_limit": "not-an-int"})


def test_secret_value_never_echoes_in_errors(
    registry: PluginConfigRegistry,
) -> None:
    # station_limit invalid AND a secret in the same write: the raised
    # message must not carry the secret text.
    with pytest.raises(ValueError) as exc:
        registry.write_values(
            SLUG, {"station_limit": "bogus", "api_token": "hunter2-secret"}
        )
    assert "hunter2-secret" not in str(exc.value)


def test_a_value_with_a_newline_is_refused_before_it_applies(
    registry: PluginConfigRegistry, tmp_path: Path
) -> None:
    # A .env value with a newline reads as a second setting to a line-based
    # reader (review of 2026-10-13); the secret's text never echoes either.
    with pytest.raises(ValueError, match="control character") as exc:
        registry.write_values(SLUG, {"api_token": "hunter2\nCFGTEST_STATION_LIMIT=999"})
    assert "hunter2" not in str(exc.value)
    assert registry.get(SLUG).api_token == ""            # nothing applied live
    assert not (tmp_path / f"{SLUG}.env").exists()       # nor written


def test_on_reapply_requires_declared_field(
    registry: PluginConfigRegistry,
) -> None:
    with pytest.raises(ValueError, match="api_missing"):
        registry.on_reapply(SLUG, "api_missing", lambda: None)


def test_unregister_teardown(registry: PluginConfigRegistry) -> None:
    registry.unregister(SLUG)
    assert registry.get(SLUG) is None
    assert registry.dashboard_group(SLUG) == []


# ─── WX-W04: a select's value is one of its choices ───────────────────────


class UnitsSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="WXTEST_", extra="ignore")

    units: str = "metric"
    refresh_min: int = 15
    show_feels_like: bool = True


UNITS_SPECS = [
    FieldSpec(name="units", label="Units", help="Metric or imperial.", group="Display",
              kind="select", choices=("metric", "imperial")),
    FieldSpec(name="refresh_min", label="Refresh", help="Minutes.", group="Display", kind="int"),
    FieldSpec(name="show_feels_like", label="Feels like", help="Show it.", group="Display", kind="bool"),
]


@pytest.fixture
def units(tmp_path: Path) -> tuple[PluginConfigRegistry, Path]:
    r = PluginConfigRegistry()
    env = tmp_path / "wxtest.env"
    r.register("wxtest", UnitsSettings, UNITS_SPECS, env_file=env)
    return r, env


def test_a_value_outside_a_selects_choices_is_refused_by_name(units) -> None:
    from domovoi.plugins_runtime.config_bridge import ConfigFieldRejected

    r, env = units
    with pytest.raises(ConfigFieldRejected) as e:
        r.write_values("wxtest", {"units": "bogus"})
    assert e.value.field == "units"
    assert str(e.value) == "must be one of: metric, imperial"
    assert r.get("wxtest").units == "metric"          # nothing applied
    assert not env.exists()                           # nothing persisted


def test_a_choice_is_applied(units) -> None:
    r, env = units
    assert r.write_values("wxtest", {"units": "imperial"}) == []
    assert r.get("wxtest").units == "imperial"
    assert "WXTEST_UNITS" in env.read_text(encoding="utf-8")


@pytest.mark.parametrize(("field", "value"), [("refresh_min", "soon"), ("show_feels_like", "sometimes")])
def test_the_other_kinds_are_typed_by_the_model(units, field, value) -> None:
    r, env = units
    with pytest.raises(ValueError, match="config rejected"):
        r.write_values("wxtest", {field: value})
    assert not env.exists()


def test_the_admin_endpoint_names_the_field_it_refused() -> None:
    src = (Path(__file__).resolve().parents[1] / "main.py").read_text(encoding="utf-8")
    assert "except ConfigFieldRejected as e:" in src and '"rejected": {e.field: str(e)}' in src


# ─── number ranges (SDK 1.24) ─────────────────────────────────────────────


class RangeSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="RNGTEST_", extra="ignore")

    dedup_window_sec: int = 1800
    sdr_http_port: int = 6391
    interval_sec: float = 5.0
    offset_db: int = 0
    max_results: int = 10


RANGE_SPECS = [
    FieldSpec(name="dedup_window_sec", label="Cooldown", help="s", group="g", kind="int"),
    FieldSpec(name="sdr_http_port", label="Port", help="p", group="g", kind="int"),
    FieldSpec(name="interval_sec", label="Interval", help="s", group="g", kind="float"),
    FieldSpec(name="offset_db", label="Offset", help="dB", group="g", kind="int", min=-20, max=20),
    FieldSpec(name="max_results", label="Results", help="n", group="g", kind="int", min=1, max=50),
]


@pytest.fixture
def ranged(tmp_path: Path) -> tuple[PluginConfigRegistry, Path]:
    r = PluginConfigRegistry()
    env = tmp_path / "rngtest.env"
    r.register("rngtest", RangeSettings, RANGE_SPECS, env_file=env)
    return r, env


@pytest.mark.parametrize(("field", "value", "why"), [
    ("dedup_window_sec", -5, "must be 0 or more"),            # Testing's radio case
    ("interval_sec", -5, "must be 0 or more"),                # ytdlp fulfiller_interval_sec
    ("sdr_http_port", 99999, "must be between 1 and 65535"),  # radio's SDR port
    ("sdr_http_port", 0, "must be between 1 and 65535"),
    ("offset_db", -21, "must be between -20 and 20"),         # a declared range
    ("max_results", 51, "must be between 1 and 50"),
])
def test_a_number_out_of_range_is_refused_by_name(ranged, field, value, why) -> None:
    from domovoi.plugins_runtime.config_bridge import ConfigFieldRejected

    r, env = ranged
    before = getattr(r.get("rngtest"), field)
    with pytest.raises(ConfigFieldRejected) as e:
        r.write_values("rngtest", {field: value})
    assert (e.value.field, str(e.value)) == (field, why)
    assert getattr(r.get("rngtest"), field) == before and not env.exists()


@pytest.mark.parametrize(("field", "value"), [
    ("dedup_window_sec", 0), ("sdr_http_port", 65535), ("offset_db", -20), ("interval_sec", 0.5),
])
def test_a_number_in_range_is_applied(ranged, field, value) -> None:
    r, _ = ranged
    r.write_values("rngtest", {field: value})
    assert getattr(r.get("rngtest"), field) == value


def test_the_dashboard_rows_carry_the_range(ranged) -> None:
    r, _ = ranged
    rows = {row["name"]: row for row in r.dashboard_group("rngtest")}
    assert (rows["sdr_http_port"]["min"], rows["sdr_http_port"]["max"]) == (1.0, 65535.0)
    assert (rows["dedup_window_sec"]["min"], rows["dedup_window_sec"]["max"]) == (0.0, None)
    assert (rows["offset_db"]["min"], rows["offset_db"]["max"]) == (-20, 20)


# R8-MAIN151-8: NaN fails every comparison, and inf passes a missing max.
@pytest.mark.parametrize("value", [float("nan"), "nan", "NaN", float("inf"), "inf", float("-inf")])
def test_a_number_that_is_not_finite_is_refused(ranged, value) -> None:
    from domovoi.plugins_runtime.config_bridge import ConfigFieldRejected

    r, env = ranged
    with pytest.raises(ConfigFieldRejected) as e:
        r.write_values("rngtest", {"interval_sec": value})          # a floor (0), no max
    assert (e.value.field, str(e.value)) == ("interval_sec", "must be a number")
    assert r.get("rngtest").interval_sec == 5.0 and not env.exists()


def test_a_huge_whole_number_is_refused_by_range_not_a_crash(ranged) -> None:
    """math.isfinite raises OverflowError on an int too big for a float:
    only floats are tested for NaN/inf, so a huge int meets the range check
    and is refused there, not answered with a 500 (Security, #139)."""
    from domovoi.plugins_runtime.config_bridge import ConfigFieldRejected

    r, env = ranged
    with pytest.raises(ConfigFieldRejected) as e:
        r.write_values("rngtest", {"sdr_http_port": 10 ** 400})
    assert e.value.field == "sdr_http_port"
    assert not env.exists()


def test_a_bound_that_is_not_finite_is_not_handed_on() -> None:
    from domovoi.plugins_runtime.config_bridge import number_range

    def spec(name="x_sec", **kw):
        return FieldSpec(name=name, label="L", help="h", group="g", kind="float", **kw)

    assert number_range(spec(min=float("nan"), max=float("nan"))) == (0.0, None)
    assert number_range(spec(min=float("-inf"), max=float("inf"))) == (None, None)
    assert number_range(spec(min=-5, max=float("inf"))) == (-5, None)
    assert number_range(spec(name="a_port", min=float("nan"))) == (1.0, 65535.0)
