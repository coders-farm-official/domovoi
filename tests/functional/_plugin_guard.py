"""Plugin service-port guard for ft.py's throwaway houses.

A plugin can run a service of its own (RomM, a Kiwix reader, ...) on a port
from its settings, and its code dials that port. In a throwaway that port
is still the plugin's DEFAULT, which is where the owner's real service
answers on this PC. So before a plugin is installed (the core's install
confirm loads and starts it), ft.py:

1. reads the plugin's settings out of the zip (never imports it): the
   ``[config].env_prefix`` from ``domovoi-plugin.toml`` and the fields of
   every pydantic ``BaseSettings`` class in its Python files, by ``ast``;
2. picks the service-port settings (:func:`is_port_setting`);
3. gives each one a port from this lane's plugin-port band, skipping any
   port that already answers (it is someone else's);
4. writes the new values into ``<run home>/.domovoi/plugins/<slug>.env``,
   the file the core's config bridge reads when it registers the plugin's
   settings (``domovoi/plugins_runtime/config_bridge.py``);
5. refuses the plugin when a port setting can't be moved (the band is
   full, or the core's environment pins it) and something answers on it.

After the install, ft.py reads the plugin's rows back from
``/v1/admin/config`` and re-points (``POST /v1/admin/config``) anything the
zip scan missed; one it can't re-point is refused the same way.

The same pass moves two other things that would reach a live service:
text settings whose default names a refused port (an Ollama URL, say) or a
loopback URL on a port that already answers (a ComfyUI, say) go to a dead
URL or the run's own --ollama-url, and ``container_name`` settings get a
lane suffix so the throwaway never touches the real container. Those
names are recorded (``GuardPlan.containers``), and ``ft.py down`` removes
exactly them (:func:`containers_to_remove`).

Stdlib only. Plugin code is read as data: nothing in a zip is executed.
"""

from __future__ import annotations

import ast
import io
import re
import tomllib
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

import _safety

MANIFEST_NAME = "domovoi-plugin.toml"
#: How many plugin service ports each lane owns.
BAND_WIDTH = 10

_INT_KINDS = {"int", "integer", "port"}
_TEXT_KINDS = {"str", "text", "string", "url"}


class PluginPortRefused(SystemExit):
    """A plugin whose service port can't be moved off a port that answers."""


def setting_kind(spec: Mapping[str, Any]) -> str:
    """The normalised kind of one setting row ('int', 'text', 'port', ...)."""
    for key in ("kind", "type", "annotation"):
        value = spec.get(key)
        if isinstance(value, str) and value:
            return value.strip().lower()
    default = spec.get("default", spec.get("value"))
    if isinstance(default, bool):
        return "bool"
    if isinstance(default, int):
        return "int"
    if isinstance(default, str):
        return "text"
    return ""


def is_port_setting(spec: Mapping[str, Any]) -> bool:
    """A service-port setting: the schema marks it as a port (``kind``,
    ``type`` or ``format`` is "port", or ``port = true``), or it is an
    integer setting whose key ends in ``port`` (``port``, ``http_port``,
    ``ui_port`` ...)."""
    name = str(spec.get("name") or "").strip().lower()
    if not name:
        return False
    if spec.get("port") is True or any(
            str(spec.get(k) or "").strip().lower() == "port" for k in ("kind", "type", "format")):
        return True
    return setting_kind(spec) in _INT_KINDS and name.endswith("port")


def is_container_name_setting(spec: Mapping[str, Any]) -> bool:
    name = str(spec.get("name") or "").strip().lower()
    return setting_kind(spec) in _TEXT_KINDS and (name == "container_name" or name.endswith("_container_name"))


_LOOPBACK = {"127.0.0.1", "localhost", "::1", "0.0.0.0"}


def live_url_setting(spec: Mapping[str, Any],
                     answers: Callable[[int], bool] = _safety.port_answers) -> bool:
    """A text setting whose value names a refused (live) port, or a
    loopback URL on a port that already answers before the plugin starts
    (someone else's service: a ComfyUI, a Kiwix, ...)."""
    if setting_kind(spec) not in _TEXT_KINDS:
        return False
    value = spec.get("default", spec.get("value"))
    if not isinstance(value, str) or not value:
        return False
    try:
        _safety.check_text(value, "a plugin setting")
    except SystemExit:
        return True
    m = re.match(r"^[a-z][a-z0-9+.\-]*://\[?([^\]/:@]+)\]?:(\d{1,5})(?:[/?#]|$)", value.strip(), re.I)
    if m and m.group(1).lower() in _LOOPBACK:
        return answers(int(m.group(2)))
    return False


