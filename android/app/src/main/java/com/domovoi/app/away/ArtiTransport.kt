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
class ArtiTransport(context: Context) : AwayTransport {
    private val root = File(context.applicationContext.filesDir, "away-tor")
    private val state = File(root, "state")
    private val cache = File(root, "cache")
    private val auth = File(root, "auth")

    /**
     * Start, stop and the auth file are one at a time (core-0078 B3): a stop
     * can't delete the auth file just before nativeStart reads it, nor stop
     * a Tor that a later start brought up half-way. Every call here runs off
     * the main thread (a stop can take seconds while a start finishes).
     */
    private val lock = Any()

    /** Which onion and which client-auth key the running Tor was started
     *  with: a new enrolment for the same onion (a new key) starts it again. */
    @Volatile private var runningFor: String? = null

    override suspend fun open(e: AwayEnrolment): AwayStream = withContext(Dispatchers.IO) {
        val fd = synchronized(lock) {
            if (runningFor != startKey(e)) startFor(e)
            ArtiTor.nativeOpen(e.onion, e.port)
        }
        if (fd < 0) {
            Log.i(TAG, "onion connect failed ($fd): ${AwayText.scrub(ArtiTor.nativeLastError())}")
            when (fd) {
                // Our own stop won the race (B3): quiet, not "can't reach".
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

    /** Under [lock]. */
    private fun startFor(e: AwayEnrolment) {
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
        // Arti checks that only this app can write its folders, up the whole
        // path; the system's folders above the app's own fail that on
        // Android, so the check stops at filesDir (everything under it is
        // still checked; native/domovoi-tor/src/lib.rs says the same).
        val r = ArtiTor.nativeStart(state.absolutePath, cache.absolutePath, auth.absolutePath, root.parentFile?.absolutePath)
        // 0 is the only "started": any other code (an error, or stopped
        // while starting) is a Tor that isn't running.
        if (r != 0) {
            val why = AwayText.scrub(ArtiTor.nativeLastError())
            auth.deleteRecursively()
            runCatching { ArtiTor.nativeStop() }
            if (r == ArtiTor.ERR_STOPPED) throw TorStopped()
            Log.w(TAG, "Tor didn't start ($r): $why")
            throw IOException("Tor didn't start")
        }
        Log.i(TAG, "Tor ready in ${(System.nanoTime() - started) / 1_000_000} ms")
        runningFor = startKey(e)
    }

    private fun private0700(dir: File) {
        if (!dir.isDirectory && !dir.mkdirs()) throw IOException("couldn't make ${dir.name}")
        Os.chmod(dir.absolutePath, "700".toInt(8))
    }

    /** Under [lock]. */
    private fun stopNative() {
        if (runningFor != null) Log.i(TAG, "stopping Tor")
        runningFor = null
        runCatching { ArtiTor.nativeStop() }
    }

    /** Blocks until any start in progress is over, then stops: call it off
     *  the main thread (AwaySession does, on Dispatchers.IO). */
    override fun stop() {
        synchronized(lock) {
            stopNative()
            runCatching { auth.deleteRecursively() }
        }
    }

    /** Asked under [lock], after any start in progress has finished: a
     *  chat that came back meanwhile keeps the Tor it is using. */
    override fun stopIf(stillWanted: () -> Boolean) {
        synchronized(lock) {
            if (!stillWanted()) return
            stopNative()
            runCatching { auth.deleteRecursively() }
        }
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
