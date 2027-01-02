"""A forgotten admin password, reset with a one-time code (1.6.2).

The old password keeps working until the new one is typed, and the house is
never unclaimed in between: phones, rooms and the household token stay as
they were. A code is *armed* (only its SHA-256 is stored, in
``~/.domovoi/admin-reset.json``), lasts :data:`TTL_SEC`, is good once, and
dies after :data:`TRIES` wrong guesses.

Who armed it decides who may finish it (``source``, kept in the file):

* :data:`SOURCE_PC`: armed from Windows (the tray, through DomovoiHost,
  ``python -m domovoi.admin_reset arm``), or by ``--reset-admin`` inside a
  Windows install's Linux system. Finished only from a browser on that PC.
* :data:`SOURCE_SERVER`: armed by ``--reset-admin`` on a Linux (or by-hand)
  server, which may have no screen. Finished from the home network.

The two gates are :func:`web.backend.api.auth.reset_caller_ok`; the web
never arms a code. Wrong guesses are counted here, not in the sign-in
backoff. Nothing here logs a code, a hash or a password.

A finished reset is recorded for good (``admin-reset-notice.json``: when,
which gate, and whether the tray or a command armed it) and put up as a notice to signed-in admins for
:data:`NOTICE_DAYS` days, or until one of them dismisses it. Nothing removes
a record. The file stays with this machine (not in backups), so restoring an
older backup can't rewrite it.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import secrets
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from sqlalchemy import text

from domovoi import admin_auth
from domovoi.satellite_setup import ALPHABET, CODE_LEN, display_code, normalize_code

try:  # POSIX only; the in-process lock covers a Windows developer host.
    import fcntl
except ImportError:  # pragma: no cover — Windows
    fcntl = None  # type: ignore[assignment]

log = logging.getLogger(__name__)

FILE_NAME = "admin-reset.json"
LOCK_NAME = "admin-reset.lock"
NOTICE_NAME = "admin-reset-notice.json"

TTL_SEC = 15 * 60
TRIES = 5
#: How far in the future a time stamp may be before it is a clock that jumped.
CLOCK_SLACK_SEC = 60
NOTICE_DAYS = 7

SOURCE_PC = "windows"
SOURCE_SERVER = "linux"
SOURCES = (SOURCE_PC, SOURCE_SERVER)
#: How the code was really armed, for the record (the gate is ``source``):
#: by the Windows tray, behind Windows' administrator prompt, or by a
#: ``--reset-admin`` command, which has no such prompt.
BY_TRAY = "tray"
BY_COMMAND = "command"
ARMED_BY = (BY_TRAY, BY_COMMAND)

_thread_lock = threading.Lock()


def generate_code() -> str:
    """60 random bits as the 12 characters a satellite setup code uses."""
    return "".join(secrets.choice(ALPHABET) for _ in range(CODE_LEN))


def code_sha256(normalized: str) -> str:
    return hashlib.sha256(normalized.encode("ascii")).hexdigest()


def is_code_hash(value: str) -> bool:
    return len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def _path(name: str) -> Path:
    return admin_auth.CONFIG_DIR / name


@contextmanager
def _locked() -> Iterator[None]:
    """One lock for everything that reads then writes these files, across
    the web process, the core's CLI and ``arm``. Held for file work only,
    never across an ``await``."""
    with _thread_lock:
        path = _path(LOCK_NAME)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)  # closing releases the lock


def _write_json(name: str, value: dict[str, Any]) -> None:
    """Whole or not at all. Raises OSError."""
    tmp = _path(f".{name}.{os.getpid()}.{secrets.token_hex(4)}")
    try:
        admin_auth.write_private_file(tmp, json.dumps(value) + "\n")
        os.replace(tmp, _path(name))
    finally:
        tmp.unlink(missing_ok=True)


def _read_json(name: str) -> dict[str, Any] | None:
    try:
        value = json.loads(_path(name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


# ─── the pending code ─────────────────────────────────────────────────────


def _pending_locked(now: float) -> dict[str, Any] | None:
    """The waiting code's record; one that is damaged, run out or stamped
    in the future is deleted."""
    path = _path(FILE_NAME)
    if not path.exists():
        return None
    rec = _read_json(FILE_NAME) or {}
    created, expires, tries = rec.get("created_at"), rec.get("expires_at"), rec.get("tries")
    good = (
        isinstance(rec.get("code_sha256"), str) and is_code_hash(rec["code_sha256"])
        and rec.get("source") in SOURCES and rec.get("by") in ARMED_BY
        and isinstance(created, (int, float)) and isinstance(expires, (int, float))
        and isinstance(tries, int) and 0 < tries <= TRIES
        and created <= now + CLOCK_SLACK_SEC
        and now < expires <= created + TTL_SEC
    )
    if not good:
        path.unlink(missing_ok=True)
        log.info("the admin password reset code ran out")
        return None
    return rec


def pending_source() -> str | None:
    """Who armed the code that is waiting, or None when none is."""
    if not _path(FILE_NAME).exists():
        return None
    try:
        with _locked():
            rec = _pending_locked(time.time())
    except OSError as e:
        log.warning("could not read the admin reset file: %s", type(e).__name__)
        return None
    return rec["source"] if rec else None


def write_code(code_hash: str, source: str, by: str) -> None:
    """Keep a new code (replacing any older one). Raises OSError."""
    if source not in SOURCES or by not in ARMED_BY or not is_code_hash(code_hash):
        raise ValueError("not a reset code record")
    now = time.time()
    with _locked():
        _write_json(FILE_NAME, {
            "code_sha256": code_hash, "source": source, "by": by,
            "created_at": now, "expires_at": now + TTL_SEC, "tries": TRIES,
        })


def house_folder_is_ours() -> bool:
    """Is the data folder here the running house's, and this user's? A
    command run as another user would leave a code where the dashboard never
    looks, or a lock file it can't open. Both boot hooks write the household
    token's file there, so a claimed house has it."""
    folder = admin_auth.CONFIG_DIR
    try:
        owner = folder.stat().st_uid
        if hasattr(os, "geteuid") and owner != os.geteuid():
            return False
        return admin_auth.device_token_path().is_file()
    except OSError:
        return False


