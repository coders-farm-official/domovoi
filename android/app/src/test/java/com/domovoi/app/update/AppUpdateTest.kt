package com.domovoi.app.update

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * "Domovoi 1.0.1 is available from your server" (update/AppUpdate.kt):
 * when this phone hears about a newer app, which APK it is pointed at, and
 * when it never hears about one (a Play install, a debug build, another key).
 */
class AppUpdateTest {
    private val releaseCert = "29" + "6b".repeat(31)
    private val joinUrl = "http://192.168.1.20:6370/join"
    /** The server the phone asked: the dashboard, on the join page's host. */
    private val server = "http://192.168.1.20:6369"

    private fun install(
        code: Long = 26101501,
        name: String = "1.0.0-rc1",
        debuggable: Boolean = false,
        installer: String? = "com.google.android.packageinstaller",
        certs: Set<String> = setOf(releaseCert),
        abis: List<String> = listOf("arm64-v8a", "armeabi-v7a", "armeabi"),
    ) = ThisInstall(code, name, debuggable, installer, certs, abis)

    private fun offer(
        code: Long = 26110101,
        name: String = "1.0.1",
        ready64: Boolean = true,
        ready32: Boolean = true,
        cert: String? = releaseCert,
        join: String? = joinUrl,
    ) = AppOffer(
        joinUrl = join,
        server = server,
        release = OfferedRelease(versionName = name, versionCode = code, certSha256 = cert),
        apks = listOf(
            OfferedApk("arm64-v8a", "domovoi-$name-arm64-v8a.apk", 80_000_000, ready64),
            OfferedApk("armeabi-v7a", "domovoi-$name-armeabi-v7a.apk", 48_000_000, ready32),
        ),
    )

    // ── version compare ─────────────────────────────────────────────────

    @Test fun onlyAHigherVersionCodeIsNewer() {
        assertTrue(AppUpdate.isNewer(26110101, 26101501))
        assertFalse(AppUpdate.isNewer(26101501, 26101501))
        assertFalse(AppUpdate.isNewer(26100101, 26101501))
    }

    @Test fun theSameOrAnOlderReleaseIsUpToDate() {
        val same = AppUpdate.decide(install(), offer(code = 26101501, name = "1.0.0-rc1"))
        assertEquals(UpdateState.UpToDate("1.0.0-rc1", "1.0.0-rc1"), same)
        assertEquals("Up to date: Domovoi 1.0.0-rc1, the release your server offers.", AppUpdate.aboutText(same))
        val older = AppUpdate.decide(install(code = 26120101, name = "1.0.2"), offer())
        assertEquals("Up to date: this phone has Domovoi 1.0.2; your server offers 1.0.1.", AppUpdate.aboutText(older))
        assertFalse(AppUpdate.shows(older, null))
    }

    @Test fun theRc2SchemeGoesUpByVersionCodeAlone() {
        // 1.0.0-rc2 (26101602) < 1.0.0 < 1.0.1. As text "1.0.0-rc2" sorts
        // after "1.0.0"; the notice never compares names, only versionCode.
        val rc2 = install(code = 26101602, name = "1.0.0-rc2")
        assertTrue(AppUpdate.decide(rc2, offer(code = 26101501, name = "1.0.0-rc1")) is UpdateState.UpToDate)
        assertTrue(AppUpdate.decide(rc2, offer(code = 26101602, name = "1.0.0-rc2")) is UpdateState.UpToDate)
        assertEquals(
            UpdateState.Available("1.0.0", 26102401, "arm64-v8a", "$joinUrl?abi=arm64-v8a&update=1"),
            AppUpdate.decide(rc2, offer(code = 26102401, name = "1.0.0")),
        )
        val final = install(code = 26102401, name = "1.0.0")
        assertTrue(AppUpdate.decide(final, offer(code = 26101602, name = "1.0.0-rc2")) is UpdateState.UpToDate)
        assertTrue(AppUpdate.decide(final, offer(code = 26110101, name = "1.0.1")) is UpdateState.Available)
    }

