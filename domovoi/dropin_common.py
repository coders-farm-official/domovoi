"""Shared, dependency-light helpers for two-way drop-in (Feature 4).

This module reads ONLY ``app.state`` dicts — it imports nothing from
``streaming``, ``router``, or ``handlers``. That keeps it free of the
``streaming → router → handlers/__init__ → dropin`` import cycle, so the
handler (``handlers/dropin.py``), the admin endpoints (``main.py``), and the
streaming layer can all share the same feasibility logic.
"""

from __future__ import annotations

import re
import secrets
import time
from typing import Any

from domovoi.models import is_phone_room

# Feasibility result codes. "ok" means a drop-in can be opened right now;
# every other value is a refusal reason the caller maps to spoken text
# (DropInHandler) or an HTTP status (the admin endpoint).
OK = "ok"

#: What ends a drop-in when it is said in a room that is in one
#: (:func:`end_call_kind`). Outside a call none of this is special: a bare
#: "stop" stays the music's (handlers/dropin.py's own ``_END_RE`` never
#: takes it). Three kinds, because they are not equally sure:
#:
#: * ``END_STOP`` — a bare "stop" ("stop it", "stop stop"): ends the call
#:   only when said by the satellite that is in it, after a timer or alarm
#:   ringing there has been silenced first;
#: * ``END_EXPLICIT`` — "hang up", "end / stop / leave the drop-in" or the
#:   call: always about the call, from wherever it is said for that room,
#:   and ahead of any parked question;
#: * ``END_WEAK`` — "cancel", "that's enough", "end it", "disconnect": end
#:   the call only when nothing else is waiting for an answer there (a
#:   parked question takes "cancel" for itself).
END_STOP, END_EXPLICIT, END_WEAK = "stop", "explicit", "weak"
_END_STOP_RE = re.compile(r"^(?:stop|stop it|stop that|stop now)(?: stop)*(?: please)?\Z")
_END_EXPLICIT_RE = re.compile(
    r"^(?:hang up(?: now)?(?: the (?:call|phone|drop[- ]?in))?"
    r"|end (?:the )?(?:call|drop[- ]?in)(?: now)?"
    r"|stop (?:the )?(?:call|drop[- ]?in)"
    r"|leave (?:the )?(?:call|drop[- ]?in)"
    r"|cancel (?:the )?(?:call|drop[- ]?in))"
    r"(?: please)?\Z"
)
_END_WEAK_RE = re.compile(r"^(?:end it|disconnect|that's enough|cancel)(?: please)?\Z")


def end_call_kind(transcript: str) -> str | None:
    """Which way ``transcript`` (already lowercased by the router's
    ``normalize_transcript``) asks to end a live drop-in — ``END_STOP``,
    ``END_EXPLICIT`` or ``END_WEAK`` (see above) — or None. Punctuation
    and a leading "okay" / "please" don't count: "Stop.", "okay, hang up
    please"."""
    t = re.sub(r"[.!?,;:]+", " ", (transcript or "").lower())
    t = " ".join(t.split())
    for lead in ("okay ", "ok ", "please ", "hey ", "um ", "uh "):
        if t.startswith(lead):
            t = t[len(lead):]
    if _END_EXPLICIT_RE.match(t):
        return END_EXPLICIT
    if _END_STOP_RE.match(t):
        return END_STOP
    if _END_WEAK_RE.match(t):
        return END_WEAK
    return None


def end_call_phrase(transcript: str) -> bool:
    """Whether ``transcript`` is any of :func:`end_call_kind`'s phrases."""
    return end_call_kind(transcript) is not None


def room_in_call(app: Any, room_id: str | None) -> bool:
    """Whether ``room_id`` is in a live drop-in right now
    (``app.state.active_dropins``, kept by the streaming layer)."""
    if app is None or not room_id:
        return False
    active = getattr(getattr(app, "state", None), "active_dropins", None) or {}
    return room_id in active


