package com.domovoi.app.calls

import com.domovoi.app.net.DomovoiJson
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.put

/** Who is calling: a room, by its Settings name. */
data class RingFrom(val roomId: String?, val label: String)

/** A ring this phone holds: the house's `ring` frame (or `call.listen`
 *  EVENT from away, the same shape). */
data class Ring(val callId: String, val from: RingFrom, val ringUntil: String?) {
    /** What the incoming call says: "Kitchen is calling". */
    val title: String get() = "${from.label} is calling"
}

/** What a frame from the house means to the phone. */
sealed interface LineEvent {
    /** Send this text frame on the line. */
    data class Send(val text: String) : LineEvent

    /** The line is up (`listening`): this phone can be rung now. */
    data object Listening : LineEvent

    /** Ring: show the incoming call with Answer and Decline. Never answer by itself. */
    data class Rang(val ring: Ring) : LineEvent

    /** Stop ringing: a missed call for the person (unless they declined it). */
    data class Cancelled(val callId: String, val reason: String) : LineEvent

    /** This phone's answer won: open the audio socket at [audioPath] now. */
    data class Answered(val callId: String, val audioPath: String) : LineEvent

    /** The answer lost (`already_answered`) or the call is gone (`not_ringing`). */
    data class AnswerLost(val callId: String?, val code: String) : LineEvent

    /** The house turned the line away before a challenge (`{"type":"error","code"}`, then 1008). */
    data class Refused(val code: String) : LineEvent
}

/**
 * The ringing line's frames (docs/API_REFERENCE.md §3.13d, "WS
 * /v1/calls/listen"; the house's side is domovoi/calls.py `run_line` and
 * domovoi/main.py `calls_listen`). Pure: the socket is [RingLineClient]'s.
 *
 * The first frame is the challenge, answered at once with the ring key's
 * proof; then `listening`, and `ring` / `ring_cancel` / `answered` /
 * `error` / `pong`. Nothing here ever answers a call: [answer] is called
 * only from a person's press of Answer, and an `answered` frame for a call
 * this phone didn't answer is ignored. The audio path is never taken from
 * the frame beyond checking it is the call's own (`/v1/calls/<id>/audio`).
 */
