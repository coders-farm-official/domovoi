package com.domovoi.app.roommode

import android.Manifest
import android.app.ActivityManager
import android.app.admin.DevicePolicyManager
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.graphics.Color as AndroidColor
import androidx.activity.ComponentActivity
import androidx.activity.SystemBarStyle
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import com.domovoi.app.DomovoiApplication
import com.domovoi.app.audio.MicArbiter
import com.domovoi.app.calls.CallBarFrame
import com.domovoi.app.calls.LocalCallBar
import com.domovoi.app.net.DeviceDownloads
import com.domovoi.app.ui.theme.Domovoi
import com.domovoi.app.ui.theme.DomovoiTheme
import com.domovoi.app.ui.theme.ThemeMode

/**
 * The way into room mode — from the "Domovoi Room" launcher icon (works on
 * a phone never paired with the household), from Settings → Rooms →
 * "Use this phone in a room", and from a `domovoi-room:` link a camera app
 * hands over. Three steps, all on this screen:
 *
 * 1. the explainer, scrolled to its end before **Start room mode** works
 *    (what an always-listening shared room means, owner's six points);
 * 2. the microphone (and notifications) asked for here, in context;
 * 3. the room code from the dashboard: scanned or pasted, shown back
 *    (server, fingerprint, room name, which can be changed), then confirmed.
 *    A code from "Add a satellite to the Kitchen" (`in=`) says which room
 *    the phone joins, by name ("This phone will join the Kitchen"); the
 *    name in it is then the phone's own ("Kitchen 2").
 *
 * A link or a scan only fills the form: nothing becomes a room until the
 * person has read the explainer and pressed the buttons. A phone that is
 * already a room goes straight to the room screen; changing its room means
 * exiting first (behind the phone's unlock).
 *
 * A room kept on leaving ("Keep this room": its key and enrolment stay,
 * room mode off) is offered first (RM-06, 1.6.0): go back to it, use a new
 * room code, or forget it. Before, the kept room was never offered again,
 * and coming back meant a new code from the dashboard.
 */
class RoomSetupActivity : ComponentActivity() {
    private var incoming by mutableStateOf<String?>(null)

    /** Room mode may run here (RoomLockRules): re-read at every return, so
     *  setting a screen lock in Settings lets the person straight on. */
    private var lockOk by mutableStateOf(true)

