"""Hand a document worker to the locked-down worker unit (DOC-2).

The workers that read hostile bytes (the document reader, the page drawers,
the Word converter) otherwise run as the service user, which can read the
house's settings and database password, its keys and files, reach Docker and
the network. Where ``domovoi-docworker.socket`` is installed
(scripts/linux/doc-sandbox.sh), each job instead goes to its own systemd
instance (:mod:`.serve`): a throwaway user, no network, the household's
folders hidden. The parent sends the bytes over the socket and gets the
result files back; the worker never opens a file of the house's.

Once the installer has seen real jobs go through the unit it leaves a
root-owned marker (:data:`REQUIRED_PATH`), and from then on a job the unit
can't take FAILS (:class:`SandboxDown`): a hostile document that breaks the
unit must not get the next one read without the lock. A restart from
Settings runs those jobs again, and takes the marker away if they no longer
work. Without the marker :func:`run` returns None and the caller runs the
worker itself, as before.

The unit's answers are not trusted: only the file names the caller expects
are written, each under a size limit.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import stat
import sys
import time
from pathlib import Path
from typing import Any, Mapping

log = logging.getLogger(__name__)

SOCKET_PATH = "/run/domovoi-docworker.sock"
#: Tests (and nothing else) point this somewhere else.
SOCKET_ENV = "DOMOVOI_DOCWORKER_SOCKET"
#: Written by doc-sandbox.sh once a job has been through the unit.
REQUIRED_PATH = "/etc/domovoi/doc-sandbox.required"
REQUIRED_ENV = "DOMOVOI_DOCWORKER_REQUIRED"  # with SOCKET_ENV: tests
#: How long the unit has to start and say it is locked down.
READY_TIMEOUT_SEC = 30.0
#: A file handed to a worker is never larger than this (each worker has its
#: own, lower, limit).
MAX_SEND_BYTES = 2 * 1024 ** 3
CHUNK = 1024 * 1024
LINE_LIMIT = 64 * 1024
#: The worker's exit code when it could not even load (serve.py).
NOT_STARTED = 71

#: What a person is told when the unit, not their document, is the trouble.
DOWN_MESSAGE = ("Documents can't be opened right now. Restart Domovoi from Settings; if that "
                "doesn't help, see \u201cThe document worker\u201d in docs/LINUX_HOST.md.")
#: After this many jobs in a row the unit couldn't do, Settings says so.
TROUBLE_AFTER = 3
TROUBLE_ENV = "DOMOVOI_DOCWORKER_TROUBLE"  # tests

#: What a person is told while the installer's check outlasts the wait.
BUSY_MESSAGE = "Domovoi is still starting up. Try again in a moment."
#: Present while doc-sandbox.sh is checking the unit (a few seconds after an
#: update or restart): a required job waits for it instead of failing.
CHECKING_PATH = "/run/domovoi-docworker.checking"
CHECKING_ENV = "DOMOVOI_DOCWORKER_CHECKING"  # with SOCKET_ENV: tests
CHECK_WAIT_SEC = 90.0
#: A flag older than this was left by a script that was killed.
CHECK_FLAG_MAX_AGE_SEC = 900.0
#: A worker ended by one of these was stopped from outside (serve.py).
_STOPPED = (-15, -2, -1)

#: Set by the installer's check (__main__): never fall back.
checking = False


class SandboxDown(Exception):
    """The locked-down unit is required and could not do the job; ``str()``
    is a sentence for people."""

    def __init__(self, message: str = DOWN_MESSAGE) -> None:
        super().__init__(message)


class _Fault(Exception):
    """The unit, not the document, failed a job."""

#: What a worker run by the service user itself still gets from the
#: environment: enough to start Python and find fonts, no settings.
_ENV_KEEP = frozenset({
    "PATH", "HOME", "LANG", "LANGUAGE", "TZ", "TMPDIR", "TEMP", "TMP",
    "PYTHONPATH", "PYTHONHOME", "PYTHONIOENCODING", "PYTHONUNBUFFERED",
    "PYTHONDONTWRITEBYTECODE", "VIRTUAL_ENV", "LD_LIBRARY_PATH",
    # Windows
    "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "USERPROFILE",
    "LOCALAPPDATA", "APPDATA", "PROGRAMDATA", "PROGRAMFILES",
})


def worker_env() -> dict[str, str]:
    """The environment for a worker the service user runs itself: without
    the settings, tokens and database address in this process's own."""
    env = {k: v for k, v in os.environ.items() if k.upper() in _ENV_KEEP or k.upper().startswith("LC_")}
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def socket_path() -> str | None:
    """The unit's socket, when there is one to try."""
    if not sys.platform.startswith("linux"):
        return None
    path = os.environ.get(SOCKET_ENV, SOCKET_PATH)
    return path if path and os.path.exists(path) else None