class RingLineMachine(
    private val subject: String,
    private val fingerprint: String,
    private val seed: ByteArray,
    private val context: String = CallProof.LISTEN_CONTEXT,
) {
    enum class Phase { AWAITING_CHALLENGE, AWAITING_LISTENING, LISTENING }

    var phase: Phase = Phase.AWAITING_CHALLENGE
        private set

    private val rings = LinkedHashMap<String, Ring>()
    private val answering = HashSet<String>()

    /** How long this house rings, from its `listening` frame (0: unsaid). */
    @Volatile var ringTimeoutSec = 0
        private set

    private val GONE_KEPT = 8

    /** The rings held now, oldest first. */
    val ringing: List<Ring> get() = rings.values.toList()

    @Synchronized
    fun onText(text: String): List<LineEvent> {
        if (text.length > MAX_FRAME) return emptyList()
        val frame = runCatching { DomovoiJson.parseToJsonElement(text) as? JsonObject }.getOrNull() ?: return emptyList()
        val type = frame.str("type")
        when (phase) {
            Phase.AWAITING_CHALLENGE -> {
                if (type == "error") return listOf(LineEvent.Refused(frame.str("code") ?: "refused"))
                val challenge = CallProof.challengeOf(frame) ?: return emptyList()
                phase = Phase.AWAITING_LISTENING
                return listOf(LineEvent.Send(CallProof.answer(seed, context, subject, challenge, fingerprint)))
            }
            Phase.AWAITING_LISTENING -> {
                if (type == "listening") {
                    ringTimeoutSec = (frame["ring_timeout_sec"] as? JsonPrimitive)?.content?.toIntOrNull() ?: 0
                    phase = Phase.LISTENING
                    return listOf(LineEvent.Listening)
                }
                if (type == "error") return listOf(LineEvent.Refused(frame.str("code") ?: "refused"))
                return emptyList()
            }
            Phase.LISTENING -> return listening(type, frame)
        }
    }

    private fun listening(type: String?, frame: JsonObject): List<LineEvent> {
        val callId = frame.str("call_id")
        return when (type) {
            "ring" -> {
                if (!CallProof.validCallId(callId) || callId in rings) return emptyList()
                val ring = ringOf(frame) ?: return emptyList()
                rings[ring.callId] = ring
                listOf(LineEvent.Rang(ring))
            }
            "ring_cancel" -> {
                if (callId == null) return emptyList()
                if (rings.remove(callId) == null) {
                    if (CallProof.validCallId(callId)) {
                        gone[callId] = frame.str("reason") ?: "caller_ended"
                        if (gone.size > GONE_KEPT) gone.remove(gone.keys.first())
                    }
                    return emptyList()
                }
                answering -= callId
                listOf(LineEvent.Cancelled(callId, frame.str("reason") ?: "caller_ended"))
            }
            "answered" -> {
                // Only for a call a person answered here, and only its own path.
                if (callId == null || callId !in answering) return emptyList()
                val path = frame.str("audio_path")
                answering -= callId
                rings.remove(callId)
                if (path != audioPath(callId)) return listOf(LineEvent.AnswerLost(callId, "bad_audio_path"))
                listOf(LineEvent.Answered(callId, path))
            }
            "error" -> {
                val code = frame.str("code") ?: "refused"
                if (callId != null) {
                    answering -= callId
                    rings.remove(callId)
                }
                listOf(LineEvent.AnswerLost(callId, code))
            }
            else -> emptyList()
        }
    }

    /** Calls this line was told are over though it never held them (the
     *  house's cancel can reach this line before the phone adopts the ring). */
    private val gone = LinkedHashMap<String, String>()

    /** Why [callId] is already over, if this line heard so. */
    @Synchronized
    fun goneReason(callId: String): String? = gone[callId]

    /** A ring the house sent this phone another way (away), answerable here
     *  from now: the house takes an answer from whichever line a rung phone
     *  has. False while this line isn't listening, or once it heard the
     *  call is over. */
    @Synchronized
    fun adopt(ring: Ring): Boolean {
        if (phase != Phase.LISTENING || ring.callId in gone) return false
        rings[ring.callId] = ring
        return true
    }

    /** The `answer` frame for a ring this phone holds, when a PERSON pressed
     *  Answer; null for any other call id. */
    @Synchronized
    fun answer(callId: String): String? {
        if (phase != Phase.LISTENING || callId !in rings) return null
        answering += callId
        return frame("answer", callId)
    }

    /** The `decline` frame: a person's "no" ends the ring at once ([busy]:
     *  this phone is already in a call). Null when there is no such ring. */
    @Synchronized
    fun decline(callId: String, busy: Boolean = false): String? {
        if (phase != Phase.LISTENING || rings.remove(callId) == null) return null
        answering -= callId
        return buildJsonObject {
            put("type", "decline")
            put("call_id", callId)
            put("reason", if (busy) "busy" else "declined")
        }.toString()
    }

    fun ping(): String = """{"type":"ping"}"""

    private fun frame(type: String, callId: String) = buildJsonObject {
        put("type", type)
        put("call_id", callId)
    }.toString()

    companion object {
        /** The house ignores text frames over 1 KiB; so does the phone. */
        const val MAX_FRAME = 4096

        fun audioPath(callId: String) = "/v1/calls/$callId/audio"

        /** A `ring` frame (home) or `ring` EVENT (away) as a [Ring], or null. */
        fun ringOf(frame: JsonObject): Ring? {
            val callId = frame.str("call_id")?.takeIf(CallProof::validCallId) ?: return null
            val from = frame["from"] as? JsonObject
            val roomId = from?.str("room_id")
            val label = from?.str("label")?.trim()?.takeIf { it.isNotEmpty() }?.take(60)
                ?: roomId?.takeIf { it.isNotBlank() }?.take(60) ?: "A room"
            return Ring(callId, RingFrom(roomId, label), frame.str("ring_until"))
        }

        private fun JsonObject.str(key: String): String? =
            (this[key] as? JsonPrimitive)?.takeIf { it.isString }?.contentOrNull
    }
}

/** How a ringing line ended. */
sealed interface LineEnd {
    /** Turned away before a challenge, with the house's code. */
    data class Refused(val code: String) : LineEnd

    /** Closed 4401 `ring_key_proof`: the house didn't accept the signature. */
    data object ProofFailed : LineEnd

    /** A newer line of this phone took over (1000 `replaced`). */
    data object Replaced : LineEnd

