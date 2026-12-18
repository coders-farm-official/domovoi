package com.domovoi.app.calls

import com.domovoi.app.calls.direct.NativeCalls
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

/** R8M-CALLSNATIVE-3: the link is never freed under a call into the library,
 *  and no call starts once close has begun. */
class NativeAttemptGuardTest {
    /** A library that fails the test's counters on any use after its free,
     *  or a free while another call is inside it. */
    private class FakeLib : NativeDirectMedia.LinkNative {
        val inside = AtomicInteger()
        val violations = AtomicInteger()
        val frees = AtomicInteger()
        val connects = AtomicInteger()
        val freed = CountDownLatch(1)
        @Volatile var closeBegan = false
        @Volatile var gate: CountDownLatch? = null
        @Volatile var entered: CountDownLatch? = null
        @Volatile var connectRc = NativeCalls.OK

        private inline fun <T> call(block: () -> T): T {
            inside.incrementAndGet()
            try {
                if (frees.get() > 0) violations.incrementAndGet()
                return block()
            } finally {
                inside.decrementAndGet()
            }
        }

        override fun connect(
            link: Long, attemptId: ByteArray, pub: ByteArray, secret: ByteArray, token: ByteArray,
            houseToken: ByteArray, housePub: ByteArray, psk: ByteArray?, families: IntArray, kinds: IntArray,
            addresses: Array<String>, ports: IntArray, step: Int, goDelayMs: Int,
        ): Int = call {
            connects.incrementAndGet()
            entered?.countDown()
            gate?.await(5, TimeUnit.SECONDS)
            connectRc
        }

        override fun wait(link: Long, state: Int, timeoutMs: Int) = call { Thread.sleep(1); NativeCalls.LINK_PROBING }
        override fun resultStep(link: Long): String? = call { "dial" }
        override fun info(link: Long, out: LongArray): String? = call { null }
        override fun reasonText(reason: Int) = call { "failed" }
        override fun send(link: Long, message: ByteArray) = call { NativeCalls.OK }
        override fun recv(link: Long, buf: ByteArray, timeoutMs: Int) = call { NativeCalls.ERR_TIMEOUT }
        override fun close(link: Long) = call { closeBegan = true }
        override fun free(link: Long) {
            if (inside.get() != 0) violations.incrementAndGet()
            frees.incrementAndGet()
            freed.countDown()
        }
    }

    private class Events : DirectLinkEvents {
        override fun connected(step: String) {}
        override fun failed(reason: String) {}
        override fun message(data: ByteArray) {}
        override fun closed() {}
    }

    private fun attempt(lib: FakeLib) =
        NativeDirectMedia.NativeAttempt(7L, ByteArray(32), ByteArray(64), ByteArray(32), ByteArray(32), 5000, emptyList(), lib)

    private fun params() = DirectLinkParams(
        attemptId = ByteArray(16), psk = ByteArray(32), housePub = ByteArray(32), houseTokenHalf = ByteArray(32),
        houseCandidates = listOf(Candidate(4, "lan", "192.168.1.30", 50000)), stun = emptyList(),
        outsideLookups = false, step = "dial", goDelayMs = 0, timeoutMs = 50,
    )

    @Test
    fun openRacingCloseNeverCallsIntoAFreedLink() {
        repeat(300) {
            val lib = FakeLib()
            val a = attempt(lib)
            val start = CountDownLatch(1)
            val opener = Thread { start.await(); runCatching { a.open(params(), Events()).send(ByteArray(4)) } }
            val closer = Thread { start.await(); a.close() }
            opener.start(); closer.start()
            start.countDown()
            opener.join(5000); closer.join(5000)
            assertTrue("free ran", lib.freed.await(5, TimeUnit.SECONDS))
            Thread.sleep(3)
            assertEquals("a call ran during or after the free", 0, lib.violations.get())
            assertEquals(1, lib.frees.get())
        }
    }

    @Test
    fun noCallStartsOnceCloseHasBegun() {
        val lib = FakeLib()
        val a = attempt(lib)
        a.close()
        assertTrue(lib.freed.await(5, TimeUnit.SECONDS))
        val link = a.open(params(), Events())
        assertEquals("connect never ran", 0, lib.connects.get())
        assertFalse(link.send(ByteArray(4)))
        link.close()
        assertEquals(0, lib.violations.get())
    }

    @Test
    fun closeWaitsForACallInFlightAndFreesOnce() {
        val lib = FakeLib()
        lib.gate = CountDownLatch(1)
        lib.entered = CountDownLatch(1)
        val a = attempt(lib)
        val opener = Thread { runCatching { a.open(params(), Events()) } }
        opener.start()
        assertTrue(lib.entered!!.await(5, TimeUnit.SECONDS))
        a.close()
        a.close()
        assertFalse("freed while connect was inside the library", lib.freed.await(300, TimeUnit.MILLISECONDS))
        assertEquals(0, lib.frees.get())
        lib.gate!!.countDown()
        assertTrue(lib.freed.await(5, TimeUnit.SECONDS))
        opener.join(5000)
        assertEquals(1, lib.frees.get())
        assertEquals(0, lib.violations.get())
    }

    @Test
    fun aSecondOpenRunsOnce() {
        val lib = FakeLib()
        lib.connectRc = NativeCalls.ERR_STATE
        val a = attempt(lib)
        a.open(params(), Events())
        assertThrows(IllegalStateException::class.java) { a.open(params(), Events()) }
        assertEquals(1, lib.connects.get())
        a.close()
    }

    @Test
    fun aDoubleCloseFreesOnce() {
        val lib = FakeLib()
        val a = attempt(lib)
        a.close()
        a.close()
        assertTrue(lib.freed.await(5, TimeUnit.SECONDS))
        a.close()
        Thread.sleep(50)
        assertEquals(1, lib.frees.get())
    }

    @Test
    fun theFreeIsNotOnTheCallersThread() {
        val lib = FakeLib()
        lib.gate = CountDownLatch(1)
        lib.entered = CountDownLatch(1)
        val a = attempt(lib)
        val opener = Thread { runCatching { a.open(params(), Events()) } }
        opener.start()
        assertTrue(lib.entered!!.await(5, TimeUnit.SECONDS))
        val t0 = System.nanoTime()
        a.close() // would hang here if it waited for the call in flight
        assertTrue(System.nanoTime() - t0 < 1_000_000_000L)
        lib.gate!!.countDown()
        opener.join(5000)
    }
}