def settings_from_manifest(manifest: Mapping[str, Any]) -> list[dict]:
    """Setting rows from a manifest-shaped dict. Accepts any of:

    * ``[[config.settings]]`` / ``[[settings]]``: a list of tables with a
      ``name``;
    * ``[config.settings.<name>]`` / ``[settings.<name>]``: tables keyed by name;
    * a JSON-schema ``properties`` table under ``config`` or ``settings``.

    The ``env_prefix`` of ``[config]`` (default ``<SLUG>_``) rides on every row.
    """
    plugin = manifest.get("plugin") or {}
    config = manifest.get("config") or {}
    slug = str(plugin.get("slug") or manifest.get("slug") or "")
    prefix = str(config.get("env_prefix") or (f"{slug.upper()}_" if slug else ""))
    rows: list[dict] = []
    for holder in (config, manifest):
        for key in ("settings", "schema"):
            block = holder.get(key)
            if isinstance(block, Mapping) and isinstance(block.get("properties"), Mapping):
                block = block["properties"]
            if isinstance(block, list):
                for item in block:
                    if isinstance(item, Mapping) and item.get("name"):
                        rows.append(dict(item))
            elif isinstance(block, Mapping):
                for name, item in block.items():
                    if isinstance(item, Mapping):
                        rows.append({"name": name, **item})
    for row in rows:
        row.setdefault("env_prefix", prefix)
    return rows


def _annotation_kind(node: ast.expr | None) -> str:
    text = ast.unparse(node) if node is not None else ""
    words = set(re.findall(r"[A-Za-z_]+", text)) - {"None", "Optional", "typing", "Union"}
    if words == {"int"}:
        return "int"
    if words == {"str"}:
        return "text"
    if words == {"bool"}:
        return "bool"
    if words == {"float"}:
        return "float"
    return text


def _is_settings_class(node: ast.ClassDef) -> bool:
    for base in node.bases:
        name = base.attr if isinstance(base, ast.Attribute) else getattr(base, "id", "")
        if name.endswith("Settings"):
            return True
    return False


def _class_env_prefix(node: ast.ClassDef) -> str | None:
    for stmt in node.body:
        targets = []
        if isinstance(stmt, ast.Assign):
            targets, value = stmt.targets, stmt.value
        elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
            targets, value = [stmt.target], stmt.value
        else:
            continue
        if not any(isinstance(t, ast.Name) and t.id == "model_config" for t in targets):
            continue
        if isinstance(value, ast.Call):
            for kw in value.keywords:
                if kw.arg == "env_prefix" and isinstance(kw.value, ast.Constant):
                    return str(kw.value.value)
        if isinstance(value, ast.Dict):
            for k, v in zip(value.keys, value.values):
                if isinstance(k, ast.Constant) and k.value == "env_prefix" and isinstance(v, ast.Constant):
                    return str(v.value)
    return None


def _literal_default(value: ast.expr | None) -> Any:
    """``= 7676`` or ``= Field(7676, ...)`` / ``Field(default=7676)``."""
    if isinstance(value, ast.Constant):
        return value.value
    if isinstance(value, ast.Call):
        for kw in value.keywords:
            if kw.arg == "default" and isinstance(kw.value, ast.Constant):
                return kw.value.value
        if value.args and isinstance(value.args[0], ast.Constant):
            return value.args[0].value
    return None


def settings_from_source(source: str, default_prefix: str) -> list[dict]:
    """Setting rows from one Python file: the annotated fields of every
    ``*Settings`` class with a literal default. Parsed, never run."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    rows: list[dict] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef) or not _is_settings_class(node):
            continue
        prefix = _class_env_prefix(node) or default_prefix
        for stmt in node.body:
            if not (isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name)):
                continue
            name = stmt.target.id
            if name == "model_config" or name.startswith("_"):
                continue
            default = _literal_default(stmt.value)
            rows.append({"name": name, "kind": _annotation_kind(stmt.annotation),
                         "default": default, "env_prefix": prefix})
    return rows


@dataclass
class PluginSettings:
    """What the zip says about a plugin's settings."""

    slug: str
    env_prefix: str
    rows: list[dict] = field(default_factory=list)

    def ports(self) -> list[dict]:
        return [r for r in self.rows if is_port_setting(r)]


