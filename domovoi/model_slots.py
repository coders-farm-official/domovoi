"""Voice goes first at the house's Ollama, and more than one answer at once
only when the house has room (1.5.0, docs/CPU_HOST.md "Answers at once").

Two halves.

**The queue.** Every request that makes Ollama generate takes a *slot*
first, here, in the core. A slot is granted by priority, then in order of
asking:

* ``voice``: a spoken turn's own calls (a satellite, the phone's mic,
  ``/v1/intent``): the router's tool call and the spoken answer. Whatever
  runs inside :func:`domovoi.voice_activity.turn` is voice by itself.
* ``typed``: the dashboard's, the phone's and the away chat's typed
  messages, and their router hop.
* ``background``: everything nobody is waiting on: stories, photo and video
  understanding, scans, letters, titles, the memory pass, briefings, a
  plugin's request through ``sdk.http``, warm-ups.

A typed request waiting is never passed by a background one: no NEW
background request starts while a voice or typed one waits. A request that
already holds a slot is never stopped by this queue (the voice-first rules
of :mod:`domovoi.voice_first` still stop a background call before its first
byte, as before). With one slot, a typed or background request also waits
while a voice turn is under way (from the wake word to the end of the
reply, at most :data:`VOICE_GATE_MAX_SEC`), so the turn's second call (the
answer after the router) doesn't queue behind it; a request the turn's own
code makes (a phone's typed turn) is never held by that gate and goes
ahead of other typed ones. With two or more, one slot is always kept for
voice: typed and background together hold at most ``slots - 1``, and
background alone at most ``slots - 2`` from three slots, so typed always
has one beside it; with two, a typed request waiting behind background
goes ahead after :data:`TYPED_PAST_BACKGROUND_SEC`. Voice then counts
every holder, so Ollama is never sent more than it answers at once. With
one slot, voice counts only the core's own holders: no hold another
process opens (the web's) keeps a voice turn waiting in this queue.
While the AI models restart for a new number, a voice request waits up to
:data:`VOICE_RESTART_WAIT_SEC` for Ollama to come back rather than fail.

**Where it lives.** The core owns the one queue (:data:`SCHEDULER`). The
dashboard is another process: its chat replies, titles and document jobs
ask the core for a slot over ``POST /v1/model-slots/hold``
(:mod:`domovoi.model_slots_routes`), an HTTP response that stays open for
as long as the slot is held; closing it (the reply ended, the process
died) gives the slot back. Only the web may: the route takes a secret the
core writes for it under ``~/.domovoi`` (0600), never the household's
device token, and caps how many holds may be open. The web installs that as the *remote gate*
(:func:`set_remote_gate`, web/backend/model_slot_client.py); a core that
can't be asked lets the request through (local-first: chat never stops for
an outage). Inside the core, :class:`SlotTransport` gates
``RealOllamaClient``'s requests, and :func:`slot` wraps the rest
(``clients.ollama.chat_stream``, Letta, ``sdk.http``).

**How many slots.** :class:`Headroom` decides 1, 2 or 3 (4 is kept where
the installer already gave a GPU box 4) and checks again every
:data:`CHECK_SEC`, and when the models or the setting change, measured
where Ollama runs:

* free memory (``MemAvailable`` in ``/proc/meminfo``: the box's own on a
  Linux server, the VM's inside the Windows installer's WSL distro, which
  is where its Ollama runs) against the voice models' weights not yet
  loaded (``/api/tags``) plus one more context window per extra slot for
  both voice models (Ollama reserves the window for every slot when it
  loads a model): ``(Q&A window + routing window) x 144 KiB``, the
  installer's own figure;
* the box's total memory: under 22 GiB stays at 1 (the floor tier: no
  change for a small house but voice going first), 2 from there, 3 from
  44 GiB, as the installer decides;
* processor cores (physical cores this process may run on, which inside
  WSL are the VM's): one slot per 4 physical cores while the models run on
  the processor, so an 8-core, 16-thread mini PC gets 2;
* GPU memory (``nvidia-smi``) instead of RAM when ``/api/ps`` says the
  voice models sit on the graphics card. A voice model that isn't loaded
  then must still fit beside the loaded one (its weights and its windows),
  or the number comes down: otherwise the two would swap on every turn. A
  check that finds the voice models unloaded can't tell where they live and
  never lowers the number.

When the two voice models are seen pushing each other off the card
(domovoi/model_fit.py), Auto goes to 1 at once, where the core restarts
Ollama, and stays there until a voice model or a window changes, or for
:data:`NO_FIT_SEC` (after that the ordinary rules apply, which only go up
where both fit: whatever filled the card may have gone).

A new number waits for :data:`CONFIRM_CHECKS` checks in a row that agree
(no flip-flop), and Ollama is restarted at most once every
:data:`MIN_APPLY_INTERVAL_SEC` (memory running low, or the setting changed
by hand, at once). It is applied where Domovoi runs Ollama: the core
writes one digit to the root helper's request file
(scripts/linux/ollama-parallel.py, docs/LINUX_HOST.md "How many answers at
once"), which rewrites ``OLLAMA_NUM_PARALLEL`` in Ollama's unit and
restarts Ollama. The core asks only while nothing holds a slot and only
when systemd says the helper's path unit is watching; typed and background
requests are paused meanwhile (:data:`APPLY_PAUSE_SEC` at most), voice
never is. Then it loads the voice models again. Going down, the core's own limit drops at once; Ollama
is restarted to give the memory back at the next quiet moment. The core's
limit is never above the number Ollama actually runs with.

Where Domovoi doesn't run Ollama (an Ollama elsewhere on the network, the
Mac installer's Ollama on the Mac itself, a dev box) nothing is restarted:
Auto then leaves it to Ollama (up to :data:`UNMANAGED_SLOTS` at once here)
and the setting's 1, 2 or 3 sets only the core's own limit.

``ollama_parallel`` (Settings → Models, "Answers at once"): ``auto`` (the
default), or ``1``, ``2``, ``3`` to fix it.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import itertools
import json
import logging
import os
import re
import time
import weakref
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable, Iterator
from urllib.parse import urlsplit

import httpx

from domovoi import llm_endpoint
from domovoi import llm_activity, model_fit, voice_activity
from domovoi.config import settings

log = logging.getLogger(__name__)

# ─── Priorities ─────────────────────────────────────────────────────────

VOICE = "voice"
TYPED = "typed"
BACKGROUND = "background"
PRIORITIES = (VOICE, TYPED, BACKGROUND)
_RANK = {VOICE: 0, TYPED: 1, BACKGROUND: 2}

#: The setting's values.
MODES = ("auto", "1", "2", "3")

#: Paths whose requests make Ollama generate (the same as llm_activity's).
GENERATING_PATHS = llm_activity.GENERATING_PATHS

#: How often a waiting request looks again (a voice turn ending, a stale
#: holder dropping out).
POLL_SEC = 0.1
#: With one slot, how long a typed / background request waits for a voice
#: turn under way before it goes ahead anyway (a turn left open by a bug,
#: or a room that heard its wake word and nobody spoke).
VOICE_GATE_MAX_SEC = {TYPED: 30.0, BACKGROUND: 60.0}
#: With 2 slots, a typed request waiting behind a background one (which
#: holds the one non-voice slot) goes ahead after this long.
TYPED_PAST_BACKGROUND_SEC = 10.0
#: While the AI models restart for a new number, a voice request waits at
#: most this long for Ollama to come back, instead of failing at once.
VOICE_RESTART_WAIT_SEC = 45.0
#: A slot held longer than this no longer counts (a request left open by a
#: bug; nothing real takes this long, a document is read part by part).
MAX_HOLD_SEC = 900.0
#: The longest the queue stays paused for an Ollama restart.
APPLY_PAUSE_MAX_SEC = 120.0

_priority_var: contextvars.ContextVar[str | None] = contextvars.ContextVar("model_priority", default=None)
#: A request that says nothing and isn't a voice turn's: the core's own
#: callers are background work unless tagged; the web sets ``typed``
#: (its requests are chat replies unless tagged).
_default_priority = BACKGROUND


def normalize_priority(value: Any) -> str | None:
    v = str(value or "").strip().lower()
    return v if v in _RANK else None


def set_default_priority(priority: str) -> None:
    """What an untagged request is in this process (the web: ``typed``)."""
    global _default_priority
    p = normalize_priority(priority)
    if p is None:
        raise ValueError(f"unknown priority {priority!r}")
    _default_priority = p


def current_priority(explicit: str | None = None) -> str:
    """The priority of a request made here and now: ``explicit`` when
    given; then what :func:`as_priority` set (a phone's typed turn runs
    inside :func:`voice_activity.turn` but is typed); ``voice`` inside a
    voice turn (its own code, or a task it started while it is still
    open); then the process default."""
    p = normalize_priority(explicit) or _priority_var.get()
    if p is not None:
        return p
    if voice_activity.in_turn():
        return VOICE
    return _default_priority


def background_unless_tagged() -> str:
    """:func:`current_priority` with ``background`` as the default in
    either process: a plugin's request (``sdk.http``), which is a story,
    a summary or a lookup unless a voice turn or a tagged caller made it."""
    p = _priority_var.get()
    if p is not None:
        return p
    return VOICE if voice_activity.in_turn() else BACKGROUND


@contextlib.contextmanager
def as_priority(priority: str) -> Iterator[None]:
    """The model requests made inside the block (and in tasks started from
    it) ask at ``priority``. A voice turn's own code stays voice."""
    p = normalize_priority(priority)
    if p is None:
        raise ValueError(f"unknown priority {priority!r}")
    token = _priority_var.set(p)
    try:
        yield
    finally:
        try:
            _priority_var.reset(token)
        except ValueError:  # left in another context than it was entered in
            pass


