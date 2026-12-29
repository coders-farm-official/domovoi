"""Pydantic response models for the web backend.

These are the API contract — they end up in the auto-generated
OpenAPI spec (``python -m web.scripts.dump_openapi``), which client
work builds against. Listed here in one place so the contract stays
discoverable.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, FailFast, Field, field_validator, model_validator

from domovoi.config import Settings as _CoreSettings
from domovoi.models import MAX_CONFIG_CHANGES
from domovoi.up_next.service import ContextIn as UpNextContext

# The core default (not the live, possibly overridden, value): the OpenAPI
# dump must not depend on the machine that ran it.
_VOICE_MATCH_THRESHOLD_DEFAULT = _CoreSettings.model_fields[
    "voice_profile_match_threshold"
].default


# ─── Music ────────────────────────────────────────────────────────────────


class Track(BaseModel):
    id: int
    file_path: str
    title: str | None = None
    artist: str | None = None
    album: str | None = None
    duration_sec: int | None = None
    # Open enum (design §6.4): provider plugins register their own
    # source values ('upload', a plugin slug, ...); NULL = manual.
    source: str | None = None
    source_id: str | None = None
    musicbrainz_recording_id: str | None = None
    added_at: datetime
    added_via: Literal["voice", "manual"] | None = None
    enriched_at: datetime | None = None
    favorited: bool = False
    # Every artist the file credits (its ARTISTS tag and the like, V058),
    # in the file's order; [] when it credits nobody beyond ``artist``,
    # which stays the primary credit as before.
    artists: list[str] = Field(default_factory=list)
    # The cover's version (V059): moves whenever the track's art changes (a
    # Cover Art Archive write, its Undo, a rescan that finds the file or
    # its album-folder image changed). ``cover_url`` carries it as ``?v=``
    # so a cached picture is replaced exactly when there is a new one; the
    # route may still answer 404 (no art). The ``library.cover.changed``
    # realtime event names the tracks whose version moved.
    cover_v: int = 0
    cover_url: str | None = None
    # The file's genre tag as written (V050; several genres stay in one
    # string, as the file has them) and its year (the tag's, else
    # MusicBrainz's); null when the library has neither. The track drawer
    # shows them (MUS-23).
    genre: str | None = None
    year: int | None = None


class Playlist(BaseModel):
    """One row in the Playlists tab. ``is_virtual=True`` is the
    pinned-at-top "Favorites" entry — derived from
    ``library_tracks.favorited`` rather than a real ``playlists``
    row, so it can't be renamed or deleted from the dashboard."""
    id: int
    name: str
    track_count: int
    created_at: datetime | None = None
    is_virtual: bool = False
    description: str | None = None
    cover_color: str | None = None
    cover_emoji: str | None = None
    # Made from the music files (.m3u files, the songs' PLAYLIST tags; V058):
    # read-only in Domovoi, "Copy to a new playlist" to change it.
    imported: bool = False


