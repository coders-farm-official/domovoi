package com.domovoi.app.ui.screens.settings

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Checkbox
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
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
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import com.domovoi.app.LocalApp
import com.domovoi.app.data.ServerCredentials
import com.domovoi.app.net.AdminSession
import com.domovoi.app.net.HouseholdLock
import com.domovoi.app.net.LocalSharedScreen
import com.domovoi.app.ui.theme.Domovoi
import kotlinx.coroutines.launch

/*
 * "Sign in as admin" in place of a refusal that needs an admin (core-0204):
 * the dashboard answers such a 403 with its sign-in prompt and sends the
 * action again; the phone does the same with its own admin sign-in (1.5.0,
 * net/AdminSession.kt): the password, or today's kept admin behind the
 * fingerprint or face. Never offered where the phone can't sign in as admin
 * (a shared screen, room mode, no server): there only the refusal shows.
 */

/** The button's words. */
const val SIGN_IN_AS_ADMIN = "Sign in as admin"

/** Whether this phone can sign in as admin at all here. */
internal fun phoneAdminAvailable(shared: Boolean, roomMode: Boolean, server: String): Boolean =
    !shared && !roomMode && server.isNotBlank()

/** How this phone stands as admin for [server] now. */
internal enum class AdminStanding { Live, Kept, SignedOut }

internal fun adminStanding(state: AdminSession.State, server: String): AdminStanding {
    val here = ServerCredentials.normalize(server)
    return when (state) {
        is AdminSession.State.SignedIn -> if (ServerCredentials.normalize(state.server) == here) AdminStanding.Live else AdminStanding.SignedOut
        is AdminSession.State.Kept -> if (ServerCredentials.normalize(state.server) == here) AdminStanding.Kept else AdminStanding.SignedOut
        AdminSession.State.SignedOut -> AdminStanding.SignedOut
    }
}

/** [phoneAdminAvailable] for the active server, as it changes. */
@Composable
internal fun rememberPhoneAdminAvailable(): Boolean {
    val app = LocalApp.current
    val shared = LocalSharedScreen.current
    val server by app.prefs.serverUrl.collectAsState()
    return phoneAdminAvailable(shared, HouseholdLock.roomModeActive, server)
}

/**
 * "Sign in as admin", then [onSignedIn] (the refused action, sent again).
 * Signed out: the admin password in a dialog, with "keep admin today" where
 * the phone can. Admin kept today: the fingerprint or face. Already signed
 * in: [onSignedIn] at once. Nothing at all where the phone can't sign in
 * as admin ([phoneAdminAvailable]).
 */
@Composable
internal fun SignInAsAdminButton(
    enabled: Boolean = true,
    label: String = SIGN_IN_AS_ADMIN,
    onSignedIn: () -> Unit,
) {
    val app = LocalApp.current
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val state by app.admin.state.collectAsState()
    val server by app.prefs.serverUrl.collectAsState()
    if (!rememberPhoneAdminAvailable()) return
    var asking by remember { mutableStateOf(false) }
    var busy by remember { mutableStateOf(false) }
    var problem by remember { mutableStateOf<String?>(null) }
    // The fingerprint or face prompt shows over this screen.
    DisposableEffect(context) {
        app.adminLocker.promptHost = context
        onDispose { if (app.adminLocker.promptHost === context) app.adminLocker.promptHost = null }
    }
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        OutlinedButton(enabled = enabled && !busy, onClick = {
            problem = null
            when (adminStanding(state, server)) {
                AdminStanding.Live -> onSignedIn()
                AdminStanding.Kept -> {
                    busy = true
                    scope.launch {
                        when (val r = app.admin.resume()) {
                            AdminSession.SignIn.Ok -> onSignedIn()
                            is AdminSession.SignIn.Refused -> problem = r.reason
                        }
                        busy = false
                    }
                }
                AdminStanding.SignedOut -> asking = true
            }
        }) { Text(label) }
        problem?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.warn) }
    }
    if (asking) {
        AdminPasswordDialog(onDismiss = { asking = false }) {
            asking = false
            onSignedIn()
        }
    }
}

/** The admin password, as Settings → Admin on this phone asks it. */
@Composable
internal fun AdminPasswordDialog(onDismiss: () -> Unit, onSignedIn: () -> Unit) {
    val app = LocalApp.current
    val scope = rememberCoroutineScope()
    val canKeep = app.admin.canKeepToday
    var password by remember { mutableStateOf("") }
    var keep by remember { mutableStateOf(true) }
    var busy by remember { mutableStateOf(false) }
    var problem by remember { mutableStateOf<String?>(null) }
    AlertDialog(
        onDismissRequest = { if (!busy) onDismiss() },
        containerColor = Domovoi.colors.raised,
        title = { Text(SIGN_IN_AS_ADMIN, style = MaterialTheme.typography.titleMedium) },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(
                    "Type the admin password. It isn't kept on this phone.",
                    style = MaterialTheme.typography.bodyMedium,
                    color = Domovoi.colors.fg,
                )
                OutlinedTextField(
                    value = password,
                    onValueChange = { password = it },
                    label = { Text("admin password") },
                    singleLine = true,
                    visualTransformation = PasswordVisualTransformation(),
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password),
                    enabled = !busy,
                    modifier = Modifier.fillMaxWidth(),
                )
                if (canKeep) {
                    Row(
                        Modifier.fillMaxWidth().heightIn(min = 44.dp)
                            .toggleable(value = keep, role = Role.Checkbox, enabled = !busy) { keep = it },
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Checkbox(checked = keep, onCheckedChange = null)
                        Text(
                            "Keep admin on this phone today (fingerprint or face)",
                            style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fg,
                            modifier = Modifier.padding(start = 8.dp),
                        )
                    }
                }
                problem?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.warn) }
            }
        },
        confirmButton = {
            Button(enabled = !busy && password.isNotEmpty(), onClick = {
                val pw = password
                password = ""
                busy = true
                problem = null
                scope.launch {
                    when (val r = app.admin.signIn(pw, adminLabel())) {
                        is AdminSession.SignIn.Refused -> problem = r.reason
                        AdminSession.SignIn.Ok -> {
                            // Not kept for the day is no reason not to go on:
                            // the hour's sign-in is enough for this.
                            if (keep && canKeep) app.admin.keepToday(adminLabel())
                            onSignedIn()
                        }
                    }
                    busy = false
                }
            }) { Text(if (busy) "signing in…" else "sign in") }
        },
        dismissButton = {
            TextButton(enabled = !busy, onClick = onDismiss) { Text("cancel", color = Domovoi.colors.fgMuted) }
        },
    )
}
