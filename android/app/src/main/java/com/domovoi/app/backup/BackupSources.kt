package com.domovoi.app.backup

import android.Manifest
import android.content.ContentResolver
import android.content.ContentUris
import android.content.Context
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.provider.DocumentsContract
import android.provider.MediaStore
import androidx.core.content.ContextCompat
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.io.FileInputStream
import java.io.FileNotFoundException
import java.io.InputStream
import java.security.MessageDigest

/*
 * Where phone backup reads files (API_REFERENCE §3.13b; 160-0005: "Camera
 * and Screenshots via MediaStore, other folders via SAF"):
 *
 * - Camera and Screenshots: MediaStore's photos and videos in the album of
 *   that name (READ_MEDIA_IMAGES/VIDEO, or READ_EXTERNAL_STORAGE before
 *   Android 13). On Android 14+ the person may allow only some photos
 *   (READ_MEDIA_VISUAL_USER_SELECTED): MediaStore then lists just those, so
 *   just those are backed up, and the backup screen says so (MediaAccess).
 *   On Android 10+ a photo's place is hidden from apps unless
 *   the app holds ACCESS_MEDIA_LOCATION and asks for the original
 *   (MediaStore.setRequireOriginal); without it the bytes, and so the hash,
 *   lack the place (HEIC plan A.5, the bug this fixes).
 * - Any other folder: the system folder picker's grant (Storage Access
 *   Framework), walked by name; its path inside the folder is the names
 *   joined by "/".
 */

/**
 * The permissions the Camera and Screenshots presets ask for. From Android 14
 * READ_MEDIA_VISUAL_USER_SELECTED is asked in the same request, so Android's
 * prompt offers "Select photos and videos" as well as "Allow all", and a
 * partial choice lasts (without it in the manifest, Android grants a partial
 * choice only until the app leaves the screen). Asking again shows the
 * selection again: that is the backup screen's "change selection".
 */
fun mediaReadPermissions(sdk: Int = Build.VERSION.SDK_INT): Array<String> = when {
    sdk >= 34 -> arrayOf(
        Manifest.permission.READ_MEDIA_IMAGES, Manifest.permission.READ_MEDIA_VIDEO,
        Manifest.permission.READ_MEDIA_VISUAL_USER_SELECTED,
    )
    sdk >= 33 -> arrayOf(Manifest.permission.READ_MEDIA_IMAGES, Manifest.permission.READ_MEDIA_VIDEO)
    else -> arrayOf(Manifest.permission.READ_EXTERNAL_STORAGE)
}

/** How much of the phone's photos and videos the app may read. */
enum class MediaAccess {
    /** Every photo and video. */
    ALL,

    /** Only those the person selected (Android 14+, "Select photos and
     *  videos"); MediaStore answers with just those. */
    SELECTED,

    /** Every video, but not the photos (Android 14+: an older "allow all"
     *  for videos alone). */
    VIDEOS_ONLY,

    /** Every photo, but not the videos. */
    PHOTOS_ONLY,

    NONE,
}

/**
 * [MediaAccess] from what Android granted ([granted] answers per permission):
 * ALL with both READ_MEDIA_IMAGES and READ_MEDIA_VIDEO (READ_EXTERNAL_STORAGE
 * before Android 13); on Android 14+ one of the two is VIDEOS_ONLY or
 * PHOTOS_ONLY (the other kind is then only what was selected, or nothing),
 * and SELECTED is the selection permission alone. Pure, so the JVM tests
 * cover every case.
 */
fun mediaAccessOf(sdk: Int, granted: (String) -> Boolean): MediaAccess {
    if (sdk < 33) return if (granted(Manifest.permission.READ_EXTERNAL_STORAGE)) MediaAccess.ALL else MediaAccess.NONE
    val images = granted(Manifest.permission.READ_MEDIA_IMAGES)
    val videos = granted(Manifest.permission.READ_MEDIA_VIDEO)
    if (images && videos) return MediaAccess.ALL
    return when {
        sdk >= 34 && videos -> MediaAccess.VIDEOS_ONLY
        sdk >= 34 && images -> MediaAccess.PHOTOS_ONLY
        sdk >= 34 && granted(Manifest.permission.READ_MEDIA_VISUAL_USER_SELECTED) -> MediaAccess.SELECTED
        // Android 13 has no partial choice: one of the two alone is not enough
        // for the presets, which hold both photos and videos.
        else -> MediaAccess.NONE
    }
}