    @Test fun theRc3SchemeGoesUpByVersionCodeAlone() {
        // 1.0.0-rc2 (26101602) < 1.0.0-rc3 (26102001) < 1.0.0. An rc2 phone
        // hears about rc3; an rc3 phone hears about 1.0.0, not rc2 or rc3.
        val rc2 = install(code = 26101602, name = "1.0.0-rc2")
        assertEquals(
            UpdateState.Available("1.0.0-rc3", 26102001, "arm64-v8a", "$joinUrl?abi=arm64-v8a&update=1"),
            AppUpdate.decide(rc2, offer(code = 26102001, name = "1.0.0-rc3")),
        )
        val rc3 = install(code = 26102001, name = "1.0.0-rc3")
        assertTrue(AppUpdate.decide(rc3, offer(code = 26101602, name = "1.0.0-rc2")) is UpdateState.UpToDate)
        assertTrue(AppUpdate.decide(rc3, offer(code = 26102001, name = "1.0.0-rc3")) is UpdateState.UpToDate)
        assertEquals(
            UpdateState.Available("1.0.0", 26102401, "arm64-v8a", "$joinUrl?abi=arm64-v8a&update=1"),
            AppUpdate.decide(rc3, offer(code = 26102401, name = "1.0.0")),
        )
        val final = install(code = 26102401, name = "1.0.0")
        assertTrue(AppUpdate.decide(final, offer(code = 26102001, name = "1.0.0-rc3")) is UpdateState.UpToDate)
    }

    // ── per-ABI versionCodes (base*10 + digit), reproducible builds ─────

    private fun perAbiOffer(base: Long, name: String, ready64: Boolean = true) = AppOffer(
        joinUrl = joinUrl,
        server = server,
        release = OfferedRelease(versionName = name, versionCode = base * 10, certSha256 = releaseCert),
        apks = listOf(
            OfferedApk("arm64-v8a", "domovoi-$name-arm64-v8a.apk", 80_000_000, ready64, base * 10 + 2),
            OfferedApk("armeabi-v7a", "domovoi-$name-armeabi-v7a.apk", 48_000_000, true, base * 10 + 1),
        ),
    )

    @Test fun thePhonesOnTheLastEightDigitReleaseSeeTheFirstPerAbiOne() {
        // 1.2.0 (26111301) to the first release with per-ABI codes.
        val old = install(code = 26111301, name = "1.2.0")
        assertEquals(
            UpdateState.Available("1.3.0", 261201012, "arm64-v8a", "$joinUrl?abi=arm64-v8a&update=1"),
            AppUpdate.decide(old, perAbiOffer(26120101, "1.3.0")),
        )
        val old32 = install(code = 26111301, name = "1.2.0", abis = listOf("armeabi-v7a", "armeabi"))
        assertEquals(261201011, (AppUpdate.decide(old32, perAbiOffer(26120101, "1.3.0")) as UpdateState.Available).versionCode)
    }

    @Test fun thePickedApksOwnCodeDecides() {
        val arm64 = install(code = 261201012, name = "1.3.0")
        assertTrue(AppUpdate.decide(arm64, perAbiOffer(26120101, "1.3.0")) is UpdateState.UpToDate)
        assertTrue(AppUpdate.decide(arm64, perAbiOffer(26112001, "1.2.5")) is UpdateState.UpToDate)
        assertEquals(
            UpdateState.Available("1.3.1", 261203012, "arm64-v8a", "$joinUrl?abi=arm64-v8a&update=1"),
            AppUpdate.decide(arm64, perAbiOffer(26120301, "1.3.1")),
        )
        // Not on the server yet: the notice carries the APK's own code too.
        assertEquals(
            UpdateState.NotOnServer("1.3.1", 261203012),
            AppUpdate.decide(arm64, perAbiOffer(26120301, "1.3.1", ready64 = false)),
        )
    }

    @Test fun thirtyTwoBitAppOnASixtyFourBitPhoneIsNotToldItsOwnReleaseIsNew() {
        // Someone installed the 32-bit APK of 1.3.0 on a 64-bit phone: the
        // 64-bit APK of the same release is one higher, not an update.
        val armeabi = install(code = 261201011, name = "1.3.0")
        assertTrue(AppUpdate.decide(armeabi, perAbiOffer(26120101, "1.3.0")) is UpdateState.UpToDate)
        assertTrue(AppUpdate.decide(armeabi, perAbiOffer(26120301, "1.3.1")) is UpdateState.Available)
    }

    @Test fun aServerOnAnEightDigitReleaseIsStillComparedByItsReleaseCode() {
        // A per-ABI install, a server that still offers 1.2.0: up to date.
        val arm64 = install(code = 261201012, name = "1.3.0")
        assertTrue(AppUpdate.decide(arm64, offer(code = 26111301, name = "1.2.0")) is UpdateState.UpToDate)
    }

