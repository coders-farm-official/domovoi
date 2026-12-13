package com.domovoi.app.away

import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * R8-ANDROID-FIXES-3: an UNSIGNED `enrolled: false` (anyone who can alter
 * answers on the home network can send one) never wipes away chat's keys or
 * the pin: it is a soft "may not be set up" note. Only a SIGNED answer (the
 * house signing keys that aren't this phone's) or the person's own action wipes.
 */
class AwayUnsignedLapseTest {
    private val server = "http://192.168.1.20:6369"
    private val house = SignedHouse()
    private val trust = AwayTrust(SignedHouse.DEVICE, house.publicKey)

    /** A pair of fakes the real [Prefs] stands in for: forgetting wipes the keys and the pin. */
    private class Prefs(val book: AwayEnrollTest.Book) : AwayRecheckBook {
        val notes = mutableMapOf<String, String?>()
        val rechecks = mutableMapOf<String, Boolean>()
        var forgets = 0
        override fun setAwayRecheck(server: String, on: Boolean) { rechecks[server] = on }
        override fun setAwayNote(server: String, line: String?) { notes[server] = line }
        override fun forgetAway(url: String) { forgets++; book.wipe(url); book.clearAwayPin(url); book.setAwayPqState(url, null) }
    }

    private fun enrolled(): Pair<Prefs, AwayKeyPairs> {
        val book = AwayEnrollTest.Book()
        val keys = AwayKeyPairs.generate()
        val http = AwayEnrollTest.Http { _, _, b -> 200 to house.enrollAnswer(b!!, SignedHouse.DEVICE) }
        val r = runBlocking { AwayEnroll.enroll(http, book, server, trust, keys, log = {}) }
        assertTrue("$r", r is EnrollResult.Ok)
        book.pins[server] = AwayPin("commit-1")
        book.pq[server] = AwayPqState.Dac2
        return Prefs(book) to keys
    }

    private val unsignedNotEnrolled = AwayHouseStatus(house = "on", enrolled = false, state = null)

    @Test fun anUnsignedNotEnrolledKeepsTheKeysAndThePinAndSaysItSoftly() {
        val (prefs, _) = enrolled()
        AwayEnroll.applyRecheck(prefs, server, unsignedNotEnrolled, holdsKeys = prefs.book.awayEnrolmentFor(server) != null)
        assertEquals("never a wipe", 0, prefs.forgets)
        assertNotNull("keys kept", prefs.book.awayEnrolmentFor(server))
        assertEquals("pin kept", AwayPin("commit-1"), prefs.book.awayPinFor(server))
        assertEquals("DAC2 line kept", AwayPqState.Dac2, prefs.book.awayPqStateFor(server))
        assertEquals(AwayText.MAY_NOT_BE_SET_UP, prefs.notes[server])
        assertEquals("the re-check is done", false, prefs.rechecks[server])
    }

    @Test fun aHouseThatSaysItIsEnrolledClearsTheSoftNote() {
        val (prefs, _) = enrolled()
        AwayEnroll.applyRecheck(prefs, server, AwayHouseStatus("on", true, "ready"), holdsKeys = true)
        assertNull(prefs.notes[server])
        assertEquals(0, prefs.forgets)
    }

    @Test fun aSignedAnswerForKeysThatArentOursStillWipesAndEnrolsAgain() {
        val (prefs, _) = enrolled()
        prefs.book.clearAwayPin(server) // an unpinned house: the signed v1 document is no downgrade
        val before = prefs.book.awayEnrolmentFor(server)
        val impostor = AwayKeyPairs.generate()
        val http = AwayEnrollTest.Http { m, p, b ->
            when (m) {
                "GET" -> 200 to house.statusAnswer(SignedHouse.DEVICE, impostor.noisePub, impostor.torAuthPub, p.substringAfter("?challenge="))
                "DELETE" -> 200 to """{"ok":true}"""
                else -> 200 to house.enrollAnswer(b!!, SignedHouse.DEVICE)
            }
        }
        val r = runBlocking { AwayEnroll.checkAtHome(http, prefs.book, server, trust, log = {}) }
        assertTrue("$r", r is HomeCheck.SetUpAgain)
        assertTrue("the old keys were wiped (wipe counted)", prefs.book.awayWipes > 0)
        assertFalse("and replaced", before == prefs.book.awayEnrolmentFor(server))
    }

    @Test fun anUnsignedNotEnrolledAnswerAtTheHomeCheckWipesNothing() {
        val (prefs, _) = enrolled()
        val http = AwayEnrollTest.Http { _, _, _ ->
            200 to """{"house":"on","enrolled":false,"state":null}"""
        }
        val r = runBlocking { AwayEnroll.checkAtHome(http, prefs.book, server, trust, log = {}) }
        assertTrue("$r", r is HomeCheck.Fine)
        assertEquals(0L, prefs.book.awayWipes)
        assertNotNull(prefs.book.awayEnrolmentFor(server))
        assertEquals(AwayPin("commit-1"), prefs.book.awayPinFor(server))
    }

    @Test fun theMessageMatchesTheIPhonesWording() {
        assertEquals(
            "Away chat may not be set up for this phone any more. Check it at home: set it up again, or turn it off.",
            AwayText.MAY_NOT_BE_SET_UP,
        )
    }
}
