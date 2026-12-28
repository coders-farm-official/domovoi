"""What the core's and the web's log lines may hold (S5, delta review
2026-10-16): no credential ever, and what people said only at DEBUG.

Spoken and typed words
----------------------

A log line that names what somebody said — a transcript, the search it
became, the reply it got — passes the words through :func:`said`. At the
default level the line shows only how many words there were
(``<5 words>``); with the process's log level at DEBUG
(``LOG_LEVEL=DEBUG``, what an operator sets to chase a misrecognition) it
shows them, as before. So the journal, kept on disk, holds the household's
words only while someone has chosen to log at DEBUG.

A client's own request line is treated the same way: httpx logs every
request's URL at INFO, so :func:`scrub` blanks a search's words in it
(``?q=``, ``query``, ``srsearch``, ``search``, ``term``, ``pattern``) and the
page title in a Wikipedia ``/wiki/`` or ``/page/summary/`` path to
``<words>`` unless the process logs at DEBUG (W1 review: a lookup's words
reached the journal through httpx).

Credentials
-----------

Both processes log to stdout, which on a Linux server (and the Windows
install's distro) is the systemd journal, kept on disk
(``scripts/linux/units/journald-domovoi.conf``). Before this module the
web's uvicorn access log wrote every ``?device_token=<household token>``
URL the dashboard builds (``web/static/data.js`` puts the token in the URLs
of Files, Videos, chat images and the editors), and the core's uvicorn
wrote a WebSocket's ``?token=`` the same way ("WebSocket /ws/state?token=…"
[accepted]). Anyone who can read the journal (root, ``adm`` and
``systemd-journal`` members) then held the household token.

:func:`install` wraps the logging module's record factory, so EVERY record
either process creates passes through :func:`scrub` before any handler,
filter or formatter sees it, whatever logger it came from and however
uvicorn or a ``dictConfig`` set the handlers up. What it blanks, keeping
the name so a line still says what was sent:

* the value of a parameter whose name says it is a credential (``…token``,
  ``…secret``, ``…password``, ``…api_key``, ``sig``, ``signature``,
  ``setup_code``), written ``name=value`` in a query string or a log line:
  ``device_token=hh-…`` → ``device_token=***``;
* an ``Authorization: Bearer …`` value.

It looks at the message, the string arguments, URL objects (httpx's,
Starlette's) and exceptions among the arguments, and a traceback's text.
The shape of ``record.args`` is kept (uvicorn's access formatter unpacks it
into five fields); only strings are replaced by strings.

Pure string work, no I/O; a failure inside it leaves the record as it was
rather than losing the line.
"""

from __future__ import annotations

import logging
import re
from typing import Any

#: What a credential's parameter name looks like. Matched only where a
#: name starts (after ``?``, ``&``, ``;``, a space, a comma, a quote or a
#: bracket, or at the start), so ``returncode=`` or ``tokens_used=`` are
#: left alone.
_NAME = r"[A-Za-z0-9_\-]*(?:token|secret|password|passwd|api[_\-]?key)|sig|signature|setup_code"

#: A value may not start with a ``%`` that is not a URL escape: that is a
#: format placeholder (``token=%s``), handled by :data:`_PLACEHOLDER_RE`.
_VALUE_START = r"(?!%(?![0-9A-Fa-f]{2}))"
#: In a QUERY STRING (after ``?`` or ``&``) a value runs to the next ``&``,
#: ``#``, quote or space, whatever it holds: a household token may be any
#: printable ASCII, and a browser leaves ``'()!*~`` unescaped and turns the
#: rest into ``%XX`` (a token starting with ``#`` is sent as ``%23…``), so
#: the general rule's stops below would leave part of it in the line.
_QUERY_PARAM_RE = re.compile(
    r"(?P<lead>[?&])(?P<name>" + _NAME + r")=(?P<value>" + _VALUE_START + r"[^&\s\"#]+)",
    re.IGNORECASE,
)
_PARAM_RE = re.compile(
    r"(?P<lead>(?:^|[?&;\s,(\"'\[{]))(?P<name>" + _NAME + r")=(?P<value>"
    + _VALUE_START + r"[^&\s\"'#,;)\]}]+)",
    re.IGNORECASE,
)
#: A format string that puts an argument right after a credential's name
#: (``"pairing_token=%s"``): such a record is formatted first, then scrubbed.
_PLACEHOLDER_RE = re.compile(
    r"(?:^|[?&;\s,(\"'\[{])(?:" + _NAME + r")=%", re.IGNORECASE,
)
_BEARER_RE = re.compile(r"(?P<lead>\bbearer\s+)(?P<value>[A-Za-z0-9._~+/=\-]{6,})", re.IGNORECASE)

