package com.domovoi.app.away

import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.serialization.json.JsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import java.util.Base64
import java.util.concurrent.atomic.AtomicInteger

/**
 * DAC2 on the phone against a house in this process ([FakeHouse] speaking
 * DAC1 and DAC2, with ML-KEM by Bouncy Castle): the preface's every edge,
 * the handle and the secret, and rekeying both ways.
 */
class AwayHybridConnectionTest {
    private val phone = Curve25519.newPrivate()
    private val kem = TestKem()

    private fun enrolment(house: FakeHouse) = AwayEnrolment(
        torPrivate = Base64.getEncoder().encodeToString(Curve25519.newPrivate()),
        noisePrivate = Base64.getEncoder().encodeToString(phone),
        onion = "a".repeat(56) + ".onion", port = 80,
        houseNoisePub = AwayKeys.b64url(house.housePublic), proto = 2,
    )

    private suspend fun dial(
        house: FakeHouse, pinned: Boolean, kem: KemBackend = this.kem, timeoutMs: Long = 5_000,
        rekeyFrames: Int = AwayConnection.REKEY_FRAMES, rekeyMs: Long = AwayConnection.REKEY_MS,
        monotonic: () -> Long = { System.nanoTime() / 1_000_000 }, pingEveryMs: Long = 60_000, maxAgeMs: Long = AwayConnection.MAX_AGE_MS,
        log: MutableList<String> = mutableListOf(),
    ) = AwayDial.dial(
        { house.stream() }, enrolment(house), "1.6.0", pinned, kem = kem, log = { log += it }, timeoutMs = timeoutMs,
        rekeyFrames = rekeyFrames, rekeyMs = rekeyMs, monotonic = monotonic, pingEveryMs = pingEveryMs, maxAgeMs = maxAgeMs,
    )

    private val list = AwayWire.list()

    /** Answers every request with `{}` forever. */
    private fun answerAll(c: FakeHouse.Conn) {
        while (true) {
            val m = c.next(3_000) ?: return
            if (m.kind == AwayWire.REQ) c.send(AwayWire.RESP, m.req, "{\"threads\":[]}")
        }
    }

    private suspend fun ask(conn: AwayConnection): JsonObject =
        withTimeout(5_000) { conn.exchange(list) { r -> (r.receive() as HouseReply.Resp).body } }

    @Test fun aHybridConnectionCarriesRequests() = runBlocking {
        FakeHouse(script = ::answerAll).use { house ->
            val conn = dial(house, pinned = false)
            assertTrue(conn.hybrid)
            assertEquals(1, house.dac2Handshakes.get())
            assertEquals(0, house.dac1Attempts.get())
            assertEquals(JsonObject::class, ask(conn)::class)
            assertEquals("the ML-KEM handle was used and nothing is left", 0, kem.live)
            assertTrue("the shared secret was zeroed", kem.secrets.all { s -> s.all { it == 0.toByte() } })
            conn.close()
        }
    }

    @Test fun aHouseThatClosesBeforeMessage2IsFallenBackFromWhenNotPinned() = runBlocking {
        FakeHouse(speaksDac2 = false, script = ::answerAll).use { house ->
            val log = mutableListOf<String>()
            val conn = dial(house, pinned = false, log = log)
            assertFalse(conn.hybrid)
            assertEquals(1, house.dac2Attempts.get())
            assertEquals(1, house.dac1Attempts.get())
            assertTrue(log.any { "trying DAC1" in it })
            ask(conn)
            assertEquals(0, kem.live)
            conn.close()
        }
    }

    @Test fun aResetBeforeMessage2CountsAsAClose() = runBlocking {
        val first = AtomicInteger()
        FakeHouse(beforeMsg2 = { s, hybrid ->
            if (hybrid) {
                s.setSoLinger(true, 0) // a close with data unread: RST, as a 1.5.0 house's
                s.close()
                first.incrementAndGet()
                false
            } else true
        }, script = ::answerAll).use { house ->
            val conn = dial(house, pinned = false)
            assertFalse(conn.hybrid)
            assertEquals(1, first.get())
            assertEquals(1, house.dac1Attempts.get())
            conn.close()
        }
    }

