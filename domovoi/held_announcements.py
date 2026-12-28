"""What became of an announcement held for a call (``StreamSession``'s
held queue), and telling whoever sent it when it was never said.

The row (V127, ``held_announcements``) is what survives a restart: who
sent it (a route and where to tell them, never a person), which room, and
when it goes stale. **Its words are never written**: a restart can't say
the line, so the sender is told it wasn't said instead. An announcement is
a household's own words; a table that kept them would put them in the
database and its backups with no way for "forget me" to reach them.

Who is told when a line is dropped:

* ``dashboard`` (Announce in the dashboard or an app): the sender holds the
  row's random ``ref`` (``POST /v1/admin/announce``'s ``held``) and reads
  :func:`status`, which says the sentence to show.
* ``voice`` (intercom from a room): said back in that room once it is free.
* ``chat`` (a phone's voice turn, or typed chat): a line in that thread.
* ``routine``: the run's record is updated, said or not (:func:`link_routine`).
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import time
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text

from domovoi.db.session import session_scope

log = logging.getLogger(__name__)

#: Rows older than this are pruned (the dashboard reads them until then).
KEEP_SEC = 24 * 3600
#: How long telling the sender is tried, how often, and how soon a row read
#: at boot is no longer worth telling.
TELL_WAIT_SEC = 30 * 60.0
TELL_RETRY_SEC = 5.0
STATUS_MAX_REFS = 50

#: Why a held line was never said, as the sentence ends.
WHY = {
    "call_too_long": "the call ran too long",
    "unavailable": "the speaker there was offline or busy",
    "too_many": "too many messages were waiting",
    "quiet_hours": "quiet hours had started",
    "unsupported": "the speaker there can't play it",
    "restart": "Domovoi restarted",
}


@dataclass
class Origin:
    """Who sent an announcement. ``records`` gets one entry each time
    ``StreamSession.announce`` holds a line sent with it."""

    source: str                      # dashboard | voice | chat | routine
    ask_room: str | None = None
    thread_id: int | None = None
    records: list["Record"] = field(default_factory=list)


@dataclass
class Record:
    ref: str
    room_id: str
    origin: Origin
    saved: "asyncio.Task[Any] | None" = None


_tasks: set["asyncio.Task[Any]"] = set()
#: Rows still being written, by ref: :func:`status` waits for them.
_saving: dict[str, "asyncio.Task[Any]"] = {}
#: How often an outcome is tried before it is given up on.
FINISH_TRIES = 3
FINISH_RETRY_SEC = 1.0


def _spawn(coro: Any, name: str) -> "asyncio.Task[Any]":
    task = asyncio.create_task(coro, name=name)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return task


def open_record(origin: Origin, room_id: str, ttl_sec: float) -> Record:
    """A line was just held. The row is written on a task of its own, so
    holding a line never waits on the database."""
    record = Record(secrets.token_urlsafe(12), room_id, origin)
    record.saved = _spawn(_insert(record, ttl_sec), f"held-save-{room_id}")
    _saving[record.ref] = record.saved
    record.saved.add_done_callback(lambda _t: _saving.pop(record.ref, None))
    origin.records.append(record)
    return record


def finish(app: Any, record: Record, reason: str | None) -> None:
    """The line was said (``reason`` None) or dropped."""
    _spawn(_finish(app, record, reason), f"held-finish-{record.room_id}")


async def settle(*, cancel_telling: bool = True) -> None:
    """The server is stopping: let the writes finish; what is still waiting
    to tell someone is picked up again at the next start."""
    telling = [t for t in _tasks if t.get_name().startswith("held-tell-")]
    if cancel_telling:
        for task in telling:
            task.cancel()
    waiting = [t for t in _tasks if not t.done()]
    if waiting:
        await asyncio.wait(waiting, timeout=1.0)


# ─── The rows ─────────────────────────────────────────────────────────────


async def _insert(record: Record, ttl_sec: float) -> None:
    o = record.origin
    try:
        async with session_scope() as s:
            await s.execute(text(
                "DELETE FROM held_announcements WHERE created_at < now() - make_interval(secs => :k)"),
                {"k": KEEP_SEC})
            await s.execute(text(
                "INSERT INTO held_announcements (ref, room_id, source, ask_room, thread_id, expires_at) "
                "VALUES (:ref, :room, :src, :ask, :thread, now() + make_interval(secs => :ttl))"),
                {"ref": record.ref, "room": record.room_id, "src": o.source, "ask": o.ask_room,
                 "thread": o.thread_id, "ttl": float(ttl_sec)})
    except Exception as e:  # noqa: BLE001 — V127 missing, or the database is away
        log.warning("intercom: held announcement not recorded: %s", type(e).__name__)


_COLS = "ref, room_id, source, ask_room, thread_id, routine_run_id, routine_step, outcome, reason"


async def _finish(app: Any, record: Record, reason: str | None) -> None:
    if record.saved is not None:
        await asyncio.wait({record.saved})
    for attempt in range(FINISH_TRIES):
        try:
            async with session_scope() as s:
                row = (await s.execute(text(
                    "UPDATE held_announcements SET outcome = :o, reason = :r, ended_at = now() "
                    f"WHERE ref = :ref AND outcome IS NULL RETURNING {_COLS}"),
                    {"o": "said" if reason is None else "dropped", "r": reason, "ref": record.ref})
                ).mappings().first()
            break
        except Exception as e:  # noqa: BLE001
            if attempt + 1 == FINISH_TRIES:
                log.warning("intercom: held announcement outcome not recorded: %s", type(e).__name__)
                return
            await asyncio.sleep(FINISH_RETRY_SEC)
    if row is not None:
        await _act(app, dict(row))


async def _act(app: Any, row: dict[str, Any]) -> None:
    """An ended line: its routine's record, or its sender."""
    if row["routine_run_id"] is not None:
        await _apply_routine(row)
    elif row["outcome"] == "dropped" and row["source"] in ("voice", "chat"):
        _spawn(_tell(app, row), f"held-tell-{row['room_id']}")