    @Test fun aNewerReleaseOnTheServerIsAvailableWithItsJoinPage() {
        val state = AppUpdate.decide(install(), offer())
        assertEquals(
            UpdateState.Available("1.0.1", 26110101, "arm64-v8a", "$joinUrl?abi=arm64-v8a&update=1"),
            state,
        )
        assertTrue(AppUpdate.shows(state, null))
        assertEquals("Domovoi 1.0.1 is available from your server.", AppUpdate.noticeText(state))
    }

    @Test fun noReleaseOrNoAnswerSaysNothingOutsideAbout() {
        for (o in listOf(null, AppOffer(release = null), offer(code = 0), offer(name = ""))) {
            val state = AppUpdate.decide(install(), o)
            assertFalse("$o", AppUpdate.shows(state, null))
            assertNull(AppUpdate.noticeText(state))
        }
        assertEquals(UpdateState.NoRelease, AppUpdate.decide(install(), AppOffer(release = null)))
        assertEquals(UpdateState.Unknown, AppUpdate.decide(install(), null))
    }

    // ── never for Play, a debug build, or another key ───────────────────

    @Test fun aPlayInstallNeverHearsOfIt() {
        val state = AppUpdate.decide(install(installer = "com.android.vending"), offer())
        assertEquals(UpdateState.StoreManaged("Google Play"), state)
        assertFalse(AppUpdate.shows(state, null))
        assertEquals("Installed from Google Play, which keeps it up to date.", AppUpdate.aboutText(state))
    }

    @Test fun anFDroidInstallIsLeftToFDroid() {
        for (who in listOf("org.fdroid.fdroid", "org.fdroid.fdroid.privileged", "org.fdroid.basic", "com.looker.droidify", "com.machiav3lli.fdroid")) {
            val state = AppUpdate.decide(install(installer = who), offer())
            assertEquals(who, UpdateState.StoreManaged("F-Droid"), state)
            assertTrue(who, AppUpdate.isStoreManaged(who))
            assertFalse(who, AppUpdate.shows(state, null))
            assertEquals("Installed from F-Droid, which keeps it up to date.", AppUpdate.aboutText(state))
        }
    }

    @Test fun anyOtherInstallerOrNoneStillDoes() {
        for (who in listOf(null, "com.google.android.packageinstaller", "com.android.packageinstaller", "com.android.shell")) {
            assertFalse(who, AppUpdate.isStoreManaged(who))
            assertTrue(who, AppUpdate.decide(install(installer = who), offer()) is UpdateState.Available)
        }
    }

    @Test fun aDebugBuildSaysSoAndIsNeverComparedWithAReleaseBuild() {
        val state = AppUpdate.decide(install(debuggable = true, certs = setOf("de".repeat(32))), offer())
        assertEquals(UpdateState.DebugBuild, state)
        assertFalse(AppUpdate.shows(state, null))
        assertTrue(AppUpdate.aboutText(state).startsWith("Debug build"))
        // Even a debug build that somehow carries the release key.
        assertEquals(UpdateState.DebugBuild, AppUpdate.decide(install(debuggable = true), offer()))
    }

    @Test fun aCopySignedByAnotherKeyIsNotPointedAtARelease() {
        val state = AppUpdate.decide(install(certs = setOf("ab".repeat(32))), offer())
        assertEquals(UpdateState.OtherKey("1.0.1"), state)
        assertFalse(AppUpdate.shows(state, null))
        assertTrue(AppUpdate.aboutText(state).contains("can't install over it"))
        // A rotated key: the release cert anywhere in this install's lineage counts.
        val rotated = install(certs = setOf("ab".repeat(32), releaseCert))
        assertTrue(AppUpdate.decide(rotated, offer()) is UpdateState.Available)
        // Upper-case hex from a server is the same certificate.
        assertTrue(AppUpdate.decide(install(), offer(cert = releaseCert.uppercase())) is UpdateState.Available)
    }

    @Test fun unknownCertificatesDoNotHideTheNotice() {
        assertTrue(AppUpdate.decide(install(), offer(cert = null)) is UpdateState.Available)
        assertTrue(AppUpdate.decide(install(certs = emptySet()), offer()) is UpdateState.Available)
    }

    // ── which APK ───────────────────────────────────────────────────────

