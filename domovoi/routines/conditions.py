"""The if-conditions a routine or a step may ask about: a fixed set of
facts the house knows (domovoi/routines/model.py, ``CONDITION_KINDS``).

* ``time_between``  the household's wall clock is from ``start`` up to (not
  including) ``end``; an end before the start runs past midnight (20:00 to
  02:00).
* ``days``          today is one of the weekdays.
* ``music_playing`` / ``music_not_playing``  the room's music player is
  playing now (a room in a group answers for the group's player).
* ``talked_recently`` / ``quiet_recently``  someone has (or nobody has)
  talked to Domovoi, by voice or typed chat, in the last N hours. The house
  can't tell who is home (domovoi/house_facts.py says so plainly), so a
  routine doesn't pretend to: this is the closest thing it knows. A
  routine's own steps don't count.

A fact the house can't read right now (a music player not answering, the
database away) is read as NOT true, and the run's note says which one.
"""

from __future__ import annotations

import logging
from datetime import datetime, time
from typing import Any

from domovoi import household_time
from domovoi.routines import schedule as schedule_mod

log = logging.getLogger(__name__)

_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def in_window(now: time, start: str, end: str) -> bool:
    """Whether the wall time ``now`` is in [start, end); across midnight
    when ``end`` is before ``start``."""
    s = schedule_mod.parse_hhmm(start)
    e = schedule_mod.parse_hhmm(end)
    t = time(now.hour, now.minute)
    if s < e:
        return s <= t < e
    return t >= s or t < e


def describe(cond: dict[str, Any]) -> str:
    """The condition in words: "it's between 8 pm and 2 am"."""
    kind = cond.get("kind")
    if kind == "time_between":
        return f"it's between {_clock(cond['start'])} and {_clock(cond['end'])}"
    if kind == "days":
        names = [_WEEKDAYS[d] for d in cond.get("days") or []]
        return "it's " + _or(names)
    if kind == "music_playing":
        return f"music is playing in {_room(cond.get('room'))}"
    if kind == "music_not_playing":
        return f"no music is playing in {_room(cond.get('room'))}"
    hours = int(cond.get("hours") or 0)
    span = "the last hour" if hours == 1 else f"the last {hours} hours"
    if kind == "talked_recently":
        return f"someone has talked to Domovoi in {span}"
    return f"nobody has talked to Domovoi in {span}"


def _clock(hhmm: str) -> str:
    t = schedule_mod.parse_hhmm(hhmm)
    hour = t.hour % 12 or 12
    ampm = "am" if t.hour < 12 else "pm"
    return f"{hour}:{t.minute:02d} {ampm}" if t.minute else f"{hour} {ampm}"


def _or(words: list[str]) -> str:
    if len(words) <= 1:
        return "".join(words)
    return ", ".join(words[:-1]) + " or " + words[-1]


def _room(room: Any) -> str:
    from domovoi.handlers.shared.rooms import spoken_room

    if room in (None, "here"):
        return "the routine's room"
    return spoken_room(str(room))


async def music_is_playing(room_id: str) -> bool | None:
    """The room's player is playing now; None when it can't be read."""
    from domovoi import music_groups
    from domovoi.clients.mpd import own_player

    host = music_groups.host_of(room_id) or room_id
    try:
        client = own_player(host)
        if client is None:
            return False
        return (await client.state()) == "play"
    except Exception as e:  # noqa: BLE001 — not answering: unknown
        log.debug("routine condition: player of %s not answering: %s", host, type(e).__name__)
        return None


async def talked_within(hours: int) -> bool | None:
    """Someone talked to Domovoi (any turn but a routine's own) within
    ``hours``; None when the database can't say."""
    from sqlalchemy import text

    from domovoi.db.session import session_scope

    try:
        async with session_scope() as s:
            return bool((await s.execute(text(
                "SELECT EXISTS (SELECT 1 FROM conversation_log WHERE at > now() - make_interval(hours => :h) "
                "AND utterance_trigger IS DISTINCT FROM 'routine')"
            ), {"h": int(hours)})).scalar())
    except Exception as e:  # noqa: BLE001 — unknown
        log.warning("routine condition: conversation log unreadable: %s", type(e).__name__)
        return None


async def holds(
    cond: dict[str, Any], *, here_room: str | None, now: datetime | None = None,
) -> tuple[bool, str | None]:
    """``(true?, why unknown)`` for one condition. ``now`` is the aware
    instant (tests pin it); ``here_room`` is what "here" means for this run."""
    instant = now or household_time.utc_now()
    local = household_time.to_local(instant)
    kind = cond.get("kind")
    if kind == "time_between":
        return in_window(local.time(), cond["start"], cond["end"]), None
    if kind == "days":
        return local.weekday() in (cond.get("days") or []), None
    if kind in ("music_playing", "music_not_playing"):
        room = cond.get("room")
        if room in (None, "here"):
            room = here_room
        if not room:
            return False, "there was no room to check the music in"
        playing = await music_is_playing(room)
        if playing is None:
            return False, "the music player didn't answer"
        return (playing if kind == "music_playing" else not playing), None
    if kind in ("talked_recently", "quiet_recently"):
        talked = await talked_within(int(cond.get("hours") or 1))
        if talked is None:
            return False, "the house couldn't check"
        return (talked if kind == "talked_recently" else not talked), None
    return False, "the house can't check that"


async def all_hold(
    conds: list[dict[str, Any]], *, here_room: str | None, now: datetime | None = None,
) -> tuple[bool, str]:
    """``(all true?, the first that wasn't, in words)``."""
    for cond in conds:
        ok, why = await holds(cond, here_room=here_room, now=now)
        if not ok:
            said = f"This condition wasn't met: {describe(cond)}"
            if why:
                said += f" ({why})"
            return False, said + "."
    return True, ""
