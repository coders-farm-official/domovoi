package com.domovoi.app.backup

import java.util.Locale

/*
 * What phone backup says, in one place so the screen, the Home card and the
 * notification say the same, and the tests pin it. Plain words; the iPhone
 * app says the same things (160-0005).
 */
object BackupWords {
    const val TITLE = "Phone backup"
    const val WHAT = "Copies the photos and folders you choose from this phone to your home server. " +
        "One way only: this phone to the house."
    const val HOUSEHOLD_SEES = "The house stores these files in its Pictures and Videos folders, where everyone in " +
        "your household can see them in Files and Photos, and where the house's own features can use them: " +
        "search, and face recognition when it is on."
    const val DELETE_KEEPS = "Deleting something on this phone never removes it from the house."
    const val HOME_ONLY = "Backs up only on your home Wi-Fi."
    const val PAUSED_TITLE = "Paused until home"
    const val PAUSED = "Phone backup works only at home. It starts again when this phone is back on your home Wi-Fi."
    const val FOLDER_STOP_KEEPS = "Stopping a folder keeps everything already backed up from it on the house."
    const val AUTO_SUB = "Every few hours, on Wi-Fi at home, when the battery isn't low."
    const val ANDROID_8 = "HEIC photos are backed up as they are. A JPEG copy that every screen can show needs Android 9 or newer."
    const val COPIES = "HEIC photos also get a JPEG copy beside them, so every screen can show them."
    const val EDITS = "If you edit a photo on this phone, the edit is backed up beside the original as \"-edited\"."
    const val FILE_LIMIT = "The house already keeps the most files it will for one person (200,000), so this backup stopped. " +
        "Nothing more is sent until some are taken off the house."
    const val NOT_PROVED = "This house hasn't proved its identity to this phone, so nothing is backed up to it. " +
        "Open Domovoi on your home Wi-Fi and it checks again."
    const val NOT_PROVED_NO_PIN = "This phone hasn't pinned this house's identity yet, so nothing is backed up to it. " +
        "Pair or reconnect to the house on your home Wi-Fi first."
    const val UPLOAD_STALLED = "The house kept answering with the same place in this file, so it was left for the next backup."
    const val NOT_PROVED_MISMATCH = "Whatever answered isn't the house this phone paired with, so nothing is backed up to it."
    const val NOT_SET_UP = "Phone backup isn't set up for this house yet. Choose folders to start."

    /** Which house this backup is for. */
    fun houseLine(name: String) = "Backing up to $name. Each house has its own folders and its own switch."
    fun notificationTitle(name: String) = "Backing up this phone to $name"
    const val NOT_PAIRED = "Pair this phone with the house first. Then it can back up."

    // Photos and videos access for Camera and Screenshots (Android 14+ may
    // allow only some, or one kind: MediaAccess).
    const val ALLOW_MEDIA = "Allow photos and videos for Domovoi to back up Camera and Screenshots."
    const val SELECTED_ONLY = "Only the photos and videos you selected for Domovoi are backed up from Camera and " +
        "Screenshots. To back up all of them, change the selection and choose \"Allow all\"."
    const val VIDEOS_ONLY = "Videos from Camera and Screenshots are backed up. Domovoi isn't allowed to see " +
        "all your photos, so some or all of them aren't."
    const val PHOTOS_ONLY = "Photos from Camera and Screenshots are backed up. Domovoi isn't allowed to see " +
        "all your videos, so some or all of them aren't."
    const val CHANGE_SELECTION = "change selection"

    /** The line the folders card shows about photo access, or null when
     *  every photo can be read or no preset folder is chosen. */
    fun mediaLine(access: MediaAccess, presetChosen: Boolean): String? = when {
        !presetChosen -> null
        access == MediaAccess.NONE -> ALLOW_MEDIA
        access == MediaAccess.SELECTED -> SELECTED_ONLY
        access == MediaAccess.VIDEOS_ONLY -> VIDEOS_ONLY
        access == MediaAccess.PHOTOS_ONLY -> PHOTOS_ONLY
        else -> null
    }
    const val ROOM_MODE = "A phone in room mode doesn't back up."

    // The place question (HEIC plan §2, Q5), shown before Android's own prompt.
    const val PLACES_TITLE = "Keep where your photos were taken?"
    const val PLACES_BODY = "Android hides the place a photo was taken from apps unless you allow it. " +
        "Allow it and your backed-up photos keep that place, just as they have it on this phone. " +
        "It goes only to your home server, and Domovoi never uses it to find where you are."
    const val PLACES_ALLOW = "Allow"
    const val PLACES_WITHOUT = "Back up without places"
    const val PLACES_OFF = "Backed up without where photos were taken. To include it, allow Photos location for Domovoi " +
        "in Android's settings."

    /** "2.4 GB", "512 MB", "12 KB": sizes as people read them. */
    fun size(bytes: Long): String {
        val b = bytes.coerceAtLeast(0)
        if (b < 1024) return "$b bytes"
        val kb = b / 1024.0
        if (kb < 1024) return String.format(Locale.ROOT, "%.0f KB", kb)
        val mb = kb / 1024.0
        if (mb < 1024) return String.format(Locale.ROOT, "%.0f MB", mb)
        val gb = mb / 1024.0
        return if (gb >= 10) String.format(Locale.ROOT, "%.0f GB", gb) else String.format(Locale.ROOT, "%.1f GB", gb)
    }

    /** A destination line: where photos (and other files) and videos go. */
    data class Destination(val what: String, val where: String?, val note: String? = null)