    /** The room this phone kept when it last left room mode (its key is
     *  still here), or null. */
    private var kept by mutableStateOf<KeptRoom?>(null)

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        if (RoomStore(this).active) {
            startActivity(Intent(this, RoomModeActivity::class.java))
            finish()
            return
        }
        incoming = intent?.dataString
        kept = keptRoom(RoomStore(this))
        // Edge to edge on every Android version, as Android 15+ enforces it
        // for apps targeting API 35+ (and 16 with no opt-out): dark bars over
        // the dark screen; the content pads itself (safeDrawingPadding).
        enableEdgeToEdge(SystemBarStyle.dark(AndroidColor.TRANSPARENT), SystemBarStyle.dark(AndroidColor.TRANSPARENT))
        setContent {
            DomovoiTheme(mode = ThemeMode.Dark) {
                Surface(Modifier.fillMaxSize(), color = MaterialTheme.colorScheme.background) {
                    // Still the household app: a call that is on keeps its Hang up.
                    CompositionLocalProvider(LocalCallBar provides (application as DomovoiApplication).container.calls) {
                        CallBarFrame {
                            Box(Modifier.fillMaxSize().safeDrawingPadding()) {
                                RoomSetup(
                                    initialPayload = incoming,
                                    kept = kept,
                                    lockOk = lockOk,
                                    onSetLock = { openLockSettings() },
                                    onDone = { begin(it) },
                                    onBackToKept = { resumeKept() },
                                    onForgetKept = {
                                        RoomMode.forget(this@RoomSetupActivity)
                                        kept = null
                                    },
                                    onCancel = { finish() },
                                )
                            }
                        }
                    }
                }
            }
        }
    }

    // A screen with Hang up, as MainActivity is.
    override fun onStart() {
        super.onStart()
        (application as DomovoiApplication).container.calls.screenShown()
    }

    override fun onStop() {
        (application as DomovoiApplication).container.calls.screenGone()
        super.onStop()
    }

    override fun onResume() {
        super.onResume()
        lockOk = RoomLockRules.mayRun(RoomDevice.holdsHouseholdToken(this), RoomDevice.deviceSecure(this))
    }

    private fun openLockSettings() {
        runCatching { startActivity(Intent(DevicePolicyManager.ACTION_SET_NEW_PASSWORD)) }
            .onFailure { runCatching { startActivity(Intent(Settings.ACTION_SECURITY_SETTINGS)) } }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        intent.dataString?.let { incoming = it }
    }

    /** Back to the kept room: the same key and enrolment, nothing asked
     *  again but the microphone and the lock (RoomSetup's steps). */
    private fun resumeKept() {
        val store = RoomStore(this)
        if (keptRoom(store) == null) {
            kept = null
            return
        }
        start(store)
    }

    private fun begin(e: Enrolment) {
        val store = RoomStore(this)
        if (!mayStart()) return
        if (!store.enrol(e)) return
        start(store)
    }

    /** A household phone needs a screen lock to be a room (checked again
     *  here: the lock may have gone since the explainer). */
    private fun mayStart(): Boolean {
        lockOk = RoomLockRules.mayRun(RoomDevice.holdsHouseholdToken(this), RoomDevice.deviceSecure(this))
        return lockOk
    }

    private fun start(store: RoomStore) {
        if (!mayStart()) return
        // From here no request carries the household token (HouseholdLock).
        store.setActive(true)
        store.setRunning(true)
        // The household side goes quiet: the app's own player stops (a room
        // it was casting to plays on: detached, not stopped), its live
        // socket closes, the household's timers stop reaching this phone,
        // and a save still carrying the household token is cancelled.
        val container = (application as DomovoiApplication).container
        runCatching { container.player.detachForRoomMode() }
        runCatching { container.bus.stop() }
        runCatching { container.alerts.pauseForRoomMode() }
        // Friend Houses' notifications may carry another house's message.
        runCatching { container.friendHouses.pauseForRoomMode() }
        DeviceDownloads.networkChanged(this)
        startActivity(Intent(this, RoomModeActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        // The household app's task leaves Recents (and its last screenshot
        // with it); this one goes as the room screen takes over.
        removeOtherTasks()
        finish()
    }

    private fun removeOtherTasks() {
        val am = getSystemService(ActivityManager::class.java) ?: return
        runCatching {
            for (t in am.appTasks) {
                val info = t.taskInfo
                @Suppress("DEPRECATION")
                val id = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) info.taskId else info.id
                if (id != taskId) t.finishAndRemoveTask()
            }
        }
    }
}

/** The room a phone kept on leaving room mode: what the setup screen
 *  offers to go back to. */
internal data class KeptRoom(val name: String?)

/** The kept room, when this phone holds one: an enrolment and its key, and
 *  room mode off. */
private fun keptRoom(store: RoomStore): KeptRoom? {
    if (store.active) return null
    val e = store.enrolment ?: return null
    if (store.pairingToken() == null) return null
    return KeptRoom(RoomStatusText.roomName(null, store.roomName, store.roomNameRoom, e.roomLabel))
}

internal enum class SetupStep { KEPT, EXPLAIN, PERMISSIONS, CODE }

/** Where setup starts: a kept room is offered first, unless a link or a
 *  scan brought a room code (that code is what the person came with). */
internal fun firstSetupStep(hasKept: Boolean, payload: String?): SetupStep =
    if (hasKept && payload.isNullOrBlank()) SetupStep.KEPT else SetupStep.EXPLAIN

@Composable
private fun RoomSetup(
    initialPayload: String?,
    kept: KeptRoom?,
    lockOk: Boolean,
    onSetLock: () -> Unit,
    onDone: (Enrolment) -> Unit,
    onBackToKept: () -> Unit,
    onForgetKept: () -> Unit,
    onCancel: () -> Unit,
) {
    var step by rememberSaveable { mutableStateOf(firstSetupStep(kept != null, initialPayload)) }
    // Going back to the kept room: the microphone and the lock are asked
    // for as for a new one; the code step is skipped.
    var backToKept by rememberSaveable { mutableStateOf(false) }
    // The kept room's key could not be opened after all: a new code.
    LaunchedEffect(kept) {
        if (kept == null && backToKept) {
            backToKept = false
            step = SetupStep.EXPLAIN
        }
    }
    when {
        step == SetupStep.KEPT && kept != null -> KeptRoomOffer(
            kept,
            onBack = { backToKept = true; step = SetupStep.PERMISSIONS },
            onNewCode = { step = SetupStep.EXPLAIN },
            onForget = { onForgetKept(); step = SetupStep.EXPLAIN },
            onCancel = onCancel,
        )
        step == SetupStep.EXPLAIN || step == SetupStep.KEPT ->
            Explainer(onStart = { backToKept = false; step = SetupStep.PERMISSIONS }, onCancel = onCancel)
        !lockOk -> NeedsLock(onSetLock, onCancel)
        step == SetupStep.PERMISSIONS -> Permissions(
            onGranted = { if (backToKept) onBackToKept() else step = SetupStep.CODE },
            onCancel = onCancel,
        )
        else -> RoomCode(initialPayload, onDone, onCancel)
    }
}

