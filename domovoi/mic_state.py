"""What the house knows about each satellite's Mute, and what follows.

A muted microphone is never opened for someone else: a drop-in or a
listen-in to it is refused, one already on ends, and a call a person placed
or answered stays up but is told (owner decision 2026-12-27).

What tells the house, in order of speed: the ``mic_state`` frame (a device
that declared ``mic_state``), a ``capture_cancel`` / ``quiet_end`` with
reason ``"muted"``, and the health sample's ``mic_expected`` (1.6.x devices,
up to a minute late). A wake word heard from a device says it is open. A
hardware mute button can't be known. The last known state is kept per device
(across reconnects, and read back from the health table after a restart):
unknown is the only thing treated as open.
"""

from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger(__name__)

#: The satellite ability (and ``ready.features`` name) of the frame.
ABILITY = "mic_state"
#: The refusal code a caller's device is given.
CODE = "target_muted"

ONE = "That room's microphone is muted."
ALL = "The microphones in that room are muted."
ONLY = "The only microphone in that room that can take a call is muted."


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
        if not is_muted(sess) and side_cancels_echo(app.state, sess):
            return sess
    return None


def target_for(app: Any, room_id: str | None) -> Any | None:
    """The session a call to ``room_id`` opens: the room's speaker, or when
    that is muted, another device of the room that isn't and cancels echo."""
    speaker = (getattr(app.state, "active_sessions", None) or {}).get(room_id)
    if speaker is None or not is_muted(speaker):
        return speaker
    return _open_device(app, room_id or "") or speaker


def refusal(app: Any, room_id: str | None) -> str | None:
    """Why no microphone of ``room_id`` may be opened, in words; None when
    one may (or the reason isn't mute)."""
    devices = _devices(app, room_id or "")
    muted = [s for s in devices if is_muted(s)]
    if not muted or _open_device(app, room_id or "") is not None:
        return None
    if len(devices) == 1:
        return ONE
    return ALL if len(muted) == len(devices) else ONLY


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
    if row is not None and (row.get("sample") or {}).get("mic_expected") is False:
        states.setdefault(sid, True)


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
    """A device in a call was muted or unmuted."""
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
        try:
            await say(f"The {label}'s microphone was muted, so the call ended.")
        except Exception as e:  # noqa: BLE001 — a line the room didn't hear
            log.debug("mic state: the other room wasn't told (%s)", type(e).__name__)


async def _tell_phone(session: Any, phone: Any, muted: bool) -> None:
    """Tell the person on the phone: a frame for apps that read it, and said
    aloud into the call for those that don't."""
    label = str(session.room_id or "room").replace("_", " ")
    text = f"The {label} muted its microphone." if muted else ""
    await phone._safe_send_text({"type": "peer_mic", "muted": muted, "detail": text})
    if not muted:
        return
    try:
        from domovoi.streaming import spoken_call_audio

        audio = await spoken_call_audio(session, text)
        if audio and session.dropin_peer is phone:
            await phone.ws.send_bytes(audio)
    except Exception as e:  # noqa: BLE001 — the frame went
        log.debug("mic state: the phone wasn't told aloud (%s)", type(e).__name__)
