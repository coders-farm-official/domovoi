package com.domovoi.app.dropin

import android.content.Context
import android.os.SystemClock
import com.domovoi.app.audio.MicArbiter
import com.domovoi.app.audio.MicOwnership
import com.domovoi.app.data.Prefs
import com.domovoi.app.net.AdminSession
import com.domovoi.app.net.ApiClient
import com.domovoi.app.ui.screens.music.pathSegment
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch
import kotlinx.serialization.json.jsonObject
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString
import okio.ByteString.Companion.toByteString

/**
 * A kids' room listen-in from this phone (1.6.0, docs/API_REFERENCE.md
 * §3.13c): one socket to the core's `/v1/kids-listen/{room}`, the drop-in's
 * audio wire ([CallAudio]), and [KidsListenService] holding the phone in the
 * foreground with its "listening" notification for as long as it runs.
 *
 * The rules this side keeps:
 * - a start needs the phone's unlock first, every time ([gate]: the screen
 *   asks for it and passes it here; [start] without a fresh pass for that
 *   room refuses);
 * - nothing starts or renews on its own: [start] and [renew] are called
 *   only from a button;
 * - talk-back is off until the person turns it on;
 * - the socket carries the household token and this phone's device key
 *   (net/DeviceAuth.kt), and an admin's Bearer while this phone holds an
 *   admin session for the house.
 */