async def close_open(app: Any) -> None:
    """At boot: every line still open was lost with the last run. Telling
    runs on tasks of its own (the rooms aren't connected yet)."""
    try:
        async with session_scope() as s:
            rows = (await s.execute(text(
                "UPDATE held_announcements SET outcome = 'dropped', reason = 'restart', ended_at = now() "
                f"WHERE outcome IS NULL RETURNING {_COLS}"))).mappings().all()
            # Dropped before the restart, its sender not told yet.
            untold = (await s.execute(text(
                f"SELECT {_COLS} FROM held_announcements WHERE outcome = 'dropped' AND told_at IS NULL "
                "AND source IN ('voice', 'chat') AND routine_run_id IS NULL "
                "AND ended_at > now() - make_interval(secs => :w) AND NOT (ref = ANY(:seen))"),
                {"w": TELL_WAIT_SEC, "seen": [r["ref"] for r in rows]})).mappings().all()
    except Exception as e:  # noqa: BLE001 — V127 missing
        log.debug("held announcements: nothing read at boot: %s", type(e).__name__)
        return
    for row in [*rows, *untold]:
        if row["reason"] == "restart":
            log.warning("intercom: room=%s held announcement NOT said: server restarted", row["room_id"])
        await _act(app, dict(row))


def _room_words(room_id: str) -> str:
    from domovoi.handlers.shared import house_names
    from domovoi.handlers.shared.rooms import spoken_room

    return spoken_room(house_names.room_name(room_id))


def dashboard_sentence(room_id: str, reason: str) -> str:
    return f"Your announcement for {_room_words(room_id)} wasn't said: {WHY.get(reason, WHY['unavailable'])}."


def spoken_sentence(room_id: str, reason: str) -> str:
    return f"Your message for {_room_words(room_id)} wasn't said: {WHY.get(reason, WHY['unavailable'])}."


async def status(refs: list[str]) -> list[dict[str, Any]]:
    """What became of each line the caller holds a ``ref`` for:
    ``waiting``, ``said``, ``not_said`` (with the ``notice`` to show) or
    ``unknown`` (pruned, or never recorded)."""
    refs = [r for r in refs if r][:STATUS_MAX_REFS]
    found: dict[str, Any] = {}
    unreadable = False
    saving = {t for r, t in _saving.items() if r in refs}
    if saving:
        await asyncio.wait(saving, timeout=2.0)
    if refs:
        try:
            async with session_scope() as s:
                rows = (await s.execute(text(
                    f"SELECT {_COLS}, outcome IS NULL AND expires_at < now() - interval '2 minutes' AS stale "
                    "FROM held_announcements WHERE ref = ANY(:refs)"),
                    {"refs": refs})).mappings().all()
            found = {r["ref"]: r for r in rows}
        except Exception as e:  # noqa: BLE001
            unreadable = True
            log.debug("held announcements: status unreadable: %s", type(e).__name__)
    out = []
    for ref in refs:
        row = found.get(ref)
        if row is None or row["stale"]:
            # Unreadable now: still waiting, so the caller asks again.
            state = "waiting" if unreadable else "unknown"
            out.append({"ref": ref, "room_id": None, "state": state, "notice": None})
            continue
        state = {None: "waiting", "said": "said", "dropped": "not_said"}[row["outcome"]]
        out.append({
            "ref": ref, "room_id": row["room_id"], "state": state,
            "notice": dashboard_sentence(row["room_id"], row["reason"]) if state == "not_said" else None,
        })
    return out


# ─── Telling the sender ───────────────────────────────────────────────────


