package com.domovoi.app.backup

import com.domovoi.app.ui.screens.chat.PictureKind
import com.domovoi.app.ui.screens.chat.sniffPicture
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withLock
import kotlinx.serialization.Serializable
import java.io.File
import java.io.FileInputStream
import java.io.IOException
import java.io.InputStream
import java.security.MessageDigest
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicLong

/*
 * One backup run (API_REFERENCE §3.13b, "Phone behaviour the house
 * expects"): read the house's status, hash every file in the chosen folders
 * (an unchanged file's hash comes from the ledger), ask `/check` in batches
 * of at most 500, send what the house needs with at most 4 uploads open,
 * resume each from what the house has (`received`), then `finish`. After an
 * original: its JPEG copy when it is HEIC/HEIF (HeicCopy.kt). A photo
 * changed in place is sent as its `-edited` file, replacing the previous
 * edit (160-0025); one changed back removes the edit.
 *
 * Refusals: limit_reached and house_full stop the run, and the screen shows
 * `detail` exactly; slow_down and too_many_uploads wait for Retry-After;
 * bad_name, too_big, no_videos_folder (and bad_hash) skip the file and list
 * it. Videos are never sent anywhere but where the house puts them: the
 * phone never renames a file. `away` (or no house at all) is "paused until
 * home".
 *
 * Pure Kotlin over [BackupHouse], [BackupSource] and [CopyMaker], so the
 * whole state machine runs on the JVM against a fake house
 * (BackupEngineTest).
 */

/** How a run ended. */
object Outcome {
    const val DONE = "done"
    /** limit_reached / house_full: [BackupReport.detail] is the house's sentence. */
    const val STOPPED = "stopped"
    /** The house said `away`, or couldn't be reached: paused until home. */
    const val AWAY = "away"
    /** This phone may not back up (no_owner, shared_screen, ...): [BackupReport.detail] says why. */
    const val NOT_ALLOWED = "not_allowed"
    /** The connection dropped mid-run: it carries on next time. */
    const val INTERRUPTED = "interrupted"
    /** The run used its time: it carries on next time. */
    const val OUT_OF_TIME = "out_of_time"
    /** No folders are chosen. */
    const val NOTHING = "nothing"
    /** The house didn't prove its pinned identity: nothing was sent ([BackupReport.detail] says why). */
    const val NOT_PROVED = "not_proved"
}

@Serializable
data class SkippedFile(val folder: String, val path: String, val code: String, val detail: String)

/** What one run did, kept for the backup screen (BackupStore.kt). */
@Serializable
data class BackupReport(
    val outcome: String,
    val detail: String? = null,
    val startedAt: Long = 0,
    val finishedAt: Long = 0,
    /** Files in the chosen folders. */
    val files: Int = 0,
    val uploaded: Int = 0,
    val alreadyThere: Int = 0,
    val bytesSent: Long = 0,
    val copies: Int = 0,
    val edits: Int = 0,
    val editsRemoved: Int = 0,
    /** Files that changed while they were being sent (read again next time). */
    val changed: Int = 0,
    val skipped: List<SkippedFile> = emptyList(),
    val skippedCount: Int = 0,
    /** Folders the phone couldn't read (their labels). */
    val unreadable: List<String> = emptyList(),
    /** From the ledger, all runs: HEIC photos backed up without a copy on
     *  Android 8, and ones this phone couldn't convert. */
    val heicOnly: Int = 0,
    val copyFailed: Int = 0,
)

/** Where a run is, for the notification and the screen. */
data class BackupProgress(val phase: String, val done: Int, val total: Int, val bytesSent: Long = 0) {
    companion object {
        const val READING = "reading"
        const val SENDING = "sending"
    }
}

/** A file's SHA-256 (lower-case hex), its first bytes and its length. */
internal class Hashed(val sha: String, val head: ByteArray, val size: Long)

internal fun hashStream(input: InputStream): Hashed {
    val md = MessageDigest.getInstance("SHA-256")
    val buf = ByteArray(256 * 1024)
    val head = ByteArray(64)
    var headLen = 0
    var size = 0L
    input.use {
        while (true) {
            val n = it.read(buf)
            if (n < 0) break
            if (headLen < head.size) {
                val take = minOf(n, head.size - headLen)
                System.arraycopy(buf, 0, head, headLen, take)
                headLen += take
            }
            md.update(buf, 0, n)
            size += n
        }
    }
    val hex = md.digest().joinToString("") { "%02x".format(it.toInt() and 0xFF) }
    return Hashed(hex, head.copyOf(headLen), size)
}

