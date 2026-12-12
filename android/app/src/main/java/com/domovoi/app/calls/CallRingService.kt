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
import com.domovoi.app.dropin.DropinCallClient
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.launch

/**
 * "Ring this phone at home" (1.6.0 calls): the foreground service that keeps
 * the phone's ringing line to the house while the person has turned it on,
 * with its permanent notification saying so. Opt-in, never started for a
 * room phone, stopped when the setting goes off.
 *
 * Type `specialUse` (android/play/DECLARATIONS.md, "Calls"): none of the
 * other types fits a line that waits for a room to ring a person. While a
 * call is live (started from the app on screen: the person pressed Answer
 * or, away, Call) it is a `microphone` service too, so the call keeps its microphone when
 * the person leaves the app.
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
                goForeground(CallsText.CONNECTING, inCall = false)
                ServiceCompat.stopForeground(this, ServiceCompat.STOP_FOREGROUND_REMOVE)
                stopSelf()
            }
            return START_NOT_STICKY
        }
        if (!goForeground(calls.status.value ?: CallsText.CONNECTING, inCall = inCall(calls))) {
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
                combine(calls.status, calls.callLive) { line, live -> line to live }.collect { (line, live) ->
                    if (live != wasInCall) goForeground(line ?: CallsText.CONNECTING, live)
                    else update(line ?: CallsText.CONNECTING)
                }
            }
        }
        return START_STICKY
    }

    private var wasInCall = false

    private fun inCall(calls: CallsController): Boolean = calls.away.busy || calls.audio.state.value.let {
        it is DropinCallClient.CallState.Connecting || it is DropinCallClient.CallState.Live
    }

    private fun goForeground(line: String, inCall: Boolean): Boolean {
        val n = CallNotifier.listening(this, line, away = (application as DomovoiApplication).container.calls.ringWhenAway.value, inCall = inCall)
        val special = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE
        } else {
            0
        }
        val mic = if (inCall && Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE else 0
        return try {
            ServiceCompat.startForeground(this, CallNotifier.LISTENING_ID, n, special or mic)
            wasInCall = inCall
            true
        } catch (e: Exception) {
            // The microphone type from the background is refused: keep the
            // line, without it (the call screen is what holds the mic then).
            if (mic != 0) {
                runCatching { ServiceCompat.startForeground(this, CallNotifier.LISTENING_ID, n, special) }.isSuccess
            } else {
                Log.w(TAG, "couldn't start in the foreground: ${e.javaClass.simpleName}")
                false
            }
        }
    }

    private fun update(line: String) {
        val nm = getSystemService(NotificationManager::class.java) ?: return
        runCatching { nm.notify(CallNotifier.LISTENING_ID, CallNotifier.listening(this, line, away = (application as DomovoiApplication).container.calls.ringWhenAway.value, inCall = wasInCall)) }
    }

    override fun onDestroy() {
        scope?.cancel()
        scope = null
        (application as DomovoiApplication).container.calls.stopLine()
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
