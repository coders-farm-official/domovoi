package com.domovoi.app.widget

import androidx.media3.common.MediaMetadata
import com.domovoi.app.player.Chapter
import com.domovoi.app.widget.WidgetControl.Next
import com.domovoi.app.widget.WidgetControl.Pause
import com.domovoi.app.widget.WidgetControl.Play
import com.domovoi.app.widget.WidgetControl.Previous
import com.domovoi.app.widget.WidgetControl.SkipBack
import com.domovoi.app.widget.WidgetControl.SkipForward
import com.domovoi.app.widget.WidgetControl.Stop
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The Now Playing widget's rules (1.6.0), from the media session's state to
 * what the widget draws: each kind's line under the title, progress, the
 * buttons that fit it and only those that can act, idle, and room mode.
 */
class NowPlayingModelTest {
    private val music = SessionState(
        hasItem = true, title = "Stone Floor", artist = "Kettle Band",
        mediaType = MediaMetadata.MEDIA_TYPE_MUSIC,
        artworkUri = "http://192.0.2.1:6369/api/music/library/7/cover?size=m",
        showPlay = false, positionMs = 50_000, durationMs = 200_000,
        canPlayPause = true, canPrevious = true, canNext = true, canStop = true,
    )

    private val chapters = listOf(Chapter("Opening", 0.0), Chapter("The Road", 600.0), Chapter("The Inn", 1_500.0))

    private val book = SessionState(
        hasItem = true, title = "The Long Road", artist = "A. Writer",
        mediaType = MediaMetadata.MEDIA_TYPE_AUDIO_BOOK,
        showPlay = false, positionMs = 700_000, durationMs = 2_400_000,
        canPlayPause = true, canPrevious = true, canNext = true, canStop = true,
        skipBack = true, skipForward = true, chapters = chapters,
    )

    private val episode = music.copy(
        title = "Episode 9: Kettles", artist = "The Kitchen Show",
        mediaType = MediaMetadata.MEDIA_TYPE_PODCAST_EPISODE,
        skipBack = true, skipForward = true,
    )

    private val station = SessionState(
        hasItem = true, title = "Radio Cellar", artist = "live radio",
        mediaType = MediaMetadata.MEDIA_TYPE_RADIO_STATION,
        showPlay = false, positionMs = 90_000, durationMs = 0,
        canPlayPause = true, canPrevious = false, canNext = false, canStop = true,
    )

    /** Casting to a room: the session's own words, no media type. */
    private val room = SessionState(
        hasItem = true, title = "Old Barrels", artist = "Kettle Band · in office",
        mediaType = null, showPlay = false, positionMs = 5_000, durationMs = 200_000,
        canPlayPause = true, canPrevious = true, canNext = true, canStop = true,
    )

    private fun view(s: SessionState?, roomMode: Boolean = false) = NowPlayingModel.view(s, roomMode)

    // ---- what each kind shows ------------------------------------------------

    @Test fun musicShowsTheSongTheArtistProgressAndPreviousPauseNext() {
        val v = view(music)
        assertNull(v.notice)
        assertEquals(NowPlayingKind.Music, v.kind)
        assertEquals("Stone Floor", v.title)
        assertEquals("Kettle Band", v.subtitle)
        assertEquals(music.artworkUri, v.artworkUri)
        assertEquals(250, v.progress)
        assertTrue(v.playing)
        assertEquals(listOf(Previous, Pause, Next), v.controls)
        assertEquals(Pause, v.main)
    }

    @Test fun aBookShowsItsChapterUnderTheTitleAndSkipsBackAndForward() {
        val v = view(book)
        assertEquals(NowPlayingKind.Audiobook, v.kind)
        assertEquals("The Long Road", v.title)
        assertEquals("The Road", v.subtitle)
        assertEquals(listOf(SkipBack, Pause, SkipForward), v.controls)
        // Next and previous are the session's (by chapter), but the widget
        // gives a book the skips, as asked.
        assertFalse(Next in v.controls || Previous in v.controls)
    }

    @Test fun aBookWithoutChaptersShowsItsAuthor() {
        assertEquals("A. Writer", view(book.copy(chapters = emptyList())).subtitle)
        // Before the first chapter starts: the author too.
        assertEquals("A. Writer", view(book.copy(chapters = listOf(Chapter("Late", 900.0)), positionMs = 10_000)).subtitle)
    }