fun mediaAccess(context: Context): MediaAccess = mediaAccessOf(Build.VERSION.SDK_INT) {
    ContextCompat.checkSelfPermission(context, it) == PackageManager.PERMISSION_GRANTED
}

/** The photo and video permissions not held. */
fun mediaStillOff(context: Context): List<String> = mediaReadPermissions()
    .filter { it != Manifest.permission.READ_MEDIA_VISUAL_USER_SELECTED }
    .filter { ContextCompat.checkSelfPermission(context, it) != PackageManager.PERMISSION_GRANTED }

/** Whether Camera and Screenshots can be read at all (every photo, or the selected ones). */
fun hasMediaRead(context: Context): Boolean = mediaAccess(context) != MediaAccess.NONE

/** ACCESS_MEDIA_LOCATION matters from Android 10; before it nothing is hidden. */
fun mediaLocationMatters(): Boolean = Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q

fun hasMediaLocation(context: Context): Boolean = !mediaLocationMatters() ||
    ContextCompat.checkSelfPermission(context, Manifest.permission.ACCESS_MEDIA_LOCATION) == PackageManager.PERMISSION_GRANTED

/**
 * [uri] as the original, with the photo's place, when the app may read it
 * that way (Android 10+, ACCESS_MEDIA_LOCATION held); else [uri] as it is.
 * Files' "upload" to the house reads through it too.
 */
fun originalUri(context: Context, uri: Uri): Uri {
    if (Build.VERSION.SDK_INT < Build.VERSION_CODES.Q || !hasMediaLocation(context)) return uri
    if (uri.authority != MediaStore.AUTHORITY) return uri
    return runCatching { MediaStore.setRequireOriginal(uri) }.getOrDefault(uri)
}

/** A folder pick's stable key (1-200 characters): never the tree uri itself. */
fun pickedFolderKey(treeUri: String): String {
    val md = MessageDigest.getInstance("SHA-256").digest(treeUri.toByteArray())
    return "android-folder-" + md.take(12).joinToString("") { "%02x".format(it.toInt() and 0xFF) }
}

internal class AndroidBackupSource(private val context: Context) : BackupSource {
    private val resolver: ContentResolver = context.contentResolver

    override val readsOriginals: Boolean get() = mediaLocationMatters() && hasMediaLocation(context)

    override suspend fun list(folder: BackupFolder): List<PhoneFile> = withContext(Dispatchers.IO) {
        when (folder.kind) {
            FolderKind.CAMERA -> mediaAlbum("Camera")
            FolderKind.SCREENSHOTS -> mediaAlbum("Screenshots")
            else -> tree(Uri.parse(folder.uri ?: throw FileNotFoundException("no folder")))
        }
    }

    /** The uri to read [file] through, as the original or not. */
    fun uriFor(file: PhoneFile, original: Boolean): Uri {
        val uri = Uri.parse(file.ref)
        if (!original || !file.media || Build.VERSION.SDK_INT < Build.VERSION_CODES.Q) return uri
        return runCatching { MediaStore.setRequireOriginal(uri) }.getOrDefault(uri)
    }

    override fun open(file: PhoneFile, original: Boolean, offset: Long): InputStream {
        val uri = uriFor(file, original)
        val stream = try {
            resolver.openFileDescriptor(uri, "r")?.let { pfd ->
                ParcelInput(pfd).also { if (offset > 0) it.channel.position(offset) }
            }
        } catch (e: SecurityException) {
            throw FileNotFoundException("this phone may not read ${file.path}")
        } ?: throw FileNotFoundException("can't read ${file.path}")
        return stream
    }

    /** A stream that also closes its file descriptor. */
    private class ParcelInput(private val pfd: android.os.ParcelFileDescriptor) : FileInputStream(pfd.fileDescriptor) {
        override fun close() {
            try { super.close() } finally { runCatching { pfd.close() } }
        }
    }

