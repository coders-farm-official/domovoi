package com.domovoi.app.ui.screens.chat

import com.domovoi.app.away.AwayPendingState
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
 * F1: when the network returns, a message waiting in the outbox is tried
 * again at once with the same client id; one that was taken back or ran out
 * its window is never started by a trigger.
 */
class AwayRecheckOutboxTest {
    private data class Msg(val name: String, val clientId: String)

    /** An outbox whose pause only ends when woken (or cancelled); the house is
     *  down for the first [upAfter] tries, then stores each id once. */
    private class Rig(scope: kotlinx.coroutines.CoroutineScope, private val upAfter: Int, window: Long = 300_000L) {
        var clock = 0L
        val tries = mutableListOf<Msg>()
        val stored = LinkedHashSet<String>()
        val gaveUp = mutableListOf<String>()
        val outbox = AwayOutbox<Msg>(
            scope,
            attempt = { m ->
                tries.add(m)
                if (tries.size <= upAfter) AwayAttempt.Unreachable else { stored.add(m.clientId); AwayAttempt.Reached }
            },
            gaveUp = { gaveUp.add(it.name) },
            windowMs = window,
            now = { clock },
            pause = { awaitCancellation() },
            jitter = { 0.5 },
        )
    }

    private suspend fun settle(done: () -> Boolean) {
        repeat(5_000) { if (done()) return; yield() }
        error("did not settle")
    }

    @Test fun theNetworkComingBackRetriesTheWaitingMessageWithTheSameId() = runBlocking {
        val r = Rig(this, upAfter = 1)
        r.outbox.enqueue(Msg("a", "id-a"))
        settle { r.tries.size == 1 && r.outbox.waiting.value == 1 }
        val lines = mutableListOf<String>()
        val recheck = AwayRecheck(clock = { r.clock }, log = { lines.add(it) })
        settle {
            // The trigger's view of the outbox, as the screen reads it.
            recheck.plan(AwayTrigger.Network, "h", AwayPendingState(pendingSend = r.outbox.waiting.value > 0)).retrySend
                .also { if (it) assertTrue(r.outbox.retryNow()) }
        }
        settle { r.stored.isNotEmpty() }
        settle { r.outbox.waiting.value == 0 }
        assertEquals(listOf("id-a", "id-a"), r.tries.map { it.clientId })
        assertEquals("one copy", 1, r.stored.size)
        assertTrue(r.gaveUp.isEmpty())
        assertTrue(lines.contains("away retry: pending send"))
    }

    @Test fun aTakenBackMessageIsNeverStartedByATrigger() = runBlocking {
        val r = Rig(this, upAfter = Int.MAX_VALUE)
        val a = Msg("a", "id-a")
        r.outbox.enqueue(a)
        settle { r.tries.size == 1 && r.outbox.waiting.value == 1 }
        r.outbox.cancel(a)
        settle { r.outbox.waiting.value == 0 }
        assertFalse(r.outbox.retryNow())
        repeat(200) { yield() }
        assertEquals("no try after Don't send", 1, r.tries.size)
    }

    @Test fun oneThatRanOutItsWindowIsNeverStartedByATrigger() = runBlocking {
        val r = Rig(this, upAfter = Int.MAX_VALUE, window = 1_000L)
        r.outbox.enqueue(Msg("a", "id-a"))
        settle { r.tries.size == 1 && r.outbox.waiting.value == 1 }
        r.clock = 5_000 // the window has run out while it waited
        assertTrue(r.outbox.retryNow())
        settle { r.gaveUp.isNotEmpty() }
        settle { r.outbox.waiting.value == 0 }
        assertEquals("the wake-up made no try", 1, r.tries.size)
        assertFalse("nothing waits: a trigger finds nothing to start", r.outbox.retryNow())
        repeat(200) { yield() }
        assertEquals(1, r.tries.size)
        assertEquals(listOf("a"), r.gaveUp)
        assertTrue(r.stored.isEmpty())
    }

    @Test fun nothingWaitingMeansNothingToRetry() = runBlocking {
        val r = Rig(this, upAfter = 0)
        assertFalse(r.outbox.retryNow())
        r.outbox.enqueue(Msg("a", "id-a"))
        settle { r.stored.isNotEmpty() }
        settle { r.outbox.waiting.value == 0 }
        assertFalse(r.outbox.retryNow())
        assertEquals(1, r.tries.size)
    }

    @Test fun aBurstOfWakeUpsStartsOneTry() = runBlocking {
        val r = Rig(this, upAfter = Int.MAX_VALUE)
        r.outbox.enqueue(Msg("a", "id-a"))
        settle { r.tries.size == 1 && r.outbox.waiting.value == 1 }
        // Three callbacks in a row: the gate lets one through.
        val recheck = AwayRecheck(clock = { r.clock })
        var kicked = 0
        repeat(3) {
            if (recheck.plan(AwayTrigger.Network, "h", AwayPendingState(pendingSend = true)).retrySend) {
                if (r.outbox.retryNow()) kicked++
            }
        }
        settle { r.tries.size == 2 }
        repeat(200) { yield() }
        assertEquals(1, kicked)
        assertEquals("one extra try for the burst", 2, r.tries.size)
        r.outbox.close() // its worker waits for the next pause; runBlocking would wait for it
    }
}
