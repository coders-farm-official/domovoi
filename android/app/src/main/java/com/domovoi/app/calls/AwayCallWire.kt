package com.domovoi.app.calls

import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.longOrNull
import kotlinx.serialization.json.put

/**
 * Calls from away (1.6.0, phases C2/C2b): the seven `call.*` requests on
 * the away chat link (docs/API_REFERENCE.md "Calls from away"; the house's
 * schema is domovoi/away/wire.py, closed: any other key is `ERR
 * bad_request`). Pure: requests built, answers and events read.
 */
object AwayCallWire {
    fun listen(ringOnly: Boolean = false): JsonObject = buildJsonObject {
        put("op", "call.listen")
        if (ringOnly) put("ring_only", true)
    }

    fun answer(callId: String): JsonObject = op("call.answer", callId)

    fun decline(callId: String, busy: Boolean = false): JsonObject = buildJsonObject {
        put("op", "call.decline")
        put("call_id", callId)
        put("reason", if (busy) "busy" else "declined")
    }

    fun hangup(callId: String): JsonObject = op("call.hangup", callId)

    /** A phone calls a room: from the app's open screen on an unlocked phone only. */
    fun start(roomId: String, clientId: String): JsonObject = buildJsonObject {
        put("op", "call.start")
        put("room_id", roomId)
        put("client_id", clientId)
    }

    /** The phone's keys (32 bytes each) and at most [MAX_CANDIDATES] of its
     *  own globally routable candidates ([CallCandidates.usable]). */
    fun media(callId: String, pub: ByteArray, tokenHalf: ByteArray, pqHalf: ByteArray, candidates: List<Candidate>): JsonObject {
        require(pub.size == 32 && tokenHalf.size == 32 && pqHalf.size == 32) { "each key is 32 bytes" }
        return buildJsonObject {
            put("op", "call.media")
            put("call_id", callId)
            put("pub", CallProof.b64url(pub))
            put("token_half", CallProof.b64url(tokenHalf))
            put("pq_half", CallProof.b64url(pqHalf))
            put("candidates", buildJsonArray {
                candidates.take(MAX_CANDIDATES).forEach { c ->
                    add(buildJsonObject {
                        put("family", c.family)
                        put("kind", c.kind)
                        put("address", c.address)
                        put("port", c.port)
                    })
                }
            })
        }
    }

    /** `call.result`: connected, and how ([RESULT_STEPS]). */
    fun connected(callId: String, step: String): JsonObject {
        require(step in RESULT_STEPS)
        return buildJsonObject {
            put("op", "call.result")
            put("call_id", callId)
            put("connected", true)
            put("step", step)
        }
    }

    /** `call.result`: not connected, and why ([RESULT_REASONS]). */
    fun failed(callId: String, reason: String): JsonObject {
        require(reason in RESULT_REASONS)
        return buildJsonObject {
            put("op", "call.result")
            put("call_id", callId)
            put("connected", false)
            put("reason", reason)
        }
    }

    private fun op(name: String, callId: String) = buildJsonObject {
        put("op", name)
        put("call_id", callId)
    }

    /** An answer's `"stun": [{"host", "port"}]` (call.listen's or
     *  call.media's): a name and a port 1..65535 each, at most [MAX_STUN]. */
    fun stunList(o: JsonObject): List<Pair<String, Int>> =
        (o["stun"] as? JsonArray).orEmpty().mapNotNull { s ->
            val so = s as? JsonObject ?: return@mapNotNull null
            val host = so.str("host")?.trim()?.takeIf { it.isNotEmpty() && it.length <= 253 } ?: return@mapNotNull null
            host to (so.int("port")?.takeIf { it in 1..65535 } ?: return@mapNotNull null)
        }.distinct().take(MAX_STUN)

    const val MAX_CANDIDATES = 16
    const val MAX_STUN = 8
    val CANDIDATE_KINDS = setOf("lan", "ipv6", "upnp", "forward", "stun", "guess", "cached")
    val RESULT_STEPS = setOf("dial", "ipv6", "punch")
    val RESULT_REASONS = setOf("no_direct_path", "link_lost", "timeout", "udp_blocked", "cancelled", "failed")
}

/** A direct-link candidate: `{family, kind, address, port}`. */
data class Candidate(val family: Int, val kind: String, val address: String, val port: Int)

/**
 * `call.listen`'s RESP: `{"calls": 1, "audio": bool, "ring_timeout_sec": 30,
 * "stun": [{"host", "port"}], "outside_lookups": bool}`. The STUN list is
 * call.media's, given early so the phone can learn its own internet address
 * before it sends its candidates; empty and false when the house doesn't
 * ask outside servers. [outsideLookups] null: a house from before the list
 * came with the listen (call.media's list then stands).
 */
