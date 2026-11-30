package com.domovoi.app.ui.screens.settings

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.unit.dp
import com.domovoi.app.LocalApp
import com.domovoi.app.LocalToast
import com.domovoi.app.data.ServerCredentials
import com.domovoi.app.net.RECONNECT_NEEDED
import com.domovoi.app.net.failureText
import com.domovoi.app.net.startFreshOnThisPhone
import com.domovoi.app.ui.components.ConfirmDialog
import com.domovoi.app.ui.theme.Domovoi
import kotlinx.coroutines.launch

/** The button that starts this phone over at the active server (core-0131;
 *  the iPhone's words are the same). */
const val START_FRESH_LABEL = "Start fresh on this phone"

/** Its warning, and the warning's two answers. */
const val START_FRESH_WARNING = "Private chats on this phone will be out of reach. Start fresh?"
const val START_FRESH_CONFIRM = "Start fresh"
const val START_FRESH_CANCEL = "Cancel"

/**
 * While the active server answers this phone's registration with
 * `device_key_ok: false` (net/DeviceRegistry.kt): the phone keeps its id
 * and key and says it needs an admin to reconnect it to its chats; the one
 * way out on the phone itself is "Start fresh on this phone", after a
 * warning that its private chats there will be out of reach. Nothing shows
 * otherwise. Shown in Settings → Phones & browsers (This device) and on
 * People's "this phone".
 */
@Composable
internal fun ReconnectNeededNotice() {
    val app = LocalApp.current
    val toast = LocalToast.current
    val server by app.prefs.serverUrl.collectAsState()
    val needed by app.prefs.reconnectNeeded.collectAsState()
    val pendings by app.prefs.keyPending.collectAsState()
    // Claim approval (1.5.0): the house says how this phone gets a key
    // under the same id (`device_key_pending`): the right ask in place of
    // the plain note, the admin's words where nobody else can say yes.
    val pending = pendings[ServerCredentials.normalize(server)]
    val lost = ServerCredentials.isTrusted(needed, server)
    if (!lost && pending == null) return
    var ask by remember { mutableStateOf(false) }
    var busy by remember { mutableStateOf(false) }
    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
        if (pending != null) {
            com.domovoi.app.ui.screens.people.KeyPendingNotice(pending)
        } else {
            Text(RECONNECT_NEEDED, style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.err)
        }
        // Starting over stays the person's own choice, for a lost key only.
        if (lost) OutlinedButton(enabled = !busy, onClick = { ask = true }) { Text(START_FRESH_LABEL) }
    }
    if (ask) {
        ConfirmDialog(
            title = START_FRESH_LABEL,
            body = START_FRESH_WARNING,
            confirmLabel = START_FRESH_CONFIRM,
            dismissLabel = START_FRESH_CANCEL,
            destructive = true,
            onConfirm = {
                busy = true
                // The same full blocking refresh as a claim (a new device id
                // is a new identity: screens rebuilt, the player's server
                // media dropped), in the app's scope: this screen is rebuilt
                // behind it.
                val name = app.prefs.deviceOwnerFor(server)?.name.orEmpty()
                app.scope.launch {
                    runCatching { app.refreshForPerson(name) { startFreshOnThisPhone(app) } }
                        .onSuccess { toast("this phone started fresh") }
                        .onFailure { toast(failureText("start fresh", it)) }
                    busy = false
                }
            },
            onDismiss = { ask = false },
        )
    }
}
