package com.domovoi.app.away

import com.domovoi.app.BuildConfig
import java.security.MessageDigest
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec

/*
 * DAC2's ML-KEM-768 half and the hybrid combiner (docs/FRIEND_HOUSES_WIRE.md
 * "Away chat: DAC2"; the house's copy is domovoi/friend_houses/pq.py).
 *
 * The phone is always the caller: it makes a fresh ML-KEM key pair for each
 * connection, sends the encapsulation key `ek` in Noise message 1, and
 * decapsulates the house's ciphertext `ct` from message 2. The private key
 * never leaves libdomovoi_tor.so (native/domovoi-tor/src/pq.rs): keygen
 * gives a handle (a number, never a pointer) and `ek`; decapsulate(handle,
 * ct) gives the shared secret and uses the handle up; free drops a handle a
 * connection that ended early never used. Kotlin only ever holds the
 * handle, `ek`, `ct` and the 32-byte secret, and zeroes the secret as soon
 * as the combiner has used it.
 */

/** The ML-KEM library refused, or isn't there. Says nothing a peer could use. */
class KemException(message: String, cause: Throwable? = null) : Exception(message, cause)

/**
 * The ML-KEM-768 operations a phone needs. [HybridKem.backend] is the
 * native library in the app; the JVM unit tests install one built on
 * Bouncy Castle, because the phone libraries are Android binaries a laptop's
 * JVM can't load (the vector test says which one it ran against).
 */
interface KemBackend {
    /** A fresh key pair: writes `ek` (exactly [AwayWire.EK_SIZE] bytes) into
     *  [ekOut] and returns the private key's handle (always > 0). */
    fun keygen(ekOut: ByteArray): Long

    /** The shared secret in [ct] into [ssOut] (32 bytes). The handle is
     *  used up whatever happens. */
    fun decapsulate(handle: Long, ct: ByteArray, ssOut: ByteArray)

    /** Drop a handle that wasn't used. Harmless for one that was already
     *  used up or never issued. */
    fun free(handle: Long)
}

/**
 * The library's JNI calls (native/domovoi-tor/src/pq.rs, `HybridKem` in
 * the exports' names): the same libdomovoi_tor.so as [ArtiTor]. Static
 * methods, as there. The combiner is done in Kotlin ([HybridCombiner]) so
 * the JVM tests check the very code the phone runs against the house's
 * vectors; the library's own `nativeCombine` is not used.
 */
object HybridKem {
    /** Results of the native calls (pq.rs). */
    private const val OK = 0
    private const val ERR_PQ_HANDLE = -8
    private const val ERR_PQ_INVALID = -9

    /** Whether the library loaded. False on a JVM (the unit tests). */
    private val loaded: Boolean = try {
        System.loadLibrary("domovoi_tor")
        true
    } catch (e: UnsatisfiedLinkError) {
        false
    }

    @JvmStatic external fun nativeKeygen(ekOut: ByteArray): Long
    @JvmStatic external fun nativeDecapsulate(handle: Long, ct: ByteArray, ssOut: ByteArray): Int
    @JvmStatic external fun nativeFree(handle: Long)
    @JvmStatic external fun nativeValidateEk(ek: ByteArray): Int
    @JvmStatic external fun nativeEncapsulate(ek: ByteArray, randomness: ByteArray?, ctOut: ByteArray, ssOut: ByteArray): Int
    @JvmStatic external fun nativeCombine(
        ssKem: ByteArray, ck: ByteArray, h: ByteArray, label: String, ek: ByteArray, ct: ByteArray,
        kI2rOut: ByteArray, kR2iOut: ByteArray, hPqOut: ByteArray,
    ): Int

    private object Native : KemBackend {
        private fun need() {
            if (!loaded) throw KemException("the ML-KEM library isn't loaded")
        }

        override fun keygen(ekOut: ByteArray): Long {
            need()
            require(ekOut.size == AwayWire.EK_SIZE) { "ek is ${AwayWire.EK_SIZE} bytes" }
            val h = try {
                nativeKeygen(ekOut)
            } catch (e: LinkageError) {
                throw KemException("the ML-KEM library has no key generation", e)
            }
            if (h <= 0) throw KemException("ML-KEM key generation failed ($h)")
            return h
        }

