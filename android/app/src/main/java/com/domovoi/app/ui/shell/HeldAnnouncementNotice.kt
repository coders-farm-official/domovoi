package com.domovoi.app.ui.shell

import androidx.compose.material3.AlertDialog
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import com.domovoi.app.LocalApp
import com.domovoi.app.alerts.HeldAnnouncements
import com.domovoi.app.ui.theme.Domovoi
import kotlinx.coroutines.delay

internal const val HELD_NOTICE_DISMISS = "dismiss"

/** Asks about announcements held for a call while the app is on screen, and
 *  shows one that was not said, in the server's words, until dismissed. */
@Composable
internal fun HeldAnnouncementNotice() {
    val app = LocalApp.current
    val serverUrl by app.prefs.serverUrl.collectAsState()
    val lines by app.heldAnnouncements.lines.collectAsState()
    val server = app.activeServerScope()
    val waiting = lines.filter { it.notice == null && it.isFrom(server) }.map { it.ref }
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    LaunchedEffect(serverUrl, waiting) {
        if (waiting.isEmpty() || serverUrl.isBlank()) return@LaunchedEffect
        lifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) {
            do {
                app.heldAnnouncements.poll(app.api, serverUrl, server)
                if (!app.heldAnnouncements.keepAsking(server)) break
                delay(HeldAnnouncements.POLL_MS)
            } while (true)
        }
    }
    val line = app.heldAnnouncements.notice(lines, server) ?: return
    AlertDialog(
        // A tap outside or Back leaves it: it stays until dismissed.
        onDismissRequest = {},
        containerColor = Domovoi.colors.raised,
        text = { Text(line.notice.orEmpty(), style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fg) },
        confirmButton = {
            TextButton(onClick = { app.heldAnnouncements.dismiss(line.ref) }) {
                Text(HELD_NOTICE_DISMISS, color = Domovoi.colors.brand)
            }
        },
    )
}
