package com.domovoi.app.ui.stage

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.launch

/**
 * Away chat's stage over time, kept once for the app so the chat list and a
 * conversation share one clock: a slow line doesn't start over when the
 * person opens a chat. Also "Try now": a failure is shown on the state it
 * ended in, even if the state moved while it ran, and goes at the next change
 * of state or after [TRIED_LINE_MS]. Times are passed in (wall-clock ms).
 */
class ChatStageState {
    private var key: String? = null
    private var stage: Stage? = null
    private var enteredAt = 0L
    private var tracker = ReadyTracker()
    private var readyUntil: Long? = null

    /** A try the person pressed is running. */
    var trying by mutableStateOf(false)
        private set

    /** How many tries have failed (never goes back, so each is announced). */
    var failed by mutableIntStateOf(0)
        private set

    private var failedAt: Long? = null

    /** The state the last failure is said on; null until one is on screen. */
    private var failedStage: Stage? = null

    /** Conversations on screen: the list leaves the clock to them. */
    var conversations by mutableIntStateOf(0)

    /** The status as it is now. [house] names the house and the away
     *  session's run: another one starts everything over. */
    fun update(status: ChatStatus, house: String, now: Long) {
        if (house != key) {
            key = house
            stage = null
            tracker = ReadyTracker()
            readyUntil = null
            failedAt = null
            failedStage = null
        }
        val new = status.view?.stage
        if (new != stage) {
            stage = new
            enteredAt = now
        }
        if (tracker.update(status, now)) readyUntil = now + ReadyTracker.SHOW_MS
        if (!status.connected) readyUntil = null
        if (failedAt != null) {
            if (failedStage == null) {
                failedStage = new
            } else if (failedStage != new) {
                failedAt = null
                failedStage = null
            }
        }
    }

    /** The stage on screen at [now]: a plain "connecting" only after a
     *  second, the slow line in time, "Connected to your house" once. */
    fun view(status: ChatStatus, readyAt: Long?, now: Long): StageView? {
        val v = status.view
        if (v == null) {
            val until = readyUntil
            return if (status.connected && until != null && now < until) StageView(Stage.Ready) else null
        }
        if (v.stage == Stage.Connecting && now - enteredAt < ReadyTracker.APPEAR_MS) return null
        val slowAt = stageSlowAt(v.stage, enteredAt, readyAt)
        val tried = failedAt
        val due = !trying && tried != null && failedStage == v.stage && now - tried in 0 until TRIED_LINE_MS
        return v.copy(slow = slowAt != null && now >= slowAt, retried = if (due) failed else 0)
    }

    /** When [view] next changes by itself, or null. */
    fun nextChange(status: ChatStatus, readyAt: Long?, now: Long): Long? {
        val v = status.view ?: return readyUntil?.takeIf { status.connected && it > now }
        return listOfNotNull(
            (enteredAt + ReadyTracker.APPEAR_MS).takeIf { v.stage == Stage.Connecting },
            stageSlowAt(v.stage, enteredAt, readyAt),
            failedAt?.let { it + TRIED_LINE_MS },
        ).filter { it > now }.minOrNull()
    }

    /** False: a try is already running. */
    fun beginTry(): Boolean {
        if (trying) return false
        trying = true
        return true
    }

    /** [reached] null: the try was given up (the screen closed), say nothing. */
    fun endTry(reached: Boolean?, now: Long) {
        trying = false
        if (reached == false) {
            failed++
            failedAt = now
            // The next [update] names the state: the failed try's own news
            // may not have reached the screen yet.
            failedStage = null
        } else if (reached == true) {
            failedAt = null
            failedStage = null
        }
    }

    /** One "Try now": [check] asks the house; [onOk] after it answered. */
    fun tryNow(scope: CoroutineScope, check: suspend () -> Boolean, onOk: () -> Unit) {
        if (!beginTry()) return
        scope.launch {
            var reached: Boolean? = null
            try {
                reached = check()
                if (reached == true) onOk()
            } finally {
                endTry(reached, System.currentTimeMillis())
            }
        }
    }

    companion object {
        /** How long "We tried again just now…" stays (the iPhone's number). */
        const val TRIED_LINE_MS = 10_000L
    }
}
