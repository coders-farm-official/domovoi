package com.domovoi.app.roommode

import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString

/**
 * Opens the room's socket and hands it to [keep] before the first frame
 * reaches [listener].
 *
 * OkHttp calls the listener from its own thread, and `ready` can arrive
 * before [dial] has returned to the caller: an engine that stored the socket
 * only then dropped its answers (`volume_status`, `config_status`, a wake's
 * claim) without a word. So the listener's own thread stores it, in
 * `onOpen`, after [listener] has sent its hello there (so nothing the engine
 * sends can get ahead of the hello) and before any message can follow.
 * Nothing waits, and the caller's thread stores nothing.
 *
 * A socket no longer [wanted] (given up, the room stopped) is cancelled when
 * it opens. The store happens under [lock].
 */
internal fun dialRoomSocket(
    dial: (WebSocketListener) -> WebSocket,
    listener: WebSocketListener,
    lock: Any,
    wanted: () -> Boolean,
    keep: (WebSocket) -> Unit,
): WebSocket = dial(object : WebSocketListener() {
    override fun onOpen(webSocket: WebSocket, response: Response) {
        if (!synchronized(lock) { wanted() }) {
            webSocket.cancel()
            return
        }
        listener.onOpen(webSocket, response)
        val kept = synchronized(lock) { wanted().also { if (it) keep(webSocket) } }
        if (!kept) webSocket.cancel()
    }

    override fun onMessage(webSocket: WebSocket, text: String) = listener.onMessage(webSocket, text)

    override fun onMessage(webSocket: WebSocket, bytes: ByteString) = listener.onMessage(webSocket, bytes)

    override fun onClosing(webSocket: WebSocket, code: Int, reason: String) =
        listener.onClosing(webSocket, code, reason)

    override fun onClosed(webSocket: WebSocket, code: Int, reason: String) =
        listener.onClosed(webSocket, code, reason)

    override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) =
        listener.onFailure(webSocket, t, response)
})
