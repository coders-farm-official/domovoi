package com.domovoi.app.roommode

import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.util.concurrent.CountDownLatch
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit

/** The room's socket is stored before the house's first frame is handled
 *  ([dialRoomSocket]): the dial here does not return until it has been. */
class RoomSessionSocketTest {
    private val server = MockWebServer()
    private val client = OkHttpClient()
    private val lock = Any()
    @Volatile private var held: WebSocket? = null
    @Volatile private var wanted = true

    /** What the server got, in order. */
    private val got = LinkedBlockingQueue<String>()

    @Before fun up() = server.start()

    @After fun down() {
        client.dispatcher.executorService.shutdown()
        client.connectionPool.evictAll()
        runCatching { server.shutdown() }
    }

    /** A house that answers the hello with [ready]. */
    private fun house(ready: (WebSocket) -> Unit) {
        server.enqueue(MockResponse().withWebSocketUpgrade(object : WebSocketListener() {
            override fun onMessage(webSocket: WebSocket, text: String) {
                got += text
                if (text == "hello") ready(webSocket)
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                webSocket.close(1000, null)
            }
        }))
    }

    /** Dials, and returns from the dial only once [until] has opened. */
    private fun dial(listener: WebSocketListener, until: CountDownLatch): WebSocket = dialRoomSocket(
        dial = { l ->
            client.newWebSocket(Request.Builder().url(server.url("/stream")).build(), l).also {
                assertTrue(until.await(10, TimeUnit.SECONDS))
            }
        },
        listener = listener,
        lock = lock,
        wanted = { wanted },
        keep = { held = it },
    )

    @Test fun aReadyHandledBeforeTheDialReturnsIsAnswered() {
        house { it.send("ready") }
        val handled = CountDownLatch(1)
        var seen: WebSocket? = null
        var atHello: WebSocket? = null
        val socket = dial(object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                // Nothing else can send before the hello: not stored yet.
                atHello = held
                webSocket.send("hello")
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                // What the engine does: answer on the socket it holds.
                seen = held
                held?.send("volume_status")
                handled.countDown()
            }
        }, handled)
        assertNull(atHello)
        assertSame(socket, seen)
        assertSame(socket, held)
        // The hello is still the first frame.
        assertEquals("hello", got.poll(10, TimeUnit.SECONDS))
        assertEquals("volume_status", got.poll(10, TimeUnit.SECONDS))
        socket.cancel()
    }

    @Test fun aSocketThatEndedBeforeTheDialReturnedIsNotStored() {
        house { it.close(1000, "bye") }
        val closed = CountDownLatch(1)
        dial(object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                webSocket.send("hello")
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                webSocket.close(1000, null)
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                held = null
                closed.countDown()
            }
        }, closed)
        assertNull(held)
    }

    @Test fun aSocketNoLongerWantedSaysNothingAndIsNotStored() {
        house { it.send("ready") }
        wanted = false
        val failed = CountDownLatch(1)
        var opened = false
        dial(object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                opened = true
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                failed.countDown()
            }
        }, failed)
        assertTrue(!opened)
        assertNull(held)
        assertNull(got.poll(200, TimeUnit.MILLISECONDS))
    }
}
