package com.domovoi.app.dropin

import android.content.Context
import android.util.Log
import com.domovoi.app.audio.MicArbiter
import com.domovoi.app.audio.MicOwnership
import com.domovoi.app.data.Prefs
import com.domovoi.app.net.ApiClient
import com.domovoi.app.net.DomovoiJson
import com.domovoi.app.net.isTechnicalDetail
import com.domovoi.app.ui.screens.music.encComponent
import com.domovoi.app.ui.screens.music.pathSegment
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.serialization.json.JsonPrimitive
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

    private val _peerNote = MutableStateFlow<String?>(null)
    /** What the house says of the other end during a person's call (the room
     *  muted its microphone), or null. */
    val peerNote: StateFlow<String?> = _peerNote

    private val audio = CallAudio(context)
    val muted: StateFlow<Boolean> = audio.muted

    private var ws: WebSocket? = null
    @Volatile private var micLease: MicOwnership.Lease? = null
    @Volatile private var micStarted = false

    /** Moves on at every hang-up or end, so nothing still on its way for an
     *  older call (the address lookup, a socket's callbacks) can open the
     *  microphone or touch the next one. */
    @Volatile private var generation = 0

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
        val mine = generation
        _state.value = CallState.Connecting
        audio.setMuted(false)

        val url = runCatching { resolveWsUrl(roomId) }.getOrElse {
            if (mine != generation) return
            micLease?.close()
            micLease = null
            Log.i(TAG, "drop-in not started: ${it.javaClass.simpleName}")
            _state.value = CallState.Failed(if (it.message == DROPIN_NO_ADDRESS) DROPIN_NO_ADDRESS else DROPIN_NO_CONNECT)
            return
        }
        open(url, roomId, roomName ?: roomId.replace('_', ' '), proof = null, mine = mine)
    }

    /**
     * A call a person ANSWERED on this phone (1.6.0 calls, phase C1): the
     * audio socket `/v1/calls/{call_id}/audio` at [url]. The house first
     * sends a challenge, answered with [proof] (the ring key's signature,
     * calls/CallProof.kt); only after its `dropin_start` does the
     * microphone open. Then the `/v1/dropin` wire exactly. Must hold
     * RECORD_AUDIO.
     */
    fun startAnswered(url: String, peerLabel: String, proof: (challenge: String) -> String) {
        if (_state.value is CallState.Connecting || _state.value is CallState.Live) return
        val lease = MicArbiter.tryAcquire(MicOwnership.Owner.DROP_IN)
        if (lease == null) {
            _state.value = CallState.Failed(MicArbiter.refusal(MicOwnership.Owner.DROP_IN) ?: "the microphone is in use")
            return
        }
        micLease = lease
        val mine = generation
        _state.value = CallState.Connecting
        audio.setMuted(false)
        open(url, peerLabel, peerLabel, proof, mine)
    }

    /** The microphone, once per call: a drop-in opens it with the socket,
     *  an answered call only at the house's `dropin_start`. */
    private fun startMic(mine: Int) = synchronized(this) {
        // Checked under the same lock as [teardown]: a hang-up on another
        // thread can't be followed by the microphone opening.
        if (mine == generation && !micStarted) {
            micStarted = true
            audio.startMic("dropin-mic") { buf, n -> ws?.send(buf.toByteString(0, n)) }
        }
    }

    /** [fallbackPeer]: who the call is with when the house doesn't say;
     *  [refusalName]: the room's name for the words of a drop-in refusal. */
    @Synchronized
    private fun open(url: String, fallbackPeer: String, refusalName: String, proof: ((String) -> String)?, mine: Int) {
        // Hung up meanwhile: no socket, no microphone. Under [teardown]'s
        // lock to the end, so a hang-up from any thread finds the socket.
        if (mine != generation) return
        var proved = proof == null
        audio.startPlayback()
        // Carries this phone's household device token, like every other call.
        ws = api.http.newWebSocket(
            api.wsRequest(url),
            object : WebSocketListener() {
                override fun onOpen(webSocket: WebSocket, response: Response) {
                    if (mine != generation) return
                    // A call's audio waits for the proof and the house's start.
                    if (proof == null) startMic(mine)
                }

                override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
                    if (!proved || mine != generation) return
                    audio.play(bytes.toByteArray())
                }

                override fun onMessage(webSocket: WebSocket, text: String) {
                    if (mine != generation) return
                    val obj = runCatching { DomovoiJson.parseToJsonElement(text).jsonObject }
                        .getOrNull() ?: return
                    if (!proved && proof != null) {
                        val challenge = com.domovoi.app.calls.CallProof.challengeOf(obj)
                        if (challenge != null) {
                            proved = true
                            webSocket.send(proof(challenge))
                            return
                        }
                    }
                    when (obj["type"]?.jsonPrimitive?.contentOrNull) {
                        "dropin_start" -> {
                            val peer = obj["peer_label"]?.jsonPrimitive?.contentOrNull
                                ?: obj["peer_room"]?.jsonPrimitive?.contentOrNull ?: fallbackPeer
                            _state.value = CallState.Live(peer)
                            if (proof != null) startMic(mine)
                        }
                        "peer_mic" -> _peerNote.value = peerMicNote(obj)
                        "dropin_end" -> {
                            val reason = obj["reason"]?.jsonPrimitive?.contentOrNull ?: "ended"
                            teardown()
                            _state.value = CallState.Ended(reason)
                        }
                        "error" -> {
                            val code = obj["code"]?.jsonPrimitive?.contentOrNull ?: "refused"
                            val detail = (obj["detail"] as? JsonPrimitive)?.takeIf { it.isString }?.content
                            teardown()
                            _state.value = CallState.Failed(
                                houseRefusalSentence(detail)
                                    ?: if (proof != null) com.domovoi.app.calls.CallsText.answerLost(code)
                                    else dropinRefusalWords(code, refusalName),
                            )
                        }
                    }
                }

                override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                    response?.let { api.notePossiblePairingRefusal(it.code, it.message) }
                    if (mine != generation) return
                    if (_state.value is CallState.Connecting || _state.value is CallState.Live) {
                        val live = _state.value is CallState.Live
                        Log.i(TAG, "call socket failed: ${t.javaClass.simpleName}")
                        teardown()
                        _state.value = CallState.Failed(if (live) DROPIN_CUT_OFF else DROPIN_NO_CONNECT)
                    }
                }

                override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                    if (mine != generation) return
                    // A failed ring-key proof is said plainly, never as "ended".
                    if (code == com.domovoi.app.calls.CallProof.CLOSE_PROOF &&
                        (_state.value is CallState.Connecting || _state.value is CallState.Live)
                    ) {
                        teardown()
                        _state.value = CallState.Failed(com.domovoi.app.calls.CallsText.PROOF_FAILED)
                    }
                }

                override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                    if (mine != generation) return
                    if (_state.value is CallState.Live) {
                        teardown()
                        _state.value = CallState.Ended("closed")
                    } else if (_state.value is CallState.Connecting) {
                        teardown()
                        _state.value = CallState.Failed(com.domovoi.app.calls.CallsText.AUDIO_FAILED)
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

    @Synchronized
    fun hangUp() {
        runCatching { ws?.send("""{"type":"dropin_end"}""") }
        teardown()
        if (_state.value !is CallState.Failed) _state.value = CallState.Ended("ended")
    }

    fun reset() {
        teardown()
        _state.value = CallState.Idle
    }

    @Synchronized
    private fun teardown() {
        _peerNote.value = null
        generation++
        micLease?.close()
        micLease = null
        micStarted = false
        audio.stop()
        runCatching { ws?.close(1000, "bye") }
        ws = null
    }
}

