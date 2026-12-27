"""A household's choice is never silently replaced by a more open default
because ``domovoi/.env`` couldn't be read.

The settings below are read once, when a process starts. A broken line, or a
file that was emptied or removed, used to give the product default, and the
defaults here are the open ones (drop-in on and answering by itself, calls
from away, adoption). So the house keeps a copy of what it last read:
``remembered-settings.json`` in the service user's ``~/.domovoi``, readable
by that user only, holding these settings' values and nothing secret.

When a process starts (:func:`apply`), for each setting:

* the environment says it: the environment decides;
* its line reads: that is the answer, and the core remembers it;
* it can't be read: the remembered value, and with none the careful one.

A file that is missing or empty, with nothing remembered, may be a new house
or a lost file. The core tells them apart once the database answers
(:func:`resolve`): a house with an admin account is set up, and takes the
careful values; one without is new, and takes the defaults.

Standard library, and ``dotenv``'s parser only when a file is read.
"""

from __future__ import annotations

import io
import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Any, Mapping

log = logging.getLogger(__name__)

#: name -> the careful value: what a set-up house gets when neither the file
#: nor a remembered value can be had. Most sensitive first.
CAREFUL: dict[str, Any] = {
    "dropin_enabled": False,
    "dropin_accept_mode": "ring",
    "calls_away_enabled": False,
    "satellite_adoption_enabled": False,
    "guest_queue_editing": False,
    "home_problems_visibility": "admins",
    "memory_extractor_enabled": False,
    "update_auto_check": False,
}
#: What the dashboard calls them.
LABELS = {
    "dropin_enabled": "drop-in",
    "dropin_accept_mode": "how drop-ins are answered",
    "calls_away_enabled": "calls from away",
    "satellite_adoption_enabled": "USB room adoption",
    "guest_queue_editing": "guests changing the music",
    "home_problems_visibility": "who sees problems on Home",
    "memory_extractor_enabled": "the memory extractor",
    "update_auto_check": "checking for updates",
}
#: A value outside these would be taken as the open one (the handlers).
_CHOICES = {"dropin_accept_mode": ("auto", "confirm", "ring")}

REMEMBERED = "remembered"
CAREFUL_ONE = "careful"

#: This process: name -> REMEMBERED or CAREFUL_ONE.
_running: dict[str, str] = {}
#: Names the file gave at this start, which may be remembered.
_read_ok: set[str] = set()
#: No file, or an empty one, and nothing remembered: new house, or lost file?
_unsure: set[str] = set()
_had_file = False


def forget() -> None:
    """Start over (tests)."""
    global _had_file
    _running.clear()
    _read_ok.clear()
    _unsure.clear()
    _had_file = False


def path() -> Path:
    override = os.environ.get("DOMOVOI_REMEMBERED_DIR")
    if override:
        return Path(override) / "remembered-settings.json"
    from domovoi import off_switches

    return off_switches._home() / ".domovoi" / "remembered-settings.json"


def _load() -> dict[str, Any] | None:
    try:
        data = json.loads(path().read_bytes()[:8192])
        values = data["settings"]
        if not isinstance(values, dict):
            return None
        kept = {n: v for n, v in values.items() if n in CAREFUL and type(v) is type(CAREFUL[n])}
        return {"had_file": bool(data.get("had_file")), "settings": kept}
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return None


def _save(values: Mapping[str, Any], had_file: bool) -> None:
    where = path()
    tmp = None
    try:
        where.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(where.parent), prefix=".remembered.", suffix=".tmp")  # 0600
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump({"had_file": had_file, "settings": dict(values)}, fh, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, where)
    except OSError as e:
        log.warning("settings: couldn't keep the remembered copy: %s", type(e).__name__)
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _read_file(env_file: Path) -> tuple[str, str]:
    """("read", content), ("nothing", "") for a missing or empty file, or
    ("unreadable", "")."""
    try:
        content = env_file.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return "nothing", ""
    except (OSError, ValueError):
        return "unreadable", ""
    return ("read", content) if content.strip() else ("nothing", "")


