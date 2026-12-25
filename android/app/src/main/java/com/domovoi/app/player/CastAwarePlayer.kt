package com.domovoi.app.player

import androidx.media3.common.C
import androidx.media3.common.FlagSet
import androidx.media3.common.ForwardingPlayer
import androidx.media3.common.MediaMetadata
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import java.util.concurrent.CopyOnWriteArrayList

/**
 * The player the media session holds: the media notification, the lock
 * screen, a headset's buttons and Bluetooth controls all drive this.
 *
 * On this phone it is the ExoPlayer, except for what fits the kind playing
 * ([SessionMedia]): a live station offers nothing that seeks and has no
 * length, and skip back / forward move 15 s / 30 s. While casting
 * ([PlayerController.target] is a room) it is the ROOM:
 *  - play / pause / next / previous go to the room (resume, pause, skip,
 *    previous) through the [PlayerController], never to the phone's own
 *    player, which stays paused under a room that is playing (previous joined
 *    them 2026-10-01, when the core's skip and previous started following the
 *    room's queue);
 *  - seeking is not offered (a room has no seek here), so the notification
 *    drops those controls rather than showing ones that would do nothing — or
 *    move the phone;
 *  - what it reports is the room's: playing or not, the room's track (its
 *    artist line says which room), its elapsed time and duration.
 *
 * Before 2026-10-01 the session held the ExoPlayer itself, so a lock-screen
 * "play" or "next" while casting started the phone under the room.
 *
 * In both modes the commands that would let a controller choose WHAT
 * plays ([SessionAccess.MEDIA_ITEM_COMMANDS]) are not offered: the UI sets
 * the queue on the ExoPlayer directly, and a session controller — any app
 * on the phone can be one — must not be able to hand the authenticated
 * player a URL (security round 3, A6-01). The session's callback refuses
 * them too; this keeps the session's advertised state honest.
 *
 * A room's state changes without the ExoPlayer knowing, and the session
 * reads these getters only when a listener is told something changed, so
 * [refresh] tells the session's listeners; the controller calls it whenever
 * the target or the room's reading changes.
 */
