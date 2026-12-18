package com.domovoi.app.backup

import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.IOException

/**
 * Phone backup's run against a fake house (FakeHouse.kt) that keeps
 * API_REFERENCE §3.13b and 160-0025: check in batches of 500 or fewer, at
 * most four uploads open, resume from `received`, then finish; the
 * refusals (stop and show `detail`, wait for Retry-After, skip and list);
 * away; HEIC copies (original first, never converted twice, Android 8 the
 * original only, at most two temporary files); and edits (sent as
 * `-edited` with a replace, removed on a revert).
 */
class BackupEngineTest {
    @get:Rule val tmp = TemporaryFolder()

    private val camera = BackupFolder(FolderKind.CAMERA_KEY, "Camera", FolderKind.CAMERA)
    private val sleeps = mutableListOf<Long>()

    private fun engine(
        house: FakeHouse,
        source: FakeSource,
        ledger: BackupLedger = BackupLedger(null),
        copies: FakeCopies = FakeCopies(),
        clock: () -> Long = { 0L },
    ): BackupEngine {
        val dir = tmp.newFolder()
        copies.tempsDir = dir
        return BackupEngine(house, source, ledger, copies, CopyTemps(dir), clock = clock, sleep = { sleeps += it })
    }

    @Test fun everyFileIsCheckedInBatchesOf500AtMostAndSentOnce() = runBlocking {
        val house = FakeHouse()
        val source = FakeSource()
        repeat(1203) { source.put(camera.key, "IMG_$it.jpg", jpeg("photo $it")) }
        val ledger = BackupLedger(null)
        val r = engine(house, source, ledger).run(listOf(camera))
        assertEquals(Outcome.DONE, r.outcome)
        assertEquals(listOf(500, 500, 203), house.checks.map { it.size })
        assertEquals(1203, house.files(camera.key).size)
        assertEquals(1203, r.uploaded)
        assertTrue(house.uploads.isEmpty())
        // A second run: the house has them all, nothing is sent again.
        house.checks.clear()
        val again = engine(house, source, ledger).run(listOf(camera))
        assertEquals(0, again.uploaded)
        assertEquals(1203, again.alreadyThere)
        // What the house confirmed isn't asked about again (R8-ANDROID-BACKUP-3).
        assertTrue(house.checks.isEmpty())
    }

    @Test fun atMostFourUploadsAreOpenAtOnce() = runBlocking {
        val house = FakeHouse(chunkDelayMs = 5)
        val source = FakeSource()
        repeat(20) { source.put(camera.key, "IMG_$it.jpg", jpeg("x".repeat(100) + it)) }
        engine(house, source).run(listOf(camera))
        assertEquals(20, house.files(camera.key).size)
        assertTrue("saw ${house.maxOpenSeen}", house.maxOpenSeen in 2..4)
    }

    @Test fun anUploadResumesFromWhatTheHouseHas() = runBlocking {
        val house = FakeHouse()
        val source = FakeSource()
        val bytes = jpeg("y".repeat(1000))
        source.put(camera.key, "IMG_1.jpg", bytes)
        // A run stopped mid-file left 400 bytes on the house.
        val sha = FakeHouse.sha(bytes)
        house.addFolder(camera.key, "Camera")
        val file = CheckFile("IMG_1.jpg", bytes.size.toLong(), null, sha)
        val start = house.begin(house.folders.getValue(camera.key), file)
        house.put(start.upload_id, 0, 400, bytes.inputStream())
        house.puts.clear()
        val ledger = BackupLedger(null)
        ledger.opened(start.upload_id, OpenUpload(camera.key, "IMG_1.jpg", sha))
        engine(house, source, ledger).run(listOf(camera))
        assertEquals(listOf(start.upload_id to 400L), house.puts)
        assertArrayEquals(bytes, house.files(camera.key)["IMG_1.jpg"])
        assertTrue(ledger.openUploads().isEmpty())
    }