    @Test fun aSixtyFourBitPhoneGetsTheSixtyFourBitApp() {
        val state = AppUpdate.decide(install(), offer()) as UpdateState.Available
        assertEquals("arm64-v8a", state.abi)
    }

    @Test fun aThirtyTwoBitPhoneGetsTheThirtyTwoBitApp() {
        val state = AppUpdate.decide(install(abis = listOf("armeabi-v7a", "armeabi")), offer()) as UpdateState.Available
        assertEquals("armeabi-v7a", state.abi)
        assertEquals("$joinUrl?abi=armeabi-v7a&update=1", state.link)
    }

    @Test fun anX86ChromebookThatRunsArmAppsGetsTheArmOne() {
        val state = AppUpdate.decide(install(abis = listOf("x86_64", "x86", "arm64-v8a", "armeabi-v7a")), offer())
        assertEquals("arm64-v8a", (state as UpdateState.Available).abi)
    }

    @Test fun aPhoneTheReleaseHasNothingForHearsNothing() {
        val state = AppUpdate.decide(install(abis = listOf("x86_64", "x86")), offer())
        assertEquals(UpdateState.NoApkForThisPhone("1.0.1"), state)
        assertFalse(AppUpdate.shows(state, null))
    }

    @Test fun aSixtyFourBitPhoneIsNotMovedToTheThirtyTwoBitApp() {
        val state = AppUpdate.decide(install(), offer(ready64 = false, ready32 = true))
        assertEquals(UpdateState.NotOnServer("1.0.1", 26110101), state)
    }

    @Test fun pickApkFollowsThePhonesOwnOrder() {
        val apks = offer().apks
        assertEquals("armeabi-v7a", AppUpdate.pickApk(listOf("armeabi-v7a", "arm64-v8a"), apks)?.abi)
        assertNull(AppUpdate.pickApk(emptyList(), apks))
        assertNull(AppUpdate.pickApk(listOf("arm64-v8a"), emptyList()))
        // An ABI a release never carries is never picked, whatever the server lists.
        assertNull(AppUpdate.pickApk(listOf("x86_64"), listOf(OfferedApk("x86_64", "x.apk", 1, true))))
    }

    // ── not on the server yet ───────────────────────────────────────────

    @Test fun aReleaseTheServerDoesNotHoldAsksAnAdminWithNoButton() {
        val state = AppUpdate.decide(install(), offer(ready64 = false, ready32 = false))
        assertEquals(UpdateState.NotOnServer("1.0.1", 26110101), state)
        assertTrue(AppUpdate.shows(state, null))
        val text = AppUpdate.noticeText(state)!!
        assertTrue(text, text.contains("An admin can press “Download the app to this server”"))
        val notice = noticeFor(state, onOpen = {}, onDismiss = {})!!
        assertNull("no button the phone can't act on", notice.onGet)
    }

    @Test fun aServerWithNoAddressForPhonesGetsWordsNotADeadButton() {
        val state = AppUpdate.decide(install(), offer(join = null)) as UpdateState.Available
        assertNull(state.link)
        assertNull(noticeFor(state, onOpen = {}, onDismiss = {})!!.onGet)
        assertTrue(AppUpdate.noticeText(state)!!.contains("Settings → Phones & browsers"))
    }

    // ── the join page link ──────────────────────────────────────────────

    @Test fun theLinkIsTheServersJoinPageForThatAbi() {
        assertEquals("$joinUrl?abi=arm64-v8a&update=1", AppUpdate.joinLink(joinUrl, "arm64-v8a", server))
        assertEquals("$joinUrl?abi=arm64-v8a&update=1", AppUpdate.joinLink("$joinUrl/", "arm64-v8a", server))
        assertEquals("$joinUrl?abi=arm64-v8a&update=1", AppUpdate.joinLink("$joinUrl?app=missing#x", "arm64-v8a", server))
        assertEquals(
            "https://domovoi.example:6370/join?abi=armeabi-v7a&update=1",
            AppUpdate.joinLink("https://domovoi.example:6370/join", "armeabi-v7a", "https://domovoi.example:6369"),
        )
    }

