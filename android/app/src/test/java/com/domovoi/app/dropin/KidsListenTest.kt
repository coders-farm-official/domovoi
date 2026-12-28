package com.domovoi.app.dropin

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.time.ZoneId
import java.util.Locale

/**
 * A kids' room listen-in from the parent's phone (1.6.0, API_REFERENCE
 * §3.13c): the words for every refusal and stop, the session's states, the
 * time left and the renew, and the unlock every start must pass.
 */
class KidsListenTest {
    private val t0 = 1_000_000L
    private val wall = 1_800_000_000_000L

    private fun live(limit: Long = 1800): ListenState =
        KidsListenMachine.on(
            KidsListenMachine.connecting("nursery", "Nursery"),
            KidsListenProtocol.parse("""{"type":"listen_start","room_id":"nursery","room_name":"Nursery","chime":true,"expires_at":"2027-01-15T08:00:00+00:00","limit_sec":$limit}"""),
            t0, wall,
        )

    private fun on(s: ListenState, json: String, now: Long = t0) = KidsListenMachine.on(s, KidsListenProtocol.parse(json), now, wall)

    // ── the words ─────────────────────────────────────────────────────────

    @Test fun everyRefusalCodeOfTheContractHasItsWords() {
        // §3.13c's table, word for word where it gives the words.
        assertEquals("Listening in works only on your home Wi-Fi.", KidsListenWords.refusal("not_home_network"))
        assertEquals("Register this phone with the house again.", KidsListenWords.refusal("device_key_missing"))
        assertEquals("A shared screen can't listen in.", KidsListenWords.refusal("shared_screen"))
        assertEquals("Only this room's parents and admins can listen in.", KidsListenWords.refusal("not_allowed"))
        assertEquals(
            "Ask an admin to allow this phone (Settings › Household › Rooms › the room › Settings › Kids' room).",
            KidsListenWords.refusal("parent_device_unconfirmed"),
        )
        assertEquals("Try again in a moment.", KidsListenWords.refusal("log_unavailable"))
        assertEquals("Try again in a moment.", KidsListenWords.refusal("unavailable"))
        // "as for /v1/dropin": plain sentences, never the bare code.
        for (code in listOf("unauthorized", "setup_required", "not_kids_room", "target_offline", "target_no_aec",
            "target_busy", "initiator_busy", "disabled")) {
            val words = KidsListenWords.refusal(code, "Nursery")
            assertFalse(code, words.contains(code))
            assertTrue(code, words.endsWith("."))
        }
        assertEquals("That room isn't a kids' room any more.", KidsListenWords.refusal("not_kids_room", "Nursery"))
        // A code from a newer house still says something whole, with no
        // code in it (Testing K-4).
        assertEquals("The house couldn't start listening in.", KidsListenWords.refusal("brand_new"))
        assertFalse(KidsListenWords.refusal("brand_new").contains("brand"))
        assertFalse(KidsListenWords.refusal("brand_new").contains("("))
        assertEquals("The house didn't renew listening in.", KidsListenWords.renewRefused("brand_new"))
    }

    @Test fun anUnknownEndReasonReadsEndedNeverTheCode() {
        assertEquals("ended", KidsListenLog.endReason("brand_new_reason"))
        assertEquals("ended", KidsListenLog.endReason("ended"))
        assertNull(KidsListenLog.endReason(null))
        assertEquals("didn't start", KidsListenLog.endReason("did_not_start"))
    }

    @Test fun aRoomUnmarkedMidListenSaysSoInTheLog() {
        assertEquals("stopped: no longer a kids' room", KidsListenLog.endReason("not_kids_room"))
        val (entries, _) = KidsListenLog.parse(json("""{"entries":[
            {"id":3,"kind":"listen","room_id":"nursery","room_name":"Nursery","person_name":"Sam","chime":true,
             "started_at":"2027-01-15T03:00:00Z","ended_at":"2027-01-15T03:05:00Z","end_reason":"not_kids_room","renewals":0,"live":false}
        ]}"""), ZoneId.of("UTC"), Locale.US)
        assertTrue(entries.single().detail!!.contains("stopped: no longer a kids' room"))
    }

