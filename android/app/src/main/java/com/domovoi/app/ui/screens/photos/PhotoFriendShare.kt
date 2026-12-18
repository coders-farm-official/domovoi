package com.domovoi.app.ui.screens.photos

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Checkbox
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.unit.dp
import com.domovoi.app.LocalApp
import com.domovoi.app.LocalToast
import com.domovoi.app.friendhouses.FhPhotoPreview
import com.domovoi.app.friendhouses.FhShareAvailable
import com.domovoi.app.friendhouses.FhShareWords
import com.domovoi.app.friendhouses.fhReadyFriends
import com.domovoi.app.net.failureText
import com.domovoi.app.net.rememberApi
import com.domovoi.app.ui.components.ConfirmDialog
import com.domovoi.app.ui.components.Pill
import com.domovoi.app.ui.components.Tone
import com.domovoi.app.ui.theme.Domovoi
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch

// ---------------------------------------------------------------------------
// Photos and friend houses (1.6.0, P2), the web's friend_shares.jsx at
// phone width: "Send to a friend" (only where GET /api/friend-houses/shares/
// available says this person may share, never on a photo that came from a
// friend house), the received mark ("From <friend>") and "Make my own
// copy", asked first. Who may do what is the server's call; the phone
// shows a control only where it says so.
// ---------------------------------------------------------------------------

/** Whether this phone may share photos, and with whom; null while unknown,
 *  where Friend houses isn't on here, or on a server before shares. */
@Composable
internal fun rememberShareAvailable(): FhShareAvailable? {
    val app = LocalApp.current
    val server by app.prefs.serverUrl.collectAsState()
    val gate by app.friendHouses.state.collectAsState()
    val shown = app.prefs.isPaired() && gate.shownFor(server) != null
    val read = rememberApi("fh-share-available", shown) {
        if (shown) runCatching { it.friendHouses.shares.available() }.getOrNull() else null
    }
    return read.data
}

/** The share sheet for a few photos (the web's FhShareSheet with
 *  `itemIds`): the friend, "Make photos smaller", what leaves the house,
 *  what is left out and why, photos of children, the responsibility
 *  lines; the server says all of it. [onClose] gets what to say, or null. */
