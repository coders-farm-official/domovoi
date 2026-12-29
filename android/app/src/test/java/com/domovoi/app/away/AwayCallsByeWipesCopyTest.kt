package com.domovoi.app.away

import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/** A calls link that hears BYE `away_off` is the house turning chat from away off: the saved copy goes and
 *  the phone asks at home again, never the outbox. `calls_away_off` (calls only) leaves the copy alone. */
class AwayCallsByeWipesCopyTest {
    private val ended = mutableListOf<String>()
    private val gone = mutableListOf<String>()
    private val onEnded: (String) -> Unit = { ended += it }
    private val onGone: (String) -> Unit = { gone += it }

    @Before fun wire() { AwayLinks.onEnrolmentEnded(onEnded); AwayLinks.onHouseGone(onGone) }
    @After fun unwire() { AwayLinks.offEnrolmentEnded(onEnded); AwayLinks.offHouseGone(onGone) }

    private class Book : AwayRecheckBook {
        val rechecks = mutableMapOf<String, Boolean>()
        var note: String? = null
        override fun setAwayRecheck(server: String, on: Boolean) { rechecks[server] = on }
        override fun setAwayNote(server: String, line: String?) { note = line }
        override fun forgetAway(url: String) = error("never")
    }

    @Test fun byeAwayOffWipesTheCopyAndAsksAgainAtHome() {
        val b = Book()
        AwayEnroll.noteCallsBye(b, "http://a:6369", "away_off")
        assertEquals(listOf("http://a:6369"), ended)
        assertEquals(true, b.rechecks["http://a:6369"])
        assertEquals(AwayText.AWAY_OFF, b.note)
        assertTrue("the outbox stays", gone.isEmpty())
    }

    @Test fun otherByesAndCallsAwayOffLeaveTheCopy() {
        val b = Book()
        for (code in listOf("calls_away_off", "max_age", "revoked", "internet_off", null)) AwayEnroll.noteCallsBye(b, "http://a:6369", code)
        assertTrue(ended.isEmpty() && gone.isEmpty() && b.rechecks.isEmpty())
    }
}
