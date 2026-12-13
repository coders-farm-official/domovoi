package com.domovoi.app.backup

import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.SystemClock
import androidx.core.app.NotificationCompat
import androidx.work.BackoffPolicy
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.Data
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.ExistingWorkPolicy
import androidx.work.ForegroundInfo
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkInfo
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import androidx.work.workDataOf
import com.domovoi.app.DomovoiApplication
import com.domovoi.app.net.HouseholdLock
import com.domovoi.app.ui.screens.chat.pictureConversionLock
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.withContext
import java.io.File
import java.util.concurrent.TimeUnit

/*
 * Phone backup in the background (160-0005: "WorkManager on Android (Wi-Fi
 * only)"). Two unique jobs run the same worker: "phone-backup", started by
 * "Back up now", and "phone-backup-auto", every 6 hours while automatic
 * backup is on. Both need an unmetered network (Wi-Fi); the auto one also a
 * battery that isn't low. Whether the Wi-Fi is the home one is the house's
 * to say: unreachable, or `away`, is "paused until home".
 *
 * A long run is a foreground job (type dataSync, the model download's
 * pattern) with a progress notification and a stop button. Android 15 gives
 * dataSync 6 hours in any 24 for an app that targets 36, so each run takes
 * at most 3 hours and only what is left of the day's six ([ForegroundBudget]);
 * when Android won't start the foreground job (a start from the background),
 * or the day's time is used, it runs as an ordinary job for 9 minutes. The
 * ledger makes every run carry on where the last stopped.
 */
object PhoneBackupJobs {
    const val NOW = "phone-backup"
    const val AUTO = "phone-backup-auto"
    const val TAG = "phone-backup-run"
    /** Marks the automatic job's runs. */
    const val AUTO_TAG = "phone-backup-auto-run"
    private const val AUTO_HOURS = 6L

    @Volatile private var store: BackupStore? = null

    fun store(context: Context): BackupStore = store ?: synchronized(this) {
        store ?: BackupStore(File(context.applicationContext.filesDir, "phone-backup")).also { store = it }
    }

    fun runNow(context: Context) {
        val request = OneTimeWorkRequestBuilder<PhoneBackupWorker>()
            .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.UNMETERED).build())
            .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 1, TimeUnit.MINUTES)
            .addTag(TAG)
            .build()
        WorkManager.getInstance(context).enqueueUniqueWork(NOW, ExistingWorkPolicy.KEEP, request)
    }

    /** The periodic job runs while any house has automatic backup on; each run checks the active house's own switch. */
    fun refreshAuto(context: Context) = setAuto(context, store(context).anyAuto())

    fun setAuto(context: Context, on: Boolean) {
        val wm = WorkManager.getInstance(context)
        if (!on) {
            wm.cancelUniqueWork(AUTO)
            return
        }
        val request = PeriodicWorkRequestBuilder<PhoneBackupWorker>(AUTO_HOURS, TimeUnit.HOURS)
            .setConstraints(
                Constraints.Builder()
                    .setRequiredNetworkType(NetworkType.UNMETERED)
                    .setRequiresBatteryNotLow(true)
                    .build(),
            )
            .addTag(TAG)
            .addTag(AUTO_TAG)
            .build()
        wm.enqueueUniquePeriodicWork(AUTO, ExistingPeriodicWorkPolicy.UPDATE, request)
    }

    /** Stop the run going now (it carries on at the next one). Automatic backup stays as it was. */
    fun stop(context: Context) {
        val wm = WorkManager.getInstance(context)
        wm.cancelUniqueWork(NOW)
        if (store(context).anyAuto()) {
            // Cancelling the running periodic job would end its schedule; it
            // is put back, and its next run comes in six hours.
            wm.cancelUniqueWork(AUTO)
            setAuto(context, true)
        }
    }

    fun watch(context: Context): Flow<List<WorkInfo>> = WorkManager.getInstance(context).getWorkInfosByTagFlow(TAG)

    /** A run going now, and its progress (null before it reports). */
    fun running(infos: List<WorkInfo>): Pair<Boolean, BackupProgress?> {
        val run = infos.firstOrNull { it.state == WorkInfo.State.RUNNING }
        return (run != null) to run?.progress?.let(::progressOf)
    }

    /** "Back up now" is queued, waiting for Wi-Fi. */
    fun waitingForWifi(infos: List<WorkInfo>): Boolean =
        infos.any { it.state == WorkInfo.State.ENQUEUED && it.tags.contains(TAG) && !it.tags.contains(AUTO_TAG) }

    internal const val P_PHASE = "phase"
    internal const val P_DONE = "done"
    internal const val P_TOTAL = "total"
    internal const val P_BYTES = "bytes"

    fun progressData(p: BackupProgress): Data =
        workDataOf(P_PHASE to p.phase, P_DONE to p.done, P_TOTAL to p.total, P_BYTES to p.bytesSent)

    fun progressOf(d: Data): BackupProgress? {
        val phase = d.getString(P_PHASE) ?: return null
        return BackupProgress(phase, d.getInt(P_DONE, 0), d.getInt(P_TOTAL, 0), d.getLong(P_BYTES, 0))
    }
}

