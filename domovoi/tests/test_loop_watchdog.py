"""The loop watchdog (domovoi/loop_watchdog.py): a frozen event loop, or a
database nothing can reach, ends in every thread's stack in the journal
and the retained log, and an exit the service manager restarts.

Unit tests drive a real event loop on a thread of its own and a watchdog
with short limits whose exit only records the status; the process tests
at the end run the real thing (os._exit, faulthandler) in a child."""

from __future__ import annotations

import asyncio
import dataclasses
import gc
import json
import os
import socket
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

from domovoi import lifecycle, loop_watchdog
from domovoi.loop_watchdog import EXIT_CODE, Limits, LoopWatchdog
from domovoi.sd_notify import Notifier
from domovoi.tests.conftest import requires_db

FAST = Limits(stall_sec=1.0, probe_interval_sec=0.3, probe_timeout_sec=0.4, probe_failures=3,
              startup_sec=0.0, heartbeat_sec=0.1, check_sec=0.05, backstop_extra_sec=5.0)


class FakeNotifier(Notifier):
    def __init__(self, watchdog_usec: int | None = None) -> None:
        super().__init__("@fake", watchdog_usec)
        self.sent: list[str] = []
        self.at: list[float] = []

    def notify(self, message: str) -> bool:
        self.sent.append(message)
        self.at.append(time.monotonic())
        return True


class Exited(Exception):
    pass


@pytest.fixture(autouse=True)
def _no_real_pressure(tmp_path, monkeypatch) -> None:
    """The box running the tests has its own /proc: a busy one must not
    hold a test's restart. Tests of the hold write their own readings."""
    monkeypatch.setattr(loop_watchdog, "PROC_DIR", tmp_path / "proc")


class Harness:
    """A loop on its own thread, and a watchdog on it whose exit records."""

    def __init__(self, tmp_path: Path, limits: Limits = FAST, probe=None, watchdog_usec=None,
                 speech_check=None, speech_restart=None, speech_hold=lambda: None,
                 control_probe=None):
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.exited = threading.Event()
        self.code: int | None = None
        # A file, not a pipe: nothing reads it until the end, and a full
        # pipe would block the watchdog's write.
        self.out_path = tmp_path / "stderr.txt"
        self.out_w = os.open(self.out_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND)
        self.notifier = FakeNotifier(watchdog_usec)
        self.backstops: list[float | None] = []

        async def ok_probe() -> None:
            return None

        def exit_fn(code: int) -> None:
            self.code = code
            self.exited.set()

        self.wd = LoopWatchdog(
            limits, probe=probe or ok_probe, notifier=self.notifier, exit_fn=exit_fn,
            backstop=self.backstops.append, report_file=tmp_path / "core-watchdog.log",
            last_file=tmp_path / "core-watchdog-last.json", out_fd=self.out_w,
            speech_check=speech_check, speech_restart=speech_restart, speech_hold=speech_hold,
            control_probe=control_probe,
        )
        self.tmp_path = tmp_path

    def __enter__(self) -> "Harness":
        lifecycle.reset()
        self.thread.start()
        attached = threading.Event()
        self.loop.call_soon_threadsafe(lambda: (self.wd.attach(self.loop), attached.set()))
        assert attached.wait(5)
        self.wd.start()
        return self

    def output(self) -> str:
        return self.out_path.read_bytes().decode("utf-8", "replace")

    def __exit__(self, *exc) -> None:
        def shutdown() -> None:
            for task in asyncio.all_tasks(self.loop):
                task.cancel()
            self.loop.call_later(0.1, self.loop.stop)

        self.loop.call_soon_threadsafe(shutdown)
        self.thread.join(10)
        self.wd.stop()   # after the loop: it closes a probe the loop never started
        if not self.thread.is_alive():
            self.loop.close()
        os.close(self.out_w)
        lifecycle.reset()


def blocking_worker(release: threading.Event) -> None:
    """A plugin worker that does synchronous work on the loop and never
    comes back (the radio fingerprinter's decode, as it was)."""
    release.wait(30)


def test_a_frozen_loop_dumps_every_stack_and_exits(tmp_path) -> None:
    release = threading.Event()
    with Harness(tmp_path) as h:
        h.loop.call_soon_threadsafe(blocking_worker, release)
        assert h.exited.wait(10), "the watchdog never fired on a frozen loop"
        release.set()
        out = h.output()
    assert h.code == EXIT_CODE
    assert "the event loop has not run for" in out
    assert "(the event loop)" in out and "blocking_worker" in out
    assert "--- thread loop-watchdog" in out
    retained = (tmp_path / "core-watchdog.log").read_text(encoding="utf-8")
    assert "blocking_worker" in retained and retained.startswith("===== ")
    last = json.loads((tmp_path / "core-watchdog-last.json").read_text(encoding="utf-8"))
    assert "event loop has not run" in last["reason"] and last["pid"] == os.getpid()
    assert any(m.startswith("STATUS=frozen") for m in h.notifier.sent)


def test_speech_recognition_stuck_house_wide_restarts_the_core(tmp_path) -> None:
    """Incident 2026-11-09: the loop runs, the database answers, but speech
    recognition is stuck for good. The turn watchdog's restart_reason is
    asked on every look; a reason ends the core like a frozen loop, with
    every stack (the stuck speech thread's included) in the retained log."""
    asked = []

    def speech_check():
        asked.append(1)
        return "speech recognition is stuck: all 8 speech workers have been on one call for 700 s or more" if len(asked) > 3 else None

    with Harness(tmp_path, speech_check=speech_check) as h:
        assert h.exited.wait(10), "a stuck speech recognition never restarted the core: " + h.output()[-2000:]
        out = h.output()
    assert h.code == EXIT_CODE
    assert "speech recognition is stuck" in out
    last = json.loads((tmp_path / "core-watchdog-last.json").read_text(encoding="utf-8"))
    assert "speech recognition is stuck" in last["reason"]


STUCK = "speech recognition is stuck: all 8 speech workers have been on one call for 700 s or more"


def test_a_speech_restart_prefers_the_graceful_restart_and_keeps_systemd_fed(tmp_path) -> None:
    """Review round 1: the dashboard's restart first (no exit), with the
    stacks retained and the restart noted; at most once (an hour); and the
    keep-alive carries on meanwhile."""
    asked: list[int] = []

    async def graceful() -> dict:
        asked.append(1)
        return {"ok": True}

    with Harness(tmp_path, watchdog_usec=400_000, speech_check=lambda: STUCK,
                 speech_restart=graceful) as h:
        time.sleep(1.5)
        assert not h.exited.is_set(), "a graceful restart was accepted: no exit"
    assert asked == [1], "one speech restart, not one per look: " + h.output()[-2000:]
    assert h.notifier.sent.count("WATCHDOG=1") >= 3
    retained = (tmp_path / "core-watchdog.log").read_text(encoding="utf-8")
    assert STUCK in retained and "--- thread" in retained
    last = json.loads((tmp_path / "core-watchdog-last.json").read_text(encoding="utf-8"))
    assert last["reason"] == STUCK


def test_a_speech_restart_waits_for_whatever_holds_it(tmp_path) -> None:
    asked: list[int] = []

    async def graceful() -> dict:
        asked.append(1)
        return {"ok": True}

    with Harness(tmp_path, speech_check=lambda: STUCK, speech_restart=graceful,
                 speech_hold=lambda: "a plugin is being installed or upgraded") as h:
        time.sleep(0.8)
        assert not h.exited.is_set()
        out = h.output()
    assert asked == []
    assert out.count("not restarting: a plugin is being installed") == 1


