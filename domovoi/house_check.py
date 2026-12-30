"""The house check, "Is my house OK?" (1.6.0): one answer gathered from what the house
already knows, for Home's card, Settings → System → Health and the voice.

Nothing new is collected or stored. Each check reads the state the feature
itself keeps:

* **server** — the database answers (``SELECT 1``) and the loop watchdog's
  last freeze (``core-watchdog-last.json``, :func:`loop_watchdog.last_stall`):
  a freeze in the last :data:`RECENT_FREEZE_SEC` needs attention, and so do
  :data:`REPEATED_FREEZES` in a week (:mod:`domovoi.freeze_report`). After
  that the line is fine again and says when the last one was; the details
  are on Health (an admin's).
* **speech** — speech recognition's state (``clients.whisper.stt_status``)
  and the turn watchdog (:func:`turn_watchdog.speech_health`).
* **disk** — the home disk's free space, with Health's thresholds: 90 %
  full is a warning, 95 % an error.
* **rooms** — the satellites the house knows (``satellites``) against the
  ones connected now (``app.state.active_satellites``).
* **containers** — the container guard's open incidents, the banner's own
  words (:mod:`domovoi.container_guard.views`).
* **update** — a signed release waiting (:func:`update_notice.notice`): a
  note, never a problem.
* **friend houses** — only when Friend Houses is on: whether its private
  connection runs, and how many friend houses were heard from lately
  (:mod:`domovoi.friend_houses.presence`).
* **backup** — a slot: "not set up" until a backup module registers its
  status with :func:`set_backup_source`.
* **memory** — only when there is something to say: Domovoi's AI or
  another part was stopped for want of memory in the last week, or its
  memory use can't be limited here (:mod:`domovoi.memory_limits`).
* **voice models** — only when there is something to do: the two voice
  models don't fit on the graphics card together, so they reload on every
  turn (:mod:`domovoi.model_fit`).
* **docker names** — only when there is something to say: what
  :func:`domovoi.docker_names.problems` holds (the house's Docker identity
  not known yet and why, a copy of this house found or unclear, Friend
  Houses' older container that can't be placed, the names file that can't
  be written, a moved data folder, a room's older player left alone, a room
  player that can't take its ports). The paths and container names are an
  admin's; everyone else hears that Domovoi's containers need attention.

**Who sees what.** The route is the device tier's read (a paired phone or
browser, or an admin); a guest gets nothing. Everyone with that read gets
every check's tone and plain words, as Health's household rows do; the
numbers and reasons Health keeps for an admin (how full the disk is, why
the server froze, why Friend Houses stopped) are only in an admin's
answer (``admin=True``). The voice is never an admin.

Every check is bounded (:data:`CHECK_TIMEOUT_SEC`) and never raises: a
check that can't be read says so in grey ("couldn't check"), and never
counts as fine or as a problem.
"""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

log = logging.getLogger(__name__)

OK = "ok"
WARN = "warn"
ERR = "err"
IDLE = "idle"      # not checked, not set up, nothing to say
INFO = "info"      # worth knowing, not a problem (an update waiting)
PROBLEM_TONES = (WARN, ERR)

#: Health's thresholds (web/static/health.jsx HEALTH_DISK_WARN / _ERR).
DISK_WARN_PCT = 90.0
DISK_ERR_PCT = 95.0
#: A loop-watchdog restart this recent still needs attention. Older than
#: that it clears by itself (the "last freeze" line stays).
RECENT_FREEZE_SEC = 24 * 3600
#: This many in a week need attention however long ago the last one was.
REPEATED_FREEZES = 3
FREEZES_FIX = "#settings/health/freezes"
#: One check never holds the answer longer than this.
CHECK_TIMEOUT_SEC = 5.0

#: Where each check is fixed (dashboard routes), for the page's links.
FIX = {
    "server": "#settings/about",
    "speech": "#settings/models",
    "disk": "#settings/models",
    "rooms": "#settings/rooms",
    "containers": "#settings/health/containers",
    "update": "#settings/about",
    "friend_houses": "#settings/friend-houses",
    "backup": "#settings/backup",
    "docker_names": "#settings/health/containers",
    "voice_models": "#settings/models",
    "ai_engine": "#settings/models",
}
FIX_LABEL = {
    "server": "about & updates",
    "speech": "models",
    "disk": "models",
    "rooms": "rooms",
    "containers": "containers",
    "update": "about & updates",
    "friend_houses": "Friend Houses",
    "backup": "backup & move",
    "docker_names": "containers",
    "voice_models": "models",
    "ai_engine": "models",
}