    /** Testing K-2: the card reads the log again once a listen-in is live
     *  and once it has ended, and again a moment after the end. */
    @Test fun theLogIsReadAgainWhenAListenGoesLiveAndWhenItEnds() {
        assertTrue(KidsListenLog.rereadsOn(ListenPhase.LIVE))
        assertTrue(KidsListenLog.rereadsOn(ListenPhase.ENDED))
        assertFalse(KidsListenLog.rereadsOn(ListenPhase.IDLE))
        assertFalse(KidsListenLog.rereadsOn(ListenPhase.CONNECTING))
        val src = File(mainDir(), "ui/screens/satellites/KidsListenUi.kt").readText()
        val card = src.substringAfter("fun KidsListenCard()").substringBefore("private fun KidsRoomRow(")
        assertTrue(card.contains("KidsListenLog.rereadsOn(listen.phase)"))
        assertTrue(card.contains("log.refresh()"))
    }

    @Test fun aRefusalEndsTheStartWithItsWords() {
        val s = on(KidsListenMachine.connecting("nursery", "Nursery"), """{"type":"error","code":"not_allowed"}""")
        assertEquals(ListenPhase.ENDED, s.phase)
        assertTrue(s.failed)
        assertEquals("Only this room's parents and admins can listen in.", s.message)
        // The 1008 close that follows changes nothing.
        assertEquals(s, KidsListenMachine.closed(s, 1008, "not_allowed"))
    }

    @Test fun listenStoppedShowsTheHousesDetailAsWritten() {
        val detail = "You're no longer a parent for the Nursery, so listening stopped."
        val s = on(live(), """{"type":"listen_stopped","code":"not_allowed","detail":"$detail"}""")
        assertEquals(ListenPhase.ENDED, s.phase)
        assertEquals(detail, s.message)
        assertTrue(s.failed)
        // Then the socket closes 1008 with the code as its reason: still the detail.
        assertEquals(detail, KidsListenMachine.closed(s, 1008, "not_allowed").message)
    }

    @Test fun everyStopCodeParsesAndKeepsItsDetail() {
        for (code in listOf("not_allowed", "not_kids_room", "parent_device_unconfirmed", "shared_screen", "device_key_missing")) {
            val f = KidsListenProtocol.parse("""{"type":"listen_stopped","code":"$code","detail":"Words for $code."}""")
            assertEquals(ListenFrame.Stopped(code, "Words for $code."), f)
            assertEquals("Words for $code.", on(live(), """{"type":"listen_stopped","code":"$code","detail":"Words for $code."}""").message)
        }
    }

    @Test fun aStopWithoutWordsAndALostStopFrameStillSayWhy() {
        assertEquals(KidsListenWords.stoppedFallback("shared_screen"), on(live(), """{"type":"listen_stopped","code":"shared_screen","detail":null}""").message)
        // The frame never came, only the close with the code.
        val closed = KidsListenMachine.closed(live(), 1008, "device_key_missing")
        assertEquals("This phone isn't registered with the house any more, so listening stopped.", closed.message)
        // The credential sentence (a rotated token, an admin signed out).
        assertEquals(KidsListenWords.CREDENTIAL_GONE, KidsListenMachine.closed(live(), 1008, "household device token or admin session required").message)
    }

    @Test fun theDetailIsDrawnAsTextWithNoControlCharacters() {
        val f = KidsListenProtocol.parse("{\"type\":\"listen_stopped\",\"code\":\"not_allowed\",\"detail\":\"Stopped.\\u0007\\n\"}") as ListenFrame.Stopped
        assertEquals("Stopped.", f.detail)
    }

