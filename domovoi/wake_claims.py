"""One turn per wake word, from the best microphone (rooms slice 3, 1.5.0).

Several satellites in a room (or in rooms linked as hearing each other,
``room_hear_links``) hear one "hey Domovoi". The wire contract is in
docs/uml/satellite-protocol.md, "One turn per wake word"; in short:

* the FIRST ``wake_claim`` of a group owns the turn, answered at once
  (``wake_grant`` role owner) — no window, no wait;
* later claims while the turn captures are quiet: no chime, and up to
  :data:`STREAM_MS` of the command streamed (within :data:`JOIN_WINDOW_SEC`
  of the first claim; after it, or when the owner can't be compared, they
  stand down with ``stream_ms: 0``);
* each stream is scored on its first :data:`SCORE_FRAMES` frames: the
  90th-percentile frame level over that device's own pre-wake floor
  (:func:`mic_score`, spike 0a's ``adaptive_gate.mic_score``); one stream
  is picked, the rest are dropped unread and never stored — except, when
  the owner is picked, the next best quiet stream, the STANDBY: it goes on
  (``capture_keep``) in memory only and is dropped unread when the owner's
  capture ends;
* the owner muted mid-capture (``capture_cancel`` reason ``"muted"``):
  the turn passes to the picked quiet stream, the standby or (before the
  pick) the best live quiet stream; none: the turn ends quietly. Nothing
  of the muted device is used;
* a claim while the group's answer plays is a barge-in: the answer stops on
  every speaker and the claim owns a new turn;
* an older device (no ``wake_claim``) whose capture starts while another
  device's turn is capturing in its group is a duplicate: dropped.

A room with one satellite and no links never sees any of this: its devices
are told ``room.claim: false`` and wake as before.

The arbiter holds sessions (``streaming.StreamSession``) but touches only a
few of their attributes, so the tests drive it with fakes.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import math
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from domovoi.endpointing import pcm_dbfs

log = logging.getLogger(__name__)

ABILITY = "wake_claim"
#: The `ready` feature that says the core takes `capture_cancel`.
CANCEL_FEATURE = "capture_cancel"
#: How much of the command a quiet listener streams.
STREAM_MS = 2000
#: Claims this soon after a turn's first claim join it as quiet streams.
JOIN_WINDOW_SEC = 1.5
FRAME_MS = 30
#: The score reads each stream's first 1.5 s; the pick is made as soon as
#: any stream has that much (or the owner's capture ends).
SCORE_FRAMES = 1500 // FRAME_MS
#: A stream with less than this by the pick is not scored.
MIN_SCORED_FRAMES = 300 // FRAME_MS
LEVEL_PERCENTILE = 90.0
#: How long a turn waits for a picked quiet stream's ``quiet_end``.
HANDOVER_WAIT_SEC = 15.0
#: A device that claims nothing says on its `utterance_start` how long ago it
#: heard the wake (`wake_ms`; it may have played a greeting of several seconds
#: since). Heard before the group's turn stopped capturing, give or take the
#: two detectors and the link: the same spoken moment.
SAME_MOMENT_SLACK_SEC = 0.25
#: How long an ended capture is remembered for that: well past the longest
#: acknowledgement a released device plays before it starts (4 s).
ENDED_KEEP_SEC = 15.0
#: A capture that never ended (its owner went quiet) stops holding the group.
STALE_CAPTURE_SEC = 40.0
#: Cap on a kept quiet stream (the owner's own cap is 60 s).
MAX_STREAM_BYTES = 60 * 16_000 * 2
#: How a kept quiet stream says it heard the command to its end. A turn
#: passed on from a muted owner uses no other (``limit`` is only the first
#: :data:`STREAM_MS` of it).
WHOLE_COMMAND = frozenset({"vad_silence_after_speech", "max_record_seconds"})


# ── the score ─────────────────────────────────────────────────────────────


def percentile(values: list[float], pct: float) -> float | None:
    """Nearest-rank percentile of the finite values (None if none)."""
    xs = sorted(v for v in values if not math.isinf(v) and not math.isnan(v))
    if not xs:
        return None
    k = min(len(xs) - 1, max(0, int(round(pct / 100.0 * (len(xs) - 1)))))
    return xs[k]


def mic_score(floor_dbfs: float | None, levels: list[float]) -> float | None:
    """The command's loudness over this device's own background, in dB:
    the 90th-percentile frame level of the first :data:`SCORE_FRAMES`
    frames minus the pre-wake floor the device reported. None when either
    is unknown or there is too little of the command."""
    head = levels[:SCORE_FRAMES]
    if floor_dbfs is None or len(head) < MIN_SCORED_FRAMES:
        return None
    level = percentile(head, LEVEL_PERCENTILE)
    return None if level is None else level - floor_dbfs


def clean_floor(raw: Any) -> float | None:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    v = float(raw)
    return v if -130.0 <= v <= 0.0 else None


def clean_claim_id(raw: Any) -> int | None:
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        return None
    return raw


# ── turns ─────────────────────────────────────────────────────────────────


@dataclass
class Stream:
    """One device's audio of a turn: the owner's capture (levels only, its
    PCM stays in its session) or a quiet stream (levels and PCM, in memory
    until the pick)."""

    session: Any
    claim: int | None
    floor_dbfs: float | None
    quiet: bool
    levels: list[float] = field(default_factory=list)
    pcm: bytearray = field(default_factory=bytearray)
    ended: bool = False
    dropped: bool = False
    #: The device was muted during the turn: none of it is to be used.
    muted: bool = False
    #: Its `quiet_end` came. A stream cut off without one (the link dropped,
    #: or it never came) may have been muted unheard: it is not used either.
    clean: bool = False
    done: asyncio.Event = field(default_factory=asyncio.Event)
    #: Told to go on to the end of the command (``capture_keep``).
    kept: bool = False
    #: Its `quiet_end`'s reason.
    reason: str = ""
    #: At least one frame of it has arrived.
    heard: bool = False
    #: The room the microphone was in when the stream began.
    room_id: str = ""

    def __post_init__(self) -> None:
        self.room_id = self.room_id or getattr(self.session, "room_id", "")

    @property
    def satellite_id(self) -> str:
        return self.session.satellite_id

    def score(self) -> float | None:
        return mic_score(self.floor_dbfs, self.levels)


@dataclass
class Turn:
    id: str
    rooms: frozenset[str]
    owner: Any
    started: float
    comparable: bool
    streams: dict[str, Stream] = field(default_factory=dict)
    capturing: bool = True
    winner: str | None = None
    scores: dict[str, float | None] = field(default_factory=dict)
    #: The next best quiet stream, kept beside an owner that was picked, in
    #: case the owner is muted before its capture ends.
    standby: str | None = None
    #: The owner was muted and the turn passed to :attr:`winner`'s stream.
    handed: bool = False

    @property
    def owner_stream(self) -> Stream:
        return self.streams[self.owner.satellite_id]


Sender = Callable[[Any, dict[str, Any]], Awaitable[None]]


async def _send(session: Any, frame: dict[str, Any]) -> None:
    await session._safe_send_text(frame)


class Arbiter:
    def __init__(self, registry: Any, *, clock: Callable[[], float] = time.monotonic,
                 send: Sender = _send,
                 cut_room_speech: Callable[[str], None] | None = None,
                 near_wake: Callable[[str, str], None] | None = None) -> None:
        self.registry = registry
        self.clock = clock
        self.send = send
        #: Stops the synced answer in a room (room playout), set by the app.
        self.cut_room_speech = cut_room_speech
        self.links: dict[str, set[str]] = {}
        #: Wakes heard in two unlinked rooms at once feed the Rooms page's
        #: "can hear each other" suggestion (domovoi/room_hear_suggestions.py).
        from domovoi.room_hear_suggestions import NearWakes

        self.near = NearWakes(near_wake or (lambda a, b: None))
        self.turns: list[Turn] = []
        #: Captures that ended with an answer to come: (rooms, when, owner,
        #: turn). Taken back should the words turn out to need none.
        self.ended: list[tuple[frozenset[str], float, str, str]] = []
        self._ids = itertools.count(1)
        #: "Stop streaming" frames on their way (kept so none is collected).
        self._stopping: set[asyncio.Task] = set()

    # ── groups ─────────────────────────────────────────────────────────
    def set_links(self, pairs: list[tuple[str, str]]) -> None:
        links: dict[str, set[str]] = {}
        for a, b in pairs:
            links.setdefault(a, set()).add(b)
            links.setdefault(b, set()).add(a)
        self.links = links

    async def refresh_links(self) -> None:
        from sqlalchemy import text

        from domovoi.db.session import session_scope

        async with session_scope() as s:
            rows = (await s.execute(text("SELECT room_a, room_b FROM room_hear_links"))).all()
        self.set_links([(r[0], r[1]) for r in rows])

    def group(self, room_id: str) -> frozenset[str]:
        """The room and the rooms marked as hearing it."""
        return frozenset({room_id, *self.links.get(room_id, ())})

    def heard_wake(self, room_id: str) -> None:
        """A wake word in ``room_id`` (claimed or not): another room's wake
        moments before, outside this group, counts toward a link suggestion."""
        self.near.heard(room_id, self.group(room_id), self.clock())

    def claim_flag(self, room_id: str) -> bool:
        """``room.claim``: another satellite is in the room or a linked one."""
        devices: set[str] = set()
        for r in self.group(room_id):
            devices.update(self.registry.devices_in(r))
        return len(devices) > 1

    # ── turn bookkeeping ───────────────────────────────────────────────
    def _live(self, session: Any) -> bool:
        sats = getattr(self.registry, "satellites", None)
        return sats is None or sats.get(session.satellite_id) is session

    def answering(self, turn: Turn) -> bool:
        """The turn's answer is still being worked out or still playing."""
        task = getattr(turn.owner, "_response_task", None)
        if task is not None and not task.done():
            return True
        return bool(getattr(turn.owner, "room_speech_playing", lambda: False)())

    def _prune(self) -> None:
        now = self.clock()
        keep = []
        for t in self.turns:
            if not self._live(t.owner):
                self._release(t)
                continue
            if t.capturing and now - t.started > STALE_CAPTURE_SEC:
                self._release(t)
                continue
            if not t.capturing and not self.answering(t) and not self._waiting(t):
                # Done: its quiet streams are let go as well, or a device
                # whose stream never sent `quiet_end` (one that failed
                # open, then heard `quiet`) keeps pointing at it and its
                # next captures' audio is fed to a turn that is gone.
                self._release(t)
                continue
            keep.append(t)
        self.turns = keep

    def _waiting(self, t: Turn) -> bool:
        """A picked quiet stream the turn still waits for."""
        s = t.streams.get(t.winner or "")
        return s is not None and s.quiet and not s.done.is_set()

    def _still_capturing(self, t: Turn) -> bool:
        """The turn's command is still being heard: by its owner, or by the
        stream it passed to."""
        return t.capturing or (t.handed and self._waiting(t))

    def _release(self, t: Turn) -> None:
        for sid, s in t.streams.items():
            if s.quiet:
                if sid != t.winner:
                    # The picked stream's audio stays for its Handover,
                    # which takes it (and clears it) when it reads it.
                    s.pcm.clear()
                self.let_go(s)

    def let_go(self, s: Stream) -> None:
        """Nothing will read this quiet stream any more: a device that may
        still be streaming it is told to stop (``end_capture {claim}``).
        Safe to call again."""
        if not s.ended and not s.dropped:
            s.dropped = True
            self._tell_stop(s)
        s.done.set()
        if getattr(s.session, "quiet_stream", None) is s:
            s.session.quiet_stream = None
            self._hush_tail(s)

    @staticmethod
    def _hush_tail(s: Stream) -> None:
        """A stream let go before its `quiet_end` may have frames on the
        way: they are the stream's, never a call's or anyone else's."""
        hush = getattr(s.session, "swallow_stream_tail", None)
        if s.heard and not s.ended and callable(hush):
            hush()

    def _tell_stop(self, s: Stream) -> None:
        self._post(s, {"type": "end_capture", "claim": s.claim})

    def _post(self, s: Stream, frame: dict[str, Any]) -> None:
        """Send a quiet stream's device a frame without waiting."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(self.send(s.session, frame))
        self._stopping.add(task)
        task.add_done_callback(self._stopping.discard)

    def _note_ended(self, t: Turn) -> None:
        now = self.clock()
        self.ended = [e for e in self.ended if now - e[1] <= ENDED_KEEP_SEC]
        self.ended.append((t.rooms, now, t.owner.satellite_id, t.id))
        t.owner.ended_mark = t.id

    def _late_wake(self, session: Any, ctrl: dict[str, Any]) -> bool:
        """A wake word another device of the group had already been heard
        for: this one says so late (its greeting played first), after that
        capture ended. No `wake_ms`, or a wake heard since: a new one."""
        ms = ctrl.get("wake_ms")
        if type(ms) is not int or not 0 <= ms < 3_600_000:
            return False
        now = self.clock()
        heard = now - ms / 1000
        return any(
            session.room_id in rooms and session.satellite_id != owner
            and now - at <= ENDED_KEEP_SEC and heard <= at + SAME_MOMENT_SLACK_SEC
            for rooms, at, owner, _turn in self.ended)

    def unanswered(self, turn_id: str) -> None:
        """A turn whose capture ended turned out to need no answer (talk
        not meant for the house, a false wake, nothing usable): a device that
        heard the same wake and starts late is served after all. Only this
        turn is forgotten; another turn's answer still counts."""
        self.ended = [e for e in self.ended if e[3] != turn_id]
        for t in list(self.turns):
            if t.id == turn_id:
                # Gone, so that start is no barge-in over its last steps.
                self.turns.remove(t)
                self._release(t)

    def capture_over(self, session: Any, *, claim: int | None = None,
                     answered: bool = False) -> bool:
        """The owner's capture ended with nothing left to pick: this server
        ended it early, it was cancelled or thrown away. Its turn stops
        capturing, no ``capture_keep`` follows, and every quiet stream of it
        is let go. ``claim``: only the turn that claim owns. A normal
        ``utterance_end`` goes to :meth:`on_owner_end` instead. Safe to call
        again; False when the session had no capturing turn."""
        t = self._owned(session)
        if t is None or (claim is not None and t.owner_stream.claim != claim):
            return False
        t.capturing = False
        if answered:
            self._note_ended(t)
        if t.winner is None:
            t.winner = t.owner.satellite_id
        for s in t.streams.values():
            if s.quiet:
                s.pcm.clear()
                self.let_go(s)
        return True

    @staticmethod
    def end_quiet_stream(session: Any) -> None:
        """The device is capturing on its own now (an ``utterance_start``,
        or a claim it owns): a quiet stream still on file for it is over.
        A device never sends ``utterance_start`` for a quiet stream, so
        one left here is a claim answered ``quiet`` after the device
        failed open and captured as owner instead: it never sends
        ``quiet_end``, and until now every later frame of audio from it
        went to that stream (the dining room, 2026-12-04: seven turns in
        a row heard nothing). Ended and dropped: never picked, never
        waited for."""
        s = getattr(session, "quiet_stream", None)
        if s is None:
            return
        session.quiet_stream = None
        s.ended = True
        s.dropped = True
        s.pcm.clear()
        s.done.set()

    def turn_of(self, room_id: str) -> Turn | None:
        self._prune()
        for t in self.turns:
            if room_id in t.rooms:
                return t
        return None

    def _new_turn(self, owner: Any, *, floor: float | None, claim: int | None,
                  comparable: bool) -> Turn:
        t = Turn(id=f"t{next(self._ids)}", rooms=self.group(owner.room_id), owner=owner,
                 started=self.clock(), comparable=comparable)
        t.streams[owner.satellite_id] = Stream(owner, claim, floor, quiet=False)
        self.turns.append(t)
        return t

    async def _barge(self, turn: Turn | None, rooms: frozenset[str], *,
                     barge: bool = False) -> None:
        """A new wake in a group whose sound is playing: the answer stops on
        every speaker, the previous turn ends. ``barge``: a real barge-in
        (a ``barge_in`` frame or capture, a claim with ``barge_in: true``),
        not a plain wake word — the cut turn's music start is undone, also
        one that has just ended its turn (TURN-18,
        ``StreamSession._undo_late_music_start``)."""
        if turn is not None:
            self.turns.remove(turn)
            self._release(turn)
            task = getattr(turn.owner, "_response_task", None)
            if barge:
                turn.owner._barged_task = task
            if task is not None and not task.done():
                task.cancel()
        sats = getattr(self.registry, "satellites", {}) or {}
        for sess in list(sats.values()):
            if barge and sess.room_id in rooms:
                undo = getattr(sess, "_undo_late_music_start", None)
                if callable(undo):
                    try:
                        undo()
                    except Exception as e:  # noqa: BLE001 — never fails a wake
                        log.warning("wake claims: undoing %s's music start failed: %s",
                                    sess.room_id, e)
            if sess.room_id in rooms:
                cut = getattr(sess, "_cut_announcement", None)
                if cut is not None:
                    cut()
                if hasattr(sess, "_room_play_end_us"):
                    sess._room_play_end_us = 0.0
        if self.cut_room_speech is not None:
            for r in rooms:
                try:
                    self.cut_room_speech(r)
                except Exception as e:  # noqa: BLE001 — a barge-in never fails a wake
                    log.warning("wake claims: cutting %s's answer failed: %s", r, e)

    # ── frames from the devices ────────────────────────────────────────
    async def on_claim(self, session: Any, ctrl: dict[str, Any]) -> dict[str, Any]:
        """A ``wake_claim``: answered at once. Returns the grant sent."""
        claim = clean_claim_id(ctrl.get("claim"))
        floor = clean_floor(ctrl.get("floor_dbfs"))
        self.heard_wake(session.room_id)
        session.quiet_claim = None
        t = self.turn_of(session.room_id)
        if t is not None and self._still_capturing(t) and t.owner is not session:
            # A device told `quiet` never captures on this claim.
            session.quiet_claim = claim
            stream_ms = 0
            if (t.comparable and t.winner is None
                    and self.clock() - t.started <= JOIN_WINDOW_SEC
                    and session.satellite_id not in t.streams):
                stream_ms = STREAM_MS
                s = Stream(session, claim, floor, quiet=True)
                t.streams[session.satellite_id] = s
                session.quiet_stream = s
            grant = {"type": "wake_grant", "claim": claim, "turn": t.id,
                     "role": "quiet", "stream_ms": stream_ms}
            await self.send(session, grant)
            return grant
        rooms = self.group(session.room_id)
        # `barge_in: true`: the device heard the wake word over the room's
        # answer (its own, or the synced playout's `speech`); trusted as
        # well as this server's own view of what is playing.
        if t is not None or self._speaking(rooms) or ctrl.get("barge_in") is True:
            await self._barge(t, rooms, barge=ctrl.get("barge_in") is True)
        self.end_quiet_stream(session)
        t = self._new_turn(session, floor=floor, claim=claim, comparable=floor is not None)
        session.owner_claim = claim
        grant = {"type": "wake_grant", "claim": claim, "turn": t.id, "role": "owner"}
        await self.send(session, grant)
        log.info("wake claims: %s owns turn %s (rooms %s)", session.satellite_id, t.id,
                 ",".join(sorted(t.rooms)))
        return grant

    def _speaking(self, rooms: frozenset[str]) -> bool:
        sats = getattr(self.registry, "satellites", {}) or {}
        for sess in sats.values():
            if sess.room_id in rooms and bool(
                getattr(sess, "room_speech_playing", lambda: False)()
            ):
                return True
        return False

    async def on_capture_start(self, session: Any, ctrl: dict[str, Any]) -> bool:
        """An ``utterance_start``. False drops the capture: a duplicate of a
        turn another device owns (an older device, or a claim answered
        quiet after the device failed open)."""
        trigger = ctrl.get("trigger")
        self.end_quiet_stream(session)
        claim = clean_claim_id(ctrl.get("claim"))
        if claim is not None and claim == getattr(session, "quiet_claim", None):
            # It failed open before the `quiet` reached it. Dropped also
            # when the owner's capture is over by now: run, it would answer
            # half a command a second time.
            log.info("wake claims: dropped %s's capture, its claim was answered quiet",
                     session.satellite_id)
            return False
        if trigger == "wake_word" and clean_claim_id(ctrl.get("claim")) is None:
            self.heard_wake(session.room_id)  # a device that doesn't claim
            if self._late_wake(session, ctrl):
                log.info("wake claims: dropped %s's capture, a late start for a wake "
                         "already answered", session.satellite_id)
                return False
        t = self.turn_of(session.room_id)
        if t is not None and t.owner is session:
            if trigger in ("followup", "push_to_talk"):
                # A new capture that isn't the wake's: that one is over.
                self.capture_over(session)
                return True
            if t.capturing:
                return True  # its own turn's capture
            # The owner woke again after its turn: a new turn.
            return await self._owner_without_claim(session, ctrl, previous=t)
        if t is not None and self._still_capturing(t):
            if trigger in ("followup", "push_to_talk"):
                return True
            log.info("wake claims: dropped %s's capture, a duplicate of turn %s (owner %s)",
                     session.satellite_id, t.id, t.owner.satellite_id)
            return False
        if clean_claim_id(ctrl.get("claim")) is not None:
            return True  # a claim whose turn is gone (pruned): carry on
        return await self._owner_without_claim(session, ctrl, previous=t)

    async def _owner_without_claim(self, session: Any, ctrl: dict[str, Any], *,
                                   previous: Turn | None = None) -> bool:
        """A capture that claimed nothing (an older device, or any device in
        a room whose ``claim`` is false): in a shared group it owns a turn
        nobody can be compared with, so duplicates of it are dropped."""
        if ctrl.get("trigger") not in ("wake_word", "barge_in"):
            return True
        rooms = self.group(session.room_id)
        if previous is not None or (ctrl.get("trigger") == "barge_in" and self._speaking(rooms)):
            await self._barge(previous, rooms, barge=ctrl.get("trigger") == "barge_in")
        if self.claim_flag(session.room_id):
            self._new_turn(session, floor=None, claim=None, comparable=False)
        return True

    async def on_barge_in(self, session: Any) -> None:
        """A ``barge_in`` frame (an older device): the group's answer stops
        on every speaker, whichever device's turn it was."""
        t = self.turn_of(session.room_id)
        if t is not None and self._still_capturing(t):
            return
        rooms = self.group(session.room_id)
        if t is not None or self._speaking(rooms):
            await self._barge(t, rooms, barge=True)

    async def on_owner_audio(self, session: Any, data: bytes) -> None:
        t = self._owned(session)
        if t is None or t.winner is not None:
            return
        s = t.owner_stream
        s.levels.append(pcm_dbfs(data))
        if len(s.levels) >= SCORE_FRAMES and len(t.streams) > 1:
            await self.decide(t)

    async def on_quiet_audio(self, session: Any, data: bytes) -> bool:
        """A frame of the session's quiet stream. False when the session
        has no live quiet stream (it has been let go here): the frame is
        the device's own audio, for the caller to handle as usual."""
        s: Stream | None = getattr(session, "quiet_stream", None)
        if s is None:
            return False
        # A finished turn is let go now: a stream that never sends
        # `quiet_end` must not hold this device's audio until the next wake.
        self._prune()
        t = self._turn_with(s)
        if t is None:
            # Its turn is gone: nothing will take this stream again. This
            # frame is the stream's own if it had been sending.
            unfinished = s.heard and not s.ended
            self._hush_tail(s)
            self.end_quiet_stream(session)
            return unfinished
        s.heard = True
        if s.dropped:
            return True  # not picked: the rest of it, up to quiet_end, goes
        if t.winner is None:
            s.levels.append(pcm_dbfs(data))
        if len(s.pcm) + len(data) <= MAX_STREAM_BYTES:
            s.pcm.extend(data)
        if t.winner is None and len(s.levels) >= SCORE_FRAMES:
            await self.decide(t)
        return True

    def on_quiet_end(self, session: Any, ctrl: dict[str, Any]) -> None:
        s: Stream | None = getattr(session, "quiet_stream", None)
        if s is None:
            return
        s.ended = True
        s.clean = True
        s.reason = str(ctrl.get("reason") or "")
        session.quiet_stream = None
        if ctrl.get("reason") in ("muted", "call"):
            s.muted = True
        if s.dropped or s.muted:
            s.pcm.clear()
            s.levels.clear()
        s.done.set()

    def owned_claim(self, session: Any) -> int | None:
        """The claim of the turn this session owns and is still capturing."""
        t = self._owned(session)
        return None if t is None else t.owner_stream.claim

    def discard_live_stream(self, session: Any) -> bool:
        """A call took this device: its live quiet stream is not to be
        used, and it is told to stop."""
        s: Stream | None = getattr(session, "quiet_stream", None)
        if s is None:
            return False
        s.muted = True
        s.pcm.clear()
        s.levels.clear()
        self.let_go(s)
        return True

    def mute_stream(self, session: Any, claim: int) -> bool:
        """The device was muted after (or while) it streamed quietly for
        ``claim``: the turn uses none of its audio. Only the session's own
        stream is ever touched."""
        for t in self.turns:
            s = t.streams.get(session.satellite_id)
            # By device, not socket: it may have reconnected since it streamed.
            if s is None or not s.quiet or s.claim != claim:
                continue
            s.muted = s.ended = True
            s.pcm.clear()
            s.levels.clear()
            s.done.set()
            if getattr(session, "quiet_stream", None) is s:
                session.quiet_stream = None
            return True
        return False

    async def on_owner_end(self, session: Any, *, answered: bool = True) -> "Handover | None":
        """The owner's ``utterance_end``. None: transcribe the owner's own
        capture (as today). Else the picked quiet stream, to wait for."""
        t = self._owned(session)
        if t is None:
            return None
        if t.winner is None and len(t.streams) > 1:
            await self.decide(t, standby=False)
        t.capturing = False
        # Another device's audio is transcribed and answered also when the
        # owner itself heard nothing (taken back if that stream is unusable).
        picked_elsewhere = t.winner is not None and t.winner != session.satellite_id
        if answered or picked_elsewhere:
            self._note_ended(t)
        # The owner was not muted: a standby is never read.
        for sid, s in t.streams.items():
            if s.quiet and sid != t.winner and not s.dropped:
                s.pcm.clear()
                self.let_go(s)
        if not picked_elsewhere:
            return None
        return Handover(t, t.streams[t.winner], self)

    def hand_off(self, session: Any, *, claim: int | None = None) -> "Handover | None":
        """The owner was muted while its command was being captured: the
        turn passes to another device that is hearing the same wake and is
        not muted, or in a call. Its Handover, or None (no such device: the
        caller ends the turn as before). Called BEFORE the owner's capture
        is thrown away, which lets every quiet stream go.

        Mute is per device (there is no room-wide one), so the others, in
        this room or a linked one, still listen for the person."""
        t = self._owned(session)
        if t is None or (claim is not None and t.owner_stream.claim != claim):
            return None

        def usable(sid: str | None) -> bool:
            s = t.streams.get(sid or "")
            if s is None or not s.quiet or s.muted or s.dropped:
                return False
            if s.ended:
                return s.kept and s.clean and s.reason in WHOLE_COMMAND
            return (self._live(s.session) and getattr(s.session, "quiet_stream", None) is s
                    and getattr(s.session, "dropin_peer", None) is None)

        if t.winner is None:
            live = [sid for sid in t.streams if usable(sid)]
            if not live:
                return None

            def best(sid: str) -> tuple[bool, float, int]:
                score = t.streams[sid].score()
                return score is not None, score or 0.0, len(t.streams[sid].pcm)

            heir: str | None = max(live, key=best)
        else:
            heir = t.standby if t.winner == session.satellite_id else t.winner
            if not usable(heir):
                return None
        assert heir is not None
        t.capturing = False
        t.handed = True
        t.winner = heir
        t.standby = None
        t.owner_stream.levels.clear()
        self._note_ended(t)
        for sid, s in t.streams.items():
            if s.quiet and sid != heir and not s.dropped:
                s.pcm.clear()
                self.let_go(s)
        s = t.streams[heir]
        if not s.kept and not s.ended:
            s.kept = True
            self._post(s, {"type": "capture_keep", "claim": s.claim, "turn": t.id})
        log.info("wake claims: turn %s passes from %s (muted) to %s",
                 t.id, session.satellite_id, heir)
        return Handover(t, s, self, handed=True)

    def forget(self, session: Any) -> None:
        """A socket closed: its quiet stream ends; a turn it owned goes."""
        s = getattr(session, "quiet_stream", None)
        if s is not None:
            s.ended = True
            s.done.set()
        for t in list(self.turns):
            if t.owner is session:
                self.turns.remove(t)
                self._release(t)

    # ── the pick ───────────────────────────────────────────────────────
    async def decide(self, t: Turn, *, standby: bool = True) -> str:
        """Pick the stream the turn is transcribed from, and tell every
        quiet one whether to keep going. Dropped streams are cleared here:
        their audio is never transcribed or stored. ``standby``: the owner
        is still capturing, so when it is picked the next best quiet stream
        goes on too (:meth:`hand_off`)."""
        if t.winner is not None:
            return t.winner
        owner_id = t.owner.satellite_id
        scores = {sid: s.score() for sid, s in t.streams.items()}
        best, best_score = owner_id, scores.get(owner_id)
        if best_score is not None:
            for sid, sc in scores.items():
                if sc is not None and sc > best_score and not t.streams[sid].ended:
                    best, best_score = sid, sc
        t.winner = best
        t.scores = scores
        if standby and best == owner_id:
            spare = [
                sid for sid, sc in scores.items()
                if sc is not None and t.streams[sid].quiet and not t.streams[sid].ended
                and not t.streams[sid].dropped and not t.streams[sid].muted
            ]
            if spare:
                t.standby = max(spare, key=lambda sid: scores[sid])
        # Before any send: an early commit must not run meanwhile.
        if best != owner_id:
            moved = getattr(t.owner, "mic_moved", None)
            if moved is not None:
                moved()
        log.info("wake claims: turn %s heard best by %s (%s)", t.id, best,
                 ", ".join(f"{k} {'-' if v is None else f'{v:.1f} dB'}" for k, v in sorted(scores.items())))
        # Read before the sends: an owner muted during one of them hands the
        # turn on (`hand_off`), which must not get its new stream dropped.
        kept = (best, t.standby)
        for sid, s in t.streams.items():
            if not s.quiet:
                continue
            over = s.done.is_set()  # ended, or let go meanwhile
            if sid in kept:
                if not over:
                    s.kept = True
                    await self.send(s.session,
                                    {"type": "capture_keep", "claim": s.claim, "turn": t.id})
            else:
                s.dropped = True
                s.pcm.clear()
                s.levels.clear()
                if not over:
                    await self.send(s.session, {"type": "end_capture", "claim": s.claim})
        return best

    def _owned(self, session: Any) -> Turn | None:
        for t in self.turns:
            if t.owner is session and t.capturing:
                return t
        return None

    def _turn_with(self, s: Stream) -> Turn | None:
        for t in self.turns:
            if t.streams.get(s.satellite_id) is s:
                return t
        return None


