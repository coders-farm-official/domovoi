package com.domovoi.app.listenalong

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test

/** Where the room's song is as the phone hears it (1.6.2 lyrics). */
class ListenHeardTest {
    private fun heard(
        before: HeardReading? = null,
        track: Long? = 7,
        state: String = "play",
        elapsed: Double? = 40.0,
        behind: Double? = 2.0,
        now: Long = 1_000,
    ) = nextHeard(before, track, state, elapsed, 200.0, behind, now)

    @Test fun thePhoneIsBehindTheRoomByWhatItHasNotPlayedYet() {
        val r = heard()
        assertEquals(38.0, r.positionSec, 0.001)
        assertEquals(1_000L, r.readAtMs)
        assertEquals(7L, r.trackId)
        assertTrue(r.playing)
        assertTrue(r.measured)
        // Never before the start.
        assertEquals(0.0, heard(elapsed = 1.0).positionSec, 0.001)
        // The buffer unknown: the room's own clock, and not "measured".
        val unknown = heard(behind = null)
        assertEquals(40.0, unknown.positionSec, 0.001)
        assertFalse(unknown.measured)
        // Once measured it stays so (the nudge doesn't change key mid-song).
        assertTrue(heard(before = r, behind = null).measured)
    }

    @Test fun aPausedRoomHasNothingOnTheWay() {
        val r = heard(state = "pause")
        assertEquals(40.0, r.positionSec, 0.001)
        assertFalse(r.playing)
        // Still paused at the same place: the very same reading.
        assertSame(r, heard(before = r, state = "pause", now = 9_000))
    }

    @Test fun theLastSongStaysWhileThePhoneStillHearsIt() {
        val old = heard(elapsed = 198.0)
        // The room is 1 s into the next song; the phone is 2 s behind.
        assertSame(old, heard(before = old, track = 8, elapsed = 1.0, now = 4_000))
        val moved = heard(before = old, track = 8, elapsed = 4.0, now = 7_000)
        assertEquals(8L, moved.trackId)
        assertEquals(2.0, moved.positionSec, 0.001)
        // A stream or a file outside the library: no track, so no lyrics.
        assertNull(heard(before = old, track = null, elapsed = 4.0).trackId)
    }

    @Test fun theLagIsTheMiddleOfTheLastFewSamples() {
        val lag = HeardLag()
        assertNull(lag.add(null))
        assertNull("not believable", lag.add(90_000L))
        assertEquals(1.0, lag.add(1_000L)!!, 0.001)
        lag.add(2_000L)
        assertEquals(1.5, lag.add(1_500L)!!, 0.001)
        // Unknown now: what was known still holds.
        assertEquals(1.5, lag.add(null)!!, 0.001)
        lag.reset()
        assertNull(lag.add(null))
    }
}
