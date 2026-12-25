package com.domovoi.app.ui.shell.player

import com.domovoi.app.player.LyricsResult
import com.domovoi.app.player.LyricsView

/*
 * The full player's panel tabs (the web's PlayerSheet, 2026-11-12): Lyrics ·
 * Queue · Hide. The web has an Equalizer tab too; the phone has no equalizer,
 * so it has none (no control that can't do what it says). The web's
 * visualizer is web only.
 */

internal enum class SheetTab(val label: String) {
    Lyrics("lyrics"),
    Queue("queue"),
    Hide("hide"),
}

/** The tab picked last, kept for this run of the app (the web keeps it for the browser tab's session). */
internal object SheetTabMemory {
    @Volatile var picked: SheetTab? = null
}

/** The tabs offered: Lyrics only for a song that can have them (a library track, a viewer who may read them). */
internal fun sheetTabs(lyricsTab: Boolean): List<SheetTab> =
    listOfNotNull(SheetTab.Lyrics.takeIf { lyricsTab }, SheetTab.Queue, SheetTab.Hide)

/**
 * Which panel shows (the web's playerSheetTab, minus the Equalizer).
 * [shown]: the tab the open sheet has settled on ([settledTab]). It stays
 * through every song, even Lyrics on a song with none found: skipping a
 * song moves nothing the person didn't touch. Else the session's [picked]
 * while it still applies — Hide and Queue always do, Lyrics while the song
 * has some (or they are still loading) — else the default: Lyrics when the
 * song has them, otherwise the Queue. A song that can't have lyrics at all
 * (radio, a podcast) has no Lyrics tab, so the Queue shows for as long as
 * it plays.
 */
internal fun playerSheetTab(
    shown: SheetTab?,
    picked: SheetTab?,
    lyricsTab: Boolean,
    lyricsFound: Boolean,
    lyricsLoading: Boolean,
): SheetTab {
    fun usable(t: SheetTab) = t != SheetTab.Lyrics || lyricsTab
    if (shown != null) return if (usable(shown)) shown else SheetTab.Queue
    val withLyrics = lyricsTab && (lyricsFound || lyricsLoading)
    if (picked == SheetTab.Hide || picked == SheetTab.Queue) return picked
    if (withLyrics) return SheetTab.Lyrics
    return SheetTab.Queue
}

/**
 * What the open sheet holds on to after showing [tab]: what it already held,
 * else [tab] once it is an answer. While the first song's lyrics are still
 * loading the default is only a guess, so nothing is held yet.
 */
internal fun settledTab(shown: SheetTab?, tab: SheetTab, lyricsLoading: Boolean): SheetTab? =
    shown ?: tab.takeUnless { lyricsLoading && it == SheetTab.Lyrics }

/** Whether a lyrics answer has words to show: timed lines or plain text. */
internal fun lyricsFound(result: LyricsResult?): Boolean {
    val doc = (result as? LyricsResult.Loaded)?.doc ?: return false
    val v = doc.view()
    return v is LyricsView.Timed || v is LyricsView.Plain
}
