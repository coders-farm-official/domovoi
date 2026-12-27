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
* it can't be read: the remembered value, and with none the careful one;
* its line is gone and what it said was stricter than the default: the
  remembered value. A removed line can't be told from a file that was lost
  and written again (by a save, the update's repair or an installer), so
  going back to a more open setting takes saying so: in Settings, or with a
  line in the file.

A file that is missing or empty, with nothing remembered, may be a new house
or a lost file. The core tells them apart once the database answers
(:func:`resolve`): a house with an admin account is set up, and takes the
careful values; one without is new, and takes the defaults.

Standard library, and ``dotenv``'s parser only when a file is read.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import stat
import tempfile
import threading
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
#: Choices from the most open to the strictest; the on/off ones are stricter off.
_STRICTER = {"dropin_accept_mode": ("auto", "confirm", "ring"),
             "home_problems_visibility": ("everyone", "summary", "admins")}

#: The switches read live (domovoi/settings_file.py), remembered as written.
SWITCHES = ("AI_FEATURES", "INTERNET_ACCESS", "LOOKUP_ALWAYS_ALLOW")

#: What each is on a set-up house with nothing to go by.
CAREFUL_SWITCHES = {"AI_FEATURES": "false", "INTERNET_ACCESS": "never", "LOOKUP_ALWAYS_ALLOW": "false"}
_MAX_SWITCH_CHARS = 40

REMEMBERED = "remembered"
CAREFUL_ONE = "careful"

#: This process: name -> REMEMBERED or CAREFUL_ONE.
_running: dict[str, str] = {}
#: Names the file gave at this start, which may be remembered.
_read_ok: set[str] = set()
#: No file, or an empty one, and nothing remembered: new house, or lost file?
_unsure: set[str] = set()
_had_file = False
#: Careful values on a house known to be set up: kept like a choice, so that
#: a save of one setting doesn't reopen the others at the next start.
_stick: set[str] = set()
#: Names that have a line of their own in the file, at this start.
_lines: set[str] = set()
_env_file: Path | None = None
_writing = threading.Lock()


def forget() -> None:
    """Start over (tests)."""
    global _had_file, _env_file
    _running.clear()
    _read_ok.clear()
    _unsure.clear()
    _lines.clear()
    _stick.clear()
    _had_file = False
    _env_file = None


def path(env_file: Path | None = None) -> Path:
    """The copy of the install whose settings file is ``env_file``: one per
    install, so a second checkout under the same account keeps its own."""
    from domovoi import config_env_writer, off_switches

    env_file = env_file or _env_file or config_env_writer._ENV_FILE
    name = f"remembered-settings-{hashlib.sha256(str(env_file).encode('utf-8', 'replace')).hexdigest()[:8]}.json"
    override = os.environ.get("DOMOVOI_REMEMBERED_DIR")
    if override:
        return Path(override) / name
    return off_switches._home() / ".domovoi" / name


def _valid(name: str, value: object) -> bool:
    if name not in CAREFUL or type(value) is not type(CAREFUL[name]):
        return False
    return name not in _STRICTER or value in _STRICTER[name]


def _load(env_file: Path | None = None) -> dict[str, Any] | None:
    """The copy, or None: missing, not a small regular file of this user's, or
    not what :func:`_save` writes."""
    try:
        where = path(env_file)
        st = os.lstat(where)
        if not stat.S_ISREG(st.st_mode) or st.st_size > 8192:
            return None
        if hasattr(os, "geteuid") and st.st_uid != os.geteuid():
            return None
        data = json.loads(where.read_bytes())
        values = data["settings"]
        if not isinstance(values, dict):
            return None
        kept = {n: v for n, v in values.items() if _valid(n, v)}
        lines = {n for n in data.get("lines", []) if isinstance(n, str) and n in CAREFUL}
        switches = {n: v for n, v in data.get("switches", {}).items()
                    if n in SWITCHES and (v is None or isinstance(v, str))}
        return {"had_file": bool(data.get("had_file")), "settings": kept, "lines": lines, "switches": switches}
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return None


def had_file(env_file: Path) -> bool:
    """Whether this house is remembered to have had a settings file."""
    memory = _load(env_file)
    return bool(memory and memory["had_file"])


def switch(env_file: Path, name: str) -> tuple[bool, str | None]:
    """(whether the live switch ``name`` is remembered, its value: None for a
    file that had no line for it)."""
    memory = _load(env_file) if name in SWITCHES else None
    if not memory or name not in memory["switches"]:
        return False, None
    return True, memory["switches"][name]


def rank(name: str, value: str | None) -> int:
    """How much stricter than its default a live switch's value is."""
    if value is None:
        return 0
    if name == "INTERNET_ACCESS":
        from domovoi import egress

        return {"never": 2, "sometimes": 1}.get(egress.normalize_policy(value), 0)
    return int(value.strip().lower() in ("0", "false", "no", "off", "disabled", "n", "f", "never"))


def stricter(name: str, value: str | None) -> bool:
    """Whether a live switch's value is stricter than its default."""
    return rank(name, value) > 0


def tighten(env_file: Path, name: str, value: str | None) -> None:
    """A read gave a stricter answer than the remembered one (a hand edit):
    it is remembered at once, so a file damaged next can't undo it. Only ever
    stricter; a looser hand edit is remembered at the next start."""
    if name not in SWITCHES or rank(name, value) == 0:
        return
    known, kept = switch(env_file, name)
    if not known or rank(name, value) > rank(name, kept):
        _update({}, lines=set(), switches={name: value[:_MAX_SWITCH_CHARS]}, env_file=env_file)


def _save(values: Mapping[str, Any], had_file: bool, lines: set[str],
          switches: Mapping[str, str | None], env_file: Path | None = None) -> None:
    where = path(env_file)
    tmp = None
    try:
        where.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(where.parent), prefix=".remembered.", suffix=".tmp")  # 0600
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump({"had_file": had_file, "lines": sorted(lines), "settings": dict(values),
                       "switches": dict(switches)}, fh, sort_keys=True)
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
    if "\0" in content:  # what a power cut leaves behind
        return "unreadable", ""
    return ("read", content) if content.strip() else ("nothing", "")