def _line(content: str, name: str) -> bool:
    """Whether ``name`` can be read from the file's ``content``."""
    from dotenv import dotenv_values
    from dotenv.parser import parse_stream

    key = name.upper()
    found = None
    for env_key, value in dotenv_values(stream=io.StringIO(content)).items():
        if env_key.upper() == key and value is not None:
            found = value
    if found is None:
        return not any(line.error and key in line.original.string.upper()
                       for line in parse_stream(io.StringIO(content)))
    return name not in _CHOICES or found.strip().lower() in _CHOICES[name]


def _in_environment(name: str) -> bool:
    return any(key.upper() == name.upper() for key in os.environ)


def apply(settings: Any, env_file: Path) -> None:
    """At a process's start, right after ``settings`` is built: put the
    remembered or careful value wherever the file couldn't be read. Writes
    nothing."""
    global _had_file
    forget()
    kind, content = _read_file(Path(env_file))
    memory = _load()
    _had_file = kind != "nothing" or bool(memory and memory["had_file"])
    for name, careful in CAREFUL.items():
        if _in_environment(name):
            continue
        if kind == "read" and _line(content, name):
            _read_ok.add(name)
            continue
        if kind == "nothing" and not (memory and memory["had_file"]):
            if memory is None:
                _unsure.add(name)  # the database says which this is
            else:
                _read_ok.add(name)  # this house never had a file
            continue
        if memory and name in memory["settings"]:
            setattr(settings, name, memory["settings"][name])
            _running[name] = REMEMBERED
        else:
            setattr(settings, name, careful)
            _running[name] = CAREFUL_ONE
    if _running:
        log.warning("settings: couldn't read %s from %s: using %s", ", ".join(sorted(_running)),
                    Path(env_file).name, "the remembered or careful values")


def needs_database() -> bool:
    """Whether :func:`resolve` has anything to ask it about."""
    return bool(_unsure) or CAREFUL_ONE in _running.values()


def resolve(settings: Any, *, set_up: bool | None) -> None:
    """The core, once the database answers (``set_up`` None: it didn't, which
    counts as set up): settle what :func:`apply` couldn't, then remember what
    was read."""
    # A house configured wholly by its environment has no file to lose.
    lost = set_up is not False and not _in_environment("database_url")
    for name in sorted(_unsure):
        if lost:
            setattr(settings, name, CAREFUL[name])
            _running[name] = CAREFUL_ONE
        else:
            _read_ok.add(name)
    _unsure.clear()
    if set_up is False:
        # A new house has made no choice to keep.
        for name, how in list(_running.items()):
            if how == CAREFUL_ONE:
                setattr(settings, name, type(settings).model_fields[name].default)
                del _running[name]
    remember(settings)


def remember(settings: Any) -> None:
    """Keep the values that were really read. A careful value is never kept."""
    if not _read_ok:
        return
    memory = _load()
    values = dict(memory["settings"]) if memory else {}
    values.update({name: getattr(settings, name) for name in _read_ok})
    _save(values, _had_file)


def written(changes: Mapping[str, Any]) -> None:
    """``.env`` just took ``changes``: they are the house's choice now."""
    ours = {name: value for name, value in changes.items()
            if name in CAREFUL and type(value) is type(CAREFUL[name])}
    for name in changes:
        _running.pop(name, None)
        _unsure.discard(name)
    if not ours:
        return
    memory = _load()
    values = dict(memory["settings"]) if memory else {}
    values.update(ours)
    _save(values, True)


def problem(env_file: Path) -> str | None:
    """The plain sentence while this process runs on a remembered or careful
    value the file still can't give, else None."""
    if not _running:
        return None
    kind, content = _read_file(Path(env_file))
    out = {how: [LABELS[n] for n, h in _running.items()
                 if h == how and not (kind == "read" and _line(content, n))]
           for how in (REMEMBERED, CAREFUL_ONE)}
    parts = []
    if out[REMEMBERED]:
        parts.append(f"the last values it remembers for {', '.join(out[REMEMBERED])}")
    if out[CAREFUL_ONE]:
        parts.append(f"the careful ones for {', '.join(out[CAREFUL_ONE])}")
    if not parts:
        return None
    return (f"Domovoi couldn't read some of its settings file, so it is using {' and '.join(parts)}. "
            "Fix domovoi/.env, or save them again in Settings, then restart Domovoi.")


__all__ = ["CAREFUL", "CAREFUL_ONE", "LABELS", "REMEMBERED", "apply", "forget", "needs_database", "path",
           "problem", "remember", "resolve", "written"]