    @Test fun anythingButAJoinPageIsNoLink() {
        for (bad in listOf(null, "", "not a url", "ftp://192.168.1.20/join", "http://192.168.1.20:6370/",
            "http://192.168.1.20:6370/joined", "http://192.168.1.20:6370/v1/android-app/files/x.apk",
            "javascript:alert(1)")) {
            assertNull(bad, AppUpdate.joinLink(bad, "arm64-v8a", server))
        }
        assertNull(AppUpdate.joinLink(joinUrl, "x86_64", server))
    }

    @Test fun aJoinPageOffTheServersHostIsNoLink() {
        // R7-APP-4: the answer is an open read over plain HTTP; its link may
        // only lead to the host the phone asked.
        for (other in listOf("http://192.168.1.99:6370/join", "http://evil.example/join",
            "http://192.168.1.20.evil.example:6370/join", "https://192.168.1.20:6370/join")) {
            assertNull(other, AppUpdate.joinLink(other, "arm64-v8a", server))
        }
        assertNull("no server, no link", AppUpdate.joinLink(joinUrl, "arm64-v8a", null))
        assertNull(AppUpdate.joinLink(joinUrl, "arm64-v8a", ""))
        // Any port on that host is fine: the join page is the core's.
        assertEquals("$joinUrl?abi=arm64-v8a&update=1", AppUpdate.joinLink(joinUrl, "arm64-v8a", "HTTP://192.168.1.20:6369/"))
    }

    @Test fun anOfferWhoseJoinPageIsElsewhereFallsBackToTheDashboardWords() {
        val state = AppUpdate.decide(install(), offer(join = "http://192.168.1.99:6370/join")) as UpdateState.Available
        assertNull(state.link)
        assertNull(noticeFor(state, onOpen = {}, onDismiss = {})!!.onGet)
        assertTrue(AppUpdate.noticeText(state)!!.contains("Settings → Phones & browsers"))
    }

    // ── dismissal ───────────────────────────────────────────────────────

    private class MemoryStore : DismissalStore {
        var saved: Dismissal? = null
        override fun load() = saved
        override fun save(dismissal: Dismissal) { saved = dismissal }
    }

    @Test fun aDismissedNoticeStaysHiddenUntilTheNextVersion() {
        val store = MemoryStore()
        val available = AppUpdate.decide(install(), offer())
        UpdateDismissals(store).dismiss(available)
        // A new process reads it back.
        val again = UpdateDismissals(store)
        assertEquals(Dismissal(26110101, ready = true), again.dismissed.value)
        assertFalse(again.shows(available))
        assertFalse(again.shows(AppUpdate.decide(install(), offer(ready64 = false))))
        assertTrue("the next version shows", again.shows(AppUpdate.decide(install(), offer(code = 26120101, name = "1.0.2"))))
    }

    @Test fun aDismissedNotYetOnTheServerNoticeComesBackOnceItCanBeInstalled() {
        val store = MemoryStore()
        val dismissals = UpdateDismissals(store)
        dismissals.dismiss(AppUpdate.decide(install(), offer(ready64 = false, ready32 = false)))
        assertFalse(dismissals.shows(AppUpdate.decide(install(), offer(ready64 = false, ready32 = false))))
        val nowReady = AppUpdate.decide(install(), offer())
        assertTrue(UpdateDismissals(store).shows(nowReady))
        dismissals.dismiss(nowReady)
        assertFalse(UpdateDismissals(store).shows(nowReady))
    }

    @Test fun dismissingAStateWithNoNoticeRemembersNothing() {
        val store = MemoryStore()
        UpdateDismissals(store).dismiss(UpdateState.DebugBuild)
        UpdateDismissals(store).dismiss(UpdateState.UpToDate("1.0.1", "1.0.1"))
        assertNull(store.saved)
    }

    @Test fun anUnreadableStoreStillShowsTheNotice() {
        val broken = object : DismissalStore {
            override fun load(): Dismissal? = error("disk")
            override fun save(dismissal: Dismissal) = error("disk")
        }
        val dismissals = UpdateDismissals(broken)
        val state = AppUpdate.decide(install(), offer())
        assertTrue(dismissals.shows(state))
        dismissals.dismiss(state)
        assertFalse("hidden for this run at least", dismissals.shows(state))
    }

    // ── this install's certificate ──────────────────────────────────────

    @Test fun signerDigestsAreLowerCaseSha256Hex() {
        assertEquals(
            setOf("ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"),
            InstallFacts.signerDigests(listOf("abc".toByteArray())),
        )
        assertEquals(emptySet<String>(), InstallFacts.signerDigests(emptyList()))
    }
}
