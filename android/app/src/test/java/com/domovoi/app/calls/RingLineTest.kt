package com.domovoi.app.calls

import com.domovoi.app.net.CallSocketRoutes
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Phase C1 (ringing at home): the proof's bytes against the house's
 * (domovoi/calls.py `proof_message`, Ed25519 as `server_identity.sign`),
 * the ringing line's frames, and when a line comes back.
 *
 * The vectors were made with the house's own code path: seed = bytes 0..31,
 * challenge = bytes 100..131, call id = bytes 200..231 (each unpadded
 * base64url), fingerprint `SHA256:` + base64(sha256(b"house")).
 */
class RingLineTest {
    private val seed = ByteArray(32) { it.toByte() }
    private val challenge = "ZGVmZ2hpamtsbW5vcHFyc3R1dnd4eXp7fH1-f4CBgoM"
    private val callId = "yMnKy8zNzs_Q0dLT1NXW19jZ2tvc3d7f4OHi4-Tl5uc"
    private val fp = "SHA256:1uIShmIahYb35Ucgq1o5yTrML0uPunoW7Bwk1poIxhM="
    private val device = "phone-abc123"

    private fun sig(answer: String) = Json.parseToJsonElement(answer).jsonObject["sig"]!!.jsonPrimitive.content

    @Test fun theMessageIsFourLinesWithNoTrailingNewline() {
        assertArrayEquals(
            "domovoi-calls-listen-v1\ndev-1\nabc\nSHA256:xyz".toByteArray(),
            CallProof.message("domovoi-calls-listen-v1", "dev-1", "abc", "SHA256:xyz"),
        )
    }

    @Test fun theRingKeyAndBothProofsAreByteForByteTheHouses() {
        assertEquals("A6EHv_POEL4dcN0Y50vAmWfk1jCbpQ1fHdyGZBJVMbg", CallProof.publicKey(seed))
        assertEquals(
            "bhtrwrZ30cNZtN-YF-JOF-BTSVn-GBWDUF_hj7L-0k_CP072b4SCLYTNI_jd5G9WyV0Ib30xq-mpdzARKb1dAQ",
            sig(CallProof.answer(seed, CallProof.LISTEN_CONTEXT, device, challenge, fp)),
        )
        assertEquals(
            "rQLN3HsSt81p5KrkYJclqBSSMDUbvt4Yb4sndAWV6l2G-_k_yiboNWp377CcXtq4oV7B1XqUNfxPdI3Sqn6UBA",
            sig(CallProof.answer(seed, CallProof.AUDIO_CONTEXT, callId, challenge, fp)),
        )
        // 86 characters, no padding.
        assertEquals(86, sig(CallProof.answer(seed, CallProof.LISTEN_CONTEXT, device, challenge, fp)).length)
    }

    @Test fun aChallengeMustBeThirtyTwoBytesOfBase64url() {
        fun frame(c: String) = Json.parseToJsonElement("""{"type":"challenge","challenge":"$c"}""").jsonObject
        assertEquals(challenge, CallProof.challengeOf(frame(challenge)))
        assertNull(CallProof.challengeOf(frame("short")))
        assertNull(CallProof.challengeOf(frame("$challenge=")))
        assertNull(CallProof.challengeOf(Json.parseToJsonElement("""{"type":"ring","challenge":"$challenge"}""").jsonObject))
    }

    private fun listening(): RingLineMachine {
        val m = RingLineMachine(device, fp, seed)
        val sent = m.onText("""{"type":"challenge","challenge":"$challenge"}""")
        assertEquals(1, sent.size)
        assertTrue(sent.single() is LineEvent.Send)
        assertEquals(listOf(LineEvent.Listening), m.onText("""{"type":"listening","calls":1,"ring_timeout_sec":30}"""))
        return m
    }

    private fun ring(id: String = callId) =
        """{"type":"ring","call_id":"$id","from":{"kind":"room","room_id":"kitchen","label":"Kitchen"},"ring_until":"2026-12-08T10:00:30Z"}"""

    @Test fun theProofIsTheFirstThingSentAndSignsThePinnedFingerprint() {
        val m = RingLineMachine(device, fp, seed)
        val out = m.onText("""{"type":"challenge","challenge":"$challenge"}""").single() as LineEvent.Send
        assertEquals(sig(CallProof.answer(seed, CallProof.LISTEN_CONTEXT, device, challenge, fp)), sig(out.text))
        // A second challenge is never signed again.
        assertTrue(m.onText("""{"type":"challenge","challenge":"$challenge"}""").isEmpty())
    }

    @Test fun aRefusalBeforeTheChallengeIsItsCode() {
        val m = RingLineMachine(device, fp, seed)
        assertEquals(listOf(LineEvent.Refused("too_many_tries")), m.onText("""{"type":"error","code":"too_many_tries"}"""))
    }