@UnstableApi
class CastAwarePlayer(
    local: Player,
    private val controller: PlayerController,
) : ForwardingPlayer(local) {

    private val listeners = CopyOnWriteArrayList<Player.Listener>()

    /** The room the controls act on; null on this phone. */
    private val room: String? get() = (controller.target.value as? PlayTarget.Room)?.roomId

    /** [room]'s latest reading; null until the first poll answers. */
    private fun reading(room: String): RemoteNowPlaying? =
        controller.remote.value?.takeIf { it.roomId == room }

    private fun roomPlaying(room: String): Boolean = reading(room)?.state == "play"

    /** Each session listener as the ExoPlayer hears it ([ownCommands]). */
    private val wrapped = java.util.concurrent.ConcurrentHashMap<Player.Listener, Player.Listener>()

    override fun addListener(listener: Player.Listener) {
        listeners += listener
        super.addListener(wrapped.getOrPut(listener) { ownCommands(listener) })
    }

    override fun removeListener(listener: Player.Listener) {
        listeners -= listener
        super.removeListener(wrapped.remove(listener) ?: listener)
    }

    /**
     * [inner], hearing every ExoPlayer event as it was, except that a
     * change of the ExoPlayer's commands is told as THIS player's: on a book
     * the ExoPlayer has no next item, and its own list would drop the
     * notification's next button while the book's next chapter is there.
     *
     * A proxy, not Kotlin's `by` delegation: `by` forwards none of
     * Player.Listener's methods (they are all Java default methods), so the
     * session would have heard nothing at all (BookChapterControlsTest).
     */
    private fun ownCommands(inner: Player.Listener): Player.Listener =
        java.lang.reflect.Proxy.newProxyInstance(
            Player.Listener::class.java.classLoader,
            arrayOf(Player.Listener::class.java),
        ) { proxy, method, args ->
            when (method.name) {
                "equals" -> proxy === args?.getOrNull(0)
                "hashCode" -> System.identityHashCode(proxy)
                "toString" -> "ownCommands($inner)"
                "onAvailableCommandsChanged" -> inner.onAvailableCommandsChanged(availableCommands)
                else -> try {
                    method.invoke(inner, *(args ?: emptyArray()))
                } catch (e: java.lang.reflect.InvocationTargetException) {
                    throw e.targetException
                }
            }
        } as Player.Listener

    /** On this phone, a book moves by chapter ([ChapterSkip]); the rest is
     *  the ExoPlayer's own next and previous. */
    private val book: Boolean get() = room == null && ChapterSkip.applies(controller.current)

    /** Whether something is queued before this phone's item. */
    private fun hasPreviousItem(): Boolean = controller.index.value > 0

    /** This phone's item can be moved within: not while casting, and not a
     *  live station ([SessionMedia.live]). */
    private val seekableHere: Boolean get() = room == null && !SessionMedia.live(controller.current)

    // ---- commands ------------------------------------------------------------
    override fun play() {
        if (room != null) controller.resume() else super.play()
    }

    override fun pause() {
        if (room != null) controller.pause() else super.pause()
    }

    override fun setPlayWhenReady(playWhenReady: Boolean) {
        when {
            room == null -> super.setPlayWhenReady(playWhenReady)
            playWhenReady -> controller.resume()
            else -> controller.pause()
        }
    }

    override fun seekToNext() {
        if (room != null || book) controller.next() else { controller.listens?.skip(); super.seekToNext() }
    }

    override fun seekToNextMediaItem() {
        if (room != null || book) controller.next() else { controller.listens?.skip(); super.seekToNextMediaItem() }
    }

    override fun seekToPrevious() {
        if (room != null || book) controller.prev() else super.seekToPrevious()
    }

    override fun seekToPreviousMediaItem() {
        if (room != null || book) controller.prev() else super.seekToPreviousMediaItem()
    }

    override fun seekTo(positionMs: Long) {
        if (seekableHere) super.seekTo(positionMs)
    }

    override fun seekTo(mediaItemIndex: Int, positionMs: Long) {
        if (room == null) super.seekTo(mediaItemIndex, positionMs)
    }

    override fun seekToDefaultPosition() {
        if (seekableHere) super.seekToDefaultPosition()
    }

    override fun seekToDefaultPosition(mediaItemIndex: Int) {
        if (room == null) super.seekToDefaultPosition(mediaItemIndex)
    }

    /** Skip back [SessionMedia.skipBackMs] (a book 30 s, an episode 15 s):
     *  the notification's skip button, a headset's or a car's rewind. Not
     *  the ExoPlayer's own 5 s. */
    override fun seekBack() {
        if (seekableHere) super.seekTo((currentPosition - seekBackIncrement).coerceAtLeast(0L))
    }

    /** Skip forward [SessionMedia.SKIP_FORWARD_MS], never past the end. */
    override fun seekForward() {
        if (!seekableHere) return
        val to = currentPosition + SessionMedia.SKIP_FORWARD_MS
        val end = duration
        super.seekTo(if (end != C.TIME_UNSET && end > 0) minOf(to, end) else to)
    }

    override fun getSeekBackIncrement(): Long = SessionMedia.skipBackMs(controller.current)

    override fun getSeekForwardIncrement(): Long = SessionMedia.SKIP_FORWARD_MS

    // ---- what the session shows ----------------------------------------------
    override fun getAvailableCommands(): Player.Commands {
        val own = super.getAvailableCommands()
        if (book) {
            // A book's next is its next chapter, there or not; previous
            // always does something (this chapter's start at least).
            return Player.Commands.Builder()
                .addAll(own)
                .removeAll(*NEXT.toIntArray())
                .apply { if (controller.canNextHere()) addAll(*NEXT.toIntArray()) }
                .addAll(*PREVIOUS.toIntArray())
                .removeAll(*NEVER_FROM_THE_SESSION.toIntArray())
                .build()
        }
        if (room == null) {
            // A station offers nothing that seeks (SessionMedia).
            val kind = SessionMedia.commands(controller.current, hasPreviousItem(), own)
            return Player.Commands.Builder().addAll(kind).removeAll(*NEVER_FROM_THE_SESSION.toIntArray()).build()
        }
        return Player.Commands.Builder()
            .addAll(own)
            .removeAll(*NOT_IN_A_ROOM.toIntArray())
            .removeAll(*NEVER_FROM_THE_SESSION.toIntArray())
            .addAll(*IN_A_ROOM.toIntArray())
            .build()
    }

    override fun isCommandAvailable(command: Int): Boolean = when {
        command in NEVER_FROM_THE_SESSION -> false
        book && command in NEXT -> controller.canNextHere()
        book && command in PREVIOUS -> true
        room == null && SessionMedia.withholds(controller.current, hasPreviousItem(), command) -> false
        room == null -> super.isCommandAvailable(command)
        command in NOT_IN_A_ROOM -> false
        command in IN_A_ROOM -> true
        else -> super.isCommandAvailable(command)
    }

    override fun getPlayWhenReady(): Boolean = room?.let(::roomPlaying) ?: super.getPlayWhenReady()

    override fun isPlaying(): Boolean = room?.let(::roomPlaying) ?: super.isPlaying()

    override fun getPlaybackState(): Int {
        val own = super.getPlaybackState()
        // A phone player that was stopped (its notification swiped away)
        // stays stopped; otherwise the room is there to be played or paused.
        return if (room == null || own == Player.STATE_IDLE) own else Player.STATE_READY
    }

    override fun getMediaMetadata(): MediaMetadata {
        val r = room ?: return super.getMediaMetadata()
        val np = reading(r)
        return MediaMetadata.Builder()
            .setTitle(np?.title?.takeIf { it.isNotBlank() } ?: "casting to $r")
            .setArtist(listOfNotNull(np?.artist?.takeIf { it.isNotBlank() }, "in $r").joinToString(" · "))
            .apply { controller.roomArtworkUrl(np)?.let(SessionMedia.uriOf)?.let { setArtworkUri(it) } }
            .build()
    }

    override fun getCurrentPosition(): Long {
        val r = room ?: return super.getCurrentPosition()
        return ((reading(r)?.elapsedSec ?: 0.0) * 1000).toLong().coerceAtLeast(0L)
    }

    override fun getContentPosition(): Long =
        if (room == null) super.getContentPosition() else currentPosition

    override fun getBufferedPosition(): Long =
        if (room == null) super.getBufferedPosition() else currentPosition

    override fun getTotalBufferedDuration(): Long =
        if (room == null) super.getTotalBufferedDuration() else 0L

    override fun getDuration(): Long {
        // A live station has no length, whatever its stream's headers say.
        val r = room ?: return if (SessionMedia.live(controller.current)) C.TIME_UNSET else super.getDuration()
        val d = reading(r)?.durationSec ?: return C.TIME_UNSET
        return if (d > 0) (d * 1000).toLong() else C.TIME_UNSET
    }

    override fun getContentDuration(): Long =
        if (room == null && !SessionMedia.live(controller.current)) super.getContentDuration() else duration

    /**
     * Tell the session the target or the room's state changed, so the
     * notification and the lock screen read the getters above again. Call
     * on the player's application (main) thread.
     */
    fun refresh() {
        val commands = availableCommands
        val state = playbackState
        val playWhenReady = playWhenReady
        val playing = isPlaying
        val metadata = mediaMetadata
        val events = Player.Events(
            FlagSet.Builder().addAll(
                Player.EVENT_AVAILABLE_COMMANDS_CHANGED,
                Player.EVENT_PLAYBACK_STATE_CHANGED,
                Player.EVENT_PLAY_WHEN_READY_CHANGED,
                Player.EVENT_IS_PLAYING_CHANGED,
                Player.EVENT_MEDIA_METADATA_CHANGED,
            ).build(),
        )
        for (l in listeners) {
            l.onAvailableCommandsChanged(commands)
            l.onPlaybackStateChanged(state)
            l.onPlayWhenReadyChanged(playWhenReady, Player.PLAY_WHEN_READY_CHANGE_REASON_REMOTE)
            l.onIsPlayingChanged(playing)
            l.onMediaMetadataChanged(metadata)
            l.onEvents(this, events)
        }
    }

    /**
     * Tell the session the commands changed: a book crossed into its last
     * chapter (no next any more) or back out of it. Main thread.
     */
    fun commandsChanged() {
        val commands = availableCommands
        val events = Player.Events(FlagSet.Builder().add(Player.EVENT_AVAILABLE_COMMANDS_CHANGED).build())
        for (l in listeners) {
            l.onAvailableCommandsChanged(commands)
            l.onEvents(this, events)
        }
    }

    internal companion object {
        /** A book's next (its next chapter) and previous. */
        val NEXT: Set<Int> = setOf(Player.COMMAND_SEEK_TO_NEXT, Player.COMMAND_SEEK_TO_NEXT_MEDIA_ITEM)
        val PREVIOUS: Set<Int> = setOf(Player.COMMAND_SEEK_TO_PREVIOUS, Player.COMMAND_SEEK_TO_PREVIOUS_MEDIA_ITEM)

        /** What a room can do from the notification: play/pause, next and
         *  previous. */
        val IN_A_ROOM: Set<Int> = setOf(
            Player.COMMAND_PLAY_PAUSE,
            Player.COMMAND_SEEK_TO_NEXT,
            Player.COMMAND_SEEK_TO_NEXT_MEDIA_ITEM,
            Player.COMMAND_SEEK_TO_PREVIOUS,
            Player.COMMAND_SEEK_TO_PREVIOUS_MEDIA_ITEM,
        )

        /** What the notification must not offer while casting. */
        val NOT_IN_A_ROOM: Set<Int> = setOf(
            Player.COMMAND_SEEK_IN_CURRENT_MEDIA_ITEM,
            Player.COMMAND_SEEK_TO_DEFAULT_POSITION,
            Player.COMMAND_SEEK_TO_MEDIA_ITEM,
            Player.COMMAND_SEEK_BACK,
            Player.COMMAND_SEEK_FORWARD,
            Player.COMMAND_SET_SPEED_AND_PITCH,
        )

        /** What no session controller may do, in either mode: choose the
         *  media items (A6-01). The same set the session's callback withholds. */
        val NEVER_FROM_THE_SESSION: Set<Int> = SessionAccess.MEDIA_ITEM_COMMANDS
    }
}
