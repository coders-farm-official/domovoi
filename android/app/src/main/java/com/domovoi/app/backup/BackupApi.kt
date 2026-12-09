package com.domovoi.app.backup

import com.domovoi.app.net.ApiClient
import com.domovoi.app.net.ApiException
import com.domovoi.app.net.DomovoiJson
import com.domovoi.app.net.decode
import com.domovoi.app.net.houseDetail
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.longOrNull
import kotlinx.serialization.json.put
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody
import okio.BufferedSink
import java.io.EOFException
import java.io.InputStream
import java.net.URLEncoder

/*
 * Phone backup's half of the house's contract (docs/API_REFERENCE.md
 * §3.13b, web/backend/api/phone_backup.py): the answers as data classes, the
 * refusals as one exception the engine branches on by `code`, and the calls
 * behind one interface ([BackupHouse]) so the engine (BackupEngine.kt) is
 * tested against a fake house on the JVM.
 */

internal const val BACKUP_BASE = "/api/phone-backup"

/** The house's chunk limit (16 MiB), and what the phone sends at most per
 *  chunk: 8 MiB, streamed, so four uploads never hold much memory. */
internal const val HOUSE_CHUNK_MAX = 16L * 1024 * 1024
internal const val PHONE_CHUNK_MAX = 8L * 1024 * 1024

@Serializable
data class BackupDisk(
    val total_bytes: Long = 0,
    val free_bytes: Long = 0,
    val reserve_bytes: Long = 0,
    val available_bytes: Long = 0,
)

@Serializable
data class BackupPerson(val id: Long? = null, val name: String = "")

@Serializable
data class BackupFolderInfo(
    val id: Long,
    val key: String = "",
    val label: String = "",
    val house_path: String? = null,
    val videos_house_path: String? = null,
    val files: Long = 0,
    val bytes: Long = 0,
    val last_backup_at: String? = null,
    val created: Boolean? = null,
)

@Serializable
data class BackupRules(
    val chunk_max_bytes: Long = HOUSE_CHUNK_MAX,
    val max_file_bytes: Long = 20L * 1024 * 1024 * 1024,
    val max_check_files: Int = MAX_CHECK_FILES,
    val max_folders: Int = 50,
    val max_open_uploads: Int = MAX_OPEN_UPLOADS,
)

/** `GET /status`: what the backup screen shows before it starts. */
@Serializable
data class BackupStatus(
    val allowed: Boolean = true,
    val person: BackupPerson? = null,
    val device_name: String? = null,
    val house_path: String? = null,
    /** Null when the house has no Videos folder now: videos are refused. */
    val videos_house_path: String? = null,
    val limit_bytes: Long = 0,
    val limit_set_by: String? = null,
    val used_bytes: Long = 0,
    val left_bytes: Long = 0,
    val limit_reached: Boolean = false,
    val limit_message: String? = null,
    val house_disk: BackupDisk? = null,
    val videos_disk: BackupDisk? = null,
    val last_backup_at: String? = null,
    val folders: List<BackupFolderInfo> = emptyList(),
    val rules: BackupRules = BackupRules(),
)

/** One file as `/check` and `/uploads` take it. */
@Serializable
data class CheckFile(
    val path: String,
    val size: Long,
    val mtime_ms: Long? = null,
    val sha256: String,
    /** An edit taking the place of this phone's previous edit at [path]
     *  (160-0025): that edit's SHA-256. */
    val replaces_sha256: String? = null,
)

@Serializable
data class CheckAnswer(
    val path: String = "",
    val status: String = "",
    val code: String? = null,
    val detail: String? = null,
    /** `upload` that will replace the previous edit. */
    val replaces: Boolean = false,
)

@Serializable
data class CheckReply(val files: List<CheckAnswer> = emptyList(), val used_bytes: Long? = null, val limit_bytes: Long? = null)

@Serializable
data class UploadStart(
    val upload_id: String,
    val received: Long = 0,
    val size: Long = 0,
    val chunk_max_bytes: Long = HOUSE_CHUNK_MAX,
    val resumed: Boolean = false,
)

@Serializable
data class UploadState(val upload_id: String? = null, val received: Long = 0, val size: Long = 0)

@Serializable
data class FinishReply(
    val status: String = "",
    val stored: String? = null,
    val library: String? = null,
    val house_path: String? = null,
    val kept_earlier: Boolean = false,
    /** The previous edit was replaced (no "(earlier)" file). */
    val replaced: Boolean = false,
    val used_bytes: Long? = null,
    val limit_bytes: Long? = null,
)

