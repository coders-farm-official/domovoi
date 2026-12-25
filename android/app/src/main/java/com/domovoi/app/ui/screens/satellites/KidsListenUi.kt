package com.domovoi.app.ui.screens.satellites

import android.Manifest
import android.app.Activity
import android.app.KeyguardManager
import android.content.Context
import android.content.pm.PackageManager
import android.os.Build
import android.os.SystemClock
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.CallEnd
import androidx.compose.material.icons.filled.Hearing
import androidx.compose.material.icons.filled.Mic
import androidx.compose.material.icons.filled.MicOff
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.DialogProperties
import androidx.core.content.ContextCompat
import com.domovoi.app.AppContainer
import com.domovoi.app.LocalApp
import com.domovoi.app.LocalToast
import com.domovoi.app.calls.CallDialog
import com.domovoi.app.dropin.KidsListenLog
import com.domovoi.app.dropin.KidsListenProtocol
import com.domovoi.app.dropin.KidsListenWords
import com.domovoi.app.dropin.ListenPhase
import com.domovoi.app.dropin.ListenState
import com.domovoi.app.net.AdminSession
import com.domovoi.app.net.DomovoiJson
import com.domovoi.app.net.HouseholdLock
import com.domovoi.app.net.rememberApi
import com.domovoi.app.ui.components.DomovoiCard
import com.domovoi.app.ui.components.SectionLabel
import com.domovoi.app.ui.shell.LocalServerChoice
import com.domovoi.app.ui.shell.ServerChoice
import com.domovoi.app.ui.theme.Domovoi
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import java.time.ZoneId

/*
 * Kids' room listen-in on the phone (1.6.0, docs/API_REFERENCE.md §3.13c):
 * Settings → Rooms lists a "Listen in" entry for each kids' room this phone
 * may listen to (GET /api/kids-rooms/mine), behind the phone's unlock before
 * every start; the listening screen ([KidsListenHost], over the whole app)
 * shows the room, the time left, End, Renew and the talk-back switch; and
 * the listen log is there for adults (hidden on a 403).
 */

/** A read of a kids' room route: with this phone's admin session when it
 *  holds one (an admin may listen to every kids' room), else without. */
private suspend fun kidsGet(app: AppContainer, path: String): JsonObject {
    if (app.admin.signedIn) {
        val viaAdmin = runCatching {
            app.admin.call { headers, server -> app.api.raw("GET", path, headers = headers, onlyTo = server) }
        }
        viaAdmin.getOrNull()?.let { return DomovoiJson.parseToJsonElement(it).jsonObject }
        val e = viaAdmin.exceptionOrNull()
        if (e !is AdminSession.NotSignedIn) throw e ?: IllegalStateException()
    }
    return app.api.get(path).jsonObject
}

/** Settings → Rooms: the kids' rooms this phone may listen to, and the
 *  listen log. Nothing at all on a phone with neither. Home network only:
 *  nothing while the house doesn't answer here. */
