package com.domovoi.app.backup

import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import java.io.File

/*
 * The phone's own record of what it backed up to one house (HEIC plan §2,
 * "Ledger"): per file, the size and time its hash was taken at (so an
 * unchanged file is never read twice), its SHA-256, whether that hash was
 * taken with the photo's place in it, whether its bytes are HEIC/HEIF,
 * whether the house has it, and its JPEG copy's name, hash and state. Also
 * the uploads this phone left open on the house, so a later run resumes or
 * cancels them, and the house's folder ids.
 *
 * It is only a cache: the house's `/check` stays the truth, so a lost or
 * damaged ledger costs re-reading files and nothing else. A copy is the one
 * thing only the ledger remembers (the house pairs by name alone), which is
 * why a copy the house already has is never made again.
 *
 * Edits (160-0025): a photo changed in place on the phone (same path, new
 * bytes) is sent as `<stem>-edited.jpg` beside the original, replacing the
 * phone's previous edit; [FileEntry.base] is what the house keeps at the
 * original's own path, and [FileEntry.edit] the latest edit sent.
 */

/** A copy's state: [SENT] (the house has it), or `failed:<reason>`. */
object CopyState {
    const val SENT = "sent"
    const val FAILED = "failed:"

    /** Android 8: the original only (HEIC plan Q7). */
    const val NEEDS_ANDROID_9 = "needs_android_9"

    /** Android 9+ without a HEIF decoder on this phone. */
    const val NO_DECODER = "no_decoder"

    fun failed(reason: String) = FAILED + reason
}

@Serializable
data class CopyEntry(
    val path: String,
    val sha: String? = null,
    val size: Long? = null,
    val state: String,
    val tries: Int = 0,
    /** An edit: the SHA-256 of the phone's bytes it was made from. */
    val src: String? = null,
) {
    val sent: Boolean get() = state == CopyState.SENT
    val failedReason: String? get() = if (state.startsWith(CopyState.FAILED)) state.removePrefix(CopyState.FAILED) else null
}

@Serializable
data class FileEntry(
    val size: Long,
    val mtime: Long? = null,
    val sha: String,
    /** The hash was taken with the photo's original bytes (its place kept,
     *  MediaStore.setRequireOriginal); the upload must read it the same way. */
    val orig: Boolean = false,
    /** What its bytes sniff as, when they are a photo (ChatPhotoPlan.kt's
     *  [com.domovoi.app.ui.screens.chat.PictureKind] name: "JPEG", "HEIC", ...). */
    val kind: String? = null,
    /** The SHA-256 the house holds at this file's own path (what this phone
     *  sent, or found there); null before the house has it. */
    val base: String? = null,
    /** The JPEG copy of a HEIC/HEIF original. */
    val copy: CopyEntry? = null,
    /** The latest edit sent as `-edited` (a photo changed in place). */
    val edit: CopyEntry? = null,
) {
    /** The house has exactly the bytes the phone has now. */
    val sent: Boolean get() = base != null && base == sha

    /** Bytes that sniff as HEIC or HEIF get a JPEG copy (AVIF doesn't: the house reads it). */
    val heif: Boolean get() = kind == "HEIC" || kind == "HEIF"

    /** A photo, whose change in place is an edit (other files keep the house's "(earlier)" rule). */
    val photo: Boolean get() = kind in PHOTO_KINDS

    /** The phone's bytes changed after the house got them: an edit. */
    val edited: Boolean get() = photo && base != null && base != sha

    companion object {
        val PHOTO_KINDS = setOf("JPEG", "PNG", "WEBP", "HEIC", "HEIF", "AVIF")
    }
}

@Serializable
data class OpenUpload(val folder: String, val path: String, val sha: String)

@Serializable
data class LedgerData(
    val v: Int = 1,
    /** Folder key → the house's folder id. */
    val folders: Map<String, Long> = emptyMap(),
    /** "<folder key>\u0000<path>" → what is known about that file. */
    val files: Map<String, FileEntry> = emptyMap(),
    /** Upload id → which file it is. */
    val open: Map<String, OpenUpload> = emptyMap(),
    /** "<folder key>\u0000<path>\u0000<sha256>" → when (ms since 1970) the
     *  house last said it has exactly those bytes there. Such a file is not
     *  asked about again until [CONFIRMED_FOR_MS] has passed. */
    val confirmed: Map<String, Long> = emptyMap(),
)

/**
 * The ledger in memory, saved to [file] (null: memory only, the tests).
 * Every method is safe from the engine's concurrent uploads.
 */
class BackupLedger(private val file: File?, initial: LedgerData = LedgerData()) {
    private val lock = Any()
    private val folders = HashMap(initial.folders)
    private val files = HashMap(initial.files)
    private val open = HashMap(initial.open)
    private val confirmed = HashMap(initial.confirmed)
    private var dirty = 0

