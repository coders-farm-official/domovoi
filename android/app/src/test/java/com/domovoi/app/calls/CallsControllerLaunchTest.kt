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
    private fun launch(settings: CallsSettingsTest.Fake, carriesAudio: Boolean): CallsController {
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
}
