"""The steps a routine can take: things the house already knows how to do.

Each core step is the house's own command, run the way the dashboard's
room buttons run theirs (``main._admin_route_intent``): its spoken
equivalent ("stop the music", "set a timer for 10 minutes") goes through
the router's fast path in the step's room, so a routine's step behaves
exactly as saying it in that room would, and lands in the same logs. The
words are fixed here, never typed by a person, and the router's plan is
checked first: a step runs only when the handler it expects takes those
words (a plugin can never pick up a routine's "stop the music"), and never
asks a model.

Plugins add steps of their own (Home Assistant's "turn off the lights",
say) through the ``routine-actions`` capability: ``ctx.add_capability(
"routine-actions", provider)`` with a provider that has

* ``routine_actions() -> list[dict]``: ``{"id", "label", "room": bool,
  "fields": [{"name", "label", "kind": "text"|"number"|"bool", "max",
  "min", "required", "default"}]}``; and
* ``async run_routine_action(action_id, *, room_id, args) -> dict``:
  ``{"ok": bool, "say": str | None, "detail": str}``.

Their steps are ``<plugin slug>.<id>`` and show on the Routines page only
while the plugin is enabled; a routine holding one whose plugin is gone
keeps it, and that step fails with a plain sentence.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from domovoi.capabilities import CAPABILITIES
from domovoi.log_privacy import said

log = logging.getLogger(__name__)

#: The capability plugins register their steps under.
ROUTINE_ACTIONS = "routine-actions"

#: Handlers a "play …" step may land on (music, playlists, podcasts and
#: audiobooks, the "when I say X" names) besides an anchored-media plugin
#: (bands 270-349: the radio plugin's stations).
_PLAY_HANDLERS = frozenset({"music", "playlist", "spoken_audio", "music_alias"})


class StepFailed(Exception):
    """A step that didn't happen, with the plain sentence the log shows."""


@dataclass(frozen=True)
class FieldSpec:
    name: str
    label: str
    kind: str = "text"          # text | number | bool
    required: bool = True
    min: int = 0
    max: int = 0                # text: characters (0 = the default cap)
    default: Any = None
    placeholder: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name, "label": self.label, "kind": self.kind,
            "required": self.required, "min": self.min, "max": self.max,
            "default": self.default, "placeholder": self.placeholder,
        }


@dataclass
class StepCall:
    """What a step runs with: the app, its room (resolved: a room id, or
    None for a step with no room), and its checked settings."""

    app: Any
    room_id: str | None
    args: dict[str, Any]
    online: bool = True


@dataclass
class StepOutcome:
    ok: bool
    detail: str = ""
    #: Words to say in the step's room (the runner delivers them).
    say: str | None = None


@dataclass(frozen=True)
class ActionSpec:
    type: str
    label: str
    run: Callable[[StepCall], Awaitable[StepOutcome]]
    uses_room: bool = True
    allows_all: bool = False
    fields: tuple[FieldSpec, ...] = ()
    #: A short plain description for the page.
    hint: str = ""
    plugin_slug: str | None = None
    example: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.type, "label": self.label, "hint": self.hint,
            "uses_room": self.uses_room, "allows_all": self.allows_all,
            "fields": [f.to_dict() for f in self.fields],
            "plugin": self.plugin_slug,
        }


# ─── Running the house's own command in a room ─────────────────────────────


