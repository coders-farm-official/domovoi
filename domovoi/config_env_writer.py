"""Atomic merge-writer for ``domovoi/.env``.

The web settings editor persists changes here so they survive a restart.
``.env`` is the source of truth (pydantic-settings loads it at startup);
in a stock install the file usually does NOT exist yet, so the writer
creates it on first save.

Contract:
  * Comment, blank, and unrecognized lines are preserved VERBATIM — we
    never clobber operator notes or env-only secrets we don't manage.
  * Only the ``KEY=...`` lines whose key matches a change are rewritten,
    in place. Keys not already present are appended in a labeled block.
  * The write is atomic (temp file, ``fsync``, ``os.replace``) so a crash
    mid-write can't leave a half-written ``.env`` that breaks the next boot.
    It is also the commit point of a save: a caller applies a value live
    only after this returns.
  * A value is written so that it reads back exactly (:func:`_format_value`).

Who reads these files. ``domovoi/.env``: python-dotenv (pydantic-settings,
and every reader here), Docker Compose (``${...}`` substitution in
``docker-compose.yml``; it parses every line, so no line may be one it
rejects), and two line readers for keys the dashboard doesn't take free
text for (``scripts/linux/db-diagnostics.sh``; the fallback in
``apply-update.sh``); ``env_bootstrap.env_values`` (quotes stripped,
nothing unescaped) for provision.sh's managed keys. A plugin's
``<slug>.env``: python-dotenv only.

Note on precedence: pydantic-settings reads a real OS environment variable
AHEAD of the ``.env`` file. If a field is also exported in the process
environment, the ``.env`` value written here is shadowed until that export
is removed. Live edits still take effect immediately (we mutate the
``settings`` singleton); only the across-restart persistence is affected.
"""

from __future__ import annotations

import os
import re
import threading
import tempfile
from collections.abc import Iterable, Mapping
from datetime import date, datetime
from pathlib import Path

_ENV_FILE = Path(__file__).resolve().parent / ".env"


# Letters, digits and punctuation that no reader of the file treats
# specially, unquoted.
_BARE = re.compile(r"[\w./:,@%+=-]+")


def _format_value(value: object) -> str:
    """Render a Python value as a .env right-hand side that python-dotenv
    reads back exactly, and that Compose parses.

    * nothing special in it: bare;
    * a ``$``, a backtick or a backslash at the end: single-quoted, where
      Compose and a shell take every character as it is. python-dotenv
      still expands ``${...}`` there, so ``${`` is written ``${:-$}{`` (the
      variable with no name, which is unset, so its default: a ``$``);
    * anything else: double-quoted, with ``\\`` and ``"`` escaped.

    Compose reads ``${`` and an end backslash back as the escapes above,
    not the value: it substitutes only keys the dashboard can't set.

    A closing quote never follows a backslash: python-dotenv then reads on
    into the lines below, to the next quote in the file. Backslashes at the
    end are written as that same default, ``${:-\\}``. A single-quoted ``'``
    is ``\'``: python-dotenv and Compose read it, but a shell that sources
    the file ends the string there and would run what follows. Nothing may
    ``source`` it (domovoi/tests/test_env_never_sourced.py)."""
    if isinstance(value, bool):
        return "true" if value else "false"
    s = str(value)
    if _BARE.fullmatch(s):
        return s
    if "$" not in s and "`" not in s and not s.endswith("\\"):
        return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'
    head = s.rstrip("\\")
    tail = "\\\\" * (len(s) - len(head))
    # A lone backslash is literal between single quotes; a pair, and one
    # before a quote, are not.
    if "\\\\" in head or "\\'" in head:
        head = head.replace("\\", "\\\\")
    head = head.replace("'", "\\'").replace("${", "${:-$}{")
    return "'" + head + ("${:-" + tail + "}" if tail else "") + "'"