async def arm(code_hash: str, source: str, by: str) -> str:
    """``armed``, or ``not_set_up`` when there is no admin password to
    reset (nothing is written). A database that does not answer raises:
    it is never ``not_set_up``."""
    async with admin_auth.session_scope() as s:
        claimed = await admin_auth.has_admin_auth(s)
    if not claimed:
        cancel("there is no admin password")
        return "not_set_up"
    write_code(code_hash, source, by)
    log.info("admin password reset: a code is waiting")
    return "armed"


def claim(typed: str, source: str) -> tuple[str, str]:
    """Judge a typed code against the waiting one armed by ``source``, and
    say who armed it (``""`` when nothing was judged):

    ``ok`` (the code is used up: exactly one caller gets this), ``wrong``
    (one of the tries is gone), ``malformed`` (no try used) or ``none``
    (nothing of that source is waiting; no try used). The try is written
    off BEFORE the code is compared, so a write that fails judges nothing.
    Raises OSError when the file can't be changed."""
    code = normalize_code(typed)
    if code is None:
        return "malformed", ""
    presented = code_sha256(code)
    with _locked():
        rec = _pending_locked(time.time())
        if rec is None or rec["source"] != source:
            return "none", ""
        left = rec["tries"] - 1
        if left > 0:
            _write_json(FILE_NAME, {**rec, "tries": left})
        else:
            _path(FILE_NAME).unlink()
        if not hmac.compare_digest(presented, rec["code_sha256"]):
            return "wrong", rec["by"]
        _path(FILE_NAME).unlink(missing_ok=True)
    return "ok", rec["by"]


def cancel(why: str) -> None:
    """Drop a waiting code (setup, ``--reset-admin``, a password change, a
    sign-in). Never fails what called it."""
    try:
        with _locked():
            path = _path(FILE_NAME)
            if path.exists():
                path.unlink()
                log.info("admin password reset code dropped: %s", why)
    except OSError as e:
        log.warning("could not drop the admin reset code: %s", type(e).__name__)


async def replace_password(session: Any, password: str) -> bool:
    """The new password over the EXISTING row only; False when there is
    none (an unclaimed house is never claimed this way). ``created_at``
    stays: this is a password change, not a new claim."""
    row = (
        await session.execute(
            text(
                "UPDATE admin_auth SET password_hash = :h, updated_at = now() "
                "WHERE id = 1 RETURNING 1"
            ),
            {"h": admin_auth.hash_password(password)},
        )
    ).first()
    return row is not None


