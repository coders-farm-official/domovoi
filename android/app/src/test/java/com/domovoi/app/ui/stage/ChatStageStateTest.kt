package com.domovoi.app.ui.stage

import com.domovoi.app.away.AwayLink
import com.domovoi.app.away.AwayText
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** The one stage clock and "Try now" (ui/stage/ChatStageState.kt). */
class ChatStageStateTest {
    private fun status(link: AwayLink) = chatStatus(ChatStatusInput(link))

    private val connecting = status(AwayLink.Connecting())
    private val cantReach = status(AwayLink.Failed(AwayText.UNREACHABLE))
    private val notAnswering = status(AwayLink.Failed(AwayText.NOT_ANSWERING))
    private val connected = status(AwayLink.Connected)

    private fun ChatStageState.at(s: ChatStatus, now: Long, house: String = "a#0"): StageView? {
        update(s, house, now)
        return view(s, null, now)
    }

    @Test fun aSecondScreenDoesNotStartTheSlowLineOver() {
        val state = ChatStageState()
        assertNull("not in the first second", state.at(connecting, 0))
        assertFalse(state.at(connecting, 5_000)!!.slow)
        // The chat list, then a conversation: the same state, the same clock.
        assertTrue(state.at(connecting, 20_000)!!.slow)
        assertEquals(1_000L, ChatStageState().also { it.update(connecting, "a#0", 0) }.nextChange(connecting, null, 0))
        assertNull("another run of the link starts over", state.at(connecting, 21_000, house = "a#1"))
        assertNull("and another house", state.at(connecting, 60_000, house = "b#1"))
    }

    @Test fun aFailedTryIsSaidOnTheStateItEndedIn() {
        val state = ChatStageState()
        state.at(cantReach, 0)
        assertTrue(state.beginTry())
        assertFalse("one at a time", state.beginTry())
        assertEquals(0, state.at(cantReach, 100)!!.retried)
        state.endTry(false, 2_000)
        // The state moved while the try ran: still said.
        assertEquals(1, state.at(notAnswering, 2_001)!!.retried)
        assertEquals(1, state.at(notAnswering, 11_999)!!.retried)
    }

    @Test fun theTriedLineHasItsTime() {
        val state = ChatStageState()
        state.at(cantReach, 0)
        state.beginTry()
        state.endTry(false, 1_000)
        assertEquals(1, state.at(cantReach, 1_000)!!.retried)
        assertEquals(11_000L, state.nextChange(cantReach, null, 1_000))
        assertEquals(0, state.at(cantReach, 11_000)!!.retried)
        state.beginTry()
        state.endTry(false, 20_000)
        assertEquals("each failure counts on", 2, state.at(cantReach, 20_000)!!.retried)
        assertEquals("gone at the next change", 0, state.at(notAnswering, 20_500)!!.retried)
    }

    @Test fun aGivenUpOrGoodTrySaysNothing() {
        val state = ChatStageState()
        state.at(cantReach, 0)
        state.beginTry()
        state.endTry(null, 1_000)
        assertFalse(state.trying)
        assertEquals(0, state.at(cantReach, 1_000)!!.retried)
        state.beginTry()
        state.endTry(true, 2_000)
        assertEquals(0, state.at(cantReach, 2_000)!!.retried)
    }

    @Test fun connectedIsSaidOnceAfterAWait() {
        val state = ChatStageState()
        state.at(connecting, 0)
        assertEquals(Stage.Ready, state.at(connected, 4_000)!!.stage)
        assertEquals("seen again by the other screen", Stage.Ready, state.at(connected, 5_000)!!.stage)
        assertNull(state.at(connected, 6_000))
    }
}
