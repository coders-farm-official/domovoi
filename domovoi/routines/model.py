"""What a routine is, and the checks every saved routine has passed.

A routine (stored as ``routines.definition``, V101, beside its name)::

    {
      "phrases":    ["bedtime"],              # more ways to say it (0-3)
      "room":       "bedroom" | null,         # its room: "the room I'm in"
                                              # when nobody said it in a room
      "schedules":  [{"time": "22:30", "repeat": "weekly", "days": [0, 1, 2, 3, 4]}],
      "conditions": [{"kind": "time_between", "start": "20:00", "end": "02:00"}],
      "actions":    [{"type": "stop_music", "room": "all"},
                     {"type": "set_volume", "room": "here", "args": {"percent": 20},
                      "when": [{"kind": "music_playing", "room": "here"}],
                      "stop_on_fail": false}]
    }

``conditions`` hold for the whole routine (all must be true, or the run is
skipped and noted); an action's ``when`` holds for that step alone ("if
music is playing in the kitchen, then …"). Conditions are a fixed, small
set of facts the house knows (:data:`CONDITION_KINDS`): no expressions, no
code. A step's ``room`` is a room id, ``"here"`` (the room the routine was
started in, else the routine's own room) or ``"all"`` (every room, for the
steps that allow it).

Everything a person can type is bounded here, and every message is a plain
sentence the page shows as it is (:class:`RoutineError`).
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Mapping

from domovoi.room_ids import is_room_id
from domovoi.routines import schedule as schedule_mod

NAME_MAX = 40
PHRASE_MAX = 60
MAX_PHRASES = 3
MAX_SCHEDULES = 6
MAX_CONDITIONS = 4
MAX_STEP_CONDITIONS = 2
MAX_ACTIONS = 20
TEXT_MAX = 300

HERE = "here"
ALL = "all"

#: The facts a condition may ask about.
CONDITION_KINDS = (
    "time_between",       # start, end ("HH:MM"; an end before the start runs past midnight)
    "days",               # days: weekdays 0-6
    "music_playing",      # room
    "music_not_playing",  # room
    "talked_recently",    # hours: someone talked to Domovoi within the last N hours
    "quiet_recently",     # hours: nobody has
)


class RoutineError(ValueError):
    """A routine that can't be saved, in words the page shows as they are."""


def _clean_text(value: Any, *, field: str, max_len: int, required: bool = True) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise RoutineError(f"{field} must be words.")
    text = unicodedata.normalize("NFC", " ".join(value.split()))
    if any(unicodedata.category(c).startswith("C") for c in text):
        raise RoutineError(f"{field} can't hold control characters.")
    if required and not text:
        raise RoutineError(f"{field} can't be empty.")
    if len(text) > max_len:
        raise RoutineError(f"{field} is too long (at most {max_len} characters).")
    return text


_KEY_DROP_RE = re.compile(r"[^\w' ]+")


def phrase_key(text: str) -> str:
    """How a name or phrase is compared and matched: what the router
    hands the fast paths (lower case, no trailing punctuation), with inner
    punctuation read as a space and spaces squeezed ("Good-night!" ->
    "good night")."""
    low = unicodedata.normalize("NFC", str(text or "")).lower().replace("’", "'")
    low = _KEY_DROP_RE.sub(" ", low)
    return " ".join(low.split())


def _room(value: Any, *, field: str, allow_all: bool) -> str:
    if value in (None, ""):
        return HERE
    if value == HERE:
        return HERE
    if value == ALL:
        if not allow_all:
            raise RoutineError(f"{field} can be one room, not every room.")
        return ALL
    if not isinstance(value, str) or not is_room_id(value):
        raise RoutineError(f"{field} names no room.")
    return value


def _hhmm(value: Any, *, field: str) -> str:
    try:
        t = schedule_mod.parse_hhmm(value)
    except ValueError:
        raise RoutineError(f"{field} must be a time like 07:30.") from None
    return f"{t.hour:02d}:{t.minute:02d}"


def _int_list(value: Any, *, field: str, lo: int, hi: int, extra: tuple[int, ...] = ()) -> list[int]:
    if not isinstance(value, list) or not value:
        raise RoutineError(f"{field}: pick at least one day.")
    out: set[int] = set()
    for v in value:
        if isinstance(v, bool) or not isinstance(v, int) or not (lo <= v <= hi or v in extra):
            raise RoutineError(f"{field}: {v!r} is not a day.")
        out.add(v)
    return sorted(out)