# ─── the record and the admins' notice ────────────────────────────────────


def _history_locked() -> list[dict[str, Any]]:
    """The records. A file that is there and can't be read raises OSError
    (never taken for an empty one, which a write would then keep)."""
    try:
        rec = json.loads(_path(NOTICE_NAME).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        rec = {}
    if not isinstance(rec, dict) or not isinstance(rec.get("resets", []), list):
        rec = {}
    return [
        r for r in rec.get("resets", [])
        if isinstance(r, dict) and isinstance(r.get("at"), str) and r.get("source") in SOURCES
        and r.get("by") in ARMED_BY
    ]


def _damaged(path: Path) -> bool:
    """Read, but not a record. Raises OSError when it can't be read."""
    try:
        rec = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return True
    return not (isinstance(rec, dict) and isinstance(rec.get("resets"), list))


def add_notice(source: str, by: str) -> str:
    """Record a reset, for good, and return its stamp. Written BEFORE the
    password: raises OSError, and then there is no reset. A record that
    can't be read is set aside, never written over."""
    at = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    with _locked():
        path = _path(NOTICE_NAME)
        if path.exists() and _damaged(path):
            os.replace(path, _path(f"{NOTICE_NAME}.damaged-{int(time.time())}"))
        _write_json(NOTICE_NAME, {"resets": _history_locked() + [{"at": at, "source": source, "by": by}]})
    return at


def remove_notice(at: str) -> None:
    """Take back the record of a reset that did not happen (its transaction
    rolled back). No route reaches this."""
    try:
        with _locked():
            _write_json(NOTICE_NAME, {"resets": [r for r in _history_locked() if r["at"] != at]})
    except OSError as e:
        log.warning("could not take back the reset record: %s", type(e).__name__)


def _recent(at: str, now: datetime) -> bool:
    try:
        when = datetime.fromisoformat(at)
    except ValueError:
        return False
    if when.tzinfo is None:
        return False
    return (now - when).total_seconds() < NOTICE_DAYS * 86400


def notice(now: datetime | None = None) -> dict[str, Any]:
    """What a signed-in admin is shown: every recorded reset (newest first),
    and the stamp of the one to put up as a notice (``show``; None when the
    newest is over :data:`NOTICE_DAYS` old or an admin dismissed it)."""
    with _locked():
        history = _history_locked()
    resets = [{"at": r["at"], "source": r["source"], "by": r["by"]} for r in reversed(history)]
    show = None
    if history and not history[-1].get("dismissed"):
        if _recent(history[-1]["at"], now or datetime.now(timezone.utc)):
            show = history[-1]["at"]
    return {"resets": resets, "show": show}


def dismiss(at: str) -> bool:
    """An admin has seen the notice of ``at``: it comes down for every admin.
    The record stays. False when there is no such reset."""
    with _locked():
        history = _history_locked()
        if not any(r["at"] == at for r in history):
            return False
        _write_json(NOTICE_NAME, {
            "resets": [{**r, "dismissed": True} if r["at"] == at else r for r in history],
        })
    return True


# ─── `python -m domovoi.admin_reset arm` (DomovoiHost) ────────────────────


def main(argv: list[str] | None = None) -> int:
    """``arm``: the code's SHA-256 on stdin; one word on stdout (``armed``,
    ``not_set_up`` or ``error``). A module of its own because an older
    ``domovoi.main`` ignores an unknown flag and would start a second core."""
    args = sys.argv[1:] if argv is None else argv
    if args != ["arm"]:
        print("usage: python -m domovoi.admin_reset arm", file=sys.stderr)
        return 2
    code_hash = sys.stdin.readline(200).strip()
    if not is_code_hash(code_hash):
        print("error")
        return 1
    try:
        # DomovoiHost's only way in.
        result = asyncio.run(arm(code_hash, SOURCE_PC, BY_TRAY))
    except Exception as e:  # noqa: BLE001 — any failure is "error", never not_set_up
        print(f"admin reset: {type(e).__name__}", file=sys.stderr)
        print("error")
        return 1
    print(result)
    return 0


__all__ = ["arm", "claim", "cancel", "display_code", "generate_code", "code_sha256"]


if __name__ == "__main__":
    raise SystemExit(main())
