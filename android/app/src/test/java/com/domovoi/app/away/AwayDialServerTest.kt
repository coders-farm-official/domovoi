package com.domovoi.app.away

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.async
import com.domovoi.app.ui.screens.chat.AwayReplyFollower
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.Base64
import java.util.concurrent.CopyOnWriteArrayList

/**
 * A dial writes only to the server it was started for (a Tor handshake can
 * end 90 s after the person switched to another house), and a close we
 * caused never marks a pin broken.
 */
class AwayDialServerTest {
    private val phone = Curve25519.newPrivate()
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)

    private fun enrolment(house: FakeHouse, state: String? = null) = AwayEnrolment(
        torPrivate = Base64.getEncoder().encodeToString(Curve25519.newPrivate()),
        noisePrivate = Base64.getEncoder().encodeToString(phone),
        onion = "c".repeat(56) + ".onion", port = 80,
        houseNoisePub = AwayKeys.b64url(house.housePublic), proto = 1, state = state,
    )

    @Test fun aHandshakeThatEndsAfterAServerSwitchWritesToTheServerItWasFor() = runBlocking {
        FakeHouse { c -> while (c.next(3_000) != null) Unit }.use { house ->
            var active = "A"
            val events = CopyOnWriteArrayList<String>()
            val entered = CompletableDeferred<Unit>()
            val gate = CompletableDeferred<Unit>()
            val s = AwaySession(
                AwaySessionTest.Loop(house), { server -> enrolment(house, state = "starting").takeIf { server in listOf("A", "B") } }, "1.6.0", scope,
                opener = { _, _, _ ->
                    entered.complete(Unit)
                    gate.await()
                    AwayConnection.openHybrid(house.stream(), phone, house.housePublic, "1.6.0", timeoutMs = 5_000)
                },
                pinned = { server -> events += "pinned?$server"; false },
                onHybrid = { server -> events += "pin:$server" },
                onConnected = { server, hybrid -> events += "state:$server:$hybrid" },
                onReady = { server -> events += "ready:$server" },
                currentServer = { active },
            )
            s.acquire()
            val dial = async { s.connection() }
            withTimeout(5_000) { entered.await() }
            active = "B" // the person switched houses while the handshake is pending
            gate.complete(Unit)
            withTimeout(10_000) { dial.await() }
            assertEquals(listOf("pinned?A", "pin:A", "state:A:true"), events.filter { !it.startsWith("ready") })
            assertEquals(listOf("ready:A"), events.filter { it.startsWith("ready") })
            assertTrue("nothing for B: $events", events.none { it.endsWith(":B") || it.endsWith("?B") || it.contains(":B:") })
            s.stopNow().join()
        }
    }

    /** A request waits for the session lock, and the connection picks its
     *  house inside it. A switch during that wait sends the request to the
     *  new house: the connection handed out says so ([AwayConnection.house]),
     *  the request's carrier takes it, and only that house is noted. */
    @Test fun aConnectionHandedOutAfterASwitchDuringTheLockWaitIsTheOtherHouses() = runBlocking {
        FakeHouse { c -> while (c.next(3_000) != null) Unit }.use { house ->
            var active = "A"
            val answered = CopyOnWriteArrayList<String>()
            val firstEntered = CompletableDeferred<Unit>()
            val firstGate = CompletableDeferred<Unit>()
            var calls = 0
            val s = AwaySession(
                AwaySessionTest.Loop(house), { server -> enrolment(house).takeIf { server in listOf("A", "B") } }, "1.6.0", scope,
                onAnswered = { server -> answered += server },
                opener = { _, _, _ ->
                    if (++calls == 1) {
                        // An earlier dial for A holds the lock, then fails.
                        firstEntered.complete(Unit)
                        firstGate.await()
                        throw AwaySilence("nothing")
                    }
                    AwayConnection.openHybrid(house.stream(), phone, house.housePublic, "1.6.0", timeoutMs = 5_000)
                },
                currentServer = { active },
            )
            s.acquire()
            val first = async { runCatching { s.connection() } }
            withTimeout(5_000) { firstEntered.await() }
            val second = async { s.connection() }  // the request waits for the lock, still meaning A
            active = "B"                           // the person switches houses meanwhile
            firstGate.complete(Unit)
            withTimeout(5_000) { first.await() }
            val conn = withTimeout(10_000) { second.await() } // the lock goes to it: B's connection
            assertEquals("B", conn.house)
            assertEquals("B's own handshake is the house answering: $answered", listOf("B"), answered.toList())
            val via = AwayCarrier().also { it.house = conn.house } // as AwayClient does
            via.house?.let(s::noteHouseAnswered)   // B's answer lands
            assertEquals("B only, its handshake and then its answer; never A: $answered", listOf("B", "B"), answered.toList())
            s.stopNow().join()
        }
    }

    /** The gap a session-wide "last served house" left: a request is carried
     *  by B's connection, the person goes back to A and a NEW A connection is
     *  handed out, and only then the first request's answer lands. It is B's
     *  answer; A (the house the request started for, and the house served now)
     *  must not be noted by it. */
    @Test fun aLateAnswerFromTheOtherHousesConnectionDoesNotNoteTheHouseSwitchedBackTo() = runBlocking {
        FakeHouse { c -> while (c.next(3_000) != null) Unit }.use { house ->
            var active = "A"
            val answered = CopyOnWriteArrayList<String>()
            val firstEntered = CompletableDeferred<Unit>()
            val firstGate = CompletableDeferred<Unit>()
            var calls = 0
            val s = AwaySession(
                AwaySessionTest.Loop(house), { server -> enrolment(house).takeIf { server in listOf("A", "B") } }, "1.6.0", scope,
                onAnswered = { server -> answered += server },
                opener = { _, _, _ ->
                    if (++calls == 1) {
                        firstEntered.complete(Unit)
                        firstGate.await()
                        throw AwaySilence("nothing")
                    }
                    AwayConnection.openHybrid(house.stream(), phone, house.housePublic, "1.6.0", timeoutMs = 5_000)
                },
                currentServer = { active },
            )
            s.acquire()
            val first = async { runCatching { s.connection() } }
            withTimeout(5_000) { firstEntered.await() }
            val request = async { s.connection() } // request 1 starts for A, waits for the lock
            active = "B"
            firstGate.complete(Unit)
            withTimeout(5_000) { first.await() }
            val connB = withTimeout(10_000) { request.await() }
            val via = AwayCarrier().also { it.house = connB.house } // request 1 went to B
            assertEquals("B", via.house)
            // The person switches back to A; B's connection ends, so the next
            // request dials A anew.
            active = "A"
            connB.close()
            val connA = withTimeout(10_000) { s.connection() }
            assertEquals("A", connA.house)
            assertEquals("a second dial, for A", 3, calls)
            // Only now does request 1's answer land.
            val follower = AwayReplyFollower(mutableListOf(), { true }, {}, {}, noteAnswered = s::noteHouseAnswered)
            follower.follow(flowOf(SendUpdate.Delta("hi")), { null }, via)
            // B's handshake, A's new handshake, then request 1's answer: B's.
            // (de97cf172's rule noted A here: [B, A, A].)
            assertEquals("B's late answer notes B and never A: $answered", listOf("B", "A", "B"), answered.toList())
            s.stopNow().join()
        }
    }

    @Test fun silenceAfterAServerSwitchIsForTheServerItWasFor() = runBlocking {
        FakeHouse { c -> while (c.next(3_000) != null) Unit }.use { house ->
            var active = "A"
            val silences = CopyOnWriteArrayList<String>()
            val entered = CompletableDeferred<Unit>()
            val gate = CompletableDeferred<Unit>()
            val s = AwaySession(
                AwaySessionTest.Loop(house), { enrolment(house) }, "1.6.0", scope,
                opener = { _, _, _ -> entered.complete(Unit); gate.await(); throw AwaySilence("nothing") },
                onSilence = { server, _ -> silences += server },
                currentServer = { active },
            )
            s.acquire()
            val dial = async { runCatching { s.connection() } }
            withTimeout(5_000) { entered.await() }
            active = "B"
            gate.complete(Unit)
            withTimeout(10_000) { dial.await() }
            assertEquals(listOf("A"), silences.toList())
            s.stopNow().join()
        }
    }

    /** Like Tor: stopping it closes every stream it opened, under whoever reads. */
    private class ClosingTransport(private val house: FakeHouse) : AwayTransport {
        val opens = java.util.concurrent.atomic.AtomicInteger()
        private val streams = CopyOnWriteArrayList<AwayStream>()
        override suspend fun open(e: AwayEnrolment): AwayStream {
            opens.incrementAndGet()
            return house.stream().also { streams += it }
        }
        override fun stop() { streams.forEach { runCatching { it.close() } } }
    }

    private class Stopped(val broken: Int, val dac1: Int, val opens: Int, val dropped: Boolean, val link: AwayLink)

    private suspend fun CoroutineScope.stopMidHandshake(pinned: Boolean): Stopped {
        // The house reads message 1, then sits on the handshake.
        FakeHouse(beforeMsg2 = { _, _ -> Thread.sleep(3_000); false }) { }.use { house ->
            val t = ClosingTransport(house)
            val s = AwaySession(t, { enrolment(house) }, "1.6.0", scope, pinned = { pinned }, currentServer = { "A" })
            s.acquire()
            val dial = async { runCatching { s.connection() } }
            withTimeout(5_000) { while (house.dac2Attempts.get() == 0) kotlinx.coroutines.delay(20) }
            kotlinx.coroutines.delay(300) // message 1 is out; the read for message 2 is blocked
            s.stopNow().join()
            val r = withTimeout(10_000) { dial.await() }
            return Stopped(0, house.dac1Attempts.get(), t.opens.get(), r.exceptionOrNull() is AwayDropped, s.link.value)
        }
    }

    @Test fun aPinnedDialWeCloseMidHandshakeDoesNotBreakThePinOrFallBack() = runBlocking {
        val r = stopMidHandshake(pinned = true)
        assertEquals("our own close writes nothing", 0, r.broken)
        assertEquals("no DAC1 attempt", 0, r.dac1)
        assertEquals(1, r.opens)
        assertTrue("dropped quietly", r.dropped)
        assertEquals("no 'can't reach' line for our own stop", AwayLink.Idle, r.link)
    }

    @Test fun anUnpinnedDialWeCloseMidHandshakeDoesNotFallBackToDac1() = runBlocking {
        val r = stopMidHandshake(pinned = false)
        assertEquals("no pin broken", 0, r.broken)
        assertEquals("our own close never triggers DAC1", 0, r.dac1)
        assertEquals(1, r.opens)
        assertTrue("dropped quietly", r.dropped)
        assertEquals(AwayLink.Idle, r.link)
    }

    @Test fun aPinnedDialCancelledByANewerDialDoesNotBreakThePin() = runBlocking {
        FakeHouse { c -> while (c.next(3_000) != null) Unit }.use { house ->
            val calls = java.util.concurrent.atomic.AtomicInteger()
            val firstIn = CompletableDeferred<Unit>()
            val firstGate = CompletableDeferred<Unit>()
            val s = AwaySession(
                AwaySessionTest.Loop(house), { enrolment(house) }, "1.6.0", scope,
                opener = { _, _, _ ->
                    if (calls.incrementAndGet() == 1) {
                        firstIn.complete(Unit); firstGate.await()
                        throw Dac2Closed("the stream closed under the first dial")
                    }
                    AwayConnection.openHybrid(house.stream(), phone, house.housePublic, "1.6.0", timeoutMs = 5_000)
                },
                pinned = { true }, currentServer = { "A" },
            )
            s.acquire()
            val first = async { runCatching { s.openSeparate() } }
            withTimeout(5_000) { firstIn.await() }
            val second = s.openSeparate() // a newer dial
            firstGate.complete(Unit)
            withTimeout(10_000) { first.await() }
            second.close()
            s.stopNow().join()
        }
    }

    /** R8-ANDROID-FIXES-6 (A2 class): a house restart or update while a pinned phone is away. */
    @Test fun aPinnedHouseThatClosesBeforeMessage2IsCantReachNeverALostPin() = runBlocking {
        FakeHouse(speaksDac2 = false) { }.use { house ->
            val events = CopyOnWriteArrayList<String>()
            val s = AwaySession(
                AwaySessionTest.Loop(house), { enrolment(house) }, "1.6.0", scope,
                pinned = { true }, currentServer = { "A" },
                onHybrid = { events += "pin:$it" },
                onConnected = { server, _ -> events += "state:$server" },
            )
            s.acquire()
            val r = runCatching { s.connection() }
            assertTrue(r.exceptionOrNull() is AwayDropped)
            assertEquals("can't reach your house", AwayLink.Failed(AwayText.UNREACHABLE), s.link.value)
            assertEquals("no pin or state written for a close", emptyList<String>(), events.toList())
            assertEquals("no DAC1 to a pinned house", 0, house.dac1Attempts.get())
            s.stopNow().join()
        }
    }

    @Test fun aServerForgottenMidHandshakeGetsNoPinOrState() = runBlocking {
        for (pinned in listOf(false, true)) {
            FakeHouse { c -> while (c.next(3_000) != null) Unit }.use { house ->
                val held = java.util.concurrent.ConcurrentHashMap.newKeySet<String>().also { it += listOf("A", "B") }
                val events = CopyOnWriteArrayList<String>()
                val entered = CompletableDeferred<Unit>()
                val gate = CompletableDeferred<Unit>()
                val s = AwaySession(
                    AwaySessionTest.Loop(house), { server -> enrolment(house, state = "starting").takeIf { server in held } }, "1.6.0", scope,
                    opener = { _, _, _ ->
                        entered.complete(Unit)
                        gate.await()
                        if (pinned) throw Dac2Closed("closed")
                        AwayConnection.openHybrid(house.stream(), phone, house.housePublic, "1.6.0", timeoutMs = 5_000)
                    },
                    pinned = { pinned },
                    onHybrid = { events += "pin:$it" },
                    onConnected = { server, _ -> events += "state:$server" },
                    onReady = { events += "ready:$it" },
                    onSilence = { server, _ -> events += "silence:$server" },
                    currentServer = { "A" },
                )
                s.acquire()
                val dial = async { runCatching { s.connection() } }
                withTimeout(5_000) { entered.await() }
                held -= "A" // A is unpaired while the handshake is pending
                gate.complete(Unit)
                val r = withTimeout(10_000) { dial.await() }
                assertTrue("pinned=$pinned: $r", r.exceptionOrNull() is AwayDropped)
                assertEquals("pinned=$pinned: nothing written for A or B", emptyList<String>(), events.toList())
                assertEquals(AwayLink.Idle, s.link.value)
                s.stopNow().join()
            }
        }
    }
}
