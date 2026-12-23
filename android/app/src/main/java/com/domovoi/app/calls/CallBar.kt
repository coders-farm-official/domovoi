package com.domovoi.app.calls

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.WindowInsetsSides
import androidx.compose.foundation.layout.only
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import com.domovoi.app.ui.theme.Domovoi

/**
 * The app's own Hang up, over every screen while a call is on: the
 * notification may be off or swiped away. A tap elsewhere opens the call.
 */
@Composable
internal fun CallBar(calls: CallsController, topInset: Boolean = true) {
    val context = LocalContext.current
    Row(
        Modifier
            .fillMaxWidth()
            .background(Domovoi.colors.canvas)
            .background(Domovoi.colors.brandSoft)
            .clickable(onClickLabel = "open the call") { CallActivity.show(context) }
            .then(if (topInset) Modifier.statusBarsPadding() else Modifier)
            // Landscape: clear of a side navigation bar or cutout.
            .windowInsetsPadding(WindowInsets.safeDrawing.only(WindowInsetsSides.Horizontal))
            .padding(horizontal = 16.dp, vertical = 6.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Column(Modifier.weight(1f)) {
            Text("Call in progress", style = MaterialTheme.typography.titleSmall, color = Domovoi.colors.fg)
            if (!CallNotifier.canShowLive(context)) {
                Text(LEAVING_ENDS_CALL, style = MaterialTheme.typography.labelSmall, color = Domovoi.colors.fgMuted)
            }
        }
        Button(
            onClick = { calls.hangUp() },
            colors = ButtonDefaults.buttonColors(containerColor = Domovoi.colors.err),
        ) { Text("Hang up") }
    }
}
