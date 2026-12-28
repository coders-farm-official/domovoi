package com.domovoi.app.roommode

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import kotlin.concurrent.thread

/** One turn per wake word, the phone's side, against the frames in
 *  docs/uml/satellite-fixtures.json `room_turns` (the core's and the Pi's
 *  tests read them too). */
class WakeClaimTest {
    private val turns: JsonObject by lazy {
        val path = System.getProperty("domovoi.satellite.fixtures")
            ?: File(System.getProperty("domovoi.repo.dir") ?: "../..", "docs/uml/satellite-fixtures.json").path
        (Json.parseToJsonElement(File(path).readText()) as JsonObject)["room_turns"]!!.jsonObject
    }

    private fun frame(name: String) = RoomProtocol.parse(turns[name]!!.toString())
    private fun grant(name: String) = frame(name) as RoomProtocol.ServerFrame.WakeGrant

    @Test fun thePhonesFramesAreTheFixtures() {
        assertEquals(turns["claim"], RoomProtocol.wakeClaim(7, "hey_jarvis", 0.91f, -52.04))
        assertEquals(turns["quiet_end"], RoomProtocol.quietEnd(3, 52, WakeClaim.STOPPED))
        val start = RoomProtocol.utteranceStart("wake_word", 1, 0, null, 0.91f, "hey_jarvis", claim = 7)
        for ((k, v) in turns["owner_utterance_start"]!!.jsonObject) assertEquals(k, v, start[k])
        // A follow-up never carries the claim; no floor is null.
        assertFalse("claim" in RoomProtocol.utteranceStart("followup", 2, 0, null, claim = 7))
        assertEquals(JsonNull, RoomProtocol.wakeClaim(1, "hey_jarvis", null, null)["floor_dbfs"])
        assertEquals("0.0", RoomProtocol.wakeClaim(1, "hey_jarvis", null, null)["score"]!!.jsonPrimitive.content)
    }

    @Test fun theCoresFramesAreRead() {
        assertEquals(RoomProtocol.ServerFrame.WakeGrant(7, quiet = false), grant("grant_owner"))
        assertEquals(RoomProtocol.ServerFrame.WakeGrant(3, quiet = true, streamMs = 2000), grant("grant_quiet"))
        assertEquals(RoomProtocol.ServerFrame.CaptureKeep(3), frame("capture_keep"))
        assertEquals(RoomProtocol.ServerFrame.EndCapture(null, 3), frame("end_capture_quiet"))
    }

    @Test fun aServerThatDoesNotKnowTheMessageIsNeverSentIt() {
        for (f in listOf(RoomProtocol.wakeClaim(1, "w", 0.9f, null), RoomProtocol.quietEnd(1, 0, "limit"))) {
            assertFalse(RoomProtocol.maySend(f, setOf("speech_pause", "health")))
            assertTrue(RoomProtocol.maySend(f, setOf(WakeClaim.ABILITY)))
        }
    }

    @Test fun theAnswerDecidesAsThePiDoes() {
        assertEquals(WakeClaim.Role.OWNER, WakeClaim.decide(null).role)
        assertTrue(WakeClaim.decide(null).failedOpen)
        assertEquals(WakeClaim.Role.OWNER, WakeClaim.decide(grant("grant_owner")).role)
        val q = WakeClaim.decide(grant("grant_quiet"))
        assertEquals(WakeClaim.Role.QUIET, q.role)
        assertEquals(66, q.streamFrames)
        fun quiet(ms: Int) = WakeClaim.decide(RoomProtocol.ServerFrame.WakeGrant(1, true, ms))
        assertEquals(WakeClaim.Role.STAND_DOWN, quiet(0).role)
        assertEquals(WakeClaim.Role.STAND_DOWN, quiet(-5).role)
        assertEquals(WakeClaim.MAX_STREAM_MS / 30, quiet(600_000).streamFrames)
        assertEquals(150L, WakeClaim.FAIL_OPEN_MS)
    }

