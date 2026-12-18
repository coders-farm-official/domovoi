"""Routine schedules (1.6.0, domovoi/routines/schedule.py): the next time a
schedule runs, on the household's wall clock, through the awkward cases.

* daily / weekly / monthly, and "last day of the month";
* a monthly day the month doesn't have (the 31st in April, the 29th in a
  non-leap February) is skipped that month, never moved;
* clocks going forward: a time in the skipped hour runs once, at the same
  instant the house reads it (2:30 -> 3:30 on the new clock);
* clocks going back: a time in the repeated hour runs once, the first time;
* the next time is strictly after the one just run (no double run);
* the checks on what a person can save (model.check_schedule /
  check_condition) and the plain descriptions.

US Eastern from household_time_testkit (no tzdata on the Windows boxes).
"""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone

import pytest

from domovoi import household_time
from domovoi.routines import conditions, model
from domovoi.routines import schedule as sch
from domovoi.tests.household_time_testkit import EASTERN, at


def _local(instant: datetime) -> datetime:
    return household_time.to_local(instant)


def _utc(*wall: int) -> datetime:
    return datetime(*wall).replace(tzinfo=EASTERN).astimezone(timezone.utc)


def test_daily_runs_today_when_the_time_is_still_ahead() -> None:
    with at(2026, 6, 10, 21, 0) as now:
        nxt = sch.next_for({"time": "22:30", "repeat": "daily", "days": []}, now)
        assert _local(nxt) == datetime(2026, 6, 10, 22, 30)


def test_daily_runs_tomorrow_once_the_time_has_passed() -> None:
    with at(2026, 6, 10, 22, 31) as now:
        nxt = sch.next_for({"time": "22:30", "repeat": "daily", "days": []}, now)
        assert _local(nxt) == datetime(2026, 6, 11, 22, 30)


def test_the_next_time_is_strictly_after_the_one_just_run() -> None:
    """The scheduler asks for the time after the one it claimed: the same
    instant must never come back (that would run it twice)."""
    with at(2026, 6, 10, 22, 30) as now:
        nxt = sch.next_for({"time": "22:30", "repeat": "daily", "days": []}, now)
        assert nxt > now
        assert _local(nxt) == datetime(2026, 6, 11, 22, 30)


def test_weekly_picks_the_next_listed_weekday() -> None:
    # 2026-06-10 is a Wednesday.
    with at(2026, 6, 10, 9, 0) as now:
        s = {"time": "07:00", "repeat": "weekly", "days": [0, 4]}  # Mondays, Fridays
        assert _local(sch.next_for(s, now)) == datetime(2026, 6, 12, 7, 0)
        assert _local(sch.next_for(s, _utc(2026, 6, 12, 7, 0))) == datetime(2026, 6, 15, 7, 0)


def test_monthly_31st_skips_months_without_one() -> None:
    s = {"time": "09:00", "repeat": "monthly", "days": [31]}
    with at(2026, 3, 31, 10, 0) as now:
        # April and June have 30 days: the next 31st is in May.
        assert _local(sch.next_for(s, now)) == datetime(2026, 5, 31, 9, 0)
    with at(2026, 5, 31, 10, 0) as now:
        assert _local(sch.next_for(s, now)) == datetime(2026, 7, 31, 9, 0)


def test_monthly_29th_skips_february_outside_a_leap_year() -> None:
    s = {"time": "09:00", "repeat": "monthly", "days": [29]}
    with at(2027, 1, 30, 0, 0) as now:
        assert _local(sch.next_for(s, now)) == datetime(2027, 3, 29, 9, 0)
    with at(2028, 1, 30, 0, 0) as now:
        assert _local(sch.next_for(s, now)) == datetime(2028, 2, 29, 9, 0)


def test_last_day_of_the_month_follows_the_month() -> None:
    s = {"time": "20:00", "repeat": "monthly", "days": [sch.LAST_DAY]}
    with at(2026, 2, 1, 0, 0) as now:
        assert _local(sch.next_for(s, now)) == datetime(2026, 2, 28, 20, 0)
    with at(2026, 4, 1, 0, 0) as now:
        assert _local(sch.next_for(s, now)) == datetime(2026, 4, 30, 20, 0)
    with at(2028, 2, 1, 0, 0) as now:
        assert _local(sch.next_for(s, now)) == datetime(2028, 2, 29, 20, 0)


