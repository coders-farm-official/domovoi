package com.domovoi.app.roommode

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.time.ZoneId
import java.time.ZonedDateTime
import java.util.Locale

/**
 * A room-mode phone in a kids' room (1.6.0, API_REFERENCE §3.13c): from a
 * `dropin_start` marked `listen_in` it shows "Sam is listening" in red over
 * everything, which no card, reply, night hour or tap can hide, and says
 * "Listening in: Sam"; it no longer declares `listen_light` for anything.
 */
class ListenInIndicatorTest {
    private val zone = ZoneId.of("America/Chicago")

    private fun at(hour: Int): Long = ZonedDateTime.of(2027, 1, 15, hour, 30, 0, 0, zone).toInstant().toEpochMilli()

    private val listened = RoomEngine.Status(
        link = RoomEngine.Link.Ready, wakeReady = true, micOpen = true, phase = RoomEngine.Phase.CALL,
        peerRoom = "Sam", listenIn = RoomEngine.ListenIn("Sam"),
    )

    private fun build(status: RoomEngine.Status?, feed: RoomFeed? = null, hour: Int = 18, needsLock: Boolean = false, running: Boolean = true) =
        RoomDisplayModel.build(
            RoomDisplayModel.Input(
                status = status, running = running, needsLock = needsLock, wakeWord = "hey_jarvis", approvalCode = null,
                feed = feed, volume = 40, nowMs = at(hour), elapsedMs = 10_000L, zone = zone, locale = Locale.US,
                use24h = false, widthDp = 411, heightDp = 891,
            ),
        )

    @Test fun theFrameSaysWhoIsListening() {
        val f = RoomProtocol.parse(
            """{"type":"dropin_start","peer_room":"phone-android-1","peer_label":"Sam","audio_sample_rate":16000,"full_duplex":true,"listen_in":true,"listener":"Sam"}""",
        )
        assertEquals(RoomProtocol.ServerFrame.DropinStart("phone-android-1", "Sam", 16000, true, listenIn = true, listener = "Sam"), f)
        // An admin with no person: listener null, peer_label "a phone".
        val nobody = RoomProtocol.parse(
            """{"type":"dropin_start","peer_room":"phone-x","peer_label":"a phone","audio_sample_rate":16000,"full_duplex":true,"listen_in":true,"listener":null}""",
        ) as RoomProtocol.ServerFrame.DropinStart
        assertTrue(nobody.listenIn)
        assertNull(nobody.listener)
        assertEquals("a phone", nobody.peerLabel)
        // A plain drop-in is not a listen-in.
        val plain = RoomProtocol.parse("""{"type":"dropin_start","peer_room":"office","peer_label":"Office","audio_sample_rate":16000,"full_duplex":true}""")
            as RoomProtocol.ServerFrame.DropinStart
        assertFalse(plain.listenIn)
    }

    @Test fun theNameIsDrawnAsTextAndCut() {
        assertEquals("Sam", RoomStatusText.listenerName("  Sam\u0007 "))
        assertEquals(80, RoomStatusText.listenerName("Q".repeat(300))!!.length)
        assertNull(RoomStatusText.listenerName("   "))
    }

    @Test fun theWords() {
        assertEquals("Sam is listening", RoomStatusText.listeningBanner(listened))
        assertEquals("Someone is listening", RoomStatusText.listeningBanner(listened.copy(listenIn = RoomEngine.ListenIn(null))))
        assertNull(RoomStatusText.listeningBanner(listened.copy(listenIn = null)))
        assertEquals("Listening in: Sam", RoomStatusText.detail(listened, running = true, wakeWord = "hey_jarvis"))
        assertEquals("Listening in: Sam", RoomStatusText.notificationLine(listened))
        assertEquals("Listening in: someone", RoomStatusText.detail(listened.copy(listenIn = RoomEngine.ListenIn(null)), true, "hey_jarvis"))
        // Not "Drop-in with Sam" while someone listens in.
        assertEquals("Drop-in with Sam", RoomStatusText.detail(listened.copy(listenIn = null), true, "hey_jarvis"))
        assertEquals(RoomStatusText.LISTENING_IN, build(listened).voiceLabel)
        // It beats every other line, muted and a blocked mic included.
        assertEquals("Listening in: Sam", RoomStatusText.detail(listened.copy(muted = true), true, "hey_jarvis"))
        assertEquals("Listening in: Sam", RoomStatusText.detail(listened.copy(micBlocked = true), true, "hey_jarvis"))
    }

