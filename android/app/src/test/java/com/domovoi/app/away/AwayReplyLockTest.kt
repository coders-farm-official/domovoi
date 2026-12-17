package com.domovoi.app.away

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.async
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.InputStream
import java.io.OutputStream
import java.util.Base64
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

/**
 * core-0094: the phone's one-reply lock and its open-request slots. The
 * lock is taken only once the connection is up, never across
 * "Connecting…", and no way out of a send or a stream (its answer, a
 * cancellation, a collector that stops early, a drop during connect, an
 * exception, the publishing window) leaves the lock or a slot held. Then
 * away.leave, the house's max_picture, the client_id of a resend, and the
 * lines that must never carry an onion address.
 */
class AwayReplyLockTest {
    private val phone = Curve25519.newPrivate()
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)

    private suspend fun connect(house: FakeHouse, stream: AwayStream = house.stream()) =
        AwayConnection.open(stream, phone, house.housePublic, "1.5.0", timeoutMs = 5_000)

    private fun enrolment(house: FakeHouse, state: String? = null) = AwayEnrolment(
        torPrivate = Base64.getEncoder().encodeToString(Curve25519.newPrivate()),
        noisePrivate = Base64.getEncoder().encodeToString(phone),
        onion = "b".repeat(56) + ".onion", port = 80,
        houseNoisePub = AwayKeys.b64url(house.housePublic), proto = 1, state = state,
        stateAt = if (AwayText.starting(state)) System.currentTimeMillis() else null,
    )

    /** A house that stores the send and then writes nothing more until told. */
    private fun stalling(release: LinkedBlockingQueue<Unit>, seen: LinkedBlockingQueue<String> = LinkedBlockingQueue()) = FakeHouse { c ->
        while (true) {
            val m = c.next(15_000) ?: return@FakeHouse
            if (m.kind != AwayWire.REQ) continue
            seen.add(m.text)
            if (m.text.contains("chat.send")) {
                c.send(AwayWire.RESP, m.req, """{"chat_id":1,"message_id":2,"user_message":{}}""")
                c.send(AwayWire.EVENT, m.req, """{"type":"delta","text":"Half"}""")
                release.poll(10, TimeUnit.SECONDS)
                c.send(AwayWire.EVENT, m.req, """{"type":"done","message":{"id":3,"content":"Half a reply"}}""")
            } else {
                c.send(AwayWire.RESP, m.req, """{"threads":[],"next":null}""")
            }
        }
    }

    @Test fun theLockIsNotHeldWhileConnecting() = runBlocking {
        FakeHouse { c ->
            val m = c.next()!!
            c.send(AwayWire.RESP, m.req, """{"chat_id":1,"message_id":2,"user_message":{}}""")
            c.send(AwayWire.EVENT, m.req, """{"type":"done","message":{"id":3}}""")
            c.next()
        }.use { house ->
            val up = CompletableDeferred<Unit>()
            val client = AwayClient { up.await(); connect(house) }
            val first = async(Dispatchers.IO) { client.send(1, "one").toList() }
            delay(300)
            // "Connecting…": the send is waiting for its connection, not holding the reply.
            assertFalse("the lock was taken before the connection was up", client.replyHeld)
            up.complete(Unit)
            assertTrue(withTimeout(10_000) { first.await() }.last() is SendUpdate.Done)
            assertFalse(client.replyHeld)
        }
    }

    @Test fun aDropDuringConnectHoldsNothing() = runBlocking {
        val client = AwayClient { throw AwayDropped(null) }
        assertEquals(listOf(SendUpdate.Dropped(null)), client.send(1, "hi").toList())
        assertEquals(listOf(SendUpdate.Dropped(null)), client.stream(1).toList())
        assertFalse(client.replyHeld)
    }

    @Test fun aCancelledSendLetsGoOfTheLockAndItsSlot() = runBlocking {
        val release = LinkedBlockingQueue<Unit>()
        stalling(release).use { house ->
            val conn = connect(house)
            val client = AwayClient { conn }
            val deltas = LinkedBlockingQueue<SendUpdate>()
            val job = scope.launch { client.send(1, "hi").collect { deltas.add(it) } }
            // Stored, then the first words: the reply is running.
            withTimeout(5_000) { while (deltas.size < 2) delay(20) }
            assertTrue(client.replyHeld)
            assertEquals(1, conn.openRequests)
            job.cancel()
            job.join()
            assertFalse("cancelled, the lock stayed", client.replyHeld)
            assertEquals("cancelled, the slot stayed", 0, conn.openRequests)
            // The next send goes to the house (the house's own word, not this
            // phone's): the first reply ends there, then the second one.
            release.add(Unit)
            release.add(Unit)
            val next = withTimeout(10_000) { client.send(1, "again").toList() }
            assertTrue("a later send reached the house: $next", next.first() is SendUpdate.Stored)
            assertTrue(next.last() is SendUpdate.Done)
        }
        Unit
    }

    @Test fun aCollectorThatStopsEarlyLetsGoOfBoth() = runBlocking {
        val release = LinkedBlockingQueue<Unit>()
        stalling(release).use { house ->
            val conn = connect(house)
            val client = AwayClient { conn }
            val first = withTimeout(5_000) { client.send(1, "hi").first { it is SendUpdate.Delta } }
            assertTrue(first is SendUpdate.Delta)
            assertFalse(client.replyHeld)
            assertEquals(0, conn.openRequests)
            release.add(Unit)
        }
        Unit
    }

    @Test fun anExceptionInTheCollectorLetsGoOfBoth() = runBlocking {
        val release = LinkedBlockingQueue<Unit>()
        stalling(release).use { house ->
            val conn = connect(house)
            val client = AwayClient { conn }
            val thrown = runCatching {
                client.send(1, "hi").collect { if (it is SendUpdate.Delta) throw IllegalStateException("the screen broke") }
            }.exceptionOrNull()
            assertTrue(thrown is IllegalStateException)
            assertFalse(client.replyHeld)
            assertEquals(0, conn.openRequests)
            release.add(Unit)
        }
        Unit
    }

    @Test fun anErrLetsGoAndSaysItsOwnLine() = runBlocking {
        for ((code, line) in listOf("busy" to AwayText.BUSY, "rate" to AwayText.RATE, "unavailable" to AwayText.UNAVAILABLE, "internal" to AwayText.WRONG)) {
            FakeHouse { c ->
                val m = c.next()!!
                c.send(AwayWire.ERR, m.req, """{"code":"$code","detail":"x","retry_after":7}""")
                c.next()
            }.use { house ->
                val conn = connect(house)
                val logged = mutableListOf<String>()
                val client = AwayClient(log = { logged += it }) { conn }
                val r = client.send(1, "a private sentence").toList().single() as SendUpdate.Refused
                assertEquals(code, r.code)
                assertEquals(7L, r.retryAfter)
                assertEquals(line, AwayText.forErr(r.code, r.detail))
                assertFalse(client.replyHeld)
                assertEquals(0, conn.openRequests)
                // The code is logged, never the message's words.
                assertTrue(logged.any { it.contains(code) })
                assertTrue(logged.none { it.contains("private sentence") })
            }
        }
    }

    @Test fun thePublishingWindowHoldsNothingAndSaysTheHouseIsGettingReady() = runBlocking {
        // The house's onion isn't out yet: its listener says nothing at all.
        FakeHouse(allowed = setOf("nobody")) { }.use { house ->
            val silences = AtomicInteger()
            val ready = AtomicInteger()
            val s = AwaySession(AwaySessionTest.Loop(house), { enrolment(house, state = "publishing") }, "1.5.0", scope,
                onSilence = { _, _ -> silences.incrementAndGet() }, onReady = { ready.incrementAndGet() })
            s.acquire()
            assertEquals(listOf(SendUpdate.Dropped(null)), s.client.send(1, "hi").toList())
            assertEquals(AwayLink.Failed(AwayText.STARTING), s.link.value)
            assertFalse(s.client.replyHeld)
            // Not a house that refused this phone: no re-check at home for it.
            assertEquals(0, silences.get())
            assertEquals(0, ready.get())
            s.stopNow().join()
        }
    }

    @Test fun anUnknownStateIsStartingAndReadyIsNot() {
        assertTrue(AwayText.starting("starting"))
        assertTrue(AwayText.starting("publishing"))
        assertTrue(AwayText.starting("something-new"))
        assertFalse(AwayText.starting("ready"))
        assertFalse("null is no answer", AwayText.starting(null))
        assertEquals(AwayText.STARTING, AwayLink.Connecting(starting = true).line)
        assertEquals(AwayText.CONNECTING, AwayLink.Connecting().line)
    }

    @Test fun aConnectionThatWorksWhileStartingSaysReady() = runBlocking {
        FakeHouse { c -> c.next(3_000) }.use { house ->
            val ready = AtomicInteger()
            val s = AwaySession(AwaySessionTest.Loop(house), { enrolment(house, state = "starting") }, "1.5.0", scope,
                onReady = { ready.incrementAndGet() })
            s.acquire()
            s.connection()
            assertEquals(1, ready.get())
            s.stopNow().join()
        }
    }

    @Test fun aStopNeverEndsTheTorANewConnectionStarted() = runBlocking {
        FakeHouse { c -> while (c.next(3_000) != null) Unit }.use { house ->
            val order = java.util.concurrent.CopyOnWriteArrayList<String>()
            val t = object : AwayTransport {
                override suspend fun open(e: AwayEnrolment): AwayStream { order += "open"; return house.stream() }
                override fun stop() { order += "stop begins"; Thread.sleep(400); order += "stop ends" }
            }
            val s = AwaySession(t, { enrolment(house) }, "1.5.0", scope)
            s.acquire()
            s.connection()
            val began = System.nanoTime()
            s.stopNow() // the chat went to the background...
            val tookMs = (System.nanoTime() - began) / 1_000_000
            assertTrue("stopNow blocked its caller for $tookMs ms", tookMs < 200)
            s.acquire() // ...and came straight back
            s.connection()
            assertEquals(listOf("open", "stop begins", "stop ends", "open"), order.toList())
            s.stopNow().join()
        }
    }

    @Test fun torStoppedAsAskedIsQuietAndASendEndsInsteadOfHanging() = runBlocking {
        // The crate's DTOR_ERR_STOPPED (-7): our own stop won the race. It
        // must not read as "can't reach", and a send waiting on it must end
        // (not sent) rather than leave the composer stuck.
        FakeHouse { c -> while (c.next(3_000) != null) Unit }.use { house ->
            val t = object : AwayTransport {
                override suspend fun open(e: AwayEnrolment): AwayStream = throw TorStopped()
                override fun stop() = Unit
            }
            val s = AwaySession(t, { enrolment(house) }, "1.5.0", scope)
            s.acquire()
            val client = AwayClient { s.connection() }
            val updates = withTimeout(5_000) { client.send(1, "hi").toList() }
            assertEquals(listOf(SendUpdate.Dropped(null)), updates)
            assertTrue("a stop of our own read as a failure: ${s.link.value}", s.link.value is AwayLink.Idle)
            assertFalse(client.replyHeld)
            s.stopNow().join()
        }
    }

    @Test fun aGraceStopQueuedBehindASlowStartLeavesAChatThatCameBack() = runBlocking {
        // Seen on the emulator over real Tor: the chat went to the background
        // during a slow Tor start, its grace stop queued behind that start,
        // the chat came back, and the old stop then ended the new connection.
        FakeHouse { c -> while (c.next(3_000) != null) Unit }.use { house ->
            val stops = AtomicInteger()
            val t = object : AwayTransport {
                private val lock = Any()
                override suspend fun open(e: AwayEnrolment): AwayStream = kotlinx.coroutines.withContext(Dispatchers.IO) {
                    synchronized(lock) { Thread.sleep(800); house.stream() } // a slow start
                }
                override fun stop() = synchronized(lock) { stops.incrementAndGet(); Unit }
                override fun stopIf(stillWanted: () -> Boolean) = synchronized(lock) { if (stillWanted()) stops.incrementAndGet(); Unit }
            }
            val s = AwaySession(t, { enrolment(house) }, "1.5.0", scope, graceMs = 100)
            s.acquire()
            val first = async(Dispatchers.IO) { s.connection() }
            delay(50)
            s.release() // to the background while Tor is starting
            delay(300) // the grace is over: its stop waits behind the start
            s.acquire() // back again before the start is done
            val conn = withTimeout(10_000) { first.await() }
            delay(600)
            assertEquals("the old stop ended the Tor the chat came back to", 0, stops.get())
            assertTrue(conn.isOpen)
            assertTrue(s.connection() === conn)
            s.stopNow().join()
            assertEquals(1, stops.get())
        }
    }

    @Test fun aPictureCutOffPartWayClosesTheConnection() = runBlocking {
        val kinds = LinkedBlockingQueue<Int>()
        FakeHouse { c ->
            while (true) {
                val m = c.recv(5_000) ?: break
                kinds.add(m.kind)
            }
            kinds.add(-1) // closed
        }.use { house ->
            val conn = connect(house, SlowStream(house.stream(), afterBytes = 20_000, pauseMs = 150))
            val client = AwayClient { conn }
            val job = scope.launch { client.send(1, "", ByteArray(600_000) { 3 }).toList() }
            delay(500)
            job.cancel()
            job.join()
            assertFalse(client.replyHeld)
            assertEquals(0, conn.openRequests)
            assertFalse("the half-sent request stayed open", conn.isOpen)
            val seen = generateSequence { kinds.poll(5, TimeUnit.SECONDS) }.takeWhile { it != -1 }.toList()
            val blobs = seen.count { it == AwayWire.BLOB }
            assertTrue("pieces sent: $blobs", blobs in 1 until AwayWire.blobBodies(ByteArray(600_000)).size)
            assertEquals("said BYE", AwayWire.BYE, seen.last())
        }
    }

    @Test fun aPictureOverTheHousesLimitIsNeverSent() = runBlocking {
        val reqs = LinkedBlockingQueue<Int>()
        // HOUSE_HELLO: proto 1, max_picture 4096.
        FakeHouse(hello = byteArrayOf(0, 1, 0, 0, 0x10, 0)) { c -> reqs.add(c.next(1_500)?.kind ?: -1) }.use { house ->
            val conn = connect(house)
            assertEquals(4096L, conn.maxPicture)
            val r = AwayClient { conn }.send(1, "", ByteArray(5_000)).toList().single() as SendUpdate.Refused
            assertEquals("picture_too_large", r.code)
            assertEquals(AwayText.PICTURE, AwayText.forErr(r.code))
            assertEquals(-1, reqs.poll(5, TimeUnit.SECONDS))
        }
    }

    @Test fun textOverTheLimitSaysSoAndIsNeverSent() = runBlocking {
        val client = AwayClient { error("must not connect") }
        val r = client.send(1, "a".repeat(32_001)).toList().single() as SendUpdate.Refused
        assertEquals(AwayText.TOO_LONG, AwayText.forErr(r.code))
        // Code points, not UTF-16 units: 32,000 emoji fit.
        val emoji = "😀".repeat(32_000)
        assertEquals(32_000, AwayWire.codePoints(emoji))
    }

    @Test fun theRequestCountsAsWrittenOnlyOnceTheConnectionIsOpen() = runBlocking {
        // Never connected: nothing was written.
        var writing = 0
        val down = AwayClient { throw AwayDropped(null) }
        val u = down.send(1, "hi", onWriting = { writing++ }).toList().single()
        assertTrue(u is SendUpdate.Dropped)
        assertEquals(0, writing)
        // Connected: the request is about to go out.
        FakeHouse { c ->
            val m = c.next(3_000)
            if (m != null) c.send(AwayWire.ERR, m.req, """{"code":"unavailable","detail":"x"}""")
        }.use { house ->
            val conn = connect(house)
            AwayClient { conn }.send(1, "hi", onWriting = { writing++ }).toList()
            assertEquals(1, writing)
        }
    }

    @Test fun aResendPassesTheSameClientId() = runBlocking {
        val seen = LinkedBlockingQueue<String>()
        FakeHouse { c ->
            while (true) {
                val m = c.next(3_000) ?: break
                seen.add(m.text)
                c.send(AwayWire.ERR, m.req, """{"code":"unavailable","detail":"x"}""")
            }
        }.use { house ->
            val conn = connect(house)
            val client = AwayClient { conn }
            val id = AwayWire.newClientId()
            client.send(1, "hi", clientId = id).toList()
            client.send(1, "hi", clientId = id).toList()
            val a = seen.poll(5, TimeUnit.SECONDS)!!
            val b = seen.poll(5, TimeUnit.SECONDS)!!
            assertTrue(a.contains("\"client_id\":\"$id\""))
            assertTrue(b.contains("\"client_id\":\"$id\""))
        }
    }

    @Test fun anErrorEventWhoseRowDidNotFitSaysTooLarge() = runBlocking {
        FakeHouse { c ->
            val m = c.next()!!
            c.send(AwayWire.RESP, m.req, """{"chat_id":1,"message_id":2,"user_message":{}}""")
            c.send(AwayWire.EVENT, m.req, """{"type":"error","code":"internal","too_large":true}""")
            c.next()
        }.use { house ->
            val conn = connect(house)
            val f = AwayClient { conn }.send(1, "hi").toList().last() as SendUpdate.Failed
            assertTrue(f.tooLarge)
        }
    }

    // ── away.leave (§4.7) ─────────────────────────────────────────────

    private class Book(var e: AwayEnrolment?) : AwayKeyBook {
        override fun awayEnrolmentFor(server: String) = e
        override fun rememberAwayEnrolment(server: String, e: AwayEnrolment?): Boolean { this.e = e; return true }
        override fun awayPinFor(server: String): AwayPin? = null
        override fun rememberAwayPin(server: String, pin: AwayPin) = true
        override fun clearAwayPin(server: String) {}
    }

    private fun leaveWith(answer: (FakeHouse.Conn, FakeHouse.Msg) -> Unit, check: (LeaveResult, Book, String) -> Unit) = runBlocking {
        val asked = LinkedBlockingQueue<String>()
        FakeHouse { c ->
            val m = c.next()!!
            asked.add(m.text)
            answer(c, m)
            c.next(1_000)
        }.use { house ->
            val conn = connect(house)
            val book = Book(enrolment(house))
            val r = AwayEnroll.leaveFromAway(AwayClient { conn }, book, "http://192.168.1.20:6369")
            check(r, book, asked.poll(5, TimeUnit.SECONDS)!!)
        }
    }

    @Test fun leavingWithARespWipesTheKeys() = leaveWith({ c, m -> c.send(AwayWire.RESP, m.req, "{}") }) { r, book, asked ->
        assertEquals("""{"op":"away.leave"}""", asked)
        assertEquals(LeaveResult.Left, r)
        assertNull(book.e)
    }

    @Test fun leavingAndTheByeRevokedWipesTheKeys() = leaveWith({ c, _ -> c.send(AwayWire.HOUSE_BYE, 0, """{"code":"revoked"}""") }) { r, book, _ ->
        assertEquals(LeaveResult.Left, r)
        assertNull(book.e)
    }

    @Test fun leavingRefusedKeepsTheKeys() {
        for (code in listOf("unavailable", "rate")) {
            leaveWith({ c, m -> c.send(AwayWire.ERR, m.req, """{"code":"$code","detail":"x","retry_after":12}""") }) { r, book, _ ->
                assertEquals(LeaveResult.Kept(code, 12), r)
                assertTrue(book.e != null)
            }
        }
    }

    @Test fun leavingWithNoAnswerKeepsTheKeys() = leaveWith({ c, _ -> c.close() }) { r, book, _ ->
        assertEquals(LeaveResult.Kept(null, null), r)
        assertTrue(book.e != null)
    }

    // ── No onion in a log line ────────────────────────────────────────

    @Test fun theOnionNeverReachesALogLine() {
        val onion = "abcdefghijklmnopqrstuvwxyz234567abcdefghijklmnopqrstuvwx"
        val e = AwayEnrolment("k", "n", "$onion.onion", 80, "h", 1, "ready")
        assertFalse(e.toString().contains(onion))
        assertFalse(e.toString().contains("k") && e.toString().contains("torPrivate"))
        val arti = "Unable to connect to $onion.onion:80: descriptor not found"
        assertEquals("Unable to connect to <onion>:80: descriptor not found", AwayText.scrub(arti))
        assertEquals("", AwayText.scrub(null))
    }

    /** A stream to the house whose writes slow down after [afterBytes]: a
     *  picture is then still going out when the test cancels it. */
    private class SlowStream(private val inner: AwayStream, private val afterBytes: Int, private val pauseMs: Long) : AwayStream {
        override val input: InputStream get() = inner.input
        private var written = 0
        override val output: OutputStream = object : OutputStream() {
            override fun write(b: Int) = write(byteArrayOf(b.toByte()), 0, 1)
            override fun write(b: ByteArray, off: Int, len: Int) {
                if (written > afterBytes) Thread.sleep(pauseMs)
                written += len
                inner.output.write(b, off, len)
            }
            override fun flush() = inner.output.flush()
        }
        override fun close() = inner.close()
    }
}
