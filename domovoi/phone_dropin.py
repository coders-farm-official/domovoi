"""Phone drop-in endpoint — a thin, drop-in-only peer for the intercom bridge.

The Pi↔Pi drop-in bridge in ``streaming.py`` is peer-symmetric: during a
call each ``StreamSession`` only touches its peer's ``ws`` (send_bytes /
send_text), ``room_id``, and the ``dropin_*`` bookkeeping attributes. That
means the "other end" doesn't have to be a full satellite — anything that
provides that attribute surface can join a call.

``PhoneDropinSession`` is exactly that: a duck-typed peer for the Android
app (or any future phone client). It deliberately does NOT register in
``app.state.active_sessions`` — a phone is not a satellite. It must not
evict a room's Pi (`/v1/stream` registration is last-writer-wins), must
not get wake-word/TTS routing, and must not provision an MPD container.
The only registry it touches is ``satellite_full_duplex`` (phones have
hardware AEC via the voice-communication audio path, which is the entire
meaning of that flag), so the Pi client's own full-duplex re-check passes.

Wire protocol (WebSocket ``/v1/dropin/{room_id}?phone_id=...``):

  client→server
    binary                 16 kHz mono int16 PCM mic frames, relayed
                           verbatim to the target room's Pi.
    text  dropin_end       {"type":"dropin_end"} — hang up.

  server→client
    text  dropin_ringing   {"type":"dropin_ringing","peer_room":...,
                           "peer_label":...} — ring mode only: the room
                           has been asked and has not answered yet. No
                           audio flows in either direction until it does.
    text  dropin_start     {"type":"dropin_start","peer_room":...,
                           "peer_label":...,"audio_sample_rate":16000,
                           "full_duplex":true} — call is live.
    binary                 16 kHz mono int16 PCM: the connected/disconnected
                           chimes and the room's relayed mic audio.
    text  dropin_end       {"type":"dropin_end","reason":...} — call over
                           (either side hung up, silence timeout, failure,
                           or "no_answer" when a rung room never replied).
    text  error            {"type":"error","code":...} — refused before
                           start; code is a feasibility reason
                           ("target_offline", "target_no_aec",
                           "target_busy", "initiator_busy", "disabled")
                           or "unauthorized" (see below).

AUTHENTICATION. The upgrade carries a room's live microphone, so it is on
the DEVICE TIER and the core checks it before this module is reached
(``domovoi/main.py``): the caller presents the household device token as
the ``X-Device-Token`` header, or as ``?token=`` when it is a browser and
cannot set headers, or an admin ``Authorization: Bearer``. A caller with
none of those gets ``{"type":"error","code":"unauthorized"}`` and a 1008
close, and no ``PhoneDropinSession`` is ever constructed — so a refusal
leaves ``active_dropins`` untouched and the room is never disturbed.

CONSENT. With ``dropin_accept_mode='ring'`` the room is asked before
anything opens: this session parks itself in ``app.state.pending_dropins``,
rings the target, and waits (``dropin_ring_timeout_sec``) for someone
there to say yes to their own satellite. Under ``auto`` (the default) and
``confirm`` a phone call still opens immediately, as it always has.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from domovoi.config import settings
from domovoi.dropin_common import OK

log = logging.getLogger(__name__)


def phone_dropin_feasibility(app: Any, phone_id: str, target_room: str) -> str:
    """Can a phone open a live drop-in on ``target_room`` right now?

    The phone-side variant of ``dropin_common.dropin_feasibility`` — the
    initiator isn't a satellite, so the initiator-side session/AEC checks
    don't apply (the phone asserts AEC by construction; its session is
    being created by this very handshake).
    """
    if not getattr(settings, "dropin_enabled", True):
        return "disabled"
    state = app.state
    if target_room not in state.active_sessions:
        return "target_offline"
    if not state.satellite_full_duplex.get(target_room, False):
        return "target_no_aec"
    if target_room in state.active_dropins or target_room in (getattr(state, "calls_ringing", None) or {}):
        return "target_busy"
    if phone_id in state.active_dropins:
        return "initiator_busy"
    return OK


class PhoneDropinSession:
    """One phone call: joins the existing bridge as the duck-typed peer of
    the target room's ``StreamSession``, relays the phone's mic frames to
    the Pi, and lets the shared ``_begin_dropin`` / ``_end_dropin``
    machinery own pairing, chimes, music suppression on the Pi, the
    silence watchdog, and the ``dropin_calls`` audit row."""

    def __init__(
        self, ws: Any, *, phone_id: str, target_room: str, caller_label: str | None = None,
        call_log_fields: dict[str, Any] | None = None,
    ) -> None:
        self.ws = ws
        # Who is calling, as the phone's device key and claim say (1.6.0):
        # a rung room hears "Sam is calling from a phone", and the call log
        # row names the phone and its person (``call_log_fields``, read by
        # ``StreamSession._begin_dropin``). None: an unkeyed phone.
        self.caller_label = caller_label
        self.call_log_fields = call_log_fields
        # The bridge and ``active_dropins`` key peers by room_id; the phone's
        # "room" is its client identity (e.g. "phone-a3f2").
        self.room_id = phone_id
        self.target_room = target_room
        # Peer surface StreamSession's drop-in code touches:
        self.dropin_peer: Any = None
        self.dropin_call_id: int | None = None
        self._dropin_last_audio: float = 0.0
        self._dropin_silence_task: asyncio.Task[None] | None = None

    # StreamSession._suppress_music_for/_restore_music_for call this on the
    # peer when its room has resumable music — a phone never does, but keep
    # the method so the surface is complete.
    async def _safe_send_text(self, payload: dict[str, Any]) -> None:
        try:
            await self.ws.send_text(json.dumps(payload))
        except Exception as e:  # noqa: BLE001 — peer may be gone; best-effort
            log.debug("phone dropin %s: send failed: %s", self.room_id, e)

    # The Pi side calls peer._end_dropin from its disconnect/relay-failure
    # paths symmetrically; delegate to whichever real StreamSession we're
    # paired with (its _end_dropin is idempotent under dropin_lock).
    async def _end_dropin(self, *, ended_by: str, status: str = "ended") -> None:
        peer = self.dropin_peer
        if peer is not None:
            await peer._end_dropin(ended_by=ended_by, status=status)

    async def _begin_dropin(self, peer: Any) -> None:
        """Pair this phone with ``peer``'s room for a live call.

        A phone is a duck-typed peer, not a session that can drive
        pairing, so the room's ``StreamSession`` does the work and this
        only corrects the initiator flags afterwards — the phone placed
        the call, whatever order the pairing ran in. Present so a ringing
        room's accept turn can pair with a phone exactly as it would with
        another room (``_handle_dropin_action``).
        """
        await peer._begin_dropin(self)
        if self.dropin_peer is not peer:
            return
        active = self.ws.app.state.active_dropins
        if self.room_id in active and peer.room_id in active:
            active[self.room_id]["initiator"] = True
            active[peer.room_id]["initiator"] = False

    async def _await_accept(self, timeout: float) -> bool:
        """Wait for a rung room to say yes — i.e. for its accept turn to
        pair us. Polls rather than waiting on an event because the
        pairing is done by another task through the shared
        ``_begin_dropin`` path, which knows nothing about phones."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            if self.dropin_peer is not None:
                return True
            await asyncio.sleep(0.1)
        return False

    async def run(self) -> None:
        await self.ws.accept()
        app = self.ws.app

        code = phone_dropin_feasibility(app, self.room_id, self.target_room)
        if code != OK:
            await self._safe_send_text({"type": "error", "code": code})
            await self._close()
            return

        target = app.state.active_sessions[self.target_room]

        # Assert the phone's AEC capability for the duration of the call so
        # _begin_dropin's full_duplex fan-out (and the Pi client's own
        # defense-in-depth re-check) sees both ends as echo-cancelling.
        app.state.satellite_full_duplex[self.room_id] = True
        from domovoi import calls_store

        try:
            # Ring mode rings; so does a room whose "Ask first for calls
            # from away and in quiet hours" is on, in its quiet hours
            # (1.6.0, off by default).
            if (getattr(settings, "dropin_accept_mode", "auto") == "ring"
                    or await calls_store.asks_first_now(self.target_room)):
                # Ring mode: the room decides. Nothing is bridged until
                # someone there answers their own satellite, so the phone
                # hears silence, not the room, while it waits.
                from domovoi.streaming import ring_target_for_dropin

                app.state.pending_dropins[self.room_id] = self
                named = {"caller_label": self.caller_label} if self.caller_label else {}
                if not await ring_target_for_dropin(self.room_id, target, **named):
                    await self._safe_send_text(
                        {"type": "error", "code": "target_busy"}
                    )
                    return
                await self._safe_send_text({
                    "type": "dropin_ringing",
                    "peer_room": self.target_room,
                    "peer_label": self.target_room.replace("_", " "),
                })
                timeout = float(
                    getattr(settings, "dropin_ring_timeout_sec", 30.0)
                )
                if not await self._await_accept(timeout):
                    await self._safe_send_text(
                        {"type": "dropin_end", "reason": "no_answer"}
                    )
                    return
            else:
                await self._begin_dropin(target)
                if self.dropin_peer is not target:
                    # Lost a race (target got into another call between the
                    # feasibility check and the lock).
                    await self._safe_send_text(
                        {"type": "error", "code": "target_busy"}
                    )
                    return

            await self._pump()
        finally:
            app.state.pending_dropins.pop(self.room_id, None)
            if self.dropin_peer is not None:
                await target._end_dropin(ended_by=self.room_id, status="ended")
            app.state.satellite_full_duplex.pop(self.room_id, None)
            await self._close()

    async def _pump(self) -> None:
        """Receive loop: binary mic frames relay to the Pi; a dropin_end
        text frame (or disconnect) hangs up. Exits when the call ends on
        either side."""
        while True:
            try:
                msg = await self.ws.receive()
            except Exception:
                return  # socket gone; run() tears down
            if msg.get("type") == "websocket.disconnect":
                return
            if self.dropin_peer is None:
                return  # call ended from the Pi/admin side
            data = msg.get("bytes")
            if data:
                await self._relay(data)
                continue
            text = msg.get("text")
            if text:
                try:
                    ctrl = json.loads(text)
                except ValueError:
                    continue
                if ctrl.get("type") == "dropin_end":
                    await self._end_dropin(ended_by=self.room_id, status="ended")
                    return

    async def _relay(self, data: bytes) -> None:
        """Mirror of StreamSession._on_audio's relay branch, phone→Pi."""
        peer = self.dropin_peer
        if peer is None:
            return
        gate = float(getattr(settings, "dropin_relay_gate_dbfs", -120.0))
        if gate > -120.0:
            from domovoi.streaming import _pcm_dbfs

            if _pcm_dbfs(data) < gate:
                return
        self._dropin_last_audio = asyncio.get_running_loop().time()
        if getattr(peer, "_dropin_awaiting_ready", False) is True:
            # The room is still playing the reply that announced the call
            # (StreamSession._dropin_leg_ready opens it there).
            return
        holds = getattr(peer, "holds_call_audio", None)
        if holds is not None and holds() is True:
            # The room is capturing a command ("hang up") or answering one:
            # the phone's voice stays off its speaker until that is over,
            # as in StreamSession._on_audio (StreamSession.holds_call_audio).
            return
        try:
            await peer.ws.send_bytes(data)
        except Exception as e:  # noqa: BLE001
            log.warning(
                "phone dropin relay %s→%s failed; tearing down: %s",
                self.room_id, peer.room_id, e,
            )
            await self._end_dropin(ended_by="system", status="failed")

    async def _close(self) -> None:
        try:
            await self.ws.close()
        except Exception:  # noqa: BLE001 — already closed / never opened
            pass
