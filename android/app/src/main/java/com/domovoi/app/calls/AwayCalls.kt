package com.domovoi.app.calls

import com.domovoi.app.away.AwayConnection
import com.domovoi.app.away.AwayText
import com.domovoi.app.away.HouseReply
import kotlinx.coroutines.channels.ReceiveChannel
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject

/** Where the call requests go: an away connection ([AwayConnectionLink]),
 *  or a fake in the tests. */
interface CallLink {
    suspend fun call(request: JsonObject): ReceiveChannel<HouseReply>
    val isOpen: Boolean
    fun close()
}

class AwayConnectionLink(private val conn: AwayConnection) : CallLink {
    override suspend fun call(request: JsonObject): ReceiveChannel<HouseReply> = conn.call(request)
    override val isOpen: Boolean get() = conn.isOpen
    override fun close() = conn.close()
}

/** A one-answer call request's outcome. */
sealed interface CallReply {
    data class Ok(val body: JsonObject) : CallReply

    /** `ERR` with the house's own [detail] (shown as written). */
    data class Refused(val code: String, val detail: String, val retryAfter: Long?) : CallReply {
        val line: String get() = AwayCallText.forErr(code, detail)
    }

    /** The connection closed first ([byeCode]: the house's BYE, or null). */
    data class Dropped(val byeCode: String?) : CallReply
}

/** The house ended a listen because another of this phone's took its place. */
val StreamEnd.replaced: Boolean get() = this is StreamEnd.Ended && reason == "replaced"

/** How an open `call.listen` or `call.media` ended. */
sealed interface StreamEnd {
    /** Its last EVENT (`listen_ended` / `ended`), with the reason. */
    data class Ended(val reason: String?) : StreamEnd
    data class Refused(val code: String, val detail: String, val retryAfter: Long?) : StreamEnd {
        val line: String get() = AwayCallText.forErr(code, detail)
    }
    data class Dropped(val byeCode: String?) : StreamEnd
}

/**
 * The call requests on an away link (docs/API_REFERENCE.md "Calls from
 * away"). Every refusal keeps the house's `detail` to show as written.
 */
class AwayCallClient(private val link: suspend () -> CallLink) {
    suspend fun single(request: JsonObject): CallReply {
        val replies = link().call(request)
        for (r in replies) {
            when (r) {
                is HouseReply.Resp -> return CallReply.Ok(r.body)
                is HouseReply.Err -> return CallReply.Refused(r.code, r.detail, r.retryAfter)
                is HouseReply.Closed -> return CallReply.Dropped(r.code)
                is HouseReply.Event -> Unit
            }
        }
        return CallReply.Dropped(null)
    }

    suspend fun answer(callId: String) = single(AwayCallWire.answer(callId))
    suspend fun decline(callId: String, busy: Boolean = false) = single(AwayCallWire.decline(callId, busy))
    suspend fun hangup(callId: String) = single(AwayCallWire.hangup(callId))

    /** `call.listen`: [onAnswer] with its RESP, then each ring / cancel to
     *  [onEvent] until the request ends. */
    suspend fun listen(ringOnly: Boolean, onAnswer: (ListenAnswer) -> Boolean, onEvent: (AwayCallEvent) -> Unit): StreamEnd =
        stream(AwayCallWire.listen(ringOnly), { onAnswer(ListenAnswer.of(it)) }, onEvent)

    /** `call.media`: [onAnswer] with the house's half (false: it doesn't
     *  fit, and the request is let go), then the call's events. */
    suspend fun media(request: JsonObject, onAnswer: (MediaAnswer?) -> Boolean, onEvent: (AwayCallEvent) -> Unit): StreamEnd =
        stream(request, { onAnswer(MediaAnswer.of(it)) }, onEvent)

