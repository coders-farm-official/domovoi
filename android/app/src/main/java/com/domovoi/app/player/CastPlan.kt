package com.domovoi.app.player

import com.domovoi.app.net.ApiException
import java.io.IOException
import kotlin.math.floor

/**
 * What casting this phone's queue to a room can actually send.
 *
 * A room plays from the domovoi's own library: a cast hands the server a list
 * of library track ids (`POST /api/music/play-tracks`) and the room's player
 * reads those files from the server's disk. Two things follow.
 *
 *  - A song that exists only on this phone (the on-device music list,
 *    [PlayKind.Device]) cannot be cast. The server cannot read the phone's
 *    storage, and a MediaStore id is not a library id. Radio, podcasts and
 *    audiobooks have no library id either.
 *  - The room starts where the phone is: on the current track, at the
 *    current position, then whatever follows it in the queue. What came
 *    before the current track has been heard and is not sent.
 *
 * Before 2026-09-30, castTo sent the library items of the WHOLE queue and
 * switched the player to the room whether or not it had sent anything. A
 * queue of phone songs then read "casting to <room>" while the room stayed
 * silent, and a library queue always restarted the room at its first track.
 */
data class CastPlan(
    /** Library ids to send, in queue order. The room starts on the first. */
    val trackIds: List<Long>,
    /** Queue index of the item the room starts on; -1 when nothing can go. */
    val startIndex: Int,
    /** Whole seconds into the first track: the phone's position when the
     *  first track is the one playing now, else 0. */
    val startSec: Int,
    /** Items from the start point on that are left out because they exist
     *  only on this phone. */
    val phoneOnly: Int,
    /** Items from the start point on left out for having no library id
     *  (radio, podcasts, audiobooks). */
    val notInLibrary: Int,
) {
    val castable: Boolean get() = trackIds.isNotEmpty()

    companion object {
        val NOTHING = CastPlan(emptyList(), -1, 0, 0, 0)
    }
}

object CastPlanner {
    /** play-tracks takes at most this many ids in one request. */
    const val MAX_IDS = QueueWindow.MAX

    /** A position under this is the start of the track: the room starts it
     *  from the top rather than seeking a second in. */
    const val MIN_RESUME_SEC = 2

    /**
     * The cast of [queue] when [index] is the current item and [positionSec]
     * is how far into it playback is. An out-of-range [index] is clamped, as
     * the player would.
     */
    fun plan(queue: List<PlayItem>, index: Int, positionSec: Double): CastPlan {
        if (queue.isEmpty()) return CastPlan.NOTHING
        val from = index.coerceIn(0, queue.lastIndex)
        val ids = ArrayList<Long>()
        var startIndex = -1
        var phoneOnly = 0
        var notInLibrary = 0
        for (i in from..queue.lastIndex) {
            when (queue[i].kind) {
                PlayKind.Library -> if (ids.size < MAX_IDS) {
                    if (startIndex < 0) startIndex = i
                    ids += queue[i].id
                }
                PlayKind.Device -> phoneOnly++
                else -> notInLibrary++
            }
        }
        val startSec = if (startIndex == from) resumeSec(positionSec) else 0
        return CastPlan(ids, startIndex, startSec, phoneOnly, notInLibrary)
    }

    /**
     * What a cast right now would send, given the player's state. On this
     * device: from the current item at the phone's position. While casting
     * to a room: from where THAT room has got to ([followRoom]), at the
     * room's elapsed time when the room is on that very item, else from its
     * top; the phone's own position is stale by then and never used. A
     * [remote] reading for some other room is ignored.
     */
    fun planFor(
        queue: List<PlayItem>,
        index: Int,
        positionSec: Double,
        target: PlayTarget,
        remote: RemoteNowPlaying?,
    ): CastPlan {
        if (target !is PlayTarget.Room) return plan(queue, index, positionSec)
        val r = remote?.takeIf { it.roomId == target.roomId }
        val at = followRoom(queue, index, r?.title, r?.trackId)
        val pos = if (r != null && isRoomSong(queue.getOrNull(at), r.title, r.trackId)) r.elapsedSec else 0.0
        return plan(queue, at, pos)
    }

    /** Whole seconds to start a track at, from a player position. */
    fun resumeSec(positionSec: Double): Int {
        if (!positionSec.isFinite()) return 0
        val s = floor(positionSec).toInt()
        return if (s < MIN_RESUME_SEC) 0 else s
    }

    /**
     * Where a room that is already playing this queue has got to. The phone
     * stops following the queue once it casts (the room advances on its own),
     * so a cast from one room to another, or back to the phone, starts from
     * the row holding the room's song ([roomRow]). [index] itself when the
     * room's song is unknown or not in the queue.
     */
    fun followRoom(queue: List<PlayItem>, index: Int, roomTitle: String?, roomTrackId: Long? = null): Int =
        roomRow(queue, index, roomTitle, roomTrackId).takeIf { it >= 0 } ?: index

