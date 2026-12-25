package com.domovoi.app.ui.shell.player

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** The full player's layout rules (PlayerSheetLayout.kt). */
class PlayerSheetLayoutTest {

    @Test fun theControlsStayPutOnAnUprightPhone() {
        assertTrue(controlsStayPut(850, 1f, keyboardUp = false))
    }

    @Test fun theyScrollWithThePanelWhenThereIsNoRoom() {
        // A phone on its side, the keyboard up, very large text.
        assertFalse(controlsStayPut(390, 1f, keyboardUp = false))
        assertFalse(controlsStayPut(850, 1f, keyboardUp = true))
        assertFalse(controlsStayPut(850, 1.5f, keyboardUp = false))
        // Small text doesn't make a short window tall.
        assertFalse(controlsStayPut(590, 0.85f, keyboardUp = false))
    }

    @Test fun theListMovesToThePlayingRowWithARowAboveIt() {
        assertEquals(2 + 40 - 1, queueScrollTarget(rowsStart = 2, playingRow = 40))
        // Near the top it stays at the top, with the search box.
        assertEquals(0, queueScrollTarget(rowsStart = 2, playingRow = 0))
        assertEquals(0, queueScrollTarget(rowsStart = 2, playingRow = 2))
    }

    private fun follows(
        inView: Boolean = false,
        touchedAt: Long? = null,
        now: Long = 100_000L,
        dragging: Boolean = false,
        searching: Boolean = false,
    ) = queueFollows(inView, touchedAt, now, dragging, searching)

    @Test fun itLeavesAListThePersonIsUsing() {
        assertTrue(follows())
        assertFalse(follows(inView = true))
        assertFalse(follows(touchedAt = 99_000L))
        assertFalse(follows(dragging = true))
        assertFalse(follows(searching = true))
    }

    @Test fun itFollowsAgainOnceAScrolledListIsLeftAlone() {
        assertEquals(20_000L, QUEUE_FOLLOW_PAUSE_MS)
        assertFalse(follows(touchedAt = 1_000L, now = 1_000L + QUEUE_FOLLOW_PAUSE_MS - 1))
        assertTrue(follows(touchedAt = 1_000L, now = 1_000L + QUEUE_FOLLOW_PAUSE_MS))
        // However long ago the scroll was: not under a held row or a search.
        assertFalse(follows(touchedAt = 1_000L, dragging = true))
        assertFalse(follows(touchedAt = 1_000L, searching = true))
    }
}
