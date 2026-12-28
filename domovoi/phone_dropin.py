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
from typing import Any, Callable

from domovoi.config import settings
from domovoi.dropin_common import OK, room_cancels_echo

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
    if not room_cancels_echo(state, target_room):
        return "target_no_aec"
    from domovoi import mic_state

    if mic_state.refusal(app, target_room) is not None:
        return mic_state.CODE
    if target_room in state.active_dropins or target_room in (getattr(state, "calls_ringing", None) or {}):
        return "target_busy"
    if phone_id in state.active_dropins:
        return "initiator_busy"
    return OK


def _control(msg: dict[str, Any]) -> dict[str, Any]:
    """A phone's text frame as a JSON object; anything else is ``{}``."""
    try:
        ctrl = json.loads(msg.get("text") or "{}")
    except (ValueError, RecursionError):
        return {}
    return ctrl if isinstance(ctrl, dict) else {}


def _error_frame(app: Any, code: str, room_id: str) -> dict[str, Any]:
    """A refused call: the code, and for a muted room the words."""
    from domovoi import mic_state

    frame = {"type": "error", "code": code}
    if code == mic_state.CODE:
        frame["detail"] = mic_state.refusal(app, room_id) or mic_state.ONE
    return frame


def _log_unavailable_frame() -> dict[str, Any]:
    from domovoi import dropin_common

    return {"type": "error", "code": dropin_common.LOG_UNAVAILABLE,
            "detail": dropin_common.LOG_UNAVAILABLE_WORDS}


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
        # What the room's dropin_start names this leg (never the phone's id).
        self.call_peer_label = caller_label or "a phone"
        # The bridge and ``active_dropins`` key peers by room_id; the phone's
        # "room" is its client identity (e.g. "phone-a3f2").
        self.room_id = phone_id
        self.target_room = target_room
        # Peer surface StreamSession's drop-in code touches:
        self.dropin_peer: Any = None
        self.dropin_call_id: int | None = None
        # True once this phone stopped waiting for a rung room: a "yes"
        # still being checked then connects nothing.
        self.ring_over = False
        # The socket read left waiting while a room is asked.
        self._reading: asyncio.Future[Any] | None = None
        # A phone's call from away (domovoi/calls_away_media.py) says so:
        # the room's "Ask first for calls from away" then applies.
        self.away = bool(getattr(type(self), "away", False))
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

    async def _begin_dropin(
        self, peer: Any, *, rooms: tuple[tuple[Any, str], ...] = (),
        still_wanted: Callable[[], bool] | None = None,
        voice_from: str | None = None,
    ) -> str | None:
        """Pair this phone with ``peer``'s room for a live call.

        A phone is a duck-typed peer, not a session that can drive
        pairing, so the room's ``StreamSession`` does the work and this
        only says who placed it (``places_call``) — the phone placed
        the call, whatever order the pairing ran in. Present so a ringing
        room's accept turn can pair with a phone exactly as it would with
        another room (``_handle_dropin_action``).
        """
        # Read at the pairing itself, so the flags are right however the
        # turn that paired them ends.
        self.places_call = True
        try:
            return await peer._begin_dropin(
                self, rooms=rooms, still_wanted=still_wanted, voice_from=voice_from)
        finally:
            self.places_call = False

    async def _await_accept(self, timeout: float) -> bool | str:
        """Wait for a rung room to say yes — i.e. for its accept turn to
        pair us. Polls rather than waiting on an event because the
        pairing is done by another task through the shared
        ``_begin_dropin`` path, which knows nothing about phones. Returns
        True (paired), ``"declined"`` (the room said no: at once, not at
        the timeout), ``"gone"`` (the caller's own socket closed: an away
        call hung up or switched off) or False (no answer)."""
        from domovoi import dropin_common

        app = self.ws.app
        ask = dropin_common.ask_for(app, self.target_room)
        ask_id = ask.get("id") if ask is not None and ask.get("initiator") == self.room_id else None
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            if self.dropin_peer is not None:
                return True
            if getattr(self.ws, "closed", False) is True or await self._hung_up_while_ringing():
                # The caller is gone (an away call hung up, or its switch
                # went off): stop ringing the room now.
                self.ring_over = True
                if ask_id is not None:
                    dropin_common.settle_ask(app, self.target_room, ask_id, dropin_common.ASK_EXPIRED)
                return "gone"
            if ask_id is not None:
                now = dropin_common.ask_for(app, self.target_room)
                if now is not None and now.get("id") == ask_id and now.get("outcome") == dropin_common.ASK_DECLINED:
                    return "declined"
                if now is not None and now.get("id") == ask_id and now.get("outcome") == dropin_common.ASK_UNLOGGED:
                    return "unlogged"
            await self._ring_tick()
        if self.dropin_peer is None:
            # Also for a "yes" already on its way to pairing.
            self.ring_over = True
        if ask_id is not None:
            # Given up: a "yes" from now on is refused there.
            dropin_common.settle_ask(app, self.target_room, ask_id, dropin_common.ASK_EXPIRED)
        return self.dropin_peer is not None

    def _gave_up(self) -> bool:
        """Whether this phone hung up or left, as far as is known without
        waiting: its call closed, or the read left open brought a
        disconnect or ``dropin_end``."""
        if getattr(self.ws, "closed", False) is True:
            return True
        read = self._reading
        if read is None or not read.done():
            return False
        if read.cancelled() or read.exception() is not None:
            return True
        msg = read.result()
        if msg.get("type") == "websocket.disconnect":
            return True
        return _control(msg).get("type") == "dropin_end"

    def _still_wanted_from_now(self, mark: dict[str, int]) -> Callable[[], bool]:
        """A ``still_wanted`` for pairing this phone: a read is left open
        for its own hang-up (the pump takes it over), and ``mark`` is the
        room's hang-up count from before."""
        from domovoi import dropin_common

        if self._reading is None:
            self._reading = asyncio.ensure_future(self.ws.receive())
        app = self.ws.app
        return lambda: not (dropin_common.hung_up_since(app, mark) or self._gave_up())

    async def _ring_tick(self) -> None:
        """A tenth of a second of ringing. A LAN phone says it gave up only
        on its socket, so a read is kept waiting there (an away call says so
        on ``ws.closed``)."""
        if self.away:
            await asyncio.sleep(0.1)
            return
        if self._reading is None:
            self._reading = asyncio.ensure_future(self.ws.receive())
        await asyncio.wait({self._reading}, timeout=0.1)

    async def _hung_up_while_ringing(self) -> bool:
        """What the waiting read brought: a disconnect or ``dropin_end``.
        Anything else (no audio is due yet) is dropped."""
        read = self._reading
        if read is None or not read.done():
            return False
        self._reading = None
        try:
            msg = read.result()
            if msg.get("type") == "websocket.disconnect":
                return True
            return _control(msg).get("type") == "dropin_end"
        except Exception:  # noqa: BLE001 - the socket is gone
            return True

    async def _log_unopened(self, status: str, reason: str) -> None:
        """A phone's call into a room that never opened (the room said no,
        or nobody answered) still leaves its row (testing F-5)."""
        fields = self.call_log_fields
        if not isinstance(fields, dict) or not fields.get("kind"):
            return
        try:
            from domovoi import calls_store
            from domovoi.db.session import session_scope

            async with session_scope() as s:
                await calls_store.log_phone_call_unopened(
                    s, phone_room=self.room_id, target_room=self.target_room,
                    caller_person_id=fields.get("caller_person_id"),
                    caller_device_id=fields.get("caller_device_id"), status=status, end_reason=reason,
                    via="direct" if self.away else "lan")
        except Exception as e:  # noqa: BLE001 — the log never breaks a call
            log.warning("phone dropin: the call log couldn't be written (%s)", type(e).__name__)

    async def run(self) -> None:
        # Before anything is awaited: a "hang up" in the room from here on
        # opens nothing.
        from domovoi import dropin_common, mic_state

        mark = dropin_common.hang_up_counts(self.ws.app, self.target_room)
        await self.ws.accept()
        app = self.ws.app

        code = phone_dropin_feasibility(app, self.room_id, self.target_room)
        if code != OK:
            await self._safe_send_text(_error_frame(app, code, self.target_room))
            await self._close()
            return

        target = mic_state.target_for(app, self.target_room)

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
                    or await calls_store.asks_first_now(self.target_room, away=self.away)):
                # Ring mode: the room decides. Nothing is bridged until
                # someone there answers their own satellite, so the phone
                # hears silence, not the room, while it waits.
                from domovoi.streaming import ring_target_for_dropin

                # The room's Settings name ("Kitchen"), as the ring shows it;
                # read before ringing, so dropin_ringing follows the ring at once.
                from domovoi.calls_store import room_label_now

                room_label = await room_label_now(self.target_room)
                # One parked caller per id: a second socket claiming an id
                # that is already parked is refused, never swapped in
                # (R8-CALLS-1). No await between the check and the park.
                if self.room_id in app.state.pending_dropins:
                    await self._safe_send_text({"type": "error", "code": "initiator_busy"})
                    return
                app.state.pending_dropins[self.room_id] = self
                if target.room_id != self.target_room:
                    # Moved since it was looked up: the new room isn't rung.
                    await self._safe_send_text({"type": "error", "code": "target_offline"})
                    return
                named = {"caller_label": self.caller_label} if self.caller_label else {}
                if not await ring_target_for_dropin(self.room_id, target, caller=self, **named):
                    await self._safe_send_text(
                        {"type": "error", "code": "target_busy"}
                    )
                    return
                await self._safe_send_text({
                    "type": "dropin_ringing",
                    "peer_room": self.target_room,
                    "peer_label": room_label,
                })
                timeout = float(
                    getattr(settings, "dropin_ring_timeout_sec", 30.0)
                )
                answer = await self._await_accept(timeout)
                if answer == "gone":
                    # At once: a "yes" from here on finds nobody to connect.
                    if app.state.pending_dropins.get(self.room_id) is self:
                        app.state.pending_dropins.pop(self.room_id, None)
                    # The caller stopped while the room was asked: its own
                    # reason, not "no answer" (Testing).
                    why = getattr(self.ws, "reason", None)
                    reason = "calls_off" if why in ("calls_off", "calls_away_off") else "caller_cancelled"
                    await self._log_unopened("cancelled", reason)
                    return
                if answer == "unlogged":
                    await self._safe_send_text(_log_unavailable_frame())
                    return
                if answer is not True:
                    declined = answer == "declined"
                    await self._safe_send_text(
                        {"type": "dropin_end", "reason": "declined" if declined else "no_answer"}
                    )
                    await self._log_unopened("declined" if declined else "missed",
                                             "declined" if declined else "no_answer")
                    return
            else:
                # The room saying "hang up", or this phone giving up, before
                # the pairing opens nothing.
                refusal = await self._begin_dropin(
                    target, rooms=((target, self.target_room),),
                    still_wanted=self._still_wanted_from_now(mark))
                if self.dropin_peer is not target and self._gave_up():
                    return
                if refusal == dropin_common.LOG_UNAVAILABLE:
                    await self._safe_send_text(_log_unavailable_frame())
                    return
                if self.dropin_peer is not target:
                    # Lost a race (target got into another call, or moved,
                    # between the feasibility check and the lock).
                    moved = target.room_id != self.target_room
                    await self._safe_send_text(_error_frame(
                        app, refusal or ("target_offline" if moved else "target_busy"),
                        self.target_room))
                    return

            await self._pump()
        finally:
            if self._reading is not None and not self._reading.done():
                self._reading.cancel()
            # Only its own entry: a refused or replaced socket leaves the
            # parked caller alone.
            if app.state.pending_dropins.get(self.room_id) is self:
                app.state.pending_dropins.pop(self.room_id, None)
            if self.dropin_peer is not None:
                # Whichever satellite answered holds the call, not
                # necessarily ``target``.
                await self._end_dropin(ended_by=self.room_id, status="ended")
            app.state.satellite_full_duplex.pop(self.room_id, None)
            await self._close()

    async def _pump(self) -> None:
        """Receive loop: binary mic frames relay to the Pi; a dropin_end
        text frame (or disconnect) hangs up. Exits when the call ends on
        either side."""
        while True:
            try:
                read, self._reading = self._reading, None
                msg = await (read if read is not None else self.ws.receive())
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
            if msg.get("text"):
                if _control(msg).get("type") == "dropin_end":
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