def test_a_broken_speech_check_never_stops_the_keepalive(tmp_path) -> None:
    def broken():
        raise ValueError("bug")

    with Harness(tmp_path, watchdog_usec=400_000, speech_check=broken) as h:
        time.sleep(1.5)
        assert not h.exited.is_set()
    assert h.notifier.sent.count("WATCHDOG=1") >= 3


def test_the_hourly_limit_reads_the_last_note(tmp_path, monkeypatch) -> None:
    note = tmp_path / "last.json"
    monkeypatch.setattr(loop_watchdog, "last_stall_path", lambda: note)
    loop_watchdog.note_last_stall(STUCK, pid=1, path=note)
    assert "within the hour" in (loop_watchdog._speech_hold() or "")
    loop_watchdog.note_last_stall("the event loop has not run for 31 s", pid=1, path=note)
    held = loop_watchdog._speech_hold()
    assert held is None or "within the hour" not in held


def test_install_watches_speech_only_under_a_service_manager(tmp_path, monkeypatch) -> None:
    class S:
        loop_watchdog_enabled = True
        loop_watchdog_stall_sec = 30.0
        loop_watchdog_probe_interval_sec = 15.0
        loop_watchdog_probe_timeout_sec = 10.0
        loop_watchdog_probe_failures = 3
        loop_watchdog_startup_sec = 900.0
        voice_speech_restart_after_sec = 600.0

    monkeypatch.setattr(loop_watchdog, "logs_dir", lambda: tmp_path / "logs")
    monkeypatch.setattr(loop_watchdog, "ready_path", lambda: tmp_path / "ready.json")
    monkeypatch.setattr(loop_watchdog, "_FAULT_FILE", None)
    monkeypatch.setattr(loop_watchdog.LoopWatchdog, "start", lambda self: None)
    # A notify socket counts as "under systemd" here even where Python has
    # no AF_UNIX (Windows test boxes).
    monkeypatch.setattr(Notifier, "enabled", property(lambda self: self.address is not None))
    for socket_env, watched in ((None, False), ("@fake-notify", True)):
        monkeypatch.setattr(loop_watchdog, "_ACTIVE", None)
        monkeypatch.setattr(loop_watchdog, "_INSTALLED", False)
        if socket_env is None:
            monkeypatch.delenv("NOTIFY_SOCKET", raising=False)
        else:
            monkeypatch.setenv("NOTIFY_SOCKET", socket_env)
        wd = loop_watchdog.install(S())
        assert (wd._speech_check is not None) is watched
    monkeypatch.setattr(loop_watchdog, "_ACTIVE", None)
    monkeypatch.setattr(loop_watchdog, "_INSTALLED", False)


def test_a_healthy_loop_is_left_alone_and_keeps_systemd_fed(tmp_path) -> None:
    with Harness(tmp_path, watchdog_usec=400_000) as h:
        time.sleep(2.5)
        assert not h.exited.is_set()
        out = h.output()
    assert "READY=1" in h.notifier.sent[0]
    assert h.notifier.sent.count("WATCHDOG=1") >= 5
    assert "ERROR" not in out
    # Every heartbeat re-armed the C-level backstop past the stall time.
    assert len(h.backstops) >= 10 and all(b == 6.0 for b in h.backstops)


def test_keepalives_stop_once_the_loop_stalls(tmp_path) -> None:
    """systemd hears WATCHDOG=1 only while the core is healthy: none once
    the loop has gone stall_sec without a heartbeat."""
    release = threading.Event()
    with Harness(tmp_path, watchdog_usec=200_000) as h:
        time.sleep(0.5)
        h.loop.call_soon_threadsafe(blocking_worker, release)
        frozen_at = time.monotonic()
        assert h.exited.wait(10)
        release.set()
    assert h.code == EXIT_CODE
    feeds = [t for t, m in zip(h.notifier.at, h.notifier.sent) if m == "WATCHDOG=1"]
    assert [t for t in feeds if t < frozen_at], "it was fed while healthy"
    assert not [t for t in feeds if t > frozen_at + FAST.stall_sec + FAST.heartbeat_sec]


def test_no_keepalive_from_the_look_that_finds_a_stall(tmp_path) -> None:
    clock = {"t": 100.0}
    n = FakeNotifier(watchdog_usec=1_000_000)
    wd = LoopWatchdog(Limits(stall_sec=1.0, probe_interval_sec=1000.0), notifier=n,
                      clock=lambda: clock["t"], backstop=lambda s: None, exit_fn=lambda c: None,
                      out_fd=os.open(os.devnull, os.O_WRONLY))
    loop = asyncio.new_event_loop()
    try:
        wd._loop, wd._beat_at, wd._probe_last = loop, 100.0, 100.0
        clock["t"] = 100.5
        assert wd.check() is None
        assert n.sent == ["WATCHDOG=1"]
        clock["t"] = 101.2
        assert wd.check() == "the event loop has not run for 1 s"
        assert n.sent == ["WATCHDOG=1"]
    finally:
        loop.close()


def test_database_probes_without_an_answer_are_a_stall(tmp_path) -> None:
    """The loop runs, but nothing that needs the database finishes: the
    thread-pool starvation of 2026-10-14."""

    async def hung_probe() -> None:
        await asyncio.Event().wait()

    with Harness(tmp_path, probe=hung_probe) as h:
        assert h.exited.wait(10)
        out = h.output()
    assert h.code == EXIT_CODE
    assert "3 database probes in a row got no answer" in out
    assert out.count("database probe got no answer") == 3


def test_a_database_error_resets_the_no_answer_count(tmp_path) -> None:
    """Review note 9: no answer, no answer, then an error (the database
    answered, with a no), then no answer twice: never three in a row, so
    no stall; a third no-answer after that is."""
    script = ["hang", "hang", "error", "hang", "hang"]
    seen: list[str] = []

    async def probe() -> None:
        step = script.pop(0) if script else "hang"
        seen.append(step)
        if step == "error":
            raise ConnectionRefusedError("refused")
        await asyncio.sleep(30)

    with Harness(tmp_path, probe=probe) as h:
        assert h.exited.wait(20)
        out = h.output()
    # The watchdog stops probing when it fires, so `seen` is every probe
    # it started: three no-answers in a row only from the sixth (counted
    # through the error, it would have fired at the fourth). No timing in
    # it, so a busy box can't make it flaky.
    assert len(seen) == 6, f"fired after {seen}: an error must reset the count"
    assert "3 database probes in a row got no answer" in out


def test_a_database_that_refuses_is_not_a_stall(tmp_path) -> None:
    async def refused() -> None:
        raise ConnectionRefusedError("nothing listens on 6432")

    with Harness(tmp_path, probe=refused) as h:
        time.sleep(2.0)
        assert not h.exited.is_set()
        out = h.output()
    assert out.count("the database probe failed") == 1     # said once per outage
    assert "ConnectionRefusedError" in out


