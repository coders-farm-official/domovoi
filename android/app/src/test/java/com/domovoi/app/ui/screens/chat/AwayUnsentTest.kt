package com.domovoi.app.ui.screens.chat

import com.domovoi.app.away.AwayText
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * A message the person sent must never silently disappear: closing the chat
 * (or the app going away and the screen being rebuilt) while it waits leaves
 * it shown as "Not sent. Tap to retry" (or "May have been sent. Tap to
 * retry"), in the same house's same chat only, and only a tap sends it, with
 * the same client id.
 */
class AwayUnsentTest {
    private fun sent(text: String, id: String, sending: Boolean = true) =
        AwayEntry(LiveMessage("user", text), clientId = id, text = text).also { it.sending = sending }

    /** What the conversation does as it closes: park what is unsent. */
    private fun close(shelf: AwayUnsentShelf<AwayEntry>, house: String, chat: Long?, entries: List<AwayEntry>) {
        val unsent = awayUnsentOf(entries)
        unsent.forEach(::awayPark)
        shelf.park(house, chat, unsent)
    }

    @Test(timeout = 30_000) fun aMessageStillWaitingWhenTheChatClosesComesBackAsNotSent() {
        val shelf = AwayUnsentShelf<AwayEntry>()
        val waiting = sent("hello", "id-1")
        close(shelf, "http://a", 7L, listOf(AwayEntry(LiveMessage("assistant", "hi")), waiting))
        val back = shelf.take("http://a", 7L)
        assertEquals(1, back.size)
        assertSame(waiting, back.single())
        assertFalse("not trying on its own", back.single().sending)
        assertEquals("", back.single().failed)
        assertTrue(back.single().retryable)
        assertEquals("the same id on a tap", "id-1", back.single().clientId)
        assertEquals(AwayText.NOT_SENT, awayNotSentHeadline(back.single()))
    }

    @Test(timeout = 30_000) fun oneThatMayHaveBeenWrittenSaysSo() {
        val shelf = AwayUnsentShelf<AwayEntry>()
        val e = sent("hello", "id-1").also { it.mayHaveSent = true }
        close(shelf, "http://a", 7L, listOf(e))
        assertEquals(AwayText.MAY_HAVE_BEEN_SENT, awayNotSentHeadline(shelf.take("http://a", 7L).single()))
    }

    @Test(timeout = 30_000) fun theOtherHousesChatNeverShowsIt() {
        val shelf = AwayUnsentShelf<AwayEntry>()
        close(shelf, "http://a", 7L, listOf(sent("hello", "id-1")))
        assertTrue(shelf.take("http://b", 7L).isEmpty())
        assertTrue("another chat of the same house too", shelf.take("http://a", 8L).isEmpty())
        assertTrue("a new chat too", shelf.take("http://a", null).isEmpty())
        assertEquals("still there for its own house and chat", 1, shelf.take("http://a", 7L).size)
    }

    @Test(timeout = 30_000) fun aNewChatsUnsentMessageComesBackInANewChatOfThatHouse() {
        val shelf = AwayUnsentShelf<AwayEntry>()
        close(shelf, "http://a", null, listOf(sent("first words", "id-9")))
        assertTrue(shelf.take("http://b", null).isEmpty())
        assertEquals(1, shelf.take("http://a", null).size)
    }

    @Test(timeout = 30_000) fun takingEmptiesTheShelfSoNothingShowsTwice() {
        val shelf = AwayUnsentShelf<AwayEntry>()
        close(shelf, "http://a", 7L, listOf(sent("x", "id-1")))
        assertEquals(1, shelf.take("http://a", 7L).size)
        assertTrue(shelf.take("http://a", 7L).isEmpty())
    }

    @Test(timeout = 30_000) fun parkingTheSameMessageTwiceKeepsOneCopy() {
        val shelf = AwayUnsentShelf<AwayEntry>()
        val e = sent("x", "id-1")
        close(shelf, "http://a", 7L, listOf(e))
        close(shelf, "http://a", 7L, listOf(e))
        assertEquals(1, shelf.take("http://a", 7L).size)
    }

    @Test(timeout = 30_000) fun aStoredMessageIsNotParkedAndAFailedOneKeepsItsReason() {
        val stored = sent("done", "id-1", sending = false)
        val refused = sent("too long", "id-2", sending = false).also { it.failed = "too long"; it.retryable = false }
        val gaveUp = sent("late", "id-3", sending = false).also { it.failed = AwayText.UNREACHABLE }
        val waiting = sent("waiting", "id-4")
        val unsent = awayUnsentOf(listOf(stored, refused, gaveUp, waiting))
        assertEquals(listOf("id-2", "id-3", "id-4"), unsent.map { it.clientId })
        unsent.forEach(::awayPark)
        assertEquals("too long", refused.failed)
        assertFalse("a refusal stays unretryable", refused.retryable)
        assertEquals(AwayText.UNREACHABLE, gaveUp.failed)
        assertEquals("", waiting.failed)
        assertNull(stored.failed)
    }

    @Test(timeout = 30_000) fun aReplyOrAMessageWithoutAnIdIsNeverParked() {
        val reply = AwayEntry(LiveMessage("assistant", "")).also { it.sending = true }
        val noId = AwayEntry(LiveMessage("user", "from history")).also { it.failed = "" }
        assertTrue(awayUnsentOf(listOf(reply, noId)).isEmpty())
    }
}
