package com.domovoi.app.net

import com.domovoi.app.ui.screens.files.primaryVerb
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** R8F-FRIEND-SVG-1: a friend's SVG is saved, never previewed or handed to a viewer. */
class FriendSvgTest {
    @Test fun svgAndSvgzAreRecognisedInAnyCase() {
        for (n in listOf("a.svg", "A.SVG", "x.Svg", "logo.svgz", "LOGO.SVGZ", "dir.v2/pic.sVgZ", "pic.svg "))
            assertTrue(n, FriendPicture.isSvg(n))
        for (n in listOf("a.png", "svg", "a.svg.png", "a.svgx", "notsvg", ""))
            assertFalse(n, FriendPicture.isSvg(n))
    }

    @Test fun aReceivedOrUnknownSvgIsSaveOnlyEvenWhenSmall() {
        assertEquals(FriendPicture.Plan.SaveOnly, FriendPicture.plan(true, 10L, "a.svg"))
        assertEquals(FriendPicture.Plan.SaveOnly, FriendPicture.plan(null, 10L, "A.SVGZ"))
        // Not an svg: the size rules as before.
        assertEquals(FriendPicture.Plan.Capped, FriendPicture.plan(true, 10L, "a.png"))
    }

    @Test fun anOwnSvgIsNotHeldBack() {
        assertEquals(FriendPicture.Plan.Plain, FriendPicture.plan(false, 10L, "mine.svg"))
    }

    @Test fun aReceivedSvgRowSaysDownloadWhateverItsKind() {
        for (kind in listOf("image", "other", "doc")) {
            assertEquals(
                kind, "Download",
                primaryVerb("x.SVG", kind, false, editsInApp = true, docEditor = false, downloadOnly = false,
                    opensByDownload = false, received = true),
            )
        }
        // A friend's png is still viewed; the person's own svg is as before.
        assertEquals("View", primaryVerb("x.png", "image", false, true, false, false, false, received = true))
        assertEquals("View", primaryVerb("x.svg", "image", false, true, false, false, false, received = false))
    }

    @Test fun saveOnlyLineSaysWhy() {
        assertEquals(FriendPicture.SVG_SAVED_ONLY, FriendPicture.saveOnlyLine("a.svg", false, true))
        assertEquals(
            "Domovoi hasn't looked at this picture yet, so it can't be opened here.",
            FriendPicture.saveOnlyLine("a.jpg", notCatalogued = true, loaded = false),
        )
        assertEquals(FriendPicture.TOO_BIG, FriendPicture.saveOnlyLine("a.jpg", false, true))
        assertNull(FriendPicture.saveOnlyLine("a.jpg", false, false))
    }
}