class PlaylistCreate(BaseModel):
    """Create takes the same presentation fields PATCH edits, so the
    dashboard's new-playlist form posts once instead of create-then-edit
    (F-021)."""
    name: str = Field(..., min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    cover_color: str | None = Field(default=None, max_length=64)
    cover_emoji: str | None = Field(default=None, max_length=16)


class PlaylistPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    cover_color: str | None = Field(default=None, max_length=64)
    cover_emoji: str | None = Field(default=None, max_length=16)


class PlaylistReorder(BaseModel):
    """Full-order rewrite: the playlist's track_ids in the new order."""
    track_ids: list[int]


PLAYLIST_BULK_ADD_MAX = 500


class PlaylistTrackAdd(BaseModel):
    """Add one library song (``track_id``) or many at once (``track_ids``,
    in order, up to 500: "save the queue as a playlist" in one request
    instead of one per song). Exactly one of the two."""
    track_id: int | None = Field(default=None, ge=1)
    track_ids: list[int] | None = Field(default=None, min_length=1, max_length=PLAYLIST_BULK_ADD_MAX)

    @model_validator(mode="after")
    def _one_of(self) -> "PlaylistTrackAdd":
        if (self.track_id is None) == (self.track_ids is None):
            raise ValueError("send track_id or track_ids, not both")
        if self.track_ids is not None and any(t < 1 for t in self.track_ids):
            raise ValueError("track_ids must be library track ids")
        return self


class PlaylistBulkAdded(BaseModel):
    """What a bulk add did: songs appended, songs already in the playlist
    (or sent twice: saved once), ids the library doesn't have."""
    added: int
    duplicates: int
    missing: int


class TrackPatch(BaseModel):
    """Partial update for a ``library_tracks`` row: the ``favorited``
    flag, and the title / artist / album a person corrects from the
    track drawer (F-024). Only fields actually sent are written; a
    metadata edit also stamps ``enriched_at`` so the enricher's next
    sweep (which touches unenriched rows only) can't overwrite a hand
    correction."""
    favorited: bool | None = None
    title: str | None = Field(default=None, max_length=300)
    artist: str | None = Field(default=None, max_length=300)
    album: str | None = Field(default=None, max_length=300)


class LibraryPage(BaseModel):
    """One page of ``library_tracks`` plus the unbounded count that
    matches the active filters. ``total`` reflects ``q``/``source``;
    it's what the "showing N of M" caption reads. The paging fields are
    the shared contract (web/backend/api/paging.py): ``next_cursor`` is
    null on the last page; ``offset`` is echoed for an offset request."""
    total: int
    items: list[Track]
    limit: int | None = None
    offset: int | None = None
    has_more: bool = False
    next_cursor: str | None = None


class LibraryStats(BaseModel):
    """Aggregate snapshot of the whole library — computed server-side
    so the Stats tab never depends on what's loaded in memory."""
    total_tracks: int
    total_duration_sec: int
    by_added_via: dict[str, int]
    # Open-enum source buckets ('manual' bucket = NULL source). Feeds
    # the Library tab's data-driven source filter.
    by_source: dict[str, int] = {}
    enriched_count: int


# ─── Music: "also called" names (V019 library_aliases) ───────────────────


class LibraryAlias(BaseModel):
    """One other name for a library artist, album or song. ``can_remove``
    is for THE CALLER (an admin anything; a device the names it added;
    anyone a MusicBrainz name). ``added_by`` is "admin", the adding
    device's name, "voice in <room>" or "MusicBrainz" — never another
    device's raw id."""
    id: int
    alias: str
    alias_key: str
    target_type: Literal["artist", "album", "track"]
    target_key: str | None = None
    target_name: str
    target_artist_key: str | None = None
    target_track_id: int | None = None
    source: Literal["manual", "voice", "musicbrainz"]
    created_by_kind: Literal["admin", "device", "voice", "system"]
    added_by: str
    created_at: datetime | None = None
    suppressed: bool = False
    can_remove: bool = False


class LibraryAliasPage(BaseModel):
    items: list[LibraryAlias]
    total: int


class LibraryAliasCreate(BaseModel):
    """``POST /api/music/aliases``. Name the target by ``target_name``
    (artist / album — an album may add ``target_artist_name`` to pin it to
    that artist's album) or ``target_track_id`` (a song). ``replace=true``
    answers "yes" to the 409's "replace it?"."""
    alias: str = Field(min_length=1, max_length=500)
    target_type: Literal["artist", "album", "track"]
    target_name: str | None = Field(default=None, max_length=500)
    target_artist_name: str | None = Field(default=None, max_length=500)
    target_track_id: int | None = None
    replace: bool = False


class LibraryAliasShadow(BaseModel):
    type: Literal["artist", "title", "album"]
    name: str


class LibraryAliasAddResult(BaseModel):
    """201 (``added`` / ``replaced``) or 200 (``exists``). ``shadows``
    names the OTHER library names this alias now plays instead of."""
    status: Literal["added", "exists", "replaced"]
    alias: LibraryAlias
    shadows: list[LibraryAliasShadow] = []


class TrackAliasSong(BaseModel):
    id: int
    title: str
    aliases: list[LibraryAlias]


class TrackAliasArtist(BaseModel):
    name: str
    key: str
    # True for the whole multi-artist credit ("Earth, Wind & Fire"), shown
    # before its parts so a band can be named as one.
    credit: bool = False
    aliases: list[LibraryAlias]


class TrackAliasAlbum(BaseModel):
    name: str
    key: str
    artist_key: str | None = None
    artist_name: str | None = None
    aliases: list[LibraryAlias]


class TrackAliases(BaseModel):
    """The track drawer's "also called" lists in one call."""
    track: TrackAliasSong
    artists: list[TrackAliasArtist]
    album: TrackAliasAlbum | None = None


class AliasFetchStatus(BaseModel):
    enabled: bool | None = None
    state: str = "unknown"
    artists_total: int = 0
    checked: int = 0
    matched: int = 0
    no_match: int = 0
    ambiguous: int = 0
    errors: int = 0
    aliases_added: int = 0
    last_lookup_at: datetime | None = None
    last_error: str | None = None


class AliasStatus(BaseModel):
    """``GET /api/music/aliases/status`` — the Stats tab's card."""
    household: int
    musicbrainz: int
    suppressed: int
    fetch: AliasFetchStatus


class NowPlayingSong(BaseModel):
    file: str
    title: str | None = None
    artist: str | None = None
    album: str | None = None
    duration_sec: int | None = None


class NowPlayingListener(BaseModel):
    """A phone listening along to a room's music (1.5.0, V089): it plays
    the room's stream itself. ``name`` is the device's name, else
    "A phone"."""
    device_id: str
    name: str


class NowPlayingGroup(BaseModel):
    """The shared queue a room hears (a group, V060): its player is the
    host's (``host_room``), heard in every room of ``rooms`` (host first).
    ``name`` is the named group's ("Upstairs"), "Everywhere", or null for
    rooms joined one by one. ``id`` is the shared queue's (for
    ``POST /api/music/groups/shared/{id}/end``)."""
    id: str
    name: str | None = None
    host_room: str
    rooms: list[str]
    group_id: int | None = None
    everywhere: bool = False
    #: The phones listening along to the host's player.
    listeners: list[NowPlayingListener] = Field(default_factory=list)


class NowPlaying(BaseModel):
    room_id: str
    state: Literal["play", "pause", "stop"]
    song: NowPlayingSong | None = None
    elapsed_sec: float | None = None
    stream_url: str | None = None
    # Whether the currently-playing item is favorited. For local files
    # this is the matching library_tracks row's ``favorited`` flag.
    # Always ``False`` when nothing is playing, when the song doesn't
    # match a known row, or for external streams (provider plugins own
    # richer favorite state on their own pages).
    favorited: bool = False
    # The matching library_tracks id when the playing file resolves to a
    # library row (same match as ``favorited``), else null. Lets clients
    # — the kiosk display page especially — build the
    # ``/api/music/library/{track_id}/cover`` art URL. Streams have none.
    track_id: int | None = None
    # Generic now-playing SOURCE STAMP (design §4.7). A provider plugin
    # stamps a room when it starts playback; the dashboard renders a
    # provider-agnostic "open source ↗" pill from ``source_url`` when
    # the stamp supplies one. Freshness-checked against MPD's
    # currentsong so a stale stamp from a prior provider play doesn't
    # leak through after a library track takes over the room.
    source: str | None = None
    source_url: str | None = None
    source_ref: str | None = None
    # MPD songid of the playing queue entry — the key the room-queue
    # provenance table is on, so the card and the queue agree on which
    # entry they're talking about. Null when nothing is playing.
    song_id: int | None = None
    # Name of the device that added this entry to the room's queue, when we
    # have a record of it. Null for voice-added entries, casts that predate
    # the feature, and anything that reached MPD from outside Domovoi — the
    # UI renders nothing rather than guessing.
    added_by: str | None = None
    # The shared queue this room hears, or null. A member room's card is
    # its host's song (state, song, elapsed, stream_url are the host's).
    group: NowPlayingGroup | None = None
    # The phones listening along to what this room hears (its own player,
    # or its shared queue's host's), in the order they joined. Named only
    # to a caller holding a household credential, like ``added_by``.
    listeners: list[NowPlayingListener] = Field(default_factory=list)


class FavoriteNowPlayingResult(BaseModel):
    """Result of favoriting whatever is currently playing in a room.

    ``kind`` tells the dashboard what happened so it can render the
    appropriate toast: ``library`` = an existing library row's flag was
    flipped (returns ``track_id``); ``acquisition`` = an external
    stream was queued into the generic media-acquisition queue
    (returns ``acquisition_id`` + the core's user-facing ``message``,
    which carries the graceful-absence copy when no provider plugin is
    installed)."""
    kind: Literal["library", "acquisition"]
    title: str | None = None
    artist: str | None = None
    track_id: int | None = None
    acquisition_id: int | None = None
    already_favorited: bool = False
    message: str | None = None


# ─── People ───────────────────────────────────────────────────────────────


class Person(BaseModel):
    id: int
    name: str
    created_at: datetime
    last_seen_at: datetime | None = None
    notes: str | None = None
    voice_profile_count: int = 0
    presence_tier: Literal["low", "medium", "high"] = "high"
    # How many OTHER people have this name (case and surrounding space
    # aside). Voice enrolment makes a second person with a name only on
    # purpose (a "no" to "I already know someone called X. Is that you?");
    # an install may also hold some from before that rule. Voice ID won't
    # guess between them when the name is said, and the People page says
    # so until one is renamed or removed.
    namesakes: int = 0
    # How many phones and browsers say "this is me" for this person
    # (devices.owner_person_id; claimed on the People page or in the app).
    # Their listens, and later their favourites, are this person's.
    device_count: int = 0
    # Their voice samples went with the speaker model 1.3.0 replaced (V061)
    # and they have none of the current one: nobody is named by a voice
    # until it says "my name is …" again, and the People page asks them to.
    voice_relearn: bool = False


class VoiceIdStatus(BaseModel):
    """``GET /api/people/voice-id``: whether voice ID can recognize anyone
    on this server. ``problem``: why not, in words for the household
    (None when ``ready``). ``relearn``: how many people need to say "my
    name is …" again after the 1.3.0 speaker-model change."""
    ready: bool
    problem: str | None = None
    relearn: int = 0


class PersonRename(BaseModel):
    # What voice ID will call them. Kept to the length an enrolment takes
    # (handlers/voice_profile.py _clean_name); surrounding space is dropped.
    name: str = Field(min_length=1, max_length=60)


class VoiceRoom(BaseModel):
    """Whether one room knows a person's voice (``GET /api/people/{id}/
    voice-rooms``). A room recognizes a voice best from a sample heard in
    that room (domovoi/voice_identifier.py, ``room_person_scores``).
    ``current``: a satellite sample from this room, of the current speaker
    model."""
    room_id: str
    current: bool = False


class VoiceProfile(BaseModel):
    id: int
    person_id: int
    model: str
    enrolled_at: datetime
    room_id: str | None = None
    sample_seconds: float | None = None
    # Which set the sample is in (V026): "satellite" (heard by a room's
    # satellite) or "phone" (said into the app's chat mic). Satellites
    # match only satellite samples; a phone turn matches phone samples
    # first.
    source: str = "satellite"
    # Whether the sample is not the person's own voice (V029, delta review
    # S1): added because somebody said their name and "yes", or learned
    # by a room from a voice recognized only through such a sample.
    # "Forget me" from a voice that doesn't match the person's own removes
    # only these. ``claimed_at`` is when the claim was made (the claim's
    # own time for a learned one).
    claimed: bool = False
    claimed_at: datetime | None = None
    # Admin callers only (Bearer, the dashboard cookie, or before setup);
    # None for everyone else. ``claim_room``: where the yes was said (a
    # room, or a phone's own id). ``claimed_by_*``: who that voice was
    # recognized as then (None: an unknown voice). ``claim_of``: the
    # claim a learned sample stands on.
    claim_room: str | None = None
    claimed_by_person_id: int | None = None
    claimed_by_name: str | None = None
    claim_of: int | None = None


# ─── Profile personalization ─────────────────────────────────────

class Memory(BaseModel):
    id: int
    person_id: int
    body: str
    topic: str | None = None
    source: Literal["explicit", "implicit", "manual"]
    status: Literal["active", "pending", "rejected"]
    created_at: datetime


class MemoryCreate(BaseModel):
    body: str
    topic: str | None = None


class MemoryPatch(BaseModel):
    status: Literal["active", "pending", "rejected"] | None = None
    body: str | None = None
    topic: str | None = None


class Favorite(BaseModel):
    id: int
    person_id: int
    kind: str
    value: str
    rank: int = 0


class FavoriteCreate(BaseModel):
    kind: str
    value: str
    rank: int = 0


class PreferencesPatch(BaseModel):
    # JSONB merge — each key in `set` is written, each key in
    # `unset` is removed. Lets the web UI submit add/remove in one
    # round-trip without read-modify-write on the client.
    set: dict[str, object] = {}
    unset: list[str] = []


class DenylistEntry(BaseModel):
    id: int
    denylisted_at: datetime
    notes: str | None = None


# ─── Sessions / Conversations ─────────────────────────────────────────────


class Session(BaseModel):
    id: str
    room_id: str | None = None
    started_at: datetime
    last_activity: datetime
    person_id: int | None = None
    intent_count: int = 0


class VoiceMatchInfo(BaseModel):
    # An f-string ``__doc__`` (pydantic reads it as the schema description)
    # so the default threshold quoted here is the config's own, never a copy.
    __doc__ = f"""How voice identification scored a satellite turn (V049). ``outcome``:
    "confident" | "match" (somebody was named) | "ambiguous" (two people too
    close to tell apart: nobody named) | "no_match" (the closest was under
    the threshold) | "too_short" (the recording was too short to embed) |
    "no_embedding" (the embedder gave nothing) | "no_samples" (nobody
    enrolled yet) | "timeout" | "denylist" (an opted-out voice) | "error".
    The closest person and the runner-up with their scores (cosine, 0..1;
    the match threshold is ``voice_profile_match_threshold``,
    {_VOICE_MATCH_THRESHOLD_DEFAULT} by default) are set for the first four
    and "noisy" (music or a TV under the voice: scored, nobody named;
    1.3.0); a person since forgotten reads null. Names are the people's current names."""
    outcome: str
    best_person_id: int | None = None
    best_name: str | None = None
    best_score: float | None = None
    runner_up_person_id: int | None = None
    runner_up_name: str | None = None
    runner_up_score: float | None = None


class ConversationTurn(BaseModel):
    id: int
    session_id: str | None = None
    at: datetime
    room_id: str | None = None
    user_text: str | None = None
    assistant_text: str | None = None
    matched_handler: str | None = None
    matched_path: str | None = None
    # What opened the mic: "wake_word" | "barge_in" | "followup" |
    # "push_to_talk". None for rows written before V011 and for turns that
    # never came from a satellite mic. Surfaced so a turn that looks wrong
    # can be traced to its origin without inferring it from timestamps.
    utterance_trigger: str | None = None
    # Where the turn got to (V043, domovoi/turn_history.py): "answered";
    # "pending" (said, the reply still being worked out); "no_answer" (it
    # ended with none: see `no_answer_reason`); "unheard" (speech
    # recognition failed or timed out — `user_text` is "" and `audio_ms`
    # says how long the recording was). Rows from before V043 read
    # "answered". A pending row older than PENDING_STALE_SEC reads
    # "no_answer" with no reason: its turn never finished.
    status: str = "answered"
    # For no_answer / unheard: "timed_out" | "error" | "interrupted" |
    # "disconnected" (the room's connection closed mid-turn, 1.6.0) |
    # "restarted" | "speech_off" | "overheard" (a long capture left
    # unanswered on purpose as background talk); None otherwise.
    no_answer_reason: str | None = None
    # The request's recording length in milliseconds (a satellite's turns
    # from V043 on); None otherwise.
    audio_ms: int | None = None
    # The wake word's peak score, 0..1 (V044; satellites from 2026-11-09,
    # wake-word turns only); None otherwise.
    wake_score: float | None = None
    # Which of the room's wake words opened the mic (V063; satellites from
    # 1.4.0, wake-word turns only); None otherwise.
    wake_word: str | None = None
    # Its display name ("Domovoi", a trained word's name).
    wake_word_name: str | None = None
    # How voice identification scored the turn (V049; satellite turns from
    # 2026-11-11). Admins only (web/backend/voice_match.py): null for every
    # other caller, for older rows and for turns not from a satellite.
    voice_match: VoiceMatchInfo | None = None
    # Rooms with several satellites (V073, 1.5.0): the device that owned
    # the turn and the one whose microphone was transcribed (the one that
    # heard the person best). None for older rows.
    satellite_id: str | None = None
    mic_satellite_id: str | None = None
    # The room's name and the transcribed mic's display name ("Kitchen
    # phone"): set when the room has several satellites or the mic was
    # not the turn's owner, for "Answered in the Kitchen. Heard best by
    # Kitchen phone." None otherwise.
    room_name: str | None = None
    heard_by: str | None = None


class RecentlyPlayed(BaseModel):
    """One row of a room's play history (media_plays). ``source`` is an
    open enum — library, playlist, plus whatever provider plugins
    record. ``in_library`` is true when an external play already has a
    matching library_tracks row (by ``source``/``source_id``); the
    drawer offers "+ add" only when ``can_add`` (an external play with
    enough metadata to queue a generic acquisition, and not already in
    the library)."""
    id: int
    room_id: str | None = None
    source: str
    title: str | None = None
    artist: str | None = None
    channel: str | None = None
    external_id: str | None = None
    url: str | None = None
    started_at: datetime
    in_library: bool = False
    can_add: bool = False
    # The library song this play was, while the library still has it
    # (media_plays.library_track_id): the drawer offers "play next" /
    # "add to queue" on it (P5). Null for streams, podcasts and plugins.
    track_id: int | None = None


# ─── Satellites ───────────────────────────────────────────────────────────


class WifiStatus(BaseModel):
    rx_mbits: float | None = None
    tx_mbits: float | None = None
    ssid: str | None = None
    # 2026-10-12: received signal strength at the satellite (dBm, -120..0),
    # the dashboard's main Wi-Fi indicator; null from an older satellite,
    # which keeps the rate display. `mode` is "ap" when the radio is
    # hosting the setup hotspot instead of being on the house network.
    signal_dbm: float | None = None
    mode: str | None = None


class MpdPorts(BaseModel):
    control: int
    http: int


class SatelliteDisplay(BaseModel):
    """Screen/kiosk state a video satellite reports via display_status:
    panel power, kiosk-browser liveness, backlight percent (null when the
    hardware exposes none — HDMI monitors typically don't), and the
    configured idle behavior. Null field-wise until the device reports."""

    on: bool | None = None
    kiosk_alive: bool | None = None
    brightness: int | None = None
    idle_mode: str | None = None


class SatelliteUpgrade(BaseModel):
    """A code upgrade the Domovoi server asked this satellite for, from the
    request until a while after it ended (domovoi/satellite_upgrades.py).
    ``state``: ``running`` (asked, not back yet: the Upgrade button stays
    locked), ``done`` (back on ``expected_sha``), ``rolled_back`` (back on
    another version, ``back_sha``: the new code did not stay up) or
    ``no_news`` (never came back with an answer by ``deadline_at``; a sync
    that fails before the restart leaves the satellite on its old code
    without a word, and its log says why). Kept a plain str so a new state
    never breaks deserialization."""

    state: str
    expected_sha: str | None = None
    from_sha: str | None = None
    back_sha: str | None = None
    started_at: datetime | None = None
    deadline_at: datetime | None = None
    finished_at: datetime | None = None


class SatellitePairing(BaseModel):
    """WS pairing status for a room (V002). ``paired`` is whether a
    ``satellite_pairings`` row exists (the room has claimed its token,
    trust-on-first-use); ``paired_at`` / ``last_seen_at`` are that row's
    timestamps. An unpaired room reports ``paired=False`` with null times —
    it still accepts a tokenless satellite unless strict pairing is on."""

    paired: bool = False
    paired_at: datetime | None = None
    last_seen_at: datetime | None = None


class SatelliteDevice(BaseModel):
    """One satellite of a room (1.5.0: a room may hold several), for the
    drawer's device picker: its Diagnostics checks and support session are
    addressed to it by ``satellite_id``. Every field but the id and name is
    about the CONNECTED device (false while it is offline), except
    ``support_allowed`` / ``support_key_pinned``, which are stored."""

    satellite_id: str
    name: str | None = None
    connected: bool = False
    diagnostics: bool = False
    support_allowed: bool = False
    support_shell: bool = False
    support_key_pinned: bool = False
    support_key_changed: bool = False
    # THIS device's board and the abilities its hello declared (live; the
    # board falls back to the stored one). supports null: not connected,
    # or it declared none (a Pi, which does everything; a phone board with
    # null offers no Restart or config). The row's own `board`/`supports`
    # are the room speaker's, for older readers.
    board: str | None = None
    supports: list[str] | None = None


class Satellite(BaseModel):
    room_id: str
    # "waiting" = adopted (satellites row exists) but never connected — no
    # mpd_rooms row yet, so mpd_ports/now_playing are null.
    status: Literal["online", "offline", "waiting"]
    # When the MPD row was last (re)allocated: set when the room was first
    # provisioned, and again only when a core process met the room without
    # its ports cached, which warm_known_rooms() at every boot prevents. So
    # it is NOT when the satellite was last seen (an offline card read
    # "19d ago" on 2026-10-14 for rooms heard minutes before the core
    # froze). Kept for compatibility; show ``last_seen_at``.
    last_connected_at: datetime | None = None
    # When this room was last heard from: its newest minute-by-minute health
    # sample (V022), its last accepted paired hello (satellite_pairings), or
    # the MPD row's time, whichever is latest.
    last_seen_at: datetime | None = None
    wifi: WifiStatus | None = None
    now_playing: NowPlaying | None = None
    active_session_id: str | None = None
    mpd_ports: MpdPorts | None = None
    version: str | None = None
    # Two-way drop-in (Feature 4). ``full_duplex`` is whether this room's
    # board has on-chip AEC (only XVF3800 rooms can do drop-in without an
    # echo howl) — the UI offers drop-in only between full-duplex rooms.
    # ``in_call_with`` is the peer room_id when this satellite is currently
    # in a live drop-in, else None (drives the Hang-up affordance).
    full_duplex: bool = False
    in_call_with: str | None = None
    # ``ringing_person``: the room is ringing someone's phone and no call
    # is open yet (drives Hang up during the ring).
    ringing_person: bool = False
    # Active TTS voice the satellite reports speaking in (voice_status); None =
    # registry default. The room's config.toml/sidecar drives this, so it
    # surfaces here (the Settings tab can't show a sidecar-overridden voice).
    voice: str | None = None
    # True when the server keeps this room's voice (a phone in room mode:
    # its hello's `supports` leaves out "voice"; offline, its board): the
    # drawer's picker then works offline too and offers the server's own
    # voice. False: the satellite keeps its own (a Pi), changed while online.
    voice_on_server: bool = False
    # Master output volume (0-100) the satellite reports via volume_status, or
    # None when it hasn't reported one yet (or its board has no output mixer
    # control). Drives the overview tab's volume slider.
    volume: int | None = None
    # WS pairing status (V002): whether this room has claimed a pairing token
    # and, if so, when. Read from the shared Postgres directly (the web
    # process reads the same DB), so it's fresh even for an offline room.
    pairing: SatellitePairing = SatellitePairing()
    # Satellite kind — "voice" (default) or "video" (screen-bearing kiosk
    # build). Kept a plain str (registered_values open enum, not a Literal)
    # so future types don't break deserialization. Resolved DB-row-first
    # (explicit adoption/hello writes) with the live snapshot as fallback.
    sat_type: str = "voice"
    # Whether the satellite's voice-input stack is running (hello frame);
    # false on mic-less builds — gates mic-dependent UI (drop-in, wake
    # recording). Defaults true for offline rooms (unknown until connect).
    mic_enabled: bool = True
    # Optional physical-room grouping label ("Living Room") from the
    # satellites inventory table; null = ungrouped. Server-side metadata
    # only — never sent to the device.
    room_label: str | None = None
    # Hardware description from adoption ("Raspberry Pi Zero 2 W Rev 1.0");
    # null for satellites that predate the inventory table.
    hardware: str | None = None
    # When the USB-adoption flow claimed this device; null = self-registered.
    adopted_at: datetime | None = None
    # Screen/kiosk state (video satellites, from the live snapshot) — null
    # for voice satellites and for offline rooms.
    display: SatelliteDisplay | None = None
    # Whether this room is keeping its command recordings for tuning (V016:
    # an admin opted it in, and an admin credential exists — what the core
    # acts on), and since when. Open like the rest of this row on
    # purpose: anyone in the house can see that a room is recording, which
    # is what the dashboard's "recording commands for tuning" marker shows.
    # The recordings themselves are admin-only (/api/captures).
    capture_commands: bool = False
    capture_since: datetime | None = None
    # The per-satellite setting "Only reminders for this device" (V018
    # timer_own_only_rooms): true = this room announces only the timers
    # and reminders set on it; false (the default) = every room's, named
    # by the room they came from. Open like the rest of the row: it says
    # how a room behaves, not what anybody said. False when V018 is missing.
    timers_own_only: bool = False
    # Spare-device satellites (S0, 2026-10-12). ``board``: the hardware kind
    # the device named in its hello ("linux_pc", "android_room"), kept in the
    # inventory row so an offline device still shows it; USB adoption writes
    # a Pi's (e.g. "raspberry_pi_zero_2_w"). Null when nothing named one.
    # ``supports``: the abilities the CONNECTED device declared in its hello
    # (domovoi/satellite_abilities.py) — the dashboard offers only those
    # actions. Null for a device that sent no list (every Pi: everything, as
    # before) and for an offline room.
    board: str | None = None
    supports: list[str] | None = None
    # The CONNECTED device declared ``diagnostics`` (1.5.0): it answers the
    # read-only probes, so the drawer offers its Diagnostics tab. False
    # offline and for a device that didn't declare it (every older one).
    diagnostics: bool = False
    # Support sessions (1.5.0): the "Allow support sessions" switch (off by
    # default) and whether the CONNECTED device declared support_shell (a
    # Pi on a prepared card whose account can't use sudo).
    support_allowed: bool = False
    support_shell: bool = False
    # Whether a support key is pinned for the device (at its pairing's
    # approval, or by the switch for one paired before that): when not,
    # turning the switch on trusts the key it presents then, and the
    # dashboard's confirm dialog says so. ``support_key_changed``: the
    # CONNECTED device presents a key other than the pinned one (no
    # support sessions until it is re-paired; voice use is unaffected).
    support_key_pinned: bool = False
    support_key_changed: bool = False
    # Whether the CONNECTED satellite declared mic_dsp (an XVF3800 with
    # xvf_host, 1.4.1): only then does its Settings tab offer the admin
    # Microphone DSP presets (GET/POST /api/satellites/{room}/mic_dsp).
    mic_dsp: bool = False
    # The room's connected satellites that declared mic_dsp, by satellite id
    # (1.5.0: a shared room may hold several XVF3800s, each with its own
    # presets at /api/satellites/{satellite_id}/mic_dsp). ``mic_dsp`` is
    # whether this list is non-empty.
    mic_dsp_satellites: list[str] = Field(default_factory=list)
    # The room's satellites (1.5.0), by id, each with its own diagnostics
    # and support-session facts (SatelliteDevice). The drawer shows a device
    # picker when there is more than one; empty from an older server, and
    # then everything above is about the room's speaker, as before.
    devices: list[SatelliteDevice] = Field(default_factory=list)
    # A code upgrade under way or just finished (SatelliteUpgrade), from the
    # Domovoi server snapshot; null when there is none. While ``state`` is
    # ``running`` the dashboard and the app keep the room's Upgrade button
    # locked, across a reload, and the server refuses a second one (409).
    upgrade: SatelliteUpgrade | None = None
    # Stored settings the CONNECTED satellite could not use and replaced with
    # its profile's default at load (2026-10-13), e.g. "music device setting
    # ignored: not a plain ALSA name". Null when none, or offline.
    settings_ignored: list[str] | None = None
    # The wake word this room answers to: the openWakeWord slug it named in
    # its last hello ("hey_jarvis", or a trained word's slug), kept by the
    # Domovoi server after a disconnect; null until it has connected since
    # the server started. ``wake_phrase``: a trained word's phrase from the
    # registry (null for the built-in words). The user manual says these.
    wake_word: str | None = None
    wake_phrase: str | None = None
    # Which word the room wakes on, by name, for the room's card and drawer
    # ("Wakes on: Domovoi"): the model the room device reported loading, else
    # the server's record of the word it gave the room (RoomWakeWord).
    wakes_on: RoomWakeWord | None = None
    # A phone room's battery (domovoi/room_battery.py, V040): its last
    # report, kept after it goes offline. Null for every other room (a Pi
    # has no battery; a laptop's stays on its Health card).
    battery: RoomBattery | None = None


class RoomWakeWordItem(BaseModel):
    """One of a room's wake words (V063). ``running``: the room's device is
    listening for it (false: the server gave it, but the device runs fewer
    words or hasn't loaded it yet)."""
    slug: str
    name: str
    running: bool = True


class RoomWakeWord(BaseModel):
    """Which wake word a room answers to (domovoi/wake_default.py
    ``room_word``). ``source``: ``device`` — the model the room device
    reported loading (its health sample, else its hello); ``assigned`` /
    ``chosen`` — no report, the household default the server gave it / the
    word an admin pushed; ``pending`` — it is waiting for this word's model;
    ``unknown`` — nothing says (a room older than the household default, on
    software that doesn't report its word): ``name`` is null and ``text``
    says so. ``pending_*``: the word a room that reports its own is still
    waiting to be given. ``text``: the line the dashboard shows after
    "Wakes on:"."""
    slug: str | None = None
    name: str | None = None
    source: Literal["device", "assigned", "chosen", "pending", "unknown"] = "unknown"
    pending_slug: str | None = None
    pending_name: str | None = None
    text: str
    # Several words per room (1.4.0, V063): the room's words, main word
    # first; how many its device said it can run (null: it never said, an
    # older device, which runs one), what it runs (``limit``), and the most
    # a room may have (``max_words``).
    words: list[RoomWakeWordItem] = Field(default_factory=list)
    device_max: int | None = None
    limit: int = 1
    max_words: int = 5


class RoomBattery(BaseModel):
    """A phone room's last battery report and what the dashboard makes of
    it. ``low``: a low-battery warning is open and the room's "Notify when
    the battery is low" is on. ``probably_out``: the room is offline and its
    last report was at 5 % or less, off its charger."""

    percent: int | None = None
    charging: bool | None = None
    on_power: bool | None = None
    reported_at: datetime | None = None
    low: bool = False
    probably_out: bool = False


Satellite.model_rebuild()


class RoomBatteryWarning(BaseModel):
    """An open low-battery warning: what the phones' notification says."""

    id: int
    room_id: str
    name: str
    threshold: int
    percent: int
    text: str
    created_at: datetime | None = None


class RoomBatteryWarnings(BaseModel):
    warnings: list[RoomBatteryWarning] = Field(default_factory=list)


class RoomBatteryAlerts(BaseModel):
    """A phone room's two switches. ``say``: "Say when the battery is low"
    (the room says it out loud). ``notify``: "Notify when the battery is
    low" (the dashboard's notice and the phones' notification). Both on by
    default."""

    room_id: str
    say: bool = True
    notify: bool = True


class RoomBatteryAlertsUpdate(BaseModel):
    """``PUT /api/satellites/{room_id}/battery-alerts`` body: either or both."""

    model_config = ConfigDict(extra="forbid")

    say: bool | None = Field(None, strict=True)
    notify: bool | None = Field(None, strict=True)


class RoomQuietHours(BaseModel):
    """A room's quiet-hours choice (domovoi/quiet_hours.py): ``house``
    (the house's hours, Settings → Voice & speech), ``custom`` (``start``
    to ``end``, "HH:MM") or ``off``."""

    room_id: str
    mode: str = "house"
    start: str | None = None
    end: str | None = None


class RoomQuietHoursUpdate(BaseModel):
    """``PUT /api/satellites/{room_id}/quiet-hours`` body."""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["house", "custom", "off"]
    start: str | None = Field(None, max_length=5)
    end: str | None = Field(None, max_length=5)


# ─── Notes / Timers ───────────────────────────────────────────────────────


class VoiceNote(BaseModel):
    id: int
    room_id: str | None = None
    body: str
    captured_at: datetime


class Timer(BaseModel):
    id: int
    expires_at: datetime
    # When it was set: with expires_at, the full length of the timer, so a
    # page can draw how much of it has run. Every row has one (the column
    # is NOT NULL); optional here only for the shape's sake.
    created_at: datetime | None = None
    label: str | None = None
    message: str | None = None  # non-null = reminder
    room_id: str | None = None  # null = set somewhere with no room
    is_reminder: bool = False
    # True when this reminder's words (``message`` and ``label``) were held
    # back because the caller holds no household credential (rule M1,
    # docs/SECURITY_PRIVACY.md). Never true for a plain timer.
    masked: bool = False


class TimerFireDelivery(BaseModel):
    """One room's announcement of a fire. ``detail`` is a reason code
    (``offline``, ``capturing``, ``forced_over:followup``, ``tts_failed``,
    ``acknowledged:kitchen`` ...), never speech."""

    room_id: str
    is_origin: bool = False
    outcome: str  # pending | sending | spoken | interrupted | failed | offline | busy_timeout | cancelled
    detail: str | None = None
    finished_at: datetime | None = None


class TimerFire(BaseModel):
    """A timer or reminder that went off (V018 ``timer_fires``), and where
    it was announced. ``room_id`` is the room it was SET in (null = set
    with no room). ``deliveries`` lists the origin room first, then the
    other rooms A→Z; ``heard_in`` is the rooms that heard it, same order.
    ``summary`` is computed by the server ("heard in garage, kitchen ·
    still announcing") and shown verbatim. The words the core spoke are
    never part of this shape.

    To a caller with no household credential (rule F1) a fire comes cut
    down: ``deliveries`` ``[]``, ``acked_at`` / ``acked_by`` /
    ``settled_at`` null, no `` · stopped in …`` in ``summary``, and a
    reminder's words masked (rule M1)."""

    id: int
    timer_id: int
    kind: Literal["timer", "reminder"]
    is_reminder: bool = False
    label: str | None = None
    message: str | None = None
    masked: bool = False
    room_id: str | None = None
    created_at: datetime | None = None
    due_at: datetime
    fired_at: datetime
    settled_at: datetime | None = None
    acked_at: datetime | None = None
    acked_by: str | None = None
    heard_in: list[str] = Field(default_factory=list)
    summary: str = ""
    deliveries: list[TimerFireDelivery] = Field(default_factory=list)


class TimerList(BaseModel):
    """Every timer and reminder in the house, soonest first.

    ``server_now`` is the database clock at the moment of the read — the
    clock that decides when a timer fires — so a page counts down against
    the server rather than a phone whose clock is minutes off.

    ``fires`` is what went off in the last 10 minutes (newest first, at
    most 20) — the source of Home's "done · kitchen" lines. ``null`` means
    the server keeps no fire history (V018 missing): a client falls back to
    its own behaviour. ``[]`` means nothing fired lately. Without a
    household credential each fire comes cut down as on
    ``GET /api/timers/fires`` (rule F1)."""

    server_now: datetime
    timers: list[Timer]
    fires: list[TimerFire] | None = None


class TimerFireList(BaseModel):
    """``GET /api/timers/fires``: fire history plus the database clock.

    ``window_sec`` says how far back this answer could reach: ``null`` —
    the whole kept history (the caller holds a household credential);
    a number — only fires from that many seconds back (no credential:
    600, and each fire cut to what Home draws, rule F1 in
    docs/SECURITY_PRIVACY.md). It depends only on who asked, never on the
    data, so an empty windowed answer says nothing about older fires —
    and a client must not read it as "the history is empty"."""

    server_now: datetime
    fires: list[TimerFire]
    window_sec: int | None = None


class TimerAnnouncements(BaseModel):
    """A room's "Only reminders for this device" setting. ``since`` is
    when it was turned on (null while off)."""

    room_id: str
    own_only: bool = False
    since: datetime | None = None


class TimerAnnouncementsUpdate(BaseModel):
    """``PUT /api/satellites/{room_id}/timer-announcements`` body."""

    model_config = ConfigDict(extra="forbid")

    own_only: bool = Field(..., strict=True)


# ─── Calendar ─────────────────────────────────────────────────────────────


class CalendarEvent(BaseModel):
    id: int
    title: str
    starts_at: datetime
    ends_at: datetime | None = None
    location: str | None = None
    description: str | None = None
    source: str | None = None
    external_id: str | None = None
    last_synced_at: datetime | None = None
    # 1.3.0 (V055). An all-day event's bounds are its local midnights,
    # written with the household's offset so the text carries the date.
    all_day: bool = False
    # The calendar it comes from (a link or a phone), None for the
    # household's own; such an event is read_only.
    calendar_id: int | None = None
    calendar_name: str | None = None
    calendar_color: str | None = None
    calendar_kind: str | None = None
    owner_name: str | None = None
    read_only: bool = False
    # A private event a phone shared as busy: ``title`` is "Busy", no place.
    busy: bool = False
    # The same event (same iCalendar UID and start) from other calendars,
    # listed once: the other calendars' names ("Family · Galaxy").
    also_in: list[str] = Field(default_factory=list)


class CalendarSource(BaseModel):
    """A calendar the house reads from elsewhere (``GET /api/calendar/sources``).
    A link's address is never here: ``url_display`` is its host and "…"."""

    id: int
    kind: Literal["link", "phone"]
    name: str
    color: str
    person_id: int | None = None
    owner_name: str | None = None
    url_display: str | None = None
    # A phone's device id: admins only (None for everyone else).
    device_id: str | None = None
    device_name: str | None = None
    # No longer returned (always None): kept so older clients still parse.
    account_name: str | None = None
    event_count: int = 0
    last_refreshed_at: datetime | None = None
    last_attempt_at: datetime | None = None
    next_refresh_at: datetime | None = None
    last_error: str | None = None
    last_error_words: str | None = None
    # ``stale``: a phone not heard from for a day (it sends every 6 h).
    status: Literal["ok", "error", "waiting", "internet_off", "stale"] = "ok"
    # A phone's calendar leaves the house at this time unless it sends again.
    expires_at: datetime | None = None


class CalendarSourceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(..., min_length=1, max_length=2048)
    name: str = Field(..., min_length=1, max_length=80)
    color: str | None = Field(default=None, max_length=7)
    person_id: int | None = None


class CalendarSourcePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=80)
    color: str | None = Field(default=None, max_length=7)
    person_id: int | None = None
    url: str | None = Field(default=None, min_length=1, max_length=2048)


