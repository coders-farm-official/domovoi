"""Why a satellite's links look the way they do (the room drawer): when
its voice socket last closed, what went wrong lately, and whether its music
plays in step with the room.

Closes, the `error` frames the house sends and the problems a satellite
reports itself are kept in
``satellite_link_events`` (V131), so they survive a restart: per satellite
the last :data:`KEEP` of each, nothing older than :data:`KEEP_DAYS` days.
What is stored is the time, a code from the lists below, how long the
connection had lasted, the satellite's software version and whether it came
over IPv4 or IPv6. The words shown are fixed sentences chosen from codes:
no message text is kept (an exception's text can hold what was said). The
one string a device chooses is its version label, kept only for a
connection the house accepted, in the shape ``streaming`` allows it.

The column ``after_ready`` means the house can vouch for who it was: the
connection was accepted AND proved its pairing key. Everything else (a
refusal before `ready`, a session without a key) is marked unverified, kept
apart, one row per reason for errors, and never the headline while a
verified one exists.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import text

from domovoi.db.session import session_scope

log = logging.getLogger(__name__)

#: How long a satellite's `ready` waits for its room's music player to be
#: set up. The set-up carries on after it; `ready` must not hang on Docker.
PLAYER_SETUP_WAIT_S = 30.0

# Set-ups still running after their wait, held until they finish.
_late_setups: set[asyncio.Future] = set()

#: WebSocket close codes, in words.
_CLOSE_WORDS = {
    1000: "the satellite closed the connection",
    1001: "the satellite went away (restarting or shutting down)",
    1006: "the connection dropped without a goodbye (usually Wi-Fi or power)",
    1011: "the connection stopped answering",
    1012: "the house restarted",
}

#: /v1/room-audio refusals (RoomAudioSession), in words.
_AUDIO_REFUSALS = {
    "pairing_rejected": "the house turned down its pairing",
    "proto_unsupported": "its software and the house's don't match",
    "not_in_room": "the house doesn't have it in a room yet",
    "bad_hello": "the house couldn't read what it sent",
}


#: Kept per satellite: this many closes and this many errors.
KEEP = 20
KEEP_DAYS = 30
#: A connected satellite's events wait per satellite and kind, at most
#: :data:`KEEP` of each, the newest by event time (what the table itself
#: would keep of them), and one writer takes the queues in turns: one
#: satellite's flood takes nothing from another's. Refusals before `ready`
#: (anyone on the network can cause them) have their own, smaller allowance.
#:
#: Queues for names not read from the house's satellites are limited to this
#: many (with strict pairing off anyone can bring a new name to `ready`); the
#: oldest of them makes room. A satellite the house has is never refused.
MAX_QUEUES = 200
#: A failed write is tried once more after this long, then dropped.
RETRY_AFTER_S = 0.5
#: A dropped write is warned about this often at most (a database that is
#: down would otherwise fill the log).
WARN_EVERY_S = 60.0
#: Unverified events of a satellite the house has wait in its own few
#: places, which no other name can take. The shared cap is for the moment
#: before the house's names have been read.
MAX_PENDING_REFUSALS = 20
MAX_PENDING_REFUSALS_PER_SATELLITE = 3
#: How often the names the house has are read again (a new satellite).
KNOWN_REFRESH_S = 30.0
#: Before an unfamiliar name is judged they are read again, at most this
#: often, and waited for only so long.
JUDGE_REFRESH_S = 1.0
#: A refusal repeated for one satellite is written this often at most; what
#: arrives meanwhile is counted into the one waiting.
REFUSAL_GAP_S = 5.0
_WRITE_TIMEOUT_S = 5.0

#: Every `error` the house sends a satellite, in words. The keys are the
#: codes stored. test_link_history_events.py checks that every `error` in
#: streaming.py and on /v1/room-audio has one.
ERROR_WORDS = {
    # Refused before `ready` (the socket is closed after it).
    "hello_required": "it didn't introduce itself first",
    "hello_repeated": "it introduced itself twice on one connection",
    "satellite_id_mismatch": "it gave one name in the address and another inside",
    "bad_room_id": "its name isn't one the house can use",
    "pairing_rejected": "the house turned down a connection in its name (the pairing key didn't match)",
    "tokenless_shared_room": "it has no pairing key and its room already has a device",
    # Approval.
    "awaiting_approval": "it is waiting to be approved on the dashboard",
    "approval_code_invalid": "the approval code it brought isn't a usable code",
    "approval_code_mismatch": "the code typed on the dashboard wasn't this device's",
    "approval_conflict": "another device is already waiting for approval under its name",
    "approval_declined": "it declined the approval for now",
    "approval_pake_invalid": "its approval message couldn't be read (update its software)",
    "approval_throttled": "too many approval requests at once",
    "approval_unavailable": "the house couldn't record or run the approval",
    "approval_withdrawn": "it withdrew its approval request",
    # While connected.
    "invalid_json": "the house couldn't read a message it sent",
    "unknown_control": "it sent a message this house doesn't know (their software may not match)",
    "speech_failed": "the house couldn't make the spoken reply (the voice engine failed)",
    "turn_timeout_speech": "the house gave up: understanding the words took too long",
    "turn_timeout_voice_id": "the house gave up: recognising the voice took too long",
    "turn_timeout_reply": "the house gave up: working out the reply took too long",
    "turn_timeout_other": "the house gave up: the reply took too long",
    "turn_failed_speech": "something went wrong on the house while understanding the words",
    "turn_failed_voice_id": "something went wrong on the house while recognising the voice",
    "turn_failed_reply": "something went wrong on the house while answering",
    "turn_failed_other": "something went wrong on the house while answering",
    "chat_failed": "a chat reply failed on the house",
    # The in-step sound connection (/v1/room-audio).
    "audio_pairing_rejected": "in-step sound: the house turned down its pairing",
    "audio_proto_unsupported": "in-step sound: its software and the house's don't match",
    "audio_not_in_room": "in-step sound: the house doesn't have it in a room yet",
    "audio_bad_hello": "in-step sound: the house couldn't read what it sent",
    "other": "the house reported an error",
}


#: A satellite's own problems (satellite/problem_ring.py), by the code it
#: sends: red lights the house can't see. Any other code is dropped.
SATELLITE_WORDS = {
    "too_loud": "the room was too loud to make out what was said",
    "no_reply": "the house didn't answer in time",
    "reply_stalled": "the house stopped part-way through a reply",
    "unreachable_at_wake": "it couldn't reach the house when the wake word was heard",
    "no_microphone": "its microphone couldn't be opened",
    "startup_failed": "it couldn't start up properly",
    "wifi_join_failed": "it couldn't join the Wi-Fi network",
}
#: Kept after a code whose time came from a clock that was wrong.
CLOCK_MARK = ":clock"
#: A time before this is no satellite's: its clock was never set.
CLOCK_FLOOR = datetime(2020, 1, 1, tzinfo=timezone.utc).timestamp()
#: One satellite's own problems taken in :data:`REPORT_WINDOW_S`.
REPORT_MAX = 30
REPORT_WINDOW_S = 600.0


def _check_report(app: Any, satellite_id: str, events: Any,
                  family: str | None) -> tuple[list[dict[str, Any]], list[int]]:
    """A `problem_report` as (rows to store, ids to acknowledge at once).
    Only a code from :data:`SATELLITE_WORDS`, a time and the satellite's id
    for it are read. What can never be stored is acknowledged, so it is not
    sent for ever; what is over the limit is not, so it stays on the card."""
    rows: list[dict[str, Any]] = []
    refused: list[int] = []
    if not isinstance(events, list):
        return rows, refused
    budgets = getattr(app.state, "link_history_reports", None)
    if budgets is None:
        budgets = app.state.link_history_reports = {}
    mono = time.monotonic()
    recent = [t for t in budgets.get(satellite_id, ()) if mono - t < REPORT_WINDOW_S]
    budgets[satellite_id] = recent
    now = datetime.now(timezone.utc).timestamp()
    for event in events[:KEEP]:
        if not isinstance(event, dict):
            continue
        ident = event.get("id")
        if type(ident) is not int or not 0 <= ident < 2 ** 53:
            continue
        code = event.get("code")
        if not isinstance(code, str) or code not in SATELLITE_WORDS:
            refused.append(ident)
            continue
        if len(recent) >= REPORT_MAX:
            break
        at = event.get("at")
        # A Pi with no network at boot has no clock: a time that cannot be
        # (never set, or ahead) is kept as the time it arrived, with a mark.
        # (A NaN fails both comparisons.) An honest one past the window is
        # dropped, and acknowledged so it leaves the card.
        sound = type(at) in (int, float) and CLOCK_FLOOR <= at <= now + 300
        if sound and at < now - KEEP_DAYS * 86400:
            refused.append(ident)
            continue
        recent.append(mono)
        rows.append({
            "satellite_id": satellite_id, "kind": "error",
            "at": datetime.fromtimestamp(at if sound else now, timezone.utc),
            "reason": code if sound else code + CLOCK_MARK,
            "close_code": None, "after_ready": True, "connected_sec": None,
            "version": None, "family": family, "times": 1,
            "report": True, "id": ident,
        })
    return rows, refused


async def take_report(app: Any, satellite_id: str, events: Any, *,
                      family: str | None = None) -> list[int]:
    """Store a satellite's own problems, all in one transaction, and return
    the ids it may now delete: those stored, and those never storable.
    Reports are written one at a time. Never raises."""
    try:
        rows, ids = _check_report(app, satellite_id, events, family)
        if not rows:
            return ids
        loop = asyncio.get_running_loop()
        held = getattr(app.state, "link_history_report_turn", None)
        if held is None or held[0] is not loop:
            held = app.state.link_history_report_turn = (loop, asyncio.Lock())
        async with held[1]:
            async with asyncio.timeout(_WRITE_TIMEOUT_S):
                stored = await _store_many(rows)
        return ids + [r["id"] for r in rows] if stored else ids
    except Exception as e:  # noqa: BLE001 — not acknowledged: sent again
        log.debug("link history: report not kept: %s", type(e).__name__)
        return []


def start_report(app: Any, satellite_id: str, events: Any, *, family: str | None,
                 acknowledge: Any) -> None:
    """:func:`take_report` in the background, then ``await
    acknowledge(ids)``. One report per satellite at a time: another that
    arrives meanwhile is left unanswered, so it comes again."""
    try:
        _ensure_state(app.state)
        reporting = app.state.link_history_reporting
        if any(t.get_name() == satellite_id for t in reporting):
            return

        async def _take() -> None:
            ids = await take_report(app, satellite_id, events, family=family)
            if ids:
                await acknowledge(ids)

        _hold(app.state, asyncio.get_running_loop().create_task(_take(), name=satellite_id),
              reporting)
    except Exception as e:  # noqa: BLE001
        log.debug("link history: report not started: %s", type(e).__name__)


def is_known(app: Any, satellite_id: str) -> bool:
    """Whether the house has a satellite of this name, as last read."""
    known = getattr(getattr(app, "state", None), "link_history_known", None)
    return known is not None and satellite_id in known


def unknown_attempts(app: Any) -> dict[str, Any] | None:
    """How often something under a name the house doesn't have was turned
    away since the server started. Counted, never stored."""
    seen = getattr(app.state, "link_history_unknown", None)
    return dict(seen) if seen else None


async def load_known(app: Any) -> None:
    """The names of the satellites the house has."""
    try:
        async with session_scope() as s:
            rows = await s.execute(text("SELECT satellite_id FROM satellites"))
            app.state.link_history_known = {r[0] for r in rows.all()}
    except Exception as e:  # noqa: BLE001 — keep what was known
        log.debug("link history: satellite names unread: %s", type(e).__name__)


async def refresh_for(app: Any, satellite_id: str) -> None:
    """Read the house's names again before a name not among them is judged: a
    satellite added a moment ago is not a stranger. Bounded in time and rate
    (callers share one read). Never raises."""
    try:
        state = app.state
        known = getattr(state, "link_history_known", None)
        if known is not None and satellite_id in known:
            return
        loop = asyncio.get_running_loop()
        _refresh_known(state, app, loop, every=JUDGE_REFRESH_S)
        task = getattr(state, "link_history_known_task", None)
        if task is not None and not task.done() and task.get_loop() is loop:
            await asyncio.wait({task}, timeout=JUDGE_REFRESH_S)
    except Exception as e:  # noqa: BLE001
        log.debug("link history: names not refreshed: %s", type(e).__name__)


def _refresh_known(state: Any, app: Any, loop: Any, *,
                   every: float | None = None) -> None:
    task = getattr(state, "link_history_known_task", None)
    if task is not None and not task.done() and task.get_loop() is loop:
        return
    now = time.monotonic()
    every = KNOWN_REFRESH_S if every is None else every
    if now - getattr(state, "link_history_known_at", float("-inf")) < every:
        return
    state.link_history_known_at = now
    state.link_history_known_task = loop.create_task(load_known(app))


def error_code(payload: dict[str, Any], hint: str | None = None) -> str:
    """The stored code of an `error` frame: its ``reason``, else what the
    sender said it was (``hint``), else what its fixed message says. The
    message itself is never stored."""
    for code in (payload.get("reason"), hint):
        if isinstance(code, str) and code in ERROR_WORDS:
            return code
    message = payload.get("message")
    if message == "invalid json":
        return "invalid_json"
    if message == "chat reply failed":
        return "chat_failed"
    if isinstance(message, str) and message.startswith("unknown control type:"):
        return "unknown_control"
    return "other"


def address_family(ws: Any) -> str | None:
    """"ipv4" or "ipv6" for a socket's peer; the address is not kept."""
    host = getattr(getattr(ws, "client", None), "host", None)
    try:
        ip = ipaddress.ip_address(str(host).split("%")[0])
    except ValueError:
        return None
    if ip.version == 6 and ip.ipv4_mapped is None:
        return "ipv6"
    return "ipv4"


