"""Calls at home (1.6.0, phase C1): a room rings a person's phones.

"Domovoi, call Mom" rings every phone Mom claimed that holds a line to the
house right now. The first phone to answer wins, every other one is told
``answered_elsewhere``, and the room hears "Mom answered" before the call's
chime. Design: design-notes 1.6.0/CALLS.md; the stored rules (who can be
rung, each person's choices, the log) are ``domovoi/calls_store.py``; wire:
docs/API_REFERENCE.md, "Calls".

The two sockets (both on the core, home network only):

* ``/v1/calls/listen``: a phone that can ring keeps one open. Admission is
  the device tier, the device key of a claimed, non-shared device holding a
  ring key, then a **ring-key proof**: the house sends a 32-byte challenge
  first, and the phone signs ``domovoi-calls-listen-v1\\n<device_id>\\n
  <challenge>\\n<house fingerprint>`` with its ring key (Ed25519) within 10
  seconds. A wrong, late or missing signature closes it 4401
  (``ring_key_proof``), and five failed proofs in ten minutes lock the
  device out for ten (:class:`ProofLimiter`). Nothing is sent and nothing
  rings on it before the proof holds.
* ``/v1/calls/{call_id}/audio``: the answering phone's audio, the same PCM
  wire as ``/v1/dropin``. The call id is 32 random bytes (base64url, 43
  characters), good once, for the device that answered, within 10 seconds
  of the answer, and never enough alone: the socket also needs the device
  tier, that device's key and the same proof with the context
  ``domovoi-calls-audio-v1`` and the call id in place of the device id
  (Security's C6). The id is kept out of the access log
  (:class:`CallIdLogFilter`).

What is never kept (CALLS.md 5.5, limit 3): when a phone could be rung.
"Reachable" is the open lines in :class:`CallRegistry`, in memory; no
table, no log line naming a phone with a time, and the line socket doesn't
stamp the device's key use. A call's own log row says how that call ended.

A phone never answers by itself: ringing waits for a person to press
Answer. A call that opens a room's microphone always has the call light and
the chimes (the drop-in bridge's, ``StreamSession._begin_dropin``).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from domovoi import calls_store, dropin_common, mic_state
from domovoi.calls_store import b64url, unb64url
from domovoi.config import settings
from domovoi.phone_dropin import PhoneDropinSession

log = logging.getLogger(__name__)

#: A call id: 32 random bytes, unpadded base64url.
CALL_ID_BYTES = 32
CALL_ID_RE = re.compile(r"^[A-Za-z0-9_-]{43}\Z")
#: A challenge: 32 random bytes, unpadded base64url.
CHALLENGE_BYTES = 32
#: The ring-key proof's contexts (each signature names what it is for).
LISTEN_CONTEXT = "domovoi-calls-listen-v1"
AUDIO_CONTEXT = "domovoi-calls-audio-v1"
#: How long a phone has to sign a challenge.
PROOF_WINDOW_SEC = 10.0
#: How long the answering phone has to open the call's audio socket.
AUDIO_OPEN_SEC = 10.0
#: Failed proofs: this many in the window locks the device out.
PROOF_FAILS_MAX = 5
PROOF_FAILS_WINDOW_SEC = 600.0
PROOF_LOCKOUT_SEC = 600.0
#: The close code for a failed ring-key proof, and its reason.
CLOSE_PROOF = 4401
PROOF_REASON = "ring_key_proof"
#: Calls a room may start (any kind) in the window (CALLS.md 8.4).
ROOM_CALLS_MAX = 10
ROOM_CALLS_WINDOW_SEC = 600.0
#: Room → person rings from one room to one person an hour (per room and
#: person, so one room can't use up the others' budget).
PERSON_RINGS_PER_HOUR = 6
#: Phone → room calls one phone may start an hour (CALLS.md 8.4).
PHONE_CALLS_PER_HOUR = 20
#: The ringback plays this often while the room rings someone.
RINGBACK_EVERY_SEC = 4.0
#: The biggest text frame a ringing line takes.
LINE_FRAME_MAX = 1024
#: What the room says when it called too often.
TOO_MANY = "That's a lot of calls. Try again in a few minutes."

#: Why a ringing phone stopped ringing (``ring_cancel``'s ``reason``).
CANCEL_REASONS = ("answered_elsewhere", "caller_ended", "timeout")

#: What :func:`prove` found: a good signature; a signature that arrived
#: and didn't verify (the only one the lockout counts); or no signature at
#: all (a timeout, a dropped socket, a binary, oversize or unreadable frame).
PROOF_OK, PROOF_BAD, PROOF_NONE = "ok", "bad", "none"


def new_call_id() -> str:
    return b64url(secrets.token_bytes(CALL_ID_BYTES))


def valid_call_id(value: Any) -> bool:
    return isinstance(value, str) and bool(CALL_ID_RE.match(value))


def new_challenge() -> str:
    return b64url(secrets.token_bytes(CHALLENGE_BYTES))


def proof_message(context: str, subject: str, challenge: str, fingerprint: str) -> bytes:
    """The bytes the phone signs, UTF-8, joined by single newlines, no
    trailing newline: the context, the subject (the device id for the
    line, the call id for the audio), the challenge exactly as sent, and
    the house's identity fingerprint as the phone pinned it
    (``SHA256:<base64>``)."""
    return f"{context}\n{subject}\n{challenge}\n{fingerprint}".encode("utf-8")


def check_signature(ring_key: bytes, message: bytes, sig: Any) -> bool:
    """Whether ``sig`` (unpadded base64url, 64 bytes) is the ring key's
    Ed25519 signature over ``message``. Never raises."""
    from domovoi import server_identity

    raw = unb64url(sig, 64, max_len=86)
    if raw is None:
        return False
    return server_identity.verify(ring_key, message, raw)


def house_fingerprint() -> str | None:
    """The house's identity fingerprint, the one ``/v1/health`` shows and
    the phone pinned when it paired. None when there is none."""
    from domovoi import server_identity

    fp = server_identity.public_document().get("fingerprint")
    return fp if isinstance(fp, str) and fp else None


class ProofLimiter:
    """Failed ring-key proofs per device: :data:`PROOF_FAILS_MAX` in
    :data:`PROOF_FAILS_WINDOW_SEC` refuses the device for
    :data:`PROOF_LOCKOUT_SEC`. In memory: a restart forgets it."""

    def __init__(self) -> None:
        self._fails: dict[str, deque[float]] = {}
        self._until: dict[str, float] = {}

    def locked_for(self, device_id: str, now: float | None = None) -> float:
        now = time.monotonic() if now is None else now
        until = self._until.get(device_id, 0.0)
        if until <= now:
            self._until.pop(device_id, None)
            return 0.0
        return until - now

    def fail(self, device_id: str, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        q = self._fails.setdefault(device_id, deque())
        q.append(now)
        while q and now - q[0] > PROOF_FAILS_WINDOW_SEC:
            q.popleft()
        if len(q) >= PROOF_FAILS_MAX:
            self._until[device_id] = now + PROOF_LOCKOUT_SEC
            self._fails.pop(device_id, None)
        if len(self._fails) > 10_000:
            self._fails.clear()

    def ok(self, device_id: str) -> None:
        self._fails.pop(device_id, None)


async def prove(ws: Any, *, context: str, subject: str, ring_key: bytes, fingerprint: str,
                window: float | None = None) -> str:
    """Send a fresh challenge on an accepted socket and wait for the
    phone's signature over it: :data:`PROOF_OK` for a good signature within
    ``window`` seconds, :data:`PROOF_BAD` for a ``sig`` that arrived and
    didn't verify, :data:`PROOF_NONE` when no signature came (late, gone,
    or a frame that isn't one). Only ``PROOF_BAD`` counts toward the
    lockout: a phone whose Wi-Fi drops mid-handshake isn't an attacker.
    The challenge is made here, used once and forgotten."""
    window = PROOF_WINDOW_SEC if window is None else window
    challenge = new_challenge()
    try:
        await ws.send_text(json.dumps({"type": "challenge", "challenge": challenge}))
    except Exception:  # noqa: BLE001 — gone already
        return PROOF_NONE
    loop = asyncio.get_running_loop()
    deadline = loop.time() + window
    while True:
        left = deadline - loop.time()
        if left <= 0:
            return PROOF_NONE
        try:
            msg = await asyncio.wait_for(ws.receive(), timeout=left)
        except (asyncio.TimeoutError, Exception):  # noqa: BLE001 — late or gone
            return PROOF_NONE
        if msg.get("type") == "websocket.disconnect":
            return PROOF_NONE
        raw = msg.get("text")
        if raw is None:
            if msg.get("bytes") is not None:
                return PROOF_NONE   # audio before the proof: refused, not counted
            continue
        if len(raw) > LINE_FRAME_MAX:
            return PROOF_NONE
        try:
            frame = json.loads(raw)
        except ValueError:
            return PROOF_NONE
        sig = frame.get("sig") if isinstance(frame, dict) else None
        if not isinstance(sig, str):
            return PROOF_NONE
        ok = check_signature(ring_key, proof_message(context, subject, challenge, fingerprint), sig)
        return PROOF_OK if ok else PROOF_BAD


# ─── Keeping call ids out of the access log ──────────────────────────────

_CALL_PATH_RE = re.compile(r"/v1/calls/[A-Za-z0-9_-]{8,}/audio")


class CallIdLogFilter(logging.Filter):
    """uvicorn logs each WebSocket upgrade with its path. A call id is a
    secret for its few seconds, so ``/v1/calls/<id>/audio`` is rewritten
    to ``/v1/calls/{call_id}/audio``; and the waiting line's upgrade,
    which happens with nobody touching the phone, isn't logged at all (a
    line per connect would be a record of when the phone was home)."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:  # noqa: BLE001 — leave a broken record alone
            return True
        if "/v1/calls/listen" in msg:
            return False
        if "/v1/calls/" in msg:
            new = _CALL_PATH_RE.sub("/v1/calls/{call_id}/audio", msg)
            if new != msg:
                record.msg, record.args = new, ()
        return True


