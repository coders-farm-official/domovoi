package com.domovoi.app.ui.components

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** Which picture a cover box keeps while the next one loads. */
class HeldCoverTest {

    private val one = "http://house/api/music/library/1/cover?v=1&size=m"
    private val oneNewer = "http://house/api/music/library/1/cover?v=2&size=m"
    private val two = "http://house/api/music/library/2/cover?v=1&size=m"

    @Test fun theNowPlayingBoxKeepsTheLastSongsCover() {
        assertEquals(one, heldCover(one, two, two, holdLast = true))
    }

    @Test fun aListRowKeepsOnlyAnOlderPictureOfItsOwnCover() {
        assertNull(heldCover(one, two, two, holdLast = false))
        assertEquals(one, heldCover(one, oneNewer, oneNewer, holdLast = false))
    }

    @Test fun nothingToKeep() {
        assertNull(heldCover(null, two, two, holdLast = true))
        assertNull(heldCover(two, two, two, holdLast = true))
    }
}