async def route_command(
    app: Any, room_id: str | None, transcript: str, expect: Callable[[Any], bool],
) -> Any:
    """Route ``transcript`` in ``room_id`` as the dashboard's room buttons
    do, after checking the router's fast path takes it with a handler
    ``expect`` accepts. Returns the :class:`~domovoi.models.Response`."""
    from domovoi import router as router_mod
    from domovoi.config import settings
    from domovoi.db.session import session_scope
    from domovoi.models import Context, Intent

    plan = router_mod.plan_route(transcript)
    if plan is None or plan.path != "fast" or not expect(plan.handler):
        log.warning("routine step %r: no matching fast path (%s)", said(transcript),
                    getattr(getattr(plan, "handler", None), "name", None))
        raise StepFailed("The house didn't recognise this step, so it was skipped.")
    probe = getattr(getattr(app, "state", None), "probe", None)
    ctx = Context(
        room_id=room_id,
        online=bool(getattr(probe, "online", True)),
        bot_name=settings.bot_name,
        app=app,
        answerable=False,
        trigger="routine",
        fast_paths_only=True,
    )
    async with session_scope() as s:
        return await router_mod.route(Intent(transcript=transcript, room_id=room_id), ctx, s)


def _named(*names: str) -> Callable[[Any], bool]:
    return lambda handler: getattr(handler, "name", None) in names


def _plays(handler: Any) -> bool:
    if getattr(handler, "name", None) in _PLAY_HANDLERS:
        return True
    return bool(getattr(handler, "plugin_slug", None)) and 270 <= int(
        getattr(handler, "priority_band", 0)) <= 349


def _spoken(room_id: str | None) -> str:
    from domovoi.handlers.shared.rooms import spoken_room

    return spoken_room(room_id) if room_id else "that room"


def _session(app: Any, room_id: str | None) -> Any:
    sessions = getattr(getattr(app, "state", None), "active_sessions", None) or {}
    return sessions.get(room_id) if room_id else None


# ─── The core steps ────────────────────────────────────────────────────────


async def _stop_music(call: StepCall) -> StepOutcome:
    from domovoi.room_music import dispatch_music

    response = await route_command(call.app, call.room_id, "stop the music", _named("music"))
    if response.failure == "not_playing" or response.failure == "no_speakers":
        return StepOutcome(True, f"Nothing was playing in {_spoken(call.room_id)}.")
    if response.failure is not None:
        raise StepFailed(f"The music player in {_spoken(call.room_id)} didn't answer.")
    if call.app is not None and getattr(call.app, "state", None) is not None:
        await dispatch_music(call.app, response, call.room_id)
    return StepOutcome(True, f"Stopped the music in {_spoken(call.room_id)}.")


async def _set_volume(call: StepCall) -> StepOutcome:
    from domovoi import room_sound

    percent = int(call.args["percent"])
    sess = _session(call.app, call.room_id)
    if sess is None:
        raise StepFailed(f"{_spoken(call.room_id).capitalize()} isn't connected, so its volume wasn't set.")
    await room_sound.set_room_volume(call.app, sess, max(0, min(100, percent)))
    return StepOutcome(True, f"Set {_spoken(call.room_id)} to {percent} percent.")


async def _announce(call: StepCall) -> StepOutcome:
    text = call.args["text"]
    return StepOutcome(True, f"Said it in {_spoken(call.room_id)}.", say=text)


async def _calendar_weather(call: StepCall) -> StepOutcome:
    from domovoi import egress, weather
    from domovoi.db.session import session_scope
    from domovoi.models import Context

    parts: list[str] = []
    notes: list[str] = []
    if call.args.get("calendar", True):
        try:
            response = await route_command(
                call.app, call.room_id, "what's on the calendar today", _named("calendar"))
            if (response.text or "").strip():
                parts.append(response.text.strip())
        except StepFailed:
            notes.append("the calendar couldn't be read")
    if call.args.get("weather", True):
        said = None
        if call.online and egress.internet_allowed():
            ctx = Context(room_id=call.room_id, online=call.online, app=call.app, trigger="routine")
            try:
                async with session_scope() as s:
                    said = await weather.answer_for("what's the weather today", ctx, s)
            except Exception as e:  # noqa: BLE001 — the step says so
                log.warning("routine weather failed: %s", type(e).__name__)
        if said:
            parts.append(said.strip())
        else:
            notes.append("the weather wasn't available")
    if not parts:
        raise StepFailed("Nothing to read: " + " and ".join(notes or ["nothing was picked"]) + ".")
    detail = f"Read it in {_spoken(call.room_id)}."
    if notes:
        detail += " Left out: " + " and ".join(notes) + "."
    return StepOutcome(True, detail, say=" ".join(parts))