@Composable
fun KidsListenCard() {
    val app = LocalApp.current
    val choice = LocalServerChoice.current
    val atHome = choice is ServerChoice.Available && !choice.needsPairing
    if (!atHome || HouseholdLock.roomModeActive) return
    // Read again when this phone signs in or out as an admin (not on every
    // admin call: those move the session's idle clock).
    val adminState by app.admin.state.collectAsState()
    val adminSignedIn = adminState is AdminSession.State.SignedIn
    val listen by app.kidsListen.state.collectAsState()
    val mineState = rememberApi(adminSignedIn) { kidsGet(it, "/api/kids-rooms/mine").let(KidsListenProtocol::parseMine) }
    // A listen-in that ended may have ended because the room was unmarked
    // or this phone lost its right: read the list again.
    LaunchedEffect(listen.phase) { if (listen.phase == ListenPhase.ENDED) mineState.refresh() }
    val mine = mineState.data
    val rooms = mine?.rooms.orEmpty()
    val log = rememberKidsLog(adminSignedIn)
    // The log too: a listen-in that went live adds its "listening now"
    // line, and one that ended says how. Read once more a moment later,
    // as the house may write the end just after the phone hears it.
    LaunchedEffect(listen.phase) {
        if (!KidsListenLog.rereadsOn(listen.phase)) return@LaunchedEffect
        log.refresh()
        if (listen.phase == ListenPhase.ENDED) {
            delay(KidsListenLog.SETTLE_MS)
            log.refresh()
        }
    }
    if (rooms.isEmpty() && log.entries.isEmpty()) return

    DomovoiCard {
        SectionLabel("kids' rooms")
        Spacer(Modifier.height(6.dp))
        if (rooms.isNotEmpty()) {
            Text(KidsListenWords.TITLE, style = MaterialTheme.typography.titleMedium, modifier = Modifier.semantics { heading() })
            Text(
                KidsListenWords.LIST_INTRO,
                style = MaterialTheme.typography.bodyMedium,
                color = Domovoi.colors.fgMuted,
            )
            rooms.forEach { r ->
                Spacer(Modifier.height(10.dp))
                KidsRoomRow(r, mine?.limitSec ?: KidsListenProtocol.DEFAULT_LIMIT_SEC, busy = listen.active)
            }
        }
        if (log.entries.isNotEmpty()) {
            if (rooms.isNotEmpty()) {
                Spacer(Modifier.height(14.dp))
                HorizontalDivider(color = Domovoi.colors.border)
                Spacer(Modifier.height(10.dp))
            }
            KidsListenLogSection(log)
        }
    }
}

@Composable
private fun KidsRoomRow(r: KidsListenProtocol.MineRoom, limitSec: Long, busy: Boolean) {
    val app = LocalApp.current
    val toast = LocalToast.current
    val context = LocalContext.current

    // The phone's unlock, then the start. Nothing else starts a listen-in.
    val unlock = rememberLauncherForActivityResult(ActivityResultContracts.StartActivityForResult()) { result ->
        if (result.resultCode == Activity.RESULT_OK) {
            app.kidsListen.gate.unlocked(r.roomId)
            app.kidsListen.start(r.roomId, r.name)
        } else {
            toast(KidsListenWords.UNLOCK_CANCELLED)
        }
    }
    fun askUnlock() {
        val km = context.getSystemService(KeyguardManager::class.java)
        if (km == null || !km.isDeviceSecure) {
            toast(KidsListenWords.NEEDS_A_LOCK)
            return
        }
        @Suppress("DEPRECATION")
        val intent = km.createConfirmDeviceCredentialIntent(KidsListenWords.UNLOCK_TITLE, KidsListenWords.unlockSubtitle(r.name))
        if (intent == null) toast(KidsListenWords.NEEDS_A_LOCK) else unlock.launch(intent)
    }
    // The notification permission is asked for, never required: the
    // listening screen says it all, and the service still runs.
    val notify = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { askUnlock() }
    fun afterMic() {
        if (Build.VERSION.SDK_INT >= 33 && !granted(context, Manifest.permission.POST_NOTIFICATIONS)) {
            notify.launch(Manifest.permission.POST_NOTIFICATIONS)
        } else {
            askUnlock()
        }
    }
    val mic = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { ok ->
        if (ok) afterMic() else toast(KidsListenWords.NEEDS_THE_MIC)
    }

    Row(verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f)) {
            Text(r.name, style = MaterialTheme.typography.titleSmall, color = Domovoi.colors.fg)
            Text(
                if (r.allowed) KidsListenWords.before(r.chime, limitSec) else KidsListenWords.ASK_AN_ADMIN,
                style = MaterialTheme.typography.bodySmall,
                color = Domovoi.colors.fgMuted,
            )
        }
        if (r.allowed) {
            Spacer(Modifier.width(10.dp))
            OutlinedButton(
                enabled = !busy,
                onClick = { if (granted(context, Manifest.permission.RECORD_AUDIO)) afterMic() else mic.launch(Manifest.permission.RECORD_AUDIO) },
            ) {
                Icon(Icons.Filled.Hearing, contentDescription = null, modifier = Modifier.size(16.dp))
                Spacer(Modifier.width(6.dp))
                Text(KidsListenWords.TITLE)
            }
        }
    }
}

