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

/**
 * Whether "Start fresh on this phone" is offered (core-0190/0191): only when
 * the house's `device_key_pending.via` lists `new_id`; with no
 * `device_key_pending` at all (a house older than claim approval) for a
 * lost key ([lost]), as before. Never because a key is merely pending.
 */
fun startFreshOffered(lost: Boolean, pending: com.domovoi.app.net.KeyPending?): Boolean =
    if (pending != null) "new_id" in pending.via else lost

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
        // Starting over stays the person's own choice: for a lost key the
        // house says can be started over (`via` has `new_id`), or, from a
        // house older than claim approval, a lost key at all.
        if (startFreshOffered(lost, pending)) OutlinedButton(enabled = !busy, onClick = { ask = true }) { Text(START_FRESH_LABEL) }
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

/** The unsaved-key notice's words (Settings → Phones & browsers). */
const val DEVICE_KEY_UNSAVED =
    "This phone can't save its key right now. It keeps it until the app closes; try again before then."
const val DEVICE_KEY_UNSAVED_RETRY = "Try again"
const val DEVICE_KEY_SAVED = "Saved."
const val DEVICE_KEY_STILL_UNSAVED = "Still can't save it. Try again in a moment."

/** The vault will never open (DeviceKeyUnsavedNotice): what replacing it costs. */
const val DEVICE_KEY_REPLACE_TITLE = "Replace this phone's saved keys?"
const val DEVICE_KEY_REPLACE_BODY =
    "This phone's saved keys can't be read, and trying again won't change that. Saving now replaces them: " +
        "the keys saved for your other houses are lost, and those houses will ask to confirm this phone again."
const val DEVICE_KEY_REPLACE_CONFIRM = "Replace and save"
const val DEVICE_KEY_REPLACE_CANCEL = "Cancel"
const val DEVICE_KEY_REPLACE_FAILED = "Couldn't save it. Try again later."

/** What "Try again" does next ([retrySaved]: the retry's answer, [stuck]:
 *  the vault will never open): done, ask before replacing, or say so. */
internal enum class UnsavedRetryStep { Saved, AskToReplace, StillUnsaved }

internal fun unsavedRetryStep(retrySaved: Boolean, stuck: Boolean): UnsavedRetryStep = when {
    retrySaved -> UnsavedRetryStep.Saved
    stuck -> UnsavedRetryStep.AskToReplace
    else -> UnsavedRetryStep.StillUnsaved
}

/**
 * A device key held in memory that couldn't be saved (the key vault can't
 * be read yet, or the write failed; data/HeldDeviceKeys.kt): said plainly,
 * with a retry, instead of nothing. The key stays in memory meanwhile.
 */
@Composable
internal fun DeviceKeyUnsavedNotice() {
    val app = LocalApp.current
    val toast = LocalToast.current
    val unsaved by app.prefs.deviceKeysUnsaved.collectAsState()
    if (!unsaved) return
    var busy by remember { mutableStateOf(false) }
    var askReplace by remember { mutableStateOf(false) }
    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
        Text(DEVICE_KEY_UNSAVED, style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.err)
        OutlinedButton(enabled = !busy, onClick = {
            busy = true
            app.scope.launch {
                val step = kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) {
                    val ok = app.prefs.retrySaveDeviceKeys()
                    unsavedRetryStep(ok, app.prefs.deviceKeyVaultStuck())
                }
                busy = false
                when (step) {
                    UnsavedRetryStep.Saved -> toast(DEVICE_KEY_SAVED)
                    UnsavedRetryStep.AskToReplace -> askReplace = true
                    UnsavedRetryStep.StillUnsaved -> toast(DEVICE_KEY_STILL_UNSAVED)
                }
            }
        }) { Text(DEVICE_KEY_UNSAVED_RETRY) }
    }
    if (askReplace) {
        // A vault that will never open: replaced only after a plain yes,
        // with only the keys this phone holds now.
        ConfirmDialog(
            title = DEVICE_KEY_REPLACE_TITLE,
            body = DEVICE_KEY_REPLACE_BODY,
            confirmLabel = DEVICE_KEY_REPLACE_CONFIRM,
            dismissLabel = DEVICE_KEY_REPLACE_CANCEL,
            destructive = true,
            onConfirm = {
                askReplace = false
                busy = true
                app.scope.launch {
                    val ok = kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) { app.prefs.overwriteDeviceKeyVault() }
                    busy = false
                    toast(if (ok) DEVICE_KEY_SAVED else DEVICE_KEY_REPLACE_FAILED)
                }
            },
            onDismiss = { askReplace = false },
        )
    }
}
