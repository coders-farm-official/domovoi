package com.domovoi.app.away

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeout
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.util.Base64
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

/**
 * ArtiTransport's start, open and stop over a stand-in for the library
 * (R7-TOR-5): a stop goes out at once, even while a start or an open holds
 * the transport's lock, and the auth file is still only deleted when no
 * start is about to read it (B3).
 */
class ArtiTransportTest {
    @get:Rule val tmp = TemporaryFolder()

    /** The library: a start or an open can be held until a stop arrives
     *  (as the real one is: its stop cuts them short), up to [holdMs]. */
    private class FakeTor(
        @Volatile var holdStart: Boolean = false,
        @Volatile var holdOpen: Boolean = false,
        @Volatile var openResult: Int = ArtiTor.ERR_NOT_FOUND,
        private val holdMs: Long = 5_000,
    ) : TorNative {
        val stops = AtomicInteger()
        val starts = AtomicInteger()
        val inside = CountDownLatch(1)
        @Volatile var stoppedWhileInside = false
        @Volatile var authAtStart: List<String> = emptyList()
        lateinit var authDir: File

        /** Until a stop arrives (true) or [holdMs] is up (false). */
        private fun holdUntilStopped(): Boolean {
            val before = stops.get()
            inside.countDown()
            val until = System.nanoTime() + holdMs * 1_000_000
            while (System.nanoTime() < until) {
                if (stops.get() != before) return true.also { stoppedWhileInside = true }
                Thread.sleep(5)
            }
            return false
        }

        override fun start(state: String, cache: String, auth: String, trustedPrefix: String?): Int {
            starts.incrementAndGet()
            authAtStart = File(auth).list()?.toList().orEmpty()
            if (!holdStart) return 0
            return if (holdUntilStopped()) ArtiTor.ERR_STOPPED else 0
        }

        override fun open(onion: String, port: Int): Int {
            if (!holdOpen) return openResult
            return if (holdUntilStopped()) ArtiTor.ERR_STOPPED else openResult
        }

        /** Runs once, inside the next library stop (the one a start makes
         *  first, under the transport's lock, before the key file). */
        @Volatile var onNextStop: (() -> Unit)? = null

        override fun stop() {
            stops.incrementAndGet()
            onNextStop?.let { hook ->
                onNextStop = null
                hook()
            }
        }

        override fun lastError(): String? = null
    }

    private fun enrolment() = AwayEnrolment(
        torPrivate = Base64.getEncoder().encodeToString(Curve25519.newPrivate()),
        noisePrivate = Base64.getEncoder().encodeToString(Curve25519.newPrivate()),
        onion = "b".repeat(56) + ".onion", port = 80,
        houseNoisePub = AwayKeys.b64url(Curve25519.publicOf(Curve25519.newPrivate())), proto = 1,
    )

    private fun authFiles(root: File): List<String> = File(root, "auth").list()?.toList().orEmpty()

    /** [stop] (on an IO thread, as AwaySession calls it) and how long it took. */
    private suspend fun timedStop(t: ArtiTransport): Long = withContext(Dispatchers.IO) {
        val began = System.nanoTime()
        t.stop()
        (System.nanoTime() - began) / 1_000_000
    }

    @Test fun aStopDuringAStartGoesOutAtOnce() = runBlocking {
        val root = tmp.newFolder("away-tor")
        val tor = FakeTor(holdStart = true)
        val t = ArtiTransport(root, tor)
        val e = enrolment()
        val opening = async(Dispatchers.IO) { runCatching { t.open(e) } }
        assertTrue("the start never began", tor.inside.await(5, TimeUnit.SECONDS))
        val tookMs = timedStop(t)
        assertTrue("the stop waited $tookMs ms for the start's lock", tookMs < 2_000)
        assertTrue("the library's stop came only after the start", tor.stoppedWhileInside)
        val r = withTimeout(5_000) { opening.await() }
        assertTrue("a start stopped as asked is quiet: $r", r.exceptionOrNull() is TorStopped)
        // B3: the key was in place when the start read it, and is gone now.
        assertEquals(listOf("${e.onionHost}.auth_private"), tor.authAtStart)
        assertEquals(emptyList<String>(), authFiles(root))
    }

