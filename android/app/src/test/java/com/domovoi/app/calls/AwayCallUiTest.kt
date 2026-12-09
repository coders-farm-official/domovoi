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
    @Test fun theGateStaysShutUntilTheNativeLibraryIsWiredIn() {
        assertFalse(NativeDirectMedia.ENABLED)
        assertNull(NativeDirectMedia.load())
        assertFalse(DirectCallMedia.available)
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

    @Test fun aLinkFailureIsSaidPlainly() {
        assertEquals("The call couldn't connect in time.", AwayCallText.linkFailed("timeout"))
        assertEquals(AwayCallText.REASONS["no_direct_path"], AwayCallText.linkFailed("no_direct_path"))
        assertEquals("The call couldn't connect.", AwayCallText.linkFailed("anything"))
    }
}
