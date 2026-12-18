package com.domovoi.app.backup

import com.domovoi.app.ui.screens.chat.PhotoSize
import com.domovoi.app.ui.screens.chat.chatPhotoSize
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit
import java.io.File

/*
 * The JPEG copy of a HEIC/HEIF photo, the pure part (HEIC-ON-PHONE.md §2,
 * owner-answered in core-0230/0233). Phone backup sends the original as it
 * is, then a JPEG beside it with the same base name (IMG_1.HEIC, then
 * IMG_1.jpg); the house pairs the two by NAME only, so Photos shows one
 * picture and thumbnails, understands and shares the JPEG.
 *
 * - Which files: those whose bytes sniff as HEIC or HEIF, whatever the name.
 * - Size: at most 4096 px on the long edge, never enlarged.
 * - JPEG quality 85, sRGB, upright (orientation applied, the tag set to 1).
 * - Metadata: the allowlist below (dates, camera, GPS), nothing else.
 * - Android 9+ with a HEIF decoder makes copies; Android 8 backs up the
 *   original only and the screen says so.
 * HeicConvert.kt is the Android half.
 */

internal const val COPY_MAX_EDGE = 4096
internal const val COPY_JPEG_QUALITY = 85

/** A HEIC larger than this isn't decoded at all (a damaged header, or no photo). */
internal const val COPY_MAX_SOURCE_PIXELS = 250_000_000L

/** A house path segment's limit (§3.13b): 255 bytes of UTF-8. */
internal const val SEGMENT_MAX_BYTES = 255

/** The size a copy gets: its own shape, at most [COPY_MAX_EDGE] on the long edge, never enlarged. */
internal fun copySize(width: Int, height: Int): PhotoSize =
    chatPhotoSize(width, height, maxEdge = COPY_MAX_EDGE, maxPixels = Long.MAX_VALUE)

/**
 * Whether this phone can make copies at all: null when it can, else the
 * reason it can't ([CopyState.NEEDS_ANDROID_9] before Android 9,
 * [CopyState.NO_DECODER] on a phone without a HEIF decoder).
 */
internal fun copyUnavailable(sdk: Int, decoderPresent: Boolean): String? = when {
    sdk < 28 -> CopyState.NEEDS_ANDROID_9
    !decoderPresent -> CopyState.NO_DECODER
    else -> null
}

/**
 * The copy's path for the original at [path] (inside its folder,
 * "/"-separated): the last extension replaced by lower-case `.jpg`
 * (`2024/IMG_0001.HEIC` → `2024/IMG_0001.jpg`). When that name is already
 * taken in the folder ([taken]: every path in it, compared without case,
 * since a Windows house treats `.JPG` and `.jpg` as one name, and the copies
 * already planned), the whole original name plus `.jpg`
 * (`IMG_0001.HEIC.jpg`). Null when neither fits the house's 255-byte
 * segment rule: then no copy, never a cut name.
 */
internal fun copyPath(path: String, taken: Set<String>): String? {
    val dir = path.substringBeforeLast('/', "")
    val name = path.substringAfterLast('/')
    val stem = name.substringBeforeLast('.', name).ifEmpty { name }
    fun at(n: String) = if (dir.isEmpty()) n else "$dir/$n"
    val first = "$stem.jpg"
    if (fits(first) && at(first).lowercase() !in taken && at(first) != path) return at(first)
    val fallback = "$name.jpg"
    if (fits(fallback) && at(fallback).lowercase() !in taken) return at(fallback)
    return null
}

/**
 * The edit's path for the photo at [path] (160-0025): `<stem>-edited.<ext>`
 * (`2024/IMG_0001-edited.jpg`), or, when that name is taken, the whole
 * name plus `-edited` (`IMG_0001.HEIC-edited.jpg`), the same fallback as the
 * copy's. Null when neither fits a segment.
 */
internal fun editPath(path: String, ext: String, taken: Set<String>): String? {
    val dir = path.substringBeforeLast('/', "")
    val name = path.substringAfterLast('/')
    val stem = name.substringBeforeLast('.', name).ifEmpty { name }
    fun at(n: String) = if (dir.isEmpty()) n else "$dir/$n"
    val first = "$stem-edited.$ext"
    if (fits(first) && at(first).lowercase() !in taken) return at(first)
    val fallback = "$name-edited.$ext"
    if (fits(fallback) && at(fallback).lowercase() !in taken) return at(fallback)
    return null
}