    // ── MediaStore albums ───────────────────────────────────────────────

    private fun mediaAlbum(bucket: String): List<PhoneFile> {
        if (!hasMediaRead(context)) throw SecurityException("no permission to read photos and videos")
        val out = mutableListOf<PhoneFile>()
        val seen = HashSet<String>()
        listOf(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, MediaStore.Video.Media.EXTERNAL_CONTENT_URI).forEach { base ->
            val cols = buildList {
                add(MediaStore.MediaColumns._ID)
                add(MediaStore.MediaColumns.DISPLAY_NAME)
                add(MediaStore.MediaColumns.SIZE)
                add(MediaStore.MediaColumns.DATE_MODIFIED)
                if (Build.VERSION.SDK_INT >= 29) add(MediaStore.MediaColumns.VOLUME_NAME)
            }.toTypedArray()
            resolver.query(base, cols, "${MediaStore.MediaColumns.BUCKET_DISPLAY_NAME} = ?", arrayOf(bucket), null)?.use { c ->
                while (c.moveToNext()) {
                    val id = c.getLong(0)
                    val name = c.getString(1)?.takeIf { it.isNotBlank() } ?: continue
                    val size = if (c.isNull(2)) continue else c.getLong(2)
                    val mtime = if (c.isNull(3)) null else c.getLong(3) * 1000
                    val volume = if (cols.size > 4) c.getString(4) else null
                    // A second card's album of the same name: its files under the card's name.
                    var path = if (volume == null || volume == MediaStore.VOLUME_EXTERNAL_PRIMARY) name else "$volume/$name"
                    if (!seen.add(path.lowercase())) path = "$id-$name"
                    seen += path.lowercase()
                    out += PhoneFile(path, size, mtime, ContentUris.withAppendedId(base, id).toString(), media = true)
                }
            }
        }
        return out
    }

    // ── a picked folder ─────────────────────────────────────────────────

    private fun tree(tree: Uri): List<PhoneFile> {
        val out = mutableListOf<PhoneFile>()
        val rootId = DocumentsContract.getTreeDocumentId(tree)
        fun walk(dirId: String, prefix: String, depth: Int) {
            if (depth > MAX_DEPTH) return
            val children = DocumentsContract.buildChildDocumentsUriUsingTree(tree, dirId)
            val cols = arrayOf(
                DocumentsContract.Document.COLUMN_DOCUMENT_ID, DocumentsContract.Document.COLUMN_DISPLAY_NAME,
                DocumentsContract.Document.COLUMN_MIME_TYPE, DocumentsContract.Document.COLUMN_SIZE,
                DocumentsContract.Document.COLUMN_LAST_MODIFIED,
            )
            val dirs = mutableListOf<Pair<String, String>>()
            resolver.query(children, cols, null, null, null)?.use { c ->
                while (c.moveToNext()) {
                    val id = c.getString(0) ?: continue
                    val name = c.getString(1)?.takeIf { it.isNotBlank() } ?: continue
                    if (skippedName(name)) continue
                    val path = if (prefix.isEmpty()) name else "$prefix/$name"
                    if (c.getString(2) == DocumentsContract.Document.MIME_TYPE_DIR) {
                        dirs += id to path
                    } else {
                        val size = if (c.isNull(3)) continue else c.getLong(3)
                        val mtime = if (c.isNull(4)) null else c.getLong(4)
                        out += PhoneFile(path, size, mtime, DocumentsContract.buildDocumentUriUsingTree(tree, id).toString())
                    }
                }
            } ?: throw FileNotFoundException("can't read this folder")
            dirs.forEach { (id, path) -> walk(id, path, depth + 1) }
        }
        walk(rootId, "", 1)
        return out
    }

    companion object {
        /** The house takes 24 levels; deeper is not walked. */
        private const val MAX_DEPTH = 24

        /** Android's own trash and half-written files, and thumbnail caches. */
        internal fun skippedName(name: String): Boolean =
            name.startsWith(".trashed-") || name.startsWith(".pending-") || name == ".thumbnails" || name == ".nomedia"
    }
}
