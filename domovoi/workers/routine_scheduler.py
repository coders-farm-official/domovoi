from __future__ import annotations

from typing import Any

from domovoi.workers.base import Worker


class RoutineScheduler(Worker):
    """Runs scheduled routines (1.6.0, domovoi/routines/scheduler.py has
    the rules: a time runs at most once, a time missed while the house was
    off is noted and skipped, never replayed). Also keeps the voice
    trigger table fresh.

    The same runner and the same shape as the timer watcher: a DB poll
    that runs under stubs too."""

    name = "routine_scheduler"
    enabled_setting = None
    interval_setting = "routine_scheduler_interval_sec"
    stub_suppressed = False

    def __init__(self, *, app: Any | None = None) -> None:
        self.app = app

    async def tick(self) -> int:
        from domovoi.routines import scheduler

        return await scheduler.tick(self.app)