/** "Keep this room" brought this phone here: go back to it, use a new
 *  room code, or forget it (asked first: its key is deleted). */
@Composable
private fun KeptRoomOffer(
    kept: KeptRoom,
    onBack: () -> Unit,
    onNewCode: () -> Unit,
    onForget: () -> Unit,
    onCancel: () -> Unit,
) {
    var problem by remember { mutableStateOf<String?>(null) }
    var askForget by remember { mutableStateOf(false) }
    Column(Modifier.fillMaxSize().padding(20.dp).verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        Text(RoomStatusText.keptTitle(kept.name), style = MaterialTheme.typography.headlineSmall, fontWeight = FontWeight.SemiBold,
            modifier = Modifier.semantics { heading() })
        Text(RoomStatusText.keptBody(kept.name), style = MaterialTheme.typography.bodyLarge)
        Text(CHARGER_TIP, style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fgMuted)
        problem?.let { Text(it, color = Domovoi.colors.err) }
        Spacer(Modifier.height(8.dp))
        Button(onClick = {
            val refusal = MicArbiter.refusal(com.domovoi.app.audio.MicOwnership.Owner.ROOM_MODE)
            if (refusal != null) problem = "$refusal Finish that first." else onBack()
        }, modifier = Modifier.fillMaxWidth()) { Text(RoomStatusText.keptBack(kept.name)) }
        OutlinedButton(onClick = onNewCode, modifier = Modifier.fillMaxWidth()) { Text("Use a new room code") }
        TextButton(onClick = { askForget = true }) { Text("Forget this room", color = Domovoi.colors.err) }
        TextButton(onClick = onCancel) { Text("Not now") }
    }
    if (askForget) {
        androidx.compose.material3.AlertDialog(
            onDismissRequest = { askForget = false },
            title = { Text("Forget this room?") },
            text = { Text(RoomStatusText.KEPT_FORGET) },
            confirmButton = { TextButton(onClick = { askForget = false; onForget() }) { Text("Forget this room") } },
            dismissButton = { TextButton(onClick = { askForget = false }) { Text("Keep it") } },
        )
    }
}

/** A household phone without a screen lock (RoomLockRules): why not, and
 *  the way to the setting. The screen re-checks when the person comes back. */
@Composable
private fun NeedsLock(onSetLock: () -> Unit, onCancel: () -> Unit) {
    Column(Modifier.fillMaxSize().padding(20.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        Text("Set a screen lock first", style = MaterialTheme.typography.headlineSmall, fontWeight = FontWeight.SemiBold,
            modifier = Modifier.semantics { heading() })
        Text(
            "This phone is also paired with your household. While it is a room, the normal app is locked and " +
                "leaving room mode takes the phone's unlock, so the household app stays out of reach of whoever is " +
                "in the room. Set a PIN, pattern or password, then come back here.",
            style = MaterialTheme.typography.bodyLarge,
        )
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            OutlinedButton(onClick = onCancel, modifier = Modifier.weight(1f)) { Text("Not now") }
            Button(onClick = onSetLock, modifier = Modifier.weight(1f)) { Text("Screen lock settings") }
        }
    }
}

/** The one line the room code screen (and the dashboard's "a phone" card)
 *  says about power. The core still warns at 20 % and 10 % off the charger
 *  (domovoi/room_battery.py); this is how a room never gets there. */
internal const val CHARGER_TIP = "Keep the phone on its charger: rooms are always on."