def record(app: Any, satellite_id: str, *, kind: str, reason: str,
           after_ready: bool, close_code: int | None = None,
           connected_since: float | None = None, version: str | None = None,
           family: str | None = None, at: datetime | None = None) -> None:
    """Keep one close or error, in the background. Never raises: a
    diagnostic must not break the connection it describes."""
    try:
        state = app.state
        _ensure_state(state)
        event = {
            "satellite_id": str(satellite_id),
            "kind": kind,
            "at": at or datetime.now(timezone.utc),
            "reason": reason,
            "close_code": close_code if isinstance(close_code, int) else None,
            "after_ready": bool(after_ready),
            "connected_sec": (max(0, int(time.monotonic() - connected_since))
                              if connected_since is not None else None),
            "version": version,
            "family": family,
            "times": 1,
        }
        loop = asyncio.get_running_loop()
        if after_ready:
            _refresh_known(state, app, loop)
            _queue_in_order(state, loop, event)
        else:
            _refresh_known(state, app, loop)
            _queue_refusal(state, loop, event)
    except Exception as e:  # noqa: BLE001
        log.debug("link history: not recorded: %s", type(e).__name__)


def _ensure_state(state: Any) -> None:
    if not hasattr(state, "link_history_pending"):
        state.link_history_pending = set()
        state.link_history_queues = {}
        state.link_history_refusing = set()
        state.link_history_reporting = set()
        state.link_history_waiting = {}
        state.link_history_written = {}


