package com.domovoi.app.player

import androidx.media3.common.Player
import com.domovoi.app.testing.CastRig
import com.domovoi.app.testing.libraryQueue
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/**
 * What the player says while it moves to the next song (the 2026-12-24
 * recording: Next flickered the button to Play, and showed the last song's
 * time under the new title). The engine's callbacks are fired by hand, in
 * ExoPlayer's order for a seek to another item.
 */
class PlayerSkipSteadyTest {

    private val rig = CastRig()
    private lateinit var listener: Player.Listener

    @Before fun setUp() {
        listener = rig.player.engineListener(rig.exo.player)
        rig.player.playItems(
            libraryQueue("Lost", "Frog", "Flava").mapIndexed { i, t -> t.copy(durationSec = 200.0 + i) },
        )
        rig.exo.positionMs = 14_000
        state(Player.STATE_READY)
        listener.onMediaItemTransition(null, Player.MEDIA_ITEM_TRANSITION_REASON_PLAYLIST_CHANGED)
        listener.onIsPlayingChanged(true)
    }

    @After fun tearDown() = rig.close()

    private fun state(s: Int) {
        rig.exo.state = s
        listener.onPlaybackStateChanged(s)
    }

    /** Next, as far as the new song still loading. */
    private fun skipToLoading() {
        rig.player.next()
        listener.onMediaItemTransition(null, Player.MEDIA_ITEM_TRANSITION_REASON_SEEK)
        state(Player.STATE_BUFFERING)
        listener.onIsPlayingChanged(false)
    }

    @Test fun theButtonStaysPauseWhileTheNextSongLoads() {
        assertTrue(rig.player.showsPause.value)
        skipToLoading()
        assertFalse("not making sound yet", rig.player.isPlaying.value)
        assertTrue("flickered to Play between songs", rig.player.showsPause.value)
    }

    @Test fun theNewTitleNeverCarriesTheOldTime() {
        assertEquals(14.0, rig.player.positionSec.value, 0.0)
        rig.player.next()
        listener.onMediaItemTransition(null, Player.MEDIA_ITEM_TRANSITION_REASON_SEEK)
        // Before any tick: the new song's start and its own length.
        assertEquals("Frog", rig.player.current?.title)
        assertEquals(0.0, rig.player.positionSec.value, 0.0)
        assertEquals(201.0, rig.player.durationSec.value, 0.0)
    }

    @Test fun tappingPauseWhileItLoadsPauses() {
        skipToLoading()
        rig.log.clear()
        rig.player.toggle()
        assertTrue(rig.actions().toString(), rig.actions().any { it.startsWith("exo.pause") })
    }

    @Test fun itShowsPlayWhenNothingWillPlay() {
        rig.exo.playWhenReady = false
        listener.onPlayWhenReadyChanged(false, Player.PLAY_WHEN_READY_CHANGE_REASON_USER_REQUEST)
        assertFalse(rig.player.showsPause.value)
        rig.exo.playWhenReady = true
        state(Player.STATE_ENDED)
        assertFalse(rig.player.showsPause.value)
        state(Player.STATE_IDLE) // a load that failed
        assertFalse(rig.player.showsPause.value)
    }

    @Test fun aSongStillLoadingItsStartHasNoPlaceToSave() {
        assertTrue(loadingAtStart(true, Player.STATE_BUFFERING, 0))
        // A pause, or a stall in the middle, is still saved.
        assertFalse(loadingAtStart(false, Player.STATE_BUFFERING, 0))
        assertFalse(loadingAtStart(true, Player.STATE_BUFFERING, 90_000))
        assertFalse(loadingAtStart(true, Player.STATE_READY, 0))
    }
}