    @Test fun aBookFollowsItsChapters() {
        assertEquals("Opening", view(book.copy(positionMs = 0)).subtitle)
        assertEquals("The Inn", view(book.copy(positionMs = 1_499_600)).subtitle)
        assertEquals("The Inn", view(book.copy(positionMs = 2_000_000)).subtitle)
    }

    @Test fun aBookWithoutTheSessionsSkipsOffersOnlyPlayPause() {
        // While casting the notification has no skips (a room has no seek):
        // the widget offers none either.
        val v = view(book.copy(skipBack = false, skipForward = false))
        assertEquals(listOf(Pause), v.controls)
    }

    @Test fun aPodcastShowsTheEpisodeAndItsShowWithPreviousAndNext() {
        val v = view(episode)
        assertEquals(NowPlayingKind.Podcast, v.kind)
        assertEquals("Episode 9: Kettles", v.title)
        assertEquals("The Kitchen Show", v.subtitle)
        assertEquals(listOf(Previous, Pause, Next), v.controls)
    }

    @Test fun aStationShowsLiveRadioNoProgressAndPlayStop() {
        val playing = view(station.copy(durationMs = 3_600_000))
        assertEquals(NowPlayingKind.Radio, playing.kind)
        assertEquals("Radio Cellar", playing.title)
        assertEquals("live radio", playing.subtitle)
        assertNull("a station has no progress, whatever its stream says", playing.progress)
        assertEquals(listOf(Stop), playing.controls)

        val paused = view(station.copy(showPlay = true))
        assertEquals(listOf(Play), paused.controls)
        assertFalse(paused.playing)
    }

    @Test fun aStationWithoutStopIsPaused() {
        assertEquals(listOf(Pause), view(station.copy(canStop = false)).controls)
    }

    @Test fun aStationNeverOffersPreviousOrNextEvenIfTheSessionDoes() {
        assertEquals(listOf(Stop), view(station.copy(canPrevious = true, canNext = true)).controls)
    }

    @Test fun aRoomBeingCastToShowsTheRoomsSongAndItsControls() {
        val v = view(room)
        assertEquals(NowPlayingKind.Other, v.kind)
        assertEquals("Old Barrels", v.title)
        assertEquals("Kettle Band · in office", v.subtitle)
        assertEquals(25, v.progress)
        assertEquals(listOf(Previous, Pause, Next), v.controls)
    }

    // ---- never a control that can't act ---------------------------------------

    @Test fun onlyTheControlsTheSessionWouldRunAreShown() {
        assertEquals(listOf(Previous, Pause), view(music.copy(canNext = false)).controls)
        assertEquals(listOf(Pause, Next), view(music.copy(canPrevious = false)).controls)
        assertEquals(listOf(Previous, Next), view(music.copy(canPlayPause = false)).controls)
        assertEquals(listOf(SkipBack, Pause), view(book.copy(skipForward = false)).controls)
    }

    @Test fun pausedShowsPlay() {
        val v = view(music.copy(showPlay = true))
        assertEquals(listOf(Previous, Play, Next), v.controls)
        assertFalse(v.playing)
    }

    @Test fun aPressCountsOnlyWhileTheWidgetStillOffersIt() {
        val v = view(music.copy(canNext = false))
        assertTrue(NowPlayingModel.offers(v, Pause))
        assertTrue(NowPlayingModel.offers(v, Previous))
        assertFalse(NowPlayingModel.offers(v, Next))
        assertFalse(NowPlayingModel.offers(v, Play))
        val nothing = view(null)
        WidgetControl.entries.forEach { assertFalse(NowPlayingModel.offers(nothing, it)) }
    }

    // ---- idle -----------------------------------------------------------------

    @Test fun stoppedShowsTheLastItemWithPlayOnly() {
        for (s in listOf(music, book, episode, station, room)) {
            val v = view(s.copy(stopped = true, showPlay = true))
            assertEquals(s.title, v.title)
            assertNull(v.notice)
            assertEquals(listOf(Play), v.controls)
            assertFalse(v.playing)
        }
        // Even when the session itself would not (it is gone): play goes
        // through the app's own resume.
        assertEquals(listOf(Play), view(music.copy(stopped = true, canPlayPause = false)).controls)
    }

    @Test fun withNothingLoadedItSaysNothingPlaying() {
        for (v in listOf(view(null), view(SessionState(hasItem = false)), view(music.copy(hasItem = false)))) {
            assertEquals(Notice.NothingPlaying, v.notice)
            assertNull(v.title)
            assertNull(v.artworkUri)
            assertNull(v.progress)
            assertEquals(emptyList<WidgetControl>(), v.controls)
        }
    }

