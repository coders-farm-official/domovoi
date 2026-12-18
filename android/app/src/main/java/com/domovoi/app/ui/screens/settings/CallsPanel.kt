package com.domovoi.app.ui.screens.settings

import android.Manifest
import android.content.pm.PackageManager
import android.os.Build
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.toggleable
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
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
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import com.domovoi.app.LocalApp
import com.domovoi.app.calls.CallNotifier
import com.domovoi.app.calls.CallsApi
import com.domovoi.app.calls.CallsMe
import com.domovoi.app.calls.CallsText
import com.domovoi.app.net.ApiException
import com.domovoi.app.net.LocalSharedScreen
import com.domovoi.app.ui.theme.Domovoi
import kotlinx.coroutines.launch

/**
 * Settings → Household → Calls (1.6.0): "Ring this phone at home" (opt-in,
 * this phone), and the person's own choices at the house: "Rooms can ring
 * me", "Don't ring me", and the phones that ring for them. Not offered on a
 * shared screen.
 */
@Composable
internal fun CallsPanel() {
    val app = LocalApp.current
    val context = LocalContext.current
    val shared = LocalSharedScreen.current
    val scope = rememberCoroutineScope()
    val calls = app.calls
    val on by calls.ringAtHome.collectAsState()
    val status by calls.status.collectAsState()
    val token by app.prefs.deviceToken.collectAsState()
    var busy by remember { mutableStateOf(false) }
    var line by remember { mutableStateOf<String?>(null) }
    var me by remember { mutableStateOf<CallsMe?>(null) }
    var meLine by remember { mutableStateOf<String?>(null) }
    var notificationsOff by remember { mutableStateOf(!CallNotifier.canRing(context)) }

    fun turnOn() {
        busy = true
        line = null
        scope.launch {
            line = runCatching { calls.turnOn() }.getOrElse { "Couldn't set up calls: ${it.message}" }
            busy = false
            notificationsOff = !CallNotifier.canRing(context)
        }
    }

    val askNotifications = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { _ ->
        turnOn()
    }

    LaunchedEffect(token, shared) {
        if (shared || token.isNullOrBlank()) return@LaunchedEffect
        me = try {
            calls.me()
        } catch (e: ApiException) {
            meLine = when (CallsApi.refusalCode(e)) {
                "not_claimed" -> CallsText.NOT_CLAIMED
                "guest" -> CallsText.GUEST
                "device_key_required" -> CallsText.DEVICE_KEY
                else -> "Couldn't read your calls settings from the house."
            }
            null
        } catch (e: Exception) {
            meLine = "Couldn't reach the house to read your calls settings."
            null
        }
    }

    fun save(roomsCanRing: Boolean? = null, doNotRing: String? = null) {
        busy = true
        scope.launch {
            try {
                me = calls.saveMe(roomsCanRing, doNotRing)
                meLine = null
            } catch (e: Exception) {
                meLine = "Couldn't save that: the house didn't answer."
            }
            busy = false
        }
    }

    LazyColumn(
        Modifier.fillMaxSize(),
        contentPadding = PaddingValues(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        item {
            PanelCard(CallsText.RING_AT_HOME, CallsText.RING_AT_HOME_SUB) {
                when {
                    shared -> Muted(CallsText.SHARED_SCREEN)
                    token.isNullOrBlank() -> Muted(CallsText.NOT_PAIRED)
                    else -> Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        Row(
                            Modifier.fillMaxWidth().heightIn(min = 44.dp).toggleable(value = on, enabled = !busy, role = Role.Switch) { want ->
                                if (!want) {
                                    busy = true
                                    scope.launch {
                                        calls.turnOff()
                                        line = null
                                        busy = false
                                    }
                                } else if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
                                    ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) !=
                                    PackageManager.PERMISSION_GRANTED
                                ) {
                                    askNotifications.launch(Manifest.permission.POST_NOTIFICATIONS)
                                } else {
                                    turnOn()
                                }
                            },
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Switch(checked = on, onCheckedChange = null, enabled = !busy)
                            Text(if (on) "on" else "off", style = MaterialTheme.typography.labelLarge,
                                color = Domovoi.colors.fg, modifier = Modifier.padding(start = 10.dp))
                        }
                        (line ?: status?.takeIf { on })?.let { Muted(it) }
                        if (on && notificationsOff) Warn(CallsText.NOTIFICATIONS_OFF)
                    }
                }
            }
        }
        // "Ring this phone when I'm away" (C2b): only where away calling can
        // work at all (the house says so, and this app carries the audio).
        if (!shared && !token.isNullOrBlank() && calls.awayCallingShown) {
            item {
                PanelCard(CallsText.RING_AWAY, CallsText.RING_AWAY_SUB) {
                    val away by calls.ringWhenAway.collectAsState()
                    Row(
                        Modifier.fillMaxWidth().heightIn(min = 44.dp).toggleable(value = away, enabled = !busy, role = Role.Switch) { want ->
                            busy = true
                            scope.launch {
                                line = calls.setRingWhenAway(want)
                                busy = false
                            }
                        },
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Switch(checked = away, onCheckedChange = null, enabled = !busy)
                        Text(if (away) "on" else "off", style = MaterialTheme.typography.labelLarge,
                            color = Domovoi.colors.fg, modifier = Modifier.padding(start = 10.dp))
                    }
                }
            }
        }
        if (!shared && !token.isNullOrBlank()) {
            item {
                PanelCard("When rooms can ring you", "Your choices at the house, for all your phones.") {
                    val m = me
                    if (m == null) {
                        Muted(meLine ?: "Reading…")
                        return@PanelCard
                    }
                    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        Text(m.status(), style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fg)
                        Row(
                            Modifier.fillMaxWidth().heightIn(min = 44.dp)
                                .toggleable(value = m.roomsCanRing, enabled = !busy, role = Role.Switch) { save(roomsCanRing = it) },
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Switch(checked = m.roomsCanRing, onCheckedChange = null, enabled = !busy)
                            Text("Rooms can ring me", style = MaterialTheme.typography.bodyMedium,
                                color = Domovoi.colors.fg, modifier = Modifier.padding(start = 10.dp))
                        }
                        Text("Don't ring me", style = MaterialTheme.typography.labelLarge, color = Domovoi.colors.fg)
                        if (m.dndChoice == "now") Muted("On for now${m.doNotRingUntil?.let { ", until $it" } ?: ""}.")
                        CallsText.DND_CHOICES.forEach { (value, label) ->
                            Row(
                                Modifier.fillMaxWidth().heightIn(min = 40.dp)
                                    .selectable(selected = m.dndChoice == value, enabled = !busy, role = Role.RadioButton) {
                                        save(doNotRing = value)
                                    },
                                verticalAlignment = Alignment.CenterVertically,
                            ) {
                                RadioButton(selected = m.dndChoice == value, onClick = null, enabled = !busy)
                                Text(label, style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fg,
                                    modifier = Modifier.padding(start = 8.dp))
                            }
                        }
                        Text("Phones that ring for you", style = MaterialTheme.typography.labelLarge, color = Domovoi.colors.fg)
                        if (m.phones.isEmpty()) Muted("No phone is yours yet.")
                        m.phones.forEach { p ->
                            val name = (p.name ?: "a phone") + if (p.deviceId == m.thisDevice) " (this phone)" else ""
                            Muted(if (p.canRing) name else "$name · can't ring: ${CallsText.whyNot(p.whyNot)}")
                        }
                        meLine?.let { Warn(it) }
                    }
                }
            }
        }
    }
}

@Composable
private fun Muted(text: String) {
    Text(text, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted)
}

@Composable
private fun Warn(text: String) {
    Text(text, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.warn)
}
