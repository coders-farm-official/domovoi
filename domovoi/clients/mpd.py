"""MPD (Music Player Daemon) client.

Thin async wrapper around Domovoi's own MPD protocol client
(`domovoi/clients/mpd_protocol.py`, which replaced python-mpd2, LGPL, in
2026-10). One connection per command keeps state simple (MPD is local,
per-command handshake is ~1 ms).
A future revision may add a persistent idle-listening connection for play-state change
notifications.
"""

from __future__ import annotations

import asyncio
import logging
import re
from contextlib import asynccontextmanager, suppress
from typing import Any, AsyncIterator, Callable, Protocol
from urllib.parse import urlsplit

from domovoi import egress, lan_address
from domovoi.config import settings
from domovoi.models import is_phone_room

log = logging.getLogger(__name__)


def refuses_stream_url(url: str) -> bool:
    """True when ``url`` must not be queued in a room's MPD: the answer is
    ``never`` and its host is not on this network. MPD fetches a queued
    stream itself, out of sight of every in-process gate, so the check has
    to happen before ``add``. The SDK's ``playback.play_url`` refuses first
    with a spoken reply; this is the backstop for direct callers.

    Under every answer, an internet URL that is not a relay URL the core
    minted is refused too (L20, domovoi/relay_queue.py); a relay URL is
    judged by the remote URL it stands for."""
    from domovoi import player_relay
    from domovoi.relay_queue import refuses_queue_uri

    if refuses_queue_uri(url):
        return True
    target = player_relay.target_for(url) or url
    if egress.check_destination(target) is None:
        return False
    egress.log_refusal(f"music stream {player_relay.url_hash(target)}")
    return True


class MPDClient(Protocol):
    async def play_search(self, query: dict[str, str]) -> dict[str, Any] | None: ...
    # Read-only: search and return the first match WITHOUT touching the queue
    # or playback (for "do I have X?" / "find X" library metadata lookups).
    async def search_only(self, query: dict[str, str]) -> dict[str, Any] | None: ...
    async def play_filename(self, *substrings: str) -> dict[str, Any] | None: ...
    async def play_url(self, url: str, *, title: str | None = None, artist: str | None = None) -> bool: ...
    # `prepare_*` variants mirror `play_*` but leave MPD paused on the
    # queued track instead of starting playback. The streaming layer
    # calls `resume()` once the satellite signals (`music_ready`) that
    # its mpg123 subprocess has connected and primed its buffer with
    # silence frames — eliminates the first-second stutter you'd
    # otherwise hear when mpg123 joins a real-time MP3 stream mid-song.
    async def prepare_search(self, query: dict[str, str]) -> dict[str, Any] | None: ...
    async def prepare_filename(self, *substrings: str) -> dict[str, Any] | None: ...
    async def prepare_url(self, url: str, *, title: str | None = None, artist: str | None = None) -> bool: ...
    # Load an ordered list of library tracks into the queue at once (browser
    # "cast this queue to a room" hand-off). Each spec is a dict with any of
    # ``title`` / ``artist`` / ``file_path``; the client resolves each to a
    # file the same three-stage way the single-track paths do (tag search →
    # filename substring → basename). Returns the songs it actually queued,
    # in order. Leaves MPD paused on the first track like the other
    # ``prepare_*`` variants so the streaming layer's music_ready handshake
    # applies unchanged. ``start_sec`` > 0 leaves it paused that far into
    # the first track instead (a phone or browser handing over mid-song),
    # but only when the first spec resolved: a skipped first spec means the
    # position belongs to a song that is not there.
    async def prepare_tracks(
        self, specs: list[dict[str, str]], *, start_sec: float = 0.0
    ) -> list[dict[str, Any]]: ...
    # Load library files into the queue BY THEIR EXACT MPD PATH (relative
    # URIs, e.g. "Artist/Album/01 Song.mp3"), in order: what the spoken-name
    # resolver plays once it knows which rows it means — no tag search that
    # could land on another song. A path MPD refuses (not in its database,
    # a stale file) is skipped. Leaves MPD paused on the first queued song
    # like every ``prepare_*``; ``start_sec`` as in ``prepare_tracks``.
    # ``start_index`` leaves it paused on that one of ``uris`` instead of the
    # first (a per-chapter audiobook resumed in its fifth file), ``start_sec``
    # into it; a refused start URI starts the next one that was queued (the
    # last one, when none after it was), from its top. Returns the queued
    # entries as ``playlistinfo`` reports them
    # (each with ``file``, ``id`` and ``pos``); empty when nothing could be
    # queued.
    async def prepare_files(
        self, uris: list[str], *, start_sec: float = 0.0, start_index: int = 0
    ) -> list[dict[str, Any]]: ...
    # ── Queue editing (the dashboard/app room-queue surface) ──────────────
    # These operate on the EXISTING queue rather than replacing it, which is
    # what separates them from every `play_*`/`prepare_*` method above (all
    # of which clear first). Entries are addressed by MPD **songid**, not
    # position: a songid is stable for the life of a queue entry, so a
    # concurrent move or insert can't turn "remove item 3" into "remove the
    # wrong song". Every dict carries at least ``id`` and ``pos``.
    async def queue_list(self) -> list[dict[str, Any]]: ...
    # Append without clearing; returns the songs actually queued, each with
    # the ``id`` MPD assigned. ``position``: insert there instead, in order
    # (``addid uri pos``) — "play next" / "add before Up next's picks".
    async def queue_add_tracks(
        self, specs: list[dict[str, str]], *, position: int | None = None
    ) -> list[dict[str, Any]]: ...
    # Library files by their EXACT MPD path (no search), appended or inserted
    # at ``position``: one answer per URI, ``{file, id}`` or None for a path
    # MPD refused. What Up next's room refill appends (domovoi/up_next/rooms.py).
    async def queue_add_files(
        self, uris: list[str], *, position: int | None = None
    ) -> list[dict[str, Any] | None]: ...
    # Play one queue entry by songid (``playid``): the queue's "play this
    # one" jump. ``paused`` leaves it paused there (a stopped room, whose
    # stream handshake then resumes it). False when the songid is gone.
    async def play_id(self, song_id: int, *, paused: bool = False) -> bool: ...
    # Returns the songids actually removed (a stale id is skipped, not fatal).
    async def queue_remove(self, song_ids: list[int]) -> list[int]: ...
    async def queue_move(self, song_id: int, to_position: int) -> bool: ...
    async def queue_clear(self) -> None: ...
    # Start a STOPPED daemon's existing queue from its first song, paused
    # on it — the state every `prepare_*` leaves, so the music_ready
    # handshake applies. `resume()` (`pause 0`) does nothing on a stopped
    # MPD. False when the queue is empty.
    async def start_paused(self) -> bool: ...
    async def pause(self) -> None: ...
    async def resume(self) -> None: ...
    async def stop(self) -> None: ...
    async def next(self) -> None: ...
    async def previous(self) -> None: ...
    async def current_song(self) -> dict[str, Any] | None: ...
    async def state(self) -> str: ...
    async def playback_status(self, url: str) -> dict[str, Any]: ...
    async def clear_error(self) -> None: ...
    async def set_volume(self, level: int) -> None: ...
    async def get_volume(self) -> int | None: ...
    async def update_library(self) -> None: ...
    # `update <uri>` for each folder or file ("" = the whole library): MPD
    # reads just those. See domovoi.mpd_library_sync.
    async def update_paths(self, uris: list[str]) -> None: ...
    async def seek_cur(self, delta_sec: float) -> None: ...
    async def seek_to(self, position_sec: float) -> None: ...
    async def elapsed_sec(self) -> float | None: ...
    # One status read for the listen logger: state, the current song's
    # songid, file, elapsed and length (workers/listen_logger.py), and its
    # place in the queue and the queue's length (Up next's extender).
    async def playback_snapshot(self) -> dict[str, Any]: ...
    # Open the http stream output of a PAUSED daemon without playing
    # anything: `pause 0` then `pause 1`. Returns the state MPD was in
    # (only "pause" is touched). See `ensure_stream_serving`.
    async def prime_stream_output(self) -> str: ...


def _tell_playout(room_id: str | None, action: str) -> None:
    """A player's pause, resume, stop or song change, for the rooms that
    play its stream on the synced playout (domovoi/room_sound.py): they
    follow at one timed moment on every speaker. Never raises."""
    if not room_id:
        return
    try:
        from domovoi import room_sound

        room_sound.music_transport(room_id, action)
    except Exception as e:  # noqa: BLE001 — the player's command already ran
        log.debug("room playout: %s for %s not applied: %s", action, room_id, e)