def _line(content: str, name: str) -> tuple[bool, bool]:
    """(whether ``name`` can be read from the file's ``content``, whether it
    has a line there)."""
    from dotenv import dotenv_values
    from dotenv.parser import parse_stream

    key = name.upper()
    found, bare = None, False
    for env_key, value in dotenv_values(stream=io.StringIO(content)).items():
        if env_key.upper() == key:
            found, bare = value if value is not None else found, value is None
    if found is None:
        broken = bare or any(line.error and key in line.original.string.upper()
                             for line in parse_stream(io.StringIO(content)))
        return not broken, False
    return name not in _CHOICES or found.strip().lower() in _CHOICES[name], True


def _stricter_than_default(settings: Any, name: str, value: object) -> bool:
    default = type(settings).model_fields[name].default
    if value == default:
        return False
    order = _STRICTER.get(name)
    if order:
        return order.index(str(value)) > order.index(str(default))
    return value is CAREFUL[name]


def _in_environment(name: str) -> bool:
    return any(key.upper() == name.upper() for key in os.environ)


def apply(settings: Any, env_file: Path) -> None:
    """At a process's start, right after ``settings`` is built: put the
    remembered or careful value wherever the file couldn't be read. Writes
    nothing."""
    global _had_file, _env_file
    forget()
    _env_file = Path(env_file)
    kind, content = _read_file(_env_file)
    memory = _load()
    _had_file = kind != "nothing" or bool(memory and memory["had_file"])
    for name, careful in CAREFUL.items():
        if _in_environment(name):
            continue
        if kind == "read":
            readable, has_line = _line(content, name)
            if readable:
                gone = (not has_line and memory is not None and name in memory["lines"]
                        and name in memory["settings"]
                        and _stricter_than_default(settings, name, memory["settings"][name]))
                if gone:
                    setattr(settings, name, memory["settings"][name])
                    _running[name] = REMEMBERED
                else:
                    _read_ok.add(name)
                    if has_line:
                        _lines.add(name)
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
    return bool(_unsure) or CAREFUL_ONE in _running.values() or bool(_unreadable_switches())