@Composable
internal fun SendToFriendDialog(itemIds: List<Long>, available: FhShareAvailable, onClose: (String?) -> Unit) {
    val app = LocalApp.current
    val scope = rememberCoroutineScope()
    val friends = fhReadyFriends(available)
    var picked by remember { mutableStateOf(friends.firstOrNull()?.id) }
    var smaller by remember { mutableStateOf(true) }
    var notice by remember { mutableStateOf(false) }
    var pre by remember { mutableStateOf<FhPhotoPreview?>(null) }
    var busy by remember { mutableStateOf(false) }
    var msg by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(picked, smaller, itemIds) {
        try {
            pre = app.friendHouses.shares.photoPreview(itemIds, picked, smaller)
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            msg = failureText("Checking the photos", e)
        }
    }
    val friend = friends.firstOrNull { it.id == picked }
    val p = pre
    val canSend = !busy && friend != null && p != null && p.count > 0 && (p.notice == null || notice)
    AlertDialog(
        onDismissRequest = { if (!busy) onClose(null) },
        containerColor = Domovoi.colors.raised,
        title = { Text(FhShareWords.SEND, style = MaterialTheme.typography.titleMedium) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                if (friends.isEmpty()) Muted(FhShareWords.NO_FRIEND_READY)
                friends.forEach { f ->
                    Row(
                        Modifier.fillMaxWidth().heightIn(min = 48.dp)
                            .selectable(f.id == picked, onClick = { picked = f.id }, role = Role.RadioButton),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        RadioButton(selected = f.id == picked, onClick = null)
                        Text(f.name, color = Domovoi.colors.fg)
                    }
                }
                friend?.connectNote?.takeIf { it.isNotBlank() }?.let { Muted("$it The photos wait until it can connect.") }
                Row(
                    Modifier.fillMaxWidth().heightIn(min = 48.dp)
                        .toggleable(smaller, onValueChange = { smaller = it }, role = Role.Checkbox),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Checkbox(checked = smaller, onCheckedChange = null)
                    Text(FhShareWords.SMALLER, color = Domovoi.colors.fg)
                }
                if (p != null) {
                    Text(FhShareWords.previewLine(p, smaller), color = Domovoi.colors.fg)
                    p.whatLeaves?.let { Muted(it) }
                    p.leftOut.forEach { Muted(it) }
                    p.childrenLine?.let { Muted(it) }
                    p.uncheckedLine?.let { Muted(it) }
                    p.repass?.let { Muted(it) }
                    val n = p.notice
                    if (n != null) {
                        Row(
                            Modifier.fillMaxWidth().toggleable(notice, onValueChange = { notice = it }, role = Role.Checkbox),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Checkbox(checked = notice, onCheckedChange = null)
                            Text(n, color = Domovoi.colors.fg, style = MaterialTheme.typography.bodySmall)
                        }
                    } else {
                        p.responsible?.let { Muted(it) }
                    }
                }
                msg?.let { Muted(it) }
            }
        },
        confirmButton = {
            TextButton(
                enabled = canSend,
                onClick = {
                    val to = friend?.id ?: return@TextButton
                    busy = true
                    msg = null
                    scope.launch {
                        try {
                            val r = app.friendHouses.shares.sendPhotos(itemIds, to, smaller, notice)
                            onClose(FhShareWords.sent(r))
                        } catch (e: CancellationException) {
                            throw e
                        } catch (e: Exception) {
                            msg = failureText("Sending", e)
                        } finally {
                            busy = false
                        }
                    }
                },
            ) { Text("Send", color = if (canSend) Domovoi.colors.brand else Domovoi.colors.fgSubtle) }
        },
        dismissButton = { TextButton(onClick = { onClose(null) }, enabled = !busy) { Text("Cancel", color = Domovoi.colors.fg) } },
    )
}

/** A received photo's mark and its one action (the web's FhShareOwnCopy):
 *  "From <friend>" with a "received" pill, and "Make my own copy" where the
 *  server says this phone may (a linked person), asked first. */
@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun ReceivedMark(itemId: Long, received: ReceivedPhoto, onChanged: () -> Unit) {
    val app = LocalApp.current
    val toast = LocalToast.current
    val scope = rememberCoroutineScope()
    var asking by remember(itemId) { mutableStateOf(false) }
    var busy by remember(itemId) { mutableStateOf(false) }
    FlowRow(
        horizontalArrangement = Arrangement.spacedBy(8.dp),
        verticalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        Pill(FhShareWords.RECEIVED, Tone.Idle, modifier = Modifier.align(Alignment.CenterVertically))
        // The friend's name is this house's word for them: plain text.
        Text(FhShareWords.from(received.friend_name), style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fg,
            modifier = Modifier.align(Alignment.CenterVertically))
        if (received.can_copy) {
            OutlinedButton(onClick = { asking = true }, enabled = !busy) { Text(FhShareWords.OWN_COPY, color = Domovoi.colors.fg) }
        }
    }
    if (asking) {
        ConfirmDialog(
            title = "${FhShareWords.OWN_COPY}?",
            body = FhShareWords.PHOTO_OWN_COPY,
            confirmLabel = FhShareWords.OWN_COPY,
            onConfirm = {
                asking = false
                busy = true
                scope.launch {
                    try {
                        app.friendHouses.shares.ownPhotoCopy(itemId)
                        toast(FhShareWords.PHOTO_OWN_COPY_DONE)
                        onChanged()
                    } catch (e: CancellationException) {
                        throw e
                    } catch (e: Exception) {
                        toast(failureText("Making your own copy", e))
                    } finally {
                        busy = false
                    }
                }
            },
            onDismiss = { asking = false },
        )
    }
}