class MPDStubClient:
    """In-memory fake for tests and USE_STUBS mode."""

    #: The room whose daemon this stands in for (set by ``own_mpd_client``),
    #: for the playout's transport hook as on the real client.
    room_id: str | None = None

    def __init__(self) -> None:
        self._state = "stop"
        self._song: dict[str, Any] | None = None
        self._volume = 50
        # Queue model: entries carry a monotonically-increasing ``id`` that is
        # never reused, exactly like MPD's songid. ``pos`` is derived from list
        # order on read, so a move can't leave the two inconsistent.
        self._queue: list[dict[str, Any]] = []
        self._next_song_id = 1
        # Every `update` asked of this daemon, in order ("" = the whole library).
        self.updated_paths: list[str] = []
        # Bumped by every call that REPLACES the queue (Up next ends a room's
        # session whose queue something else replaced; up_next/rooms.py).
        self.queue_generation = 0
        # Bumped by next / previous / stop / play_id: a person moving on
        # (domovoi/stream_watchdog.py).
        self.person_moves = 0
        # A test's failing stream (``fail_stream``).
        self._failure: tuple[str, int] | None = None
        self._polls = 0
        self.error: str | None = None
        # How long "the daemon" has run, as MPD's ``stats`` says; None: not
        # reported. A test that lowers it plays a restart
        # (domovoi/player_restarts.py).
        self.uptime: float | None = None

    def _assign_ids(self, songs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for song in songs:
            entry = dict(song)
            entry["id"] = self._next_song_id
            self._next_song_id += 1
            out.append(entry)
        return out

    async def play_search(self, query: dict[str, str]) -> dict[str, Any] | None:
        # Fake match from the first query value.
        self.queue_generation += 1
        title = next(iter(query.values()), "unknown")
        # Like MPD: a play replaces the queue with the one song.
        self._song = self._assign_ids([{"file": f"stub/{title}.mp3", "title": title, "artist": "Stub Artist"}])[0]
        self._queue = [self._song]
        self._state = "play"
        # The search hit, as MPD's search answers it (no queue id).
        return {k: v for k, v in self._song.items() if k != "id"}

    async def search_only(self, query: dict[str, str]) -> dict[str, Any] | None:
        # Read-only: return a hit WITHOUT mutating playback state.
        title = next(iter(query.values()), "unknown")
        return {"file": f"stub/{title}.mp3", "title": title, "artist": "Stub Artist"}

    async def play_filename(self, *substrings: str) -> dict[str, Any] | None:
        if not substrings:
            return None
        joined = " ".join(substrings)
        self.queue_generation += 1
        self._song = self._assign_ids([{"file": f"stub/{joined}.mp3"}])[0]
        self._queue = [self._song]
        self._state = "play"
        # The search hit, as MPD's search answers it (no queue id).
        return {k: v for k, v in self._song.items() if k != "id"}

    async def play_url(self, url: str, *, title: str | None = None, artist: str | None = None) -> bool:
        if refuses_stream_url(url):
            return False
        self.queue_generation += 1
        self._song = self._assign_ids([{"file": url, "title": title or "stream", "artist": artist or ""}])[0]
        self._queue = [self._song]
        self._state = "play"
        self._polls = 0
        self.error = None
        return True

    def fail_stream(self, kind: str, *, after: int = 0) -> None:
        """Test knob: the next streams fail the way a real one does.
        ``"relay"``: the fetch is refused, so MPD stops with an error.
        ``"decoder"``: MPD says "play" at 0 s for ``after`` looks, then
        stops with an error. ``"stall"``: "play", never moving.
        ``"slow"``: at 0 s for ``after`` looks, then it plays."""
        self._failure = (kind, after)

    async def playback_status(self, url: str) -> dict[str, Any]:
        elapsed: float | None = None
        if self._state == "play" and self._song is not None:
            kind, after = self._failure or ("", 0)
            if kind == "relay" or (kind == "decoder" and self._polls >= after):
                self._state = "stop"
                self.error = "Failed to open the stream"
            else:
                self._polls += 1
                stuck = kind in ("stall", "decoder") or (kind == "slow" and self._polls <= after)
                elapsed = 0.0 if stuck else float(self._polls)
        song = self._song or {}
        return {
            "state": self._state,
            "elapsed": elapsed,
            "error": self.error,
            "file": song.get("file"),
            "queued": any(e.get("file") == url for e in self._queue),
        }

    async def clear_error(self) -> None:
        self.error = None

    async def prepare_search(self, query: dict[str, str]) -> dict[str, Any] | None:
        song = await self.play_search(query)
        if song is not None:
            self._state = "pause"
        return song

    async def prepare_filename(self, *substrings: str) -> dict[str, Any] | None:
        song = await self.play_filename(*substrings)
        if song is not None:
            self._state = "pause"
        return song

    async def prepare_url(self, url: str, *, title: str | None = None, artist: str | None = None) -> bool:
        ok = await self.play_url(url, title=title, artist=artist)
        if ok:
            self._state = "pause"
        return ok

    def _songs_for(self, specs: list[dict[str, str]]) -> list[dict[str, Any]]:
        # A spec whose file is inside the music folder resolves to its MPD
        # path, as the real client's search finds it; anything else gets a
        # made-up one.
        from domovoi.handlers.shared.library_match import mpd_file_for_library_path

        out = []
        for spec in specs:
            uri = mpd_file_for_library_path(spec.get("file_path") or "")
            out.append({
                "file": uri or f"stub/{spec.get('title') or spec.get('file_path') or 'unknown'}.mp3",
                "title": spec.get("title"),
                "artist": spec.get("artist"),
            })
        return out

    async def prepare_tracks(
        self, specs: list[dict[str, str]], *, start_sec: float = 0.0
    ) -> list[dict[str, Any]]:
        # Replaces the queue (the cast hand-off), so ids restart from wherever
        # the counter is — never reused, matching MPD. The stub resolves
        # every spec, so the first queued song is always the first spec.
        queued = self._assign_ids(self._songs_for(specs))
        self.queue_generation += 1
        self._queue = list(queued)
        if queued:
            self._song = queued[0]
            self._state = "pause"
            if start_sec > 0:
                self._song["_elapsed"] = float(int(start_sec))
        return queued

    async def prepare_files(
        self, uris: list[str], *, start_sec: float = 0.0, start_index: int = 0
    ) -> list[dict[str, Any]]:
        # Every URI is queued, its title read from the file name, except a
        # path in ``refused_files`` (as MPD refuses one not in its database).
        from pathlib import PurePosixPath

        from domovoi.relay_queue import refuses_queue_uri

        def _takes(uri: str) -> bool:
            return bool(uri) and uri not in self.refused_files and not refuses_queue_uri(uri)

        songs = [
            {"file": uri, "title": PurePosixPath(uri).stem}
            for uri in uris if _takes(uri)
        ]
        if not songs:  # like the real client: nothing queued, nothing touched
            return []
        # Where the start URI lands once the blanks are dropped.
        at = min(sum(1 for u in uris[: max(0, start_index)] if _takes(u)), len(songs) - 1)
        queued = self._assign_ids(songs)
        self.queue_generation += 1
        self._queue = list(queued)
        if queued:
            self._song = queued[at]
            self._state = "pause"
            if start_sec > 0:
                self._song["_elapsed"] = float(int(start_sec))
        return [dict(e, pos=i) for i, e in enumerate(queued)]

    # ── Queue editing ──────────────────────────────────────────────────

    async def queue_list(self) -> list[dict[str, Any]]:
        return [dict(e, pos=i) for i, e in enumerate(self._queue)]

    async def queue_add_tracks(
        self, specs: list[dict[str, str]], *, position: int | None = None
    ) -> list[dict[str, Any]]:
        queued = self._assign_ids(self._songs_for(specs))
        self._insert(queued, position)
        return queued

    def _insert(self, entries: list[dict[str, Any]], position: int | None) -> None:
        if position is None:
            self._queue.extend(entries)
            return
        at = max(0, min(int(position), len(self._queue)))
        self._queue[at:at] = entries

    #: Paths the stub refuses (as MPD refuses a file not in its database).
    refused_files: frozenset[str] = frozenset()

    async def queue_add_files(
        self, uris: list[str], *, position: int | None = None
    ) -> list[dict[str, Any] | None]:
        from pathlib import PurePosixPath

        out: list[dict[str, Any] | None] = []
        taken: list[dict[str, Any]] = []
        from domovoi.relay_queue import refuses_queue_uri

        for uri in uris:
            if not uri or uri in self.refused_files or refuses_queue_uri(uri):
                out.append(None)
                continue
            entry = self._assign_ids([{"file": uri, "title": PurePosixPath(uri).stem}])[0]
            taken.append(entry)
            out.append({"file": uri, "id": entry["id"]})
        self._insert(taken, position)
        return out

    async def queue_tag(self, song_id: int, *, title: str | None = None,
                        artist: str | None = None) -> None:
        for entry in self._queue:
            if int(entry["id"]) == int(song_id):
                if title:
                    entry["title"] = title
                if artist:
                    entry["artist"] = artist

    async def play_id(self, song_id: int, *, paused: bool = False) -> bool:
        for entry in self._queue:
            if int(entry["id"]) == int(song_id):
                self.person_moves += 1
                self._song = entry
                self._song.pop("_elapsed", None)
                self._state = "pause" if paused else "play"
                _tell_playout(self.room_id, "pause" if paused else "skip")
                return True
        return False

    async def queue_remove(self, song_ids: list[int]) -> list[int]:
        wanted = set(song_ids)
        present = {int(e["id"]) for e in self._queue} & wanted
        self._queue = [e for e in self._queue if int(e["id"]) not in present]
        # Preserve the caller's order in the report so a partial removal is
        # readable against the request.
        return [sid for sid in song_ids if sid in present]

    async def queue_move(self, song_id: int, to_position: int) -> bool:
        idx = next(
            (i for i, e in enumerate(self._queue) if int(e["id"]) == song_id), None
        )
        if idx is None:
            return False
        entry = self._queue.pop(idx)
        self._queue.insert(max(0, min(to_position, len(self._queue))), entry)
        return True

    async def queue_clear(self) -> None:
        self.queue_generation += 1
        self._queue = []
        self._state = "stop"
        self._song = None

    async def start_paused(self) -> bool:
        if not self._queue:
            return False
        self._song = self._queue[0]
        self._state = "pause"
        return True

    async def pause(self) -> None:
        if self._state == "play":
            self._state = "pause"
        _tell_playout(self.room_id, "pause")

    async def resume(self) -> None:
        if self._state == "pause":
            self._state = "play"
        _tell_playout(self.room_id, "resume")

    async def stop(self) -> None:
        self.person_moves += 1
        self._state = "stop"
        _tell_playout(self.room_id, "stop")

    # The real daemon refuses these while stopped (ACK 55). The stub
    # refuses too, or stub-mode tests would prove a behaviour the
    # product does not have.
    #
    # On a queue (a cast's prepare_tracks, queue adds) they move through
    # it as the daemon does: to the next / previous entry, playing it
    # whether the player was paused or not; next after the last entry
    # stops; previous on the first entry starts it again. A song that is
    # not in the queue (the single-song plays above) is left alone.
    def _queue_index(self) -> int | None:
        if self._song is None or "id" not in self._song:
            return None
        for i, entry in enumerate(self._queue):
            if entry.get("id") == self._song.get("id"):
                return i
        return None

    async def next(self) -> None:
        if self._state == "stop":
            raise MPDNotPlaying("next: nothing is playing")
        self.person_moves += 1
        i = self._queue_index()
        if i is None:
            return
        if i + 1 < len(self._queue):
            self._song = self._queue[i + 1]
            self._song.pop("_elapsed", None)
            self._state = "play"
            _tell_playout(self.room_id, "skip")
        else:
            self._state = "stop"
            _tell_playout(self.room_id, "stop")

    async def previous(self) -> None:
        if self._state == "stop":
            raise MPDNotPlaying("previous: nothing is playing")
        self.person_moves += 1
        i = self._queue_index()
        if i is None:
            return
        self._song = self._queue[max(0, i - 1)]
        self._song.pop("_elapsed", None)
        self._state = "play"
        _tell_playout(self.room_id, "skip")

    async def current_song(self) -> dict[str, Any] | None:
        if self._state == "stop":
            return None
        return self._song

    async def state(self) -> str:
        return self._state

    async def set_volume(self, level: int) -> None:
        self._volume = max(0, min(100, level))

    async def get_volume(self) -> int | None:
        return self._volume

    async def update_library(self) -> None:
        self.updated_paths.append("")

    async def update_paths(self, uris: list[str]) -> None:
        self.updated_paths.extend(uris)

    async def seek_cur(self, delta_sec: float) -> None:
        cur = float((self._song or {}).get("_elapsed", 0.0)) if self._song else 0.0
        new = max(0.0, cur + delta_sec)
        if self._song is not None:
            self._song["_elapsed"] = new

    async def seek_to(self, position_sec: float) -> None:
        if self._song is not None:
            self._song["_elapsed"] = max(0.0, position_sec)

    async def prime_stream_output(self) -> str:
        # No stream to open; report the state the way the real one does.
        return self._state

    async def elapsed_sec(self) -> float | None:
        if self._state == "stop" or self._song is None:
            return None
        return float(self._song.get("_elapsed", 0.0))

    async def playback_snapshot(self) -> dict[str, Any]:
        song = self._song if self._state != "stop" else None
        pos = self._queue_index() if song is not None else None
        return {
            "state": self._state,
            "songid": (song or {}).get("id"),
            "file": (song or {}).get("file"),
            "elapsed": float((song or {}).get("_elapsed", 0.0)) if song else None,
            "duration": (song or {}).get("duration"),
            "pos": pos,
            "playlistlength": len(self._queue),
            "uptime": self.uptime,
        }


def _is_not_playing(exc: BaseException) -> bool:
    """Is this MPD's ACK 55 refusal rather than a real fault?

    The protocol client surfaces it as
    ``CommandError("[55@0] {previous} Not playing")``. Matched on the
    numeric ACK code, which is wire protocol rather than prose; the
    English text is only a fallback, and a test double can raise any
    exception with that text.
    """
    text = str(exc)
    return "[55@" in text or "not playing" in text.lower()


# A video id in brackets, as a media provider's downloads are commonly named
# ("Song Title [FQKdHGgKygo].mp3"): eleven URL-safe base64 characters.
_VIDEO_ID_RE = re.compile(r"\[[A-Za-z0-9_-]{11}\]")


# Typographic hyphens, dashes, minus and curly quotes, read as their ASCII
# forms: metadata enrichment writes names like "Bone Thugs‐n‐Harmony"
# (U+2010) that the file on disk spells with a plain "-".
_ASCII_FOLD = str.maketrans({
    **{chr(c): "-" for c in range(0x2010, 0x2016)},
    "−": "-",
    "‘": "'", "’": "'",
    "“": '"', "”": '"',
})


def fold_name(text: str) -> str:
    """``text`` with typographic hyphens, dashes and curly quotes as ASCII."""
    return (text or "").translate(_ASCII_FOLD)


def _readable(text: str) -> str:
    """The part of a path or searched word a person reads: video ids out,
    typographic punctuation folded, case folded."""
    return fold_name(_VIDEO_ID_RE.sub(" ", text or "")).casefold()


def filename_hit_matches(path: str, substrings: tuple[str, ...]) -> bool:
    """Does a filename-search hit really contain every searched word — in
    the name a person reads, not inside a bracketed video id? MPD's
    ``search file`` matches anywhere in the path, so "kygo" finds a song
    whose name ends "[FQKdHGgKygo]".

    The searched words get the same treatment as the path (the video id
    taken out the same way, hyphens and quotes folded), so a search for a
    file's own basename, "Song [FQKdHGgKygo].mp3", still matches it."""
    name = _readable(path)
    return all(_readable(s) in name for s in substrings if s)


def library_uri_for(file_path: str) -> str | None:
    """The exact MPD URI of a ``library_tracks.file_path``: its path inside
    the music folder, forward slashes, the way the room's player (which
    mounts that folder at ``/music``) names it. A row stored already
    relative is taken as it is. None for a path outside the music folder
    (then only MPD's own search can find it)."""
    from pathlib import PurePosixPath, PureWindowsPath

    from domovoi.handlers.shared.library_match import mpd_file_for_library_path

    raw = (file_path or "").strip()
    if not raw:
        return None
    uri = mpd_file_for_library_path(raw)
    if uri:
        return uri
    if PurePosixPath(raw).is_absolute() or PureWindowsPath(raw).is_absolute() or PureWindowsPath(raw).drive:
        return None
    rel = PurePosixPath(raw.replace("\\", "/")).as_posix()
    if rel in ("", ".") or rel.startswith("../") or "/../" in rel:
        return None
    return rel


async def prepare_library_track(
    mpd: Any, *, title: str | None, artist: str | None, file_path: str | None
) -> dict[str, Any] | None:
    """Queue one library row in a room's player, paused (the ``prepare_*``
    contract), and return the song MPD queued — or None when it has
    nothing by that row.

    The row's exact file first (:func:`library_uri_for`): no search can
    land on another song, and names that metadata enrichment rewrote
    (a title the file's tags don't carry, typographic hyphens) don't
    matter. Only when MPD refuses that path (a file it hasn't indexed, a
    row outside the music folder) the old three-stage search runs: tag
    search on title + artist, then filename substrings, then the basename.
    Any connection failure propagates to the caller."""
    from pathlib import PurePath

    uri = library_uri_for(file_path or "")
    if uri:
        queued = await mpd.prepare_files([uri])
        if queued:
            song = dict(queued[0])
            song.setdefault("title", title)
            song.setdefault("artist", artist)
            return song
        log.info("library track %r not in the player's database; searching for it", uri)
    song: dict[str, Any] | None = None
    if title and artist:
        song = await mpd.prepare_search({"title": title, "artist": artist})
    elif title:
        song = await mpd.prepare_search({"title": title})
    if song is None:
        substrings = [s for s in (title, artist) if s]
        if substrings:
            song = await mpd.prepare_filename(*substrings)
    if song is None and file_path:
        basename = PurePath(file_path).name
        if basename:
            song = await mpd.prepare_filename(basename)
    return song


def _is_ack(exc: BaseException) -> bool:
    """Did MPD answer this command with an ACK (it refused it) rather than
    the connection failing? The protocol client's ``CommandError`` text
    starts with the wire ACK code, ``[50@0] {add} Not found``."""
    text = str(exc).lstrip()
    return type(exc).__name__ == "CommandError" or (text.startswith("[") and "@" in text[:12])


class RealMPDClient:
    """Real MPD connection manager. Connects per-command."""

    def __init__(self, host: str, port: int, *, room_id: str | None = None) -> None:
        self.host = host
        self.port = port
        # The provisioned room this daemon belongs to. With one, a connect
        # that fails asks the provisioner to start the room's stopped
        # player once (mpd_provisioner.heal_room) and then connects again;
        # without one (the provisioner's own volume pin) a failure is final.
        self.room_id = room_id
        # Bumped by every call that REPLACES the queue (Up next ends a room's
        # session whose queue something else replaced; up_next/rooms.py).
        self.queue_generation = 0
        # As on the stub: next / previous / stop / play_id.
        self.person_moves = 0

    @asynccontextmanager
    async def _connect(self) -> AsyncIterator[Any]:
        from domovoi.clients.mpd_protocol import MPDConnection, MPDConnectionError

        c = MPDConnection()
        try:
            await c.connect(self.host, self.port)
        except MPDConnectionError as first:
            # A room whose container stopped and stayed stopped ("could not
            # connect to MPD at 127.0.0.1:6653: Connection refused" after a
            # restart Docker didn't recover from): start it, then try once
            # more. Nothing started -> the original error, unchanged.
            if not self.room_id:
                raise
            from domovoi import mpd_provisioner

            if not await mpd_provisioner.heal_room(self.room_id):
                raise
            log.info("MPD for room=%s answered after its player was started again (%s)",
                     self.room_id, first)
            c = MPDConnection()
            await c.connect(self.host, self.port)
        try:
            yield c
        finally:
            try:
                c.disconnect()
            except Exception:
                pass

    async def _queue_first_search_hit(
        self,
        c: Any,
        search_args: list[str],
        *,
        start: bool,
        accept: Callable[[dict[str, Any]], bool] | None = None,
    ) -> dict[str, Any] | None:
        """Run MPD `search`, queue the first hit, and either play or pause.

        `start=False` leaves MPD on the queued track but paused so the
        satellite's mpg123 can connect and prime its buffer against the
        always-on silence stream before the song actually plays.
        Resume happens via the streaming layer once the Pi sends
        `music_ready`. See the prepare_* docstrings — and
        `ensure_stream_serving`, because on a daemon that has not played
        since it started there is no silence stream to connect to yet.

        `accept`, when given, skips hits it rejects (the filename search's
        video-id check).
        """
        try:
            results = await c.search(*search_args)
        except Exception as e:
            log.warning("MPD search failed: %s", e)
            return None
        if accept is not None:
            results = [r for r in results or [] if accept(r)]
        if not results:
            return None
        first = results[0]
        self.queue_generation += 1
        await c.clear()
        await c.add(first["file"])
        if start:
            await c.play()
        else:
            await c.play()
            await c.pause(1)
        return first

    async def play_search(self, query: dict[str, str]) -> dict[str, Any] | None:
        """Clear queue, search by one or more tag:value pairs, add first match, play.

        `query` keys are MPD tag names: "title", "artist", "album", "any".
        """
        async with self._connect() as c:
            search_args: list[str] = []
            for k, v in query.items():
                search_args.extend([k, v])
            return await self._queue_first_search_hit(c, search_args, start=True)

    async def search_only(self, query: dict[str, str]) -> dict[str, Any] | None:
        """Search by tag:value pair(s) and return the first match WITHOUT
        clearing the queue or starting playback. Backs the read-only library
        lookups ("do I have X?", "find X") so a metadata question never
        hijacks whatever is currently playing in the room."""
        async with self._connect() as c:
            search_args: list[str] = []
            for k, v in query.items():
                search_args.extend([k, v])
            try:
                results = await c.search(*search_args)
            except Exception as e:
                log.warning("MPD search_only failed: %s", e)
                return None
            return results[0] if results else None

    async def play_filename(self, *substrings: str) -> dict[str, Any] | None:
        """Search by filename substring(s) (ANDed), play the first match.

        Used as a fallback when tag-based `play_search` misses — common
        for libraries with empty/missing ID3 tags where MPD knows the file
        exists at /music/<name>.mp3 but has no Title/Artist metadata to
        match a `search title ... artist ...` query against. MPD's
        `search file <substring>` is case-insensitive substring; multiple
        `file` terms AND together so we can require both title and
        artist words to appear in the path.
        """
        if not substrings:
            return None
        async with self._connect() as c:
            return await self._queue_filename_hit(c, substrings, start=True)

    async def _queue_filename_hit(
        self, c: Any, substrings: tuple[str, ...], *, start: bool
    ) -> dict[str, Any] | None:
        """The filename search behind ``play_filename`` / ``prepare_filename``:
        the words as given, then (when that missed and folding changes them)
        with typographic hyphens and quotes as ASCII, the way file names
        are usually spelled. Hits inside a video id don't count
        (:func:`filename_hit_matches`)."""
        words = tuple(s for s in substrings if s)
        if not words:
            return None
        tries = [words]
        folded = tuple(fold_name(s) for s in words)
        if folded != words:
            tries.append(folded)
        for attempt in tries:
            search_args: list[str] = []
            for s in attempt:
                search_args.extend(["file", s])
            song = await self._queue_first_search_hit(
                c, search_args, start=start,
                accept=lambda song: filename_hit_matches(str(song.get("file") or ""), words),
            )
            if song is not None:
                return song
        return None

    async def play_url(self, url: str, *, title: str | None = None, artist: str | None = None) -> bool:
        """Clear queue, add a stream URL, play. Returns True on success.

        MPD opens an HTTP connection on `play`. Time-limited URLs (like
        the ones media providers resolve for external streams) work as long as MPD reads
        the stream before they expire — typically not an issue.

        If ``title``/``artist`` are provided, stamp them onto the queued
        song via ``addtagid`` so ``currentsong`` returns useful metadata.
        External proxy streams often carry no ID3, so without this MPD reports
        just the URL — which the dashboard would otherwise render as a
        raw ``videoplayback?expire=…`` blob.
        """
        async with self._connect() as c:
            return await self._queue_url(c, url, title=title, artist=artist, start=True)

    async def _queue_url(
        self,
        c: Any,
        url: str,
        *,
        title: str | None,
        artist: str | None,
        start: bool,
    ) -> bool:
        if refuses_stream_url(url):
            # Under never the daemon would fetch this itself; leave the
            # queue (and whatever it holds) exactly as it is.
            return False
        try:
            self.queue_generation += 1
            await c.clear()
            song_id = await c.addid(url)
            if title:
                try:
                    await c.addtagid(song_id, "title", title)
                except Exception as e:
                    log.debug("MPD addtagid title failed: %s", e)
            if artist:
                try:
                    await c.addtagid(song_id, "artist", artist)
                except Exception as e:
                    log.debug("MPD addtagid artist failed: %s", e)
            if start:
                await c.play()
            else:
                # `pause 1` on its own is a no-op when MPD is stopped, so
                # we have to start playback first and immediately pause
                # to land on the queued track in the paused state.
                await c.play()
                await c.pause(1)
            return True
        except Exception as e:
            from domovoi.player_relay import url_hash

            log.warning("MPD queue_url failed for %s (%s)", url_hash(url), type(e).__name__)
            return False

    async def prepare_search(self, query: dict[str, str]) -> dict[str, Any] | None:
        """Like `play_search` but leaves MPD paused on the queued track.

        The streaming layer fires `resume()` once the satellite's mpg123
        sends `music_ready`. Until then, MPD's httpd encoder keeps
        emitting silence frames (always_on=yes), which mpg123 reads
        into its ALSA pre-roll. When resume fires, song frames flow
        into an already-primed buffer — no startup underrun.

        always_on only KEEPS the output open once it has been opened, and
        MPD opens it only when the player is unpaused. A daemon that has
        not played since it started therefore has no stream at all after
        this (play + an immediate pause lands before the output opens): the
        port refuses. The streaming layer calls `ensure_stream_serving`
        before every music_start for exactly that reason.
        """
        async with self._connect() as c:
            search_args: list[str] = []
            for k, v in query.items():
                search_args.extend([k, v])
            return await self._queue_first_search_hit(c, search_args, start=False)

    async def prepare_filename(self, *substrings: str) -> dict[str, Any] | None:
        """Paused-queue sibling of `play_filename`; see `prepare_search`."""
        if not substrings:
            return None
        async with self._connect() as c:
            return await self._queue_filename_hit(c, substrings, start=False)

    async def prepare_url(self, url: str, *, title: str | None = None, artist: str | None = None) -> bool:
        """Paused-queue sibling of `play_url`; see `prepare_search`."""
        async with self._connect() as c:
            return await self._queue_url(c, url, title=title, artist=artist, start=False)

    async def _resolve_track(
        self, c: Any, spec: dict[str, str]
    ) -> dict[str, Any] | None:
        """Resolve one track spec to an MPD song dict WITHOUT touching the
        queue, the way the single-track paths do (:func:`prepare_library_track`):
        the row's exact file first, then tag search → filename substrings →
        basename. Returns the first hit or ``None``."""
        from pathlib import PurePath

        title = (spec.get("title") or "").strip()
        artist = (spec.get("artist") or "").strip()
        file_path = (spec.get("file_path") or "").strip()

        # (search args, the file the hit must be / the words it must hold)
        tries: list[tuple[list[str], str | None, tuple[str, ...]]] = []
        uri = library_uri_for(file_path)
        if uri:
            tries.append((["file", uri], uri, ()))
        if title and artist:
            tries.append((["title", title, "artist", artist], None, ()))
        if title:
            tries.append((["title", title], None, ()))

        def _file_try(words: tuple[str, ...]) -> None:
            if not words:
                return
            variants = [words]
            folded = tuple(fold_name(s) for s in words)
            if folded != words:
                variants.append(folded)
            for v in variants:
                args: list[str] = []
                for s in v:
                    args.extend(["file", s])
                tries.append((args, None, words))

        _file_try(tuple(s for s in (title, artist) if s))
        if file_path:
            base = PurePath(file_path).name
            if base:
                _file_try((base,))

        for args, exact, words in tries:
            try:
                results = await c.search(*args)
            except Exception as e:
                log.debug("MPD prepare_tracks search %r failed: %s", args, e)
                continue
            for r in results or []:
                path = str(r.get("file") or "")
                if exact is not None and path != exact:
                    continue
                if words and not filename_hit_matches(path, words):
                    continue
                return r
        return None

    async def prepare_tracks(
        self, specs: list[dict[str, str]], *, start_sec: float = 0.0
    ) -> list[dict[str, Any]]:
        """Clear the queue, resolve+add each spec in order, leave MPD paused
        on the first track. Skips specs MPD can't find (a stale/renamed file
        shouldn't abort the whole cast); returns the songs actually queued.

        ``start_sec`` > 0 starts the first track that far in (``seek 0 <t>``
        plays queue entry 0 from ``t``), still ending paused. Only when the
        first queued song IS the first spec; and a seek MPD refuses (past
        the end of the file, a format that can't seek) falls back to the
        top of the track rather than failing the cast."""
        if not specs:
            return []
        async with self._connect() as c:
            self.queue_generation += 1
            await c.clear()
            queued: list[dict[str, Any]] = []
            first_spec_queued = False
            for i, spec in enumerate(specs):
                song = await self._resolve_track(c, spec)
                if song is None:
                    continue
                try:
                    await c.add(song["file"])
                    queued.append(dict(song))
                    if i == 0:
                        first_spec_queued = True
                except Exception as e:
                    log.warning("MPD prepare_tracks add %r failed: %s", song.get("file"), e)
            if queued:
                # Start then immediately pause to land on the first queued
                # track in the paused state — same trick prepare_url uses.
                started = False
                offset = int(start_sec) if start_sec and start_sec > 0 else 0
                if offset and first_spec_queued:
                    try:
                        await c.seek(0, str(offset))
                        started = True
                    except Exception as e:
                        log.warning(
                            "MPD prepare_tracks: start at %ss refused (%s); "
                            "starting the track from the top", offset, e,
                        )
                if not started:
                    await c.play()
                await c.pause(1)
            return queued

    async def prepare_files(
        self, uris: list[str], *, start_sec: float = 0.0, start_index: int = 0
    ) -> list[dict[str, Any]]:
        """Replace the queue with these URIs as they are (no search) and
        leave MPD paused on the first one (on ``uris[start_index]``, or the
        next one MPD took when it refused that one — the last it took when
        none after — from its top). A URI MPD refuses with an ACK
        (not in its database — a file added since its last update, or gone)
        is skipped; any other failure is the connection and propagates.

        The new songs are APPENDED first and the old queue removed only
        once at least one of them was accepted: when MPD refuses every one,
        the queue — and whatever was playing — is left exactly as it was.
        Returns the queue as ``playlistinfo`` reports it, ``id`` / ``pos``
        normalized as in :meth:`queue_list`; empty when nothing was
        queued."""
        wanted = [(i, u) for i, u in enumerate(uris) if u]
        if not wanted:
            return []
        # The start, as an index into ``wanted``: the URI asked for, or the
        # first real one after it when it was blank.
        start = next((k for k, (i, _) in enumerate(wanted) if i >= max(0, start_index)), 0)
        async with self._connect() as c:
            old_len = len(await c.playlistinfo() or [])
            added = 0
            start_pos: int | None = None
            start_taken = False
            for k, (_, uri) in enumerate(wanted):
                try:
                    await c.add(uri)
                except Exception as e:
                    if not _is_ack(e):
                        raise
                    log.debug("MPD prepare_files: %r refused: %s", uri, e)
                    continue
                if start_pos is None and k >= start:
                    start_pos = added
                    start_taken = k == start
                added += 1
            if not added:
                return []
            if start_pos is None:  # nothing from the start on was taken:
                start_pos = added - 1  # the last one that was, from its top
            self.queue_generation += 1
            if old_len:
                await c.delete(f"0:{old_len}")
            started = False
            offset = int(start_sec) if start_sec and start_sec > 0 else 0
            if offset and start_taken:
                try:
                    await c.seek(start_pos, str(offset))
                    started = True
                except Exception as e:
                    log.warning(
                        "MPD prepare_files: start at %ss refused (%s); "
                        "starting the track from the top", offset, e,
                    )
            if not started:
                await c.play(start_pos)
            await c.pause(1)
            entries = await c.playlistinfo()
        out: list[dict[str, Any]] = []
        for i, raw in enumerate(entries or []):
            entry = dict(raw)
            song_id = entry.get("id", entry.get("Id"))
            pos = entry.get("pos", entry.get("Pos"))
            try:
                entry["id"] = int(song_id) if song_id is not None else None
            except (TypeError, ValueError):
                entry["id"] = None
            try:
                entry["pos"] = int(pos) if pos is not None else i
            except (TypeError, ValueError):
                entry["pos"] = i
            out.append(entry)
        return out

    # ── Queue editing ──────────────────────────────────────────────────

    async def queue_list(self) -> list[dict[str, Any]]:
        """The room's current queue, in order. MPD's ``playlistinfo`` already
        carries ``Id`` (songid) and ``Pos``; both are normalized to the lower-
        case ``id``/``pos`` the callers use, so a caller never has to know
        which of MPD's two capitalizations a given build returns."""
        async with self._connect() as c:
            try:
                entries = await c.playlistinfo()
            except Exception as e:
                log.warning("MPD playlistinfo failed: %s", e)
                return []
        out: list[dict[str, Any]] = []
        for i, raw in enumerate(entries):
            entry = dict(raw)
            song_id = entry.get("id") or entry.get("Id")
            pos = entry.get("pos") or entry.get("Pos")
            try:
                entry["id"] = int(song_id) if song_id is not None else None
            except (TypeError, ValueError):
                entry["id"] = None
            try:
                entry["pos"] = int(pos) if pos is not None else i
            except (TypeError, ValueError):
                entry["pos"] = i
            out.append(entry)
        # An entry with no songid can't be addressed, so it can't be edited —
        # drop it rather than handing the UI a row whose buttons would 404.
        return [e for e in out if e["id"] is not None]

    async def queue_add_tracks(
        self, specs: list[dict[str, str]], *, position: int | None = None
    ) -> list[dict[str, Any]]:
        """APPEND to the queue — deliberately no ``clear()``, which is the
        whole difference from :meth:`prepare_tracks`. Uses ``addid`` so the
        new songid comes back in the same round trip; a spec MPD can't resolve
        is skipped (a renamed file shouldn't abort the whole add).
        ``position``: insert there instead, the songs in order
        (``addid uri pos``)."""
        if not specs:
            return []
        at = None if position is None else max(0, int(position))
        async with self._connect() as c:
            queued: list[dict[str, Any]] = []
            for spec in specs:
                song = await self._resolve_track(c, spec)
                if song is None:
                    continue
                try:
                    song_id = await c.addid(song["file"], *(() if at is None else (at,)))
                except Exception as e:
                    log.warning(
                        "MPD queue_add_tracks addid %r failed: %s",
                        song.get("file"), e,
                    )
                    continue
                entry = dict(song)
                try:
                    entry["id"] = int(song_id)
                except (TypeError, ValueError):
                    # No usable id ⇒ the caller can't address it later; the
                    # song IS queued, it just won't carry provenance.
                    entry["id"] = None
                queued.append(entry)
                if at is not None:
                    at += 1
            return queued

    async def queue_add_files(
        self, uris: list[str], *, position: int | None = None
    ) -> list[dict[str, Any] | None]:
        """Add library files by their exact MPD path (``addid``), appended
        or inserted at ``position`` in order. A path MPD refuses with an ACK
        (not in its database: added since its last update, or gone) answers
        None in its place; any other failure is the connection and
        propagates. Up next's room refill (domovoi/up_next/rooms.py)."""
        out: list[dict[str, Any] | None] = []
        if not uris:
            return out
        at = None if position is None else max(0, int(position))
        async with self._connect() as c:
            for uri in uris:
                if not uri:
                    out.append(None)
                    continue
                try:
                    song_id = await c.addid(uri, *(() if at is None else (at,)))
                except Exception as e:
                    if not _is_ack(e):
                        raise
                    log.debug("MPD queue_add_files: %r refused: %s", uri, e)
                    out.append(None)
                    continue
                try:
                    out.append({"file": uri, "id": int(song_id)})
                except (TypeError, ValueError):
                    out.append({"file": uri, "id": None})
                if at is not None:
                    at += 1
        return out

    async def queue_tag(self, song_id: int, *, title: str | None = None,
                        artist: str | None = None) -> None:
        """Stamp a stream entry's title / artist (``addtagid``), as
        ``play_url`` does: a relay entry rewritten by domovoi/relay_queue.py
        keeps the station name the favorites match on."""
        async with self._connect() as c:
            for tag, value in (("title", title), ("artist", artist)):
                if value:
                    await c.addtagid(int(song_id), tag, str(value))

    async def play_id(self, song_id: int, *, paused: bool = False) -> bool:
        """``playid``: play that queue entry now (the queue's "play this
        one"). A paused daemon is unpaused first, on the same connection
        (:meth:`_unpause_before_moving`: MPD 0.23.12 dies on a move while
        paused on an undecoded song). ``paused`` pauses it there at once,
        for a stopped room whose stream handshake then resumes it. False
        when MPD no longer has that songid."""
        self.person_moves += 1
        async with self._connect() as c:
            try:
                await self._unpause_before_moving(c)
                await c.playid(int(song_id))
            except Exception as e:
                if _is_ack(e):
                    log.debug("MPD playid %s refused: %s", song_id, e)
                    return False
                raise
            if paused:
                await c.pause(1)
        _tell_playout(self.room_id, "pause" if paused else "skip")
        return True

    async def queue_remove(self, song_ids: list[int]) -> list[int]:
        """``deleteid`` each id. A stale id (already played off the queue, or
        removed by someone else) raises and is skipped — two people pruning
        the same queue shouldn't produce an error either of them can act on."""
        if not song_ids:
            return []
        removed: list[int] = []
        async with self._connect() as c:
            for song_id in song_ids:
                try:
                    await c.deleteid(song_id)
                    removed.append(song_id)
                except Exception as e:
                    log.debug("MPD deleteid %s failed (stale?): %s", song_id, e)
        return removed

    async def queue_move(self, song_id: int, to_position: int) -> bool:
        """``moveid`` — move by songid, to an absolute position. False when
        MPD refuses (unknown id, or a position past the end)."""
        async with self._connect() as c:
            try:
                await c.moveid(song_id, max(0, to_position))
                return True
            except Exception as e:
                log.debug("MPD moveid %s→%s failed: %s", song_id, to_position, e)
                return False

    async def queue_clear(self) -> None:
        self.queue_generation += 1
        async with self._connect() as c:
            await c.clear()

    async def start_paused(self) -> bool:
        """Start the existing queue from position 0 and pause on it at once
        — `prepare_tracks` without the clear. For a room that was stopped:
        `pause 0` on a stopped MPD is a no-op, so resuming there starts
        nothing."""
        async with self._connect() as c:
            status = await c.status()
            if int(status.get("playlistlength") or 0) == 0:
                return False
            await c.play(0)
            await c.pause(1)
        return True

    async def pause(self) -> None:
        async with self._connect() as c:
            await c.pause(1)
        _tell_playout(self.room_id, "pause")

    async def resume(self) -> None:
        async with self._connect() as c:
            await c.pause(0)
        _tell_playout(self.room_id, "resume")

    async def stop(self) -> None:
        self.person_moves += 1
        async with self._connect() as c:
            await c.stop()
        _tell_playout(self.room_id, "stop")

    @staticmethod
    async def _unpause_before_moving(c: Any) -> None:
        """Unpause a paused daemon before ``next`` / ``previous``.

        MPD 0.23.12 (the domovoi-mpd image) DIES on ``next``, ``previous``
        or ``play N`` while paused on a song it has not decoded yet: started
        and paused at once, never unpaused. That is exactly how a paused cast
        (play-tracks ``start_paused``) leaves a room until someone presses
        play, so a skip there killed the daemon; Docker restarted it, the
        state file put it back PLAYING an old place, and the skip answered
        502 (ft 2026-10-01: office, 4 of 4 tries; den, raw ``play`` +
        ``pause 1`` + ``next``). Unpausing first, on the same connection,
        takes the player through a normal decode, after which both moves are
        safe; the song moved to plays, as MPD's own next/previous from pause
        always did. A stopped daemon is left alone, so its ACK 55 still
        surfaces as MPDNotPlaying."""
        status = await c.status()
        if status.get("state") == "pause":
            await c.pause(0)

    async def next(self) -> None:
        self.person_moves += 1
        async with self._connect() as c:
            try:
                await self._unpause_before_moving(c)
                await c.next()
            except Exception as e:
                if _is_not_playing(e):
                    raise MPDNotPlaying("next: nothing is playing") from e
                raise
        _tell_playout(self.room_id, "skip")

    async def previous(self) -> None:
        self.person_moves += 1
        async with self._connect() as c:
            try:
                await self._unpause_before_moving(c)
                await c.previous()
            except Exception as e:
                if _is_not_playing(e):
                    raise MPDNotPlaying("previous: nothing is playing") from e
                raise
        _tell_playout(self.room_id, "skip")

    async def current_song(self) -> dict[str, Any] | None:
        async with self._connect() as c:
            song = await c.currentsong()
            return dict(song) if song else None

    async def state(self) -> str:
        """Return MPD's playback state — ``play``, ``pause``, or
        ``stop``. Anything unexpected (or a connection failure
        propagated by the surrounding ``_connect``) is treated as
        ``stop`` so callers can default to the safe direction
        without inspecting exceptions."""
        async with self._connect() as c:
            status = await c.status()
        raw = status.get("state", "stop")
        return raw if raw in ("play", "pause", "stop") else "stop"

    async def playback_status(self, url: str) -> dict[str, Any]:
        """What the start watch needs in one connection: the state, the
        position, MPD's error, the current entry's file and whether
        ``url`` is still in the queue."""
        async with self._connect() as c:
            status = await c.status()
            song = await c.currentsong()
            entries = await c.playlistinfo()
        try:
            elapsed = float(status["elapsed"])
        except (KeyError, TypeError, ValueError):
            elapsed = None
        return {
            "state": status.get("state", "stop"),
            "elapsed": elapsed,
            "error": status.get("error"),
            "file": (song or {}).get("file"),
            "queued": any(e.get("file") == url for e in entries or []),
        }

    async def clear_error(self) -> None:
        async with self._connect() as c:
            await c.clearerror()

    async def set_volume(self, level: int) -> None:
        clamped = max(0, min(100, level))
        async with self._connect() as c:
            await c.setvol(clamped)

    async def get_volume(self) -> int | None:
        async with self._connect() as c:
            status = await c.status()
            vol = status.get("volume")
            return int(vol) if vol is not None else None

    async def update_library(self) -> None:
        """Trigger MPD to rescan the music_directory for new files."""
        async with self._connect() as c:
            await c.update()

    async def update_paths(self, uris: list[str]) -> None:
        """``update <uri>`` for each URI on one connection ("" is the whole
        music_directory). MPD queues the jobs and reads only those folders
        or files; a URI it refuses (gone again, or its update queue full)
        is logged and the rest still go."""
        async with self._connect() as c:
            for uri in uris:
                try:
                    if uri:
                        await c.update(uri)
                    else:
                        await c.update()
                except Exception as e:
                    if not _is_ack(e):
                        raise
                    log.warning("MPD refused update %r: %s", uri, e)

    async def seek_cur(self, delta_sec: float) -> None:
        """Relative seek within the current song. Used by spoken audio's
        "skip forward/back 30 seconds" and chapter navigation. MPD's
        ``seekcur`` accepts a signed offset with a ``+``/``-`` prefix."""
        sign = "+" if delta_sec >= 0 else "-"
        async with self._connect() as c:
            await c.seekcur(f"{sign}{abs(delta_sec):.0f}")

    async def seek_to(self, position_sec: float) -> None:
        """Absolute seek to ``position_sec`` within the current song —
        chapter jump and resume-from-saved-position both land here."""
        async with self._connect() as c:
            await c.seekcur(f"{max(0.0, position_sec):.0f}")

    async def prime_stream_output(self) -> str:
        """Open the httpd output of a paused daemon, leaving it paused.

        MPD opens its outputs only when the player is unpaused with a
        decoded audio format, and ``always_on`` only keeps the httpd
        output open after that first open. So after a fresh start (or a
        restart that restored "pause"), a prepared-paused queue has NO
        stream: the port refuses, or accepts and closes at once. ``pause
        0`` opens it — synchronously, once the decoder has started — and
        the ``pause 1`` straight after, on the same connection, puts the
        player back where it was; the output stays open and streams
        silence, and the song has not advanced (measured on MPD 0.23.12:
        elapsed stays 0.000, the port serves within a few ms).

        Only a paused daemon is touched: "play" opens the output by
        itself once its decoder starts, and "stop" has nothing to open.
        While the decoder is still starting (a slow stream URL) the pair
        is harmless and opens nothing; the caller probes and tries again.
        Returns the state MPD was in.
        """
        async with self._connect() as c:
            status = await c.status()
            state = status.get("state", "stop")
            if state == "pause":
                await c.pause(0)
                await c.pause(1)
        return state if state in ("play", "pause", "stop") else "stop"

    async def elapsed_sec(self) -> float | None:
        """Current playback offset in seconds (MPD ``status.elapsed``), or
        None when stopped / unavailable. Read for position-save."""
        async with self._connect() as c:
            status = await c.status()
        raw = status.get("elapsed")
        try:
            return float(raw) if raw is not None else None
        except (TypeError, ValueError):
            return None

    async def playback_snapshot(self) -> dict[str, Any]:
        """``{state, songid, file, elapsed, duration, pos, playlistlength,
        uptime}`` from one connection: MPD's ``status``, ``currentsong`` and
        ``stats``. ``songid`` / ``file`` are None when no song is current;
        ``state`` is play, pause or stop; ``uptime`` is how long the daemon
        has run (a smaller one than the last look's means it restarted,
        domovoi/player_restarts.py). Read every few seconds by the listen
        logger, so one round trip rather than the three ``state`` +
        ``current_song`` + ``elapsed_sec`` would take."""
        async with self._connect() as c:
            status = await c.status()
            song = await c.currentsong() if status.get("songid") is not None else {}
            try:
                stats = await c.stats()
            except Exception as e:  # noqa: BLE001 — the snapshot stands without it
                if not _is_ack(e):
                    raise
                stats = {}

        def _num(raw: Any) -> float | None:
            try:
                return float(raw) if raw not in (None, "") else None
            except (TypeError, ValueError):
                return None

        state = status.get("state", "stop")
        songid = status.get("songid")
        pos = _num(status.get("song"))
        length = _num(status.get("playlistlength"))
        return {
            "state": state if state in ("play", "pause", "stop") else "stop",
            "songid": int(songid) if songid is not None and str(songid).isdigit() else None,
            "file": (song or {}).get("file"),
            "elapsed": _num(status.get("elapsed")),
            "duration": _num(status.get("duration")) or _num((song or {}).get("duration")),
            "pos": int(pos) if pos is not None else None,
            "playlistlength": int(length) if length is not None else None,
            "uptime": _num(stats.get("uptime")),
        }


# Room → (control_port, http_port). Populated by `mpd_provisioner.ensure_room`
# (lazy first-connect path) and `warm_known_rooms` (domovoi startup).
# Reads are sync because handlers shouldn't pay a DB hit on the hot path —
# provisioning is the only writer, and it's serialized through the
# advisory-lock allocation in mpd_provisioner.
_room_ports: dict[str, tuple[int, int]] = {}

# Per-room client cache. Kept separate from `_room_ports` so tests can
# inject stubs without faking out the port map (and vice versa).
_clients: dict[str, MPDClient] = {}


def _resolve_room(room_id: str | None) -> str | None:
    """Pick which room a room-agnostic call should target.

    For programmatic /v1/intent calls (curl, tests) and fan-out helpers
    that don't have a WebSocket-bound room, fall back to the first
    provisioned room so single-room dev still works. Returns None only
    when nothing has been provisioned yet.
    """
    if room_id and room_id in _room_ports:
        return room_id
    if is_phone_room(room_id):
        # A phone's turn (the chat mic) is not a room's: falling back to
        # the first room would replace that room's queue and play it
        # there, from someone holding a phone somewhere else. A phone
        # plays on itself (Response.device_actions).
        return None
    if not _room_ports:
        return None
    return next(iter(_room_ports.keys()))


class MPDNotPlaying(RuntimeError):
    """A transport command was refused because nothing is playing.

    MPD answers ``next``/``previous`` with ACK 55
    (``ACK_ERROR_PLAYER_SYNC``, "Not playing") when the player is
    stopped — the daemon is perfectly reachable, it is the queue that
    is idle. Typed so a handler can say so, instead of reporting the
    refusal as a connection failure: an honest "nothing is playing"
    tells the user what is true, and it stops a stopped room from
    looking like a dead music player (F-V021).
    """


class MPDNotProvisioned(RuntimeError):
    """No room has an MPD daemon yet.

    Raised when a handler asks for a client before any satellite has ever
    connected. This is a NORMAL state on a fresh install — the server is
    fully usable over ``/v1/intent`` before a single Pi exists — so the
    router catches it and degrades to a spoken explanation rather than
    letting it surface as a 500. Typed (not a bare RuntimeError) so that
    catch stays narrow and never swallows a real MPD fault.
    """


def _host_of(room_id: str | None) -> str | None:
    """The room whose player ``room_id`` hears: the host of its shared
    queue (domovoi/music_groups.py), else ``room_id`` itself."""
    if not room_id:
        return room_id
    from domovoi import music_groups

    return music_groups.host_of(room_id)


def get_mpd_client_for(room_id: str | None) -> MPDClient:
    """Return the MPD client that plays ``room_id``'s music.

    A room in a shared queue (a group, domovoi/music_groups.py) is answered
    with its HOST's player: "play X", a skip, a pause or a queue edit in any
    room of the group is the group's. :func:`own_mpd_client` is the room's
    own daemon, for what must see each player once (rescans, the listen
    logger, the provisioner).

    Resolution order (of the routed room):
      1. ``room_id`` if it's been provisioned.
      2. The first provisioned room (programmatic / fan-out callers).
      3. A throwaway stub when ``USE_STUBS=true`` (test ergonomics — the
         suite doesn't run docker so it never provisions a real room).
      4. Raise — handlers in production should never reach this; satellite
         connect provisions before any handler runs.
    """
    return own_mpd_client(_host_of(room_id))


def own_mpd_client(room_id: str | None) -> MPDClient:
    """The MPD client bound to ``room_id``'s OWN daemon, whatever shared
    queue the room is in (see :func:`get_mpd_client_for`)."""
    if settings.use_stubs:
        # Tests: per-room stub if seeded, otherwise auto-create one. Keeps
        # the `_clients["kitchen"] = stub` pattern in tests working without
        # forcing them to also seed `_room_ports`.
        key = room_id or "_default_"
        cached = _clients.get(key)
        if cached is not None:
            return cached
        if is_phone_room(room_id):
            # As in production (_resolve_room): a phone has no player here.
            raise MPDNotProvisioned(f"{room_id} is a phone, not a room with a music player")
        stub = MPDStubClient()
        stub.room_id = room_id
        client: MPDClient = stub
        _clients[key] = client
        return client

    key = _resolve_room(room_id)
    if key is None:
        raise MPDNotProvisioned(
            "No MPD rooms provisioned yet. A satellite must connect to "
            "/v1/stream/{room_id} at least once before handlers can use MPD."
        )
    cached = _clients.get(key)
    if cached is not None:
        return cached
    port, _http = _room_ports[key]
    client = RealMPDClient(settings.mpd_host, port, room_id=key)
    _clients[key] = client
    return client


def own_player(room_id: str | None) -> MPDClient | None:
    """``room_id``'s OWN player when it has one, else None — never another
    room's (``own_mpd_client`` falls back to the first provisioned room for
    room-agnostic callers) and never a new one. What the groups use
    (domovoi/music_groups.py): pausing a joining room's player, or handing
    a queue to a room, must touch that room's daemon or nothing."""
    if not room_id or is_phone_room(room_id):
        return None
    if settings.use_stubs:
        cached = _clients.get(room_id)
        if cached is not None:
            return cached
        return own_mpd_client(room_id) if room_id in _room_ports else None
    if room_id not in _room_ports:
        return None
    return own_mpd_client(room_id)


def iter_mpd_clients() -> list[tuple[str, MPDClient]]:
    """Return ``(room_id, client)`` for every provisioned room — each room's
    OWN daemon, once, whatever shared queue it is in.

    Empty when no satellite has ever connected. Used by fan-out helpers
    (post-download rescan, voice "rescan library") that need to
    update every per-room MPD database — each daemon has its own DB so
    one update doesn't index the file in the others.
    """
    if settings.use_stubs:
        # In stub mode, return whatever stubs the tests have seeded.
        return list(_clients.items())
    return [(room, own_mpd_client(room)) for room in _room_ports.keys()]


def mpd_stream_url_for(room_id: str | None) -> str | None:
    """The HTTP stream the room's satellite plays: its own player's, or its
    shared queue's host's (:func:`get_mpd_client_for`). ``None`` when
    unprovisioned.

    The host part comes from ``MPD_HTTP_BASE``; its default, ``auto``, is
    this host's LAN address as of now (see domovoi/lan_address.py)."""
    return own_stream_url_for(_host_of(room_id))


def own_stream_url_for(room_id: str | None) -> str | None:
    """``room_id``'s OWN player's stream URL (see :func:`mpd_stream_url_for`)."""
    key = _resolve_room(room_id)
    if key is None:
        return None
    _, http = _room_ports[key]
    return f"{lan_address.mpd_http_base().rstrip('/')}:{http}"


# ─── Is the room's stream actually serving? ─────────────────────────────────
#
# A music_start tells the satellite to connect mpg123 to the room's stream
# right now, and mpg123 does not wait: refused or closed, it exits within a
# few hundred ms. So the stream has to be serving BEFORE the frame goes out.
# It usually is — always_on keeps MPD's httpd output open once it has been
# opened — but not on a daemon that has not played since it started: every
# start path leaves MPD paused (prepare_*), and a pause that lands before the
# output opens leaves no stream at all (office satellite, 2026-09-30: the
# first cast after the MPD daemons restarted was refused, and nothing
# retried). `ensure_stream_serving` is the check, and the fix when it fails.

_STREAM_PROBE_REQUEST = (
    b"GET / HTTP/1.0\r\nHost: domovoi\r\nUser-Agent: domovoi-stream-probe\r\n\r\n"
)


async def probe_stream(host: str, port: int, *, timeout: float = 0.5) -> bool:
    """True only when an HTTP request to ``host:port`` gets a ``200`` status line.

    A TCP connect proves nothing here. From the core's host the published
    stream port is Docker's port proxy, which accepts the connection even
    while MPD inside the container is not listening, then closes it with
    no bytes; and a daemon restored paused accepts and closes before any
    header. Both read as an empty line, not a 200. A serving output answers
    with its headers at once (and then streams, which the probe does not
    wait for).
    """
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port), timeout
        )
    except (OSError, asyncio.TimeoutError):
        return False
    try:
        writer.write(_STREAM_PROBE_REQUEST)
        await writer.drain()
        line = await asyncio.wait_for(reader.readline(), timeout)
    except (OSError, asyncio.TimeoutError, ValueError):
        return False
    finally:
        writer.close()
        with suppress(Exception):
            await writer.wait_closed()
    parts = line.split()
    return len(parts) >= 2 and parts[0].startswith(b"HTTP/") and parts[1] == b"200"