    private suspend fun stream(request: JsonObject, onResp: (JsonObject) -> Boolean, onEvent: (AwayCallEvent) -> Unit): StreamEnd {
        val replies = link().call(request)
        for (r in replies) {
            when (r) {
                is HouseReply.Resp -> if (!onResp(r.body)) return StreamEnd.Ended("refused_by_phone")
                is HouseReply.Event -> {
                    val ev = AwayCallEvent.of(r.body) ?: continue
                    when (ev) {
                        is AwayCallEvent.ListenEnded -> return StreamEnd.Ended(ev.reason)
                        is AwayCallEvent.Ended -> {
                            onEvent(ev)
                            return StreamEnd.Ended(ev.reason)
                        }
                        else -> onEvent(ev)
                    }
                }
                is HouseReply.Err -> return StreamEnd.Refused(r.code, r.detail, r.retryAfter)
                is HouseReply.Closed -> return StreamEnd.Dropped(r.code)
            }
        }
        return StreamEnd.Dropped(null)
    }
}

/** [link] closed once, however many ask: [onClose] gives back a hold, which
 *  given back twice would take another's with it. */
class OnceCloseLink(private val link: CallLink, private val onClose: () -> Unit) : CallLink by link {
    private val closed = java.util.concurrent.atomic.AtomicBoolean()

    override fun close() {
        if (!closed.compareAndSet(false, true)) return
        try {
            link.close()
        } finally {
            onClose()
        }
    }
}

/** The ring-only link isn't opened while the line at home listens: nothing
 *  was tried, so nothing is known or said of the house, and no back-off. */
class HomeLineStandDown : java.io.IOException("the line at home is listening")

/**
 * Android's "Ring this phone when I'm away" (1.6.0 C2b, opt-in): a link of
 * its own whose FIRST request is `{"op": "call.listen", "ring_only": true}`.
 * The house lets such a link do nothing but the call requests (`call.start`
 * and every chat request are `ERR not_allowed`) and closes it after 24 hours
 * with `BYE max_age`, never during a call; the phone then makes a fresh
 * handshake at once. The phone never closes it during a call either: a stop
 * asked for then waits for the call to end.
 */
