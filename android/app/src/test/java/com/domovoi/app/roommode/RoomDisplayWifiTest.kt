package com.domovoi.app.roommode

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.time.ZoneId
import java.util.Locale

/**
 * The guest Wi-Fi card on the room display (1.6.0, `room_display.guest_wifi`,
 * domovoi/guest_wifi.py), against docs/uml/satellite-fixtures.json's sample:
 * what is parsed, what is shown and for how long.
 */
class RoomDisplayWifiTest {
    private val frames: JsonObject by lazy {
        val path = System.getProperty("domovoi.satellite.fixtures")
            ?: File(System.getProperty("domovoi.repo.dir") ?: "../..", "docs/uml/satellite-fixtures.json").path
        (Json.parseToJsonElement(File(path).readText()) as JsonObject)["room_display_frames"]!!.jsonObject
    }

    private fun feed(json: String): RoomFeed = (RoomProtocol.parse(json) as RoomProtocol.ServerFrame.Display).feed

    private fun frame(wifi: String) =
        """{"type":"room_display","sent_at_ms":5,"now_playing":null,"timers":[],"ringing":null,"media":null,"guest_wifi":$wifi}"""

    private val ready = RoomEngine.Status(link = RoomEngine.Link.Ready, wakeReady = true)

    private fun state(f: RoomFeed?, elapsed: Long) = RoomDisplayModel.build(
        RoomDisplayModel.Input(
            status = ready, running = true, needsLock = false, wakeWord = "hey_jarvis", approvalCode = null,
            feed = f, volume = 40, nowMs = 0L, elapsedMs = elapsed, zone = ZoneId.of("UTC"), locale = Locale.US,
            use24h = false, widthDp = 411, heightDp = 891,
        ),
    )

    @Test fun theFixturesSampleReads() {
        val sample = frames["guest_wifi_sample"]!!.jsonObject
        val w = feed(frame(sample.toString())).guestWifi!!
        assertEquals("Guests", w.ssid)
        assertEquals("hunter2hunter", w.password)
        assertEquals("WPA2", w.securityLabel)
        assertEquals(listOf("#######.", "#.....#.", "#######."), w.qr)
        assertEquals(120_000L, w.expiresInMs)
        // Every key the fixture lists is one this app knows (qr_text and
        // security are read by the server's own code; the screen draws qr).
        assertEquals(
            setOf("ssid", "password", "security", "security_label", "qr_text", "qr", "expires_in_ms"),
            frames["guest_wifi_keys"]!!.jsonArray.map { it.jsonPrimitive.content }.toSet(),
        )
    }

    @Test fun itShowsForItsTimeThenGoes() {
        val f = feed(frame(frames["guest_wifi_sample"]!!.jsonObject.toString())).copy(receivedAt = 1_000)
        val shown = state(f, 1_000).guestWifi!!
        assertEquals("Guests", shown.ssid)
        assertEquals("hunter2hunter", shown.password)
        assertTrue(shown.hasPassword)
        assertTrue(state(f, 1_000).hasCards)
        assertTrue(state(f, 120_999).guestWifi != null)
        assertNull(state(f, 121_000).guestWifi)
    }

    @Test fun anOpenNetworkSaysNoPasswordIsNeeded() {
        val f = feed(frame("""{"ssid":"Guests","password":null,"security":"nopass","security_label":"Open","qr":["#."],"expires_in_ms":120000}"""))
        val w = state(f, 0).guestWifi!!
        assertEquals(RoomDisplayModel.WIFI_NO_PASSWORD, w.password)
        assertFalse(w.hasPassword)
        assertEquals("No password needed", RoomDisplayModel.WIFI_NO_PASSWORD)
    }

    @Test fun aBadPartIsNoCardAndABadCodeLeavesTheWords() {
        for (bad in listOf("\"oops\"", "[]", "{}", """{"ssid":""}""", """{"ssid":7}""")) {
            val f = feed(frame(bad))
            assertNull(bad, f.guestWifi)
        }
        assertNull(feed(frame("null")).guestWifi)
        // A code that isn't rows of one length of '#' and '.': the words only.
        for (qr in listOf("""["##","#"]""", """["#x"]""", """"##"""", "[1,2]", "[]")) {
            val w = feed(frame("""{"ssid":"Guests","password":"hunter2hunter","qr":$qr}""")).guestWifi!!
            assertTrue(qr, w.qr.isEmpty())
        }
        // A part with no time says two minutes; one past five is cut to five.
        assertEquals(120_000L, feed(frame("""{"ssid":"Guests"}""")).guestWifi!!.expiresInMs)
        assertEquals(300_000L, feed(frame("""{"ssid":"Guests","expires_in_ms":99999999}""")).guestWifi!!.expiresInMs)
        // The rest of the frame still applies.
        val withTimer = """{"type":"room_display","timers":[{"id":7,"kind":"timer","label":"pasta","remaining_ms":1000}],"guest_wifi":"oops"}"""
        assertEquals(1, feed(withTimer).timers.size)
    }

    @Test fun anOlderCoreSendsNoCard() {
        val before = frames["before_media"]!!.jsonObject
        assertNull(feed(before.toString()).guestWifi)
        assertNull(feed(buildJsonObject { put("type", "room_display") }.toString()).guestWifi)
    }
}
