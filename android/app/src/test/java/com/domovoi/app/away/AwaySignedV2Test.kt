package com.domovoi.app.away

import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.Base64

/**
 * Signed documents v2 (docs/FRIEND_HOUSES_WIRE.md "Away chat: DAC2"): the
 * enrolment and status documents of a house that speaks DAC2 carry
 * `"pq": 1` and `pq_id_commitment` and are signed under `-v2` contexts.
 * The phone pins "this house speaks DAC2" and the commitment, stickily.
 */
class AwaySignedV2Test {
    private val server = "http://192.168.1.20:6369"
    private val house = SignedHouse().also { it.onion = "a".repeat(56) + ".onion" }
    private val trust = AwayTrust(SignedHouse.DEVICE, house.publicKey)
    private val commit = Base64.getEncoder().encodeToString(ByteArray(32) { it.toByte() })
    private val otherCommit = Base64.getEncoder().encodeToString(ByteArray(32) { (it + 1).toByte() })
    private val challenge = "challenge-1234567890"

    private fun v2(doc: JsonObject, c: String = commit) = JsonObject(doc + ("pq" to JsonPrimitive(1)) + ("pq_id_commitment" to JsonPrimitive(c)))
    private fun baseDoc(kind: String = AwaySigned.STATUS_KIND, proto: Int = 2): JsonObject {
        house.proto = proto
        return house.doc(kind, SignedHouse.DEVICE, "n".repeat(43), "T".repeat(52), challenge)
    }

    private fun verify(signed: JsonElement?, kind: String = AwaySigned.STATUS_KIND) = AwaySigned.verify(signed, kind, house.publicKey, challenge)

    @Test fun aV2DocumentVerifiesAndSaysItsPinAndCommitment() {
        for ((kind, ctx) in listOf(AwaySigned.ENROLL_KIND to AwaySigned.ENROLL_CONTEXT_V2, AwaySigned.STATUS_KIND to AwaySigned.STATUS_CONTEXT_V2)) {
            val v = verify(house.signed(ctx, v2(baseDoc(kind))), kind)
            assertTrue("$v", v is AwaySigned.Verdict.Valid)
            val d = (v as AwaySigned.Verdict.Valid).doc
            assertTrue(d.pq)
            assertEquals(commit, d.pqIdCommitment)
            assertEquals(2, d.proto)
        }
    }

    @Test fun aV1DocumentStillVerifiesAndSaysNoPin() {
        val v = verify(house.signed(AwaySigned.STATUS_CONTEXT, baseDoc(proto = 1)))
        val d = (v as AwaySigned.Verdict.Valid).doc
        assertTrue(!d.pq)
        assertNull(d.pqIdCommitment)
    }

    @Test fun aV2DocumentWithAFieldStrippedIsRefused() {
        val full = v2(baseDoc())
        val signed = house.signed(AwaySigned.STATUS_CONTEXT_V2, full)
        for (drop in listOf(setOf("pq"), setOf("pq_id_commitment"), setOf("pq", "pq_id_commitment"))) {
            val tampered = JsonObject(signed + ("doc" to JsonObject(full - drop)))
            val v = verify(tampered)
            assertTrue("$drop: $v", v is AwaySigned.Verdict.Invalid)
        }
    }

    @Test fun aV2DocumentSignedUnderTheV1ContextIsRefused() {
        val v = verify(house.signed(AwaySigned.STATUS_CONTEXT, v2(baseDoc())))
        assertEquals(AwaySigned.Verdict.Invalid("pq_fields"), v)
    }

    @Test fun aDocumentSignedUnderV2WithoutThePqFieldsIsRefused() {
        val v = verify(house.signed(AwaySigned.STATUS_CONTEXT_V2, baseDoc()))
        assertEquals(AwaySigned.Verdict.Invalid("pq_fields"), v)
    }

    @Test fun aV2DocumentUnderTheOtherKindsContextIsRefused() {
        val v = verify(house.signed(AwaySigned.ENROLL_CONTEXT_V2, v2(baseDoc())), AwaySigned.STATUS_KIND)
        assertTrue("$v", v is AwaySigned.Verdict.Invalid)
    }

