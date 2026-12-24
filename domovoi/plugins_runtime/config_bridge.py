"""Plugin config contribution — FieldSpec + reapply hooks (design §4.6).

A plugin ships a pydantic ``BaseSettings`` subclass (env prefix
``<SLUG>_`` by convention) and a list of :class:`FieldSpec` rows for the
dashboard. Values persist to ``~/.domovoi/plugins/<slug>.env`` via the
same atomic merge-writer core config uses; OS env vars shadow the file
(documented caveat).

Validation at registration (the "name must be a real Settings
field" check, generalized — §13.2 check 4):

* every FieldSpec name must be a field of the settings model;
* no FieldSpec may target a satellite-config field (v1 lockstep rule);
* ``kind="secret"`` fields are masked (``"•••• set"`` / ``"not set"``)
  in every config read and never echoed in validation errors or logs.

The **reapply-hook registry** replaces hardcoded if/elif dispatch:
``on_reapply(slug, field, cb)`` callbacks run after a ``tier="reapply"``
field is written.
"""

from __future__ import annotations

import logging
import math
import os
from dataclasses import dataclass, field as dc_field
from pathlib import Path
from typing import Any, Callable, Literal

from domovoi.config_env_writer import control_character, write_env_values
from domovoi.config_schema import MAX_SETTING_CHARS, TOO_LONG

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class FieldSpec:
    """One dashboard-editable plugin setting (design §4.6, normative)."""

    name: str                # MUST be a field of the settings model
    label: str               # dashboard row label
    help: str                # one-sentence help text under the control
    group: str               # grouping header within the plugin's section
    tier: Literal["hot", "reapply", "restart"] = "hot"
    kind: Literal["text", "int", "float", "bool", "select", "secret"] = "text"
    choices: tuple[str, ...] = ()      # kind="select" only
    # kind="int"/"float" (SDK 1.24): the lowest and highest value a save may
    # write. Unset: a name ending in "_port" is 1-65535, any other number is
    # never below 0 (number_range): declare min= for one that may be.
    min: float | None = None
    max: float | None = None


#: A port is 1-65535 (number_range).
PORT_RANGE = (1.0, 65535.0)


def number_range(spec: "FieldSpec") -> tuple[float | None, float | None]:
    """(lowest, highest) a save may write to an int or float FieldSpec:
    its own min / max, else 1-65535 for a "*_port" name, else at least 0
    (Testing's plugin board, 2026-12-04: radio dedup_window_sec -5, ytdlp
    search_max_results -5 and an SDR port of 99999 were all applied)."""
    if spec.kind not in ("int", "float"):
        return None, None
    # A NaN bound counts as not declared (nothing compares with NaN, so it
    # would let every value through); an infinite one as no limit on that
    # side. Either way the bounds handed on are finite (R8-MAIN151-8).
    lo_declared = spec.min is not None and not math.isnan(spec.min)
    lo = spec.min if lo_declared and math.isfinite(spec.min) else None
    hi = spec.max if spec.max is not None and math.isfinite(spec.max) else None
    if spec.name.endswith("_port"):
        lo = PORT_RANGE[0] if lo is None else lo
        hi = PORT_RANGE[1] if hi is None else hi
    elif not lo_declared:
        lo = 0.0
    return lo, hi


def _fmt(n: float) -> str:
    return str(int(n)) if float(n).is_integer() else str(n)


def _step(kind: str, low: float | None, high: float | None) -> float | int | None:
    if kind not in ("int", "float"):
        return None
    if low is None or high is None:
        return 1 if kind == "int" else None
    from domovoi.config_schema import auto_step

    return auto_step(low, high, integer=kind == "int")


def _plain(value: Any) -> Any:
    """A pydantic ``SecretStr``'s real value: the env file must hold what
    was typed, not the asterisks ``str()`` gives."""
    reveal = getattr(value, "get_secret_value", None)
    return reveal() if callable(reveal) else value


def _rejection_summary(error: Exception, secrets: set[str]) -> str:
    """Which field a model refused and why, never quoting what it was
    given. ``str()`` of a pydantic error quotes the input, shortened in the
    middle when long, so replacing the typed secret in it can miss; a
    model-wide check may quote any value. The dashboard shows this."""
    errors = getattr(error, "errors", None)
    if not callable(errors):
        return "the settings aren't valid"
    parts = []
    for item in errors():
        loc = item.get("loc") or ()
        name = str(loc[0]) if loc else ""
        if not name:
            parts.append("the settings don't fit together")
        elif name in secrets:
            parts.append(f"{name}: isn't valid")
        else:
            parts.append(f"{name}: {item.get('msg')}")
    return "; ".join(parts)


class ConfigNotSaved(Exception):
    """The plugin's env file couldn't be written: nothing changed. The
    message is fixed (the log has the detail, with the server's paths)."""


class ConfigFieldRejected(ValueError):
    """One field's value refused (``field``): the admin config endpoint
    reports it under that field's name, as a core setting's refusal is."""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field