        override fun decapsulate(handle: Long, ct: ByteArray, ssOut: ByteArray) {
            need()
            val rc = try {
                nativeDecapsulate(handle, ct, ssOut)
            } catch (e: LinkageError) {
                throw KemException("the ML-KEM library has no decapsulation", e)
            }
            when (rc) {
                OK -> Unit
                ERR_PQ_HANDLE -> throw KemException("that ML-KEM key was already used")
                ERR_PQ_INVALID -> throw KemException("the ciphertext doesn't fit")
                else -> throw KemException("ML-KEM decapsulation failed ($rc)")
            }
        }

        override fun free(handle: Long) {
            if (!loaded) return
            runCatching { nativeFree(handle) }
        }
    }

    @Volatile
    private var testBackend: KemBackend? = null

    /** What the connection uses: the native library. Only a test can change
     *  that, through [useBackendForTests], and the setter refuses outside a
     *  debuggable build that has the test classes (a JVM test run, or the
     *  emulator check). In a release build `BuildConfig.DEBUG` is a
     *  constant false, so the swap and its check are removed and this is
     *  the native backend, always. AwayTestHooksScanTest pins that. */
    internal val backend: KemBackend get() = testBackend ?: Native

    /** Test code only. Null puts the native library back. */
    internal fun useBackendForTests(b: KemBackend?) {
        check(BuildConfig.DEBUG && testClassesPresent()) { "a test ML-KEM backend is for debuggable test runs only" }
        testBackend = b
    }

    private fun testClassesPresent(): Boolean =
        try { Class.forName("com.domovoi.app.away.TestKem"); true } catch (e: ClassNotFoundException) { false }
}

/** The keys [HybridCombiner.combine] makes, by direction. [kI2r] carries
 *  caller (phone) to answerer (house). They are owned by whoever takes them. */
internal class HybridKeys(val kI2r: ByteArray, val kR2i: ByteArray, val hPq: ByteArray)

/**
 * The hybrid combiner, in place of Noise's Split() (PQ-HYBRID 2.2;
 * pq.py `combine`, native `combine`):
 *
 *     ikm  = ss_kem || ck            salt = h
 *     info = "domovoi-pq-hybrid-v1" || label || SHA-256(ek) || SHA-256(ct)
 *     okm  = HKDF-SHA256(salt, ikm, info, 64);  k_i2r = okm[0:32], k_r2i = okm[32:64]
 *     h_pq = SHA-256(h || "domovoi-pq-hybrid-v1" || SHA-256(ek) || SHA-256(ct))
 *
 * Written out here (RFC 5869) so the JVM tests run it against the shared
 * vectors (domovoi/tests/vectors/pq_hybrid.json) byte for byte.
 */
internal object HybridCombiner {
    private val CONTEXT = "domovoi-pq-hybrid-v1".toByteArray(Charsets.US_ASCII)
    val LABELS = setOf("fh-session", "fh-pairing", "away")
    const val SS_SIZE = 32
    const val KEY_SIZE = 32

    private fun hmac(key: ByteArray, vararg parts: ByteArray): ByteArray =
        Mac.getInstance("HmacSHA256").run {
            init(SecretKeySpec(key, "HmacSHA256"))
            parts.forEach { update(it) }
            doFinal()
        }

    fun combine(ssKem: ByteArray, ck: ByteArray, h: ByteArray, ek: ByteArray, ct: ByteArray, label: String): HybridKeys {
        require(label in LABELS) { "an unknown hybrid label" }
        require(ssKem.size == SS_SIZE && ck.size == KEY_SIZE && h.size == KEY_SIZE) { "the hybrid inputs have the wrong sizes" }
        require(ek.size == AwayWire.EK_SIZE && ct.size == AwayWire.CT_SIZE) { "ek or ct has the wrong size" }
        val sha = MessageDigest.getInstance("SHA-256")
        val ekHash = sha.digest(ek)
        val ctHash = sha.digest(ct)
        val info = CONTEXT + label.toByteArray(Charsets.US_ASCII) + ekHash + ctHash
        val ikm = ssKem + ck
        val prk = hmac(h, ikm)
        val t1 = hmac(prk, info, byteArrayOf(1))
        val t2 = hmac(prk, t1, info, byteArrayOf(2))
        val hPq = MessageDigest.getInstance("SHA-256").run {
            update(h); update(CONTEXT); update(ekHash); update(ctHash); digest()
        }
        ikm.fill(0)
        prk.fill(0)
        // t1 and t2 are the two keys: they leave as the keys, never copied.
        return HybridKeys(t1, t2, hPq)
    }
}
