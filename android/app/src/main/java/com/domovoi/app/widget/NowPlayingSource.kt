package com.domovoi.app.widget

import androidx.media3.common.C
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.common.util.Util
import com.domovoi.app.player.CoverArt
import com.domovoi.app.player.CoverSize
import com.domovoi.app.player.PlayItem
import com.domovoi.app.player.PlayKind
import com.domovoi.app.player.PlayerController
import com.domovoi.app.player.SessionMedia
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.distinctUntilChanged

/**
 * Reads the media session's player for the widget, and runs the widget's
 * buttons on it: one source of truth, the player the media notification and
 * the lock screen already show and drive (player/PlaybackService.kt).
 *
 * That player is the phone's own ([com.domovoi.app.player.CastAwarePlayer]:
 * this phone, or the ROOM while casting) or, while listening along, the
 * listen-along player. Whatever the app does to it — a server or person
 * change dropping the queue, room mode clearing it, a cast ending — the
 * widget sees as the notification does. Main thread only, as the player is.
 */
@UnstableApi
internal object NowPlayingSource {
    /**
     * What the phone's own player adds to the session (absent for the
     * listen-along player): the item in its queue, and whether it is casting.
     * Same inputs the notification's skip buttons and the mini player use.
     */
    data class Own(val current: PlayItem?, val casting: Boolean)

    /**
     * The session now. [live]: the media service holds [player] (false once
     * it has gone with the queue left behind; then only play is offered, and
     * it goes through the app's own resume). [buttons]: the skip buttons the
     * service shows in the notification.
     */
    fun read(player: Player, own: Own?, live: Boolean, buttons: List<SessionMedia.Button>): SessionState {
        val hasItem = if (own != null) own.current != null || own.casting else player.playbackState != Player.STATE_IDLE
        if (!hasItem) return SessionState(hasItem = false)
        val meta = player.mediaMetadata
        val state = player.playbackState
        val here = own != null && !own.casting
        val stopped = !live || (here && (state == Player.STATE_IDLE || state == Player.STATE_ENDED))
        val book = own?.current?.takeIf { here && it.kind == PlayKind.Audiobook }
        val duration = player.duration
        return SessionState(
            hasItem = true,
            title = (meta.title ?: meta.displayTitle)?.toString(),
            artist = meta.artist?.toString(),
            mediaType = meta.mediaType,
            // A smaller copy of a library cover than the notification's
            // (CoverSize.M, 320 px): the widget draws it at most ~110 dp.
            artworkUri = meta.artworkUri?.toString()?.let { CoverArt.sized(it, CoverSize.M) },
            showPlay = Util.shouldShowPlayButton(player),
            stopped = stopped,
            positionMs = player.currentPosition,
            durationMs = if (duration == C.TIME_UNSET) 0L else duration,
            canPlayPause = stopped || player.isCommandAvailable(Player.COMMAND_PLAY_PAUSE),
            canPrevious = player.isCommandAvailable(Player.COMMAND_SEEK_TO_PREVIOUS),
            canNext = player.isCommandAvailable(Player.COMMAND_SEEK_TO_NEXT),
            canStop = player.isCommandAvailable(Player.COMMAND_STOP),
            skipBack = live && SessionMedia.Button.SkipBack in buttons,
            skipForward = live && SessionMedia.Button.SkipForward in buttons,
            chapters = book?.chapters.orEmpty(),
        )
    }

    /**
     * The phone's player as the widget must follow it even with no media
     * session: the item it has loaded, and where its controls point. Once
     * Android has stopped the media service, nothing the session would say
     * comes; "Stop and close" then left the widget showing the old item with
     * play until a press (160-0021 F2). A new value whenever the queue is
     * cleared or dropped, the item changes, or a cast starts or ends.
     */
    fun loadedChanges(controller: PlayerController): Flow<Any> =
        combine(controller.queue, controller.index, controller.target) { q, i, t ->
            listOf(q.getOrNull(i)?.uid, t)
        }.distinctUntilChanged()

    /**
     * Runs [control] the way the media notification runs its button: play and
     * pause as media3's session does (Util.handlePlayButtonAction prepares a
     * stopped player and restarts an ended one), previous and next on the
     * session's player, the skips as the notification's session commands
     * ([SessionMedia.perform]). Stop is the session's stop: a station's
     * stream closes and the item stays, to play again. With the service gone
     * ([live] false) play is the app's own resume, which starts it again.
     * False when there was nothing to run it on.
     */
    fun perform(control: WidgetControl, player: Player?, live: Boolean, resumeHere: () -> Unit): Boolean {
        if (control == WidgetControl.Play && (player == null || !live)) {
            resumeHere()
            return true
        }
        val p = player ?: return false
        when (control) {
            WidgetControl.Play -> Util.handlePlayButtonAction(p)
            WidgetControl.Pause -> Util.handlePauseButtonAction(p)
            WidgetControl.Stop -> if (p.isCommandAvailable(Player.COMMAND_STOP)) p.stop() else return false
            WidgetControl.Previous -> if (p.isCommandAvailable(Player.COMMAND_SEEK_TO_PREVIOUS)) p.seekToPrevious() else return false
            WidgetControl.Next -> if (p.isCommandAvailable(Player.COMMAND_SEEK_TO_NEXT)) p.seekToNext() else return false
            WidgetControl.SkipBack -> return SessionMedia.perform(SessionMedia.ACTION_SKIP_BACK, p)
            WidgetControl.SkipForward -> return SessionMedia.perform(SessionMedia.ACTION_SKIP_FORWARD, p)
        }
        return true
    }
}
