package com.domovoi.app.backup

import com.domovoi.app.net.IdentityVerdict
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File

/**
 * Security round 8, phone backup: settings per house (R8-ANDROID-BACKUP-1),
 * only to a house that proved its pinned key (-2), the file limit as a stop
 * and files the house confirmed not asked again (-3), and the wording (-4/-5).
 */
class BackupRound8Test {
    @get:Rule val tmp = TemporaryFolder()

    private val camera = BackupFolder(FolderKind.CAMERA_KEY, "Camera", FolderKind.CAMERA)
    private val fpA = "SHA256:house-a"
    private val fpB = "SHA256:house-b"

    private fun store(dir: File = tmp.newFolder()) = BackupStore(dir)

    // ── -1: one house's settings are its own ─────────────────────────────

    @Test fun settingsBelongToOneHouse() {
        val dir = tmp.newFolder("pbx")
        val store = BackupStore(dir)
        val a = store.houseFor("http://192.168.1.20:6369", fpA)!!
        val b = store.houseFor("http://192.168.1.21:6369", fpB)!!
        store.update(a) { it.copy(folders = listOf(camera), auto = true, started = true) }
        assertEquals(listOf(camera), store.settings(a).folders)
        // The second house is not set up: no folders, no switch, nothing started.
        assertTrue(store.settings(b).folders.isEmpty())
        assertFalse(store.settings(b).auto)
        assertFalse(store.settings(b).started)
        // And the persisted file keeps them apart.
        val again = BackupStore(dir)
        assertEquals(listOf(camera), again.settings(a).folders)
        assertTrue(again.settings(b).folders.isEmpty())
    }

    @Test fun aHouseIsKeyedByItsIdentityNotItsAddress() {
        val store = store()
        assertEquals(store.houseFor("http://192.168.1.20:6369", fpA), store.houseFor("http://domovoi.local:6369", fpA))
        assertNull("no pinned identity, no key", store.houseFor("http://192.168.1.20:6369", null))
    }

    @Test fun aSecondHouseGetsNothingFromTheFirstsSettings() = runBlocking {
        val store = store()
        val a = store.houseFor("http://a:6369", fpA)!!
        val b = store.houseFor("http://b:6369", fpB)!!
        store.update(a) { it.copy(folders = listOf(camera)) }
        val decision = BackupTargets.forRun(BackupTarget.Ready("http://b:6369", b), store::settings, auto = false, now = 0)
        assertEquals(BackupTargets.RunDecision.Nothing, decision)
        val first = BackupTargets.forRun(BackupTarget.Ready("http://a:6369", a), store::settings, auto = false, now = 0)
        assertTrue(first is BackupTargets.RunDecision.Run)
    }

    @Test fun automaticRunsFollowTheActiveHousesOwnSwitch() {
        val store = store()
        val a = store.houseFor("http://a:6369", fpA)!!
        store.update(a) { it.copy(folders = listOf(camera), auto = false) }
        val t = BackupTarget.Ready("http://a:6369", a)
        assertEquals(BackupTargets.RunDecision.Nothing, BackupTargets.forRun(t, store::settings, auto = true, now = 0))
        store.update(a) { it.copy(auto = true) }
        assertTrue(BackupTargets.forRun(t, store::settings, auto = true, now = 0) is BackupTargets.RunDecision.Run)
        assertTrue(store.anyAuto())
    }

    private fun legacyFile(dir: File) {
        dir.mkdirs()
        File(dir, "settings.json").writeText(
            """{"folders":[{"key":"android-camera","label":"Camera","kind":"camera"}],"auto":true,"started":true,""" +
                """"foreground":[{"start":1,"end":2}]}""",
        )
    }

    @Test fun oldSettingsGoToTheOneHouseTheOldLedgerShows() {
        val dir = tmp.newFolder("pb")
        legacyFile(dir)
        val addr = BackupStore.addressKey("http://192.168.1.20:6369/")
        File(dir, addr).mkdirs()
        File(dir, "$addr/ledger.json").writeText("{}")
        val store = BackupStore(dir)
        // Another house asks first: it gets nothing, and the old ones wait.
        val b = store.houseFor("http://192.168.1.99:6369", fpB)!!
        assertTrue(store.settings(b).folders.isEmpty())
        val a = store.houseFor("http://192.168.1.20:6369", fpA)!!
        assertEquals(listOf(camera), store.settings(a).folders)
        assertTrue(store.settings(a).auto)
        assertTrue(store.settings(a).started)
        assertTrue("its ledger moved with them", File(store.houseDir(a), "ledger.json").exists())
        assertEquals(listOf(ForegroundRun(1, 2)), store.foreground())
        assertTrue(store.data.value.legacy == null)
        // A fresh store reads the same.
        assertEquals(listOf(camera), BackupStore(dir).settings(a).folders)
    }

    @Test fun oldSettingsWithNoLedgerAreNotGivenToAnyHouse() {
        val dir = tmp.newFolder("pb2")
        legacyFile(dir)
        val store = BackupStore(dir)
        val a = store.houseFor("http://192.168.1.20:6369", fpA)!!
        assertTrue("set up again", store.settings(a).folders.isEmpty())
        assertFalse(store.settings(a).auto)
    }

    @Test fun oldSettingsWithTwoHousesLedgersAreNotGuessed() {
        val dir = tmp.newFolder("pb3")
        legacyFile(dir)
        for (url in listOf("http://a:6369", "http://b:6369")) {
            val k = BackupStore.addressKey(url)
            File(dir, k).mkdirs()
            File(dir, "$k/ledger.json").writeText("{}")
        }
        val store = BackupStore(dir)
        assertTrue(store.settings(store.houseFor("http://a:6369", fpA)).folders.isEmpty())
    }

