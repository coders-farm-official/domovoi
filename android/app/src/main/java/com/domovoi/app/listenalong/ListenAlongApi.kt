package com.domovoi.app.listenalong

import com.domovoi.app.net.ApiClient
import com.domovoi.app.net.ApiException
import com.domovoi.app.net.DomovoiJson
import com.domovoi.app.net.houseDetail
import com.domovoi.app.net.houseErrorCode
import com.domovoi.app.roommode.RoomProtocol
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull

/*
 * Listen along (1.5.0, design-notes LISTEN-ALONG.md; core-0082/0083/0095/0096):
 * a paired phone at home joins the music playing in a room and plays the
 * room's live stream itself. The house's three routes, through the web's
 * proxy: POST /api/music/listen/{join,leave,heartbeat}, household token
 * (device tier). Refusals carry `detail: {code, message}`; the phone decides
 * by `code` and shows `message` as is.
 */

/** A phone listening along, as the house lists it ("Sam's phone"). */
@Serializable
data class ListenerRow(
    @SerialName("device_id") val deviceId: String = "",
    val name: String? = null,
)

/**
 * The answer to a join, and to a heartbeat while still listening
 * (`listening: true`). A heartbeat that ends it has `listening: false`,
 * [reason] and [message] and nothing else.
 */
@Serializable
data class ListenAnswer(
    @SerialName("room_id") val roomId: String? = null,
    @SerialName("host_room") val hostRoom: String? = null,
    @SerialName("stream_url") val streamUrl: String? = null,
    val state: String? = null,
    val group: JsonElement? = null,
    val listeners: List<ListenerRow> = emptyList(),
    @SerialName("heartbeat_sec") val heartbeatSec: Int = ListenAlongApi.DEFAULT_HEARTBEAT_SEC,
    val listening: Boolean? = null,
    val reason: String? = null,
    val message: String? = null,
)

/**
 * The house said no ([code], from `detail.code`: `no_such_room`,
 * `nothing_playing`, `no_player`, `too_many_listeners`, `no_device`,
 * `bad_device`, `not_listening`; null for a 401/429 or anything uncoded),
 * with its sentence as the message, or a plain line when it gave none.
 * [status] is the HTTP status (0: no answer at all).
 */
class ListenRefused(val code: String?, message: String, val status: Int = 0) : Exception(message) {
    /** The household token isn't accepted (rotated, or never had). */
    val tokenRefused: Boolean get() = status == 401
}

/** The three routes and the room controls the bar uses. */
interface ListenAlongApi {
    suspend fun join(roomId: String, deviceId: String): ListenAnswer

    /** A join inside a listening session ([stay]: a move to another room,
     *  or the silent re-join): it goes to the house the session is pinned
     *  to, never to wherever the app moved meanwhile (R7F-ANDROID-REST-1). */
    suspend fun join(roomId: String, deviceId: String, stay: Boolean): ListenAnswer = join(roomId, deviceId)
    suspend fun heartbeat(deviceId: String): ListenAnswer
    /** Leave; a `not_listening` answer counts as done. */
    suspend fun leave(deviceId: String)
    /** A room control on the host room (`pause`, `resume`, `skip`,
     *  `previous`): the whole shared queue hears it. */
    suspend fun control(action: String, hostRoom: String)
    /** The host room's now-playing row (title, artist, elapsed), for the
     *  bar; null when it can't be read. */
    suspend fun nowPlaying(hostRoom: String): ListenNowPlaying?

    /** The house the listening is pinned to (its address, as the app
     *  reached it for the join); null before a join. A stream plays only
     *  from this host ([isHouseStream]). */
    val pinned: String?

    companion object {
        const val DEFAULT_HEARTBEAT_SEC = 15
        const val JOIN = "/api/music/listen/join"
        const val LEAVE = "/api/music/listen/leave"
        const val HEARTBEAT = "/api/music/listen/heartbeat"

        /** The codes (LISTEN-ALONG.md §2, §9). */
        const val NO_SUCH_ROOM = "no_such_room"
        const val NOTHING_PLAYING = "nothing_playing"
        const val NO_PLAYER = "no_player"
        const val TOO_MANY = "too_many_listeners"
        const val NO_DEVICE = "no_device"
        const val BAD_DEVICE = "bad_device"
        const val NOT_LISTENING = "not_listening"

        /** Heartbeat reasons. */
        const val REASON_STOPPED = "stopped"
        const val REASON_ENDED = "ended"
        const val REASON_NOT_LISTENING = "not_listening"
    }
}

/** What the bar shows of the host room's music. */
data class ListenNowPlaying(
    val state: String?,
    val title: String?,
    val artist: String?,
    val elapsedSec: Double?,
    val durationSec: Double?,
    val listeners: List<ListenerRow> = emptyList(),
    /** The library song playing; null for a stream or a file outside it. */
    val trackId: Long? = null,
)