def starts_live_audio(response: Any) -> bool:
    """Whether this reply hands the room's speaker or microphone to
    something else the moment it has been said: a drop-in being opened,
    accepted or ended (``dropin_action``), or an announcement going out to
    other rooms (``announce_to_rooms``). Such a turn never asks anything
    back ("By the way, was that you, X?") and never opens a follow-up
    listen: the follow-up capture and the call (or the announcement) would
    fight over the same microphone and speaker."""
    if response is None:
        return False
    return bool(getattr(response, "dropin_action", None)) or bool(
        getattr(response, "announce_to_rooms", None)
    )


# ─── A room being asked "Should I let them in?" ─────────────────────────
#
# Ring mode, confirm mode and a room's "Ask first" park a yes/no question in
# the asked room (``ring_target_for_dropin``). The ask lives here too, keyed
# by the asked room, so it can END: the caller gives up after
# ``dropin_ring_timeout_sec`` (a phone, a room, the dashboard alike), a "no"
# ends it at once, and a "yes" that comes after either is refused ("That
# call has ended.") instead of opening two microphones nobody is waiting on.
# Memory only; one ask per asked room (a newer one replaces it).

ASK_ACCEPTED, ASK_DECLINED, ASK_EXPIRED = "accepted", "declined", "expired"
ASK_CANCELLED = "cancelled"   # the asking room hung up
ASK_UNLOGGED = "unlogged"     # said yes, but the call log couldn't be written


def _asks(app: Any) -> dict[str, dict[str, Any]]:
    state = app.state
    asks = getattr(state, "dropin_asks", None)
    if not isinstance(asks, dict):
        asks = {}
        state.dropin_asks = asks
    return asks


def note_ask(
    app: Any, target_room: str, initiator_room: str, caller: Any = None,
    voice_from: str | None = None,
) -> str:
    """Record that ``target_room`` is being asked about a call from
    ``initiator_room``; returns the ask's id (parked with the question).
    ``caller`` is the calling phone's own session, when the caller is a
    phone: a "yes" connects only that object (R8-CALLS-1).

    ``voice_from``: the kids' room someone asked from by voice
    (``kids_room.pairing_refusal``). It is the initiator when the child's
    ask is first put to another room, and the asked room when that room's
    "yes" is checked back with the child. Stored with the ask itself, so it
    can't land on a different one."""
    ask_id = secrets.token_hex(8)
    _asks(app)[target_room] = {"id": ask_id, "initiator": initiator_room, "at": time.monotonic(),
                               "outcome": None, "caller": caller, "voice_from": voice_from}
    return ask_id


def ask_for(app: Any, target_room: str) -> dict[str, Any] | None:
    if app is None:
        return None
    return _asks(app).get(target_room)


#: Extra seconds a drop-in ask stays answerable beyond the ring timeout:
#: the prompt may wait for another announcement and takes time to speak, and
#: the caller's ring clock starts only after it is spoken.
DROPIN_ASK_PROMPT_ALLOWANCE_SEC = 20.0


def ask_open(app: Any, target_room: str, ask_id: Any, timeout: float, now: float | None = None) -> bool:
    """Whether the ask ``ask_id`` in ``target_room`` may still be answered:
    it is the room's current one, nobody answered it, and it isn't older
    than ``timeout`` seconds."""
    ask = ask_for(app, target_room)
    if ask is None or not ask_id or ask.get("id") != ask_id or ask.get("outcome") is not None:
        return False
    now = time.monotonic() if now is None else now
    return now - float(ask.get("at", 0.0)) <= timeout


def settle_ask(app: Any, target_room: str, ask_id: Any, outcome: str) -> bool:
    """End the ask with ``outcome`` (accepted, declined, expired), once.
    False when it was already settled or replaced."""
    ask = ask_for(app, target_room)
    if ask is None or ask.get("id") != ask_id or ask.get("outcome") is not None:
        return False
    ask["outcome"] = outcome
    return True