    /**
     * The row holding the room's song: [index] itself or the first after it,
     * else the last before it (the room went back); -1 when no library row is
     * it. The dashboard's _roomRow.
     */
    private fun roomRow(queue: List<PlayItem>, index: Int, title: String?, trackId: Long?): Int {
        if (queue.isEmpty()) return -1
        val from = index.coerceIn(0, queue.lastIndex)
        for (i in from..queue.lastIndex) if (isRoomSong(queue[i], title, trackId)) return i
        for (i in from - 1 downTo 0) if (isRoomSong(queue[i], title, trackId)) return i
        return -1
    }

    /** By library id; by title only for a reading that names no track. */
    private fun isRoomSong(item: PlayItem?, title: String?, trackId: Long?): Boolean =
        item != null && item.kind == PlayKind.Library &&
            if (trackId != null) item.id == trackId else !title.isNullOrBlank() && item.title == title

    /**
     * The queue row to mark as playing while casting: the one holding the
     * room's song, so the list and the title name the same one. [index]
     * before the room has been read, and for a station the phone sent there;
     * -1 (no row) when the room plays a song the queue does not hold.
     */
    fun playingRow(queue: List<PlayItem>, index: Int, remote: RemoteNowPlaying?): Int {
        if (remote == null || (remote.title.isNullOrBlank() && remote.trackId == null)) return index
        val here = queue.getOrNull(index)
        if (here != null && here.kind != PlayKind.Library && remote.trackId == null) return index
        return roomRow(queue, index, remote.title, remote.trackId)
    }

    /**
     * Why [plan] sends nothing, in words for the person; null when it sends
     * something. Each of these used to switch the player to the room anyway.
     */
    fun refusal(plan: CastPlan): String? = when {
        plan.castable -> null
        plan.phoneOnly > 0 && plan.notInLibrary == 0 ->
            "songs saved on this phone can't play in a room: the domovoi can't " +
                "read this phone's storage. rooms play from the domovoi's library."
        plan.phoneOnly > 0 ->
            "nothing from here on can play in a room: songs saved on this phone " +
                "stay on the phone, and only library songs can be cast."
        else -> "only library songs can be cast to a room."
    }

    /** Why one queue entry can't be started in a room; null when it can. */
    fun refusal(item: PlayItem): String? = when (item.kind) {
        PlayKind.Library -> null
        PlayKind.Device ->
            "\"${item.title}\" is saved on this phone only; a room can't play it."
        else -> "\"${item.title}\" isn't in the library; only library songs can be cast."
    }

    /** What to say once [plan] has gone to [room]; [paused]: the room
     *  waits paused there until play (the phone was paused). */
    fun sentNote(plan: CastPlan, room: String, paused: Boolean = false): String {
        val n = plan.trackIds.size
        val left = buildList {
            if (plan.phoneOnly > 0) add("${plan.phoneOnly} only on this phone")
            if (plan.notInLibrary > 0) add("${plan.notInLibrary} not in the library")
        }
        val there = if (paused) "$room, paused" else room
        if (left.isEmpty()) return "casting to $there"
        val songs = if (n == 1) "1 song" else "$n songs"
        return "casting $songs to $there · left out ${left.joinToString(", ")}"
    }

    /** The "play here" toast once the room it left has answered: [playing]
     *  ("playing \"X\" on this device") and how [room]'s pause went. */
    fun playHereNote(playing: String, room: String, paused: Boolean): String =
        if (paused) "$playing · paused $room" else "$playing · couldn't pause $room, it may still be playing"

    /**
     * A cast that failed, in words for the person: never the server's raw
     * reply. Before 2026-10-01 the toast read 'cast failed: 502 Bad Gateway:
     * {"detail":"MPD error: No response from server while reading MPD
     * hello"}'. [room] is where it was going; null: back to this phone.
     *
     * The hint follows the part the core says failed ([ApiException.failedPart]):
     * the room's music player, which runs on the domovoi server, or — no
     * satellite has ever connected — the satellite. Every 5xx used to read
     * "its speaker isn't answering (is the office satellite online?)", also
     * when office's satellite was connected and the server's music player
     * had frozen (ft, 2026-10-01). An older core names no part, and then
     * neither does this. The dashboard says the same (player.jsx).
     */
    fun failureNote(e: Throwable, room: String?): String {
        if (e is PlayerController.NothingToCast) return e.message ?: "nothing here can play in a room"
        if (room == null) return "couldn't switch back to this device"
        return when {
            e is ApiException && e.failedPart == "music_player" ->
                "couldn't cast to $room: its music player on the domovoi server isn't answering " +
                    "(try again in a minute; if it keeps failing, restart the domovoi)"
            e is ApiException && e.failedPart == "satellite" ->
                "couldn't cast to $room: no room has connected to the domovoi yet, so there's no speaker to play on"
            e is ApiException && e.deviceTokenRequired ->
                "couldn't cast to $room: this phone needs pairing with the domovoi again"
            e is ApiException && e.status == 404 ->
                "couldn't cast to $room: none of these songs are in the library now (try a library rescan)"
            // core-0090: the house's own plain sentence, else a plain line;
            // never the status (this read "(it said 502)") or a technical
            // detail ("MPD error: …": HOUSE_PLAY_FALLBACK).
            e is ApiException -> com.domovoi.app.net.housePlayErrorText(e, room)
            e is IOException -> "couldn't cast to $room: the domovoi can't be reached (offline?)"
            else -> "couldn't cast to $room"
        }
    }