async def _told(ref: str) -> None:
    try:
        async with session_scope() as s:
            await s.execute(text("UPDATE held_announcements SET told_at = now() WHERE ref = :r"), {"r": ref})
    except Exception as e:  # noqa: BLE001
        log.debug("held announcements: told not recorded: %s", type(e).__name__)


async def _tell(app: Any, row: dict[str, Any]) -> None:
    words = spoken_sentence(row["room_id"], row["reason"])
    deadline = time.monotonic() + TELL_WAIT_SEC
    while True:
        try:
            done = (await _tell_chat(row, words) if row["source"] == "chat"
                    else await _tell_room(app, row, words))
        except Exception as e:  # noqa: BLE001 — tried again
            log.debug("held announcements: telling failed: %s", type(e).__name__)
            done = False
        if done:
            await _told(row["ref"])
            return
        if time.monotonic() >= deadline:
            log.warning("intercom: room=%s could not tell the sender a held announcement was not said",
                        row["room_id"])
            return
        await asyncio.sleep(TELL_RETRY_SEC)


async def _tell_room(app: Any, row: dict[str, Any], words: str) -> bool:
    """True when said (or never will be); False to try again."""
    sessions = getattr(app.state, "active_sessions", None) or {}
    sess = sessions.get(row["ask_room"])
    if sess is None or sess.announce_block() is not None:
        return False
    try:
        # Never held: a call there, and this waits for the next try.
        # The reason may name the assistant ("Domovoi restarted"); the room
        # name in the line is still filtered.
        from domovoi.friend_houses import messages

        said = messages.unheard(
            words, messages.without_assistant_name(messages.known_wake_phrases()))
        await sess.announce(said, kind="user", defer_to_capture=True, hold=False, own_words=True)
    except Exception as e:  # noqa: BLE001
        if type(e).__name__ == "AnnounceInterrupted":
            return True
        reason = getattr(e, "reason", None)
        if reason not in ("unsupported", "quiet_hours"):
            return False
        log.warning("intercom: room=%s can't be told a held announcement was not said: %s",
                    row["ask_room"], reason)
    return True


async def _tell_chat(row: dict[str, Any], words: str) -> bool:
    """A line in the sender's chat thread. Only after a reply, never
    between a person's message and its answer (that would mark it
    answered, ``typed_chat.ANSWERED_SQL``)."""
    if row["thread_id"] is None:
        return True
    async with session_scope() as s:
        if (await s.execute(text("SELECT 1 FROM chat_threads WHERE id = :t"),
                            {"t": row["thread_id"]})).first() is None:
            return True  # the chat was deleted
        wrote = (await s.execute(text(
            "INSERT INTO chat_messages (thread_id, role, content, stats, source) "
            "SELECT :t, 'assistant', :c, CAST(:st AS JSONB), 'typed' WHERE COALESCE("
            "(SELECT role FROM chat_messages WHERE thread_id = :t ORDER BY id DESC LIMIT 1), "
            "'assistant') = 'assistant' RETURNING id"),
            {"t": row["thread_id"], "c": words,
             "st": json.dumps({"fixed_reply": "held_not_said"})})).first()
        if wrote is None:
            return False
        await s.execute(text("UPDATE chat_threads SET updated_at = now() WHERE id = :t"),
                        {"t": row["thread_id"]})
        await s.execute(text("SELECT pg_notify('chat_changed', 'message')"))
    return True


# ─── Routine runs ─────────────────────────────────────────────────────────


async def link_routine(app: Any, record: Record, run_id: int, step: int) -> None:
    """This held line is step ``step`` of routine run ``run_id``. If it has
    ended already, the run is updated now."""
    if record.saved is not None:
        await asyncio.wait({record.saved})
    try:
        async with session_scope() as s:
            row = (await s.execute(text(
                "UPDATE held_announcements SET routine_run_id = :run, routine_step = :step "
                f"WHERE ref = :ref RETURNING {_COLS}"),
                {"run": run_id, "step": step, "ref": record.ref})).mappings().first()
    except Exception as e:  # noqa: BLE001
        log.warning("routine run %s: held line not linked: %s", run_id, type(e).__name__)
        return
    if row is not None and row["outcome"] is not None:
        await _apply_routine(dict(row))


async def _apply_routine(row: dict[str, Any]) -> None:
    from domovoi.routines import store

    room = _room_words(row["room_id"])
    if row["outcome"] == "said":
        line = f"Said in {room} after the call."
    else:
        line = f"Not said in {room}: {WHY.get(row['reason'], WHY['unavailable'])}."
    try:
        await store.held_step_ended(
            row["routine_run_id"], row["routine_step"], row["ref"],
            said=row["outcome"] == "said", line=line)
    except Exception as e:  # noqa: BLE001
        log.warning("routine run %s: not updated: %s", row["routine_run_id"], type(e).__name__)
