"""Hand a document worker to the locked-down worker unit (DOC-2).

The workers that read hostile bytes (the document reader, the page drawers,
the Word converter) otherwise run as the service user, which can read the
house's settings and database password, its keys and files, reach Docker and
the network. Where ``domovoi-docworker.socket`` is installed
(scripts/linux/doc-sandbox.sh), each job instead goes to its own systemd
instance (:mod:`.serve`): a throwaway user, no network, the household's
folders hidden. The parent sends the bytes over the socket and gets the
result files back; the worker never opens a file of the house's.

Once the installer has seen the unit work it leaves a root-owned marker
(:data:`REQUIRED_PATH`), and from then on a job the unit can't take FAILS:
a hostile document that breaks the unit must not get the next one read
without the lock. Without the marker (not installed, or it doesn't work on
this system, or the check itself) :func:`run` returns None and the caller
runs the worker itself, as before.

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


def required() -> bool:
    """Whether a job may only run in the unit on this box."""
    if not sys.platform.startswith("linux"):
        return False
    path = os.environ.get(REQUIRED_ENV, "") if SOCKET_ENV in os.environ else REQUIRED_PATH
    return bool(path) and os.path.exists(path)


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
        return -1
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


async def run(worker: str, *, send: Mapping[str, Path], receive: Mapping[str, tuple[Path, int]],
              timeout: float, bind: Mapping[str, str] | None = None, check: bool = False) -> int | None:
    """One job in the locked-down unit.

    ``send`` names the files the worker finds in its own folder (missing
    ones are left out); ``bind`` sets keys of its ``request.json`` to the
    worker's path of a name; ``receive`` names the result files taken back,
    each with where to put it and its size limit.

    Returns the worker's exit code (-1 when it vanished: the result files
    say what happened, as with a local worker), or None when there is no
    unit to take the job and the caller may run it (never once the unit is
    :func:`required`: then -1; ``check`` is the installer asking). Raises
    :class:`asyncio.TimeoutError` when the job runs over ``timeout``."""
    path = socket_path()
    conn = await _connect(path) if path is not None else None
    if conn is None:
        if check or not required():
            return None
        log.error("a document was not read: the locked-down worker is not answering. Restart Domovoi "
                  "from Settings to have it checked again.")
        return -1
    reader, writer = conn
    try:
        present = {n: Path(p) for n, p in send.items() if Path(p).exists()}
        return await asyncio.wait_for(
            _exchange(reader, writer, worker, present, bind or {}, receive), timeout=timeout)
    except asyncio.TimeoutError:
        raise
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as e:
        log.warning("the locked-down document worker failed a job: %s", type(e).__name__)
        return -1
    finally:
        # Closing ends the unit's worker, if it is still running.
        writer.close()