class AwayRingLink(
    private val open: suspend () -> CallLink,
    /** The listen's answer: false stops the link (the house can't carry the
     *  audio, or the app can't: [AwayCallGate]). */
    private val keep: (ListenAnswer) -> Boolean,
    private val onEvent: (AwayCallEvent) -> Unit,
    private val inCall: () -> Boolean,
    private val sleep: suspend (Long) -> Unit = { delay(it) },
    /** Where a refusal's line is said while the link waits to try again. */
    private val say: (String) -> Unit = {},
    /** How each try ended (a link that never opened counts as dropped). */
    private val onEnd: (StreamEnd) -> Unit = {},
) {
    @Volatile private var stopWanted = false
    @Volatile private var current: CallLink? = null

    /** Done once [stop] was asked for: ends a wait between two tries. */
    private val stopped = kotlinx.coroutines.CompletableDeferred<Unit>()

    /** A [wake] not yet used by a wait. */
    private val wakes = kotlinx.coroutines.channels.Channel<Unit>(kotlinx.coroutines.channels.Channel.CONFLATED)

    /** Try again now: the network changed, or the home line lost the house. */
    fun wake() {
        wakes.trySend(Unit)
    }

    /** The link listening now (a ring on it is answered on it), or null. */
    val link: CallLink? get() = current

    /** The newest link it listened on, ended or not: a ring that came on it
     *  is this one's to take down when it is stopped. */
    @Volatile var lastLink: CallLink? = null
        private set

    /** What to do after a ring-only listen ended. */
    sealed interface Next {
        data class Reconnect(val afterMs: Long) : Next
        /** Say [line], and look again after [retryAfterMs]: nothing the wire
         *  says (a BYE, an ERR) latches the link off for good. */
        data class Stop(val line: String, val retryAfterMs: Long) : Next
    }

    /** Stop the link: now, or once the call on it is over. */
    fun stop() {
        stopWanted = true
        stopped.complete(Unit)
        if (!inCall()) current?.close()
    }

    /** [sleep], cut short by [stop]: a link stopped while it waits (up to 10
     *  minutes) ends now, not then. */
    private suspend fun pause(ms: Long): Boolean = coroutineScope {
        var early = false
        val timer = launch { sleep(ms) }
        val woken = launch {
            kotlinx.coroutines.selects.select<Unit> {
                stopped.onAwait { }
                wakes.onReceive { early = true }
            }
            timer.cancel()
        }
        timer.join()
        woken.cancel()
        early
    }

    /** Runs until stopped (or refused for good); returns the line to show. */
    suspend fun run(): String = coroutineScope {
        val watcher = launch {
            // A stop asked for during a call goes once the call is over.
            while (isActive) {
                delay(1_000)
                if (stopWanted && !inCall()) current?.close()
            }
        }
        var attempt = 0
        try {
            while (!stopWanted) {
                val link = try {
                    open()
                } catch (e: kotlinx.coroutines.CancellationException) {
                    throw e
                } catch (e: HomeLineStandDown) {
                    attempt = 0
                    pause(STAND_DOWN_MS)
                    continue
                } catch (e: Exception) {
                    onEnd(StreamEnd.Dropped(null))
                    if (pause(backoff(attempt++))) attempt = 0
                    continue
                }
                // Stopped while it dialled (it can take a minute): nothing is
                // asked of a house the person has left.
                if (stopWanted) {
                    runCatching { link.close() }
                    break
                }
                current = link
                lastLink = link
                // A wake from before this link connected is used up by it.
                wakes.tryReceive()
                var refusedByPhone = false
                val end = AwayCallClient { link }.listen(ringOnly = true, onAnswer = { answer ->
                    keep(answer).also { if (!it) refusedByPhone = true }
                }, onEvent = onEvent)
                current = null
                runCatching { link.close() }
                if (stopWanted) break
                if (!refusedByPhone) onEnd(end)
                if (refusedByPhone) {
                    // The house can't carry the audio now (its call helper
                    // restarting, say): said, and looked at again after the
                    // slow retry like every other stop, never left off until
                    // the app is next opened (R8-ANDROID-FIXES-4).
                    say(AwayCallText.REASONS.getValue("helper_down"))
                    pause(SLOW_RETRY_MS)
                    attempt = 0
                    continue
                }
                when (val next = after(end, attempt)) {
                    is Next.Stop -> {
                        say(next.line)
                        pause(next.retryAfterMs)
                        attempt = 0
                    }
                    is Next.Reconnect -> {
                        attempt = if (next.afterMs == 0L) 0 else attempt + 1
                        if (next.afterMs > 0 && pause(next.afterMs)) attempt = 0
                    }
                }
            }
            ""
        } finally {
            watcher.cancel()
            current?.let { runCatching { it.close() } }
            current = null
        }
    }

    companion object {
        /** A refusal or a BYE that rests on the house's state: left alone for
         *  10 minutes (as a failed proof at home, RingLinePolicy.LOCKOUT_MS). */
        const val SLOW_RETRY_MS = 10 * 60_000L

        /** How often a link standing down looks again by itself; [wake] is
         *  what usually ends the wait. */
        const val STAND_DOWN_MS = 30_000L

        private val BACKOFF_MS = longArrayOf(5_000, 15_000, 30_000, 60_000, 120_000, 300_000)

        fun backoff(attempt: Int): Long = BACKOFF_MS[attempt.coerceIn(0, BACKOFF_MS.size - 1)]

        /** After a ring-only listen ended. */
        fun after(end: StreamEnd, attempt: Int): Next = when (end) {
            // The house's 24 hours are up: a fresh handshake, at once.
            is StreamEnd.Dropped -> when (end.byeCode) {
                "max_age" -> Next.Reconnect(0)
                "revoked", "away_off" -> Next.Stop(AwayText.forBye(end.byeCode), SLOW_RETRY_MS)
                else -> Next.Reconnect(backoff(attempt))
            }
            // Another listen of this phone took over (its line at home, say):
            // not a fight; look again later.
            is StreamEnd.Ended -> Next.Reconnect(if (end.reason == "replaced") 300_000 else backoff(attempt))
            is StreamEnd.Refused -> when (end.code) {
                "rate", "unavailable", "busy" ->
                    Next.Reconnect(end.retryAfter?.let { (it * 1000).coerceIn(5_000, 3_600_000) } ?: backoff(maxOf(attempt, 2)))
                else -> Next.Stop(end.line, SLOW_RETRY_MS)
            }
        }
    }
}