    @Test fun noCardReplyOrNightHourHidesIt() {
        val everything = RoomFeed(
            nowPlaying = FeedNowPlaying(
                state = PlayState.PLAY, title = "Lullaby", artist = "The Lanterns", album = null, source = null, art = null,
                durationSec = 200.0, elapsedSec = 50.0, controls = Transport.entries.toSet(),
            ),
            timers = listOf(FeedTimer(1, TimerKind.TIMER, "bath", 60_000, null)),
            ringing = FeedRinging(9, TimerKind.TIMER, "bath"),
            receivedAt = 10_000L,
            media = FeedMedia(
                id = 3, said = "Here are photos of the beach.", count = 1, more = false, expiresInMs = 90_000,
                items = listOf(FeedMediaItem(MediaKind.IMAGE, "/v1/room-media/t", null, "2026-07-14", null)),
            ),
        )
        for (hour in listOf(2, 12, 23)) {
            val s = build(listened, everything, hour)
            assertTrue(s.hasCards)
            assertEquals("hour $hour", "Sam is listening", s.listening)
        }
        assertTrue(build(listened, everything, 23).night)
        // Muted, the mic blocked, a phone that needs a lock, a stopped room:
        // whatever the rest says, the line is there while the status says so.
        assertEquals("Sam is listening", build(listened.copy(muted = true)).listening)
        assertEquals("Sam is listening", build(listened.copy(micBlocked = true)).listening)
        assertEquals("Sam is listening", build(listened, needsLock = true).listening)
        assertEquals("Sam is listening", build(listened, running = false).listening)
        assertNull(build(listened.copy(listenIn = null), everything).listening)
    }

    /** Drawn first, above the scrolling, drifting, dimming room screen, in a
     *  fixed red, with nothing on it to tap. */
    @Test fun theBannerSitsAboveEverythingAndCanNotBeTapped() {
        val src = File(roomDir(), "RoomDisplay.kt").readText()
        val display = src.substringAfter("fun RoomDisplay(").substringBefore("\nprivate class DisplayActions")
        val banner = display.indexOf("ListeningBanner(")
        assertTrue("the room screen draws it", banner >= 0)
        assertTrue("before the layouts", banner < display.indexOf("Portrait(inner") && banner < display.indexOf("Landscape(inner"))
        assertTrue("outside the drifting box", banner < display.indexOf(".offset(drift"))
        // Nowhere else: not a card among the cards, not in a scroll.
        assertEquals(2, Regex("""ListeningBanner\(""").findAll(src).count()) // the call and the definition
        val body = src.substringAfter("private fun ListeningBanner(").substringBefore("\n}\n")
        for (tap in listOf("clickable", "combinedClickable", "onClick", "c.", "night")) assertFalse(tap, tap in body)
        assertTrue("its own red", "ListeningRed" in body)
    }

    @Test fun theScreenStaysOnWhileListenedToUnderTheLockRule() {
        fun keep(locked: Boolean, plugged: Boolean, secure: Boolean = true) =
            RoomLockRules.keepScreenOn(keyguardLocked = locked, plugged = plugged, deviceSecure = secure, listening = true)
        assertTrue("on battery too", keep(locked = true, plugged = false))
        assertTrue(keep(locked = true, plugged = true))
        assertTrue("no lock to lock with", keep(locked = false, plugged = false, secure = false))
        // AND-15 still holds: an unlocked phone times out and locks itself.
        assertFalse(keep(locked = false, plugged = false))
        assertFalse(keep(locked = false, plugged = true))
    }

    @Test fun listenLightIsNeverDeclared() {
        for (aec in listOf(true, false)) assertFalse("listen_light" in RoomProtocol.supports(aec))
        val src = roomDir().listFiles { f -> f.extension == "kt" }!!.joinToString("\n") { it.readText() }
        assertFalse(src.contains("\"listen_light\""))
    }

    @Test fun theEngineClearsItOnlyOnTheEndTheSocketOrItsStop() {
        val src = File(roomDir(), "RoomEngine.kt").readText()
        val sets = Regex("""listenIn = ListenIn\(""").findAll(src).count()
        assertEquals("set in one place", 1, sets)
        val start = src.substringAfter("private fun onDropinStart(").substringBefore("\n    }\n")
        assertTrue("only when the frame says listen_in", "if (f.listenIn) update { it.copy(listenIn = ListenIn(f.listener)) }" in start)
        assertTrue("never after the echo-canceller refusal", start.indexOf("listenIn = ListenIn") > start.indexOf("send(RoomProtocol.DROPIN_END)"))
        val clears = Regex("""copy\(listenIn = null\)""").findAll(src).count()
        assertEquals("dropin_end, the socket ending, the engine stopping", 3, clears)
        for (fn in listOf("private fun onDropinEnd()", "private fun sessionEnded()", "fun stop()")) {
            val body = src.substringAfter(fn).substringBefore("\n    }\n")
            assertTrue(fn, "copy(listenIn = null)" in body)
        }
    }

    private fun roomDir(): File {
        val repo = System.getProperty("domovoi.repo.dir")?.let(::File)
        return listOfNotNull(
            repo?.let { File(it, "android/app/src/main/java/com/domovoi/app/roommode") },
            File("src/main/java/com/domovoi/app/roommode"),
        ).first { it.isDirectory }
    }
}
