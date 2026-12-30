"""A short line said in the room while a voice turn is still working.

One place for the rules every interim line follows, whoever says it: the
core while a model is slow to answer, the music handler's "Still looking…"
during a slow online search, and a plugin's ``sdk.speech.interim`` (SDK
1.20):

* **Late, not early.** Nothing is said in the first
  :data:`INTERIM_AFTER_SEC` of a turn: most answers start by then, and a
  line said just before the answer only delays it. :func:`while_waiting`
  waits that long for the work and says its line only if the work isn't
  done (and hasn't started answering) by then.
* **Once per turn.** The first line that goes out takes the turn's one
  slot; every later one is refused.
* **"Getting ready" once in a while.** A room that heard it in the last
  :data:`COLD_AGAIN_SEC` hears "One moment." instead.
* **Plain words.** The core's own lines name no machinery: a model that is
  really loading is "getting ready", a slow one is just "one moment".
* **Voice turns only.** The streaming layer stamps
  ``Context.speak_interim`` on a spoken turn; typed chat, away chat, the
  dashboard's play box and ``/v1/intent`` have none, so nothing is said or
  shown there.

A line that went out is listed in ``Context.interim_said``, so the room's
history shows it before the reply (router.heard_text). Never raises: an
interim line is best-effort.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Awaitable, Callable

log = logging.getLogger(__name__)

#: How long a voice turn waits with nothing to say before an interim line
#: (from the start of routing, or from the start of the wait when the turn
#: has no start time). Warm Q&A answers on the reference CPU host start well
#: inside it (llama3.2:3b's first sentence 0.7-2.4 s, the tool model's
#: first word ~0.6-0.7 s: docs/CPU_HOST.md, clients/ollama.py); a cold load
#: or a long prefill does not.
INTERIM_AFTER_SEC = 3.0

#: Slack for the clock when :func:`say` checks the turn's age against
#: :data:`INTERIM_AFTER_SEC` (a timer may fire a hair early).
_AGE_SLACK_SEC = 0.1

#: The longest interim line: a few seconds of speech, so the reply it opens
#: isn't held up behind it.
INTERIM_MAX_CHARS = 120

#: Said when the model a voice turn waits on was not loaded when the turn
#: asked (Ollama's /api/ps), and the answer still hasn't started.
COLD_TEXT = "Just a moment, I'm getting ready."
#: Said when the model was loaded (or that couldn't be told) and is just
#: slow to start its answer.
SLOW_TEXT = "One moment."

#: What :func:`line_for` takes: whether the model a turn waits on was
#: loaded when it asked.
COLD = "cold"
WARM = "warm"
UNKNOWN = "unknown"


#: A room hears :data:`COLD_TEXT` at most once in this long (follow-ups and
#: the next questions of one conversation).
COLD_AGAIN_SEC = 300.0
_cold_said: dict[str, float] = {}


def reset_said() -> None:
    _cold_said.clear()


def _said_cold_lately(room_id: Any) -> bool:
    at = _cold_said.get(str(room_id))
    return at is not None and time.monotonic() - at < COLD_AGAIN_SEC


def line_for(warmth: str | None) -> str:
    """The line for a turn waiting on a model: :data:`COLD_TEXT` only when
    the model was known not to be loaded; :data:`SLOW_TEXT` when it was,
    or when that couldn't be told."""
    return COLD_TEXT if warmth == COLD else SLOW_TEXT


def short_line(text: Any) -> str:
    """``text`` as one short line: whitespace collapsed, cut at a word
    boundary to :data:`INTERIM_MAX_CHARS` with an ellipsis. "" for none."""
    line = " ".join(str(text or "").split())
    if len(line) <= INTERIM_MAX_CHARS:
        return line
    cut = line[: INTERIM_MAX_CHARS - 1]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(" ,;:.-") + "…"


def _turn_age(ctx: Any) -> float | None:
    started = getattr(ctx, "turn_started", None)
    if not isinstance(started, (int, float)) or isinstance(started, bool):
        return None
    return time.monotonic() - float(started)


def _slot_taken(ctx: Any) -> bool:
    said = getattr(ctx, "interim_said", None)
    return isinstance(said, list) and bool(said)


async def say(ctx: Any, text: Any, *, handler: str | None = None) -> bool:
    """Say ``text`` in the room now, as the opening of this turn's reply.
    True when it went out (it is then listed in ``ctx.interim_said``);
    False when it was not said: not a voice turn, the turn's one line
    already said, the turn younger than :data:`INTERIM_AFTER_SEC`, empty
    text, or a speech failure. ``handler`` labels the response_start frame
    (a plugin's handler, "music"); the core's own lines leave it out."""
    try:
        speak = getattr(ctx, "speak_interim", None)
        if not callable(speak) or _slot_taken(ctx):
            return False
        age = _turn_age(ctx)
        if age is not None and age < INTERIM_AFTER_SEC - _AGE_SLACK_SEC:
            log.debug("interim line refused: the turn is only %.1f s old", age)
            return False
        line = short_line(text)
        room = getattr(ctx, "room_id", None)
        if line == COLD_TEXT and room and _said_cold_lately(room):
            line = SLOW_TEXT
        if not line:
            return False
        spoke = await (speak(line, handler=handler) if handler else speak(line))
        if spoke is not True:
            return False
        if line == COLD_TEXT and room:
            _cold_said[str(room)] = time.monotonic()
        said = getattr(ctx, "interim_said", None)
        if isinstance(said, list):
            said.append(line)
        return True
    except Exception as e:  # noqa: BLE001 - an interim line is best-effort
        log.warning("interim line failed: %s", e)
        return False


async def while_waiting(
    ctx: Any,
    work: Awaitable[Any],
    text: str | Callable[[], str],
    *,
    handler: str | None = None,
    started: Callable[[], bool] | None = None,
) -> Any:
    """Await ``work`` and return its result (or raise its error). If it
    isn't done once the turn has waited :data:`INTERIM_AFTER_SEC`, say
    ``text`` first (through :func:`say`, so once per turn) while it carries
    on. ``text`` may be a callable, read only when the line is due.
    ``started()`` True means the answer is already on its way (a first
    token): then nothing is said."""
    task = asyncio.ensure_future(work)
    try:
        if callable(getattr(ctx, "speak_interim", None)) and not _slot_taken(ctx):
            age = _turn_age(ctx)
            delay = INTERIM_AFTER_SEC if age is None else max(0.0, INTERIM_AFTER_SEC - age)
            done, _ = await asyncio.wait({task}, timeout=delay)
            if not done and not (started is not None and started()):
                line = text() if callable(text) else text
                if line:
                    await say(ctx, line, handler=handler)
        return await task
    finally:
        if not task.done():
            task.cancel()