def _wait_for(cond, timeout: float = 15.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


# The probe tests below: FAST, but a heartbeat stall only after 30 s, so
# a loaded box (a slow-to-run loop) can't end them through the heartbeat.
PROBES = dataclasses.replace(FAST, stall_sec=30.0)


async def _hung_probe() -> None:
    await asyncio.Event().wait()


def test_no_answer_counts_when_a_separate_connection_answers(tmp_path) -> None:
    """The database answers a fresh connection of the watchdog's own: the
    core's path to it is stuck, which a restart fixes."""
    controls: list[float] = []

    with Harness(tmp_path, probe=_hung_probe, control_probe=controls.append, limits=PROBES) as h:
        assert h.exited.wait(10)
        out = h.output()
    assert h.code == EXIT_CODE
    assert len(controls) == 3 and controls[0] == FAST.probe_timeout_sec
    assert "3 database probes in a row got no answer" in out
    assert out.count("a separate connection got an answer") == 3


def test_no_answer_is_not_counted_when_the_database_itself_is_slow(tmp_path, monkeypatch) -> None:
    """A fresh connection gets no answer either: the database or the disk
    is slow (2026-11-22, a busy machine). No restart, said once, with the
    machine's pressure readings."""
    proc = tmp_path / "proc"
    (proc / "pressure").mkdir(parents=True)
    (proc / "pressure" / "io").write_text("some avg10=61.20 avg60=40.00 avg300=9.00 total=1\n"
                                          "full avg10=55.00 avg60=30.00 avg300=7.00 total=1\n")
    (proc / "loadavg").write_text("14.20 9.10 3.00 2/900 1234\n")
    monkeypatch.setattr(loop_watchdog, "PROC_DIR", proc)
    release = threading.Event()
    controls: list[float] = []

    def slow_control(timeout: float) -> None:
        controls.append(timeout)
        release.wait(30)

    try:
        with Harness(tmp_path, probe=_hung_probe, control_probe=slow_control, limits=PROBES) as h:
            assert _wait_for(lambda: len(controls) >= 4), f"only {len(controls)} control probes"
            assert not h.exited.is_set(), "a slow database must not restart the core"
            out = h.output()
            hung = h.wd._hung
    finally:
        release.set()
    assert len(controls) >= 3      # several no-answers, none counted
    assert hung == 0
    assert out.count("neither did a separate connection") == 1     # once per episode
    assert "io pressure: some avg10=61.20" in out and "load average: 14.20" in out
    assert "in a row)" not in out          # nothing counted


def test_a_control_probe_that_times_out_on_its_own_is_slow_not_failed(tmp_path) -> None:
    """asyncpg's own timeout, raised before the watchdog's deadline: the
    same verdict as no answer (review 2026-11-22, high)."""
    calls: list[float] = []

    def timed_out(timeout: float) -> None:
        calls.append(timeout)
        raise TimeoutError()

    with Harness(tmp_path, probe=_hung_probe, control_probe=timed_out, limits=PROBES) as h:
        assert _wait_for(lambda: len(calls) >= 4), f"only {len(calls)} control probes"
        assert not h.exited.is_set(), "a control probe's own timeout must not restart the core"
        out = h.output()
    assert out.count("neither did a separate connection") == 1
    assert "in a row)" not in out and "failed too" not in out


def test_each_slow_spell_is_said_once_and_its_end_too(tmp_path) -> None:
    """A slow spell that ends because ordinary probes answer again is over:
    the next one is said again (review 2026-11-22, medium)."""
    script = ["hang", "hang", "ok", "ok", "hang", "hang", "ok"]
    seen: list[str] = []

    async def probe() -> None:
        step = script.pop(0) if script else "ok"
        seen.append(step)
        if step == "hang":
            await asyncio.Event().wait()

    def timed_out(timeout: float) -> None:
        raise TimeoutError()

    with Harness(tmp_path, probe=probe, control_probe=timed_out, limits=PROBES) as h:
        assert _wait_for(lambda: len(seen) >= 8), f"probes stalled at {seen}"
        assert not h.exited.is_set()
        out = h.output()
    assert out.count("neither did a separate connection") == 2
    assert out.count("the database answers in time again") == 2


def test_a_slow_spell_starts_the_no_answer_run_over(tmp_path) -> None:
    """Counted, counted, slow, counted, counted: never three in a row (review
    2026-11-22, low); the third after the slow one fires."""
    plan = ["ok", "ok", "slow", "ok", "ok"]
    controls: list[str] = []

    def control(timeout: float) -> None:
        step = plan.pop(0) if plan else "ok"
        controls.append(step)
        if step == "slow":
            raise TimeoutError()

    with Harness(tmp_path, probe=_hung_probe, control_probe=control, limits=PROBES) as h:
        assert h.exited.wait(20)
        out = h.output()
    assert h.code == EXIT_CODE
    assert len(controls) == 6, f"fired after {controls}: a slow spell must reset the run"
    assert "3 database probes in a row got no answer" in out


def test_a_failed_separate_check_counts_as_before(tmp_path) -> None:
    """The control probe can't tell (it raised): the no-answer counts, so a
    broken control probe never hides a stuck core."""
    def broken(timeout: float) -> None:
        raise RuntimeError("no driver")

    with Harness(tmp_path, probe=_hung_probe, control_probe=broken, limits=PROBES) as h:
        assert h.exited.wait(10)
        out = h.output()
    assert h.code == EXIT_CODE
    assert out.count("the separate check failed too (RuntimeError: no driver)") == 3


def test_a_frozen_loop_restarts_even_while_the_database_is_slow(tmp_path) -> None:
    """The heartbeat never waits on either probe: a wedged loop is a stall
    even when the slow-database rule holds every probe back."""
    release = threading.Event()

    def slow_control(timeout: float) -> None:
        release.wait(30)

    try:
        with Harness(tmp_path, probe=_hung_probe, control_probe=slow_control) as h:
            h.loop.call_soon_threadsafe(blocking_worker, release)
            assert h.exited.wait(30), "a frozen loop must still restart the core"
            out = h.output()
    finally:
        release.set()
    assert h.code == EXIT_CODE
    assert "the event loop has not run for" in out


def test_the_report_carries_pressure_readings_only_where_there_are_some(tmp_path,
                                                                        monkeypatch) -> None:
    wd = LoopWatchdog(FAST, report_file=tmp_path / "w.log", last_file=tmp_path / "l.json",
                      out_fd=os.open(os.devnull, os.O_WRONLY), exit_fn=lambda c: None)
    monkeypatch.setattr(loop_watchdog, "PROC_DIR", tmp_path / "nothing-here")
    bare = wd.report("a test stall")
    assert "  io pressure:" not in bare and "  load average:" not in bare
    proc = tmp_path / "proc"
    (proc / "pressure").mkdir(parents=True)
    (proc / "pressure" / "io").write_text("some avg10=12.00 avg60=1 avg300=0 total=5\n")
    (proc / "pressure" / "memory").write_text("some avg10=0.00 avg60=0 avg300=0 total=0\n")
    (proc / "loadavg").write_text("3.10 2.00 1.00 1/400 99\n")
    monkeypatch.setattr(loop_watchdog, "PROC_DIR", proc)
    full = wd.report("a test stall")
    assert "  io pressure: some avg10=12.00" in full
    assert "  memory pressure: some avg10=0.00" in full
    assert "  load average: 3.10 2.00 1.00" in full


def test_a_probe_that_recovers_resets_the_count(tmp_path) -> None:
    calls = {"n": 0}

    async def flaky() -> None:
        calls["n"] += 1
        if calls["n"] % 2:
            await asyncio.sleep(5)   # no answer in time

    with Harness(tmp_path, probe=flaky) as h:
        time.sleep(3.0)
        assert not h.exited.is_set()
    assert calls["n"] >= 3


def test_a_stop_is_not_a_stall(tmp_path) -> None:
    release = threading.Event()
    with Harness(tmp_path) as h:
        lifecycle.signal_shutdown("test")
        h.loop.call_soon_threadsafe(blocking_worker, release)
        time.sleep(2.0)
        fired = h.exited.is_set()
        release.set()
    assert not fired


def test_detach_stands_down_and_tells_systemd(tmp_path) -> None:
    release = threading.Event()
    with Harness(tmp_path) as h:
        done = threading.Event()
        h.loop.call_soon_threadsafe(lambda: (h.wd.detach(), done.set()))
        assert done.wait(5)
        h.loop.call_soon_threadsafe(blocking_worker, release)
        time.sleep(2.0)
        fired = h.exited.is_set()
        release.set()
    assert not fired
    assert h.notifier.sent[-1] == "STOPPING=1"
    assert h.backstops[-1] is None


def test_a_startup_that_never_finishes_is_a_stall(tmp_path) -> None:
    clock = {"t": 0.0}
    exits: list[int] = []
    wd = LoopWatchdog(Limits(startup_sec=900.0), exit_fn=exits.append, backstop=lambda s: None,
                      clock=lambda: clock["t"], report_file=tmp_path / "r.log",
                      last_file=tmp_path / "l.json", out_fd=os.open(os.devnull, os.O_WRONLY))
    lifecycle.reset()
    clock["t"] = 899.0
    assert wd.check() is None
    clock["t"] = 900.5
    reason = wd.check()
    assert reason and "startup has not finished after 900 s" in reason
    wd.fire(reason)
    assert exits == [EXIT_CODE]
    # Off with 0.
    off = LoopWatchdog(Limits(startup_sec=0.0), exit_fn=exits.append, clock=lambda: 10_000.0)
    assert off.check() is None


def test_systemd_is_fed_while_starting_but_not_once_stopping(tmp_path) -> None:
    """A unit changed to Type=simple keeps WatchdogSec= and is watched
    from the fork (the review's I2, unmocked in the systemd container):
    a slow first boot must not be killed for want of keep-alives. Once
    a stop has begun (detached), nothing feeds it."""
    clock = {"t": 0.0}
    n = FakeNotifier(watchdog_usec=1_000_000)
    wd = LoopWatchdog(Limits(startup_sec=900.0), notifier=n, exit_fn=lambda c: None,
                      backstop=lambda s: None, clock=lambda: clock["t"],
                      out_fd=os.open(os.devnull, os.O_WRONLY))
    lifecycle.reset()
    for t in (1.0, 2.0, 3.0):
        clock["t"] = t
        assert wd.check() is None
    assert n.sent.count("WATCHDOG=1") >= 2
    wd._attached_once = True            # attached, then detached for a stop
    before = len(n.sent)
    clock["t"] = 10.0
    assert wd.check() is None
    assert len(n.sent) == before


def test_a_started_core_leaves_its_ready_note(tmp_path, monkeypatch) -> None:
    """Under a unit that isn't Type=notify, the dashboard tells a core
    still starting from one that started and then froze by this note
    (review I2); only an installed core (domovoi.main) leaves it."""
    from web.backend import core_restart

    note = tmp_path / "run" / "core-ready.json"
    monkeypatch.setattr(loop_watchdog, "ready_path", lambda: note)
    monkeypatch.setattr(loop_watchdog, "_ACTIVE", None)
    monkeypatch.setattr(loop_watchdog, "_INSTALLED", False)

    async def started() -> None:
        loop_watchdog.attach_running_loop()

    asyncio.run(started())
    assert not note.exists()            # a test app or a tool: no note
    monkeypatch.setattr(loop_watchdog, "_INSTALLED", True)
    asyncio.run(started())
    assert loop_watchdog.read_ready()["pid"] == os.getpid()
    # This process started a while ago (its real /proc age on Linux; a
    # stand-in elsewhere): the note it just wrote is its own.
    if core_restart.process_uptime_sec(os.getpid()) is None:
        monkeypatch.setattr(core_restart, "process_uptime_sec", lambda pid: 30.0)
    assert core_restart._said_ready(os.getpid())
    assert not core_restart._said_ready(os.getpid() + 1)     # another process's note


def test_install_honours_the_switch(tmp_path, monkeypatch) -> None:
    class S:
        loop_watchdog_enabled = False

    # An earlier boot's note, naming the PID this process happens to have
    # (review round 2, I3): a core starting is not ready, whatever it says.
    note = tmp_path / "run" / "core-ready.json"
    note.parent.mkdir()
    note.write_text(json.dumps({"pid": os.getpid(), "at": 1_700_000_000}), encoding="utf-8")
    monkeypatch.setattr(loop_watchdog, "logs_dir", lambda: tmp_path / "logs")
    monkeypatch.setattr(loop_watchdog, "ready_path", lambda: note)
    monkeypatch.setattr(loop_watchdog, "_ACTIVE", None)
    monkeypatch.setattr(loop_watchdog, "_INSTALLED", False)
    monkeypatch.setattr(loop_watchdog, "_FAULT_FILE", None)
    monkeypatch.delenv("NOTIFY_SOCKET", raising=False)
    assert loop_watchdog.install(S()) is None
    assert not note.exists()
    assert loop_watchdog.read_ready() is None
    # Without one installed (every test that starts the app), the lifespan
    # hooks do nothing.
    loop_watchdog.detach()


def test_switched_off_under_systemd_it_still_says_ready_and_feeds(tmp_path, monkeypatch) -> None:
    """LOOP_WATCHDOG_ENABLED=false under the shipped Type=notify unit: the
    core must still say READY=1 (or systemd kills it after
    TimeoutStartSec) and feed WatchdogSec=, but never find a stall."""
    release = threading.Event()
    # A stall time far shorter than the freeze: switched on, this fires.
    with Harness(tmp_path, limits=Limits(detect=False, stall_sec=0.3, probe_interval_sec=0.2,
                                         probe_timeout_sec=0.2, check_sec=0.05,
                                         heartbeat_sec=0.1),
                 watchdog_usec=200_000) as h:
        h.loop.call_soon_threadsafe(blocking_worker, release)
        time.sleep(2.0)
        fired = h.exited.is_set()
        release.set()
        out = h.output()
    assert not fired
    assert h.notifier.sent[0].startswith("READY=1")
    assert h.notifier.sent.count("WATCHDOG=1") >= 5     # fed, even with the loop stuck
    assert h.backstops == []                            # no C-level exit either
    assert "loop watchdog: off" in out


def test_last_stall_reads_the_note(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(loop_watchdog, "last_stall_path", lambda: tmp_path / "last.json")
    assert loop_watchdog.last_stall() is None
    (tmp_path / "last.json").write_text(json.dumps(
        {"at": "2026-10-14T06:12:00+00:00", "reason": "the event loop has not run for 31 s",
         "pid": 4242, "log": "/home/domovoi/.domovoi/logs/core-watchdog.log", "extra": 1}))
    assert loop_watchdog.last_stall() == {
        "at": "2026-10-14T06:12:00+00:00", "reason": "the event loop has not run for 31 s",
        "pid": 4242, "log": "/home/domovoi/.domovoi/logs/core-watchdog.log"}
    (tmp_path / "last.json").write_text("not json")
    assert loop_watchdog.last_stall() is None


def test_the_reports_reach_the_disk(tmp_path, monkeypatch) -> None:
    """A power cycle may follow at once (2026-10-14: it took a RAM-only
    journal with it), so the report and the note are fsynced."""
    synced: list[int] = []
    real_fsync = os.fsync
    monkeypatch.setattr(loop_watchdog.os, "fsync", lambda fd: (synced.append(fd), real_fsync(fd)))
    wd = LoopWatchdog(FAST, report_file=tmp_path / "w.log", last_file=tmp_path / "l.json",
                      out_fd=os.open(os.devnull, os.O_WRONLY), exit_fn=lambda c: None)
    wd.fire("a test stall")
    assert "a test stall" in (tmp_path / "w.log").read_text(encoding="utf-8")
    assert json.loads((tmp_path / "l.json").read_text())["reason"] == "a test stall"
    assert len(synced) >= 2


def _adopt(tmp_path, text: str, *, prior: dict | None = None):
    src = tmp_path / "core-faulthandler.log"
    src.write_text(text, encoding="utf-8")
    last = tmp_path / "last.json"
    if prior is not None:
        last.write_text(json.dumps(prior), encoding="utf-8")
    out = tmp_path / "journal.txt"
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_APPEND)
    try:
        kind = loop_watchdog.adopt_faulthandler_dump(src, out_fd=fd, report=tmp_path / "w.log", last=last)
    finally:
        os.close(fd)
    return kind, src, last, out


_BACKSTOP_DUMP = ("Timeout (0:01:00)!\nThread 0x00007f (most recent call first):\n"
                  "  File \"/opt/domovoi/plugins/radio/x.py\", line 9 in gil_holder\n")


def test_a_faulthandler_dump_from_the_run_before_is_kept_and_told(tmp_path) -> None:
    kind, src, last, out = _adopt(tmp_path, _BACKSTOP_DUMP)
    assert kind and "frozen past the backstop" in kind
    retained = (tmp_path / "w.log").read_text(encoding="utf-8")
    assert "(faulthandler: the event loop stayed frozen" in retained and "gil_holder" in retained
    assert "the run before left a faulthandler dump" in out.read_text(encoding="utf-8")
    assert "gil_holder" in out.read_text(encoding="utf-8")
    assert "frozen past the backstop" in json.loads(last.read_text())["reason"]
    assert src.read_text() == ""     # moved, not kept twice
    # Nothing left: the next start has nothing to say.
    assert loop_watchdog.adopt_faulthandler_dump(src, report=tmp_path / "w.log", last=last) is None


def test_a_dump_on_request_is_kept_but_ends_nothing(tmp_path) -> None:
    kind, _src, last, _out = _adopt(tmp_path, "Thread 0x01 (most recent call first):\n  File \"a.py\", line 1 in f\n")
    assert kind == "a stack dump on request (SIGUSR1)"
    assert "f" in (tmp_path / "w.log").read_text(encoding="utf-8")
    assert not last.exists()


def test_an_abort_or_a_crash_is_named(tmp_path) -> None:
    kind, *_ = _adopt(tmp_path, "Fatal Python error: Aborted\n\nThread 0x01:\n")
    assert "SIGABRT" in kind
    # A stopped process woken by systemd's SIGABRT can trip the backstop too.
    kind, *_ = _adopt(tmp_path, "Fatal Python error: Aborted\nTimeout (0:00:08)!\nThread 0x01:\n")
    assert "SIGABRT" in kind
    kind, *_ = _adopt(tmp_path, "Fatal Python error: Segmentation fault\n\nThread 0x01:\n")
    assert kind == "the core crashed (Fatal Python error: Segmentation fault)"


def test_a_newer_note_is_not_overwritten(tmp_path) -> None:
    """The dashboard's note (or the watchdog's) is newer than a SIGABRT
    dump left from long ago: the newer one stays."""
    prior = {"at": "2999-01-01T00:00:00+00:00", "reason": "the dashboard restarted the core",
             "pid": 1, "log": "x"}
    _kind, _src, last, _out = _adopt(tmp_path, "Fatal Python error: Aborted\n", prior=prior)
    assert json.loads(last.read_text())["reason"] == "the dashboard restarted the core"


def test_the_retained_log_is_capped(tmp_path) -> None:
    wd = LoopWatchdog(FAST, report_file=tmp_path / "w.log", out_fd=os.open(os.devnull, os.O_WRONLY))
    (tmp_path / "w.log").write_bytes(b"x" * (loop_watchdog.REPORT_MAX_BYTES + 10))
    wd._retain("a new report\n")
    assert (tmp_path / "w.log").read_text().endswith("a new report\n")
    assert (tmp_path / "w.log.1").stat().st_size > loop_watchdog.REPORT_MAX_BYTES


# ─── sd_notify ───────────────────────────────────────────────────────────


def test_notifier_reads_and_clears_the_environment(monkeypatch) -> None:
    monkeypatch.setenv("NOTIFY_SOCKET", "/run/systemd/notify")
    monkeypatch.setenv("WATCHDOG_USEC", "90000000")
    monkeypatch.setenv("WATCHDOG_PID", str(os.getpid()))
    n = Notifier.from_env()
    assert n.address == "/run/systemd/notify" and n.watchdog_sec == 90.0
    assert "NOTIFY_SOCKET" not in os.environ and "WATCHDOG_USEC" not in os.environ
    # A watchdog meant for another process is not ours.
    monkeypatch.setenv("WATCHDOG_USEC", "90000000")
    monkeypatch.setenv("WATCHDOG_PID", "1")
    assert Notifier.from_env().watchdog_sec is None
    # Off systemd: nothing is sent, nothing raises.
    assert Notifier(None).notify("READY=1") is False


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX") or sys.platform == "win32",
                    reason="datagram Unix sockets: POSIX only")