# ─── The queue ──────────────────────────────────────────────────────────


@dataclass
class _Holder:
    priority: str
    label: str
    t0: float
    remote: bool = False


@dataclass
class _Waiter:
    priority: str
    seq: int
    label: str
    t0: float
    fut: asyncio.Future
    remote: bool = False
    #: Asked by a turn's own code (a phone's typed turn): the voice gate
    #: below would only hold it up behind itself.
    in_turn: bool = False


class Scheduler:
    """Slots for Ollama requests, granted by priority then order of asking
    (module docstring). Process-local; no I/O."""

    def __init__(self, capacity: int = 1) -> None:
        self.capacity = max(1, int(capacity))
        self._holders: dict[int, _Holder] = {}
        self._waiters: list[_Waiter] = []
        self._ids = itertools.count(1)
        self._seq = itertools.count(1)
        self._paused_until: float | None = None
        self.pause_reason: str | None = None
        #: How many requests were granted, by priority (status and tests).
        self.granted = {p: 0 for p in PRIORITIES}
        #: How many waited for a slot (were not granted the moment they asked).
        self.queued = {p: 0 for p in PRIORITIES}

    # ── state ───────────────────────────────────────────────────────────
    def _live(self, now: float) -> list[_Holder]:
        stale = [k for k, h in self._holders.items() if now - h.t0 >= MAX_HOLD_SEC]
        for k in stale:
            h = self._holders.pop(k)
            log.warning("model slots: %s (%s) held a slot for over %.0f s; no longer counted",
                        h.label or "a request", h.priority, MAX_HOLD_SEC)
        return list(self._holders.values())

    def paused(self, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        if self._paused_until is None:
            return False
        if now >= self._paused_until:
            self._paused_until = None
            self.pause_reason = None
            return False
        return True

    def idle(self) -> bool:
        """Nothing holds a slot and nothing waits for one."""
        now = time.monotonic()
        return not self._live(now) and not any(not w.fut.done() for w in self._waiters)

    def holding(self) -> int:
        return len(self._live(time.monotonic()))

    def snapshot(self) -> dict[str, Any]:
        now = time.monotonic()
        live = self._live(now)
        waiting = [w for w in self._waiters if not w.fut.done()]
        return {
            "slots": self.capacity,
            "running": {p: sum(1 for h in live if h.priority == p) for p in PRIORITIES},
            "waiting": {p: sum(1 for w in waiting if w.priority == p) for p in PRIORITIES},
            "paused": self.paused(now),
            "granted": dict(self.granted),
            "queued": dict(self.queued),
        }

    # ── control ─────────────────────────────────────────────────────────
    def set_capacity(self, n: int) -> None:
        n = max(1, int(n))
        if n != self.capacity:
            log.info("model slots: %d at once (was %d)", n, self.capacity)
            self.capacity = n
        self._pump()

    def pause(self, reason: str, max_sec: float = APPLY_PAUSE_MAX_SEC) -> None:
        """No new typed or background slot is granted for at most
        ``max_sec`` (an Ollama restart). Voice is never held by a pause."""
        self._paused_until = time.monotonic() + max_sec
        self.pause_reason = reason

    def resume(self) -> None:
        self._paused_until = None
        self.pause_reason = None
        self._pump()

    def remote_open(self) -> int:
        """Holds and waits another process has open (the web's)."""
        now = time.monotonic()
        return (sum(1 for h in self._live(now) if h.remote)
                + sum(1 for w in self._waiters if w.remote and not w.fut.done()))

    # ── granting ────────────────────────────────────────────────────────
    @staticmethod
    def _order(w: _Waiter) -> tuple[float, int]:
        """Voice; then a request a turn's own code makes (a phone's typed
        turn: its answer after its routing call); then typed; then
        background. In order of asking within each."""
        rank = float(_RANK[w.priority])
        if w.in_turn and w.priority != VOICE:
            rank = 0.5
        return (rank, w.seq)

    def _grantable(self, w: _Waiter, live: list[_Holder], now: float, paused: bool) -> bool:
        if w.priority == VOICE:
            if self.capacity >= 2:
                # Everything else holds at most slots - 1, so a slot is
                # there for voice; counting every holder keeps Ollama from
                # being sent more than it answers at once.
                return len(live) < self.capacity
            # One slot: never wait behind another process's hold (the
            # web's) in this queue; Ollama orders the two itself.
            return sum(1 for h in live if not h.remote) < self.capacity
        if paused or len(live) >= self.capacity:
            return False
        if self.capacity >= 2:
            # One slot is always kept for voice: typed and background
            # together hold at most slots - 1, and background alone at most
            # slots - 2 from 3 slots (so typed always has one beside it).
            # With 2, a typed request waiting behind background goes ahead
            # after TYPED_PAST_BACKGROUND_SEC.
            others = sum(1 for h in live if h.priority != VOICE)
            if w.priority == BACKGROUND:
                bg_limit = self.capacity - 2 if self.capacity >= 3 else self.capacity - 1
                return others < self.capacity - 1 and sum(1 for h in live if h.priority == BACKGROUND) < bg_limit
            if others < self.capacity - 1:
                return True
            return (any(h.priority == BACKGROUND for h in live)
                    and now - w.t0 >= TYPED_PAST_BACKGROUND_SEC)
        # One slot: not while a voice turn is under way (its next call is
        # coming), for at most VOICE_GATE_MAX_SEC; the turn's own code is
        # never held up behind itself.
        if not w.in_turn and voice_activity.busy():
            return now - w.t0 >= VOICE_GATE_MAX_SEC.get(w.priority, 60.0)
        return True

    def _pump(self) -> None:
        now = time.monotonic()
        self._waiters = [w for w in self._waiters if not w.fut.done()]
        if not self._waiters:
            return
        paused = self.paused(now)
        live = self._live(now)
        for w in sorted(self._waiters, key=self._order):
            # In order: one that can't go holds up everyone after it, so a
            # background request never passes a typed or voice one waiting.
            if not self._grantable(w, live, now, paused):
                if w.priority == VOICE:
                    continue  # the core's slots are full; nothing below goes either
                break
            key = next(self._ids)
            h = _Holder(w.priority, w.label, now, w.remote)
            self._holders[key] = h
            live.append(h)
            self.granted[w.priority] += 1
            try:
                w.fut.set_result(key)
            except asyncio.InvalidStateError:  # its loop is gone (a test's)
                self._holders.pop(key, None)
        self._waiters = [w for w in self._waiters if not w.fut.done()]

    async def acquire(self, priority: str, label: str = "", *, remote: bool = False) -> int:
        """Wait for a slot; returns its key for :meth:`release`. Cancelled
        while waiting, it leaves the queue (and gives back a slot granted
        in that same moment)."""
        p = normalize_priority(priority) or BACKGROUND
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        w = _Waiter(p, next(self._seq), label, time.monotonic(), fut, remote,
                    in_turn=not remote and voice_activity.in_turn())
        self._waiters.append(w)
        self._pump()
        if not fut.done():
            self.queued[p] += 1
        try:
            while not fut.done():
                await asyncio.wait({fut}, timeout=POLL_SEC)
                if not fut.done():
                    self._pump()
        except BaseException:
            if fut.done() and not fut.cancelled():
                self.release(fut.result())
            else:
                fut.cancel()
            self._pump()
            raise
        return fut.result()

    def release(self, key: int) -> None:
        if self._holders.pop(key, None) is not None:
            self._pump()

    @contextlib.asynccontextmanager
    async def hold(self, priority: str, label: str = "", *, remote: bool = False) -> AsyncIterator[None]:
        key = await self.acquire(priority, label, remote=remote)
        try:
            yield
        finally:
            self.release(key)


#: The core's one queue.
SCHEDULER = Scheduler()

#: The web's way in: ``POST /v1/model-slots/hold`` takes this header with
#: the secret the core writes to ``~/.domovoi/`` :data:`SECRET_FILE_NAME`
#: (0600; the service user's, which both processes run as) and nothing
#: else: not the household's device token, which every paired phone,
#: satellite and browser holds, nor an admin sign-in.
SECRET_HEADER = "X-Model-Slots"
SECRET_FILE_NAME = "model-slots-secret.txt"
#: Holds and waits another process may have open at once; the hold route
#: refuses more (429, and the web goes ahead without a slot).
MAX_REMOTE_OPEN = 16
_secret: str | None = None


def secret_path() -> Path:
    from domovoi import admin_auth

    return admin_auth.CONFIG_DIR / SECRET_FILE_NAME


def slot_secret() -> str:
    """This boot's secret for the web's holds (minted on first use)."""
    global _secret
    if _secret is None:
        import secrets

        _secret = secrets.token_hex(32)
    return _secret


def publish_secret() -> Path | None:
    """Write :func:`slot_secret` where the web reads it (core boot): a
    temporary file beside it, created 0600, then renamed over it, so the
    web never reads a half-written secret. Never fatal: without it the
    web's requests go ahead without a slot."""
    path = secret_path()
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(FileNotFoundError):
            tmp.unlink()
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        try:
            os.write(fd, (slot_secret() + "\n").encode("ascii"))
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, path)
        return path
    except OSError as e:
        with contextlib.suppress(OSError):
            tmp.unlink()
        log.warning("model slots: the web's secret couldn't be written (%s)", type(e).__name__)
        return None


