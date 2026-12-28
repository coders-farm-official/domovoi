package com.domovoi.app.calls

import android.Manifest
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Bundle
import com.domovoi.app.ui.stage.rememberSlow
import com.domovoi.app.ui.stage.callStatus
import com.domovoi.app.ui.stage.StageView
import com.domovoi.app.ui.stage.StageSize
import com.domovoi.app.ui.stage.StageAction
import com.domovoi.app.ui.stage.Stage
import com.domovoi.app.ui.stage.HouseStage
import com.domovoi.app.alerts.EXTRA_ROUTE
import com.domovoi.app.alerts.CHAT_ROUTE
import com.domovoi.app.MainActivity
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.BoxWithConstraints
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import com.domovoi.app.DomovoiApplication
import com.domovoi.app.dropin.DropinCallClient.CallState
import com.domovoi.app.roommode.RoomStore
import com.domovoi.app.ui.theme.Domovoi
import com.domovoi.app.ui.theme.DomovoiTheme

/**
 * The call screen (1.6.0 calls): a ring with Answer and Decline, then the
 * live call with Mute and Hang up. Opened only by a person: the incoming
 * call notification's tap or its Answer (never a full-screen intent). An
 * Answer from the notification is that person's press; the microphone
 * permission is asked first when it isn't held, and the call is answered
 * only once it is granted.
 */
class CallActivity : ComponentActivity() {
    private val calls get() = (application as DomovoiApplication).container.calls

    /** The call the person asked to answer while the permission was asked. */
    private var pendingAnswer: String? = null

    private val micPermission = registerForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        val id = pendingAnswer
        pendingAnswer = null
        if (id != null && granted) answer(id)
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        // A room phone is never rung as a person's phone.
        if (RoomStore.isActive(this)) {
            finish()
            return
        }
        enableEdgeToEdge()
        if (savedInstanceState == null) handle(intent)
        val container = (application as DomovoiApplication).container
        setContent {
            val themeMode by container.prefs.themeMode.collectAsState()
            DomovoiTheme(mode = themeMode) {
                CallScreen(calls, onAnswer = ::answer, onClose = ::finish)
            }
        }
    }

    // A screen with Hang up: a call with no notification lasts while one shows.
    override fun onStart() {
        super.onStart()
        calls.screenShown()
    }

    override fun onStop() {
        calls.screenGone()
        super.onStop()
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        handle(intent)
    }

    private fun handle(intent: Intent?) {
        if (intent?.action == ACTION_ANSWER) {
            intent.getStringExtra(EXTRA_CALL_ID)?.let(::answer)
            // Consumed: a recreation must never answer again.
            intent.action = ACTION_SHOW
        }
    }

    private fun answer(callId: String) {
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
            if (!calls.answer(callId)) {
                calls.notice.value?.let { Toast.makeText(this, it, Toast.LENGTH_LONG).show() }
            }
        } else {
            pendingAnswer = callId
            micPermission.launch(Manifest.permission.RECORD_AUDIO)
        }
    }

    companion object {
        const val ACTION_SHOW = "com.domovoi.app.calls.SHOW"
        const val ACTION_ANSWER = "com.domovoi.app.calls.ANSWER"
        const val EXTRA_CALL_ID = "call_id"

        fun show(context: Context) {
            context.startActivity(
                Intent(context, CallActivity::class.java).setAction(ACTION_SHOW).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
            )
        }
    }
}

