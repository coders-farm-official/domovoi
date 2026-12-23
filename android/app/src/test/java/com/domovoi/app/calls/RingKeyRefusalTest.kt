package com.domovoi.app.calls

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Test

/** A refused ring key is said in a sentence, never as the house's code. */
class RingKeyRefusalTest {
    @Test fun everyCodeIsASentence() {
        for (code in listOf("lan_only", "guest", "device_key_required", "not_claimed", "bad_key", "something_new")) {
            assertFalse(code, CallsApi.ringKeyRefusal(code).contains(code))
        }
        assertEquals(CallsText.BAD_KEY, CallsApi.ringKeyRefusal("bad_key"))
        assertEquals(CallsText.RING_KEY_REFUSED, CallsApi.ringKeyRefusal("something_new"))
    }
}
