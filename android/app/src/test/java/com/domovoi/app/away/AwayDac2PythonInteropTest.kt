package com.domovoi.app.away

import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Assume.assumeTrue
import org.junit.Test
import java.io.File
import java.io.InputStream
import java.net.InetAddress
import java.net.Socket
import java.util.Base64
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit

/**
 * The app's DAC2 against the REAL answerer: this checkout's
 * domovoi/away/listener.py, run by Python (src/test/python/away_dac2_house.py;
 * no database, no web app, no Tor), over loopback. The house encapsulates
 * with OpenSSL's ML-KEM, the phone makes its key pair with Bouncy Castle
 * ([TestKem]); every key, tag and rekey has to agree. Also: a DAC1 hello
 * from a phone the house pinned is closed before message 2.
 *
 * Needs a Python (3.11+) whose `cryptography` has ML-KEM: `domovoi.python`
 * (or $DOMOVOI_PYTHON, else python3). Without one the tests are skipped,
 * and say so.
 */
class AwayDac2PythonInteropTest {
    private val repo = File(System.getProperty("domovoi.repo.dir") ?: error("domovoi.repo.dir is not set"))
    private val script = listOf(File("src/test/python/away_dac2_house.py"), File("app/src/test/python/away_dac2_house.py"), File("android/app/src/test/python/away_dac2_house.py"))
        .firstOrNull { it.isFile } ?: error("away_dac2_house.py not found")

    private val python: String? by lazy {
        val candidates = listOfNotNull(System.getProperty("domovoi.python"), System.getenv("DOMOVOI_PYTHON"), "python3", "python", "/opt/anaconda3/bin/python3")
        candidates.firstOrNull { py ->
            runCatching {
                val p = ProcessBuilder(py, "-I", "-c", "from cryptography.hazmat.primitives.asymmetric import mlkem").redirectErrorStream(true).start()
                p.inputStream.readBytes()
                p.waitFor() == 0
            }.getOrDefault(false)
        }
    }

    private inner class PyHouse(rekeyFrames: Int? = null) : AutoCloseable {
        private val proc = ProcessBuilder(
            listOfNotNull(python, "-I", script.absolutePath, repo.absolutePath) + (rekeyFrames?.let { listOf("--rekey-frames", "$it") } ?: emptyList()),
        ).redirectError(File("/dev/null")).start()
        val events = LinkedBlockingQueue<JsonObject>()
        val seen = mutableListOf<JsonObject>()
        val port: Int
        val housePub: ByteArray

        init {
            val reader = proc.inputStream.bufferedReader()
            val t = Thread { runCatching { reader.forEachLine { line -> events.add(Json.parseToJsonElement(line).jsonObject) } } }
            t.isDaemon = true
            t.start()
            val ready = await { it["event"]?.jsonPrimitive?.content == "ready" }
            port = ready["port"]!!.jsonPrimitive.content.toInt()
            housePub = ready["house_pub"]!!.jsonPrimitive.content.chunked(2).map { it.toInt(16).toByte() }.toByteArray()
        }

        fun await(ms: Long = 20_000, match: (JsonObject) -> Boolean): JsonObject {
            val end = System.currentTimeMillis() + ms
            while (true) {
                val e = events.poll(maxOf(1, end - System.currentTimeMillis()), TimeUnit.MILLISECONDS) ?: fail("no event in time; saw $seen").let { error("") }
                seen += e
                if (match(e)) return e
            }
        }

        /** Whether an event of this name came by now (drains what is there). */
        fun saw(event: String): Boolean {
            Thread.sleep(300)
            while (true) seen += events.poll() ?: break
            return seen.any { it["event"]?.jsonPrimitive?.content == event }
        }

        fun send(line: String) {
            proc.outputStream.write((line + "\n").toByteArray())
            proc.outputStream.flush()
        }

        fun phones(noise: ByteArray, pqHouse: Boolean, pinned: Boolean) {
            send("""{"cmd":"phones","noise":"${noise.joinToString("") { "%02x".format(it) }}","device":"phone-1","pq_house":$pqHouse,"pinned":$pinned}""")
            await { it["event"]?.jsonPrimitive?.content == "phones_set" }
        }

        override fun close() {
            runCatching { send("""{"cmd":"quit"}""") }
            if (!proc.waitFor(5, TimeUnit.SECONDS)) proc.destroy()
        }
    }

    private val open = mutableListOf<AutoCloseable>()
    @After fun stop() = open.forEach { runCatching { it.close() } }

    private val phoneKey = Curve25519.newPrivate()
    private val kem = TestKem()

    private fun house(rekeyFrames: Int? = null): PyHouse {
        assumeTrue("no Python with ML-KEM (set DOMOVOI_PYTHON): the real-house interop didn't run", python != null)
        return PyHouse(rekeyFrames).also { open += it }
    }