_warned_at = float("-inf")


async def _write(event: dict[str, Any]) -> bool:
    global _warned_at
    for attempt in (1, 2):
        try:
            async with asyncio.timeout(_WRITE_TIMEOUT_S):
                return await _store(event)
        except Exception as e:  # noqa: BLE001
            if attempt == 1:
                await asyncio.sleep(RETRY_AFTER_S)
                continue
            now = time.monotonic()
            if now - _warned_at >= WARN_EVERY_S:
                _warned_at = now
                log.warning("satellite history not kept (%s of %s, tried twice): %s",
                            event["kind"], event["satellite_id"], type(e).__name__)
    return False


def _hold(state: Any, task: asyncio.Task, group: set) -> None:
    for tasks in (state.link_history_pending, group):
        tasks.add(task)
        task.add_done_callback(tasks.discard)


def _queue_in_order(state: Any, loop: Any, event: dict[str, Any]) -> None:
    queues = state.link_history_queues
    key = (event["satellite_id"], event["kind"])
    waiting = queues.get(key)
    if waiting is None:
        known = getattr(state, "link_history_known", None) or ()
        if key[0] not in known:
            others = [k for k in queues if k[0] not in known]
            if len(others) >= MAX_QUEUES:
                del queues[others[0]]
        waiting = queues[key] = deque()
    if len(waiting) >= KEEP:
        oldest = min(range(len(waiting)), key=lambda i: waiting[i]["at"])
        if waiting[oldest]["at"] > event["at"]:
            return  # older than all that wait: the table would prune it
        del waiting[oldest]
    waiting.append(event)
    writer = getattr(state, "link_history_writer", None)
    if writer is not None and not writer.done() and writer.get_loop() is loop:
        return

    async def _drain_queues() -> None:
        while queues:
            key = next(iter(queues))
            waiting = queues.pop(key)
            event = waiting.popleft()
            if waiting:
                queues[key] = waiting  # to the back: each in turn
            await _write(event)

    state.link_history_writer = task = loop.create_task(_drain_queues())
    _hold(state, task, set())


