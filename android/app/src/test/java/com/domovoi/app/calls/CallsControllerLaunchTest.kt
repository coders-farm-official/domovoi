package com.domovoi.app.calls

import android.content.Context
import android.content.ContextWrapper
import android.content.SharedPreferences
import com.domovoi.app.away.AwayEnrolment
import com.domovoi.app.away.AwayKeys
import com.domovoi.app.data.Prefs
import com.domovoi.app.data.ServerCredentials
import com.domovoi.app.dropin.DropinCallClient
import com.domovoi.app.net.ApiClient
import com.domovoi.app.net.IdentityGate
import com.domovoi.app.testing.allocateWithoutConstructor
import com.domovoi.app.testing.setField
import kotlinx.coroutines.flow.MutableStateFlow
import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * The real [CallsController], constructed as the app constructs it at launch.
 * Its init blocks run here, so a property they reach before it is made (a
 * crash on every start, which compiles) fails this test. The phone around it
 * is stood in for: its settings file, and the few things [Prefs] is asked.
 */
class CallsControllerLaunchTest {
    private val server = "http://192.168.1.20:6369"

    private class Phone(private val settings: SharedPreferences) : ContextWrapper(null) {
        override fun getApplicationContext(): Context = this
        override fun getSharedPreferences(name: String?, mode: Int): SharedPreferences = settings
        override fun getSystemService(name: String): Any? = null
    }

    private fun prefs(): Prefs {
        val p = allocateWithoutConstructor(Prefs::class.java)
        val url = MutableStateFlow(server)
        val token = MutableStateFlow<String?>(null)
        setField(p, "_serverUrl", url)
        setField(p, "serverUrl", url)
        setField(p, "_deviceToken", token)
        setField(p, "deviceToken", token)
        val enrolled = AwayKeys.encode(AwayEnrolment("t", "n", "x.onion", 1, "h", 1))
        setField(p, "awayRecords", mapOf(ServerCredentials.normalize(server) to enrolled))
        return p
    }

    /** Constructs it; anything thrown, there or on its own threads, fails. */
    private fun launch(
        settings: CallsSettingsTest.Fake,
        carriesAudio: Boolean,
        notices: RingNotices = Recorded(),
    ): CallsController {
        val failures = java.util.concurrent.CopyOnWriteArrayList<Throwable>()
        val before = Thread.getDefaultUncaughtExceptionHandler()
        Thread.setDefaultUncaughtExceptionHandler { _, e -> failures.add(e) }
        try {
            val phone = Phone(settings)
            val prefs = prefs()
            val api = ApiClient({ server })
            val calls = CallsController(
                phone, api, prefs, IdentityGate(probe = { _, _ -> null }, pins = prefs),
                DropinCallClient(phone, api, prefs),
                awaySession = { error("nothing dials at launch") },
                carriesAudio = { carriesAudio },
                notices = { notices },
            )
            Thread.sleep(300)
            assertEquals(emptyList<Throwable>(), failures.toList())
            return calls
        } finally {
            Thread.setDefaultUncaughtExceptionHandler(before)
        }
    }

    @Test fun itStartsWithRingWhenAwayOffTheDefault() {
        val calls = launch(CallsSettingsTest.Fake(), carriesAudio = false)
        assertEquals(false, calls.ringWhenAway.value)
    }

    @Test fun itStartsWithRingWhenAwayOn() {
        val key = ServerCredentials.normalize(server)
        val settings = CallsSettingsTest.Fake()
        settings.map[CallsSettings.RING_AWAY + key] = true
        settings.map[CallsSettings.HOUSE_CALLS + key] = 1
        val calls = launch(settings, carriesAudio = true)
        assertEquals(true, calls.ringWhenAway.value)
    }

    // ── Rings, on that controller ───────────────────────────────────────

    private class Recorded : RingNotices {
        val rung = mutableListOf<String>()
        val cancelled = mutableListOf<String>()
        val missed = mutableListOf<String>()
        override fun ring(ring: Ring, forMs: Long) { rung += ring.callId }
        override fun cancelRing(callId: String) { cancelled += callId }
        override fun missed(callId: String, label: String?) { missed += "$callId $label" }
    }

    private val id = "yMnKy8zNzs_Q0dLT1NXW19jZ2tvc3d7f4OHi4-Tl5uc"
    private val ring = Ring(id, RingFrom("kitchen", "Kitchen"), null)

