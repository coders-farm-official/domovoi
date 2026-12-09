package com.domovoi.app.widget

import androidx.media3.common.MediaMetadata
import com.domovoi.app.player.Chapter
import com.domovoi.app.player.SessionMedia

/**
 * The Now Playing home-screen widget's rules (1.6.0), as plain data the JVM
 * tests drive.
 *
 * The widget has no state of its own: it shows what the media session shows
 * ([SessionState], read off the session's player by [NowPlayingSource]),
 * so it mirrors whatever the app plays or controls — this phone, the room it
 * is casting to, or the room it is listening along with — exactly as the
 * media notification does. What differs by kind is decided here:
 *
 *  - the line under the title: the artist; a book's chapter (its author when
 *    it has no chapters); a podcast's show; a station's "live radio";
 *  - progress, where there is a length (never for a station);
 *  - the controls: play/pause for everything; previous and next for music
 *    and podcasts (and a room or a listen-along, which play music); skip
 *    back and forward for a book; play and stop for a station. A control
 *    shows only when the session would act on it, so the widget never
 *    offers a button that does nothing.
 *
 * Idle: the item still loaded in the player, with play; with nothing loaded,
 * "Nothing playing". In room mode the household side is shut (net/
 * HouseholdLock.kt): the widget says so and shows nothing of the household's.
 */
internal object NowPlayingModel {
    /** How often the progress bar moves while something plays: the widget
     *  has no animation of its own, and a home screen is not a seek bar. */
    const val TICK_MS = 30_000L

    /** The shortest wait before the next refresh (a chapter about to start). */
    const val MIN_TICK_MS = 1_000L

    /** Progress is kept to this many steps, so a tick that would not move the
     *  bar visibly sends the launcher nothing new. */
    const val PROGRESS_STEPS = 1_000

    /** A chapter counts as started this close to its start (ChapterSkip's). */
    private const val AT_START_SEC = 0.5

    fun kindOf(mediaType: Int?): NowPlayingKind = when (mediaType) {
        MediaMetadata.MEDIA_TYPE_MUSIC -> NowPlayingKind.Music
        MediaMetadata.MEDIA_TYPE_AUDIO_BOOK, MediaMetadata.MEDIA_TYPE_AUDIO_BOOK_CHAPTER -> NowPlayingKind.Audiobook
        MediaMetadata.MEDIA_TYPE_PODCAST, MediaMetadata.MEDIA_TYPE_PODCAST_EPISODE -> NowPlayingKind.Podcast
        MediaMetadata.MEDIA_TYPE_RADIO_STATION -> NowPlayingKind.Radio
        else -> NowPlayingKind.Other
    }

    /** The chapter at [positionSec]: the last one started; null before any. */
    fun chapterAt(chapters: List<Chapter>, positionSec: Double): Chapter? =
        chapters.sortedBy { it.startSec }.lastOrNull { it.startSec <= positionSec + AT_START_SEC }

    /** What the widget shows for [state]; null [state] is nothing loaded. */
    fun view(state: SessionState?, roomMode: Boolean): NowPlayingView {
        if (roomMode) return NowPlayingView.notice(Notice.RoomMode)
        if (state == null || !state.hasItem) return NowPlayingView.notice(Notice.NothingPlaying)
        val kind = kindOf(state.mediaType)
        val title = state.title?.takeIf { it.isNotBlank() }
        val artist = state.artist?.takeIf { it.isNotBlank() }
        val subtitle = when (kind) {
            NowPlayingKind.Audiobook ->
                chapterAt(state.chapters, state.positionMs / 1000.0)?.title?.takeIf { it.isNotBlank() } ?: artist
            else -> artist
        }
        val progress = if (kind == NowPlayingKind.Radio || state.durationMs <= 0) {
            null
        } else {
            ((state.positionMs.coerceAtLeast(0L).toDouble() / state.durationMs) * PROGRESS_STEPS)
                .toInt().coerceIn(0, PROGRESS_STEPS)
        }
        val playing = !state.showPlay && !state.stopped
        val main: WidgetControl? = when {
            state.stopped -> WidgetControl.Play
            !state.canPlayPause -> null
            state.showPlay -> WidgetControl.Play
            kind == NowPlayingKind.Radio && state.canStop -> WidgetControl.Stop
            else -> WidgetControl.Pause
        }
        // Stopped (a station stopped, the end of the queue, the session gone
        // with the queue still there): the item and play, nothing else.
        val (left, right) = if (state.stopped) {
            null to null
        } else {
            when (kind) {
                NowPlayingKind.Music, NowPlayingKind.Podcast, NowPlayingKind.Other ->
                    WidgetControl.Previous.takeIf { state.canPrevious } to WidgetControl.Next.takeIf { state.canNext }
                NowPlayingKind.Audiobook ->
                    WidgetControl.SkipBack.takeIf { state.skipBack } to WidgetControl.SkipForward.takeIf { state.skipForward }
                NowPlayingKind.Radio -> null to null
            }
        }
        return NowPlayingView(
            notice = null,
            kind = kind,
            title = title,
            subtitle = subtitle,
            artworkUri = state.artworkUri,
            progress = progress,
            playing = playing,
            left = left,
            main = main,
            right = right,
        )
    }

