package com.domovoi.app.net

import com.domovoi.app.ui.screens.people.PeopleAdminWords
import com.domovoi.app.ui.screens.people.peopleEditLine
import com.domovoi.app.ui.screens.settings.AdminStanding
import com.domovoi.app.ui.screens.settings.adminStanding
import com.domovoi.app.ui.screens.settings.phoneAdminAvailable
import com.domovoi.app.update.UpdateState
import com.domovoi.app.update.updateHintFor
import com.domovoi.app.update.updateLinkFor
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * A refusal that needs an admin, or a key this phone can't present
 * (core-0204/0205): what the phone says, and the way out it offers in place
 * of a dead end.
 */
class ClaimRefusalRoutesTest {

    private val server = "http://192.168.1.20:6369"
    private val notThisDevice = "only that phone or browser itself, or an admin, can change whose it is"

    @Test fun theOwnersRefusalIsReadAsNotThisDevice() {
        assertEquals(ClaimRefusal.NotThisDevice, claimRefusal(403, notThisDevice))
    }

    @Test fun aVaultThatCantBeReadSaysTryAgainNotTheHousesSentence() {
        val cause = claimKeyCause(ClaimRefusal.NotThisDevice, null, unreadable = true, keyHeld = false, reconnectNeeded = false)
        assertEquals(ClaimKeyCause.Unreadable, cause)
        assertEquals(CLAIM_KEY_UNREADABLE, claimKeyCauseText(cause))
    }

    @Test fun noKeyOrOneTheHouseNoLongerTakesIsTheLostKeyRoute() {
        assertEquals(ClaimKeyCause.Lost, claimKeyCause(ClaimRefusal.NotThisDevice, null, false, keyHeld = false, reconnectNeeded = false))
        assertEquals(ClaimKeyCause.Lost, claimKeyCause(ClaimRefusal.NotThisDevice, null, false, keyHeld = true, reconnectNeeded = true))
        assertEquals(CLAIM_KEY_LOST, claimKeyCauseText(ClaimKeyCause.Lost))
    }

    @Test fun aKeyHeldAndTakenSaysTheHousesOwnSentence() {
        // Nothing the phone knows explains it: the house's words stand.
        assertNull(claimKeyCause(ClaimRefusal.NotThisDevice, null, false, keyHeld = true, reconnectNeeded = false))
        assertNull(claimKeyCauseText(null))
        // Other refusals say nothing about the key.
        assertNull(claimKeyCause(ClaimRefusal.TakenByAnother, ClaimCodes.CLAIMED_ELSEWHERE, false, keyHeld = false, reconnectNeeded = true))
    }

    @Test fun theHousesOwnWordThatTheAppIsTooOldSaysUpdate() {
        val cause = claimKeyCause(ClaimRefusal.Other, ClaimCodes.APP_UPDATE_REQUIRED, false, keyHeld = true, reconnectNeeded = false)
        assertEquals(ClaimKeyCause.UpdateApp, cause)
        assertEquals("Update the Domovoi app to do this.", claimKeyCauseText(cause))
    }

    // ─── device_key_missing (1.5.1: {detail, code, update_app}) ─────────

    private val missingPhone = """{"detail":"This app didn't send the key that proves it's this phone, so the house can't change whose it is. Update the Domovoi app and try again. If it's up to date, an admin can confirm this phone.","code":"device_key_missing","update_app":true}"""
    private val missingBrowser = """{"detail":"This browser didn't send the key that proves it's this browser.","code":"device_key_missing","update_app":false}"""

    @Test fun theHousesKeyMissingCodeIsTheKeyedDevicesRefusal() {
        assertEquals(ClaimRefusal.NotThisDevice, claimRefusal(403, refusalDetail(missingPhone), refusalCode(missingPhone)))
        assertTrue(claimAdminFixes(claimRefusal(403, null, ClaimCodes.DEVICE_KEY_MISSING)))
        assertTrue(refusalUpdateApp(missingPhone))
        assertFalse(refusalUpdateApp(missingBrowser))
        assertFalse(refusalUpdateApp("""{"code":"device_key_missing","update_app":"true"}"""))
        assertFalse(refusalUpdateApp("""{"detail":"x"}"""))
        assertFalse(refusalUpdateApp(null))
    }

    @Test fun keyMissingWithUpdateAppSaysUpdateWhenThePhoneHoldsAReadableKey() {
        val cause = claimKeyCause(ClaimRefusal.NotThisDevice, ClaimCodes.DEVICE_KEY_MISSING,
            unreadable = false, keyHeld = true, reconnectNeeded = false, updateApp = true)
        assertEquals(ClaimKeyCause.UpdateApp, cause)
        assertEquals(CLAIM_UPDATE_APP, claimKeyCauseText(cause))
    }

    @Test fun whatThePhoneKnowsAboutItsOwnKeyComesBeforeUpdateTheApp() {
        // An up-to-date app whose vault can't be read, or whose key is gone,
        // isn't helped by "update the app".
        assertEquals(ClaimKeyCause.Unreadable, claimKeyCause(ClaimRefusal.NotThisDevice, ClaimCodes.DEVICE_KEY_MISSING,
            unreadable = true, keyHeld = false, reconnectNeeded = false, updateApp = true))
        assertEquals(ClaimKeyCause.Lost, claimKeyCause(ClaimRefusal.NotThisDevice, ClaimCodes.DEVICE_KEY_MISSING,
            unreadable = false, keyHeld = false, reconnectNeeded = false, updateApp = true))
        assertEquals(ClaimKeyCause.Lost, claimKeyCause(ClaimRefusal.NotThisDevice, ClaimCodes.DEVICE_KEY_MISSING,
            unreadable = false, keyHeld = true, reconnectNeeded = true, updateApp = false))
    }