    @Test fun aWrongOffsetGoesOnFromReceived() = runBlocking {
        val house = FakeHouse()
        val source = FakeSource()
        val bytes = jpeg("z".repeat(500))
        source.put(camera.key, "IMG_1.jpg", bytes)
        house.refuse("put", BackupRefused(409, "wrong_offset", "Go on from received.", received = 0))
        val r = engine(house, source).run(listOf(camera))
        assertEquals(Outcome.DONE, r.outcome)
        assertArrayEquals(bytes, house.files(camera.key)["IMG_1.jpg"])
    }

    @Test fun limitReachedStopsTheRunAndShowsTheHousesWordsExactly() = runBlocking {
        val house = FakeHouse(limit = 30)
        val source = FakeSource()
        source.put(camera.key, "a.jpg", jpeg("1234567890"))
        source.put(camera.key, "b.jpg", jpeg("1234567890abcdefghij"))
        source.put(camera.key, "c.jpg", jpeg("more"))
        val r = engine(house, source).run(listOf(camera))
        assertEquals(Outcome.STOPPED, r.outcome)
        assertEquals("You've reached your 50 GB phone backup limit. An admin can change it in Settings → Household → People.", r.detail)
        assertFalse("nothing past the limit", house.files(camera.key).containsKey("b.jpg"))
    }

    @Test fun houseFullStopsTheRunToo() = runBlocking {
        val house = FakeHouse()
        val source = FakeSource()
        source.put(camera.key, "a.jpg", jpeg("abc"))
        house.refuse("put", BackupRefused(507, "house_full", "The house ran out of space, so this wasn't backed up."))
        val r = engine(house, source).run(listOf(camera))
        assertEquals(Outcome.STOPPED, r.outcome)
        assertEquals("The house ran out of space, so this wasn't backed up.", r.detail)
    }

    @Test fun slowDownAndTooManyUploadsWaitForRetryAfter() = runBlocking {
        val house = FakeHouse()
        val source = FakeSource()
        source.put(camera.key, "a.jpg", jpeg("abc"))
        house.refuse("check", BackupRefused(429, "slow_down", "Too many requests.", retryAfterSec = 7))
        house.refuse("begin", BackupRefused(429, "too_many_uploads", "Four on their way.", retryAfterSec = null))
        val r = engine(house, source).run(listOf(camera))
        assertEquals(Outcome.DONE, r.outcome)
        assertEquals(listOf(7_000L, 5_000L), sleeps)
        assertTrue(house.files(camera.key).containsKey("a.jpg"))
    }

    @Test fun badNamesTooBigAndVideosWithNoVideosFolderAreSkippedAndListed() = runBlocking {
        val house = FakeHouse(videosFolder = false)
        val source = FakeSource()
        source.put(camera.key, "bad:name.jpg", jpeg("a"))
        source.put(camera.key, "clip.mp4", "video".toByteArray())
        source.put(camera.key, "ok.jpg", jpeg("b"))
        source.put(camera.key, "huge.jpg", jpeg("c"))
        house.refuse("begin", BackupRefused(413, "too_big", "Files over 20 GB aren't backed up."))
        val r = engine(house, source).run(listOf(camera))
        assertEquals(Outcome.DONE, r.outcome)
        val byPath = r.skipped.associateBy { it.path }
        assertEquals("bad_name", byPath.getValue("bad:name.jpg").code)
        assertEquals(FakeHouse.NO_VIDEOS, byPath.getValue("clip.mp4").detail)
        assertEquals(3, r.skippedCount)
        // Videos never go into Pictures, or anywhere else: the clip was not sent.
        assertFalse(house.files(camera.key).keys.any { it.contains("clip") })
        assertEquals(1, house.files(camera.key).size)
    }

