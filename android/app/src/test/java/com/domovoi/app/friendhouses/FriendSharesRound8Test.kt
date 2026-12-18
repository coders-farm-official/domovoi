package com.domovoi.app.friendhouses

import com.domovoi.app.net.DomovoiJson
import com.domovoi.app.ui.screens.photos.PhotoAlbum
import com.domovoi.app.ui.screens.photos.addPickLine
import com.domovoi.app.ui.screens.photos.sharedWithLine
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** Security round 8: wording that is true of the house, the shared-album line, the unchecked line. */
class FriendSharesRound8Test {
    @Test fun aReceivedFileIsNotSaidToBeUnreadByTheHouse() {
        val tip = FhShareWords.FILE_RECEIVED_TIP
        assertFalse(tip.contains("doesn’t open it or read it"))
        assertTrue(tip.contains("stores it in its folders"))
        assertFalse(tip.contains("search"))
        assertFalse(tip.contains("face"))
    }

    @Test fun decliningDoesNotSayNothingIsKept() {
        assertFalse(FhShareWords.DECLINE_BODY.contains("None of it is saved"))
        assertTrue(FhShareWords.DECLINE_BODY.startsWith("No photos or files are kept. The list of what was offered stays here."))
    }

    @Test fun anAdminApprovesNotAnAdultChecks() {
        val line = FhShareWords.sent(FhPhotoSent(count = 3, checking = 2))
        assertEquals("Sent: 3 photos. 2 wait for an admin to approve them.", line)
        assertFalse(line.contains("adult"))
    }

    @Test fun theUncheckedLineComesFromTheHouse() {
        val p = DomovoiJson.decodeFromString(
            FhPhotoPreview.serializer(),
            """{"count":2,"unchecked":1,"unchecked_line":"1 photo hasn't been checked for faces."}""",
        )
        assertEquals("1 photo hasn't been checked for faces.", p.uncheckedLine)
        assertNull(DomovoiJson.decodeFromString(FhPhotoPreview.serializer(), """{"count":2,"unchecked_line":null}""").uncheckedLine)
        assertNull(DomovoiJson.decodeFromString(FhPhotoPreview.serializer(), """{"count":2}""").uncheckedLine)
    }

    @Test fun addToAlbumSaysWhenTheAlbumIsSharedWithAFriendHouse() {
        val shared = PhotoAlbum(id = 3, name = "Beach", shared_with = listOf("The Smiths", "The Patels"))
        assertEquals(sharedWithLine(listOf("The Smiths", "The Patels")), addPickLine(shared))
        assertTrue(addPickLine(shared)!!.contains("Photos you add go to their house"))
        assertNull(addPickLine(PhotoAlbum(id = 4, name = "Pets")))
    }

    @Test fun laterSaysNothingChangedAndWhenTheOfferExpires() {
        assertEquals("Nothing changed. It keeps waiting here for an answer, and expires after 14 days.", FhShareWords.LATER_SAID)
    }
}