def test_notifier_speaks_the_protocol(tmp_path) -> None:
    path = str(tmp_path / "notify.sock")
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as server:
        server.bind(path)
        server.settimeout(2)
        assert Notifier(path).notify("READY=1\nSTATUS=serving")
        assert server.recv(4096) == b"READY=1\nSTATUS=serving"


# ─── the real thing, in a child process ──────────────────────────────────

_CHILD = textwrap.dedent("""
    import asyncio, dataclasses, re, sys, threading, time
    from pathlib import Path
    sys.path.insert(0, sys.argv[1])
    from domovoi import loop_watchdog
    from domovoi.loop_watchdog import Limits, LoopWatchdog
    mode, tmp = sys.argv[2], Path(sys.argv[3])
    loop_watchdog.PROC_DIR = tmp / "proc"
    if mode.startswith("held"):
        # A stalled disk, and a hold short enough for a test.
        (tmp / "proc" / "pressure").mkdir(parents=True)
        (tmp / "proc" / "pressure" / "io").write_text("full avg10=99.00 avg60=1 avg300=0 total=1\\n")
        loop_watchdog.DISK_HOLD_MAX_SEC = 3.0
        loop_watchdog.DISK_HOLD_FROZEN_MAX_SEC = 5.0 if mode == "held-to-cap" else 20.0

    def hold_once_and_die(wd):
        while wd._hold_from is None:
            wd.check()
            time.sleep(0.1)

    async def ok_probe():
        return None

    def blocking_worker():
        # A worker doing synchronous work on the loop, never coming back.
        time.sleep(600)

    def gil_holder():
        # One C call that never lets go of the interpreter: a regex with
        # catastrophic backtracking. No Python thread can run past it.
        re.match(r"(a+)+$", "a" * 64 + "b")

    class Settings:
        loop_watchdog_enabled = True
        loop_watchdog_stall_sec = 5.0
        loop_watchdog_probe_interval_sec = 600.0
        loop_watchdog_probe_timeout_sec = 10.0
        loop_watchdog_probe_failures = 3
        loop_watchdog_startup_sec = 0.0

    async def main():
        loop = asyncio.get_running_loop()
        if mode == "installed-gil":
            # The real install(): its faulthandler file under ~/.domovoi.
            wd = loop_watchdog.install(Settings())
            wd.limits = dataclasses.replace(wd.limits, heartbeat_sec=0.2, check_sec=0.1,
                                            backstop_extra_sec=1.0, settle_sec=0.0)
            wd._probe = ok_probe
        else:
            extra = {"gil": 2.0, "held-thread-dies": 5.0}.get(mode, 30.0)
            wd = LoopWatchdog(
                Limits(stall_sec=2.0, heartbeat_sec=0.2, check_sec=0.1, probe_interval_sec=60,
                       backstop_extra_sec=extra, startup_sec=0),
                probe=ok_probe, report_file=tmp / "core-watchdog.log",
                last_file=tmp / "core-watchdog-last.json")
            if mode == "held-thread-dies":
                # A "watchdog thread" that holds the restart once and is gone.
                threading.Thread(target=hold_once_and_die, args=(wd,), daemon=True).start()
            else:
                wd.start()
        wd.attach(loop)
        await asyncio.sleep(0.5)
        print("frozen now", flush=True)
        loop.call_soon(gil_holder if mode.endswith("gil") else blocking_worker)
        await asyncio.sleep(600)

    asyncio.run(main())
""")