    @Test fun aBadMessage2IsAFailureNeverAFallback() = runBlocking {
        FakeHouse(tamperMsg2 = { m -> m.copyOf().also { it[it.size - 5] = (it[it.size - 5].toInt() xor 1).toByte() } }, script = ::answerAll).use { house ->
            try {
                dial(house, pinned = false); fail("a message 2 that doesn't verify was taken")
            } catch (e: AwayHandshakeFailed) {
            }
            assertEquals(1, house.dac2Attempts.get())
            assertEquals("no DAC1 after a bad message 2", 0, house.dac1Attempts.get())
            assertEquals(0, kem.live)
        }
    }

    @Test fun aMessage2OfTheWrongSizeIsAFailureNeverAFallback() = runBlocking {
        FakeHouse(tamperMsg2 = { it.copyOf(it.size - 1) }, script = ::answerAll).use { house ->
            try {
                dial(house, pinned = false); fail("accepted")
            } catch (e: AwayHandshakeFailed) {
            }
            assertEquals(0, house.dac1Attempts.get())
            assertEquals(0, kem.live)
        }
    }

    @Test fun aHouseHelloOfAnotherProtoIsAFailureNeverAFallback() = runBlocking {
        FakeHouse(tamperPayload2 = { it.copyOf().also { p -> p[1] = 1 } }, script = ::answerAll).use { house ->
            try {
                dial(house, pinned = false); fail("accepted")
            } catch (e: AwayHandshakeFailed) {
            }
            assertEquals(0, house.dac1Attempts.get())
            assertEquals(0, kem.live)
        }
    }

    @Test fun aTimeoutIsAFailureNeverAFallback() = runBlocking {
        FakeHouse(beforeMsg2 = { _, hybrid -> if (hybrid) Thread.sleep(1_500); true }, script = ::answerAll).use { house ->
            try {
                dial(house, pinned = false, timeoutMs = 300); fail("accepted")
            } catch (e: Dac2Closed) {
                fail("a timeout was read as a close by the house")
            } catch (e: AwayHandshakeFailed) {
            }
            assertEquals(0, house.dac1Attempts.get())
            assertEquals(0, kem.live)
        }
    }

    @Test fun aPinnedHouseIsNeverSpokenDac1To() = runBlocking {
        FakeHouse(speaksDac2 = false, script = ::answerAll).use { house ->
            try {
                dial(house, pinned = true); fail("connected")
            } catch (e: Dac2Closed) {
            }
            assertEquals(1, house.dac2Attempts.get())
            assertEquals("DAC1 is never spoken to a pinned house", 0, house.dac1Attempts.get())
            assertEquals(0, kem.live)
        }
    }

    @Test fun aPinnedHouseThatResetsIsNotSpokenDac1ToEither() = runBlocking {
        FakeHouse(beforeMsg2 = { s, h -> if (h) { s.setSoLinger(true, 0); s.close(); false } else true }, script = ::answerAll).use { house ->
            try {
                dial(house, pinned = true); fail("connected")
            } catch (e: AwaySilence) {
            }
            assertEquals(0, house.dac1Attempts.get())
        }
    }

    /** A library that fails: no key pair, or a decapsulation that is refused. */
    private class BrokenKem(val failKeygen: Boolean) : KemBackend {
        val freed = mutableListOf<Long>()
        var made = 0L
        override fun keygen(ekOut: ByteArray): Long {
            if (failKeygen) throw KemException("no")
            made = 7
            return 7
        }
        override fun decapsulate(handle: Long, ct: ByteArray, ssOut: ByteArray) {
            ssOut.fill(9) // partly written
            throw KemException("refused")
        }
        override fun free(handle: Long) { freed += handle }
    }

    @Test fun aMissingOrRefusingLibraryIsAFailureNeverAFallback() = runBlocking {
        for (failKeygen in listOf(true, false)) {
            FakeHouse(script = ::answerAll).use { house ->
                val broken = BrokenKem(failKeygen)
                try {
                    dial(house, pinned = false, kem = broken); fail("connected without ML-KEM")
                } catch (e: AwayHandshakeFailed) {
                }
                assertEquals("never DAC1 when ML-KEM fails", 0, house.dac1Attempts.get())
                if (!failKeygen) assertEquals("the handle is freed even when decapsulation fails", listOf(7L), broken.freed)
            }
        }
    }

