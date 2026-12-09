package com.domovoi.app.player

import com.domovoi.app.testing.CastRig
import com.domovoi.app.testing.libraryQueue
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/**
 * 160-0021 F1, in the 1.5.0 app: play a song, pause, leave the app, wait a
 * minute. Android stops the media service while the player stays ready
 * with its queue, and a play then was heard with no media session, no
 * notification and nothing that could stop it: the play started the service
 * again only from STATE_IDLE. Every way of playing the loaded queue on the
 * phone now brings the service (and with it the session and the
 * notification) up first, whatever state the player is in.
 */
class PlayerResumeServiceTest {
    private val rig = CastRig()

    /** The media service as the player sees it: up or not, and its starts,
     *  in the rig's log beside the player's own calls. */
    private val service = object : PlayerController.MediaService {
        override var running = false
        override fun start() {
            rig.log += "service.start"
            running = true
        }
        override fun release() {
            rig.log += "service.release"
        }
    }

    @Before fun setUp() {
        rig.player.mediaService = service
        rig.player.playItems(libraryQueue("Stone Floor", "Kettle Song", "Cellar Door"))
        rig.player.pause()
        assertEquals(androidx.media3.common.Player.STATE_READY, rig.exo.state)
        // A minute later, in the background: Android stops the service.
        service.running = false
        rig.log.clear()
    }

    @After fun tearDown() = rig.close()

    private fun calls(): List<String> = rig.log.filter { it == "service.start" || it.startsWith("exo.play") || it.startsWith("exo.prepare") }
        .map { it.substringBefore(" [") }

    @Test fun playAfterTheServiceStoppedStartsItBeforePlaying() {
        rig.player.resume()
        assertEquals(listOf("service.start", "exo.play"), calls())
        assertTrue(rig.exo.playing)
    }

    @Test fun theMiniPlayersToggleStartsItToo() {
        rig.player.toggle()
        assertEquals(listOf("service.start", "exo.play"), calls())
    }

    @Test fun aQueueRowTappedStartsItToo() {
        rig.player.jumpTo(2)
        assertEquals(listOf("service.start", "exo.play"), calls())
    }

    @Test fun withTheServiceStillUpPlayOnlyPlays() {
        service.running = true
        rig.player.resume()
        assertEquals(listOf("exo.play"), calls())
    }

    @Test fun fromIdleItStartsTheServiceAndPreparesAsBefore() {
        // The notification swiped away while paused: the player is stopped.
        service.running = true
        rig.exo.state = androidx.media3.common.Player.STATE_IDLE
        rig.player.resume()
        assertEquals(listOf("service.start", "exo.prepare", "exo.play"), calls())
    }

    @Test fun clearingTheQueueLetsGoOfTheService() {
        rig.player.clearQueue()
        assertTrue("service.release" in rig.log)
    }
}
