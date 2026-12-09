package com.domovoi.app.backup

import com.domovoi.app.ui.screens.chat.PhotoSize
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The JPEG copy's pure rules (HEIC-ON-PHONE.md §2 and §4 T1-T5, owner
 * answers core-0233, edits 160-0025): which phones make copies, the
 * names (and their collision fallback), the 4096 px cap, the EXIF
 * allowlist, and when a failed copy is tried again.
 */
class HeicCopyTest {
    @Test fun theCopyIsTheSameBaseNameAsLowerCaseJpg() {
        assertEquals("IMG_1.jpg", copyPath("IMG_1.HEIC", setOf("img_1.heic")))
        assertEquals("a/b.jpg", copyPath("a/b.heif", setOf("a/b.heif")))
        assertEquals("x.y.jpg", copyPath("x.y.HEIC", setOf("x.y.heic")))
        assertEquals("noext.jpg", copyPath("noext", setOf("noext")))
    }

    @Test fun aTakenNameFallsBackToTheWholeNamePlusJpg() {
        // A real IMG_1.JPG beside it: the same name on a case-blind house.
        assertEquals("IMG_1.HEIC.jpg", copyPath("IMG_1.HEIC", setOf("img_1.heic", "img_1.jpg")))
        // IMG_1.HEIC and IMG_1.HEIF together: the second gets the fallback.
        val taken = mutableSetOf("img_1.heic", "img_1.heif")
        val first = copyPath("IMG_1.HEIC", taken)!!
        taken += first.lowercase()
        assertEquals("IMG_1.jpg", first)
        assertEquals("IMG_1.HEIF.jpg", copyPath("IMG_1.HEIF", taken))
        // A HEIC named .jpg: never its own name.
        assertEquals("photo.jpg.jpg", copyPath("photo.jpg", setOf("photo.jpg")))
    }

    @Test fun aNameTooLongForASegmentGetsNoCopyNeverACutName() {
        val long = "a".repeat(250) + ".HEIC"
        assertEquals("a".repeat(250) + ".jpg", copyPath(long, setOf(long.lowercase())))
        val tooLong = "b".repeat(252) + ".HEIC"
        assertNull(copyPath(tooLong, setOf(tooLong.lowercase(), "b".repeat(252).lowercase() + ".jpg")))
        // Bytes, not characters: 85 three-byte letters are 255 bytes.
        val wide = "あ".repeat(84) + ".HEIC"
        assertNull(copyPath(wide, setOf(wide.lowercase())))
    }

    @Test fun editsAreStemEditedWithTheSameFallback() {
        assertEquals("IMG_1-edited.jpg", editPath("IMG_1.HEIC", "jpg", setOf("img_1.heic")))
        assertEquals("2024/IMG_2-edited.jpg", editPath("2024/IMG_2.jpg", "jpg", setOf("2024/img_2.jpg")))
        assertEquals("IMG_1.HEIC-edited.jpg", editPath("IMG_1.HEIC", "jpg", setOf("img_1.heic", "img_1-edited.jpg")))
        assertTrue(isEditName("IMG_1-edited.jpg"))
        assertTrue("any case", isEditName("a/IMG_1-EDITED.JPG"))
        assertTrue(isEditName("IMG_1.HEIC-edited.jpg"))
        assertFalse(isEditName("IMG_1.jpg"))
        assertFalse(isEditName("edited/IMG_1.jpg"))
    }

    @Test fun theCopyIsAtMost4096OnTheLongEdgeAndNeverEnlarged() {
        assertEquals(PhotoSize(4032, 3024), copySize(4032, 3024))           // 12 MP stays full size
        assertEquals(PhotoSize(3024, 4032), copySize(3024, 4032))
        assertEquals(PhotoSize(4096, 3072), copySize(5712, 4284))           // 24 MP
        assertEquals(PhotoSize(4096, 3072), copySize(8064, 6048))           // 48 MP
        assertEquals(PhotoSize(3072, 4096), copySize(6048, 8064))           // portrait
        assertEquals(PhotoSize(4096, 3072), copySize(8160, 6120))           // 50 MP
        assertEquals(PhotoSize(4096, 2304), copySize(16384, 9216))          // 150 MP
        assertEquals(PhotoSize(640, 480), copySize(640, 480))
    }