    @Test fun noVideosFolderFromUploadsIsSkippedToo() = runBlocking {
        val house = FakeHouse()
        val source = FakeSource()
        source.put(camera.key, "clip.mp4", "video".toByteArray())
        house.refuse("begin", BackupRefused(503, "no_videos_folder", FakeHouse.NO_VIDEOS))
        val r = engine(house, source).run(listOf(camera))
        assertEquals(Outcome.DONE, r.outcome)
        assertEquals("no_videos_folder", r.skipped.single().code)
    }

    @Test fun awayAndNoHouseArePausedUntilHome() = runBlocking {
        val source = FakeSource().apply { put(camera.key, "a.jpg", jpeg("a")) }
        val away = FakeHouse().apply {
            refuse("status", BackupRefused(403, "away", "Phone backup works only at home."))
        }
        assertEquals(Outcome.AWAY, engine(away, source).run(listOf(camera)).outcome)
        val gone = FakeHouse().apply { statusThrows = IOException("no route to host") }
        assertEquals(Outcome.AWAY, engine(gone, source).run(listOf(camera)).outcome)
    }

    @Test fun aPhoneWithNoOwnerSaysWhy() = runBlocking {
        val house = FakeHouse().apply {
            refuse("status", BackupRefused(409, "no_owner", "Choose who this phone belongs to first, then back up."))
        }
        val r = engine(house, FakeSource().apply { put(camera.key, "a.jpg", jpeg("a")) }).run(listOf(camera))
        assertEquals(Outcome.NOT_ALLOWED, r.outcome)
        assertEquals("Choose who this phone belongs to first, then back up.", r.detail)
    }

    @Test fun anUploadLeftOpenForAFileThatIsGoneIsCancelled() = runBlocking {
        val house = FakeHouse()
        house.addFolder(camera.key, "Camera")
        val stale = house.begin(house.folders.getValue(camera.key), CheckFile("old.jpg", 10, null, "a".repeat(64)))
        val ledger = BackupLedger(null)
        ledger.opened(stale.upload_id, OpenUpload(camera.key, "old.jpg", "a".repeat(64)))
        engine(house, FakeSource().apply { put(camera.key, "new.jpg", jpeg("n")) }, ledger).run(listOf(camera))
        assertEquals(listOf(stale.upload_id), house.cancelled)
        assertTrue(ledger.openUploads().isEmpty())
    }

    @Test fun aFileThatChangedWhileSentIsReadAgainNextTime() = runBlocking {
        val house = FakeHouse()
        val source = FakeSource()
        source.put(camera.key, "a.jpg", jpeg("a"))
        house.refuse("finish", BackupRefused(422, "hash_mismatch", "The file changed."))
        val ledger = BackupLedger(null)
        val r = engine(house, source, ledger).run(listOf(camera))
        assertEquals(1, r.changed)
        assertNull(ledger.entry(camera.key, "a.jpg"))
    }

    @Test fun thePlaceIsReadOnlyWhenAllowedAndTheUploadReadsAsTheHashDid() = runBlocking {
        val house = FakeHouse()
        val source = FakeSource(originals = false)
        source.put(camera.key, "a.jpg", jpeg("a"))
        val ledger = BackupLedger(null)
        engine(house, source, ledger).run(listOf(camera))
        assertFalse(ledger.entry(camera.key, "a.jpg")!!.orig)
        assertTrue(source.opens.all { !it.second })
        // Allowed later: a new photo is read as the original; the old one's
        // hash stays as it was taken, so nothing is sent twice.
        source.originals = true
        source.put(camera.key, "b.jpg", jpeg("b"))
        source.opens.clear()
        val r = engine(house, source, ledger).run(listOf(camera))
        assertEquals(1, r.uploaded)
        assertTrue(ledger.entry(camera.key, "b.jpg")!!.orig)
        assertEquals(listOf("b.jpg" to true, "b.jpg" to true), source.opens)
    }

    // ── HEIC copies ─────────────────────────────────────────────────────