CALL_ID_FILTER = CallIdLogFilter()
for _name in ("uvicorn", "uvicorn.error", "uvicorn.access", "websockets", "websockets.server"):
    logging.getLogger(_name).addFilter(CALL_ID_FILTER)


# ─── The registry ────────────────────────────────────────────────────────


@dataclass
class ListenLine:
    """One phone's open line. ``person_name`` is said when it answers."""

    device_id: str
    person_id: int
    person_name: str | None
    ws: Any
    closed: bool = False

    async def send(self, payload: dict[str, Any]) -> bool:
        if self.closed:
            return False
        try:
            await self.ws.send_text(json.dumps(payload))
            return True
        except Exception:  # noqa: BLE001 — the line is gone; its socket's end cleans up
            return False


@dataclass
class PersonCall:
    """A room ringing a person."""

    call_id: str
    room_id: str
    room_label: str
    person_id: int
    person_name: str
    rung: set[str]
    kids_room: bool = False
    caller_person_id: int | None = None
    log_id: int | None = None
    ring_until: datetime | None = None
    state: str = "ringing"          # ringing → answered → open | ended
    answered_by: str | None = None
    answered_name: str | None = None
    declined: set[str] = field(default_factory=set)
    busy: set[str] = field(default_factory=set)
    outcome: str | None = None
    audio_deadline: float = 0.0
    #: The answering phone's audio leg once its socket proved itself.
    leg: Any = None
    #: Answered from away (domovoi/calls_away.py), and why its media failed.
    away_answer: bool = False
    fail_reason: str | None = None
    done: asyncio.Event = field(default_factory=asyncio.Event)
    audio: asyncio.Future | None = None

    def finish(self, outcome: str) -> None:
        if self.outcome is None:
            self.outcome = outcome
        self.done.set()


