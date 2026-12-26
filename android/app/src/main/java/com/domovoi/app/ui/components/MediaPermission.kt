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
    /** Counts the returns to the screen after which a list already read may
     *  be out of date ([listIsStale]): re-read it in place. */
    val stale: Int,
    val ask: () -> Unit,
)

/** What one look at the permissions found. */
internal data class MediaRead(val readable: Boolean, val onlySelected: Boolean)

/**
 * Whether a list read while things stood as [before] may be wrong [now], back
 * on the screen: what may be read has changed, or it is a selection, which the
 * person can change in Android's settings without any permission changing.
 */
internal fun listIsStale(before: MediaRead, now: MediaRead): Boolean =
    now.readable && (now != before || now.onlySelected)

/**
 * [MediaPermission] for [permission] (null: nothing needed), re-read on each
 * return to the screen, so an answer given on another screen or in Android's
 * settings counts. An ask Android may have answered by itself shows the way
 * to the settings (PermissionOff.kt).
 */
@Composable
internal fun rememberMediaPermission(permission: String?): MediaPermission {
    val context = LocalContext.current
    fun read(): MediaRead =
        if (permission == null) MediaRead(readable = true, onlySelected = false)
        else MediaRead(LocalMedia.hasPermission(context, permission), LocalMedia.onlySelected(context, permission))

    var state by remember(permission) { mutableStateOf(read()) }
    var asked by remember { mutableIntStateOf(0) }
    var stale by remember { mutableIntStateOf(0) }
    var off by remember(permission) { mutableStateOf(false) }
    val launcher = rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) {
        state = read()
        asked++
        if (permission != null && !state.readable) off = pointToSettings(context, listOf(permission))
    }
    LifecycleResumeEffect(permission) {
        val now = read()
        if (listIsStale(state, now)) stale++
        state = now
        if (now.readable) off = false
        onPauseOrDispose {}
    }
    if (off && permission != null) {
        PermissionOffDialog(permissionOffBody(Build.VERSION.SDK_INT, listOf(permission))) { off = false }
    }
    return MediaPermission(state.readable, state.onlySelected, asked, stale) {
        if (permission != null) launcher.launch(LocalMedia.permissionsToAsk(Build.VERSION.SDK_INT, permission))
    }
}
