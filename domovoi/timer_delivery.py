"""House-wide delivery of timers and reminders (owner decision 2026-09-30).

When a timer or a reminder goes off, EVERY online satellite announces it —
the room it was set in, and every other room that has not turned on "Only
reminders for this device" (a row in V018's ``timer_own_only_rooms``). The
phone and the dashboard notify from the same record. Plain timers follow
the same rule as reminders.

Before this, a due timer was deleted and spoken once, in its own room, if
that room was connected and idle at that instant; a room mid-reply, a
satellite still reconnecting after a core restart, or a reminder set from
the app with no room meant nobody heard it and nothing said so.

The pieces:

* **The ledger** (:class:`FireLedger`, V018). Each watcher tick moves every
  due ``timers`` row into ``timer_fires`` in ONE transaction, with one
  ``timer_fire_deliveries`` row per room it is going to. Every later step
  (a room's announcement starting, ending, being skipped) is a short
  transaction of its own, and every write NOTIFYs ``timer_fires_changed``
  for the web. Without V018 the core logs one warning and keeps the same
  state in memory (:class:`MemoryFireLedger`): a missing migration never
  stops a timer from firing.

* **The coordinator** (:class:`TimerDelivery`). One task per (fire, room).
  A busy room is waited for (``StreamSession.announce_block``): a reply, a
  capture, a call, a wake-word recording, an announcement already playing.
  The softer holds (just connected, a follow-up question pending, the reply
  just finished) are honoured for ``timer_announce_busy_wait_sec``. A busy
  room is never skipped: after ``timer_announce_max_wait_sec`` it is
  interrupted (``StreamSession.make_way_for_alarm``: the reply or other
  announcement is stopped, an open command capture is ended and thrown away
  unheard, with a line after the alarm saying so, a wake-word recording
  asks again for the clip the line lands in) and told. A device that would
  refuse the line anyway is left alone. A satellite that is stuck (it cannot
  be interrupted, or the line does not go out within ``ANNOUNCE_STUCK_SEC``,
  speech synthesis not counted: that fails as TTS) has its connection closed
  and another speaker of the same room says it; with none,
  the line is said when it comes back. A call is its own case: the fire
  waits ``CALL_WAIT_SEC`` for it to end, then is said over it
  (``announce(over_call=True)``), and time spent in a call does not count
  towards the wait above. (``busy_timeout`` is only in older history.) A room
  that is offline, or reconnects, gets the fire if it (re)connects within
  ``timer_offline_grace_sec`` — counted from when the server accepts
  satellites again after a restart, so a timer due while the core was down
  is announced once the rooms are back.

* **Never twice in one room.** A room's row is claimed (pending → sending)
  before a single frame is sent, a late joiner is added with ON CONFLICT DO
  NOTHING, and only an announcement that never reached the satellite
  (``AnnounceNotStarted``) goes back to pending.

* **A stop never loses one.** Once the core is shutting down
  (:func:`domovoi.lifecycle.shutting_down`, true from the moment SIGTERM
  lands) the watcher pops nothing more — due timers stay in ``timers`` for
  the next boot — and no delivery claims a room: its row stays pending, and
  the next boot resumes it (:meth:`TimerDelivery.resume_unsettled`) when the
  room reconnects. An announcement whose socket closed before its first
  frame is ``AnnounceNotStarted`` and goes back to pending the same way;
  only one already playing is recorded as it ended.

* **Acknowledged means done.** "Stop the timer" right after one went off
  (:func:`ack_recent_fire`) stamps the fire: no room that joins later is
  added, and no other room's waiting announcement starts — except the
  origin's own, which only the origin room can stop (owner rule: "the
  origin room always announces its own").

* **Only a paired satellite hears the house.** A socket the core accepted
  with no pairing token (strict pairing off) announces the timers set in
  its own room and nothing else: a device on the LAN that names itself a
  new room must not receive every room's reminder words. Nor does such a
  room speak to the house: a timer or reminder set there is announced
  there only.

* **Only a satellite that plays announcements gets one.** A device whose
  hello declared ``supports`` without ``announce_after_session_end``
  (domovoi/satellite_abilities.py) is never added for another room's
  fire, and a fire set in its own room is recorded ``failed`` /
  ``unsupported`` there instead of waited on. Every Pi takes them, as
  before.

The wording (:func:`fire_line`): the origin room hears today's line ("Your
10 minute timer is done." / "Reminder: call mom"); every other room hears
where it came from ("From the garage: Your 10 minute timer is done." /
"Reminder from the garage: call mom"), and a line spoken 90 s or more late
says so.

Reminder words are household speech: they are stored in the database only
(``base_text`` / ``spoken_text``), and none of the log lines added here
carries them. The two pre-existing "timer fired" lines are kept exactly —
the owner's journal greps rely on them.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from domovoi.friend_houses import messages as wake_words
from domovoi import lifecycle, room_devices
from domovoi.config import settings
from domovoi.db.repositories import (
    TIMER_FIRES_CHANGED_CHANNEL,
    TimerRepository,
    notify_timers_changed,
    utcnow,
)
from domovoi.db.session import session_scope
from domovoi.events import EVENTS, EventBus
from domovoi.satellite_abilities import session_abilities
from domovoi.workers.timer_watcher import _duration_adjective, _timer_subject

log = logging.getLogger(__name__)
# The two "timer fired" lines keep the watcher's logger name: the owner's
# journal greps and the existing tests key on it.
_FIRED_LOG = logging.getLogger("domovoi.workers.timer_watcher")

# A line spoken this long after its due time says how late it is.
LATE_AFTER_SEC = 90.0
# Fires younger than this when the core restarts are picked up again.
RESUME_WITHIN_SEC = 600.0
# "Stop the timer" this soon after a fire was spoken in the room
# acknowledges it instead of cancelling anything.
ACK_WITHIN_SEC = 30
# A fire whose announcement is still waiting in this room (or that went off
# here) counts as "just went off" for this long: a busy room's own
# announcement can wait minutes while the phone has already rung.
ACK_PENDING_WITHIN_SEC = 600
# A first-sentence TTS failure is retried after this long, at most this
# many attempts in all (per fire and room, across reconnects).
TTS_RETRY_SEC = 5.0
TTS_MAX_ATTEMPTS = 3
# A ledger write that fails (a database blip) is tried again this often:
# until the room's hard cap for a claim, and for at least this long for the
# write that records how a room's announcement ended.
LEDGER_RETRY_SEC = 1.0
LEDGER_FINISH_BUDGET_SEC = 30.0
# A timer or reminder in a room on a call waits this long for the call to
# end, then is said over it.
CALL_WAIT_SEC = 45.0
# Past the longest wait, a delivery that has only just had its turn still
# gives the room this long to fall quiet on its own (the alarm before it is
# still playing) before it interrupts.
INTERRUPT_GRACE_SEC = 10.0
# An announcement that has not finished going out after this long means the
# satellite is stuck (frames normally go out far faster than they play).
ANNOUNCE_STUCK_SEC = 120.0
# How long a stuck announcement, or a stuck socket, gets to let go.
STUCK_CANCEL_SEC = 2.0
# While V018 is missing the core looks for it again this often.
PROBE_RETRY_SEC = 600.0
# The retention prune runs at most this often.
PRUNE_EVERY_SEC = 3600.0

MISSING_V018_WARNING = (
    "timer_fires missing — run Flyway (V018); timers still fire but nothing is recorded"
)

HEARD_OUTCOMES = ("spoken", "interrupted")
LIVE_OUTCOMES = ("pending", "sending")
TERMINAL_OUTCOMES = frozenset(
    {"spoken", "interrupted", "failed", "offline", "busy_timeout", "cancelled"}
)
_WARN_OUTCOMES = frozenset({"offline", "busy_timeout", "failed"})

# (room_id, is_origin, outcome, detail)
DeliveryRow = tuple[str, bool, str, "str | None"]
# (room_id, is_origin, detail) — what targets_for hands pop_due
TargetRow = tuple[str, bool, "str | None"]


class AnnounceNotStarted(RuntimeError):
    """``StreamSession.announce`` sent nothing to the satellite: the room
    started a turn (``reason='responding'``), started listening or a call
    (``'capturing'`` / ``'recording'`` / ``'in_call'``, for a caller that
    defers to a capture), the first sentence would not synthesize or
    came out silent (``reason='tts_failed'``), or the socket was already
    gone when the first frame went out (``reason='send_failed'`` — a core
    shutdown closes every satellite socket before its teardown). Safe to
    try again — except ``reason='unsupported'``: the room's device never
    declared announcements, so waiting will not change the answer."""

    def __init__(self, message: str, *, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


class AnnounceInterrupted(RuntimeError):
    """The announcement had started playing when the room's own capture
    (a wake word, a barge-in) cut it off. Counts as heard; never retried."""


class _Stuck(Exception):
    """The satellite can be neither interrupted nor spoken to."""


def _retrieve(task: asyncio.Task[Any]) -> None:
    if not task.cancelled():
        task.exception()


# ─── Wording ─────────────────────────────────────────────────────────────


def spoken_room(room_id: str) -> str:
    """A room id as it is said aloud: ``living-room`` → ``living room``."""
    return room_id.replace("-", " ").replace("_", " ").strip()


def is_target(room_id: str, origin_room_id: str | None, own_only: set[str]) -> bool:
    """Whether ``room_id`` announces a fire set in ``origin_room_id``: its
    own always, anybody's unless the room turned on "Only reminders for
    this device"."""
    return room_id == origin_room_id or room_id not in own_only


