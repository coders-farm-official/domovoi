package com.domovoi.app.away

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File

/**
 * A house that turned chat from away off takes the saved copy of the chats
 * with it wherever the phone learns that: over the link, at home on a
 * re-check, and on any status read. Through the same wipe path (forget +
 * wipeTicks). The unsent outbox (AwayLinks.houseGone) is untouched.
 */
class AwayHouseOffWipesCopyTest {
    @get:Rule val tmp = TemporaryFolder()

    private val house = "http://a:6369"
    private val dir: File by lazy { File(tmp.root, "away-chats") }
    private val copy by lazy { AwayChatCopy(dir, SoftwareBoundSealer(), { "enrol-1" }, background = { it() }) }
    private val outboxGone = mutableListOf<String>()
    private val copyListener: (String) -> Unit = { copy.forget(it) }
    private val outboxListener: (String) -> Unit = { outboxGone += it }

    private val off = AwayHouseStatus(house = "away_off", enrolled = true, state = null)
    private val on = AwayHouseStatus(house = "on", enrolled = true, state = "ready")

    @Before fun wire() {
        AwayLinks.onEnrolmentEnded(copyListener)
        AwayLinks.onHouseGone(outboxListener)
    }

    @After fun unwire() {
        AwayLinks.offEnrolmentEnded(copyListener)
        AwayLinks.offHouseGone(outboxListener)
    }

    private fun save() {
        val t = Json.parseToJsonElement("""{"id":7,"title":"t","updated_at":"2026-12-27T10:00:00Z","message_count":1,"last_snippet":"s"}""") as JsonObject
        assertTrue(copy.saveList(house, listOf(t)))
        assertNotNull(copy.read(house))
    }

    private fun assertWiped(ticksBefore: Int) {
        assertNull(copy.read(house))
        assertTrue("the screen follows", copy.wipeTicks.value > ticksBefore)
        assertTrue(dir.listFiles().orEmpty().isEmpty())
        assertTrue("the unsent outbox stays", outboxGone.isEmpty())
    }

    private class Recheck : AwayRecheckBook {
        override fun setAwayRecheck(server: String, on: Boolean) {}
        override fun setAwayNote(server: String, line: String?) {}
        override fun forgetAway(url: String) {}
    }

    private class State : AwayStateBook {
        var note: String? = null
        override fun setAwayState(server: String, state: String?, at: Long?) {}
        override fun setAwayNote(server: String, line: String?) { note = line }
        override fun awayNoteFor(server: String): String? = note
    }

    @Test fun aRecheckAtHomeThatSaysOffWipesTheCopy() {
        save()
        val t = copy.wipeTicks.value
        AwayEnroll.applyRecheck(Recheck(), house, off, holdsKeys = true)
        assertWiped(t)
    }

    @Test fun aStatusReadAtHomeThatSaysOffWipesTheCopy() {
        save()
        val t = copy.wipeTicks.value
        val session = AwaySession(object : AwayTransport {
            override suspend fun open(e: AwayEnrolment): AwayStream = throw java.io.IOException("unused")
            override fun stop() {}
        }, { null }, "1.6.0", CoroutineScope(SupervisorJob() + Dispatchers.Default))
        AwayEnroll.noteHomeStatus(State(), session, house, off)
        assertWiped(t)
    }

    @Test fun anyOtherStatusReadLeavesTheCopyAlone() {
        save()
        val t = copy.wipeTicks.value
        AwayEnroll.noteHouseOff(house, on)
        AwayEnroll.noteHouseOff(house, AwayHouseStatus("internet_off", true, null))
        AwayEnroll.noteHouseOff(house, null)
        AwayEnroll.applyRecheck(Recheck(), house, on, holdsKeys = true)
        assertNotNull(copy.read(house))
        assertEquals(t, copy.wipeTicks.value)
    }

    @Test fun theOffAnswerOfAFeatureReadWipesToo() {
        save()
        val t = copy.wipeTicks.value
        AwayEnroll.noteHouseOff(house, off)
        assertWiped(t)
    }
}
