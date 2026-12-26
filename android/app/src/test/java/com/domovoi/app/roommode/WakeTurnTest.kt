package com.domovoi.app.roommode

import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * A Mute during a turn, undone or not, ends it: no follow-up listen opens
 * without a new wake word. Every Mute here is undone before the next look,
 * so "is the phone muted now?" would pass it wrongly.
 */
class WakeTurnTest {

    private val gate = MicSendGate(muted = false)
    private val wakeGate = gate.mutes

    /** Captures that opened, as their follow-up flag. */
    private val captures = mutableListOf<Boolean>()
    private var told = 0

    private fun muteAndUnmute() {
        gate.set(true)
        gate.set(false)
    }

    /**
     * A turn whose replies all ask a question (up to [replies] of them).
     * [duringCapture], [duringReply] and [afterReply] run inside the step
     * numbered [n], from 0.
     */
    private fun turn(
        replies: Int = 3,
        duringCapture: (n: Int) -> Unit = {},
        duringReply: (n: Int) -> Unit = {},
        afterReply: (n: Int) -> Unit = {},
        goOn: () -> Boolean = { true },
    ) {
        var asked = 0
        wakeTurn(
            gate, wakeGate,
            goOn = goOn,
            capture = { followup ->
                captures += followup
                duringCapture(captures.size - 1)
                true
            },
            awaitReply = { onFrame ->
                onFrame()
                duringReply(captures.size - 1)
                onFrame()
                onFrame()
                true
            },
            takeFollowup = {
                afterReply(captures.size - 1)
                asked++ < replies
            },
            tellMuted = { told++ },
        )
    }

    @Test
    fun `an unmuted turn follows up as long as the replies ask`() {
        turn(replies = 2)
        assertEquals(listOf(false, true, true), captures)
        assertEquals(0, told)
    }

    @Test
    fun `mute and unmute during the reply to a question opens no follow-up`() {
        turn(duringReply = { if (it == 0) muteAndUnmute() })
        assertEquals(listOf(false), captures)
        assertEquals("the house is told once", 1, told)
    }

    @Test
    fun `mute and unmute during a later question, a letter being dictated, ends it there`() {
        turn(replies = 9, duringReply = { if (it == 2) muteAndUnmute() })
        assertEquals(listOf(false, true, true), captures)
        assertEquals(1, told)
    }

    @Test
    fun `mute and unmute as the reply ends, before the follow-up opens`() {
        turn(afterReply = { if (it == 0) muteAndUnmute() })
        assertEquals(listOf(false), captures)
        assertEquals(1, told)
    }

    @Test
    fun `mute and unmute while the sent capture was still listening on`() {
        turn(duringCapture = { if (it == 0) muteAndUnmute() })
        assertEquals(listOf(false), captures)
        assertEquals(1, told)
    }

    @Test
    fun `a phone left muted says so once and listens no more`() {
        turn(duringReply = { if (it == 0) gate.set(true) })
        assertEquals(listOf(false), captures)
        assertEquals(1, told)
    }

    @Test
    fun `a Mute before the wake does not count`() {
        muteAndUnmute()
        var opened = 0
        wakeTurn(
            gate, gate.mutes,
            goOn = { true },
            capture = { opened++; true },
            awaitReply = { true },
            takeFollowup = { opened < 2 },
            tellMuted = { told++ },
        )
        assertEquals(2, opened)
        assertEquals(0, told)
    }

    @Test
    fun `muted before the first capture opens nothing and leaves the reason to the caller`() {
        muteAndUnmute()
        turn()
        assertEquals(emptyList<Boolean>(), captures)
        assertEquals(0, told)
    }

    @Test
    fun `room mode stopping is not a Mute`() {
        var running = true
        turn(duringReply = { running = false }, goOn = { running })
        assertEquals(listOf(false), captures)
        assertEquals(0, told)
    }
}
