package com.domovoi.app.away

import java.io.DataInputStream
import java.io.OutputStream
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import kotlin.concurrent.thread

/**
 * A house's away listener in the test's own process: the responder half of
 * the handshake (domovoi/away/listener.py's order: preface, message 1,
 * the phone's key, the hello), then [script] runs with the connection.
 * Each accepted connection runs the script on a thread of its own.
 */
class FakeHouse(
    val houseKey: ByteArray = Curve25519.newPrivate(),
    /** The phone keys it lets in (null: anyone). */
    private val allowed: Set<String>? = null,
    private val hello: ByteArray = byteArrayOf(0, 1, 0, 0x10, 0, 0),
    /** Speaks DAC2 (a 1.6.0 house). False: closes on that preface, as a 1.5.0 house does. */
    private val speaksDac2: Boolean = true,
    /** Refuses DAC1 before message 2 (a house that pinned this phone). */
    private val refusesDac1: Boolean = false,
    /** Changes DAC2's message 2 payload (HOUSE_HELLO || ct) before it is sealed. */
    private val tamperPayload2: (ByteArray) -> ByteArray = { it },
    /** Runs after message 1 was read, before message 2: returns false to
     *  end the connection there (null result of the closing way: [closeHard] RST). */
    private val beforeMsg2: (Socket, Boolean) -> Boolean = { _, _ -> true },
    /** Changes message 2's bytes after they were sealed (a bad message 2). */
    private val tamperMsg2: (ByteArray) -> ByteArray = { it },
    private val script: (Conn) -> Unit,
) : AutoCloseable {
    val dac1Attempts = java.util.concurrent.atomic.AtomicInteger()
    val dac2Attempts = java.util.concurrent.atomic.AtomicInteger()
    val dac2Handshakes = java.util.concurrent.atomic.AtomicInteger()
    private val server = ServerSocket(0, 8, InetAddress.getLoopbackAddress())
    val port: Int get() = server.localPort
    val housePublic: ByteArray get() = Curve25519.publicOf(houseKey)
    val handshakes = java.util.concurrent.atomic.AtomicInteger()
    val errors = LinkedBlockingQueue<Throwable>()

    init {
        // The JVM has no libdomovoi_tor.so: sessions in these tests make their
        // ML-KEM key pairs with Bouncy Castle (TestKem).
        if (HybridKem.backend !is TestKem) HybridKem.useBackendForTests(TestKem())
        thread(isDaemon = true, name = "fake-house") {
            while (!server.isClosed) {
                val s = runCatching { server.accept() }.getOrNull() ?: break
                thread(isDaemon = true) { serve(s) }
            }
        }
    }

    class Msg(val kind: Int, val req: Long, val more: Boolean, val body: ByteArray) {
        val text: String get() = body.toString(Charsets.UTF_8)
    }

    inner class Conn(val socket: Socket, private val input: DataInputStream, private val out: OutputStream, private val t: NoiseTransport, val phoneKey: ByteArray, val helloPayload: ByteArray) {
        val hybrid: Boolean get() = t.hybrid
        /** The phone's REKEYs read so far. */
        val rekeysIn = java.util.concurrent.atomic.AtomicInteger()

        /** The house's own HOUSE_REKEY: the last frame under the old key, then the switch. */
        @Synchronized
        fun rekeyOut() {
            out.write(AwayWire.frame(t.encrypt(AwayWire.message(AwayWire.HOUSE_REKEY, 0))))
            out.flush()
            t.rekeySend()
        }

        /** Frames this side has sent since its last rekey. */
        val sentSinceRekey: Int get() = t.sentSinceRekey

        fun recv(timeoutMs: Int = 10_000): Msg? {
            socket.soTimeout = timeoutMs
            val size = runCatching { input.readUnsignedShort() }.getOrNull() ?: return null
            val data = ByteArray(size).also { input.readFully(it) }
            val p = t.decrypt(data)
            if (t.hybrid && (p[0].toInt() and 0xFF) == AwayWire.REKEY) {
                check(p.size == AwayWire.HEADER_SIZE) { "a REKEY with a body" }
                t.rekeyRecv()
                rekeysIn.incrementAndGet()
                return recv(timeoutMs)
            }
            val req = ((p[1].toLong() and 0xFF) shl 24) or ((p[2].toLong() and 0xFF) shl 16) or
                ((p[3].toLong() and 0xFF) shl 8) or (p[4].toLong() and 0xFF)
            return Msg(p[0].toInt() and 0xFF, req, p[5].toInt() and 1 == 1, p.copyOfRange(6, p.size))
        }

        /** The next message that isn't a PING (each PING is answered). */
        fun next(timeoutMs: Int = 10_000): Msg? {
            while (true) {
                val m = recv(timeoutMs) ?: return null
                if (m.kind == AwayWire.PING) send(AwayWire.PONG, 0) else return m
            }
        }

        @Synchronized
        fun send(kind: Int, req: Long, body: ByteArray = ByteArray(0), more: Boolean = false) {
            out.write(AwayWire.frame(t.encrypt(AwayWire.header(kind, req, more) + body)))
            out.flush()
        }

        fun send(kind: Int, req: Long, json: String, more: Boolean = false) = send(kind, req, json.toByteArray(), more)

        fun close() = runCatching { socket.close() }
    }

    private fun serve(s: Socket) {
        try {
            s.soTimeout = 10_000
            val input = DataInputStream(s.getInputStream())
            val out = s.getOutputStream()
            val preface = ByteArray(4).also { input.readFully(it) }
            val hybrid = preface.contentEquals(AwayWire.PREFACE_PQ)
            if (hybrid) {
                dac2Attempts.incrementAndGet()
                if (!speaksDac2) return s.close()
            } else if (preface.contentEquals(AwayWire.PREFACE)) {
                dac1Attempts.incrementAndGet()
                if (refusesDac1) return s.close()
            } else return s.close()
            val size = input.readUnsignedShort()
            val msg1 = ByteArray(size).also { input.readFully(it) }
            val hs = NoiseIK(false, if (hybrid) AwayWire.PROLOGUE_PQ else AwayWire.PROLOGUE, houseKey)
            val payload = hs.readMessage(msg1)
            val phone = hs.remoteStaticKey!!
            if (allowed != null && AwayKeys.b64url(phone) !in allowed) return s.close()
            if (!beforeMsg2(s, hybrid)) return
            if (hybrid) {
                val ek = payload.copyOfRange(payload.size - AwayWire.EK_SIZE, payload.size)
                val (ct, ss) = TestKem.encapsulate(ek)
                val hello2 = byteArrayOf(0, 2) + hello.copyOfRange(2, 6)
                val msg2 = tamperMsg2(hs.writeMessage(tamperPayload2(hello2 + ct)))
                // Counted before message 2 goes out: the phone can be done
                // dialling, and a test reading the count, as soon as it has.
                handshakes.incrementAndGet()
                dac2Handshakes.incrementAndGet()
                out.write(AwayWire.frame(msg2))
                out.flush()
                script(Conn(s, input, out, hs.hybridTransport(ss, ek, ct, AwayWire.LABEL), phone, payload))
            } else {
                handshakes.incrementAndGet()
                out.write(AwayWire.frame(hs.writeMessage(hello)))
                out.flush()
                script(Conn(s, input, out, hs.transport(), phone, payload))
            }
        } catch (e: Throwable) {
            errors.add(e)
        } finally {
            runCatching { s.close() }
        }
    }

    fun stream(): AwayStream = SocketStream(Socket(InetAddress.getLoopbackAddress(), port))

    override fun close() = runCatching { server.close() }.let { }

    companion object {
        fun waitFor(q: LinkedBlockingQueue<*>, ms: Long = 5_000) = q.poll(ms, TimeUnit.MILLISECONDS)
    }
}
