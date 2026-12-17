package com.domovoi.app.ui.screens.chat

import com.domovoi.app.away.AwayText

/*
 * A message the person sent never silently disappears. When the conversation
 * closes (back to the list, a switch of house) while a message is still
 * waiting or "Not sent", the message is parked here, in memory, under its
 * house and chat. Opening that chat of that house shows it again as "Not
 * sent. Tap to retry" (or "May have been sent. Tap to retry" when a try may
 * have written it). Nothing is sent by being parked or shown: only the
 * person's tap sends it, with the same client id, so the house still
 * answers it once. Another house's chat never gets it.
 */

/** Unsent messages by house and chat ([chat] null: a chat not made yet). */
internal class AwayUnsentShelf<T : Any> {
    private val shelf = LinkedHashMap<Pair<String, Long?>, MutableList<T>>()

    @Synchronized
    fun park(house: String, chat: Long?, items: List<T>) {
        if (items.isEmpty()) return
        val list = shelf.getOrPut(house to chat) { mutableListOf() }
        items.forEach { item -> if (list.none { it === item }) list.add(item) }
    }

    /** What is parked for [house]'s [chat], now off the shelf. */
    @Synchronized
    fun take(house: String, chat: Long?): List<T> = shelf.remove(house to chat).orEmpty()
}

/** The one shelf of the app (memory only; a stopped process has nothing to show). */
internal val awayUnsentShelf = AwayUnsentShelf<AwayEntry>()

/** What of a conversation's [entries] hasn't gone: this phone's own messages
 *  still waiting for the house, or not sent. */
internal fun awayUnsentOf(entries: List<AwayEntry>): List<AwayEntry> =
    entries.filter { it.m.role == "user" && it.clientId != null && (it.sending || it.failed != null) }

/** A message parked while it waited stops waiting: "Not sent" (a reason it
 *  already has, such as a refusal, stays). Its tries are the outbox's, which
 *  closes with the conversation; nothing sends it again but a tap. */
internal fun awayPark(e: AwayEntry) {
    if (e.sending) {
        e.sending = false
        e.failed = ""
        e.retryable = true
    }
}

/** The line under a message that didn't go. */
internal fun awayNotSentHeadline(e: AwayEntry): String = if (e.mayHaveSent) AwayText.MAY_HAVE_BEEN_SENT else NOT_SENT_LINE

/** Opening [house]'s [chat]: what was parked for it comes back into [entries]
 *  as "Not sent" / "May have been sent". It is only shown: it does not go to
 *  the outbox, so nothing is sent until the person taps (send again, same id). */
internal fun awayRestore(shelf: AwayUnsentShelf<AwayEntry>, house: String, chat: Long?, entries: MutableList<AwayEntry>) {
    entries.addAll(shelf.take(house, chat))
}
