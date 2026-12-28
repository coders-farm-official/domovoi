"""Off switches work when domovoi/.env can't be written.

A settings save normally applies nothing unless ``.env`` took it. The one
exception is a change toward off, safer or quieter (:func:`is_off`): it
applies at once, is **held**, and the admin is told it was not saved. The
core tries to save it again every :data:`RETRY_SEC`.

**What outlives a restart.** The core also writes what it holds to a small
record (:func:`record_paths`): in ``/run/domovoi`` (memory, so it survives a
restart of either service and works on a full disk), where the disk still
allows it beside ``.env`` and in the service user's ``~/.domovoi``, and in
the database (``household_settings`` key ``held_off``). At start the core
reads the newest file and the database, taking the stricter value of the two,
so a held switch stays off until it is saved. A record only ever turns things
off: known names, off values (and a file must be a small regular one owned by
this user). Each entry is stamped with its own ``.env`` line: one whose line
changed since is ignored. Every write of ``.env`` here ends the hold on what
it wrote (:func:`env_written`), and the records say so, so an older copy
elsewhere doesn't bring it back.

**Marks.** Each held setting also leaves an empty file (a full disk usually
still takes a name), removed only when the setting is saved or decided again.
A start that finds a mark and holds nothing for it says so until an admin
dismisses it (:func:`lost`).

Some settings are read from ``.env`` itself, partly by the web process (the
internet answer: :mod:`domovoi.egress`, also as the update unit's script
asks it; AI features: :mod:`domovoi.ai_features`; "always allow internet":
:mod:`domovoi.live_env`). Those readers ask :func:`held` first. The web
process learns what the core holds from its snapshot (:func:`replace`), and
until the first one is closed for what it gates itself
(:func:`fail_closed`).

Stdlib only at import time.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import stat
import tempfile
import uuid
from pathlib import Path
from typing import Any, Mapping

log = logging.getLogger(__name__)

#: On/off settings and the value that is the off (or quieter) one. Only
#: settings a save applies live: a restart-tier one changes nothing until a
#: restart reads ``.env`` anyway.
SAFE_BOOL: dict[str, bool] = {
    "ai_features": False,
    "calls_away_enabled": False,
    "dropin_enabled": False,
    "friend_houses_enabled": False,
    "guest_queue_editing": False,
    "library_cover_art_enabled": False,
    "lookup_always_allow": False,
    "lyrics_lrclib_enabled": False,
    "lyrics_search_enabled": False,
    "lyrics_write_lrc": False,
    "memory_extractor_enabled": False,
    "music_alias_fetch_enabled": False,
    "music_match_enabled": False,
    "music_popularity_enabled": False,
    "music_similar_artists_enabled": False,
    "news_auto_fetch": False,
    "ollama_cold_start_notice": False,
    "quiet_hours_enabled": True,  # quiet hours ON is the quieter one
    "room_calibration_auto": False,
    "satellite_adoption_enabled": False,
    "update_auto_check": False,
    "usb_stick_wifi": False,
    "wake_word_trainer_enabled": False,
}
#: Choices from the most open to the strictest: only a move to the right.
SAFER_ORDER: dict[str, tuple[str, ...]] = {
    "dropin_accept_mode": ("auto", "confirm", "ring"),
    "home_problems_visibility": ("everyone", "summary", "admins"),
}
# Cleared with the trainer (what it runs was removed): empty is the off one.
_CLEARED = "wake_word_train_command"
# The internet answer: only "never" is an off. "sometimes" is not.
_INTERNET = "internet_access"
#: What the web process gates by itself: closed from its start until the
#: core has said what it holds.
_WEB_GATES: dict[str, Any] = {
    _INTERNET: "never",
    "ai_features": False,
    "lookup_always_allow": False,
    "satellite_adoption_enabled": False,
}

#: In ``env`` of a record: .env couldn't be read (or the line is too long to
#: keep), so a later difference says nothing and the hold stays.
_UNKNOWN = 0
_MAX_ENV_CHARS = 200

#: What the dashboard says while it has not heard from the core since its
#: start: it holds back what it gates, without claiming the house chose off.
UNREACHED_REASON = "Domovoi can't reach the house right now, so this has to wait."
_DB_KEY = "held_off"
_DB_TIMEOUT_SEC = 5.0
_MARK = "held-unkept."

RETRY_SEC = 30.0
_MAX_BYTES = 4096
_RUN_DIR = "/run/domovoi"

# name -> the value held that .env doesn't have.
_HELD: dict[str, Any] = {}
# name -> the .env line's value when it was held (None: no line; _UNKNOWN).
_ENV_AT: dict[str, str | int | None] = {}
# Which change of _HELD this is, so the web can drop an older snapshot.
_EPOCH = uuid.uuid4().hex
_SEQ = 0
_seen: tuple[str, int] = ("", 0)  # the web: the newest version taken
_closed = False                   # the web: nothing heard from the core yet
_owner = False                    # the core: this process writes the record
_record_seq = 0
_kept = ""                        # "all", "restart" or "" (see kept())
_db_ok = False                    # the database holds the current record
_db_dirty = False                 # ...or has not been told of a change
_db_unread = False                # its copy hasn't been read since the start
_db_garbled = False               # its copy was there and made no sense
# Held once, decided since: an older copy that still has them is wrong.
_released: set[str] = set()
_settings: Any = None             # the core's, from load()
#: The core's: called with the names a late read of the database held.
on_late_hold: Any = None
_retry_task: "asyncio.Task[None] | None" = None


def _safe(name: str, value: object) -> bool:
    """Whether ``value`` is an off, safer or quieter value of ``name``."""
    if name in SAFE_BOOL:
        return value is SAFE_BOOL[name]
    if name == _INTERNET:
        return value == "never"
    if name == _CLEARED:
        return value == ""
    return isinstance(value, str) and value in SAFER_ORDER.get(name, ())[1:]


def is_off(name: str, old: object, new: object) -> bool:
    """Whether changing ``name`` from ``old`` (what its readers see now) to
    ``new`` only turns something off or makes the house safer or quieter.
    Asking again for a value already held counts too."""
    if name in _HELD and _HELD[name] == new:
        return True
    if not _safe(name, new) or old == new:
        return False
    order = SAFER_ORDER.get(name)
    if order:
        return old in order and order.index(str(new)) > order.index(str(old))
    return True


def words(name: str, value: object) -> str:
    """What the admin reads for a change that is live but not saved: what is
    true now first, then what a restart would do."""
    if name == _INTERNET:
        now, stays, back = "The internet is off now", "stays off", "comes back on"
    elif SAFE_BOOL.get(name) is True:
        now, stays, back = "On now", "stays on", "turns off again"
    elif name in SAFE_BOOL:
        now, stays, back = "Off now", "stays off", "comes back on"
    else:
        now, stays, back = "Changed now", "stays as chosen", "goes back"
    if kept() == "all":
        then = f"it {stays} through restarts"
    elif kept() == "restart":
        then = f"it {stays} if Domovoi restarts, but {back} if the computer restarts first"
    else:
        then = f"it {back} if Domovoi or the computer restarts first"
    return f"{now}. Not saved yet: Domovoi keeps trying, and {then}."


def held(name: str, default: Any = None) -> Any:
    """The unsaved off value of ``name``, else ``default``."""
    if _closed and name in _WEB_GATES:
        return _WEB_GATES[name]
    return _HELD.get(name, default)


def unreached() -> bool:
    """The web process has not heard from the core since it started."""
    return _closed


def chosen(name: str) -> Any:
    """What is held for ``name``, never the closed state's stand-in."""
    return _HELD.get(name)


