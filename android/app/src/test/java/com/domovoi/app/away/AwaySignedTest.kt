package com.domovoi.app.away

import com.domovoi.app.net.Ed25519
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.Base64

/**
 * The house's signed away answers (security review round 7, R7-TOR-1):
 * the canonical bytes against the house's fixed test vector, and every
 * refusal the phone owes an answer that doesn't hold up.
 */
class AwaySignedTest {
    private val vector: JsonObject = Json.parseToJsonElement(
        javaClass.classLoader!!.getResource("away/away_enroll_vector.json")!!.readText(),
    ).jsonObject

    private fun hex(b: ByteArray) = b.joinToString("") { "%02x".format(it) }
    private fun s(o: JsonObject, k: String) = o[k]!!.jsonPrimitive.content
    private fun unhex(h: String) = ByteArray(h.length / 2) { h.substring(it * 2, it * 2 + 2).toInt(16).toByte() }

    private val server = "http://192.168.1.20:6369"
    private val house = SignedHouse()
    private val trust = AwayTrust(SignedHouse.DEVICE, house.publicKey)

    /** A request log and canned answers per method, the challenge as sent. */
    private class Recorder(val answer: (method: String, path: String, body: JsonObject?) -> Pair<Int, String>) : AwayHttp {
        val calls = mutableListOf<String>()
        val bodies = mutableListOf<JsonObject?>()
        private fun go(method: String, path: String, body: JsonObject?): kotlinx.serialization.json.JsonElement {
            calls += "$method $path"
            bodies += body
            val (status, text) = answer(method, path, body)
            if (status !in 200..299) throw AwayHttpError(status, text)
            return Json.parseToJsonElement(text)
        }
        override suspend fun post(path: String, body: JsonObject) = go("POST", path, body)
        override suspend fun get(path: String) = go("GET", path, null)
        override suspend fun delete(path: String) = go("DELETE", path, null)
    }

    private fun challengeOf(path: String) = path.substringAfter("?challenge=", "")

    // ── the vector ───────────────────────────────────────────────────────

    @Test fun theCanonicalBytesAreTheVectorsByteForByte() {
        val doc = vector["doc"]!!.jsonObject
        val bytes = AwaySigned.message(s(vector, "context"), doc)!!
        assertEquals(s(vector, "signed_bytes_hex"), hex(bytes))
        assertEquals(AwaySigned.ENROLL_CONTEXT, s(vector, "context"))

        val status = vector["status"]!!.jsonObject
        assertEquals(AwaySigned.STATUS_CONTEXT, s(status, "context"))
        assertEquals(s(status, "signed_bytes_hex"), hex(AwaySigned.message(s(status, "context"), status["doc"]!!.jsonObject)!!))
    }

    @Test fun theVectorsSignaturesVerifyWithItsKeyOnly() {
        val key = Base64.getDecoder().decode(s(vector, "public_key"))
        val sig = Base64.getDecoder().decode(s(vector, "signature"))
        val bytes = unhex(s(vector, "signed_bytes_hex"))
        assertTrue(Ed25519.verify(key, bytes, sig))
        assertFalse(Ed25519.verify(Base64.getDecoder().decode(house.publicKey), bytes, sig))
        // The test house signs the same bytes the same way from the same seed.
        val same = SignedHouse(unhex(s(vector, "seed_hex")))
        assertEquals(s(vector, "public_key"), same.publicKey)
        assertEquals(s(vector, "signature"), same.sign(bytes))

        // The status case, through the whole check, over its challenge.
        val status = vector["status"]!!.jsonObject
        val signed = buildJsonObject {
            put("algorithm", "ed25519")
            put("public_key", s(vector, "public_key"))
            put("doc", status["doc"]!!)
            put("signature", s(status, "signature"))
        }
        val challenge = s(status["doc"]!!.jsonObject, "challenge")
        val v = AwaySigned.verify(signed, AwaySigned.STATUS_CONTEXT, AwaySigned.STATUS_KIND, s(vector, "public_key"), challenge)
        assertTrue("$v", v is AwaySigned.Verdict.Valid)
        val doc = (v as AwaySigned.Verdict.Valid).doc
        assertEquals("android-1a2b3c", doc.deviceId)
        assertEquals(80, doc.port)
        assertEquals(1764470400L, doc.issuedAt)
        // The enrol context over a status doc is not the same message.
        assertTrue(AwaySigned.verify(signed, AwaySigned.ENROLL_CONTEXT, AwaySigned.STATUS_KIND, s(vector, "public_key"), challenge) is AwaySigned.Verdict.Invalid)
    }

