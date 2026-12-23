package com.domovoi.app.ui.screens.chat

import com.domovoi.app.away.AwayLink
import com.domovoi.app.away.AwayText
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.yield
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * Away chat keeps a message "Sending…" while the house can't be reached
 * (its away onion needs minutes after a restart) and says "Not sent" only
 * after the retry window. Nothing waits in real time: the clock and the
 * pause are fakes, and the loop is single threaded.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class AwayOutboxTest {
    private data class Msg(val name: String, val clientId: String)

    /** A house that is down until [upAfter] tries have been made, then stores
     *  each client id once (the same id again is answered, not stored again). */
    private class Harness(scope: CoroutineScope, private val upAfter: Int, window: Long = AWAY_RETRY_WINDOW_SECONDS * 1000, refuse: Boolean = false) {
        var clock = 0L
        val pauses = mutableListOf<Long>()
        val tries = mutableListOf<Msg>()
        val stored = LinkedHashSet<String>()
        val storedOrder = mutableListOf<String>()
        val gaveUp = mutableListOf<String>()
        val waitingDuringPause = mutableListOf<Int>()
        val lineDuringPause = mutableListOf<String?>()
        var onPause: (Int) -> Unit = {}
        private val refusing = refuse
        val outbox: AwayOutbox<Msg> = AwayOutbox(
            scope,
            attempt = { m ->
                tries.add(m)
                when {
                    refusing -> AwayAttempt.Refused
                    tries.size <= upAfter -> AwayAttempt.Unreachable
                    else -> {
                        if (stored.add(m.clientId)) storedOrder.add(m.name)
                        AwayAttempt.Reached
                    }
                }
            },
            gaveUp = { gaveUp.add(it.name) },
            windowMs = window,
            now = { clock },
            pause = {
                pauses.add(it)
                waitingDuringPause.add(outbox.waiting.value)
                lineDuringPause.add(awayReconnectingLine(outbox.waiting.value))
                onPause(pauses.size)
                clock += it
                yield()
            },
            jitter = { 0.5 },
        )
    }

    /** Let the loop run until [done] (or fail: it would be a hang). */
    private suspend fun settle(done: () -> Boolean) {
        repeat(5_000) { if (done()) return; yield() }
        error("did not settle")
    }

    @Test fun unreachableKeepsSendingThenSendsInsideTheWindow() = runBlocking {
        val h = Harness(this, upAfter = 3)
        val m = Msg("a", "id-a")
        h.outbox.enqueue(m)
        settle { h.storedOrder.isNotEmpty() }
        settle { h.outbox.waiting.value == 0 }
        assertEquals(listOf("a"), h.storedOrder)
        assertEquals("three failed tries, then the house answered", 4, h.tries.size)
        assertTrue("never marked Not sent", h.gaveUp.isEmpty())
        assertEquals("backoff 2, 4, 8 s", listOf(2_000L, 4_000L, 8_000L), h.pauses)
    }

    @Test fun afterTheWindowItIsNotSentAndTheReconnectingLineIsGone() = runBlocking {
        val h = Harness(this, upAfter = Int.MAX_VALUE)
        h.outbox.enqueue(Msg("a", "id-a"))
        settle { h.gaveUp.isNotEmpty() }
        settle { h.outbox.waiting.value == 0 }
        assertEquals(listOf("a"), h.gaveUp)
        assertTrue("nothing stored", h.stored.isEmpty())
        // The line was up for the whole wait, and is gone after it.
        assertTrue(h.lineDuringPause.isNotEmpty())
        assertTrue(h.lineDuringPause.all { it == AwayText.RECONNECTING })
        assertNull(awayReconnectingLine(h.outbox.waiting.value))
        // 2, 4, 8, 16, then 30 s steps; the last one is cut to what is left of the 300 s.
        assertEquals(listOf(2_000L, 4_000L, 8_000L, 16_000L), h.pauses.take(4))
        assertTrue(h.pauses.drop(4).dropLast(1).all { it == 30_000L })
        assertEquals("the window is 300 s", 300_000L, h.pauses.sum())
        assertEquals(AwayText.NOT_SENT, NOT_SENT_LINE)
    }

    @Test fun twoMessagesQueuedWhileUnreachableSendInOrder() = runBlocking {
        val h = Harness(this, upAfter = 4)
        h.outbox.enqueue(Msg("first", "id-1"))
        h.outbox.enqueue(Msg("second", "id-2"))
        settle { h.storedOrder.size == 2 }
        assertEquals(listOf("first", "second"), h.storedOrder)
        // The second isn't tried at all before the first has gone.
        val firstStored = h.tries.indexOfLast { it.name == "first" }
        assertTrue(h.tries.take(firstStored + 1).none { it.name == "second" })
        assertEquals("both counted as waiting while the house was down", true, h.waitingDuringPause.all { it == 2 })
    }

    @Test fun everyTryCarriesTheSameIdAndTheMessageIsSentOnce() = runBlocking {
        val h = Harness(this, upAfter = 5)
        h.outbox.enqueue(Msg("a", "same-id"))
        settle { h.storedOrder.isNotEmpty() }
        settle { h.outbox.waiting.value == 0 }
        assertEquals(6, h.tries.size)
        assertEquals(setOf("same-id"), h.tries.map { it.clientId }.toSet())
        assertEquals(listOf("a"), h.storedOrder)
        assertEquals(1, h.stored.size)
    }

    @Test fun deletingAWaitingMessageStopsItsTries() = runBlocking {
        val h = Harness(this, upAfter = Int.MAX_VALUE)
        val a = Msg("a", "id-a")
        h.outbox.enqueue(a)
        h.onPause = { n -> if (n == 2) h.outbox.cancel(a) }
        settle { h.pauses.size >= 2 }
        repeat(200) { yield() }
        assertEquals("tries stopped when it was deleted", 2, h.tries.size)
        assertEquals(2, h.pauses.size)
        assertTrue(h.gaveUp.isEmpty())
        assertEquals(0, h.outbox.waiting.value)
    }

    @Test fun deletingOneQueuedBehindNeverTriesIt() = runBlocking {
        val h = Harness(this, upAfter = 2)
        val a = Msg("a", "id-a")
        val b = Msg("b", "id-b")
        h.outbox.enqueue(a)
        h.outbox.enqueue(b)
        h.outbox.cancel(b)
        settle { h.storedOrder.isNotEmpty() }
        repeat(200) { yield() }
        assertEquals(listOf("a"), h.storedOrder)
        assertTrue(h.tries.none { it.name == "b" })
    }

    @Test fun closingTheChatStopsEverything() = runBlocking {
        val h = Harness(this, upAfter = Int.MAX_VALUE)
        h.outbox.enqueue(Msg("a", "id-a"))
        h.outbox.enqueue(Msg("b", "id-b"))
        h.onPause = { n -> if (n == 1) h.outbox.close() }
        settle { h.pauses.size >= 1 }
        repeat(200) { yield() }
        assertEquals(1, h.tries.size)
        assertTrue(h.tries.none { it.name == "b" })
        assertEquals(0, h.outbox.waiting.value)
        assertTrue(h.gaveUp.isEmpty())
    }

    @Test fun aDefiniteRefusalFailsAtOnce() = runBlocking {
        val h = Harness(this, upAfter = 0, refuse = true)
        h.outbox.enqueue(Msg("a", "id-a"))
        settle { h.tries.isNotEmpty() }
        repeat(200) { yield() }
        assertEquals(1, h.tries.size)
        assertTrue("no waiting, no retry", h.pauses.isEmpty())
        assertEquals(0, h.outbox.waiting.value)
    }

    @Test fun aRetryAfterHoldKeepsTheMessagesBehindItFromSendingEarly() = runBlocking {
        var clock = 0L
        var holdUntil = 0L
        val triesAt = mutableListOf<Pair<String, Long>>()
        val stored = mutableListOf<String>()
        val outbox = AwayOutbox<Msg>(
            this,
            attempt = { m ->
                triesAt.add(m.name to clock)
                if (m.name == "a") {
                    holdUntil = clock + 20_000
                    AwayAttempt.Refused
                } else {
                    stored.add(m.name)
                    AwayAttempt.Reached
                }
            },
            gaveUp = {},
            now = { clock },
            pause = { clock += it; yield() },
            jitter = { 0.5 },
            holdUntilMs = { holdUntil },
        )
        outbox.enqueue(Msg("a", "id-a"))
        outbox.enqueue(Msg("b", "id-b"))
        settle { stored.isNotEmpty() }
        assertEquals(listOf("a" to 0L, "b" to 20_000L), triesAt)
    }

    /** A message whose tries may write the request ([wrote]) before the house is found unreachable. */
    private class Wrote(val name: String, val clientId: String) { var mayHaveSent = false }

    private fun takeBackHarness(scope: CoroutineScope, writes: Boolean, tries: MutableList<String>, stored: MutableSet<String>, up: () -> Boolean): Pair<AwayOutbox<Wrote>, MutableList<() -> Unit>> {
        val hooks = mutableListOf<() -> Unit>()
        var clock = 0L
        val outbox = AwayOutbox<Wrote>(
            scope,
            attempt = { m ->
                tries.add(m.clientId)
                if (writes) m.mayHaveSent = true
                if (up()) {
                    stored.add(m.clientId)
                    AwayAttempt.Reached
                } else AwayAttempt.Unreachable
            },
            gaveUp = {},
            now = { clock },
            pause = { clock += it; hooks.firstOrNull()?.invoke(); yield() },
            jitter = { 0.5 },
        )
        return outbox to hooks
    }

    @Test fun dontSendBeforeAnyWriteRemovesTheMessage() = runBlocking {
        val tries = mutableListOf<String>()
        val (outbox, hooks) = takeBackHarness(this, writes = false, tries, mutableSetOf()) { false }
        val m = Wrote("a", "id-a")
        outbox.enqueue(m)
        hooks.add { outbox.cancel(m) }
        settle { tries.size >= 1 }
        repeat(200) { yield() }
        assertFalse(m.mayHaveSent)
        assertEquals(AwayTakeBack.Remove, awayTakeBack(m.mayHaveSent))
        assertEquals("no more tries", 1, tries.size)
    }

    @Test fun dontSendAfterAWrittenTryKeepsItMarkedAndARetryReusesTheId() = runBlocking {
        val tries = mutableListOf<String>()
        val stored = mutableSetOf<String>()
        var up = false
        val (outbox, hooks) = takeBackHarness(this, writes = true, tries, stored) { up }
        val m = Wrote("a", "id-a")
        outbox.enqueue(m)
        hooks.add { outbox.cancel(m) }
        settle { tries.size >= 1 }
        repeat(200) { yield() }
        assertTrue(m.mayHaveSent)
        assertEquals(AwayTakeBack.KeepMayHaveBeenSent, awayTakeBack(m.mayHaveSent))
        assertEquals("tries stopped", 1, tries.size)
        assertEquals("May have been sent. Tap to retry", AwayText.MAY_HAVE_BEEN_SENT)
        // Tap to retry: the same message, the same client id; the house keeps one.
        hooks.clear()
        up = true
        outbox.enqueue(m)
        settle { stored.isNotEmpty() }
        assertEquals(listOf("id-a", "id-a"), tries)
        assertEquals(setOf("id-a"), stored)
    }

    @Test fun aCancelledTryLeavesNoEmptyReplyPlaceholder() {
        val list = mutableListOf("user a", "", "user b")
        awayRemovePlaceholderAfter(list, "user a") { it.isEmpty() }
        assertEquals(listOf("user a", "user b"), list)
        // A reply with words stays; so does a message with nothing after it.
        val kept = mutableListOf("user a", "reply")
        awayRemovePlaceholderAfter(kept, "user a") { it.isEmpty() }
        awayRemovePlaceholderAfter(kept, "reply") { it.isEmpty() }
        assertEquals(listOf("user a", "reply"), kept)
    }

    @Test fun theChatWiresWritingAndThePlaceholderCleanup() {
        val root = listOf(File("src/main/java"), File("app/src/main/java")).first { it.isDirectory }
        val src = File(root, "com/domovoi/app/ui/screens/chat/AwayChatPlace.kt").readText()
        assertTrue(Regex("""onWriting = \{\s*entry\.mayHaveSent = true""").containsMatchIn(src))
        assertTrue(src.contains("catch (c: kotlinx.coroutines.CancellationException)"))
        // The marker's headline comes from awayNotSentHeadline (AwayUnsent.kt: MAY_HAVE_BEEN_SENT when a try may have written it).
        assertTrue(src.contains("awayNotSentHeadline(e)"))
    }

    @Test fun theRetryDelaysAndTheLine() {
        assertEquals(300L, AWAY_RETRY_WINDOW_SECONDS)
        assertEquals(listOf(2_000L, 4_000L, 8_000L, 16_000L, 30_000L, 30_000L), (0..5).map { awayRetryDelayMs(it, 0.5, 300_000) })
        // Jitter moves it within 20% either way, and never past what is left.
        assertEquals(1_600L, awayRetryDelayMs(0, 0.0, 300_000))
        assertEquals(2_400L, awayRetryDelayMs(0, 1.0, 300_000))
        assertEquals(7_000L, awayRetryDelayMs(5, 1.0, 7_000))
        assertEquals("Your house is reconnecting. This can take a few minutes after it restarts.", AwayText.RECONNECTING)
        assertEquals(AwayText.RECONNECTING, awayReconnectingLine(1))
        assertNull(awayReconnectingLine(0))
        assertEquals("Sending…", AwayText.SENDING)
        // At the top of the chat it takes the link's own lines' place, and is gone after.
        assertEquals(AwayText.RECONNECTING, awayTopLine(AwayLink.Failed(AwayText.UNREACHABLE), null, failedUnderMessage = false, reconnecting = true))
        assertEquals(AwayText.RECONNECTING, awayTopLine(AwayLink.Connecting(), null, failedUnderMessage = false, reconnecting = true))
        assertEquals(AwayText.UNREACHABLE, awayTopLine(AwayLink.Failed(AwayText.UNREACHABLE), null, failedUnderMessage = false, reconnecting = false))
        assertFalse(awayTopLine(AwayLink.Connected, null, false, reconnecting = false) != null)
    }

    @Test fun theChatSendsEveryTryWithTheMessagesOwnClientId() {
        val root = listOf(File("src/main/java"), File("app/src/main/java")).first { it.isDirectory }
        val src = File(root, "com/domovoi/app/ui/screens/chat/AwayChatPlace.kt").readText()
        // One id, made when the message is made; every try (and "Tap to retry") reads it back.
        assertEquals(1, Regex("AwayWire\\.newClientId\\(\\)").findAll(src).count())
        assertTrue(src.contains("session.client.send(chatId, text, pic, entry.clientId!!, onWriting"))
        assertTrue(src.contains("outbox.enqueue(entry)"))
    }
}