@dataclass
class Check:
    """One line of the answer. ``text``: the dashboard's words; ``say``:
    the spoken sentence for the details (None: not said); ``problem``: the
    short phrase the summary lists (only for warn / err)."""

    key: str
    label: str
    tone: str
    text: str
    say: str | None = None
    problem: str | None = None
    at: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)
    #: (route, label) in place of :data:`FIX` for this answer; ``("", "")``
    #: is no link at all.
    fix: tuple[str, str] | None = None

    def public(self) -> dict[str, Any]:
        out: dict[str, Any] = {"key": self.key, "label": self.label, "tone": self.tone,
                               "text": self.text}
        if self.at:
            out["at"] = self.at
        fix, fix_label = self.fix or (FIX.get(self.key), FIX_LABEL.get(self.key))
        if fix:
            out["fix"] = fix
            out["fix_label"] = fix_label
        return out


# ─── The backup slot ──────────────────────────────────────────────────────

#: A backup module's status reader: returns ``{"tone": ok|warn|err,
#: "text": ..., "say": ..., "problem": ..., "at": iso}`` or None (not set
#: up). Registered by the backup module once it exists; until then the
#: check says "not set up".
BackupSource = Callable[[], Awaitable[dict[str, Any] | None]]
_BACKUP_SOURCE: BackupSource | None = None


def set_backup_source(source: BackupSource | None) -> None:
    """Plug a whole-house backup module's status in (None takes it out)."""
    global _BACKUP_SOURCE
    _BACKUP_SOURCE = source


# ─── Words ────────────────────────────────────────────────────────────────

_SMALL = ("no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")


def number_word(n: int) -> str:
    return _SMALL[n] if 0 <= n < len(_SMALL) else str(n)


def join_words(items: list[str]) -> str:
    """"a", "a and b", "a, b and c"."""
    items = [i for i in items if i]
    if len(items) <= 1:
        return items[0] if items else ""
    return ", ".join(items[:-1]) + " and " + items[-1]


