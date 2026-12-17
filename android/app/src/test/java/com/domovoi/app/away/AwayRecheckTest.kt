package com.domovoi.app.away

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.IOException
import java.util.Base64
import java.util.concurrent.atomic.AtomicInteger

/**
 * The foreground re-check's rules (AwayRecheck.kt): what a trigger does, how
 * often, and that a failed check never makes a line more hopeful.
 */
class AwayRecheckTest {
    private var now = 1_000_000L
    private val lines = mutableListOf<String>()
    private fun recheck() = AwayRecheck(clock = { now }, log = { lines.add(it) })
    private val failure = AwayPendingState(failureLine = true)

    @Test fun aHealthyStatusNeedsNoCheck() {
        val r = recheck()
        AwayTrigger.values().forEach { assertTrue(r.plan(it, "h", AwayPendingState()).none) }
        assertTrue("nothing logged", lines.isEmpty())
    }

    @Test fun aResumeWithAFailureLineMakesOneListRead() {
        val plan = recheck().plan(AwayTrigger.Resume, "h", failure)
        assertEquals(AwayRecheckPlan(listRead = true), plan)
        assertEquals(listOf("away recheck: resume"), lines)
    }

    @Test fun aBurstOfTriggersIsOneCheck() {
        val r = recheck()
        val plans = listOf(AwayTrigger.Network, AwayTrigger.Resume, AwayTrigger.Network, AwayTrigger.Resume, AwayTrigger.Network)
            .map { now += 200; r.plan(it, "h", failure) }
        assertEquals("one read in the burst", 1, plans.count { it.listRead })
        assertEquals(4, lines.count { it == "away recheck: skipped (spacing)" })
        assertEquals(1, lines.count { it == "away recheck: network" })
    }

    @Test fun theSpacingIs30SecondsAndAnotherCheckComesAfterIt() {
        val r = recheck()
        assertTrue(r.plan(AwayTrigger.Resume, "h", failure).listRead)
        now += 29_999
        assertTrue(r.plan(AwayTrigger.Resume, "h", failure).none)
        now += 1
        assertTrue(r.plan(AwayTrigger.Resume, "h", failure).listRead)
    }

    @Test fun theSpacingIsPerHouse() {
        val r = recheck()
        assertTrue(r.plan(AwayTrigger.Resume, "a", failure).listRead)
        assertTrue(r.plan(AwayTrigger.Resume, "b", failure).listRead)
        assertTrue(r.plan(AwayTrigger.Resume, "a", failure).none)
    }

    @Test fun aClockThatMovedBackDoesNotBlockForever() {
        val r = recheck()
        assertTrue(r.plan(AwayTrigger.Resume, "h", failure).listRead)
        now -= 3_600_000
        assertTrue(r.plan(AwayTrigger.Resume, "h", failure).listRead)
    }

    @Test fun openingMakesNoExtraRequestAndKeepsTheNextResumeFromAskingAgain() {
        val r = recheck()
        assertTrue("the screen's own read is the check", r.plan(AwayTrigger.Open, "h", failure).none)
        assertEquals(listOf("away recheck: open"), lines)
        now += 2_000
        assertTrue(r.plan(AwayTrigger.Resume, "h", failure).none)
        assertEquals("away recheck: skipped (spacing)", lines.last())
    }

    @Test fun aWaitingMessageIsRetriedNotListed() {
        val plan = recheck().plan(AwayTrigger.Network, "h", AwayPendingState(pendingSend = true, failureLine = true))
        assertEquals(AwayRecheckPlan(retrySend = true), plan)
        assertEquals(listOf("away recheck: network", "away retry: pending send"), lines)
    }

    @Test fun aLostReplyIsAskedForNeverSentAgain() {
        val plan = recheck().plan(AwayTrigger.Resume, "h", AwayPendingState(lostReply = true, failureLine = true))
        assertEquals(AwayRecheckPlan(askReply = true), plan)
        assertFalse(plan.retrySend)
        assertEquals(listOf("away recheck: resume", "away resume: asking for reply"), lines)
    }

    @Test fun theLogLinesNeverCarryTextOrAddresses() {
        val r = recheck()
        r.plan(AwayTrigger.Network, "http://192.168.1.20:6369", AwayPendingState(pendingSend = true))
        assertTrue(lines.none { it.contains("192.168") || it.contains("http") })
    }

    @Test fun theFirstNetworkCallbackAfterRegisteringIsNotANetworkReturning() {
        val edge = AwayNetworkEdge()
        assertFalse(edge.onAvailable())
        assertTrue(edge.onAvailable())
        assertTrue(edge.onAvailable())
    }

