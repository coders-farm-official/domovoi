package com.domovoi.app.ui.screens.chat

import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.ui.platform.LocalContext
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import com.domovoi.app.away.AwayClient
import com.domovoi.app.away.AwayNetworkEdge
import com.domovoi.app.away.AwayPendingState
import com.domovoi.app.away.AwayRecheck
import com.domovoi.app.away.AwaySession
import com.domovoi.app.away.AwayTrigger
import kotlinx.coroutines.launch

/**
 * What the open conversation can tell, and do, for the foreground re-check
 * (away/AwayRecheck.kt decides). The conversation sets these while it is on
 * screen; with none open they say "nothing waits".
 */
internal class AwayRecheckHooks {
    @Volatile var pendingSend: () -> Boolean = { false }
    @Volatile var lostReply: () -> Boolean = { false }

    /** The conversation's own failure line (a history that couldn't be read, say). */
    @Volatile var line: () -> Boolean = { false }

    /** The outbox tries the waiting message again now (same client id). */
    @Volatile var retrySend: () -> Unit = {}

    /** Ask for the reply (stream, or history): never sends the message again. */
    @Volatile var askReply: () -> Unit = {}
}

/**
 * Foreground-only triggers of the re-check: the app resuming, and the
 * network coming back (a [ConnectivityManager.NetworkCallback] registered
 * from ON_START and let go at ON_STOP, so nothing here runs, or keeps Tor
 * running, in the background). [failureShown] says whether the screen shows
 * a failure / off / not-answering line now. Needs no permission beyond
 * ACCESS_NETWORK_STATE, which the manifest already has.
 */
@Composable
internal fun AwayRecheckEffect(
    session: AwaySession,
    hooks: AwayRecheckHooks,
    enabled: Boolean,
    failureShown: () -> Boolean,
) {
    val context = LocalContext.current
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    val scope = rememberCoroutineScope()
    val recheck = androidx.compose.runtime.remember { AwayRecheck(log = { android.util.Log.i(AwayClient.TAG, it) }) }
    val failure = rememberUpdatedState(failureShown)
    val on = rememberUpdatedState(enabled)
    DisposableEffect(lifecycle, session) {
        fun fire(trigger: AwayTrigger) {
            if (!on.value || !session.inUse) return
            val state = AwayPendingState(
                pendingSend = hooks.pendingSend(),
                lostReply = hooks.lostReply() && !session.client.replyHeld,
                failureLine = failure.value() || hooks.line(),
            )
            val plan = recheck.plan(trigger, session.activeHouse(), state)
            if (plan.retrySend) hooks.retrySend()
            if (plan.askReply) hooks.askReply()
            if (plan.listRead) scope.launch { session.lightCheck() }
        }

        val edge = AwayNetworkEdge()
        val callback = object : ConnectivityManager.NetworkCallback() {
            override fun onAvailable(network: Network) {
                if (edge.onAvailable()) scope.launch { fire(AwayTrigger.Network) }
            }
        }
        var registered = false
        var opened = false

        fun register() {
            if (registered) return
            registered = runCatching {
                context.getSystemService(Context.CONNECTIVITY_SERVICE).let { it as ConnectivityManager }
                    .registerDefaultNetworkCallback(callback)
            }.isSuccess
        }

        fun unregister() {
            if (!registered) return
            registered = false
            runCatching { (context.getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager).unregisterNetworkCallback(callback) }
        }

        val obs = LifecycleEventObserver { _, e ->
            when (e) {
                Lifecycle.Event.ON_START -> register()
                Lifecycle.Event.ON_RESUME -> {
                    // The first one after the screen appears is its opening
                    // (its own reads are the check); later ones are resumes.
                    val t = if (opened) AwayTrigger.Resume else AwayTrigger.Open
                    opened = true
                    fire(t)
                }
                Lifecycle.Event.ON_STOP -> unregister()
                else -> Unit
            }
        }
        lifecycle.addObserver(obs)
        onDispose {
            lifecycle.removeObserver(obs)
            unregister()
        }
    }
}
