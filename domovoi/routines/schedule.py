"""When a routine's schedule comes round: pure arithmetic on the
household's wall clock (domovoi/household_time.py), no I/O.

A schedule is a time of day plus which days:

* ``daily``   every day;
* ``weekly``  the listed weekdays (0 = Monday … 6 = Sunday);
* ``monthly`` the listed days of the month (1 … 31), or ``-1`` for the
  last day of the month.

The rules for the awkward cases, said plainly in the user docs:

* **Months without the day.** A monthly schedule on the 31st (or the
  29th/30th) is skipped in a month that has no such day; it does not move
  to the last day. Pick "last day of the month" (``-1``) for that.
* **Clocks going forward.** A time the clock skips (2:30 on the night 2:00
  jumps to 3:00) runs at the same instant the house reads it as: 3:30 on
  the new clock, once (``household_time.to_utc``'s rule).
* **Clocks going back.** A time the clock passes twice (1:30 on the night
  2:00 goes back to 1:00) runs once, the first time.

:func:`next_after` is strictly after ``after``: a run claimed at its time
never comes out as its own next time, which (with the claim in
domovoi/routines/store.py) is what keeps a schedule from running twice.
"""

from __future__ import annotations

import calendar
from datetime import date, datetime, time, timedelta
from typing import Any, Iterable

from domovoi import household_time

#: How far ahead a next time is looked for. A monthly schedule on the 31st
#: is at most two months away; a year covers every schedule there is.
_HORIZON_DAYS = 400

REPEATS = ("daily", "weekly", "monthly")
LAST_DAY = -1


def parse_hhmm(value: str) -> time:
    """"07:05" -> time(7, 5). ValueError for anything else."""
    text = str(value or "").strip()
    parts = text.split(":")
    if len(parts) != 2 or not all(p.isdigit() for p in parts) or len(parts[1]) != 2:
        raise ValueError("a time looks like 07:30")
    hour, minute = int(parts[0]), int(parts[1])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError("a time looks like 07:30")
    return time(hour, minute)


def runs_on(schedule: dict[str, Any], day: date) -> bool:
    """Whether ``schedule`` has a run on the calendar date ``day``."""
    repeat = schedule.get("repeat")
    days = schedule.get("days") or []
    if repeat == "daily":
        return True
    if repeat == "weekly":
        return day.weekday() in days
    if repeat == "monthly":
        last = calendar.monthrange(day.year, day.month)[1]
        return day.day in days or (LAST_DAY in days and day.day == last)
    return False


def _candidates(schedule: dict[str, Any], start: date) -> Iterable[datetime]:
    at = parse_hhmm(schedule["time"])
    for offset in range(_HORIZON_DAYS):
        day = start + timedelta(days=offset)
        if runs_on(schedule, day):
            yield datetime.combine(day, at)


def next_for(schedule: dict[str, Any], after: datetime) -> datetime | None:
    """The first run of ``schedule`` strictly after the aware instant
    ``after``, as an aware UTC instant; None when it never runs (no days)."""
    # A day early: the household's date at ``after`` may be behind the UTC
    # one, and a wall time on that date can still be after ``after``.
    start = household_time.to_local(after).date() - timedelta(days=1)
    for local in _candidates(schedule, start):
        instant = household_time.to_utc(local)
        if instant > after:
            return instant
    return None


def next_after(schedules: Iterable[dict[str, Any]], after: datetime) -> datetime | None:
    """The soonest next run over all ``schedules`` (see :func:`next_for`)."""
    best: datetime | None = None
    for sch in schedules:
        nxt = next_for(sch, after)
        if nxt is not None and (best is None or nxt < best):
            best = nxt
    return best


_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def _ordinal(n: int) -> str:
    if 10 <= n % 100 <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _clock(value: str) -> str:
    t = parse_hhmm(value)
    hour = t.hour % 12 or 12
    ampm = "am" if t.hour < 12 else "pm"
    return f"{hour}:{t.minute:02d} {ampm}" if t.minute else f"{hour} {ampm}"


def describe(schedule: dict[str, Any]) -> str:
    """"Every day at 10 pm", "Mondays and Fridays at 7:30 am", "On the 1st
    and the last day of the month at 9 am"."""
    when = _clock(schedule["time"])
    repeat = schedule.get("repeat")
    days = list(schedule.get("days") or [])
    if repeat == "daily":
        return f"Every day at {when}"
    if repeat == "weekly":
        names = [_WEEKDAYS[d] + "s" for d in sorted(days)]
        if sorted(days) == [0, 1, 2, 3, 4]:
            return f"Weekdays at {when}"
        if sorted(days) == [5, 6]:
            return f"Weekends at {when}"
        return f"{_join(names)} at {when}"
    parts = [f"the {_ordinal(d)}" for d in sorted(d for d in days if d > 0)]
    if LAST_DAY in days:
        parts.append("the last day")
    return f"On {_join(parts)} of the month at {when}"


def _join(words: list[str]) -> str:
    if len(words) <= 1:
        return "".join(words)
    return ", ".join(words[:-1]) + " and " + words[-1]
