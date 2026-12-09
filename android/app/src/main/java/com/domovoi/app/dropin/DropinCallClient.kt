package com.domovoi.app.dropin

import android.content.Context
import com.domovoi.app.audio.MicArbiter
import com.domovoi.app.audio.MicOwnership
import com.domovoi.app.data.Prefs
import com.domovoi.app.net.ApiClient
import com.domovoi.app.net.DomovoiJson
import com.domovoi.app.ui.screens.music.encComponent
import com.domovoi.app.ui.screens.music.pathSegment
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.contentOrNull
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString
import okio.ByteString.Companion.toByteString
import java.net.URI

/**
 * Phone side of a drop-in call — the counterpart of
 * domovoi/phone_dropin.py. One WebSocket to
 * ws://<domovoi>/v1/dropin/{room}: we stream 16 kHz mono PCM16 mic
 * frames up (voice-communication source = hardware AEC, which is what lets
 * the phone claim full-duplex), and play the room's relayed audio + chimes
 * straight into an AudioTrack.
 */
class DropinCallClient(
    private val context: Context,
    private val api: ApiClient,
    private val prefs: Prefs,
) {
    sealed class CallState {
        data object Idle : CallState()
        data object Connecting : CallState()
        data class Live(val peerRoom: String) : CallState()
        data class Ended(val reason: String) : CallState()
        data class Failed(val message: String) : CallState()
    }

    private val _state = MutableStateFlow<CallState>(CallState.Idle)
    val state: StateFlow<CallState> = _state

    private val audio = CallAudio(context)
    val muted: StateFlow<Boolean> = audio.muted

    private var ws: WebSocket? = null
    @Volatile private var micLease: MicOwnership.Lease? = null

    /** Resolve the core drop-in WS URL via the web backend's discovery
     * endpoint, then open the call. Must hold RECORD_AUDIO permission.
     * [roomName]: the room's name for the words of a refusal (never its id
     * when a name is known). */
    suspend fun start(roomId: String, roomName: String? = null) {
        if (_state.value is CallState.Connecting || _state.value is CallState.Live) return
        // One owner at a time (audio/MicArbiter.kt): no call while room
        // mode or the chat mic has the microphone.
        val lease = MicArbiter.tryAcquire(MicOwnership.Owner.DROP_IN)
        if (lease == null) {
            _state.value = CallState.Failed(MicArbiter.refusal(MicOwnership.Owner.DROP_IN) ?: "the microphone is in use")
            return
        }
        micLease = lease
        _state.value = CallState.Connecting
        audio.setMuted(false)

        val url = runCatching { resolveWsUrl(roomId) }.getOrElse {
            micLease?.close()
            micLease = null
            _state.value = CallState.Failed(it.message ?: "couldn't reach the server")
            return
        }

        audio.startPlayback()
        // Carries this phone's household device token, like every other call.
        ws = api.http.newWebSocket(
            api.wsRequest(url),
            object : WebSocketListener() {
                override fun onOpen(webSocket: WebSocket, response: Response) {
                    audio.startMic("dropin-mic") { buf, n -> ws?.send(buf.toByteString(0, n)) }
                }

                override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
                    audio.play(bytes.toByteArray())
                }

                override fun onMessage(webSocket: WebSocket, text: String) {
                    val obj = runCatching { DomovoiJson.parseToJsonElement(text).jsonObject }
                        .getOrNull() ?: return
                    when (obj["type"]?.jsonPrimitive?.contentOrNull) {
                        "dropin_start" -> {
                            val peer = obj["peer_room"]?.jsonPrimitive?.contentOrNull ?: roomId
                            _state.value = CallState.Live(peer)
                        }
                        "dropin_end" -> {
                            val reason = obj["reason"]?.jsonPrimitive?.contentOrNull ?: "ended"
                            teardown()
                            _state.value = CallState.Ended(reason)
                        }
                        "error" -> {
                            val code = obj["code"]?.jsonPrimitive?.contentOrNull ?: "refused"
                            teardown()
                            _state.value = CallState.Failed(dropinRefusalWords(code, roomName ?: roomId.replace('_', ' ')))
                        }
                    }
                }

                override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                    response?.let { api.notePossiblePairingRefusal(it.code, it.message) }
                    if (_state.value is CallState.Connecting || _state.value is CallState.Live) {
                        teardown()
                        _state.value = CallState.Failed(t.message ?: "connection lost")
                    }
                }

                override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                    if (_state.value is CallState.Live) {
                        teardown()
                        _state.value = CallState.Ended("closed")
                    }
                }
            },
        )
    }

    private suspend fun resolveWsUrl(roomId: String): String {
        // Read once, and the call pinned to it: the answer is that server's,
        // and the socket goes to that server's host (onlyTo; a switch
        // meanwhile sends nothing).
        val server = prefs.serverUrl.value
        val info = api.get("/api/satellites/${pathSegment(roomId)}/dropin/phone-info", onlyTo = server).jsonObject
        return dropinSocketUrl(server, info, roomId, prefs.deviceId)
            ?: throw java.io.IOException(DROPIN_NO_ADDRESS)
    }

    fun setMuted(v: Boolean) {
        audio.setMuted(v)
    }

    fun hangUp() {
        runCatching { ws?.send("""{"type":"dropin_end"}""") }
        teardown()
        if (_state.value !is CallState.Failed) _state.value = CallState.Ended("ended")
    }

    fun reset() {
        teardown()
        _state.value = CallState.Idle
    }

    private fun teardown() {
        micLease?.close()
        micLease = null
        audio.stop()
        runCatching { ws?.close(1000, "bye") }
        ws = null
    }
}

