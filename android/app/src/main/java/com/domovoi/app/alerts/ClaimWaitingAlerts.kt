package com.domovoi.app.alerts

import android.annotation.SuppressLint
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.util.Log
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import com.domovoi.app.MainActivity
import com.domovoi.app.R
import com.domovoi.app.data.Prefs
import com.domovoi.app.data.ServerCredentials
import com.domovoi.app.net.ADMIN_WAITING_NOTICE
import com.domovoi.app.net.AdminSession
import com.domovoi.app.net.ApiClient
import com.domovoi.app.net.CLAIM_REQUEST_EVENT
import com.domovoi.app.net.CLAIM_WAITING_PATH
import com.domovoi.app.net.CLAIM_WAITING_REREAD_MS
import com.domovoi.app.net.ClaimAsker
import com.domovoi.app.net.ClaimNoticeSink
import com.domovoi.app.net.ClaimWaitingEngine
import com.domovoi.app.net.DEVICE_ID_HEADER
import com.domovoi.app.net.Discovery
import com.domovoi.app.net.DomovoiJson
import com.domovoi.app.net.HouseholdLock
import com.domovoi.app.net.StateBus
import com.domovoi.app.net.WaitingState
import com.domovoi.app.net.adminWaiting
import com.domovoi.app.net.isAdminPhone
import com.domovoi.app.net.isSharedScreen
import com.domovoi.app.net.sameServer
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull

/** The route the "someone is waiting" notification's tap and the hint's
 *  "sign in" ask the shell for: the admin sign-in, then the approvals. */
const val CLAIM_APPROVALS_ROUTE = "claim-approvals"

/**
 * Someone waiting for an admin's yes (claim approval, 1.5.1;
 * net/ClaimWaiting.kt), process-wide like the container guard: created in
 * AppContainer, started by DomovoiApplication (never in room mode).
 *
 *  * Reads `GET /api/claim-requests/waiting` for the active server at
 *    start, on every `claim_request` frame on the state socket, on every
 *    false -> true of the socket, on a server switch, a new household token
 *    and a change of admin state, on coming back to the app, and about once
 *    a minute while some wait and the app is on screen.
 *  * The background sync's tick (TimerSyncReceiver) reads it too, and
 *    reads this phone's own waiting ask (the asker's loop reads only on
 *    screen).
 *  * [state] feeds the hint beside the approval cards; the admin phone's
 *    notification is [ClaimWaitingNotifier].
 */
class ClaimWaitingAlerts(
    context: Context,
    private val api: ApiClient,
    private val bus: StateBus,
    private val prefs: Prefs,
    private val admin: AdminSession,
    private val asker: () -> ClaimAsker,
    /** The app is on screen (MainActivity's start and stop). */
    private val onScreen: () -> Boolean,
) {
    private val ctx = context.applicationContext
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val notifier = ClaimWaitingNotifier(ctx)

    private fun shared(server: String): Boolean =
        isSharedScreen(ServerCredentials.sharedAnswerFor(prefs.sharedScreens.value, server), prefs.isPaired())

    val engine = ClaimWaitingEngine(
        read = { server ->
            if (!prefs.isPaired()) return@ClaimWaitingEngine null
            val onlyTo = prefs.serverUrl.value
            if (!sameServer(onlyTo, server)) return@ClaimWaitingEngine null
            // The device id, so this phone's own asks don't count.
            val text = api.raw(
                "GET", CLAIM_WAITING_PATH, trackPairing = false,
                headers = mapOf(DEVICE_ID_HEADER to prefs.deviceIdFor(server)), onlyTo = onlyTo,
            )
            adminWaiting(runCatching { DomovoiJson.parseToJsonElement(text) }.getOrNull())
        },
        book = prefs,
        sink = notifier,
        adminPhone = { server ->
            isAdminPhone(
                signedInHere = prefs.adminPhoneAt(server),
                grantHeld = prefs.grantHeldFor(server),
                shared = shared(server),
                roomMode = HouseholdLock.roomModeActive,
            )
        },
        serverUrl = { prefs.serverUrl.value },
    )

    val state: StateFlow<WaitingState?> get() = engine.state

    private val requests = Channel<Unit>(Channel.CONFLATED)
    private var started = false

    @Synchronized
    fun start() {
        if (started) return
        started = true
        scope.launch {
            while (true) {
                requests.receive()
                safely { engine.refresh() }
            }
        }
        scope.launch {
            bus.events.collect { ev ->
                if (ev.type == CLAIM_REQUEST_EVENT && sameServer(ev.server, prefs.serverUrl.value)) refresh()
            }
        }
        scope.launch {
            var was = bus.connected.value
            bus.connected.collect { now ->
                if (now && !was) refresh()
                was = now
            }
        }
        scope.launch {
            var last = prefs.serverUrl.value
            prefs.serverUrl.collect { url ->
                if (url != last) {
                    last = url
                    engine.serverChanged()
                    refresh()
                }
            }
        }
        scope.launch {
            var last = prefs.deviceToken.value
            prefs.deviceToken.collect { token ->
                if (token != last) {
                    last = token
                    refresh()
                }
            }
        }
        // Signed in or out (or the hour lapsed): the hint and whether this
        // is an admin phone may have changed.
        scope.launch {
            var last: AdminSession.State? = null
            admin.state.collect { s ->
                if (last != null && s != last) refresh()
                last = s
            }
        }
        // An ask can run out with no frame: while some wait, about once a
        // minute while the app is on screen (off it, the tick reads).
        scope.launch {
            while (true) {
                delay(CLAIM_WAITING_REREAD_MS)
                if (onScreen() && engine.someWait()) refresh()
            }
        }
        refresh()
    }

    /** Re-read soon; asks made while one runs fold into one more. */
    fun refresh() {
        requests.trySend(Unit)
    }

    fun onAppResumed() {
        refresh()
        scope.launch { safely { asker().pollIfWaiting() } }
    }

    /**
     * The background sync's tick: on Wi-Fi or Ethernet only (the reads
     * carry the household token), within the tick's budget. Reads the count
     * on an admin phone whose notifications are on, and this phone's own
     * waiting ask. Never throws.
     */
    suspend fun onBackgroundTick(): String {
        val server = prefs.serverUrl.value.takeIf { it.isNotBlank() } ?: return "no server"
        if (!runCatching { Discovery.onLan(ctx) }.getOrDefault(false)) return "off lan"
        return withTimeoutOrNull(SYNC_BUDGET_MS) {
            safely { asker().pollIfWaiting() }
            val adminPhone = isAdminPhone(
                prefs.adminPhoneAt(server), prefs.grantHeldFor(server), shared(server), HouseholdLock.roomModeActive,
            )
            when {
                !adminPhone -> "not an admin phone"
                !notifier.canPost() -> "notifications off"
                else -> if (engine.refresh()) "checked" else "unreachable"
            }
        } ?: "timed out"
    }

    private suspend fun safely(block: suspend () -> Unit) {
        try {
            block()
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Log.w(TAG, "claim waiting read failed: ${e.message}")
        }
    }

    private companion object {
        const val TAG = "ClaimWaiting"
    }
}

