package com.domovoi.app.ui.screens.music

import com.domovoi.app.net.DomovoiJson
import com.domovoi.app.ui.screens.satellites.RoomsDoc
import org.junit.Assert.assertEquals
import org.junit.Test

/** The cast menu lists real rooms only (MusicScreen's room list). */
class CastRoomsTest {
    @Test fun noRoomReportedMeansNoRoomOffered() {
        // Before 2026-10-01 an empty now-playing became listOf("kitchen"): a
        // phantom room in the cast menu and the "play in room" pickers.
        assertEquals(emptyList<String>(), castRooms(emptyList()))
    }

    @Test fun theRoomsAreTheOnesTheServerReported() {
        val rows = listOf(NowPlayingRoom("office"), NowPlayingRoom("den"), NowPlayingRoom("office"), NowPlayingRoom(""))
        assertEquals(listOf("office", "den"), castRooms(rows))
    }

    // MUS-17/21: a room with no device connected is no place to play.
    @Test fun roomsWithNoDeviceConnectedAreNotOffered() {
        val doc = DomovoiJson.decodeFromString(
            RoomsDoc.serializer(),
            """{"rooms":[
                {"room_id":"kitchen","satellites":[{"satellite_id":"kitchen","connected":false},{"satellite_id":"kitchen_2","connected":true}]},
                {"room_id":"office","satellites":[{"satellite_id":"office","connected":false}]},
                {"room_id":"den","satellites":[]}
            ]}""",
        )
        val offline = offlineRooms(doc)
        assertEquals(setOf("office", "den"), offline)
        assertEquals(listOf("kitchen", "attic"), playableRooms(listOf("kitchen", "office", "den", "attic"), offline))
        // Every room offline: nothing to play in.
        assertEquals(emptyList<String>(), playableRooms(listOf("office", "den"), offline))
    }

    @Test fun withoutTheServersWordNoRoomIsLeftOut() {
        assertEquals(emptySet<String>(), offlineRooms(null))
        assertEquals(listOf("office"), playableRooms(listOf("office"), offlineRooms(null)))
    }

    @Test fun anOfflineRoomsCardSaysWhy() {
        assertEquals("office is offline: no device there is connected, so nothing can play", roomOfflineLine("office"))
    }
}