    /**
     * When to look again while [state] plays: the progress bar's next step
     * ([TICK_MS]), or sooner when a book's next chapter starts (its name is
     * the line under the title). Null when nothing would change on its own:
     * paused, stopped, a station, or nothing with a length or chapters.
     */
    fun nextRefreshMs(state: SessionState?, view: NowPlayingView): Long? {
        if (state == null || !view.playing) return null
        val chapterIn = if (view.kind == NowPlayingKind.Audiobook) {
            val pos = state.positionMs / 1000.0
            state.chapters.map { it.startSec }.filter { it > pos + AT_START_SEC }.minOrNull()
                ?.let { ((it - pos) * 1000).toLong() + 500L }
        } else {
            null
        }
        if (view.progress == null && chapterIn == null) return null
        val wait = listOfNotNull(TICK_MS.takeIf { view.progress != null }, chapterIn).min()
        return wait.coerceIn(MIN_TICK_MS, TICK_MS)
    }

    /**
     * The seconds a skip button moves, for its label and its spoken name: a
     * book's, the only kind the widget gives skips ([view]), the same as the
     * notification's for a book (SessionMedia: back 30, forward 30). Null
     * for a button that doesn't skip.
     */
    fun skipSeconds(control: WidgetControl): Int? = when (control) {
        WidgetControl.SkipBack -> (SessionMedia.BOOK_SKIP_BACK_MS / 1000).toInt()
        WidgetControl.SkipForward -> (SessionMedia.SKIP_FORWARD_MS / 1000).toInt()
        else -> null
    }

    /** Whether [control] is offered by [view]: a press from a widget drawn
     *  for an older state does nothing unless the control is still there. */
    fun offers(view: NowPlayingView, control: WidgetControl): Boolean =
        control == view.left || control == view.main || control == view.right
}

/** The kinds the widget tells apart (the session's media type). A room being
 *  cast to and listening along carry none: [Other], which plays music. */
enum class NowPlayingKind { Music, Audiobook, Podcast, Radio, Other }

/** The widget's buttons. Each runs what the media notification runs
 *  ([NowPlayingSource.perform]). */
enum class WidgetControl { Previous, SkipBack, Play, Pause, Stop, SkipForward, Next }

/** What the widget says when it shows no item. */
enum class Notice { NothingPlaying, RoomMode }

/**
 * The media session as the notification sees it, at one moment. Read on the
 * player's thread by [NowPlayingSource.read]; nothing here is the widget's own.
 */
data class SessionState(
    /** Something is loaded or controlled: the app's mini player shows. */
    val hasItem: Boolean,
    val title: String? = null,
    /** The session's line under the title (artist, author, show, "live radio";
     *  "<artist> · in <room>" while casting). */
    val artist: String? = null,
    /** MediaMetadata.mediaType; null for a room or a listen-along. */
    val mediaType: Int? = null,
    /** The artwork the widget loads (a smaller copy of the session's). */
    val artworkUri: String? = null,
    /** The notification's play/pause choice (Util.shouldShowPlayButton). */
    val showPlay: Boolean = true,
    /** Stopped: the player has the item but is idle or at the end, or the
     *  session is gone with the queue still there. Only play is offered. */
    val stopped: Boolean = false,
    val positionMs: Long = 0L,
    /** The length; 0 or less when unknown (a stream). */
    val durationMs: Long = 0L,
    val canPlayPause: Boolean = false,
    val canPrevious: Boolean = false,
    val canNext: Boolean = false,
    val canStop: Boolean = false,
    /** The session's own skip buttons (SessionMedia.buttons), as shown in the
     *  notification: a book or a podcast episode on this phone. */
    val skipBack: Boolean = false,
    val skipForward: Boolean = false,
    /** A book's chapters, on this phone. */
    val chapters: List<Chapter> = emptyList(),
)

/** What one widget draws. Small: the art and [main]. Wide: everything. */
data class NowPlayingView(
    /** Set when there is no item to show; then nothing else is. */
    val notice: Notice?,
    val kind: NowPlayingKind? = null,
    val title: String? = null,
    val subtitle: String? = null,
    val artworkUri: String? = null,
    /** 0..[NowPlayingModel.PROGRESS_STEPS]; null for no bar. */
    val progress: Int? = null,
    val playing: Boolean = false,
    /** Previous or skip back. */
    val left: WidgetControl? = null,
    /** Play, pause or stop. */
    val main: WidgetControl? = null,
    /** Next or skip forward. */
    val right: WidgetControl? = null,
) {
    val controls: List<WidgetControl> get() = listOfNotNull(left, main, right)

    companion object {
        fun notice(n: Notice) = NowPlayingView(notice = n)
    }
}
