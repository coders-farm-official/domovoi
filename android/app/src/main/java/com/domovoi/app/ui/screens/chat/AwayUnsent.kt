package com.domovoi.app.ui.screens.chat

import com.domovoi.app.away.AwayKeptStore
import com.domovoi.app.away.AwayText
import com.domovoi.app.away.KeptMessage

/*
 * A message the person sent never silently disappears. When the conversation
 * closes (back to the list, a switch of house) while a message is still
 * waiting or "Not sent", the message is parked here, in memory, under its
 * house and chat (and, so that a killed app keeps it, sealed on the phone:
 * away/AwayKeptStore.kt). Opening that chat of that house shows it again as "Not
 * sent. Tap to retry" (or "May have been sent. Tap to retry" when a try may
 * have written it). Nothing is sent by being parked or shown: only the
 * person's tap sends it, with the same client id, so the house still
 * answers it once. Another house's chat never gets it.
 */

/** Unsent messages by house and chat ([chat] null: a chat not made yet). */
internal class AwayUnsentShelf<T : Any> {
    private val shelf = LinkedHashMap<Pair<String, Long?>, MutableList<T>>()
    private val gone = HashMap<String, Int>()

    /** How often [house] was wiped from this shelf. */
    @Synchronized
    fun wipes(house: String): Int = gone[house] ?: 0

    /** Park [items]; with [wipesSeen] (from [wipes], read when the
     *  conversation opened) only if [house] wasn't wiped since. */
    @Synchronized
    fun park(house: String, chat: Long?, items: List<T>, wipesSeen: Int? = null) {
        if (items.isEmpty()) return
        if (wipesSeen != null && wipes(house) != wipesSeen) return
        val list = shelf.getOrPut(house to chat) { mutableListOf() }
        items.forEach { item -> if (list.none { it === item }) list.add(item) }
    }

    /** [house] is gone for away chat (forgotten, unpaired, turned off, revoked):
     *  nothing of it is kept. */
    @Synchronized
    fun forget(house: String) {
        gone[house] = wipes(house) + 1
        shelf.keys.removeAll { it.first == house }
    }

    /** What is parked for [house]'s [chat], now off the shelf. */
    @Synchronized
    fun take(house: String, chat: Long?): List<T> = shelf.remove(house to chat).orEmpty()
}

/** The one shelf of the app (memory only; what outlives the process is AwayKeptStore's). */
internal val awayUnsentShelf = AwayUnsentShelf<AwayEntry>().also { s ->
    com.domovoi.app.away.AwayLinks.onHouseGone(s::forget)
}

/**
 * One try of [item] for the outbox, only while its conversation's [house]
 * is still the active one. A house switch tears the conversation down on the
 * next recomposition, but a timer try or a wake-up can come first; it would
 * go over the new house's connection with the old house's chat id. Instead
 * nothing is sent: [park] puts the message away for its own house (shown
 * there as "Not sent"), and the outbox moves on.
 */
internal fun <T : Any> awayGuardedAttempt(
    house: String,
    active: () -> String,
    park: (T) -> Unit,
    attempt: suspend (T) -> AwayAttempt,
): suspend (T) -> AwayAttempt = { item ->
    if (active() != house) {
        park(item)
        AwayAttempt.Refused
    } else {
        attempt(item)
    }
}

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
internal fun awayNotSentHeadline(e: AwayEntry, now: Long = System.currentTimeMillis()): String = when {
    // Past the house's memory of client ids: sending again could show it twice.
    e.mayHaveSent && e.writtenAt?.let { now - it > AwayKeptStore.DEDUP_SAFE_MS } == true -> AWAY_MAY_BE_THERE
    e.mayHaveSent -> AwayText.MAY_HAVE_BEEN_SENT
    else -> NOT_SENT_LINE
}

internal const val AWAY_MAY_BE_THERE = "May already be in the chat. Check before sending it again"
internal const val AWAY_PICTURE_NOT_KEPT = "The picture wasn't kept. Sending it now sends the words only."
internal const val AWAY_PICTURE_LOST = "The picture wasn't kept, so there is nothing to send."
internal const val AWAY_CANT_SEND_AS_IS = "Your house can't take this message as it is."
internal const val AWAY_NOT_KEPT = "This phone couldn't save a copy. If the app closes before it's sent, it's lost."
internal const val AWAY_PICTURE_NOT_SAVED = "This phone couldn't save a copy of the picture. If the app closes before it's sent, only the words are kept."
internal const val AWAY_CHAT_MOVED = "That chat is gone. Your message is saved for a new chat."
internal const val AWAY_NOT_SAVED_NOT_SENT = "This phone couldn't save your message, so it wasn't sent."
internal const val AWAY_OTHERS_KEPT_FOR_NEW = "Your other unsent messages are still saved under a new chat."
internal const val AWAY_DELETE_NOT_SAVED = "This phone couldn't save that delete, so the message may come back."
internal const val AWAY_SEND_NOW = "Send now"
internal const val AWAY_DELETE_UNSENT = "Delete"