def _run_child(tmp_path: Path, mode: str, timeout: float = 60) -> subprocess.CompletedProcess:
    repo = str(Path(__file__).resolve().parents[2])
    script = tmp_path / "child.py"
    script.write_text(_CHILD, encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env = {**os.environ, "HOME": str(home), "USERPROFILE": str(home)}
    return subprocess.run([sys.executable, str(script), repo, mode, str(tmp_path)],
                          capture_output=True, text=True, timeout=timeout, env=env)


def test_a_real_process_with_a_frozen_loop_exits_70_with_its_stacks(tmp_path) -> None:
    t0 = time.monotonic()
    proc = _run_child(tmp_path, "sleep")
    took = time.monotonic() - t0
    assert proc.returncode == EXIT_CODE, proc.stderr[-2000:]
    assert took < 30
    assert "the event loop has not run for" in proc.stderr
    assert "blocking_worker" in proc.stderr and "(the event loop)" in proc.stderr
    assert "blocking_worker" in (tmp_path / "core-watchdog.log").read_text(encoding="utf-8")


def test_a_real_process_holding_the_interpreter_is_ended_by_the_backstop(tmp_path) -> None:
    """The freeze that stops the watchdog's own thread too: faulthandler's
    C-level timer dumps the stacks and exits all the same."""
    proc = _run_child(tmp_path, "gil")
    assert proc.returncode == 1, proc.stderr[-2000:]
    assert "Timeout (0:00:04)!" in proc.stderr
    assert "gil_holder" in proc.stderr


def test_an_installed_watchdog_keeps_faulthandlers_dump_on_disk(tmp_path, monkeypatch) -> None:
    """install() points faulthandler at ~/.domovoi/logs/core-faulthandler.log:
    the backstop's dump of a process stuck in C survives a power cycle,
    and the next start moves it into the retained log and the note."""
    proc = _run_child(tmp_path, "installed-gil")
    assert proc.returncode == 1, proc.stderr[-2000:]
    logs = tmp_path / "home" / ".domovoi" / "logs"
    dump = (logs / "core-faulthandler.log").read_text(encoding="utf-8")
    assert "Timeout (0:00:06)!" in dump and "gil_holder" in dump
    monkeypatch.setattr(loop_watchdog, "logs_dir", lambda: logs)
    kind = loop_watchdog.adopt_faulthandler_dump(out_fd=os.open(os.devnull, os.O_WRONLY))
    assert kind and "frozen past the backstop" in kind
    assert "gil_holder" in (logs / "core-watchdog.log").read_text(encoding="utf-8")
    assert "frozen past the backstop" in loop_watchdog.last_stall()["reason"]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
def test_an_installed_core_survives_sigusr1_and_writes_its_stacks(tmp_path) -> None:
    """Review note 9: the dashboard sends SIGUSR1 before it ends a core;
    with no handler that signal ends the process with nothing written.
    install() registers faulthandler on it, the watchdog on or off."""
    import signal

    for enabled in ("true", "false"):
        home = tmp_path / f"home-{enabled}"
        home.mkdir()
        repo = str(Path(__file__).resolve().parents[2])
        code = textwrap.dedent(f"""
            import sys, time
            sys.path.insert(0, {repo!r})
            from domovoi import loop_watchdog
            class S:
                loop_watchdog_enabled = {enabled == "true"}
                loop_watchdog_stall_sec = 30.0
                loop_watchdog_probe_interval_sec = 600.0
                loop_watchdog_probe_timeout_sec = 10.0
                loop_watchdog_probe_failures = 3
                loop_watchdog_startup_sec = 0.0
            loop_watchdog.install(S())
            print("ready", flush=True)
            time.sleep(60)
        """)
        env = {**os.environ, "HOME": str(home), "USERPROFILE": str(home)}
        child = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True, env=env)
        try:
            assert child.stdout.readline().strip() == "ready"
            os.kill(child.pid, signal.SIGUSR1)
            time.sleep(1.0)
            assert child.poll() is None, f"SIGUSR1 ended the core (watchdog {enabled})"
            dump = (home / ".domovoi" / "logs" / "core-faulthandler.log").read_text(encoding="utf-8")
            assert "most recent call first" in dump
        finally:
            child.kill()
            child.wait()