def held_all() -> dict[str, Any]:
    return dict(_HELD)


def version() -> list[Any]:
    return [_EPOCH, _SEQ]


def _changed() -> None:
    global _SEQ, _db_ok, _db_dirty
    _SEQ += 1
    _db_ok, _db_dirty = False, True
    if _owner:
        write_record()


def _put(name: str, value: object) -> bool:
    if not _safe(name, value) or (name in _HELD and _HELD[name] == value):
        return False
    _HELD[name] = value
    if _owner:
        _released.discard(name)
        if name not in _ENV_AT:
            _ENV_AT[name] = _env_value(name)
        _mark(name, value)
    return True


def hold(name: str, value: object) -> None:
    if _put(name, value):
        from domovoi import remembered_settings

        remembered_settings.held(name, value)
        _changed()


def release(names: Any) -> None:
    """``names`` were saved (or decided anew): nothing is held for them."""
    names = list(names)
    gone = [name for name in names if name in _HELD]
    for name in gone:
        del _HELD[name]
        _ENV_AT.pop(name, None)
    # With the database's copy unread, it may hold what this process doesn't.
    decided = gone if not _db_unread else [name for name in names if name in _mark_names()]
    if _owner:
        _released.update(decided)
    if gone or (_owner and decided):
        _changed()
    if _owner:  # decided again: nothing to tell about these any more
        for name in names:
            _unmark(name)