    /** A private function of the controller's, as its own lines call it. */
    private fun CallsController.call(name: String, vararg args: Any?): Any? =
        CallsController::class.java.declaredMethods.first { it.name == name && it.parameterCount == args.size }
            .apply { isAccessible = true }.invoke(this, *args)

    private fun <T> CallsController.field(name: String): T {
        @Suppress("UNCHECKED_CAST")
        return CallsController::class.java.getDeclaredField(name).apply { isAccessible = true }.get(this) as T
    }

    private fun rungAtHome(seen: Recorded): CallsController {
        val calls = launch(CallsSettingsTest.Fake(), carriesAudio = false, notices = seen)
        calls.call("handle", LineEvent.Rang(ring), server, 6370)
        assertEquals(ring, calls.incoming.value)
        return calls
    }

    @Test fun aHomeRingLostWithItsLineIsSaidAsMissed() {
        val seen = Recorded()
        val calls = rungAtHome(seen)
        // What the line's loop does as a line ends, and Android as it takes the service.
        calls.serviceDestroyed()
        assertEquals(null, calls.incoming.value)
        assertEquals(listOf(id), seen.cancelled)
        assertEquals(listOf("$id Kitchen"), seen.missed)
    }

    @Test fun aHomeRingStoppedOnPurposeGoesQuietly() {
        val seen = Recorded()
        val calls = rungAtHome(seen)
        calls.stopLine()
        assertEquals(null, calls.incoming.value)
        assertEquals(emptyList<String>(), seen.missed)
        calls.serviceDestroyed()
        assertEquals("nothing left to say", emptyList<String>(), seen.missed)
    }

    @Test fun aHomeRingWithNoWordOfItsEndIsSaidAsMissedAfterItsTime() {
        val seen = Recorded()
        val calls = rungAtHome(seen)
        calls.call("endUnheard", ring, false)
        assertEquals(null, calls.incoming.value)
        assertEquals(listOf("$id Kitchen"), seen.missed)
    }

    /** The person pressed Answer and the house hasn't replied yet. */
    private fun CallsController.pressed() {
        val answering = CallsController::class.java.declaredClasses.first { it.simpleName == "Answering" }
            .declaredConstructors.first { it.parameterCount == 4 }.apply { isAccessible = true }
            .newInstance(ring, server, ByteArray(32), "SHA256:x")
        setField(this, "answering", answering)
    }

    @Test fun aCallBeingAnsweredIsNotTornDownAtItsTimeNorSaidAsMissed() {
        val seen = Recorded()
        val calls = rungAtHome(seen)
        calls.pressed()
        calls.call("endUnheard", ring, false)
        assertEquals("still up for the house's reply", ring, calls.incoming.value)
        calls.serviceDestroyed()
        assertEquals(null, calls.incoming.value)
        assertEquals(CallsText.AUDIO_FAILED, calls.notice.value)
        assertEquals(emptyList<String>(), seen.missed)
    }

    @Test fun aRingIsHeldAsLongAsItsHouseRings() {
        assertEquals(45_000L, ringWaitMs(0, 45_000))
        assertEquals(45_000L, ringWaitMs(30, 45_000))
        assertEquals(125_000L, ringWaitMs(120, 45_000))
        assertEquals(305_000L, ringWaitMs(9_999, 45_000))
        val machine = RingLineMachine("phone", "SHA256:x", ByteArray(32))
        machine.onText("""{"type":"challenge","challenge":"ZGVmZ2hpamtsbW5vcHFyc3R1dnd4eXp7fH1-f4CBgoM"}""")
        machine.onText("""{"type":"listening","calls":1,"ring_timeout_sec":120}""")
        assertEquals(120, machine.ringTimeoutSec)
    }