def scan_zip(zip_path: Path | str | bytes) -> PluginSettings:
    """Read a plugin zip's manifest and settings classes without running it."""
    data = zip_path if isinstance(zip_path, bytes) else Path(zip_path).read_bytes()
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names = zf.namelist()
        manifests = sorted((n for n in names if n.rsplit("/", 1)[-1] == MANIFEST_NAME),
                           key=lambda n: n.count("/"))
        if not manifests:
            raise SystemExit(f"plugin zip has no {MANIFEST_NAME}: cannot check its service ports")
        root = manifests[0][: -len(MANIFEST_NAME)]
        manifest = tomllib.loads(zf.read(manifests[0]).decode("utf-8"))
        slug = str((manifest.get("plugin") or {}).get("slug") or "")
        if not slug:
            raise SystemExit(f"{MANIFEST_NAME} names no [plugin].slug: cannot check its service ports")
        prefix = str((manifest.get("config") or {}).get("env_prefix") or f"{slug.upper()}_")
        rows = settings_from_manifest(manifest)
        for name in names:
            rel = name[len(root):] if name.startswith(root) else name
            if not rel.endswith(".py") or rel.split("/", 1)[0] in {"tests", "test", "scripts"}:
                continue
            rows.extend(settings_from_source(zf.read(name).decode("utf-8", "replace"), prefix))
    seen: set[str] = set()
    unique = []
    for row in rows:
        if row["name"] not in seen:
            seen.add(row["name"])
            unique.append(row)
    return PluginSettings(slug=slug, env_prefix=prefix, rows=unique)


def lane_band(start: int, width: int = BAND_WIDTH) -> range:
    return range(start, start + width)


@dataclass
class PortAllocator:
    """Hands out this lane's plugin-port band, one port per setting, never
    a port that already answers or a refused one."""

    band: range
    answers: Callable[[int], bool] = _safety.port_answers
    taken: set[int] = field(default_factory=set)

    def next_free(self) -> int | None:
        for port in self.band:
            if port in self.taken or port in _safety.REFUSED_PORTS:
                continue
            if self.answers(port):
                self.taken.add(port)          # someone else's: never hand it out
                continue
            self.taken.add(port)
            return port
        return None


@dataclass
class GuardPlan:
    slug: str
    env_file_values: dict[str, str] = field(default_factory=dict)
    moved: dict[str, tuple[Any, Any]] = field(default_factory=dict)   # name -> (old, new)
    ports: dict[str, int] = field(default_factory=dict)               # name -> lane port
    containers: list[str] = field(default_factory=list)               # lane container names


def refusal(slug: str, name: str, port: Any, why: str) -> PluginPortRefused:
    return PluginPortRefused(
        f"refusing to enable plugin {slug!r}: its setting {name!r} is port {port}, "
        f"{why}, and something already answers on 127.0.0.1:{port}. A throwaway "
        "must never call a live service. Stop that service, or free a port in this "
        "lane's plugin band, then run `ft.py up` again (`ft.py down` first if a run is recorded).")