@Serializable
data class RemoveReply(val status: String = "", val used_bytes: Long? = null, val limit_bytes: Long? = null)

/** The contract's fixed numbers, used when the house leaves them out. */
internal const val MAX_CHECK_FILES = 500
internal const val MAX_OPEN_UPLOADS = 4

/**
 * A refusal from the house: `{"detail", "code", ...}` with [detail] written
 * to be shown as it is. [retryAfterSec] is the `Retry-After` header, else
 * the body's `retry_after`; [received] is the body's (wrong_offset,
 * not_complete). A refusal with no `code` (an older house, a proxy) gets
 * `http_<status>`.
 */
class BackupRefused(
    val status: Int,
    val code: String,
    val detail: String,
    val retryAfterSec: Long? = null,
    val received: Long? = null,
) : Exception("$code: $detail") {
    val kind: RefusalKind get() = refusalKind(code)
}

/** What the phone does about a refusal (§3.13b, "Phone behaviour the house expects"). */
enum class RefusalKind {
    /** limit_reached, house_full: stop the run and show `detail` exactly. */
    STOP,
    /** slow_down, too_many_uploads: wait for Retry-After, then the same call again. */
    WAIT,
    /** bad_name, too_big, no_videos_folder, bad_hash: skip that file and list it. */
    SKIP,
    /** The request came over the away path: paused until home. */
    AWAY,
    /** This phone may not back up at all (no_owner, shared_screen, ...): say why. */
    NOT_ALLOWED,
    /** The upload is gone or the bytes didn't match: start the file again. */
    RESTART,
    /** The house has a different offset: go on from `received`. */
    RESUME,
    /** The previous edit can't be replaced (it changed on the house): send
     *  again without `replaces_sha256`, the normal path. */
    NOT_REPLACEABLE,
    OTHER,
}

internal val STOP_CODES = setOf("limit_reached", "house_full")
internal val WAIT_CODES = setOf("slow_down", "too_many_uploads")
internal val SKIP_CODES = setOf("bad_name", "too_big", "no_videos_folder", "bad_hash")
internal val NOT_ALLOWED_CODES = setOf("no_owner", "shared_screen", "not_paired", "phones_only", "no_pictures_folder")

fun refusalKind(code: String): RefusalKind = when (code) {
    in STOP_CODES -> RefusalKind.STOP
    in WAIT_CODES -> RefusalKind.WAIT
    in SKIP_CODES -> RefusalKind.SKIP
    "away" -> RefusalKind.AWAY
    in NOT_ALLOWED_CODES -> RefusalKind.NOT_ALLOWED
    "no_upload", "hash_mismatch" -> RefusalKind.RESTART
    "wrong_offset", "not_complete" -> RefusalKind.RESUME
    "not_replaceable" -> RefusalKind.NOT_REPLACEABLE
    else -> RefusalKind.OTHER
}

/** The house's refusal in [e] (its status, body and Retry-After header). */
fun backupRefusalOf(e: ApiException): BackupRefused {
    val obj = runCatching { DomovoiJson.parseToJsonElement(e.body) as? JsonObject }.getOrNull()
    fun str(k: String) = (obj?.get(k) as? JsonPrimitive)?.takeIf { it.isString }?.content?.trim()
    fun num(k: String) = (obj?.get(k) as? JsonPrimitive)?.longOrNull
    val code = str("code")?.takeIf { it.isNotEmpty() } ?: "http_${e.status}"
    val detail = str("detail")?.takeIf { it.isNotEmpty() }
        ?: houseDetail(e)
        ?: "The house refused this (${e.status}). Try again later."
    return BackupRefused(
        status = e.status,
        code = code,
        detail = detail,
        retryAfterSec = e.retryAfterSec ?: num("retry_after"),
        received = num("received"),
    )
}

/** The house's backup routes. Every call throws [BackupRefused] for a
 *  refusal and an IOException when the house can't be reached. */
interface BackupHouse {
    suspend fun status(): BackupStatus
    suspend fun addFolder(key: String, label: String): BackupFolderInfo
    suspend fun check(folderId: Long, files: List<CheckFile>): CheckReply
    suspend fun begin(folderId: Long, file: CheckFile): UploadStart
    suspend fun state(uploadId: String): UploadState
    /** Send [length] bytes read from [from] as the chunk at [offset];
     *  answers what the house now has. */
    suspend fun put(uploadId: String, offset: Long, length: Long, from: InputStream): Long
    suspend fun finish(uploadId: String): FinishReply
    suspend fun cancel(uploadId: String)
    /** Remove this phone's own edit at [path] (a Revert). 404 `no_file`
     *  means it is gone already; 404 `no_folder`, that the house no longer
     *  has the folder (so no edit in it either). */
    suspend fun remove(folderId: Long, path: String, sha256: String): RemoveReply
}

