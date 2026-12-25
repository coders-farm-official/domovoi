package com.domovoi.app.roommode

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.async
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.yield
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The room's wait for `ready` has a deadline, as the Pi's does
 * (satellite/tests/test_ready_deadline.py): a server that takes the socket
 * and never finishes the session is given up, said on the screen and dialled
 * again after the reconnect backoff.
 *
 * A fake clock: [Server.at] moves it on, and the deadline fires when it gets
 * there.
 */
class ReadyWaitTest {
    // A wait with no deadline fails here instead of hanging the run.
    @get:org.junit.Rule
    val limit: org.junit.rules.Timeout = org.junit.rules.Timeout.seconds(30)

    private class Server {
        var endings = 0
        private var clock = 0L
        private var dueAt = Long.MAX_VALUE
        private val due = CompletableDeferred<Unit>()

        val wait = ReadyWait(
            giveUp = { endings++ },
            pause = { ms -> dueAt = clock + ms; due.await() },
        )

        suspend fun at(ms: Long) {
            clock = ms
            if (clock >= dueAt) due.complete(Unit)
            repeat(3) { yield() }
        }
    }

    private fun session(script: suspend Server.() -> Unit): Pair<String, Server> = runBlocking {
        val server = Server()
        val outcome = async(start = CoroutineStart.UNDISPATCHED) { server.wait.await() }
        yield()
        server.script()
        outcome.await() to server
    }

    @Test
    fun aSessionThatNeverGetsReadyIsGivenUpOnce() {
        val (outcome, server) = session {
            at(119_999)
            assertEquals(0, endings)
            at(120_000)
            // The abandoned socket's own failure, and a `ready` that lost
            // the race: neither counts.
            wait.end("failed: Canceled")
            assertFalse(wait.ready())
            at(500_000)
        }
        assertEquals(ReadyWait.NO_READY, outcome)
        assertEquals(1, server.endings)
    }

    @Test
    fun readyJustInTimeIsAnOrdinarySession() {
        val (outcome, server) = session {
            at(119_000)
            assertTrue(wait.ready())
            at(500_000)
        }
        assertEquals("ready", outcome)
        assertEquals(0, server.endings)
    }

    @Test
    fun aRefusalOrACloseIsAsBefore() {
        for (why in listOf("awaiting_approval", "pairing_rejected", "closed")) {
            val (outcome, server) = session {
                at(1_000)
                wait.end(why)
                at(500_000)
            }
            assertEquals(why, outcome)
            assertEquals(0, server.endings)
        }
    }

    @Test
    fun theScreenSaysTheServerDidNotFinishAndKeepsSayingItWhileRetrying() {
        val link = RoomSessionRules.endedBeforeReady(ReadyWait.NO_READY)
        assertEquals(RoomEngine.Link.Offline(RoomSessionRules.NO_READY_TEXT), link)
        assertEquals(link, RoomSessionRules.whileDialing(link))
        assertEquals(
            "The server didn't finish connecting; trying again",
            RoomStatusText.detail(RoomEngine.Status(link = link), running = true, wakeWord = "hey_jarvis"),
        )
        // Any other drop is dialled under "Connecting", as before.
        val closed = RoomSessionRules.endedBeforeReady("closed")
        assertEquals(RoomEngine.Link.Offline("the server closed the connection (closed)"), closed)
        assertEquals(RoomEngine.Link.Connecting, RoomSessionRules.whileDialing(closed))
    }

    @Test
    fun itBacksOffBetweenAttempts() {
        val waits = generateSequence(1_000L) { RoomSessionRules.nextBackoff(it, RoomSessionRules.RECONNECT_CAP_MS) }
        assertEquals(listOf(1_000L, 2_000L, 4_000L, 8_000L, 16_000L, 30_000L, 30_000L), waits.take(7).toList())
    }
}
