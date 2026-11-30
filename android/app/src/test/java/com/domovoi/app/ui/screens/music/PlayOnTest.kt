package com.domovoi.app.ui.screens.music

import androidx.compose.runtime.CompositionLocalProvider
import com.domovoi.app.LocalApp
import com.domovoi.app.player.PlayTarget
import com.domovoi.app.testing.HeadlessUi
import com.domovoi.app.testing.NodeTree
import com.domovoi.app.testing.appWith
import com.domovoi.app.testing.composeTest
import com.domovoi.app.testing.testPlayer
import com.domovoi.app.testing.texts
import com.domovoi.app.testing.withHeadlessWindow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * "Play on…" (core-0087/0088/0089): the owner couldn't find how to send his
 * phone's queue to a room. The labelled button sits by the transport on the
 * mini player's sheet and on Music → Player; it says where the queue plays,
 * and it isn't there when there is nowhere to send it.
 */
class PlayOnTest {

    @Suppress("UNCHECKED_CAST")
    private fun <T> writable(flow: StateFlow<T>) = flow as MutableStateFlow<T>

    @Test fun theLabelSaysWhereTheQueuePlays() {
        assertEquals("Play on…", playOnLabel(PlayTarget.Local))
        assertEquals("Playing on dining room", playOnLabel(PlayTarget.Room("dining room")))
    }

    @Test fun itShowsOnlyWithSomewhereToSendTheQueue() {
        assertTrue(showsPlayOn(listOf("garage"), PlayTarget.Local))
        // No rooms, or the house out of reach (no rooms read): nothing to pick.
        assertFalse(showsPlayOn(emptyList(), PlayTarget.Local))
        // While casting it stays, to come back to this phone.
        assertTrue(showsPlayOn(emptyList(), PlayTarget.Room("garage")))
    }

    /** The texts [PlayOnButton] shows over [rooms] with the player at [target]
     *  (read while composed: the tree is torn down after). */
    private fun composed(rooms: List<String>, target: PlayTarget): List<String> {
        val player = testPlayer()
        writable(player.target).value = target
        val app = appWith(player)
        val tree = NodeTree()
        var texts = emptyList<String>()
        withHeadlessWindow {
            composeTest(tree) {
                setContent {
                    HeadlessUi {
                        CompositionLocalProvider(LocalApp provides app) { PlayOnButton(rooms) }
                    }
                }
                settle()
                texts = tree.texts()
            }
        }
        return texts
    }

    @Test fun theButtonIsLabelledOnThePhone() {
        val texts = composed(listOf("garage", "dining room"), PlayTarget.Local)
        assertTrue(texts.toString(), "Play on…" in texts)
    }

    @Test fun theButtonNamesTheRoomWhileCasting() {
        val texts = composed(listOf("garage", "dining room"), PlayTarget.Room("dining room"))
        assertTrue(texts.toString(), "Playing on dining room" in texts)
    }

    @Test fun noRoomsNoButton() {
        assertFalse(composed(emptyList(), PlayTarget.Local).any { it.startsWith("Play") })
        // ...and with rooms it is there (the same composition, so the
        // absence above is the rule, not a tree that never composed).
        assertTrue(composed(listOf("garage"), PlayTarget.Local).isNotEmpty())
    }
}
