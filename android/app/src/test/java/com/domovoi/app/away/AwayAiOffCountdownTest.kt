package com.domovoi.app.away

import com.domovoi.app.ui.screens.settings.awayCardLine
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.Base64

/**
 * core-0107 on the phone (the iPhone's twin is AwayAiOffCountdownTests):
 * (a) `chat.list` / `chat.history` say whether the house's AI is off, and
 * the notice at the top of an away chat follows the newest word; (d) the
 * home-network status and enrol answers' `seconds_left`, counted down on
 * the "getting ready" lines. An older house says neither: nothing changes.
 */
class AwayAiOffCountdownTest {
    private val house = "AI is off on this house, so I can only do house commands, like timers, music and announcements."
    private fun obj(json: String): JsonObject = Json.parseToJsonElement(json).jsonObject

    // ── (a) AI off ─────────────────────────────────────────────────────

    @Test fun theAiSwitchIsReadFromListAndHistoryAnswers() {
        assertEquals(
            AwayAiOff(true, "The house's own words."),
            AwayAiOff.of(obj("""{"threads":[],"next":null,"ai_off":true,"ai_off_notice":"The house's own words."}""")),
        )
        assertEquals(
            AwayAiOff(false, null),
            AwayAiOff.of(obj("""{"thread":{"id":7},"messages":[],"more":false,"ai_off":false,"ai_off_notice":null}""")),
        )
        assertEquals("on, with no sentence", AwayAiOff(true, null), AwayAiOff.of(obj("""{"ai_off":true}""")))
        assertEquals("a blank sentence is none", AwayAiOff(true, null), AwayAiOff.of(obj("""{"ai_off":true,"ai_off_notice":"  "}""")))
        // An older house: neither key, so it doesn't say.
        assertNull(AwayAiOff.of(obj("""{"threads":[],"next":null}""")))
        assertNull(AwayAiOff.of(obj("""{"ai_off":null,"ai_off_notice":null}""")))
    }

    @Test fun theNoticeIsTheHousesSentenceElseTheSharedOne() {
        assertEquals("The house's own words.", awayAiOffNotice(true, "The house's own words."))
        assertEquals(AwayText.AI_OFF, awayAiOffNotice(true, null))
        assertEquals("the home chat's sentence, word for word", house, AwayText.AI_OFF)
        assertNull(awayAiOffNotice(false, "The house's own words."))
        assertNull(awayAiOffNotice(false, null))
    }

    @Test fun theNoticeFollowsTheNewestAnswer() = runBlocking {
        val answers = ArrayDeque(
            listOf(
                """{"threads":[],"next":null,"ai_off":true,"ai_off_notice":"Only house commands now."}""",
                // An older house's answer (or one that doesn't say): no change.
                """{"thread":{"id":7},"messages":[],"more":false}""",
                """{"thread":{"id":7},"messages":[],"more":false,"ai_off":false,"ai_off_notice":null}""",
                """{"threads":[],"next":null,"ai_off":true,"ai_off_notice":null}""",
            ),
        )
        FakeHouse { c ->
            while (true) {
                val m = c.next(10_000) ?: return@FakeHouse
                if (m.kind != AwayWire.REQ) continue
                c.send(AwayWire.RESP, m.req, answers.removeFirst())
            }
        }.use { fake ->
            val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
            val phone = Curve25519.newPrivate()
            val e = AwayEnrolment(
                torPrivate = Base64.getEncoder().encodeToString(Curve25519.newPrivate()),
                noisePrivate = Base64.getEncoder().encodeToString(phone),
                onion = "a".repeat(56) + ".onion", port = 80,
                houseNoisePub = AwayKeys.b64url(fake.housePublic), proto = 1,
            )
            val s = AwaySession(AwaySessionTest.Loop(fake), { e }, "1.5.0", scope)
            s.acquire()
            fun shown() = awayAiOffNotice(s.aiOff.value, s.aiOffNotice.value)
            assertNull("nothing until the house says", shown())

            s.client.list()
            assertEquals("Only house commands now.", shown())
            s.client.history(7)
            assertEquals("an answer that doesn't say changes nothing", "Only house commands now.", shown())
            s.client.history(7)
            assertNull("ai_off false takes it down", shown())
            s.client.list()
            assertEquals("on again, without a sentence: the shared one", AwayText.AI_OFF, shown())

            // A refusal keeps the house's sentence heard before.
            s.noteAiOff(true, "Only house commands now.")
            s.noteAiOff(true)
            assertEquals("Only house commands now.", shown())
            s.stopNow().join()
            assertNull("it starts over when the link stops", shown())
        }
    }

    // ── (d) the countdown ──────────────────────────────────────────────

