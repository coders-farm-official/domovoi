package com.domovoi.app.ui.screens.chat

import com.domovoi.app.away.AwayHouseStatus
import com.domovoi.app.away.AwayLink
import com.domovoi.app.away.AwayText
import com.domovoi.app.away.LeaveResult
import com.domovoi.app.net.DomovoiJson
import com.domovoi.app.ui.screens.settings.awayCardLine
import com.domovoi.app.ui.screens.settings.awayOfferShown
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Away chat batch 2 on the screens' side (both apps the same): the status
 * state (B1), the offer (core-0092), a failed send under its message
 * (core-0098), AI off (core-0103), the Yes / No answers (core-0104) and
 * the lookup card away (core-0099).
 */
class AwayChatFixesTest {
    private val on = "On. Away from home, Chat reaches your house over Tor while it's open."

    @Test fun anythingButReadyIsGettingReady() {
        fun line(state: String?) = awayCardLine(true, AwayHouseStatus("on", true, state), null)
        assertEquals(AwayText.STARTING, line("starting"))
        assertEquals(AwayText.STARTING, line("publishing"))
        assertEquals(AwayText.STARTING, line("a-state-from-later"))
        assertEquals(on, line("ready"))
        assertEquals("null is no answer, not starting", on, line(null))
        // Before the status is read, the enrolment's own answer counts (B1).
        assertEquals(AwayText.STARTING, awayCardLine(true, null, null, state = "starting"))
        assertEquals(on, awayCardLine(true, null, null, state = "ready"))
        // The house's own lines still come first.
        assertEquals(AwayText.AWAY_OFF, awayCardLine(true, AwayHouseStatus("away_off", true, "starting"), null))
        assertEquals("Off.", awayCardLine(false, null, null, state = "starting"))
    }

    @Test fun theOfferOnlyWhenTheHouseSaysOn() {
        assertTrue(awayOfferShown(atHome = true, shared = false, roomMode = false, hasKey = true, enrolled = false, house = "on"))
        assertFalse(awayOfferShown(true, false, false, true, false, house = "away_off"))
        assertFalse(awayOfferShown(true, false, false, true, false, house = "internet_off"))
        assertFalse("no answer yet: nothing offered", awayOfferShown(true, false, false, true, false, house = null))
        assertFalse("off the home network", awayOfferShown(false, false, false, true, false, "on"))
        assertFalse("a shared screen", awayOfferShown(true, true, false, true, false, "on"))
        assertFalse("room mode", awayOfferShown(true, false, true, true, false, "on"))
        assertFalse("no device key yet", awayOfferShown(true, false, false, false, false, "on"))
        assertFalse("set up already", awayOfferShown(true, false, false, true, true, "on"))
        // Dev-core run: the house says this phone is set up there: no offer.
        assertFalse("the house says set up", awayOfferShown(true, false, false, true, false, "on", houseEnrolled = true))
        // A claim raises it only where this phone isn't set up yet.
        assertTrue(com.domovoi.app.ui.screens.settings.awayOfferOnClaim(enrolledHere = false))
        assertFalse(com.domovoi.app.ui.screens.settings.awayOfferOnClaim(enrolledHere = true))
        val root = listOf(java.io.File("src/main/java"), java.io.File("app/src/main/java")).first { it.isDirectory }
        val app = java.io.File(root, "com/domovoi/app/AppContainer.kt").readText()
        assertTrue(app.contains("if (newId != null) offerAwayAfterClaim(server)"))
        assertTrue(app.substringAfter("fun offerAwayAfterClaim(").contains("awayOfferOnClaim(prefs.holdsAway(server))"))
        val claim = java.io.File(root, "com/domovoi/app/ui/screens/people/ThisPhone.kt").readText()
        assertTrue(claim.contains("if (owner != null) app.offerAwayAfterClaim(server)"))
        assertFalse(claim.contains("app.awayOffer.value = server"))
        // Main (Low): the house has it set up but the phone lost its keys: no
        // pop-up, and not hidden for good either: Settings' way to set it up.
        val step = { here: Boolean, house: Boolean -> com.domovoi.app.ui.screens.settings.awayOfferStep(here, house) }
        assertEquals(com.domovoi.app.ui.screens.settings.AwayOfferStep.Offer, step(false, false))
        assertEquals(com.domovoi.app.ui.screens.settings.AwayOfferStep.Nothing, step(true, true))
        assertEquals(com.domovoi.app.ui.screens.settings.AwayOfferStep.Nothing, step(true, false))
        assertEquals(com.domovoi.app.ui.screens.settings.AwayOfferStep.SetUpAgainInSettings, step(false, true))
        val card = java.io.File(root, "com/domovoi/app/ui/screens/settings/AwayChatCard.kt").readText()
        val again = card.substringAfter("AwayOfferStep.SetUpAgainInSettings -> {").substringBefore("}")
        assertTrue(again.contains("app.prefs.setAwayNote(clean, AwayText.SET_UP_AGAIN)") && again.contains("toast(AWAY_SET_UP_AGAIN_IN_SETTINGS)"))
        assertTrue(com.domovoi.app.ui.screens.settings.AWAY_SET_UP_AGAIN_IN_SETTINGS.contains("Settings → Chat & AI → Chat"))
    }

