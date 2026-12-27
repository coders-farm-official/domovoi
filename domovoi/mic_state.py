"""What the house knows about each satellite's Mute, and what follows.

A muted microphone is never opened for someone else: a drop-in or a
listen-in to it is refused, one already on ends, and a call a person placed
or answered stays up but is told (owner decision 2026-12-27).

What tells the house: a device that declared ``mic_state`` says so itself,
with that frame, and nothing else changes what is known of it; before the
first one after ``ready`` a call to it waits a moment (:func:`settled`).
For the others, in order of speed: a ``capture_cancel`` / ``quiet_end`` with
reason ``"muted"``, and the health sample (``muted``, else ``mic_expected``;
up to a minute late), with a wake word heard from the device saying it is
open. A hardware mute button can't be known. The last known state is kept per
device (across reconnects, and read back from the health table after a
restart): unknown is the only thing treated as open.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

log = logging.getLogger(__name__)

#: The satellite ability (and ``ready.features`` name) of the frame.
ABILITY = "mic_state"
#: The refusal code a caller's device is given.
CODE = "target_muted"

ONE = "That room's microphone is muted."
ALL = "The microphones in that room are muted."
ONLY = "The only microphone in that room that can take a call is muted."

#: What a health sample repeats unchanged when a room phone resends its last
#: one for a battery change (released apps): all else moves every minute.
_REPLAY_CHANGES = ("seq", "ts", "battery", "soc_temp_c")
#: Call audio frames: 20 ms at 16 kHz. Said at speaking speed, or a link that
#: keeps only the newest (calls from away) loses all but the end.
_FRAME_BYTES = 640
_FRAME_SEC = 0.02
#: How long after ``ready`` a call waits for a ``mic_state`` device's first
#: word of its Mute. It sends it at once; this bounds one that doesn't.
REPORT_WAIT_SEC = 2.0
#: A person on a call is told aloud at most this often.
_SAID_EVERY_SEC = 5.0
#: The telling in flight (kept so none is collected).
_TELLING: set[asyncio.Task] = set()


def _states(app: Any) -> dict[str, bool]:
    states = getattr(app.state, "mic_muted", None)
    if not isinstance(states, dict):
        states = {}
        app.state.mic_muted = states
    return states


def is_muted(session: Any) -> bool:
    """A satellite session known to be muted. A phone's call leg never is."""
    sid = getattr(session, "satellite_id", None)
    app = getattr(getattr(session, "ws", None), "app", None)
    if sid is None or app is None:
        return False
    return _states(app).get(sid) is True


def _devices(app: Any, room_id: str) -> list[Any]:
    """The room's live devices, its speaker first."""
    speaker = (getattr(app.state, "active_sessions", None) or {}).get(room_id)
    live = (getattr(app.state, "active_satellites", None) or {}).values()
    out = [speaker] if speaker is not None else []
    out += [s for s in list(live) if s is not speaker and getattr(s, "room_id", None) == room_id]
    return out


def _open_device(app: Any, room_id: str) -> Any | None:
    from domovoi.dropin_common import side_cancels_echo

    for sess in _devices(app, room_id):
        if (getattr(sess, "mic_enabled", True) and not is_muted(sess)
                and side_cancels_echo(app.state, sess)):
            return sess
    return None


def target_for(app: Any, room_id: str | None) -> Any | None:
    """The session a call to ``room_id`` opens: the room's speaker, or when
    that is muted, another device of the room that isn't and cancels echo."""
    speaker = (getattr(app.state, "active_sessions", None) or {}).get(room_id)
    if speaker is None or not is_muted(speaker):
        return speaker
    return _open_device(app, room_id or "") or speaker


def refusal(app: Any, room_id: str | None, *, name: str | None = None) -> str | None:
    """Why no microphone of ``room_id`` may be opened, in words; None when
    one may (or the reason isn't mute). ``name``: the room's name, where
    "that room" would be read as another one (the asking room's refusal)."""
    devices = _devices(app, room_id or "")
    muted = [s for s in devices if is_muted(s)]
    if not muted or _open_device(app, room_id or "") is not None:
        return None
    words = ONE if len(devices) == 1 else ALL if len(muted) == len(devices) else ONLY
    return words if name is None else in_room(words, name)


def in_room(words: str, name: str) -> str:
    """``words`` naming the room."""
    return words.replace("That room's", f"The {name}'s").replace("that room", f"the {name}")


def _says_muted(sample: dict[str, Any]) -> bool | None:
    """What a health sample says of Mute, None when nothing. ``muted`` where
    the device sends it: a microphone that isn't capturing yet isn't muted.
    Older software and the room apps send only ``mic_expected``."""
    muted = sample.get("muted")
    if isinstance(muted, bool):
        return muted
    expected = sample.get("mic_expected")
    return not expected if isinstance(expected, bool) else None


async def recall(session: Any) -> None:
    """A device connected and nothing is known of it (the server restarted):
    its last stored health sample says whether it was muted."""
    states = _states(session.ws.app)
    sid = session.satellite_id
    if sid in states:
        return
    try:
        from domovoi.db.repositories import SatelliteHealthRepository
        from domovoi.db.session import session_scope

        async with session_scope() as s:
            row = await SatelliteHealthRepository(s).latest(sid)
    except Exception as e:  # noqa: BLE001 — unknown, then
        log.debug("mic state: %s's last health sample unreadable (%s)", sid, type(e).__name__)
        return
    if row is not None and _says_muted(row.get("sample") or {}) is True:
        states.setdefault(sid, True)


