package com.domovoi.app.calls

import com.domovoi.app.net.ApiClient
import com.domovoi.app.net.ApiException
import com.domovoi.app.net.DomovoiJson
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.put

/** One of the person's phones ("Phones that ring for you"). */
data class CallPhone(val deviceId: String, val name: String?, val canRing: Boolean, val whyNot: String?)

/** `GET /api/calls/me`: the person's own ringing choices. */
data class CallsMe(
    val name: String?,
    val roomsCanRing: Boolean,
    val doNotRing: Boolean,
    val doNotRingUntil: String?,
    val doNotRingUntilTurnedOff: Boolean,
    val ringingOffByAdmin: Boolean,
    val canBeRung: Boolean,
    val phones: List<CallPhone>,
    val thisDevice: String?,
) {
    /** The selected "Don't ring me" choice: `off`, `until_off`, or `now`
     *  (on, for an hour or until morning: shown with its end). */
    val dndChoice: String get() = when {
        !doNotRing -> "off"
        doNotRingUntilTurnedOff -> "until_off"
        else -> "now"
    }

    /** One line saying whether rooms can ring this person now. */
    fun status(): String = when {
        ringingOffByAdmin -> "An admin has turned ringing off for you."
        !roomsCanRing -> "You've turned \"Rooms can ring me\" off."
        doNotRing && doNotRingUntilTurnedOff -> "You've asked not to be rung, until you turn it back on."
        doNotRing -> "You've asked not to be rung for a while."
        else -> "A room can ring your phones: \"Domovoi, call ${name ?: "me"}\"."
    }

    companion object {
        fun of(o: JsonObject): CallsMe = CallsMe(
            name = o.str("name"),
            roomsCanRing = o.bool("rooms_can_ring") ?: true,
            doNotRing = o.bool("do_not_ring") ?: false,
            doNotRingUntil = o.str("do_not_ring_until"),
            doNotRingUntilTurnedOff = o.bool("do_not_ring_until_turned_off") ?: false,
            ringingOffByAdmin = o.bool("ringing_off_by_admin") ?: false,
            canBeRung = o.bool("can_be_rung") ?: false,
            phones = (o["phones"] as? JsonArray).orEmpty().mapNotNull { p ->
                val obj = p as? JsonObject ?: return@mapNotNull null
                CallPhone(
                    deviceId = obj.str("device_id") ?: return@mapNotNull null,
                    name = obj.str("name"),
                    canRing = obj.bool("can_ring") ?: false,
                    whyNot = obj.str("why_not"),
                )
            },
            thisDevice = o.str("this_device"),
        )
    }
}

/** What `POST /api/calls/ring-key` said. */
sealed interface RingKeyAnswer {
    data class Registered(val deviceId: String?, val fingerprint: String?) : RingKeyAnswer

    /** Refused with the house's [code] (`lan_only`, `guest`, `bad_key`, …). */
    data class Refused(val code: String, val line: String) : RingKeyAnswer
}

/** The web routes of calls (docs/API_REFERENCE.md §3.13d "Routes"). Every
 *  one carries the device key (net/DeviceKey.kt `/api/calls`). */
class CallsApi(private val api: ApiClient) {
    private val headers = mapOf("X-Requested-With" to "DomovoiApp")

    suspend fun registerRingKey(server: String, pub: String): RingKeyAnswer = try {
        val o = api.post("/api/calls/ring-key", buildJsonObject { put("pub", pub) }, headers = headers, onlyTo = server)
            as? JsonObject ?: JsonObject(emptyMap())
        RingKeyAnswer.Registered(o.str("device_id"), o.str("fingerprint"))
    } catch (e: ApiException) {
        val code = refusalCode(e) ?: throw e
        RingKeyAnswer.Refused(code, ringKeyRefusal(code))
    }

    suspend fun dropRingKey(server: String) {
        api.delete("/api/calls/ring-key", headers = headers, onlyTo = server)
    }

    suspend fun me(server: String): CallsMe = CallsMe.of(api.get("/api/calls/me", onlyTo = server) as JsonObject)

    suspend fun saveMe(server: String, roomsCanRing: Boolean? = null, doNotRing: String? = null): CallsMe {
        val body = buildJsonObject {
            roomsCanRing?.let { put("rooms_can_ring", it) }
            doNotRing?.let { put("do_not_ring", it) }
        }
        return CallsMe.of(api.put("/api/calls/me", body, headers = headers, onlyTo = server) as JsonObject)
    }

    companion object {
        /** The `code` of a refusal's JSON body, or null. */
        fun refusalCode(e: ApiException): String? =
            runCatching { (DomovoiJson.parseToJsonElement(e.body) as? JsonObject)?.str("code") }.getOrNull()

        fun ringKeyRefusal(code: String): String = when (code) {
            "lan_only" -> CallsText.LAN_ONLY
            "guest" -> CallsText.GUEST
            "device_key_required" -> CallsText.DEVICE_KEY
            "not_claimed" -> CallsText.NOT_CLAIMED
            "bad_key" -> CallsText.BAD_KEY
            else -> CallsText.RING_KEY_REFUSED
        }
    }
}

private fun JsonObject.str(key: String): String? = (this[key] as? JsonPrimitive)?.takeIf { it.isString }?.contentOrNull

private fun JsonObject.bool(key: String): Boolean? = (this[key] as? JsonPrimitive)?.booleanOrNull