@dataclass
class Handover:
    """The picked quiet stream: the turn waits for its end, then takes it."""

    turn: Turn
    stream: Stream
    arbiter: Arbiter
    #: The owner was muted: there is no other capture to fall back on.
    handed: bool = False

    @property
    def satellite_id(self) -> str:
        return self.stream.satellite_id

    @property
    def room_id(self) -> str:
        return self.stream.room_id

    @property
    def usable(self) -> bool:
        """The picked stream ended cleanly and was not muted. Else the turn
        uses the owner's own capture, or (:attr:`handed`, which also needs
        the whole command) ends."""
        if self.handed and self.stream.reason not in WHOLE_COMMAND:
            return False
        return self.stream.clean and not self.stream.muted

    def close(self) -> None:
        """The turn has its audio, or will never read it (timed out, or
        cancelled): the stream is let go."""
        self.arbiter.let_go(self.stream)
        self.stream.pcm.clear()

    async def pcm(self, timeout: float = HANDOVER_WAIT_SEC) -> bytes:
        try:
            try:
                await asyncio.wait_for(self.stream.done.wait(), timeout)
            except asyncio.TimeoutError:
                log.warning("wake claims: %s's kept stream never ended",
                            self.satellite_id)
            return bytes(self.stream.pcm)
        finally:
            self.close()


def arbiter(app: Any) -> Arbiter:
    """The app's arbiter, created on first use."""
    arb = getattr(app.state, "wake_claims", None)
    if not isinstance(arb, Arbiter):
        from domovoi import room_devices

        from domovoi.room_hear_suggestions import persist_in_background

        arb = Arbiter(room_devices.registry(app),
                      cut_room_speech=lambda room: _cut_playout_speech(app, room),
                      near_wake=persist_in_background)
        app.state.wake_claims = arb
    return arb


def _cut_playout_speech(app: Any, room_id: str) -> None:
    pl = getattr(app.state, "room_playout", None)
    if pl is not None and room_id in pl.streamers:
        pl.cut_speech(room_id)