def resolve(settings: Any, *, set_up: bool | None, keep: bool = True) -> None:
    """The core, once the database answers (``set_up`` None: it didn't, which
    counts as set up): settle what :func:`apply` couldn't, then remember what
    was read."""
    # A house configured wholly by its environment has no file to lose.
    lost = set_up is not False and not _in_environment("database_url")
    if _unsure and lost:
        _mark_lost()
    for name in sorted(_unsure):
        if lost:
            setattr(settings, name, CAREFUL[name])
            _running[name] = CAREFUL_ONE
        else:
            _read_ok.add(name)
    _unsure.clear()
    # Only a database that said so makes a careful value stick.
    if set_up is True:
        _stick.update(name for name, how in _running.items() if how == CAREFUL_ONE)
    if set_up is False:
        # A new house has made no choice to keep.
        for name, how in list(_running.items()):
            if how == CAREFUL_ONE:
                setattr(settings, name, type(settings).model_fields[name].default)
                del _running[name]
    if keep:  # the core's to write
        remember(settings)
        # None: the database wasn't asked (or didn't answer), which counts as
        # set up for a house that has had the file.
        if set_up is True or (set_up is None and _had_file):
            _keep_unreadable_switches()


def _mark_lost() -> None:
    """A set-up house's file is missing or empty: the live switches must not
    read it as a new house's, nor keep what they read before this was known."""
    from domovoi import ai_features, egress, live_env, settings_file

    settings_file.mark_lost(_env_file)
    ai_features._cache = None
    egress._cache = None
    live_env._cache.clear()


def _switches_read() -> dict[str, str | None]:
    """The live switches as the file gives them now."""
    from domovoi import config_env_writer, settings_file

    env_file = _env_file or config_env_writer._ENV_FILE
    out = {}
    for name in SWITCHES:
        if not _in_environment(name):
            state, found = settings_file.value(env_file, name)
            if state == settings_file.READ:
                out[name] = found if found is None else found[:_MAX_SWITCH_CHARS]
    return out


def _unreadable_switches() -> dict[str, str]:
    """The live switches that can't be read and aren't in the copy, each with
    its careful value."""
    from domovoi import config_env_writer, settings_file

    env_file = _env_file or config_env_writer._ENV_FILE
    return {name: CAREFUL_SWITCHES[name] for name in SWITCHES
            if not _in_environment(name) and settings_file.value(env_file, name)[0] == settings_file.NEVER}


def _keep_unreadable_switches() -> None:
    """A set-up house: such a switch is kept as the careful one, so a save
    that makes the file readable again doesn't reopen it."""
    never = _unreadable_switches()
    if never:
        _update({}, lines=set(), switches=never, env_file=_env_file)


def remember(settings: Any) -> None:
    """Keep the values that were really read, and a set-up house's careful
    ones."""
    read = _switches_read()
    # A switch with nothing in a file that isn't there says nothing to keep.
    if not _read_ok and not _stick and not any(v is not None for v in read.values()):
        return
    with _writing:
        memory = _load()
        values = dict(memory["settings"]) if memory else {}
        values.update({name: getattr(settings, name) for name in _read_ok if _valid(name, getattr(settings, name))})
        lines = (memory["lines"] - _read_ok if memory else set()) | _lines
        for name in _stick & set(_running):
            values.setdefault(name, CAREFUL[name])
            lines.add(name)
        # Kept careful values count as a file: else the next start without one
        # reads them as a house that never had it.
        # On a set-up house that lost its file, what was never remembered is
        # the careful one, so a save that makes the file again reopens nothing.
        switches = {**(CAREFUL_SWITCHES if _stick else {}), **(memory["switches"] if memory else {}), **read}
        _save(values, _had_file or bool(_stick), lines, switches)