/** The photo kind [head] sniffs as, or null for anything that isn't a photo. */
internal fun photoKindOf(head: ByteArray): String? =
    sniffPicture(head).takeIf { it != PictureKind.UNKNOWN }?.name

/** The bytes of the chosen folders the house doesn't have yet, as far as the
 *  ledger knows (the pre-backup summary's "to back up"): new and changed
 *  files. Copies and edits come on top. */
internal fun pendingOf(key: String, files: List<PhoneFile>, ledger: BackupLedger): Pair<Int, Long> {
    var n = 0
    var bytes = 0L
    files.forEach { f ->
        val e = ledger.entry(key, f.path)
        val known = e != null && e.size == f.size && e.mtime == f.mtimeMs && e.sent
        if (!known) { n++; bytes += f.size }
    }
    return n to bytes
}

/** The run stops here, with [outcome] and the house's [detail]. */
internal class StopRun(val outcome: String, val detail: String?) : Exception(detail)

/**
 * Counts, over one whole file, the house's answers that were not exactly what
 * an honest house says: the offset sent plus the bytes sent (R8F-BACKUP-OFFSET-1).
 * A resume (`wrong_offset`, `not_complete`) is always irregular, since an honest
 * house never sends the phone back. Nothing resets the count, so what goes out
 * for one file is bounded whatever the house answers. [answered] and [resumed]
 * are true on the [limit]th irregular answer.
 */
internal class OffsetGuard(private val limit: Int = 8) {
    private var count = 0

    /** A chunk of [bytes] went out at [sentAt]; the house said [answered]. */
    fun answered(sentAt: Long, bytes: Long, answered: Long): Boolean =
        if (answered == sentAt + bytes) false else ++count >= limit

    /** The house sent the phone back (a refused chunk or finish). */
    fun resumed(): Boolean = ++count >= limit
}