def _when(seconds_ago: float) -> str:
    if seconds_ago < 3600:
        return "in the last hour"
    if seconds_ago < 24 * 3600:
        return "in the last day"
    days = int(seconds_ago // (24 * 3600))
    return "yesterday" if days <= 1 else f"{number_word(days)} days ago"


def _gb(n: int) -> str:
    gb = n / (1024 ** 3)
    return f"{gb:.0f} GB" if gb >= 10 else f"{gb:.1f} GB"


def _parse_iso(value: Any) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


# ─── The checks ───────────────────────────────────────────────────────────

async def _db_answers() -> bool:
    from sqlalchemy import text

    from domovoi.db.session import session_scope

    async with session_scope() as s:
        await s.execute(text("SELECT 1"))
    return True


async def check_server(*, admin: bool, now: float | None = None) -> Check:
    label = "Domovoi server"
    try:
        await asyncio.wait_for(_db_answers(), CHECK_TIMEOUT_SEC)
    except Exception as e:  # noqa: BLE001 — down or too slow: the same story
        log.info("house check: the database didn't answer: %s", e)
        return Check("server", label, ERR, "the database isn't answering · nothing new can be saved",
                     say="The database isn't answering, so nothing new can be saved.",
                     problem="the database isn't answering")
    from domovoi import freeze_report, loop_watchdog

    stall = await asyncio.to_thread(loop_watchdog.last_stall)
    t = time.time() if now is None else now
    at = _parse_iso(stall.get("at")) if stall else None
    if at is None or at > t:
        return Check("server", "freezes", OK, "none on record", say="The server is running normally.")
    when = _when(t - at)
    week = 0
    if t - at <= freeze_report.WEEK_SEC:
        week = await asyncio.to_thread(lambda: freeze_report.week_count(freeze_report.events(), t))
    repeated = week >= REPEATED_FREEZES
    if t - at > RECENT_FREEZE_SEC and not repeated:
        return Check("server", "freezes", OK, f"running normally \u00b7 last freeze: {when}",
                     say="The server is running normally.")
    what = f"froze and restarted itself {when}"
    if repeated:
        what = f"froze and restarted itself {number_word(week)} times this week"
    text = what
    if admin and stall.get("reason"):
        text += f" \u00b7 {str(stall['reason'])[:200]}"
    return Check("server", "freezes", WARN, text, at=stall.get("at"),
                 say=f"Domovoi {what}. An admin can see the details on the Health page.",
                 problem=f"Domovoi {what}",
                 # The details are an admin's: nobody else gets a link to them.
                 fix=(FREEZES_FIX, "details") if admin else ("", ""))


async def check_speech(*, admin: bool) -> Check:
    from domovoi import turn_watchdog
    from domovoi.clients.whisper import stt_status

    label = "speech recognition"
    speech = turn_watchdog.speech_health()
    state = (stt_status() or {}).get("state")
    if speech.get("state") == "stalled":
        return Check("speech", label, ERR, "stuck · the rooms can't understand anyone until Domovoi restarts",
                     say="Speech recognition is stuck, so the rooms can't understand anyone until "
                         "Domovoi restarts.",
                     problem="speech recognition is stuck")
    if state == "unavailable":
        return Check("speech", label, ERR, "off · the rooms can't understand anyone",
                     say="Speech recognition is off, so the rooms can't understand anyone.",
                     problem="speech recognition is off")
    if speech.get("state") == "slow":
        last = speech.get("last_timeout") or {}
        return Check("speech", label, WARN, "a spoken request timed out lately", at=last.get("at"),
                     say="A spoken request timed out lately. If it keeps happening, restart Domovoi.",
                     problem="a spoken request timed out")
    if state == "fallback":
        return Check("speech", label, WARN, "on its slower backup model",
                     say="Speech recognition is running on its slower backup model.",
                     problem="speech recognition is on its slower backup model")
    return Check("speech", label, OK, "ready", say="Speech recognition is working.")


def _disk_usage(path: Path) -> tuple[int, int, int]:
    du = shutil.disk_usage(path)
    return du.total, du.used, du.free


async def check_disk(*, admin: bool, path: Path | None = None) -> Check:
    label = "disk space"
    total, used, free = await asyncio.to_thread(_disk_usage, path or Path.home())
    if total <= 0:
        return Check("disk", label, IDLE, "not reported by this server")
    pct = used * 100.0 / total
    numbers = f"home disk is {pct:.0f}% full · {_gb(free)} free"
    if pct >= DISK_WARN_PCT:
        tone = ERR if pct >= DISK_ERR_PCT else WARN
        text = numbers if admin else "the server's disk is almost full"
        return Check("disk", label, tone, text,
                     say="The server's disk is almost full. An admin can free some space.",
                     problem="the server's disk is almost full",
                     extra={"percent": round(pct, 1)} if admin else {})
    return Check("disk", label, OK, numbers if admin else "plenty of space",
                 say="There's plenty of disk space.")


async def check_rooms(app: Any) -> Check:
    from domovoi.db.repositories import SatellitesRepository
    from domovoi.db.session import session_scope

    label = "rooms"
    async with session_scope() as s:
        devices = await SatellitesRepository(s).all()
    if not devices:
        return Check("rooms", label, IDLE, "no rooms yet")
    connected = set((getattr(getattr(app, "state", None), "active_satellites", None) or {}).keys())
    # A room is online when any of its satellites is.
    rooms: dict[str, dict[str, Any]] = {}
    for d in devices:
        rid = d["room_id"]
        r = rooms.setdefault(rid, {"name": d.get("room_label") or d.get("room_name") or rid,
                                   "on": 0, "off": 0})
        r["on" if d["satellite_id"] in connected else "off"] += 1
    off = sorted(r["name"] for r in rooms.values() if r["on"] == 0)
    part = sorted(r["name"] for r in rooms.values() if r["on"] and r["off"])
    n = len(rooms)
    if not off and not part:
        if n == 1:
            return Check("rooms", label, OK, "the room is online", say="The room is online.")
        return Check("rooms", label, OK, f"all {n} rooms are online",
                     say=f"All {number_word(n)} rooms are online.")
    bits: list[str] = []
    if off:
        bits.append(f"{off[0]} is offline" if len(off) == 1
                    else f"{number_word(len(off))} rooms are offline: {join_words(off)}")
    if part:
        bits.append(f"a satellite in {part[0]} is offline" if len(part) == 1
                    else f"satellites in {join_words(part)} are offline")
    phrase = join_words(bits)
    return Check("rooms", label, WARN, phrase,
                 say=phrase[0].upper() + phrase[1:] + ", so nobody can talk to Domovoi there."
                 if off else phrase[0].upper() + phrase[1:] + ".",
                 problem=phrase)


async def check_containers() -> Check:
    from domovoi.container_guard import store, views
    from domovoi.db.session import session_scope

    label = "Domovoi containers"
    async with session_scope() as s:
        rows = await store.recent_incidents(s)
    b = views.banner(rows)
    if not b["show"]:
        return Check("containers", label, OK, "every container Domovoi expects looks right",
                     say="Domovoi's containers look right.")
    tone = WARN if b["tone"] == "warn" else ERR
    words = str(b["text"]).strip()
    if b["tone"] == "tamper":
        problem = "there are signs of tampering in a Domovoi container"
    elif b["count"] > 1:
        problem = f"{number_word(b['count'])} Domovoi containers have problems"
    else:
        problem = "a Domovoi container has a problem"
    return Check("containers", label, tone, words, say=words, problem=problem)


async def check_update() -> Check | None:
    from domovoi import update_notice

    n = await update_notice.notice()
    if n.get("updating"):
        return Check("update", "updates", INFO, "Domovoi is updating", say="Domovoi is updating right now.")
    if n.get("available") and isinstance(n.get("version"), str):
        v = n["version"]
        return Check("update", "updates", INFO, f"Domovoi {v} is available",
                     say=f"Domovoi {v} is available. An admin can install it from About and updates.")
    return Check("update", "updates", OK, "up to date as far as Domovoi knows")


async def check_friend_houses(*, admin: bool, now: float | None = None) -> Check | None:
    from domovoi.config import settings

    if not getattr(settings, "friend_houses_enabled", False):
        return None
    from domovoi.friend_houses import presence, service

    label = "Friend Houses"
    st = service.status()
    status = st.get("status")
    if status in ("error", "unavailable"):
        text = "can't connect right now"
        if admin and st.get("detail"):
            text += f" · {str(st['detail'])[:200]}"
        return Check("friend_houses", label, WARN, text,
                     say="Friend Houses can't connect right now, so friend houses can't reach this house.",
                     problem="Friend Houses can't connect")
    if status == "starting":
        return Check("friend_houses", label, IDLE, "starting its private connection")
    if status != "on":
        text = "stopped"
        if admin and st.get("detail"):
            text += f" · {str(st['detail'])[:200]}"
        return Check("friend_houses", label, IDLE, text)
    from sqlalchemy import text as sql

    from domovoi.db.session import session_scope

    async with session_scope() as s:
        seen = [r[0] for r in (await s.execute(sql(
            "SELECT last_seen_at FROM friend_houses_friends WHERE state = 'active'"))).all()]
    if not seen:
        return Check("friend_houses", label, OK, "connected · no friend houses yet")
    t = time.time() if now is None else now
    up = sum(1 for at in seen if presence.online(at, now=t))
    n = len(seen)
    if n == 1:
        words = "your friend house is reachable" if up else "your friend house hasn't been reachable lately"
    else:
        words = (f"{up} of {n} friend houses are reachable" if up
                 else "none of your friend houses has been reachable lately")
    # Whether a friend's house is on is that house's business: a note,
    # never a problem of this one.
    return Check("friend_houses", label, OK if up else INFO, words,
                 say=words[0].upper() + words[1:] + ".")


async def check_backup() -> Check:
    label = "last backup"
    source = _BACKUP_SOURCE
    if source is None:
        # Nothing to say aloud: there is no backup feature to set up yet.
        return Check("backup", label, IDLE, "not set up")
    st = await source()
    if not st:
        return Check("backup", label, IDLE, "not set up")
    tone = st.get("tone") if st.get("tone") in (OK, WARN, ERR, IDLE, INFO) else IDLE
    return Check("backup", label, tone, str(st.get("text") or ""), say=st.get("say"),
                 problem=st.get("problem") if tone in PROBLEM_TONES else None, at=st.get("at"))


async def check_docker_names(*, admin: bool) -> Check | None:
    """The house's Docker names (domovoi/docker_names.py): None while there
    is nothing to say."""
    from domovoi import docker_names

    found = docker_names.problems()
    if not found:
        return None
    label = "Domovoi's Docker names"
    tone = ERR if any(t == "err" for t, _ in found) else WARN
    if admin:
        text = " ".join(t for _, t in found)
    elif tone == ERR:
        text = "Domovoi's containers need an admin's attention (Settings → System → Health)."
    else:
        text = "Domovoi is sorting out its containers' names; an admin can see the details."
    problem = ("Domovoi's containers need attention" if tone == ERR
               else "Domovoi is sorting out its containers")
    return Check("docker_names", label, tone, text,
                 say="Domovoi's containers need attention; an admin can see why in Health."
                 if tone == ERR else None, problem=problem)


async def check_memory(*, admin: bool, now: float | None = None) -> Check | None:
    """Whether the house ran out of memory lately, or its memory use can't
    be limited (domovoi/memory_limits.py): None while there is nothing to
    say."""
    from domovoi import ai_features, memory_limits

    label = "memory"
    event = await asyncio.to_thread(memory_limits.recent, now=now)
    # The household already did what the line asks.
    if event and not (event.get("ai") and ai_features.turned_off()):
        what = memory_limits.AI_STOPPED if event.get("ai") else memory_limits.PART_STOPPED
        at = datetime.fromtimestamp(float(event["at"]), timezone.utc).isoformat(timespec="seconds")
        return Check("memory_limit", label, WARN, f"{what}. {memory_limits.WHAT_TO_DO}", at=at,
                     say=f"{what}. An admin can turn AI off, or use a computer with more memory.",
                     problem=what if event.get("ai") else "p" + what[1:],
                     fix=("#settings/models", "models") if admin else ("", ""))
    reason = (await asyncio.to_thread(memory_limits.not_limited_reason)
              or await asyncio.to_thread(memory_limits.lookup_note))
    if reason:
        return Check("memory_limit", label, INFO, reason)
    return None


async def check_ai_engine(*, admin: bool) -> Check | None:
    """An update of the AI engine is ready to install (the Models page's
    button): a note, never a problem. None otherwise."""
    from domovoi import ai_engine_host, ollama_engine
    from domovoi.clients import ollama as ollama_client

    # A Mac's VM has no Ollama of its own: its host side says it can update.
    if not (ollama_engine.managed() or await asyncio.to_thread(ai_engine_host.host_engine) is not None):
        return None
    version = (await ollama_client.server_version()).get("version")
    state = await asyncio.to_thread(ollama_engine.describe, version)
    if state["installs"] not in ollama_engine.BUTTON:
        return None
    text = "A newer AI engine is ready" if admin else "A newer AI engine is ready; an admin can update it"
    return Check("ai_engine", "AI engine", INFO, text, say="A newer AI engine is ready. An admin can update it "
                 "on the Models page.", fix=None if admin else ("", ""))


async def check_voice_models(*, admin: bool) -> Check | None:
    """The two voice models push each other off the graphics card, and there
    is something to do about it (domovoi/model_fit.py): None otherwise."""
    from domovoi import model_fit

    found = await model_fit.advice()
    if found is None:
        return None
    label = "voice models"
    what = "The graphics card can't hold both voice models at once, so some answers start slowly"
    if found["action"] == "switching":
        return Check("voice_models", label, INFO,
                     f"{what}. Domovoi is changing to one answer at a time to fix it.")
    if not admin:
        return Check("voice_models", label, WARN, "some answers start slowly; an admin can fix it",
                     say="Some answers start slowly. An admin can fix it on the Models page.",
                     problem="some answers start slowly", fix=("", ""))
    if found["action"] == "one_at_a_time":
        how = "Set Answers at once to 1 at a time."
    else:
        how = "Use the smaller routing model."
    return Check("voice_models", label, WARN, f"{what}. {how}",
                 say=f"{what}. An admin can fix it on the Models page.",
                 problem="some answers start slowly")


async def check_unsaved_settings(*, admin: bool) -> Check | None:
    """Off switches that are live but not in domovoi/.env yet
    (domovoi/off_switches.py): None while there are none."""
    from domovoi import off_switches
    from domovoi.config_schema import FIELD_BY_NAME

    held = sorted(off_switches.held_all())
    if not held:
        return None
    names = join_words([FIELD_BY_NAME[n].label if n in FIELD_BY_NAME else n for n in held])
    text = (f"not saved yet: {names}. {off_switches.how_long()}"
            if admin else "a settings change isn't saved yet; an admin can see which.")
    return Check("unsaved_settings", "settings", WARN, text,
                 say="A settings change isn't saved yet, because the server couldn't write it.",
                 problem="a settings change isn't saved")


async def check_lost_settings(*, admin: bool) -> Check | None:
    """Off switches that no restart kept (domovoi/off_switches.py
    :func:`~domovoi.off_switches.lost`), until an admin dismisses the line."""
    from domovoi import off_switches
    from domovoi.config import settings

    names = off_switches.lost(settings) if admin else []
    if not names:
        return None
    text = ("These were turned down but not saved, and a restart put them back: "
            f"{off_switches.labels(names)}.")
    return Check("lost_settings", "settings", WARN, text, say=text,
                 problem="something you turned down is back")


async def check_held_copy(*, admin: bool) -> Check | None:
    """The database's copy of the unsaved off switches made no sense."""
    from domovoi import off_switches

    if not admin or not off_switches.copy_unreadable():
        return None
    text = ("Domovoi couldn't read its database copy of switched-off settings, so one that was only there "
            "may be on again. Check your switches.")
    return Check("held_copy", "settings", WARN, text, say=text,
                 problem="a copy of your switched-off settings couldn't be read")


async def _bounded(key: str, label: str, coro: Awaitable[Check | None]) -> Check | None:
    try:
        return await asyncio.wait_for(coro, CHECK_TIMEOUT_SEC)
    except Exception as e:  # noqa: BLE001 — one check never breaks the answer
        log.info("house check: %s couldn't be read: %s", key, e)
        return Check(key, label, IDLE, "couldn't check right now")


# ─── The answer ───────────────────────────────────────────────────────────

def summary(checks: list[Check]) -> tuple[str, list[str], list[str]]:
    """The one sentence the answer leads with, the problems and the notes."""
    problems = [c.problem or c.text for c in checks if c.tone in PROBLEM_TONES]
    notes = [c.text for c in checks if c.tone == INFO and c.key == "update"]
    if not problems:
        lead = "Everything looks fine."
    else:
        n = len(problems)
        lead = (f"One thing needs attention: {problems[0]}." if n == 1
                else f"{number_word(n).capitalize()} things need attention: {join_words(problems)}.")
    if notes:
        lead += " " + notes[0] + "."
    return lead, problems, notes


#: What a household member hears when "Who sees problems" is "admins".
ADMINS_ONLY_TEXT = "An admin can see how the house is doing, on the dashboard's Health page."


def audience(*, admin: bool, visibility: str | None = None) -> str:
    """How much of the answer this caller gets, by the household's "Who
    sees problems" setting (``home_problems_visibility``, the one Home's and
    Health's rows follow): ``all`` (an admin: the numbers and reasons too),
    ``open`` (everyone: the plain words), ``summary`` (a count only) or
    ``none``."""
    if admin:
        return "all"
    if visibility is None:
        from domovoi.config import settings

        visibility = getattr(settings, "home_problems_visibility", "everyone")
    if visibility == "admins":
        return "none"
    if visibility == "everyone":
        return "open"
    return "summary"


def summary_for(checks: list[Check], who: str) -> tuple[str, list[str], list[str]]:
    """:func:`summary` as ``who`` (:func:`audience`) may hear it."""
    lead, problems, notes = summary(checks)
    if who in ("all", "open"):
        return lead, problems, notes
    if who == "none":
        return ADMINS_ONLY_TEXT, [], []
    n = len(problems)
    if not n:
        return "Everything looks fine.", [], []
    return (("One thing needs" if n == 1 else f"{number_word(n).capitalize()} things need")
            + " an admin's attention.", [], [])


async def gather(app: Any, *, admin: bool = False, visibility: str | None = None) -> dict[str, Any]:
    """The whole answer: ``{ok, summary, problems, notes, checks, admin,
    audience, attention, checked_at}``; ``checks`` in the page's order.
    ``audience`` (:func:`audience`) below ``open`` leaves ``checks``,
    ``problems`` and ``notes`` empty: ``summary`` keeps the count
    (``attention``), ``none`` not even that (``ok`` is null). Never
    raises."""
    who = audience(admin=admin, visibility=visibility)
    found = await gather_checks(app, admin=admin)
    lead, problems, notes = summary_for(found, who)
    count = sum(1 for c in found if c.tone in PROBLEM_TONES)
    return {
        "ok": None if who == "none" else count == 0,
        "summary": lead,
        "problems": problems,
        "notes": notes,
        "attention": None if who == "none" else count,
        "checks": [c.public() for c in found] if who in ("all", "open") else [],
        # The turn watchdog's whole answer, with when a request last timed
        # out: here because this read needs a sign-in; /v1/health doesn't.
        "speech": _speech_detail() if who in ("all", "open") else None,
        "admin": bool(admin),
        "audience": who,
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def _speech_detail() -> dict[str, Any]:
    """What ``/v1/health`` leaves out because it says when someone spoke: the
    turn watchdog's whole answer, and on a Mac with the speech service, who
    heard the latest request and why."""
    from domovoi import turn_watchdog
    from domovoi.clients.whisper import engine_status

    detail = turn_watchdog.speech_health()
    engine = engine_status()
    if engine is not None:
        detail["engine_last"] = {k: engine.get(k) for k in ("last_engine", "last_reason")}
    return detail


async def gather_checks(app: Any, *, admin: bool = False) -> list[Check]:
    results = await asyncio.gather(
        _bounded("server", "Domovoi server", check_server(admin=admin)),
        _bounded("speech", "speech recognition", check_speech(admin=admin)),
        _bounded("disk", "disk space", check_disk(admin=admin)),
        _bounded("rooms", "rooms", check_rooms(app)),
        _bounded("containers", "Domovoi containers", check_containers()),
        _bounded("update", "updates", check_update()),
        _bounded("friend_houses", "Friend Houses", check_friend_houses(admin=admin)),
        _bounded("backup", "last backup", check_backup()),
        _bounded("docker_names", "Domovoi's Docker names", check_docker_names(admin=admin)),
        _bounded("memory_limit", "memory", check_memory(admin=admin)),
        _bounded("voice_models", "voice models", check_voice_models(admin=admin)),
        _bounded("ai_engine", "AI engine", check_ai_engine(admin=admin)),
        _bounded("unsaved_settings", "settings", check_unsaved_settings(admin=admin)),
        _bounded("lost_settings", "settings", check_lost_settings(admin=admin)),
        _bounded("held_copy", "settings", check_held_copy(admin=admin)),
    )
    return [c for c in results if c is not None]


# ─── The question (voice and typed chat: domovoi/handlers/house_facts.py) ───

_OKAY = (r"(?:ok|okay|alright|all right|fine|healthy|good|in good shape|working(?: (?:ok|okay|properly|right))?"
         r"|running (?:ok|okay|fine|well|smoothly|properly))")
_MINE = r"(?:(?:the|my|our|this) (?:house|home|domovoi|server)|domovoi)"
#: The whole question, after ``router.normalize_transcript``. Never "how's
#: domovoi doing" (the homelab status's) and never a command.
QUESTION_RE = re.compile(
    r"^(?:(?:so|and|ok|okay|hey|well|then)[,\s]+)?(?:"
    rf"is {_MINE} {_OKAY}"
    rf"|is everything {_OKAY}(?: (?:with|in|at) (?:the|my|our|this) (?:house|home)| with domovoi| here| at home)?"
    rf"|are things {_OKAY}(?: (?:with|in|at) (?:the|my|our|this) (?:house|home)| here| at home)?"
    r"|how(?:'s| is) (?:the|my|our) (?:house|home)(?: doing)?"
    rf"|(?:is there )?anything wrong with {_MINE}"
    r"|(?:is there |does |do )?anything (?:that )?needs? (?:my |your |our )?attention"
    r"|(?:does |do )?(?:the|my|our) (?:house|home) needs? (?:any )?attention"
    r"|(?:run |do |give me )?(?:a )?(?:house|home|health) (?:check|status)"
    r")(?:,? (?:then|right now|now|today|please))?\Z"
)

#: The parked offer's kind (HouseFactsHandler.confirmation_kinds).
DETAILS_KIND = "core.house_check_details"
#: How long the offer stands.
DETAILS_TTL_SEC = 120.0


def spoken_details(checks: list[Check]) -> list[str]:
    """The details, problems first, as sentences."""
    order = {ERR: 0, WARN: 1, INFO: 2, OK: 3, IDLE: 4}
    ranked = sorted((c for c in checks if c.say), key=lambda c: order.get(c.tone, 5))
    return [c.say for c in ranked if c.say]