data class ListenAnswer(
    val calls: Int,
    val audio: Boolean,
    val ringTimeoutSec: Int,
    val stun: List<Pair<String, Int>> = emptyList(),
    val outsideLookups: Boolean? = null,
    /** The house's call rooms, when it sends them ([listenRooms]). */
    val rooms: List<CallRoom>? = null,
) {
    /**
     * The STUN servers this house allows now: its list when it said
     * `"outside_lookups": true`, none when it said false, and null when it
     * said nothing (or gave an empty list), so call.media's list stands.
     */
    val stunServers: List<Pair<String, Int>>?
        get() = when (outsideLookups) {
            false -> emptyList()
            true -> stun.takeIf { it.isNotEmpty() }
            null -> null
        }

    companion object {
        fun of(o: JsonObject): ListenAnswer = ListenAnswer(
            calls = o.int("calls") ?: 0,
            audio = (o["audio"] as? JsonPrimitive)?.booleanOrNull == true,
            ringTimeoutSec = o.int("ring_timeout_sec") ?: 30,
            stun = AwayCallWire.stunList(o),
            outsideLookups = o.bool("outside_lookups"),
            rooms = listenRooms(o),
        )
    }
}

/** `call.media`'s RESP: the house's half. */
data class MediaAnswer(
    val pub: ByteArray,
    val tokenHalf: ByteArray,
    val pqHalf: ByteArray,
    val candidates: List<Candidate>,
    val stun: List<Pair<String, Int>>,
    val outsideLookups: Boolean,
    val goDelayMs: Long,
    val step: String,
) {
    override fun toString(): String = "MediaAnswer(${candidates.size} candidates, step $step)"

    companion object {
        /** Null when it doesn't fit (a key that isn't 32 bytes, an unknown step). */
        fun of(o: JsonObject): MediaAnswer? {
            val pub = CallProof.unb64url(o.str("pub"), 32) ?: return null
            val token = CallProof.unb64url(o.str("token_half"), 32) ?: return null
            val pq = CallProof.unb64url(o.str("pq_half"), 32) ?: return null
            val step = o.str("step")?.takeIf { it == "punch" || it == "dial" } ?: return null
            val cands = (o["candidates"] as? JsonArray).orEmpty().mapNotNull { c ->
                val co = c as? JsonObject ?: return@mapNotNull null
                Candidate(
                    co.int("family") ?: return@mapNotNull null,
                    co.str("kind") ?: return@mapNotNull null,
                    co.str("address") ?: return@mapNotNull null,
                    co.int("port")?.takeIf { it in 1..65535 } ?: return@mapNotNull null,
                )
            }.take(AwayCallWire.MAX_CANDIDATES)
            return MediaAnswer(
                pub, token, pq, cands, AwayCallWire.stunList(o),
                outsideLookups = o.bool("outside_lookups") == true,
                goDelayMs = ((o["go_delay_ms"] as? JsonPrimitive)?.longOrNull ?: 250L).coerceIn(0L, 10_000L),
                step = step,
            )
        }
    }
}

/** What the house says on an open `call.listen` or `call.media`. */
sealed interface AwayCallEvent {
    data class Rang(val ring: Ring) : AwayCallEvent
    data class Cancelled(val callId: String, val reason: String) : AwayCallEvent

    /** The listen is over (`replaced`: a newer listen of this phone took over). */
    data class ListenEnded(val reason: String?) : AwayCallEvent

    /** The direct link is up; "Future-proof" only when [futureProof]. */
    data class Connected(val futureProof: Boolean) : AwayCallEvent

    /** An ask-first room is being asked. */
    data class RoomRinging(val label: String) : AwayCallEvent

    /** The room is in the call. */
    data class Open(val label: String) : AwayCallEvent

    /** The call is over (the request's last event). */
    data class Ended(val reason: String) : AwayCallEvent

    companion object {
        fun of(o: JsonObject): AwayCallEvent? = when (o.str("type")) {
            "ring" -> RingLineMachine.ringOf(o)?.let(::Rang)
            "ring_cancel" -> o.str("call_id")?.let { Cancelled(it, o.str("reason") ?: "caller_ended") }
            "listen_ended" -> ListenEnded(o.str("reason"))
            "connected" -> Connected((o["future_proof"] as? JsonPrimitive)?.booleanOrNull == true)
            "room_ringing" -> RoomRinging(o.str("label").orEmpty())
            "open" -> Open(o.str("label").orEmpty())
            "ended" -> Ended(o.str("reason") ?: "ended")
            else -> null
        }
    }
}