internal class BackupEngine(
    private val house: BackupHouse,
    private val source: BackupSource,
    private val ledger: BackupLedger,
    private val copies: CopyMaker,
    private val temps: CopyTemps,
    private val clock: () -> Long = System::currentTimeMillis,
    private val sleep: suspend (Long) -> Unit = { delay(it) },
    private val onProgress: (BackupProgress) -> Unit = {},
    /** One conversion at a time, process-wide (shared with chat photos). */
    private val convertLock: Mutex = Mutex(),
) {
    private var deadline = Long.MAX_VALUE
    private var rules = BackupRules()

    // The run's counts, safe from the concurrent uploads.
    private val uploaded = AtomicInteger()
    private val already = AtomicInteger()
    private val bytesSent = AtomicLong()
    private val copiesMade = AtomicInteger()
    private val edits = AtomicInteger()
    private val editsRemoved = AtomicInteger()
    private val changed = AtomicInteger()
    private val skipped = mutableListOf<SkippedFile>()
    private var skippedCount = 0
    private val unreadable = mutableListOf<String>()
    private val workDone = AtomicInteger()
    private var workTotal = 0

    suspend fun run(folders: List<BackupFolder>, deadlineMs: Long = Long.MAX_VALUE): BackupReport {
        val started = clock()
        deadline = deadlineMs
        temps.cleanAll()
        var files = 0
        fun report(outcome: String, detail: String? = null): BackupReport {
            val failures = ledger.copyFailures()
            return BackupReport(
                outcome = outcome, detail = detail, startedAt = started, finishedAt = clock(), files = files,
                uploaded = uploaded.get(), alreadyThere = already.get(), bytesSent = bytesSent.get(),
                copies = copiesMade.get(), edits = edits.get(), editsRemoved = editsRemoved.get(),
                changed = changed.get(),
                skipped = synchronized(skipped) { skipped.toList() }, skippedCount = skippedCount,
                unreadable = unreadable.toList(),
                heicOnly = failures[CopyState.NEEDS_ANDROID_9] ?: 0,
                copyFailed = failures.filterKeys { it != CopyState.NEEDS_ANDROID_9 }.values.sum(),
            )
        }
        try {
            if (folders.isEmpty()) return report(Outcome.NOTHING)
            val status = try {
                paced { house.status() }
            } catch (e: CancellationException) {
                throw e
            } catch (e: IOException) {
                return report(Outcome.AWAY)
            }
            rules = status.rules
            if (status.limit_reached) {
                return report(Outcome.STOPPED, status.limit_message ?: "You've reached your phone backup limit.")
            }
            val plans = folders.mapNotNull { f ->
                try {
                    Plan(f, source.list(f))
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    unreadable += f.label
                    null
                }
            }
            files = plans.sumOf { it.files.size }
            hashAll(plans, files)
            cancelStale(plans)
            for (p in plans) runFolder(p)
            return report(Outcome.DONE)
        } catch (e: StopRun) {
            return report(e.outcome, e.detail)
        } catch (e: BackupRefused) {
            return report(outcomeOf(e), e.detail)
        } catch (e: CancellationException) {
            throw e
        } catch (e: IOException) {
            return report(Outcome.INTERRUPTED, null)
        } finally {
            ledger.save(force = true)
            temps.cleanAll()
        }
    }

    private fun outcomeOf(e: BackupRefused): String = when (e.kind) {
        RefusalKind.STOP -> Outcome.STOPPED
        RefusalKind.AWAY -> Outcome.AWAY
        RefusalKind.NOT_ALLOWED -> Outcome.NOT_ALLOWED
        else -> Outcome.INTERRUPTED
    }

    private class Plan(val folder: BackupFolder, val files: List<PhoneFile>)

    /** One folder in this run: its house id, and every name taken in it
     *  (the phone's files, and the copies and edits planned), without case. */
    private inner class Folder(val plan: Plan, var id: Long) {
        val key get() = plan.folder.key
        private val taken = HashSet<String>()

        init {
            plan.files.forEach { f ->
                taken += f.path.lowercase()
                ledger.entry(key, f.path)?.let { e ->
                    e.copy?.path?.takeIf { it.isNotEmpty() }?.let { taken += it.lowercase() }
                    e.edit?.path?.takeIf { it.isNotEmpty() }?.let { taken += it.lowercase() }
                }
            }
        }

        fun reserve(pick: (Set<String>) -> String?): String? = synchronized(taken) {
            pick(taken)?.also { taken += it.lowercase() }
        }
    }

    private fun checkTime() {
        if (clock() >= deadline) throw StopRun(Outcome.OUT_OF_TIME, null)
    }

    // ── reading ─────────────────────────────────────────────────────────

    private fun hashAll(plans: List<Plan>, total: Int) {
        var done = 0
        val original = source.readsOriginals
        for (p in plans) for (f in p.files) {
            checkTime()
            val e = ledger.entry(p.folder.key, f.path)
            if (e == null || e.size != f.size || e.mtime != f.mtimeMs) {
                val readOriginal = original && f.media
                val h = try {
                    hashStream(source.open(f, readOriginal))
                } catch (ex: IOException) {
                    skip(p.folder.label, f.path, "unreadable", "This phone couldn't read this file.")
                    continue
                }
                val kind = photoKindOf(h.head)
                ledger.put(
                    p.folder.key, f.path,
                    (e ?: FileEntry(size = h.size, sha = h.sha)).copy(
                        size = h.size, mtime = f.mtimeMs, sha = h.sha, orig = readOriginal, kind = kind,
                    ),
                )
                ledger.save()
            }
            done++
            if (done % 20 == 0 || done == total) onProgress(BackupProgress(BackupProgress.READING, done, total))
        }
    }

    /** Uploads this phone left open whose file is gone or changed: cancelled,
     *  so they hold no slot and no bytes against the limit. A copy's or an
     *  edit's is made again from scratch, so it goes too. */
    private suspend fun cancelStale(plans: List<Plan>) {
        val live = HashSet<Triple<String, String, String>>()
        plans.forEach { p ->
            p.files.forEach { f -> ledger.entry(p.folder.key, f.path)?.let { live += Triple(p.folder.key, f.path, it.sha) } }
        }
        ledger.openUploads().forEach { (id, o) ->
            if (Triple(o.folder, o.path, o.sha) !in live) {
                try {
                    paced { house.cancel(id) }
                } catch (e: BackupRefused) {
                    // no_upload: already gone.
                }
                ledger.closed(id)
            }
        }
    }

    // ── one folder ──────────────────────────────────────────────────────

    private sealed interface Work {
        val file: PhoneFile
    }
    private class SendOriginal(override val file: PhoneFile, val cf: CheckFile) : Work
    private class CopyStep(override val file: PhoneFile, val lost: Boolean) : Work
    private class EditStep(override val file: PhoneFile, val lost: Boolean) : Work
    private class Revert(override val file: PhoneFile) : Work

    private enum class Target { ORIGINAL, COPY, EDIT }
    private class Asked(val file: PhoneFile, val target: Target, val cf: CheckFile)

    private suspend fun runFolder(plan: Plan) {
        checkTime()
        val folder = try {
            Folder(plan, paced { house.addFolder(plan.folder.key, plan.folder.label) }.id)
        } catch (e: BackupRefused) {
            if (e.kind == RefusalKind.OTHER || e.kind == RefusalKind.SKIP) {
                skip(plan.folder.label, "", e.code, e.detail)       // too_many_folders
                return
            }
            throw e
        }
        ledger.setFolderId(plan.folder.key, folder.id)

        val asks = mutableListOf<Asked>()
        val work = mutableListOf<Work>()
        // What the house confirmed lately is not asked about again.
        val confirmedNow = mutableListOf<Asked>()
        fun ask(a: Asked) {
            if (ledger.isConfirmed(folder.key, a.cf.path, a.cf.sha256, clock())) confirmedNow += a else asks += a
        }
        for (f in plan.files) {
            val e = ledger.entry(folder.key, f.path) ?: continue
            when {
                e.edited -> {
                    // The house keeps the first version at the path; the
                    // change goes as the edit. An edit already sent from
                    // these very bytes is only checked.
                    val ed = e.edit
                    if (ed?.sent == true && ed.src == e.sha && ed.sha != null && ed.size != null) {
                        ask(Asked(f, Target.EDIT, CheckFile(ed.path, ed.size, f.mtimeMs, ed.sha)))
                    } else {
                        work += EditStep(f, lost = false)
                    }
                }
                else -> {
                    ask(Asked(f, Target.ORIGINAL, CheckFile(f.path, e.size, f.mtimeMs, e.sha)))
                    val c = e.copy
                    if (c?.sent == true && c.sha != null && c.size != null) {
                        ask(Asked(f, Target.COPY, CheckFile(c.path, c.size, f.mtimeMs, c.sha)))
                    }
                    if (e.edit?.sent == true && e.base == e.sha) work += Revert(f)
                }
            }
        }
        val batch = minOf(MAX_CHECK_FILES, rules.max_check_files).coerceAtLeast(1)
        val afterOriginals = mutableListOf<Work>()
        // [asked]: the house said so just now. A file skipped on an earlier
        // confirmation keeps that time: a confirmation ages from when the
        // HOUSE last said it, never from a run that didn't ask, or the week
        // would never end.
        fun have(a: Asked, asked: Boolean) {
            already.incrementAndGet()
            if (asked) ledger.confirm(folder.key, a.cf.path, a.cf.sha256, clock())
            if (a.target == Target.ORIGINAL) {
                ledger.update(folder.key, a.file.path) { it.copy(base = it.sha) }
                ledger.entry(folder.key, a.file.path)?.let { if (copyWanted(it)) afterOriginals += CopyStep(a.file, false) }
            }
        }
        // Confirmations for a path or hash the plan no longer has are dropped.
        ledger.pruneConfirmed(folder.key, (asks + confirmedNow).mapTo(HashSet()) { BackupLedger.confirmKey(folder.key, it.cf.path, it.cf.sha256) })
        confirmedNow.forEach { have(it, asked = false) }
        for (chunk in asks.chunked(batch)) {
            checkTime()
            val reply = inFolder(folder) { id -> house.check(id, chunk.map { it.cf }) }
            chunk.forEachIndexed { i, a ->
                val ans = reply.files.getOrNull(i) ?: return@forEachIndexed
                val label = plan.folder.label
                when (ans.status) {
                    "have", "linked" -> have(a, asked = true)
                    "upload" -> {
                        ledger.unconfirm(folder.key, a.cf.path, a.cf.sha256)
                        when (a.target) {
                            Target.ORIGINAL -> work += SendOriginal(a.file, a.cf)
                            Target.COPY -> afterOriginals += CopyStep(a.file, lost = true)
                            Target.EDIT -> work += EditStep(a.file, lost = true)
                        }
                    }
                    // The house's file count for this person is full: that is a stop, not a skipped file.
                    "refused" -> if (ans.code == "limit_reached") {
                        throw StopRun(Outcome.STOPPED, ans.detail?.takeIf { it.isNotBlank() } ?: BackupWords.FILE_LIMIT)
                    } else {
                        skip(label, a.cf.path, ans.code ?: "refused", ans.detail ?: "The house didn't take this file.")
                    }
                }
            }
        }
        work += afterOriginals
        if (work.isEmpty()) return
        workTotal += work.size
        val slots = Semaphore(minOf(MAX_OPEN_UPLOADS, rules.max_open_uploads).coerceAtLeast(1))
        coroutineScope {
            for (w in work) {
                slots.acquire()
                try {
                    checkTime()
                } catch (e: StopRun) {
                    slots.release()
                    throw e
                }
                launch {
                    try {
                        when (w) {
                            is SendOriginal -> sendOriginal(folder, w)
                            is CopyStep -> copyStep(folder, w.file, w.lost)
                            is EditStep -> editStep(folder, w.file, w.lost)
                            is Revert -> revert(folder, w.file)
                        }
                    } finally {
                        slots.release()
                        onProgress(BackupProgress(BackupProgress.SENDING, workDone.incrementAndGet(), workTotal, bytesSent.get()))
                    }
                }
            }
        }
        ledger.save()
    }

    private suspend fun sendOriginal(folder: Folder, w: SendOriginal) {
        val e = ledger.entry(folder.key, w.file.path) ?: return
        val result = send(folder, w.cf) { off -> source.open(w.file, e.orig, off) }
        when (result) {
            is Sent -> {
                ledger.update(folder.key, w.file.path) { it.copy(base = w.cf.sha256) }
                ledger.confirm(folder.key, w.cf.path, w.cf.sha256, clock())
                ledger.save()
                // The original is safe on the house; now its copy beside it.
                ledger.entry(folder.key, w.file.path)?.let { if (copyWanted(it)) copyStep(folder, w.file, false) }
            }
            is Skipped -> skip(folder.plan.folder.label, w.cf.path, result.code, result.detail)
            is Changed -> { ledger.forget(folder.key, w.file.path); changed.incrementAndGet() }
            is Have -> ledger.update(folder.key, w.file.path) { it.copy(base = w.cf.sha256) }
        }
    }

    // ── copies ──────────────────────────────────────────────────────────

    private suspend fun copyStep(folder: Folder, file: PhoneFile, lost: Boolean) {
        val e = ledger.entry(folder.key, file.path) ?: return
        if (!e.sent || !copyWanted(e, lost)) return
        copies.unavailable?.let { why ->
            ledger.update(folder.key, file.path) { it.copy(copy = CopyEntry(path = "", state = CopyState.failed(why))) }
            return
        }
        val name = e.copy?.path?.takeIf { it.isNotEmpty() } ?: folder.reserve { copyPath(file.path, it) }
        if (name == null) {
            ledger.update(folder.key, file.path) {
                it.copy(copy = CopyEntry(path = "", state = CopyState.failed("name_too_long"), tries = COPY_TRIES))
            }
            return
        }
        temps.use { tmp ->
            val made = convertLock.withLock { copies.make(file, e.orig, tmp) }
            if (made is CopyOutcome.Failed) {
                ledger.update(folder.key, file.path) {
                    it.copy(copy = CopyEntry(name, state = CopyState.failed(made.reason), tries = (it.copy?.tries ?: 0) + 1))
                }
                return@use
            }
            val h = hashStream(FileInputStream(tmp))
            val cf = CheckFile(name, h.size, file.mtimeMs, h.sha)
            when (val r = checkThenSend(folder, cf) { off -> openAt(tmp, off) }) {
                is Sent, is Have -> {
                    if (r is Sent) copiesMade.incrementAndGet()
                    ledger.confirm(folder.key, name, h.sha, clock())
                    ledger.update(folder.key, file.path) { it.copy(copy = CopyEntry(name, h.sha, h.size, CopyState.SENT)) }
                }
                is Skipped -> {
                    skip(folder.plan.folder.label, name, r.code, r.detail)
                    ledger.update(folder.key, file.path) {
                        it.copy(copy = CopyEntry(name, state = CopyState.failed(r.code), tries = COPY_TRIES))
                    }
                }
                is Changed -> Unit
            }
            ledger.save()
        }
    }

    // ── edits (160-0025) ────────────────────────────────────────────────

    /**
     * A photo changed in place: the house keeps the first version at its
     * own path, and the new bytes go as `<stem>-edited.jpg` (converted when
     * they aren't a JPEG; as they are, with their own extension, on a phone
     * that can't convert), replacing this phone's previous edit.
     */
    private suspend fun editStep(folder: Folder, file: PhoneFile, lost: Boolean) {
        val e = ledger.entry(folder.key, file.path) ?: return
        if (!e.edited) return
        val prev = e.edit
        if (!lost && prev?.src == e.sha) {
            if (prev.sent) return
            if (prev.failedReason != null && prev.tries >= COPY_TRIES) return
        }
        val replaces = if (lost) null else prev?.takeIf { it.sent }?.sha
        val label = folder.plan.folder.label
        suspend fun record(result: Result, name: String, sha: String, size: Long) {
            when (result) {
                is Sent, is Have -> {
                    if (result is Sent) edits.incrementAndGet()
                    ledger.confirm(folder.key, name, sha, clock())
                    ledger.update(folder.key, file.path) {
                        it.copy(edit = CopyEntry(name, sha, size, CopyState.SENT, src = e.sha))
                    }
                }
                is Skipped -> {
                    skip(label, name, result.code, result.detail)
                    ledger.update(folder.key, file.path) {
                        it.copy(edit = CopyEntry(name, state = CopyState.failed(result.code), tries = COPY_TRIES, src = e.sha))
                    }
                }
                is Changed -> { ledger.forget(folder.key, file.path); changed.incrementAndGet() }
            }
            ledger.save()
        }
        fun nameFor(ext: String): String? =
            prev?.path?.takeIf { it.isNotEmpty() && it.substringAfterLast('.').equals(ext, true) }
                ?: folder.reserve { editPath(file.path, ext, it) }

        // A JPEG goes as it is.
        if (e.kind == "JPEG" || (copies.unavailable != null)) {
            val ext = if (e.kind == "JPEG") "jpg" else file.path.substringAfterLast('.', "").ifEmpty { "jpg" }
            val name = nameFor(ext) ?: return
            val cf = CheckFile(name, e.size, file.mtimeMs, e.sha, replaces.takeIf { prev?.path == name })
            record(checkThenSend(folder, cf) { off -> source.open(file, e.orig, off) }, name, e.sha, e.size)
            return
        }
        temps.use { tmp ->
            val made = convertLock.withLock { copies.make(file, e.orig, tmp) }
            if (made is CopyOutcome.Failed) {
                // Never lose an edit: it goes as it is, with its own extension.
                val ext = file.path.substringAfterLast('.', "").ifEmpty { "bin" }
                val name = nameFor(ext) ?: return@use
                val cf = CheckFile(name, e.size, file.mtimeMs, e.sha, replaces.takeIf { prev?.path == name })
                record(checkThenSend(folder, cf) { off -> source.open(file, e.orig, off) }, name, e.sha, e.size)
                return@use
            }
            val name = nameFor("jpg") ?: return@use
            val h = hashStream(FileInputStream(tmp))
            val cf = CheckFile(name, h.size, file.mtimeMs, h.sha, replaces.takeIf { prev?.path == name })
            record(checkThenSend(folder, cf) { off -> openAt(tmp, off) }, name, h.sha, h.size)
        }
    }

    /** The photo is back to what the house has at its path (the edit was
     *  undone): the house removes this phone's edit (owner: REMOVE). */
    private suspend fun revert(folder: Folder, file: PhoneFile) {
        val ed = ledger.entry(folder.key, file.path)?.edit ?: return
        val sha = ed.sha ?: return
        try {
            // Not through inFolder: a folder the house no longer has holds no
            // edit, so adding it again only to remove nothing is pointless.
            paced { house.remove(folder.id, ed.path, sha) }
            editsRemoved.incrementAndGet()
        } catch (e: BackupRefused) {
            if (e.code !in REVERT_SETTLED) throw e
        }
        ledger.update(folder.key, file.path) { it.copy(edit = null) }
        ledger.save()
    }

    // ── sending one file ────────────────────────────────────────────────

    private sealed interface Result
    private class Sent(val reply: FinishReply) : Result
    private data object Have : Result
    private class Skipped(val code: String, val detail: String) : Result
    private data object Changed : Result

    /** `/check` for one file the phone just made (a copy, an edit), then send it if the house wants it. */
    private suspend fun checkThenSend(folder: Folder, first: CheckFile, open: (Long) -> InputStream): Result {
        var cf = first
        while (true) {
            checkTime()
            val ans = try {
                inFolder(folder) { id -> house.check(id, listOf(cf)) }.files.firstOrNull()
            } catch (e: BackupRefused) {
                if (e.kind == RefusalKind.NOT_REPLACEABLE && cf.replaces_sha256 != null) {
                    cf = cf.copy(replaces_sha256 = null)
                    continue
                }
                throw e
            } ?: return Skipped("no_answer", "The house didn't answer for this file.")
            return when (ans.status) {
                "have", "linked" -> Have
                "upload" -> send(folder, if (ans.replaces) cf else cf.copy(replaces_sha256 = null), open)
                else -> {
                    if (ans.code == "limit_reached") {
                        throw StopRun(Outcome.STOPPED, ans.detail?.takeIf { it.isNotBlank() } ?: BackupWords.FILE_LIMIT)
                    }
                    if (ans.code == "not_replaceable" && cf.replaces_sha256 != null) {
                        cf = cf.copy(replaces_sha256 = null)
                        continue
                    }
                    Skipped(ans.code ?: "refused", ans.detail ?: "The house didn't take this file.")
                }
            }
        }
    }

    /**
     * One file: start (or resume) its upload, send the rest from what the
     * house has, finish. A wrong offset goes on from `received`; an upload
     * the house dropped starts once more; bytes that don't match their hash
     * (the file changed while it was sent) wait for the next run; an edit
     * the house won't replace goes again without `replaces_sha256`.
     */
    private suspend fun send(folder: Folder, first: CheckFile, open: (Long) -> InputStream): Result {
        var cf = first
        var start = when (val b = begin(folder, cf)) {
            is UploadStart -> b
            is Skipped -> return b
            else -> error("unreachable")
        }
        var id = start.upload_id
        ledger.opened(id, OpenUpload(folder.key, cf.path, cf.sha256))
        var received = start.received
        val chunk = minOf(start.chunk_max_bytes, rules.chunk_max_bytes, PHONE_CHUNK_MAX).coerceAtLeast(64 * 1024)
        var restarted = false
        var waits = 0
        // Irregular answers are counted over the whole file, never reset
        // (R8F-BACKUP-OFFSET-1): only a house that sends the phone back adds up.
        val guard = OffsetGuard()
        while (true) {
            checkTime()
            try {
                var stalled = false
                while (received < cf.size && !stalled) {
                    var realign = false
                    open(received).use { s ->
                        while (received < cf.size && !realign) {
                            checkTime()
                            val n = minOf(chunk, cf.size - received)
                            val sentAt = received
                            val now = house.put(id, sentAt, n, s)
                            bytesSent.addAndGet((now - sentAt).coerceAtLeast(0))
                            received = now
                            if (guard.answered(sentAt, n, now)) stalled = true
                            // Not where the stream is: read again from the house's offset.
                            if (stalled || now != sentAt + n) realign = true
                        }
                    }
                }
                if (stalled) return Skipped("stalled", BackupWords.UPLOAD_STALLED)
                val fin = paced { house.finish(id) }
                ledger.closed(id)
                uploaded.incrementAndGet()
                return Sent(fin)
            } catch (e: BackupRefused) {
                when {
                    e.code == "wrong_offset" || e.code == "not_complete" -> {
                        received = e.received ?: paced { house.state(id) }.received
                        if (guard.resumed()) return Skipped("stalled", BackupWords.UPLOAD_STALLED)
                    }
                    e.code == "no_upload" && !restarted -> {
                        restarted = true
                        ledger.closed(id)
                        start = when (val b = begin(folder, cf)) {
                            is UploadStart -> b
                            is Skipped -> return b
                            else -> error("unreachable")
                        }
                        id = start.upload_id
                        ledger.opened(id, OpenUpload(folder.key, cf.path, cf.sha256))
                        received = start.received
                    }
                    e.code == "no_upload" -> {
                        ledger.closed(id)
                        throw IOException("the house dropped this upload twice")
                    }
                    e.code == "hash_mismatch" -> {
                        ledger.closed(id)
                        return Changed
                    }
                    e.kind == RefusalKind.NOT_REPLACEABLE && cf.replaces_sha256 != null -> {
                        // The previous edit changed on the house: the normal
                        // path (it keeps that one as "(earlier)").
                        cf = cf.copy(replaces_sha256 = null)
                        start = when (val b = begin(folder, cf)) {
                            is UploadStart -> b
                            is Skipped -> { ledger.closed(id); return b }
                            else -> error("unreachable")
                        }
                        if (start.upload_id != id) ledger.closed(id)
                        id = start.upload_id
                        ledger.opened(id, OpenUpload(folder.key, cf.path, cf.sha256))
                        received = start.received
                    }
                    e.kind == RefusalKind.WAIT && waits++ < MAX_WAITS -> waitFor(e)
                    e.kind == RefusalKind.STOP -> throw StopRun(Outcome.STOPPED, e.detail)
                    else -> throw e
                }
            } catch (e: java.io.EOFException) {
                // The file got shorter while it was read: it changed.
                return Changed
            }
        }
    }

    /** `POST /uploads`: the [UploadStart], or [Skipped] when the house skips
     *  this file (bad_name, too_big, no_videos_folder). */
    private suspend fun begin(folder: Folder, first: CheckFile): Any {
        var cf = first
        while (true) {
            try {
                return inFolder(folder) { id -> house.begin(id, cf) }
            } catch (e: BackupRefused) {
                when {
                    e.kind == RefusalKind.NOT_REPLACEABLE && cf.replaces_sha256 != null -> cf = cf.copy(replaces_sha256 = null)
                    e.kind == RefusalKind.SKIP -> return Skipped(e.code, e.detail)
                    e.kind == RefusalKind.STOP -> throw StopRun(Outcome.STOPPED, e.detail)
                    else -> throw e
                }
            }
        }
    }

    // ── calls ───────────────────────────────────────────────────────────

    /** [block] with the folder's id; a house that forgot the folder
     *  (`no_folder`) gets it added again, once. */
    private suspend fun <T> inFolder(folder: Folder, block: suspend (Long) -> T): T = try {
        paced { block(folder.id) }
    } catch (e: BackupRefused) {
        if (e.code != "no_folder") throw e
        folder.id = paced { house.addFolder(folder.key, folder.plan.folder.label) }.id
        ledger.setFolderId(folder.key, folder.id)
        paced { block(folder.id) }
    }

    /** A paced call: slow_down and too_many_uploads wait for Retry-After and try again. */
    private suspend fun <T> paced(block: suspend () -> T): T {
        var waits = 0
        while (true) {
            try {
                return block()
            } catch (e: BackupRefused) {
                if (e.kind != RefusalKind.WAIT || waits++ >= MAX_WAITS) throw e
                waitFor(e)
            }
        }
    }

    private suspend fun waitFor(e: BackupRefused) {
        val ms = waitMs(e)
        if (clock() + ms >= deadline) throw StopRun(Outcome.OUT_OF_TIME, null)
        sleep(ms)
    }

    private fun skip(folder: String, path: String, code: String, detail: String) = synchronized(skipped) {
        skippedCount++
        if (skipped.size < MAX_LISTED) skipped += SkippedFile(folder, path, code, detail)
    }

    companion object {
        /** How many waits in a row before a run gives up for now. */
        internal const val MAX_WAITS = 20

        /** How many skipped files a report lists by name. */
        internal const val MAX_LISTED = 200

        /**
         * `/remove` refusals that settle a revert quietly: the ledger forgets
         * the edit and nothing is shown. `no_file`: already gone (a repeat, or
         * deleted in Files). `no_folder`: the house no longer has the folder,
         * so there is no edit in it to remove. `not_replaceable`: changed on
         * the house, so it stays there for the household to manage in Files.
         */
        internal val REVERT_SETTLED = setOf("no_file", "no_folder", "not_replaceable")

        /** How long to wait for a refusal: its Retry-After, else 30 s for
         *  slow_down and 5 s for too_many_uploads; 1 s to 5 min. */
        internal fun waitMs(e: BackupRefused): Long {
            val sec = e.retryAfterSec ?: if (e.code == "slow_down") 30 else 5
            return sec.coerceIn(1, 300) * 1000
        }

        internal fun openAt(f: File, offset: Long): InputStream =
            FileInputStream(f).also { if (offset > 0) it.channel.position(offset) }
    }
}
