package com.domovoi.app.backup

import android.content.Context
import android.net.Uri
import com.domovoi.app.AppContainer
import com.domovoi.app.net.ApiClient
import com.domovoi.app.net.FILES_UPLOAD_PATH
import com.domovoi.app.net.SERVER_MAX_PAGE
import com.domovoi.app.net.UploadResult
import com.domovoi.app.net.decode
import com.domovoi.app.net.filesBrowseQueryPath
import com.domovoi.app.net.parseUploadReply
import com.domovoi.app.net.readableUri
import com.domovoi.app.net.savedNames
import com.domovoi.app.net.sendContentUri
import com.domovoi.app.net.uploadFiles
import com.domovoi.app.net.uploadStream
import com.domovoi.app.ui.screens.chat.pictureConversionLock
import com.domovoi.app.ui.screens.files.FileBrowse
import com.domovoi.app.ui.screens.local.uploadFailureText
import com.domovoi.app.ui.screens.photos.PICTURES_LIBRARY
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.add
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import java.io.File
import java.io.FileInputStream

/*
 * The JPEG copy for a Files upload into Pictures (HEIC plan §2, "Files
 * upload", Q1 owner-answered yes in core-0233): a HEIC/HEIF uploaded from
 * the phone into the house's Pictures library (or any folder in it) gets a
 * JPEG copy beside it, by backup's naming rule (IMG_1.HEIC, then IMG_1.jpg;
 * IMG_1.HEIC.jpg when that name is taken) so the house pairs the two by name
 * and Photos shows one picture. Made by backup's converter with backup's
 * limits (HeicCopy.kt, HeicConvert.kt: 4096 px, quality 85, sRGB, upright,
 * the allowlisted EXIF), one conversion at a time across the app. Any other
 * library gets the file as it is.
 *
 * The original always goes first, as it is. A copy that can't be made or
 * sent never undoes it: the toast says why there is no copy.
 *
 * No `-edited` file here. Android keeps no separate edit the app can read
 * (HEIC plan A.8): a gallery saves an edit either as a new file, which the
 * person uploads like any other, or over the photo itself, so the file
 * uploaded already is the latest edit. Backup sees the second kind only by
 * comparing a file with what its ledger sent before, and a one-off upload
 * has no ledger.
 */

/** Whether a file whose first bytes are [head], uploaded into [libraryId],
 *  gets a JPEG copy: a HEIC or HEIF (by its bytes, whatever its name),
 *  into Pictures. */
internal fun wantsUploadCopy(libraryId: String, head: ByteArray?): Boolean {
    if (libraryId != PICTURES_LIBRARY || head == null) return false
    val kind = photoKindOf(head)
    return kind == "HEIC" || kind == "HEIF"
}

/**
 * The copy's name for the original the house saved as [saved], beside the
 * names already in that folder ([existing], any case): [copyPath]'s rule,
 * `IMG_1.jpg`, else `IMG_1.HEIC.jpg`. Null when neither fits a name.
 */
internal fun uploadCopyName(saved: String, existing: Collection<String>): String? =
    copyPath(saved, existing.mapTo(HashSet()) { it.lowercase() } + saved.lowercase())

/** The two names [uploadCopyName] can choose for the original saved as
 *  [saved]: `IMG_1.jpg`, then `IMG_1.HEIC.jpg`. */
internal fun uploadCopyCandidates(saved: String): List<String> {
    val stem = saved.substringBeforeLast('.', saved).ifEmpty { saved }
    return listOf("$stem.jpg", "$saved.jpg").distinct()
}

/**
 * The casings of [names] to ask the house about in one
 * `POST /api/files/upload-check`: its folders are case-sensitive (a Linux
 * house), its pairing isn't. Each name as planned, all lower and all upper
 * case, each with its extension in every casing (`jpg`, `JPG`, `Jpg`, ...).
 */
internal fun casingsOf(names: List<String>): List<String> {
    fun exts(e: String): List<String> = if (e.isEmpty()) listOf("") else exts(e.drop(1)).flatMap {
        listOf(e[0].lowercaseChar() + it, e[0].uppercaseChar() + it)
    }
    val out = LinkedHashSet<String>()
    names.forEach { n ->
        val base = n.substringBeforeLast('.', n)
        val ext = if ('.' in n) n.substringAfterLast('.') else ""
        listOf(base, base.lowercase(), base.uppercase()).forEach { b ->
            if (ext.isEmpty()) out += b else exts(ext).distinct().forEach { e -> out += "$b.$e" }
        }
    }
    return out.toList()
}

