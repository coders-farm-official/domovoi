package com.domovoi.app.calls

import com.domovoi.app.net.TestEd25519
import com.domovoi.app.net.Ed25519
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.async
import kotlinx.coroutines.cancel
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit

/**
 * The ringing line against a fake house that does what domovoi/main.py
 * `calls_listen` does: a challenge first, the signature checked with the
 * ring key's public half over the four lines, then `listening` and rings.
 * Nothing but the proof (and a keepalive) leaves the phone until a person
 * presses Answer or Decline.
 */
class RingLineClientTest {
    private val seed = ByteArray(32) { (it * 7).toByte() }
    private val pub = TestEd25519.publicKey(seed)
    private val fp = "SHA256:pinned-fingerprint"
    private val device = "phone-0123456789ab"
    private val challenge = CallProof.b64url(ByteArray(32) { (it + 1).toByte() })
    private val callId = CallProof.b64url(ByteArray(32) { (it + 50).toByte() })
    private val server = MockWebServer().also { it.start() }
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    @After fun down() {
        scope.cancel()
        server.shutdown()
    }

    /** What the phone sent, frame by frame. */
    private val fromPhone = LinkedBlockingQueue<String>()

    private fun house(onProof: (WebSocket, Boolean) -> Unit) {
        server.enqueue(MockResponse().withWebSocketUpgrade(object : WebSocketListener() {
            var proved = false
            override fun onOpen(webSocket: WebSocket, response: Response) {
                webSocket.send("""{"type":"challenge","challenge":"$challenge"}""")
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                if (!proved) {
                    proved = true
                    val sig = Json.parseToJsonElement(text).jsonObject["sig"]!!.jsonPrimitive.content
                    val ok = Ed25519.verify(
                        pub, CallProof.message(CallProof.LISTEN_CONTEXT, device, challenge, fp),
                        CallProof.unb64url(sig, 64)!!,
                    )
                    onProof(webSocket, ok)
                    return
                }
                fromPhone.add(text)
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                webSocket.close(1000, null)
            }
        }))
    }

    private fun client(events: MutableList<LineEvent>, fingerprint: String = fp) = RingLineClient(
        OkHttpClient(),
        Request.Builder().url(server.url("/v1/calls/listen")).build(),
        RingLineMachine(device, fingerprint, seed),
    ) { events += it }

    private fun ring() =
        """{"type":"ring","call_id":"$callId","from":{"kind":"room","room_id":"kitchen","label":"Kitchen"},"ring_until":"2026-12-08T10:00:30Z"}"""

    @Test fun theHouseAcceptsTheProofAndARingIsNeverAnsweredByItself() = runBlocking {
        val events = CopyOnWriteArrayList<LineEvent>()
        house { ws, ok ->
            // As the house: only a signature that verifies opens the line.
            if (!ok) return@house ws.close(CallProof.CLOSE_PROOF, CallProof.PROOF_REASON).let { }
            ws.send("""{"type":"listening","calls":1,"ring_timeout_sec":30}""")
            ws.send(ring())
        }
        val c = client(events)
        val run = scope.async { c.run(this, pingMs = 60_000) }
        withTimeout(5_000) { while (events.none { it is LineEvent.Rang }) kotlinx.coroutines.delay(20) }
        assertEquals(LineEvent.Listening, events.first())
        // Ringing, and the phone sends nothing at all.
        assertEquals(null, fromPhone.poll(500, TimeUnit.MILLISECONDS))
        // A person presses Answer: the frame goes now, and only now.
        assertTrue(c.answer(callId))
        val answer = Json.parseToJsonElement(fromPhone.poll(5, TimeUnit.SECONDS)!!).jsonObject
        assertEquals("answer", answer["type"]!!.jsonPrimitive.content)
        assertEquals(callId, answer["call_id"]!!.jsonPrimitive.content)
        c.close()
        withTimeout(5_000) { run.await() }
        Unit
    }

    @Test fun aDeclineGoesAtOnce() = runBlocking {
        val events = CopyOnWriteArrayList<LineEvent>()
        house { ws, _ ->
            ws.send("""{"type":"listening","calls":1,"ring_timeout_sec":30}""")
            ws.send(ring())
        }
        val c = client(events)
        val run = scope.async { c.run(this, pingMs = 60_000) }
        withTimeout(5_000) { while (events.none { it is LineEvent.Rang }) kotlinx.coroutines.delay(20) }
        assertTrue(c.decline(callId))
        val decline = Json.parseToJsonElement(fromPhone.poll(5, TimeUnit.SECONDS)!!).jsonObject
        assertEquals("decline", decline["type"]!!.jsonPrimitive.content)
        assertEquals("declined", decline["reason"]!!.jsonPrimitive.content)
        c.close()
        withTimeout(5_000) { run.await() }
        Unit
    }

    @Test fun aSignatureOverAnotherFingerprintIsClosed4401AndNotRetried() = runBlocking {
        val events = CopyOnWriteArrayList<LineEvent>()
        var verified: Boolean? = null
        house { ws, ok ->
            verified = ok
            if (ok) ws.send("""{"type":"listening","calls":1,"ring_timeout_sec":30}""")
            else ws.close(CallProof.CLOSE_PROOF, CallProof.PROOF_REASON)
        }
        val end = withTimeout(5_000) { client(events, fingerprint = "SHA256:someone-else").run(scope, pingMs = 60_000) }
        assertEquals(LineEnd.ProofFailed, end)
        assertEquals(false, verified)
        assertTrue(RingLinePolicy.after(end, 0, false) is LineNext.Stop)
        assertTrue(events.isEmpty())
    }

    @Test fun aLockoutIsTheRefusalsCodeNotADrop() = runBlocking {
        server.enqueue(MockResponse().withWebSocketUpgrade(object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                webSocket.send("""{"type":"error","code":"too_many_tries"}""")
                webSocket.close(1008, null)
            }
        }))
        val end = withTimeout(5_000) { client(mutableListOf()).run(scope, pingMs = 60_000) }
        assertEquals(LineEnd.Refused("too_many_tries"), end)
        val next = RingLinePolicy.after(end, 0, false) as LineNext.Stop
        assertEquals(CallsText.TOO_MANY_TRIES, next.line)
    }
}