def plan(settings: PluginSettings, alloc: PortAllocator, core_env: Mapping[str, str],
         dead_url: str, ollama_url: str, lane: str,
         answers: Callable[[int], bool] = _safety.port_answers) -> GuardPlan:
    """Decide every value to seed for one plugin, or refuse it.

    A setting the core's environment already pins (``<PREFIX><NAME>``; OS
    env shadows the plugin's .env file) can't be moved: it is refused when
    it is a refused port or something answers on it."""
    out = GuardPlan(slug=settings.slug)
    for row in settings.rows:
        name = row["name"]
        env_key = f"{row.get('env_prefix') or settings.env_prefix}{name}".upper()
        pinned = core_env.get(env_key)
        default = row.get("default", row.get("value"))
        if is_port_setting(row):
            if pinned not in (None, ""):
                try:
                    pinned_port = int(pinned)
                except ValueError:
                    continue
                if pinned_port in _safety.REFUSED_PORTS or answers(pinned_port):
                    raise refusal(settings.slug, name, pinned_port,
                                  f"pinned by the environment ({env_key})")
                continue
            port = alloc.next_free()
            if port is None:
                if default is None:
                    raise PluginPortRefused(
                        f"refusing to enable plugin {settings.slug!r}: no free port left in this "
                        f"lane's plugin band for its setting {name!r} (band "
                        f"{alloc.band.start}-{alloc.band.stop - 1}).")
                if int(default) in _safety.REFUSED_PORTS or answers(int(default)):
                    raise refusal(settings.slug, name, default,
                                  "this lane's plugin band is full so it can't be moved")
                continue
            out.env_file_values[env_key] = str(port)
            out.moved[name] = (default, port)
            out.ports[name] = port
        elif pinned in (None, "") and live_url_setting(row, answers):
            new = ollama_url if "ollama" in name.lower() else dead_url
            _safety.check_text(new, f"plugin {settings.slug} setting {name}")
            out.env_file_values[env_key] = new
            out.moved[name] = (default, new)
        elif pinned in (None, "") and is_container_name_setting(row) and isinstance(default, str) and default:
            new = lane_container_name(default, lane)
            out.env_file_values[env_key] = new
            out.moved[name] = (default, new)
            out.containers.append(new)
    return out


def lane_container_name(default: str, lane: str) -> str:
    """The container name a plugin gets in ``lane``: its default plus
    ``-ft-<lane>``, so it never names the owner's real container."""
    return f"{default}{lane_container_suffix(lane)}"


def lane_container_suffix(lane: str) -> str:
    return f"-ft-{lane}"


_DOCKER_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


def containers_to_remove(recorded: Iterable[Any], lane: str) -> tuple[list[str], list[str]]:
    """``(remove, refused)`` for ``down``: the plugin container names this
    run recorded in current.json (``plugin_containers``). Only a valid
    Docker name that carries this lane's suffix is removed; anything else
    (an edited current.json, a name from another lane) is refused and left
    alone. Never a pattern: the caller removes each name exactly."""
    suffix = lane_container_suffix(lane)
    remove: list[str] = []
    refused: list[str] = []
    for name in recorded or []:
        text = str(name or "")
        if text in remove or text in refused:
            continue
        if _DOCKER_NAME.match(text) and text.endswith(suffix) and len(text) > len(suffix):
            remove.append(text)
        else:
            refused.append(text)
    return remove, refused


def write_env_file(path: Path, values: Mapping[str, str]) -> None:
    """Merge ``KEY=value`` lines into the plugin's .env (LF, UTF-8)."""
    if not values:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    seen: set[str] = set()
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            key = line.split("=", 1)[0].strip().upper() if "=" in line else ""
            if key in values:
                lines.append(f"{key}={values[key]}")
                seen.add(key)
            else:
                lines.append(line)
    for key, value in values.items():
        if key not in seen:
            lines.append(f"{key}={value}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def check_rows(slug: str, rows: Iterable[Mapping[str, Any]], planned: Mapping[str, int],
               band: range, repoint: Callable[[str, int], bool], alloc: PortAllocator,
               answers: Callable[[int], bool] = _safety.port_answers) -> dict[str, int]:
    """The backstop after install: the plugin's live ``/v1/admin/config``
    rows. A port row the zip scan missed (or the seed didn't take) is
    re-pointed through ``repoint(name, port)``; one that can't be, while
    its port is live or answers, is refused. Returns ``{name: port}``
    re-pointed here."""
    fixed: dict[str, int] = {}
    for row in rows:
        if row.get("plugin") not in (None, slug) or not is_port_setting(row):
            continue
        name = str(row["name"])
        try:
            value = int(row.get("value"))
        except (TypeError, ValueError):
            continue
        if value == planned.get(name) or value in band:
            continue
        port = alloc.next_free()
        if port is not None and repoint(name, port):
            fixed[name] = port
            continue
        if value in _safety.REFUSED_PORTS or answers(value):
            raise refusal(slug, name, value, "the core would not take a lane port for it")
    return fixed
