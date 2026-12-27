package com.domovoi.app.roommode

import kotlinx.serialization.json.JsonObject
import java.util.concurrent.TimeUnit
import java.util.concurrent.locks.ReentrantLock
import kotlin.concurrent.withLock
import kotlin.math.roundToInt

/**
 * One turn per wake word, the phone's side (rooms, 1.5.0): the Pi's
 * satellite/wake_claim.py, ported as it is. The wire contract is
 * docs/uml/satellite-protocol.md, "One turn per wake word".
 *
 * While the core's `ready` lists `wake_claim` and the room says
 * `claim: true`, the phone sends `wake_claim` the moment a wake word fires,
 * holding its chime and its music stop until `wake_grant`: **owner** (chime
 * and capture as ever), or **quiet** (no chime, stream up to `stream_ms` of
 * the command, then `quiet_end`; `stream_ms: 0` stands down). No grant in
 * [FAIL_OPEN_MS]: the phone owns the turn. It is what lets the core keep
 * this phone's greeting out of a call another satellite in the room holds.
 *
 * Pure (no audio, no I/O).
 */
object WakeClaim {
    const val ABILITY = "wake_claim"
    /** No `wake_grant` within this: the phone owns the turn (fail open). */
    const val FAIL_OPEN_MS = 150L
    /** After a quiet stream or a stand-down, no wake word for this long. */
    const val COOLDOWN_MS = 1_000L
    /** A quiet stream never runs longer than this before `capture_keep`,
     *  whatever a grant says (the protocol's `stream_ms` is 2000). */
    const val MAX_STREAM_MS = 5_000

    /** `quiet_end` reasons. */
    const val LIMIT = "limit"
    const val STOPPED = "stopped"
    /** `capture_cancel` reasons ([STOPPED] is one too). */
    const val MUTED = "muted"
    const val CALL = "call"
    /** The `ready.features` name for `capture_cancel`. */
    const val CANCEL_FEATURE = "capture_cancel"

    /**
     * A call opened while a capture that began outside it was running, and
     * the core takes `capture_cancel`: the command is not to be answered
     * into the call. A command said during a call goes on, and so does one
     * the core already ended (it is being answered).
     */
    fun cancelledByCall(inCall: Boolean, startedInCall: Boolean, serverEnded: Boolean, features: Set<String>): Boolean =
        inCall && !startedInCall && !serverEnded && CANCEL_FEATURE in features

    // satellite/adaptive_gate.py `GateSettings`, the floor's part.
    private const val FLOOR_WINDOW_FRAMES = 2_000 / RoomProtocol.FRAME_MS
    private const val WAKE_SKIP_FRAMES = 900 / RoomProtocol.FRAME_MS
    private const val MIN_FLOOR_FRAMES = 20

    /** How many frame levels the listening loop keeps for a claim's floor:
     *  the floor window and the wake phrase itself. */
    const val PRE_WAKE_FRAMES = FLOOR_WINDOW_FRAMES + WAKE_SKIP_FRAMES

    /** Under one 16-bit step RMS (20·log10(1/32768)): digital silence,
     *  which the floor leaves out (the Pi's -inf). */
    private const val SILENCE_DBFS = -90.3

    enum class Role { OWNER, QUIET, STAND_DOWN }

    data class Decision(val role: Role, val streamFrames: Int = 0, val failedOpen: Boolean = false)

    /** The answer to a claim, or null (no answer in time: fail open). */
    fun decide(grant: RoomProtocol.ServerFrame.WakeGrant?): Decision {
        if (grant == null) return Decision(Role.OWNER, failedOpen = true)
        // "owner", or a role this phone doesn't know: owning is the safe
        // side (the core drops a duplicate; a missed command is worse).
        if (!grant.quiet) return Decision(Role.OWNER)
        val frames = grant.streamMs.coerceIn(0, MAX_STREAM_MS) / RoomProtocol.FRAME_MS
        return if (frames > 0) Decision(Role.QUIET, frames) else Decision(Role.STAND_DOWN)
    }