    @Test fun theFloorIsTheMedianBeforeThePhrase() {
        // 66 frames of room, then the 30 frames of the wake phrase, left out.
        val levels = List(33) { -60.0 } + List(33) { -40.0 } + List(30) { -10.0 }
        assertEquals(-60.0, WakeClaim.floorDbfs(levels)!!, 1e-9)
        assertNull(WakeClaim.floorDbfs(List(30) { -50.0 }))
        assertNull(WakeClaim.floorDbfs(List(19) { -50.0 } + List(30) { -10.0 }))
        // Digital silence is no level.
        assertNull(WakeClaim.floorDbfs(List(66) { -120.0 } + List(30) { -10.0 }))
        assertEquals(96, WakeClaim.PRE_WAKE_FRAMES)
    }

    @Test fun aGrantWakesTheWaitingClaim() {
        val book = ClaimBook()
        val claim = book.open()
        val t = thread { Thread.sleep(20); book.onGrant(RoomProtocol.ServerFrame.WakeGrant(claim, false)) }
        assertEquals(false, book.await(claim, 2_000)?.quiet)
        t.join()
        assertEquals(claim + 1, book.open())
    }

    @Test fun noGrantFailsOpenAndALateQuietRevokesTheTurn() {
        val book = ClaimBook()
        val claim = book.open()
        assertNull(book.await(claim, 10))
        assertFalse(book.revoked(claim))
        // Another claim's grant, or a late `owner`, changes nothing.
        assertNull(book.onGrant(RoomProtocol.ServerFrame.WakeGrant(claim + 5, true)))
        assertNull(book.onGrant(RoomProtocol.ServerFrame.WakeGrant(claim, false)))
        assertEquals(claim, book.onGrant(RoomProtocol.ServerFrame.WakeGrant(claim, true, 2000)))
        assertTrue(book.revoked(claim))
        // A revoked turn is no quiet stream.
        assertFalse(book.onKeep(claim))
    }

    @Test fun keepAndStopReachOnlyTheQuietStreamTheyName() {
        val book = ClaimBook()
        val claim = book.open()
        val t = thread { Thread.sleep(20); book.onGrant(RoomProtocol.ServerFrame.WakeGrant(claim, true, 2000)) }
        assertEquals(true, book.await(claim, 2_000)?.quiet)
        t.join()
        assertFalse(book.onKeep(claim + 1))
        assertFalse(book.onEndCapture(null))
        assertFalse(book.kept)
        assertTrue(book.onKeep(claim))
        assertTrue(book.kept)
        assertTrue(book.onEndCapture(claim))
        assertTrue(book.stopped)
        book.endQuiet()
        assertFalse(book.onKeep(claim))
    }

    @Test fun theSessionEndingFailsAWaitingClaimOpenAndStopsAQuietStream() {
        val book = ClaimBook()
        val claim = book.open()
        val t = thread { Thread.sleep(20); book.abort() }
        assertNull(book.await(claim, 5_000))
        t.join()
        val next = book.open()
        val g = thread { Thread.sleep(20); book.onGrant(RoomProtocol.ServerFrame.WakeGrant(next, true, 900)) }
        book.await(next, 2_000)
        g.join()
        book.abort()
        assertTrue(book.stopped)
    }

    @Test fun aQuietStreamEndsAtItsLimitUnlessKept() {
        val s = QuietStream(limit = 3, maxFrames = 100, silenceLimit = 2)
        repeat(3) {
            assertNull(s.due(kept = false))
            assertNull(s.sent(isSpeech = true, kept = false))
        }
        assertEquals("limit", s.due(kept = false))
        // Kept: on past the limit, to the phone's own end of speech.
        assertNull(s.due(kept = true))
        assertNull(s.sent(isSpeech = false, kept = true))
        assertEquals("vad_silence_after_speech", s.sent(isSpeech = false, kept = true))
        assertEquals(5, s.frames)
    }

    @Test fun aKeptQuietStreamStopsAtTheLongestCapture() {
        val s = QuietStream(limit = 1, maxFrames = 2, silenceLimit = 40)
        repeat(2) { s.sent(isSpeech = false, kept = true) }
        assertEquals("max_record_seconds", s.due(kept = true))
    }

