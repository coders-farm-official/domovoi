package com.domovoi.app.calls

import com.domovoi.app.ui.screens.chat.callButtonLabel
import kotlinx.serialization.json.Json
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** What the away call's screen and Call buttons show, and the gate. */
class AwayCallUiTest {
    @Test fun theGateIsShutWithoutTheLibrary() {
        // A JVM test has no libdomovoi_calls.so: no provider, nothing shows.
        assertFalse(com.domovoi.app.calls.direct.NativeCalls.available)
        assertNull(NativeDirectMedia.load())
        assertFalse(DirectCallMedia.available)
    }

    @Test fun theBindingsAddressesReadAsCandidates() {
        assertEquals(Candidate(6, "ipv6", "2606:4700::7", 50000), NativeDirectMedia.candidateOf("6|2606:4700::7|50000"))
        assertEquals(Candidate(4, "lan", "192.168.1.30", 50000), NativeDirectMedia.candidateOf("4|192.168.1.30|50000"))
        assertEquals(Candidate(4, "stun", "8.8.4.4", 41000), NativeDirectMedia.candidateOf("4|8.8.4.4|41000", "stun"))
        assertNull(NativeDirectMedia.candidateOf("4|8.8.4.4"))
        assertNull(NativeDirectMedia.candidateOf("4|8.8.4.4|0"))
    }

    @Test fun theCallsSocketTriesTheNextStunServerAtMostTwo() {
        val list = listOf("stun1.example.org" to 3478, "stun2.example.org" to 3478, "stun3.example.org" to 3478)
        val asked = mutableListOf<String>()
        // The first doesn't answer: the second's answer is the candidate.
        val c = NativeDirectMedia.stunCandidate(list) { host, _ ->
            asked += host
            if (host == "stun2.example.org") "4|8.8.4.4|41000" else null
        }
        assertEquals(Candidate(4, "stun", "8.8.4.4", 41000), c)
        assertEquals(listOf("stun1.example.org", "stun2.example.org"), asked)
        // None answers: at most two are asked, and no candidate.
        asked.clear()
        assertNull(NativeDirectMedia.stunCandidate(list) { host, _ -> null.also { asked += host } })
        assertEquals(NativeDirectMedia.MAX_STUN_SERVERS, asked.size)
        // The first answers: no other server is asked.
        asked.clear()
        NativeDirectMedia.stunCandidate(list) { host, _ -> "4|8.8.8.8|41001".also { asked += host } }
        assertEquals(listOf("stun1.example.org"), asked)
        assertNull("no list, nothing asked", NativeDirectMedia.stunCandidate(emptyList()) { _, _ -> error("asked") })
    }

    @Test fun pcmCrossesAsLittleEndianBytes() {
        val pcm = ShortArray(CallPacket.SAMPLES) { (it * 97 - 15_000).toShort() }
        val bytes = NativeDirectMedia.toBytes(pcm)
        assertEquals(640, bytes.size)
        assertEquals(0x68.toByte(), bytes[0]) // -15000 = 0xC568, low byte first
        assertEquals(0xC5.toByte(), bytes[1])
        assertEquals(pcm.toList(), NativeDirectMedia.toShorts(bytes).toList())
    }

    @Test fun connectingShowsTheRoomAndHangUpButNoLabel() {
        val v = AwayCallView.of(AwayCallState.Connecting("Kitchen", "Calling Kitchen…"), false, false)!!
        assertEquals("Kitchen", v.title)
        assertEquals("Calling Kitchen…", v.line)
        assertNull(v.label)
        assertTrue(v.inCall)
    }

    @Test fun liveShowsFutureProofOnlyWhenTheHouseSaidSo() {
        assertEquals("Future-proof", AwayCallView.of(AwayCallState.Live("Kitchen", true, null), false, false)!!.label)
        assertNull(AwayCallView.of(AwayCallState.Live("Kitchen", false, null), false, false)!!.label)
    }

    @Test fun liveSaysWhatTheRoomIsDoingThenThatItIsInACall() {
        assertEquals("Asking Kitchen…", AwayCallView.of(AwayCallState.Live("Kitchen", false, "Asking Kitchen…"), false, false)!!.line)
        assertEquals("In a call.", AwayCallView.of(AwayCallState.Live("Kitchen", false, null), false, false)!!.line)
        assertEquals("In a call. You're muted.", AwayCallView.of(AwayCallState.Live("Kitchen", false, null), true, false)!!.line)
    }

