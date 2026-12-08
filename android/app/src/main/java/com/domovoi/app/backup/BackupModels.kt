package com.domovoi.app.backup

import kotlinx.serialization.Serializable
import java.io.InputStream

/** A folder this phone backs up. [key] is the phone's stable id for it
 *  (POST /folders), [kind] one of [FolderKind]; [uri] is a folder pick's
 *  tree uri. */
@Serializable
data class BackupFolder(val key: String, val label: String, val kind: String, val uri: String? = null)

object FolderKind {
    /** The camera's photos and videos (MediaStore, the "Camera" album). */
    const val CAMERA = "camera"

    /** Screenshots (MediaStore, the "Screenshots" album). */
    const val SCREENSHOTS = "screenshots"

    /** A folder picked through the system folder picker (Storage Access Framework). */
    const val PICKED = "picked"

    const val CAMERA_KEY = "android-camera"
    const val SCREENSHOTS_KEY = "android-screenshots"
}

/**
 * One file in a backed-up folder. [path] is its place inside the folder,
 * "/"-separated; [ref] is how the source opens it (a content uri). [media]:
 * a MediaStore photo or video, which hides the photo's place unless the
 * app reads the original (ACCESS_MEDIA_LOCATION, Android 10+).
 */
data class PhoneFile(
    val path: String,
    val size: Long,
    val mtimeMs: Long?,
    val ref: String,
    val media: Boolean = false,
)

/** Where the files come from: MediaStore and folder picks on the phone
 *  (BackupSources.kt), byte arrays in the tests. */
interface BackupSource {
    /** Whether the phone may read photos' original bytes now (with their place). */
    val readsOriginals: Boolean

    /** The files in [folder] now. Throws when the folder can't be read. */
    suspend fun list(folder: BackupFolder): List<PhoneFile>

    /** [file]'s bytes from [offset], read as the original ([original]) or as
     *  Android hands them to any app (the place left out). */
    fun open(file: PhoneFile, original: Boolean, offset: Long = 0): InputStream
}
