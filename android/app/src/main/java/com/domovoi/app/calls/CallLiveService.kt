package com.domovoi.app.calls

import android.Manifest
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import android.util.Log
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import com.domovoi.app.DomovoiApplication
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.launch

/**
 * Holds a call that is on (a drop-in, an answered ring, a call from away) in
 * the foreground, so its microphone and audio go on when the person leaves
 * the app or locks the phone: type microphone and media playback. Its
 * notification is the only one a call needs, with Hang up. It runs exactly
 * as long as the call; it never starts one and never restarts itself.
 */
class CallLiveService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    private var watch: Job? = null
    private var done = false
    private var lastStartId = 0

    override fun onBind(intent: Intent?): IBinder? = null

    private val calls: CallsController?
        get() = (application as? DomovoiApplication)?.container?.calls

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val c = calls
        lastStartId = startId
        if (intent?.action == ACTION_HANG_UP) {
            c?.hangUp()
            return START_NOT_STICKY
        }
        val title = c?.liveTitle()
        if (intent?.action == ACTION_REPOST) {
            if (watch == null || title == null) {
                if (watch == null) stopSelf(startId)
            } else {
                val nm = getSystemService(NotificationManager::class.java)
                runCatching { nm?.notify(NOTIFICATION_ID, notification(title)) }
            }
            return START_NOT_STICKY
        }
        // A real start (not a late re-post) owes its own end.
        done = false
        // Android wants the foreground within seconds of the start, even
        // for a call that ended meanwhile.
        val mic = ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED
        val types = when {
            Build.VERSION.SDK_INT >= Build.VERSION_CODES.R && mic ->
                ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE or ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK
            Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q -> ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK
            else -> 0
        }
        val n = notification(title ?: "Domovoi call")
        var started = runCatching { ServiceCompat.startForeground(this, NOTIFICATION_ID, n, types) }
        if (started.isFailure && Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            // Android refuses the microphone type to an app no longer on
            // screen. A service started this way must still reach the
            // foreground or Android ends the app.
            started = runCatching {
                ServiceCompat.startForeground(this, NOTIFICATION_ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK)
            }
        }
        if (c == null || title == null || started.isFailure) {
            // Refused: the call stays on while the app is on screen.
            started.exceptionOrNull()?.let { Log.w(TAG, "couldn't hold the call: ${it.javaClass.simpleName}") }
            finish()
            return START_NOT_STICKY
        }
        c.shadeHeld = true
        if (watch == null) {
            watch = scope.launch {
                combine(c.audio.state, c.away.state) { _, _ -> c.liveTitle() }
                    .distinctUntilChanged()
                    .collect { now ->
                        if (now == null) {
                            finish()
                        } else {
                            val nm = getSystemService(NotificationManager::class.java)
                            runCatching { nm?.notify(NOTIFICATION_ID, notification(now)) }
                        }
                    }
            }
        }
        return START_NOT_STICKY
    }

    private fun finish() {
        done = true
        calls?.shadeHeld = false
        watch?.cancel()
        watch = null
        ServiceCompat.stopForeground(this, ServiceCompat.STOP_FOREGROUND_REMOVE)
        // Only up to the last start seen: one still on its way (the next
        // call) is not torn down before it reaches the foreground.
        stopSelf(lastStartId)
    }

    private fun notification(title: String) = CallNotifier.inCall(
        this, title, own(ACTION_HANG_UP), own(ACTION_REPOST),
    )

    private fun own(action: String): PendingIntent = PendingIntent.getService(
        this, 0, Intent(this, CallLiveService::class.java).setAction(action),
        PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
    )

    override fun onTimeout(startId: Int, fgsType: Int) {
        // Android's limit for a foreground service type ran out: end it.
        calls?.hangUp()
        finish()
    }

    override fun onDestroy() {
        watch?.cancel()
        scope.cancel()
        // Stopped by something other than the call ending: no call goes on
        // unseen.
        if (!done) {
            calls?.shadeHeld = false
            if (calls?.liveTitle() != null) calls?.hangUp()
        }
        super.onDestroy()
    }

    companion object {
        private const val TAG = "CallLiveService"
        const val NOTIFICATION_ID = 6_372
        const val ACTION_HANG_UP = "com.domovoi.app.calls.HANG_UP"
        private const val ACTION_REPOST = "com.domovoi.app.calls.REPOST"

        fun start(context: Context) {
            runCatching {
                ContextCompat.startForegroundService(context, Intent(context, CallLiveService::class.java))
            }.onFailure { Log.i(TAG, "not started: ${it.javaClass.simpleName}") }
        }
    }
}