def env_written(names: Any) -> None:
    """domovoi/.env was just written (domovoi/config_env_writer.py) with
    ``names``: they are saved, or decided anew, by whoever wrote them; what
    stays held is stamped with the file as it is now."""
    if not _owner:
        return
    release([str(name).lower() for name in names])
    if _HELD:
        _changed()


def _older(version_: object) -> bool:
    """Take note of ``version_`` (the core's ``[epoch, seq]``); True when it
    is older than one already taken."""
    global _seen
    if not (isinstance(version_, (list, tuple)) and len(version_) == 2
            and isinstance(version_[0], str) and type(version_[1]) is int):
        return False
    if version_[0] == _seen[0] and version_[1] < _seen[1]:
        return True
    _seen = (version_[0], version_[1])
    return False


def replace(values: object, version_: object = None) -> None:
    """The web process: hold what the core's snapshot says it holds. Only
    off values are taken, and never from a snapshot older than one seen."""
    global _closed
    if _older(version_):
        return
    _closed = False
    _HELD.clear()
    if isinstance(values, Mapping):
        for name, value in values.items():
            _put(str(name), value)


def note_answer(changes: Mapping[str, Any], answer: object) -> None:
    """The web process, straight after it forwarded a save: hold or let go
    as the core's ``answer`` says, without waiting for the next snapshot."""
    if not isinstance(answer, Mapping):
        return
    unsaved = answer.get("off_unsaved") or []
    saved = [*(answer.get("applied") or []), *(answer.get("followed") or [])]
    _older(answer.get("held_version"))
    release(name for name in saved if name not in unsaved)
    for name in unsaved:
        if name in SAFE_BOOL:
            hold(name, SAFE_BOOL[name])
        else:
            hold(name, "never" if name == _INTERNET else changes.get(name))


def fail_closed() -> None:
    """The web process, at its start: see :data:`_WEB_GATES`."""
    global _closed
    _closed = True


# ─── The record ───────────────────────────────────────────────────────────


def _home() -> Path:
    override = os.environ.get("DOMOVOI_HELD_OFF_HOME")
    if override:
        return Path(override)
    try:
        import pwd

        # The account's home, not $HOME: the update unit runs this through
        # runuser, whose environment may still name root's.
        return Path(pwd.getpwuid(os.geteuid()).pw_dir)
    except (ImportError, KeyError, AttributeError):
        return Path.home()