class CalendarSourceRefresh(BaseModel):
    source: CalendarSource
    ok: bool
    events: int | None = None


class PhoneCalendarEvent(BaseModel):
    uid: str = Field(..., min_length=1, max_length=300)
    title: str | None = Field(default=None, max_length=200)
    starts_at_ms: int
    ends_at_ms: int | None = None
    all_day: bool = False
    location: str | None = Field(default=None, max_length=200)
    # Optional (V057). The event's iCalendar UID (CalendarContract UID_2445):
    # the same event shared by two phones is listed once.
    ical_uid: str | None = Field(default=None, max_length=300)
    # A private or confidential event: stored and shown as "Busy", with no
    # title or place (whatever is sent in them is dropped).
    busy: bool = False


class PhoneCalendar(BaseModel):
    calendar_id: str = Field(..., min_length=1, max_length=200)
    name: str = Field(..., min_length=1, max_length=200)
    # Accepted and ignored (V057: never stored or shown).
    account_name: str | None = Field(default=None, max_length=200)
    color: str | None = Field(default=None, max_length=9)
    # FailFast on both lists: an 8 MB body of junk elements is one error,
    # not millions of them built and sent back.
    events: Annotated[list[PhoneCalendarEvent], FailFast()] = Field(default_factory=list)


class PhoneCalendarSnapshot(BaseModel):
    """``PUT /api/calendar/phones/{device_id}``: everything a phone shares."""

    phone_name: str | None = Field(default=None, max_length=80)
    # Which app sent it: the phone's devices row (made with ``phone_name``
    # when this server hasn't met the phone) records it. Absent is
    # "android", for app builds from before the iPhone app.
    platform: Literal["android", "ios"] = "android"
    window_start_ms: int | None = None
    window_end_ms: int | None = None
    # Optional (V057): a number that only grows on this phone (e.g. the
    # epoch ms the snapshot was read). A snapshot at or below the
    # generation sharing was turned off at is refused (410), one older than
    # a stored one too (409).
    generation: int | None = Field(default=None, ge=0)
    # Caps (25 calendars, 5000 events each, 20000 in all) answer 413 in the route.
    calendars: Annotated[list[PhoneCalendar], FailFast()] = Field(default_factory=list)


