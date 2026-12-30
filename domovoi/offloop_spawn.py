"""Start helper programs off the event loop.

``asyncio.create_subprocess_exec`` starts the program on the event loop's
own thread. Starting a program waits until the new one has been read from
disk, and on a disk that stalls for seconds that wait was the whole core's:
in December 2026 a house froze again and again, each time until the loop
watchdog restarted it, with the loop inside that call (starting ``docker``
or ``nvidia-smi``). Under uvloop it is worse than a busy loop: the start
also holds the interpreter lock, so no other thread runs either.

:func:`create_subprocess_exec` here has the same signature and returns the
same :class:`asyncio.subprocess.Process`, but ``subprocess.Popen`` runs in
a small pool of its own (:mod:`domovoi.executors`, "spawn"). CPython lets
go of the interpreter lock while it waits for the new program, so only that
pool's thread waits.

:func:`install` makes it the ``asyncio.create_subprocess_exec`` of this
process, so that the core, its plugins and its libraries all use it without
each having to know. The real server calls it at start
(``domovoi.main.main``); tests and tools keep the standard one.
"""

from __future__ import annotations

import asyncio
import asyncio.base_subprocess
import asyncio.subprocess
import concurrent.futures
import functools
import logging
import subprocess
import sys
import threading
from typing import Any

from domovoi import executors

log = logging.getLogger(__name__)

#: The longest a caller waits for a program to have STARTED (its own time
#: limit for the answer comes after). A program that starts later than this
#: is killed.
SPAWN_TIMEOUT_SEC = 60.0

_PIPE_LIMIT = 2 ** 16  # asyncio.subprocess's own default

_STANDARD_EXEC = asyncio.create_subprocess_exec


class _Transport(asyncio.base_subprocess.BaseSubprocessTransport):
    """The standard subprocess transport around a ``Popen`` that is already
    started; everything else (pipes, kill, exit) is the standard library's."""

    def _start(self, args: Any, shell: bool, stdin: Any, stdout: Any, stderr: Any,
               bufsize: int, **kwargs: Any) -> None:
        self._proc = kwargs["popen"]


def _discard(popen: subprocess.Popen) -> None:
    """End and reap a program nobody is waiting for any more."""
    def end() -> None:
        try:
            popen.kill()
        except OSError:
            pass
        for pipe in (popen.stdin, popen.stdout, popen.stderr):
            if pipe is not None:
                try:
                    pipe.close()
                except OSError:
                    pass
        popen.wait()

    threading.Thread(target=end, name="domovoi-spawn-discard", daemon=True).start()


def _give_up(starting: "concurrent.futures.Future[subprocess.Popen]") -> None:
    """Nobody waits for this start any more: a start still queued never
    happens; one under way is ended as soon as it has started."""
    if starting.cancel():
        return

    def done(f: "concurrent.futures.Future[subprocess.Popen]") -> None:
        if f.exception() is None:
            _discard(f.result())

    starting.add_done_callback(done)


async def create_subprocess_exec(program: Any, *args: Any, stdin: Any = None, stdout: Any = None,
                                 stderr: Any = None, limit: int = _PIPE_LIMIT,
                                 **kwds: Any) -> asyncio.subprocess.Process:
    """:func:`asyncio.create_subprocess_exec`, with the program started in
    a thread of the "spawn" pool. Raises what ``Popen`` raises (``OSError``
    when the program can't be run) and ``TimeoutError`` (an ``OSError``)
    when it has not started within :data:`SPAWN_TIMEOUT_SEC`."""
    if sys.platform == "win32":
        # Windows pipes need the standard library's own overlapped handles;
        # the server itself runs on Linux.
        return await _STANDARD_EXEC(program, *args, stdin=stdin, stdout=stdout,
                                    stderr=stderr, limit=limit, **kwds)
    for name in ("shell", "bufsize", "text", "universal_newlines", "encoding", "errors"):
        if kwds.get(name):
            raise ValueError(f"{name} is not supported")
        kwds.pop(name, None)
    loop = asyncio.get_running_loop()
    start = functools.partial(subprocess.Popen, [program, *args], stdin=stdin, stdout=stdout,
                              stderr=stderr, bufsize=0, **kwds)
    starting = executors.pool("spawn").submit(start)
    started = asyncio.wrap_future(starting)
    # Its error is read even when nobody is left to wait for it.
    started.add_done_callback(lambda f: f.cancelled() or f.exception())
    try:
        popen = await asyncio.wait_for(asyncio.shield(started), SPAWN_TIMEOUT_SEC)
    except (asyncio.CancelledError, asyncio.TimeoutError):
        _give_up(starting)
        raise

    protocol = asyncio.subprocess.SubprocessStreamProtocol(limit=limit, loop=loop)
    waiter = loop.create_future()
    try:
        transport = _Transport(loop, protocol, (program, *args), False, stdin, stdout, stderr, 0,
                               waiter=waiter, popen=popen)
    except BaseException:
        _discard(popen)
        raise

    def reap() -> None:
        code = popen.wait()
        try:
            loop.call_soon_threadsafe(transport._process_exited, code)
        except RuntimeError:  # the loop has closed
            pass

    threading.Thread(target=reap, name=f"domovoi-wait-{popen.pid}", daemon=True).start()
    try:
        await waiter
    except BaseException:
        transport.close()  # kills the program
        raise
    return asyncio.subprocess.Process(transport, protocol, loop)


async def create_subprocess_shell(cmd: str, **kwds: Any) -> asyncio.subprocess.Process:
    """:func:`asyncio.create_subprocess_shell`, started the same way."""
    return await create_subprocess_exec("/bin/sh", "-c", cmd, **kwds)


def install() -> bool:
    """Make every ``asyncio.create_subprocess_exec`` / ``_shell`` in this
    process start off the loop. Also keeps ``subprocess`` on its fork path:
    ``os.posix_spawn`` (which CPython 3.13+ picks for a program named by its
    full path) holds the interpreter lock while it waits for the disk, which
    freezes the loop from any thread. Returns False on Windows."""
    if sys.platform == "win32":
        return False
    asyncio.create_subprocess_exec = create_subprocess_exec
    asyncio.subprocess.create_subprocess_exec = create_subprocess_exec
    asyncio.create_subprocess_shell = create_subprocess_shell
    asyncio.subprocess.create_subprocess_shell = create_subprocess_shell
    subprocess._USE_POSIX_SPAWN = False  # type: ignore[attr-defined]
    log.info("helper programs start off the event loop")
    return True
