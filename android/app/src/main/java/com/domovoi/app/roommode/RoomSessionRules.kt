package com.domovoi.app.roommode

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

/**
 * What the room makes of the core's refusals, and when it tries again —
 * pure, so the approval path is tested on the JVM (RoomSessionRulesTest).
 *
 * Strict pairing (the core's default) parks a new room until a person
 * approves it on the dashboard, answering every hello with
 * `error{reason: awaiting_approval, code}` and closing; the code is the one
 * ON FILE, which the room shows. A different device that owns the room
 * gets `pairing_rejected`; a second device asking for a name another is
 * already waiting under gets `approval_conflict` (for three minutes). The
 * core allows 20 approval requests per address in 10 minutes, so a parked
 * room asks again every 35 s.
 */
object RoomSessionRules {
    data class Verdict(
        /** The link state to show, or null when the error is not about the
         *  connection (a turn failed: it ends the turn). */
        val link: RoomEngine.Link?,
        /** The session's outcome for the connect loop, or null. */
        val outcome: String?,
        /** A new approval code to keep (the core's, for this request). */
        val code: String? = null,
    )

    const val REJECTED_TEXT =
        "Another device is this room on the server. On the dashboard, open the room under Settings → Rooms and " +
            "reset its pairing, or hold Exit to leave room mode and forget this room."
    const val CONFLICT_TEXT =
        "Another device is already waiting for approval as this room. Reject it on the dashboard, or wait three " +
            "minutes and this phone takes its place."
    const val THROTTLED_TEXT = "too many approval requests from this network; trying again shortly"

    /** `satellite_id_mismatch` (1.5.0): the server read another device's
     *  name in this phone's hello. The phone always names itself, so this
     *  is a fault (an old server copy, a proxy rewriting the path): said in
     *  household words, retried like a refusal. */
    const val MISMATCH_TEXT =
        "The server did not recognise this phone. Hold Exit to leave room mode and forget this room, then set the " +
            "phone up again with a new code from the dashboard."

    fun verdict(reason: String?, code: String?, current: String?, approvedBefore: Boolean = false): Verdict = when (reason) {
        "awaiting_approval" -> {
            val keep = code?.takeIf { c -> c.length in 4..8 && c.all { it in '0'..'9' } }
            // Parked after the core had accepted this room: it was removed on
            // the dashboard (or its pairing reset).
            Verdict(RoomEngine.Link.AwaitingApproval(keep ?: current, removed = approvedBefore), "awaiting_approval", keep)
        }
        "pairing_rejected" -> Verdict(RoomEngine.Link.Rejected(REJECTED_TEXT), "pairing_rejected")
        "approval_conflict" -> Verdict(RoomEngine.Link.Conflict(CONFLICT_TEXT), "approval_conflict")
        "approval_throttled" -> Verdict(RoomEngine.Link.Offline(THROTTLED_TEXT), "approval_throttled")
        "approval_code_invalid" -> Verdict(null, "approval_code_invalid")
        "satellite_id_mismatch" -> Verdict(RoomEngine.Link.Rejected(MISMATCH_TEXT), "satellite_id_mismatch")
        "hello_required" -> Verdict(null, "hello_required")
        else -> Verdict(null, null)
    }

    /** How long the connect loop waits after a session that ended with
     *  [outcome] (milliseconds), given the running [backoff]. */
    fun retryAfterMs(outcome: String, backoff: Long): Long = when (outcome) {
        "ready" -> 1_000L
        "awaiting_approval" -> APPROVAL_RETRY_MS
        "pairing_rejected", "approval_conflict", "approval_throttled", "satellite_id_mismatch" -> REFUSED_RETRY_MS
        "approval_code_invalid" -> 1_000L
        else -> backoff
    }

    /** The Pi's words for a session given up for want of `ready`. */
    const val NO_READY_TEXT = "the server didn't finish connecting; trying again"

    /** The link to show after a session ended before `ready` with no
     *  refusal: [ReadyWait.NO_READY], a close or a failure. */
    fun endedBeforeReady(outcome: String): RoomEngine.Link = RoomEngine.Link.Offline(
        if (outcome == ReadyWait.NO_READY) NO_READY_TEXT else "the server closed the connection ($outcome)",
    )

    /** The link while the next attempt dials and waits: a refusal, the
     *  approval code and "didn't finish connecting" stay on the screen. */
    fun whileDialing(link: RoomEngine.Link): RoomEngine.Link {
        val keep = link is RoomEngine.Link.AwaitingApproval || link is RoomEngine.Link.Rejected ||
            link is RoomEngine.Link.Conflict || (link is RoomEngine.Link.Offline && link.reason == NO_READY_TEXT)
        return if (keep) link else RoomEngine.Link.Connecting
    }

    /** The wait after the one that just took [current]. */
    fun nextBackoff(current: Long, cap: Long): Long = minOf(cap, current * 2)

    const val RECONNECT_CAP_MS = 30_000L
    const val APPROVAL_RETRY_MS = 35_000L
    const val REFUSED_RETRY_MS = 60_000L
}

/**
 * One session's wait for `ready`, with a deadline: `ready`, a refusal or the
 * socket's end finishes it; otherwise [giveUp] runs once and the outcome is
 * [NO_READY] (the Pi's `_ready_watch`).
 */
class ReadyWait(
    private val giveUp: () -> Unit,
    private val pause: suspend (Long) -> Unit = { delay(it) },
) {
    private val result = CompletableDeferred<String>()
    private var givenUp = false

    /** `ready` arrived. False: the session was already given up, so the
     *  frame is ignored. */
    @Synchronized
    fun ready(): Boolean {
        if (givenUp) return false
        result.complete("ready")
        return true
    }

    /** A refusal, a close or a failure. */
    fun end(outcome: String) {
        result.complete(outcome)
    }

    suspend fun await(): String = coroutineScope {
        val timer = launch {
            pause(READY_DEADLINE_MS)
            if (abandon()) {
                giveUp()
                result.complete(NO_READY)
            }
        }
        val outcome = result.await()
        timer.cancel()
        outcome
    }

    @Synchronized
    private fun abandon(): Boolean {
        if (result.isCompleted) return false
        givenUp = true
        return true
    }

    companion object {
        /** The Pi's `[health] ready_deadline_sec`. */
        const val READY_DEADLINE_MS = 120_000L
        const val NO_READY = "no_ready"
    }
}