    @Test fun aBadCommitmentIsRefused() {
        for (bad in listOf("", "Y29tbWl0", Base64.getEncoder().encodeToString(ByteArray(33)), "not base64!", Base64.getUrlEncoder().withoutPadding().encodeToString(ByteArray(32) { -1 }))) {
            val v = verify(house.signed(AwaySigned.STATUS_CONTEXT_V2, v2(baseDoc(), bad)))
            assertEquals(bad, AwaySigned.Verdict.Invalid("pq_fields"), v)
        }
        // pq must be exactly 1.
        val doc = JsonObject(baseDoc() + ("pq" to JsonPrimitive(2)) + ("pq_id_commitment" to JsonPrimitive(commit)))
        assertEquals(AwaySigned.Verdict.Invalid("pq_fields"), verify(house.signed(AwaySigned.STATUS_CONTEXT_V2, doc)))
    }

    // ── what the phone does with them ──────────────────────────────────

    private class Http(val answer: (String, String, JsonObject?) -> String) : AwayHttp {
        private fun go(m: String, p: String, b: JsonObject?): JsonElement = Json.parseToJsonElement(answer(m, p, b))
        override suspend fun post(path: String, body: JsonObject) = go("POST", path, body)
        override suspend fun get(path: String) = go("GET", path, null)
        override suspend fun delete(path: String) = go("DELETE", path, null)
    }

    private fun enrol(book: AwayEnrollTest.Book, v2Doc: Boolean, c: String = commit, keys: AwayKeyPairs = AwayKeyPairs.generate()): EnrollResult {
        val http = Http { _, _, body ->
            house.proto = if (v2Doc) 2 else 1
            house.enrollAnswer(body!!, SignedHouse.DEVICE) { d ->
                if (v2Doc) house.signed(AwaySigned.ENROLL_CONTEXT_V2, v2(d, c)) else house.signed(AwaySigned.ENROLL_CONTEXT, d)
            }
        }
        return runBlocking { AwayEnroll.enroll(http, book, server, trust, keys, log = {}) }
    }

    @Test fun aV2EnrolmentPinsTheHouseAndItsCommitment() {
        val book = AwayEnrollTest.Book()
        val r = enrol(book, true)
        assertTrue("$r", r is EnrollResult.Ok)
        assertEquals(AwayPin(commit), book.pins[server])
        assertEquals(2, book.map[server]!!.proto)
    }

    @Test fun aV1EnrolmentPinsNothing() {
        val book = AwayEnrollTest.Book()
        assertTrue(enrol(book, false) is EnrollResult.Ok)
        assertNull(book.pins[server])
    }

    @Test fun aFreshEnrolmentAtHomeStartsThePinOver() {
        // A pinned phone enrolling again: a v1 document is a fresh start (the pin goes) ...
        val book = AwayEnrollTest.Book().also { it.pins[server] = AwayPin(commit) }
        assertTrue(enrol(book, false) is EnrollResult.Ok)
        assertNull(book.pins[server])
    }

    @Test fun aReenrolmentWithANewCommitmentIsAccepted() {
        // ... and an admin's new commitment is accepted and pinned.
        val book = AwayEnrollTest.Book().also { it.pins[server] = AwayPin(commit) }
        assertTrue(enrol(book, true, otherCommit) is EnrollResult.Ok)
        assertEquals(AwayPin(otherCommit), book.pins[server])
    }

    @Test fun theEnrolmentCheckItselfStillRefusesADowngradeOrAChangeWhenGivenAPin() {
        val keys = AwayKeyPairs.generate()
        val answer = JsonObject(Json.parseToJsonElement(house.also { it.proto = 1 }.enrollAnswer(
            JsonObject(mapOf("noise_pub" to JsonPrimitive(keys.noisePub), "tor_auth_pub" to JsonPrimitive(keys.torAuthPub), "challenge" to JsonPrimitive(challenge))),
            SignedHouse.DEVICE,
        )).let { it as JsonObject })
        val r = AwayEnroll.checkEnrolment(answer, keys, trust, challenge, System.currentTimeMillis() / 1000, {}, kept = AwayPin(commit))
        assertEquals("pq_downgrade", r.unsafe!!.code)
        assertTrue(r.unsafe!!.houseNeedsUpdate)
    }

