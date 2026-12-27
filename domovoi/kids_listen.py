"""Kids' room listen-in (1.6.0): the phone's socket into a kids' room.

A listen-in is a phone drop-in (``domovoi/phone_dropin.py``) with its own
rules, so it rides the same bridge (``StreamSession._begin_dropin``): the
room's microphone to the phone, the phone's microphone to the room's
speaker (talk-back). What differs, all decided here or in
``domovoi/kids_room.py``:

* who: checked by :func:`domovoi.kids_room.authorize` before anything
  opens, again on every renew, and every 30 s while it runs (the recheck
  ``main.py`` passes to ``run_while_admitted``);
* never rings, whatever ``dropin_accept_mode`` says: the room hears the
  chime (unless an admin turned it off for this room) and sees whatever
  sign its device can show (:func:`listen_sign`);
* the sign: the room's ``dropin_start`` carries ``listen_in: true`` and
  ``listener`` (who is listening). A satellite whose LEDs really run
  (``listen_light``) keeps the call's solid red for the whole session; a
  phone or tablet in room mode (``room_display``) shows it on its screen;
  a laptop's tray shows its microphone live. A device with no light is NOT
  refused (owner, 2026-12-07: a room may be a phone in room mode): the
  chime and the log are the rules that always hold;
* 30 minutes, then it ends (``time_limit``) unless the phone renews it
  (``listen_renew``), which is checked like a start; the phone hears
  ``listen_expiring`` a minute before;
* the log line is written BEFORE any audio flows (no log, no listen-in)
  and closed when it ends;
* no silence watchdog (a sleeping child is quiet; the 30 minutes bound it);
* nothing is recorded: frames go socket to socket, as in every drop-in.

Wire protocol: docs/API_REFERENCE.md, "Kids' room listen-in".
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from domovoi import kids_room
from domovoi.dropin_common import OK
from domovoi.phone_dropin import PhoneDropinSession, phone_dropin_feasibility

log = logging.getLogger(__name__)

#: The satellite ability that says its LEDs really run (the solid red).
LISTEN_LIGHT = "listen_light"
#: The ability of a screen in the room (a phone or tablet in room mode).
ROOM_DISPLAY = "room_display"
#: Boards whose satellite engine has a tray icon that turns red while the
#: microphone is live (satellite/tray.py, satellite/win_tray.py).
TRAY_BOARDS = frozenset({"linux_pc", "windows_pc"})

#: What :func:`listen_sign` may answer.
LISTEN_SIGNS = kids_room.LISTEN_SIGNS


def listen_sign(session: Any) -> str:
    """How a connected room device shows that someone is listening:
    ``light`` (its LEDs run: the solid red), ``screen`` (a room-mode phone
    or tablet draws it from ``dropin_start``'s ``listen_in``), ``tray`` (a
    laptop: its tray icon shows the microphone live, when the tray runs),
    or ``none``. Never a reason to refuse: the chime and the log hold
    whatever the device can show."""
    abilities = getattr(session, "abilities", None)
    allows = getattr(abilities, "allows", None)
    if allows is not None and allows(LISTEN_LIGHT) is True:
        return "light"
    if allows is not None and allows(ROOM_DISPLAY) is True:
        return "screen"
    if getattr(session, "board", None) in TRAY_BOARDS:
        return "tray"
    return "none"


def listen_feasibility(app: Any, phone_id: str, target_room: str) -> str:
    """Can a listen-in open on ``target_room`` right now? The phone
    drop-in's checks (online, echo cancellation, not busy). A device with
    no light is not refused (:func:`listen_sign`)."""
    return phone_dropin_feasibility(app, phone_id, target_room)


def stopped_words(code: str, room_name: str) -> str:
    """What the phone shows when the recheck ends a listen-in
    (``listen_stopped``): plain words for the kids' room code."""
    return {
        "not_allowed": f"You're no longer a parent for the {room_name}, so listening stopped.",
        "not_kids_room": f"The {room_name} isn't a kids' room any more, so listening stopped.",
        "parent_device_unconfirmed": ("This phone isn't allowed to listen any more. Ask an admin to allow it "
                                      "(Settings › Household › Rooms › the room › Settings › Kids' room)."),
        "shared_screen": "This device is a shared screen now, so listening stopped.",
        "device_key_missing": "This phone isn't registered with the house any more, so listening stopped.",
    }.get(code, "You can't listen in here any more, so listening stopped.")


def end_reason_for(code: str) -> str:
    """The log's end reason when a recheck or renew refuses: the room no
    longer being a kids' room is its own reason; every other refusal is
    ``not_allowed``."""
    return "not_kids_room" if code == kids_room.NOT_KIDS_ROOM else "not_allowed"


def _iso(when: datetime) -> str:
    return when.astimezone(timezone.utc).isoformat()