@dataclass
class _PluginConfig:
    slug: str
    model_cls: type
    fieldspecs: list[FieldSpec]
    instance: Any
    env_file: Path
    reapply_hooks: dict[str, list[Callable[[], None]]] = dc_field(
        default_factory=dict
    )


def plugin_env_file(slug: str) -> Path:
    return Path.home() / ".domovoi" / "plugins" / f"{slug}.env"


def _satellite_field_names() -> frozenset[str]:
    from domovoi.satellite_config_schema import FIELD_BY_NAME

    return frozenset(FIELD_BY_NAME)


class PluginConfigRegistry:
    """All registered plugin settings models, keyed by slug."""

    def __init__(self) -> None:
        self._configs: dict[str, _PluginConfig] = {}

    # ── registration (ctx.add_config) ──────────────────────────────────────

    def register(
        self,
        slug: str,
        model_cls: type,
        fieldspecs: list[FieldSpec],
        *,
        env_file: Path | None = None,
    ) -> Any:
        """Validate + instantiate the plugin's settings. Returns the live
        settings instance (also stamped onto the plugin's SDK facade)."""
        model_fields = getattr(model_cls, "model_fields", None)
        if model_fields is None:
            raise TypeError(
                f"plugin {slug!r}: add_config expects a pydantic BaseSettings "
                f"subclass, got {model_cls!r}"
            )
        satellite_fields = _satellite_field_names()
        for spec in fieldspecs:
            if spec.name not in model_fields:
                raise ValueError(
                    f"plugin {slug!r}: FieldSpec {spec.name!r} is not a field "
                    f"of {model_cls.__name__} (fields: "
                    f"{sorted(model_fields)})"
                )
            if spec.name in satellite_fields:
                raise ValueError(
                    f"plugin {slug!r}: FieldSpec {spec.name!r} collides with a "
                    f"satellite config field — plugin FieldSpecs cannot target "
                    f"satellite config in v1 (design §4.6)"
                )
            if spec.kind == "select" and not spec.choices:
                raise ValueError(
                    f"plugin {slug!r}: FieldSpec {spec.name!r} is kind='select' "
                    f"but declares no choices"
                )

        env_path = env_file or plugin_env_file(slug)
        try:
            instance = model_cls(_env_file=str(env_path) if env_path.exists() else None)
        except TypeError:
            instance = model_cls()
        cfg = _PluginConfig(
            slug=slug,
            model_cls=model_cls,
            fieldspecs=list(fieldspecs),
            instance=instance,
            env_file=env_path,
        )
        self._configs[slug] = cfg
        return instance

    def on_reapply(self, slug: str, field_name: str, cb: Callable[[], None]) -> None:
        cfg = self._configs.get(slug)
        if cfg is None:
            raise KeyError(f"plugin {slug!r} has no registered config")
        if all(spec.name != field_name for spec in cfg.fieldspecs):
            raise ValueError(
                f"plugin {slug!r}: on_reapply target {field_name!r} is not a "
                f"declared FieldSpec"
            )
        cfg.reapply_hooks.setdefault(field_name, []).append(cb)

    def unregister(self, slug: str) -> None:
        self._configs.pop(slug, None)

    # ── reads (dashboard) ───────────────────────────────────────────────────

    def get(self, slug: str) -> Any | None:
        cfg = self._configs.get(slug)
        return cfg.instance if cfg else None

    def specs(self, slug: str) -> list[FieldSpec]:
        cfg = self._configs.get(slug)
        return list(cfg.fieldspecs) if cfg else []

    def slugs(self) -> list[str]:
        return sorted(self._configs)

    def dashboard_group(self, slug: str) -> list[dict[str, Any]]:
        """Rows for GET /v1/admin/config (admin-gated — §4.6): every
        FieldSpec joined with the live value; secrets masked."""
        cfg = self._configs.get(slug)
        if cfg is None:
            return []
        rows: list[dict[str, Any]] = []
        prefix = self._env_prefix(cfg)
        environ_keys = {k.upper() for k in os.environ}
        for spec in cfg.fieldspecs:
            value = getattr(cfg.instance, spec.name, None)
            if spec.kind == "secret":
                value = "•••• set" if value else "not set"
            low, high = number_range(spec)
            rows.append(
                {
                    "name": spec.name,
                    "label": spec.label,
                    "help": spec.help,
                    "group": spec.group,
                    "tier": spec.tier,
                    "kind": spec.kind,
                    "choices": list(spec.choices),
                    "min": low,
                    "max": high,
                    # How far an arrow press moves a number, decided as for
                    # a core setting (config_schema.effective_step).
                    "step": _step(spec.kind, low, high),
                    "value": value,
                    "plugin": slug,
                    # A real environment variable beats the env file on the
                    # next start, so a save here would not last.
                    "set_in_environment": f"{prefix}{spec.name}".upper() in environ_keys,
                }
            )
        return rows

    # ── writes ───────────────────────────────────────────────────────────────

    def write_values(self, slug: str, changes: dict[str, Any]) -> list[str]:
        """Validate + persist + apply changed fields. Returns the names of
        fields whose tier is ``restart`` (dashboard chip). The env file is
        written first and is the commit point: :class:`ConfigNotSaved`
        means nothing changed. Secret values are never echoed in error
        messages."""
        cfg = self._configs.get(slug)
        if cfg is None:
            raise KeyError(f"plugin {slug!r} has no registered config")
        spec_by_name = {s.name: s for s in cfg.fieldspecs}
        unknown = [k for k in changes if k not in spec_by_name]
        if unknown:
            raise ValueError(
                f"plugin {slug!r}: unknown config field(s) {sorted(unknown)}"
            )

        # A select's value is one of its choices (WX-W04: weather
        # units="bogus" was applied; the model's field is a plain str, so
        # nothing else checks it). The other kinds are typed on the model.
        for name, value in changes.items():
            spec = spec_by_name[name]
            if spec.kind == "select" and str(value) not in spec.choices:
                raise ConfigFieldRejected(
                    name, f"must be one of: {', '.join(spec.choices)}")

        # Validate through the model: rebuild with merged values so pydantic
        # coercion/validators run; a secret field's value is redacted from
        # any raised message. (The numbers' range is checked after, on the
        # coerced values.)
        for name, value in changes.items():
            if isinstance(value, (str, list, dict)) and len(str(value)) > MAX_SETTING_CHARS:
                raise ConfigFieldRejected(name, TOO_LONG)

        merged = {**cfg.instance.model_dump(), **changes}
        try:
            new_instance = cfg.model_cls.model_validate(merged)
        except Exception as e:
            secrets = {n for n, s in spec_by_name.items() if s.kind == "secret"}
            msg = _rejection_summary(e, secrets)
            for name, value in changes.items():
                if name in secrets and value:
                    msg = msg.replace(str(value), "••••")
            raise ValueError(f"plugin {slug!r}: config rejected: {msg}") from None

        # A number's range (number_range), on the value the model coerced:
        # refused by field before anything applies.
        for name in changes:
            lo, hi = number_range(spec_by_name[name])
            got = getattr(new_instance, name)
            if isinstance(got, bool) or not isinstance(got, (int, float)):
                continue
            if isinstance(got, float) and not math.isfinite(got):
                # NaN passes every comparison below; inf passes a missing max.
                raise ConfigFieldRejected(name, "must be a number")
            if lo is None and hi is None:
                continue
            if (lo is not None and got < lo) or (hi is not None and got > hi):
                if hi is None:
                    why = f"must be {_fmt(lo)} or more"
                elif lo is None:
                    why = f"must be {_fmt(hi)} or less"
                else:
                    why = f"must be between {_fmt(lo)} and {_fmt(hi)}"
                raise ConfigFieldRejected(name, why)

        # A .env value never holds a control character (the writer refuses
        # it): refuse before anything is applied live.
        for name in changes:
            if control_character(_plain(getattr(new_instance, name))) is not None:
                raise ValueError(f"plugin {slug!r}: {name} can't hold a newline or "
                                 "another control character")

        # Persist FIRST, with the plugin's env prefix so BaseSettings
        # re-reads it: a value that isn't on disk is never applied.
        prefix = self._env_prefix(cfg)
        try:
            cfg.env_file.parent.mkdir(parents=True, exist_ok=True)
            write_env_values(
                {f"{prefix}{name}".upper(): _plain(getattr(new_instance, name)) for name in changes},
                env_path=cfg.env_file,
            )
        except (OSError, UnicodeError) as e:
            log.warning("plugin %s: settings not saved, env file write failed: %s", slug, e)
            raise ConfigNotSaved("couldn't save the settings") from None

        # Then apply live (mutate the existing instance so SDK references hold).
        for name in changes:
            setattr(cfg.instance, name, getattr(new_instance, name))

        restart_needed: list[str] = []
        for name in changes:
            tier = spec_by_name[name].tier
            if tier == "reapply":
                for cb in cfg.reapply_hooks.get(name, []):
                    try:
                        cb()
                    except Exception as e:  # noqa: BLE001 — hook isolation
                        log.warning(
                            "plugin %s reapply hook for %s failed: %s",
                            slug, name, e,
                        )
            elif tier == "restart":
                restart_needed.append(name)
        return restart_needed

    @staticmethod
    def _env_prefix(cfg: _PluginConfig) -> str:
        model_config = getattr(cfg.model_cls, "model_config", {}) or {}
        prefix = ""
        if isinstance(model_config, dict):
            prefix = model_config.get("env_prefix", "") or ""
        else:  # pydantic SettingsConfigDict behaves like a mapping
            prefix = getattr(model_config, "get", lambda *_: "")("env_prefix", "")
        return prefix or f"{cfg.slug.upper()}_"


PLUGIN_CONFIG = PluginConfigRegistry()