/** The owner's six points (assessment §4.2), in the app's words. */
internal val EXPLAINER: List<Pair<String, String>> = listOf(
    "Always listening" to
        "The microphone stays on to hear the wake word. What you say after the wake word goes to your Domovoi server, " +
        "on your home network, as it does from every other room. Nothing goes anywhere else.",
    "A shared device" to
        "This phone becomes a room for the whole household: anyone can talk to it, drop in on it and play music here, " +
        "and guests can control the room's music while it plays.",
    "Power and heat" to
        "Keep it on its charger and turn on the phone's battery-protection setting if it has one. Keep it off soft " +
        "surfaces and out of the sun. The screen dims; that is expected. Never use a phone whose battery has swollen. " +
        "On the charger the room stays on over the lock screen. After you unlock the phone, press the power button " +
        "once to lock it again: when it wakes, the room is back over the lock screen and stays on. Left unlocked, " +
        "the screen turns off as the phone's settings say.",
    "Android's rules" to
        "A notification stays while the room listens and cannot be hidden, and the green microphone dot stays on. " +
        "Its Stop listening turns the microphone off but does not leave room mode: the normal app stays locked " +
        "until someone resumes or exits on the room screen. On Android 12 and later, Stop listening asks for the " +
        "phone's unlock first; on older Android anyone who can open the notifications can press it. " +
        "After a restart the room needs one tap to start again. Turn off battery optimisation for Domovoi so Android " +
        "does not put the room to sleep. The microphone privacy toggle in quick settings stops it.",
    "What stops working" to
        "The normal Domovoi app is locked while this is a room: no files, browsing or chats, on the home server or on this phone. Phone calls and " +
        "other apps that use the microphone pause the room.",
    "How to leave" to
        "Hold Exit on the room screen and unlock with your PIN, pattern or fingerprint; you can keep the room for " +
        "later or forget it. A phone that is also paired with your household needs a screen lock to be a room. " +
        "A phone used only as a room may have none: then Exit asks for a confirmation instead, which anyone can " +
        "give. Removing the room on the dashboard disconnects it until it is approved again.",
)

@Composable
private fun Explainer(onStart: () -> Unit, onCancel: () -> Unit) {
    val scroll = rememberScrollState()
    val context = LocalContext.current
    val atEnd = scroll.maxValue == 0 || scroll.value >= scroll.maxValue - 8
    Column(Modifier.fillMaxSize().padding(20.dp)) {
        Text(RoomStatusText.ENTRY_TITLE, style = MaterialTheme.typography.headlineSmall, fontWeight = FontWeight.SemiBold,
            modifier = Modifier.semantics { heading() })
        Spacer(Modifier.height(8.dp))
        Column(Modifier.weight(1f).verticalScroll(scroll)) {
            EXPLAINER.forEachIndexed { i, (title, body) ->
                Text("${i + 1}. $title", style = MaterialTheme.typography.titleMedium, color = Domovoi.colors.brand,
                    modifier = Modifier.semantics { heading() })
                Spacer(Modifier.height(4.dp))
                Text(body, style = MaterialTheme.typography.bodyLarge)
                Spacer(Modifier.height(16.dp))
            }
            TextButton(onClick = {
                runCatching { context.startActivity(Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS)) }
            }) { Text("open battery optimisation settings") }
            Spacer(Modifier.height(8.dp))
        }
        if (!atEnd) Text("Read to the end to continue.", color = Domovoi.colors.fgMuted)
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            OutlinedButton(onClick = onCancel, modifier = Modifier.weight(1f)) { Text("Not now") }
            Button(onClick = onStart, enabled = atEnd, modifier = Modifier.weight(1f)) { Text("Start room mode") }
        }
    }
}

@Composable
private fun Permissions(onGranted: () -> Unit, onCancel: () -> Unit) {
    val context = LocalContext.current
    fun has(p: String) = ContextCompat.checkSelfPermission(context, p) == PackageManager.PERMISSION_GRANTED
    var denied by remember { mutableStateOf(false) }
    val wanted = buildList {
        add(Manifest.permission.RECORD_AUDIO)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) add(Manifest.permission.POST_NOTIFICATIONS)
    }
    val launcher = rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { result ->
        if (result[Manifest.permission.RECORD_AUDIO] == true || has(Manifest.permission.RECORD_AUDIO)) onGranted() else denied = true
    }
    if (has(Manifest.permission.RECORD_AUDIO) && wanted.all { has(it) }) {
        LaunchedEffect(Unit) { onGranted() }
        return
    }
    Column(Modifier.fillMaxSize().padding(20.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        Text("The microphone", style = MaterialTheme.typography.headlineSmall, fontWeight = FontWeight.SemiBold,
            modifier = Modifier.semantics { heading() })
        Text(
            "A room listens for the wake word, so Domovoi needs the microphone. It also posts the notification " +
                "Android requires while it listens.",
            style = MaterialTheme.typography.bodyLarge,
        )
        if (denied) {
            Text("Without the microphone this phone cannot be a room.", color = Domovoi.colors.err)
            TextButton(onClick = {
                runCatching {
                    context.startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:${context.packageName}")))
                }
            }) { Text("open the app's settings") }
        }
        Spacer(Modifier.weight(1f))
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            OutlinedButton(onClick = onCancel, modifier = Modifier.weight(1f)) { Text("Not now") }
            Button(onClick = { launcher.launch(wanted.toTypedArray()) }, modifier = Modifier.weight(1f)) { Text("Allow") }
        }
    }
}

