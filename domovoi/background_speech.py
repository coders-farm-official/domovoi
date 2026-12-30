"""Speech recognition for background work: what is said in a video.

A voice request comes first. A background transcript (a library video, a
video attached to a chat) runs on the one "speech-background" thread of
:mod:`domovoi.executors`, so it never takes a live request's thread, however
often a voice turn cancels and restarts it.

It can't be stopped once running: Python can't end a thread, and the
server's one speech model decodes one piece at a time, so a decode that
never returns also holds up every later one until Domovoi restarts
(:func:`domovoi.turn_watchdog.restart_reason` sees it). What this module can
do is stop waiting after :data:`CAP_SEC`, say which piece it was (so it is
never sent again), and send nothing more while that call is still
running. A piece of sound is at most ten seconds long
(``chat_video/limits.py``), so a decode this old is not merely slow.
"""

from __future__ import annotations

import asyncio
import hashlib
from typing import Awaitable, Callable

from domovoi import executors

#: The longest one piece's decode may take.
CAP_SEC = 180.0
_POLL_SEC = 0.5
#: After this many pieces of one video have hung, the rest of its sound is
#: not sent: each one holds the speech model until the house restarts.
MAX_LEFT_OUT = 2


class SpeechTooSlow(Exception):
    """This piece of sound was not transcribed in :data:`CAP_SEC`."""

    def __init__(self) -> None:
        super().__init__(f"speech recognition did not finish a short piece of sound in {CAP_SEC:.0f} s")


class SpeechBusyStuck(Exception):
    """An earlier background piece is still running, past :data:`CAP_SEC`."""

    def __init__(self) -> None:
        super().__init__("speech recognition is still busy with a piece that never finished")


def _tag(pcm: bytes) -> str:
    return hashlib.blake2b(pcm, digest_size=16).hexdigest()


def stuck() -> bool:
    """Whether the background thread has been on one call too long."""
    return any(age >= CAP_SEC for age, _ in executors.running_tagged("speech-background"))


def check_free(tag: str | None = None) -> None:
    """Raise when the background thread has been on one call too long:
    :class:`SpeechTooSlow` if that call is for ``tag``, else
    :class:`SpeechBusyStuck`."""
    for age, running in executors.running_tagged("speech-background"):
        if age >= CAP_SEC:
            raise SpeechTooSlow() if tag is not None and running == tag else SpeechBusyStuck()


async def transcribe(pcm: bytes, make: Callable[[], Awaitable[str]]) -> str:
    """``await make()`` (a speech client's transcription of ``pcm``) as
    background work, for at most :data:`CAP_SEC` of decoding. Time spent
    waiting for the background thread doesn't count.

    :class:`SpeechTooSlow` means a decode of this piece was sent and has run
    that long (by this call, or by an earlier one whose waiter was cancelled):
    the caller leaves the piece out and never sends it again. While another
    piece's call is stuck nothing is sent (:class:`SpeechBusyStuck`)."""
    tag = _tag(pcm)
    check_free(tag)
    with executors.background_speech(tag):
        task = asyncio.ensure_future(make())  # the task carries the variable
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=_POLL_SEC)
            if done:
                return task.result()
            check_free(tag)
    finally:
        if not task.done():
            # A call still queued is dropped; a running one runs on, on the
            # background thread only.
            task.cancel()
