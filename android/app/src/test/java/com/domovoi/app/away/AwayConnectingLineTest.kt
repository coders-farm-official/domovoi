package com.domovoi.app.away

import com.domovoi.app.ui.screens.chat.LiveMessage
import com.domovoi.app.ui.screens.chat.awayAnswered
import com.domovoi.app.ui.screens.chat.awayTopLine
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** "Connecting to your house…" doesn't stay above a reply that has arrived. */
class AwayConnectingLineTest {
    private class NoTransport : AwayTransport {
        override suspend fun open(e: AwayEnrolment): AwayStream = throw java.io.IOException("none")
        override fun stop() {}
    }

    @Test(timeout = 30_000) fun anAnswerFromTheActiveHouseTakesConnectingDownDuringADial() = runBlocking {
        val dialling = CompletableDeferred<AwayConnection>()
        val session = AwaySession(
            NoTransport(), { AwayEnrolment("t", "n", "x.onion", 1, "h", 1) }, "1",
            CoroutineScope(Dispatchers.Unconfined),
            opener = { _, _, _ -> dialling.await() },
            currentServer = { "http://house" },
        )
        session.acquire()
        val dial = launch(start = CoroutineStart.UNDISPATCHED) { session.connection() }
        assertEquals(AwayLink.Connecting(), session.link.value)
        session.noteHouseAnswered("http://other")
        assertEquals("another house's answer says nothing", AwayLink.Connecting(), session.link.value)
        session.noteHouseAnswered("http://house")
        assertEquals(AwayLink.Idle, session.link.value)
        dial.cancelAndJoin()
        session.release()
    }

    @Test fun connectingIsNotSaidOverAReplyOnScreen() {
        assertNull(awayTopLine(AwayLink.Connecting(), null, failedUnderMessage = false, answered = true))
        assertEquals(AwayText.CONNECTING, awayTopLine(AwayLink.Connecting(), null, failedUnderMessage = false))
        assertEquals(
            "a failure is still said",
            AwayText.UNREACHABLE,
            awayTopLine(AwayLink.Failed(AwayText.UNREACHABLE), null, failedUnderMessage = false, answered = true),
        )
    }

    @Test fun onlyAReplyWithTextCountsAsAnswered() {
        assertTrue(awayAnswered(LiveMessage("assistant", "hello")))
        assertFalse("still waited for", awayAnswered(LiveMessage("assistant", "", pending = true)))
        assertFalse(awayAnswered(LiveMessage("user", "hi")))
        assertFalse(awayAnswered(null))
    }
}