@Composable
private fun RoomCode(initialPayload: String?, onDone: (Enrolment) -> Unit, onCancel: () -> Unit) {
    val context = LocalContext.current
    var text by rememberSaveable { mutableStateOf(initialPayload.orEmpty()) }
    var scanning by remember { mutableStateOf(false) }
    var name by rememberSaveable { mutableStateOf<String?>(null) }
    var problem by remember { mutableStateOf<String?>(null) }
    val camera = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { ok ->
        if (ok) scanning = true else problem = "Without the camera, paste the room code instead."
    }
    val parsed = if (text.isBlank()) null else RoomEnrolment.parse(text)
    val ok = parsed as? RoomEnrolment.Result.Ok
    Column(Modifier.fillMaxSize().padding(20.dp).verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        Text("The room code", style = MaterialTheme.typography.headlineSmall, fontWeight = FontWeight.SemiBold,
            modifier = Modifier.semantics { heading() })
        Text(
            "On the dashboard, open Settings → Rooms and add a spare device: it shows a room code. Scan it, or copy it " +
                "and paste it here.",
            style = MaterialTheme.typography.bodyLarge,
        )
        Text(CHARGER_TIP, style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fgMuted)
        if (scanning) {
            RoomScanner(
                Modifier.fillMaxWidth().aspectRatio(1f)
                    .semantics { contentDescription = "camera: point it at the room code on the dashboard" },
            ) { code ->
                text = code
                scanning = false
            }
            OutlinedButton(onClick = { scanning = false }) { Text("Stop scanning") }
        } else {
            Button(onClick = {
                if (ContextCompat.checkSelfPermission(context, Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
                    scanning = true
                } else {
                    camera.launch(Manifest.permission.CAMERA)
                }
            }) { Text("Scan the room code") }
        }
        OutlinedTextField(
            value = text,
            onValueChange = { text = it.trim(); name = null },
            label = { Text("or paste it here") },
            singleLine = false,
            modifier = Modifier.fillMaxWidth(),
        )
        (parsed as? RoomEnrolment.Result.Invalid)?.let { Text(it.reason, color = Domovoi.colors.err) }
        problem?.let { Text(it, color = Domovoi.colors.err) }
        if (ok != null) {
            val e = ok.enrolment
            val shown = name ?: e.roomLabel
            Text("Server: ${e.coreUrl.removePrefix("http://").removePrefix("https://")}", style = MaterialTheme.typography.bodyLarge)
            Text("Server key: ${e.fingerprint.take(20)}…", style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fgMuted)
            Text("Compare it with the dashboard's Settings → About & updates.", style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted)
            // `in=`: an existing room, said by its name; the code's name is
            // then this phone's own (the dashboard shows it in the room).
            val joining = e.inRoomName
            joining?.let {
                Text(RoomStatusText.joinLine(it), style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
            }
            OutlinedTextField(
                value = shown,
                onValueChange = { name = it.take(RoomEnrolment.MAX_ROOM_NAME_LEN + 8) },
                label = { Text(if (joining != null) "this phone's name" else "room name") },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )
            // The code's name as it came; a name typed here is trimmed and
            // held to the same rules (RoomEnrolment.typedRoomName).
            val edited = name != null
            val nameProblem = if (edited) RoomEnrolment.typedRoomName(shown) else null
            val label = if (edited) shown.trim() else e.roomLabel
            val roomId = if (nameProblem == null) RoomEnrolment.roomIdFor(label) else null
            nameProblem?.let { Text(it.reason, color = Domovoi.colors.err) }
            Spacer(Modifier.height(8.dp))
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                OutlinedButton(onClick = onCancel, modifier = Modifier.weight(1f)) { Text("Not now") }
                Button(
                    onClick = {
                        val refusal = MicArbiter.refusal(com.domovoi.app.audio.MicOwnership.Owner.ROOM_MODE)
                        if (refusal != null) {
                            problem = "$refusal Finish that first."
                        } else if (roomId != null) {
                            onDone(e.copy(roomId = roomId, roomLabel = label))
                        }
                    },
                    enabled = roomId != null,
                    modifier = Modifier.weight(1f),
                ) { Text(joining?.let { "Join ${RoomStatusText.theRoom(it)}" } ?: "Become this room") }
            }
        } else {
            Spacer(Modifier.height(8.dp))
            OutlinedButton(onClick = onCancel) { Text("Not now") }
        }
    }
}