    /**
     * What to tell the core when a capture stops, or is never started, with
     * no `utterance_end` (mute, or a late `quiet`), so that no turn or quiet
     * stream waits for it. [utt]: the capture `utterance_start` went out
     * for, else null. [revoked]: [claim] was answered `quiet` late.
     */
    fun stoppedFrame(claim: Int?, revoked: Boolean, utt: Int?, reason: String = MUTED): JsonObject? = when {
        utt != null -> RoomProtocol.captureCancel(claim, utt, reason)
        // No claim, nothing started: the core brings back what the wake paused.
        claim == null -> RoomProtocol.captureCancel(null, null, reason)
        revoked -> RoomProtocol.quietEnd(claim, 0, STOPPED)
        else -> RoomProtocol.captureCancel(claim, null, reason)
    }

    /** `quiet_end`'s reason when the mic gave no frame: [mutedRead] or not. */
    fun micStopReason(mutedRead: Boolean): String = if (mutedRead) MUTED else STOPPED

    /**
     * `capture_cancel`'s reason when a wake ends with no capture: [MUTED]
     * only for a person's Mute, one already undone included ([since] is
     * [MicSendGate.mutes] as it was at the wake); else room mode is only
     * stopping, [STOPPED], which the core takes as a plain cancel.
     */
    fun noCaptureReason(gate: MicSendGate, since: Int): String =
        if (gate.muted || gate.mutes != since) MUTED else STOPPED

    /** A mute this soon after a quiet stream still reaches its turn (the
     *  longest a turn can go on capturing). */
    const val QUIET_CLAIM_MUTABLE_MS = 60_000L

    /** `quiet_end`'s reason once a quiet stream is over: a call or a mute
     *  says none of it is to be used. */
    fun quietReason(inCall: Boolean, reason: String): String = if (inCall) CALL else reason

    /**
     * A late mute not yet known to have reached the core: sent when the mute
     * happens and once more right after the next `ready`, within
     * [QUIET_CLAIM_MUTABLE_MS] of the mute. Times are the caller's clock.
     */
    class LateMute {
        private var pending: Pair<Int, Long>? = null

        /** Mute, [sinceMs] after the quiet stream of [claim] began. */
        @Synchronized
        fun mute(claim: Int?, sinceMs: Long, now: Long): JsonObject? {
            val frame = muteQuietFrame(claim, sinceMs) ?: return null
            pending = claim!! to now
            return frame
        }

        @Synchronized
        fun onReady(now: Long): JsonObject? {
            val p = pending ?: return null
            pending = null
            return if (now - p.second <= QUIET_CLAIM_MUTABLE_MS) {
                RoomProtocol.captureCancel(p.first, null, MUTED)
            } else {
                null
            }
        }
    }

    /** What a mute tells the core about a quiet stream already over, so the
     *  turn still running uses none of it. */
    fun muteQuietFrame(claim: Int?, sinceMs: Long): JsonObject? =
        if (claim != null && sinceMs <= QUIET_CLAIM_MUTABLE_MS) {
            RoomProtocol.captureCancel(claim, null, MUTED)
        } else {
            null
        }

    /** Whether the phone listens on (sending nothing) after a capture ended:
     *  the core ended it mid-speech, and the turn is still this phone's. */
    fun listensOn(ended: ExitReason?, speaking: Boolean, revoked: Boolean): Boolean =
        ended == ExitReason.SERVER && speaking && !revoked

    /**
     * The room's level just before the wake phrase, or null when there is
     * too little of it: the median of the ~2 s of [levels] (one per 30 ms
     * frame, newest last) before the last ~0.9 s, which holds the phrase.
     */
    fun floorDbfs(levels: List<Double>): Double? {
        val end = levels.size - WAKE_SKIP_FRAMES
        if (end <= 0) return null
        val window = levels.subList(maxOf(0, end - FLOOR_WINDOW_FRAMES), end)
            .filter { it.isFinite() && it > SILENCE_DBFS }
            .sorted()
        if (window.size < MIN_FLOOR_FRAMES) return null
        // Python's round (half to even), as the Pi's percentile rounds.
        return window[kotlin.math.round((window.size - 1) * 0.5).roundToInt()]
    }
}

/**
 * The claims of one phone, shared by the listening thread and the socket's
 * thread (the Pi's `ClaimBook`). The listening thread [open]s a claim, sends
 * it and [await]s its grant; as a quiet stream it reads [kept] / [stopped]
 * before each frame and calls [endQuiet]. The socket's thread calls
 * [onGrant], [onKeep] and [onEndCapture].
 */
