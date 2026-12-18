package com.domovoi.app.backup

import kotlinx.coroutines.delay
import java.io.ByteArrayInputStream
import java.io.File
import java.io.IOException
import java.io.InputStream
import java.security.MessageDigest

/**
 * A house that keeps §3.13b's contract in memory, with 160-0025's edits:
 * per folder, path → bytes; uploads that resume from `received`; at most
 * four open; the limit; and a queue of refusals to hand out per route.
 */
internal class FakeHouse(
    var limit: Long = Long.MAX_VALUE,
    /** The most files the house keeps for this person (the real one: 200,000). */
    var fileLimit: Int? = null,
    var videosFolder: Boolean = true,
    /** How long a chunk takes (so concurrent uploads overlap). */
    private val chunkDelayMs: Long = 0,
) : BackupHouse {
    class Upload(val folder: Long, val file: CheckFile, var received: Long = 0, val bytes: java.io.ByteArrayOutputStream = java.io.ByteArrayOutputStream())

    val folders = LinkedHashMap<String, Long>()
    /** folder id → path → bytes */
    val stored = HashMap<Long, LinkedHashMap<String, ByteArray>>()
    val uploads = LinkedHashMap<String, Upload>()
    val checks = mutableListOf<List<CheckFile>>()
    val begins = mutableListOf<CheckFile>()
    val puts = mutableListOf<Pair<String, Long>>()
    val finished = mutableListOf<String>()
    val removed = mutableListOf<String>()
    val cancelled = mutableListOf<String>()
    /** Every POST /folders, by key. */
    val folderAdds = mutableListOf<String>()
    var maxOpenSeen = 0
    private var serial = 0

    /** Route → refusals to throw, first first ("status", "check", "begin", "put", "finish", "folders", "remove"). */
    val refusals = HashMap<String, ArrayDeque<BackupRefused>>()
    var statusThrows: Exception? = null

    fun refuse(route: String, r: BackupRefused) { refusals.getOrPut(route) { ArrayDeque() }.addLast(r) }
    private fun maybeRefuse(route: String) { refusals[route]?.removeFirstOrNull()?.let { throw it } }

    fun used(): Long = stored.values.sumOf { m -> m.values.sumOf { it.size.toLong() } }
    fun files(folderKey: String): Map<String, ByteArray> = stored[folders[folderKey]] ?: emptyMap()

    private fun isVideo(path: String) = path.substringAfterLast('.', "").lowercase() in setOf("mp4", "mov", "mkv", "3gp")

    override suspend fun status(): BackupStatus {
        statusThrows?.let { throw it }
        maybeRefuse("status")
        return BackupStatus(
            house_path = "Pictures › Phone backups › Sam › Pixel 8",
            videos_house_path = if (videosFolder) "Videos › Phone backups › Sam › Pixel 8" else null,
            limit_bytes = limit, used_bytes = used(), left_bytes = (limit - used()).coerceAtLeast(0),
            limit_reached = used() >= limit, limit_message = if (used() >= limit) "You've reached your limit." else null,
        )
    }

    override suspend fun addFolder(key: String, label: String): BackupFolderInfo {
        maybeRefuse("folders")
        folderAdds += key
        val id = folders.getOrPut(key) { (folders.size + 7).toLong() }
        stored.getOrPut(id) { LinkedHashMap() }
        return BackupFolderInfo(id, key, label)
    }

    override suspend fun check(folderId: Long, files: List<CheckFile>): CheckReply {
        maybeRefuse("check")
        require(files.size in 1..500) { "check of ${files.size} files" }
        checks += files
        val mine = stored[folderId] ?: throw BackupRefused(404, "no_folder", "no folder")
        return CheckReply(files.map { f ->
            when {
                f.path.contains("bad:") -> CheckAnswer(f.path, "refused", "bad_name", "That name has a character the house can't use.")
                isVideo(f.path) && !videosFolder -> CheckAnswer(f.path, "refused", "no_videos_folder", NO_VIDEOS)
                mine[f.path]?.let { sha(it) == f.sha256 } == true -> CheckAnswer(f.path, "have")
                f.replaces_sha256 != null -> {
                    val now = mine[f.path]
                    if (now == null || sha(now) != f.replaces_sha256 || !isEditName(f.path)) {
                        CheckAnswer(f.path, "refused", "not_replaceable", "That edit changed on the house.")
                    } else {
                        CheckAnswer(f.path, "upload", replaces = true)
                    }
                }
                fileLimit != null && stored.values.sumOf { it.size } >= fileLimit!! ->
                    CheckAnswer(f.path, "refused", "limit_reached", "You've reached the most files the house keeps for you.")
                else -> CheckAnswer(f.path, "upload")
            }
        })
    }

    override suspend fun begin(folderId: Long, file: CheckFile): UploadStart {
        maybeRefuse("begin")
        begins += file
        uploads.entries.firstOrNull { (_, u) -> u.folder == folderId && u.file.path == file.path && u.file.sha256 == file.sha256 }
            ?.let { (id, u) -> return UploadStart(id, u.received, file.size, resumed = u.received > 0) }
        if (uploads.size >= 4) throw BackupRefused(429, "too_many_uploads", "This phone already has 4 files on their way.", retryAfterSec = 5)
        val pending = uploads.values.sumOf { it.file.size }
        val replacedSize = file.replaces_sha256?.let { stored[folderId]?.get(file.path)?.size?.toLong() } ?: 0
        if (used() + pending + file.size - replacedSize > limit) {
            throw BackupRefused(403, "limit_reached", "You've reached your 50 GB phone backup limit. An admin can change it in Settings → Household → People.")
        }
        val id = "u${++serial}"
        uploads[id] = Upload(folderId, file)
        maxOpenSeen = maxOf(maxOpenSeen, uploads.size)
        return UploadStart(id, 0, file.size)
    }

    override suspend fun state(uploadId: String): UploadState {
        val u = uploads[uploadId] ?: throw BackupRefused(404, "no_upload", "gone")
        return UploadState(uploadId, u.received, u.file.size)
    }

    override suspend fun put(uploadId: String, offset: Long, length: Long, from: InputStream): Long {
        maybeRefuse("put")
        val u = uploads[uploadId] ?: throw BackupRefused(404, "no_upload", "gone")
        if (offset != u.received) throw BackupRefused(409, "wrong_offset", "Go on from received.", received = u.received)
        if (chunkDelayMs > 0) delay(chunkDelayMs)
        val buf = ByteArray(length.toInt())
        var got = 0
        while (got < length) {
            val n = from.read(buf, got, length.toInt() - got)
            if (n < 0) throw java.io.EOFException()
            got += n
        }
        u.bytes.write(buf)
        u.received += length
        puts += uploadId to offset
        return u.received
    }

    override suspend fun finish(uploadId: String): FinishReply {
        maybeRefuse("finish")
        val u = uploads[uploadId] ?: throw BackupRefused(404, "no_upload", "gone")
        if (u.received != u.file.size) throw BackupRefused(409, "not_complete", "Not all of it.", received = u.received)
        val bytes = u.bytes.toByteArray()
        if (sha(bytes) != u.file.sha256) {
            uploads.remove(uploadId)
            throw BackupRefused(422, "hash_mismatch", "The file changed.")
        }
        val mine = stored.getValue(u.folder)
        var earlier = false
        var replaced = false
        val old = mine[u.file.path]
        if (old != null) {
            if (u.file.replaces_sha256 != null && sha(old) == u.file.replaces_sha256) {
                replaced = true
            } else if (u.file.replaces_sha256 != null) {
                throw BackupRefused(409, "not_replaceable", "That edit changed on the house.")
            } else {
                mine[u.file.path.substringBeforeLast('.') + " (earlier)." + u.file.path.substringAfterLast('.')] = old
                earlier = true
            }
        }
        mine[u.file.path] = bytes
        uploads.remove(uploadId)
        finished += u.file.path
        return FinishReply("saved", u.file.path, if (isVideo(u.file.path)) "videos" else "pictures", kept_earlier = earlier, replaced = replaced)
    }

    override suspend fun cancel(uploadId: String) {
        cancelled += uploadId
        uploads.remove(uploadId) ?: throw BackupRefused(404, "no_upload", "gone")
    }

    override suspend fun remove(folderId: Long, path: String, sha256: String): RemoveReply {
        maybeRefuse("remove")
        val mine = stored[folderId] ?: throw BackupRefused(404, "no_folder", "no folder")
        val now = mine[path] ?: throw BackupRefused(404, "no_file", "Nothing there.")
        if (!isEditName(path) || sha(now) != sha256) throw BackupRefused(409, "not_replaceable", "Changed on the house.")
        mine.remove(path)
        removed += path
        return RemoveReply("removed")
    }

    companion object {
        const val NO_VIDEOS = "The house has no Videos folder right now, so it can't take backups of videos."
        fun sha(b: ByteArray) = MessageDigest.getInstance("SHA-256").digest(b).joinToString("") { "%02x".format(it.toInt() and 0xFF) }
    }
}

