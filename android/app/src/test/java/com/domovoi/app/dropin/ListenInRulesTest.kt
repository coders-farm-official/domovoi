package com.domovoi.app.dropin

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** R8-ANDROID-UI-B-2: a kids' listen-in ends on a server switch and in room mode. */
class ListenInRulesTest {
    private val home = "http://192.168.1.20:6369"

    @Test fun aServerSwitchOrForgetEndsIt() {
        assertTrue(ListenInRules.mustEndOnServerChange(true, home, "http://10.0.0.5:6369"))
        assertTrue(ListenInRules.mustEndOnServerChange(true, home, ""))
    }

    @Test fun theSameServerOrNothingRunningEndsNothing() {
        assertFalse(ListenInRules.mustEndOnServerChange(true, home, "$home/"))
        assertFalse(ListenInRules.mustEndOnServerChange(false, home, "http://10.0.0.5:6369"))
    }

    @Test fun roomModeEndsItOnlyWhileItRuns() {
        assertTrue(ListenInRules.mustEndInRoomMode(true, true))
        assertFalse(ListenInRules.mustEndInRoomMode(true, false))
        assertFalse(ListenInRules.mustEndInRoomMode(false, true))
    }
}