    @Test fun keyMissingWithoutUpdateAppAndNothingKnownSaysTheHousesDetail() {
        // The house's sentence stands, with the admin offer beside it.
        assertNull(claimKeyCause(ClaimRefusal.NotThisDevice, ClaimCodes.DEVICE_KEY_MISSING,
            unreadable = false, keyHeld = true, reconnectNeeded = false, updateApp = false))
        assertTrue(claimAdminFixes(ClaimRefusal.NotThisDevice))
        // app_update_required still says update, whatever the phone knows.
        assertEquals(ClaimKeyCause.UpdateApp, claimKeyCause(ClaimRefusal.Other, ClaimCodes.APP_UPDATE_REQUIRED,
            unreadable = true, keyHeld = false, reconnectNeeded = true))
    }

    @Test fun clientUpdateRequiredSaysUpdateTheAppLikeAppUpdateRequired() {
        // The iPhone takes both names; so does this app, whatever the phone knows.
        assertEquals(ClaimKeyCause.UpdateApp, claimKeyCause(ClaimRefusal.Other, "client_update_required",
            unreadable = true, keyHeld = false, reconnectNeeded = true))
        assertEquals(ClaimKeyCause.UpdateApp, claimKeyCause(ClaimRefusal.NotThisDevice, "client_update_required",
            unreadable = false, keyHeld = true, reconnectNeeded = false))
        assertEquals(CLAIM_UPDATE_APP, claimKeyCauseText(claimKeyCause(ClaimRefusal.Other,
            ClaimCodes.CLIENT_UPDATE_REQUIRED, unreadable = false, keyHeld = true, reconnectNeeded = false)))
        // Neither is read as another refusal.
        assertEquals(ClaimRefusal.Other, claimRefusal(403, "x", "client_update_required"))
    }

    @Test fun anAdminGetsPastEveryRefusalButASharedScreenOrAGonePerson() {
        listOf(
            ClaimRefusal.NotThisDevice, ClaimRefusal.NeedsAdmin, ClaimRefusal.CantProve,
            ClaimRefusal.TakenByAnother, ClaimRefusal.NeedsApproval,
        ).forEach { assertTrue(it.name, claimAdminFixes(it)) }
        listOf(ClaimRefusal.SharedScreen, ClaimRefusal.Gone, ClaimRefusal.Other, null)
            .forEach { assertFalse(it?.name ?: "null", claimAdminFixes(it)) }
    }

    @Test fun signInAsAdminIsOfferedOnlyWhereThePhoneCanSignIn() {
        assertTrue(phoneAdminAvailable(shared = false, roomMode = false, server = server))
        assertFalse(phoneAdminAvailable(shared = true, roomMode = false, server = server))
        assertFalse(phoneAdminAvailable(shared = false, roomMode = true, server = server))
        assertFalse(phoneAdminAvailable(shared = false, roomMode = false, server = ""))
    }

    @Test fun theButtonActsAtOnceSignedInAsksTheFingerprintWhenKeptAndThePasswordOtherwise() {
        assertEquals(AdminStanding.Live, adminStanding(AdminSession.State.SignedIn(server, null), server))
        assertEquals(AdminStanding.Kept, adminStanding(AdminSession.State.Kept(server, 1L), "$server/"))
        assertEquals(AdminStanding.SignedOut, adminStanding(AdminSession.State.SignedIn("http://192.168.1.21:6369", null), server))
        assertEquals(AdminStanding.SignedOut, adminStanding(AdminSession.State.SignedOut, server))
    }

    @Test fun inRoomModeTheProfileSendsRenamesToTheDashboardAlone() {
        assertEquals(
            PeopleAdminWords.EDIT_ON_DASHBOARD_ONLY,
            peopleEditLine(AdminSession.State.SignedOut, shared = false, roomMode = true),
        )
        assertEquals(PeopleAdminWords.EDIT_OR_PHONE, peopleEditLine(AdminSession.State.SignedOut, shared = false))
    }

    @Test fun updateTheAppLeadsWhereTheUpdateNoticesDo() {
        assertEquals(
            "https://play.google.com/store/apps/details?id=com.domovoi.app",
            updateLinkFor(UpdateState.StoreManaged("Google Play"), "com.domovoi.app"),
        )
        assertNull(updateLinkFor(UpdateState.StoreManaged("F-Droid"), "com.domovoi.app"))
        assertEquals("Update it from F-Droid.", updateHintFor(UpdateState.StoreManaged("F-Droid")))
        val link = "http://192.168.1.20:6369/join?abi=arm64-v8a&update=1"
        assertEquals(link, updateLinkFor(UpdateState.Available("1.5.2", 261203010, "arm64-v8a", link), "com.domovoi.app"))
        assertNull(updateLinkFor(UpdateState.UpToDate("1.5.1", "1.5.1"), "com.domovoi.app"))
    }
}