private fun granted(context: Context, permission: String) =
    ContextCompat.checkSelfPermission(context, permission) == PackageManager.PERMISSION_GRANTED

// ── the listen log ──────────────────────────────────────────────────────

private class KidsLog(
    val entries: List<KidsListenLog.Entry>,
    val more: Boolean,
    val refresh: () -> Unit,
    val loadMore: () -> Unit,
)

/** The log's newest page, and older ones on request. Empty on a 403 (not
 *  a household adult), on an older house, and while it can't be read. */
@Composable
private fun rememberKidsLog(adminKey: Any?): KidsLog {
    val app = LocalApp.current
    val zone = ZoneId.systemDefault()
    val locale = LocalConfiguration.current.locales[0]
    val first = rememberApi(adminKey) { kidsGet(it, "/api/kids-rooms/log?limit=$PAGE") }
    val older = remember(first.data) { mutableStateListOf<KidsListenLog.Entry>() }
    var more by remember(first.data) { mutableStateOf(true) }
    val scope = rememberCoroutineScope()
    val head = first.data?.let { KidsListenLog.parse(it, zone, locale).first }.orEmpty()
    val all = head + older
    return KidsLog(all, more && all.size >= PAGE, first.refresh) {
        val last = all.lastOrNull()?.id ?: return@KidsLog
        scope.launch {
            val page = runCatching { kidsGet(app, "/api/kids-rooms/log?limit=$PAGE&before_id=$last") }.getOrNull()
                ?.let { KidsListenLog.parse(it, zone, locale).first }
            if (page == null) return@launch
            older.addAll(page)
            if (page.size < PAGE) more = false
        }
    }
}

private const val PAGE = 20

@Composable
private fun KidsListenLogSection(log: KidsLog) {
    var open by remember { mutableStateOf(false) }
    Row(verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f)) {
            Text(KidsListenWords.LOG_TITLE, style = MaterialTheme.typography.titleMedium, modifier = Modifier.semantics { heading() })
            Text(
                KidsListenWords.LOG_INTRO,
                style = MaterialTheme.typography.bodySmall,
                color = Domovoi.colors.fgMuted,
            )
        }
        TextButton(onClick = { open = !open }) { Text(if (open) "Hide" else "Show") }
    }
    if (!open) return
    log.entries.forEach { e ->
        Spacer(Modifier.height(8.dp))
        Text(e.line, style = MaterialTheme.typography.bodyMedium, color = if (e.live) Domovoi.colors.err else Domovoi.colors.fg)
        e.detail?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted) }
    }
    if (log.more) TextButton(onClick = log.loadMore) { Text("Show older") }
}

// ── the listening screen ────────────────────────────────────────────────

/**
 * Over the whole app while a listen-in runs or has just ended: one screen
 * that back can't close (End ends it; once ended, Close). Mounted once, by
 * the app shell, so it is there wherever the person is in the app, and
 * when the notification is tapped.
 */
@Composable
fun KidsListenHost() {
    val app = LocalApp.current
    val s by app.kidsListen.state.collectAsState()
    if (s.phase == ListenPhase.IDLE) return
    val muted by app.kidsListen.talkBackMuted.collectAsState()
    CallDialog(
        onDismissRequest = { if (!s.active) app.kidsListen.dismiss() },
        properties = DialogProperties(dismissOnBackPress = !s.active, dismissOnClickOutside = false, usePlatformDefaultWidth = false),
    ) {
        Box(Modifier.fillMaxSize().background(Domovoi.colors.canvas).safeDrawingPadding().padding(24.dp), contentAlignment = Alignment.Center) {
            ListeningScreen(
                s = s,
                talkBack = !muted,
                onEnd = app.kidsListen::end,
                onRenew = app.kidsListen::renew,
                onTalkBack = app.kidsListen::setTalkBack,
                onClose = app.kidsListen::dismiss,
            )
        }
    }
}

