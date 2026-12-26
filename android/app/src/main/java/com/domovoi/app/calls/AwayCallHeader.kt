package com.domovoi.app.calls

import android.Manifest
import com.domovoi.app.ui.stage.cantCallView
import com.domovoi.app.ui.stage.cantCallCanRetry
import com.domovoi.app.ui.stage.StatusChip
import com.domovoi.app.ui.stage.StageTone
import com.domovoi.app.ui.stage.StageSize
import com.domovoi.app.ui.stage.StageBadge
import com.domovoi.app.ui.stage.HouseStage
import com.domovoi.app.R
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.material3.AlertDialogDefaults
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.Spacer
import android.content.pm.PackageManager
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Call
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import com.domovoi.app.LocalApp
import com.domovoi.app.LocalToast
import com.domovoi.app.ui.screens.chat.CALL_NEEDS_MIC
import com.domovoi.app.ui.theme.Domovoi
import kotlinx.coroutines.awaitCancellation

/** While this is on screen, the app's own away listen is wanted
 *  ([CallsController.setAwayWatch]). */
@Composable
internal fun AwayCallWatch() {
    val calls = LocalApp.current.calls
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    LaunchedEffect(calls, lifecycle) {
        lifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) {
            try {
                calls.setAwayWatch(true)
                awaitCancellation()
            } finally {
                calls.setAwayWatch(false)
            }
        }
    }
}

/** The header's badge for what is known of the house: its shape, colour and
 *  words. Null: nothing is being looked for, so nothing is claimed. */
internal fun reachBadge(reach: AwayReach): Triple<StageBadge, StageTone, Int>? = when (reach) {
    AwayReach.Reachable -> Triple(StageBadge.Check, StageTone.Ok, R.string.stage_reach_home)
    AwayReach.Unreachable -> Triple(StageBadge.Warn, StageTone.Bad, R.string.stage_reach_cant)
    AwayReach.Checking -> Triple(StageBadge.Spin, StageTone.Wait, R.string.stage_reach_checking)
    AwayReach.Unknown -> null
}

/**
 * The header's Call button, away from home: always there, with a badge
 * beside it (a shape, and words where there is room) for whether the house
 * can be reached. A tap picks a room, or says why it can't call.
 */
@Composable
internal fun AwayCallButton() {
    val app = LocalApp.current
    val calls = app.calls
    val context = LocalContext.current
    val toast = LocalToast.current
    val house by calls.awayHouse.collectAsState()
    val ready by calls.awayCallsReady.collectAsState()
    var open by remember { mutableStateOf(false) }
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

    val wordsFit = LocalConfiguration.current.screenWidthDp >= 420 && LocalDensity.current.fontScale <= 1.3f
    reachBadge(house.reach)?.let { (badge, tone, words) ->
        val said = stringResource(words)
        StatusChip(
            badge, tone, said.takeIf { wordsFit },
            Modifier.clearAndSetSemantics { contentDescription = said },
        )
        Spacer(Modifier.width(6.dp))
    }
    Row(
        Modifier
            .heightIn(min = 40.dp)
            .background(Domovoi.colors.sunken, RoundedCornerShape(999.dp))
            .clickable(role = Role.Button, onClickLabel = "call a room") {
                calls.recheckAway()
                open = true
            }
            .padding(horizontal = 10.dp, vertical = 6.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        Icon(Icons.Filled.Call, contentDescription = null, tint = Domovoi.colors.brand, modifier = Modifier.size(14.dp))
        Text("Call", style = MaterialTheme.typography.labelMedium, color = Domovoi.colors.fg)
    }

    if (open) {
        // Read again as the link's news arrives.
        val why = remember(house, ready) { calls.whyNotCall() }
        val title: (@Composable () -> Unit)? = if (why == null) {
            { Text("Call a room") }
        } else {
            null
        }
        // Looks again; the reason shown follows what comes back.
        val retry: (@Composable () -> Unit)? = if (why != null && cantCallCanRetry(why)) {
            { TextButton(onClick = { calls.recheckAway() }) { Text(stringResource(R.string.stage_try_now)) } }
        } else {
            null
        }
        AlertDialog(
            onDismissRequest = { open = false },
            title = title,
            text = {
                if (why != null) {
                    // Can't call: why, on the house stage (ui/stage/).
                    Column(Modifier.verticalScroll(rememberScrollState())) {
                        HouseStage(cantCallView(why), StageSize.Full, actions = emptyList(), paper = AlertDialogDefaults.containerColor)
                    }
                } else {
                    Column(Modifier.verticalScroll(rememberScrollState())) {
                        calls.awayRooms().forEach { room ->
                            OutlinedButton(
                                onClick = {
                                    open = false
                                    if (ContextCompat.checkSelfPermission(context, Manifest.permission.RECORD_AUDIO) ==
                                        PackageManager.PERMISSION_GRANTED
                                    ) {
                                        place(room)
                                    } else {
                                        pending = room
                                        askMic.launch(Manifest.permission.RECORD_AUDIO)
                                    }
                                },
                                modifier = Modifier.fillMaxWidth(),
                            ) { Text(room.name) }
                        }
                    }
                }
            },
            confirmButton = { TextButton(onClick = { open = false }) { Text("Close") } },
            dismissButton = retry,
        )
    }
}