@requires_db
def test_the_control_probe_reaches_the_database_on_its_own_loop() -> None:
    """The real control probe answers from a plain thread (no event loop
    of the core's), against the database the core uses."""
    errors: list[BaseException] = []

    def run() -> None:
        try:
            loop_watchdog.control_db_probe(10.0)
        except BaseException as e:  # noqa: BLE001
            errors.append(e)

    t = threading.Thread(target=run)
    t.start()
    t.join(15)
    assert not t.is_alive() and errors == []


@pytest.mark.parametrize("folder", ["/home/someone/.domovoi/logs/", "C:\\Users\\someone\\.domovoi\\logs\\", ""],
                         ids=["posix", "windows", "bare"])
async def test_the_version_answer_names_the_freeze_log_without_its_folder(folder, tmp_path, monkeypatch) -> None:
    from domovoi import git_version, loop_watchdog
    from domovoi import main as core_main

    async def state():
        return {"restart_required": False}

    note = tmp_path / "core-watchdog-last.json"
    monkeypatch.setattr(git_version, "version_state", state)
    monkeypatch.setattr(loop_watchdog, "last_stall_path", lambda: note)
    loop_watchdog.note_last_stall("stuck", pid=1, log=None)
    stored = json.loads(note.read_text(encoding="utf-8"))
    note.write_text(json.dumps({**stored, "log": folder + "core-watchdog.log"}), encoding="utf-8")

    answer = (await core_main.admin_version())["last_watchdog_restart"]
    assert answer == {**stored, "log": "core-watchdog.log"}


