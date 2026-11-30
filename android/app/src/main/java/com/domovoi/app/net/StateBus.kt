package com.domovoi.app.net

import com.domovoi.app.data.Prefs
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener

/** One pushed event. [server] is the server URL the socket was opened to,
 *  so a consumer can drop an event from a server the app has since left
 *  ("" where nobody set it). [payload] is the message's `data`, or, when
 *  the message has no `data`, the message itself ([eventPayload]); [frame]
 *  is always the whole message. The events whose fields sit at the top
 *  level (`{type, device_id, owner_person_id}`: the web's realtime hub
 *  spreads the payload into the message, web/backend/realtime.py) are read
 *  either way. */
/** What a state-socket message carries: its `data` when it has one (a
 *  channel's `{type, data}`), else the message itself, whose fields sit at
 *  the top level (`{type, device_id, owner_person_id}`). */
fun eventPayload(message: kotlinx.serialization.json.JsonObject): JsonElement =
    message["data"] ?: message

data class WsEvent(
    val type: String,
    val payload: JsonElement?,
    val server: String = "",
    val frame: kotlinx.serialization.json.JsonObject? = null,
)

/**
 * Android analog of the web stateBus (web/static/data.js): one WebSocket to
 * /ws/state, subscribe-all on open ({"subscribe": []}), exponential-backoff
 * reconnect (1s -> x1.6 -> 15s cap, reset on open). Consumers filter by
 * event type client-side, exactly like the web hooks.
 */
class StateBus(private val api: ApiClient, private val prefs: Prefs) {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    private val _events = MutableSharedFlow<WsEvent>(extraBufferCapacity = 256)
    val events: SharedFlow<WsEvent> = _events

    private val _connected = MutableStateFlow(false)
    val connected: StateFlow<Boolean> = _connected

    @Volatile
    private var ws: WebSocket? = null

    /** Bumped for each socket opened, and on stop: a callback from any but
     *  the latest is ignored. */
    @Volatile
    private var socketGen = 0
    private var reconnectJob: Job? = null
    private var delayMs = 1000L
    private var started = false
    private var currentBase = ""

    @Synchronized
    fun start() {
        if (started) return
        started = true
        currentBase = prefs.serverUrl.value
        connect()
        // Reconnect from scratch when the user changes the server URL.
        scope.launch {
            prefs.serverUrl.collect { url ->
                if (started && url != currentBase) {
                    currentBase = url
                    restart()
                }
            }
        }
    }

    /** Closes the socket and stops reconnecting (room mode: the household
     *  side is off while the phone is a room). [start] opens it again. */
    @Synchronized
    fun stop() {
        started = false
        reconnectJob?.cancel()
        socketGen++
        ws?.cancel()
        ws = null
        _connected.value = false
    }

    /** Who the phone is changed (net/PersonScope.kt): the socket opened as
     *  the old identity is closed and a new one opened, so no event meant
     *  for the previous person arrives on it. Nothing while stopped. */
    @Synchronized
    fun identityChanged() {
        if (started) restart()
    }

    @Synchronized
    private fun restart() {
        socketGen++
        ws?.cancel()
        ws = null
        reconnectJob?.cancel()
        delayMs = 1000L
        connect()
    }

    private fun wsUrl(): String? {
        val base = prefs.serverUrl.value
        if (base.isBlank()) return null
        return base.replaceFirst("http://", "ws://").replaceFirst("https://", "wss://") + "/ws/state"
    }

    @Synchronized
    private fun connect() {
        val base = prefs.serverUrl.value
        // The identity this socket is opened as: what it hears after a
        // change is the old identity's, and is dropped.
        val asIdentity = prefs.personScope.ticket()
        val url = wsUrl() ?: run { scheduleReconnect(); return }
        // One socket at a time: the one being replaced is cancelled first,
        // and every callback below from any socket but the current one is
        // ignored (a late frame from the old identity's socket included).
        ws?.cancel()
        // Which socket this is: compared, not the WebSocket itself, since a
        // callback may come before newWebSocket's answer is stored in [ws].
        val gen = ++socketGen
        // The household device token rides on the upgrade request, like it
        // does on every other call (ApiClient.wsRequest).
        ws = api.http.newWebSocket(api.wsRequest(url), object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                if (gen != socketGen) return
                delayMs = 1000L
                _connected.value = true
                webSocket.send("""{"subscribe": []}""")
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                if (gen != socketGen) return
                if (!prefs.personScope.isCurrent(asIdentity)) return
                runCatching {
                    val obj = DomovoiJson.parseToJsonElement(text).jsonObject
                    val type = obj["type"]?.jsonPrimitive?.content ?: return
                    _events.tryEmit(WsEvent(type, eventPayload(obj), base, obj))
                }
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                if (gen != socketGen) return
                dropped()
            }
            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                if (gen != socketGen) return
                // A refused upgrade is the only way this socket hears "pair
                // first": there is no body to read, just the status.
                response?.let { api.notePossiblePairingRefusal(it.code, it.message) }
                dropped()
            }
        })
    }

    private fun dropped() {
        _connected.value = false
        scheduleReconnect()
    }

    private fun scheduleReconnect() {
        if (!started) return
        reconnectJob?.cancel()
        reconnectJob = scope.launch {
            delay(delayMs)
            delayMs = (delayMs * 1.6).toLong().coerceAtMost(15_000L)
            connect()
        }
    }
}
