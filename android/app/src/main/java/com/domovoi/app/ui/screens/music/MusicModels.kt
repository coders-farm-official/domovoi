package com.domovoi.app.ui.screens.music

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

/** Shapes returned by the web backend — mirror web/static/music.jsx usage.
 *  Everything nullable-with-defaults: the backend evolves. */

@Serializable
data class NowPlayingSong(
    val title: String? = null,
    val artist: String? = null,
    val file: String? = null,
    @SerialName("duration_sec") val durationSec: Double? = null,
)

@Serializable
data class NowPlayingRoom(
    @SerialName("room_id") val roomId: String = "",
    val state: String? = null,
    val song: NowPlayingSong? = null,
    @SerialName("elapsed_sec") val elapsedSec: Double? = null,
    val favorited: Boolean = false,
    // Generic now-playing provenance (design §4.7/§10.2): `source` is the
    // registered source slug (library / playlist / a plugin's slug) and
    // `source_url` is an optional external link the source's matcher
    // supplied — rendered as a provider-agnostic "open externally" pill.
    val source: String? = null,
    @SerialName("source_url") val sourceUrl: String? = null,
    // The library row the room's song resolves to; null for a stream or a
    // file outside the library. The room card's lyric line reads it.
    @SerialName("track_id") val trackId: Long? = null,
    /** The shared queue the room hears (V060); null outside a group. The
     *  stop button names it ([groupStopLabel]). */
    val group: NowPlayingGroup? = null,
    /** The room's live stream (its player's, or its shared queue's host's):
     *  what a phone listening along plays (1.5.0). */
    @SerialName("stream_url") val streamUrl: String? = null,
    /** The phones listening along to it, named to the household only. */
    val listeners: List<com.domovoi.app.listenalong.ListenerRow> = emptyList(),
)

@Serializable
data class LibraryTrack(
    val id: Long = 0,
    val title: String? = null,
    val artist: String? = null,
    val album: String? = null,
    @SerialName("duration_sec") val durationSec: Double? = null,
    val source: String? = null,
    @SerialName("source_id") val sourceId: String? = null,
    @SerialName("added_at") val addedAt: String? = null,
    @SerialName("added_via") val addedVia: String? = null,
    @SerialName("enriched_at") val enrichedAt: String? = null,
    @SerialName("file_path") val filePath: String? = null,
    val favorited: Boolean = false,
    // Every artist the file credits, in its order (its ARTISTS tag, V058);
    // [] when nobody beyond `artist`, which stays the primary credit. Shown
    // as "with B, C" (Credits.kt).
    val artists: List<String> = emptyList(),
    // The cover's version (V059) and the server's versioned cover path
    // (`/api/music/library/{id}/cover?v={cover_v}`); absent from an older
    // server: null, and the cover is checked by its ETag (player/CoverArt.kt).
    @SerialName("cover_v") val coverV: Int? = null,
    @SerialName("cover_url") val coverUrl: String? = null,
)

@Serializable
data class LibraryPage(
    val total: Int = 0,
    val items: List<LibraryTrack> = emptyList(),
)

@Serializable
data class LibraryStats(
    @SerialName("total_tracks") val totalTracks: Int = 0,
    @SerialName("total_duration_sec") val totalDurationSec: Double? = null,
    @SerialName("by_added_via") val byAddedVia: Map<String, Int> = emptyMap(),
    @SerialName("enriched_count") val enrichedCount: Int = 0,
)

@Serializable
data class Playlist(
    val id: Long = 0,
    val name: String = "",
    val description: String? = null,
    @SerialName("track_count") val trackCount: Int = 0,
    @SerialName("created_at") val createdAt: String? = null,
    @SerialName("is_virtual") val isVirtual: Boolean = false,
    @SerialName("cover_emoji") val coverEmoji: String? = null,
    @SerialName("cover_color") val coverColor: String? = null,
    // Made from the music files (an .m3u file or the songs' own PLAYLIST
    // tags, V058): read-only in Domovoi, copied to be changed
    // (PlaylistReadOnly.kt). Absent from an older server: false.
    val imported: Boolean = false,
)

@Serializable
data class NpFavoriteResponse(
    // Open vocabulary: "library" and "radio"-style kinds are core-known;
    // provider plugins report their own slug. Unknown kinds get generic copy.
    val kind: String? = null,
    @SerialName("already_favorited") val alreadyFavorited: Boolean = false,
    val title: String? = null,
    // Optional server-supplied toast copy — preferred when present.
    val message: String? = null,
)

// ─── Room queue (web/backend/api/music_queue.py) ──────────────────────────
// The queue the ROOM plays from — MPD's, shared by every client — as opposed
// to the per-device player queue. `addedBy` is the device that queued the
// entry, null when there's no record (voice, or a cast from before devices
// had names). `songId` is MPD's songid: stable across reorders, which is why
// every edit addresses an entry by it rather than by position.

@Serializable
data class QueueItem(
    @SerialName("song_id") val songId: Long = 0,
    val pos: Int = 0,
    val file: String = "",
    val title: String? = null,
    val artist: String? = null,
    val album: String? = null,
    @SerialName("duration_sec") val durationSec: Int? = null,
    @SerialName("added_by") val addedBy: String? = null,
    @SerialName("added_by_device_id") val addedByDeviceId: String? = null,
    @SerialName("added_at") val addedAt: String? = null,
    val playing: Boolean = false,
    // Up next (P4): `auto` for a song the room's Up next picked, with why
    // ("same artist", "90s", "from road trip") and its number in the
    // session (for "less like this"); `explicit` for one somebody asked for.
    val origin: String = "explicit",
    @SerialName("reason_label") val reasonLabel: String? = null,
    // "Why this song?" (1.3.0): the server's sentence for a pick, null for
    // anything else or a pick from before. Shown as it is.
    val why: String? = null,
    @SerialName("up_next_seq") val upNextSeq: Int? = null,
    // The library song the entry is; null for a stream, a podcast or a
    // file the library doesn't know.
    @SerialName("track_id") val trackId: Long? = null,
    // For a library song, the library track's credited artists, cover
    // version and versioned cover path (V059, as on LibraryTrack); [] /
    // null / null for anything else, and from an older server.
    val artists: List<String> = emptyList(),
    @SerialName("cover_v") val coverV: Int? = null,
    @SerialName("cover_url") val coverUrl: String? = null,
)

@Serializable
data class RoomQueue(
    @SerialName("room_id") val roomId: String = "",
    val items: List<QueueItem> = emptyList(),
    @SerialName("current_song_id") val currentSongId: Long? = null,
    // Whether THIS device may edit the queue. The server re-checks every
    // edit; this just lets the UI disable its own controls instead of
    // discovering the 403 on first tap.
    val editable: Boolean = true,
    @SerialName("blocked_reason") val blockedReason: String? = null,
    // True when the answer went to a GUEST (no household credential): no
    // clear, no save, no autoplay switch, no "less like this".
    val guest: Boolean = false,
    // The room's Up next session (P4), all null without one: its id (for
    // PATCH / feedback on /api/music/up-next/sessions/{id}), autoplay, and
    // what the mix is built from (RoomUpNext.kt).
    @SerialName("session_id") val sessionId: String? = null,
    val autoplay: Boolean? = null,
    @SerialName("up_next") val upNext: RoomUpNext? = null,
    // The group this room is in (V060), null outside one: the queue shown
    // is then the host's, heard in every room of `group.rooms`.
    val group: NowPlayingGroup? = null,
)
