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
        assertEquals(FriendPicture.Verdict.Fetch, FriendPicture.verdict(null))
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
        assertEquals(FriendPicture.Plan.Capped, FriendPicture.plan(null, null))
    }
}
