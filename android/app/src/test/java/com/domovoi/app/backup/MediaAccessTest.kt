package com.domovoi.app.backup

import com.domovoi.app.data.LocalMedia
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.w3c.dom.Element
import java.io.File
import javax.xml.parsers.DocumentBuilderFactory

/**
 * Android 14+ partial photo access (READ_MEDIA_VISUAL_USER_SELECTED): the
 * person may allow only the photos and videos they select. Then backup
 * backs up those, the backup screen says so plainly with "change selection",
 * and the Files and Videos tabs open on what was selected.
 */
class MediaAccessTest {
    private val images = "android.permission.READ_MEDIA_IMAGES"
    private val videos = "android.permission.READ_MEDIA_VIDEO"
    private val selected = "android.permission.READ_MEDIA_VISUAL_USER_SELECTED"
    private val legacy = "android.permission.READ_EXTERNAL_STORAGE"

    private fun grants(vararg held: String): (String) -> Boolean = { it in held }

    @Test fun android14AsksForTheSelectionInTheSameRequest() {
        assertArrayEquals(arrayOf(images, videos, selected), mediaReadPermissions(34))
        assertArrayEquals(arrayOf(images, videos, selected), mediaReadPermissions(36))
        assertArrayEquals("Android 13 has no partial choice", arrayOf(images, videos), mediaReadPermissions(33))
        assertArrayEquals(arrayOf(legacy), mediaReadPermissions(26))
    }

    @Test fun allPhotosSelectedOnesOrNone() {
        assertEquals(MediaAccess.ALL, mediaAccessOf(34, grants(images, videos)))
        assertEquals("all, even with the selection still on record", MediaAccess.ALL, mediaAccessOf(34, grants(images, videos, selected)))
        assertEquals(MediaAccess.SELECTED, mediaAccessOf(34, grants(selected)))
        assertEquals(MediaAccess.SELECTED, mediaAccessOf(35, grants(selected)))
        assertEquals("photos only: videos are what was selected, if any", MediaAccess.SELECTED, mediaAccessOf(34, grants(images)))
        assertEquals(MediaAccess.NONE, mediaAccessOf(34, grants()))
    }

    @Test fun beforeAndroid14ThereIsNoSelection() {
        assertEquals(MediaAccess.ALL, mediaAccessOf(33, grants(images, videos)))
        assertEquals("the selection permission means nothing on 13", MediaAccess.NONE, mediaAccessOf(33, grants(selected)))
        assertEquals(MediaAccess.NONE, mediaAccessOf(33, grants(images)))
        assertEquals(MediaAccess.ALL, mediaAccessOf(30, grants(legacy)))
        assertEquals(MediaAccess.NONE, mediaAccessOf(30, grants(images, videos)))
    }

    @Test fun theScreenSaysOnlyTheSelectedOnesAreBackedUp() {
        assertEquals(BackupWords.SELECTED_ONLY, BackupWords.mediaLine(MediaAccess.SELECTED, presetChosen = true))
        assertTrue(BackupWords.SELECTED_ONLY.startsWith("Only the photos and videos you selected"))
        assertTrue(BackupWords.SELECTED_ONLY.contains("backed up"))
        assertEquals(BackupWords.ALLOW_MEDIA, BackupWords.mediaLine(MediaAccess.NONE, presetChosen = true))
        assertNull("every photo: nothing to say", BackupWords.mediaLine(MediaAccess.ALL, presetChosen = true))
        assertNull("only picked folders: photo access doesn't matter", BackupWords.mediaLine(MediaAccess.SELECTED, presetChosen = false))
        assertEquals("change selection", BackupWords.CHANGE_SELECTION)
    }

    /** Files' photos and the Videos tab ask for one permission each; a
     *  selection counts for both, never for music. */
    @Test fun aSelectionOpensThePhotosAndVideosTabsOnly() {
        assertTrue(LocalMedia.grantedOrSelected(34, images, grants(selected)))
        assertTrue(LocalMedia.grantedOrSelected(34, videos, grants(selected)))
        assertFalse(LocalMedia.grantedOrSelected(34, "android.permission.READ_MEDIA_AUDIO", grants(selected)))
        assertFalse(LocalMedia.grantedOrSelected(33, images, grants(selected)))
        assertTrue(LocalMedia.grantedOrSelected(33, images, grants(images)))
        assertFalse(LocalMedia.grantedOrSelected(34, images, grants()))
    }

    /** Declared, so a selection lasts rather than ending when the app
     *  leaves the screen (Android's compatibility mode). */
    @Test fun theManifestDeclaresTheSelectionPermission() {
        val f = listOf(File("src/main/AndroidManifest.xml"), File("app/src/main/AndroidManifest.xml")).first { it.isFile }
        val doc = DocumentBuilderFactory.newInstance().apply { isNamespaceAware = true }.newDocumentBuilder().parse(f)
        val nodes = doc.getElementsByTagName("uses-permission")
        val names = (0 until nodes.length).map { (nodes.item(it) as Element).getAttributeNS("http://schemas.android.com/apk/res/android", "name") }
        assertEquals(1, names.count { it == selected })
        assertTrue(images in names && videos in names)
    }
}