/** Whether [path]'s last segment is an edit's name (`-edited` at the end of
 *  its stem, any case): the only kind of file the house replaces or removes. */
internal fun isEditName(path: String): Boolean {
    val name = path.substringAfterLast('/')
    return name.substringBeforeLast('.', name).lowercase().endsWith("-edited")
}

private fun fits(segment: String) = segment.toByteArray(Charsets.UTF_8).size <= SEGMENT_MAX_BYTES

/**
 * The EXIF tags a copy keeps (HEIC plan §2, "Metadata kept"): when it was
 * taken, the camera and its settings, and the GPS block. Not MakerNote, XMP,
 * the thumbnail, the pixel sizes or the old orientation. The names are
 * ExifInterface's tag names.
 */
internal val COPY_EXIF_TAGS: List<String> = listOf(
    "DateTimeOriginal", "OffsetTimeOriginal", "SubSecTimeOriginal",
    "DateTimeDigitized", "OffsetTimeDigitized", "SubSecTimeDigitized",
    "Make", "Model", "LensModel",
    "FNumber", "ExposureTime", "PhotographicSensitivity", "FocalLength", "Flash",
    "GPSVersionID", "GPSLatitudeRef", "GPSLatitude", "GPSLongitudeRef", "GPSLongitude",
    "GPSAltitudeRef", "GPSAltitude", "GPSTimeStamp", "GPSDateStamp",
    "GPSImgDirectionRef", "GPSImgDirection", "GPSSpeedRef", "GPSSpeed", "GPSHPositioningError",
)

internal const val EXIF_ORIENTATION = "Orientation"

/**
 * The tags to write on a copy, from the original's [read]: only the
 * allowlist, blank values left out, and the orientation set to 1 (normal),
 * since the pixels are already upright. Never another tag.
 */
internal fun copyExif(read: (String) -> String?): Map<String, String> {
    val out = LinkedHashMap<String, String>()
    COPY_EXIF_TAGS.forEach { t -> read(t)?.trim()?.takeIf { it.isNotEmpty() }?.let { out[t] = it } }
    out[EXIF_ORIENTATION] = "1"
    return out
}

/**
 * The copies' temporary files (HEIC plan §2, "Temp files"): one folder,
 * at most [max] files at once, every file deleted after use, and the folder
 * emptied at the start of each run (a stopped run leaves nothing behind
 * for long).
 */
internal class CopyTemps(private val dir: File, max: Int = 2) {
    private val permits = Semaphore(max)
    private var serial = 0

    fun cleanAll() {
        dir.listFiles()?.forEach { it.delete() }
    }

    /** Hold one temporary file for [block]; it is deleted afterwards, whatever happens. */
    suspend fun <T> use(block: suspend (File) -> T): T = permits.withPermit {
        dir.mkdirs()
        val f = synchronized(this) { File(dir, "copy-${System.nanoTime()}-${serial++}.jpg") }
        try {
            block(f)
        } finally {
            f.delete()
            File(f.path + ".tmp").delete()
        }
    }

    fun count(): Int = dir.listFiles()?.size ?: 0
}

/** What making one copy came to. */
sealed interface CopyOutcome {
    data object Made : CopyOutcome
    /** [reason]: `damaged`, `too_large`, `no_decoder`, `out_of_memory`, `unreadable`. */
    data class Failed(val reason: String) : CopyOutcome
}

/** Makes a copy; the Android one is HeicConvert.kt. */
interface CopyMaker {
    /** Null when this phone can make copies, else why not ([copyUnavailable]). */
    val unavailable: String?

    /** Write [file]'s JPEG copy to [out], read the way its hash was taken ([original]). */
    suspend fun make(file: PhoneFile, original: Boolean, out: File): CopyOutcome
}

/** How many times a failed copy is tried: once, then once more on a later run (HEIC plan §2). */
internal const val COPY_TRIES = 2

/** Whether the copy step should try (again) for this entry. */
internal fun copyWanted(entry: FileEntry, houseLostIt: Boolean = false): Boolean {
    if (!entry.heif) return false
    val c = entry.copy ?: return true
    if (c.sent) return houseLostIt
    val reason = c.failedReason ?: return true
    if (reason == CopyState.NEEDS_ANDROID_9 || reason == CopyState.NO_DECODER) return false
    return c.tries < COPY_TRIES
}