def record_paths() -> list[tuple[Path, bool]]:
    """``(file, survives a reboot)``. ``/run/domovoi`` only when systemd made
    it (``RuntimeDirectory=domovoi``, kept across service restarts)."""
    from domovoi import config_env_writer

    out: list[tuple[Path, bool]] = []
    run = Path(os.environ.get("DOMOVOI_HELD_OFF_RUN") or _RUN_DIR)
    if run.is_dir():
        out.append((run / "held-off.json", False))
    out.append((config_env_writer._ENV_FILE.parent / ".held-off.json", True))
    out.append((_home() / ".domovoi" / "held-off.json", True))
    return out


def _env_value(name: str) -> str | int | None:
    from domovoi import config_env_writer

    try:
        value = config_env_writer.get_value(name)
    except (OSError, ValueError):
        return _UNKNOWN
    return _UNKNOWN if value is not None and len(value) > _MAX_ENV_CHARS else value


def _decided_again(name: str, before: object) -> bool:
    """Whether ``name``'s .env line is known to differ from what it was when
    held: somebody has decided again."""
    now = _env_value(name)
    return before != _UNKNOWN and now != _UNKNOWN and now != before


def _parse(data: object) -> tuple[int, dict[str, Any], set[str]] | None:
    """``(seq, held, released)`` from a record's JSON, or None."""
    if not isinstance(data, dict):
        return None
    seq, entries, released = data.get("seq"), data.get("held"), data.get("released", [])
    if type(seq) is not int or not 0 <= seq < 2**62 - 2**20 or not isinstance(entries, dict):
        return None
    names = {n for n in released if isinstance(n, str)} if isinstance(released, list) else set()
    return seq, entries, names


def _read(path: Path) -> tuple[int, dict[str, Any], set[str]] | None:
    """One record file, or None: missing, not a small regular file of this
    user's, or not what :func:`write_record` writes."""
    try:
        st = os.lstat(path)
        if not stat.S_ISREG(st.st_mode) or st.st_size > _MAX_BYTES:
            return None
        if hasattr(os, "geteuid") and st.st_uid != os.geteuid():
            return None
        return _parse(json.loads(path.read_bytes()[:_MAX_BYTES]))
    except (OSError, ValueError, TypeError, RecursionError):
        return None


def _newest() -> tuple[int, dict[str, Any], set[str]]:
    found = [r for path, _ in record_paths() if (r := _read(path)) is not None]
    return max(found, key=lambda r: r[0]) if found else (0, {}, set())


def _still_wanted(entries: Mapping[str, Any]) -> dict[str, tuple[Any, str | int | None]]:
    out: dict[str, tuple[Any, str | int | None]] = {}
    for name, entry in entries.items():
        if not isinstance(entry, dict) or not _safe(str(name), entry.get("value")):
            continue
        before = entry.get("env")
        if not (before is None or isinstance(before, str)):
            before = _UNKNOWN
        if _decided_again(str(name), before):
            log.info("settings: %s changed in .env since it was held; the file decides", name)
            continue
        out[str(name)] = (entry["value"], before)
    return out


def recorded() -> dict[str, Any]:
    """What the newest record holds off; reads only."""
    return {name: value for name, (value, _) in _still_wanted(_newest()[1]).items()}


def _body(seq: int) -> str:
    return json.dumps({
        "seq": seq,
        "released": sorted(_released),
        "held": {n: {"value": v, "env": _ENV_AT.get(n)} for n, v in _HELD.items()},
    })


def write_record() -> None:
    """Put what is held into every place that takes it. An empty record is
    written over an existing one, so an older copy elsewhere never wins."""
    global _record_seq, _kept
    paths = record_paths()
    if not _HELD and not _released and not any(os.path.lexists(p) for p, _ in paths):
        _kept = ""
        return
    _record_seq = max(_record_seq, _newest()[0]) + 1
    body = _body(_record_seq).encode("utf-8")
    written: list[bool] = []
    if len(body) > _MAX_BYTES:  # couldn't be read back
        log.warning("held settings: too much to note down")
        paths = []
    for path, durable in paths:
        tmp = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".held.", suffix=".tmp")
            with os.fdopen(fd, "wb") as fh:
                fh.write(body)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
            written.append(durable)
        except OSError as e:
            log.debug("held settings: %s not written: %s", path.name, e)
            if tmp is not None:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
    _kept = "all" if any(written) else "restart" if written else ""