class PhoneCalendarStored(BaseModel):
    calendars: int
    events: int
    # Handed out ONCE, on the first snapshot this server stores from the
    # phone (or the first after an admin removed its calendars): the phone
    # keeps it and sends it as X-Domovoi-Calendar-Key on every later PUT
    # and DELETE. None otherwise.
    calendar_key: str | None = None


class CalendarEventCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    starts_at: datetime
    ends_at: datetime | None = None
    location: str | None = None
    description: str | None = None


class CalendarEventPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    location: str | None = None
    description: str | None = None


# ─── Lists (V048, web/backend/api/lists.py) ───────────────────────────────


class HouseholdList(BaseModel):
    id: int
    name: str
    position: int
    open_count: int
    done_count: int
    created_at: datetime
    updated_at: datetime


class HouseholdListItem(BaseModel):
    id: int
    list_id: int
    text: str
    done: bool
    done_at: datetime | None = None
    position: int
    # Who added it, when known: a recognised voice (its person's name), or
    # the room a voice add came from. Both None for the dashboard and apps.
    added_by_person_id: int | None = None
    added_by_name: str | None = None
    added_by_room: str | None = None
    added_via: Literal["voice", "screen", "friend"]  # friend: added by a friend house on a shared list
    created_at: datetime
    updated_at: datetime