def cancel_asks(app: Any, initiator_room: str, timeout: float) -> list[str]:
    """``initiator_room`` hung up: every ask it has ringing (or said yes to
    and not yet opened, ``done``) is cancelled. So is the second question
    put to a child's own room (``voice_from``): there the child's hang-up
    reads as a "no", so the room that said yes hears it didn't answer.
    Returns the asked rooms."""
    now = time.monotonic()
    stopped: list[str] = []
    for target, ask in _asks(app).items():
        childs_own = target == initiator_room and ask.get("voice_from") == initiator_room
        if (ask.get("initiator") != initiator_room and not childs_own) or now - float(ask.get("at", 0.0)) > timeout:
            continue
        if ask.get("outcome") is None or (ask.get("outcome") == ASK_ACCEPTED and not ask.get("done")):
            ask["outcome"] = ASK_DECLINED if childs_own else ASK_CANCELLED
            stopped.append(target)
    return stopped


# ─── Hang-ups while a call is still opening ──────────────────────────────
#
# Between "drop in on X" and the pairing there is no call and no ask to
# cancel, so a "hang up" has nothing to find. It is counted per room
# instead, and whoever is opening a call asks whether the count moved.


def _hang_ups(app: Any) -> dict[str, int]:
    state = app.state
    counts = getattr(state, "dropin_hang_ups", None)
    if not isinstance(counts, dict):
        counts = state.dropin_hang_ups = {}
    return counts


def note_hang_up(app: Any, room_id: str | None) -> None:
    """Someone hung up in (or for) ``room_id``, whether or not it was in a
    call yet."""
    if app is None or not room_id:
        return
    counts = _hang_ups(app)
    counts[room_id] = counts.get(room_id, 0) + 1


def hang_up_counts(app: Any, *rooms: str | None) -> dict[str, int]:
    """A mark to hand to :func:`hung_up_since`, taken before any await."""
    counts = _hang_ups(app)
    return {r: counts.get(r, 0) for r in rooms if r}


def hung_up_since(app: Any, mark: dict[str, int]) -> bool:
    """Whether any of ``mark``'s rooms was hung up on since it was taken."""
    counts = _hang_ups(app)
    return any(counts.get(r, 0) != n for r, n in mark.items())


#: A call whose log row can't be written doesn't open: the code, and the
#: sentence a person hears or reads.
LOG_UNAVAILABLE = "log_unavailable"
LOG_UNAVAILABLE_WORDS = "The call didn't connect, because it couldn't be saved in the call log."


def pretty_room(room_id: str) -> str:
    """Spoken form of a room_id — ``living_room`` → ``living room``,
    ``dining-room`` → ``dining room``."""
    return room_id.replace("_", " ").replace("-", " ")


def room_may_reach_other_rooms(app: Any, room_id: str | None) -> bool:
    """May this room's live satellite reach ANOTHER room — start a drop-in
    there, or announce into it (CORE-11)?

    False only for a socket the core accepted with no pairing token
    (``StreamSession.token_authenticated`` is False): lenient pairing's
    case 5, or the lenient fallback when the pairing check could not run.
    Such a room is any LAN device that named itself, so it may use its own
    room and nothing else, the rule timer delivery already applies to
    house-wide fires. A room with no live session (nothing is speaking
    from it) and a stand-in without the attribute are not this check's
    business: the feasibility checks refuse what has to be refused there.
    """
    sessions = getattr(getattr(app, "state", None), "active_sessions", None) or {}
    sess = sessions.get(room_id or "")
    return getattr(sess, "token_authenticated", True) is not False


# ─── Echo cancelling ─────────────────────────────────────────────────────
#
# ``satellite_full_duplex`` is kept per SATELLITE (a room may hold several,
# and a satellite's id need not be its room's). What counts is always the
# satellite whose microphone the call would open. Phone legs have no
# satellite; they are entered under their own "phone-…" id.


def satellite_cancels_echo(state: Any, session: Any, room_id: str) -> bool:
    """Whether the satellite behind ``session`` cancels echo. ``room_id``
    stands in only for a session that names no satellite (every device from
    before 1.5.0 has its room's id)."""
    sid = getattr(session, "satellite_id", None) or room_id
    return bool(state.satellite_full_duplex.get(sid, False))