# ─── waiting out a stalled disk ──────────────────────────────────────────


def _psi(tmp_path: Path, full: str, *, memory: str = "0.00") -> None:
    proc = tmp_path / "proc" / "pressure"
    proc.mkdir(parents=True, exist_ok=True)
    (proc / "io").write_text(f"some avg10=99.00 avg60=1 avg300=0 total=5\n"
                             f"full avg10={full} avg60=1 avg300=0 total=5\n")
    (proc / "memory").write_text(f"some avg10={memory} avg60=1 avg300=0 total=5\n"
                                 f"full avg10={memory} avg60=1 avg300=0 total=5\n")


class Gated:
    """A watchdog on a fake clock whose loop last beat at 0 and never runs."""

    def __init__(self, tmp_path: Path, **kw) -> None:
        self.t = 0.0
        self.backstops: list[float | None] = []
        self.notifier = FakeNotifier(watchdog_usec=1_000_000)
        self.out_path = tmp_path / "journal.txt"
        self.fd = os.open(self.out_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND)
        self.wd = LoopWatchdog(
            Limits(stall_sec=30.0, probe_interval_sec=100_000.0, backstop_extra_sec=30.0),
            notifier=self.notifier, clock=lambda: self.t, backstop=self.backstops.append,
            exit_fn=lambda c: None, report_file=tmp_path / "w.log", last_file=tmp_path / "l.json",
            out_fd=self.fd, **kw)
        self.loop = asyncio.new_event_loop()
        self.wd._loop, self.wd._beat_at, self.wd._probe_last = self.loop, 0.0, 0.0
        lifecycle.reset()

    def look(self, t: float) -> str | None:
        self.t = t
        return self.wd.check()

    def out(self) -> str:
        return self.out_path.read_text(encoding="utf-8", errors="replace")

    def __enter__(self) -> "Gated":
        return self

    def __exit__(self, *exc) -> None:
        self.loop.close()
        os.close(self.fd)


FROZEN = "the event loop has not run for"
WAITED = "s for a stalled disk before restarting"


def test_a_stalled_disk_holds_the_restart_and_the_cap_ends_the_hold(tmp_path) -> None:
    _psi(tmp_path, "95.00")
    with Gated(tmp_path) as g:
        assert g.look(31.0) is None
        assert g.notifier.sent == ["WATCHDOG=1"]      # systemd must not end it mid-hold
        assert g.backstops == [(180.0 - 31.0) + 30.0]  # past the cap, armed once
        for t in (40.0, 100.0, 179.0):
            assert g.look(t) is None
        assert len(g.backstops) == 1
        assert g.notifier.sent.count("WATCHDOG=1") == 4
        assert g.look(180.0) == f"{FROZEN} 180 s (waited 149 {WAITED})"
        assert g.out().count("holding the restart") == 1


def test_the_cap_counts_from_when_the_restart_was_due(tmp_path) -> None:
    _psi(tmp_path, "95.00")
    with Gated(tmp_path) as g:
        g.wd._beat_at = 1000.0
        g.wd._hung = 3                      # due, with the loop beating
        assert g.look(1000.0) is None
        g.wd._beat_at = 1150.0 - 1
        assert g.look(1150.0 - 1) is None
        g.wd._beat_at = 1150.0
        assert g.look(1150.0) == ("3 database probes in a row got no answer within 10 s "
                                  f"(waited 150 {WAITED})")


def test_pressure_dropping_restarts_after_a_moment_if_still_frozen(tmp_path) -> None:
    _psi(tmp_path, "95.00")
    with Gated(tmp_path) as g:
        assert g.look(30.0) is None
        _psi(tmp_path, "20.00")
        assert g.look(40.0) is None         # the loop gets a moment
        _psi(tmp_path, "90.00")
        assert g.look(50.0) is None         # stalled again: the moment starts over
        _psi(tmp_path, "20.00")
        assert g.look(60.0) is None
        assert g.look(74.0) is None
        assert g.look(75.0) == f"{FROZEN} 75 s (waited 45 {WAITED})"


@pytest.mark.parametrize("content", [None, "", "garbage", "some avg10=99.00 total=1\n",
                                     "full avg10=lots total=1\n", "full avg60=99.00\n",
                                     "full avg10=79.99 total=1\n", "full avg10=nan total=1\n"],
                         ids=["no-file", "empty", "garbage", "no-full-line", "not-a-number",
                              "no-avg10", "below", "nan"])
def test_without_a_stalled_disk_it_restarts_at_once(tmp_path, content) -> None:
    if content is not None:
        (tmp_path / "proc" / "pressure").mkdir(parents=True)
        (tmp_path / "proc" / "pressure" / "io").write_text(content)
    with Gated(tmp_path) as g:
        assert g.look(31.0) == f"{FROZEN} 31 s"
        assert g.backstops == [] and g.notifier.sent == []


def test_memory_pressure_alone_holds_nothing(tmp_path) -> None:
    _psi(tmp_path, "5.00", memory="99.00")
    with Gated(tmp_path) as g:
        assert g.look(31.0) == f"{FROZEN} 31 s"


def test_readings_lost_mid_hold_restart(tmp_path) -> None:
    _psi(tmp_path, "95.00")
    with Gated(tmp_path) as g:
        assert g.look(30.0) is None
        (tmp_path / "proc" / "pressure" / "io").unlink()
        assert g.look(40.0) == f"{FROZEN} 40 s (waited 10 {WAITED})"


def test_a_loop_that_recovers_is_not_restarted_and_a_spell_is_not_renewed(tmp_path) -> None:
    _psi(tmp_path, "95.00")
    with Gated(tmp_path) as g:
        assert g.look(30.0) is None
        g.wd._beat_at = 70.0                # it came back
        assert g.look(70.0) is None
        assert "no restart is due any more, after waiting 40 s" in g.out()
        # Frozen again soon, the disk still stalled: the same spell, whose
        # 150 s run from t=30.
        assert g.look(101.0) is None
        assert g.look(180.0) == f"{FROZEN} 110 s (waited 79 {WAITED})"


def test_after_a_recovery_a_quiet_disk_holds_nothing(tmp_path) -> None:
    _psi(tmp_path, "95.00")
    with Gated(tmp_path) as g:
        assert g.look(30.0) is None
        g.wd._beat_at = 50.0
        assert g.look(50.0) is None
        _psi(tmp_path, "2.00")
        assert g.look(81.0) == f"{FROZEN} 31 s"


def test_a_minute_without_trouble_ends_the_spell(tmp_path) -> None:
    _psi(tmp_path, "95.00")
    with Gated(tmp_path) as g:
        assert g.look(30.0) is None
        for t in (40.0, 101.0):
            g.wd._beat_at = t
            assert g.look(t) is None
        g.wd._beat_at = 500.0
        assert g.look(500.0) is None
        assert g.look(531.0) is None        # a new allowance
        assert g.look(531.0 + 100.0) is None