# ─── The database's copy ──────────────────────────────────────────────────


async def _db_run(sql: str, params: Mapping[str, Any]) -> Any:
    from sqlalchemy import text

    from domovoi.db import session

    async with session.session_scope() as s:
        result = await s.execute(text(sql), dict(params))
        return result.first() if sql.startswith("SELECT") else None


async def save_db() -> None:
    """The core: put what is held in the database too, when it changed. A
    database that doesn't answer is tried again at the next change or try."""
    global _db_ok, _db_dirty
    if not _owner:
        return
    if _db_unread:  # never write over a copy this process hasn't read
        await load_db(_settings)
        return
    if not _db_dirty:
        return
    seq = _SEQ
    try:
        if _HELD:
            await asyncio.wait_for(_db_run(
                "INSERT INTO household_settings (key, value) VALUES (:k, CAST(:v AS jsonb)) "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()",
                {"k": _DB_KEY, "v": _body(_record_seq)}), _DB_TIMEOUT_SEC)
        else:
            await asyncio.wait_for(
                _db_run("DELETE FROM household_settings WHERE key = :k", {"k": _DB_KEY}), _DB_TIMEOUT_SEC)
    except Exception as e:  # noqa: BLE001 - the files still have it
        log.debug("held settings: the database didn't take them: %s", e)
        return
    if seq == _SEQ:  # nothing changed while it was being written
        _db_ok, _db_dirty = bool(_HELD), False
        _released.clear()  # the database's copy is right again


def _stricter(name: str, value: object, than: object) -> bool:
    order = SAFER_ORDER.get(name)
    return bool(order) and value in order and than in order and order.index(str(value)) > order.index(str(than))


async def load_db(settings: Any) -> None:
    """The core, once the database answers: hold what its copy holds as well,
    and its value where it is the stricter one. A stale entry is dropped by
    its stamp, or because a file says it was decided since."""
    global _record_seq, _db_dirty, _db_unread, _db_garbled
    if not _owner:
        return
    try:
        row = await asyncio.wait_for(
            _db_run("SELECT value FROM household_settings WHERE key = :k", {"k": _DB_KEY}), _DB_TIMEOUT_SEC)
    except Exception as e:  # noqa: BLE001 - read again at the next try
        log.debug("held settings: the database's copy couldn't be read: %s", e)
        _db_unread = True
        return
    late, _db_unread = _db_unread, False
    parsed = None
    if row is not None:
        value = row[0]
        try:
            parsed = _parse(json.loads(value) if isinstance(value, str) else value)
        except (ValueError, TypeError, RecursionError):
            parsed = None
        if parsed is None:
            _db_garbled = True
            log.warning("held settings: the database's copy (household_settings %r) makes no sense "
                        "and is not used; it is written over", _DB_KEY)
    added: list[str] = []
    if parsed is not None:
        _record_seq = max(_record_seq, parsed[0])
        for name, (off, before) in _still_wanted(parsed[1]).items():
            if name in _released or (name in _HELD and not _stricter(name, off, _HELD[name])):
                continue
            _HELD[name] = off
            _ENV_AT.setdefault(name, before)
            _mark(name, off)
            setattr(settings, name, off)
            added.append(name)
        for name, entry in parsed[1].items():  # held once, dropped: say so
            if name not in _HELD and name not in _released and isinstance(entry, dict):
                _mark(str(name), entry.get("value"))
    if added:
        _changed()
    else:
        _db_dirty = row is not None or bool(_HELD)  # bring it up to date
    await save_db()
    if added and late and on_late_hold is not None:
        on_late_hold(added)


