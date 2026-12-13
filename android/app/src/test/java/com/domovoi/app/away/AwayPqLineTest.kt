package com.domovoi.app.away

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.util.Base64

/**
 * The owner's final DAC2 wording on the phone's away chat card: exactly one
 * of three lines by state, never "future-proof" for a DAC1 connection, no
 * "quantum" in anything shown, and no pill in the chat header.
 */
class AwayPqLineTest {
    private val main = File("src/main").takeIf { it.isDirectory } ?: File("app/src/main")

    @Test fun eachStatePicksItsLineExactly() {
        assertEquals("Chat from away is future-proof.", AwayText.pqLine(true, AwayPqState.Dac2))
        assertEquals(
            "Your house needs a Domovoi update for future-proof chat from away. Chat still works and is still encrypted.",
            AwayText.pqLine(false, AwayPqState.Dac1),
        )
        val lost = "Your house used to have future-proof protection and now doesn't. Connect on your home Wi-Fi to check it."
        assertEquals(lost, AwayText.pqLine(true, AwayPqState.PinBroken))
        assertEquals(lost, AwayText.pqLine(false, AwayPqState.PinBroken))
        assertNull(AwayText.pqLine(false, null))
        assertNull(AwayText.pqLine(true, null))
    }

    @Test fun futureProofIsNeverSaidForADac1Connection() {
        for (pinned in listOf(true, false)) {
            val line = AwayText.pqLine(pinned, AwayPqState.Dac1)
            assertFalse(line?.startsWith("Chat from away is future-proof") == true)
        }
        assertNull(AwayText.pqLine(true, AwayPqState.Dac1))
        assertNull(AwayText.pqLine(false, AwayPqState.Dac2))
    }

    @Test fun noVisibleStringSaysQuantum() {
        assertTrue(main.isDirectory)
        // Visible strings: every string literal outside comments, in code, and every resource.
        val hits = mutableListOf<String>()
        main.walkTopDown().filter { it.isFile && it.extension in setOf("kt", "xml") }.forEach { f ->
            f.readLines().forEachIndexed { i, raw ->
                val line = raw.trim()
                if (line.startsWith("//") || line.startsWith("*") || line.startsWith("/*")) return@forEachIndexed
                val code = line.substringBefore(" // ")
                val visible = if (f.extension == "xml") code else Regex("\"[^\"]*\"").findAll(code).joinToString(" ") { it.value }
                if (visible.contains("quantum", ignoreCase = true)) hits += "${f.name}:${i + 1}"
            }
        }
        assertTrue("quantum in a visible string: $hits", hits.isEmpty())
        val lines = listOf(AwayText.FUTURE_PROOF_LINE, AwayText.FUTURE_PROOF_NEEDS_UPDATE_LINE, AwayText.FUTURE_PROOF_LOST_LINE, AwayText.FUTURE_PROOF_SELF_CHECK_LINE)
        for (l in lines) assertFalse(l.contains("quantum", ignoreCase = true))
        assertTrue(lines.none { it.contains("PLACEHOLDER") })
    }

    @Test fun theChatHeaderPillIsGone() {
        val place = File(main, "java/com/domovoi/app/ui/screens/chat/AwayChatPlace.kt").readText()
        assertFalse(place.contains("quantumLabel"))
        assertFalse(place.contains("session.hybrid"))
        assertFalse(place.contains("future-proof", ignoreCase = true))
        assertTrue(place.contains("Pill(AWAY_MARKER, Tone.Brand)"))
        assertFalse(place.contains("Tone.Ok) }"))
    }

    @Test fun theCardShowsTheLineFromTheCardOnly() {
        val card = File(main, "java/com/domovoi/app/ui/screens/settings/AwayChatCard.kt").readText()
        assertTrue(card.contains("AwayText.pqLine(key in pins, pqState)"))
        // Calls from away keep their own mark.
        assertEquals("Future-proof", com.domovoi.app.calls.futureProofLabel(
            com.domovoi.app.calls.AwayCallEvent.Connected(true),
        ))
    }

    // The session records how a connection went, and a pinned house that
    // closes before message 2 breaks the pin.

    private val phone = Curve25519.newPrivate()
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private fun enrolment(house: FakeHouse) = AwayEnrolment(
        torPrivate = Base64.getEncoder().encodeToString(Curve25519.newPrivate()),
        noisePrivate = Base64.getEncoder().encodeToString(phone),
        onion = "b".repeat(56) + ".onion", port = 80,
        houseNoisePub = AwayKeys.b64url(house.housePublic), proto = 1,
    )

    @Test fun aDac1ConnectionIsRecordedAsDac1() = runBlocking {
        FakeHouse { c -> while (c.next(3_000) != null) Unit }.use { house ->
            val seen = mutableListOf<Boolean>()
            val s = AwaySession(
                AwaySessionTest.Loop(house), { enrolment(house) }, "1.6.0", scope,
                opener = { _, _, _ -> AwayConnection.open(house.stream(), phone, house.housePublic, "1.6.0", timeoutMs = 5_000) },
                onConnected = { _, hybrid -> seen += hybrid },
            )
            s.acquire()
            s.connection()
            assertEquals(listOf(false), seen)
            s.stopNow().join()
        }
    }

    @Test fun aPinnedHouseThatClosesBeforeMessage2DoesNotBreakThePin() = runBlocking {
        FakeHouse { c -> while (c.next(3_000) != null) Unit }.use { house ->
            val events = mutableListOf<String>()
            val s = AwaySession(
                AwaySessionTest.Loop(house), { enrolment(house) }, "1.6.0", scope,
                opener = { _, _, _ -> throw Dac2Closed("closed") },
                pinned = { true },
                onHybrid = { events += "pin" },
                onConnected = { _, _ -> events += "state" },
            )
            s.acquire()
            runCatching { s.connection() }
            assertEquals(emptyList<String>(), events)
            assertEquals(AwayLink.Failed(AwayText.UNREACHABLE), s.link.value)
            s.stopNow().join()
        }
    }
}
