package com.domovoi.app.backup

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * What the backup screen says before the first backup (160-0005, 160-0023):
 * both destinations, the limit and that copies count toward it, the
 * house's space, and the lines about copies; plus the 6-hours-a-day budget
 * for long runs at targetSdk 36.
 */
class BackupWordsTest {
    private val status = BackupStatus(
        house_path = "Pictures › Phone backups › Sam › Pixel 8",
        videos_house_path = "Videos › Phone backups › Sam › Pixel 8",
        limit_bytes = 50L shl 30, used_bytes = 12L shl 30, left_bytes = 38L shl 30,
        house_disk = BackupDisk(available_bytes = 400L shl 30),
        videos_disk = BackupDisk(available_bytes = 400L shl 30),
    )

    @Test fun bothDestinationsAreShown() {
        val d = BackupWords.destinations(status)
        assertEquals(listOf("Photos and other files", "Videos"), d.map { it.what })
        assertEquals("Pictures › Phone backups › Sam › Pixel 8", d[0].where)
        assertEquals("Videos › Phone backups › Sam › Pixel 8", d[1].where)
        assertNull(d[1].note)
    }

    @Test fun withNoVideosFolderVideosAreSaidToBeSkippedNeverPutInPictures() {
        val d = BackupWords.destinations(status.copy(videos_house_path = null, videos_disk = null))
        assertNull(d[1].where)
        assertTrue(d[1].note!!.startsWith("The house has no Videos folder right now, so videos aren't backed up."))
    }

    @Test fun theLimitLineSaysCopiesCount() {
        assertEquals(
            "Your backups use 12 GB of your 50 GB limit. 38 GB left. Includes JPEG copies of HEIC photos and your latest edits.",
            BackupWords.limitLine(status, makesCopies = true),
        )
        assertEquals(
            "Your backups use 12 GB of your 50 GB limit. 38 GB left. Includes your latest edits.",
            BackupWords.limitLine(status, makesCopies = false),
        )
    }

    @Test fun nothingUsedYetIsSaidPlainlyNotAsZeroBytes() {
        val none = status.copy(used_bytes = 0, left_bytes = 50L shl 30)
        assertEquals(
            "Nothing backed up yet. Your limit is 50 GB. Your latest edits count toward it.",
            BackupWords.limitLine(none, makesCopies = false),
        )
    }

    @Test fun duringARunTheOldUsedAmountIsNotSaid() {
        assertEquals(
            "Your limit is 50 GB. The amount used updates when this backup finishes. " +
                "JPEG copies of HEIC photos and your latest edits count toward it.",
            BackupWords.limitLine(status, makesCopies = true, running = true),
        )
    }

    @Test fun houseSpaceNamesTheVideosDiskOnlyWhenItIsAnother() {
        assertEquals("400 GB free", BackupWords.houseSpace(status))
        assertEquals(
            "400 GB free for photos, 2048 GB free for videos",
            BackupWords.houseSpace(status.copy(videos_disk = BackupDisk(total_bytes = 1, available_bytes = 2048L shl 30))),
        )
    }

    @Test fun sizesReadPlainly() {
        assertEquals("512 bytes", BackupWords.size(512))
        assertEquals("12 KB", BackupWords.size(12 * 1024))
        assertEquals("300 MB", BackupWords.size(300L shl 20))
        assertEquals("1.5 GB", BackupWords.size(1536L shl 20))
        assertEquals("50 GB", BackupWords.size(50L shl 30))
        assertEquals("Nothing new", BackupWords.toBackUp(0, 0))
        assertEquals("812 files, 2.7 GB", BackupWords.toBackUp(812, 2900L * 1000 * 1000))
    }