def _queue_refusal(state: Any, loop: Any, event: dict[str, Any]) -> None:
    """Unverified events are written one at a time (each write is a database
    connection), and each holds its place until it is written. A name the
    house doesn't have is only counted."""
    known = getattr(state, "link_history_known", None)
    if known is not None and event["satellite_id"] not in known:
        seen = getattr(state, "link_history_unknown", None)
        state.link_history_unknown = {
            "count": (seen["count"] if seen else 0) + 1,
            "last_at": event["at"].isoformat(),
        }
        return
    key = (event["satellite_id"], event["kind"], event["reason"])
    waiting = state.link_history_waiting.get(key)
    if waiting is not None:
        waiting["times"] += 1
        waiting["at"], waiting["family"] = event["at"], event["family"]
        return
    refusing = state.link_history_refusing
    if (known is None and len(refusing) >= MAX_PENDING_REFUSALS) or sum(
            t.get_name() == key[0] for t in refusing) >= MAX_PENDING_REFUSALS_PER_SATELLITE:
        return
    state.link_history_waiting[key] = event
    now = time.monotonic()
    written = state.link_history_written
    for old in [k for k, at in written.items() if now - at >= REFUSAL_GAP_S]:
        del written[old]
    delay = written[key] + REFUSAL_GAP_S - now if key in written else 0.0
    held = getattr(state, "link_history_turn", None)
    if held is None or held[0] is not loop:
        held = state.link_history_turn = (loop, asyncio.Lock())

    async def _later() -> None:
        try:
            if delay > 0:
                await asyncio.sleep(delay)
            async with held[1]:
                state.link_history_waiting.pop(key, None)
                written[key] = time.monotonic()
                await _write(event)
        finally:
            if state.link_history_waiting.get(key) is event:
                del state.link_history_waiting[key]

    _hold(state, loop.create_task(_later(), name=key[0]), refusing)


