package com.domovoi.app.ui.components

import android.Manifest
import android.content.Context
import androidx.compose.runtime.Composable
import androidx.compose.ui.platform.LocalContext
import androidx.core.app.ActivityCompat
import com.domovoi.app.LocalToast
import com.domovoi.app.ui.screens.assistant.activity

/*
 * After Android has refused a permission for good ("don't ask again", or
 * refused twice) it answers the next ask at once and shows nothing, so a
 * button that only asks would do nothing. These send the person to the
 * app's page in Android's settings instead.
 */

/**
 * Whether to point at the settings after an ask that left [missing] (what is
 * still not held, and still wanted): when Android has no reason left to show
 * for any of them ([canExplain]), it may not ask again. That is also what a
 * first question closed without an answer looks like, so the words
 * ([permissionOffBody]) only say what to do if Android doesn't ask.
 */
internal fun pointToSettings(missing: List<String>, canExplain: (String) -> Boolean): Boolean =
    missing.isNotEmpty() && missing.none(canExplain)

/** [pointToSettings] for this screen; without an activity, no. */
internal fun pointToSettings(context: Context, missing: List<String>): Boolean {
    val activity = context.activity() ?: return false
    return pointToSettings(missing) { ActivityCompat.shouldShowRequestPermissionRationale(activity, it) }
}

/** Why, and where in the app's settings, for the media permissions still
 *  [missing]: only what is off is named. */
internal fun permissionOffBody(sdk: Int, missing: List<String>): String {
    // Before Android 13 one permission covers all three.
    val audio = Manifest.permission.READ_MEDIA_AUDIO in missing
    val images = Manifest.permission.READ_MEDIA_IMAGES in missing
    val videos = Manifest.permission.READ_MEDIA_VIDEO in missing
    val what = when {
        sdk < 33 -> "photos, videos and music"
        audio -> "music"
        images && videos -> "photos and videos"
        videos -> "videos"
        else -> "photos"
    }
    val where = when {
        sdk < 33 -> "Storage (or Files and media)"
        audio -> "Music and audio"
        else -> "Photos and videos"
    }
    return "Domovoi isn't allowed to see your $what. If Android doesn't ask you, open the app's settings, " +
        "then Permissions, then $where, and allow it."
}

/** The dialog with the way to the settings. */
@Composable
internal fun PermissionOffDialog(body: String, onDismiss: () -> Unit) {
    val context = LocalContext.current
    val toast = LocalToast.current
    ConfirmDialog(
        title = "permission is off",
        body = body,
        confirmLabel = "open settings",
        onConfirm = {
            onDismiss()
            if (!openAppSettings(context)) toast("could not open the app's settings")
        },
        onDismiss = onDismiss,
    )
}