    @Test fun aHeicGoesFirstThenItsJpegCopyBesideIt() = runBlocking {
        val house = FakeHouse()
        val source = FakeSource()
        source.put(camera.key, "2024/IMG_1.HEIC", heic("one"))
        source.put(camera.key, "IMG_2.jpg", jpeg("two"))
        val copies = FakeCopies()
        val r = engine(house, source, copies = copies).run(listOf(camera))
        assertEquals(Outcome.DONE, r.outcome)
        val order = house.finished
        assertTrue(order.indexOf("2024/IMG_1.HEIC") < order.indexOf("2024/IMG_1.jpg"))
        assertEquals(setOf("2024/IMG_1.HEIC", "2024/IMG_1.jpg", "IMG_2.jpg"), house.files(camera.key).keys)
        assertEquals(1, copies.made)
        assertEquals(1, r.copies)
    }

    @Test fun aCopyIsNeverMadeTwice() = runBlocking {
        val house = FakeHouse()
        val source = FakeSource().apply { put(camera.key, "IMG_1.HEIC", heic("one")) }
        val copies = FakeCopies()
        val ledger = BackupLedger(null)
        engine(house, source, ledger, copies).run(listOf(camera))
        // A week on, the second run checks the copy by its recorded hash.
        engine(house, source, ledger, copies) { BackupLedger.CONFIRMED_FOR_MS }.run(listOf(camera))
        assertEquals(1, copies.made)
        assertTrue(house.checks.last().any { it.path == "IMG_1.jpg" })
    }

    @Test fun aCopyTheHouseLostIsMadeAgain() = runBlocking {
        val house = FakeHouse()
        val source = FakeSource().apply { put(camera.key, "IMG_1.HEIC", heic("one")) }
        val copies = FakeCopies()
        val ledger = BackupLedger(null)
        engine(house, source, ledger, copies).run(listOf(camera))
        house.stored.getValue(house.folders.getValue(camera.key)).remove("IMG_1.jpg")
        // Within the week the confirmed copy isn't asked about; once it is, the loss shows.
        engine(house, source, ledger, copies) { BackupLedger.CONFIRMED_FOR_MS }.run(listOf(camera))
        assertEquals(2, copies.made)
        assertTrue(house.files(camera.key).containsKey("IMG_1.jpg"))
    }

    @Test fun avifGetsNoCopy() = runBlocking {
        val house = FakeHouse()
        val avif = byteArrayOf(0, 0, 0, 0x18) + "ftypavif".toByteArray() + byteArrayOf(0, 0, 0, 0) + "mif1avif".toByteArray()
        val source = FakeSource().apply { put(camera.key, "IMG_1.avif", avif) }
        val copies = FakeCopies()
        engine(house, source, copies = copies).run(listOf(camera))
        assertEquals(0, copies.made)
        assertEquals(setOf("IMG_1.avif"), house.files(camera.key).keys)
    }

    @Test fun android8SendsTheOriginalOnlyAndSaysSo() = runBlocking {
        val house = FakeHouse()
        val source = FakeSource().apply {
            put(camera.key, "IMG_1.HEIC", heic("one"))
            put(camera.key, "IMG_2.HEIC", heic("two"))
        }
        val copies = FakeCopies(unavailable = copyUnavailable(sdk = 26, decoderPresent = false))
        val r = engine(house, source, copies = copies).run(listOf(camera))
        assertEquals(setOf("IMG_1.HEIC", "IMG_2.HEIC"), house.files(camera.key).keys)
        assertEquals(0, copies.made)
        assertEquals(2, r.heicOnly)
        assertEquals(0, r.copyFailed)
        assertEquals(
            listOf("2 photos were backed up as HEIC only. A viewable copy needs Android 9 or newer."),
            BackupWords.copyLines(r),
        )
    }