class ClaimBook {
    private val lock = ReentrantLock()
    private val answered = lock.newCondition()
    private var seq = 0
    private var pending: Int? = null
    private var grant: RoomProtocol.ServerFrame.WakeGrant? = null
    private var owned: Int? = null
    private var revoked: Int? = null
    private var quiet: Int? = null
    private var keep = false
    private var stop = false

    /** A new claim number (increasing; never reused by this phone). */
    fun open(): Int = lock.withLock {
        seq += 1
        pending = seq
        grant = null
        revoked = null
        seq
    }

    /** The grant for [claim], or null when none came in [timeoutMs] (or the
     *  session ended, [abort]). An owner (failing open too) owns it from
     *  here, under the same lock, so a late `quiet` is never lost. */
    fun await(claim: Int, timeoutMs: Long = WakeClaim.FAIL_OPEN_MS): RoomProtocol.ServerFrame.WakeGrant? = lock.withLock {
        var left = TimeUnit.MILLISECONDS.toNanos(timeoutMs)
        while (pending == claim && grant == null && left > 0) left = answered.awaitNanos(left)
        val got = if (pending == claim) grant else null
        pending = null
        grant = null
        if (got?.quiet != true) owned = claim
        got
    }

    /** A `quiet` grant came for [claim] after the phone failed open. */
    fun revoked(claim: Int?): Boolean = lock.withLock { claim != null && revoked == claim }

    /** The quiet stream was picked (`capture_keep`). */
    val kept: Boolean get() = lock.withLock { keep }

    /** The quiet stream is to stop now (`end_capture`, or the session ended). */
    val stopped: Boolean get() = lock.withLock { stop }

    fun endQuiet() = lock.withLock {
        quiet = null
        keep = false
        stop = false
    }

    /** A `wake_grant`. Returns the claim number when it REVOKES a turn the
     *  phone already acts as owner of (a `quiet` grant after failing open),
     *  else null. */
    fun onGrant(frame: RoomProtocol.ServerFrame.WakeGrant): Int? = lock.withLock {
        val claim = frame.claim ?: return null
        if (claim == pending) {
            grant = frame
            // The quiet stream is on from this frame: a `capture_keep` or
            // `end_capture` right behind it is not lost.
            if (frame.quiet) {
                quiet = claim
                keep = false
                stop = false
            }
            answered.signalAll()
        } else if (claim == owned && frame.quiet) {
            revoked = claim
            return claim
        }
        null
    }

    /** `capture_keep`: the quiet stream [claim] was picked. */
    fun onKeep(claim: Int?): Boolean = lock.withLock {
        if (claim == null || claim != quiet) return false
        keep = true
        true
    }

    /** `end_capture {claim}`: stop the quiet stream [claim]; false when it
     *  names none of this phone's (a stale one). */
    fun onEndCapture(claim: Int?): Boolean = lock.withLock {
        if (claim == null || claim != quiet) return false
        stop = true
        true
    }

    /** The session ended: a waiting claim fails open now, a quiet stream stops. */
    fun abort() = lock.withLock {
        pending = null
        grant = null
        if (quiet != null) stop = true
        answered.signalAll()
    }
}

/**
 * A quiet stream's end rules, frame by frame: at most [limit] frames; once
 * kept, the phone's own end of speech or [maxFrames].
 */
class QuietStream(private val limit: Int, private val maxFrames: Int, private val silenceLimit: Int) {
    var frames = 0; private set
    private var speaking = false
    private var silent = 0

    /** Before reading a frame: why the stream is over, or null. */
    fun due(kept: Boolean): String? = when {
        !kept && frames >= limit -> WakeClaim.LIMIT
        kept && frames >= maxFrames -> ExitReason.MAX_LENGTH.wire
        else -> null
    }

    /** After a frame was sent: why the stream is over, or null. */
    fun sent(isSpeech: Boolean, kept: Boolean): String? {
        frames += 1
        if (isSpeech) {
            speaking = true
            silent = 0
        } else if (speaking) {
            silent += 1
            if (kept && silent >= silenceLimit) return ExitReason.SILENCE.wire
        }
        return null
    }
}
