package com.domovoi.app.ui.screens.home

import com.domovoi.app.net.DomovoiJson
import com.domovoi.app.ui.components.Tone
import com.domovoi.app.ui.screens.music.showsJoin
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 1.6.0 on Home: Listen along on a room card, by Music's rule, from
 * /api/satellites' now_playing.stream_url; and the "is my house OK?" card
 * from GET /api/house-check (web HomeHouseCheckLine).
 */
class HomeListenAndCheckTest {

    private fun rooms(json: String): List<HomeRoom> =
        DomovoiJson.decodeFromString(kotlinx.serialization.builtins.ListSerializer(HomeRoom.serializer()), json)

    @Test fun aPlayingRoomCarriesItsStreamToListenAlong() {
        val r = rooms(
            """[{"room_id":"kitchen","status":"online","now_playing":{"room_id":"kitchen","state":"play",
               "song":{"title":"Song"},"stream_url":"http://192.168.1.20:8051/stream",
               "listeners":[{"name":"Alex"}]}}]""",
        ).single()
        val np = homeListenRoom(r, stale = false)!!
        assertEquals("kitchen", np.roomId)
        assertEquals("http://192.168.1.20:8051/stream", np.streamUrl)
        assertEquals(1, np.listeners.size)
        // Music's rule then decides Join.
        assertTrue(showsJoin(np, atHome = true, paired = true, roomMode = false))
        assertFalse(showsJoin(np, atHome = false, paired = true, roomMode = false))
        assertFalse(showsJoin(np, atHome = true, paired = false, roomMode = false))
        assertFalse(showsJoin(np, atHome = true, paired = true, roomMode = true))
    }

    @Test fun noJoinWithoutAStreamOrWhileQuietOfflineOrStale() {
        val noStream = rooms("""[{"room_id":"den","status":"online","now_playing":{"room_id":"den","state":"play"}}]""").single()
        assertFalse(showsJoin(homeListenRoom(noStream, false)!!, true, true, false))
        val stopped = rooms(
            """[{"room_id":"den","status":"online","now_playing":{"room_id":"den","state":"stop","stream_url":"http://192.168.1.20:8051/s"}}]""",
        ).single()
        assertFalse(showsJoin(homeListenRoom(stopped, false)!!, true, true, false))
        val offline = rooms(
            """[{"room_id":"den","status":"offline","now_playing":{"room_id":"den","state":"play","stream_url":"http://192.168.1.20:8051/s"}}]""",
        ).single()
        assertNull(homeListenRoom(offline, false))
        val playing = offline.copy(status = "online")
        assertNull("the core is down: what it plays isn't known", homeListenRoom(playing, stale = true))
        assertNull(homeListenRoom(HomeRoom(room_id = "hall", status = "online"), false))
    }

    private fun check(json: String) = DomovoiJson.decodeFromString(HouseCheck.serializer(), json)

    @Test fun theHouseCheckSaysTheHousesSentence() {
        assertEquals(Tone.Ok to "Everything looks fine.",
            houseCheckLine(check("""{"ok":true,"summary":"Everything looks fine.","attention":0,"checks":[],"audience":"open"}"""), shared = false))
        val two = check(
            """{"ok":false,"summary":"Two things need attention: a room is offline, the disk is nearly full.","attention":2,
               "checks":[{"key":"rooms","tone":"warn"},{"key":"disk","tone":"err"}],"audience":"open"}""",
        )
        assertEquals(Tone.Err to "Two things need attention: a room is offline, the disk is nearly full.", houseCheckLine(two, false))
        val warnOnly = two.copy(checks = listOf(HouseCheckItem("rooms", "warn")))
        assertEquals(Tone.Warn, houseCheckLine(warnOnly, false)!!.first)
        // A shared screen: the count at most.
        assertEquals("2 things need attention.", houseCheckLine(two, shared = true)!!.second)
        assertEquals("1 thing needs attention.", houseCheckLine(two.copy(attention = 1), shared = true)!!.second)
    }

    @Test fun noCardWhenTheHouseholdMayNotSeeItOrNothingWasRead() {
        assertNull(houseCheckLine(null, false))
        assertNull(houseCheckLine(check("""{"ok":null,"summary":"","attention":null,"audience":"none"}"""), false))
        assertNull(houseCheckLine(check("""{"ok":true,"audience":"open"}"""), false))
        // "summary" visibility: the count only, still a card.
        val counted = check("""{"ok":false,"summary":"Two things need an admin's attention.","attention":2,"checks":[],"audience":"summary"}""")
        assertEquals(Tone.Warn to "Two things need an admin's attention.", houseCheckLine(counted, false))
    }
}
