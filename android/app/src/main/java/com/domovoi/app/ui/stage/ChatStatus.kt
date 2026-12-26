package com.domovoi.app.ui.stage

import com.domovoi.app.R
import com.domovoi.app.away.AwayLink
import com.domovoi.app.away.AwayText
import com.domovoi.app.ui.screens.chat.awayListLine

/*
 * Away chat's real states to the designed ones. First match wins:
 * 1. a "turned off" / "internet" / "set up again" note, live or saved;
 * 2. a message waiting for the house: restarting (the house said goodbye
 *    first) or waiting;
 * 3. connecting, unless the newest reply is already on screen;
 * 4. failed: can't reach, not answering, or not ready when last tried;
 * 5. connected, or nothing: no stage.
 */

/** [waiting]: messages the outbox is still trying to send. [goodbye]: the
 *  house said `shutting_down` and nothing has connected since. [answered]:
 *  the newest message is a reply with text. [line]: a chat-wide problem of
 *  the conversation's own (a history that couldn't be read), and
 *  [failedUnderMessage]: the newest message already says what went wrong. */
data class ChatStatusInput(
    val link: AwayLink,
    val note: String? = null,
    val waiting: Int = 0,
    val goodbye: Boolean = false,
    val answered: Boolean = false,
    val line: String? = null,
    val failedUnderMessage: Boolean = false,
)

/** [view]: the designed state, or null. [line]: a sentence with no designed
 *  state, shown as plain text. [connected]: the link is up and nothing is in
 *  the way. */
data class ChatStatus(val view: StageView?, val line: String? = null, val connected: Boolean = false)

private fun terminalView(line: String?): StageView? = when (line) {
    AwayText.AWAY_OFF -> StageView(Stage.Off)
    AwayText.INTERNET_OFF -> StageView(Stage.InternetOff)
    AwayText.NOT_SET_UP, AwayText.SET_UP_AGAIN -> StageView(Stage.SetupAgain)
    AwayText.MAY_NOT_BE_SET_UP -> StageView(Stage.SetupAgain, lines = listOf(R.string.stage_setup_maybe_next))
    else -> null
}

private fun failureView(line: String?): StageView? = when (line) {
    AwayText.UNREACHABLE -> StageView(Stage.CantReach)
    AwayText.NOT_ANSWERING -> StageView(Stage.NotAnswering)
    AwayText.STARTING -> StageView(Stage.NotReady)
    else -> null
}

fun chatStatus(i: ChatStatusInput): ChatStatus {
    val failed = (i.link as? AwayLink.Failed)?.line
    (terminalView(failed) ?: terminalView(i.note))?.let { return ChatStatus(it) }
    // A retried message whose reply is streaming is not waiting for the house.
    if (i.waiting > 0 && i.link != AwayLink.Connected) return ChatStatus(StageView(if (i.goodbye) Stage.Restarting else Stage.Waiting))
    return when (val link = i.link) {
        is AwayLink.Connecting ->
            if (i.answered) {
                ChatStatus(null, i.line)
            } else {
                ChatStatus(StageView(if (link.starting) Stage.GettingReady else Stage.Connecting))
            }
        is AwayLink.Failed ->
            failureView(link.line)?.let { ChatStatus(it) } ?: ChatStatus(null, link.line)
        AwayLink.Connected -> ChatStatus(null, i.line, connected = i.line == null)
        AwayLink.Idle -> {
            val sentence = awayListLine(link, i.note) ?: i.line?.takeUnless { i.failedUnderMessage }
            failureView(sentence)?.let { ChatStatus(it) } ?: ChatStatus(null, sentence ?: i.line)
        }
    }
}

/** "Connected to your house" plays once, and only after a wait of [minWaitMs]
 *  or more. */
class ReadyTracker(private val minWaitMs: Long = 3_000) {
    private var since: Long? = null

    /** True: this change is the one to celebrate. */
    fun update(status: ChatStatus, now: Long): Boolean {
        if (status.view != null) {
            if (since == null) since = now
            return false
        }
        val from = since
        since = null
        return status.connected && from != null && now - from >= minWaitMs
    }

    companion object {
        const val SHOW_MS = 2_000L

        /** A plain "connecting" shows only after this long, so quick ones don't flash. */
        const val APPEAR_MS = 1_000L
    }
}

/** The outbox's count as the stage may say it: "your message is on this
 *  phone" only while one hasn't been stored by the house ([unstored]). */
fun awayWaitingCount(waiting: Int, unstored: Boolean): Int = if (unstored) waiting else 0
