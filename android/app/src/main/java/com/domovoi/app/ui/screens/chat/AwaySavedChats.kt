package com.domovoi.app.ui.screens.chat

import com.domovoi.app.away.AwayChatSnapshot
import com.domovoi.app.away.KeptMessage
import com.domovoi.app.net.DomovoiJson
import com.domovoi.app.ui.components.relTime
import kotlinx.serialization.json.JsonObject
import java.time.Instant

/*
 * The saved copy of the away chats, as the chat screens use it (the store is
 * away/AwayChatCopy.kt). Plain functions, so they are tested without the UI.
 */

/** The one line under the list (and over a chat) while the saved copy is what shows. */
internal fun awaySavedLine(savedAtMs: Long): String =
    "Saved copy from ${relTime(Instant.ofEpochMilli(savedAtMs).toString())}. New messages will show when you're back online."

/** What the list shows from [copy]: its chats, and when they were read. */
internal class AwaySavedList(val threads: List<ThreadRow>, val savedAt: Long) {
    override fun toString(): String = "AwaySavedList(…)"
}

internal fun awaySavedList(copy: AwayChatSnapshot?): AwaySavedList? = copy?.let { c ->
    AwaySavedList(
        c.threads.mapNotNull { runCatching { DomovoiJson.decodeFromJsonElement(ThreadRow.serializer(), it) }.getOrNull() },
        c.savedAt,
    )
}

/** What a saved chat shows read-only: its saved messages (a web-lookup card
 *  has no buttons: answering one needs the house), and when they were read. */
internal fun awaySavedEntries(copy: AwayChatSnapshot?, chatId: Long, thisDevice: String?): Pair<Long, List<AwayEntry>>? =
    copy?.messagesOf(chatId)?.let { (at, messages) ->
        at to messages.map { awaySavedEntry(it, thisDevice) }
    }

internal fun awaySavedEntry(o: JsonObject, thisDevice: String?): AwayEntry {
    val r = awayMessageRow(o)
    val m = LiveMessage(
        r.role, r.content, emptyList(), r.model, r.error,
        id = r.id.takeIf { it > 0 }, createdAt = r.created_at, stats = r.stats?.let { it.copy(lookup_card = null) },
        errorCode = r.stats?.error_code,
        device = if (r.device_id != null && r.device_id == thisDevice) "this phone" else r.device_name ?: r.device_id,
        source = r.source, speakerPersonId = r.speaker_person_id, speakerName = r.speaker_name,
        speakerConfident = r.speaker_confident, documents = r.documents.orEmpty(), doc = r.doc,
    )
    return AwayEntry(m, awayPictures(o), saved = true)
}

/** The record a message written into chat [chatId] is kept as (AwayKeptStore):
 *  the same for a live chat and a saved one, so an existing thread's id goes with it. */
internal fun awayKeptFor(house: String, entry: AwayEntry, chatId: Long?, title: String?, now: Long): KeptMessage =
    KeptMessage(
        house = house, clientId = entry.clientId!!, text = entry.text, queuedAt = now,
        chatId = chatId, chatTitle = title, writtenAt = entry.writtenAt,
    )

/** A wipe of the saved copy since it was shown ([baseline]: the wipe count then, [now]: now) while
 *  it is still what shows ([savedShown], and the house's live answer hasn't replaced it:
 *  [liveLoaded] false): what is on screen from it goes. Once the live answer is there, it stays. */
internal fun awayDropSavedOnWipe(savedShown: Boolean, liveLoaded: Boolean, baseline: Int, now: Int): Boolean =
    savedShown && !liveLoaded && now != baseline

/** What the list shows of the saved copy, apart from the rows' own state. */
internal data class AwayListShown(val threads: List<ThreadRow>, val savedAt: Long?, val loaded: Boolean)

/** The list after a wipe while the saved copy shows: emptied, and not "loaded", so an emptied
 *  list isn't taken for "no chats". Unchanged when the live list is there or nothing was wiped. */
internal fun awayListOnWipe(cur: AwayListShown, liveLoaded: Boolean, baseline: Int, now: Int): AwayListShown =
    if (awayDropSavedOnWipe(cur.savedAt != null, liveLoaded, baseline, now)) AwayListShown(emptyList(), null, false) else cur

/** The list when the copy may no longer be shown (the screen turned shared, or chat from away is off):
 *  what came from the copy ([AwayListShown.savedAt] set, no live answer) is emptied and not "loaded", so
 *  saved rows never stand in as live ones. Unchanged when the live list is there or no copy shows. */
internal fun awayListWhenCopyNotAllowed(cur: AwayListShown, liveLoaded: Boolean): AwayListShown =
    if (cur.savedAt != null && !liveLoaded) AwayListShown(emptyList(), null, false) else cur

/** Whether the saved lines of an open chat go now: the screen is shared and they are still the copy's. */
internal fun awayDropSavedChatOnShared(savedShown: Boolean, shared: Boolean, liveHistory: Boolean): Boolean =
    shared && savedShown && !liveHistory

/** Whether a saved chat may be shown: not once the live history is there, the screen is stale, chat
 *  from away is off, a wipe has happened since it opened, or this is a shared screen (the iPhone's
 *  `sharedScreenNow()` rule: a saved copy is one person's, never shown on a screen the household shares). */
internal fun awayMaySeedSaved(
    liveHistory: Boolean, stale: Boolean, holdsAway: Boolean, baseline: Int, now: Int, shared: Boolean = false,
): Boolean = !shared && !liveHistory && !stale && holdsAway && now == baseline

/** Whether the saved chat LIST may be shown: only for a screen that isn't shared, while chat from
 *  away is set up, the house hasn't answered ([live]), and no wipe came between the read and now. */
internal fun awayMayShowSavedList(shared: Boolean, live: Boolean, holdsAway: Boolean, baseline: Int, now: Int): Boolean =
    !shared && !live && holdsAway && now == baseline
