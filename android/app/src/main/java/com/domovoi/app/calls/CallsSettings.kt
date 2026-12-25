package com.domovoi.app.calls

import android.content.SharedPreferences

/**
 * What calls keeps per server in its own settings file ("domovoi-calls"),
 * and what each change to it asks of the foreground service. Pure over
 * [SharedPreferences], so it is unit-tested (CallsSettingsTest).
 */
object CallsSettings {
    const val FILE = "domovoi-calls"
    const val RING_HOME = "ring_home|"
    const val REGISTERED = "registered|"
    /** Older builds latched a failed proof here; nothing writes it now and a
     *  leftover is cleared ([clearStaleLatch]). */
    const val HALTED = "halted|"
    const val RING_AWAY = "ring_away|"
    const val HOUSE_CALLS = "house_calls|"
    const val ROOMS = "away_rooms|"
    const val STUN = "away_stun|"
    const val PORT = "core_port|"

    private val PER_SERVER = listOf(RING_HOME, REGISTERED, HALTED, RING_AWAY, HOUSE_CALLS, ROOMS, STUN, PORT)

    /** Forget a server: its "ring this phone" opt-ins (at home and away) and
     *  every note kept about its calls. [key] is the normalised address. */
    fun forget(settings: SharedPreferences, key: String) {
        if (key.isBlank()) return
        val e = settings.edit()
        PER_SERVER.forEach { e.remove(it + key) }
        e.commit()
    }

    fun clearStaleLatch(settings: SharedPreferences, key: String) {
        if (settings.contains(HALTED + key)) settings.edit().remove(HALTED + key).apply()
    }

    /**
     * "Ring this phone when I'm away" for the server [key]: OFF unless the
     * person turned it on for THIS house and away calling can show. A
     * missing key (a fresh install, or an update from a build that had no
     * switch) is OFF. While off, no away Tor link is opened for ringing.
     */
    fun ringWhenAway(settings: SharedPreferences, key: String, awayCallingShown: Boolean): Boolean =
        settings.getBoolean(RING_AWAY + key, false) && awayCallingShown

    /** What the service must do after "Ring this phone when I'm away" was
     *  turned [on] or off, given whether anything still needs it ([mayRun]).
     *  Turned off with nothing else needing it: the service stops, and its
     *  notification goes with it, at once (R8-ANDROID-CALLS-3). */
    enum class ServiceStep { START, STOP, LEAVE }

    fun afterRingWhenAway(on: Boolean, mayRun: Boolean): ServiceStep = when {
        on && mayRun -> ServiceStep.START
        !mayRun -> ServiceStep.STOP
        else -> ServiceStep.LEAVE
    }
}
