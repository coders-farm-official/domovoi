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
}