@Composable
internal fun ListeningScreen(
    s: ListenState,
    talkBack: Boolean,
    onEnd: () -> Unit,
    onRenew: () -> Unit,
    onTalkBack: (Boolean) -> Unit,
    onClose: () -> Unit,
) {
    var now by remember { mutableLongStateOf(SystemClock.elapsedRealtime()) }
    LaunchedEffect(s.phase) {
        while (s.phase == ListenPhase.LIVE) {
            now = SystemClock.elapsedRealtime()
            delay(1_000)
        }
    }
    val room = s.roomName ?: "a kids' room"
    Column(
        Modifier.widthIn(max = 460.dp).fillMaxWidth(),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(14.dp),
    ) {
        Text(
            when (s.phase) {
                ListenPhase.CONNECTING -> "Connecting to $room…"
                ListenPhase.LIVE -> KidsListenWords.listeningTo(room)
                else -> room
            },
            style = MaterialTheme.typography.headlineSmall,
            color = Domovoi.colors.fg,
            textAlign = TextAlign.Center,
            modifier = Modifier.semantics { heading() },
        )
        when (s.phase) {
            ListenPhase.LIVE -> {
                val left = s.msLeft(now)
                Text(
                    left?.let(KidsListenWords::timeLeft) ?: "",
                    fontSize = 44.sp,
                    fontWeight = FontWeight.Light,
                    color = if (s.expiring) Domovoi.colors.err else Domovoi.colors.fg,
                )
                if (s.expiring) {
                    Text(
                        KidsListenWords.EXPIRING,
                        style = MaterialTheme.typography.bodyMedium,
                        color = Domovoi.colors.err,
                        textAlign = TextAlign.Center,
                        modifier = Modifier.semantics { liveRegion = LiveRegionMode.Assertive },
                    )
                }
                s.note?.let {
                    Text(it, style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.err, textAlign = TextAlign.Center)
                }
                Text(
                    if (s.chime == false) "The chime is off for this room." else "The room heard a chime when you started.",
                    style = MaterialTheme.typography.bodySmall,
                    color = Domovoi.colors.fgMuted,
                    textAlign = TextAlign.Center,
                )
                val renewLabel = if (s.renewing) KidsListenWords.RENEWING else KidsListenWords.RENEW
                if (s.expiring) {
                    Button(onClick = onRenew, enabled = s.canRenew, modifier = Modifier.fillMaxWidth()) { Text(renewLabel) }
                } else {
                    OutlinedButton(onClick = onRenew, enabled = s.canRenew, modifier = Modifier.fillMaxWidth()) { Text(renewLabel) }
                }
                OutlinedButton(onClick = { onTalkBack(!talkBack) }, modifier = Modifier.fillMaxWidth()) {
                    Icon(if (talkBack) Icons.Filled.Mic else Icons.Filled.MicOff, contentDescription = null, modifier = Modifier.size(16.dp))
                    Spacer(Modifier.width(6.dp))
                    Text(if (talkBack) KidsListenWords.MUTE_TALK_BACK else KidsListenWords.TALK_BACK)
                }
                Text(
                    if (talkBack) KidsListenWords.TALK_BACK_ON else KidsListenWords.TALK_BACK_OFF,
                    style = MaterialTheme.typography.bodySmall,
                    color = if (talkBack) Domovoi.colors.fg else Domovoi.colors.fgMuted,
                )
                EndButton(onEnd)
            }
            ListenPhase.CONNECTING -> {
                Text("Asking the house…", style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fgMuted)
                EndButton(onEnd)
            }
            else -> {
                Text(
                    s.message ?: KidsListenWords.ENDED,
                    style = MaterialTheme.typography.bodyLarge,
                    color = if (s.failed) Domovoi.colors.err else Domovoi.colors.fg,
                    textAlign = TextAlign.Center,
                    modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                )
                Button(onClick = onClose, modifier = Modifier.fillMaxWidth()) { Text("Close") }
            }
        }
    }
}

@Composable
private fun EndButton(onEnd: () -> Unit) {
    Button(
        onClick = onEnd,
        modifier = Modifier.fillMaxWidth(),
        colors = ButtonDefaults.buttonColors(containerColor = Domovoi.colors.err, contentColor = Color.White),
    ) {
        Icon(Icons.Filled.CallEnd, contentDescription = null, modifier = Modifier.size(16.dp))
        Spacer(Modifier.width(6.dp))
        Text("End")
    }
}
