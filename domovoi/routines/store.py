"""Routines in the database (V097): the rows, the run log and the
scheduler's claim. Every write here has passed domovoi/routines/model.py.

The claim (:func:`claim`) is the one rule that keeps a scheduled time from
running twice: it moves ``next_run_at`` from the time being run to the next
one in a single UPDATE that matches only while the row still holds the old
time. Two ticks (or two cores, or a tick racing a restart) can't both win,
and a crash after the claim loses that one run instead of repeating it.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from sqlalchemy import text

from domovoi.db.session import session_scope
from domovoi.routines import model
from domovoi.routines import schedule as schedule_mod

#: Runs kept per routine.
RUNS_KEPT = 20
#: Routines a house may have.
MAX_ROUTINES = 100

_COLS = (
    "id, name, enabled, definition, next_run_at, last_run_at, last_result, last_detail, "
    "created_at, updated_at"
)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _definition(value: Any) -> dict[str, Any]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def _row(r: Any) -> dict[str, Any]:
    return {
        "id": int(r[0]),
        "name": r[1],
        "enabled": bool(r[2]),
        "definition": _definition(r[3]),
        "next_run_at": _iso(r[4]),
        "last_run_at": _iso(r[5]),
        "last_result": r[6],
        "last_detail": r[7],
        "created_at": _iso(r[8]),
        "updated_at": _iso(r[9]),
    }


async def list_all() -> list[dict[str, Any]]:
    async with session_scope() as s:
        rows = (await s.execute(text(f"SELECT {_COLS} FROM routines ORDER BY lower(name), id"))).all()
    return [_row(r) for r in rows]


async def get(routine_id: int) -> dict[str, Any] | None:
    async with session_scope() as s:
        r = (await s.execute(text(f"SELECT {_COLS} FROM routines WHERE id = :id"),
                             {"id": routine_id})).first()
    return _row(r) if r is not None else None


def keys_of(name: str, definition: dict[str, Any]) -> set[str]:
    """The words that start a routine: its name and its phrases, as keys."""
    out = {model.phrase_key(name)}
    out.update(model.phrase_key(p) for p in definition.get("phrases") or [])
    out.discard("")
    return out


async def _clash(session: Any, name: str, definition: dict[str, Any], own_id: int | None) -> str | None:
    rows = (await session.execute(text("SELECT id, name, definition FROM routines"))).all()
    mine = keys_of(name, definition)
    for rid, other_name, other_def in rows:
        if own_id is not None and int(rid) == own_id:
            continue
        if model.phrase_key(other_name) == model.phrase_key(name):
            return f"There's already a routine called {other_name}."
        shared = mine & keys_of(other_name, _definition(other_def))
        if shared:
            return f"“{sorted(shared)[0]}” already starts {other_name}."
    return None


def next_run(definition: dict[str, Any], enabled: bool, after: datetime) -> datetime | None:
    if not enabled:
        return None
    return schedule_mod.next_after(definition.get("schedules") or [], after)


async def create(name: str, enabled: bool, definition: dict[str, Any], *, now: datetime) -> dict[str, Any]:
    async with session_scope() as s:
        await s.execute(text("LOCK TABLE routines IN SHARE ROW EXCLUSIVE MODE"))
        count = (await s.execute(text("SELECT count(*) FROM routines"))).scalar() or 0
        if count >= MAX_ROUTINES:
            raise model.RoutineError(f"A house can have at most {MAX_ROUTINES} routines.")
        clash = await _clash(s, name, definition, None)
        if clash:
            raise model.RoutineError(clash)
        r = (await s.execute(text(
            "INSERT INTO routines (name, name_key, enabled, definition, next_run_at) "
            "VALUES (:n, :k, :e, CAST(:d AS jsonb), :nx) RETURNING " + _COLS
        ), {"n": name, "k": model.phrase_key(name), "e": enabled,
            "d": json.dumps(definition), "nx": next_run(definition, enabled, now)})).first()
    return _row(r)


async def update(
    routine_id: int, name: str, enabled: bool, definition: dict[str, Any], *, now: datetime,
) -> dict[str, Any] | None:
    async with session_scope() as s:
        await s.execute(text("LOCK TABLE routines IN SHARE ROW EXCLUSIVE MODE"))
        clash = await _clash(s, name, definition, routine_id)
        if clash:
            raise model.RoutineError(clash)
        r = (await s.execute(text(
            "UPDATE routines SET name = :n, name_key = :k, enabled = :e, "
            "definition = CAST(:d AS jsonb), next_run_at = :nx, updated_at = now() "
            "WHERE id = :id RETURNING " + _COLS
        ), {"id": routine_id, "n": name, "k": model.phrase_key(name), "e": enabled,
            "d": json.dumps(definition), "nx": next_run(definition, enabled, now)})).first()
    return _row(r) if r is not None else None


async def delete(routine_id: int) -> bool:
    async with session_scope() as s:
        r = (await s.execute(text("DELETE FROM routines WHERE id = :id RETURNING id"),
                             {"id": routine_id})).first()
    return r is not None


async def due(now: datetime) -> list[dict[str, Any]]:
    """Enabled routines whose next time is at or before ``now``."""
    async with session_scope() as s:
        rows = (await s.execute(text(
            f"SELECT {_COLS} FROM routines WHERE enabled AND next_run_at IS NOT NULL "
            "AND next_run_at <= :now ORDER BY next_run_at, id"
        ), {"now": now})).all()
    return [_row(r) for r in rows]


async def claim(routine_id: int, was: datetime, then: datetime | None) -> bool:
    """Move ``next_run_at`` from ``was`` to ``then``; True only for the
    caller that moved it (see the module note)."""
    async with session_scope() as s:
        r = (await s.execute(text(
            "UPDATE routines SET next_run_at = :then WHERE id = :id AND next_run_at = :was RETURNING id"
        ), {"id": routine_id, "was": was, "then": then})).first()
    return r is not None


async def record_run(
    routine_id: int, *, trigger: str, room_id: str | None, scheduled_for: datetime | None,
    started_at: datetime, result: str, detail: str, steps: list[dict[str, Any]],
) -> int:
    """Log one run, keep the newest :data:`RUNS_KEPT`, and note it on the
    routine for the list."""
    async with session_scope() as s:
        run_id = int((await s.execute(text(
            "INSERT INTO routine_runs (routine_id, trigger_kind, room_id, scheduled_for, started_at, "
            "finished_at, result, detail, steps) VALUES (:r, :t, :room, :sf, :st, now(), :res, :d, "
            "CAST(:steps AS jsonb)) RETURNING id"
        ), {"r": routine_id, "t": trigger, "room": room_id, "sf": scheduled_for, "st": started_at,
            "res": result, "d": detail or None, "steps": json.dumps(steps)})).scalar_one())
        await s.execute(text(
            "DELETE FROM routine_runs WHERE routine_id = :r AND id NOT IN ("
            "SELECT id FROM routine_runs WHERE routine_id = :r ORDER BY started_at DESC, id DESC LIMIT :k)"
        ), {"r": routine_id, "k": RUNS_KEPT})
        await s.execute(text(
            "UPDATE routines SET last_run_at = :st, last_result = :res, last_detail = :d WHERE id = :r"
        ), {"r": routine_id, "st": started_at, "res": result, "d": detail or None})
    return run_id


async def held_step_ended(run_id: int, step: int, ref: str, *, said: bool, line: str) -> None:
    """A line step ``step`` held for a call was said, or never will be:
    the step, the run and (if it is the newest) the routine say so."""
    from domovoi.routines.runner import summarise

    async with session_scope() as s:
        row = (await s.execute(text(
            "SELECT routine_id, started_at, steps FROM routine_runs WHERE id = :i FOR UPDATE"),
            {"i": run_id})).first()
        if row is None:
            return  # pruned, or the routine was deleted
        steps = row[2] if not isinstance(row[2], str) else json.loads(row[2])
        entry = next((e for e in steps if e.get("n") == step), None)
        if entry is None or ref not in (entry.get("held") or {}):
            return
        before = entry["held"].pop(ref)
        entry["detail"] = (entry.get("detail") or "").replace(before, line, 1)
        if not said:
            entry["other_failed"] = True
        entry["status"] = "ok" if not entry["held"] and not entry.get("other_failed") else "failed"
        result, detail = summarise(steps)
        await s.execute(text(
            "UPDATE routine_runs SET result = :res, detail = :d, steps = CAST(:steps AS jsonb) "
            "WHERE id = :i"), {"res": result, "d": detail or None, "steps": json.dumps(steps), "i": run_id})
        await s.execute(text(
            "UPDATE routines SET last_result = :res, last_detail = :d WHERE id = :r AND last_run_at = :st"),
            {"res": result, "d": detail or None, "r": row[0], "st": row[1]})


async def runs(routine_id: int) -> list[dict[str, Any]]:
    async with session_scope() as s:
        rows = (await s.execute(text(
            "SELECT id, trigger_kind, room_id, scheduled_for, started_at, finished_at, result, detail, steps "
            "FROM routine_runs WHERE routine_id = :r ORDER BY started_at DESC, id DESC LIMIT :k"
        ), {"r": routine_id, "k": RUNS_KEPT})).all()
    out = []
    for r in rows:
        steps = r[8]
        if isinstance(steps, str):
            try:
                steps = json.loads(steps)
            except ValueError:
                steps = []
        out.append({
            "id": int(r[0]), "trigger": r[1], "room_id": r[2], "scheduled_for": _iso(r[3]),
            "started_at": _iso(r[4]), "finished_at": _iso(r[5]), "result": r[6], "detail": r[7],
            "steps": steps if isinstance(steps, list) else [],
        })
    return out


async def triggers() -> list[tuple[int, str, list[str]]]:
    """``(id, name, phrases)`` of every enabled routine, for the voice
    trigger table (domovoi/routines/triggers.py)."""
    async with session_scope() as s:
        rows = (await s.execute(text(
            "SELECT id, name, definition FROM routines WHERE enabled ORDER BY id"
        ))).all()
    return [(int(r[0]), r[1], list(_definition(r[2]).get("phrases") or [])) for r in rows]
