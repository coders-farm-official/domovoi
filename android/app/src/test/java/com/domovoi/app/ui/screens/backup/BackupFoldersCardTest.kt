package com.domovoi.app.ui.screens.backup

import androidx.activity.compose.LocalActivityResultRegistryOwner
import androidx.activity.result.ActivityResultRegistry
import androidx.activity.result.ActivityResultRegistryOwner
import androidx.activity.result.contract.ActivityResultContract
import androidx.compose.runtime.CompositionLocalProvider
import androidx.core.app.ActivityOptionsCompat
import com.domovoi.app.backup.BackupFolder
import com.domovoi.app.backup.BackupWords
import com.domovoi.app.backup.FolderKind
import com.domovoi.app.backup.MediaAccess
import com.domovoi.app.testing.HeadlessUi
import com.domovoi.app.testing.NodeTree
import com.domovoi.app.testing.composeTest
import com.domovoi.app.testing.textButton
import com.domovoi.app.testing.texts
import com.domovoi.app.testing.withHeadlessWindow
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The backup screen's folders card, composed on the JVM: with only some
 * photos allowed (Android 14+) it says plainly that only the selected ones
 * are backed up, and "change selection" asks Android again, with the
 * selection permission in the request so the selection is offered.
 */
class BackupFoldersCardTest {
    private val camera = BackupFolder(FolderKind.CAMERA_KEY, "Camera", FolderKind.CAMERA)
    private val picked = BackupFolder("android-folder-1", "Documents", FolderKind.PICKED, "content://tree/1")
    private val launched = mutableListOf<Any?>()

    private val registry = object : ActivityResultRegistryOwner {
        override val activityResultRegistry = object : ActivityResultRegistry() {
            override fun <I, O> onLaunch(requestCode: Int, contract: ActivityResultContract<I, O>, input: I, options: ActivityOptionsCompat?) {
                launched += input
            }
        }
    }

    private fun show(folders: List<BackupFolder>, access: MediaAccess, tap: String? = null): List<String> {
        val tree = NodeTree()
        var shown = emptyList<String>()
        withHeadlessWindow {
            composeTest(tree) {
                setContent {
                    HeadlessUi {
                        CompositionLocalProvider(LocalActivityResultRegistryOwner provides registry) {
                            FoldersCard(folders, access, onAccessAsked = {}, onChange = {})
                        }
                    }
                }
                settle(untilQuiet = false, frames = 5)
                shown = tree.texts()
                tap?.let { tree.textButton(it).click() }
            }
        }
        return shown
    }

    @Test fun onlyTheSelectedPhotosAreSaidToBeBackedUpWithAWayToChange() {
        val shown = show(listOf(camera), MediaAccess.SELECTED, tap = BackupWords.CHANGE_SELECTION)
        assertTrue(shown.toString(), BackupWords.SELECTED_ONLY in shown)
        assertTrue(shown.toString(), BackupWords.CHANGE_SELECTION in shown)
        assertEquals("change selection asks Android once", 1, launched.size)
        @Suppress("UNCHECKED_CAST")
        val asked = (launched.single() as Array<String>).toList()
        assertTrue(asked.toString(), "android.permission.READ_MEDIA_VISUAL_USER_SELECTED" in asked || asked == listOf("android.permission.READ_EXTERNAL_STORAGE"))
    }

    @Test fun everyPhotoAllowedSaysNothing() {
        val shown = show(listOf(camera), MediaAccess.ALL)
        assertFalse(shown.toString(), BackupWords.SELECTED_ONLY in shown)
        assertFalse(BackupWords.CHANGE_SELECTION in shown)
    }

    @Test fun noAccessAsksForIt() {
        val shown = show(listOf(camera), MediaAccess.NONE)
        assertTrue(shown.toString(), BackupWords.ALLOW_MEDIA in shown)
        assertTrue("allow access" in shown)
    }

    @Test fun onlyPickedFoldersDontCareAboutPhotoAccess() {
        val shown = show(listOf(picked), MediaAccess.SELECTED)
        assertFalse(shown.toString(), BackupWords.SELECTED_ONLY in shown)
    }
}
