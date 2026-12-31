"""Write log lines off the event loop.

A log line is a write: to the journal's pipe, or to a plugin's log file. On
a disk that stalls that write can take seconds, and on the event loop it
stops the whole house (the freezes of December 2026). In the real server the
handlers are wrapped so that logging only puts the record on a queue, and one
thread of its own does the writing.

* The queue is bounded (:data:`MAX_QUEUED` lines). Full, the OLDEST line
  goes, so the newest are kept, and how many were dropped is said on the
  server's error output once it can be.
* At the end of a stop's lifespan the queue is written out and logging goes
  back to direct writes (:func:`around`): uvicorn then ends the process by
  raising the signal again, so nothing may count on ``atexit``. ``atexit``,
  the loop watchdog and the shutdown watchdog flush too. Their own reports don't go
  through here: they write straight to the file descriptor.
* A crash of the interpreter itself can lose what is still queued, normally
  well under a second's worth.

Credentials are already blanked when the record is made
(:mod:`domovoi.log_privacy`), before it can reach this queue.

:func:`request` is called by ``main()``; :func:`install` then does nothing in
tests and tools.
"""

from __future__ import annotations

import atexit
import contextlib
import copy
import logging
import os
import sys
import threading
import time
from collections import deque
from typing import Any, Callable

#: Lines waiting to be written, at most.
MAX_QUEUED = 10_000
#: The longest a process that is ending waits for the queue.
FLUSH_SEC = 2.0
#: The same for an ordinary stop. Short of the shutdown deadline, which the
#: grace for open requests and the teardown have mostly used.
STOP_FLUSH_SEC = 3.0


def _say_dropped(count: int) -> None:
    """Straight to the error output: the next queued line may be for a
    plugin's file, or for a formatter that takes only its own lines."""
    try:
        fd = sys.stderr.fileno()
    except Exception:  # noqa: BLE001 — a stderr without a descriptor
        fd = 2
    line = (f"{time.strftime('%H:%M:%S')} WARNING {__name__}: {count} log lines were dropped: "
            "the disk could not keep up\n")
    with contextlib.suppress(OSError):
        os.write(fd, line.encode("utf-8"))


class _Writer:
    def __init__(self) -> None:
        self.queue: deque[tuple[logging.Handler, logging.LogRecord]] = deque()
        self.ready = threading.Condition()
        self.dropped = 0
        self.writing = False
        self.thread: threading.Thread | None = None

    def put(self, target: logging.Handler, record: logging.LogRecord) -> None:
        with self.ready:
            if len(self.queue) >= MAX_QUEUED:
                self.queue.popleft()
                self.dropped += 1
            self.queue.append((target, record))
            if self.thread is None or not self.thread.is_alive():
                self.thread = threading.Thread(target=self._run, name="domovoi-log", daemon=True)
                self.thread.start()
            self.ready.notify_all()

    def _run(self) -> None:
        while True:
            with self.ready:
                while not self.queue:
                    self.ready.wait()
                target, record = self.queue.popleft()
                dropped, self.dropped = self.dropped, 0
                self.writing = True
            try:
                if dropped:
                    _say_dropped(dropped)
                target.handle(record)
            except Exception:  # noqa: BLE001 — the writer must not die
                target.handleError(record)
            finally:
                with self.ready:
                    self.writing = False
                    self.ready.notify_all()

    def flush(self, timeout: float) -> bool:
        """Wait until everything queued is written. False when it is not
        after ``timeout`` seconds (the disk is not answering)."""
        deadline = time.monotonic() + timeout
        if not self.ready.acquire(timeout=timeout):
            return False
        try:
            while self.queue or self.writing:
                left = deadline - time.monotonic()
                if left <= 0:
                    return False
                self.ready.wait(left)
            return True
        finally:
            self.ready.release()


_writer = _Writer()
_requested = False
_active = False


class OffLoopHandler(logging.Handler):
    """Hands each record to ``target`` on the writer thread."""

    def __init__(self, target: logging.Handler) -> None:
        super().__init__(target.level)
        self.target = target

    def handle(self, record: logging.LogRecord):  # no handler lock: nothing here waits
        passed = self.filter(record)
        if passed:
            self.emit(passed if isinstance(passed, logging.LogRecord) else record)
        return passed

    def emit(self, record: logging.LogRecord) -> None:
        try:
            later = copy.copy(record)
            # The text is made now: what the arguments refer to may change.
            # uvicorn's own formatters read the arguments themselves.
            if not later.name.startswith("uvicorn"):
                later.msg, later.args = later.getMessage(), None
            if later.exc_text:
                later.exc_info = None
            _writer.put(self.target, later)
        except Exception:  # noqa: BLE001
            self.handleError(record)

    def setFormatter(self, fmt: logging.Formatter | None) -> None:
        self.target.setFormatter(fmt)

    def flush(self) -> None:
        _writer.flush(FLUSH_SEC)

    def close(self) -> None:
        _writer.flush(FLUSH_SEC)
        self.target.close()
        super().close()


def flush(timeout: float = FLUSH_SEC) -> bool:
    """Write what is queued, waiting at most ``timeout``. Never raises."""
    try:
        return _writer.flush(timeout)
    except Exception:  # noqa: BLE001
        return False


def request() -> None:
    """The real server asks for this (``main()``); see :func:`install`."""
    global _requested
    _requested = True


def wrap(handler: logging.Handler) -> logging.Handler:
    """``handler`` behind the queue once :func:`install` has run, else
    ``handler`` itself (and always for one that writes nowhere slow)."""
    if not _active or isinstance(handler, OffLoopHandler) or not isinstance(handler, logging.StreamHandler):
        return handler
    return OffLoopHandler(handler)


def install(loggers: list[logging.Logger] | None = None) -> int:
    """Wrap the stream and file handlers every logger has now. Call after
    uvicorn has set its own up (the lifespan), and again after plugins have
    loaded. Does nothing unless :func:`request` was called. Returns how many
    were wrapped."""
    global _active
    if not _requested:
        return 0
    if not _active:
        _active = True
        atexit.register(flush)  # runs before logging's own shutdown
    if loggers is None:
        loggers = [logging.getLogger()] + [
            lg for lg in list(logging.Logger.manager.loggerDict.values())
            if isinstance(lg, logging.Logger)]
    wrapped: dict[int, logging.Handler] = {}
    for logger in loggers:
        for i, handler in enumerate(list(logger.handlers)):
            new = wrapped.get(id(handler)) or wrap(handler)
            if new is not handler:
                wrapped[id(handler)] = new
                for marker, value in vars(handler).items():
                    if marker.startswith("_domovoi"):
                        setattr(new, marker, value)
                logger.handlers[i] = new
    return len(wrapped)


def stop(timeout: float = STOP_FLUSH_SEC) -> None:
    """Write what is queued and give every logger its own handler back, so
    what is logged from here on is written at once."""
    global _active
    if not _active:
        return
    flush(timeout)
    _active = False
    loggers = [logging.getLogger()] + [
        lg for lg in list(logging.Logger.manager.loggerDict.values()) if isinstance(lg, logging.Logger)]
    for logger in loggers:
        for i, handler in enumerate(list(logger.handlers)):
            if isinstance(handler, OffLoopHandler):
                logger.handlers[i] = handler.target


def around(lifespan: Callable[[Any], Any]) -> Callable[[Any], Any]:
    """``lifespan`` with :func:`stop` after it, however it ends."""
    @contextlib.asynccontextmanager
    async def wrapped(app: Any):
        try:
            async with lifespan(app) as state:
                yield state
        finally:
            stop()

    return wrapped