internal fun awaySendAllLabel(count: Int): String = "Send all ($count)"

/** The unsent messages a tap may send, oldest first. [inChat]: the chat
 *  exists, so what was written for a new one is not sent into it. */
internal fun awaySendable(entries: List<AwayEntry>, now: Long = System.currentTimeMillis(), inChat: Boolean = false): List<AwayEntry> =
    awayUnsentOf(entries).filter {
        !it.sending && it.retryable && !(inChat && it.forNewChat) && awayNotSentHeadline(it, now) != AWAY_MAY_BE_THERE
    }

/** A new chat got its id from another message: what was written for "a new
 *  chat" leaves the screen and waits under it again. True if anything did. */
internal fun awayParkForNewChat(
    shelf: AwayUnsentShelf<AwayEntry>,
    house: String,
    entries: MutableList<AwayEntry>,
    wipesSeen: Int? = null,
): Boolean {
    val old = entries.filter { it.forNewChat }
    shelf.park(house, null, old, wipesSeen)
    entries.removeAll(old)
    return old.isNotEmpty()
}

/** A kept message as the line of a conversation: shown "Not sent", never
 *  queued. [picture]: the kept one, if it could be read. */
internal fun awayKeptEntry(m: KeptMessage, picture: ByteArray?): AwayEntry =
    AwayEntry(
        LiveMessage("user", m.text, device = "this phone"), if (picture != null) 1 else 0, picture,
        clientId = m.clientId, text = m.text, picture = picture,
    ).also {
        val lost = (m.picture || m.pictureDropped) && picture == null
        val empty = m.text.isBlank() && picture == null
        it.failed = when {
            empty -> AWAY_PICTURE_LOST
            !m.retryable -> AWAY_CANT_SEND_AS_IS
            lost -> AWAY_PICTURE_NOT_KEPT
            else -> ""
        }
        it.retryable = m.retryable && !empty
        it.mayHaveSent = m.writtenAt != null
        it.writtenAt = m.writtenAt
        it.identity = m.pin
        // It was tried: an answer the house already has is read back.
        if (m.writtenAt != null) it.attempts = 1
    }

/** Opening [house]'s [chat]: what was parked for it comes back into [entries]
 *  as "Not sent" / "May have been sent". It is only shown: it does not go to
 *  the outbox, so nothing is sent until the person taps (send again, same id). */
internal fun awayRestore(
    shelf: AwayUnsentShelf<AwayEntry>,
    house: String,
    chat: Long?,
    entries: MutableList<AwayEntry>,
    kept: AwayKeptStore? = null,
) {
    awayRestoreShelved(shelf, house, chat, entries, kept?.identityOf(house))
    if (kept != null) awayRestoreKept(entries, chat, awayReadKept(kept, house, chat))
}

/** The part of [awayRestore] held in memory. [identity]: the pin now; what
 *  was parked for another identity is dropped. */
internal fun awayRestoreShelved(
    shelf: AwayUnsentShelf<AwayEntry>,
    house: String,
    chat: Long?,
    entries: MutableList<AwayEntry>,
    identity: String?,
) {
    entries.addAll(shelf.take(house, chat).filter { identity == null || it.identity == identity })
    if (chat == null) entries.forEach { it.forNewChat = true }
}

/** What the phone keeps for [house]'s [chat], pictures read (Keystore work:
 *  the app calls this on the store's queue). */
internal fun awayReadKept(kept: AwayKeptStore, house: String, chat: Long?): List<Pair<KeptMessage, ByteArray?>> =
    kept.forChat(house, chat).map { it to if (it.picture) kept.picture(it.clientId) else null }

/** Adds [records] to [entries] as "Not sent", once each: above [above]
 *  (a newer message already there), else at the end. */
internal fun awayRestoreKept(
    entries: MutableList<AwayEntry>,
    chat: Long?,
    records: List<Pair<KeptMessage, ByteArray?>>,
    above: AwayEntry? = null,
) {
    val shown = entries.mapNotNull { it.clientId }.toSet()
    val older = records.filter { it.first.clientId !in shown }.map { (m, picture) ->
        awayKeptEntry(m, picture).also { if (chat == null) it.forNewChat = true }
    }
    val at = entries.indexOfFirst { it === above }
    if (at < 0) entries.addAll(older) else entries.addAll(at, older)
}
