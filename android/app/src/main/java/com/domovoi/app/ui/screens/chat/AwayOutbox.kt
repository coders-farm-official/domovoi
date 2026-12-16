package com.domovoi.app.ui.screens.chat

import com.domovoi.app.away.AwayText
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch
import kotlin.random.Random

/*
 * Away chat's outbox. After the house's serving Tor restarts it can take
 * minutes before its away onion has a usable descriptor (it uploads it only
 * once all three intro circuits are up), so a first "can't reach" is often
 * not the end. A message that can't reach the house stays "Sending…" and is
 * tried again with backoff for [AWAY_RETRY_WINDOW_SECONDS]; only then is it
 * "Not sent". Messages go one at a time, in the order they were queued, and
 * every try of a message is the same message (the caller keeps its client id).
 */

/** How long a message that can't reach the house keeps being tried (5 minutes). */
const val AWAY_RETRY_WINDOW_SECONDS = 300L

/** How one try of a send went, for the outbox. */
enum class AwayAttempt {
    /** The house took the message (what follows, the reply or an error, is the caller's). */
    Reached,

    /** Can't reach the house (connect or intro failed, timeout, DAC2 unanswered): try again. */
    Unreachable,

    /** A definite answer that isn't going to change by waiting: the caller has said why. */
    Refused,
}

/** The pause before retry number [retry] (0 is the first retry): 2, 4, 8, 16,
 *  then 30 s steps, [jitter] (0 to 1) moving it within plus or minus 20%, and
 *  never longer than [remainingMs], the time left in the window. */
internal fun awayRetryDelayMs(retry: Int, jitter: Double, remainingMs: Long): Long {
    val base = when (retry) {
        0 -> 2_000L
        1 -> 4_000L
        2 -> 8_000L
        3 -> 16_000L
        else -> 30_000L
    }
    val spread = (base * (0.8 + 0.4 * jitter.coerceIn(0.0, 1.0))).toLong()
    return spread.coerceIn(0L, remainingMs.coerceAtLeast(0L))
}

/** What "Don't send" does to a waiting message. */
internal enum class AwayTakeBack {
    /** No try wrote the request: it is removed, as if never said. */
    Remove,

    /** A try wrote it, or may have: tries stop, the message stays, marked
     *  "May have been sent" (a retry reuses its client id, so the house dedups). */
    KeepMayHaveBeenSent,
}

internal fun awayTakeBack(written: Boolean): AwayTakeBack = if (written) AwayTakeBack.KeepMayHaveBeenSent else AwayTakeBack.Remove

/** Takes the placeholder reply right after [item] out of [list] (an empty
 *  assistant bubble a cancelled try leaves behind). */
internal fun <T> awayRemovePlaceholderAfter(list: MutableList<T>, item: T, isPlaceholder: (T) -> Boolean) {
    val i = list.indexOf(item)
    if (i >= 0 && i + 1 < list.size && isPlaceholder(list[i + 1])) list.removeAt(i + 1)
}

/** The line shown at the top of the chat while [waiting] messages can't reach
 *  the house yet; null when none is waiting. */
internal fun awayReconnectingLine(waiting: Int): String? = if (waiting > 0) AwayText.RECONNECTING else null

/**
 * A first-in, first-out queue of away sends. [attempt] makes one try of an
 * item (the whole send, a streamed reply included); on
 * [AwayAttempt.Unreachable] the outbox waits ([pause], injectable so tests
 * don't wait in real time) and tries the same item again until its window
 * (counted from when it was queued, [now] injectable) has run out, then calls
 * [gaveUp]. The next item doesn't start before this one is done.
 */
class AwayOutbox<T : Any>(
    private val scope: CoroutineScope,
    private val attempt: suspend (T) -> AwayAttempt,
    private val gaveUp: (T) -> Unit,
    private val windowMs: Long = AWAY_RETRY_WINDOW_SECONDS * 1000,
    private val now: () -> Long = System::currentTimeMillis,
    private val pause: suspend (Long) -> Unit = { delay(it) },
    private val jitter: () -> Double = { Random.nextDouble() },
    /** When the house's `retry_after` hold ends ([now]'s clock; 0: none). A
     *  try, a queued one too, doesn't start before it. */
    private val holdUntilMs: () -> Long = { 0L },
) {
    private class Slot<T>(val item: T, val deadline: Long)

    private val lock = Any()
    private val queue = ArrayDeque<Slot<T>>()
    private var worker: Job? = null
    private var current: Slot<T>? = null
    private var currentJob: Job? = null
    private var retrying = false
    private val _waiting = MutableStateFlow(0)

    /** How many messages can't reach the house yet: the one being tried again
     *  and those queued behind it; 0 when the house is answering. */
    val waiting: StateFlow<Int> get() = _waiting

    private fun publish() {
        _waiting.value = if (retrying) queue.size else 0
    }

    fun enqueue(item: T) {
        synchronized(lock) {
            queue.addLast(Slot(item, now() + windowMs))
            publish()
            if (worker == null) worker = scope.launch { drain() }
        }
    }

    /** Drop [item]: stops its tries, now, if it is the one being tried, and
     *  takes it out of the line otherwise. Nothing of it is sent after this. */
    fun cancel(item: T) {
        synchronized(lock) {
            if (current?.item === item) currentJob?.cancel()
            else queue.removeAll { it.item === item }
            publish()
        }
    }

    /** Stop everything (the chat closed, or away chat was turned off). */
    fun close() {
        synchronized(lock) {
            queue.clear()
            retrying = false
            worker?.cancel()
            worker = null
            current = null
            publish()
        }
    }

    private suspend fun drain() {
        while (true) {
            val slot = synchronized(lock) {
                val head = queue.firstOrNull()
                if (head == null) {
                    worker = null
                    return
                }
                current = head
                head
            }
            try {
                coroutineScope {
                    val job = launch { run(slot) }
                    synchronized(lock) { currentJob = job }
                    job.join()
                }
            } finally {
                synchronized(lock) {
                    queue.remove(slot)
                    // Not after close(): a newer worker may be running by now.
                    if (current === slot) {
                        current = null
                        currentJob = null
                        retrying = false
                    }
                    publish()
                }
            }
        }
    }

    private suspend fun run(slot: Slot<T>) {
        var retry = 0
        while (true) {
            val hold = holdUntilMs() - now()
            if (hold > 0) pause(hold)
            when (attempt(slot.item)) {
                AwayAttempt.Reached, AwayAttempt.Refused -> return
                AwayAttempt.Unreachable -> {
                    val left = slot.deadline - now()
                    if (left <= 0) {
                        gaveUp(slot.item)
                        return
                    }
                    synchronized(lock) {
                        retrying = true
                        publish()
                    }
                    pause(awayRetryDelayMs(retry++, jitter(), left))
                }
            }
        }
    }
}
