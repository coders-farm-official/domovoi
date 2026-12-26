package com.domovoi.app.backup

import com.domovoi.app.data.LocalMedia
import com.domovoi.app.ui.components.MediaRead
import com.domovoi.app.ui.components.listIsStale
import com.domovoi.app.ui.components.permissionOffBody
import com.domovoi.app.ui.components.pointToSettings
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
        assertEquals(MediaAccess.PHOTOS_ONLY, mediaAccessOf(34, grants(images)))
        assertEquals("allow all for videos alone", MediaAccess.VIDEOS_ONLY, mediaAccessOf(34, grants(videos, selected)))
        assertEquals(MediaAccess.PHOTOS_ONLY, mediaAccessOf(36, grants(images, selected)))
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
        assertEquals(BackupWords.VIDEOS_ONLY, BackupWords.mediaLine(MediaAccess.VIDEOS_ONLY, presetChosen = true))
        assertEquals(BackupWords.PHOTOS_ONLY, BackupWords.mediaLine(MediaAccess.PHOTOS_ONLY, presetChosen = true))
        assertTrue(BackupWords.VIDEOS_ONLY.startsWith("Videos"))
        assertTrue(BackupWords.PHOTOS_ONLY.startsWith("Photos"))
        assertNull("every photo: nothing to say", BackupWords.mediaLine(MediaAccess.ALL, presetChosen = true))
        assertNull("only picked folders: photo access doesn't matter", BackupWords.mediaLine(MediaAccess.SELECTED, presetChosen = false))
        assertEquals("change selection", BackupWords.CHANGE_SELECTION)
    }

    private val audio = "android.permission.READ_MEDIA_AUDIO"

    private fun readable(sdk: Int, permission: String, vararg held: String) =
        LocalMedia.readable(sdk, permission, grants(*held))

    @Test fun beforeAndroid13OnlyTheStoragePermissionCounts() {
        for (sdk in listOf(26, 32)) {
            assertTrue(readable(sdk, legacy, legacy))
            assertFalse(readable(sdk, legacy))
        }
    }

    @Test fun android13HasNoSelection() {
        assertTrue(readable(33, images, images))
        assertTrue(readable(33, videos, videos))
        assertFalse("one kind says nothing about the other", readable(33, images, videos))
        assertFalse(readable(33, videos, images))
        assertFalse(readable(33, images, selected))
        assertFalse(readable(33, images))
    }

    @Test fun android14AllowAllForOneKindDoesNotOpenTheOther() {
        for (sdk in listOf(34, 36)) {
            // "Allow all" from Videos: Android adds the selection permission too.
            assertTrue(readable(sdk, videos, videos, selected))
            assertFalse(readable(sdk, images, videos, selected))
            assertTrue(readable(sdk, images, images, selected))
            assertFalse(readable(sdk, videos, images, selected))
            assertTrue(readable(sdk, images, images, videos, selected))
            assertTrue(readable(sdk, videos, images, videos))
        }
    }

    @Test fun android14SelectPhotosOpensBothButNeverMusic() {
        assertTrue(readable(34, images, selected))
        assertTrue(readable(34, videos, selected))
        assertFalse(readable(34, audio, selected))
        assertTrue(readable(34, audio, audio))
        assertFalse(readable(34, images))
    }

    @Test fun theSettingsAreOfferedOnlyWhenAndroidHasNoReasonLeftToShow() {
        assertTrue(pointToSettings(listOf(images)) { false })
        assertTrue(pointToSettings(listOf(images, videos)) { false })
        assertFalse("it can still ask", pointToSettings(listOf(images, videos)) { it == videos })
        assertFalse("nothing missing", pointToSettings(emptyList()) { false })
    }

    @Test fun theWayToTheSettingsNamesOnlyWhatIsOffAndTheRightPage() {
        fun body(sdk: Int, vararg missing: String) = permissionOffBody(sdk, missing.toList())
        assertTrue(body(34, images, videos).contains("your photos and videos."))
        assertTrue(body(34, images).contains("your photos."))
        assertTrue(body(34, videos).contains("your videos."))
        assertTrue(body(34, images).contains("then Photos and videos,"))
        assertTrue(body(34, audio).contains("your music."))
        assertTrue(body(34, audio).contains("then Music and audio,"))
        assertTrue(body(30, legacy).contains("your photos, videos and music."))
        assertTrue(body(30, legacy).contains("Storage"))
    }

    @Test fun aListIsReadAgainOnReturnWhenAccessChangedOrIsASelection() {
        val none = MediaRead(readable = false, onlySelected = false)
        val some = MediaRead(readable = true, onlySelected = true)
        val all = MediaRead(readable = true, onlySelected = false)
        assertTrue("another selection looks the same to the permissions", listIsStale(some, some))
        assertTrue("allowed all in settings", listIsStale(some, all))
        assertTrue(listIsStale(all, some))
        assertTrue(listIsStale(none, all))
        assertFalse("nothing changed", listIsStale(all, all))
        assertFalse("nothing to read", listIsStale(all, none))
        assertFalse(listIsStale(none, none))
    }

    @Test fun photosAndVideosAreAskedForTogether() {
        for (permission in listOf(images, videos)) {
            assertArrayEquals(arrayOf(images, videos, selected), LocalMedia.permissionsToAsk(34, permission))
            assertArrayEquals(arrayOf(images, videos), LocalMedia.permissionsToAsk(33, permission))
        }
        assertArrayEquals(arrayOf(audio), LocalMedia.permissionsToAsk(34, audio))
        assertArrayEquals(arrayOf(legacy), LocalMedia.permissionsToAsk(30, legacy))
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
