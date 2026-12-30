"""The loop watchdog: notice a frozen core, say why, and get it restarted.

On 2026-10-14 the core stopped answering: its port still accepted
connections, nothing answered, every satellite dropped, and the
dashboard's Restart could not help because it asks the core to restart
itself. It stayed that way until a power cycle a day and a half later,
which also erased the box's RAM-only journal, and with it the record. Two ways to get there were found
(in the maintainers' functional test harness, kept outside this repo): synchronous work on the event loop
that never returns, and a full thread pool that every database connect
waits on forever. Both are fixed where they were found; this module is
for the next one nobody has found yet.

A daemon thread, outside the event loop, checks two things:

* **the heartbeat**: a callback the loop runs every
  :data:`HEARTBEAT_SEC`. When it is ``loop_watchdog_stall_sec`` old, the
  loop is stuck.
* **a database probe**: every ``loop_watchdog_probe_interval_sec``, a real
  ``SELECT 1`` through the normal session path, submitted to the loop.
  ``loop_watchdog_probe_failures`` probes in a row with no answer within
  ``loop_watchdog_probe_timeout_sec`` is a stall too: the loop runs, but
  nothing that needs the database can finish (the thread-pool case). A
  probe that FAILS fast is not counted: the database answered "no" (it is
  down or restarting), and restarting the core can't fix that; it is
  logged once per outage. A probe with no answer is checked by a
  **control probe** (:func:`control_db_probe`): a fresh connection from a
  thread of its own, outside the loop and its thread pools. When that one
  answers in time (the database is fine, the core's path to it is stuck)
  the no-answer counts. When it gets no answer either, the database or
  the disk under it is slow (a busy machine: 2026-11-14, 2026-11-22),
  which a restart can't fix and only adds load to: logged once per
  episode, not counted. The heartbeat is checked first and never waits on
  either probe, so a frozen loop still ends in a restart.

**A stalled disk is waited out** (a disk stall measured at 90%+ I/O
pressure caused repeated restarts: each restart went into the same disk). When a
restart is due (a frozen loop, unanswered probes, stuck speech) and the
machine's I/O pressure (PSI ``full avg10``) is
:data:`DISK_HOLD_PRESSURE` or more, the thread holds it and keeps looking.
It restarts when the pressure has stayed below that for
:data:`DISK_SETTLE_SEC` and the trouble is still there, or once a frozen
loop has not run for :data:`DISK_HOLD_FROZEN_MAX_SEC`, or
:data:`DISK_HOLD_MAX_SEC` after the hold began, whichever comes first. One
such spell ends only after :data:`DISK_HOLD_FORGET_SEC` without trouble,
so a loop that stirs now and then doesn't get a fresh allowance each time.
Where PSI can't be read, nothing is held. A startup is not held (it has
``loop_watchdog_startup_sec``). Memory pressure alone holds nothing.

On a stall it writes the reason and every thread's stack (thread names
included, then the event loop's tasks) straight to the journal (stderr,
by file descriptor: no logging lock can hold it up) and to the retained
log ``~/.domovoi/logs/core-watchdog.log`` (1 MB, one older copy, flushed
to disk before the exit: on 2026-10-14 a power cycle took the RAM-only
journal of the box with it), notes the stall in
``core-watchdog-last.json`` beside it for the dashboard's Version card,
and exits with :data:`EXIT_CODE` (70). The unit's ``Restart=on-failure``
(or ``always``) starts the core again (docs/LINUX_HOST.md, "The loop
watchdog").

Two backstops for a freeze that stops this thread too (C code holding the
interpreter lock, say):

* every heartbeat re-arms ``faulthandler.dump_traceback_later``, which
  runs in C without the interpreter lock: if the loop hasn't beaten for
  the stall time plus :data:`BACKSTOP_EXTRA_SEC`, it dumps every thread's
  stack and exits (status 1). When this thread holds a restart for a
  stalled disk it re-arms that timer past the end of the hold, and when it
  restarts it arms it again, so writing the report can't keep a frozen
  core alive;
* under the shipped unit (``Type=notify``, ``WatchdogSec=``) this thread
  sends systemd ``WATCHDOG=1`` only while all is well or a restart is held
  for a stalled disk; if the keep-alives
  stop, systemd kills the core with SIGABRT (faulthandler, enabled in
  ``main()``, prints the stacks) and starts it again.

Everything faulthandler writes (those two, a crash, a SIGUSR1 dump) goes
to ``~/.domovoi/logs/core-faulthandler.log``, a file on disk, since C code
can write one file only. The next start moves it into the retained log,
says so in the journal with the dump itself, and notes a stall, an abort
or a crash for the Version card (:func:`adopt_faulthandler_dump`).

It runs only in the real server (``python -m domovoi.main`` installs it,
:func:`install`), and watches from the end of the lifespan startup
(:func:`attach_running_loop`, which also tells systemd ``READY=1``) until
a stop begins (lifecycle's exit watchdog bounds a stop). Before that, a
startup still unfinished after ``loop_watchdog_startup_sec`` counts as a
stall. Tests that start the app never install it.
"""

from __future__ import annotations

import asyncio
import functools
import faulthandler
import json
import os
import signal
import sys
import threading
import time
import traceback
from concurrent.futures import Future
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

from domovoi import disk_activity, lifecycle, log_offload
from domovoi.sd_notify import Notifier