def test_unanswered_probes_are_held_until_one_answers(tmp_path) -> None:
    _psi(tmp_path, "95.00")
    with Gated(tmp_path) as g:
        g.wd._hung = 3
        for t in (1.0, 2.0):
            g.wd._beat_at = t
            assert g.look(t) is None
        g.wd._hung = 0                      # a probe answered
        assert g.look(3.0) is None
        assert "no restart is due any more" in g.out() and g.backstops == []


def test_a_slow_database_verdict_does_not_renew_the_allowance(tmp_path) -> None:
    _psi(tmp_path, "95.00")
    with Gated(tmp_path) as g:
        g.wd._hung = 3
        g.wd._beat_at = 1.0
        assert g.look(1.0) is None
        g.wd._hung, g.wd._db_slow_said = 0, True    # the control probe: "slow"
        for t in (2.0, 100.0):
            g.wd._beat_at = t
            assert g.look(t) is None
        g.wd._hung, g.wd._db_slow_said = 3, False
        g.wd._beat_at = 151.0
        assert g.look(151.0) == "3 database probes in a row got no answer within 10 s"


def test_a_stuck_speech_restart_is_held_too(tmp_path) -> None:
    _psi(tmp_path, "95.00")
    asked: list[int] = []
    with Gated(tmp_path, speech_check=lambda: STUCK,
               speech_hold=lambda: asked.append(1)) as g:
        for t in (1.0, 100.0, 150.0):
            g.wd._beat_at = t
            assert g.look(t) is None
        assert not (tmp_path / "l.json").exists()     # nothing noted while held
        g.wd._beat_at = 151.0
        assert g.look(151.0) == f"{STUCK} (waited 150 {WAITED})"
        assert len(asked) == 2      # as the hold began and as it ended
        assert "no restart is due" not in g.out()


def test_a_frozen_loop_on_a_stalled_disk_is_restarted_at_the_cap(tmp_path, monkeypatch) -> None:
    _psi(tmp_path, "95.00")
    monkeypatch.setattr(loop_watchdog, "DISK_HOLD_MAX_SEC", 1.5)
    release = threading.Event()
    with Harness(tmp_path, watchdog_usec=400_000) as h:
        h.loop.call_soon_threadsafe(blocking_worker, release)
        frozen_at = time.monotonic()
        assert h.exited.wait(15), "a hung loop must still restart, disk or no disk"
        took = time.monotonic() - frozen_at
        release.set()
        out = h.output()
    assert h.code == EXIT_CODE
    assert took >= FAST.stall_sec + 1.0, took
    assert "holding the restart" in out and "for a stalled disk before restarting" in out
    last = json.loads((tmp_path / "core-watchdog-last.json").read_text(encoding="utf-8"))
    assert "stalled disk" in last["reason"]
    assert [t for t, m in zip(h.notifier.at, h.notifier.sent)
            if m == "WATCHDOG=1" and t > frozen_at + FAST.stall_sec + 0.3]


@pytest.mark.parametrize("behind", [False, True], ids=["not-started", "task-made"])
def test_a_probe_dropped_on_a_stalled_loop_is_never_awaited_twice(tmp_path, behind) -> None:
    """Guards against "Task exception was never retrieved ... db_probe() ...
    cannot reuse already awaited coroutine". A loop stalled past the
    probe's timeout, so the drop was queued right behind the callback that
    makes the probe's task, and closed the coroutine before its first step."""
    errors: list[dict] = []
    ran: list[int] = []

    async def probe() -> None:
        ran.append(1)
        await asyncio.sleep(30)

    with Gated(tmp_path, probe=probe) as g:
        g.loop.set_exception_handler(lambda _loop, ctx: errors.append(ctx))
        g.wd._probe_last = None
        g.wd._check_probe(g.loop, 1.0)              # sent to a loop not running yet
        assert g.wd._probe_fut is not None
        g.wd._probe_last = 1000.0
        if behind:
            g.loop.call_soon(g.wd._drop_probe)      # after the task is made
        else:
            g.wd._check_probe(g.loop, 12.0)         # no answer in time: dropped
            assert g.wd._probe_fut is None
        g.loop.run_until_complete(asyncio.sleep(0.05))
        gc.collect()
        assert not [t for t in asyncio.all_tasks(g.loop) if not t.done()]
    assert errors == [], errors
    assert len(ran) == (1 if behind else 0)


@pytest.mark.parametrize("mode,code", [("held-to-cap", EXIT_CODE), ("held-thread-dies", 1)])
def test_a_real_process_held_for_a_stalled_disk_still_ends(tmp_path, mode, code) -> None:
    """To the cap by the watchdog; and by faulthandler's re-armed timer when
    the thread that was holding is gone."""
    proc = _run_child(tmp_path, mode)
    assert proc.returncode == code, proc.stderr[-2000:]
    assert "holding the restart" in proc.stderr
    if mode == "held-to-cap":
        assert "for a stalled disk before restarting" in proc.stderr
    else:
        # The hold's timer (3 s of hold + 5), not the heartbeat's (2 + 5).
        assert "Timeout (0:00:08)!" in proc.stderr and "blocking_worker" in proc.stderr


def test_the_first_minutes_after_ready_give_a_busy_disk_longer(tmp_path: Path) -> None:
    """A restart must not set up the next one: models are still being read."""
    clock = {"t": 1000.0}
    wd = LoopWatchdog(Limits(stall_sec=30.0, settle_sec=300.0, settle_stall_sec=90.0,
                             probe_interval_sec=100_000.0),
                      clock=lambda: clock["t"], exit_fn=lambda c: None, backstop=lambda s: None,
                      report_file=tmp_path / "r.log", last_file=tmp_path / "l.json")
    loop = asyncio.new_event_loop()
    try:
        wd.attach(loop)          # the loop is never run: its heartbeat stands still
        clock["t"] += 60.0
        assert wd.check() is None
        clock["t"] += 31.0
        assert "has not run" in (wd.check() or "")
        # Past the window the usual limit is back.
        wd._ready_at, wd._beat_at = 0.0, clock["t"]
        clock["t"] += 31.0
        assert "has not run" in (wd.check() or "")
    finally:
        wd.detach()
        loop.close()


def test_the_server_has_a_settle_window() -> None:
    from domovoi.config import settings

    assert Limits.from_settings(settings).settle_sec == loop_watchdog.SETTLE_SEC


def test_unanswered_probes_count_only_after_the_settle_window(tmp_path: Path) -> None:
    clock = {"t": 1000.0}
    wd = LoopWatchdog(Limits(stall_sec=30.0, settle_sec=300.0, probe_interval_sec=100_000.0),
                      clock=lambda: clock["t"], exit_fn=lambda c: None, backstop=lambda s: None,
                      report_file=tmp_path / "r.log", last_file=tmp_path / "l.json")
    loop = asyncio.new_event_loop()
    try:
        wd.attach(loop)
        wd._hung = wd.limits.probe_failures
        assert wd.check() is None and wd._hung == 0
        clock["t"] += 301.0
        wd._hung, wd._beat_at = wd.limits.probe_failures, clock["t"]
        assert "database probes" in (wd.check() or "")
    finally:
        wd.detach()
        loop.close()
