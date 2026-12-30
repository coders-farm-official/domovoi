"""Bounded thread pools for the core's heavy blocking work.

``asyncio.to_thread`` runs everything in the event loop's ONE default
pool (``min(32, cpu_count + 4)`` threads). That pool is shared with work
nothing ever plans for, such as resolving a host name before a connect.
When long jobs fill it, everything else queued behind them waits: on
2026-10-14 the core stopped answering, and one way to get there is a
voice download holding the speech engine's lock while every speech
request piled up behind it, one pool thread each, until the database
connects (a ``localhost`` lookup each) could no longer get a thread
(reproduced in the maintainers' functional test harness, kept outside this repo).

So the heavy users get pools of their own, each with a fixed number of
threads: speech recognition and voice analysis (background transcripts
apart from live ones), starting helper programs, speech synthesis,
plugin installs, reading audio files' tags and decoding pictures (in the
dashboard's process too, which uses the same pools). When one of them is saturated,
only its own work waits; the default pool, and the database behind it,
are left alone.

:func:`run` is ``asyncio.to_thread`` for a named pool: same semantics
(context variables copied, the result or exception returned to the
awaiting coroutine). Cancelling the await does not stop a thread that is
already running, exactly like ``to_thread``.

The pools are process-wide and not bound to an event loop, so tests that
open a fresh loop each time share them safely. Threads are created on
demand, up to the limit.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import functools
import itertools
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Iterator, TypeVar

T = TypeVar("T")

# Pool name -> worker threads. Sized for a household: a few rooms talking
# at once, never a crowd. The streaming layer runs one Whisper call (or
# voice embedding) per room at a time, so "speech" is how many rooms,
# phones and chat mics can be heard at the same moment before one waits.
POOL_SIZES: dict[str, int] = {
    # Whisper transcriptions (speculative and final) and the voice
    # embedder that tells household members apart.
    "speech": 8,
    # Speech recognition for background work (a video's transcript): one at
    # a time, and never one of the live "speech" threads, so a transcript
    # that is slow, cancelled or never returns can't use them up
    # (background_speech).
    "speech-background": 1,
    # Starting a helper program (domovoi/offloop_spawn.py). Starting one
    # waits on the disk; on a stalled disk that wait must not be the event
    # loop's, nor the speech or default pool's.
    "spawn": 4,
    # Text to speech: Piper synthesis. Never a download: a reply in a voice
    # that is loaded must not wait behind one that is still coming.
    "tts": 4,
    # A Piper voice's first download (clients/tts.py ensure_piper_voice),
    # once per voice however many replies wait for it.
    "downloads": 2,
    # Plugin installs, upgrades and packaging: pip, unzip, hashing.
    "plugins": 2,
    # Plugin update checks from git links (git ls-remote): one at a time,
    # and never in the install pool, so a long Check all can't hold an
    # install up (plugins_runtime/git_source.py).
    "plugin-checks": 1,
    # Reading the tags inside audio files (domovoi.media_tags): the library
    # and audiobook indexers, a downloaded episode's chapters, the
    # dashboard's cover-art route. Two at a time bounds what crafted files
    # can make the process hold (each read keeps to the reader's budget),
    # and a slow file can't hold the event loop (delta review B2, S2).
    "tags": 2,
    # Decoding pictures with Pillow (domovoi.image_safety): a chat
    # picture's checks and the copy the vision model gets, the picture
    # libraries' thumbnails. Each decode is at most 40 megapixels; three at
    # a time bounds the memory they take together (delta review S7).
    "pictures": 3,
    # Saving the sheet editor's grid into an existing .xlsx / .csv, which
    # reads the whole file (up to ~280 MB for the largest it takes): one at
    # a time (delta review S6).
    "sheets": 1,
    # The document editor's formatted documents (domovoi.richdoc): the
    # allowlist pass over a load or a save (up to 32 MiB, pictures
    # embedded) and the Word conversion, never on the event loop.
    "documents": 2,
}

_pools: dict[str, ThreadPoolExecutor] = {}
_pools_lock = threading.Lock()


def pool(name: str) -> ThreadPoolExecutor:
    """The process-wide pool called ``name`` (one of :data:`POOL_SIZES`),
    created on first use."""
    if name not in POOL_SIZES:
        raise KeyError(f"no executor pool named {name!r}")
    ex = _pools.get(name)
    if ex is None:
        with _pools_lock:
            ex = _pools.get(name)
            if ex is None:
                ex = ThreadPoolExecutor(
                    max_workers=POOL_SIZES[name], thread_name_prefix=f"domovoi-{name}"
                )
                _pools[name] = ex
    return ex


# What each pool's threads are running right now: pool -> {call id: the
# moment (time.monotonic) its thread started it}; and when each pool last
# finished a call. A thread that never returns can't be stopped, so this is
# how the core sees one (domovoi/turn_watchdog.py: the Health page's
# "speech recognition is stuck", the automatic restart).
_running: dict[str, dict[int, float]] = {}
_last_done: dict[str, float] = {}
_track_lock = threading.Lock()
_call_ids = itertools.count(1)
# call id -> the tag its caller gave it (background speech only).
_tags: dict[int, str] = {}

# Set (to the caller's tag) while the current task asks for speech
# recognition on behalf of background work.
_background: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "domovoi_background_speech", default=None)


@contextlib.contextmanager
def background_speech(tag: str) -> Iterator[None]:
    """Within this block (and in tasks created inside it), work asked of the
    "speech" pool goes to "speech-background" instead, remembered as
    ``tag``. A client that falls back to this server's own model from a
    remote one is covered too, because the variable travels with the task."""
    token = _background.set(tag)
    try:
        yield
    finally:
        _background.reset(token)


# When (time.monotonic) the speech model last answered, here or on the
# speech service. Voice identification and noise clean-up share the pool but
# not the model, so ``last_finished`` can't say this.
_last_decode: float | None = None


def note_decode(*, now: float | None = None) -> None:
    global _last_decode
    _last_decode = time.monotonic() if now is None else now


def last_decode() -> float | None:
    return _last_decode


def running_tagged(name: str, *, now: float | None = None) -> list[tuple[float, str]]:
    """``(age in seconds, tag)`` for each tagged call pool ``name`` is
    running."""
    t = time.monotonic() if now is None else now
    with _track_lock:
        return [(max(0.0, t - s), _tags.get(k, "")) for k, s in _running.get(name, {}).items()]


def _tracked(name: str, call: Callable[[], T], tag: str | None = None) -> T:
    key = next(_call_ids)
    with _track_lock:
        _running.setdefault(name, {})[key] = time.monotonic()
        if tag is not None:
            _tags[key] = tag
    try:
        return call()
    finally:
        with _track_lock:
            _running.get(name, {}).pop(key, None)
            _tags.pop(key, None)
            _last_done[name] = time.monotonic()


async def run(name: str, func: Callable[..., T], /, *args: Any, **kwargs: Any) -> T:
    """Run ``func(*args, **kwargs)`` in the pool called ``name`` and return
    its result: :func:`asyncio.to_thread`, in a bounded pool of its own."""
    loop = asyncio.get_running_loop()
    ctx = contextvars.copy_context()
    call = functools.partial(ctx.run, func, *args, **kwargs)
    tag = _background.get() if name == "speech" else None
    if tag is not None:
        name = "speech-background"
    return await loop.run_in_executor(pool(name), functools.partial(_tracked, name, call, tag))


def running_ages(name: str, *, now: float | None = None) -> list[float]:
    """How long (seconds) each call a thread of pool ``name`` is running
    has been running, oldest first. Queued calls are not counted."""
    t = time.monotonic() if now is None else now
    with _track_lock:
        starts = list(_running.get(name, {}).values())
    return sorted((max(0.0, t - s) for s in starts), reverse=True)


def last_finished(name: str) -> float | None:
    """When (time.monotonic) a call in pool ``name`` last finished, or None."""
    with _track_lock:
        return _last_done.get(name)


def busy() -> dict[str, dict[str, int]]:
    """``{name: {"threads", "max", "queued"}}`` for each pool created so
    far: how many threads it runs, its limit, and how many calls wait for a
    thread. Diagnostics only (the loop watchdog prints it with a stall)."""
    out: dict[str, dict[str, int]] = {}
    for name, ex in list(_pools.items()):
        try:
            queued = ex._work_queue.qsize()  # noqa: SLF001 - read-only peek
            threads = len(ex._threads)  # noqa: SLF001
        except Exception:  # noqa: BLE001
            queued, threads = -1, -1
        out[name] = {"threads": threads, "max": POOL_SIZES.get(name, -1), "queued": queued}
    return out
