"""Why a satellite's links look the way they do (the room drawer's two
lines): when its voice socket last closed, and whether its music plays in
step with the room.

Everything here is in the core's memory, lost at a restart. The words are
fixed sentences chosen from codes: nothing a device sent is ever shown.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any

log = logging.getLogger(__name__)

#: How long a satellite's `ready` waits for its room's music player to be
#: set up. The set-up carries on after it; `ready` must not hang on Docker.
PLAYER_SETUP_WAIT_S = 30.0

# Set-ups still running after their wait, held until they finish.
_late_setups: set[asyncio.Future] = set()

#: WebSocket close codes, in words.
_CLOSE_WORDS = {
    1000: "the satellite closed the connection",
    1001: "the satellite went away (restarting or shutting down)",
    1006: "the connection dropped without a goodbye (usually Wi-Fi or power)",
    1011: "the connection stopped answering",
    1012: "the house restarted",
}

#: /v1/room-audio refusals (RoomAudioSession), in words.
_AUDIO_REFUSALS = {
    "pairing_rejected": "the house turned down its pairing",
    "proto_unsupported": "its software and the house's don't match",
    "not_in_room": "the house doesn't have it in a room yet",
    "bad_hello": "the house couldn't read what it sent",
}


async def bounded_player_setup(ensure_room: Any, room_id: str,
                               wait_s: float | None = None) -> None:
    """``ensure_room(room_id)``, waited for only so long: a `docker run` that
    hangs used to hold back `ready`, and the satellite stayed deaf."""
    wait_s = PLAYER_SETUP_WAIT_S if wait_s is None else wait_s
    task = asyncio.ensure_future(ensure_room(room_id))
    done, _ = await asyncio.wait({task}, timeout=wait_s)
    if done:
        task.result()
        return

    def _late(t: asyncio.Future) -> None:
        _late_setups.discard(t)
        if not t.cancelled() and t.exception() is not None:
            log.warning("MPD provisioning failed for room=%s (music will be "
                        "unavailable): %s", room_id, t.exception())

    _late_setups.add(task)
    task.add_done_callback(_late)
    log.warning("MPD provisioning for room=%s is taking over %.0fs: connecting the "
                "satellite without waiting for it", room_id, wait_s)


def note_close(app: Any, satellite_id: str, code: int | None, *, replaced: bool = False) -> None:
    """Keep when and why this satellite's voice socket last closed."""
    store = getattr(app.state, "satellite_last_close", None)
    if store is None:
        store = app.state.satellite_last_close = {}
    if replaced:
        why = "it connected again, replacing this connection"
    else:
        why = _CLOSE_WORDS.get(code, "the connection closed")
    store[satellite_id] = {
        "at": datetime.now(timezone.utc).isoformat(),
        "code": code if isinstance(code, int) else None,
        "label": why,
    }
    log.info("ws %s closed (code %s): %s", satellite_id, code, why)


def last_close(app: Any, satellite_id: str) -> dict[str, Any] | None:
    return (getattr(app.state, "satellite_last_close", None) or {}).get(satellite_id)


def music_path(app: Any, live: Any, satellite_id: str, room_id: str) -> dict[str, Any] | None:
    """How a connected satellite gets its room's music
    (domovoi/room_sound.py): ``{path, label}`` with ``path`` ``synced`` (in
    step with the room), ``own_player`` (its own stream player) or ``none``
    (other speakers play in step and this one can't). None when offline."""
    if live is None:
        return None
    from domovoi import room_sound

    speakers = room_sound.synced_speakers(app, room_id)
    if satellite_id in speakers:
        return {"path": "synced", "label": "plays in step with the room"}
    if not room_sound.plays_room_audio(live):
        why = "its software can't play in step"
    else:
        pl = room_sound.playout(app)
        reason, host = (getattr(pl, "refused", None) or {}).get(satellite_id, (None, None))
        here = getattr(getattr(getattr(live, "ws", None), "client", None), "host", None)
        if host != here:
            reason = None  # someone else's knock under this name
        why = _AUDIO_REFUSALS.get(reason, "its in-step sound connection isn't open")
    if speakers:
        return {"path": "none",
                "label": f"not getting the room's music: {why}"}
    return {"path": "own_player",
            "label": f"plays on its own, and can lag a few seconds behind: {why}"}