/** What the copy step came to, for the toast. */
sealed interface UploadCopy {
    /** Not a HEIC, or not into Pictures. */
    data object NotNeeded : UploadCopy

    /** Sent; [name] as the house saved it. */
    data class Sent(val name: String) : UploadCopy

    /** No copy, and why: a [CopyState] / [CopyOutcome.Failed] reason,
     *  `no_name` (both copy names taken, or too long), or `not_sent` with
     *  the house's [detail]. */
    data class Missing(val reason: String, val detail: String? = null) : UploadCopy
}

/** The toast's words about the copy, or null when there is nothing to say. */
internal fun uploadCopyText(copy: UploadCopy): String? = when (copy) {
    UploadCopy.NotNeeded -> null
    is UploadCopy.Sent -> "with a JPEG copy, ${copy.name}"
    is UploadCopy.Missing -> when (copy.reason) {
        CopyState.NEEDS_ANDROID_9 -> "as HEIC only (a JPEG copy needs Android 9 or newer)"
        CopyState.NO_DECODER -> "as HEIC only (this phone can't convert HEIC photos)"
        "no_name" -> "without a JPEG copy (there's no free name for one beside it)"
        "not_sent" -> "but its JPEG copy didn't upload" + (copy.detail?.let { " ($it)" } ?: "")
        else -> "without a JPEG copy (this phone couldn't convert it)"
    }
}

/** How many copies [copies] sent, and the first reason one is missing, for a batch's toast. */
internal fun uploadCopiesText(copies: List<UploadCopy>): String? {
    val sent = copies.count { it is UploadCopy.Sent }
    val missing = copies.filterIsInstance<UploadCopy.Missing>()
    val parts = buildList {
        if (sent > 0) add(if (sent == 1) "1 JPEG copy" else "$sent JPEG copies")
        if (missing.isNotEmpty()) {
            val why = uploadCopyText(missing.first())
            add((if (missing.size == 1) "1 HEIC " else "${missing.size} HEIC photos ") + "uploaded $why")
        }
    }
    return parts.takeIf { it.isNotEmpty() }?.joinToString(" · ")
}

/** The copies' temporary files: their own folder (backup empties its own
 *  at every run), at most two at once, each deleted after its upload. */
private object UploadCopyTemps {
    @Volatile private var temps: CopyTemps? = null

    fun of(context: Context): CopyTemps = temps ?: synchronized(this) {
        temps ?: CopyTemps(File(context.cacheDir, "heic-jpeg-upload")).also { temps = it }
    }
}

/** The first 64 bytes at [uri] (what [photoKindOf] sniffs), or null when unreadable. */
internal fun headOf(context: Context, uri: Uri): ByteArray? = runCatching {
    context.contentResolver.openInputStream(uri)?.use { s ->
        val buf = ByteArray(64)
        var n = 0
        while (n < buf.size) {
            val r = s.read(buf, n, buf.size - n)
            if (r < 0) break
            n += r
        }
        buf.copyOf(n)
    }
}.getOrNull()

/**
 * After the original at [readUri] was saved as [saved] in [libraryId] /
 * [folder]: make its JPEG copy and upload it beside it. [readUri] is read
 * the way the original was (with its place when allowed), so the copy keeps
 * the same metadata the original carried.
 */
internal suspend fun sendUploadCopy(
    context: Context,
    app: AppContainer,
    libraryId: String,
    folder: String,
    readUri: Uri,
    saved: String,
): UploadCopy = sendCopyBeside(
    api = app.api,
    deviceId = app.prefs.deviceId,
    temps = UploadCopyTemps.of(context),
    copies = AndroidCopyMaker(context.contentResolver) { _, _ -> readUri },
    libraryId = libraryId,
    folder = folder,
    original = PhoneFile(saved, -1, null, readUri.toString(), media = true),
)

/** [sendUploadCopy] over plain parts (the JVM tests drive it against a
 *  mock house): [original]'s path is the name the house saved it as. */