def _marker() -> str:
    return os.environ.get(REQUIRED_ENV, "") if SOCKET_ENV in os.environ else REQUIRED_PATH


def required() -> bool:
    """Whether a job may only run in the unit on this box."""
    if not sys.platform.startswith("linux"):
        return False
    path = _marker()
    return bool(path) and os.path.exists(path)


def _check_running() -> bool:
    path = os.environ.get(CHECKING_ENV, "") if SOCKET_ENV in os.environ else CHECKING_PATH
    if not path:
        return False
    try:
        return time.time() - os.stat(path).st_mtime < CHECK_FLAG_MAX_AGE_SEC
    except OSError:
        return False


async def _wait_for_check() -> None:
    """While the installer checks the unit its socket is off: wait for it.
    Raises :class:`SandboxDown` when that takes longer than a job may wait."""
    deadline = time.monotonic() + CHECK_WAIT_SEC
    while required() and _check_running():
        if time.monotonic() > deadline:
            raise SandboxDown(BUSY_MESSAGE)
        await asyncio.sleep(0.25)


def _checked_at() -> float:
    try:
        return os.stat(_marker()).st_mtime
    except OSError:
        return 0.0


def _trouble_file() -> Path:
    """Shared by the core and the dashboard: both run as the service user."""
    return Path(os.environ.get(TROUBLE_ENV) or Path.home() / ".domovoi" / "doc_sandbox_trouble")


def _count_failure() -> None:
    try:
        path = _trouble_file()
        # Only failures since the last check that passed (it rewrites the marker).
        fresh = path.exists() and path.stat().st_mtime >= os.stat(_marker()).st_mtime
        count = int(path.read_text() or 0) if fresh else 0
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(str(min(count + 1, 1000)))
    except (OSError, ValueError) as e:
        log.debug("document worker trouble not noted: %s", type(e).__name__)


def _count_success() -> None:
    try:
        _trouble_file().unlink(missing_ok=True)
    except OSError:
        pass


def trouble() -> str | None:
    """For Settings: :data:`DOWN_MESSAGE` while the required unit keeps
    failing jobs, else None."""
    try:
        if not required():
            return None
        path = _trouble_file()
        if path.stat().st_mtime < os.stat(_marker()).st_mtime or int(path.read_text()) < TROUBLE_AFTER:
            return None
    except (OSError, ValueError):
        return None
    return DOWN_MESSAGE


_warned: set[str] = set()
#: Why the last job was not taken (for the installer's check).
last_why = ""


def _unavailable(why: str) -> None:
    global last_why
    last_why = why
    if why not in _warned:
        _warned.add(why)
        log.warning("the locked-down document worker didn't take a job (%s)", why)


async def _connect(path: str) -> tuple[asyncio.StreamReader, asyncio.StreamWriter] | None:
    """A connection to a unit that has said it is locked down, or None."""
    writer = None

    async def hello_from() -> Any:
        nonlocal writer
        reader, writer = await asyncio.open_unix_connection(path, limit=LINE_LIMIT)
        return reader, json.loads(await reader.readline() or b"null")

    why = "it didn't start"
    try:
        reader, hello = await asyncio.wait_for(hello_from(), timeout=READY_TIMEOUT_SEC)
        if isinstance(hello, dict) and hello.get("ready") is True and writer is not None:
            return reader, writer
        if isinstance(hello, dict) and hello.get("why"):
            why = str(hello["why"])[:200]
    except (OSError, ValueError, RecursionError, asyncio.TimeoutError) as e:
        why = "it didn't start (%s)" % type(e).__name__
    except BaseException:
        if writer is not None:
            writer.close()
        raise
    if writer is not None:
        writer.close()
    _unavailable(why)
    return None


def _open_regular(path: Path) -> tuple[Any, int] | None:
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return None
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_SEND_BYTES:
        os.close(fd)
        return None
    return os.fdopen(fd, "rb"), st.st_size


