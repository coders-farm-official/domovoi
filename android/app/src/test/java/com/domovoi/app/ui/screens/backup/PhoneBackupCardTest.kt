package com.domovoi.app.ui.screens.backup

import com.domovoi.app.backup.BackupFolder
import com.domovoi.app.backup.BackupReport
import com.domovoi.app.backup.BackupSettings
import com.domovoi.app.backup.FolderKind
import com.domovoi.app.backup.Outcome
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/**
 * Home's phone backup card: offered once to a phone that belongs to a
 * person (never to a shared screen or a phone with no owner), put away by
 * "not now", and afterwards shown only when the last run needs the person.
 */
class PhoneBackupCardTest {
    private val fresh = BackupSettings()
    private val camera = BackupFolder(FolderKind.CAMERA_KEY, "Camera", FolderKind.CAMERA)

    @Test fun offeredOnceToAPhoneThatBelongsToAPerson() {
        assertEquals("Back up this phone", backupCardText(true, fresh, null, 0)!!.first)
        assertNull("shared screen, room mode, no owner", backupCardText(false, fresh, null, 0))
        assertNull("not now", backupCardText(true, fresh.copy(cardDismissed = true), null, 0))
    }

    @Test fun onceSetUpItSpeaksOnlyWhenTheRunNeedsThePerson() {
        val set = fresh.copy(started = true, folders = listOf(camera))
        assertNull(backupCardText(true, set, BackupReport(Outcome.DONE, uploaded = 3), 0))
        assertNull("away is only paused", backupCardText(true, set, BackupReport(Outcome.AWAY), 0))
        val limit = "You've reached your 50 GB phone backup limit. An admin can change it in Settings → Household → People."
        assertEquals(limit, backupCardText(true, set, BackupReport(Outcome.STOPPED, detail = limit), 0)!!.second)
        assertEquals(
            "Backed up just now. Everything was already on the house. 2 not backed up.",
            backupCardText(true, set, BackupReport(Outcome.DONE, skippedCount = 2), 0)!!.second,
        )
    }
}
