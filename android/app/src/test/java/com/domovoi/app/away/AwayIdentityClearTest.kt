package com.domovoi.app.away

import com.domovoi.app.net.PersonScope
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Test

/**
 * Away chat's cached state belongs to the identity it was opened as: when
 * who the phone is changes, the pictures it holds from its chats, the AI-off
 * notice it heard and the link itself go before the change returns (the
 * app's identity clear calls AwayLinks.stopAll; net/PersonScope.kt).
 */
class AwayIdentityClearTest {

    private class NoTor : AwayTransport {
        override suspend fun open(e: AwayEnrolment): AwayStream = throw java.io.IOException("not in this test")
        override fun stop() {}
    }

    @Test fun anIdentityChangeClearsAwayChatsCachedState() {
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
        try {
            val session = AwaySession(NoTor(), { null }, "1.5.0", scope)
            session.holdPicture(41L, byteArrayOf(1, 2, 3))
            session.noteAiOff(true, "The house's AI is off.")

            val person = PersonScope(
                PersonScope.Key.of("http://192.168.1.20:6369", "android-1a2b", "t", false, "k", 7L, false, false),
            )
            person.onChange { _, _ -> AwayLinks.stopAll() }
            person.update(person.key.copy(personId = null)) // "this is not me"

            assertNull(session.heldPicture(41L))
            assertFalse(session.aiOff.value)
            assertNull(session.aiOffNotice.value)
            assertEquals(AwayLink.Idle, session.link.value)
        } finally {
            scope.cancel()
        }
    }
}