    @Test fun aSendFailureIsSaidUnderItsMessageNotAtTheTop() {
        // The link's failure stays off the top while the newest message says it.
        assertNull(awayTopLine(AwayLink.Failed(AwayText.UNREACHABLE), null, failedUnderMessage = true))
        assertEquals(AwayText.UNREACHABLE, awayTopLine(AwayLink.Failed(AwayText.UNREACHABLE), null, failedUnderMessage = false))
        assertEquals(AwayText.CONNECTING, awayTopLine(AwayLink.Connecting(), null, failedUnderMessage = true))
        assertEquals(AwayText.STARTING, awayTopLine(AwayLink.Connecting(starting = true), null, failedUnderMessage = false))
        assertEquals("a history that couldn't be read", awayTopLine(AwayLink.Connected, "a history that couldn't be read", false))
        assertNull(awayTopLine(AwayLink.Connected, null, false))
        // A session reset with the screen off: the saved note, as the list says it.
        assertEquals(AwayText.AWAY_OFF, awayTopLine(AwayLink.Idle, null, false, note = AwayText.AWAY_OFF))
        assertNull(awayTopLine(AwayLink.Idle, null, failedUnderMessage = true, note = AwayText.AWAY_OFF))
        // Each code its own words under the message.
        assertEquals(AwayText.BUSY, awaySendRefusalLine("busy", ""))
        assertEquals(AwayText.RATE, awaySendRefusalLine("rate", ""))
        assertEquals(AwayText.UNAVAILABLE, awaySendRefusalLine("unavailable", ""))
        assertEquals(AwayText.WRONG, awaySendRefusalLine("internal", ""))
        assertEquals("Not sent. Tap to retry", NOT_SENT_LINE)
        // A retry that could work is offered; one that never will isn't.
        listOf("busy", "rate", "unavailable", "internal").forEach { assertTrue(it, awayRetryable(it)) }
        listOf("too_long", "too_large", "picture_too_large", "unsupported_picture").forEach { assertFalse(it, awayRetryable(it)) }
    }

    @Test fun turningItOffFromAwaySaysWhatHappened() {
        assertEquals("chat from away is off", awayOffToast(LeaveResult.Left))
        assertEquals(AwayText.LEAVE_KEPT, awayOffToast(LeaveResult.Kept("unavailable", null)))
        assertEquals(AwayText.LEAVE_KEPT, awayOffToast(LeaveResult.Kept(null, null)))
    }

    @Test fun yesNoShowsUnderTheNewestQuestionOnly() {
        val q = ChatStats(yes_no = true, expect_followup = true)
        assertTrue(showsYesNo("assistant", q, pending = false, newest = true))
        assertFalse("answered, or something newer", showsYesNo("assistant", q, pending = false, newest = false))
        assertFalse("still being written", showsYesNo("assistant", q, pending = true, newest = true))
        assertFalse(showsYesNo("user", q, pending = false, newest = true))
        assertFalse(showsYesNo("assistant", ChatStats(), pending = false, newest = true))
        assertFalse("yes_no without expect_followup (core-0106)", showsYesNo("assistant", ChatStats(yes_no = true), pending = false, newest = true))
        assertFalse(showsYesNo("assistant", null, pending = false, newest = true))
        assertEquals("yes", ANSWER_YES)
        assertEquals("no", ANSWER_NO)
        // The marker as the house sends it.
        val row = DomovoiJson.decodeFromString(MessageRow.serializer(), """{"id":4,"role":"assistant","content":"Should I start it? Say yes or no.","stats":{"yes_no":true,"expect_followup":true}}""")
        assertEquals(true, row.stats?.yes_no)
    }

