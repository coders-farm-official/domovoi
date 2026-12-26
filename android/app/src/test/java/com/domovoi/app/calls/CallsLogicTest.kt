package com.domovoi.app.calls

import com.domovoi.app.dropin.DropinCallClient.CallState
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class CallsLogicTest {
    private fun obj(text: String) = Json.parseToJsonElement(text) as JsonObject

    @Test fun theCorePortIsTheHousesOwn() {
        assertEquals(8460, advertisedCorePort(obj("""{"domovoi_port":8460}""")))
        assertEquals("none said: the convention", 6370, advertisedCorePort(obj("""{}""")))
        assertEquals(6370, advertisedCorePort(obj("""{"domovoi_port":null}""")))
        assertNull(advertisedCorePort(obj("""{"domovoi_port":0}""")))
        assertNull(advertisedCorePort(obj("""{"domovoi_port":70000}""")))
        assertNull(advertisedCorePort(obj("""{"domovoi_port":"x"}""")))
    }

    @Test fun aCallsSocketUsesThatPortAndTheSavedHost() {
        assertEquals("ws://10.0.2.2:8460/v1/calls/listen", CallsController.coreSocketUrl("http://10.0.2.2:8459", "/v1/calls/listen", 8460))
        assertNull(CallsController.coreSocketUrl("http://h:6369", "/v1/calls/listen", 70000))
    }

    private val rooms = listOf(CallRoom("kitchen", "Kitchen"))
    private val up = AwayHouse(AwayReach.Reachable, audio = true)

    private fun why(
        carries: Boolean = true,
        setUp: Boolean = true,
        house: AwayHouse = up,
        known: List<CallRoom>? = rooms,
        busy: Boolean = false,
    ) = callBlocker(carries, setUp, house, known, busy)

    @Test fun theCallButtonSaysWhyItCannotCall() {
        assertNull(why())
        assertEquals(CallWhy.PHONE_CANT, why(carries = false))
        assertEquals(CallWhy.SET_UP_AT_HOME, why(setUp = false))
        assertEquals(CallWhy.BUSY, why(busy = true))
        assertEquals(CallWhy.CHECKING, why(house = AwayHouse()))
        assertEquals(CallWhy.CHECKING, why(house = AwayHouse(AwayReach.Checking)))
        assertEquals(CallWhy.UNREACHABLE, why(house = AwayHouse(AwayReach.Unreachable)))
        assertEquals("Calls are off.", why(house = AwayHouse(AwayReach.Reachable, refused = "Calls are off.")))
        assertEquals(CallWhy.NO_AUDIO, why(house = AwayHouse(AwayReach.Reachable, audio = false)))
        assertEquals(CallWhy.LEARN_ROOMS, why(known = null))
        assertEquals(CallWhy.NO_ROOMS, why(known = emptyList()))
    }

    private fun notice(home: Boolean = false, away: Boolean = false, house: AwayHouse = AwayHouse(), status: String? = null) =
        listenerNotice(home, away, house, status)

    @Test fun theWaitingNoticeNeverClaimsReadinessItDoesNotHave() {
        val ready = "Ready for calls from rooms"
        assertEquals(ready, notice(home = true).title)
        assertEquals(ready, notice(away = true, house = up).title)
        assertFalse(notice(away = true, house = AwayHouse(AwayReach.Reachable, audio = false)).title == ready)
        assertFalse(notice(away = true, house = AwayHouse(AwayReach.Reachable, refused = "off")).title == ready)
        assertFalse(notice(away = true, house = AwayHouse(AwayReach.Checking)).title == ready)
        assertEquals("Can't reach your house", notice(away = true, house = AwayHouse(AwayReach.Unreachable)).title)
        val notHome = notice(status = CallsText.NOT_HOME)
        assertEquals("Not at home, so rooms can't ring", notHome.title)
        assertTrue("it says why the notice stays", notHome.text.startsWith("Android needs this notice"))
        assertEquals(CallsText.LINE_UNREACHABLE, notice(status = CallsText.LINE_UNREACHABLE).text)
    }

    @Test fun theAwayListenStaysOnlyWhileWantedOrARingWaits() {
        assertTrue(keepAwayListen(wanted = true, running = false, ringing = false))
        assertTrue("the call screen covers the app", keepAwayListen(wanted = false, running = true, ringing = true))
        assertFalse(keepAwayListen(wanted = false, running = true, ringing = false))
        assertFalse(keepAwayListen(wanted = false, running = false, ringing = true))
    }

    @Test fun theInCallNotificationIsOnlyForACall() {
        assertNull(liveCallTitle(CallState.Idle, AwayCallState.Idle))
        assertNull(liveCallTitle(CallState.Ended("ended"), AwayCallState.Idle))
        assertNull(liveCallTitle(CallState.Failed("x"), AwayCallState.Idle))
        assertEquals("Connecting your call", liveCallTitle(CallState.Connecting, AwayCallState.Idle))
        assertEquals("In a call with Office", liveCallTitle(CallState.Live("Office"), AwayCallState.Idle))
    }

    @Test fun aCallNothingCanShowEnds() {
        assertTrue("off screen with no Hang up in the shade", callUnseen(screens = 0, hangUpInShade = false))
        assertFalse(callUnseen(screens = 0, hangUpInShade = true))
        assertFalse("the app on screen has its own Hang up", callUnseen(screens = 1, hangUpInShade = false))
        assertFalse("its own picker is up", callUnseen(screens = 0, hangUpInShade = false, inPicker = true))
    }

    @Test fun aRefusedListenBacksOff() {
        assertEquals(listOf(60_000L, 120_000L, 240_000L, 480_000L, 600_000L, 600_000L), (0..5).map(::refusedRetryMs))
    }

    @Test fun nothingIsSentToAHouseTheCallWasNotWith() {
        var active = "a"
        var sent = 0
        val link = HouseBoundLink("a", { active }) { sent++; kotlinx.coroutines.channels.Channel() }
        kotlinx.coroutines.runBlocking {
            link.call(obj("{}"))
            active = "b"
            assertTrue(runCatching { link.call(obj("{}")) }.isFailure)
        }
        assertEquals(1, sent)
    }

    @Test fun theHouseMaySendItsRoomsOverTheAwayLink() {
        assertNull("not sent: what the phone learned at home stands", listenRooms(obj("""{"calls":1}""")))
        assertEquals(
            listOf(CallRoom("office", "Office"), CallRoom("den", "den")),
            listenRooms(obj("""{"rooms":[{"id":"office","name":"Office"},{"id":"den"},{"name":"no id"},{"id":"office"}]}""")),
        )
        val many = (1..50).joinToString(",") { """{"id":"r$it"}""" }
        assertEquals(32, listenRooms(obj("""{"rooms":[$many]}"""))!!.size)
        assertEquals(rooms, ListenAnswer.of(obj("""{"calls":1,"audio":true,"rooms":[{"id":"kitchen","name":"Kitchen"}]}""")).rooms)
    }

    @Test fun anotherHouseInheritsNothingAboutReachingTheLastOne() {
        val known = AwayHouse(AwayReach.Checking)
        assertEquals(known, awayHouseFor(null, "http://a", known))
        assertEquals(known, awayHouseFor("http://a", "http://a", known))
        assertEquals(AwayHouse(), awayHouseFor("http://a", "http://b", known))
        val source = listOf("src/main/java", "app/src/main/java")
            .map { java.io.File(it, "com/domovoi/app/calls/CallsController.kt") }.first { it.isFile }.readText()
        assertTrue("awayHouseFor(seenServer, house, _awayHouse.value)" in source)
    }

    @Test fun aLateWordOfTheOldHouseIsNotWritten() {
        var on = "a"
        val guard = ForHouse { on }
        var shown = ""
        assertTrue(guard.write("a") { shown = "checking a" })
        on = "b"
        guard.reset { shown = "" }
        assertFalse(guard.write("a") { shown = "off at a" })
        assertEquals("", shown)
    }

    /** The wiring, read from the source: the controller needs a phone. */
    @Test fun onlyTheLiveLinkOfTheCurrentHouseRingsOrCleansUp() {
        val source = listOf("src/main/java", "app/src/main/java")
            .map { java.io.File(it, "com/domovoi/app/calls/CallsController.kt") }.first { it.isFile }.readText()
        assertTrue("onEvent = { ev -> synchronized(ringLock) { if (live()) onAwayEvent(ev, link.link, server) } }" in source)
        assertTrue("keep = { synchronized(ringLock) { live() && keepListen(server, it)" in source)
        assertTrue("onEvent = { onAwayEvent(it, mine, server) }" in source)
        assertTrue("if (!forHouse.write(norm(server)) { heardFromHouse(ev, link, norm(server)) }" in source)
        val tail = source.substringAfter("val line = link.run()").substringBefore("CallRingService.stop(context)")
        assertTrue("if (live()) {" in tail)
        // No listen writes what is known of a house past the guard.
        val listen = source.substringAfter("private suspend fun listenInApp(").substringBefore("fun awayRooms()")
        val writes = listen.lines().filter { "_awayHouse.value = " in it || "_awayCallsReady.value = " in it }
        assertTrue(writes.size >= 5)
        writes.forEach { assertTrue(it, "forHouse.write(house)" in it || "reach == AwayReach.Unknown" in it) }
    }

    /** Both lines on: the home line keeps retrying while a room rings from away. */
    @Test fun theHomeLinesRetriesLeaveARingFromAway() {
        assertFalse("a ring from away", homeLineClears("away-1", raisedAtHome = null, fromAway = "away-1"))
        assertFalse("an older home ring doesn't make it the line's", homeLineClears("away-1", "home-0", "away-1"))
        assertFalse("rung on both: away can still answer", homeLineClears("c", raisedAtHome = "c", fromAway = "c"))
        assertTrue("the line's own ring", homeLineClears("home-1", raisedAtHome = "home-1", fromAway = null))
        assertTrue(homeLineClears("home-1", "home-1", "away-9"))
        assertFalse(homeLineClears(null, "home-1", null))
    }

    @Test fun theHomeLineNeverClearsARingDirectly() {
        val source = listOf("src/main/java", "app/src/main/java")
            .map { java.io.File(it, "com/domovoi/app/calls/CallsController.kt") }.first { it.isFile }.readText()
        val stop = source.substringAfter("fun stopLine() {").substringBefore("private suspend fun lineLoop()")
        assertTrue("dropHomeRing(lineEnded = false)" in stop)
        val loop = source.substringAfter("private suspend fun lineLoop()").substringBefore("@Volatile private var wasListening")
        assertTrue("dropHomeRing(lineEnded = true)" in loop)
        assertFalse("_incoming.value = null" in loop)
        // Room mode, a forgotten house and an unpair still take an away ring.
        assertEquals(5, source.split("silenceAwayRing()\n").size - 1)
    }

    /** Properties are made in source order, and the first init's
     *  refreshSetting() reaches stopAwayLink(): what that locks on must
     *  already be there, or the app dies as it starts. */
    @Test fun whatTheFirstInitTouchesIsDeclaredAboveIt() {
        val source = listOf("src/main/java", "app/src/main/java")
            .map { java.io.File(it, "com/domovoi/app/calls/CallsController.kt") }.first { it.isFile }.readText()
        val init = source.indexOf("    init {")
        listOf("private val ringLock", "private var readyFrom", "private val forHouse", "private val _ringWhenAway").forEach {
            val at = source.indexOf(it)
            assertTrue(it, at in 0 until init)
        }
    }

    /** A switch is seen by two collectors. Only the one that starts the new
     *  house's listen may reset what is known of the house, and before it
     *  starts it: the other could land after the listen has spoken. */
    @Test fun onlyTheWatchLoopResetsWhatIsKnownAndBeforeItListens() {
        val source = listOf("src/main/java", "app/src/main/java")
            .map { java.io.File(it, "com/domovoi/app/calls/CallsController.kt") }.first { it.isFile }.readText()
        val switch = source.substringAfter("prefs.serverUrl.collect { now ->").substringBefore("ensureRunning()")
        assertTrue("stopAwayLink()" in switch)
        assertFalse("_awayHouse.value" in switch)
        assertFalse("_awayCallsReady.value" in switch)
        val watch = source.substringAfter("private suspend fun watchLoop()").substringBefore("private suspend fun listenInApp(")
        val reset = watch.indexOf("awayHouseFor(seenServer, house, _awayHouse.value)")
        assertTrue(reset >= 0)
        assertTrue(reset < watch.indexOf("job = scope.launch { listenInApp("))
    }

    @Test fun aCallIsSaidAsMissedOnce() {
        val once = MissedOnce(keep = 2)
        assertTrue(once.first("a"))
        assertFalse("the second word, with or without a name", once.first("a"))
        assertTrue(once.first("b"))
        assertTrue(once.first("c"))
        assertTrue("only the newest are kept", once.first("a"))
    }

    /** The wiring, read from the source: it needs a house on both lines. */
    @Test fun aRingTheHomeLineCanAnswerIsHandedOverNotMissed() {
        val source = listOf("src/main/java", "app/src/main/java")
            .map { java.io.File(it, "com/domovoi/app/calls/CallsController.kt") }.first { it.isFile }.readText()
        val drop = source.substringAfter("private fun dropAwayRing(").substringBefore("private fun handToHomeLine(")
        assertTrue(drop.indexOf("handToHomeLine(ring, ") in 0 until drop.indexOf("notifier.cancelRing(callId)"))
        assertTrue("if (!left) sayMissed(callId, ring.from.label, line?.goneReason(callId))" in drop)
        // Every missed call goes through the once-only word.
        assertEquals(1, source.split("notifier.missed(").size - 1)
        assertEquals(2, source.split("makeWayFor(ev.ring.callId)").size - 1)
    }

    @Test fun onlyASurelyLivingHomeLineIsGivenARingItNeverGot() {
        assertTrue("the house replaced the away listen", mayHandOver(true, homeSince = 1, ringAt = 9))
        assertTrue("the line began after the ring", mayHandOver(false, homeSince = 10, ringAt = 9))
        assertFalse("a line from before, perhaps left behind", mayHandOver(false, homeSince = 1, ringAt = 9))
        assertTrue(StreamEnd.Ended("replaced").replaced)
        assertFalse(StreamEnd.Dropped(null).replaced)
        assertFalse(StreamEnd.Ended("x").replaced)
    }
}