/**
 * A drop-in's refusal [code] in words. [roomName]: the room called, as the
 * person knows it. `kids_room` (1.6.0): only its parents or an admin reach
 * a kids' room, by listening in (dropin/KidsListen.kt).
 */
internal fun dropinRefusalWords(code: String, roomName: String): String = when (code) {
    "target_offline" -> "that room isn't connected"
    "target_no_aec" -> "that room's mic can't do drop-in (needs the XVF3800 array)"
    "target_busy" -> "that room is already in a call"
    "initiator_busy" -> "this phone is already in a call"
    "disabled" -> "drop-in is turned off in settings"
    "kids_room" -> KidsListenWords.kidsRoomCall(roomName)
    else -> "refused: $code"
}

/** Why a call can't start when there is no address for it: no saved
 *  server, or a port the house gave that isn't one. */
internal const val DROPIN_NO_ADDRESS = "couldn't work out the house's address for the call"

/**
 * The drop-in socket's address from the house's `phone-info` answer [info]:
 * the core's port on the saved server's OWN host, always. The answer's
 * `domovoi_host` is never followed (R7-APP3-5: the call, the phone's id and
 * its audio never go wherever an answer points), and never a reason to
 * refuse either: a house whose DOMOVOI_URL names its LAN address while the
 * phone saved its host name is the same house (core-0191 Low).
 */
internal fun dropinSocketUrl(
    serverUrl: String,
    info: kotlinx.serialization.json.JsonObject,
    roomId: String,
    deviceId: String,
    /** The core's socket: `dropin`, or `kids-listen` for a kids' room
     *  listen-in (same port, same host rule). */
    socket: String = "dropin",
): String? {
    val savedHost = runCatching { URI(serverUrl.trim()).host }.getOrNull()?.takeIf { it.isNotBlank() } ?: return null
    val port = info["domovoi_port"]?.jsonPrimitive?.intOrNull ?: 6370
    if (port !in 1..65535) return null
    val scheme = if (serverUrl.trim().startsWith("https", ignoreCase = true)) "wss" else "ws"
    val room = runCatching { com.domovoi.app.ui.screens.music.pathSegment(roomId) }.getOrNull() ?: return null
    return "$scheme://$savedHost:$port/v1/$socket/$room?phone_id=${encComponent(deviceId)}"
}