def next_boot_value(name: str, current: object, env_path: Path | None = None) -> object:
    """The value a restart-tier setting will have after the next restart.

    The live ``settings`` singleton still holds the boot-time value of a
    restart-tier field after a save (it is only persisted, not applied),
    so a check that has to agree with a PENDING change reads it the way
    the next boot will: a real environment variable first (it shadows
    ``.env``, see the module docstring), then the ``.env`` line, and
    ``current`` when neither sets it."""
    key = name.upper()
    for env_key, value in os.environ.items():
        if env_key.upper() == key:
            return value
    path = env_path or _ENV_FILE
    try:
        from dotenv import dotenv_values

        for env_key, value in dotenv_values(path).items():
            if env_key.upper() == key and value is not None:
                return value
    except (OSError, ValueError):  # unreadable, or not UTF-8
        pass
    return current


def control_character(value: object) -> str | None:
    """The first control character in ``value``'s text (a newline, a tab, a
    NUL ...), shown escaped, or None. A .env value never holds one: the
    core's python-dotenv reads a quoted newline as part of the value, but
    every line-based reader (scripts/linux/apply-update.sh, provision.sh,
    by hand with grep) sees the text after it as a line of its own, so a
    value could smuggle a second setting past the core (review of
    2026-10-13: a bot name carrying a WAKE_TRAINER_IMAGE line, which root's
    update reads).

    Security review round 7 (R7-ROUTE-10): every character any line
    reader may break a line on is refused too, not only the ASCII ones:
    the C1 controls (U+0080 to U+009F, NEL among them) and the Unicode
    line and paragraph separators (U+2028, U+2029), which Python's own
    ``str.splitlines()`` splits on. A value carrying U+2028 used to be
    saved as one line and split into two by the next save's re-read."""
    if isinstance(value, bool) or value is None:
        return None
    for ch in str(value):
        o = ord(ch)
        if o < 32 or 127 <= o <= 159 or ch in _LINE_SEPARATORS:
            return repr(ch)
    return None


# What ``str.splitlines()`` breaks a line on beyond the ASCII and C1
# controls refused above (https://docs.python.org/3/library/stdtypes.html#str.splitlines).
_LINE_SEPARATORS = frozenset("\u2028\u2029")


def _env_lines(text: str) -> list[str]:
    """The file's lines, split on ``"\\n"`` ONLY (a ``"\\r"`` before it is
    dropped, so a CRLF file reads the same) — never ``str.splitlines()``,
    which also splits on U+0085, U+2028, U+2029 and others that no other
    reader of the file treats as line ends (R7-ROUTE-10)."""
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return [ln[:-1] if ln.endswith("\r") else ln for ln in lines]


class _SettingsLock:
    """Held across each read-merge-replace of the settings file, and by a
    caller whose new value is worked out from the old one. Threads take it in
    turn, and so do processes: provision.sh writes the file while the core may
    be running, so on Linux the file's folder is locked too (no lock file to
    leave behind)."""

    def __init__(self) -> None:
        self._threads = threading.RLock()
        self._depth = 0
        self._folder: int | None = None

    def __enter__(self) -> None:
        self._threads.acquire()
        self._depth += 1
        if self._depth > 1:
            return
        try:
            import fcntl

            self._folder = os.open(str(_ENV_FILE.parent), os.O_RDONLY)
            fcntl.flock(self._folder, fcntl.LOCK_EX)
        except (ImportError, OSError):
            self._close()  # Windows, or no such folder yet: threads only

    def _close(self) -> None:
        if self._folder is not None:
            os.close(self._folder)  # closing releases the lock
            self._folder = None

    def __exit__(self, *exc: object) -> None:
        self._depth -= 1
        if self._depth == 0:
            self._close()
        self._threads.release()


LOCK = _SettingsLock()