    @Test fun anItemWithNoTitleIsStillShown() {
        val v = view(music.copy(title = " "))
        assertNull(v.notice)
        assertNull(v.title)
        assertEquals(listOf(Previous, Pause, Next), v.controls)
    }

    // ---- room mode ---------------------------------------------------------------

    @Test fun inRoomModeItShowsNothingOfTheHouseholdsAndNoControls() {
        for (s in listOf(null, music, book, station, room, music.copy(stopped = true))) {
            val v = view(s, roomMode = true)
            assertEquals(Notice.RoomMode, v.notice)
            assertNull(v.title)
            assertNull(v.subtitle)
            assertNull(v.artworkUri)
            assertEquals(emptyList<WidgetControl>(), v.controls)
            assertNull(NowPlayingModel.nextRefreshMs(s, v))
        }
    }

    // ---- kinds and progress ------------------------------------------------------

    @Test fun kindsComeFromTheSessionsMediaType() {
        assertEquals(NowPlayingKind.Music, NowPlayingModel.kindOf(MediaMetadata.MEDIA_TYPE_MUSIC))
        assertEquals(NowPlayingKind.Audiobook, NowPlayingModel.kindOf(MediaMetadata.MEDIA_TYPE_AUDIO_BOOK))
        assertEquals(NowPlayingKind.Audiobook, NowPlayingModel.kindOf(MediaMetadata.MEDIA_TYPE_AUDIO_BOOK_CHAPTER))
        assertEquals(NowPlayingKind.Podcast, NowPlayingModel.kindOf(MediaMetadata.MEDIA_TYPE_PODCAST_EPISODE))
        assertEquals(NowPlayingKind.Radio, NowPlayingModel.kindOf(MediaMetadata.MEDIA_TYPE_RADIO_STATION))
        assertEquals(NowPlayingKind.Other, NowPlayingModel.kindOf(null))
        assertEquals(NowPlayingKind.Other, NowPlayingModel.kindOf(MediaMetadata.MEDIA_TYPE_VIDEO))
    }

    @Test fun progressIsBoundedAndAbsentWithoutALength() {
        assertNull(view(music.copy(durationMs = 0)).progress)
        assertNull(view(music.copy(durationMs = -1)).progress)
        assertEquals(0, view(music.copy(positionMs = -5)).progress)
        assertEquals(NowPlayingModel.PROGRESS_STEPS, view(music.copy(positionMs = 999_999)).progress)
    }

    // ---- when it redraws on its own -------------------------------------------------

    @Test fun itTicksOnlyWhilePlayingSomethingWithALengthOrChapters() {
        assertEquals(NowPlayingModel.TICK_MS, NowPlayingModel.nextRefreshMs(music, view(music)))
        assertEquals(NowPlayingModel.TICK_MS, NowPlayingModel.nextRefreshMs(room, view(room)))
        val paused = music.copy(showPlay = true)
        assertNull(NowPlayingModel.nextRefreshMs(paused, view(paused)))
        assertNull(NowPlayingModel.nextRefreshMs(station, view(station)))
        val stream = music.copy(durationMs = 0)
        assertNull(NowPlayingModel.nextRefreshMs(stream, view(stream)))
        assertNull(NowPlayingModel.nextRefreshMs(null, view(null)))
    }

    @Test fun aBookTicksWhenItsNextChapterStarts() {
        val nearInn = book.copy(positionMs = 1_495_000)
        assertEquals(5_500L, NowPlayingModel.nextRefreshMs(nearInn, view(nearInn)))
        val lastChapter = book.copy(positionMs = 2_000_000)
        assertEquals(NowPlayingModel.TICK_MS, NowPlayingModel.nextRefreshMs(lastChapter, view(lastChapter)))
    }

    @Test fun aBooksSkipButtonsSayThirtySecondsEachWay() {
        // The owner's spec (2026-12-04): back 30, forward 30, as the
        // notification skips a book (SessionMedia).
        assertEquals(30, NowPlayingModel.skipSeconds(SkipBack))
        assertEquals(30, NowPlayingModel.skipSeconds(SkipForward))
        assertNull(NowPlayingModel.skipSeconds(Play))
        assertNull(NowPlayingModel.skipSeconds(Next))
    }
}
