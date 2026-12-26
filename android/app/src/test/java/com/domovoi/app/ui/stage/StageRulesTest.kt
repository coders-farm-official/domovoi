package com.domovoi.app.ui.stage

import com.domovoi.app.calls.AwayReach
import com.domovoi.app.calls.reachBadge
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** The slow line, the announcements, the buttons, the header and the motion. */
class StageRulesTest {
    @Test fun theSlowLineComesInTimeOrWhenTheCountdownRunsOut() {
        assertNull(stageSlowAt(Stage.CantReach, 1_000, null))
        assertEquals(21_000L, stageSlowAt(Stage.Connecting, 1_000, null))
        assertEquals(121_000L, stageSlowAt(Stage.GettingReady, 1_000, null))
        assertEquals(61_000L, stageSlowAt(Stage.GettingReady, 1_000, 61_000))
        assertEquals("a countdown already over", 1_000L, stageSlowAt(Stage.GettingReady, 1_000, 10))
        assertEquals("only getting ready has a countdown", 21_000L, stageSlowAt(Stage.Connecting, 1_000, 5_000))
    }

    @Test fun aSlowChatStateOffersWhy() {
        assertEquals(listOf(StageAction.DontSend), StageView(Stage.Restarting).actions)
        assertEquals(listOf(StageAction.DontSend, StageAction.WhySlow), StageView(Stage.Restarting, slow = true).actions)
        assertEquals(listOf(StageAction.WhySlow), StageView(Stage.Connecting, slow = true).actions)
        // The microphone may be live before the room answers: Mute stays.
        assertEquals(
            listOf(StageAction.Mute, StageAction.Speaker, StageAction.HangUp),
            StageView(Stage.Asking, slow = true).actions,
        )
    }

    @Test fun gettingReadyAfterAFailedTryOffersTryNowAndNoWait() {
        val view = StageView(Stage.GettingReady, stalled = true, slow = true)
        assertEquals(listOf(StageAction.TryNow, StageAction.WhySlow), view.actions)
        assertEquals(StageView(Stage.GettingReady).nextIds, view.nextIds)
    }

    /** The call screen's window provides no LocalApp: reading it there crashes. */
    @Test fun theCallScreenPassesCallsToTheWatch() {
        val file = listOf("src/main/java", "app/src/main/java")
            .map { java.io.File(it, "com/domovoi/app/calls/CallActivity.kt") }.first { it.isFile }
        val text = file.readText()
        assertTrue("AwayCallWatch(calls)" in text)
        assertFalse("AwayCallWatch()" in text)
        assertFalse("LocalApp" in text)
    }

    @Test fun theSameStateWithinHalfAMinuteIsSilent() {
        val m = AnnounceMemory()
        assertTrue(m.shouldAnnounce("connecting", 0))
        assertTrue(m.shouldAnnounce("waiting", 1_000))
        assertFalse(m.shouldAnnounce("connecting", 5_000))
        assertFalse("counted from the last time", m.shouldAnnounce("connecting", 34_000))
        assertTrue(m.shouldAnnounce("connecting", 64_000))
    }

    @Test fun theSpokenLine() {
        assertEquals("Can't reach. Can't reach your house. It may be off.", stageSpoken("Can't reach", "Can't reach your house", "It may be off."))
        assertEquals("Connected. In a call with Kitchen.", stageSpoken("Connected", "In a call with Kitchen", ""))
    }

    @Test fun theHeaderNeverShowsReachableUnlessItIs() {
        AwayReach.entries.forEach { r ->
            assertEquals(r == AwayReach.Reachable, reachBadge(r)?.second == StageTone.Ok)
        }
        assertNull("nothing being looked for, nothing claimed", reachBadge(AwayReach.Unknown))
    }

    @Test fun theWalkingCatNeverReachesTheDoor() {
        (0L..12_000L step 33).forEach { t ->
            val p = StageMotion.pose(StageScene.Connecting, t)
            // The cat's head is 48 units right of the walk; the door starts at 178.
            assertTrue("at $t: ${p.walk}", p.walk <= 62f)
            assertEquals(1f, p.door, 0f)
        }
    }

    @Test fun gettingReadyNeverLeavesTheWindowLit() {
        (0L..6_000L step 33).forEach { t -> assertTrue(StageMotion.pose(StageScene.GettingReady, t).glow <= 0.5f) }
        assertEquals(0f, StageMotion.pose(StageScene.GettingReady, 2_900).glow, 0f)
    }

    @Test fun onlyTheHouseAnsweringOpensTheDoor() {
        StageScene.entries.filter { it != StageScene.Ready }.forEach { scene ->
            (0L..12_000L step 100).forEach { t ->
                assertEquals("$scene", 1f, StageMotion.pose(scene, t).door, 0f)
            }
        }
        assertEquals(0.18f, StageMotion.pose(StageScene.Ready, 2_000).door, 0f)
    }

    @Test fun aSceneThatPlaysOnceHoldsItsStill() {
        StageScene.entries.filter { StageMotion.once(it) }.forEach { scene ->
            assertEquals(StageMotion.still(scene), StageMotion.pose(scene, StageMotion.periodMs(scene) + 1))
        }
        listOf(StageScene.Off, StageScene.Ended).forEach { assertEquals(0L, StageMotion.periodMs(it)) }
    }
}