@Composable
private fun CallScreen(calls: CallsController, onAnswer: (String) -> Unit, onClose: () -> Unit) {
    val ring by calls.incoming.collectAsState()
    val call by calls.audio.state.collectAsState()
    val muted by calls.audio.muted.collectAsState()
    val peerNote by calls.audio.peerNote.collectAsState()
    val notice by calls.notice.collectAsState()
    val status by calls.status.collectAsState()
    val awayState by calls.away.state.collectAsState()
    val answeringId by calls.answeringId.collectAsState()
    val awayMuted by calls.away.muted.collectAsState()
    val awaySpeaker by calls.away.speaker.collectAsState()
    BoxWithConstraints(Modifier.fillMaxSize().background(MaterialTheme.colorScheme.background).safeDrawingPadding()) {
        Column(
            Modifier.fillMaxWidth().verticalScroll(rememberScrollState()).heightIn(min = maxHeight).padding(24.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp, Alignment.CenterVertically),
            horizontalAlignment = Alignment.CenterHorizontally,
        ) {
            val r = ring
            // A call from away (C2/C3): its own screen while it is on or just ended.
            val awayView = AwayCallView.of(awayState, awayMuted, awaySpeaker)
            when {
                // An old call from away's last words never hide a live call's Hang up.
                awayView != null && (awayView.inCall || (r == null && call !is CallState.Connecting && call !is CallState.Live)) ->
                    AwayStage(calls, awayState, awayMuted, awaySpeaker, onClose)
                call is CallState.Connecting -> {
                    Title("Connecting…")
                    OutlinedButton(onClick = { calls.hangUp() }) { Text("Hang up") }
                }
                call is CallState.Live -> {
                    Title("In a call with ${(call as CallState.Live).peerRoom}")
                    peerNote?.let { Line(it) }
                    if (!CallNotifier.canShowLive(LocalContext.current)) Line(LEAVING_ENDS_CALL)
                    Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                        OutlinedButton(onClick = { calls.audio.setMuted(!muted) }) { Text(if (muted) "Unmute" else "Mute") }
                        Button(
                            onClick = { calls.hangUp() },
                            colors = ButtonDefaults.buttonColors(containerColor = Domovoi.colors.err),
                        ) { Text("Hang up") }
                    }
                }
                r != null -> {
                    // Answer pressed, the house not heard from yet: said so.
                    val pressed = answeringId == r.callId
                    val view = StageView(Stage.Ringing, name = r.from.label, text = AwayCallText.CONNECTING.takeIf { pressed })
                    HouseStage(
                        view,
                        StageSize.Full,
                        actions = if (pressed) listOf(StageAction.Decline) else view.actions,
                    ) { a ->
                        when (a) {
                            StageAction.Decline -> calls.decline(r.callId)
                            StageAction.Answer -> onAnswer(r.callId)
                            else -> Unit
                        }
                    }
                }
                else -> {
                    val end = when (val c = call) {
                        is CallState.Failed -> c.message
                        is CallState.Ended -> CallsText.ended(c.reason)
                        else -> notice ?: status ?: "No call right now."
                    }
                    Title(end)
                    OutlinedButton(onClick = {
                        calls.clearNotice()
                        if (call is CallState.Ended || call is CallState.Failed) calls.audio.reset()
                        onClose()
                    }) { Text("Close") }
                }
            }
        }
    }
}

/** A call from away, on the house stage (ui/stage/). */
@Composable
private fun AwayStage(
    calls: CallsController,
    state: AwayCallState,
    muted: Boolean,
    speaker: Boolean,
    onClose: () -> Unit,
) {
    val context = LocalContext.current
    val status = callStatus(state, muted, calls.away.endedInCall) ?: return
    val view = status.copy(slow = rememberSlow(status.stage))
    // "Try again" is for a call this phone made: the room it called.
    val room = calls.lastCalledRoom().takeUnless { calls.away.endedAnswered }
    val mayRetry = StageAction.TryAgain in view.stage.actions && room != null
    // The house listens again while this shows; a tap before it does says why.
    if (mayRetry) AwayCallWatch(calls)
    HouseStage(
        view.copy(noRetry = !mayRetry),
        StageSize.Full,
        actions = view.actions.filter { it != StageAction.TryAgain || mayRetry },
        muted = muted,
        speaker = speaker,
    ) { a ->
        fun close() {
            calls.away.reset()
            onClose()
        }
        when (a) {
            StageAction.Mute -> calls.away.setMuted(!muted)
            StageAction.Speaker -> calls.away.setSpeaker(!speaker)
            StageAction.HangUp -> calls.hangUp()
            StageAction.Close -> close()
            StageAction.TryAgain -> room?.let { r ->
                calls.callRoom(r.id, r.name)?.let { Toast.makeText(context, it, Toast.LENGTH_LONG).show() }
            }
            StageAction.SendMessage -> {
                context.startActivity(
                    Intent(context, MainActivity::class.java)
                        .putExtra(EXTRA_ROUTE, CHAT_ROUTE)
                        .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
                )
                close()
            }
            else -> Unit
        }
    }
    val inCall = state !is AwayCallState.Ended
    if (inCall && !CallNotifier.canShowLive(context)) Line(LEAVING_ENDS_CALL)
}

@Composable
private fun Title(text: String) {
    Text(text, style = MaterialTheme.typography.headlineSmall, color = Domovoi.colors.fg, textAlign = TextAlign.Center)
}

@Composable
private fun Line(text: String) {
    Text(text, style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fgMuted, textAlign = TextAlign.Center)
}
