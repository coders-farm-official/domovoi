package com.domovoi.app.ui.screens.chat

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** Reopening a long away chat shows its newest message, and the keyboard doesn't push it away. */
class AwayScrollTest {
    @Test fun openingALongChatJumpsToTheNewestItem() {
        assertEquals(AwayScroll.Jump(49), awayScrollPlan(previousCount = 0, count = 50, more = false))
        assertEquals("past the earlier-messages header", AwayScroll.Jump(50), awayScrollPlan(0, 50, more = true))
        assertEquals("read again: a long jump, not a slow slide", AwayScroll.Jump(59), awayScrollPlan(50, 60, more = false))
    }

    @Test fun aMessageAndItsReplySlideIn() {
        assertEquals(AwayScroll.Animate(51), awayScrollPlan(50, 52, more = false))
        assertEquals(AwayScroll.Animate(52), awayScrollPlan(50, 52, more = true))
    }

    @Test fun earlierMessagesAndAnEmptyListLeaveItAlone() {
        assertNull(awayScrollPlan(10, 30, more = true, keepPlace = true))
        assertNull(awayScrollPlan(0, 0, more = false))
    }

    @Test fun theKeyboardKeepsTheNewestInViewOnlyWhenItWasShown() {
        assertTrue(awayKeepNewestInView(previousViewport = 1800, viewport = 900, newestWasShown = true))
        assertFalse("the person had scrolled up", awayKeepNewestInView(1800, 900, newestWasShown = false))
        assertFalse("nothing changed", awayKeepNewestInView(1800, 1800, newestWasShown = true))
        assertFalse("first measure", awayKeepNewestInView(0, 900, newestWasShown = true))
        assertTrue("keyboard closing too", awayKeepNewestInView(900, 1800, newestWasShown = true))
    }
}
