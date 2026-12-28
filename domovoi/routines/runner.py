"""Running a routine: its conditions, then its steps in order, then one
line in the run log.

Rules (said plainly on the page and in the user docs):

* **A failing step doesn't stop the ones after it**, unless that step is
  marked "If this fails, stop the routine" (``stop_on_fail``). Then the
  rest are listed as not run.
* **The routine's conditions** must all hold, or nothing runs and the log
  says which one wasn't met. A step's own conditions skip just that step.
* **"The room I'm in"** (``here``) is the room the routine was started in
  by voice; started by a schedule, a button, a phone or typed chat, it's
  the routine's own room. With neither, a step for "here" is skipped and
  the log says why — except something to SAY, which a person who started
  it from a phone or typed chat sees (and hears) in the reply instead.
* **"Every room"** (``all``) is every room the house has.
* Words for the room the person is in become the reply; words for any
  other room are announced there (a room busy answering someone is tried a
  few times, then the step is marked as not heard).
* **One run at a time per routine.** A second start while it runs (a
  schedule while someone says it) is turned away and logged as skipped.

Results: ``ok`` (every step that ran worked), ``partial`` (some didn't),
``failed`` (none worked, or a stop-on-fail step failed), ``skipped`` (its
conditions weren't met, or it was already running), ``missed`` (a schedule
time passed while the house was off: see domovoi/routines/scheduler.py).
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from domovoi import held_announcements, household_time
from domovoi.routines import actions as actions_mod
from domovoi.routines import conditions as cond_mod
from domovoi.routines import store

log = logging.getLogger(__name__)

TRIGGERS = ("voice", "typed", "button", "schedule")

#: An announcement to a room that is busy answering someone is tried this
#: many times, this far apart.
_ANNOUNCE_TRIES = 4
_ANNOUNCE_GAP_SEC = 2.0

_running: set[int] = set()


@dataclass
class RunOutcome:
    result: str
    detail: str
    steps: list[dict[str, Any]] = field(default_factory=list)
    #: Words for the person who started it (voice in a room, typed chat,
    #: the phone): the "here" announcements, in order.
    reply: list[str] = field(default_factory=list)
    #: ``(step number, record)`` for each line held for a call.
    held: list[tuple[int, Any]] = field(default_factory=list)


def _house_rooms(app: Any) -> list[str]:
    """Every room the house knows right now, for "every room"."""
    from domovoi.clients import mpd as mpd_module

    sessions = getattr(getattr(app, "state", None), "active_sessions", None) or {}
    rooms = set(sessions) | set(getattr(mpd_module, "_room_ports", {}) or {})
    from domovoi.handlers.shared.rooms import is_phone_room

    return sorted(r for r in rooms if r and not is_phone_room(r))


async def _deliver(app: Any, room_id: str, text: str, origin: Any = None) -> str | None:
    """Say ``text`` in ``room_id``; None when it was said, else why not.
    ``origin`` gets the record of a line held for a call."""
    from domovoi.handlers.shared.rooms import spoken_room

    sessions = getattr(getattr(app, "state", None), "active_sessions", None) or {}
    sess = sessions.get(room_id)
    if sess is None:
        return f"{spoken_room(room_id).capitalize()} isn't connected, so it didn't hear it."
    from domovoi.friend_houses.messages import say_saved

    text = await say_saved(text) or "."     # no wake word one listens for
    for attempt in range(_ANNOUNCE_TRIES):
        try:
            if await sess.announce(text, kind="user", origin=origin) is True:
                # Held for the call's end, so not a success: it can still
                # go unsaid (``StreamSession._hold_announcement``).
                return (f"{spoken_room(room_id).capitalize()} is on a call. It will be said there "
                        "when the call ends, if that is within 30 minutes.")
            return None
        except Exception as e:  # noqa: BLE001 — AnnounceNotStarted and friends
            reason = getattr(e, "reason", None)
            if reason in ("responding", "capturing") and attempt + 1 < _ANNOUNCE_TRIES:
                await asyncio.sleep(_ANNOUNCE_GAP_SEC)
                continue
            if type(e).__name__ == "AnnounceInterrupted":
                return None  # it had started playing: heard
            log.warning("routine announce in %s failed: %s", room_id, type(e).__name__)
            return f"{spoken_room(room_id).capitalize()} was busy, so it didn't hear it."
    return f"{spoken_room(room_id).capitalize()} was busy, so it didn't hear it."


async def run(
    routine: dict[str, Any],
    *,
    app: Any,
    trigger: str,
    origin_room: str | None = None,
    scheduled_for: datetime | None = None,
    online: bool | None = None,
    now: datetime | None = None,
    log_run: bool = True,
) -> RunOutcome:
    """Run ``routine`` (a :func:`store.get` row). ``origin_room``: the room
    whose satellite heard it (None from a phone, typed chat, a button or a
    schedule). Logs the run unless ``log_run`` is False."""
    rid = int(routine["id"])
    started = now or household_time.utc_now()
    definition = routine.get("definition") or {}
    here = origin_room or definition.get("room")
    if online is None:
        probe = getattr(getattr(app, "state", None), "probe", None)
        online = bool(getattr(probe, "online", True))
    if rid in _running:
        outcome = RunOutcome("skipped", f"{routine['name']} was already running.")
    else:
        _running.add(rid)
        try:
            outcome = await _run_steps(routine, definition, app=app, here=here,
                                       origin_room=origin_room, online=online, now=now)
        finally:
            _running.discard(rid)
    if log_run:
        try:
            run_id = await store.record_run(
                rid, trigger=trigger, room_id=origin_room, scheduled_for=scheduled_for,
                started_at=started, result=outcome.result, detail=outcome.detail, steps=outcome.steps,
            )
            # A line held for a call changes this record once it is said,
            # or isn't.
            for n, record in outcome.held:
                await held_announcements.link_routine(app, record, run_id, n)
        except Exception as e:  # noqa: BLE001 — the run happened; the log is best effort
            log.warning("routine %s: run not logged: %s", rid, type(e).__name__)
    return outcome


async def _run_steps(
    routine: dict[str, Any], definition: dict[str, Any], *, app: Any, here: str | None,
    origin_room: str | None, online: bool, now: datetime | None,
) -> RunOutcome:
    ok, why = await cond_mod.all_hold(definition.get("conditions") or [], here_room=here, now=now)
    if not ok:
        return RunOutcome("skipped", why)
    specs = actions_mod.action_specs()
    steps: list[dict[str, Any]] = []
    reply: list[str] = []
    held: list[tuple[int, Any]] = []
    stopped = False
    for i, step in enumerate(definition.get("actions") or [], 1):
        spec = specs.get(step.get("type"))
        label = spec.label if spec is not None else str(step.get("type"))
        entry: dict[str, Any] = {"n": i, "type": step.get("type"), "label": label}
        if stopped:
            entry.update(status="not_run", detail="Not run: an earlier step failed and stops the routine.")
            steps.append(entry)
            continue
        if spec is None:
            entry.update(status="failed", detail=actions_mod.missing_step_text(str(step.get("type"))))
            stopped = bool(step.get("stop_on_fail"))
            steps.append(entry)
            continue
        when_ok, when_why = await cond_mod.all_hold(step.get("when") or [], here_room=here, now=now)
        if not when_ok:
            entry.update(status="skipped", detail=when_why)
            steps.append(entry)
            continue
        target = step.get("room") if spec.uses_room else None
        rooms: list[str | None]
        if not spec.uses_room:
            rooms = [None]
        elif target == "all":
            rooms = list(_house_rooms(app))
            if not rooms:
                # Nothing to stop or set anywhere is no failure; words
                # nobody could hear are.
                heard = spec.type != "announce"
                entry.update(status="ok" if heard else "failed", room=target,
                             detail="There were no rooms to do it in.")
                stopped = stopped or (not heard and bool(step.get("stop_on_fail")))
                steps.append(entry)
                continue
        elif target in (None, "here"):
            rooms = [here]
        else:
            rooms = [target]
        entry["room"] = target
        details: list[str] = []
        step_ok = True
        waiting: dict[str, Any] = {}      # ref -> the sentence about it
        other_failed = False
        for room in rooms:
            if spec.uses_room and room is None:
                # Nowhere to do it — except words, which go to the reply.
                if spec.type == "announce":
                    reply.append(step["args"]["text"])
                    details.append("Shown in the reply (there was no room).")
                    continue
                step_ok = False
                other_failed = True
                details.append("Skipped: there's no room for “the room I'm in”. "
                               "Pick the routine's room, or start it in a room.")
                continue
            try:
                outcome = await spec.run(actions_mod.StepCall(
                    app=app, room_id=room, args=dict(step.get("args") or {}), online=online))
            except actions_mod.StepFailed as e:
                step_ok = False
                other_failed = True
                details.append(str(e))
                continue
            except Exception as e:  # noqa: BLE001 — one step's crash is that step's failure
                log.exception("routine %s step %s crashed", routine.get("id"), i)
                step_ok = False
                other_failed = True
                details.append(f"Something went wrong ({type(e).__name__}).")
                continue
            if outcome.say:
                if room is not None and room == origin_room:
                    reply.append(outcome.say)
                elif room is None:
                    reply.append(outcome.say)
                else:
                    origin = held_announcements.Origin("routine")
                    missed = await _deliver(app, room, outcome.say, origin)
                    if missed:
                        step_ok = False
                        details.append(missed)
                        if origin.records:
                            for record in origin.records:
                                held.append((i, record))
                                waiting[record.ref] = missed
                        else:
                            other_failed = True
                        continue
            if not outcome.ok:
                step_ok = False
                other_failed = True
            details.append(outcome.detail)
        entry.update(status="ok" if step_ok else "failed", detail=" ".join(d for d in details if d))
        if waiting:
            entry.update(held=waiting, other_failed=other_failed)
        steps.append(entry)
        if not step_ok and step.get("stop_on_fail"):
            stopped = True
    result, detail = summarise(steps, stopped)
    return RunOutcome(result, detail, steps, reply, held)


def summarise(steps: list[dict[str, Any]], stopped: bool | None = None) -> tuple[str, str]:
    """A run's ``result`` and ``detail``, from its steps' outcomes."""
    worked = sum(1 for s in steps if s.get("status") == "ok")
    failed = sum(1 for s in steps if s.get("status") == "failed")
    not_run = any(s.get("status") == "not_run" for s in steps)
    if stopped is None:
        stopped = not_run
    ran = worked + failed
    if failed == 0 and not_run:
        # Its held line was said after all, but the routine had stopped.
        result = "partial"
        detail = "The routine stopped before its last steps ran."
    elif failed == 0:
        result = "ok"
        detail = "" if ran else "Every step's condition said to skip it."
    elif worked == 0 or stopped:
        result = "failed"
        detail = _first_failure(steps)
    else:
        result = "partial"
        detail = f"{failed} of {ran} steps didn't work. " + _first_failure(steps)
    return result, detail.strip()


def _first_failure(steps: list[dict[str, Any]]) -> str:
    for s in steps:
        if s.get("status") == "failed":
            return f"Step {s['n']} ({s['label']}): {s.get('detail') or 'it did not work.'}"
    return ""


def spoken_summary(name: str, outcome: RunOutcome) -> str:
    """What the person who started it hears: the words meant for their
    room, then a short line on how it went."""
    lead = " ".join(r.strip() for r in outcome.reply if r and r.strip())
    if outcome.result == "ok":
        tail = "" if lead else f"Done: {name}."
    elif outcome.result == "partial":
        tail = f"{name} ran, but not every step worked. The Routines page has the details."
    elif outcome.result == "skipped":
        tail = f"I didn't run {name}. {outcome.detail}"
    else:
        tail = f"{name} didn't work. {outcome.detail}"
    return " ".join(p for p in (lead, tail) if p).strip()