    @Test fun aRingIsShownAndNeverAnsweredByItself() {
        val m = listening()
        val events = m.onText(ring())
        assertEquals(1, events.size)
        val rang = events.single() as LineEvent.Rang
        assertEquals("Kitchen is calling", rang.ring.title)
        // Nothing to send: no frame goes back until a person presses Answer.
        assertTrue(events.none { it is LineEvent.Send })
        // The house's "answered" for a call nobody answered here is ignored.
        assertTrue(m.onText("""{"type":"answered","call_id":"$callId","audio_path":"/v1/calls/$callId/audio"}""").isEmpty())
        // A repeat ring of the same call isn't shown twice.
        assertTrue(m.onText(ring()).isEmpty())
    }

    @Test fun answerOnlyForARingHeldAndOnlyItsOwnAudioPath() {
        val m = listening()
        assertNull(m.answer(callId))
        m.onText(ring())
        val frame = Json.parseToJsonElement(m.answer(callId)!!).jsonObject
        assertEquals("answer", frame["type"]!!.jsonPrimitive.content)
        assertEquals(callId, frame["call_id"]!!.jsonPrimitive.content)
        assertEquals(
            listOf(LineEvent.Answered(callId, "/v1/calls/$callId/audio")),
            m.onText("""{"type":"answered","call_id":"$callId","audio_path":"/v1/calls/$callId/audio","open_within_sec":10}"""),
        )
        // Another call's path is never followed.
        val other = "B".repeat(43)
        m.onText(ring(other))
        m.answer(other)
        assertEquals(
            listOf(LineEvent.AnswerLost(other, "bad_audio_path")),
            m.onText("""{"type":"answered","call_id":"$other","audio_path":"/v1/calls/$callId/audio"}"""),
        )
    }

    @Test fun aLostAnswerAndACancelEndTheRing() {
        val m = listening()
        m.onText(ring())
        m.answer(callId)
        assertEquals(
            listOf(LineEvent.AnswerLost(callId, "already_answered")),
            m.onText("""{"type":"error","code":"already_answered","call_id":"$callId"}"""),
        )
        assertTrue(m.ringing.isEmpty())
        val other = "C".repeat(43)
        m.onText(ring(other))
        assertEquals(
            listOf(LineEvent.Cancelled(other, "timeout")),
            m.onText("""{"type":"ring_cancel","call_id":"$other","reason":"timeout"}"""),
        )
        assertNull("a cancelled ring can't be answered", m.answer(other))
    }

    @Test fun aNoEndsTheRingAtOnce() {
        val m = listening()
        m.onText(ring())
        val frame = Json.parseToJsonElement(m.decline(callId)!!).jsonObject
        assertEquals("decline", frame["type"]!!.jsonPrimitive.content)
        assertEquals("declined", frame["reason"]!!.jsonPrimitive.content)
        assertTrue(m.ringing.isEmpty())
        assertNull(m.decline(callId))
        assertNull(m.answer(callId))
        m.onText(ring("D".repeat(43)))
        assertEquals("busy", Json.parseToJsonElement(m.decline("D".repeat(43), busy = true)!!).jsonObject["reason"]!!.jsonPrimitive.content)
    }

    @Test fun oversizeAndMalformedFramesAreIgnored() {
        val m = listening()
        assertTrue(m.onText("x".repeat(5000)).isEmpty())
        assertTrue(m.onText("not json").isEmpty())
        assertTrue(m.onText("""{"type":"ring","call_id":"short"}""").isEmpty())
    }

    @Test fun aFailedProofWaitsOutTheLockoutButNeverLatchesOff() {
        assertEquals(LineEnd.ProofFailed, LineEnd.ofClose(4401, "ring_key_proof"))
        val next = RingLinePolicy.after(LineEnd.ProofFailed, 0, false)
        assertTrue(next is LineNext.Stop)
        // One try per ten minutes can't reach the house's five in ten.
        assertEquals(RingLinePolicy.LOCKOUT_MS, (next as LineNext.Stop).retryAfterMs)
        assertEquals(CallsText.PROOF_FAILED, next.line)
    }

    /** R8-ANDROID-CALLS-2: a forged 4401 or error frame must not turn home ringing off for good. */
    @Test fun noWordFromTheWireStopsRingingForGood() {
        val ends = listOf(LineEnd.ProofFailed, LineEnd.ofClose(4401, "anything"), LineEnd.Replaced, LineEnd.Dropped(1006, null),
            LineEnd.NotHome("x")) +
            listOf("no_ring_key", "too_many_tries", "not_claimed", "shared_screen", "device_key_missing", "unauthorized",
                "setup_required", "cross_origin", "not_home_network", "unavailable", "identity_unavailable", "never-heard-of-it")
                .map { LineEnd.Refused(it) }
        for (end in ends) for (reregistered in listOf(false, true)) {
            when (val next = RingLinePolicy.after(end, 0, reregistered)) {
                is LineNext.Retry -> assertTrue("$end", next.afterMs > 0)
                LineNext.Reregister -> Unit
                is LineNext.Stop -> assertTrue("$end must come back by itself", next.retryAfterMs >= 60_000)
            }
        }
    }