class HouseholdListDetail(BaseModel):
    list: HouseholdList
    items: list[HouseholdListItem]


class ListCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)


class ListPatch(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)


class ListItemCreate(BaseModel):
    text: str = Field(..., min_length=1, max_length=200)


class ListItemPatch(BaseModel):
    text: str | None = Field(default=None, min_length=1, max_length=200)
    done: bool | None = None


class ListItemAdded(BaseModel):
    item: HouseholdListItem
    # added: a new item; reopened: the same item was crossed off and is
    # open again; already: it is already open on the list (nothing changed).
    outcome: Literal["added", "reopened", "already"]


class ListItemOrder(BaseModel):
    item_ids: list[int] = Field(..., max_length=500)


class ListsCleared(BaseModel):
    removed: int


# ─── Action requests ──────────────────────────────────────────────────────


class AnnounceRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=500)


class VolumeRequest(BaseModel):
    """Set a satellite's master output volume (0-100) from the overview tab."""
    level: int = Field(..., ge=0, le=100)


class DisplayRequest(BaseModel):
    """Drive a video satellite's screen from the drawer's Display block."""
    action: Literal["on", "off", "restart_kiosk"]


class PendingSatellite(BaseModel):
    """An unprovisioned satellite presenting a USB adoption volume on the
    server. ``pending_id`` is the device's per-session nonce (drive letters
    never leave the backend). A ``parse_error`` entry is a volume that looks
    like a setup drive but carries an unreadable device-info — surfaced so
    the user sees WHY nothing is adoptable."""

    pending_id: str
    mac: str | None = None
    board: str | None = None
    model: str | None = None
    sat_type: str = "voice"
    status: str = "awaiting_provision"   # awaiting_provision | wifi_failed | bootstrapping
    step: str | None = None
    error: str | None = None
    client_version: str | None = None
    profiles_supported: list[str] = []
    # Set when this device's MAC matches an existing satellites row — the
    # UI then offers re-provision instead of a fresh adopt.
    already_adopted_as: str | None = None
    parse_error: str | None = None