    @Test fun chatOffThenOnResetsThePin() {
        val book = AwayEnrollTest.Book()
        assertTrue(enrol(book, true) is EnrollResult.Ok)
        assertEquals(AwayPin(commit), book.pins[server])
        runBlocking { AwayEnroll.unenroll(Http { _, _, _ -> """{"ok":true}""" }, book, server) }
        assertNull("a wipe resets the pin", book.pins[server])
        assertTrue(enrol(book, true, otherCommit) is EnrollResult.Ok)
        assertEquals(AwayPin(otherCommit), book.pins[server])
    }

    private fun statusAnswer(keys: AwayKeyPairs, c: String, v2Doc: Boolean, commitment: String = commit, proto: Int = if (v2Doc) 2 else 1): String {
        house.proto = proto
        val d = house.doc(AwaySigned.STATUS_KIND, SignedHouse.DEVICE, keys.noisePub, keys.torAuthPub, c)
        val signed = if (v2Doc) house.signed(AwaySigned.STATUS_CONTEXT_V2, v2(d, commitment)) else house.signed(AwaySigned.STATUS_CONTEXT, d)
        return JsonObject(
            mapOf("house" to JsonPrimitive("on"), "enrolled" to JsonPrimitive(true), "state" to JsonPrimitive("ready"),
                "seconds_left" to JsonNull, "signed" to signed),
        ).toString()
    }

    private fun home(book: AwayEnrollTest.Book, keys: AwayKeyPairs, v2Doc: Boolean, commitment: String = commit, version: String? = null, pending: Boolean = false): HomeCheck {
        val http = Http { m, p, _ ->
            if (m == "GET") statusAnswer(keys, p.substringAfter("?challenge="), v2Doc, commitment) else """{"ok":true}"""
        }
        return runBlocking { AwayEnroll.checkAtHome(http, book, server, trust, log = {}, houseVersion = version, versionPending = pending) }
    }

    @Test fun aV2StatusTeachesThePinAndAHouseUpgradeDoesNotWipeTheKeys() {
        // Enrolled before the house upgraded (proto 1, no pin).
        val book = AwayEnrollTest.Book()
        val keys = AwayKeyPairs.generate()
        assertTrue(enrol(book, false, keys = keys) is EnrollResult.Ok)
        val kept = book.map[server]
        val r = home(book, keys, v2Doc = true)
        assertTrue("$r", r is HomeCheck.Fine)
        assertEquals(AwayPin(commit), book.pins[server])
        assertEquals("the keys stay", kept, book.map[server])
    }

    @Test fun aPinnedHouseThatStatusesV1NeedsUpdatingAndNothingChanges() {
        val book = AwayEnrollTest.Book()
        val keys = AwayKeyPairs.generate()
        assertTrue(enrol(book, true, keys = keys) is EnrollResult.Ok)
        val kept = book.map[server]
        assertEquals(HomeCheck.PinBroken, home(book, keys, v2Doc = false))
        assertEquals(kept, book.map[server])
        assertEquals(AwayPin(commit), book.pins[server])
    }

    @Test fun aChangedCommitmentInTheStatusBreaksThePin() {
        val book = AwayEnrollTest.Book()
        val keys = AwayKeyPairs.generate()
        assertTrue(enrol(book, true, keys = keys) is EnrollResult.Ok)
        val r = home(book, keys, v2Doc = true, commitment = otherCommit)
        assertEquals(HomeCheck.PinBroken, r)
        assertEquals(AwayPin(commit), book.pins[server])
        assertEquals(AwayPqState.PinBroken, book.pq[server])
    }

    @Test fun pairingAgainAtHomeResetsThePin() {
        // What Prefs.forgetAway does: the pin goes with the keys.
        val book = AwayEnrollTest.Book()
        assertTrue(enrol(book, true) is EnrollResult.Ok)
        book.wipe(server); book.pins.remove(server)
        assertTrue(enrol(book, false) is EnrollResult.Ok)
        assertNull(book.pins[server])
    }

    @Test fun theFinalLinesAreKnownAndNoneSaysQuantum() {
        for (line in listOf(AwayText.FUTURE_PROOF_LINE, AwayText.FUTURE_PROOF_NEEDS_UPDATE_LINE, AwayText.FUTURE_PROOF_LOST_LINE, AwayText.FUTURE_PROOF_SELF_CHECK_LINE)) {
            assertFalse(line.contains("quantum", ignoreCase = true))
            assertFalse(line.contains("PLACEHOLDER"))
        }
        assertEquals(1, JsonPrimitive(1).jsonPrimitive.content.toInt())
    }