class KidsListenSession(PhoneDropinSession):
    """One listen-in. ``kids_listen`` and ``kids_room_chime`` are what the
    streaming layer reads on its peer (start/end chime, ``listen_in`` on
    the room's ``dropin_start``, no silence watchdog)."""

    kids_listen = True

    def __init__(
        self, ws: Any, *, phone_id: str, room: kids_room.KidsRoom, listener: kids_room.Listener,
    ) -> None:
        super().__init__(ws, phone_id=phone_id, target_room=room.room_id)
        self.room = room
        self.listener = listener
        self.kids_room_chime = bool(room.chime)
        self.log_id: int | None = None
        self.expires_at: datetime | None = None
        self._deadline = 0.0
        #: Why it ended, for the log (None until something ends it).
        self.end_reason: str | None = None
        #: The kids' room code the 30-second recheck stopped it with
        #: (``not_allowed`` …), also the socket's close reason.
        self.stopped_code: str | None = None
        # Refused at the pairing, before any audio: the log line says so.
        self.refused_code: str | None = None

    # ── who, read fresh ────────────────────────────────────────────────

    async def resolve_listener(self, s: Any) -> kids_room.Listener:
        """The caller as its socket proves it now (overridden in tests)."""
        return await kids_room.listener_from(self.ws, s)

    async def still_allowed(self) -> bool:
        """The 30-second recheck: may this listener still listen here?
        False ends the session (``not_allowed`` in the log)."""
        from domovoi.db.session import session_scope

        async with session_scope() as s:
            who = await self.resolve_listener(s)
            _, code = await kids_room.authorize(s, self.room.room_id, who)
        if code is not None:
            log.info("kids' listen-in %s->%s: no longer allowed (%s)", self.room_id, self.room.room_id, code)
            self.end_reason = end_reason_for(code)
            self.stopped_code = code
            await self._safe_send_text({"type": "listen_stopped", "code": code,
                                        "detail": stopped_words(code, self.room.name)})
            return False
        return True

    # ── the session ────────────────────────────────────────────────────

    async def run(self) -> None:
        await self.ws.accept()
        app = self.ws.app
        from domovoi import dropin_common, mic_state

        mark = dropin_common.hang_up_counts(app, self.target_room)
        code = listen_feasibility(app, self.room_id, self.target_room)
        if code != OK:
            await self._refuse(code)
            await self._close()
            return
        target = mic_state.target_for(app, self.target_room)

        expires = kids_room.expiry_from_now()
        try:
            from domovoi.db.session import session_scope

            async with session_scope() as s:
                self.log_id = await kids_room.log_start(s, self.room, self.listener, expires_at=expires)
        except Exception as e:  # noqa: BLE001 — no log line, no listen-in
            log.warning("kids' listen-in: the log couldn't be written (%s); refused", type(e).__name__)
            await self._safe_send_text({"type": "error", "code": "log_unavailable"})
            await self._close()
            return

        app.state.satellite_full_duplex[self.room_id] = True
        clock: asyncio.Task[None] | None = None
        pump: asyncio.Task[None] | None = None
        try:
            # Never rings: the room's own signs are the chime and the light.
            refusal = await self._begin_dropin(
                target, rooms=((target, self.target_room),),
                still_wanted=self._still_wanted_from_now(mark))
            if self.dropin_peer is not target:
                self.end_reason = "did_not_start"
                moved = target.room_id != self.target_room
                passed_on = (
                    kids_room.NOT_KIDS_ROOM, kids_room.NOT_ALLOWED, kids_room.DEVICE_KEY_MISSING,
                    kids_room.SHARED_SCREEN, kids_room.PARENT_DEVICE_UNCONFIRMED,
                )
                if refusal in passed_on or refusal == "kids_room":
                    self.refused_code = refusal
                if refusal in passed_on or refusal in ("log_unavailable", mic_state.CODE):
                    code = refusal
                elif refusal == "kids_room":
                    code = "unavailable"   # the check couldn't run
                else:
                    code = "target_offline" if moved else "target_busy"
                await self._refuse(code)
                return
            self._set_expiry(expires)
            await self._safe_send_text({
                "type": "listen_start",
                "room_id": self.room.room_id,
                "room_name": self.room.name,
                "chime": self.kids_room_chime,
                "expires_at": _iso(expires),
                "limit_sec": kids_room.LISTEN_LIMIT_SEC,
            })
            log.info("kids' listen-in %s -> %s started (log %s, chime %s)",
                     self.room_id, self.room.room_id, self.log_id, self.kids_room_chime)
            pump = asyncio.ensure_future(self._pump())
            clock = asyncio.ensure_future(self._clock())
            await asyncio.wait({pump, clock}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in (pump, clock, self._reading):
                if task is not None and not task.done():
                    task.cancel()
            if self.dropin_peer is not None:
                await target._end_dropin(
                    ended_by=self.room_id, status="timed_out" if self.end_reason == "time_limit" else "ended",
                )
            app.state.satellite_full_duplex.pop(self.room_id, None)
            await self._write_end()
            await self._close()

    async def _refuse(self, code: str) -> None:
        """No listen-in. For a muted room, the frame released apps show the
        house's own words for (an ``error`` would only say it failed)."""
        from domovoi import mic_state

        if code == mic_state.CODE:
            words = mic_state.refusal(self.ws.app, self.target_room) or mic_state.ONE
            await self._safe_send_text({"type": "listen_stopped", "code": code, "detail": words})
            return
        await self._safe_send_text({"type": "error", "code": code})

    def _set_expiry(self, expires: datetime) -> None:
        self.expires_at = expires
        left = (expires - datetime.now(timezone.utc)).total_seconds()
        self._deadline = asyncio.get_running_loop().time() + max(0.0, left)

    async def _write_end(self) -> None:
        if self.log_id is None:
            return
        try:
            from domovoi.db.session import session_scope

            async with session_scope() as s:
                if self.refused_code is not None:
                    await kids_room.log_turned_refused(s, self.log_id, self.refused_code)
                else:
                    await kids_room.log_end(s, self.log_id, self.end_reason or "room_ended")
        except Exception as e:  # noqa: BLE001 — the line stays open; the reader sees "live"
            log.warning("kids' listen-in: the log's end couldn't be written (%s)", type(e).__name__)
        log.info("kids' listen-in %s -> %s ended (%s)", self.room_id, self.room.room_id,
                 self.end_reason or "room_ended")

    async def _clock(self) -> None:
        """Ends the session at its deadline; warns the phone a minute
        before. A renew moves the deadline."""
        loop = asyncio.get_running_loop()
        warned_for: float | None = None
        while True:
            if self.dropin_peer is None:
                # The room hung up or went away (or the listener did, and
                # the pump is about to say so).
                return
            left = self._deadline - loop.time()
            if left <= 0:
                self.end_reason = "time_limit"
                await self._safe_send_text({"type": "listen_time_up"})
                peer = self.dropin_peer
                if peer is not None:
                    await peer._end_dropin(ended_by="time_limit", status="timed_out")
                return
            if left <= kids_room.EXPIRY_WARNING_SEC and warned_for != self._deadline:
                warned_for = self._deadline
                await self._safe_send_text({
                    "type": "listen_expiring",
                    "expires_at": _iso(self.expires_at) if self.expires_at else None,
                    "seconds_left": int(round(left)),
                })
            await asyncio.sleep(min(1.0, left))

    async def _renew(self) -> None:
        """An explicit renew from the phone, checked like a start."""
        from domovoi.db.session import session_scope

        try:
            async with session_scope() as s:
                who = await self.resolve_listener(s)
                _, code = await kids_room.authorize(s, self.room.room_id, who)
                if code is None and self.log_id is not None:
                    expires = kids_room.expiry_from_now()
                    await kids_room.log_renew(s, self.log_id, expires_at=expires)
        except Exception as e:  # noqa: BLE001 — can't check: not renewed
            log.warning("kids' listen-in renew failed (%s)", type(e).__name__)
            await self._safe_send_text({"type": "listen_renew_refused", "code": "unavailable"})
            return
        if code is not None:
            await self._safe_send_text({"type": "listen_renew_refused", "code": code})
            self.end_reason = end_reason_for(code)
            peer = self.dropin_peer
            if peer is not None:
                await peer._end_dropin(ended_by=self.room_id, status="ended")
            return
        self._set_expiry(expires)
        await self._safe_send_text({"type": "listen_renewed", "expires_at": _iso(expires),
                                    "limit_sec": kids_room.LISTEN_LIMIT_SEC})

    async def _pump(self) -> None:
        """The phone's frames: binary talk-back to the room; text
        ``dropin_end`` / ``listen_end`` hangs up, ``listen_renew`` renews."""
        while True:
            try:
                read, self._reading = self._reading, None
                msg = await (read if read is not None else self.ws.receive())
            except Exception:
                self.end_reason = self.end_reason or "ended"   # the phone's socket is gone
                return
            if msg.get("type") == "websocket.disconnect":
                self.end_reason = self.end_reason or "ended"
                return
            if self.dropin_peer is None:
                return
            data = msg.get("bytes")
            if data:
                await self._relay(data)
                continue
            raw = msg.get("text")
            if not raw:
                continue
            try:
                ctrl = json.loads(raw)
            except ValueError:
                continue
            kind = ctrl.get("type") if isinstance(ctrl, dict) else None
            if kind in ("dropin_end", "listen_end"):
                self.end_reason = "ended"
                await self._end_dropin(ended_by=self.room_id, status="ended")
                return
            if kind == "listen_renew":
                await self._renew()
                if self.dropin_peer is None:
                    return


def expires_in(seconds: float) -> datetime:
    """For tests: a wall-clock instant ``seconds`` from now."""
    return datetime.now(timezone.utc) + timedelta(seconds=seconds)