    @Test fun aFailedCopyIsTriedOnceMoreOnALaterRunThenLeft() = runBlocking {
        val house = FakeHouse()
        val source = FakeSource().apply { put(camera.key, "IMG_1.HEIC", heic("one")) }
        val copies = FakeCopies().apply { failWith = "damaged" }
        val ledger = BackupLedger(null)
        val first = engine(house, source, ledger, copies).run(listOf(camera))
        assertEquals(setOf("IMG_1.HEIC"), house.files(camera.key).keys)
        assertEquals(1, first.copyFailed)
        engine(house, source, ledger, copies).run(listOf(camera))
        assertEquals(2, ledger.entry(camera.key, "IMG_1.HEIC")!!.copy!!.tries)
        copies.failWith = null
        engine(house, source, ledger, copies).run(listOf(camera))
        assertEquals("not a third time", 0, copies.made)
    }

    @Test fun atMostTwoTemporaryFilesAndNoneLeftBehind() = runBlocking {
        val house = FakeHouse(chunkDelayMs = 2)
        val source = FakeSource()
        repeat(12) { source.put(camera.key, "IMG_$it.HEIC", heic("photo $it")) }
        val copies = FakeCopies()
        val dir = tmp.newFolder()
        java.io.File(dir, "left-from-a-stopped-run.jpg").writeText("x")
        copies.tempsDir = dir
        val temps = CopyTemps(dir)
        val r = BackupEngine(house, source, BackupLedger(null), copies, temps, clock = { 0L }, sleep = { }).run(listOf(camera))
        assertEquals(Outcome.DONE, r.outcome)
        assertEquals(12, copies.made)
        // Seen while a copy was being made: itself plus at most one other.
        assertTrue("seen ${copies.tempsSeen}", copies.tempsSeen.all { it <= 2 })
        assertEquals(0, temps.count())
    }

    // ── edits (160-0025) ────────────────────────────────────────────────

    @Test fun aPhotoEditedInPlaceGoesAsTheEditAndReplacesThePreviousEdit() = runBlocking {
        val house = FakeHouse()
        val source = FakeSource().apply { put(camera.key, "IMG_1.jpg", jpeg("as shot")) }
        val ledger = BackupLedger(null)
        engine(house, source, ledger).run(listOf(camera))
        val original = house.files(camera.key).getValue("IMG_1.jpg")

        source.put(camera.key, "IMG_1.jpg", jpeg("first edit"))
        val r1 = engine(house, source, ledger).run(listOf(camera))
        assertEquals(1, r1.edits)
        assertArrayEquals("the original stays as it was", original, house.files(camera.key)["IMG_1.jpg"])
        assertArrayEquals(jpeg("first edit"), house.files(camera.key)["IMG_1-edited.jpg"])

        source.put(camera.key, "IMG_1.jpg", jpeg("second edit"))
        engine(house, source, ledger).run(listOf(camera))
        val replacing = house.begins.last()
        assertEquals("IMG_1-edited.jpg", replacing.path)
        assertEquals(FakeHouse.sha(jpeg("first edit")), replacing.replaces_sha256)
        assertArrayEquals(jpeg("second edit"), house.files(camera.key)["IMG_1-edited.jpg"])
        assertFalse("no (earlier) pile", house.files(camera.key).keys.any { it.contains("(earlier)") })
    }

    @Test fun anEditTheHouseWontReplaceGoesTheNormalWay() = runBlocking {
        val house = FakeHouse()
        val source = FakeSource().apply { put(camera.key, "IMG_1.jpg", jpeg("as shot")) }
        val ledger = BackupLedger(null)
        engine(house, source, ledger).run(listOf(camera))
        source.put(camera.key, "IMG_1.jpg", jpeg("first edit"))
        engine(house, source, ledger).run(listOf(camera))
        // Someone changed the edit on the house in Files.
        house.stored.getValue(house.folders.getValue(camera.key))["IMG_1-edited.jpg"] = jpeg("changed in Files")
        source.put(camera.key, "IMG_1.jpg", jpeg("second edit"))
        val r = engine(house, source, ledger).run(listOf(camera))
        assertEquals(Outcome.DONE, r.outcome)
        assertNull("sent again without replaces_sha256", house.begins.last().replaces_sha256)
        assertArrayEquals(jpeg("second edit"), house.files(camera.key)["IMG_1-edited.jpg"])
        assertTrue(house.files(camera.key).containsKey("IMG_1-edited (earlier).jpg"))
    }

