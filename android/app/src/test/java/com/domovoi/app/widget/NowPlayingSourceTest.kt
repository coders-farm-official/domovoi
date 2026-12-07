package com.domovoi.app.widget

import android.net.TestUri
import android.net.Uri
import androidx.media3.common.C
import androidx.media3.common.ForwardingPlayer
import androidx.media3.common.MediaMetadata
import androidx.media3.common.Player
import com.domovoi.app.player.CastAwarePlayer
import com.domovoi.app.player.Chapter
import com.domovoi.app.player.PlayItem
import com.domovoi.app.player.PlayTarget
import com.domovoi.app.player.SessionMedia
import com.domovoi.app.testing.CastRig
import com.domovoi.app.testing.awaitUntil
import com.domovoi.app.testing.libraryQueue
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/**
 * The widget reads the media session's own player and runs its buttons on
 * it, the way the notification does: a real [com.domovoi.app.player.PlayerController]
 * on the JVM ([CastRig]), its session player ([CastAwarePlayer]), each kind
 * played as its screen plays it.
 */
class NowPlayingSourceTest {
    private val rig = CastRig()
    private val cast = CastAwarePlayer(rig.exo.player, rig.player)

    /**
     * The session player, with the metadata and length an ExoPlayer would
     * report for its item (the rig's engine reports neither). While casting
     * it is the session player's own: the room's.
     */
    private val session: Player = object : ForwardingPlayer(cast) {
        override fun getMediaMetadata(): MediaMetadata =
            if (rig.player.target.value is PlayTarget.Room) cast.mediaMetadata
            else cast.currentMediaItem?.mediaMetadata ?: MediaMetadata.EMPTY

        override fun getDuration(): Long {
            if (rig.player.target.value is PlayTarget.Room) return cast.duration
            if (SessionMedia.live(rig.player.current)) return C.TIME_UNSET
            return rig.player.current?.durationSec?.let { (it * 1000).toLong() } ?: C.TIME_UNSET
        }
    }

    @Before fun realUris() { SessionMedia.uriOf = { TestUri(it) } }

    @After fun tearDown() {
        SessionMedia.uriOf = { Uri.parse(it) }
        rig.close()
    }

    private val chapters = listOf(Chapter("Opening", 0.0), Chapter("The Road", 600.0), Chapter("The Inn", 1_500.0))
    private val book = PlayItem.fromBook(41, "The Long Road", "A. Writer", 2_400.0, "/api/audiobooks/41/cover", chapters)
    private val episode = PlayItem.fromEpisode(9, "Episode 9: Kettles", "The Kitchen Show", 1_800.0, null, emptyList())
    private val station = PlayItem.fromStation(5, "Radio Cellar")

    private fun play(items: List<PlayItem>, at: Int = 0, atSec: Double = 0.0) {
        rig.player.playItems(items, at)
        rig.exo.state = Player.STATE_READY
        rig.exo.playWhenReady = true
        rig.exo.positionMs = (atSec * 1000).toLong()
        rig.log.clear()
    }

    private fun own() = NowPlayingSource.Own(rig.player.current, rig.player.target.value is PlayTarget.Room)

    /** The skip buttons the service shows for what plays (PlaybackService.showButtons). */
    private fun buttons() = SessionMedia.buttons(rig.player.current, casting = rig.player.target.value is PlayTarget.Room)

    private fun state(live: Boolean = true) = NowPlayingSource.read(session, own(), live, buttons())

    private fun view(live: Boolean = true) = NowPlayingModel.view(state(live), roomMode = false)

    private fun press(control: WidgetControl, live: Boolean = true, resume: () -> Unit = {}): Boolean =
        NowPlayingSource.perform(control, session, live, resume)

    private fun exoCalls() = rig.actions().filter { it.startsWith("exo.") }.map { it.substringBefore(" [") }

    @Test fun nothingQueuedIsNothingPlaying() {
        val s = state()
        assertFalse(s.hasItem)
        assertEquals(Notice.NothingPlaying, NowPlayingModel.view(s, roomMode = false).notice)
    }

    @Test fun musicReadsTheSessionsSongWithASmallerCover() {
        play(libraryQueue("Stone Floor", "Old Barrels", "Quiet Jars"), at = 1, atSec = 50.0)
        val v = view()
        assertEquals(NowPlayingKind.Music, v.kind)
        assertEquals("Old Barrels", v.title)
        assertEquals("Kettle Band", v.subtitle)
        assertEquals(250, v.progress)
        // The session's cover (size=xl), asked for at the widget's size.
        assertTrue(v.artworkUri.orEmpty(), v.artworkUri.orEmpty().matches(Regex("http://.+/api/music/library/102/cover\\?size=m")))
        assertEquals(listOf(WidgetControl.Previous, WidgetControl.Pause, WidgetControl.Next), v.controls)
    }

