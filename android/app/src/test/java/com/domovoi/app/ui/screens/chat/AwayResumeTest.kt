package com.domovoi.app.ui.screens.chat

import com.domovoi.app.away.AwayCarrier
import com.domovoi.app.away.AwayText
import com.domovoi.app.away.SendUpdate
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * A reply that finished while the phone was reconnecting (or while the chat
 * was opening) is read from the house's history, never left as an empty
 * bubble; a refusal to pick it up keeps what the house has and says why.
 */
/** A carrier whose request went out on [house]'s connection. */
private fun carried(house: String?) = AwayCarrier().also { it.house = house }

class AwayResumeTest {
    private class Screen(history: List<Pair<String, String>>, private val readable: Boolean = true) {
        val entries = mutableListOf<AwayEntry>()
        var line: String? = null
        var reads = 0
        private val stored = history
        val follower = AwayReplyFollower(
            entries,
            loadHistory = {
                reads++
                if (!readable) {
                    line = "history unreadable"
                    false
                } else {
                    // As AwayChatPlace.loadHistory: what the house has replaces the page.
                    entries.clear()
                    entries.addAll(stored.map { (role, text) -> AwayEntry(LiveMessage(role, text)) })
                    line = null
                    true
                }
            },
            noteAiOff = {},
            setLine = { line = it },
        )
        fun texts() = entries.map { it.m.role to it.m.content }
    }

    private val stored = listOf("user" to "set a timer", "assistant" to "Timer set.")

    private fun Screen.sentAndDropped() {
        // The message is stored (not "sending" any more); its reply is the empty, pending placeholder.
        entries.add(AwayEntry(LiveMessage("user", "set a timer")))
        entries.add(AwayEntry(LiveMessage("assistant", "", pending = true)))
    }

    @Test fun aDropThenNothingRunningShowsTheStoredReply() = runBlocking {
        val s = Screen(stored)
        s.sentAndDropped()
        val last = s.follower.resume(7, via = carried("http://house"), stream = flowOf(SendUpdate.NotRunning))
        assertEquals(SendUpdate.NotRunning, last)
        assertEquals(stored, s.texts())
        assertTrue("no empty bubble left", s.entries.none { it.m.content.isEmpty() })
        assertTrue(s.entries.none { it.m.pending })
    }

    @Test fun anUnreadableHistoryLeavesNoEmptyBubbleEither() = runBlocking {
        val s = Screen(stored, readable = false)
        s.sentAndDropped()
        s.follower.resume(7, via = carried("http://house"), stream = flowOf(SendUpdate.NotRunning))
        assertEquals(listOf("user" to "set a timer"), s.texts())
        assertEquals("history unreadable", s.line)
    }

    @Test fun openingAChatWhoseReplyJustFinishedShowsIt() = runBlocking {
        // The history read before the stream had the question only; the reply
        // finished between the two.
        val s = Screen(stored)
        s.entries.add(AwayEntry(LiveMessage("user", "set a timer")))
        s.follower.resume(7, via = carried("http://house"), stream = flowOf(SendUpdate.NotRunning))
        assertEquals(1, s.reads)
        assertEquals(stored, s.texts())
    }

    @Test fun aRefusalShowsTheHistoryAndSaysWhy() = runBlocking {
        val s = Screen(stored)
        s.sentAndDropped()
        s.follower.resume(7, via = carried("http://house"), stream = flowOf(SendUpdate.Refused("busy", "", null)))
        assertEquals(stored, s.texts())
        assertEquals(AwayText.BUSY, s.line)
        assertTrue(s.entries.none { it.m.pending })
    }

    @Test fun aDoneWithNoRowAndNothingStreamedReadsTheHistory() = runBlocking {
        val s = Screen(stored)
        s.sentAndDropped()
        s.follower.resume(7, via = carried("http://house"), stream = flowOf(SendUpdate.Done(null, false)))
        assertEquals(stored, s.texts())
    }

    @Test fun aDoneWithNoRowAfterStreamedTextKeepsIt() = runBlocking {
        val s = Screen(stored)
        s.sentAndDropped()
        s.follower.resume(7, via = carried("http://house"), stream = flowOf(SendUpdate.Delta("Timer set."), SendUpdate.Done(null, false)))
        assertEquals(0, s.reads)
        assertEquals("Timer set.", s.entries.last().m.content)
        assertFalse(s.entries.last().m.pending)
    }

    @Test fun autoScrollLandsOnTheNewestItemEvenWithTheMoreHeader() {
        assertEquals(2, awayLastItemIndex(3, more = false))
        assertEquals("the 'earlier messages' item comes first", 3, awayLastItemIndex(3, more = true))
    }
}

/** A reply, an answer or a resume is the house answering: stale status goes. */
class AwayAnsweredTest {
    private fun follower(answered: () -> Unit) = AwayReplyFollower(mutableListOf(), { true }, {}, {}, noteAnswered = { answered() })

    @Test fun storedTextEndAndNothingRunningAreAnswers() = runBlocking {
        listOf(
            SendUpdate.Stored(1, 2, kotlinx.serialization.json.JsonObject(emptyMap())),
            SendUpdate.Delta("hi"),
            SendUpdate.Done(null, false),
            SendUpdate.NotRunning,
        ).forEach { u ->
            var n = 0
            follower { n++ }.resume(7, flowOf(u), carried("http://house"))
            assertTrue(u.toString(), n > 0)
        }
    }

    @Test fun aDropOrAnOffRefusalIsNot() = runBlocking {
        listOf(SendUpdate.Dropped(null), SendUpdate.Refused("away_off", "", null)).forEach { u ->
            var n = 0
            follower { n++ }.resume(7, flowOf(u), carried("http://house"))
            assertEquals(u.toString(), 0, n)
        }
    }

    @Test fun refusalsMadeOnThisPhoneNeverCountAsTheHouseAnswering() = runBlocking {
        listOf("busy", "too_long", "picture_too_large").forEach { code ->
            var n = 0
            follower { n++ }.resume(7, flowOf(SendUpdate.Refused(code, "", null, local = true)), carried("http://house"))
            assertEquals("local $code", 0, n)
        }
    }

    @Test fun aRefusalFromTheHouseStillCounts() = runBlocking {
        listOf("busy", "too_long", "ai_off", "not_found").forEach { code ->
            var n = 0
            follower { n++ }.resume(7, flowOf(SendUpdate.Refused(code, "", null)), carried("http://house"))
            assertTrue("house $code", n > 0)
        }
    }

    @Test fun theNoteIsForTheHouseTheRequestStartedFor() = runBlocking {
        val seen = mutableListOf<String>()
        val f = AwayReplyFollower(mutableListOf(), { true }, {}, {}, noteAnswered = { seen += it })
        f.resume(7, flowOf(SendUpdate.NotRunning), carried("http://old"))
        f.follow(flowOf(SendUpdate.Delta("hi")), { null }, carried("http://old"))
        assertEquals(listOf("http://old", "http://old"), seen)
    }

    @Test fun aRequestThatNeverGotAConnectionNotesNothing() = runBlocking {
        var n = 0
        val f = follower { n++ }
        f.resume(7, flowOf(SendUpdate.NotRunning), carried(null))
        f.follow(flowOf(SendUpdate.Delta("hi")), { null }, carried(null))
        assertEquals(0, n)
    }
}