/** What a person reads when the call's connection fails: never the raw error. */
internal const val DROPIN_NO_CONNECT = "Couldn't connect the call. Check that this phone is on your home network."
internal const val DROPIN_CUT_OFF = "The call was cut off because this phone lost its connection to the house."

private const val TAG = "DropinCall"

/**
 * The house's own sentence for a refused call (an `error` frame's `detail`),
 * or null when it sent none this phone can show: blank, longer than a
 * sentence or two, or a program's error rather than words for a person.
 */
internal fun houseRefusalSentence(detail: String?): String? =
    detail?.trim()?.takeIf { it.isNotEmpty() && it.length <= MAX_REFUSAL_SENTENCE && !isTechnicalDetail(it) }

private const val MAX_REFUSAL_SENTENCE = 200

/** A room that can't be dropped in on for its Mute, from a house that sent
 *  no sentence. */
internal const val ROOM_MUTED = "That room's microphone is muted."

/** The `peer_mic` frame in words: the house's own, or ours; null once the
 *  room is open again, or for a frame that doesn't say. */
internal fun peerMicNote(frame: kotlinx.serialization.json.JsonObject): String? {
    val muted = (frame["muted"] as? JsonPrimitive)?.takeUnless { it.isString }?.content == "true"
    if (!muted) return null
    val detail = (frame["detail"] as? JsonPrimitive)?.takeIf { it.isString }?.content
    return houseRefusalSentence(detail) ?: "The room muted its microphone."
}

/** What a refusal this phone has no words for says: never the code. */
internal const val DROPIN_REFUSED = "the house couldn't start the call"

/**
 * A drop-in's refusal [code] in words, for a house that sent no sentence. [roomName]: the room called, as the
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
    "log_unavailable", "unavailable" -> "the call couldn't start. try again in a moment"
    "target_muted" -> ROOM_MUTED
    "unauthorized" -> "the house didn't accept this phone. pair it with the house again"
    else -> DROPIN_REFUSED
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
