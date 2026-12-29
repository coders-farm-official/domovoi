package com.domovoi.app.away

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import java.io.IOException
import java.util.Base64
import java.util.concurrent.atomic.AtomicInteger

/**
 * An automatic try (the outbox's timer retry, a wake-up, the re-check's
 * light read, a stream catch-up) must not flip a failure line that is shown
 * to "Connecting…" and back: the line stays until the house answers
 * (Connected) or the try fails (the worse line is kept).
 */
class AwayQuietTryTest {
    private val phone = Curve25519.newPrivate()
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)

    private class Flaky(private val house: FakeHouse) : AwayTransport {
        @Volatile var down = true
        override suspend fun open(e: AwayEnrolment): AwayStream {
            if (down) throw IOException("down")
            return house.stream()
        }
        override fun stop() {}
    }

    private fun enrolment(house: FakeHouse, state: String? = null, stateAt: Long? = null) = AwayEnrolment(
        torPrivate = Base64.getEncoder().encodeToString(Curve25519.newPrivate()),
        noisePrivate = Base64.getEncoder().encodeToString(phone),
        onion = "a".repeat(56) + ".onion", port = 80,
        houseNoisePub = AwayKeys.b64url(house.housePublic), proto = 1, state = state, stateAt = stateAt,
    )

    /** Every value the link takes, in order (the collector runs inline). */
    private fun record(s: AwaySession): MutableList<AwayLink> {
        val seen = mutableListOf<AwayLink>()
        CoroutineScope(Dispatchers.Unconfined).launch { s.link.collect { seen.add(it) } }
        return seen
    }

    private suspend fun fails(s: AwaySession) {
        try { s.connection(); fail("connected") } catch (e: AwayDropped) { }
    }

    @Test(timeout = 30_000) fun aShownCantReachLineIsNeverFlippedToConnectingByAutomaticTries() = runBlocking {
        FakeHouse { }.use { house ->
            val t = Flaky(house)
            val s = AwaySession(t, { enrolment(house) }, "1.5.0", scope)
            s.acquire()
            fails(s) // the first open: Connecting is fine, then the failure shows
            assertEquals(AwayLink.Failed(AwayText.UNREACHABLE), s.link.value)
            val seen = record(s)
            repeat(3) { fails(s) }          // the outbox's timer retries / wake-ups
            assertFalse("a light check", s.lightCheck())
            fails(s)                        // a stream catch-up
            assertTrue("never Connecting: $seen", seen.none { it is AwayLink.Connecting })
            assertEquals(setOf<AwayLink>(AwayLink.Failed(AwayText.UNREACHABLE)), seen.toSet())
        }
    }

    @Test(timeout = 30_000) fun turnedOffIsNeitherFlippedNorSoftenedByAFailedTry() = runBlocking {
        val first = AtomicInteger()
        FakeHouse { c ->
            if (first.getAndIncrement() == 0) {
                c.next()
                c.send(AwayWire.HOUSE_BYE, 0, """{"code":"away_off"}""")
                Thread.sleep(300)
            }
        }.use { house ->
            val t = Flaky(house).also { it.down = false }
            val s = AwaySession(t, { enrolment(house) }, "1.5.0", scope)
            s.acquire()
            try { s.client.list() } catch (e: AwayDropped) { }
            delay(150)
            assertEquals(AwayLink.Failed(AwayText.AWAY_OFF), s.link.value)
            t.down = true
            val seen = record(s)
            repeat(3) { fails(s) }
            assertFalse(s.lightCheck())
            assertEquals("only the turned-off line, the whole time: $seen", setOf<AwayLink>(AwayLink.Failed(AwayText.AWAY_OFF)), seen.toSet())
        }
    }

    @Test(timeout = 30_000) fun theHouseAnsweringTakesTheFailureLineToConnectedWithoutConnecting() = runBlocking {
        FakeHouse { c ->
            while (true) {
                val m = c.next(3_000) ?: break
                c.send(AwayWire.RESP, m.req, """{"threads":[],"next":null}""")
            }
        }.use { house ->
            val t = Flaky(house)
            val s = AwaySession(t, { enrolment(house) }, "1.5.0", scope)
            s.acquire()
            fails(s)
            val seen = record(s)
            t.down = false
            assertTrue(s.lightCheck())
            assertTrue("never Connecting: $seen", seen.none { it is AwayLink.Connecting })
            assertEquals(AwayLink.Connected, s.link.value)
        }
    }

    @Test(timeout = 30_000) fun aFirstOpenWithNothingShownStillSaysConnecting() = runBlocking {
        FakeHouse { }.use { house ->
            val s = AwaySession(Flaky(house), { enrolment(house) }, "1.5.0", scope)
            s.acquire()
            val seen = record(s)
            fails(s)
            assertTrue(seen.any { it == AwayLink.Connecting(false) })
        }
    }

    @Test(timeout = 30_000) fun insideTheGettingReadyWindowAFirstOpenStillSaysGettingReady() = runBlocking {
        val t0 = 1_000_000L
        FakeHouse { }.use { house ->
            val s = AwaySession(Flaky(house), { enrolment(house, "starting", t0) }, "1.5.0", scope, clock = { t0 + 1_000 })
            s.acquire()
            val seen = record(s)
            fails(s)
            assertTrue("$seen", seen.any { it == AwayLink.Connecting(true) })
            assertEquals(AwayLink.Failed(AwayText.STARTING), s.link.value)
        }
    }

    // The line the saved note shows when the session has been reset (the chat
    // closed for over 20 s): the list shows the note while the link is idle.
    private fun shown(link: AwayLink, note: String?) = com.domovoi.app.ui.screens.chat.awayListLine(link, note)

    @Test(timeout = 30_000) fun aTurnedOffNoteIsTheLineShownThroughAFailedAutomaticCheck() = runBlocking {
        FakeHouse { }.use { house ->
            val note = AwayText.AWAY_OFF
            val s = AwaySession(Flaky(house), { enrolment(house) }, "1.5.0", scope, savedLine = { note })
            s.acquire()
            assertEquals("reset session: nothing held, the note shows", note, shown(s.link.value, note))
            val seen = record(s)
            assertFalse(s.lightCheck())
            fails(s)
            val texts = seen.map { shown(it, note) }.toSet()
            assertEquals("turned off the whole time: $seen", setOf(note), texts)
            assertEquals(note, shown(s.link.value, note))
        }
    }

    @Test(timeout = 30_000) fun anAnsweringHouseClearsTheLinkAndTheNoteThroughNoteHouseAnswered() = runBlocking {
        FakeHouse { c ->
            while (true) {
                val m = c.next(3_000) ?: break
                c.send(AwayWire.RESP, m.req, """{"threads":[],"next":null}""")
            }
        }.use { house ->
            var note: String? = AwayText.AWAY_OFF
            val book = object : AwayStateBook {
                override fun setAwayState(server: String, state: String?, at: Long?) {}
                override fun setAwayNote(server: String, line: String?) { note = line }
                override fun awayNoteFor(server: String): String? = note
            }
            val t = Flaky(house).also { it.down = false }
            val s = AwaySession(
                t, { enrolment(house) }, "1.5.0", scope, savedLine = { note },
                onAnswered = { AwayEnroll.noteHouseAnswered(book, null, it) },
            )
            s.acquire()
            val seen = record(s)
            assertTrue(s.lightCheck())
            assertTrue("never Connecting: $seen", seen.none { it is AwayLink.Connecting })
            assertEquals(AwayLink.Connected, s.link.value)
            assertEquals(null, note)
            assertEquals(null, shown(s.link.value, note))
        }
    }

    @Test(timeout = 30_000) fun aRefusalSayingAwayOffIsTheSameAsItsByeAndLeavesTheOutbox() = runBlocking {
        FakeHouse { c ->
            while (true) {
                val m = c.next(3_000) ?: break
                c.send(AwayWire.ERR, m.req, """{"code":"away_off","detail":"off"}""")
            }
        }.use { house ->
            val t = Flaky(house).also { it.down = false }
            val silences = mutableListOf<Pair<String, String?>>()
            val s = AwaySession(t, { enrolment(house) }, "1.5.0", scope, onSilence = { server, code -> silences += server to code })
            s.acquire()
            assertFalse(s.lightCheck())
            assertEquals(1, silences.count { it.second == "away_off" })
        }
    }
}