/**
 * When away calling shows at all: `call.listen` answered `"audio": true`
 * AND the house's signed away status says `"calls": 1` AND this app can
 * carry the call's audio ([DirectCallMedia.available]). Anything less and
 * the app shows no away calling: no control that can't work.
 */
object AwayCallGate {
    fun shown(listen: ListenAnswer?, statusCalls: Int?, phoneCarriesAudio: Boolean): Boolean =
        phoneCarriesAudio && listen != null && listen.calls == 1 && listen.audio && statusCalls == 1
}

/**
 * The "Future-proof" label: only when the house said the key mixing
 * covered the call (`connected`'s `future_proof`); no label otherwise.
 */
fun futureProofLabel(event: AwayCallEvent.Connected?): String? = if (event?.futureProof == true) "Future-proof" else null

/** The words for calls from away. The house's `detail` is shown as it is
 *  written; these are only for an answer that carried none. */
object AwayCallText {
    fun forErr(code: String, detail: String): String = detail.trim().ifEmpty { REASONS[code] ?: "The call couldn't connect." }

    /** An `ended` event's reason, in plain words. */
    fun ended(reason: String): String = if (reason == "no_direct_path") NO_WAY_THROUGH
    // A call that was stopped by a mute, not one refused for it.
    else if (reason == "target_muted") CallsText.MUTED_ENDED
    else REASONS[reason] ?: when (reason) {
        "ended" -> "Call ended."
        "damaged" -> "The call's connection was damaged, so it ended."
        "declined" -> "The room said no."
        "no_answer" -> "Nobody answered."
        "target_busy" -> "That room is already in a call."
        else -> "The call ended."
    }

    /** The phone's own direct link didn't come up ([AwayCallWire.RESULT_REASONS]). */
    fun linkFailed(reason: String): String = when (reason) {
        "timeout" -> "The call couldn't connect in time."
        "udp_blocked" -> "This network blocks the call's direct connection."
        // The house had already taken the phone's addresses, and the direct
        // link heard nothing (the library says no_direct_path for that too):
        // not "no address", which only the house's own refusal may say.
        "no_direct_path" -> NO_WAY_THROUGH
        "link_lost", "cancelled" -> REASONS.getValue(reason)
        else -> COULDNT_CONNECT
    }

    const val COULDNT_CONNECT = "The call couldn't connect."
    const val NO_WAY_THROUGH = "Couldn't reach home from this network. Try again, or try Wi-Fi."
    const val CALL_ENDED = "Call ended."
    const val CONNECTING = "Connecting…"

    fun calling(room: String) = "Calling $room…"
    fun asking(room: String) = "Asking $room…"
    fun waitingFor(room: String) = "Waiting for $room…"

    /** The house's words (domovoi/calls_away.py REASONS). */
    val REASONS = mapOf(
        "calls_off" to "Calls are turned off in this house.",
        "calls_away_off" to "Calls from away are turned off in this house.",
        "room_offline" to "That room isn't connected right now.",
        "room_no_aec" to "That room can't take calls. It needs a microphone that cancels echo.",
        "room_busy" to "That room is already in a call.",
        "target_muted" to "That room's microphone is muted.",
        "kids_room" to "That's a kids' room. Only its parents or an admin can listen in, at home.",
        "not_allowed" to "This connection can't do that.",
        "no_direct_path" to "This network doesn't give the phone an address the house can reach.",
        "timeout" to "The call didn't connect in time. Try again, or try from another network.",
        "helper_down" to "This house can't carry calls from away right now.",
        "internet_off" to "This house's internet setting doesn't allow calls from away.",
        "already_answered" to "Another phone answered.",
        "not_ringing" to "That call isn't ringing any more.",
        "link_lost" to "The connection to your house was lost.",
        "rate" to "That's a lot of calls. Try again in a few minutes.",
        "busy" to "A call from away is already going on.",
        "not_a_member" to "Calls from away are for household members' own phones.",
        "unavailable" to "Your house is busy. Try again shortly.",
        "cancelled" to "The call was ended before it connected.",
    )
}

private fun JsonObject.str(key: String): String? = (this[key] as? JsonPrimitive)?.takeIf { it.isString }?.contentOrNull

/** A JSON boolean only: the string "true" is not one. */
private fun JsonObject.bool(key: String): Boolean? = (this[key] as? JsonPrimitive)?.takeIf { !it.isString }?.booleanOrNull

private fun JsonObject.int(key: String): Int? = (this[key] as? JsonPrimitive)?.takeIf { !it.isString }?.intOrNull