    /**
     * Where coming back to this phone from a room picks up: the queue item
     * the room is on ([followRoom]) at the room's elapsed time, when the
     * room's track is in the queue. Otherwise the phone stays where it was
     * (null position: keep the player's own), which is where the cast
     * started, since a cast moves the phone's queue position there.
     */
    fun handBack(queue: List<PlayItem>, index: Int, remote: RemoteNowPlaying?): HandBack {
        if (queue.isEmpty()) return HandBack(index, null)
        val at = followRoom(queue, index, remote?.title, remote?.trackId)
        val item = queue.getOrNull(at)
        val onIt = remote != null && isRoomSong(item, remote.title, remote.trackId)
        val pos = if (onIt) remote!!.elapsedSec.takeIf { it.isFinite() }?.coerceAtLeast(0.0) else null
        return HandBack(at.coerceIn(0, queue.lastIndex), pos)
    }
}

/**
 * Whether the seek bar's end reads "live". While casting it is the ROOM's
 * song that counts, not the item the phone stopped on: a room with a track or
 * a length is not live, whatever the phone holds.
 */
internal fun showsLive(current: PlayItem?, casting: Boolean, remote: RemoteNowPlaying?): Boolean =
    current?.seekable == false && (!casting || (remote?.trackId == null && remote?.durationSec == null))

/**
 * The cover of the song in the room's reading, as a server path: the same
 * reading as the title, so they never name two songs. The phone's queue row
 * when it holds the track (its path carries the cover's version). Null
 * before a reading and for anything outside the library (a stream), which
 * has no cover to ask for.
 */
internal fun roomCoverPath(queue: List<PlayItem>, remote: RemoteNowPlaying?): String? {
    val id = remote?.trackId ?: return null
    return queue.firstOrNull { it.kind == PlayKind.Library && it.id == id }?.coverPath ?: CoverArt.libraryPath(id)
}

/** See [CastPlanner.handBack]. */
data class HandBack(val index: Int, val positionSec: Double?)

/**
 * What a change of target did, so the toast says what happened and never
 * claims playback that isn't. A room that is left (for this phone or for
 * another room) is PAUSED, not stopped — see PlayerController.leaveRoom.
 */
sealed class CastOutcome {
    abstract val note: String

    /** [plan] went to [room]. [left]: the room this cast moved away from,
     *  null when the phone was the source or the room is the same one.
     *  [paused]: [room] waits paused at the place until play, because the
     *  player it took over from was paused. */
    data class ToRoom(
        val plan: CastPlan,
        val room: String,
        val left: String? = null,
        val leftPaused: Boolean = false,
        val paused: Boolean = false,
    ) : CastOutcome() {
        override val note: String get() = CastPlanner.sentNote(plan, room, paused) + when {
            left == null -> ""
            leftPaused -> " · paused $left"
            else -> " · couldn't pause $left, it may still be playing"
        }
    }

    /** A "play here" came while this change of target was on its way, and
     *  won: the phone plays what was picked there. [room]: where this was
     *  going (null: back to this phone). [sent]: the room had already taken
     *  the queue; [undone]: and was paused again. */
    data class Superseded(
        val room: String?,
        val sent: Boolean = false,
        val undone: Boolean = true,
    ) : CastOutcome() {
        override val note: String get() = when {
            room == null -> "playing on this device"
            !sent -> "didn't cast to $room · playing on this device instead"
            undone -> "cast to $room cancelled · playing on this device instead"
            else -> "cast to $room cancelled, but $room couldn't be paused, it may be playing"
        }
    }

    /** Back on this phone. [left]: the room that was playing the queue
     *  (null: the phone was already the target). [playing]: the phone
     *  is playing now; it resumes only when the room was playing AND the
     *  room was paused, so the two are never heard at once. */
    data class Here(
        val left: String?,
        val playing: Boolean,
        val leftPaused: Boolean = false,
        val leftWasPlaying: Boolean = false,
        val queued: Boolean = true,
    ) : CastOutcome() {
        override val note: String get() = when {
            left == null -> if (playing) "playing on this device" else "on this device"
            !leftPaused -> "back on this device, paused · couldn't pause $left, it may still be playing"
            playing -> "playing on this device · paused $left"
            !queued -> "back on this device · nothing queued · paused $left"
            !leftWasPlaying -> "back on this device, paused · $left wasn't playing"
            else -> "back on this device, paused · paused $left"
        }
    }
}
