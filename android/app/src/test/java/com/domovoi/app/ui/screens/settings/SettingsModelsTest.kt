package com.domovoi.app.ui.screens.settings

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The Settings screen has the dashboard's groups and names; what only an
 * admin changes on the server is handed off to the dashboard with a deep
 * link built from the connected server's base URL (web/static/index.html
 * routes on `location.hash`, so `#settings/<section>` lands on it).
 */
class SettingsModelsTest {

    @Test fun settingsHasTheDashboardsGroupsAndNames() {
        // The web's regroup (2026-10-21), and the nav regroup: "Rooms &
        // devices" is Household and holds People; App layout is in System.
        assertEquals(
            listOf("Household", "Voice", "Chat & AI", "Privacy", "System"),
            SettingsGroup.entries.map { it.label },
        )
        assertEquals(
            listOf(
                listOf("Rooms", "People", "Phones & browsers", "Guest Wi-Fi", "Music mix", "Printers & scanners",
                    "Phone calendars", "Calls", "Admin on this phone"),
                listOf("Wake words", "Voices", "Greetings"),
                listOf("Models", "Chat"),
                listOf("Internet", "Keep voice history", "Command recordings"),
                listOf("About & updates", "Health", "App layout", "Advanced"),
            ),
            SettingsGroup.entries.map { g -> sectionsOf(g).map { it.label } },
        )
    }

    @Test fun aSharedScreenLeavesPeopleOutOfSettingsToo() {
        assertEquals(
            listOf("Rooms", "Phones & browsers", "Guest Wi-Fi", "Music mix", "Printers & scanners"),
            sectionsOf(SettingsGroup.Household, shared = true).map { it.label },
        )
        assertEquals(SettingsSection.People, searchSettings("people").first())
        assertTrue(SettingsSection.People !in searchSettings("people", shared = true))
        // A link to People on the kitchen tablet opens Household, without it.
        assertEquals(SettingsPlace.Section(SettingsSection.People), placeOf("people"))
        assertEquals(SettingsPlace.Group(SettingsGroup.Household), placeOf("people", shared = true))
        // Every other section is shown on a shared screen as before.
        SettingsGroup.entries.filter { it != SettingsGroup.Household }
            .forEach { assertEquals(sectionsOf(it), sectionsOf(it, shared = true)) }
    }

    @Test fun theOldGroupKeyStillLands() {
        assertEquals("household", SettingsGroup.Household.key)
        assertEquals(SettingsPlace.Group(SettingsGroup.Household), placeOf("group:rooms-and-devices"))
        assertEquals(SettingsPlace.Group(SettingsGroup.Household), placeOf("group:household"))
        assertEquals(SettingsPlace.Group(SettingsGroup.Household), placeOf("rooms-and-devices"))
        assertEquals(SettingsPlace.Group(SettingsGroup.Household), placeOf("household"))
        // A section's old key still wins over a group of the same name.
        assertEquals(SettingsPlace.Section(SettingsSection.Voices), placeOf("voice"))
        assertEquals("group:household", placeOf("group:rooms-and-devices").key)
    }

    @Test fun whatOnlyTheDashboardChangesOpensItThereInWordsEveryDashboardKnows() {
        // The app has no admin session, and a 1.5.0 phone may talk to a
        // 1.4.x server: every target is a word every dashboard version
        // understands. Command recordings opens at `recordings`, not its own
        // key: a 1.4.x dashboard has no `command-recordings`, and a 1.5.0
        // one redirects `recordings` there. Guest Wi-Fi (1.6.0) is only on a
        // 1.6.0 dashboard: it exists only where the house can set one.
        assertEquals(
            mapOf("guest-wifi" to "guest-wifi", "wake-words" to "wake-words", "greetings" to "greetings", "models" to "models",
                "internet" to "internet", "command-recordings" to "recordings", "advanced" to "configuration"),
            SettingsSection.entries.filter { it.dashboard != null }.associate { it.key to it.dashboard },
        )
        assertEquals(
            "http://192.168.1.20:6369/#settings/configuration",
            dashboardSettingsUrl("http://192.168.1.20:6369/", SettingsSection.Advanced.dashboard),
        )
    }