    @Test fun theButtonsSayWhatTheyWillDo() {
        val live = AwayCallState.Live("Kitchen", false, null)
        assertEquals("Mute", AwayCallView.of(live, false, false)!!.muteLabel)
        assertEquals("Unmute", AwayCallView.of(live, true, false)!!.muteLabel)
        assertEquals("Speaker", AwayCallView.of(live, false, false)!!.speakerLabel)
        assertEquals("Speaker off", AwayCallView.of(live, false, true)!!.speakerLabel)
    }

    @Test fun anEndedCallShowsItsLineAsWrittenAndOnlyClose() {
        val v = AwayCallView.of(AwayCallState.Ended("The kitchen's speaker is unplugged."), false, false)!!
        assertEquals("The kitchen's speaker is unplugged.", v.title)
        assertFalse(v.inCall)
        assertNull(v.label)
        assertNull(AwayCallView.of(AwayCallState.Idle, false, false))
    }

    @Test fun onlyRoomsThatCanTakeACallGetAButton() {
        val sats = Json.parseToJsonElement(
            """[{"room_id":"kitchen","full_duplex":true,"status":"online"},
                {"room_id":"office","full_duplex":false},
                {"room_id":"den-pi","full_duplex":true},
                {"room_id":"kitchen","full_duplex":true},
                {"full_duplex":true}]""",
        )
        val rooms = Json.parseToJsonElement(
            """{"rooms":[{"room_id":"kitchen","name":"Kitchen"},
                         {"room_id":"den","name":"Den","satellites":[{"satellite_id":"den-pi"}]}]}""",
        )
        assertEquals(listOf(CallRoom("kitchen", "Kitchen"), CallRoom("den-pi", "Den")), CallRoom.fromHouse(sats, rooms))
        assertEquals(listOf(CallRoom("kitchen", "kitchen"), CallRoom("den-pi", "den-pi")), CallRoom.fromHouse(sats, null))
    }

    @Test fun theRoomsAreKeptAndReadBack() {
        val list = listOf(CallRoom("kitchen", "Kitchen"), CallRoom("den", "Den \"upstairs\""))
        assertEquals(list, CallRoom.decode(CallRoom.encode(list)))
        assertEquals(emptyList<CallRoom>(), CallRoom.decode(null))
        assertEquals(emptyList<CallRoom>(), CallRoom.decode("not json"))
    }

    @Test fun callButtonsShowOnlyWhenAwayCallingCanWork() {
        val rooms = listOf(CallRoom("kitchen", "Kitchen"))
        assertTrue(awayCallButtonsShown(true, rooms))
        assertFalse(awayCallButtonsShown(false, rooms))
        assertFalse(awayCallButtonsShown(true, emptyList()))
        assertEquals("Call Kitchen", callButtonLabel(rooms[0]))
    }

    @Test fun callButtonsNeedThePhonesInternetAndNothingElseOfTheHouse() {
        val rooms = listOf(CallRoom("kitchen", "Kitchen"))
        assertTrue(awayCallButtonsShown(true, rooms, internet = true))
        assertFalse(awayCallButtonsShown(true, rooms, internet = false))
        assertTrue(awayCallsNeedInternetLine(internet = false, rooms = rooms))
        assertFalse(awayCallsNeedInternetLine(internet = true, rooms = rooms))
        assertFalse(awayCallsNeedInternetLine(internet = false, rooms = emptyList()))
        assertEquals("Calls need an internet connection.", CALLS_NEED_INTERNET)
        assertTrue(internetWorks(hasInternet = true, validated = true))
        assertFalse(internetWorks(hasInternet = true, validated = false))
        assertFalse(internetWorks(hasInternet = false, validated = true))
    }

    @Test fun losingAnOldNetworkDoesNotHideTheButtonsOnTheNewOne() {
        val t = InternetTracker()
        t.onCapabilities("wifi", true)
        t.onCapabilities("cell", true) // moved to mobile data
        t.onLost("wifi")               // the old one's loss arrives late
        assertTrue(t.works)
        t.onLost("cell")
        assertFalse(t.works)
        t.onCapabilities("wifi", false) // connected, not validated
        assertFalse(t.works)
        t.onCapabilities("wifi", true)  // validated: back
        assertTrue(t.works)
    }

    @Test fun aLinkFailureIsSaidPlainly() {
        assertEquals("The call couldn't connect in time.", AwayCallText.linkFailed("timeout"))
        // The phone's own link heard nothing: never "no address".
        assertEquals(AwayCallText.NO_WAY_THROUGH, AwayCallText.linkFailed("no_direct_path"))
        assertEquals(AwayCallText.NO_WAY_THROUGH, AwayCallText.ended("no_direct_path"))
        assertEquals("The call didn't connect in time. Try again, or try from another network.", AwayCallText.ended("timeout"))
        assertEquals("The call couldn't connect.", AwayCallText.linkFailed("anything"))
    }
}
