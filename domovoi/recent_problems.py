"""Recent problems: the last warnings and errors a process logged, kept in
memory so an admin can read them on Settings → System → Health instead of
saving the logs from the tray and opening ``core.log`` (owner-approved,
2026-11-28).

Each process (the core and the web) installs one :class:`ProblemBuffer` on
its root logger (and on ``uvicorn``, whose loggers don't propagate to the
root). It keeps the newest :data:`MAX_LINES` records at WARNING and above:
when (UTC, ISO), the level, the logger's name and the formatted message,
with the last line of an exception's traceback when there is one.

What it holds is what the log file holds, never more:

* every record already went through :func:`domovoi.log_privacy.install`'s
  record factory (credential values blanked as the record is made), and
  the formatted line goes through :func:`domovoi.log_privacy.scrub` once
  more here, so a record made before the factory was installed, or a
  message whose argument only became text when formatted, is blanked too;
* what people said shows the way it does in the file (``<5 words>`` unless
  the process logs at DEBUG, :func:`domovoi.log_privacy.said`);
* each line is cut at :data:`LINE_MAX` characters, after the scrub, so a
  cut can never leave half a credential behind.

Nothing is written to disk and a restart forgets it all. Pure memory and
string work; a failure here never loses the record for the other handlers.

A line said again is one line (2026-11-29: one plugin's warning every
20-30 seconds was burying real errors): a record whose logger and message
match a line already held counts on it (``count``), moves it to the newest
place and updates its ``last_at`` (``at`` is ``last_at``; ``first_at`` is
when it was first logged). :data:`MAX_LINES` counts distinct lines.
"""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Any

from domovoi.log_privacy import exception_line, scrub

#: How many distinct lines each process keeps.
MAX_LINES = 200
#: How long one line may be (the message with its exception line).
LINE_MAX = 500
#: How long a logger's name may be.
NAME_MAX = 120
#: The loggers the buffer is attached to. ``uvicorn`` holds its own handler
#: and doesn't propagate (its ``uvicorn.error`` child, "Exception in ASGI
#: application", reaches it), so the root alone would miss it.
_LOGGERS = ("", "uvicorn")


def cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


class ProblemBuffer(logging.Handler):
    """A :class:`logging.Handler` that keeps the newest records at
    WARNING and above as plain dicts (see the module docstring)."""

    def __init__(self, capacity: int = MAX_LINES, line_max: int = LINE_MAX) -> None:
        super().__init__(level=logging.WARNING)
        self.capacity = capacity
        self.line_max = line_max
        # (logger, message) -> the line, oldest first.
        self._lines: OrderedDict[tuple[str, str], dict[str, Any]] = OrderedDict()
        self._last: logging.LogRecord | None = None
        self._guard = threading.Lock()

    def line_for(self, record: logging.LogRecord) -> dict[str, str]:
        """The buffered form of ``record``: scrubbed, then cut."""
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 — a bad format string still says something
            message = str(record.msg)
        if record.exc_info and record.exc_info[0] is not None:
            # Not traceback.format_exception_only: for a chained exception
            # it reads source files, and this runs on the event loop.
            try:
                last = exception_line(record.exc_info[0], record.exc_info[1]).strip()
            except Exception:  # noqa: BLE001
                last = record.exc_info[0].__name__
            message = f"{message} | {last}" if message else last
        message = scrub(" ".join(message.split()))
        at = datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds")
        return {
            "at": at,
            "level": record.levelname,
            "logger": cut(scrub(record.name or "root"), NAME_MAX),
            "message": cut(message, self.line_max),
        }

    def emit(self, record: logging.LogRecord) -> None:
        try:
            with self._guard:
                # One record reaching both the root and uvicorn's logger (a
                # uvicorn logger someone set to propagate) is kept once.
                if record is self._last:
                    return
                self._last = record
            line = self.line_for(record)
            key = (line["logger"], line["message"])
            with self._guard:
                held = self._lines.get(key)
                if held is not None:
                    # Said again: counted on the line it already has.
                    held["count"] += 1
                    held["at"] = held["last_at"] = line["at"]
                    held["level"] = line["level"]
                    self._lines.move_to_end(key)
                    return
                self._lines[key] = {**line, "count": 1, "first_at": line["at"], "last_at": line["at"]}
                while len(self._lines) > self.capacity:
                    self._lines.popitem(last=False)
        except Exception:  # noqa: BLE001 — never lose the line for the file over this
            pass

    def lines(self, limit: int | None = None) -> list[dict[str, Any]]:
        """Newest first (by when last logged); at most ``limit`` when given.
        Each: ``at`` (= ``last_at``), ``level``, ``logger``, ``message``,
        ``count``, ``first_at``, ``last_at``."""
        with self._guard:
            out = [dict(ln) for ln in reversed(self._lines.values())]
        return out[:limit] if limit is not None and limit >= 0 else out

    def clear(self) -> None:
        with self._guard:
            self._lines.clear()
            self._last = None


#: This process's buffer.
BUFFER = ProblemBuffer()


def install(buffer: ProblemBuffer | None = None) -> ProblemBuffer:
    """Attach ``buffer`` (this process's :data:`BUFFER` by default) to the
    root logger and uvicorn's. Idempotent: the web imports parts of the
    core, and both mains call it."""
    buf = buffer or BUFFER
    for name in _LOGGERS:
        logger = logging.getLogger(name)
        if buf not in logger.handlers:
            logger.addHandler(buf)
    return buf


def payload(limit: int | None = None, buffer: ProblemBuffer | None = None) -> dict[str, Any]:
    """The route's answer: ``{"lines": [{at, level, logger, message, count,
    first_at, last_at}], "max": N}``, newest first."""
    buf = buffer or BUFFER
    return {"lines": buf.lines(limit), "max": buf.capacity}


def repeat_words(line: dict[str, Any]) -> str:
    """What Copy and the report add after a line said more than once:
    " (×37 since <first_at>)"; "" for a line said once."""
    count = line.get("count")
    if not isinstance(count, int) or count < 2:
        return ""
    first = line.get("first_at")
    return f" (×{count} since {first})" if isinstance(first, str) and first else f" (×{count})"
