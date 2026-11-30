package com.domovoi.app.away

import android.content.Context
import android.os.ParcelFileDescriptor
import android.system.Os
import android.system.OsConstants
import android.util.Log
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.util.concurrent.atomic.AtomicLong

/**
 * The JNI calls into native/domovoi-tor (libdomovoi_tor.so: Arti, an
 * embedded Tor onion client, MIT/Apache-2.0; built from source by its
 * build-android.sh; Gradle downloads them, or takes F-Droid's own build,
 * and checks them against android/native/domovoi-tor/SHA256SUMS).
 * Results: `>= 0` ok (a file descriptor from [nativeOpen]), negative an
 * ERR_* code; [nativeLastError] says why in Arti's words.
 */
internal object ArtiTor {
    const val ERR_NOT_STARTED = -2
    const val ERR_NOT_FOUND = -3
    const val ERR_CLIENT_AUTH = -4
    const val ERR_TIMEOUT = -5

    /** DTOR_ERR_STOPPED: start or open was cancelled by a stop or a newer
     *  start, as asked. Not a failure to tell anyone about. */
    const val ERR_STOPPED = -7

    init {
        System.loadLibrary("domovoi_tor")
    }

    @JvmStatic external fun nativeStart(state: String, cache: String, auth: String, trustedPrefix: String?): Int
    @JvmStatic external fun nativeOpen(onion: String, port: Int): Int
    @JvmStatic external fun nativeStop()
    @JvmStatic external fun nativeLastError(): String?
}

/** The four calls [ArtiTransport] makes into the library: [ArtiTor] in the
 *  app, a fake in a test (which can then hold a start open and watch a stop
 *  arrive while it runs). */
internal interface TorNative {
    fun start(state: String, cache: String, auth: String, trustedPrefix: String?): Int
    fun open(onion: String, port: Int): Int
    fun stop()
    fun lastError(): String?
}

/** [TorNative] over the JNI calls; the library loads on first use. */
internal object ArtiNative : TorNative {
    override fun start(state: String, cache: String, auth: String, trustedPrefix: String?) =
        ArtiTor.nativeStart(state, cache, auth, trustedPrefix)
    override fun open(onion: String, port: Int) = ArtiTor.nativeOpen(onion, port)
    override fun stop() = ArtiTor.nativeStop()
    override fun lastError() = ArtiTor.nativeLastError()
}

/**
 * Away chat over Arti, in this app's own process: no Orbot, nothing else
 * installed. Tor starts on the first [open] of a chat-screen session and
 * stops with [stop] (the away session stops it shortly after the chat
 * closes or the app leaves the screen: AwaySession), so it never runs in
 * the background. One Tor client per session; its state and cache folders
 * stay between sessions (a warm start is quicker).
 *
 * Client authorization: the house's away onion only lets enrolled phones
 * find it. Arti reads this phone's key from a C-Tor-format
 * `<onion56>.auth_private` file (`<onion56>:descriptor:x25519:<base32
 * private key>`) in a 0700 folder; the file is 0600, written when Tor
 * starts and deleted when it stops, since it holds the raw private key.
 */
