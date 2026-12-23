package com.domovoi.app.ui.shell

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.DialogProperties
import com.domovoi.app.LocalApp
import com.domovoi.app.calls.CallDialog
import com.domovoi.app.calls.CallNotifier
import com.domovoi.app.ui.theme.Domovoi

/**
 * The blocking refresh (owner decision core-0133): while the phone stops
 * being a person's ("not me", someone else's now, or the house said so),
 * every screen and cache is rebuilt behind this. A full-screen dialog of
 * its own window, so nothing underneath takes a touch, the back button or
 * the screen reader's focus until it comes down (AppContainer.identityRefresh).
 */
@Composable
internal fun IdentityRefreshCover(line: String) {
    // The phone may be changing hands: a call with no Hang up in the shade
    // ends here. One that goes on has its Hang up bar in this window.
    val calls = LocalApp.current.calls
    val context = LocalContext.current
    val inCall by calls.callLive.collectAsState(initial = false)
    LaunchedEffect(inCall) {
        if (inCall && !CallNotifier.canShowLive(context)) calls.hangUp()
    }
    CallDialog(
        onDismissRequest = {},
        properties = DialogProperties(
            dismissOnBackPress = false,
            dismissOnClickOutside = false,
            usePlatformDefaultWidth = false,
        ),
    ) {
        Surface(color = Domovoi.colors.canvas, modifier = Modifier.fillMaxSize()) {
            Column(
                Modifier.fillMaxSize().padding(24.dp),
                verticalArrangement = Arrangement.Center,
                horizontalAlignment = Alignment.CenterHorizontally,
            ) {
                CircularProgressIndicator(modifier = Modifier.size(28.dp), strokeWidth = 3.dp, color = Domovoi.colors.brand)
                Box(Modifier.size(16.dp))
                Text(
                    line,
                    style = MaterialTheme.typography.titleMedium,
                    color = Domovoi.colors.fg,
                    textAlign = TextAlign.Center,
                    modifier = Modifier.semantics { heading() },
                )
            }
        }
    }
}