def read_secret_file() -> str | None:
    """The web's read of the core's secret (None: not there yet)."""
    try:
        return secret_path().read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


#: Off until the core starts it (:func:`start`) or the web installs its
#: gate: a test, a script or an eval run asks Ollama as before.
_enabled = False
_remote_gate: Callable[[str, str], Any] | None = None
#: Tasks holding a slot through :func:`slot` right now (a task, never a
#: context variable: a task started while a slot is held, such as a title
#: job a reply schedules, must queue for its own).
_holding: "weakref.WeakKeyDictionary[asyncio.Task, int]" = weakref.WeakKeyDictionary()


def enabled() -> bool:
    return _enabled


def enable(on: bool = True) -> None:
    global _enabled
    _enabled = on


def set_remote_gate(gate: Callable[[str, str], Any] | None) -> None:
    """The web process's way to the core's queue: ``gate(priority, label)``
    returns an async context manager that holds a slot in the core."""
    global _remote_gate, _enabled
    _remote_gate = gate
    _enabled = gate is not None


@contextlib.asynccontextmanager
async def slot(priority: str | None = None, label: str = "") -> AsyncIterator[str]:
    """Hold one slot for the block: one request to Ollama. Yields the
    priority it asked at. A no-op until the queue is on."""
    p = current_priority(priority)
    task = asyncio.current_task()
    if not _enabled or (task is not None and _holding.get(task, 0) > 0):
        # Off, or this task already holds one: a request made while
        # another is open (a reply that asks the model again mid-stream)
        # must not wait for the slot it holds itself.
        yield p
        return
    if task is not None:
        _holding[task] = _holding.get(task, 0) + 1
    try:
        if _remote_gate is not None:
            async with _remote_gate(p, label):
                yield p
        else:
            if p == VOICE and HEADROOM.restarting:
                await _wait_for_restart()
            async with SCHEDULER.hold(p, label):
                yield p
    finally:
        if task is not None:
            left = _holding.get(task, 1) - 1
            if left > 0:
                _holding[task] = left
            else:
                _holding.pop(task, None)


