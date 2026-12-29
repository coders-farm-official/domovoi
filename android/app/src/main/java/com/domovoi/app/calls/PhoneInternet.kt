package com.domovoi.app.calls

import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.State
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.ui.platform.LocalContext

private fun NetworkCapabilities?.works(): Boolean =
    this != null && internetWorks(
        hasInternet = hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET),
        validated = hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED),
    )

/** Whether the phone's current network has working internet
 *  (`NET_CAPABILITY_VALIDATED`), kept up to date while this is on screen: the
 *  Call buttons go and come back with it. */
@Composable
internal fun rememberInternetWorks(): State<Boolean> {
    val context = LocalContext.current
    val cm = remember(context) { context.getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager }
    val tracker = remember(cm) { InternetTracker() }
    val state = remember(cm) {
        mutableStateOf(cm?.let { runCatching { it.getNetworkCapabilities(it.activeNetwork).works() }.getOrDefault(true) } ?: true)
    }
    DisposableEffect(cm) {
        val callback = object : ConnectivityManager.NetworkCallback() {
            override fun onCapabilitiesChanged(network: Network, caps: NetworkCapabilities) {
                tracker.onCapabilities(network, caps.works())
                state.value = tracker.works
            }

            override fun onLost(network: Network) {
                tracker.onLost(network)
                state.value = tracker.works
            }
        }
        val registered = cm != null && runCatching { cm.registerDefaultNetworkCallback(callback) }.isSuccess
        onDispose { if (registered) runCatching { cm?.unregisterNetworkCallback(callback) } }
    }
    return state
}
