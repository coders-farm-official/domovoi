package com.domovoi.app.ui.screens.documents

import com.domovoi.app.net.ApiException
import com.domovoi.app.net.apiErrorMessage
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.IOException

/**
 * What the text and sheet editors say when a file won't load (Testing
 * FS-1): the house's own sentence, never "409 Conflict". A file from a
 * friend house is refused with `{"detail": {"code": "received_item",
 * "message": ...}}` (documents.py `_not_received`).
 */
class EditorLoadTextTest {
    private fun refused(status: Int, reason: String, body: String) =
        ApiException(status, apiErrorMessage(status, reason, body), body = body)

    private val received = refused(
        409, "Conflict",
        """{"detail":{"code":"received_item","message":"This file came from a friend's house, so Domovoi doesn't open it here. Download it, or make your own copy first."}}""",
    )

    @Test fun aReceivedFileSaysTheHousesSentence() {
        assertEquals(
            "This file came from a friend's house, so Domovoi doesn't open it here. Download it, or make your own copy first.",
            editorLoadText(received),
        )
        assertTrue(refusedAsReceived(received))
    }

    @Test fun neverABareStatus() {
        for (e in listOf(
            refused(409, "Conflict", ""),
            refused(409, "Conflict", """{"detail":"Conflict"}"""),
            refused(500, "Internal Server Error", "oops"),
        )) {
            val text = editorLoadText(e)
            assertFalse(text, text.contains("409") || text.contains("500") || text.contains("Conflict"))
            assertEquals("Loading failed. Try again.", text)
            assertFalse(refusedAsReceived(e))
        }
        assertEquals("Loading failed (offline?)", editorLoadText(IOException("timeout")))
    }

    @Test fun aStringDetailIsShownAsSent() {
        val e = refused(404, "Not Found", """{"detail":"notes.txt not found"}""")
        assertEquals("notes.txt not found", editorLoadText(e))
        assertFalse(refusedAsReceived(e))
    }
}