    private fun enrolment(h: PyHouse) = AwayEnrolment(
        torPrivate = Base64.getEncoder().encodeToString(Curve25519.newPrivate()),
        noisePrivate = Base64.getEncoder().encodeToString(phoneKey),
        onion = "a".repeat(56) + ".onion", port = 80, houseNoisePub = AwayKeys.b64url(h.housePub), proto = 2,
    )

    private suspend fun dial(h: PyHouse, pinned: Boolean, rekeyFrames: Int = AwayConnection.REKEY_FRAMES, log: MutableList<String> = mutableListOf()) =
        AwayDial.dial(
            { SocketStream(Socket(InetAddress.getLoopbackAddress(), h.port)) }, enrolment(h), "1.6.0", pinned,
            kem = kem, log = { log += it }, timeoutMs = 10_000, rekeyFrames = rekeyFrames, pingEveryMs = 60_000,
        )

    private suspend fun list(c: AwayConnection): JsonObject = withTimeout(10_000) {
        c.exchange(AwayWire.list()) { (it.receive() as HouseReply.Resp).body }
    }

    @Test fun theAppDoesARealDac2AgainstTheHousesListener() = runBlocking {
        val h = house()
        h.phones(Curve25519.publicOf(phoneKey), pqHouse = true, pinned = false)
        val c = dial(h, pinned = false)
        assertTrue("a DAC2 connection", c.hybrid)
        assertEquals("the listener says it is hybrid", "1", list(c)["hybrid"]!!.jsonPrimitive.content)
        // The listener reported the pin (a completed DAC2 handshake).
        val pin = h.await { it["event"]?.jsonPrimitive?.content == "away_pq_pin" }
        assertEquals("dac2", pin["how"]!!.jsonPrimitive.content)
        assertEquals(0, kem.live)
        c.close()
    }

    @Test fun rekeyingBothWaysAgreesWithTheListener() = runBlocking {
        val h = house(rekeyFrames = 3)
        h.phones(Curve25519.publicOf(phoneKey), pqHouse = true, pinned = true)
        // The phone rekeys every 3 frames and so does the house: 12 requests cross several of each.
        val c = dial(h, pinned = true, rekeyFrames = 3)
        repeat(12) { assertEquals("hybrid answer $it", "1", list(c)["hybrid"]!!.jsonPrimitive.content) }
        assertTrue(c.isOpen)
        // And the house rekeys on its time too (armed from here), after which chat goes on.
        h.send("""{"cmd":"rekey_now"}""")
        h.await { it["event"]?.jsonPrimitive?.content == "rekey_armed" }
        repeat(3) { list(c) }
        assertTrue(c.isOpen)
        c.close()
    }

    @Test fun aPhoneThatPinnedDac2IsRefusedOnDac1BeforeMessage2() {
        val h = house()
        h.phones(Curve25519.publicOf(phoneKey), pqHouse = true, pinned = true)
        // The real wire: the DAC1 preface and message 1, then nothing may come back.
        val s = Socket(InetAddress.getLoopbackAddress(), h.port)
        s.soTimeout = 10_000
        val hs = NoiseIK(true, AwayWire.PROLOGUE, phoneKey, h.housePub)
        s.getOutputStream().write(AwayWire.PREFACE + AwayWire.frame(hs.writeMessage(AwayWire.phoneHello("1.5.0"))))
        s.getOutputStream().flush()
        val got = runCatching { (s.getInputStream() as InputStream).read() }
        assertTrue("nothing but a close before message 2: $got", got.isFailure || got.getOrNull() == -1)
        s.close()
        // The app's own DAC1 open agrees.
        try {
            runBlocking { AwayConnection.open(SocketStream(Socket(InetAddress.getLoopbackAddress(), h.port)), phoneKey, h.housePub, "1.5.0", timeoutMs = 10_000) }
            fail("a pinned phone was served on DAC1")
        } catch (e: AwaySilence) {
        }
        assertFalse(h.saw("away_pq_pin_none"))
    }

    @Test fun aHouseWithoutDac2ClosesAndAnUnpinnedPhoneFallsBackToDac1() = runBlocking {
        val h = house()
        h.phones(Curve25519.publicOf(phoneKey), pqHouse = false, pinned = false)
        val log = mutableListOf<String>()
        val c = dial(h, pinned = false, log = log)
        assertFalse(c.hybrid)
        assertTrue(log.any { "trying DAC1" in it })
        assertEquals("0", list(c)["hybrid"]!!.jsonPrimitive.content)
        assertEquals("every ML-KEM handle freed", 0, kem.live)
        c.close()
    }

    @Test fun aPinnedPhoneNeverFallsBackWhenTheHouseDoesntSpeakDac2() = runBlocking {
        val h = house()
        h.phones(Curve25519.publicOf(phoneKey), pqHouse = false, pinned = false)
        try {
            dial(h, pinned = true); fail("connected")
        } catch (e: Dac2Closed) {
        }
        assertFalse("the listener never saw a request", h.saw("away"))
        assertNotNull(h)
    }
}