async def _wait_for_restart(poll_sec: float = 0.2) -> None:
    """A voice request while the AI models restart for a new number: wait
    for Ollama to come back (at most :data:`VOICE_RESTART_WAIT_SEC`), so the
    turn is answered late rather than failed. Nothing is said meanwhile."""
    deadline = time.monotonic() + VOICE_RESTART_WAIT_SEC
    while HEADROOM.restarting and time.monotonic() < deadline:
        await asyncio.sleep(poll_sec)


def _generates(request: httpx.Request) -> bool:
    return request.method == "POST" and request.url.path.rstrip("/").endswith(GENERATING_PATHS)


class _SlotStream(httpx.AsyncByteStream):
    """A response body that gives its slot back when it is closed (read to
    the end, or the reader stopped early: httpx closes it either way)."""

    def __init__(self, inner: Any, cm: Any) -> None:
        self._inner = inner
        self._cm = cm

    async def __aiter__(self) -> AsyncIterator[bytes]:
        async for part in self._inner:
            yield part

    async def aclose(self) -> None:
        cm, self._cm = self._cm, None
        try:
            await self._inner.aclose()
        finally:
            if cm is not None:
                await cm.__aexit__(None, None, None)


class SlotTransport(httpx.AsyncBaseTransport):
    """``inner``, with every generating request holding a slot from before
    it is sent to the close of its response body. The priority is the
    caller's (:func:`current_priority`)."""

    def __init__(self, inner: httpx.AsyncBaseTransport | None = None, label: str = "ollama") -> None:
        self._inner = inner if inner is not None else httpx.AsyncHTTPTransport()
        self._label = label

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if not _enabled or not _generates(request):
            return await self._inner.handle_async_request(request)
        cm = slot(None, self._label)
        await cm.__aenter__()
        try:
            response = await self._inner.handle_async_request(request)
        except BaseException as e:
            await cm.__aexit__(type(e), e, e.__traceback__)
            raise
        return httpx.Response(
            status_code=response.status_code,
            headers=response.headers,
            stream=_SlotStream(response.stream, cm),
            extensions=response.extensions,
        )

    async def aclose(self) -> None:
        await self._inner.aclose()


# ─── Headroom: how many at once ─────────────────────────────────────────

#: The installer's figures (scripts/linux/provision.sh, ollama_parallel):
#: KV cache per token for the voice models, the window counted for a
#: setting of 0 (Domovoi's own default, config.py), the standard tier's
#: memory line and the line for 3.
KV_KIB_PER_TOKEN = 144
DEFAULT_CTX = 8192
STANDARD_MIN_MEM_MIB = 22528
THREE_MIN_MEM_MIB = 45056
#: Auto's ceiling (a GPU box the installer gave 4 keeps 4).
AUTO_MAX = 3
#: Free memory kept back after the extra windows: to keep a number, and
#: (more, so a number doesn't flip back and forth) to go up to it.
KEEP_RESERVE_MIB = 2048
RAISE_RESERVE_MIB = 4096
#: Under this much free memory, 1 at a time whatever else is true.
LOW_MEMORY_MIB = 1024
#: PHYSICAL processor cores per slot while the models run on the processor
#: (threads share a core's arithmetic units, which is what generation uses):
#: an 8-core, 16-thread mini PC gets 2.
CORES_PER_SLOT = 4
#: A model counts as on the graphics card when this much of it is there.
GPU_RESIDENT_SHARE = 0.9
#: Where Domovoi doesn't run Ollama: the core lets this many through and
#: Ollama's own setting decides.
UNMANAGED_SLOTS = 4