    /** Any other close or a dropped connection. */
    data class Dropped(val code: Int?, val reason: String?) : LineEnd

    /** The house hasn't proved itself on this network, or can't be reached. */
    data class NotHome(val why: String) : LineEnd

    companion object {
        fun ofClose(code: Int, reason: String?): LineEnd = when {
            code == CallProof.CLOSE_PROOF -> ProofFailed
            code == 1000 && reason == "replaced" -> Replaced
            else -> Dropped(code, reason)
        }
    }
}

/** What to do after a line ended. */
sealed interface LineNext {
    data class Retry(val afterMs: Long) : LineNext

    /** Register the ring key again (on the home network), then retry once. */
    data object Reregister : LineNext

    /** Say [line], and look again after [retryAfterMs]. There is no stop that
     *  only the person can undo: a close or a frame on the line is the
     *  network's word, not a verified fact (R8-ANDROID-CALLS-2), so a refusal
     *  only slows the line down. */
    data class Stop(val line: String, val retryAfterMs: Long) : LineNext
}

/**
 * When a ringing line comes back. NOTHING the wire says stops home ringing
 * for good: a forged 4401 close or `error` frame would otherwise turn
 * ringing off until the person noticed (R8-ANDROID-CALLS-2). What is
 * terminal is local only: the setting off, an unpaired phone, room mode (the
 * controller's `mayListen`), and the person's own off-and-on.
 *
 * A refusal says its line and waits long: a failed proof 10 minutes (each
 * bad signature counts toward the house's lockout, 5 in 10 minutes refuse
 * the phone for 10 minutes, so one try per 10 minutes can never lock the
 * phone out), a lockout the same, a refusal that rests on the house's
 * state (not claimed, shared screen, no device key, a household token the
 * house doesn't take) 5 minutes, so it comes back by itself once the house
 * is put right.
 */
object RingLinePolicy {
    private val BACKOFF_MS = longArrayOf(5_000, 15_000, 30_000, 60_000, 120_000, 300_000)

    fun backoff(attempt: Int): Long = BACKOFF_MS[attempt.coerceIn(0, BACKOFF_MS.size - 1)]

    fun after(end: LineEnd, attempt: Int, reregistered: Boolean): LineNext = when (end) {
        LineEnd.ProofFailed -> LineNext.Stop(CallsText.PROOF_FAILED, LOCKOUT_MS)
        LineEnd.Replaced -> LineNext.Retry(backoff(maxOf(attempt, 2)))
        is LineEnd.NotHome -> LineNext.Retry(backoff(maxOf(attempt, 3)))
        is LineEnd.Dropped -> LineNext.Retry(backoff(attempt))
        is LineEnd.Refused -> when (end.code) {
            "no_ring_key" ->
                if (reregistered) LineNext.Stop(CallsText.NO_RING_KEY, SLOW_RETRY_MS) else LineNext.Reregister
            "too_many_tries" -> LineNext.Stop(CallsText.TOO_MANY_TRIES, LOCKOUT_MS)
            "not_claimed" -> LineNext.Stop(CallsText.NOT_CLAIMED, SLOW_RETRY_MS)
            "shared_screen" -> LineNext.Stop(CallsText.SHARED_SCREEN, SLOW_RETRY_MS)
            "device_key_missing" -> LineNext.Stop(CallsText.DEVICE_KEY, SLOW_RETRY_MS)
            "unauthorized", "setup_required", "cross_origin" -> LineNext.Stop(CallsText.UNAUTHORIZED, SLOW_RETRY_MS)
            "not_home_network" -> LineNext.Retry(backoff(maxOf(attempt, 3)))
            // identity_unavailable, unavailable, anything new: the house
            // can't check now; try again later.
            else -> LineNext.Retry(backoff(maxOf(attempt, 2)))
        }
    }

    /** The house's lockout after failed proofs. */
    const val LOCKOUT_MS = 10 * 60_000L

    /** How long a refusal that rests on the house's state is left alone. */
    const val SLOW_RETRY_MS = 5 * 60_000L
}