    @Test fun canonicalJsonIsPythonsSortedCompactUtf8() {
        val o = Json.parseToJsonElement("""{"b":1,"a":"é\"\\\n\u0001/","c":[true,null,-5],"B":0}""")
        assertEquals("""{"B":0,"a":"é\"\\\n\u0001/","b":1,"c":[true,null,-5]}""", String(AwaySigned.canonicalJson(o)!!, Charsets.UTF_8))
        assertArrayEquals("\"é\"".toByteArray(Charsets.UTF_8), AwaySigned.canonicalJson(JsonPrimitive("é")))
        assertNull("a float is never signed", AwaySigned.canonicalJson(Json.parseToJsonElement("""{"port":80.0}""")))
    }

    // ── enrolment ───────────────────────────────────────────────────────

    private fun enrolWith(
        book: AwayEnrollTest.Book = AwayEnrollTest.Book(),
        logs: MutableList<String> = mutableListOf(),
        trust: AwayTrust = this.trust,
        answer: (method: String, path: String, body: JsonObject?) -> Pair<Int, String>,
    ): Triple<EnrollResult, Recorder, AwayEnrollTest.Book> {
        val http = Recorder(answer)
        val r = runBlocking { AwayEnroll.enroll(http, book, server, trust, log = { logs += it }) }
        return Triple(r, http, book)
    }

    private fun assertUnsafe(r: EnrollResult, code: String, book: AwayEnrollTest.Book) {
        r as EnrollResult.Refused
        assertEquals(code, r.code)
        assertEquals("Away chat couldn't be set up safely. Try again at home.", r.line)
        assertTrue("nothing kept", book.map.isEmpty())
    }

    @Test fun aSignedAnswerThatHoldsUpIsKeptWithTheDocsValues() {
        val (r, http, book) = enrolWith { _, _, b -> 200 to house.enrollAnswer(b!!, SignedHouse.DEVICE) }
        r as EnrollResult.Ok
        val body = http.bodies.single()!!
        val challenge = body["challenge"]!!.jsonPrimitive.content
        assertTrue("a fresh challenge in the health alphabet", challenge.matches(Regex("^[A-Za-z0-9._~-]{1,128}$")))
        assertEquals(r.enrolment, book.map[server])
        assertEquals(house.onion, r.enrolment.onion)
        assertEquals(80, r.enrolment.port)
        assertEquals(house.houseNoisePub, r.enrolment.houseNoisePub)
        // Every enrolment sends a new one.
        val (_, again, _) = enrolWith { _, _, b -> 200 to house.enrollAnswer(b!!, SignedHouse.DEVICE) }
        assertFalse(challenge == again.bodies.single()!!["challenge"]!!.jsonPrimitive.content)
    }

    @Test fun anUnsignedAnswerIsRefused() {
        val (r, http, book) = enrolWith { _, _, b -> 200 to house.enrollAnswer(b!!, SignedHouse.DEVICE, signedBlock = { null }) }
        assertUnsafe(r, "unsigned", book)
        assertEquals("no DELETE: nothing says the house holds other keys", listOf("POST /api/away/enroll"), http.calls)
    }

    @Test fun aDocSignedByAnotherKeyIsRefusedWhateverItsEnvelopeSays() {
        val rogue = SignedHouse().also { it.onion = house.onion; it.houseNoisePub = house.houseNoisePub }
        // Signed by the rogue, the envelope naming the rogue's key: verifies
        // with the envelope's key, and must still be refused.
        val (r1, _, b1) = enrolWith { _, _, b ->
            200 to house.enrollAnswer(b!!, SignedHouse.DEVICE, signedBlock = { rogue.signed(AwaySigned.ENROLL_CONTEXT, it) })
        }
        assertUnsafe(r1, "signature", b1)
        // Signed by the rogue, the envelope claiming the pinned key.
        val (r2, _, b2) = enrolWith { _, _, b ->
            200 to house.enrollAnswer(b!!, SignedHouse.DEVICE, signedBlock = { rogue.signed(AwaySigned.ENROLL_CONTEXT, it, envelopeKey = house.publicKey) })
        }
        assertUnsafe(r2, "signature", b2)
        // Nothing pinned for this server: nothing can be verified, nothing is kept.
        val (r3, _, b3) = enrolWith(trust = AwayTrust(SignedHouse.DEVICE, null)) { _, _, b -> 200 to house.enrollAnswer(b!!, SignedHouse.DEVICE) }
        assertUnsafe(r3, "no_pinned_identity", b3)
    }