def copy_unreadable() -> bool:
    """The database's copy was there at this start and made no sense."""
    return _db_garbled


# ─── Marks ────────────────────────────────────────────────────────────────


def _mark_names() -> tuple[str, ...]:
    return (*SAFE_BOOL, *SAFER_ORDER, _INTERNET)


def _mark_values(name: str) -> tuple[str, ...]:
    """What a mark of ``name`` carries in its file name: a choice's value."""
    return SAFER_ORDER[name][1:] if name in SAFER_ORDER else ("",)


def _mark_paths(name: str, value: str) -> list[Path]:
    tail = name + (f".{value}" if value else "")
    return [path.parent / (("." if path.name.startswith(".") else "") + _MARK + tail)
            for path, durable in record_paths() if durable]


def _unmark(name: str) -> None:
    if name not in _mark_names():
        return
    for value in _mark_values(name):
        for path in _mark_paths(name, value):
            try:
                os.unlink(path)
            except OSError:
                pass


def _mark(name: str, value: object) -> None:
    if name not in _mark_names() or not _safe(name, value):
        return
    # A mark for a stricter value stays: that one isn't decided yet.
    if any(_stricter(name, other, value) and any(os.path.lexists(p) for p in _mark_paths(name, other))
           for other in _mark_values(name)):
        return
    _unmark(name)
    for path in _mark_paths(name, str(value) if name in SAFER_ORDER else ""):
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            os.close(os.open(path, os.O_WRONLY | os.O_CREAT | getattr(os, "O_NONBLOCK", 0), 0o600))
        except OSError:
            pass


def _looser(name: str, now: object, marked: str) -> bool:
    """Whether ``now`` is more open than the value the mark was left for."""
    order = SAFER_ORDER.get(name)
    if order is None:
        return not _safe(name, now)
    return now in order and order.index(str(now)) < order.index(marked)


def lost(settings: Any) -> list[str]:
    """Settings that are more open than they were once held at: back."""
    return sorted(
        name for name in _mark_names()
        if any(
            any(os.path.lexists(p) for p in _mark_paths(name, value))
            and _looser(name, getattr(settings, name, None), value)
            for value in _mark_values(name))
    )


def dismiss_lost(settings: Any) -> tuple[list[str], list[str]]:
    """``(put away, still there)``: a mark on a read-only disk stays."""
    names = lost(settings)
    for name in names:
        _unmark(name)
    left = lost(settings)
    return [n for n in names if n not in left], left


def is_owner() -> bool:
    """Whether this process is the one that saves and notes what is held (the
    core, after :func:`load`)."""
    return _owner


def adopt_record() -> dict[str, Any]:
    """A process that only reads (the dashboard, a one-off command): hold
    what the record says."""
    for name, value in recorded().items():
        _put(name, value)
    return held_all()


def how_long() -> str:
    """One sentence for the house check: what a restart does."""
    if kept() == "all":
        return "It stays that way through restarts."
    if kept() == "restart":
        return "It goes back if the computer restarts before the disk problem is fixed."
    return "It goes back at the next restart unless the disk problem is fixed."


def kept() -> str:
    """How long the last record lasts: ``all`` (a reboot too), ``restart``
    (the services, not the computer) or ``""`` (nothing was written)."""
    return "all" if _db_ok else _kept


def load(settings: Any) -> dict[str, Any]:
    """The core, at its start: hold again what the newest record holds, put
    it on ``settings``, and write the record from now on."""
    global _owner, _record_seq, _settings
    _owner, _settings = True, settings
    _record_seq, entries, released = _newest()
    _released.clear()
    _released.update(released)
    wanted = _still_wanted(entries)
    for name, (value, before) in wanted.items():
        _HELD[name] = value
        _ENV_AT[name] = before
        _mark(name, value)
        setattr(settings, name, value)
    # Held once, not any more: say so unless it is off all the same.
    for name in set(entries) - set(wanted):
        if isinstance(entries[name], dict):
            _mark(str(name), entries[name].get("value"))
    if entries:
        _changed()  # again in every place (/run is empty after a reboot)
    if _HELD:
        log.warning("settings: off but not saved to .env, held since before this start: %s",
                    ", ".join(sorted(_HELD)))
    return held_all()


