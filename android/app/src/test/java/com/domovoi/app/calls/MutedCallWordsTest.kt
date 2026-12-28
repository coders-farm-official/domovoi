package com.domovoi.app.calls

import com.domovoi.app.dropin.peerMicNote
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** What a person reads when a room's Mute refuses or ends a call. */
class MutedCallWordsTest {
    private val ended = "That room's microphone was muted, so the call ended."
    private val muted = "That room's microphone is muted."

    @Test fun aCallEndedByAMute() {
        assertEquals(ended, CallsText.ended("target_muted"))
        assertEquals(ended, AwayCallText.ended("target_muted"))
    }

    @Test fun aCallRefusedForAMute() {
        assertEquals("The house's sentence.", AwayCallText.forErr("target_muted", "The house's sentence."))
        assertEquals(muted, AwayCallText.forErr("target_muted", ""))
        assertEquals(muted, CallsText.answerLost("target_muted"))
    }

    @Test fun theRoomMutedDuringAPersonsCall() {
        fun note(json: String) = peerMicNote(Json.parseToJsonElement(json).jsonObject)
        assertEquals(
            "The kitchen muted its microphone.",
            note("""{"type":"peer_mic","muted":true,"detail":"The kitchen muted its microphone."}"""),
        )
        assertEquals("The room muted its microphone.", note("""{"type":"peer_mic","muted":true}"""))
        assertNull(note("""{"type":"peer_mic","muted":false,"detail":""}"""))
        assertNull(note("""{"type":"peer_mic","muted":"true"}"""))
        assertNull(note("""{"type":"peer_mic"}"""))
    }
}