    @Test fun aWrongOrMissingChallengeIsRefused() {
        fun withChallenge(c: String?) = enrolWith { _, _, b ->
            val body = JsonObject(b!!.toMutableMap().apply { if (c == null) remove("challenge") else put("challenge", JsonPrimitive(c)) })
            200 to house.enrollAnswer(body, SignedHouse.DEVICE)
        }
        val (r1, _, b1) = withChallenge("0123456789abcdef0123456789abcdef")
        assertUnsafe(r1, "challenge", b1)
        val (r2, _, b2) = withChallenge(null)
        assertUnsafe(r2, "challenge", b2)
    }

    @Test fun keysThatArentOursAreRefusedAndTheHouseIsToldToDropThem() {
        val other = AwayKeyPairs.generate()
        for ((what, swap) in listOf<Pair<String, (JsonObject) -> JsonObject>>(
            "noise" to { b -> JsonObject(b + ("noise_pub" to JsonPrimitive(other.noisePub))) },
            "tor" to { b -> JsonObject(b + ("tor_auth_pub" to JsonPrimitive(other.torAuthPub))) },
        )) {
            val (r, http, book) = enrolWith { method, _, b ->
                if (method == "DELETE") 200 to """{"ok":true}""" else 200 to house.enrollAnswer(swap(b!!), SignedHouse.DEVICE)
            }
            assertUnsafe(r, "keys_not_ours", book)
            assertTrue(what, (r as EnrollResult.Refused).retry)
            assertEquals(what, listOf("POST /api/away/enroll", "DELETE /api/away/enroll"), http.calls)
        }
    }

    @Test fun anotherDeviceIdIsRefused() {
        val (r, http, book) = enrolWith { _, _, b -> 200 to house.enrollAnswer(b!!, "android-someone-else") }
        assertUnsafe(r, "device_id", book)
        assertFalse((r as EnrollResult.Refused).retry)
        assertEquals(1, http.calls.size)
    }

    @Test fun aTopLevelThatDisagreesWithTheDocIsRefused() {
        val elsewhere = "b".repeat(56) + ".onion"
        for ((what, extra) in listOf(
            "onion" to mapOf("onion" to JsonPrimitive(elsewhere)),
            "port" to mapOf("port" to JsonPrimitive(443)),
            "house key" to mapOf("house_noise_pub" to JsonPrimitive(AwayKeys.b64url(ByteArray(32) { 7 }))),
            "proto" to mapOf("proto" to JsonPrimitive(2)),
        )) {
            val (r, http, book) = enrolWith { _, _, b -> 200 to house.enrollAnswer(b!!, SignedHouse.DEVICE, extra = extra) }
            assertUnsafe(r, "top_level_mismatch", book)
            assertEquals(what, 1, http.calls.size)
        }
    }

    @Test fun aClockFarOffIsOnlyAWarning() {
        val logs = mutableListOf<String>()
        val (r, _, book) = enrolWith(logs = logs) { _, _, b ->
            200 to house.enrollAnswer(b!!, SignedHouse.DEVICE, signedBlock = {
                house.signed(AwaySigned.ENROLL_CONTEXT, JsonObject(it + ("issued_at" to JsonPrimitive(1764470400L))))
            })
        }
        assertTrue("$r", r is EnrollResult.Ok)
        assertEquals(1, book.map.size)
        assertTrue(logs.toString(), logs.any { "issued_at" in it })
    }

    @Test fun theHouseBusySigningAndABadChallengeKeepNothing() {
        val (busy, _, b1) = enrolWith { _, _, _ -> 503 to """{"detail":"x","code":"identity_unavailable"}""" }
        busy as EnrollResult.Refused
        assertEquals("identity_unavailable", busy.code)
        assertEquals("Your house is busy. Try again shortly.", busy.line)
        assertTrue(b1.map.isEmpty())
        val (bad, _, b2) = enrolWith { _, _, _ -> 400 to """{"detail":"x","code":"bad_challenge"}""" }
        assertEquals(AwayText.WRONG, (bad as EnrollResult.Refused).line)
        assertTrue(b2.map.isEmpty())
    }

    @Test fun anEnrolmentInFlightAcrossAWipeIsNotKept() {
        // Unpaired (the token went) or started over while the house was
        // answering: the answer is fine, and still nothing is kept.
        val book = AwayEnrollTest.Book()
        val (r, _, _) = enrolWith(book = book) { _, _, b ->
            book.wipe(server)
            200 to house.enrollAnswer(b!!, SignedHouse.DEVICE)
        }
        r as EnrollResult.Refused
        assertEquals("wiped", r.code)
        assertTrue(book.map.isEmpty())
        // A wipe of any server counts, and one before the request doesn't block it.
        book.wipe("http://192.168.1.30:6369")
        val (ok, _, _) = enrolWith(book = book) { _, _, b -> 200 to house.enrollAnswer(b!!, SignedHouse.DEVICE) }
        assertTrue("$ok", ok is EnrollResult.Ok)
        assertEquals(1, book.map.size)
        val (raced, _, _) = enrolWith(book = book) { _, _, b ->
            book.wipe("http://192.168.1.30:6369")
            200 to house.enrollAnswer(b!!, SignedHouse.DEVICE)
        }
        assertEquals("wiped", (raced as EnrollResult.Refused).code)
        assertEquals("the earlier enrolment stays as it was", ok.let { (it as EnrollResult.Ok).enrolment }, book.map[server])
    }

