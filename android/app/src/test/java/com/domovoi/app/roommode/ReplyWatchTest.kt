package com.domovoi.app.roommode

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * A reply the server starts and never finishes is closed by the room
 * ([ReplyWatch]), as a Pi does (satellite/tests/test_reply_stale.py): the
 * speaker is let go so the wake word is heard again. A fake clock.
 */
class ReplyWatchTest {
    private class Room(beats: Boolean = true) {
        var clock = 0L
        var speaker = false
        var closed = 0
        val watch = ReplyWatch { clock }.also { it.beats = beats }

        fun start() = watch.begin(22_050) { speaker = true }
        fun at(ms: Long, backlog: Boolean = false): Boolean {
            clock = ms
            return watch.expire(backlog) {
                closed += 1
                speaker = false
            }
        }
    }

    @Test
    fun aReplyThatNeverEndsIsClosedAfterTheDeadline() {
        val room = Room()
        room.start()
        assertFalse(room.at(ReplyWatch.STALE_MS - 1))
        assertTrue(room.speaker)
        assertTrue(room.at(ReplyWatch.STALE_MS))
        assertFalse(room.speaker)
        assertFalse(room.at(1_000_000))
        assertEquals(1, room.closed)
    }

    @Test
    fun aLongReplyWithSteadyAudioIsNotCut() {
        val room = Room()
        room.start()
        for (i in 1..100) {
            room.clock = i * 10_000L
            room.watch.audio()
            assertFalse(room.at(i * 10_000L + 5_000))
        }
        assertTrue(room.speaker)
    }

    @Test
    fun aSlowModelThatBeatsIsNotCut() {
        val room = Room()
        room.start()
        for (i in 1..20) {
            room.clock = i * 8_000L
            room.watch.beat()
            assertFalse(room.at(i * 8_000L + 7_000))
        }
    }

    @Test
    fun aPauseOfAFewSecondsIsNotCutWithOrWithoutBeats() {
        for (beats in listOf(true, false)) {
            val room = Room(beats)
            room.start()
            assertFalse(room.at(8_000))
        }
    }

    @Test
    fun anOlderServerGetsTheLongDeadline() {
        val room = Room(beats = false)
        room.start()
        assertFalse(room.at(ReplyWatch.STALE_NO_BEAT_MS - 1))
        assertTrue(room.at(ReplyWatch.STALE_NO_BEAT_MS))
    }

    @Test
    fun audioStillQueuedIsNotSilence() {
        val room = Room()
        room.start()
        assertFalse(room.at(500_000, backlog = true))
        assertFalse(room.at(500_000 + ReplyWatch.STALE_MS - 1))
        assertTrue(room.at(500_000 + ReplyWatch.STALE_MS))
    }

    @Test
    fun beatsForEverWithNoAudioDoNotHoldTheRoom() {
        val room = Room()
        room.start()
        room.clock = ReplyWatch.NO_AUDIO_MAX_MS
        room.watch.beat()
        assertTrue(room.at(ReplyWatch.NO_AUDIO_MAX_MS))
    }

    @Test
    fun aReplyThatEndedIsNotWatched() {
        val room = Room()
        room.start()
        room.watch.end()
        assertFalse(room.at(1_000_000))
        var reopened = 0
        room.watch.reopen { reopened += 1 }
        assertEquals(0, reopened)
    }

    @Test
    fun aReplyOpenWhenACaptureStartsIsStillWatched() {
        // Its speaker is still on: dropping it would leave the room deaf.
        val room = Room()
        room.start()
        room.watch.supersede()
        assertTrue(room.at(ReplyWatch.STALE_MS))
        assertFalse(room.speaker)
    }

    @Test
    fun aReplyClosedHereDoesNotComeBackOverACapture() {
        val room = Room()
        room.start()
        room.at(ReplyWatch.STALE_MS)
        room.watch.supersede()
        var reopened = 0
        room.watch.reopen { reopened += 1 }
        assertEquals(0, reopened)
    }

    @Test
    fun audioThatComesAfterAllReopensItAtItsRate() {
        val room = Room()
        room.start()
        room.at(ReplyWatch.STALE_MS)
        var rate = 0
        room.watch.reopen { rate = it }
        assertEquals(22_050, rate)
        assertTrue(room.at(room.clock + ReplyWatch.STALE_MS))
        assertEquals(2, room.closed)
    }
}