# The least a prime is given even when the budget is nearly spent: one
# control round trip is a few ms, so this only matters to a daemon that is
# not answering at all.
_PRIME_MIN_WAIT_SEC = 0.5


def _forget_result(task: "asyncio.Future[Any]") -> None:
    """Done-callback for a prime nobody waits for any more: fetch its
    outcome so a late failure is not reported as never retrieved."""
    if not task.cancelled():
        task.exception()


def _stream_target(room_id: str | None, stream_url: str | None) -> tuple[str, int] | None:
    """Which room's daemon serves the stream the satellite will be sent to,
    and on which port: the port in ``stream_url`` (the one mpg123 will
    dial), matched to the provisioned room that owns it. ``None`` for a URL
    no room here serves — then there is nothing to check or open."""
    key = _resolve_room(room_id)
    if key is None:
        return None
    port: int | None = None
    if stream_url:
        try:
            port = urlsplit(stream_url).port
        except ValueError:
            port = None
    own_port = _room_ports[key][1]
    if port is None or port == own_port:
        return key, own_port
    for room, (_ctrl, http) in _room_ports.items():
        if http == port:
            return room, port
    return None


async def ensure_stream_serving(
    room_id: str | None,
    stream_url: str | None = None,
    *,
    timeout: float | None = None,
) -> bool:
    """Make sure the room's MPD stream is serving before a satellite is sent
    to it. Returns True once a probe got ``200``, False when it could not be
    made to within ``timeout`` (default ``music_stream_ready_timeout_sec``).

    The common case costs one local HTTP request: the output is open and the
    first probe answers. Otherwise the paused daemon is primed
    (``prime_stream_output``) and probed again, with a short backoff, until
    it serves or the bound runs out — a slow stream URL can take a second or
    two before its decoder starts and the output can open. It gives up at
    once when priming cannot help: MPD stopped (nothing to play) or its
    control port unreachable.

    False is not a veto. The caller sends music_start anyway: the satellite
    retries a refused stream for a few seconds, and the music_ready
    fallback resumes MPD, which opens the output. Probes go to the control
    host (loopback: the stream port is published on every IPv4 address), so
    no DNS or LAN address is involved.
    """
    if settings.use_stubs:
        return True
    target = _stream_target(room_id, stream_url)
    if target is None:
        return False
    key, port = target
    host = settings.mpd_host
    if await probe_stream(host, port):
        return True

    budget = settings.music_stream_ready_timeout_sec if timeout is None else timeout
    loop = asyncio.get_running_loop()
    began = loop.time()
    deadline = began + max(0.0, budget)
    client = get_mpd_client_for(key)
    delay = 0.05
    primes = 0
    state = "?"
    while True:
        # Shielded: `pause 0` without its `pause 1` would leave the song
        # playing to nobody. A turn that cancels this wait (a wake, a
        # barge-in) must not be able to split the pair. And bounded by what
        # is left of the budget: a daemon that accepts the connection and
        # then says nothing (a frozen container — the client waits 5 s for
        # the hello and has no bound on a command after it) must not hold
        # the music_start past it. Timed out or cancelled, the prime carries
        # on by itself (its outcome is fetched and dropped when it lands).
        prime = asyncio.ensure_future(client.prime_stream_output())
        try:
            state = await asyncio.wait_for(
                asyncio.shield(prime),
                timeout=max(deadline - loop.time(), _PRIME_MIN_WAIT_SEC),
            )
        except asyncio.TimeoutError:
            prime.add_done_callback(_forget_result)
            log.warning(
                "music stream: room=%s MPD did not answer within %.1f s while "
                "opening its stream on :%d; the satellite will retry and the "
                "music_ready fallback resumes MPD",
                key, loop.time() - began, port,
            )
            return False
        except asyncio.CancelledError:
            prime.add_done_callback(_forget_result)
            raise
        except Exception as e:  # noqa: BLE001 — best-effort, see docstring
            log.warning(
                "music stream: room=%s MPD unreachable while opening its "
                "stream on :%d: %s", key, port, e,
            )
            return False
        primes += 1
        if state == "stop":
            log.warning(
                "music stream: room=%s stream on :%d is not serving and MPD "
                "is stopped; nothing to open", key, port,
            )
            return False
        if await probe_stream(host, port):
            log.info(
                "music stream: room=%s stream on :%d was not serving; opened "
                "it (MPD %s, %d prime(s), %.0f ms)",
                key, port, state, primes, (loop.time() - began) * 1000,
            )
            return True
        now = loop.time()
        if now >= deadline:
            log.warning(
                "music stream: room=%s stream on :%d still not serving after "
                "%.1f s (MPD %s, %d prime(s)); the satellite will retry and "
                "the music_ready fallback resumes MPD",
                key, port, now - began, state, primes,
            )
            return False
        await asyncio.sleep(min(delay, deadline - now))
        delay = min(delay * 2, 0.25)