    /** The engine claims before it stops the music or makes a sound, and
     *  only where the core and the room say so. */
    @Test fun theEngineClaimsBeforeTheChimeAndTheMusicStop() {
        val src = engineSource()
        val turn = src.substringAfter("private fun turn(mic").substringBefore("\n    }\n")
        assertTrue(turn.indexOf("claimWake(") in 0 until turn.indexOf("turnAfterWake("))
        assertFalse("music.stop()" in turn)
        assertTrue("ready && roomClaim && WakeClaim.ABILITY in features" in src)
        // A late `quiet` is looked for after the capture is there to be
        // ended, and before `utterance_start`.
        val capture = src.substringAfter("private fun capture(").substringBefore("\n    }\n")
        val asked = capture.indexOf("claims.revoked(claim)")
        assertTrue(asked > capture.indexOf("endCaptureFor = null"))
        assertTrue(asked < capture.indexOf("utteranceStart("))
    }

    @Test fun aStoppedCaptureTellsTheCoreAtOnce() {
        // Muted mid-command: the capture and its turn are named.
        assertEquals(turns["capture_cancel"], WakeClaim.stoppedFrame(7, revoked = false, utt = 1))
        // A follow-up, or a room that doesn't claim: the capture alone.
        assertEquals(RoomProtocol.captureCancel(null, 4, "muted"), WakeClaim.stoppedFrame(null, false, 4))
        // Muted in the chime: the turn alone.
        assertEquals(RoomProtocol.captureCancel(7, null, "muted"), WakeClaim.stoppedFrame(7, false, null))
        // Answered `quiet` late, nothing started: the quiet stream closes.
        assertEquals(turns["quiet_end_revoked"], WakeClaim.stoppedFrame(3, revoked = true, utt = null))
        // Nothing claimed, nothing started: bare, so paused music returns.
        assertEquals(RoomProtocol.captureCancel(null, null, "muted"), WakeClaim.stoppedFrame(null, false, null))
        // Only to a core that lists it.
        val f = WakeClaim.stoppedFrame(7, false, 1)!!
        assertFalse(RoomProtocol.maySend(f, setOf(WakeClaim.ABILITY)))
        assertTrue(RoomProtocol.maySend(f, setOf(WakeClaim.ABILITY, "capture_cancel")))
    }

    @Test fun onlyAPersonsMuteSaysMuted() {
        // Room mode stopping: nobody muted, so the turn is not to pass on.
        val gate = MicSendGate(muted = false)
        val atWake = gate.mutes
        assertEquals("stopped", WakeClaim.noCaptureReason(gate, atWake))
        assertEquals(
            RoomProtocol.captureCancel(7, null, "stopped"),
            WakeClaim.stoppedFrame(7, false, null, WakeClaim.noCaptureReason(gate, atWake)),
        )
        // A Mute since the wake, still on or already undone.
        gate.set(true)
        assertEquals("muted", WakeClaim.noCaptureReason(gate, atWake))
        gate.set(false)
        assertEquals("muted", WakeClaim.noCaptureReason(gate, atWake))
        // Muted from the start.
        val muted = MicSendGate(muted = true)
        assertEquals("muted", WakeClaim.noCaptureReason(muted, muted.mutes))
    }

    @Test fun aCallOpeningMidCommandCancelsIt() {
        val takes = setOf(WakeClaim.ABILITY, "capture_cancel")
        assertTrue(WakeClaim.cancelledByCall(inCall = true, startedInCall = false, serverEnded = false, features = takes))
        // No call, a command said during one, one already being answered,
        // or a core without the frame: it goes on.
        assertFalse(WakeClaim.cancelledByCall(false, false, false, takes))
        assertFalse(WakeClaim.cancelledByCall(true, true, false, takes))
        assertFalse(WakeClaim.cancelledByCall(true, false, true, takes))
        assertFalse(WakeClaim.cancelledByCall(true, false, false, setOf(WakeClaim.ABILITY)))
        assertEquals(turns["capture_cancel_call"], WakeClaim.stoppedFrame(7, false, 1, WakeClaim.CALL))
        val src = engineSource()
        val capture = src.substringAfter("private fun capture(").substringBefore("\n    }\n")
        assertEquals(3, capture.split("WakeClaim.cancelledByCall(").size - 1)
        assertTrue("gate.mutes != mutesAtWake" in src)
        assertTrue("calledInCall = true" in src.substringAfter("private fun callCommand("))
    }

