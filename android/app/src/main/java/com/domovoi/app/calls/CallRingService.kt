package com.domovoi.app.calls

import android.app.NotificationManager
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import android.util.Log
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import com.domovoi.app.DomovoiApplication
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.launch

/**
 * "Ring this phone at home" (1.6.0 calls): the foreground service that keeps
 * the phone's ringing line to the house while the person has turned it on,
 * with its permanent notification saying so. Opt-in, never started for a
 * room phone, stopped when the setting goes off.
 *
 * Type `specialUse` (android/play/DECLARATIONS.md, "Calls"): none of the
 * other types fits a line that waits for a room to ring a person. A call
 * that is on is [CallLiveService]'s, with its own notification.
 *
 * It is not stopped when the phone leaves the home network, although there is
 * then nothing for the home line to hear: Android 12 and later don't let an
 * app in the background start a foreground service again, and neither a
 * network callback nor WorkManager is an exemption
 * (developer.android.com, "Restrictions on starting a foreground service from
 * the background"). Stopped away, the phone would not ring at home until the
 * app was opened. The exemptions that could apply (battery optimisation
 * turned off for the app, exact alarms used as a poll) are not ones to rely
 * on or ask for without the owner's say.
 */
class CallRingService : Service() {
    private var scope: CoroutineScope? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val calls = (application as DomovoiApplication).container.calls
        if (intent?.action == ACTION_STOP) {
            stopSelf()
            return START_NOT_STICKY
        }
        // Nothing to listen for (the same test as ensureRunning): no links.
        if (!calls.serviceNeeded()) {
            if (intent == null) {
                // A system sticky restart: nothing was promised, so no
                // notification at all.
                stopSelf()
            } else {
                // Started through startForegroundService: Android requires
                // startForeground within seconds or it throws. Show the
                // minimal notification, then take it down and stop.
                goForeground(ListenerNotice("Getting ready for calls", CallsText.CONNECTING))
                ServiceCompat.stopForeground(this, ServiceCompat.STOP_FOREGROUND_REMOVE)
                stopSelf()
            }
            return START_NOT_STICKY
        }
        if (!goForeground(notice(calls))) {
            stopSelf()
            return START_NOT_STICKY
        }
        calls.startLine()
        // "Ring this phone when I'm away" (C2b): only while away calling can
        // show at all (not in this build: DirectCallMedia).
        calls.startAwayLink()
        if (scope == null) {
            val s = CoroutineScope(SupervisorJob() + Dispatchers.Main)
            scope = s
            s.launch {
                combine(calls.status, calls.listening, calls.ringWhenAway, calls.awayHouse) { _, _, _, _ -> notice(calls) }
                    .distinctUntilChanged()
                    .collect { update(it) }
            }
        }
        return START_STICKY
    }

    private fun notice(calls: CallsController): ListenerNotice =
        listenerNotice(calls.listening.value, calls.ringWhenAway.value, calls.awayHouse.value, calls.status.value)

    private fun goForeground(notice: ListenerNotice): Boolean {
        val n = CallNotifier.listening(this, notice)
        val special = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE
        } else {
            0
        }
        return try {
            ServiceCompat.startForeground(this, CallNotifier.LISTENING_ID, n, special)
            true
        } catch (e: Exception) {
            Log.w(TAG, "couldn't start in the foreground: ${e.javaClass.simpleName}")
            false
        }
    }

    private fun update(notice: ListenerNotice) {
        val nm = getSystemService(NotificationManager::class.java) ?: return
        runCatching { nm.notify(CallNotifier.LISTENING_ID, CallNotifier.listening(this, notice)) }
    }

    override fun onDestroy() {
        scope?.cancel()
        scope = null
        (application as DomovoiApplication).container.calls.serviceDestroyed()
        (application as DomovoiApplication).container.calls.stopAwayLink()
        super.onDestroy()
    }

    companion object {
        private const val TAG = "CallRingService"
        const val ACTION_STOP = "com.domovoi.app.calls.STOP"

        fun start(context: Context) {
            runCatching {
                ContextCompat.startForegroundService(context, Intent(context, CallRingService::class.java))
            }.onFailure { Log.i(TAG, "not started: ${it.javaClass.simpleName}") }
        }

        fun stop(context: Context) {
            runCatching { context.stopService(Intent(context, CallRingService::class.java)) }
        }
    }
}
