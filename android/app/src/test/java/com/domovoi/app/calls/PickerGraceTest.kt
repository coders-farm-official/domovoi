package com.domovoi.app.calls

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** The bounded grace a call with no notification gets for the app's own
 *  picker, camera or share menu. */
class PickerGraceTest {
    private var now = 1_000_000L
    private val grace = PickerGrace { now }
    private val pick = "android.intent.action.GET_CONTENT"

    /** What the controller asks once the app is off screen. */
    private fun ends() = callUnseen(screens = 0, hangUpInShade = false, inPicker = grace.holds())

    @Test fun pickersCamerasAndShareMenusCount() {
        for (a in listOf(
            "android.intent.action.GET_CONTENT", "android.intent.action.OPEN_DOCUMENT",
            "android.intent.action.OPEN_DOCUMENT_TREE", "android.intent.action.CREATE_DOCUMENT",
            "android.intent.action.PICK", "android.provider.action.PICK_IMAGES",
            "androidx.activity.result.contract.action.PICK_IMAGES",
            "com.google.android.gms.provider.action.PICK_IMAGES",
            "android.media.action.IMAGE_CAPTURE", "android.media.action.VIDEO_CAPTURE",
            "android.intent.action.CHOOSER", "android.intent.action.SEND",
            "android.intent.action.SEND_MULTIPLE",
        )) assertTrue(a, opensPicker(a))
    }

    @Test fun leavingForAnythingElseGetsNoGrace() {
        for (a in listOf(null, "android.intent.action.VIEW", "android.intent.action.DIAL", "com.domovoi.app.calls.SHOW")) {
            grace.opened(a, onScreen = true)
            assertTrue("$a", ends())
        }
    }

    @Test fun aPickerKeepsTheCallForTwoMinutesAndNoLonger() {
        grace.opened(pick, onScreen = true)
        assertFalse(ends())
        now += PICKER_GRACE_MS - 1
        assertFalse(ends())
        now += 1
        assertTrue(ends())
    }

    @Test fun aLockedPhoneGetsNoGrace() {
        grace.opened(pick, onScreen = true)
        assertTrue(callUnseen(screens = 0, hangUpInShade = false, inPicker = grace.holds(screenOn = false)))
    }

    @Test fun theGraceIsOverOnceTheAppIsBack() {
        grace.opened(pick, onScreen = true)
        grace.back()
        assertTrue("leaving again right after ends the call", ends())
    }

    @Test fun aStartFromOffScreenAddsNoTime() {
        grace.opened(pick, onScreen = false)
        assertTrue(ends())
        grace.opened(pick, onScreen = true)
        now += PICKER_GRACE_MS - 1
        // A download that finishes now asks for a share menu.
        grace.opened("android.intent.action.CHOOSER", onScreen = false)
        now += 1
        assertTrue(ends())
    }
}
