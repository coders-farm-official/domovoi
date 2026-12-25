package com.domovoi.app.player

import com.domovoi.app.testing.CastRig
import com.domovoi.app.testing.awaitUntil
import com.domovoi.app.testing.libraryQueue
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.concurrent.CountDownLatch

/**
 * Casting (2026-12-24): the room is read again straight after a button, a
 * reading overtaken by the press is never shown, and the cover is the song of
 * that same reading.
 */
class PlayerCastRefreshTest {
    private val rig = CastRig()
    private val player get() = rig.player
    private val queue = libraryQueue("Stone Floor", "Old Barrels", "Quiet Jars")

    /** Well inside the 2 s poll: only a read made for the press is this soon. */
    private val soon = 1_200L

    @After fun tearDown() = rig.close()

    private fun casting() {
        player.playItems(queue, 0)
        rig.room("office", "play", "Stone Floor", 3.0, trackId = 101)
        runBlocking { player.castTo("office") }
        rig.awaitRemote("office")
    }

    /** Returns just after a poll has read the room, so the next is 2 s off. */
    private fun afterAPoll() {
        rig.log.clear()
        rig.awaitLog("GET /api/music/now-playing")
        Thread.sleep(200)
    }

    private fun showsSoon(title: String, state: String = "play") =
        awaitUntil(soon, "$title, $state") {
            player.remote.value?.title == title && player.remote.value?.state == state
        }

    @Test fun nextPreviousAndPauseReadTheRoomAtOnce() {
        casting()
        afterAPoll()
        rig.room("office", "play", "Old Barrels", 0.0, trackId = 102)
        player.next()
        showsSoon("Old Barrels")

        afterAPoll()
        rig.room("office", "play", "Stone Floor", 0.0, trackId = 101)
        player.prev()
        showsSoon("Stone Floor")

        afterAPoll()
        rig.room("office", "pause", "Stone Floor", 5.0, trackId = 101)
        player.pause()
        showsSoon("Stone Floor", "pause")
    }

    @Test fun aRowPickedInTheRoomsOwnQueueIsReadAtOnce() {
        casting()
        afterAPoll()
        rig.room("office", "play", "Quiet Jars", 0.0, trackId = 103)
        player.rereadRoom("office")
        showsSoon("Quiet Jars")
    }

    @Test fun aReadingAskedBeforeThePressNeverBringsTheOldSongBack() {
        casting()
        val release = CountDownLatch(1)
        rig.log.clear()
        rig.holdRead = release
        rig.awaitLog("held now-playing")
        rig.room("office", "play", "Old Barrels", 0.0, trackId = 102)
        player.next()
        showsSoon("Old Barrels")
        release.countDown()
        Thread.sleep(500)
        assertEquals("Old Barrels", player.remote.value?.title)
    }

    @Test fun theCoverIsTheSongOfTheSameReading() {
        val q = libraryQueue("Stone Floor", "Old Barrels")
        fun reading(trackId: Long?) = RemoteNowPlaying("office", "play", "t", "a", 1.0, 2.0, trackId)
        assertEquals(q[1].coverPath, roomCoverPath(q, reading(102)))
        // Added in the room: the library's cover for it.
        assertEquals("/api/music/library/900/cover", roomCoverPath(q, reading(900)))
        // A stream, or nothing read yet: none.
        assertNull(roomCoverPath(q, reading(null)))
        assertNull(roomCoverPath(q, null))
        casting()
        val art = player.roomArtworkUrl(player.remote.value)!!
        assertTrue(art, art.contains("/api/music/library/101/cover") && art.contains("size=xl"))
    }
}
