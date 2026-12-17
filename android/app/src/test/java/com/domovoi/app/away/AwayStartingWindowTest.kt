package com.domovoi.app.away

import com.domovoi.app.ui.screens.chat.awayListLine
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import java.io.IOException
import java.util.Base64
import java.util.concurrent.atomic.AtomicInteger

/**
 * "Your house is getting ready" is only true while a house that was just
 * started could still be publishing its onion. Past that, with the onion
 * still missing, the phone says the house isn't answering (away chat may
 * have been turned off while nothing was connected to hear a BYE).
 */
class AwayStartingWindowTest {
    private val phone = Curve25519.newPrivate()
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)

    private fun enrolment(house: FakeHouse, state: String?) = AwayEnrolment(
        torPrivate = Base64.getEncoder().encodeToString(Curve25519.newPrivate()),
        noisePrivate = Base64.getEncoder().encodeToString(phone),
        onion = "a".repeat(56) + ".onion", port = 80,
        houseNoisePub = AwayKeys.b64url(house.housePublic), proto = 1, state = state,
    )

    /** Can't find the onion until [down] is cleared; then reaches the house. */
    private class Flaky(private val house: FakeHouse) : AwayTransport {
        @Volatile var down = true
        override suspend fun open(e: AwayEnrolment): AwayStream {
            if (down) throw IOException("onion not found")
            return house.stream()
        }
        override fun stop() {}
    }

    private class Book : AwayStateBook {
        var state: String? = "starting"
        var note: String? = null
        override fun setAwayState(server: String, state: String?) { this.state = state }
        override fun setAwayNote(server: String, line: String?) { note = line }
        override fun awayNoteFor(server: String): String? = note
    }

    private suspend fun fails(s: AwaySession) {
        try { s.connection(); fail("connected") } catch (e: AwayDropped) { }
    }

    @Test fun insideTheWindowTheLineSaysGettingReady() = runBlocking {
        FakeHouse { }.use { house ->
            var now = 1_000_000L
            val s = AwaySession(Flaky(house), { enrolment(house, "starting") }, "1.6.0", scope, clock = { now })
            s.acquire()
            fails(s)
            assertEquals(AwayLink.Failed(AwayText.STARTING), s.link.value)
            now += AwaySession.WINDOW_MS - 1
            fails(s)
            assertEquals(AwayLink.Failed(AwayText.STARTING), s.link.value)
        }
    }

    @Test fun pastTheWindowWithTheOnionStillMissingSaysItIsNotAnswering() = runBlocking {
        FakeHouse { }.use { house ->
            var now = 1_000_000L
            val s = AwaySession(Flaky(house), { enrolment(house, "starting") }, "1.6.0", scope, clock = { now })
            s.acquire()
            fails(s)
            now += AwaySession.WINDOW_MS + 1
            fails(s)
            assertEquals(AwayLink.Failed(AwayText.NOT_ANSWERING), s.link.value)
            assertEquals("Your house isn't answering. Away chat may be off — check at home.", AwayText.NOT_ANSWERING)
            assertNotEquals(AwayText.STARTING, (s.link.value as AwayLink.Failed).line)
        }
    }

    @Test fun theHousesOwnCountdownKeepsTheWindowOpenUntilItRunsOut() = runBlocking {
        FakeHouse { }.use { house ->
            var now = 1_000_000L
            val s = AwaySession(Flaky(house), { enrolment(house, "starting") }, "1.6.0", scope, clock = { now })
            s.acquire()
            fails(s)
            s.noteSecondsLeft(20 * 60, now) // heard at home: about 20 minutes
            now += AwaySession.WINDOW_MS + 1
            fails(s)
            assertEquals(AwayLink.Failed(AwayText.STARTING), s.link.value)
            now += 11 * 60_000L
            fails(s)
            assertEquals(AwayLink.Failed(AwayText.NOT_ANSWERING), s.link.value)
        }
    }

    @Test fun aHouseThatNeverSaidItWasStartingStaysCantReach() = runBlocking {
        FakeHouse { }.use { house ->
            val s = AwaySession(Flaky(house), { enrolment(house, "ready") }, "1.6.0", scope)
            s.acquire()
            fails(s)
            assertEquals(AwayLink.Failed(AwayText.UNREACHABLE), s.link.value)
        }
    }

    @Test fun pastTheWindowASilentHouseAsksForTheCheckAtHome() = runBlocking {
        val silences = AtomicInteger()
        FakeHouse(allowed = setOf("nobody")) { }.use { house ->
            var now = 1_000_000L
            val s = AwaySession(
                AwaySessionTest.Loop(house), { enrolment(house, "starting") }, "1.6.0", scope,
                onSilence = { _, _ -> silences.incrementAndGet() }, clock = { now },
            )
            s.acquire()
            fails(s)
            assertEquals("still getting ready: no check yet", 0, silences.get())
            now += AwaySession.WINDOW_MS + 1
            fails(s)
            assertEquals(AwayLink.Failed(AwayText.NOT_ANSWERING), s.link.value)
            assertEquals(1, silences.get())
        }
    }

    @Test fun atHomeAwayOffShowsOffAndReplacesTheStaleLine() = runBlocking {
        FakeHouse { }.use { house ->
            var now = 1_000_000L
            val s = AwaySession(Flaky(house), { enrolment(house, "starting") }, "1.6.0", scope, clock = { now })
            s.acquire()
            fails(s)
            now += AwaySession.WINDOW_MS + 1
            fails(s)
            assertEquals(AwayLink.Failed(AwayText.NOT_ANSWERING), s.link.value)
            val book = Book()
            AwayEnroll.noteHomeStatus(book, s, "https://h", AwayHouseStatus(house = "away_off", enrolled = true, state = null))
            assertEquals(AwayText.AWAY_OFF, book.note)
            assertNull("no longer coming up", book.state)
            assertEquals(AwayLink.Idle, s.link.value)
            assertEquals("Chat from away is turned off on your house.", awayListLine(s.link.value, book.note))
        }
    }

    @Test fun aLaterSuccessfulConnectClearsIt() = runBlocking {
        FakeHouse { c -> while (c.next(3_000) != null) Unit }.use { house ->
            var now = 1_000_000L
            val t = Flaky(house)
            val ready = AtomicInteger()
            val s = AwaySession(t, { enrolment(house, "starting") }, "1.6.0", scope, onReady = { ready.incrementAndGet() }, clock = { now })
            s.acquire()
            fails(s)
            now += AwaySession.WINDOW_MS + 1
            fails(s)
            assertEquals(AwayLink.Failed(AwayText.NOT_ANSWERING), s.link.value)
            t.down = false
            assertTrue(s.connection().isOpen)
            assertEquals(AwayLink.Connected, s.link.value)
            assertEquals(1, ready.get())
        }
    }
}
