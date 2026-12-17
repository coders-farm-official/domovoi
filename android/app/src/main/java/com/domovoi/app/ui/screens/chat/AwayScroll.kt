package com.domovoi.app.ui.screens.chat

/** Where an away conversation's list goes after its entries changed. */
internal sealed interface AwayScroll {
    /** Straight to [index] (opening the chat, returning to it). */
    data class Jump(val index: Int) : AwayScroll

    /** Slide to [index] (a message or reply was added). */
    data class Animate(val index: Int) : AwayScroll
}

/**
 * The scroll after the entries went from [previousCount] to [count]: the
 * newest item ([awayLastItemIndex], past the "earlier messages" header when
 * there is one). A list that was empty, or grew by more than a message and
 * its reply, was just read from the house: jump. Earlier messages loaded at
 * the top ([keepPlace]) and an empty list leave it where it is (null).
 */
internal fun awayScrollPlan(previousCount: Int, count: Int, more: Boolean, keepPlace: Boolean = false): AwayScroll? {
    if (count == 0 || keepPlace) return null
    val last = awayLastItemIndex(count, more)
    return if (previousCount == 0 || count - previousCount > 2 || count < previousCount) AwayScroll.Jump(last) else AwayScroll.Animate(last)
}

/**
 * The list's viewport changed (the keyboard opened: the IME inset grew and
 * the list got shorter): keep the newest item in view when it was in view.
 */
internal fun awayKeepNewestInView(previousViewport: Int, viewport: Int, newestWasShown: Boolean): Boolean =
    newestWasShown && viewport != previousViewport && previousViewport > 0