    @Test fun onlyNinePlusWithADecoderMakesCopies() {
        assertEquals(CopyState.NEEDS_ANDROID_9, copyUnavailable(26, decoderPresent = false))
        assertEquals(CopyState.NEEDS_ANDROID_9, copyUnavailable(27, decoderPresent = true))
        assertEquals(CopyState.NO_DECODER, copyUnavailable(28, decoderPresent = false))
        assertNull(copyUnavailable(28, decoderPresent = true))
        assertNull(copyUnavailable(36, decoderPresent = true))
    }

    @Test fun theCopyKeepsDatesCameraAndPlaceAndNothingElse() {
        val original = mapOf(
            "DateTimeOriginal" to "2024:07:04 18:30:00", "OffsetTimeOriginal" to "+02:00",
            "SubSecTimeOriginal" to "123", "Make" to "Apple", "Model" to "iPhone 14",
            "GPSLatitude" to "52/1,31/1,0/1", "GPSLatitudeRef" to "N",
            "GPSLongitude" to "13/1,24/1,0/1", "GPSLongitudeRef" to "E",
            "Orientation" to "6", "MakerNote" to "secret", "Xmp" to "<x/>",
            "ImageWidth" to "4032", "ImageLength" to "3024", "ThumbnailImage" to "...",
            "FNumber" to "  ", "Flash" to "16",
        )
        val out = copyExif { original[it] }
        assertEquals("1", out["Orientation"])
        assertEquals("2024:07:04 18:30:00", out["DateTimeOriginal"])
        assertEquals("+02:00", out["OffsetTimeOriginal"])
        assertEquals("52/1,31/1,0/1", out["GPSLatitude"])
        assertEquals("E", out["GPSLongitudeRef"])
        assertEquals("16", out["Flash"])
        listOf("MakerNote", "Xmp", "ImageWidth", "ImageLength", "ThumbnailImage", "FNumber").forEach {
            assertFalse("$it must not be copied", it in out)
        }
        assertTrue(out.keys.all { it in COPY_EXIF_TAGS || it == "Orientation" })
        assertEquals(85, COPY_JPEG_QUALITY)
    }

    @Test fun aFailedCopyIsTriedTwiceAtMostAndAndroid8NotAgain() {
        val heicEntry = FileEntry(size = 1, sha = "s", kind = "HEIC", base = "s")
        assertTrue(copyWanted(heicEntry))
        assertFalse("not a HEIC", copyWanted(heicEntry.copy(kind = "JPEG")))
        assertFalse("AVIF: the house reads it", copyWanted(heicEntry.copy(kind = "AVIF")))
        assertTrue(copyWanted(heicEntry.copy(copy = CopyEntry("x.jpg", state = CopyState.failed("damaged"), tries = 1))))
        assertFalse(copyWanted(heicEntry.copy(copy = CopyEntry("x.jpg", state = CopyState.failed("damaged"), tries = 2))))
        assertFalse(copyWanted(heicEntry.copy(copy = CopyEntry("", state = CopyState.failed(CopyState.NEEDS_ANDROID_9)))))
        val sent = heicEntry.copy(copy = CopyEntry("x.jpg", "c", 3, CopyState.SENT))
        assertFalse(copyWanted(sent))
        assertTrue("the house lost it", copyWanted(sent, houseLostIt = true))
    }

    @Test fun theSnifferDecidesNotTheName() {
        assertEquals("HEIC", photoKindOf(heic("x")))
        assertEquals("JPEG", photoKindOf(jpeg("x")))
        assertNull(photoKindOf("plain text".toByteArray()))
        val entry = FileEntry(size = 1, sha = "s", kind = photoKindOf(heic("x")))
        assertTrue(entry.heif)
    }
}
