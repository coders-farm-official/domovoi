package com.domovoi.app.ui.shell.player

/*
 * The full player's layout rules, apart from the sheet so a JVM test can
 * pin them (the sheet is a dialog window, which cannot be composed there).
 */

/** The least window height, in dp at normal text size, at which the player's
 *  controls stay above the panel and only the panel scrolls. */
internal const val FIXED_CONTROLS_MIN_DP = 600

/**
 * Whether the song, the seek bar, the transport and the tabs stay put above
 * a panel that scrolls on its own. Not in a short window (a phone on its
 * side, large text) nor with the keyboard up: the controls then scroll with
 * the panel, so the panel is never pushed out of reach.
 */
internal fun controlsStayPut(windowHeightDp: Int, fontScale: Float, keyboardUp: Boolean): Boolean =
    !keyboardUp && windowHeightDp >= FIXED_CONTROLS_MIN_DP * fontScale.coerceAtLeast(1f)

/** Rows of context kept above the playing one when the queue moves to it. */
private const val ROWS_ABOVE = 1

/**
 * The list item to scroll to so that the playing row is in view. [rowsStart]
 * is the list index of the first queue row, [playingRow] the playing row
 * among the rows. Near the top the list stays at the top, with the search
 * box.
 */
internal fun queueScrollTarget(rowsStart: Int, playingRow: Int): Int =
    if (playingRow <= ROWS_ABOVE + 1) 0 else rowsStart + playingRow - ROWS_ABOVE

/**
 * Whether the queue moves to the playing row now: it is not already in full
 * view, and the person has neither scrolled this list nor holds a row.
 */
internal fun queueFollows(inView: Boolean, userScrolled: Boolean, dragging: Boolean): Boolean =
    !inView && !userScrolled && !dragging