/**
 * [BackupHouse] over the app's own client: the household token and the
 * device key go on as the interceptor decides (`/api/phone-backup` carries
 * the key, net/DeviceKey.kt), and every call goes only to [server], the
 * house the run began with (a run never follows a server switch).
 */
class ApiBackupHouse(private val api: ApiClient, private val server: String?) : BackupHouse {
    private suspend fun <T> call(block: suspend () -> T): T = try {
        block()
    } catch (e: ApiException) {
        throw backupRefusalOf(e)
    }

    override suspend fun status(): BackupStatus = call { api.get("$BACKUP_BASE/status", onlyTo = server).decode() }

    override suspend fun addFolder(key: String, label: String): BackupFolderInfo = call {
        api.post("$BACKUP_BASE/folders", buildJsonObject { put("key", key); put("label", label) }, onlyTo = server).decode()
    }

    override suspend fun check(folderId: Long, files: List<CheckFile>): CheckReply = call {
        api.post(
            "$BACKUP_BASE/check",
            buildJsonObject {
                put("folder_id", folderId)
                put("files", buildJsonArray { files.forEach { add(fileJson(it)) } })
            },
            onlyTo = server,
        ).decode()
    }

    override suspend fun begin(folderId: Long, file: CheckFile): UploadStart = call {
        val body = buildJsonObject {
            put("folder_id", folderId)
            fileJson(file).forEach { (k, v) -> put(k, v) }
        }
        api.post("$BACKUP_BASE/uploads", body, onlyTo = server).decode()
    }

    override suspend fun state(uploadId: String): UploadState = call {
        api.get("$BACKUP_BASE/uploads/${seg(uploadId)}", onlyTo = server).decode()
    }

    override suspend fun put(uploadId: String, offset: Long, length: Long, from: InputStream): Long = call {
        val text = api.raw(
            "PUT", "$BACKUP_BASE/uploads/${seg(uploadId)}?offset=$offset", ChunkBody(from, length),
            onlyTo = server,
        )
        val got = runCatching { (DomovoiJson.parseToJsonElement(text) as? JsonObject)?.get("received") as? JsonPrimitive }
            .getOrNull()?.longOrNull
        got ?: (offset + length)
    }

    override suspend fun finish(uploadId: String): FinishReply = call {
        api.post("$BACKUP_BASE/uploads/${seg(uploadId)}/finish", null, onlyTo = server).decode()
    }

    override suspend fun cancel(uploadId: String) {
        call { api.delete("$BACKUP_BASE/uploads/${seg(uploadId)}", onlyTo = server) }
    }

    override suspend fun remove(folderId: Long, path: String, sha256: String): RemoveReply = call {
        api.post(
            "$BACKUP_BASE/remove",
            buildJsonObject { put("folder_id", folderId); put("path", path); put("sha256", sha256) },
            onlyTo = server,
        ).decode()
    }

    private fun seg(id: String) = URLEncoder.encode(id, "UTF-8")

    private fun fileJson(f: CheckFile) = buildJsonObject {
        put("path", f.path)
        put("size", f.size)
        f.mtime_ms?.let { put("mtime_ms", it) }
        put("sha256", f.sha256)
        f.replaces_sha256?.let { put("replaces_sha256", it) }
    }
}

/**
 * One chunk, streamed: exactly [length] bytes read from [from] (an open
 * stream the caller positions), never held in memory whole. One-shot, so
 * OkHttp never sends it twice from a stream it has already read: a failed
 * chunk is resent by the engine from what the house says it has.
 */
internal class ChunkBody(private val from: InputStream, private val length: Long) : RequestBody() {
    override fun contentType() = OCTET
    override fun contentLength() = length
    override fun isOneShot() = true

    override fun writeTo(sink: BufferedSink) {
        val buf = ByteArray(64 * 1024)
        var left = length
        while (left > 0) {
            val n = from.read(buf, 0, minOf(buf.size.toLong(), left).toInt())
            if (n < 0) throw EOFException("the file ended $left bytes early (it changed on the phone)")
            sink.write(buf, 0, n)
            left -= n
        }
    }

    companion object {
        private val OCTET = "application/octet-stream".toMediaType()
    }
}
