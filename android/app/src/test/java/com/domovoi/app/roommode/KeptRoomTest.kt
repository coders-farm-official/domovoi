package com.domovoi.app.roommode

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** RM-06: a room kept on leaving room mode is offered again. */
class KeptRoomTest {
    @Test fun aKeptRoomIsOfferedFirst() {
        assertEquals(SetupStep.KEPT, firstSetupStep(hasKept = true, payload = null))
        assertEquals(SetupStep.KEPT, firstSetupStep(hasKept = true, payload = " "))
        assertEquals(SetupStep.EXPLAIN, firstSetupStep(hasKept = false, payload = null))
    }

    @Test fun aRoomCodeTheLinkBroughtWins() {
        assertEquals(SetupStep.EXPLAIN, firstSetupStep(hasKept = true, payload = "domovoi-room:?core=http://192.168.1.20:6370"))
    }

    @Test fun theOfferSaysTheRoomsName() {
        assertEquals("Back to the Kitchen?", RoomStatusText.keptTitle("Kitchen"))
        assertEquals("Go back to the Kitchen", RoomStatusText.keptBack("Kitchen"))
        assertEquals("Back to this room?", RoomStatusText.keptTitle(null))
        assertTrue(RoomStatusText.keptBody("Kitchen").startsWith("This phone kept the Kitchen"))
    }
}