    @Test fun theLastSongHasNoNext() {
        rig.exo.unavailable += Player.COMMAND_SEEK_TO_NEXT
        play(libraryQueue("Stone Floor"))
        assertEquals(listOf(WidgetControl.Previous, WidgetControl.Pause), view().controls)
    }

    @Test fun musicButtonsRunWhatTheNotificationRuns() {
        play(libraryQueue("Stone Floor", "Old Barrels"))
        assertTrue(press(WidgetControl.Pause))
        assertTrue(press(WidgetControl.Next))
        assertTrue(press(WidgetControl.Previous))
        assertTrue(press(WidgetControl.Play))
        assertEquals(listOf("exo.pause", "exo.seekToNext", "exo.seekToPrevious", "exo.play"), exoCalls())
    }

    @Test fun aBookShowsItsChapterAndItsSkipsAreTheNotifications() {
        play(listOf(book), atSec = 700.0)
        val v = view()
        assertEquals(NowPlayingKind.Audiobook, v.kind)
        assertEquals("The Long Road", v.title)
        assertEquals("The Road", v.subtitle)
        assertEquals(listOf(WidgetControl.SkipBack, WidgetControl.Pause, WidgetControl.SkipForward), v.controls)

        assertTrue(press(WidgetControl.SkipBack))
        assertTrue(press(WidgetControl.SkipForward))
        // Back 30 s (700 -> 670), then forward 30 s from there (670 -> 700):
        // the session's own skips for a book, the notification's.
        assertEquals(listOf("exo.seekTo(670000)", "exo.seekTo(700000)"), exoCalls())
    }

    @Test fun aPodcastEpisodeShowsItsShowWithPreviousAndPause() {
        rig.exo.unavailable += Player.COMMAND_SEEK_TO_NEXT
        play(listOf(episode), atSec = 60.0)
        val v = view()
        assertEquals(NowPlayingKind.Podcast, v.kind)
        assertEquals("Episode 9: Kettles", v.title)
        assertEquals("The Kitchen Show", v.subtitle)
        assertEquals(listOf(WidgetControl.Previous, WidgetControl.Pause), v.controls)
    }

    @Test fun aStationPlaysAndStopsAndStaysToPlayAgain() {
        play(listOf(station))
        val playing = view()
        assertEquals(NowPlayingKind.Radio, playing.kind)
        assertEquals("live radio", playing.subtitle)
        assertNull(playing.progress)
        assertEquals(listOf(WidgetControl.Stop), playing.controls)

        assertTrue(press(WidgetControl.Stop))
        assertEquals(listOf("exo.stop"), exoCalls())
        val stopped = view()
        assertEquals("Radio Cellar", stopped.title)
        assertEquals(listOf(WidgetControl.Play), stopped.controls)

        // Play again as media3's session would: prepare the stopped player, play.
        rig.log.clear()
        assertTrue(press(WidgetControl.Play))
        assertEquals(listOf("exo.prepare", "exo.play"), exoCalls())
    }

    @Test fun withTheServiceGoneOnlyPlayIsOfferedAndItIsTheAppsResume() {
        play(libraryQueue("Stone Floor", "Old Barrels"))
        rig.exo.playWhenReady = false
        val v = view(live = false)
        assertEquals("Stone Floor", v.title)
        assertEquals(listOf(WidgetControl.Play), v.controls)
        var resumed = 0
        assertTrue(press(WidgetControl.Play, live = false) { resumed++ })
        assertEquals(1, resumed)
        assertEquals(emptyList<String>(), exoCalls())
    }

    @Test fun withTheServiceGoneTheWidgetsPlayStartsTheServiceBeforePlaying() {
        // 160-0021 F1 (W7): pause from the widget, leave the app, a minute
        // later Android stops the media service while the player stays
        // ready. The widget's play is then the app's resume, which brings
        // the service (its session, its notification) up before it plays.
        var running = true
        rig.player.mediaService = object : com.domovoi.app.player.PlayerController.MediaService {
            override val running: Boolean get() = running
            override fun start() { rig.log += "service.start"; running = true }
            override fun release() {}
        }
        play(libraryQueue("Stone Floor", "Old Barrels"))
        assertTrue(press(WidgetControl.Pause))
        running = false
        rig.log.clear()

        assertEquals(listOf(WidgetControl.Play), view(live = false).controls)
        assertTrue(press(WidgetControl.Play, live = false) { rig.player.resume() })
        assertEquals(listOf("service.start", "exo.play"), rig.actions().map { it.substringBefore(" [") })
        assertTrue(rig.exo.playing)
    }

