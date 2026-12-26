package com.domovoi.app.ui.components

import android.os.Build
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalContext
import androidx.lifecycle.compose.LifecycleResumeEffect
import com.domovoi.app.data.LocalMedia

/** A screen's view of one media permission. */
internal class MediaPermission(
    /** The media can be read (all of it, or what the person selected). */
    val readable: Boolean,
    /** Readable only through a selection: offer to ask again. */
    val onlySelected: Boolean,
    /** How often the person has answered an ask: a key to re-list on, since a
     *  new selection changes nothing else. */
    val asked: Int,
    val ask: () -> Unit,
)

/**
 * [MediaPermission] for [permission] (null: nothing needed), re-read on each
 * return to the screen, so an answer given on another screen or in Android's
 * settings counts.
 */
@Composable
internal fun rememberMediaPermission(permission: String?): MediaPermission {
    val context = LocalContext.current
    fun read(): Pair<Boolean, Boolean> =
        if (permission == null) true to false
        else LocalMedia.hasPermission(context, permission) to LocalMedia.onlySelected(context, permission)

    var state by remember(permission) { mutableStateOf(read()) }
    var asked by remember { mutableIntStateOf(0) }
    val launcher = rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) {
        state = read()
        asked++
    }
    LifecycleResumeEffect(permission) {
        state = read()
        onPauseOrDispose {}
    }
    return MediaPermission(state.first, state.second, asked) {
        if (permission != null) launcher.launch(LocalMedia.permissionsToAsk(Build.VERSION.SDK_INT, permission))
    }
}
