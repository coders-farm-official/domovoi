"""Scheduled routines: one tick of the routine scheduler
(domovoi/workers/routine_scheduler.py, on the same worker runner as the
timers and reminders).

Each tick:

1. reads the routines whose ``next_run_at`` has come;
2. for each, works out the time after this one and CLAIMS the run
   (``store.claim``: an UPDATE that only one caller can win), so a time is
   run at most once — across a restart, a second core, or a tick that
   overlaps the last;
3. runs it, unless the time is more than :data:`MISSED_AFTER_SEC` old.
   Then the house was off, asleep or stuck when it came: the run is
   skipped and logged as ``missed`` ("Missed at 7:00 am: the house wasn't
   running then."), never replayed late. Several missed times in a row
   (the house was off for days) make one ``missed`` line, for the latest;
4. refreshes the voice trigger table (so a routine changed by any way is
   picked up within a tick).

A run is started in the background so a slow routine never holds up the
tick (or another routine due at the same minute).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import Any

from domovoi import household_time
from domovoi.routines import runner, store, triggers
from domovoi.routines import schedule as schedule_mod

log = logging.getLogger(__name__)

#: A scheduled time older than this when the scheduler sees it was missed.
MISSED_AFTER_SEC = 300.0

_tasks: set[asyncio.Task] = set()


def _clock_words(instant: datetime) -> str:
    local = household_time.to_local(instant)
    hour = local.hour % 12 or 12
    ampm = "am" if local.hour < 12 else "pm"
    clock = f"{hour}:{local.minute:02d} {ampm}"
    return f"{clock} on {local.strftime('%A')} {local.day} {local.strftime('%B')}"


async def tick(app: Any, *, now: datetime | None = None, wait: bool = False) -> int:
    """One look; returns how many runs were started. ``wait`` (tests):
    finish the runs before returning."""
    now = now or household_time.utc_now()
    started = 0
    try:
        due = await store.due(now)
    except Exception as e:  # noqa: BLE001 — try again next tick
        log.warning("routine scheduler: couldn't read routines: %s", type(e).__name__)
        return 0
    for routine in due:
        was = datetime.fromisoformat(routine["next_run_at"])
        schedules = (routine.get("definition") or {}).get("schedules") or []
        then = schedule_mod.next_after(schedules, now)
        if not await store.claim(routine["id"], was, then):
            continue  # another tick or core took it
        late = (now - was).total_seconds()
        if late > MISSED_AFTER_SEC:
            await store.record_run(
                routine["id"], trigger="schedule", room_id=None, scheduled_for=was,
                started_at=now, result="missed",
                detail=f"Missed at {_clock_words(was)}: the house wasn't running then, "
                       "so it wasn't run late.",
                steps=[],
            )
            log.info("routine %s: scheduled %s missed (%.0f s late)", routine["id"], was, late)
            continue
        coro = runner.run(routine, app=app, trigger="schedule", scheduled_for=was)
        started += 1
        if wait:
            await coro
        else:
            task = asyncio.create_task(coro, name=f"routine-{routine['id']}")
            _tasks.add(task)
            task.add_done_callback(_tasks.discard)
    await triggers.refresh()
    return started


async def drain() -> None:
    """Wait for runs still going (tests, shutdown)."""
    while _tasks:
        await asyncio.gather(*list(_tasks), return_exceptions=True)


def missed_window() -> timedelta:
    return timedelta(seconds=MISSED_AFTER_SEC)