    @Test fun aiOffIsSaidAtTheTopAndAsTheRefusalsReply() {
        assertEquals("AI is off on this house, so I can only do house commands, like timers, music and announcements.", AI_OFF_NOTICE)
        assertEquals(AwayText.AI_OFF, AI_OFF_NOTICE)
        // The thread's answer carries the switch and its sentence.
        val list = DomovoiJson.decodeFromString(MessageList.serializer(), """{"messages":[],"ai_off":true,"ai_off_notice":"$AI_OFF_NOTICE"}""")
        assertEquals(true, list.ai_off)
        assertEquals(AI_OFF_NOTICE, list.ai_off_notice)
        assertNull(DomovoiJson.decodeFromString(MessageList.serializer(), """{"messages":[]}""").ai_off)
        // A new chat's first reply is marked; it is shown as it is.
        val first = DomovoiJson.decodeFromString(MessageRow.serializer(), """{"id":5,"role":"assistant","content":"$AI_OFF_NOTICE\n\nTimer set.","stats":{"ai_off_notice":true}}""")
        assertEquals(true, first.stats?.ai_off_notice)
        // A refusal: the header counts; the body's sentence is the reply.
        val body = """{"detail":"$AI_OFF_NOTICE"}"""
        assertTrue(isAiOffRefusal(409, "ai-off", body))
        assertEquals(AI_OFF_NOTICE, aiOffRefusalText(body))
        assertEquals(AI_OFF_NOTICE, aiOffRefusalText(null))
        assertEquals("The house's words.", aiOffRefusalText("""{"detail":"The house's words."}"""))
        // A proxy that dropped the header: the new sentence and the one before it.
        assertTrue(isAiOffRefusal(409, null, body))
        assertTrue(isAiOffRefusal(409, null, """{"detail":"The AI is turned off on this house, so I can only do house commands."}"""))
        assertFalse(isAiOffRefusal(409, null, """{"detail":"still answering the last one"}"""))
        assertEquals("ai_off", AI_OFF_CODE)
    }

    @Test fun theLookupCardAwaySaysWhenItWorks() {
        assertEquals("Looking things up online works when you're home.", AwayText.LOOKUP_AT_HOME)
        val row = DomovoiJson.decodeFromString(
            MessageRow.serializer(),
            """{"id":6,"role":"assistant","content":"","stats":{"lookup_card":{"kind":"search","query":"tides","destination":"Wikipedia","state":"pending"}}}""",
        )
        assertEquals("tides", row.stats?.lookup_card?.query)
    }

    @Test fun aHouseThatTakesLookupAnswersSaysSoInHistory() {
        fun history(json: String) = DomovoiJson.parseToJsonElement(json) as kotlinx.serialization.json.JsonObject
        assertTrue(awayTakesLookups(history("""{"thread":{},"messages":[],"more":false,"lookup_cards":true}""")))
        assertFalse(awayTakesLookups(history("""{"thread":{},"messages":[],"more":false}""")))
        assertFalse(awayTakesLookups(history("""{"lookup_cards":false}""")))
    }

    @Test fun rememberToWithoutATimeOffersYesAndNo() {
        // 1.6.0: "Remember to call mom" with no time asks back, and the
        // house marks it a yes/no question (phone_voice._turn_stats).
        val row = DomovoiJson.decodeFromString(
            MessageRow.serializer(),
            """{"id":8,"role":"assistant","content":"I'll remember: call mom. Should I remind you at a time?","stats":{"model_role":"action","expect_followup":true,"yes_no":true}}""",
        )
        assertTrue(showsYesNo(row.role, row.stats, pending = false, newest = true))
        assertFalse(showsYesNo(row.role, row.stats, pending = false, newest = false))
    }
}