    @Test fun aCallAnsweredElsewhereBeforeTheHandoverIsSaidSo() {
        val seen = Recorded()
        val calls = launch(CallsSettingsTest.Fake(), carriesAudio = false, notices = seen)
        val machine = RingLineMachine("phone", "SHA256:x", ByteArray(32))
        machine.onText("""{"type":"challenge","challenge":"ZGVmZ2hpamtsbW5vcHFyc3R1dnd4eXp7fH1-f4CBgoM"}""")
        machine.onText("""{"type":"listening","calls":1}""")
        setField(calls, "line", RingLineClient(okhttp3.OkHttpClient(), okhttp3.Request.Builder().url(server).build(), machine) {})
        calls.field<MutableStateFlow<Boolean>>("_listening").value = true
        // Rung from away; the home line, which never held it, hears it end.
        calls.call("onAwayEvent", AwayCallEvent.Rang(ring), NoLink, server)
        machine.onText("""{"type":"ring_cancel","call_id":"$id","reason":"answered_elsewhere"}""")
        calls.call("dropAwayRing", null, true)
        assertEquals(null, calls.incoming.value)
        assertEquals(CallsText.cancelled("answered_elsewhere"), calls.notice.value)
        assertEquals("not missed", emptyList<String>(), seen.missed)
    }

    private fun CallsController.houseCancels(reason: String = "timeout") =
        call("handle", LineEvent.Cancelled(id, reason), server, 6370)

    @Test fun aCallDeclinedHereIsNotMissedWhenTheHouseCancelsIt() {
        val seen = Recorded()
        val calls = rungAtHome(seen)
        calls.decline(id)
        calls.houseCancels()
        assertEquals(emptyList<String>(), seen.missed)
    }

    @Test fun aRoomThatHungUpAfterAnswerWasPressedIsNotAMissedCall() {
        val seen = Recorded()
        val calls = rungAtHome(seen)
        calls.pressed()
        calls.houseCancels("caller_ended")
        assertEquals(null, calls.incoming.value)
        assertEquals(CallsText.AUDIO_FAILED, calls.notice.value)
        assertEquals(emptyList<String>(), seen.missed)
    }

    @Test fun anAnswerThatCantGoSaysWhyAndKeepsTheRing() {
        val calls = rungAtHome(Recorded())
        assertEquals("no line to send it on", false, calls.answer(id))
        assertEquals(CallsText.AUDIO_FAILED, calls.notice.value)
        assertEquals(ring, calls.incoming.value)
    }

    @Test fun aShortDropKeepsTheRingAndTheLineTakesItUpAgain() {
        val seen = Recorded()
        val calls = rungAtHome(seen)
        assertEquals(true, calls.call("holdHomeRing"))
        assertEquals("still up", ring, calls.incoming.value)
        val machine = RingLineMachine("phone", "SHA256:x", ByteArray(32))
        machine.onText("""{"type":"challenge","challenge":"ZGVmZ2hpamtsbW5vcHFyc3R1dnd4eXp7fH1-f4CBgoM"}""")
        machine.onText("""{"type":"listening","calls":1}""")
        setField(calls, "line", RingLineClient(okhttp3.OkHttpClient(), okhttp3.Request.Builder().url(server).build(), machine) {})
        calls.call("handle", LineEvent.Listening, server, 6370)
        assertEquals(null, calls.field<String?>("heldRing"))
        assertEquals(true, machine.answer(id) != null)
        assertEquals(emptyList<String>(), seen.missed)
    }

    @Test fun aRingOfTheAppsListenMovesToTheRingOnlyLinkThatReplacedIt() {
        val seen = Recorded()
        val calls = launch(CallsSettingsTest.Fake(), carriesAudio = false, notices = seen)
        val replacing = AwayRingLink(open = { NoLink }, keep = { true }, onEvent = {}, inCall = { false })
        val newLink = object : CallLink by NoLink {}
        setField(replacing, "current", newLink)
        setField(calls, "awayLink", replacing)
        calls.call("onAwayEvent", AwayCallEvent.Rang(ring), NoLink, server)
        calls.call("dropAwayRing", NoLink, true)
        assertEquals(ring, calls.incoming.value)
        assertEquals(emptyList<String>(), seen.missed)
    }

    @Test fun aDeclineAfterAnswerLeavesNothingBeingAnswered() {
        val calls = rungAtHome(Recorded())
        calls.pressed()
        calls.decline(id)
        assertEquals(null, calls.field<Any?>("answering"))
    }

    private object NoLink : CallLink {
        override suspend fun call(request: kotlinx.serialization.json.JsonObject):
            kotlinx.coroutines.channels.ReceiveChannel<com.domovoi.app.away.HouseReply> = error("nothing is asked")
        override val isOpen: Boolean get() = true
        override fun close() = Unit
    }
}
