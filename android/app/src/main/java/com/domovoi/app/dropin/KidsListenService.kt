package com.domovoi.app.dropin

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import android.os.SystemClock
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import com.domovoi.app.DomovoiApplication
import com.domovoi.app.MainActivity
import com.domovoi.app.R
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.launch

/**
 * Holds a kids' room listen-in in the foreground (1.6.0): type microphone
 * (talk-back, and the room's audio keeps coming with the screen off) and
 * media playback (the room plays on the speaker). Its notification is the
 * "listening" one §3.13c asks for: ongoing, on the lock screen too, with
 * the room, a countdown to the end and End. It runs exactly as long as the
 * listen-in ([KidsListenClient]); it never starts one and never restarts
 * itself (START_NOT_STICKY: a killed process means the listen-in is over).
 */
class KidsListenService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    private var watch: Job? = null

    override fun onBind(intent: Intent?): IBinder? = null

    private val client: KidsListenClient?
        get() = (application as? DomovoiApplication)?.container?.kidsListen

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val c = client
        if (intent?.action == ACTION_END) {
            c?.end()
            return START_NOT_STICKY
        }
        val s = c?.state?.value
        if (c == null || s == null || !s.active) {
            stopSelf()
            return START_NOT_STICKY
        }
        createChannel(this)
        // The microphone type only with the permission (Android 14 refuses
        // the service otherwise); the screen asked for it before the unlock.
        val mic = ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED
        val types = when {
            Build.VERSION.SDK_INT >= Build.VERSION_CODES.R && mic ->
                ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE or ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK
            Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q -> ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK
            else -> 0
        }
        val started = runCatching {
            ServiceCompat.startForeground(this, NOTIFICATION_ID, notification(this, s), types)
        }
        if (started.isFailure) {
            // No foreground, no listen-in: a microphone the phone can't show
            // as running is not opened.
            c.end()
            stopSelf()
            return START_NOT_STICKY
        }
        if (watch == null) {
            watch = scope.launch {
                c.state
                    .map { Triple(it.active, it.roomName, it.deadlineMs) }
                    .distinctUntilChanged()
                    .collect { (active, _, _) ->
                        if (!active) {
                            ServiceCompat.stopForeground(this@KidsListenService, ServiceCompat.STOP_FOREGROUND_REMOVE)
                            stopSelf()
                        } else {
                            val nm = getSystemService(NotificationManager::class.java)
                            runCatching { nm?.notify(NOTIFICATION_ID, notification(this@KidsListenService, c.state.value)) }
                        }
                    }
            }
        }
        return START_NOT_STICKY
    }

    override fun onTimeout(startId: Int, fgsType: Int) {
        // Android's limit for a foreground service type ran out: end it.
        client?.end()
        stopSelf()
    }

    override fun onDestroy() {
        watch?.cancel()
        scope.cancel()
        // Whatever stops the service stops the listening.
        client?.end()
        super.onDestroy()
    }

    companion object {
        const val CHANNEL = "kids_listen"
        const val NOTIFICATION_ID = 4_201
        const val ACTION_END = "com.domovoi.app.kidslisten.END"

        fun start(context: Context) {
            ContextCompat.startForegroundService(context, Intent(context, KidsListenService::class.java))
        }

        fun createChannel(context: Context) {
            val nm = context.getSystemService(NotificationManager::class.java) ?: return
            nm.createNotificationChannel(
                NotificationChannel(CHANNEL, "Listening in", NotificationManager.IMPORTANCE_LOW).apply {
                    description = "Shown for as long as this phone listens in on a kids' room"
                    lockscreenVisibility = Notification.VISIBILITY_PUBLIC
                    setShowBadge(false)
                },
            )
        }

        fun notification(context: Context, s: ListenState): Notification {
            val open = PendingIntent.getActivity(
                context, 0,
                Intent(context, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP),
                PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
            )
            val end = PendingIntent.getService(
                context, 1, Intent(context, KidsListenService::class.java).setAction(ACTION_END),
                PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
            )
            val room = s.roomName ?: "a kids' room"
            val b = NotificationCompat.Builder(context, CHANNEL)
                .setSmallIcon(R.drawable.ic_stat_room)
                .setContentTitle(KidsListenWords.listeningTo(room))
                .setContentText(if (s.phase == ListenPhase.LIVE) "Open the app to renew or end." else "Connecting…")
                .setOngoing(true)
                .setOnlyAlertOnce(true)
                .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
                .setCategory(NotificationCompat.CATEGORY_CALL)
                .setForegroundServiceBehavior(NotificationCompat.FOREGROUND_SERVICE_IMMEDIATE)
                .setContentIntent(open)
                .addAction(0, "End", end)
            // The time left counts down in the notification itself.
            s.msLeft(SystemClock.elapsedRealtime())?.let { left ->
                b.setUsesChronometer(true).setChronometerCountDown(true).setWhen(System.currentTimeMillis() + left).setShowWhen(true)
            }
            return b.build()
        }
    }
}