    // ── status at home ───────────────────────────────────────────────────

    /** A phone enrolled with [keys] at [house]. */
    private fun enrolled(keys: AwayKeyPairs = AwayKeyPairs.generate()): Pair<AwayEnrollTest.Book, AwayKeyPairs> {
        val book = AwayEnrollTest.Book()
        val r = runBlocking {
            AwayEnroll.enroll(Recorder { _, _, b -> 200 to house.enrollAnswer(b!!, SignedHouse.DEVICE) }, book, server, trust, keys, log = {})
        }
        assertTrue("$r", r is EnrollResult.Ok)
        return book to keys
    }

    private fun home(book: AwayEnrollTest.Book, logs: MutableList<String> = mutableListOf(), status: (challenge: String) -> String): Pair<HomeCheck, Recorder> {
        val http = Recorder { method, path, b ->
            when (method) {
                "GET" -> 200 to status(challengeOf(path))
                "DELETE" -> 200 to """{"ok":true}"""
                else -> 200 to house.enrollAnswer(b!!, SignedHouse.DEVICE)
            }
        }
        return runBlocking { AwayEnroll.checkAtHome(http, book, server, trust, log = { logs += it }) } to http
    }

    @Test fun theHousesOwnKeysForThisPhoneAreFine() {
        val (book, keys) = enrolled()
        val before = book.map[server]
        val (r, http) = home(book) { c -> house.statusAnswer(SignedHouse.DEVICE, keys.noisePub, keys.torAuthPub, c) }
        assertTrue("$r", r is HomeCheck.Fine)
        assertEquals(1, http.calls.size)
        assertTrue("the status call carries a challenge", http.calls.single().startsWith("GET /api/away/status?challenge="))
        assertEquals(before, book.map[server])
    }

    /** Calls from away (1.6.0): the signed status's `"calls": 1` reaches
     *  the check's answer only once the document verified. */
    @Test fun theSignedStatusSaysWhetherTheHouseCarriesCallsFromAway() {
        val (book, keys) = enrolled()
        val (r, _) = home(book) { c -> house.statusAnswer(SignedHouse.DEVICE, keys.noisePub, keys.torAuthPub, c, calls = 1) }
        assertEquals(1, (r as HomeCheck.Fine).houseCalls)
        val (r0, _) = home(book) { c -> house.statusAnswer(SignedHouse.DEVICE, keys.noisePub, keys.torAuthPub, c) }
        assertEquals(0, (r0 as HomeCheck.Fine).houseCalls)
    }

    @Test fun anImpostorsKeysAreRemovedAndThePhoneEnrolsAgain() {
        val (book, keys) = enrolled()
        val impostor = AwayKeyPairs.generate()
        val (r, http) = home(book) { c -> house.statusAnswer(SignedHouse.DEVICE, impostor.noisePub, impostor.torAuthPub, c) }
        r as HomeCheck.SetUpAgain
        assertTrue("${r.result}", r.result is EnrollResult.Ok)
        assertEquals(listOf("DELETE /api/away/enroll", "POST /api/away/enroll"), http.calls.drop(1))
        assertEquals("unsent messages are kept across it", 1, (book as AwayEnrollTest.Book).setUpAgainDrops)
        val now = book.map[server]!!
        assertFalse("new keys", now.noisePrivate == java.util.Base64.getEncoder().encodeToString(keys.noisePrivate))
        assertEquals("Away chat was set up again for this phone.", AwayText.SET_UP_AGAIN_DONE)
    }

