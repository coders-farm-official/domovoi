"""Core routes for routines (1.6.0). The dashboard reaches them through the
web process's ``/api/routines`` proxy; the phone apps do too.

Tiers (following the household's other shared things: Calendar's feeds
and the house's settings are an admin's to change, the house's lists
and buttons are everyone's to use):

* reading the routines, the steps the house can take and a routine's run
  log: a household read (``require_device_read``);
* making, changing and deleting a routine: an admin (``require_admin_mutation``,
  Bearer; the pre-setup grace like the other daily-surface admin writes).
  A routine acts on every room on a schedule, so it is the house's
  setting, not one person's;
* "Run now": a household action (``require_device``), like saying its name
  in a room. A guest (no household credential) never gets this far.

Routes:

* ``GET    /v1/admin/routines``            ``{routines, actions, conditions, example}``
* ``POST   /v1/admin/routines``            make one -> the routine (201)
* ``GET    /v1/admin/routines/{id}``       one, with ``runs`` (newest first)
* ``PUT    /v1/admin/routines/{id}``       change one -> the routine
* ``DELETE /v1/admin/routines/{id}``       delete one (and its log)
* ``POST   /v1/admin/routines/{id}/run``   run it now -> ``{result, detail, steps, said}``

A save answers 400 with ``detail`` as one plain sentence the page shows.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from domovoi import household_time
from domovoi.admin_auth import require_admin_mutation, require_device, require_device_read
from domovoi.room_ids import is_room_id
from domovoi.routines import actions as actions_mod
from domovoi.routines import conditions as cond_mod
from domovoi.routines import model, runner, store, triggers
from domovoi.routines import schedule as schedule_mod

log = logging.getLogger(__name__)

router = APIRouter()

READ = [Depends(require_device_read)]
ADMIN = [Depends(require_admin_mutation)]
DEVICE = [Depends(require_device)]

#: The empty page's starting point (owner, 2026-12-02: no routine ships;
#: this is only what the "Start from an example" button fills in).
EXAMPLE: dict[str, Any] = {
    "name": "Goodnight",
    "enabled": True,
    "definition": {
        "phrases": ["bedtime"],
        "room": None,
        "schedules": [],
        "conditions": [],
        "actions": [
            {"type": "stop_music", "room": "all", "args": {}, "when": [], "stop_on_fail": False},
            {"type": "stop_listen_along", "room": "all", "args": {}, "when": [], "stop_on_fail": False},
            {"type": "announce", "room": "here", "args": {"text": "Goodnight. Sleep well."},
             "when": [], "stop_on_fail": False},
        ],
    },
}

CONDITIONS = [
    {"kind": "time_between", "label": "Between two times"},
    {"kind": "days", "label": "On certain days"},
    {"kind": "music_playing", "label": "Music is playing in a room"},
    {"kind": "music_not_playing", "label": "No music is playing in a room"},
    {"kind": "talked_recently", "label": "Someone has talked to Domovoi lately"},
    {"kind": "quiet_recently", "label": "Nobody has talked to Domovoi lately"},
]


class _RoutineBody(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    enabled: bool = True
    definition: dict[str, Any] = Field(default_factory=dict)


class _RunBody(BaseModel):
    #: The room a "Run now" acts as "the room I'm in" for (the routine's
    #: own room when none is given).
    room_id: str | None = Field(default=None, max_length=64)


def _clean(body: _RoutineBody) -> tuple[str, dict[str, Any]]:
    try:
        name = model._clean_text(body.name, field="The name", max_len=model.NAME_MAX)
        if not model.phrase_key(name):
            raise model.RoutineError("The name needs some words.")
        definition = model.check_definition(body.definition, action_specs=actions_mod.action_specs())
    except model.RoutineError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    for phrase in definition["phrases"]:
        taken = triggers.taken_by(phrase)
        if taken:
            raise HTTPException(
                status_code=400,
                detail=f"“{phrase}” already does something else ({taken}). Pick another phrase.",
            )
    return name, definition


def _view(row: dict[str, Any]) -> dict[str, Any]:
    """A routine as the page shows it: the row plus words for its
    schedules and conditions, and how it can be said."""
    definition = row.get("definition") or {}
    name = row["name"]
    bare_taken = triggers.taken_by(name)
    say = [] if bare_taken else [name]
    say += list(definition.get("phrases") or [])
    say.append(f"run {name}")
    return {
        **row,
        "schedule_text": [schedule_mod.describe(s) for s in definition.get("schedules") or []],
        "condition_text": [cond_mod.describe(c) for c in definition.get("conditions") or []],
        "say": say,
        "name_note": (
            f"Saying “{name}” alone already does something else ({bare_taken}), "
            f"so say “run {name}”." if bare_taken else None
        ),
    }


@router.get("/v1/admin/routines", dependencies=READ)
async def list_routines() -> dict[str, Any]:
    rows = await store.list_all()
    return {
        "routines": [_view(r) for r in rows],
        "actions": [spec.to_dict() for spec in actions_mod.action_specs().values()],
        "conditions": CONDITIONS,
        "example": EXAMPLE,
        "timezone_note": "Times are the Domovoi server's clock.",
    }


@router.post("/v1/admin/routines", dependencies=ADMIN, status_code=201)
async def create_routine(body: _RoutineBody) -> dict[str, Any]:
    name, definition = _clean(body)
    try:
        row = await store.create(name, body.enabled, definition, now=household_time.utc_now())
    except model.RoutineError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    await triggers.refresh()
    return _view(row)


@router.get("/v1/admin/routines/{routine_id}", dependencies=READ)
async def get_routine(routine_id: int) -> dict[str, Any]:
    row = await store.get(routine_id)
    if row is None:
        raise HTTPException(status_code=404, detail="That routine is gone.")
    return {**_view(row), "runs": await store.runs(routine_id)}


@router.put("/v1/admin/routines/{routine_id}", dependencies=ADMIN)
async def update_routine(routine_id: int, body: _RoutineBody) -> dict[str, Any]:
    name, definition = _clean(body)
    try:
        row = await store.update(routine_id, name, body.enabled, definition, now=household_time.utc_now())
    except model.RoutineError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    if row is None:
        raise HTTPException(status_code=404, detail="That routine is gone.")
    await triggers.refresh()
    return _view(row)


@router.delete("/v1/admin/routines/{routine_id}", dependencies=ADMIN)
async def delete_routine(routine_id: int) -> dict[str, Any]:
    if not await store.delete(routine_id):
        raise HTTPException(status_code=404, detail="That routine is gone.")
    await triggers.refresh()
    return {"deleted": routine_id}


@router.post("/v1/admin/routines/{routine_id}/run", dependencies=DEVICE)
async def run_routine(routine_id: int, request: Request, body: _RunBody | None = None) -> dict[str, Any]:
    """Run it now ("Run now" on the page, a Home button). Runs even when
    it's turned off (a person asked for it), but its conditions still
    hold. ``said``: what it had to say with no room to say it in."""
    row = await store.get(routine_id)
    if row is None:
        raise HTTPException(status_code=404, detail="That routine is gone.")
    room = body.room_id if body is not None else None
    if room is not None and not is_room_id(room):
        raise HTTPException(status_code=400, detail="That names no room.")
    if room is not None:
        row = {**row, "definition": {**(row.get("definition") or {}), "room": room}}
    outcome = await runner.run(row, app=request.app, trigger="button")
    return {
        "result": outcome.result,
        "detail": outcome.detail,
        "steps": outcome.steps,
        "said": " ".join(outcome.reply).strip() or None,
    }
