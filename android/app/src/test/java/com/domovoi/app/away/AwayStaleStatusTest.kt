package com.domovoi.app.away

import com.domovoi.app.ui.screens.chat.awayListLine
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** "Chat from away is turned off" and its kin don't outlive the house answering. */
class AwayStaleStatusTest {
    private class Book(var note: String?, var state: String? = "starting") : AwayStateBook {
        override fun setAwayState(server: String, state: String?, at: Long?) { this.state = state }
        override fun setAwayNote(server: String, line: String?) { note = line }
        override fun awayNoteFor(server: String): String? = note
    }

    @Test fun anOffNoteIsGoneOnceTheHouseAnswers() {
        val book = Book(AwayText.AWAY_OFF)
        assertEquals(AwayText.AWAY_OFF, awayListLine(AwayLink.Connected, book.note))
        AwayEnroll.noteHouseAnswered(book, null, "http://house")
        assertNull(awayListLine(AwayLink.Connected, book.note))
        assertEquals("ready", book.state)
    }

    @Test fun theOtherNotAnsweringNotesGoToo() {
        listOf(AwayText.INTERNET_OFF, AwayText.MAY_NOT_BE_SET_UP).forEach {
            val book = Book(it)
            AwayEnroll.noteHouseAnswered(book, null, "http://house")
            assertNull(it, book.note)
        }
    }

    @Test fun aNoteThatStillHoldsStays() {
        val book = Book(AwayText.NOT_SET_UP)
        AwayEnroll.noteHouseAnswered(book, null, "http://house")
        assertEquals(AwayText.NOT_SET_UP, book.note)
    }

    /** Two houses in one book, as the app keeps them. */
    private class Books(vararg notes: Pair<String, String?>) : AwayStateBook {
        val note = notes.toMap().toMutableMap()
        val state = mutableMapOf<String, String?>()
        override fun setAwayState(server: String, state: String?, at: Long?) { this.state[server] = state }
        override fun setAwayNote(server: String, line: String?) { note[server] = line }
        override fun awayNoteFor(server: String): String? = note[server]
    }

    private class NoTransport : AwayTransport {
        override suspend fun open(e: AwayEnrolment): AwayStream = throw java.io.IOException("none")
        override fun stop() {}
    }

    @Test fun anOldHousesAnswerAfterASwitchNeverTouchesTheNewHouse() {
        val books = Books("http://old" to AwayText.AWAY_OFF, "http://new" to AwayText.AWAY_OFF)
        var active = "http://old"
        val session = AwaySession(
            NoTransport(), { s -> AwayEnrolment("t", "n", "x.onion", 1, "h", 1) }, "1", kotlinx.coroutines.CoroutineScope(kotlinx.coroutines.Dispatchers.Unconfined),
            onAnswered = { s -> AwayEnroll.noteHouseAnswered(books, null, s) },
            currentServer = { active },
        )
        val startedFor = session.houseNow()   // the request starts
        active = "http://new"                 // the person switches houses
        session.noteHouseAnswered(startedFor) // the old house's answer lands
        assertNull("old house cleared", books.note["http://old"])
        assertEquals("new house untouched", AwayText.AWAY_OFF, books.note["http://new"])
        assertNull("new house not marked ready", books.state["http://new"])
    }
}