/**
 * The admin phone's notification: its own `claim_waiting` channel, one
 * notification per server (tag `claim_waiting:<serverKey>`), posted once per
 * `latest_at` and withdrawn when nothing waits. One neutral line, no name,
 * code or device, so the lock screen shows it as it is. Tapping it opens
 * the app on the admin sign-in, then the approvals.
 */
class ClaimWaitingNotifier(context: Context) : ClaimNoticeSink {
    private val ctx = context.applicationContext

    companion object {
        const val CHANNEL_ID = "claim_waiting"
        const val CHANNEL_NAME = "Waiting for an admin"
        const val CHANNEL_DESCRIPTION = "Someone is waiting for an admin to say yes"
        const val ACTION_OPEN = "com.domovoi.app.action.OPEN_CLAIM_APPROVALS"
        private const val ID = 1
        private const val TAG = "ClaimWaitingNotifier"

        fun tag(server: String): String = "claim_waiting:${serverKey(server)}"

        /** Called from DomovoiApplication.onCreate beside the other channels. */
        fun createChannel(context: Context) {
            val nm = context.getSystemService(NotificationManager::class.java) ?: return
            val channel = NotificationChannel(CHANNEL_ID, CHANNEL_NAME, NotificationManager.IMPORTANCE_DEFAULT).apply {
                description = CHANNEL_DESCRIPTION
                lockscreenVisibility = Notification.VISIBILITY_PUBLIC
            }
            nm.createNotificationChannel(channel)
        }
    }

    override fun canPost(): Boolean {
        val compat = NotificationManagerCompat.from(ctx)
        if (!compat.areNotificationsEnabled()) return false
        val channel = ctx.getSystemService(NotificationManager::class.java)?.getNotificationChannel(CHANNEL_ID)
        return channel == null || channel.importance != NotificationManager.IMPORTANCE_NONE
    }

    private fun openIntent(): PendingIntent = PendingIntent.getActivity(
        ctx,
        0,
        Intent(ctx, MainActivity::class.java)
            .setAction(ACTION_OPEN)
            .putExtra(EXTRA_ROUTE, CLAIM_APPROVALS_ROUTE)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP),
        PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
    )

    @SuppressLint("MissingPermission") // canPost() is checked first; a revoke in between is caught
    override fun post(server: String) {
        if (!canPost()) return
        val n = NotificationCompat.Builder(ctx, CHANNEL_ID)
            // The app's one status-bar glyph (the timers' bell); no new artwork.
            .setSmallIcon(R.drawable.ic_stat_timer)
            .setContentTitle(ADMIN_WAITING_NOTICE)
            .setCategory(NotificationCompat.CATEGORY_REMINDER)
            .setPriority(NotificationCompat.PRIORITY_DEFAULT)
            .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
            .setOnlyAlertOnce(true)
            .setAutoCancel(true)
            .setContentIntent(openIntent())
            .build()
        try {
            NotificationManagerCompat.from(ctx).notify(tag(server), ID, n)
        } catch (e: SecurityException) {
            Log.i(TAG, "not posted: ${e.message}")
        }
    }

    override fun withdraw(server: String) {
        try {
            NotificationManagerCompat.from(ctx).cancel(tag(server), ID)
        } catch (e: RuntimeException) {
            Log.i(TAG, "not withdrawn: ${e.message}")
        }
    }
}