#: What a blanked value becomes.
MASK = "***"

#: The marker :func:`install` leaves on the factory it installs.
_MARK = "_domovoi_log_scrub"


#: Search words in a URL a client logs (httpx's "HTTP Request: GET …?q=…"):
#: a lookup's or a check's words, which are what people said. Blanked at the
#: default level like :func:`said`'s words, shown at DEBUG.
_WORDS_RE = re.compile(
    r"(?P<lead>[?&](?:q|query|srsearch|search|term|pattern)=)(?P<value>[^&\s\"'#]+)", re.IGNORECASE,
)
#: The station directory's search fields (the radio plugin): only in a URL on
#: its own host, where ``name`` / ``tag`` / ``language`` are what was said.
_STATION_DIR_URL_RE = re.compile(r"radio-browser\.info/[^\s\"'<>]*", re.IGNORECASE)
_STATION_DIR_WORDS_RE = re.compile(
    r"(?P<lead>[?&](?:name|tag|language)=)(?P<value>[^&\s\"'#]+)", re.IGNORECASE,
)
#: Routes whose ``q`` is blanked at EVERY level, DEBUG included: the
#: household's photo and video searches (design MEDIA-UNDERSTANDING §8,
#: "query words are not logged"). The access log's request line for them
#: never carries the words.
ALWAYS_BLANK_PATHS = ("/api/media/search",)
_ALWAYS_PATH_RE = re.compile(
    r"(?:" + "|".join(re.escape(p) for p in ALWAYS_BLANK_PATHS) + r")\?[^\s\"'#]*"
)
_Q_RE = re.compile(r"(?P<lead>[?&]q=)(?P<value>[^&\s\"'#]*)", re.IGNORECASE)
#: The player relay's token is the path's last segment, not a parameter
#: (domovoi/player_relay.py; L23, review 2026-11-23): blanked like one.
_RELAY_PATH_RE = re.compile(r"(?P<lead>/v1/player-relay/)(?P<value>[A-Za-z0-9_\-]+)")
#: A page title in a Wikipedia API or page path, derived from the words.
_TITLE_PATH_RE = re.compile(r"(?P<lead>/(?:page/summary|wiki)/)(?P<value>[^?#\s\"']+)")
WORDS_MASK = "<words>"
#: Path segments that ARE a credential (1.5.0): a room screen's thumbnail
#: token, ``/v1/room-media/{token}`` (domovoi/room_media.py). Blanked at
#: every level; the access line keeps the route.
_PATH_TOKEN_RE = re.compile(r"(?P<lead>/v1/room-media/)(?P<value>[^/?#\s\"']+)")


#: A name and password written into an address (a proxy in front of a model
#: server).
# The second shape is ``name:password`` where the password holds a space or a
# quote; digits straight after the colon are a port, not a password.
_USERINFO_RE = re.compile(
    r"(?P<lead>\b[A-Za-z][A-Za-z0-9+.\-]*://)"
    r"(?:[^/\s\"'?#]*@|[^/\s\"'?#:@\[]+:(?!\d{1,5}(?:[\s\"'/,;:.)\]}>]|\Z))[^/?#\r\n]*@)"
)


def _words_hidden() -> bool:
    return not logging.getLogger().isEnabledFor(logging.DEBUG)


def _may_hold(text: str) -> bool:
    lowered = text.lower()
    return ("=" in text or "bearer" in lowered or ("@" in text and "://" in text) or "/wiki/" in text or "/page/summary/" in text
            or "/player-relay/" in text or "/v1/room-media/" in text)