    @Test fun copyLinesFollowThePlan() {
        val r = BackupReport(Outcome.DONE, heicOnly = 1, copyFailed = 12)
        assertEquals(
            listOf(
                "1 photo was backed up as HEIC only. A viewable copy needs Android 9 or newer.",
                "12 photos were backed up without a viewable copy (this phone couldn't convert them).",
            ),
            BackupWords.copyLines(r),
        )
        assertTrue(BackupWords.copyLines(BackupReport(Outcome.DONE)).isEmpty())
    }

    @Test fun outcomesSayWhatHappenedAndAwayIsPausedUntilHome() {
        val now = 10L * 60 * 60 * 1000
        assertEquals(
            "Backed up 2 hours ago. 3 files sent, 12 MB.",
            BackupWords.outcomeLine(BackupReport(Outcome.DONE, finishedAt = now - 2 * 3_600_000, uploaded = 3, bytesSent = 12L shl 20), now),
        )
        assertTrue(BackupWords.outcomeLine(BackupReport(Outcome.AWAY), now).startsWith("Paused until home."))
        assertEquals("The house said this.", BackupWords.outcomeLine(BackupReport(Outcome.STOPPED, detail = "The house said this."), now))
        assertTrue(BackupWords.needsAttention(BackupReport(Outcome.STOPPED)))
        assertFalse(BackupWords.needsAttention(BackupReport(Outcome.AWAY)))
        assertTrue(BackupWords.needsAttention(BackupReport(Outcome.DONE, skippedCount = 1)))
    }

    @Test fun noFreeUpSpaceAndDeletingKeepsTheHousesCopy() {
        val all = listOf(BackupWords.WHAT, BackupWords.DELETE_KEEPS, BackupWords.HOUSEHOLD_SEES, BackupWords.FOLDER_STOP_KEEPS)
        assertFalse(all.any { it.contains("free up", ignoreCase = true) })
        assertEquals("Deleting something on this phone never removes it from the house.", BackupWords.DELETE_KEEPS)
    }

    @Test fun aRunTakesOnlyWhatIsLeftOfSixHoursADay() {
        val h = 60L * 60 * 1000
        val now = 100 * h
        assertEquals(3 * h, ForegroundBudget.allowed(emptyList(), now))
        val runs = listOf(ForegroundRun(now - 30 * h, now - 27 * h), ForegroundRun(now - 10 * h, now - 7 * h))
        assertEquals("only the last 24 hours count", 3 * h, ForegroundBudget.used(runs, now))
        assertEquals(2 * h + 30 * 60 * 1000, ForegroundBudget.allowed(runs, now))
        val full = runs + ForegroundRun(now - 5 * h, now - 2 * h + 30 * 60 * 1000)
        assertEquals(0, ForegroundBudget.allowed(full, now))
        assertEquals(listOf(runs[1], runs[0].copy(start = now, end = now + h)), ForegroundBudget.record(runs, runs[0].copy(start = now, end = now + h)))
    }

    @Test fun refusalsAreSortedByWhatThePhoneDoes() {
        assertEquals(RefusalKind.STOP, refusalKind("limit_reached"))
        assertEquals(RefusalKind.STOP, refusalKind("house_full"))
        assertEquals(RefusalKind.WAIT, refusalKind("slow_down"))
        assertEquals(RefusalKind.WAIT, refusalKind("too_many_uploads"))
        listOf("bad_name", "too_big", "no_videos_folder").forEach { assertEquals(RefusalKind.SKIP, refusalKind(it)) }
        assertEquals(RefusalKind.AWAY, refusalKind("away"))
        listOf("no_owner", "shared_screen").forEach { assertEquals(RefusalKind.NOT_ALLOWED, refusalKind(it)) }
        assertEquals(RefusalKind.NOT_REPLACEABLE, refusalKind("not_replaceable"))
        assertEquals(30_000L, BackupEngine.waitMs(BackupRefused(429, "slow_down", "", retryAfterSec = null)))
        assertEquals(300_000L, BackupEngine.waitMs(BackupRefused(429, "slow_down", "", retryAfterSec = 9999)))
    }
}
