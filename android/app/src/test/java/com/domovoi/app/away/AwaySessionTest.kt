package com.domovoi.app.away

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.async
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeout
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.util.Base64
import java.util.concurrent.CountDownLatch
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

class AwaySessionTest {
    private val phone = Curve25519.newPrivate()

    /** A transport to a [FakeHouse]: counts opens and stops. */
    class Loop(private val house: FakeHouse) : AwayTransport {
        val opens = AtomicInteger()
        val stops = AtomicInteger()
        override suspend fun open(e: AwayEnrolment): AwayStream { opens.incrementAndGet(); return house.stream() }
        override fun stop() { stops.incrementAndGet() }
    }

    private fun enrolment(house: FakeHouse) = AwayEnrolment(
        torPrivate = Base64.getEncoder().encodeToString(Curve25519.newPrivate()),
        noisePrivate = Base64.getEncoder().encodeToString(phone),
        onion = "a".repeat(56) + ".onion", port = 80,
        houseNoisePub = AwayKeys.b64url(house.housePublic), proto = 1,
    )

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)

    @Test fun nothingStartsUnlessTheChatScreenHoldsIt() = runBlocking {
        FakeHouse { it.next() }.use { house ->
            val t = Loop(house)
            val s = AwaySession(t, { enrolment(house) }, "1.5.0", scope)
            try {
                s.connection(); fail("connected with nobody holding it")
            } catch (e: AwayDropped) {
            }
            assertEquals(0, t.opens.get())
        }
    }

    @Test fun itStopsShortlyAfterTheLastRelease() = runBlocking {
        FakeHouse { c -> while (c.next(3_000) != null) Unit }.use { house ->
            val t = Loop(house)
            val s = AwaySession(t, { enrolment(house) }, "1.5.0", scope, graceMs = 200)
            s.acquire()
            s.connection()
            assertEquals(AwayLink.Connected, s.link.value)
            assertEquals(1, t.opens.get())
            s.connection()
            assertEquals("one connection, reused", 1, t.opens.get())
            s.release()
            s.acquire() // back within the grace: nothing stops
            delay(400)
            assertEquals(0, t.stops.get())
            s.release()
            delay(600)
            assertEquals(1, t.stops.get())
            assertEquals(AwayLink.Idle, s.link.value)
        }
    }

    @Test fun aWaitingMessageAsksForTheStatusCheckOncePerStretch() = runBlocking {
        val silences = AtomicInteger()
        FakeHouse(allowed = setOf("nobody")) { }.use { house ->
            val s = AwaySession(Loop(house), { enrolment(house) }, "1.5.0", scope, onSilence = { _, _ -> silences.incrementAndGet() })
            s.acquire()
            repeat(3) {
                try {
                    s.connection(); fail("connected")
                } catch (e: AwayDropped) {
                }
            }
            assertEquals("three unreachable tries, one status check", 1, silences.get())
            // The stretch ends (the window ran out, or nothing waits): a first one again.
            s.endUnreachableStretch()
            try {
                s.connection(); fail("connected")
            } catch (e: AwayDropped) {
            }
            assertEquals(2, silences.get())
        }
    }

    @Test fun silenceIsUnreachableAndAsksForAStatusCheckAtHome() = runBlocking {
        val silences = LinkedBlockingQueue<String>()
        FakeHouse(allowed = setOf("nobody")) { }.use { house ->
            val s = AwaySession(Loop(house), { enrolment(house) }, "1.5.0", scope, onSilence = { _, code -> silences.add(code ?: "silence") })
            s.acquire()
            try {
                s.connection(); fail("connected")
            } catch (e: AwayDropped) {
            }
            assertEquals(AwayLink.Failed(AwayText.UNREACHABLE), s.link.value)
            assertEquals("silence", silences.poll(2, TimeUnit.SECONDS))
        }
    }

    @Test fun aRevokedByeSaysSoAndAsksForAStatusCheck() = runBlocking {
        val silences = LinkedBlockingQueue<String>()
        FakeHouse { c ->
            c.next()
            c.send(AwayWire.HOUSE_BYE, 0, """{"code":"revoked"}""")
            Thread.sleep(300)
        }.use { house ->
            val s = AwaySession(Loop(house), { enrolment(house) }, "1.5.0", scope, onSilence = { _, code -> silences.add(code ?: "silence") })
            s.acquire()
            val updates = s.client.send(1, "hi").toList()
            assertEquals(SendUpdate.Dropped("revoked"), updates.single())
            assertEquals("revoked", silences.poll(3, TimeUnit.SECONDS))
            delay(100)
            assertEquals(AwayLink.Failed(AwayText.NOT_SET_UP), s.link.value)
        }
    }

    @Test fun aCheckOnADeadOpenLinkGivesUpAndSaysSo() = runBlocking {
        // Reads and answers pings, never the request.
        FakeHouse { c -> while (c.next(3_000) != null) Unit }.use { house ->
            val s = AwaySession(Loop(house), { enrolment(house) }, "1.5.0", scope, requestMs = 300)
            s.acquire()
            assertEquals(false, kotlinx.coroutines.withTimeout(10_000) { s.lightCheck() })
            assertEquals(AwayLink.Failed(AwayText.UNREACHABLE), s.link.value)
        }
    }

    @Test fun anotherLinksTrafficDoesNotMakeADeadChatLinkLookAlive() = runBlocking {
        val accepted = AtomicInteger()
        FakeHouse { c ->
            if (accepted.incrementAndGet() == 1) {
                // The chat link: it never answers anything.
                while (c.next(3_000) != null) Unit
            } else {
                // The ring-only link: heard from all the time.
                repeat(100) {
                    c.send(AwayWire.PONG, 0)
                    Thread.sleep(50)
                }
            }
        }.use { house ->
            val s = AwaySession(Loop(house), { enrolment(house) }, "1.5.0", scope, requestMs = 1_500)
            s.acquire()
            s.connection()
            val ring = s.openSeparate()
            assertEquals(false, kotlinx.coroutines.withTimeout(10_000) { s.lightCheck() })
            assertEquals(AwayLink.Failed(AwayText.UNREACHABLE), s.link.value)
            ring.close()
        }
    }

    @Test fun aFrameFromTheHouseIsProofAndAClosedLinkDropsIt() = runBlocking {
        FakeHouse { c ->
            c.next()
            c.send(AwayWire.HOUSE_BYE, 0, """{"code":"shutting_down"}""")
            Thread.sleep(300)
        }.use { house ->
            val s = AwaySession(Loop(house), { enrolment(house) }, "1.5.0", scope, currentServer = { "http://house" })
            assertEquals(null, s.heard.value)
            s.acquire()
            s.connection()
            assertEquals("the handshake", "http://house", s.heard.value?.server)
            s.client.send(1, "hi").toList()
            kotlinx.coroutines.withTimeout(3_000) { while (s.heard.value != null) delay(20) }
        }
    }

    @Test fun aGoodbyeIsRememberedUntilTheSessionStops() = runBlocking {
        FakeHouse { c ->
            c.next()
            c.send(AwayWire.HOUSE_BYE, 0, """{"code":"shutting_down"}""")
            Thread.sleep(300)
        }.use { house ->
            val s = AwaySession(Loop(house), { enrolment(house) }, "1.5.0", scope)
            s.acquire()
            assertEquals(false, s.houseSaidGoodbye.value)
            val updates = s.client.send(1, "hi").toList()
            assertEquals(SendUpdate.Dropped("shutting_down"), updates.single())
            kotlinx.coroutines.withTimeout(3_000) { while (!s.houseSaidGoodbye.value) delay(20) }
            s.stopNow().join()
            assertEquals(false, s.houseSaidGoodbye.value)
        }
    }

    @Test fun noEnrolmentIsNotSetUp() = runBlocking {
        FakeHouse { }.use { house ->
            val s = AwaySession(Loop(house), { null }, "1.5.0", scope)
            s.acquire()
            try {
                s.connection(); fail("connected without keys")
            } catch (e: AwayDropped) {
            }
            assertEquals(AwayLink.Failed(AwayText.NOT_SET_UP), s.link.value)
        }
    }

    @Test fun aDropMidReplyReconnectsAndTheStreamPicksItUp() = runBlocking {
        val second = AtomicInteger()
        FakeHouse { c ->
            if (second.getAndIncrement() == 0) {
                val m = c.next()!!
                c.send(AwayWire.RESP, m.req, """{"chat_id":7,"message_id":70,"user_message":{}}""")
                c.send(AwayWire.EVENT, m.req, """{"type":"delta","text":"Half"}""")
                c.close() // the network drops
            } else {
                val m = c.next()!!
                assertTrue(m.text.contains("chat.stream"))
                c.send(AwayWire.RESP, m.req, """{"streaming":true,"message_id":70}""")
                c.send(AwayWire.EVENT, m.req, """{"type":"delta","text":"Half a reply"}""")
                c.send(AwayWire.EVENT, m.req, """{"type":"done","message":{"id":71,"content":"Half a reply"}}""")
                c.next()
            }
        }.use { house ->
            val t = Loop(house)
            val s = AwaySession(t, { enrolment(house) }, "1.5.0", scope)
            s.acquire()
            val first = s.client.send(null, "hi").toList()
            assertTrue(first.last() is SendUpdate.Dropped)
            val again = s.client.stream(7).toList()
            assertTrue(again.first() is SendUpdate.Stored)
            assertEquals("Half a reply", (again[1] as SendUpdate.Delta).text)
            assertTrue(again.last() is SendUpdate.Done)
            assertEquals(2, t.opens.get())
        }
    }

    @Test fun aStreamWithNothingRunningSaysSo() = runBlocking {
        FakeHouse { c ->
            val m = c.next()!!
            c.send(AwayWire.RESP, m.req, """{"streaming":false}""")
            c.next()
        }.use { house ->
            val s = AwaySession(Loop(house), { enrolment(house) }, "1.5.0", scope)
            s.acquire()
            assertEquals(listOf(SendUpdate.NotRunning), s.client.stream(3).toList())
        }
    }

    @Test fun aSendThatMeetsSilenceSaysDroppedAndNeverThrows() = runBlocking {
        FakeHouse(allowed = setOf("nobody")) { }.use { house ->
            val s = AwaySession(Loop(house), { enrolment(house) }, "1.5.0", scope)
            s.acquire()
            assertEquals(listOf(SendUpdate.Dropped(null)), s.client.send(1, "hi").toList())
            assertEquals(listOf(SendUpdate.Dropped(null)), s.client.stream(1).toList())
            assertEquals(AwayLink.Failed(AwayText.UNREACHABLE), s.link.value)
        }
    }

    /** A Tor that is up or down: an open brings it up after [startMs], a
     *  stop takes it down at once and then takes [stopMs] to return. */
    class Tor(private val house: FakeHouse, private val startMs: Long = 0, private val stopMs: Long = 0) : AwayTransport {
        @Volatile var running = false
        val stops = AtomicInteger()
        /** "open" (once Tor is up) and "stop", in order. */
        val events = java.util.concurrent.CopyOnWriteArrayList<String>()
        override suspend fun open(e: AwayEnrolment): AwayStream = withContext(Dispatchers.IO) {
            Thread.sleep(startMs)
            running = true
            events += "open"
            house.stream()
        }
        override fun stop() {
            running = false
            events += "stop"
            stops.incrementAndGet()
            Thread.sleep(stopMs)
        }
    }

    @Test fun aChatThatClosesWhileAnEarlierStopRunsLeavesNoTorRunning() = runBlocking {
        // R7-TOR-4: a connection waiting for an earlier stop, the chat closed
        // meanwhile, and its grace stop (queued behind the same stop) ran
        // against nothing: the connection must not start Tor after all that.
        FakeHouse { c -> while (c.next(3_000) != null) Unit }.use { house ->
            val t = Tor(house, startMs = 100, stopMs = 400)
            val s = AwaySession(t, { enrolment(house) }, "1.5.0", scope, graceMs = 50)
            s.acquire()
            s.connection()
            s.stopNow() // a stop that takes a while
            val next = async(Dispatchers.IO) { runCatching { s.connection() } } // waits for it
            delay(50)
            s.release() // the chat closes; its grace stop queues behind the first
            val r = withTimeout(5_000) { next.await() }
            assertTrue("connected with the chat closed: $r", r.exceptionOrNull() is AwayDropped)
            delay(1_000) // every queued stop has run
            assertFalse("Tor left running with the chat closed", t.running)
            assertEquals(AwayLink.Idle, s.link.value)
        }
    }

    @Test fun aChatThatClosesWhileTorStartsStopsIt() = runBlocking {
        // R7-TOR-4, the other half: the grace stop came and went while Tor
        // was starting; once it is up and nobody holds the chat, it stops.
        FakeHouse { c -> while (c.next(3_000) != null) Unit }.use { house ->
            val t = Tor(house, startMs = 400)
            val s = AwaySession(t, { enrolment(house) }, "1.5.0", scope, graceMs = 50)
            s.acquire()
            val next = async(Dispatchers.IO) { runCatching { s.connection() } }
            delay(50)
            s.release() // the grace stop runs at ~100 ms, before Tor is up
            val r = withTimeout(5_000) { next.await() }
            assertTrue("connected with the chat closed: $r", r.exceptionOrNull() is AwayDropped)
            delay(500)
            assertFalse("Tor left running with the chat closed", t.running)
        }
    }

    @Test fun aChatBackBeforeTorIsUpKeepsIt() = runBlocking {
        // The re-checks never cost a chat that is open its connection.
        FakeHouse { c -> while (c.next(3_000) != null) Unit }.use { house ->
            val t = Tor(house, startMs = 300)
            val s = AwaySession(t, { enrolment(house) }, "1.5.0", scope, graceMs = 50)
            s.acquire()
            val next = async(Dispatchers.IO) { s.connection() }
            delay(50)
            s.release()
            delay(150) // the grace stop has run (against nothing)
            s.acquire() // back before Tor is up
            val conn = withTimeout(5_000) { next.await() }
            assertTrue(conn.isOpen)
            assertTrue(t.running)
            s.stopNow().join()
            assertFalse(t.running)
        }
    }

    @Test fun aHardStopQueuedWhileAConnectionWaitsIsNeverLost() = runBlocking {
        // A server switch (or an unpair, or the household lock) queued while
        // a connection waits behind an earlier stop: both resume from the
        // same wait. The chat is still open, so only the hard stop says the
        // connection is stale; it must not connect to the house just left.
        FakeHouse { c -> while (c.next(3_000) != null) Unit }.use { house ->
            val t = Tor(house, startMs = 100, stopMs = 400)
            val s = AwaySession(t, { enrolment(house) }, "1.5.0", scope)
            s.acquire()
            s.connection()
            s.stopNow() // a stop that takes a while
            val next = async(Dispatchers.IO) { runCatching { s.connection() } } // waits for it
            delay(50)
            s.stopNow() // the hard stop, queued behind the first
            val r = withTimeout(5_000) { next.await() }
            assertTrue("kept a connection a hard stop overtook: $r", r.exceptionOrNull() is AwayDropped)
            delay(1_000) // every queued stop has run
            assertFalse("Tor left running after the hard stop", t.running)
            assertEquals("a stop after the last open", "stop", t.events.last())
            assertEquals(AwayLink.Idle, s.link.value)
        }
    }

    @Test fun aHardStopDuringTheOpenStopsWhatItOpened() = runBlocking {
        // The hard stop ends before Tor is up (it found nothing to stop):
        // what the connection then opened is stopped, not kept.
        FakeHouse { c -> while (c.next(3_000) != null) Unit }.use { house ->
            val t = Tor(house, startMs = 300)
            val s = AwaySession(t, { enrolment(house) }, "1.5.0", scope)
            s.acquire()
            val next = async(Dispatchers.IO) { runCatching { s.connection() } }
            delay(100)
            s.stopNow().join() // done while the open is still on its way
            val r = withTimeout(5_000) { next.await() }
            assertTrue("kept a connection a hard stop overtook: $r", r.exceptionOrNull() is AwayDropped)
            delay(500)
            assertFalse("Tor left running after the hard stop", t.running)
            assertEquals(listOf("stop", "open", "stop"), t.events.toList())
            // The chat is still open: the next request connects afresh.
            val conn = withTimeout(5_000) { s.connection() }
            assertTrue(conn.isOpen)
            s.stopNow().join()
        }
    }

    @Test fun aStopWithAWriteStuckOnTheWireStillStopsTor() = runBlocking {
        // R7-TOR-5: a picture's write stuck on a slow onion holds the write
        // lock; the stop must not wait on a BYE behind it, and Tor stops.
        FakeHouse { c -> while (c.recv(5_000) != null) Unit }.use { house ->
            var stuck: StuckStream? = null
            val stops = AtomicInteger()
            val t = object : AwayTransport {
                override suspend fun open(e: AwayEnrolment): AwayStream = StuckStream(house.stream(), afterBytes = 4_000).also { stuck = it }
                override fun stop() { stops.incrementAndGet() }
            }
            val s = AwaySession(t, { enrolment(house) }, "1.5.0", scope)
            s.acquire()
            val send = scope.launch { s.client.send(1, "", ByteArray(200_000) { 1 }).toList() }
            val began = System.nanoTime()
            while (stuck?.blocked?.count != 0L) {
                assertTrue("the write never got stuck", System.nanoTime() - began < 5_000_000_000L)
                delay(10)
            }
            withTimeout(3_000) { s.stopNow().join() }
            assertEquals(1, stops.get())
            withTimeout(3_000) { send.join() } // the stuck write ended with the stream
        }
    }

    /** A stream whose writes stop dead after [afterBytes] until it is
     *  closed (a slow onion), and then fail. */
    class StuckStream(private val inner: AwayStream, private val afterBytes: Int) : AwayStream {
        val blocked = CountDownLatch(1)
        private val gone = CountDownLatch(1)
        @Volatile private var written = 0
        override val input: InputStream get() = inner.input
        override val output: OutputStream = object : OutputStream() {
            override fun write(b: Int) = write(byteArrayOf(b.toByte()), 0, 1)
            override fun write(b: ByteArray, off: Int, len: Int) {
                if (written + len > afterBytes) {
                    blocked.countDown()
                    gone.await()
                    throw IOException("closed")
                }
                written += len
                inner.output.write(b, off, len)
            }
            override fun flush() = inner.output.flush()
        }
        override fun close() {
            gone.countDown()
            inner.close()
        }
    }
}