def lateness_phrase(late_sec: float) -> str | None:
    """``None`` under 90 s late; else "N minute(s) ago" below an hour and
    "N hour(s) ago" from there (both rounded down, never "0 minutes")."""
    if late_sec < LATE_AFTER_SEC:
        return None
    if late_sec < 3600:
        minutes = max(1, int(late_sec // 60))
        return f"{minutes} minute{'s' if minutes != 1 else ''} ago"
    hours = int(late_sec // 3600)
    return f"{hours} hour{'s' if hours != 1 else ''} ago"


# The label of a reminder set with no task: "10 minute reminder", "6 PM
# reminder", "7 AM alarm" (handlers/reminder.py). Its fired line names it.
_NO_TASK_LABEL_RE = re.compile(r"\S (?:reminder|alarm)$")


def fire_line(
    kind: str,
    *,
    label: str | None,
    message: str | None,
    duration_sec: int,
    origin_room_id: str | None,
    target_room_id: str,
    late_sec: float,
) -> str:
    """What ``target_room_id`` says when a timer or reminder set in
    ``origin_room_id`` goes off (contract §3.1 R2).

    The origin room — and every room, for one set with no room — hears
    today's line; any other room hears the room it came from first. From
    90 s late the line says how late it is."""
    late = lateness_phrase(late_sec)
    elsewhere = origin_room_id is not None and target_room_id != origin_room_id
    origin = spoken_room(origin_room_id) if elsewhere and origin_room_id else ""
    if kind == "reminder":
        words = message or ""
        if not words.strip():
            if label and _NO_TASK_LABEL_RE.search(label):
                # What the reminder handler named it: "10 minute reminder",
                # "6 PM reminder" (a clock time), "7 AM alarm".
                core = f"Here's your {label.strip()}"
            else:
                adjective = _duration_adjective(duration_sec)
                core = f"Here's your {adjective} reminder" if adjective else "Here's your reminder"
            line = f"{core}, from {late}." if late else f"{core}."
            return f"From the {origin}: {line}" if elsewhere else line
        if elsewhere:
            if late:
                return f"Reminder from the {origin}, {late}: {words}"
            return f"Reminder from the {origin}: {words}"
        return f"Reminder from {late}: {words}" if late else f"Reminder: {words}"
    subject = _timer_subject(label, duration_sec)
    line = f"{subject} went off {late}." if late else f"{subject} is done."
    return f"From the {origin}: {line}" if elsewhere else line


# ─── The ledger ──────────────────────────────────────────────────────────


@dataclass(frozen=True)
class FireRecord:
    fire_id: int            # MemoryFireLedger: negative, decreasing from -1
    timer_id: int
    kind: str               # 'timer' | 'reminder'
    label: str | None
    message: str | None
    origin_room_id: str | None
    created_at: datetime
    due_at: datetime
    fired_at: datetime
    base_text: str

    @property
    def duration_sec(self) -> int:
        return round((self.due_at - self.created_at).total_seconds())


def _kind(message: str | None) -> str:
    # Everywhere: a fire is a reminder iff it has a message, even an empty
    # one (forward compatibility with the reminder-parse fix).
    return "reminder" if message is not None else "timer"


def _base_text(
    label: str | None, message: str | None, origin: str | None,
    created_at: datetime, due_at: datetime,
) -> str:
    return fire_line(
        _kind(message), label=label, message=message,
        duration_sec=round((due_at - created_at).total_seconds()),
        origin_room_id=origin, target_room_id=origin or "", late_sec=0.0,
    )


async def _notify_fires(s: AsyncSession, payload: str) -> None:
    await s.execute(
        text("SELECT pg_notify(:channel, :payload)"),
        {"channel": TIMER_FIRES_CHANGED_CHANNEL, "payload": payload},
    )


async def _probe_v018() -> bool:
    """Whether all three V018 tables exist. Raises when the database is
    unreachable (the caller decides what that means)."""
    async with session_scope() as s:
        row = (
            await s.execute(
                text(
                    "SELECT to_regclass('public.timer_fires') IS NOT NULL "
                    "AND to_regclass('public.timer_fire_deliveries') IS NOT NULL "
                    "AND to_regclass('public.timer_own_only_rooms') IS NOT NULL"
                )
            )
        ).scalar()
    return bool(row)


_FIRE_COLUMNS = (
    "id, timer_id, kind, label, message, origin_room_id, created_at, due_at, "
    "fired_at, base_text"
)


def _record(row: Any) -> FireRecord:
    return FireRecord(
        fire_id=int(row[0]), timer_id=int(row[1]), kind=row[2], label=row[3],
        message=row[4], origin_room_id=row[5], created_at=row[6], due_at=row[7],
        fired_at=row[8], base_text=row[9],
    )


class FireLedger:
    """The V018-backed ledger. Every method is its own short transaction;
    every write that changed something NOTIFYs ``timer_fires_changed``."""

    async def pop_due(
        self, targets_for: Callable[[str | None, set[str]], list[TargetRow]],
    ) -> list[tuple[FireRecord, list[DeliveryRow]]]:
        """Move every due timer into the ledger, atomically: the DELETE from
        ``timers`` and the INSERTs here commit together or not at all (a
        failure leaves the timers due for the next tick)."""
        try:
            async with session_scope() as s:
                popped = (
                    await s.execute(
                        text(
                            "DELETE FROM timers WHERE expires_at <= NOW() "
                            "RETURNING id, label, message, room_id, created_at, expires_at"
                        )
                    )
                ).all()
                if not popped:
                    return []
                # Due order: two fires for one room are announced in it one
                # after the other, earliest first.
                popped = sorted(popped, key=lambda r: (r[5], r[0]))
                own_only = {
                    r[0] for r in (
                        await s.execute(text("SELECT room_id FROM timer_own_only_rooms"))
                    ).all()
                }
                out: list[tuple[FireRecord, list[DeliveryRow]]] = []
                for tid, label, message, room_id, created_at, expires_at in popped:
                    base = _base_text(label, message, room_id, created_at, expires_at)
                    inserted = (
                        await s.execute(
                            text(
                                """
                                INSERT INTO timer_fires
                                    (timer_id, kind, label, message, origin_room_id,
                                     created_at, due_at, base_text)
                                VALUES (:tid, :kind, :label, :message, :origin,
                                        :created_at, :due_at, :base)
                                RETURNING id, fired_at
                                """
                            ),
                            {
                                "tid": int(tid), "kind": _kind(message), "label": label,
                                "message": message, "origin": room_id,
                                "created_at": created_at, "due_at": expires_at,
                                "base": base,
                            },
                        )
                    ).one()
                    rec = FireRecord(
                        fire_id=int(inserted[0]), timer_id=int(tid), kind=_kind(message),
                        label=label, message=message, origin_room_id=room_id,
                        created_at=created_at, due_at=expires_at, fired_at=inserted[1],
                        base_text=base,
                    )
                    rows: list[DeliveryRow] = []
                    for target, is_origin, detail in targets_for(room_id, own_only):
                        await s.execute(
                            text(
                                """
                                INSERT INTO timer_fire_deliveries
                                    (fire_id, room_id, is_origin, detail)
                                VALUES (:fid, :room, :origin, :detail)
                                """
                            ),
                            {"fid": rec.fire_id, "room": target, "origin": is_origin,
                             "detail": detail},
                        )
                        rows.append((target, is_origin, "pending", detail))
                    out.append((rec, rows))
                await notify_timers_changed(s, "fired")
                await _notify_fires(s, ",".join(str(r.fire_id) for r, _ in out))
                return out
        except Exception as e:
            log.warning(
                "timer fires: recording the due timers failed; they stay due "
                "for the next tick: %s", e,
            )
            raise

    async def own_only_rooms(self) -> set[str]:
        async with session_scope() as s:
            rows = (await s.execute(text("SELECT room_id FROM timer_own_only_rooms"))).all()
        return {r[0] for r in rows}

    async def _write(self, fire_id: int, sql: str, params: dict[str, Any]) -> bool:
        """Run one UPDATE/INSERT ... RETURNING 1; NOTIFY when it changed a row."""
        async with session_scope() as s:
            changed = (await s.execute(text(sql), params)).first() is not None
            if changed:
                await _notify_fires(s, str(fire_id))
        return changed

    async def add_target(self, fire_id: int, room_id: str, is_origin: bool) -> bool:
        """Add a late joiner. Nothing is added once someone acknowledged
        the fire: "stop the timer" means nobody else needs to hear it (a
        satellite back from a Wi-Fi drop, or every room after a restart)."""
        return await self._write(
            fire_id,
            """
            INSERT INTO timer_fire_deliveries (fire_id, room_id, is_origin)
            SELECT CAST(:f AS bigint), CAST(:r AS text), CAST(:o AS boolean)
             WHERE CAST(:o AS boolean)
                OR NOT EXISTS (SELECT 1 FROM timer_fires
                                WHERE id = :f AND acked_at IS NOT NULL)
            ON CONFLICT (fire_id, room_id) DO NOTHING
            RETURNING 1
            """,
            {"f": fire_id, "r": room_id, "o": is_origin},
        )

    async def claim(self, fire_id: int, room_id: str) -> bool:
        """pending → sending, or False. A room other than the origin whose
        row is still waiting when the fire has been acknowledged is
        cancelled instead (it lost a race with the acknowledgement)."""
        async with session_scope() as s:
            cancelled = (
                await s.execute(
                    text(
                        """
                        UPDATE timer_fire_deliveries d
                           SET outcome = 'cancelled',
                               detail = 'acknowledged:' || COALESCE(f.acked_by, ''),
                               finished_at = now()
                          FROM timer_fires f
                         WHERE f.id = d.fire_id AND d.fire_id = :f AND d.room_id = :r
                           AND d.outcome = 'pending' AND NOT d.is_origin
                           AND f.acked_at IS NOT NULL
                        RETURNING 1
                        """
                    ),
                    {"f": fire_id, "r": room_id},
                )
            ).first() is not None
            if cancelled:
                await _notify_fires(s, str(fire_id))
                return False
            claimed = (
                await s.execute(
                    text(
                        """
                        UPDATE timer_fire_deliveries
                           SET outcome = 'sending', started_at = now(),
                               attempts = attempts + 1
                         WHERE fire_id = :f AND room_id = :r AND outcome = 'pending'
                           AND (is_origin OR NOT EXISTS (
                                   SELECT 1 FROM timer_fires
                                    WHERE id = :f AND acked_at IS NOT NULL))
                        RETURNING 1
                        """
                    ),
                    {"f": fire_id, "r": room_id},
                )
            ).first() is not None
            if claimed:
                await _notify_fires(s, str(fire_id))
        return claimed

    async def release(
        self, fire_id: int, room_id: str, detail: str, *, count_attempt: bool,
    ) -> None:
        # The claim counted an attempt; a release that must not count one
        # (a turn started under us) gives it back.
        await self._write(
            fire_id,
            """
            UPDATE timer_fire_deliveries
               SET outcome = 'pending', detail = :d, started_at = NULL,
                   attempts = CASE WHEN :count THEN attempts
                                   ELSE GREATEST(attempts - 1, 0) END
             WHERE fire_id = :f AND room_id = :r AND outcome = 'sending'
            RETURNING 1
            """,
            {"f": fire_id, "r": room_id, "d": detail, "count": count_attempt},
        )

    async def finish(
        self, fire_id: int, room_id: str, outcome: str, detail: str | None,
        spoken_text: str | None = None,
    ) -> bool:
        """Record a room's final outcome. Only a live row (pending or
        sending) changes: an outcome already recorded — a room acknowledged
        elsewhere, say — is never overwritten. True when it changed."""
        return await self._write(
            fire_id,
            """
            UPDATE timer_fire_deliveries
               SET outcome = :o, detail = :d, finished_at = now(),
                   spoken_text = COALESCE(:t, spoken_text)
             WHERE fire_id = :f AND room_id = :r AND outcome IN ('pending', 'sending')
            RETURNING 1
            """,
            {"f": fire_id, "r": room_id, "o": outcome, "d": detail, "t": spoken_text},
        )

    async def note_detail(self, fire_id: int, room_id: str, detail: str) -> None:
        await self._write(
            fire_id,
            """
            UPDATE timer_fire_deliveries SET detail = :d
             WHERE fire_id = :f AND room_id = :r AND outcome = 'pending'
               AND detail IS DISTINCT FROM :d
            RETURNING 1
            """,
            {"f": fire_id, "r": room_id, "d": detail},
        )

    async def rows(self, fire_id: int) -> list[DeliveryRow]:
        async with session_scope() as s:
            result = (
                await s.execute(
                    text(
                        """
                        SELECT room_id, is_origin, outcome, detail
                          FROM timer_fire_deliveries
                         WHERE fire_id = :f
                         ORDER BY is_origin DESC, room_id
                        """
                    ),
                    {"f": fire_id},
                )
            ).all()
        return [(r[0], bool(r[1]), r[2], r[3]) for r in result]

    async def settle(self, fire_id: int) -> str | None:
        """Mark the fire settled; returns who acknowledged it (or None)."""
        async with session_scope() as s:
            row = (
                await s.execute(
                    text(
                        """
                        UPDATE timer_fires SET settled_at = COALESCE(settled_at, now())
                         WHERE id = :f
                        RETURNING acked_by
                        """
                    ),
                    {"f": fire_id},
                )
            ).first()
            await _notify_fires(s, str(fire_id))
        return row[0] if row is not None else None

    async def unsettled(self) -> list[tuple[FireRecord, list[DeliveryRow]]]:
        async with session_scope() as s:
            fires = (
                await s.execute(
                    text(
                        f"SELECT {_FIRE_COLUMNS} FROM timer_fires "
                        "WHERE settled_at IS NULL ORDER BY fired_at, id"
                    )
                )
            ).all()
        out = []
        for row in fires:
            rec = _record(row)
            out.append((rec, await self.rows(rec.fire_id)))
        return out

    async def prune(self, days: int) -> int:
        async with session_scope() as s:
            n = len(
                (
                    await s.execute(
                        text(
                            "DELETE FROM timer_fires "
                            "WHERE fired_at < now() - make_interval(days => :d) "
                            "RETURNING 1"
                        ),
                        {"d": int(days)},
                    )
                ).all()
            )
            if n:
                await _notify_fires(s, "pruned")
        return n


class MemoryFireLedger:
    """The same ledger in memory, for a database without V018: timers still
    fire and fan out, nothing is recorded, nothing is NOTIFYed on
    ``timer_fires_changed`` (``timers_changed`` still is, by the pop)."""

    def __init__(self) -> None:
        self._next_id = -1
        self._fires: dict[int, FireRecord] = {}
        self._rows: dict[int, dict[str, dict[str, Any]]] = {}
        self._settled: set[int] = set()

    async def _pop_expired(
        self,
    ) -> list[tuple[int, str | None, str | None, str | None, datetime, datetime]]:
        async with session_scope() as s:
            return await TimerRepository(s).pop_expired()

    async def pop_due(
        self, targets_for: Callable[[str | None, set[str]], list[TargetRow]],
    ) -> list[tuple[FireRecord, list[DeliveryRow]]]:
        popped = sorted(await self._pop_expired(), key=lambda r: (r[5], r[0]))
        own_only = await self.own_only_rooms()
        fired_at = utcnow()
        out: list[tuple[FireRecord, list[DeliveryRow]]] = []
        for tid, label, message, room_id, created_at, expires_at in popped:
            fid = self._next_id
            self._next_id -= 1
            rec = FireRecord(
                fire_id=fid, timer_id=int(tid), kind=_kind(message), label=label,
                message=message, origin_room_id=room_id, created_at=created_at,
                due_at=expires_at, fired_at=fired_at,
                base_text=_base_text(label, message, room_id, created_at, expires_at),
            )
            self._fires[fid] = rec
            rows = self._rows.setdefault(fid, {})
            for target, is_origin, detail in targets_for(room_id, own_only):
                rows[target] = {"is_origin": is_origin, "outcome": "pending",
                                "detail": detail, "attempts": 0, "spoken_text": None}
            out.append((rec, self._rows_of(fid)))
        return out

    async def own_only_rooms(self) -> set[str]:
        return set()

    def _rows_of(self, fire_id: int) -> list[DeliveryRow]:
        rows = self._rows.get(fire_id, {})
        ordered = sorted(rows.items(), key=lambda kv: (not kv[1]["is_origin"], kv[0]))
        return [(room, r["is_origin"], r["outcome"], r["detail"]) for room, r in ordered]

    async def add_target(self, fire_id: int, room_id: str, is_origin: bool) -> bool:
        rows = self._rows.setdefault(fire_id, {})
        if room_id in rows:
            return False
        rows[room_id] = {"is_origin": is_origin, "outcome": "pending", "detail": None,
                         "attempts": 0, "spoken_text": None}
        return True

    async def claim(self, fire_id: int, room_id: str) -> bool:
        row = self._rows.get(fire_id, {}).get(room_id)
        if row is None or row["outcome"] != "pending":
            return False
        row["outcome"] = "sending"
        row["attempts"] += 1
        return True

    async def release(
        self, fire_id: int, room_id: str, detail: str, *, count_attempt: bool,
    ) -> None:
        row = self._rows.get(fire_id, {}).get(room_id)
        if row is None or row["outcome"] != "sending":
            return
        row["outcome"] = "pending"
        row["detail"] = detail
        if not count_attempt:
            row["attempts"] = max(0, row["attempts"] - 1)

    async def finish(
        self, fire_id: int, room_id: str, outcome: str, detail: str | None,
        spoken_text: str | None = None,
    ) -> bool:
        row = self._rows.get(fire_id, {}).get(room_id)
        if row is None or row["outcome"] not in LIVE_OUTCOMES:
            return False
        row["outcome"] = outcome
        row["detail"] = detail
        if spoken_text is not None:
            row["spoken_text"] = spoken_text
        return True

    async def note_detail(self, fire_id: int, room_id: str, detail: str) -> None:
        row = self._rows.get(fire_id, {}).get(room_id)
        if row is not None and row["outcome"] == "pending":
            row["detail"] = detail

    async def rows(self, fire_id: int) -> list[DeliveryRow]:
        return self._rows_of(fire_id)

    async def settle(self, fire_id: int) -> str | None:
        self._settled.add(fire_id)
        return None

    async def unsettled(self) -> list[tuple[FireRecord, list[DeliveryRow]]]:
        return [
            (rec, self._rows_of(fid))
            for fid, rec in self._fires.items() if fid not in self._settled
        ]

    async def prune(self, days: int) -> int:
        cutoff = utcnow().timestamp() - int(days) * 86400
        old = [fid for fid, rec in self._fires.items() if rec.fired_at.timestamp() < cutoff]
        for fid in old:
            self._fires.pop(fid, None)
            self._rows.pop(fid, None)
            self._settled.discard(fid)
        return len(old)


# ─── "Stop the timer" right after one went off ───────────────────────────


# "Just went off in this room" (see ack_recent_fire), as SQL over a fire
# ``f`` and this room's delivery row ``d``. Shared with ringing_fire, so the
# room display's "ringing" card and "stop the timer" agree on what counts.
_RECENT_FIRE_SQL = """
        (d.outcome IN ('sending', 'spoken', 'interrupted')
         AND COALESCE(d.finished_at, d.started_at)
             >= now() - make_interval(secs => :within))
     OR (d.is_origin
         AND f.fired_at >= now() - make_interval(secs => :within))
     OR (d.outcome = 'pending' AND f.settled_at IS NULL
         AND f.fired_at >= now() - make_interval(secs => :pending_within))
"""

# Narrower: actually announced in this room in the last ``within`` seconds
# (sending, spoken or interrupted) — what ringing_fire(heard_only=True)
# reads. Never a delivery still waiting its turn, nor the timer's own room
# by origin alone: during a drop-in nothing can ring there (announcements
# are held), so a "stop" meant for the call must not cancel a held timer
# nobody heard.
_HEARD_FIRE_SQL = """
        d.outcome IN ('sending', 'spoken', 'interrupted')
        AND COALESCE(d.finished_at, d.started_at)
            >= now() - make_interval(secs => :within)
"""

# A timer, or an alarm: a reminder with the label the reminder handler gives
# an alarm ("7 AM alarm", "20 minute alarm"). Never any other reminder: its
# words are household speech (the room display shows neither).
_TIMER_OR_ALARM_SQL = (
    "(f.kind = 'timer' OR (f.kind = 'reminder' AND lower(f.label) ~ :alarm_label))"
)


def _alarm_label_re() -> str:
    from domovoi.handlers.reminder import ALARM_LABEL_SQL_RE

    return ALARM_LABEL_SQL_RE


def _pending_within() -> float:
    return max(
        float(ACK_PENDING_WITHIN_SEC),
        float(settings.timer_announce_max_wait_sec) + float(settings.timer_offline_grace_sec),
    )


async def _v018_present(session: AsyncSession) -> bool:
    return bool(
        (
            await session.execute(
                text(
                    "SELECT to_regclass('public.timer_fires') IS NOT NULL "
                    "AND to_regclass('public.timer_fire_deliveries') IS NOT NULL"
                )
            )
        ).scalar()
    )


@dataclass(frozen=True)
class Ringing:
    """A timer or alarm going off in a room right now (:func:`ringing_fire`)."""

    fire_id: int
    kind: str           # 'timer' | 'alarm'
    label: str | None


async def ringing_fire(
    session: AsyncSession, room_id: str, within_sec: float = ACK_WITHIN_SEC,
    *, heard_only: bool = False,
) -> Ringing | None:
    """The timer or alarm going off for ``room_id`` that nobody has
    acknowledged yet: the newest fire :func:`ack_recent_fire` would take
    here (same window), a timer or an alarm only, with ``acked_at`` still
    empty. None when there is none or V018 is missing. Read by the room
    display (domovoi/room_display.py) for its "ringing" card.

    ``heard_only``: only a fire actually announced in this room in the last
    ``within_sec`` seconds (:data:`_HEARD_FIRE_SQL`) — not one still waiting
    its turn there, nor the timer's own room by origin alone. A bare "stop"
    said during a drop-in reads it that way (router._route_turn)."""
    if not await _v018_present(session):
        return None
    recent = _HEARD_FIRE_SQL if heard_only else _RECENT_FIRE_SQL
    row = (
        await session.execute(
            text(
                f"""
                SELECT f.id, f.kind, f.label
                  FROM timer_fires f
                  JOIN timer_fire_deliveries d
                    ON d.fire_id = f.id AND d.room_id = :room
                 WHERE f.acked_at IS NULL
                   AND {_TIMER_OR_ALARM_SQL}
                   AND ({recent})
                 ORDER BY f.fired_at DESC, f.id DESC
                 LIMIT 1
                """
            ),
            {"room": room_id, "within": float(within_sec),
             "pending_within": _pending_within(), "alarm_label": _alarm_label_re()},
        )
    ).first()
    if row is None:
        return None
    return Ringing(
        fire_id=int(row[0]),
        kind="timer" if row[1] == "timer" else "alarm",
        label=row[2],
    )


async def ack_recent_fire(
    session: AsyncSession,
    room_id: str,
    within_sec: int = ACK_WITHIN_SEC,
    *,
    kind: str | None = None,
    timer_or_alarm: bool = False,
    fire_id: int | None = None,
) -> int | None:
    """If a fire (of ``kind``, when given) just went off for ``room_id``,
    acknowledge it and return its id; else None (nothing recent, or V018
    missing). ``timer_or_alarm`` narrows it to a timer or an alarm (never
    another reminder: "stop the timer" and a bare "stop" with an alarm
    ringing, and the room display's stop button); ``fire_id`` to that one
    fire (the button names the fire it showed). "Just went off" is any of:

    * it was announced here (sending, spoken or interrupted) in the last
      ``within_sec`` seconds;
    * it was set here and fired in the last ``within_sec`` seconds, however
      its announcement here went (the phone and the dashboard rang too);
    * its announcement here is still waiting its turn (a busy room), for a
      fire under ``ACK_PENDING_WITHIN_SEC`` old that has not settled.

    The first acknowledgement stamps ``acked_at``/``acked_by`` and cancels
    the announcements still waiting elsewhere — except the origin room's
    own, which only the origin can stop (owner rule 2: "the origin room
    always announces its own"). A fire someone already acknowledged is
    returned again (so a second "stop the timer", here or in another room,
    deletes nothing either) and this room's own waiting announcement, if
    any, is cancelled. Runs on the caller's session and transaction, so the
    NOTIFY goes out with the caller's commit.

    Why: "stop the timer" said right after the garage's timer was
    announced in the kitchen means "I heard it", not "delete the kitchen's
    own pasta timer" — which is what it used to do."""
    if not await _v018_present(session):
        return None
    narrow = f"AND {_TIMER_OR_ALARM_SQL}" if timer_or_alarm else ""
    row = (
        await session.execute(
            text(
                f"""
                SELECT f.id, f.acked_at IS NOT NULL
                  FROM timer_fires f
                  JOIN timer_fire_deliveries d
                    ON d.fire_id = f.id AND d.room_id = :room
                 WHERE (CAST(:kind AS text) IS NULL OR f.kind = CAST(:kind AS text))
                   AND (CAST(:fire_id AS bigint) IS NULL OR f.id = CAST(:fire_id AS bigint))
                   {narrow}
                   AND ({_RECENT_FIRE_SQL})
                 ORDER BY f.fired_at DESC, f.id DESC
                 LIMIT 1
                """
            ),
            {"room": room_id, "within": float(within_sec), "kind": kind,
             "fire_id": fire_id, "pending_within": _pending_within(),
             **({"alarm_label": _alarm_label_re()} if timer_or_alarm else {})},
        )
    ).first()
    if row is None:
        return None
    fire_id, already = int(row[0]), bool(row[1])
    detail = f"acknowledged:{room_id}"
    if not already:
        acked = (
            await session.execute(
                text(
                    """
                    UPDATE timer_fires SET acked_at = now(), acked_by = :room
                     WHERE id = :f AND acked_at IS NULL
                    RETURNING 1
                    """
                ),
                {"f": fire_id, "room": room_id},
            )
        ).first()
        if acked is not None:
            await session.execute(
                text(
                    """
                    UPDATE timer_fire_deliveries
                       SET outcome = 'cancelled', detail = :detail, finished_at = now()
                     WHERE fire_id = :f AND outcome = 'pending'
                       AND (NOT is_origin OR room_id = :room)
                    """
                ),
                {"f": fire_id, "detail": detail, "room": room_id},
            )
            await _notify_fires(session, str(fire_id))
            log.info("timer fire %d acknowledged in room=%s", fire_id, room_id)
            return fire_id
    # Acknowledged already (here, or in another room a moment ago): nothing
    # to cancel but this room's own announcement if it is still waiting.
    mine = (
        await session.execute(
            text(
                """
                UPDATE timer_fire_deliveries
                   SET outcome = 'cancelled', detail = :detail, finished_at = now()
                 WHERE fire_id = :f AND room_id = :room AND outcome = 'pending'
                RETURNING 1
                """
            ),
            {"f": fire_id, "detail": detail, "room": room_id},
        )
    ).first()
    if mine is not None:
        await _notify_fires(session, str(fire_id))
    log.info("timer fire %d acknowledged again in room=%s", fire_id, room_id)
    return fire_id


# ─── The coordinator ─────────────────────────────────────────────────────


@dataclass
class _Fire:
    rec: FireRecord
    ledger: Any
    fired_mono: float
    targets: list[str]
    # First-sentence TTS failures per room, across that room's tasks: a
    # reconnect starts a new task but never a fresh set of attempts.
    tts_failures: dict[str, int] = field(default_factory=dict)
    # Room-connected checks still working on this fire: sweep leaves the
    # fire alone until they are done, so a room it is adding is never
    # settled or recorded offline under it.
    checking: int = 0
    # Set in a room whose socket has no pairing token (see `_house_wide`):
    # its fires stay in that room, and no room joins them later.
    origin_only: bool = False


def _iso(value: datetime) -> str:
    return value.isoformat()


class TimerDelivery:
    """Announces every fire in every room it is for; see the module
    docstring. ``app.state.timer_delivery``, built by main.py; the
    TimerWatcher's tick is :meth:`tick`."""

    def __init__(
        self,
        app: Any,
        ledger_factory: Callable[[], Any] | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], datetime] = utcnow,
        sleep: Callable[[float], Any] = asyncio.sleep,
        poll_sec: float = 0.25,
        events: EventBus | None = None,
        shutting_down: Callable[[], bool] | None = None,
    ) -> None:
        self.app = app
        # Read on every tick and before every claim (see the module
        # docstring, "A stop never loses one").
        self._shutting_down = (
            shutting_down if shutting_down is not None else lifecycle.shutting_down
        )
        self._ledger_factory = ledger_factory
        self._clock = clock
        self._wall = wall
        self._sleep = sleep
        self.poll_sec = poll_sec
        self._events = events if events is not None else EVENTS
        self._ledger: Any = None
        self._probed_at: float | None = None
        self._warned_missing = False
        self._resumed = False
        # With no app there is no server to wait for: the grace clock runs
        # from the start.
        self._accepting_since: float | None = clock() if app is None else None
        self._fires: dict[int, _Fire] = {}
        self._tasks: dict[tuple[int, str], asyncio.Task[None]] = {}
        # One delivery at a time per room, in the order they were started
        # (due order within a tick): the next one then waits out the
        # previous one's playback like any other busy moment.
        self._room_locks: dict[str, asyncio.Lock] = {}
        # room -> when a delivery last found it on a call: the hard busy
        # cap counts from there, never from before or during the call.
        self._call_seen: dict[str, float] = {}
        # (fire, room) deliveries whose announcement is still to come: from
        # the task's start until its announce() is over for good (spoken,
        # cut off, failed) or the task ends. A music restart after another
        # announcement in that room waits for them (`announcing_to`).
        self._coming: set[tuple[int, str]] = set()
        # room -> the fire whose announcement is being spoken there right
        # now (from the announce() call until it returns): what a room
        # display's stop button ends (`stop_announcing`), and nothing else.
        self._speaking: dict[str, int] = {}
        # (fire, room) deliveries a room display stopped while they were
        # live: an announcement that had not started yet gives up instead
        # of trying again (the origin room's own would otherwise come back).
        self._stopped: set[tuple[int, str]] = set()
        self._noted: dict[tuple[int, str], str] = {}
        self._aux: set[asyncio.Task[None]] = set()
        self._warned_unpaired: set[str] = set()
        self._last_prune: float | None = None
        self._closed = False
        # The house's wake words, as last read (:meth:`_unheard`).
        self._wake_phrases: list[str] | None = None
        self._wake_read: asyncio.Task[None] | None = None

    # ── wiring ──────────────────────────────────────────────────────────

    def _sessions(self) -> dict[str, Any]:
        state = getattr(self.app, "state", None) if self.app is not None else None
        sessions = getattr(state, "active_sessions", None)
        return sessions if sessions is not None else {}

    def set_accepting(self) -> None:
        """The server accepts satellite sockets from now on (main.py calls
        this right before the lifespan yields). Grace windows count from
        here: a fire popped during startup waits for rooms to reconnect."""
        if self._accepting_since is None:
            self._accepting_since = self._clock()

    def _deadline(self, fire: _Fire) -> float | None:
        if self._accepting_since is None:
            return None
        return max(fire.fired_mono, self._accepting_since) + float(
            settings.timer_offline_grace_sec
        )

    def _live(self, key: tuple[int, str]) -> bool:
        task = self._tasks.get(key)
        return task is not None and not task.done()

    def _tracked(self, fire: _Fire) -> bool:
        """``fire`` has not settled (it is still in ``_fires``)."""
        return self._fires.get(fire.rec.fire_id) is fire

    def _open(self, fire: _Fire) -> bool:
        """Whether a room may still join ``fire``: it has not settled and its
        grace deadline has not passed. A room-connected check asks this
        before it reads anything; after each await it asks only
        :meth:`_tracked` — the sweep holds off while the check runs
        (``_Fire.checking``), so a room that connected inside the window is
        never refused because the ledger read took past the deadline."""
        if not self._tracked(fire):
            return False
        deadline = self._deadline(fire)
        return deadline is None or self._clock() < deadline

    def _house_wide(self, room_id: str, sess: Any) -> bool:
        """Whether this session may announce OTHER rooms' fires. A socket
        accepted with no pairing token (``StreamSession.token_authenticated``
        False: strict pairing off, or the pairing check could not run) gets
        its own room's only — any LAN device can open /v1/stream/<new name>,
        and every room's reminder words go out in the frames. A session
        object without the attribute (a test double) counts as paired."""
        if getattr(sess, "token_authenticated", True) is not False:
            return True
        if room_id not in self._warned_unpaired:
            self._warned_unpaired.add(room_id)
            log.warning(
                "room %s has no pairing token; it announces only its own timers "
                "and reminders (pair it, or turn on SATELLITE_PAIRING_STRICT)",
                room_id,
            )
        return False

    def _may_hear(
        self, room_id: str, origin: str | None, own_only: set[str], sess: Any,
    ) -> bool:
        """R1 plus the pairing rule: the origin always; another room when
        its "Only reminders for this device" is off, it is paired, and its
        device plays announcements (every Pi does)."""
        if room_id == origin:
            return True
        if not session_abilities(sess).allows("announce_after_session_end"):
            return False
        return is_target(room_id, origin, own_only) and self._house_wide(room_id, sess)

    def _origin_only(self, origin: str | None) -> bool:
        """Whether a fire set in ``origin`` stays there: the room is
        connected right now on a socket with no pairing token. (An origin
        that is not connected is judged by the pairing rule above only.)"""
        if origin is None:
            return False
        sess = self._sessions().get(origin)
        return sess is not None and not self._house_wide(origin, sess)

    def stop_announcing(self, fire_id: int, room_id: str) -> bool:
        """End ``fire_id``'s announcement in ``room_id`` if it is being
        spoken there now, exactly as a wake word cuts it off (the room's
        delivery records it ``interrupted``: heard). Another announcement
        playing there (an intercom, another fire) is left alone. True when
        one was cut. The room display's stop button, after the fire was
        acknowledged (domovoi/room_display.py)."""
        if self._live((fire_id, room_id)):
            self._stopped.add((fire_id, room_id))
        if self._speaking.get(room_id) != fire_id:
            return False
        sess = self._sessions().get(room_id)
        cut = getattr(sess, "_cut_announcement", None)
        if cut is None:
            return False
        if getattr(sess, "_announce_callers", 1) > 1:
            # Another announcement holds the room's turn (ours is queued
            # behind it, or it is queued behind ours): which one is playing
            # cannot be told, and the other must not be cut.
            return False
        cut()
        return True

    def announcing_to(self, room_id: str) -> bool:
        """Whether a fire's announcement is still to come in ``room_id``:
        a delivery task there is waiting for the room (its lock, a busy
        moment) or about to speak. ``StreamSession`` asks before it
        restarts the room's music after an announcement, so two timers
        due together do not restart it in between."""
        return any(key[1] == room_id for key in self._coming)

    async def ensure_ledger(self) -> Any:
        """The ledger to use: V018 when its tables exist, else the
        in-memory one (one warning, a fresh look every 10 minutes)."""
        if self._ledger_factory is not None:
            if self._ledger is None:
                self._ledger = self._ledger_factory()
            return self._ledger
        if isinstance(self._ledger, FireLedger):
            return self._ledger
        now = self._clock()
        if (
            self._ledger is not None
            and self._probed_at is not None
            and now - self._probed_at < PROBE_RETRY_SEC
        ):
            return self._ledger
        try:
            present = await _probe_v018()
        except Exception:
            if self._ledger is None:
                raise
            self._probed_at = now
            return self._ledger
        self._probed_at = now
        if present:
            if self._ledger is not None:
                log.info("timer_fires found (V018); recording timer fires from now on")
            self._ledger = FireLedger()
        else:
            if not self._warned_missing:
                log.warning(MISSING_V018_WARNING)
                self._warned_missing = True
            if self._ledger is None:
                self._ledger = MemoryFireLedger()
        return self._ledger

    def _targets_for(self, origin: str | None, own_only: set[str]) -> list[TargetRow]:
        """The rooms a fire goes to right now (R1): the origin always
        (``offline`` when it isn't connected), plus every connected, paired
        room whose "Only reminders for this device" is off."""
        sessions = dict(self._sessions())
        out: list[TargetRow] = []
        if origin is not None:
            out.append((origin, True, None if origin in sessions else "offline"))
        if self._origin_only(origin):
            return out
        for room in sorted(sessions):
            if room != origin and self._may_hear(room, origin, own_only, sessions[room]):
                out.append((room, False, None))
        return out

    # ── the tick ────────────────────────────────────────────────────────

    async def tick(self) -> int:
        """Pop and record every due timer, start its announcements, then
        sweep. Returns how many fired. Nothing once the core is shutting
        down: a timer due now stays in ``timers`` and the next boot fires
        it, when its rooms are back, rather than this process popping it
        into a house whose sockets are closing."""
        if self._shutting_down():
            return 0
        ledger = await self.ensure_ledger()
        if not self._resumed:
            try:
                await self.resume_unsettled()
                self._resumed = True
            except Exception as e:  # noqa: BLE001 — never block firing
                # Tried again next tick: fires from before the restart must
                # not stay unsettled because the database blinked once.
                log.warning("timer fires: resuming announcements after a restart failed: %s", e)
        popped = await ledger.pop_due(self._targets_for)
        if popped:
            await self._load_wake_phrases()
        sessions = self._sessions()
        new: list[_Fire] = []
        for rec, rows in popped:
            self._log_fired(rec)
            fire = _Fire(rec=rec, ledger=ledger, fired_mono=self._clock(),
                         targets=[r[0] for r in rows],
                         origin_only=self._origin_only(rec.origin_room_id))
            self._fires[rec.fire_id] = fire
            new.append(fire)
            self._emit_fired(fire)
            for room, _is_origin, outcome, _detail in rows:
                if outcome == "pending" and room in sessions:
                    self._start(fire, room)
        # A room that connected while the pop ran (its own room-connected
        # check found no fire yet) is missing from some fire's targets: look
        # again. A room left out on purpose (its flag, no pairing) is looked
        # at and left out again.
        for room in sorted({
            r for r in sessions for f in new if r not in f.targets and not f.origin_only
        }):
            self.on_room_connected(room)
        await self.sweep()
        return len(popped)

    def _log_fired(self, rec: FireRecord) -> None:
        descriptor = rec.label or f"id={rec.timer_id}"
        if rec.message is not None:
            _FIRED_LOG.info(
                "timer fired (reminder): %s room=%s message=%r",
                descriptor, rec.origin_room_id, rec.message,
            )
        else:
            _FIRED_LOG.info("timer fired: %s room=%s", descriptor, rec.origin_room_id)

    def _emit_fired(self, fire: _Fire) -> None:
        rec = fire.rec
        self._events.emit("core.timer_fired", {
            "fire_id": rec.fire_id,
            "timer_id": rec.timer_id,
            "kind": rec.kind,
            "label": rec.label,
            "message": rec.message,
            "origin_room_id": rec.origin_room_id,
            "due_at": _iso(rec.due_at),
            "fired_at": _iso(rec.fired_at),
            "text": rec.base_text,
            "targets": list(fire.targets),
        })

    # ── one room ────────────────────────────────────────────────────────

    def _start(self, fire: _Fire, room_id: str) -> bool:
        """At most one live task per (fire, room). The task's busy caps
        count from now, not from when it gets the room's turn: a room with
        three fires queued behind a long call gives up on all three at the
        cap, not at three times it."""
        key = (fire.rec.fire_id, room_id)
        if self._closed or self._live(key):
            return False
        task = asyncio.create_task(
            self._deliver(fire, room_id, self._clock()),
            name=f"timer-fire-{fire.rec.fire_id}-{room_id}",
        )
        self._tasks[key] = task
        self._coming.add(key)
        task.add_done_callback(lambda t, key=key: self._task_done(key, t))
        return True

    def _task_done(self, key: tuple[int, str], task: asyncio.Task[None]) -> None:
        if self._tasks.get(key) is task:
            self._tasks.pop(key, None)
            self._coming.discard(key)
            self._stopped.discard(key)
        if not task.cancelled() and task.exception() is not None:
            log.warning("timer fire %d room=%s: delivery task failed: %s",
                        key[0], key[1], task.exception())

    async def _note(self, fire: _Fire, room_id: str, reason: str) -> None:
        """Record why the room is waiting. Informational only: a failed
        write is logged and tried again on the next change, and never stops
        the delivery."""
        key = (fire.rec.fire_id, room_id)
        if self._noted.get(key) == reason:
            return
        self._noted[key] = reason
        try:
            await fire.ledger.note_detail(fire.rec.fire_id, room_id, reason)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 — a database blip
            self._noted.pop(key, None)
            log.debug("timer fire %d room=%s: noting %s failed: %s",
                      fire.rec.fire_id, room_id, reason, e)

    async def _retrying(
        self, fire: _Fire, room_id: str, what: str, op: Callable[[], Any], *,
        until: float, needs_room: bool,
    ) -> Any:
        """``await op()``, tried again every ``LEDGER_RETRY_SEC`` while it
        raises, until ``until`` (and, when ``needs_room``, while the room is
        still connected). One failed write used to end the room's delivery
        for good, and the sweep then recorded an online room 'offline'."""
        while True:
            try:
                return await op()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 — a database blip
                if self._clock() >= until or (
                    needs_room and room_id not in self._sessions()
                ):
                    raise
                log.debug("timer fire %d room=%s: %s failed, trying again: %s",
                          fire.rec.fire_id, room_id, what, e)
                await self._sleep(LEDGER_RETRY_SEC)

    async def _finish(
        self, fire: _Fire, room_id: str, outcome: str, detail: str | None,
        spoken_text: str | None = None, *, retry_until: float | None = None,
    ) -> None:
        self._noted.pop((fire.rec.fire_id, room_id), None)
        fid = fire.rec.fire_id

        async def _op() -> bool:
            return await fire.ledger.finish(fid, room_id, outcome, detail, spoken_text)

        if retry_until is None:
            changed = await _op()
        else:
            changed = await self._retrying(
                fire, room_id, "recording the outcome", _op,
                until=retry_until, needs_room=False,
            )
        if changed:
            self._log_outcome(fire, room_id, outcome, detail)

    def _log_outcome(self, fire: _Fire, room_id: str, outcome: str, detail: str | None) -> None:
        # No message and no label: reminder words stay out of the journal.
        level = logging.WARNING if outcome in _WARN_OUTCOMES else logging.INFO
        log.log(
            level,
            "timer fire %d room=%s origin=%s outcome=%s detail=%s waited=%.1fs",
            fire.rec.fire_id, room_id, fire.rec.origin_room_id, outcome, detail,
            max(0.0, self._clock() - fire.fired_mono),
        )

    # ── saying it ───────────────────────────────────────────────────────

    async def _say(
        self, sess: Any, line: str, *, over_call: bool, interrupt: bool,
    ) -> None:
        """Say ``line`` on ``sess``, after clearing its way when
        ``interrupt``. :class:`_Stuck` when it can't be: announce()'s own
        errors pass through."""
        if interrupt:
            make_way = getattr(sess, "make_way_for_alarm", None)
            if make_way is not None and not await make_way(over_call=over_call):
                raise _Stuck
        extra = {"over_call": True} if over_call else {}
        # defer_to_capture: a capture, a call or a wake-word recording that
        # began after the caller's check (the claim is a database round
        # trip) makes announce() step aside instead of talking over it.
        task = asyncio.ensure_future(
            sess.announce(line, defer_to_capture=True, kind="alarm", **extra)
        )
        task.add_done_callback(_retrieve)
        try:
            # Only time the satellite can be blamed for counts: speech being
            # synthesized has its own limit and fails as TTS.
            waited, step = 0.0, min(1.0, ANNOUNCE_STUCK_SEC / 5)
            while not task.done():
                done, _ = await asyncio.wait({task}, timeout=step)
                if not done and not getattr(sess, "announce_synthesizing", False):
                    waited += step
                    if waited >= ANNOUNCE_STUCK_SEC:
                        raise _Stuck
            task.result()
        finally:
            if not task.done():
                task.cancel()
                await asyncio.wait({task}, timeout=STUCK_CANCEL_SEC)

    async def _say_elsewhere(
        self, fire: _Fire, room_id: str, stuck: Any, line: str,
    ) -> bool:
        """Another speaker of the same room says ``line``. Only a paired one:
        the words can be a reminder's."""
        if self.app is None:
            return False
        for other in room_devices.registry(self.app).live_in(room_id):
            if other is stuck or not self._house_wide(room_id, other):
                continue
            try:
                await self._say(other, line, over_call=False, interrupt=True)
            except AnnounceInterrupted:
                return True  # it started playing there: heard
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 — try the next one
                log.debug("timer fire %d room=%s: another speaker failed: %r",
                          fire.rec.fire_id, room_id, e)
                continue
            return True
        return False

    async def _reset_satellite(self, room_id: str, sess: Any) -> None:
        """Close a stuck satellite's connection, so it comes back fresh."""
        log.warning("timer delivery: room=%s is stuck; closing its connection", room_id)
        if self.app is not None and getattr(sess, "satellite_id", None) is not None:
            room_devices.registry(self.app).evict(sess)
        elif self._sessions().get(room_id) is sess:
            self._sessions().pop(room_id, None)
        close = getattr(getattr(sess, "ws", None), "close", None)
        if close is None:
            return
        task = asyncio.ensure_future(close())
        task.add_done_callback(_retrieve)
        await asyncio.wait({task}, timeout=STUCK_CANCEL_SEC)

    async def _deliver(self, fire: _Fire, room_id: str, queued_at: float) -> None:
        """Wait until the room can take it, claim the room's row, speak.
        See contract §3.4 and R3/R6/R7. The per-room lock keeps due order;
        the caps count from ``queued_at``, when this task began waiting."""
        lock = self._room_locks.setdefault(room_id, asyncio.Lock())
        async with lock:
            await self._deliver_locked(fire, room_id, queued_at)

    async def _deliver_locked(self, fire: _Fire, room_id: str, queued_at: float) -> None:
        rec, ledger = fire.rec, fire.ledger
        fid = rec.fire_id
        soft_until = queued_at + float(settings.timer_announce_busy_wait_sec)
        max_wait = float(settings.timer_announce_max_wait_sec)
        hard_until = queued_at + max_wait

        locked_at = self._clock()
        # Set once a stuck satellite's connection was closed: how long to
        # wait for it to come back.
        back_by: float | None = None

        def _end_budget() -> float:
            return max(hard_until, self._clock() + LEDGER_FINISH_BUDGET_SEC)

        async def _release(detail: str, count_attempt: bool) -> None:
            await self._retrying(
                fire, room_id, "releasing the claim",
                lambda: ledger.release(fid, room_id, detail, count_attempt=count_attempt),
                until=_end_budget(), needs_room=False,
            )

        try:
            while True:
                if self._shutting_down():
                    # Every satellite socket is being closed: whatever is
                    # claimed now cannot be spoken. The row stays pending
                    # and the next boot resumes it (resume_unsettled).
                    return
                forced: str | None = None
                sess = self._sessions().get(room_id)
                if sess is None:
                    if back_by is not None and self._clock() < back_by:
                        await self._sleep(self.poll_sec)
                        continue
                    # The row stays pending: a reconnect before the grace
                    # deadline starts this again (on_room_connected).
                    await self._note(fire, room_id, "offline")
                    return
                block_fn = getattr(sess, "announce_block", None)
                block = block_fn(self._clock()) if block_fn is not None else None
                now = self._clock()
                over_call = False
                waiting_on_call = False
                if block and block[0] == "in_call":
                    self._call_seen[room_id] = now
                    if now - queued_at >= CALL_WAIT_SEC:
                        # The call goes on: say it over the call.
                        over_call = True
                        forced = "in_call"
                        block = block_fn(now, over_call=True)
                    waiting_on_call = bool(block) and block[0] == "in_call"
                hard_until = max(queued_at, self._call_seen.get(room_id, queued_at)) + max_wait
                interrupt = False
                if block:
                    reason, hard = block
                    # Waited long enough: interrupt. A call is left to the
                    # over-call path above.
                    # (Over a call `hard_until` moves with the call, so what
                    # else is in the way there is timed from the queue.)
                    interrupt_at = (queued_at + CALL_WAIT_SEC + max_wait
                                    if over_call else hard_until)
                    interrupt = (hard and not waiting_on_call and now >= max(
                        interrupt_at, locked_at + INTERRUPT_GRACE_SEC))
                    if not interrupt and (hard or now < soft_until or waiting_on_call):
                        await self._note(fire, room_id, reason)
                        await self._sleep(self.poll_sec)
                        continue
                    forced = forced or reason
                if not await self._retrying(
                    fire, room_id, "claiming the room",
                    lambda: ledger.claim(fid, room_id),
                    until=_end_budget(), needs_room=True,
                ):
                    return  # spoken, cancelled or acknowledged elsewhere
                self._noted.pop((fid, room_id), None)
                line = fire_line(
                    rec.kind, label=rec.label, message=rec.message,
                    duration_sec=rec.duration_sec, origin_room_id=rec.origin_room_id,
                    target_room_id=room_id,
                    late_sec=(self._wall() - rec.due_at).total_seconds(),
                )
                line = self._unheard(line, rec.kind)
                try:
                    self._speaking[room_id] = fid
                    try:
                        await self._say(sess, line, over_call=over_call, interrupt=interrupt)
                    finally:
                        if self._speaking.get(room_id) == fid:
                            del self._speaking[room_id]
                except AnnounceNotStarted as e:
                    if (fid, room_id) in self._stopped:
                        # Stopped from the room's display before a word
                        # went out: it was acknowledged, nothing to say.
                        self._coming.discard((fid, room_id))
                        await self._finish(fire, room_id, "cancelled",
                                           f"acknowledged:{room_id}",
                                           retry_until=_end_budget())
                        return
                    if e.reason == "unsupported":
                        # The room's device never declared announcements:
                        # nothing was sent, and waiting will not change it.
                        self._coming.discard((fid, room_id))
                        await self._finish(fire, room_id, "failed", "unsupported",
                                           retry_until=_end_budget())
                        return
                    if e.reason == "tts_failed":
                        failures = fire.tts_failures.get(room_id, 0) + 1
                        fire.tts_failures[room_id] = failures
                        if failures >= TTS_MAX_ATTEMPTS:
                            self._coming.discard((fid, room_id))
                            await self._finish(fire, room_id, "failed", "tts_failed",
                                               retry_until=_end_budget())
                            return
                        await _release("tts_failed", True)
                        self._noted[(fid, room_id)] = "tts_failed"
                        await self._sleep(TTS_RETRY_SEC)
                        continue
                    # A turn or a capture started between the check and the
                    # call: nothing was sent, wait for it like any other
                    # busy moment.
                    reason = e.reason if e.reason else "responding"
                    await _release(reason, False)
                    self._noted[(fid, room_id)] = reason
                    await self._sleep(self.poll_sec)
                    continue
                except _Stuck:
                    if await self._say_elsewhere(fire, room_id, sess, line):
                        self._coming.discard((fid, room_id))
                        await self._finish(fire, room_id, "spoken", "other_speaker",
                                           line, retry_until=_end_budget())
                        # Fresh for the next one, not waited on again.
                        await self._reset_satellite(room_id, sess)
                        return
                    if back_by is None:
                        await _release("stuck", False)
                        self._noted[(fid, room_id)] = "stuck"
                        back_by = self._clock() + float(settings.timer_offline_grace_sec)
                        await self._reset_satellite(room_id, sess)
                        continue
                    self._coming.discard((fid, room_id))
                    await self._finish(fire, room_id, "failed", "stuck", line,
                                       retry_until=_end_budget())
                    return
                except AnnounceInterrupted:
                    self._coming.discard((fid, room_id))
                    await self._finish(fire, room_id, "interrupted", None, line,
                                       retry_until=_end_budget())
                    return
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001 — the socket died mid-send
                    self._coming.discard((fid, room_id))
                    log.debug("timer fire %d room=%s: announce failed: %s", fid, room_id, e)
                    await self._finish(fire, room_id, "failed", "send_failed", line,
                                       retry_until=_end_budget())
                    return
                # Spoken: no longer to come here, before the ledger write
                # below yields (this announcement's music restart runs then).
                self._coming.discard((fid, room_id))
                await self._finish(
                    fire, room_id, "spoken",
                    f"forced_over:{forced}" if forced else None, line,
                    retry_until=_end_budget(),
                )
                return
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 — a ledger write kept failing
            log.warning("timer fire %d room=%s: delivery stopped: %s", fid, room_id, e)

    # ── reconnects, deadlines, restarts ─────────────────────────────────

    def on_room_connected(self, room_id: str) -> None:
        """A satellite just got `ready`. Non-blocking: schedules the check
        for every unsettled fire it should still hear."""
        if self._closed or not self._fires:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(
            self._room_connected(room_id), name=f"timer-fires-connected-{room_id}",
        )
        self._aux.add(task)
        task.add_done_callback(self._aux.discard)

    async def _room_connected(self, room_id: str) -> None:
        own_only: dict[int, set[str]] = {}
        todo = list(self._fires.values())
        # Hold every fire this check looks at: sweep leaves a fire alone
        # while a room is being added to it, so it is never settled (or the
        # room's fresh row recorded offline) between the check and the start.
        for fire in todo:
            fire.checking += 1
        try:
            while todo:
                fire = todo.pop(0)
                try:
                    await self._connect_fire(fire, room_id, own_only)
                except Exception as e:  # noqa: BLE001
                    log.warning("timer fire %d: adding room=%s failed: %s",
                                fire.rec.fire_id, room_id, e)
                finally:
                    fire.checking -= 1
        finally:
            for fire in todo:
                fire.checking -= 1

    async def _connect_fire(
        self, fire: _Fire, room_id: str, own_only: dict[int, set[str]],
    ) -> None:
        fid = fire.rec.fire_id
        if not self._open(fire) or self._live((fid, room_id)):
            return
        if fire.origin_only and room_id != fire.rec.origin_room_id:
            return
        rows = await fire.ledger.rows(fid)
        row = next((r for r in rows if r[0] == room_id), None)
        sess = self._sessions().get(room_id)
        if row is not None:
            # Its row is waiting (it dropped while it waited, or the core
            # restarted): pick it up again — never another room's fire for
            # a socket that came back without a pairing token.
            if (
                row[2] == "pending"
                and (row[1] or self._house_wide(room_id, sess))
                and self._tracked(fire)
            ):
                self._start(fire, room_id)
            return
        key = id(fire.ledger)
        if key not in own_only:
            own_only[key] = await fire.ledger.own_only_rooms()
        if not self._may_hear(room_id, fire.rec.origin_room_id, own_only[key], sess):
            return
        if not self._tracked(fire):
            return
        if await fire.ledger.add_target(fid, room_id, room_id == fire.rec.origin_room_id):
            if self._tracked(fire):
                self._start(fire, room_id)

    async def sweep(self) -> None:
        """Apply the grace deadlines (R5), settle what is finished, and
        prune old history once an hour."""
        now = self._clock()
        for fire in list(self._fires.values()):
            deadline = self._deadline(fire)
            if deadline is None or now < deadline:
                continue
            if fire.checking:
                continue  # a room is being added right now: next sweep
            if self._fires.get(fire.rec.fire_id) is not fire:
                continue
            fid = fire.rec.fire_id
            try:
                busy = False
                for room, _is_origin, outcome, _detail in await fire.ledger.rows(fid):
                    if self._live((fid, room)):
                        busy = True
                    elif outcome == "pending":
                        await self._finish(fire, room, "offline", "offline")
                    elif outcome == "sending":
                        # Its task is gone without recording an end.
                        await self._finish(fire, room, "failed", "send_failed")
                if not busy:
                    await self._settle(fire)
            except Exception as e:  # noqa: BLE001
                log.warning("timer fire %d: sweep failed: %s", fid, e)
        await self._maybe_prune()

    async def _settle(self, fire: _Fire) -> None:
        fid = fire.rec.fire_id
        acked_by = await fire.ledger.settle(fid)
        rows = await fire.ledger.rows(fid)
        self._fires.pop(fid, None)
        for key in [k for k in self._noted if k[0] == fid]:
            self._noted.pop(key, None)
        self._events.emit("core.timer_fire_settled", {
            "fire_id": fid,
            "timer_id": fire.rec.timer_id,
            "kind": fire.rec.kind,
            "origin_room_id": fire.rec.origin_room_id,
            "outcomes": {room: outcome for room, _o, outcome, _d in rows},
            "heard_in": [room for room, _o, outcome, _d in rows if outcome in HEARD_OUTCOMES],
            "acked_by": acked_by,
        })

    async def _maybe_prune(self) -> None:
        now = self._clock()
        if self._ledger is None or (
            self._last_prune is not None and now - self._last_prune < PRUNE_EVERY_SEC
        ):
            return
        self._last_prune = now
        try:
            removed = await self._ledger.prune(int(settings.timer_fire_retention_days))
        except Exception as e:  # noqa: BLE001
            log.warning("timer fires: pruning old history failed: %s", e)
            return
        if removed:
            log.info("timer fires: pruned %d older than %d days",
                     removed, int(settings.timer_fire_retention_days))

    async def resume_unsettled(self) -> None:
        """After a core restart: pick up the fires that had not settled.
        A room caught mid-send is recorded ``failed/core_restarted`` (it
        may or may not have heard it: never risk twice); a fire under 10
        minutes old keeps waiting for its other rooms, with a fresh grace
        window; an older one gives its waiting rooms up as offline."""
        ledger = self._ledger if self._ledger is not None else await self.ensure_ledger()
        now_wall = self._wall()
        sessions = self._sessions()
        unsettled = await ledger.unsettled()
        if unsettled:
            await self._load_wake_phrases()
        for rec, rows in unsettled:
            if rec.fire_id in self._fires:
                continue
            fire = _Fire(rec=rec, ledger=ledger, fired_mono=self._clock(),
                         targets=[r[0] for r in rows],
                         origin_only=self._origin_only(rec.origin_room_id))
            recent = (now_wall - rec.fired_at).total_seconds() <= RESUME_WITHIN_SEC
            for room, _is_origin, outcome, _detail in rows:
                if outcome == "sending":
                    await self._finish(fire, room, "failed", "core_restarted")
                elif outcome == "pending" and not recent:
                    await self._finish(fire, room, "offline", "core_restarted")
            if not recent:
                await self._settle(fire)
                continue
            self._fires[rec.fire_id] = fire
        # A room already connected (the first tick ran late) is treated as
        # if it had just connected: its waiting rows restart, and a room
        # that qualifies but has no row yet is added.
        for room in list(sessions):
            self.on_room_connected(room)

    async def _load_wake_phrases(self) -> None:
        """Read them as timers go off, waiting only a moment: a slow database
        never holds an alarm, which then uses the last read."""
        if self._wake_read is None or self._wake_read.done():
            self._wake_read = asyncio.create_task(self._read_wake_phrases(),
                                                  name="timer-wake-words")
        await asyncio.wait({self._wake_read}, timeout=0.2)

    async def _read_wake_phrases(self) -> None:
        try:
            # Bounded: a read that hangs must not stop every later one.
            self._wake_phrases = await asyncio.wait_for(wake_words.wake_phrases(), 30.0)
        except Exception as e:  # noqa: BLE001 — the last read stays
            log.warning("timer fires: couldn't read the wake words: %s", type(e).__name__)

    def _unheard(self, line: str, kind: str) -> str:
        """``line`` without a whole wake phrase; an alarm that can't be
        filtered still says that something went off."""
        try:
            said = wake_words.unheard_whole(
                line, self._wake_phrases or wake_words.known_wake_phrases())
        except Exception as e:  # noqa: BLE001 — never said unfiltered
            log.warning("timer fires: couldn't filter a line: %s", type(e).__name__)
            said = ""
        return said or ("Here's your reminder." if kind == "reminder" else "A timer is done.")

    async def shutdown(self, *, grace_sec: float = 1.0) -> None:
        """Stop every task. Rows stay pending/sending for the next boot's
        :meth:`resume_unsettled`.

        The tasks first get ``grace_sec`` to end ON THEIR OWN, and only
        then are cancelled. By the time the lifespan teardown calls this,
        the core is shutting down (no delivery claims a room any more) and
        uvicorn has closed every satellite socket, so a delivery caught
        between its claim and its first frame — still synthesizing the
        first sentence — fails that frame (``AnnounceNotStarted``) and puts
        the room back to pending, to be heard after the restart. Cancelled
        there instead, it left the row 'sending' with not one frame sent,
        and the next boot recorded failed/core_restarted: a timer nobody
        ever heard (seen 2026-09-30 with SIGTERM landing 1 ms after a pop).
        A cancelled task then gets at most ``min(grace_sec, 0.5)`` s to
        unwind (a ledger write in flight); one that takes longer is left
        behind rather than waited on."""
        self._closed = True
        if self._wake_read is not None:
            self._wake_read.cancel()
        tasks = [*self._tasks.values(), *self._aux]
        if tasks:
            _done, late = await asyncio.wait(tasks, timeout=grace_sec)
            for task in late:
                task.cancel()
            if late:
                _done, late = await asyncio.wait(late, timeout=min(grace_sec, 0.5))
            if late:
                log.warning("timer delivery: %d task(s) still unwinding at shutdown", len(late))
        self._tasks.clear()
        self._coming.clear()
        self._aux.clear()
