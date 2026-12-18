package com.domovoi.app.ui.screens.satellites

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** The phone drop-in dialog names the room as the house shows it
 *  (Testing K-1): "Bench Room", not its id "bench". */
class DropinRoomTitleTest {
    @Test fun theRoomsNameNotItsId() {
        assertEquals("Bench Room", dropinRoomTitle("bench", "Bench Room"))
        assertEquals("Bench Room", dropinRoomTitle("bench", "  Bench Room "))
    }

    @Test fun theIdOnlyWhenNoNameIsKnown() {
        assertEquals("living room", dropinRoomTitle("living_room", null))
        assertEquals("living room", dropinRoomTitle("living_room", " "))
    }

    @Test fun theDialogUsesTheTitle() {
        val repo = java.io.File(System.getProperty("domovoi.repo.dir") ?: error("domovoi.repo.dir is not set"))
        val src = java.io.File(repo, "android/app/src/main/java/com/domovoi/app/ui/screens/satellites/PhoneDropinCall.kt").readText()
        assertTrue(src.contains("roomTitle = dropinRoomTitle(s.room_id, roomName)"))
        assertTrue(!src.contains("roomId.replace('_', ' '),\n"))
    }
}