def test_the_31st_and_the_last_day_together_run_once_a_day() -> None:
    s = {"time": "20:00", "repeat": "monthly", "days": [31, sch.LAST_DAY]}
    with at(2026, 1, 31, 19, 0) as now:
        first = sch.next_for(s, now)
        assert _local(first) == datetime(2026, 1, 31, 20, 0)
        assert _local(sch.next_for(s, first)) == datetime(2026, 2, 28, 20, 0)


def test_spring_forward_a_skipped_time_runs_once_an_hour_later() -> None:
    """2026-03-08: 2:00 jumps to 3:00 in US Eastern. A 2:30 schedule runs
    at 3:30 on the new clock that night, once, and at 2:30 the next."""
    s = {"time": "02:30", "repeat": "daily", "days": []}
    with at(2026, 3, 8, 1, 0) as now:
        nxt = sch.next_for(s, now)
        assert _local(nxt) == datetime(2026, 3, 8, 3, 30)
        assert nxt - now == timedelta(hours=1, minutes=30)
        after = sch.next_for(s, nxt)
        assert _local(after) == datetime(2026, 3, 9, 2, 30)


def test_spring_forward_the_day_is_23_hours_for_a_morning_schedule() -> None:
    s = {"time": "07:00", "repeat": "daily", "days": []}
    first = _utc(2026, 3, 7, 7, 0)
    with at(2026, 3, 7, 7, 0):
        nxt = sch.next_for(s, first)
    assert _local_in(nxt) == datetime(2026, 3, 8, 7, 0)
    assert nxt - first == timedelta(hours=23)


def _local_in(instant: datetime) -> datetime:
    return instant.astimezone(EASTERN).replace(tzinfo=None)


def test_fall_back_a_repeated_time_runs_once_the_first_time() -> None:
    """2026-11-01: 2:00 goes back to 1:00. 1:30 happens twice; the routine
    runs at the first, and the next run is the following night."""
    s = {"time": "01:30", "repeat": "daily", "days": []}
    with at(2026, 11, 1, 0, 0) as now:
        first = sch.next_for(s, now)
        assert first == datetime(2026, 11, 1, 5, 30, tzinfo=timezone.utc)  # 1:30 EDT
        second = sch.next_for(s, first)
        # Not 6:30 UTC (1:30 EST, the second reading): the next night.
        assert second == datetime(2026, 11, 2, 6, 30, tzinfo=timezone.utc)


def test_fall_back_the_day_is_25_hours_for_an_evening_schedule() -> None:
    s = {"time": "22:00", "repeat": "daily", "days": []}
    first = _utc(2026, 10, 31, 22, 0)
    with at(2026, 10, 31, 22, 0):
        nxt = sch.next_for(s, first)
    assert nxt - first == timedelta(hours=25)


def test_the_soonest_of_several_schedules_wins() -> None:
    with at(2026, 6, 13, 6, 0) as now:  # a Saturday
        weekdays = {"time": "07:00", "repeat": "weekly", "days": [0, 1, 2, 3, 4]}
        weekends = {"time": "09:00", "repeat": "weekly", "days": [5, 6]}
        assert _local(sch.next_after([weekdays, weekends], now)) == datetime(2026, 6, 13, 9, 0)
        assert sch.next_after([], now) is None


def test_a_schedule_with_no_days_never_runs() -> None:
    with at(2026, 6, 13, 6, 0) as now:
        assert sch.next_for({"time": "07:00", "repeat": "weekly", "days": []}, now) is None


@pytest.mark.parametrize("bad", ["7", "7:5", "24:00", "07:60", "", None, "seven", "07:00:00"])
def test_a_time_must_look_like_a_clock(bad) -> None:
    with pytest.raises(model.RoutineError, match="07:30"):
        model.check_schedule({"time": bad, "repeat": "daily"}, 1)