def scrub(text: str) -> str:
    """``text`` with every credential value blanked (see the module
    docstring). Unchanged text is returned as the same object."""
    if not text or not _may_hold(text):
        return text
    if "@" in text:
        text = _USERINFO_RE.sub(lambda m: f"{m.group('lead')}{MASK}@", text)
    if "/v1/room-media/" in text:
        text = _PATH_TOKEN_RE.sub(lambda m: f"{m.group('lead')}{MASK}", text)
    if "/api/media/" in text:
        text = _ALWAYS_PATH_RE.sub(lambda m: _Q_RE.sub(lambda q: f"{q.group('lead')}{WORDS_MASK}", m.group(0)), text)
    if "/player-relay/" in text:
        text = _RELAY_PATH_RE.sub(lambda m: f"{m.group('lead')}{MASK}", text)
    out = _QUERY_PARAM_RE.sub(lambda m: f"{m.group('lead')}{m.group('name')}={MASK}", text)
    out = _PARAM_RE.sub(lambda m: f"{m.group('lead')}{m.group('name')}={MASK}", out)
    if _words_hidden():
        out = _WORDS_RE.sub(lambda m: f"{m.group('lead')}{WORDS_MASK}", out)
        out = _TITLE_PATH_RE.sub(lambda m: f"{m.group('lead')}{WORDS_MASK}", out)
        if "radio-browser" in out.lower():
            out = _STATION_DIR_URL_RE.sub(
                lambda u: _STATION_DIR_WORDS_RE.sub(
                    lambda m: f"{m.group('lead')}{WORDS_MASK}", u.group(0)
                ),
                out,
            )
    if "earer" in out:
        out = _BEARER_RE.sub(lambda m: f"{m.group('lead')}{MASK}", out)
    return out


def _scrub_arg(arg: Any) -> Any:
    if isinstance(arg, str):
        return scrub(arg)
    if isinstance(arg, (int, float, bytes, bool)) or arg is None:
        return arg
    # httpx.URL, starlette.datastructures.URL, yarl.URL: formatted with
    # %s into the line, so their text is what has to be clean.
    if type(arg).__name__ == "URL" or isinstance(arg, BaseException):
        try:
            text = str(arg)
        except Exception:
            return arg
        clean = scrub(text)
        return arg if clean == text else clean
    return arg


def scrub_record(record: logging.LogRecord) -> None:
    """Blank credentials in ``record`` in place (message, arguments and
    traceback text). Never raises."""
    try:
        if isinstance(record.msg, str) and record.args and _PLACEHOLDER_RE.search(record.msg):
            # The credential is an argument: blank it in the formatted line.
            record.msg, record.args = scrub(record.getMessage()), ()
        if isinstance(record.msg, str):
            record.msg = scrub(record.msg)
        args = record.args
        if isinstance(args, tuple) and args:
            clean = tuple(_scrub_arg(a) for a in args)
            if any(c is not a for c, a in zip(clean, args)):
                record.args = clean
        elif isinstance(args, dict) and args:
            clean_map = {k: _scrub_arg(v) for k, v in args.items()}
            if any(clean_map[k] is not v for k, v in args.items()):
                record.args = clean_map
        if record.exc_info and record.exc_info[0] is not None and not record.exc_text:
            text = logging.Formatter().formatException(record.exc_info)
            clean_text = scrub(text)
            if clean_text != text:
                # Formatters use exc_text when it is set, so the traceback
                # they print is the scrubbed one.
                record.exc_text = clean_text
    except Exception:  # noqa: BLE001 — never lose the line over this
        pass


def install() -> None:
    """Wrap the process's log record factory with :func:`scrub_record`.
    Idempotent: importing both the core's and the web's main module (the
    web imports parts of the core) installs it once."""
    current = logging.getLogRecordFactory()
    if getattr(current, _MARK, False):
        return

    def factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = current(*args, **kwargs)
        scrub_record(record)
        return record

    setattr(factory, _MARK, True)
    logging.setLogRecordFactory(factory)


# ─── Spoken and typed words ───────────────────────────────────────────────


class _Said:
    """A person's words in a log line's arguments: their ``repr`` at DEBUG,
    only their word count otherwise. Judged when the line is formatted
    (lazily, as %-style arguments are), against the root logger, whose
    level is the process's ``LOG_LEVEL``."""

    __slots__ = ("_text",)

    def __init__(self, text: Any) -> None:
        self._text = "" if text is None else str(text)

    def _shown(self) -> str:
        if logging.getLogger().isEnabledFor(logging.DEBUG):
            return repr(self._text)
        words = len(self._text.split())
        return f"<{words} word{'' if words == 1 else 's'}>"

    def __repr__(self) -> str:
        return self._shown()

    __str__ = __repr__


def said(text: Any) -> _Said:
    """Wrap what somebody said (or typed, or was answered) for a log line:
    ``log.info("declined %r", said(transcript))``. See the module
    docstring."""
    return _Said(text)