    @Test fun secondsLeftIsReadFromStatusAndEnrolAnswers() = runBlocking {
        fun st(json: String) = runBlocking { AwayEnroll.status(AwayEnrollTest.Http { _, _, _ -> 200 to json })!! }
        assertEquals(
            AwayHouseStatus("on", true, "publishing", 42),
            st("""{"house":"on","enrolled":true,"state":"publishing","seconds_left":42}"""),
        )
        assertEquals(AwayHouseStatus("on", true, "ready", null), st("""{"house":"on","enrolled":true,"state":"ready","seconds_left":null}"""))
        assertNull("an older house", st("""{"house":"on","enrolled":true,"state":"publishing"}""").secondsLeft)
        assertEquals("never below 0", 0L, st("""{"house":"on","enrolled":true,"state":"publishing","seconds_left":-3}""").secondsLeft)
        assertEquals(0L, AwayEnroll.secondsLeftOf(obj("""{"seconds_left":0}""")))

        val house = SignedHouse()
        fun enrol(extra: Map<String, kotlinx.serialization.json.JsonElement>) = runBlocking {
            AwayEnroll.enroll(
                AwayEnrollTest.Http { _, _, b -> 200 to house.enrollAnswer(b!!, SignedHouse.DEVICE, state = "publishing", extra = extra) },
                AwayEnrollTest.Book(), "http://192.168.1.20:6369", AwayTrust(SignedHouse.DEVICE, house.publicKey),
            ) as EnrollResult.Ok
        }
        assertEquals(42L, enrol(mapOf("seconds_left" to kotlinx.serialization.json.JsonPrimitive(42))).secondsLeft)
        assertNull(enrol(mapOf("seconds_left" to kotlinx.serialization.json.JsonNull)).secondsLeft)
        assertNull(enrol(emptyMap()).secondsLeft)
    }

    @Test fun theGettingReadyLineCountsDown() {
        assertEquals("Your house is getting ready. About 42 s left.", AwayText.startingLine(42))
        assertEquals("Your house is getting ready. About 1 s left.", AwayText.startingLine(1))
        assertEquals("Your house is getting ready. Almost there.", AwayText.startingLine(0))
        assertEquals("null keeps today's words exactly", AwayText.STARTING, AwayText.startingLine(null))
        assertEquals("Your house is getting ready. This can take a minute or two.", AwayText.STARTING)

        // Only the "getting ready" line gets it; every other line is as it was.
        assertEquals(AwayText.startingLine(9), AwayText.withCountdown(AwayText.STARTING, 9))
        assertEquals(AwayText.CONNECTING, AwayText.withCountdown(AwayText.CONNECTING, 9))
        assertEquals(AwayText.STARTING, AwayText.withCountdown(AwayText.STARTING, null))
        assertNull(AwayText.withCountdown(null, 9))

        // The settings card says the same.
        assertEquals(AwayText.startingLine(42), awayCardLine(true, AwayHouseStatus("on", true, "publishing", 42), null, secondsLeft = 42))
        assertEquals(AwayText.STARTING, awayCardLine(true, AwayHouseStatus("on", true, "publishing"), null))
        assertEquals(
            "a ready house has no countdown",
            "On. Away from home, Chat reaches your house over Tor while it's open.",
            awayCardLine(true, AwayHouseStatus("on", true, "ready"), null, secondsLeft = 5),
        )
    }

    @Test fun theLocalTickNeverGoesBelowZero() {
        val at = 1_000_000L
        assertNull("the house didn't say", AwayText.secondsLeft(null, at))
        assertEquals(42L, AwayText.secondsLeft(at + 42_000, at))
        assertEquals("rounded up, as the house does", 42L, AwayText.secondsLeft(at + 41_001, at))
        assertEquals(1L, AwayText.secondsLeft(at + 1, at))
        assertEquals(0L, AwayText.secondsLeft(at, at))
        assertEquals(0L, AwayText.secondsLeft(at - 5_000, at))
        var last = Long.MAX_VALUE
        for (now in at..at + 50_000 step 250) {
            val left = AwayText.secondsLeft(at + 42_000, now)!!
            assertTrue(left in 0..last)
            last = left
        }
        assertEquals(0L, last)
    }

    @Test fun theSessionKeepsTheCountdownFromTheLastAnswer() {
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
        val s = AwaySession(object : AwayTransport {
            override suspend fun open(e: AwayEnrolment): AwayStream = throw java.io.IOException("not here")
            override fun stop() {}
        }, { null }, "1.5.0", scope)
        assertNull(s.readyAt.value)
        s.noteSecondsLeft(42, nowMs = 10_000)
        assertEquals(52_000L, s.readyAt.value)
        assertEquals(42L, AwayText.secondsLeft(s.readyAt.value, 10_000))
        assertEquals(0L, AwayText.secondsLeft(s.readyAt.value, 99_000))
        s.noteSecondsLeft(-1, nowMs = 10_000)
        assertEquals("never in the past", 10_000L, s.readyAt.value)
        s.noteSecondsLeft(null)
        assertNull("null: no countdown, today's words", s.readyAt.value)
        assertFalse(s.aiOff.value)
    }
}