def test_saved_schedules_are_cleaned() -> None:
    assert model.check_schedule({"time": "7:05", "repeat": "daily", "days": [3]}, 1) == {
        "time": "07:05", "repeat": "daily", "days": []}
    assert model.check_schedule({"time": "07:05", "repeat": "weekly", "days": [4, 0, 4]}, 1)["days"] == [0, 4]
    assert model.check_schedule({"time": "07:05", "repeat": "monthly", "days": [-1, 15]}, 1)["days"] == [-1, 15]
    for bad in ([], [7], [-2], [True], ["1"]):
        with pytest.raises(model.RoutineError):
            model.check_schedule({"time": "07:05", "repeat": "weekly" if bad != [-2] else "monthly",
                                  "days": bad}, 1)
    with pytest.raises(model.RoutineError):
        model.check_schedule({"time": "07:05", "repeat": "monthly", "days": [32]}, 1)
    with pytest.raises(model.RoutineError):
        model.check_schedule({"time": "07:05", "repeat": "hourly"}, 1)


def test_schedules_read_plainly() -> None:
    assert sch.describe({"time": "22:00", "repeat": "daily", "days": []}) == "Every day at 10 pm"
    assert sch.describe({"time": "07:30", "repeat": "weekly", "days": [0, 1, 2, 3, 4]}) == "Weekdays at 7:30 am"
    assert sch.describe({"time": "09:00", "repeat": "weekly", "days": [5, 6]}) == "Weekends at 9 am"
    assert sch.describe({"time": "12:00", "repeat": "weekly", "days": [0, 4]}) == "Mondays and Fridays at 12 pm"
    assert (sch.describe({"time": "00:15", "repeat": "monthly", "days": [1, 22, -1]})
            == "On the 1st, the 22nd and the last day of the month at 12:15 am")


# ─── Conditions on the clock ────────────────────────────────────────────


def test_a_time_window_can_run_past_midnight() -> None:
    assert conditions.in_window(time(23, 0), "20:00", "02:00")
    assert conditions.in_window(time(1, 59), "20:00", "02:00")
    assert not conditions.in_window(time(2, 0), "20:00", "02:00")
    assert not conditions.in_window(time(19, 59), "20:00", "02:00")
    assert conditions.in_window(time(9, 0), "09:00", "17:00")
    assert not conditions.in_window(time(17, 0), "09:00", "17:00")


async def test_clock_conditions_read_the_household_clock() -> None:
    with at(2026, 6, 13, 23, 30) as now:  # a Saturday night, Eastern
        assert (await conditions.holds({"kind": "time_between", "start": "20:00", "end": "02:00"},
                                       here_room=None, now=now))[0]
        assert (await conditions.holds({"kind": "days", "days": [5]}, here_room=None, now=now))[0]
        assert not (await conditions.holds({"kind": "days", "days": [6]}, here_room=None, now=now))[0]
        ok, why = await conditions.all_hold([{"kind": "days", "days": [0, 1]}], here_room=None, now=now)
        assert not ok and why == "This condition wasn't met: it's Monday or Tuesday."


async def test_a_music_condition_with_no_room_is_not_met_and_says_why() -> None:
    ok, why = await conditions.holds({"kind": "music_playing", "room": "here"}, here_room=None)
    assert not ok and "no room" in why


def test_conditions_are_a_closed_set() -> None:
    with pytest.raises(model.RoutineError):
        model.check_condition({"kind": "python", "code": "1"}, "Condition 1")
    with pytest.raises(model.RoutineError):
        model.check_condition({"kind": "time_between", "start": "08:00", "end": "08:00"}, "c")
    with pytest.raises(model.RoutineError):
        model.check_condition({"kind": "talked_recently", "hours": 0}, "c")
    with pytest.raises(model.RoutineError):
        model.check_condition({"kind": "music_playing", "room": "every room"}, "c")
    assert model.check_condition({"kind": "music_playing"}, "c") == {"kind": "music_playing", "room": "here"}
    assert model.check_condition({"kind": "quiet_recently", "hours": 8, "extra": 1}, "c") == {
        "kind": "quiet_recently", "hours": 8}
