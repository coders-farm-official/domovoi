package com.domovoi.app.net

import android.content.ContentResolver
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.provider.OpenableColumns
import com.domovoi.app.AppContainer
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.add
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import okhttp3.MediaType.Companion.toMediaTypeOrNull
import okhttp3.MultipartBody
import okhttp3.RequestBody.Companion.toRequestBody
import java.io.IOException

/**
 * Client for the generic multi-library Files surface
 * (web/backend/api/files.py, prefix `/api/files`). The Android analog of the
 * web files.jsx helpers: browse/download/upload/delete/import.
 *
 * The client only ever sends a `library_id` + a RELATIVE `path`; the absolute
 * root is server-side. Query values are %-encoded via [Uri.encode] so a
 * `library_id` like "core:music" and a `path` with "/" survive intact.
 *
 * Trust posture: browse/download/upload/move/import are open on the LAN
 * (daily tier, like editing a room queue); only delete needs an admin
 * session, which this app has no way to present — so a delete answers 401
 * and the screen says "admin sign-in required". Every open write names this
 * install's device id (the same one the room queue uses), which is what an
 * admin's files block matches on.
 */

// ---------------------------------------------------------------------------
// URL helpers
// ---------------------------------------------------------------------------

/** GET /api/files/browse for a library + rel dir (both %-encoded as query
 *  values). `deviceId` only affects the answer's `writable`/`blocked_reason`. */
internal fun filesBrowsePath(libraryId: String, path: String, deviceId: String): String =
    "/api/files/browse?library_id=" + Uri.encode(libraryId) + "&path=" + Uri.encode(path) +
        "&device_id=" + Uri.encode(deviceId)

/** [filesBrowsePath] with the server-side name filter ([q]) and, for a
 *  destination picker, folders only. Paging params go on top (Paging.path). */
internal fun filesBrowseQueryPath(
    libraryId: String,
    path: String,
    deviceId: String,
    q: String = "",
    foldersOnly: Boolean = false,
): String = filesBrowsePath(libraryId, path, deviceId) +
    (if (q.isNotBlank()) "&q=" + Uri.encode(q.trim()) else "") +
    (if (foldersOnly) "&kind=folder" else "")

/** The /api/files/download route for a file or directory (dir → server zip).
 *  Fetched by the app (ServerFileTransfer), which carries the device token;
 *  never handed to another app as an address: a browser can't send the
 *  token and gets "X-Device-Token or admin session required". */
internal fun filesDownloadPath(libraryId: String, rel: String): String =
    "/api/files/download?library_id=" + Uri.encode(libraryId) + "&path=" + Uri.encode(rel)

/** The /api/images/raw route for an image in any library. */
internal fun imagesRawPath(libraryId: String, rel: String): String =
    "/api/images/raw?library_id=" + Uri.encode(libraryId) + "&path=" + Uri.encode(rel)

// ---------------------------------------------------------------------------
// Result holders
// ---------------------------------------------------------------------------

internal data class UploadResult(
    val saved: Int,
    val skipped: Int,
    val reindexTriggered: Boolean,
    /** The first skipped file and why, as the server put it. */
    val firstSkipped: String? = null,
    /** HEIC photos into Pictures: the JPEG copies sent, or why one wasn't
     *  (backup/UploadCopy.kt, uploadCopiesText). */
    val copyNote: String? = null,
)
internal data class DeleteResult(val deleted: Int, val failed: Int, val reindexTriggered: Boolean)
internal data class ImportResult(val copied: Int, val skipped: Int, val reindexTriggered: Boolean)
internal data class MoveResult(
    val moved: Int,
    val skipped: Int,
    val failed: Int,
    /** First failure verbatim — "1 failed" with no reason is useless when
     *  the cause is a name collision the user can act on. */
    val firstFailure: String?,
    val reindexTriggered: Boolean,
)

// ---------------------------------------------------------------------------
// Upload — content Uris → multipart into the current dir of an editable library.
// Form fields: library_id, path, files[] (part name "files", matching the
// FastAPI `files: list[UploadFile] = File(...)` param in files.py).
// ---------------------------------------------------------------------------

internal suspend fun uploadFiles(
    context: Context,
    app: AppContainer,
    libraryId: String,
    path: String,
    uris: List<Uri>,
): UploadResult = withContext(Dispatchers.IO) {
    val resolver = context.contentResolver
    val builder = MultipartBody.Builder().setType(MultipartBody.FORM)
    builder.addFormDataPart("library_id", libraryId)
    builder.addFormDataPart("path", path)
    builder.addFormDataPart("device_id", app.prefs.deviceId)
    var added = 0
    uris.forEach { uri ->
        val bytes = runCatching {
            resolver.openInputStream(uri)?.use { it.readBytes() }
        }.getOrNull() ?: return@forEach
        val name = displayName(resolver, uri) ?: uri.lastPathSegment ?: "file"
        val mime = resolver.getType(uri) ?: "application/octet-stream"
        builder.addFormDataPart("files", name, bytes.toRequestBody(mime.toMediaTypeOrNull()))
        added++
    }
    if (added == 0) throw IOException("nothing readable to upload")
    val res = try {
        app.api.upload("/api/files/upload", builder.build())
    } catch (e: ApiException) {
        // 415: every file was the wrong type for this view (Documents or
        // Other); the server's sentence says where they go.
        if (e.status == 415) throw IOException(uploadRefusalText(e.body) ?: e.message, e)
        throw e
    }
    val obj = res as? JsonObject ?: JsonObject(emptyMap())
    UploadResult(
        saved = (obj["saved"] as? JsonArray)?.size ?: 0,
        skipped = (obj["skipped"] as? JsonArray)?.size ?: 0,
        reindexTriggered = obj["reindex_triggered"]?.jsonPrimitive?.booleanOrNull ?: false,
        firstSkipped = ((obj["skipped"] as? JsonArray)?.firstOrNull() as? JsonPrimitive)?.contentOrNull,
    )
}