def write_env_values(
    changes: dict[str, object], env_path: Path | None = None
) -> None:
    """Merge ``changes`` (Settings field name → value) into the .env file,
    creating it if absent. See module docstring for the contract. Raises
    ``ValueError`` (and writes nothing) when a value holds a control
    character (:func:`control_character`)."""
    if not changes:
        return
    for k, v in changes.items():
        bad = control_character(v)
        if bad is not None:
            raise ValueError(f"{k}: a .env value can't hold a control character ({bad})")
    with LOCK:  # read, merge and replace as one step
        path = env_path or _ENV_FILE
        pending = {k.upper(): _format_value(v) for k, v in changes.items()}

        existing: list[str] = []
        if path.exists():
            # newline="" keeps the file's own bytes: no universal-newline
            # translation of a lone "\r" (R7-ROUTE-10).
            with open(path, encoding="utf-8", newline="") as fh:
                # Zero bytes (a power cut's) are dropped: kept, the file would
                # stay unreadable and this save would not apply.
                existing = _env_lines(_without_zeros(path, fh.read()))

        out: list[str] = []
        seen: set[str] = set()
        for line in existing:
            stripped = line.lstrip()
            if stripped and not stripped.startswith("#") and "=" in line:
                key = line.split("=", 1)[0].strip()
                up = key.upper()
                if up in pending:
                    out.append(f"{key}={pending[up]}")
                    seen.add(up)
                    continue
            out.append(line)

        appended = [up for up in pending if up not in seen]
        if appended:
            if out and out[-1].strip() != "":
                out.append("")
            out.append("# Written by the web settings editor.")
            out.extend(f"{up}={pending[up]}" for up in appended)

        content = "\n".join(out) + "\n"
        path.parent.mkdir(parents=True, exist_ok=True)
        _replace_file(path, content)
    _written(path, changes)


class DamagedNotKept(OSError):
    """The damaged file couldn't be copied, so it wasn't rewritten. The
    message is for the household (no server path in it)."""


DAMAGED_MARK = ".damaged-"


def damaged_copies(path: Path | None = None) -> list[Path]:
    """The copies kept of a damaged settings file, oldest first."""
    path = path or _ENV_FILE
    try:
        return sorted(p for p in path.parent.iterdir() if p.name.startswith(path.name + DAMAGED_MARK))
    except OSError:
        return []


def _keep_damaged(path: Path) -> None:
    """Keep ``path`` exactly as found, beside it, readable by its owner only.
    Never over an earlier copy; one already holding these bytes is enough. The
    ``.env.`` name keeps it out of git, the Files page, kits and satellite
    downloads; backups never take the file."""
    try:
        data = path.read_bytes()
        for old in damaged_copies(path):
            if old.read_bytes() == data:
                return
        stamp = f"{path.name}{DAMAGED_MARK}{datetime.now():%Y%m%d-%H%M%S}"
        for n in range(100):
            copy = path.with_name(f"{stamp}-{n}" if n else stamp)
            try:
                fd = os.open(copy, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
            except FileExistsError:
                continue
            try:
                with os.fdopen(fd, "wb") as fh:
                    fh.write(data)
                    fh.flush()
                    os.fsync(fh.fileno())
            except BaseException:
                os.unlink(copy)  # half a copy is none
                raise
            _sync_dir(path.parent)
            return
        raise OSError("no free name for the copy")
    except OSError as e:
        raise DamagedNotKept(
            "domovoi/.env is damaged and a copy of it couldn't be kept, so nothing was changed. "
            "Make room on the disk or check the folder's permissions, then save again.") from e


def _without_zeros(path: Path, text: str) -> str:
    """``text`` minus the lines a power cut's zero bytes are in (what is left
    of such a line can't be trusted). The rewrite hides the damage,
    so it is recorded first (remembered_settings.damaged)."""
    if "\0" not in text:
        return text
    _keep_damaged(path)  # first: a line dropped here may hold a key or an address
    if path == _ENV_FILE:
        from domovoi import remembered_settings

        remembered_settings.damaged(path)
    return "\n".join(line for line in text.split("\n") if "\0" not in line)


def _written(path: Path, names: Iterable[str]) -> None:
    """The core's .env took ``names``: any unsaved off switch on them is over
    (domovoi/off_switches.py)."""
    if path == _ENV_FILE:
        from domovoi import off_switches, remembered_settings

        off_switches.env_written(names)
        if isinstance(names, Mapping):  # new values: the house's choice now
            remembered_settings.written(names)


def _replace_file(path: Path, content: str) -> None:
    """Put ``content`` at ``path``, all or nothing: written to a temp file,
    flushed to disk, then renamed over it. Raises with the old file intact."""
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".env.", suffix=".tmp")
    try:
        # newline="": write exactly "\n" on every platform (no "\r\n"
        # translation on Windows), the same bytes the re-read splits on.
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    _sync_dir(path.parent)