async def from_health(session: Any, sample: dict[str, Any]) -> None:
    """The health sample's word on Mute, for a device that has no quicker
    one. A resent copy of the last one (a phone's battery report) says
    nothing new, and may be older than what is already known."""
    muted = _says_muted(sample)
    abilities = getattr(session, "abilities", None)
    if (muted is None or not getattr(session, "mic_enabled", True)
            or (abilities is not None and abilities.allows(ABILITY))):
        return
    rest = {k: v for k, v in sample.items() if k not in _REPLAY_CHANGES}
    # Kept per device, not per connection: a copy resent just after a
    # reconnect is still a copy.
    all_seen = getattr(session.ws.app.state, "mic_health_seen", None)
    if not isinstance(all_seen, dict):
        all_seen = session.ws.app.state.mic_health_seen = {}
    seen = all_seen.get(session.satellite_id)
    all_seen[session.satellite_id] = rest
    if rest != seen:
        await heard(session, muted)


def declares(session: Any) -> bool:
    abilities = getattr(session, "abilities", None)
    return abilities is not None and abilities.allows(ABILITY)


def expect_report(session: Any) -> None:
    """A device that will say its Mute is about to be registered, or sent
    ``ready``: until it has said, the house doesn't know it. The second call
    starts the wait afresh, from ``ready``."""
    if declares(session):
        event = getattr(session, "_mic_report", None)
        if event is None or event.is_set():
            session._mic_report = asyncio.Event()
        session._mic_report_by = time.monotonic() + REPORT_WAIT_SEC


def reported(session: Any) -> None:
    """Its ``mic_state`` came."""
    event = getattr(session, "_mic_report", None)
    if event is not None:
        event.set()


async def settled(*sessions: Any) -> None:
    """Before a microphone is opened: wait out, briefly, a device that has
    just connected and not yet said whether it is muted. One that never says
    is then taken as last known, and the log says so."""
    for session in sessions:
        event = getattr(session, "_mic_report", None)
        if event is None or event.is_set():
            continue
        # The deadline moves once, when ``ready`` goes: read each time.
        while not event.is_set() and (left := session._mic_report_by - time.monotonic()) > 0:
            try:
                await asyncio.wait_for(event.wait(), left)
            except asyncio.TimeoutError:
                pass
        if event.is_set():
            continue
        event.set()  # said once; later calls don't wait
        log.warning("mic state: %s declared mic_state and hasn't said; going on what was last known",
                    session.satellite_id)


async def woke(session: Any) -> None:
    """A wake word or a button press from the device: its microphone is
    open. Not from one that sends ``mic_state``: such a frame may have been
    on its way when Mute was pressed, and the device says so itself."""
    abilities = getattr(session, "abilities", None)
    if abilities is None or not abilities.allows(ABILITY):
        await heard(session, False)


async def heard(session: Any, muted: bool) -> None:
    """What a device (or its wake word) says its microphone is now."""
    states = _states(session.ws.app)
    sid = session.satellite_id
    was = states.get(sid) is True
    states[sid] = muted
    if muted == was:
        return
    log.info("mic state: %s is %s", sid, "muted" if muted else "open")
    if getattr(session, "dropin_peer", None) is not None:
        await _in_call(session, muted)


async def _in_call(session: Any, muted: bool) -> None:
    """A device in a call was muted or unmuted. Telling anyone runs apart,
    so the device's own frames (its unmute, "hang up") are not held up."""
    peer = session.dropin_peer
    if getattr(peer, "person_call", False) is True:
        # A call a person placed or answered: it goes on, and they are told.
        await _tell_phone(session, peer, muted)
        return
    if not muted:
        return
    room = session.room_id
    if getattr(peer, "kids_listen", False) is True:
        # A frame released apps already show in the house's own words.
        await peer._safe_send_text({"type": "listen_stopped", "code": CODE, "detail": ONE})
        await session._end_dropin(ended_by=room, reason=CODE)
        return
    await session._end_dropin(ended_by=room, reason=CODE)
    say = getattr(peer, "say_call_line", None)
    if say is not None:
        label = str(room or "other room").replace("_", " ")
        _later(say(f"The {label}'s microphone was muted, so the call ended."))


def _later(coro: Any) -> None:
    async def run() -> None:
        try:
            await coro
        except Exception as e:  # noqa: BLE001 — a line somebody didn't hear
            log.debug("mic state: nobody was told aloud (%s)", type(e).__name__)

    task = asyncio.create_task(run())
    _TELLING.add(task)
    task.add_done_callback(_TELLING.discard)


async def _tell_phone(session: Any, phone: Any, muted: bool) -> None:
    """Tell the person on the phone: a frame for apps that read it, and said
    aloud into the call for those that don't."""
    label = str(session.room_id or "room").replace("_", " ")
    text = f"The {label} muted its microphone." if muted else ""
    await phone._safe_send_text({"type": "peer_mic", "muted": muted, "detail": text})
    now = time.monotonic()
    if not muted or now - getattr(phone, "_mute_said_at", -_SAID_EVERY_SEC) < _SAID_EVERY_SEC:
        return
    phone._mute_said_at = now
    _later(_say_into_call(session, phone, text))


async def _say_into_call(session: Any, phone: Any, text: str) -> None:
    from domovoi.streaming import spoken_call_audio

    audio = await spoken_call_audio(session, text)
    loop = asyncio.get_running_loop()
    began = loop.time()
    for n, i in enumerate(range(0, len(audio), _FRAME_BYTES)):
        if session.dropin_peer is not phone:
            return
        await phone.ws.send_bytes(audio[i:i + _FRAME_BYTES].ljust(_FRAME_BYTES, b"\0"))
        # Against the clock, so a late wake-up doesn't add up into gaps.
        await asyncio.sleep(max(0.0, began + (n + 1) * _FRAME_SEC - loop.time()))
