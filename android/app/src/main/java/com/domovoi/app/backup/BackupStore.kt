package com.domovoi.app.backup

import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonObject
import java.io.File
import java.security.MessageDigest

/*
 * Phone backup's own small files, in the app's private storage (outside
 * every backup and transfer, like everything the app keeps:
 * res/xml/data_extraction_rules.xml):
 *
 *   phone-backup/settings.json         per house: the chosen folders,
 *                                      automatic on/off, the place and
 *                                      "started" answers; and, for the whole
 *                                      app, the foreground time used (6 h a day)
 *   phone-backup/h-<house>/ledger.json  what this house has (BackupLedger.kt)
 *   phone-backup/h-<house>/report.json  the last run (BackupReport)
 *
 * <house> is a hash of the house's pinned identity (its key's fingerprint),
 * so a house is the same house at any address, and a second house starts
 * its own settings and ledger and never sees another's. A house the phone
 * has no pinned identity for has no key, so nothing is kept for it and
 * nothing is backed up to it (BackupTargets.kt).
 *
 * Before round 8 the settings were one set for the whole app, and the
 * ledger sat under a hash of the address. [BackupStore.houseFor] hands the
 * old settings to the one house the old ledger shows they were used with.
 */

/** A foreground run: when it began and ended (ms since 1970). */
@Serializable
data class ForegroundRun(val start: Long, val end: Long)

/** What one house is set up with. */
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
)

/** The settings file before round 8: one set for the whole app. */
@Serializable
data class LegacyBackupSettings(
    val folders: List<BackupFolder> = emptyList(),
    val auto: Boolean = false,
    val placesAsked: Boolean = false,
    val placesDeclined: Boolean = false,
    val cardDismissed: Boolean = false,
    val started: Boolean = false,
    val foreground: List<ForegroundRun> = emptyList(),
) {
    val used: Boolean get() = folders.isNotEmpty() || auto || started
    fun forHouse() = BackupSettings(folders, auto, placesAsked, placesDeclined, cardDismissed, started)
}

@Serializable
data class BackupStoreData(
    val v: Int = 2,
    /** House key → that house's settings. */
    val houses: Map<String, BackupSettings> = emptyMap(),
    val foreground: List<ForegroundRun> = emptyList(),
    /** Old single settings still waiting for the house they belong to. */
    val legacy: LegacyBackupSettings? = null,
)

class BackupStore(private val dir: File) {
    private val settingsFile = File(dir, "settings.json")
    private val _data = MutableStateFlow(load())
    val data: StateFlow<BackupStoreData> = _data

    private fun load(): BackupStoreData {
        val text = runCatching { settingsFile.readText() }.getOrNull() ?: return BackupStoreData()
        val obj = runCatching { BackupLedger.JSON.parseToJsonElement(text) as? JsonObject }.getOrNull() ?: return BackupStoreData()
        return if ("houses" in obj) {
            runCatching { BackupLedger.JSON.decodeFromString(BackupStoreData.serializer(), text) }.getOrNull() ?: BackupStoreData()
        } else {
            val old = runCatching { BackupLedger.JSON.decodeFromString(LegacyBackupSettings.serializer(), text) }.getOrNull()
                ?: return BackupStoreData()
            BackupStoreData(foreground = old.foreground, legacy = old.takeIf { it.used })
        }
    }

    private fun change(f: (BackupStoreData) -> BackupStoreData) {
        synchronized(this) {
            val next = f(_data.value)
            if (next == _data.value) return
            _data.value = next
            writeAtomically(settingsFile, BackupLedger.JSON.encodeToString(BackupStoreData.serializer(), next))
        }
    }

    /** What [house] is set up with; nothing (the defaults) for a house not set up or none. */
    fun settings(house: String?): BackupSettings = settingsIn(_data.value, house)

    fun update(house: String, change: (BackupSettings) -> BackupSettings) = change { d ->
        d.copy(houses = d.houses + (house to change(d.houses[house] ?: BackupSettings())))
    }

    /**
     * The phone forgot the house (its pinned identity went): its backup
     * choice, folders, "started" answer and report go, and its ledger with
     * them. Other houses' stay.
     */
    fun forgetHouse(house: String) {
        change { d -> if (house in d.houses) d.copy(houses = d.houses - house) else d }
        houseDir(house).deleteRecursively()
    }

    /** Whether any house has automatic backup on (the periodic job's reason to exist). */
    fun anyAuto(): Boolean = _data.value.houses.values.any { it.auto }

    fun foreground(): List<ForegroundRun> = _data.value.foreground

    fun recordForeground(run: ForegroundRun) = change { it.copy(foreground = ForegroundBudget.record(it.foreground, run)) }

    /**
     * The key for the house at [server] whose pinned identity is [fingerprint]
     * (null: the phone pins none, so no key and nothing backed up). The first
     * time a house is named, the pre-round-8 settings go to it when the old
     * ledger shows it was the one house they were used with (its address
     * hash is the only old ledger folder); with none or another's, they are
     * left and the house is set up again. Its old ledger moves with them.
     */
    fun houseFor(server: String, fingerprint: String?): String? {
        val key = houseKey(fingerprint ?: return null)
        // The check and the migration under one lock (change() takes it
        // too, re-entrantly): two callers can't both migrate.
        synchronized(this) {
            val legacy = _data.value.legacy
            if (legacy != null && key !in _data.value.houses) {
                val evidence = oldLedgerFolders()
                if (evidence == listOf(addressKey(server))) {
                    val old = File(dir, evidence.single())
                    val now = houseDir(key)
                    if (!now.exists()) old.renameTo(now)
                    change { it.copy(houses = it.houses + (key to legacy.forHouse()), legacy = null) }
                }
            }
        }
        return key
    }

    /** The pre-round-8 per-address folders that hold a ledger or a report. */
    private fun oldLedgerFolders(): List<String> =
        dir.listFiles { f -> f.isDirectory && OLD_DIR.matches(f.name) && (File(f, "ledger.json").exists() || File(f, "report.json").exists()) }
            ?.map { it.name }?.sorted().orEmpty()

    fun houseDir(house: String): File = File(dir, "h-$house")

    fun ledger(house: String): BackupLedger = BackupLedger.load(File(houseDir(house), "ledger.json"))

    fun report(house: String): BackupReport? = runCatching {
        BackupLedger.JSON.decodeFromString(BackupReport.serializer(), File(houseDir(house), "report.json").readText())
    }.getOrNull()

    fun saveReport(house: String, report: BackupReport) {
        writeAtomically(File(houseDir(house), "report.json"), BackupLedger.JSON.encodeToString(BackupReport.serializer(), report))
    }

    companion object {
        private val OLD_DIR = Regex("[0-9a-f]{16}")

        fun settingsIn(data: BackupStoreData, house: String?): BackupSettings =
            house?.let { data.houses[it] } ?: BackupSettings()

        private fun hash8(text: String): String =
            MessageDigest.getInstance("SHA-256").digest(text.toByteArray())
                .take(8).joinToString("") { "%02x".format(it.toInt() and 0xFF) }

        /** The house's key: a hash of its pinned identity's fingerprint. */
        fun houseKey(fingerprint: String): String = hash8(fingerprint.trim())

        /** The pre-round-8 ledger folder's name: a hash of the address. */
        internal fun addressKey(server: String): String = hash8(server.trim().trimEnd('/').lowercase())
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
