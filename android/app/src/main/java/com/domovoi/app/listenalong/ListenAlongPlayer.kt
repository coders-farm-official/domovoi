package com.domovoi.app.listenalong

import androidx.media3.common.C
import androidx.media3.common.FlagSet
import androidx.media3.common.ForwardingPlayer
import androidx.media3.common.MediaMetadata
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import com.domovoi.app.player.SessionAccess
import java.util.concurrent.CopyOnWriteArrayList

/**
 * The player the media session holds while listening along (PlaybackService
 * swaps it in, and the phone's own back when listening ends): the media
 * notification and the lock screen show "Listening along with <room>" and
 * the room's song, and their controls are the bar's.
 *
 *  - play / pause / next / previous go to the HOST room ([ListenAlong.control]:
 *    resume, pause, skip, previous), so every room of the shared queue hears
 *    them; the stream here only carries what the rooms play. The stream
 *    itself is never paused: a paused room's stream goes quiet and stays
 *    open (LISTEN-ALONG.md §3), and playing shows the house's state.
 *  - Nothing seeks (a live stream), and no controller may choose what plays
 *    ([SessionAccess.MEDIA_ITEM_COMMANDS], as for the phone's own player).
 *  - There is no stop: a stop from the notification (its swipe-away) is
 *    Leave, the phone's stop.
 */
@UnstableApi
class ListenAlongPlayer(
    engine: Player,
    private val listen: ListenAlong,
    /** Runs a control off the main thread and says what went wrong. */
    private val send: (action: String) -> Unit,
    private val onLeave: () -> Unit,
) : ForwardingPlayer(engine) {

    private val listeners = CopyOnWriteArrayList<Player.Listener>()

    override fun addListener(listener: Player.Listener) {
        listeners += listener
        super.addListener(listener)
    }

    override fun removeListener(listener: Player.Listener) {
        listeners -= listener
        super.removeListener(listener)
    }

    private val on: ListenState.On? get() = listen.state.value as? ListenState.On

    override fun play() { if (on?.playing == false) send("resume") }
    override fun pause() { if (on?.playing == true) send("pause") }
    override fun setPlayWhenReady(playWhenReady: Boolean) = if (playWhenReady) play() else pause()
    override fun seekToNext() = send("skip")
    override fun seekToNextMediaItem() = send("skip")
    override fun seekToPrevious() = send("previous")
    override fun seekToPreviousMediaItem() = send("previous")
    override fun stop() = onLeave()

    override fun seekTo(positionMs: Long) {}
    override fun seekTo(mediaItemIndex: Int, positionMs: Long) {}
    override fun seekToDefaultPosition() {}
    override fun seekToDefaultPosition(mediaItemIndex: Int) {}
    override fun seekBack() {}
    override fun seekForward() {}

    override fun getAvailableCommands(): Player.Commands = Player.Commands.Builder().addAll(*COMMANDS.toIntArray()).build()

    override fun isCommandAvailable(command: Int): Boolean = command in COMMANDS

    override fun getPlayWhenReady(): Boolean = on?.playing ?: false
    override fun isPlaying(): Boolean = on?.playing ?: false
    override fun getPlaybackState(): Int = if (on != null) Player.STATE_READY else Player.STATE_IDLE

    override fun getMediaMetadata(): MediaMetadata {
        val o = on ?: return MediaMetadata.EMPTY
        return MediaMetadata.Builder()
            .setTitle(o.title?.takeIf { it.isNotBlank() } ?: ListenText.bar(o.room))
            .setArtist(listOfNotNull(o.artist?.takeIf { it.isNotBlank() }, ListenText.bar(o.room)).joinToString(" · "))
            .build()
    }

    override fun getCurrentPosition(): Long = ((on?.elapsedSec ?: 0.0) * 1000).toLong().coerceAtLeast(0L)
    override fun getContentPosition(): Long = currentPosition
    override fun getBufferedPosition(): Long = currentPosition
    override fun getTotalBufferedDuration(): Long = 0L

    override fun getDuration(): Long {
        val d = on?.durationSec ?: return C.TIME_UNSET
        return if (d > 0) (d * 1000).toLong() else C.TIME_UNSET
    }

    override fun getContentDuration(): Long = duration
    override fun isCurrentMediaItemLive(): Boolean = false
    override fun isCurrentMediaItemSeekable(): Boolean = false

    /** The room's state or song changed: tell the session to read again.
     *  Main thread. */
    fun refresh() {
        val events = Player.Events(
            FlagSet.Builder().addAll(
                Player.EVENT_AVAILABLE_COMMANDS_CHANGED,
                Player.EVENT_PLAYBACK_STATE_CHANGED,
                Player.EVENT_PLAY_WHEN_READY_CHANGED,
                Player.EVENT_IS_PLAYING_CHANGED,
                Player.EVENT_MEDIA_METADATA_CHANGED,
            ).build(),
        )
        val commands = availableCommands
        for (l in listeners) {
            l.onAvailableCommandsChanged(commands)
            l.onPlaybackStateChanged(playbackState)
            l.onPlayWhenReadyChanged(playWhenReady, Player.PLAY_WHEN_READY_CHANGE_REASON_REMOTE)
            l.onIsPlayingChanged(isPlaying)
            l.onMediaMetadataChanged(mediaMetadata)
            l.onEvents(this, events)
        }
    }

    companion object {
        /** What the notification offers: play/pause, next, previous, and
         *  stop (Leave). Never seeking, never choosing what plays. */
        val COMMANDS: Set<Int> = setOf(
            Player.COMMAND_PLAY_PAUSE,
            Player.COMMAND_SEEK_TO_NEXT,
            Player.COMMAND_SEEK_TO_NEXT_MEDIA_ITEM,
            Player.COMMAND_SEEK_TO_PREVIOUS,
            Player.COMMAND_SEEK_TO_PREVIOUS_MEDIA_ITEM,
            Player.COMMAND_STOP,
            Player.COMMAND_GET_CURRENT_MEDIA_ITEM,
            Player.COMMAND_GET_TIMELINE,
            Player.COMMAND_GET_METADATA,
            Player.COMMAND_GET_AUDIO_ATTRIBUTES,
            Player.COMMAND_GET_VOLUME,
            Player.COMMAND_GET_DEVICE_VOLUME,
            Player.COMMAND_RELEASE,
        ) - SessionAccess.MEDIA_ITEM_COMMANDS
    }
}