async def _play(call: StepCall) -> StepOutcome:
    from domovoi.room_music import dispatch_music

    query = call.args["query"]
    response = await route_command(call.app, call.room_id, f"play {query}", _plays)
    if response.music_action != "start" or response.failure is not None:
        said = (response.text or "").strip() or "It couldn't be played."
        raise StepFailed(f"{_spoken(call.room_id).capitalize()}: {said}")
    if call.app is not None and getattr(call.app, "state", None) is not None:
        await dispatch_music(call.app, response, call.room_id)
    return StepOutcome(True, f"Started {query} in {_spoken(call.room_id)}.")


async def _stop_listen_along(call: StepCall) -> StepOutcome:
    from domovoi import music_groups, music_listeners

    host = music_groups.host_of(call.room_id) or call.room_id
    n = await music_listeners.host_stopped(host, music_listeners.REASON_STOPPED) if host else 0
    if not n:
        return StepOutcome(True, f"No phone was listening along to {_spoken(call.room_id)}.")
    return StepOutcome(True, f"Stopped {n} phone{'s' if n != 1 else ''} listening along.")


async def _timer(call: StepCall) -> StepOutcome:
    minutes = int(call.args["minutes"])
    unit = "minute" if minutes == 1 else "minutes"
    response = await route_command(
        call.app, call.room_id, f"set a timer for {minutes} {unit}", _named("timer"))
    return StepOutcome(True, (response.text or "Timer set.").strip())


_REMINDER_TEXT_RE = re.compile(r"[\r\n]+")


async def _reminder(call: StepCall) -> StepOutcome:
    minutes = int(call.args["minutes"])
    unit = "minute" if minutes == 1 else "minutes"
    message = _REMINDER_TEXT_RE.sub(" ", call.args["message"]).strip().rstrip(".!?")
    response = await route_command(
        call.app, call.room_id, f"remind me in {minutes} {unit} to {message}", _named("reminder"))
    return StepOutcome(True, (response.text or "Reminder set.").strip())


CORE_ACTIONS: tuple[ActionSpec, ...] = (
    ActionSpec("stop_music", "Stop the music", _stop_music, allows_all=True,
               hint="Stops what's playing (a whole group, when the room is in one)."),
    ActionSpec("set_volume", "Set the volume", _set_volume, allows_all=True,
               fields=(FieldSpec("percent", "Volume (percent)", "number", min=0, max=100, default=30),),
               hint="The room's speaker volume, for everything it plays and says."),
    ActionSpec("announce", "Say something", _announce, allows_all=True,
               fields=(FieldSpec("text", "What to say", max=300, placeholder="Sleep well, everyone."),),
               hint="Domovoi says these words in the room."),
    ActionSpec("calendar_weather", "Read today's calendar and weather", _calendar_weather,
               fields=(FieldSpec("calendar", "Today's calendar", "bool", required=False, default=True),
                       FieldSpec("weather", "Today's weather", "bool", required=False, default=True)),
               hint="The weather needs the internet and the Home location."),
    ActionSpec("play", "Play music, a playlist or a station", _play,
               fields=(FieldSpec("query", "What to play", max=120, placeholder="my morning playlist"),),
               hint="The same words you'd say after “play”."),
    ActionSpec("stop_listen_along", "Stop phones listening along", _stop_listen_along, allows_all=True,
               hint="Phones listening along to the room's music stop."),
    ActionSpec("timer", "Set a timer", _timer,
               fields=(FieldSpec("minutes", "Minutes", "number", min=1, max=720, default=10),),
               hint="Goes off in the room like any timer."),
    ActionSpec("reminder", "Set a reminder", _reminder,
               fields=(FieldSpec("minutes", "In how many minutes", "number", min=1, max=1440, default=30),
                       FieldSpec("message", "Remind about", max=120, placeholder="take the bins out")),
               hint="Goes off in the room like any reminder."),
)


