package com.domovoi.app.ui.stage

import com.domovoi.app.R
import com.domovoi.app.calls.AwayCallState
import com.domovoi.app.calls.AwayCallText
import com.domovoi.app.calls.CallWhy
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** A call from away's real states to the designed ones (ui/stage/CallStatus.kt). */
class CallStatusTest {
    private fun of(state: AwayCallState, muted: Boolean = false, connected: Boolean = false) =
        callStatus(state, muted, connected)

    @Test fun settingUp() {
        assertNull(of(AwayCallState.Idle))
        assertEquals(Stage.CallConnecting, of(AwayCallState.Connecting("Kitchen", AwayCallText.calling("Kitchen")))!!.stage)
        assertEquals(Stage.CallConnecting, of(AwayCallState.Connecting("Kitchen", AwayCallText.CONNECTING))!!.stage)
        val asking = of(AwayCallState.Connecting("Kitchen", AwayCallText.asking("Kitchen")))!!
        assertEquals(Stage.Asking, asking.stage)
        assertEquals("Kitchen", asking.name)
        assertEquals(Stage.Asking, of(AwayCallState.Connecting("Kitchen", AwayCallText.waitingFor("Kitchen")))!!.stage)
        assertEquals(Stage.Asking, of(AwayCallState.Live("Kitchen", false, AwayCallText.asking("Kitchen")))!!.stage)
    }

    @Test fun inCall() {
        val plain = of(AwayCallState.Live("Kitchen", false, null))!!
        assertEquals(Stage.InCall, plain.stage)
        assertTrue(plain.nextIds.isEmpty())
        assertEquals(listOf(R.string.stage_in_call_muted), of(AwayCallState.Live("Kitchen", false, null), muted = true)!!.nextIds)
        assertEquals(
            listOf(R.string.stage_in_call_muted, R.string.stage_in_call_future_proof),
            of(AwayCallState.Live("Kitchen", true, null), muted = true)!!.nextIds,
        )
    }

    private fun ended(line: String, connected: Boolean = false) = of(AwayCallState.Ended(line), connected = connected)!!

    @Test fun everyWayACallCanEnd() {
        assertEquals(Stage.NoPath, ended(AwayCallText.linkFailed("no_direct_path")).stage)
        assertEquals(Stage.NoPath, ended(AwayCallText.ended("no_direct_path")).stage)
        assertEquals(Stage.NoPath, ended(AwayCallText.REASONS.getValue("no_direct_path")).stage)
        assertEquals(Stage.CallBlocked, ended(AwayCallText.linkFailed("udp_blocked")).stage)
        assertEquals(Stage.CallTimeout, ended(AwayCallText.linkFailed("timeout")).stage)
        assertEquals(Stage.CallTimeout, ended(AwayCallText.ended("timeout")).stage)

        val hungUp = ended(AwayCallText.CALL_ENDED)
        assertEquals(Stage.CallEnded, hungUp.stage)
        assertNull(hungUp.text)

        // Every other sentence before the room answered: the call didn't go
        // through, in the house's own words.
        val others = AwayCallText.REASONS.filterKeys { it !in setOf("no_direct_path", "timeout") }.values +
            listOf("The kitchen's speaker is unplugged.", AwayCallText.COULDNT_CONNECT, AwayCallText.ended("no_answer"))
        others.forEach { line ->
            val v = ended(line)
            assertEquals(line, Stage.CallFailed, v.stage)
            assertEquals(line, v.text)
        }
        // After the call was up, the same sentence is how it ended.
        val lost = ended(AwayCallText.REASONS.getValue("link_lost"), connected = true)
        assertEquals(Stage.CallEnded, lost.stage)
        assertEquals(AwayCallText.REASONS.getValue("link_lost"), lost.text)
    }

    @Test fun cantCall() {
        val v = cantCallView(CallWhy.NO_AUDIO)
        assertEquals(Stage.CantCall, v.stage)
        assertEquals(CallWhy.NO_AUDIO, v.text)
        assertTrue(cantCallCanRetry(CallWhy.UNREACHABLE))
        assertTrue(cantCallCanRetry(CallWhy.CHECKING))
        assertTrue(!cantCallCanRetry(CallWhy.NO_ROOMS))
    }
}