async def drain(app: Any, timeout: float = 2.0) -> None:
    """Let the writes still waiting finish (a stop, and tests)."""
    pending = set(getattr(app.state, "link_history_pending", None) or ())
    if pending:
        await asyncio.wait(pending, timeout=timeout)


async def _store(event: dict[str, Any]) -> bool:
    return await _store_many([event])


async def _store_many(events: list[dict[str, Any]]) -> bool:
    """One satellite's events in one transaction. False: the house has no
    such satellite, and nothing was stored."""
    async with session_scope() as s:
        # Only a satellite the house has: a made-up name stores nothing.
        known = await s.execute(
            text("SELECT 1 FROM satellites WHERE satellite_id = :satellite_id"),
            events[0],
        )
        if known.first() is None:
            return False
        for event in events:
            await _put(s, event)
        now = datetime.now(timezone.utc)
        await s.execute(text("DELETE FROM satellite_link_events WHERE at < :cutoff"),
                        {"cutoff": now - timedelta(days=KEEP_DAYS)})
        for kind, after_ready in sorted({(e["kind"], e["after_ready"]) for e in events}):
            await s.execute(text(
                "DELETE FROM satellite_link_events WHERE satellite_id = :satellite_id "
                "AND kind = :kind AND after_ready = :after_ready AND id NOT IN ("
                "SELECT id FROM satellite_link_events WHERE satellite_id = :satellite_id "
                "AND kind = :kind AND after_ready = :after_ready "
                "ORDER BY at DESC, id DESC LIMIT :keep)"),
                {"satellite_id": events[0]["satellite_id"], "kind": kind,
                 "after_ready": after_ready, "keep": KEEP})
    return True


