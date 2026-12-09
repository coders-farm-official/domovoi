package com.domovoi.app.ui.screens.home

import com.domovoi.app.net.DomovoiJson
import com.domovoi.app.ui.screens.settings.SettingsGroup
import com.domovoi.app.ui.screens.settings.SettingsSection
import com.domovoi.app.ui.screens.settings.dashboardSettingsUrl
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The guest Wi-Fi card on Home (1.6.0, web GuestWifiHomeCard): asked for
 * only by a paired phone that isn't a shared screen, shown only when the
 * house has one, and set on the dashboard (Settings → Household → Guest
 * Wi-Fi).
 */
class GuestWifiCardTest {
    private fun doc(json: String) = DomovoiJson.decodeFromString(GuestWifiDoc.serializer(), json)

    @Test fun onlyAPairedPhoneThatIsntASharedScreenAsks() {
        assertTrue(guestWifiAsked(paired = true, shared = false))
        assertFalse(guestWifiAsked(paired = false, shared = false))
        assertFalse(guestWifiAsked(paired = true, shared = true))
    }

    @Test fun theCardShowsOnlyWhenTheHouseHasOne() {
        val set = doc(
            """{"configured":true,"card":{"ssid":"Guests","security":"WPA2","security_label":"WPA2","hidden":false,
               "password":"hunter2hunter","broken":false,"qr_text":"WIFI:T:WPA;S:Guests;P:hunter2hunter;;",
               "qr":["#######.","#.....#.","#######."],"updated_at":"2026-12-03T10:00:00Z"}}""",
        )
        val card = guestWifiShown(set)!!
        assertEquals("Guests", card.ssid)
        assertEquals("hunter2hunter", card.password)
        assertEquals(3, guestWifiQr(card).size)
        assertNull(guestWifiShown(doc("""{"configured":false,"card":null}""")))
        assertNull(guestWifiShown(null))
        // An open network: no password; a broken one says so.
        val open = guestWifiShown(doc("""{"configured":true,"card":{"ssid":"Guests","password":null,"qr":["#"]}}"""))!!
        assertNull(open.password)
        val broken = guestWifiShown(doc("""{"configured":true,"card":{"ssid":"Guests","broken":true,"password":null,"qr":null}}"""))!!
        assertTrue(broken.broken)
        assertTrue(guestWifiQr(broken).isEmpty())
        assertTrue(GUEST_WIFI_BROKEN.contains("Settings → Household → Guest Wi-Fi"))
    }

    @Test fun aCodeThatCantBeDrawnIsLeftOut() {
        for (qr in listOf(listOf("##", "#"), listOf("#x"), emptyList())) {
            assertTrue(guestWifiQr(GuestWifiCardDoc(ssid = "Guests", qr = qr)).isEmpty())
        }
    }

    @Test fun settingsOpensTheDashboardsGuestWifi() {
        val s = SettingsSection.named("guest-wifi")!!
        assertEquals(SettingsSection.GuestWifi, s)
        assertEquals(SettingsGroup.Household, s.group)
        assertEquals("Guest Wi-Fi", s.label)
        assertEquals("http://192.168.1.20:6369/#settings/guest-wifi", dashboardSettingsUrl("http://192.168.1.20:6369", s.dashboard))
    }
}