    // ── capabilities arriving late (the home check runs before they load) ──

    @Test fun aPinnedPhoneWaitsForTheVersionBeforeChoosingALine() {
        val book = AwayEnrollTest.Book()
        val keys = AwayKeyPairs.generate()
        assertTrue(enrol(book, true, keys = keys) is EnrollResult.Ok)
        // First pass: capabilities not loaded. No "used to have" line, nothing written.
        assertEquals(HomeCheck.NotChecked(AwayEnroll.VERSION_PENDING), home(book, keys, v2Doc = false, pending = true))
        assertNull("no pq state yet", book.pq[server])
        assertEquals(AwayPin(commit), book.pins[server])
        // They land (a 1.6.0 house): the self-check wording, never the plain line.
        assertEquals(HomeCheck.PinBroken, home(book, keys, v2Doc = false, version = "1.6.0"))
        assertEquals(AwayPqState.PinBrokenSelfCheck, book.pq[server])
    }

    @Test fun aNeverPinnedPhoneIsNotFineUntilTheVersionIsKnown() {
        val book = AwayEnrollTest.Book()
        val keys = AwayKeyPairs.generate()
        assertTrue(enrol(book, false, keys = keys) is EnrollResult.Ok)
        assertEquals(HomeCheck.NotChecked(AwayEnroll.VERSION_PENDING), home(book, keys, v2Doc = false, pending = true))
        assertNull(book.pq[server])
        assertTrue(home(book, keys, v2Doc = false, version = "1.6.0") is HomeCheck.Fine)
        assertEquals(AwayPqState.SelfCheckFailed, book.pq[server])
    }

    @Test fun aPendingVersionNeverHoldsBackWhatDoesNotDependOnIt() {
        val book = AwayEnrollTest.Book()
        val keys = AwayKeyPairs.generate()
        assertTrue(enrol(book, true, keys = keys) is EnrollResult.Ok)
        // A verified v2 document is fine whatever the version.
        assertTrue(home(book, keys, v2Doc = true, pending = true) is HomeCheck.Fine)
        // A changed commitment breaks the pin whatever the version.
        assertEquals(HomeCheck.PinBroken, home(book, keys, v2Doc = true, commitment = otherCommit, pending = true))
    }

    @Test fun turningChatOffClearsTheCardsPqStateWithTheEnrolment() {
        val book = AwayEnrollTest.Book()
        val keys = AwayKeyPairs.generate()
        assertTrue(enrol(book, true, keys = keys) is EnrollResult.Ok)
        book.pq[server] = AwayPqState.PinBroken
        val http = Http { _, _, _ -> """{"ok":true}""" }
        runBlocking { AwayEnroll.unenroll(http, book, server) }
        assertNull(book.map[server])
        assertNull(book.pq[server])
        assertNull(book.pins[server])
    }

    // ── the self-check line: a 1.6.0+ house that still signs v1 ─────────

    private val selfCheck = "Your house couldn't turn on future-proof chat \u2014 restarting it usually fixes this"

    @Test fun theSelfCheckLineIsTheOwnersExactText() {
        assertEquals(selfCheck, AwayText.FUTURE_PROOF_SELF_CHECK_LINE)
    }

    @Test fun anUnpinnedPhoneAnd160HouseThatSignsV1ShowsTheSelfCheckLineInsteadOfLine2() {
        val book = AwayEnrollTest.Book()
        val keys = AwayKeyPairs.generate()
        assertTrue(enrol(book, false, keys = keys) is EnrollResult.Ok)
        assertTrue(home(book, keys, v2Doc = false, version = "1.6.0") is HomeCheck.Fine)
        assertNull(book.pins[server])
        assertEquals(AwayPqState.SelfCheckFailed, book.pq[server])
        assertEquals(selfCheck, AwayText.pqLine(false, book.pq[server]))
        // A DAC1 connection meanwhile does not bring line 2 back.
        assertEquals(AwayPqState.SelfCheckFailed, AwayPqState.afterConnection(book.pq[server], hybrid = false))
    }