    @Test fun aStopDuringAnOpenGoesOutAtOnceAndTheNextOpenStartsTorAgain() = runBlocking {
        val root = tmp.newFolder("away-tor")
        val tor = FakeTor(holdOpen = true)
        val t = ArtiTransport(root, tor)
        val e = enrolment()
        val opening = async(Dispatchers.IO) { runCatching { t.open(e) } }
        assertTrue("the open never began", tor.inside.await(5, TimeUnit.SECONDS))
        val tookMs = timedStop(t)
        assertTrue("the stop waited $tookMs ms for the open's lock", tookMs < 2_000)
        assertTrue(tor.stoppedWhileInside)
        val r = withTimeout(5_000) { opening.await() }
        assertTrue("an open stopped as asked is quiet: $r", r.exceptionOrNull() is TorStopped)
        assertEquals(emptyList<String>(), authFiles(root))
        assertEquals(1, tor.starts.get())
        // The stopped Tor is forgotten: the next open starts it again.
        tor.holdOpen = false
        val again = runCatching { t.open(e) }
        assertTrue("$again", again.exceptionOrNull() is OnionRefused)
        assertEquals(2, tor.starts.get())
        assertEquals(listOf("${e.onionHost}.auth_private"), authFiles(root))
    }

    @Test fun aStopIfThatIsNoLongerWantedLeavesTorAlone() = runBlocking {
        val root = tmp.newFolder("away-tor")
        val tor = FakeTor()
        val t = ArtiTransport(root, tor)
        val e = enrolment()
        runCatching { t.open(e) } // started; the onion wasn't found
        val stopsBefore = tor.stops.get()
        withContext(Dispatchers.IO) { t.stopIf { false } }
        assertEquals(stopsBefore, tor.stops.get())
        assertEquals(listOf("${e.onionHost}.auth_private"), authFiles(root))
        withContext(Dispatchers.IO) { t.stopIf { true } }
        assertTrue(tor.stops.get() > stopsBefore)
        assertEquals(emptyList<String>(), authFiles(root))
        assertFalse(File(root, "auth/${e.onionHost}.auth_private").exists())
    }

    @Test fun aStopAskedAndSentAfterAnOpenBeganStartsNothing() = runBlocking {
        // A stop that comes and goes after open() began but before its start
        // found nothing running; the start it was meant to end must not run.
        val root = tmp.newFolder("away-tor")
        val tor = FakeTor()
        val t = ArtiTransport(root, tor)
        val stopper = arrayOfNulls<Thread>(1)
        tor.onNextStop = {
            // Inside open(), under its lock, before the start: a stop from
            // elsewhere is asked and its library call goes out (its
            // bookkeeping then waits for the lock).
            val before = tor.stops.get()
            stopper[0] = Thread { t.stop() }.also { it.start() }
            val until = System.nanoTime() + 5_000_000_000L
            while (tor.stops.get() == before && System.nanoTime() < until) Thread.sleep(2)
            Thread.sleep(50) // and counted as sent
        }
        val r = withContext(Dispatchers.IO) { runCatching { t.open(enrolment()) } }
        assertTrue("an open a stop overtook is quiet: $r", r.exceptionOrNull() is TorStopped)
        assertEquals("Tor started after the stop that was meant to end it", 0, tor.starts.get())
        stopper[0]!!.join(5_000)
        assertFalse(stopper[0]!!.isAlive)
        assertEquals(emptyList<String>(), authFiles(root))
        // Nothing stale is left: the next open starts Tor.
        val again = runCatching { t.open(enrolment()) }
        assertTrue("$again", again.exceptionOrNull() is OnionRefused)
        assertEquals(1, tor.starts.get())
    }
}