async def _put(s: Any, event: dict[str, Any]) -> None:
    same = ("WHERE satellite_id = :satellite_id AND kind = :kind AND reason = :reason "
            "AND after_ready = :after_ready")
    if event.get("report"):
        if event["reason"].endswith(CLOCK_MARK):
            # Its time is the arrival's, so a report sent again (a lost
            # acknowledgement) is counted into the one just stored.
            again = await s.execute(text(
                f"UPDATE satellite_link_events SET repeats = repeats + 1 {same} "
                "AND at >= :since RETURNING id"),
                {**event, "since": event["at"] - timedelta(minutes=60)})
        else:
            again = await s.execute(text(
                f"SELECT 1 FROM satellite_link_events {same} AND at = :at"), event)
        if again.first() is not None:
            return
    elif not event["after_ready"] and event["kind"] == "error":
        again = await s.execute(text(
            "UPDATE satellite_link_events SET repeats = repeats + :times, at = :at, "
            f"address_family = :family {same} RETURNING id"), event)
        if again.first() is not None:
            return
    await s.execute(text(
        "INSERT INTO satellite_link_events (satellite_id, kind, at, reason, "
        "close_code, after_ready, connected_sec, version, address_family, repeats) VALUES "
        "(:satellite_id, :kind, :at, :reason, :close_code, :after_ready, "
        ":connected_sec, :version, :family, :times)"), event)


def _close_label(reason: str, code: int | None) -> str:
    if reason == "replaced":
        return "it connected again, replacing this connection"
    return _CLOSE_WORDS.get(code, "the connection closed")


def _entry(row: Any) -> dict[str, Any]:
    reason, mark, _ = row["reason"].partition(CLOCK_MARK)
    if row["kind"] == "close":
        label = _close_label(reason, row["close_code"])
    else:
        label = (ERROR_WORDS.get(reason) or SATELLITE_WORDS.get(reason)
                 or ERROR_WORDS["other"])
    if not row["after_ready"]:
        label += (", while connecting (unverified device)" if row["connected_sec"] is None
                  else " (unverified device)")
    if mark:
        label += " (the satellite's clock was wrong: this is when it was sent)"
    return {
        "at": row["at"].astimezone(timezone.utc).isoformat(),
        "reason": reason,
        "code": row["close_code"],
        "label": label,
        "times": row["repeats"],
        "unverified": not row["after_ready"],
        "connected_sec": row["connected_sec"],
        "version": row["version"],
        "address_family": row["address_family"],
    }


async def history(s: Any, satellite_id: str) -> dict[str, Any]:
    """One satellite's kept closes and errors, newest first, and
    ``last_problem``: the newest verified error, else the newest unverified
    one (anyone can cause those), else None."""
    rows = (await s.execute(text(
        "SELECT kind, at, reason, close_code, connected_sec, version, "
        "address_family, repeats, after_ready FROM satellite_link_events "
        "WHERE satellite_id = :r AND at >= :cutoff ORDER BY at DESC, id DESC"),
        {"r": satellite_id,
         "cutoff": datetime.now(timezone.utc) - timedelta(days=KEEP_DAYS)},
    )).mappings().all()
    errors = [_entry(r) for r in rows if r["kind"] == "error"]
    return {
        "satellite_id": satellite_id,
        "last_problem": next((e for e in errors if not e["unverified"]),
                             errors[0] if errors else None),
        "errors": errors,
        "closes": [_entry(r) for r in rows if r["kind"] == "close"],
    }