    @Test fun aLinkNamesASectionByItsKeyOrTheKeyItHadBefore() {
        // ui/shell: Route.Satellites opens "rooms", Route.Containers
        // "health"; Home's "edit the bar" opens "app-layout". The tab keys
        // from before the regroup still land.
        val routeKey = { r: com.domovoi.app.ui.shell.Route -> com.domovoi.app.ui.shell.settingsTabFor(r) }
        assertEquals(SettingsSection.Rooms, SettingsSection.named(routeKey(com.domovoi.app.ui.shell.Route.Satellites)))
        assertEquals(SettingsSection.Health, SettingsSection.named(routeKey(com.domovoi.app.ui.shell.Route.Containers)))
        assertEquals(SettingsSection.People, SettingsSection.named(routeKey(com.domovoi.app.ui.shell.Route.People)))
        assertEquals(SettingsSection.AppLayout, SettingsSection.named("app-layout"))
        assertEquals(SettingsSection.AppLayout, SettingsSection.named("phonebar"))
        assertEquals(SettingsSection.Rooms, SettingsSection.named("satellites"))
        assertEquals(SettingsSection.PhonesAndBrowsers, SettingsSection.named("connection"))
        assertEquals(SettingsSection.Voices, SettingsSection.named("voice"))
        assertEquals(SettingsSection.Advanced, SettingsSection.named("server"))
        // "Voice history" until 1.5.0, and "recordings" before that.
        assertEquals(SettingsSection.CommandRecordings, SettingsSection.named("command-recordings"))
        assertEquals(SettingsSection.CommandRecordings, SettingsSection.named("voice-history"))
        assertEquals(SettingsSection.CommandRecordings, SettingsSection.named("recordings"))
        assertEquals(SettingsPlace.Section(SettingsSection.CommandRecordings), placeOf("voice-history"))
        assertNull(SettingsSection.named(null))
        assertNull(SettingsSection.named("nonsense"))
        val keys = SettingsSection.entries.flatMap { listOf(it.key) + it.aliases }
        assertEquals(keys.size, keys.toSet().size)
    }

    @Test fun backStepsOutOneLevel() {
        assertEquals(SettingsPlace.Index, placeOf(""))
        assertEquals(SettingsPlace.Group(SettingsGroup.Voice), placeOf("group:voice"))
        // "voice" is the old key of the phone's Voice tab: a link to it opens Voices.
        assertEquals(SettingsPlace.Section(SettingsSection.Voices), placeOf("voice"))
        assertEquals("group:voice", SettingsPlace.Group(SettingsGroup.Voice).key)
        assertEquals(SettingsPlace.Section(SettingsSection.WakeWords), placeOf("wake-words"))
        assertEquals(SettingsPlace.Group(SettingsGroup.Voice), placeOf("wake-words").up())
        assertEquals(SettingsPlace.Index, placeOf("group:voice").up())
        assertNull(placeOf("").up())
    }

    @Test fun searchJumpsStraightToASection() {
        assertEquals(SettingsSection.WakeWords, searchSettings("wake").first())
        assertEquals(SettingsSection.CommandRecordings, searchSettings("command recordings").first())
        assertEquals(SettingsSection.CommandRecordings, searchSettings("recordings").first())
        assertEquals(SettingsSection.CommandRecordings, searchSettings("captures").first())
        assertEquals(SettingsSection.KeepVoiceHistory, searchSettings("keep voice history").first())
        assertEquals(SettingsSection.KeepVoiceHistory, searchSettings("voice history").first())
        assertEquals(SettingsSection.KeepVoiceHistory, searchSettings("retention").first())
        assertEquals(SettingsSection.Rooms, searchSettings("satellite").first())
        assertEquals(SettingsSection.PhonesAndBrowsers, searchSettings("token").first())
        assertEquals(SettingsSection.Printers, searchSettings("printer").first())
        assertEquals(emptyList<SettingsSection>(), searchSettings("  "))
    }

    // NAV-04: what a section holds is found by its own words, not only by
    // the section's name ("quiet" found nothing; quiet hours are a room's).
    @Test fun searchFindsWhatASectionHolds() {
        assertEquals(SettingsSection.Rooms, searchSettings("quiet").first())
        assertEquals(SettingsSection.Rooms, searchSettings("quiet hours").first())
        assertEquals(SettingsSection.Rooms, searchSettings("do not disturb").first())
        assertEquals(SettingsSection.Rooms, searchSettings("intercom").first())
        assertEquals(SettingsSection.People, searchSettings("memories").first())
        assertEquals(SettingsSection.PhonesAndBrowsers, searchSettings("shared screen").first())
        assertEquals(SettingsSection.Voices, searchSettings("pronunciation").first())
        assertEquals(SettingsSection.About, searchSettings("license").first())
        // Still first by its own name.
        assertEquals(SettingsSection.WakeWords, searchSettings("wake").first())
    }

    @Test fun dashboardSettingsUrl_deepLinksToTheConnectedServersSettingsPage() {
        assertEquals("http://192.168.1.10:6369/#settings", dashboardSettingsUrl("http://192.168.1.10:6369"))
        // A trailing slash or stray whitespace from the Connection field is tolerated.
        assertEquals("http://192.168.1.10:6369/#settings", dashboardSettingsUrl("http://192.168.1.10:6369/"))
        assertEquals("https://domovoi.lan/#settings", dashboardSettingsUrl("  https://domovoi.lan/  "))
    }

    @Test fun dashboardSettingsUrl_isNullWithoutAServer() {
        // No server → the "Open the dashboard" button is disabled with a hint.
        assertNull(dashboardSettingsUrl(null))
        assertNull(dashboardSettingsUrl(""))
        assertNull(dashboardSettingsUrl("   "))
        assertNull(dashboardSettingsUrl("/"))
    }
}
