package com.domovoi.app.ui.screens.home

import com.domovoi.app.net.ApiClient
import com.domovoi.app.net.ApiException
import com.domovoi.app.net.DomovoiJson
import com.domovoi.app.net.decode
import com.domovoi.app.net.failureText
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import java.net.URLEncoder
import java.time.ZoneId

/**
 * Home's calls — the same web-backend endpoints web/static/home.jsx uses,
 * through the app's one [ApiClient] (which carries X-Device-Token). Reads
 * are the open ones; the presses (pause, cancel, announce) are device tier,
 * and a refusal there sends the phone to the pairing screen like any other.
 * Plain functions over the client so the JVM tests can drive them against
 * MockWebServer.
 */
internal object HomeApi {

    suspend fun config(api: ApiClient): HomeConfig = api.get("/api/config").decode()

    suspend fun health(api: ApiClient): HomeHealth = api.get("/api/health").decode()

    suspend fun rooms(api: ApiClient): List<HomeRoom> = api.get("/api/satellites").decode()

    suspend fun timers(api: ApiClient): HomeTimerList = api.get("/api/timers").decode()

    suspend fun plugins(api: ApiClient): HomePlugins = api.get("/api/plugins").decode()

    suspend fun acquisitions(api: ApiClient): HomeAcquisitions =
        api.get("/api/acquisitions?status=pending&limit=100").decode()

    suspend fun calendar(api: ApiClient, dayStartMs: Long, zone: ZoneId): List<HomeEvent> =
        api.get(calendarPath(dayStartMs, zone)).decode()

    /** "Is my house OK?" (1.6.0): a device read; an older server's 404 is no card. */
    suspend fun houseCheck(api: ApiClient): HouseCheck = api.get("/api/house-check").decode()


    /** pause / resume / stop one room — the Music page's transport. */
    suspend fun roomAction(api: ApiClient, room: String, verb: String) {
        api.post("/api/music/$verb/${enc(room)}")
    }

    /** DELETE /api/timers/{id}, which also reaches a timer set with no room. */
    suspend fun cancelTimer(api: ApiClient, t: HomeTimer, shared: Boolean): CancelOutcome = try {
        api.delete("/api/timers/${t.id}")
        CancelOutcome.Cancelled("cancelled ${timerNoun(t, shared)}")
    } catch (e: CancellationException) {
        throw e
    } catch (e: ApiException) {
        // It fired (or somebody else cancelled it) between the read and the tap.
        if (e.status == 404) CancelOutcome.Gone("that one already finished")
        else CancelOutcome.Failed(failureText("cancel", e))
    } catch (e: Exception) {
        CancelOutcome.Failed(failureText("cancel", e))
    }

    /** Stop every room in [rooms] at once; each succeeds or fails on its own. */
    suspend fun stopRooms(api: ApiClient, rooms: List<String>): StopOutcome = coroutineScope {
        val results = rooms.map { room ->
            async {
                try {
                    roomAction(api, room, "stop")
                    room to null
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    room to e
                }
            }
        }.awaitAll()
        StopOutcome(
            stopped = results.filter { it.second == null }.map { it.first },
            failed = results.mapNotNull { (room, e) -> e?.let { room to it } },
        )
    }

    /** Say something in every room; the answer lists the rooms that took it,
     *  and those that will hear it after their call. */
    suspend fun announceAll(api: ApiClient, message: String, onlyTo: String? = null): HomeAnnounceResult =
        api.post("/api/satellites/announce-all", buildJsonObject { put("message", message) }, onlyTo = onlyTo)
            .decode<HomeAnnounceResult>()

    private fun enc(s: String): String = URLEncoder.encode(s, "UTF-8").replace("+", "%20")
}

/** How a cancel went, with the toast that says so. */
internal sealed interface CancelOutcome {
    val toast: String
    data class Cancelled(override val toast: String) : CancelOutcome
    data class Gone(override val toast: String) : CancelOutcome
    data class Failed(override val toast: String) : CancelOutcome
}

internal data class StopOutcome(
    val stopped: List<String>,
    val failed: List<Pair<String, Throwable>>,
)

/** "stopped 3 rooms", "stopped 2 of 3 rooms · stop failed: …", or just the failure. */
internal fun stopAllToast(total: Int, outcome: StopOutcome): String {
    if (outcome.failed.isEmpty()) return "stopped ${plural(total, "room")}"
    val said = failureText("stop", outcome.failed.first().second)
    return if (outcome.failed.size < total) {
        "stopped ${total - outcome.failed.size} of $total rooms · $said"
    } else {
        said
    }
}

/** After a room's name: its speaker is on a call, and the server holds the
 *  line until the call ends (at most 30 minutes; `after_call`). */
internal const val ANNOUNCE_ROOM_ON_CALL =
    "is on a call. It will be said there when the call ends, within 30 minutes"

/** Before the rooms' names: every room that took it is on a call. */
internal const val ANNOUNCE_ALL_ON_CALL = "on a call in"

/** After those names. */
internal const val ANNOUNCE_ALL_ON_CALL_END =
    "It will be said there when the call ends, within 30 minutes"

/** After a broadcast's own toast, before the names of the rooms held. */
internal const val ANNOUNCE_SOME_ON_CALL = "It will be said in"

/** After those names. */
internal const val ANNOUNCE_SOME_ON_CALL_END = "when the call ends, within 30 minutes"

/**
 * An honest announce toast: a 200 can still mean dead connections under the
 * server's active-sessions map, so it reads the rooms that took it. A room in
 * [afterCall] is also in [delivered] but hears it when its call ends: it is
 * named as such, and is neither "heard now" nor missing. An older server
 * sends no [afterCall].
 */
internal fun announceToast(delivered: List<String>, onlineCount: Int, afterCall: List<String> = emptyList()): String {
    val later = afterCall.distinct().filter { it in delivered }
    val now = delivered.filterNot { it in later }
    val rooms = later.joinToString(", ")
    if (later.isNotEmpty() && now.isEmpty()) return "$ANNOUNCE_ALL_ON_CALL $rooms. $ANNOUNCE_ALL_ON_CALL_END"
    val online = onlineCount - later.size
    val said = when {
        now.isEmpty() -> "broadcast queued but no rooms accepted it (dead connections?)"
        now.size < online -> "broadcast partial — ${now.size}/$online reached (${now.joinToString(", ")})"
        else -> "broadcasted to ${plural(now.size, "room")}"
    }
    return if (later.isEmpty()) said else "$said. $ANNOUNCE_SOME_ON_CALL $rooms $ANNOUNCE_SOME_ON_CALL_END"
}

/** One room's announce toast. */
internal fun announceRoomToast(room: String, delivered: List<String>, afterCall: List<String>): String = when {
    room in afterCall -> "$room $ANNOUNCE_ROOM_ON_CALL"
    room in delivered -> "announced to $room"
    else -> "$room accepted the request but didn't play — connection may be dead"
}

/** A `satellites.wifi.changed` payload: room → its new Wi-Fi report.
 *  Null when it isn't one (the push is advisory; a bad one changes nothing). */
internal fun decodeWifiPush(payload: JsonElement?): Map<String, HomeWifi>? {
    val obj = payload as? JsonObject ?: return null
    return obj.mapNotNull { (room, v) ->
        (v as? JsonObject)
            ?.let { runCatching { DomovoiJson.decodeFromJsonElement(HomeWifi.serializer(), it) }.getOrNull() }
            ?.let { room to it }
    }.toMap()
}
