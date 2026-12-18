package com.domovoi.app.ui.screens.chat

import android.Manifest
import android.content.pm.PackageManager
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import com.domovoi.app.LocalApp
import com.domovoi.app.LocalToast
import com.domovoi.app.calls.CallActivity
import com.domovoi.app.calls.CallRoom
import com.domovoi.app.calls.awayCallButtonsShown

/** The words on a room's Call button. */
internal fun callButtonLabel(room: CallRoom): String = "Call ${room.name}"

/** Said when the microphone permission is refused. */
internal const val CALL_NEEDS_MIC = "A call needs the microphone. Allow it for Domovoi in the phone's settings."

/**
 * Away from home, in Chat: a Call button for each room that can take a call
 * from away (calls from away, 1.6.0). Shown only while away calling can work
 * ([com.domovoi.app.calls.CallsController.awayCallsReady]: the house says it
 * can carry calls, its `call.listen` answered with audio, and this app
 * carries the audio). While it shows, Chat's own `call.listen` is open, so a
 * room can ring this phone here too.
 */
@Composable
internal fun AwayCallRooms() {
    val app = LocalApp.current
    val calls = app.calls
    // The in-chat ring: a listen on away chat's link while Chat shows.
    LaunchedEffect(calls) { calls.listenInChat() }
    val ready by calls.awayCallsReady.collectAsState()
    val rooms = remember(ready) { calls.awayRooms() }
    if (!awayCallButtonsShown(ready, rooms)) return
    val context = LocalContext.current
    val toast = LocalToast.current
    var pending by remember { mutableStateOf<CallRoom?>(null) }

    fun place(room: CallRoom) {
        val line = calls.callRoom(room.id, room.name)
        if (line == null) CallActivity.show(context) else toast(line)
    }

    val askMic = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        val room = pending
        pending = null
        if (room != null && granted) place(room) else if (room != null) toast(CALL_NEEDS_MIC)
    }
    LazyRow(
        Modifier.fillMaxWidth(),
        contentPadding = PaddingValues(horizontal = 16.dp, vertical = 8.dp),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        items(rooms, key = { it.id }) { room ->
            OutlinedButton(onClick = {
                if (ContextCompat.checkSelfPermission(context, Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
                    place(room)
                } else {
                    pending = room
                    askMic.launch(Manifest.permission.RECORD_AUDIO)
                }
            }) { Text(callButtonLabel(room)) }
        }
    }
}