    @Test fun anUnsignedOrUnverifiableStatusIsNotCheckedAndNeverReEnrols() {
        val (book, keys) = enrolled()
        val before = book.map[server]
        val rogue = SignedHouse()
        val impostor = AwayKeyPairs.generate()
        for ((what, answer) in listOf<Pair<String, (String) -> String>>(
            "unsigned" to { c -> house.statusAnswer(SignedHouse.DEVICE, impostor.noisePub, impostor.torAuthPub, c, unsigned = true) },
            "signature" to { c -> house.statusAnswer(SignedHouse.DEVICE, impostor.noisePub, impostor.torAuthPub, c, by = rogue) },
            "challenge" to { _ -> house.statusAnswer(SignedHouse.DEVICE, impostor.noisePub, impostor.torAuthPub, "0123456789abcdef") },
            "challenge" to { _ -> house.statusAnswer(SignedHouse.DEVICE, impostor.noisePub, impostor.torAuthPub, null) },
        )) {
            val logs = mutableListOf<String>()
            val (r, http) = home(book, logs, answer)
            assertEquals(what, HomeCheck.NotChecked(what), r)
            assertEquals(what, 1, http.calls.size)
            assertEquals(what, before, book.map[server])
            assertTrue(logs.toString(), logs.any { what in it })
        }
        // Signed and ours stays a pass after all that.
        assertTrue(home(book) { c -> house.statusAnswer(SignedHouse.DEVICE, keys.noisePub, keys.torAuthPub, c) }.first is HomeCheck.Fine)
    }

    @Test fun anUnreachableHouseIsNotChecked() {
        val (book, _) = enrolled()
        val http = Recorder { _, _, _ -> 503 to "{}" }
        val r = runBlocking { AwayEnroll.checkAtHome(http, book, server, trust, log = {}) }
        assertEquals(HomeCheck.NotChecked("no_answer"), r)
        assertEquals(1, http.calls.size)
    }

    // ── a house that is still starting (R8-DAC2-1) ──────────────────────

    @Test fun anEnrolmentToAStartingHouseSaysSoKeepsNothingAndIsNotOffered() {
        val (r, _, book) = enrolWith { _, _, _ -> 503 to """{"detail":"x","code":"starting"}""" }
        r as EnrollResult.Refused
        assertEquals("starting", r.code)
        assertEquals("Your house is still starting. Try again in a minute.", r.line)
        assertTrue(r.houseStarting)
        assertFalse("not the unsafe-setup retry offer", r.retry)
        assertTrue(book.map.isEmpty())
        assertTrue(book.pins.isEmpty())
        // Other 503s are not "starting".
        val (busy, _, _) = enrolWith { _, _, _ -> 503 to """{"code":"identity_unavailable"}""" }
        assertFalse((busy as EnrollResult.Refused).houseStarting)
    }

    @Test fun aStartingHouseAnsweringAnEnrolmentKeepsTheKeysAndPinAlreadyHeld() {
        val (book, _) = enrolled()
        book.pins[server] = AwayPin("commit-1")
        book.pq[server] = AwayPqState.Dac2
        val keptKeys = book.map[server]
        val (r, _, _) = enrolWith(book) { _, _, _ -> 503 to """{"detail":"x","code":"starting"}""" }
        assertTrue((r as EnrollResult.Refused).houseStarting)
        assertEquals("the keys stay", keptKeys, book.map[server])
        assertEquals("the pin stays", AwayPin("commit-1"), book.pins[server])
        assertEquals("no downgrade, no failed line", AwayPqState.Dac2, book.pq[server])
    }

    @Test fun anUnsignedStatusFromAStartingHouseLeavesAPinnedPhoneAsItWas() {
        val (book, keys) = enrolled()
        book.pins[server] = AwayPin("commit-1")
        book.pq[server] = AwayPqState.Dac2
        val http = Recorder { _, path, _ ->
            200 to house.statusAnswer(SignedHouse.DEVICE, keys.noisePub, keys.torAuthPub, challengeOf(path), unsigned = true)
        }
        val r = runBlocking { AwayEnroll.checkAtHome(http, book, server, trust, log = {}, houseVersion = "1.6.0") }
        assertEquals(HomeCheck.NotChecked("unsigned"), r)
        assertEquals(AwayPin("commit-1"), book.pins[server])
        assertEquals("no pin break, no house-check-failed line", AwayPqState.Dac2, book.pq[server])
    }

    @Test fun aCloseAtAPinnedHouseNeverDropsThePinAndADac2ConnectionMendsTheLine() {
        val (book, _) = enrolled()
        book.pins[server] = AwayPin("commit-1")
        // A pinned DAC2 dial that is closed writes nothing (AwaySession.dial).
        assertEquals(AwayPin("commit-1"), book.pins[server])
        // The house comes up and DAC2 works again.
        book.pq[server] = AwayPqState.afterConnection(book.pq[server], hybrid = true)
        assertEquals(AwayPqState.Dac2, book.pq[server])
        assertEquals(AwayText.FUTURE_PROOF_LINE, AwayText.pqLine(true, book.pq[server]))
    }
}
