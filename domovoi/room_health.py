"""Room and satellite health, defined once (1.5.0, "satellites live inside
their room").

A room is a place; a satellite is a device in one room. The dashboard's
room cards, the room drawer's Satellites tab and the phone apps all show
the same two answers, and none of them works it out for itself: this
module does, from signals the core already has, and ``GET /v1/admin/rooms``
(``/api/rooms`` on the web) carries the result on every satellite and
every room.

Per satellite (:func:`satellite_health`): a ``state`` and the reasons for
it, each a stable code with a plain label::

    ok    online and fine
    warn  online with a problem (or upgrading): it still works
    down  offline, or online but it can't hear
    off   not set up yet

and ``hears``: whether it can hear a wake word right now. Per room
(:func:`room_health`)::

    ok     every satellite (that is set up) is fine
    warn   some satellite has a problem, but the room can still hear
    deaf   no satellite in the room can hear
    empty  no satellites

The signals (:class:`Signals`) come from the live registry, the minute-by-
minute health sample (``domovoi/satellite_health.py``), the upgrade records
(``domovoi/satellite_upgrades.py``) and the pairing row; :func:`signals_for`
gathers them for one satellite. Everything here is pure apart from that
gatherer, so every state and reason is pinned by
``domovoi/tests/test_room_health.py``. The contract the phone apps build
from is written out in docs/API_REFERENCE.md ("Room and satellite health").

Not derivable today, so not reported (the server has no signal for them):
low disk on the satellite (no disk figure in its health sample), a speaker
that fails to play (the satellite reports no playback errors), whether a
satellite can reach a model, and a satellite someone switched off on
purpose (there is no such switch). A phone and a tablet in room mode are
told apart by nothing either, so both are ``kind: "phone"``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

# ── states ────────────────────────────────────────────────────────────────

OK = "ok"
WARN = "warn"
DOWN = "down"
OFF = "off"

STATES: tuple[str, ...] = (OK, WARN, DOWN, OFF)

ROOM_OK = "ok"
ROOM_WARN = "warn"
ROOM_DEAF = "deaf"
ROOM_EMPTY = "empty"

ROOM_STATES: tuple[str, ...] = (ROOM_OK, ROOM_WARN, ROOM_DEAF, ROOM_EMPTY)

# ── reasons: code -> (severity, label) ────────────────────────────────────
#
# Severity is the state the reason pushes a satellite to: "down" reasons
# mean it can't hear, "warn" ones that it works with a problem, "off" that
# it isn't set up, "info" changes nothing (it is said, not coloured).
# Labels are lowercase chrome, short enough for a tooltip.

REASONS: dict[str, tuple[str, str]] = {
    "not_set_up": (OFF, "not set up yet"),
    "offline": (DOWN, "offline"),
    "mic_blocked": (DOWN, "microphone blocked"),
    "mic_silent": (DOWN, "microphone not working"),
    "not_listening": (DOWN, "not listening for its wake word"),
    "upgrading": (WARN, "upgrading"),
    "needs_upgrade": (WARN, "needs upgrade"),
    "update_on_device": (WARN, "needs an update on the device"),
    "upgrade_rolled_back": (WARN, "last upgrade rolled back"),
    "reboot_needed": (WARN, "needs a restart"),
    "mic_dropping": (WARN, "microphone dropping sound"),
    "power_weak": (WARN, "power supply too weak"),
    "setting_ignored": (WARN, "a setting was ignored"),
    "battery_low": (WARN, "battery low"),
    "mic_off": ("info", "microphone turned off"),
    "no_mic": ("info", "no microphone"),
}

#: A health sample older than this says nothing about now (one arrives a
#: minute while the satellite is connected).
SAMPLE_FRESH_SEC = 300.0
#: The wake loop beats many times a second while idle; this long without a
#: beat, with no turn open, means it stopped listening.
WAKE_LOOP_STALE_SEC = 30.0
#: The dashboard's own microphone thresholds (satellites.jsx SatHealthCard):
#: above this many frames a second is healthy, 0 is silent.
MIC_FPS_OK = 20.0
#: A phone's battery at or under this, off its charger, is low (the room
#: battery warnings start at 20 %, domovoi/room_battery.py).
BATTERY_LOW_PERCENT = 20

#: Boards of a phone in room mode (the same set as streaming.py's).
PHONE_BOARDS: frozenset[str] = frozenset({"android_room", "ios_room"})


@dataclass(frozen=True)
class Signals:
    """What the core knows about one satellite right now."""

    connected: bool
    paired: bool = True
    ever_seen: bool = True
    #: The live session's voice input (False: a mic-less build).
    mic_enabled: bool = True
    #: The connected device declared ``code_sync`` (a Pi, a PC): the server
    #: can upgrade it. A phone updates itself.
    can_code_sync: bool = True
    #: The code version it last synced, and the server's own.
    synced_sha: str | None = None
    server_sha: str | None = None
    #: It can't share a wake word with the room's other satellites
    #: (main.py ``_cannot_claim``): older software on the device.
    cannot_claim: bool = False
    #: The upgrade record's state (satellite_upgrades.py), if any.
    upgrade_state: str | None = None
    #: The latest health sample, when fresh enough to speak for now.
    sample: dict[str, Any] = field(default_factory=dict)
    #: Settings the connected device replaced with its default at load.
    settings_ignored: tuple[str, ...] = ()


def _reason(code: str) -> dict[str, str]:
    sev, label = REASONS[code]
    return {"code": code, "label": label, "severity": sev}


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v)


def _sample_reasons(s: dict[str, Any]) -> list[str]:
    out: list[str] = []
    expected = s.get("mic_expected") is not False
    idle = s.get("idle") is True
    if s.get("mic_blocked") is True:
        out.append("mic_blocked")
    fps = _num(s.get("mic_fps"))
    if expected and fps is not None and "mic_blocked" not in out:
        if fps <= 0:
            out.append("mic_silent")
        elif fps <= MIC_FPS_OK:
            out.append("mic_dropping")
    # The wake loop's heartbeat: with no turn open it beats constantly, so a
    # stale beat (or none: the loop never armed, its wake model didn't load)
    # means it isn't listening. Only a sample that carries the field counts.
    if expected and idle and "wake_loop_age_s" in s:
        age = _num(s.get("wake_loop_age_s"))
        if age is None or age > WAKE_LOOP_STALE_SEC:
            out.append("not_listening")
    if isinstance(s.get("reboot_needed"), str) and s["reboot_needed"].strip():
        out.append("reboot_needed")
    flags = s.get("throttled_flags")
    if isinstance(flags, list) and any(
            "under" in str(f).lower() and not str(f).endswith("_occurred") for f in flags):
        out.append("power_weak")
    bat = s.get("battery")
    if isinstance(bat, dict):
        pct = _num(bat.get("percent"))
        plugged = bat.get("charging") is True or bat.get("on_power") is True
        if pct is not None and pct <= BATTERY_LOW_PERCENT and not plugged:
            out.append("battery_low")
    return out


def satellite_health(sig: Signals) -> dict[str, Any]:
    """One satellite's health: ``{state, reasons, label, hears}``.

    ``reasons`` is a list of ``{code, label, severity}``, most serious
    first; ``label`` is the one line a tooltip reads ("online, needs
    upgrade"); ``hears`` is whether it can hear a wake word now."""
    codes: list[str] = []
    if not sig.connected:
        if sig.upgrade_state == "running":
            codes.append("upgrading")
        elif not sig.ever_seen:
            # Approved or adopted (paired) but never connected: still being set up.
            codes.append("not_set_up")
        else:
            codes.append("offline")
    else:
        codes += _sample_reasons(sig.sample)
        if sig.upgrade_state == "running":
            codes.append("upgrading")
        elif sig.upgrade_state == "rolled_back":
            codes.append("upgrade_rolled_back")
        if (sig.can_code_sync and sig.synced_sha and sig.server_sha
                and sig.server_sha != "unknown" and sig.synced_sha != sig.server_sha
                and sig.upgrade_state != "running"):
            codes.append("needs_upgrade")
        if sig.cannot_claim:
            codes.append("update_on_device")
        if sig.settings_ignored or sig.sample.get("settings_ignored"):
            codes.append("setting_ignored")
        # A build with no voice input (a screen, a mic-less kiosk) doesn't
        # listen by design; a mic the device itself has turned off for now
        # (a phone in room mode paused, a Pi's voice gate: the health
        # sample's mic_expected false) doesn't listen either, but it should.
        muted = sig.sample.get("mic_expected") is False
        if not sig.mic_enabled or muted:
            codes = [c for c in codes if c not in ("mic_silent", "mic_dropping", "not_listening")]
            codes.append("no_mic" if not sig.mic_enabled else "mic_off")
    order = {OFF: 0, DOWN: 1, WARN: 2, "info": 3}
    seen: set[str] = set()
    reasons = []
    for c in sorted(codes, key=lambda c: order[REASONS[c][0]]):
        if c not in seen:
            seen.add(c)
            reasons.append(_reason(c))
    sevs = {r["severity"] for r in reasons}
    state = OFF if OFF in sevs else DOWN if DOWN in sevs else WARN if WARN in sevs else OK
    words = (["online"] if sig.connected else []) + [r["label"] for r in reasons]
    hears = (sig.connected and sig.mic_enabled and sig.sample.get("mic_expected") is not False
             and DOWN not in sevs)
    return {"state": state, "reasons": reasons, "label": ", ".join(words), "hears": hears}


def satellite_kind(board: str | None, sat_type: str | None,
                   form_factor: str | None = None) -> str:
    """Which icon a satellite gets: ``voice`` (a Pi or a spare PC),
    ``phone`` (a phone in room mode), ``tablet`` (a room-mode device whose
    hello said ``"form_factor": "tablet"``), ``video`` (a screen: no icon
    yet). A room-mode device that never said (an older app, or one not
    connected since the core started) is a ``phone``."""
    if (sat_type or "voice") == "video":
        return "video"
    if board in PHONE_BOARDS:
        return "tablet" if form_factor == "tablet" else "phone"
    return "voice"


def room_health(sats: list[dict[str, Any]]) -> dict[str, Any]:
    """A room's roll-up from its satellites' :func:`satellite_health`
    answers: ``{state, label, hearing, total, problems}``.

    ``deaf`` when no satellite can hear and at least one is meant to,
    ``warn`` when one or more set-up satellites aren't ``ok`` but one still
    hears, ``ok`` when every set-up satellite is fine, ``empty`` with none.
    A satellite that isn't set up yet is no problem on its own. A room
    whose satellites all have no microphone by design (``no_mic``: a
    screen) isn't deaf: it never listens, and says "no microphone"."""
    total = len(sats)
    hearing = sum(1 for h in sats if h.get("hears"))
    problems = sum(1 for h in sats if h.get("state") in (WARN, DOWN))
    by_design = sum(1 for h in sats
                    if any(r.get("code") == "no_mic" for r in h.get("reasons") or ()))
    if total == 0:
        state, label = ROOM_EMPTY, "no satellites"
    elif hearing == 0 and by_design == total:
        state = ROOM_WARN if problems else ROOM_OK
        label = "no microphone"
    elif hearing == 0:
        state, label = ROOM_DEAF, "can't hear"
    elif problems:
        state = ROOM_WARN
        label = ("a satellite needs attention" if problems == 1
                 else f"{problems} satellites need attention")
    else:
        state, label = ROOM_OK, "all satellites fine" if total > 1 else "satellite fine"
    return {"state": state, "label": label, "hearing": hearing, "total": total,
            "problems": problems}


def last_heard(*, sample_at: datetime | None, hello_at: datetime | None,
               paired_at: datetime | None) -> datetime | None:
    """When a satellite was last heard from: its newest health sample (one
    a minute while it is connected), else its last accepted hello. An
    approval or a USB adoption stamps the pairing's ``last_seen_at`` and
    ``paired_at`` in one statement, so a hello no later than the pairing
    means it was never heard; None then."""
    if sample_at is not None:
        return sample_at
    if hello_at is not None and (paired_at is None or hello_at > paired_at):
        return hello_at
    return None


# ── gathering (the one impure part) ───────────────────────────────────────


def _fresh_sample(entry: Any, now: datetime) -> dict[str, Any]:
    if not isinstance(entry, dict) or not isinstance(entry.get("sample"), dict):
        return {}
    at = entry.get("received_at")
    try:
        when = datetime.fromisoformat(at) if isinstance(at, str) else None
    except ValueError:
        when = None
    if when is None:
        return {}
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    if (now - when).total_seconds() > SAMPLE_FRESH_SEC:
        return {}
    return entry["sample"]


def signals_for(
    state: Any, *, satellite_id: str, live: Any | None, paired: bool, ever_seen: bool,
    server_sha: str | None, cannot_claim: bool, upgrades: dict[str, Any],
    now: datetime | None = None,
) -> Signals:
    """The :class:`Signals` for one satellite from the core's ``app.state``
    and its live session (None when it isn't connected)."""
    from domovoi import satellite_abilities

    now = now or datetime.now(timezone.utc)
    connected = live is not None
    health = (getattr(state, "satellite_health", None) or {}).get(satellite_id)
    rec = upgrades.get(satellite_id) if isinstance(upgrades, dict) else None
    ignored = getattr(live, "settings_ignored", None) if connected else None
    return Signals(
        connected=connected,
        paired=paired,
        ever_seen=ever_seen,
        mic_enabled=bool(getattr(live, "mic_enabled", True)) if connected else True,
        can_code_sync=(satellite_abilities.session_abilities(live).allows("code_sync")
                       if connected else True),
        synced_sha=(getattr(state, "satellite_synced_sha", None) or {}).get(satellite_id),
        server_sha=server_sha,
        cannot_claim=cannot_claim,
        upgrade_state=rec.get("state") if isinstance(rec, dict) else None,
        sample=_fresh_sample(health, now) if connected else {},
        settings_ignored=tuple(str(x) for x in ignored) if isinstance(ignored, (list, tuple)) else (),
    )
