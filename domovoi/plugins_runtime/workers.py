"""Declarative worker registry (design §4.5).

Plugins implement only ``tick()`` (poll shape) or ``run(shutdown)``
(long-run shape); :class:`WorkerRunner` owns start/stop, the
``asyncio.wait_for(stop.wait(), interval)`` poll loop, reverse-order
shutdown, and the LongRunWorker crash policy — restart with exponential
backoff (1 s doubling to a 60 s cap, reset after 10 min healthy) and a
``consecutive_failures`` counter surfaced on
``GET /v1/plugins/<slug>/status`` (§4.14).

Startup hooks are NAMED (registered ``<slug>.<name>`` — the key manifest
``kind="startup"`` entries cross-check against, §13.2 check 3), ordered
via ``after=``, and connectivity-gated: a ``requires_online`` hook fires
immediately when online, else on the first
``core.connectivity_changed → online`` event.

Single-process execution is retained deliberately — workers run on the
core event loop, which keeps in-memory state assumptions valid
(dossier §7 inv. 14).
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from domovoi import disk_activity
from domovoi.config import settings
from domovoi.events import EVENTS

# The two worker ABCs live in domovoi/workers/base.py so worker modules
# stay importable by the web process without touching the plugin runtime
# (design §5.1). Re-exported here — plugin code imports them from this
# module per the SDK docs.
from domovoi.workers.base import LongRunWorker, Worker  # noqa: F401

log = logging.getLogger(__name__)

_LONGRUN_BACKOFF_INITIAL = 1.0
_LONGRUN_BACKOFF_CAP = 60.0
_LONGRUN_HEALTHY_RESET_SEC = 600.0
# stop_owner: how long an owner's running ticks get to finish in all, and
# how long a cancelled one then gets to unwind before it is left behind.
_STOP_TIMEOUT_SEC = 10.0
_CANCEL_GRACE_SEC = 0.5


def _note_of(worker: Any) -> str | None:
    note = getattr(worker, "status_note", None)
    return str(note)[:300] if note else None


#: How often a switched-off poll worker looks at its switch again.
OFF_RECHECK_SEC = 15.0


@dataclass
class StartupHook:
    name: str                      # full "<slug>.<name>"
    fn: Callable[[], Awaitable[None]]
    requires_online: bool = False
    after: str | None = None       # full hook name this one waits for
    state: str = "pending"         # pending | fired | failed
    error: str | None = None


@dataclass
class _WorkerEntry:
    worker: Worker | LongRunWorker
    owner: str
    kind: str                          # "poll" | "longrun"
    settings_source: Any
    task: asyncio.Task[None] | None = None
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    # Set to make a switched-off loop look at its switch now (start_worker,
    # stop_owner) instead of at its next OFF_RECHECK_SEC.
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    state: str = "stopped"             # running | stopped | backoff | suppressed
    last_tick_at: datetime | None = None
    last_error: str | None = None
    consecutive_failures: int = 0
    next_attempt_at: datetime | None = None


def _now() -> datetime:
    return datetime.now(timezone.utc)


class WorkerRunner:
    """Owns every registered plugin worker + startup hook, keyed by owner
    slug so disable/uninstall tears down exactly one plugin's set."""

    def __init__(self) -> None:
        self._workers: dict[str, list[_WorkerEntry]] = {}   # owner → entries
        self._hooks: dict[str, list[StartupHook]] = {}      # owner → hooks
        self._hook_done: dict[str, asyncio.Event] = {}      # full name → done
        self._hook_tasks: dict[str, set[asyncio.Task[None]]] = {}  # owner → running

    # ── registration ───────────────────────────────────────────────────────

    def add_worker(
        self,
        worker: Worker | LongRunWorker,
        *,
        owner: str,
        settings_source: Any | None = None,
    ) -> None:
        if isinstance(worker, Worker):
            kind = "poll"
            if not worker.interval_setting:
                raise ValueError(
                    f"worker {worker.name!r}: poll workers must declare "
                    f"interval_setting (the settings field holding the cadence)"
                )
        elif isinstance(worker, LongRunWorker):
            kind = "longrun"
        else:
            raise TypeError(
                f"{worker!r} is neither Worker nor LongRunWorker"
            )
        self._workers.setdefault(owner, []).append(
            _WorkerEntry(
                worker=worker,
                owner=owner,
                kind=kind,
                settings_source=settings_source or settings,
            )
        )

    def add_startup_hook(
        self,
        fn: Callable[[], Awaitable[None]],
        *,
        owner: str,
        name: str,
        requires_online: bool = False,
        after: str | None = None,
    ) -> StartupHook:
        if not name:
            raise ValueError("startup hooks require a name= (design §4.5)")
        full = f"{owner}.{name}"
        hook = StartupHook(
            name=full, fn=fn, requires_online=requires_online, after=after
        )
        self._hooks.setdefault(owner, []).append(hook)
        self._hook_done.setdefault(full, asyncio.Event())
        return hook

    def mark_core_hook_done(self, full_name: str) -> None:
        """Core lifespan calls this as its own milestones pass so plugin
        hooks can ``after="core.library_index"`` etc. (§12 name table)."""
        self._hook_done.setdefault(full_name, asyncio.Event()).set()

    # ── lifecycle ───────────────────────────────────────────────────────────

    async def start_owner(self, owner: str) -> None:
        for entry in self._workers.get(owner, []):
            self._start_entry(entry)
        for hook in self._hooks.get(owner, []):
            self._fire_hook(hook, owner)

    async def stop_owner(self, owner: str, *, timeout: float = _STOP_TIMEOUT_SEC) -> None:
        """Stop one owner's workers and its startup hooks that are still
        running, within ``timeout`` in all.

        Every worker is told to stop first (in reverse registration order),
        so none starts another tick; then the running ones are awaited
        TOGETHER under the one deadline. A worker still busy at the
        deadline is cancelled and given ``_CANCEL_GRACE_SEC`` to unwind; one
        that swallows the cancel is logged and left behind, never waited
        on. (Until 2026-09-30 each worker was awaited in turn for up to 10 s
        and a cancelled one was never awaited at all: the core's nine
        workers alone could hold a stop for 90 s.)"""
        entries = list(reversed(self._workers.get(owner, [])))
        for entry in entries:
            entry.stop.set()
            entry.wake.set()
        tasks = {e.task: e for e in entries if e.task is not None and not e.task.done()}
        hook_tasks = {t for t in self._hook_tasks.pop(owner, set()) if not t.done()}
        for task in hook_tasks:
            # A boot hook (a library index, an import) has no stop signal of
            # its own; the plugin (or the process) is going away.
            task.cancel()
        waiting = set(tasks) | hook_tasks
        if waiting:
            _done, late = await asyncio.wait(waiting, timeout=timeout)
            if late:
                for task in late:
                    task.cancel()
                _done, stuck = await asyncio.wait(late, timeout=_CANCEL_GRACE_SEC)
                for task in late:
                    log.warning(
                        "%s did not stop within %.1f s; %s", task.get_name(), timeout,
                        "left it running" if task in stuck else "cancelled it",
                    )
        for entry in entries:
            entry.task = None
            entry.state = "stopped"
        for hook in self._hooks.get(owner, []):
            self._hook_done.pop(hook.name, None)

    def start_worker(self, owner: str, name: str) -> bool:
        """Start ONE registered worker that isn't running (its enabled
        setting was off at boot and has just been switched on, e.g. the
        wake-word trainer by Settings → Wake words). Unlike start_owner it
        fires no startup hooks. True when it is switched on and running
        afterwards. Its loop may already run, switched off: it is woken to
        read the switch now."""
        for entry in self._workers.get(owner, []):
            if entry.worker.name == name:
                self._start_entry(entry)
                entry.wake.set()
                alive = entry.task is not None and not entry.task.done()
                return alive and self._enabled(entry)
        return False

    async def _nap(self, entry: _WorkerEntry, timeout: float) -> None:
        """A switched-off loop's wait: until ``timeout``, a stop, or a wake."""
        try:
            await asyncio.wait_for(entry.wake.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            pass
        entry.wake.clear()

    def remove_owner(self, owner: str) -> None:
        """Registration teardown AFTER stop_owner (disable/uninstall)."""
        self._workers.pop(owner, None)
        self._hooks.pop(owner, None)

    async def stop_all(self) -> None:
        for owner in list(self._workers):
            await self.stop_owner(owner)

    # ── status (§4.14) ──────────────────────────────────────────────────────

    def status(self, owner: str) -> dict[str, list[dict[str, Any]]]:
        workers = [
            {
                "name": e.worker.name,
                "kind": e.kind,
                "state": e.state,
                "last_tick_at": e.last_tick_at.isoformat() if e.last_tick_at else None,
                "last_error": e.last_error,
                "consecutive_failures": e.consecutive_failures,
                "next_attempt_at": e.next_attempt_at.isoformat() if e.next_attempt_at else None,
                # A worker's own word on its state (a plain ``status_note``
                # attribute, None when all is well): the radio fingerprinter
                # says when and why it paused.
                "note": _note_of(e.worker),
            }
            for e in self._workers.get(owner, [])
        ]
        hooks = [
            {"name": h.name, "state": h.state, "error": h.error}
            for h in self._hooks.get(owner, [])
        ]
        return {"workers": workers, "startup_hooks": hooks}

    def notes(self, owner: str) -> list[dict[str, str]]:
        """What the owner's workers say about themselves, where they say
        anything (``status_note``): ``[{worker, note}]``, for the plugin
        list (the dashboard's Plugins page shows each one)."""
        out = []
        for e in self._workers.get(owner, []):
            note = _note_of(e.worker)
            if note:
                out.append({"worker": e.worker.name, "note": note})
        return out

    def worker_names(self, owner: str) -> dict[str, str]:
        """name → kind, for the §13.2 manifest cross-check."""
        return {e.worker.name: e.kind for e in self._workers.get(owner, [])}

    def hook_names(self, owner: str) -> list[str]:
        prefix = f"{owner}."
        return [
            h.name.removeprefix(prefix) for h in self._hooks.get(owner, [])
        ]

    # ── internals ───────────────────────────────────────────────────────────

    def _resolve_setting(self, entry: _WorkerEntry, field_name: str) -> Any:
        return getattr(entry.settings_source, field_name, None)

    def _enabled(self, entry: _WorkerEntry) -> bool:
        w = entry.worker
        if w.enabled_setting:
            return bool(self._resolve_setting(entry, w.enabled_setting))
        return True

    def _start_entry(self, entry: _WorkerEntry) -> None:
        if entry.task is not None and not entry.task.done():
            return
        if entry.worker.stub_suppressed and settings.use_stubs:
            entry.state = "suppressed"
            return
        # A worker's loop always runs and reads its on/off switch while it
        # runs (_poll_loop every pass, _longrun_loop by a watcher): one
        # switched off at boot still starts when it is switched on, and one
        # switched off while running stops (YT-W03: every worker ignored its
        # switch until a restart; an off switch that doesn't stop the thing
        # is a misleading control).
        entry.stop = asyncio.Event()
        entry.wake = asyncio.Event()
        if entry.kind == "poll":
            entry.task = asyncio.create_task(
                self._poll_loop(entry), name=f"worker:{entry.owner}:{entry.worker.name}"
            )
        else:
            entry.task = asyncio.create_task(
                self._longrun_loop(entry),
                name=f"worker:{entry.owner}:{entry.worker.name}",
            )
        entry.state = "running" if self._enabled(entry) else "stopped"

    async def _poll_loop(self, entry: _WorkerEntry) -> None:
        worker = entry.worker
        assert isinstance(worker, Worker)
        while not entry.stop.is_set():
            interval = float(
                self._resolve_setting(entry, worker.interval_setting) or 60
            )
            enabled = self._enabled(entry)
            if not enabled:
                entry.state = "stopped"   # switched off: no tick, look again soon
            elif worker.requires_online and not self._online():
                entry.state = "running"   # skip the tick, keep cadence
            else:
                entry.state = "running"
                try:
                    with disk_activity.job(worker.name):
                        await worker.tick()
                    entry.last_tick_at = _now()
                    entry.last_error = None
                    entry.consecutive_failures = 0
                except Exception as e:  # noqa: BLE001 — tick MUST NOT kill the loop
                    entry.last_error = str(e)
                    entry.consecutive_failures += 1
                    log.warning(
                        "worker %s.%s tick failed: %s",
                        entry.owner, worker.name, e,
                    )
            # Switched off, it looks again within OFF_RECHECK_SEC (or when
            # woken), so turning it back on doesn't wait out a long interval.
            if not enabled:
                await self._nap(entry, min(interval, OFF_RECHECK_SEC))
                continue
            try:
                await asyncio.wait_for(entry.stop.wait(), timeout=interval)
            except asyncio.TimeoutError:
                continue

    async def _watch_switch(self, entry: _WorkerEntry, run_stop: asyncio.Event) -> None:
        """Set ``run_stop`` (the shutdown event this run() was handed) when
        the worker is stopped or its switch is turned off."""
        while not run_stop.is_set():
            if entry.stop.is_set() or not self._enabled(entry):
                run_stop.set()
                return
            try:
                await asyncio.wait_for(entry.stop.wait(), timeout=OFF_RECHECK_SEC)
            except asyncio.TimeoutError:
                pass

    async def _longrun_loop(self, entry: _WorkerEntry) -> None:
        """§4.5 crash policy: restart run() with exponential backoff. Its
        on/off switch is followed while it runs: switched off, run()'s
        shutdown event is set and the worker shows "stopped" (no crash, no
        backoff); switched on again, run() starts again."""
        worker = entry.worker
        assert isinstance(worker, LongRunWorker)
        backoff = _LONGRUN_BACKOFF_INITIAL
        while not entry.stop.is_set():
            if not self._enabled(entry):
                entry.state = "stopped"
                await self._nap(entry, OFF_RECHECK_SEC)
                continue
            started = asyncio.get_running_loop().time()
            run_stop = asyncio.Event()
            watcher = asyncio.create_task(self._watch_switch(entry, run_stop),
                                          name=f"worker-switch:{entry.owner}:{worker.name}")
            try:
                entry.state = "running"
                await worker.run(run_stop)
                if entry.stop.is_set():
                    break
                if run_stop.is_set():
                    # Switched off: a clean stop, not a crash.
                    entry.state = "stopped"
                    backoff = _LONGRUN_BACKOFF_INITIAL
                    continue
                entry.last_error = "run() returned before shutdown was set"
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 — the safety-net restart
                if run_stop.is_set() and not entry.stop.is_set():
                    # It raised on its way out after being switched off.
                    entry.state = "stopped"
                    continue
                entry.last_error = str(e)
            finally:
                run_stop.set()
                watcher.cancel()
            entry.consecutive_failures += 1
            healthy_for = asyncio.get_running_loop().time() - started
            if healthy_for >= _LONGRUN_HEALTHY_RESET_SEC:
                backoff = _LONGRUN_BACKOFF_INITIAL
            entry.state = "backoff"
            entry.next_attempt_at = _now()
            log.warning(
                "long-run worker %s.%s stopped unexpectedly (%s) — "
                "restarting in %.0fs (failure #%d)",
                entry.owner, worker.name, entry.last_error, backoff,
                entry.consecutive_failures,
            )
            try:
                await asyncio.wait_for(entry.stop.wait(), timeout=backoff)
                break
            except asyncio.TimeoutError:
                backoff = min(backoff * 2, _LONGRUN_BACKOFF_CAP)
        entry.state = "stopped"

    def _online(self) -> bool:
        from domovoi.connectivity import current_probe

        probe = current_probe()
        return True if probe is None else bool(probe.online)

    def _fire_hook(self, hook: StartupHook, owner: str) -> None:
        async def _run() -> None:
            try:
                if hook.after:
                    dep = self._hook_done.setdefault(hook.after, asyncio.Event())
                    await dep.wait()
                if hook.requires_online and not self._online():
                    online_event = asyncio.Event()

                    async def _on_conn(event: Any) -> None:
                        payload = getattr(event, "payload", event) or {}
                        if isinstance(payload, dict) and payload.get("online"):
                            online_event.set()

                    sub = EVENTS.subscribe(
                        "core.connectivity_changed", _on_conn,
                        owner=f"_hook:{hook.name}",
                    )
                    try:
                        await online_event.wait()
                    finally:
                        EVENTS.unsubscribe(sub)
                with disk_activity.job(hook.name):
                    await hook.fn()
                hook.state = "fired"
            except Exception as e:  # noqa: BLE001 — a hook must never crash boot
                hook.state = "failed"
                hook.error = str(e)
                log.warning("startup hook %s failed: %s", hook.name, e)
            finally:
                self._hook_done.setdefault(hook.name, asyncio.Event()).set()

        task = asyncio.create_task(_run(), name=f"startup-hook:{hook.name}")
        running = self._hook_tasks.setdefault(owner, set())
        running.add(task)
        task.add_done_callback(running.discard)


WORKERS = WorkerRunner()