class PhoneBackupWorker(context: Context, params: WorkerParameters) : CoroutineWorker(context, params) {
    /** The house this run is for, as the notification names it. */
    @Volatile private var houseName: String? = null

    override suspend fun doWork(): Result {
        val ctx = applicationContext
        val container = (ctx as DomovoiApplication).container
        val store = PhoneBackupJobs.store(ctx)
        val server = container.prefs.serverUrl.value.trim().trimEnd('/')
        if (server.isBlank() || HouseholdLock.roomModeActive) return Result.success()
        // Only a house that proves its pinned key gets a backup, and only the
        // folders and switch this house was set up with.
        val target = withContext(Dispatchers.IO) {
            BackupTargets.resolve(store, container.identity, server) { container.prefs.pinForServer(it)?.fingerprint }
        }
        val auto = tags.contains(PhoneBackupJobs.AUTO_TAG)
        val settings = when (val d = BackupTargets.forRun(target, store::settings, auto, System.currentTimeMillis())) {
            BackupTargets.RunDecision.Nothing -> return Result.success()
            is BackupTargets.RunDecision.Blocked -> {
                store.saveReport(d.house, d.report)
                return Result.success()
            }
            is BackupTargets.RunDecision.Run -> d.settings
        }
        val house = (target as BackupTarget.Ready).house
        houseName = container.prefs.serverLabel()
        // One run at a time, whichever job started it.
        if (!running.tryLock()) return Result.success()
        try {
            val started = System.currentTimeMillis()
            val allowed = ForegroundBudget.allowed(store.foreground(), started)
            val foreground = allowed >= MIN_FOREGROUND_MS && runCatching { setForeground(foregroundInfo(null)) }.isSuccess
            val budget = if (foreground) allowed else ForegroundBudget.PLAIN_RUN_MS
            val source = AndroidBackupSource(ctx)
            var shownAt = 0L
            val engine = BackupEngine(
                house = ApiBackupHouse(container.api, server),
                source = source,
                ledger = store.ledger(house),
                copies = AndroidCopyMaker(ctx.contentResolver, source::uriFor),
                temps = CopyTemps(File(ctx.cacheDir, "heic-jpeg")),
                convertLock = pictureConversionLock,
                onProgress = { p ->
                    val now = SystemClock.elapsedRealtime()
                    if (now - shownAt >= PROGRESS_EVERY_MS || p.done == p.total) {
                        shownAt = now
                        setProgressAsync(PhoneBackupJobs.progressData(p))
                        if (foreground) runCatching { setForegroundAsync(foregroundInfo(p)) }
                    }
                },
            )
            val report = try {
                engine.run(settings.folders, started + budget)
            } finally {
                if (foreground) {
                    store.recordForeground(ForegroundRun(started, System.currentTimeMillis()))
                }
            }
            store.saveReport(house, report)
            val again = report.outcome == Outcome.INTERRUPTED || report.outcome == Outcome.OUT_OF_TIME
            // "Back up now" carries on by itself; the automatic job comes round anyway.
            val auto = tags.contains(PhoneBackupJobs.AUTO_TAG)
            return if (again && !auto && runAttemptCount < MAX_ATTEMPTS) Result.retry() else Result.success()
        } finally {
            running.unlock()
        }
    }

    override suspend fun getForegroundInfo(): ForegroundInfo = foregroundInfo(null)

    private fun foregroundInfo(p: BackupProgress?): ForegroundInfo {
        val manager = applicationContext.getSystemService(NotificationManager::class.java)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O && manager.getNotificationChannel(CHANNEL) == null) {
            manager.createNotificationChannel(NotificationChannel(CHANNEL, "phone backup", NotificationManager.IMPORTANCE_LOW))
        }
        val open = applicationContext.packageManager.getLaunchIntentForPackage(applicationContext.packageName)
            ?.let { PendingIntent.getActivity(applicationContext, 0, it, PendingIntent.FLAG_IMMUTABLE) }
        val percent = if (p == null || p.total <= 0) 0 else (p.done * 100 / p.total)
        val notification = NotificationCompat.Builder(applicationContext, CHANNEL)
            .setSmallIcon(android.R.drawable.stat_sys_upload)
            .setContentTitle(BackupWords.notificationTitle(houseName ?: (applicationContext as DomovoiApplication).container.prefs.serverLabel()))
            .setContentText(p?.let(BackupWords::progressLine) ?: "starting")
            .setProgress(100, percent, p == null)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setContentIntent(open)
            .addAction(0, "stop", WorkManager.getInstance(applicationContext).createCancelPendingIntent(id))
            .build()
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            ForegroundInfo(NOTIFICATION_ID, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC)
        } else {
            ForegroundInfo(NOTIFICATION_ID, notification)
        }
    }

    companion object {
        const val CHANNEL = "phone-backup"
        private const val NOTIFICATION_ID = 0x0D10
        private const val PROGRESS_EVERY_MS = 1000L
        private const val MIN_FOREGROUND_MS = 10L * 60 * 1000
        private const val MAX_ATTEMPTS = 8
        private val running = Mutex()
    }
}