internal suspend fun sendCopyBeside(
    api: ApiClient,
    deviceId: String,
    temps: CopyTemps,
    copies: CopyMaker,
    libraryId: String,
    folder: String,
    original: PhoneFile,
): UploadCopy = withContext(Dispatchers.IO) {
    copies.unavailable?.let { return@withContext UploadCopy.Missing(it) }
    val saved = original.path
    // The names already there with the original's stem (any case), for the
    // fallback, named from what the house saved the photo as ("IMG_1 (1).HEIC"
    // gets "IMG_1 (1).jpg"). A folder that can't be read: the house still
    // never overwrites, it keeps both under a "(1)" name.
    val stem = saved.substringBeforeLast('.', saved).ifEmpty { saved }
    val existing = HashSet<String>()
    try {
        api.get(filesBrowseQueryPath(libraryId, folder, deviceId, q = stem) + "&limit=$SERVER_MAX_PAGE")
            .decode<FileBrowse>().entries.mapTo(existing) { it.name }
    } catch (e: CancellationException) {
        throw e
    } catch (e: Exception) {
        // Read below by name instead.
    }
    // The search above sees one page of names; every casing of the two
    // planned names is asked about directly as well, in one call.
    try {
        val reply = api.post(
            "/api/files/upload-check",
            buildJsonObject {
                put("library_id", libraryId)
                put("path", folder)
                put("device_id", deviceId)
                put("rel_paths", buildJsonArray { casingsOf(uploadCopyCandidates(saved)).forEach { add(it) } })
            },
        )
        ((reply as? JsonObject)?.get("existing") as? JsonArray)
            ?.mapNotNullTo(existing) { (it as? JsonPrimitive)?.takeIf { p -> p.isString }?.content }
    } catch (e: CancellationException) {
        throw e
    } catch (e: Exception) {
        // An older house, or a refusal: the browse's names stand.
    }
    val name = uploadCopyName(saved, existing) ?: return@withContext UploadCopy.Missing("no_name")
    temps.use { tmp ->
        val made = pictureConversionLock.withLock { copies.make(original, original = true, out = tmp) }
        if (made is CopyOutcome.Failed) return@use UploadCopy.Missing(made.reason)
        try {
            val reply = uploadStream(
                api = api,
                path = FILES_UPLOAD_PATH,
                fields = listOf("library_id" to libraryId, "path" to folder, "device_id" to deviceId),
                name = name,
                mime = "image/jpeg",
                length = tmp.length(),
                open = { FileInputStream(tmp) },
                onPercent = {},
            )
            UploadCopy.Sent(savedNames(reply).firstOrNull() ?: name)
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            UploadCopy.Missing("not_sent", uploadFailureText(name, e))
        }
    }
}

/**
 * The Files page's own Upload (picked files into the folder on screen) when
 * that folder is in Pictures: the HEIC/HEIF files go one at a time, each
 * streamed and followed by its JPEG copy; the rest go together as before
 * ([uploadFiles]). One answer for the toast. Throws only when nothing was
 * saved at all, with the first failure.
 */
internal suspend fun uploadIntoPictures(
    context: Context,
    app: AppContainer,
    libraryId: String,
    folder: String,
    uris: List<Uri>,
): UploadResult = withContext(Dispatchers.IO) {
    val heics = uris.filter { wantsUploadCopy(libraryId, headOf(context, readableUri(context, it))) }
    val rest = uris.filterNot { it in heics }
    var saved = 0
    var skipped = 0
    var reindex = false
    var firstSkipped: String? = null
    var failure: Exception? = null
    val copies = mutableListOf<UploadCopy>()
    fun add(r: UploadResult) {
        saved += r.saved
        skipped += r.skipped
        reindex = reindex || r.reindexTriggered
        if (firstSkipped == null) firstSkipped = r.firstSkipped
    }
    if (rest.isNotEmpty()) {
        try {
            add(uploadFiles(context, app, libraryId, folder, rest))
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            failure = e
            skipped += rest.size
        }
    }
    val fields = listOf("library_id" to libraryId, "path" to folder, "device_id" to app.prefs.deviceId)
    for (uri in heics) {
        try {
            val sent = sendContentUri(context, app, FILES_UPLOAD_PATH, fields, uri, uri.lastPathSegment ?: "photo") {}
            val r = parseUploadReply(sent.reply)
            add(r)
            if (r.saved > 0) {
                copies += sendUploadCopy(context, app, libraryId, folder, sent.readUri, savedNames(sent.reply).firstOrNull() ?: sent.name)
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            if (failure == null) failure = e
            skipped++
        }
    }
    failure?.let { if (saved == 0) throw it }
    UploadResult(saved, skipped, reindex, firstSkipped, copyNote = uploadCopiesText(copies))
}