    @Test fun aFailedCheckKeepsTheWorseLine() {
        val off = AwayLink.Failed(AwayText.AWAY_OFF)
        val notAnswering = AwayLink.Failed(AwayText.NOT_ANSWERING)
        val cant = AwayLink.Failed(AwayText.UNREACHABLE)
        assertEquals(off, awayKeepWorse(off, cant))
        assertEquals(off, awayKeepWorse(off, AwayLink.Idle))
        assertEquals(notAnswering, awayKeepWorse(notAnswering, cant))
        assertEquals("worse is allowed to come", off, awayKeepWorse(cant, off))
        assertEquals("a connecting link is left alone", AwayLink.Connecting(), awayKeepWorse(off, AwayLink.Connecting()))
        assertEquals("a connected one too", AwayLink.Connected, awayKeepWorse(off, AwayLink.Connected))
    }

    // The light read itself, against a house.

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private val phone = Curve25519.newPrivate()

    private class Flaky(private val house: FakeHouse) : AwayTransport {
        @Volatile var down = false
        val opens = AtomicInteger()
        override suspend fun open(e: AwayEnrolment): AwayStream {
            if (down) throw IOException("down")
            opens.incrementAndGet()
            return house.stream()
        }
        override fun stop() {}
    }

    private fun enrolment(house: FakeHouse) = AwayEnrolment(
        torPrivate = Base64.getEncoder().encodeToString(Curve25519.newPrivate()),
        noisePrivate = Base64.getEncoder().encodeToString(phone),
        onion = "a".repeat(56) + ".onion", port = 80,
        houseNoisePub = AwayKeys.b64url(house.housePublic), proto = 1,
    )

    @Test fun aFailedCheckNeverClearsOrSoftensTurnedOffAndASuccessClearsIt() = runBlocking {
        val connection = AtomicInteger()
        val lists = AtomicInteger()
        FakeHouse { c ->
            if (connection.getAndIncrement() == 0) {
                c.next()
                c.send(AwayWire.HOUSE_BYE, 0, """{"code":"away_off"}""")
                Thread.sleep(300)
            } else {
                while (true) {
                    val m = c.next(3_000) ?: break
                    if (m.text.contains("chat.list")) {
                        lists.incrementAndGet()
                        c.send(AwayWire.RESP, m.req, """{"threads":[],"next":null}""")
                    }
                }
            }
        }.use { house ->
            val t = Flaky(house)
            val answered = mutableListOf<String>()
            val s = AwaySession(
                t, { enrolment(house) }, "1.5.0", scope,
                onAnswered = { answered.add(it) }, currentServer = { "http://h" },
            )
            s.acquire()
            try { s.client.list() } catch (e: AwayDropped) { }
            delay(150)
            assertEquals(AwayLink.Failed(AwayText.AWAY_OFF), s.link.value)
            val answeredBefore = answered.size

            t.down = true
            assertFalse("the house can't be reached", s.lightCheck())
            assertEquals("still turned off, not 'can't reach'", AwayLink.Failed(AwayText.AWAY_OFF), s.link.value)
            assertEquals("nothing noted as answering", answeredBefore, answered.size)
            assertEquals(0, lists.get())

            t.down = false
            assertTrue(s.lightCheck())
            assertEquals(1, lists.get())
            assertEquals(AwayLink.Connected, s.link.value)
            assertEquals("the house that carried it is the one noted", "http://h", answered.last())
        }
    }

    @Test fun theLightCheckIsOneReadOnlyListRequest() = runBlocking {
        val ops = mutableListOf<String>()
        FakeHouse { c ->
            while (true) {
                val m = c.next(3_000) ?: break
                ops.add(Regex("\"op\":\"([a-z.]+)\"").find(m.text)?.groupValues?.get(1) ?: "?")
                c.send(AwayWire.RESP, m.req, """{"threads":[],"next":"more"}""")
            }
        }.use { house ->
            val s = AwaySession(Flaky(house), { enrolment(house) }, "1.5.0", scope)
            s.acquire()
            assertTrue(s.lightCheck())
            assertEquals(listOf("chat.list"), ops)
        }
    }

    @Test fun notAcquiredMeansNoCheckAndNoTransport() = runBlocking {
        FakeHouse { }.use { house ->
            val t = Flaky(house)
            val s = AwaySession(t, { enrolment(house) }, "1.5.0", scope)
            assertFalse(s.lightCheck())
            assertEquals("no background Tor", 0, t.opens.get())
        }
    }
}