class KidsListenClient(
    private val context: Context,
    private val api: ApiClient,
    private val prefs: Prefs,
    private val admin: AdminSession,
    private val scope: CoroutineScope,
    private val clock: () -> Long = SystemClock::elapsedRealtime,
) {
    /** The unlock every start must pass. */
    val gate = ListenStartGate(clock)

    private val _state = MutableStateFlow(ListenState())
    val state: StateFlow<ListenState> = _state

    private val audio = CallAudio(context)
    /** True while the room can't hear this phone (the default). */
    val talkBackMuted: StateFlow<Boolean> = audio.muted

    @Volatile private var ws: WebSocket? = null
    /** The server this listen-in started on. */
    @Volatile private var startedOn: String = ""
    @Volatile private var lease: MicOwnership.Lease? = null

    /**
     * Starts listening to [roomId] ([roomName] as the person knows it).
     * Only after the phone's unlock for that room ([gate]); false (and the
     * reason on screen) when anything stops it.
     */
    fun start(roomId: String, roomName: String): Boolean {
        if (_state.value.active) return false
        if (!gate.take(roomId)) {
            _state.value = ListenState(phase = ListenPhase.ENDED, roomId = roomId, roomName = roomName,
                message = KidsListenWords.UNLOCK_CANCELLED, failed = true)
            return false
        }
        val held = MicArbiter.tryAcquire(MicOwnership.Owner.LISTEN_IN)
        if (held == null) {
            _state.value = ListenState(phase = ListenPhase.ENDED, roomId = roomId, roomName = roomName,
                message = MicArbiter.refusal(MicOwnership.Owner.LISTEN_IN) ?: "The microphone is in use.", failed = true)
            return false
        }
        lease = held
        startedOn = prefs.serverUrl.value
        audio.setMuted(true)
        _state.value = KidsListenMachine.connecting(roomId, roomName)
        // The foreground service (and its notification) before the socket
        // and the microphone: Android lets a microphone run with the app in
        // the background only under it.
        KidsListenService.start(context)
        val server = startedOn
        scope.launch { open(roomId, server) }
        return true
    }

    private suspend fun open(roomId: String, server: String) {
        // A switch between the press and here: this is not the house it was for.
        if (server != prefs.serverUrl.value) {
            move { KidsListenMachine.failed(it, KidsListenWords.CONNECTION_LOST) }
            return
        }
        val request = try {
            val info = api.get("/api/satellites/${pathSegment(roomId)}/dropin/phone-info", onlyTo = server).jsonObject
            val url = dropinSocketUrl(server, info, roomId, prefs.deviceId, socket = KidsListenProtocol.SOCKET)
                ?: throw java.io.IOException(DROPIN_NO_ADDRESS)
            api.wsRequest(url, adminHeaders(server))
        } catch (e: Exception) {
            if (e is kotlinx.coroutines.CancellationException) throw e
            move { KidsListenMachine.failed(it, KidsListenWords.CONNECTION_LOST) }
            return
        }
        if (!_state.value.active) return
        audio.startPlayback()
        synchronized(socketLock) { ws = api.http.newWebSocket(request, Listener()) }
        // Ended while the socket was being opened (End pressed): let it go.
        if (!_state.value.active) teardown()
    }

    private val socketLock = Any()

    /** An admin's Bearer, proven against this very server, while this
     *  phone holds a session for it; else none (a parent needs none). */
    private suspend fun adminHeaders(server: String): Map<String, String> {
        if (!admin.signedIn) return emptyMap()
        return runCatching {
            admin.call { headers, at -> if (at.trim().trimEnd('/') == server.trim().trimEnd('/')) headers else emptyMap() }
        }.getOrDefault(emptyMap())
    }

    private inner class Listener : WebSocketListener() {
        /** Only the current socket speaks (the assignment above is under
         *  the same lock, so its first callback waits for it). */
        private fun mine(webSocket: WebSocket) = synchronized(socketLock) { webSocket === ws }

        override fun onOpen(webSocket: WebSocket, response: Response) {
            if (!mine(webSocket)) return
            audio.startMic("kids-listen-mic") { buf, n -> ws?.send(buf.toByteString(0, n)) }
        }

        override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
            if (mine(webSocket)) audio.play(bytes.toByteArray())
        }

        override fun onMessage(webSocket: WebSocket, text: String) {
            if (!mine(webSocket)) return
            val frame = KidsListenProtocol.parse(text)
            move { KidsListenMachine.on(it, frame, clock(), System.currentTimeMillis()) }
        }

        override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
            if (!mine(webSocket)) return
            move { KidsListenMachine.closed(it, code, reason) }
            runCatching { webSocket.close(1000, null) }
        }

        override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
            if (mine(webSocket)) move { KidsListenMachine.closed(it, code, reason) }
        }

        override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
            if (!mine(webSocket)) return
            response?.let { api.notePossiblePairingRefusal(it.code, it.message) }
            move { KidsListenMachine.failed(it, KidsListenWords.CONNECTION_LOST) }
        }
    }

    /** The active server changed (a switch, a forget): a listen-in on the old
     *  house ends, socket, service and microphone with it. */
    fun serverChanged(now: String) {
        if (ListenInRules.mustEndOnServerChange(_state.value.active, startedOn, now)) end()
    }

    /** Room mode came or went: a phone that is a room is not a parent's phone. */
    fun roomModeChanged(roomMode: Boolean) {
        if (ListenInRules.mustEndInRoomMode(_state.value.active, roomMode)) end()
    }

    /** Renew pressed: one tap, one renew. Never called on a timer. */
    fun renew() {
        val before = _state.value
        if (!before.canRenew) return
        move { KidsListenMachine.renewSent(it) }
        if (ws?.send(KidsListenProtocol.RENEW) != true) {
            move { KidsListenMachine.failed(it, KidsListenWords.CONNECTION_LOST) }
        }
    }

    /** End pressed (or the notification's End). */
    fun end() {
        if (!_state.value.active) return
        runCatching { ws?.send(KidsListenProtocol.END) }
        move { KidsListenMachine.endPressed(it) }
    }

    /** Talk-back on (the room hears this phone) or off. */
    fun setTalkBack(on: Boolean) {
        if (_state.value.active) audio.setMuted(!on)
    }

    /** The ended screen's Close: back to nothing. */
    fun dismiss() {
        if (!_state.value.active) _state.value = ListenState()
    }

    /** Moves the state; once it ends, everything is let go at once. */
    private fun move(f: (ListenState) -> ListenState) {
        val ended: Boolean
        synchronized(this) {
            val before = _state.value
            val after = f(before)
            _state.value = after
            ended = before.active && !after.active
        }
        if (ended) teardown()
    }

    private fun teardown() {
        audio.stop()
        audio.setMuted(true)
        lease?.close()
        lease = null
        val socket = synchronized(socketLock) { ws.also { ws = null } }
        runCatching { socket?.close(1000, "bye") }
    }
}