    @Test fun notReplaceableAtFinishIsSentAgainWithoutTheReplace() = runBlocking {
        val house = FakeHouse()
        val source = FakeSource().apply { put(camera.key, "IMG_1.jpg", jpeg("as shot")) }
        val ledger = BackupLedger(null)
        engine(house, source, ledger).run(listOf(camera))
        source.put(camera.key, "IMG_1.jpg", jpeg("first edit"))
        engine(house, source, ledger).run(listOf(camera))
        source.put(camera.key, "IMG_1.jpg", jpeg("second edit"))
        house.refuse("finish", BackupRefused(409, "not_replaceable", "That edit changed on the house."))
        val r = engine(house, source, ledger).run(listOf(camera))
        assertEquals(Outcome.DONE, r.outcome)
        assertNull(house.begins.last().replaces_sha256)
        assertArrayEquals(jpeg("second edit"), house.files(camera.key)["IMG_1-edited.jpg"])
    }

    @Test fun aHeicEditIsSentAsAJpeg() = runBlocking {
        val house = FakeHouse()
        val source = FakeSource().apply { put(camera.key, "IMG_1.HEIC", heic("as shot")) }
        val ledger = BackupLedger(null)
        val copies = FakeCopies()
        engine(house, source, ledger, copies).run(listOf(camera))
        source.put(camera.key, "IMG_1.HEIC", heic("edited"))
        engine(house, source, ledger, copies).run(listOf(camera))
        assertEquals(setOf("IMG_1.HEIC", "IMG_1.jpg", "IMG_1-edited.jpg"), house.files(camera.key).keys)
        assertArrayEquals(heic("as shot"), house.files(camera.key)["IMG_1.HEIC"])
    }

    @Test fun aRevertRemovesTheEdit() = runBlocking {
        val house = FakeHouse()
        val source = FakeSource().apply { put(camera.key, "IMG_1.jpg", jpeg("as shot")) }
        val ledger = BackupLedger(null)
        engine(house, source, ledger).run(listOf(camera))
        source.put(camera.key, "IMG_1.jpg", jpeg("edit"))
        engine(house, source, ledger).run(listOf(camera))
        source.put(camera.key, "IMG_1.jpg", jpeg("as shot"))
        val r = engine(house, source, ledger).run(listOf(camera))
        assertEquals(1, r.editsRemoved)
        assertEquals(listOf("IMG_1-edited.jpg"), house.removed)
        assertNull(ledger.entry(camera.key, "IMG_1.jpg")!!.edit)
    }

    @Test fun anEditAlreadyGoneFromTheHouseIsForgottenOnARevert() = runBlocking {
        val house = FakeHouse()
        val source = FakeSource().apply { put(camera.key, "IMG_1.jpg", jpeg("as shot")) }
        val ledger = BackupLedger(null)
        engine(house, source, ledger).run(listOf(camera))
        source.put(camera.key, "IMG_1.jpg", jpeg("edit"))
        engine(house, source, ledger).run(listOf(camera))
        source.put(camera.key, "IMG_1.jpg", jpeg("as shot"))
        house.refuse("remove", BackupRefused(404, "no_file", "Nothing there."))
        val r = engine(house, source, ledger).run(listOf(camera))
        assertEquals(Outcome.DONE, r.outcome)
        assertNull(ledger.entry(camera.key, "IMG_1.jpg")!!.edit)
    }