# ─── Saving it ────────────────────────────────────────────────────────────


def save_held(settings: Any) -> bool:
    """One try at writing the held values. True when nothing is left to
    save. A setting changed since it was held is dropped, never written
    back over the newer value."""
    from domovoi import config_env_writer

    release([name for name, value in held_all().items()
             if getattr(settings, name, None) != value
             or (name in _ENV_AT and _decided_again(name, _ENV_AT[name]))])
    if not _HELD:
        return True
    if _db_unread:  # its copy may be stricter: read it before anything is written
        return False
    saving = held_all()
    try:
        config_env_writer.write_env_values(saving)
    except Exception as e:  # noqa: BLE001 - tried again later
        log.debug("settings: still not saved: %s", e)
        if _owner and kept() != "all":
            write_record()  # a place may take it now
        return False
    log.info("settings: saved now: %s", ", ".join(sorted(saving)))
    release(saving)
    return True


async def before_restart(settings: Any) -> None:
    """The core, ahead of any restart: save what is held, else note it in
    every place that takes it."""
    if _owner:
        await save_db()  # reads an unread copy first
        save_held(settings)
        await save_db()


async def _retry(lock: asyncio.Lock, settings: Any) -> None:
    while _HELD or _db_unread or (_owner and _db_dirty):
        await asyncio.sleep(RETRY_SEC)
        async with lock:
            await save_db()  # reads an unread copy first
            save_held(settings)
            await save_db()


def schedule_retry(lock: asyncio.Lock, settings: Any) -> None:
    """Keep trying to save the held values, under the config lock."""
    global _retry_task
    if not (_HELD or _db_unread or (_owner and _db_dirty)) or (_retry_task is not None and not _retry_task.done()
                     and _retry_task.get_loop() is asyncio.get_running_loop()):
        return
    _retry_task = asyncio.get_running_loop().create_task(
        _retry(lock, settings), name="settings-save-retry")


def stop_retry() -> None:
    """At shutdown: no background try outlives the app."""
    global _retry_task
    task, _retry_task = _retry_task, None
    if task is not None and not task.done():
        task.cancel()


# ─── Restarting ───────────────────────────────────────────────────────────


def labels(names: Any) -> str:
    """The settings' names as the dashboard shows them."""
    from domovoi.config_schema import FIELD_BY_NAME

    found = ["Internet" if n == _INTERNET else FIELD_BY_NAME[n].label
             for n in sorted(names) if n in FIELD_BY_NAME]
    return ", ".join(found)


def restart_refusal(mode: str, *, anyway: bool) -> tuple[str, bool] | None:
    """Why a restart may not go ahead while something is held, and whether
    "restart anyway" may override it; None to go ahead. ``mode`` is
    self_restart's: ``update`` runs the update unit, which can download."""
    if not _HELD:
        return None
    on_record = recorded()
    if mode == "update" and _HELD.get(_INTERNET) == "never" and on_record.get(_INTERNET) != "never":
        return ("Domovoi can't restart yet: “internet: No” isn't saved, and the update could download "
                "from the internet. Free up disk space first.", False)
    if anyway:
        return None
    lasts = _db_ok or all(on_record.get(n) == v for n, v in _HELD.items())
    then = ("They stay as they are through the restart." if lasts
            else "They will go back to how they were (switched-off things come back on).")
    return f"Not saved yet: {labels(_HELD)}. {then} The dashboard can restart anyway.", True
