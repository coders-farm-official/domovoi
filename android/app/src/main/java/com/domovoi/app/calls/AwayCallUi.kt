package com.domovoi.app.calls

import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.put

/** A room a phone away can call: its id and the name people know it by. */
data class CallRoom(val id: String, val name: String) {
    companion object {
        /**
         * The rooms from the house's `GET /api/satellites` rows ([sats]) that
         * can take a call (`full_duplex`: a microphone that cancels echo, as
         * `call.start` asks), named from `GET /api/rooms` ([rooms]) where it
         * has a name. Each once, in the house's order.
         */
        fun fromHouse(sats: JsonElement, rooms: JsonElement?): List<CallRoom> {
            val roomList = ((rooms as? JsonObject)?.get("rooms") as? JsonArray).orEmpty().mapNotNull { it as? JsonObject }
            fun nameOf(id: String): String {
                val r = roomList.firstOrNull { it.str("room_id") == id }
                    ?: roomList.firstOrNull { room ->
                        (room["satellites"] as? JsonArray).orEmpty().any { (it as? JsonObject)?.str("satellite_id") == id }
                    }
                return r?.str("name")?.takeIf { it.isNotBlank() } ?: id
            }
            val seen = HashSet<String>()
            return (sats as? JsonArray).orEmpty().mapNotNull { row ->
                val o = row as? JsonObject ?: return@mapNotNull null
                val id = o.str("room_id")?.takeIf { it.isNotBlank() } ?: return@mapNotNull null
                val duplex = (o["full_duplex"] as? JsonPrimitive)?.booleanOrNull == true
                if (!duplex || !seen.add(id)) return@mapNotNull null
                CallRoom(id, nameOf(id))
            }
        }

        fun encode(rooms: List<CallRoom>): String = buildJsonArray {
            rooms.forEach { r -> add(buildJsonObject { put("id", r.id); put("name", r.name) }) }
        }.toString()

        fun decode(text: String?): List<CallRoom> {
            if (text.isNullOrBlank()) return emptyList()
            val arr = runCatching { kotlinx.serialization.json.Json.parseToJsonElement(text) }.getOrNull() as? JsonArray ?: return emptyList()
            return arr.mapNotNull { e ->
                val o = e as? JsonObject ?: return@mapNotNull null
                CallRoom(o.str("id") ?: return@mapNotNull null, o.str("name") ?: return@mapNotNull null)
            }
        }
    }
}

/**
 * What the call screen shows for a call from away: the room, one line,
 * the "Future-proof" label only when the house's `connected` said so, and
 * which controls (Mute, Speaker and Hang up while the call is on; Close
 * once it is over).
 */
data class AwayCallView(
    val title: String,
    val line: String?,
    val label: String?,
    val inCall: Boolean,
    val muteLabel: String,
    val speakerLabel: String,
) {
    companion object {
        fun of(state: AwayCallState, muted: Boolean, speaker: Boolean): AwayCallView? {
            val mute = if (muted) "Unmute" else "Mute"
            val spk = if (speaker) "Speaker off" else "Speaker"
            return when (state) {
                AwayCallState.Idle -> null
                is AwayCallState.Connecting -> AwayCallView(state.room, state.line, null, true, mute, spk)
                is AwayCallState.Live -> AwayCallView(
                    title = state.room,
                    line = state.line ?: if (muted) "In a call. You're muted." else "In a call.",
                    label = futureProofLabel(AwayCallEvent.Connected(state.futureProof)),
                    inCall = true,
                    muteLabel = mute,
                    speakerLabel = spk,
                )
                is AwayCallState.Ended -> AwayCallView(state.line, null, null, false, mute, spk)
            }
        }
    }
}

/** Whether the away Call buttons show: the phone has a working internet
 *  connection to call over ([internet]), away calling can work here (the
 *  house says so, its listen answered with audio, the app carries it), and
 *  there is a room to call. The house's own state is never a reason to hide
 *  them beyond that; a tap says why (CallWhy). */
fun awayCallButtonsShown(ready: Boolean, rooms: List<CallRoom>, internet: Boolean = true): Boolean =
    internet && ready && rooms.isNotEmpty()

/** Said where the Call card was when the phone has no internet. */
const val CALLS_NEED_INTERNET = "Calls need an internet connection."

/** Whether the away Call card shows [CALLS_NEED_INTERNET] instead of its
 *  buttons: this phone has no internet, and there are rooms it would call. */
fun awayCallsNeedInternetLine(internet: Boolean, rooms: List<CallRoom>): Boolean =
    !internet && rooms.isNotEmpty()

/** Whether a network has working internet: the system's validated check
 *  (`NET_CAPABILITY_VALIDATED`) on a network that claims internet. */
fun internetWorks(hasInternet: Boolean, validated: Boolean): Boolean = hasInternet && validated

private fun JsonObject.str(key: String): String? = (this[key] as? JsonPrimitive)?.takeIf { it.isString }?.contentOrNull

/** Whether the phone has internet, from the default network's callbacks.
 *  [onLost] for a network that is no longer the default (the phone moved to
 *  another one, whose capabilities have already arrived) changes nothing. */
class InternetTracker(initial: Boolean = true) {
    var works: Boolean = initial
        private set
    private var current: Any? = null

    fun onCapabilities(network: Any, works: Boolean) {
        current = network
        this.works = works
    }

    fun onLost(network: Any) {
        if (network != current) return
        current = null
        works = false
    }
}
