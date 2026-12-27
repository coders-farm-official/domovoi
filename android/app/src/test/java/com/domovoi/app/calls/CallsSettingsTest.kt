package com.domovoi.app.calls

import android.content.SharedPreferences
import com.domovoi.app.data.ServerCredentials
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** R8-ANDROID-CALLS-3 (off stops the service) and -4 (forget deletes the opt-ins). */
class CallsSettingsTest {
    internal class Fake : SharedPreferences {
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

    // ── Security (a): no away Tor link for ringing unless the switch is on for this house ──

    @Test fun ringWhenAwayIsOffWhenTheKeyIsMissingFreshInstallOrUpdatedFromABuildWithNoSwitch() {
        val s = Fake()
        assertFalse(CallsSettings.ringWhenAway(s, home, awayCallingShown = true))
        s.edit().putBoolean(CallsSettings.RING_HOME + home, true).apply()
        assertFalse("ring at home on does not turn the away ring on", CallsSettings.ringWhenAway(s, home, true))
    }

    @Test fun ringWhenAwayIsPerHouseAndNeedsAwayCallingToShow() {
        val s = Fake()
        s.edit().putBoolean(CallsSettings.RING_AWAY + home, true).apply()
        assertTrue(CallsSettings.ringWhenAway(s, home, true))
        assertFalse(CallsSettings.ringWhenAway(s, home, false))
        assertFalse("another house is off", CallsSettings.ringWhenAway(s, ServerCredentials.normalize("http://192.168.1.30:6369"), true))
    }

    @Test fun aServerSwitchAndAnOffSettingBothCloseTheRingOnlyLink() {
        val src = java.io.File(
            listOf("src/main/java", "app/src/main/java").map { java.io.File(it, "com/domovoi/app/calls/CallsController.kt") }.first { it.exists() }.path,
        ).readText()
        val sw = src.substringAfter("if (before != null && before != now) {").substringBefore("ensureRunning()")
        assertTrue("a server switch stops the old house's away link", "stopAwayLink()" in sw)
        val refresh = src.substringAfter("fun refreshSetting() {").substringBefore("\n    }\n")
        assertTrue("an off setting closes it", "if (!_ringWhenAway.value) stopAwayLink()" in refresh)
    }

    @Test fun theServiceAsksIfItIsNeededBeforeAnyNotificationOrLink() {
        fun src(n: String) = java.io.File(
            listOf("src/main/java", "app/src/main/java").map { java.io.File(it, "com/domovoi/app/calls/$n") }.first { it.exists() }.path,
        ).readText()
        val start = src("CallRingService.kt").substringAfter("override fun onStartCommand").substringBefore("return START_STICKY")
        val ask = start.indexOf("calls.serviceNeeded()")
        assertTrue("it asks", ask >= 0)
        val block = start.substring(ask).substringBefore("return START_NOT_STICKY")
        assertTrue("and stops without being sticky", start.substring(ask).contains("return START_NOT_STICKY"))
        // A system restart (null intent): no notification. A start through
        // startForegroundService: startForeground first, then removed.
        val nullBranch = block.substringAfter("if (intent == null) {").substringBefore("} else {")
        assertTrue(nullBranch.contains("stopSelf()") && !nullBranch.contains("goForeground("))
        val intentBranch = block.substringAfter("} else {")
        val fg = intentBranch.indexOf("goForeground(")
        val rm = intentBranch.indexOf("STOP_FOREGROUND_REMOVE")
        val stop = intentBranch.indexOf("stopSelf()")
        assertTrue("foreground, then removed, then stopped", fg in 0 until rm && rm < stop)
        for (later in listOf("calls.startLine()", "calls.startAwayLink()")) {
            assertTrue("$later comes after the check", start.indexOf(later) > ask)
        }
        val c = src("CallsController.kt")
        val needed = c.substringAfter("fun serviceNeeded(): Boolean {").substringBefore("\n    }\n")
        assertTrue(needed.indexOf("refreshSetting()") in 0 until needed.indexOf("mayRunService()"))
    }
}