    // ── -2: only to a house that proved its pinned key ───────────────────

    private val keyOf: (String?) -> String? = { it?.let(BackupStore::houseKey) }

    @Test fun aHouseThatProvedItsPinnedKeyIsReady() {
        val t = BackupTargets.decide("http://a:6369", fpA, IdentityVerdict.Verified(fpA, false), keyOf)
        assertEquals(BackupTarget.Ready("http://a:6369", BackupStore.houseKey(fpA)), t)
    }

    @Test fun anUnprovedHouseGetsNothingAndSaysWhy() {
        val store = store()
        val a = store.houseFor("http://a:6369", fpA)!!
        store.update(a) { it.copy(folders = listOf(camera)) }
        for (v in listOf<IdentityVerdict?>(
            IdentityVerdict.Legacy(), IdentityVerdict.Unproven(fpA, "no"), IdentityVerdict.Unavailable(fpA, "later"),
            IdentityVerdict.Mismatch(fpA, fpB), IdentityVerdict.Verified(fpB, false), null,
        )) {
            val t = BackupTargets.decide("http://a:6369", fpA, v, keyOf)
            assertTrue("$v", t is BackupTarget.NotProved)
            val d = BackupTargets.forRun(t, store::settings, auto = false, now = 5)
            assertTrue("$v", d is BackupTargets.RunDecision.Blocked)
            val report = (d as BackupTargets.RunDecision.Blocked).report
            assertEquals(Outcome.NOT_PROVED, report.outcome)
            assertTrue(BackupWords.outcomeLine(report, 5).contains("nothing is backed up"))
        }
    }

    @Test fun aHouseWithNoPinGetsNothing() {
        val t = BackupTargets.decide("http://a:6369", null, IdentityVerdict.Legacy(), keyOf)
        assertTrue(t is BackupTarget.NotProved)
        assertEquals(BackupWords.NOT_PROVED_NO_PIN, (t as BackupTarget.NotProved).detail)
        assertEquals(BackupTargets.RunDecision.Nothing, BackupTargets.forRun(t, { BackupSettings() }, false, 0))
    }

    // ── -3: the file limit stops the run; confirmed files aren't asked again ──

    private fun engine(house: FakeHouse, source: FakeSource, ledger: BackupLedger, clock: () -> Long = { 0L }): BackupEngine {
        val dir = tmp.newFolder()
        val copies = FakeCopies().also { it.tempsDir = dir }
        return BackupEngine(house, source, ledger, copies, CopyTemps(dir), clock = clock, sleep = {})
    }

    @Test fun theFileLimitIsAStopWithAPlainLine() = runBlocking {
        val house = FakeHouse(fileLimit = 2)
        house.addFolder("other", "Other")
        house.stored.getValue(house.folders.getValue("other")).apply { put("x1", jpeg("1")); put("x2", jpeg("2")) }
        val source = FakeSource()
        source.put(camera.key, "a.jpg", jpeg("a"))
        source.put(camera.key, "b.jpg", jpeg("b"))
        val r = engine(house, source, BackupLedger(null)).run(listOf(camera))
        assertEquals(Outcome.STOPPED, r.outcome)
        assertEquals("You've reached the most files the house keeps for you.", r.detail)
        assertEquals("not a list of skipped files", 0, r.skippedCount)
        assertTrue(house.files(camera.key).isEmpty())
    }

    @Test fun aConfirmedFileIsNotAskedAboutAgainUntilItsWeekIsUp() = runBlocking {
        val house = FakeHouse()
        val source = FakeSource()
        source.put(camera.key, "a.jpg", jpeg("a"))
        var now = 1_000L
        val ledger = BackupLedger(null)
        engine(house, source, ledger) { now }.run(listOf(camera))
        assertEquals(1, ledger.confirmedCount())
        house.checks.clear()
        now += 60_000
        val again = engine(house, source, ledger) { now }.run(listOf(camera))
        assertTrue("not asked", house.checks.isEmpty())
        assertEquals(1, again.alreadyThere)
        // A week on, it is asked once more; the house says it is gone, so it is sent again and re-confirmed.
        house.stored.getValue(house.folders.getValue(camera.key)).clear()
        now += BackupLedger.CONFIRMED_FOR_MS
        val third = engine(house, source, ledger) { now }.run(listOf(camera))
        assertEquals(1, house.checks.size)
        assertEquals(1, third.uploaded)
        assertEquals(1, ledger.confirmedCount())
    }

    @Test fun theLedgerKeepsWhatTheHouseConfirmed() {
        val f = File(tmp.newFolder(), "ledger.json")
        val l = BackupLedger(f)
        l.confirm("cam", "a.jpg", "abc", 10)
        l.save(force = true)
        val back = BackupLedger.load(f)
        assertTrue(back.isConfirmed("cam", "a.jpg", "abc", 11))
        back.unconfirm("cam", "a.jpg", "abc")
        assertFalse(back.isConfirmed("cam", "a.jpg", "abc", 11))
    }

    // ── -4/-5: wording that is true ──────────────────────────────────────

    @Test fun theBackupWordsSayWhereTheFilesLiveAndWhoSeesThem() {
        assertTrue(BackupWords.HOUSEHOLD_SEES.contains("Pictures and Videos folders"))
        assertTrue(BackupWords.HOUSEHOLD_SEES.contains("search"))
        assertTrue(BackupWords.HOUSEHOLD_SEES.contains("face"))
        assertEquals("Backing up this phone to The Smiths", BackupWords.notificationTitle("The Smiths"))
        assertTrue(BackupWords.houseLine("The Smiths").contains("The Smiths"))
    }
}