/** Files in memory: folder key → path → bytes (and a fixed time). */
internal class FakeSource(var originals: Boolean = false) : BackupSource {
    val folders = HashMap<String, LinkedHashMap<String, ByteArray>>()
    val opens = mutableListOf<Pair<String, Boolean>>()
    var mtime = 1_700_000_000_000L

    fun put(folder: String, path: String, bytes: ByteArray) {
        folders.getOrPut(folder) { LinkedHashMap() }[path] = bytes
    }

    override val readsOriginals: Boolean get() = originals

    override suspend fun list(folder: BackupFolder): List<PhoneFile> =
        (folders[folder.key] ?: throw IOException("can't read")).map { (p, b) ->
            PhoneFile(p, b.size.toLong(), mtime + b.contentHashCode(), "${folder.key}/$p", media = true)
        }

    override fun open(file: PhoneFile, original: Boolean, offset: Long): InputStream {
        opens += file.path to original
        val folder = file.ref.substringBefore('/')
        val b = folders[folder]?.get(file.path) ?: throw IOException("gone")
        return ByteArrayInputStream(b, offset.toInt(), b.size - offset.toInt())
    }
}

/** Makes a "JPEG" (the JPEG magic plus the original's bytes) unless told to fail. */
internal class FakeCopies(override var unavailable: String? = null) : CopyMaker {
    var made = 0
    var failWith: String? = null
    val tempsSeen = mutableListOf<Int>()
    var tempsDir: File? = null

    override suspend fun make(file: PhoneFile, original: Boolean, out: File): CopyOutcome {
        tempsDir?.let { tempsSeen += (it.listFiles()?.size ?: 0) }
        failWith?.let { return CopyOutcome.Failed(it) }
        made++
        out.writeBytes(byteArrayOf(0xFF.toByte(), 0xD8.toByte(), 0xFF.toByte()) + file.path.toByteArray())
        return CopyOutcome.Made
    }
}

/** HEIC bytes as the sniffer sees them: an ftyp box with brand heic. */
internal fun heic(tail: String): ByteArray =
    byteArrayOf(0, 0, 0, 0x18) + "ftypheic".toByteArray() + byteArrayOf(0, 0, 0, 0) + "mif1heic".toByteArray() + tail.toByteArray()

internal fun jpeg(tail: String): ByteArray = byteArrayOf(0xFF.toByte(), 0xD8.toByte(), 0xFF.toByte(), 0xE0.toByte()) + tail.toByteArray()