/**
 * Whether [url] is a stream this phone may play for the house at [house]
 * (R7-APP-2): http or https, no whitespace or control characters (room
 * mode's own rule, [RoomProtocol.isStreamUrl]), and the same host as the
 * house (its port may differ: a room's stream is its music player's). The
 * house hands each phone its stream on the address the phone dialed, so a
 * stream anywhere else (another host, the internet, a file on the phone)
 * is never the house's, and a hostile answer can't make the phone fetch it.
 */
fun isHouseStream(url: String?, house: String?): Boolean {
    if (url == null || !RoomProtocol.isStreamUrl(url)) return false
    val host = url.toHttpUrlOrNull()?.host ?: return false
    val houseHost = house?.toHttpUrlOrNull()?.host ?: return false
    return host == houseHost
}

/**
 * Where a join goes (R7F-ANDROID-REST-1): a first join to the app's server
 * now ([base]); one inside a session ([stay]) to the pinned house only,
 * and not at all when the app's server is no longer that house
 * ([com.domovoi.app.net.ServerChangedException]).
 */
internal fun listenJoinTarget(stay: Boolean, pinned: String?, base: String): String {
    if (!stay || pinned == null) return base
    val norm = com.domovoi.app.data.ServerCredentials::normalize
    if (norm(pinned) != norm(base)) throw com.domovoi.app.net.ServerChangedException()
    return pinned
}

/** The plain line for a join the house refused without a sentence. */
internal fun joinFailedText(room: String): String = "Couldn't listen along in $room."

/**
 * The house's routes over [api]. A join goes to the server the app talks to
 * now and pins it; every later call goes only there ([ApiClient.raw]
 * `onlyTo`): what this phone listens to belongs to that house, and after a
 * move to another server nothing of it is sent to the new one.
 */
class HttpListenAlongApi(private val api: ApiClient) : ListenAlongApi {
    /** The server the listening began on. */
    @Volatile override var pinned: String? = null
        private set

    private fun server(): String? = pinned

    private fun body(deviceId: String, roomId: String? = null): JsonObject = buildJsonObject {
        roomId?.let { put("room_id", it) }
        put("device_id", deviceId)
    }

    override suspend fun join(roomId: String, deviceId: String): ListenAnswer = join(roomId, deviceId, stay = false)

    override suspend fun join(roomId: String, deviceId: String, stay: Boolean): ListenAnswer = refusing(joinFailedText(roomId)) {
        // A first join pins the house the app talks to now; a move to
        // another room, or the silent re-join, stays on the pinned house
        // and is refused if the app has moved to another meanwhile.
        val to = listenJoinTarget(stay, pinned, api.baseUrl)
        api.post(ListenAlongApi.JOIN, body(deviceId, roomId), onlyTo = to).decodeAnswer().also { pinned = to }
    }

    override suspend fun heartbeat(deviceId: String): ListenAnswer = refusing("Couldn't reach the house.") {
        api.post(ListenAlongApi.HEARTBEAT, body(deviceId), onlyTo = server()).decodeAnswer()
    }

    override suspend fun leave(deviceId: String) {
        try {
            refusing("Couldn't leave.") { api.post(ListenAlongApi.LEAVE, body(deviceId), onlyTo = server()) }
        } catch (e: ListenRefused) {
            if (e.code != ListenAlongApi.NOT_LISTENING) throw e
        }
    }

    override suspend fun control(action: String, hostRoom: String) {
        refusing("That didn't reach $hostRoom. Try again.") {
            api.post(com.domovoi.app.player.roomActionPath(action, hostRoom), onlyTo = server())
        }
    }

    override suspend fun nowPlaying(hostRoom: String): ListenNowPlaying? = runCatching {
        val rows = api.get("/api/music/now-playing", onlyTo = server())
        DomovoiJson.decodeFromJsonElement(kotlinx.serialization.builtins.ListSerializer(NowPlayingRow.serializer()), rows)
            .firstOrNull { it.roomId == hostRoom }
            ?.let { ListenNowPlaying(it.state, it.song?.title, it.song?.artist, it.elapsedSec, it.song?.durationSec, it.listeners, it.trackId) }
    }.getOrNull()

    private fun JsonElement.decodeAnswer(): ListenAnswer = DomovoiJson.decodeFromJsonElement(ListenAnswer.serializer(), this)

    /** [block], with the house's refusal as a [ListenRefused] (its code
     *  and sentence; [fallback] when it said nothing). A failure with no
     *  answer at all is passed on as it is (an IOException). */
    private suspend fun <T> refusing(fallback: String, block: suspend () -> T): T = try {
        block()
    } catch (e: ApiException) {
        throw ListenRefused(houseErrorCode(e), houseDetail(e) ?: fallback, e.status)
    }

    @Serializable
    private data class NowPlayingRow(
        @SerialName("room_id") val roomId: String = "",
        val state: String? = null,
        val song: Song? = null,
        @SerialName("track_id") val trackId: Long? = null,
        @SerialName("elapsed_sec") val elapsedSec: Double? = null,
        val listeners: List<ListenerRow> = emptyList(),
    )

    @Serializable
    private data class Song(
        val title: String? = null,
        val artist: String? = null,
        @SerialName("duration_sec") val durationSec: Double? = null,
    )
}