class SpareDeviceEnrolRequest(BaseModel):
    """Settings → Rooms → Add a spare device: the room the laptop or
    phone will be, and optionally the core address it should dial when the
    one this server finds for itself is not the one the LAN reaches (a
    second network card). The answer is the enrolment payload, the Linux
    install command and what the QR code carries."""

    room: str | None = Field(default=None, max_length=64)
    core: str | None = Field(default=None, max_length=256)
    # "Add a satellite to the Kitchen" (1.5.0): the existing room's id. The
    # server then names the device itself ("Kitchen 2", or `room` again
    # when it names a code made before) and the payload carries `in=`. The
    # core's rule for a room id from outside (domovoi/room_ids.py
    # ACCEPTED_RE), so a room the Wi-Fi setup portal named ("living-room")
    # can be joined too. Pydantic's pattern engine reads `$` as the end of
    # the text (no trailing-newline match).
    in_room: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9_-]{0,31}$")


class SatelliteApproveRequest(BaseModel):
    """Approve a parked satellite by the code it is showing and saying.

    The dashboard never renders the code, so this is the operator copying
    it off the device in the room — which is what makes the approval a
    statement about a device rather than about a room name. The core
    compares it in constant time and counts the attempt."""

    code: str = Field(..., min_length=1, max_length=16, pattern=r"^[0-9]+$")
    # 1.5.0, "Which room is it in?": an existing room's id OR a name for a
    # new room (not both). Neither: the room the device asked for, if it
    # exists, else a room of its own.
    room_id: str | None = Field(default=None, max_length=120)
    new_room_name: str | None = Field(default=None, max_length=120)