#: Re-check every this often; look for a changed setting or model this often.
CHECK_SEC = 300.0
WATCH_SEC = 15.0
#: How long "the voice models don't fit" holds Auto at 1.
NO_FIT_SEC = 24 * 3600.0
#: A new number is applied after this many checks in a row agree.
CONFIRM_CHECKS = 2
#: How long the apply waits for a quiet moment before trying again later;
#: how long for the helper and Ollama to come back.
IDLE_WAIT_MAX_SEC = 600.0
HELPER_WAIT_SEC = 30.0
OLLAMA_BACK_SEC = 90.0
#: After a failed apply, the same number isn't asked for again for this long.
APPLY_BACKOFF_SEC = 3600.0
#: At most one restart of the AI models this often, so a busy house's
#: swings don't restart Ollama again and again. Memory running low, or the
#: setting changed by hand, goes at once.
MIN_APPLY_INTERVAL_SEC = 3600.0
#: The pause around an apply covers every wait in it, plus a margin.
APPLY_PAUSE_SEC = HELPER_WAIT_SEC + OLLAMA_BACK_SEC + 15.0
#: The helper's path unit, asked of systemd (no root needed) before a write:
#: one that hit its start limit, or was turned off, no longer watches.
HELPER_PATH_UNIT_NAME = "domovoi-ollama-parallel.path"

#: The root helper's files (scripts/linux/ollama-parallel.py). Module
#: attributes so the tests can point them at a temporary folder.
OLLAMA_UNIT_FILE = "/etc/systemd/system/ollama.service"
HELPER_PATH_UNIT = "/etc/systemd/system/domovoi-ollama-parallel.path"
REQUEST_FILE = "/var/lib/domovoi-ollama-parallel/request/parallel"
STATE_FILE = "/var/lib/domovoi-ollama-parallel/applied.json"
MEMINFO = "/proc/meminfo"
_UNIT_EXEC = "ExecStart=/usr/local/bin/ollama serve"
_UNIT_PARALLEL_RE = re.compile(r"Environment=OLLAMA_NUM_PARALLEL=([0-9]{1,2})\Z")
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}


@dataclass
class Measurement:
    """What a check saw. None: couldn't be read."""

    mem_total_mib: int | None = None
    mem_available_mib: int | None = None
    cpu_cores: int | None = None
    #: The voice models (Q&A, routing) as ``/api/ps`` lists them, loaded
    #: ones only: name → (size MiB, size on the graphics card MiB).
    loaded: dict[str, tuple[int, int]] = field(default_factory=dict)
    #: The voice models' weights (``/api/tags`` size) that aren't loaded.
    unloaded_weights_mib: int = 0
    #: Free memory on the NVIDIA cards (None: no card, or no nvidia-smi).
    gpu_free_mib: int | None = None
    #: One slot's cost: a window for each voice model.
    slot_mib: int = 0
    #: What Ollama runs with now (its unit), None when that can't be read.
    server_slots: int | None = None


@dataclass
class Decision:
    slots: int
    reason: str
    line: str


def slot_mib(num_ctx: Any = None, tool_num_ctx: Any = None) -> int:
    """One more slot's working memory: a context window of each voice
    model, at the installer's 144 KiB a token."""

    def ctx(v: Any) -> int:
        try:
            n = int(v)
        except (TypeError, ValueError):
            n = 0
        return n if n > 0 else DEFAULT_CTX

    qa = ctx(settings.ollama_num_ctx if num_ctx is None else num_ctx)
    tool = ctx(settings.ollama_tool_num_ctx if tool_num_ctx is None else tool_num_ctx)
    return (qa + tool) * KV_KIB_PER_TOKEN // 1024


def _plural(n: int) -> str:
    return "1 at a time" if n == 1 else f"{n} at once"


