package com.domovoi.app.ui.screens.chat

import com.domovoi.app.away.AwayPendingState
import com.domovoi.app.away.AwayText
import com.domovoi.app.away.AwayRecheck
import com.domovoi.app.away.AwayTrigger
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.yield
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Security's condition 1 for parked messages: after the chat is closed and
 * opened again, no automatic trigger (the network returning, a resume, an
 * open, the outbox's wake-up) sends them; only the person's tap does, once,
 * with the same client id. Built from the pieces the conversation uses:
 * awayPark / awayUnsentOf / awayRestore, a real AwayOutbox, and the recheck plan.
 */
class AwayUnsentNoAutoSendTest {
    private fun sent(text: String, id: String, wrote: Boolean = false) =
        AwayEntry(LiveMessage("user", text), clientId = id, text = text).also { it.sending = true; it.mayHaveSent = wrote }

    private suspend fun settle(done: () -> Boolean) {
        repeat(5_000) { if (done()) return; yield() }
        error("did not settle")
    }

    @Test(timeout = 30_000) fun noTriggerSendsARestoredMessageOnlyATapDoesAndWithTheSameId() = runBlocking {
        // Closing the chat: both are parked.
        val shelf = AwayUnsentShelf<AwayEntry>()
        val first = listOf(sent("waiting", "id-wait"), sent("written", "id-wrote", wrote = true))
        val unsent = awayUnsentOf(first)
        unsent.forEach(::awayPark)
        shelf.park("http://a", 7L, unsent)

        // A new conversation state and a fresh outbox whose every request is recorded.
        val entries = mutableListOf<AwayEntry>()
        awayRestore(shelf, "http://a", 7L, entries)
        assertEquals(listOf("id-wait", "id-wrote"), entries.map { it.clientId })
        val requests = mutableListOf<String>()
        val outbox = AwayOutbox<AwayEntry>(
            this,
            attempt = { e -> requests.add(e.clientId!!); AwayAttempt.Reached },
            gaveUp = { },
            pause = { awaitCancellation() },
        )
        assertEquals(AwayText.NOT_SENT, awayNotSentHeadline(entries[0]))
        assertEquals(AwayText.MAY_HAVE_BEEN_SENT, awayNotSentHeadline(entries[1]))

        // Every automatic trigger the re-check has, with something to catch up.
        var clock = 0L
        val recheck = AwayRecheck(clock = { clock })
        listOf(AwayTrigger.Network, AwayTrigger.Resume, AwayTrigger.Open, AwayTrigger.Network).forEach { t ->
            clock += 60_000
            val plan = recheck.plan(t, "http://a", AwayPendingState(pendingSend = outbox.waiting.value > 0, lostReply = false, failureLine = true))
            if (plan.retrySend) outbox.retryNow()
            assertFalse("restored messages are not pending sends", plan.retrySend)
            assertFalse(plan.askReply)
        }
        assertFalse(outbox.retryNow())
        repeat(300) { yield() }
        assertTrue("no request from any trigger: $requests", requests.isEmpty())
        assertEquals(0, outbox.waiting.value)

        // The person taps "Tap to retry" on the first (send again, as the screen does).
        fun tap(e: AwayEntry) {
            e.failed = null
            e.retryable = true
            e.sending = true
            outbox.enqueue(e)
        }
        tap(entries[0])
        settle { requests.size == 1 }
        repeat(300) { yield() }
        assertEquals(listOf("id-wait"), requests)

        // And on the second: exactly one more request, its own id.
        tap(entries[1])
        settle { requests.size == 2 }
        repeat(300) { yield() }
        assertEquals(listOf("id-wait", "id-wrote"), requests)
        outbox.close()
    }

}