    /** The house said it has [sha] at [path] in [folder], at [now]. */
    fun confirm(folder: String, path: String, sha: String, now: Long) = synchronized(lock) {
        confirmed[confirmKey(folder, path, sha)] = now
        dirty++
    }

    /** The house's answer says that file is gone (or never was): forget the confirmation. */
    fun unconfirm(folder: String, path: String, sha: String) = synchronized(lock) {
        if (confirmed.remove(confirmKey(folder, path, sha)) != null) dirty++
    }

    /** Confirmed by the house within [CONFIRMED_FOR_MS] before [now]. */
    fun isConfirmed(folder: String, path: String, sha: String, now: Long): Boolean = synchronized(lock) {
        val at = confirmed[confirmKey(folder, path, sha)] ?: return false
        now - at in 0 until CONFIRMED_FOR_MS
    }

    /**
     * Drop [folder]'s confirmations that are not in [keep] (their
     * [confirmKey]s): a path or hash that is no longer in the plan would
     * otherwise sit in the ledger for good. Other folders' are left.
     */
    fun pruneConfirmed(folder: String, keep: Set<String>) = synchronized(lock) {
        val prefix = "$folder\u0000"
        if (confirmed.keys.removeAll { it.startsWith(prefix) && it !in keep }) dirty++
    }

    /** When the house last said it has those bytes there, or null (for the tests). */
    fun confirmedAt(folder: String, path: String, sha: String): Long? = synchronized(lock) { confirmed[confirmKey(folder, path, sha)] }

    /** How many files are confirmed (for the tests). */
    fun confirmedCount(): Int = synchronized(lock) { confirmed.size }

    fun folderId(key: String): Long? = synchronized(lock) { folders[key] }
    fun setFolderId(key: String, id: Long) = synchronized(lock) { folders[key] = id; dirty++ }

    fun entry(folder: String, path: String): FileEntry? = synchronized(lock) { files[key(folder, path)] }

    fun put(folder: String, path: String, entry: FileEntry) = synchronized(lock) { files[key(folder, path)] = entry; dirty++ }

    fun update(folder: String, path: String, change: (FileEntry) -> FileEntry) = synchronized(lock) {
        val k = key(folder, path)
        files[k]?.let { files[k] = change(it); dirty++ }
    }

    /** Forget a file's hash (it changed while it was being sent): the next run reads it again. */
    fun forget(folder: String, path: String) = synchronized(lock) { files.remove(key(folder, path)); dirty++ }

    fun openUploads(): Map<String, OpenUpload> = synchronized(lock) { HashMap(open) }
    fun opened(id: String, upload: OpenUpload) = synchronized(lock) { open[id] = upload; dirty++ }
    fun closed(id: String) = synchronized(lock) { if (open.remove(id) != null) dirty++ }

    fun entries(): Map<String, FileEntry> = synchronized(lock) { HashMap(files) }

    fun snapshot(): LedgerData = synchronized(lock) { LedgerData(1, HashMap(folders), HashMap(files), HashMap(open), HashMap(confirmed)) }

    /** Copies this phone couldn't make, by reason (for the backup screen's lines). */
    fun copyFailures(): Map<String, Int> = synchronized(lock) {
        files.values.mapNotNull { it.copy?.failedReason }.groupingBy { it }.eachCount()
    }

    /** Save when something changed and [force] or enough has. */
    fun save(force: Boolean = false) {
        val f = file ?: return
        val data = synchronized(lock) {
            if (dirty == 0 || (!force && dirty < SAVE_EVERY)) return
            dirty = 0
            snapshot()
        }
        writeAtomically(f, JSON.encodeToString(LedgerData.serializer(), data))
    }

    companion object {
        private const val SAVE_EVERY = 50

        /** A file the house confirmed isn't asked about again for a week; then it is, so a file
         *  taken off the house is noticed and sent again. */
        const val CONFIRMED_FOR_MS = 7L * 24 * 60 * 60 * 1000

        fun confirmKey(folder: String, path: String, sha: String) = "$folder\u0000$path\u0000$sha"
        internal val JSON = Json { ignoreUnknownKeys = true; encodeDefaults = false; explicitNulls = false }

        fun key(folder: String, path: String) = "$folder\u0000$path"

        /** The ledger saved at [file], or an empty one when there is none or it can't be read. */
        fun load(file: File): BackupLedger {
            val data = runCatching { JSON.decodeFromString(LedgerData.serializer(), file.readText()) }.getOrNull()
            return BackupLedger(file, data ?: LedgerData())
        }
    }
}

/** Write [text] to [f] through a temporary file and a rename, so a stop
 *  mid-write never leaves half a file. */
internal fun writeAtomically(f: File, text: String) {
    f.parentFile?.mkdirs()
    val tmp = File(f.parentFile, f.name + ".tmp")
    tmp.writeText(text)
    if (!tmp.renameTo(f)) {
        f.delete()
        tmp.renameTo(f)
    }
}