def damaged(env_file: Path) -> None:
    """``env_file`` was found damaged and is about to be rewritten without the
    damage, after which a line it lost looks like one it never had. Whatever
    isn't remembered is remembered as the careful value, so a lost line reads
    as that (a line that survived is still what counts)."""
    memory = _load(env_file)
    values = memory["settings"] if memory else {}
    switches = memory["switches"] if memory else {}
    ours = {name: careful for name, careful in CAREFUL.items() if name not in values}
    _update(ours, lines=set(ours),
            switches={name: v for name, v in CAREFUL_SWITCHES.items() if name not in switches},
            env_file=env_file)


def written(changes: Mapping[str, Any]) -> None:
    """``.env`` just took ``changes``: they are the house's choice now. The
    save may have made the file again, so what still runs careful is kept too,
    or the next start would open it."""
    ours = {name: value for name, value in changes.items() if _valid(name, value)}
    switches = {name.upper(): str(value).strip().lower()[:_MAX_SWITCH_CHARS] for name, value in changes.items()
                if name.upper() in SWITCHES}
    careful = {name for name, how in _running.items() if how == CAREFUL_ONE and name not in changes}
    if careful:
        memory = _load()
        _update({name: CAREFUL[name] for name in careful}, lines=careful,
                switches={n: v for n, v in CAREFUL_SWITCHES.items()
                          if not memory or n not in memory["switches"]})
    for name in changes:
        _running.pop(name, None)
        _unsure.discard(name)
    if ours or switches:
        _update(ours, lines=set(ours), switches=switches)


def held(name: str, value: object) -> None:
    """An off switch held because ``.env`` couldn't take it (off_switches):
    the house's choice all the same."""
    if _valid(name, value):
        _update({name: value}, lines=set())
    elif name.upper() in SWITCHES:
        _update({}, lines=set(), switches={name.upper(): str(value).strip().lower()})


def _update(ours: Mapping[str, Any], *, lines: set[str],
            switches: Mapping[str, str | None] | None = None, env_file: Path | None = None) -> None:
    with _writing:
        memory = _load(env_file)
        values = dict(memory["settings"]) if memory else {}
        values.update(ours)
        _save(values, True if lines or switches or memory is None else memory["had_file"],
              (memory["lines"] if memory else set()) | lines,
              {**(memory["switches"] if memory else {}), **(switches or {})}, env_file)


def problem(env_file: Path) -> str | None:
    """The plain sentence while this process runs on a remembered or careful
    value (until it is saved again, or a restart reads it), else None."""
    if not _running:
        return None
    out = {how: [LABELS[n] for n, h in list(_running.items()) if h == how]
           for how in (REMEMBERED, CAREFUL_ONE)}
    parts = []
    if out[REMEMBERED]:
        parts.append(f"the last values it remembers for {', '.join(out[REMEMBERED])}")
    if out[CAREFUL_ONE]:
        parts.append(f"the careful ones for {', '.join(out[CAREFUL_ONE])}")
    if not parts:
        return None
    return (f"Domovoi couldn't read some of its settings from domovoi/.env, or their lines are gone, so it is "
            f"using {' and '.join(parts)}. Save them in Settings, or add their lines to domovoi/.env and "
            "restart Domovoi.")


__all__ = ["CAREFUL", "CAREFUL_ONE", "CAREFUL_SWITCHES", "LABELS", "REMEMBERED", "SWITCHES", "apply", "damaged",
           "forget", "had_file", "held", "needs_database", "path", "problem", "rank", "remember", "resolve", "stricter",
           "switch", "tighten", "written"]