# ─── Plugin steps ──────────────────────────────────────────────────────────

_PLUGIN_ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}\Z")


def _plugin_field(raw: Any) -> FieldSpec | None:
    if not isinstance(raw, dict):
        return None
    name, label, kind = raw.get("name"), raw.get("label"), raw.get("kind", "text")
    if not (isinstance(name, str) and _PLUGIN_ID_RE.match(name) and isinstance(label, str)):
        return None
    if kind not in ("text", "number", "bool"):
        return None
    try:
        return FieldSpec(
            name=name, label=" ".join(label.split())[:60] or name, kind=kind,
            required=bool(raw.get("required", kind != "bool")),
            min=int(raw.get("min", 0)), max=int(raw.get("max", 0)),
            default=raw.get("default"), placeholder=str(raw.get("placeholder", ""))[:80],
        )
    except (TypeError, ValueError):
        return None


def _plugin_specs(slug: str, provider: Any) -> list[ActionSpec]:
    try:
        listed = provider.routine_actions()
    except Exception as e:  # noqa: BLE001 — a broken plugin offers nothing
        log.warning("routine actions of plugin %s unreadable: %s", slug, type(e).__name__)
        return []
    out: list[ActionSpec] = []
    for raw in listed if isinstance(listed, list) else []:
        if not isinstance(raw, dict):
            continue
        aid, label = raw.get("id"), raw.get("label")
        if not (isinstance(aid, str) and _PLUGIN_ID_RE.match(aid) and isinstance(label, str) and label.strip()):
            continue
        fields = tuple(f for f in (_plugin_field(x) for x in raw.get("fields") or []) if f is not None)
        out.append(ActionSpec(
            type=f"{slug}.{aid}", label=" ".join(label.split())[:60],
            run=_plugin_runner(slug, provider, aid), uses_room=bool(raw.get("room", True)),
            allows_all=False, fields=fields, hint=str(raw.get("hint", ""))[:160], plugin_slug=slug,
        ))
    return out


def _plugin_runner(slug: str, provider: Any, aid: str) -> Callable[[StepCall], Awaitable[StepOutcome]]:
    async def run(call: StepCall) -> StepOutcome:
        try:
            result = await provider.run_routine_action(aid, room_id=call.room_id, args=dict(call.args))
        except Exception as e:  # noqa: BLE001 — a plugin's failure is the step's
            log.warning("routine step %s.%s raised: %s", slug, aid, type(e).__name__)
            raise StepFailed("The plugin couldn't do this step.") from None
        if not isinstance(result, dict):
            raise StepFailed("The plugin gave no answer for this step.")
        detail = str(result.get("detail") or "")[:300]
        say = result.get("say")
        say = str(say)[:600] if isinstance(say, str) and say.strip() else None
        if not result.get("ok"):
            raise StepFailed(detail or "The plugin couldn't do this step.")
        return StepOutcome(True, detail or "Done.", say=say)

    return run


def action_specs() -> dict[str, ActionSpec]:
    """Every step the house can take right now: the core's, then each
    enabled plugin's (by slug)."""
    out = {spec.type: spec for spec in CORE_ACTIONS}
    for slug, provider in sorted(CAPABILITIES.by_slug(ROUTINE_ACTIONS).items()):
        for spec in _plugin_specs(slug, provider):
            out.setdefault(spec.type, spec)
    return out


def missing_step_text(step_type: str) -> str:
    """Why a saved step whose plugin is gone didn't run."""
    if "." in step_type:
        return "This step needs a plugin that isn't installed or is turned off."
    return "The house doesn't know this step any more."