def check_schedule(raw: Any, n: int) -> dict[str, Any]:
    field = f"Schedule {n}"
    if not isinstance(raw, Mapping):
        raise RoutineError(f"{field} is not a schedule.")
    repeat = raw.get("repeat")
    if repeat not in schedule_mod.REPEATS:
        raise RoutineError(f"{field} must repeat daily, weekly or monthly.")
    out: dict[str, Any] = {"time": _hhmm(raw.get("time"), field=field), "repeat": repeat}
    if repeat == "weekly":
        out["days"] = _int_list(raw.get("days"), field=field, lo=0, hi=6)
    elif repeat == "monthly":
        out["days"] = _int_list(raw.get("days"), field=field, lo=1, hi=31,
                                extra=(schedule_mod.LAST_DAY,))
    else:
        out["days"] = []
    return out


def check_condition(raw: Any, field: str) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise RoutineError(f"{field} is not a condition.")
    kind = raw.get("kind")
    if kind not in CONDITION_KINDS:
        raise RoutineError(f"{field}: the house can't check that.")
    if kind == "time_between":
        start = _hhmm(raw.get("start"), field=field)
        end = _hhmm(raw.get("end"), field=field)
        if start == end:
            raise RoutineError(f"{field}: the start and end times are the same.")
        return {"kind": kind, "start": start, "end": end}
    if kind == "days":
        return {"kind": kind, "days": _int_list(raw.get("days"), field=field, lo=0, hi=6)}
    if kind in ("music_playing", "music_not_playing"):
        return {"kind": kind, "room": _room(raw.get("room"), field=field, allow_all=False)}
    hours = raw.get("hours")
    if isinstance(hours, bool) or not isinstance(hours, int) or not 1 <= hours <= 48:
        raise RoutineError(f"{field}: pick between 1 and 48 hours.")
    return {"kind": kind, "hours": hours}


def check_definition(
    raw: Mapping[str, Any], *, action_specs: Mapping[str, Any],
) -> dict[str, Any]:
    """The cleaned definition, or :class:`RoutineError`. ``action_specs``
    is the live action table (domovoi/routines/actions.py): a step must be
    one of those."""
    if not isinstance(raw, Mapping):
        raise RoutineError("That isn't a routine.")
    phrases_raw = raw.get("phrases") or []
    if not isinstance(phrases_raw, list) or len(phrases_raw) > MAX_PHRASES:
        raise RoutineError(f"A routine has at most {MAX_PHRASES} extra phrases.")
    phrases: list[str] = []
    for i, p in enumerate(phrases_raw, 1):
        text = _clean_text(p, field=f"Phrase {i}", max_len=PHRASE_MAX)
        if not phrase_key(text):
            raise RoutineError(f"Phrase {i} needs some words.")
        if phrase_key(text) not in {phrase_key(x) for x in phrases}:
            phrases.append(text)

    room = raw.get("room")
    if room in (None, ""):
        room = None
    elif not isinstance(room, str) or not is_room_id(room):
        raise RoutineError("The routine's room names no room.")

    sch_raw = raw.get("schedules") or []
    if not isinstance(sch_raw, list) or len(sch_raw) > MAX_SCHEDULES:
        raise RoutineError(f"A routine has at most {MAX_SCHEDULES} schedules.")
    schedules = [check_schedule(s, i) for i, s in enumerate(sch_raw, 1)]

    cond_raw = raw.get("conditions") or []
    if not isinstance(cond_raw, list) or len(cond_raw) > MAX_CONDITIONS:
        raise RoutineError(f"A routine has at most {MAX_CONDITIONS} conditions.")
    conditions = [check_condition(c, f"Condition {i}") for i, c in enumerate(cond_raw, 1)]

    act_raw = raw.get("actions") or []
    if not isinstance(act_raw, list) or not act_raw:
        raise RoutineError("Add at least one step.")
    if len(act_raw) > MAX_ACTIONS:
        raise RoutineError(f"A routine has at most {MAX_ACTIONS} steps.")
    actions = [check_action(a, i, action_specs) for i, a in enumerate(act_raw, 1)]
    return {
        "phrases": phrases,
        "room": room,
        "schedules": schedules,
        "conditions": conditions,
        "actions": actions,
    }