    @Test fun aLockoutIsSaidPlainlyAndWaitedOut() {
        val next = RingLinePolicy.after(LineEnd.Refused("too_many_tries"), 0, false) as LineNext.Stop
        assertEquals(CallsText.TOO_MANY_TRIES, next.line)
        assertEquals(10 * 60_000L, next.retryAfterMs)
    }

    @Test fun aDroppedRingKeyIsRegisteredAgainOnce() {
        assertEquals(LineNext.Reregister, RingLinePolicy.after(LineEnd.Refused("no_ring_key"), 0, false))
        assertTrue(RingLinePolicy.after(LineEnd.Refused("no_ring_key"), 0, true) is LineNext.Stop)
    }

    @Test fun dropsBackOffAndRefusalsThatWontChangeStop() {
        assertEquals(LineNext.Retry(5_000), RingLinePolicy.after(LineEnd.Dropped(1006, null), 0, false))
        assertEquals(LineNext.Retry(300_000), RingLinePolicy.after(LineEnd.Dropped(1006, null), 40, false))
        assertTrue(RingLinePolicy.after(LineEnd.Refused("not_claimed"), 0, false) is LineNext.Stop)
        assertTrue(RingLinePolicy.after(LineEnd.Refused("shared_screen"), 0, false) is LineNext.Stop)
        assertTrue(RingLinePolicy.after(LineEnd.Refused("unavailable"), 0, false) is LineNext.Retry)
        assertEquals(LineEnd.Replaced, LineEnd.ofClose(1000, "replaced"))
    }

    @Test fun theCallsSocketsAreTheOnlyCorePortPathsKeyed() {
        assertTrue(CallSocketRoutes.carries("/v1/calls/listen"))
        assertTrue(CallSocketRoutes.carries("/v1/calls/$callId/audio"))
        assertFalse(CallSocketRoutes.carries("/v1/calls/short/audio"))
        assertFalse(CallSocketRoutes.carries("/v1/dropin/kitchen"))
        assertFalse(CallSocketRoutes.carries("/v1/calls/listen/x"))
        assertEquals("ws://domovoi.local:6370/v1/calls/listen", CallsController.coreSocketUrl("http://domovoi.local:6369", "/v1/calls/listen"))
        assertEquals("wss://h.example:6370/v1/calls/$callId/audio", CallsController.coreSocketUrl("https://h.example", "/v1/calls/$callId/audio"))
        assertNull("an answer never points the phone at another path", CallsController.coreSocketUrl("http://h:6369", "/v1/dropin/x"))
    }

    @Test fun theDoNotRingChoicesAreTheDashboards() {
        assertEquals(listOf("off", "hour", "morning", "until_off"), CallsText.DND_CHOICES.map { it.first })
        val me = CallsMe.of(
            Json.parseToJsonElement(
                """{"person_id":3,"name":"Mom","rooms_can_ring":true,"do_not_ring":true,"do_not_ring_until":null,
                   "do_not_ring_until_turned_off":true,"ringing_off_by_admin":false,"can_be_rung":false,
                   "phones":[{"device_id":"phone-1","name":"Pixel","platform":"android","can_ring":false,"why_not":"calls_not_set_up"}],
                   "this_device":"phone-1"}""",
            ).jsonObject,
        )
        assertEquals("until_off", me.dndChoice)
        assertEquals("hasn't turned calls on in the app", CallsText.whyNot(me.phones.single().whyNot))
    }

    @Test fun aRingFromAwayCanBeAnsweredOnceTheListeningLineAdoptsIt() {
        val ring = Ring(callId, RingFrom("kitchen", "Kitchen"), null)
        val early = RingLineMachine(device, fp, seed)
        assertFalse("not listening yet", early.adopt(ring))
        val m = listening()
        assertNull("never sent to this line", m.answer(callId))
        assertTrue(m.adopt(ring))
        assertTrue(m.answer(callId)!!.contains("answer"))
        // The house's cancel is understood for it.
        val other = listening().also { it.adopt(ring) }
        assertEquals(
            listOf(LineEvent.Cancelled(callId, "timeout")),
            other.onText("""{"type":"ring_cancel","call_id":"$callId","reason":"timeout"}"""),
        )
    }

    @Test fun aCancelThatCameBeforeTheAdoptionIsRemembered() {
        val m = listening()
        assertEquals(
            emptyList<LineEvent>(),
            m.onText("""{"type":"ring_cancel","call_id":"$callId","reason":"answered_elsewhere"}"""),
        )
        assertEquals("answered_elsewhere", m.goneReason(callId))
        assertFalse(m.adopt(Ring(callId, RingFrom("kitchen", "Kitchen"), null)))
        assertNull(m.answer(callId))
    }
}