async def stored_last_closes() -> dict[str, dict[str, Any]]:
    """Each satellite's newest kept close, for the room drawer's line after
    a restart. {} on failure."""
    try:
        async with session_scope() as s:
            rows = (await s.execute(text(
                "SELECT DISTINCT ON (satellite_id) satellite_id, at, reason, close_code "
                "FROM satellite_link_events WHERE kind = 'close' AND at >= :cutoff "
                "ORDER BY satellite_id, after_ready DESC, at DESC, id DESC"),
                {"cutoff": datetime.now(timezone.utc) - timedelta(days=KEEP_DAYS)},
            )).mappings().all()
    except Exception as e:  # noqa: BLE001
        log.debug("link history: last closes unavailable: %s", type(e).__name__)
        return {}
    return {r["satellite_id"]: {
        "at": r["at"].astimezone(timezone.utc).isoformat(),
        "code": r["close_code"],
        "label": _close_label(r["reason"], r["close_code"]),
    } for r in rows}


async def bounded_player_setup(ensure_room: Any, room_id: str,
                               wait_s: float | None = None) -> None:
    """``ensure_room(room_id)``, waited for only so long: a `docker run` that
    hangs used to hold back `ready`, and the satellite stayed deaf."""
    wait_s = PLAYER_SETUP_WAIT_S if wait_s is None else wait_s
    task = asyncio.ensure_future(ensure_room(room_id))
    done, _ = await asyncio.wait({task}, timeout=wait_s)
    if done:
        task.result()
        return

    def _late(t: asyncio.Future) -> None:
        _late_setups.discard(t)
        if not t.cancelled() and t.exception() is not None:
            log.warning("MPD provisioning failed for room=%s (music will be "
                        "unavailable): %s", room_id, t.exception())

    _late_setups.add(task)
    task.add_done_callback(_late)
    log.warning("MPD provisioning for room=%s is taking over %.0fs: connecting the "
                "satellite without waiting for it", room_id, wait_s)


def note_close(app: Any, satellite_id: str, code: int | None, *, replaced: bool = False,
               connected_since: float | None = None, version: str | None = None,
               family: str | None = None, verified: bool = True) -> None:
    """Keep when and why this satellite's voice socket last closed."""
    store = getattr(app.state, "satellite_last_close", None)
    if store is None:
        store = app.state.satellite_last_close = {}
    reason = "replaced" if replaced else "closed"
    why = _close_label(reason, code)
    if verified:  # anyone can close a connection under this name
        store[satellite_id] = {
            "at": datetime.now(timezone.utc).isoformat(),
            "code": code if isinstance(code, int) else None,
            "label": why,
        }
    log.info("ws %s closed (code %s): %s", satellite_id, code, why)
    record(app, satellite_id, kind="close", reason=reason, after_ready=verified,
           close_code=code, connected_since=connected_since, version=version,
           family=family)


def last_close(app: Any, satellite_id: str) -> dict[str, Any] | None:
    return (getattr(app.state, "satellite_last_close", None) or {}).get(satellite_id)


def music_path(app: Any, live: Any, satellite_id: str, room_id: str) -> dict[str, Any] | None:
    """How a connected satellite gets its room's music
    (domovoi/room_sound.py): ``{path, label}`` with ``path`` ``synced`` (in
    step with the room), ``own_player`` (its own stream player) or ``none``
    (other speakers play in step and this one can't). None when offline."""
    if live is None:
        return None
    from domovoi import room_sound

    speakers = room_sound.synced_speakers(app, room_id)
    if satellite_id in speakers:
        return {"path": "synced", "label": "plays in step with the room"}
    if not room_sound.plays_room_audio(live):
        why = "its software can't play in step"
    else:
        pl = room_sound.playout(app)
        reason, host = (getattr(pl, "refused", None) or {}).get(satellite_id, (None, None))
        here = getattr(getattr(getattr(live, "ws", None), "client", None), "host", None)
        if host != here:
            reason = None  # someone else's knock under this name
        why = _AUDIO_REFUSALS.get(reason, "its in-step sound connection isn't open")
    if speakers:
        return {"path": "none",
                "label": f"not getting the room's music: {why}"}
    return {"path": "own_player",
            "label": f"plays on its own, and can lag a few seconds behind: {why}"}