# Exit status of a watchdog exit: not 0, so Restart=on-failure starts the
# core again, and not 1 (an ordinary failure, faulthandler's backstop), so
# the journal's "status=70" says the watchdog did it.
EXIT_CODE = 70
# How often the loop beats, and how often the thread looks.
HEARTBEAT_SEC = 2.0
CHECK_SEC = 1.0
# faulthandler's C-level backstop fires this long after the Python-level
# stall time, so the richer report normally comes first.
BACKSTOP_EXTRA_SEC = 30.0
# The retained log: kept at most this big, with one older copy beside it.
REPORT_MAX_BYTES = 1024 * 1024
# Tasks listed in a report, at most.
REPORT_MAX_TASKS = 80
# Just after startup the disk is still busy: models are read back into
# memory and the first background jobs run. For SETTLE_SEC from READY a
# frozen loop is given SETTLE_STALL_SEC, and database probes without an
# answer don't count: ending the core here would only start that reading
# over, and set up the next freeze.
SETTLE_SEC = 300.0
SETTLE_STALL_SEC = 90.0
# Keep-alive cadence under systemd's WatchdogSec: a quarter of it, and at
# least this often.
KEEPALIVE_MAX_SEC = 5.0
# Waiting out a stalled disk (see the module docstring). The share of the
# last 10 s, in percent, that every task with work to do sat waiting for
# the disk (PSI "full avg10") at or above which a restart is held: a stall
# bad enough to freeze the loop reads 90 or more.
DISK_HOLD_PRESSURE = 80.0
# The most a frozen loop is left before the restart happens anyway.
DISK_HOLD_FROZEN_MAX_SEC = 180.0
# The most one spell is held, counted from when a restart was first due.
DISK_HOLD_MAX_SEC = 150.0
# How long the pressure must stay below the threshold before a held restart
# happens: the loop needs a moment to get going once the disk answers.
DISK_SETTLE_SEC = 15.0
# This long without trouble ends a spell; the next one may be held afresh.
DISK_HOLD_FORGET_SEC = 60.0


def logs_dir() -> Path:
    return Path.home() / ".domovoi" / "logs"


def report_path() -> Path:
    return logs_dir() / "core-watchdog.log"


def last_stall_path() -> Path:
    return logs_dir() / "core-watchdog-last.json"


def faulthandler_path() -> Path:
    return logs_dir() / "core-faulthandler.log"


def ready_path() -> Path:
    """Where a started core says so: ``{"pid", "at"}``, written when its
    startup is done (the dashboard reads it to tell a core still starting
    from one that started and then froze, under a unit that isn't
    ``Type=notify``)."""
    return Path.home() / ".domovoi" / "run" / "core-ready.json"