class AdoptRequest(BaseModel):
    """Adopt a pending satellite: name it, hand it Wi-Fi, pick its mic
    profile. The PSK transits to the device on the gadget volume exactly
    once and is never logged (docs/SECURITY_PRIVACY.md)."""

    room_id: str = Field(..., pattern=r"^[a-z][a-z0-9_]{0,31}$")
    room_label: str | None = Field(default=None, max_length=80)
    wifi_ssid: str = Field(..., min_length=1, max_length=32)
    wifi_psk: str = Field(..., min_length=8, max_length=63)   # WPA2-PSK bounds
    wifi_country: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")
    wifi_hidden: bool = False
    device_profile: str = "respeaker_2mic_hat"
    initial_volume: int | None = Field(default=None, ge=0, le=100)
    # Re-provision an already-adopted device (wifi_failed retry / moving
    # it). Only honored when the device's MAC matches the existing row.
    force: bool = False

    @field_validator("wifi_ssid")
    @classmethod
    def _ssid_the_device_can_carry(cls, v: str) -> str:
        # The same rule the device applies before writing the name into
        # its network configuration; refusing it here means a 422 with
        # the reason instead of a silent stall on the device.
        from satellite import provisioning_protocol as proto

        try:
            return proto.validate_wifi_ssid(v)
        except proto.ProvisionInvalid as e:
            raise ValueError(str(e)) from None


class RoomLabelRequest(BaseModel):
    """Set (or clear, with null) a satellite's display room label."""
    room_label: str | None = Field(default=None, max_length=80)


class DropInStartRequest(BaseModel):
    """Open a drop-in FROM the path's ``{room_id}`` (initiator) TO
    ``target_room``."""
    target_room: str = Field(..., min_length=1, max_length=120)


class PlayRequest(BaseModel):
    room_id: str
    query: str
    # Who is asking, for the room-queue block (WEB-11): these routes
    # REPLACE the room's queue, so a device blocked from editing it is
    # refused here too. Optional — the server also reads X-Device-Id,
    # ?device_id= and the registration cookie (files.caller_device_id).
    device_id: str | None = Field(default=None, max_length=64)


class PlayTrackRequest(BaseModel):
    """Direct play of a specific library_tracks row by id. Used by
    the Music page's "Play in {room}" button on a library row, where
    the dashboard already knows the exact track and there's no need
    to round-trip through fuzzy text-matching in the router."""
    room_id: str
    track_id: int = Field(..., ge=1)
    # Who is asking, for the room-queue block (WEB-11): these routes
    # REPLACE the room's queue, so a device blocked from editing it is
    # refused here too. Optional — the server also reads X-Device-Id,
    # ?device_id= and the registration cookie (files.caller_device_id).
    device_id: str | None = Field(default=None, max_length=64)
    # The song starts the room's Up next (phase P4). ``context``: the list the song was clicked in
    # (the /api/music/up-next shape); ``listener_person_id`` /
    # ``as_household``: whose taste the room's mix follows (else this
    # device's claimed person, unless it is a shared screen); ``autoplay``:
    # the player's switch; ``up_next: false`` plays without one.
    context: UpNextContext | None = None
    listener_person_id: int | None = Field(default=None, ge=1)
    as_household: bool = False
    # Absent: the household's Music mix default.
    autoplay: bool | None = None
    up_next: bool = True


class CastTracksRequest(BaseModel):
    """Cast an arbitrary ordered queue of library tracks into a room.

    The browser music player owns the queue order (it's whatever the user
    built locally), so unlike ``PlayPlaylistRequest`` this ships the exact
    ``track_id`` list rather than a playlist id. Proxied to the
    Domovoi server's ``/v1/admin/music/play-tracks``.

    The room starts on the first id: a client sends its CURRENT track first
    (not the top of its queue), with ``start_sec`` = how far into it the
    listener is, so the hand-off carries on where the listener was.
    ``start_paused``: the listener had it paused, so the room waits there,
    paused, until someone presses play."""
    room_id: str
    track_ids: list[int] = Field(..., min_length=1, max_length=500)
    start_sec: float = Field(0.0, ge=0, le=86400)
    start_paused: bool = False
    # Who is asking, for the room-queue block (WEB-11): these routes
    # REPLACE the room's queue, so a device blocked from editing it is
    # refused here too. Optional — the server also reads X-Device-Id,
    # ?device_id= and the registration cookie (files.caller_device_id).
    device_id: str | None = Field(default=None, max_length=64)
    # Up next (phase P4). ``up_next_session_id``: this phone's or browser's
    # session, which carries on in the room (its picks are among
    # ``track_ids``). Without one the room arms a session that adds similar
    # songs once what was cast is nearly over (``context``: the list it is;
    # else "this queue"). ``listener_person_id`` / ``as_household`` /
    # ``autoplay`` / ``up_next`` as for play-track.
    up_next_session_id: str | None = Field(default=None, max_length=64)
    context: UpNextContext | None = None
    listener_person_id: int | None = Field(default=None, ge=1)
    as_household: bool = False
    # Absent: the household's Music mix default.
    autoplay: bool | None = None
    up_next: bool = True


class PlayPlaylistRequest(BaseModel):
    """Play a playlist in a room by id. ``playlist_id == 0`` is the
    virtual Favorites view. The whole playlist becomes the room's queue
    (2026-11-12), in order, or shuffled with ``shuffle=True``; the room's
    queue tools then edit it like any queue (a copy: the playlist itself
    never changes)."""
    room_id: str
    playlist_id: int = Field(..., ge=0)
    shuffle: bool = False
    # Who is asking, for the room-queue block (WEB-11): these routes
    # REPLACE the room's queue, so a device blocked from editing it is
    # refused here too. Optional — the server also reads X-Device-Id,
    # ?device_id= and the registration cookie (files.caller_device_id).
    device_id: str | None = Field(default=None, max_length=64)
    # Up next, as for play-tracks: a session armed with the playlist as its
    # source adds similar songs once it is nearly over. All optional.
    listener_person_id: int | None = Field(default=None, ge=1)
    as_household: bool = False
    # Absent: the household's Music mix default.
    autoplay: bool | None = None
    up_next: bool = True


class AddByQueryRequest(BaseModel):
    """Queue a generic media acquisition by free-text query (design
    §4.8). An open daily action — with no fulfiller plugin installed
    the row waits ``pending`` and the response carries the graceful-
    absence copy."""
    room_id: str
    query: str = Field(..., min_length=1, max_length=500)
    artist: str | None = None
    attach_to_playlist_id: int | None = Field(default=None, ge=1)


class AddByUrlRequest(BaseModel):
    """Queue a media acquisition for an EXACT external URL. Used by the
    Recently-played drawer's "+ add" button when a play has a stored
    URL (unlike the now-playing heart, which re-searches by title).
    ``dedup_key`` is an optional provider-namespaced identity so repeat
    clicks don't queue duplicates. Gated by the core's outbound-fetch
    tier (§7.3)."""
    room_id: str
    url: str = Field(..., min_length=1, max_length=2000)
    title: str | None = None
    dedup_key: str | None = None
    attach_to_playlist_id: int | None = Field(default=None, ge=1)