    /** `/remove` answering 404 no_folder (the house dropped the folder):
     *  the same as no_file. The edit is forgotten, the run ends DONE with
     *  nothing skipped or shown, and the folder isn't added again just to
     *  remove nothing from it. */
    @Test fun aRevertInAFolderTheHouseNoLongerHasIsForgottenQuietly() = runBlocking {
        val house = FakeHouse()
        val source = FakeSource().apply { put(camera.key, "IMG_1.jpg", jpeg("as shot")) }
        val ledger = BackupLedger(null)
        engine(house, source, ledger).run(listOf(camera))
        source.put(camera.key, "IMG_1.jpg", jpeg("edit"))
        engine(house, source, ledger).run(listOf(camera))
        assertTrue(ledger.entry(camera.key, "IMG_1.jpg")!!.edit?.sent == true)
        source.put(camera.key, "IMG_1.jpg", jpeg("as shot"))
        house.refuse("remove", BackupRefused(404, "no_folder", "That folder isn't this phone's."))
        val addsBefore = house.folderAdds.size
        val r = engine(house, source, ledger).run(listOf(camera))
        assertEquals(Outcome.DONE, r.outcome)
        assertNull("no error to show", r.detail)
        assertEquals(0, r.skippedCount)
        assertEquals("nothing was removed, so nothing counted", 0, r.editsRemoved)
        assertTrue(house.removed.isEmpty())
        assertNull(ledger.entry(camera.key, "IMG_1.jpg")!!.edit)
        assertEquals("only the run's own POST /folders", addsBefore + 1, house.folderAdds.size)
        // The next run has nothing left to revert.
        val again = engine(house, source, ledger).run(listOf(camera))
        assertEquals(Outcome.DONE, again.outcome)
        assertTrue(house.removed.isEmpty())
    }

    @Test fun theRevertRefusalsThatSettleQuietlyAreExactlyTheContractsThree() {
        assertEquals(setOf("no_file", "no_folder", "not_replaceable"), BackupEngine.REVERT_SETTLED)
    }

    @Test fun aChangedDocumentKeepsTheHousesEarlierRule() = runBlocking {
        val house = FakeHouse()
        val source = FakeSource().apply { put(camera.key, "notes.txt", "one".toByteArray()) }
        val ledger = BackupLedger(null)
        engine(house, source, ledger).run(listOf(camera))
        source.put(camera.key, "notes.txt", "two".toByteArray())
        engine(house, source, ledger).run(listOf(camera))
        assertEquals(setOf("notes.txt", "notes (earlier).txt"), house.files(camera.key).keys)
    }

    // ── time ────────────────────────────────────────────────────────────

    @Test fun aRunThatUsesItsTimeStopsAndTheNextCarriesOn() = runBlocking {
        val house = FakeHouse()
        val source = FakeSource()
        repeat(10) { source.put(camera.key, "IMG_$it.jpg", jpeg("p$it")) }
        var now = 0L
        val ledger = BackupLedger(null)
        val r = engine(house, source, ledger, clock = { now++ }).run(listOf(camera), deadlineMs = 40)
        assertEquals(Outcome.OUT_OF_TIME, r.outcome)
        val r2 = engine(house, source, ledger).run(listOf(camera))
        assertEquals(Outcome.DONE, r2.outcome)
        assertEquals(10, house.files(camera.key).size)
    }

    @Test fun pendingCountsWhatTheHouseDoesntHaveYet() = runBlocking {
        val house = FakeHouse()
        val source = FakeSource().apply { put(camera.key, "a.jpg", jpeg("aaaa")) }
        val ledger = BackupLedger(null)
        engine(house, source, ledger).run(listOf(camera))
        source.put(camera.key, "b.jpg", jpeg("bbbbbbbb"))
        val files = source.list(camera)
        assertEquals(1 to jpeg("bbbbbbbb").size.toLong(), pendingOf(camera.key, files, ledger))
    }
}
