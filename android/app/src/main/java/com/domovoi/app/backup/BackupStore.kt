package com.domovoi.app.backup

import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.serialization.Serializable
import java.io.File
import java.security.MessageDigest

/*
 * Phone backup's own small files, in the app's private storage (outside
 * every backup and transfer, like everything the app keeps:
 * res/xml/data_extraction_rules.xml):
 *
 *   phone-backup/settings.json        the chosen folders, automatic on/off,
 *                                     the place question's answer, and the
 *                                     foreground time used (6 h a day)
 *   phone-backup/<house>/ledger.json  what this house has (BackupLedger.kt)
 *   phone-backup/<house>/report.json  the last run (BackupReport)
 *
 * <house> is a hash of the server's address, so a second house starts its
 * own ledger and never sees another's.
 */

/** A foreground run: when it began and ended (ms since 1970). */
@Serializable
data class ForegroundRun(val start: Long, val end: Long)

@Serializable
data class BackupSettings(
    val folders: List<BackupFolder> = emptyList(),
    /** Back up on its own, every few hours on Wi-Fi at home. */
    val auto: Boolean = false,
    /** The place question was answered (either way); not asked again. */
    val placesAsked: Boolean = false,
    /** The person answered "Back up without places". */
    val placesDeclined: Boolean = false,
    /** Home's "back up this phone" card was put away before setting up. */
    val cardDismissed: Boolean = false,
    /** A backup has been started at least once (the summary was shown). */
    val started: Boolean = false,
    val foreground: List<ForegroundRun> = emptyList(),
)

class BackupStore(private val dir: File) {
    private val settingsFile = File(dir, "settings.json")
    private val _settings = MutableStateFlow(load())
    val settings: StateFlow<BackupSettings> = _settings

    private fun load(): BackupSettings =
        runCatching { BackupLedger.JSON.decodeFromString(BackupSettings.serializer(), settingsFile.readText()) }
            .getOrNull() ?: BackupSettings()

    fun update(change: (BackupSettings) -> BackupSettings) {
        synchronized(this) {
            val next = change(_settings.value)
            _settings.value = next
            writeAtomically(settingsFile, BackupLedger.JSON.encodeToString(BackupSettings.serializer(), next))
        }
    }

    fun houseDir(server: String): File = File(dir, houseKey(server))

    fun ledger(server: String): BackupLedger = BackupLedger.load(File(houseDir(server), "ledger.json"))

    fun report(server: String): BackupReport? = runCatching {
        BackupLedger.JSON.decodeFromString(BackupReport.serializer(), File(houseDir(server), "report.json").readText())
    }.getOrNull()

    fun saveReport(server: String, report: BackupReport) {
        writeAtomically(File(houseDir(server), "report.json"), BackupLedger.JSON.encodeToString(BackupReport.serializer(), report))
    }

    companion object {
        fun houseKey(server: String): String {
            val clean = server.trim().trimEnd('/').lowercase()
            return MessageDigest.getInstance("SHA-256").digest(clean.toByteArray())
                .take(8).joinToString("") { "%02x".format(it.toInt() and 0xFF) }
        }
    }
}

/**
 * Android 15's limit on dataSync foreground services, for an app that
 * targets 36: 6 hours in any 24 (then the system stops the service). A run
 * takes at most [maxRunMs] and only what is left of the day's six hours,
 * less [marginMs], so the system never has to stop it; the ledger makes the
 * next run carry on.
 */
object ForegroundBudget {
    const val WINDOW_MS = 24L * 60 * 60 * 1000
    const val LIMIT_MS = 6L * 60 * 60 * 1000
    const val MARGIN_MS = 30L * 60 * 1000
    const val MAX_RUN_MS = 3L * 60 * 60 * 1000

    /** An ordinary (not foreground) WorkManager job gets 10 minutes. */
    const val PLAIN_RUN_MS = 9L * 60 * 1000

    /** Foreground time used in the 24 hours before [now]. */
    fun used(runs: List<ForegroundRun>, now: Long): Long = runs.sumOf { r ->
        val from = maxOf(r.start, now - WINDOW_MS)
        val to = minOf(r.end, now)
        (to - from).coerceAtLeast(0)
    }

    /** How long the next foreground run may take; 0 when today's time is used up. */
    fun allowed(runs: List<ForegroundRun>, now: Long): Long =
        (LIMIT_MS - MARGIN_MS - used(runs, now)).coerceIn(0, MAX_RUN_MS)

    /** [runs] without what is older than the window, plus [run]. */
    fun record(runs: List<ForegroundRun>, run: ForegroundRun): List<ForegroundRun> =
        (runs.filter { it.end > run.end - WINDOW_MS } + run).takeLast(50)
}