async def _exchange(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, worker: str,
                    send: Mapping[str, Path], bind: Mapping[str, str],
                    receive: Mapping[str, tuple[Path, int]]) -> int:
    """The worker's exit code; -1 when the file couldn't be sent or the
    answer was not one to keep. Raises OSError or ValueError when the unit
    stopped answering."""
    opened: list[tuple[str, Any, int]] = []
    try:
        for name, path in send.items():
            got = _open_regular(path)
            if got is None:
                return -1
            opened.append((name, *got))
        head = {"worker": worker, "files": [[n, size] for n, _f, size in opened], "bind": dict(bind)}
        writer.write(json.dumps(head).encode("utf-8") + b"\n")
        for _name, f, size in opened:
            left = size
            while left:
                chunk = f.read(min(CHUNK, left))
                if not chunk:
                    return -1
                left -= len(chunk)
                writer.write(chunk)
                await writer.drain()
        await writer.drain()
    finally:
        for _name, f, _size in opened:
            f.close()
    reply = json.loads(await reader.readline() or b"null")
    if not isinstance(reply, dict):
        raise ValueError("no answer")
    for name, size in reply.get("files") or []:
        dest, most = receive[name]  # a name nobody asked for: KeyError, a failed job
        if not isinstance(size, int) or not 0 <= size <= most:
            return -1
        part = dest.with_name(dest.name + ".part")
        try:
            with open(part, "wb") as out:
                left = size
                while left:
                    chunk = await reader.read(min(CHUNK, left))
                    if not chunk:
                        return -1
                    left -= len(chunk)
                    out.write(chunk)
            os.replace(part, dest)
        finally:
            part.unlink(missing_ok=True)
    return int(reply.get("rc", -1))


async def _run_once(worker: str, send: Mapping[str, Path], receive: Mapping[str, tuple[Path, int]],
                    timeout: float, bind: Mapping[str, str]) -> int | None:
    path = socket_path()
    conn = await _connect(path) if path is not None else None
    if conn is None:
        if checking or required():
            raise _Fault("it is not answering")
        return None
    reader, writer = conn
    try:
        present = {n: Path(p) for n, p in send.items() if Path(p).exists()}
        rc = await asyncio.wait_for(
            _exchange(reader, writer, worker, present, bind, receive), timeout=timeout)
    except asyncio.TimeoutError:
        raise
    except (OSError, ValueError, KeyError, TypeError, RecursionError, OverflowError) as e:
        log.warning("the locked-down document worker failed a job: %s", type(e).__name__)
        if checking or required():
            raise _Fault("it stopped answering (%s)" % type(e).__name__) from None
        return -1
    finally:
        # Closing ends the unit's worker, if it is still running.
        writer.close()
    if rc == NOT_STARTED or rc in _STOPPED:
        if checking or required():
            raise _Fault("its worker did not load" if rc == NOT_STARTED else "its worker was stopped")
        return -1
    # A crash (another signal) is the document's: neither trouble nor proof.
    if rc >= 0 and required():
        _count_success()
    return rc


async def run(worker: str, *, send: Mapping[str, Path], receive: Mapping[str, tuple[Path, int]],
              timeout: float, bind: Mapping[str, str] | None = None) -> int | None:
    """One job in the locked-down unit.

    ``send`` names the files the worker finds in its own folder (missing
    ones are left out); ``bind`` sets keys of its ``request.json`` to the
    worker's path of a name; ``receive`` names the result files taken back,
    each with where to put it and its size limit.

    Returns the worker's exit code (-1 when it failed: the result files say
    what happened, as with a local worker), or None when there is no unit to
    take the job and the caller may run it. Raises :class:`SandboxDown` when
    the unit is :func:`required` and could not do the job, and
    :class:`asyncio.TimeoutError` when the job runs over ``timeout``.

    While the installer is checking the unit a required job waits, and one
    the check cut off is run once more."""
    for attempt in (1, 2):
        await _wait_for_check()
        before = _checked_at()
        try:
            return await _run_once(worker, send, receive, timeout, bind or {})
        except _Fault as e:
            # Only root makes a check happen, so no document can earn a
            # second try this way.
            if attempt == 1 and not checking and (_check_running() or _checked_at() != before):
                continue
            _down(str(e))
    return None  # not reached


def _down(why: str) -> None:
    global last_why
    last_why = last_why or why
    if not checking:
        log.error("the locked-down document worker could not do a job: %s. Restart Domovoi from "
                  "Settings to have it checked again.", why)
        _count_failure()
    raise SandboxDown()