    @Test fun muteReachesAQuietStreamLiveOrOver() {
        assertEquals("muted", WakeClaim.micStopReason(mutedRead = true))
        assertEquals("stopped", WakeClaim.micStopReason(mutedRead = false))
        assertEquals(RoomProtocol.captureCancel(3, null, "muted"), WakeClaim.muteQuietFrame(3, 0L))
        assertEquals(RoomProtocol.captureCancel(3, null, "muted"), WakeClaim.muteQuietFrame(3, 60_000L))
        assertNull(WakeClaim.muteQuietFrame(3, 60_001L))
        assertNull(WakeClaim.muteQuietFrame(null, 0L))
        // A call says the same of a stream as mute does, whatever ended it.
        assertEquals("call", WakeClaim.quietReason(inCall = true, reason = "limit"))
        assertEquals("muted", WakeClaim.quietReason(inCall = false, reason = "muted"))
    }

    @Test fun aLateMuteThatWasNotHeardGoesAgainAfterReady() {
        val late = WakeClaim.LateMute()
        val frame = RoomProtocol.captureCancel(3, null, "muted")
        assertNull(late.onReady(0L))
        assertEquals(frame, late.mute(3, sinceMs = 5_000L, now = 100_000L))
        // Offline or not, it goes once more after the next `ready`, once.
        assertEquals(frame, late.onReady(160_000L))
        assertNull(late.onReady(160_001L))
        // The window is measured from the mute.
        late.mute(3, 0L, 100_000L)
        assertNull(late.onReady(160_001L))
        // A quiet stream too old at the mute is nothing to say.
        assertNull(late.mute(4, sinceMs = 61_000L, now = 200_000L))
        assertNull(late.onReady(200_001L))
    }

    @Test fun theEngineUsesTheLateMuteAndTheStopReasons() {
        val src = engineSource()
        assertTrue("lateMute.mute(" in src.substringAfter("fun setMuted(").substringBefore("\n    }\n"))
        assertTrue("lateMute.onReady(" in src.substringAfter("private fun onReady(").substringBefore("\n    }\n"))
        assertTrue("WakeClaim.micStopReason(n == RoomMic.MUTED)" in src)
        assertTrue("WakeClaim.quietReason(inCall, reason)" in src)
    }

    @Test fun aRevokedTurnDoesNotListenOn() {
        assertTrue(WakeClaim.listensOn(ExitReason.SERVER, speaking = true, revoked = false))
        assertFalse(WakeClaim.listensOn(ExitReason.SERVER, speaking = true, revoked = true))
        assertFalse(WakeClaim.listensOn(ExitReason.SERVER, speaking = false, revoked = false))
        assertFalse(WakeClaim.listensOn(ExitReason.SILENCE, speaking = true, revoked = false))
    }

    /** The engine needs a phone, so only its wiring is read here: each way
     *  out with no `utterance_end` tells the core. */
    @Test fun everyWayOutWithNoUtteranceEndIsWired() {
        val src = engineSource()
        val after = src.substringAfter("private fun turnAfterWake(").substringBefore("private fun playAndDrop(")
        assertEquals(1, after.split("tellStopped(claim, null)").size - 1)
        // The way out after the loop is also room mode stopping, so it asks
        // which it was.
        assertTrue("tellStopped(claim, null, WakeClaim.noCaptureReason(gate, mutesAtWake))" in after)
        val capture = src.substringAfter("private fun capture(").substringBefore("\n    }\n")
        assertEquals(2, capture.split("tellStopped(claim, null)").size - 1)
        assertTrue("tellStopped(claim, utt)" in capture)
        assertTrue("WakeClaim.listensOn(" in capture)
    }

    private fun engineSource(): String {
        val repo = System.getProperty("domovoi.repo.dir")?.let(::File)
        return listOfNotNull(
            repo?.let { File(it, "android/app/src/main/java/com/domovoi/app/roommode/RoomEngine.kt") },
            File("src/main/java/com/domovoi/app/roommode/RoomEngine.kt"),
        ).first { it.isFile }.readText().replace("\r\n", "\n")
    }
}
