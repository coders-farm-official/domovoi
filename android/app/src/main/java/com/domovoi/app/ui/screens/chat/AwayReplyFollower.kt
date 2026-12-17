package com.domovoi.app.ui.screens.chat

import com.domovoi.app.away.AwayCarrier
import com.domovoi.app.away.AwayText
import com.domovoi.app.away.SendUpdate
import kotlinx.coroutines.flow.Flow

/**
 * Follows a reply's updates into a bubble of an away conversation: a send's,
 * or one picked up again after a drop or on opening the chat. Kept apart from
 * the screen so it can be tested with a made-up stream and history.
 *
 * [loadHistory] reads the chat's newest page again into [entries] (true when
 * it did); [setLine] is the conversation's one plain line.
 */
internal class AwayReplyFollower(
    private val entries: MutableList<AwayEntry>,
    private val loadHistory: suspend (Long) -> Boolean,
    private val noteAiOff: (Boolean) -> Unit,
    private val setLine: (String?) -> Unit,
    /** The house answered something (a stored message, text, an end, or
     *  "nothing running"): the house whose connection carried the request. */
    private val noteAnswered: (house: String) -> Unit = {},
) {
    /** Follow a reply into [reply]'s bubble. [via]: the request's carrier,
     *  which names the house whose connection carried it (null house: the
     *  request never got a connection, so nothing is noted). */
    suspend fun follow(updates: Flow<SendUpdate>, reply: () -> LiveMessage?, via: AwayCarrier, onStored: (SendUpdate.Stored) -> Unit = {}): SendUpdate? {
        var last: SendUpdate? = null
        updates.collect { u ->
            last = u
            if (u !is SendUpdate.Dropped && u !is SendUpdate.Refused) via.house?.let(noteAnswered)
            when (u) {
                is SendUpdate.Stored -> onStored(u)
                is SendUpdate.Delta -> reply()?.appendStreamed(u.text)
                is SendUpdate.Done -> reply()?.let { r ->
                    r.pending = false
                    r.doneAtMs = System.currentTimeMillis()
                    u.message?.takeIf { !u.tooLarge }?.let { r.finishWith(awayMessageRow(it)) }
                    if (r.stats?.ai_off_notice == true) noteAiOff(true)
                }
                is SendUpdate.Failed -> reply()?.let { r ->
                    r.pending = false
                    if (u.code == "ai_off") {
                        // The house's own sentence, as the reply (nothing stored).
                        noteAiOff(true)
                        r.content = u.detail.ifBlank { AwayText.AI_OFF }
                    } else {
                        r.error = u.detail.ifBlank { AwayText.WRONG }
                        r.errorCode = u.code
                        u.message?.takeIf { !u.tooLarge }?.let { r.finishWith(awayMessageRow(it)) }
                    }
                }
                else -> Unit
            }
        }
        return last
    }

    /** Read [id]'s history again after a reply whose text isn't on screen;
     *  if that can't be read either, no empty bubble is left in [bubble]'s place. */
    suspend fun reload(id: Long, bubble: LiveMessage?) {
        if (!loadHistory(id)) dropIfEmpty(bubble)
    }

    private fun dropIfEmpty(bubble: LiveMessage?) {
        if (bubble != null && bubble.content.isEmpty() && bubble.error == null) entries.removeAll { it.m === bubble }
    }

    /** Pick up this phone's reply still being written in this chat. */
    suspend fun resume(id: Long, stream: Flow<SendUpdate>, via: AwayCarrier): SendUpdate? {
        var bubble: LiveMessage? = entries.lastOrNull()?.m?.takeIf { it.role != "user" && it.pending }
        val last = follow(stream, { bubble }, via) {
            if (bubble == null) {
                bubble = LiveMessage("assistant", "", pending = true).also { entries.add(AwayEntry(it)) }
            }
            // The stream's first delta is everything so far.
            bubble?.content = ""
        }
        when (last) {
            is SendUpdate.Done -> if (awayDoneNeedsHistory(last, bubble)) reload(id, bubble)
            is SendUpdate.Failed -> if (last.tooLarge || last.detail.isBlank()) reload(id, bubble)
            is SendUpdate.Dropped -> entries.lastOrNull { it.m === bubble }?.note = AwayText.forBye(last.byeCode)
            // Nothing running any more: the reply finished while the phone was
            // away, so it is in the house's history.
            is SendUpdate.NotRunning -> reload(id, bubble)
            // The house said no to picking it up: what it has stays, and why.
            is SendUpdate.Refused -> {
                // A refusal from the house is still the house answering (busy,
                // not away-off); one made on this phone never reached it.
                if (!last.local && last.code != "away_off" && last.code != "internet_off") via.house?.let(noteAnswered)
                reload(id, bubble)
                if (last.code == "ai_off") noteAiOff(true)
                if (last.code != "not_found") setLine(awaySendRefusalLine(last.code, last.detail))
            }
            else -> Unit
        }
        bubble?.pending = false
        return last
    }
}

/** Whether a finished reply must be read from the house's history: its row
 *  was too large, or it came with no row and nothing was streamed. */
internal fun awayDoneNeedsHistory(done: SendUpdate.Done, bubble: LiveMessage?): Boolean =
    done.tooLarge || (done.message == null && (bubble == null || bubble.content.isEmpty()))

/** The LazyColumn item to scroll to for the newest entry. */
internal fun awayLastItemIndex(entryCount: Int, more: Boolean): Int = entryCount - 1 + if (more) 1 else 0