class CallRegistry:
    """The core's live calls state: open lines, ringing calls, the audio
    sockets they wait for, the proof limiter and the call limits. Never
    persisted, never logged per phone."""

    def __init__(self) -> None:
        self.lines: dict[str, ListenLine] = {}
        self.calls: dict[str, PersonCall] = {}
        #: room_id → call_id while that room rings someone (dropin_common
        #: reads it as ``app.state.calls_ringing``: a ringing room is busy).
        self.ringing_rooms: dict[str, str] = {}
        self._person_ringing: dict[int, str] = {}
        self.limiter = ProofLimiter()
        self._room_starts: dict[str, deque[float]] = {}
        self._person_rings: dict[tuple[str, int], deque[float]] = {}
        self._phone_calls: dict[str, deque[float]] = {}

    # ── lines ──────────────────────────────────────────────────────────

    def add_line(self, line: ListenLine) -> ListenLine | None:
        """Register ``line``; the device's older line, if any, is returned
        for the caller to close (one line per phone)."""
        old = self.lines.get(line.device_id)
        self.lines[line.device_id] = line
        return old if old is not line else None

    def remove_line(self, line: ListenLine) -> None:
        line.closed = True
        if self.lines.get(line.device_id) is line:
            del self.lines[line.device_id]
            # A phone that drops while it rings counts as not answering.
            for call in list(self.calls.values()):
                if call.state == "ringing" and line.device_id in call.rung:
                    call.declined.add(line.device_id)
                    self._settle(call)

    def reachable(self, device_ids: list[str]) -> list[str]:
        # An away phone's line counts only while "Calls from away" is on
        # and the house can carry the audio (switched off, or the helper not
        # running, its open line stays but is never rung).
        away_on = bool(getattr(settings, "calls_away_enabled", True))
        if away_on and any(getattr(self.lines.get(d), "away", False) for d in device_ids):
            from domovoi import calls_away

            away_on = calls_away.audio_ready()
        return [d for d in device_ids if d in self.lines and not self.lines[d].closed
                and (away_on or not getattr(self.lines[d], "away", False))]

    # ── limits ─────────────────────────────────────────────────────────

    @staticmethod
    def _within(q: deque[float], window: float, now: float) -> int:
        while q and now - q[0] > window:
            q.popleft()
        return len(q)

    def room_may_call(self, room_id: str, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        q = self._room_starts.setdefault(room_id, deque())
        return self._within(q, ROOM_CALLS_WINDOW_SEC, now) < ROOM_CALLS_MAX

    def note_room_call(self, room_id: str, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        self._room_starts.setdefault(room_id, deque()).append(now)

    def person_may_be_rung(self, person_id: int, room_id: str, now: float | None = None) -> bool:
        """One ringing call per person at a time (from any room), and at
        most :data:`PERSON_RINGS_PER_HOUR` an hour from THIS room."""
        now = time.monotonic() if now is None else now
        if person_id in self._person_ringing:
            return False
        q = self._person_rings.setdefault((room_id, person_id), deque())
        return self._within(q, 3600.0, now) < PERSON_RINGS_PER_HOUR

    def phone_may_call(self, phone: str, now: float | None = None) -> bool:
        """A phone's calls into rooms: at most :data:`PHONE_CALLS_PER_HOUR`
        an hour. Counts the call when it may go."""
        now = time.monotonic() if now is None else now
        q = self._phone_calls.setdefault(phone, deque())
        if self._within(q, 3600.0, now) >= PHONE_CALLS_PER_HOUR:
            return False
        q.append(now)
        if len(self._phone_calls) > 10_000:
            self._phone_calls.clear()
        return True

    def room_ringing(self, room_id: str) -> PersonCall | None:
        cid = self.ringing_rooms.get(room_id)
        return self.calls.get(cid) if cid else None

    def rooms_ringing(self) -> list[str]:
        """Rooms with a person call that has not opened or been hung up."""
        return sorted(room for room, cid in self.ringing_rooms.items()
                      if (call := self.calls.get(cid)) is not None and call.state != "ended")

    # ── a call ─────────────────────────────────────────────────────────

    def open_call(self, *, room_id: str, room_label: str, person_id: int, person_name: str,
                  devices: list[str], kids_room: bool, caller_person_id: int | None) -> PersonCall:
        call = PersonCall(
            call_id=new_call_id(), room_id=room_id, room_label=room_label, person_id=person_id,
            person_name=person_name, rung=set(devices), kids_room=kids_room,
            caller_person_id=caller_person_id,
        )
        call.audio = asyncio.get_running_loop().create_future()
        self.calls[call.call_id] = call
        self.ringing_rooms[room_id] = call.call_id
        self._person_ringing[person_id] = call.call_id
        now = time.monotonic()
        self.note_room_call(room_id, now)
        self._person_rings.setdefault((room_id, person_id), deque()).append(now)
        return call

    def close_call(self, call: PersonCall) -> None:
        call.state = "ended" if call.state != "open" else call.state
        if self.ringing_rooms.get(call.room_id) == call.call_id:
            del self.ringing_rooms[call.room_id]
        if self._person_ringing.get(call.person_id) == call.call_id:
            del self._person_ringing[call.person_id]
        self.calls.pop(call.call_id, None)
        if call.audio is not None and not call.audio.done():
            call.audio.set_result(None)

    def _settle(self, call: PersonCall) -> None:
        """Every rung phone said no (or dropped): the call is over."""
        if call.state != "ringing":
            return
        if call.rung and call.rung <= (call.declined | call.busy):
            call.state = "ended"
            call.finish("busy" if call.busy and not call.declined else "no_answer")

    async def answer(self, device_id: str, call_id: Any) -> str | None:
        """A phone pressed Answer. None when it won; else the error code:
        ``not_ringing`` (no such call for this phone) or
        ``already_answered``."""
        call = self.calls.get(call_id) if isinstance(call_id, str) else None
        if call is None or device_id not in call.rung:
            return "not_ringing"
        if call.state != "ringing":
            return "already_answered" if call.answered_by is not None else "not_ringing"
        line = self.lines.get(device_id)
        call.state = "answered"
        call.answered_by = device_id
        call.answered_name = (line.person_name if line is not None else None) or call.person_name
        call.audio_deadline = asyncio.get_running_loop().time() + AUDIO_OPEN_SEC
        call.finish("answered")
        for other in call.rung - {device_id}:
            peer = self.lines.get(other)
            if peer is not None:
                await peer.send({"type": "ring_cancel", "call_id": call.call_id, "reason": "answered_elsewhere"})
        return None

    def decline(self, device_id: str, call_id: Any, reason: Any) -> bool:
        call = self.calls.get(call_id) if isinstance(call_id, str) else None
        if call is None or device_id not in call.rung or call.state != "ringing":
            return False
        (call.busy if reason == "busy" else call.declined).add(device_id)
        self._settle(call)
        return True

    def cancel_room(self, room_id: str) -> PersonCall | None:
        """The room hung up while it rang, or after the answer but before
        the bridge opened (``open``: the phone's audio socket is up and
        proven, the room's microphone not yet bridged). Returns the call it
        stopped. The ring task checks ``outcome`` right before it bridges,
        so the microphone never opens after a hang-up."""
        call = self.room_ringing(room_id)
        if call is None or call.state not in ("ringing", "answered", "opening", "open"):
            return None
        call.state = "ended"
        call.outcome = "cancelled"
        call.done.set()
        if call.audio is not None and not call.audio.done():
            call.audio.set_result(None)
        leg = call.leg
        if leg is not None:
            leg.give_up()
        return call

    def pending_audio(self, call_id: str, device_id: str) -> PersonCall | None:
        """The answered call ``call_id`` waiting for ``device_id``'s audio
        socket, or None (looked at, not used up)."""
        call = self.calls.get(call_id)
        if call is None or call.state != "answered" or call.answered_by != device_id:
            return None
        if call.audio is None or call.audio.done():
            return None
        if asyncio.get_running_loop().time() > call.audio_deadline:
            return None
        return call

    def reserve_audio(self, call_id: str, device_id: str) -> PersonCall | None:
        """Use the call id up: the one audio socket the call gets, opened
        in time by the device that answered. The proof comes next
        (:meth:`audio_proven` or :meth:`fail_audio`)."""
        call = self.pending_audio(call_id, device_id)
        if call is None:
            return None
        call.state = "opening"
        return call

    @staticmethod
    def audio_proven(call: PersonCall) -> bool:
        """The reserved socket proved its ring key: the call may open,
        unless the room hung up meanwhile."""
        if call.state != "opening" or call.audio is None or call.audio.done():
            return False
        call.state = "open"
        return True

    @staticmethod
    def fail_audio(call: PersonCall) -> None:
        """The answering phone's audio socket failed its proof: the call
        won't open."""
        call.state = "ended"
        if call.audio is not None and not call.audio.done():
            call.audio.set_result(None)


def registry(app: Any) -> CallRegistry:
    """The app's call registry, made on first use."""
    state = app.state
    reg = getattr(state, "calls", None)
    if not isinstance(reg, CallRegistry):
        reg = CallRegistry()
        state.calls = reg
        state.calls_ringing = reg.ringing_rooms
    return reg


# ─── The ringing line ────────────────────────────────────────────────────


async def run_line(reg: CallRegistry, line: ListenLine) -> None:
    """Read a ringing line's frames until it closes: ``answer`` and
    ``decline`` (``{"type": "decline", "call_id", "reason": "declined" |
    "busy"}``). Anything else is ignored."""
    ws = line.ws
    while True:
        try:
            msg = await ws.receive()
        except Exception:  # noqa: BLE001 — gone
            return
        if msg.get("type") == "websocket.disconnect":
            return
        raw = msg.get("text")
        if not raw or len(raw) > LINE_FRAME_MAX:
            continue
        try:
            frame = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(frame, dict):
            continue
        kind, call_id = frame.get("type"), frame.get("call_id")
        if kind == "answer":
            code = await reg.answer(line.device_id, call_id)
            if code is None:
                await line.send({"type": "answered", "call_id": call_id,
                                 "audio_path": f"/v1/calls/{call_id}/audio",
                                 "open_within_sec": int(AUDIO_OPEN_SEC)})
            else:
                await line.send({"type": "error", "code": code, "call_id": call_id if valid_call_id(call_id)
                                 else None})
        elif kind == "decline":
            reason = frame.get("reason") if frame.get("reason") in ("declined", "busy") else "declined"
            reg.decline(line.device_id, call_id, reason)
        elif kind == "ping":
            await line.send({"type": "pong"})


# ─── A room calls a person ───────────────────────────────────────────────


def _said_name(name: str | None) -> str:
    from domovoi.person_names import spoken_name

    n = spoken_name(name)          # "Joe Jr", never "Joe Jr." (TTS says the dot)
    return n[:80] if n else "They"


async def _say(room: Any, text: str) -> None:
    say = getattr(room, "say_call_line", None)
    if say is None:
        return
    try:
        await say(text)
    except Exception as e:  # noqa: BLE001 — a line the room didn't hear
        log.debug("calls: line to %s not said (%s)", getattr(room, "room_id", "?"), type(e).__name__)


async def _ringback(room: Any, call: PersonCall, stop: asyncio.Event, *, while_ringing: bool = True) -> None:
    """The soft ringback, every few seconds, while it rings (or, with
    ``while_ringing`` False, until ``stop``: an away phone answered and its
    link is still coming up). A beat first, so the room's "Calling Mom."
    finishes. Stopped by ``stop``, never cancelled: a cue cut off halfway
    would leave the room's satellite waiting for the end of a reply."""
    from domovoi.dropin_chimes import RINGBACK_PCM

    play = getattr(room, "say_call_line", None)
    if play is None:
        return

    async def pause(sec: float) -> bool:
        try:
            await asyncio.wait_for(stop.wait(), timeout=sec)
            return False
        except asyncio.TimeoutError:
            return True

    if not await pause(1.0):
        return
    while (call.state == "ringing" or not while_ringing) and not stop.is_set():
        try:
            await play(None, pcm=RINGBACK_PCM)
        except Exception:  # noqa: BLE001 — skip this one
            pass
        if not await pause(RINGBACK_EVERY_SEC):
            return


async def _stop_ringback(task: asyncio.Task[None] | None, stop: asyncio.Event) -> None:
    stop.set()
    if task is None:
        return
    try:
        await asyncio.wait_for(asyncio.shield(task), timeout=5.0)
    except Exception:  # noqa: BLE001 — a cue that hung: let it go
        pass


async def _log(fn: Any, *args: Any, **kw: Any) -> Any:
    from domovoi.db.session import session_scope

    try:
        async with session_scope() as s:
            return await fn(s, *args, **kw)
    except Exception as e:  # noqa: BLE001 — a log line that failed never breaks a call
        log.warning("calls: the log couldn't be written (%s)", type(e).__name__)
        return None


#: What the room says for each way a call to a person didn't open.
def outcome_words(outcome: str, name: str) -> str | None:
    return {
        "no_answer": f"{name} didn't answer.",
        "busy": f"{name} is on another call.",
        "unreachable": f"{name}'s phone isn't connected to the house right now, so I can't ring it.",
        "not_connected": f"{name}'s phone couldn't open the call.",
        # Answered away, and no direct link could be made (calls from away).
        "not_connected_away": f"{name} answered, but the call couldn't connect from where they are.",
    }.get(outcome)


async def run_person_call(app: Any, room: Any, call: PersonCall) -> None:
    """Ring, wait for the first answer, then bridge the room with the
    answering phone's audio socket, or say how it ended."""
    reg = registry(app)
    name = _said_name(call.person_name)
    timeout = float(getattr(settings, "dropin_ring_timeout_sec", 30.0) or 30.0)
    call.ring_until = datetime.now(timezone.utc) + timedelta(seconds=timeout)
    ring_task: asyncio.Task[None] | None = None
    stop_ring = asyncio.Event()
    opened = False
    refusal: str | None = None
    try:
        call.log_id = await _log(calls_store.log_person_call, room_id=call.room_id, person_id=call.person_id,
                                 caller_person_id=call.caller_person_id)
        reachable = reg.reachable(sorted(call.rung))
        call.rung = set(reachable)
        sent: list[str] = []
        if reachable:
            event = {"type": "ring", "call_id": call.call_id,
                     "from": {"kind": "room", "room_id": call.room_id, "label": call.room_label},
                     "ring_until": call.ring_until.isoformat()}
            sent = [d for d in reachable if await reg.lines[d].send(event)]
            call.rung = set(sent)
        if not sent:
            call.state = "ended"
            call.finish("unreachable")
        else:
            # The room's music steps aside while it rings (as a rung room's
            # does); it comes back if the call doesn't open.
            suppress = getattr(room, "_suppress_music_for", None)
            if suppress is not None:
                await suppress(room)
            ring_task = asyncio.ensure_future(_ringback(room, call, stop_ring))
            loop = asyncio.get_running_loop()
            deadline = loop.time() + timeout
            while not call.done.is_set():
                left = deadline - loop.time()
                if left <= 0:
                    break
                if call.room_id not in getattr(app.state, "active_sessions", {}):
                    reg.cancel_room(call.room_id)   # the room went away
                    break
                try:
                    await asyncio.wait_for(call.done.wait(), timeout=min(1.0, left))
                except asyncio.TimeoutError:
                    pass
            if not call.done.is_set():
                call.state = "ended"
                call.finish("no_answer")
                for d in call.rung:
                    line = reg.lines.get(d)
                    if line is not None:
                        await line.send({"type": "ring_cancel", "call_id": call.call_id, "reason": "timeout"})
            elif call.outcome == "cancelled":
                for d in call.rung:
                    line = reg.lines.get(d)
                    if line is not None and d != call.answered_by:
                        await line.send({"type": "ring_cancel", "call_id": call.call_id,
                                         "reason": "caller_ended"})
        await _stop_ringback(ring_task, stop_ring)
        ring_task = None

        if call.outcome == "answered":
            # An away phone's answer (its line is the away link): its audio
            # comes over a direct link that takes seconds to set up, so the
            # room keeps hearing the ringback, and "Dad answered." is said
            # only once that link is up (Testing: it came ~20 s early).
            answered_away = call.away_answer or getattr(reg.lines.get(call.answered_by), "away", False)
            if call.log_id is not None:
                await _log(calls_store.log_answered, call.log_id, call.answered_by,
                           "direct" if answered_away else "lan")
            who = _said_name(call.answered_name)
            if not answered_away:
                await _say(room, f"{who} answered.")
            peer = None
            if call.audio is not None:
                connecting = asyncio.Event()
                cue = asyncio.ensure_future(_ringback(room, call, connecting, while_ringing=False)) \
                    if answered_away else None
                # The answering phone's socket, its proof and the bridge
                # all fit in the window (plus the proof's own).
                left = max(0.0, call.audio_deadline - asyncio.get_running_loop().time()) + PROOF_WINDOW_SEC
                try:
                    peer = await asyncio.wait_for(asyncio.shield(call.audio), timeout=left)
                except asyncio.TimeoutError:
                    peer = None
                finally:
                    await _stop_ringback(cue, connecting)
            if answered_away and peer is not None and call.outcome != "cancelled":
                await _say(room, f"{who} answered.")
            if peer is None:
                if call.outcome != "cancelled":
                    # An away answer that ran out of time says "from where
                    # they are" too, with or without a reason.
                    away = call.fail_reason or call.away_answer
                    call.outcome = "not_connected_away" if away else "not_connected"
            elif call.outcome == "cancelled":
                # The room hung up after the answer: never bridge.
                peer.give_up()
            elif room.room_id != call.room_id:
                # The asking satellite was moved while it rang: its
                # microphone doesn't open in another room.
                call.outcome = "not_connected"
                peer.give_up()
            else:
                peer.call_log_id = call.log_id
                peer.call_peer_label = who
                # A call a person answered: a mute leaves it up (mic_state).
                peer.person_call = True
                gone = getattr(peer, "_gave_up", None)

                def still_wanted() -> bool:
                    # Hung up in the room, or the answering phone has dropped.
                    return call.outcome != "cancelled" and not (gone is not None and gone())

                refusal = await room._begin_dropin(peer, rooms=((room, call.room_id),),
                                                   still_wanted=still_wanted)
                opened = room.dropin_peer is peer
                if not opened:
                    if call.outcome != "cancelled":
                        call.outcome = "not_connected"
                    if refusal == mic_state.CODE:
                        await peer._safe_send_text(
                            {"type": "error", "code": refusal, "detail": mic_state.ONE})
                    peer.give_up()
                else:
                    peer.bridged.set()
        if not opened:
            outcome = call.outcome or "no_answer"
            if outcome == "answered":
                outcome = "not_connected"
            if call.log_id is not None:
                await _log(calls_store.log_not_opened, call.log_id,
                           "not_connected" if outcome == "not_connected_away" else outcome)
            words = outcome_words(outcome, name)
            if refusal == dropin_common.LOG_UNAVAILABLE and outcome != "cancelled":
                words = dropin_common.LOG_UNAVAILABLE_WORDS
            if refusal == mic_state.CODE and outcome != "cancelled":
                words = "This room's microphone is muted, so the call didn't connect."
            if words:
                await _say(room, words)
            restore = getattr(room, "_restore_music_for", None)
            if restore is not None and outcome != "cancelled":
                await restore(room)
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001 — a call that broke ends plainly
        log.warning("calls: the call from %s failed (%s)", call.room_id, type(e).__name__)
    finally:
        stop_ring.set()
        reg.close_call(call)
        log.info("calls: %s rang a person: %s", call.room_id, "opened" if opened else (call.outcome or "ended"))


_TASKS: set[asyncio.Task[None]] = set()


def start_person_call(app: Any, room: Any, plan: dict[str, Any]) -> PersonCall | None:
    """Begin ringing for a room's "call <person>" (the handler checked who
    and that someone is reachable; this checks again that the room is still
    free). Returns the call, or None when the room got busy meanwhile."""
    reg = registry(app)
    room_id = room.room_id
    if room_id in getattr(app.state, "active_dropins", {}) or reg.room_ringing(room_id) is not None:
        return None
    if getattr(room, "dropin_peer", None) is not None:
        return None
    call = reg.open_call(
        room_id=room_id, room_label=str(plan.get("room_label") or room_id.replace("_", " ")),
        person_id=int(plan["person_id"]), person_name=str(plan.get("name") or ""),
        devices=list(plan.get("devices") or []), kids_room=bool(plan.get("kids_room")),
        caller_person_id=plan.get("caller_person_id"),
    )
    task = asyncio.ensure_future(run_person_call(app, room, call))
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)
    return call


# ─── The answering phone's audio ─────────────────────────────────────────


class CallAudioSession(PhoneDropinSession):
    """The answering phone's leg: a phone drop-in peer the ring task
    bridges with the room (``StreamSession._begin_dropin``), so the light,
    the chimes, music and the log are the drop-in's. The room placed the
    call; this never rings anything."""

    def __init__(self, ws: Any, *, phone_id: str, call: PersonCall) -> None:
        super().__init__(ws, phone_id=phone_id, target_room=call.room_id)
        self.call = call
        self.call_log_id: int | None = call.log_id
        self.call_peer_label: str | None = None
        self.bridged = asyncio.Event()
        # (Not `_gave_up`: that is the phone leg's "did my socket go" check.)
        self._abandoned = False

    def give_up(self) -> None:
        self._abandoned = True
        self.bridged.set()

    async def _until_bridged(self) -> None:
        """Wait for the ring task, watching this phone's socket meanwhile.
        Audio that arrives before the call is open is dropped."""
        bridged = asyncio.ensure_future(self.bridged.wait())
        try:
            while not bridged.done():
                read = self._reading
                await asyncio.wait({bridged, read}, return_when=asyncio.FIRST_COMPLETED)
                if bridged.done():
                    return  # what the read brought is the pump's
                if self._gave_up():
                    await bridged
                    return
                self._reading = asyncio.ensure_future(self.ws.receive())
        finally:
            if not bridged.done():
                bridged.cancel()

    async def run(self) -> None:
        """The socket is open and proven; hand this leg to the ring task
        and relay until either side hangs up."""
        app = self.ws.app
        app.state.satellite_full_duplex[self.room_id] = True
        try:
            if self.call.audio is None or self.call.audio.done():
                await self._safe_send_text({"type": "error", "code": "call_gone"})
                return
            self.call.leg = self
            # A read is left open from here, so a phone that drops while the
            # call is being checked is seen before the room's mic opens.
            self._reading = asyncio.ensure_future(self.ws.receive())
            self.call.audio.set_result(self)
            try:
                await asyncio.wait_for(self._until_bridged(), timeout=AUDIO_OPEN_SEC + 20.0)
            except asyncio.TimeoutError:
                self._abandoned = True
            if self._abandoned or self.dropin_peer is None:
                await self._safe_send_text({"type": "dropin_end", "reason": "failed"})
                return
            await self._pump()
        finally:
            if self._reading is not None and not self._reading.done():
                self._reading.cancel()
            peer = self.dropin_peer
            if peer is not None:
                await peer._end_dropin(ended_by=self.room_id, status="ended")
            app.state.satellite_full_duplex.pop(self.room_id, None)
            await self._close()


def phone_leg_id(device_id: str) -> str:
    """The bridge's id for a phone's leg (``phone-<…>``, the namespace the
    LAN drop-in uses, so busy checks are the same)."""
    from domovoi.phone_voice import PHONE_ID_RE

    if PHONE_ID_RE.match(device_id) and len(device_id) <= 58:
        return f"phone-{device_id}"
    import hashlib

    return "phone-" + hashlib.sha256(device_id.encode("utf-8")).hexdigest()[:24]
