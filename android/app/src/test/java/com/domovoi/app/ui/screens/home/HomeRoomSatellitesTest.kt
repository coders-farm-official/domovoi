package com.domovoi.app.ui.screens.home

import com.domovoi.app.ui.screens.satellites.RoomInfo
import com.domovoi.app.ui.screens.satellites.RoomSat
import com.domovoi.app.ui.screens.satellites.SatDeviceRef
import org.junit.Assert.assertEquals
import org.junit.Test

/** Home's room cards (1.5.0): a second device's own row is not a room, and
 *  a room no row stands for still gets a card (web home.jsx). */
class HomeRoomSatellitesTest {
    private val rooms = listOf(
        RoomInfo("kitchen", "Kitchen", listOf(RoomSat(satellite_id = "kitchen"), RoomSat(satellite_id = "kitchen_2"))),
        RoomInfo("loft", "Loft", listOf(RoomSat(satellite_id = "loft_pi"))),
        RoomInfo("den", "Den"),
    )

    @Test fun aSecondDevicesRowHasNoCard() {
        val rows = listOf(HomeRoom("kitchen", status = "online"), HomeRoom("kitchen_2", status = "online"), HomeRoom("garage"))
        assertEquals(listOf("kitchen", "garage"), homeCardRooms(rows, rooms).map { it.room_id })
        // Before the rooms answer: by the rows' own devices.
        val early = listOf(
            HomeRoom("kitchen", devices = listOf(SatDeviceRef("kitchen"), SatDeviceRef("kitchen_2"))),
            HomeRoom("kitchen_2"),
        )
        assertEquals(listOf("kitchen"), homeCardRooms(early, null).map { it.room_id })
    }

    @Test fun aRoomWithNoRowIsAWaitingCardAndAnEmptyRoomNone() {
        val cards = listOf(HomeRoom("kitchen", status = "online"))
        val waiting = homeWaitingRooms(cards, rooms)
        assertEquals(listOf("loft"), waiting.map { it.room_id })
        assertEquals("waiting", waiting.single().status)
        assertEquals(emptyList<HomeRoom>(), homeWaitingRooms(cards, null))
    }
}
