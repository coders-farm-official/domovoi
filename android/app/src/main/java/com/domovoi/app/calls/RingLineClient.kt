package com.domovoi.app.calls

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener

/**
 * One ringing line on the wire: the socket, its [RingLineMachine] and the
 * keepalive. Every frame the machine wants sent goes out here (the proof,
 * and the person's own answer or decline through [send]); every other
 * event goes to [onEvent]. [run] returns how the line ended. Plain OkHttp,
 * so it is tested against a fake house (RingLineClientTest).
 */
class RingLineClient(
    private val http: OkHttpClient,
    private val request: Request,
    val machine: RingLineMachine,
    private val onEvent: (LineEvent) -> Unit,
) {
    @Volatile private var ws: WebSocket? = null
    @Volatile private var refusal: String? = null
    private val ended = CompletableDeferred<LineEnd>()

    suspend fun run(scope: CoroutineScope, pingMs: Long = PING_MS): LineEnd {
        val socket = http.newWebSocket(request, object : WebSocketListener() {
            override fun onMessage(webSocket: WebSocket, text: String) {
                for (ev in machine.onText(text)) {
                    when (ev) {
                        is LineEvent.Send -> webSocket.send(ev.text)
                        // A refusal frame comes before its 1008 close: the code wins.
                        is LineEvent.Refused -> refusal = ev.code
                        else -> runCatching { onEvent(ev) }
                    }
                }
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                ended.complete(LineEnd.ofClose(code, reason))
                webSocket.close(1000, null)
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                ended.complete(LineEnd.ofClose(code, reason))
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                ended.complete(
                    if (t is com.domovoi.app.net.ServerIdentityException) LineEnd.NotHome(CallsText.NOT_PROVEN)
                    else LineEnd.Dropped(null, t.javaClass.simpleName),
                )
            }
        })
        ws = socket
        val pinger = scope.launch {
            while (isActive) {
                delay(pingMs)
                if (machine.phase == RingLineMachine.Phase.LISTENING) socket.send(machine.ping())
            }
        }
        return try {
            val end = ended.await()
            refusal?.let { LineEnd.Refused(it) } ?: end
        } finally {
            pinger.cancel()
            runCatching { socket.close(1000, "bye") }
            ws = null
        }
    }

    /** Send a frame the machine made for a person's press. */
    fun send(text: String): Boolean = ws?.send(text) == true

    /** Hold a ring that came from away, to answer it here ([RingLineMachine.adopt]). */
    fun adopt(ring: Ring): Boolean = machine.adopt(ring)

    /** How long this house rings (0: it didn't say). */
    val ringTimeoutSec: Int get() = machine.ringTimeoutSec

    /** Why a call this line never held is already over, if it heard. */
    fun goneReason(callId: String): String? = machine.goneReason(callId)

    /** A person pressed Answer: the frame goes only for a ring held. */
    fun answer(callId: String): Boolean = machine.answer(callId)?.let(::send) == true

    /** A person's "no" (or busy): the ring ends at once. */
    fun decline(callId: String, busy: Boolean = false): Boolean = machine.decline(callId, busy)?.let(::send) == true

    /** The phone ends the line itself: [run] returns at once. */
    fun close() {
        runCatching { ws?.close(1000, "bye") }
        ended.complete(LineEnd.Dropped(1000, "bye"))
    }

    companion object {
        const val PING_MS = 25_000L
    }
}