# ─── Misc ─────────────────────────────────────────────────────────────────


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    db_reachable: bool
    domovoi_reachable: bool
    # The core's speech-recognition state from its /v1/health: "ok",
    # "fallback" (the cpu fallback model loaded instead of the configured
    # one), "unavailable" (nothing loaded), "stub" (tests) or "not_loaded".
    # None when the core did not answer. Never makes `status` degraded.
    stt: str | None = None
    # Who hears the turns, when the core uses a speech service on the host
    # (a Mac's graphics chip; mac-installer PHASE8A-STT.md): {active: host |
    # local, host_state: ok | down | unknown | refused, local_standby,
    # use_host, down_since, shares_gpu, last_engine: host | local | null
    # (who heard the latest turn), last_reason (why it was local:
    # gpu_shared_llm_busy | host_down | host_failed | switched_off),
    # last_at}. None everywhere else, and when the core did not answer.
    # `stt` keeps meaning the core's own Whisper.
    stt_engine: dict[str, Any] | None = None
    # The core's turn watchdog on speech recognition (domovoi/turn_watchdog.py
    # speech_health): `state` ok | slow | stalled, `workers`,
    # `stuck_workers`, `stuck_for_s`, `last_timeout` ({stage, at} or null).
    # None when the core did not answer or predates it. Never makes
    # `status` degraded.
    speech: dict[str, Any] | None = None
    # The core's identity block from the same /v1/health ping, verbatim:
    # `algorithm`, `public_key`, `fingerprint` and — when the request carried
    # `?challenge=` — `challenge` and `signature` over it. Public by
    # construction (domovoi/server_identity.py); None when the core did not
    # answer or predates identity. The Android app pins the key and checks
    # the signature after every network change (A6-03).
    identity: dict[str, str] | None = None
    # Whether the core's event loop runs, from its /v1/alive (answered by
    # the loop alone, no database): true when /v1/health said 200, else
    # whether /v1/alive gave any answer. `domovoi_reachable` false with
    # this true is a core that runs but can't serve (its database, most
    # likely), which restarting it won't fix; false is a core that is
    # stopped or frozen (incident 2026-10-14).
    core_alive: bool | None = None
    # A sentence when the settings file couldn't be read, so a switch is
    # being answered carefully (domovoi/settings_file.py); None otherwise.
    settings_problem: str | None = None


class ConfigResponse(BaseModel):
    bot_name: str
    tts_voice: str
    rooms: list[str]
    web_version: str
    # Min positive clips before a wake word can be trained (Feature 5) — the
    # Wake Words tab reads this to gate/label "N / min clips" off the real
    # server config instead of a hardcoded guess.
    wake_word_min_clips: int
    # Who sees Home's "needs attention" rows: "everyone" (household members
    # see the rows that explain what they notice, an admin sees all),
    # "summary" (household members see one neutral line) or "admins"
    # (only an admin sees any). HOME_PROBLEMS_VISIBILITY, admin-set.
    home_problems_visibility: Literal["everyone", "summary", "admins"] = "everyone"
    # The household's internet answer (INTERNET_ACCESS, Settings → Privacy → Internet):
    # "" = not answered yet (today's behaviour; an admin's Home row asks),
    # "always", "sometimes" or "never". Open like the rest of this
    # response: the Home page and every "needs internet" greying read it.
    internet_access: Literal["", "always", "sometimes", "never"] = ""


class RoomVoiceRequest(BaseModel):
    """The room drawer's voice picker (POST /api/satellites/{room}/voice)."""
    # A registered voice's name; null: the server's own voice (a phone in
    # room mode only: a Pi keeps a named voice of its own).
    voice: str | None = Field(default=None, min_length=1, max_length=80)


class MicDspRequest(BaseModel):
    """An XVF3800 DSP preset, by NAME only (the Domovoi server checks it
    against its list; the satellite against its fixed table)."""
    preset: str = Field(..., min_length=1, max_length=32)


class MicDspMarkRequest(BaseModel):
    """A test marker for the satellite's and the server's logs. The Domovoi
    server escapes control characters and cuts it to 120 characters."""
    text: str = Field(..., min_length=1, max_length=1000)


class ConfigUpdateRequest(BaseModel):
    """A batch of domovoi config edits from the settings gear, keyed by
    Settings field name. Validated/coerced server-side by the Domovoi core."""
    # CORE-7: a config push is a handful of keys, not a payload. The
    # bound is on the NUMBER of keys (pydantic's max_length for a dict);
    # the transport cap on the whole body is in domovoi/transport_guard.py.
    # Agreed that a model this save picks runs on the internet.
    confirm_internet_model: bool = False
    changes: dict[str, Any] = Field(..., max_length=MAX_CONFIG_CHANGES)
    # Settings → Privacy → Internet: hand-set settings that should follow the
    # household's internet answer again (their .env line is commented out).
    follow_internet: list[str] = Field(default_factory=list, max_length=16)
    # A plugin's slug: ``changes`` are that plugin's own settings, validated
    # by its model and written to its env file, not core's.
    plugin: str | None = Field(default=None, min_length=1, max_length=64)


# ─── Music: lyrics (V021 track_lyrics; web/backend/api/lyrics.py) ────────
#
# Household tier only (require_device_read) — never on an open page, the
# kiosk display, the realtime socket or a log. Lyrics are the household's
# copy of copyrighted text for its own songs.


class LyricLine(BaseModel):
    """One timed line: ``t`` = milliseconds from the start of the song (the
    file's ``[offset:]`` already applied), ``text`` "" = an instrumental gap."""
    t: int
    text: str


class LyricsDoc(BaseModel):
    """``GET /api/music/library/{track_id}/lyrics`` — what a player shows.

    ``status``: ``synced`` (timed lines in ``lines``, the same words as plain
    text in ``text``), ``plain`` (``text`` only), ``instrumental`` (LRCLIB
    says the song has no words) or ``none``. ``checking`` is true while
    Domovoi is still looking (the local scan has not read the file yet, or
    LRCLIB is on and has not been asked about this song). ``source`` is
    where the shown lyrics came from — ``sidecar`` (a .lrc beside the song),
    ``embedded`` (the song file's own tags) or ``lrclib`` — and
    ``source_label`` says so in words."""
    track_id: int
    status: Literal["synced", "plain", "instrumental", "none"]
    checking: bool = False
    source: str | None = None
    source_label: str | None = None
    lines: list[LyricLine] | None = None
    text: str | None = None
    updated_at: datetime | None = None


class RoomLyrics(BaseModel):
    """``GET /api/music/now-playing/{room_id}/lyrics`` — the room's song,
    where it is, and its lyrics in one read. ``read_at`` is the server's
    clock right after the MPD read (informational: a client anchors its own
    interpolation on when IT received the answer). ``line_index`` is the
    last timed line at ``elapsed_sec`` (-1 before the first), only for
    ``synced`` lyrics. ``track_id`` / ``lyrics`` are null when nothing plays
    or the song is not a library track."""
    room_id: str
    state: Literal["play", "pause", "stop"]
    track_id: int | None = None
    elapsed_sec: float | None = None
    duration_sec: int | None = None
    read_at: datetime
    line_index: int | None = None
    lyrics: LyricsDoc | None = None


class LyricsSourceCounts(BaseModel):
    sidecar: int = 0
    embedded: int = 0
    lrclib: int = 0


class LyricsLrclibStatus(BaseModel):
    """Counts from the database; ``enabled`` / ``state`` / ``due`` / the
    timers / ``last_error`` from the core's snapshot (``lyrics.fetch``):
    ``enabled: null, state: "unknown"`` until the core reports one."""
    enabled: bool | None = None
    state: str = "unknown"
    asked: int = 0
    found: int = 0
    not_found: int = 0
    instrumental: int = 0
    skipped: int = 0
    errors: int = 0
    due: int | None = None
    next_retry_at: datetime | None = None
    rate_limited_until: str | None = None
    paused_until: str | None = None
    last_error: str | None = None


class LyricsLrcFiles(BaseModel):
    """The .lrc files Domovoi writes for LRCLIB's timed lyrics. ``enabled``
    = LRCLIB on AND "Save lyrics as .lrc files" on (null until the core
    reports); ``last_error`` = the most frequent failure code."""
    enabled: bool | None = None
    written: int = 0
    exists: int = 0
    edited: int = 0
    deleted: int = 0
    failed: int = 0
    last_error: str | None = None


class LyricsScanStatus(BaseModel):
    state: str = "unknown"
    unscanned: int = 0
    last_pass_at: str | None = None


class LyricsIndexStatus(BaseModel):
    state: str = "unknown"
    pending: int = 0
    indexed: int = 0


class LyricsStatus(BaseModel):
    """``GET /api/music/lyrics/status`` — the Music page's Jobs card. Counts
    and states only, never a lyric or a title."""
    tracks: int
    scanned: int
    with_lyrics: int
    synced: int
    plain: int
    instrumental: int
    by_source: LyricsSourceCounts
    lrclib: LyricsLrclibStatus
    lrc_files: LyricsLrcFiles
    scan: LyricsScanStatus
    index: LyricsIndexStatus
    search_enabled: bool | None = None
