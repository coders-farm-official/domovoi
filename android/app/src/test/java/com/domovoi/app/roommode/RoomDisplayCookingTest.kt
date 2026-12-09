package com.domovoi.app.roommode

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.time.ZoneId
import java.util.Locale

/**
 * The step a room is cooking on the room display (1.6.0, `room_display.cooking`,
 * domovoi/recipes/cooking.py), against docs/uml/satellite-fixtures.json's
 * sample: parsed leniently, and shown in large text with "Step 3 of 7".
 */
class RoomDisplayCookingTest {
    private val frames: JsonObject by lazy {
        val path = System.getProperty("domovoi.satellite.fixtures")
            ?: File(System.getProperty("domovoi.repo.dir") ?: "../..", "docs/uml/satellite-fixtures.json").path
        (Json.parseToJsonElement(File(path).readText()) as JsonObject)["room_display_frames"]!!.jsonObject
    }

    private fun feed(json: String): RoomFeed = (RoomProtocol.parse(json) as RoomProtocol.ServerFrame.Display).feed

    private fun frame(cooking: String) =
        """{"type":"room_display","sent_at_ms":5,"now_playing":null,"timers":[],"ringing":null,"media":null,"guest_wifi":null,"cooking":$cooking}"""

    private val ready = RoomEngine.Status(link = RoomEngine.Link.Ready, wakeReady = true)

    private fun state(f: RoomFeed?) = RoomDisplayModel.build(
        RoomDisplayModel.Input(
            status = ready, running = true, needsLock = false, wakeWord = "hey_jarvis", approvalCode = null,
            feed = f, volume = 40, nowMs = 0L, elapsedMs = 0L, zone = ZoneId.of("UTC"), locale = Locale.US,
            use24h = false, widthDp = 411, heightDp = 891,
        ),
    )

    @Test fun theFixturesSampleReadsAndShows() {
        val c = feed(frame(frames["cooking_sample"]!!.jsonObject.toString())).cooking!!
        assertEquals(12L, c.recipeId)
        assertEquals("Banana bread", c.title)
        assertEquals(3, c.step)
        assertEquals(7, c.of)
        assertEquals("Bake for 55 minutes, until a skewer comes out clean.", c.text)
        assertEquals("Bake", c.section)
        assertEquals(
            setOf("recipe_id", "title", "step", "of", "text", "section"),
            frames["cooking_keys"]!!.jsonArray.map { it.jsonPrimitive.content }.toSet(),
        )
        val shown = state(feed(frame(frames["cooking_sample"]!!.jsonObject.toString()))).cooking!!
        assertEquals("Banana bread · Step 3 of 7 · Bake", shown.heading)
        assertEquals("Bake for 55 minutes, until a skewer comes out clean.", shown.text)
        assertTrue(state(feed(frame(frames["cooking_sample"]!!.jsonObject.toString()))).hasCards)
        assertEquals("Say \"next\", \"repeat\", \"go back\" or \"stop cooking\".", RoomDisplayModel.COOKING_HINT)
    }

    @Test fun noSectionOrTitleLeavesThemOut() {
        val c = state(feed(frame("""{"recipe_id":3,"title":null,"step":1,"of":4,"text":"Preheat the oven.","section":null}"""))).cooking!!
        assertEquals("Step 1 of 4", c.heading)
        // "of" never below the step.
        assertEquals("Soup · Step 5 of 5", state(feed(frame("""{"title":"Soup","step":5,"of":2,"text":"Serve."}"""))).cooking!!.heading)
    }

    @Test fun aBadPartIsNoStepAndTheRestStillApplies() {
        for (bad in listOf("null", "\"oops\"", "[]", "{}", """{"step":1}""", """{"step":0,"text":"x"}""", """{"step":"two","text":"x"}""", """{"step":1,"text":"  "}""")) {
            assertNull(bad, feed(frame(bad)).cooking)
        }
        val withTimer = """{"type":"room_display","timers":[{"id":7,"kind":"timer","label":"pasta","remaining_ms":1000}],"cooking":"oops"}"""
        assertEquals(1, feed(withTimer).timers.size)
        // Markup is text: drawn as it came.
        assertEquals("<b>Stir</b>", feed(frame("""{"step":1,"of":1,"text":"<b>Stir</b>"}""")).cooking!!.text)
    }
}
