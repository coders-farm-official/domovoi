package com.domovoi.app.calls

/*
 * A call with no Hang up in the shade ends when the app leaves the screen. A
 * file picker, camera or share menu the app opened itself covers the app for
 * a moment, so it gets a bounded grace. Pure, so it is unit-tested.
 */

/** The longest such a call is kept while the app's own picker is up. */
const val PICKER_GRACE_MS = 120_000L

private val PICKER_ACTIONS = setOf(
    // Files, folders, contacts.
    "android.intent.action.GET_CONTENT",
    "android.intent.action.OPEN_DOCUMENT",
    "android.intent.action.OPEN_DOCUMENT_TREE",
    "android.intent.action.CREATE_DOCUMENT",
    "android.intent.action.PICK",
    // The photo picker, in its three spellings.
    "android.provider.action.PICK_IMAGES",
    "androidx.activity.result.contract.action.PICK_IMAGES",
    "com.google.android.gms.provider.action.PICK_IMAGES",
    // A camera.
    "android.media.action.IMAGE_CAPTURE",
    "android.media.action.VIDEO_CAPTURE",
    // The share menu.
    "android.intent.action.CHOOSER",
    "android.intent.action.SEND",
    "android.intent.action.SEND_MULTIPLE",
)

/** Whether an intent with [action] opens a picker, a camera or a share menu. */
fun opensPicker(action: String?): Boolean = action in PICKER_ACTIONS

/** Holds from the moment the app opens a picker until it is back in front,
 *  never longer than [PICKER_GRACE_MS], and not with the screen off. [now] is a clock that only
 *  goes forward. */
class PickerGrace(private val now: () -> Long) {
    @Volatile private var until: Long? = null

    /** The app started something with [action]. [onScreen]: one of its
     *  screens shows. Off screen nothing is granted, so a late start can
     *  never add time. */
    fun opened(action: String?, onScreen: Boolean) {
        if (onScreen && opensPicker(action)) until = now() + PICKER_GRACE_MS
    }

    /** The app is in front again. */
    fun back() {
        until = null
    }

    fun holds(screenOn: Boolean = true): Boolean = screenOn && until?.let { now() < it } == true
}