def room_cancels_echo(state: Any, room_id: str) -> bool:
    """The same for the room's speaker, the satellite a call INTO the room
    opens. False for a room with no live speaker."""
    speaker = state.active_sessions.get(room_id)
    return speaker is not None and satellite_cancels_echo(state, speaker, room_id)


def side_cancels_echo(state: Any, side: Any) -> bool:
    """One end of a call about to open. A phone's leg cancels echo by
    construction (its voice-call audio path); anything else by its
    satellite's own flag."""
    if getattr(side, "satellite_id", None) is None and is_phone_room(side.room_id):
        return True
    return satellite_cancels_echo(state, side, side.room_id)


def call_holders(app: Any) -> dict[str, Any]:
    """room id -> the session holding that room's one live call, kept by the
    bridge beside ``active_dropins``: it still finds a session that has left
    the live registries while paired."""
    holders = getattr(app.state, "dropin_sessions", None)
    if not isinstance(holders, dict):
        holders = app.state.dropin_sessions = {}
    return holders


def call_holder(app: Any, room_id: str) -> Any | None:
    """The room's session that is in a call, or None. In a room of several
    the call is held by the satellite that asked or answered, which needn't
    be the room's speaker."""
    held = call_holders(app).get(room_id)
    if getattr(held, "dropin_peer", None) is not None:
        return held
    speaker = app.state.active_sessions.get(room_id)
    live = (getattr(app.state, "active_satellites", None) or {}).values()
    for sess in (speaker, *(s for s in list(live) if getattr(s, "room_id", None) == room_id)):
        if getattr(sess, "dropin_peer", None) is not None:
            return sess
    return None


def dropin_feasibility(
    app: Any, initiator_room: str, target_room: str, *, initiator_satellite: str | None = None,
) -> str:
    """Can ``initiator_room`` open a live drop-in on ``target_room`` *now*?

    Reads the live registries the streaming layer maintains on ``app.state``:
      * ``active_sessions``       — which rooms have a connected Pi.
      * ``satellite_full_duplex`` — which satellites have on-chip AEC
        (XVF3800).
      * ``active_dropins``        — which rooms are already mid-call.

    ``initiator_satellite``: the satellite that asked, when a room's voice
    did; its microphone is the one that opens. Without it, the room's speaker.

    Returns ``OK`` or one of: ``same_room``, ``initiator_offline``,
    ``target_offline``, ``initiator_no_aec``, ``target_no_aec``,
    ``initiator_busy``, ``target_busy``. The target being an *unknown* room
    (vs. a known-but-disconnected one) is resolved upstream by the handler's
    room matcher, so it isn't a code here.
    """
    if initiator_room == target_room:
        return "same_room"

    state = app.state
    sessions = state.active_sessions
    active = state.active_dropins

    if initiator_room not in sessions:
        return "initiator_offline"
    if target_room not in sessions:
        return "target_offline"
    # Both ends must capture-while-playing without howling. No AEC → refuse
    # (no half-duplex fallback — drop-in is XVF3800-only by decision).
    if initiator_satellite:
        initiator_ok = bool(state.satellite_full_duplex.get(initiator_satellite, False))
    else:
        initiator_ok = room_cancels_echo(state, initiator_room)
    if not initiator_ok:
        return "initiator_no_aec"
    if not room_cancels_echo(state, target_room):
        return "target_no_aec"
    # A room ringing a person (1.6.0 calls, domovoi/calls.py) is busy too.
    ringing = getattr(state, "calls_ringing", None) or {}
    from domovoi import mic_state

    # A muted microphone is never opened: the asking satellite's own, or with
    # none named, every one of the initiating room's.
    speaker = sessions.get(initiator_room)
    if initiator_satellite:
        asker = (getattr(state, "active_satellites", None) or {}).get(initiator_satellite, speaker)
        if mic_state.is_muted(asker):
            return "initiator_muted"
    elif mic_state.refusal(app, initiator_room) is not None:
        return "initiator_muted"
    if mic_state.refusal(app, target_room) is not None:
        return mic_state.CODE
    if initiator_room in active or initiator_room in ringing:
        return "initiator_busy"
    if target_room in active or target_room in ringing:
        return "target_busy"
    return OK