    @Test fun aCallToAKidsRoomSaysWhereListeningIs() {
        assertEquals(
            "Nursery is a kids' room. Only its parents or an admin can listen in, from the Listen in screen.",
            dropinRefusalWords("kids_room", "Nursery"),
        )
        // Not "refused: kids_room" any more; other codes unchanged.
        assertEquals("that room is already in a call", dropinRefusalWords("target_busy", "Nursery"))
        assertEquals(DROPIN_REFUSED, dropinRefusalWords("some_new_code", "Nursery"))
        assertEquals("That room's microphone is muted.", dropinRefusalWords("target_muted", "Nursery"))
        assertEquals(
            "The call didn't connect, because it couldn't be saved in the call log.",
            houseRefusalSentence(" The call didn't connect, because it couldn't be saved in the call log. "),
        )
        assertNull(houseRefusalSentence(null))
        assertNull(houseRefusalSentence("  "))
        assertNull(houseRefusalSentence("KeyError: 'room'"))
        assertNull(houseRefusalSentence("a".repeat(201)))
    }

    // ── the time left and the renew ───────────────────────────────────────

    @Test fun theTimeLeftCountsDownFromTheLimitOnThePhonesOwnClock() {
        val s = live()
        assertEquals(ListenPhase.LIVE, s.phase)
        assertEquals("Nursery", s.roomName)
        assertEquals(1_800_000L, s.msLeft(t0))
        assertEquals("30:00 left", KidsListenWords.timeLeft(s.msLeft(t0)!!))
        assertEquals("29:00 left", KidsListenWords.timeLeft(s.msLeft(t0 + 60_000)!!))
        assertEquals("0:01 left", KidsListenWords.timeLeft(s.msLeft(t0 + 1_799_500)!!))
        assertEquals("0:00 left", KidsListenWords.timeLeft(s.msLeft(t0 + 2_000_000)!!))
        // A phone whose wall clock is a day off shows the same: limit_sec wins.
        val skewed = KidsListenMachine.on(KidsListenMachine.connecting("nursery", "Nursery"),
            KidsListenProtocol.parse("""{"type":"listen_start","room_name":"Nursery","expires_at":"2027-01-15T08:00:00+00:00","limit_sec":1800}"""),
            t0, wall + 86_400_000)
        assertEquals(1_800_000L, skewed.msLeft(t0))
    }

    @Test fun withoutALimitTheExpiryIsReadAgainstTheWallClock() {
        val expires = java.time.Instant.ofEpochMilli(wall + 600_000).toString()
        val s = on(KidsListenMachine.connecting("nursery", "Nursery"), """{"type":"listen_start","room_name":"Nursery","expires_at":"$expires"}""")
        assertEquals(600_000L, s.msLeft(t0))
    }

    @Test fun oneMinuteLeftOffersRenewAndNothingRenewsByItself() {
        var s = live()
        s = on(s, """{"type":"listen_expiring","expires_at":"x","seconds_left":60}""", now = t0 + 1_740_000)
        assertTrue(s.expiring)
        assertEquals(60_000L, s.msLeft(t0 + 1_740_000))
        // The machine never sends or marks a renew of its own accord.
        assertFalse(s.renewing)
        assertTrue(s.canRenew)
        // listen_time_up then dropin_end: over, in words, not an error.
        s = on(s, """{"type":"listen_time_up"}""")
        assertEquals(ListenPhase.LIVE, s.phase)
        s = on(s, """{"type":"dropin_end","reason":"time_limit"}""")
        assertEquals(ListenPhase.ENDED, s.phase)
        assertEquals("30 minutes are up, so listening stopped. Listen in again to hear the room.", s.message)
        assertFalse(s.failed)
    }

    @Test fun renewIsOneTapAndStartsThirtyMinutesFromNowNeverOnTop() {
        var s = live()
        s = KidsListenMachine.renewSent(s)
        assertTrue(s.renewing)
        assertFalse("one renew at a time", s.canRenew)
        assertEquals("a second tap changes nothing", s, KidsListenMachine.renewSent(s))
        val at = t0 + 1_000_000
        s = on(s, """{"type":"listen_renewed","expires_at":"x","limit_sec":1800}""", now = at)
        assertFalse(s.renewing)
        assertFalse(s.expiring)
        assertEquals("30 minutes from the renew, not 30 more on top", 1_800_000L, s.msLeft(at))
    }