    @Test fun lineTwoStaysForHousesBelow160AndForUnknownVersions() {
        for (v in listOf("1.5.1", "1.5.9-rc1", null, "", "garbage")) {
            val book = AwayEnrollTest.Book()
            val keys = AwayKeyPairs.generate()
            assertTrue(enrol(book, false, keys = keys) is EnrollResult.Ok)
            assertTrue(home(book, keys, v2Doc = false, version = v) is HomeCheck.Fine)
            assertNull("$v", book.pq[server])
            // Their DAC1 connection says line 2, as before.
            val after = AwayPqState.afterConnection(book.pq[server], hybrid = false)
            assertEquals(AwayText.FUTURE_PROOF_NEEDS_UPDATE_LINE, AwayText.pqLine(false, after))
        }
    }

    @Test fun aPinnedHouseBrokenByASignedV1DocumentFrom160ShowsTheSelfCheckLine() {
        val book = AwayEnrollTest.Book()
        val keys = AwayKeyPairs.generate()
        assertTrue(enrol(book, true, keys = keys) is EnrollResult.Ok)
        assertEquals(HomeCheck.PinBroken, home(book, keys, v2Doc = false, version = "1.6.0"))
        assertEquals(AwayPqState.PinBrokenSelfCheck, book.pq[server])
        assertEquals(selfCheck, AwayText.pqLine(true, book.pq[server]))
        assertEquals("the pin stays", AwayPin(commit), book.pins[server])
        // An away-only close after that keeps the better-known cause.
        assertEquals(AwayPqState.PinBrokenSelfCheck, AwayPqState.afterAwayClose(book.pq[server]))
    }

    @Test fun aPinnedHouseBrokenBySomethingElseKeepsLine3() {
        val lost = AwayText.FUTURE_PROOF_LOST_LINE
        // Seen only away: DAC2 closed before message 2.
        assertEquals(AwayPqState.PinBroken, AwayPqState.afterAwayClose(null))
        assertEquals(AwayPqState.PinBroken, AwayPqState.afterAwayClose(AwayPqState.Dac2))
        assertEquals(lost, AwayText.pqLine(true, AwayPqState.afterAwayClose(AwayPqState.Dac2)))
        // A signed v1 document from a house below 1.6.0 or of unknown version.
        for (v in listOf("1.5.1", null)) {
            val book = AwayEnrollTest.Book()
            val keys = AwayKeyPairs.generate()
            assertTrue(enrol(book, true, keys = keys) is EnrollResult.Ok)
            assertEquals(HomeCheck.PinBroken, home(book, keys, v2Doc = false, version = v))
            assertEquals(AwayPqState.PinBroken, book.pq[server])
            assertEquals(lost, AwayText.pqLine(true, book.pq[server]))
        }
        // A changed commitment, even from a 1.6.0 house.
        val book = AwayEnrollTest.Book()
        val keys = AwayKeyPairs.generate()
        assertTrue(enrol(book, true, keys = keys) is EnrollResult.Ok)
        assertEquals(HomeCheck.PinBroken, home(book, keys, v2Doc = true, commitment = otherCommit, version = "1.6.0"))
        assertEquals(AwayPqState.PinBroken, book.pq[server])
        assertEquals(lost, AwayText.pqLine(true, book.pq[server]))
    }

    @Test fun aV2DocumentAtHomeOrADac2ConnectionClearsTheSelfCheckStates() {
        for (start in listOf(AwayPqState.SelfCheckFailed, AwayPqState.PinBrokenSelfCheck)) {
            val book = AwayEnrollTest.Book()
            val keys = AwayKeyPairs.generate()
            assertTrue(enrol(book, false, keys = keys) is EnrollResult.Ok)
            book.pq[server] = start
            assertTrue(home(book, keys, v2Doc = true, version = "1.6.0") is HomeCheck.Fine)
            assertNull("$start", book.pq[server])
            assertEquals(AwayPqState.Dac2, AwayPqState.afterConnection(start, hybrid = true))
        }
    }

    @Test fun theHouseVersionCompareIsNumericAndIgnoresSuffixes() {
        fun ge(v: String?) = HouseVersion.atLeast(v, 1, 6, 0)
        assertTrue(ge("1.6.0"))
        assertTrue(ge("1.6.0-rc1"))
        assertTrue(ge("1.10.0"))
        assertTrue(ge("2.0.0"))
        assertTrue(ge("1.6.0+build5"))
        assertFalse(ge("1.5.1"))
        assertFalse(ge("1.5.99-rc1"))
        assertFalse(ge("0.9.9"))
        assertFalse(ge(null))
        assertFalse(ge(""))
        assertFalse(ge("unknown"))
    }
}