class ArtiTransport internal constructor(
    private val root: File,
    private val native: TorNative = ArtiNative,
) : AwayTransport {
    constructor(context: Context) : this(File(context.applicationContext.filesDir, "away-tor"))

    private val state = File(root, "state")
    private val cache = File(root, "cache")
    private val auth = File(root, "auth")

    /**
     * Start, open and the auth file are one at a time (core-0078 B3): a stop
     * can't delete the auth file just before nativeStart reads it, nor stop
     * a Tor that a later start brought up half-way. A stop doesn't wait for
     * the lock to cut a start or an open short (R7-TOR-5): the library's
     * stop is safe from any thread and ends them at once (a start can
     * otherwise run 120 s, an open as long again); only its bookkeeping and
     * the auth file wait. Every call here runs off the main thread.
     */
    private val lock = Any()

    /**
     * Stops asked for and stops sent ([stop] counts one, calls the library,
     * counts the other): a start or an open that a stop may have overtaken
     * says [TorStopped] (whatever the library answered: a stop between the
     * start and the open reads as "not started"), and a stop's bookkeeping
     * never forgets, or ends, a Tor that started after it.
     */
    private val stopsAsked = AtomicLong()
    private val stopsSent = AtomicLong()

    /** Which onion and which client-auth key the running Tor was started
     *  with: a new enrolment for the same onion (a new key) starts it again. */
    @Volatile private var runningFor: String? = null

    /** [stopsAsked] when the [open] that started the running Tor began
     *  (no stop in flight then, and none asked before it was up). */
    private var runningSince = 0L

    override suspend fun open(e: AwayEnrolment): AwayStream = withContext(Dispatchers.IO) {
        // Every check below is against this one reading: a stop asked (and
        // even sent) after it, before the start or the open, still counts.
        val asked = stopsAsked.get()
        // A stop already on its way (asked, its library call maybe still to
        // come) would end whatever this starts or opens: begin nothing.
        if (stopsSent.get() != asked) throw TorStopped()
        val fd = synchronized(lock) {
            if (runningFor != startKey(e)) startFor(e, asked)
            if (stopsAsked.get() != asked) throw TorStopped()
            native.open(e.onion, e.port)
        }
        if (stopsAsked.get() != asked) {
            // A stop came while this ran: that Tor is going (B3), and this
            // phone asked for it, so it is quiet, not "can't reach".
            if (fd >= 0) runCatching { ParcelFileDescriptor.adoptFd(fd).close() }
            throw TorStopped()
        }
        if (fd < 0) {
            Log.i(TAG, "onion connect failed ($fd): ${AwayText.scrub(native.lastError())}")
            when (fd) {
                ArtiTor.ERR_STOPPED -> throw TorStopped()
                ArtiTor.ERR_CLIENT_AUTH -> throw OnionRefused(0xF4)
                ArtiTor.ERR_NOT_FOUND -> throw OnionRefused(0xF0)
                ArtiTor.ERR_NOT_STARTED -> {
                    synchronized(lock) { runningFor = null }
                    throw IOException("Tor isn't running")
                }
                else -> throw IOException("the house's onion couldn't be reached")
            }
        }
        FdStream(ParcelFileDescriptor.adoptFd(fd))
    }

    /** The running Tor's identity for [e]: its onion and a digest of its
     *  client-auth key (never the key, never logged). */
    private fun startKey(e: AwayEnrolment): String =
        e.onionHost + ":" + AwayWire.sha256Hex(e.torPrivateBytes()).take(16)

    /** Under [lock]. [asked]: [stopsAsked] when the [open] asking began. */
    private fun startFor(e: AwayEnrolment, asked: Long) {
        stopNative()
        private0700(root); private0700(state); private0700(cache)
        auth.deleteRecursively()
        private0700(auth)
        val key = File(auth, "${e.onionHost}.auth_private")
        // Created empty, owner-only, before the key goes in.
        key.writeText("")
        Os.chmod(key.absolutePath, "600".toInt(8))
        key.writeText(AwayKeys.authPrivateLine(e.onionHost, e.torPrivateBytes()) + "\n")
        Log.i(TAG, "starting Tor for away chat")
        val started = System.nanoTime()
        // A stop asked since the open began (it may have been sent already
        // and found nothing running): don't begin a start it was meant to end.
        val overtaken = stopsAsked.get() != asked
        // Arti checks that only this app can write its folders, up the whole
        // path; the system's folders above the app's own fail that on
        // Android, so the check stops at filesDir (everything under it is
        // still checked; native/domovoi-tor/src/lib.rs says the same).
        val r = if (overtaken) ArtiTor.ERR_STOPPED
        else native.start(state.absolutePath, cache.absolutePath, auth.absolutePath, root.parentFile?.absolutePath)
        // 0 is the only "started": any other code (an error, or stopped
        // while starting) is a Tor that isn't running. A stop asked while it
        // started may have landed just after: not running either.
        if (r != 0 || stopsAsked.get() != asked) {
            val why = AwayText.scrub(native.lastError())
            auth.deleteRecursively()
            runCatching { native.stop() }
            if (r == 0 || r == ArtiTor.ERR_STOPPED) throw TorStopped()
            Log.w(TAG, "Tor didn't start ($r): $why")
            throw IOException("Tor didn't start")
        }
        Log.i(TAG, "Tor ready in ${(System.nanoTime() - started) / 1_000_000} ms")
        runningFor = startKey(e)
        runningSince = asked
    }

    private fun private0700(dir: File) {
        if (!dir.isDirectory && !dir.mkdirs()) throw IOException("couldn't make ${dir.name}")
        Os.chmod(dir.absolutePath, "700".toInt(8))
    }

    /** Under [lock]. */
    private fun stopNative() {
        if (runningFor != null) Log.i(TAG, "stopping Tor")
        runningFor = null
        runCatching { native.stop() }
    }

    /**
     * Stops Tor at once (R7-TOR-5): the library's stop goes out first, with
     * no lock, and cuts a start or an open in progress short; only then, once
     * that has let go of the lock, is Tor forgotten and the auth file
     * deleted (under the lock, so never between writing it and the start
     * that reads it: B3). A Tor that started after this stop was asked is
     * left as it is. Call it off the main thread (AwaySession does, on
     * Dispatchers.IO): the library's stop can take a moment.
     */
    override fun stop() {
        val mine = stopsAsked.incrementAndGet()
        try {
            runCatching { native.stop() }
        } finally {
            stopsSent.incrementAndGet()
        }
        synchronized(lock) {
            if (runningFor != null && runningSince >= mine) return
            stopNative()
            runCatching { auth.deleteRecursively() }
        }
    }

    /** [stop], when [stillWanted] says so as it is asked (after any stop
     *  queued before it): a chat that came back keeps the Tor it is using. */
    override fun stopIf(stillWanted: () -> Boolean) {
        if (stillWanted()) stop()
    }

    /** One end of the library's socket pair as a stream. Closing shuts the
     *  socket down first, so a read blocked on it returns at once. */
    private class FdStream(private val pfd: ParcelFileDescriptor) : AwayStream {
        override val input: InputStream = ParcelFileDescriptor.AutoCloseInputStream(pfd)
        override val output: OutputStream = FileOutputStream(pfd.fileDescriptor)

        override fun close() {
            runCatching { Os.shutdown(pfd.fileDescriptor, OsConstants.SHUT_RDWR) }
            runCatching { pfd.close() }
        }
    }

    private companion object {
        const val TAG = "AwayTor"
    }
}