def check_action(raw: Any, n: int, action_specs: Mapping[str, Any]) -> dict[str, Any]:
    field = f"Step {n}"
    if not isinstance(raw, Mapping):
        raise RoutineError(f"{field} is not a step.")
    kind = raw.get("type")
    spec = action_specs.get(kind) if isinstance(kind, str) else None
    if spec is None:
        if isinstance(kind, str) and _PLUGIN_STEP_RE.match(kind):
            # A plugin's step while the plugin is off: kept as it was saved,
            # so editing the routine doesn't lose it (it fails plainly when
            # run until the plugin is back).
            return _kept_plugin_step(raw, kind, field)
        raise RoutineError(f"{field}: the house doesn't know how to do that.")
    out: dict[str, Any] = {"type": kind}
    if spec.uses_room:
        out["room"] = _room(raw.get("room"), field=field, allow_all=spec.allows_all)
    args_raw = raw.get("args") or {}
    if not isinstance(args_raw, Mapping):
        raise RoutineError(f"{field}: its settings aren't readable.")
    out["args"] = check_args(spec, args_raw, field)
    when_raw = raw.get("when") or []
    if not isinstance(when_raw, list) or len(when_raw) > MAX_STEP_CONDITIONS:
        raise RoutineError(f"{field} has at most {MAX_STEP_CONDITIONS} conditions.")
    out["when"] = [check_condition(c, f"{field}'s condition") for c in when_raw]
    out["stop_on_fail"] = bool(raw.get("stop_on_fail", False))
    return out


_PLUGIN_STEP_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}\.[a-z][a-z0-9_]{0,39}\Z")
_ARG_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}\Z")


def _kept_plugin_step(raw: Mapping[str, Any], kind: str, field: str) -> dict[str, Any]:
    room = raw.get("room")
    out: dict[str, Any] = {"type": kind}
    if room is not None:
        out["room"] = _room(room, field=field, allow_all=False)
    args: dict[str, Any] = {}
    args_raw = raw.get("args") or {}
    if not isinstance(args_raw, Mapping) or len(args_raw) > 10:
        raise RoutineError(f"{field}: its settings aren't readable.")
    for k, v in args_raw.items():
        if not (isinstance(k, str) and _ARG_NAME_RE.match(k)):
            raise RoutineError(f"{field}: its settings aren't readable.")
        if isinstance(v, bool) or (isinstance(v, int) and abs(v) < 10**9):
            args[k] = v
        else:
            args[k] = _clean_text(v, field=field, max_len=TEXT_MAX, required=False)
    out["args"] = args
    when_raw = raw.get("when") or []
    if not isinstance(when_raw, list) or len(when_raw) > MAX_STEP_CONDITIONS:
        raise RoutineError(f"{field} has at most {MAX_STEP_CONDITIONS} conditions.")
    out["when"] = [check_condition(c, f"{field}'s condition") for c in when_raw]
    out["stop_on_fail"] = bool(raw.get("stop_on_fail", False))
    return out


def check_args(spec: Any, raw: Mapping[str, Any], field: str) -> dict[str, Any]:
    """A step's settings against its spec's fields (kinds: ``text``,
    ``number``, ``bool``)."""
    out: dict[str, Any] = {}
    for f in spec.fields:
        value = raw.get(f.name)
        if f.kind == "bool":
            out[f.name] = bool(value) if value is not None else bool(f.default)
            continue
        if f.kind == "number":
            if value in (None, "") and f.default is not None and not f.required:
                out[f.name] = f.default
                continue
            if isinstance(value, str) and value.strip().lstrip("-").isdigit():
                value = int(value.strip())
            if isinstance(value, bool) or not isinstance(value, int):
                raise RoutineError(f"{field}: {f.label.lower()} must be a number.")
            if not (f.min <= value <= f.max):
                raise RoutineError(f"{field}: {f.label.lower()} must be between {f.min} and {f.max}.")
            out[f.name] = value
            continue
        text = _clean_text(value, field=f"{field}: {f.label}", max_len=f.max or TEXT_MAX,
                           required=f.required)
        if text or f.required:
            out[f.name] = text
    return out