def decide(m: Measurement, *, cap: int = AUTO_MAX) -> Decision:
    """Auto's number for what ``m`` saw (pure; module docstring)."""
    server = m.server_slots or 1
    if m.mem_total_mib is None or m.mem_available_mib is None:
        n = min(server, cap)
        return Decision(n, "unmeasured", f"{_plural(n)}: this server's memory couldn't be read")
    if m.mem_total_mib < STANDARD_MIN_MEM_MIB:
        return Decision(1, "small_memory", "1 at a time: not enough memory")
    if m.mem_available_mib < LOW_MEMORY_MIB:
        return Decision(1, "low_memory", "1 at a time: memory is low right now")

    sizes = list(m.loaded.values())
    on_gpu = bool(sizes) and all(s > 0 and v >= GPU_RESIDENT_SHARE * s for s, v in sizes)
    top = THREE_MIN_MEM_MIB <= m.mem_total_mib and 3 or 2
    if on_gpu and server == 4:
        top = 4  # the installer's GPU number: the windows live on the cards
    n = min(top, max(cap, 4 if on_gpu and server == 4 else cap))

    reason, line = "ok", ""
    if not on_gpu:
        cores = m.cpu_cores or 1
        by_cpu = max(1, cores // CORES_PER_SLOT)
        if by_cpu < n:
            n, reason = by_cpu, "few_cores"
    # The memory the extra windows need, against what is free where they go.
    while n > 1:
        reserve = KEEP_RESERVE_MIB if n <= server else RAISE_RESERVE_MIB
        if on_gpu:
            if m.unloaded_weights_mib and m.gpu_free_mib is not None:
                # One voice model sits on the card and the other isn't
                # loaded: it needs its weights and one window a slot there
                # too, or the two swap in and out on every turn. Fewer
                # slots also shrink the loaded one's windows.
                window = m.slot_mib // 2  # one model's window
                free = m.gpu_free_mib - (n - server) * window
                if free - (m.unloaded_weights_mib + n * window) >= reserve:
                    break
            elif n <= server:
                break  # already allocated on the cards
            elif m.gpu_free_mib is not None and m.gpu_free_mib - (n - server) * m.slot_mib >= reserve:
                break
        else:
            extra = m.unloaded_weights_mib + (n - server) * m.slot_mib
            if m.mem_available_mib - extra >= reserve:
                break
        n -= 1
        reason = "memory"
    if n == 1 and reason == "ok":
        reason = "memory"
    if not sizes and n < server:
        # The voice models aren't loaded, so where their windows live (the
        # card or the processor) can't be told: never lower on such a check
        # (a GPU box would step down from the installer's 4 every time its
        # models had been unloaded). Low memory above still drops at once.
        n, reason = min(server, 4), "ok"
    if n > 1:
        reason, line = "ok", f"Running {n} requests at once"
    elif reason == "few_cores":
        line = "1 at a time: not enough processor cores"
    else:
        line = "1 at a time: not enough memory"
    return Decision(n, reason, line)


def _read_meminfo(path: str) -> tuple[int | None, int | None]:
    total = avail = None
    try:
        with open(path, encoding="ascii", errors="replace") as f:
            for raw in f:
                k, _, v = raw.partition(":")
                parts = v.split()
                if not parts or not parts[0].isdigit():
                    continue
                if k == "MemTotal":
                    total = int(parts[0]) // 1024
                elif k == "MemAvailable":
                    avail = int(parts[0]) // 1024
    except OSError:
        pass
    if total is None:
        try:
            import psutil

            vm = psutil.virtual_memory()
            total, avail = int(vm.total) >> 20, int(vm.available) >> 20
        except Exception:  # noqa: BLE001 — unmeasured
            pass
    return total, avail


def _cpu_cores() -> int | None:
    """PHYSICAL cores this process may run on (inside WSL, the VM's): the
    physical count psutil reads, never more than the processors this
    process may use; without psutil, half of those (two threads a core)."""
    try:
        logical = len(os.sched_getaffinity(0))  # type: ignore[attr-defined]
    except (AttributeError, OSError):
        logical = os.cpu_count() or 0
    physical: int | None = None
    try:
        import psutil

        physical = psutil.cpu_count(logical=False)
    except Exception:  # noqa: BLE001 — no psutil: estimate
        physical = None
    if not logical:
        return physical
    if not physical:
        return max(1, logical // 2)
    return max(1, min(physical, logical))


def unit_slots(path: str | None = None) -> int | None:
    """``OLLAMA_NUM_PARALLEL`` in Domovoi's own Ollama unit (1 when the
    unit has no such line), None when there is no such unit to read."""
    try:
        text = Path(path or OLLAMA_UNIT_FILE).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    lines = [ln.strip() for ln in text.splitlines()]
    if _UNIT_EXEC not in lines:
        return None
    for ln in lines:
        mm = _UNIT_PARALLEL_RE.match(ln)
        if mm:
            return max(1, int(mm.group(1)))
    return 1


def ollama_is_local() -> bool:
    if llm_endpoint.active():
        return False  # another server answers: nothing here is restarted
    host = (urlsplit(str(settings.ollama_url or "")).hostname or "").lower()
    return host in _LOCAL_HOSTS


def helper_installed() -> bool:
    """The root helper can apply a number here: Domovoi's Ollama on this
    box, its path unit installed, and its request folder ours to write."""
    if not ollama_is_local():
        return False
    req_dir = os.path.dirname(REQUEST_FILE)
    return os.path.exists(HELPER_PATH_UNIT) and os.path.isdir(req_dir) and os.access(req_dir, os.W_OK)


def path_unit_active() -> bool:
    """Whether systemd says the helper's path unit is watching
    (``systemctl is-active``, which needs no root). One that hit its start
    limit, or that an opt-out turned off, isn't: a request written then
    would never be read."""
    import shutil
    import subprocess

    systemctl = shutil.which("systemctl")
    if not systemctl:
        return False
    try:
        r = subprocess.run([systemctl, "is-active", "--quiet", HELPER_PATH_UNIT_NAME],
                           capture_output=True, timeout=5.0, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0


def helper_state() -> dict[str, Any] | None:
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            raw = f.read(4096)
        doc = json.loads(raw)
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def _model_key(name: Any) -> str:
    n = str(name or "").strip().lower()
    return n if ":" in n or not n else n + ":latest"


async def measure() -> Measurement:
    """Everything :func:`decide` needs, read where Ollama runs (the core
    and Domovoi's Ollama share this Linux system, the WSL distro's VM
    included). Every part degrades to unknown on its own."""
    from domovoi.clients import ollama as ollama_client

    m = Measurement()
    m.mem_total_mib, m.mem_available_mib = await asyncio.to_thread(_read_meminfo, MEMINFO)
    m.cpu_cores = _cpu_cores()
    m.slot_mib = slot_mib()
    m.server_slots = await asyncio.to_thread(unit_slots)
    voice = {_model_key(settings.ollama_model), _model_key(settings.ollama_tool_model)} - {""}
    try:
        loaded = await ollama_client.ps(timeout=3.0)
    except Exception:  # noqa: BLE001 — Ollama down: nothing loaded
        loaded = []
    for row in loaded:
        name = _model_key(row.get("name") or row.get("model"))
        if name in voice:
            m.loaded[name] = (int(row.get("size") or 0) >> 20, int(row.get("size_vram") or 0) >> 20)
    missing = voice - set(m.loaded)
    if missing:
        try:
            tags = await ollama_client.list_models(timeout=3.0)
        except Exception:  # noqa: BLE001
            tags = []
        for row in tags:
            if _model_key(row.get("name") or row.get("model")) in missing:
                m.unloaded_weights_mib += int(row.get("size") or 0) >> 20
    if m.loaded and all(v > 0 for _s, v in m.loaded.values()):
        try:
            from domovoi.handlers.homelab import _query_gpus

            gpus = await _query_gpus()
            if gpus:
                m.gpu_free_mib = sum(max(0, g.mem_total_mb - g.mem_used_mb) for g in gpus)
        except Exception:  # noqa: BLE001 — no card, or no nvidia-smi
            pass
    return m


def mode() -> str:
    v = str(getattr(settings, "ollama_parallel", "auto") or "auto").strip().lower()
    return v if v in MODES else "auto"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Headroom:
    """Decides the number, keeps the queue's limit to it, and applies it to
    Domovoi's Ollama (module docstring)."""

    def __init__(self, scheduler: Scheduler = SCHEDULER) -> None:
        self.scheduler = scheduler
        self.target: int = 1
        self.decision: Decision | None = None
        self.measured: Measurement | None = None
        self.managed = False
        self.server_slots: int | None = None
        self.pending: int | None = None
        self._pending_count = 0
        self.applying = False
        #: From the request to the helper until Ollama answers again.
        self.restarting = False
        self.error: str | None = None
        self.checked_at: str | None = None
        self.applied_at: str | None = None
        self._failed: dict[int, float] = {}
        #: When the last restart was asked for (monotonic), for
        #: MIN_APPLY_INTERVAL_SEC.
        self._last_apply: float | None = None
        self._signature: tuple[Any, ...] | None = None
        self._apply_task: asyncio.Task | None = None
        self._task: asyncio.Task | None = None
        self._wake = asyncio.Event()
        #: The models and windows that were seen not to fit (model_fit).
        self._no_fit: tuple[tuple[Any, ...], float] | None = None
        self._recheck = False

    def recheck(self) -> None:
        """Check now (the voice models were just seen not to fit)."""
        self._recheck = True
        self._wake.set()

    @staticmethod
    def signature() -> tuple[Any, ...]:
        return (mode(), _model_key(settings.ollama_model), _model_key(settings.ollama_tool_model),
                settings.ollama_num_ctx, settings.ollama_tool_num_ctx, str(settings.ollama_url))

    # ── a check ────────────────────────────────────────────────────────
    async def check(self, m: Measurement | None = None) -> Decision:
        """Measure, decide, set the queue's limit, and start an apply when
        a new number has been confirmed."""
        sig = self.signature()
        first = self._signature is None
        changed = not first and sig != self._signature
        self._signature = sig
        m = m if m is not None else await measure()
        self.measured = m
        self.managed = helper_installed() and await asyncio.to_thread(path_unit_active)
        known = m.server_slots if ollama_is_local() else None
        self.server_slots = known
        md = mode()
        if md != "auto":
            n = int(md)
            if known is None or self.managed:
                d = Decision(n, "override", f"{_plural(n)} (set by hand)")
            else:
                n = min(n, known)
                d = Decision(n, "override", f"{_plural(n)} (set by hand; Ollama's own setting allows {known})")
        elif known is None:
            d = Decision(UNMANAGED_SLOTS, "unmanaged",
                         "Ollama runs outside Domovoi: its own setting decides how many at once")
        else:
            d = decide(m)
            if not m.loaded and d.slots > known:
                from domovoi import smart_memory

                # Nothing loaded says nothing about the card: never raise
                # on such a check there (it brought back the swapping).
                if smart_memory.router_on_gpu():
                    d = Decision(known, "ok", _plural(known))
        if md == "auto" and known is not None and self.managed:
            fit_sig = sig[1:5]  # both models and both windows
            if await model_fit.confirmed():
                self._no_fit = (fit_sig, time.monotonic())
            held = self._no_fit
            if held and held[0] == fit_sig:
                both_on_card = len(m.loaded) == 2 and all(
                    s > 0 and v >= GPU_RESIDENT_SHARE * s for s, v in m.loaded.values())
                if time.monotonic() - held[1] < NO_FIT_SEC:
                    d = Decision(1, "models_dont_fit",
                                 "1 at a time: the graphics card can't hold both voice models with more")
                elif d.slots > known and not both_on_card:
                    # Once they didn't fit, only seeing both on the card
                    # raises the number again.
                    d = Decision(known, "ok", _plural(known))
        self.decision = d
        self.checked_at = _now_iso()
        if first and known is not None:
            # Start from what Ollama runs with now: a different number
            # still needs CONFIRM_CHECKS checks (boot readings are noisy).
            self.target = known
        if first:
            self._seed_last_apply()

        # Confirm a new number over CONFIRM_CHECKS checks; a changed setting
        # or model, or the setting's own number, needs no second look.
        if d.slots == self.target:
            self.pending, self._pending_count = None, 0
        else:
            if self.pending == d.slots:
                self._pending_count += 1
            else:
                self.pending, self._pending_count = d.slots, 1
            if changed or d.reason in ("override", "unmanaged", "models_dont_fit") or self._pending_count >= CONFIRM_CHECKS:
                self.target = d.slots
                self.pending, self._pending_count = None, 0
        self._sync_capacity()
        now = time.monotonic()
        # Memory running low, or a number set by hand, restarts at once;
        # anything else at most once every MIN_APPLY_INTERVAL_SEC.
        urgent = (d.reason in ("override", "models_dont_fit") or (d.reason == "low_memory" and known is not None
                                             and self.target < known))
        spaced = self._last_apply is None or now - self._last_apply >= MIN_APPLY_INTERVAL_SEC
        if (self.managed and known is not None and self.target != known
                and (self._apply_task is None or self._apply_task.done())
                and now >= self._failed.get(self.target, 0.0)
                and (urgent or spaced)):
            self._apply_task = asyncio.get_running_loop().create_task(
                self.apply(self.target), name="model-slots-apply")
        return d

    def _seed_last_apply(self) -> None:
        """After a core restart: the last restart the helper did (its
        state's ``at``) still counts for MIN_APPLY_INTERVAL_SEC, so
        restarting the core doesn't reset the hourly spacing."""
        if self._last_apply is not None:
            return
        state = helper_state() or {}
        at = state.get("at")
        if not state.get("requested") or not isinstance(at, str):
            return
        try:
            when = datetime.strptime(at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        except ValueError:
            return
        age = (datetime.now(timezone.utc) - when).total_seconds()
        if 0 <= age < MIN_APPLY_INTERVAL_SEC:
            self._last_apply = time.monotonic() - age

    def _sync_capacity(self) -> None:
        """The queue's limit: never above what Ollama runs with."""
        n = self.target
        if self.server_slots is not None:
            n = min(n, self.server_slots)
        self.scheduler.set_capacity(n)

    # ── applying ───────────────────────────────────────────────────────
    async def _wait_idle(self, max_sec: float) -> bool:
        """Pause the queue (typed and background; voice is never paused) at
        a moment nothing holds a slot, no voice turn is under way and no
        other request is open; True once paused. The pause lasts for every
        wait of the apply (:data:`APPLY_PAUSE_SEC`)."""
        deadline = time.monotonic() + max_sec
        while time.monotonic() < deadline:
            if not voice_activity.busy() and not llm_activity.busy():
                self.scheduler.pause("restarting the AI models", max_sec=APPLY_PAUSE_SEC)
                if self.scheduler.holding() == 0:
                    return True
                self.scheduler.resume()
            await asyncio.sleep(1.0)
        return False

    def _write_request(self, n: int) -> None:
        # In place, not by rename: the helper's path unit sees the close.
        with open(REQUEST_FILE, "w", encoding="ascii", newline="\n") as f:
            f.write(f"{n}\n")

    async def apply(self, n: int) -> bool:
        """Ask the root helper for ``n`` at a quiet moment and wait for
        Ollama to come back with it. True when it took."""
        if not await self._wait_idle(IDLE_WAIT_MAX_SEC):
            log.info("model slots: no quiet moment to restart the AI models for %d at once; later", n)
            return False
        self.applying = True
        ok = False
        try:
            if self.target != n:  # the number moved on while it waited
                return False
            if not await asyncio.to_thread(path_unit_active):
                # Nothing would read the request: say so, don't wait for it.
                self.managed = False
                self.error = "the helper that restarts the AI models isn't running"
                self._failed[n] = time.monotonic() + APPLY_BACKOFF_SEC
                log.warning("model slots: %s (%s)", self.error, HELPER_PATH_UNIT_NAME)
                return False
            before = helper_state() or {}
            log.info("model slots: restarting the AI models for %s", _plural(n))
            self._last_apply = time.monotonic()
            # From the request until Ollama answers again, a voice request
            # waits for it (_wait_for_restart) instead of failing.
            self.restarting = True
            await asyncio.to_thread(self._write_request, n)
            deadline = time.monotonic() + HELPER_WAIT_SEC
            state: dict[str, Any] | None = None
            while time.monotonic() < deadline:
                state = helper_state()
                if state is not None and state != before and state.get("requested") == n:
                    break
                await asyncio.sleep(0.5)
            else:
                state = None
            if state is None:
                self.error = "the helper that restarts the AI models didn't answer"
            elif state.get("error"):
                self.error = f"the AI models couldn't be restarted: {state.get('error')}"
            elif state.get("applied") != n:
                self.error = "the AI models kept their old setting"
            else:
                ok = await self._wait_ollama(OLLAMA_BACK_SEC)
                if not ok:
                    self.error = "the AI models didn't come back after the restart"
            self.restarting = False
            self.server_slots = await asyncio.to_thread(unit_slots)
            if ok:
                self.error = None
                self.applied_at = _now_iso()
                model_fit.restarted()
                self._failed.pop(n, None)
            else:
                self._failed[n] = time.monotonic() + APPLY_BACKOFF_SEC
                log.warning("model slots: %s", self.error)
        except OSError as e:
            self.error = f"the request to restart the AI models couldn't be written ({type(e).__name__})"
            self._failed[n] = time.monotonic() + APPLY_BACKOFF_SEC
            log.warning("model slots: %s", self.error)
        finally:
            self.applying = False
            self.restarting = False
            self._sync_capacity()
            self.scheduler.resume()
        if ok:
            try:
                from domovoi.llm_warmup import schedule_warm_up

                schedule_warm_up("AI models restarted for a new number at once")
            except Exception:  # noqa: BLE001
                pass
        return ok

    async def _wait_ollama(self, max_sec: float) -> bool:
        from domovoi.clients import ollama as ollama_client

        from domovoi import ai_features

        deadline = time.monotonic() + max_sec
        await asyncio.sleep(1.0)
        while time.monotonic() < deadline:
            if ai_features.turned_off():
                return True  # not asked with AI off: nothing to report as broken
            v = await ollama_client.server_version(timeout=2.0)
            if v.get("version"):
                return True
            await asyncio.sleep(1.0)
        return False

    # ── the loop ───────────────────────────────────────────────────────
    async def run(self) -> None:
        last = 0.0
        while True:
            try:
                now = time.monotonic()
                from domovoi import ai_features

                if ai_features.turned_off():
                    pass  # nothing asks the models; Ollama may not even run
                elif now - last >= CHECK_SEC or self._recheck or self.signature() != self._signature:
                    last, self._recheck = now, False
                    await self.check()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 — never stop checking
                log.warning("model slots: check failed: %s", type(e).__name__)
            self._wake.clear()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._wake.wait(), timeout=WATCH_SEC)

    def wake(self) -> None:
        """Check again soon (a setting saved)."""
        self._wake.set()

    def status(self) -> dict[str, Any]:
        d = self.decision
        running = self.scheduler.capacity
        line = d.line if d is not None else _plural(running)
        if d is not None and d.reason == "ok" and running < d.slots:
            line = f"{_plural(running)} now; {d.slots} at once after the AI models next restart"
            if self.applying:
                line = f"Restarting the AI models for {d.slots} at once"
        elif d is not None and d.reason == "override" and running < d.slots and self.managed:
            line = f"{_plural(running)} now; {d.slots} at once (set by hand) after the AI models next restart"
        m = self.measured
        return {
            "mode": mode(),
            "slots": running,
            "decided": d.slots if d else None,
            "reason": d.reason if d else None,
            "line": line,
            "managed": self.managed,
            "server_slots": self.server_slots,
            "pending": self.pending,
            "applying": self.applying,
            "error": self.error,
            "checked_at": self.checked_at,
            "applied_at": self.applied_at,
            "measured": None if m is None else {
                "mem_total_mib": m.mem_total_mib,
                "mem_available_mib": m.mem_available_mib,
                "cpu_cores": m.cpu_cores,
                "slot_mib": m.slot_mib,
                "on_gpu": bool(m.loaded) and all(v > 0 for _s, v in m.loaded.values()),
            },
            "queue": self.scheduler.snapshot(),
        }


HEADROOM = Headroom()


def start() -> None:
    """The core's boot: the queue on, the web's secret written, the first
    check and the loop."""
    enable(True)
    publish_secret()
    loop = asyncio.get_running_loop()
    if HEADROOM._task is None or HEADROOM._task.done():
        HEADROOM._task = loop.create_task(HEADROOM.run(), name="model-slots")


async def stop() -> None:
    for t in (HEADROOM._task, HEADROOM._apply_task):
        if t is not None and not t.done():
            t.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
    HEADROOM._task = HEADROOM._apply_task = None
    SCHEDULER.resume()


def wake() -> None:
    """A reapply hook: the setting or a model changed; check again now."""
    HEADROOM.wake()


async def held(make: Callable[[], Awaitable[Any]], priority: str | None = None, label: str = "") -> Any:
    """``await make()`` while holding a slot (a non-streamed call)."""
    async with slot(priority, label):
        return await make()


def _reset_for_tests() -> None:
    global SCHEDULER, HEADROOM, _enabled, _remote_gate, _default_priority, _secret
    _secret = None
    SCHEDULER = Scheduler()
    HEADROOM = Headroom(SCHEDULER)
    _enabled = False
    _remote_gate = None
    _default_priority = BACKGROUND
    _holding.clear()
