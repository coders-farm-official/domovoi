package com.domovoi.app.ui.stage

import com.domovoi.app.R
import com.domovoi.app.away.AwayLink
import com.domovoi.app.away.AwayText
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** Away chat's real states to the designed ones (ui/stage/ChatStatus.kt). */
class ChatStatusTest {
    private fun stage(
        link: AwayLink = AwayLink.Idle,
        note: String? = null,
        waiting: Int = 0,
        goodbye: Boolean = false,
        answered: Boolean = false,
        line: String? = null,
        failedUnderMessage: Boolean = false,
    ) = chatStatus(ChatStatusInput(link, note, waiting, goodbye, answered, line, failedUnderMessage))

    private val failed = { l: String -> AwayLink.Failed(l) }

    @Test fun everyLinkAndNoteHasItsState() {
        val table = listOf(
            stage() to null,
            stage(AwayLink.Connecting()) to Stage.Connecting,
            stage(AwayLink.Connecting(starting = true)) to Stage.GettingReady,
            stage(AwayLink.Connected) to null,
            stage(failed(AwayText.UNREACHABLE)) to Stage.CantReach,
            stage(failed(AwayText.NOT_ANSWERING)) to Stage.NotAnswering,
            stage(failed(AwayText.STARTING)) to Stage.NotReady,
            stage(failed(AwayText.AWAY_OFF)) to Stage.Off,
            stage(failed(AwayText.INTERNET_OFF)) to Stage.InternetOff,
            stage(failed(AwayText.NOT_SET_UP)) to Stage.SetupAgain,
            stage(note = AwayText.AWAY_OFF) to Stage.Off,
            stage(note = AwayText.INTERNET_OFF) to Stage.InternetOff,
            stage(note = AwayText.NOT_SET_UP) to Stage.SetupAgain,
            stage(note = AwayText.SET_UP_AGAIN) to Stage.SetupAgain,
            stage(note = AwayText.MAY_NOT_BE_SET_UP) to Stage.SetupAgain,
            stage(note = AwayText.UNREACHABLE) to Stage.CantReach,
            stage(note = AwayText.NOT_ANSWERING) to Stage.NotAnswering,
            stage(note = AwayText.STARTING) to Stage.NotReady,
            stage(waiting = 1) to Stage.Waiting,
            stage(waiting = 2, goodbye = true) to Stage.Restarting,
            stage(failed(AwayText.UNREACHABLE), waiting = 1) to Stage.Waiting,
            stage(AwayLink.Connecting(), waiting = 1) to Stage.Waiting,
            stage(line = AwayText.UNREACHABLE) to Stage.CantReach,
        )
        table.forEachIndexed { i, (got, want) -> assertEquals("row $i", want, got.view?.stage) }
    }

    @Test fun aTurnedOffNoteBeatsWaitingAndTheLink() {
        assertEquals(Stage.Off, stage(AwayLink.Connecting(), AwayText.AWAY_OFF, waiting = 1).view?.stage)
        assertEquals(Stage.Off, stage(failed(AwayText.UNREACHABLE), AwayText.AWAY_OFF).view?.stage)
        // A session reset with the screen off keeps only the saved note.
        assertEquals(Stage.Off, stage(AwayLink.Idle, AwayText.AWAY_OFF, failedUnderMessage = true).view?.stage)
    }

    @Test fun aReplyStreamingAfterARetryIsNotWaiting() {
        val s = stage(AwayLink.Connected, waiting = 2)
        assertNull(s.view)
        assertTrue(s.connected)
    }

    @Test fun aFailedTryLooksStillAndAsksNobodyToWait() {
        val view = stage(failed(AwayText.STARTING)).view!!
        assertEquals(StageBadge.Pause, view.stage.badge)
        assertEquals(0L, StageMotion.periodMs(view.stage.scene))
        assertEquals(0, view.stage.slow)
        assertEquals(listOf(StageAction.TryNow, StageAction.WhySlow), view.actions)
        assertEquals(Stage.GettingReady, stage(AwayLink.Connecting(starting = true)).view!!.stage)
    }

    @Test fun aMessageIsOnThisPhoneOnlyUntilTheHouseStoresIt() {
        assertEquals(1, awayWaitingCount(1, unstored = true))
        assertEquals(0, awayWaitingCount(1, unstored = false))
    }

    @Test fun theSoftNoteKeepsItsOwnSentence() {
        val view = stage(note = AwayText.MAY_NOT_BE_SET_UP).view!!
        assertEquals(listOf(R.string.stage_setup_maybe_next), view.nextIds)
    }

    @Test fun connectingIsNotSaidOverAReplyOnScreen() {
        assertNull(stage(AwayLink.Connecting(), answered = true).view)
        assertNull(stage(AwayLink.Connecting(starting = true), answered = true).view)
        assertEquals("a failure is still said", Stage.CantReach, stage(failed(AwayText.UNREACHABLE), answered = true).view?.stage)
    }

    @Test fun onlyAConnectedLinkWithNothingInTheWayIsConnected() {
        assertTrue(stage(AwayLink.Connected).connected)
        assertFalse(stage(AwayLink.Connected, note = AwayText.AWAY_OFF).connected)
        assertFalse(stage(AwayLink.Connected, line = "a history that couldn't be read").connected)
        assertFalse(stage(AwayLink.Idle).connected)
        assertFalse(stage(failed(AwayText.UNREACHABLE)).connected)
    }

    @Test fun aSentenceWithNoStateIsShownAsItIs() {
        assertEquals("a history that couldn't be read", stage(AwayLink.Connected, line = "a history that couldn't be read").line)
        assertEquals(AwayText.BUSY, stage(line = AwayText.BUSY).line)
        assertNull(stage(line = AwayText.BUSY).view)
        // Connected since: an old "can't reach" of the history read is not a state.
        assertNull(stage(AwayLink.Connected, line = AwayText.UNREACHABLE).view)
        assertNull(stage(line = AwayText.UNREACHABLE, failedUnderMessage = true).view)
    }

    @Test fun readyPlaysOnceAndOnlyAfterARealWait() {
        val connecting = stage(AwayLink.Connecting())
        val connected = stage(AwayLink.Connected)
        val t = ReadyTracker()
        assertFalse("connected from the start", t.update(connected, 0))
        assertFalse(t.update(connecting, 1_000))
        assertFalse("a quick one", t.update(connected, 3_999))
        assertFalse(t.update(connecting, 10_000))
        assertFalse(t.update(stage(failed(AwayText.UNREACHABLE)), 11_000))
        assertTrue("three seconds from the first", t.update(connected, 13_000))
        assertFalse("once", t.update(connected, 20_000))
        // Idle in between is not connected, and starts the count again.
        assertFalse(t.update(connecting, 30_000))
        assertFalse(t.update(stage(), 40_000))
        assertFalse(t.update(connected, 41_000))
    }
}