    /**
     * BOTH destinations (160-0023): Pictures for photos and other files,
     * Videos for videos; with no Videos folder, videos are skipped and the
     * line says so (they never go into Pictures).
     */
    fun destinations(status: BackupStatus): List<Destination> = listOf(
        Destination("Photos and other files", status.house_path ?: "Pictures › Phone backups"),
        if (status.videos_house_path != null) {
            Destination("Videos", status.videos_house_path)
        } else {
            Destination(
                "Videos", null,
                "The house has no Videos folder right now, so videos aren't backed up. " +
                    "An admin can set one in Settings → Household → Media folders.",
            )
        },
    )

    /** Under the progress line: why its count isn't the "To back up" one
     *  (files the house has are left out, copies and edits are added, and
     *  folders are counted one after another). */
    const val SENDING_COUNTS = "Counts only what the house still needs, including JPEG copies and edits. " +
        "The total can grow as each folder is checked."

    /** The limit line, and that copies count toward it. While a backup runs
     *  the amount used isn't re-read, so it isn't said. */
    fun limitLine(status: BackupStatus, makesCopies: Boolean, running: Boolean = false): String {
        val used = size(status.used_bytes)
        val limit = size(status.limit_bytes)
        val left = size(status.left_bytes.takeIf { it > 0 } ?: (status.limit_bytes - status.used_bytes).coerceAtLeast(0))
        val counted = if (makesCopies) "JPEG copies of HEIC photos and your latest edits" else "your latest edits"
        val toward = "${counted.replaceFirstChar { it.uppercase() }} count toward it."
        return when {
            running -> "Your limit is $limit. The amount used updates when this backup finishes. $toward"
            status.used_bytes <= 0 -> "Nothing backed up yet. Your limit is $limit. $toward"
            else -> "Your backups use $used of your $limit limit. $left left. Includes $counted."
        }
    }

    /** The house's space, as the summary shows it: Pictures' disk, and the
     *  Videos disk when it is another one. */
    fun houseSpace(status: BackupStatus): String {
        val pictures = status.house_disk?.available_bytes
        val videos = status.videos_disk?.available_bytes
        val p = pictures?.let { "${size(it)} free" } ?: "unknown"
        val sameDisk = status.videos_disk == null || status.videos_disk == status.house_disk
        return if (sameDisk || videos == null) p else "$p for photos, ${size(videos)} free for videos"
    }

    fun toBackUp(files: Int, bytes: Long): String = when (files) {
        0 -> "Nothing new"
        1 -> "1 file, ${size(bytes)}"
        else -> "$files files, ${size(bytes)}"
    }

    /** The lines about copies this phone couldn't make (HEIC plan §2). */
    fun copyLines(report: BackupReport?): List<String> = buildList {
        val r = report ?: return@buildList
        if (r.heicOnly > 0) {
            add("${photos(r.heicOnly)} backed up as HEIC only. A viewable copy needs Android 9 or newer.")
        }
        if (r.copyFailed > 0) {
            add("${photos(r.copyFailed)} backed up without a viewable copy (this phone couldn't convert them).")
        }
    }

    private fun photos(n: Int) = if (n == 1) "1 photo was" else "$n photos were"

    /** The last run in one line ([now] for "2 hours ago"). */
    fun outcomeLine(r: BackupReport, now: Long): String = when (r.outcome) {
        Outcome.DONE -> buildString {
            append("Backed up ${ago(r.finishedAt, now)}.")
            val sent = r.uploaded
            if (sent > 0) append(" ${if (sent == 1) "1 file" else "$sent files"} sent, ${size(r.bytesSent)}.")
            else append(" Everything was already on the house.")
        }
        Outcome.STOPPED -> r.detail ?: "Backup stopped."
        Outcome.AWAY -> PAUSED_TITLE + ". " + PAUSED
        Outcome.NOT_ALLOWED -> r.detail ?: "This phone can't back up."
        Outcome.INTERRUPTED -> (r.detail?.let { "$it " } ?: "") +
            "The connection to the house dropped. It carries on from where it stopped next time."
        Outcome.OUT_OF_TIME -> "Backed up part of it ${ago(r.finishedAt, now)}. It carries on next time."
        Outcome.NOTHING -> "No folders chosen yet."
        Outcome.NOT_PROVED -> r.detail ?: NOT_PROVED
        else -> "Backup stopped."
    }

    /** Whether Home's card should speak up about the last run. */
    fun needsAttention(r: BackupReport?): Boolean =
        r != null && (r.outcome == Outcome.STOPPED || r.outcome == Outcome.NOT_ALLOWED || r.outcome == Outcome.NOT_PROVED || r.skippedCount > 0)

    fun ago(at: Long, now: Long): String {
        val min = ((now - at) / 60_000).coerceAtLeast(0)
        return when {
            min < 1 -> "just now"
            min < 60 -> if (min == 1L) "1 minute ago" else "$min minutes ago"
            min < 24 * 60 -> (min / 60).let { if (it == 1L) "1 hour ago" else "$it hours ago" }
            else -> (min / (24 * 60)).let { if (it == 1L) "yesterday" else "$it days ago" }
        }
    }

    /** The screen's title for a phone the house won't back up, by `code`. */
    fun notAllowedTitle(code: String): String = when (code) {
        "no_owner" -> "This phone doesn't belong to anyone yet"
        "shared_screen" -> "Shared screens don't back up"
        "not_paired" -> "This phone isn't paired"
        "no_pictures_folder" -> "The house has no Pictures folder"
        else -> "This phone can't back up"
    }

    /** The notification's line while a run goes. */
    fun progressLine(p: BackupProgress): String = when (p.phase) {
        BackupProgress.READING -> "Reading files: ${p.done} of ${p.total}"
        else -> "Sending to the house: ${p.done} of ${p.total}" + if (p.bytesSent > 0) " (${size(p.bytesSent)})" else ""
    }
}