    @Test fun aRenewRefusedKeepsListeningOrEndsAsTheCodeSays() {
        // Busy for a moment: still live, with a note.
        var s = on(KidsListenMachine.renewSent(live()), """{"type":"listen_renew_refused","code":"unavailable"}""")
        assertEquals(ListenPhase.LIVE, s.phase)
        assertEquals("Not renewed. Try again in a moment.", s.note)
        assertTrue(s.canRenew)
        // Taken off the parents: the session ends next, with these words.
        s = on(KidsListenMachine.renewSent(live()), """{"type":"listen_renew_refused","code":"not_allowed"}""")
        s = on(s, """{"type":"dropin_end","reason":"ended"}""")
        assertEquals(ListenPhase.ENDED, s.phase)
        assertEquals("Not renewed. Only this room's parents and admins can listen in.", s.message)
        assertTrue(s.failed)
    }

    @Test fun renewIsOfferedOnlyWhileLive() {
        assertFalse(KidsListenMachine.connecting("n", "N").canRenew)
        assertFalse(KidsListenMachine.endPressed(live()).canRenew)
        assertEquals(ListenPhase.CONNECTING, KidsListenMachine.renewSent(KidsListenMachine.connecting("n", "N")).phase)
    }

    @Test fun endAndTheRoomHangingUpAndALostLink() {
        assertEquals(KidsListenWords.ENDED, KidsListenMachine.endPressed(live()).message)
        assertFalse(KidsListenMachine.endPressed(live()).failed)
        assertEquals(KidsListenWords.ENDED, on(live(), """{"type":"dropin_end","reason":"ended"}""").message)
        assertEquals(KidsListenWords.CONNECTION_LOST, KidsListenMachine.failed(live(), KidsListenWords.CONNECTION_LOST).message)
        // Once ended, nothing moves it but Close.
        val ended = KidsListenMachine.endPressed(live())
        assertEquals(ended, on(ended, """{"type":"listen_renewed","limit_sec":1800}"""))
    }

    // ── the unlock before every start ─────────────────────────────────────

    @Test fun aStartNeedsAFreshUnlockForThatVeryRoomEveryTime() {
        var now = 0L
        val gate = ListenStartGate({ now })
        assertFalse("no unlock, no start", gate.take("nursery"))
        gate.unlocked("nursery")
        assertTrue(gate.take("nursery"))
        assertFalse("one unlock, one start", gate.take("nursery"))
        gate.unlocked("nursery")
        assertFalse("an unlock for one room is not one for another", gate.take("den"))
        assertFalse("and the mistaken take used it up", gate.take("nursery"))
        gate.unlocked("nursery")
        now += 61_000
        assertFalse("an unlock a minute old is stale", gate.take("nursery"))
    }

    /** The client takes the pass before anything else happens, and the
     *  screen passes it only from the unlock's success. */
    @Test fun theClientAndTheScreenKeepTheGate() {
        val main = mainDir()
        val client = File(main, "dropin/KidsListenClient.kt").readText()
        val start = client.substringAfter("fun start(roomId: String, roomName: String): Boolean {").substringBefore("\n    }\n")
        val take = start.indexOf("gate.take(roomId)")
        assertTrue("start takes the pass", take >= 0)
        for (later in listOf("MicArbiter.tryAcquire", "KidsListenService.start", "open(roomId, ")) {
            assertTrue("$later comes after the gate", start.indexOf(later) > take)
        }
        val ui = File(main, "ui/screens/satellites/KidsListenUi.kt").readText()
        val unlocked = Regex("""gate\.unlocked\(""").findAll(ui).toList()
        assertEquals("one place passes the gate", 1, unlocked.size)
        val branch = ui.substring(ui.lastIndexOf("if (result.resultCode == Activity.RESULT_OK)", unlocked[0].range.first), unlocked[0].range.first)
        assertTrue("only from the unlock's success", branch.length < 80)
        // Nothing else in the app starts a listen-in, renews one or passes the gate.
        val callers = main.walkTopDown().filter { it.extension == "kt" }.filter { f ->
            val src = f.readText()
            Regex("""kidsListen\.(start|renew)\(|kidsListen::renew|gate\.unlocked\(""").containsMatchIn(src)
        }.map { it.name }.toSet()
        assertEquals(setOf("KidsListenUi.kt"), callers)
    }

