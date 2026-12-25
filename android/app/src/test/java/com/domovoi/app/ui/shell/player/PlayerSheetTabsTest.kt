package com.domovoi.app.ui.shell.player

import com.domovoi.app.player.LyricsDoc
import com.domovoi.app.player.LyricsResult
import com.domovoi.app.ui.shell.player.SheetTab.Hide
import com.domovoi.app.ui.shell.player.SheetTab.Lyrics
import com.domovoi.app.ui.shell.player.SheetTab.Queue
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Batch 2 §6: the full player's Lyrics · Queue · Hide tabs follow the web's
 * default rule (player.jsx playerSheetTab), without the Equalizer the phone
 * doesn't have: Lyrics when the song has them, else the Queue; the pick
 * sticks for the session.
 */
class PlayerSheetTabsTest {

    private fun tab(
        shown: SheetTab? = null,
        picked: SheetTab? = null,
        lyricsTab: Boolean = true,
        found: Boolean = false,
        loading: Boolean = false,
    ) = playerSheetTab(shown, picked, lyricsTab, found, loading)

    @Test fun lyricsByDefaultWhenTheSongHasThem() {
        assertEquals(Lyrics, tab(found = true))
        // Still loading: Lyrics, so it doesn't flick to the queue and back.
        assertEquals(Lyrics, tab(loading = true))
    }

    @Test fun theQueueByDefaultWhenItHasNone() {
        assertEquals(Queue, tab(found = false))
        // Radio, a podcast, a song on the phone: no lyrics tab at all.
        assertEquals(Queue, tab(lyricsTab = false, found = false))
    }

    @Test fun thePickSticksAcrossSongs() {
        assertEquals(Hide, tab(picked = Hide, found = true))
        assertEquals(Queue, tab(picked = Queue, found = true))
        assertEquals(Lyrics, tab(picked = Lyrics, found = true))
    }

    @Test fun aLyricsPickGivesWayOnASongWithout() {
        assertEquals(Queue, tab(picked = Lyrics, found = false))
        assertEquals(Queue, tab(picked = Lyrics, lyricsTab = false))
    }

    @Test fun theTabOnShowStaysEvenLyricsWithNone() {
        assertEquals(Lyrics, tab(shown = Lyrics, found = false))
        assertEquals(Queue, tab(shown = Queue, picked = Hide, found = true))
        // ...but not a Lyrics tab the song can't have.
        assertEquals(Queue, tab(shown = Lyrics, lyricsTab = false))
    }

    // ── what the open sheet holds across a skip (the 2026-12-24 recording) ──

    /** One frame of the sheet: the tab drawn, and what it holds after. */
    private class Sheet(var shown: SheetTab? = null, var picked: SheetTab? = null) {
        fun frame(lyricsTab: Boolean = true, found: Boolean = false, loading: Boolean = false): SheetTab {
            val t = playerSheetTab(shown, picked, lyricsTab, found, loading)
            shown = settledTab(shown, t, loading)
            return t
        }
        fun tap(t: SheetTab) { shown = t; picked = t }
    }

    @Test fun skippingFromASongWithoutLyricsStaysOnTheQueue() {
        val sheet = Sheet()
        assertEquals(Queue, sheet.frame(found = false))       // nothing tapped
        assertEquals(Queue, sheet.frame(loading = true))      // Next: loading
        assertEquals(Queue, sheet.frame(found = true))        // words arrive
        assertEquals(Queue, sheet.frame(loading = true))      // Next, Next
        assertEquals(Queue, sheet.frame(found = false))
    }

    @Test fun lyricsOnShowStayThroughASongWithNone() {
        val sheet = Sheet()
        assertEquals(Lyrics, sheet.frame(found = true))
        assertEquals(Lyrics, sheet.frame(loading = true))
        assertEquals(Lyrics, sheet.frame(found = false))
        // A radio station can't have the tab; the next song gets it back.
        assertEquals(Queue, sheet.frame(lyricsTab = false))
        assertEquals(Lyrics, sheet.frame(found = true))
    }

    @Test fun theFirstGuessIsNotHeldWhileItsLyricsLoad() {
        val sheet = Sheet()
        assertEquals(Lyrics, sheet.frame(loading = true))
        assertEquals(Queue, sheet.frame(found = false))
        assertEquals(Queue, sheet.frame(loading = true))
    }

    @Test fun aTapMovesWhatIsHeld() {
        val sheet = Sheet()
        sheet.frame(found = false)
        sheet.tap(Hide)
        assertEquals(Hide, sheet.frame(loading = true))
        sheet.tap(Lyrics)
        assertEquals(Lyrics, sheet.frame(found = false))
    }

    @Test fun theTabsOffered() {
        assertEquals(listOf(Lyrics, Queue, Hide), sheetTabs(lyricsTab = true))
        assertEquals(listOf(Queue, Hide), sheetTabs(lyricsTab = false))
    }

    @Test fun onlyWordsCountAsFoundLyrics() {
        assertTrue(lyricsFound(LyricsResult.Loaded(LyricsDoc(status = "plain", text = "la la"))))
        assertFalse(lyricsFound(LyricsResult.Loaded(LyricsDoc(status = "instrumental"))))
        assertFalse(lyricsFound(LyricsResult.Loaded(LyricsDoc(status = "none", checking = true))))
        assertFalse(lyricsFound(LyricsResult.Hidden))
        assertFalse(lyricsFound(null))
    }
}
