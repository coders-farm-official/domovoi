package com.domovoi.app.ui.screens.satellites

import android.Manifest
import android.content.pm.PackageManager
import android.os.Build
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.CallEnd
import androidx.compose.material.icons.filled.Mic
import androidx.compose.material.icons.filled.MicOff
import androidx.compose.material.icons.filled.PhoneInTalk
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import androidx.core.content.ContextCompat
import com.domovoi.app.calls.CallsText
import com.domovoi.app.LocalApp
import com.domovoi.app.LocalToast
import com.domovoi.app.calls.CallNotifier
import com.domovoi.app.calls.CallWhy
import com.domovoi.app.calls.LEAVING_ENDS_CALL
import com.domovoi.app.dropin.DropinCallClient
import com.domovoi.app.ui.components.DomovoiCard
import com.domovoi.app.ui.components.Pill
import com.domovoi.app.ui.components.StatusDot
import com.domovoi.app.ui.components.Tone
import com.domovoi.app.ui.components.fmtDur
import com.domovoi.app.ui.theme.Domovoi
import kotlinx.coroutines.delay

/**
 * "Drop in from this phone" — phone ↔ room two-way audio over the
 * domovoi's intercom bridge (see domovoi/phone_dropin.py).
 * Rendered inside the satellite detail's drop-in section.
 */
@Composable
fun PhoneDropinRow(s: Satellite, roomName: String? = null) {
    val app = LocalApp.current
    val toast = LocalToast.current
    val context = LocalContext.current
    // The app's one call client, so the call goes on when the person leaves
    // this screen or the app; its notification carries Hang up.
    val client = app.calls.audio
    val callState by client.state.collectAsState()
    val calledRoom by app.calls.dropinRoom.collectAsState()
    var showCall by remember { mutableStateOf(false) }
    val onThisRoom = calledRoom == s.room_id &&
        (callState is DropinCallClient.CallState.Connecting || callState is DropinCallClient.CallState.Live)

    fun begin() {
        if (app.calls.dropIn(s.room_id, roomName)) showCall = true else toast(CallWhy.BUSY)
    }

    // The microphone is needed; notifications (Android 13+) let the call go
    // on off screen with a Hang up in the shade.
    val permission = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestMultiplePermissions()
    ) { granted ->
        val mic = granted[Manifest.permission.RECORD_AUDIO] ?: (
            ContextCompat.checkSelfPermission(context, Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED
            )
        if (mic) begin() else toast("microphone permission is required to drop in")
    }

    // A room ringing a person would refuse a call as busy.
    val enabled = s.online && s.full_duplex && s.in_call_with == null && !s.ringing_person
    OutlinedButton(
        onClick = {
            val wanted = buildList {
                add(Manifest.permission.RECORD_AUDIO)
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) add(Manifest.permission.POST_NOTIFICATIONS)
            }.filter { ContextCompat.checkSelfPermission(context, it) != PackageManager.PERMISSION_GRANTED }
            when {
                onThisRoom -> showCall = true
                wanted.isEmpty() -> begin()
                else -> permission.launch(wanted.toTypedArray())
            }
        },
        enabled = enabled || onThisRoom,
        modifier = Modifier.padding(top = 8.dp),
    ) {
        Icon(Icons.Filled.PhoneInTalk, contentDescription = null, modifier = Modifier.size(14.dp))
        Spacer(Modifier.width(6.dp))
        Text(if (onThisRoom) "back to the call" else "drop in from this phone")
    }

    if (showCall) {
        PhoneCallDialog(
            client = client,
            roomTitle = dropinRoomTitle(s.room_id, roomName),
            onClose = {
                client.hangUp()
                client.reset()
                showCall = false
            },
        )
    }
}

@Composable
private fun PhoneCallDialog(client: DropinCallClient, roomTitle: String, onClose: () -> Unit) {
    val state by client.state.collectAsState()
    val muted by client.muted.collectAsState()
    val peerNote by client.peerNote.collectAsState()
    var elapsed by remember { mutableIntStateOf(0) }

    LaunchedEffect(state) {
        if (state is DropinCallClient.CallState.Live) {
            while (true) {
                delay(1000)
                elapsed++
            }
        }
    }
    Dialog(onDismissRequest = onClose) {
        DomovoiCard(Modifier.fillMaxWidth(), padding = 24) {
            Column(
                Modifier.fillMaxWidth(),
                horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.spacedBy(14.dp),
            ) {
                Text(
                    roomTitle,
                    style = MaterialTheme.typography.headlineMedium,
                    color = Domovoi.colors.fg,
                )
                when (val st = state) {
                    is DropinCallClient.CallState.Connecting, DropinCallClient.CallState.Idle ->
                        Pill("connecting…", Tone.Idle)
                    is DropinCallClient.CallState.Live -> Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        StatusDot(Tone.Brand, live = true)
                        Text(
                            "live · ${fmtDur(elapsed.toDouble())}",
                            style = MaterialTheme.typography.bodyMedium,
                            color = Domovoi.colors.fgMuted,
                        )
                    }
                    is DropinCallClient.CallState.Ended -> {
                        Pill("call ended", Tone.Idle)
                        if (st.reason == "target_muted") {
                            Text(
                                CallsText.MUTED_ENDED,
                                style = MaterialTheme.typography.bodyMedium,
                                color = Domovoi.colors.fgMuted,
                            )
                        }
                    }
                    is DropinCallClient.CallState.Failed ->
                        Text(
                            st.message,
                            style = MaterialTheme.typography.bodyMedium,
                            color = Domovoi.colors.err,
                        )
                }

                peerNote?.let {
                    Text(it, style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fgMuted)
                }

                Spacer(Modifier.height(4.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                    if (state is DropinCallClient.CallState.Live) {
                        OutlinedButton(onClick = { client.setMuted(!muted) }) {
                            Icon(
                                if (muted) Icons.Filled.MicOff else Icons.Filled.Mic,
                                contentDescription = "mute",
                                modifier = Modifier.size(16.dp),
                            )
                            Spacer(Modifier.width(6.dp))
                            Text(if (muted) "unmute" else "mute")
                        }
                    }
                    Button(
                        onClick = onClose,
                        colors = ButtonDefaults.buttonColors(
                            containerColor = Domovoi.colors.err,
                            contentColor = androidx.compose.ui.graphics.Color.White,
                        ),
                    ) {
                        Icon(Icons.Filled.CallEnd, contentDescription = null, modifier = Modifier.size(16.dp))
                        Spacer(Modifier.width(6.dp))
                        Text(
                            if (state is DropinCallClient.CallState.Live) "hang up" else "close"
                        )
                    }
                }
                val context = LocalContext.current
                if (!CallNotifier.canShowLive(context)) {
                    Text(
                        LEAVING_ENDS_CALL,
                        style = MaterialTheme.typography.labelSmall,
                        color = Domovoi.colors.warn,
                    )
                }
                Text(
                    "two-way audio with $roomTitle — speakerphone is on",
                    style = MaterialTheme.typography.labelSmall,
                    color = Domovoi.colors.fgFaint,
                )
            }
        }
    }
}

/** The call dialog's title: the room's name as the house shows it ("Bench
 *  Room"), and its id ("bench") only when no name is known. */
internal fun dropinRoomTitle(roomId: String, roomName: String?): String =
    roomName?.trim()?.takeIf { it.isNotEmpty() } ?: roomId.replace('_', ' ')
