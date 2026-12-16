package com.domovoi.app.calls

import java.util.concurrent.locks.ReentrantLock
import kotlin.concurrent.withLock

/**
 * Keeps a native handle alive for the calls already in it (the iPhone
 * bridge's acquire/release, NativeDirectCallMedia). Every call into the
 * library goes through [enter]: once [beginClose] has run no call starts,
 * and [freeWhenIdle] waits for the ones that did, then frees exactly once.
 */
internal class LinkGuard {
    private val lock = ReentrantLock()
    private val idle = lock.newCondition()
    private var users = 0
    private var closing = false
    private var freed = false

    val isClosing: Boolean get() = lock.withLock { closing }

    /** Runs [block] (a call into the library) unless closing has begun, then [whenClosed]. */
    inline fun <T> enter(whenClosed: T, block: () -> T): T {
        if (!acquire()) return whenClosed
        try {
            return block()
        } finally {
            release()
        }
    }

    fun acquire(): Boolean = lock.withLock {
        if (closing) return false
        users++
        true
    }

    fun release() = lock.withLock {
        users--
        if (users == 0) idle.signalAll()
    }

    /** True the first time only: no call starts after this returns. */
    fun beginClose(): Boolean = lock.withLock {
        if (closing) return false
        closing = true
        true
    }

    /** Blocks until no call is in the library, then runs [free] once. Call it
     *  after [beginClose], never from inside [enter], and never on the main thread. */
    fun freeWhenIdle(free: () -> Unit) {
        lock.withLock {
            while (users > 0) idle.awaitUninterruptibly()
            if (freed) return
            freed = true
        }
        free()
    }
}