/** What the app says about calls (the iPhone says the same). */
object CallsText {
    const val RING_AT_HOME = "Ring this phone at home"
    const val RING_AT_HOME_SUB =
        "Rooms can ring you on this phone while it's on the home network: \"Domovoi, call Mom.\" " +
            "While it's on, a notification stays to say the phone is listening for calls."
    const val RING_AWAY = "Ring this phone when I'm away"
    const val RING_AWAY_SUB =
        "Keeps a second, call-only connection to the house over away chat's private link, so a room can ring " +
            "you anywhere. It uses more battery. The house renews it every 24 hours, never during a call."
    const val LISTENING = "Rooms can ring this phone."
    const val CONNECTING = "Connecting to the house…"
    const val LINE_UNREACHABLE = "Can't reach the house's calls line. Domovoi keeps trying."
    const val NOT_HOME = "You're not at home, so rooms can't ring this phone right now."
    const val ROOM_MODE = "This phone is a room now, so it isn't rung as a person's phone."
    const val NOT_PAIRED = "Pair this phone with your Domovoi first."
    const val PROOF_FAILED =
        "The house didn't accept this phone's ring key, so it can't ring here. " +
            "Turn \"$RING_AT_HOME\" off and on again at home to set it up again."
    const val TOO_MANY_TRIES =
        "The house has stopped ringing this phone for ten minutes after too many failed tries."
    const val NO_RING_KEY = "The house doesn't have this phone's ring key. Turn \"$RING_AT_HOME\" off and on again at home."
    const val NOT_CLAIMED = "Say \"This is me\" on this phone first: rooms ring a person's own phones."
    const val SHARED_SCREEN = "This is a shared screen, so rooms can't ring it."
    const val DEVICE_KEY = "This phone hasn't finished registering with the house. Open the app at home and try again."
    const val UNAUTHORIZED = "The house didn't accept this phone's household token."
    const val NOT_PROVEN = "The house hasn't proved who it is on this network, so the phone isn't listening for calls."
    const val LAN_ONLY = "Calls are set up on the home network only. Try again at home."
    const val GUEST = "Calls are for household members' own phones, not a guest or a shared screen."
    const val BAD_KEY = "The house couldn't use this phone's ring key. Turn \"$RING_AT_HOME\" on again to make a new one."
    const val RING_KEY_REFUSED =
        "The house couldn't set up calls for this phone. Try again at home, and update Domovoi on both if it keeps happening."
    const val FINGERPRINT_CHANGED =
        "The house answered with an identity this phone didn't pin, so calls weren't set up."
    const val NOTIFICATIONS_OFF =
        "Notifications are off for Domovoi, so an incoming call can't show. Allow them in the phone's settings."
    const val MISSED = "Missed call"
    const val ANSWERED_ELSEWHERE = "Answered on another phone"
    const val CALL_GONE = "That call has ended."
    const val AUDIO_FAILED = "The call couldn't open on this phone."

    /** A call the house ended because the room was muted. */
    const val MUTED_ENDED = "That room's microphone was muted, so the call ended."

    /** "Don't ring me" choices (the dashboard's words, web/static/calls.jsx). */
    val DND_CHOICES = listOf(
        "off" to "Off",
        "hour" to "For an hour",
        "morning" to "Until morning",
        "until_off" to "Until I turn it back on",
    )

    /** Why one of the person's phones can't ring (`why_not`). */
    fun whyNot(code: String?): String = when (code) {
        "no_device_key" -> "hasn't finished registering with the house"
        "shared_screen" -> "is a shared screen"
        "calls_not_set_up" -> "hasn't turned calls on in the app"
        null -> ""
        else -> code
    }

    /** A ring that stopped, for the Calls list. */
    fun cancelled(reason: String): String = when (reason) {
        "answered_elsewhere" -> ANSWERED_ELSEWHERE
        else -> MISSED
    }

    /** The audio socket's end (`dropin_end` reason, or a close). */
    fun ended(reason: String?): String = when (reason) {
        null, "", "ended", "hangup", "closed", "bye" -> "Call ended."
        "call_gone" -> CALL_GONE
        "target_muted" -> MUTED_ENDED
        "timed_out", "timeout" -> "The call timed out."
        else -> "Call ended."
    }

    /** An error code on the line after an answer. */
    fun answerLost(code: String): String = when (code) {
        "already_answered" -> ANSWERED_ELSEWHERE
        "not_ringing", "call_gone", "no_such_call" -> CALL_GONE
        "target_muted" -> com.domovoi.app.dropin.ROOM_MUTED
        else -> AUDIO_FAILED
    }
}