/** The `detail` of a refused upload, when it is a sentence. */
internal fun uploadRefusalText(body: String): String? = runCatching {
    (DomovoiJson.parseToJsonElement(body) as? JsonObject)?.get("detail")?.jsonPrimitive?.contentOrNull
}.getOrNull()?.takeIf { it.isNotBlank() }

private fun displayName(resolver: ContentResolver, uri: Uri): String? = runCatching {
    resolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
        if (c.moveToFirst()) c.getString(0) else null
    }
}.getOrNull()

// ---------------------------------------------------------------------------
// Delete — files always; folders only with recursive=true (bounded server-side).
// ---------------------------------------------------------------------------

internal suspend fun deleteFiles(
    app: AppContainer,
    libraryId: String,
    paths: List<String>,
    recursive: Boolean,
    /** An admin's Bearer and the server it is for (AdminSession.act):
     *  deleting on the server is admin. */
    headers: Map<String, String> = emptyMap(),
    onlyTo: String? = null,
): DeleteResult {
    val res = app.api.post(
        "/api/files/delete",
        buildJsonObject {
            put("library_id", libraryId)
            put("paths", buildJsonArray { paths.forEach { add(it) } })
            put("recursive", recursive)
        },
        headers,
        onlyTo = onlyTo,
    )
    val obj = res as? JsonObject ?: JsonObject(emptyMap())
    return DeleteResult(
        deleted = (obj["deleted"] as? JsonArray)?.size ?: 0,
        failed = (obj["failed"] as? JsonArray)?.size ?: 0,
        reindexTriggered = obj["reindex_triggered"]?.jsonPrimitive?.booleanOrNull ?: false,
    )
}

// ---------------------------------------------------------------------------
// Import — copy a file/dir from a removable source into an importable library.
// Server-side copy (the phone never streams the bytes).
// ---------------------------------------------------------------------------

internal suspend fun importFile(
    app: AppContainer,
    sourceLibraryId: String,
    sourcePath: String,
    targetLibraryId: String,
    targetPath: String,
): ImportResult {
    val res = app.api.post(
        "/api/files/import",
        buildJsonObject {
            put("source_library_id", sourceLibraryId)
            put("source_path", sourcePath)
            put("target_library_id", targetLibraryId)
            put("target_path", targetPath)
            put("device_id", app.prefs.deviceId)
        },
    )
    val obj = res as? JsonObject ?: JsonObject(emptyMap())
    return ImportResult(
        copied = (obj["copied"] as? JsonArray)?.size ?: 0,
        skipped = (obj["skipped"] as? JsonArray)?.size ?: 0,
        reindexTriggered = obj["reindex_triggered"]?.jsonPrimitive?.booleanOrNull ?: false,
    )
}

// ---------------------------------------------------------------------------
// Move — relocate files/folders into another folder, within a library or
// between two editable ones. The web does this by drag and drop; on a phone
// it's a destination picker (FilesMoveSheet).
//
// Per-path outcome, not all-or-nothing: one colliding name must not abandon
// the rest of the selection. `skipped` is for harmless no-ops (dropped into
// the folder it was already in) so they don't read as errors.
// ---------------------------------------------------------------------------

internal suspend fun moveFiles(
    app: AppContainer,
    sourceLibraryId: String,
    paths: List<String>,
    targetLibraryId: String,
    targetPath: String,
): MoveResult {
    val res = app.api.post(
        "/api/files/move",
        buildJsonObject {
            put("source_library_id", sourceLibraryId)
            put("paths", buildJsonArray { paths.forEach { add(it) } })
            put("target_library_id", targetLibraryId)
            put("target_path", targetPath)
            put("device_id", app.prefs.deviceId)
        },
    )
    val obj = res as? JsonObject ?: JsonObject(emptyMap())
    val failed = obj["failed"] as? JsonArray
    return MoveResult(
        moved = (obj["moved"] as? JsonArray)?.size ?: 0,
        skipped = (obj["skipped"] as? JsonArray)?.size ?: 0,
        failed = failed?.size ?: 0,
        firstFailure = failed?.firstOrNull()?.jsonPrimitive?.content,
        reindexTriggered = obj["reindex_triggered"]?.jsonPrimitive?.booleanOrNull ?: false,
    )
}