    @Test fun aTamperedCiphertextEndsTheConnectionOnItsFirstFrame() = runBlocking {
        FakeHouse(tamperPayload2 = { p -> p.copyOf().also { it[10] = (it[10].toInt() xor 1).toByte() } }) { c ->
            c.next(3_000)?.let { c.send(AwayWire.RESP, it.req, "{}") }
        }.use { house ->
            val conn = dial(house, pinned = false)
            val r = withTimeout(5_000) { conn.exchange(list) { it.receive() } }
            assertTrue("implicit rejection gives different keys: $r", r is HouseReply.Closed)
            assertEquals(0, house.dac1Attempts.get())
        }
    }

    @Test fun thePhoneRekeysAfterTheFrameCountAndTheHouseFollows() = runBlocking {
        val seen = AtomicInteger()
        FakeHouse { c -> answerAll(c); seen.set(c.rekeysIn.get()) }.use { house ->
            val conn = dial(house, pinned = false, rekeyFrames = 3)
            repeat(7) { ask(conn) }
            conn.close()
            Thread.sleep(300)
            // REKEY goes before the 4th and 7th request (a REKEY resets the count).
            assertEquals(2, seen.get())
        }
    }

    @Test fun thePhoneRekeysAfterTenMinutes() = runBlocking {
        val seen = AtomicInteger()
        FakeHouse { c -> answerAll(c); seen.set(c.rekeysIn.get()) }.use { house ->
            var now = 1_000L
            val conn = dial(house, pinned = false, monotonic = { now })
            ask(conn)
            now += AwayConnection.REKEY_MS - 1
            ask(conn)
            now += 1 // exactly ten minutes since the open
            ask(conn)
            ask(conn)
            conn.close()
            Thread.sleep(300)
            assertEquals(1, seen.get())
        }
    }

    @Test fun theHouseRekeysAndThePhoneFollows() = runBlocking {
        FakeHouse { c ->
            repeat(3) {
                val m = c.next(3_000) ?: return@FakeHouse
                if (it == 1) c.rekeyOut() // the last frame under the old key, then the switch
                c.send(AwayWire.RESP, m.req, "{\"n\":$it}")
            }
            c.next(3_000)
        }.use { house ->
            val conn = dial(house, pinned = false)
            repeat(3) { assertEquals("an answer after the house's rekey", it.toString(), ask3(conn)) }
            assertTrue(conn.isOpen)
            conn.close()
        }
    }

    private suspend fun ask3(conn: AwayConnection): String = withTimeout(5_000) {
        conn.exchange(list) { r -> (r.receive() as HouseReply.Resp).body["n"].toString() }
    }

    @Test fun aHouseRekeyNeedsAHybridConnectionAndAnEmptyBody() = runBlocking {
        // On DAC1 a 0x86 closes the connection.
        FakeHouse(speaksDac2 = false) { c ->
            c.next(3_000)
            c.send(AwayWire.HOUSE_REKEY, 0)
            c.next(3_000)
        }.use { house ->
            val conn = dial(house, pinned = false)
            assertFalse(conn.hybrid)
            val r = withTimeout(5_000) { conn.exchange(list) { it.receive() } }
            assertEquals(HouseReply.Closed(null), r)
        }
        // On DAC2 one with a req, or a body, does too.
        for (bad in listOf<(FakeHouse.Conn) -> Unit>({ it.send(AwayWire.HOUSE_REKEY, 3) }, { it.send(AwayWire.HOUSE_REKEY, 0, byteArrayOf(1)) })) {
            FakeHouse { c -> c.next(3_000); bad(c); c.next(3_000) }.use { house ->
                val conn = dial(house, pinned = false)
                assertTrue(conn.hybrid)
                val r = withTimeout(5_000) { conn.exchange(list) { it.receive() } }
                assertEquals(HouseReply.Closed(null), r)
            }
        }
    }

    @Test fun aHybridConnectionOlderThanADayIsClosed() = runBlocking {
        FakeHouse(script = ::answerAll).use { house ->
            val conn = dial(house, pinned = false, pingEveryMs = 40, maxAgeMs = 150)
            withTimeout(5_000) { conn.closed.first { it != null } }
            assertFalse(conn.isOpen)
        }
    }

    @Test fun theFirstFrameWithoutARekeyStillWorksAfterManyFrames() = runBlocking {
        // 70 frames with the default thresholds: no rekey due, nothing breaks.
        FakeHouse(script = ::answerAll).use { house ->
            val conn = dial(house, pinned = false)
            repeat(70) { ask(conn) }
            assertEquals(0, house.errors.size)
            conn.close()
        }
        assertNull(null)
    }
}