    @Test fun stopAndCloseWithTheServiceGoneRedrawsAsNothingPlaying() {
        // 160-0021 F2 (W8): with no session to say so, the widget still hears
        // the queue cleared, and reads nothing playing.
        play(libraryQueue("Stone Floor", "Old Barrels"))
        rig.exo.playWhenReady = false
        assertEquals("Stone Floor", view(live = false).title)
        val seen = java.util.concurrent.CopyOnWriteArrayList<Any>()
        val watching = kotlinx.coroutines.CoroutineScope(kotlinx.coroutines.Dispatchers.Unconfined)
        watching.launch { NowPlayingSource.loadedChanges(rig.player).collect { seen += it } }
        try {
            awaitUntil(what = "the first reading") { seen.size == 1 }
            assertTrue(runBlocking { rig.player.stopAndClose() })
            awaitUntil(what = "a change for the cleared queue") { seen.size == 2 }
            assertEquals(Notice.NothingPlaying, view(live = false).notice)
        } finally {
            watching.cancel()
        }
    }

    @Test fun aNewItemOrACastIsAChangeAndAReadingOfTheSameIsNot() {
        play(libraryQueue("Stone Floor", "Old Barrels"))
        val seen = java.util.concurrent.CopyOnWriteArrayList<Any>()
        val watching = kotlinx.coroutines.CoroutineScope(kotlinx.coroutines.Dispatchers.Unconfined)
        watching.launch { NowPlayingSource.loadedChanges(rig.player).collect { seen += it } }
        try {
            awaitUntil(what = "the first reading") { seen.size == 1 }
            // A pause is the session's to tell, not this.
            rig.player.pause()
            Thread.sleep(50)
            assertEquals(1, seen.size)
            // Another song (libraryQueue numbers from 101 each time).
            play(listOf(PlayItem.fromTrack(301, "Quiet Jars", "Kettle Band", "Cellar", 200.0)))
            awaitUntil(what = "a change for the new item") { seen.size == 2 }
            rig.room("office", "play", "Quiet Jars", 0.0)
            runBlocking { rig.player.castTo("office") }
            awaitUntil(what = "a change for the cast") { (seen.last() as List<*>).last() == PlayTarget.Room("office") }
        } finally {
            watching.cancel()
        }
    }

    @Test fun whileCastingItShowsTheRoomAndItsButtonsGoToTheRoom() {
        play(libraryQueue("Stone Floor", "Old Barrels", "Quiet Jars"), at = 1)
        rig.room("office", "play", "Old Barrels", 50.0)
        runBlocking { rig.player.castTo("office") }
        rig.awaitRemote("office")
        rig.log.clear()

        val v = view()
        assertEquals(NowPlayingKind.Other, v.kind)
        assertEquals("Old Barrels", v.title)
        assertEquals("Kettle Band · in office", v.subtitle)
        assertEquals(250, v.progress)
        assertEquals(listOf(WidgetControl.Previous, WidgetControl.Pause, WidgetControl.Next), v.controls)
        assertNull("no artwork for a room", v.artworkUri)

        assertTrue(press(WidgetControl.Next))
        rig.awaitLog("POST /api/music/skip/office")
        assertTrue(press(WidgetControl.Pause))
        rig.awaitLog("POST /api/music/pause/office")
        assertTrue("the phone was driven: ${rig.actions()}", exoCalls().isEmpty())
    }

    @Test fun aBookBeingCastHasNoSkips() {
        // A room has no seek: the notification drops the skips while casting,
        // and so does the widget.
        val s = NowPlayingSource.read(session, NowPlayingSource.Own(book, casting = true), live = true, buttons = SessionMedia.buttons(book, casting = true))
        assertFalse(s.skipBack || s.skipForward)
        assertTrue(s.chapters.isEmpty())
    }

    @Test fun aClearedQueueIsNothingPlaying() {
        play(libraryQueue("Stone Floor"))
        rig.player.clearQueue()
        assertEquals(Notice.NothingPlaying, view().notice)
    }
}
