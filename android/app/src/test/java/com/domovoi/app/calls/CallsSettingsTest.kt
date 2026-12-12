package com.domovoi.app.calls

import android.content.SharedPreferences
import com.domovoi.app.data.ServerCredentials
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** R8-ANDROID-CALLS-3 (off stops the service) and -4 (forget deletes the opt-ins). */
class CallsSettingsTest {
    private class Fake : SharedPreferences {
        val map = LinkedHashMap<String, Any?>()
        override fun getAll(): MutableMap<String, *> = map
        override fun getString(k: String, d: String?) = map[k] as? String ?: d
        override fun getStringSet(k: String, d: MutableSet<String>?) = d
        override fun getInt(k: String, d: Int) = map[k] as? Int ?: d
        override fun getLong(k: String, d: Long) = map[k] as? Long ?: d
        override fun getFloat(k: String, d: Float) = map[k] as? Float ?: d
        override fun getBoolean(k: String, d: Boolean) = map[k] as? Boolean ?: d
        override fun contains(k: String) = k in map
        override fun registerOnSharedPreferenceChangeListener(l: SharedPreferences.OnSharedPreferenceChangeListener?) = Unit
        override fun unregisterOnSharedPreferenceChangeListener(l: SharedPreferences.OnSharedPreferenceChangeListener?) = Unit
        override fun edit(): SharedPreferences.Editor = object : SharedPreferences.Editor {
            val pending = LinkedHashMap<String, Any?>()
            val removed = HashSet<String>()
            override fun putString(k: String, v: String?) = apply { pending[k] = v }
            override fun putStringSet(k: String, v: MutableSet<String>?) = apply { pending[k] = v }
            override fun putInt(k: String, v: Int) = apply { pending[k] = v }
            override fun putLong(k: String, v: Long) = apply { pending[k] = v }
            override fun putFloat(k: String, v: Float) = apply { pending[k] = v }
            override fun putBoolean(k: String, v: Boolean) = apply { pending[k] = v }
            override fun remove(k: String) = apply { removed += k }
            override fun clear() = apply { map.clear() }
            override fun commit(): Boolean { removed.forEach(map::remove); map.putAll(pending); return true }
            override fun apply() { commit() }
        }
    }

    private val home = ServerCredentials.normalize("http://192.168.1.20:6369")
    private val cabin = ServerCredentials.normalize("http://10.0.0.5:6369")

    @Test fun forgettingAServerDeletesItsOptInsAndNotothers() {
        val s = Fake()
        for (k in listOf(home, cabin)) {
            s.edit().putBoolean(CallsSettings.RING_HOME + k, true).putBoolean(CallsSettings.RING_AWAY + k, true)
                .putBoolean(CallsSettings.REGISTERED + k, true).putString(CallsSettings.HALTED + k, "x")
                .putInt(CallsSettings.HOUSE_CALLS + k, 1).putString(CallsSettings.ROOMS + k, "[]")
                .putString(CallsSettings.STUN + k, "stun:a").apply()
        }
        CallsSettings.forget(s, home)
        assertTrue(s.map.keys.none { it.endsWith("|$home") || it.endsWith(home) })
        assertEquals(7, s.map.keys.count { it.endsWith(cabin) })
        // Turning calls on again later starts from off.
        assertFalse(s.getBoolean(CallsSettings.RING_HOME + home, false))
    }

    @Test fun aLeftoverLatchFromAnOlderBuildIsCleared() {
        val s = Fake()
        s.edit().putString(CallsSettings.HALTED + home, "stopped").apply()
        CallsSettings.clearStaleLatch(s, home)
        assertFalse(s.contains(CallsSettings.HALTED + home))
    }

    @Test fun turningRingWhenAwayOffStopsTheServiceWhenNothingElseNeedsIt() {
        assertEquals(CallsSettings.ServiceStep.STOP, CallsSettings.afterRingWhenAway(on = false, mayRun = false))
        // The home line still needs it: the service stays.
        assertEquals(CallsSettings.ServiceStep.LEAVE, CallsSettings.afterRingWhenAway(on = false, mayRun = true))
        assertEquals(CallsSettings.ServiceStep.START, CallsSettings.afterRingWhenAway(on = true, mayRun = true))
    }
}