    // ── the lists ─────────────────────────────────────────────────────────

    @Test fun theListShowsTheRoomsTheHouseGaveAndNoOthers() {
        val mine = KidsListenProtocol.parseMine(json("""{"rooms":[
            {"room_id":"nursery","name":"Nursery","chime":true,"allowed":true,"code":null},
            {"room_id":"den","name":"Den","chime":false,"allowed":false,"code":"parent_device_unconfirmed"},
            {"room_id":"odd","name":"Odd","allowed":false,"code":"not_allowed"},
            {"name":"no id","allowed":true}
        ],"reason":null,"limit_sec":1800}"""))
        assertEquals(listOf("nursery", "den"), mine.rooms.map { it.roomId })
        assertTrue(mine.rooms[0].allowed)
        assertFalse(mine.rooms[1].allowed)
        assertFalse(mine.rooms[1].chime)
        assertEquals(1800L, mine.limitSec)
        val keyless = KidsListenProtocol.parseMine(json("""{"rooms":[],"reason":"device_key_missing","limit_sec":1800}"""))
        assertTrue(keyless.rooms.isEmpty())
        assertEquals("device_key_missing", keyless.reason)
    }

    @Test fun theLogSaysWhoListenedWhereAndHowItEnded() {
        val (entries, canClear) = KidsListenLog.parse(json("""{"entries":[
            {"id":9,"kind":"listen","room_id":"nursery","room_name":"Nursery","person_name":"Sam","device_name":"Pixel","as_admin":false,
             "chime":true,"started_at":"2027-01-15T03:00:00Z","expires_at":null,"ended_at":null,"end_reason":null,"renewals":0,"live":true},
            {"id":8,"kind":"listen","room_id":"nursery","room_name":"Nursery","person_name":null,"device_name":"Pixel","as_admin":true,
             "chime":false,"started_at":"2027-01-15T02:00:00Z","ended_at":"2027-01-15T02:30:00Z","end_reason":"time_limit","renewals":2,"live":false},
            {"id":7,"kind":"refused","room_id":"nursery","room_name":"Nursery","person_name":"Kim","started_at":"2027-01-15T01:00:00Z","end_reason":"not_allowed"},
            {"id":6,"kind":"cleared","person_name":"Alex","cleared_count":12,"started_at":"2027-01-14T01:00:00Z"},
            {"id":5,"kind":"something_new"}
        ],"can_clear":false}"""), ZoneId.of("UTC"), Locale.US)
        assertFalse(canClear)
        assertEquals(listOf(9L, 8L, 7L, 6L), entries.map { it.id })
        assertEquals("Sam listened to Nursery", entries[0].line)
        assertTrue(entries[0].live)
        assertTrue(entries[0].detail!!.startsWith("listening now"))
        assertEquals("a phone (Pixel) listened to Nursery", entries[1].line)
        val d = entries[1].detail!!
        for (part in listOf("as an admin", "renewed 2 times", "stopped after 30 minutes", "no chime")) assertTrue(part, part in d)
        assertEquals("Kim was refused for Nursery", entries[2].line)
        assertTrue(entries[2].detail!!.endsWith("Only this room's parents and admins can listen in."))
        assertEquals("Alex cleared 12 entries", entries[3].line)
    }

    private fun json(s: String) = Json.parseToJsonElement(s) as JsonObject

    private fun mainDir(): File {
        val repo = System.getProperty("domovoi.repo.dir")?.let(::File)
        return listOfNotNull(
            repo?.let { File(it, "android/app/src/main/java/com/domovoi/app") },
            File("src/main/java/com/domovoi/app"),
            File("app/src/main/java/com/domovoi/app"),
        ).first { it.isDirectory }
    }
}