def _sync_dir(folder: Path) -> None:
    """Flush the rename itself. Best effort: the new file is already in
    place, and Windows can't open a folder for this."""
    try:
        fd = os.open(folder, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def env_file_keys(env_path: Path | None = None) -> set[str]:
    """The UPPER-cased keys of every uncommented ``KEY=...`` line in the
    ``.env`` (empty when the file is missing or unreadable). Together with
    the process environment this is what "set by hand" means for a
    setting whose default follows the internet answer: a dashboard save
    writes a line here, and "follow the answer again" comments it out."""
    path = env_path or _ENV_FILE
    try:
        with open(path, encoding="utf-8", newline="") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError):
        return set()
    keys: set[str] = set()
    for line in _env_lines(text):
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key = stripped.split("=", 1)[0].strip()
        if key.lower().startswith("export "):
            key = key[len("export "):].strip()
        if key:
            keys.add(key.upper())
    return keys


def remove_env_keys(names: Iterable[str], env_path: Path | None = None) -> list[str]:
    """COMMENT OUT — never delete — every uncommented ``KEY=...`` line whose
    key matches one of ``names`` (case-insensitively). Each becomes
    ``# KEY=value  (follows INTERNET_ACCESS since <YYYY-MM-DD>)``, so the
    old value stays visible to whoever reads the file and is one edit away
    from coming back. Same atomic temp-file + ``os.replace`` write as
    :func:`write_env_values`; the file's own line endings are kept.

    Returns the UPPER keys commented out. A missing file is a no-op that
    returns []."""
    wanted = {str(n).upper() for n in names if str(n).strip()}
    path = env_path or _ENV_FILE
    with LOCK:
        if not wanted or not path.exists():
            return []
        raw = _without_zeros(path, path.read_bytes().decode("utf-8"))
        # Split on "\n" only, each line keeping its own ending (R7-ROUTE-10).
        lines = [ln + "\n" for ln in raw.split("\n")]
        lines[-1] = lines[-1][:-1]
        if lines[-1] == "":
            lines.pop()
        stamp = date.today().isoformat()
        out: list[str] = []
        removed: list[str] = []
        for line in lines:
            body = line.rstrip("\r\n")
            ending = line[len(body):]
            stripped = body.lstrip()
            if stripped and not stripped.startswith("#") and "=" in stripped:
                key = stripped.split("=", 1)[0].strip()
                bare = key[len("export "):].strip() if key.lower().startswith("export ") else key
                if bare.upper() in wanted:
                    out.append(f"# {stripped}  (follows INTERNET_ACCESS since {stamp}){ending}")
                    if bare.upper() not in removed:
                        removed.append(bare.upper())
                    continue
            out.append(line)
        if not removed:
            return []
        _replace_file(path, "".join(out))
    _written(path, removed)
    return removed


def get_value(name: str, env_path: Path | None = None) -> str | None:
    """``name``'s value as the core reads it from the .env (python-dotenv:
    quotes and escapes undone, the last line for a key wins), or None."""
    from dotenv import dotenv_values

    key = name.upper()
    found = None
    for env_key, value in dotenv_values(env_path or _ENV_FILE).items():
        if env_key.upper() == key and value is not None:
            found = value
    return found


def main(argv: list[str] | None = None) -> int:
    """``python -m domovoi.config_env_writer --get KEY``: print KEY's value
    as the core reads it from domovoi/.env (nothing when it isn't set), so
    a shell script (scripts/linux/apply-update.sh) never reads the file
    differently from the core. Exit 2 on a usage or read error."""
    import sys

    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2 or args[0] != "--get" or not args[1]:
        print("usage: python -m domovoi.config_env_writer --get KEY", file=sys.stderr)
        return 2
    try:
        value = get_value(args[1])
    except (OSError, ValueError) as e:
        print(f"config_env_writer: {e}", file=sys.stderr)
        return 2
    if value is not None:
        print(value)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
