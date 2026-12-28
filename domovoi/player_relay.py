"""A room's music player plays a remote stream or file through the core (SDK 1.17).

A room's player (an MPD container) would fetch a remote URL with its own
DNS lookup and its own redirect following, out of reach of every check in
the core. So a plugin never hands it one. It asks
``sdk.playback.relay_url(room_id, remote_url, kind=...)`` and hands the
player the URL that comes back: ``GET /v1/player-relay/<token>`` on the
core, which fetches the remote URL itself through
:func:`domovoi.net_safety.open_raw_stream` (http(s) only, every redirect
hop re-checked and pinned to the address its check judged, identity
asked for and any other ``Content-Encoding`` refused) and passes the raw
bytes on, read with :func:`domovoi.net_safety.iter_raw` in chunks of at
most :data:`_CHUNK` bytes: nothing is ever decompressed, so a few bytes on
the wire can't become gigabytes in the core (H2, review 2026-11-23). Only audio or other media is passed: a page, a script or a
playlist (which a player would open entry by entry, past the relay) is
refused before a byte moves.

The remote URL is fixed when the token is minted; the player's request
chooses nothing but, for a file, a byte range. So the route is not a
proxy anyone can point somewhere.

The token is random (256 bits), bound to one room, one remote URL and the
address that room's player calls from (:func:`domovoi.player_route.player_route`),
and must be first presented within :data:`OPEN_WITHIN_SEC`. A presentation
from any other address is answered 404 and changes nothing (L23: a LAN
host that read a token can't end a room's stream with it), and so is any
request that carries a forwarding header (L24: a local process could
otherwise claim the player's address through the server's
``X-Forwarded-For`` rewrite, which trusts loopback). A new token for the
room, or a stop in the room, ends the old one and any stream it is
serving. Then by kind:

* ``radio`` (a live stream): good for ONE connection, as the radio plugin's
  own relay was (M11). ICY metadata is asked for when the player asks, and
  ``icy-metaint`` passed back with the bytes unchanged, so the station's
  song titles still reach "now playing". A ``Range`` header is not passed.
* ``file`` (a finite media file): good for any number of requests for
  :data:`FILE_TTL_SEC` after it was minted, because a player that seeks or
  resumes after a pause opens the file again with ``Range: bytes=N-``. One
  plain byte range is passed to the remote server and its ``206`` answer
  (``Content-Range``, ``Content-Length``, ``Accept-Ranges``) passed back. A
  new request ends the token's earlier stream, so one token is never more
  than one open fetch. No ICY is asked for or passed.

Every request re-checks the token's room grant and the caller's address,
and the internet answer: under ``INTERNET_ACCESS=never`` a request is
refused and a running stream ends. Each connection reads no faster than
:data:`MAX_BYTES_PER_SEC` after a :data:`BURST_BYTES` start, and ends
after :data:`MAX_DURATION_SEC`.

Queue entries (L20, review 2026-11-23): a relay URL sits in the room's
queue for as long as the entry does, which is longer than a token lives (a
spent ``radio`` connection, a ``file`` past its hours, a core restart that
forgot every grant). So each minted token also leaves a RECORD: the room,
the remote URL and the kind, kept core-side (in memory and in an
owner-only file, :func:`_records_path`, keyed by a hash of the token, never
the token). When a token's grant is gone, the player's request for it is
admitted again (:func:`_renew`: a fresh grant on the same token, as if just
minted) only when all of these hold: a record says this core minted it for
that room, the request comes from that room's player's address, and that
room's player has this very entry as its current song and is playing or
paused on it (the player is fetching the entry it was told to play). A
stop still ends the stream at once; it is the next play of the same entry
that renews. The queue checks (domovoi/relay_queue.py) rewrite or remove
what a record can't vouch for, and drop the records of entries a queue no
longer holds.

Local files (SDK 1.21): a plugin's own files, such as the sleep sounds
it renders, reach a room's player the same way, as ``kind="local"``: the
grant holds the absolute path of a file inside the plugin's data folder
(``sdk.playback.relay_file`` checks that before minting) and the core
reads the bytes from disk, with byte ranges, under every rule above but
the remote fetch. So a plugin's media never has to live in the music
library, where it would show up as music. Two rules differ, because a
local file is a queue of things to play rather than one stream: minting
one doesn't end the room's other grants (a story queues its next passage
while the last one plays; at most :data:`MAX_LOCAL_PER_ROOM` per room,
oldest ended first), and a local grant can be first opened any time in
its 6 hours, since a queued entry is opened only when its turn comes (or
just before, when the player reads ahead to play it without a gap).

Stalls (M4, review 2026-11-23): the remote server has
:data:`OPEN_DEADLINE_SEC` to answer with its headers and first bytes, or
the player's request is answered 504 and nothing is held. While a stream
runs, a read that waits longer than :data:`READ_TIMEOUT_SEC` ends it, and
the grant (a stop, a new relay, internet set to No) is looked at every
:data:`CHECK_EVERY_SEC` while a read waits, not only when bytes arrive.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import secrets
import sys
import time
from pathlib import Path
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from domovoi import egress, media_sniff, net_safety
from domovoi.webkit import open_endpoint

log = logging.getLogger(__name__)

KINDS = ("file", "radio")
#: A file on this server (SDK 1.21); not a ``relay_url`` kind.
LOCAL = "local"
_ALL_KINDS = KINDS + (LOCAL,)

#: The core route the player is handed.
ROUTE = "/v1/player-relay/{token}"
_PREFIX = "/v1/player-relay/"

#: How long a new token may wait for the player's first request.
OPEN_WITHIN_SEC = 30.0
#: How long a ``file`` token admits requests (seeks, a resume), from minting.
FILE_TTL_SEC = 6 * 3600.0
#: The longest one relayed connection lasts.
MAX_DURATION_SEC = 24 * 3600.0
#: The start a connection may read at full speed, then the steady ceiling.
BURST_BYTES = 8 * 1024 * 1024
MAX_BYTES_PER_SEC = 512 * 1024
#: The most tokens held at once (one per room; this bounds a plugin that
#: mints for room names that never play).
MAX_GRANTS = 256
CONNECT_TIMEOUT = 10.0
#: The remote server's time to answer: headers and the first bytes (M4).
OPEN_DEADLINE_SEC = 15.0
#: The longest a running stream waits for its next bytes.
READ_TIMEOUT_SEC = 30.0
#: How often a waiting read looks at the grant and the internet answer.
CHECK_EVERY_SEC = 2.0
_CHUNK = 16 * 1024

#: A request carrying any of these came through a proxy, or claims to: the
#: room's player calls the core directly, so it is refused (L24).
_FORWARDING_HEADERS = (
    "forwarded", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "x-real-ip",
    "via", "cf-connecting-ip", "true-client-ip",
)

#: The closest ICY title blocks may be (bytes of audio between them).
ICY_METAINT_MIN = 512

#: Station headers passed to the player for ``radio``.
_ICY_HEADERS = ("icy-metaint", "icy-name", "icy-genre", "icy-description", "icy-br")
_RANGE = re.compile(r"bytes=(\d{1,18})?-(\d{1,18})?")
_CONTENT_RANGE = re.compile(r"bytes (\d{1,18})-(\d{1,18})/(\d{1,18}|\*)")

# Media types. A list of other URLs (a playlist or manifest) is never
# passed, whatever it is spelled as: the type is checked here, and the
# bytes by domovoi.media_sniff (an allowlist of audio and video starts and
# a manifest marker scan, R7-MEDIA-1), since the player's decoder probes
# the bytes whatever the type said.
_PLAYLIST_TYPES = frozenset({
    "application/vnd.apple.mpegurl", "application/x-mpegurl", "application/mpegurl",
    "audio/mpegurl", "audio/x-mpegurl", "audio/scpls", "audio/x-scpls",
    "application/pls+xml", "application/xspf+xml", "application/dash+xml",
    "audio/x-ms-asx", "video/x-ms-asf", "video/vnd.mpeg.dash.mpd",
    "application/smil+xml", "application/smil", "audio/x-ms-wax", "video/x-ms-wvx",
    "application/vnd.ms-sstr+xml",
})
_GENERIC_TYPES = frozenset({"", "application/octet-stream"})
_EXTRA_MEDIA_TYPES = frozenset({"application/ogg"})


class RelayUnavailable(RuntimeError):
    """The room's player can't be reached by a relay URL (no player yet,
    Docker didn't answer). Play nothing, or say so."""


class _Refused(Exception):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


@dataclass
class _Grant:
    room_id: str
    url: str
    kind: str
    route: Any            # domovoi.player_route.PlayerRoute
    open_by: float        # time.monotonic()
    expires_at: float
    opened: bool = False
    ended: bool = False
    #: Bumped by every admitted request: a ``file`` stream ends when a
    #: later request for its token is admitted.
    generation: int = 0
    #: The remote file's start has been looked at and is audio or video
    #: (media_sniff): a later range from the middle may pass unsniffed.
    verified: bool = False


#: token -> grant. At most one per room: a new grant replaces the room's.
_GRANTS: dict[str, _Grant] = {}


# ─── Records: what a queued relay URL stands for (L20) ────────────────────

#: The most live local grants one room holds (oldest end first).
MAX_LOCAL_PER_ROOM = 64

#: The most records kept for one room, and in all (oldest go first).
MAX_RECORDS_PER_ROOM = 72
MAX_RECORDS = 1024


@dataclass(frozen=True)
class Record:
    """What a relay URL this core minted stands for. ``digest`` is a hash
    of the token, never the token."""

    room_id: str
    url: str
    kind: str
    digest: str


#: digest -> record, oldest first.
_RECORDS: dict[str, Record] = {}
_records_loaded = False


def digest_of(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def token_of(player_url: str | None) -> str | None:
    """The token in a relay URL (``.../v1/player-relay/<token>``), else None."""
    if not isinstance(player_url, str) or _PREFIX not in player_url:
        return None
    token = player_url.split(_PREFIX, 1)[1]
    if not token or not all(c.isascii() and (c.isalnum() or c in "-_") for c in token):
        return None
    return token


def _records_path() -> Path:
    base = os.environ.get("DOMOVOI_PLAYER_RELAY_DIR") or str(Path.home() / ".domovoi" / "player_relay")
    return Path(base) / "entries.json"


def _load_records() -> None:
    global _records_loaded
    if _records_loaded:
        return
    _records_loaded = True
    try:
        raw = json.loads(_records_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return
    except Exception as e:  # noqa: BLE001 - a damaged file is a fresh start
        log.warning("player relay: couldn't read the queued-entry records (%s)", type(e).__name__)
        return
    for row in raw if isinstance(raw, list) else []:
        try:
            rec = Record(str(row["room_id"]), str(row["url"]), str(row["kind"]), str(row["digest"]))
        except (KeyError, TypeError):
            continue
        if rec.kind in _ALL_KINDS and rec.room_id and rec.digest:
            _RECORDS[rec.digest] = rec


def _save_records() -> None:
    path = _records_path()
    rows = [dict(room_id=r.room_id, url=r.url, kind=r.kind, digest=r.digest)
            for r in _RECORDS.values()]
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if sys.platform != "win32":
            try:
                os.chmod(path.parent, 0o700)
            except OSError:
                pass
        tmp = path.with_name(path.name + ".tmp")
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(tmp, flags, 0o600), "w", encoding="utf-8") as f:
            json.dump(rows, f)
        os.replace(tmp, path)
    except OSError as e:
        log.warning("player relay: couldn't save the queued-entry records (%s)", type(e).__name__)


def _remember(rec: Record) -> None:
    _load_records()
    _RECORDS.pop(rec.digest, None)
    _RECORDS[rec.digest] = rec
    mine = [d for d, r in _RECORDS.items() if r.room_id == rec.room_id]
    for d in mine[: max(0, len(mine) - MAX_RECORDS_PER_ROOM)]:
        _RECORDS.pop(d, None)
    while len(_RECORDS) > MAX_RECORDS:
        _RECORDS.pop(next(iter(_RECORDS)))
    _save_records()


def record_for(player_url: str | None) -> Record | None:
    """The record of a relay URL this core minted (any room), else None."""
    token = token_of(player_url)
    if token is None:
        return None
    _load_records()
    return _RECORDS.get(digest_of(token))


def is_relay_url(uri: str | None) -> bool:
    """A relay URL this core minted: its token is a live grant or has a
    record. A look-alike path on some other server is not."""
    token = token_of(uri)
    return token is not None and (token in _GRANTS or record_for(uri) is not None)


def forget_records(room_id: str, *, keep: set[str]) -> int:
    """Drop ``room_id``'s records whose digest is not in ``keep`` (the
    entries its queue still holds). Returns how many went."""
    _load_records()
    gone = [d for d, r in _RECORDS.items() if r.room_id == room_id and d not in keep]
    for d in gone:
        _RECORDS.pop(d, None)
    if gone:
        _save_records()
    return len(gone)


_TOKEN_IN_TEXT = re.compile(r"(/v1/player-relay/)([A-Za-z0-9_\-]+)")


def redact(text: Any) -> Any:
    """``text`` with every relay token replaced by a non-secret stand-in
    (``~`` and a hash of the token), for an open read (L23, review
    2026-11-23): the same entry reads the same everywhere, so two reads
    still compare equal, and the token itself is never shown. Anything
    but a string is returned as it is."""
    if not isinstance(text, str) or _PREFIX not in text:
        return text
    return _TOKEN_IN_TEXT.sub(lambda m: m.group(1) + "~" + digest_of(m.group(2))[:16], text)


def url_hash(url: str | None) -> str:
    """A short, non-reversible label for a URL in a log line (never the URL)."""
    return "url#" + hashlib.sha256(str(url or "").encode("utf-8")).hexdigest()[:12]


def _clock() -> float:
    return time.monotonic()


def _end(token: str) -> None:
    grant = _GRANTS.pop(token, None)
    if grant is not None:
        grant.ended = True


def revoke_room(room_id: str) -> None:
    """End ``room_id``'s token, and any stream it is serving."""
    for token in [t for t, g in _GRANTS.items() if g.room_id == room_id]:
        _end(token)


def _prune(now: float) -> None:
    for token, g in list(_GRANTS.items()):
        if (not g.opened and now > g.open_by) or now > g.expires_at:
            _end(token)
    while len(_GRANTS) >= MAX_GRANTS:
        _end(next(iter(_GRANTS)))


def mint(room_id: str, url: str, route: Any, *, kind: str = "file") -> str:
    """A relay URL that plays ``url`` to ``room_id``'s player, which reaches
    the core by ``route`` (``player_route``). Replaces (and ends) the room's
    previous one. ``ValueError`` for an unknown ``kind``, an empty room, a
    URL that isn't http(s), or for ``kind="local"`` a ``url`` that isn't
    the absolute path of an existing file (the caller has already checked
    where it lives)."""
    if kind not in _ALL_KINDS:
        raise ValueError(f"relay kind must be one of {_ALL_KINDS}, not {kind!r}")
    room_id = (room_id or "").strip()
    if not room_id:
        raise ValueError("relay needs a room")
    if kind == LOCAL:
        path = Path(str(url or ""))
        if not path.is_absolute() or not path.is_file():
            raise ValueError("a local relay needs the absolute path of a file")
    else:
        parts = urlsplit(str(url or ""))
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("relay URL must be an http(s) URL with a host")
    if kind == LOCAL:
        _make_room_for_local(room_id)
    else:
        revoke_room(room_id)
    now = _clock()
    _prune(now)
    token = secrets.token_urlsafe(32)
    _grant(token, room_id, str(url), kind, route, now)
    _remember(Record(room_id=room_id, url=str(url), kind=kind, digest=digest_of(token)))
    return route.url(_PREFIX + token)


def _make_room_for_local(room_id: str) -> None:
    """Before a local mint: end the room's remote grant (the room is
    playing something else now) and its oldest local ones past the cap."""
    mine = [t for t, g in _GRANTS.items() if g.room_id == room_id]
    for token in mine:
        if _GRANTS[token].kind != LOCAL:
            _end(token)
    local = [t for t in mine if t in _GRANTS]
    for token in local[: max(0, len(local) - MAX_LOCAL_PER_ROOM + 1)]:
        _end(token)


def _grant(token: str, room_id: str, url: str, kind: str, route: Any, now: float) -> _Grant:
    ttl = FILE_TTL_SEC if kind in ("file", LOCAL) else MAX_DURATION_SEC
    grant = _Grant(
        room_id=room_id, url=url, kind=kind, route=route,
        open_by=now + (ttl if kind == LOCAL else OPEN_WITHIN_SEC),
        expires_at=now + ttl,
    )
    _GRANTS[token] = grant
    return grant


def target_for(player_url: str | None) -> str | None:
    """The remote URL a relay URL handed to a player stands for: its live
    grant's, else its record's (a queued entry that renews when it plays);
    None for any other URL."""
    token = token_of(player_url)
    if token is None:
        return None
    grant = _GRANTS.get(token)
    if grant is not None and not grant.ended:
        return grant.url
    rec = record_for(player_url)
    return rec.url if rec is not None else None


async def _route_for(room_id: str) -> Any:
    from domovoi.player_route import player_route

    return await player_route(room_id, own=True)


async def _plays_entry(room_id: str, token: str) -> bool:
    """Whether ``room_id``'s own player has the relay entry for ``token`` as
    its current song and is playing or paused on it."""
    from domovoi.clients.mpd import own_player

    client = own_player(room_id)
    if client is None:
        return False
    try:
        song = await client.current_song()
        state = await client.state()
    except Exception as e:  # noqa: BLE001 - can't tell: no renewal
        log.debug("player relay: room %s's player didn't say what it plays: %s", room_id, e)
        return False
    return state in ("play", "pause") and token_of(str((song or {}).get("file") or "")) == token


async def _renew(token: str, caller: str | None) -> _Grant | None:
    """A fresh grant for a queued entry whose own has gone (module
    docstring, "Queue entries"); None when anything doesn't hold."""
    _load_records()
    rec = _RECORDS.get(digest_of(token))
    if rec is None:
        return None
    route = await _route_for(rec.room_id)
    if route is None or not route.admits(caller):
        return None
    if not await _plays_entry(rec.room_id, token):
        return None
    if rec.kind == LOCAL:
        _make_room_for_local(rec.room_id)
    else:
        revoke_room(rec.room_id)
    now = _clock()
    _prune(now)
    _grant(token, rec.room_id, rec.url, rec.kind, route, now)
    log.info("player relay: room %s's queued entry renewed as it plays", rec.room_id)
    return _admit(token, caller)


def _admit(token: str, caller: str | None) -> _Grant | None:
    """The grant for ``token`` when this request may use it; None otherwise.
    A request from any address but the room's player's changes nothing
    (L23); a ``radio`` token is spent by the player's first request."""
    grant = _GRANTS.get(token)
    if grant is None or grant.ended:
        return None
    if not grant.route.admits(caller):
        log.warning(
            "player relay: room %s's token presented from another address; refused",
            grant.room_id,
        )
        return None
    now = _clock()
    if grant.kind == "radio":
        if grant.opened:
            return None
        grant.opened = True
        if now > grant.open_by:
            _end(token)
            return None
    elif (not grant.opened and now > grant.open_by) or now > grant.expires_at:
        _end(token)
        return None
    grant.opened = True
    grant.generation += 1
    return grant


# ─── The upstream fetch ───────────────────────────────────────────────────


def _base(declared: str | None) -> str:
    return (declared or "").split(";", 1)[0].strip().lower()


def _is_token(minor: str) -> bool:
    return bool(minor) and all(c.isascii() and (c.isalnum() or c in "+-.") for c in minor)


def media_type(declared: str | None, kind: str) -> str | None:
    """The type to serve for an upstream that declared ``declared``, or None
    when it is not something to play: ``audio/*`` for both kinds, also
    ``video/*`` for a file (a player plays the sound of one); never a
    playlist. A missing or generic type is ``audio/mpeg`` for radio (a
    player probes it) and ``application/octet-stream`` for a file."""
    base = _base(declared)
    if base in _GENERIC_TYPES:
        return "audio/mpeg" if kind == "radio" else "application/octet-stream"
    if base in _PLAYLIST_TYPES:
        return None
    if base in _EXTRA_MEDIA_TYPES:
        return base
    major, _, minor = base.partition("/")
    allowed = ("audio",) if kind == "radio" else ("audio", "video")
    if major in allowed and _is_token(minor):
        return base
    return None


def looks_like_playlist(head: bytes) -> bool:
    """A playlist, manifest, XML or HTML body (media_sniff's marker scan)."""
    return media_sniff.manifest_marker(head) is not None


def _range_start(wanted: str | None) -> int | None:
    """Where a plain range sent on starts (``bytes=-N`` counts as not at 0);
    None for no range."""
    if wanted is None:
        return None
    first = wanted[len("bytes="):].partition("-")[0]
    return int(first) if first else -1


def _starts_at_zero(resp: Any) -> bool:
    """Whether a remote answer's body is the file's own start: a 200, or a
    206 whose range begins at byte 0."""
    if resp.status_code != 206:
        return True
    m = _CONTENT_RANGE.fullmatch(_clean(resp.headers.get("content-range")))
    return m is not None and int(m.group(1)) == 0


def _range_header(value: str | None) -> str | None:
    """One plain byte range (``bytes=N-``, ``bytes=N-M``, ``bytes=-N``) as
    sent on, or None (anything else is ignored: the whole file is served)."""
    m = _RANGE.fullmatch((value or "").strip())
    if m is None or (m.group(1) is None and m.group(2) is None):
        return None
    if m.group(1) is not None and m.group(2) is not None and int(m.group(1)) > int(m.group(2)):
        return None
    return f"bytes={m.group(1) or ''}-{m.group(2) or ''}"


def _shown_type(declared: str | None) -> str:
    base = _base(declared)[:60]
    if base and all(c.isascii() and (c.isalnum() or c in "+-./") for c in base):
        return base
    return "(unrecognised)"


@dataclass
class _Upstream:
    client: Any
    response: Any
    media_type: str = ""
    head: bytes = b""
    #: The body is the file's start and its bytes were sniffed as media.
    sniffed: bool = False
    _chunks: Any = None
    _closed: bool = False

    def _iterator(self) -> Any:
        # Raw bytes as sent, never decoded (H2): open_raw_stream refused any
        # Content-Encoding, and iter_raw checks it again.
        if self._chunks is None:
            self._chunks = net_safety.iter_raw(self.response, chunk_size=_CHUNK)
        return self._chunks

    def header(self, name: str) -> str | None:
        return self.response.headers.get(name)

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            await self.response.aclose()
        finally:
            await self.client.aclose()


async def _open(url: str, headers: dict[str, str], kind: str, ranged: bool) -> _Upstream:
    """The remote answer, checked, with its first bytes read: within
    :data:`OPEN_DEADLINE_SEC` or a 504 (M4)."""
    try:
        return await asyncio.wait_for(_open_now(url, headers, kind, ranged), OPEN_DEADLINE_SEC)
    except asyncio.TimeoutError as e:
        raise _Refused(504, "upstream didn't answer in time") from e


async def _read_head(up: _Upstream, chunks: Any, metaint: int) -> bool:
    """Read the body's first bytes into ``up.head``: enough for
    media_sniff to decide (the audio after ICY title blocks, when the
    stream carries them). True when the body ended within them."""
    while True:
        audio = media_sniff.deinterleave_icy(up.head, metaint) if metaint else up.head
        if len(audio) >= media_sniff.wanted_bytes(audio) or len(up.head) >= 2 * media_sniff.MAX_HEAD:
            return False
        try:
            up.head += await chunks.__anext__()
        except StopAsyncIteration:
            return True
        except net_safety.UnsupportedContentEncoding as e:
            raise _Refused(502, "upstream sent compressed content, which is never relayed") from e


def _sniff(up: _Upstream, kind: str, metaint: int) -> None:
    """Refuse (502) a body whose start is not audio (or, for a file, video):
    a playlist, a manifest, a web page, anything else (R7-MEDIA-1)."""
    audio = media_sniff.deinterleave_icy(up.head, metaint) if metaint else up.head
    if media_sniff.manifest_marker(audio) is not None:
        raise _Refused(502, "upstream is a playlist, not media")
    if media_sniff.classify(audio, video=kind != "radio") is None:
        raise _Refused(502, "upstream is not audio this server recognises")
    up.sniffed = True


async def _open_now(url: str, headers: dict[str, str], kind: str, ranged: bool) -> _Upstream:
    import httpx

    client = httpx.AsyncClient(timeout=httpx.Timeout(CONNECT_TIMEOUT, read=READ_TIMEOUT_SEC))
    try:
        resp = await net_safety.open_raw_stream(client, url, headers=headers)
    except net_safety.UnsupportedContentEncoding as e:
        await client.aclose()
        raise _Refused(502, "upstream sent compressed content, which is never relayed") from e
    except net_safety.OutboundFetchError as e:
        await client.aclose()
        raise _Refused(409, str(e)) from e
    except Exception as e:
        await client.aclose()
        raise _Refused(502, f"upstream unreachable: {type(e).__name__}") from e
    except BaseException:
        await client.aclose()  # cancelled at the deadline
        raise
    up = _Upstream(client=client, response=resp)
    try:
        if resp.status_code == 416 and ranged:
            raise _Refused(416, "range not satisfiable")
        if resp.status_code >= 400 or resp.status_code in (204, 205):
            raise _Refused(502, f"upstream returned {resp.status_code}")
        if resp.status_code == 206 and not ranged:
            raise _Refused(502, "upstream sent a range nobody asked for")
        declared = resp.headers.get("content-type")
        served = media_type(declared, kind)
        if served is None:
            raise _Refused(502, f"upstream is not playable media (content type {_shown_type(declared)})")
        up.media_type = served
        chunks = up._iterator()
        if _starts_at_zero(resp):
            # The body's own start: what the player's decoder will probe.
            metaint = 0
            if kind == "radio" and headers.get("Icy-MetaData") == "1":
                value = _clean(resp.headers.get("icy-metaint"))
                metaint = int(value) if value.isdigit() and 0 < len(value) < 7 else 0
                if 0 < metaint < ICY_METAINT_MIN:
                    # Stations send 8192 or 16000; a tiny spacing only makes
                    # the sniff redo its work after every chunk.
                    raise _Refused(502, "upstream's title blocks come too close together")
            await _read_head(up, chunks, metaint)
            _sniff(up, kind, metaint)
        else:
            # The middle of a file whose start serve() has sniffed already.
            while not up.head:
                try:
                    up.head = (await chunks.__anext__())[:_CHUNK]
                except StopAsyncIteration:
                    break
                except net_safety.UnsupportedContentEncoding as e:
                    raise _Refused(502, "upstream sent compressed content, which is never relayed") from e
    except BaseException:
        await up.aclose()
        raise
    return up


def _clean(value: str | None) -> str:
    return "".join(c for c in (value or "") if c.isascii() and c.isprintable())[:200]


def _icy_headers(up: _Upstream, asked: bool) -> dict[str, str]:
    out: dict[str, str] = {}
    for name in _ICY_HEADERS:
        if name == "icy-metaint" and not asked:
            continue
        value = _clean(up.header(name))
        if name == "icy-metaint" and not value.isdigit():
            continue
        if value:
            out[name] = value
    return out


def _file_headers(up: _Upstream) -> dict[str, str]:
    out: dict[str, str] = {}
    length = _clean(up.header("content-length"))
    if length.isdigit():
        out["content-length"] = length
    if up.response.status_code == 206:
        cr = _clean(up.header("content-range"))
        if _CONTENT_RANGE.fullmatch(cr):
            out["content-range"] = cr
    if _clean(up.header("accept-ranges")).lower() == "bytes":
        out["accept-ranges"] = "bytes"
    return out


async def serve(token: str, request: Any) -> StreamingResponse:
    """The player's request for ``token``: 404 for a token that isn't good
    (unknown, spent, late, expired, another caller), 409 for a remote URL
    the server won't fetch or internet set to No, 416 for a range the
    remote server can't satisfy, 502 for one that can't be relayed, else
    the bytes."""
    caller = request.client.host if request.client else None
    if any(request.headers.get(h) is not None for h in _FORWARDING_HEADERS):
        log.warning("player relay: a request with a forwarding header; refused")
        raise HTTPException(status_code=404, detail="not found")
    grant = _admit(token, caller)
    if grant is None:
        grant = await _renew(token, caller)
    if grant is None:
        raise HTTPException(status_code=404, detail="not found")
    if grant.kind == LOCAL:
        return _serve_local(grant, request)
    if egress.check_destination(grant.url) is not None:
        egress.log_refusal(f"player relay {url_hash(grant.url)}")
        raise egress.http_exception("a room's stream")
    # Identity: the bytes (and any ICY title blocks counted through them)
    # pass exactly as the remote server sent them.
    headers = {"Accept-Encoding": "identity"}
    agent = request.headers.get("user-agent")
    if agent:
        headers["User-Agent"] = _clean(agent)
    asked = False
    ranged = False
    if grant.kind == "radio":
        asked = (request.headers.get("icy-metadata") or "").strip() == "1"
        headers["Icy-MetaData"] = "1" if asked else "0"
    else:
        wanted = _range_header(request.headers.get("range"))
        if wanted is not None:
            headers["Range"] = wanted
            ranged = True
    try:
        if ranged and _range_start(headers.get("Range")) != 0 and not grant.verified:
            # A range from the middle of a file whose start this grant has
            # not looked at: look at the start first (R7-MEDIA-1).
            probe = await _open(grant.url, {**headers, "Range": "bytes=0-"}, grant.kind, True)
            await probe.aclose()
            if not probe.sniffed:
                raise _Refused(502, "upstream is not audio this server recognises")
            grant.verified = True
        up = await _open(grant.url, headers, grant.kind, ranged)
        if up.sniffed:
            grant.verified = True
        elif not grant.verified:
            await up.aclose()
            raise _Refused(502, "upstream is not audio this server recognises")
    except _Refused as e:
        log.warning("player relay: room %s: %s", grant.room_id, e.detail)
        raise HTTPException(status_code=e.status, detail=e.detail) from e

    mine = grant.generation

    def _still_good() -> bool:
        if grant.ended or grant.generation != mine:
            return False
        if egress.check_destination(grant.url) is not None:
            egress.log_refusal(f"player relay {url_hash(grant.url)}")
            return False
        return True

    async def _gen():
        began = _clock()
        sent = 0
        chunks = up._iterator()
        first = up.head
        try:
            while True:
                if first:
                    chunk, first = first[:_CHUNK], first[_CHUNK:]
                else:
                    chunk = await _next_chunk(chunks, _still_good)
                    if chunk is None:
                        break
                    chunk = chunk[:_CHUNK]
                if not _still_good():
                    break
                elapsed = _clock() - began
                if elapsed > MAX_DURATION_SEC:
                    log.info("player relay: room %s reached its time limit", grant.room_id)
                    break
                sent += len(chunk)
                ahead = (sent - BURST_BYTES) / MAX_BYTES_PER_SEC - elapsed
                if ahead > 0:
                    await asyncio.sleep(ahead)
                yield chunk
        finally:
            if grant.kind == "radio":
                grant.ended = True
            await up.aclose()

    extra = _icy_headers(up, asked) if grant.kind == "radio" else _file_headers(up)
    try:
        return StreamingResponse(
            _gen(), status_code=up.response.status_code if ranged else 200,
            media_type=up.media_type,
            headers={"Cache-Control": "no-store", **extra},
        )
    except Exception:
        await up.aclose()
        raise


#: What a local file may be served as, by extension (anything else: 415).
_LOCAL_TYPES = {
    ".ogg": "audio/ogg", ".oga": "audio/ogg", ".opus": "audio/ogg",
    ".mp3": "audio/mpeg", ".flac": "audio/flac", ".wav": "audio/wav",
    ".m4a": "audio/mp4", ".aac": "audio/aac",
}


def _local_range(value: str | None, size: int) -> tuple[int, int] | None:
    """The inclusive byte span a ``Range`` header asks of a ``size``-byte
    file: None for no (or an unusable) range, which serves it whole.
    ``_Refused(416)`` for one that starts past the end."""
    wanted = _range_header(value)
    if wanted is None:
        return None
    first, _, last = wanted[len("bytes="):].partition("-")
    if not first:                                   # bytes=-N: the last N
        n = int(last)
        if n == 0:
            raise _Refused(416, "range not satisfiable")
        return max(size - n, 0), size - 1
    start = int(first)
    if start >= size:
        raise _Refused(416, "range not satisfiable")
    end = min(int(last), size - 1) if last else size - 1
    return start, end


def _serve_local(grant: _Grant, request: Any) -> StreamingResponse:
    """A local grant's file from disk: one plain byte range or the whole
    file, at the same pace and under the same grant checks as a remote
    file."""
    path = Path(grant.url)
    served = _LOCAL_TYPES.get(path.suffix.lower())
    try:
        size = path.stat().st_size if path.is_file() else -1
    except OSError:
        size = -1
    if size < 0:
        log.warning("player relay: room %s's file is gone", grant.room_id)
        raise HTTPException(status_code=404, detail="not found")
    if served is None:
        raise HTTPException(status_code=415, detail="not a playable audio file")
    if size and media_sniff.check_file(path) is None:
        # Named like audio but not audio by its bytes (a manifest saved as
        # .m4a reaches the same decoder: R7-MEDIA-1).
        log.warning("player relay: room %s's file is not audio by its bytes", grant.room_id)
        raise HTTPException(status_code=415, detail="not a playable audio file")
    try:
        span = _local_range(request.headers.get("range"), size)
    except _Refused as e:
        raise HTTPException(status_code=e.status, detail=e.detail,
                            headers={"content-range": f"bytes */{size}"}) from e
    start, end = span if span is not None else (0, size - 1)
    mine = grant.generation

    def _still_good() -> bool:
        return not grant.ended and grant.generation == mine

    async def _gen():
        began = _clock()
        sent = 0
        left = end - start + 1
        f = await asyncio.to_thread(open, path, "rb")
        try:
            await asyncio.to_thread(f.seek, start)
            while left > 0 and _still_good():
                chunk = await asyncio.to_thread(f.read, min(_CHUNK, left))
                if not chunk:
                    break
                left -= len(chunk)
                elapsed = _clock() - began
                if elapsed > MAX_DURATION_SEC:
                    log.info("player relay: room %s reached its time limit", grant.room_id)
                    break
                sent += len(chunk)
                ahead = (sent - BURST_BYTES) / MAX_BYTES_PER_SEC - elapsed
                if ahead > 0:
                    await asyncio.sleep(ahead)
                yield chunk
        finally:
            await asyncio.to_thread(f.close)

    headers = {
        "Cache-Control": "no-store",
        "accept-ranges": "bytes",
        "content-length": str(max(end - start + 1, 0)),
    }
    if span is not None:
        headers["content-range"] = f"bytes {start}-{end}/{size}"
    return StreamingResponse(
        _gen() if size else iter(()), status_code=206 if span is not None else 200,
        media_type=served, headers=headers,
    )


async def _next_chunk(chunks: Any, still_good: Any) -> bytes | None:
    """The stream's next chunk, or None when it ended, the grant went
    (looked at every :data:`CHECK_EVERY_SEC` while the read waits), or the
    read waited :data:`READ_TIMEOUT_SEC` (M4)."""
    task = asyncio.ensure_future(chunks.__anext__())
    waited = 0.0
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=CHECK_EVERY_SEC)
            if done:
                try:
                    return task.result()
                except StopAsyncIteration:
                    return None
                except Exception as e:  # noqa: BLE001 - a broken or refused read ends the stream
                    log.info("player relay: the stream ended (%s)", type(e).__name__)
                    return None
            waited += CHECK_EVERY_SEC
            if waited >= READ_TIMEOUT_SEC or not still_good():
                return None
    finally:
        if not task.done():
            task.cancel()
            try:
                await task
            except BaseException:  # noqa: BLE001 - only waiting for the cancel
                pass


router = APIRouter()


@router.get(ROUTE)
@open_endpoint
async def player_relay_stream(token: str, request: Request):
    """A room's music player fetching a remote stream or file through the
    core. No credential: the player has none. The token in the path is the
    credential; it is answered only to the address that room's player
    calls from, and only ever fetches the URL it was minted for. Anything
    else is a 404."""
    return await serve(token, request)


def reset_for_tests() -> None:
    """Forget every grant and record (in memory; the file is left)."""
    global _records_loaded
    _GRANTS.clear()
    _RECORDS.clear()
    _records_loaded = True
