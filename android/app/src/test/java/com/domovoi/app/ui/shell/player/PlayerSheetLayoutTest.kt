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

    @Test fun itLeavesAListThePersonIsUsing() {
        assertTrue(queueFollows(inView = false, userScrolled = false, dragging = false))
        assertFalse(queueFollows(inView = true, userScrolled = false, dragging = false))
        assertFalse(queueFollows(inView = false, userScrolled = true, dragging = false))
        assertFalse(queueFollows(inView = false, userScrolled = false, dragging = true))
    }
}