def read_ready(path: Path | None = None) -> dict[str, Any] | None:
    try:
        data = json.loads((path or ready_path()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("pid"), int) else None


def _note_ready(path: Path | None = None) -> None:
    path = path or ready_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps({"pid": os.getpid(), "at": time.time()}), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def _clear_ready(path: Path | None = None) -> None:
    """A core starting: whatever note is there is an earlier process's
    (an earlier boot's, whose PID this one may have), not this one's."""
    try:
        (path or ready_path()).unlink()
    except OSError:  # none there, or not ours to remove: nothing to clear
        pass


def _fsync_dir(path: Path) -> None:
    if sys.platform == "win32":
        return
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _append_synced(path: Path, text: str) -> None:
    """Append ``text`` to ``path`` (rotated past :data:`REPORT_MAX_BYTES`
    to one ``.1`` copy) and flush it to disk: the exit, or a power cycle,
    may follow at once."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if path.stat().st_size > REPORT_MAX_BYTES:
            os.replace(path, path.with_name(path.name + ".1"))
    except FileNotFoundError:
        pass
    with open(path, "ab") as f:
        f.write(text.encode("utf-8", "replace"))
        f.flush()
        os.fsync(f.fileno())
    _fsync_dir(path.parent)


def note_last_stall(reason: str, *, pid: int | None, at: str | None = None,
                    path: Path | None = None, log: Path | None = None) -> None:
    """Write ``core-watchdog-last.json`` (what the Version card shows as
    the last time the core was ended for freezing), atomically and to disk.
    The dashboard writes it too, when it ends a core that doesn't answer
    (web/backend/core_restart.py)."""
    path = path or last_stall_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "at": at or datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "reason": reason,
                "pid": pid,
                "log": str(log or report_path()),
            }))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        _fsync_dir(path.parent)
    except OSError:
        pass


# What a faulthandler dump says about how the run before ended.
def _dump_kind(text: str) -> tuple[str, bool]:
    """(what happened, whether it ended the core): the backstop's timeout,
    an abort (systemd's watchdog sends SIGABRT), another fatal error, or a
    stack dump someone asked for (SIGUSR1), which ends nothing."""
    # An abort first: systemd's SIGABRT reaches a process that was stopped
    # outright, and its resumption can trip the backstop's timer too, so
    # both dumps are then in the file.
    if "Fatal Python error: Aborted" in text:
        return ("the core was aborted (SIGABRT: systemd's watchdog sends it when the keep-alives "
                "stop)", True)
    if "Timeout (" in text:
        return ("the event loop stayed frozen past the backstop, so faulthandler ended the core "
                "(its watchdog thread could not run)", True)
    for line in text.splitlines():
        if line.startswith("Fatal Python error:"):
            return (f"the core crashed ({line.strip()[:160]})", True)
    return ("a stack dump on request (SIGUSR1)", False)


# The most of an adopted dump echoed to the journal (the retained log
# keeps all of it).
_ADOPT_ECHO_MAX = 64 * 1024


def adopt_faulthandler_dump(src: Path | None = None, *, out_fd: int | None = None,
                            report: Path | None = None, last: Path | None = None) -> str | None:
    """At start: move what faulthandler wrote during the run before into
    the retained log (with a header naming what it was), echo it to the
    journal, note a stall, abort or crash as the last stall unless a newer
    note is there (the watchdog's own, or the dashboard's), and empty the
    file. Returns what it was, or None when there was nothing."""
    src = src or faulthandler_path()
    try:
        data = src.read_bytes()
        mtime = src.stat().st_mtime
    except OSError:
        return None
    if not data.strip():
        return None
    text = data.decode("utf-8", "replace")
    kind, ended = _dump_kind(text)
    at = datetime.fromtimestamp(mtime, timezone.utc).isoformat(timespec="seconds")
    report = report or report_path()
    try:
        _append_synced(report, f"===== {at} (faulthandler: {kind}) =====\n{text}"
                       + ("" if text.endswith("\n") else "\n"))
    except OSError:
        return kind
    fd = out_fd if out_fd is not None else _stderr_fd()
    echo = (f"{time.strftime('%H:%M:%S')} WARNING {__name__}: the run before left a faulthandler "
            f"dump from {at}: {kind}; it is kept in {report}\n{text[-_ADOPT_ECHO_MAX:]}\n")
    try:
        os.write(fd, echo.encode("utf-8", "replace"))
    except OSError:
        pass
    if ended:
        prior = last_stall(last)
        if prior is None or str(prior.get("at") or "") < at:
            note_last_stall(kind, pid=None, at=at, path=last, log=report)
    try:
        with open(src, "wb"):
            pass
    except OSError:
        pass
    return kind


@dataclass(frozen=True)
class Limits:
    stall_sec: float = 30.0
    probe_interval_sec: float = 15.0
    probe_timeout_sec: float = 10.0
    probe_failures: int = 3
    startup_sec: float = 900.0
    heartbeat_sec: float = HEARTBEAT_SEC
    check_sec: float = CHECK_SEC
    backstop_extra_sec: float = BACKSTOP_EXTRA_SEC
    # The window after READY (see SETTLE_SEC); 0: none.
    settle_sec: float = 0.0
    settle_stall_sec: float = SETTLE_STALL_SEC
    # False (loop_watchdog_enabled=false): no stall is ever found, nothing
    # exits; READY=1 still goes out and, under a unit with WatchdogSec=,
    # the thread keeps systemd fed (the shipped unit is Type=notify: a core
    # that never said READY, or stopped feeding it, would be killed).
    detect: bool = True

    @classmethod
    def from_settings(cls, s: Any) -> "Limits":
        return cls(
            stall_sec=max(5.0, float(s.loop_watchdog_stall_sec)),
            probe_interval_sec=max(1.0, float(s.loop_watchdog_probe_interval_sec)),
            probe_timeout_sec=max(1.0, float(s.loop_watchdog_probe_timeout_sec)),
            probe_failures=max(1, int(s.loop_watchdog_probe_failures)),
            startup_sec=max(0.0, float(s.loop_watchdog_startup_sec)),
            settle_sec=SETTLE_SEC,
        )


def control_db_probe(timeout: float) -> None:
    """``SELECT 1`` on a fresh asyncpg connection, on the calling thread's
    own event loop: nothing shared with the core's loop, its thread pools
    or its engine. Raises when it can't."""
    import asyncpg
    from sqlalchemy.engine import make_url

    from domovoi.config import settings
    from domovoi.db.session import connect_url

    dsn = (make_url(connect_url(settings.database_url)).set(drivername="postgresql")
           .render_as_string(hide_password=False))

    async def go() -> None:
        conn = await asyncpg.connect(dsn, timeout=timeout)
        try:
            await conn.fetchval("SELECT 1", timeout=timeout)
        finally:
            await conn.close(timeout=timeout)

    asyncio.run(asyncio.wait_for(go(), timeout))


# Where the Linux pressure readings live (tests point it elsewhere).
PROC_DIR = Path("/proc")


def pressure() -> list[str]:
    """The machine's I/O and memory pressure (PSI) and load average, one
    line each, for a report: was the box itself starved? Empty where there
    are none (not Linux, or a kernel without PSI)."""
    out: list[str] = []
    for label, rel in (("io pressure", "pressure/io"), ("memory pressure", "pressure/memory"),
                       ("load average", "loadavg")):
        try:
            text = (PROC_DIR / rel).read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        if text:
            out.append(f"{label}: " + " | ".join(x.strip() for x in text.splitlines()))
    return out


def io_pressure_full() -> float | None:
    """PSI I/O ``full avg10`` in percent, or None where it can't be read
    (not Linux, no PSI, or a file that doesn't say it)."""
    try:
        text = (PROC_DIR / "pressure/io").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for line in text.splitlines():
        parts = line.split()
        if parts and parts[0] == "full":
            for part in parts[1:]:
                name, _, value = part.partition("=")
                if name == "avg10":
                    try:
                        return float(value)
                    except ValueError:
                        return None
    return None


async def db_probe() -> None:
    """``SELECT 1`` the way every request reaches the database."""
    from sqlalchemy import text

    from domovoi.db.session import session_scope

    async with session_scope() as s:
        await s.execute(text("SELECT 1"))


# The file faulthandler writes to (install() opens it and keeps it open:
# faulthandler holds the descriptor, not the path); stderr until then.
_FAULT_FILE: Any = None


def _faulthandler_backstop(seconds: float | None) -> None:
    """Arm (or, with None, cancel) faulthandler's C-level dump-and-exit."""
    try:
        if seconds is None:
            faulthandler.cancel_dump_traceback_later()
        else:
            faulthandler.dump_traceback_later(seconds, repeat=False,
                                              file=_FAULT_FILE or sys.stderr, exit=True)
    except (RuntimeError, ValueError, OSError, AttributeError):
        pass


def _submit_probe(probe: Callable[[], Awaitable[None]],
                  loop: asyncio.AbstractEventLoop) -> Future:
    """Run ``probe()`` as a task on ``loop``, from any thread. Like
    ``asyncio.run_coroutine_threadsafe``, but the coroutine is made on the
    loop, by the callback that makes its task: cancelling the returned
    future before the loop gets there means no coroutine at all, and there
    is never an unstarted one for this thread to close. (Closing one whose
    task had not yet run its first step raised "cannot reuse already
    awaited coroutine" on a loop that had been stalled.)"""
    fut: Future = Future()

    def start() -> None:
        if fut.cancelled():
            return
        try:
            task = loop.create_task(probe())
        except Exception as e:  # noqa: BLE001 - the probe's answer
            if fut.set_running_or_notify_cancel():
                fut.set_exception(e)
            return

        def stop_task(done: Future) -> None:
            if done.cancelled():
                try:
                    loop.call_soon_threadsafe(task.cancel)
                except RuntimeError:  # the loop closed
                    pass

        def settle(done: "asyncio.Task[None]") -> None:
            # Read the error even when nobody waits, so asyncio never
            # calls it unretrieved.
            exc = None if done.cancelled() else done.exception()
            if done.cancelled():
                fut.cancel()
            if not fut.set_running_or_notify_cancel():
                return
            if exc is None:
                fut.set_result(None)
            else:
                fut.set_exception(exc)

        fut.add_done_callback(stop_task)
        task.add_done_callback(settle)

    loop.call_soon_threadsafe(start)
    return fut


def _stderr_fd() -> int:
    try:
        return sys.stderr.fileno()
    except Exception:  # noqa: BLE001 - a stderr without a descriptor
        return 2


class LoopWatchdog:
    """See the module docstring. :meth:`check` is one look (the thread
    calls it every ``check_sec``); everything that can block the thread
    (the clock, the exit, the backstop, the notifier) is injectable."""

    def __init__(
        self,
        limits: Limits,
        *,
        probe: Callable[[], Awaitable[None]] = db_probe,
        control_probe: Callable[[float], None] | None = None,
        notifier: Notifier | None = None,
        exit_fn: Callable[[int], Any] = os._exit,
        backstop: Callable[[float | None], None] = _faulthandler_backstop,
        clock: Callable[[], float] = time.monotonic,
        report_file: Path | None = None,
        last_file: Path | None = None,
        out_fd: int | None = None,
        speech_check: Callable[[], str | None] | None = None,
        speech_restart: Callable[[], Awaitable[dict]] | None = None,
        speech_hold: Callable[[], str | None] | None = None,
    ) -> None:
        self.limits = limits
        # Speech recognition stuck house-wide (domovoi/turn_watchdog.py,
        # restart_reason): a reason to restart like a frozen loop, asked
        # only while all else is well. None: not watched (install() gives
        # it only under a service manager, which starts the core again).
        self._speech_check = speech_check
        # How a speech restart is asked for first: the dashboard's graceful
        # restart (domovoi/self_restart.py, run on the loop), falling back
        # to the exit when it can't; and what holds one back (a restart or
        # update under way, a plugin install, one already within the hour).
        self._speech_restart = speech_restart
        self._speech_hold = speech_hold if speech_hold is not None else _speech_hold
        self._speech_restarted_at: float | None = None
        self._speech_hold_said: str | None = None
        self._probe = probe
        # Asked when a probe gets no answer (see the module docstring).
        # None: every no-answer counts, as before it existed.
        self._control_probe = control_probe
        self._control: dict[str, Any] | None = None
        self._db_slow_said = False
        self._notifier = notifier or Notifier(None)
        self._exit = exit_fn
        self._backstop = backstop
        self._clock = clock
        self._report_file = report_file
        self._last_file = last_file
        self._out_fd = out_fd
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._installed_at = clock()
        self._started_wall = time.time()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_thread: int | None = None
        self._attached_once = False
        self._beat_at: float | None = None
        self._longest_gap = 0.0
        self._ready_at: float | None = None
        self._beat_handle: asyncio.TimerHandle | None = None
        self._probe_fut: Future | None = None
        self._probe_started: float | None = None
        self._probe_last: float | None = None
        self._hung = 0
        self._db_error_said = False
        self._keepalive_at: float | None = None
        self._fired = False
        # The thread is ending the core: the heartbeat leaves the backstop be.
        self._ending = False
        # A spell of restarts held for a stalled disk: when its first hold
        # began (None: no spell) and when one was last held; when the hold
        # under way began (None: none); whether this look held; since when
        # the pressure has been low; and the heartbeat the backstop was
        # lengthened for.
        self._spell_since: float | None = None
        self._spell_last = 0.0
        self._hold_from: float | None = None
        self._held_look = False
        self._hold_low_since: float | None = None
        self._hold_armed_beat: float | None = None

    # ── lifecycle ────────────────────────────────────────────────────

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="loop-watchdog", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop the thread (tests); the process is not touched."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(5)
        self._drop_probe()

    def _drop_probe(self) -> None:
        """Cancel the probe in flight (the loop cancels its task, or never
        makes one; :func:`_submit_probe`)."""
        fut, self._probe_fut = self._probe_fut, None
        if fut is not None:
            fut.cancel()

    def attach(self, loop: asyncio.AbstractEventLoop) -> None:
        """Start watching ``loop``. Call ON the loop, when startup is done."""
        self._loop = loop
        self._loop_thread = threading.get_ident()
        self._attached_once = True
        self._hung = 0
        self._probe_fut = None
        self._control = None
        self._spell_since = self._hold_from = None
        self._probe_last = self._ready_at = self._clock()
        self._beat_at, self._longest_gap = None, 0.0
        self._beat()
        self._notifier.notify("READY=1\nSTATUS=serving")
        wd = self._notifier.watchdog_sec
        if not self.limits.detect:
            self._say("WARNING", "loop watchdog: off (LOOP_WATCHDOG_ENABLED=false): a frozen core "
                      "stays frozen" + (f"; systemd WatchdogSec={wd:.0f} is still fed" if wd else ""))
            return
        self._say(
            "INFO",
            f"loop watchdog: watching (a stall is {self.limits.stall_sec:.0f} s without a "
            f"heartbeat or {self.limits.probe_failures} database probes without an answer in "
            f"{self.limits.probe_timeout_sec:.0f} s"
            + (f"; systemd WatchdogSec={wd:.0f}" if wd else "")
            + ")"
            + (f"; for the first {self.limits.settle_sec:.0f} s only a heartbeat "
               f"{max(self.limits.stall_sec, self.limits.settle_stall_sec):.0f} s late counts"
               if self.limits.settle_sec else ""),
        )

    def detach(self) -> None:
        """Stop watching (a stop has begun). Call on the loop."""
        self._loop = None
        handle, self._beat_handle = self._beat_handle, None
        if handle is not None:
            handle.cancel()
        self._drop_probe()
        self._backstop(None)
        self._notifier.notify("STOPPING=1")

    def loop_age(self) -> float | None:
        """Seconds since the loop's last heartbeat, or None while the loop
        isn't watched."""
        if self._loop is None or self._beat_at is None:
            return None
        # And the longest gap between beats since the last call: a freeze
        # may have stopped the asking thread too.
        gap, self._longest_gap = self._longest_gap, 0.0
        return max(self._clock() - self._beat_at, gap)

    def _beat(self) -> None:
        loop = self._loop
        if loop is None:
            return
        now = self._clock()
        if self._beat_at is not None:
            self._longest_gap = max(self._longest_gap, now - self._beat_at)
        self._beat_at = now
        if self.limits.detect and not self._ending:
            self._backstop(self._stall_sec() + self.limits.backstop_extra_sec)
        self._beat_handle = loop.call_later(self.limits.heartbeat_sec, self._beat)

    def _settling(self, at: float | None) -> bool:
        return (at is not None and self._ready_at is not None
                and at - self._ready_at < self.limits.settle_sec)

    def _stall_sec(self) -> float:
        """How long the loop may go without the last heartbeat running."""
        if self._settling(self._beat_at):
            return max(self.limits.stall_sec, self.limits.settle_stall_sec)
        return self.limits.stall_sec

    # ── the thread ───────────────────────────────────────────────────

    def _run(self) -> None:
        while not self._stop.wait(self.limits.check_sec):
            try:
                reason = self.check()
            except Exception as e:  # noqa: BLE001 - the watchdog must not die quietly
                self._say("WARNING", f"loop watchdog: a check raised {type(e).__name__}: {e}")
                continue
            if reason is not None:
                if self.limits.detect:
                    # Writing the report may block on the very disk that is
                    # stalled: the C-level timer ends the core if it does.
                    self._ending = True
                    self._backstop(self.limits.backstop_extra_sec)
                self.fire(reason)
                return

    def check(self) -> str | None:
        """One look. The reason for a stall, or None (and, while all is
        well, a keep-alive to systemd when one is due)."""
        if self._fired or lifecycle.shutting_down():
            return None
        now = self._clock()
        # Still starting: systemd watches a Type=notify core only from
        # READY=1, but a unit changed to Type=simple is watched from the
        # fork, so it is fed while starting too (a startup that never ends
        # is this thread's to catch, below; a held interpreter starves the
        # feed and systemd's watchdog then catches it).
        starting = self._loop is None and not self._attached_once
        if not self.limits.detect:
            if self._loop is not None or starting:
                self._keepalive(now)
            return None
        self._held_look = False
        loop = self._loop
        if loop is None:
            if not starting:
                return None
            if (self.limits.startup_sec > 0
                    and now - self._installed_at >= self.limits.startup_sec):
                return (f"startup has not finished after {now - self._installed_at:.0f} s "
                        f"(loop_watchdog_startup_sec={self.limits.startup_sec:.0f})")
            self._keepalive(now)
            return None
        age = now - (self._beat_at if self._beat_at is not None else now)
        if age >= self._stall_sec():
            reason = self._disk_gate(f"the event loop has not run for {age:.0f} s", now, age=age)
            if reason is None:
                # Held. A probe sent before the freeze says nothing about
                # the loop that comes back.
                self._drop_probe()
                self._control = None
                self._hung = 0
                self._keepalive(now)
            return reason
        reason = self._check_probe(loop, now)
        if reason is None and self._hung >= self.limits.probe_failures:
            # Held on an earlier look, and no probe has answered since.
            reason = self._no_answer_reason()
        if reason is not None and self._settling(now):
            reason, self._hung = None, 0
        if reason is not None:
            reason = self._disk_gate(reason, now)
            if reason is None:
                self._keepalive(now)
            return reason
        if self._speech_check is not None:
            reason = self._check_speech(loop, now)
            if reason is not None:
                return reason
        self._spell_over(now)
        self._keepalive(now)
        return None

    def _disk_gate(self, reason: str, now: float, *, age: float | None = None) -> str | None:
        """A restart is due for ``reason`` (``age``: a frozen loop's, since
        its last heartbeat). The reason to restart with now, or None: hold
        it, the disk is stalled (see the module docstring). Never raises: a
        fault here restarts."""
        try:
            full = io_pressure_full()
            busy = full is not None and full >= DISK_HOLD_PRESSURE
            began = self._hold_from is None
            if began:
                if not busy:
                    return reason
                self._hold_from = now
                self._hold_low_since = self._hold_armed_beat = None
                if self._spell_since is None:
                    self._spell_since = now
            held = now - self._hold_from
            if (full is None or now - self._spell_since >= DISK_HOLD_MAX_SEC
                    or (age is not None and age >= DISK_HOLD_FROZEN_MAX_SEC)):
                return self._waited(reason, held)
            if busy:
                self._hold_low_since = None
            elif self._hold_low_since is None:
                self._hold_low_since = now
            elif now - self._hold_low_since >= DISK_SETTLE_SEC:
                return self._waited(reason, held)
            self._held_look = True
            self._spell_last = now
            if age is not None and self._hold_armed_beat != self._beat_at:
                # The loop can't re-arm the C-level timer now: move it past
                # the end of this hold, so it still ends the core if this
                # thread stops.
                self._hold_armed_beat = self._beat_at
                left = min(DISK_HOLD_MAX_SEC - (now - self._spell_since),
                           DISK_HOLD_FROZEN_MAX_SEC - age)
                self._backstop(left + self.limits.backstop_extra_sec)
            if began:
                # Fed before the line is written, which could block.
                self._keepalive(now)
                self._say(
                    "WARNING",
                    f"loop watchdog: {reason}, but the disk is stalled (I/O pressure "
                    f"{full:.0f}%), and restarting would read from that disk: holding the restart",
                )
            return None
        except Exception as e:  # noqa: BLE001 - when in doubt, restart
            self._say("WARNING", f"loop watchdog: the disk check raised {type(e).__name__}: {e}")
            return reason

    def _waited(self, reason: str, held: float) -> str:
        """The hold is over and the restart goes ahead: ``reason``, saying
        how long it was held."""
        self._hold_from = None
        if held < 1:
            return reason
        return f"{reason} (waited {held:.0f} s for a stalled disk before restarting)"

    def _spell_over(self, now: float) -> None:
        """A look that held nothing: say a hold ended without a restart, and
        after a while of this forget the spell. Not while the database is
        still slow or probes are unanswered: a "slow" verdict ends a hold,
        but the same trouble must not get a fresh allowance after it."""
        if self._held_look:
            return
        if self._hold_from is not None:
            self._say("INFO", "loop watchdog: no restart is due any more, after waiting "
                      f"{now - self._hold_from:.0f} s for a stalled disk")
            self._hold_from = None
        if (self._spell_since is not None and not self._hung and not self._db_slow_said
                and now - self._spell_last >= DISK_HOLD_FORGET_SEC):
            self._spell_since = None

    def _no_answer_reason(self) -> str:
        return (f"{self._hung} database probes in a row got no answer within "
                f"{self.limits.probe_timeout_sec:.0f} s")

    def _check_probe(self, loop: asyncio.AbstractEventLoop, now: float) -> str | None:
        fut = self._probe_fut
        if fut is not None:
            if fut.done():
                self._probe_fut = None
                exc = None if fut.cancelled() else fut.exception()
                if exc is None:
                    self._hung = 0
                    if self._db_error_said:
                        self._say("INFO", "loop watchdog: the database answers again")
                    self._db_error_said = False
                    self._db_slow_over()
                else:
                    # It answered, with an error: the database is down or
                    # refusing, not a frozen core. Said once per outage.
                    self._hung = 0
                    if not self._db_error_said:
                        self._db_error_said = True
                        self._say(
                            "WARNING",
                            f"loop watchdog: the database probe failed ({type(exc).__name__}: "
                            f"{str(exc)[:200]}); the database looks down, which restarting the "
                            "core won't fix, so this doesn't count as a stall",
                        )
            elif now - (self._probe_started or now) >= self.limits.probe_timeout_sec:
                self._drop_probe()
                if self._control_probe is None:
                    return self._count_no_answer("")
                self._start_control(now)
        if self._control is not None:
            # No new probe while the control probe decides on the last one.
            reason = self._check_control(now)
            if reason is not None or self._control is not None:
                return reason
        if self._probe_fut is None and (
            self._probe_last is None or now - self._probe_last >= self.limits.probe_interval_sec
        ):
            self._probe_last = now
            self._probe_started = now
            try:
                self._probe_fut = _submit_probe(self._probe, loop)
            except RuntimeError:  # the loop closed under us
                pass
        return None

    def _count_no_answer(self, why: str) -> str | None:
        self._hung += 1
        self._say(
            "WARNING",
            f"loop watchdog: database probe got no answer within "
            f"{self.limits.probe_timeout_sec:.0f} s ({self._hung} of "
            f"{max(self._hung, self.limits.probe_failures)} in a row){why}",
        )
        if self._hung >= self.limits.probe_failures:
            return self._no_answer_reason()
        return None

    def _start_control(self, now: float) -> None:
        """Start the control probe on a daemon thread of its own;
        :meth:`_check_control` reads its result on later looks (this thread
        never waits on it, so the heartbeat is still checked every second)."""
        box: dict[str, Any] = {"started": now, "done": threading.Event(), "error": None}
        control, timeout = self._control_probe, self.limits.probe_timeout_sec

        def run() -> None:
            try:
                control(timeout)  # type: ignore[misc]
            except BaseException as e:  # noqa: BLE001 - reported, never raised here
                box["error"] = e
            finally:
                box["done"].set()

        self._control = box
        try:
            threading.Thread(target=run, name="loop-watchdog-control", daemon=True).start()
        except RuntimeError as e:  # no thread to be had: as if it failed
            box["error"] = e
            box["done"].set()

    def _db_slow_over(self) -> None:
        """Something answered in time: a slow spell (if one was said) is over."""
        if self._db_slow_said:
            self._say("INFO", "loop watchdog: the database answers in time again")
        self._db_slow_said = False

    def _check_control(self, now: float) -> str | None:
        """The control probe's verdict on the probe that got no answer.
        It answered: the core's own path is stuck, so it counts. It got no
        answer in time either (or timed out on its own): the database
        itself is slow, so it doesn't, and the run of no-answers starts
        over. It failed any other way (a bad URL, no driver, refused):
        unknown, so it counts, as before the control probe."""
        box = self._control
        assert box is not None
        if box["done"].is_set():
            self._control = None
            exc = box["error"]
            if exc is None:
                self._db_slow_over()
                return self._count_no_answer("; a separate connection got an answer, so the "
                                             "core's own path to the database is stuck")
            # Its own timeout (asyncpg's, or the wait_for around it) is the
            # same verdict as no answer by our deadline: slow, not broken.
            if not isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
                return self._count_no_answer(f"; the separate check failed too "
                                             f"({type(exc).__name__}: {str(exc)[:200]})")
        elif now - box["started"] < self.limits.probe_timeout_sec:
            return None
        # No answer on a connection that shares nothing with the core
        # either: the database or the disk under it is slow. A thread still
        # running is left (a daemon; asyncpg's own timeouts end it) and
        # probing goes on. It breaks the run of no-answers: an old counted
        # one must not add up with later ones across a slow spell.
        self._control = None
        self._hung = 0
        if not self._db_slow_said:
            self._db_slow_said = True
            load = "; ".join(pressure())
            self._say(
                "WARNING",
                f"loop watchdog: database probe got no answer within "
                f"{self.limits.probe_timeout_sec:.0f} s, and neither did a separate connection: "
                "the database itself (or the disk under it) is slow, which restarting the core "
                "won't fix, so this doesn't count as a stall"
                + (f" ({load})" if load else ""),
            )
        return None

    def _check_speech(self, loop: asyncio.AbstractEventLoop, now: float) -> str | None:
        """Speech recognition stuck house-wide (turn_watchdog.restart_reason):
        ask for the graceful restart; a reason to exit only when that can't
        be had. Its own try/except: a bug here must never stop the
        keep-alive below it."""
        try:
            reason = self._speech_check() if self._speech_check is not None else None
            if reason is None:
                self._speech_hold_said = None
                return None
            if (self._speech_restarted_at is not None
                    and now - self._speech_restarted_at < SPEECH_RESTART_EVERY_SEC):
                return None
            # While a hold for a stalled disk is under way, what else would
            # hold the restart is asked only once the disk lets it through:
            # asking reads that disk, every second.
            holding = self._hold_from is not None
            if holding:
                reason = self._disk_gate(reason, now)
                if reason is None:
                    return None
            held = self._speech_hold()
            if held is not None:
                if held != self._speech_hold_said:
                    self._speech_hold_said = held
                    self._say("WARNING", f"loop watchdog: {reason}; not restarting: {held}")
                return None
            if not holding:
                reason = self._disk_gate(reason, now)
                if reason is None:
                    return None
            self._speech_restarted_at = now
            report = self.report(reason)
            self._retain(report)
            self._note_last(reason)
            disk_activity.finalize("restarted")
            if self._speech_restart is not None:
                try:
                    fut = asyncio.run_coroutine_threadsafe(self._speech_restart(), loop)
                    answer = fut.result(timeout=SPEECH_RESTART_ASK_SEC)
                except Exception as e:  # noqa: BLE001
                    answer = {"ok": False, "error": f"{type(e).__name__}: {e}"}
                if isinstance(answer, dict) and answer.get("ok"):
                    self._say("ERROR", f"loop watchdog: {reason}; restarting Domovoi "
                              "(every thread's stack is in the retained log)")
                    return None
                if isinstance(answer, dict) and answer.get("in_progress"):
                    return None
                self._say("WARNING", "loop watchdog: the graceful restart could not be had "
                          f"({(answer or {}).get('error') if isinstance(answer, dict) else answer}); "
                          f"exiting with {EXIT_CODE} instead")
            return reason
        except Exception as e:  # noqa: BLE001 — the watchdog must not die quietly
            self._say("WARNING", f"loop watchdog: the speech check raised {type(e).__name__}: {e}")
            return None

    def _keepalive(self, now: float) -> None:
        wd = self._notifier.watchdog_sec
        if not wd:
            return
        every = min(KEEPALIVE_MAX_SEC, wd / 4)
        if self._keepalive_at is None or now - self._keepalive_at >= every:
            self._keepalive_at = now
            self._notifier.notify("WATCHDOG=1")

    # ── the stall ────────────────────────────────────────────────────

    def fire(self, reason: str) -> None:
        """Report the stall everywhere it can be read later, then exit."""
        if self._fired:
            return
        self._fired = True
        try:
            report = self.report(reason)
            self._write_out(report)
            self._retain(report)
            self._note_last(reason)
            # What was using the disk, if a record is open.
            disk_activity.finalize("restarted")
            self._notifier.notify(f"STATUS=frozen ({reason}); exiting to be restarted")
            # The log lines still queued: the report itself is already out.
            log_offload.flush()
        finally:
            self._exit(EXIT_CODE)

    def report(self, reason: str) -> str:
        now = self._clock()
        beat = (f"{now - self._beat_at:.1f} s ago" if self._beat_at is not None
                else "never (startup)")
        lines = [
            f"{time.strftime('%H:%M:%S')} ERROR {__name__}: {reason}; exiting with status "
            f"{EXIT_CODE} so the service manager starts the core again. Every thread's "
            "stack follows.",
            f"  pid {os.getpid()}, up {time.time() - self._started_wall:.0f} s, last heartbeat "
            f"{beat}, database probes without an answer in a row: {self._hung}",
            f"  thread pools: {self._pools()}",
        ]
        lines.extend(f"  {x}" for x in pressure())
        names = {t.ident: t.name for t in threading.enumerate()}
        for ident, frame in sys._current_frames().items():  # noqa: SLF001
            tag = " (the event loop)" if ident == self._loop_thread else ""
            lines.append(f"--- thread {names.get(ident, '?')} [{ident}]{tag}")
            lines.extend(x.rstrip("\n") for x in traceback.format_stack(frame))
        lines.extend(self._tasks())
        lines.append(f"--- end of the loop watchdog report ({reason})")
        return "\n".join(lines) + "\n"

    def _pools(self) -> str:
        parts: list[str] = []
        loop = self._loop
        ex = getattr(loop, "_default_executor", None) if loop is not None else None
        if ex is not None:
            try:
                parts.append(f"default {len(ex._threads)} threads, {ex._work_queue.qsize()} waiting")  # noqa: SLF001
            except Exception:  # noqa: BLE001
                pass
        try:
            from domovoi import executors

            for name, b in executors.busy().items():
                parts.append(f"{name} {b['threads']}/{b['max']} threads, {b['queued']} waiting")
        except Exception:  # noqa: BLE001
            pass
        return "; ".join(parts) or "none started"

    def _tasks(self) -> list[str]:
        loop = self._loop
        if loop is None:
            return []
        try:
            tasks = list(asyncio.all_tasks(loop))
        except Exception as e:  # noqa: BLE001 - read from another thread; best effort
            return [f"--- asyncio tasks: unreadable ({type(e).__name__})"]
        out = [f"--- {len(tasks)} asyncio tasks"]
        for t in tasks[:REPORT_MAX_TASKS]:
            try:
                coro = t.get_coro()
                where = getattr(coro, "__qualname__", type(coro).__name__)
                frame = getattr(coro, "cr_frame", None)
                while frame is not None:
                    inner = getattr(coro, "cr_await", None)
                    if inner is None or getattr(inner, "cr_frame", None) is None:
                        break
                    coro, frame = inner, inner.cr_frame
                if frame is not None:
                    where += f" at {frame.f_code.co_filename}:{frame.f_lineno}"
                out.append(f"  {t.get_name()}: {where}")
            except Exception:  # noqa: BLE001
                out.append(f"  {t!r}"[:300])
        if len(tasks) > REPORT_MAX_TASKS:
            out.append(f"  ... and {len(tasks) - REPORT_MAX_TASKS} more")
        return out

    def _write_out(self, text: str) -> None:
        fd = self._out_fd if self._out_fd is not None else _stderr_fd()
        data = text.encode("utf-8", "replace")
        try:
            while data:
                n = os.write(fd, data)
                data = data[n:]
        except OSError:
            pass

    def _retain(self, text: str) -> None:
        path = self._report_file or report_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                if path.stat().st_size > REPORT_MAX_BYTES:
                    os.replace(path, path.with_name(path.name + ".1"))
            except FileNotFoundError:
                pass
            _append_synced(path, f"===== {datetime.now(timezone.utc).isoformat(timespec='seconds')} =====\n"
                           + text)
        except OSError:
            pass

    def _note_last(self, reason: str) -> None:
        note_last_stall(reason, pid=os.getpid(), path=self._last_file,
                        log=self._report_file or report_path())

    def _say(self, level: str, message: str) -> None:
        """One log line straight to stderr: the thread never takes the
        logging module's locks, which the stuck loop may hold."""
        self._write_out(f"{time.strftime('%H:%M:%S')} {level} {__name__}: {message}\n")


# ─── the process-wide watchdog ──────────────────────────────────────────

_ACTIVE: LoopWatchdog | None = None
# install() ran (the real server, not a test), whether or not the checks
# are on: attach_running_loop() then says the core is ready.
_INSTALLED = False


def _open_fault_file() -> Any:
    try:
        path = faulthandler_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        return open(path, "a", encoding="utf-8")  # noqa: SIM115 - held for the process's life
    except OSError:
        return None


# A speech-recognition restart (turn_watchdog.restart_reason) happens at
# most once an hour, counted from this process's own and from the last one
# noted in core-watchdog-last.json; until then the Health page carries it.
SPEECH_RESTART_EVERY_SEC = 3600.0
SPEECH_RESTART_PREFIX = "speech recognition is stuck"
# How long the watchdog waits for the graceful restart to be accepted.
SPEECH_RESTART_ASK_SEC = 20.0


def _speech_hold() -> str | None:
    """Why a speech restart must wait, or None: a restart or update already
    under way, a plugin install/upgrade holding the installer's lock, or a
    speech restart within the hour (core-watchdog-last.json)."""
    last = last_stall()
    if last and str(last.get("reason", "")).startswith(SPEECH_RESTART_PREFIX):
        try:
            at = datetime.fromisoformat(str(last.get("at")))
            if (datetime.now(timezone.utc) - at).total_seconds() < SPEECH_RESTART_EVERY_SEC:
                return "it already restarted for this within the hour"
        except ValueError:
            pass
    try:
        from domovoi import self_restart

        if self_restart.underway():
            return "a restart or update is already under way"
    except Exception:  # noqa: BLE001 — unknown is not "under way"
        pass
    try:
        from domovoi.plugins_runtime import installer

        if any(lock.locked() for lock in list(installer._LIFECYCLE_LOCKS.values())):  # noqa: SLF001
            return "a plugin is being installed or upgraded"
    except Exception:  # noqa: BLE001
        pass
    return None


def install(settings: Any) -> LoopWatchdog | None:
    """Start the watchdog for this process (``main()``, before uvicorn),
    unless ``loop_watchdog_enabled`` is off. Moves the run before's
    faulthandler dump into the retained log first, then points faulthandler
    at its file and turns it on (POSIX): a crash, a SIGABRT from systemd's
    watchdog and a SIGUSR1 each leave every stack there."""
    global _ACTIVE, _FAULT_FILE, _INSTALLED
    if _ACTIVE is not None:
        return _ACTIVE
    _INSTALLED = True
    # Not ready yet: an old note (an earlier boot's core may have had this
    # PID) must not say this one finished starting (review round 2, I3).
    _clear_ready()
    # The dumps, whether or not the watchdog itself is on: the dashboard
    # sends SIGUSR1 before it ends a core that doesn't answer, which with no
    # handler would end it with nothing written.
    adopt_faulthandler_dump()
    _FAULT_FILE = _open_fault_file()
    target = _FAULT_FILE or sys.stderr
    if sys.platform != "win32":
        try:
            faulthandler.enable(file=target, all_threads=True)
            # SIGUSR1: every stack, and the core carries on. The dashboard
            # sends it before it ends a core that doesn't answer
            # (web/backend/core_restart.py); anyone may by hand.
            faulthandler.register(signal.SIGUSR1, file=target, all_threads=True)
        except (RuntimeError, ValueError, OSError, AttributeError):
            pass
    if not getattr(settings, "loop_watchdog_enabled", True):
        # Off: only what the service manager needs (READY=1, and WATCHDOG=1
        # under a WatchdogSec= unit), never a stall or an exit.
        notifier = Notifier.from_env()
        if notifier.enabled:
            _ACTIVE = LoopWatchdog(Limits(detect=False), notifier=notifier, backstop=lambda s: None)
            _ACTIVE.start()
        return _ACTIVE
    notifier = Notifier.from_env()
    # Speech recognition stuck house-wide (incident 2026-11-09): restart
    # only where something starts the core again — under systemd (the
    # shipped unit; also inside the Windows installer's Linux system). Off
    # it the Health page says to restart, and nothing exits.
    speech_check = None
    if notifier.enabled and float(getattr(settings, "voice_speech_restart_after_sec", 0) or 0) > 0:
        from domovoi import turn_watchdog

        speech_check = turn_watchdog.restart_reason
    from domovoi import self_restart

    _ACTIVE = LoopWatchdog(
        Limits.from_settings(settings), notifier=notifier, speech_check=speech_check,
        # Nobody to ask: held switches are on record (off_switches.py).
        speech_restart=functools.partial(self_restart.restart, restart_anyway=True),
        control_probe=control_db_probe,
    )
    _ACTIVE.start()
    return _ACTIVE


def attach_running_loop() -> None:
    """The lifespan's startup is done: watch this loop, tell systemd, and
    leave the ready note (:func:`ready_path`)."""
    if _INSTALLED:
        _note_ready()
    if _ACTIVE is not None:
        _ACTIVE.attach(asyncio.get_running_loop())


def detach() -> None:
    """A stop has begun: stand down (the exit watchdog bounds the stop)."""
    if _ACTIVE is not None:
        _ACTIVE.detach()


def last_stall(path: Path | None = None) -> dict[str, Any] | None:
    """The last time the core was ended for freezing on this box
    (``core-watchdog-last.json``): ``{"at", "reason", "pid", "log"}``, or
    None."""
    try:
        data = json.loads((path or last_stall_path()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("at"), str):
        return None
    return {k: data.get(k) for k in ("at", "reason", "pid", "log")}
