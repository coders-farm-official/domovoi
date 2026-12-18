package com.domovoi.app.net

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream

/** R8 friend pictures: size from the listing before any fetch, never the app's own viewer. */
class FriendPictureTest {

    @Test fun overTheLimitIsTooBigFromTheListingAlone() {
        assertEquals(FriendPicture.Verdict.TooBig, FriendPicture.verdict(FriendPicture.MAX_BYTES + 1))
        assertEquals(FriendPicture.Verdict.Fetch, FriendPicture.verdict(FriendPicture.MAX_BYTES))
        assertEquals(FriendPicture.Verdict.Fetch, FriendPicture.verdict(0))
    }

    @Test fun noSizeOrANegativeOneIsSaveOnlyToo() {
        assertEquals(FriendPicture.Verdict.TooBig, FriendPicture.verdict(null))
        assertEquals(FriendPicture.Verdict.TooBig, FriendPicture.verdict(-1))
        // A size that isn't a number reads as null in the listing (coerceInputValues).
        val e = com.domovoi.app.ui.screens.files.FileEntry(name = "a.jpg", rel = "a.jpg", size = null)
        assertEquals(FriendPicture.Verdict.TooBig, FriendPicture.verdict(e.size))
        val parsed = com.domovoi.app.net.DomovoiJson.decodeFromString(
            com.domovoi.app.ui.screens.files.FileEntry.serializer(), """{"name":"a.jpg","rel":"a.jpg","size":"abc"}""",
        )
        assertEquals(FriendPicture.Verdict.TooBig, FriendPicture.verdict(parsed.size))
        fun sizeOf(raw: String) = com.domovoi.app.net.DomovoiJson.decodeFromString(
            com.domovoi.app.ui.screens.files.FileEntry.serializer(), """{"name":"a","rel":"a","size":$raw}""",
        ).size
        assertEquals(1234L, sizeOf("1234"))
        assertEquals(-1L, sizeOf("-1"))
        for (bad in listOf("null", "12.5", "{}", "[1]", "true")) assertEquals(bad, null, sizeOf(bad))
    }

    @Test fun aFriendsPictureNeverRoutesToTheInAppViewerByKind() {
        assertFalse(FriendPicture.viewsInApp(received = true, kind = "image"))
        assertTrue(FriendPicture.viewsInApp(received = false, kind = "image"))
        assertFalse(FriendPicture.viewsInApp(received = false, kind = "pdf"))
    }

    @Test fun theBytesAreCappedWhileTheyStream() {
        val ok = ByteArrayOutputStream()
        assertEquals(100L, FriendPicture.copyCapped(ByteArrayInputStream(ByteArray(100)), ok, 100))
        assertThrows(FriendPicture.TooBigException::class.java) {
            FriendPicture.copyCapped(ByteArrayInputStream(ByteArray(101)), ByteArrayOutputStream(), 100)
        }
    }

    @Test fun photoDetailsCapsAFriendsPictureAndTreatsUnknownAsAFriends() {
        val big = FriendPicture.MAX_BYTES + 1
        assertEquals(FriendPicture.Plan.Plain, FriendPicture.plan(false, big))
        assertEquals(FriendPicture.Plan.SaveOnly, FriendPicture.plan(true, big))
        assertEquals(FriendPicture.Plan.SaveOnly, FriendPicture.plan(null, big))
        assertEquals(FriendPicture.Plan.Capped, FriendPicture.plan(true, 10))
        assertEquals(FriendPicture.Plan.SaveOnly, FriendPicture.plan(null, null))
        assertEquals(FriendPicture.Plan.SaveOnly, FriendPicture.plan(true, null))
        assertEquals(FriendPicture.Plan.SaveOnly, FriendPicture.plan(true, -5))
        assertEquals("not a friend's: no cap", FriendPicture.Plan.Plain, FriendPicture.plan(false, null))
    }
}
